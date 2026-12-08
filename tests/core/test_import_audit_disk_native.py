"""Independent native filesystem/image writers qualify the real Dissect backend.

Every writer receives only a newly created disposable regular file. No loop
devices, mounts, host drives, recovery keys or elevated privileges are used.
Tests requiring a particular native command skip when it isn't installed.
"""

import gzip
import hashlib
import io
import json
import os
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest

from fireblade.core.collection import ToolPack
from fireblade.core.disk import DiskCollection, image_segments
from fireblade.core.disk_browser import browse, image_entry, open_ewf_disk, open_image
from fireblade.core.engine import Case
from fireblade.core.settings import Settings
from tests.core.test_disk import LOG, fat_image
from tests.core.test_import_audit_disk import (
    AUTH,
    AUTH_LINES,
    EXPECTED_AUTH,
    FAT_LOG,
    assert_capture,
    disk_collection,
    file_hash,
    log_rows,
)

MIB = 1024**2

pytestmark = pytest.mark.skipif(os.name != "posix", reason="Native fixture writers require Linux.")


def native(command, *args, incoming=None, cwd=None, binary=False):
    executable = shutil.which(command)
    if executable is None:
        pytest.skip(f"Native fixture writer unavailable: {command}")
    result = subprocess.run(
        [executable, *map(str, args)],
        stdin=incoming,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        cwd=cwd,
        check=False,
        timeout=90,
    )
    output = result.stdout.decode("utf-8", errors="replace")
    assert result.returncode == 0, f"{command}: {output}"
    return result.stdout if binary else output


def blank_image(path, size):
    with path.open("xb") as stream:
        stream.truncate(size)
    return path


def full_capture(image, tmp_path, relative, payload, expected_rows):
    original = file_hash(image)
    report = disk_collection(image, tmp_path / "case", source_kind="image").parse()
    assert report["status"] == "complete" and not report["disk"]["errors"]
    capture = assert_capture(report, relative, payload, "partition-1")
    [document] = [
        item for item in report["documents"] if item["navigation"]["relative"] == relative
    ]
    assert document["source"]["sha256"] == capture["sha256"]
    assert log_rows(document) == expected_rows
    assert document["verification"]["status"] == "ok"
    assert file_hash(image) == original
    return report


def build_fat(tmp_path, variant, size):
    image = blank_image(tmp_path / f"fat{variant}.img", size)
    native("mkfs.fat", "-F", variant, "-n", "KOGA", "-i", "10203040", image)
    log = tmp_path / "auth-input.log"
    log.write_bytes(AUTH)
    note = tmp_path / "notes.txt"
    note.write_text("disposable notes", encoding="utf-8")
    native("mmd", "-i", image, "::/VAR")
    native("mmd", "-i", image, "::/VAR/LOG")
    native("mcopy", "-i", image, log, "::/VAR/LOG/AUTH.LOG")
    native("mcopy", "-i", image, note, "::/Reader Notes.txt")
    # mtools is an independent oracle for the bytes written by the formatter.
    exported = tmp_path / "mtools-export.log"
    native("mcopy", "-i", image, "::/VAR/LOG/AUTH.LOG", exported)
    assert exported.read_bytes() == AUTH
    image.chmod(0o444)
    return image


@pytest.mark.parametrize("variant,size", [(12, 1474560), (16, 16 * MIB), (32, 64 * MIB)])
def test_native_fat12_fat16_fat32_read_exact_long_names_and_rows(tmp_path, variant, size):
    image = build_fat(tmp_path, variant, size)
    assert browse(image)["partitions"] == [{"index": 1, "type": "fat"}]
    root = browse(image, 1, "/", sort="name")["entries"]
    assert [(entry["name"], entry["kind"]) for entry in root] == [
        ("VAR", "directory"),
        ("Reader Notes.txt", "file"),
    ]
    [entry] = browse(image, 1, "/VAR/LOG")["entries"]
    assert (entry["name"], entry["size"], entry["kind"]) == ("AUTH.LOG", len(AUTH), "file")
    with open_image(image) as target:
        assert image_entry(target, 1, "/VAR/LOG/AUTH.LOG").read_bytes() == AUTH
        assert image_entry(target, 1, "/reader notes.txt").read_bytes() == b"disposable notes"
        with pytest.raises(ValueError, match="volume label"):
            image_entry(target, 1, "/KOGA")
    report = full_capture(image, tmp_path, "VAR/LOG/AUTH.LOG", AUTH, EXPECTED_AUTH)
    assert report["disk"]["visited"] == 2
    assert report["disk"]["extracted"] == 1


