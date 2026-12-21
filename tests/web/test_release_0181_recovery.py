"""Release-review regressions for preserving verified recovery outputs on stop."""

import threading
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from _host_requirements import requires_posix_host_store

from fireblade.core import recovery as engine
from fireblade.core.case_package import export_package, import_package
from fireblade.core.errors import cancellation_scope
from fireblade.core.investigations import InvestigationLibrary
from fireblade.web import recovery
from fireblade.web.service import Library


@requires_posix_host_store
def test_stop_during_publication_retains_already_verified_output(tmp_path, monkeypatch):
    library = Library(tmp_path / "cases")
    identifier = library.create_case("Recovery publication stop")["id"]
    source = tmp_path / "disk.raw"
    first = b"%PDF-1.7\nfirst document\n%%EOF"
    source.write_bytes(first + b"%PDF-1.7\nsecond document\n%%EOF")
    event = threading.Event()
    verified = recovery.verified_file

    @contextmanager
    def stop_after_published_file(folder, entry, **kwargs):
        with verified(folder, entry, **kwargs) as stream:
            yield stream
        if not folder.name.endswith(".tmp"):
            event.set()

    monkeypatch.setattr(recovery, "verified_file", stop_after_published_file)
    try:
        with cancellation_scope(event):
            result = recovery.execute(
                library,
                identifier,
                {"source": str(source), "operation": "carve", "formats": ["pdf"]},
            )
        assert result["status"] == "cancelled"
        assert result["total_files"] == 1
        record = recovery.current_record(library, identifier, result["id"])
        entry = record["files"][0]
        folder = recovery.run_folder(library, identifier, result["id"])
        with verified(folder, entry) as stream:
            assert stream.read() == first
    finally:
        library.close()


@requires_posix_host_store
@pytest.mark.parametrize("stop", ["cancel", "limit"])
def test_source_change_after_verified_output_retracts_even_when_stopped(
    tmp_path, monkeypatch, stop
):
    library = Library(tmp_path / "cases")
    identifier = library.create_case("Source changed during stopped publication")["id"]
    source = tmp_path / "disk.raw"
    source.write_bytes(b"%PDF-1.7\none\n%%EOF%PDF-1.7\ntwo\n%%EOF")
    event = threading.Event()
    instant = [0.0]
    clock = SimpleNamespace(monotonic=lambda: instant[0])
    monkeypatch.setattr(engine, "time", clock)
    monkeypatch.setattr(recovery, "time", clock)
    verified = recovery.verified_file

    @contextmanager
    def change_after_published_file(folder, entry, **kwargs):
        with verified(folder, entry, **kwargs) as stream:
            yield stream
        if not folder.name.endswith(".tmp"):
            source.write_bytes(b"changed image")
            if stop == "cancel":
                event.set()
            else:
                instant[0] = recovery.MAX_PUBLICATION_SECONDS + 1

    monkeypatch.setattr(recovery, "verified_file", change_after_published_file)
    try:
        with cancellation_scope(event), pytest.raises(ValueError, match="source image changed"):
            recovery.execute(
                library,
                identifier,
                {"source": str(source), "operation": "carve", "formats": ["pdf"]},
            )
        runs = list(recovery.root(library, identifier).iterdir())
        assert len(runs) == 1
        receipt = recovery.read_record(runs[0])
        assert receipt["status"] == "failed"
        assert receipt["files"] == []
        assert [path.name for path in runs[0].iterdir()] == ["manifest.json"]
    finally:
        library.close()


@requires_posix_host_store
def test_deleted_options_do_not_require_a_carving_format(tmp_path):
    source = tmp_path / "disk.raw"
    source.write_bytes(b"acquired image")
    selected = recovery.options({"source": str(source), "operation": "deleted", "formats": []})
    assert selected["operation"] == "deleted"


@requires_posix_host_store
def test_carving_still_rejects_an_explicit_empty_format_selection(tmp_path):
    source = tmp_path / "disk.raw"
    source.write_bytes(b"acquired image")
    with pytest.raises(ValueError, match="one or more supported carving signatures"):
        recovery.options({"source": str(source), "operation": "carve", "formats": []})


