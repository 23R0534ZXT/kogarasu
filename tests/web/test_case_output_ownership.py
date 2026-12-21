"""Managed storage uses full case IDs and still recognizes real historical packages."""

import base64
import json
from pathlib import Path
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient

from fireblade.core.case_destruction import outside_entries
from fireblade.core.case_storage import archive_and_release
from fireblade.web.server import create_app
from fireblade.web.service import Library


@pytest.fixture
def library(tmp_path):
    service = Library(tmp_path / "cases")
    try:
        yield service
    finally:
        service.close()


def test_two_cases_keep_their_own_export_and_storage_archive(library):
    for name in ("Network inventory", "Calendar inventory"):
        case_id = library.create_case(name)["id"]
        exported = library.export_package(case_id)
        package = library.package_file(case_id)
        assert package == library.root / "exports" / f"{case_id}.fireblade"
        assert exported["name"] == package.name
        with ZipFile(package) as reader:
            assert json.loads(reader.read("manifest.json"))["case"]["id"] == case_id
        archive = Path(library.archive_case(case_id)["archive"])
        assert archive == library.root / "archives" / f"{case_id}.fireblade-archive.zip"
        assert set(outside_entries(library.root, case_id)) == {package, archive}
        assert library.restore_case(case_id)["name"] == f"{name} (import)"


def test_legacy_package_download_and_archived_case_remain_available(library):
    case_id = library.create_case("Historical survey")["id"]
    library.export_package(case_id)
    old_package = library.root / "exports" / f"{case_id[:8]}.fireblade"
    library.package_file(case_id).rename(old_package)
    old_archive = library.root / "archives" / f"{case_id[:8]}.fireblade-archive.zip"
    old_archive.parent.mkdir()
    archive_and_release(library.library, case_id, old_archive)
    assert library.package_file(case_id) == old_package
    with TestClient(create_app(library.root)) as client:
        response = client.get(f"/api/cases/{case_id}/package/download")
        assert response.status_code == 200 and response.content == old_package.read_bytes()
    assert set(outside_entries(library.root, case_id)) == {old_archive, old_package}
    assert library.restore_case(case_id)["name"] == "Historical survey (import)"
    assert old_archive.is_file() and old_package.is_file()


def test_stored_photo_has_a_case_owner_and_survives_driver_path_translation(library, tmp_path):
    case_id = library.create_case("Asset handoff")["id"]
    photo = tmp_path / "asset.png"
    photo.write_bytes(
        base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aYoYAAAAASUVORK5CYII="
        )
    )
    stored = library.store_destruction_attachments(case_id, [photo])["attachments"]
    annex = library.root / "certificates" / f"annex-{case_id}"
    assert Path(stored[0]["path"]) == annex / stored[0]["relative"]
    assert outside_entries(library.root, case_id) == [annex]
    # The case Host sends the pathname from its own mount to the Driver.
    stored[0]["path"] = str(Path("/data/cases/certificates") / annex.name / stored[0]["relative"])
    old_annex = library.root / "certificates" / f"annex-{case_id[:8]}"
    old_annex.mkdir()
    legacy_photo = old_annex / "old-photo.png"
    legacy_photo.write_bytes(photo.read_bytes())
    result = library.destroy(case_id, "quick", confirmation="Asset handoff", attachments=stored)
    certificate = Path(result["certificate"])
    assert certificate.name.endswith(f"-{case_id}.html")
    assert base64.b64encode(photo.read_bytes()).decode() in certificate.read_text()
    assert legacy_photo.is_file() and not annex.exists()


def test_driver_keeps_unassigned_legacy_photos_until_the_operator_moves_them(tmp_path):
    import os
    from unittest.mock import Mock

    from fireblade.web.agency import Agency, Docker, VolumeIsolationError

    docker = Mock(spec=Docker)
    docker.run.return_value = ""
    agency = Agency(
        tmp_path / "volumes",
        tmp_path / "certificates",
        docker=docker,
        # This checks annex preservation with mock Docker, including hosts
        # without POSIX ownership APIs. Keep the real owner where supported.
        case_uid=os.getuid() if hasattr(os, "getuid") else None,
        case_gid=os.getgid() if hasattr(os, "getgid") else None,
    )
    case_id = agency.create("Training archive")["id"]
    volume = agency.volumes.library(case_id)
    old_annex = volume / "certificates" / f"annex-{case_id[:8]}"
    old_annex.mkdir(parents=True)
    photo = old_annex / "photo.png"
    photo.write_bytes(b"historic capture")
    with pytest.raises(VolumeIsolationError, match="Preserve or move"):
        agency.destroy(case_id, {"confirmation": "Training archive", "method": "quick"})
    assert agency.volumes.has(case_id) and photo.is_file()
    old_annex.rename(tmp_path / "preserved-annex")
    result = agency.destroy(case_id, {"confirmation": "Training archive", "method": "quick"})
    assert result["status"] == "complete" and not volume.exists()
    assert (tmp_path / "preserved-annex" / "photo.png").is_file()


def test_host_portable_case_keeps_closed_only_desktop_analysis(library, tmp_path):
    from fireblade.core.engine import Case
    from fireblade.core.models import AnalysisSnapshot, View
    from fireblade.core.sessions import read_session

    data = library.create_case("Closed desktop analysis")
    case_id = data["id"]
    source = tmp_path / "inventory.csv"
    source.write_text("Asset\nWorkstation\n", encoding="utf-8")
    database = library.library.folder(case_id) / "inventory.timeline"
    case = Case(database)
    try:
        info = case.import_csv(source)
        case.bookmark(1, "Reviewed")
    finally:
        case.close()
    snapshot = AnalysisSnapshot(
        str(database), info, View(search="Workstation"), b"closed-layout", {"widths": {"0": 220}}
    )
    library.library.save(
        case_id, [], -1, [], None, library.library.read(case_id)["revision"], closed=[snapshot]
    )
    library.export_package(case_id)
    restored = library.import_package(library.package_file(case_id))
    saved = library.library.read(restored["id"])
    opened, active, closed = read_session(library.library.session_path(saved), with_closed=True)
    assert opened == [] and active == -1 and len(closed) == 1
    assert closed[0].view.search == "Workstation"
    assert closed[0].header_state == b"closed-layout"
    assert closed[0].web_display == {"widths": {"0": 220}}
    case = Case(closed[0].path, read_only=True)
    try:
        assert case.bookmarks() == {1: "Reviewed"}
        assert case.page(View()) == [(1, "Workstation")]
    finally:
        case.close()
