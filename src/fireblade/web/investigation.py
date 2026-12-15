"""Host routes for analyst observations, workbook exports and disk navigation."""

import hashlib
import json
import shutil
from pathlib import Path
from typing import Annotated, Literal

from dissect.evidence.exception import EWFError
from dissect.target.exceptions import Error as DiskError
from fastapi import Depends, Header, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse

from fireblade.core import case_workspace as ws
from fireblade.core import graph_icons
from fireblade.core.disk import image_segments
from fireblade.core.disk_browser import (
    VIRTUAL_DISK_EXTENSIONS,
    browse,
    entry_info,
    image_entry,
    open_image,
)
from fireblade.core.timestamps import canonical_time
from fireblade.web import (
    case_information,
    grid_review,
    incident_documents,
    observation_context,
    row_tags,
    scenario,
    timeline_views,
    tracking,
    tracking_sheet,
)
from fireblade.web.export_templates import selected
from fireblade.web.service import ServiceError, _case_operation


async def graph_component_payload(request: Request):
    """Bound the upload before JSON parsing, including requests without Content-Length."""
    limit = 1024 * 1024
    content_length = request.headers.get("content-length", "")
    if content_length.isdecimal() and int(content_length) > limit:
        raise HTTPException(413, "A custom graph component request is limited to 1 MiB.")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > limit:
            raise HTTPException(413, "A custom graph component request is limited to 1 MiB.")
        body.extend(chunk)
    try:
        payload = json.loads(body)
    except (ValueError, RecursionError) as error:
        raise HTTPException(400, "Invalid custom graph component JSON.") from error
    if not isinstance(payload, dict) or set(payload) != {"name", "image"}:
        raise HTTPException(400, "A custom graph component needs a name and an image.")
    return payload


