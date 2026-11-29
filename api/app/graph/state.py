"""Job state, checkpointed per job (thread_id = job_id) and mirrored to Supabase after every turn."""

from __future__ import annotations

from typing import Annotated, Any, TypedDict

HISTORY_CAP = 60
FACTS_CAP = 30


def add_or_reset(current: list | None, update: list | None) -> list:
    """List reducer that appends, but resets when a node/input sends None."""
    if update is None:
        return []
    return (current or []) + update


def add_capped(cap: int):
    def reducer(current: list | None, update: list | None) -> list:
        if update is None:  # a node sends None to start over (unsupported vehicle)
            return []
        return ((current or []) + update)[-cap:]
    return reducer


class RVState(TypedDict, total=False):
    # job
    job_id: str
    mechanic_id: str | None
    trade: str           # bike | ac
    lang: str            # hinglish | bangla | english
    phase: str           # intake | diagnose | guide | confirm | jobcard | done
    expects: str         # yes_no | open | done | phone | approve | amount | part
    turn: int            # completed turns

    # what we know (audit D1/D2: evidence is kept explicitly, not only in the chat window)
    model_key: str | None
    model_name: str | None
    complaint: str
    recall_q: str                 # text used for the last recall
    candidates: list[dict]
    excluded_ids: list[str]
    ruled_out: list[str]
    facts: Annotated[list[str], add_capped(FACTS_CAP)]  # "Q: ... -> A: ..." and mechanic statements
    diagnosis: str
    fix: dict | None
    pending_fix: str | None       # candidate waiting for the vehicle model to be confirmed
    step_idx: int
    hinted: bool
    question: str                 # last yes/no question asked
    pending: dict | None          # {"yes": Branch, "no": Branch, "question": str}
    jobcard: dict | None          # {"stage", "parts_todo", "bill", "phone"}
    bill: dict | None
    outcomes: list[str]           # fix ids whose outcome this job already recorded
    research_offer: bool          # we asked "internet pe research karun?" and await haan/nahi
    research_done: bool           # one web search per job at most
    web: list[dict]               # unverified web results [{title, url, content}] for the LLM
    clarified: str                # the yes/no question we already asked to be answered with haan/nahi
    warned: list[str]             # safety warnings already spoken in this job
    steps_done: bool              # evidence the current fix was carried out (all steps, or last step + "it works")
    resume_step: int | None       # asked "is it fixed?" mid-guide: the step to resume on a no
    counted: bool                 # this job's success was recorded (+1 for a vetted fix, or a custom capture)
    close_up: str | None          # early finish on a safety-tagged fix: "needed" -> "asked" -> cleared

    # conversation
    history: Annotated[list[dict], add_capped(HISTORY_CAP)]
    last_say: str

    # per-turn scratch (reset by every turn's input)
    utterance: str
    intent: str
    route: str
    streamed: Annotated[list[str], add_or_reset]
    events: Annotated[list[dict[str, Any]], add_or_reset]
    blocked: Annotated[list[str], add_or_reset]
    timings: dict
    needs_precompute: bool
    llm_calls: int
    record: dict | None           # outcome to record after the turn: {"fix_id", "success"}


SCRATCH_KEYS = ("utterance", "intent", "route", "streamed", "events", "blocked", "timings",
                "needs_precompute", "llm_calls", "record")
