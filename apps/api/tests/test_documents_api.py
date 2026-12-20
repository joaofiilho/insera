"""Upload e consulta de documentos pela API, com isolamento entre tenants."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from typing import Any

import httpx
from insera_api.documents import safe_filename
from insera_storage import MemoryObjectStore
from insera_testing import DatabaseUnderTest, owner_connect

PDF = b"%PDF-1.7\n" + b"conteudo de teste " * 100


def _files(data: bytes = PDF, name: str = "contrato.pdf") -> dict[str, Any]:
    return {"file": (name, data, "application/pdf")}


def _jobs(database: DatabaseUnderTest, document_id: str) -> list[tuple[Any, ...]]:
    with owner_connect(database) as conn:
        return conn.execute(
            "SELECT tenant_id, kind, status FROM jobs WHERE payload->>'document_id' = %s",
            (document_id,),
        ).fetchall()


async def test_upload_stores_blob_registers_document_and_enqueues_job(
    client: httpx.AsyncClient,
    make_key: Callable[..., Any],
    store: MemoryObjectStore,
    database: DatabaseUnderTest,
) -> None:
    acme = make_key()
    r = await client.post("/v1/documents", files=_files(), headers=acme.headers)
    assert r.status_code == 202, r.text
    body = r.json()
    sha = hashlib.sha256(PDF).hexdigest()
    assert body["status"] == "pending"
    assert body["sha256"] == sha
    assert body["size_bytes"] == len(PDF)
    assert r.headers["location"] == f"/v1/documents/{body['id']}"

    key = f"tenants/{acme.tenant_id}/documents/{body['id']}/{sha}"
    assert store.objects == {key: PDF}
    assert store.content_types[key] == "application/pdf"
    assert _jobs(database, body["id"]) == [(acme.tenant_id, "ingest_document", "queued")]


async def test_reupload_is_idempotent_per_tenant(
    client: httpx.AsyncClient,
    make_key: Callable[..., Any],
    store: MemoryObjectStore,
    database: DatabaseUnderTest,
) -> None:
    acme = make_key()
    first = (await client.post("/v1/documents", files=_files(), headers=acme.headers)).json()
    again = await client.post("/v1/documents", files=_files(name="copia.pdf"), headers=acme.headers)
    assert again.status_code == 200
    assert again.json()["id"] == first["id"]
    assert again.json()["filename"] == "contrato.pdf"
    assert len(store.objects) == 1
    assert len(_jobs(database, first["id"])) == 1

    # O mesmo arquivo em outro tenant é outro documento, com blob no prefixo dele.
    beta = make_key()
    other = await client.post("/v1/documents", files=_files(), headers=beta.headers)
    assert other.status_code == 202
    assert other.json()["id"] != first["id"]
    assert sorted(k.split("/")[1] for k in store.objects) == sorted(
        [str(acme.tenant_id), str(beta.tenant_id)]
    )


async def test_reupload_of_failed_document_requeues_it(
    client: httpx.AsyncClient, make_key: Callable[..., Any], database: DatabaseUnderTest
) -> None:
    acme = make_key()
    doc = (await client.post("/v1/documents", files=_files(), headers=acme.headers)).json()
    with owner_connect(database) as conn:
        conn.execute(
            "UPDATE documents SET status = 'failed', error = 'x' WHERE id = %s", (doc["id"],)
        )
        conn.execute(
            "UPDATE jobs SET status = 'failed' WHERE payload->>'document_id' = %s", (doc["id"],)
        )
    r = await client.post("/v1/documents", files=_files(), headers=acme.headers)
    assert r.status_code == 202
    assert r.json()["status"] == "pending"
    assert r.json()["error"] is None
    assert sorted(j[2] for j in _jobs(database, doc["id"])) == ["failed", "queued"]


async def test_tenant_cannot_see_other_tenant_documents(
    client: httpx.AsyncClient, make_key: Callable[..., Any]
) -> None:
    acme, beta = make_key(), make_key()
    doc = (await client.post("/v1/documents", files=_files(), headers=acme.headers)).json()

    assert (await client.get(f"/v1/documents/{doc['id']}", headers=acme.headers)).status_code == 200
    assert (await client.get(f"/v1/documents/{doc['id']}", headers=beta.headers)).status_code == 404
    listed = (await client.get("/v1/documents", headers=beta.headers)).json()["items"]
    assert listed == []
    listed = (await client.get("/v1/documents", headers=acme.headers)).json()["items"]
    assert [d["id"] for d in listed] == [doc["id"]]


async def test_authentication_and_scopes(
    client: httpx.AsyncClient, make_key: Callable[..., Any]
) -> None:
    ok = make_key()
    revoked = make_key(revoked=True)
    query_only = make_key(scopes=("query",))
    url = "/v1/documents"

    assert (await client.get(url)).status_code == 401
    assert (await client.get(url, headers={"Authorization": "Bearer lixo"})).status_code == 401
    forged = ok.key.split(".")[0] + ".segredo-errado"
    assert (await client.get(url, headers={"Authorization": f"Bearer {forged}"})).status_code == 401
    assert (await client.get(url, headers=revoked.headers)).status_code == 401
    assert (await client.get(url, headers=query_only.headers)).status_code == 200
    r = await client.post(url, files=_files(), headers=query_only.headers)
    assert r.status_code == 403
    assert (await client.get(url, headers=ok.headers)).status_code == 200


async def test_rejects_non_pdf_and_oversized_files(
    client: httpx.AsyncClient, make_key: Callable[..., Any], store: MemoryObjectStore
) -> None:
    acme = make_key()
    r = await client.post(
        "/v1/documents", files=_files(b"PK\x03\x04 docx", "x.pdf"), headers=acme.headers
    )
    assert r.status_code == 415
    big = b"%PDF-1.7\n" + b"0" * (2 * 1024 * 1024 + 1)  # limite do teste: 2 MB
    r = await client.post("/v1/documents", files=_files(big), headers=acme.headers)
    assert r.status_code == 413
    assert store.objects == {}


def test_safe_filename() -> None:
    assert safe_filename("../../etc/passwd") == "passwd"
    assert safe_filename("C:\\docs\\Contrato Nº 1.pdf") == "Contrato Nº 1.pdf"
    assert safe_filename("a\x00b\nc.pdf") == "abc.pdf"
    assert safe_filename("") == "documento.pdf"
    assert len(safe_filename("x" * 400 + ".pdf")) == 255
