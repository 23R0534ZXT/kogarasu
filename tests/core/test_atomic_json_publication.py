"""Receipt encoding stays parallel while replacement is exclusive."""

import errno
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from fireblade.core import collection


@pytest.mark.parametrize("format", [None, "fireblade-collection", "fireblade-session"])
def test_parallel_receipts_have_unique_closed_files_and_exclusive_publication(
    tmp_path, monkeypatch, format
):
    target = tmp_path / "collection.json"
    values = [
        {
            "receipt": marker,
            "files": [{"source": "preuve-\udcff", "row": row} for row in range(513)],
        }
        for marker in ("a", "b")
    ]
    if format is not None:
        for value in values:
            value["format"] = format
    encoded = threading.Barrier(2)
    encoding_threads = set()
    original_encode = json.JSONEncoder.encode
    original_dump = json.dump

    def encode(encoder, value):
        if isinstance(value, list):
            assert len(value) <= 512
            if len(value) == 512:
                encoding_threads.add(threading.get_ident())
                encoded.wait(timeout=3)
        return original_encode(encoder, value)

    def dump(value, stream, **options):
        encoding_threads.add(threading.get_ident())
        encoded.wait(timeout=3)
        return original_dump(value, stream, **options)

    monkeypatch.setattr(json.JSONEncoder, "encode", encode)
    monkeypatch.setattr(json, "dump", dump)
    original_temporary = collection.tempfile.NamedTemporaryFile
    streams = {}

    def temporary(*args, **kwargs):
        stream = original_temporary(*args, **kwargs)
        streams[stream.name] = stream
        return stream

    monkeypatch.setattr(collection.tempfile, "NamedTemporaryFile", temporary)
    original_replace = collection.os.replace
    publishing = threading.Lock()
    overlapping = threading.Event()
    publications = []

    def replace(source, destination):
        assert streams[str(source)].closed
        assert json.loads(source.read_text(encoding="utf-8")) in values
        if not publishing.acquire(blocking=False):
            overlapping.set()
            raise PermissionError(errno.EACCES, "Concurrent replacement refused", str(destination))
        try:
            publications.append(str(source))
            if len(publications) == 1:
                # Model the observed NTFS refusal while the other valid writer
                # is ready; a publication lock must keep it outside this call.
                overlapping.wait(timeout=1)
            return original_replace(source, destination)
        finally:
            publishing.release()

    monkeypatch.setattr(collection, "os", SimpleNamespace(replace=replace))
    with ThreadPoolExecutor(2) as executor:
        futures = [executor.submit(collection.atomic_json, target, value) for value in values]
        for future in futures:
            future.result()
    assert not overlapping.is_set()
    assert len(encoding_threads) == 2
    assert len(set(publications)) == len(streams) == 2
    assert json.loads(target.read_text(encoding="utf-8")) in values
    assert list(tmp_path.iterdir()) == [target]


def test_failed_receipt_replacement_is_reported_once_and_keeps_previous_json(tmp_path, monkeypatch):
    target = tmp_path / "collection.json"
    original = b'{"receipt":"original"}\n'
    target.write_bytes(original)
    calls = []

    def refused(source, destination):
        calls.append((source, destination))
        raise PermissionError(errno.EACCES, "Publication denied", str(destination))

    monkeypatch.setattr(collection, "os", SimpleNamespace(replace=refused))
    with pytest.raises(PermissionError, match="Publication denied"):
        collection.atomic_json(target, {"receipt": "new"})
    assert len(calls) == 1
    assert target.read_bytes() == original
    assert list(tmp_path.iterdir()) == [target]


def test_failed_receipt_encoding_keeps_previous_json_and_removes_its_temporary(tmp_path):
    target = tmp_path / "collection.json"
    original = b'{"receipt":"original"}\n'
    target.write_bytes(original)
    with pytest.raises(TypeError):
        collection.atomic_json(target, {"format": "fireblade-collection", "files": [object()]})
    assert target.read_bytes() == original
    assert list(tmp_path.iterdir()) == [target]
