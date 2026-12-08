"""Disk capture integrity with ordinary files, FAT clocks and interrupted transfers."""

import hashlib
import json
import os
import struct
from pathlib import Path

import pytest

from fireblade.core.disk_browser import browse
from tests.core.test_disk import LOG, fat_image
from tests.core.test_import_audit_disk import (
    AUTH_LINES,
    FAT_LOG,
    assert_capture,
    disk_collection,
    file_hash,
    log_rows,
    numbered_raw_parts,
)


def test_partial_named_source_survives_its_sibling_capture(tmp_path):
    logs = tmp_path / "volume/var/log"
    logs.mkdir(parents=True)
    first, second = logs / "auth.log.partial", logs / "auth.log"
    first.write_bytes(AUTH_LINES[0])
    second.write_bytes(AUTH_LINES[1])
    job = disk_collection(tmp_path / "volume", tmp_path / "case")
    for path in (first, second):
        job.copy_artifact_group(path, "volume", logs.parent.parent)
    for record, payload in zip(job.disk["artifacts"], AUTH_LINES, strict=True):
        assert Path(record["extracted"]).read_bytes() == payload
        assert record["sha256"] == hashlib.sha256(payload).hexdigest()


@pytest.mark.skipif(os.name != "posix", reason="POSIX filename limits")
def test_long_unicode_filename_fits_destination_and_receipt(tmp_path):
    volume = tmp_path / "volume"
    logs = volume / "var/log"
    logs.mkdir(parents=True)
    filename = "é" * 123 + ".log"
    source = logs / filename
    source.write_bytes(LOG)
    report = disk_collection(volume, tmp_path / "case").parse()
    assert not report["disk"]["errors"]
    record = assert_capture(report, "var/log/" + filename, LOG, "volume")
    assert record["source"] == str(source) and record["sha256"] == file_hash(source)


@pytest.mark.parametrize("recorded_creation", [False, True])
def test_fat_directory_clocks_keep_midnight_centiseconds_and_unknown_zone(
    tmp_path, recorded_creation
):
    image = fat_image(tmp_path / "fat.img")
    directory_entry = 34 * 512
    date = (44 << 9) | (2 << 5) | 29  # 2024-02-29
    with image.open("r+b") as output:
        output.seek(directory_entry + 13)
        output.write(
            struct.pack(
                "<BHH", 137 if recorded_creation else 0, 0, date if recorded_creation else 0
            )
        )
        output.seek(directory_entry + 22)
        output.write(struct.pack("<HH", (23 << 11) | (59 << 5) | 29, date))
    original = file_hash(image)
    [entry] = browse(image, 1, "/VAR/LOG")["entries"]
    expected = ("2024-02-29T00:00:01.370000" if recorded_creation else None, "2024-02-29T23:59:58")
    assert (entry["created"], entry["modified"]) == expected
    report = disk_collection(image, tmp_path / "case", source_kind="image").parse()
    record = assert_capture(report, "VAR/LOG/AUTH.LOG", LOG, "partition-1")
    assert (record["created"], record["modified"]) == expected
    [document] = report["documents"]
    assert log_rows(document) == FAT_LOG
    assert (document["navigation"]["created"], document["navigation"]["modified"]) == expected
    assert file_hash(image) == original


@pytest.mark.parametrize("shortening", [1, 200_001])
def test_raw_transfer_shorter_than_fat_declared_geometry_is_reported(tmp_path, shortening):
    logical_bytes, parts = numbered_raw_parts(tmp_path, segment_size=500_003)
    last = parts[-1]
    with last.open("r+b") as writer:
        writer.truncate(last.stat().st_size - shortening)
    assert sum(p.stat().st_size for p in parts) == len(logical_bytes) - shortening
    before = [file_hash(part) for part in parts]
    job = disk_collection(parts[0], tmp_path / "case", source_kind="image")
    with pytest.raises(ValueError, match=r"(?i)incomplete|tronqu"):
        job.parse()
    receipt = json.loads((job.output / "collection.json").read_text())
    assert receipt["status"] == "error" and not receipt["documents"]
    assert not receipt["disk"]["artifacts"]
    assert [file_hash(part) for part in parts] == before


