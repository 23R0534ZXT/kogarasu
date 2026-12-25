"""Benign qualification-report regressions; external engines are never executed."""

import csv
import gzip
import hashlib
import importlib
import io
import json
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.benchmarks import (
    audit_native_readers as native,
)
from scripts.benchmarks import (
    audit_v020,
    benchmark_timeline,
    coverage,
)
from scripts.benchmarks import (
    linux_journal_oracle as journal,
)


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def argv(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["qualification", *map(str, args)])


@pytest.mark.parametrize(
    "fault,stage",
    [
        ("help", "help:EvtxECmd"),
        ("Shellbags", "reader:Shellbags"),
        ("WebCache", "reader:WebCache"),
        ("detection", "hayabusa"),
        ("context", "context"),
        ("source", "source_integrity"),
        (None, None),
    ],
)
def test_native_qualification_never_passes_a_missing_required_stage(
    tmp_path, monkeypatch, fault, stage
):
    root = tmp_path / "pack"
    qa = root / "qa"
    (qa / "registry").mkdir(parents=True)
    system = qa / "System.evtx"
    system.write_bytes(b"ordinary QA stub bytes")
    for name in ("SYSTEM", "SYSTEM.LOG1", "SYSTEM.LOG2"):
        with gzip.open(qa / "registry" / (name + ".gz"), "wb") as stream:
            stream.write(b"registry fixture")
    for group, tool in (("matrix", "RECmd"), ("browser", "WebCache")):
        folder = qa / group / tool
        folder.mkdir(parents=True)
        path = folder / "sample"
        path.write_text("ordinary fixture")
        records = [dict(tool=tool, name="sample", sha256=sha(path))]
        (qa / (group + "-sources.json")).write_text(json.dumps(records))
        config_name = (
            "forensic-qa-fixtures.json"
            if group == "matrix"
            else "forensic-browser-qa-fixtures.json"
        )
        config = tmp_path / "config"
        config.mkdir(exist_ok=True)
        (config / config_name).write_text(json.dumps(records))
    lock = dict(
        parsers=[dict(name=tool, commit="qa") for tool in native.PARSERS],
        hayabusa={"version": "qa"},
        evtx_fixture={"sha256": sha(system)},
    )
    (config / "forensic-toolchain.json").write_text(json.dumps(lock))
    (root / "manifest.json").write_text(json.dumps(lock))
    monkeypatch.setattr(native, "CONFIG_DIR", config, raising=False)
    for tool in (*native.PARSERS, "Shellbags", "Hayabusa"):
        folder = root / tool
        folder.mkdir()
        (folder / (tool + ".dll")).touch()
    dotnet, hayabusa = tmp_path / "dotnet", tmp_path / "hayabusa"
    dotnet.touch()
    hayabusa.touch()
    analysis = tmp_path / "stub.timeline"
    analysis.write_bytes(b"stub result")

    def execute(command, cwd, log, timeout=60):
        assert timeout == 60
        if fault == "help" and Path(cwd).name == "EvtxECmd":
            raise OSError("ordinary help failure")
        Path(log).write_text("help output --no-wizard")

    class StubCollection:
        def __init__(self, evidence, output, pack):
            self.evidence = evidence

        def parse(self):
            if fault == "source":
                (self.evidence / "new-file.txt").write_text("ordinary extra file")
            return {
                "status": "complete",
                "files": [
                    dict(
                        path=str(self.evidence / "System.evtx"),
                        status="complete",
                        runs=[
                            dict(
                                tool=tool, status="complete", outputs=[{"analysis": str(analysis)}]
                            )
                        ],
                    )
                    for tool in (*native.PARSERS, "Shellbags", "WebCache")
                    if tool != fault
                ],
            }

        def analyze(self):
            if fault == "detection":
                raise ValueError("ordinary detection failure")
            return {"detection": {"status": "complete", "alerts": 1, "analysis": str(analysis)}}

    class StubCase:
        headers = ["Marker"]

        def __init__(self, path):
            self.path = path

        def count(self, view):
            return 1

        def page(self, view):
            return [(1, "value")]

        def close(self):
            pass

    def context(collection, alert, alert_analysis, row):
        if fault == "context":
            raise ValueError("ordinary context failure")
        return dict(
            analysis=str(analysis),
            alert_analysis=alert_analysis,
            alert_row=row,
            association="exact",
            references=1,
            events=1,
            truncated=False,
        )

    monkeypatch.setattr(native, "execute", execute)
    monkeypatch.setattr(native, "Collection", StubCollection)
    monkeypatch.setattr(native, "Case", StubCase)
    monkeypatch.setattr("fireblade.core.alert_context.build_context", context)
    output = tmp_path / "output"
    argv(
        monkeypatch,
        "--toolpack",
        root,
        "--dotnet",
        dotnet,
        "--hayabusa",
        hayabusa,
        "--directory",
        output,
    )
    if fault is None:
        native.main()
    else:
        with pytest.raises(SystemExit) as exc:
            native.main()
        assert exc.value.code != 0
    report = json.loads((output / "results.json").read_text())
    assert report["checks"]["pack"]["status"] == "passed"
    assert report["checks"]["collection"]["status"] == "passed"
    if fault is None:
        assert report["status"] == "passed"
        assert all(check["status"] == "passed" for check in report["checks"].values())
    else:
        assert report["status"] == "failed"
        assert report["checks"][stage]["status"] == "failed"


