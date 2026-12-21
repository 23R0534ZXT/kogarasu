import csv
import hashlib
import io
import json
import shutil
from pathlib import Path

import pytest

from scripts.qualify_large_replay import replay


def test_replay_keeps_quoted_multiline_records_and_only_one_bom_header(tmp_path, monkeypatch):
    source = tmp_path / "base.csv"
    payload = '\ufeffName,Details\r\nalice,"first\nsecond"\r\nélève,"a,b"\r\n'.encode()
    source.write_bytes(payload)
    monkeypatch.setattr(
        shutil, "disk_usage", lambda path: shutil._ntuple_diskusage(100 * 1024**3, 0, 100 * 1024**3)
    )
    target = tmp_path / "replayed.csv"
    result = replay(source, target, hashlib.sha256(payload).hexdigest(), repeats=5)
    with target.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.reader(stream))
    assert rows == [["Name", "Details"]] + [["alice", "first\nsecond"], ["élève", "a,b"]] * 5
    assert source.read_bytes() == payload
    assert result["sha256"] == hashlib.sha256(target.read_bytes()).hexdigest()
    assert target.read_bytes().count(b"\xef\xbb\xbf") == 1
    before = target.read_bytes()
    with pytest.raises(FileExistsError):
        replay(source, target, result["sha256"])
    assert target.read_bytes() == before


def test_failed_source_integrity_removes_only_the_new_replay(tmp_path, monkeypatch):
    monkeypatch.setattr(
        shutil, "disk_usage", lambda path: shutil._ntuple_diskusage(100 * 1024**3, 0, 100 * 1024**3)
    )
    source = tmp_path / "source.csv"
    source.write_bytes(b"Name\noriginal\n")
    with pytest.raises(ValueError, match="SHA-256"):
        replay(source, tmp_path / "new.csv", "0" * 64, repeats=2)
    assert source.read_bytes() == b"Name\noriginal\n"
    assert not (tmp_path / "new.csv").exists()


@pytest.mark.parametrize(
    "payload, header",
    [
        (b'Name,"Multi\nline"\r\nalice,first\r\nbob,last\r\n', ["Name", "Multi\nline"]),
        (b"Name,Details\nalice,first\nbob,last", ["Name", "Details"]),
    ],
)
def test_replay_preserves_record_boundaries(tmp_path, monkeypatch, payload, header):
    source = tmp_path / "base.csv"
    source.write_bytes(payload)
    monkeypatch.setattr(
        shutil, "disk_usage", lambda path: shutil._ntuple_diskusage(100 * 1024**3, 0, 100 * 1024**3)
    )
    target = tmp_path / "repeated.csv"
    result = replay(source, target, hashlib.sha256(payload).hexdigest(), repeats=3)
    with target.open(encoding="utf-8", newline="") as stream:
        assert list(csv.reader(stream)) == [header] + [["alice", "first"], ["bob", "last"]] * 3
    assert result["bytes"] == target.stat().st_size
    assert result["sha256"] == hashlib.sha256(target.read_bytes()).hexdigest()


def test_replay_checks_every_copy_against_the_published_source(tmp_path, monkeypatch):
    monkeypatch.setattr(
        shutil, "disk_usage", lambda path: shutil._ntuple_diskusage(100 * 1024**3, 0, 100 * 1024**3)
    )
    payload = b"Name\noriginal\n"
    source = tmp_path / "base.csv"
    source.write_bytes(payload)
    target = tmp_path / "repeated.csv"
    original_open = Path.open
    opens = 0

    def incoming(path, *args, **kwargs):
        nonlocal opens
        if path == source:
            opens += 1
            if opens >= 3:
                return io.BytesIO(b"Name\nmodified\n")
        return original_open(path, *args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(Path, "open", incoming)
        with pytest.raises(ValueError, match="SHA-256"):
            replay(source, target, hashlib.sha256(payload).hexdigest(), repeats=2)
    assert not target.exists()
    assert source.read_bytes() == payload


def test_failed_replay_qualification_records_the_failed_step(tmp_path, monkeypatch):
    from scripts import qualify_large_replay

    source = tmp_path / "source.csv"
    source.write_bytes(b"Name\nexample\n")
    monkeypatch.setattr(
        qualify_large_replay,
        "prepare",
        lambda *_args, **_kw: {
            "source": source,
            "bytes": source.stat().st_size,
            "rows": 1,
            "sha256": "fixture",
        },
    )

    def failed(*_args):
        raise ValueError("example stage failure")

    monkeypatch.setattr(qualify_large_replay, "replay", failed)
    report = tmp_path / "results.json"
    with pytest.raises(ValueError, match="example stage failure"):
        qualify_large_replay.qualify(tmp_path / "work", report)
    data = json.loads(report.read_text())
    assert data["status"] == "failed"
    assert data["checks"][0]["status"] == "failed"
    assert "replay_verified_existing_records" in data["checks"][0]["name"]
    assert "example stage failure" in data["checks"][0]["error"]


@pytest.mark.parametrize(
    "name", ["spec.json", "replayed-15GiB.csv", "replayed.timeline", "Fireblade-test-3GiB.csv"]
)
def test_replay_report_cannot_alias_a_planned_output(tmp_path, monkeypatch, name):
    from scripts import qualify_large_replay

    directory = tmp_path / "work"
    monkeypatch.setattr(
        qualify_large_replay,
        "prepare",
        lambda *_a, **_k: pytest.fail("reserved paths must be refused before acquisition"),
    )
    with pytest.raises(ValueError, match="reserved"):
        qualify_large_replay.qualify(directory, directory / name)
