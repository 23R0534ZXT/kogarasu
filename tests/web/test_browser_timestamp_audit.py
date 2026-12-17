"""Cross-check Host controls against independently specified UTC instants."""

import csv
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
from _audit import command
from _browser import browser_page


def _case(server, name, zone, lines):
    base, _, evidence = server
    identifier = (
        httpx.post(f"{base}/api/cases", json={"name": name, "display_timezone": zone})
        .raise_for_status()
        .json()["id"]
    )
    folder = evidence / identifier
    folder.mkdir()
    source = folder / "clock.csv"
    source.write_text("Timestamp,Label\n" + "\n".join(lines) + "\n")
    httpx.post(
        f"{base}/api/cases/{identifier}/import", json={"source": str(source)}, timeout=30
    ).raise_for_status()
    return identifier


@contextmanager
def _timeline(server, name, zone, lines):
    _case(server, name, zone, lines)
    with browser_page(server[0], name) as page:
        page.click("#tab-timeline")
        page.wait_for_function(
            "n => !timelineState.loading && timelineState.payload?.count === n", arg=len(lines)
        )
        yield page


def _label(ns, zone="UTC"):
    seconds, digits = divmod(ns, 1_000_000_000)
    instant = (datetime(1970, 1, 1, tzinfo=UTC) + timedelta(seconds=seconds)).astimezone(
        ZoneInfo(zone)
    )
    offset = instant.strftime("%z")
    return (
        instant.strftime("%Y-%m-%d %H:%M:%S")
        + ("." + f"{digits:09d}".rstrip("0") if digits else "")
        + ("Z" if zone == "UTC" else offset[:3] + ":" + offset[3:])
    )


def _export(page):
    with page.expect_download() as downloaded:
        page.click("#timeline-export")
    with downloaded.value.path().open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def test_calendar_errors_preserve_evidence_text_while_a_leap_day_converts(page):
    invalids = ["2025-02-29T23:59:59Z", "2024-04-31T12:00:00+05:45", "2024-03-01T24:00:00Z"]
    assert (
        page.evaluate("values => values.map(v => caseTime(v, 'Asia/Kathmandu'))", invalids)
        == invalids
    )
    assert page.evaluate("caseTime('2024-02-29T23:59:59.000000001Z', 'Asia/Kathmandu')") == (
        "2024-03-01 05:44:59.000000001+05:45"
    )
    assert page.evaluate("caseTime('2024-02-29T23:59:59.000000001+01:02:30', 'UTC')") == (
        "2024-02-29 22:57:29.000000001Z"
    )


def test_adjacent_nanoseconds_have_distinct_axis_labels_and_brush_export(server):
    first = 1_704_067_200_123_456_781
    lines = [f"2024-01-01T00:00:00.12345678{i}Z,row-{i}" for i in range(1, 6)]
    with _timeline(server, "Nanosecond brush", "Asia/Kathmandu", lines) as page:
        zone = "Asia/Kathmandu"
        axis = page.locator("#timeline-axis time")
        expected = [_label(first + i, zone) for i in (0, 2, 4)]
        assert axis.evaluate_all("els => els.map(el => el.title)") == expected
        assert len(set(axis.all_inner_texts())) == 3
        bars = page.locator("#timeline-hist [data-bucket]")
        left, right = (bars.nth(i).bounding_box() for i in (1, 3))
        y = left["y"] + left["height"] / 2
        page.mouse.move(left["x"] + left["width"] / 2, y)
        page.mouse.down()
        page.mouse.move(right["x"] + right["width"] / 2, y, steps=4)
        page.mouse.up()
        page.wait_for_function("!timelineState.loading && timelineState.payload.count === 3")
        assert (
            page.inner_text("#timeline-selection")
            == f"{_label(first + 1, zone)} → {_label(first + 3, zone)}"
        )
        records = _export(page)
        assert [row["Source_row"] for row in records] == ["2", "3", "4"]
        assert [row[f"Case_time ({zone})"] for row in records] == [
            _label(first + n, zone) for n in (1, 2, 3)
        ]
        assert [row["Source_date"] for row in records] == [
            line.split(",")[0] for line in lines[1:4]
        ]


def test_preset_keeps_both_inclusive_edges_and_excludes_next_nanosecond(server):
    centre = 1_704_067_200_000_000_001
    lines = [
        "2023-12-31T23:52:30.000000001Z,left",
        "2024-01-01T00:00:00.000000001Z,center",
        "2024-01-01T00:07:30.000000001Z,right",
        "2024-01-01T00:07:30.000000002Z,outside",
    ]
    with _timeline(server, "Nanosecond preset", "UTC", lines) as page:
        page.locator("#timeline-rows tr[data-tl-row='2'] td").first.click()
        page.select_option("#timeline-preset", "900")
        page.wait_for_function("!timelineState.loading && timelineState.start !== null")
        half = 450_000_000_000
        assert (
            page.inner_text("#timeline-selection")
            == f"{_label(centre - half)} → {_label(centre + half)}"
        )
        assert [record["Source_row"] for record in _export(page)] == ["1", "2", "3"]


