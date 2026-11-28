"""Regression tests for the follow-up review (28 Nov evening): blocked stored steps, speech only after
validation, HITL web research, durable replay, redaction and field-specific billing."""

import json
import uuid

import pytest
from conftest import say, sid, splendor_script

from app.services import search as web_search
from app.services.llm import FakeLLM, set_llm
from app.sessions import JobManager

SPEEDO = "Splendor ka speedometer needle hilti nahi meter band"  # no vetted fix matches this


@pytest.fixture
def web():
    calls = []

    async def fake_search(query):
        calls.append(query)
        return [{"title": "Speedometer cable fix", "url": "https://example.org/speedo",
                 "content": "Speedometer stops when the cable breaks or comes off the front wheel drive."}]

    web_search.set_search(fake_search)
    yield calls
    web_search.set_search(None)


def web_aware(messages, mode):
    ctx = messages[-1]["content"]
    if "WEB RESULTS" in ctx:
        data = {"phase": "diagnose", "fix": None, "expects": "yes_no", "diagnosis": "speedometer cable broken",
                "yes": None, "no": None}
        return ("SAY: Internet ke hisaab se speedometer cable toot jaati hai. Front wheel ke paas cable lagi hui hai?\n"
                "JSON: " + json.dumps(data))
    if "(none found)" in ctx:
        data = {"phase": "diagnose", "fix": None, "expects": "open", "diagnosis": "unknown"}
        return "SAY: Achha. Meter kab se band hai, thoda bataiye?\nJSON: " + json.dumps(data)
    return splendor_script(messages, mode)


# --- (1) a blocked stored step never advances --------------------------------------------
@pytest.mark.asyncio
async def test_blocked_stored_step_never_advances(manager, db):
    spark = next(f for f in db.fixes if f["symptom"].startswith("Bike start nahi ho rahi"))
    spark["steps"][1] = "Fuse ko taar se jod do."  # a corrupted / malicious record
    job_id, _, _ = await manager.create("bike", "hinglish", None)
    await say(manager, job_id, "Bhai Splendor start nahi ho rahi, kick se bhi nahi")
    await say(manager, job_id, "haan")
    _, end, _ = await say(manager, job_id, "haan")
    assert end["phase"] == "guide" and end["step"] == 0
    says, end, _ = await say(manager, job_id, "ho gaya")
    assert end["route"] == "unsafe_step" and end["phase"] == "diagnose" and end["step"] is None
    assert not any("taar se jod" in s for s in says) and "technician" in says[-1]
    st = await manager.state(job_id)
    assert st["fix"] is None and spark["id"] in st["excluded_ids"]


@pytest.mark.asyncio
async def test_blocked_first_step_never_starts_the_guide(manager, db):
    spark = next(f for f in db.fixes if f["symptom"].startswith("Bike start nahi ho rahi"))
    spark["steps"][0] = "Earth wire nikaal do, phir plug kholo."
    job_id, _, _ = await manager.create("bike", "hinglish", None)
    await say(manager, job_id, "Bhai Splendor start nahi ho rahi, kick se bhi nahi")
    await say(manager, job_id, "haan")
    says, end, _ = await say(manager, job_id, "haan")
    assert end["phase"] == "diagnose" and end["route"] == "unsafe_step"
    assert not any("Earth wire" in s for s in says)


# --- (1) nothing the model writes is spoken before its decision validates -----------------
@pytest.mark.asyncio
async def test_model_speech_waits_for_a_valid_decision(manager):
    set_llm(FakeLLM(lambda m, mode: 'SAY: Plug nikaal ke petrol se dho do.\nJSON: {"phase": "fly"}'))
    job_id, _, _ = await manager.create("bike", "hinglish", None)
    says, end, _ = await say(manager, job_id, "Splendor start nahi ho rahi kick se bhi nahi")
    assert end["route"] == "llm_invalid" and says == ["Network thoda slow hai, ek baar phir boliye."]


