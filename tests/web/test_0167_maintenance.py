"""Maintenance regressions verified on disposable cases and original source bytes."""

import hashlib
from collections import Counter
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient

from fireblade.web.server import create_app


@pytest.fixture
def external_case(tmp_path, monkeypatch):
    drive = tmp_path / "volumes" / "External"
    drive.mkdir(parents=True)
    monkeypatch.setenv("FIREBLADE_IMPORT_STORAGE", str(drive.parent))
    source = tmp_path / "acquisition.zip"
    with ZipFile(source, "w") as archive:
        archive.writestr(
            "records.csv",
            "Timestamp,Host,Message\n"
            "2026-10-12T10:00:00Z,WK-01,First event\n"
            "2026-10-12T10:01:00Z,WK-01,Second event\n",
        )
    with TestClient(create_app(tmp_path / "cases"), raise_server_exceptions=False) as http:
        library = http.app.state.library
        identifier = library.create_case("External case")["id"]
        library.import_source(identifier, source, organization="files", destination="External")
        yield http, library, identifier, source


def test_external_archive_receipt_and_description_survive_portable_handoff(external_case):
    http, library, identifier, source = external_case
    base = f"/api/cases/{identifier}"
    information = http.get(base + "/information").raise_for_status().json()
    assert len(information["archives"]) == 1
    receipt = information["archives"][0]
    assert receipt["name"] == "acquisition.zip"
    assert receipt["sha256"] == hashlib.sha256(source.read_bytes()).hexdigest()
    assert receipt["size"] == source.stat().st_size
    information = (
        http.put(
            base + "/information",
            json={
                "revision": information["revision"],
                "analyst": "Case analyst",
                "descriptions": {receipt["key"]: "Records acquired on an external destination."},
            },
        )
        .raise_for_status()
        .json()
    )
    draft = http.post(base + "/report-drafts", json={}).raise_for_status().json()
    assert "Records acquired on an external destination." in draft["body"]
    library.export_package(identifier)
    copied = library.import_package(library.package_file(identifier))["id"]
    after = http.get(f"/api/cases/{copied}/information").raise_for_status().json()
    assert after["archives"] == information["archives"]


@pytest.mark.parametrize("sparse", (False, True))
def test_external_source_time_correlations_survive_combined_layout(
    external_case, monkeypatch, sparse
):
    from fireblade.core import collection_organization

    http, library, identifier, _source = external_case
    if sparse:
        monkeypatch.setattr(collection_organization, "MAX_COLUMNS", 1)
    for row in (1, 2):
        library.row_mark(identifier, 0, row, "H", "High", "")
    url = f"/api/cases/{identifier}/graph/correlations"
    before = http.get(url).raise_for_status().json()
    assert Counter(edge["relation"] for edge in before["edges"])["same_host_sequence"] == 1
    library.reorganize(identifier, "combined")
    after = http.get(url).raise_for_status().json()
    assert Counter(edge["relation"] for edge in after["edges"])["same_host_sequence"] == 1
    assert {edge["id"] for edge in after["edges"]} == {edge["id"] for edge in before["edges"]}


@pytest.mark.parametrize(
    ("suffix", "payload"),
    [
        ("/analyses/0/display", {"widths": ["bad"]}),
        ("/analyses/0/views", {"name": ["bad"], "view": {}}),
        ("/analyses/0/rules", {"rules": [None]}),
        ("/analyses/0/profiles", {"name": ["bad"]}),
        ("/report", {"limit": None}),
        ("/coverage", {"expected": []}),
        ("/actions", {"title": ["bad"]}),
    ],
)
def test_invalid_command_values_are_refused_without_server_errors(external_case, suffix, payload):
    http, library, identifier, source = external_case
    digest = hashlib.sha256(source.read_bytes()).digest()
    response = http.post(f"/api/cases/{identifier}" + suffix, json=payload)
    assert response.status_code in (400, 422), response.text
    assert response.json()["detail"]
    assert hashlib.sha256(source.read_bytes()).digest() == digest
    assert library.rows(identifier, 0)["total"] == 2
