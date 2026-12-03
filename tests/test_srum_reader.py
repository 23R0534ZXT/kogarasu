"""SRUM on Linux: SrumECmd cannot start there, the native reader takes SRUDB.dat."""

import os
from pathlib import Path

import pytest

SAMPLE = os.environ.get("FIREBLADE_SRUM_SAMPLE", "")


def test_a_srudb_is_read_by_the_native_reader_where_srumecmd_cannot_run(tmp_path, monkeypatch):
    from fireblade.core import collection

    probe = tmp_path / "SRUDB.dat"
    probe.write_bytes(b"\x00" * 64)
    monkeypatch.setattr(collection, "WINDOWS", False)
    assert collection.identify(probe) == ["SRUM"]
    monkeypatch.setattr(collection, "WINDOWS", True)
    assert collection.identify(probe) == ["SrumECmd"]


@pytest.mark.skipif(not SAMPLE, reason="set FIREBLADE_SRUM_SAMPLE to a real SRUDB.dat")
def test_a_real_srudb_becomes_one_table_per_provider_with_its_applications_and_dates(tmp_path):
    from fireblade.core.srum import parse

    result = parse(Path(SAMPLE), tmp_path)
    tables = {item["table"]: item["rows"] for item in result["outputs"]}
    assert tables and all(count > 0 for count in tables.values())
    first = Path(result["outputs"][0]["csv"]).read_text(encoding="utf-8").splitlines()
    header = first[0]
    if header.startswith("Id,Timestamp,ExeInfo"):  # a provider SrumECmd also writes
        assert "T" in first[1].split(",")[1], "the timestamp reads as a date"
    else:
        assert header.startswith("SRUM_Table,SRUM_Record,Timestamp,Application,User")
        assert "T" in first[1].split(",")[2], "the timestamp reads as a date"


def _catalog():
    from fireblade.core import profiles

    return {profile.name: list(profile.signature) for profile in profiles.all_profiles()}


def test_the_native_columns_are_srumecmds_for_every_provider_it_also_writes():
    from fireblade.core.srum import SRUMECMD, srumecmd_header, srumecmd_layout

    catalog = _catalog()
    for provider, (name, wanted, aliases) in SRUMECMD.items():
        columns = ["AutoIncId", "TimeStamp", "AppId", "UserId"] + [
            aliases.get(column, column) for column in wanted
        ]
        layout = srumecmd_layout(provider, columns)
        assert layout is not None, provider
        assert srumecmd_header(layout) == catalog[name], (name, srumecmd_header(layout))


def test_a_provider_the_database_cannot_fill_keeps_its_own_columns():
    from fireblade.core.srum import srumecmd_layout

    assert srumecmd_layout("NetworkUsage", ["AutoIncId", "TimeStamp", "BytesSent"]) is None
    assert srumecmd_layout("SdpCpuProvider", ["ProcessorTime"]) is None, "not a SrumECmd table here"


def test_a_native_row_reads_like_a_srumecmd_row_and_the_desktop_profile_applies():
    from fireblade.core import profiles
    from fireblade.core.srum import srumecmd_header, srumecmd_layout, srumecmd_row

    columns = [
        "AutoIncId", "TimeStamp", "AppId", "UserId", "InterfaceLuid", "L2ProfileId",
        "L2ProfileFlags", "BytesSent", "BytesRecvd",
    ]  # fmt: skip
    layout = srumecmd_layout("NetworkUsage", columns)
    header = srumecmd_header(layout)
    row = srumecmd_row(
        layout,
        7,
        {
            "AutoIncId": 41,
            "AppId": 5,
            "UserId": 9,
            "InterfaceLuid": 71 << 48,
            "BytesSent": 1200,
            "BytesRecvd": 3400,
            "L2ProfileId": 268435456,
            "L2ProfileFlags": 0,
        },
        "2026-11-01T10:00:00",
        r"\Device\HarddiskVolume3\Windows\System32\svchost.exe",
        "S-1-5-18",
    )
    got = dict(zip(header, row))
    assert got["Id"] == "41" and got["Timestamp"] == "2026-11-01T10:00:00"
    assert got["ExeInfo"].endswith("svchost.exe") and got["Sid"] == "S-1-5-18"
    assert got["UserName"] == "LOCAL SYSTEM" and got["SidType"] == "WellKnown"
    assert got["BytesReceived"] == "3400" and got["BytesSent"] == "1200"
    assert got["InterfaceType"] == "IEEE80211"
    assert got["ProfileName"] == "" and got["ExeInfoDescription"] == "", "not guessed"
    assert profiles.detect_profile(header).name == "NetworkUsage"


