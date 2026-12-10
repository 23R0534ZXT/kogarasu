"""An import checks the disk before it starts, and keeps what it wrote when it is cut short."""

import errno
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from fireblade.core.collection import Collection
from fireblade.core.investigations import InvestigationLibrary
from fireblade.web.service import Library, ServiceError


@pytest.fixture()
def lib(tmp_path):
    root = tmp_path / "cases"
    root.mkdir()
    library = Library(root)
    identifier = InvestigationLibrary(root).create("Room", "", "windows")["id"]
    return library, identifier, tmp_path


def _evidence(folder, files=3):
    folder.mkdir()
    for number in range(files):
        (folder / f"f{number}.csv").write_text(
            "Time,Host,User\n"
            + "".join(f"2026-11-01T10:0{i}:00Z,PC{i},u{number}{i}\n" for i in range(5))
        )
    return folder


def test_an_import_that_cannot_fit_is_refused_with_the_figures(lib, monkeypatch):
    library, identifier, tmp_path = lib
    source = _evidence(tmp_path / "evidence")
    monkeypatch.setattr(
        shutil, "disk_usage", lambda _path: SimpleNamespace(total=10**9, used=10**9, free=1000)
    )
    with pytest.raises(ServiceError) as refused:
        library.start_import_job(identifier, str(source))
    text = str(refused.value)
    assert "Not enough free disk space" in text and "Nothing was imported" in text
    assert "3 file(s)" in text and "free" in text


def test_a_tight_disk_starts_and_says_so_in_the_log(lib, monkeypatch):
    library, identifier, tmp_path = lib
    source = _evidence(tmp_path / "evidence")
    size = sum(item.stat().st_size for item in source.iterdir())
    free = int(size * 2) + library.SPACE_MARGIN + 1  # above the floor, below the comfort level
    monkeypatch.setattr(
        shutil, "disk_usage", lambda _path: SimpleNamespace(total=10**9, used=0, free=free)
    )
    started = library.start_import_job(identifier, str(source))
    with library._lock:
        log = list(library._jobs[started["job"]]["log"])
    assert log and log[0].startswith("Low disk space")


def test_a_roomy_disk_is_not_in_the_way(lib):
    library, identifier, tmp_path = lib
    info = library.check_room(identifier, _evidence(tmp_path / "evidence"))
    assert info["status"] == "ok" and info["files"] == 3


def test_folder_preflight_uses_directory_metadata_once(lib, monkeypatch):
    library, identifier, tmp_path = lib
    folder = _evidence(tmp_path / "evidence", files=40)
    expected_size = sum(path.stat().st_size for path in folder.iterdir())
    repeated = []
    original = Path.stat

    def observe(path, *args, **kwargs):
        if path.parent == folder:
            repeated.append(path.name)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", observe)
    info = library.check_room(identifier, folder)
    assert (info["files"], info["size"]) == (40, expected_size)
    assert not repeated


def test_what_was_written_before_the_disk_filled_is_kept_and_said(lib, monkeypatch):
    library, identifier, tmp_path = lib
    source = _evidence(tmp_path / "evidence")

    def full(self, *_args, **_kwargs):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(Collection, "verify_documents", full)
    result = library.import_source(identifier, source, organization="files")
    assert result["status"] == "interrupted" and result["analyses"] == 3
    assert "the disk is full" in result["message"] and "3 analysis(es)" in result["message"]
    assert len(library.case(identifier)["analyses"]) == 3, "they are listed in the case"


def test_a_failure_before_anything_was_written_says_nothing_was_imported(lib, monkeypatch):
    library, identifier, tmp_path = lib
    source = _evidence(tmp_path / "evidence")

    def full(self, *_args, **_kwargs):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(Collection, "inventorize", full)
    with pytest.raises(ServiceError) as failed:
        library.import_source(identifier, source, organization="files")
    assert "the disk is full" in str(failed.value)
    assert "Nothing was imported" in str(failed.value)