def register(app, library):
    base = "/api/cases/{identifier}"

    def operation(fn):
        from functools import wraps

        guarded = _case_operation(fn)

        @wraps(fn)
        def call(identifier, *args, **kwargs):
            try:
                return guarded(library, identifier, *args, **kwargs)
            except (OSError, ValueError, KeyError, TypeError, DiskError, EWFError) as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

        # FastAPI sees the public parameters, excluding the bound library.
        from inspect import signature

        signature_ = signature(fn)
        call.__signature__ = signature_.replace(parameters=list(signature_.parameters.values())[1:])
        return call

    @app.get(base + "/information")
    @operation
    def load_case_information(library, identifier: str):
        return case_information.details(library, identifier)

    @app.put(base + "/information")
    @operation
    def save_case_information(library, identifier: str, payload: dict):
        return case_information.update(library, identifier, payload)

    @app.get(base + "/incident-context")
    @operation
    def get_incident_context(library, identifier: str):
        data = ws.load(library.library.folder(identifier))
        return {"fields": incident_documents.FIELDS, "values": data.get("incident_context", {})}

    @app.put(base + "/incident-context")
    @operation
    def save_incident_context(library, identifier: str, payload: dict):
        folder = library.library.folder(identifier)
        if set(payload) - set(incident_documents.FIELDS):
            raise ValueError("Unknown incident context field.")
        context = {
            key: ws._text(value, incident_documents.FIELDS[key], 4000, allow_empty=True)
            for key, value in payload.items()
        }
        if context.get("discovered"):
            context["discovered"] = canonical_time(
                ws._date(context["discovered"], "Incident discovery"),
                library.library.read(identifier)["display_timezone"],
            )
        ws.mutate(folder, lambda data: data.setdefault("incident_context", {}).update(context))
        return get_incident_context(identifier)

    @app.get(base + "/incident-context.docx")
    @operation
    def export_incident_context(library, identifier: str, template_token: str = ""):
        folder = library.library.folder(identifier)
        data = ws.load(folder)
        content = incident_documents.intake(
            library.library.read(identifier)["name"],
            data,
            template=selected(folder, "intake", template_token),
            display_timezone=library.library.read(identifier)["display_timezone"],
        )
        return Response(
            content,
            media_type=incident_documents.DOCX,
            headers={
                "Content-Disposition": f'attachment; filename="incident-{identifier[:8]}.docx"',
            },
        )

    @app.get(base + "/scenario")
    @operation
    def get_scenario(library, identifier: str):
        return scenario.correlate(library, identifier)

    @app.get(base + "/graph/components")
    @operation
    def list_graph_components(library, identifier: str):
        library.library.read(identifier)
        return {
            "components": ws.load(library.library.folder(identifier)).get("graph_components", [])
        }

    @app.post(base + "/graph/components")
    @operation
    def add_graph_component(
        library, identifier: str, payload: Annotated[dict, Depends(graph_component_payload)]
    ):
        library.library.read(identifier)
        item = {
            "id": ws.identifier(),
            "name": ws._text(payload["name"], "Component name", 80),
            "image": graph_icons.normalize(payload["image"]),
        }

        def add(data):
            data.setdefault("graph_components", []).append(item)
            return item

        return update_workspace(library.library.folder(identifier), add)

    @app.delete(base + "/graph/components/{component_id}")
    @operation
    def remove_graph_component(library, identifier: str, component_id: str):
        library.library.read(identifier)

        def remove(data):
            components = data.get("graph_components", [])
            item = next((item for item in components if item["id"] == component_id), None)
            if item is None:
                raise HTTPException(404, "This custom component is missing from this case.")
            if any(
                node.get("component_id") == component_id
                for graph in data.get("analyst_graphs", [])
                for node in graph["nodes"]
            ):
                raise HTTPException(409, "A saved graph still uses this custom component.")
            components.remove(item)
            return {"deleted": True}

        return update_workspace(library.library.folder(identifier), remove)

    @app.get(base + "/graph/diagrams")
    @operation
    def list_diagrams(library, identifier: str):
        return {"graphs": ws.load(library.library.folder(identifier)).get("analyst_graphs", [])}

    @app.post(base + "/graph/diagrams")
    @operation
    def save_diagram(library, identifier: str, payload: dict):
        key = ws._key(payload) if "id" in payload else ws.identifier()
        folder = library.library.folder(identifier)

        def change(data):
            fields = ws.diagram_fields(
                payload, {item["id"] for item in data.get("graph_components", [])}
            )
            diagrams = data.setdefault("analyst_graphs", [])
            previous = next((graph for graph in diagrams if graph["id"] == key), None)
            if payload.get("revision") != (previous or {}).get("revision"):
                raise HTTPException(
                    409,
                    "This graph changed in another window. Reopen the saved graph to review it.",
                )
            if any(
                graph["id"] != key and graph["name"].casefold() == fields["name"].casefold()
                for graph in diagrams
            ):
                raise ValueError("Choose a different name for this graph.")

            def references(graph):
                return {
                    (ref["record"], ref["line"])
                    for node in graph["nodes"]
                    if (ref := node.get("reference"))
                }

            for record, line in references(fields) - (references(previous) if previous else set()):
                row_tags.read_reference(library, identifier, record, line, lambda *_: True)
            item = {"id": key, **fields, "revision": ws.identifier()}
            if previous is None:
                diagrams.append(item)
            else:
                diagrams[diagrams.index(previous)] = item
            return item

        return update_workspace(folder, change)

    @app.get(base + "/graph/correlations")
    @operation
    def get_correlations(
        library,
        identifier: str,
        minutes: Annotated[int, Query(ge=5, le=1440)] = 30,
        include_false_positives: bool = False,
    ):
        from fireblade.web import graph_correlations

        return graph_correlations.correlate(library, identifier, minutes, include_false_positives)

    @app.get(base + "/tracking")
    @operation
    def get_tracking(
        library,
        identifier: str,
        tag: Annotated[list[str] | None, Query()] = None,
        fp: bool = False,
        minutes: int = 30,
        machine: Annotated[str, Query(max_length=200)] = "",
        q: Annotated[str, Query(max_length=500)] = "",
    ):
        data = row_tags.load_tracking(library, identifier)
        events = tracking.selected_events(data, tag or (), fp, machine=machine, query=q)
        all_events = data.get("evidence_events", [])
        machines = {
            event["machine"].casefold(): event["machine"]
            for event in all_events
            if event["machine"]
        }
        return {
            "events": events,
            "sheet": tracking_sheet.layout(data),
            "tags": sorted(
                {tag for event in all_events for tag in event["tags"]}, key=str.casefold
            ),
            "machines": [machines[key] for key in sorted(machines)],
            "connections": tracking.relationships(events, minutes),
        }

    @app.get(base + "/tracking/sheet")
    @operation
    def get_tracking_sheet(library, identifier: str):
        return tracking_sheet.layout(row_tags.load_tracking(library, identifier))

    @app.patch(base + "/tracking/sheet")
    @operation
    def patch_tracking_sheet(library, identifier: str, payload: dict):
        try:
            return tracking_sheet.apply(
                library.library.folder(identifier),
                payload,
                library.library.read(identifier)["display_timezone"],
            )
        except tracking_sheet.SheetConflict as error:
            raise HTTPException(409, str(error)) from error

    @app.get(base + "/tracking/tags")
    @operation
    def get_saved_tags(library, identifier: str):
        return {"tags": tracking.saved_tags(row_tags.load_tracking(library, identifier))}

    @app.get(base + "/tracking/graph")
    @operation
    def get_tagged_graph(
        library, identifier: str, tag: str = "", offset: Annotated[int, Query(ge=0)] = 0
    ):
        folder = library.library.folder(identifier)
        data = row_tags.load_tracking(library, identifier)
        tracking.restore_observation_rows(folder, data)
        return tracking.tagged_graph(data, tag, offset)

    @app.get(base + "/hypotheses")
    @operation
    def list_hypotheses(library, identifier: str):
        data = row_tags.load_tracking(library, identifier)
        observations = tracking.selected_events(data, include_fp=True)
        return {
            "hypotheses": data.get("hypotheses", []),
            "observations": [
                {
                    key: event[key]
                    for key in ("id", "description", "time", "machine", "verdict", "origin")
                }
                for event in observations
            ],
        }

    @app.post(base + "/hypotheses")
    @operation
    def save_hypothesis(library, identifier: str, payload: dict):
        fields = ws.hypothesis_fields(payload)
        key = payload.get("id")
        folder = library.library.folder(identifier)

        def change(data):
            event_ids = {event["id"] for event in data.get("evidence_events", [])}
            if any(link["event"] not in event_ids for link in fields["links"]):
                raise ValueError("A linked observation is no longer in this case.")
            hypotheses = data.setdefault("hypotheses", [])
            if key is None:
                item = {"id": ws.identifier()}
                hypotheses.append(item)
            else:
                item = _hypothesis(hypotheses, key, payload.get("revision"))
            item.update(fields, revision=ws.identifier(), updated=ws.stamp())
            return item

        return update_workspace(folder, change)

    @app.delete(base + "/hypotheses/{hypothesis_id}")
    @operation
    def delete_hypothesis(library, identifier: str, hypothesis_id: str, revision: str):
        def change(data):
            hypotheses = data.get("hypotheses", [])
            hypotheses.remove(_hypothesis(hypotheses, hypothesis_id, revision))

        ws.mutate(library.library.folder(identifier), change)
        return {"removed": hypothesis_id}

    @app.get(base + "/tracking/export/{format}")
    @operation
    def export_tracking(
        library,
        identifier: str,
        format: str,
        tag: Annotated[list[str] | None, Query()] = None,
        fp: bool = False,
        language: str = "fr",
        template_token: str = "",
        machine: Annotated[str, Query(max_length=200)] = "",
        q: Annotated[str, Query(max_length=500)] = "",
    ):
        folder = library.library.folder(identifier)
        data = row_tags.load_tracking(library, identifier)
        events = tracking.selected_events(data, tag or (), fp, machine=machine, query=q)
        evidence = [*tracking.inventory(folder), *data.get("disk_files", [])]
        if format == "xlsx":
            body = tracking.workbook(
                tracking.tables(
                    data,
                    events,
                    evidence,
                    display_timezone=library.library.read(identifier)["display_timezone"],
                ),
                template=selected(folder, "tracking", template_token),
            )
            media = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        elif format in ("html", "docx"):
            from fireblade.web import case_information, client_documents

            case = library.library.read(identifier)
            name = case["name"]
            markup = client_documents.tracking_report(
                name,
                data,
                events,
                evidence,
                language=language,
                display_timezone=case.get("display_timezone", "UTC"),
                case_information=case_information.details(library, identifier),
            )
            body = (
                client_documents.word(
                    markup,
                    name,
                    subject="Investigation report",
                    template=selected(folder, "report", template_token),
                )
                if format == "docx"
                else markup
            )
            media = incident_documents.DOCX if format == "docx" else "text/html; charset=utf-8"
        else:
            raise ValueError("Unknown tracking export format.")
        return Response(
            body,
            media_type=media,
            headers={
                "Content-Disposition": f'attachment; filename="investigation-{identifier[:8]}.{format}"'
            },
        )

    @app.post(base + "/tracking/events")
    @operation
    def save_event(library, identifier: str, payload: dict):
        folder = library.library.folder(identifier)
        fields = tracking.event_fields(
            payload, library.library.read(identifier)["display_timezone"]
        )
        existing = payload.get("id")
        if existing:

            def edit(data):
                tracking.restore_observation_rows(folder, data)
                entry = next(
                    (e for e in data.get("evidence_events", []) if e["id"] == existing), None
                )
                if entry is None:
                    raise ValueError("This observation no longer exists.")
                row_tags.edit_event(data, entry, fields)
                return entry

            return update_workspace(folder, edit)

        index = int(payload["analysis"])
        case = library._recorded_case(identifier, index, payload.get("recorded_path"))
        origin, values, info = source_record(
            library,
            identifier,
            index,
            int(payload["row"]),
            payload.get("column"),
            case=case,
        )
        suggested, sources = row_tags.evidence_fields(library, identifier, origin, values, info)
        context = observation_context.enrich(library, identifier, [(origin, values, info)])[
            (origin["record"], origin["line"])
        ]
        observation_context.suggest_description(suggested, sources, context)
        fields.update({key: value for key, value in suggested.items() if key not in payload})
        origin["machine"] = fields["machine"]
        fields["description"] = fields["description"] or origin.get("value", "")

        def save(data):
            tracking.restore_observation_rows(folder, data)
            events = data.setdefault("evidence_events", [])
            entry = next(
                (
                    e
                    for e in events
                    if tracking.observation_record(e) == (origin["record"], origin["line"])
                ),
                None,
            )
            if entry is None:
                entry = {"id": ws.identifier(), "added": ws.stamp()}
                events.append(entry)
            entry.update(origin=origin, field_sources=sources)
            if context.get("summary") or context.get("limited"):
                entry["context"] = context
            row_tags.edit_event(data, entry, fields)
            return entry

        return update_workspace(folder, save)

    @app.post(base + "/tracking/bookmarks")
    @operation
    def import_bookmarks(library, identifier: str, payload: dict):
        folder = library.library.folder(identifier)
        index = int(payload["analysis"])
        case = library._recorded_case(identifier, index, payload.get("recorded_path"))
        with case.lock, case.operation():
            marks = case.db.execute(
                "SELECT row_id,note FROM bookmarks WHERE column_id=? ORDER BY row_id LIMIT 501",
                [case.ROW_NOTE],
            ).fetchall()
        if len(marks) > 500:
            raise ValueError("This grid has more than 500 bookmarks. Tag selected rows instead.")
        prepared, seeds = [], []
        for row, note in marks:
            origin, values, info = source_record(library, identifier, index, row, case=case)
            prepared.append((origin, note, values, info))
            seeds.append((origin, values, info))
        contexts = observation_context.enrich(library, identifier, seeds)
        new_events = []
        for origin, note, values, info in prepared:
            context = contexts[(origin["record"], origin["line"])]
            suggestions, sources = row_tags.local_fields(origin, values, info)
            observation_context.suggest_description(suggestions, sources, context)
            if note and note != "bookmarked":
                suggestions["description"] = note[:4000]
                sources.pop("description", None)
            fields = tracking.event_fields(
                {
                    "machine": origin["machine"],
                    **suggestions,
                    "tags": ["Bookmark"],
                }
            )
            event = dict(
                fields, id=ws.identifier(), added=ws.stamp(), origin=origin, field_sources=sources
            )
            if context.get("summary") or context.get("limited"):
                event["context"] = context
            new_events.append(event)

        def save(data):
            tracking.restore_observation_rows(folder, data)
            events = data.setdefault("evidence_events", [])
            keys = {tracking.observation_record(e) for e in events}
            added = [
                e for e in new_events if (e["origin"]["record"], e["origin"]["line"]) not in keys
            ]
            events.extend(added)
            return {"added": len(added), "already_tagged": len(new_events) - len(added)}

        return update_workspace(folder, save)

    @app.get(base + "/tracking/rewrite")
    def rewrite_settings(identifier: str):
        library.library.folder(identifier)
        return {"enabled": tracking.rewrite_configured()}

    @app.post(base + "/tracking/rewrite")
    def rewrite_description(identifier: str, payload: dict):
        library.library.folder(identifier)
        try:
            return {"description": tracking.rewrite(payload.get("description"))}
        except (ValueError, OSError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get(base + "/tracking/row")
    @operation
    def get_record(
        library,
        identifier: str,
        analysis: int,
        row: int,
        column: int | None = None,
        recorded_path: str | None = None,
    ):
        case = library._recorded_case(identifier, analysis, recorded_path)
        origin, values, info = source_record(library, identifier, analysis, row, column, case=case)
        folder = library.library.folder(identifier)
        data = row_tags.load_tracking(library, identifier)
        tracking.restore_observation_rows(folder, data)
        existing = next(
            (
                e
                for e in data.get("evidence_events", [])
                if tracking.observation_record(e) == (origin["record"], origin["line"])
            ),
            None,
        )
        suggestions, sources = row_tags.evidence_fields(library, identifier, origin, values, info)
        context = observation_context.enrich(library, identifier, [(origin, values, info)])[
            (origin["record"], origin["line"])
        ]
        observation_context.suggest_description(suggestions, sources, context)
        return {
            "origin": origin,
            "time": suggestions.get("time"),
            "event": existing,
            "selection": origin.get("value") or "",
            "suggestions": suggestions,
            "field_sources": sources,
            "context": context if context.get("summary") or context.get("limited") else None,
        }

    @app.get(base + "/tracking/source")
    @operation
    def get_field_source(library, identifier: str, record: str, line: int):
        return row_tags.field_proof(library, identifier, record, line)

    @app.get(base + "/tracking/events/{event_id}")
    @operation
    def get_event(library, identifier: str, event_id: str):
        data = row_tags.load_tracking(library, identifier)
        entry = next(
            (item for item in data.get("evidence_events", []) if item["id"] == event_id), None
        )
        if entry is None:
            raise ValueError("This observation is no longer in the investigation log.")
        return entry

    @app.post(base + "/tracking/events/{event_id}/context")
    @operation
    def refresh_observation_context(library, identifier: str, event_id: str):
        folder = library.library.folder(identifier)
        data = row_tags.load_tracking(library, identifier)
        tracking.restore_observation_rows(folder, data)
        entry = next(
            (event for event in data.get("evidence_events", []) if event["id"] == event_id), None
        )
        identity = tracking.observation_record(entry) if entry else None
        if not identity:
            raise ValueError("The original evidence for this observation is unavailable.")

        def read(index, row, case, _label):
            return source_record(library, identifier, index, row, case=case)

        seed = row_tags.read_reference(library, identifier, *identity, read)
        context = observation_context.enrich(library, identifier, [seed])[identity]

        def save(data):
            tracking.restore_observation_rows(folder, data)
            current = next(
                (event for event in data.get("evidence_events", []) if event["id"] == event_id),
                None,
            )
            if not current or tracking.observation_record(current) != identity:
                raise ValueError("The original evidence link changed. Reopen the observation.")
            current["context"] = context
            return context

        return update_workspace(folder, save)

    @app.delete(base + "/tracking/events/{event_id}")
    @operation
    def delete_event(library, identifier: str, event_id: str):
        def remove(data):
            for record, entries in list(data.get("row_marks", {}).items()):
                for line, mark in list(entries.items()):
                    if mark.get("event") == event_id:
                        row_tags.discard_mark(data["row_marks"], record, line)
            data["evidence_events"] = [
                event for event in data.get("evidence_events", []) if event["id"] != event_id
            ]
            for item in data.get("hypotheses", []):
                links = [link for link in item["links"] if link["event"] != event_id]
                if len(links) != len(item["links"]):
                    item.update(links=links, revision=ws.identifier(), updated=ws.stamp())

        ws.mutate(library.library.folder(identifier), remove)
        return {"removed": event_id}

    @app.post(base + "/tracking/indicator")
    @operation
    def indicator_from_cell(library, identifier: str, payload: dict):
        from fireblade.core.ioc_hunt import indicator

        folder = library.library.folder(identifier)
        index = int(payload["analysis"])
        case = library._recorded_case(identifier, index, payload.get("recorded_path"))
        origin, _, _ = source_record(
            library,
            identifier,
            index,
            int(payload["row"]),
            int(payload["column"]),
            case=case,
            value_limit=None,
        )
        raw = origin["value"]
        try:
            parsed = indicator(raw, payload.get("kind") or "")
        except (ValueError, UnicodeError) as exc:
            raise ValueError(
                "This cell is not a supported indicator. Choose an IP address, domain, HTTP(S) URL or file hash."
            ) from exc
        if not payload.get("declare"):
            return {"value": parsed.value, "kind": parsed.kind}
        if payload.get("machine"):
            origin["machine"] = ws._text(payload["machine"], "Machine", 200)
        return ws.add_ioc(folder, raw, parsed.kind, source="Analysis grid", observation=origin)

    @app.get(base + "/disk-images")
    @operation
    def list_images(library, identifier: str):
        return {
            "images": [
                public_image(image)
                for image in ws.load(library.library.folder(identifier)).get("disk_images", [])
            ]
        }

    @app.post(base + "/disk-images")
    @operation
    def register_image(library, identifier: str, payload: dict):
        folder = library.library.folder(identifier)
        return public_image(
            register_case_image(
                folder, payload.get("source"), recovery_key=payload.get("recovery_key")
            )
        )

    @app.get(base + "/disk-files/{record_id}")
    @operation
    def download_collected_file(library, identifier: str, record_id: str):
        folder = library.library.folder(identifier)
        ws._key({"id": record_id})
        captured = next(
            (item for item in ws.load(folder).get("disk_files", []) if item["id"] == record_id),
            None,
        )
        if captured is None:
            raise HTTPException(status_code=404, detail="This file is not in the case.")
        relative = Path("Disks") / "explorer" / record_id / "evidence.bin"
        copies = [
            path
            for root in case_information.portable_roots(folder)
            if (path := root / relative).is_file() and path.resolve() == path
        ]
        if not copies:
            raise HTTPException(status_code=404, detail="The case copy is unavailable.")
        if len(copies) != 1:
            raise HTTPException(
                status_code=409, detail="Several case copies match this collection receipt."
            )
        path = copies[0]
        with path.open("rb") as stream:
            before = path.stat()
            if before.st_size != captured["size"]:
                raise HTTPException(
                    status_code=409,
                    detail="The case copy has a different size from its collection receipt.",
                )
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        after = path.stat()
        if digest != captured["sha256"] or (
            before.st_dev,
            before.st_ino,
            before.st_size,
            before.st_mtime_ns,
            before.st_ctime_ns,
        ) != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns):
            raise HTTPException(
                status_code=409, detail="The case copy does not match its recorded fingerprint."
            )
        return FileResponse(path, media_type="application/octet-stream", filename=captured["name"])

    @app.get(base + "/disk-images/{image_id}/files")
    @operation
    def list_image_files(
        library,
        identifier: str,
        image_id: str,
        partition: int,
        response: Response,
        path: str = "/",
        offset: int = 0,
        q: Annotated[str, Query(max_length=255)] = "",
        kind: Literal["", "directory", "file"] = "",
        sort: Literal["", "name", "kind", "size", "created", "modified"] = "",
        descending: bool = False,
        recovery_key: Annotated[str, Header(alias="X-BitLocker-Recovery-Key")] = "",
    ):
        image = get_image(library.library.folder(identifier), image_id, recovery_key=recovery_key)
        response.headers["Cache-Control"] = "no-store"
        result = browse(
            image["source"],
            partition,
            path,
            offset,
            query=q,
            kind=kind,
            sort=sort,
            descending=descending,
            recovery_key=recovery_key,
        )
        verify_image(image)
        return result

    @app.get(base + "/disk-images/{image_id}/preview")
    @operation
    def preview_image_file(
        library,
        identifier: str,
        image_id: str,
        partition: int,
        path: str,
        response: Response,
        recovery_key: Annotated[str, Header(alias="X-BitLocker-Recovery-Key")] = "",
    ):
        response.headers["Cache-Control"] = "no-store"
        image = get_image(library.library.folder(identifier), image_id, recovery_key=recovery_key)
        with open_image(image["source"], recovery_key=recovery_key) as target:
            node = image_entry(target, partition, path)
            if not node.is_file():
                raise ValueError("Select a regular file.")
            with node.open("rb") as source:
                sample = source.read(4097)
        verify_image(image)
        text = sample[:4096].decode("utf-8", errors="replace")
        binary = "\0" in text or text.count("\ufffd") > 4
        return {
            "content": sample[:4096].hex(" ") if binary else text,
            "truncated": len(sample) > 4096,
            "binary": binary,
        }

    @app.post(base + "/disk-images/{image_id}/files")
    @operation
    def collect_image_file(library, identifier: str, image_id: str, payload: dict):
        folder = library.library.folder(identifier)
        image = get_image(folder, image_id, recovery_key=payload.get("recovery_key"))
        partition, path = int(payload["partition"]), payload["path"]
        data = ws.load(folder)
        for captured in data.get("disk_files", []):
            if (captured["image"], captured["partition"], captured["file"]) == (
                image_id,
                partition,
                path,
            ):
                return captured
        record_id = ws.identifier()
        destination = folder / "Disks" / "explorer" / record_id
        destination.mkdir(parents=True)
        try:
            with open_image(image["source"], recovery_key=payload.get("recovery_key")) as target:
                node = image_entry(target, partition, path)
                meta = entry_info(node)
                if meta["kind"] != "file":
                    raise ValueError("Only regular files can be collected.")
                if meta["size"] > 2 * 1024**3:
                    raise ValueError("The explorer collects individual files up to 2 GiB.")
                digest, copied = hashlib.sha256(), 0
                # Keep the in-image name as metadata. It cannot become a host path.
                with (
                    node.open("rb") as incoming,
                    (destination / "evidence.bin").open("xb") as output,
                ):
                    while block := incoming.read(1024 * 1024):
                        copied += len(block)
                        if copied > meta["size"]:
                            raise ValueError("The file exceeds its in-image size.")
                        output.write(block)
                        digest.update(block)
                if copied != meta["size"]:
                    raise ValueError("The extracted file is truncated.")
            verify_image(image)
            captured = dict(
                meta,
                id=record_id,
                image=image_id,
                disk=image["name"],
                file=path,
                partition=partition,
                sha256=digest.hexdigest(),
                collected=ws.stamp(),
            )
            ws.mutate(folder, lambda data: data.setdefault("disk_files", []).append(captured))
            return captured
        except BaseException:
            shutil.rmtree(destination)
            raise


