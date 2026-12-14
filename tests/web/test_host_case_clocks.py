import json

import httpx
from fastapi.testclient import TestClient

from fireblade.core.investigations import InvestigationLibrary
from fireblade.web.server import create_app


def test_case_display_zone_is_validated_persisted_and_defaults_legacy_cases_to_utc(tmp_path):
    root = tmp_path / "cases"
    with TestClient(create_app(root)) as browser:
        created = (
            browser.post("/api/cases", json={"name": "Paris", "display_timezone": "Europe/Paris"})
            .raise_for_status()
            .json()
        )
        assert created.get("display_timezone") == "Europe/Paris"
        assert (
            browser.post(
                "/api/cases", json={"name": "Bad zone", "display_timezone": "UTC+9?"}
            ).status_code
            == 400
        )
        library = InvestigationLibrary(root)
        assert library.read(created["id"])["display_timezone"] == "Europe/Paris"
        legacy = library.create("Legacy")
        manifest = library.folder(legacy["id"]) / "case.json"
        data = json.loads(manifest.read_text())
        data.pop("display_timezone", None)
        manifest.write_text(json.dumps(data))
        assert browser.get("/api/cases/" + legacy["id"]).json().get("display_timezone") == "UTC"


def test_case_clock_controls_show_an_exact_conversion_and_edit_a_note(server):
    from _audit import command
    from _browser import browser_page
    from conftest import make_case

    base, _, evidence = server
    make_case(server, "Clock setup")
    with browser_page(base, "Clock setup", wait_rows=False) as page:
        command(page, "new-case")
        page.fill("#case-name", "Two case clocks")
        control = page.get_by_label("Display time zone", exact=True)
        assert control.count() == 1
        control.fill("America/New_York")
        page.click("#case-confirm")
        page.wait_for_function(
            "document.getElementById('casecombo-label').innerText === 'Two case clocks'"
        )
        case = page.evaluate("state.openCase.id")
        source = evidence / "case-clocks.csv"
        source.write_text("Timestamp,Description\n2026-07-02 01:00:00.123456789,Local clock\n")
        httpx.post(
            f"{base}/api/cases/{case}/import", json={"source": str(source)}, timeout=30
        ).raise_for_status()
        page.reload()
        page.get_by_text("Two case clocks", exact=True).first.dblclick()
        page.click("#tab-timeline")
        page.get_by_text("Source clocks", exact=True).click()
        zone = page.get_by_label("Time zone for case-clocks.csv", exact=True)
        zone.fill("Europe/Paris")
        zone.press("Tab")
        preview = page.locator(".clock-preview")
        preview.get_by_text("2026-07-02 01:00:00.123456789", exact=True).wait_for()
        preview.get_by_text("2026-07-01 23:00:00.123456789Z", exact=True).wait_for()
        preview.get_by_text("2026-07-01 19:00:00.123456789-04:00", exact=True).wait_for()
        page.get_by_text("Source clocks", exact=True).click()
        row = page.locator("#timeline-rows tr[data-tl-row='1']")
        assert "2026-07-01 19:00:00.123456789-04:00" in row.inner_text()
        row.locator("td").last.dblclick()
        page.fill("#timeline-note-text", "Compared with collector clock")
        page.locator("#timeline-note-form button[type=submit]").click()
        row.get_by_text("Compared with collector clock").wait_for()

    with browser_page(base, "Two case clocks") as page:
        page.click("#tab-timeline")
        row = page.locator("#timeline-rows tr[data-tl-row='1']")
        row.get_by_text("Compared with collector clock").wait_for()
        assert "2026-07-01 19:00:00.123456789-04:00" in row.inner_text()
        row.locator("td").last.dblclick()
        assert page.input_value("#timeline-note-text") == "Compared with collector clock"


def test_driver_form_persists_a_zone_visible_to_the_case_host(tmp_path):
    from fireblade.web import agency

    volumes = tmp_path / "volumes"
    with TestClient(agency.create_app(volumes, docker="docker", case_uid=None)) as driver:
        response = driver.post(
            "/new",
            data={"name": "Tokyo incident", "display_timezone": "Asia/Tokyo"},
            follow_redirects=False,
        )
        assert response.status_code == 303
        case = driver.get("/api/cases").json()["cases"][0]
        assert case.get("display_timezone") == "Asia/Tokyo"
        with TestClient(create_app(volumes / case["id"])) as host:
            assert host.get("/api/cases/" + case["id"]).json()["display_timezone"] == "Asia/Tokyo"
        assert 'name="display_timezone"' in driver.get("/").text


