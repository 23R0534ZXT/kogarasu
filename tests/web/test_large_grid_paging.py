"""Natural-order pages and narrow wire windows must not materialize the whole grid."""

import csv

import pytest

from fireblade.core.investigations import InvestigationLibrary
from fireblade.web.service import Library


@pytest.fixture
def grid(tmp_path):
    root = tmp_path / "cases"
    identifier = InvestigationLibrary(root).create("Large grid", "", "windows")["id"]
    source = tmp_path / "large.csv"
    with source.open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["Date", "Name", "Empty"])
        writer.writerows(
            ("2026-01-01", "odd" if row % 2 else "even", "") for row in range(1, 50001)
        )
    library = Library(root)
    try:
        library.import_source(identifier, source)
        yield library, identifier
    finally:
        library.close()


def test_deep_natural_order_page_does_not_build_a_sort_index(grid, monkeypatch):
    library, identifier = grid
    case = library._case_for(identifier, 0)

    def forbidden(*args, **kwargs):
        pytest.fail("Natural row-ID scrolling should not materialize a sorted order")

    monkeypatch.setattr(case, "page", forbidden)
    result = library.rows(identifier, 0, offset=49_980, limit=200, columns=[2])
    assert result["total"] == 50000
    assert result["projection"] == [0, 2]
    assert result["rows"] == [[i, "odd" if i % 2 else "even"] for i in range(49981, 50001)]


def test_exact_filtered_count_reused_but_bookmark_revision_invalidates(grid, monkeypatch):
    library, identifier = grid
    case = library._case_for(identifier, 0)
    calls = []
    original = case.count

    def counted(view):
        calls.append(view.bookmarks_only)
        return original(view)

    monkeypatch.setattr(case, "count", counted)
    assert library.rows(identifier, 0, search="odd")["total"] == 25000
    assert library.rows(identifier, 0, search="odd", offset=400)["total"] == 25000
    assert calls == [False]
    assert library.rows(identifier, 0, bookmarks_only=True)["total"] == 0
    library.bookmark(identifier, 0, 1, "Review")
    assert library.rows(identifier, 0, bookmarks_only=True)["total"] == 1
    assert calls == [False, True, True]
    assert library.empty_columns(identifier, 0) == [3]
    assert library.empty_columns(identifier, 0) == [3]


def test_projected_wide_rows_keep_rules_on_hidden_fields(tmp_path):
    root = tmp_path / "cases"
    identifier = InvestigationLibrary(root).create("Wide grid", "", "windows")["id"]
    source = tmp_path / "wide.csv"
    with source.open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow([f"Field_{i}" for i in range(200)])
        writer.writerow([f"value_{i}" for i in range(200)])
    library = Library(root)
    try:
        library.import_source(identifier, source)
        result = library.rows(identifier, 0, columns=[200, 1])
        assert result["projection"] == [0, 200, 1]
        assert result["rows"] == [[1, "value_199", "value_0"]]
        library.save_rules(identifier, 0, [{"column": 199, "operator": "eq", "value": "value_199"}])
        result = library.rows(identifier, 0, columns=[1])
        assert result["rows"] == [[1, "value_0"]]
        assert result["styles"] == {"1": [0]}
    finally:
        library.close()


def test_empty_columns_in_outline_use_all_open_leaves_and_skip_collapsed_ancestors(tmp_path):
    root = tmp_path / "cases"
    identifier = InvestigationLibrary(root).create("Grouped columns")["id"]
    source = tmp_path / "groups.csv"
    with source.open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["Language", "Kind", "Details", "SHA1", "AlwaysEmpty"])
        writer.writerows(("65535", "Driver", "", "", "") for _ in range(250))
        writer.writerow(["65535", "Driver", "", "late-sha1", ""])
        writer.writerow(["65535", "Application", "app", "", ""])
        writer.writerow(["1033", "Driver", "other", "", ""])
    library = Library(root)
    try:
        library.import_source(identifier, source)
        groups = [0, 1]
        driver = ["65535", "Driver"]
        application = ["65535", "Application"]
        open_branches = [["65535"], driver, ["1033", "Driver"]]
        page = library.rows(identifier, 0, groups=groups, branches=open_branches, limit=200)
        assert page["page_total"] > 200
        assert all(not row[4] for row in page["rows"])
        assert library.empty_columns(
            identifier, 0, {"groups": groups, "outline": {"branches": open_branches}}
        ) == [3, 5]
        assert library.empty_columns(
            identifier,
            0,
            {"groups": groups, "outline": {"branches": [*open_branches, application]}},
        ) == [5]
        assert library.empty_columns(
            identifier,
            0,
            {"groups": groups, "outline": {"expanded": True, "branches": [["65535"]]}},
        ) == [4, 5]
    finally:
        library.close()
