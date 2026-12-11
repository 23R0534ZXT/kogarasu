"""Native batch reads never trade per-artifact evidence for fewer process starts."""

import csv
import hashlib
import json
import os
import threading
import zipfile
from collections import Counter
from pathlib import Path

import pytest

from fireblade.core import native_batches
from fireblade.core.collection import Collection, ToolPack, check_cancel
from fireblade.core.engine import Case
from fireblade.core.errors import cancellation_scope
from fireblade.core.models import View
from fireblade.core.settings import Settings


def pack(tmp_path, tool):
    root = tmp_path / "pack"
    (root / tool).mkdir(parents=True)
    (root / tool / (tool + ".dll")).touch()
    (root / "dotnet").mkdir()
    for name in ("dotnet", "dotnet.exe"):
        (root / "dotnet" / name).touch()
    manifest = {
        "format": "fireblade-forensic-toolchain",
        "version": 1,
        "parsers": [{"name": tool, "commit": native_batches.QUALIFIED[tool][0]}],
    }
    (root / "manifest.json").write_text(json.dumps(manifest))
    return ToolPack(root)


def source_group(tmp_path, ext="lnk", duplicate=False):
    root = tmp_path / "sources"
    root.mkdir()
    # A duplicate basename in a nested directory must not merge its records.
    for number in range(6):
        folder = root / str(number)
        folder.mkdir()
        path = folder / f"record.{ext}"
        magic = b"ElfFile\0" if ext == "evtx" else b"\x4c\x00\x00\x00\x01\x14\x02\x00"
        path.write_bytes(magic + bytes([number if not duplicate else number % 5]) * 120)
    return root


def fake_reader(calls, *, defect=None):
    def execute(command, _cwd, log):
        mode = "-d" if "-d" in command else "-f"
        source = Path(command[command.index(mode) + 1])
        output = Path(command[command.index("--csv") + 1])
        paths = sorted(source.rglob("*.lnk")) if mode == "-d" else [source]
        calls.append((mode, source))
        if defect == "timeout" and mode == "-d":
            raise TimeoutError("directory reader timed out")
        with (output / "LECmd_Output.csv").open("w", encoding="utf-8", newline="") as stream:
            # Use non-normalized quoting deliberately, and preserve a multiline record.
            stream.write("SourceFile,TargetCreated,FileSize,Note\r\n")
            for number, path in enumerate(paths):
                if defect == "unknown" and mode == "-d" and number == 0:
                    path = source.parent / "outside.lnk"
                stream.write(f'"{path}",,1,"a,b\nrecord"\r\n')
        lines = [f"Processing {path}" for path in paths]
        lines.append(f"Processed {len(paths)} out of {len(paths)} files in 0.01 seconds")
        if defect == "warning" and mode == "-d":
            lines.append("WRN] file had an error")
        if defect == "count" and mode == "-d":
            lines[-1] = f"Processed 1 out of {len(paths)} files in 0.01 seconds"
        Path(log).write_text("\n".join(lines), encoding="utf-8")
        if defect == "changed" and mode == "-d":
            paths[0].write_bytes(b"changed bytes after batch")

    return execute


def import_collection(root, target, tools, threads=2):
    return Collection(root, target, tools, Settings(threads=threads, memory_mb=512))


def values(report):
    result = {}
    for document in report["documents"]:
        case = Case(document["path"], read_only=True)
        try:
            result[document["source"]["path"]] = (
                document["source"]["sha256"],
                case.headers,
                case.page(View()),
            )
        finally:
            case.close()
    return result


def dispositions(report):
    return {
        entry["path"]: (
            entry["status"],
            entry.get("sha256"),
            tuple((r["tool"], r["status"], r.get("reason")) for r in entry.get("runs", [])),
        )
        for entry in report["files"]
    }


def test_batch_preserves_exact_records_and_duplicate_receipts(tmp_path, monkeypatch):
    root = source_group(tmp_path, duplicate=True)
    tools = pack(tmp_path, "LECmd")
    calls = []
    monkeypatch.setattr("fireblade.core.collection.execute", fake_reader(calls))
    # Independent -f baseline. One worker makes duplicate ownership deterministic.
    with monkeypatch.context() as patch:
        patch.setattr(native_batches, "qualified_tools", lambda _: set())
        before = import_collection(root, tmp_path / "before", tools, threads=1).parse()
    assert len(calls) == 5
    calls.clear()
    after = import_collection(root, tmp_path / "after", tools, threads=1).parse()
    assert calls == [("-d", root)]
    assert dispositions(after) == dispositions(before)
    assert values(after) == values(before)
    for document in after["documents"]:
        path = Path(document["source"]["working_path"])
        assert b',,1,"a,b\nrecord"\r\n' in path.read_bytes()
    assert all(
        Path(run["batch"]["manifest"]).is_file()
        for entry in after["files"]
        for run in entry.get("runs", [])
    )


