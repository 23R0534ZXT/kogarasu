import os
import subprocess
from pathlib import Path

import pytest

from fireblade.core import external_archives, solid_archives
from tests.core.test_import_audit_archives import extract_exact


def test_solid_cab_verifies_twenty_distinct_named_members(tmp_path, monkeypatch):
    if solid_archives._system_bsdtar() is None:
        pytest.skip("System bsdtar unavailable")
    try:
        external_archives.tool("7zz")
    except ValueError as exc:
        pytest.skip(str(exc))
    archive = Path(__file__).parents[1] / "fixtures/import-audit-archives/synthetic-solid.cab"
    expected = {f"member-{i:02}.txt": bytes([i]) * (8000 + i) for i in range(20)}

    def individual(_reader, member):
        pytest.fail(f"Solid extraction fell back to the individual reader for {member.name}")

    monkeypatch.setattr(external_archives.ExternalArchive, "open", individual)
    extract_exact(archive, tmp_path / "out", expected, kind="cab")


@pytest.mark.skipif(os.name != "posix", reason="POSIX solid archive decoder")
def test_solid_7zip_verifies_nested_members_by_name(tmp_path, monkeypatch):
    if solid_archives._system_bsdtar() is None:
        pytest.skip("System bsdtar unavailable")
    try:
        seven_zip = external_archives.tool("7zz")
    except ValueError as exc:
        pytest.skip(str(exc))

    expected = {"records/empty.csv": b""}
    for i in reversed(range(20)):
        name = f"records/group-{i % 2}/record-{i:02}.csv"
        expected[name] = f"row,{i:02}\n".encode() * 64
    for name, payload in expected.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)

    archive = tmp_path / "records.7z"
    subprocess.run(
        [seven_zip, "a", "-t7z", "-ms=on", str(archive), "records"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )

    def individual(_reader, member):
        pytest.fail(f"Solid extraction fell back to the individual reader for {member.name}")

    monkeypatch.setattr(external_archives.ExternalArchive, "open", individual)
    extract_exact(archive, tmp_path / "out", expected, kind="7zip")
