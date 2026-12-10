import json
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace

import pytest

from fireblade.core import sessions
from fireblade.core.collection import Collection, ToolPack
from fireblade.core.models import AnalysisSnapshot, View
from fireblade.web import service


def test_read_budget_uses_opened_file_even_if_path_stat_is_stale(tmp_path, monkeypatch):
    target = tmp_path / "large.fireblade-session"
    target.write_bytes(b"{" + b" " * 1024 + b"}")
    original = Path.stat
    monkeypatch.setattr(sessions, "MAX_SESSION_BYTES", 256)
    monkeypatch.setattr(
        Path,
        "stat",
        lambda self, **kw: SimpleNamespace(st_size=2) if self == target else original(self, **kw),
    )
    with pytest.raises(ValueError, match="memory budget"):
        sessions.read_session(target)


def test_v1_session_keeps_full_provenance_and_nondefault_views(tmp_path):
    a = tmp_path / "source.timeline"
    b = tmp_path / "closed.timeline"
    a.touch()
    b.touch()
    source = {
        "headers": ["Same", "Same", "Σ"],
        "rows": 2,
        "sha256": "a" * 64,
        "reader_table": "Original",
    }
    opened = AnalysisSnapshot(str(a), source, View(search="café"), b"\x00\x01", {"frozen": 2})
    closed = AnalysisSnapshot(str(b), source, View(global_rules_enabled=False), b"")
    target = tmp_path / "case.fireblade-session"
    sessions.write_session(target, [opened], 0, [closed])
    data = json.loads(target.read_bytes())
    assert data["version"] == 1
    assert data["documents"][0]["view"] == {"search": "café"}
    assert data["closed"][0]["view"] == {"global_rules_enabled": False}
    assert sessions.read_session(target, with_closed=True) == ([opened], 0, [closed])
    data["documents"][0]["view"] = asdict(opened.view)
    target.write_text(json.dumps(data), encoding="utf-8")
    assert sessions.read_session(target, with_closed=True) == ([opened], 0, [closed])


def test_limit_uses_encoded_collection_session_keeps_per_file_at_boundary(tmp_path, monkeypatch):
    a = tmp_path / "α.timeline"
    a.touch()
    c = Collection(a, tmp_path / "output", ToolPack(tmp_path / "tools"))
    d = {
        "path": str(a),
        "source": {"sha256": "a" * 64, "headers": ["é"]},
        "view": asdict(View()),
        "header": "",
        "verification": {"status": "ok", "diagnostic": "x" * 4000},
        "host_profile_prepared": True,
    }
    c.report["documents"] = [d]
    c.report["organization"] = "files"
    c.output.mkdir(exist_ok=True)
    c.save()
    target = c.output / "collection.fireblade-session"
    raw = target.read_bytes()
    assert len(raw) < 1200
    assert json.loads((c.output / "collection.json").read_bytes())["documents"] == [d]
    assert service.Library._session_metadata_bytes([d]) == len(raw)
    monkeypatch.setattr(service, "MAX_SESSION_BYTES", len(raw))
    library = service.Library(tmp_path / "cases")
    try:
        assert library._fit_session_limit(c.output, c.pack, report=c.report) == ""
    finally:
        library.close()
    [original], active = sessions.read_session(target)
    assert original.source_info == d["source"] and active == 0
