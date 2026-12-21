"""Independent integer and civil-calendar oracles for the clock and grid."""

import csv
import os
import sys
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from fireblade.core.engine import Case
from fireblade.core.filter_text import parse_filter
from fireblade.core.models import Filter, SortKey, View
from fireblade.core.timestamps import (
    canonical_time,
    case_time,
    format_timestamp,
    range_bound,
    time_from_ns,
)


def epoch_ns(whole_second, fraction=0):
    delta = whole_second - datetime(1970, 1, 1, tzinfo=UTC)
    return (delta.days * 86400 + delta.seconds) * 10**9 + delta.microseconds * 1000 + fraction


@pytest.mark.parametrize("kind", ["csv", "xlsx"])
def test_direct_import_receipt_records_original_pre_read_acquisition_times(tmp_path, kind):
    source = tmp_path / ("export." + kind)
    if kind == "csv":
        source.write_bytes(b"Time,Reading\n1969-12-31T23:59:59.999999999Z,1\n")
    else:
        from openpyxl import Workbook

        book = Workbook()
        book.active.append(["Time", "Reading"])
        book.active.append(["1969-12-31T23:59:59.999999999Z", "1"])
        book.save(source)
        book.close()
    os.utime(source, ns=(946684800123456789, 946684801987654321))
    original = source.stat()
    target = tmp_path / "source.timeline"
    c = Case(target)
    try:
        start = datetime.now(UTC)
        receipt = (
            c.import_csv(source) if kind == "csv" else c.import_excel(source, "Sheet", label="Lab")
        )
        finish = datetime.now(UTC)
    finally:
        c.close()
    c = Case(target, read_only=True)
    try:
        assert receipt == c.info
        assert range_bound(receipt["accessed"], "UTC") == original.st_atime_ns
        assert range_bound(receipt["modified"], "UTC") == original.st_mtime_ns
        assert start <= datetime.fromisoformat(receipt["collected"]) <= finish
        if hasattr(original, "st_birthtime_ns"):
            assert range_bound(receipt["created"], "UTC") == original.st_birthtime_ns
        elif hasattr(original, "st_birthtime"):
            assert receipt["created"] is not None
        elif sys.platform == "win32":
            # Before Python 3.12, Windows creation time is exposed as st_ctime.
            assert range_bound(receipt["created"], "UTC") == original.st_ctime_ns
        else:
            assert receipt["created"] is None
    finally:
        c.close()


def test_parser_receipt_keeps_absent_and_explicitly_unknown_evidence_clocks(tmp_path):
    source = tmp_path / "reader.csv"
    source.write_text("ID,Ticket\n01,ok\n", encoding="utf-8")
    c = Case(tmp_path / "parser.timeline")
    try:
        receipt = c.import_csv(
            source,
            provenance={
                "artifact": "archive/member",
                "working_path": str(source),
                "modified": None,
                "collected": "2001-02-03T04:05:06Z",
            },
        )
        assert receipt["modified"] is None and receipt["collected"] == "2001-02-03T04:05:06Z"
        assert receipt.get("accessed") is None and receipt.get("created") is None
    finally:
        c.close()


@pytest.mark.parametrize(
    "bad",
    [
        "2024-02-30T12:00:00Z",
        "2024-01-03T12:00:00+02:65",
        "2024-01-03T12:00:00-03:99",
        "2024-01-03T12:00:00+00:00:00.5",
        "2024-01-03T12:10.5Z",
        "not a clock",
    ],
)
def test_unsupported_or_invalid_text_is_never_rewritten_as_an_instant(bad):
    assert canonical_time(bad) == bad
    assert case_time(bad, "Asia/Kathmandu") == bad
    with pytest.raises(ValueError):
        range_bound(bad, "UTC")


@pytest.mark.parametrize(
    "stamp",
    [
        "1969-12-31T23:59:59.9999999999Z",
        "1970-01-01T00:00:00.0000000001Z",
    ],
)
def test_range_bounds_do_not_silently_truncate_finer_than_nanoseconds(stamp):
    assert canonical_time(stamp) == stamp
    with pytest.raises(ValueError):
        range_bound(stamp, "UTC")


@pytest.mark.parametrize(
    "day,zone,hours",
    [
        ("2024-11-03", "America/Havana", 25),
        ("2024-11-02", "America/Havana", 24),
        ("2024-03-10", "America/Havana", 23),
        ("2024-04-07", "Australia/Lord_Howe", 24.5),
    ],
)
def test_local_calendar_range_includes_every_real_hour_at_midnight_fold_or_gap(day, zone, hours):
    midnight = datetime.combine(date.fromisoformat(day), datetime.min.time(), ZoneInfo(zone))
    first = midnight.astimezone(UTC)
    next_first = (midnight + timedelta(days=1)).astimezone(UTC)
    assert next_first - first == timedelta(hours=hours)
    assert range_bound(day, zone) == epoch_ns(first)
    assert range_bound(day, zone, end=True) == epoch_ns(next_first) - 1


