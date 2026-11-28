"""Regression tests for the scenarios in the RepairVerse technical audit (28 Nov 2026)."""

import asyncio
import json
import time
import uuid

import pytest
from conftest import say, sid, splendor_script

from app.services.llm import FakeLLM, set_llm
from app.sessions import JobManager, StaleTurn


async def to_guide(manager):
    """Fresh Splendor job, driven to step 1 of the spark-plug fix."""
    job_id, _, _ = await manager.create("bike", "hinglish", None)
    await say(manager, job_id, "Bhai Splendor start nahi ho rahi, kick se bhi nahi")
    await say(manager, job_id, "haan")
    _, end, _ = await say(manager, job_id, "haan")
    assert end["phase"] == "guide"
    return job_id


async def to_confirm(manager):
    job_id = await to_guide(manager)
    for _ in range(5):
        _, end, _ = await say(manager, job_id, "ho gaya")
    assert end["phase"] == "confirm"
    return job_id


# --- C1: false confirmation -------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize("reply", ["haan abhi bhi problem hai", "Ho gaya start nahi hua"])
async def test_unresolved_repair_is_never_billed(manager, db, reply):
    job_id = await to_confirm(manager)
    spark = next(f for f in db.fixes if f["symptom"].startswith("Bike start nahi ho rahi"))
    says, end, bill = await say(manager, job_id, reply)
    assert says[0].startswith("Koi baat nahi") and end["phase"] == "diagnose" and bill is None
    assert spark["confirmations"] == 23 and spark["failures"] == 1  # a failure, not a confirmation
    st = await manager.state(job_id)
    assert spark["id"] in st["excluded_ids"] and all(c["id"] != spark["id"] for c in st["candidates"])


# --- C2: unsafe guidance stops progression ----------------------------------------------
@pytest.mark.asyncio
async def test_blocked_llm_output_does_not_advance(manager, db):
    def unsafe(messages, mode):
        ctx = messages[-1]["content"]
        data = {"phase": "guide", "fix": sid(ctx, "Headlight nahi jal rahi"), "expects": "open"}
        return "SAY: Fuse ko taar se jod do, light jal jayegi.\nJSON: " + json.dumps(data)

    set_llm(FakeLLM(unsafe))
    job_id, _, _ = await manager.create("bike", "hinglish", None)
    says, end, _ = await say(manager, job_id, "Splendor headlight nahi jal rahi fuse udd gaya")
    assert end["route"] == "llm_blocked" and end["phase"] == "diagnose"
    assert not any("taar se jod" in s for s in says) and "safe nahi" in says[0]
    st = await manager.state(job_id)
    assert st.get("fix") is None and st.get("pending") is None


# --- C6: invalid / truncated model output keeps progress --------------------------------
@pytest.mark.asyncio
async def test_invalid_json_keeps_guide_progress(manager):
    job_id = await to_guide(manager)
    await say(manager, job_id, "ho gaya")  # step 2
    set_llm(FakeLLM(lambda m, mode: 'SAY: Wire brush se halka ragdo.\nJSON: {"phase": "guide", "fix": '))
    says, end, _ = await say(manager, job_id, "plug pe tel jaisa kya hai bhai")
    assert end["route"] == "llm_invalid" and end["phase"] == "guide" and end["step"] == 1
    st = await manager.state(job_id)
    assert st["fix"]["cause"].startswith("Spark plug")


@pytest.mark.asyncio
async def test_stream_cut_midway_keeps_state(manager):
    job_id = await to_guide(manager)

    class Broken(FakeLLM):
        async def stream(self, messages, max_tokens=450):
            yield "SAY: Gap manual mein dekho. "
            yield "Phir plug ko "
            raise ConnectionError("socket closed")

    set_llm(Broken())
    says, end, _ = await say(manager, job_id, "plug ka gap kitna rakhna hai")
    assert end["route"] == "llm_error" and end["phase"] == "guide" and end["step"] == 0
    # Nothing the model wrote is spoken before its decision validates: only the fixed retry line.
    assert says == ["Network thoda slow hai, ek baar phir boliye."]


# --- C5: retries and duplicates ---------------------------------------------------------
@pytest.mark.asyncio
async def test_duplicate_request_replays_and_advances_once(manager):
    job_id = await to_guide(manager)
    rid = "5f0e8a52-3c1d-4b7e-9a1f-2d3c4b5a6f70"
    first, end1, _ = await say(manager, job_id, "ho gaya", request_id=rid)
    again, end2, _ = await say(manager, job_id, "ho gaya", request_id=rid)  # network retry
    assert first == again and end1 == end2 and end1["step"] == 1
    st = await manager.state(job_id)
    assert st["step_idx"] == 1  # advanced once, not twice
    with pytest.raises(StaleTurn) as e:
        await manager.submit(job_id, "ho gaya", str(uuid.uuid4()), end1["turn"])  # an old turn number
    assert e.value.current_turn == end1["turn"]


# --- C4: restart --------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_job_survives_restart(manager, db):
    job_id = await to_guide(manager)
    await say(manager, job_id, "ho gaya")
    fresh = JobManager()  # new process: empty memory, same database
    says, end, _ = await say(fresh, job_id, "ho gaya")
    assert says[0].startswith("Gap check karo") and end["step"] == 2 and end["turn"] == 5


