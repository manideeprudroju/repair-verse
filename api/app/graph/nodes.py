"""Graph nodes. Only `reason` calls the LLM; every other node is plain code.

Rules that came out of the technical audit:
- Everything spoken goes through `emit()` / the safety gate first. A blocked sentence means the
  LLM decision that came with it is thrown away: the job does not advance (C2).
- LLM output is validated against typed schemas; invalid or cut-off output never changes the
  job's phase, fix or step (C6).
- "Is it fixed?" needs an explicit yes; the outcome is recorded before (and independent of)
  the bill (C1, billing).
- A model-specific fix is only used once the vehicle model is confirmed (D5).
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
import urllib.parse

from langgraph.config import get_stream_writer

from app.config import settings
from app.graph import rules
from app.graph.prompts import line, reason_messages, spoken_phone
from app.graph.safety import SafetyGate
from app.graph.schemas import parse_decision
from app.graph.streamparse import SayJsonStream
from app.services import search as web_search
from app.services.db import get_db
from app.services.embed import embed
from app.services.llm import get_llm, parse_json_loose

log = logging.getLogger(__name__)

_CONCAT = ("streamed", "events", "blocked", "facts")


# ---------------------------------------------------------------------------
# Speaking
# ---------------------------------------------------------------------------
def emit(state: dict, sentences: list[str], tags: list[str] | None = None) -> dict:
    """Gate and stream sentences to the client now. Returns the state update for the node."""
    writer = get_stream_writer()
    gate = SafetyGate(state.get("lang") or "hinglish", state.get("trade") or "bike", state.get("warned"))
    out = gate.warnings_for(tags or [])
    for s in sentences:
        out += gate.filter(s)
    for s in out:
        writer({"type": "say", "text": s})
    if gate.blocked:
        log.warning("safety gate blocked: %s", gate.blocked)
    return {"streamed": out, "warned": gate.warned, "blocked": list(gate.blocked)}


def _merge(*updates: dict) -> dict:
    merged: dict = {}
    for u in updates:
        for k, v in u.items():
            if k in _CONCAT and k in merged:
                merged[k] = merged[k] + v
            else:
                merged[k] = v
    return merged


def _lang(state: dict) -> str:
    return state.get("lang") or "hinglish"


def _fact(q: str, a: str) -> str:
    return f"Q: {q.strip()[:160]} -> A: {a.strip()[:120]}"


# ---------------------------------------------------------------------------
# Orchestrator (rules only)
# ---------------------------------------------------------------------------
async def classify(state: dict) -> dict:
    utt = state.get("utterance", "")
    update: dict = {"intent": rules.classify(utt)}
    if not state.get("model_key"):
        key, name = rules.detect_model(utt)
        if key:
            update.update(model_key=key, model_name=name)
    if (state.get("phase") or "intake") == "intake":
        update["complaint"] = f"{state.get('complaint') or ''} {utt}".strip()
    return update


def _asks(text: str | None) -> bool:
    """A yes/no answer is only expected after an actual question."""
    return "?" in (text or "")


def _should_recall(state: dict) -> bool:
    """Search again when the mechanic adds material new evidence (audit D1)."""
    utt = state.get("utterance", "")
    if not state.get("candidates"):
        return rules.content_words(f"{state.get('complaint', '')} {utt}") >= 2
    return len(rules.new_terms(utt, state.get("recall_q") or state.get("complaint", ""))) >= 2


def _current_step(state: dict) -> str:
    steps = (state.get("fix") or {}).get("steps") or []
    idx = state.get("step_idx", 0)
    return steps[idx] if idx < len(steps) else ""


def route(state: dict) -> str:
    phase, intent = state.get("phase") or "intake", state.get("intent")
    utt = state.get("utterance", "")
    if phase == "done":
        return "closed"
    if intent == rules.REPEAT and state.get("last_say"):
        return "repeat"
    # A car / truck / fridge is refused before any recall, guidance or learning (unless a supported
    # model is already established for this job, in which case a passing mention is not the job).
    if (phase in ("intake", "diagnose", "guide", "confirm") and not state.get("model_key")
            and rules.unsupported_vehicle(utt, state.get("trade") or "bike")):
        return "unsupported"
    if phase == "intake":
        return "recall"
    # "bill bana do" / "start ho gaya" outside the confirm step: ask "is it fully fixed?" first. This comes
    # before the research offer, a pending model question and step routing; it never bills by itself and
    # never uses a fix whose model is unconfirmed.
    if phase in ("diagnose", "guide") and (rules.wants_bill(utt) or rules.says_working(utt)):
        return "check_fixed"
    if state.get("research_offer"):  # we asked "internet pe research karun?"
        if intent == rules.YES:
            return "research"
        if intent == rules.NO:
            return "decline_research"
        if intent in (rules.ACK, rules.DONE):
            return "clarify"
        return "reason"
    if (phase in ("diagnose", "guide") and rules.wants_research(utt)
            and web_search.enabled() and not state.get("research_done")):
        return "research"  # the mechanic asked for it: that is consent
    if phase == "diagnose":
        if state.get("pending_fix") and state.get("model_key"):
            return "resume_fix"
        pending = state.get("pending") or {}
        if (intent in (rules.YES, rules.NO) and pending.get(intent.lower())
                and pending.get("question") == state.get("question")):
            return "take_branch"
        if intent in (rules.ACK, rules.DONE) and state.get("expects") == "yes_no" and _asks(state.get("last_say")):
            # "theek hai" / "ok" does not answer "Petrol hai?": ask once, then let the model read it in context
            return "reason" if state.get("clarified") == state.get("question") else "clarify"
        if intent == rules.OTHER and _should_recall(state):
            return "recall"
        return "reason"
    if phase == "guide":
        step = _current_step(state)
        if rules.is_question(utt):
            return "reason"  # "ho gaya?" asks; it does not report the step done
        # Only "I did it" advances without the LLM; a measurement or a condition is judged against the
        # step by the LLM (which may set step_ok, or fix_wrong to leave this fix).
        if intent == rules.DONE or (intent == rules.OTHER and rules.completion_report(utt, step)):
            return "ask_reading" if rules.needs_reading(step) else "guide_step"  # a voltage step needs the number
        if intent in (rules.YES, rules.ACK):
            return "nudge"  # "haan" / "ok" after an instruction is not "done"
        return "reason"
    if phase == "confirm":
        # Every reply stays in the confirm step: no LLM, so the job cannot drift back into diagnosis.
        if state.get("close_up") == "asked":  # "jo khola tha, sab wapas laga diya?"
            return "repair_fixed" if rules.affirms(utt) else "close_up"
        if rules.wants_bill(utt):  # "haan, bill bana do" = yes only if the part before the request is a clean yes
            verdict = rules.FIXED if rules.confirms_before_bill(utt) else rules.ASK_AGAIN
        else:
            verdict = rules.outcome(utt)
        if verdict == rules.FIXED and state.get("close_up") == "needed":
            return "close_up"  # finished early on a safety-tagged fix: confirm it is closed up before the bill
        if verdict == rules.NOT_FIXED and state.get("resume_step") is not None:
            return "resume_guide"  # asked early (mid-steps): finish the remaining steps, record nothing
        return {rules.FIXED: "repair_fixed", rules.NOT_FIXED: "not_fixed"}.get(verdict, "clarify_fixed")
    if phase == "jobcard":
        return "jobcard"
    return "reason"


# ---------------------------------------------------------------------------
# Recall agent: hybrid search over vetted fixes
# ---------------------------------------------------------------------------
async def recall(state: dict) -> dict:
    t0 = time.perf_counter()
    utt = state.get("utterance", "")
    if (state.get("phase") or "intake") == "intake" or not state.get("recall_q"):
        text = state.get("complaint") or utt
    else:
        text = f"{state['recall_q']} {utt}"
    query = rules.recall_query(text)
    # Embed the cleaned query, not the raw sentence: filler words ("...rahi hai aur...") pull every
    # Hinglish fix closer and let off-topic speech pass the gate. RECALL_MIN_SIMILARITY was measured
    # on cleaned queries (scripts/check_recall.py).
    emb = await embed(query) if query else None
    try:
        rows = await get_db().match_fixes(query, emb, state.get("trade") or "bike", state.get("model_key"),
                                          state.get("excluded_ids") or [], 5)
    except Exception as e:
        log.warning("recall failed: %s", e)
        rows = []
    candidates = []
    for i, r in enumerate(rows, 1):
        c = {k: r.get(k) for k in ("id", "model", "model_key", "symptom", "cause", "checks", "steps", "parts",
                                   "labour_inr", "safety_tags", "confirmations", "status")}
        c["sid"] = f"F{i}"
        candidates.append(c)
    timings = dict(state.get("timings") or {}, recall_ms=int((time.perf_counter() - t0) * 1000))
    return {"candidates": candidates, "phase": "diagnose", "recall_q": text[-600:], "timings": timings,
            "pending": None}


# ---------------------------------------------------------------------------
# Diagnosis / guide agent: the single LLM call of a turn
# ---------------------------------------------------------------------------
def route_after_recall(state: dict) -> str:
    """No vetted match for a detailed complaint: offer a quick internet search (HITL)."""
    if (not state.get("candidates") and web_search.enabled() and not state.get("research_done")
            and rules.content_words(state.get("recall_q") or "") >= 3):
        return "offer_research"
    return "reason"


async def offer_research(state: dict) -> dict:
    q = line("research_offer", _lang(state))
    return _merge(emit(state, [q]), {"research_offer": True, "phase": "diagnose", "expects": "yes_no",
                                     "question": q, "pending": None, "route": "research_offer", "llm_calls": 0})


async def decline_research(state: dict) -> dict:
    """Mechanic said no: continue diagnosing without the internet."""
    return _merge(emit(state, [line("research_declined", _lang(state))]),
                  {"research_offer": False, "research_done": True,
                   "facts": ["Mechanic declined an internet search"]})


def _research_query(state: dict) -> str:
    vehicle = state.get("model_name") or ("motorcycle" if (state.get("trade") or "bike") == "bike" else "inverter split AC")
    parts = [vehicle, state.get("diagnosis") or "", rules.recall_query(state.get("complaint") or ""), "problem cause fix India"]
    return " ".join(p for p in parts if p)[:300]


async def research(state: dict) -> dict:
    """HITL web research: only after the mechanic said yes (or asked). Tavily results are passed to
    the diagnosis agent as unverified hints; sources go to the app."""
    t0 = time.perf_counter()
    lang = _lang(state)
    spoken = emit(state, [line("research_start", lang)])  # no dead air while searching
    query = _research_query(state)
    results = await web_search.run(query)
    timings = dict(state.get("timings") or {}, research_ms=int((time.perf_counter() - t0) * 1000))
    base = {"research_offer": False, "research_done": True, "timings": timings, "route": "research",
            "pending": None}
    if not results:
        st = dict(state, warned=spoken["warned"])
        return _merge(spoken, emit(st, [line("research_none", lang)]), base,
                      {"facts": ["Internet search found nothing reliable"], "web": []})
    event = {"type": "research", "query": query, "sources": [{"title": r["title"], "url": r["url"]} for r in results]}
    get_stream_writer()(event)
    return _merge(spoken, base, {"web": results, "events": [event],
                                 "facts": [f"Internet search done ({len(results)} results, unverified)"]})


def find_candidate(state: dict, sid: str | None) -> dict | None:
    if not sid:
        return None
    return next((c for c in state.get("candidates") or [] if c["sid"] == str(sid).strip().upper()), None)


def vet_branches(state: dict, yes, no, question: str) -> dict | None:
    """Pre-computed answers are stored only if both are safe and point at real candidates."""
    out = {}
    for key, b in (("yes", yes), ("no", no)):
        if b is None or SafetyGate.check(b.say):
            return None
        d = b.model_dump()
        if d["phase"] == "guide" and not find_candidate(state, d["fix"]):
            d.update(phase="diagnose", fix=None, expects="open")
        if d["phase"] == "guide":
            d["expects"] = "done"
        out[key] = d
    out["question"] = question
    return out


def unsafe_fix(state: dict, fix: dict, spoken: dict) -> dict:
    """A stored step failed the safety gate: never advance. Drop the fix and send the mechanic
    to a trained technician (safe recovery)."""
    st = dict(state, warned=spoken["warned"])
    excluded = list(state.get("excluded_ids") or []) + ([fix["id"]] if fix.get("id") else [])
    log.error("safety gate blocked a stored step of fix %s: %s", fix.get("id") or fix.get("sid"), spoken["blocked"])
    return _merge(spoken, emit(st, [line("escalate", _lang(state))]),
                  {"phase": "diagnose", "fix": None, "step_idx": 0, "expects": "open", "pending": None,
                   "pending_fix": None, "excluded_ids": excluded, "question": "", "route": "unsafe_step"})


def enter_guide(state: dict, fix: dict) -> dict:
    """Switch to step-by-step guidance. Steps come from the fix record, not the LLM."""
    steps = fix.get("steps") or []
    sentences = ([] if state.get("hinted") else [line("step_hint", _lang(state))]) + steps[:1]
    spoken = emit(state, sentences, tags=fix.get("safety_tags") or [])
    if spoken["blocked"]:
        return unsafe_fix(state, fix, spoken)
    return _merge(spoken, {"phase": "guide", "fix": fix, "step_idx": 0, "expects": "done", "pending": None,
                           "pending_fix": None, "hinted": True, "question": "", "steps_done": False,
                           "resume_step": None})


def use_fix(state: dict, fix: dict) -> dict:
    """Enter the guide for `fix`, unless it is model-specific and the model is not confirmed (D5)."""
    fmk = fix.get("model_key")
    if fmk and fmk != state.get("model_key"):
        if not state.get("model_key"):
            return _merge(emit(state, [line("ask_model", _lang(state), model=fix.get("model") or fmk)]),
                          {"phase": "diagnose", "expects": "open", "pending": None, "pending_fix": fix["sid"],
                           "question": ""})
        excluded = list(state.get("excluded_ids") or []) + ([fix["id"]] if fix.get("id") else [])
        return _merge(emit(state, [line("blocked_followup", _lang(state))]),
                      {"phase": "diagnose", "expects": "open", "pending": None, "excluded_ids": excluded})
    return enter_guide(state, fix)


async def resume_fix(state: dict) -> dict:
    fix = find_candidate(state, state.get("pending_fix"))
    if fix and fix.get("model_key") in (None, state.get("model_key")):
        return _merge(enter_guide(state, fix), {"route": "resume_fix", "llm_calls": 0})
    excluded = list(state.get("excluded_ids") or []) + ([fix["id"]] if fix and fix.get("id") else [])
    return {"pending_fix": None, "excluded_ids": excluded, "candidates": [], "route": "resume_fix"}


def route_after_resume(state: dict) -> str:
    return "finalize" if state.get("phase") == "guide" else "recall"


async def reason(state: dict) -> dict:
    """The one LLM call of a turn. The model's SAY is collected while it streams, but nothing it wrote
    is spoken until its JSON decision has parsed, validated and every sentence has passed the safety
    gate (audit follow-up: no actionable model instruction before validation)."""
    lang = _lang(state)
    said: list[str] = []
    t0, first_token_ms, attempts = time.perf_counter(), None, 1

    def keep_state(route: str, lines_: list[str], blocked: list[str] | None = None) -> dict:
        """Speak only fixed recovery lines and leave phase / fix / step exactly as they were."""
        spoken = emit(state, lines_)
        return _merge(spoken, {"route": route, "llm_calls": attempts, "pending": None,
                               "blocked": list(blocked or []) + spoken["blocked"],
                               "expects": "open" if state.get("phase") != "guide" else "done",
                               "timings": dict(state.get("timings") or {}, llm_first_token_ms=first_token_ms)})

    decision = None
    try:
        async with asyncio.timeout(settings.llm_timeout_s):
            for attempts in (1, 2):  # noqa: B007 (read after the loop) - one quiet retry on malformed JSON
                parser, said, raw = SayJsonStream(), [], None
                async for chunk in get_llm().stream(reason_messages(state)):
                    if first_token_ms is None:
                        first_token_ms = int((time.perf_counter() - t0) * 1000)
                    said += parser.feed(chunk)
                tail, json_text = parser.finish()
                said += tail
                try:
                    raw = parse_json_loose(json_text)
                except Exception as e:
                    log.warning("reason JSON unparseable (%s): %r", e, rules.redact_phones(json_text[:200]))
                decision = parse_decision(raw)
                if decision is not None and said:
                    break
    except Exception as e:
        log.warning("reason LLM failed: %s", e)
        return keep_state("llm_error", [line("llm_down", lang)])

    if decision is None or not said:  # invalid / truncated output: keep progress, ask again (C6)
        return keep_state("llm_invalid", [line("llm_down", lang)])
    unsafe = [r for r in (SafetyGate.check(x) for x in said) if r]
    if unsafe:  # unsafe guidance: speak a safe line, never act on the decision (C2)
        gate = SafetyGate(lang, state.get("trade") or "bike", state.get("warned"))
        replacement = gate.filter(next(x for x in said if SafetyGate.check(x)))  # the fixed safe sentence
        return keep_state("llm_blocked", replacement + [line("blocked_followup", lang)], blocked=unsafe)

    # The model says the machine is not a two-wheeler (or not an AC): an unknown car model the word list
    # missed. Its reply is not spoken; the job starts over. A supported model already known is never refused.
    if decision.domain == "out_of_scope" and not state.get("model_key"):
        return _merge(_unsupported_update(state), {"llm_calls": attempts, "timings": dict(
            state.get("timings") or {}, llm_first_token_ms=first_token_ms)})

    # Validated and safe: speak it now. Advice built on a web search this turn is always labelled as
    # such in speech, whatever the model wrote (the prompt asks for it, but models skip it).
    researched = (state.get("timings") or {}).get("research_ms") is not None and bool(state.get("web"))
    if researched and not any(k in said[0].lower()[:40] for k in ("internet", "इंटरनेट", "ইন্টারনেট")):
        said = [line("research_says", lang), *said]
    spoken = emit(state, said)
    base = _merge(spoken, {"route": "research" if researched else "llm", "llm_calls": attempts, "diagnosis": decision.diagnosis or state.get("diagnosis", ""),
                           "timings": dict(state.get("timings") or {}, llm_first_token_ms=first_token_ms)})
    if state.get("intent") == rules.OTHER and state.get("utterance"):
        base["facts"] = [f"Mechanic said: {state['utterance'][:200]}"]
    if decision.vehicle_model and not state.get("model_name"):
        base["model_name"] = decision.vehicle_model
    st = dict(state, warned=spoken["warned"])

    # In the guide the fix is kept unless the model says it is wrong (fix_wrong) or names another vetted
    # fix: a report or a side question must not drop it. step_ok = the reported result fits the step.
    if state.get("phase") == "guide" and not decision.fix_wrong:
        current = state.get("fix") or {}
        other = find_candidate(state, decision.fix) if decision.phase == "guide" else None
        if not (other and other.get("sid") != current.get("sid")):
            keep = dict(base, phase="guide", expects="done", pending=None)
            # A measurement step only moves on with an actual reading in the mechanic's reply.
            ok = decision.step_ok and (rules.has_reading(state.get("utterance", ""))
                                       or not rules.needs_reading(_current_step(state)))
            return _merge(keep, _next_step(st)) if ok else keep

    if decision.phase == "guide":
        fix = find_candidate(state, decision.fix)
        if fix is None and decision.custom_steps:
            unsafe_steps = [x for x in decision.custom_steps if SafetyGate.check(x)]
            if state.get("trade") == "ac" or unsafe_steps:  # no unverified procedures for mains/refrigerant work
                return _merge(base, emit(st, [line("escalate", lang)]),
                              {"phase": "diagnose", "expects": "open", "pending": None, "route": "llm_escalate"})
            fix = {"id": None, "sid": "custom", "status": "unverified", "cause": decision.diagnosis or "custom fix",
                   "steps": decision.custom_steps, "parts": [], "labour_inr": None, "safety_tags": [],
                   "confirmations": 0, "model_key": None,
                   "sources": [w["url"] for w in state.get("web") or []]}
        current = state.get("fix") or {}
        if state.get("phase") == "guide" and (fix is None or current.get("sid") == fix.get("sid")):
            return dict(base, phase="guide", expects="done", pending=None)  # side question answered
        if fix:
            return _merge(base, use_fix(st, fix))

    # Still diagnosing (or the LLM decided the current guide is the wrong fix).
    question = " ".join(spoken["streamed"])
    expects = "yes_no" if decision.expects == "yes_no" and _asks(question) else (
        "open" if decision.expects == "yes_no" else decision.expects)
    pending = vet_branches(state, decision.yes, decision.no, question) if expects == "yes_no" else None
    update = dict(base, phase="diagnose", expects=expects, pending=pending,
                  question=question if expects == "yes_no" else "", research_offer=False)
    if state.get("phase") == "guide":
        update.update(fix=None, step_idx=0)
    return update


# ---------------------------------------------------------------------------
# Fast paths (no LLM)
# ---------------------------------------------------------------------------
async def take_branch(state: dict) -> dict:
    key = state["intent"].lower()
    branch = state["pending"][key]
    fact = _fact(state.get("question", ""), state.get("utterance", key))
    base = {"route": f"fast_{key}", "llm_calls": 0, "pending": None, "facts": [fact]}
    spoken = emit(state, [branch["say"]])
    if spoken["blocked"]:
        return _merge(base, spoken, {"expects": "open", "question": ""})
    if branch["phase"] == "guide":
        fix = find_candidate(state, branch["fix"])
        st = dict(state, warned=spoken["warned"])
        return _merge(base, spoken, use_fix(st, fix))
    expects = "yes_no" if branch["expects"] == "yes_no" and _asks(branch["say"]) else "open"
    return _merge(base, spoken, {"phase": "diagnose", "expects": expects,
                                 "question": branch["say"] if expects == "yes_no" else "",
                                 "needs_precompute": expects == "yes_no"})


async def clarify(state: dict) -> dict:
    q = state.get("question") or state.get("last_say", "")
    return _merge(emit(state, [line("yes_or_no", _lang(state), q=q)]),
                  {"route": "clarify", "llm_calls": 0, "clarified": state.get("question") or ""})


async def check_fixed(state: dict) -> dict:
    """Bill asked for, or "start ho gaya" said, outside the confirm step: ask the explicit question.
    From the guide, the fix and the step are kept: a no resumes the remaining steps (nothing recorded).
    The fix only counts as performed if this is its last step and the mechanic says it works. With
    steps left on a safety-tagged fix (fuel, battery, hot engine, mains, refrigerant), a yes is followed by
    an explicit "is everything closed up?" before the bill (close_up)."""
    lang, utt = _lang(state), state.get("utterance", "")
    working = rules.says_working(utt)
    fix = state.get("fix") or {}
    steps = fix.get("steps") or []
    idx = state.get("step_idx", 0)
    in_guide = state.get("phase") == "guide" and idx < len(steps)
    q = line("fixed_check" if working else "bill_first", lang)
    return _merge(emit(state, [q]), {
        "route": "check_fixed", "llm_calls": 0, "phase": "confirm", "expects": "yes_no", "question": q,
        "pending": None, "research_offer": False,
        "steps_done": in_guide and working and idx >= len(steps) - 1,
        "resume_step": idx if in_guide else None,
        "close_up": "needed" if in_guide and idx < len(steps) - 1 and fix.get("safety_tags") else None})


async def close_up(state: dict) -> dict:
    """Early finish on a safety-tagged fix: no bill until the mechanic confirms everything is closed up."""
    lang = _lang(state)
    utt = state.get("utterance", "")
    if state.get("close_up") == "asked" and not rules.is_question(utt):
        say = line("close_up_wait", lang)  # "nahi", "kal laga dunga", "ek bolt baaki": put it back first
    else:
        say = line("close_up_q", lang)
    return _merge(emit(state, [say]), {"route": "close_up", "llm_calls": 0, "phase": "confirm", "expects": "yes_no",
                                       "question": say, "close_up": "asked"})


async def ask_reading(state: dict) -> dict:
    """ "ho gaya" on a step whose result is a value: ask for the number; the step does not advance."""
    return _merge(emit(state, [line("reading_q", _lang(state))]), {"route": "ask_reading", "llm_calls": 0,
                                                                   "expects": "done"})


async def resume_guide(state: dict) -> dict:
    """Asked "is it fixed?" early and the answer was no: carry on with the same step."""
    fix = state.get("fix") or {}
    steps = fix.get("steps") or []
    idx = state.get("resume_step") or 0
    spoken = emit(state, [line("resume_steps", _lang(state))] + steps[idx:idx + 1])
    base = {"route": "resume_guide", "llm_calls": 0}
    if spoken["blocked"]:
        return _merge(base, unsafe_fix(state, fix, spoken))
    return _merge(spoken, base, {"phase": "guide", "expects": "done", "step_idx": idx, "resume_step": None,
                                 "question": "", "steps_done": False, "close_up": None})


def _unsupported_update(state: dict) -> dict:
    trade = state.get("trade") or "bike"
    return _merge(emit(state, [line("unsupported_ac" if trade == "ac" else "unsupported_bike", _lang(state))]),
                  {"route": "unsupported", "llm_calls": 0, "phase": "intake", "expects": "open", "complaint": "",
                   "recall_q": "", "candidates": [], "excluded_ids": [], "ruled_out": [], "facts": None,
                   "diagnosis": "", "fix": None, "pending_fix": None, "pending": None, "step_idx": 0,
                   "question": "", "research_offer": False, "web": [], "model_name": None,
                   "steps_done": False, "resume_step": None, "close_up": None})


async def unsupported(state: dict) -> dict:
    """A car, truck, fridge...: refused before recall, guidance or learning; the job starts over."""
    return _unsupported_update(state)


async def clarify_fixed(state: dict) -> dict:
    fact = f"Asked if fixed, mechanic said: {state.get('utterance', '')[:200]}"
    return _merge(emit(state, [line("confirm_again", _lang(state))]),
                  {"route": "clarify", "llm_calls": 0, "facts": [fact]})


async def nudge(state: dict) -> dict:
    return _merge(emit(state, [line("say_done", _lang(state))]), {"route": "nudge", "llm_calls": 0})


def _next_step(state: dict) -> dict:
    """Read the next stored step, or after the last one ask "is it fixed?" (all steps done = evidence)."""
    fix = state.get("fix") or {}
    steps = fix.get("steps") or []
    idx = state.get("step_idx", 0) + 1
    if idx < len(steps):
        spoken = emit(state, [steps[idx]])
        if spoken["blocked"]:
            return unsafe_fix(state, fix, spoken)
        return _merge(spoken, {"step_idx": idx})
    q = line("confirm_q", _lang(state))
    return _merge(emit(state, [q]), {"step_idx": idx, "phase": "confirm", "expects": "yes_no", "question": q,
                                     "steps_done": True, "resume_step": None})


async def guide_step(state: dict) -> dict:
    return _merge({"route": "guide_step", "llm_calls": 0}, _next_step(state))


async def not_fixed(state: dict) -> dict:
    fix = state.get("fix") or {}
    excluded = list(state.get("excluded_ids") or []) + ([fix["id"]] if fix.get("id") else [])
    ruled = list(state.get("ruled_out") or []) + ([fix["cause"]] if fix.get("cause") else [])
    record = {"fix_id": fix["id"], "success": False} if fix.get("id") and state.get("steps_done") else None
    return _merge(emit(state, [line("not_fixed", _lang(state))]),
                  {"excluded_ids": excluded, "ruled_out": ruled, "fix": None, "phase": "diagnose",
                   "facts": [f"Tried, did not fix it: {fix.get('cause', '-')}"], "record": record,
                   "pending": None, "question": "", "steps_done": False, "resume_step": None, "close_up": None})


async def repeat(state: dict) -> dict:
    return _merge(emit(state, [state.get("last_say", "")]), {"route": "repeat", "llm_calls": 0})


async def closed(state: dict) -> dict:
    return _merge(emit(state, [line("closed", _lang(state))]), {"route": "closed", "llm_calls": 0})


# ---------------------------------------------------------------------------
# Repair verified -> outcome recorded -> JobCard agent (no LLM)
# ---------------------------------------------------------------------------
def _part_name(p: dict) -> str:
    return re.sub(r"\s*\(.*?\)", "", p.get("name", "")).strip()


def _total(bill: dict) -> int:
    return sum(int(p["price"] or 0) for p in bill["parts"]) + int(bill["labour"] or 0)


def _bill_items_text(bill: dict, lang: str) -> str:
    rupees, labour = line("rupees", lang), line("labour", lang)
    items = [f"{p['name']} {p['price']} {rupees}" for p in bill["parts"]]
    items.append(f"{labour} {bill['labour']} {rupees}")
    return ", ".join(items)


def _bill_say(bill: dict, lang: str) -> str:
    bill["total"] = _total(bill)
    return line("bill", lang, items=_bill_items_text(bill, lang), total=bill["total"])


async def repair_fixed(state: dict) -> dict:
    """The mechanic explicitly confirmed the fault is gone. Record it, then start the bill.
    A vetted fix gets its +1 only with evidence it was carried out: all its steps were walked through,
    or its last step was reached and the mechanic said it works. A custom fix (LLM steps) goes to the
    expert-review queue under the same rule. A repair with no fix in play is billed but teaches nothing."""
    lang = _lang(state)
    fix = state.get("fix") or {}
    evidence = bool(state.get("steps_done"))
    if fix.get("id"):
        record = {"fix_id": fix["id"], "success": True} if evidence else None
    elif fix.get("steps"):
        record = {"fix_id": None, "success": True, "custom": True} if evidence else None
    else:
        record = None
    todo = [{"name": _part_name(p), "price": int(p.get("price") or 0)} for p in fix.get("parts") or [] if p.get("name")]
    labour = fix.get("labour_inr")
    bill = {"parts": [], "labour": settings.default_labour_inr if labour is None else int(labour)}
    if todo:
        say = [line("fixed_intro", lang), line("part_q", lang, part=todo[0]["name"])]
        card = {"stage": "parts", "todo": todo, "bill": bill, "phone": None}
        expects = "part"
    else:
        say = [line("fixed_intro", lang), _bill_say(bill, lang)]
        card = {"stage": "phone", "todo": [], "bill": bill, "phone": None}
        expects = "phone"
    return _merge(emit(state, say), {"phase": "jobcard", "expects": expects, "jobcard": card, "record": record,
                                     "counted": record is not None, "resume_step": None, "close_up": None,
                                     "facts": ["Outcome: mechanic confirmed the fault is fixed"],
                                     "route": "repair_fixed", "llm_calls": 0, "question": ""})


def _wa_link(state: dict, bill: dict, phone: str | None) -> str:
    fix = state.get("fix") or {}
    lines = [f"*{settings.garage_name}* - Repair bill"]
    if state.get("model_name"):
        lines.append(f"Vehicle: {state['model_name']}")
    if fix.get("cause"):
        lines.append(f"Work: {fix['cause']}")
    lines += [f"- {p['name']}: Rs {p['price']}" for p in bill["parts"]]
    lines += [f"- Labour: Rs {bill['labour']}", f"*Total: Rs {bill['total']}*", "Thank you! (via RepairVerse)"]
    text = urllib.parse.quote("\n".join(lines))
    return f"https://wa.me/91{phone}?text={text}" if phone else f"https://wa.me/?text={text}"


def _mask(phone: str | None) -> str | None:
    return f"******{phone[-4:]}" if phone else None


async def jobcard(state: dict) -> dict:
    lang = _lang(state)
    utt = state.get("utterance", "")
    card = {**(state.get("jobcard") or {"stage": "phone", "todo": [], "phone": None})}
    bill = dict(card.get("bill") or {"parts": [], "labour": settings.default_labour_inr})
    bill["parts"] = list(bill.get("parts") or [])
    card["todo"] = list(card.get("todo") or [])
    base = {"route": "jobcard", "llm_calls": 0}

    def done(say: list[str], expects: str, extra: dict | None = None) -> dict:
        card["bill"] = dict(bill, total=_total(bill))
        return _merge(emit(state, say), base, {"jobcard": card, "expects": expects}, extra or {})

    stage = card.get("stage")
    if stage == "parts":  # bill only parts actually fitted
        used = rules.part_used(utt)
        part = card["todo"][0]
        if used is None:
            return done([line("part_again", lang, part=part["name"])], "part")
        card["todo"].pop(0)
        if used:
            bill["parts"].append(part)
        if card["todo"]:
            return done([line("part_q", lang, part=card["todo"][0]["name"])], "part")
        card["stage"] = "phone"
        return done([_bill_say(bill, lang)], "phone")

    if stage == "approve":
        if rules.is_question(utt):  # "haan?" / "kitna hua?" is not an approval
            return done([line("approve_again", lang)], "approve")
        intent = rules.classify(utt)
        if intent == rules.YES:
            return _finalize_bill(state, card, bill, base)
        if intent == rules.NO:
            card.update(stage="phone", phone=None)
            return done([line("approve_no", lang)], "phone")
        # Corrections are allowed at approval time too ("labour 150", a different number).
        if not (rules.mentions_amount(utt) or rules.parse_phone(utt)):
            return done([line("approve_again", lang)], "approve")
        card["stage"] = "phone"

    # stage == "phone": labour edits, the customer's number, or skip.
    # Field-specific parsing: an utterance with a labour or currency word is money only (its digits
    # are never read as a phone number); anything else is read as the customer's number.
    if rules.mentions_amount(utt):
        amount = rules.parse_labour(utt)
        if not isinstance(amount, int):
            return done([line("amount_bad", lang)], "phone")
        bill["labour"] = amount
        card["stage"] = "phone"
        return done([line("bill_updated", lang, total=_total(bill))], "phone")
    phone = rules.parse_phone(utt)
    total = _total(bill)
    if phone:
        card.update(stage="approve", phone=phone)
        return done([line("approve_phone", lang, phone=spoken_phone(phone), total=total)], "approve")
    if rules.says_skip(utt) or rules.classify(utt) == rules.NO:
        card.update(stage="approve", phone=None)
        return done([line("approve_nophone", lang, total=total)], "approve")
    return done([line("phone_again", lang)], "phone")


def _finalize_bill(state: dict, card: dict, bill: dict, base: dict) -> dict:
    lang = _lang(state)
    phone = card.get("phone")
    bill = dict(bill, total=_total(bill))
    fix = state.get("fix") or {}
    counted = bool(fix.get("id")) and bool(state.get("counted"))
    if fix.get("id"):  # a vetted fix: +1 only if this job's outcome was recorded
        learned = {"cause": fix.get("cause"), "new": False, "status": fix.get("status"), "counted": counted,
                   "confirmations": int(fix.get("confirmations") or 0) + (1 if counted else 0)}
    elif fix.get("steps") and state.get("counted"):  # custom steps that worked: summarised for expert review
        learned = {"cause": fix.get("cause"), "new": True, "status": fix.get("status"), "counted": False,
                   "confirmations": 0}
    else:  # nothing in play to learn from: the bill claims nothing
        learned = None
    event = {"type": "bill", "bill": bill, "phone": phone, "wa_link": _wa_link(state, bill, phone),
             "learned": learned}
    get_stream_writer()(event)
    stored = dict(bill, phone=_mask(phone))  # the full number goes to the client only (privacy)
    return _merge(emit(state, [line("bill_ready", lang)]), base,
                  {"bill": stored, "jobcard": dict(card, stage="done", phone=_mask(phone), bill=stored),
                   "phase": "done", "expects": "open", "events": [event]})


# ---------------------------------------------------------------------------
# Finalize: record what was said this turn
# ---------------------------------------------------------------------------
async def finalize(state: dict) -> dict:
    said = " ".join(state.get("streamed") or [])
    if not said:
        return {}
    return {"history": [{"role": "assistant", "text": said}], "last_say": said}
