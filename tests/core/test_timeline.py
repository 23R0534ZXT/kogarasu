import csv
import hashlib
from pathlib import Path

import pytest

from fireblade.core.engine import Case
from fireblade.core.errors import OperationCancelled
from fireblade.core.models import AnalysisSnapshot, Filter, View
from fireblade.core.timeline import TimelineStore, guess_time_column, guess_time_columns, utc_label
from fireblade.core.workspace_reader import WorkspaceReader


@pytest.fixture
def evidence(tmp_path):
    cases = []
    documents = []
    for n in range(2):
        source = tmp_path / f"source{n}.csv"
        with source.open("w", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(["Timestamp", "User", "SourceIP", "Path", "SHA256", "Description"])
            writer.writerows(
                [
                    [
                        "2026-01-01T00:00:00.000000001Z",
                        "Alice",
                        "10.0.0.1",
                        "C:/same",
                        "abc",
                        "first",
                    ],
                    [
                        "2026-01-01T01:00:00.000000002+01:00",
                        "bob",
                        "10.0.0.1",
                        "D:/other",
                        "def",
                        "second",
                    ],
                    ["2026-01-02 00:00:00", "Alice", "::1", "C:/same", "abc", "naive"],
                    ["broken", "alicia", "", "C:/without", "", "undated"],
                ]
            )
        case = Case(tmp_path / f"analysis{n}.timeline")
        case.import_csv(source)
        case.bookmark(1, "évidence")
        cases.append(case)
        documents.append(AnalysisSnapshot(str(case.path), case.info, View(), b""))
    store = TimelineStore(memory_mb=64)
    yield store, documents, cases
    store.close()
    for case in cases:
        case.close()


def build(store, documents, cases):
    # Inactive connections are closed, matching the application's ownership model.
    for case in cases[1:]:
        case.close()
    return store.build(WorkspaceReader(documents, active=cases[0]), {d.path: 0 for d in documents})


def test_cross_artifact_nanosecond_order_timezone_and_missing_dates(evidence):
    store, documents, cases = evidence
    sources = build(store, documents, cases)
    assert [(s["rows"], s["dated"], s["undated"], s["naive"]) for s in sources] == [
        (4, 3, 1, 1)
    ] * 2
    rows = store.page()["rows"]
    assert [(r[0], r[1]) for r in rows[:4]] == [(0, 1), (1, 1), (0, 2), (1, 2)]
    assert rows[2][2] - rows[0][2] == 1
    assert utc_label(rows[0][2]) == "2026-01-01 00:00:00.000000001 UTC"
    assert store.parse_time("2026-01-01T00:00:00.000000001Z") == rows[0][2]
    start, end, count, dated = store.extent()
    hist = store.histogram(start, end)
    assert sum(row[2] for row in hist["rows"]) == 6
    assert count == 8 and dated == 6
    assert store.page(start=start, end=start)["count"] == 2
    assert store.page(start=start, end=start, include_undated=True)["count"] == 4


@pytest.mark.parametrize(
    "kind,value,count",
    [("user", "alice", 4), ("ip", "10.0.0.1", 4), ("path", "c:/same", 4), ("hash", "abc", 4)],
)
def test_typed_correlation_exact_matching_across_sources(evidence, kind, value, count):
    store, documents, cases = evidence
    build(store, documents, cases)
    assert store.page(text=value, kind=kind, exact=True)["count"] == count
    assert store.page(text=value, kind=kind, exact=True, sources=[1])["count"] == count // 2
    assert store.page(text="' OR 1=1 --", kind=kind, exact=True)["count"] == 0
    assert store.page(bookmarks=True)["count"] == 2


def test_cancelled_rebuild_preserves_previous_index(evidence):
    store, documents, cases = evidence
    build(store, documents, cases)
    reader = WorkspaceReader(documents, active=cases[0])
    reader.interrupt()
    with pytest.raises(OperationCancelled):
        store.build(reader, {d.path: 0 for d in documents})
    assert store.page()["count"] == 8
    assert not (store.root / "bridge.csv").exists()


def test_timeline_reads_bounded_batches_without_writing_a_source_bridge(evidence, monkeypatch):
    from fireblade.core import collection_organization

    store, documents, cases = evidence
    spill = Path(str(cases[0].path) + ".tmp")
    spill.write_bytes(b"keep")
    monkeypatch.setattr(collection_organization, "MERGE_BATCH_ROWS", 2)
    sources = build(store, documents, cases)
    assert [source["rows"] for source in sources] == [4, 4]
    assert store.page(bookmarks=True)["count"] == 2
    assert store.page()["count"] == 8
    assert spill.read_bytes() == b"keep"


def test_timeline_reports_out_of_range_ids_instead_of_indexing_a_partial_source(
    evidence, monkeypatch
):
    from fireblade.core import collection_organization

    store, documents, cases = evidence
    cases[0].db.execute("UPDATE events SET __row_id=74 WHERE __row_id=4")
    monkeypatch.setattr(collection_organization, "MERGE_BATCH_ROWS", 2)
    sources = build(store, documents, cases)
    assert "row identifiers" in sources[0]["error"]
    assert sources[1]["rows"] == 4
    assert store.page(sources=[0])["count"] == 0


def test_unreadable_later_range_does_not_leave_part_of_a_source_in_the_timeline(
    evidence, monkeypatch
):
    from fireblade.core import collection_organization

    store, documents, cases = evidence
    cases[1].close()
    reader = WorkspaceReader(documents, active=cases[0])
    monkeypatch.setattr(collection_organization, "MERGE_BATCH_ROWS", 2)
    original_check = reader.check
    fail_next_range = False

    def progress(line):
        nonlocal fail_next_range
        if "analyse 1/2 · 2 événements indexés" in line:
            fail_next_range = True

    def check():
        nonlocal fail_next_range
        if fail_next_range:
            fail_next_range = False
            raise OSError("source became unavailable")
        original_check()

    monkeypatch.setattr(reader, "check", check)
    sources = store.build(reader, {doc.path: 0 for doc in documents}, progress=progress)
    assert sources[0]["error"] == "source became unavailable"
    assert sources[1]["rows"] == 4
    assert store.page(sources=[0])["count"] == 0
    assert store.page()["count"] == 4


def test_missing_source_database_does_not_hide_other_sources(evidence, tmp_path):
    store, documents, cases = evidence
    documents.append(
        AnalysisSnapshot(
            str(tmp_path / "missing.timeline"),
            {"path": "missing.csv", "headers": ["Date"]},
            View(),
            b"",
        )
    )
    sources = build(store, documents, cases)
    assert sources[-1]["error"] and store.page()["count"] == 8


def test_large_index_pagination_and_filters_use_whole_dataset(tmp_path):
    source = tmp_path / "source.csv"
    with source.open("w") as stream:
        stream.write("Timestamp,User,ID\n")
        for n in range(1800):
            stream.write(f"2026-01-01T00:00:00Z,user{n % 3},{n:08}\n")
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    case = Case(tmp_path / "case.timeline")
    case.import_csv(source)
    doc = AnalysisSnapshot(str(case.path), case.info, View(filters=[Filter(1, "eq", "user1")]), b"")
    store = TimelineStore(memory_mb=64)
    try:
        store.build(WorkspaceReader([doc], active=case), {doc.path: 0})
        assert store.page(text="user1", kind="user", exact=True)["count"] == 600
        assert [row[1] for row in store.page(offset=1750)["rows"]] == list(range(1751, 1801))
        tail = store.page(
            offset=595, sort="analysis", descending=True, text="user1", kind="user", exact=True
        )
        assert [row[1] for row in tail["rows"]] == [1787, 1790, 1793, 1796, 1799]
        store.build(WorkspaceReader([doc], active=case), {doc.path: 0}, respect_filters=True)
        assert store.page()["count"] == 600
        assert hashlib.sha256(source.read_bytes()).hexdigest() == before
    finally:
        store.close()
        case.close()


def test_dates_outside_int64_ns_range_still_filter_to_exact_nanosecond(tmp_path):
    source = tmp_path / "historical.csv"
    source.write_text(
        "Timestamp,User\n1601-01-01T00:00:00.000000001Z,a\n1601-01-01T00:00:00.000000002Z,b\n9999-01-01T00:00:00.000000001Z,c\n"
    )
    case = Case(tmp_path / "historical.timeline")
    case.import_csv(source)
    doc = AnalysisSnapshot(str(case.path), case.info, View(), b"")
    store = TimelineStore()
    try:
        store.build(WorkspaceReader([doc], active=case), {doc.path: 0})
        for row in store.page()["rows"]:
            assert store.page(start=row[2], end=row[2])["rows"] == [row]
            assert sum(item[2] for item in store.histogram(row[2], row[2])["rows"]) == 1
    finally:
        store.close()
        case.close()


def test_deep_timeline_page_fits_the_index_memory_budget(tmp_path):
    store = TimelineStore(tmp_path, memory_mb=64)
    try:
        store.db.execute(
            "INSERT INTO events(source,row_id,time_ns,source_time,summary,note) "
            "SELECT 0,n,n,'2026-01-02T03:04:05.' || lpad(n::VARCHAR,9,'0'), "
            "'Windows security event ' || n::VARCHAR || repeat(' raw field',30), 'record ' || n::VARCHAR "
            "FROM range(1,180001) r(n)"
        )
        page = store.page(offset=179998)
        assert page["count"] == 180000
        assert [(row[1], row[5]) for row in page["rows"]] == [
            (179999, "record 179999"),
            (180000, "record 180000"),
        ]
    finally:
        store.close()


def test_cancellation_after_inserted_batch_rolls_back_and_cleans_chunks(evidence):
    store, documents, cases = evidence
    build(store, documents, cases)
    reader = WorkspaceReader(documents, active=cases[0])
    seen = []

    def progress(message):
        if "événements indexés" in message:
            seen.append(message)
            reader.interrupt()

    with pytest.raises(OperationCancelled):
        store.build(reader, {d.path: 0 for d in documents}, progress=progress)
    assert seen and store.page()["count"] == 8
    assert not list(store.root.glob(".fireblade-import-*"))


def test_utc_suffix_wins_over_the_raw_column_it_was_derived_from():
    # A normalized analysis column must beat the raw column it came from,
    # even though both exist and the raw one is listed first.
    assert guess_time_column(["Horodatage", "Hôte", "Horodatage UTC"]) == 2
    assert guess_time_column(["DateHeure", "DateHeure UTC"]) == 1
    assert guess_time_column(["EventId", "CreatedOnUtc"]) == 1
    # Unchanged for a lone raw column and for a split date/time pair.
    assert guess_time_column(["date", "time"]) == 0


def test_naive_dates_are_indexed_as_utc_whatever_the_host_timezone(tmp_path):
    source = tmp_path / "naive.csv"
    source.write_text("Timestamp,User\n2026-01-02 00:00:00,a\n")
    case = Case(tmp_path / "naive.timeline")
    case.import_csv(source)
    document = AnalysisSnapshot(str(case.path), case.info, View(), b"")
    store = TimelineStore(memory_mb=64)
    try:
        assert store.db.execute("select current_setting('TimeZone')").fetchone()[0] == "UTC"
        # No explicit choice: the column is resolved against the analysis schema.
        sources = store.build(WorkspaceReader([document], active=case), {})
        assert sources[0]["column_name"] == "Timestamp" and sources[0]["naive"] == 1
        assert utc_label(store.page()["rows"][0][2]) == "2026-01-02 00:00:00 UTC"
    finally:
        store.close()
        case.close()


def test_saved_timeline_state_drops_pre_023_column_choices():
    from fireblade.core.timeline import saved_columns

    # 0.2.2 could persist an index guessed from the source headers.
    assert saved_columns({"columns": {"a.timeline": 2}}) == {}
    assert saved_columns({"version": 2, "columns": {"a.timeline": 2}}) == {"a.timeline": 2}
    assert saved_columns({"version": 2, "columns": {"a.timeline": None}}) == {"a.timeline": None}
    with pytest.raises(ValueError):
        saved_columns({"version": 2, "columns": {"a.timeline": "2"}})


def test_split_date_and_time_columns_are_combined(tmp_path):
    source = tmp_path / "iis.csv"
    source.write_text("date,time,cs-uri-stem\n2026-01-02,12:34:56,/index\n")
    case = Case(tmp_path / "iis.timeline")
    case.import_csv(source)
    document = AnalysisSnapshot(str(case.path), case.info, View(), b"")
    store = TimelineStore(memory_mb=64)
    try:
        # No explicit choice: the pair is detected and concatenated.
        sources = store.build(WorkspaceReader([document], active=case), {})
        assert sources[0]["combined"] and sources[0]["column_name"] == "date + time"
        assert utc_label(store.page()["rows"][0][2]) == "2026-01-02 12:34:56 UTC"
        # A real combined column still wins over the pair.
        assert guess_time_columns(["date", "time", "Timestamp"]) == 2
        assert guess_time_columns(["date", "time"]) == (0, 1)
        # A chosen pair on a source without one falls back to no date.
        sources = store.build(WorkspaceReader([document], active=case), {document.path: None})
        assert sources[0]["column"] is None and not sources[0]["combined"]
    finally:
        store.close()
        case.close()


def test_explicit_no_date_choice_is_respected(tmp_path):
    source = tmp_path / "nodate.csv"
    source.write_text("Timestamp,User\n2026-01-02T00:00:00Z,a\n")
    case = Case(tmp_path / "nodate.timeline")
    case.import_csv(source)
    document = AnalysisSnapshot(str(case.path), case.info, View(), b"")
    store = TimelineStore(memory_mb=64)
    try:
        sources = store.build(WorkspaceReader([document], active=case), {document.path: None})
        assert sources[0]["column"] is None and sources[0]["undated"] == 1
        # Still searchable, but outside every dated window.
        assert store.page()["count"] == 1
        assert store.page(start=-(10**30), end=10**30)["count"] == 0
    finally:
        store.close()
        case.close()


def test_an_event_summary_leaves_out_where_the_evidence_file_sits(tmp_path):
    source = tmp_path / "events.csv"
    source.write_text(
        "TimeCreated,EventId,Description,SourceFile,Fireblade_ArtifactSource\n"
        "2026-01-01T00:00:00Z,4624,Logon,/srv/cases/abc/evidence/C/Logs/Security.evtx,Security\n",
        encoding="utf-8",
    )
    case = Case(tmp_path / "events.timeline")
    case.import_csv(source)
    document = AnalysisSnapshot(str(case.path), case.info, View(), b"")
    store = TimelineStore(memory_mb=64)
    try:
        store.build(WorkspaceReader([document], active=case), {document.path: 0})
        summary = store.page()["rows"][0][4]
        assert "4624" in summary and "Logon" in summary
        assert "/srv/cases" not in summary and "Security" not in summary
    finally:
        store.close()
        case.close()


def test_mixed_artifact_clocks_report_the_field_used_for_each_record(tmp_path):
    source = tmp_path / "family.csv"
    source.write_text(
        "KeyLastWriteTimestamp,LastVisitTime,DeletedOn,Status,SerialNumber\n"
        "2026-04-04T15:00:00+02:00,,,,\n"
        ",2026-04-05 13:00:00,,,\n"
        ",,2026-04-06T13:00:00.123456789Z,,\n"
        ",,03/04/2026,2026-04-07,1774862011\n"
    )
    case = Case(tmp_path / "family.timeline")
    case.import_csv(source)
    document = AnalysisSnapshot(str(case.path), case.info, View(), b"")
    store = TimelineStore(memory_mb=64)
    try:
        stats = store.build(
            WorkspaceReader([document], active=case), {}, timezones={document.path: "Europe/Paris"}
        )
        assert (stats[0]["dated"], stats[0]["naive"]) == (3, 1)
        rows = store.page()["rows"]
        assert [utc_label(r[2]) for r in rows[:3]] == [
            "2026-04-04 13:00:00 UTC",
            "2026-04-05 11:00:00 UTC",
            "2026-04-06 13:00:00.123456789 UTC",
        ]
        assert [r[8] for r in rows[:3]] == ["KeyLastWriteTimestamp", "LastVisitTime", "DeletedOn"]
        assert rows[0][3] == "2026-04-04T15:00:00+02:00"
        assert rows[-1][2] is None
        stats = store.build(WorkspaceReader([document], active=case), {document.path: 1})
        assert stats[0]["dated"] == 1
    finally:
        store.close()
        case.close()


def test_explicit_utc_clock_beats_local_timezone_and_split_date_needs_a_clock(tmp_path):
    source = tmp_path / "dates.csv"
    source.write_text(
        "LastModifiedTimeUTC,date,time\n2026-04-04 12:00:00,,\n,2026-04-05,\n,2026-04-06,13:00:00\n"
    )
    case = Case(tmp_path / "dates.timeline")
    case.import_csv(source)
    document = AnalysisSnapshot(str(case.path), case.info, View(), b"")
    store = TimelineStore(memory_mb=64)
    try:
        store.build(
            WorkspaceReader([document], active=case), {}, timezones={document.path: "Europe/Paris"}
        )
        rows = store.page()["rows"]
        assert [(r[1], utc_label(r[2]), r[7]) for r in rows] == [
            (1, "2026-04-04 12:00:00 UTC", False),
            (3, "2026-04-06 11:00:00 UTC", True),
            (2, "Sans date", False),
        ]
    finally:
        store.close()
        case.close()


def test_explicit_numeric_units_preserve_source_and_reject_sentinel_dates(tmp_path):
    source = tmp_path / "epochs.csv"
    source.write_text(
        "UnixTimestampMs,FileTime,Identifier\n"
        "1704067200123,,123\n,133485408001234567,456\n,0,1704067200123\n"
    )
    case = Case(tmp_path / "epochs.timeline")
    case.import_csv(source)
    doc = AnalysisSnapshot(str(case.path), case.info, View(), b"")
    store = TimelineStore(memory_mb=64)
    try:
        stats = store.build(
            WorkspaceReader([doc], active=case), {}, timezones={doc.path: "America/New_York"}
        )
        assert (stats[0]["dated"], stats[0]["naive"]) == (2, 0)
        first, second, undated = store.page()["rows"]
        assert (utc_label(first[2]), first[3], first[8]) == (
            "2024-01-01 00:00:00.123000000 UTC",
            "1704067200123",
            "UnixTimestampMs",
        )
        assert (utc_label(second[2]), second[3], second[8]) == (
            "2024-01-01 00:00:00.123456700 UTC",
            "133485408001234567",
            "FileTime",
        )
        assert undated[2] is None
    finally:
        store.close()
        case.close()


def test_split_clock_with_an_explicit_offset_uses_the_evidence_zone(tmp_path):
    source = tmp_path / "access.csv"
    source.write_text("date,time,timezone\n2026-04-04,15:30:00,+03:00\n")
    case = Case(tmp_path / "access.timeline")
    case.import_csv(source)
    doc = AnalysisSnapshot(str(case.path), case.info, View(), b"")
    store = TimelineStore(memory_mb=64)
    try:
        store.build(WorkspaceReader([doc], active=case), {}, timezones={doc.path: "Europe/Paris"})
        row = store.page()["rows"][0]
        assert (utc_label(row[2]), row[7], row[8]) == (
            "2026-04-04 12:30:00 UTC",
            False,
            "date + time + timezone",
        )
    finally:
        store.close()
        case.close()


def test_tool_specific_utc_header_remains_a_clock():
    assert guess_time_columns(["PluginRecordUTC", "User"]) == 0