def test_a_disk_archive_cannot_substitute_a_different_valid_secondary_volume(tmp_path):
    from fireblade.core.external_archives import available

    if not available("7zip"):
        pytest.skip("The native split archive decoder is unavailable.")

    class SequentialWriter(io.BytesIO):
        def seek(self, *_args):
            raise io.UnsupportedOperation("Sequential ZIP stream")

    def archive_parts(payload):
        # Ordinary ZIP stream with a data descriptor, as produced when an
        # archival writer cannot seek. Two complete valid archives have the
        # same first 128-byte segment and different later log contents.
        stream = SequentialWriter()
        with zipfile.ZipFile(stream, "w") as archive:
            member = zipfile.ZipInfo("logs/auth.log", (2026, 11, 3, 0, 0, 0))
            archive.writestr(member, payload)
        encoded = stream.getvalue()
        with zipfile.ZipFile(io.BytesIO(encoded)) as archive:
            assert archive.read("logs/auth.log") == payload
        return [encoded[i : i + 128] for i in range(0, len(encoded), 128)]

    first = archive_parts(AUTH_LINES[0] * 4 + AUTH_LINES[1])
    second = archive_parts(AUTH_LINES[0] * 4 + AUTH_LINES[1].replace(b"bob", b"eve"))
    assert first[0] == second[0] and first[1:] != second[1:] and len(first) == len(second)
    volume = tmp_path / "volume"
    logs = volume / "var/log"
    logs.mkdir(parents=True)
    for index, payload in enumerate(first, 1):
        (logs / f"archive.zip.{index:03d}").write_bytes(payload)
    originals = {path.name: path.read_bytes() for path in logs.iterdir()}
    clean = disk_collection(volume, tmp_path / "clean-case").parse()
    assert clean["status"] == "complete" and not clean["disk"]["errors"]
    [document] = clean["documents"]
    assert log_rows(document) == [EXPECTED_AUTH[0]] * 4 + [EXPECTED_AUTH[1]]
    assert document["navigation"]["relative"] == "var/log/archive.zip.001!/logs/auth.log"
    changed = []

    def progress(text):
        if text.startswith("Opening the archive:") and not changed:
            # Simulate selecting/copied segments from a second ordinary
            # version of the same acquisition in the staging directory only.
            for index, payload in enumerate(second[1:], 2):
                target = collection.root / "volume/var/log" / f"archive.zip.{index:03d}"
                target.write_bytes(payload)
            changed.append(True)

    collection = disk_collection(volume, tmp_path / "case", progress=progress)
    report = collection.parse()
    assert changed and not report["documents"]
    [primary] = [entry for entry in report["files"] if entry["path"].endswith(".001")]
    assert primary["status"] in ("attention", "error")
    assert "changed" in (primary.get("reason") or primary.get("error")).casefold()
    receipts = {Path(item["relative"]).name: item["sha256"] for item in report["disk"]["artifacts"]}
    for name, content in originals.items():
        assert (logs / name).read_bytes() == content
        assert receipts[name] == hashlib.sha256(content).hexdigest()
        [entry] = [item for item in report["files"] if Path(item["path"]).name == name]
        assert entry["sha256"] == receipts[name]


