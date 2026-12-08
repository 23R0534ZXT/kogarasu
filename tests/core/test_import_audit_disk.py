"""Disk-import qualification using only small, read-only synthetic acquisitions."""

import hashlib
import io
import json
import os
import sqlite3
import threading
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from fireblade.core.collection import ToolPack
from fireblade.core.disk import DiskCollection, image_segments
from fireblade.core.disk_browser import browse, disk_entry_times, image_entry, open_image
from fireblade.core.engine import Case
from fireblade.core.errors import OperationCancelled, cancellation_scope
from fireblade.core.sessions import read_session
from fireblade.core.settings import Settings
from tests.core.test_bitlocker import RECOVERY_PASSWORD, encrypted_image
from tests.core.test_disk import LOG, fat_image, two_partition_image

AUTH_LINES = (
    b"2026-11-03T12:00:00Z lab-a sshd[42]: Accepted publickey for alice from 192.0.2.1 port 22 ssh2\n",
    b"2026-11-04T12:30:00Z lab-b sshd[43]: Accepted publickey for bob from 192.0.2.2 port 23 ssh2\n",
)
AUTH = b"".join(AUTH_LINES)
EXPECTED_AUTH = [
    ("2026-11-03T12:00:00+00:00", "lab-a", "42", "alice", "192.0.2.1", "22"),
    ("2026-11-04T12:30:00+00:00", "lab-b", "43", "bob", "192.0.2.2", "23"),
]
FAT_LOG = [("2026-11-03T12:00:00+00:00", "host", "42", "alice", "192.0.2.1", "22")]


@pytest.mark.parametrize("unknown_zone", [0, 8])
def test_exfat_clock_with_unknown_utc_offset_preserves_local_time(unknown_zone):
    from dissect.fat.exfat import ExFAT

    # Valid ordinary packed DOS clock, with 78 centiseconds. The exFAT
    # timezone-valid flag is absent for creation and present for modification
    # (+02:00). The actual Dissect timezone decoder is used.
    value = ((2026 - 1980) << 25) | (11 << 21) | (3 << 16) | (12 << 11) | (34 << 5) | 28
    metadata = SimpleNamespace(
        create_time=value,
        create_offset=78,
        create_timezone=unknown_zone,
        modified_time=value,
        modified_offset=78,
        modified_timezone=0x88,
    )
    node = SimpleNamespace(
        _fs=SimpleNamespace(__type__="exfat", exfat=ExFAT),
        get=lambda: SimpleNamespace(entry=[SimpleNamespace(metadata=metadata)]),
    )
    assert disk_entry_times(node, None) == {
        "created": "2026-11-03T12:34:56.780000",
        "modified": "2026-11-03T10:34:56.780000+00:00",
    }


def file_hash(path):
    with Path(path).open("rb") as incoming:
        return hashlib.file_digest(incoming, "sha256").hexdigest()


def log_rows(document):
    case = Case(document["path"])
    try:
        rows = case.rows_by_ids(range(1, case.info["rows"] + 1))
        fields = [
            "Horodatage UTC",
            "Hôte",
            "PID",
            "Utilisateur",
            "Adresse distante",
            "Port distant",
        ]
        positions = [case.headers.index(field) + 1 for field in fields]
        return [tuple(rows[row][i] for i in positions) for row in sorted(rows)]
    finally:
        case.close()


def disk_collection(source, workspace, *, source_kind="mounted", **kwargs):
    return DiskCollection(
        source,
        workspace,
        ToolPack(workspace.parent / "empty-tool-pack"),
        settings=Settings(memory_mb=256, threads=1),
        source_kind=source_kind,
        **kwargs,
    )


def assert_capture(report, relative, payload, partition):
    [capture] = [
        record
        for record in report["disk"]["artifacts"]
        if (record["relative"], record["partition"]) == (relative, partition)
    ]
    assert capture["size"] == len(payload)
    assert capture["sha256"] == hashlib.sha256(payload).hexdigest()
    assert Path(capture["extracted"]).read_bytes() == payload
    assert not list(Path(report["output"]).rglob("*.partial"))
    return capture


