"""Geometry and identity checks on native partition tables in disposable regular files."""

import hashlib
import json
import os

import pytest

from fireblade.core.disk_browser import browse, image_entry, open_image
from tests.core.test_import_audit_disk import (
    AUTH,
    EXPECTED_AUTH,
    assert_capture,
    disk_collection,
    file_hash,
    log_rows,
)
from tests.core.test_import_audit_disk_native import MIB, blank_image, native

pytestmark = pytest.mark.skipif(os.name != "posix", reason="Native regular-file fixture writers")


def gpt_fixture(tmp_path, sector_size, partition_number=1):
    image = blank_image(tmp_path / "table.img", 12 * MIB)
    volume = blank_image(tmp_path / "fat.img", 1474560)
    native(
        "mkfs.fat", "-F", "12", "-s", "1", "-r", "256", "-S", sector_size, "-i", "10203040", volume
    )
    native("mmd", "-i", volume, "::/VAR")
    native("mmd", "-i", volume, "::/VAR/LOG")
    source = tmp_path / "original.log"
    source.write_bytes(AUTH)
    native("mcopy", "-i", volume, source, "::/VAR/LOG/AUTH.LOG")
    exported = tmp_path / "oracle.log"
    native("mcopy", "-i", volume, "::/VAR/LOG/AUTH.LOG", exported)
    assert exported.read_bytes() == AUTH

    start = 4 * MIB // sector_size
    count = volume.stat().st_size // sector_size
    reserved = f"{image}1: start={MIB // sector_size},size={MIB // sector_size},type=E3C9E316-0B5C-4DB8-817D-F92DF00215AE\n"
    spec = "label: gpt\nunit: sectors\n\n"
    if partition_number != 1:
        spec += reserved
    spec += f"{image}{partition_number}: start={start},size={count},type=uefi\n"
    options = []
    if sector_size != 512:
        if "--sector-size" not in native("sfdisk", "--help"):
            pytest.skip("This sfdisk version cannot create a 4Kn regular-file GPT fixture")
        options = ["--sector-size", sector_size]
    with (tmp_path / "spec.txt").open("w+") as script:
        script.write(spec)
        script.seek(0)
        native("sfdisk", *options, "--no-reread", "--no-tell-kernel", image, incoming=script)
    table = json.loads(native("sfdisk", *options, "--json", image))["partitiontable"]
    part = table["partitions"][-1]
    assert (table["sectorsize"], part["node"], part["start"], part["size"]) == (
        sector_size,
        f"{image}{partition_number}",
        start,
        count,
    )
    with image.open("r+b") as output:
        output.seek(start * sector_size)
        output.write(volume.read_bytes())
    image.chmod(0o444)
    return image, volume


@pytest.mark.parametrize("sector_size", [512, 4096])
def test_gpt_filesystem_includes_its_entire_last_sector(tmp_path, sector_size):
    image, volume = gpt_fixture(tmp_path, sector_size)
    original = file_hash(image)
    assert browse(image)["partitions"] == [{"index": 1, "type": "fat"}]
    with open_image(image) as view:
        fs = image_entry(view, 1, "/")._fs
        fs.volume.seek(0)
        assert fs.volume.read(volume.stat().st_size) == volume.read_bytes()
        assert image_entry(view, 1, "/VAR/LOG/AUTH.LOG").read_bytes() == AUTH
    report = disk_collection(image, tmp_path / "case", source_kind="image").parse()
    assert_capture(report, "VAR/LOG/AUTH.LOG", AUTH, "partition-1")
    [doc] = report["documents"]
    assert log_rows(doc) == EXPECTED_AUTH
    assert file_hash(image) == original


