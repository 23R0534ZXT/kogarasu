"""Real Apache/utmpdump clocks survive parsing and exact timeline placement."""

import csv
import json
from contextlib import contextmanager

import pytest

from fireblade.core import linux_logs
from fireblade.core.collection import Collection, ToolPack
from fireblade.core.engine import Case
from fireblade.core.linux_log_formats import enrich
from fireblade.core.models import AnalysisSnapshot, View
from fireblade.core.sessions import read_session
from fireblade.core.timeline import TimelineStore
from fireblade.core.workspace_reader import WorkspaceReader

APACHE = "[Sun Aug 13 08:39:38.431867 2023] [mpm_event:notice] [pid 3269:tid 140483509861440] AH00489: Apache/2.4.41 (Ubuntu) configured -- resuming normal operations"
UTMPDUMP = [
    "[2] [00000] [~~  ] [reboot  ] [~           ] [5.4.0-156-generic   ] [0.0.0.0        ] [2023-08-13T08:32:01,725712+00:00]",
    "[7] [01859] [tty1] [webadmin] [tty1        ] [                    ] [0.0.0.0        ] [2023-08-13T08:36:17,702349+00:00]",
    "[1] [00053] [~~  ] [runlevel] [~           ] [5.4.0-156-generic   ] [0.0.0.0        ] [2023-08-13T08:32:24,576497+00:00]",
    "[8] [02274] [ts/0] [        ] [pts/0       ] [                    ] [192.168.21.120 ] [2023-08-13T13:08:17,339817+00:00]",
    "[7] [20358] [ts/1] [webadmin] [pts/1       ] [192.168.21.120      ] [192.168.21.120 ] [2023-08-13T13:01:49,010372+00:00]",
]


@contextmanager
def timeline(documents, zone="UTC"):
    store = TimelineStore(memory_mb=64)
    try:
        store.build(WorkspaceReader(documents), {}, timezones={doc.path: zone for doc in documents})
        assert all(not source["error"] for source in store.sources), store.sources
        yield store
    finally:
        store.close()


def imported_csv(tmp_path, headers, rows):
    source = tmp_path / "clocks.csv"
    with source.open("w", encoding="utf-8", newline="") as output:
        writer = csv.writer(output)
        writer.writerow(headers)
        writer.writerows(rows)
    case = Case(tmp_path / "clocks.timeline")
    try:
        info = case.import_csv(source)
    finally:
        case.close()
    return AnalysisSnapshot(str(case.path), info, View(), b"")


@pytest.mark.parametrize(
    ("zone", "expected", "offset"),
    [
        ("UTC", 1691915978431867000, 0),
        ("Europe/Paris", 1691908778431867000, 7200),
        ("UTC+05:45", 1691895278431867000, 20700),
    ],
)
def test_real_apache_clock_uses_analyst_source_zone_without_rewriting_source(
    tmp_path, zone, expected, offset
):
    source = tmp_path / "error.log"
    source.write_text(APACHE + "\n")
    output = tmp_path / "parsed"
    output.mkdir()
    report = linux_logs.parse(source, output)
    assert report["structured"] == 1
    with open(report["outputs"][0]["csv"], encoding="utf-8", newline="") as stream:
        (parsed,) = list(csv.DictReader(stream))
    assert parsed["Texte brut"] == APACHE
    assert parsed["Horodatage"] == "Sun Aug 13 08:39:38.431867 2023"
    assert not parsed["Horodatage UTC"]
    document = imported_csv(tmp_path, list(parsed), [list(parsed.values())])
    with timeline([document], zone) as store:
        (row,) = store.page(clock_details=True)["rows"]
        assert (row[2], row[3], row[8]) == (expected, parsed["Horodatage"], "Horodatage")
        assert row[9:] == ("assumed", zone, offset)


@pytest.mark.parametrize(
    ("clock", "expected", "zone", "offset"),
    [
        ("Sun Aug 13 08:39:38.431867123 2023 +0200", 1691908778431867123, "+02:00", 7200),
        (
            "Sun Aug 13 08:39:38,431867123 2023 Europe/Paris",
            1691908778431867123,
            "Europe/Paris",
            7200,
        ),
        ("Sun Aug 13 08:39:38.000000001 2023 Z", 1691915978000000001, "UTC", 0),
        ("Fri Dec 15 23:30:00.123456789 2023 -0500", 1702701000123456789, "-05:00", -18000),
    ],
)
def test_ctime_calendar_order_keeps_nanoseconds_and_explicit_zone(
    tmp_path, clock, expected, zone, offset
):
    document = imported_csv(tmp_path, ["Timestamp"], [[clock]])
    with timeline([document], "Asia/Tokyo") as store:
        (row,) = store.page(clock_details=True)["rows"]
        assert (row[2], row[3]) == (expected, clock)
        assert row[9:] == ("explicit", zone, offset)


