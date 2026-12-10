"""A folder sent from the browser keeps its tree; a path that tries to leave is refused."""

import io
import os
from pathlib import Path
from urllib.parse import quote

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from fireblade.web.server import _store_upload, create_app


class _Sent:
    """The part of an UploadFile this function reads."""

    def __init__(self, name, data=b"bytes"):
        self.filename = name
        self.file = io.BytesIO(data)


def test_a_folder_upload_rebuilds_the_path_inside_evidence(tmp_path):
    case = tmp_path / "case"
    case.mkdir()
    target = _store_upload(case, _Sent("a.evtx", b"one"), relative="Collection/C/Windows/a.evtx")
    assert target == case / "evidence" / "Collection" / "C" / "Windows" / "a.evtx"
    assert target.read_bytes() == b"one"
    with pytest.raises(HTTPException) as duplicate:
        _store_upload(case, _Sent("a.evtx", b"two"), relative="Collection/C/Windows/a.evtx")
    assert duplicate.value.status_code == 409
    assert target.read_bytes() == b"one"


def test_a_relative_path_may_not_leave_the_case(tmp_path):
    case = tmp_path / "case"
    case.mkdir()
    with pytest.raises(HTTPException):
        _store_upload(case, _Sent("passwd"), relative="../../etc/passwd")
    with pytest.raises(HTTPException):
        _store_upload(case, _Sent("x"), relative="..")
    assert not (case / "evidence").exists() or not any((case / "evidence").iterdir())


@pytest.mark.skipif(os.name != "nt", reason="Windows Win32 path resolution")
def test_sibling_mkdir_during_windows_upload_path_resolution(tmp_path, monkeypatch):
    import ntpath

    case = tmp_path / "case"
    evidence = case / "evidence"
    common = evidence / "collection" / "WDI"
    common.mkdir(parents=True)
    shared = common / "{86432a0b-3c7d-4ddf-a89c-172faa90485d}"
    parent = shared / "{3d8aa33f-ae8f-46e8-a97e-95c3d0ea6710}"
    real = ntpath._getfinalpathname
    winerrors = []

    def sibling_mkdir(path):
        try:
            return real(path)
        except OSError as exc:
            if Path(path) == parent:
                winerrors.append(exc.winerror)
                if not shared.exists():
                    # Interleave a sibling's mkdir between real kernel lookups of
                    # the still-missing parent (PATH_NOT_FOUND -> FILE_NOT_FOUND).
                    shared.mkdir()
            raise

    monkeypatch.setattr(ntpath, "_getfinalpathname", sibling_mkdir)
    target = parent / "snapshot.etl"
    result = _store_upload(case, _Sent(target.name), str(target.relative_to(evidence)))
    assert 3 in winerrors and 2 in winerrors
    assert result == target and target.read_bytes() == b"bytes"


@pytest.mark.skipif(os.name != "nt", reason="Windows extended namespace")
def test_extended_upload_parent_requires_a_matching_physical_ancestor(tmp_path):
    from fireblade.web.server import _resolved_upload_parent_inside

    evidence = tmp_path / "evidence"
    evidence.mkdir()
    extended = Path("\\\\?\\" + str(tmp_path.resolve()))
    assert _resolved_upload_parent_inside(extended / "evidence" / "new", evidence.resolve())
    assert not _resolved_upload_parent_inside(extended / "elsewhere" / "new", evidence.resolve())


def test_a_plain_upload_preserves_its_basename_at_a_distinct_path(tmp_path):
    case = tmp_path / "case"
    case.mkdir()
    (case / "evidence").mkdir()
    (case / "evidence" / "a.csv").write_bytes(b"old")
    target = _store_upload(case, _Sent("a.csv", b"new"))
    assert target.name == "a.csv" and target.parent != case / "evidence"
    assert target.read_bytes() == b"new"
    assert (case / "evidence" / "a.csv").read_bytes() == b"old"