def _many(folder, files):
    folder.mkdir()
    for number in range(files):
        (folder / f"f{number}.csv").write_text(
            "Time,Host,User\n" + f"2026-11-01T10:00:00Z,PC{number},u{number}\n"
        )
    return folder


def test_per_file_layout_is_not_automatically_changed_by_an_analysis_count(lib):
    """The requested per-file layout stays per file; counts no longer trigger regrouping."""
    library, identifier, tmp_path = lib
    result = library.import_source(identifier, _many(tmp_path / "many", 8), organization="files")
    assert result["analyses"] == 8 and not result.get("notice"), result
    case = library.case(identifier)
    assert len(case["analyses"]) == 8, "the requested per-file layout is retained"


def test_the_layout_can_be_changed_after_the_import_and_back(lib, monkeypatch):
    library, identifier, tmp_path = lib
    library.import_source(identifier, _many(tmp_path / "some", 4), organization="files")
    assert len(library.case(identifier)["analyses"]) == 4
    assert library.reorganize(identifier, "artifacts")["collections"] == 1
    assert len(library.case(identifier)["analyses"]) == 1
    assert library.reorganize(identifier, "combined")["collections"] == 1
    assert len(library.case(identifier)["analyses"]) == 1
    assert library.reorganize(identifier, "files")["collections"] == 1
    assert len(library.case(identifier)["analyses"]) == 4, "one grid per file again"


def test_layout_progress_reports_annotation_scan_and_row_batches(lib, monkeypatch):
    from fireblade.core import collection_organization

    # Exercise several native bounded-copy batches without a huge fixture.
    monkeypatch.setattr(collection_organization, "MERGE_BATCH_ROWS", 2048)
    library, identifier, tmp_path = lib
    source = _many(tmp_path / "progress", 4)
    (source / "f0.csv").write_text("Time,Host,User\n" + "2026-11-01T10:00:00Z,PC,U\n" * 10000)
    library.import_source(identifier, source, organization="files")
    updates = []
    library.reorganize(
        identifier, "artifacts", progress=lambda text, **stats: updates.append((text, stats))
    )
    assert any("Checking annotations" in text and stats["percent"] > 0 for text, stats in updates)
    copied = [stats["percent"] for text, stats in updates if "Copying records" in text]
    assert len(set(copied)) >= 3
    percentages = [stats["percent"] for _, stats in updates if stats["percent"] is not None]
    assert percentages == sorted(percentages)
    assert percentages[-1] < 100  # only the task runner marks completion
    assert sum(a["source_info"]["rows"] for a in library.case(identifier)["analyses"]) == 10003


def test_per_file_layout_checks_metadata_resources_before_changing_the_case(lib, monkeypatch):
    from fireblade.web import service

    library, identifier, tmp_path = lib
    library.import_source(identifier, _many(tmp_path / "some", 4), organization="artifacts")
    with monkeypatch.context() as limited:
        limited.setattr(service, "MAX_SESSION_BYTES", 1)
        with pytest.raises(ServiceError, match="metadata exceeds its memory budget"):
            library.reorganize(identifier, "files")
    assert len(library.case(identifier)["analyses"]) == 1, "nothing was changed"


def test_per_file_layout_keeps_each_file_without_widening_its_schema(lib):
    library, identifier, tmp_path = lib
    folder = tmp_path / "shapes"
    folder.mkdir()
    for number in range(9):  # three shapes, three files each
        header = ["Time", f"Field{number % 3}"]
        (folder / f"f{number}.csv").write_text(
            ",".join(header) + "\n" + f"2026-11-01T10:00:00Z,v{number}\n"
        )
    result = library.import_source(identifier, folder, organization="files")
    assert result["analyses"] == 9, result
    case = library.case(identifier)
    assert len(case["analyses"]) == 9
    assert sum(a["source_info"]["rows"] for a in case["analyses"]) == 9, "no row lost"
    assert all(len(a["source_info"]["headers"]) <= 5 for a in case["analyses"]), "not widened"


