"""Autenticação por API key e resolução do tenant.

A busca da chave roda em ``insera_resolve_api_key`` (SECURITY DEFINER), porque o
tenant ainda é desconhecido. A partir daí, toda operação usa o ``TenantContext``
devolvido aqui, e o RLS do Postgres faz o resto.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated
from uuid import UUID

from fastapi import Depends, HTTPException, Request, status
from insera_core import TenantContext
from sqlalchemy import text

from insera_api.keys import split_api_key, verify_secret

_UNAUTHORIZED = HTTPException(
    status.HTTP_401_UNAUTHORIZED,
    "API key ausente ou inválida",
    headers={"WWW-Authenticate": "Bearer"},
)


@dataclass(frozen=True, slots=True)
class Principal:
    tenant: TenantContext
    api_key_id: UUID
    scopes: frozenset[str]


async def authenticate(request: Request) -> Principal:
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    parts = split_api_key(token.strip()) if scheme.lower() == "bearer" else None
    if parts is None:
        raise _UNAUTHORIZED
    prefix, secret = parts
    engine = request.app.state.engine
    async with engine.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT api_key_id, tenant_id, key_hash, scopes"
                    " FROM insera_resolve_api_key(:prefix)"
                ),
                {"prefix": prefix},
            )
        ).one_or_none()
    # argon2 custa ~50 ms de CPU: fora do event loop.
    if row is None or not await asyncio.to_thread(verify_secret, row.key_hash, secret):
        raise _UNAUTHORIZED
    return Principal(TenantContext(row.tenant_id), row.api_key_id, frozenset(row.scopes))


def require_scope(*accepted: str) -> Callable[..., Awaitable[Principal]]:
    async def dependency(
        principal: Annotated[Principal, Depends(authenticate)],
    ) -> Principal:
        if not principal.scopes.intersection(accepted):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "API key sem permissão")
        return principal

    return dependency
