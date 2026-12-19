"""Upload e consulta de documentos."""

from __future__ import annotations

import hashlib
import logging
import re
import unicodedata
import uuid
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, UploadFile, status
from insera_db import find_by_sha256, get_document, list_documents, register_upload
from insera_db import tenant_transaction as tx
from insera_storage import TenantObjectStore

from insera_api.auth import Principal, require_scope
from insera_api.schemas import DocumentList, DocumentOut

log = logging.getLogger(__name__)
router = APIRouter(prefix="/v1/documents", tags=["documents"])

PDF_MIME = "application/pdf"
_READ = 1024 * 1024
Ingest = Annotated[Principal, Depends(require_scope("ingest"))]
Reader = Annotated[Principal, Depends(require_scope("ingest", "query"))]


def safe_filename(name: str | None) -> str:
    """Nome exibido ao usuário: sem caminho, sem caracteres de controle, até 255."""
    base = re.split(r"[\\/]", name or "")[-1]
    base = "".join(
        c for c in unicodedata.normalize("NFC", base) if unicodedata.category(c)[0] != "C"
    )
    return base.strip()[:255] or "documento.pdf"


@router.post(
    "",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=DocumentOut,
    responses={200: {"description": "Mesmo arquivo já enviado; documento existente."}},
)
async def upload_document(
    request: Request, response: Response, file: UploadFile, principal: Ingest
) -> DocumentOut:
    limit: int = request.app.state.settings.max_upload_bytes
    digest = hashlib.sha256()
    size = 0
    head = b""
    while chunk := await file.read(_READ):
        if not head:
            head = chunk[:1024]
        size += len(chunk)
        if size > limit:
            raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, f"limite de {limit} bytes")
        digest.update(chunk)
    if b"%PDF-" not in head:
        raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, "o arquivo não é um PDF")
    sha256 = digest.hexdigest()
    await file.seek(0)

    engine = request.app.state.engine
    store = TenantObjectStore(request.app.state.store, principal.tenant)
    async with tx(engine, principal.tenant) as conn:
        existing = await find_by_sha256(conn, sha256)

    if existing is not None:
        document_id, key = existing.id, existing.storage_key
        if not await store.exists(key):
            await store.put(key, file.file, content_type=PDF_MIME, sha256=sha256)
    else:
        document_id = uuid.uuid4()
        key = store.document_key(document_id, sha256)
        # Arquivo antes do registro: um documento nunca aponta para blob inexistente.
        # Se o INSERT falhar, sobra um blob órfão, que é barato e coletável.
        await store.put(key, file.file, content_type=PDF_MIME, sha256=sha256)

    async with tx(engine, principal.tenant) as conn:
        registration = await register_upload(
            conn,
            document_id=document_id,
            filename=safe_filename(file.filename),
            mime_type=PDF_MIME,
            sha256=sha256,
            storage_key=key,
            size_bytes=size,
        )

    document = registration.document
    if existing is None and document.id != document_id:
        # Upload concorrente do mesmo arquivo venceu a corrida: descarta o nosso blob.
        try:
            await store.delete(key)
        except Exception:
            log.warning("falha ao remover blob órfão", extra={"key": key}, exc_info=True)
    if not registration.enqueued:
        response.status_code = status.HTTP_200_OK
    response.headers["Location"] = f"/v1/documents/{document.id}"
    return DocumentOut.of(document)


@router.get("", response_model=DocumentList)
async def list_tenant_documents(
    request: Request,
    principal: Reader,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> DocumentList:
    async with tx(request.app.state.engine, principal.tenant) as conn:
        docs = await list_documents(conn, limit=limit, offset=offset)
    return DocumentList(items=[DocumentOut.of(d) for d in docs])


@router.get("/{document_id}", response_model=DocumentOut)
async def get_tenant_document(
    request: Request, document_id: UUID, principal: Reader
) -> DocumentOut:
    async with tx(request.app.state.engine, principal.tenant) as conn:
        document = await get_document(conn, document_id)
    if document is None:
        # Documento de outro tenant é indistinguível de inexistente (RLS).
        raise HTTPException(status.HTTP_404_NOT_FOUND, "documento não encontrado")
    return DocumentOut.of(document)
