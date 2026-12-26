"""Forensic persistence regressions, using only small synthetic cases."""

import csv
import hashlib
import json
import os
from contextlib import closing
from pathlib import Path

import duckdb
import pytest

from fireblade.core import case_package, case_storage, case_workspace
from fireblade.core.alert_context import build_context
from fireblade.core.collection import Collection, ToolPack
from fireblade.core.engine import Case
from fireblade.core.investigation_report import build_report
from fireblade.core.investigations import InvestigationLibrary
from fireblade.core.models import AnalysisSnapshot, View
from fireblade.core.sessions import read_session, write_session
from fireblade.core.workspace_reader import WorkspaceReader


def snapshot(where, stem, rows=(("test", "1"),)):
    where.mkdir(parents=True, exist_ok=True)
    source = where / f"{stem}.csv"
    with source.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(["Name", "Value"])
        writer.writerows(rows)
    with closing(Case(where / f"{stem}.timeline")) as case:
        info = case.import_csv(source, delimiter=",")
        return AnalysisSnapshot(str(case.path), info, View(), b"")


@pytest.fixture
def uploaded_collection(tmp_path):
    library = InvestigationLibrary(tmp_path / "cases")
    data = library.create("Forensic observations")
    folder = library.folder(data["id"])
    evidence = folder / "evidence" / "upload-one"
    evidence.mkdir(parents=True)
    source = evidence / "System.evtx"
    source.write_bytes(b"synthetic source placeholder")
    sidecar = evidence / "System.metadata"
    sidecar.write_bytes(b"synthetic source companion")
    output = folder / "collections" / "review"
    (output / "results").mkdir(parents=True)
    (output / "analyses").mkdir()
    collection = Collection(evidence, output, ToolPack(tmp_path / "empty-pack"))
    csv_path = output / "results" / "events.csv"
    csv_path.write_text(
        "EventRecordId,TimeCreated,EventId,Computer,Channel,MapDescription\n"
        "7,2026-01-01T10:00:00Z,1000,PC1,System,Routine observation\n"
    )
    analysis = collection.import_result(csv_path, "EvtxECmd")
    collection.report["files"].append(
        dict(
            path=str(source),
            size=source.stat().st_size,
            sha256=hashlib.sha256(source.read_bytes()).hexdigest(),
            companions={str(sidecar): hashlib.sha256(sidecar.read_bytes()).hexdigest()},
            tools=["EvtxECmd"],
            status="complete",
            runs=[
                dict(
                    tool="EvtxECmd",
                    status="complete",
                    outputs=[dict(csv=str(csv_path), analysis=analysis)],
                )
            ],
        )
    )
    collection.save()
    docs = [
        AnalysisSnapshot(d["path"], d["source"], View.from_json(json.dumps(d["view"])), b"")
        for d in collection.report["documents"]
    ]
    data = library.save(
        data["id"], docs, 0, [dict(path=str(output), name="Review")], str(output), data["revision"]
    )
    return library, data, docs, collection, source, sidecar


def test_ce07_uploaded_evidence_eligible_for_verified_cold_archive(
    uploaded_collection, tmp_path, monkeypatch
):
    library, data, docs, collection, raw, sidecar = uploaded_collection
    archive = tmp_path / "cold.fireblade-case"

    class StopBeforeRelease(Exception):
        pass

    # Exercise real archive production/verification, but never enter the release
    # branch. The archive must be complete before this injected interruption.
    def verified(*args, **kwargs):
        case_package.export_package(*args, **kwargs)
        raise StopBeforeRelease

    monkeypatch.setattr(case_storage, "export_package", verified)
    with pytest.raises(StopBeforeRelease):
        case_storage.archive_and_release(library, data["id"], archive)
    assert library.read(data["id"]) == data
    manifest = case_package.verify_package(archive)
    assert not manifest["missing_sources"]
    restored = case_package.import_package(InvestigationLibrary(tmp_path / "restored"), archive)[
        "case"
    ]
    report = json.loads((Path(restored["active_collection"]) / "collection.json").read_text())
    assert Path(report["files"][0]["path"]).read_bytes() == raw.read_bytes()
    [companion] = report["files"][0]["companions"]
    assert Path(companion).read_bytes() == sidecar.read_bytes()


