"""Reader archives are verified before installation or reuse from the build cache."""

import hashlib
import io
import json
import urllib.error
import zipfile

import pytest

from scripts import fetch_readers


def pin(data):
    return {
        "url": "https://upstream.example/reader.zip",
        "bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    }


class Stalled(io.BytesIO):
    def read(self, size):
        raise TimeoutError("The read operation timed out")


def requests(monkeypatch, *replies):
    calls = []

    def open_(url, *, timeout):
        calls.append((url.full_url, timeout))
        reply = replies[len(calls) - 1]
        if isinstance(reply, BaseException):
            raise reply
        return reply

    monkeypatch.setattr(fetch_readers.urllib.request, "urlopen", open_)
    monkeypatch.setattr("time.sleep", lambda _: None)
    return calls


@pytest.mark.parametrize("first", ["timeout", "truncated", "busy"])
def test_a_transient_reader_transfer_restarts_and_verifies_the_complete_archive(monkeypatch, first):
    data = b"pinned reader bytes"
    entry = pin(data)
    failed = {
        "timeout": Stalled(),
        "truncated": io.BytesIO(data[:4]),
        "busy": urllib.error.HTTPError(entry["url"], 503, "busy", {}, None),
    }
    calls = requests(monkeypatch, failed[first], io.BytesIO(data))
    assert fetch_readers.fetch(entry, timeout=7) == data
    assert calls == [(entry["url"], 7)] * 2


def test_repeated_stalls_finish_with_an_identifiable_input_and_no_partial_cache(
    tmp_path, monkeypatch
):
    entry = pin(b"reader")
    monkeypatch.setenv("KOGARASU_READER_CACHE", str(tmp_path))
    calls = requests(monkeypatch, Stalled(), Stalled(), Stalled())
    with pytest.raises(OSError, match="reader.zip"):
        fetch_readers.fetch(entry)
    assert len(calls) == 3 and not list(tmp_path.iterdir())


def test_cache_contents_are_verified_and_corrupt_entries_are_replaced_atomically(
    tmp_path, monkeypatch
):
    data = b"pinned reader"
    entry = pin(data)
    monkeypatch.setenv("KOGARASU_READER_CACHE", str(tmp_path))
    calls = requests(monkeypatch, io.BytesIO(data), io.BytesIO(data))
    assert fetch_readers.fetch(entry) == fetch_readers.fetch(entry) == data
    assert len(calls) == 1
    (cache,) = tmp_path.iterdir()
    cache.write_bytes(b"X" * len(data))
    assert fetch_readers.fetch(entry) == data
    assert cache.read_bytes() == data and len(calls) == 2


def test_wrong_complete_archive_is_refused_without_retry_or_cache(tmp_path, monkeypatch):
    monkeypatch.setenv("KOGARASU_READER_CACHE", str(tmp_path))
    calls = requests(monkeypatch, io.BytesIO(b"wrong"))
    with pytest.raises(ValueError, match="differs"):
        fetch_readers.fetch(pin(b"right"))
    assert len(calls) == 1 and not list(tmp_path.iterdir())


def test_missing_upstream_is_reported_without_marking_any_archive_as_verified(
    monkeypatch, tmp_path
):
    entry = pin(b"absent")
    monkeypatch.setenv("KOGARASU_READER_CACHE", str(tmp_path))
    calls = requests(monkeypatch, urllib.error.HTTPError(entry["url"], 404, "absent", {}, None))
    with pytest.raises(urllib.error.HTTPError) as failure:
        fetch_readers.fetch(entry)
    assert failure.value.code == 404 and len(calls) == 1 and not list(tmp_path.iterdir())


def test_legacy_cli_installs_a_verified_managed_reader_and_batch_without_native_detectors(
    tmp_path, monkeypatch
):
    monkeypatch.delenv("KOGARASU_READER_CACHE", raising=False)
    managed = tmp_path / "Managed.zip"
    with zipfile.ZipFile(managed, "w") as archive:
        archive.writestr("build/Managed.dll", b"reader" * 200)
    batch = tmp_path / "Kroll_Batch.reb"
    batch.write_bytes(b"fixture batch")
    manifest = tmp_path / "toolchain.json"
    manifest.write_text(
        json.dumps(
            {
                "linux_distribution": {
                    name: {**pin(path.read_bytes()), "url": path.as_uri()}
                    for name, path in (("Managed", managed), ("Kroll_Batch.reb", batch))
                }
            }
        )
    )
    dest = tmp_path / "pack"
    assert (
        fetch_readers.main(["--tools", "Managed", "--manifest", str(manifest), "--dest", str(dest)])
        == 0
    )
    assert (dest / "Managed" / "Managed.dll").read_bytes() == b"reader" * 200
    assert (dest / "RECmd" / "BatchExamples" / "Kroll_Batch.reb").read_bytes() == batch.read_bytes()
    assert (dest / "manifest.json").read_bytes() == manifest.read_bytes()
    assert not (dest / "Chainsaw").exists() and not (dest / "Hayabusa").exists()