def test_mounted_capture_displays_original_times_and_exact_closed_rows(tmp_path):
    volume = tmp_path / "volume"
    source = volume / "var/log/auth.log"
    source.parent.mkdir(parents=True)
    source.write_bytes(AUTH)
    (volume / "notes.txt").write_text("not a selected artifact", encoding="utf-8")
    # The original filesystem time is known independently of the staging copy.
    instant_ns = 1_700_000_000_000_000_000
    os.utime(source, ns=(instant_ns, instant_ns))
    instant = "2023-11-14T22:13:20+00:00"
    published = []
    collection = disk_collection(volume, tmp_path / "case", ready=published.extend)
    report = collection.parse()
    assert report["status"] == "complete"
    assert report["disk"]["visited"] == 2 and report["disk"]["extracted"] == 1
    capture = assert_capture(report, "var/log/auth.log", AUTH, "volume")
    [entry] = report["files"]
    [document] = published
    assert report["documents"] == published
    assert entry["status"] == "complete"
    assert entry["sha256"] == document["source"]["sha256"] == capture["sha256"]
    assert entry["modified"] == document["navigation"]["modified"] == capture["modified"]
    assert capture["modified"] == instant
    assert entry["collected"] == capture["collected"]
    assert entry["created"] == capture["created"]
    assert log_rows(document) == EXPECTED_AUTH
    assert document["verification"] == {"status": "ok", "rows": 2, "expected": 2}
    disk_receipt = json.loads((collection.output / "disk-source.json").read_text())
    assert disk_receipt == report["disk"]
    assert source.read_bytes() == AUTH and source.stat().st_mtime_ns == instant_ns


def test_staging_change_before_first_read_cannot_publish_different_evidence(tmp_path):
    volume = tmp_path / "volume"
    source = volume / "var/log/auth.log"
    source.parent.mkdir(parents=True)
    source.write_bytes(AUTH)
    changed = []
    published = []

    def simulate_ordinary_staging_edit(text):
        # Only the disposable case copy changes, at the parser's start; the
        # acquired data remains untouched. Both versions are valid log files.
        if text.startswith("Collecte : ") and not changed:
            local = collection.root / "volume/var/log/auth.log"
            local.write_bytes(AUTH_LINES[1])
            changed.append(local)

    collection = disk_collection(
        volume,
        tmp_path / "case",
        progress=simulate_ordinary_staging_edit,
        ready=published.extend,
    )
    report = collection.parse()
    assert changed
    assert not report["documents"] and not published
    [entry] = report["files"]
    assert entry["status"] == "error" and "changed" in entry["error"].casefold()
    [capture] = report["disk"]["artifacts"]
    assert capture["sha256"] == entry["sha256"] == hashlib.sha256(AUTH).hexdigest()
    assert source.read_bytes() == AUTH


def test_staging_change_of_sqlite_companions_is_reported_before_parsing(tmp_path):
    volume = tmp_path / "volume"
    volume.mkdir()
    source = volume / "History"
    producer = sqlite3.connect(source)
    try:
        producer.execute("PRAGMA journal_mode=WAL")
        producer.execute("CREATE TABLE visits (url TEXT)")
        producer.commit()
        producer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        producer.execute("INSERT INTO visits VALUES ('https://evidence.example/one')")
        producer.commit()
        originals = {item.name: item.read_bytes() for item in volume.iterdir()}
        removed = []

        def progress(text):
            if text.startswith("Collecte : ") and not removed:
                # Simulate an ordinary cleanup deleting a staging sidecar
                # between acquisition and parser startup. Original WAL intact.
                companion = collection.root / "volume/History-wal"
                companion.unlink()
                removed.append(companion)

        collection = disk_collection(volume, tmp_path / "case", progress=progress)
        report = collection.parse()
        [entry] = report["files"]
        assert removed and entry["status"] == "error"
        assert "companion" in entry["error"].casefold()
        assert not report["documents"]
        receipts = {item["relative"]: item for item in report["disk"]["artifacts"]}
        assert set(receipts) == set(originals)
        for name, contents in originals.items():
            assert (volume / name).read_bytes() == contents
            assert receipts[name]["sha256"] == hashlib.sha256(contents).hexdigest()
    finally:
        producer.close()


def test_staging_archive_change_cannot_publish_new_log_members(tmp_path):
    volume = tmp_path / "volume"
    archive = volume / "var/log/cold-backup"
    archive.parent.mkdir(parents=True)
    with zipfile.ZipFile(archive, "w") as output:
        output.writestr("logs/auth.log", AUTH)
    original = archive.read_bytes()
    changed = []

    def progress(text):
        if text.startswith("Opening the archive:") and not changed:
            local = collection.root / "volume/var/log/cold-backup"
            with zipfile.ZipFile(local, "w") as output:
                output.writestr("logs/auth.log", AUTH_LINES[1])
            changed.append(local)

    collection = disk_collection(volume, tmp_path / "case", progress=progress)
    report = collection.parse()
    assert changed and not report["documents"]
    [entry] = report["files"]
    assert entry["status"] in ("attention", "error")
    assert "changed" in (entry.get("reason") or entry.get("error")).casefold()
    assert entry["sha256"] == hashlib.sha256(original).hexdigest()
    assert archive.read_bytes() == original


