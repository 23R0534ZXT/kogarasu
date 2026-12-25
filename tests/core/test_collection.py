import json
import sys
import time
from pathlib import Path

import pytest

from fireblade.core.collection import Collection, ToolPack, execute, identify, sha256
from fireblade.core.engine import Case
from fireblade.core.errors import OperationCancelled, cancellation_scope
from fireblade.core.models import View
from fireblade.ui.workspace import read_session


@pytest.fixture
def collection(tmp_path):
    root = tmp_path / "evidence"
    root.mkdir()
    (root / "Security.evtx").write_bytes(b"ElfFile\0" + b"\0" * 48)
    (root / "notes.txt").write_text("unsupported")
    (root / "data.csv").write_text("User,Value\nalice,001\n")
    pack = tmp_path / "pack"
    (pack / "EvtxECmd").mkdir(parents=True)
    (pack / "EvtxECmd" / "EvtxECmd.dll").touch()
    (pack / "dotnet").mkdir()
    (pack / "dotnet" / "dotnet.exe").touch()
    (pack / "dotnet" / "dotnet").touch()
    (pack / "Hayabusa" / "rules").mkdir(parents=True)
    (pack / "Hayabusa" / "hayabusa.exe").touch()
    return Collection(root, tmp_path / "work", ToolPack(pack))


def fake_execute(command, cwd, log, timeout=3600):
    Path(log).write_text("tool executed")
    if "--csv" in command:
        target = Path(command[command.index("--csv") + 1]) / "events.csv"
        target.write_text("EventID,Computer,RecordID\n4624,PC01,12\n")
    else:
        target = Path(command[command.index("-o") + 1])
        source = next(Path(command[command.index("-d") + 1]).glob("*.evtx"))
        target.write_text(
            "Level,RuleTitle,RecordID,EvtxFile\nhigh,Test detection,12," + str(source) + "\n"
        )


def test_parser_csv_tolerates_a_blank_trailing_line(collection, tmp_path):
    """A trailing blank line must not reject the whole parser output."""
    source = tmp_path / "parser.csv"
    source.write_bytes(b"EventID,Computer\r\n4624,PC01\r\n\r\n")
    document = collection.import_result(
        source,
        "EvtxECmd",
        register=False,
        evidence=dict(path="Security.evtx", artifact="Security.evtx", parser="EvtxECmd"),
    )
    from fireblade.core.engine import Case

    case = Case(document["path"], read_only=True)
    try:
        # Provenance is carried by the import itself, as two more positions.
        assert case.headers[-2:] == ["Fireblade_ArtifactSource", "Fireblade_Parser"]
        rows = case.db.execute("SELECT count(*) FROM events").fetchone()[0]
        assert rows == 1
    finally:
        case.close()


def test_collect_parse_session_and_alerts(collection, monkeypatch):
    monkeypatch.setattr("fireblade.core.collection.execute", fake_execute)
    before = sha256(collection.root / "Security.evtx")
    report = collection.parse()
    assert report["status"] == "complete"
    assert sorted(e["status"] for e in report["files"]) == ["complete", "complete", "unsupported"]
    snapshots, _ = read_session(collection.output / "collection.fireblade-session")
    assert len(snapshots) == 2
    assert sha256(collection.root / "Security.evtx") == before
    report = collection.analyze()
    assert report["detection"]["status"] == "complete"
    case = Case(report["detection"]["analysis"])
    try:
        assert case.count(View()) == 1
        assert case.headers[-1] == "Fireblade_EVTX_Source"
        assert case.page(View())[0][-1] == str(collection.root / "Security.evtx")
    finally:
        case.close()
    assert len(read_session(collection.output / "collection.fireblade-session")[0]) == 3
    restored = Collection.reopen(collection.output, collection.pack)
    assert restored.report == json.loads((collection.output / "collection.json").read_text())


def test_hayabusa_diagnostics_are_kept_in_the_detection_run(collection, monkeypatch):
    def diagnosing_engine(command, cwd, log, timeout=3600):
        fake_execute(command, cwd, log, timeout)
        if "dfir-timeline" in command:
            assert Path(cwd) == log.parent
            diagnostics = Path(cwd) / "logs"
            diagnostics.mkdir()
            (diagnostics / "errorlog-example.log").write_text(
                "user input: command\n[WARN] Invalid rule. Missing: author (legacy.yml)\n"
            )

    monkeypatch.setattr("fireblade.core.collection.execute", diagnosing_engine)
    collection.parse()
    run = collection.analyze()["detection"]
    assert run["status"] == "complete_with_warnings", run
    assert "[WARN] Invalid rule. Missing: author (legacy.yml)" in run["warnings"]


