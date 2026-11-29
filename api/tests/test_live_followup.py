"""Live-test follow-up (29 Nov). A real conversation got stuck in "diagnose" and never reached the repair
check or the bill: "हाँ, 12 वोल्ट ही है" during a step went to the model, which asked a question (phase
"diagnose") and so dropped the fix; afterwards "स्टार्ट हो गया" and "बिल बना दो" had no way out, and the
model invented "email se bheju?". Review rules that came out of it:

- only an unambiguous "I did it" advances a step without the LLM; readings and conditions are judged
  against the step by the LLM, which keeps the fix unless it says fix_wrong (step_ok advances);
- "start ho gaya" / "bill bana do" before the check (diagnose or guide) lead to the explicit question; a
  no mid-guide resumes the same step; the confirm step never hands a reply to the LLM;
- natural confirmations ("हाँ, सब ठीक है", "yes it's working") count; a bill needs a real request;
- cars, trucks, fridges are refused before recall, guidance or learning;
- a vetted fix gets its +1 only with evidence it was carried out, and the bill claims nothing it didn't learn.
Third round: questions never count as "done" or as approval; a bill request is judged on its own clause;
symptoms, temporary success and contradictions are asked again; a voltage / pressure step needs the
reading; an early finish on a safety-tagged fix needs "sab wapas laga diya" before the bill; the model's
domain call refuses an unlisted car; custom fixes are captured only with the same evidence.
"""

import json
import re

import pytest
from conftest import say

from app.graph import rules
from app.graph.prompts import LINES, system_prompt
from app.graph.schemas import parse_decision
from app.services.llm import FakeLLM, set_llm

STEPS = ["Battery terminals ko saaf aur tight karo.", "Battery voltage 12V se upar hai ya nahi check karo.",
         "Starter button dabake click suno.", "Fuel pump fuse dekho, tight hai ya blown.",
         "Ab ek baar start karke dekho."]
L = {k: v["hinglish"] for k, v in LINES.items()}


def _last_mechanic(ctx: str) -> str:
    said = re.findall(r"^Mechanic: (.*)$", ctx, flags=re.M)
    return said[-1] if said else ""


def live_like(messages, mode):
    """Behaves like the live model: custom steps, then inside the guide it judges readings (12.6 V fine,
    11 V wrong fix) and otherwise asks a new question with phase "diagnose" and no fix_wrong (the drift)."""
    ctx = messages[-1]["content"]
    if mode == "json":
        if "Summarise" in messages[0]["content"]:
            return {"symptom": "Pulsar start nahi ho rahi", "cause": "loose battery terminal", "checks": [],
                    "steps": ["Battery terminals saaf karke tight karo"], "parts": [], "safety_tags": ["battery"]}
        return {"yes": {"say": "Theek hai.", "phase": "diagnose", "fix": None, "expects": "open"},
                "no": {"say": "Achha.", "phase": "diagnose", "fix": None, "expects": "open"}}
    if "CURRENT FIX" in ctx:
        last = _last_mechanic(ctx)
        if "12.6" in last or "sahi" in last:  # judges a reading fine (and, wrongly, a reply without one)
            data = {"phase": "guide", "fix": None, "expects": "open", "diagnosis": "battery ok", "step_ok": True}
            return "SAY: 12.6 volt sahi hai.\nJSON: " + json.dumps(data)
        if "11" in last:
            data = {"phase": "diagnose", "fix": None, "expects": "yes_no", "diagnosis": "weak battery",
                    "fix_wrong": True}
            return "SAY: Battery kamzor hai. Battery kitni purani hai, do saal se zyada?\nJSON: " + json.dumps(data)
        data = {"phase": "diagnose", "fix": None, "expects": "yes_no", "diagnosis": "starter", "yes": None, "no": None}
        return "SAY: Battery terminals saaf hain aur tight hain?\nJSON: " + json.dumps(data)
    data = {"phase": "guide", "fix": None, "expects": "open", "diagnosis": "no crank", "custom_steps": STEPS}
    return "SAY: Battery aur starter check karte hain.\nJSON: " + json.dumps(data)


