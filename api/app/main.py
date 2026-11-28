"""RepairVerse API.

GET  /health                   -> liveness (the process is up)
GET  /ready                    -> readiness (database reachable, model key configured)
POST /api/jobs                 -> start a job: {job_id, job_token, greeting, turn: 0}
POST /api/jobs/{job_id}/turn   -> one utterance; header X-Job-Token; body {text, request_id, turn} (all required)
     server-sent events stream back:
       {"type": "say", "text": ...}      speak this sentence now
       {"type": "bill", ...}             bill + WhatsApp link
       {"type": "turn_end", ...}         turn, phase, expects, route, timings
       {"type": "error", ...}            the turn failed; the job is still open
GET  /api/jobs/{job_id}        -> snapshot (header X-Job-Token)
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field, field_validator

from app.config import settings
from app.limits import RateLimiter, client_ip
from app.services.db import get_db
from app.sessions import JobManager, StaleTurn, TurnLimit, UnknownJob, check_token

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("repairverse")

manager = JobManager()
job_limiter = RateLimiter(settings.jobs_per_ip_per_hour, 3600)
turn_limiter = RateLimiter(settings.turns_per_ip_per_minute, 60)


async def _janitor() -> None:
    while True:
        await asyncio.sleep(600)
        evicted = manager.evict_idle()
        job_limiter.sweep()
        turn_limiter.sweep()
        if evicted:
            log.info("evicted %d idle jobs from memory", evicted)


@asynccontextmanager
async def lifespan(_: FastAPI):
    task = asyncio.create_task(_janitor())
    yield
    task.cancel()
    await get_db().aclose()


app = FastAPI(title="RepairVerse API", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origins, allow_methods=["GET", "POST"],
                   allow_headers=["Content-Type", "X-Job-Token"])


class NewJob(BaseModel):
    trade: Literal["bike", "ac"] = "bike"
    lang: Literal["hinglish", "bangla", "english"] = "hinglish"


class Turn(BaseModel):
    text: str = Field(min_length=1, max_length=500)
    request_id: str = Field(max_length=64)   # required: reuse it when retrying the same utterance
    turn: int = Field(ge=1)                  # required: the last turn_end.turn + 1

    @field_validator("text")
    @classmethod
    def _text(cls, v: str) -> str:
        v = " ".join(v.split())
        if not v:
            raise ValueError("text is empty")
        return v

    @field_validator("request_id")
    @classmethod
    def _rid(cls, v: str) -> str:
        uuid.UUID(v)  # must be a UUID
        return v


def _llm_configured() -> bool:
    from app.services.llm import PROVIDERS

    if settings.llm_provider == "fake":
        return True
    key_attr = PROVIDERS.get(settings.llm_provider, (None, None, ""))[2]
    return bool(key_attr and getattr(settings, key_attr, ""))


@app.get("/health")
async def health():
    from app.services.llm import PROVIDERS

    model = settings.llm_model or PROVIDERS.get(settings.llm_provider, ("", "fake"))[1]
    return {"ok": True, "llm": settings.llm_provider, "model": model,
            "db": "supabase" if settings.supabase_url else "memory", "embeddings": bool(settings.gemini_api_key),
            "research": bool(settings.tavily_api_key)}


@app.get("/ready")
async def ready():
    checks = {"llm_key": _llm_configured(), "embeddings": bool(settings.gemini_api_key)}
    try:
        checks["db"] = await asyncio.wait_for(get_db().ready(), 4)
    except Exception as e:
        log.warning("readiness: db check failed: %s", e)
        checks["db"] = False
    ok = checks["llm_key"] and checks["db"]
    return JSONResponse({"ready": ok, **checks}, status_code=200 if ok else 503)


@app.post("/api/jobs")
async def new_job(body: NewJob, request: Request):
    if not job_limiter.allow(client_ip(request)):
        raise HTTPException(429, "Too many new jobs from this device. Try again later.")
    if len(manager.jobs) >= settings.max_active_jobs:
        manager.evict_idle()
        if len(manager.jobs) >= settings.max_active_jobs:
            raise HTTPException(503, "Server is busy. Try again in a minute.")
    # Mechanic identity is decided by the server, never taken from the client (audit C7).
    job_id, greeting, token = await manager.create(body.trade, body.lang, settings.default_mechanic_id)
    return {"job_id": job_id, "job_token": token, "greeting": greeting, "turn": 0}


@app.post("/api/jobs/{job_id}/turn")
async def turn(job_id: str, body: Turn, request: Request, x_job_token: str | None = Header(default=None)):
    if not check_token(job_id, x_job_token):
        raise HTTPException(401, "Missing or wrong X-Job-Token for this job.")
    if not turn_limiter.allow(client_ip(request)):
        raise HTTPException(429, "Too many requests. Slow down a little.")
    try:
        run = await manager.submit(job_id, body.text, body.request_id, body.turn)
    except UnknownJob:
        raise HTTPException(404, "Unknown job. Start a new job.") from None
    except StaleTurn as e:
        return JSONResponse({"detail": "Stale or out-of-order turn. Resync and resend.", "turn": e.current_turn},
                            status_code=409)
    except TurnLimit:
        raise HTTPException(429, "This job has too many turns. Start a new job.") from None

    async def events():
        async for ev in manager.replay(run):
            yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/api/jobs/{job_id}")
async def job_state(job_id: str, x_job_token: str | None = Header(default=None)):
    if not check_token(job_id, x_job_token):
        raise HTTPException(401, "Missing or wrong X-Job-Token for this job.")
    try:
        job = await manager.get_job(job_id)
    except UnknownJob:
        raise HTTPException(404, "Unknown job") from None
    st = await manager.state(job_id)
    keep = ("phase", "expects", "model_name", "complaint", "diagnosis", "step_idx", "bill", "history", "facts")
    last_rid = next((rid for rid, r in reversed(job.runs.items()) if r.done), None)
    snap = {k: st.get(k) for k in keep} | {"turn": job.turn, "inflight": job.inflight, "last_request_id": last_rid,
                                           "fix": (st.get("fix") or {}).get("cause"),
                                           "candidates": [c["symptom"] for c in st.get("candidates") or []]}
    return snap
