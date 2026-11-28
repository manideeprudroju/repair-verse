"""Data access. SupabaseDB talks to PostgREST with the service-role key; MemoryDB is an offline
stand-in loaded from app/data/seed_fixes.json (same rows as supabase/seed.sql) and mirrors the
SQL rules (status filter, relevance gate, idempotent outcomes) closely enough for tests."""

from __future__ import annotations

import datetime as dt
import json
import logging
import math
import re
from pathlib import Path
from typing import Any, Protocol

import httpx

from app.config import settings

log = logging.getLogger(__name__)
LIVE_STATUSES = ("demo", "verified")


class StaleWrite(Exception):
    """A save lost the optimistic-concurrency check (or the row is missing)."""


class DB(Protocol):
    async def match_fixes(self, query_text: str, embedding: list[float] | None, trade: str,
                          model_key: str | None, exclude_ids: list[str], k: int = 5) -> list[dict]: ...
    async def create_job(self, job_id: str, trade: str, lang: str, mechanic_id: str | None,
                         state: dict | None = None) -> None: ...
    async def update_job(self, job_id: str, values: dict) -> None: ...
    async def save_job(self, job_id: str, state: dict, turn: int, last_request_id: str | None = None,
                       last_events: list | None = None) -> None: ...
    async def load_job(self, job_id: str) -> dict | None: ...
    async def log_turns(self, rows: list[dict]) -> None: ...
    async def record_outcome(self, job_id: str, fix_id: str, mechanic_id: str | None, success: bool) -> dict: ...
    async def insert_fix(self, row: dict) -> str | None: ...
    async def list_fixes(self, trade: str | None, model_key: str | None, statuses: list[str],
                         q: str | None, limit: int) -> list[dict]: ...
    async def list_jobs(self, statuses: list[str], limit: int) -> list[dict]: ...
    async def ready(self) -> bool: ...
    async def aclose(self) -> None: ...


FIX_LIST_COLUMNS = ("id,trade,model,model_key,symptom,cause,checks,steps,parts,labour_inr,safety_tags,"
                    "confirmations,failures,status,source,sources,created_at")
JOB_LIST_COLUMNS = "id,trade,status,vehicle_model,complaint,diagnosis,bill,state,created_at,closed_at"


def _auth_headers(key: str) -> dict:
    """New secret keys (sb_secret_...) are not JWTs and go on `apikey` only; a legacy service_role
    key is a JWT and is also sent as the bearer token, as before."""
    headers = {"apikey": key, "Content-Type": "application/json"}
    if key.startswith("eyJ"):
        headers["Authorization"] = f"Bearer {key}"
    return headers


