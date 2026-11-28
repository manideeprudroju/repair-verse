"""Runs turns for a job.

Audit fixes in this file:
- C5 idempotency: every turn carries a client request_id and the expected turn number. A repeated
  request_id replays the same events; a stale turn number is rejected. A retried "ho gaya" can
  never advance two steps.
- Disconnects: a turn runs as its own task, independent of the HTTP stream. If the phone drops
  the connection, the turn still completes, is saved, and can be replayed by request_id.
- C4 restarts: state, its version (turn) and the last turn's replay data are saved in one row
  update BEFORE turn_end, and restored on demand. Customer numbers are redacted before saving.
- L1: pre-computed haan/nahi answers are only awaited for a clear haan/nahi, for at most 350 ms;
  otherwise the speculation is cancelled.
- L3: the greeting does not wait for the database.
- L7: idle jobs are evicted from memory (they stay restorable from Supabase).
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import secrets
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

from app.capture import capture_new_fix, close_job, record_outcome
from app.config import settings
from app.graph import rules
from app.graph.build import build_graph
from app.graph.nodes import vet_branches
from app.graph.prompts import extend_messages, line
from app.graph.schemas import BranchPair
from app.graph.state import SCRATCH_KEYS
from app.services.db import StaleWrite, get_db
from app.services.llm import Busy, get_llm

log = logging.getLogger(__name__)
PRECOMPUTE_WAIT_S = 0.35
_SECRET = (settings.job_token_secret or secrets.token_hex(32)).encode()
if not settings.job_token_secret:
    log.warning("JOB_TOKEN_SECRET not set: job tokens will not survive a restart")


class UnknownJob(Exception):
    pass


class StaleTurn(Exception):
    def __init__(self, current_turn: int):
        super().__init__(f"expected turn {current_turn + 1}")
        self.current_turn = current_turn


class TurnLimit(Exception):
    pass


@dataclass
class TurnRun:
    request_id: str
    events: list[dict] = field(default_factory=list)
    done: bool = False
    cond: asyncio.Condition = field(default_factory=asyncio.Condition)


@dataclass
class Job:
    job_id: str
    trade: str
    lang: str
    mechanic_id: str | None
    turn: int = 0                          # completed turns
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    precompute: tuple[int, asyncio.Task] | None = None
    runs: dict[str, TurnRun] = field(default_factory=dict)  # recent request_ids -> results
    inflight: int = 0
    last_seen: float = field(default_factory=time.monotonic)
    created: asyncio.Task | None = None    # background insert of the job row
    closed: bool = False


def token_for(job_id: str) -> str:
    return hmac.new(_SECRET, job_id.encode(), hashlib.sha256).hexdigest()[:32]


def check_token(job_id: str, token: str | None) -> bool:
    return bool(token) and hmac.compare_digest(token_for(job_id), token)


def _redact(obj):
    """Deep-redact customer phone numbers before anything is written to the database."""
    if isinstance(obj, str):
        return rules.redact_phones(obj)
    if isinstance(obj, list):
        return [_redact(x) for x in obj]
    if isinstance(obj, dict):
        return {k: _redact(v) for k, v in obj.items()}
    return obj


def _persistable(state: dict) -> dict:
    return _redact({k: v for k, v in state.items() if k not in SCRATCH_KEYS})


class JobManager:
    def __init__(self) -> None:
        self.graph = build_graph()
        self.jobs: dict[str, Job] = {}
        self._background: set[asyncio.Task] = set()
        self._restore_lock = asyncio.Lock()

    def _spawn(self, coro) -> asyncio.Task:
        task = asyncio.create_task(coro)
        self._background.add(task)
        task.add_done_callback(self._background.discard)
        return task

    def _cfg(self, job_id: str) -> dict:
        return {"configurable": {"thread_id": job_id}}

    async def state(self, job_id: str) -> dict:
        return (await self.graph.aget_state(self._cfg(job_id))).values

    # ------------------------------------------------------------------ jobs
    async def create(self, trade: str, lang: str, mechanic_id: str | None) -> tuple[str, str, str]:
        job_id = str(uuid.uuid4())
        greeting = line(f"greet_{trade}", lang)
        init = {"job_id": job_id, "trade": trade, "lang": lang, "mechanic_id": mechanic_id, "phase": "intake",
                "turn": 0, "history": [{"role": "assistant", "text": greeting}], "last_say": greeting, "warned": []}
        await self.graph.aupdate_state(self._cfg(job_id), init, as_node="finalize")
        job = Job(job_id, trade, lang, mechanic_id)
        self.jobs[job_id] = job
        job.created = self._spawn(self._create_record(job_id, trade, lang, mechanic_id, init))
        return job_id, greeting, token_for(job_id)

    async def _create_record(self, job_id, trade, lang, mechanic_id, init) -> None:
        db = get_db()
        for attempt in range(3):
            try:
                await db.create_job(job_id, trade, lang, mechanic_id, _persistable(init))
                return
            except Exception as e:
                log.warning("create_job %s attempt %d failed: %s", job_id, attempt + 1, e)
                await asyncio.sleep(0.5 * (attempt + 1))
        log.error("job %s runs in degraded mode: no database record", job_id)

    async def get_job(self, job_id: str) -> Job:
        job = self.jobs.get(job_id)
        if job:
            return job
        async with self._restore_lock:  # restore once even if two requests race
            if job_id in self.jobs:
                return self.jobs[job_id]
            try:
                rec = await get_db().load_job(job_id)
            except Exception as e:
                log.warning("load_job failed: %s", e)
                rec = None
            if not rec or not rec.get("state"):
                raise UnknownJob(job_id)
            state = rec["state"]
            card = state.get("jobcard") or {}
            if card.get("stage") == "approve" and "*" in str(card.get("phone") or ""):
                # The saved number is redacted: ask for it again rather than bill a masked number.
                state["jobcard"] = dict(card, stage="phone", phone=None)
                state["expects"] = "phone"
            await self.graph.aupdate_state(self._cfg(job_id), state, as_node="finalize")
            job = Job(job_id, rec["trade"], rec["lang"], rec.get("mechanic_id"), turn=int(rec.get("turn") or 0))
            job.closed = state.get("phase") == "done"
            if rec.get("last_request_id") and rec.get("last_events"):
                job.runs[rec["last_request_id"]] = TurnRun(rec["last_request_id"], events=list(rec["last_events"]),
                                                           done=True)
            self.jobs[job_id] = job
            log.info("restored job %s at turn %d", job_id, job.turn)
            return job

    def evict_idle(self) -> int:
        cutoff = time.monotonic() - settings.job_idle_ttl_s
        stale = [jid for jid, j in self.jobs.items() if j.last_seen < cutoff and not j.inflight and not j.lock.locked()]
        for jid in stale:
            self.jobs.pop(jid, None)  # state stays in Supabase; restored on the next request
        return len(stale)

    # ----------------------------------------------------------------- turns
    async def submit(self, job_id: str, text: str, request_id: str, expected_turn: int) -> TurnRun:
        """request_id and expected_turn are required: a retry must reuse its request_id (replayed,
        never re-run) and a turn number that is not exactly the next one is rejected."""
        job = await self.get_job(job_id)
        job.last_seen = time.monotonic()
        if request_id in job.runs:
            return job.runs[request_id]  # retry of the same utterance: replay, never re-run
        if expected_turn != job.turn + 1 + job.inflight:
            raise StaleTurn(job.turn)
        if job.turn >= settings.max_turns_per_job:
            raise TurnLimit()
        run = TurnRun(request_id)
        job.runs[request_id] = run
        while len(job.runs) > 8:
            job.runs.pop(next(iter(job.runs)))
        job.inflight += 1
        self._spawn(self._execute(job, run, text))
        return run

    async def replay(self, run: TurnRun) -> AsyncIterator[dict]:
        """Stream a run's events: live while it runs, from the cache afterwards."""
        i = 0
        while True:
            async with run.cond:
                while i >= len(run.events) and not run.done:
                    await run.cond.wait()
                batch, i = run.events[i:], len(run.events)
                finished = run.done
            for ev in batch:
                yield ev
            if finished and i >= len(run.events):
                return

    async def _push(self, run: TurnRun, ev: dict) -> None:
        async with run.cond:
            run.events.append(ev)
            run.cond.notify_all()

    async def _execute(self, job: Job, run: TurnRun, text: str) -> None:
        t0 = time.perf_counter()
        try:
            async with job.lock:
                lock_wait_ms = int((time.perf_counter() - t0) * 1000)
                cfg = self._cfg(job.job_id)
                st = await self.state(job.job_id)
                turn_no = st.get("turn", 0) + 1
                inp = {"utterance": text, "turn": turn_no, "history": [{"role": "mechanic", "text": text}],
                       "streamed": None, "events": None, "blocked": None, "route": "", "needs_precompute": False,
                       "llm_calls": 0, "record": None, "timings": {}}
                await self._use_speculation(job, st, text, inp)

                first_say_ms = None
                async for ev in self.graph.astream(inp, cfg, stream_mode="custom"):
                    if ev.get("type") == "say" and first_say_ms is None:
                        first_say_ms = int((time.perf_counter() - t0) * 1000)
                    await self._push(run, ev)

                final = await self.state(job.job_id)
                turn_done = final.get("turn", turn_no)
                timings = final.get("timings") or {}
                fix = final.get("fix") or {}
                turn_end = {
                    "type": "turn_end", "turn": turn_done, "phase": final.get("phase"), "expects": final.get("expects"),
                    "route": final.get("route"), "llm_calls": final.get("llm_calls", 0),
                    "first_say_ms": first_say_ms, "lock_wait_ms": lock_wait_ms,
                    "recall_ms": timings.get("recall_ms"), "llm_first_token_ms": timings.get("llm_first_token_ms"),
                    "research_ms": timings.get("research_ms"), "model": final.get("model_name"),
                    "fix": fix.get("cause"), "fix_status": fix.get("status"),
                    "step": final.get("step_idx") if final.get("phase") == "guide" else None,
                    "steps": len(fix.get("steps") or []) or None, "persisted": True,
                }
                # Records the screens read (repair memory, jobs list) are written before turn_end too,
                # so a UI that refetches on turn_end sees them (bounded: a slow write finishes later).
                turn_end["saved"] = await self._record_writes(job, final)
                # Durability (audit follow-up): state + version + replay data are written in ONE row
                # update and awaited BEFORE turn_end. Validated speech has already streamed.
                turn_end["total_ms"] = int((time.perf_counter() - t0) * 1000)
                turn_end["persisted"] = await self._persist(job, final, run.request_id, run.events + [turn_end])
                job.turn = turn_done
                turn_end["total_ms"] = int((time.perf_counter() - t0) * 1000)
                self._after_turn(job, final, text, turn_end["total_ms"])
                await self._push(run, turn_end)
        except Exception:
            log.exception("turn failed for job %s", job.job_id)
            await self._push(run, {"type": "error", "message": "turn failed"})
        finally:
            job.inflight = max(0, job.inflight - 1)
            async with run.cond:
                run.done = True
                run.cond.notify_all()

    async def _use_speculation(self, job: Job, st: dict, text: str, inp: dict) -> None:
        spec, job.precompute = job.precompute, None
        if not spec:
            return
        answers_turn, task = spec
        usable = (answers_turn == st.get("turn") and st.get("expects") == "yes_no" and not st.get("pending")
                  and rules.classify(text) in (rules.YES, rules.NO))
        if not usable:
            task.cancel()
            return
        try:
            branches = await asyncio.wait_for(asyncio.shield(task), PRECOMPUTE_WAIT_S)
            if branches:
                inp["pending"] = branches
        except asyncio.TimeoutError:
            task.cancel()  # not ready in budget: the live LLM call is faster than waiting
        except Exception as e:
            log.warning("speculation unusable: %s", e)

    async def _persist(self, job: Job, final: dict, request_id: str, events: list[dict]) -> bool:
        if job.created and not job.created.done():
            try:
                await asyncio.wait_for(asyncio.shield(job.created), 5)
            except Exception:
                pass
        snapshot = _persistable(final)
        replay = _redact(events)
        for attempt in range(3):
            try:
                await get_db().save_job(job.job_id, snapshot, final.get("turn", 0), request_id, replay)
                return True
            except StaleWrite as e:
                log.error("save_job refused: %s", e)
                return False
            except Exception as e:
                log.warning("save_job %s attempt %d failed: %s", job.job_id, attempt + 1, e)
                await asyncio.sleep(0.3 * (attempt + 1))
        return False

    async def _record_writes(self, job: Job, final: dict) -> dict:
        """Outcome (+1 confirmation / failure) and the billed job, awaited up to RECORD_WRITE_TIMEOUT_S.
        Returns {"outcome": bool, "job": bool} for the writes this turn needed; a write still running
        at the deadline keeps going in the background and reports False here."""
        tasks: dict[str, asyncio.Task] = {}
        record = final.get("record") or {}
        if record.get("fix_id"):
            tasks["outcome"] = self._spawn(record_outcome(final, record))
        if final.get("phase") == "done" and not job.closed:
            job.closed = True
            tasks["job"] = self._spawn(close_job(final))
        if not tasks:
            return {}
        await asyncio.wait(tasks.values(), timeout=settings.record_write_timeout_s)
        return {k: t.done() and not t.cancelled() and t.exception() is None and t.result() is True
                for k, t in tasks.items()}

    def _after_turn(self, job: Job, final: dict, text: str, total_ms: int) -> None:
        if final.get("needs_precompute"):
            job.precompute = (final.get("turn"), self._spawn(self._precompute(final)))
        record = final.get("record")
        if record and not record.get("fix_id") and record.get("success") and record.get("custom"):
            self._spawn(capture_new_fix(final))  # an LLM summary: slow, stays in the background
        self._spawn(self._log(job.job_id, final.get("turn"), text, final, total_ms))

    async def _precompute(self, state: dict) -> dict | None:
        try:
            data = await get_llm().json(extend_messages(state), max_tokens=400, background=True, skip_if_busy=True)
            pair = BranchPair.model_validate(data)
            return vet_branches(state, pair.yes, pair.no, state.get("question", ""))
        except Busy:
            return None
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("precompute failed: %s", e)
            return None

    async def _log(self, job_id: str, turn_no: int | None, text: str, final: dict, total_ms: int) -> None:
        try:
            await get_db().log_turns([
                {"job_id": job_id, "turn_no": turn_no, "role": "mechanic", "text": rules.redact_phones(text),
                 "route": None, "latency_ms": None},  # PostgREST bulk inserts need the same keys in every row
                {"job_id": job_id, "turn_no": turn_no, "role": "assistant",
                 "text": rules.redact_phones(" ".join(final.get("streamed") or [])) or "-", "route": final.get("route"),
                 "latency_ms": total_ms},
            ])
        except Exception as e:
            log.warning("turn log failed: %s", e)

    async def drain(self) -> None:
        """Let background work finish (tests, shutdown)."""
        while True:
            pending = [t for t in self._background if not t.done()]
            if not pending:
                return
            await asyncio.gather(*pending, return_exceptions=True)