@pytest.mark.parametrize(
    "fault", ["collector_status", "errors", "missing_mft", "missing_gzip", "raw_mismatch", None]
)
def test_disk_matrix_refuses_incomplete_or_unpinned_results(tmp_path, monkeypatch, fault):
    from dissect.target import Target

    directory = tmp_path / "fixtures"
    directory.mkdir()
    expected = []
    for name in ("ext4.bin", "ntfs.bin"):
        source = directory / name
        source.write_bytes(b"benign raw sample")
        compressed = directory / (name + ".gz")
        with gzip.open(compressed, "wb") as stream:
            stream.write(source.read_bytes())
        expected.append(("local", "qa", compressed.name, sha(compressed)))
    source_ewf = Path(__file__).parent / "data/ewf/image.E01"
    image = directory / "image.E01"
    image.write_bytes(source_ewf.read_bytes())
    expected.append(("local", "qa", image.name, sha(image)))
    monkeypatch.setattr(audit_v020, "PUBLIC_FIXTURES", expected)
    if fault == "missing_gzip":
        (directory / "ntfs.bin.gz").unlink()
    if fault == "raw_mismatch":
        (directory / "ntfs.bin").write_bytes(b"different ordinary bytes")

    class Entry:
        def __init__(self, name):
            self.name = name

        def read_bytes(self):
            return b"dissect test file in ext4\n" if self.name == "test_file" else b"mft fixture"

        def open(self, mode):
            assert mode == "rb"
            return io.BytesIO(self.read_bytes())

    class FS:
        def __init__(self, source):
            self.source = source

        def path(self, name):
            if name == "/":
                names = (
                    ["test_file", "xattr_cap"]
                    if self.source.name == "ext4.bin"
                    else ["$MFT", "File.txt"]
                )
                return SimpleNamespace(iterdir=lambda: [Entry(n) for n in names])
            return Entry(Path(name).name)

    monkeypatch.setattr(
        Target, "open", lambda source: SimpleNamespace(filesystems=[FS(source)], disks=[])
    )

    class Collector:
        def __init__(self, source, work, pack, source_kind):
            self.source, self.work = source, work

        def parse(self):
            artifacts = []
            ntfs = self.source.name == "ntfs.bin"
            if ntfs and fault != "missing_mft":
                self.work.mkdir()
                path = self.work / "$MFT"
                path.write_bytes(b"mft fixture")
                artifacts = [dict(extracted=str(path), relative="$MFT", size=11, sha256=sha(path))]
            return {
                "status": "cancelled" if ntfs and fault == "collector_status" else "complete",
                "disk": dict(
                    visited=20 if ntfs else 2,
                    extracted=len(artifacts),
                    artifacts=artifacts,
                    errors=["ordinary traversal error"] if ntfs and fault == "errors" else [],
                ),
            }

    monkeypatch.setattr(audit_v020, "DiskCollection", Collector)
    root = tmp_path / "work"
    root.mkdir()
    result = audit_v020.disk_matrix(root, directory)
    assert result["finding"] is (fault is not None)
    for item in result["results"]:
        name = Path(item["source"]).name
        assert item["status"] == (
            "failed" if name == "ntfs.bin" and fault is not None else "passed"
        )


