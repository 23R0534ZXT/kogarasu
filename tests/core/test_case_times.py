from datetime import datetime

from fireblade.core import timestamps


def test_case_time_keeps_subsecond_precision_and_the_calendar_day_at_the_instant():
    display = getattr(timestamps, "case_time", None)
    assert display is not None, "A shared case timezone formatter is required"
    assert (
        display("2025-12-31T23:10:01.123456789Z", "Europe/Paris")
        == "2026-01-01 00:10:01.123456789+01:00"
    )
    assert display("2026-07-01T22:10:01-03:00", "Asia/Kathmandu") == "2026-07-02 06:55:01+05:45"
    assert display("2026-10-25T00:30:00Z", "Europe/Paris").endswith("02:30:00+02:00")
    assert display("2026-10-25T01:30:00Z", "Europe/Paris").endswith("02:30:00+01:00")
    assert display("2026-03-29", "America/New_York") == "2026-03-29"
    assert display(datetime(2026, 1, 1)) == "2026-01-01 00:00:00Z"


def test_canonical_clock_only_assumes_a_zone_when_the_value_has_no_offset():
    canonical = getattr(timestamps, "canonical_time", None)
    assert canonical is not None, "Derived instants need a shared UTC representation"
    assert (
        canonical("2026-07-02 09:00:00.001234567", "Europe/Paris")
        == "2026-07-02T07:00:00.001234567Z"
    )
    assert canonical("2026-01-02T09:00:00-03:30", "Europe/Paris") == "2026-01-02T12:30:00Z"
    assert canonical("2026-05-01") == "2026-05-01"


def test_import_records_keep_host_filesystem_nanoseconds(tmp_path):
    import os

    from fireblade.core.collection import evidence_times

    source = tmp_path / "source.txt"
    source.write_text("Acquired")
    stamp = 1_767_225_600_123_456_789
    os.utime(source, ns=(stamp, stamp))
    # A host filesystem can have coarser clock resolution than the requested time.
    assert (
        timestamps.range_bound(evidence_times(source)["modified"], "UTC")
        == source.stat().st_mtime_ns
    )