def test_missing_parser_is_reported_without_losing_native_results(collection):
    (Path(collection.pack.root) / "EvtxECmd" / "EvtxECmd.dll").unlink()
    report = collection.parse()
    event = next(e for e in report["files"] if "EvtxECmd" in e.get("tools", []))
    assert event["status"] == "attention"
    assert event["runs"][0]["status"] == "error"
    assert len(report["documents"]) == 1


def test_changed_evidence_blocks_detection(collection, monkeypatch):
    monkeypatch.setattr("fireblade.core.collection.execute", fake_execute)
    collection.parse()
    (collection.root / "Security.evtx").write_bytes(b"changed")
    report = collection.analyze()
    assert report["detection"]["status"] == "error"
    assert "modifié" in report["detection"]["error"]
    assert not report["detection"]["outputs"]


def test_no_csv_is_not_silently_treated_as_parsed(collection, monkeypatch):
    monkeypatch.setattr("fireblade.core.collection.execute", lambda *a, **k: None)
    report = collection.parse()
    assert any(r["status"] == "no_output" for e in report["files"] for r in e.get("runs", []))


def test_output_inside_evidence_and_existing_outputs_are_refused(collection):
    with pytest.raises(ValueError):
        Collection(collection.root, collection.root / "results", collection.pack)
    collection.output.mkdir()
    with pytest.raises(FileExistsError):
        collection.parse()


def test_cancel_kills_running_engine_tree(tmp_path):
    ready = tmp_path / "child-ready"
    resumed = tmp_path / "child-survived"

    class CancelAfterChildStarts:
        def is_set(self):
            return ready.is_file()

    child = (
        "import sys, time; from pathlib import Path; "
        "Path(sys.argv[1]).touch(); time.sleep(2); Path(sys.argv[2]).touch()"
    )
    parent = (
        "import sys, subprocess; "
        "subprocess.Popen([sys.executable, '-c', sys.argv[1], *sys.argv[2:]]).wait()"
    )
    started = time.monotonic()
    with cancellation_scope(CancelAfterChildStarts()), pytest.raises(OperationCancelled):
        execute(
            [sys.executable, "-c", parent, child, str(ready), str(resumed)],
            tmp_path,
            tmp_path / "process.log",
            timeout=10,
        )
    assert time.monotonic() - started < 10
    assert ready.is_file()
    time.sleep(2.2)
    assert not resumed.exists(), "Stopping the reader left its subprocess running"


def test_inventory_preserves_unknown_and_unfollowed_symlinks(collection, monkeypatch):
    try:
        (collection.root / "loop").symlink_to(collection.root, target_is_directory=True)
    except OSError:
        pytest.skip("Symlinks unavailable")
    monkeypatch.setattr("fireblade.core.collection.execute", fake_execute)
    report = collection.parse()
    assert any(e["status"] == "skipped" and Path(e["path"]).name == "loop" for e in report["files"])


def test_registry_and_sqlite_dispatch(tmp_path):
    system = tmp_path / "SYSTEM"
    system.write_bytes(b"regf" + b"\0" * 32)
    assert identify(system) == ["AppCompatCacheParser", "RECmd"]
    amcache = tmp_path / "Amcache.hve"
    amcache.write_bytes(b"regf")
    assert identify(amcache) == ["AmcacheParser"]
    browser = tmp_path / "History"
    browser.write_bytes(b"SQLite format 3\0")
    assert identify(browser) == ["SQLECmd"]


def test_empty_hayabusa_output_requires_explicit_zero_summary(collection, monkeypatch):
    monkeypatch.setattr("fireblade.core.collection.execute", fake_execute)
    collection.parse()

    def empty(command, cwd, log, timeout=3600):
        Path(command[command.index("-o") + 1]).touch()
        Path(log).write_text("Total | Unique detections: 0 | 0\n")

    monkeypatch.setattr("fireblade.core.collection.execute", empty)
    report = collection.analyze()
    assert report["detection"]["status"] == "complete"
    assert report["detection"]["alerts"] == 0
    case = Case(report["detection"]["analysis"])
    try:
        assert case.count(View()) == 0
    finally:
        case.close()

    def ambiguous(command, cwd, log, timeout=3600):
        Path(command[command.index("-o") + 1]).touch()
        Path(log).write_text("No completion summary")

    monkeypatch.setattr("fireblade.core.collection.execute", ambiguous)
    assert collection.analyze()["detection"]["status"] == "error"


