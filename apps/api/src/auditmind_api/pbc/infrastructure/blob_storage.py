"""Local filesystem blob storage for staged PBC uploads — stands in for
Azure Blob Storage behind this context's own ``UploadBlobStorage`` port,
so a real Azure adapter later is a new file, not a design change.

Same shape as Ingestion's adapter, re-declared here deliberately: bounded
contexts never import each other's internals (import-linter), so this
context carries its own small adapter instead of reaching into Ingestion.
File I/O is offloaded to a worker thread via ``anyio.to_thread.run_sync``
rather than called directly inside ``async def``.
"""

from __future__ import annotations

import functools
from pathlib import Path

import anyio


class LocalFilesystemBlobStorage:
    def __init__(self, root: Path) -> None:
        self._root = root
        self._root.mkdir(parents=True, exist_ok=True)

    async def put(
        self, *, engagement_id: str, document_id: str, filename: str, content: bytes
    ) -> str:
        engagement_dir = self._root / engagement_id
        await anyio.to_thread.run_sync(
            functools.partial(engagement_dir.mkdir, parents=True, exist_ok=True)
        )
        safe_name = f"pbc-{document_id}__{filename}"
        path = engagement_dir / safe_name
        await anyio.to_thread.run_sync(path.write_bytes, content)
        return str(path.relative_to(self._root))

    async def get(self, storage_uri: str) -> bytes:
        path = self._root / storage_uri
        result: bytes = await anyio.to_thread.run_sync(path.read_bytes)
        return result
