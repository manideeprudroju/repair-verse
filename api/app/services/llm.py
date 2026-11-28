"""LLM access. One interface, two implementations: any OpenAI-compatible provider (Groq, DeepInfra)
and a scripted fake (tests/offline UI work).

Groq shut down llama-3.3-70b-versatile for free and developer accounts on 16 Aug 2026; its
recommended replacement is openai/gpt-oss-120b, a reasoning model. For reasoning models we ask for
low effort, keep the reasoning out of the response, and leave token room for it, so the visible
output is still exactly "SAY: ... JSON: {...}"."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import AsyncIterator, Callable
from typing import Protocol

from app.config import settings


class LLM(Protocol):
    def stream(self, messages: list[dict], max_tokens: int = 450) -> AsyncIterator[str]: ...
    async def json(self, messages: list[dict], max_tokens: int = 500, background: bool = False,
                   skip_if_busy: bool = False) -> dict: ...


class Busy(Exception):
    """Background LLM capacity is used up; speculative work is skipped rather than queued."""


# Audit L4: live turns never queue behind speculation or capture.
LIVE_SLOTS = asyncio.Semaphore(6)
BACKGROUND_SLOTS = asyncio.Semaphore(2)


def parse_json_loose(text: str) -> dict:
    """Parse the JSON object out of model text. Tolerates code fences, leading prose, trailing prose or
    braces, and the slip seen live with gpt-oss: the top-level object closed one brace too early and
    then continued (`{"yes": {...}}, "no": {...}}`)."""
    text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.M).strip()
    start = text.find("{")
    if start == -1:
        raise ValueError("no JSON object in model output")
    s, decoder = text[start:], json.JSONDecoder()
    for _ in range(4):
        try:
            obj, end = decoder.raw_decode(s)
        except json.JSONDecodeError:
            for k in (1, 2, 3):  # output cut off right before its closing braces
                try:
                    return decoder.raw_decode(s.rstrip() + "}" * k)[0]
                except json.JSONDecodeError:
                    continue
            raise
        if not s[end:].lstrip().startswith(","):
            return obj  # anything after the object (prose, a stray "}") is ignored
        s = s[: end - 1] + s[end:]  # closed too early: drop that brace and read on
    return obj


PROVIDERS = {
    # provider: (base URL, default model, settings attribute holding the key)
    "deepinfra": ("https://api.deepinfra.com/v1/openai", "meta-llama/Llama-3.3-70B-Instruct-Turbo", "deepinfra_api_key"),
    "groq": ("https://api.groq.com/openai/v1", "openai/gpt-oss-120b", "groq_api_key"),
}


REASONING_TOKENS = 1024  # extra completion budget a reasoning model spends before its visible answer


def request_options(model: str, max_tokens: int) -> dict:
    """Model-specific request fields: reasoning controls go in extra_body (provider extensions)."""
    m = model.lower()
    if m.startswith("openai/gpt-oss"):
        return {"max_tokens": max_tokens + REASONING_TOKENS,
                "extra_body": {"reasoning_effort": settings.llm_reasoning_effort, "include_reasoning": False}}
    if m.startswith("qwen/qwen3"):
        return {"max_tokens": max_tokens, "extra_body": {"reasoning_effort": "none"}}
    return {"max_tokens": max_tokens}


class OpenAICompatLLM:
    """DeepInfra, Groq or any OpenAI-compatible endpoint, chosen by LLM_PROVIDER."""

    def __init__(self, provider: str) -> None:
        from openai import AsyncOpenAI

        if provider not in PROVIDERS:
            raise ValueError(f"Unknown LLM_PROVIDER {provider!r}; use one of {', '.join(PROVIDERS)} or fake")
        base_url, default_model, key_attr = PROVIDERS[provider]
        self.client = AsyncOpenAI(api_key=getattr(settings, key_attr), base_url=settings.llm_base_url or base_url,
                                  timeout=settings.llm_timeout_s, max_retries=1)
        self.model = settings.llm_model or default_model

    async def stream(self, messages: list[dict], max_tokens: int = 450) -> AsyncIterator[str]:
        async with LIVE_SLOTS:
            resp = await self.client.chat.completions.create(
                model=self.model, messages=messages, stream=True, temperature=0.3,
                **request_options(self.model, max_tokens),
            )
            async for chunk in resp:
                delta = chunk.choices[0].delta.content if chunk.choices else None
                if delta:
                    yield delta

    async def json(self, messages: list[dict], max_tokens: int = 500, background: bool = False,
                   skip_if_busy: bool = False) -> dict:
        slots = BACKGROUND_SLOTS if background else LIVE_SLOTS
        if skip_if_busy and slots.locked():
            raise Busy()
        from openai import BadRequestError

        opts = request_options(self.model, max_tokens)
        async with slots:
            try:
                resp = await self.client.chat.completions.create(
                    model=self.model, messages=messages, temperature=0.2,
                    response_format={"type": "json_object"}, **opts,
                )
            except BadRequestError:  # a model without JSON mode: ask plainly, parse loosely
                resp = await self.client.chat.completions.create(
                    model=self.model, messages=messages, temperature=0.2, **opts,
                )
        return parse_json_loose(resp.choices[0].message.content or "{}")


class FakeLLM:
    """Scripted LLM. `responder(messages, mode)` returns the full text ('stream') or a dict ('json').

    The default responder is a tiny rule-based stand-in so the UI can be built without an LLM key.
    """

    def __init__(self, responder: Callable[[list[dict], str], str | dict] | None = None, delay_s: float = 0.0):
        self.responder = responder or default_fake_responder
        self.delay_s = delay_s
        self.calls: list[str] = []

    async def stream(self, messages: list[dict], max_tokens: int = 450) -> AsyncIterator[str]:
        self.calls.append("stream")
        text = self.responder(messages, "stream")
        assert isinstance(text, str)
        for piece in re.findall(r"\S+\s*", text):  # word-sized chunks, like a real stream
            if self.delay_s:
                await asyncio.sleep(self.delay_s)
            yield piece

    async def json(self, messages: list[dict], max_tokens: int = 500, background: bool = False,
                   skip_if_busy: bool = False) -> dict:
        self.calls.append("json")
        out = self.responder(messages, "json")
        return out if isinstance(out, dict) else parse_json_loose(out)


def default_fake_responder(messages: list[dict], mode: str) -> str | dict:
    """Offline stand-in: asks the first candidate's checks, then jumps to its guide."""
    user = messages[-1]["content"]
    if mode == "json":
        if "Summarise" in messages[0]["content"]:
            return {"symptom": "demo symptom", "cause": "demo cause", "checks": [], "steps": ["demo step"], "parts": [], "safety_tags": []}
        return {
            "yes": {"say": "Achha. Toh yahi problem hai, chalo theek karte hain.", "phase": "guide", "fix": "F1", "expects": "done"},
            "no": {"say": "Theek hai. Kya engine se koi alag awaaz aa rahi hai?", "phase": "diagnose", "fix": None, "expects": "open"},
        }
    m = re.search(r"^F1 .*?checks: ([^|\n]+)", user, flags=re.M)
    question = m.group(1).strip() if m else "Gaadi ka model aur problem thoda detail mein bataiye?"
    branches = {
        "yes": {"say": "Achha, toh yahi fix lagta hai. Chalo shuru karte hain.", "phase": "guide", "fix": "F1", "expects": "done"},
        "no": {"say": "Theek hai. Koi aur symptom hai, jaise awaaz ya dhuaan?", "phase": "diagnose", "fix": None, "expects": "open"},
    }
    data = {"phase": "diagnose", "fix": None, "expects": "yes_no" if m else "open",
            "yes": branches["yes"] if m else None, "no": branches["no"] if m else None,
            "diagnosis": "offline fake", "vehicle_model": None, "custom_steps": None}
    return f"SAY: Samajh gaya. {question}\nJSON: {json.dumps(data, ensure_ascii=False)}"


_llm: LLM | None = None


def get_llm() -> LLM:
    global _llm
    if _llm is None:
        _llm = FakeLLM() if settings.llm_provider == "fake" else OpenAICompatLLM(settings.llm_provider)
    return _llm


def set_llm(llm: LLM) -> None:
    global _llm
    _llm = llm