def test_an_unknown_sid_is_kept_as_a_sid_and_its_name_is_not_invented():
    from fireblade.core.srum import srumecmd_header, srumecmd_layout, srumecmd_row

    layout = srumecmd_layout(
        "PushNotifications",
        [
            "AutoIncId",
            "TimeStamp",
            "AppId",
            "UserId",
            "NetworkType",
            "NotificationType",
            "PayloadSize",
        ],
    )
    got = dict(
        zip(
            srumecmd_header(layout),
            srumecmd_row(
                layout,
                1,
                {"NotificationType": 4, "PayloadSize": 10},
                "",
                "app",
                "S-1-5-21-1-2-3-1001",
            ),
        )
    )
    assert got["Sid"] == "S-1-5-21-1-2-3-1001" and got["SidType"] == "UnknownOrUserSid"
    assert got["UserName"] == "" and got["NotificationType"] == "4"


class _SyntheticRecord:
    def __init__(self, values):
        self.values = values

    def get(self, name):
        value = self.values.get(name)
        if isinstance(value, Exception):
            raise value
        return value


class _SyntheticTable:
    def __init__(self, name, records, fail=False):
        from types import SimpleNamespace

        self.name = name
        self._records = records
        self.columns = [SimpleNamespace(name=name) for name in records[0]]
        self.fail = fail

    def records(self):
        for row in self._records:
            yield _SyntheticRecord(row)
        if self.fail:
            raise ValueError("Unreadable ESE page")


def _install_synthetic_srum(monkeypatch, *providers, id_map=None, database_state=3):
    """Mock only the read-only ESE boundary; all SRUM export and CSV code is real."""
    from types import SimpleNamespace

    from dissect import esedb

    sid = b"\x01\x01" + b"\x00" * 5 + b"\x05" + b"\x12\x00\x00\x00"
    identity = _SyntheticTable(
        "SruDbIdMapTable",
        id_map
        or [
            {"IdIndex": 5, "IdType": 0, "IdBlob": "app.exe\0".encode("utf-16-le")},
            {"IdIndex": 9, "IdType": 3, "IdBlob": sid},
        ],
    )
    tables = [identity, *providers]
    db = SimpleNamespace(tables=lambda: tables, header=SimpleNamespace(dbstate=database_state))

    def fake_db(stream):
        assert stream.mode == "rb"
        return db

    def legacy_sru(stream):
        from dissect.util.sid import read_sid

        def resolve(index):
            for row in identity.records():
                if row.get("IdIndex") == index:
                    blob = row.get("IdBlob")
                    return (
                        blob.decode("utf-16-le").rstrip("\0")
                        if row.get("IdType") == 0
                        else read_sid(blob)
                    )
            raise IndexError(index)

        return SimpleNamespace(db=fake_db(stream), resolve_id=resolve)

    monkeypatch.setattr(esedb, "EseDB", fake_db)
    try:
        from dissect.database.ese.tools import sru as legacy
    except ImportError:
        # The deprecated reader is not a required dependency of the new one.
        return
    monkeypatch.setattr(legacy, "SRU", legacy_sru)


def _synthetic_sru_export(tmp_path):
    from fireblade.core.srum import parse

    source = tmp_path / "SRUDB.dat"
    source.write_bytes(b"Synthetic ESE fixture")
    result = parse(source, tmp_path)
    assert source.read_bytes() == b"Synthetic ESE fixture"
    return result


