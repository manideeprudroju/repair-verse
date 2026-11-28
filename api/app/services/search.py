"""Web search for the HITL research agent (Tavily). Results are untrusted data: they are only
ever shown to the LLM inside <data> tags and every spoken sentence still passes the safety gate."""

from __future__ import annotations

import logging

import httpx

from app.config import settings

log = logging.getLogger(__name__)
TAVILY_URL = "https://api.tavily.com/search"


_override = None  # tests replace the network call


def enabled() -> bool:
    return bool(settings.tavily_api_key) or _override is not None


async def search(query: str, max_results: int = 4) -> list[dict]:
    """[{title, url, content}] for the query, [] on any failure (never breaks a turn)."""
    if not settings.tavily_api_key or not query.strip():
        return []
    try:
        async with httpx.AsyncClient(timeout=settings.research_timeout_s) as client:
            r = await client.post(
                TAVILY_URL,
                headers={"Authorization": f"Bearer {settings.tavily_api_key}"},
                json={"query": query[:300], "search_depth": "basic", "max_results": max_results,
                      "include_answer": False, "topic": "general"},
            )
            r.raise_for_status()
            results = r.json().get("results") or []
    except Exception as e:
        log.warning("research search failed: %s", e)
        return []
    out = []
    for item in results[:max_results]:
        url = str(item.get("url") or "")
        if not url.startswith("http"):
            continue
        out.append({"title": str(item.get("title") or url)[:120], "url": url[:300],
                    "content": " ".join(str(item.get("content") or "").split())[:600]})
    return out


def set_search(fn) -> None:
    global _override
    _override = fn


async def run(query: str) -> list[dict]:
    return await (_override or search)(query)
