import csv
import io
import json
import sqlite3
import zipfile

import duckdb
import pytest

from fireblade.core import archives, case_destruction, case_package
from fireblade.core.collection import Collection, ToolPack
from fireblade.core.engine import Case
from fireblade.core.expressions import compile_scalar
from fireblade.core.filter_text import parse_filter
from fireblade.core.investigations import InvestigationLibrary
from fireblade.core.models import AnalysisSnapshot, View
from fireblade.core.timeline import selected_time_candidates


def test_archive_keeps_a_copied_member_when_its_timestamps_are_unavailable(tmp_path, monkeypatch):
    source = tmp_path / "source.zip"
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr("first.csv", "Name,Value\nAlpha,1\n")
        archive.writestr("later.csv", "Name,Value\nBeta,2\n")
    recorded_times = archives._recorded_times

    def read_times(member, zip_source):
        if member.filename == "first.csv":
            raise OSError("synthetic metadata read failure")
        return recorded_times(member, zip_source)

    monkeypatch.setattr(archives, "_recorded_times", read_times)
    report = Collection(source, tmp_path / "work", ToolPack(tmp_path / "pack")).parse()
    assert {item["source"]["rows"] for item in report["documents"]} == {1}
    assert len(report["documents"]) == 2
    assert "timestamps unavailable" in str(report["files"][0])