@pytest.mark.parametrize("fault", [None, "missing_source", "truncated_export"])
def test_coverage_oracle_rejects_unobserved_cardinality(tmp_path, monkeypatch, fault):
    class StubCase:
        def __init__(self, path):
            self.path = Path(path)

        def import_csv(self, source):
            self.info = dict(path=str(source), size=source.stat().st_size, sha256=sha(source))

        def export(self, path, view):
            with Path(path).open("w", encoding="utf-8", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow(coverage.HEADERS)
                if fault != "truncated_export":
                    for n in (0, 10):
                        writer.writerow(
                            [
                                coverage.DATES[n % 4],
                                "watch",
                                f"Event {n} · quoted, multiline\nvalue",
                                "",
                            ]
                        )
            return dict(verified_rows=2, written=2, expected=2, sha256=sha(path))

        def close(self):
            pass

    def audit(reader, **kwargs):
        sources = []
        if fault != "missing_source":
            sources = [
                dict(
                    path=d.path,
                    source=d.source_info["path"],
                    read=20,
                    selected=2,
                    dated=10,
                    undated=10,
                    naive=5,
                    empty_columns=["Empty"],
                )
                for d in reader.documents
            ]
        return dict(counts={"error": 0, "warning": 0}, sources=sources)

    monkeypatch.setattr(coverage, "Case", StubCase)
    monkeypatch.setattr(coverage, "audit", audit)
    if fault is None:
        assert coverage.benchmark(tmp_path, rows_per_source=20)["verified_export_rows"] == 2
    else:
        expected = {
            "missing_source": "Coverage must report both independent sources",
            "truncated_export": "Missing or incorrect exported record 0",
        }[fault]
        with pytest.raises(AssertionError, match=expected):
            coverage.benchmark(tmp_path, rows_per_source=20)


def test_timeline_export_recounts_a_shortened_actual_file(tmp_path, monkeypatch):
    original = benchmark_timeline.TimelineStore.export_csv

    def shorter(self, target, **kwargs):
        receipt = original(self, target, **kwargs)
        with Path(target).open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.reader(stream))
        # Simulate an ordinary incomplete write in the test-owned output only.
        with Path(target).open("w", encoding="utf-8-sig", newline="") as stream:
            csv.writer(stream).writerows(rows[:-1])
        return receipt

    monkeypatch.setattr(benchmark_timeline.TimelineStore, "export_csv", shorter)
    argv(monkeypatch, "--directory", tmp_path / "work", "--rows", "250")
    with pytest.raises(AssertionError, match="Missing or malformed export record"):
        benchmark_timeline.main()
    assert json.loads((tmp_path / "work/results.json").read_text())["status"] == "failed"


@pytest.mark.parametrize("stage", ["case", "store"])
def test_timeline_constructor_failure_releases_owned_resources(tmp_path, monkeypatch, stage):
    monitor = SimpleNamespace(started=False, joined=False)
    monitor.start = lambda: setattr(monitor, "started", True)
    monitor.join = lambda: setattr(monitor, "joined", True)
    stop = threading.Event()
    monkeypatch.setattr(
        benchmark_timeline,
        "threading",
        SimpleNamespace(Event=lambda: stop, Thread=lambda **kw: monitor),
    )
    closed = []

    def case(path, **kwargs):
        if stage == "case":
            raise RuntimeError("ordinary Case startup failure")
        return SimpleNamespace(close=lambda: closed.append(True))

    def store(**kwargs):
        raise RuntimeError("ordinary store startup failure")

    monkeypatch.setattr(benchmark_timeline, "Case", case)
    monkeypatch.setattr(benchmark_timeline, "TimelineStore", store)
    argv(monkeypatch, "--directory", tmp_path / "work", "--rows", "250")
    with pytest.raises(RuntimeError, match="startup failure"):
        benchmark_timeline.main()
    assert monitor.started and monitor.joined and stop.is_set()
    assert closed == ([True] if stage == "store" else [])


def test_ioc_benchmark_import_is_inert(monkeypatch):
    module = "scripts.benchmarks.ioc_hunt"
    sys.modules.pop(module, None)

    def refuse(*a, **kw):
        raise AssertionError("benchmark must not start on import")

    monkeypatch.setattr(tempfile, "TemporaryDirectory", refuse)
    importlib.import_module(module)


