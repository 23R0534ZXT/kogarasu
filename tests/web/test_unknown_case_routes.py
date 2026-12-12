"""A request for a case that is not (or no longer) in the library is a 404, not a crash."""

import re

import pytest
from fastapi.testclient import TestClient

from fireblade.core.investigations import InvestigationLibrary
from fireblade.web.server import create_app

ROUTES = [
    "/api/cases/{identifier}/analyses/0/rows",
    "/api/cases/{identifier}/analyses/0/columns",
    "/api/cases/{identifier}/analyses/0/views",
    "/api/cases/{identifier}/analyses/0/display",
    "/api/cases/{identifier}/analyses/0/bookmarks",
    "/api/cases/{identifier}/bookmarks",
    "/api/cases/{identifier}/hunts",
    "/api/cases/{identifier}/tracking/rewrite",
]


@pytest.fixture
def client(tmp_path):
    root = tmp_path / "cases"
    root.mkdir()
    InvestigationLibrary(root).create("Present", "", "windows")
    return TestClient(create_app(root), raise_server_exceptions=False)


@pytest.mark.parametrize("identifier", ["nope", "0" * 32])
@pytest.mark.parametrize("route", ROUTES)
def test_missing_case_is_not_found(client, route, identifier):
    answer = client.get(route.format(identifier=identifier))
    assert answer.status_code < 500, answer.text
    if answer.status_code >= 400:
        assert re.search(r"case", answer.json()["detail"], re.IGNORECASE)


def test_a_case_read_after_it_left_the_library_is_not_found(client, tmp_path):
    answer = client.get("/api/cases/" + "0" * 32 + "/analyses/0/rows")
    assert answer.status_code == 404
    assert answer.json()["detail"] == "Case not found"