def test_gpt_after_reserved_and_empty_slots_keeps_table_number(tmp_path):
    image, _ = gpt_fixture(tmp_path, 512, partition_number=3)
    original = file_hash(image)
    assert browse(image)["partitions"] == [{"index": 3, "type": "fat"}]
    for absent in (1, 2):
        with pytest.raises(ValueError, match="Unknown"):
            browse(image, absent, "/")
    assert browse(image, 3, "/VAR/LOG")["entries"][0]["size"] == len(AUTH)
    report = disk_collection(image, tmp_path / "case", source_kind="image").parse()
    assert_capture(report, "VAR/LOG/AUTH.LOG", AUTH, "partition-3")
    [doc] = report["documents"]
    assert doc["navigation"]["partition"] == "partition-3" and log_rows(doc) == EXPECTED_AUTH
    assert file_hash(image) == original


@pytest.mark.parametrize("kind", ["mounted", "ext4"])
def test_case_distinct_database_captures_keep_their_own_wal(tmp_path, kind):
    from pathlib import Path

    from fireblade.core.engine import Case
    from tests.core.test_import_resilience_formats_sqlite import snapshot

    tree = tmp_path / "source"
    logs = tree / "var/log"
    logs.mkdir(parents=True)
    survey = logs / "Survey.db"
    lower = logs / "survey.db"
    wal = logs / "Survey.db-WAL"
    snapshot(tmp_path / "north", survey, "North", wal)
    if lower.exists():
        pytest.skip("Case-sensitive source and destination needed.")
    snapshot(tmp_path / "south", lower, "South", None)
    originals = {p.name: file_hash(p) for p in logs.iterdir()}
    source = tree
    if kind == "ext4":
        source = blank_image(tmp_path / "disk.img", 12 * MIB)
        native("mke2fs", "-q", "-F", "-t", "ext4", "-d", tree, source)
        exported = tmp_path / "wal-from-media"
        native("debugfs", "-R", f'dump /var/log/Survey.db-WAL "{exported}"', source)
        assert file_hash(exported) == originals[wal.name]
        source.chmod(0o444)
        image_hash = file_hash(source)
    job = disk_collection(
        source, tmp_path / "case", source_kind="mounted" if kind == "mounted" else "image"
    )
    job.read_everything = True  # Host's generic SQLite fallback, with no tool pack.
    report = job.parse()
    assert not report["disk"]["errors"]
    captures = report["disk"]["artifacts"]
    assert sorted((Path(c["relative"]).name, c["sha256"]) for c in captures) == sorted(
        originals.items()
    )
    by_db = {
        Path(entry["path"]).name: entry
        for entry in report["files"]
        if entry["path"].endswith(".db")
    }
    assert {Path(p).name for p in by_db[survey.name]["companions"]} == {wal.name}
    assert not by_db[lower.name].get("companions")
    seen = {}
    for doc in report["documents"]:
        case = Case(doc["path"])
        try:
            rows = case.rows_by_ids(range(1, case.info["rows"] + 1))
            field = case.headers.index("Label") + 1
            seen[Path(doc["navigation"]["relative"]).name] = [rows[n][field] for n in sorted(rows)]
        finally:
            case.close()
    assert seen == {"Survey.db": ["North first", "North second"], "survey.db": ["South first"]}
    assert originals == {p.name: file_hash(p) for p in logs.iterdir()}
    if kind == "ext4":
        assert file_hash(source) == image_hash