def test_saved_source_clock_filters_and_groups_the_displayed_local_day(tmp_path):
    root = tmp_path / "cases"
    with TestClient(create_app(root)) as browser:
        case = browser.post(
            "/api/cases", json={"name": "Crossing midnight", "display_timezone": "America/New_York"}
        ).json()
        route = "/api/cases/" + case["id"]
        path = tmp_path / "clock.csv"
        path.write_text(
            "Timestamp,Description\n2026-07-02 01:00:00.123456789,Local clock\n2026-07-02T09:00:00+09:00,Explicit\n"
        )
        browser.post(route + "/import", json={"source": str(path)}).raise_for_status()
        source = browser.get(route + "/timeline").json()["sources"][0]
        record = {
            "recorded_path": source.get("clock_path", source["recorded_path"]),
            "column": "auto",
            "timezone": "Europe/Paris",
        }
        changed = browser.put(route + "/timeline/clock", json=record)
        assert changed.status_code == 200, changed.text
        assert (
            browser.put(
                route + "/timeline/clock", json={**record, "timezone": "Bad zone"}
            ).status_code
            == 400
        )
    with TestClient(create_app(root)) as reopened:
        current = reopened.get(route + "/timeline").raise_for_status().json()
        assert current["sources"][0]["timezone"] == "Europe/Paris"
        assert current["rows"][0][3] == "2026-07-02 01:00:00.123456789"
        assert current["rows"][1][7] is False
        groups = reopened.get(route + "/timeline", params={"groups": "day"}).json()["groups"]
        assert groups == [["2026-07-01", 2]]
        filters = {"column_filters": json.dumps({"date": "19:00:00.123456789-04:00"})}
        selected = reopened.get(route + "/timeline", params=filters).raise_for_status().json()
        assert [row[1] for row in selected["rows"]] == [1]
        exported = reopened.get(route + "/timeline/export", params=filters).raise_for_status()
        assert exported.headers["X-Fireblade-Written"] == "1"
        assert b"2026-07-01 23:00:00.123456789 UTC" in exported.content
        assert b"Case_time (America/New_York)" in exported.content
        assert b"2026-07-01 19:00:00.123456789-04:00" in exported.content


def test_family_layout_reuses_clock_index_and_maps_notes_to_current_grid(tmp_path, monkeypatch):
    from fireblade.core.timeline import TimelineStore
    from fireblade.web.service import Library

    lib = Library(tmp_path / "cases")
    case = lib.create_case("Clock layouts")["id"]
    folder = tmp_path / "evidence"
    folder.mkdir()
    for hour, filename in enumerate(("amcache-a.csv", "amcache-b.csv", "prefetch-a.csv")):
        (folder / filename).write_text(
            f"Timestamp,Description\n2026-07-02T0{hour}:00:00Z,{filename}\n"
        )
    lib.import_source(case, folder, organization="artifacts")
    family = next(i for i in lib.case(case)["analyses"] if i.get("family_layout"))
    build = TimelineStore.build
    builds = []

    def measured(store, *args, **kwargs):
        builds.append(store)
        return build(store, *args, **kwargs)

    monkeypatch.setattr(TimelineStore, "build", measured)
    try:
        assert lib.timeline(case)["count"] == 3
        lib.set_family_split(case, family["family_layout"], True)
        split = lib.timeline(case)
        assert len(builds) == 1, "Splitting existing records must preserve the evidence index"
        row = next(r for r in split["rows"] if "amcache-b" in r[4])
        origin = split["sources"][row[0]]
        lib.bookmark(
            case,
            origin["analysis_index"],
            row[1] + origin.get("row_offset", 0),
            "Verified",
            recorded_path=origin["recorded_path"],
        )
        lib.set_family_split(case, family["family_layout"], False)
        regrouped = lib.timeline(case, bookmarks=True)
        assert len(builds) == 1 and regrouped["count"] == 1
        row = regrouped["rows"][0]
        origin = regrouped["sources"][row[0]]
        record = lib.timeline_source_row(
            case, origin["analysis_index"], row[1] + origin.get("row_offset", 0)
        )
        assert "amcache-b.csv" in record["values"]
        assert row[5] == "Verified"
        additional = tmp_path / "later.csv"
        additional.write_text("Timestamp,Description\n2026-07-03T00:00:00Z,Later\n")
        lib.import_source(case, additional, organization="files")
        assert lib.timeline(case)["count"] == 4 and len(builds) == 2
    finally:
        lib.close()


