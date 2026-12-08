"""Pin local regression fixture bytes, without network access or decryption.

A digest checked against a repository declaration tests the local fixture's
identity. It does not authenticate its upstream origin or qualify its parser.
"""

import base64
import gzip
import hashlib
import json
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "tests" / "fixtures"


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def test_browser_manifests_and_original_payload_hashes_match():
    folder = FIXTURES / "browser-artifacts"
    manifest = folder / "SOURCES.json"
    assert manifest.read_bytes() == (ROOT / "config/forensic-browser-qa-fixtures.json").read_bytes()
    records = json.loads(manifest.read_text())
    assert {item["name"] for item in records} == {"UsrClass.dat", "WebCacheV01.dat"}
    assert len(records) == 2
    assert {path.name for path in folder.glob("*.gz")} == {item["name"] + ".gz" for item in records}
    for item in records:
        # The declared SHA is for the original decoded artifact, even when the
        # original upstream file was not compressed. Local storage is gzip.
        with gzip.open(folder / (item["name"] + ".gz"), "rb") as stream:
            assert hashlib.file_digest(stream, "sha256").hexdigest() == item["sha256"], item["name"]


def test_ntfs_fixture_is_pinned_at_its_declared_compressed_level():
    folder = FIXTURES / "disks"
    record = json.loads((folder / "SOURCES.json").read_text())
    assert record["file"] == "ntfs.bin.gz"
    assert digest(folder / record["file"]) == record["sha256"]


@pytest.mark.parametrize(
    "filename,expected",
    [
        ("image.E01", "fbc3da213475f9692be6bf00fb68eb87adaab3195c204f21ea42efc3b2b35097"),
        ("synthetic-fat.E01", "32c533946f392a0e0a531be970c445b5f518e7a3e78230f50a4467d7bb26ddad"),
        ("synthetic-ntfs.E01", "b20744ec9561e2a5b40541dd395ba6bdd86b0a60bb4715d95725acb0871888fa"),
    ],
)
def test_ewf_container_hashes_match_declared_fixtures(filename, expected):
    folder = ROOT / "tests/data/ewf"
    assert digest(folder / filename) == expected
    assert expected in (folder / "PROVENANCE.md").read_text()


def test_encrypted_volume_container_is_pinned_without_decryption():
    folder = FIXTURES / "disks"
    source = folder / "bitlocker-fat.E01"
    expected = "661eddde85efaf62926b3eec56bbf357501fb706b9b634946f9fc6a201bf9e16"
    assert digest(source) == expected
    assert expected in (folder / "BITLOCKER.md").read_text()


def test_encrypted_logical_volume_hash_matches_declaration():
    from dissect.evidence.ewf.ewf import EWF

    source = FIXTURES / "disks/bitlocker-fat.E01"
    expected = "760f93323efefcdbb256668ee49551b51149431866a9d9cd48b940d6855e6b6c"
    checksum, size = hashlib.sha256(), 0
    # EWF decompression only: the payload remains encrypted. No filesystem
    # opening, recovery key, BitLocker unlock, or raw disk materialization.
    with source.open("rb") as handle, EWF(handle).open() as stream:
        while block := stream.read(1024 * 1024):
            checksum.update(block)
            size += len(block)
    assert size == 51032064
    assert checksum.hexdigest() == expected
    assert expected in (source.parent / "BITLOCKER.md").read_text()


@pytest.mark.parametrize(
    "directory,suffix,count",
    [
        ("tle-exports", ".csv", 2),
        ("tle-layouts", ".layout", 4),
    ],
)
def test_standalone_tle_files_are_all_pinned(directory, suffix, count):
    folder = FIXTURES / directory
    records = json.loads((folder / "provenance.json").read_text())["files"]
    names = {item["file"] for item in records}
    assert len(records) == len(names) == count
    assert names == {path.name for path in folder.glob("*" + suffix)}
    for item in records:
        assert digest(folder / item["file"]) == item["sha256"], item["file"]


def test_layout_archive_has_exact_declared_members_and_matches_standalones():
    folder = FIXTURES / "tle-layouts"
    manifest = json.loads((folder / "upstream-layouts.json").read_text())["files"]
    declared = {item["file"]: item["sha256"] for item in manifest}
    assert len(manifest) == len(declared) == 190
    standalone = json.loads((folder / "provenance.json").read_text())["files"]
    with zipfile.ZipFile(folder / "upstream-layouts.zip") as archive:
        names = archive.namelist()
        # A duplicated filename, missing declaration or extra member fails.
        assert len(names) == len(set(names)) == len(declared)
        assert set(names) == set(declared)
        for name, expected in declared.items():
            assert hashlib.sha256(archive.read(name)).hexdigest() == expected, name
        for entry in standalone:
            assert (folder / entry["file"]).read_bytes() == archive.read(entry["upstream_file"])


def test_small_legacy_workbook_binary_is_pinned_to_audited_local_fixture():
    body = json.loads((FIXTURES / "legacy-workbook.json").read_text())
    payload = base64.b64decode(body["base64"], validate=True)
    # Audited local baseline; not a separately authenticated upstream digest.
    assert len(payload) == 5632
    assert hashlib.sha256(payload).hexdigest() == (
        "5ad2c17c1cb02ba6e757fcf0a3f0172238bb930b58f8bcb884a4641c256c47a4"
    )


def test_rar_fixture_container_bytes_are_pinned_without_opening_archives():
    # Pin the observed local baseline only; the upstream README contains no
    # SHA declarations. These are raw file hashes, not decrypted member hashes.
    expected = {
        "rar3-comment-hpsw.rar": "29c61403d1e7cec0b15eb7e33cfa217cebd56bf1a4a78a2642715eca474350b2",
        "rar3-comment-psw.rar": "ffb9b41571ac4d56ebf9a5ce5323740ea6150d66823b66abf7566f8dd2639803",
        "rar5-hpsw.rar": "9aff93dfd85b1e44daeef233105831999a2076299997b7790e1cf1fd557a4457",
        "rar5-psw.rar": "b6840e95152a1c3b5acd736dc34f988509866f04158b67da1b5a29e166a31355",
    }
    assert {path.name: digest(path) for path in (FIXTURES / "rar").glob("*.rar")} == expected
