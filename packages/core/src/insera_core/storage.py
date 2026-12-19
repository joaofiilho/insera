"""Contrato de object storage e chaves com escopo de tenant.

Object storage não tem RLS. O isolamento vem do prefixo ``tenants/{tenant_id}/``,
imposto aqui e verificado de novo por ``TenantObjectStore`` antes de cada acesso.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import BinaryIO, Protocol
from uuid import UUID

_SHA256 = re.compile(r"^[0-9a-f]{64}$")


def tenant_prefix(tenant_id: UUID) -> str:
    return f"tenants/{tenant_id}/"


def document_key(tenant_id: UUID, document_id: UUID, sha256: str) -> str:
    if not _SHA256.match(sha256):
        raise ValueError("sha256 inválido")
    return f"{tenant_prefix(tenant_id)}documents/{document_id}/{sha256}"


class ObjectStore(Protocol):
    """Armazenamento de blobs. Implementações: S3/R2/MinIO e memória (testes)."""

    async def put(self, key: str, data: BinaryIO, *, content_type: str, sha256: str) -> None: ...

    async def download(self, key: str, destination: Path) -> None: ...

    async def delete(self, key: str) -> None: ...

    async def exists(self, key: str) -> bool: ...
