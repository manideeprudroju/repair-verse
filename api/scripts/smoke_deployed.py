"""End-to-end smoke test of a deployed API: the Splendor hero job, as the demo will run it.

    cd api && python -m scripts.smoke_deployed https://repairverse-api.onrender.com

Covers: warm-up, diagnosis (1 LLM call), guided steps, a repair that does not work the first time,
a successful confirmation, the job card and bill, a dropped connection retried with the same
request_id (must replay, not re-run), a stale turn (must be 409) and latency P50 / P95.
The live model is not scripted, so the script answers whatever the server is waiting for
(`expects`) instead of following a fixed transcript. Exits non-zero on any failed check.
"""

from __future__ import annotations

import json
import statistics
import sys
import time
import uuid

import httpx

COMPLAINT = "Bhai Splendor start nahi ho rahi, kick se bhi nahi"
MAX_TURNS = 45
failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"  {'ok  ' if ok else 'FAIL'} {name}{'  ' + detail if detail and not ok else ''}")
    if not ok:
        failures.append(name)


def warm_up(c: httpx.Client) -> None:
    t0 = time.monotonic()
    while True:
        try:
            r = c.get("/ready", timeout=60)
            if r.status_code == 200:
                print(f"ready after {time.monotonic() - t0:.1f} s: {r.json()}")
                print("health:", c.get("/health").json())
                return
            print("not ready yet:", r.status_code, r.text[:200])
        except httpx.HTTPError as e:
            print("waking the server…", type(e).__name__)
        if time.monotonic() - t0 > 120:
            sys.exit("server never became ready")
        time.sleep(5)


class Job:
    def __init__(self, c: httpx.Client):
        r = c.post("/api/jobs", json={"trade": "bike", "lang": "hinglish"}, timeout=60)
        r.raise_for_status()
        j = r.json()
        self.c, self.id, self.turn = c, j["job_id"], 0
        self.hdr = {"X-Job-Token": j["job_token"]}
        self.latency: list[int] = []
        print("RV:", j["greeting"])

    def send(self, text: str, request_id: str | None = None, turn: int | None = None, cut_after: int | None = None):
        """One turn. Returns (events, client ms to first say). `cut_after` closes the connection
        after that many events, like a phone losing signal mid-answer."""
        body = {"text": text, "request_id": request_id or str(uuid.uuid4()), "turn": turn or self.turn + 1}
        events, first_say, t0 = [], None, time.perf_counter()
        with self.c.stream("POST", f"/api/jobs/{self.id}/turn", json=body, headers=self.hdr, timeout=60) as r:
            if r.status_code != 200:
                return [{"type": "http", "status": r.status_code, "body": r.read().decode()[:200]}], None
            for line in r.iter_lines():
                if not line.startswith("data:"):
                    continue
                ev = json.loads(line[5:])
                events.append(ev)
                if ev["type"] == "say" and first_say is None:
                    first_say = int((time.perf_counter() - t0) * 1000)
                if cut_after is not None and len(events) >= cut_after:
                    return events, first_say  # leaving the with-block drops the connection
        end = next((e for e in events if e["type"] == "turn_end"), None)
        if end:
            self.turn = end["turn"]
            if first_say is not None:
                self.latency.append(first_say)
        return events, first_say

    def snapshot(self) -> dict:
        return self.c.get(f"/api/jobs/{self.id}", headers=self.hdr).json()


def show(text: str, events: list[dict]) -> dict | None:
    print(f"\nYou: {text}")
    for ev in events:
        if ev["type"] == "say":
            print("RV:", ev["text"])
        elif ev["type"] == "research":
            print(f"   [web search: {len(ev['sources'])} sources]")
        elif ev["type"] == "bill":
            print(f"   [bill ₹{ev['bill']['total']}  {ev['wa_link'][:50]}…]")
        elif ev["type"] in ("error", "http"):
            print("   [!]", ev)
    end = next((e for e in events if e["type"] == "turn_end"), None)
    if end:
        print(f"   [{end['route']} | phase {end['phase']} | expects {end['expects']} | llm {end['llm_calls']} | "
              f"first say {end['first_say_ms']} ms | total {end['total_ms']} ms | persisted {end.get('persisted')}]")
    return end


