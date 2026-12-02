"""The public directory and local Help describe the same shipped controls."""

import json
import os
import subprocess
import sys
from pathlib import Path

from fastapi.testclient import TestClient

from fireblade.web.server import create_app

ROOT = Path(__file__).resolve().parents[2]


def test_catalogue_is_available_without_a_case_and_tracks_controls(tmp_path):
    with TestClient(create_app(tmp_path / "cases")) as client:
        response = client.get("/api/features")
        assert response.status_code == 200
        items = response.json()["features"]
    names = {item["name"] for item in items}
    assert {
        "Case bookmarks",
        "Keyboard shortcuts",
        "Evidence correlations",
        "BitLocker recovery key",
    } <= names
    assert any("Chainsaw" in name for name in names)
    assert len({item["workspace"] for item in items}) >= 8
    assert all(item["name"] and item["where"] and item["purpose"] for item in items)

    from fireblade.web.feature_catalog import collect

    added = '<main id="timeline-view"><button id="review-clock" title="Check its event time">Compare two clocks</button></main>'
    [new_control] = [f for f in collect(added) if f["name"] == "Compare two clocks"]
    assert new_control["workspace"] == "Timeline"


def test_pages_export_matches_local_help_and_preserves_existing_demo(tmp_path):
    target = tmp_path / "public"
    demo = target / "demo" / "index.html"
    demo.parent.mkdir(parents=True)
    demo.write_text("Existing walkthrough")
    result = subprocess.run(
        [sys.executable, "-S", "-m", "scripts.presentation.site", str(target)],
        cwd=ROOT,
        env={key: value for key, value in os.environ.items() if key != "PYTHONPATH"},
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert demo.read_text() == "Existing walkthrough"
    with TestClient(create_app(tmp_path / "cases")) as client:
        assert (
            json.loads((target / "features.json").read_text()) == client.get("/api/features").json()
        )
    assert (target / "index.html").is_file()


def test_accessible_control_names_and_context_are_in_the_directory():
    from fireblade.web.feature_catalog import collect

    source = """
    <button role="tab" data-tab="timeline">Timeline</button>
    <div id="actions-view"><div id="sub-indicators">
        <button aria-label="Add an indicator from a source field">+</button>
    </div></div>
    <div id="timeline-view"><button title="Pan earlier">←</button></div>
    """
    entries = collect(source)
    indicator = next(
        item for item in entries if item["name"] == "Add an indicator from a source field"
    )
    assert indicator["where"][0].startswith("Actions & tracking › Indicators")
    assert any(item["name"] == "Pan earlier" for item in entries)
    assert [item["workspace"] for item in entries if item["name"] == "Timeline"] == ["Timeline"]


def test_packaged_artifact_profiles_are_searchable_without_user_plugins(tmp_path, monkeypatch):
    from fireblade.web.feature_catalog import collect

    (tmp_path / "private.json").write_text(
        json.dumps({"name": "Private customer schema", "signature": ["Private"]})
    )
    monkeypatch.setenv("FIREBLADE_PLUGINS", str(tmp_path))
    entries = collect(
        '<div data-for="analysis"><button data-act="profile-apply">Apply the detected profile</button></div>'
    )
    profiles = next(entry for entry in entries if entry["name"] == "Apply the detected profile")
    assert {"MFTECmd", "EvtxECmd", "MFTFileListing"} <= set(profiles["includes"])
    assert "Private customer schema" not in json.dumps(entries)