@pytest.mark.parametrize(
    "available",
    [0, 35 * 512 + 40, 1474560 - 512],
    ids=["missing-volume", "short-file", "readable-file"],
)
def test_mbr_interrupted_transfer_recovers_available_files_and_reports_incomplete_slot(
    tmp_path, available
):
    from tests.core.test_disk import two_partition_image

    payload = fat_image(tmp_path / "volume.img").read_bytes()
    source = two_partition_image(tmp_path / "source.img", (payload, payload))
    with source.open("r+b") as output:
        output.truncate(source.stat().st_size - len(payload) + available)
    original = file_hash(source)
    parts = browse(source)["partitions"]
    assert parts[0] == {"index": 1, "type": "fat"}
    assert parts[1]["index"] == 2 and parts[1]["incomplete"]
    job = disk_collection(source, tmp_path / "case", source_kind="image")
    report = job.parse()
    errors = report["disk"]["errors"]
    assert all(e["partition"] == "partition-2" for e in errors)
    assert any("Incomplete" in e["reason"] for e in errors)
    assert_capture(report, "VAR/LOG/AUTH.LOG", LOG, "partition-1")
    if available > 35 * 512 + len(LOG):
        assert_capture(report, "VAR/LOG/AUTH.LOG", LOG, "partition-2")
        assert len(report["documents"]) == 2
    else:
        assert len(report["documents"]) == len(report["disk"]["artifacts"]) == 1
        if available:
            assert any(
                e["path"] == "/VAR/LOG/AUTH.LOG" and "tronquée" in e["reason"] for e in errors
            )
    assert all(log_rows(doc) == FAT_LOG for doc in report["documents"])
    assert file_hash(source) == original


@pytest.mark.skipif(os.name != "posix", reason="POSIX filenames")
def test_backslash_in_posix_name_cannot_replace_a_distinct_nested_capture(tmp_path):
    logs = tmp_path / "source/var/log"
    nested = logs / "daily/auth.log"
    nested.parent.mkdir(parents=True)
    literal = logs / r"daily\auth.log"
    nested.write_bytes(AUTH_LINES[0])
    literal.write_bytes(AUTH_LINES[1])
    job = disk_collection(tmp_path / "source", tmp_path / "case")
    report = job.parse()
    [error] = report["disk"]["errors"]
    assert error["partition"] == "volume" and error["path"] == str(literal)
    assert_capture(report, "var/log/daily/auth.log", AUTH_LINES[0], "volume")
    assert len(report["disk"]["artifacts"]) == 1
    assert nested.read_bytes() == AUTH_LINES[0] and literal.read_bytes() == AUTH_LINES[1]


@pytest.mark.parametrize("payload", [b"", LOG], ids=["zero-byte", "one-block"])
def test_cancellation_after_last_read_before_publish_leaves_no_capture(tmp_path, payload):
    import io
    import threading

    from fireblade.core.errors import OperationCancelled, cancellation_scope

    volume = tmp_path / "source"
    volume.mkdir()
    source = volume / "auth.log"
    source.write_bytes(payload)
    job = disk_collection(volume, tmp_path / "case")
    signal = threading.Event()

    class Reader(io.BufferedReader):
        def read(self, size=-1):
            block = super().read(size)
            if not block:
                signal.set()
            return block

    class CopySource:
        def stat(self):
            return source.stat()

        def open(self, mode):
            return Reader(source.open(mode, buffering=0))

    with cancellation_scope(signal), pytest.raises(OperationCancelled):
        job.copy_artifact(CopySource(), "volume", "auth.log")
    assert not job.disk["artifacts"] and not any(p.is_file() for p in job.root.rglob("*"))
    assert source.read_bytes() == payload


