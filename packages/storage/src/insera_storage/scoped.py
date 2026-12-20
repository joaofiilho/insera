"""Acesso ao object store restrito ao prefixo de um tenant.

É a contrapartida do RLS para blobs: mesmo que uma ``storage_key`` errada chegue
aqui (bug, dado corrompido), o acesso a outro tenant é recusado antes da rede.
"""

from __future__ import annotations

from pathlib import Path
from typing import BinaryIO
from uuid import UUID

from insera_core import ObjectStore, TenantContext, document_key, tenant_prefix


class CrossTenantKeyError(PermissionError):
    """Chave fora do prefixo do tenant corrente."""


class TenantObjectStore:
    def __init__(self, store: ObjectStore, tenant: TenantContext) -> None:
        self._store = store
        self._prefix = tenant_prefix(tenant.tenant_id)
        self.tenant = tenant

    def document_key(self, document_id: UUID, sha256: str) -> str:
        return document_key(self.tenant.tenant_id, document_id, sha256)

    def _check(self, key: str) -> str:
        if not key.startswith(self._prefix) or ".." in key.split("/"):
            raise CrossTenantKeyError(f"chave fora do tenant {self.tenant.tenant_id}: {key}")
        return key

    async def put(self, key: str, data: BinaryIO, *, content_type: str, sha256: str) -> None:
        await self._store.put(self._check(key), data, content_type=content_type, sha256=sha256)

    async def download(self, key: str, destination: Path) -> None:
        await self._store.download(self._check(key), destination)

    async def delete(self, key: str) -> None:
        await self._store.delete(self._check(key))

    async def exists(self, key: str) -> bool:
        return await self._store.exists(self._check(key))