def test_streamed_folder_member_is_atomic_and_retries_in_the_same_batch(tmp_path):
    with TestClient(create_app(tmp_path / "cases")) as client:
        case_id = client.post("/api/cases", json={"name": "stream"}).json()["id"]
        endpoint = f"/api/cases/{case_id}/upload-folder-stream"
        relative = "collecté/C/Windows/System.evtx"
        data = b"ABCD" * (512 * 1024)
        params = {"batch": "upload-" + "0" * 32, "size": len(data)}
        headers = {
            "X-Kogarasu-Relative": quote(relative),
            "Content-Type": "application/octet-stream",
        }

        def send(body):
            return client.post(endpoint, params=params, headers=headers, content=body)

        assert send(data[:-1]).status_code == 400
        assert not list(tmp_path.rglob("*.partial"))
        assert not list(tmp_path.rglob("System.evtx"))
        published = send(data).raise_for_status().json()
        target = Path(published["path"])
        assert target == Path(published["root"]) / "C" / "Windows" / "System.evtx"
        assert Path(published["root"]).name == "collecté"
        assert send(data).raise_for_status().json() == published
        assert send(data[::-1]).status_code == 409
        assert target.read_bytes() == data
        headers["X-Kogarasu-Relative"] = quote("../escape")
        assert send(data).status_code == 400
        assert not list(tmp_path.rglob("*.partial"))


def test_small_member_batch_keeps_paths_and_recovers_a_partial_retry(tmp_path):
    with TestClient(create_app(tmp_path / "cases")) as client:
        case_id = client.post("/api/cases", json={"name": "small files"}).json()["id"]
        endpoint = f"/api/cases/{case_id}/upload-folder-batch"
        batch = "upload-" + "7" * 32

        def send(rows):
            fields = [("batch", (None, batch))]
            for path, data in rows:
                fields.extend([("relatives", (None, path)), ("files", ("entry.bin", data))])
            return client.post(endpoint, files=fields)

        first = [("collecté/logs/a.bin", b"alpha"), ("collecté/hosts/a.bin", b"beta")]
        response = send(first).raise_for_status().json()
        root = Path(response["root"])
        assert response == {"batch": batch, "root": str(root), "count": 2}
        assert (root / "logs/a.bin").read_bytes() == b"alpha"
        assert (root / "hosts/a.bin").read_bytes() == b"beta"
        retry = [("collecté/empty.bin", b""), ("collecté/logs/a.bin", b"different")]
        assert send(retry).status_code == 409
        assert (root / "empty.bin").read_bytes() == b""
        assert (root / "logs/a.bin").read_bytes() == b"alpha"
        assert send([retry[0], first[0]]).raise_for_status().json() == response
        assert not list(tmp_path.rglob("*.partial"))

        group = [(f"collecté/logs/tiny-{i}", b"x") for i in range(127)]
        group.append(("collecté/logs/medium", bytes(1024**2)))
        assert send(group).raise_for_status().json()["count"] == 128
        assert (root / "logs/medium").stat().st_size == 1024**2
        invalid = [
            [("collecté/new.bin", b"ok"), ("../outside.bin", b"bad")],
            [("collecté/new.bin", b"ok"), ("other/new.bin", b"bad")],
            [("collecté/new.bin", b"ok"), ("collecté/new.bin", b"same name")],
            [("missing-folder", b"unnested")],
            [("collecté/oversize", bytes(1024**2 + 1))],
            [(f"collecté/{i}.bin", b"") for i in range(129)],
            [(f"collecté/too-many-bytes-{i}", bytes(1024**2)) for i in range(5)],
        ]
        for rows in invalid:
            assert 400 <= send(rows).status_code < 500
        assert not (root / "new.bin").exists()
        assert not (root / "oversize").exists()
        assert send([("collecté/big", bytes(5 * 1024**2))]).status_code == 400
        assert not (root / "big").exists()