def answer(end: dict, state: dict) -> str:
    """What a mechanic would say next, given what the server is waiting for."""
    phase, expects = end["phase"], end["expects"]
    if phase == "confirm":
        if not state["failed_once"]:
            state["failed_once"] = True
            return "nahi, abhi bhi start nahi hui"
        return "haan chal gayi"
    if expects == "done":
        return "ho gaya"
    if expects == "part":
        return "naya plug lagaya"
    if expects == "phone":
        return "98765 43210"
    if expects == "approve":
        return "haan"
    if expects == "yes_no":
        return "haan"
    return "Splendor Plus hai, 2019 model"


def main(base: str) -> None:
    c = httpx.Client(base_url=base.rstrip("/"), timeout=30)
    warm_up(c)
    job = Job(c)
    state = {"failed_once": False, "cut_done": False}
    routes, bill = [], None

    events, _ = job.send(COMPLAINT)
    end = show(COMPLAINT, events)
    check("diagnosis turn completes", end is not None, str(events[-1:]))
    if not end:
        return report(job)
    check("diagnosis uses exactly one LLM call", end["llm_calls"] == 1, f"llm_calls={end['llm_calls']}")
    check("state saved before turn_end", end.get("persisted") is True)
    routes.append(end["route"])

    for _ in range(MAX_TURNS):
        if end["phase"] == "done":
            break
        text = answer(end, state)
        if end["phase"] == "guide" and end["expects"] == "done" and not state["cut_done"]:
            # disconnect after the first event, then retry with the SAME request_id and turn
            state["cut_done"] = True
            rid, turn_no = str(uuid.uuid4()), job.turn + 1
            partial, _ = job.send(text, request_id=rid, turn=turn_no, cut_after=1)
            time.sleep(1.5)
            replay, _ = job.send(text, request_id=rid, turn=turn_no)
            end2 = show(text + "   (after a dropped connection)", replay)
            check("retry after disconnect replays the turn", end2 is not None and replay[:len(partial)] == partial,
                  f"partial={partial} replay={replay[:2]}")
            snap = job.snapshot()
            check("retried turn ran exactly once", snap["turn"] == turn_no, f"server turn {snap['turn']}, expected {turn_no}")
            stale, _ = job.send("haan", request_id=str(uuid.uuid4()), turn=turn_no)
            check("stale turn is rejected with 409", stale[0].get("status") == 409, str(stale[:1]))
            if end2:
                end = end2
                routes.append(end["route"])
                continue
        events, _ = job.send(text)
        new_end = show(text, events)
        bill = next((e for e in events if e["type"] == "bill"), bill)
        if new_end is None:
            check(f"turn '{text}' completes", False, str(events[-1:]))
            break
        if text.startswith("nahi, abhi bhi"):
            # a failed repair must not bill: back to diagnosis or straight into the next fix
            state["fail_handled"] = new_end["route"] != "repair_fixed" and new_end["phase"] in ("diagnose", "guide")
        end = new_end
        routes.append(end["route"])

    check("a failed repair moves on to the next cause", state.get("fail_handled") is True, f"routes={routes}")
    check("repair confirmed as fixed", "repair_fixed" in routes, f"routes={routes}")
    check("job reached done", end["phase"] == "done", f"phase={end['phase']}")
    check("bill sent with a WhatsApp link", bool(bill and bill["wa_link"].startswith("https://wa.me/")))
    if bill:
        check("bill total is parts + labour", bill["bill"]["total"] == sum(p["price"] for p in bill["bill"]["parts"]) + bill["bill"]["labour"])
    report(job)


def report(job: Job) -> None:
    lat = sorted(job.latency)
    if lat:
        p95 = lat[min(len(lat) - 1, round(0.95 * (len(lat) - 1)))]
        print(f"\nclient time to first sentence over {len(lat)} turns: P50 {statistics.median(lat):.0f} ms, P95 {p95} ms")
    print("\nFAILED: " + ", ".join(failures) if failures else "\nALL CHECKS PASSED")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # Windows: Hindi/Bangla/₹ in any terminal
    if len(sys.argv) != 2:
        sys.exit("usage: python -m scripts.smoke_deployed https://your-api.onrender.com")
    main(sys.argv[1])
