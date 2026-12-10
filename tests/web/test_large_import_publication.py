"""A fresh folder profile and annotation index reuse the acquisition connection."""

from pathlib import Path

import pytest

from fireblade.core import collection_annotations, profiles
from fireblade.core.collection import Collection, ToolPack
from fireblade.core.sessions import read_session
from fireblade.web import service


@pytest.mark.parametrize("automatic", [True, False])
def test_fresh_profile_writer_and_first_annotation_capture_do_not_reopen_grids(
    tmp_path, monkeypatch, automatic
):
    source = tmp_path / "source"
    source.mkdir()
    for i in range(12):
        (source / f"prefetch-{i}.csv").write_text(
            "ExecutableName,RunCount,LastRun,SourceFile\n"
            f"Sample-{i}.exe,{i},2026-01-01T10:00:00Z,C:/Evidence/Prefetch/{i}.pf\n"
        )
    library = service.Library(tmp_path / "cases")
    try:
        identifier = library.create_case("Import profiles", "", "windows")["id"]
        library.set_preferences({"auto_profiles": automatic})
        calls = []
        original_view = profiles.profile_view

        def counted(*args, **kwargs):
            calls.append(args[0].name)
            return original_view(*args, **kwargs)

        def forbidden(*args, **kwargs):
            pytest.fail("Publication reopened a newly imported profile grid")

        with monkeypatch.context() as patch:
            patch.setattr(profiles, "profile_view", counted)
            patch.setattr(service, "Case", forbidden)
            result = library.import_source(
                identifier, source, organization="files", parsing_threads=2
            )
        assert result["analyses"] == 12
        assert calls == (["PECmd"] if automatic else [])
        record = library.library.read(identifier)
        snapshots, _ = read_session(library.library.session_path(record))
        collection = Collection.reopen(Path(result["collection"]), ToolPack(tmp_path))
        if automatic:
            assert all(doc.get("host_profile_prepared") for doc in collection.report["documents"])
        # The same file identities survive their first switch; no read-only
        # DuckDB reopen is needed to prove their initially empty note tables.
        with monkeypatch.context() as patch:
            patch.setattr(collection_annotations, "connect_analysis", forbidden)
            assert collection_annotations.capture(collection) == {}
        for snapshot in snapshots:
            assert bool(snapshot.view.timestamp_columns) == automatic
        assert ("Fireblade_UTC_LastRun" in library.columns(identifier, 0)) == automatic
        library.bookmark(identifier, 0, 1, "New post-import note")
        library.close_case(identifier)
        assert list(collection_annotations.capture(collection).values()) == ["New post-import note"]
    finally:
        library.close()