def test_selected_file_under_a_directory_link_is_not_lost(tmp_path):
    root = tmp_path / "selected"
    archive = tmp_path / "separate"
    root.mkdir()
    archive.mkdir()
    (archive / "explicit.csv").write_text("Name,Value\nOne,1\nTwo,2\n", encoding="utf-8")
    alias = root / "alias"
    try:
        alias.symlink_to(archive, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("directory links unavailable")
    selection = [root, alias / "explicit.csv"]
    report = Collection(selection, tmp_path / "work", ToolPack(tmp_path / "pack")).parse()
    [document] = report["documents"]
    assert document["source"]["rows"] == 2


def test_destruction_refuses_link_before_planning(tmp_path, monkeypatch):
    folder = tmp_path / "case"
    folder.mkdir()
    record = folder / "case.json"
    record.write_text("{}", encoding="utf-8")
    link = tmp_path / "link"
    try:
        link.symlink_to(folder, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("directory links unavailable")

    def fail_if_planned(*args, **kwargs):
        pytest.fail("No erasure can be planned for an aliased case root")

    monkeypatch.setattr(case_destruction.basis, "plan", fail_if_planned)
    with pytest.raises(ValueError, match="lien"):
        case_destruction.destroy_case(link, "quick", certificate_path=tmp_path / "certificate.html")
    assert record.read_text(encoding="utf-8") == "{}"


@pytest.mark.parametrize(
    ("formula", "expected"),
    [("Coalesce(NULL, True)", True), ("Iif(False, True, NULL)", None)],
)
def test_boolean_scalar_preserves_absent_values(formula, expected):
    value = compile_scalar(formula, (), lambda index: str(index), str)
    with duckdb.connect() as db:
        assert db.execute("SELECT " + value.sql, value.parameters).fetchone() == (expected,)


def test_exact_spelling_disambiguates_folded_columns(tmp_path):
    source = tmp_path / "source.csv"
    source.write_text("Straße,STRASSE\nleft,other\n", encoding="utf-8")
    case = Case(tmp_path / "analysis.timeline")
    try:
        case.import_csv(source)
        assert case.count(View(expression=parse_filter("[Straße] = 'left'", case.headers))) == 1
        assert case.count(View(expression=parse_filter("[STRASSE] = 'left'", case.headers))) == 0
        with pytest.raises(ValueError, match="ambigu"):
            parse_filter("[strasse] = 'left'", case.headers)
    finally:
        case.close()


def test_wide_reader_clock_does_not_prefer_an_unrelated_fourth_field(tmp_path):
    from fireblade.core.case_tools import CaseTools

    source = tmp_path / "reader.csv"
    with source.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(
            ["Name", "Value", "Kind", "Document issued", "Timestamp"]
            + [f"Field {i}" for i in range(1095)]
        )
        writer.writerow(
            ["Alpha", "1", "File", "2020-01-02", "2024-06-07T08:09:10Z", "Logical value"]
            + [""] * 1094
        )
    case = Case(tmp_path / "reader.timeline")
    try:
        case.import_csv(source, delimiter=",", provenance={"working_path": str(source)})
        assert case.sparse
        document = AnalysisSnapshot(str(case.path), case.info, View(), b"")
        assert selected_time_candidates(case, document, {})[0] == 4
        tools = CaseTools(
            lambda statement, parameters: case.db.execute(statement, parameters).fetchall()
        )
        assert "Logical value" in tools.stats("Field 0")[0]
        assert tools.search("Alpha", host="unavailable")[1] == 0
    finally:
        case.close()


def test_package_rejects_non_object_manifest_before_import(tmp_path):
    source = tmp_path / "input.fireblade"
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr("manifest.json", "[]")
    with pytest.raises(ValueError, match="Format"):
        case_package.verify_package(source)


def test_memory_package_remaps_available_collections_at_their_original_ordinals(tmp_path):
    library = InvestigationLibrary(tmp_path / "projects")
    initial = library.create("Portable memory")
    folder = library.folder(initial["id"])
    stored = folder / "collections" / "present"
    stored.mkdir(parents=True)
    (stored / "collection.json").write_text(
        json.dumps({"format": "fireblade-collection", "documents": [], "files": []})
    )
    (folder / "memory").mkdir()
    (folder / "memory" / "state.json").write_text("{}")
    missing = folder / "collections" / "missing"
    saved = library.save(
        initial["id"],
        [],
        -1,
        [{"path": str(path), "name": path.name} for path in (missing, stored)],
        str(stored),
        initial["revision"],
    )
    target = tmp_path / "portable.fireblade"
    exported = case_package.export_package(library, saved, [], -1, target, include_extra_files=True)
    assert str(missing) in exported["missing_sources"]
    restored = case_package.import_package(library, target)
    [collection] = library.read(restored["case"]["id"])["collections"]
    assert collection["name"] == "present"
    assert collection["path"].endswith("0001")


def test_partial_memory_timeline_survives_pending_publication_recovery():
    identifier = "volatility3.plugins.timeliner.Timeliner"
    run = dict(
        pending={"unit": 0},
        attempt=1,
        progress={"completed": 0, "total": 1},
        request={"operation": "timeline", "plugins": []},
        source="capture",
        results=[],
        files=[],
        events=[],
    )
    results = [
        {"plugin_id": plugin, "status": "partial", "attempt": 1}
        for plugin in (identifier, identifier + "Graph")
    ]
    collection = dict(memory={"source": "capture"}, memory_results=results, memory_files=[])
    case_package._recover_memory_publication(run, collection)
    assert run["progress"]["completed"] == 1
    assert [result["status"] for result in run["results"]] == ["partial", "partial"]


@pytest.mark.parametrize(
    ("kind", "line_ending"),
    [
        pytest.param("csv", "\n", id="csv-lf"),
        pytest.param("csv", "\r\n", id="csv-crlf"),
        pytest.param("xlsx", "\n", id="xlsx"),
    ],
)
def test_import_preserves_multiline_headers(tmp_path, kind, line_ending):
    source = tmp_path / f"source.{kind}"
    header = f"Status{line_ending}code"
    if kind == "csv":
        source.write_bytes(f'"{header}",Label{line_ending}007,Evidence{line_ending}'.encode())
    else:
        from openpyxl import Workbook

        book = Workbook()
        book.active.append([header, "Label"])
        book.active.append(["007", "Evidence"])
        book.save(source)
    case = Case(tmp_path / "analysis.timeline")
    try:
        if kind == "csv":
            case.import_csv(source)
        else:
            case.import_excel(source, "Sheet")
        assert case.headers == [header, "Label"]
        assert case.page(View()) == [(1, "007", "Evidence")]
    finally:
        case.close()


def test_torn_import_journal_does_not_lose_the_next_event(tmp_path):
    from fireblade.core.import_journal import ImportJournal, read

    path = tmp_path / "journal.jsonl"
    path.write_bytes(b'{"kind":"torn')
    journal = ImportJournal(path)
    journal.event("resumed")
    journal.event("operation.finished")
    assert [event["kind"] for event in read(path)] == ["resumed", "operation.finished"]


def test_timestamps_keep_the_validated_separator_and_fraction():
    from fireblade.core.findings import instant
    from fireblade.core.timestamps import case_time

    assert (
        case_time(" 2024-01-02T03:04:05.1234567Z", "Europe/Paris", preserve_format=True)
        == "2024-01-02T04:04:05.1234567+01:00"
    )
    assert instant("2024/01/02 12:00:00.123456 +0000").isoformat() == (
        "2024-01-02T12:00:00.123456+00:00"
    )


def test_export_guards_protect_memory_outputs_and_preserve_non_utf8_paths(tmp_path):
    from fireblade.core import coverage
    from fireblade.core.paths import ensure_export_destination

    with pytest.raises(ValueError):
        ensure_export_destination(tmp_path / "memory" / "results.csv", case_folder=tmp_path)
    path = "/test/file_\udcff.log"
    report = {
        "format": coverage.FORMAT,
        "version": 1,
        "findings": [
            dict(
                stage="Collecte",
                severity="info",
                path=path,
                reason="",
                impact="",
                action="",
                metrics={},
            )
        ],
        "sources": [],
        "created": "now",
        "counts": {"info": 1, "warning": 0, "error": 0},
    }
    for suffix in ("json", "csv"):
        target = tmp_path / f"export.{suffix}"
        coverage.export_report(target, report)
        if suffix == "json":
            assert json.loads(target.read_text())["findings"][0]["path"] == path
        else:
            assert r"file_\udcff.log" in target.read_text()
    target = tmp_path / "record.json"
    coverage.save_report(target, report)
    assert coverage.load_report(target)["findings"][0]["path"] == path


def test_incomplete_journal_export_preserves_only_complete_events(tmp_path):
    from fireblade.core import linux_logs

    source = tmp_path / "input.export"
    source.write_bytes(b"__CURSOR=first\nMESSAGE=Complete\n\n__CURSOR=second\nMESSAGE=trun")
    output = tmp_path / "parsed"
    output.mkdir()
    result = linux_logs.parse(source, output)
    assert result["structured"] == 1
    assert result["members"][0]["status"] == "error"
    assert any("tronqué" in warning for warning in result["warnings"])


def test_collection_reports_that_its_session_exceeds_the_reader_limit(tmp_path, monkeypatch):
    from fireblade.core import sessions

    source = tmp_path / "source.csv"
    source.write_text("Name,Value\nAlpha,1\n", encoding="utf-8")
    output = tmp_path / "parsed"
    monkeypatch.setattr(sessions, "MAX_SESSION_BYTES", 256)
    result = Collection(source, output, ToolPack(tmp_path / "pack")).parse()
    assert result["status"] == "partial"
    assert "budget" in result["session_error"]
    assert not (output / "collection.fireblade-session").exists()
    assert json.loads((output / "collection.json").read_text())["status"] == "partial"


def test_custom_graph_labels_and_repeat_attachment_names_keep_distinct_identity(tmp_path):
    from fireblade.core import case_workspace, destruction_certificate

    one = case_workspace.tag_node(tmp_path, "東京", tags=["One"])
    two = case_workspace.tag_node(tmp_path, "大阪", tags=["Two"])
    assert one != two
    assert case_workspace.tag_node(tmp_path, "東京") == one
    nodes = case_workspace.load(tmp_path)["graph"]["nodes"]
    assert {node["id"]: node["tags"] for node in nodes} == {one: ["One"], two: ["Two"]}
    original = tmp_path / "photo.png"
    original.write_bytes(b"\x89PNG\r\n\x1a\nfirst")
    [first] = destruction_certificate.store_attachments(tmp_path, [original])
    original.write_bytes(b"\x89PNG\r\n\x1a\nsecond")
    [second] = destruction_certificate.store_attachments(tmp_path, [original])
    assert first["path"] != second["path"]
    assert (
        destruction_certificate.verified_attachments(tmp_path, [first])[0]["sha256"]
        == first["sha256"]
    )


def test_sqlite_reader_cancels_before_exporting_the_table(tmp_path):
    from threading import Event

    from fireblade.core.errors import OperationCancelled, cancellation_scope
    from fireblade.core.generic_files import parse

    source = tmp_path / "source.sqlite"
    with sqlite3.connect(source) as db:
        db.execute("CREATE TABLE evidence (value)")
        db.execute("INSERT INTO evidence VALUES ('demo')")
    output = tmp_path / "out"
    output.mkdir()
    interrupted = Event()

    def progress(_message):
        interrupted.set()

    with cancellation_scope(interrupted), pytest.raises(OperationCancelled):
        parse(source, output, progress)
    assert not list(output.iterdir())


def test_unprocessed_copy_can_retry_after_an_incomplete_write(tmp_path, monkeypatch):
    from fireblade.core import report_actions

    source = tmp_path / "source.bin"
    source.write_bytes(b"complete bytes")
    output = tmp_path / "copies"
    entries = [{"path": str(source), "status": "unsupported"}]

    def fail(_source, target):
        target.write_bytes(b"part")
        raise OSError("synthetic write failure")

    with monkeypatch.context() as fault:
        fault.setattr(report_actions, "shutil_copy", fail)
        result = report_actions.copy_unprocessed(entries, output)
    assert result["failed"] and not list(output.iterdir())
    assert report_actions.copy_unprocessed(entries, output)["copied"]
    assert (output / source.name).read_bytes() == source.read_bytes()


def test_unprocessed_copy_can_publish_on_a_filesystem_without_hard_links(tmp_path, monkeypatch):
    import errno
    import os

    from fireblade.core import report_actions

    if os.name == "nt":
        pytest.skip("Windows publishes by exclusive rename")
    source = tmp_path / "source.bin"
    source.write_bytes(b"removable destination")
    output = tmp_path / "copies"
    entries = [{"path": str(source), "status": "unsupported"}]

    def unsupported(*_args):
        raise OSError(errno.ENOTSUP, "No hard-link support")

    monkeypatch.setattr(report_actions.os, "link", unsupported)
    assert report_actions.copy_unprocessed(entries, output)["copied"]
    assert (output / source.name).read_bytes() == source.read_bytes()
    assert report_actions.copy_unprocessed(entries, output)["skipped"]


def test_catscale_can_read_its_large_multiline_fields_without_a_process_wide_limit():
    from fireblade.core import catscale

    previous_limit = csv.field_size_limit()
    output = io.StringIO(newline="")
    csv.writer(output).writerow(["A", 'a"b\n' + "z" * 200_000, ""])
    output.seek(0)
    [fields] = list(catscale._segment_records(output))
    assert fields[0] == "A" and fields[2] == ""
    assert fields[1] == '"a""b\n' + "z" * 200_000 + '"'
    assert csv.field_size_limit() == previous_limit


def test_generic_month_day_syslog_and_windows_process_pivot_keep_their_actual_fields():
    from fireblade.core.pivot import anchor_of
    from fireblade.core.textreader import _line_fields

    text = "Jan 12 03:04:05 host sshd[42]: login accepted"
    assert _line_fields(text, None) == dict(
        Host="host", Process="sshd", PID="42", Message="login accepted"
    )
    pivot = anchor_of(["CommandLine"], [r"C:\Windows\System32\notepad.exe D:\notes.txt"])
    assert pivot["token"] == "notepad.exe"


def test_large_desktop_resource_profile_can_be_stored_in_preferences():
    from fireblade.core.machine import effort
    from fireblade.core.preferences import Preferences

    profile = effort("maximum", cpu=64, ram=16384)
    assert profile.threads == 32
    Preferences(query_threads=profile.threads, parsing_threads=profile.threads).validate()


def test_outdated_coverage_is_indicated_in_a_client_report():
    from fireblade.core import client_report

    report = client_report.build(
        title="Synthetic review",
        coverage={"stale": True, "created": "2026-03-01T10:00:00Z", "findings": []},
    )["html"]
    assert "Contrôle de couverture à actualiser" in report
    assert "Aucun écart de couverture signalé par ce contrôle" not in report


def test_navigator_keeps_every_tactic_for_an_observed_technique():
    from fireblade.core.attack_graph import navigator_layer

    graph = {
        "nodes": [
            {"id": "test", "kind": "host", "label": "Synthetic"},
            {"id": "technique", "kind": "technique", "code": "T1059"},
            {"id": "execution", "kind": "stage", "label": "Execution"},
            {"id": "persistence", "kind": "stage", "label": "Persistence"},
        ],
        "edges": [
            {"source": "test", "target": "technique", "label": "alert"},
            {"source": "technique", "target": "execution", "label": "tactic"},
            {"source": "technique", "target": "persistence", "label": "tactic"},
        ],
    }
    layer = navigator_layer(graph)
    assert [(item["techniqueID"], item["tactic"]) for item in layer["techniques"]] == [
        ("T1059", "execution"),
        ("T1059", "persistence"),
    ]


def test_tle_roundtrip_keeps_the_number_sort_and_absent_icon_floor(tmp_path):
    from fireblade.core.models import FilterGroup, FormatRule, SortKey
    from fireblade.core.tle_layout import read_tle_layout
    from fireblade.core.tle_layout_export import write_tle_layout

    view = View(
        sorts=[SortKey(0, "number")],
        format_rules=[
            FormatRule(
                FilterGroup(),
                visual="icon",
                target=0,
                icon_colors=["#aaaaaa", "#bbbbbb", "#cccccc"],
                icon_thresholds=["1", "3"],
                icon_threshold_mode="number",
            )
        ],
    )
    target = tmp_path / "numeric.layout"
    write_tle_layout(target, ["Score"], view, [{"column": 0, "position": 0, "width": 120}])
    reopened = read_tle_layout(target, ["Score"]).view
    assert reopened.sorts[0].kind == "number"
    assert reopened.format_rules[0].icon_floor == ""


def test_changing_assistant_weights_stops_the_previous_server(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from fireblade.core import assistant

    records = []

    class Server:
        def __init__(self, server_path, model_path):
            self.server_path = server_path
            self.model_path = model_path
            self.process = None

        def start(self):
            self.process = SimpleNamespace(poll=lambda: None)
            records.append(("start", self.model_path))

        def stop(self):
            self.process = None
            records.append(("stop", self.model_path))

    monkeypatch.setattr(assistant, "Server", Server)
    monkeypatch.setattr(assistant, "_SERVERS", {})
    runtime = tmp_path / "engine"
    old = SimpleNamespace(runtime=runtime, weights=tmp_path / "old.gguf")
    new = SimpleNamespace(runtime=runtime, weights=tmp_path / "new.gguf")
    first = assistant.shared_server(tmp_path, old)
    assert assistant.shared_server(tmp_path, old) is first
    assert assistant.shared_server(tmp_path, new) is not first
    assert records == [("start", old.weights), ("stop", old.weights), ("start", new.weights)]


def test_assistant_never_cites_events_omitted_from_the_prompt():
    from fireblade.core.explain import build_pack, verify
    from fireblade.core.findings import group_alerts

    events = [
        dict(
            Timestamp=f"2026-02-03T10:{number:02}:00Z",
            RuleTitle="Synthetic alert",
            Level="high",
            Computer="LAB",
            EventID="1",
            Details="Long detail " * 60,
        )
        for number in range(40)
    ]
    groups, incidents = group_alerts(events)
    pack = build_pack(groups[0], events, groups, incidents, style="fewshot")
    assert "[evt 40]" not in pack.prompt
    assert verify("First event [evt 1]", pack)
    assert not verify("Omitted event [evt 40]", pack)


def test_detection_context_retains_title_punctuation_and_the_recorded_offset(tmp_path):
    from fireblade.core.assistant_chat import Chat, Step
    from fireblade.core.case_tools import CaseTools

    record = {
        "title": "Configuration changed, scheduled maintenance",
        "level": "high",
        "host": "SYNTHETIC",
        "start": "2026-03-01T10:00:00+05:30",
    }
    tools = CaseTools(lambda *_args: [], findings=lambda: [record])
    text, rows = tools.call("findings", {})
    step = Step("findings", {}, rows, text, finding=text.first_finding)
    assert Chat(tmp_path, tools).worst_detection([step]) == record


def test_diagnostics_leave_source_names_as_recorded():
    from fireblade.core.i18n import english_text

    assert english_text("/tmp/Machine : capture.txt") == "/tmp/Machine : capture.txt"
    assert "preuve été.xlsx" in english_text("preuve été.xlsx en erreur")


def test_a_failed_catscale_output_open_keeps_previous_results(tmp_path):
    from pathlib import Path

    from fireblade.core import catscale

    source = tmp_path / "input.txt"
    source.write_text(
        "UID PID PPID C STIME TTY TIME CMD\nroot 7 1 0 00:01 ? 00:00:00 example\n",
        encoding="utf-8",
    )
    output = tmp_path / "tables"
    output.mkdir()
    label = "catscale_out/Process_and_Network/processes-ef.txt"
    first = catscale.parse(source, output, label=label)
    if not first["outputs"]:
        pytest.fail(first["warnings"])
    target = Path(first["outputs"][0]["csv"])
    original = target.read_bytes()
    second = catscale.parse(source, output, label=label)
    assert not second["outputs"]
    assert any(target.name in warning for warning in second["warnings"])
    assert target.read_bytes() == original


def test_parallel_derived_columns_share_current_definitions(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from fireblade.core import derived

    source = tmp_path / "source.csv"
    source.write_text("Original\nDemo\n", encoding="utf-8")
    case = Case(tmp_path / "analysis.timeline")
    first_compiling, allow_first, second_entered, second_compiling = (Event() for _ in range(4))
    compile_definition = derived.compile_definition

    def observe(definition, *args):
        if definition["name"] == "First" and not first_compiling.is_set():
            first_compiling.set()
            assert allow_first.wait(5)
        if definition["name"] == "Second":
            second_compiling.set()
        return compile_definition(definition, *args)

    def add_second():
        second_entered.set()
        case.add_derived_columns(
            [{"name": "Second", "operation": "expression", "expression": "[Original]"}]
        )

    monkeypatch.setattr(derived, "compile_definition", observe)
    try:
        case.import_csv(source)
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(
                case.add_derived_columns,
                [{"name": "First", "operation": "expression", "expression": "[Original]"}],
            )
            try:
                assert first_compiling.wait(5)
                second = pool.submit(add_second)
                assert second_entered.wait(5)
                assert not second_compiling.wait(0.1)
            finally:
                allow_first.set()
            first.result(timeout=5)
            second.result(timeout=5)
        assert case.headers == ["Original", "First", "Second"]
        assert case.page(View()) == [(1, "Demo", "Demo", "Demo")]
    finally:
        case.close()


def test_tle_mru_reports_unimported_filters_without_activating_them(tmp_path):
    from fireblade.core.tle_layout import read_tle_layout

    path = tmp_path / "mru.layout"
    path.write_text(
        '<XtraSerializer version="1.0" application="View">'
        '<property name="Columns"><property name="Item1"><property name="FieldName">Field'
        '</property></property></property><property name="ActiveFilterString"/>'
        '<property name="MRUFiltersInfo"><property name="Item1">'
        "<property name=\"NonColumnFilter\">[Field] = 'old'</property>"
        "</property></property></XtraSerializer>",
        encoding="utf-8",
    )
    imported = read_tle_layout(path, ["Field"])
    assert imported.view.expression is None
    assert "Historique des filtres Timeline Explorer non repris." in imported.warnings