def test_mbr_extended_chain_keeps_logical_partition_numbers_and_independent_rows(tmp_path):
    from tests.core.test_disk import LOG, fat_image

    partition = fat_image(tmp_path / "fat.img").read_bytes()
    size = len(partition) // 512
    image = blank_image(tmp_path / "extended.img", 16 * MIB)
    starts = (2048, 10240, 16384)
    spec = f"""label: dos
unit: sectors

{image}1: start={starts[0]},size={size},type=1
{image}2: start=8192,size=16384,type=5
{image}5: start={starts[1]},size={size},type=1
{image}6: start={starts[2]},size={size},type=1
"""
    with (tmp_path / "table.txt").open("w+") as script:
        script.write(spec)
        script.seek(0)
        native("sfdisk", "--no-reread", "--no-tell-kernel", image, incoming=script)
    table = json.loads(native("sfdisk", "--json", image))["partitiontable"]
    assert [(p["node"], p["start"]) for p in table["partitions"]] == [
        (f"{image}{i}", s)
        for i, s in zip((1, 2, 5, 6), (starts[0], 8192, *starts[1:]), strict=True)
    ]
    with image.open("r+b") as output:
        for start, user in zip(starts, (b"alice", b"carol", b"david"), strict=True):
            output.seek(start * 512)
            output.write(partition.replace(LOG, LOG.replace(b"alice", user)))
    original = file_hash(image)
    assert browse(image)["partitions"] == [{"index": n, "type": "fat"} for n in (1, 5, 6)]
    report = disk_collection(image, tmp_path / "case", source_kind="image").parse()
    assert not report["disk"]["errors"]
    records = {doc["navigation"]["partition"]: log_rows(doc) for doc in report["documents"]}
    for n, user in ((1, "alice"), (5, "carol"), (6, "david")):
        partition_name = f"partition-{n}"
        assert_capture(
            report, "VAR/LOG/AUTH.LOG", LOG.replace(b"alice", user.encode()), partition_name
        )
        assert [row[3] for row in records[partition_name]] == [user]
    assert file_hash(image) == original


def test_ext4_signed_inode_seconds_before_epoch_and_after_2038(tmp_path):
    """Native raw inode words, interpreted per the kernel ext4 inode timestamp table."""
    from tests.core.test_disk import LOG

    tree = tmp_path / "source"
    logs = tree / "var/log"
    logs.mkdir(parents=True)
    (logs / "auth.log").write_bytes(LOG)
    image = blank_image(tmp_path / "clocks.img", 8 * MIB)
    native("mke2fs", "-q", "-F", "-t", "ext4", "-I", 256, "-d", tree, image)
    inode = "/var/log/auth.log"
    # https://docs.kernel.org/filesystems/ext4/inodes.html#inode-timestamps
    # Check the on-media words. debugfs 1.47.2 also prints the base as unsigned.
    with (tmp_path / "clocks.txt").open("w+") as script:
        script.write(f"set_inode_field {inode} mtime @4294967294\n")
        script.write(f"set_inode_field {inode} mtime_extra {123456789 << 2}\n")
        script.write(f"set_inode_field {inode} crtime @2209086245\n")
        script.write(f"set_inode_field {inode} crtime_extra {(987654321 << 2) | 1}\n")
        script.seek(0)
        native("debugfs", "-w", "-f", script.name, image)
    oracle = native("debugfs", "-R", f"stat {inode}", image)
    assert "mtime: 0xfffffffe:1d6f3454" in oracle and "crtime: 0x83abfb25:eb79a2c5" in oracle
    original = file_hash(image)
    [entry] = browse(image, 1, "/var/log")["entries"]
    expected = ("2040-01-02T03:04:05.987654321+00:00", "1969-12-31T23:59:58.123456789+00:00")
    assert (entry["created"], entry["modified"]) == expected
    report = disk_collection(image, tmp_path / "case", source_kind="image").parse()
    record = assert_capture(report, "var/log/auth.log", LOG, "partition-1")
    assert (record["created"], record["modified"]) == expected
    assert file_hash(image) == original


@pytest.mark.parametrize("inode_size", [128, 256])
def test_ext2_old_inode_has_second_precision_and_no_creation_time(tmp_path, inode_size):
    from tests.core.test_disk import LOG

    logs = tmp_path / "source/var/log"
    logs.mkdir(parents=True)
    (logs / "auth.log").write_bytes(LOG)
    image = blank_image(tmp_path / "old-ext2.img", 8 * MIB)
    native("mke2fs", "-q", "-F", "-t", "ext2", "-I", inode_size, "-d", logs.parent.parent, image)
    native("debugfs", "-w", "-R", "set_inode_field /var/log/auth.log mtime @4294967294", image)
    if inode_size == 256:
        # A large inode can retain the legacy 128-byte fields after an upgrade.
        native("debugfs", "-w", "-R", "set_inode_field /var/log/auth.log extra_isize 0", image)
    oracle = native("debugfs", "-R", "stat /var/log/auth.log", image)
    assert "mtime: 0xfffffffe" in oracle and "crtime:" not in oracle
    original = file_hash(image)
    [entry] = browse(image, 1, "/var/log")["entries"]
    assert entry["created"] is None and entry["modified"] == "1969-12-31T23:59:58+00:00"
    report = disk_collection(image, tmp_path / "case", source_kind="image").parse()
    record = assert_capture(report, "var/log/auth.log", LOG, "partition-1")
    assert record["created"] is None and record["modified"] == entry["modified"]
    assert file_hash(image) == original


