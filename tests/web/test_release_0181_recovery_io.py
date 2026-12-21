"""A later write failure must not discard an earlier verified recovery copy."""

import errno
from pathlib import Path

import pytest
from _host_requirements import requires_posix_host_store

from fireblade.web import recovery
from fireblade.web.service import Library


@requires_posix_host_store
@pytest.mark.parametrize("error_number", [errno.ENOSPC, errno.EIO])
@pytest.mark.parametrize("source_changed", [False, True])
def test_publication_write_error_preserves_verified_prefix_only_if_source_unchanged(
    tmp_path, monkeypatch, error_number, source_changed
):
    library = Library(tmp_path / "cases")
    identifier = library.create_case("Recovery write failure")["id"]
    source = tmp_path / "disk.raw"
    first = b"%PDF-1.7\nfirst fully verified file\n%%EOF"
    acquired = first + b"%PDF-1.7\nsecond candidate\n%%EOF"
    source.write_bytes(acquired)
    native_open = Path.open
    copies = []

    class FailedWriter:
        def __init__(self, stream):
            self.stream = stream

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            self.stream.close()

        def write(self, block):
            self.stream.write(block[:2])
            if source_changed:
                source.write_bytes(acquired[:-1] + b"!")
            raise OSError(error_number, "Second recovery copy could not be completed")

    def open_with_failed_second_write(path, mode="r", *args, **kwargs):
        stream = native_open(path, mode, *args, **kwargs)
        if mode == "xb" and path.suffix == ".pdf" and not path.parent.name.endswith(".tmp"):
            copies.append(path)
            if len(copies) == 2:
                return FailedWriter(stream)
        return stream

    try:
        monkeypatch.setattr(Path, "open", open_with_failed_second_write)
        with pytest.raises(ValueError if source_changed else OSError):
            recovery.execute(
                library,
                identifier,
                {"source": str(source), "operation": "carve", "formats": ["pdf"]},
            )
        assert len(copies) == 2
        folder = copies[0].parent
        record = recovery.read_record(folder)
        assert record["status"] == "failed"
        assert len(record["files"]) == (0 if source_changed else 1)
        assert not copies[1].exists(), "An incomplete durable copy must be removed"
        if source_changed:
            assert not copies[0].exists()
        else:
            assert source.read_bytes() == acquired
            with recovery.verified_file(folder, record["files"][0]) as stream:
                assert stream.read() == first
            assert recovery.catalogue(library, identifier)["runs"][0]["total_files"] == 1
    finally:
        library.close()
