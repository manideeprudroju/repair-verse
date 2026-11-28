"""Talk to the agent graph in the terminal (no UI, no browser). Handy for prompt tuning.

    cd api && python -m scripts.chat            # uses api/.env (Groq key etc.)
    LLM_PROVIDER=fake python -m scripts.chat    # offline
Type 'exit' to quit. Each reply shows the route taken and its latency.
"""

from __future__ import annotations

import asyncio
import sys
import uuid


async def main() -> None:
    from app.sessions import JobManager

    trade = sys.argv[1] if len(sys.argv) > 1 else "bike"
    lang = sys.argv[2] if len(sys.argv) > 2 else "hinglish"
    m = JobManager()
    job_id, greeting, _token = await m.create(trade, lang, None)
    print(f"RV: {greeting}")
    while True:
        try:
            text = input("You: ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if text.lower() in {"exit", "quit"}:
            break
        if not text:
            continue
        job = await m.get_job(job_id)
        run = await m.submit(job_id, text, str(uuid.uuid4()), job.turn + 1)
        async for ev in m.replay(run):
            if ev["type"] == "say":
                print(f"RV: {ev['text']}")
            elif ev["type"] == "research":
                print(f"   [web search] {ev['query']}  ->  {len(ev['sources'])} sources")
            elif ev["type"] == "bill":
                print(f"   [bill] total Rs {ev['bill']['total']}  {ev['wa_link'][:60]}...")
            elif ev["type"] == "turn_end":
                print(f"   [{ev['route']} | llm calls {ev['llm_calls']} | first words {ev['first_say_ms']} ms | "
                      f"total {ev['total_ms']} ms | phase {ev['phase']}]")
        await asyncio.sleep(0.05)  # let background speculation finish, like a real pause


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # Windows: Hindi/Bangla/₹ in any terminal
    asyncio.run(main())