async def _custom_guide(manager):
    llm = FakeLLM(live_like)
    set_llm(llm)
    job_id, _, _ = await manager.create("bike", "hinglish", None)
    _, end, _ = await say(manager, job_id, "Pulsar start nahi ho rahi, self se bhi nahi")
    assert (end["phase"], end["step"], end["steps"]) == ("guide", 0, 5)
    _, end, _ = await say(manager, job_id, "ho gaya")
    assert end["step"] == 1
    return job_id, llm


async def _splendor_guide(manager):
    job_id, _, _ = await manager.create("bike", "hinglish", None)
    await say(manager, job_id, "Bhai Splendor start nahi ho rahi, kick se bhi nahi")
    await say(manager, job_id, "haan")
    _, end, _ = await say(manager, job_id, "हाँ")
    assert (end["phase"], end["step"]) == ("guide", 0)
    return job_id


async def _finish_bill(manager, job_id):
    _, end, _ = await say(manager, job_id, "skip")
    assert end["expects"] == "approve"
    _, end, bill = await say(manager, job_id, "haan")
    assert end["phase"] == "done" and bill
    return bill


# --- the live conversation, end to end -------------------------------------------------------------
@pytest.mark.asyncio
async def test_live_conversation_now_reaches_the_bill(manager, db):
    job_id, llm = await _custom_guide(manager)

    # Step 2 asks for a voltage: "ho gaya" is not enough, and step_ok without a number is ignored.
    calls = len(llm.calls)
    says, end, _ = await say(manager, job_id, "ho gaya")
    assert (end["route"], end["step"], says) == ("ask_reading", 1, [L["reading_q"]]) and len(llm.calls) == calls
    _, end, _ = await say(manager, job_id, "voltage sahi hai")
    assert (end["route"], end["phase"], end["step"]) == ("llm", "guide", 1)
    _, end, _ = await say(manager, job_id, "ho gaya?")  # a question: to the model, not a step
    assert (end["route"], end["step"]) == ("llm", 1)

    # The reading the live model mishandled: it asks a new question without fix_wrong -> the fix stays.
    says, end, _ = await say(manager, job_id, "हाँ, 12 वोल्ट ही है।")
    assert (end["route"], end["phase"], end["step"]) == ("llm", "guide", 1)
    assert says == ["Battery terminals saaf hain aur tight hain?"]

    # A reading the model judges fine (step_ok): the app reads the next stored step.
    says, end, _ = await say(manager, job_id, "12.6 volt aa raha hai")
    assert (end["route"], end["phase"], end["step"]) == ("llm", "guide", 2)
    assert says == ["12.6 volt sahi hai.", STEPS[2]]

    # "I did it" with words from the step: no LLM.
    calls = len(llm.calls)
    _, end, _ = await say(manager, job_id, "ho gaya, starter button dabake dekh liya")
    assert (end["route"], end["step"]) == ("guide_step", 3) and len(llm.calls) == calls

    # "स्टार्ट हो गया" mid-guide -> the explicit question; a no resumes the same step.
    says, end, _ = await say(manager, job_id, "स्टार्ट हो गया।")
    assert (end["route"], end["phase"], end["llm_calls"]) == ("check_fixed", "confirm", 0)
    assert says == [L["fixed_check"]]
    says, end, _ = await say(manager, job_id, "nahi, abhi bhi problem hai")
    assert (end["route"], end["phase"], end["step"]) == ("resume_guide", "guide", 3)
    assert says == [L["resume_steps"], STEPS[3]]

    _, end, _ = await say(manager, job_id, "ho gaya")
    assert end["step"] == 4
    _, end, _ = await say(manager, job_id, "haan start ho gaya")
    assert end["route"] == "check_fixed"
    _, end, _ = await say(manager, job_id, "हाँ, सब ठीक है")
    assert (end["route"], end["phase"]) == ("repair_fixed", "jobcard")
    bill = await _finish_bill(manager, job_id)
    assert bill["learned"]["new"] is True and bill["learned"]["counted"] is False
    assert any(f.get("source") == "captured" or f.get("status") == "unverified" for f in db.fixes)
    assert len(llm.calls) - calls == 1  # only the background capture summary; no live LLM turn since


