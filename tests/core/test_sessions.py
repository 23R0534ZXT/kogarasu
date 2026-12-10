import json
from pathlib import Path

import pytest

from fireblade.core import sessions
from fireblade.core.models import AnalysisSnapshot, View


def snapshot(tmp_path, name="analysis", search=""):
    path = tmp_path / f"{name}.timeline"
    path.touch()
    return AnalysisSnapshot(str(path), {}, View(search=search), b"header")


@pytest.mark.parametrize("count", [0])
def test_invalid_document_count_preserves_previous_session(tmp_path, count):
    document = snapshot(tmp_path)
    target = tmp_path / "workspace.fireblade-session"
    sessions.write_session(target, [document], 0)
    before = target.read_bytes()
    with pytest.raises(ValueError, match="au moins une analyse"):
        sessions.write_session(target, [document] * count, 0)
    assert target.read_bytes() == before
    assert sessions.read_session(target)[0] == [document]
    assert not list(tmp_path.glob("*.partial"))


@pytest.mark.parametrize("active", [-1, 1, True, "0"])
def test_invalid_active_tab_preserves_previous_session(tmp_path, active):
    document = snapshot(tmp_path)
    target = tmp_path / "workspace.fireblade-session"
    sessions.write_session(target, [document], 0)
    before = target.read_bytes()
    with pytest.raises(ValueError, match="Onglet actif"):
        sessions.write_session(target, [document], active)
    assert target.read_bytes() == before


