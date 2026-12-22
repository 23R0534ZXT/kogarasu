import hashlib
import os
import subprocess
import tarfile
from pathlib import Path

import pytest

from fireblade.core import catscale, external_archives, solid_archives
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


@pytest.mark.skipif(os.name != "posix", reason="POSIX solid archive decoder")
def test_catscale_nested_solid_7zip_verifies_named_members_without_restarting_decoder(
    tmp_path, monkeypatch
):
    if solid_archives._system_bsdtar() is None:
        pytest.skip("System bsdtar unavailable")
    try:
        seven_zip = external_archives.tool("7zz")
    except ValueError as exc:
        pytest.skip(str(exc))

    inputs = tmp_path / "inputs"
    inputs.mkdir()
    expected = {}
    for number in range(24):
        name = f"capture-{number:02d}.bin"
        data = bytes([0, number]) * (4096 + number)
        (inputs / name).write_bytes(data)
        expected[name] = (len(data), hashlib.sha256(data).hexdigest())
    solid = tmp_path / "nested.7z"
    subprocess.run(
        [seven_zip, "a", "-t7z", "-ms=on", str(solid), "*.bin"],
        cwd=inputs,
        check=True,
        capture_output=True,
    )
    archive = tmp_path / "catscale_fixture.tar.gz"
    with tarfile.open(archive, "w:gz") as outer:
        outer.add(solid, arcname="catscale_out/System_Info/nested.7z")

    individual_opens = []
    open_member = external_archives.ExternalArchive.open

    def observe(reader, member):
        individual_opens.append(member.name)
        return open_member(reader, member)

    monkeypatch.setattr(external_archives.ExternalArchive, "open", observe)
    output = tmp_path / "parsed"
    output.mkdir()
    report = catscale.parse(archive, output)
    assert not report["warnings"]
    assert report["inventoried"] == len(expected)
    actual = {
        item["path"].rsplit("!/", 1)[-1]: (item["size"], item["sha256"])
        for item in report["members"]
        if item["status"] == "inventoried"
    }
    assert actual == expected
    assert individual_opens == [], "A solid stream must not be decoded again for each member"

    monkeypatch.setattr(solid_archives, "_system_bsdtar", lambda kind=None: None)
    fallback = tmp_path / "fallback"
    fallback.mkdir()
    fallback_report = catscale.parse(archive, fallback)
    assert sorted(individual_opens) == sorted(expected)
    assert fallback_report["members"] == report["members"]
    for fast, slow in zip(report["outputs"], fallback_report["outputs"], strict=True):
        assert Path(fast["csv"]).read_bytes() == Path(slow["csv"]).read_bytes()
