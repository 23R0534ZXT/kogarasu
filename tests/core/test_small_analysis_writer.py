from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import duckdb
import pytest

from fireblade.core import collection as collections
from fireblade.core.collection import Collection
from fireblade.core.engine import Case
from fireblade.core.errors import OperationCancelled
from fireblade.core.settings import Settings
from fireblade.core.small_grid_cache import read_rows


@pytest.fixture
def small_import(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    csv = source / "output.csv"
    csv.write_bytes(b'Name,Value\r\n"quoted, text",001\r\nduplicate,\r\n')
    settings = Settings(threads=1, memory_mb=256)
    collection = Collection(
        source, tmp_path / "work", SimpleNamespace(root=tmp_path), settings=settings
    )
    return collection, csv


def test_small_generated_grid_is_closed_before_publication(small_import, monkeypatch):
    collection, csv = small_import
    connections = []
    real = duckdb.connect

    def observe(*args, **kwargs):
        connections.append(args[0])
        return real(*args, **kwargs)

    monkeypatch.setattr(duckdb, "connect", observe)
    committed = []

    def prepare(case, doc):
        assert case.path.is_file()
        assert case.path.parent.name.endswith(".tmp")
        assert not Path(doc["path"]).exists()
        assert case.db.execute("SELECT current_setting('enable_external_access')").fetchone() == (
            False,
        )

    def publish(doc):
        assert len(connections) == 1
        path = Path(doc["path"])
        assert path.stat().st_size < 512 * 1024
        assert not Path(str(path) + ".wal").exists()
        with closing(Case(path, read_only=True)) as reopened:
            assert reopened.db.execute("SELECT * FROM events ORDER BY __row_id").fetchall() == [
                (1, "quoted, text", "001"),
                (2, "duplicate", None),
            ]
        committed.append(doc)

    collection.prepare_analysis = prepare
    collection.analysis_committed = publish
    path = collection._import_once(csv, "reader", None, True, collection.settings)
    assert [doc["path"] for doc in committed] == [path]
    assert committed == collection.report["documents"]
    assert committed[0]["verification"] == {"rows": 2, "expected": 2, "status": "ok"}
    assert read_rows(collection, committed[0]) is not None


@pytest.mark.parametrize("interrupt", [False, True])
def test_small_writer_cleans_up_unpublished_output(small_import, interrupt):
    collection, csv = small_import

    def prepare(case, doc):
        if interrupt:
            raise OperationCancelled()
        raise OSError("failure preparing a grid")

    collection.prepare_analysis = prepare
    with pytest.raises(OperationCancelled if interrupt else OSError):
        collection._import_once(csv, "reader", None, True, collection.settings)
    assert not list((collection.output / "analyses").iterdir())
    assert not collection.report["documents"]


def test_medium_reader_output_is_published_from_one_private_writer(small_import, monkeypatch):
    collection, csv = small_import
    csv.write_bytes(b"Name,Value\r\n" + b'"quoted, text",001\r\n' * 3000)
    assert 32 * 1024 < csv.stat().st_size <= 256 * 1024
    connections = []
    real = duckdb.connect

    def observe(*args, **kwargs):
        connections.append(Path(args[0]))
        return real(*args, **kwargs)

    monkeypatch.setattr(duckdb, "connect", observe)
    document = collection._import_once(csv, "reader", None, False, collection.settings)
    path = Path(document["path"])
    assert document["verification"] == {"rows": 3000, "expected": 3000, "status": "ok"}
    assert len(connections) == 1 and connections[0] != path
    assert not connections[0].exists()
    with closing(Case(path, read_only=True)) as reopened:
        assert reopened.rows_by_ids([1, 3000]) == {
            1: (1, "quoted, text", "001"),
            3000: (3000, "quoted, text", "001"),
        }


@pytest.mark.parametrize("kind", ["reader", "native"])
def test_existing_analysis_is_never_opened_or_replaced(small_import, monkeypatch, kind):
    collection, csv = small_import
    name = "a" * 32
    path = collection.output / "analyses" / (name + ".timeline")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"existing evidence")
    monkeypatch.setattr(collections.uuid, "uuid4", lambda: SimpleNamespace(hex=name))
    with pytest.raises(FileExistsError):
        collection._import_once(csv, kind, None, True, collection.settings)
    assert path.read_bytes() == b"existing evidence"
    assert len(list(path.parent.iterdir())) == 1
    assert not collection.report["documents"]


def test_competing_publication_preserves_the_existing_file(small_import):
    collection, csv = small_import

    def competing(_case, document):
        Path(document["path"]).write_bytes(b"other writer")

    collection.prepare_analysis = competing
    with pytest.raises(FileExistsError):
        collection._import_once(csv, "reader", None, True, collection.settings)
    [original] = list((collection.output / "analyses").iterdir())
    assert original.read_bytes() == b"other writer"
    assert not collection.report["documents"]


def test_source_change_after_reader_pass_leaves_no_analysis(small_import):
    collection, csv = small_import

    def progress(message):
        if message.startswith("Vérification de l’intégrité"):
            csv.write_bytes(csv.read_bytes().replace(b"001", b"002"))

    collection.emit_text = progress
    with pytest.raises(ValueError, match="changé"):
        collection._import_once(csv, "reader", None, True, collection.settings)
    assert not list((collection.output / "analyses").iterdir())
    assert not collection.report["documents"]


def test_volume_without_exclusive_publish_uses_checked_writer(small_import, monkeypatch):
    from fireblade.core import analysis_storage

    collection, csv = small_import
    monkeypatch.setattr(analysis_storage, "supports_small_database", lambda directory: False)
    opened = []
    checked = analysis_storage.connect_analysis

    def open_checked(path, **options):
        opened.append(path)
        return checked(path, **options)

    monkeypatch.setattr(analysis_storage, "connect_analysis", open_checked)
    document = collection._import_once(csv, "reader", None, False, collection.settings)
    assert opened == [Path(document["path"])]
    assert document["verification"] == {"rows": 2, "expected": 2, "status": "ok"}