@pytest.mark.asyncio
async def test_model_can_still_leave_a_wrong_fix(manager, db):
    job_id, _ = await _custom_guide(manager)
    _, end, _ = await say(manager, job_id, "11 volt hai")
    assert (end["route"], end["phase"], end["step"]) == ("llm", "diagnose", None)
    assert (await manager.state(job_id))["fix"] is None


# --- learning only with evidence -------------------------------------------------------------------
@pytest.mark.asyncio
async def test_early_bill_on_a_vetted_fix_is_billed_but_not_counted(manager, db, llm):
    spark = next(f for f in db.fixes if f["symptom"].startswith("Bike start nahi ho rahi"))
    job_id = await _splendor_guide(manager)
    await say(manager, job_id, "ho gaya")
    says, end, _ = await say(manager, job_id, "ho gaya, bill bana do")
    assert (end["route"], end["phase"], says) == ("check_fixed", "confirm", [L["bill_first"]])
    # Steps left on a fuel / hot-engine fix: an explicit close-up confirmation before the bill.
    says, end, _ = await say(manager, job_id, "haan")
    assert (end["route"], end["phase"], says) == ("close_up", "confirm", [L["close_up_q"]])
    says, end, _ = await say(manager, job_id, "nahi")
    assert (end["route"], says) == ("close_up", [L["close_up_wait"]])
    _, end, _ = await say(manager, job_id, "bill bana do")
    assert end["route"] == "close_up"
    _, end, _ = await say(manager, job_id, "haan sab laga diya")
    assert end["route"] == "repair_fixed" and not (end.get("saved") or {}).get("outcome")
    assert spark["confirmations"] == 23
    await say(manager, job_id, "purana hi saaf kiya")
    bill = await _finish_bill(manager, job_id)
    assert bill["learned"] == {"cause": spark["cause"], "new": False, "status": "demo", "counted": False,
                               "confirmations": 23}


@pytest.mark.asyncio
async def test_last_step_and_it_works_counts(manager, db, llm):
    spark = next(f for f in db.fixes if f["symptom"].startswith("Bike start nahi ho rahi"))
    job_id = await _splendor_guide(manager)
    for _ in range(4):
        _, end, _ = await say(manager, job_id, "ho gaya")
    assert end["step"] == 4 and end["steps"] == 5
    says, end, _ = await say(manager, job_id, "kick maari, start ho gayi")
    assert end["route"] == "check_fixed" and says == [L["fixed_check"]]
    _, end, _ = await say(manager, job_id, "haan")
    assert end["route"] == "repair_fixed" and spark["confirmations"] == 24


@pytest.mark.asyncio
async def test_bill_request_in_diagnose_asks_first_and_claims_no_learning(manager, db, llm):
    job_id, _, _ = await manager.create("bike", "hinglish", None)
    await say(manager, job_id, "Bhai Splendor start nahi ho rahi, kick se bhi nahi")
    calls = len(llm.calls)
    says, end, _ = await say(manager, job_id, "नहीं हो गया, बिल बना दो।")
    assert (end["route"], end["phase"]) == ("check_fixed", "confirm") and says == [L["bill_first"]]
    _, end, bill = await say(manager, job_id, "बिल बना दो")  # not a yes: asked again, nothing billed
    assert (end["route"], end["phase"], bill) == ("clarify", "confirm", None)
    _, end, _ = await say(manager, job_id, "theek hai bill bana do")  # "theek hai" is not a yes to "fixed?"
    assert end["route"] == "clarify"
    _, end, _ = await say(manager, job_id, "हाँ, बिल बना दो")
    assert (end["route"], end["phase"]) == ("repair_fixed", "jobcard")
    _, end, _ = await say(manager, job_id, "skip")
    _, end, bill = await say(manager, job_id, "haan?")  # a question is not an approval
    assert (end["expects"], bill) == ("approve", None)
    _, end, bill = await say(manager, job_id, "haan")
    assert end["phase"] == "done" and bill["learned"] is None
    assert llm.calls[calls:].count("stream") == 0


