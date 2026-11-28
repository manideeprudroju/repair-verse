"""Optional integration test: the real SupabaseDB client against a real Postgres.

PostgREST is emulated in-process (RPC calls with named args, inserts / updates / selects with
JSON bodies), so this checks what the in-memory DB cannot: SQL function argument names, column
names and types, vector and array casts, and the full Splendor job through the real queries.

    RV_PG_DSN="postgresql://postgres@localhost:5432/rv_test" python -m pytest tests/test_supabase_contract.py
The database must have 001_init.sql, seed.sql and 002_audit_hardening.sql applied. Skipped otherwise.
"""

from __future__ import annotations

import json
import os
import urllib.parse

import pytest

DSN = os.getenv("RV_PG_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="set RV_PG_DSN to run the Supabase contract test")


def _literal(v):
    """Inline a JSON value as an untyped SQL literal, the way PostgREST lets Postgres coerce args."""
    from psycopg import sql

    if v is None:
        return sql.SQL("NULL")
    if isinstance(v, bool):
        return sql.SQL("true" if v else "false")
    if isinstance(v, (int, float)):
        return sql.Literal(v)
    if isinstance(v, list) and all(isinstance(x, (int, float)) for x in v) and v:
        return sql.Literal("[" + ",".join(repr(float(x)) for x in v) + "]")  # vector text form
    if isinstance(v, list):
        return sql.Literal("{" + ",".join(json.dumps(str(x)) for x in v) + "}")  # array literal
    if isinstance(v, dict):
        return sql.Literal(json.dumps(v))
    return sql.Literal(str(v))


_OPS = {"eq": "=", "lt": "<", "lte": "<=", "gt": ">", "gte": ">="}


def _split(s: str) -> list[str]:
    """Split on commas that are not inside parentheses."""
    parts, depth, cur = [], 0, ""
    for ch in s:
        depth += (ch == "(") - (ch == ")")
        if ch == "," and depth == 0:
            parts.append(cur)
            cur = ""
        else:
            cur += ch
    return [*parts, cur] if cur else parts


def _filter(col: str, expr: str):
    """One PostgREST filter: eq / lt / lte / gt / gte / in / is / ilike."""
    from psycopg import sql

    op, _, value = expr.partition(".")
    ident = sql.Identifier(col)
    if op == "in":
        return sql.SQL("{} = any({})").format(ident, sql.Literal(_split(value[1:-1])))
    if op == "is":
        return sql.SQL("{} is null").format(ident) if value == "null" else sql.SQL("{} is {}").format(ident, sql.SQL(value))
    if op == "ilike":
        return sql.SQL("{} ilike {}").format(ident, sql.Literal(value.replace("*", "%")))
    return sql.SQL("{} {} {}").format(ident, sql.SQL(_OPS[op]), sql.Literal(value))


def _logic(kind: str, inner: str):
    """or(...) / and(...) groups, nested as PostgREST allows."""
    from psycopg import sql

    conds = []
    for part in _split(inner):
        if part.startswith(("or(", "and(")):
            k = part[: part.index("(")]
            conds.append(_logic(k, part[len(k) + 1 : -1]))
        else:
            col, _, rest = part.partition(".")
            conds.append(_filter(col, rest))
    return sql.SQL("(") + sql.SQL(f" {kind} ").join(conds) + sql.SQL(")")


def _where(params: dict):
    """PostgREST horizontal filters (`col=op.value`, `or=(...)`, `and=(...)`) as a SQL WHERE clause."""
    from psycopg import sql

    conds = []
    for col, expr in params.items():
        if col in ("select", "limit", "order"):
            continue
        conds.append(_logic(col, expr[1:-1]) if col in ("or", "and") else _filter(col, expr))
    return sql.SQL(" where ") + sql.SQL(" and ").join(conds) if conds else sql.SQL("")


def _order(params: dict):
    from psycopg import sql

    if not params.get("order"):
        return sql.SQL("")
    keys = [k.rsplit(".", 1) for k in params["order"].split(",")]
    return sql.SQL(" order by ") + sql.SQL(", ").join(
        sql.SQL("{} {}").format(sql.Identifier(c), sql.SQL("desc" if d == "desc" else "asc")) for c, d in keys)


def postgrest_transport(conn):
    import httpx
    from psycopg import sql

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/rest/v1/")
        params = dict(urllib.parse.parse_qsl(request.url.query.decode()))
        body = json.loads(request.content) if request.content else None
        with conn.cursor() as cur:
            if path.startswith("rpc/"):
                fn = path[4:]
                args = sql.SQL(", ").join(sql.SQL("{} => {}").format(sql.Identifier(k), _literal(v)) for k, v in body.items())
                cur.execute(sql.SQL("select to_jsonb(r) from {}({}) r").format(sql.Identifier(fn), args))
                return httpx.Response(200, json=[row[0] for row in cur.fetchall()])
            table = sql.Identifier(path)
            where = _where(params)
            returning = "return=representation" in request.headers.get("prefer", "")
            if request.method in ("POST", "PATCH"):  # what real PostgREST rejects with 400
                rows = body if isinstance(body, list) else [body]
                if len({tuple(sorted(r)) for r in rows}) > 1:
                    return httpx.Response(400, json={"code": "PGRST102", "message": "All object keys must match"})
                cur.execute("select column_name from information_schema.columns where table_name = %s", [path])
                known = {r[0] for r in cur.fetchall()}
                unknown = {k for r in rows for k in r} - known
                if unknown:
                    return httpx.Response(400, json={"code": "PGRST204", "message": f"unknown columns {sorted(unknown)}"})
            if request.method == "POST":
                rows = body if isinstance(body, list) else [body]
                out = []
                for row in rows:
                    cols = sql.SQL(", ").join(sql.Identifier(c) for c in row)
                    cur.execute(sql.SQL("insert into {t} ({c}) select {c} from json_populate_record(null::{t}, %s::json) returning to_jsonb({t})")
                                .format(t=table, c=cols), [json.dumps(row)])
                    out.append(cur.fetchone()[0])
                return httpx.Response(201, json=out)
            if request.method == "PATCH":
                cols = sql.SQL(", ").join(sql.Identifier(c) for c in body)
                cur.execute(sql.SQL("update {t} set ({c}) = (select {c} from json_populate_record(null::{t}, %s::json)){w} returning to_jsonb({t})")
                            .format(t=table, c=cols, w=where), [json.dumps(body)])
                out = [r[0] for r in cur.fetchall()]
                return httpx.Response(200, json=out) if returning else httpx.Response(204)
            if request.method == "GET":
                cols = params.get("select", "id").split(",")
                q = sql.SQL("select json_build_object({pairs}) from {t}{w}{o}").format(
                    t=table, w=where, o=_order(params), pairs=sql.SQL(", ").join(sql.SQL("{}, {}").format(sql.Literal(c), sql.Identifier(c)) for c in cols))
                if params.get("limit"):
                    q += sql.SQL(" limit {}").format(sql.Literal(int(params["limit"])))
                cur.execute(q)
                return httpx.Response(200, json=[r[0] for r in cur.fetchall()])
        return httpx.Response(405)

    return handler


@pytest.fixture
def supa(llm):
    import httpx
    import psycopg

    from app.services.db import SupabaseDB, set_db

    conn = psycopg.connect(DSN, autocommit=False)
    db = SupabaseDB.__new__(SupabaseDB)
    db.client = httpx.AsyncClient(transport=httpx.MockTransport(postgrest_transport(conn)),
                                  base_url="http://supabase.test/rest/v1")
    set_db(db)
    yield db, conn
    conn.rollback()  # leave the database exactly as it was
    conn.close()


@pytest.mark.asyncio
async def test_splendor_job_through_real_sql(supa):
    from conftest import say

    from app.sessions import JobManager

    db, conn = supa
    m = JobManager()
    job_id, _, _ = await m.create("bike", "hinglish", "00000000-0000-0000-0000-000000000001")
    await m.drain()
    says, end, _ = await say(m, job_id, "Bhai Splendor start nahi ho rahi, kick se bhi nahi")
    assert end["route"] == "llm" and end["recall_ms"] is not None
    await say(m, job_id, "haan")
    _, end, _ = await say(m, job_id, "haan")
    assert end["phase"] == "guide" and end["steps"] == 5
    for _ in range(5):
        await say(m, job_id, "ho gaya")
    _, end, _ = await say(m, job_id, "haan chal gayi")
    assert end["route"] == "repair_fixed"
    with conn.cursor() as cur:
        cur.execute("select f.confirmations, o.success from fix_outcomes o join fixes f on f.id = o.fix_id where o.job_id = %s", [job_id])
        assert cur.fetchone() == (24, True)
    await say(m, job_id, "purana hi saaf kiya")
    await say(m, job_id, "98765 43210")
    _, end, bill = await say(m, job_id, "haan")
    assert end["phase"] == "done" and bill["bill"]["total"] == 100

    # restart: a fresh manager restores the saved state from the jobs table
    fresh = JobManager()
    says, end, _ = await say(fresh, job_id, "aur kuch?")
    assert end["route"] == "closed" and end["turn"] == 13
    with conn.cursor() as cur:
        cur.execute("select status, customer_phone, turn, state->>'phase' from jobs where id = %s", [job_id])
        assert cur.fetchone() == ("billed", "******3210", 13, "done")
        cur.execute("select count(*), min(turn_no), max(turn_no) from job_turns where job_id = %s", [job_id])
        assert cur.fetchone() == (26, 1, 13)


@pytest.mark.asyncio
async def test_rpc_and_insert_shapes(supa):
    db, conn = supa
    vec = [0.0] * 767 + [1.0]
    rows = await db.match_fixes("splendor start nahi kick", vec, "bike", "splendor", [], 5)
    assert rows and rows[0]["symptom"].startswith("Bike start nahi ho rahi") and "similarity" in rows[0]
    excluded = await db.match_fixes("splendor start nahi kick", None, "bike", "splendor", [rows[0]["id"]], 5)
    assert all(r["id"] != rows[0]["id"] for r in excluded)
    fix_id = await db.insert_fix({"trade": "bike", "model": None, "model_key": None, "symptom": "Silencer se tak tak",
                                  "symptom_aliases": "exhaust tick", "cause": "Bolt dheela", "checks": ["Bolt hil raha?"],
                                  "steps": ["Bolt tight karo"], "parts": [{"name": "Gasket", "price": None}],
                                  "labour_inr": 100, "safety_tags": ["hot_engine"], "confirmations": 1,
                                  "status": "unverified", "source": "captured", "created_by": None, "embedding": vec})
    assert fix_id
    hidden = await db.match_fixes("silencer tak tak", vec, "bike", None, [], 5)
    assert all(r["id"] != fix_id for r in hidden)
    assert await db.ready()


@pytest.mark.asyncio
async def test_save_job_version_guard(supa):
    import uuid

    from app.services.db import StaleWrite

    db, conn = supa
    job_id = str(uuid.uuid4())
    await db.create_job(job_id, "bike", "hinglish", None, {"phase": "intake"})
    await db.save_job(job_id, {"phase": "diagnose"}, 1, "r1", [{"type": "say", "text": "x"}])
    with pytest.raises(StaleWrite):
        await db.save_job(job_id, {"phase": "intake"}, 1, "r-old", [])   # same turn again: refused
    row = await db.load_job(job_id)
    assert row["turn"] == 1 and row["state"]["phase"] == "diagnose" and row["last_request_id"] == "r1"
    healed = str(uuid.uuid4())   # a job whose create never reached the database is inserted on first save
    await db.save_job(healed, {"phase": "diagnose", "trade": "ac", "lang": "english"}, 1, "r1", [])
    assert (await db.load_job(healed))["trade"] == "ac"


@pytest.mark.asyncio
async def test_list_screens_against_real_sql(supa):
    """The PostgREST filters behind repair memory and the jobs list, run as real SQL."""
    from conftest import say

    from app.sessions import JobManager

    db, conn = supa
    fixes = await db.list_fixes(None, None, ["demo", "verified", "unverified"], None, 100)
    assert len(fixes) == 29 and fixes[0]["confirmations"] == max(f["confirmations"] for f in fixes)
    splendor = await db.list_fixes("bike", "splendor", ["demo", "verified"], None, 100)
    assert {f["model_key"] for f in splendor} == {"splendor", None}
    tyre = await db.list_fixes(None, None, ["demo"], "puncture", 10)
    assert [f["symptom"][:13] for f in tyre] == ["Tyre ki hawa "]
    assert await db.list_fixes(None, None, ["unverified"], None, 10) == []

    m = JobManager()
    job_id, _, _ = await m.create("bike", "hinglish", "00000000-0000-0000-0000-000000000001")
    await say(m, job_id, "Bhai Splendor start nahi ho rahi, kick se bhi nahi")
    await m.drain()
    jobs = await db.list_jobs(["open"], 10)
    assert job_id in [j["id"] for j in jobs]
    assert next(j for j in jobs if j["id"] == job_id)["state"]["complaint"]