def build_ext(tmp_path, variant):
    tree = tmp_path / "fixture-tree"
    logs = tree / "var/log"
    logs.mkdir(parents=True)
    (logs / "auth.log").write_bytes(AUTH)
    rotated = gzip.compress(AUTH_LINES[1], mtime=0)
    (logs / "journal-équipe.log.1.gz").write_bytes(rotated)
    (logs / "current.log").symlink_to("auth.log")
    (tree / "var/alias").symlink_to("log", target_is_directory=True)
    notes = tree / "notes"
    notes.mkdir()
    for index in range(205):
        (notes / f"entry-{index:03d}.txt").write_bytes(b"x" * index)
    image = blank_image(tmp_path / f"{variant}.img", 24 * MIB)
    native("mke2fs", "-q", "-F", "-t", variant, "-d", tree, image)
    exported = tmp_path / "debugfs-export.log"
    native("debugfs", "-R", f'dump /var/log/auth.log "{exported}"', image)
    assert exported.read_bytes() == AUTH
    image.chmod(0o444)
    return image, rotated


@pytest.mark.parametrize("variant", ["ext2", "ext3", "ext4"])
def test_native_ext_filesystem_directory_paging_symlinks_gzip_and_rows(tmp_path, variant):
    image, rotated = build_ext(tmp_path, variant)
    assert browse(image)["partitions"] == [{"index": 1, "type": "ext"}]
    first = browse(image, 1, "/notes", sort="name")
    second = browse(image, 1, "/notes", offset=first["next"], sort="name")
    assert first["next"] == 200 and second["next"] is None
    assert [item["name"] for item in first["entries"] + second["entries"]] == [
        f"entry-{index:03d}.txt" for index in range(205)
    ]
    largest = browse(image, 1, "/notes", sort="size", descending=True)
    assert [(entry["name"], entry["size"]) for entry in largest["entries"][:3]] == [
        ("entry-204.txt", 204),
        ("entry-203.txt", 203),
        ("entry-202.txt", 202),
    ]
    hits = browse(image, 1, "/notes", query="ENTRY-20", kind="file", sort="name")
    assert [item["name"] for item in hits["entries"]] == [
        f"entry-{index:03d}.txt" for index in range(200, 205)
    ]
    entries = browse(image, 1, "/var/log", sort="name")["entries"]
    assert [(item["name"], item["kind"]) for item in entries] == [
        ("auth.log", "file"),
        ("current.log", "link"),
        ("journal-équipe.log.1.gz", "file"),
    ]
    assert [item["name"] for item in browse(image, 1, "/var", kind="directory")["entries"]] == [
        "log"
    ]
    with open_image(image) as target:
        assert image_entry(target, 1, "/var/log/auth.log").read_bytes() == AUTH
        assert image_entry(target, 1, "/var/log/journal-équipe.log.1.gz").read_bytes() == rotated
        with pytest.raises(ValueError, match="Links"):
            image_entry(target, 1, "/var/log/current.log")
    report = full_capture(image, tmp_path, "var/log/auth.log", AUTH, EXPECTED_AUTH)
    assert report["disk"]["extracted"] == 2 and len(report["documents"]) == 2
    assert_capture(report, "var/log/journal-équipe.log.1.gz", rotated, "partition-1")
    [document] = [
        row
        for row in report["documents"]
        if row["navigation"]["relative"] == "var/log/journal-équipe.log.1.gz"
    ]
    assert log_rows(document) == [EXPECTED_AUTH[1]]