# --- the confirm step never goes back to the LLM -----------------------------------------------------
@pytest.mark.asyncio
async def test_confirm_replies_stay_in_confirm(manager, db, llm):
    job_id = await _splendor_guide(manager)
    for _ in range(5):
        _, end, _ = await say(manager, job_id, "ho gaya")
    assert end["phase"] == "confirm"
    calls = len(llm.calls)
    for text in ("haan relay badla", "internet pe dekho", "bill kitna hua?", "nahi, sab theek hai", "haan nahi hua",
                 "abhi ke liye chal gayi", "haan chal gayi par thoda jhatka", "theek hai bill bana do",
                 "Fixed only for a second", "Haan bill bana do clutch slipping",
                 "fixed, engine stalls", "yes bill please brakes failed"):
        _, end, _ = await say(manager, job_id, text)
        assert (end["route"], end["phase"]) == ("clarify", "confirm"), text
    assert len(llm.calls) == calls
    _, end, _ = await say(manager, job_id, "yes it's working")
    assert end["route"] == "repair_fixed"


@pytest.mark.asyncio
async def test_guide_questions_and_readings_reach_the_model(manager, db, llm):
    job_id = await _splendor_guide(manager)
    for text in ("haan, kitna tight karna hai", "plug kaala hai", "ho gaya par abhi bhi kick nahi lag rahi"):
        calls = len(llm.calls)
        await say(manager, job_id, text)
        assert "stream" in llm.calls[calls:], text


# --- unsupported vehicles ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_car_is_refused_before_recall_and_the_job_starts_over(manager, db, llm):
    job_id, _, _ = await manager.create("bike", "hinglish", None)
    says, end, _ = await say(manager, job_id, "क्रेटा है हुंडई क्रेटा है, गाड़ी स्टार्ट नहीं हो रहा है।")
    assert (end["route"], end["phase"], end["llm_calls"]) == ("unsupported", "intake", 0)
    assert says == [L["unsupported_bike"]] and llm.calls == []
    st = await manager.state(job_id)
    assert st["complaint"] == "" and not st.get("candidates") and not st.get("facts")

    says, end, _ = await say(manager, job_id, "Bhai Splendor start nahi ho rahi, kick se bhi nahi")
    assert (end["route"], end["phase"]) == ("llm", "diagnose")
    st = await manager.state(job_id)
    assert "क्रेटा" not in st["complaint"]

    # Once a supported model is known, a passing mention of a car is not the job.
    _, end, _ = await say(manager, job_id, "car ke peeche khadi thi, haan petrol hai")
    assert end["route"] != "unsupported"


@pytest.mark.asyncio
async def test_car_mid_job_and_fridge_for_ac(manager, db, llm):
    job_id, _, _ = await manager.create("bike", "hinglish", None)
    await say(manager, job_id, "gaadi start nahi ho rahi")
    _, end, _ = await say(manager, job_id, "ye toh Maruti Swift hai")
    assert (end["route"], end["phase"]) == ("unsupported", "intake")
    ac, _, _ = await manager.create("ac", "english", None)
    says, end, _ = await say(manager, ac, "the fridge is not cooling")
    assert end["route"] == "unsupported" and says == [LINES["unsupported_ac"]["english"]]


