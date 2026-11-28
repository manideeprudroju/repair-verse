"""Wire-level checks of the OpenAI-compatible client against a mocked Groq endpoint (no network)."""

import json

import httpx
import pytest

from app.graph.streamparse import SayJsonStream
from app.services.llm import REASONING_TOKENS, OpenAICompatLLM, request_options


def _client(handler):
    from openai import AsyncOpenAI

    return AsyncOpenAI(api_key="x", base_url="https://groq.test/openai/v1", max_retries=0,
                       http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))


def _llm(handler, model="openai/gpt-oss-120b"):
    llm = OpenAICompatLLM.__new__(OpenAICompatLLM)
    llm.client, llm.model = _client(handler), model
    return llm


def _sse(*deltas):
    chunks = [{"id": "c", "object": "chat.completion.chunk", "created": 0, "model": "m",
               "choices": [{"index": 0, "delta": d, "finish_reason": None}]} for d in deltas]
    body = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
    return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})


def test_request_options_per_model():
    gpt = request_options("openai/gpt-oss-120b", 450)
    assert gpt["max_tokens"] == 450 + REASONING_TOKENS
    assert gpt["extra_body"] == {"reasoning_effort": "low", "include_reasoning": False}
    assert request_options("qwen/qwen3.8-27b", 450)["extra_body"] == {"reasoning_effort": "none"}
    assert request_options("meta-llama/Llama-3.3-70B-Instruct-Turbo", 450) == {"max_tokens": 450}


@pytest.mark.asyncio
async def test_stream_sends_reasoning_controls_and_yields_only_content():
    seen = {}

    def handler(request):
        seen.update(json.loads(request.content))
        return _sse({"role": "assistant", "reasoning": "thinking about spark plugs"},
                    {"content": "SAY: Achha. Petrol hai?\n"}, {"content": 'JSON: {"phase": "diagnose"}'})

    out = "".join([c async for c in _llm(handler).stream([{"role": "user", "content": "hi"}])])
    assert out == 'SAY: Achha. Petrol hai?\nJSON: {"phase": "diagnose"}'
    assert seen["model"] == "openai/gpt-oss-120b" and seen["stream"] is True
    assert seen["reasoning_effort"] == "low" and seen["include_reasoning"] is False
    assert seen["max_tokens"] == 450 + REASONING_TOKENS


@pytest.mark.asyncio
async def test_json_mode_falls_back_when_the_model_rejects_it():
    calls = []

    def handler(request):
        body = json.loads(request.content)
        calls.append("response_format" in body)
        if "response_format" in body:
            return httpx.Response(400, json={"error": {"message": "json mode not supported", "type": "invalid_request_error"}})
        return httpx.Response(200, json={"id": "c", "object": "chat.completion", "created": 0, "model": "m",
                                         "choices": [{"index": 0, "finish_reason": "stop",
                                                      "message": {"role": "assistant", "content": 'Here: {"yes": 1}'}}]})

    assert await _llm(handler).json([{"role": "user", "content": "hi"}]) == {"yes": 1}
    assert calls == [True, False]


def test_markdown_labels_never_reach_speech():
    p = SayJsonStream()
    said = []
    for chunk in ["**SA", "Y:** Achha, **plug** ", "check karo. ", "Petrol hai?\n**JSON:** ", '{"a": 1}']:
        said += p.feed(chunk)
    tail, js = p.finish()
    assert said + tail == ["Achha, plug check karo.", "Petrol hai?"]
    assert json.loads(js) == {"a": 1}


def test_parse_json_loose_survives_real_model_slips():
    from app.services.llm import parse_json_loose

    whole = {"phase": "diagnose", "yes": {"say": "a"}, "no": {"say": "b"}}
    # the live gpt-oss slip: top-level object closed early, then continued
    assert parse_json_loose('{"phase": "diagnose", "yes": {"say": "a"}}, "no": {"say": "b"}}') == whole
    assert parse_json_loose('```json\n{"a": 1}\n```') == {"a": 1}
    assert parse_json_loose('{"a": 1}}') == {"a": 1}                      # stray brace
    assert parse_json_loose('{"a": 1} Hope this helps {x}') == {"a": 1}   # trailing prose with braces
    assert parse_json_loose('{"a": {"b": 1}') == {"a": {"b": 1}}          # missing final brace
