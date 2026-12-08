"""The Linux reader runs in its own process, and degrades instead of failing."""

import csv
from pathlib import Path

import pytest

from fireblade.core.collection import Collection, ToolPack
from fireblade.core.engine import Case
from fireblade.core.models import View
from fireblade.core.parse_pool import ParsePool
from fireblade.core.settings import Settings


def test_the_worker_is_told_where_the_package_lives(monkeypatch):
    """A source checkout is not installed: the child must still import fireblade."""
    import os

    import fireblade

    monkeypatch.delenv("PYTHONPATH", raising=False)
    environment = ParsePool(1)._environment()
    root = os.path.dirname(os.path.dirname(os.path.abspath(fireblade.__file__)))
    assert environment["PYTHONPATH"].split(os.pathsep)[0] == root
    assert environment["PYTHONUTF8"] == "1"


def test_a_file_is_read_in_another_process(tmp_path):
    source = tmp_path / "auth.log"
    source.write_text(
        "Jan  2 03:04:05 host sshd[42]: Accepted password for root from 10.0.0.5 port 22 ssh2\n",
        encoding="utf-8",
    )
    out = tmp_path / "out"
    out.mkdir()
    pool = ParsePool(2).start()
    try:
        result = pool.run(source, out)
    finally:
        pool.close()
    assert result["structured"] == 1 and result["raw"] == 0
    assert len(result["outputs"]) == 1 and result["outputs"][0]["rows"] == 1
    with Path(result["outputs"][0]["csv"]).open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 1
    assert rows[0]["Hôte"] == "host" and rows[0]["PID"] == "42"
    assert (
        rows[0]["Texte brut"]
        == "Jan  2 03:04:05 host sshd[42]: Accepted password for root from 10.0.0.5 port 22 ssh2"
    )


def test_a_worker_that_fails_before_output_falls_back_on_this_process(tmp_path, monkeypatch):
    root = tmp_path / "evidence"
    root.mkdir()
    (root / "auth.log").write_text(
        "Jan  2 03:04:05 host sshd[42]: Accepted password for root from 10.0.0.5 port 22 ssh2\n",
        encoding="utf-8",
    )
    collection = Collection(root, tmp_path / "work", ToolPack(tmp_path / "pack"))

    def refuse(self, source, output, span=None):
        raise RuntimeError("worker interrupted before producing output")

    monkeypatch.setattr(ParsePool, "run", refuse)
    report = collection.parse()
    assert report["status"] == "complete"
    assert_log_document(report)
    assert collection.parser_pool() is None


def assert_log_document(report):
    assert report["files"][0]["status"] == "complete"
    assert len(report["documents"]) == 1
    case = Case(report["documents"][0]["path"])
    try:
        assert case.info["rows"] == 1
        [row] = case.page(View())
        fields = dict(zip(case.headers, row[1:]))
        assert fields["Hôte"] == "host" and fields["PID"] == "42"
        assert (
            fields["Texte brut"]
            == "Jan  2 03:04:05 host sshd[42]: Accepted password for root from 10.0.0.5 port 22 ssh2"
        )
    finally:
        case.close()


def test_a_pool_that_cannot_spawn_falls_back_on_this_process(tmp_path, monkeypatch):
    source = tmp_path / "auth.log"
    source.write_text(
        "Jan  2 03:04:05 host sshd[42]: Accepted password for root from 10.0.0.5 port 22 ssh2\n",
        encoding="utf-8",
    )
    original = source.read_bytes()
    collection = Collection(
        source, tmp_path / "work", ToolPack(tmp_path / "pack"), settings=Settings(threads=1)
    )
    attempts = []

    def refuse(self):
        attempts.append(self)
        raise OSError("qualification: process start refused")

    monkeypatch.setattr(ParsePool, "_spawn", refuse)
    report = collection.parse()
    assert attempts, "start really attempted to spawn a worker"
    assert report["status"] == "complete"
    assert_log_document(report)
    assert collection.parser_pool() is None and source.read_bytes() == original


def test_partial_pool_start_reaps_already_started_worker(monkeypatch):
    original = ParsePool._spawn
    created = []

    def spawn_one(self):
        if created:
            raise OSError("qualification: second process failed to start")
        worker = original(self)
        created.append(worker)
        return worker

    monkeypatch.setattr(ParsePool, "_spawn", spawn_one)
    pool = ParsePool(2)
    try:
        with pytest.raises(OSError, match="second process failed to start"):
            pool.start()
        assert len(created) == 1
        worker = created[0]
        assert worker.poll() is not None
        assert worker.stdin.closed and worker.stdout.closed
        assert not pool._free
    finally:
        pool.close()


def test_a_busy_pool_does_not_start_extra_workers():
    pool = ParsePool(2).start()
    workers = pool._take_all()
    try:
        assert len(workers) == 2 and not pool._free
        assert pool.start() is pool
        assert not pool._free
    finally:
        for worker in workers:
            pool._release(worker)
        pool.close()
