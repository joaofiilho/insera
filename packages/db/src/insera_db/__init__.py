"""Acesso a dados do Insera."""

from insera_db.chunks import (
    StoredChunk,
    chunks_missing_embedding,
    replace_chunks,
    set_embeddings,
)
from insera_db.documents import (
    Registration,
    find_by_sha256,
    get_document,
    list_documents,
    register_upload,
    set_status,
)
from insera_db.jobs import PostgresJobQueue, enqueue
from insera_db.query_logs import QueryLog, insert_query_log
from insera_db.search import SearchHit, hybrid_search
from insera_db.session import (
    UnsafeDatabaseRoleError,
    create_engine,
    tenant_transaction,
    verify_app_role,
)

__all__ = [
    "PostgresJobQueue",
    "QueryLog",
    "Registration",
    "SearchHit",
    "StoredChunk",
    "UnsafeDatabaseRoleError",
    "chunks_missing_embedding",
    "create_engine",
    "enqueue",
    "find_by_sha256",
    "get_document",
    "hybrid_search",
    "insert_query_log",
    "list_documents",
    "register_upload",
    "replace_chunks",
    "set_embeddings",
    "set_status",
    "tenant_transaction",
    "verify_app_role",
]