def test_fresh_archive_batches_only_full_subtrees_and_keeps_member_receipts(tmp_path, monkeypatch):
    root = source_group(tmp_path)
    evidence = tmp_path / "collection.zip"
    payloads = {f"links/{p.parent.name}/{p.name}": p.read_bytes() for p in root.rglob("*.lnk")}
    payloads["misc/isolated.lnk"] = next(iter(payloads.values())) + b"x"
    payloads["misc/notes.txt"] = b"example"
    with zipfile.ZipFile(evidence, "w") as archive:
        for name, data in payloads.items():
            archive.writestr(zipfile.ZipInfo(name, (2009, 2, 4, 6, 8, 10)), data)
    calls = []
    monkeypatch.setattr("fireblade.core.collection.execute", fake_reader(calls))
    work = import_collection(evidence, tmp_path / "work", pack(tmp_path, "LECmd"))
    report = work.parse()
    assert Counter(mode for mode, _ in calls) == {"-d": 1, "-f": 1}
    assert {directory for mode, directory in calls if mode == "-d"} == {
        work.output / "extracted" / "0001" / "links"
    }
    members = [
        entry
        for entry in report["files"]
        if entry.get("container") and entry["label"].endswith(".lnk")
    ]
    assert len(members) == 7
    for item in members:
        name = item["label"].split("!/", 1)[1]
        assert item["container"] == str(evidence)
        assert item["sha256"] == hashlib.sha256(payloads[name]).hexdigest()
        assert item["archive_modified_local"].startswith("2009-02-04")
        assert item["status"] == "complete"
        assert bool(item["runs"][0].get("batch")) == name.startswith("links/")


def test_flat_archive_batch_keeps_only_registered_nonmatching_peers(tmp_path):
    root = tmp_path / "extracted"
    root.mkdir()
    paths = [root / f"{n}.lnk" for n in range(4)]
    for path in paths:
        path.write_bytes(b"link")
    peer = root / "other.ini"
    peer.write_bytes(b"setting")
    pending = [(p, {"size": 4, "container": "source.zip"}) for p in paths]

    def plans(registered):
        return native_batches.plan(
            pending,
            set(),
            {"LECmd"},
            lambda: None,
            archive_roots={root: ("source.zip", set(paths) | set(registered))},
        )

    assert not plans({})
    chosen = plans({peer})
    assert set(chosen) == set(paths)
    assert len(chosen[paths[0]].peers) == 1
    (root / "unselected.lnk").write_bytes(b"other")
    assert not plans({peer, root / "unselected.lnk"})


@pytest.mark.parametrize("mutate_peer", [False, True])
def test_qualified_lnk_reader_leaves_archive_peer_with_its_own_receipt(
    tmp_path, monkeypatch, mutate_peer
):
    root = source_group(tmp_path)
    evidence = tmp_path / "source.zip"
    with zipfile.ZipFile(evidence, "w") as archive:
        for i, path in enumerate(sorted(root.rglob("*.lnk"))):
            archive.write(path, f"mixed/{i}.lnk")
        archive.writestr("mixed/config.ini", "key=value\n")
    calls = []
    reader = fake_reader(calls)

    def run(command, cwd, log):
        reader(command, cwd, log)
        if mutate_peer and "-d" in command:
            (Path(command[command.index("-d") + 1]) / "config.ini").write_bytes(b"other bytes")

    monkeypatch.setattr("fireblade.core.collection.execute", run)
    collection = import_collection(evidence, tmp_path / "work", pack(tmp_path, "LECmd"))
    report = collection.parse()
    assert Counter(mode for mode, _ in calls) == ({"-d": 1, "-f": 6} if mutate_peer else {"-d": 1})
    (peer,) = [entry for entry in report["files"] if entry.get("label", "").endswith("config.ini")]
    assert peer["container"] == str(evidence) and not any(
        r.get("batch") for r in peer.get("runs", [])
    )


@pytest.mark.parametrize("defect", ["unknown", "warning", "count", "timeout"])
def test_failed_batch_falls_back_to_all_independent_reads(tmp_path, monkeypatch, defect):
    root = source_group(tmp_path)
    tools = pack(tmp_path, "LECmd")
    calls = []
    monkeypatch.setattr("fireblade.core.collection.execute", fake_reader(calls, defect=defect))
    work = import_collection(root, tmp_path / "work", tools)
    report = work.parse()
    assert Counter(mode for mode, _path in calls) == {"-d": 1, "-f": 6}
    assert len(report["documents"]) == 6
    assert all(entry["status"] == "complete" for entry in report["files"])
    assert "reader.batch_fallback" in (work.output / "journal.jsonl").read_text()
    assert not list((work.output / "results").glob("native-batch-*"))


