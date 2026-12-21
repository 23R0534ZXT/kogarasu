import csv
import os
import struct

from fireblade.core import generic_files
from fireblade.core.timestamps import range_bound


def test_standalone_binary_inventory_retains_nanoseconds(tmp_path):
    source = tmp_path / "sample.bin"
    source.write_bytes(b"\x00\x01\x02")
    os.utime(source, ns=(1_700_000_000_000_000_000, 1_700_000_000_123_456_789))
    # NTFS stores 100 ns units; retain the exact timestamp the filesystem recorded.
    stored_mtime_ns = source.stat().st_mtime_ns
    result = generic_files.parse(source, tmp_path)
    with open(result["outputs"][0]["csv"], newline="") as stream:
        [row] = csv.DictReader(stream)
    assert range_bound(row["Modified (UTC)"], "UTC") == stored_mtime_ns


def test_inventory_uses_acquisition_clocks_for_rows_and_receipts(tmp_path):
    observed, local, unknown = [tmp_path / name for name in ("observed", "local", "unknown")]
    for path in (observed, local, unknown):
        path.write_bytes(b"\0")
    acquired = {
        observed: {
            "modified": "2021-11-08T08:30:01.123456789+00:00",
            "created": "2020-05-01T04:30:00+00:00",
            "accessed": "2021-11-08T08:30:00.000000001+00:00",
        },
        local: {"modified": "2018-11-04T01:30:00", "created": None, "accessed": None},
        unknown: {"modified": None},
    }
    receipts = {}
    target = tmp_path / "inventory.csv"
    generic_files.write_inventory(
        list(acquired),
        target,
        evidence_entries=acquired,
        on_row=lambda path, row: receipts.update({path: dict(row)}),
    )
    with target.open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert rows[0]["Modified (UTC)"] == acquired[observed]["modified"]
    assert rows[0]["Created (UTC)"] == acquired[observed]["created"]
    assert rows[0]["Accessed (UTC)"] == acquired[observed]["accessed"]
    assert rows[1]["Modified (local)"] == acquired[local]["modified"]
    assert rows[1]["Modified (UTC)"] == rows[2]["Modified (UTC)"] == ""
    for path, row in zip(acquired, rows, strict=True):
        assert receipts[path]["Modified (UTC)"] == row["Modified (UTC)"]


def test_pe_unknown_coff_timestamp_does_not_create_a_compilation_date(tmp_path):
    # PE/COFF TimeDateStamp reserves both 0 and 0xffffffff as non-meaningful values.
    source = tmp_path / "header-only.bin"
    header = bytearray(256)
    header[:2] = b"MZ"
    struct.pack_into("<I", header, 0x3C, 0x80)
    header[0x80:0x84] = b"PE\0\0"
    struct.pack_into("<HHI", header, 0x84, 0x14C, 0, 0xFFFFFFFF)
    source.write_bytes(header)
    assert generic_files.inventory_row(source)["Compiled (UTC)"] == ""