def test_a_wide_family_stays_one_compact_grid_and_says_so(lib, monkeypatch):
    """One grid per artifact family remains true even when the union is very wide."""

    from fireblade.core import collection_organization

    library, identifier, tmp_path = lib
    monkeypatch.setattr(collection_organization, "MAX_COLUMNS", 6)
    folder = tmp_path / "shapes"
    folder.mkdir()
    for number in range(8):  # four shapes of three columns, two files each: 4 x 2 + shared = wide
        (folder / f"f{number}.csv").write_text(
            f"Time,Shape{number % 4}a,Shape{number % 4}b\n2026-11-01T10:00:00Z,x,y{number}\n"
        )
    result = library.import_source(identifier, folder, organization="artifacts")
    assert result["analyses"] == 1, result
    assert "compact storage" in result["notice"], result
    case = library.case(identifier)
    assert sum(a["source_info"]["rows"] for a in case["analyses"]) == 8, "no row lost"
    assert case["analyses"][0]["source_info"]["storage_format"] == "sparse-union-v1"
    assert len(case["analyses"][0]["source_info"]["headers"]) > 6


def test_the_layout_step_counts_its_families_and_names_the_one_it_is_on(lib):
    """Counters that restart for each family looked like a loop: say 'family n of m'."""
    library, identifier, tmp_path = lib
    folder = tmp_path / "families"
    folder.mkdir()
    (folder / "a.csv").write_text("Time,Host\n2026-11-01T10:00:00Z,PC1\n")
    (folder / "b.csv").write_text("Time,User\n2026-11-01T10:00:00Z,bob\n")
    seen = []

    def progress(text):
        seen.append(str(text))

    library.import_source(identifier, folder, organization="combined", progress=progress)
    layout = [text for text in seen if text.startswith("[1/1]")]
    assert layout, seen
    assert any("records" in text or "enregistrements" in text for text in layout), layout


def test_a_family_progress_line_is_in_english_after_its_name():
    from fireblade.web.service import _english_progress

    line = "[3/40] Registre — Import sur disque · 5 247 enregistrements écrits…"
    assert _english_progress(line) == "[3/40] Registre — Disk import · 5 247 records written…"
    assert _english_progress("Import à mémoire réduite…").startswith("Low-memory")


def test_the_progress_counts_families_while_the_layout_step_runs():
    from fireblade.core.collection import CollectionProgress

    progress = CollectionProgress()
    progress.inventory([1, 1, 1])
    progress.organize_start(5)
    progress.organize_step()
    shown = progress.snapshot()
    assert (shown["done"], shown["total"], shown["phase"]) == (1, 5, "organize")


def _family_case(lib):
    library, identifier, tmp_path = lib
    folder = tmp_path / "source"
    folder.mkdir()
    for number, name in enumerate(("amcache-a.csv", "amcache-b.csv", "prefetch-a.csv")):
        (folder / name).write_text(f"Host,User\nPC{number},Alice{number}\n")
    library.import_source(identifier, folder, organization="artifacts")
    return library, identifier, library.case(identifier)["analyses"]


def test_split_and_reassemble_only_one_family(lib):
    library, identifier, grids = _family_case(lib)
    merged = next(item for item in grids if item["source_info"]["rows"] == 2)
    other = next(item for item in grids if item["source_info"]["rows"] == 1)
    assert merged.get("family_layout"), "the tree needs a stable family layout action"
    library.set_family_split(identifier, merged["family_layout"], True)
    split = library.case(identifier)
    assert split["layout"] == "artifacts"
    assert len(split["analyses"]) == 3
    for item in split["analyses"]:
        if item["path"] == other["path"]:
            continue
        assert item["family"] == merged["family"]
        assert item["family_layout"]["split"]
    assert other["path"] in [item["path"] for item in split["analyses"]]
    library.set_family_split(identifier, merged["family_layout"], False)
    assert {item["path"] for item in library.case(identifier)["analyses"]} == {
        merged["path"],
        other["path"],
    }