def test_timeline_reuses_its_index_after_grid_settings_and_a_host_restart(tmp_path, monkeypatch):
    from fireblade.core.timeline import TimelineStore
    from fireblade.web.service import Library

    root = tmp_path / "cases"
    source = tmp_path / "events.csv"
    source.write_text("Timestamp,Description\n2026-07-02T00:00:00Z,Event\n")
    builds = []
    build = TimelineStore.build

    def measured(store, *args, **kwargs):
        builds.append(store)
        return build(store, *args, **kwargs)

    monkeypatch.setattr(TimelineStore, "build", measured)
    lib = Library(root)
    try:
        case = lib.create_case("Reusable timeline")["id"]
        lib.import_source(case, source)
        assert lib.timeline(case, reuse_only=True) == {"needs_build": True}
        assert lib.timeline(case)["count"] == 1
        lib.update_case(case, hide_empty_columns=True)
        lib.save_display(case, 0, {"hidden": [2]})
        lib.bookmark(case, 0, 1, "Reviewed on first open")
        timeline = lib.timeline(case)
        assert timeline["rows"][0][5] == "Reviewed on first open"
        assert len(builds) == 1
    finally:
        lib.close()

    reopened = Library(root)
    try:
        timeline = reopened.timeline(case, reuse_only=True)
        assert timeline["rows"][0][5] == "Reviewed on first open"
        assert len(builds) == 1
        assert reopened.timeline(case, rebuild=True)["count"] == 1
        assert len(builds) == 2
    finally:
        reopened.close()


def test_tracking_source_and_manual_times_have_distinct_assumptions_and_export_offsets(tmp_path):
    from io import BytesIO

    from openpyxl import load_workbook

    with TestClient(create_app(tmp_path / "cases")) as browser:
        case = browser.post(
            "/api/cases", json={"name": "Two origins", "display_timezone": "America/New_York"}
        ).json()
        base = "/api/cases/" + case["id"]
        path = tmp_path / "log.csv"
        path.write_text("Timestamp,Description\n2026-07-02 01:00:00.123456789,Collector\n")
        browser.post(base + "/import", json={"source": str(path)}).raise_for_status()
        clock = browser.get(base + "/timeline").json()["sources"][0]["clock_path"]
        browser.put(
            base + "/timeline/clock",
            json={"recorded_path": clock, "column": "auto", "timezone": "Europe/Paris"},
        ).raise_for_status()
        row = browser.get(base + "/tracking/row", params={"analysis": 0, "row": 1}).json()
        assert row["time"] == "2026-07-01T23:00:00.123456789+00:00"
        assert (
            row["field_sources"]["time"]["inputs"]["Timestamp"] == "2026-07-02 01:00:00.123456789"
        )
        assert row["field_sources"]["time"]["assumed_timezone"] == "Europe/Paris"
        record = (
            browser.post(base + "/tracking/events", json={"analysis": 0, "row": 1})
            .raise_for_status()
            .json()
        )
        assert record["time"] == row["time"]
        book = load_workbook(
            BytesIO(browser.get(base + "/tracking/export/xlsx").content), read_only=True
        )
        assert book["Chronologie"].cell(2, 1).value == "2026-07-01 19:00:00.123456789-04:00"
        manual = (
            browser.post(
                base + "/tracking/events", json={"id": record["id"], "time": "2026-07-02T01:00:00"}
            )
            .raise_for_status()
            .json()
        )
        assert manual["time"] == "2026-07-02T05:00:00+00:00"
        context = (
            browser.put(base + "/incident-context", json={"discovered": "2026-07-02T01:00:00"})
            .raise_for_status()
            .json()
        )
        assert context["values"]["discovered"] == "2026-07-02T05:00:00Z"