def _hypothesis(items, key, revision):
    item = next((entry for entry in items if entry["id"] == key), None)
    if item is None:
        raise ValueError("This hypothesis is no longer in the case.")
    if revision != item["revision"]:
        raise ValueError("The hypothesis changed. Reopen it before saving.")
    return item


def update_workspace(folder, change):
    result = None

    def apply(data):
        nonlocal result
        result = change(data)

    ws.mutate(folder, apply)
    return result


def source_record(library, identifier, index, row, column=None, *, case=None, value_limit=4000):
    case = case if case is not None else library._case_for(identifier, index)
    folder = library.library.folder(identifier)
    with case.lock, case.operation():
        columns = list(case.headers)
        result = case.rows_by_ids([row]).get(row)
        if result is None:
            raise ServiceError("This record no longer exists.")
        values = dict(zip(columns, result[1:]))
        info = case.info
        references = info.get("row_sources") or []
        source = str(info.get("path") or "")
        if case.sparse:
            manifest = Path(source)
            if not manifest.is_file():
                manifest = (
                    case.path.parent.parent / "results" / manifest.parent.name / manifest.name
                )
            if not manifest.is_file():
                raise ServiceError("The combined grid source references are unavailable.")
            else:
                references = json.loads(manifest.read_text(encoding="utf-8"))["sources"]
        match = next(
            (
                source
                for source in references
                if source["first_row"] <= row < source["first_row"] + source["rows"]
            ),
            None,
        )
        path = str(match["path"] if match else case.path)
        aliases = grid_review.portable_aliases(folder) if match else None
        record = grid_review.record_path(library, folder, case, path, aliases)
        raw_row = row - match["first_row"] + 1 if match else row
        if references and match is None:
            raise ServiceError("The original row could not be located.")
        file = str(values.get(columns[1]) or source) if references else source
        declared = next(
            (
                str(values[name]).strip()
                for name in ("Hôte déclaré", "Hôte")
                if name in info["headers"] and values.get(name) and str(values[name]).strip()
            ),
            "",
        )
        machine = declared or next(
            (
                str(value)
                for key, value in values.items()
                if value
                and key.casefold()
                in (
                    "computer",
                    "computername",
                    "hostname",
                    "host",
                    "machine",
                    "devicename",
                    "device_name",
                )
            ),
            "",
        )
        origin = {
            "record": record,
            "record_resolution": "bound",
            "line": raw_row,
            "file": file,
            "machine": machine[:200],
            "artifact": str(values.get(columns[0]) or "")
            if references
            else library._label(info, case.path),
        }
        if column is not None:
            if not 0 <= column < len(columns):
                raise ServiceError("Choose an evidence cell.")
            value = result[column + 1]
            origin.update(
                column=columns[column], value=str(value if value is not None else "")[:value_limit]
            )
        clocks = timeline_views.saved_clocks(folder)
        clock = clocks.get(record) or clocks.get(timeline_views.clock_path(folder, case.path))
        if case.sparse:
            info = dict(info, event_clock=columns[3])
        return (
            origin,
            values,
            dict(
                info,
                observation_clock=row_tags.observation_clock(case, row, info, clock),
                derived=case.derived,
            ),
        )


