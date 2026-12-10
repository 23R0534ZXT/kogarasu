"""Recorded ordinary archive clocks, validated at the actual extraction boundary."""

import hashlib
import io
import os
import shutil
import struct
import subprocess
import tarfile
import zipfile

import pytest

from fireblade.core import archives

PAYLOAD = b"Host,User\nPC,Ada\n"


def extracted_clocks(source, where):
    before = hashlib.sha256(source.read_bytes()).digest()
    times = {}
    files, problems = archives.extract(source, where, member_times=times)
    assert not problems
    [member] = files
    assert member.read_bytes() == PAYLOAD
    assert hashlib.sha256(source.read_bytes()).digest() == before
    return times[member]


@pytest.mark.parametrize(
    ("mtime", "expected"),
    [
        ("1700000000.123456789", "2023-11-14T22:13:20.123456789+00:00"),
        ("-0.000000001", "1969-12-31T23:59:59.999999999+00:00"),
        ("2208988800.123456789123", "2040-01-01T00:00:00.123456789123+00:00"),
    ],
)
def test_pax_keeps_decimal_seconds_and_distinguishes_access_change_and_birth(
    tmp_path, mtime, expected
):
    source = tmp_path / "captured.tar"
    member = tarfile.TarInfo("events.csv")
    member.size = len(PAYLOAD)
    member.pax_headers = {
        "mtime": mtime,
        "atime": "-1.000000007",
        "ctime": "1700000001.100000007",
        "LIBARCHIVE.creationtime": "123.987654321",
    }
    with tarfile.open(source, "w", format=tarfile.PAX_FORMAT) as tar:
        tar.addfile(member, io.BytesIO(PAYLOAD))
    raw = source.read_bytes()
    assert all(f"{k}={v}\n".encode() in raw for k, v in member.pax_headers.items())
    clocks = extracted_clocks(source, tmp_path / "out")
    assert clocks["modified"] == expected
    assert clocks["accessed"] == "1969-12-31T23:59:58.999999993+00:00"
    assert clocks["changed"] == "2023-11-14T22:13:21.100000007+00:00"
    assert clocks["created"] == "1970-01-01T00:02:03.987654321+00:00"


def extra(tag, data):
    return struct.pack("<HH", tag, len(data)) + data


@pytest.mark.parametrize("central_access", [0, 1, (1 << 64) - 1])
def test_complete_central_ntfs_times_avoid_local_header_reads(monkeypatch, central_access):
    epoch = 116_444_736_000_000_000
    member = zipfile.ZipInfo("member.csv")

    def ntfs(times):
        return extra(10, bytes(4) + extra(1, struct.pack("<QQQ", *times)))

    member.extra = ntfs((epoch + 1, central_access, epoch + 3))
    local = ntfs((epoch + 4, epoch + 5, epoch + 6))
    accesses = []

    def local_extra(stream, info):
        accesses.append(info)
        return local

    monkeypatch.setattr(archives, "_zip_local_extra", local_extra)
    clocks = archives._recorded_times(member, io.BytesIO())
    assert clocks["modified"] == "1970-01-01T00:00:00.000000100+00:00"
    assert clocks["created"] == "1970-01-01T00:00:00.000000300+00:00"
    if central_access == 1:
        assert accesses == []
        assert clocks["accessed"] == "1601-01-01T00:00:00.000000100+00:00"
    else:
        assert accesses == [member]
        assert clocks["accessed"] == "1970-01-01T00:00:00.000000500+00:00"


@pytest.mark.parametrize("ntfs_first", [False, True])
def test_zip_filetime_retains_last_tick_and_precedence_over_unix_seconds(tmp_path, ntfs_first):
    source = tmp_path / "clocks.zip"
    epoch = 116_444_736_000_000_000
    ticks = (epoch + 17_000_000_001_234_567, epoch - 1, epoch + 10_000_009)
    ntfs = extra(10, bytes(4) + extra(1, struct.pack("<QQQ", *ticks)))
    unix = extra(0x5455, struct.pack("<Bi", 1, 1_700_000_000))
    member = zipfile.ZipInfo("events.csv", (2021, 4, 15, 17, 26, 30))
    member.extra = ntfs + unix if ntfs_first else unix + ntfs
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr(member, PAYLOAD)
    clocks = extracted_clocks(source, tmp_path / "out")
    assert clocks["modified"] == "2023-11-14T22:13:20.123456700+00:00"
    assert clocks["accessed"] == "1969-12-31T23:59:59.999999900+00:00"
    assert clocks["created"] == "1970-01-01T00:00:01.000000900+00:00"
    assert clocks["archive_modified_local"] == "2021-04-15T17:26:30"


def test_real_infozip_local_only_access_time_is_part_of_member_receipt(tmp_path):
    if not shutil.which("zip") or os.name != "posix":
        pytest.skip("Info-ZIP native fixture writer is needed")
    member = tmp_path / "events.csv"
    member.write_bytes(PAYLOAD)
    os.utime(member, (1_600_000_000, 1_700_000_000))
    archive = tmp_path / "captured.zip"
    subprocess.run(["zip", "-q", str(archive), member.name], cwd=tmp_path, check=True, timeout=10)
    raw = archive.read_bytes()
    with zipfile.ZipFile(archive) as reader:
        [info] = reader.infolist()
        # Real Info-ZIP stores only modification seconds in the central record.
        assert struct.pack("<i", 1_600_000_000) not in info.extra
        local_extras = raw[30 + len(member.name) : raw.index(PAYLOAD)]
        assert struct.pack("<ii", 1_700_000_000, 1_600_000_000) in local_extras
    clocks = extracted_clocks(archive, tmp_path / "out")
    assert clocks["modified"] == "2023-11-14T22:13:20+00:00"
    assert clocks["accessed"] == "2020-09-13T12:26:40+00:00"
    assert clocks["created"] is None
