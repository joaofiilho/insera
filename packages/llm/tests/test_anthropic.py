"""Formato da requisição e leitura da resposta, sobre HTTP simulado."""

from __future__ import annotations

import json
from typing import Any

import anthropic
import httpx2
import pytest
from insera_core import Completion, LLMError, LLMUsage, TextDelta
from insera_llm import AnthropicLLM, cost_usd


def sse(*events: dict[str, Any]) -> str:
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)


def reply(text: str, model: str = "claude-opus-5-5") -> str:
    usage = {"input_tokens": 1000, "output_tokens": 1, "cache_read_input_tokens": 500}
    return sse(
        {
            "type": "message_start",
            "message": {
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": model,
                "content": [],
                "stop_reason": None,
                "stop_sequence": None,
                "usage": usage,
            },
        },
        {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
        {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "text_delta", "text": text},
        },
        {"type": "content_block_stop", "index": 0},
        {
            "type": "message_delta",
            "delta": {"stop_reason": "end_turn", "stop_sequence": None},
            "usage": {"output_tokens": 200},
        },
        {"type": "message_stop"},
    )


def llm(handler: Any, model: str = "claude-opus-5-5") -> AnthropicLLM:
    client = anthropic.AsyncAnthropic(
        api_key="test",
        max_retries=0,
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(handler)),
    )
    return AnthropicLLM(model=model, client=client)


def ok(body: str) -> httpx2.Response:
    return httpx2.Response(200, text=body, headers={"content-type": "text/event-stream"})


async def test_stream_sends_cached_system_and_reports_usage_and_cost() -> None:
    seen: list[dict[str, Any]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(json.loads(request.content))
        return ok(reply("Olá [c:1]."))

    events = [e async for e in llm(handler).stream(system="s", prompt="p", max_tokens=10)]
    assert events[0] == TextDelta("Olá [c:1].")
    done = events[-1]
    assert isinstance(done, Completion)
    assert done.usage == LLMUsage(1000, 200, 500, 0)
    assert done.cost_usd == pytest.approx((1000 * 4 + 500 * 0.2 + 200 * 20) / 1e6)
    body = seen[0]
    assert body["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert body["output_config"] == {"effort": "medium"}
    assert body["fallbacks"] == "default"


async def test_json_output_and_no_fallback_for_haiku() -> None:
    seen: list[dict[str, Any]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(json.loads(request.content))
        return ok(reply('{"buscas": []}', "claude-haiku-5-5"))

    data, _ = await llm(handler, "claude-haiku-5-5").complete_json(
        system="s", prompt="p", schema={"type": "object"}, max_tokens=10
    )
    assert data == {"buscas": []}
    assert seen[0]["output_config"]["format"]["type"] == "json_schema"
    assert "fallbacks" not in seen[0]


async def test_api_error_does_not_leak_the_response_body() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(400, json={"error": {"message": "trecho sigiloso"}})

    with pytest.raises(LLMError) as raised:
        async for _ in llm(handler).stream(system="s", prompt="p", max_tokens=10):
            pass
    assert raised.value.permanent
    assert "sigiloso" not in str(raised.value)


def test_unknown_model_has_no_invented_cost() -> None:
    assert cost_usd("outro", LLMUsage(10, 10)) == 0.0
