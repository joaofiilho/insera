"""Sessões de banco sempre amarradas a um tenant.

O tenant é definido com ``set_config('app.tenant_id', ..., true)``, equivalente a
``SET LOCAL``: o valor vale só até o fim da transação. Isso é seguro com pooler em
modo transação (PgBouncer, Neon, Supabase), onde um ``SET`` de sessão vazaria o
tenant para a próxima requisição que reutilizasse a conexão.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from insera_core import TenantContext
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

_SET_TENANT = text("SELECT set_config('app.tenant_id', :tenant_id, true)")


def create_engine(url: str, *, pool_size: int = 5) -> AsyncEngine:
    """Cria o engine da aplicação.

    A URL deve usar o papel de aplicação (membro de ``insera_app``), nunca o dono
    das tabelas nem um superusuário: ambos ignoram RLS.
    """
    return create_async_engine(url, pool_size=pool_size, pool_pre_ping=True)


@asynccontextmanager
async def tenant_transaction(
    engine: AsyncEngine, tenant: TenantContext
) -> AsyncIterator[AsyncConnection]:
    """Abre uma transação com o tenant definido para as políticas de RLS.

    Commit ao sair normalmente, rollback em exceção.
    """
    async with engine.begin() as conn:
        await conn.execute(_SET_TENANT, {"tenant_id": str(tenant.tenant_id)})
        yield conn


class UnsafeDatabaseRoleError(RuntimeError):
    """A aplicação conectou com um papel que ignora as políticas de RLS."""


_ROLE_CHECK = text(
    """
    SELECT r.rolsuper,
           r.rolbypassrls,
           pg_has_role(current_user, 'insera_app', 'USAGE') AS is_app,
           EXISTS (
             SELECT 1 FROM pg_tables t
              WHERE t.schemaname = 'public'
                AND t.tablename = 'documents'
                AND pg_has_role(current_user, t.tableowner, 'USAGE')
           ) AS owns_tables
      FROM pg_roles r
     WHERE r.rolname = current_user
    """
)


async def verify_app_role(engine: AsyncEngine) -> None:
    """Recusa iniciar se o papel conectado escaparia do RLS.

    Superusuário, BYPASSRLS e dono das tabelas veem dados de todos os tenants.
    Chamar na inicialização da API e do worker.
    """
    async with engine.connect() as conn:
        row = (await conn.execute(_ROLE_CHECK)).one()
    if row.rolsuper or row.rolbypassrls or row.owns_tables:
        raise UnsafeDatabaseRoleError(
            "O papel do banco ignora RLS (superusuário, BYPASSRLS ou dono das tabelas). "
            "Conecte com um usuário membro de insera_app."
        )
    if not row.is_app:
        raise UnsafeDatabaseRoleError("O papel do banco não é membro de insera_app.")
