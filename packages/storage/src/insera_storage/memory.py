"""Object store em memória, para testes e desenvolvimento sem MinIO."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import BinaryIO


class MemoryObjectStore:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.content_types: dict[str, str] = {}

    async def put(self, key: str, data: BinaryIO, *, content_type: str, sha256: str) -> None:
        self.objects[key] = data.read()
        self.content_types[key] = content_type

    async def download(self, key: str, destination: Path) -> None:
        try:
            data = self.objects[key]
        except KeyError:
            raise FileNotFoundError(key) from None
        await asyncio.to_thread(destination.write_bytes, data)

    async def delete(self, key: str) -> None:
        self.objects.pop(key, None)

    async def exists(self, key: str) -> bool:
        return key in self.objects
