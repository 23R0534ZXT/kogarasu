"""Timeline column operations apply before paging and to the verified export."""

import csv
import io
import json

from fastapi.testclient import TestClient

from fireblade.core.investigations import InvestigationLibrary
from fireblade.web.server import create_app


def test_timeline_column_filters_and_sort_share_the_full_result(tmp_path):
    root = tmp_path / "cases"
    case = InvestigationLibrary(root).create("Timeline column exercise")["id"]
    route = f"/api/cases/{case}"
    source = tmp_path / "Zeta.csv"
    source.write_text("Timestamp,Description\n" + "2026-01-01T00:00:00Z,Background event\n" * 260)
    alpha = tmp_path / "Alpha.csv"
    alpha.write_text(
        "Timestamp,Description\n"
        "1969-12-31T23:59:59.999999999Z,Target event\n"
        "2026-01-01T01:00:00.000000001+01:00,Target event\n"
        "2026-01-02T00:00:00Z,Target event\n"
    )
    with TestClient(create_app(root)) as browser:
        for path in (source, alpha):
            browser.post(
                route + "/import", json={"source": str(path), "organization": "files"}
            ).raise_for_status()
        browser.post(
            route + "/analyses/1/bookmark", json={"row_id": 3, "note": "Review ready"}
        ).raise_for_status()

        reverse = {"sort": "row", "descending": True, "rows_only": True}
        page = browser.get(route + "/timeline", params=reverse).raise_for_status().json()
        assert page["count"] == 263 and len(page["rows"]) == 250
        assert [row[1] for row in page["rows"][:2]] == [260, 259]
        assert "histogram" not in page and "extent" not in page

        filters = {"analysis": " ALPHA ", "summary": " target EVENT ", "note": "REVIEW", "row": "3"}
        params = {"column_filters": json.dumps(filters), "sort": "analysis"}
        selected = browser.get(route + "/timeline", params=params).raise_for_status().json()
        assert [row[1] for row in selected["rows"]] == [3]
        assert selected["count"] == selected["extent"]["rows"] == 1
        assert sum(row[2] for row in selected["histogram"]["rows"]) == 1
        grouped = (
            browser.get(route + "/timeline", params={**params, "groups": "analysis"})
            .raise_for_status()
            .json()
        )
        assert grouped["groups"] == [["1", 1]]

        date = {"column_filters": json.dumps({"date": "23:59:59.999999999Z"})}
        dated = browser.get(route + "/timeline", params=date).raise_for_status().json()
        assert [(row[0], row[1]) for row in dated["rows"]] == [(1, 1)]

        export = browser.get(
            route + "/timeline/export",
            params={
                "column_filters": json.dumps({"analysis": "alpha"}),
                "sort": "row",
                "descending": True,
            },
        ).raise_for_status()
        values = list(csv.reader(io.StringIO(export.content.decode("utf-8-sig"))))
        assert [row[3] for row in values[1:]] == ["3", "2", "1"]
        assert (
            export.headers["X-Fireblade-Written"] == export.headers["X-Fireblade-Expected"] == "3"
        )

        assert browser.get(route + "/timeline", params={"sort": "bogus"}).status_code == 400
        assert browser.get(route + "/timeline", params={"column_filters": "[]"}).status_code == 400
