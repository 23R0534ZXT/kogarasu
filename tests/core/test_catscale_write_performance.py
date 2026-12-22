"""Bound the real serialization work without a machine-specific time threshold."""

import csv
from pathlib import Path

from fireblade.core import catscale


def test_stable_catscale_schema_serializes_each_record_once(tmp_path, monkeypatch):
    source = tmp_path / "catscale_out" / "System_Info" / "host-20230813-1347-release.txt"
    source.parent.mkdir(parents=True)
    values = {f"Property{index}": f"value-{index:04}" for index in range(500)}
    source.write_text("".join(f"{key}={value}\n" for key, value in values.items()))
    output = tmp_path / "output"
    output.mkdir()
    serialized = 0
    native_writer = csv.writer

    class ObservedWriter:
        def __init__(self, stream, *args, **kwargs):
            self.writer = native_writer(stream, *args, **kwargs)

        def writerow(self, row):
            nonlocal serialized
            serialized += 1
            return self.writer.writerow(row)

    monkeypatch.setattr(csv, "writer", ObservedWriter)
    report = catscale.parse(source, output)

    assert report["structured"] == len(values)
    assert report["raw"] == 0
    assert report["warnings"] == []
    assert len(report["outputs"]) == 1
    with Path(report["outputs"][0]["csv"]).open(newline="", encoding="utf-8") as stream:
        reader = csv.DictReader(stream)
        assert "PID" not in reader.fieldnames
        assert {row["Clé"]: row["Valeur"] for row in reader} == values
    # A stable family should not write a wide intermediate CSV and then copy
    # every record again solely to remove its unused columns.
    assert serialized <= len(values) + 2


def test_growing_schema_copies_the_canonical_tail_without_reserializing_rows(tmp_path, monkeypatch):
    source = tmp_path / "process-details.txt"
    records = ["Name:\tcollector\nPid:\t7"]
    records += [
        f'Name:\tprocess-{index}, "été"\nPPid:\t{index}\nNote:\t' + "évidence," * 700
        for index in range(160)
    ]
    source.write_text("\n".join(records) + "\n", encoding="utf-8")
    output = tmp_path / "output"
    output.mkdir()
    native_writer = csv.writer
    serialized = 0

    class ObservedWriter:
        def __init__(self, stream, *args, **kwargs):
            self.writer = native_writer(stream, *args, **kwargs)

        def writerow(self, row):
            nonlocal serialized
            serialized += 1
            return self.writer.writerow(row)

    monkeypatch.setattr(csv, "writer", ObservedWriter)
    report = catscale.parse(
        source, output, label="catscale_out/Process_and_Network/process-details.txt"
    )
    assert report["structured"] == len(records)
    assert not report["warnings"]
    with Path(report["outputs"][0]["csv"]).open(newline="", encoding="utf-8") as stream:
        rows = list(csv.DictReader(stream))
    assert [row["Texte brut"] for row in rows] == records
    assert rows[0]["PID"] == "7" and rows[0]["PPID"] == ""
    assert [(row["PID"], row["PPID"]) for row in rows[1:]] == [
        ("", str(index)) for index in range(160)
    ]
    assert serialized <= len(records) + 6