def test_native_ntfs_browse_and_collect_real_filesystem_bytes(tmp_path):
    image = blank_image(tmp_path / "disk.ntfs", 48 * MIB)
    native("mkntfs", "-F", "-Q", "-L", "KOGA", image)
    source = tmp_path / "auth.log"
    source.write_bytes(AUTH)
    # $Extend already exists on a fresh NTFS filesystem, and its children
    # are candidates in disk triage. All data is an ordinary synthetic log.
    native("ntfscp", image, source, "/$Extend/AUTH.LOG")
    exported = native("ntfscat", image, "/$Extend/AUTH.LOG")
    assert exported == AUTH.decode("ascii")
    # Independent ntfs-3g access to the formatter-created, valid native
    # security-descriptor stream. $Secure has no unnamed $DATA attribute.
    sds = native("ntfscat", "-n", "$SDS", image, "/$Secure", binary=True)
    assert len(sds) > 0
    image.chmod(0o444)
    assert browse(image)["partitions"] == [{"index": 1, "type": "ntfs"}]
    [entry] = browse(image, 1, "/$Extend", query="AUTH.LOG")["entries"]
    assert entry["name"] == "AUTH.LOG" and entry["size"] == len(AUTH)
    stream = next(
        item
        for item in browse(image, 1, "/", query="$Secure")["entries"]
        if item["name"] == "$Secure:$SDS"
    )
    assert stream["kind"] == "file" and stream["size"] == len(sds)
    with open_image(image) as target:
        assert image_entry(target, 1, "/$Extend/AUTH.LOG").read_bytes() == AUTH
        assert image_entry(target, 1, "/$Secure:$SDS").read_bytes() == sds
    report = full_capture(image, tmp_path, "$Extend/AUTH.LOG", AUTH, EXPECTED_AUTH)
    assert any(item["relative"] == "$MFT" for item in report["disk"]["artifacts"])
    capture = assert_capture(report, "$Secure:$SDS", sds, "partition-1")
    [entry] = [row for row in report["files"] if row["path"] == capture["extracted"]]
    assert entry["tools"] == ["MFTECmd"]


@pytest.mark.parametrize(
    "folder,filename,name,digest,expected_rows",
    [
        (
            "i30",
            "$I30",
            "$I30",
            "070caf5b4f88a7940537506db1a470a3bbf3b1bf94562b699b20cc74eee223d7",
            88,
        ),
        (
            "sds",
            "$Secure_$SDS",
            "$Secure_$SDS",
            "bac95c15f21a4422696610f96bf01bd5035902ac2d01a4421cb115c8c9b9268b",
            508,
        ),
        (
            "sds",
            "$Secure_$SDS",
            "$SDS",
            "bac95c15f21a4422696610f96bf01bd5035902ac2d01a4421cb115c8c9b9268b",
            508,
        ),
    ],
)
def test_mounted_ntfs_export_reaches_the_real_mft_reader(
    tmp_path, folder, filename, name, digest, expected_rows
):
    # Public, pinned forensic training exports; the companion domain audit
    # qualifies their independent MFTECmd runs and exact fixture hashes.
    directory = os.environ.get("DISK_AUDIT_NTFS_ARTIFACT_DIR")
    readers = os.environ.get("FIREBLADE_IMPORT_AUDIT_READERS")
    if not directory or not readers:
        pytest.skip("Pinned public NTFS exports and native reader pack not staged.")
    fixture = Path(directory) / folder / filename
    pack = ToolPack(Path(readers))
    if not fixture.is_file() or not pack.available("MFTECmd"):
        pytest.skip("Pinned NTFS export or native MFTECmd unavailable.")
    assert file_hash(fixture) == digest
    volume = tmp_path / "mounted"
    volume.mkdir()
    original = volume / name
    shutil.copyfile(fixture, original)
    original.chmod(0o444)
    collection = DiskCollection(
        volume,
        tmp_path / "case",
        pack,
        settings=Settings(memory_mb=512, threads=1),
    )
    report = collection.parse()
    assert report["status"] == "complete" and not report["disk"]["errors"]
    assert report["disk"]["extracted"] == 1
    capture = assert_capture(report, name, fixture.read_bytes(), "volume")
    [entry] = report["files"]
    assert entry["tools"] == ["MFTECmd"] and entry["status"] == "complete"
    [document] = report["documents"]
    assert document["source"]["sha256"] == capture["sha256"] == digest
    case = Case(document["path"])
    try:
        assert case.info["rows"] == expected_rows
        first = case.rows_by_ids([1])[1]
        if folder == "i30":
            assert first[case.headers.index("FileName") + 1] == "Folder1"
        else:
            assert first[case.headers.index("Id") + 1] == "256"
    finally:
        case.close()
    assert file_hash(original) == file_hash(fixture) == digest