class SupabaseDB:
    def __init__(self) -> None:
        key = settings.supabase_service_key
        self.client = httpx.AsyncClient(
            base_url=f"{settings.supabase_url}/rest/v1",
            headers=_auth_headers(key),
            timeout=httpx.Timeout(5.0, connect=3.0),
        )

    async def _rpc(self, fn: str, params: dict) -> Any:
        r = await self.client.post(f"/rpc/{fn}", json=params)
        r.raise_for_status()
        return r.json()

    async def match_fixes(self, query_text, embedding, trade, model_key, exclude_ids, k=5):
        params = {"query_text": query_text, "query_embedding": embedding, "p_trade": trade,
                  "p_model_key": model_key, "exclude_ids": exclude_ids, "match_count": k,
                  "min_similarity": settings.recall_min_similarity}
        return await self._rpc("match_fixes", params)

    async def create_job(self, job_id, trade, lang, mechanic_id, state=None):
        r = await self.client.post("/jobs", json={"id": job_id, "trade": trade, "lang": lang, "mechanic_id": mechanic_id,
                                                  "state": state, "turn": 0})
        r.raise_for_status()

    async def update_job(self, job_id, values):
        r = await self.client.patch("/jobs", params={"id": f"eq.{job_id}"}, json=values)
        r.raise_for_status()

    async def save_job(self, job_id, state, turn, last_request_id=None, last_events=None):
        """One atomic row update: state + version (turn) + replay data. The `turn=lt.` filter is an
        optimistic-concurrency guard: an older writer can never overwrite a newer turn."""
        now = dt.datetime.now(dt.timezone.utc).isoformat()
        body = {"state": state, "turn": turn, "updated_at": now, "last_request_id": last_request_id,
                "last_events": last_events}
        r = await self.client.patch("/jobs", params={"id": f"eq.{job_id}", "turn": f"lt.{turn}"}, json=body,
                                    headers={"Prefer": "return=representation"})
        r.raise_for_status()
        if r.json():
            return
        existing = await self.load_job(job_id)
        if existing is None:  # the create failed earlier (degraded mode): heal by inserting the row now
            c = await self.client.post("/jobs", json={"id": job_id, "trade": state.get("trade") or "bike",
                                                      "lang": state.get("lang") or "hinglish",
                                                      "mechanic_id": state.get("mechanic_id"), **body})
            c.raise_for_status()
            return
        raise StaleWrite(f"job {job_id} is already at turn {existing.get('turn')}, refusing turn {turn}")

    async def load_job(self, job_id):
        r = await self.client.get("/jobs", params={"id": f"eq.{job_id}",
                                                   "select": "id,trade,lang,mechanic_id,state,turn,last_request_id,last_events"})
        r.raise_for_status()
        rows = r.json()
        return rows[0] if rows else None

    async def list_fixes(self, trade, model_key, statuses, q, limit):
        params = {"select": FIX_LIST_COLUMNS, "status": f"in.({','.join(statuses)})",
                  "order": "confirmations.desc,created_at.desc", "limit": str(limit)}
        if trade:
            params["trade"] = f"eq.{trade}"
        if model_key:  # this model's fixes plus the ones for any model
            params["or"] = f"(model_key.eq.{model_key},model_key.is.null)"
        if q:
            params["and"] = f"(or(symptom.ilike.*{q}*,symptom_aliases.ilike.*{q}*,cause.ilike.*{q}*))"
        r = await self.client.get("/fixes", params=params)
        r.raise_for_status()
        return r.json()

    async def list_jobs(self, statuses, limit):
        r = await self.client.get("/jobs", params={"select": JOB_LIST_COLUMNS, "status": f"in.({','.join(statuses)})",
                                                   "order": "created_at.desc", "limit": str(limit)})
        r.raise_for_status()
        return r.json()

    async def log_turns(self, rows):
        if rows:
            r = await self.client.post("/job_turns", json=rows)
            r.raise_for_status()

    async def record_outcome(self, job_id, fix_id, mechanic_id, success):
        rows = await self._rpc("record_outcome", {"p_job_id": job_id, "p_fix_id": fix_id,
                                                  "p_mechanic_id": mechanic_id, "p_success": success})
        return rows[0] if rows else {}

    async def insert_fix(self, row):
        r = await self.client.post("/fixes", json=row, headers={"Prefer": "return=representation"})
        r.raise_for_status()
        return r.json()[0]["id"]

    async def ready(self):
        r = await self.client.get("/fixes", params={"select": "id", "limit": "1"})
        r.raise_for_status()
        return True

    async def aclose(self):
        await self.client.aclose()


_TOKEN = re.compile(r"\w+", re.UNICODE)


def _tokens(text: str) -> set[str]:
    return {t.lower() for t in _TOKEN.findall(text or "")}