def test_hayabusa_unmapped_evidence_is_rejected(collection, monkeypatch):
    monkeypatch.setattr("fireblade.core.collection.execute", fake_execute)
    collection.parse()

    def unrelated(command, cwd, log, timeout=3600):
        fake_execute(command, cwd, log, timeout)
        Path(command[command.index("-o") + 1]).write_text("Level,EvtxFile\nhigh,unknown.evtx\n")

    monkeypatch.setattr("fireblade.core.collection.execute", unrelated)
    report = collection.analyze()
    assert report["detection"]["status"] == "error"
    assert "non reconnue" in report["detection"]["error"]


def test_registry_logs_are_companions_and_tampering_is_detected(collection, monkeypatch):
    system = collection.root / "SYSTEM"
    system.write_bytes(b"regf" + b"0" * 40)
    log = collection.root / "SYSTEM.LOG1"
    log.write_bytes(b"regf" + b"1" * 40)
    assert identify(log) == ["companion"]

    def mutate(command, cwd, destination, timeout=3600):
        fake_execute(command, cwd, destination, timeout)
        if "SYSTEM" in command:
            log.write_bytes(b"modified")
        # -f uses an absolute source path.
        if any(str(system) == part for part in command):
            log.write_bytes(b"modified")

    monkeypatch.setattr("fireblade.core.collection.execute", mutate)
    monkeypatch.setattr(
        collection.pack,
        "arguments",
        lambda tool, source, output: ["fake", "-f", str(source), "--csv", str(output)],
    )
    report = collection.parse()
    system_entry = next(e for e in report["files"] if e["path"] == str(system))
    assert system_entry["status"] == "error"
    assert "transaction modifié" in system_entry["error"]
    assert next(e for e in report["files"] if e["path"] == str(log))["status"] == "companion"


def test_windows_registry_companions_match_hive_names_without_case_on_linux(tmp_path):
    hive = tmp_path / "NTUSER.DAT"
    hive.write_bytes(b"regf" + b"0" * 40)
    for suffix in ("LOG1", "LOG2"):
        log = tmp_path / ("ntuser.dat." + suffix)
        log.write_bytes(b"regf" + b"1" * 40)
        assert identify(log) == ["companion"]
    hive.unlink()
    assert identify(log) == ["RECmd", "Shellbags"], "an orphan is not a validated companion"