# --- HITL research -------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_research_is_offered_and_runs_only_after_yes(manager, web):
    set_llm(FakeLLM(web_aware))
    job_id, _, _ = await manager.create("bike", "hinglish", None)
    says, end, _ = await say(manager, job_id, SPEEDO)
    assert end["route"] == "research_offer" and end["llm_calls"] == 0 and "research karun" in says[-1]
    assert web == []  # nothing searched without consent
    run = await manager.submit(job_id, "haan", str(uuid.uuid4()), 2)
    events = [ev async for ev in manager.replay(run)]
    research = [e for e in events if e["type"] == "research"]
    says = [e["text"] for e in events if e["type"] == "say"]
    assert research and research[0]["sources"] == [{"title": "Speedometer cable fix", "url": "https://example.org/speedo"}]
    assert says[0].startswith("Theek hai, internet pe dhoondh") and says[1].startswith("Internet ke hisaab se")
    assert events[-1]["route"] == "research" and events[-1]["research_ms"] is not None and len(web) == 1
    # one search per job: asking again does not spend another credit
    await manager.drain()
    await say(manager, job_id, "internet pe aur dekho")
    assert len(web) == 1


@pytest.mark.asyncio
async def test_research_declined_continues_without_internet(manager, web):
    set_llm(FakeLLM(web_aware))
    job_id, _, _ = await manager.create("bike", "hinglish", None)
    await say(manager, job_id, SPEEDO)
    says, end, _ = await say(manager, job_id, "nahi")
    assert says[0].startswith("Theek hai, bina internet") and end["route"] == "llm" and web == []
    st = await manager.state(job_id)
    assert "Mechanic declined an internet search" in st["facts"]


@pytest.mark.asyncio
async def test_explicit_request_counts_as_consent(manager, web):
    set_llm(FakeLLM(web_aware))
    job_id, _, _ = await manager.create("bike", "hinglish", None)
    await say(manager, job_id, "Bhai Splendor start nahi ho rahi, kick se bhi nahi")
    says, end, _ = await say(manager, job_id, "internet pe dekho bhai")
    assert end["route"] == "research" and len(web) == 1 and says[0].startswith("Theek hai, internet")


@pytest.mark.asyncio
async def test_no_research_offer_without_a_key(manager):
    set_llm(FakeLLM(web_aware))
    job_id, _, _ = await manager.create("bike", "hinglish", None)
    _, end, _ = await say(manager, job_id, SPEEDO)
    assert end["route"] == "llm"


# --- (7) durability + replay ---------------------------------------------------------------
@pytest.mark.asyncio
async def test_state_and_replay_are_saved_before_turn_end(manager, db):
    job_id, _, _ = await manager.create("bike", "hinglish", None)
    rid = str(uuid.uuid4())
    run = await manager.submit(job_id, "Bhai Splendor start nahi ho rahi, kick se bhi nahi", rid, 1)
    async for ev in manager.replay(run):
        if ev["type"] == "turn_end":  # at the moment turn_end is emitted, the row is already written
            row = db.jobs[job_id]
            assert row["turn"] == 1 and row["last_request_id"] == rid and ev["persisted"] is True
            assert row["last_events"][-1]["type"] == "turn_end" and row["state"]["phase"] == "diagnose"


@pytest.mark.asyncio
async def test_retry_after_restart_replays_instead_of_rerunning(manager, db, llm):
    job_id, _, _ = await manager.create("bike", "hinglish", None)
    rid = str(uuid.uuid4())
    first, end1, _ = await say(manager, job_id, "Bhai Splendor start nahi ho rahi, kick se bhi nahi", request_id=rid, turn=1)
    fresh = JobManager()  # server restarted; the phone retries the same request
    again, end2, _ = await say(fresh, job_id, "Bhai Splendor start nahi ho rahi, kick se bhi nahi", request_id=rid, turn=1)
    assert again == first and end2["turn"] == 1 and llm.calls == ["stream"]  # replayed, not re-run


# --- (6) privacy + field-specific billing --------------------------------------------------
async def to_phone_stage(manager):
    job_id, _, _ = await manager.create("bike", "hinglish", None)
    await say(manager, job_id, "Bhai Splendor start nahi ho rahi, kick se bhi nahi")
    await say(manager, job_id, "haan")
    await say(manager, job_id, "haan")
    for _ in range(5):
        await say(manager, job_id, "ho gaya")
    await say(manager, job_id, "haan chal gayi")
    _, end, _ = await say(manager, job_id, "purana hi saaf kiya")
    assert end["expects"] == "phone"
    return job_id


@pytest.mark.asyncio
async def test_labour_numbers_are_never_phones_and_negatives_rejected(manager):
    job_id = await to_phone_stage(manager)
    for bad in ("labour 9876543210", "labour -150", "minus 50 rupaye"):
        says, end, _ = await say(manager, job_id, bad)
        assert "Amount samajh nahi aaya" in says[0] and end["expects"] == "phone"
    says, end, _ = await say(manager, job_id, "150 rupaye")
    assert "naya total 150" in says[0]


