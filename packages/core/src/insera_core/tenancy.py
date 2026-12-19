"""Contexto de tenant que acompanha toda operação de dados."""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID


@dataclass(frozen=True, slots=True)
class TenantContext:
    """Identifica o tenant em nome do qual uma operação roda.

    Toda sessão de banco exige um TenantContext. O valor é repassado ao Postgres,
    onde as políticas de RLS fazem o isolamento; a aplicação não é a única barreira.
    """

    tenant_id: UUID

    def __post_init__(self) -> None:
        if not isinstance(self.tenant_id, UUID):
            raise TypeError("tenant_id deve ser UUID")
