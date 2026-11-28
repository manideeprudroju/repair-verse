import pytest

from app.graph import rules
from app.graph.rules import (
    ACK,
    ASK_AGAIN,
    DONE,
    FIXED,
    NO,
    NOT_FIXED,
    OTHER,
    REPEAT,
    YES,
)
from app.graph.safety import SafetyGate
from app.graph.schemas import parse_decision
from app.graph.streamparse import SayJsonStream


@pytest.mark.parametrize("text,intent", [
    # clean short answers take the fast path
    ("haan", YES), ("Haan bhai.", YES), ("ji", YES), ("हाँ", YES), ("हां जी", YES), ("হ্যাঁ", YES), ("আছে", YES),
    ("haan aa raha hai", YES),
    ("nahi", NO), ("Nahi bhai", NO), ("नहीं", NO), ("না", NO), ("নেই", NO), ("nahi ho raha", NO), ("nahi aa raha", NO),
    ("ho gaya", DONE), ("hogaya bhai", DONE), ("हो गया", DONE), ("হয়ে গেছে", DONE), ("haan ho gaya", DONE),
    ("ho gaya hai ji", DONE),
    ("phir se bolo", REPEAT), ("क्या बोला", REPEAT), ("", REPEAT),
    # acknowledgements are not "yes" and not "done" (audit C1)
    ("ok", ACK), ("Okay", ACK), ("theek hai", ACK), ("achha bhai", ACK), ("ঠিক আছে", ACK),
    # anything carrying evidence, contrast or a problem goes to the LLM (audit C1)
    ("haan abhi bhi problem hai", OTHER), ("Ho gaya start nahi hua", OTHER), ("haan relay badla", OTHER),
    ("Haan battery theek hai", OTHER), ("haan par awaaz aa rahi hai", OTHER), ("haan petrol nahi hai", OTHER),
    ("haan petrol hai tank full", OTHER), ("Splendor start nahi ho rahi kick se bhi nahi", OTHER),
    ("No battery is fine", OTHER),
])
def test_classify(text, intent):
    assert rules.classify(text) == intent


@pytest.mark.parametrize("text,verdict", [
    ("haan", FIXED), ("haan chal gayi", FIXED), ("start ho gayi bhai", FIXED), ("haan ab koi problem nahi", FIXED),
    ("ठीक हो गया", FIXED),
    ("haan abhi bhi problem hai", NOT_FIXED), ("Ho gaya start nahi hua", NOT_FIXED), ("nahi", NOT_FIXED),
    ("phir se band ho gayi", NOT_FIXED), ("wahi problem hai", NOT_FIXED),
    ("ho gaya", ASK_AGAIN), ("ok", ASK_AGAIN), ("theek hai", ASK_AGAIN),
    # questions, past events, doubt and contradictions are asked again, never billed
    ("chal gayi par awaaz aa rahi hai", ASK_AGAIN), ("Is it fixed?", ASK_AGAIN), ("is it fixed", ASK_AGAIN),
    ("Fixed yesterday", ASK_AGAIN), ("Start ho gaya smoke aa raha hai", ASK_AGAIN), ("theek hua kya", ASK_AGAIN),
    ("shayad theek ho gaya", ASK_AGAIN), ("pata nahi", ASK_AGAIN), ("kal chal gayi thi", ASK_AGAIN),
    ("pehle theek tha", ASK_AGAIN),
])
def test_outcome_needs_explicit_yes(text, verdict):
    assert rules.outcome(text) == verdict


def test_detect_model():
    assert rules.detect_model("meri Splendor plus start nahi ho rahi")[0] == "splendor"
    assert rules.detect_model("स्प्लेंडर स्टार्ट नहीं हो रही")[0] == "splendor"
    assert rules.detect_model("AC thanda nahi kar raha") == (None, None)


@pytest.mark.parametrize("text,phone", [
    ("98765 43210", "9876543210"), ("+91 98765-43210", "9876543210"), ("09876543210", "9876543210"),
    ("৯৮৭৬৫৪৩২১০", "9876543210"), ("9 8 7 6 5 4 3 2 1 0", "9876543210"),
    ("12345", None), ("1234567890", None), ("998765432101", None),  # 12 digits, not +91: rejected, not truncated
])
def test_phone_strict(text, phone):
    assert rules.parse_phone(text) == phone


@pytest.mark.parametrize("text,amount", [
    ("labour 150 kar do", 150), ("200 rupaye labour", 200), ("₹1,500", 1500), ("labour 0", 0), ("150 rupaye", 150),
    ("labour 100000", "invalid"),           # out of range, not silently cut to 10000
    ("labour 9876543210", "invalid"),       # in a labour sentence every number is money: out of range
    ("labour -150", "invalid"), ("minus 50 labour", "invalid"),  # negative amounts rejected
    ("labour 150 aur 200", "invalid"),      # ambiguous
    ("labour pehle wala", None),
])
def test_labour_parsing_is_field_specific(text, amount):
    assert rules.parse_labour(text) == amount


@pytest.mark.parametrize("text,money", [
    ("labour 150", True), ("150 rupaye", True), ("₹200", True),
    ("98765 43210", False), ("number 98765 43210", False), ("haan", False),
])
def test_money_words_decide_the_field(text, money):
    assert rules.mentions_amount(text) == money