def test_native_empty_exfat_volume_is_recognised_but_has_no_artifacts(tmp_path):
    image = blank_image(tmp_path / "disk.img", 16 * MIB)
    native("mkfs.exfat", "-L", "KOGA", image)
    image.chmod(0o444)
    original = file_hash(image)
    assert browse(image)["partitions"] == [{"index": 1, "type": "exfat"}]
    assert browse(image, 1, "/")["entries"] == []
    report = disk_collection(image, tmp_path / "case", source_kind="image").parse()
    assert report["status"] == "complete" and not report["disk"]["errors"]
    assert report["disk"]["visited"] == report["disk"]["extracted"] == 0
    assert not report["documents"]
    assert file_hash(image) == original


def public_exfat(name, digest):
    # Pinned public Dissect FAT 3.13 fixtures, not downloaded automatically by
    # the suite. The independent audit records their LFS hashes and the
    # exfatprogs metadata/raw-offset oracle.
    directory = os.environ.get("DISK_AUDIT_EXFAT_DIR")
    if not directory:
        pytest.skip("Provide the pinned public exFAT fixture directory.")
    image = Path(directory) / name
    if not image.is_file():
        pytest.skip(f"Public exFAT fixture unavailable: {name}")
    assert file_hash(image) == digest
    return image


def test_pinned_exfat_metadata_uses_exact_recorded_centiseconds_and_file_bytes(tmp_path):
    image = public_exfat(
        "exfat.bin", "f246c09038c702a627b34b288b04c1a6253cc2e43dd7b07dc7e5b5bc867e3c20"
    )
    original = file_hash(image)
    root = browse(image, 1, "/", sort="name")["entries"]
    assert [(entry["name"], entry["kind"], entry["size"]) for entry in root] == [
        ("directory", "directory", 512),
        ("System Volume Information", "directory", 512),
        ("cat.jpg", "file", 88786),
        ("find_me.txt", "file", 9),
    ]
    entries = {entry["name"]: entry for entry in root}
    # Independent raw directory-entry decoder at offsets 0x21ae0/0x21a60
    # (identified by native dump.exfat) supplies exact source clocks.
    assert entries["find_me.txt"]["created"] == "2019-04-17T08:56:18.030000+00:00"
    assert entries["find_me.txt"]["modified"] == "2019-04-17T08:30:52+00:00"
    assert entries["System Volume Information"]["modified"] == "2019-04-17T08:55:47.930000+00:00"
    with open_image(image) as target:
        node = image_entry(target, 1, "/find_me.txt")
        assert node.read_bytes() == b"found me!"
        cat = image_entry(target, 1, "/cat.jpg").read_bytes()
        # exfatprogs reports first cluster 20 and contiguous length 88786;
        # the literal digest comes from the corresponding independent raw range.
        assert hashlib.sha256(cat).hexdigest() == (
            "97a7309f0d68373dff7352eb557733250b29c09d026d9e816841485c73eeee7c"
        )
        # The direct artifact copier and the explorer must agree on source metadata.
        collection = disk_collection(image, tmp_path / "case", source_kind="image")
        collection.copy_artifact(node, "partition-1", "find_me.txt")
    capture = assert_capture(collection.report, "find_me.txt", b"found me!", "partition-1")
    assert capture["created"] == entries["find_me.txt"]["created"]
    assert capture["modified"] == entries["find_me.txt"]["modified"]
    assert file_hash(image) == original


