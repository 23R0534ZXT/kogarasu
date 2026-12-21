"""A 70 GiB logical lastlog costs stored extents, including whole collection routing."""

import errno
import gzip
import hashlib
import os
import shutil
import stat
import struct
import subprocess
import tarfile
import zipfile

import pytest

from fireblade.core.collection import Collection, ToolPack
from fireblade.core.engine import Case
from fireblade.core.models import View

WIDTH = 292
LOGICAL_SIZE = 75_044_000_292
MEMBER = "catscale_out/Logs/lastlog"
ARCHIVE_MEMBER = "exports/catscale_scale-20261102-1000.tar.gz"
RECORDS = (
    (
        100_000_001,
        29_200_000_292,
        1707297011,
        "2024-02-07T09:10:11+00:00",
        "tty-scale-a",
        "recorded-host-a",
    ),
    (
        257_000_000,
        75_044_000_000,
        1707297012,
        "2024-02-07T09:10:12+00:00",
        "tty-scale-b",
        "recorded-host-b",
    ),
)


def sparse_identity(path):
    info = path.stat()
    return (
        info.st_dev,
        info.st_ino,
        info.st_size,
        info.st_blocks,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def test_collection_reads_seventy_gib_sparse_lastlog_from_gnu_targz_inside_zip(
    tmp_path, monkeypatch, record_testsuite_property
):
    tar = shutil.which("tar")
    if tar is None or "GNU tar" not in subprocess.check_output([tar, "--version"], text=True):
        pytest.skip("GNU tar is required for a native sparse archive fixture")
    if "--hole-detection" not in subprocess.check_output([tar, "--help"], text=True) or not all(
        hasattr(os, flag) for flag in ("SEEK_DATA", "SEEK_HOLE", "pread")
    ):
        pytest.skip("GNU sparse seek support is unavailable")

    # Confirm allocation and both seek APIs using at most 1 MiB before asking
    # this filesystem to represent the much larger sparse address space.
    probe = tmp_path / "sparse-capability-probe"
    probe_size = 1024 * 1024
    try:
        with probe.open("wb", buffering=0) as stream:
            stream.seek(4096)
            stream.write(b"A" * WIDTH)
            stream.seek(probe_size - WIDTH)
            stream.write(b"B" * WIDTH)
        probe_info = probe.stat()
        if not hasattr(probe_info, "st_blocks") or probe_info.st_blocks * 512 >= 64 * 1024:
            pytest.skip("Filesystem does not preserve the bounded sparse capability probe")
        with probe.open("rb", buffering=0) as stream:
            first_data = os.lseek(stream.fileno(), 0, os.SEEK_DATA)
            first_hole = os.lseek(stream.fileno(), first_data, os.SEEK_HOLE)
            second_data = os.lseek(stream.fileno(), first_hole, os.SEEK_DATA)
            final_hole = os.lseek(stream.fileno(), second_data, os.SEEK_HOLE)
        if not (
            0 < first_data <= 4096
            and 4096 + WIDTH <= first_hole < second_data <= probe_size - WIDTH
            and final_hole == probe_size
        ):
            pytest.skip("Filesystem does not expose the probe's leading and internal holes")
    except OSError as exc:
        if exc.errno in {
            errno.EINVAL,
            errno.ENXIO,
            errno.ENOSYS,
            errno.ENOTSUP,
            errno.EOPNOTSUPP,
            errno.EFBIG,
            errno.EOVERFLOW,
        }:
            pytest.skip(f"Sparse fixture capability probe is unsupported: {exc}")
        raise
    finally:
        probe.unlink(missing_ok=True)

    # This loose file is outside the selected collection. Never hash it or read
    # its zero holes: only stat it and pread the two known 292-byte records.
    fixture_root = tmp_path / "fixture"
    lastlog = fixture_root / MEMBER
    lastlog.parent.mkdir(parents=True)
    payloads = [
        struct.pack("<i32s256s", seconds, terminal.encode(), host.encode())
        for _uid, _offset, seconds, _date, terminal, host in RECORDS
    ]
    try:
        with lastlog.open("wb", buffering=0) as stream:
            for record, (uid, offset, *_rest) in zip(payloads, RECORDS):
                assert uid * WIDTH == offset and len(record) == WIDTH
                stream.seek(offset)
                stream.write(record)
    except OverflowError:
        lastlog.unlink(missing_ok=True)
        pytest.skip("Platform cannot represent the 70 GiB sparse fixture offsets")
    except OSError as exc:
        if exc.errno in {errno.EFBIG, errno.EOVERFLOW}:
            lastlog.unlink(missing_ok=True)
            pytest.skip(f"Filesystem cannot represent the 70 GiB sparse fixture: {exc}")
        raise
    info = lastlog.stat()
    if not hasattr(info, "st_blocks") or info.st_blocks * 512 >= 64 * 1024:
        pytest.skip("Filesystem does not preserve the sparse fixture's tiny data extents")
    assert info.st_size == LOGICAL_SIZE and 69 * 1024**3 < LOGICAL_SIZE < 71 * 1024**3
    with lastlog.open("rb", buffering=0) as stream:
        try:
            first_data = os.lseek(stream.fileno(), 0, os.SEEK_DATA)
            first_hole = os.lseek(stream.fileno(), first_data, os.SEEK_HOLE)
        except OSError:
            pytest.skip("Filesystem does not expose sparse extent queries")
        if not 0 < first_data < first_hole < LOGICAL_SIZE:
            pytest.skip("Filesystem does not expose the fixture's leading and internal holes")
        assert [os.pread(stream.fileno(), WIDTH, row[1]) for row in RECORDS] == payloads
    original_identity = sparse_identity(lastlog)

    archive = tmp_path / "catscale_scale-20261102-1000.tar.gz"
    subprocess.run(
        [
            tar,
            "--format=gnu",
            "--sparse",
            "--hole-detection=seek",
            "-czf",
            str(archive),
            "-C",
            str(fixture_root),
            MEMBER,
        ],
        check=True,
        capture_output=True,
    )
    assert archive.stat().st_size < 64 * 1024
    archive_digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    with tarfile.open(archive, "r:gz") as native:
        item = next(iter(native))
        assert item.name == MEMBER and item.issparse() and item.size == LOGICAL_SIZE
        stored = sum(length for _offset, length in item.sparse)
        assert 2 * WIDTH <= stored < 64 * 1024
        windows = [
            (offset // WIDTH * WIDTH, (offset + length + WIDTH - 1) // WIDTH * WIDTH)
            for offset, length in item.sparse
            if length
        ]

    root = tmp_path / "collect"
    root.mkdir()
    source = root / "collect.zip"
    with zipfile.ZipFile(source, "w", zipfile.ZIP_DEFLATED) as outer:
        outer.write(archive, ARCHIVE_MEMBER)
    native_csv = root / "independent.csv"
    native_csv.write_bytes(b"Asset,Count\nIndependent,17\n")
    digests = {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in (source, native_csv)}

    # Observe the real sparse TAR reader and decompressor. The read guard fails
    # before an accidental full-member read can allocate or walk 70 GiB of zeros.
    original_member_read = tarfile._FileInFile.read
    original_gzip_read = gzip.GzipFile.read
    reads = {"gzip_bytes": 0, "member_bytes": 0, "member_calls": 0, "spans": []}

    def bounded_member_read(raw, size=None):
        if raw.size != LOGICAL_SIZE:
            return original_member_read(raw, size)
        remaining = raw.size - raw.position
        requested = min(remaining, remaining if size is None or size < 0 else size)
        assert 0 <= requested <= 64 * 1024, "Sparse member requested a logical-hole-sized read"
        start = raw.position
        if requested:
            assert any(left <= start and start + requested <= right for left, right in windows)
        data = original_member_read(raw, size)
        reads["member_calls"] += 1
        reads["member_bytes"] += len(data)
        assert reads["member_calls"] <= 128 and reads["member_bytes"] <= 256 * 1024
        if data:
            reads["spans"].append((start, len(data)))
        return data

    def measured_gzip_read(stream, size=-1):
        data = original_gzip_read(stream, size)
        reads["gzip_bytes"] += len(data)
        assert reads["gzip_bytes"] <= 1024 * 1024
        return data

    output = tmp_path / "results"
    with monkeypatch.context() as observe:
        observe.setattr(tarfile._FileInFile, "read", bounded_member_read)
        observe.setattr(gzip.GzipFile, "read", measured_gzip_read)
        report = Collection(root, output, ToolPack(tmp_path / "no-engines")).parse()

    assert report["status"] == "complete" and len(report["files"]) == 3
    assert all(entry["status"] == "complete" for entry in report["files"])
    inner = next(
        entry for entry in report["files"] if entry.get("archive_member") == ARCHIVE_MEMBER
    )
    label = "collect.zip!/" + ARCHIVE_MEMBER
    member_path = label + "[entry 1]!/" + MEMBER
    assert (inner["label"], inner["container"], inner["archive_depth"], inner["sha256"]) == (
        label,
        str(source),
        1,
        archive_digest,
    )
    run = next(run for run in inner["runs"] if run.get("catscale"))
    parsed = run["catscale"]
    assert (parsed["structured"], parsed["raw"], parsed["inventoried"], parsed["warnings"]) == (
        2,
        0,
        0,
        [],
    )
    assert [(member["path"], member["status"]) for member in parsed["members"]] == [
        (label, "archive"),
        (member_path, "complete"),
    ]
    member = parsed["members"][1]
    assert (member["kind"], member["size"], member["stored_size"], member["rows"]) == (
        "sparse lastlog",
        LOGICAL_SIZE,
        stored,
        2,
    )

    rows = []
    assert len(report["documents"]) == 2
    for document in report["documents"]:
        case = Case(document["path"])
        try:
            rows.extend(dict(zip(case.headers, row[1:])) for row in case.page(View()))
        finally:
            case.close()
    assert [(row["Asset"], row["Count"]) for row in rows if "Asset" in row] == [
        ("Independent", "17")
    ]
    logs = [row for row in rows if "UID" in row]
    fields = (
        "UID",
        "Offset",
        "Horodatage",
        "Chemin",
        "Hôte déclaré",
        "Hôte",
        "Collecte",
        "Type",
        "Lecture",
        "Texte brut",
        "Source",
    )
    assert [tuple(row[field] for field in fields) for row in logs] == [
        (
            str(uid),
            str(offset),
            date,
            terminal,
            host,
            "scale",
            "20261102-1000",
            "lastlog glibc LE",
            "Structured",
            payload.hex(),
            member_path,
        )
        for payload, (uid, offset, _seconds, date, terminal, host) in zip(payloads, RECORDS)
    ]
    assert 0 < reads["gzip_bytes"] <= 1024 * 1024 and 0 < reads["member_bytes"] <= 256 * 1024
    assert all(
        any(
            start <= offset and offset + WIDTH <= start + length for start, length in reads["spans"]
        )
        for _uid, offset, *_rest in RECORDS
    )
    output_files = [path for path in output.rglob("*") if stat.S_ISREG(path.lstat().st_mode)]
    assert output_files and all(path.stat().st_size < 16 * 1024**2 for path in output_files)
    output_allocated = sum(path.stat().st_blocks * 512 for path in output_files)
    assert output_allocated < 32 * 1024**2
    assert sparse_identity(lastlog) == original_identity
    with lastlog.open("rb", buffering=0) as stream:
        assert [os.pread(stream.fileno(), WIDTH, row[1]) for row in RECORDS] == payloads
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == archive_digest
    files = {entry["path"]: entry for entry in report["files"]}
    assert all(files[str(path)]["sha256"] == digest for path, digest in digests.items())
    assert all(
        hashlib.sha256(path.read_bytes()).hexdigest() == digest for path, digest in digests.items()
    )
    for metric, value in {
        "logical_bytes": LOGICAL_SIZE,
        "original_allocated_bytes": info.st_blocks * 512,
        "tar_stored_bytes": stored,
        "tar_gzip_bytes": archive.stat().st_size,
        "zip_bytes": source.stat().st_size,
        "gzip_read_bytes": reads["gzip_bytes"],
        "member_read_bytes": reads["member_bytes"],
        "member_read_calls": reads["member_calls"],
        "output_allocated_bytes": output_allocated,
    }.items():
        record_testsuite_property("catscale_sparse_" + metric, value)
