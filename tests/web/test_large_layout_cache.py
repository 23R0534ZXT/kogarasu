"""Layout switching must reuse verified grids without retaining deleted annotations."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from fireblade.core import collection_annotations, collection_organization
from fireblade.core.collection import Collection, ToolPack
from fireblade.core.investigations import InvestigationLibrary
from fireblade.web.service import Library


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
