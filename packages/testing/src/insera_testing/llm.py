"""LLM roteirizado para testes. Não mede qualidade."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Mapping
from typing import Any

from insera_core import Completion, LLMError, LLMUsage, TextDelta


class FakeLLM:
    def __init__(
        self,
        reply: str | Callable[[str], str] = "Resposta [c:1].",
        *,
        stop_reason: str = "end_turn",
        json_reply: Mapping[str, Any] | None = None,
        fail: bool = False,
    ) -> None:
        self.reply = reply
        self.stop_reason = stop_reason
        self.json_reply = json_reply
        self.fail = fail
        self.prompts: list[str] = []

    @property
    def model(self) -> str:
        return "fake-llm"

    def _completion(self, text: str) -> Completion:
        return Completion(text, self.model, self.stop_reason, LLMUsage(100, 10), 0.001)

    async def stream(
        self, *, system: str, prompt: str, max_tokens: int
    ) -> AsyncIterator[TextDelta | Completion]:
        self.prompts.append(prompt)
        if self.fail:
            raise LLMError("falha simulada", permanent=False)
        text = self.reply(prompt) if callable(self.reply) else self.reply
        for i in range(0, len(text), 7):
            yield TextDelta(text[i : i + 7])
        yield self._completion(text)

    async def complete_json(
        self, *, system: str, prompt: str, schema: Mapping[str, Any], max_tokens: int
    ) -> tuple[dict[str, Any], Completion]:
        self.prompts.append(prompt)
        if self.fail or self.json_reply is None:
            raise LLMError("falha simulada", permanent=False)
        return dict(self.json_reply), self._completion("")