def test_ce08_uploaded_reference_survives_two_verified_portable_transfers(
    uploaded_collection, tmp_path
):
    library, data, docs, collection, raw, _sidecar = uploaded_collection
    alert = dict(
        RuleTitle="Routine observation",
        RuleID="sample",
        Level="low",
        RecordID="7",
        EventID="1000",
        Computer="PC1",
        Timestamp="2026-01-01T10:00:00Z",
        Fireblade_EVTX_Source=str(raw),
    )
    for generation in range(2):
        archive = tmp_path / f"portable-{generation}.fireblade-case"
        case_package.export_package(library, data, docs, 0, archive, include_sources=True)
        library = InvestigationLibrary(tmp_path / f"receiver-{generation}")
        data = case_package.import_package(library, archive)["case"]
        docs, _ = read_session(library.session_path(data))
        collection = Collection.reopen(data["active_collection"], ToolPack(tmp_path / "empty-pack"))
        result = build_context(collection, alert, "sample-alerts", 1, register=False)
        assert result["references"] == 1 and result["association"] == "exact"
        # No need to mutate the original alert string or raw source.
        assert alert["Fireblade_EVTX_Source"] == str(raw)


def test_ce09_investigation_report_includes_cell_notes_with_fields(tmp_path):
    doc = snapshot(tmp_path, "records", (("A", "1"), ("B", "2")))
    with closing(Case(doc.path)) as case:
        case.bookmark(1, "Only-cell-note", column=1)
        case.bookmark(2, "Row-note")
        case.bookmark(2, "Second-cell-note <exact>", column=0)
        result = build_report(WorkspaceReader([doc], active=case), "Annotated records")
        assert result["records"] == 2 and not result["errors"]
        assert "Only-cell-note" in result["html"]
        assert "Second-cell-note &lt;exact&gt;" in result["html"]
        assert "Row-note" in result["html"]
        assert "Note de cellule (Value)" in result["html"]
        assert "Note de cellule (Name)" in result["html"]


def test_ce10_missing_closed_analysis_does_not_publish_recovery(tmp_path):
    library = InvestigationLibrary(tmp_path / "cases")
    data = library.create("Recovery")
    folder = library.folder(data["id"])
    first, second = snapshot(folder, "first"), snapshot(folder, "second")
    prior = library.save(data["id"], [first], 0, [], None, data["revision"], closed=[second])
    current = library.save(data["id"], [first], 0, [], None, prior["revision"])
    Path(second.path).rename(second.path + ".not-available")
    with pytest.raises(ValueError, match="Analyse absente"):
        library.restore(data["id"], prior["revision"], current["revision"])
    assert library.read(data["id"]) == current


def test_dt01_session_writer_refuses_duplicate_canonical_path(tmp_path):
    doc = snapshot(tmp_path, "records")
    target = tmp_path / "session.fireblade-session"
    write_session(target, [doc], 0)
    original = target.read_bytes()
    alias = AnalysisSnapshot(Path(doc.path).name, doc.source_info, View(), b"")
    with pytest.raises(ValueError, match="dupliquée"):
        write_session(target, [doc], 0, closed=[alias])
    assert target.read_bytes() == original


