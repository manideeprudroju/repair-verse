"""HTTP contract: tokens, validation, idempotent replay, stale turns, readiness."""

import json
import uuid

import httpx
import pytest

from app.main import app


def events_of(body: str) -> list[dict]:
    return [json.loads(line[5:]) for line in body.splitlines() if line.startswith("data:")]


@pytest.fixture
async def client(db, llm, monkeypatch):
    from app import main as main_mod

    monkeypatch.setattr(main_mod, "_llm_configured", lambda: True)   # readiness must not depend on keys in the shell
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        yield c


@pytest.mark.asyncio
async def test_turn_contract(client):
    r = await client.post("/api/jobs", json={"trade": "bike", "lang": "hinglish"})
    job = r.json()
    assert r.status_code == 200 and job["turn"] == 0 and len(job["job_token"]) == 32
    url, hdr = f"/api/jobs/{job['job_id']}/turn", {"X-Job-Token": job["job_token"]}

    ok = {"text": "haan", "request_id": str(uuid.uuid4()), "turn": 1}
    assert (await client.post(url, json=ok)).status_code == 401
    assert (await client.post(url, json=ok, headers={"X-Job-Token": "x" * 32})).status_code == 401
    assert (await client.post(url, json=dict(ok, text="   "), headers=hdr)).status_code == 422
    assert (await client.post(url, json=dict(ok, request_id="not-a-uuid"), headers=hdr)).status_code == 422
    assert (await client.post(url, json={"text": "haan", "turn": 1}, headers=hdr)).status_code == 422      # request_id required
    assert (await client.post(url, json={"text": "haan", "request_id": str(uuid.uuid4())}, headers=hdr)).status_code == 422  # turn required

    rid = str(uuid.uuid4())
    body = {"text": "Splendor start nahi ho rahi kick se bhi nahi", "request_id": rid, "turn": 1}
    first = events_of((await client.post(url, json=body, headers=hdr)).text)
    assert first[-1]["type"] == "turn_end" and first[-1]["turn"] == 1
    replay = events_of((await client.post(url, json=body, headers=hdr)).text)
    assert replay == first  # same request_id: same answer, no second LLM call

    stale = await client.post(url, json={"text": "haan", "request_id": str(uuid.uuid4()), "turn": 1}, headers=hdr)
    assert stale.status_code == 409 and stale.json()["turn"] == 1

    snap = await client.get(f"/api/jobs/{job['job_id']}", headers=hdr)
    assert snap.status_code == 200 and snap.json()["turn"] == 1 and snap.json()["last_request_id"] == rid


@pytest.mark.asyncio
async def test_unknown_job_and_readiness(client):
    from app.sessions import token_for

    ghost = str(uuid.uuid4())
    r = await client.post(f"/api/jobs/{ghost}/turn", json={"text": "haan", "request_id": str(uuid.uuid4()), "turn": 1},
                          headers={"X-Job-Token": token_for(ghost)})
    assert r.status_code == 404
    ready = await client.get("/ready")
    assert ready.status_code == 200 and ready.json()["db"] is True


# --- read-only screens ------------------------------------------------------------------------------

def _hero_turns():
    return (["Bhai Splendor start nahi ho rahi, customer ka number 98765 43210 hai", "haan", "हाँ", "ok"],
            ["haan chal gayi", "purana hi saaf kiya", "labour 150", "98765 43210"])


