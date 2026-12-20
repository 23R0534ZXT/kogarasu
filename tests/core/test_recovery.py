"""Byte-exact fixtures for the read-only, bounded recovery engine."""

import hashlib
import os
import shutil
import threading
import time
from pathlib import Path

import pytest

from fireblade.core.errors import cancellation_scope
from tests.core.test_disk import LOG, fat_image, two_partition_image

PNG = (
    b"\x89PNG\r\n\x1a\n\0\0\0\x14tEXt" + b"unverified PNG bytes\0\0\0\0" + b"\0\0\0\0IEND\xaeB`\x82"
)
JPEG = b"\xff\xd8\xff\xe0\x00\x17" + b"unverified JPEG bytes" + b"\xff\xd9"
PDF = b"%PDF-1.7\nunverified PDF bytes\n%%EOF"


def deleted_fat(path):
    image = fat_image(path)
    data = bytearray(image.read_bytes())
    data[34 * 512] = 0xE5
    # A deleted FAT file has released its cluster; its stale contents remain.
    for start in (512, 5120):
        data[start + 6 : start + 8] = b"\0\0"
    image.write_bytes(data)
    return image


def require_tsk():
    if not all(shutil.which(name) for name in ("fls", "icat", "mmls")):
        pytest.skip("Sleuth Kit is not installed")


def test_native_carve_is_exact_and_keeps_logical_offsets(tmp_path):
    from fireblade.core.recovery import run_recovery

    blobs = [PNG, JPEG, PDF]
    source = tmp_path / "disk.raw"
    data = b"noise" + b"padding".join(blobs)
    source.write_bytes(data)
    before = hashlib.sha256(data).hexdigest()
    output = tmp_path / "case/recovered"
    report = run_recovery(source, output, operation="carve")
    assert report["status"] == "complete"
    assert report["scope"]["kind"] == "whole-logical-image"
    assert len(report["files"]) == 3
    for record, expected in zip(report["files"], blobs):
        assert (output / record["path"]).read_bytes() == expected
        assert record["offset"] == data.index(expected)
        assert record["sha256"] == hashlib.sha256(expected).hexdigest()
        assert record["size"] == len(expected)
        assert record["status"] == "candidate"
        assert record["warnings"]
        assert Path(record["path"]).name == record["path"]
        assert int(record["id"], 16)
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before


def test_carve_budget_is_partial_and_run_is_limited(tmp_path):
    from fireblade.core.recovery import run_recovery

    source = tmp_path / "disk.raw"
    source.write_bytes(PDF + b"noise" + JPEG)
    output = tmp_path / "case/recovered"
    report = run_recovery(source, output, operation="carve", max_file_bytes=12, max_total_bytes=20)
    assert report["status"] == "limited"
    assert sum(record["size"] for record in report["files"]) <= 20
    assert all(record["size"] <= 12 for record in report["files"])
    assert all(record["status"] == "partial" for record in report["files"])
    assert report["warnings"]


def test_file_limit_stops_carving(tmp_path):
    from fireblade.core.recovery import run_recovery

    source = tmp_path / "disk.raw"
    source.write_bytes(JPEG + PDF)
    report = run_recovery(source, tmp_path / "out", operation="carve", max_files=1)
    assert report["status"] == "limited"
    assert len(report["files"]) == 1


def test_truncated_carve_never_claims_an_intact_file(tmp_path):
    from fireblade.core.recovery import run_recovery

    source = tmp_path / "disk.raw"
    source.write_bytes(b"%PDF-1.7\ntruncated")
    report = run_recovery(source, tmp_path / "out", operation="carve")
    assert report["files"][0]["status"] == "partial"
    assert report["files"][0]["warnings"]


def test_cancel_retains_completed_carved_files(tmp_path):
    from fireblade.core.recovery import run_recovery

    source = tmp_path / "disk.raw"
    source.write_bytes(JPEG + PDF)
    event = threading.Event()
    output = tmp_path / "out"

    def progress(_message):
        if list(output.glob("*.jpg")):
            event.set()

    with cancellation_scope(event):
        report = run_recovery(source, output, operation="carve", progress=progress)
    assert report["status"] == "cancelled"
    assert len(report["files"]) == 1
    assert (output / report["files"][0]["path"]).read_bytes() == JPEG
    assert not list(output.glob("*.partial"))


def test_numbered_raw_segments_are_one_logical_stream(tmp_path):
    from fireblade.core.recovery import run_recovery

    first = tmp_path / "image.001"
    first.write_bytes(b"noise" + PNG[:9])
    (tmp_path / "image.002").write_bytes(PNG[9:] + PDF)
    output = tmp_path / "out"
    report = run_recovery(first, output, operation="carve", formats=["png"])
    assert len(report["files"]) == 1
    assert report["files"][0]["offset"] == 5
    assert (output / report["files"][0]["path"]).read_bytes() == PNG


