"""Memory analysis endpoints scoped to the currently opened Kogarasu case."""

from __future__ import annotations

import json
from collections.abc import Iterator
from hashlib import sha256
from threading import Event
from typing import Annotated, Any, Literal

import duckdb
from anyio import CapacityLimiter, create_task_group, from_thread, to_thread
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field
from starlette.requests import ClientDisconnect

from fireblade.core import case_workspace
from fireblade.core.errors import OperationCancelled, cancellation_scope
from fireblade.core.investigations import UnknownCase
from fireblade.web import memory_archives, memory_artifacts, offline
from fireblade.web.memory_downloads import download_output, open_verified_output
from fireblade.web.memory_jobs import MemoryConflict, MemoryRuns, MemoryUnavailable
from fireblade.web.memory_remote import MemoryRemote, RemoteMemoryChanged, RemoteMemoryUnavailable
from fireblade.web.memory_sources import UploadInProgress, UploadOffsetConflict
from fireblade.web.service import ServiceError

OsFamily = Literal["windows", "linux"]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Attachment(Input):
    source: str = Field(min_length=1, max_length=4096)
    os: OsFamily
    destination: str = Field(default="", max_length=64)


class SourceLabel(Input):
    label: str | None = Field(
        description="Display label of up to 160 characters, or null to clear it."
    )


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
    include_timeline: bool = Field(default=False, strict=True)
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


class CopyYara(Input):
    name: str = Field(min_length=1, max_length=160)


class GitHubYara(Input):
    url: str = Field(min_length=1, max_length=2048)
    name: str | None = Field(default=None, max_length=160)


class MemoryIndicator(Input):
    source_id: str = Field(min_length=1, max_length=128)
    value: str | None = Field(default=None, max_length=8192)
    kind: str | None = Field(default=None, max_length=64)
    label: str = Field(default="", max_length=2000)
    description: str | None = Field(
        default=None, max_length=case_workspace.MEMORY_INDICATOR_DESCRIPTION_LIMIT
    )
    run_id: str | None = Field(default=None, max_length=128)
    plugin_id: str | None = Field(default=None, max_length=160)
    attempt: int | None = Field(default=None, strict=True, ge=1)
    row_id: int | None = Field(default=None, ge=1, le=2_000_000)
    column: str | None = Field(default=None, max_length=255)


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
    except (MemoryConflict, RemoteMemoryChanged, UploadInProgress) as exc:
        raise HTTPException(409, str(exc)) from exc
    except (
        MemoryUnavailable,
        RemoteMemoryUnavailable,
        memory_artifacts.YaraCompilerUnavailable,
        memory_artifacts.YaraSourceUnavailable,
    ) as exc:
        raise HTTPException(503, str(exc)) from exc
    except (ServiceError, ValueError, OSError) as exc:
        raise HTTPException(400, str(exc)) from exc


async def _archive_request(request, action):
    cancel = Event()

    async def watch_disconnect():
        try:
            while (await request.receive())["type"] != "http.disconnect":
                pass
        finally:
            cancel.set()

    def run():
        with cancellation_scope(cancel):
            return _invoke(action)

    failure = None
    async with create_task_group() as group:
        group.start_soon(watch_disconnect)
        try:
            result = await to_thread.run_sync(run)
        except Exception as exc:
            # Raise the original HTTP error outside the task group.
            failure = exc
        finally:
            group.cancel_scope.cancel()
    if isinstance(failure, OperationCancelled):
        raise HTTPException(400, "The memory archive request was interrupted.") from failure
    if failure is not None:
        raise failure
    return result


