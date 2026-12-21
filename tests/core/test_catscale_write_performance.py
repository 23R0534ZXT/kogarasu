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
