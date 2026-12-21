"""Exercise the native Windows 3.12 path/fd timestamp distinction on real files."""

import hashlib
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from fireblade.core import destruction


@pytest.fixture
def windows_file(tmp_path, monkeypatch):
    path = tmp_path / "private.bin"
    payload = bytes(range(256)) * 16
    path.write_bytes(payload)
    state = {"birth": 1_797_873_256_261_631_800}
    real_stat = Path.stat
    real_fstat = os.fstat
    original = real_stat(path)

    def windows_stat(info, *, handle=False):
        values = {name: getattr(info, name) for name in dir(info) if name.startswith("st_")}
        values["st_birthtime_ns"] = state["birth"]
        # Observed on native Python 3.12: the path's deprecated ctime is birth,
        # while os.open/os.fdopen's proof-handle ctime differs and equals mtime.
        values["st_ctime_ns"] = info.st_mtime_ns if handle else state["birth"]
        return SimpleNamespace(**values)

    def path_stat(given, *args, **kwargs):
        observed = real_stat(given, *args, **kwargs)
        return windows_stat(observed) if given == path else observed

    def path_lstat(given):
        observed = real_stat(given, follow_symlinks=False)
        return windows_stat(observed) if given == path else observed

    def handle_stat(descriptor):
        observed = real_fstat(descriptor)
        if (observed.st_dev, observed.st_ino) == (original.st_dev, original.st_ino):
            return windows_stat(observed, handle=True)
        return observed

    # Only metadata semantics differ. All opens, writes, hashes, flushes, links,
    # and deletion operate on the real private file through the host OS.
    monkeypatch.setattr(Path, "stat", path_stat)
    monkeypatch.setattr(Path, "lstat", path_lstat)
    monkeypatch.setattr(
        destruction, "os", SimpleNamespace(**(vars(os) | {"name": "nt", "fstat": handle_stat}))
    )
    return path, payload, state


@pytest.mark.parametrize("method,passes", [("dod3", 3), ("dod7", 7)])
def test_real_overwrite_accepts_matching_windows_birthtime_across_path_and_handle(
    windows_file, method, passes
):
    path, payload, _state = windows_file
    entries = destruction.plan([path], path.parent)

    record = destruction.destroy(entries, method)

    assert record["status"] == "complete", record["files"]
    [item] = record["files"]
    assert item["passes_done"] == passes and item["verified"] and item["deleted"]
    assert item["sha256_before"] == hashlib.sha256(payload).hexdigest()
    assert len(item["sha256_after"]) == 64
    assert not path.exists()


def test_windows_birthtime_identity_still_refuses_same_size_content_tampering(windows_file):
    path, payload, _state = windows_file
    before = path.stat()
    entries = destruction.plan([path], path.parent)
    changed = b"x" * len(payload)
    path.write_bytes(changed)
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))

    record = destruction.destroy(entries, "dod3")

    assert record["status"] == "partial"
    assert "fingerprint changed" in record["files"][0]["error"]
    assert not record["files"][0]["deleted"] and path.read_bytes() == changed


def test_windows_birthtime_change_after_planning_is_refused(windows_file):
    path, payload, state = windows_file
    entries = destruction.plan([path], path.parent)
    state["birth"] += 100

    record = destruction.destroy(entries, "dod3")

    assert record["status"] == "partial"
    assert "changed after the destruction plan" in record["files"][0]["error"]
    assert path.read_bytes() == payload


@pytest.mark.parametrize(
    "field", ["st_dev", "st_ino", "st_size", "st_mtime_ns", "st_birthtime_ns", "st_nlink"]
)
def test_windows_identity_retains_every_stable_file_and_timestamp_guard(monkeypatch, field):
    values = dict(
        st_dev=17,
        st_ino=31,
        st_size=4096,
        st_mtime_ns=200,
        st_ctime_ns=100,
        st_birthtime_ns=100,
        st_nlink=1,
    )
    changed = values | {field: values[field] + 1}
    monkeypatch.setattr(destruction, "os", SimpleNamespace(name="nt"))

    assert destruction._identity(SimpleNamespace(**values)) != destruction._identity(
        SimpleNamespace(**changed)
    )


@pytest.mark.parametrize("birth", [{}, {"st_birthtime_ns": None}])
def test_missing_windows_birthtime_falls_back_to_the_full_ctime_guard(monkeypatch, birth):
    values = (
        dict(st_dev=17, st_ino=31, st_size=4096, st_mtime_ns=200, st_ctime_ns=100, st_nlink=1)
        | birth
    )
    monkeypatch.setattr(destruction, "os", SimpleNamespace(name="nt"))

    assert destruction._identity(SimpleNamespace(**values)) != destruction._identity(
        SimpleNamespace(**(values | {"st_ctime_ns": 101}))
    )


def test_posix_metadata_change_is_detected_even_when_birthtime_is_available(monkeypatch):
    values = dict(
        st_dev=17,
        st_ino=31,
        st_size=4096,
        st_mtime_ns=200,
        st_ctime_ns=100,
        st_birthtime_ns=50,
        st_nlink=1,
    )
    monkeypatch.setattr(destruction, "os", SimpleNamespace(name="posix"))

    assert destruction._identity(SimpleNamespace(**values)) != destruction._identity(
        SimpleNamespace(**(values | {"st_ctime_ns": 101}))
    )
