"""Capture agent: runs off the live path. Turns verified outcomes into knowledge (audit C3).

- A repair the mechanic explicitly confirmed (or rejected) with a known fix -> one outcome row
  per (job, fix): +1 confirmation or +1 failure, idempotent in the database.
- A repair done with LLM-proposed custom steps -> summarised into a fix record with
  status 'unverified'. Unverified fixes are NEVER used for live guidance until reviewed.
- The bill closes the job record separately (invoice != repair verification).
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging

from pydantic import ValidationError

from app.graph import rules
from app.graph.prompts import capture_messages
from app.graph.schemas import CapturedFix
from app.services.db import get_db
from app.services.embed import embed
from app.services.llm import get_llm

log = logging.getLogger(__name__)


async def _retry(fn, *args, attempts: int = 2):
    for i in range(attempts):
        try:
            return await fn(*args)
        except Exception as e:  # network blips: one retry, then give up loudly
            if i == attempts - 1:
                raise
            log.warning("retrying %s after: %s", getattr(fn, "__name__", fn), e)
            await asyncio.sleep(0.5)


async def record_outcome(state: dict, record: dict) -> bool:
    """True once the outcome is in the database (idempotent per job and fix)."""
    fix_id = record.get("fix_id")
    if not fix_id or not state.get("job_id"):
        return False
    try:
        res = await _retry(get_db().record_outcome, state["job_id"], fix_id, state.get("mechanic_id"),
                           bool(record.get("success")))
        log.info("outcome job=%s fix=%s success=%s -> %s", state["job_id"], fix_id, record.get("success"), res)
        return True
    except Exception as e:
        log.warning("record_outcome failed: %s", e)
        return False


async def capture_new_fix(state: dict) -> str | None:
    """Summarise a repair done with custom steps into an UNVERIFIED fix (review queue)."""
    fix = state.get("fix") or {}
    if fix.get("id") or not fix.get("steps"):
        return None
    try:
        data = await get_llm().json(capture_messages(state), background=True)
        captured = CapturedFix.model_validate(data)
    except ValidationError as e:
        log.warning("capture: invalid summary, not stored: %s", e.errors()[:3])
        return None
    except Exception as e:
        log.warning("capture: summary failed: %s", e)
        return None
    row = {
        "trade": state.get("trade") or "bike",
        "model": state.get("model_name"),
        "model_key": state.get("model_key"),
        **captured.model_dump(),
        "parts": [p.model_dump() for p in captured.parts],
        "labour_inr": (state.get("bill") or {}).get("labour"),
        "confirmations": 1,
        "status": "unverified",
        "source": "captured",
        "created_by": state.get("mechanic_id"),
    }
    row["embedding"] = await embed(f"{row['symptom']} {row['symptom_aliases']} {row['cause']}", "RETRIEVAL_DOCUMENT")
    try:
        fix_id = await _retry(get_db().insert_fix, row)
        log.info("capture: unverified fix %s queued for review (job %s)", fix_id, state.get("job_id"))
        return fix_id
    except Exception as e:
        log.warning("capture: insert failed: %s", e)
        return None


async def close_job(state: dict) -> bool:
    """True once the billed job (masked phone only) is in the database."""
    fix = state.get("fix") or {}
    bill = state.get("bill") or {}
    try:
        await _retry(get_db().update_job, state["job_id"], {
            "status": "billed",
            "closed_at": dt.datetime.now(dt.timezone.utc).isoformat(),
            "matched_fix_id": fix.get("id"),
            "diagnosis": rules.redact_phones(state.get("diagnosis") or fix.get("cause") or "", keep_last=0) or None,
            "vehicle_model": state.get("model_name"),
            "complaint": rules.redact_phones(state.get("complaint") or "", keep_last=0) or None,  # no customer number
            "bill": bill,                       # phone already masked in state
            "customer_phone": bill.get("phone"),  # masked: ******3210
        })
        return True
    except Exception as e:
        log.warning("close_job failed: %s", e)
        return False