@pytest.mark.parametrize("subformat,block_size", [("dynamic", "1M"), ("fixed", "8M")])
def test_vhdx_nondefault_blocks_preserve_4kn_ntfs_resident_files(tmp_path, subformat, block_size):
    volume = blank_image(tmp_path / "media.ntfs", 32 * MIB)
    native("mkntfs", "-F", "-Q", "-T", "-s", 4096, "-c", 8192, "-L", "FOURK", volume)
    source = tmp_path / "input"
    source.write_bytes(AUTH)
    os.utime(source, (1_700_000_000, 1_700_000_000))
    empty = tmp_path / "empty"
    empty.touch()
    native("ntfscp", "-t", volume, source, "/$Extend/AUTH.LOG")
    native("ntfscp", volume, empty, "/$Extend/empty.txt")
    assert native("ntfscat", volume, "/$Extend/AUTH.LOG", binary=True) == AUTH
    assert native("ntfscat", volume, "/$Extend/empty.txt", binary=True) == b""
    with volume.open("rb") as stream:
        boot = stream.read(512)
    assert int.from_bytes(boot[11:13], "little") == 4096 and boot[13] == 2

    image = tmp_path / "standalone.vhdx"
    native(
        "qemu-img",
        "convert",
        "-f",
        "raw",
        "-O",
        "vhdx",
        "-o",
        f"subformat={subformat},block_size={block_size}",
        volume,
        image,
    )
    original = file_hash(image)
    native("qemu-img", "compare", "-f", "raw", "-F", "vhdx", volume, image)
    assert browse(image)["partitions"] == [{"index": 1, "type": "ntfs"}]
    [entry] = browse(image, 1, "/$Extend", query="auth.log")["entries"]
    assert entry["size"] == len(AUTH) and entry["modified"] == "2023-11-14T22:13:20+00:00"
    with open_image(image) as view:
        [disk] = view.disks
        disk.seek(0)
        digest = hashlib.sha256()
        while block := disk.read(MIB):
            digest.update(block)
        assert digest.hexdigest() == file_hash(volume)
    report = disk_collection(image, tmp_path / "case", source_kind="image").parse()
    record = assert_capture(report, "$Extend/AUTH.LOG", AUTH, "partition-1")
    assert record["modified"] == entry["modified"]
    assert_capture(report, "$Extend/empty.txt", b"", "partition-1")
    [doc] = [d for d in report["documents"] if d["navigation"]["relative"] == "$Extend/AUTH.LOG"]
    assert log_rows(doc) == EXPECTED_AUTH and file_hash(image) == original


