import gzip
import hashlib
import os
import stat
import struct
import tarfile
import warnings
import zipfile
from importlib import import_module
from io import BytesIO
from types import SimpleNamespace

import pytest

from fireblade.web.memory_sources import MemorySources

pytestmark = pytest.mark.skipif(os.name != "posix", reason="Memory acquisition uses POSIX storage")

DUMP = b"qualification memory image"


def _zip(*members, compression=zipfile.ZIP_STORED):
    blob = BytesIO()
    with zipfile.ZipFile(blob, "w", compression=compression) as container:
        for name, value in members:
            container.writestr(name, value)
    return blob.getvalue()


def _tar(*members, compressed=False):
    blob = BytesIO()
    with tarfile.open(fileobj=blob, mode="w:gz" if compressed else "w:") as container:
        for name, value in members:
            entry = name if isinstance(name, tarfile.TarInfo) else tarfile.TarInfo(name)
            entry.size = len(value)
            container.addfile(entry, BytesIO(value))
    return blob.getvalue()


@pytest.fixture
def archives():
    return import_module("fireblade.web.memory_archives")


def _store(tmp_path, packaged, name="arbitrary-name.bin"):
    storage = MemorySources(tmp_path)
    source = storage.add_source(name, "linux", [packaged])
    return storage, source


@pytest.mark.parametrize("format", ["zip", "tar", "tar.gz"])
def test_archive_detects_content_and_extracts_only_the_chosen_member(archives, tmp_path, format):
    members = [("captures/one.raw", b"other"), ("more/two.mem", DUMP), ("notes.txt", b"notes")]
    packaged = _zip(*members) if format == "zip" else _tar(*members, compressed=format == "tar.gz")
    storage, source = _store(tmp_path, packaged)
    listing = archives.list_members(storage, source["id"])
    assert listing["format"] == format
    assert listing["source_id"] == source["id"]
    assert [(m["name"], m["size"], m["index"]) for m in listing["members"]] == [
        ("captures/one.raw", 5, 0),
        ("more/two.mem", len(DUMP), 1),
    ]
    assert storage.list_sources() == [source]

    target = listing["members"][1]["id"]
    extracted = archives.import_member(storage, source["id"], target, "linux")
    reopened = MemorySources(tmp_path)
    assert reopened.get_source(extracted["id"]) == extracted
    assert reopened.source_path(extracted["id"]).read_bytes() == DUMP
    assert reopened.source_path(source["id"]).read_bytes() == packaged
    assert extracted["archive"] == {
        "id": source["id"],
        "sha256": hashlib.sha256(packaged).hexdigest(),
        "member": "more/two.mem",
        "index": 1,
        "format": format,
    }
    assert archives.import_member(reopened, source["id"], target, "linux") == extracted


def test_member_identifier_cannot_select_another_archive(archives, tmp_path):
    storage, archive = _store(tmp_path, _zip(("one.raw", DUMP)))
    second = storage.add_source("other.zip", "linux", [_zip(("one.raw", b"other"))])
    member = archives.list_members(storage, archive["id"])["members"][0]
    with pytest.raises(FileNotFoundError):
        archives.import_member(storage, second["id"], member["id"], "linux")
    assert len(storage.list_sources()) == 2


@pytest.mark.parametrize(
    "name", ["../escape.raw", "/absolute.raw", "C:/outside.raw", r"..\escape.raw"]
)
def test_unsafe_zip_member_rejects_the_archive(archives, tmp_path, name):
    storage, source = _store(tmp_path, _zip(("valid.raw", DUMP), (name, b"other")))
    with pytest.raises(ValueError, match="member path"):
        archives.list_members(storage, source["id"])
    assert storage.list_sources() == [source]


@pytest.mark.parametrize("name", ["same.raw", "SAME.raw", "./same.raw"])
def test_zip_rejects_duplicate_member_paths(archives, tmp_path, name):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        packaged = _zip(("same.raw", DUMP), (name, b"another capture"))
    storage, source = _store(tmp_path, packaged)
    with pytest.raises(ValueError, match="duplicate"):
        archives.list_members(storage, source["id"])
    assert storage.list_sources() == [source]


