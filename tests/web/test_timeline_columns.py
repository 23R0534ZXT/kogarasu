"""Timeline column operations apply before paging and to the verified export."""

import csv
import io
import json
import time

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


def test_a_warm_timeline_index_reflects_bookmark_edits_on_the_exact_source(tmp_path):
    root = tmp_path / "cases"
    case = InvestigationLibrary(root).create("Timeline bookmark ledger")["id"]
    route = f"/api/cases/{case}"
    source = tmp_path / "events.csv"
    source.write_text("Timestamp,Description\n2026-01-02T00:00:00Z,Timeline review\n")
    endpoint = route + "/analyses/0/bookmark"
    with TestClient(create_app(root)) as browser:
        browser.post(
            route + "/import", json={"source": str(source), "organization": "files"}
        ).raise_for_status()
        warmed = browser.get(route + "/timeline").raise_for_status().json()
        assert warmed["rows"][0][5:7] == ["", False]
        changed = {"row_id": 1, "note": "Reviewed source", "recorded_path": "different-source"}
        assert browser.post(endpoint, json=changed).status_code == 400
        assert browser.get(route + "/analyses/0/bookmarks").json()["bookmarks"] == []

        record = {"row_id": 1, "recorded_path": warmed["sources"][0]["recorded_path"]}
        browser.post(endpoint, json={**record, "note": "Reviewed source"}).raise_for_status()
        filtered = (
            browser.get(
                route + "/timeline",
                params={"bookmarks": True, "column_filters": '{"note":"Reviewed source"}'},
            )
            .raise_for_status()
            .json()
        )
        assert filtered["rows"][0][5:7] == ["Reviewed source", True]
        export = browser.get(
            route + "/timeline/export", params={"bookmarks": True}
        ).raise_for_status()
        assert export.headers["X-Fireblade-Written"] == "1"
        assert b"Reviewed source" in export.content

        browser.post(endpoint, json={**record, "mode": "clear_note"}).raise_for_status()
        groups = (
            browser.get(route + "/timeline", params={"groups": "bookmark"})
            .raise_for_status()
            .json()
        )
        assert groups["groups"] == [["Bookmarked", 1]]
        current = browser.get(route + "/timeline").raise_for_status().json()
        assert current["rows"][0][5:7] == ["", True]
        browser.post(endpoint, json=record).raise_for_status()
        emptied = (
            browser.get(route + "/timeline", params={"bookmarks": True}).raise_for_status().json()
        )
        assert emptied["count"] == 0


def test_timeline_build_allows_published_grid_reads_until_it_finishes(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from fireblade.core.timeline import TimelineStore

    root = tmp_path / "cases"
    case_id = InvestigationLibrary(root).create("Background timeline")["id"]
    endpoint = f"/api/cases/{case_id}"
    source = tmp_path / "events.csv"
    source.write_text("Timestamp,Description\n2026-01-01T00:00:00Z,Still available\n")
    started, release = Event(), Event()
    original = TimelineStore.build

    def hold_build(self, *args, **kwargs):
        started.set()
        assert release.wait(10)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(TimelineStore, "build", hold_build)
    with TestClient(create_app(root)) as browser, ThreadPoolExecutor(max_workers=1) as pool:
        browser.post(
            endpoint + "/import", json={"source": str(source), "organization": "files"}
        ).raise_for_status()
        native = endpoint + "/analyses/0/rows"
        browser.get(native).raise_for_status()  # Keep a real grid handle open, as in the UI.
        job = (
            browser.post(
                endpoint + "/tasks", json={"kind": "timeline", "params": {"rebuild": True}}
            )
            .raise_for_status()
            .json()["job"]
        )
        try:
            assert started.wait(5)
            visible = pool.submit(browser.get, native, params={"search": "Still available"})
            assert visible.result(3).raise_for_status().json()["total"] == 1
            assert browser.get(f"/api/tasks/{job}").raise_for_status().json()["status"] == "running"
        finally:
            release.set()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            result = browser.get(f"/api/tasks/{job}").raise_for_status().json()
            if result["status"] != "running":
                break
            time.sleep(0.02)
        assert result["status"] == "done", result
        assert result["result"]["count"] == 1
        assert "Still available" in result["result"]["rows"][0][4]
