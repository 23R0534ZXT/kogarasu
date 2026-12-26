import pytest

from fireblade.core.investigations import HISTORY_LIMIT, InvestigationLibrary
from fireblade.core.models import AnalysisSnapshot, View
from fireblade.core.sessions import read_session


def workspace(tmp_path):
    library = InvestigationLibrary(tmp_path / "cases")
    data = library.create("Récupération")
    path = tmp_path / "analysis.timeline"
    path.touch()
    return (
        library,
        data,
        AnalysisSnapshot(str(path), {"path": str(tmp_path / "source.csv")}, View(), b"header"),
    )


def test_history_is_bounded_and_restores_old_views_without_losing_current(tmp_path):
    library, data, document = workspace(tmp_path)
    for number in range(HISTORY_LIMIT + 4):
        document.view.search = str(number)
        data = library.save(data["id"], [document], 0, [], None, data["revision"])
    versions = library.history(data["id"])
    assert len(versions) == HISTORY_LIMIT
    oldest = versions[-1]
    restored = library.restore(data["id"], oldest["revision"], data["revision"])
    assert restored["revision"] != oldest["revision"]
    assert read_session(library.session_path(restored))[0][0].view.search == "4"
    assert read_session(library.session_path(data))[0][0].view.search == "13"


def test_corrupt_manifest_is_listed_as_recoverable_and_can_be_restored(tmp_path):
    library, data, document = workspace(tmp_path)
    data = library.save(data["id"], [document], 0, [], None, data["revision"])
    (library.folder(data["id"]) / "case.json").write_text("{broken")
    records, errors = library.list()
    assert errors and records[0]["recovery_needed"]
    restored = library.restore(data["id"], data["revision"])
    assert library.read(data["id"]) == restored
    assert read_session(library.session_path(restored))[0] == [document]


def test_missing_analysis_does_not_replace_current_manifest_on_restore(tmp_path):
    library, data, document = workspace(tmp_path)
    data = library.save(data["id"], [document], 0, [], None, data["revision"])
    before = (library.folder(data["id"]) / "case.json").read_bytes()
    from pathlib import Path

    Path(document.path).unlink()
    with pytest.raises(ValueError, match="absente"):
        library.restore(data["id"], data["revision"], data["revision"])
    assert (library.folder(data["id"]) / "case.json").read_bytes() == before


def test_stale_restore_is_rejected(tmp_path):
    library, data, document = workspace(tmp_path)
    data = library.save(data["id"], [document], 0, [], None, data["revision"])
    library.update(data["id"], data["revision"], name="Autre modification")
    with pytest.raises(ValueError, match="modifié ailleurs"):
        library.restore(data["id"], data["revision"], data["revision"])


def test_symlink_case_does_not_break_catalogue_recovery(tmp_path):
    library, data, document = workspace(tmp_path)
    link = library.root / ("0" * 32)
    try:
        link.symlink_to(library.folder(data["id"]), target_is_directory=True)
    except OSError:
        pytest.skip("Directory symlinks unavailable on this runner")
    records, errors = library.list()
    assert len(records) == 1 and records[0]["id"] == data["id"] and errors


def test_failed_history_cleanup_does_not_report_committed_save_as_failed(tmp_path, monkeypatch):
    library, data, document = workspace(tmp_path)

    def denied(*args):
        raise PermissionError("cleanup denied")

    monkeypatch.setattr(library, "prune_history", denied)
    saved = library.save(data["id"], [document], 0, [], None, data["revision"])
    assert library.read(data["id"]) == saved
    assert read_session(library.session_path(saved))[0] == [document]


def test_malformed_history_entry_does_not_break_a_save_or_recovery(tmp_path):
    library, data, document = workspace(tmp_path)
    folder = library.folder(data["id"])
    history = folder / "History"
    history.mkdir()
    (history / ("0" * 32 + ".json")).write_text("[]")

    saved = library.save(data["id"], [document], 0, [], None, data["revision"])
    assert library.read(data["id"]) == saved
    (folder / "case.json").write_text("{broken")
    records, errors = library.list()
    assert errors and records == [dict(saved, recovery_needed=True)]


def test_history_read_failure_cannot_prune_a_committed_session(tmp_path, monkeypatch):
    from pathlib import Path

    library, data, document = workspace(tmp_path)
    saved = library.save(data["id"], [document], 0, [], None, data["revision"])
    read_text = Path.read_text

    def unreadable_history(path, *args, **kwargs):
        if path.parent.name == "History":
            raise PermissionError("temporarily unable to read history")
        return read_text(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_text", unreadable_history)
        for query in ("first", "second"):
            document.view.search = query
            saved = library.save(saved["id"], [document], 0, [], None, saved["revision"])
            assert read_session(library.session_path(saved))[0][0].view.search == query

    for version in library.history(data["id"]):
        assert library.session_path(version).is_file()


def test_clock_rollback_cannot_prune_the_current_session(tmp_path, monkeypatch):
    library, data, document = workspace(tmp_path)
    for _ in range(HISTORY_LIMIT):
        data = library.save(data["id"], [document], 0, [], None, data["revision"])
    monkeypatch.setattr("fireblade.core.investigations.now", lambda: "2000-01-01T00:00:00+00:00")
    document.view.search = "current"
    saved = library.save(data["id"], [document], 0, [], None, data["revision"])
    assert read_session(library.session_path(saved))[0][0].view.search == "current"
    assert saved in library.history(data["id"])
    assert len(library.history(data["id"])) == HISTORY_LIMIT


def test_locked_history_entry_keeps_its_session(tmp_path, monkeypatch):
    from pathlib import Path

    library, data, document = workspace(tmp_path)
    first = library.save(data["id"], [document], 0, [], None, data["revision"])
    saved = first
    locked = library.folder(data["id"]) / "History" / (first["revision"] + ".json")
    unlink = Path.unlink

    def deny_locked(path, *args, **kwargs):
        if path == locked:
            raise PermissionError("locked recovery point")
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", deny_locked)
    for _ in range(HISTORY_LIMIT):
        saved = library.save(data["id"], [document], 0, [], None, saved["revision"])
    assert locked.exists()
    assert read_session(library.session_path(first))[0] == [document]


def test_pruning_without_current_history_preserves_the_live_session(tmp_path):
    library, data, document = workspace(tmp_path)
    saved = library.save(data["id"], [document], 0, [], None, data["revision"])
    history = library.folder(data["id"]) / "History"
    # Model an interrupted copy of the history directory, while the actual
    # manifest still references a readable session in the case root.
    (history / (saved["revision"] + ".json")).rename(history / "incomplete.partial")
    library.prune_history(data["id"])
    assert read_session(library.session_path(saved))[0] == [document]