@pytest.mark.parametrize("format", ["zip", "tar"])
def test_links_are_refused_instead_of_followed(archives, tmp_path, format):
    if format == "zip":
        link = zipfile.ZipInfo("link.raw")
        link.create_system = 3
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        packaged = _zip((link, b"original.raw"))
    else:
        link = tarfile.TarInfo("link.raw")
        link.type = tarfile.LNKTYPE
        link.linkname = "original.raw"
        packaged = _tar((link, b""))
    storage, source = _store(tmp_path, packaged)
    with pytest.raises(ValueError, match="links"):
        archives.list_members(storage, source["id"])


def test_tar_rejects_special_file(archives, tmp_path):
    entry = tarfile.TarInfo("named-pipe.raw")
    entry.type = tarfile.FIFOTYPE
    storage, source = _store(tmp_path, _tar((entry, b"")))
    with pytest.raises(ValueError, match="special"):
        archives.list_members(storage, source["id"])


def test_encrypted_zip_is_refused_before_any_extraction(archives, tmp_path):
    packaged = bytearray(_zip(("encrypted.raw", DUMP)))
    central = packaged.index(b"PK\x01\x02")
    for flag in (6, central + 8):
        struct.pack_into("<H", packaged, flag, 1)
    storage, source = _store(tmp_path, bytes(packaged))
    with pytest.raises(ValueError, match="Encrypted"):
        archives.list_members(storage, source["id"])
    assert storage.list_sources() == [source]


def test_zip_declared_expansion_is_checked_before_candidate_can_be_chosen(
    archives, tmp_path, monkeypatch
):
    monkeypatch.setattr(archives, "MAX_ARCHIVE_BYTES", 512)
    storage, source = _store(
        tmp_path, _zip(("large.raw", b"\x00" * 1024), compression=zipfile.ZIP_DEFLATED)
    )
    with pytest.raises(ValueError, match="expansion"):
        archives.list_members(storage, source["id"])


def test_bounded_tar_stream_rejects_large_footer(archives, tmp_path, monkeypatch):
    monkeypatch.setattr(archives, "MAX_ARCHIVE_BYTES", 4096)
    storage, source = _store(tmp_path, _tar(("logical.raw", DUMP), compressed=True))
    with pytest.raises(ValueError, match="expansion"):
        archives.list_members(storage, source["id"])


def test_crc_failure_cannot_publish_memory_source(archives, tmp_path):
    packaged = bytearray(_zip(("capture.raw", DUMP)))
    offset = packaged.index(DUMP)
    packaged[offset] ^= 0xFF
    storage, source = _store(tmp_path, bytes(packaged))
    member = archives.list_members(storage, source["id"])["members"][0]
    with pytest.raises(ValueError, match="CRC"):
        archives.import_member(storage, source["id"], member["id"], "linux")
    assert storage.list_sources() == [source]


def test_tar_checks_remaining_entries_after_selected_data_before_publication(archives, tmp_path):
    packaged = _tar(("capture.raw", DUMP), ("../escape.raw", b"other"))
    storage, source = _store(tmp_path, packaged)
    target = archives._member_id(source, "tar", 0, "capture.raw", len(DUMP))

    with pytest.raises(ValueError, match="member path"):
        archives.import_member(storage, source["id"], target, "linux")

    assert storage.list_sources() == [source]


def test_tampered_archive_is_refused_even_when_same_size(archives, tmp_path):
    packaged = _zip(("capture.raw", DUMP))
    storage, source = _store(tmp_path, packaged)
    member = archives.list_members(storage, source["id"])["members"][0]
    path = storage.source_path(source["id"])
    path.chmod(0o600)
    path.write_bytes(_zip(("capture.raw", b"X" * len(DUMP))))

    with pytest.raises(ValueError, match="changed"):
        archives.import_member(storage, source["id"], member["id"], "linux")
    assert storage.list_sources() == [source]


def test_single_gzip_dump_gives_explicit_candidate_and_retains_original(archives, tmp_path):
    packaged = gzip.compress(DUMP)
    storage, source = _store(tmp_path, packaged, "PublicCapture.DMP.GZ")
    listing = archives.list_members(storage, source["id"])
    assert listing["format"] == "gzip"
    (member,) = listing["members"]
    assert (member["name"], member["size"], member["index"]) == ("PublicCapture.DMP", len(DUMP), 0)
    assert storage.list_sources() == [source]

    extracted = archives.import_member(storage, source["id"], member["id"], "windows")
    assert storage.source_path(extracted["id"]).read_bytes() == DUMP
    assert storage.source_path(source["id"]).read_bytes() == packaged
    assert extracted["archive"] == {
        "id": source["id"],
        "sha256": source["sha256"],
        "member": "PublicCapture.DMP",
        "index": 0,
        "format": "gzip",
    }