def test_pinned_exfat_zero_length_file_can_be_collected_and_downloaded(tmp_path):
    from fastapi.testclient import TestClient

    from fireblade.core.investigations import InvestigationLibrary
    from fireblade.web.server import create_app

    fixture = public_exfat(
        "exfat4m.bin", "21350fa8b43f67b1d726dec1cdbd24505bffc8462db00d20017d5dd195557629"
    )
    image = tmp_path / "exfat.img"
    shutil.copyfile(fixture, image)
    image.chmod(0o444)
    original = file_hash(image)
    roots = browse(image, 1, "/", sort="name")["entries"]
    assert [(entry["name"], entry["kind"], entry["size"]) for entry in roots] == [
        ("subdir", "directory", 4096),
        ("file.txt", "file", 0),
    ]
    listing = browse(image, 1, "/subdir")["entries"]
    assert [(entry["name"], entry["kind"], entry["size"]) for entry in listing] == [
        ("sub.txt", "file", 0)
    ]
    with open_image(image) as target:
        assert image_entry(target, 1, "/file.txt").read_bytes() == b""
        assert image_entry(target, 1, "/subdir/sub.txt").read_bytes() == b""
    workspace = tmp_path / "cases"
    identifier = InvestigationLibrary(workspace).create("exFAT source selection", "", "linux")["id"]
    base = f"/api/cases/{identifier}"
    with TestClient(create_app(workspace)) as client:
        registration = client.post(base + "/disk-images", json={"source": str(image)})
        assert registration.is_success, registration.text
        registered = registration.json()
        assert registered["partitions"] == [{"index": 1, "type": "exfat"}]
        url = base + f"/disk-images/{registered['id']}"
        params = {"partition": 1, "path": "/subdir/sub.txt"}
        preview = client.get(url + "/preview", params=params)
        assert preview.is_success and preview.json() == {
            "content": "",
            "truncated": False,
            "binary": False,
        }
        selected = client.post(url + "/files", json=params)
        assert selected.is_success, selected.text
        receipt = selected.json()
        assert receipt["name"] == "sub.txt" and receipt["size"] == 0
        assert receipt["sha256"] == hashlib.sha256(b"").hexdigest()
        download = client.get(base + f"/disk-files/{receipt['id']}")
        assert download.is_success and download.content == b""
    assert file_hash(image) == original


@pytest.mark.parametrize("label", ["dos", "gpt"])
def test_native_partition_table_keeps_two_distinct_volumes(tmp_path, label):
    first = fat_image(tmp_path / "volume-one.img").read_bytes()
    second_log = LOG.replace(b"alice", b"carol")
    second = first.replace(LOG, second_log)
    blocks = len(first) // 512
    starts = (2048, 6144)
    image = blank_image(tmp_path / "source.img", 6 * MIB)
    with (tmp_path / "sfdisk-input").open("w+", encoding="ascii") as spec:
        spec.write(f"label: {label}\nunit: sectors\n\n")
        for start in starts:
            spec.write(f"start={start},size={blocks},type={'1' if label == 'dos' else 'uefi'}\n")
        spec.seek(0)
        native("sfdisk", "--no-reread", "--no-tell-kernel", image, incoming=spec)
    independent = json.loads(native("sfdisk", "--json", image))["partitiontable"]
    assert independent["label"] == label
    assert [(p["start"], p["size"]) for p in independent["partitions"]] == [
        (start, blocks) for start in starts
    ]
    with image.open("r+b") as writer:
        for start, volume in zip(starts, (first, second)):
            writer.seek(start * 512)
            writer.write(volume)
    image.chmod(0o444)
    original = file_hash(image)
    assert browse(image)["partitions"] == [
        {"index": 1, "type": "fat"},
        {"index": 2, "type": "fat"},
    ]
    with open_image(image) as target:
        for index, payload in enumerate((LOG, second_log), 1):
            assert image_entry(target, index, "/VAR/LOG/AUTH.LOG").read_bytes() == payload
    report = disk_collection(image, tmp_path / "case", source_kind="image").parse()
    assert report["status"] == "complete" and not report["disk"]["errors"]
    for index, payload in enumerate((LOG, second_log), 1):
        assert_capture(report, "VAR/LOG/AUTH.LOG", payload, f"partition-{index}")
    assert len(report["documents"]) == 2
    by_partition = {row["navigation"]["partition"]: log_rows(row) for row in report["documents"]}
    assert by_partition == {
        "partition-1": FAT_LOG,
        "partition-2": [("2026-11-03T12:00:00+00:00", "host", "42", "carol", "192.0.2.1", "22")],
    }
    assert file_hash(image) == original