def test_deleted_real_fat_is_recovered_read_only(tmp_path):
    from fireblade.core.recovery import run_recovery

    require_tsk()
    source = deleted_fat(tmp_path / "deleted.img")
    before = source.read_bytes()
    output = tmp_path / "case/recovered"
    report = run_recovery(source, output, operation="deleted")
    assert report["status"] == "complete"
    record = next(item for item in report["files"] if "UTH.LOG" in item["original_path"])
    assert record["status"] == "unverified"
    assert record["inode"] == "243"
    assert "offset" not in record
    assert (output / record["path"]).read_bytes() == LOG
    assert source.read_bytes() == before
    assert report["engine"]["version"]


def test_partition_offsets_are_sectors(tmp_path):
    from fireblade.core.recovery import partitions

    require_tsk()
    volume = fat_image(tmp_path / "fat.img").read_bytes()
    source = two_partition_image(tmp_path / "disk.raw", (volume, volume))
    result = partitions(source)
    assert [item["offset"] for item in result] == [2048, 2048 + len(volume) // 512]
    assert all(item["description"] for item in result)


def test_capabilities_distinguish_native_carving_and_missing_tsk(monkeypatch, tmp_path):
    from fireblade.core.recovery import capabilities, run_recovery

    monkeypatch.setattr(shutil, "which", lambda _name: None)
    result = capabilities()
    assert result["available"] is False
    assert result["raw_carving"] is True
    from fireblade.core.carving_formats import SUPPORTED_FORMATS

    assert result["formats"] == list(SUPPORTED_FORMATS)
    source = tmp_path / "disk.raw"
    source.write_bytes(PDF)
    with pytest.raises(RuntimeError, match="Sleuth Kit"):
        run_recovery(source, tmp_path / "out", operation="deleted")


@pytest.mark.parametrize("name,header", [("disk.qcow2", b"QFI\xfb"), ("disk.vhdx", b"vhdxfile")])
def test_virtual_images_are_explicitly_rejected(tmp_path, name, header):
    from fireblade.core.recovery import run_recovery

    source = tmp_path / name
    source.write_bytes(header + PDF)
    with pytest.raises(ValueError, match="RAW or EWF"):
        run_recovery(source, tmp_path / "out", operation="carve")


def test_source_and_existing_output_symlinks_are_refused(tmp_path):
    from fireblade.core.recovery import run_recovery

    source = tmp_path / "disk.raw"
    source.write_bytes(PDF)
    link = tmp_path / "link.raw"
    link.symlink_to(source)
    with pytest.raises(ValueError, match="symlink"):
        run_recovery(link, tmp_path / "out", operation="carve")
    target = tmp_path / "target"
    target.mkdir()
    output = tmp_path / "out"
    output.symlink_to(target, target_is_directory=True)
    with pytest.raises(ValueError, match="symlink"):
        run_recovery(source, output, operation="carve")


def test_nonzero_carve_partition_offset_is_rejected(tmp_path):
    from fireblade.core.recovery import run_recovery

    source = tmp_path / "disk.raw"
    source.write_bytes(PDF)
    with pytest.raises(ValueError, match="whole logical image"):
        run_recovery(source, tmp_path / "out", operation="carve", offset=1)


def test_carve_finds_signature_split_across_read_boundary(tmp_path):
    from fireblade.core import recovery

    source = tmp_path / "disk.raw"
    source.write_bytes(b"_" * (recovery.CHUNK_BYTES - 3) + PNG + PDF)
    output = tmp_path / "out"
    report = recovery.run_recovery(source, output, operation="carve")
    assert [item["offset"] for item in report["files"]] == [
        recovery.CHUNK_BYTES - 3,
        recovery.CHUNK_BYTES - 3 + len(PNG),
    ]
    assert [(output / item["path"]).read_bytes() for item in report["files"]] == [PNG, PDF]


def test_carve_scan_limit_retains_partial_without_claiming_completion(tmp_path, monkeypatch):
    from fireblade.core import recovery

    source = tmp_path / "disk.raw"
    source.write_bytes(PDF + b"padding")
    monkeypatch.setattr(recovery, "MAX_SCAN_BYTES", 16)
    report = recovery.run_recovery(source, tmp_path / "out", operation="carve")
    assert report["status"] == "limited"
    assert report["files"][0]["status"] == "partial"
    assert report["files"][0]["size"] == 16


def test_ewf_is_decoded_for_carve_and_tsk_without_libewf(tmp_path):
    from fireblade.core.recovery import run_recovery

    require_tsk()
    source = Path(__file__).parents[1] / "data/ewf/synthetic-fat.E01"
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    for operation in ("carve", "deleted"):
        output = tmp_path / operation
        report = run_recovery(source, output, operation=operation)
        assert report["status"] == "complete"
        assert report["engine"]["image_type"] == "ewf"
        assert report["engine"]["decoder"] == "dissect.target"
        assert report["files"] == []
        assert not list(output.glob(".recovery-decoded-*"))
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before


def test_deleted_size_limit_retains_exact_prefix(tmp_path):
    from fireblade.core.recovery import run_recovery

    require_tsk()
    source = deleted_fat(tmp_path / "deleted.img")
    output = tmp_path / "out"
    report = run_recovery(source, output, operation="deleted", max_file_bytes=11)
    assert report["status"] == "limited"
    record = report["files"][0]
    assert record["status"] == "partial"
    assert (output / record["path"]).read_bytes() == LOG[:11]


def test_deleted_partition_offset_is_honored(tmp_path):
    from fireblade.core.recovery import run_recovery

    require_tsk()
    volume = deleted_fat(tmp_path / "fat.img").read_bytes()
    source = two_partition_image(tmp_path / "disk.raw", (volume, volume))
    output = tmp_path / "out"
    report = run_recovery(source, output, operation="deleted", offset=2048)
    assert len(report["files"]) == 1
    assert (output / report["files"][0]["path"]).read_bytes() == LOG
    assert report["scope"]["offset"] == 2048


def fake_tool(tmp_path, name, script):
    tool = tmp_path / name
    tool.write_text("#!/usr/bin/env python3\n" + script)
    tool.chmod(0o700)
    return str(tool)


@pytest.mark.skipif(os.name == "nt", reason="POSIX fixture executables")
def test_hanging_tool_is_killed_at_timeout(tmp_path, monkeypatch):
    from fireblade.core import recovery

    tool = fake_tool(tmp_path, "fls", "import time\ntime.sleep(10)\n")
    monkeypatch.setattr(recovery, "_tool", lambda _name: tool)
    monkeypatch.setattr(recovery, "_version", lambda: "fixture")
    monkeypatch.setattr(recovery, "PROCESS_SECONDS", 0.1)
    source = tmp_path / "disk.raw"
    source.write_bytes(b"not a filesystem")
    started = time.monotonic()
    report = recovery.run_recovery(source, tmp_path / "out", operation="deleted")
    assert report["status"] == "limited"
    assert time.monotonic() - started < 3


@pytest.mark.skipif(os.name == "nt", reason="POSIX fixture executables")
def test_metadata_stdout_limit_stops_unbounded_listing(tmp_path, monkeypatch):
    from fireblade.core import recovery

    tool = fake_tool(tmp_path, "fls", "import sys\nsys.stdout.write('x' * 100000)\n")
    monkeypatch.setattr(recovery, "_tool", lambda _name: tool)
    monkeypatch.setattr(recovery, "_version", lambda: "fixture")
    monkeypatch.setattr(recovery, "MAX_METADATA_BYTES", 100)
    source = tmp_path / "disk.raw"
    source.write_bytes(b"not a filesystem")
    report = recovery.run_recovery(source, tmp_path / "out", operation="deleted")
    assert report["status"] == "limited"
    assert report["files"] == []


@pytest.mark.skipif(os.name == "nt", reason="POSIX fixture executables")
def test_failed_decoder_or_extractor_output_is_never_complete(tmp_path, monkeypatch):
    from fireblade.core import recovery

    listing = fake_tool(tmp_path, "fls", "print('r/r * 12: stale.txt')\n")
    extract = fake_tool(
        tmp_path, "icat", "import sys\nsys.stdout.write('truncated')\nsys.exit(1)\n"
    )
    monkeypatch.setattr(recovery, "_tool", lambda name: {"fls": listing, "icat": extract}[name])
    monkeypatch.setattr(recovery, "_version", lambda: "fixture")
    source = tmp_path / "disk.raw"
    source.write_bytes(b"not a filesystem")
    output = tmp_path / "out"
    report = recovery.run_recovery(source, output, operation="deleted")
    assert report["status"] == "limited"
    assert report["files"][0]["status"] == "partial"
    assert (output / report["files"][0]["path"]).read_bytes() == b"truncated"


def test_shared_deadline_marks_expired_run_limited(tmp_path):
    from fireblade.core.recovery import run_recovery

    source = tmp_path / "disk.raw"
    source.write_bytes(PDF)
    report = run_recovery(
        source, tmp_path / "out", operation="carve", deadline=time.monotonic() - 1
    )
    assert report["status"] == "limited"
    assert report["files"] == []


def test_replaced_output_symlink_is_refused_before_another_write(tmp_path):
    from fireblade.core.recovery import run_recovery

    source = tmp_path / "disk.raw"
    source.write_bytes(JPEG + PDF)
    output = tmp_path / "out"
    target = tmp_path / "evidence"
    target.mkdir()
    replaced = False

    def replace_output(_message):
        nonlocal replaced
        if not replaced and list(output.glob("*.jpg")):
            replaced = True
            output.rename(tmp_path / "previous-output")
            output.symlink_to(target, target_is_directory=True)

    with pytest.raises(ValueError, match="symlink"):
        run_recovery(source, output, operation="carve", progress=replace_output)
    assert list(target.iterdir()) == []


def test_noninteger_sector_size_is_refused(tmp_path):
    from fireblade.core.recovery import run_recovery

    source = tmp_path / "disk.raw"
    source.write_bytes(PDF)
    with pytest.raises(ValueError, match="Sector size"):
        run_recovery(source, tmp_path / "out", operation="carve", sector_size=512.0)


def test_ewf_partition_decode_uses_supplied_scratch_and_cleans_up(tmp_path, monkeypatch):
    from fireblade.core import recovery

    require_tsk()
    source = Path(__file__).parents[1] / "data/ewf/synthetic-fat.E01"
    scratch = tmp_path / "case/recovery/.partition.tmp"
    original_capture = recovery._capture
    observed = []

    def inspect_capture(command, *, deadline):
        decoded = Path(command[-1])
        assert decoded.is_relative_to(scratch)
        assert decoded.is_file()
        observed.append(decoded)
        return original_capture(command, deadline=deadline)

    monkeypatch.setattr(recovery, "_capture", inspect_capture)
    assert recovery.partitions(source, output=scratch)[0]["offset"] == 0
    assert observed
    assert list(scratch.iterdir()) == []


@pytest.mark.skipif(os.name == "nt", reason="POSIX fixture executables")
def test_deleted_ntfs_extracts_data_attributes_and_reports_skipped_metadata(tmp_path, monkeypatch):
    from fireblade.core import recovery

    listing = fake_tool(
        tmp_path,
        "fls",
        "print('r/r * 42-48-1: stale.txt')\n"
        "print('r/r * 42-128-2: stale.txt')\n"
        "print('r/r * 43: plain.txt')\n"
        "print('r/r * 44-16-0: metadata.txt')\n",
    )
    extract = fake_tool(tmp_path, "icat", "import sys\nsys.stdout.write(sys.argv[-1])\n")
    monkeypatch.setattr(recovery, "_tool", lambda name: {"fls": listing, "icat": extract}[name])
    monkeypatch.setattr(recovery, "_version", lambda: "fixture")
    source = tmp_path / "disk.raw"
    source.write_bytes(b"not a filesystem")
    output = tmp_path / "out"
    report = recovery.run_recovery(source, output, operation="deleted")
    assert [item["inode"] for item in report["files"]] == ["42-128-2", "43"]
    assert [(output / item["path"]).read_bytes() for item in report["files"]] == [
        b"42-128-2",
        b"43",
    ]
    assert report["status"] == "limited"
    assert any("2 non-DATA" in warning for warning in report["warnings"])


@pytest.mark.parametrize("chunk_bytes", [3, 4, 64])
def test_jpeg_shared_signature_byte_has_chunk_independent_boundaries(
    tmp_path, monkeypatch, chunk_bytes
):
    from fireblade.core import recovery

    data = b"\xff\xd8\xff\xd9"
    source = tmp_path / "disk.raw"
    source.write_bytes(data)
    monkeypatch.setattr(recovery, "CHUNK_BYTES", chunk_bytes)
    output = tmp_path / "out"
    report = recovery.run_recovery(source, output, operation="carve")
    assert report["status"] == "complete"
    assert report["files"][0]["status"] == "candidate"
    assert (output / report["files"][0]["path"]).read_bytes() == data


@pytest.mark.skipif(os.name == "nt", reason="POSIX fixture executables")
def test_deleted_original_path_is_preserved_beyond_host_path_length(tmp_path, monkeypatch):
    from fireblade.core import recovery

    original_path = "directory/" * 500 + "report.txt"
    listing = fake_tool(tmp_path, "fls", f"print({'r/r * 12: ' + original_path!r})\n")
    extract = fake_tool(tmp_path, "icat", "print('recovered content')\n")
    monkeypatch.setattr(recovery, "_tool", lambda name: {"fls": listing, "icat": extract}[name])
    monkeypatch.setattr(recovery, "_version", lambda: "fixture")
    source = tmp_path / "disk.raw"
    source.write_bytes(b"synthetic metadata fixture")
    report = recovery.run_recovery(source, tmp_path / "out", operation="deleted")
    assert report["files"][0]["original_path"] == original_path
    assert report["files"][0]["name"] == "report.txt"
