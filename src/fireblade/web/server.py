"""Kogarasu Host: the case library served over HTTP, next to the desktop app."""

from __future__ import annotations

import base64
import binascii
import errno
import json
import os
import re
import shutil
import tempfile
import threading
from contextlib import contextmanager, suppress
from pathlib import Path, PureWindowsPath
from urllib.parse import unquote

from anyio import from_thread
from fastapi import Body, FastAPI, File, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.responses import JSONResponse as BaseJSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile as FormUpload
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.formparsers import MultiPartException, MultiPartParser
from starlette.requests import ClientDisconnect

from fireblade.core.investigations import UnknownCase
from fireblade.core.paths import resolved_directory_inside as _resolved_upload_parent_inside
from fireblade.web import (
    checklist_evidence,
    english,
    erasure_jobs,
    feature_catalog,
    offline,
    report_drafts,
)
from fireblade.web.browser_assets import version_browser_assets
from fireblade.web.browser_origin import BrowserOrigin
from fireblade.web.service import Library, ServiceError, _english, parse_filters
from fireblade.web.updates import Checker


class JSONResponse(BaseJSONResponse):
    """Encode filesystem byte-preserving references as JSON escapes, not invalid UTF-8."""

    def render(self, content) -> bytes:
        return json.dumps(
            content, ensure_ascii=True, allow_nan=False, separators=(",", ":")
        ).encode("ascii")


class TemporaryDownloadResponse(FileResponse):
    """A generated download owns its temporary file, including interrupted transfers."""

    def __init__(self, *args, cleanup_parent=False, on_cleanup=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.cleanup_parent = cleanup_parent
        self.on_cleanup = on_cleanup

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            with suppress(OSError):
                target = Path(self.path)
                target.unlink(missing_ok=True)
                if self.cleanup_parent:
                    target.parent.rmdir()
            if self.on_cleanup is not None:
                self.on_cleanup(self.path)


STATIC = Path(__file__).with_name("static")


class ExportOptions(BaseModel):
    """The GET export contract, also accepted as JSON for very wide layouts."""

    model_config = ConfigDict(extra="forbid")
    search: str = ""
    sort: int | None = None
    descending: bool = False
    sort_type: str = "text"
    bookmarks_only: bool = False
    group: list[int] = Field(default_factory=list)
    sortkey: list[str] = Field(default_factory=list)
    interval: str = ""
    expression_json: str = ""
    summary: list[str] = Field(default_factory=list)
    total: list[str] = Field(default_factory=list)
    footer_mode: str = "hidden"
    show_total: bool = True
    order: str = ""
    order_descending: bool = True
    order_summary: int = 0
    filter: list[str] = Field(default_factory=list)
    column: list[int] | None = None
    grouped: bool = False
    annotations: bool = False
    format: str = "csv"
    recorded_path: str | None = None


def _whole(value, name="value") -> int:
    """An integer a client sent, or a ValueError the route turns into a 400.

    ``int(None)`` raises TypeError, which the routes do not catch: a missing or null
    field would reach the analyst as a 500 and a traceback instead of a sentence.
    """
    if type(value) is int:
        return value
    if isinstance(value, str) and re.fullmatch(r"[+-]?\d+", value.strip()):
        return int(value)
    raise ValueError(f"A whole number is required for the {name}.")


_UPLOAD_PUBLICATION_LOCK = threading.RLock()


def _same_upload(existing: Path, incoming: Path) -> bool:
    """A retried transfer is the same evidence only when its bytes agree."""
    if not existing.is_file() or existing.is_symlink():
        return False
    try:
        before = existing.stat()
        if before.st_size != incoming.stat().st_size:
            return False
        with existing.open("rb") as left, incoming.open("rb") as right:
            while block := left.read(1024 * 1024):
                if block != right.read(len(block)):
                    return False
            if right.read(1):
                return False
        after = existing.stat()
        return (
            before.st_dev,
            before.st_ino,
            before.st_size,
            before.st_mtime_ns,
            before.st_ctime_ns,
        ) == (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns)
    except OSError:
        return False


def _publish_upload(incoming: Path, target: Path) -> None:
    """Install a fully staged file without replacing existing evidence.

    A hard link is an atomic exclusive publication. On a filesystem without
    hard links, use its atomic rename while the Host serializes publication.
    Never stage a second incomplete copy in the evidence tree.
    """
    try:
        os.link(incoming, target)
        return
    except FileExistsError:
        raise
    except OSError as exc:
        if exc.errno not in (
            errno.EXDEV,
            errno.EPERM,
            errno.EACCES,
            errno.ENOSYS,
            errno.ENOTSUP,
            errno.EOPNOTSUPP,
        ):
            raise
    if incoming.stat().st_dev != target.parent.stat().st_dev:
        raise OSError(
            errno.EXDEV,
            "Upload staging and collected evidence must be on the same filesystem.",
        )
    if target.exists() or target.is_symlink():
        raise FileExistsError(str(target))
    if os.name == "nt":
        incoming.rename(target)  # Windows rename refuses an existing destination.
    else:
        incoming.replace(target)


def _store_upload(
    folder: Path, file: UploadFile, relative: str = "", *, evidence_location=None
) -> Path:
    def write(stream):
        shutil.copyfileobj(file.file, stream, length=1024 * 1024)

    return _stage_upload(
        folder,
        file.filename,
        relative,
        getattr(file, "size", None),
        write,
        evidence_location=evidence_location,
    )


def _upload_evidence(folder: Path) -> tuple[Path, Path]:
    evidence = folder / "evidence"
    root = evidence.resolve()
    if evidence.is_symlink() or not root.is_relative_to(folder.resolve()):
        raise HTTPException(status_code=400, detail="Invalid evidence directory.")
    evidence.mkdir(parents=True, exist_ok=True)
    return evidence, root


def _stage_upload(folder, filename, relative, expected, write, *, evidence_location=None) -> Path:
    """Publish complete evidence, preserving its original name and relative path.

    A retry of the same folder member is idempotent when the bytes match.
    Different bytes never replace a previously collected file. A repeated
    standalone transfer gets a distinct upload directory: another acquisition's
    companion cannot silently attach to it.
    """
    evidence, evidence_root = evidence_location or _upload_evidence(folder)
    raw = Path(relative.replace("\\", "/")).parts if relative else ()
    if any(part == ".." for part in raw):
        raise HTTPException(status_code=400, detail="Invalid relative path.")
    parts = [part for part in raw if part not in ("", ".", "/")]
    if relative and not parts:
        raise HTTPException(status_code=400, detail="Invalid relative path.")
    if parts:
        original = evidence.joinpath(*parts)
    else:
        name = PureWindowsPath(filename or "evidence").name
        if not name or name in (".", ".."):
            raise HTTPException(status_code=400, detail="Invalid file name.")
        original = evidence / name
    incoming = location = None
    try:
        # A work file is outside the evidence tree until its complete transfer
        # succeeds; another import cannot read a half-written evidence member.
        staging = folder / ".upload-staging"
        if staging.is_symlink():
            raise HTTPException(status_code=400, detail="Invalid upload staging directory.")
        staging.mkdir(exist_ok=True)
        with tempfile.NamedTemporaryFile(
            dir=staging, prefix="upload-", suffix=".partial", delete=False
        ) as stream:
            incoming = Path(stream.name)
            write(stream)
        if type(expected) is int and incoming.stat().st_size != expected:
            raise OSError(
                "Incomplete upload: the received file length does not match the transfer."
            )
        with _UPLOAD_PUBLICATION_LOCK:
            if not parts:
                location = Path(tempfile.mkdtemp(dir=evidence, prefix="upload-"))
                target = location / original.name
                _publish_upload(incoming, target)
                return target
            # Serialize directory creation with publication. Existing parents only
            # need one strict lookup. Check missing parents before creating any
            # directory and verify their final location before installing a file.
            parent = original.parent
            try:
                resolved = parent.resolve(strict=True)
            except FileNotFoundError:
                if not _resolved_upload_parent_inside(parent.resolve(), evidence_root):
                    raise HTTPException(
                        status_code=400, detail="Invalid evidence directory."
                    ) from None
                parent.mkdir(parents=True, exist_ok=True)
                resolved = parent.resolve(strict=True)
            if not _resolved_upload_parent_inside(resolved, evidence_root):
                raise HTTPException(status_code=400, detail="Invalid evidence directory.")
            try:
                _publish_upload(incoming, original)
                return original
            except FileExistsError as exc:
                if _same_upload(original, incoming):
                    return original
                raise HTTPException(
                    status_code=409,
                    detail="This collected file already exists with different bytes.",
                ) from exc
    finally:
        if incoming is not None:
            incoming.unlink(missing_ok=True)
        if location is not None:
            with suppress(OSError):
                location.rmdir()  # Only an empty, newly allocated upload directory.


def _json_object(text: str, field: str = "live") -> dict | None:
    """A JSON object sent in a query or a form field; anything else is refused."""
    if not text:
        return None
    try:
        value = json.loads(text)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"'{field}' must be a JSON object.") from exc
    if not isinstance(value, dict):
        raise HTTPException(status_code=400, detail=f"'{field}' must be a JSON object.")
    return value


def _id_list(text: str | None) -> list[int] | None:
    """Ids sent as ``1,3,4``; omitted means all, an empty value means none."""
    if text is None:
        return None
    try:
        return [int(part) for part in text.split(",") if part.strip() != ""]
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="'sources' must be a list of numbers.") from exc