@pytest.mark.parametrize("failure", ["read-eio", "publish-enospc", "read-eacces", "source-changed"])
def test_failed_capture_keeps_verified_neighbour_and_exact_error_receipt(
    tmp_path, monkeypatch, failure
):
    import errno
    import io

    from tests.core.test_import_audit_disk import EXPECTED_AUTH

    logs = tmp_path / "source/var/log"
    logs.mkdir(parents=True)
    good, failing = logs / "auth.log", logs / "syslog"
    good.write_bytes(AUTH_LINES[0])
    original_bytes = AUTH_LINES[1] * 13_000  # More than one capture block.
    failing.write_bytes(original_bytes)
    before = failing.stat()
    original_sha = file_hash(failing)
    job = disk_collection(logs.parent.parent, tmp_path / "case")
    real_open = Path.open
    real_replace = Path.replace
    real_copy = job.copy_artifact
    injected = []

    class MediaReader(io.BufferedReader):
        def read(self, size=-1):
            if self.tell() >= 1024**2:
                injected.append("EIO")
                raise OSError(errno.EIO, "read error during transfer")
            return super().read(size)

    def try_open(path, mode="r", *args, **kwargs):
        if path == failing and mode == "rb":
            if failure == "read-eacces":
                injected.append("EACCES")
                raise PermissionError(errno.EACCES, "read denied")
            if failure == "read-eio":
                return MediaReader(real_open(path, mode, buffering=0))
        return real_open(path, mode, *args, **kwargs)

    def try_publish(path, target):
        if failure == "publish-enospc" and Path(target) == job.root / "volume/var/log/syslog":
            injected.append("ENOSPC")
            raise OSError(errno.ENOSPC, "no space during publication")
        return real_replace(path, target)

    def capture_then_change(source, *args, **kwargs):
        staged = real_copy(source, *args, **kwargs)
        if failure == "source-changed" and source == failing:
            # An independently edited, same-size original with its mtime preserved.
            injected.append("changed")
            with real_open(failing, "r+b") as output:
                output.write(b"X")
            os.utime(failing, ns=(before.st_atime_ns, before.st_mtime_ns))
        return staged

    with monkeypatch.context() as faults:
        faults.setattr(Path, "open", try_open)
        faults.setattr(Path, "replace", try_publish)
        faults.setattr(job, "copy_artifact", capture_then_change)
        report = job.parse()
    assert len(injected) == 1
    [error] = report["disk"]["errors"]
    assert error["path"] == str(failing) and error["partition"] == "volume" and error["reason"]
    [rejected] = [entry for entry in report["files"] if entry["status"] == "error"]
    assert rejected["path"] == str(failing) and rejected["error"] == error["reason"]
    assert report["disk"]["extracted"] == 1
    captured = assert_capture(report, "var/log/auth.log", AUTH_LINES[0], "volume")
    assert [p for p in job.root.rglob("*") if p.is_file()] == [Path(captured["extracted"])]
    [doc] = report["documents"]
    assert log_rows(doc) == EXPECTED_AUTH[:1]
    assert json.loads((job.output / "disk-source.json").read_text()) == report["disk"]
    assert good.read_bytes() == AUTH_LINES[0]
    if failure == "source-changed":
        assert failing.read_bytes() == b"X" + original_bytes[1:]
        assert failing.stat().st_mtime_ns == before.st_mtime_ns
    else:
        assert file_hash(failing) == original_sha


def test_split_raw_reads_remaining_media_through_standard_read_to_end(tmp_path):
    from fireblade.core.disk_browser import open_image

    logical_bytes, parts = numbered_raw_parts(tmp_path, segment_size=277_777)
    before = [file_hash(part) for part in parts]
    with open_image(parts[0]) as view:
        [disk] = view.disks
        disk.seek(277_776)
        assert disk.read(-1) == logical_bytes[277_776:]
        disk.seek(-2, os.SEEK_END)
        assert disk.read() == logical_bytes[-2:]
        assert disk.read() == b""
    assert [file_hash(part) for part in parts] == before


def test_empty_numbered_part_is_an_incomplete_transfer_even_with_early_readable_volume(tmp_path):
    logical_bytes, parts = numbered_raw_parts(tmp_path)
    sentinel = parts[-1].with_suffix(".004")
    sentinel.write_bytes(b"")
    assert b"".join(p.read_bytes() for p in parts) == logical_bytes
    with pytest.raises(ValueError, match=r"(?i)incomplete|empty"):
        browse(parts[0])
    assert sentinel.read_bytes() == b"" and parts[0].is_file()