def memory_router(library, command=None):
    service = MemoryRuns(library, command)
    router = APIRouter(prefix="/api/cases/{identifier}/memory", tags=["Memory"])
    upload_verification = CapacityLimiter(1)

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

    @router.patch("/sources/{source_id}")
    def label_source(identifier: str, source_id: str, payload: SourceLabel):
        def update():
            with library.case_activity(identifier):
                return service.sources(identifier).set_source_label(source_id, payload.label)

        return _invoke(update)

    @router.delete("/sources/{source_id}", status_code=204)
    def remove_source(identifier: str, source_id: str):
        _invoke(service.remove_source, identifier, source_id)
        return Response(status_code=204)

    @router.get("/sources/{source_id}/statistics")
    def source_statistics(identifier: str, source_id: str):
        return _invoke(service.statistics, identifier, source_id)

    @router.get("/sources/{source_id}/members")
    async def list_archive_members(identifier: str, source_id: str, request: Request):
        def list_members():
            with library.case_activity(identifier):
                return memory_archives.list_members(service.sources(identifier), source_id)

        return await _archive_request(request, list_members)

    @router.post("/sources/{source_id}/members", status_code=201)
    async def extract_archive_member(
        identifier: str, source_id: str, payload: ArchiveMember, request: Request
    ):
        def extract():
            with library.case_activity(identifier):
                return memory_archives.import_member(
                    service.sources(identifier, payload.destination),
                    source_id,
                    payload.member_id,
                    payload.os,
                    destination=payload.destination,
                )

        return await _archive_request(request, extract)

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
    async def complete_upload(identifier: str, upload_id: str):
        def finish():
            with library.case_activity(identifier):
                return service.sources(identifier).complete_upload(upload_id)

        return await to_thread.run_sync(_invoke, finish, limiter=upload_verification)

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

    @router.post(
        "/symbols/package", status_code=201, responses={200: {"description": "Select a ZIP member"}}
    )
    def add_symbol_package(
        identifier: str,
        request: Request,
        response: Response,
        os: OsFamily,
        sha256: Annotated[str, Query(pattern=r"^[0-9a-f]{64}$")],
        member: Annotated[str | None, Query(pattern=r"^[0-9a-f]{64}$")] = None,
    ):
        def add():
            with library.case_activity(identifier):
                storage = service.sources(identifier)
                with storage.open_symbol_package(
                    _binary_chunks(request), expected_size=_length(request), expected_sha256=sha256
                ) as stream:
                    return memory_archives.import_symbol_member(storage, stream, sha256, os, member)

        result = _invoke(add)
        if "members" in result:
            response.status_code = 200
        return result

    @router.delete("/symbols/{symbol_id}", status_code=204)
    def remove_symbol(identifier: str, symbol_id: str):
        _invoke(service.remove_symbol, identifier, symbol_id)
        return Response(status_code=204)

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
            if not payload.include_timeline:
                request.pop("include_timeline")
            if payload.operation == "yara":
                request["options"] = artifacts(identifier).yara_run_options(request["options"])
            return service.start(identifier, payload.request_id, request)

        return _invoke(submit)

    @router.post("/runs/{run_id}/{action}")
    def control(identifier: str, run_id: str, action: Literal["pause", "resume", "cancel"]):
        return _invoke(service.control, identifier, run_id, action)

    @router.delete("/runs/{run_id}", status_code=204)
    def clear_yara_scan(identifier: str, run_id: str):
        _invoke(service.clear_scan, identifier, run_id)
        return Response(status_code=204)

    @router.get("/runs/{run_id}/files/{filename}")
    def download(identifier: str, run_id: str, filename: str):
        def verified():
            run = service.get(identifier, run_id, resolve=False)
            entry = next((item for item in run["files"] if item.get("id") == filename), None)
            if entry is None:
                raise FileNotFoundError(filename)
            return download_output(
                service,
                identifier,
                run_id,
                entry,
                media_type="application/octet-stream",
            )

        return _invoke(verified)

    @router.delete("/runs/{run_id}/files/{file_id}", status_code=204)
    def remove_extraction(identifier: str, run_id: str, file_id: str):
        _invoke(service.remove_file, identifier, run_id, file_id)
        return Response(status_code=204)

    @router.get("/runs/{run_id}/results/{plugin_id}/download")
    def download_result(
        identifier: str,
        run_id: str,
        plugin_id: str,
        attempt: Annotated[int | None, Query(ge=1)] = None,
    ):
        def result_file():
            run = service.get(identifier, run_id, resolve=False)
            entry = next(
                (
                    item
                    for item in run["results"]
                    if item.get("plugin_id") == plugin_id
                    and item.get("storage")
                    and (attempt is None or item["attempt"] == attempt)
                ),
                None,
            )
            if entry is None:
                raise FileNotFoundError(plugin_id)
            return download_output(service, identifier, run_id, entry, media_type="text/csv")

        return _invoke(result_file)

    @router.get("/runs/{run_id}/explore")
    def explore(identifier: str, run_id: str, scope: Literal["run", "source"] = "run"):
        def graph():
            run = service.get(identifier, run_id, resolve=scope == "run")
            if scope == "source":
                receipts, incomplete = service.explore_source_results(identifier, run)
            else:
                receipts, incomplete = ((run_id, entry) for entry in run["results"]), False
            results = (
                memory_artifacts.ExploreResult(
                    entry["plugin_id"],
                    lambda owner=owner, entry=entry: service.output_path(identifier, owner, entry),
                    run_id=owner,
                    attempt=entry.get("attempt"),
                    recorded_path=entry.get("recorded_path"),
                    analysis_index=entry.get("analysis_index"),
                )
                for owner, entry in receipts
                if entry["status"] in {"complete", "empty"}
                and entry.get("storage")
                and memory_artifacts.explore_category(entry["plugin_id"])
            )
            response = memory_artifacts.explore_graph(
                results, run["source_id"], case_id=identifier, run_id=run_id
            )
            if scope == "source":
                response.update(
                    scope=scope,
                    result_policy="latest_published_prefer_default_parameters",
                    truncated=response["truncated"] or incomplete,
                )
            return response

        return _invoke(graph)

    @router.get("/runs/{run_id}/explore/records")
    def explore_records(
        identifier: str,
        run_id: str,
        scope: Literal["run", "source"] = "run",
        query: Annotated[str, Query(max_length=240)] = "",
        result: Annotated[str, Query(max_length=64)] = "",
        cursor: Annotated[str, Query(max_length=64)] = "",
        after: Annotated[int, Query(ge=0, lt=2**63)] = 0,
        catalog: bool = False,
    ):
        def page():
            run = service.get(identifier, run_id, resolve=scope == "run")
            if scope == "source":
                receipts, incomplete = service.explore_source_results(
                    identifier, run, all_results=True
                )
            else:
                receipts = ((run_id, entry) for entry in run["results"])
                incomplete = False
            sources = {}
            unavailable = 0
            for owner, entry in receipts:
                if (
                    entry.get("status") != "complete"
                    or entry.get("removed_at")
                    or not entry.get("storage")
                    or not entry.get("row_count")
                ):
                    continue
                index, path = entry.get("analysis_index"), entry.get("recorded_path")
                if not isinstance(index, int) or not path:
                    unavailable += 1
                    continue
                key = sha256(
                    json.dumps([owner, entry["attempt"], entry["plugin_id"], path]).encode()
                ).hexdigest()
                sources[key] = (owner, entry)
            if result and result not in sources:
                raise FileNotFoundError("This result is no longer available in Explore.")
            keys = [result] if result else list(sources)
            if cursor and cursor not in keys:
                raise MemoryConflict("The result inventory changed. Refresh the records list.")
            start = keys.index(cursor) if cursor else 0
            rows = []
            unreadable = []
            next_page = None
            # Cap both rows and grids opened during a request. Advance by exact source row IDs.
            stop = min(start + 12, len(keys))
            for position in range(start, stop):
                key = keys[position]
                owner, entry = sources[key]
                remaining = 40 - len(rows)
                try:
                    batch, more = library.memory_record_page(
                        identifier,
                        entry["analysis_index"],
                        entry["recorded_path"],
                        query.strip(),
                        after if position == start and cursor else 0,
                        remaining,
                    )
                except (ServiceError, OSError, duckdb.Error):
                    unreadable.append(entry.get("title") or entry["plugin_id"])
                    continue
                for item in batch:
                    rows.append(
                        {
                            **item,
                            "result": key,
                            "title": entry.get("title") or entry["plugin_id"],
                            "kind": memory_artifacts.explore_category(entry["plugin_id"])
                            or "context",
                            "reference": {
                                "case_id": identifier,
                                "source_id": run["source_id"],
                                "run_id": owner,
                                "plugin": entry["plugin_id"],
                                "attempt": entry["attempt"],
                                "recorded_path": entry["recorded_path"],
                                "row_id": item["row_id"],
                            },
                        }
                    )
                if more:
                    next_page = {"cursor": key, "after": batch[-1]["row_id"]}
                    break
                if len(rows) == 40:
                    stop = position + 1
                    break
            if next_page is None and stop < len(keys):
                next_page = {"cursor": keys[stop], "after": 0}
            return {
                "rows": rows,
                "next": next_page,
                "unavailable": unavailable,
                "incomplete": incomplete,
                "unreadable": unreadable,
                **(
                    {
                        "results": [
                            {
                                "key": key,
                                "title": entry.get("title") or entry["plugin_id"],
                                "plugin": entry["plugin_id"],
                                "attempt": entry["attempt"],
                                "run_id": owner,
                                "rows": entry["row_count"],
                            }
                            for key, (owner, entry) in sources.items()
                        ]
                    }
                    if catalog
                    else {}
                ),
            }

        return _invoke(page)

    def yara_run(identifier, run_id):
        run = service.get(identifier, run_id, resolve=False)
        if run["operation"] != "yara":
            raise FileNotFoundError("The requested run is not a YARA scan.")
        return run

    def yara_output(identifier, run_id):
        run = yara_run(identifier, run_id)
        if not run.get("removed_at"):
            for entry in reversed(run["results"]):
                if (
                    entry["status"] in {"complete", "empty"}
                    and entry.get("storage")
                    and not entry.get("removed_at")
                ):
                    return run, entry
        raise FileNotFoundError("The published YARA result is unavailable.")

    @router.get("/yara-scans")
    def list_yara_scans(
        identifier: str,
        source_id: str | None = None,
        offset: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=500)] = 100,
    ):
        def history():
            if source_id is not None:
                service.sources(identifier).get_source(source_id)
            records = [
                run
                for run in service.listing(identifier)["runs"]
                if run["operation"] == "yara"
                and not run.get("removed_at")
                and (source_id is None or run["source_id"] == source_id)
            ]
            return {
                "count": len(records),
                "scans": [
                    memory_artifacts.yara_scan_summary(yara_run(identifier, run["id"]))
                    for run in records[offset : offset + limit]
                ],
            }

        return _invoke(history)

    @router.get("/yara-scans/{run_id}")
    def get_yara_scan(identifier: str, run_id: str):
        return _invoke(lambda: memory_artifacts.yara_scan_summary(yara_run(identifier, run_id)))

    @router.get("/yara-scans/{run_id}/matches")
    def list_yara_matches(
        identifier: str,
        run_id: str,
        offset: Annotated[int, Query(ge=0, le=2_000_000)] = 0,
        limit: Annotated[int, Query(ge=1, le=500)] = 100,
    ):
        def page():
            run, entry = yara_output(identifier, run_id)
            with open_verified_output(service, identifier, run_id, entry) as stream:
                rows = memory_artifacts.yara_matches(stream, min(offset, entry["row_count"]), limit)
            next_page = offset + len(rows["rows"])
            return {
                **rows,
                "offset": offset,
                "count": entry["row_count"],
                "next_offset": next_page
                if rows["rows"] and next_page < entry["row_count"]
                else None,
                "source_id": run["source_id"],
                "run_id": run_id,
                "plugin_id": entry["plugin_id"],
                "attempt": entry["attempt"],
            }

        return _invoke(page)

    @router.get("/yara-scans/{run_id}/download")
    def download_yara_matches(identifier: str, run_id: str):
        def result_file():
            _, entry = yara_output(identifier, run_id)
            return download_output(
                service,
                identifier,
                run_id,
                entry,
                filename="memory-yara-matches.csv",
                media_type="text/csv",
            )

        return _invoke(result_file)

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
                    if len(chunks) + len(chunk) > memory_artifacts.MAX_RULE_BYTES:
                        raise ValueError("A YARA rule file is limited to 256 KiB.")
                    chunks.extend(chunk)
                return artifacts(identifier, compile_yara=True).import_rules(name, bytes(chunks))

        return _invoke(load)

    @router.post("/yara-rules/import/github", status_code=201)
    def import_github_rules(identifier: str, payload: GitHubYara):
        def load():
            with library.case_activity(identifier):
                if offline.enabled():
                    raise memory_artifacts.YaraSourceUnavailable(
                        "GitHub YARA import is unavailable in offline mode."
                    )
                service._need_worker()
                return artifacts(identifier, compile_yara=True).import_github(
                    payload.url, name=payload.name
                )

        return _invoke(load)

    @router.get("/yara-rules/{rule_id}")
    def get_rule(identifier: str, rule_id: str):
        return _invoke(lambda: artifacts(identifier).get_rules(rule_id))

    @router.get("/yara-rules/{rule_id}/download")
    def download_rule(identifier: str, rule_id: str, sha256: str | None = None):
        text = _invoke(lambda: artifacts(identifier).export_rules(rule_id, sha256=sha256))
        return Response(
            text,
            media_type="text/plain",
            headers={"Content-Disposition": 'attachment; filename="memory-rule.yar"'},
        )

    @router.post("/yara-rules/{rule_id}/copy", status_code=201)
    def copy_rule(identifier: str, rule_id: str, payload: CopyYara):
        def copy():
            with library.case_activity(identifier):
                return artifacts(identifier).copy_rules(rule_id, payload.name)

        return _invoke(copy)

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

    @router.get("/yara-sets/{set_id}")
    def get_set(identifier: str, set_id: str):
        return _invoke(lambda: artifacts(identifier).get_rule_set(set_id))

    @router.get("/yara-sets/{set_id}/download")
    def download_set(identifier: str, set_id: str, sha256: str | None = None):
        text = _invoke(lambda: artifacts(identifier).export_rule_set(set_id, sha256=sha256))
        return Response(
            text,
            media_type="text/plain",
            headers={"Content-Disposition": 'attachment; filename="memory-rule-set.yar"'},
        )

    @router.post("/yara-sets/{set_id}/copy", status_code=201)
    def copy_set(identifier: str, set_id: str, payload: CopyYara):
        def copy():
            with library.case_activity(identifier):
                return artifacts(identifier).copy_rule_set(set_id, payload.name)

        return _invoke(copy)

    @router.delete("/yara-sets/{set_id}", status_code=204)
    def delete_set(identifier: str, set_id: str):
        def delete():
            with library.case_activity(identifier):
                artifacts(identifier).delete_rule_set(set_id)

        _invoke(delete)
        return Response(status_code=204)

    def indicators(identifier, source_id):
        library.library.read(identifier)
        if source_id is not None:
            service.sources(identifier).get_source(source_id)
        workspace = case_workspace.load(library.library.folder(identifier))
        return memory_artifacts.source_indicators(workspace["iocs"], source_id)

    @router.get("/indicators")
    def list_indicators(
        identifier: str,
        source_id: str | None = None,
        offset: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=500)] = 100,
    ):
        rows = _invoke(indicators, identifier, source_id)
        return {"count": len(rows), "indicators": rows[offset : offset + limit]}

    @router.post("/indicators", status_code=201)
    def add_indicator(identifier: str, payload: MemoryIndicator):
        def save():
            with library.case_activity(identifier):
                source = service.sources(identifier).get_source(payload.source_id)
                origin = {"source_id": source["id"], "source_sha256": source["sha256"]}
                if payload.description is not None:
                    origin["description"] = payload.description
                record = f"memory:{source['id']}"
                evidence = (payload.run_id, payload.plugin_id, payload.row_id, payload.column)
                if (
                    payload.attempt is not None or any(value is not None for value in evidence)
                ) and not all(value is not None for value in evidence):
                    raise ValueError("Supply the run, plugin, row and column together.")
                value = payload.value
                if payload.run_id is not None:
                    run = service.get(identifier, payload.run_id, resolve=False)
                    if run["source_id"] != source["id"]:
                        raise FileNotFoundError("The run is outside the selected memory source.")
                    matching = [
                        result
                        for result in run["results"]
                        if result["plugin_id"] == payload.plugin_id
                        and result["status"] == "complete"
                        and (payload.attempt is None or payload.attempt == result["attempt"])
                    ]
                    if len(matching) != 1 or payload.row_id > matching[0]["row_count"]:
                        raise FileNotFoundError("The selected memory result row is unavailable.")
                    [result] = matching
                    with open_verified_output(
                        service, identifier, payload.run_id, result
                    ) as stream:
                        value = memory_artifacts.read_memory_cell(
                            stream, payload.row_id, payload.column
                        )
                    observed = case_workspace.normalize_indicator(value, payload.kind)
                    if payload.value is not None:
                        declared = case_workspace.normalize_indicator(payload.value, payload.kind)
                        if (declared.kind, declared.value) != (observed.kind, observed.value):
                            raise ValueError(
                                "The indicator does not match the selected evidence cell."
                            )
                    origin.update(
                        run_id=payload.run_id,
                        plugin_id=payload.plugin_id,
                        attempt=result["attempt"],
                        sha256=result["sha256"],
                        row_id=payload.row_id,
                        column=payload.column,
                    )
                    record += f"/{payload.run_id}/{result['attempt']}/{payload.plugin_id}"
                if value is None:
                    raise ValueError(
                        "Enter an indicator value or choose a published evidence cell."
                    )
                observation = {
                    "record": record,
                    "line": payload.row_id or 0,
                    "column": payload.column or "",
                    "artifact": "Memory evidence",
                    "file": source["name"],
                    "memory": origin,
                }
                return case_workspace.add_ioc(
                    library.library.folder(identifier),
                    value,
                    payload.kind,
                    payload.label,
                    source="Memory evidence",
                    observation=observation,
                )

        return _invoke(save)

    @router.get("/indicators/types")
    def indicator_types(identifier: str):
        library.library.read(identifier)
        return {
            "hunt": sorted(case_workspace.HUNT_IOC_KINDS),
            "stix": sorted(case_workspace.STIX_IOC_KINDS),
        }

    @router.delete("/indicators/{ioc_id}/sources/{source_id}", status_code=204)
    def detach_indicator(identifier: str, ioc_id: str, source_id: str):
        def remove():
            with library.case_activity(identifier):
                service.sources(identifier).get_source(source_id)
                memory_artifacts.detach_memory_indicator(
                    library.library.folder(identifier), ioc_id, source_id
                )

        _invoke(remove)
        return Response(status_code=204)

    @router.get("/indicators/stix")
    def export_stix(identifier: str, source_id: str | None = None):
        def bundle():
            return memory_artifacts.stix_bundle(
                indicators(identifier, source_id), case_id=identifier, source_id=source_id
            )

        return Response(
            json.dumps(_invoke(bundle), ensure_ascii=True),
            media_type="application/stix+json",
            headers={"Content-Disposition": 'attachment; filename="memory-indicators.stix.json"'},
        )

    return router
