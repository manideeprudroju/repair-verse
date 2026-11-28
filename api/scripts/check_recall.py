"""Check what recall returns, with the evidence behind each hit, to tune the relevance gates.

    cd api && python -m scripts.check_recall                       # built-in probe set
    cd api && python -m scripts.check_recall "activa pickup kam" --model splendor
Needs SUPABASE_URL, SUPABASE_SECRET_KEY and GEMINI_API_KEY (api/.env), and embeddings filled
(python -m scripts.embed_fixes).

For every query the gates are relaxed (min_similarity 0, min_terms 1) so you can see the raw
similarity and term hits, and each row is marked PASS if it would also get through the live gates.
The summary compares the weakest similarity among queries that should match with the strongest
among queries that should not, which is where MIN_SIMILARITY belongs.
"""

from __future__ import annotations

import argparse
import asyncio
import sys

LIVE_MIN_TERMS = 2

# (query, trade, model_key, should_match)
PROBES = [
    ("Bhai Splendor start nahi ho rahi, kick se bhi nahi", "bike", "splendor", True),
    ("self dabane pe tik tik karta hai engine nahi ghoomta", "bike", "splendor", True),
    ("activa ka self nahi chal raha kick se chalta hai", "bike", None, True),
    ("scooter pickup nahi le raha race pe awaaz aati hai", "bike", None, True),
    ("tyre mein baar baar hawa kam ho jaati hai", "bike", None, True),
    ("brake bilkul kam lag raha hai", "bike", "passion", True),
    ("battery roz down ho jaati hai", "bike", "pulsar", True),
    ("AC thandi hawa nahi de raha", "ac", None, True),
    ("बाइक स्टार्ट नहीं हो रही", "bike", "splendor", True),
    ("বাইক স্টার্ট হচ্ছে না", "bike", "splendor", True),
    ("aaj mausam bahut achha hai", "bike", None, False),
    ("bhai chai piyoge", "bike", None, False),
    ("customer ko bill bhejna hai", "bike", None, False),
    ("mera phone ka charger kharab hai", "ac", None, False),
]


async def run(db, embed, recall_query, query, trade, model_key):
    from app.config import settings
    from app.graph.rules import content_words

    live_min = settings.recall_min_similarity
    q = recall_query(query)
    vec = await embed(q)
    rows = await db._rpc("match_fixes", {"query_text": q, "query_embedding": vec, "p_trade": trade,
                                         "p_model_key": model_key, "exclude_ids": [], "match_count": 5,
                                         "min_similarity": 0, "min_terms": 1})
    need = min(LIVE_MIN_TERMS, max(content_words(q), 1))
    for r in rows:
        sim = r.get("similarity")
        r["pass"] = (r.get("term_hits") or 0) >= need or (sim is not None and sim >= live_min)
    return q, vec is not None, rows


async def main() -> None:
    from app.config import settings
    from app.graph.rules import recall_query
    from app.services.db import SupabaseDB
    from app.services.embed import embed

    ap = argparse.ArgumentParser()
    ap.add_argument("query", nargs="?")
    ap.add_argument("--trade", default="bike")
    ap.add_argument("--model", default=None, help="model key, e.g. splendor")
    args = ap.parse_args()
    if not settings.supabase_url:
        sys.exit("Set SUPABASE_URL and SUPABASE_SECRET_KEY (api/.env) first.")
    if not settings.gemini_api_key:
        print("GEMINI_API_KEY not set: showing keyword hits only.\n")

    db = SupabaseDB()
    probes = [(args.query, args.trade, args.model, None)] if args.query else PROBES
    pos_sims, neg_sims, misses, leaks = [], [], [], []
    try:
        for query, trade, model_key, should in probes:
            q, embedded, rows = await run(db, embed, recall_query, query, trade, model_key)
            print(f"\n{query!r}  [{trade}/{model_key or 'any'}]  -> recall q: {q!r}{'' if embedded else '  (no embedding)'}")
            if not rows:
                print("   (nothing)")
            for r in rows:
                sim = r.get("similarity")
                print(f"   {'PASS' if r['pass'] else '    '}  sim={'  -  ' if sim is None else f'{sim:.3f}'}  "
                      f"terms={r.get('term_hits') or 0}  conf={r['confirmations']}  {r['symptom'][:60]}")
            top_sim = max((r["similarity"] for r in rows if r.get("similarity") is not None), default=None)
            passed = [r for r in rows if r["pass"]]
            if should is True:
                if top_sim is not None:
                    pos_sims.append(top_sim)
                if not passed:
                    misses.append(query)
            elif should is False:
                if top_sim is not None:
                    neg_sims.append(top_sim)
                if passed:
                    leaks.append(query)
    finally:
        await db.aclose()

    if args.query:
        return
    print("\n--- summary")
    if pos_sims and neg_sims:
        lo, hi = min(pos_sims), max(neg_sims)
        print(f"weakest top similarity on real complaints: {lo:.3f}")
        print(f"strongest top similarity on off-topic:     {hi:.3f}")
        gate = settings.recall_min_similarity
        print(f"live gate (RECALL_MIN_SIMILARITY): {gate}  ->  " + ("OK, gate sits between them" if hi < gate <= lo
                                                                   else f"consider a value between {hi:.2f} and {lo:.2f}"))
    print("real complaints with no candidate:", misses or "none")
    print("off-topic lines that got a candidate:", leaks or "none")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # Windows: Hindi/Bangla/₹ in any terminal
    asyncio.run(main())