def test_a_lone_later_raw_segment_cannot_impersonate_a_complete_disk(tmp_path):
    image = fat_image(tmp_path / "acquisition.003")
    original = file_hash(image)
    with pytest.raises(ValueError, match=r"(?i)missing|incomplete"):
        browse(image)
    assert file_hash(image) == original


@pytest.mark.skipif(
    os.name != "posix", reason="Replacing an open regular file requires POSIX semantics"
)
@pytest.mark.parametrize("split", [False, True], ids=["raw", "secondary-raw-segment"])
def test_image_replaced_during_capture_cannot_publish_under_new_source_identity(tmp_path, split):
    if split:
        _logical, parts = numbered_raw_parts(tmp_path)
        source, changed_part = parts[0], parts[1]
    else:
        source = changed_part = fat_image(tmp_path / "source.raw")
    initial_bytes = changed_part.read_bytes()
    replacement = tmp_path / "replacement"
    if split:
        replacement_bytes = initial_bytes[:-1] + b"X"
    else:
        replacement_bytes = initial_bytes.replace(b"alice", b"carol")
    replacement.write_bytes(replacement_bytes)
    st = changed_part.stat()
    os.utime(replacement, ns=(st.st_atime_ns, st.st_mtime_ns))
    backup = tmp_path / "initial-file"
    published = []

    def progress(text):
        if text.startswith("Extraction en lecture seule") and not backup.exists():
            changed_part.rename(backup)
            replacement.replace(changed_part)

    job = disk_collection(
        source, tmp_path / "case", source_kind="image", progress=progress, ready=published.extend
    )
    with pytest.raises(ValueError, match=r"(?i)image.*changed|image.*modifi"):
        job.parse()
    receipt = json.loads((job.output / "collection.json").read_text())
    assert receipt["status"] == "error" and not receipt["documents"] and not published
    assert receipt["disk"]["errors"] and receipt["disk"]["segment_metadata_check"] == "changed"
    assert all(r["status"] == "error" for r in receipt["files"])
    assert json.loads((job.output / "disk-source.json").read_text()) == receipt["disk"]
    assert not (job.output / "collection.fireblade-session").exists()
    assert backup.read_bytes() == initial_bytes and changed_part.read_bytes() == replacement_bytes


def test_open_image_retains_its_ordered_filesystem_sequence(tmp_path):
    from fireblade.core.disk_browser import open_image

    image = fat_image(tmp_path / "source.img")
    with open_image(image) as view:
        [fs] = view.filesystems
        assert fs is view.filesystems[0] and fs.path("/VAR/LOG/AUTH.LOG").read_bytes() == LOG


def test_numbered_file_disappearing_during_discovery_reports_missing_source(tmp_path, monkeypatch):
    from fireblade.core.disk import image_segments

    source = fat_image(tmp_path / "evidence.001")
    moved = tmp_path / "preserved"
    original = file_hash(source)
    scan = Path.iterdir

    def transfer_moved(folder):
        source.rename(moved)
        return scan(folder)

    monkeypatch.setattr(Path, "iterdir", transfer_moved)
    with pytest.raises((ValueError, FileNotFoundError), match="(?i)missing|absent"):
        image_segments(source)
    assert file_hash(moved) == original


@pytest.mark.parametrize("cancel", [False, True])
def test_prepared_disk_publication_is_in_first_terminal_receipt(tmp_path, monkeypatch, cancel):
    import threading

    from fireblade.core.errors import cancellation_scope
    from tests.core.test_disk import two_partition_image

    payload = fat_image(tmp_path / "volume.img").read_bytes()
    source = two_partition_image(tmp_path / "disk.raw", (payload, payload))
    event = threading.Event()
    calls = []

    def prepare(report):
        calls.append(report["status"])
        assert report["disk"]["segment_metadata_check"] == "unchanged"
        report["host_publication"] = {"status": "pending", "mode": "append"}

    job = disk_collection(
        source,
        tmp_path / "case",
        source_kind="image",
        prepare_publication=prepare,
        ready=lambda docs: event.set() if cancel else None,
    )
    commits = []
    real_save = job.save

    def observe_save():
        real_save()
        commits.append(json.loads((job.output / "collection.json").read_text()))

    monkeypatch.setattr(job, "save", observe_save)
    with cancellation_scope(event):
        report = job.parse()
    status = "cancelled" if cancel else "complete"
    assert calls == [status]
    assert len(report["documents"]) == (1 if cancel else 2)
    assert all(log_rows(doc) == FAT_LOG for doc in report["documents"])
    terminal = [r for r in commits if r["status"] == status]
    assert terminal and all(
        r["host_publication"] == {"status": "pending", "mode": "append"} for r in terminal
    )
    assert all("host_publication" not in r for r in commits if r["status"] == "running")


