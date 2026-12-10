import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from fireblade.core import generic_files
from fireblade.core.collection import Collection
from fireblade.core.settings import Settings


@pytest.fixture
def reader(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    collection = Collection(
        root, tmp_path / "work", SimpleNamespace(root=root), settings=Settings(threads=1)
    )
    collection.read_everything = True
    collection.prepare_output()
    (collection.output / "results").mkdir()
    (collection.output / "analyses").mkdir()
    return collection, root


@pytest.mark.parametrize(
    ("name", "data"),
    [("small.md", b"first\nsecond\n"), ("small.json", b'[{"a":1},{"a":2}]')],
)
def test_small_generic_source_uses_one_snapshot_and_an_independent_final_read(
    reader, monkeypatch, name, data
):
    collection, root = reader
    source = root / name
    source.write_bytes(data)
    count = 0
    original = Path.open

    def observe(path, *args, **kwargs):
        nonlocal count
        if path == source:
            count += 1
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", observe)
    entry = {"path": str(source)}
    [doc] = collection._parse_entry(source, entry)
    assert entry["status"] == "complete"
    assert entry["sha256"] == hashlib.sha256(data).hexdigest()
    assert doc["verification"] == {"rows": 2, "expected": 2, "status": "ok"}
    assert count == 2


def test_generic_source_changed_after_read_retires_output(reader, monkeypatch):
    collection, root = reader
    source = root / "small.md"
    source.write_bytes(b"first\n")
    original = generic_files.parse

    def change(*args, **kwargs):
        result = original(*args, **kwargs)
        source.write_bytes(b"other\n")
        return result

    monkeypatch.setattr(generic_files, "parse", change)
    entry = {"path": str(source)}
    assert collection._parse_entry(source, entry) == []
    assert entry["status"] == "error"
    assert not list((collection.output / "analyses").glob("*.timeline"))