def ewf_segments(tmp_path, raw):
    stem = tmp_path / "acquisition"
    with raw.open("rb") as source:
        native(
            "ewfacquirestream",
            "-q",
            "-c",
            "none",
            "-S",
            MIB,
            "-t",
            stem,
            incoming=source,
        )
    segment_files = sorted(tmp_path.glob("acquisition.*"))
    assert len(segment_files) > 1
    for segment in segment_files:
        segment.chmod(0o444)
    independent = native("ewfverify", "-q", segment_files[0])
    assert "SUCCESS" in independent.upper(), independent
    return segment_files


def stream_hash(stream):
    digest = hashlib.sha256()
    while block := stream.read(1024**2):
        digest.update(block)
    return digest.hexdigest()


def test_real_segmented_ewf_acquisition_compares_complete_logical_disk_and_rejects_gaps(tmp_path):
    raw = build_fat(tmp_path, 16, 16 * MIB)
    parts = ewf_segments(tmp_path, raw)
    original = {path: file_hash(path) for path in parts}
    assert image_segments(parts[0]) == parts
    with open_ewf_disk(parts[0]) as disk:
        assert disk.size == raw.stat().st_size
        assert stream_hash(disk) == file_hash(raw)
    assert browse(parts[0])["partitions"] == [{"index": 1, "type": "fat"}]
    report = full_capture(parts[0], tmp_path, "VAR/LOG/AUTH.LOG", AUTH, EXPECTED_AUTH)
    assert report["disk"]["extracted"] == 1
    # Missing an interior segment and missing the final segment are normal
    # incomplete-copy errors. No bytes in any segment are modified.
    for absent in (parts[1], parts[-1]):
        temporary = absent.with_suffix(".unavailable")
        absent.rename(temporary)
        try:
            with pytest.raises(ValueError, match="incomplet|incomplete|full image"):
                browse(parts[0])
        finally:
            temporary.rename(absent)
    assert all(file_hash(part) == digest for part, digest in original.items())


def test_ewf_rollover_after_e99_uses_the_actual_next_segment_order(tmp_path):
    # A valid superfloppy filesystem followed by unused sectors is a normal
    # complete-disk capture. Uncompressed EWF and 1 MiB segments force rollover.
    raw = fat_image(tmp_path / "raw.img")
    with raw.open("r+b") as stream:
        stream.truncate(103 * MIB)
    raw.chmod(0o444)
    parts = ewf_segments(tmp_path, raw)
    assert len(parts) > 100
    rollover = next(path for path in parts if path.suffix.casefold() == ".eaa")
    sequence = image_segments(tmp_path / "acquisition.E01")
    assert sequence == parts
    hashes = {path: file_hash(path) for path in parts}
    with open_ewf_disk(parts[0]) as disk:
        assert disk.size == raw.stat().st_size
        assert stream_hash(disk) == file_hash(raw)
    report = full_capture(parts[0], tmp_path, "VAR/LOG/AUTH.LOG", LOG, FAT_LOG)
    assert report["disk"]["extracted"] == 1
    assert image_segments(rollover) == sequence
    with pytest.raises(ValueError, match="first EWF segment"):
        browse(rollover)
    assert all(file_hash(path) == digest for path, digest in hashes.items())