@pytest.mark.parametrize("shared", [True, False])
def test_ce14_old_notes_are_readable_without_mutating_analysis(tmp_path, shared):
    doc = snapshot(tmp_path, "legacy", (("A", "1"), ("B", "2")))
    with closing(Case(doc.path)) as case:
        case.bookmark(2, "Legacy note")
        case.db.execute("CREATE TABLE old_notes (row_id BIGINT PRIMARY KEY,note VARCHAR)")
        case.db.execute("INSERT INTO old_notes SELECT row_id,note FROM bookmarks")
        case.db.execute("DROP TABLE bookmarks")
        case.db.execute("ALTER TABLE old_notes RENAME TO bookmarks")
    with closing(Case(doc.path, read_only=not shared, shared_read=shared)) as case:
        assert case.bookmarks() == {2: "Legacy note"}
        assert case.bookmark_count() == 1 and case.cell_notes() == {}
        assert [r[0] for r in case.page(View(bookmarks_only=True))] == [2]
        result = build_report(WorkspaceReader([doc], active=case), "Legacy notes")
        assert result["records"] == 1 and "Legacy note" in result["html"]
    with closing(duckdb.connect(doc.path, read_only=True)) as db:
        assert [r[0] for r in db.execute("DESCRIBE bookmarks").fetchall()] == ["row_id", "note"]


def test_ce22_save_refuses_stale_disk_revision(tmp_path):
    folder = tmp_path
    first = case_workspace.save(folder, case_workspace.load(folder))
    stale = case_workspace.load(folder)
    updated = case_workspace.mutate(
        folder, lambda data: data["client"].update(name="Client A"), first["revision"]
    )
    stale["client"]["contact"] = "Reviewer"
    with pytest.raises(ValueError):
        case_workspace.save(folder, stale, expected_revision=stale["revision"])
    assert case_workspace.load(folder) == updated


def test_h04_external_row_references_survive_two_transfers(tmp_path):
    library = InvestigationLibrary(tmp_path / "cases")
    data = library.create("External analyses")
    one = snapshot(tmp_path / "external-one", "same")
    two = snapshot(tmp_path / "external-two", "same")
    docs = [one, two]
    data = library.save(data["id"], docs, 0, [], None, data["revision"])
    folder = library.folder(data["id"])
    workspace = case_workspace.load(folder)
    workspace["row_marks"] = {
        one.path: {"1": dict(code="A", label="First", file=one.source_info["path"])},
        two.path: {"1": dict(code="B", label="Second", file=two.source_info["path"])},
        # Old basename-only marks are not safe enough to bind to either file.
        "same.timeline": {"1": dict(code="C", label="Unresolved", file="")},
    }
    workspace["evidence_events"] = [
        dict(
            origin=dict(record=one.path, line=1),
            field_sources=dict(description=dict(record=two.path, line=1)),
        ),
    ]
    workspace["timeline_clocks"] = {two.path: dict(column="Name", timezone="UTC")}
    case_workspace.save(folder, workspace)
    for generation in range(2):
        archive = tmp_path / f"external-{generation}.fireblade-case"
        case_package.export_package(
            library, data, docs, 0, archive, include_sources=True, include_extra_files=True
        )
        library = InvestigationLibrary(tmp_path / f"relocated-{generation}")
        data = case_package.import_package(library, archive)["case"]
        docs, _ = read_session(library.session_path(data))
        rebound = case_workspace.load(library.folder(data["id"]))
        marks = rebound["row_marks"]
        assert marks["analyses/0000.timeline"]["1"]["label"] == "First"
        assert marks["analyses/0001.timeline"]["1"]["label"] == "Second"
        assert marks["same.timeline"]["1"]["label"] == "Unresolved"
        [event] = rebound["evidence_events"]
        assert event["origin"]["record"] == "analyses/0000.timeline"
        assert event["field_sources"]["description"]["record"] == "analyses/0001.timeline"
        assert rebound["timeline_clocks"] == {
            "analyses/0001.timeline": dict(column="Name", timezone="UTC")
        }


