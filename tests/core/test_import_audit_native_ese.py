"""Reader boundary tests for exact ESE timestamp values."""

import csv
from pathlib import Path
from types import SimpleNamespace

from fireblade.core.srum import parse as parse_srum


class Record:
    def __init__(self, fields):
        self.fields = fields

    def get(self, column):
        return self.fields[column]


class Table:
    def __init__(self, name, fields):
        self.name = name
        self.columns = [SimpleNamespace(name=field) for field in fields]
        self.fields = fields

    def records(self):
        yield Record(self.fields)


def test_srum_time_conversion_is_additive_not_a_lossy_replacement(tmp_path, monkeypatch):
    from dissect import esedb

    # The reader intentionally normalizes OLE and FILETIME. The source bit
    # pattern and the last fractional digit must remain available alongside.
    identities = Table(
        "SruDbIdMapTable", dict(IdType=0, IdIndex=9, IdBlob="test app\0".encode("utf-16-le"))
    )
    table = Table(
        "{DD6636C4-8929-4683-974E-22C046A43763}",
        {
            "AutoIncId": 1,
            "TimeStamp": 4676362306390333121,
            "AppId": 9,
            "UserId": None,
            "ConnectedTime": 60,
            "ConnectStartTime": 132885731293361997,
            "InterfaceLuid": 6 << 48,
            "L2ProfileFlags": 1,
            "L2ProfileId": 0,
        },
    )

    def fake_db(stream):
        assert stream.mode == "rb"
        return SimpleNamespace(
            header=SimpleNamespace(dbstate=3), tables=lambda: [identities, table]
        )

    monkeypatch.setattr(esedb, "EseDB", fake_db)
    source = tmp_path / "SRUDB.dat"
    source.write_bytes(b"synthetic offline decoder fixture")
    result = parse_srum(source, tmp_path)
    assert not result["warnings"]
    with Path(result["outputs"][0]["csv"]).open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 1
    row = rows[0]
    assert row["Timestamp"] == "2022-02-05T22:19:00+00:00"
    assert row["ConnectStartTime"] == "2022-02-05T22:18:49.3361997+00:00"
    assert row["SRUM_Raw_TimeStamp"] == "4676362306390333121"
    assert row["SRUM_Raw_ConnectStartTime"] == "132885731293361997"


def test_webcache_unreadable_cells_make_the_affected_table_partial(tmp_path, monkeypatch):
    from dissect import esedb

    from fireblade.core.webcache import parse

    class BadRecord(Record):
        def get(self, column):
            if column == "ResponseHeaders":
                raise OSError("unreadable column")
            return super().get(column)

    class PartialTable(Table):
        def records(self):
            yield BadRecord(self.fields)

    containers = Table("Containers", dict(ContainerId=1, Name="History", Directory="History"))
    events = PartialTable(
        "Container_1", dict(ContainerId=1, Url="https://example.test/", ResponseHeaders=b"")
    )
    monkeypatch.setattr(
        esedb,
        "EseDB",
        lambda stream: SimpleNamespace(
            header=SimpleNamespace(dbstate=3), tables=lambda: [containers, events]
        ),
    )
    source = tmp_path / "WebCacheV01.dat"
    source.write_bytes(b"offline decoder fixture")
    result = parse(source, tmp_path)
    table = next(item for item in result["tables"] if item["table"] == "Container_1")
    assert table["rows"] == 1
    assert table["status"] == "partial"
    assert result["warning_count"] == 1
    target = next(item["csv"] for item in result["outputs"] if item["table"] == "Container_1")
    with Path(target).open(encoding="utf-8", newline="") as stream:
        row = next(csv.DictReader(stream))
    assert row["Url"] == "https://example.test/"
    assert "unreadable column" in row["WebCache_ReadError"]


def test_webcache_keeps_rows_from_both_readable_table_instances(tmp_path, monkeypatch):
    from dissect import esedb

    from fireblade.core.webcache import parse

    # ESE's catalog can include older/newer versions with reused names (the
    # pinned SRUM sample exhibits this). Do not map table objects by name.
    containers = Table("Containers", dict(ContainerId=1, Name="History", Directory="History"))
    first = Table("Container_1", dict(ContainerId=1, Url="https://example.test/first"))
    second = Table("Container_1", dict(ContainerId=1, Url="https://example.test/second"))
    monkeypatch.setattr(
        esedb,
        "EseDB",
        lambda stream: SimpleNamespace(
            header=SimpleNamespace(dbstate=3), tables=lambda: [containers, first, second]
        ),
    )
    source = tmp_path / "WebCacheV01.dat"
    source.write_bytes(b"ordinary decoder boundary fixture")
    outcome = parse(source, tmp_path)
    outputs = [item for item in outcome["outputs"] if item["table"] == "Container_1"]
    records = []
    for item in outputs:
        with Path(item["csv"]).open(encoding="utf-8", newline="") as stream:
            records.extend(csv.DictReader(stream))
    assert [row["Url"] for row in records] == [
        "https://example.test/first",
        "https://example.test/second",
    ]
    assert all(row["WebCache_Container"] == "History" for row in records)


def test_webcache_partial_iterator_retain_rows_and_table_receipt(tmp_path, monkeypatch):
    from dissect import esedb

    from fireblade.core.webcache import parse

    class InterruptedTable(Table):
        def records(self):
            yield Record(self.fields)
            raise OSError("remaining page unreadable")

    containers = Table("Containers", dict(ContainerId=1, Name="History", Directory="History"))
    events = InterruptedTable("Container_1", dict(ContainerId=1, Url="https://example.test/"))
    monkeypatch.setattr(
        esedb,
        "EseDB",
        lambda stream: SimpleNamespace(
            header=SimpleNamespace(dbstate=3), tables=lambda: [containers, events]
        ),
    )
    source = tmp_path / "WebCacheV01.dat"
    source.write_bytes(b"offline decoder boundary fixture")
    report = parse(source, tmp_path)
    table = next(item for item in report["tables"] if item["table"] == "Container_1")
    assert table["rows"] == 1 and table["status"] == "partial"
    assert "remaining page unreadable" in table["error"]
    assert any(item["table"] == "Container_1" and item["rows"] == 1 for item in report["outputs"])