def test_generic_archive_member_retains_the_disk_partition_and_capture_hash(tmp_path):
    volume = tmp_path / "volume"
    archive = volume / "var/log/cold-backup"
    archive.parent.mkdir(parents=True)
    # An ordinary ZIP backup without an extension takes the collection's
    # signature-based archive path, rather than LinuxLogs' own ZIP handler.
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as output:
        output.writestr("logs/auth.log", AUTH)
    expected = archive.read_bytes()
    collection = disk_collection(volume, tmp_path / "case")
    report = collection.parse()
    capture = assert_capture(report, "var/log/cold-backup", expected, "volume")
    [document] = report["documents"]
    origin = document["navigation"]
    assert origin["partition"] == "volume"
    assert origin["relative"] == "var/log/cold-backup!/logs/auth.log"
    assert origin["extracted"] == capture["extracted"]
    assert origin["sha256"] == capture["sha256"]
    assert document["source"]["sha256"] == hashlib.sha256(AUTH).hexdigest()
    assert log_rows(document) == EXPECTED_AUTH
    assert archive.read_bytes() == expected


def test_cancel_before_first_copy_has_no_partial_artifact_or_analysis(tmp_path):
    volume = tmp_path / "volume"
    source = volume / "var/log/auth.log"
    source.parent.mkdir(parents=True)
    source.write_bytes(AUTH)
    event = threading.Event()

    def progress(message):
        if message.startswith("Extraction en lecture seule"):
            event.set()

    collection = disk_collection(volume, tmp_path / "case", progress=progress)
    with cancellation_scope(event):
        report = collection.parse()
    assert event.is_set() and report["status"] == "cancelled"
    assert report["disk"]["extracted"] == 0
    assert not report["disk"]["artifacts"] and not report["documents"]
    assert not list(collection.root.rglob("*.partial"))
    assert not [entry for entry in collection.root.rglob("*") if entry.is_file()]
    assert source.read_bytes() == AUTH
    assert not (collection.output / "collection.fireblade-session").exists()
    receipt = json.loads((collection.output / "collection.json").read_text())
    assert receipt["status"] == "cancelled" and not receipt["documents"]


def test_cancel_during_real_multiblock_copy_removes_the_unfinished_artifact(tmp_path):
    volume = tmp_path / "volume"
    volume.mkdir()
    source = volume / "auth.log"
    source.write_bytes(AUTH * 14_000)  # More than two 1 MiB copy blocks.
    original = file_hash(source)
    event = threading.Event()
    chunks = []

    class CancellingReader(io.BufferedReader):
        def read(self, size=-1):
            contents = super().read(size)
            chunks.append(len(contents))
            if len(chunks) == 2:
                event.set()
            return contents

    class CopySource:
        # Delegate stat and bytes to the real disposable source, exposing a
        # deterministic cancellation boundary during its second read.
        def stat(self):
            return source.stat()

        def open(self, mode):
            return CancellingReader(source.open(mode, buffering=0))

        def __str__(self):
            return str(source)

    collection = disk_collection(volume, tmp_path / "case")
    with cancellation_scope(event), pytest.raises(OperationCancelled):
        collection.copy_artifact(CopySource(), "volume", "auth.log")
    assert chunks == [1024**2, 1024**2]
    assert not collection.disk["artifacts"] and collection.disk["extracted"] == 0
    assert not [item for item in collection.root.rglob("*") if item.is_file()]
    assert file_hash(source) == original


def test_an_unreadable_mounted_log_is_reported_without_losing_its_readable_neighbour(tmp_path):
    volume = tmp_path / "volume"
    logs = volume / "var/log"
    logs.mkdir(parents=True)
    readable = logs / "auth.log"
    unreadable = logs / "syslog"
    readable.write_bytes(AUTH_LINES[0])
    unreadable.write_bytes(AUTH_LINES[1])
    unreadable.chmod(0)
    try:
        if os.access(unreadable, os.R_OK):
            pytest.skip("Current test user can still read the permission-denied fixture.")
        report = disk_collection(volume, tmp_path / "case").parse()
        assert report["status"] == "complete"
        assert report["disk"]["visited"] == 2 and report["disk"]["extracted"] == 1
        [problem] = report["disk"]["errors"]
        assert problem["partition"] == "volume" and problem["path"] == str(unreadable)
        assert problem["reason"]
        [document] = report["documents"]
        assert log_rows(document) == [EXPECTED_AUTH[0]]
        assert_capture(report, "var/log/auth.log", AUTH_LINES[0], "volume")
        assert {entry["status"] for entry in report["files"]} == {"complete", "error"}
    finally:
        unreadable.chmod(0o600)
    assert readable.read_bytes() == AUTH_LINES[0]
    assert unreadable.read_bytes() == AUTH_LINES[1]