def test_hs11_bulk_indicators_preserve_requested_metadata(tmp_path):
    result = case_workspace.add_iocs(
        tmp_path,
        ["example.org", "example.net", "example.org"],
        source="Inventory",
        label="Review note",
        status="benign",
        tags=["Checked", "checked"],
    )
    assert result == {"added": 2, "skipped": 1}
    assert [
        (row["value"], row["label"], row["status"], row["tags"])
        for row in case_workspace.load(tmp_path)["iocs"]
    ] == [
        ("example.org", "Review note", "benign", ["Checked"]),
        ("example.net", "Review note", "benign", ["Checked"]),
    ]
    before = case_workspace.load(tmp_path)
    with pytest.raises(ValueError):
        case_workspace.add_iocs(tmp_path, ["example.com"], status="invalid")
    assert case_workspace.load(tmp_path) == before


def test_portable_companion_and_parser_working_path_metadata_stay_consistent(tmp_path):
    library = InvestigationLibrary(tmp_path / "cases")
    data = library.create("Collected parser inputs")
    folder = library.folder(data["id"])
    uploaded = folder / "evidence" / "batch"
    uploaded.mkdir(parents=True)
    raw = uploaded / "database.db"
    sidecar = uploaded / "database.db-wal"
    raw.write_bytes(b"synthetic database bytes")
    sidecar.write_bytes(b"synthetic adjacent input")
    output = folder / "collections" / "review"
    output.mkdir(parents=True)
    working = output / "records.csv"
    working.write_text("Name,Value\nreview,1\n")
    with closing(Case(output / "records.timeline")) as case:
        case.import_csv(
            working,
            provenance=dict(
                path=str(raw),
                size=raw.stat().st_size,
                sha256=hashlib.sha256(raw.read_bytes()).hexdigest(),
                working_path=str(working),
                artifact="Synthetic",
                parser="reader",
                companions={str(sidecar): hashlib.sha256(sidecar.read_bytes()).hexdigest()},
            ),
        )
        document = AnalysisSnapshot(str(case.path), case.info, View(), b"")
    report = dict(
        source=str(uploaded),
        output=str(output),
        files=[
            dict(
                path=str(raw),
                sha256=document.source_info["sha256"],
                companions=document.source_info["companions"],
            )
        ],
        documents=[dict(path=document.path, source=document.source_info)],
    )
    (output / "collection.json").write_text(json.dumps(report))
    data = library.save(
        data["id"],
        [document],
        0,
        [dict(path=str(output), name="Review")],
        str(output),
        data["revision"],
    )
    archive = tmp_path / "portable.fireblade-case"
    case_package.export_package(library, data, [document], 0, archive, include_sources=True)
    target = InvestigationLibrary(tmp_path / "received")
    received = case_package.import_package(target, archive)["case"]
    [restored], _ = read_session(target.session_path(received))
    receipt = json.loads((Path(received["active_collection"]) / "collection.json").read_text())
    [companion] = restored.source_info["companions"]
    assert Path(companion).is_relative_to(target.folder(received["id"]))
    assert Path(companion).read_bytes() == sidecar.read_bytes()
    assert Path(restored.source_info["working_path"]).read_bytes() == working.read_bytes()
    assert Path(restored.source_info["working_path"]).is_relative_to(target.folder(received["id"]))
    assert restored.source_info == receipt["documents"][0]["source"]
    with closing(Case(restored.path, read_only=True)) as case:
        assert case.info == restored.source_info
        assert case.page(View())[0][1:3] == ("review", "1")


