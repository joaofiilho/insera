from __future__ import annotations

import io
import uuid
from collections.abc import Iterator
from pathlib import Path

import boto3
import pytest
from insera_core import TenantContext, document_key
from insera_storage import (
    CrossTenantKeyError,
    MemoryObjectStore,
    S3ObjectStore,
    S3Settings,
    TenantObjectStore,
)
from moto import mock_aws

SHA = "c" * 64


@pytest.fixture
def s3_store() -> Iterator[S3ObjectStore]:
    with mock_aws():
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket="insera-test")
        yield S3ObjectStore(S3Settings(bucket="insera-test", region="us-east-1"), client=client)


async def test_s3_roundtrip(s3_store: S3ObjectStore, tmp_path: Path) -> None:
    key = "tenants/x/documents/y/" + SHA
    assert not await s3_store.exists(key)
    await s3_store.put(key, io.BytesIO(b"%PDF-1.7 abc"), content_type="application/pdf", sha256=SHA)
    assert await s3_store.exists(key)
    out = tmp_path / "out.pdf"
    await s3_store.download(key, out)
    assert out.read_bytes() == b"%PDF-1.7 abc"
    head = s3_store._client.head_object(Bucket="insera-test", Key=key)
    assert head["ContentType"] == "application/pdf"
    assert head["Metadata"] == {"sha256": SHA}
    await s3_store.delete(key)
    assert not await s3_store.exists(key)


async def test_tenant_store_refuses_keys_outside_its_prefix(tmp_path: Path) -> None:
    a, b = uuid.uuid4(), uuid.uuid4()
    inner = MemoryObjectStore()
    scoped = TenantObjectStore(inner, TenantContext(a))
    own = scoped.document_key(uuid.uuid4(), SHA)
    assert own.startswith(f"tenants/{a}/documents/")
    await scoped.put(own, io.BytesIO(b"x"), content_type="application/pdf", sha256=SHA)

    foreign = document_key(b, uuid.uuid4(), SHA)
    inner.objects[foreign] = b"segredo de b"
    traversal = f"tenants/{a}/../{b}/documents/z/{SHA}"
    for key in (foreign, traversal, f"tenants/{a}", "outra-coisa"):
        with pytest.raises(CrossTenantKeyError):
            await scoped.download(key, tmp_path / "x")
        with pytest.raises(CrossTenantKeyError):
            await scoped.delete(key)
    assert inner.objects[foreign] == b"segredo de b"


def test_document_key_validates_sha() -> None:
    with pytest.raises(ValueError, match="sha256"):
        document_key(uuid.uuid4(), uuid.uuid4(), "../../x")
