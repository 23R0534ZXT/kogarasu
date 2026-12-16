import csv

import pytest
from kogarasu_volweb_worker import __main__ as worker
from volatility3.framework import renderers

PEB_MASQUERADE = "volatility3.plugins.windows.malware.pebmasquerade.PebMasquerade"
PSLIST = "volatility3.plugins.windows.pslist.PsList"


@pytest.mark.parametrize(
    ("plugin_id", "expected_flags"),
    [
        (PEB_MASQUERADE, [("False", "True"), ("True", "False")]),
        (PSLIST, [("True", "False"), ("False", "True")]),
    ],
)
def test_worker_labels_peb_flags(tmp_path, monkeypatch, plugin_id, expected_flags):
    columns = [
        ("PID", int),
        ("EPROCESS_ImageFileName", str),
        ("EPROCESS_SeAudit_ImageFileName", str),
        ("PEB_ImageFilePath", str),
        ("PEB_ImageFilePath_Spoofed", bool),
        ("PEB_CommandLine_Spoofed", bool),
    ]
    grid = renderers.TreeGrid(
        columns,
        iter(
            [
                (0, (123, "fixture.exe", "fixture.exe", "fixture.exe", True, False)),
                (0, (456, "fixture.exe", "fixture.exe", "fixture.exe", False, True)),
            ]
        ),
    )
    monkeypatch.setattr(worker, "build_grid", lambda *_args: grid)
    request = worker.Request(
        tmp_path / "unused.raw", "windows", [(plugin_id, {})], (), "plugins", {}
    )
    result = worker.run_item(request, plugin_id, {}, tmp_path, tmp_path, 0, (0, 2, 4096), [])

    assert result["status"] == "complete"
    assert result["row_count"] == 2
    fields = [name for name, _ in columns] + ["__depth", "__path", "__parent_path"]
    assert result["fields"] == fields
    with (tmp_path / result["file"]).open(encoding="utf-8", newline="") as stream:
        reader = csv.DictReader(stream)
        assert reader.fieldnames == fields
        rows = list(reader)
    assert [row["PID"] for row in rows] == ["123", "456"]
    assert [
        (row["PEB_ImageFilePath_Spoofed"], row["PEB_CommandLine_Spoofed"]) for row in rows
    ] == expected_flags
