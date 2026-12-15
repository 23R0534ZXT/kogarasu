"""Downloads of case-owned memory outputs with descriptor-based verification."""

from __future__ import annotations

import hashlib
import os
from contextlib import contextmanager
from pathlib import Path

from fastapi.responses import FileResponse

from fireblade.web.memory_sources import _open_file


@contextmanager
def open_verified_output(service, identifier, run_id, entry):
    """Open and verify a published output with the same handle used to read it."""
    path = service._output_location(identifier, run_id, entry)
    with _open_file(path) as stream:
        before = os.fstat(stream.fileno())
        expected_size = entry.get("size")
        if expected_size is not None and before.st_size != expected_size:
            raise ValueError("The memory output has changed since analysis.")
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
        after = os.fstat(stream.fileno())
        if digest != entry.get("sha256") or (before.st_size, before.st_mtime_ns) != (
            after.st_size,
            after.st_mtime_ns,
        ):
            raise ValueError("The memory output has changed since analysis.")
        stream.seek(0)
        yield stream


class _MemoryFileResponse(FileResponse):
    """Use Starlette's HTTP range handling with a pinned Linux file descriptor."""

    def __init__(self, stream, *, filename, media_type):
        self._file = os.fdopen(os.dup(stream.fileno()), "rb")
        try:
            super().__init__(
                f"/proc/self/fd/{self._file.fileno()}",
                stat_result=os.fstat(self._file.fileno()),
                filename=filename,
                media_type=media_type,
                headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
            )
        except BaseException:
            self._file.close()
            raise

    async def __call__(self, scope, receive, send):
        # A deferred server-side path open could outlive our descriptor.
        extensions = scope.get("extensions", {})
        if "http.response.pathsend" in extensions:
            scope = {
                **scope,
                "extensions": {
                    name: value
                    for name, value in extensions.items()
                    if name != "http.response.pathsend"
                },
            }
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._file.close()


def download_output(service, identifier, run_id, entry, *, media_type, filename=None):
    if filename is None:
        filename = Path(entry["file"]).name
    with open_verified_output(service, identifier, run_id, entry) as stream:
        return _MemoryFileResponse(stream, filename=filename, media_type=media_type)