IMAGE_EXTENSIONS = {".e01", ".raw", ".dd", ".img", ".000", ".001", *VIRTUAL_DISK_EXTENSIONS}
PARTITION_SCHEMA = 3


def _partition_identity(partitions):
    """Stable partition slots, regardless of whether BitLocker was unlocked."""
    return tuple(
        (part["index"], "BitLocker" if part.get("bitlocker") else part["type"])
        for part in partitions
    )


def register_case_image(folder, given, *, expected_segments=None, recovery_key=""):
    given = ws._text(given, "Image path", 4096)
    source = Path(given).expanduser().resolve()
    if source == folder or folder in source.parents:
        raise ValueError("Mount the original image separately from the case folder.")
    if source.suffix.casefold() not in IMAGE_EXTENSIONS:
        raise ValueError("Select an E01, raw, numbered raw start or standalone virtual disk image.")
    segments = image_state(source)
    if expected_segments is not None and segments != expected_segments:
        raise ValueError("The disk image or its segments changed. Register the image again.")
    partitions = browse(source, recovery_key=recovery_key)["partitions"]
    if image_state(source) != segments:
        raise ValueError("The disk image changed while opening it.")
    image = {
        "id": ws.identifier(),
        "source": str(source),
        "name": source.name,
        "partitions": partitions,
        "partition_schema": PARTITION_SCHEMA,
        "segments": segments,
        "registered": ws.stamp(),
    }

    def save(data):
        images = data.setdefault("disk_images", [])
        existing = next(
            (
                i
                for i in images
                if i["source"] == image["source"]
                and i["segments"] == segments
                and _partition_identity(i["partitions"]) == _partition_identity(partitions)
            ),
            None,
        )
        if existing:
            existing["partitions"] = partitions
            existing["partition_schema"] = PARTITION_SCHEMA
            return existing
        images.append(image)
        return image

    return update_workspace(folder, save)


def image_state(source):
    result = []
    for path in image_segments(source):
        if not path.is_file() or path.is_symlink():
            raise ValueError("Every disk image segment must be a regular file.")
        stat = path.stat()
        result.append([path.name, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns])
    return result


def verify_image(image):
    if image_state(image["source"]) != image["segments"]:
        raise ValueError("The disk image or its segments changed. Register the image again.")


def get_image(folder, image_id, *, recovery_key=""):
    for image in ws.load(folder).get("disk_images", []):
        if image["id"] == image_id:
            verify_image(image)
            # Earlier releases enumerated clear filesystems before encrypted
            # partitions or collapsed unused physical partition slots.
            # Preserve the meaning of old image/partition receipts.
            if image.get("partition_schema") != PARTITION_SCHEMA:
                actual = browse(image["source"], recovery_key=recovery_key)["partitions"]
                verify_image(image)
                if _partition_identity(actual) != _partition_identity(image["partitions"]):
                    raise ValueError(
                        "The partition order of this registered image has changed. "
                        "Register the image again; existing collected files keep their old receipt."
                    )
            return image
    raise ValueError("This case has no such disk image.")


def public_image(image):
    return {key: image[key] for key in ("id", "name", "source", "partitions", "registered")}
