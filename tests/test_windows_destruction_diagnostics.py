"""Windows certificate durability and private file-identity diagnostics."""

import errno
import importlib
import json
import os
import unicodedata
from pathlib import Path

import pytest
from pypdf import PdfReader

from fireblade.core import destruction, destruction_certificate


@pytest.fixture
def windows_flush_model(monkeypatch):
    opened = {}
    state = {"flushed": False, "refuse": False}
    real_open = Path.open
    real_fsync = os.fsync

    def open_file(path, *args, **kwargs):
        stream = real_open(path, *args, **kwargs)
        opened[stream.fileno()] = stream
        return stream

    def flush(descriptor):
        stream = opened.get(descriptor)
        if stream is not None and not stream.closed:
            if state["refuse"]:
                raise OSError(errno.EIO, "Fixture durable flush failed")
            if not stream.writable():
                raise OSError(errno.EBADF, "Windows refuses to flush a read-only handle")
            real_fsync(descriptor)
            state["flushed"] = True
            return
        real_fsync(descriptor)

    monkeypatch.setattr(Path, "open", open_file)
    monkeypatch.setattr(os, "fsync", flush)
    return state


def test_real_pdf_certificate_flushes_a_writable_handle_before_publication(
    qt_application, tmp_path, monkeypatch, windows_flush_model
):
    target = tmp_path / "certificate.pdf"
    target.write_bytes(b"previous certificate")
    real_replace = os.replace

    def replace(source, destination):
        if Path(destination) == target and not windows_flush_model["flushed"]:
            raise AssertionError("A certificate must be durably flushed before publication")
        return real_replace(source, destination)

    monkeypatch.setattr(os, "replace", replace)

    destruction_certificate.write(
        target, {"html": "<html><body>Certificate durability fixture</body></html>"}, pdf=True
    )

    text = unicodedata.normalize("NFKC", PdfReader(target).pages[0].extract_text())
    assert " ".join(text.split()) == "Certificate durability fixture"
    assert not list(tmp_path.glob("*.partial"))


def test_pdf_flush_failure_preserves_the_previous_certificate_and_removes_staging(
    qt_application, tmp_path, windows_flush_model
):
    target = tmp_path / "certificate.pdf"
    previous = b"previous certificate"
    target.write_bytes(previous)
    windows_flush_model["refuse"] = True

    with pytest.raises(OSError, match="Fixture durable flush failed"):
        destruction_certificate.write(
            target, {"html": "<html><body>Certificate durability fixture</body></html>"}, pdf=True
        )

    assert target.read_bytes() == previous
    assert not list(tmp_path.glob("*.partial"))


def test_identity_diagnostic_uses_private_fixtures_and_reports_named_stat_fields(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    diagnostic = importlib.import_module("scripts.windows.diagnose_destruction_identity")
    original_identity = destruction._identity

    diagnostic.main()

    report = json.loads(capsys.readouterr().out)
    assert report["scope"] == "private synthetic temporary fixtures"
    assert [stage["stage"] for stage in report["stages"]] == [
        "before_open",
        "proof_open",
        "writer_open",
        "after_write",
        "after_flush",
        "after_fsync",
        "writer_closed",
        "all_closed",
    ]
    expected_fields = {"st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns", "st_nlink"}
    for stage in report["stages"]:
        assert expected_fields <= stage["path_stat"].keys()
        assert expected_fields <= stage["path_lstat"].keys()
        assert stage["path_stat"]["st_size"] == 4096
        for observed in stage["handles"].values():
            assert expected_fields <= observed.keys()
            assert observed["st_size"] == 4096
    record = report["destruction"]["record"]
    assert record["method"] == "dod3" and len(record["files"]) == 1
    assert Path(record["files"][0]["path"]).is_relative_to(tmp_path)
    assert record["files"][0]["size"] == 4096
    assert record["status"] in {"complete", "partial"}
    calls = report["destruction"].get("identity_calls")
    assert calls, "Observe the identities consumed by the actual destruction guards"
    assert {"plan", "_planned_status", "_planned_stream"} <= {
        call["caller"]["function"] for call in calls
    }
    for call in calls:
        assert expected_fields <= call["fields"].keys()
        assert call["argument_roles"]
        assert isinstance(call["caller"]["line"], int)
        assert call["caller"]["source"]
        assert len(call["identity"]) == 6
    assert destruction._identity is original_identity
    assert list(tmp_path.iterdir()) == []


def test_identity_observer_delegates_and_restores_the_original_after_an_exception(tmp_path):
    diagnostic = importlib.import_module("scripts.windows.diagnose_destruction_identity")
    original_identity = destruction._identity
    path = tmp_path / "private.bin"
    path.write_bytes(b"data")
    status = path.stat()
    expected = original_identity(status)
    calls = []

    with pytest.raises(RuntimeError, match="Fixture interruption"):
        with diagnostic.observe_identity(calls):
            assert destruction._identity(status) == expected
            raise RuntimeError("Fixture interruption")

    assert destruction._identity is original_identity
    assert calls[0]["fields"]["st_size"] == 4
    assert "status" in calls[0]["argument_roles"]
    assert calls[0]["identity"] == expected