@pytest.mark.asyncio
async def test_repair_memory_lists_and_filters(client, db):
    r = await client.get("/api/fixes")
    fixes = r.json()["fixes"]
    assert r.status_code == 200 and len(fixes) == 29                       # default: live fixes only
    assert [f["confirmations"] for f in fixes] == sorted((f["confirmations"] for f in fixes), reverse=True)
    assert all(f["counts_simulated"] and not f["in_review"] and f["steps"] for f in fixes)
    assert len((await client.get("/api/fixes", params={"trade": "ac"})).json()["fixes"]) == 4
    for name in ("Splendor Plus", "hero splendor", "SPLENDOR", "splendor"):
        keys = {f["model_key"] for f in (await client.get("/api/fixes", params={"trade": "bike", "model": name})).json()["fixes"]}
        assert keys == {"splendor", None}, name
    tyre = (await client.get("/api/fixes", params={"q": "Puncture!"})).json()["fixes"]
    assert [f["symptom"][:13] for f in tyre] == ["Tyre ki hawa "]
    assert (await client.get("/api/fixes", params={"status": "nope"})).status_code == 422

    # an unverified (learned / web) fix: summary, sources and badge only, never followable steps
    db.fixes.append({"id": "u1", "trade": "bike", "model": None, "model_key": None, "status": "unverified",
                     "symptom": "Speedometer ki sui hil rahi hai", "cause": "Cable dheeli", "steps": ["Cluster kholo"],
                     "checks": ["Cable?"], "parts": [], "confirmations": 0, "source": "captured",
                     "sources": ["https://example.com/speedo"]})
    assert all(f["id"] != "u1" for f in (await client.get("/api/fixes")).json()["fixes"])
    review = (await client.get("/api/fixes", params={"status": "review"})).json()["fixes"]
    assert review == [{"id": "u1", "trade": "bike", "model": None, "model_key": None,
                       "symptom": "Speedometer ki sui hil rahi hai", "cause": "Cable dheeli", "status": "unverified",
                       "source": "captured", "sources": ["https://example.com/speedo"], "created_at": None,
                       "in_review": True, "counts_simulated": False}]


@pytest.mark.asyncio
async def test_screens_see_the_writes_as_soon_as_turn_end_arrives(client, db):
    """turn_end comes only after the outcome and the billed job are saved: refetch then, no polling."""
    from conftest import say

    from app import main as main_mod

    m = main_mod.manager
    job_id, _, _ = await m.create("bike", "hinglish", None)
    first, last = _hero_turns()
    for text in first:
        await say(m, job_id, text)
    for _ in range(6):
        _, end, _ = await say(m, job_id, "ho gaya")
        if end["phase"] == "confirm":
            break
    _, end, _ = await say(m, job_id, last[0])                       # "haan chal gayi": outcome recorded
    assert end["saved"] == {"outcome": True}
    spark = next(f for f in (await client.get("/api/fixes")).json()["fixes"] if f["symptom"].startswith("Bike start"))
    assert spark["confirmations"] == 24 and spark["counts_simulated"]   # 23 -> 24, still labelled simulated
    for text in last[1:]:
        await say(m, job_id, text)
    _, end, bill = await say(m, job_id, "haan")
    assert bill and end["saved"] == {"job": True}
    other, _, _ = await m.create("bike", "hinglish", None)             # opened, nothing said: not listed

    body = (await client.get("/api/jobs")).text                          # no drain(): already saved
    jobs = json.loads(body)["jobs"]
    assert [j["id"] for j in jobs] == [job_id]
    j = jobs[0]
    assert j["status"] == "billed" and j["bill"]["total"] == 150 and j["vehicle"]
    assert j["share_link"].startswith("https://wa.me/?text=")
    for digits in ("98765", "43210", "3210"):                           # no customer identifier anywhere
        assert digits not in body
    assert other not in body
    assert (await client.get("/api/jobs", params={"status": "all"})).status_code == 200


@pytest.mark.asyncio
async def test_list_screens_fail_soft_and_can_be_switched_off(client, db, monkeypatch):
    from app.config import settings

    async def boom(*a, **k):
        raise RuntimeError("database down")

    monkeypatch.setattr(db, "list_fixes", boom)
    monkeypatch.setattr(db, "list_jobs", boom)
    assert (await client.get("/api/fixes")).status_code == 503
    assert (await client.get("/api/jobs")).status_code == 503

    object.__setattr__(settings, "demo_lists", False)
    try:
        assert (await client.get("/api/fixes")).status_code == 404
        assert (await client.get("/api/jobs")).status_code == 404
    finally:
        object.__setattr__(settings, "demo_lists", True)


@pytest.mark.asyncio
async def test_api_root_points_to_the_app(client):
    r = await client.get("/")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    assert "RepairVerse API is running" in r.text and "http://localhost:5173" in r.text
    assert (await client.head("/")).status_code == 200  # checkers that probe with HEAD see a live page too
