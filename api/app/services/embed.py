"""Gemini embeddings (multilingual, 768 dims). Returns None on any failure so recall degrades to full-text."""

from __future__ import annotations

import asyncio
import logging
import math
from collections import OrderedDict

from app.config import settings

log = logging.getLogger(__name__)
_client = None
_CACHE: OrderedDict[tuple[str, str], list[float]] = OrderedDict()  # audit L2: bounded embedding cache
_CACHE_MAX = 512


def _get_client():
    global _client
    if _client is None:
        from google import genai

        _client = genai.Client(api_key=settings.gemini_api_key)
    return _client


def _normalise(v: list[float]) -> list[float]:
    # Truncated (768-d) Gemini embeddings are not unit length; cosine search wants them normalised.
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


async def embed(text: str, task_type: str = "RETRIEVAL_QUERY") -> list[float] | None:
    if not settings.gemini_api_key or not text.strip():
        return None
    key = (task_type, " ".join(text.lower().split())[:500])
    if key in _CACHE:
        _CACHE.move_to_end(key)
        return _CACHE[key]
    from google.genai import types

    try:
        result = await asyncio.wait_for(
            _get_client().aio.models.embed_content(
                model=settings.embed_model,
                contents=text,
                config=types.EmbedContentConfig(output_dimensionality=settings.embed_dims, task_type=task_type),
            ),
            timeout=settings.embed_timeout_s,
        )
        vec = _normalise(list(result.embeddings[0].values))
        _CACHE[key] = vec
        if len(_CACHE) > _CACHE_MAX:
            _CACHE.popitem(last=False)
        return vec
    except Exception as e:  # network, quota, timeout: never break the live turn
        log.warning("embedding failed: %s", repr(e) if not str(e) else e)  # a timeout has no message
        return None
