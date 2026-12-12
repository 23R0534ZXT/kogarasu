"""A filter value the analyst is still typing is refused with a reason, never a server error."""

import pytest
from fastapi.testclient import TestClient

from fireblade.core.investigations import InvestigationLibrary
from fireblade.web.server import create_app

TABLE = "Name,Count,When\nalpha,1,2026-01-01\nbeta,12,2026-02-01\n"


@pytest.fixture
def grid(tmp_path):
    root = tmp_path / "cases"
    root.mkdir()
    identifier = InvestigationLibrary(root).create("Filters", "", "windows")["id"]
    client = TestClient(create_app(root), raise_server_exceptions=False)
    answer = client.post(
        f"/api/cases/{identifier}/upload",
        params={"organization": "files"},
        files={"file": ("table.csv", TABLE.encode(), "text/csv")},
    )
    assert answer.status_code == 200, answer.text
    return client, f"/api/cases/{identifier}/analyses/0"


@pytest.mark.parametrize(
    ("value", "reason"),
    [
        ("0:regex:[a-", "regular expression"),
        ("0:regex:(?<=a)l", "regular expression"),
        ("1:gt:abc", "number"),
        ("1:le:", "number"),
        ("1:ge:1,5", "number"),
        ("1:lt:1e99", "number"),
        ("0:expression:nope", "expression"),
    ],
)
def test_invalid_filter_operand_is_a_clear_refusal(grid, value, reason):
    client, analysis = grid
    for route in ("rows", "export"):
        answer = client.get(f"{analysis}/{route}", params={"filter": value})
        assert answer.status_code == 400, (route, answer.text)
        assert reason.casefold() in answer.json()["detail"].casefold()


@pytest.mark.parametrize(
    ("value", "names"),
    [
        ("0:regex:^b", ["beta"]),
        ("1:gt: 2 ", ["beta"]),
        ("1:ge:1e0", ["alpha", "beta"]),
        ("1:lt:-1.5", []),
        ("2:after:not a date", []),
    ],
)
def test_valid_filter_operands_still_select_rows(grid, value, names):
    client, analysis = grid
    answer = client.get(f"{analysis}/rows", params={"filter": value})
    assert answer.status_code == 200, answer.text
    assert [row[1] for row in answer.json()["rows"]] == names


@pytest.mark.parametrize("route", ["column-stats", "column-values"])
def test_column_tools_refuse_an_invalid_filter_in_their_context(grid, route):
    client, analysis = grid
    context = {"filters": [[0, "regex", "[a-"]]}
    # The values of a column ignore that column's own filter: ask for another one.
    answer = client.post(f"{analysis}/{route}", json={"column": 1, "context": context})
    assert answer.status_code == 400, answer.text
    assert "regular expression" in answer.json()["detail"]
