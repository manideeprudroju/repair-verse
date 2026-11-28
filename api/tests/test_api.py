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
