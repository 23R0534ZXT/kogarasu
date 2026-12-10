"""A folder sent from the browser keeps its tree; a path that tries to leave is refused."""

import io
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
