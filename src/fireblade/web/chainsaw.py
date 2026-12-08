"""Run Chainsaw's native rules against verified EVTX copies and keep its results as a grid."""

from __future__ import annotations

import csv
import hashlib
import json
import os
import shutil
import uuid
from pathlib import Path

from fireblade.core.collection import check_cancel, execute
from fireblade.core.engine import Case
from fireblade.core.layout import write_json
from fireblade.core.models import AnalysisSnapshot, View
from fireblade.core.sessions import write_session

HEADERS = (
    "Timestamp",
    "Chainsaw rule",
    "Level",
    "Group",
    "Kind",
    "Computer",
    "Channel",
    "Event ID",
    "Event record ID",
    "Source file",
    "Source SHA-256",
    "Result line",
)


def available(root):
    if not root:
        return False
    pack = Path(root) / "Chainsaw"
    return os.access(pack / "chainsaw", os.X_OK) and (pack / "rules").is_dir()


def verified_inputs(case_folder, inputs, progress):
    origins = {}
    seen = set()
    for report in sorted((case_folder / "collections").glob("*/collection.json")):
        if report.is_symlink() or report.parent.is_symlink() or report.parent.parent.is_symlink():
            continue
        for record in json.loads(report.read_bytes()).get("files", []):
            if "EvtxECmd" not in (record.get("tools") or []) or not record.get("sha256"):
                continue
            source, expected = Path(record["path"]), record["sha256"]
            if (source, expected) in seen:
                continue
            seen.add((source, expected))
            check_cancel()
            if progress:
                progress(f"Verifying {source.name}")
            digest = hashlib.sha256()
            copy = inputs / f"{len(origins):06d}.evtx"
            with source.open("rb") as incoming, copy.open("xb") as outgoing:
                while block := incoming.read(1024 * 1024):
                    check_cancel()
                    digest.update(block)
                    outgoing.write(block)
            if digest.hexdigest() != expected:
                raise ValueError(f"{source.name} changed since it was imported.")
            origins[str(copy)] = (str(source), expected)
    if not origins:
        raise ValueError("Import a collection containing Windows event logs first.")
    return origins


def result_table(raw, table, origins):
    count = 0
    with raw.open("rb") as hits, table.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(HEADERS)
        for line_number, line in enumerate(
            iter(lambda: hits.readline(16 * 1024 * 1024 + 1), b""), 1
        ):
            check_cancel()
            if len(line) > 16 * 1024 * 1024:
                raise ValueError("A Chainsaw result exceeds the supported 16 MiB per record.")
            result = json.loads(line)
            if not isinstance(result, dict):
                raise ValueError("A Chainsaw result must be an object.")
            documents = (
                result.get("documents")
                if result.get("kind") == "aggregate"
                else [result.get("document")]
            )
            if not isinstance(documents, list) or not documents:
                raise ValueError("A Chainsaw result has no source document.")
            for doc in documents:
                if not isinstance(doc, dict) or not isinstance(doc.get("path"), str):
                    raise ValueError("A Chainsaw result has an invalid document reference.")
                if doc["path"] not in origins:
                    raise ValueError("A Chainsaw result references an unverified source document.")
                try:
                    system = doc.get("data", {}).get("Event", {}).get("System", {})
                except AttributeError as exc:
                    raise ValueError("A Chainsaw result has an invalid event record.") from exc
                if not isinstance(system, dict):
                    raise ValueError("A Chainsaw result has an invalid event record.")
                path, digest = origins[doc["path"]]
                count += 1
                writer.writerow(
                    (
                        result.get("timestamp"),
                        result.get("name"),
                        result.get("level"),
                        result.get("group"),
                        result.get("kind"),
                        system.get("Computer"),
                        system.get("Channel"),
                        system.get("EventID"),
                        system.get("EventRecordID"),
                        path,
                        digest,
                        line_number,
                    )
                )
    return count


def run(library, identifier, progress=None):
    if not available(library.tools_root):
        raise ValueError("Chainsaw is unavailable. Use the Host image or install its tool pack.")
    case_folder = library.library.folder(identifier)
    pack = library.tools_root / "Chainsaw"
    run_dir = case_folder / "collections" / ("chainsaw-" + uuid.uuid4().hex)
    inputs = run_dir / "inputs"
    inputs.mkdir(parents=True)
    try:
        try:
            origins = verified_inputs(case_folder, inputs, progress)
            raw = run_dir / "results.jsonl"
            if progress:
                progress(f"Chainsaw is checking {len(origins)} verified event log(s)")
            execute(
                [
                    str(pack / "chainsaw"),
                    "hunt",
                    str(inputs),
                    "--rule",
                    str(pack / "rules"),
                    "--jsonl",
                    "--output",
                    str(raw),
                    "-q",
                ],
                str(pack),
                run_dir / "chainsaw.log",
            )
        finally:
            shutil.rmtree(inputs, ignore_errors=True)
        csv_path = run_dir / "Chainsaw findings.csv"
        count = result_table(raw, csv_path, origins)
        database = run_dir / "findings.timeline"
        case = Case(database)
        try:
            case.import_csv(csv_path, provenance={"label": "Chainsaw findings"})
            info = dict(case.info)
        finally:
            case.close()
        write_session(
            run_dir / "collection.fireblade-session",
            [
                AnalysisSnapshot(
                    path=str(database),
                    source_info=info,
                    view=View(timestamp_columns=[0]),
                    header_state=b"",
                )
            ],
            0,
        )
        # Collection packages retain the native JSONL, including the result-line citations.
        sources = [entry[0] for entry in origins.values()]
        write_json(
            run_dir / "collection.json",
            dict(
                format="fireblade-collection",
                version=1,
                organization="files",
                status="complete",
                source=sources[0],
                sources=sources,
                output=str(run_dir),
                documents=[],
                detection=None,
                files=[
                    dict(path=path, sha256=digest, tools=["Chainsaw"], status="complete")
                    for path, digest in origins.values()
                ],
            ),
        )
        check_cancel()
        index, _ = library._publish_import(identifier, run_dir)
    except BaseException:
        shutil.rmtree(run_dir, ignore_errors=True)
        raise
    return {
        "rows": count,
        "files": len(origins),
        "analysis": index,
        "run": str(run_dir.relative_to(case_folder)),
    }
