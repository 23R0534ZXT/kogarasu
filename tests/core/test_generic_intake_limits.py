import json
import sqlite3
from pathlib import Path

import lz4.block
import pytest

from fireblade.core import generic_files


def test_compressed_firefox_json_checks_expanded_size_before_parsing(tmp_path, monkeypatch):
    raw = json.dumps({"source": "synthetic browser profile"}).encode()
    file = tmp_path / "session.jsonlz4"
    file.write_bytes(b"mozLz40\0" + lz4.block.compress(raw))
    out = tmp_path / "out"
    out.mkdir()
    monkeypatch.setattr(generic_files, "JSON_BYTES", len(raw) - 1, raising=False)
    with pytest.raises(ValueError, match="JSON.*limit"):
        generic_files.parse(file, out)
    assert not list(out.iterdir())
    monkeypatch.setattr(generic_files, "JSON_BYTES", len(raw))
    assert generic_files.parse(file, out)["outputs"][0]["rows"] == 1


def test_large_json_is_reported_without_consuming_the_whole_file(tmp_path, monkeypatch):
    file = tmp_path / "small.json"
    file.write_text('{"value":"sample"}')
    out = tmp_path / "out"
    out.mkdir()
    monkeypatch.setattr(generic_files, "JSON_BYTES", 10, raising=False)
    with pytest.raises(ValueError, match="JSON.*limit"):
        generic_files.parse(file, out)
    assert not list(out.iterdir())


def test_sqlite_table_labels_are_independent_of_host_paths(tmp_path):
    file = tmp_path / "collection.db"
    with sqlite3.connect(file) as db:
        db.execute('create table "Sales/Europe"(item text)')
        db.execute('insert into "Sales/Europe" values (?)', ("sample",))
    out = tmp_path / "out"
    out.mkdir()
    [table] = generic_files.parse(file, out)["outputs"]
    assert table["table"] == "Sales/Europe"
    assert Path(table["csv"]).parent == out
    assert "sample" in Path(table["csv"]).read_text()