def test_cancel_after_publication_retains_only_the_closed_completed_result(tmp_path):
    volume = tmp_path / "volume"
    directory = volume / "var/log"
    directory.mkdir(parents=True)
    payloads = {"auth.log": AUTH_LINES[0], "syslog": AUTH_LINES[1]}
    for name, payload in payloads.items():
        (directory / name).write_bytes(payload)
    event = threading.Event()
    published = []

    def ready(documents):
        published.extend(documents)
        event.set()

    collection = disk_collection(volume, tmp_path / "case", ready=ready)
    with cancellation_scope(event):
        report = collection.parse()
    assert report["status"] == "cancelled"
    assert len(report["documents"]) == len(published) == 1
    assert report["documents"] == published
    [document] = published
    name = Path(document["navigation"]["relative"]).name
    assert log_rows(document) == [EXPECTED_AUTH[0 if name == "auth.log" else 1]]
    assert {entry["status"] for entry in report["files"]} == {"complete", "pending"}
    # Inventory precedes parsing. Both closed captures remain, even though
    # only one finished the parser and was published to the session.
    assert report["disk"]["extracted"] == 2
    for name, payload in payloads.items():
        assert_capture(report, "var/log/" + name, payload, "volume")
        assert (directory / name).read_bytes() == payload
    documents, _active = read_session(collection.output / "collection.fireblade-session")
    assert [item.path for item in documents] == [document["path"]]


def test_encrypted_first_partition_does_not_change_clear_partition_identity(tmp_path):
    # Only the preexisting repository's publicly documented benign test
    # volume and recovery password are used; no real keys or devices.
    encrypted = encrypted_image(tmp_path / "encrypted.img").read_bytes()
    clear_log = LOG.replace(b"alice", b"carol")
    clear = fat_image(tmp_path / "clear.img").read_bytes().replace(LOG, clear_log)
    image = two_partition_image(tmp_path / "mixed.raw", (encrypted, clear))
    original = file_hash(image)
    locked = browse(image)["partitions"]
    assert locked == [
        {"index": 1, "type": "BitLocker", "locked": True, "bitlocker": True},
        {"index": 2, "type": "fat"},
    ]
    with open_image(image) as target:
        assert image_entry(target, 2, "/VAR/LOG/AUTH.LOG").read_bytes() == clear_log
    partial = disk_collection(image, tmp_path / "partial", source_kind="image").parse()
    assert partial["status"] == "complete"
    assert_capture(partial, "VAR/LOG/AUTH.LOG", clear_log, "partition-2")
    assert len(partial["disk"]["errors"]) == 1
    assert partial["disk"]["errors"][0]["partition"] == "partition-1"
    [document] = partial["documents"]
    assert log_rows(document) == [
        ("2026-11-03T12:00:00+00:00", "host", "42", "carol", "192.0.2.1", "22")
    ]
    opened = browse(image, recovery_key=RECOVERY_PASSWORD)["partitions"]
    assert opened == [
        {"index": 1, "type": "fat", "bitlocker": True},
        {"index": 2, "type": "fat"},
    ]
    report = disk_collection(
        image, tmp_path / "complete", source_kind="image", recovery_key=RECOVERY_PASSWORD
    ).parse()
    assert report["status"] == "complete" and not report["disk"]["errors"]
    assert_capture(report, "VAR/LOG/AUTH.LOG", LOG, "partition-1")
    assert_capture(report, "VAR/LOG/AUTH.LOG", clear_log, "partition-2")
    assert len(report["documents"]) == 2
    assert RECOVERY_PASSWORD not in str(report)
    assert file_hash(image) == original


@pytest.mark.parametrize("kind", ["image", "physical"])
def test_pinned_fat_image_captures_exact_data_and_rows(tmp_path, kind):
    if kind == "physical" and os.name == "nt":
        pytest.skip("Windows physical access requires a real device, outside this audit.")
    image = fat_image(tmp_path / "source.img")
    original = file_hash(image)
    if kind == "image":
        assert browse(image)["partitions"] == [{"index": 1, "type": "fat"}]
        listing = browse(image, 1, "/VAR/LOG", sort="name")
        [entry] = listing["entries"]
        assert (entry["name"], entry["kind"], entry["size"]) == ("AUTH.LOG", "file", len(LOG))
        with open_image(image) as target:
            assert image_entry(target, 1, "/VAR/LOG/AUTH.LOG").read_bytes() == LOG
    report = disk_collection(image, tmp_path / "case", source_kind=kind).parse()
    assert report["status"] == "complete" and not report["disk"]["errors"]
    assert_capture(report, "VAR/LOG/AUTH.LOG", LOG, "partition-1")
    [document] = report["documents"]
    assert log_rows(document) == FAT_LOG
    assert file_hash(image) == original