def test_portable_scoped_assistant_history_remains_bound_across_two_transfers(tmp_path):
    library = InvestigationLibrary(tmp_path / "cases")
    data = library.create("Assistant review")
    folder = library.folder(data["id"])
    document = snapshot(folder, "records")
    data = library.save(data["id"], [document], 0, [], None, data["revision"])
    history_key = "a" * 64
    scopes = folder / "assistant" / "scopes.json"
    conversation = scopes.parent / history_key / "conversation-synthetic.jsonl"
    conversation.parent.mkdir(parents=True)
    history_bytes = b'{"role":"user","text":"Review the first row"}\n'
    conversation.write_bytes(history_bytes)
    scopes.write_text(
        json.dumps(
            {document.path: {"source_sha256": document.source_info["sha256"], "key": history_key}}
        )
    )
    for generation in range(2):
        archive = tmp_path / f"portable-assistant-{generation}.fireblade-case"
        case_package.export_package(
            library, data, [document], 0, archive, include_sources=True, include_extra_files=True
        )
        library = InvestigationLibrary(tmp_path / f"receiver-assistant-{generation}")
        data = case_package.import_package(library, archive)["case"]
        [document], _ = read_session(library.session_path(data))
        folder = library.folder(data["id"])
        assistant = folder / "case-extra" / "assistant"
        assert json.loads((assistant / "scopes.json").read_text()) == {
            document.path: {"source_sha256": document.source_info["sha256"], "key": history_key}
        }
        assert (assistant / history_key / conversation.name).read_bytes() == history_bytes


def test_portable_external_companion_travels_adjacent_to_its_raw_source(tmp_path):
    library = InvestigationLibrary(tmp_path / "cases")
    data = library.create("External copied inputs")
    folder = library.folder(data["id"])
    raw = tmp_path / "original.db"
    raw.write_bytes(b"synthetic database")
    sidecar = tmp_path / "original.db-wal"
    sidecar.write_bytes(b"synthetic adjacent input")
    csv_path = tmp_path / "parser.csv"
    csv_path.write_text("Name,Value\nreview,1\n")
    with closing(Case(folder / "records.timeline")) as case:
        case.import_csv(
            csv_path,
            provenance=dict(
                path=str(raw),
                size=raw.stat().st_size,
                sha256=hashlib.sha256(raw.read_bytes()).hexdigest(),
                companions={str(sidecar): hashlib.sha256(sidecar.read_bytes()).hexdigest()},
            ),
        )
        doc = AnalysisSnapshot(str(case.path), case.info, View(), b"")
    data = library.save(data["id"], [doc], 0, [], None, data["revision"])
    archive = tmp_path / "portable-external.fireblade-case"
    case_package.export_package(library, data, [doc], 0, archive, include_sources=True)
    library = InvestigationLibrary(tmp_path / "receiver")
    restored = case_package.import_package(library, archive)["case"]
    [saved], _ = read_session(library.session_path(restored))
    source = Path(saved.source_info["path"])
    [companion] = saved.source_info["companions"]
    assert Path(companion) == source.with_name("original.db-wal")
    assert Path(companion).read_bytes() == sidecar.read_bytes()


def test_portable_copied_sources_can_be_archived_without_releasing_unverified_files(
    tmp_path, monkeypatch
):
    library = InvestigationLibrary(tmp_path / "cases")
    data = library.create("Copied source")
    document = snapshot(tmp_path / "external", "data")
    data = library.save(data["id"], [document], 0, [], None, data["revision"])
    transfer = tmp_path / "transfer.fireblade-case"
    case_package.export_package(library, data, [document], 0, transfer, include_sources=True)
    library = InvestigationLibrary(tmp_path / "receiver")
    data = case_package.import_package(library, transfer)["case"]
    [document], _ = read_session(library.session_path(data))

    # Source under package sources/ is a verified copy, not a case-local
    # unmanaged original. Exercise preflight and the full backup only.
    class StopBeforeRelease(Exception):
        pass

    def verified(*args, **kwargs):
        case_package.export_package(*args, **kwargs)
        raise StopBeforeRelease

    monkeypatch.setattr(case_storage, "export_package", verified)
    archive = tmp_path / "cold.fireblade-case"
    with pytest.raises(StopBeforeRelease):
        case_storage.archive_and_release(library, data["id"], archive)
    assert library.read(data["id"]) == data
    assert archive.is_file() and case_package.verify_package(archive)["missing_sources"] == []