def test_batch_source_mutation_rejects_only_changed_evidence(tmp_path, monkeypatch):
    root = source_group(tmp_path)
    tools = pack(tmp_path, "LECmd")
    changed = root / "0" / "record.lnk"
    expected = hashlib.sha256(changed.read_bytes()).hexdigest()
    calls = []
    monkeypatch.setattr("fireblade.core.collection.execute", fake_reader(calls, defect="changed"))
    result = import_collection(root, tmp_path / "work", tools).parse()
    entry = next(e for e in result["files"] if e["path"] == str(changed))
    assert entry["status"] == "error" and entry["sha256"] == expected
    assert len(result["documents"]) == 5
    assert all(d["source"]["path"] != str(changed) for d in result["documents"])


def test_cancelled_batch_persists_source_fingerprints(tmp_path, monkeypatch):
    root = source_group(tmp_path)
    tools = pack(tmp_path, "LECmd")
    stop = threading.Event()
    changed = root / "0" / "record.lnk"
    digest = hashlib.sha256(changed.read_bytes()).hexdigest()

    def cancel(command, cwd, log):
        assert "-d" in command
        stop.set()
        check_cancel()

    monkeypatch.setattr("fireblade.core.collection.execute", cancel)
    work = import_collection(root, tmp_path / "work", tools)
    with cancellation_scope(stop):
        report = work.parse()
    assert report["status"] == "cancelled" and not report["documents"]
    assert all(entry["sha256"] for entry in report["files"])
    changed.write_bytes(b"changed")
    monkeypatch.setattr("fireblade.core.collection.execute", fake_reader([]))
    replay = Collection.reopen(work.output, tools).resume()
    entry = next(e for e in replay["files"] if e["path"] == str(changed))
    assert entry["status"] == "error" and entry["sha256"] == digest
    assert len(replay["documents"]) == 5


def test_plan_never_expands_a_partial_selection_or_follows_links(tmp_path):
    root = source_group(tmp_path)
    paths = sorted(root.rglob("*.lnk"))
    pending = [(path, {"size": path.stat().st_size}) for path in paths]
    tools = {"LECmd"}
    assert len(native_batches.plan(pending, {root}, tools, lambda: None)) == 6
    assert not native_batches.plan(pending[:-1], {root}, tools, lambda: None)
    (root / "unselected.txt").write_text("unselected")
    assert not native_batches.plan(pending, {root}, tools, lambda: None)
    (root / "unselected.txt").unlink()
    outside = tmp_path / "outside"
    outside.mkdir()
    try:
        (root / "link").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("Directory symlinks not available")
    assert not native_batches.plan(pending, {root}, tools, lambda: None)


@pytest.mark.parametrize(
    ("tool", "suffix", "limit"),
    [("PECmd", "pf", 1024), ("LECmd", "lnk", 512), ("EvtxECmd", "evtx", 512)],
)
def test_native_batch_file_limits_keep_complete_directories(tmp_path, tool, suffix, limit):
    root = tmp_path / "artifacts"
    root.mkdir()
    pending = []
    for i in range(limit):
        source = root / f"{i}.{suffix}"
        source.write_bytes(b"artifact")
        pending.append((source, {"size": 8}))

    def plans(entries):
        return native_batches.plan(entries, {root}, {tool}, lambda: None)

    selected = plans(pending)
    assert set(selected) == {source for source, _ in pending}
    extra = root / f"extra.{suffix}"
    extra.write_bytes(b"artifact")
    assert not plans(pending)
    assert not plans([*pending, (extra, {"size": 8})])


def empty_evtx_header(marker):
    header = bytearray(4096)
    header[:8] = b"ElfFile\0"
    header[40:42] = (4096).to_bytes(2, "little")
    header[120] = marker
    return header