@pytest.mark.parametrize(
    "clock",
    [
        "Sun Foo 13 08:39:38.431867123 2023",
        "Sun Feb 30 08:39:38.431867123 2023",
        "Sun Aug 13 08:39:38.431867123",
        "Aug 13 08:39:38",
        "Sun Aug 13 08:39:38.4318671234 2023",
    ],
)
def test_incomplete_or_invalid_ctime_calendars_stay_unplaced(tmp_path, clock):
    document = imported_csv(tmp_path, ["Timestamp"], [[clock]])
    with timeline([document]) as store:
        (row,) = store.page()["rows"]
        assert row[2] is None
        assert row[3] == clock


def test_ctime_explicit_offset_conflicting_with_declared_header_is_unplaced(tmp_path):
    document = imported_csv(
        tmp_path, ["Timestamp (UTC)"], [["Sun Aug 13 08:39:38.431867123 2023 +0200"]]
    )
    with timeline([document]) as store:
        (row,) = store.page(clock_details=True)["rows"]
        assert row[2] is None
        assert row[9] == "conflict"


def test_all_five_public_utmpdump_rows_keep_actual_clocks_and_named_fields(tmp_path):
    source = tmp_path / "catscale_out" / "Logs" / "webserver002-20230813-1347-last-utmpdump.txt"
    source.parent.mkdir(parents=True)
    source.write_text("\n".join(UTMPDUMP) + "\n")
    collection = Collection(
        source.parent.parent, tmp_path / "case", ToolPack(tmp_path / "no-engines")
    )
    assert collection.parse()["status"] == "complete"
    documents, _ = read_session(collection.output / "collection.fireblade-session")
    assert len(documents) == 1
    case = Case(documents[0].path, read_only=True)
    try:
        parsed = [dict(zip(case.headers, row[1:], strict=True)) for row in case.page(View())]
    finally:
        case.close()
    assert [row["Format"] for row in parsed] == ["utmpdump"] * 5
    assert [row["Texte brut"] for row in parsed] == UTMPDUMP
    assert [row["PID"] for row in parsed] == ["00000", "01859", "00053", "02274", "20358"]
    assert [row["Événement"] for row in parsed] == ["2", "7", "1", "8", "7"]
    assert [row["Utilisateur"] for row in parsed] == [
        "reboot",
        "webadmin",
        "runlevel",
        None,
        "webadmin",
    ]
    assert [row["Chemin"] for row in parsed] == ["~", "tty1", "~", "pts/0", "pts/1"]
    assert parsed[4]["Adresse distante"] == "192.168.21.120"
    assert json.loads(parsed[0]["Champs"]) == {
        "ut_type": "2",
        "ut_pid": "00000",
        "ut_id": "~~  ",
        "ut_user": "reboot  ",
        "ut_line": "~           ",
        "ut_host": "5.4.0-156-generic   ",
        "ut_addr_v6": "0.0.0.0        ",
        "ut_tv": "2023-08-13T08:32:01,725712+00:00",
    }
    expected = [
        1691915521725712000,
        1691915777702349000,
        1691915544576497000,
        1691932097339817000,
        1691931709010372000,
    ]
    with timeline(documents, "Asia/Tokyo") as store:
        rows = {row[1]: row for row in store.page(clock_details=True)["rows"]}
        assert [rows[i][2] for i in range(1, 6)] == expected
        assert all(rows[i][9:] == ("explicit", "+00:00", 0) for i in range(1, 6))


def test_utmpdump_shape_without_filename_hint_keeps_ipv6_and_nanosecond_offset_clock(tmp_path):
    raw = "[7] [00042] [ts/0] [alice   ] [pts/0       ] [host.example        ] [2001:db8::1    ] [2024-02-07T10:10:11.123456789-03:30]"
    fields = enrich(linux_logs.text_fields(raw, "auth.log"), raw)
    assert (fields["Format"], fields["Hôte"], fields["Adresse distante"]) == (
        "utmpdump",
        "host.example",
        "2001:db8::1",
    )
    assert fields["Horodatage"] == "2024-02-07T10:10:11.123456789-03:30"
    assert fields["Horodatage UTC"] == "2024-02-07T13:40:11.123456789+00:00"
    document = imported_csv(tmp_path, list(fields), [list(fields.values())])
    with timeline([document], "Asia/Tokyo") as store:
        (row,) = store.page()["rows"]
        assert row[2] == 1707313211123456789