def test_repacked_case_keeps_its_display_zone_and_source_reading(tmp_path):
    from fireblade.web.service import Library

    lib = Library(tmp_path / "cases")
    try:
        case = lib.create_case("Clock package", display_timezone="Asia/Kathmandu")["id"]
        incoming = tmp_path / "incoming"
        incoming.mkdir()
        source = incoming / "time.csv"
        source.write_text("Timestamp,Description\n2026-07-02 01:00:00,A record\n")
        lib.import_source(case, source)
        clock = lib.timeline(case)["sources"][0]["clock_path"]
        lib.set_source_clock(
            case, {"recorded_path": clock, "column": "auto", "timezone": "Europe/Paris"}
        )
        lib.export_package(case)
        copied = lib.import_package(lib.package_file(case))["id"]
        assert lib.case(copied)["display_timezone"] == "Asia/Kathmandu"
        assert lib.timeline(copied)["sources"][0]["timezone"] == "Europe/Paris"
    finally:
        lib.close()


def test_repacked_external_analysis_relocates_its_source_clock(tmp_path):
    from fireblade.core.engine import Case
    from fireblade.core.models import View
    from fireblade.core.sessions import AnalysisSnapshot
    from fireblade.web.service import Library

    lib = Library(tmp_path / "cases")
    try:
        data = lib.library.create("Repacked external analysis")
        case = data["id"]
        path = tmp_path / "external.timeline"
        source = tmp_path / "external.csv"
        source.write_text("Timestamp,Description\n2026-07-02 01:00:00,Collector\n")
        evidence = Case(path)
        try:
            evidence.import_csv(source)
            doc = AnalysisSnapshot(str(path), evidence.info, View(), b"")
        finally:
            evidence.close()
        lib.library.save(case, [doc], 0, [], None, data["revision"])
        clock = lib.timeline(case)["sources"][0]["clock_path"]
        assert clock == str(path)
        lib.set_source_clock(
            case, {"recorded_path": clock, "column": "auto", "timezone": "Europe/Paris"}
        )
        lib.export_package(case)
        copied = lib.import_package(lib.package_file(case))["id"]
        assert lib.timeline(copied)["sources"][0]["timezone"] == "Europe/Paris"
    finally:
        lib.close()


def test_calendar_window_uses_case_midnights_and_exact_inclusive_end_across_dst(tmp_path):
    with TestClient(create_app(tmp_path / "cases")) as browser:
        case = browser.post(
            "/api/cases", json={"name": "Short day", "display_timezone": "Europe/Paris"}
        ).json()
        path = "/api/cases/" + case["id"] + "/timeline/range"
        result = browser.get(path, params={"start": "2026-03-29", "end": "2026-03-29"})
        assert result.status_code == 200
        assert result.json() == {"start": "1774738800000000000", "end": "1774821599999999999"}
        same = browser.get(
            path,
            params={"start": "2026-03-28T23:00:00Z", "end": "2026-03-29T23:59:59.999999999+02:00"},
        )
        assert same.json() == result.json()
        assert (
            browser.get(path, params={"start": "bad date", "end": "2026-03-29"}).status_code == 400
        )


def test_splitting_and_reassembling_a_family_keeps_the_filtered_timeline_open(server):
    from _browser import browser_page
    from conftest import make_case

    url, _, evidence = server
    name = "Timeline after split"
    case = make_case(server, name)
    folder = evidence / case
    for i, filename in enumerate(("amcache-a.csv", "amcache-b.csv", "prefetch-a.csv")):
        (folder / filename).write_text(
            f"Timestamp,Description\n2026-07-02T0{i}:00:00Z,{filename}\n"
        )
    httpx.post(
        f"{url}/api/cases/{case}/import",
        json={"source": str(folder), "organization": "artifacts"},
        timeout=60,
    ).raise_for_status()
    with browser_page(url, name) as page:
        page.click("#tab-timeline")
        page.get_by_label("Filter Summary", exact=True).fill("amcache-b")
        page.get_by_label("Filter Summary", exact=True).press("Enter")
        page.wait_for_function("timelineState.payload?.count === 1")
        for action, grids in (("Split Amcache into 2 grids", 3), ("Reassemble Amcache", 2)):
            page.get_by_role("button", name=action).first.click()
            page.wait_for_function(
                "grids => state.openCase?.analyses.length === grids && !timelineState.loading",
                arg=grids,
            )
            assert page.locator("#timeline-view").is_visible()
            row = page.locator("#timeline-rows tr[data-tl-row]")
            assert row.count() == 1 and "amcache-b.csv" in row.inner_text()
        row.locator("td").nth(3).dblclick()
        page.locator("#source-row-modal.show").get_by_text(
            "amcache-b.csv", exact=True
        ).first.wait_for()