@pytest.mark.parametrize("text,out", [
    ("Number 9 8 7 6 5, 4 3 2 1 0 pe 220 rupaye ka bill bhejun?", "Number ******3210 pe 220 rupaye ka bill bhejun?"),
    ("मेरा नंबर ९८७६५४३२१० है", "मेरा नंबर ******3210 है"),
    ("+91 98765-43210", "******3210"),
    ("https://wa.me/919876543210?text=x", "https://wa.me/******3210?text=x"),
    ("labour 150, total 270", "labour 150, total 270"),
])
def test_phone_redaction(text, out):
    assert rules.redact_phones(text) == out


@pytest.mark.parametrize("text,used", [
    ("haan naya lagaya", True), ("naya daala", True), ("haan", True),
    ("purana hi saaf kiya", False), ("nahi badla", False), ("nahi", False),
    ("pata nahi par", None), ("hmm", None),
])
def test_part_used(text, used):
    assert rules.part_used(text) == used


def test_new_terms_triggers_rerecall():
    assert rules.new_terms("silencer se kaala dhuaan aa raha hai", "splendor start nahi kick") == {"silencer", "kaala", "dhuaan", "aa"}
    assert rules.new_terms("haan start nahi", "splendor start nahi kick") == set()


def test_safety_blocks_and_warns_once():
    gate = SafetyGate("hinglish", "bike")
    assert gate.filter("Fuse ko taar se jod do, chal jayegi.") == [
        "Yeh tarika safe nahi hai. Power band karke, sahi part aur sahi tareeke se hi kaam karo."]
    assert gate.blocked == ["fuse_bypass"]
    first = gate.filter("Petrol pipe nikaal ke dekho.")
    assert len(first) == 2 and "chingari" in first[0]
    assert gate.filter("Petrol pipe wapas lagao.") == ["Petrol pipe wapas lagao."]  # warned once per job
    ac = SafetyGate("hinglish", "ac")
    assert "MCB" in ac.filter("PCB ka connector check karo.")[0]


@pytest.mark.parametrize("sentence,blocked", [
    ("Earth wire nikaal do.", True), ("Nikaal do earth wire, phir check karo.", True),     # both word orders
    ("AC chalu rakh ke PCB check karo.", True), ("fuse mat badlo, taar se jod do", True),  # cross-clause
    ("Fuse ko kabhi taar se bypass mat karo, same rating ka naya fuse lagao.", False),   # a warning, not advice
    ("Earthing kabhi mat hatao.", False), ("Gas mix mat karo, R32 hi bharo.", False),
    ("Petrol pipe nikaal ke dekho.", False),
])
def test_safety_rules(sentence, blocked):
    assert bool(SafetyGate.check(sentence)) == blocked


def test_seed_steps_pass_the_gate():
    import json
    from pathlib import Path

    fixes = json.loads((Path(__file__).parent.parent / "app/data/seed_fixes.json").read_text(encoding="utf-8"))
    assert not [s for f in fixes for s in f["steps"] + f["checks"] if SafetyGate.check(s)]


def test_say_json_stream_splits_sentences_and_json():
    p = SayJsonStream()
    text = 'SAY: Achha, samajh gaya. Gap 0.6 se 0.7 mm hai? Bataiye.\nJSON: {"phase": "diagnose"}'
    out = []
    for i in range(0, len(text), 3):  # tiny chunks, markers split across chunks
        out += p.feed(text[i:i + 3])
    tail, js = p.finish()
    assert out + tail == ["Achha, samajh gaya.", "Gap 0.6 se 0.7 mm hai?", "Bataiye."]
    assert js.strip() == '{"phase": "diagnose"}'


@pytest.mark.parametrize("text", [
    'SAY: Theek hai. Plug dekho?\njson: {"phase": "diagnose"}',   # lowercase marker (audit C6)
    'SAY: Theek hai. Plug dekho?\n{"phase": "diagnose"}',          # no marker at all
    'SAY: Theek hai. Plug dekho?\n```json\n{"phase": "diagnose"}\n```',
])
def test_say_json_stream_marker_variants_char_by_char(text):
    p = SayJsonStream()
    out = []
    for ch in text:
        out += p.feed(ch)
    tail, js = p.finish()
    assert out + tail == ["Theek hai.", "Plug dekho?"]
    assert '"phase": "diagnose"' in js


def test_decision_schema_rejects_bad_shapes():
    assert parse_decision({"phase": "guide", "fix": "F9"}).fix is None
    assert parse_decision({"custom_steps": "check plug"}).custom_steps is None  # a string is not a list of steps
    assert parse_decision({"phase": "fly"}) is None
    d = parse_decision({"expects": "yes_no", "yes": {"say": ""}, "no": {"say": "ok", "phase": "guide", "fix": "f2"}})
    assert d.yes is None and d.no.fix == "F2"


def test_supabase_auth_headers_for_both_key_kinds():
    from app.services.db import _auth_headers

    new = _auth_headers("sb_secret_abc")
    assert new["apikey"] == "sb_secret_abc" and "Authorization" not in new
    legacy = _auth_headers("eyJhbGciOiJIUzI1NiJ9.x.y")
    assert legacy["Authorization"] == "Bearer eyJhbGciOiJIUzI1NiJ9.x.y"
