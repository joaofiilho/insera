"""Acesso a dados do Insera."""

from insera_db.chunks import replace_chunks
from insera_db.documents import (
    Registration,
    find_by_sha256,
    get_document,
    list_documents,
    register_upload,
    set_status,
)
from insera_db.jobs import PostgresJobQueue, enqueue
from insera_db.session import (
    UnsafeDatabaseRoleError,
    create_engine,
    tenant_transaction,
    verify_app_role,
)

__all__ = [
    "PostgresJobQueue",
    "Registration",
    "UnsafeDatabaseRoleError",
    "create_engine",
    "enqueue",
    "find_by_sha256",
    "get_document",
    "list_documents",
    "register_upload",
    "replace_chunks",
    "set_status",
    "tenant_transaction",
    "verify_app_role",
]