def test_unverified_portable_original_path_does_not_claim_exact_reference(
    uploaded_collection, tmp_path
):
    library, data, docs, collection, raw, _sidecar = uploaded_collection
    collection.report["files"][0].pop("sha256")
    # The analysis source is a generated CSV, not the original raw EVTX. A new
    # package member digest alone cannot establish the original raw identity.
    assert docs[0].source_info["path"] != str(raw)
    collection.save()
    archive = tmp_path / "historical.fireblade-case"
    case_package.export_package(library, data, docs, 0, archive, include_sources=True)
    target = InvestigationLibrary(tmp_path / "received-historical")
    restored = case_package.import_package(target, archive)["case"]
    collection = Collection.reopen(restored["active_collection"], ToolPack(tmp_path / "empty-pack"))
    alert = dict(
        RuleTitle="Routine observation",
        RuleID="sample",
        Level="low",
        RecordID="7",
        EventID="1000",
        Computer="PC1",
        Timestamp="2026-01-01T10:00:00Z",
        Fireblade_EVTX_Source=str(raw),
    )
    result = build_context(collection, alert, "sample-alerts", 1, register=False)
    assert result["references"] == 0 and result["association"] == "unresolved"
    assert result["events"] == 1


@pytest.mark.parametrize("recorded", [None, "", "b" * 64, {"a" * 64: True}])
def test_portable_alias_requires_matching_recorded_digest(recorded):
    from fireblade.core.alert_context import _reference_paths, path_key

    old, new = "/prior/source.evtx", "/copied/source.evtx"
    known = "a" * 64
    report = {
        "files": [{"path": new, "sha256": recorded}],
        "portable_source_relocation": {old: {"path": new, "sha256": known}},
    }
    paths, ambiguous = _reference_paths(report, [old])
    assert paths == {path_key(old)} and not ambiguous


def test_portable_alias_does_not_choose_between_conflicting_historical_receipts():
    older, old, new = "/historic/source.evtx", "/prior/source.evtx", "/copied/source.evtx"
    known = "a" * 64
    report = {
        "files": [{"path": old}, {"path": old, "sha256": known}],
        "portable_source_relocation": {older: {"path": old, "sha256": known}},
    }
    assert (
        case_package._source_relocations(
            report, {old: new}, {"sources/0000.evtx": known}, {old: "sources/0000.evtx"}
        )
        == {}
    )


@pytest.mark.skipif(os.name != "posix", reason="Raw POSIX filename bytes")
def test_case_snapshot_round_trips_byte_preserving_source_and_collection_paths(tmp_path):
    library = InvestigationLibrary(tmp_path / "cases")
    data = library.create("Review")
    folder = library.folder(data["id"])
    raw_source = os.fsencode(tmp_path) + b"/record-\xff.csv"
    with open(raw_source, "wb") as stream:
        stream.write(b"Name,Value\nreview,1\n")
    source = os.fsdecode(raw_source)
    analysis = snapshot(folder, "parsed")
    analysis.source_info["path"] = source
    write_session(folder / "isolated.fireblade-session", [analysis], 0)
    [restored], _ = read_session(folder / "isolated.fireblade-session")
    assert os.fsencode(restored.source_info["path"]) == raw_source

    raw_collection = os.fsencode(tmp_path) + b"/review-\xfe"
    os.mkdir(raw_collection)
    collection = os.fsdecode(raw_collection)
    saved = library.save(
        data["id"],
        [analysis],
        0,
        [{"name": "Review", "path": collection}],
        collection,
        data["revision"],
    )
    assert os.fsencode(saved["active_collection"]) == raw_collection
    assert library.read(data["id"]) == saved
    [restored], active = read_session(library.session_path(saved))
    assert active == 0 and os.fsencode(restored.source_info["path"]) == raw_source

    workspace = case_workspace.load(folder)
    workspace["row_marks"] = {analysis.path: {"1": dict(code="A", label="Review", file=source)}}
    case_workspace.save(folder, workspace)
    mark = case_workspace.load(folder)["row_marks"][analysis.path]["1"]
    assert os.fsencode(mark["file"]) == raw_source

    from fireblade.core.assistant_history import History

    history = History(analysis.path, folder=folder / "assistant")
    conversation = history.start("Review")
    history.append(conversation, "user", source)
    assert os.fsencode(history.load(conversation.identifier).messages[0].text) == raw_source