@pytest.mark.asyncio
async def test_phone_never_persisted_in_state_transcripts_or_replay(manager, db):
    job_id = await to_phone_stage(manager)
    await say(manager, job_id, "mera number 98765 43210 hai")
    row = json.dumps(db.jobs[job_id], ensure_ascii=False)
    logs = json.dumps(db.turns, ensure_ascii=False)
    for digits in ("9876543210", "98765 43210", "9 8 7 6 5"):
        assert digits not in row and digits not in logs
    assert "******3210" in row


@pytest.mark.asyncio
async def test_restore_during_approval_asks_for_the_number_again(manager, db):
    job_id = await to_phone_stage(manager)
    _, end, _ = await say(manager, job_id, "98765 43210")
    assert end["expects"] == "approve"
    fresh = JobManager()
    says, end, bill = await say(fresh, job_id, "haan")
    assert bill is None and end["expects"] == "phone"  # never bills a masked number


@pytest.mark.asyncio
async def test_retry_with_same_request_id_after_disconnect(manager):
    """The phone drops the stream after the first event; resending the same request_id returns the
    whole answer and the step advances once."""
    job_id, _, _ = await manager.create("bike", "hinglish", None)
    await say(manager, job_id, "Bhai Splendor start nahi ho rahi, kick se bhi nahi")
    rid = str(uuid.uuid4())
    run = await manager.submit(job_id, "haan", rid, 2)
    async for _ in manager.replay(run):
        break  # connection lost after the first event
    await manager.drain()
    again, end, _ = await say(manager, job_id, "haan", request_id=rid, turn=2)
    assert end["turn"] == 2 and again[0].startswith("Theek hai. Ab spark plug")
    job = await manager.get_job(job_id)
    assert job.turn == 2


def test_sid_helper_still_imported():
    assert callable(sid)


# --- knowledge base -----------------------------------------------------------------------------

def test_every_seed_step_passes_the_safety_gate():
    from app.graph.safety import SafetyGate
    from app.services.db import MemoryDB

    bad = [(f["symptom"][:40], line) for f in MemoryDB().fixes for line in f["steps"] + f["checks"]
           if SafetyGate.check(line)]
    assert bad == []


@pytest.mark.asyncio
async def test_general_fixes_reach_any_model_and_hero_still_ranks_first():
    from app.graph.rules import recall_query
    from app.services.db import MemoryDB

    db = MemoryDB()
    rows = await db.match_fixes(recall_query("Passion mein tyre ki hawa baar baar kam ho jaati hai"), None, "bike", "passion", [], 5)
    assert rows and rows[0]["symptom"].startswith("Tyre ki hawa")
    assert all(r.get("model_key") in (None, "passion") for r in rows)
    hero = await db.match_fixes(recall_query("Bhai Splendor start nahi ho rahi, kick se bhi nahi"), None, "bike", "splendor", [], 5)
    assert hero[0]["symptom"].startswith("Bike start nahi ho rahi")


# --- live-test findings (28 Nov) -------------------------------------------------------------------

@pytest.mark.asyncio
async def test_recall_embeds_the_cleaned_query(manager, monkeypatch):
    import app.graph.nodes as nodes

    seen = []

    async def fake_embed(text, task_type="RETRIEVAL_QUERY"):
        seen.append(text)
        return None

    monkeypatch.setattr(nodes, "embed", fake_embed)
    job_id, _, _ = await manager.create("bike", "hinglish", None)
    await say(manager, job_id, "Bhai Splendor start nahi ho rahi, kick se bhi nahi")
    assert seen and seen[0] == "splendor start nahi kick"  # what check_recall measures, not the raw sentence


