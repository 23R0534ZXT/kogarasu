"""Offline reader integrity and cooperative cancellation regressions."""

import csv
import gzip
import io
import sys
import tarfile
import threading
import time
from pathlib import Path

import pytest

from fireblade.core import archives, linux_logs, linux_slices
from fireblade.core.collection import Collection, ToolPack
from fireblade.core.errors import OperationCancelled, cancellation_scope
from fireblade.core.parse_pool import ParsePool
from fireblade.core.settings import Settings


def interrupted_archive(path):
    raw = io.BytesIO()
    content = b"Jan  1 12:00:00 test-host service[7]: normal note\n"
    with tarfile.open(fileobj=raw, mode="w") as tar:
        member = tarfile.TarInfo("notes.log")
        member.size = len(content)
        tar.addfile(member, io.BytesIO(content))
    path.write_bytes(gzip.compress(raw.getvalue())[:-4])
    return content


def test_incomplete_gzip_tar_retains_read_member_but_reports_failure(tmp_path):
    source = tmp_path / "transfer.tar.gz"
    content = interrupted_archive(source)
    files, problems = archives.extract(source, tmp_path / "output")
    assert [file.read_bytes() for file in files] == [content]
    assert problems
    assert any(
        "end" in str(problem).lower() or "truncat" in str(problem).lower() for problem in problems
    )


def test_linux_log_archive_requires_finished_compression_stream(tmp_path):
    source = tmp_path / "linux-logs.tar.gz"
    interrupted_archive(source)
    output = tmp_path / "output"
    output.mkdir()
    result = linux_logs.parse(source, output)
    assert result["warnings"]
    assert any(member["status"] == "error" for member in result["members"])
    with Path(result["outputs"][0]["csv"]).open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 1
    assert rows[0]["Texte brut"].endswith("normal note")


STUB_WORKER = r"""
import json
import sys
import time
from pathlib import Path
from fireblade.core.linux_logs import parse

for line in sys.stdin:
    job = json.loads(line)
    if job.get("stop"):
        break
    source, output = Path(job["source"]), Path(job["output"])
    result = parse(source, output, span=job.get("span"))
    if source.name.startswith("slow"):
        # Pause once normal output exists, modelling a long reader whose request
        # has not completed yet. The controller can cancel deterministically.
        (output / "worker-ready").touch()
        time.sleep(0.8)
    print(json.dumps({"status": "ok", "result": result}), flush=True)
"""


@pytest.mark.parametrize("workers", [1, 2])
def test_cancel_interrupts_running_workers_and_releases_capacity(tmp_path, monkeypatch, workers):
    monkeypatch.setattr(ParsePool, "_command", lambda _: [sys.executable, "-c", STUB_WORKER])
    pool = ParsePool(workers).start()
    jobs = []
    for i in range(workers):
        source = tmp_path / f"slow{i}.log"
        source.write_text("Jan  1 12:00:00 test-host service[7]: normal note\n")
        output = tmp_path / f"out{i}"
        output.mkdir()
        jobs.append(dict(source=str(source), output=str(output), span=None))
    stop = threading.Event()
    ready = threading.Event()

    def request_stop():
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if all((Path(job["output"]) / "worker-ready").exists() for job in jobs):
                ready.set()
                stop.set()
                return
            time.sleep(0.01)

    controller = threading.Thread(target=request_stop)
    controller.start()
    try:
        with cancellation_scope(stop):
            with pytest.raises(OperationCancelled):
                if workers == 1:
                    pool.run(jobs[0]["source"], jobs[0]["output"])
                else:
                    pool.run_many(jobs)
        assert ready.is_set()
        assert all(not list(Path(job["output"]).glob("*.csv")) for job in jobs)
        source = tmp_path / "normal.log"
        source.write_text("Jan  1 12:00:00 test-host service[7]: normal note\n")
        output = tmp_path / "new-output"
        output.mkdir()
        assert pool.run(source, output)["structured"] == 1
    finally:
        controller.join(timeout=6)
        pool.close()


def test_slice_scan_honors_cancellation(tmp_path, monkeypatch):
    source = tmp_path / "access.log"
    source.write_text("Jan  1 12:00:00 test-host service[7]: normal note\n" * 20)
    monkeypatch.setattr(linux_slices, "MIN_SLICE_BYTES", 0)
    stop = threading.Event()
    stop.set()
    with cancellation_scope(stop), pytest.raises(OperationCancelled):
        linux_slices.plan(source, 3)


def test_pool_failure_after_output_can_retry_without_collision(tmp_path, monkeypatch):
    source = tmp_path / "access.log"
    source.write_text("Jan  1 12:00:00 test-host service[7]: normal note\n")

    def fail_after_output(self, source, output, span=None):
        (Path(output) / "Linux — journaux.csv").write_text("Marker\nunfinished\n")
        raise RuntimeError("Synthetic reader interruption")

    monkeypatch.setattr(ParsePool, "run", fail_after_output)
    collection = Collection(
        source, tmp_path / "work", ToolPack(tmp_path / "pack"), settings=Settings(threads=1)
    )
    report = collection.parse()
    assert report["files"][0]["status"] == "complete"
    assert len(report["documents"]) == 1
    assert report["documents"][0]["source"]["rows"] == 1