def test_pinned_lvm2_single_linear_extent_retains_logical_filesystem_identity(tmp_path):
    import gzip
    from pathlib import Path

    from tests.core.test_disk import LOG, fat_image
    from tests.core.test_import_audit_disk import FAT_LOG

    fixture = os.getenv("DISK_RESILIENCE_LVM_FIXTURE")
    if not fixture:
        pytest.skip("Optional pinned Dissect.Volume 3.18 LVM2 image is unavailable")
    fixture = Path(fixture)
    # https://github.com/fox-it/dissect.volume/blob/b96d88fcceb782b86b43421639a3949ef3714bc8/tests/_data/lvm/lvm.bin.gz
    expected = "35759d311d34a51c3b911ebfc518e48c2d5ce8c7bc8ee0b11dea6d5f713667b4"
    assert file_hash(fixture) == expected
    pv = gzip.decompress(fixture.read_bytes())
    # Native LVM2 metadata describes one extent on pv0, starting at sector
    # 2048 and spanning 8192 sectors. Replace its payload on a private copy.
    assert len(pv) == 5 * MIB
    for field in (
        b"pe_start = 2048",
        b"extent_size = 8192",
        b"extent_count = 1",
        b"stripe_count = 1",
    ):
        assert field in pv[:MIB]
    payload = fat_image(tmp_path / "fat.img").read_bytes()
    source = tmp_path / "vg.img"
    source.write_bytes(pv[:MIB] + payload + bytes(4 * MIB - len(payload)))
    original = file_hash(source)
    parts = browse(source)["partitions"]
    assert [(p["index"], p["type"]) for p in parts] == [(1, "fat")]
    with open_image(source) as view:
        fs = image_entry(view, 1, "/")._fs
        assert fs.volume.name == "vg_test-lv_test" and fs.volume.size == 4 * MIB
        fs.volume.seek(0)
        assert fs.volume.read(len(payload)) == payload
    report = disk_collection(source, tmp_path / "case", source_kind="image").parse()
    assert_capture(report, "VAR/LOG/AUTH.LOG", LOG, "partition-1")
    [doc] = report["documents"]
    assert (
        log_rows(doc) == FAT_LOG
        and file_hash(source) == original
        and file_hash(fixture) == expected
    )


@pytest.mark.parametrize("valid_size", [0, 9])
def test_preallocated_exfat_returns_zeroes_after_valid_data_length(tmp_path, valid_size):
    """exFAT specification §7.6.5 defines the logical bytes of an unwritten reservation."""
    import struct

    from tests.core.test_import_audit_disk_native import public_exfat

    base = public_exfat(
        "exfat.bin", "f246c09038c702a627b34b288b04c1a6253cc2e43dd7b07dc7e5b5bc867e3c20"
    )
    contents = bytearray(base.read_bytes())
    # dump.exfat identifies the existing find_me.txt entry set and cluster 19.
    # Work only on a disposable derivative. Supply known synthetic allocator
    # bytes in the unwritten extent to distinguish logical reads from raw blocks.
    entry = 0x21AE0
    data = contents.index(b"found me!")
    assert contents[entry : entry + 2] == b"\x85\x02"
    assert contents[entry + 66 : entry + 88] == "find_me.txt".encode("utf-16le")
    contents[data : data + 20] = b"found me!reservation"
    struct.pack_into("<Q", contents, entry + 32 + 8, valid_size)
    struct.pack_into("<Q", contents, entry + 32 + 24, 20)
    checksum = 0
    for i, byte in enumerate(contents[entry : entry + 96]):
        if i not in (2, 3):
            checksum = (((checksum >> 1) | ((checksum & 1) << 15)) + byte) & 0xFFFF
    struct.pack_into("<H", contents, entry + 2, checksum)
    image = tmp_path / "reservation.exfat"
    image.write_bytes(contents)
    native("fsck.exfat", "-n", image)
    original = file_hash(image)
    expected = b"found me!"[:valid_size] + bytes(20 - valid_size)
    with open_image(image) as view:
        path = image_entry(view, 1, "/find_me.txt")
        assert path.stat().st_size == 20
        assert path.read_bytes() == expected
        with path.open("rb") as stream:
            stream.seek(7)
            assert stream.read(5) == expected[7:12]
            stream.seek(-2, os.SEEK_END)
            assert stream.read() == bytes(2)
        job = disk_collection(image, tmp_path / "case", source_kind="image")
        job.copy_artifact(path, "partition-1", "find_me.txt")
        assert_capture(
            dict(disk=job.disk, output=str(job.output)), "find_me.txt", expected, "partition-1"
        )
    assert file_hash(image) == original