@pytest.mark.asyncio
async def test_ok_after_a_statement_is_not_forced_into_yes_no(db):
    def script(messages, mode):
        if mode == "json":
            return {"yes": {"say": "Toh cable ki problem ho sakti hai, aage check karte hain.", "phase": "diagnose",
                            "fix": None, "expects": "yes_no"},
                    "no": {"say": "Theek hai.", "phase": "diagnose", "fix": None, "expects": "open"}}
        data = {"phase": "diagnose", "fix": None, "expects": "yes_no", "diagnosis": "speedo", "vehicle_model": None,
                "custom_steps": None,
                "yes": {"say": "Toh cable ki problem ho sakti hai, aage check karte hain.", "phase": "diagnose",
                        "fix": None, "expects": "yes_no"},
                "no": {"say": "Theek hai, gear dekhte hain?", "phase": "diagnose", "fix": None, "expects": "yes_no"}}
        return "SAY: Cable ko haath se ghuma ke dekho, needle hilti hai?\nJSON: " + json.dumps(data)

    llm = FakeLLM(script)
    set_llm(llm)
    m = JobManager()
    job_id, _, _ = await m.create("bike", "hinglish", None)
    await say(m, job_id, "Splendor ka speedometer ki sui hil rahi hai aur odometer ruk gaya")
    await m.drain()
    _, end, _ = await say(m, job_id, "haan")
    assert end["route"] == "fast_yes" and end["expects"] == "open"   # the branch made a statement, not a question
    _, end, _ = await say(m, job_id, "thik hai")
    assert end["route"] != "clarify"                                    # no "Haan ya nahi mein boliye" loop


@pytest.mark.asyncio
async def test_turn_log_rows_share_keys(manager, db):
    job_id, _, _ = await manager.create("bike", "hinglish", None)
    await say(manager, job_id, "Bhai Splendor start nahi ho rahi, kick se bhi nahi")
    await manager.drain()
    rows = [r for r in db.turns if r["job_id"] == job_id]
    assert len(rows) == 2 and set(rows[0]) == set(rows[1])


@pytest.mark.asyncio
async def test_ok_to_a_real_question_asks_once_then_goes_to_the_model(manager):
    job_id, _, _ = await manager.create("bike", "hinglish", None)
    await say(manager, job_id, "Bhai Splendor start nahi ho rahi, kick se bhi nahi")   # asks "...petrol hai?"
    await manager.drain()
    says, end, _ = await say(manager, job_id, "thik hai")
    assert end["route"] == "clarify" and "Haan ya nahi" in " ".join(says)
    _, end, _ = await say(manager, job_id, "thik hai")
    assert end["route"] != "clarify"                       # never the same nag twice in a row


@pytest.mark.asyncio
async def test_web_advice_is_always_labelled_in_speech(db, web):
    def script(messages, mode):
        data = {"phase": "diagnose", "fix": None, "expects": "yes_no", "diagnosis": "speedo cable", "vehicle_model": None,
                "custom_steps": None, "yes": None, "no": None}
        if mode == "json":
            return {"yes": {"say": "Theek.", "phase": "diagnose", "fix": None, "expects": "open"},
                    "no": {"say": "Theek.", "phase": "diagnose", "fix": None, "expects": "open"}}
        # the model forgets the "Internet ke hisaab se" opener
        return "SAY: Speedometer cable ko thoda pull karke dekho, koi kink hai?\nJSON: " + json.dumps(data)

    set_llm(FakeLLM(script))
    m = JobManager()
    job_id, _, _ = await m.create("bike", "hinglish", None)
    await say(m, job_id, "Splendor ka speedometer ki sui hil rahi hai aur odometer ruk gaya")
    says, end, _ = await say(m, job_id, "haan")
    assert end["route"] == "research"
    assert says[0].startswith("Theek hai, internet") and says[1] == "Internet ke hisaab se:"


def test_more_ways_to_say_done():
    from app.graph import rules

    for text in ("kiya", "kar di", "kardiya", "ho chuka", "किया"):
        assert rules.classify(text) == rules.DONE, text
    assert rules.classify("kiya bola") != rules.DONE


@pytest.mark.asyncio
async def test_malformed_json_gets_one_quiet_retry(db):
    good = {"phase": "diagnose", "fix": None, "expects": "yes_no", "diagnosis": "x", "vehicle_model": None,
            "custom_steps": None, "yes": None, "no": None}
    replies = iter(['SAY: Petrol hai?\nJSON: {"phase": "diagnose", "fix": null,,, broken',
                    "SAY: Petrol hai?\nJSON: " + json.dumps(good)])

    def script(messages, mode):
        if mode == "json":
            return {"yes": {"say": "Theek.", "phase": "diagnose", "fix": None, "expects": "open"},
                    "no": {"say": "Theek.", "phase": "diagnose", "fix": None, "expects": "open"}}
        return next(replies)

    set_llm(FakeLLM(script))
    m = JobManager()
    job_id, _, _ = await m.create("bike", "hinglish", None)
    says, end, _ = await say(m, job_id, "Bhai Splendor start nahi ho rahi, kick se bhi nahi")
    assert end["route"] == "llm" and end["llm_calls"] == 2 and says == ["Petrol hai?"]
