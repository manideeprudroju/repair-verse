"""Fill missing embeddings for fixes in Supabase (run once after loading seed.sql, and after
adding fixes by hand).

    cd api && python -m scripts.embed_fixes
Needs SUPABASE_URL, SUPABASE_SECRET_KEY and GEMINI_API_KEY in the environment (or api/.env).
"""

from __future__ import annotations

import asyncio
import sys


async def main() -> None:
    from app.config import settings
    from app.services.db import SupabaseDB
    from app.services.embed import embed

    if not (settings.supabase_url and settings.gemini_api_key):
        sys.exit("Set SUPABASE_URL, SUPABASE_SECRET_KEY and GEMINI_API_KEY first.")
    db = SupabaseDB()
    r = await db.client.get("/fixes", params={"select": "id,symptom,symptom_aliases,cause", "embedding": "is.null"})
    r.raise_for_status()
    rows = r.json()
    print(f"{len(rows)} fixes need embeddings")
    for row in rows:
        text = f"{row['symptom']} {row.get('symptom_aliases') or ''} {row['cause']}"
        vec = await embed(text, "RETRIEVAL_DOCUMENT")
        if vec is None:
            print("  failed:", row["symptom"][:50])
            continue
        u = await db.client.patch("/fixes", params={"id": f"eq.{row['id']}"}, json={"embedding": vec})
        u.raise_for_status()
        print("  ok:", row["symptom"][:50])
        await asyncio.sleep(0.2)  # stay inside free-tier rate limits


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # Windows: Hindi/Bangla/₹ in any terminal
    asyncio.run(main())
