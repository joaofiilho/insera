"""Contrato de geração com LLM. O adaptador concreto é montado nos apps."""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol


class LLMError(Exception):
    """Falha ao chamar o modelo. ``permanent``: repetir não adianta."""

    def __init__(self, message: str, *, permanent: bool) -> None:
        super().__init__(message)
        self.permanent = permanent


@dataclass(frozen=True, slots=True)
class LLMUsage:
    """``input_tokens`` não inclui o que foi lido ou escrito no cache de prompt."""

    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0


@dataclass(frozen=True, slots=True)
class TextDelta:
    text: str


@dataclass(frozen=True, slots=True)
class Completion:
    """Fim de uma geração. ``model`` é quem de fato respondeu."""

    text: str
    model: str
    stop_reason: str
    usage: LLMUsage = field(default_factory=LLMUsage)
    cost_usd: float = 0.0


class LLMProvider(Protocol):
    @property
    def model(self) -> str: ...

    def stream(
        self, *, system: str, prompt: str, max_tokens: int
    ) -> AsyncIterator[TextDelta | Completion]:
        """Emite os pedaços de texto e, por último, a ``Completion``."""
        ...

    async def complete_json(
        self, *, system: str, prompt: str, schema: Mapping[str, Any], max_tokens: int
    ) -> tuple[dict[str, Any], Completion]:
        """Saída restrita a ``schema`` (JSON Schema)."""
        ...