@pytest.mark.parametrize("existing", [False, True])
def test_oversized_utf8_session_is_rejected_and_temporary_removed(tmp_path, existing):
    document = snapshot(tmp_path)
    target = tmp_path / "workspace.fireblade-session"
    if existing:
        sessions.write_session(target, [document], 0)
    before = target.read_bytes() if existing else None
    document.view.search = "😀" * (sessions.MAX_SESSION_BYTES // 4)
    with pytest.raises(ValueError, match="memory budget"):
        sessions.write_session(target, [document], 0)
    assert (target.read_bytes() if target.exists() else None) == before
    assert not list(tmp_path.glob("*.partial"))


def test_exact_byte_limit_roundtrips_and_one_extra_byte_is_rejected(tmp_path, monkeypatch):
    document = snapshot(tmp_path, search="é")
    target = tmp_path / "workspace.fireblade-session"
    sessions.write_session(target, [document], 0)
    before = target.read_bytes()
    monkeypatch.setattr(sessions, "MAX_SESSION_BYTES", len(before))
    sessions.write_session(target, [document], 0)
    assert sessions.read_session(target) == ([document], 0)
    document.view.search += "a"
    with pytest.raises(ValueError, match="memory budget"):
        sessions.write_session(target, [document], 0)
    assert target.read_bytes() == before
    assert not list(tmp_path.glob("*.partial"))


def test_1000_distinct_analyses_roundtrip(tmp_path):
    documents = [snapshot(tmp_path, str(index)) for index in range(1000)]
    target = tmp_path / "workspace.fireblade-session"
    sessions.write_session(target, documents, 999)
    assert sessions.read_session(target) == (documents, 999)


def test_closed_analyses_travel_with_the_session(tmp_path):
    open_one = snapshot(tmp_path, "open", search="keep")
    closed_one = snapshot(tmp_path, "closed", search="parked")
    target = tmp_path / "workspace.fireblade-session"
    sessions.write_session(target, [open_one], 0, [closed_one])
    documents, active, closed = sessions.read_session(target, with_closed=True)
    assert [d.path for d in documents] == [open_one.path]
    assert [d.path for d in closed] == [closed_one.path]
    assert closed[0].view.search == "parked"
    assert active == 0
    assert sessions.read_session(target)[0] == [open_one], "the old shape still answers"


def test_a_case_with_every_tab_closed_is_still_a_session(tmp_path):
    closed_one = snapshot(tmp_path, "closed")
    target = tmp_path / "workspace.fireblade-session"
    sessions.write_session(target, [], -1, [closed_one])
    documents, active, closed = sessions.read_session(target, with_closed=True)
    assert documents == [] and active == -1 and len(closed) == 1


def test_a_session_written_before_closed_existed_still_opens(tmp_path):
    import json

    document = snapshot(tmp_path)
    target = tmp_path / "workspace.fireblade-session"
    sessions.write_session(target, [document], 0)
    payload = json.loads(target.read_text(encoding="utf-8"))
    payload.pop("closed", None)
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    documents, _, closed = sessions.read_session(target, with_closed=True)
    assert len(documents) == 1 and closed == []


def test_more_than_a_thousand_wide_analyses_roundtrip_as_a_persistent_case(tmp_path):
    from fireblade.core.investigations import InvestigationLibrary
    from fireblade.web.service import Library

    root = tmp_path / "cases"
    root.mkdir()
    library = InvestigationLibrary(root)
    data = library.create("Large individual-file layout")
    folder = library.folder(data["id"])
    documents = [snapshot(folder, str(index)) for index in range(1100)]
    for document in documents:
        document.source_info = {"headers": [f"column_{index:04d}" for index in range(420)]}
    saved = library.save(data["id"], documents, 1099, [], None, data["revision"])
    path = library.session_path(saved)
    assert path.stat().st_size > 4 * 1024**2  # the previous byte cap also rejected real collections
    assert sessions.read_session(path) == (documents, 1099)
    host = Library(root)
    try:
        assert len(host.case(data["id"])["analyses"]) == 1100
        assert library.read(data["id"])["analysis_count"] == 1100
    finally:
        host.close()


def test_analysis_counts_have_no_fixed_thousand_or_five_thousand_ceiling(tmp_path):
    documents = [snapshot(tmp_path, str(index)) for index in range(5100)]
    target = tmp_path / "all-files.fireblade-session"
    sessions.write_session(target, documents, len(documents) - 1)
    restored, active = sessions.read_session(target)
    assert len(restored) == 5100 and active == 5099


def test_decoded_session_payload_preserves_independent_view_and_metadata(tmp_path):
    document = snapshot(tmp_path)
    document.source_info = {"headers": ["One", "Two"]}
    document.view.groups = [0]
    document.view.group_intervals = {"0": "day"}
    document.web_display = {"hidden": [2]}
    target = tmp_path / "payload.fireblade-session"
    sessions.write_session(target, [document], 0)
    payload = json.loads(target.read_text())
    restored, active = sessions.snapshots_from_payload(target, payload)
    assert active == 0 and restored == [document]
    restored[0].view.groups.append(1)
    restored[0].view.group_intervals["0"] = "year"
    restored[0].source_info["headers"].append("Three")
    restored[0].web_display["hidden"].clear()
    assert payload["documents"][0]["view"]["groups"] == [0]
    assert payload["documents"][0]["view"]["group_intervals"] == {"0": "day"}
    assert payload["documents"][0]["source"]["headers"] == ["One", "Two"]
    assert payload["documents"][0]["web_display"] == {"hidden": [2]}


def test_parent_path_batch_resolution_still_rejects_aliases_and_missing_files(tmp_path):
    folder = tmp_path / "analyses"
    folder.mkdir()
    document = snapshot(folder)
    alias = folder / "alias.timeline"
    try:
        alias.symlink_to(Path(document.path))
    except (OSError, NotImplementedError):
        pytest.skip("Symlinks unavailable on this platform")
    target = tmp_path / "payload.fireblade-session"
    snapshots = [document, AnalysisSnapshot(str(alias), {}, View(), b"")]
    with pytest.raises(ValueError, match="dupliquée"):
        sessions.write_session(target, snapshots, 0)
    sessions.write_session(target, [document], 0)
    payload = json.loads(target.read_text())
    Path(document.path).unlink()
    with pytest.raises(ValueError, match="absente"):
        sessions.snapshots_from_payload(target, payload)