def _sort_keys(values) -> list[tuple[int, bool, str]]:
    """``sortkey=3:desc:number`` — column, direction and type, in the order they are sent."""
    keys = []
    for raw in values or ():
        parts = raw.split(":")
        try:
            keys.append(
                (
                    int(parts[0]),
                    len(parts) > 1 and parts[1] == "desc",
                    parts[2] if len(parts) > 2 else "text",
                )
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Invalid sort key.") from exc
    return keys


def _summaries(values) -> list[tuple[int, str, str]]:
    """``summary=4:distinct:text`` — one entry per aggregate, in the order shown."""
    summaries = []
    for raw in values or ():
        parts = raw.split(":")
        try:
            summaries.append(
                (
                    int(parts[0]),
                    parts[1] if len(parts) > 1 else "count",
                    parts[2] if len(parts) > 2 else "number",
                    (None if parts[3] == "none" else int(parts[3])) if len(parts) > 3 else -1,
                )
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Invalid summary.") from exc
    return summaries


def _expression(text: str):
    if not text:
        return None
    try:
        return json.loads(text)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid filter expression.") from exc


def create_app(
    root: str | Path,
    version: str = "",
    tools_root: str | Path | None = None,
    plugins_root: str | Path | None = None,
    *,
    memory_worker: list[str] | None = None,
) -> FastAPI:
    from fireblade.web.feedback import feedback_router
    from fireblade.web.memory_routes import memory_router

    library = Library(root, tools_root=tools_root, plugins_root=plugins_root)
    edition = os.environ.get("FIREBLADE_EDITION", "host")
    # One check per process, cached for hours: the page asks once, the registry is not
    # polled, and a failure is reported as a failure.
    updates = Checker(version or "0", edition)
    app = FastAPI(
        title="Kogarasu Host",
        version=version or "0",
        docs_url=None if offline.enabled() else "/api/docs",
        redoc_url=None if offline.enabled() else "/redoc",
        openapi_url="/api/openapi.json",
        default_response_class=JSONResponse,
    )

    app.add_middleware(BrowserOrigin, offline=offline.enabled())
    app.include_router(feedback_router(version or "0"))

    @app.exception_handler(UnknownCase)
    async def _unknown_case(_request, exc: UnknownCase):
        # A tab left open on a destroyed case, or a mistyped link: not a server error.
        message = english.english_text(str(exc))
        return JSONResponse(status_code=404, content={"detail": message, "error": message})

    @app.exception_handler(ServiceError)
    async def _service_error(_request, exc: ServiceError):
        # One shape for every refusal: `detail`, in English; `error` stays for older readers.
        message = english.english_text(str(exc))
        return JSONResponse(status_code=400, content={"detail": message, "error": message})

    @app.on_event("shutdown")
    def _shutdown():
        library.close()

    @app.get("/health")
    def health():
        catalogue = library.cases()
        return {
            "status": "ok",
            "version": version or "0",
            "root": catalogue["root"],
            "cases": len(catalogue["cases"]),
            "errors": len(catalogue["errors"]),
            "busy": library.driver_busy(),
            "update": updates.info(refresh=False),
            "offline": offline.enabled(),
        }

    @app.get("/api/version")
    def version_check():
        """Is there a newer release? The banner reads this; nothing else depends on it."""
        return updates.info()

    @app.get("/api/cases")
    def cases():
        return library.cases()

    def require_case_library():
        if edition == "case":
            raise HTTPException(
                status_code=409,
                detail="Create cases in the driver library. Portable import and case storage archives are available in standalone Host.",
            )

    @app.post("/api/cases")
    def create_case(payload: dict):
        require_case_library()
        payload = payload or {}
        try:
            return library.create_case(
                payload.get("name") or "Untitled case",
                payload.get("description", ""),
                payload.get("environment", "unspecified"),
                payload.get("display_timezone", "UTC"),
            )
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.patch("/api/cases/{identifier}")
    def update_case(identifier: str, payload: dict):
        payload = payload or {}
        try:
            return library.update_case(
                identifier,
                payload.get("name"),
                payload.get("description"),
                payload.get("environment"),
                payload.get("status"),
                payload.get("display_timezone"),
                payload.get("hide_empty_columns"),
            )
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.patch("/api/cases/{identifier}/column-visibility")
    def case_column_visibility(identifier: str, payload: dict):
        try:
            return library.case_column_visibility(
                identifier, payload.get("column"), payload.get("hidden")
            )
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=_english(exc)) from exc

    def erase_case(identifier: str, payload: dict, *, on_progress=None):
        payload = payload or {}
        try:
            return library.destroy(
                identifier,
                payload.get("method", "dod3"),
                payload.get("operator", ""),
                payload.get("witness", ""),
                payload.get("reason", ""),
                payload.get("confirmation", ""),
                payload.get("attachments") or [],
                certificate_folder=payload.get("certificate_folder") or "",
                template_token=payload.get("template_token") or "",
                on_progress=on_progress,
            )
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    erasure_jobs.register(app, erase_case)
    feature_catalog.register(app)
    report_drafts.register(app, library)
    checklist_evidence.register(app, library)

    @app.post("/api/cases/{identifier}/destroy")
    def destroy(identifier: str, payload: dict):
        return erase_case(identifier, payload)

    @app.post("/api/cases/{identifier}/export-templates/{kind}")
    def upload_export_template(identifier: str, kind: str, file: UploadFile = File(...)):
        try:
            return library.store_export_template(identifier, kind, file.filename, file.file)
        except (ServiceError, ValueError, KeyError, OSError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/cases/{identifier}/residue")
    def residue(identifier: str):
        """What the case left outside its folder: shown before the destruction."""
        try:
            return library.residue(identifier)
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/cases/{identifier}/session")
    def save_session(identifier: str):
        try:
            return library.save_session(identifier)
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/cases/{identifier}/session")
    def save_live_session(identifier: str, payload: dict):
        try:
            return library.save_session(identifier, payload)
        except (ServiceError, ValueError, TypeError, AttributeError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/cases/{identifier}/session/open")
    def open_session(identifier: str, payload: dict):
        try:
            return library.open_session(identifier, (payload or {}).get("content") or "")
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/cases/{identifier}/destruction/attachments")
    def destruction_attachments(identifier: str, payload: dict):
        """Photos to embed in the certificate, stored before the case is destroyed."""
        try:
            return library.store_destruction_attachments(
                identifier, (payload or {}).get("sources") or []
            )
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/cases/{identifier}")
    def case(identifier: str, include_headers: bool = True):
        try:
            return library.case(identifier, include_headers=include_headers)
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/cases/{identifier}/import")
    def import_source(identifier: str, payload: dict):
        source = (payload or {}).get("source")
        if not source:
            raise HTTPException(status_code=400, detail="A 'source' field is required.")
        try:
            destination = payload.get("destination", "")
            # A workbook is a table, not an artefact: the desktop asks which sheet
            # and reads it directly, and so does this route.
            if isinstance(source, str) and library._is_workbook(source):
                return library.import_table(
                    identifier,
                    str(source),
                    sheet=(payload or {}).get("sheet") or "",
                    label=(payload or {}).get("label") or "",
                    destination=destination,
                )
            return library.import_source(
                identifier,
                source,
                tools_root=tools_root,
                organization=(payload or {}).get("organization"),
                delimiter=(payload or {}).get("delimiter") or None,
                encoding=(payload or {}).get("encoding") or None,
                destination=destination,
            )
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/cases/{identifier}/sheets")
    def sheets(identifier: str, payload: dict):
        """The sheets of a workbook the case already holds."""
        source = (payload or {}).get("path")
        if not source:
            raise HTTPException(status_code=400, detail="A 'path' field is required.")
        try:
            return library.excel_sheets(source)
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.delete("/api/cases/{identifier}/analyses/{index}")
    def close_analysis(identifier: str, index: int, recorded_path: str | None = None):
        """Close one analysis of the workspace; the file stays in the case."""
        try:
            return library.close_analysis(identifier, index, recorded_path=recorded_path)
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/cases/{identifier}/preview")
    def preview_source(identifier: str, payload: dict):
        """What an import of this server path would produce, before it runs."""
        source = (payload or {}).get("source")
        if not source:
            raise HTTPException(status_code=400, detail="A 'source' field is required.")
        library.library.folder(identifier)  # the case must exist
        try:
            return library.preview_source(
                source,
                delimiter=(payload or {}).get("delimiter") or None,
                encoding=(payload or {}).get("encoding") or None,
                identifier=identifier,
                sheet=(payload or {}).get("sheet") or "",
                destination=payload.get("destination", ""),
            )
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/cases/{identifier}/preview-upload")
    def preview_upload(
        identifier: str,
        file: UploadFile = File(...),
        delimiter: str | None = Form(None),
        encoding: str | None = Form(None),
        sheet: str = Form(""),
        destination: str = Query(""),
    ):
        """The browser hands the file over, the preview reads it, nothing is imported.

        The bytes land in the case's own evidence folder, the same place the import
        reads them from: confirming the preview does not send them a second time.
        """
        try:
            with library.case_activity(identifier):
                folder = library.import_storage.folder(identifier, destination, create=True)
                return library.preview_source(
                    _store_upload(folder, file), delimiter=delimiter, encoding=encoding, sheet=sheet
                )
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    def relative_parts(relative):
        parts = Path(relative.replace("\\", "/")).parts
        if not parts or ".." in parts or PureWindowsPath(relative).anchor:
            raise HTTPException(status_code=400, detail="Invalid relative path.")
        return parts

    @contextmanager
    def upload_destination(identifier, batch, destination):
        try:
            with library.case_activity(identifier):
                folder = library.import_storage.folder(identifier, destination, create=True)
                evidence = folder / "evidence"
                if evidence.is_symlink():
                    raise HTTPException(status_code=400, detail="Invalid evidence directory.")
                if batch == "new":
                    evidence.mkdir(parents=True, exist_ok=True)
                    batch = Path(tempfile.mkdtemp(prefix="upload-", dir=evidence)).name
                elif batch:
                    # New clients choose the acquisition ID before sending the
                    # first bytes. Losing even its first response is retryable.
                    if not re.fullmatch(r"upload-[a-z0-9_]+", batch):
                        raise HTTPException(status_code=400, detail="Unknown folder upload.")
                    directory = evidence / batch
                    if re.fullmatch(r"upload-[0-9a-f]{32}", batch):
                        with _UPLOAD_PUBLICATION_LOCK:
                            directory.mkdir(parents=True, exist_ok=True)
                    if not directory.is_dir() or directory.is_symlink():
                        raise HTTPException(status_code=400, detail="Unknown folder upload.")
                yield folder, evidence / batch, batch
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    def store_folder_member(identifier, relative, batch, destination, store):
        parts = relative_parts(relative)
        with upload_destination(identifier, batch, destination) as (folder, directory, batch):
            target = store(folder, str(Path(batch, *parts)))
            return {"path": str(target), "root": str(directory / parts[0]), "batch": batch}

    @app.post("/api/cases/{identifier}/upload-folder")
    def upload_folder(
        identifier: str,
        file: UploadFile = File(...),
        relative: str = Form(...),
        batch: str = Form(""),
        destination: str = Query(""),
    ):
        return store_folder_member(
            identifier,
            relative,
            batch,
            destination,
            lambda folder, path: _store_upload(folder, file, relative=path),
        )

    def store_small_members(identifier, form, destination):
        files = form.getlist("files")
        relatives = form.getlist("relatives")
        batch = form.get("batch")
        if not isinstance(batch, str) or not re.fullmatch(r"upload-[0-9a-f]{32}", batch):
            raise HTTPException(status_code=400, detail="Invalid folder upload batch.")
        if not 1 <= len(files) <= 128 or len(files) != len(relatives):
            raise HTTPException(status_code=400, detail="Supply one relative path per file.")
        if (
            any(not isinstance(f, FormUpload) or f.size is None or f.size > 1024**2 for f in files)
            or sum(f.size for f in files) > 4 * 1024**2
        ):
            raise HTTPException(
                status_code=413, detail="Folder batches allow 1 MiB per file and 4 MiB in total."
            )
        if not all(isinstance(value, str) for value in relatives):
            raise HTTPException(status_code=400, detail="Invalid relative path.")
        paths = [Path(*relative_parts(value)) for value in relatives]
        roots = {path.parts[0] for path in paths}
        if len(roots) != 1 or len(set(paths)) != len(paths) or any(len(p.parts) < 2 for p in paths):
            raise HTTPException(status_code=400, detail="Use distinct paths within one folder.")
        with upload_destination(identifier, batch, destination) as (folder, directory, batch):
            evidence_location = _upload_evidence(folder)
            for path, file in zip(paths, files, strict=True):
                _store_upload(
                    folder,
                    file,
                    relative=str(Path(batch) / path),
                    evidence_location=evidence_location,
                )
            return {"batch": batch, "root": str(directory / paths[0].parts[0]), "count": len(files)}

    @app.post("/api/cases/{identifier}/upload-folder-batch")
    async def upload_folder_batch(identifier: str, request: Request, destination: str = Query("")):
        """Bound the whole multipart body, including uploads without Content-Length."""
        if (
            request.headers.get("content-type", "").split(";", 1)[0].lower()
            != "multipart/form-data"
        ):
            raise HTTPException(status_code=415, detail="Expected a multipart folder batch.")

        async def bounded_body():
            received = 0
            try:
                async for chunk in request.stream():
                    received += len(chunk)
                    # 4 MiB of file contents, plus relative paths and multipart headers.
                    if received > 5 * 1024**2:
                        raise MultiPartException("Folder upload batch is too large.")
                    yield chunk
            except ClientDisconnect as exc:
                raise MultiPartException("Folder upload interrupted.") from exc

        try:
            form = await MultiPartParser(
                request.headers, bounded_body(), max_files=128, max_fields=129
            ).parse()
        except (MultiPartException, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        try:
            return await run_in_threadpool(store_small_members, identifier, form, destination)
        finally:
            await form.close()

    @app.post("/api/cases/{identifier}/upload-folder-stream")
    def upload_folder_stream(
        identifier: str,
        request: Request,
        batch: str,
        size: int = Query(ge=0),
        destination: str = Query(""),
    ):
        """Stream a large member directly to case staging, without a multipart spool."""
        try:
            relative = unquote(request.headers.get("x-kogarasu-relative", ""), errors="strict")
        except UnicodeDecodeError as exc:
            raise HTTPException(status_code=400, detail="Invalid relative path.") from exc
        if request.headers.get("content-type") != "application/octet-stream":
            raise HTTPException(status_code=415, detail="Expected a binary folder member.")
        if not re.fullmatch(r"upload-[0-9a-f]{32}", batch):
            raise HTTPException(status_code=400, detail="Invalid folder upload batch.")

        def write(stream):
            received = 0
            chunks = request.stream()
            while True:
                # The sync route owns its case activity and performs blocking disk
                # I/O on one worker. Pull the next chunk only after writing the last.
                chunk = from_thread.run(anext, chunks, None)
                if chunk is None:
                    break
                received += len(chunk)
                if received > size:
                    raise ValueError("Folder member exceeds its declared size.")
                stream.write(chunk)

        try:
            return store_folder_member(
                identifier,
                relative,
                batch,
                destination,
                lambda folder, path: _stage_upload(folder, None, path, size, write),
            )
        except ClientDisconnect as exc:
            raise HTTPException(status_code=400, detail="Folder upload interrupted.") from exc

    @app.post("/api/cases/{identifier}/upload")
    def upload(
        identifier: str,
        organization: str | None = None,
        file: UploadFile = File(...),
        delimiter: str | None = Form(None),
        encoding: str | None = Form(None),
        sheet: str = Form(""),
        destination: str = Query(""),
    ):
        """The browser cannot hand over a server path: the file is sent, stored in
        the case's own evidence folder, then read by the same collection."""
        try:
            with library.case_activity(identifier):
                folder = library.import_storage.folder(identifier, destination, create=True)
                target = _store_upload(folder, file)
                if library._is_workbook(target):
                    return library.import_table(
                        identifier, target, sheet=sheet, destination=destination
                    )
                return library.import_source(
                    identifier,
                    target,
                    tools_root=tools_root,
                    organization=organization,
                    delimiter=delimiter,
                    encoding=encoding,
                    destination=destination,
                )
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/cases/{identifier}/search")
    def search(
        identifier: str,
        text: str = "",
        limit: int = 50,
        index: int | None = None,
        offset: int = 0,
        recorded_path: str | None = None,
    ):
        try:
            return library.search(
                identifier,
                text,
                limit=limit,
                index=index,
                offset=offset,
                recorded_path=recorded_path,
            )
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/cases/{identifier}/search/cached")
    def cached_search(identifier: str, text: str = "", scope: str = "case"):
        """A fast cache probe; a miss can be handled by the cancellable search task."""
        try:
            result = library.cached_search(identifier, text, scope)
            return {"cached": result is not None, "result": result}
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/cases/{identifier}/analyses/{index}/result-source/{row}")
    def result_grid_source(identifier: str, index: int, row: int, recorded_path: str):
        try:
            return library.result_grid_citation(identifier, index, row, recorded_path)
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/cases/{identifier}/hunts")
    def hunts(identifier: str):
        return library.hunts(identifier)

    @app.get("/api/cases/{identifier}/hunts/{name}")
    def hunt(
        identifier: str,
        name: str,
        offset: int = 0,
        ioc: int | None = None,
        groups: list[str] = Query(default=[]),
        group_path: str = "",
    ):
        try:
            path = json.loads(group_path) if group_path else []
            if not isinstance(path, list) or any(
                value is not None and not isinstance(value, str) for value in path
            ):
                raise ValueError("Invalid IOC grouping path.")
            return library.hunt(identifier, name, offset=offset, ioc=ioc, groups=groups, path=path)
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/cases/{identifier}/hunts/{name}/export")
    def hunt_export(identifier: str, name: str, summary: bool = False):
        """The hunt's details or summary as a CSV the desktop's export writes, receipt in the headers."""
        try:
            target, receipt = library.hunt_export(identifier, name, summary=summary)
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=_english(exc)) from exc
        headers = {f"X-Fireblade-{key}": str(value) for key, value in receipt.items()}
        return TemporaryDownloadResponse(
            target,
            media_type="text/csv",
            filename=target.name,
            headers=headers,
            cleanup_parent=True,
            on_cleanup=library.release_download,
        )

    @app.get("/api/cases/{identifier}/hunts/{name}/hits/{hit_id}/source")
    def hunt_hit_source(identifier: str, name: str, hit_id: int):
        try:
            return library.hunt_hit_source(identifier, name, hit_id)
        except (ServiceError, ValueError, OSError, KeyError, TypeError) as exc:
            raise HTTPException(status_code=404, detail=_english(exc)) from exc

    @app.post("/api/cases/{identifier}/ioc-stop")
    def ioc_stop(identifier: str):
        return library.ioc_stop(identifier)

    @app.post("/api/cases/{identifier}/graph/nodes")
    def add_graph_node(identifier: str, payload: dict):
        """A free node: a machine or a step the findings do not carry."""
        label = (payload or {}).get("label")
        try:
            return library.add_graph_node(
                identifier,
                label,
                tags=(payload or {}).get("tags") or [],
                kind=(payload or {}).get("kind") or "custom",
            )
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/cases/{identifier}/graph")
    def graph(identifier: str, navigator: bool = False):
        try:
            return library.graph(identifier, navigator=navigator)
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/cases/{identifier}/detect")
    def detect(identifier: str, payload: dict):
        try:
            return library.detect(identifier, (payload or {}).get("min_level", "low"))
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/cases/{identifier}/analyses/{index}/filter-text")
    def filter_text(identifier: str, index: int, payload: dict):
        """The desktop's "Text expression…": the text becomes the same condition tree."""
        try:
            return library.filter_text(identifier, index, str((payload or {}).get("text") or ""))
        except (ServiceError, ValueError, TypeError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=_english(exc)) from exc

    @app.post("/api/cases/{identifier}/analyses/{index}/cellnotes")
    def cell_notes(identifier: str, index: int, payload: dict):
        rows = (payload or {}).get("row_ids") or []
        try:
            return library.cell_notes(
                identifier, index, [_whole(value, "row id") for value in rows]
            )
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/cases/{identifier}/analyses/{index}/cellnote")
    def cell_note(identifier: str, index: int, payload: dict):
        try:
            row_id = _whole((payload or {}).get("row_id"), "row id")
            column = _whole((payload or {}).get("column"), "column")
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="row_id and column are required.") from exc
        try:
            return library.cell_note(
                identifier,
                index,
                row_id,
                column,
                (payload or {}).get("note", ""),
                recorded_path=(payload or {}).get("recorded_path"),
            )
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/cases/{identifier}/analyses/{index}/display")
    def display(identifier: str, index: int):
        return library.display(identifier, index)

    @app.post("/api/cases/{identifier}/analyses/{index}/display")
    def save_display(identifier: str, index: int, payload: dict):
        try:
            return library.save_display(identifier, index, payload or {})
        except (ServiceError, ValueError, OSError, KeyError, TypeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/cases/{identifier}/analyses/{index}/filter-history")
    def filter_history(identifier: str, index: int, recorded_path: str):
        return library.filter_history(identifier, index, recorded_path)

    @app.post("/api/cases/{identifier}/analyses/{index}/filter-history")
    def remember_filter(identifier: str, index: int, recorded_path: str, payload: dict):
        try:
            return library.remember_filter(identifier, index, recorded_path, payload)
        except (ValueError, KeyError, TypeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.delete("/api/cases/{identifier}/analyses/{index}/filter-history")
    def remove_filter_history(
        identifier: str,
        index: int,
        recorded_path: str,
        filter_id: str | None = Query(default=None, pattern=r"^[a-f0-9]{64}$"),
    ):
        return library.remove_filter_history(identifier, index, recorded_path, filter_id)

    @app.get("/api/cases/{identifier}/analyses/{index}/views")
    def views(identifier: str, index: int):
        return library.views(identifier, index)

    @app.post("/api/cases/{identifier}/analyses/{index}/views")
    def save_view(identifier: str, index: int, payload: dict):
        try:
            return library.save_view(
                identifier,
                index,
                (payload or {}).get("name", ""),
                (payload or {}).get("view") or {},
            )
        except (ServiceError, ValueError, OSError, KeyError, TypeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/cases/{identifier}/analyses/{index}/views/{name}")
    def view(identifier: str, index: int, name: str, recorded_path: str | None = None):
        try:
            return library.view(identifier, index, name, recorded_path=recorded_path)
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/cases/{identifier}/analyses/{index}/rules")
    def rules(identifier: str, index: int, resolve: bool = True):
        return library.rules(identifier, index, resolve=resolve)

    @app.post("/api/cases/{identifier}/analyses/{index}/rules")
    def save_rules(identifier: str, index: int, payload: dict):
        try:
            return library.save_rules(
                identifier,
                index,
                (payload or {}).get("rules", []),
                recorded_path=(payload or {}).get("recorded_path"),
            )
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/cases/{identifier}/analyses/{index}/pivot")
    def pivot(identifier: str, index: int, payload: dict):
        try:
            row_id = _whole((payload or {}).get("row_id"), "row id")
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="row_id is required.") from exc
        try:
            return library.pivot(
                identifier, index, row_id, recorded_path=(payload or {}).get("recorded_path")
            )
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/cases/{identifier}/analyses/{index}/derived")
    def derived_columns(identifier: str, index: int):
        return library.derived_columns(identifier, index)

    @app.post("/api/cases/{identifier}/analyses/{index}/derived")
    def add_derived(identifier: str, index: int, payload: dict):
        try:
            return library.add_derived(identifier, index, payload or {})
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/derived-options")
    def derived_options():
        return library.derived_options()

    @app.post("/api/cases/{identifier}/reorganize")
    def reorganize(identifier: str, payload: dict):
        try:
            return library.reorganize(identifier, str((payload or {}).get("mode") or ""))
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=_english(exc)) from exc

    @app.get("/api/cases/{identifier}/analyses/{index}/merged-sources")
    def merged_sources(identifier: str, index: int):
        try:
            return library.merged_sources(identifier, index)
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=_english(exc)) from exc

    @app.get("/api/cases/{identifier}/imports")
    def imports(identifier: str, reader_details: bool = False, inventory: bool = False):
        try:
            return library.imports(identifier, reader_details=reader_details, inventory=inventory)
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/cases/{identifier}/import-directory-tree")
    def import_directory_tree(identifier: str, payload: dict):
        try:
            return library.import_directory_tree(identifier, payload.get("collections"))
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=_english(exc)) from exc

    @app.get("/api/plugins")
    def plugins():
        """The presentation plugins this instance loads, with their errors."""
        try:
            return library.plugins()
        except (OSError, ValueError) as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @app.post("/api/plugins")
    def install_plugin(payload: dict):
        """Install a presentation plugin: declared columns and types, no values."""
        plugin = (payload or {}).get("plugin", payload)
        try:
            return library.install_plugin(plugin)
        except (ServiceError, ValueError, TypeError, OSError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/cases/{identifier}/analyses/{index}/profiles")
    def create_profile(identifier: str, index: int, payload: dict):
        """Turn the columns of an open analysis into a named presentation profile."""
        name = (payload or {}).get("name")
        if not name:
            raise HTTPException(status_code=400, detail="A 'name' field is required.")
        try:
            return library.create_profile(identifier, index, name)
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/profiles")
    def profiles():
        """The declared import profiles: read-only, the same list the desktop edits."""
        return library.profiles()

    @app.get("/api/cases/{identifier}/actions/export")
    def export_actions(identifier: str):
        try:
            text = library.actions_csv(identifier)
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        name = f"fireblade-{identifier[:8]}-actions.csv"
        return Response(
            content=text,
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="{name}"'},
        )

    @app.get("/api/cases/{identifier}/workspace")
    def workspace(identifier: str, actions_only: bool = False):
        try:
            return library.workspace(identifier, actions_only=actions_only)
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/cases/{identifier}/checklist")
    def case_checklist(identifier: str):
        from fireblade.core.artifact_checklist import checklist
        from fireblade.core.case_workspace import load
        from fireblade.web.checklist_families import inventory

        try:
            data = load(library.library.folder(identifier))
            families, _, notes = inventory(library, identifier, data)
            return {
                "checklist": checklist(data),
                "families": sorted(
                    families.values(), key=lambda family: family["label"].casefold()
                ),
                "notes": notes,
            }
        except (FileNotFoundError, KeyError) as exc:
            raise HTTPException(404, "Case not found.") from exc
        except (ValueError, OSError) as exc:
            raise HTTPException(400, _english(exc)) from exc

    @app.get("/api/cases/{identifier}/checklist/{item}/tagged")
    def tagged_artifact_rows(
        identifier: str,
        item: str,
        offset: int = Query(0, ge=0),
        limit: int = Query(50, ge=1, le=200),
    ):
        from fireblade.web.checklist_families import inventory, tagged_page

        try:
            families, tags, _ = inventory(library, identifier)
            return tagged_page(families[item], tags, offset, limit)
        except (FileNotFoundError, KeyError) as exc:
            raise HTTPException(404, "Case or artifact family not found.") from exc
        except (ValueError, OSError) as exc:
            raise HTTPException(400, _english(exc)) from exc

    @app.patch("/api/cases/{identifier}/checklist/{item}")
    def update_artifact_review(identifier: str, item: str, payload: dict):
        from fireblade.core import artifact_checklist

        try:
            with library.library.lock(identifier):
                from fireblade.web.checklist_families import inventory

                families, _, _ = inventory(library, identifier)
                return artifact_checklist.update(
                    library.library.folder(identifier), item, payload, families.get(item)
                )
        except (FileNotFoundError, KeyError) as exc:
            raise HTTPException(404, "Case or artifact check not found.") from exc
        except artifact_checklist.ReviewConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        except (ValueError, OSError) as exc:
            raise HTTPException(400, _english(exc)) from exc

    @app.patch("/api/cases/{identifier}/entities/{entity_id}")
    def edit_entity(identifier: str, entity_id: str, payload: dict):
        """Change a machine or an account."""
        try:
            return library.edit_entity(identifier, entity_id, payload or {})
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.delete("/api/cases/{identifier}/entities/{entity_id}")
    def remove_entity(identifier: str, entity_id: str):
        try:
            return library.remove_entity(identifier, entity_id)
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.delete("/api/cases/{identifier}/actions/{action_id}")
    def remove_action(identifier: str, action_id: str):
        try:
            return library.remove_action(identifier, action_id)
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/cases/{identifier}/closed")
    def closed_analyses(identifier: str):
        """The analyses closed and kept: the tree lists them, and they open again."""
        try:
            return library.closed_analyses(identifier)
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/cases/{identifier}/closed/{position}/reopen")
    def reopen_analysis(identifier: str, position: int, payload: dict | None = None):
        try:
            if payload and (
                payload.keys() != {"recorded_path"} or not isinstance(payload["recorded_path"], str)
            ):
                raise ValueError("Invalid source identity.")
            return library.reopen_analysis(
                identifier, position, payload.get("recorded_path") if payload else None
            )
        except ServiceError as exc:
            raise HTTPException(status_code=409 if payload else 400, detail=str(exc)) from exc
        except (ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/cases/{identifier}/entities")
    def add_entity(identifier: str, payload: dict):
        """Declare a machine or an account: the graph and the report read them."""
        try:
            return library.add_entity(identifier, payload)
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/cases/{identifier}/iocs")
    def add_indicators(identifier: str, payload: dict):
        """Track one indicator, or a pasted list, in the case."""
        values = (payload or {}).get("values") or (payload or {}).get("value") or ""
        try:
            return library.add_indicator(
                identifier,
                values,
                source=(payload or {}).get("source") or "",
                label=(payload or {}).get("label") or "",
                status=(payload or {}).get("status") or "new",
                tags=(payload or {}).get("tags") or [],
            )
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.patch("/api/cases/{identifier}/iocs/{ioc_id}")
    def update_indicator_status(identifier: str, ioc_id: str, payload: dict):
        try:
            return library.update_indicator_status(identifier, ioc_id, payload["status"])
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=_english(exc)) from exc

    @app.delete("/api/cases/{identifier}/iocs/{ioc_id}")
    def remove_indicator(identifier: str, ioc_id: str):
        try:
            return library.remove_indicator(identifier, ioc_id)
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/cases/{identifier}/actions")
    def add_action(identifier: str, payload: dict):
        try:
            return library.add_action(identifier, payload or {})
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.patch("/api/cases/{identifier}/actions/{action_id}")
    def update_action(identifier: str, action_id: str, payload: dict):
        try:
            return library.update_action(identifier, action_id, payload or {})
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/cases/{identifier}/archive")
    def archive_case(identifier: str):
        require_case_library()
        try:
            return library.archive_case(identifier)
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            # The core writes its refusals in French; the window is English.
            raise HTTPException(status_code=400, detail=_english(exc)) from exc

    @app.post("/api/cases/{identifier}/restore")
    def restore_case(identifier: str):
        require_case_library()
        try:
            return library.restore_case(identifier)
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=_english(exc)) from exc

    @app.get("/api/settings")
    def settings():
        try:
            return library.settings()
        except (OSError, ValueError) as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @app.post("/api/cases/{identifier}/package")
    def export_package(identifier: str, payload: dict | None = None):
        try:
            return library.export_package(
                identifier, bool((payload or {}).get("include_sources", True))
            )
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=_english(exc)) from exc

    @app.get("/api/cases/{identifier}/package/download")
    def package_file(identifier: str):
        try:
            path = library.package_file(identifier)
        except ServiceError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        # saved under the case's name, which is what an analyst looks for; the file on the
        # server keeps its id, so two cases of one name never overwrite each other
        try:
            name = str(library.case(identifier).get("name") or "")
        except (ServiceError, ValueError, OSError, KeyError):
            name = ""
        stem = re.sub(r"[^\w.-]+", "-", name, flags=re.UNICODE).strip("-.")[:60]
        return FileResponse(
            path, media_type="application/zip", filename=f"{stem}.fireblade" if stem else path.name
        )

    @app.post("/api/cases/import-package")
    def import_package(file: UploadFile = File(...)):
        require_case_library()
        name = Path(file.filename or "case.fireblade").name
        if not name.endswith(".fireblade"):
            raise HTTPException(
                status_code=400, detail="A case package carries the .fireblade extension."
            )
        try:
            with tempfile.TemporaryDirectory(prefix="fireblade-import-") as staging:
                target = Path(staging) / name
                with target.open("wb") as stream:
                    while chunk := file.file.read(1024 * 1024):
                        stream.write(chunk)
                return library.import_package(target)
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=_english(exc)) from exc

    @app.post("/api/cases/{identifier}/report")
    def report(identifier: str, payload: dict):
        payload = payload or {}
        try:
            return library.report(
                identifier,
                payload.get("title") or "Kogarasu report",
                payload.get("description", ""),
                bookmarks_only=bool(payload.get("bookmarks_only", True)),
                limit=_whole(payload.get("limit", 2000), "report limit"),
                respect_filters=payload.get("respect_filters", True) is not False,
                selected=payload.get("selected") or None,
                timeline=payload.get("timeline") or None,
                live=payload.get("live") or None,
            )
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/cases/{identifier}/findings")
    def findings(identifier: str):
        """The detection's findings, grouped by rule and host, as the desktop groups them."""
        try:
            return library.findings_view(identifier)
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/cases/{identifier}/client")
    def client_info(identifier: str):
        try:
            return library.client_info(identifier)
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=_english(exc)) from exc

    @app.put("/api/cases/{identifier}/client")
    def set_client_info(identifier: str, payload: dict):
        """The desktop's "Client and mission": who the case is for, and the engagement."""
        try:
            return library.set_client_info(
                identifier,
                (payload or {}).get("client") or {},
                (payload or {}).get("engagement") or {},
            )
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=_english(exc)) from exc

    @app.post("/api/cases/{identifier}/client-report")
    def client_report(identifier: str, payload: dict):
        """Generate the client's investigation report or export its reviewed preview."""
        payload = payload or {}
        try:
            return library.client_report(
                identifier,
                title=payload.get("title") or "",
                description=payload.get("description") or "",
                analyst=payload.get("analyst") or "",
                include_findings=payload.get("findings") is True,
                include_coverage=bool(payload.get("coverage")),
                pdf=bool(payload.get("pdf")),
                preview=bool(payload.get("preview")),
                preview_token=payload.get("preview_token") or "",
                language=payload.get("language", "en"),
                format=payload.get("format", ""),
                redactions=payload.get("redactions"),
                template_token=payload.get("template_token") or "",
            )
        except (ServiceError, ValueError, OSError, KeyError, TypeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/cases/{identifier}/reports/{name}")
    def report_file(identifier: str, name: str):
        try:
            path = library.report_file(identifier, name)
        except ServiceError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return FileResponse(path, filename=name)

    @app.post("/api/cases/{identifier}/analyses/{index}/rows/{row_id}/context")
    def alert_context(
        identifier: str, index: int, row_id: int, minutes: int = 5, recorded_path: str | None = None
    ):
        """The EVTX events around an alert, as a new analysis of the case."""
        try:
            return library.alert_context(
                identifier, index, row_id, minutes=minutes, recorded_path=recorded_path
            )
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/cases/{identifier}/analyses/{index}/rows/{row_id}/source")
    def alert_source_event(
        identifier: str, index: int, row_id: int, recorded_path: str | None = None
    ):
        """Which analysis holds the event an alert came from, and how to filter on it."""
        try:
            return library.alert_source_event(
                identifier, index, row_id, recorded_path=recorded_path
            )
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/cases/{identifier}/analyses/{index}/rows/{row_id}/alert-evidence")
    def alert_evidence(identifier: str, index: int, row_id: int, recorded_path: str | None = None):
        try:
            return library.alert_evidence(identifier, index, row_id, recorded_path=recorded_path)
        except (ServiceError, ValueError, OSError, KeyError, TypeError) as exc:
            raise HTTPException(status_code=400, detail=_english(exc)) from exc

    @app.post("/api/cases/{identifier}/analyses/{index}/bookmark-finding")
    def bookmark_finding(identifier: str, index: int, payload: dict):
        """Mark every alert of a finding in one gesture."""
        finding = (payload or {}).get("finding")
        if not isinstance(finding, dict):
            raise HTTPException(status_code=400, detail="A 'finding' object is required.")
        try:
            return library.bookmark_finding(
                identifier, index, finding, note=(payload or {}).get("note") or None
            )
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/cases/{identifier}/analyses/{index}/finding-scope")
    def finding_scope(identifier: str, index: int, payload: dict):
        try:
            return library.finding_scope(
                identifier, index, payload.get("key"), recorded_path=payload.get("recorded_path")
            )
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/cases/{identifier}/analyses/{index}/timeline")
    def analysis_timeline(
        identifier: str,
        index: int,
        recorded_path: str = Query(min_length=1),
        bins: int = Query(48, ge=1, le=120),
        start: int | None = None,
        end: int | None = None,
        offset: int = Query(0, ge=0),
        rows_only: bool = False,
    ):
        try:
            return library.timeline(
                identifier,
                analysis_scope=(index, recorded_path),
                bins=bins,
                start=start,
                end=end,
                offset=offset,
                rows_only=rows_only,
                include_undated=not rows_only and start is None and end is None,
            )
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/cases/{identifier}/timeline/range")
    def timeline_range(identifier: str, start: str, end: str):
        from fireblade.core.timestamps import range_bound

        try:
            zone = library.library.read(identifier)["display_timezone"]
            lower = range_bound(start, zone)
            upper = range_bound(end, zone, end=True)
            if lower > upper:
                raise HTTPException(
                    status_code=400,
                    detail="Those dates do not make a duration: the start is after the end.",
                )
            return {"start": str(lower), "end": str(upper)}
        except (ValueError, KeyError, OSError, OverflowError) as exc:
            raise HTTPException(
                status_code=400, detail="Choose a valid ISO date or date and time."
            ) from exc

    @app.put("/api/cases/{identifier}/timeline/clock")
    def set_source_clock(identifier: str, payload: dict):
        try:
            return library.set_source_clock(identifier, payload)
        except (ValueError, KeyError, OSError, ServiceError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/cases/{identifier}/timeline/row/{index}/{row_id}")
    def timeline_source_row(
        identifier: str, index: int, row_id: int, recorded_path: str | None = None
    ):
        """The row behind one timeline entry, as its own analysis holds it."""
        try:
            return library.timeline_source_row(
                identifier, index, row_id, recorded_path=recorded_path
            )
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/cases/{identifier}/timeline/export")
    def timeline_export(
        identifier: str,
        start: int | None = None,
        end: int | None = None,
        text: str = "",
        kind: str = "text",
        exact: bool = False,
        bookmarks: bool = False,
        dates: str = "",
        include_undated: bool = False,
        respect_filters: bool = False,
        live: str = "",
        sources: str | None = None,
        groups: list[str] = Query(default=[]),
        group_path: str = "",
        column_filters: str = "",
        sort: str = "date",
        descending: bool = False,
    ):
        """The timeline as a verified CSV: the receipt rides in the headers."""
        options = None
        if dates:
            try:
                options = json.loads(dates)
            except ValueError as exc:
                raise HTTPException(
                    status_code=400, detail="'dates' must be a JSON object."
                ) from exc
        try:
            target, receipt = library.timeline_export(
                identifier,
                start=start,
                end=end,
                text=text,
                kind=kind,
                exact=exact,
                bookmarks=bookmarks,
                dates=options,
                include_undated=include_undated,
                respect_filters=respect_filters,
                live=_json_object(live),
                sources=_id_list(sources),
                groups=groups,
                group_path=json.loads(group_path) if group_path else [],
                column_filters=_json_object(column_filters, "column_filters"),
                sort=sort,
                descending=descending,
                return_path=True,
            )
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        headers = {
            "Content-Disposition": 'attachment; filename="timeline.csv"',
            "X-Fireblade-Written": str(receipt.get("written", "")),
            "X-Fireblade-Expected": str(receipt.get("expected", "")),
            "X-Fireblade-Sha256": str(receipt.get("sha256", "")),
        }
        return TemporaryDownloadResponse(
            target,
            media_type="text/csv",
            filename="timeline.csv",
            headers=headers,
            cleanup_parent=True,
            on_cleanup=library.release_download,
        )

    @app.get("/api/cases/{identifier}/analyses/{index}/profile")
    def profile_for(identifier: str, index: int, recorded_path: str | None = None):
        try:
            return library.profiles_for(identifier, index, recorded_path=recorded_path)
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/cases/{identifier}/analyses/{index}/profile")
    def apply_profile(identifier: str, index: int, payload: dict | None = None):
        try:
            return library.apply_profile(
                identifier, index, recorded_path=(payload or {}).get("recorded_path")
            )
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/cases/{identifier}/save")
    def save_case(identifier: str, payload: dict | None = None):
        try:
            body = payload or {}
            display = body.get("display")
            index = _whole(body.get("analysis"), "analysis") if display is not None else None
            if display is not None and not isinstance(display, dict):
                raise ValueError("Display must be an object.")
            return library.save_case(identifier, index, display)
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/cases/{identifier}/analyses/reorder")
    def reorder_analyses(identifier: str, payload: dict):
        try:
            return library.reorder_analyses(
                identifier,
                (payload or {}).get("order") or [],
                expected_paths=(payload or {}).get("expected_paths"),
            )
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/import-capacity")
    def import_capacity():
        return library.import_capacity()

    @app.get("/api/cases/{identifier}/import-destinations")
    def import_destinations(identifier: str):
        try:
            library.library.read(identifier)
            return library.import_storage.options(identifier)
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/cases/{identifier}/import-space")
    def import_space(identifier: str, payload: dict):
        try:
            return library.import_space(
                identifier,
                kind=payload.get("kind"),
                source=payload.get("source"),
                size=payload.get("size"),
                files=payload.get("files"),
                destination=payload.get("destination", ""),
            )
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/cases/{identifier}/import-jobs")
    def start_import_job(
        identifier: str,
        organization: str | None = Form(None),
        delimiter: str | None = Form(None),
        encoding: str | None = Form(None),
        sheet: str = Form(""),
        source: str = Form(""),
        sources: list[str] = Form([]),
        parsing_threads: str | None = Form(None),
        file: UploadFile | None = File(None),
        destination: str = Form(""),
    ):
        """Start an import in the background; the caller polls it and can stop it.

        `sources` is the files of one selection, read together as one collection."""
        try:
            with library.case_activity(identifier):
                workers = (
                    _whole(parsing_threads, "import threads")
                    if parsing_threads is not None
                    else None
                )
                if file is not None:
                    if workers is not None:
                        raise ValueError("An import thread override is available for folders only.")
                    folder = library.import_storage.folder(identifier, destination, create=True)
                    target = _store_upload(folder, file)
                elif sources:
                    target = sources
                elif source:
                    target = source
                else:
                    raise HTTPException(status_code=400, detail="A file or a 'source' is required.")
                return library.start_import_job(
                    identifier,
                    target,
                    organization=organization,
                    delimiter=delimiter,
                    encoding=encoding,
                    sheet=sheet,
                    parsing_threads=workers,
                    destination=destination,
                )
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/cases/{identifier}/import-jobs/{name}/resume")
    def resume_import_job(identifier: str, name: str):
        try:
            return library.resume_import_job(identifier, name)
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/cases/{identifier}/disk-jobs")
    def start_disk_job(identifier: str, payload: dict):
        """Analyse a mounted volume or a disk image; the caller polls the same job API."""
        source = str(payload.get("source") or "")
        image_id = str(payload.get("image_id") or "")
        if not source and not image_id:
            raise HTTPException(status_code=400, detail="A 'source' or 'image_id' is required.")
        try:
            return library.start_disk_job(
                identifier,
                source,
                str(payload.get("kind") or ("image" if image_id else "mounted")),
                parsing_threads=payload.get("parsing_threads"),
                image_id=image_id,
                recovery_key=payload.get("recovery_key"),
            )
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/cases/{identifier}/tasks")
    def start_task(identifier: str, payload: dict | None = None):
        """Run a long command in the background; the window polls its percentage."""
        body = payload or {}
        kind = str(body.get("kind") or "")
        try:
            return library.start_task(identifier, kind, body.get("params") or {})
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=_english(exc)) from exc

    @app.get("/api/tasks/{job}")
    def read_task(job: str):
        try:
            return library.task(job)
        except ServiceError as exc:
            raise HTTPException(status_code=404, detail=_english(exc)) from exc

    @app.get("/api/tasks/{job}/preview")
    def layout_preview(job: str, response: Response):
        response.headers["Cache-Control"] = "no-store"
        try:
            return library.layout_preview(job)
        except ServiceError as exc:
            raise HTTPException(status_code=404, detail=_english(exc)) from exc

    @app.post("/api/tasks/{job}/cancel")
    def cancel_task(job: str):
        try:
            return library.cancel_task(job)
        except ServiceError as exc:
            raise HTTPException(status_code=404, detail=_english(exc)) from exc

    @app.get("/api/import-jobs/{job}")
    def import_job(job: str):
        try:
            return library.import_job(job)
        except (ServiceError, ValueError, KeyError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/import-jobs/{job}/preview")
    def import_preview(job: str):
        try:
            return library.import_preview(job)
        except ServiceError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/import-jobs/{job}/cancel")
    def cancel_import_job(job: str):
        try:
            return library.cancel_import_job(job)
        except (ServiceError, ValueError, KeyError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/import-jobs/{job}/password")
    def unlock_import_archive(job: str, payload: dict):
        if payload.get("cancel") is True:
            try:
                result = library.cancel_import_job(job, password_request=payload.get("id") or "")
            except ServiceError as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc
            if not result["cancelled"]:
                raise HTTPException(status_code=409, detail="This password request has ended.")
            return result
        if payload.get("skip") is True:
            if not library.skip_archive_password(job, payload.get("id")):
                raise HTTPException(status_code=409, detail="This credential request has ended.")
            return {"accepted": True, "skipped": True}
        password = payload.get("password")
        identity = None
        if payload.get("identity") is not None:
            encoded = payload.get("identity")
            if not isinstance(encoded, str) or len(encoded) > 1_398_104:
                raise HTTPException(status_code=400, detail="Private identity file exceeds 1 MiB.")
            try:
                identity = base64.b64decode(encoded, validate=True)
            except (ValueError, binascii.Error):
                raise HTTPException(
                    status_code=400, detail="Invalid private identity file."
                ) from None
            if not identity or len(identity) > 1024 * 1024:
                raise HTTPException(
                    status_code=400,
                    detail="Private identity file must be between 1 byte and 1 MiB.",
                )
        if (
            not isinstance(password, str)
            or (not password and identity is None)
            or len(password.encode("utf-8")) > 4096
        ):
            raise HTTPException(
                status_code=400,
                detail="Enter an archive password (at most 4096 UTF-8 bytes) or the requested private identity.",
            )
        if not library.submit_archive_password(
            job, payload.get("id"), password, payload.get("profile"), identity
        ):
            raise HTTPException(
                status_code=409, detail="This credential request has ended or is invalid."
            )
        return {"accepted": True}

    @app.post("/api/cases/{identifier}/reports/{name}/pdf")
    def report_pdf(identifier: str, name: str, payload: dict | None = Body(default=None)):
        try:
            return library.report_pdf(
                identifier, name, template_token=(payload or {}).get("template_token") or ""
            )
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/cases/{identifier}/unread")
    def unread_files(identifier: str):
        """The files whose read did not complete, and the readers that can try again."""
        try:
            return library.unread_files(identifier)
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/cases/{identifier}/collection-files")
    def collection_files(identifier: str, collection: str = ""):
        """The bilan, file by file: status, reason, hash, and whether it was set aside."""
        try:
            return library.collection_files(identifier, collection=collection)
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/cases/{identifier}/collection-members")
    def collection_members(
        identifier: str,
        collection: str,
        path: str,
        offset: int = 0,
        limit: int = 200,
        search: str = "",
        unread: bool = False,
    ):
        try:
            return library.collection_members(
                identifier,
                collection,
                path,
                offset=offset,
                limit=limit,
                search=search,
                unread=unread,
            )
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/cases/{identifier}/collection-files/aside")
    def set_aside_file(identifier: str, payload: dict):
        """Park a file out of the counts without losing it, or bring it back."""
        payload = payload or {}
        for field in ("collection", "path"):
            if not payload.get(field):
                raise HTTPException(status_code=400, detail=f"A '{field}' field is required.")
        try:
            return library.set_aside_file(
                identifier,
                payload["collection"],
                payload["path"],
                bool(payload.get("ignored", True)),
            )
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/cases/{identifier}/collection-files/remove")
    def remove_collection_file(identifier: str, payload: dict):
        """Delete a collected file, after proving its hash is still the collected one."""
        payload = payload or {}
        for field in ("collection", "path"):
            if not payload.get(field):
                raise HTTPException(status_code=400, detail=f"A '{field}' field is required.")
        if type(payload.get("retire_analyses", False)) is not bool:
            raise HTTPException(status_code=400, detail="Invalid analysis removal choice.")
        try:
            return library.remove_collection_file(
                identifier,
                payload["collection"],
                payload["path"],
                retire_analyses=payload.get("retire_analyses", False),
            )
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/cases/{identifier}/collections/{collection_name}/retry")
    def retry_file(identifier: str, collection_name: str, payload: dict):
        try:
            return library.retry_file(
                identifier,
                collection_name,
                str((payload or {}).get("path") or ""),
                str((payload or {}).get("reader") or "text"),
                encoding=(payload or {}).get("encoding") or None,
            )
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/cases/{identifier}/history")
    def history(identifier: str):
        try:
            return library.history(identifier)
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/cases/{identifier}/history/{name}")
    def history_file(identifier: str, name: str):
        try:
            return library.history_file(identifier, name)
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/cases/{identifier}/history/{name}/restore")
    def restore_history(identifier: str, name: str):
        try:
            return library.restore_history(identifier, name)
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/date-ranges")
    def date_ranges():
        """Today, Yesterday, ThisWeek… as the core defines them."""
        return library.date_ranges()

    @app.get("/api/preferences")
    def preferences():
        return library.preferences()

    @app.put("/api/preferences")
    def set_preferences(payload: dict):
        try:
            return library.set_preferences(payload or {})
        except (ServiceError, ValueError, OSError) as exc:
            raise HTTPException(status_code=400, detail=_english(exc)) from exc

    @app.get("/api/coverage-plan")
    def coverage_plan():
        """The families each expected profile lists: the plan the analyst can adjust."""
        from fireblade.core import coverage as coverage_core

        return {
            "profiles": {name: list(items) for name, items in coverage_core.EXPECTED.items()},
            "families": list(
                dict.fromkeys(
                    [
                        *coverage_core.EXPECTED["windows"],
                        *coverage_core.EXPECTED["linux"],
                        *coverage_core.EXPECTED["linux_logs"],
                    ]
                )
            ),
        }

    @app.get("/api/cases/{identifier}/coverage")
    def coverage_read(identifier: str, run: bool = False):
        """Read the last saved check; running a check requires an explicit write request."""
        if run:
            raise HTTPException(status_code=405, detail="Run a new coverage check with POST.")
        try:
            return library.coverage_report(identifier, missing_ok=True)
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/cases/{identifier}/coverage")
    def coverage(
        identifier: str,
        expected: str = "observed",
        verify_hashes: bool = False,
        deep_checks: bool = True,
        tools: list[str] | None = Query(default=None),
        payload: dict | None = Body(default=None),
    ):
        """Run the coverage audit and save its report with the case."""
        try:
            body = payload or {}
            return library.coverage(
                identifier,
                expected=body.get("expected", expected),
                expected_tools=body.get("tools", tools),
                verify_hashes=body.get("verify_hashes", verify_hashes),
                deep_checks=body.get("deep_checks", deep_checks),
            )
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/cases/{identifier}/coverage/export")
    def coverage_export(identifier: str, csv: bool = False, created: str | None = None):
        try:
            data = library.coverage_export(identifier, as_csv=csv, created=created)
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        name = "coverage.csv" if csv else "coverage.json"
        return Response(
            content=data,
            media_type="text/csv" if csv else "application/json",
            headers={"Content-Disposition": f'attachment; filename="{name}"'},
        )

    @app.get("/api/global-rules")
    def global_rules(identifier: str = "", index: int = -1):
        """The colour rules shared by every analysis of this instance."""
        try:
            return library.global_rules(identifier or None, index if index >= 0 else None)
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.put("/api/global-rules")
    def save_global_rules(payload: dict):
        try:
            return library.save_global_rules(
                (payload or {}).get("rules") or [], (payload or {}).get("headers")
            )
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/global-rules/enabled")
    def set_global_rules_enabled(payload: dict):
        return library.set_global_rules_enabled(bool((payload or {}).get("enabled", True)))

    @app.get("/api/global-rules/file")
    def global_rules_file():
        """The file the desktop imports: same format, same rules."""
        try:
            data = library.global_rules_file()
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return Response(
            content=data,
            media_type="application/json",
            headers={"Content-Disposition": 'attachment; filename="global-rules.json"'},
        )

    @app.post("/api/global-rules/import")
    def import_global_rules(file: UploadFile = File(...)):
        from fireblade.core.rule_store import MAX_BYTES

        try:
            return library.import_global_rules(file.file.read(MAX_BYTES + 1))
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/rules")
    def detection_rules(changed: bool = False):
        """The Hayabusa detection rules this instance would load."""
        try:
            return library.rules_inventory(changed_only=changed)
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/rules", status_code=201)
    def create_rule(payload: dict):
        try:
            return library.create_detection_rule(payload.get("name", ""), payload.get("text", ""))
        except (ValueError, OSError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/rules/{name}")
    def rule_text(name: str):
        try:
            return library.rule_text(name)
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.put("/api/rules/{name}")
    def save_rule(name: str, payload: dict):
        try:
            return library.save_rule(name, (payload or {}).get("text", ""))
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/rules/{name}/reset")
    def reset_rule(name: str):
        try:
            return library.reset_rule(name)
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/rules/{name}/enabled")
    def set_rule_enabled(name: str, payload: dict):
        try:
            return library.set_rule_enabled(name, bool((payload or {}).get("enabled", True)))
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/cases/{identifier}/detection/{collection}/sources")
    def detection_sources(identifier: str, collection: str):
        """The alert CSV a detection run wrote."""
        try:
            path = library.detection_sources(identifier, collection)
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return FileResponse(path, media_type="text/csv", filename=path.name)

    def _ioc_options(payload: dict) -> dict:
        payload = payload or {}
        return {
            "all_analyses": bool(payload.get("all")),
            "respect_filters": bool(payload.get("filters")),
            "include_subdomains": payload.get("subdomains", True) is not False,
            "declared_format": (payload.get("format") or None),
            "live": payload.get("live") or None,
            "recorded_path": payload.get("recorded_path"),
            **({"limit": int(payload["limit"])} if payload.get("limit") else {}),
        }

    @app.post("/api/cases/{identifier}/analyses/{index}/ioc")
    def ioc(identifier: str, index: int, payload: dict):
        text = (payload or {}).get("text", "")
        try:
            return library.ioc_scan(identifier, index, text, **_ioc_options(payload))
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/cases/{identifier}/ioc-scan")
    def ioc_scan(identifier: str, payload: dict):
        """A hunt over one analysis or over every analysis of the case."""
        text = (payload or {}).get("text", "")
        try:
            return library.ioc_scan(
                identifier, (payload or {}).get("index"), text, **_ioc_options(payload)
            )
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/cases/{identifier}/ioc-list")
    def ioc_list(identifier: str, file: UploadFile = File(...)):
        """The desktop's "Import TXT / CSV / TSV": the list is read and put in the box, nothing is hunted yet."""
        raw = file.file.read(8 * 1024 * 1024 + 1)
        if len(raw) > 8 * 1024 * 1024:
            raise HTTPException(status_code=400, detail="Indicator lists are limited to 8 MiB.")
        text = None
        for encoding in ("utf-8-sig", "cp1252", "latin-1"):
            try:
                text = raw.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        if text is None:
            raise HTTPException(status_code=400, detail="This file cannot be read as text.")
        name = (file.filename or "").casefold()
        declared = "tsv" if name.endswith(".tsv") else ("csv" if name.endswith(".csv") else None)
        try:
            return library.ioc_list(text, declared)
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=_english(exc)) from exc

    @app.post("/api/cases/{identifier}/ioc-file")
    def ioc_file(
        identifier: str,
        file: UploadFile = File(...),
        all_analyses: bool = Form(False),
        respect_filters: bool = Form(False),
        subdomains: bool = Form(True),
        index: int = Form(0),
        live: str = Form(""),
    ):
        """A TXT, CSV or TSV list read as the desktop reads it: encoding, then format."""
        raw = file.file.read(8 * 1024 * 1024 + 1)
        if len(raw) > 8 * 1024 * 1024:
            raise HTTPException(status_code=400, detail="Indicator lists are limited to 8 MiB.")
        text = None
        for encoding in ("utf-8-sig", "cp1252", "latin-1"):
            try:
                text = raw.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        if text is None:
            raise HTTPException(status_code=400, detail="This file cannot be read as text.")
        name = (file.filename or "").casefold()
        declared = "tsv" if name.endswith(".tsv") else ("csv" if name.endswith(".csv") else None)
        try:
            return library.ioc_scan(
                identifier,
                index,
                text,
                all_analyses=all_analyses,
                respect_filters=respect_filters,
                include_subdomains=subdomains,
                declared_format=declared,
                live=_json_object(live),
            )
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/cases/{identifier}/timeline")
    def timeline(
        identifier: str,
        start: int | None = None,
        end: int | None = None,
        bins: int = 120,
        offset: int = 0,
        text: str = "",
        kind: str = "text",
        exact: bool = False,
        bookmarks: bool = False,
        dates: str = "",
        include_undated: bool = False,
        respect_filters: bool = False,
        live: str = "",
        sources: str | None = None,
        groups: list[str] = Query(default=[]),
        group_path: str = "",
        column_filters: str = "",
        sort: str = "date",
        descending: bool = False,
        rows_only: bool = False,
        reuse_only: bool = False,
    ):
        options = None
        if dates:
            try:
                options = json.loads(dates)
            except ValueError as exc:
                raise HTTPException(
                    status_code=400, detail="'dates' must be a JSON object."
                ) from exc
        try:
            return library.timeline(
                identifier,
                start=start,
                end=end,
                bins=bins,
                offset=offset,
                text=text,
                kind=kind,
                exact=exact,
                bookmarks=bookmarks,
                dates=options,
                include_undated=include_undated,
                respect_filters=respect_filters,
                live=_json_object(live),
                sources=_id_list(sources),
                groups=groups,
                group_path=json.loads(group_path) if group_path else [],
                column_filters=_json_object(column_filters, "column_filters"),
                sort=sort,
                descending=descending,
                rows_only=rows_only,
                reuse_only=reuse_only,
            )
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/cases/{identifier}/bookmarks")
    def case_bookmarks(
        identifier: str,
        offset: int = Query(0, ge=0),
        limit: int = Query(50, ge=1, le=200),
        query: str = Query("", max_length=500),
        source: str = Query("", max_length=500),
        note_state: str = Query("all", pattern="^(all|with_note|without_note)$"),
        analysis_path: str | None = Query(None, max_length=4096),
    ):
        return library.case_bookmarks(
            identifier,
            offset,
            limit,
            query=query.strip(),
            source=source.strip(),
            note_state=note_state,
            analysis_path=analysis_path,
        )

    @app.post("/api/cases/{identifier}/bookmarks/note")
    def update_case_bookmark(identifier: str, payload: dict):
        try:
            line = _whole(payload.get("line"), "source row")
            return library.update_case_bookmark(
                identifier,
                payload.get("record"),
                line,
                payload.get("note"),
                payload.get("expected"),
            )
        except (ServiceError, ValueError, TypeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/cases/{identifier}/bookmarks/open")
    def open_case_bookmark(identifier: str, payload: dict):
        try:
            line = _whole(payload.get("line"), "source row")
            return library.open_case_bookmark(identifier, payload.get("record"), line)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/cases/{identifier}/analyses/{index}/bookmarks")
    def bookmarks(identifier: str, index: int):
        return library.bookmarks(identifier, index)

    @app.post("/api/cases/{identifier}/analyses/{index}/bookmark")
    def bookmark(identifier: str, index: int, payload: dict):
        try:
            row_id = _whole((payload or {}).get("row_id"), "row id")
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="row_id is required.") from exc
        column = (payload or {}).get("column")
        mode = (payload or {}).get("mode")
        if mode not in (None, "mark", "clear_note") or (mode and column not in (None, "")):
            raise HTTPException(status_code=400, detail="Invalid row bookmark action.")
        recorded_path = (payload or {}).get("recorded_path")
        if recorded_path is not None and not isinstance(recorded_path, str):
            raise HTTPException(status_code=400, detail="The recorded analysis path must be text.")
        try:
            return library.bookmark(
                identifier,
                index,
                row_id,
                (payload or {}).get("note", ""),
                None if column in (None, "") else _whole(column, "column"),
                mode=mode,
                recorded_path=recorded_path,
            )
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/cases/{identifier}/analyses/{index}/columns")
    def columns(identifier: str, index: int):
        return {"columns": library.columns(identifier, index)}

    @app.get("/api/cases/{identifier}/analyses/{index}/empty-columns")
    @app.post("/api/cases/{identifier}/analyses/{index}/empty-columns")
    def empty_columns(identifier: str, index: int, context: dict | None = None):
        try:
            return {"columns": library.empty_columns(identifier, index, context)}
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=_english(exc)) from exc

    @app.post("/api/cases/{identifier}/analyses/{index}/column-stats")
    def column_stats(identifier: str, index: int, payload: dict):
        try:
            return library.column_stats(
                identifier,
                index,
                payload.get("column"),
                payload.get("context"),
                payload.get("recorded_path"),
            )
        except (ServiceError, ValueError, OSError, KeyError, TypeError) as exc:
            raise HTTPException(status_code=400, detail=_english(exc)) from exc

    @app.post("/api/cases/{identifier}/analyses/{index}/column-values")
    def column_values(identifier: str, index: int, payload: dict):
        try:
            return library.column_values(
                identifier,
                index,
                payload.get("column"),
                str(payload.get("text") or ""),
                int(payload.get("offset") or 0),
                payload.get("context"),
                recorded_path=payload.get("recorded_path"),
            )
        except (ServiceError, ValueError, OSError, KeyError, TypeError) as exc:
            raise HTTPException(status_code=400, detail=_english(exc)) from exc

    @app.post("/api/cases/{identifier}/analyses/{index}/row-mark")
    def row_mark(identifier: str, index: int, payload: dict):
        try:
            return library.row_mark(
                identifier,
                index,
                payload["row"],
                payload.get("code", ""),
                payload.get("label", ""),
                payload.get("expected", ""),
                recorded_path=payload.get("recorded_path"),
            )
        except (ServiceError, ValueError, OSError, KeyError, TypeError) as exc:
            raise HTTPException(status_code=400, detail=_english(exc)) from exc

    @app.post("/api/cases/{identifier}/analyses/{index}/row-marks")
    def row_marks(identifier: str, index: int, payload: dict):
        try:
            return library.row_marks(
                identifier,
                index,
                payload["rows"],
                payload.get("code", ""),
                payload.get("label", ""),
                recorded_path=payload.get("recorded_path"),
            )
        except (ServiceError, ValueError, OSError, KeyError, TypeError) as exc:
            raise HTTPException(status_code=400, detail=_english(exc)) from exc

    @app.get("/api/cases/{identifier}/marked-row")
    def marked_row(identifier: str, record: str, line: int):
        try:
            return library.marked_row(identifier, record, line)
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=_english(exc)) from exc

    @app.get("/api/cases/{identifier}/evidence-row")
    def evidence_row(identifier: str, record: str, line: int):
        try:
            return library.evidence_row(identifier, record, line)
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=_english(exc)) from exc

    @app.post("/api/cases/{identifier}/analyses/{index}/rows")
    @app.get("/api/cases/{identifier}/analyses/{index}/rows")
    def rows(
        identifier: str,
        index: int,
        offset: int = 0,
        limit: int = 200,
        search: str = "",
        sort: int | None = None,
        descending: bool = False,
        sort_type: str = "text",
        bookmarks_only: bool = False,
        group: list[int] = Query(default=[]),
        path: list[str] = Query(default=[]),
        group_path: str = "",
        expanded: bool = False,
        branches: list[list[str | None]] | None = Body(default=None),
        sortkey: list[str] = Query(default=[]),
        interval: str = "",
        expression_json: str = "",
        summary: list[str] = Query(default=[]),
        total: list[str] = Query(default=[]),
        footer_mode: str = "hidden",
        show_total: bool = True,
        date_format: str = "source",
        date_pattern: str = "",
        order: str = "",
        order_descending: bool = True,
        order_summary: int = 0,
        filter: list[str] = Query(default=[]),
        column: list[int] | None = Query(default=None),
        position: int | None = None,
        source_row: int | None = None,
        event_column: int | None = None,
        event_value: str = "",
        include_display: bool = False,
        recorded_path: str | None = None,
        column_schema: str | None = None,
        initial_columns: int | None = Query(default=None, ge=1, le=64),
    ):
        # sortkey=3:desc — several keys, applied in the order they are sent.
        sorts = _sort_keys(sortkey)
        summaries = _summaries(summary)
        expression = _expression(expression_json)
        if group_path:
            try:
                path = json.loads(group_path)
                if not isinstance(path, list) or any(
                    value is not None and not isinstance(value, str) for value in path
                ):
                    raise ValueError
            except ValueError as exc:
                raise HTTPException(status_code=400, detail="Invalid grouping path.") from exc
        return library.rows(
            identifier,
            index,
            offset=offset,
            limit=limit,
            search=search,
            sort=sort,
            descending=descending,
            sort_type=sort_type,
            bookmarks_only=bookmarks_only,
            groups=group,
            path=path,
            expanded=expanded,
            branches=branches,
            sorts=sorts,
            interval=interval,
            expression=expression,
            filters=parse_filters(filter),
            summaries=summaries,
            total_summaries=_summaries(total),
            footer_mode=footer_mode,
            show_total=show_total,
            date_format=date_format,
            date_pattern=date_pattern,
            order=order,
            order_descending=order_descending,
            order_summary=order_summary,
            columns=column,
            position=position,
            source_row=source_row,
            event_column=event_column,
            event_value=event_value,
            include_display=include_display,
            recorded_path=recorded_path,
            column_schema=column_schema,
            initial_columns=initial_columns,
        )

    @app.get("/api/cases/{identifier}/analyses/{index}/export")
    def export(
        identifier: str,
        index: int,
        search: str = "",
        sort: int | None = None,
        descending: bool = False,
        sort_type: str = "text",
        bookmarks_only: bool = False,
        group: list[int] = Query(default=[]),
        sortkey: list[str] = Query(default=[]),
        interval: str = "",
        expression_json: str = "",
        summary: list[str] = Query(default=[]),
        total: list[str] = Query(default=[]),
        footer_mode: str = "hidden",
        show_total: bool = True,
        order: str = "",
        order_descending: bool = True,
        order_summary: int = 0,
        filter: list[str] = Query(default=[]),
        column: list[int] | None = Query(default=None),
        grouped: bool = False,
        annotations: bool = False,
        format: str = "csv",
        recorded_path: str | None = None,
    ):
        wanted = (format or "csv").lower()
        if wanted not in ("csv", "xlsx"):
            raise HTTPException(status_code=400, detail="The export format is csv or xlsx.")
        try:
            target, name = library.export_download(
                identifier,
                index,
                as_xlsx=wanted == "xlsx",
                columns=column,
                grouped=grouped,
                annotations=annotations,
                search=search,
                sort=sort,
                descending=descending,
                sort_type=sort_type,
                bookmarks_only=bookmarks_only,
                groups=group,
                sorts=_sort_keys(sortkey),
                interval=interval,
                expression=_expression(expression_json),
                filters=parse_filters(filter),
                summaries=_summaries(summary),
                total_summaries=_summaries(total),
                footer_mode=footer_mode,
                show_total=show_total,
                order=order,
                order_descending=order_descending,
                order_summary=order_summary,
                recorded_path=recorded_path,
            )
        except (ServiceError, ValueError, OSError, KeyError) as exc:
            raise HTTPException(status_code=400, detail=_english(exc)) from exc
        media = (
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            if wanted == "xlsx"
            else "text/csv"
        )
        return TemporaryDownloadResponse(
            target, media_type=media, filename=name, on_cleanup=library.release_download
        )

    @app.post("/api/cases/{identifier}/analyses/{index}/export")
    def export_json(identifier: str, index: int, options: ExportOptions):
        return export(identifier, index, **options.model_dump())

    @app.get("/")
    def index():
        page = (STATIC / "index.html").read_text(encoding="utf-8")
        return HTMLResponse(
            version_browser_assets(page, STATIC), headers={"Cache-Control": "no-cache"}
        )

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon():
        return FileResponse(STATIC / "favicon.svg", media_type="image/svg+xml")

    from fireblade.web.investigation import register

    register(app, library)
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.exception_handler(StarletteHTTPException)
    async def refusal_in_english(request: Request, exc: StarletteHTTPException):
        """Every refusal an analyst reads is in English, whichever module raised it.

        The core words its refusals in its source language and the routes pass them on as
        they are; translating here, once, means a message added to the core can never reach
        the screen in French by way of a route that forgot to call the translator.
        """
        detail = (
            english.data(exc.detail) if isinstance(exc.detail, (str, list, dict)) else exc.detail
        )
        return JSONResponse(
            {"detail": detail}, status_code=exc.status_code, headers=getattr(exc, "headers", None)
        )

    from fireblade.web.recovery_routes import recovery_router

    app.include_router(recovery_router(library))
    app.include_router(memory_router(library, memory_worker))
    app.state.library = library
    return app