def test_merged_sources_show_original_hashes_and_row_ranges(lib):
    library, identifier, grids = _family_case(lib)
    import hashlib
    from pathlib import Path

    merged = next(item for item in grids if item["source_info"]["rows"] == 2)
    assert hasattr(library, "merged_sources"), "merged source manifest is unavailable"
    sources = library.merged_sources(identifier, merged["index"])["sources"]
    assert sorted(Path(item["path"]).name for item in sources) == ["amcache-a.csv", "amcache-b.csv"]
    assert [item["first_row"] for item in sources] == [1, 2]
    for item in sources:
        assert item["rows"] == 1
        assert item["sha256"] == hashlib.sha256(Path(item["path"]).read_bytes()).hexdigest()


def test_import_percentage_advances_during_merging(lib):
    from fireblade.core.collection import CollectionProgress

    library, _identifier, _tmp = lib
    state = CollectionProgress()
    state.inventory([1])
    state.begin("one.csv")
    state.finish_current()
    library._jobs["import"] = {
        "status": "running",
        "collection": SimpleNamespace(progress_state=state),
    }
    parsed = library.import_job("import")["progress"]["percent"]
    state.organize_start(4)
    state.organize_step()
    merged = library.import_job("import")["progress"]["percent"]
    assert 0 < parsed < merged < 99
    state.done_all()
    assert library.import_job("import")["progress"]["percent"] < 99


def test_erasure_progress_includes_work_outside_case_and_certificate(lib):
    library, identifier, _tmp = lib
    updates = []
    library.export_package(identifier)
    assert library.package_file(identifier).is_file()
    try:
        result = library.destroy(
            identifier,
            "quick",
            confirmation="Room",
            on_progress=lambda text, **stats: updates.append((text, stats)),
        )
    except TypeError as exc:
        pytest.fail(str(exc))
    assert result["outside"] == 1
    assert any("outside" in text.lower() for text, _stats in updates)
    assert any("certificate" in text.lower() for text, _stats in updates)
    percentages = [stats["percent"] for _text, stats in updates]
    assert percentages == sorted(percentages)
    assert any(0 < percent < 100 for percent in percentages)
    assert all(stats.get("total", 0) >= stats.get("done", 0) for _text, stats in updates)


def test_split_family_can_be_reassembled_in_imported_portable_case(lib):
    library, identifier, grids = _family_case(lib)
    merged = next(item for item in grids if item["source_info"]["rows"] == 2)
    library.set_family_split(identifier, merged["family_layout"], True)
    library.export_package(identifier)
    copied = library.import_package(library.package_file(identifier))["id"]
    copies = library.case(copied)["analyses"]
    actions = [item["family_layout"] for item in copies if item.get("family_layout")]
    assert len(actions) == 2 and all(action["split"] for action in actions)
    library.set_family_split(copied, actions[0], False)
    assert len(library.case(copied)["analyses"]) == 2
    assert library.reorganize(copied, "files")["collections"] == 1
    assert len(library.case(copied)["analyses"]) == 3


def test_sparse_source_ranges_and_bookmark_survive_two_portable_copies(lib, monkeypatch):
    from fireblade.core import collection_organization

    library, identifier, tmp_path = lib
    folder = tmp_path / "source"
    folder.mkdir()
    (folder / "a.csv").write_text("First,Host\na,PC1\nb,PC2\n")
    (folder / "b.csv").write_text("Second,Host\nc,PC3\n")
    monkeypatch.setattr(collection_organization, "MAX_COLUMNS", 2)
    library.import_source(identifier, folder, organization="combined")
    original = library.merged_sources(identifier, 0)["sources"]
    library.bookmark(identifier, 0, 3, "third record")
    for _ in range(2):
        library.export_package(identifier)
        identifier = library.import_package(library.package_file(identifier))["id"]
        ranges = library.merged_sources(identifier, 0)["sources"]
        assert [(r["first_row"], r["rows"], r["sha256"]) for r in ranges] == [
            (r["first_row"], r["rows"], r["sha256"]) for r in original
        ]
    library.reorganize(identifier, "files")
    marked = [
        mark
        for grid in library.case(identifier)["analyses"]
        for mark in library.bookmarks(identifier, grid["index"])["bookmarks"]
    ]
    assert [(mark["row_id"], mark["note"]) for mark in marked] == [(1, "third record")]