# --- rules ------------------------------------------------------------------------------------------
def test_rules():
    step = STEPS[0]
    for text in ("haan ho gaya, terminals saaf kar diye", "terminals tight kar diya", "हाँ कर दिया", "saaf kar diya"):
        assert rules.completion_report(text, step), text
    for text in ("हाँ, 12 वोल्ट ही है।", "haan tight hai", "haan 11 volt hai", "ho gaya, plug kaala tha",
                 "ho gaya par awaaz", "kar diya, relay bhi badla", "haan shayad ho gaya", "ho gaya kya?"):
        assert not rules.completion_report(text, step), text

    for text in ("हाँ, सब ठीक है", "yes it's working", "all good", "haan chal gayi", "সব ঠিক আছে", "problem solved"):
        assert rules.outcome(text) == rules.FIXED, text
    for text in ("nahi, sab theek hai", "sab theek hai par awaaz", "theek hai", "ho gaya"):
        assert rules.outcome(text) == rules.ASK_AGAIN, text

    for text in ("बिल बना दो", "नहीं हो गया, बिल बना दो।", "bill bana do bhai", "bill please", "বিল করে দাও",
                 "make the invoice", "bill chahiye"):
        assert rules.wants_bill(text), text
    for text in ("बिल्कुल", "haan bilkul", "bill", "bill kitna hua?", "bill kaise banega", "bill bana diya",
                 "bill mat banao", "abhi bill nahi chahiye", "বিল দেবেন না"):
        assert not rules.wants_bill(text), text
    for text in ("nahi chahiye bill", "mat banao bill", "bill do sau ka hai", "bill ready hai", "bill send kar diya",
                 "nahi bill bana do", "don't make the bill"):
        assert not rules.wants_bill(text), text
    for text in ("Nahi, bill bana do", "bill de do", "bill banana hai", "नहीं हो गया बिल बना दो"):
        assert rules.wants_bill(text), text
    assert rules.confirms_before_bill("haan, bill bana do") and rules.confirms_before_bill("haan chal gayi, bill bana do")
    for text in ("bill bana do", "theek hai bill bana do", "haan par awaaz hai, bill bana do", "nahi, bill bana do"):
        assert not rules.confirms_before_bill(text), text

    assert rules.outcome("problem nahi gayi") == rules.NOT_FIXED and rules.outcome("dikkat nahi gayi") == rules.NOT_FIXED
    assert rules.outcome("phir se band ho gayi") == rules.NOT_FIXED
    assert rules.outcome("haan, ek baar mein start ho gayi") == rules.FIXED
    for text in ("haan nahi hua", "abhi ke liye chal gayi", "ek baar start hui", "chal gayi lekin pickup kam",
                 "nahi koi problem nahi"):
        assert rules.outcome(text) == rules.ASK_AGAIN, text

    assert rules.needs_reading("Battery voltage 12V se upar hai ya nahi check karo.")
    assert rules.needs_reading("Multimeter se band engine pe battery voltage dekho.")
    for step in ("Gap check karo, lagbhag 0.6 se 0.7 mm hona chahiye. Feeler gauge se set karo.",
                 "Ab kick maar ke start karke dekho.", "Outdoor unit ki jaali aur condenser ko halke pressure se dho lo."):
        assert not rules.needs_reading(step), step
    assert rules.is_question("ho gaya?") and rules.is_question("ho gaya kya") and not rules.is_question("ho gaya")
    assert rules.affirms("haan sab laga diya") and rules.affirms("ho gaya")
    assert not rules.affirms("nahi") and not rules.affirms("haan par ek bolt baaki") and not rules.affirms("laga diya?")

    for text in ("स्टार्ट हो गया।", "haan chal gayi", "ab theek ho gaya", "AC cooling aa rahi hai"):
        assert rules.says_working(text), text
    for text in ("start nahi ho rahi", "start ho gaya par band ho gaya", "kal start ho gaya tha", "haan",
                 "start ho gaya kya?", "shayad theek ho gaya"):
        assert not rules.says_working(text), text

    for text, trade in (("Hyundai Creta start nahi ho rahi", "bike"), ("Honda City ka AC", "ac"), ("meri car", "bike"),
                        ("ट्रैक्टर", "bike"), ("washing machine", "ac")):
        assert rules.unsupported_vehicle(text, trade), text
    for text, trade in (("Splendor start nahi ho rahi", "bike"), ("check car diya", "bike"), ("bas ho gaya", "bike"),
                        ("Honda Shine", "bike"), ("Activa", "bike"), ("washing machine", "bike")):
        assert not rules.unsupported_vehicle(text, trade), text


