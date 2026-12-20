"""Recovery API: case-scoped receipts and verified inert file access."""

import json
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response

from fireblade.core.investigations import UnknownCase
from fireblade.web import recovery
from fireblade.web.memory_downloads import _MemoryFileResponse
from fireblade.web.service import _case_operation


@contextmanager
def errors():
    try:
        yield
    except UnknownCase:
        raise
    except recovery.RecoveryChanged as exc:
        raise HTTPException(409, str(exc)) from exc
    except recovery.ThumbnailUnsupported as exc:
        raise HTTPException(415, str(exc)) from exc
    except recovery.ThumbnailTooLarge as exc:
        raise HTTPException(413, str(exc)) from exc
    except recovery.ThumbnailInvalid as exc:
        raise HTTPException(422, str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(404, "This recovery item is unavailable.") from exc
    except RuntimeError as exc:
        raise HTTPException(503, str(exc)) from exc
    except (ValueError, OSError, KeyError) as exc:
        raise HTTPException(400, str(exc)) from exc


class RecoveryDownloadResponse(_MemoryFileResponse):
    """Keep the case reserved until every download has finished streaming."""

    def __init__(self, stream, *, library, identifier, filename):
        with tempfile.NamedTemporaryFile(
            dir=library._temporary_dir, prefix="recovery-download-", delete=False
        ) as marker:
            self.marker = Path(marker.name)
        self.library = library
        library._own_download(identifier, self.marker)
        try:
            super().__init__(stream, filename=filename, media_type="application/octet-stream")
        except BaseException:
            self.release()
            raise

    def release(self):
        self.library.release_download(self.marker)
        self.marker.unlink(missing_ok=True)

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.release()


def recovery_router(library):
    router = APIRouter(prefix="/api/cases/{identifier}/recovery")

    @router.get("")
    def catalogue(identifier: str):
        with errors():
            return recovery.catalogue(library, identifier)

    @router.get("/partitions")
    def partitions(
        identifier: str, source: str = Query(min_length=1, max_length=4096), sector_size: int = 512
    ):
        with errors():
            return recovery.discover_partitions(library, identifier, source, sector_size)

    @router.get("/{run}/files")
    def files(
        identifier: str,
        run: str,
        offset: int = Query(default=0, ge=0),
        limit: int = Query(default=100, ge=1, le=200),
        text: str = Query(default="", max_length=4096),
        kind: Literal[
            "all", "images", "documents", "archives", "executables", "artifacts", "other"
        ] = "all",
    ):
        with errors():
            return recovery.files(
                library, identifier, run, offset=offset, limit=limit, text=text, kind=kind
            )

    @router.get("/{run}/manifest")
    def manifest(identifier: str, run: str):
        with errors():
            record = recovery.current_record(library, identifier, run)
            return Response(
                json.dumps(record, ensure_ascii=True, indent=2),
                media_type="application/json",
                headers={
                    "Content-Disposition": f'attachment; filename="recovery-{run}.json"',
                    "Cache-Control": "no-store",
                    "X-Content-Type-Options": "nosniff",
                },
            )

    @_case_operation
    def read_output(service, identifier, run, file_id, *, download=False):
        entry = recovery.find_file(service, identifier, run, file_id)
        folder = recovery.run_folder(service, identifier, run)
        with recovery.verified_file(folder, entry) as stream:
            if download:
                # Pinned descriptor keeps the verified file through response streaming.
                filename = entry.get("name") or "recovered.bin"
                if entry.get("method") == "carve":
                    extension = Path(entry["path"]).suffix
                    if not filename.lower().endswith(extension.lower()):
                        filename += extension
                return RecoveryDownloadResponse(
                    stream,
                    library=service,
                    identifier=identifier,
                    filename=filename,
                )
            data = stream.read(64 * 1024)
            return {
                "text": data.decode("utf-8", errors="replace"),
                "hex": data[:4096].hex(" "),
                "size": entry["size"],
                "truncated": entry["size"] > len(data),
                "sha256": entry["sha256"],
                "entry": entry,
            }

    @router.get("/{run}/files/{file_id}/preview")
    def preview(identifier: str, run: str, file_id: str):
        with errors():
            return read_output(library, identifier, run, file_id)

    @router.get("/{run}/files/{file_id}/thumbnail")
    def thumbnail(identifier: str, run: str, file_id: str):
        with errors():
            return Response(
                recovery.thumbnail(library, identifier, run, file_id),
                media_type="image/png",
                headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
            )

    @router.get("/{run}/files/{file_id}/download")
    def download(identifier: str, run: str, file_id: str):
        with errors():
            return read_output(library, identifier, run, file_id, download=True)

    return router