@pytest.mark.parametrize(
    "raw",
    [
        UTMPDUMP[0].rsplit(" [", 1)[0],
        UTMPDUMP[0].replace("2023-08-13", "2023-02-30"),
        UTMPDUMP[0].replace("[2]", "[12]", 1),
        UTMPDUMP[0].replace("0.0.0.0        ", "not-an-address "),
        UTMPDUMP[0] + " trailing garbage",
        UTMPDUMP[0].replace("+00:00", ""),
        UTMPDUMP[0].replace("[00000]", "[invalid]"),
    ],
)
def test_malformed_utmpdump_candidates_remain_visible_raw_records(tmp_path, raw):
    source = tmp_path / "last-utmpdump.txt"
    source.write_text(raw + "\n")
    output = tmp_path / "parsed"
    output.mkdir()
    report = linux_logs.parse(source, output)
    with open(report["outputs"][0]["csv"], encoding="utf-8", newline="") as stream:
        (row,) = list(csv.DictReader(stream))
    assert row["Lecture"] == "Raw"
    assert row["Texte brut"] == raw
    assert not row["Horodatage"]


@pytest.mark.parametrize(
    "name",
    [
        "utmpdump-lab-20230813-1347-dmesg.txt",
        "node-20230813-1347-dmesg.txt",
        "custom-utmpdump-lab-dmesg.txt",
        "utmpdump-lab-20230813-1347-unknown.txt",
    ],
)
def test_hostname_token_does_not_override_the_actual_monotonic_report(name):
    fields = linux_logs.text_fields("[    2.345] kernel message", name)
    assert fields == {
        "Format": "Kernel monotonic",
        "Horodatage": "2.345",
        "Détail": "kernel message",
    }


@pytest.mark.parametrize(
    "raw",
    [
        UTMPDUMP[0].replace("2023-08-13", "2023-02-30"),
        UTMPDUMP[0].replace("[2]", "[12]", 1),
        UTMPDUMP[0].replace("0.0.0.0        ", "not-an-address "),
        UTMPDUMP[0].replace("+00:00", ""),
        UTMPDUMP[0].replace("[00000]", "[invalid]"),
        UTMPDUMP[0] + " trailing garbage",
        "[2] [message] [a] [b] [c] [d] [e] [f]",
        "[2] [12345] [a] [b] [c] [d] [e] [f]",
    ],
)
def test_malformed_eight_field_schema_is_raw_under_an_arbitrary_filename(tmp_path, raw):
    source = tmp_path / "arbitrary.log"
    source.write_text(raw + "\n")
    output = tmp_path / "parsed"
    output.mkdir()
    report = linux_logs.parse(source, output)
    with open(report["outputs"][0]["csv"], encoding="utf-8", newline="") as stream:
        (row,) = list(csv.DictReader(stream))
    assert row["Lecture"] == "Raw"
    assert row["Texte brut"] == raw
    assert not row["Horodatage"]


@pytest.mark.parametrize("name", ["utmpdump.txt", "last-utmpdump.txt", "custom-last-utmpdump.txt"])
def test_exact_report_leaf_or_suffix_keeps_truncated_utmpdump_raw(name):
    assert linux_logs.text_fields(UTMPDUMP[0].rsplit(" [", 1)[0], name) == {}


@pytest.mark.parametrize(
    ("raw", "fmt", "clock"),
    [
        ("[    0.123456] device ready", "Kernel monotonic", "0.123456"),
        ("[2] [message] kernel message", "Kernel monotonic", "2"),
        ("[2] [12345] kernel message", "Kernel monotonic", "2"),
        ("Aug 13 08:14:21 server kernel: device ready", "Syslog", "Aug 13 08:14:21"),
    ],
)
def test_real_monotonic_and_yearless_syslog_are_not_invented_wall_clocks(tmp_path, raw, fmt, clock):
    fields = linux_logs.text_fields(raw, "kernel.log")
    assert (fields.get("Format"), fields.get("Horodatage")) == (fmt, clock)
    document = imported_csv(tmp_path, ["Horodatage", "Texte brut"], [[clock, raw]])
    with timeline([document]) as store:
        (row,) = store.page()["rows"]
        assert row[2] is None
