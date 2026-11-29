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
import re
import uuid
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field, field_validator

from app.config import settings
from app.graph import rules
from app.graph.nodes import _wa_link
from app.limits import RateLimiter, client_ip
from app.services.db import get_db
from app.sessions import JobManager, StaleTurn, TurnLimit, UnknownJob, check_token

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("repairverse")

manager = JobManager()
job_limiter = RateLimiter(settings.jobs_per_ip_per_hour, 3600)
turn_limiter = RateLimiter(settings.turns_per_ip_per_minute, 60)
read_limiter = RateLimiter(120, 60)  # list screens (repair memory, jobs)


async def _janitor() -> None:
    while True:
        await asyncio.sleep(600)
        evicted = manager.evict_idle()
        job_limiter.sweep()
        turn_limiter.sweep()
        read_limiter.sweep()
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


_ROOT_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><title>RepairVerse API</title>
<meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="font-family:system-ui,sans-serif;max-width:36rem;margin:3rem auto;padding:0 1rem;line-height:1.5">
<h1>RepairVerse API is running</h1>
<p>This port is the API that the app talks to. <b>Open the app:</b></p>
<ul><li>Docker: <a href="http://localhost:5173">http://localhost:5173</a></li>
<li>Live: <a href="https://repairverse-five.vercel.app">repairverse-five.vercel.app</a></li></ul>
<p>API: <a href="/docs">/docs</a> · <a href="/health">/health</a> · <a href="/ready">/ready</a></p>
</body></html>"""


@app.api_route("/", methods=["GET", "HEAD"], include_in_schema=False, response_class=HTMLResponse)
async def root():
    """Whoever opens the API port in a browser gets a pointer to the app, not a bare 404."""
    return _ROOT_PAGE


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


# --- Read-only screens: repair memory and jobs ------------------------------------------------------
# No login in this demo, so these lists are for synthetic demo data only (DEMO_LISTS, on by default):
# no phone numbers or other customer identifiers in any field or in the WhatsApp text. Real customer
# records would need authentication and per-garage ownership checks first.

_FIX_STATUSES = {"live": ["demo", "verified"], "review": ["unverified"], "all": ["demo", "verified", "unverified"]}
_JOB_STATUSES = {"billed": ["billed"], "open": ["open"], "all": ["open", "fixed", "billed", "abandoned"]}


def _read_allowed(request: Request) -> None:
    if not settings.demo_lists:
        raise HTTPException(404, "Not available on this deployment.")
    if not read_limiter.allow(client_ip(request)):
        raise HTTPException(429, "Too many requests. Slow down a little.")


def _clean(text: str | None) -> str | None:
    """Public lists keep no part of a phone number, not even the last digits stored state keeps."""
    if not text:
        return text
    return re.sub(r"\*{3,}\d{0,4}", "[number removed]", rules.redact_phones(text, keep_last=0))


def _model_key(model: str | None) -> str | None:
    """Any way of naming a model maps to the key stored in the database ("Splendor Plus" -> splendor)."""
    if not model:
        return None
    key, _ = rules.detect_model(model)
    return key or "_".join(rules.normalise(model).split())[:40] or None


def _fix_view(r: dict) -> dict:
    base = {"id": r["id"], "trade": r.get("trade"), "model": r.get("model"), "model_key": r.get("model_key"),
            "symptom": _clean(r.get("symptom")), "cause": _clean(r.get("cause")), "status": r.get("status"),
            "source": r.get("source"), "sources": r.get("sources") or [], "created_at": r.get("created_at")}
    if r.get("status") == "unverified":
        # Not reviewed: summary, sources and a badge only, never steps a mechanic could follow.
        return base | {"in_review": True, "counts_simulated": False}
    return base | {"checks": r.get("checks") or [], "steps": r.get("steps") or [], "parts": r.get("parts") or [],
                   "labour_inr": r.get("labour_inr"), "safety_tags": r.get("safety_tags") or [],
                   "confirmations": r.get("confirmations") or 0, "failures": r.get("failures") or 0,
                   "counts_simulated": r.get("status") == "demo",  # seed numbers: label them on screen
                   "in_review": False}


@app.get("/api/fixes")
async def repair_memory(request: Request, trade: Literal["bike", "ac"] | None = None, model: str | None = None,
                        status: Literal["live", "review", "all"] = "live", q: str | None = None,
                        limit: int = Query(50, ge=1, le=200)):
    """Repair memory. Default: the fixes used for live guidance (status=live)."""
    _read_allowed(request)
    query = rules.normalise(q)[:60] if q else None
    try:
        rows = await get_db().list_fixes(trade, _model_key(model), _FIX_STATUSES[status], query or None, limit)
    except Exception as e:
        log.warning("repair memory read failed: %s", e)
        raise HTTPException(503, "Repair memory is unavailable right now. Try again shortly.") from None
    return {"fixes": [_fix_view(r) for r in rows]}


@app.get("/api/jobs")
async def jobs_list(request: Request, status: Literal["billed", "open", "all"] = "billed",
                    limit: int = Query(20, ge=1, le=100)):
    """Jobs and bills, newest first. Jobs where the mechanic never said anything are skipped."""
    _read_allowed(request)
    try:
        rows = await get_db().list_jobs(_JOB_STATUSES[status], min(limit * 3, 300))
    except Exception as e:
        log.warning("jobs read failed: %s", e)
        raise HTTPException(503, "Jobs are unavailable right now. Try again shortly.") from None
    out = []
    for r in rows:
        st = r.get("state") or {}
        complaint = _clean(r.get("complaint") or st.get("complaint"))
        if not complaint:
            continue
        b = r.get("bill") or (st.get("bill") if r.get("status") == "billed" else None)
        bill = {"parts": [{"name": _clean(p.get("name")), "price": p.get("price")} for p in b.get("parts") or []],
                "labour": b.get("labour"), "total": b.get("total")} if b else None
        vehicle = _clean(r.get("vehicle_model") or st.get("model_name"))
        diagnosis = _clean(r.get("diagnosis") or st.get("diagnosis"))
        out.append({"id": r["id"], "trade": r.get("trade"), "status": r.get("status"), "phase": st.get("phase"),
                    "vehicle": vehicle, "complaint": complaint, "diagnosis": diagnosis, "bill": bill,
                    "created_at": r.get("created_at"), "closed_at": r.get("closed_at"),
                    # no customer number anywhere: WhatsApp opens and the mechanic picks the contact
                    "share_link": _wa_link({"model_name": vehicle, "fix": {"cause": diagnosis}}, bill, None) if bill else None})
        if len(out) >= limit:
            break
    return {"jobs": out}