def _exported_rows(result, provider):
    import csv

    target = next(item["csv"] for item in result["outputs"] if item["table"] == provider)
    with Path(target).open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def test_missing_application_identity_does_not_erase_the_valid_user(monkeypatch, tmp_path):
    _install_synthetic_srum(
        monkeypatch,
        _SyntheticTable(
            "{D10CA2FE-6FCF-4F6D-848E-B2E99266FA86}",
            [
                {
                    "AutoIncId": 42,
                    "TimeStamp": 45000.0,
                    "AppId": 999,
                    "UserId": 9,
                    "NetworkType": 2,
                    "NotificationType": 4,
                    "PayloadSize": 10,
                }
            ],
        ),
    )
    result = _synthetic_sru_export(tmp_path)
    row = _exported_rows(result, "PushNotification")[0]
    assert row["ExeInfo"] == "" and row["AppId"] == "999"
    assert row["Sid"] == "S-1-5-18"
    assert row["Timestamp"] == "2023-03-15T00:00:00+00:00"
    assert result["warnings"]


def test_network_connection_provider_converts_its_filetime_and_keeps_extra_columns(
    monkeypatch, tmp_path
):
    _install_synthetic_srum(
        monkeypatch,
        _SyntheticTable(
            "{DD6636C4-8929-4683-974E-22C046A43763}",
            [
                {
                    "AutoIncId": 1,
                    "TimeStamp": 45000.0,
                    "AppId": 5,
                    "UserId": 9,
                    "ConnectedTime": 60,
                    "ConnectStartTime": 133233120000000000,
                    "InterfaceLuid": 71 << 48,
                    "L2ProfileFlags": 0,
                    "L2ProfileId": 0,
                    "NewProviderValue": b"\x0a\x0b",
                }
            ],
        ),
    )
    result = _synthetic_sru_export(tmp_path)
    row = _exported_rows(result, "NetworkConnection")[0]
    assert row["ConnectStartTime"] == "2023-03-15T00:00:00+00:00"
    assert row["NewProviderValue"] == "hex:0a0b"
    assert row["ExeInfo"] == "app.exe"
    assert row["InterfaceType"] == "IEEE80211"


def test_a_damaged_provider_does_not_discard_its_readable_records_or_other_tables(
    monkeypatch, tmp_path
):
    _install_synthetic_srum(
        monkeypatch,
        _SyntheticTable(
            "{5C8CF1C7-7257-4F13-B223-970EF5939312}",
            [
                {
                    "AppId": 5,
                    "UserId": 9,
                    "TimeStamp": 45000.0,
                    "EndTime": 133233120000000000,
                }
            ],
            fail=True,
        ),
        _SyntheticTable("NewProvider", [{"SomeValue": 7}]),
    )
    result = _synthetic_sru_export(tmp_path)
    assert (
        _exported_rows(result, "AppTimelineProvider")[0]["EndTime"] == "2023-03-15T00:00:00+00:00"
    )
    assert _exported_rows(result, "NewProvider")[0]["SomeValue"] == "7"
    assert any("Unreadable ESE page" in warning for warning in result["warnings"])


def test_corrupt_map_row_is_not_fatal_and_dirty_database_is_reported(monkeypatch, tmp_path):
    _install_synthetic_srum(
        monkeypatch,
        _SyntheticTable(
            "{d10ca2fe-6fcf-4f6d-848e-b2e99266fa86}",
            [
                {
                    "AutoIncId": 42,
                    "TimeStamp": 45000.0,
                    "AppId": 5,
                    "UserId": 9,
                    "NetworkType": 2,
                    "NotificationType": 4,
                    "PayloadSize": 10,
                }
            ],
        ),
        id_map=[
            {"IdIndex": ValueError("Invalid mapping row"), "IdType": 0, "IdBlob": b""},
            {"IdIndex": 5, "IdType": 0, "IdBlob": "app.exe\0".encode("utf-16-le")},
            {
                "IdIndex": 9,
                "IdType": 3,
                "IdBlob": b"\x01\x01" + b"\x00" * 5 + b"\x05" + b"\x12\x00\x00\x00",
            },
        ],
        database_state=2,
    )
    result = _synthetic_sru_export(tmp_path)
    row = _exported_rows(result, "PushNotification")[0]
    assert row["ExeInfo"] == "app.exe" and row["Sid"] == "S-1-5-18"
    assert any("Invalid mapping row" in warning for warning in result["warnings"])
    assert any("no transaction logs were replayed" in warning for warning in result["warnings"])