@pytest.mark.parametrize(
    "format_name,extension,kind,options",
    [
        pytest.param("vpc", ".vhd", "vhd", (), id="vhd-dynamic"),
        pytest.param("vpc", ".vhd", "vhd", ("-o", "subformat=fixed"), id="vhd-fixed"),
        pytest.param("vhdx", ".vhdx", "vhdx", (), id="vhdx-dynamic"),
        pytest.param("vhdx", ".vhdx", "vhdx", ("-o", "subformat=fixed"), id="vhdx-fixed"),
        pytest.param("vdi", ".vdi", "vdi", (), id="vdi-dynamic"),
        pytest.param("vdi", ".vdi", "vdi", ("-o", "static=on"), id="vdi-fixed"),
        pytest.param("qcow2", ".qcow2", "qcow2", (), id="qcow2"),
        pytest.param("qcow2", ".qcow2", "qcow2", ("-c",), id="qcow2-zlib"),
        pytest.param(
            "qcow2", ".qcow2", "qcow2", ("-c", "-o", "compression_type=zstd"), id="qcow2-zstd"
        ),
        pytest.param("vmdk", ".vmdk", "vmdk", (), id="vmdk-monolithicSparse"),
        pytest.param(
            "vmdk", ".vmdk", "vmdk", ("-c", "-o", "subformat=streamOptimized"), id="vmdk-stream"
        ),
    ],
)
def test_native_virtual_disk_container_round_trip(tmp_path, format_name, extension, kind, options):
    # Standalone virtual disks only, no snapshots, parent/backing files or VMs.
    raw = fat_image(tmp_path / "source.img")
    image = tmp_path / ("converted" + extension)
    native("qemu-img", "convert", "-f", "raw", "-O", format_name, *options, raw, image)
    restored = tmp_path / "qemu-oracle.img"
    native("qemu-img", "convert", "-f", format_name, "-O", "raw", image, restored)
    expected = raw.read_bytes()
    actual = restored.read_bytes()
    assert actual[: len(expected)] == expected and not any(actual[len(expected) :])
    image.chmod(0o444)
    assert browse(image)["partitions"] == [{"index": 1, "type": "fat"}]
    with open_image(image) as target:
        assert [disk.__type__ for disk in target.disks] == [kind]
        assert image_entry(target, 1, "/VAR/LOG/AUTH.LOG").read_bytes() == LOG
        metadata = getattr(target.disks[0], kind)
        backing_stream = metadata.disks[0].fh if kind == "vmdk" else metadata.fh
        underlying_file = getattr(backing_stream, "raw", None)
    # All advertised standalone formats own a closed, read-only media stream,
    # not an implicitly opened external file or an unclosed image handle.
    assert backing_stream.closed
    if underlying_file is not None:
        assert underlying_file.closed
    full_capture(image, tmp_path, "VAR/LOG/AUTH.LOG", LOG, FAT_LOG)


@pytest.mark.parametrize("format_name", ["qcow2", "vmdk"])
def test_a_virtual_disk_dependent_on_other_files_needs_a_standalone_export(tmp_path, format_name):
    # Both dependencies are generated by QEMU in the disposable fixture
    # directory. There are no external/host references, real VM disks or
    # crafted headers; these are ordinary valid image sets.
    raw = fat_image(tmp_path / "parent.raw")
    image = tmp_path / ("dependent." + format_name)
    if format_name == "qcow2":
        native(
            "qemu-img",
            "create",
            "-f",
            "qcow2",
            "-F",
            "raw",
            "-b",
            raw.name,
            image.name,
            cwd=tmp_path,
        )
    else:
        native(
            "qemu-img",
            "convert",
            "-f",
            "raw",
            "-O",
            "vmdk",
            "-o",
            "subformat=twoGbMaxExtentSparse",
            raw,
            image,
        )
    restored = tmp_path / "complete.raw"
    native("qemu-img", "convert", "-f", format_name, "-O", "raw", image, restored)
    assert restored.read_bytes() == raw.read_bytes()
    # Our single-file image registration cannot fingerprint its dependencies.
    # It must report this rather than offering misleading single-file receipts.
    before = {path: file_hash(path) for path in tmp_path.iterdir() if path.is_file()}
    with pytest.raises(ValueError, match="standalone|dependencies|parent"):
        browse(image)
    assert all(file_hash(path) == digest for path, digest in before.items())