@pytest.mark.parametrize("cancel", [False, True])
def test_media_change_after_capture_suppresses_disk_publication(tmp_path, cancel):
    import threading

    from fireblade.core.errors import cancellation_scope
    from tests.core.test_disk import two_partition_image

    payload = fat_image(tmp_path / "volume.img").read_bytes()
    source = two_partition_image(tmp_path / "disk.raw", (payload, payload))
    digest = file_hash(source)
    event = threading.Event()
    callbacks = []

    def ready(docs):
        st = source.stat()
        os.utime(source, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000_000))
        if cancel:
            event.set()

    job = disk_collection(
        source,
        tmp_path / "case",
        source_kind="image",
        ready=ready,
        prepare_publication=callbacks.append,
    )
    with cancellation_scope(event), pytest.raises(ValueError, match="image.*changed"):
        job.parse()
    receipt = json.loads((job.output / "collection.json").read_text())
    assert receipt["status"] == "error" and "host_publication" not in receipt and not callbacks
    assert receipt["disk"]["segment_metadata_check"] == "changed"
    assert json.loads((job.output / "disk-source.json").read_text()) == receipt["disk"]
    assert file_hash(source) == digest


def test_rejected_disk_publication_cannot_leave_prepared_intent_in_receipt(tmp_path):
    source = fat_image(tmp_path / "disk.raw")

    def rejected(report):
        report["host_publication"] = {"status": "pending", "mode": "append"}
        raise ValueError("Registered image changed")

    job = disk_collection(
        source, tmp_path / "case", source_kind="image", prepare_publication=rejected
    )
    with pytest.raises(ValueError, match="Registered image changed"):
        job.parse()
    receipt = json.loads((job.output / "collection.json").read_text())
    assert receipt["status"] == "error" and "host_publication" not in receipt


@pytest.mark.parametrize("changed", [False, True])
def test_cancelled_inventory_checks_opened_image_before_publication(tmp_path, changed):
    import threading

    from fireblade.core.errors import cancellation_scope
    from tests.core.test_disk import two_partition_image

    payload = fat_image(tmp_path / "volume.img").read_bytes()
    source = two_partition_image(tmp_path / "disk.raw", (payload, payload))
    event = threading.Event()
    calls = []

    def progress(text):
        if text.startswith("Extraction en lecture seule") and job.disk["extracted"] == 1:
            if changed:
                st = source.stat()
                os.utime(source, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000_000))
            event.set()

    def prepare(report):
        calls.append(report["status"])
        report["host_publication"] = {"status": "pending", "mode": "append"}

    job = disk_collection(
        source,
        tmp_path / "case",
        source_kind="image",
        progress=progress,
        prepare_publication=prepare,
    )
    with cancellation_scope(event):
        if changed:
            with pytest.raises(ValueError, match="image.*changed"):
                job.parse()
        else:
            job.parse()
    receipt = json.loads((job.output / "collection.json").read_text())
    assert receipt["disk"]["extracted"] == 1 and not receipt["documents"]
    assert calls == ([] if changed else ["cancelled"])
    assert ("host_publication" in receipt) == (not changed)
    assert receipt["status"] == ("error" if changed else "cancelled")
    assert receipt["disk"]["segment_metadata_check"] == ("changed" if changed else "unchanged")
    assert json.loads((job.output / "disk-source.json").read_text()) == receipt["disk"]