def test_fold_and_undated_rows_preserve_source_utc_and_case_identity(server):
    lines = [
        "2024-11-03T01:30:00.123456789-04:00,first",
        "2024-11-03T01:30:00.123456789-05:00,second",
        "1969-12-31T23:59:59.999999999Z,before",
        "not recorded,undated",
    ]
    zone = "America/New_York"
    instants = [1_730_611_800_123_456_789, 1_730_615_400_123_456_789, -1]
    other = "Clock audit UTC"
    _case(server, other, "UTC", lines)
    with _timeline(server, "Clock audit New York", zone, lines) as page:
        for index, value in enumerate(instants, start=1):
            cell = page.locator(f"#timeline-rows tr[data-tl-row='{index}'] td").first
            assert _label(value, zone) in cell.inner_text()
            assert lines[index - 1].split(",")[0] in cell.get_attribute("title")
        assert (
            "(undated)" in page.locator("#timeline-rows tr[data-tl-row='4'] td").first.inner_text()
        )
        records = _export(page)
        assert [row["Source_row"] for row in records] == ["3", "1", "2", "4"]
        assert [row["Date_UTC"] for row in records[:3]] == [
            _label(n).replace("Z", " UTC") for n in (-1, *instants[:2])
        ]
        assert records[-1][f"Case_time ({zone})"] == ""
        command(page, "refresh-cases")
        page.click('.tabs .tab:text-is("Cases")')
        page.locator(f'#cases-body tr:has(td:text-is("{other}")) td').first.dblclick()
        page.wait_for_function("name => state.openCase?.name === name", arg=other)
        page.click("#tab-timeline")
        page.get_by_role("button", name="Sort by Date UTC", exact=True).wait_for()
        assert (
            _label(instants[1])
            in page.locator("#timeline-rows tr[data-tl-row='2'] td").first.inner_text()
        )


def test_process_clock_visible_in_grid_timeline_and_source_zone_is_editable(server):
    import csv
    import io

    from _browser import browser_page
    from conftest import make_case
    from playwright.sync_api import expect

    name = "Process creation clock format"
    buffer = io.StringIO()
    csv.writer(buffer).writerows(
        [
            ["Process Creation Time", "File Suspended as Ransomware"],
            ["December 11, 2026 at 01:18:58", "False"],
            ["December 11, 2026 at 04:42:06 UTC+02:00", "False"],
        ]
    )
    make_case(server, name, buffer.getvalue())
    with browser_page(server[0], name) as page:
        page.locator("#grid-timeline-toggle").click()
        panel = page.get_by_role("region", name="Analysis timeline")
        expect(panel.locator("#grid-timeline-status")).to_contain_text("2 dated record(s)")
        expect(panel.locator("#grid-timeline-status")).to_contain_text("1 with an assumed zone")
        panel.get_by_text("Source clock", exact=True).click()
        expect(panel.locator("#grid-clock-diagnostic")).to_contain_text("Process Creation Time")
        clock = panel.get_by_label("Source time zone", exact=True)
        clock.fill("UTC+1")
        panel.get_by_role("button", name="Apply clock").click()
        expect(clock).to_have_value("UTC+01:00")
        expect(panel.locator("#grid-timeline-axis")).to_contain_text("00:18:58")
        expect(panel.locator("#grid-timeline-axis")).to_contain_text("02:42:06")
        expect(page.locator("#body")).to_contain_text("December 11, 2026 at 04:42:06 UTC+02:00")


def test_grid_formats_and_sorts_meridiem_clocks(server):
    from playwright.sync_api import expect

    name = "AM and PM grid clocks"
    original = "2026-12-11 1:15:00 p.m. UTC+02:00"
    _case(
        server,
        name,
        "UTC",
        [
            f"{original},1:15 p.m.",
            "2026-12-11 12:00:00 PM Z,12:00 PM",
            "2026-12-11 12:00:00 AM Z,12:00 AM",
            "2026-12-11 09:00:00Z,09:00",
            "2026-12-11 04:00:00 PM Z,Release at 4:00 PM",
        ],
    )
    with browser_page(server[0], name) as page:
        rows = page.locator("#body tr[data-row]")
        dates = rows.locator('td[data-cell="0"]')
        times = rows.locator('td[data-cell="1"]')
        expect(dates.first).to_have_text("2026-12-11 13:15:00 UTC+02:00")
        expect(dates.first).to_have_attribute("title", original)
        expect(times.first).to_have_text("13:15")
        expect(times.last).to_have_text("Release at 4:00 PM")
        header = page.get_by_role("button", name="Sort by Timestamp", exact=True)
        header.click()
        expect(dates).to_have_text(
            [
                "2026-12-11 00:00:00 Z",
                "2026-12-11 09:00:00Z",
                "2026-12-11 13:15:00 UTC+02:00",
                "2026-12-11 12:00:00 Z",
                "2026-12-11 16:00:00 Z",
            ]
        )
        ascending = dates.all_text_contents()
        header.click()
        expect(dates).to_have_text(ascending[::-1])
        page.get_by_role("button", name="Sort by Label", exact=True).click()
        expect(times).to_have_text(["00:00", "09:00", "12:00", "13:15", "Release at 4:00 PM"])
