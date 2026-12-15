"""Memory analysis endpoints scoped to the currently opened Kogarasu case."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Annotated, Any, Literal

from anyio import from_thread
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, ConfigDict, Field
from starlette.requests import ClientDisconnect

from fireblade.core import case_workspace
from fireblade.core.investigations import UnknownCase
from fireblade.web import memory_archives, memory_artifacts
from fireblade.web.memory_jobs import MemoryConflict, MemoryRuns, MemoryUnavailable
from fireblade.web.memory_remote import MemoryRemote, RemoteMemoryChanged, RemoteMemoryUnavailable
from fireblade.web.memory_sources import UploadOffsetConflict
from fireblade.web.service import ServiceError

OsFamily = Literal["windows", "linux"]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Attachment(Input):
    source: str = Field(min_length=1, max_length=4096)
    os: OsFamily
    destination: str = Field(default="", max_length=64)


class Upload(Input):
    name: str = Field(min_length=1, max_length=255)
    os: OsFamily
    size: int = Field(gt=0)
    sha256: str | None = None
    destination: str = Field(default="", max_length=64)


class ArchiveMember(Input):
    member_id: str = Field(min_length=1, max_length=128)
    os: OsFamily
    destination: str = Field(default="", max_length=64)


class RemoteAttachment(Input):
    connector_id: str = Field(min_length=1, max_length=64)
    key: str = Field(min_length=1, max_length=1024)
    os: OsFamily
    version_id: str | None = Field(default=None, max_length=1024)
    name: str | None = Field(default=None, max_length=255)
    destination: str = Field(default="", max_length=64)


class Plugin(Input):
    id: str = Field(min_length=1, max_length=160)
    parameters: dict[str, Any] = Field(default_factory=dict, max_length=32)


class RunRequest(Input):
    source_id: str = Field(min_length=1, max_length=128)
    plugins: list[Plugin] = Field(default_factory=list, max_length=128)
    operation: Literal["plugins", "timeline", "yara", "extract"] = "plugins"
    options: dict[str, Any] = Field(default_factory=dict, max_length=32)
    request_id: str = Field(default="", max_length=128)


class Rule(Input):
    id: str | None = None
    name: str = Field(min_length=1, max_length=255)
    text: str = Field(min_length=1, max_length=1024**2)
    enabled: bool | None = None


class RuleSet(Input):
    id: str | None = None
    name: str = Field(min_length=1, max_length=255)
    rule_ids: list[str] = Field(max_length=1024)
    enabled: bool | None = None


def _binary_chunks(request) -> Iterator[bytes]:
    if request.headers.get("content-type", "").split(";", 1)[0] != "application/octet-stream":
        raise HTTPException(415, "Expected application/octet-stream.")
    chunks = request.stream()
    try:
        while (chunk := from_thread.run(anext, chunks, None)) is not None:
            if chunk:
                yield chunk
    except ClientDisconnect as exc:
        raise HTTPException(400, "The memory transfer was interrupted.") from exc


def _length(request):
    value = request.headers.get("content-length")
    if value is None:
        return None
    size = int(value)
    if size < 0:
        raise ValueError("Invalid content length.")
    return size


def _invoke(action, *args, **kwargs):
    try:
        return action(*args, **kwargs)
    except UnknownCase:
        raise  # The Host already handles this with its usual case error.
    except (FileNotFoundError, KeyError) as exc:
        raise HTTPException(404, "The requested memory item was not found in this case.") from exc
    except UploadOffsetConflict as exc:
        raise HTTPException(409, {"expected_offset": exc.expected_offset}) from exc
    except (MemoryConflict, RemoteMemoryChanged) as exc:
        raise HTTPException(409, str(exc)) from exc
    except (
        MemoryUnavailable,
        RemoteMemoryUnavailable,
        memory_artifacts.YaraCompilerUnavailable,
    ) as exc:
        raise HTTPException(503, str(exc)) from exc
    except (ServiceError, ValueError, OSError) as exc:
        raise HTTPException(400, str(exc)) from exc


def memory_router(library, command=None):
    service = MemoryRuns(library, command)
    router = APIRouter(prefix="/api/cases/{identifier}/memory", tags=["Memory"])

    def artifacts(identifier, *, compile_yara=False):
        root = library.library.folder(identifier)
        library.library.read(identifier)
        return memory_artifacts.MemoryArtifacts(
            root,
            yara_compiler=memory_artifacts.worker_yara_compiler(service.command)
            if compile_yara
            else None,
        )

    @router.get("")
    def list_memory(identifier: str):
        return _invoke(service.listing, identifier)

    @router.get("/catalog")
    def catalog(identifier: str, os: OsFamily):
        library.library.read(identifier)
        return {"plugins": _invoke(service.catalog, os)}

    @router.post("/sources", status_code=201)
    def create_source(
        identifier: str, request: Request, name: str, os: OsFamily, destination: str = ""
    ):
        def add():
            with library.case_activity(identifier):
                storage = service.sources(identifier, destination)
                return storage.add_source(
                    name,
                    os,
                    _binary_chunks(request),
                    expected_size=_length(request),
                    destination=destination,
                )

        return _invoke(add)

    @router.post("/sources/attach", status_code=201)
    def attach_source(identifier: str, payload: Attachment):
        def add():
            with library.case_activity(identifier):
                return service.sources(identifier, payload.destination).add_path(
                    payload.source,
                    payload.os,
                    destination=payload.destination,
                )

        return _invoke(add)

    @router.get("/sources/{source_id}/members")
    def list_archive_members(identifier: str, source_id: str):
        def list_members():
            with library.case_activity(identifier):
                return memory_archives.list_members(service.sources(identifier), source_id)

        return _invoke(list_members)

    @router.post("/sources/{source_id}/members", status_code=201)
    def extract_archive_member(identifier: str, source_id: str, payload: ArchiveMember):
        def extract():
            with library.case_activity(identifier):
                return memory_archives.import_member(
                    service.sources(identifier, payload.destination),
                    source_id,
                    payload.member_id,
                    payload.os,
                    destination=payload.destination,
                )

        return _invoke(extract)

    @router.get("/remote-connectors")
    def remote_connectors(identifier: str):
        library.library.read(identifier)
        return {"connectors": _invoke(lambda: MemoryRemote.from_environment().list_connectors())}

    @router.post("/sources/remote", status_code=201)
    def attach_remote(identifier: str, payload: RemoteAttachment):
        def add():
            with library.case_activity(identifier):
                return MemoryRemote.from_environment().attach(
                    service.sources(identifier, payload.destination),
                    payload.connector_id,
                    payload.key,
                    payload.os,
                    name=payload.name,
                    version_id=payload.version_id,
                    destination=payload.destination,
                )

        return _invoke(add)

    @router.post("/uploads", status_code=201)
    def begin_upload(identifier: str, payload: Upload):
        def begin():
            with library.case_activity(identifier):
                return service.sources(identifier, payload.destination).begin_upload(
                    payload.name,
                    payload.os,
                    payload.size,
                    expected_sha256=payload.sha256,
                    destination=payload.destination,
                )

        return _invoke(begin)

    @router.get("/uploads/{upload_id}")
    def get_upload(identifier: str, upload_id: str):
        return _invoke(lambda: service.sources(identifier).get_upload(upload_id))

    @router.put("/uploads/{upload_id}/chunks/{offset}")
    def write_upload(
        identifier: str, upload_id: str, offset: Annotated[int, Field(ge=0)], request: Request
    ):
        def write():
            with library.case_activity(identifier):
                return service.sources(identifier).write_upload(
                    upload_id, offset, _binary_chunks(request)
                )

        return _invoke(write)

    @router.post("/uploads/{upload_id}/complete", status_code=201)
    def complete_upload(identifier: str, upload_id: str):
        def finish():
            with library.case_activity(identifier):
                return service.sources(identifier).complete_upload(upload_id)

        return _invoke(finish)

    @router.delete("/uploads/{upload_id}", status_code=204)
    def abort_upload(identifier: str, upload_id: str):
        def abort():
            with library.case_activity(identifier):
                service.sources(identifier).abort_upload(upload_id)

        _invoke(abort)
        return Response(status_code=204)

    @router.post("/symbols", status_code=201)
    def create_symbols(identifier: str, request: Request, name: str, os: OsFamily):
        def add():
            with library.case_activity(identifier):
                return service.sources(identifier).add_symbols(
                    name,
                    os,
                    _binary_chunks(request),
                    expected_size=_length(request),
                )

        return _invoke(add)

    @router.get("/runs/{run_id}")
    def run_status(identifier: str, run_id: str):
        return service._public(_invoke(service.get, identifier, run_id))

    @router.get("/runs/{run_id}/results")
    def results(identifier: str, run_id: str):
        return {"results": run_status(identifier, run_id)["results"]}

    @router.get("/runs/{run_id}/events")
    def events(
        identifier: str,
        run_id: str,
        after: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=500)] = 100,
    ):
        record = _invoke(service.get, identifier, run_id, resolve=False)
        return {"events": record["events"][after : after + limit]}

    @router.post("/runs", status_code=202)
    def start(identifier: str, payload: RunRequest):
        def submit():
            request = payload.model_dump(exclude={"request_id"})
            options = request["options"]
            if payload.operation == "yara" and (options.get("rule_ids") or options.get("set_ids")):
                options["rule_versions"] = artifacts(identifier).expand_rules(
                    options.pop("rule_ids", []), set_ids=options.pop("set_ids", [])
                )
                options["rules"] = [rule["text"] for rule in options["rule_versions"]]
            return service.start(identifier, payload.request_id, request)

        return _invoke(submit)

    @router.post("/runs/{run_id}/{action}")
    def control(identifier: str, run_id: str, action: Literal["pause", "resume", "cancel"]):
        return _invoke(service.control, identifier, run_id, action)

    @router.get("/runs/{run_id}/files/{filename}")
    def download(identifier: str, run_id: str, filename: str):
        def verified():
            run = service.get(identifier, run_id, resolve=False)
            entry = next((item for item in run["files"] if item.get("id") == filename), None)
            if entry is None:
                raise FileNotFoundError(filename)
            path = service.output_path(identifier, run_id, entry)
            return FileResponse(
                path,
                filename=Path(entry["file"]).name,
                media_type="application/octet-stream",
                headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
            )

        return _invoke(verified)

    @router.get("/runs/{run_id}/results/{plugin_id}/download")
    def download_result(identifier: str, run_id: str, plugin_id: str):
        def result_file():
            run = service.get(identifier, run_id, resolve=False)
            entry = next(
                (item for item in run["results"] if item.get("plugin_id") == plugin_id), None
            )
            if entry is None:
                raise FileNotFoundError(plugin_id)
            path = service.output_path(identifier, run_id, entry)
            return FileResponse(
                path,
                filename=Path(entry["file"]).name,
                media_type="text/csv",
                headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
            )

        return _invoke(result_file)

    @router.get("/runs/{run_id}/explore")
    def explore(identifier: str, run_id: str):
        def graph():
            run = service.get(identifier, run_id)
            results = (
                memory_artifacts.ExploreResult(
                    entry["plugin_id"],
                    lambda entry=entry: service.output_path(identifier, run_id, entry),
                    attempt=entry.get("attempt"),
                    recorded_path=entry.get("recorded_path"),
                    analysis_index=entry.get("analysis_index"),
                )
                for entry in run["results"]
                if entry["status"] in {"complete", "empty"}
                and entry.get("storage")
                and memory_artifacts.explore_category(entry["plugin_id"])
            )
            return memory_artifacts.explore_graph(
                results, run["source_id"], case_id=identifier, run_id=run_id
            )

        return _invoke(graph)

    @router.get("/yara-rules")
    def list_rules(identifier: str):
        def list_all():
            store = artifacts(identifier)
            return {"rules": store.list_rules(), "sets": store.list_rule_sets()}

        return _invoke(list_all)

    @router.post("/yara-rules")
    def save_rule(identifier: str, payload: Rule):
        def save():
            with library.case_activity(identifier):
                service._need_worker()
                return artifacts(identifier, compile_yara=True).save_rules(
                    payload.name,
                    payload.text,
                    payload.id,
                    enabled=payload.enabled,
                )

        return _invoke(save)

    @router.post("/yara-rules/import", status_code=201)
    def import_rule(identifier: str, name: str, request: Request):
        def load():
            with library.case_activity(identifier):
                service._need_worker()
                chunks = bytearray()
                for chunk in _binary_chunks(request):
                    if len(chunks) + len(chunk) > 1024**2:
                        raise ValueError("A YARA rule file is limited to 1 MiB.")
                    chunks.extend(chunk)
                return artifacts(identifier, compile_yara=True).import_rules(name, bytes(chunks))

        return _invoke(load)

    @router.get("/yara-rules/{rule_id}")
    def get_rule(identifier: str, rule_id: str):
        return _invoke(lambda: artifacts(identifier).get_rules(rule_id))

    @router.get("/yara-rules/{rule_id}/download")
    def download_rule(identifier: str, rule_id: str):
        text = _invoke(lambda: artifacts(identifier).export_rules(rule_id))
        return Response(
            text,
            media_type="text/plain",
            headers={"Content-Disposition": 'attachment; filename="memory-rule.yar"'},
        )

    @router.delete("/yara-rules/{rule_id}", status_code=204)
    def delete_rule(identifier: str, rule_id: str):
        def delete():
            with library.case_activity(identifier):
                artifacts(identifier).delete_rules(rule_id)

        _invoke(delete)
        return Response(status_code=204)

    @router.post("/yara-sets")
    def save_set(identifier: str, payload: RuleSet):
        def save():
            with library.case_activity(identifier):
                return artifacts(identifier).save_rule_set(
                    payload.name,
                    payload.rule_ids,
                    payload.id,
                    enabled=payload.enabled,
                )

        return _invoke(save)

    @router.delete("/yara-sets/{set_id}", status_code=204)
    def delete_set(identifier: str, set_id: str):
        def delete():
            with library.case_activity(identifier):
                artifacts(identifier).delete_rule_set(set_id)

        _invoke(delete)
        return Response(status_code=204)

    @router.get("/indicators/stix")
    def export_stix(identifier: str):
        def bundle():
            library.library.read(identifier)
            workspace = case_workspace.load(library.library.folder(identifier))
            return memory_artifacts.stix_bundle(workspace["iocs"], case_id=identifier)

        return Response(
            json.dumps(_invoke(bundle), ensure_ascii=True),
            media_type="application/stix+json",
            headers={"Content-Disposition": 'attachment; filename="memory-indicators.stix.json"'},
        )

    return router
