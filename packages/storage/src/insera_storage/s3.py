"""Adaptador S3 para Cloudflare R2 (produção) e MinIO (local).

boto3 é síncrono; as chamadas rodam em thread para não bloquear o event loop.
Uploads grandes usam multipart automaticamente via ``upload_fileobj``.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, BinaryIO

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client


@dataclass(frozen=True, slots=True)
class S3Settings:
    bucket: str
    endpoint_url: str | None = None
    region: str = "auto"
    access_key_id: str | None = None
    secret_access_key: str | None = None


class S3ObjectStore:
    def __init__(self, settings: S3Settings, client: S3Client | None = None) -> None:
        self._bucket = settings.bucket
        self._client: S3Client = client or boto3.client(
            "s3",
            endpoint_url=settings.endpoint_url,
            region_name=settings.region,
            aws_access_key_id=settings.access_key_id,
            aws_secret_access_key=settings.secret_access_key,
            config=Config(
                retries={"max_attempts": 5, "mode": "standard"},
                # Checksums CRC por padrão (boto3 >= 1.36) só quando a operação exige:
                # mantém compatibilidade com R2 e versões antigas de MinIO.
                request_checksum_calculation="when_required",
                response_checksum_validation="when_required",
            ),
        )

    async def put(self, key: str, data: BinaryIO, *, content_type: str, sha256: str) -> None:
        await asyncio.to_thread(
            self._client.upload_fileobj,
            data,
            self._bucket,
            key,
            ExtraArgs={"ContentType": content_type, "Metadata": {"sha256": sha256}},
        )

    async def download(self, key: str, destination: Path) -> None:
        await asyncio.to_thread(self._client.download_file, self._bucket, key, str(destination))

    async def delete(self, key: str) -> None:
        await asyncio.to_thread(self._client.delete_object, Bucket=self._bucket, Key=key)

    async def exists(self, key: str) -> bool:
        try:
            await asyncio.to_thread(self._client.head_object, Bucket=self._bucket, Key=key)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in ("404", "NoSuchKey", "NotFound"):
                return False
            raise
        return True
