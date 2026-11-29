"""LangGraph wiring.

    classify --(rules, phase-aware)--> recall -> reason ----------------------\\
                     |--> take_branch    (pre-computed haan/nahi, 0 LLM)      |
                     |--> clarify / nudge (ambiguous reply: ask again, 0 LLM)|
                     |--> guide_step     ("ho gaya" -> next step, 0 LLM)      |
                     |--> repair_fixed   (explicit yes to "is it fixed?")     +--> finalize -> END
                     |--> not_fixed -> recall -> reason                        |
                     |--> resume_fix (model confirmed) -> recall -> reason     |
                     |--> jobcard        (parts, labour, number, approval)    |
                     |--> reason / repeat / closed                            /
                     |--> check_fixed  ("bill bana do" / "start ho gaya" before the check: ask first)
                     |--> resume_guide (asked early, answer no: finish the remaining steps)
                     |--> unsupported  (car, truck, fridge...: refused before recall, start over)
                     |--> close_up     (early finish on a safety-tagged fix: "sab wapas laga diya?")
                     |--> ask_reading  ("ho gaya" on a voltage / pressure step: "reading kitni aayi?")
    recall finds no vetted match  -> offer_research ("internet pe research karun?")
    "haan" (or "internet pe dekho") -> research (Tavily, unverified hints) -> reason
"""

from __future__ import annotations

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph

from app.graph import nodes
from app.graph.state import RVState

_ROUTES = ["recall", "reason", "take_branch", "clarify", "clarify_fixed", "nudge", "guide_step", "repair_fixed",
           "not_fixed", "resume_fix", "jobcard", "repeat", "closed", "research", "decline_research", "check_fixed",
           "resume_guide", "unsupported", "close_up", "ask_reading"]
_TO_FINALIZE = ["reason", "take_branch", "clarify", "clarify_fixed", "nudge", "guide_step", "repair_fixed",
                "jobcard", "repeat", "closed", "offer_research", "check_fixed", "resume_guide",
                "unsupported", "close_up", "ask_reading"]


def build_graph(checkpointer=None):
    g = StateGraph(RVState)
    g.add_node("classify", nodes.classify)
    for name in _ROUTES:
        g.add_node(name, getattr(nodes, name))
    g.add_node("offer_research", nodes.offer_research)
    g.add_node("finalize", nodes.finalize)

    g.add_edge(START, "classify")
    g.add_conditional_edges("classify", nodes.route, _ROUTES)
    g.add_conditional_edges("recall", nodes.route_after_recall, ["offer_research", "reason"])
    g.add_edge("research", "reason")            # web hints -> the diagnosis agent (1 LLM call)
    g.add_edge("decline_research", "reason")
    g.add_edge("not_fixed", "recall")
    g.add_conditional_edges("resume_fix", nodes.route_after_resume, ["finalize", "recall"])
    for n in _TO_FINALIZE:
        g.add_edge(n, "finalize")
    g.add_edge("finalize", END)
    # Checkpoints live in memory; after every turn the job state is also saved to Supabase and
    # restored from there after a restart (sessions.py).
    return g.compile(checkpointer=checkpointer or InMemorySaver())
