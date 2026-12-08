"""Filesystem time precision and provenance at browsing and capture boundaries."""

import gzip
import os
import struct
from pathlib import Path

import pytest

from fireblade.core.disk_browser import browse, image_entry, open_image
from tests.core.test_disk import LOG, fat_image
from tests.core.test_import_audit_disk import disk_collection, file_hash
from tests.core.test_import_audit_disk_native import MIB, blank_image, native, public_exfat


@pytest.mark.skipif(os.name != "posix", reason="POSIX inode status-change semantics")
def test_mounted_source_access_and_change_are_captured_before_first_header_read(tmp_path):
    logs = tmp_path / "source/var/log"
    logs.mkdir(parents=True)
    source = logs / "auth.log"
    source.write_bytes(LOG)
    os.utime(source, ns=(1_600_000_000_987_654_321, 1_700_000_000_123_456_789))
    before = source.stat()
    from fireblade.core.timestamps import time_from_ns

    job = disk_collection(logs.parent.parent, tmp_path / "case")
    report = job.parse()
    [capture] = report["disk"]["artifacts"]
    [document] = report["documents"]
    for row in (capture, report["files"][0], document["navigation"]):
        assert row["accessed"] == "2020-09-13T12:26:40.987654321+00:00"
        assert row["modified"] == "2023-11-14T22:13:20.123456789+00:00"
        assert row["changed"] == time_from_ns(before.st_ctime_ns)
        assert row["collected"] != row["accessed"] and row["created"] != row["changed"]


@pytest.mark.parametrize("recorded", [True, False])
def test_fat_last_access_preserves_date_only_or_absence(tmp_path, recorded):
    image = fat_image(tmp_path / "media.img")
    with image.open("r+b") as output:
        output.seek(34 * 512 + 18)
        output.write(struct.pack("<H", (44 << 9) | (2 << 5) | 29 if recorded else 0))
    before = file_hash(image)
    [entry] = browse(image, 1, "/VAR/LOG")["entries"]
    expected = "2024-02-29" if recorded else None
    assert entry["accessed"] == expected
    job = disk_collection(image, tmp_path / "case", source_kind="image")
    [capture] = job.parse()["disk"]["artifacts"]
    assert capture["accessed"] == expected and file_hash(image) == before


def test_ext4_inode_access_and_change_keep_signed_nanoseconds(tmp_path):
    tree = tmp_path / "volume"
    logs = tree / "var/log"
    logs.mkdir(parents=True)
    (logs / "auth.log").write_bytes(LOG)
    image = blank_image(tmp_path / "clock.img", 8 * MIB)
    native("mke2fs", "-q", "-F", "-t", "ext4", "-I", 256, "-d", tree, image)
    for name, value in (
        ("atime", "@4294967294"),
        ("atime_extra", 123456789 << 2),
        ("ctime", "@2209086245"),
        ("ctime_extra", (987654321 << 2) | 1),
    ):
        native("debugfs", "-w", "-R", f"set_inode_field /var/log/auth.log {name} {value}", image)
    oracle = native("debugfs", "-R", "stat /var/log/auth.log", image)
    assert "atime: 0xfffffffe:1d6f3454" in oracle and "ctime: 0x83abfb25:eb79a2c5" in oracle
    original = file_hash(image)
    [entry] = browse(image, 1, "/var/log")["entries"]
    expected = ("1969-12-31T23:59:58.123456789+00:00", "2040-01-02T03:04:05.987654321+00:00")
    assert (entry["accessed"], entry["changed"]) == expected
    [capture] = disk_collection(image, tmp_path / "case", source_kind="image").parse()["disk"][
        "artifacts"
    ]
    assert (capture["accessed"], capture["changed"]) == expected and file_hash(image) == original


def test_exfat_original_access_time_has_two_second_precision(tmp_path):
    image = public_exfat(
        "exfat.bin", "f246c09038c702a627b34b288b04c1a6253cc2e43dd7b07dc7e5b5bc867e3c20"
    )
    raw = image.read_bytes()[0x21AE0:0x21B00]
    assert struct.unpack_from("<I", raw, 16)[0] == 0x4E915709 and raw[24] == 0x88
    [entry] = browse(image, 1, "/", query="find_me.txt")["entries"]
    assert entry["accessed"] == "2019-04-17T08:56:18+00:00"
    with open_image(image) as view:
        path = image_entry(view, 1, "/find_me.txt")
        job = disk_collection(image, tmp_path / "case", source_kind="image")
        job.copy_artifact(path, "partition-1", "find_me.txt")
    assert job.disk["artifacts"][0]["accessed"] == entry["accessed"]


def test_ntfs_standard_information_four_distinct_filetimes_to_last_tick(tmp_path):
    original = Path(__file__).parents[1] / "fixtures/disks/ntfs.bin.gz"
    data = bytearray(gzip.decompress(original.read_bytes()))
    cluster_size = struct.unpack_from("<H", data, 11)[0] * data[13]
    mft = int.from_bytes(data[48:56], "little") * cluster_size
    assert data[mft : mft + 4] == b"FILE"
    first = mft + struct.unpack_from("<H", data, mft + 20)[0]
    assert struct.unpack_from("<I", data, first)[0] == 0x10
    std = first + struct.unpack_from("<H", data, first + 20)[0]
    epoch = 116_444_736_000_000_000
    struct.pack_into(
        "<QQQQ",
        data,
        std,
        epoch - 1,
        epoch + 1,
        epoch + 17_000_000_001_234_567,
        epoch + 22_089_888_009_876_543,
    )
    image = tmp_path / "ntfs.img"
    image.write_bytes(data)
    before = file_hash(image)
    with open_image(image) as view:
        path = image_entry(view, 1, "/$MFT")
        job = disk_collection(image, tmp_path / "case", source_kind="image")
        job.copy_artifact(path, "partition-1", "$MFT")
    capture = job.disk["artifacts"][0]
    assert capture["created"] == "1969-12-31T23:59:59.999999900+00:00"
    assert capture["modified"] == "1970-01-01T00:00:00.000000100+00:00"
    assert capture["changed"] == "2023-11-14T22:13:20.123456700+00:00"
    assert capture["accessed"] == "2040-01-01T00:00:00.987654300+00:00"
    assert file_hash(image) == before