@pytest.mark.asyncio
async def test_custom_fix_finished_early_is_billed_not_captured(manager, db):
    job_id, llm = await _custom_guide(manager)
    _, end, _ = await say(manager, job_id, "bill bana do")
    assert end["route"] == "check_fixed"
    _, end, _ = await say(manager, job_id, "haan")  # custom fix has no safety tags: no close-up question
    assert end["route"] == "repair_fixed"
    bill = await _finish_bill(manager, job_id)
    assert bill["learned"] is None and "json" not in llm.calls
    assert not any(f.get("source") == "captured" or f.get("status") == "unverified" for f in db.fixes)


@pytest.mark.asyncio
async def test_model_domain_call_refuses_an_unlisted_vehicle(manager, db):
    def scoped(messages, mode):
        ctx = messages[-1]["content"]
        if mode == "json":
            return {}
        out = "Tata Ace" in ctx or "Splendor" in ctx  # the second is a wrong call the app must ignore
        data = {"phase": "diagnose", "fix": None, "expects": "open", "domain": "out_of_scope" if out else "unknown"}
        return "SAY: Battery check karo.\nJSON: " + json.dumps(data)

    set_llm(FakeLLM(scoped))
    job_id, _, _ = await manager.create("bike", "hinglish", None)
    says, end, _ = await say(manager, job_id, "Mera Tata Ace start nahi ho raha")
    assert (end["route"], end["phase"], says) == ("unsupported", "intake", [L["unsupported_bike"]])
    assert not (await manager.state(job_id)).get("facts")
    says, end, _ = await say(manager, job_id, "Splendor start nahi ho rahi")  # known bike model: never refused
    assert (end["route"], end["phase"]) == ("llm", "diagnose") and says == ["Battery check karo."]


def test_fourth_round_rules():
    # outcome(): partial, temporary and future claims are asked again; English negated success is not fixed
    for text in ("it's mostly working", "thoda theek hua", "pehle se better hai", "abhi tak theek hai",
                 "it's working for the moment", "so far so good", "theek ho jayega", "it'll be fine"):
        assert rules.outcome(text) == rules.ASK_AGAIN, text
    for text in ("it isn't working now", "it's not fixed", "it hasn't been fixed", "it didn't start"):
        assert rules.outcome(text) == rules.NOT_FIXED, text
    assert not rules.says_working("it isn't working now")
    for text in ("yes it's working", "haan chal gayi", "all good", "haan, ek baar mein start ho gayi"):
        assert rules.outcome(text) == rules.FIXED, text

    # confirms_before_bill(): the whole utterance, including what follows the request
    assert rules.confirms_before_bill("haan bill bana do jaldi")
    for text in ("haan, bill bana do, bas thodi awaaz hai", "haan bill bana do par pickup kam hai",
                 "haan, bill bana do, shayad theek hai"):
        assert not rules.confirms_before_bill(text), text

    # affirms(): only a present-tense "closed up"
    for text in ("haan", "haan ji", "ho gaya", "haan sab laga diya", "sab wapas theek se laga diya",
                 "cap aur cover laga diya", "yes, I've put everything back"):
        assert rules.affirms(text), text
    for text in ("haan, cap baad mein lagaunga", "haan kal laga dunga", "haan ek bolt baaki hai", "laga diya?",
                 "sab laga diya bas ek bolt baaki", "abhi laga raha hoon", "laga diya tha kal"):
        assert not rules.affirms(text), text


@pytest.mark.asyncio
async def test_close_up_waits_for_a_clean_answer(manager, db, llm):
    job_id = await _splendor_guide(manager)
    await say(manager, job_id, "bill bana do")
    await say(manager, job_id, "haan")
    for text in ("haan, cap baad mein lagaunga", "haan ek bolt baaki hai",
                 "Next", "Nikal gaya", "Khul gaya", "haan ho raha hai"):
        says, end, _ = await say(manager, job_id, text)
        assert (end["route"], says) == ("close_up", [L["close_up_wait"]]), text
    _, end, _ = await say(manager, job_id, "ho gaya")
    assert end["route"] == "repair_fixed"