def test_last_representable_calendar_day_has_an_inclusive_upper_bound():
    assert range_bound("9999-12-31", "UTC", end=True) == 253402300799999999999


def test_custom_offset_format_does_not_assign_utc_to_a_naive_wall_time():
    value = "2024-01-03 04:05:06.1234567"
    assert format_timestamp(value, "HH:mm:ss.fffffffzzz") == "04:05:06.1234567"
    assert format_timestamp(value + "Z", "HH:mm:ss.fffffffzzz") == "04:05:06.1234567+00:00"


def test_reopened_grid_calendar_sort_filter_and_expression_share_exact_ns(tmp_path):
    source = tmp_path / "clock.csv"
    values = [
        "epoch",
        "1969-12-31T23:59:59,999999999Z",
        "1970-01-01T00:00:00.0000000001Z",
        "1969-12-31T20:30:00.000000100-03:30",
        "1970-01-01T00:00:00+00:60",
        "1970-01-01T05:45:00.000000001+05:45",
        "1900-01-01T00:00:00Z",
        "2400-02-29T00:00:00Z",
        "not a date",
        "1970-01-01T00:00:00.0000000000Z",
    ]
    with source.open("w", newline="", encoding="utf-8") as out:
        writer = csv.writer(out)
        writer.writerow(["observed"])
        writer.writerows([v] for v in values)
    target = tmp_path / "clock.timeline"
    c = Case(target)
    try:
        c.import_csv(source, delimiter=",")
    finally:
        c.close()
    c = Case(target, read_only=True)
    try:
        assert [x[0] for x in c.page(View(sorts=[SortKey(0, "timestamp")]))] == [
            7,
            2,
            10,
            6,
            4,
            8,
            1,
            3,
            5,
            9,
        ]
        assert [
            x[0]
            for x in c.page(View(filters=[Filter(0, "date_eq", "1969-12-31T23:59:59.999999999Z")]))
        ] == [2]
        expr = parse_filter("DateDiffNanosecond(#1970-01-01#, [observed]) = -1", c.headers)
        assert [x[0] for x in c.page(View(expression=expr))] == [2]
        assert [x[1] for x in c.page(View())] == values
    finally:
        c.close()


def test_calendar_components_accept_only_real_clock_text(tmp_path):
    source = tmp_path / "fields.csv"
    with source.open("w", newline="", encoding="utf-8") as out:
        csv.writer(out).writerows(
            [
                ["When"],
                ["epoch"],
                ["1970-01-01T00:00:00,0000001Z"],
                ["1970-01-01T01:02:03+00:60"],
                ["1970-01-01T00:00:00Z"],
            ]
        )
    c = Case(tmp_path / "fields.timeline")
    try:
        c.import_csv(source, delimiter=",")
        view = View(expression=parse_filter("GetYear([When]) = 1970", c.headers))
        assert [row[0] for row in c.page(view)] == [2, 4]
        view = View(
            expression=parse_filter("GetYear(#1970-01-01T01:02:03+00:60#) = 1970", c.headers)
        )
        assert c.count(view) == 0
    finally:
        c.close()


@pytest.mark.parametrize(
    "win,expected", [(True, "1969-12-31T23:59:59.999999999+00:00"), (False, None)]
)
def test_birth_clock_uses_legacy_creation_time_only_on_windows(monkeypatch, win, expected):
    from types import SimpleNamespace

    from fireblade.core import timestamps

    monkeypatch.setattr(
        timestamps, "sys", SimpleNamespace(platform="win32" if win else "linux"), raising=False
    )
    info = SimpleNamespace(st_ctime_ns=-1, st_ctime=-1e-9)
    assert timestamps.stat_time(info, "st_birthtime") == expected


@pytest.mark.parametrize(
    "raw", [-11644473600000000000, -1001, -101, -100, -1, 0, 1, 100, 999, 1001, 9223372036854775808]
)
def test_signed_nanosecond_render_and_range_bound_are_exact(raw):
    seconds, nanos = divmod(raw, 10**9)
    whole = datetime(1970, 1, 1, tzinfo=UTC) + timedelta(seconds=seconds)
    rendered = time_from_ns(raw)
    assert datetime.fromisoformat(rendered).replace(microsecond=0) == whole
    assert range_bound(rendered, "UTC") == epoch_ns(whole, nanos) == raw