@pytest.mark.parametrize("problem", ["concatenation", "crc", "length", "truncated"])
def test_single_gzip_rejects_bad_footer_or_more_than_one_member(archives, tmp_path, problem):
    packaged = bytearray(gzip.compress(DUMP))
    if problem == "concatenation":
        packaged.extend(gzip.compress(b"second dump"))
    elif problem == "crc":
        packaged[-8] ^= 0xFF
    elif problem == "length":
        struct.pack_into("<I", packaged, len(packaged) - 4, 1)
    else:
        del packaged[-3:]
    storage, source = _store(tmp_path, bytes(packaged), "capture.bin.gz")
    message = "multiple" if problem == "concatenation" else "Invalid or incomplete"
    with pytest.raises(ValueError, match=message):
        archives.list_members(storage, source["id"])
    assert storage.list_sources() == [source]


def test_single_gzip_charges_actual_stream_length_to_budget(archives, tmp_path, monkeypatch):
    monkeypatch.setattr(archives, "MAX_ARCHIVE_BYTES", 512)
    storage, source = _store(tmp_path, gzip.compress(b"\0" * 1024), "capture.bin.gz")
    with pytest.raises(ValueError, match="expansion"):
        archives.list_members(storage, source["id"])


def test_single_gzip_stops_before_writing_a_block_that_will_not_fit(
    archives, tmp_path, monkeypatch
):
    packaged = gzip.compress(DUMP)
    storage, source = _store(tmp_path, packaged, "capture.raw.gz")
    [member] = archives.list_members(storage, source["id"])["members"]
    monkeypatch.setattr(archives, "BLOCK_BYTES", 8)
    available_blocks = iter((8, 3))
    probes = []

    def available_space(_descriptor):
        available = next(available_blocks)
        probes.append(available)
        return SimpleNamespace(f_bavail=available, f_frsize=1)

    monkeypatch.setattr(os, "fstatvfs", available_space)
    with pytest.raises(ValueError, match="destination lacks space"):
        archives.import_member(storage, source["id"], member["id"], "linux")

    assert probes == [8, 3]
    assert storage.list_sources() == [source]
    assert storage.source_path(source["id"]).read_bytes() == packaged
    assert not list(tmp_path.rglob("*.partial"))


@pytest.mark.parametrize("format", ["zip", "tar", "tar.gz"])
def test_archives_with_a_validated_member_size_check_space_before_the_first_block(
    archives, tmp_path, monkeypatch, format
):
    member_spec = ("capture.raw", DUMP)
    packaged = (
        _zip(member_spec) if format == "zip" else _tar(member_spec, compressed=format == "tar.gz")
    )
    storage, source = _store(tmp_path, packaged)
    [member] = archives.list_members(storage, source["id"])["members"]

    def unneeded_stream(_stream):
        pytest.fail("The member stream was read despite insufficient space for its declared size")

    monkeypatch.setattr(archives, "_blocks", unneeded_stream)
    monkeypatch.setattr(os, "fstatvfs", lambda _: SimpleNamespace(f_bavail=1, f_frsize=1))
    with pytest.raises(ValueError, match="destination lacks space"):
        archives.import_member(storage, source["id"], member["id"], "linux")
    assert storage.list_sources() == [source]


def test_archive_sniff_is_quick_and_independent_from_filename(archives, tmp_path, monkeypatch):
    storage = MemorySources(tmp_path)
    plain = storage.add_source("physical-memory.zip", "linux", [DUMP])
    captures = [gzip.compress(DUMP), _zip(("memory.mem", DUMP)), _tar(("memory.mem", DUMP))]
    compressed = [
        storage.add_source(f"capture-{index}.raw", "linux", [data])
        for index, data in enumerate(captures)
    ]

    def no_full_fingerprint(*_):
        pytest.fail("The archive sniff must not reread the entire capture.")

    monkeypatch.setattr(hashlib, "file_digest", no_full_fingerprint)
    assert not archives.looks_like_archive(storage, plain["id"])
    assert all(archives.looks_like_archive(storage, source["id"]) for source in compressed)