def test_published_single_segment_ewf_captures_exact_fat_data(tmp_path):
    image = Path(__file__).parents[1] / "data/ewf/synthetic-fat.E01"
    digest = "32c533946f392a0e0a531be970c445b5f518e7a3e78230f50a4467d7bb26ddad"
    assert file_hash(image) == digest
    assert browse(image)["partitions"] == [{"index": 1, "type": "fat"}]
    with open_image(image) as target:
        assert image_entry(target, 1, "/VAR/LOG/AUTH.LOG").read_bytes() == LOG
    report = disk_collection(image, tmp_path / "case", source_kind="image").parse()
    assert report["status"] == "complete" and not report["disk"]["errors"]
    assert_capture(report, "VAR/LOG/AUTH.LOG", LOG, "partition-1")
    [document] = report["documents"]
    assert log_rows(document) == FAT_LOG
    assert file_hash(image) == digest


def numbered_raw_parts(tmp_path, first=1, segment_size=512 * 1024):
    source = fat_image(tmp_path / "whole.img").read_bytes()
    parts = []
    for index, offset in enumerate(range(0, len(source), segment_size), first):
        path = tmp_path / f"raw-acquisition.{index:03d}"
        path.write_bytes(source[offset : offset + segment_size])
        parts.append(path)
    return source, parts


@pytest.mark.parametrize("segment_size", [512 * 1024, 512 * 1024 + 17])
def test_numbered_raw_split_reads_exactly_at_and_across_segment_boundaries(tmp_path, segment_size):
    # Ordinary complete FAT volume, split into both aligned and non-aligned
    # pieces. Seeking to the final byte of a segment is a valid logical read.
    payload, parts = numbered_raw_parts(tmp_path, segment_size=segment_size)
    with open_image(parts[0]) as target:
        [disk] = target.disks
        for boundary in range(segment_size, len(payload), segment_size):
            for offset, count in ((boundary - 1, 1), (boundary - 1, 3), (boundary, 1)):
                disk.seek(offset)
                assert disk.read(count) == payload[offset : offset + count]
        disk.seek(len(payload) - 1)
        assert disk.read(1) == payload[-1:]
        assert disk.read(1) == b""
        assert image_entry(target, 1, "/VAR/LOG/AUTH.LOG").read_bytes() == LOG


@pytest.mark.parametrize("first", [0, 1])
def test_complete_numbered_raw_split_keeps_all_bytes_and_closes_segments(tmp_path, first):
    payload, parts = numbered_raw_parts(tmp_path, first)
    expected = {path: file_hash(path) for path in parts}
    with open_image(parts[0]) as target:
        [disk] = target.disks
        assert disk.__type__ == "split"
        assert disk.size == len(payload)
        disk.seek(0)
        assert disk.read(len(payload)) == payload
        assert image_entry(target, 1, "/VAR/LOG/AUTH.LOG").read_bytes() == LOG
        handles = list(disk._fhs)
    # Dissect's SplitContainer.close() does not close its own backing handles.
    # The application owns the read-only segment streams for this context.
    assert all(stream.closed for stream in handles)
    assert image_segments(parts[0]) == parts
    report = disk_collection(parts[0], tmp_path / "case", source_kind="image").parse()
    assert report["status"] == "complete" and not report["disk"]["errors"]
    assert_capture(report, "VAR/LOG/AUTH.LOG", LOG, "partition-1")
    [document] = report["documents"]
    assert log_rows(document) == FAT_LOG
    assert all(file_hash(part) == sha for part, sha in expected.items())


def test_numbered_raw_split_with_missing_interior_segment_is_not_a_complete_image(tmp_path):
    _payload, parts = numbered_raw_parts(tmp_path)
    present = {path: file_hash(path) for path in (parts[0], parts[2])}
    hidden = parts[1].with_suffix(".unavailable")
    parts[1].rename(hidden)
    try:
        # The filesystem and its early log are still readable. Silently
        # analysing only the concatenated survivors would misdescribe the
        # acquisition as complete.
        with pytest.raises(ValueError, match="incomplet|incomplete|segment"):
            browse(parts[0])
    finally:
        hidden.rename(parts[1])
    assert all(file_hash(path) == sha for path, sha in present.items())