@pytest.mark.skipif(os.name != "posix", reason="Raw POSIX filename bytes")
def test_raw_path_session_budget_counts_actual_json_escape_bytes(tmp_path, monkeypatch):
    from fireblade.core import sessions

    document = snapshot(tmp_path, "parsed")
    document.source_info["path"] = os.fsdecode(os.fsencode(tmp_path) + b"/record-\xff.csv")
    target = tmp_path / "case.fireblade-session"
    write_session(target, [document], 0)
    before = target.read_bytes()
    assert b"\\udcff" in before
    monkeypatch.setattr(sessions, "MAX_SESSION_BYTES", len(before))
    write_session(target, [document], 0)
    assert target.read_bytes() == before
    document.source_info["path"] += "a"
    with pytest.raises(ValueError, match="memory budget"):
        write_session(target, [document], 0)
    assert target.read_bytes() == before


@pytest.mark.skipif(os.name != "posix", reason="Raw POSIX filename bytes")
def test_portable_manifest_keeps_external_raw_path_when_sources_are_not_copied(tmp_path):
    library = InvestigationLibrary(tmp_path / "cases")
    data = library.create("Review")
    folder = library.folder(data["id"])
    raw_source = os.fsencode(tmp_path) + b"/record-\xff.csv"
    contents = b"Name,Value\nreview,1\n"
    with open(raw_source, "wb") as stream:
        stream.write(contents)
    working = tmp_path / "parsed.csv"
    working.write_bytes(contents)
    with closing(Case(folder / "records.timeline")) as case:
        case.import_csv(
            working,
            provenance=dict(
                path=os.fsdecode(raw_source),
                size=len(contents),
                sha256=hashlib.sha256(contents).hexdigest(),
                working_path=str(working),
            ),
        )
        document = AnalysisSnapshot(str(case.path), case.info, View(), b"")
    data = library.save(data["id"], [document], 0, [], None, data["revision"])
    archive = tmp_path / "metadata-only.fireblade-case"
    case_package.export_package(library, data, [document], 0, archive)
    manifest = case_package.verify_package(archive)
    assert os.fsdecode(raw_source) in manifest["missing_sources"]
    receiver = InvestigationLibrary(tmp_path / "receiver")
    restored = case_package.import_package(receiver, archive)["case"]
    [analysis], _ = read_session(receiver.session_path(restored))
    assert os.fsencode(analysis.source_info["path"]) == raw_source


@pytest.mark.parametrize("operation", ["archive", "restore"])
def test_incomplete_session_cannot_replace_the_case(tmp_path, operation):
    library = InvestigationLibrary(tmp_path / "cases")
    data = library.create("Incomplete session")
    folder = library.folder(data["id"])
    opened = snapshot(tmp_path / "external", "opened")
    closed = snapshot(tmp_path / "external", "closed")
    local = folder / "closed.timeline"
    Path(closed.path).rename(local)
    closed = AnalysisSnapshot(str(local), closed.source_info, View(), b"")
    saved = library.save(data["id"], [opened], 0, [], None, data["revision"], closed=[closed])
    write_session(library.session_path(saved), [opened], 0)
    target = tmp_path / "cold.fireblade"
    current = library.update(data["id"], name="Live case")
    with pytest.raises(ValueError, match="session"):
        if operation == "archive":
            case_storage.archive_and_release(library, data["id"], target)
        else:
            library.restore(data["id"], saved["revision"], current["revision"])
    assert library.read(data["id"]) == current
    assert local.is_file() and not target.exists()