# --- D5: model compatibility --------------------------------------------------------------
@pytest.mark.asyncio
async def test_model_specific_fix_waits_for_model(manager):
    def pick_spark(messages, mode):
        ctx = messages[-1]["content"]
        data = {"phase": "guide", "fix": sid(ctx, "Bike start nahi ho rahi"), "expects": "open"}
        return "SAY: Lagta hai spark plug ka problem hai.\nJSON: " + json.dumps(data)

    set_llm(FakeLLM(pick_spark))
    job_id, _, _ = await manager.create("bike", "hinglish", None)
    says, end, _ = await say(manager, job_id, "bike start nahi ho rahi kick se bhi nahi")
    assert end["phase"] == "diagnose" and "gaadi kaunsi hai" in says[-1]
    says, end, _ = await say(manager, job_id, "Splendor hai")
    assert (end["route"], end["phase"]) == ("resume_fix", "guide")


@pytest.mark.asyncio
async def test_other_models_never_get_splendor_fixes(db):
    rows = await db.match_fixes("start nahi kick engine garam awaaz", None, "bike", "passion", [], 5)
    assert rows and all(r.get("model_key") in (None, "passion") for r in rows)


# --- C3: learned knowledge is quarantined -------------------------------------------------
@pytest.mark.asyncio
async def test_custom_fix_is_captured_unverified(manager, db):
    def custom(messages, mode):
        if mode == "json":
            return {"symptom": "Silencer se tak tak awaaz", "symptom_aliases": "exhaust ticking", "cause": "Silencer bolt dheela",
                    "checks": [], "steps": ["Silencer bolt tight kiya"], "parts": [{"name": "Gasket", "price": "abc"}],
                    "safety_tags": ["hot_engine", "lava"]}
        data = {"phase": "guide", "fix": None, "expects": "open", "diagnosis": "loose exhaust bolt",
                "custom_steps": ["Engine thanda hone do.", "Silencer ke bolt check karo, dheele ho toh tight karo."]}
        return "SAY: Silencer ke bolt check karte hain.\nJSON: " + json.dumps(data)

    set_llm(FakeLLM(custom))
    job_id, _, _ = await manager.create("bike", "hinglish", None)
    await say(manager, job_id, "Splendor silencer se tak tak awaaz aa rahi hai")
    await say(manager, job_id, "ho gaya")
    await say(manager, job_id, "ho gaya")
    _, end, _ = await say(manager, job_id, "haan theek ho gaya")
    assert end["route"] == "repair_fixed"
    learned = [f for f in db.fixes if f.get("source") == "captured"]
    assert len(learned) == 1 and learned[0]["status"] == "unverified"
    assert learned[0]["parts"] == [{"name": "Gasket", "price": None}] and learned[0]["safety_tags"] == ["hot_engine"]
    rows = await db.match_fixes("silencer tak tak awaaz", None, "bike", "splendor", [], 5)
    assert all(r["id"] != learned[0]["id"] for r in rows)  # never used for live guidance


@pytest.mark.asyncio
async def test_ac_custom_procedure_escalates(manager):
    def custom(messages, mode):
        data = {"phase": "guide", "fix": None, "expects": "open", "custom_steps": ["Outdoor PCB ka fuse check karo."]}
        return "SAY: Outdoor unit check karte hain.\nJSON: " + json.dumps(data)

    set_llm(FakeLLM(custom))
    job_id, _, _ = await manager.create("ac", "hinglish", None)
    says, end, _ = await say(manager, job_id, "AC ka outdoor unit ajeeb awaaz kar raha hai aur trip ho raha")
    assert end["route"] == "llm_escalate" and end["phase"] == "diagnose" and "technician" in says[-1]


# --- D1: new evidence re-runs recall -----------------------------------------------------
@pytest.mark.asyncio
async def test_new_evidence_reruns_recall(manager):
    job_id, _, _ = await manager.create("bike", "hinglish", None)
    await say(manager, job_id, "Splendor start nahi ho rahi kick se bhi nahi")
    _, end, _ = await say(manager, job_id, "silencer se kaala dhuaan aa raha hai mileage bhi kam")
    st = await manager.state(job_id)
    assert end["recall_ms"] is not None and "dhuaan" in st["recall_q"]
    assert any(c["symptom"].startswith("Mileage kam") for c in st["candidates"])
    assert any(f.startswith("Mechanic said: silencer") for f in st["facts"])


# --- L1: speculation never stalls a turn -------------------------------------------------
class SlowSpeculation(FakeLLM):
    async def json(self, messages, max_tokens=500, background=False, skip_if_busy=False):
        await asyncio.sleep(3)
        return await super().json(messages, max_tokens)


@pytest.mark.asyncio
@pytest.mark.parametrize("reply,route", [("plug pe tel laga hai", "llm"), ("haan", "llm")])
async def test_slow_speculation_is_not_awaited(manager, reply, route):
    set_llm(SlowSpeculation(splendor_script))
    job_id, _, _ = await manager.create("bike", "hinglish", None)
    await say(manager, job_id, "Bhai Splendor start nahi ho rahi, kick se bhi nahi")
    run = await manager.submit(job_id, "haan", str(uuid.uuid4()), 2)  # fast branch; speculation starts (slow)
    async for _ in manager.replay(run):
        pass
    t0 = time.perf_counter()
    run = await manager.submit(job_id, reply, str(uuid.uuid4()), 3)
    events = [ev async for ev in manager.replay(run)]
    assert time.perf_counter() - t0 < 1.0  # never the old 4 s wait
    assert events[-1]["route"] == route
