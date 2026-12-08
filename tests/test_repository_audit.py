import csv
import hashlib
import io
import json
import subprocess
import zipfile
from pathlib import Path

from scripts.audit.repository import inspect_file, inventory


def test_workflow_metrics_count_yaml_values_not_comments():
    content = b"""name: Example
on: [workflow_dispatch]
permissions:
  contents: read # write only with explicit approval
jobs:
  build:
    permissions:
      issues: write
    steps:
      - uses: 'actions/checkout@0123456789abcdef0123456789abcdef01234567'
      - uses: ./local
      # - uses: actions/checkout@old
  reusable:
    uses: "owner/repo/.github/workflows/build.yml@abcdef0123456789abcdef0123456789abcdef01"
    permissions: read-all
"""
    detail, _ = inspect_file(Path(".github/workflows/fixture.yml"), content, "100644")
    assert "external-actions=2 sha-pinned=2 write-grants=1" in detail


def test_inventory_covers_only_committed_blobs_and_redacts_values(tmp_path: Path):
    root = tmp_path / "repo"
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    submitted = b"Email: staff@example.invalid\n"
    (root / "notes.md").write_bytes(submitted)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("folder/example.txt", submitted)
    (root / "archive.zip").write_bytes(buffer.getvalue())
    (root / "read.py").write_text("import sqlite3\n")
    (root / "link").symlink_to("notes.md")
    git = ["git", "-C", str(root)]
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run(
        [
            *git,
            "-c",
            "user.name=Review",
            "-c",
            "user.email=review@example.invalid",
            "commit",
            "-qm",
            "Commit fixture",
        ],
        check=True,
    )
    (root / "notes.md").write_text("Working copy")
    (root / "untracked").write_text("Untracked")
    output = tmp_path / "coverage.csv"
    inventory(root, output)
    with output.open() as handle:
        rows = {row["path"]: row for row in csv.DictReader(handle)}
    assert set(rows) == {"notes.md", "archive.zip", "read.py", "link"}
    assert rows["notes.md"]["sha256"] == hashlib.sha256(submitted).hexdigest()
    assert rows["link"]["sha256"] == hashlib.sha256(b"notes.md").hexdigest()
    assert "email-like" in rows["notes.md"]["signals"]
    assert "members=1" in rows["archive.zip"]["format_checks"]
    assert "email-like" in rows["archive.zip"]["signals"]
    assert "python-ast" in rows["read.py"]["format_checks"]
    assert "staff@example" not in output.read_text()
    assert str(tmp_path) not in output.read_text()


def test_published_handoffs_and_bench_scripts_keep_workstation_settings_local():
    import re

    root = Path(__file__).resolve().parents[1]
    files = [
        root / "docs/development/PASSATION.md",
        root / "docs/archive/host/HANDOFF-HOST.md",
        root / "docs/archive/host/HANDOFF-CASES.md",
        *sorted((root / "docs/archive/measurements/benchmark-0.4.0").glob("*")),
    ]
    profile = re.compile(r"(?i)\b[A-Z]:[/\\]+users[/\\]+[A-Z0-9._-]+[/\\]+")
    address = re.compile(r"\b(?:10\.\d+|192\.168|172\.(?:1[6-9]|2[0-9]|3[01]))\.\d+\.\d+\b")
    for path in files:
        if path.is_file():
            value = path.read_text(encoding="utf-8")
            assert not profile.search(value), path.name
            if path.suffix == ".md":
                assert not address.search(value), path.name
    archived = root / "docs/archive/measurements/benchmark-0.4.0"
    records = [
        json.loads(line)
        for line in (archived / "tle-results.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert [record["rows"] for record in records] == [1_000_000, 4_000_000, 16_000_000, 32_000_000]
    assert all(record["limit_seconds"] > 0 for record in records)


def test_browser_fixture_provenance_matches_the_build_manifest():
    root = Path(__file__).resolve().parents[1]
    assert (root / "config/forensic-browser-qa-fixtures.json").read_bytes() == (
        root / "tests/fixtures/browser-artifacts/SOURCES.json"
    ).read_bytes()


def test_local_evidence_and_developer_inputs_are_excluded_from_git_and_docker():
    root = Path(__file__).resolve().parents[1]
    local_paths = [
        "cases/client-case/source.csv",
        "plugins/private-profile.json",
        ".env",
        ".env.local",
        ".agents/skills/local/SKILL.md",
        "media/demo/node_modules/local/file.js",
        ".ruff_cache/check",
        "artifacts/validation.json",
    ]
    git = ["git", "-C", str(root), "check-ignore", "--no-index"]
    for path in local_paths:
        result = subprocess.run([*git, "--quiet", path], check=False)
        assert result.returncode == 0, path

    docker_ignore = set((root / ".dockerignore").read_text().splitlines())
    assert {"cases", "plugins", ".env", ".env.*", ".agents", "artifacts"} <= docker_ignore


def test_frozen_desktop_workflow_retains_qualification_without_publication_permissions():
    import yaml

    root = Path(__file__).resolve().parents[1]
    workflow = yaml.load(
        (root / ".github/workflows/windows.yml").read_text(encoding="utf-8"),
        Loader=yaml.BaseLoader,
    )
    assert set(workflow["on"]) == {"workflow_dispatch"}
    assert "publish_release" not in workflow["on"]["workflow_dispatch"]["inputs"]
    assert workflow["permissions"] == {"contents": "read"}
    assert "publish" not in workflow["jobs"]
    assert {"quality", "tests", "qualification", "visual", "native_storage"} <= set(
        workflow["jobs"]
    )
    assert all(
        job.get("permissions", {}).get("contents", "read") == "read"
        for job in workflow["jobs"].values()
    )
    assert not (root / ".github/workflows/publish-qualified.yml").exists()