@requires_posix_host_store
def test_publication_deadline_discards_unverified_copy_and_keeps_verified_prefix(
    tmp_path, monkeypatch
):
    library = Library(tmp_path / "cases")
    identifier = library.create_case("Recovery deadline during copy")["id"]
    source = tmp_path / "disk.raw"
    expected = b"%PDF-1.7\ncompleted first\n%%EOF"
    source.write_bytes(expected + b"%PDF-1.7\nnot yet copied\n%%EOF")
    instant = [0.0]
    clock = SimpleNamespace(monotonic=lambda: instant[0])
    monkeypatch.setattr(engine, "time", clock)
    monkeypatch.setattr(recovery, "time", clock)
    verified = recovery.verified_file

    class ExpireOnRead:
        def __init__(self, stream):
            self.stream = stream

        def read(self, size):
            block = self.stream.read(size)
            instant[0] = recovery.MAX_PUBLICATION_SECONDS + 1
            return block

    @contextmanager
    def expire_second_copy(folder, entry, **kwargs):
        with verified(folder, entry, **kwargs) as stream:
            yield (
                ExpireOnRead(stream)
                if folder.name.endswith(".tmp") and entry["offset"] == len(expected)
                else stream
            )

    monkeypatch.setattr(recovery, "verified_file", expire_second_copy)
    try:
        result = recovery.execute(
            library,
            identifier,
            {"source": str(source), "operation": "carve", "formats": ["pdf"]},
        )
        assert result["status"] == "limited"
        assert result["total_files"] == 1
        record = recovery.current_record(library, identifier, result["id"])
        folder = recovery.run_folder(library, identifier, result["id"])
        entry = record["files"][0]
        assert {path.name for path in folder.iterdir()} == {"manifest.json", entry["path"]}
        with verified(folder, entry) as stream:
            assert stream.read() == expected
    finally:
        library.close()


@requires_posix_host_store
def test_verified_cancelled_prefix_remains_portable_after_source_disappears(tmp_path, monkeypatch):
    library = Library(tmp_path / "cases")
    identifier = library.create_case("Portable stopped recovery")["id"]
    source = tmp_path / "disk.raw"
    expected = b"%PDF-1.7\nportable verified prefix\n%%EOF"
    source.write_bytes(expected + b"%PDF-1.7\nsecond\n%%EOF")
    event = threading.Event()
    verified = recovery.verified_file

    @contextmanager
    def stop_after_published_file(folder, entry, **kwargs):
        with verified(folder, entry, **kwargs) as stream:
            yield stream
        if not folder.name.endswith(".tmp"):
            event.set()

    monkeypatch.setattr(recovery, "verified_file", stop_after_published_file)
    try:
        with cancellation_scope(event):
            result = recovery.execute(
                library,
                identifier,
                {"source": str(source), "operation": "carve", "formats": ["pdf"]},
            )
        assert result["status"] == "cancelled"
        assert result["total_files"] == 1
        source.unlink()
        archive = tmp_path / "stopped.fireblade-case"
        export_package(
            library.library,
            library.library.read(identifier),
            [],
            -1,
            archive,
            include_case_files=True,
        )
        target = InvestigationLibrary(tmp_path / "restored")
        restored = import_package(target, archive)["case"]
        folder = target.folder(restored["id"]) / "recovery" / result["id"]
        receipt = recovery.read_record(folder)
        assert receipt["status"] == "cancelled"
        assert receipt["source"]["path"] == str(source)
        assert len(receipt["source"]["segments"]) == 1
        assert len(receipt["files"]) == 1
        with verified(folder, receipt["files"][0]) as stream:
            assert stream.read() == expected
    finally:
        library.close()


@requires_posix_host_store
def test_time_limited_scan_retains_completed_output(tmp_path, monkeypatch):
    library = Library(tmp_path / "cases")
    identifier = library.create_case("Recovery scan timeout")["id"]
    source = tmp_path / "disk.raw"
    expected = b"%PDF-1.7\ncompleted before timeout\n%%EOF"
    source.write_bytes(expected + b"scan still in progress")
    instant = [0.0]
    clock = SimpleNamespace(monotonic=lambda: instant[0])
    monkeypatch.setattr(engine, "time", clock)
    monkeypatch.setattr(recovery, "time", clock)

    def expire_after_completed_file(message, **_kwargs):
        if message.startswith("Carved candidate"):
            instant[0] = engine.MAX_RUN_SECONDS + 1

    try:
        result = recovery.execute(
            library,
            identifier,
            {"source": str(source), "operation": "carve", "formats": ["pdf"]},
            progress=expire_after_completed_file,
        )
        assert result["status"] == "limited"
        assert result["total_files"] == 1
        record = recovery.current_record(library, identifier, result["id"])
        entry = record["files"][0]
        folder = recovery.run_folder(library, identifier, result["id"])
        with recovery.verified_file(folder, entry) as stream:
            assert stream.read() == expected
    finally:
        library.close()