@pytest.mark.parametrize("failure", [OSError, SystemExit], ids=["write-failure", "restart"])
def test_layout_retry_finishes_each_portable_collection_and_keeps_notes(lib, monkeypatch, failure):
    library, identifier, tmp = lib
    for name in ("alpha", "beta"):
        folder = tmp / name
        folder.mkdir()
        (folder / f"{name}-1.csv").write_text(f"File,Host\nfirst-{name},A\n")
        (folder / f"{name}-2.csv").write_text(f"File,Host\nsecond-{name},B\n")
        library.import_source(identifier, folder, organization="artifacts")
    library.export_package(identifier)
    identifier = library.import_package(library.package_file(identifier))["id"]
    for grid in library.case(identifier)["analyses"]:
        library.bookmark(identifier, grid["index"], 2, grid["collection"]["key"])

    publish = library._merge_session
    publications = []

    def interrupted(*args, **kwargs):
        publications.append(args[1])
        if len(publications) == 2:
            raise failure("publication interrupted")
        return publish(*args, **kwargs)

    with monkeypatch.context() as fault:
        fault.setattr(library, "_merge_session", interrupted)
        with pytest.raises(failure, match="publication interrupted"):
            library.reorganize(identifier, "files")
    library.close()
    reopened = Library(library.root)
    try:
        reopened.reorganize(identifier, "files")
        grids = reopened.case(identifier)["analyses"]
        assert sorted(grid["source_info"]["rows"] for grid in grids) == [1, 1, 1, 1]
        marks = [
            (grid["collection"]["key"], mark["note"], mark["row_id"])
            for grid in grids
            for mark in reopened.bookmarks(identifier, grid["index"])["bookmarks"]
        ]
        assert sorted(marks) == [("0000", "0000", 1), ("0001", "0001", 1)]
        assert reopened.reorganize(identifier, "files")["collections"] == 0
    finally:
        reopened.close()


def test_layout_publication_keeps_other_collections_if_current_session_cannot_be_read(
    lib, monkeypatch
):
    from fireblade.web import service

    library, identifier, grids = _family_case(lib)
    session = library.library.session_path(library.library.read(identifier))
    before = session.read_bytes()
    read = service.read_session

    def inaccessible(path, *args, **kwargs):
        if str(path) == str(session):
            raise OSError("Temporary session read failure")
        return read(path, *args, **kwargs)

    with monkeypatch.context() as fault:
        fault.setattr(service, "read_session", inaccessible)
        with pytest.raises(ServiceError, match="The original session has been kept") as failure:
            library.reorganize(identifier, "files")
        assert isinstance(failure.value.__cause__, OSError)
        assert str(failure.value.__cause__) == "Temporary session read failure"
    case = library.case(identifier)
    assert library.library.session_path(library.library.read(identifier)) == session
    assert session.read_bytes() == before
    assert case["layout"] == "artifacts"
    assert [item["path"] for item in case["analyses"]] == [item["path"] for item in grids]


def test_merged_sources_identify_container_and_member_name(lib):
    from zipfile import ZipFile

    library, identifier, tmp_path = lib
    archive = tmp_path / "collection.zip"
    with ZipFile(archive, "w") as bundle:
        bundle.writestr("a/amcache-output.csv", "Host\nA\n")
        bundle.writestr("b/amcache-output.csv", "Host\nB\n")
    library.import_source(identifier, archive, organization="artifacts")
    merged = next(
        item for item in library.case(identifier)["analyses"] if item.get("family_layout")
    )
    paths = [
        source["path"] for source in library.merged_sources(identifier, merged["index"])["sources"]
    ]
    assert {path.split("collection.zip!", 1)[-1].lstrip("/") for path in paths} == {
        "a/amcache-output.csv",
        "b/amcache-output.csv",
    }