def test_fifth_round_rules():
    # A success word is not sufficient when the remainder of the utterance is unexplained.
    for text in ("Fixed only for a second", "fixed only briefly", "fixed a second ago",
                 "fixed, engine stalls", "starter relay fixed engine stalls", "bike fixed clutch slipping",
                 "हाँ, स्टार्ट हो गया, क्लच स्लिप कर रहा है", "সব ঠিক আছে ব্রেক কাজ করছে না"):
        assert rules.outcome(text) != rules.FIXED, text
        assert not rules.says_working(text), text
    for text in ("हाँ, सब ठीक है", "haan chal gayi", "yes it's working", "it works now", "সব ঠিক আছে",
                 "haan, ek baar mein start ho gayi", "kick maari, start ho gayi", "AC cooling aa rahi hai",
                 "engine start ho gaya", "haan ab koi problem nahi", "problem solved", "haan ji"):
        assert rules.outcome(text) == rules.FIXED, text
    for text in ("kick maari, start ho gayi", "engine start ho gaya", "AC cooling aa rahi hai"):
        assert rules.says_working(text), text
    # Natural yeses that must not be asked again: "it's", the bike's name, thanks, "ho gaya, ..."
    for text in ("yes, it's fixed", "it's fixed now", "Splendor start ho gayi", "meri Activa chal gayi",
                 "haan chal gayi, thank you", "ho gaya, chal gayi", "हाँ, स्प्लेंडर चल गई, धन्यवाद",
                 "haan ek dum theek hai"):
        assert rules.outcome(text) == rules.FIXED, text
    for text in ("Splendor start ho gayi, clutch slipping", "it's fixed for now", "thank you, it's not fixed",
                 "ho gaya, chal gayi par awaaz hai", "Splendor fixed only briefly"):
        assert rules.outcome(text) != rules.FIXED, text

    # Both halves must match in full: never discard an unfamiliar symptom after a bill request.
    for text in ("Haan bill bana do clutch slipping", "haan, bill bana do, brake failed",
                 "yes bill please brakes failed", "yes, make the invoice, engine stalls",
                 "haan bill bana do tomorrow", "haan bill bana do?", "haan bill bana do nahi",
                 "bill bana do", "fixed only briefly, bill bana do", "हाँ बिल बना दो क्लच स्लिप है",
                 "হ্যাঁ বিল করে দাও ব্রেক খারাপ"):
        assert not rules.confirms_before_bill(text), text
    for text in ("haan bill bana do jaldi", "haan, bill bana do", "haan chal gayi, bill bana do",
                 "yes, make the invoice", "yes, bill please", "हाँ, बिल बना दो", "হ্যাঁ বিল করে দাও"):
        assert rules.confirms_before_bill(text), text

    # Navigation, disassembly and ongoing actions are not close-up completion.
    for text in ("Next", "Nikal gaya", "Khul gaya", "next step", "aage", "haan ho raha hai",
                 "lag gaya", "haan ho gaya tha", "haan cover abhi khula hai", "haan ek bolt baaki hai",
                 "अगला", "निकल गया", "खुल गया", "পরেরটা", "খুলেছি", "cover laga diya yesterday",
                 "cover laga diya only temporarily", "haan sab laga diya?"):
        assert not rules.affirms(text), text
    for text in ("haan", "haan ji", "ho gaya", "done", "yes done", "haan sab laga diya",
                 "cap aur cover laga diya", "yes, I've put everything back", "हाँ सब लगा दिया", "হয়ে গেছে"):
        assert rules.affirms(text), text


def test_prompt_and_schema():
    bike = system_prompt({"trade": "bike", "lang": "hinglish"})
    assert "only help with motorcycles and scooters" in bike and "Never offer or promise them" in bike
    assert '"step_ok": false, "fix_wrong": false' in bike
    assert "only help with air conditioners" in system_prompt({"trade": "ac", "lang": "bangla"})
    d = parse_decision({"phase": "guide", "step_ok": "true", "fix_wrong": "maybe", "domain": "Out of scope"})
    assert d.step_ok is True and d.fix_wrong is False and d.domain == "out_of_scope"
    assert parse_decision({"phase": "diagnose", "domain": "car"}).domain == "unknown"
    assert parse_decision({"phase": "diagnose"}).fix_wrong is False
