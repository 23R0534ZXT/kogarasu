"""Cross-check timeline keys, source clocks and date boundaries on reopened analyses."""

import csv
import hashlib
from contextlib import contextmanager
from datetime import UTC, datetime

import pytest

from fireblade.core.engine import Case
from fireblade.core.models import AnalysisSnapshot, View
from fireblade.core.timeline import TimelineStore
from fireblade.core.workspace_reader import WorkspaceReader


def ns(year, month, day, hour=0, minute=0, second=0, fraction=0):
    difference = datetime(year, month, day, hour, minute, second, tzinfo=UTC) - datetime(
        1970, 1, 1, tzinfo=UTC
    )
    return (difference.days * 86400 + difference.seconds) * 10**9 + fraction


def analysis(root, headers, rows, *, name="events", view=None):
    source = root / (name + ".csv")
    with source.open("w", newline="", encoding="utf-8") as output:
        writer = csv.writer(output)
        writer.writerow(headers)
        writer.writerows(rows)
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    case = Case(root / (name + ".timeline"))
    try:
        info = case.import_csv(source)
        assert info["sha256"] == before
    finally:
        case.close()
    return AnalysisSnapshot(str(case.path), info, view or View(), b"")


@contextmanager
def timeline(documents, *, settings=None, columns=None):
    store = TimelineStore(memory_mb=64)
    try:
        store.build(WorkspaceReader(documents), columns or {}, timezones=settings or {})
        assert all(not source["error"] for source in store.sources), store.sources
        yield store
    finally:
        store.close()


@pytest.mark.parametrize(
    ("header", "raw", "expected", "invalid"),
    [
        ("UnixSeconds", "-0.000000001", -1, "0.0000000001"),
        (
            "UnixSeconds",
            "1710053999.999999999",
            ns(2024, 3, 10, 6, 59, 59, 999999999),
            "3.1234567891",
        ),
        ("UnixMilliseconds", "123.456789", 123456789, "123.4567891"),
        ("UnixMicroseconds", "-123.456", -123456, "0.0001"),
        (
            "UnixNanoseconds",
            "253402300799999999999",
            ns(9999, 12, 31, 23, 59, 59, 999999999),
            "253402300800000000000",
        ),
        ("UnixNanoseconds", "-62135596800000000000", ns(1, 1, 1), "-62135596800000000001"),
    ],
)
def test_declared_epoch_exact_resolution_and_calendar_bounds(
    tmp_path, header, raw, expected, invalid
):
    doc = analysis(tmp_path, [header, "Record"], [[raw, "valid"], [invalid, "unsupported"]])
    with timeline([doc], settings={doc.path: "America/New_York"}) as store:
        first, second = store.page()["rows"]
        assert (first[1], first[2], first[3], first[7], first[8]) == (
            1,
            expected,
            raw,
            False,
            header,
        )
        assert (second[1], second[2], second[3]) == (2, None, invalid)
        assert (store.sources[0]["dated"], store.sources[0]["invalid_dates"]) == (1, 1)
        assert store.extent(start=expected, end=expected) == (expected, expected, 1, 1)


def test_each_split_clock_can_supply_an_event_when_the_first_is_empty(tmp_path):
    doc = analysis(
        tmp_path,
        ["Date", "Time", "LogDate", "LogTime", "Record"],
        [
            ["", "", "2024-11-03", "01:30:00.000000001-04:00", "early"],
            ["2024-11-03", "01:30:00.000000001-05:00", "", "", "late"],
            ["", "", "2024-11-03", "", "no time"],
        ],
    )
    with timeline([doc], settings={doc.path: "America/New_York"}) as store:
        rows = store.page()["rows"]
        assert [(r[1], r[2], r[8], r[7]) for r in rows[:2]] == [
            (1, ns(2024, 11, 3, 5, 30, fraction=1), "LogDate + LogTime", False),
            (2, ns(2024, 11, 3, 6, 30, fraction=1), "Date + Time", False),
        ]
        assert rows[2][1:3] == (3, None)
        assert store.sources[0]["empty_dates"] == 1


def test_histogram_buckets_end_within_the_inclusive_requested_range(tmp_path):
    doc = analysis(tmp_path, ["UnixNanoseconds"], [[str(i)] for i in range(-3, 5)])
    with timeline([doc]) as store:
        chart = store.histogram(-2, 3, bins=4)
        assert chart["rows"] == [(0, 0, 2, 0), (0, 1, 2, 0), (0, 2, 2, 0)]
        assert chart["width"] == 2 and chart["bins"] == 3
        assert store.extent(start=-2, end=3) == (-2, 3, 6, 6)
        assert store.histogram(-1, -1, bins=120)["rows"] == [(0, 0, 1, 0)]


def test_day_grouping_and_export_keep_repeated_hour_source_identities(tmp_path):
    doc = analysis(
        tmp_path,
        ["Timestamp", "Marker"],
        [
            ["2024-11-03T01:30:00.000000001-04:00", "early"],
            ["2024-11-03T01:30:00.000000001", "assumed"],
            ["2024-11-03T01:30:00.000000001-05:00", "late"],
            ["2024-11-03T03:59:59.999999999Z", "previous day"],
        ],
    )
    with timeline([doc], settings={doc.path: "America/New_York"}) as store:
        store.set_display_timezone("America/New_York")
        early, late = ns(2024, 11, 3, 5, 30, fraction=1), ns(2024, 11, 3, 6, 30, fraction=1)
        assert [(r[1], r[2], r[7]) for r in store.page(start=early, end=late)["rows"]] == [
            (1, early, False),
            (2, late, True),
            (3, late, False),
        ]
        assert store.grouped("day")["groups"] == [["2024-11-03", 3], ["2024-11-02", 1]]
        target = tmp_path / "hours.csv"
        receipt = store.export_csv(target, receipt=True)
        assert receipt["written"] == receipt["verified_rows"] == 4
        with target.open(encoding="utf-8-sig", newline="") as stream:
            exported = list(csv.DictReader(stream))
        assert [row["Ligne_source"] for row in exported] == ["4", "1", "2", "3"]
        assert exported[1]["Case_time (America/New_York)"].endswith("01:30:00.000000001-04:00")
        assert exported[2]["Case_time (America/New_York)"].endswith("01:30:00.000000001-05:00")
        assert {row["SHA256_source_à_l_import"] for row in exported} == {doc.source_info["sha256"]}


def test_clock_fallback_and_local_conversion_use_same_calendar_validation(tmp_path):
    doc = analysis(
        tmp_path,
        ["TimeCreatedUTC", "LastVisitTime", "Marker"],
        [
            ["2024-07-07T04:05:06+02:65", "2024-07-07 04:05:06,123456789", "offset typo"],
            ["2024-07-07T04:05:06.1234567891Z", "2024-07-07T04:05:06Z", "finer than ns"],
            ["", "2024-07-07T04:05:06,000000001+01:30", "explicit"],
        ],
    )
    with timeline([doc], settings={doc.path: "Europe/Paris"}) as store:
        assert [(r[2], r[3], r[7], r[8]) for r in store.page()["rows"]] == [
            (
                ns(2024, 7, 7, 2, 5, 6, 123456789),
                "2024-07-07 04:05:06,123456789",
                True,
                "LastVisitTime",
            ),
            (
                ns(2024, 7, 7, 2, 35, 6, 1),
                "2024-07-07T04:05:06,000000001+01:30",
                False,
                "LastVisitTime",
            ),
            (ns(2024, 7, 7, 4, 5, 6), "2024-07-07T04:05:06Z", False, "LastVisitTime"),
        ]
