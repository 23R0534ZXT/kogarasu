import hashlib
import io
import os
import zipfile

import pytest
from fastapi.testclient import TestClient

from fireblade.core.case_package import export_package, import_package
from fireblade.web.memory_sources import MemorySources
from fireblade.web.server import create_app

pytestmark = pytest.mark.skipif(os.name != "posix", reason="Memory acquisition uses POSIX storage")

ISF = b'{"metadata":{"format":"6.2.0"},"symbols":{}}'


def symbol_zip(*paths):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as package:
        for name in paths:
            package.writestr(name, ISF)
    return stream.getvalue()


@pytest.fixture
def host(tmp_path):
    app = create_app(tmp_path / "cases")
    library = app.state.library.library
    case = library.create("Symbol package recipe")
    with TestClient(app) as client:
        yield client, library, case, f"/api/cases/{case['id']}/memory"


def send(client, endpoint, package, *, sha256=None, member=None, os="linux"):
    params = {"os": os, "sha256": sha256 or hashlib.sha256(package).hexdigest()}
    if member is not None:
        params["member"] = member
    return client.post(
        endpoint + "/symbols/package",
        params=params,
        content=package,
        headers={"Content-Type": "application/octet-stream"},
    )


def test_verified_package_imports_only_the_selected_family_member(host, tmp_path):
    client, library, case, endpoint = host
    package = symbol_zip("README.txt", "linux/one.json", "linux/two.json", "windows/three.json")
    response = send(client, endpoint, package)
    assert response.status_code == 200, response.text
    items = response.json()["members"]
    assert [(item["name"], item["index"]) for item in items] == [
        ("linux/one.json", 1),
        ("linux/two.json", 2),
    ]
    store = MemorySources(library.folder(case["id"]))
    assert store.list_symbols() == []
    assert store.list_sources() == []

    other_package = symbol_zip("linux/one.json", "linux/two.json")
    wrong_selection = send(client, endpoint, other_package, member=items[1]["id"])
    assert wrong_selection.status_code == 404
    assert store.list_symbols() == []

    response = send(client, endpoint, package, member=items[1]["id"])
    assert response.status_code == 201, response.text
    symbol = response.json()
    assert symbol["name"] == "two.json" and symbol["os"] == "linux"
    assert symbol["archive"]["sha256"] == hashlib.sha256(package).hexdigest()
    assert symbol["archive"]["member"] == "linux/two.json" and symbol["archive"]["index"] == 2
    assert symbol["sha256"] == hashlib.sha256(ISF).hexdigest()
    assert store.symbol_path(symbol["id"]).read_bytes() == ISF
    assert send(client, endpoint, package, member=items[1]["id"]).json() == symbol
    assert client.get(endpoint).json()["symbols"] == [symbol]
    assert store.list_sources() == []
    assert not list((store.case_folder / ".upload-staging").rglob("*.partial"))

    portable = tmp_path / "symbols.fireblade"
    export_package(library, case, [], -1, portable, include_case_files=True, include_sources=False)
    restored = import_package(library, portable)["case"]["id"]
    reopened = MemorySources(library.folder(restored))
    assert reopened.list_symbols() == [symbol]
    assert reopened.symbol_path(symbol["id"]).read_bytes() == ISF


def test_single_member_windows_package_imports_without_selection(host):
    client, _, _, endpoint = host
    response = send(client, endpoint, symbol_zip("G-1.json"), os="windows")
    assert response.status_code == 201, response.text
    assert response.json()["name"] == "G-1.json"


@pytest.mark.parametrize("problem", ["digest", "unsafe", "crc", "patched-member"])
def test_unverified_package_never_adds_symbols(host, problem):
    client, _, _, endpoint = host
    package = (
        symbol_zip("linux/kernel.json", "../outside")
        if problem == "unsafe"
        else symbol_zip("kernel.json")
    )
    if problem == "crc":
        package = package.replace(ISF, ISF.replace(b"6.2", b"9.9"))
    if problem == "patched-member":
        blob = bytearray(package)
        blob[blob.index(b"PK\x01\x02") + 8] |= 0x20
        package = bytes(blob)
    response = send(client, endpoint, package, sha256="0" * 64 if problem == "digest" else None)
    assert response.status_code == 400, response.text
    assert client.get(endpoint).json()["symbols"] == []