def test_grid_displays_derived_clocks_in_case_time_and_preserves_input_evidence(tmp_path):
    from fireblade.web.service import Library

    lib = Library(tmp_path / "cases")
    try:
        case = lib.create_case("Clock projection", display_timezone="Asia/Kathmandu")["id"]
        path = tmp_path / "clock.csv"
        path.write_text("Timestamp,Description\n2026-07-02T00:01:02.123456789Z,Audit\n")
        lib.import_source(case, path, organization="files")
        lib.add_derived(
            case,
            0,
            {
                "name": "Converted",
                "operation": "timestamp",
                "columns": ["Timestamp"],
                "format": "iso",
                "timezone": "UTC",
            },
        )
        grid = lib.rows(case, 0)
        row = dict(zip(grid["columns"], grid["rows"][0], strict=True))
        assert row["Timestamp"] == "2026-07-02T00:01:02.123456789Z"
        assert row["Converted"] == "2026-07-02T05:46:02.123456789+05:45"
        for mode, expected in (
            ("iso", "2026-07-02 05:46:02.123456789+05:45"),
            ("iso7", "2026-07-02 05:46:02.123456789+05:45"),
            ("custom", "02/07/2026 05:46:02.123456789 +05:45"),
        ):
            page = lib.rows(
                case, 0, date_format=mode, date_pattern="dd/MM/yyyy HH:mm:ss.fffffffff zzz"
            )
            assert dict(zip(page["columns"], page["rows"][0], strict=True))["Converted"] == expected
        source = lib.timeline_source_row(case, 0, 1)
        assert source["values"][0] == "2026-07-02T00:01:02.123456789Z"
    finally:
        lib.close()


def test_filtering_a_merged_grid_reads_the_clock_of_the_surviving_source_file(tmp_path):
    from fireblade.web.service import Library

    lib = Library(tmp_path / "cases")
    try:
        case = lib.create_case("Clock by source")["id"]
        folder = tmp_path / "logs"
        folder.mkdir()
        for name in ("amcache-a.csv", "amcache-b.csv"):
            (folder / name).write_text(f"Timestamp,Description\n2026-07-02 01:00:00,{name}\n")
        lib.import_source(case, folder, organization="artifacts")
        source = next(s for s in lib.timeline(case)["sources"] if s["name"] == "amcache-b.csv")
        lib.set_source_clock(
            case, {"recorded_path": source["clock_path"], "timezone": "Europe/Paris"}
        )
        selected = lib.timeline(
            case,
            respect_filters=True,
            live={"index": source["analysis_index"], "search": "amcache-b.csv"},
        )
        assert selected["count"] == 1
        assert selected["rows"][0][9] == "1782946800000000000"
        assert sum(s["dated"] for s in selected["sources"]) == 1
    finally:
        lib.close()


def test_saved_bookmark_filter_includes_a_row_marked_after_indexing(tmp_path):
    from fireblade.web.service import Library

    lib = Library(tmp_path / "cases")
    try:
        case = lib.create_case("Saved timeline filter")["id"]
        path = tmp_path / "log.csv"
        path.write_text("Timestamp,Description\n2026-07-02T00:00:00Z,Review\n")
        lib.import_source(case, path, organization="files")
        data = lib.library.read(case)
        snapshots, active = lib._session_snapshots(case)
        snapshots[0].view.bookmarks_only = True
        lib.library.save(
            case,
            snapshots,
            active,
            data["collections"],
            data["active_collection"],
            data["revision"],
        )
        assert lib.timeline(case, respect_filters=True)["count"] == 0
        lib.bookmark(case, 0, 1, "Marked")
        assert lib.timeline(case, respect_filters=True)["count"] == 1
    finally:
        lib.close()