@pytest.mark.parametrize("fault", ["missing_corruption", "changed", "timeout", None])
def test_journal_oracle_reports_local_unverified_provenance_and_failures(
    tmp_path, monkeypatch, fault
):
    names = [
        "a.journal",
        "b.journal",
        "unused.journal" if fault != "missing_corruption" else "c.journal",
    ]
    for name in names:
        (tmp_path / name).write_text(name)
    calls = []

    def rows(stream):
        if stream.read() == b"unused.journal":
            raise ValueError("simulated incomplete transfer")
        yield {"Champs": json.dumps({"fields": {"MESSAGE": ["hello"]}})}

    def execute(command, **kwargs):
        calls.append(kwargs)
        source = Path(command[command.index("--file") + 1])
        if fault == "timeout" and source.name == "a.journal" and kwargs.get("timeout"):
            raise subprocess.TimeoutExpired(command, kwargs["timeout"])
        if fault == "changed" and source.name == "a.journal":
            source.write_text("changed ordinary sample")
        if "--verify" in command:
            return SimpleNamespace(
                returncode=int(source.name == "unused.journal"), stdout="", stderr=""
            )
        return SimpleNamespace(returncode=0, stdout='{"MESSAGE":"hello"}\n', stderr="")

    monkeypatch.setattr(journal, "journal_rows", rows)
    monkeypatch.setattr(journal.subprocess, "run", execute)
    report = journal.qualify(tmp_path)
    assert report["provenance"]["status"] == "local_unverified"
    assert report["status"] == ("passed" if fault is None else "failed")
    assert all(call.get("timeout", 0) > 0 for call in calls)
    if fault == "changed":
        assert not report["fixtures"][0]["source_unchanged"]


@pytest.mark.parametrize("module", ["audit_v020", "benchmark_timeline"])
def test_assertion_based_cli_refuses_optimized_python_before_work(module):
    # --help is inert even on the old implementation; no benchmark/probe runs.
    result = subprocess.run(
        [sys.executable, "-O", "-m", f"scripts.benchmarks.{module}", "--help"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode != 0
    assert "assert" in (result.stdout + result.stderr).lower()


def test_small_actual_coverage_benchmark_has_independent_export_count(tmp_path):
    report = coverage.benchmark(tmp_path, rows_per_source=40)
    assert report["status"] == "passed" and report["rows"] == 80
    assert report["analyses"] == 2 and report["verified_export_rows"] == 4
    assert report["export_sha256"] == sha(tmp_path / "export.csv")


def test_small_actual_timeline_benchmark_produces_verified_report(tmp_path, monkeypatch):
    argv(monkeypatch, "--directory", tmp_path / "work", "--rows", "250")
    benchmark_timeline.main()
    report = json.loads((tmp_path / "work/results.json").read_text())
    assert report["status"] == "passed" and report["verified_export_rows"] == 3
    assert report["export_sha256"] == sha(tmp_path / "work/matches.csv")


def test_small_actual_ioc_benchmark_checks_indicator_set(tmp_path):
    from scripts.benchmarks.ioc_hunt import benchmark

    report = benchmark(tmp_path, iocs=5)
    assert report["status"] == "passed"
    assert report["verified_indicators"] == 5 and report["matches"] == 10


def test_ioc_benchmark_rejects_empty_indicators_with_successful_counters(tmp_path, monkeypatch):
    from scripts.benchmarks import ioc_hunt

    closed = []
    stub = SimpleNamespace(
        metadata={
            "matching_fields": 10,
            "matched_iocs": 5,
            "stored_hits": 10,
            "status": "complete",
        },
        indicators=lambda: [],
        close=lambda: closed.append(True),
    )
    monkeypatch.setattr(ioc_hunt, "hunt", lambda *args, **kwargs: stub)
    with pytest.raises(AssertionError, match="Indicator receipt count differs"):
        ioc_hunt.benchmark(tmp_path, iocs=5)
    assert closed == [True]


def test_disk_matrix_qualifies_local_ntfs_and_ewf_but_not_absent_ext4(tmp_path):
    # Retained upstream NTFS gzip and public EWF are benign local fixtures.
    # The missing ext4 fixture is explicitly unqualified; no fetch and no other audit probes.
    directory = tmp_path / "fixtures"
    directory.mkdir()
    fixture = Path(__file__).parent / "fixtures/disks/ntfs.bin.gz"
    compressed = directory / fixture.name
    compressed.write_bytes(fixture.read_bytes())
    with gzip.open(compressed, "rb") as stream:
        (directory / "ntfs.bin").write_bytes(stream.read())
    (directory / "image.E01").write_bytes(
        (Path(__file__).parent / "data/ewf/image.E01").read_bytes()
    )
    root = tmp_path / "work"
    root.mkdir()
    result = audit_v020.disk_matrix(root, directory)
    assert result["finding"]
    by_name = {Path(item["source"]).name: item for item in result["results"]}
    assert by_name["ext4.bin"]["status"] == "failed"
    assert by_name["ntfs.bin"]["status"] == "passed", by_name["ntfs.bin"]
    assert by_name["image.E01"]["status"] == "passed", by_name["image.E01"]
    assert by_name["ntfs.bin"]["visited"] > 10 and by_name["ntfs.bin"]["source_unchanged"]