def test_an_empty_native_reader_finishes_without_a_running_status(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    (source / "empty.log").write_bytes(b"unrecognised log bytes")
    monkeypatch.setattr("fireblade.core.collection.identify", lambda path: ["LinuxLogs"])
    monkeypatch.setattr(
        Collection, "parse_linux", lambda self, path, output: {"outputs": [], "warnings": []}
    )
    report = Collection(source, tmp_path / "work", ToolPack(tmp_path / "pack")).parse()
    run = next(item for item in report["files"] if item.get("runs"))["runs"][0]
    assert run["status"] == "no_output" and run["reason"]


def test_legacy_empty_reader_status_is_repaired_without_touching_active_entries():
    from fireblade.core.collection import settle_empty_runs

    done = {
        "path": "source.log",
        "status": "attention",
        "runs": [{"status": "running", "outputs": []}],
    }
    active = {
        "path": "active.log",
        "status": "running",
        "runs": [{"status": "running", "outputs": []}],
    }
    assert settle_empty_runs({"files": [done, active]}) == 1
    assert done["runs"][0]["status"] == "no_output" and done["reason"]
    assert active["runs"][0]["status"] == "running"


def test_cross_file_detection_keeps_all_original_evtx_references(collection, monkeypatch):
    (collection.root / "System.evtx").write_bytes(b"ElfFile\0" + b"1" * 40)
    monkeypatch.setattr("fireblade.core.collection.execute", fake_execute)
    collection.parse()

    def correlated(command, cwd, log, timeout=3600):
        paths = sorted(Path(command[command.index("-d") + 1]).glob("*.evtx"))
        Path(log).write_text("Success")
        Path(command[command.index("-o") + 1]).write_text(
            "Level,EvtxFile\nhigh," + " ¦ ".join(str(p) for p in paths) + "\n"
        )

    monkeypatch.setattr("fireblade.core.collection.execute", correlated)
    report = collection.analyze()
    assert report["detection"]["status"] == "complete"
    case = Case(report["detection"]["analysis"])
    try:
        origins = json.loads(case.page(View())[0][-1])
        assert set(origins) == {
            str(collection.root / "Security.evtx"),
            str(collection.root / "System.evtx"),
        }
    finally:
        case.close()


@pytest.mark.parametrize("mode", ["artifacts", "combined"])
def test_collection_organization_preserves_rows_fields_and_provenance(
    collection, monkeypatch, mode
):
    (collection.root / "System.evtx").write_bytes(b"ElfFile\0" + b"1" * 40)
    (collection.root / "other.csv").write_text("user,Artefact,Value\nbob,original,0002\n")
    collection.report["organization"] = mode
    monkeypatch.setattr("fireblade.core.collection.execute", fake_execute)
    report = collection.parse()
    assert report["status"] == "complete"
    snapshots, _ = read_session(collection.output / "collection.fireblade-session")
    assert len(snapshots) == (1 if mode == "combined" else 2)
    assert len(report["raw_documents"]) == 4
    total = 0
    records = []
    for snapshot in snapshots:
        case = Case(snapshot.path)
        try:
            total += case.count(View())
            assert snapshot.view.groups == ([0] if mode == "combined" else [])
            for row in case.page(View()):
                records.append(dict(zip(case.headers, row[1:])))
            if mode == "combined":
                assert "User" in case.headers
                assert any(h.startswith("user (") for h in case.headers)
                assert (
                    case.headers[0] != "Artefact"
                )  # the original source's Artefact remains intact
        finally:
            case.close()
    assert total == 4
    assert {row["Fichier source"] for row in records} == {
        str(collection.root / name)
        for name in ("data.csv", "other.csv", "Security.evtx", "System.evtx")
    }
    assert any("0002" in row.values() and "original" in row.values() for row in records)
    restored = Collection.reopen(collection.output, collection.pack)
    assert restored.report["organization"] == mode
    if mode == "artifacts":
        assert {Path(s.source_info["path"]).stem for s in snapshots} == {"EVTX", "Exports CSV"}


def test_organization_failure_keeps_original_session(collection, monkeypatch):
    collection.report["organization"] = "combined"
    monkeypatch.setattr("fireblade.core.collection.execute", fake_execute)

    def fail_organized(*args, **kwargs):
        raise ValueError("Organisation interrompue")

    monkeypatch.setattr("fireblade.core.collection_organization._build_dense_grid", fail_organized)
    with pytest.raises(ValueError, match="Organisation interrompue"):
        collection.parse()
    assert len(read_session(collection.output / "collection.fireblade-session")[0]) == 2
    assert collection.report["status"] == "error"


def test_files_are_parsed_in_parallel_and_merged_in_file_order(tmp_path):
    """Several files at once, one report: same results, same order, whatever finishes first."""
    root = tmp_path / "evidence"
    (root / "a").mkdir(parents=True)
    for index in range(6):
        (root / "a" / ("log%02d.csv" % index)).write_text(
            "User,Value\r\nalice,%03d\r\n" % index, encoding="utf-8", newline=""
        )
    pack = tmp_path / "pack"
    (pack / "dotnet").mkdir(parents=True)
    (pack / "dotnet" / "dotnet.exe").touch()
    (pack / "dotnet" / "dotnet").touch()
    from fireblade.core.settings import Settings

    def build(threads):
        item = Collection(
            root,
            tmp_path / ("w%d" % threads),
            ToolPack(pack),
            settings=Settings(memory_mb=256, threads=threads),
        )
        item.report["organization"] = "files"
        item.parse()
        return item

    single = build(1)
    parallel = build(4)
    assert parallel.workers() == 4 and single.workers() == 1

    def order(item):
        observed = []
        for document in item.report["documents"]:
            case = Case(document["path"], read_only=True)
            try:
                [(row_id, user, value, *_)] = case.page(View())
                observed.append((Path(document["source"]["path"]).name, row_id, user, value))
            finally:
                case.close()
        return observed

    statuses = [(entry["status"], entry.get("error")) for entry in parallel.report["files"]]
    assert statuses == [("complete", None)] * 6, statuses
    assert len(parallel.report["documents"]) == len(single.report["documents"]) == 6

    def values(item):
        return sorted(document["source"]["rows"] for document in item.report["documents"])

    assert values(parallel) == values(single) == [1] * 6

    def files(item):
        return [Path(entry["path"]).name for entry in item.report["files"]]

    assert files(parallel) == files(single) == sorted(files(single))
    assert (
        order(parallel)
        == order(single)
        == [(f"log{index:02}.csv", 1, "alice", f"{index:03}") for index in range(6)]
    )


def test_a_folder_parses_on_the_machines_threads_when_left_automatic(tmp_path):
    import os

    from fireblade.core.settings import Settings, auto_threads

    root = tmp_path / "evidence"
    root.mkdir()
    pack = tmp_path / "pack"
    (pack / "dotnet").mkdir(parents=True)
    automatic = Collection(root, tmp_path / "w1", ToolPack(pack), settings=Settings(threads=0))
    explicit = Collection(root, tmp_path / "w2", ToolPack(pack), settings=Settings(threads=3))
    assert automatic.workers() == auto_threads()
    assert explicit.workers() == min(3, os.cpu_count() or 1)