def test_explicit_evtx_zero_receipt_and_missing_summary_are_distinct(tmp_path, monkeypatch):
    root = source_group(tmp_path, ext="evtx")
    for number, path in enumerate(sorted(root.rglob("*.evtx"))):
        path.write_bytes(empty_evtx_header(number))
    tools = pack(tmp_path, "EvtxECmd")
    calls = []

    def execute(command, _cwd, log):
        mode = "-d" if "-d" in command else "-f"
        source = Path(command[command.index(mode) + 1])
        output = Path(command[command.index("--csv") + 1])
        paths = sorted(source.rglob("*.evtx")) if mode == "-d" else [source]
        calls.append((mode, source))
        lines = []
        with (output / "EvtxECmd_Output.csv").open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(["SourceFile", "EventRecordId", "TimeCreated", "Channel"])
            for path in paths:
                lines.append(f"Processing {path}...")
                number = int(path.parent.name)
                if number == 5 and mode == "-d":
                    # Absence of both rows AND summary is not a verified empty read.
                    continue
                count = number % 2
                if count:
                    writer.writerow([path, 1, "2026-01-01", f"C{number}"])
                lines.append(f"Records included: {count} Errors: 0 Events dropped: 0")
        Path(log).write_text("\n".join(lines))
        if mode == "-d":
            assert command[command.index("--dedupe") + 1] == "false"

    monkeypatch.setattr("fireblade.core.collection.execute", execute)
    work = import_collection(root, tmp_path / "work", tools)
    result = work.parse()
    assert Counter(mode for mode, _path in calls) == {"-d": 1, "-f": 1}
    assert len(result["documents"]) == 3
    for entry in result["files"]:
        number = int(Path(entry["path"]).parent.name)
        run = entry["runs"][0]
        assert bool(run.get("batch")) == (number != 5)
        if number % 2 == 0:
            assert run["status"] == "no_output" and run["empty_verified"]
        else:
            assert run["status"] == "complete"


def test_wrong_reader_version_cannot_trigger_batch(tmp_path, monkeypatch):
    root = source_group(tmp_path)
    tools = pack(tmp_path, "LECmd")
    manifest = tools.root / "manifest.json"
    data = json.loads(manifest.read_text())
    data["parsers"][0]["commit"] = "not-qualified"
    manifest.write_text(json.dumps(data))
    calls = []
    monkeypatch.setattr("fireblade.core.collection.execute", fake_reader(calls))
    work = import_collection(root, tmp_path / "work", tools)
    assert len(work.parse()["documents"]) == 6
    assert Counter(mode for mode, _path in calls) == {"-f": 6}


@pytest.mark.parametrize(
    ("separator", "encoding"),
    [(",", "utf-8"), (".", "utf-8"), ("\u202f", "utf-8"), ("\xa0", "oem")],
)
def test_evtx_summary_validates_localized_record_counts(tmp_path, separator, encoding):
    if encoding == "oem":
        if os.name != "nt" or separator.encode("oem", "replace").decode("oem") != separator:
            pytest.skip("Requires a Windows OEM code page with a nonbreaking grouping space")
    source = Path(tmp_path.anchor) / "Application.evtx"
    log = tmp_path / "parser.log"
    log.write_bytes(
        (
            f"Processing {source}...\nRecords included: 16{separator}276 Errors: 0 Events dropped: 0\n"
        ).encode(encoding)
    )
    group = native_batches.BatchPlan(tmp_path, "EvtxECmd", ((source, {}),))
    counts = native_batches._log_counts(log, group, {source: 16276}, lambda: None)
    assert counts == {source: 16276}
    with pytest.raises(ValueError):
        native_batches._log_counts(log, group, {source: 16275}, lambda: None)


@pytest.mark.parametrize(
    "message",
    [
        "Records included: 1 02 Errors: 0 Events dropped: 0",
        "Records included: 102 Errors: 1\u202f000 Events dropped: 0",
        "Records included: 102 Errors: 0 Events dropped: 1\xa0000",
    ],
)
def test_evtx_rejects_malformed_or_nonzero_diagnostic_counts(tmp_path, message):
    source = tmp_path / "Application.evtx"
    log = tmp_path / "parser.log"
    log.write_text(f"Processing {source}...\n{message}\n", encoding="utf-8")
    group = native_batches.BatchPlan(tmp_path, "EvtxECmd", ((source, {}),))
    with pytest.raises(ValueError):
        native_batches._log_counts(log, group, {source: 102}, lambda: None)


def test_evtx_routes_repeated_records_without_reparsing_their_source_path(tmp_path, monkeypatch):
    first, second = tmp_path / "Application.evtx", tmp_path / "System.evtx"
    # The reader returns ordered runs of a channel, but rows may alternate.
    table = tmp_path / "output.csv"
    with table.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["SourceFile", "EventRecordId", "TimeCreated", "Channel"])
        for i in range(120):
            writer.writerow([[first, second][i % 2], i, "", "Channel"])

    conversions = 0

    def counted_path(value):
        nonlocal conversions
        conversions += 1
        return Path(value)

    monkeypatch.setattr(native_batches, "Path", counted_path)
    destinations = {first: tmp_path / "first", second: tmp_path / "second"}
    counts, *_ = native_batches._split(table, "EvtxECmd", destinations, lambda: None)
    assert counts == {first: 60, second: 60}
    for number, source in enumerate((first, second)):
        with (destinations[source] / table.name).open(encoding="utf-8", newline="") as stream:
            assert [int(r["EventRecordId"]) for r in csv.DictReader(stream)] == list(
                range(number, 120, 2)
            )
    assert conversions <= len(destinations)