class MemoryDB:
    """Offline approximation of match_fixes: word overlap with the same gates and weighting."""

    def __init__(self, path: Path | None = None) -> None:
        path = path or Path(__file__).resolve().parent.parent / "data" / "seed_fixes.json"
        self.fixes: list[dict] = json.loads(path.read_text(encoding="utf-8"))
        for f in self.fixes:
            f.setdefault("status", "demo")
            f.setdefault("failures", 0)
        self.jobs: dict[str, dict] = {}
        self.turns: list[dict] = []
        self.outcomes: dict[tuple[str, str], bool] = {}

    async def match_fixes(self, query_text, embedding, trade, model_key, exclude_ids, k=5):
        q = _tokens(query_text)
        q_order = [t.lower() for t in _TOKEN.findall(query_text or "")]
        q_pairs = set(zip(q_order, q_order[1:], strict=False))
        need = min(2, max(len(q), 1))
        scored = []
        for f in self.fixes:
            if f["trade"] != trade or f["id"] in exclude_ids or f.get("status") not in LIVE_STATUSES:
                continue
            if model_key and f.get("model_key") not in (None, model_key):
                continue
            doc = _tokens(f"{f['symptom']} {f.get('symptom_aliases') or ''}") | _tokens(f["cause"])
            hits = len(q & doc)
            if hits < need:
                continue
            words = [t.lower() for t in _TOKEN.findall(f["symptom"])]
            # adjacent query words that are adjacent in the symptom too: a rough stand-in for the
            # cover-density tie-break (ts_rank_cd) the SQL side uses
            near = len(q_pairs & set(zip(words, words[1:], strict=False)))
            conf, fail = max(f["confirmations"], 0), f.get("failures", 0)
            score = (hits + 0.5 * near) * (1 + math.log1p(conf) / 8) * ((conf + 1) / (conf + fail + 2))
            if model_key and f.get("model_key") == model_key:
                score *= 1.2
            scored.append((score, hits, f))
        scored.sort(key=lambda x: -x[0])
        return [dict(f, score=s, term_hits=h) for s, h, f in scored[:k]]

    async def create_job(self, job_id, trade, lang, mechanic_id, state=None):
        self.jobs[job_id] = {"id": job_id, "trade": trade, "lang": lang, "mechanic_id": mechanic_id, "turn": 0,
                             "status": "open", "created_at": dt.datetime.now(dt.timezone.utc).isoformat(),
                             "state": json.loads(json.dumps(state)) if state is not None else None}

    async def update_job(self, job_id, values):
        self.jobs.setdefault(job_id, {"id": job_id}).update(values)

    async def save_job(self, job_id, state, turn, last_request_id=None, last_events=None):
        job = self.jobs.setdefault(job_id, {"id": job_id, "turn": -1, "trade": state.get("trade"),
                                            "lang": state.get("lang"), "mechanic_id": state.get("mechanic_id")})
        if int(job.get("turn", -1)) >= turn:
            raise StaleWrite(f"job {job_id} is already at turn {job.get('turn')}, refusing turn {turn}")
        job.update(state=json.loads(json.dumps(state)), turn=turn, last_request_id=last_request_id,
                   last_events=json.loads(json.dumps(last_events)) if last_events is not None else None)

    async def load_job(self, job_id):
        job = self.jobs.get(job_id)
        return json.loads(json.dumps(job)) if job and job.get("state") is not None else None

    async def list_fixes(self, trade, model_key, statuses, q, limit):
        cols = FIX_LIST_COLUMNS.split(",")
        rows = [f for f in self.fixes if f.get("status", "demo") in statuses
                and (not trade or f["trade"] == trade)
                and (not model_key or f.get("model_key") in (None, model_key))
                and (not q or any(q in (f.get(k) or "").lower() for k in ("symptom", "symptom_aliases", "cause")))]
        rows.sort(key=lambda f: (-f.get("confirmations", 0), f.get("created_at") or ""))
        return [{c: f.get(c) for c in cols} for f in rows[:limit]]

    async def list_jobs(self, statuses, limit):
        cols = JOB_LIST_COLUMNS.split(",")
        rows = [j for j in self.jobs.values() if j.get("status", "open") in statuses]
        rows.sort(key=lambda j: j.get("created_at") or "", reverse=True)
        return [{c: j.get(c, "open" if c == "status" else None) for c in cols} for j in rows[:limit]]

    async def log_turns(self, rows):
        if len({tuple(sorted(r)) for r in rows}) > 1:  # PostgREST rejects this (PGRST102), so must we
            raise ValueError("All object keys must match")
        self.turns.extend(rows)

    async def record_outcome(self, job_id, fix_id, mechanic_id, success):
        fix = next((f for f in self.fixes if f["id"] == fix_id), None)
        recorded = (job_id, fix_id) not in self.outcomes and fix is not None
        if recorded:
            self.outcomes[(job_id, fix_id)] = success
            fix["confirmations" if success else "failures"] += 1
        return {"confirmations": fix["confirmations"] if fix else 0, "failures": fix.get("failures", 0) if fix else 0,
                "recorded": recorded}

    async def insert_fix(self, row):
        import uuid

        row = dict(row, id=str(uuid.uuid4()))
        row.pop("embedding", None)
        self.fixes.append(row)
        return row["id"]

    async def ready(self):
        return True

    async def aclose(self):
        return None


_db: DB | None = None


def get_db() -> DB:
    global _db
    if _db is None:
        _db = SupabaseDB() if settings.supabase_url else MemoryDB()
        log.info("DB backend: %s", type(_db).__name__)
    return _db


def set_db(db: DB) -> None:
    global _db
    _db = db
