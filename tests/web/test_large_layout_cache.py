"""Layout switching must reuse verified grids without retaining deleted annotations."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from fireblade.core import collection_annotations, collection_organization
from fireblade.core.collection import Collection, ToolPack
from fireblade.core.investigations import InvestigationLibrary
from fireblade.web.service import Library


def test_failed_layout_keeps_committed_grids_and_initial_import_explains_fallback(
    tmp_path, monkeypatch
):
    import duckdb

    from fireblade.core import sparse_union
    from fireblade.web.service import ServiceError

    source = tmp_path / "source"
    source.mkdir()
    for name in ("evtx-a", "evtx-b"):
        (source / f"{name}.csv").write_text(f"ID\n{name}\n")
    root = tmp_path / "cases"
    library = Library(root)
    identifier = InvestigationLibrary(root).create("Memory limited layouts", "", "windows")["id"]

    def too_large(*args, **kwargs):
        raise duckdb.OutOfMemoryException("out of memory")

    try:
        with monkeypatch.context() as limited:
            limited.setattr(collection_organization, "_build_dense_grid", too_large)
            limited.setattr(sparse_union, "build_sparse_grid", too_large)
            result = library.import_source(identifier, source, organization="artifacts")
            assert result["status"] == "complete_with_warnings"
            assert "original grids" in result["notice"]
            assert library.case(identifier)["layout"] == "files"

        library.reorganize(identifier, "artifacts")
        previous = _paths(library, identifier)
        assert len(previous) == 1
        library.bookmark(identifier, 0, 2, "retained")
        with monkeypatch.context() as limited:
            limited.setattr(collection_organization, "_build_dense_grid", too_large)
            limited.setattr(sparse_union, "build_sparse_grid", too_large)
            with pytest.raises(ServiceError, match="memory"):
                library.reorganize(identifier, "combined")
        assert _paths(library, identifier) == previous
        assert library.case(identifier)["layout"] == "artifacts"
        assert library.rows(identifier, 0)["row_bookmarks"] == {"2": "retained"}
    finally:
        library.close()


@pytest.fixture
def imported(tmp_path):
    root = tmp_path / "cases"
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    (evidence / "evtx.csv").write_text("Timestamp,Event\n2026-01-01,1\n2026-01-02,2\n")
    (evidence / "prefetch.csv").write_text("Name,RunCount\napp.exe,4\n")
    identifier = InvestigationLibrary(root).create("Large layouts", "", "windows")["id"]
    library = Library(root)
    try:
        library.import_source(identifier, evidence, organization="files")
        yield library, identifier
    finally:
        library.close()


def _paths(library, identifier):
    return {entry["recorded_path"] for entry in library.case(identifier)["analyses"]}


@pytest.mark.parametrize("compact", [False, True])
def test_initial_families_feed_the_first_global_after_restart(tmp_path, monkeypatch, compact):
    root = tmp_path / "cases"
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    (evidence / "evtx-a.csv").write_text("TimeCreated,Value\n2026-01-01,a\n2026-01-02,b\n")
    (evidence / "evtx-b.csv").write_text("Other,Value\n003,c\n")
    if compact:
        monkeypatch.setattr(collection_organization, "MAX_COLUMNS", 1)
    identifier = InvestigationLibrary(root).create("Restarted families", "", "windows")["id"]
    library = Library(root)
    try:
        library.import_source(identifier, evidence, organization="artifacts")
        artifact_grids = library.case(identifier)["analyses"]
        assert sum(entry["source_info"]["rows"] for entry in artifact_grids) == 3
    finally:
        library.close()
    library = Library(root)
    try:
        library.reorganize(identifier, "combined")
        (folder,) = (library.library.folder(identifier) / "collections").iterdir()
        report = json.loads((folder / "collection.json").read_bytes())
        (merged,) = report["documents"]
        assert merged["verification"]["projected_from_families"] == {
            "families": len(artifact_grids),
            "sources": 2,
            "rows": 3,
        }
        assert library.rows(identifier, 0)["total"] == 3
    finally:
        library.close()


def test_per_file_layout_has_no_merged_cache_to_validate(imported, monkeypatch):
    from fireblade.web import layout_cache

    library, identifier = imported
    original = layout_cache._input_key
    organizations = []

    def measured(collection, raw):
        organizations.append(collection.report["organization"])
        return original(collection, raw)

    monkeypatch.setattr(layout_cache, "_input_key", measured)
    library.reorganize(identifier, "files")
    assert organizations == []
    library.reorganize(identifier, "artifacts")
    organizations.clear()
    assert library.reorganize(identifier, "files")["grids"] == 2
    assert organizations == ["artifacts"]


def test_large_receipts_cache_only_the_retained_tree(tmp_path, monkeypatch):
    from fireblade.web import service

    monkeypatch.setattr(service, "TREE_CACHE_BYTES", 4096)
    path = tmp_path / "import"
    path.mkdir()
    root = tmp_path / "cases"
    library = Library(root)
    receipt = {
        "organization": "files",
        "files": [],
        "documents": [],
        "source": "host",
        "unrelated": "x" * 10000,
    }
    try:
        (path / "collection.json").write_text(json.dumps(receipt))
        first = library._collection_tree_info(path)
        assert library._collection_tree_info(path) is first
        assert 0 < library._collection_tree_bytes <= 4096
        receipt["source"] = "different host"
        (path / "collection.json").write_text(json.dumps(receipt))
        changed = library._collection_tree_info(path)
        assert changed is not first and changed["name"] == "different host"
        receipt["source"] = "x" * 8192
        (path / "collection.json").write_text(json.dumps(receipt))
        assert library._collection_tree_info(path) is not library._collection_tree_info(path)
    finally:
        library.close()


@pytest.mark.parametrize("stage", ["annotations", "records"])
def test_published_rows_stay_readable_while_a_new_layout_is_built(imported, monkeypatch, stage):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import closing

    from fireblade.web.service import ServiceError

    library, identifier = imported
    entry = library.case(identifier)["analyses"][0]
    index, path = entry["index"], entry["recorded_path"]
    old_page = library.rows(identifier, index, offset=1, recorded_path=path)
    reading, resume = threading.Event(), threading.Event()
    module, name = (
        (collection_annotations, "capture")
        if stage == "annotations"
        else (collection_organization, "organize")
    )
    build = getattr(module, name)

    def paused(collection, **options):
        from fireblade.core.engine import Case

        # A real source is open in the mode used by the layout builder.
        with closing(Case(path, read_only=True)):
            reading.set()
            assert resume.wait(12)
        return build(collection, **options)

    monkeypatch.setattr(module, name, paused)
    with ThreadPoolExecutor(max_workers=3) as pool:
        layout = pool.submit(library.reorganize, identifier, "combined")
        try:
            assert reading.wait(12)
            page = pool.submit(library.rows, identifier, index, offset=1, recorded_path=path)
            assert page.result(timeout=3)["rows"] == old_page["rows"]
            assert library.display(identifier, index) == {
                "hidden": [],
                "order": [],
                "pinned": [],
                "pinned_right": [],
                "widths": {},
            }
            edit = pool.submit(library.bookmark, identifier, index, 1, "old", recorded_path=path)
            assert not edit.done()
        finally:
            resume.set()
        assert layout.result(timeout=15)["grids"] == 1
        with pytest.raises(ServiceError, match="changed"):
            edit.result(timeout=5)
        with pytest.raises(ServiceError, match="changed"):
            library.rows(identifier, index, recorded_path=path)
        assert library.rows(identifier, 0)["total"] == 3


def test_layouts_are_reused_in_both_directions(imported, monkeypatch):
    library, identifier = imported
    raw = _paths(library, identifier)
    library.reorganize(identifier, "artifacts")
    families = _paths(library, identifier)
    library.reorganize(identifier, "combined")
    combined = _paths(library, identifier)
    assert len(combined) == 1
    all_grids = set(library.library.folder(identifier).rglob("*.timeline"))

    def forbidden(*args, **kwargs):
        pytest.fail("A repeated layout switch must not rebuild the source records")

    monkeypatch.setattr(collection_organization, "organize", forbidden)
    for mode, expected in (
        ("artifacts", families),
        ("combined", combined),
        ("files", raw),
        ("artifacts", families),
        ("combined", combined),
    ):
        library.reorganize(identifier, mode)
        assert _paths(library, identifier) == expected
        assert (
            sum(
                library.rows(identifier, row["index"])["total"]
                for row in library.case(identifier)["analyses"]
            )
            == 3
        )
    assert set(library.library.folder(identifier).rglob("*.timeline")) == all_grids


def test_cached_layouts_clear_deleted_annotations(imported, monkeypatch):
    library, identifier = imported
    library.reorganize(identifier, "artifacts")
    families = _paths(library, identifier)
    analysis = library.case(identifier)["analyses"][0]
    library.bookmark(identifier, analysis["index"], 1, "review this")
    library.reorganize(identifier, "combined")
    combined = _paths(library, identifier)
    rows = library.rows(identifier, 0)
    [annotated] = rows["row_bookmarks"]
    library.bookmark(identifier, 0, int(annotated), "")

    def forbidden(*args, **kwargs):
        pytest.fail("A cached layout must also work after deleting annotations")

    monkeypatch.setattr(collection_organization, "organize", forbidden)
    library.reorganize(identifier, "files")
    library.reorganize(identifier, "artifacts")
    assert _paths(library, identifier) == families
    for entry in library.case(identifier)["analyses"]:
        assert library.rows(identifier, entry["index"])["row_bookmarks"] == {}
    library.reorganize(identifier, "combined")
    assert _paths(library, identifier) == combined
    assert library.rows(identifier, 0)["row_bookmarks"] == {}


def test_missing_cached_layout_is_rebuilt(imported):
    library, identifier = imported
    library.reorganize(identifier, "combined")
    [combined] = _paths(library, identifier)
    library.reorganize(identifier, "artifacts")
    Path(combined).unlink()
    library.reorganize(identifier, "combined")
    [rebuilt] = _paths(library, identifier)
    assert rebuilt != combined
    assert library.rows(identifier, 0)["total"] == 3


def test_changed_original_invalidates_inactive_layout(imported):
    library, identifier = imported
    raw = _paths(library, identifier)
    library.reorganize(identifier, "artifacts")
    families = _paths(library, identifier)
    library.reorganize(identifier, "combined")
    combined = _paths(library, identifier)
    original = Path(next(iter(raw)))
    stamp = original.stat()
    os.utime(original, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 1_000_000_000))
    library.reorganize(identifier, "artifacts")
    assert _paths(library, identifier) != families
    library.reorganize(identifier, "combined")
    assert _paths(library, identifier) != combined
    assert library.rows(identifier, 0)["total"] == 3


def test_known_empty_annotations_are_reused_until_analysis_changes(imported, monkeypatch):
    library, identifier = imported
    folder = next((library.library.folder(identifier) / "collections").iterdir())
    collection = Collection.reopen(folder, ToolPack(folder))
    assert collection_annotations.capture(collection) == {}
    with monkeypatch.context() as patch:
        patch.setattr(
            collection_annotations,
            "connect_analysis",
            lambda *_a, **_kw: pytest.fail("Unchanged empty annotation tables should not reopen"),
        )
        assert collection_annotations.capture(collection) == {}
    library.bookmark(identifier, 0, 1, "A new annotation")
    library.close_case(identifier)
    assert list(collection_annotations.capture(collection).values()) == ["A new annotation"]


def test_owned_raw_wal_is_checkpointed_before_layout_caching(imported, monkeypatch):
    """A valid committed journal must not force every layout to rebuild."""
    library, identifier = imported
    raw = library.case(identifier)["analyses"][0]["recorded_path"]
    library.close_case(identifier)
    subprocess.run(
        [
            sys.executable,
            "-c",
            "import os,sys; from fireblade.core.engine import Case; "
            "case=Case(sys.argv[1]); case.db.execute(\"SET checkpoint_threshold='1GB'\"); "
            "case.bookmark(1,'Journal note'); os._exit(0)",
            raw,
        ],
        check=True,
        timeout=20,
    )
    wal = Path(raw + ".wal")
    assert wal.stat().st_size > 0
    library.reorganize(identifier, "artifacts")
    families = _paths(library, identifier)
    assert not wal.exists()
    library.reorganize(identifier, "combined")
    assert "Journal note" in library.rows(identifier, 0)["row_bookmarks"].values()

    def forbidden(*args, **kwargs):
        pytest.fail("A settled journal should not force a repeated rebuild")

    monkeypatch.setattr(collection_organization, "organize", forbidden)
    library.reorganize(identifier, "artifacts")
    assert _paths(library, identifier) == families
    assert any(
        "Journal note" in library.rows(identifier, entry["index"])["row_bookmarks"].values()
        for entry in library.case(identifier)["analyses"]
    )
