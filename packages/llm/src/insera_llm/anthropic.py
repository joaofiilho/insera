"""``LLMProvider`` sobre o SDK da Anthropic."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Mapping
from typing import Any, Literal

import anthropic
from insera_core import Completion, LLMError, LLMUsage, TextDelta

Effort = Literal["low", "medium", "high", "xhigh", "max"]

# US$ por 1M de tokens: (entrada, saída, leitura de cache). Escrita de cache de
# 5 min custa 1,25x a entrada. Conferido na referência da API em 2026-12.
PRICES: dict[str, tuple[float, float, float]] = {
    "claude-opus-5-5": (4.0, 20.0, 0.20),
    "claude-opus-5-6": (4.0, 20.0, 0.20),
    "claude-opus-5": (5.0, 25.0, 0.50),
    "claude-opus-4-8": (5.0, 25.0, 0.50),
    "claude-sonnet-5-6": (2.0, 10.0, 0.10),
    "claude-haiku-5-5": (0.10, 0.50, 0.01),
}
# Fora desta lista a API rejeita (ou não oferece) o fallback de recusa no servidor.
_FALLBACK_MODELS = ("claude-opus-", "claude-sonnet-5-5", "claude-sonnet-5-6", "claude-fable-")
_FALLBACK_BETA = "server-side-fallback-2026-07-01"


def cost_usd(model: str, usage: LLMUsage) -> float:
    """0 para modelo fora da tabela: melhor um custo ausente que um inventado."""
    if model not in PRICES:
        return 0.0
    entrada, saida, leitura = PRICES[model]
    return (
        usage.input_tokens * entrada
        + usage.cache_write_tokens * entrada * 1.25
        + usage.cache_read_tokens * leitura
        + usage.output_tokens * saida
    ) / 1_000_000


class AnthropicLLM:
    def __init__(
        self,
        api_key: str | None = None,
        *,
        model: str = "claude-opus-5-5",
        effort: Effort = "medium",
        client: anthropic.AsyncAnthropic | None = None,
    ) -> None:
        self._model = model
        self._effort: Effort = effort
        self._client = client or anthropic.AsyncAnthropic(api_key=api_key, timeout=120.0)

    @property
    def model(self) -> str:
        return self._model

    async def aclose(self) -> None:
        await self._client.close()

    def _request(
        self, system: str, prompt: str, max_tokens: int, schema: Mapping[str, Any] | None
    ) -> dict[str, Any]:
        output: dict[str, Any] = {"effort": self._effort}
        if schema is not None:
            output["format"] = {"type": "json_schema", "schema": dict(schema)}
        request: dict[str, Any] = {
            "model": self._model,
            "max_tokens": max_tokens,
            # O system é fixo por versão de prompt; o que varia vai na mensagem.
            "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            "messages": [{"role": "user", "content": prompt}],
            "output_config": output,
        }
        if self._model.startswith(_FALLBACK_MODELS):
            request["betas"] = [_FALLBACK_BETA]
            request["fallbacks"] = "default"
        return request

    async def stream(
        self, *, system: str, prompt: str, max_tokens: int
    ) -> AsyncIterator[TextDelta | Completion]:
        request = self._request(system, prompt, max_tokens, None)
        try:
            async with self._client.beta.messages.stream(**request) as stream:
                async for text in stream.text_stream:
                    yield TextDelta(text)
                message = await stream.get_final_message()
        except anthropic.APIError as exc:
            raise _error(exc) from exc
        yield _completion(message)

    async def complete_json(
        self, *, system: str, prompt: str, schema: Mapping[str, Any], max_tokens: int
    ) -> tuple[dict[str, Any], Completion]:
        request = self._request(system, prompt, max_tokens, schema)
        try:
            async with self._client.beta.messages.stream(**request) as stream:
                message = await stream.get_final_message()
        except anthropic.APIError as exc:
            raise _error(exc) from exc
        except ValueError as exc:
            raise LLMError("saída fora do schema", permanent=False) from exc
        completion = _completion(message)
        if completion.stop_reason != "end_turn":
            raise LLMError(f"geração interrompida: {completion.stop_reason}", permanent=False)
        try:
            data = json.loads(completion.text)
        except ValueError as exc:
            raise LLMError("saída fora do schema", permanent=False) from exc
        return data, completion


def _completion(message: Any) -> Completion:
    u = message.usage
    usage = LLMUsage(
        input_tokens=u.input_tokens,
        output_tokens=u.output_tokens,
        cache_read_tokens=u.cache_read_input_tokens or 0,
        cache_write_tokens=u.cache_creation_input_tokens or 0,
    )
    return Completion(
        text="".join(b.text for b in message.content if b.type == "text"),
        model=message.model,
        stop_reason=message.stop_reason or "",
        usage=usage,
        cost_usd=cost_usd(message.model, usage),
    )


def _error(exc: anthropic.APIError) -> LLMError:
    # A mensagem da API pode ecoar a requisição (trechos de documentos): não vai adiante.
    status = getattr(exc, "status_code", None)
    permanent = status is not None and 400 <= status < 500 and status not in (408, 409, 429)
    detail = f"HTTP {status}" if status else type(exc).__name__
    return LLMError(f"a API do modelo falhou ({detail})", permanent=permanent)
