"""Additional real external archive formats and volume/credential combinations."""

import os
import struct
import subprocess
import zipfile
from pathlib import Path

import pytest

from fireblade.core import archives, external_archives
from fireblade.core.protected_zip import ArchiveCredentialSkipped, ImportPasswords
from tests.core.test_import_audit_archives import (
    CSV,
    OTHER,
    PASSWORD,
    digest,
    extract_exact,
)

FIXTURES = Path(__file__).parents[1] / "fixtures" / "import-audit-archives"
CONTENTS = {"alpha.csv": CSV, "nested/B sample.csv": OTHER, "empty.txt": b""}


def require(kind):
    if os.name != "posix" or not external_archives.available(kind):
        pytest.skip(f"{kind} Host decoder is not installed")


@pytest.mark.parametrize("renamed", [True, False])
@pytest.mark.parametrize("extension", ["arj", "xar"])
def test_external_real_ordinary_arj_and_xar_multimember(tmp_path, extension, renamed):
    require(extension)
    original = FIXTURES / f"synthetic.{extension}"
    source = tmp_path / ("capture.payload" if renamed else original.name)
    source.write_bytes(original.read_bytes())
    extract_exact(source, tmp_path / "out", CONTENTS, kind=extension)


@pytest.mark.parametrize("method", [1, 2, 3])
def test_external_cab_store_mszip_lzx(tmp_path, method):
    require("cab")
    original = FIXTURES / f"test_read_format_cab_{method}.cab"
    source = tmp_path / "capture.payload"
    source.write_bytes(original.read_bytes())
    expected = {
        "empty": b"",
        "dir1/file1": b" " * 26 + b"file 1 contents\n" + b"hello\n" * 3,
        "dir2/file2": b" " * 26 + b"file 2 contents\n" + b"hello\n" * 6,
    }
    if method != 1:
        expected["zero"] = b"\0" * 33000
    extract_exact(source, tmp_path / "out", expected, kind="cab")


@pytest.mark.parametrize("encoding", ["gzip", "bzip2"])
def test_external_rpm_all_layers_and_member_paths(tmp_path, encoding):
    require("rpm")
    source = FIXTURES / f"test_read_format_cpio_svr4_{encoding}_rpm.rpm"
    before = digest(source)
    destination = tmp_path / "outer"
    assert archives.archive_kind(source) == "rpm"
    files, problems = archives.extract(source, destination)
    assert len(files) == 1 and not problems
    # The package reader must expose the actual compressed payload; only our
    # own recursive reader then opens its CPIO. No decoder guesses a size.
    assert archives.archive_kind(files[0]) == encoding
    files, problems = archives.extract(files[0], tmp_path / "comp")
    assert len(files) == 1 and not problems
    expected = {f"etc/file{i}": b"hello\n" for i in (1, 2, 3)}
    extract_exact(files[0], tmp_path / "cpio", expected, kind="cpio")
    assert digest(source) == before


def make_lzh(source, entries):
    # A conforming level-0 LHA archive with stored regular files.
    def crc16(data):
        crc = 0
        for byte in data:
            crc ^= byte
            for _ in range(8):
                crc = (crc >> 1) ^ (0xA001 if crc & 1 else 0)
        return crc

    blocks = []
    for name, data in entries.items():
        encoded = name.replace("/", "\\").encode("ascii")
        header = (
            b"-lh0-"
            + struct.pack("<III", len(data), len(data), 0x58210000)
            + bytes([0x20, 0, len(encoded)])
            + encoded
            + struct.pack("<H", crc16(data))
        )
        blocks.append(bytes((len(header), sum(header) & 255)) + header + data)
    source.write_bytes(b"".join(blocks) + b"\0")


@pytest.mark.parametrize("suffix", [".lzh", ".lha", ".payload"])
def test_external_lzh_stored_and_content_signature(tmp_path, suffix):
    require("lzh")
    source = tmp_path / ("capture" + suffix)
    make_lzh(source, CONTENTS)
    extract_exact(source, tmp_path / "out", CONTENTS, kind="lzh")


@pytest.mark.parametrize("kind", ["newc", "crc"])
def test_external_cpio_newc_and_crc(tmp_path, kind):
    require("cpio")
    magic = b"070702" if kind == "crc" else b"070701"

    def entry(name, data, number, *, trailer=False):
        raw = name.encode() + b"\0"
        fields = (
            number,
            0 if trailer else 0o100644,
            1,
            1,
            1,
            1700000000,
            len(data),
            0,
            0,
            0,
            0,
            len(raw),
            sum(data) if kind == "crc" else 0,
        )
        header = magic + b"".join(f"{value:08x}".encode() for value in fields)
        item = header + raw
        item += b"\0" * (-len(item) % 4)
        item += data
        item += b"\0" * (-len(item) % 4)
        return item

    source = tmp_path / "archive.payload"
    source.write_bytes(
        b"".join(entry(name, data, n) for n, (name, data) in enumerate(CONTENTS.items(), 1))
        + entry("TRAILER!!!", b"", 0, trailer=True)
    )
    extract_exact(source, tmp_path / "out", CONTENTS, kind="cpio")


@pytest.mark.parametrize("suffix", [".ar", ".deb", ".udeb", ".payload"])
def test_external_ar_svr4_regular_members(tmp_path, suffix):
    require("ar")
    contents = {"alpha.csv": CSV, "other.csv": OTHER, "empty.txt": b""}
    blocks = [b"!<arch>\n"]
    for name, data in contents.items():
        blocks.append(
            (name + "/").encode().ljust(16)
            + b"1700000000".ljust(12)
            + b"1".ljust(6)
            + b"1".ljust(6)
            + b"100644".ljust(8)
            + str(len(data)).encode().ljust(10)
            + b"`\n"
            + data
            + (b"\n" if len(data) % 2 else b"")
        )
    source = tmp_path / ("capture" + suffix)
    source.write_bytes(b"".join(blocks))
    extract_exact(source, tmp_path / "out", contents, kind="ar")


@pytest.mark.parametrize("method", ["ZipCrypto", "AES128", "AES192", "AES256"])
def test_external_writer_encrypted_zip_and_import_password_reuse(tmp_path, method):
    require("7zip")
    (tmp_path / "sample.csv").write_bytes(CSV)
    (tmp_path / "other.csv").write_bytes(OTHER)
    source = tmp_path / "fixture.zip"
    subprocess.run(
        [
            external_archives.tool("7zz"),
            "a",
            "-tzip",
            "-mem=" + method,
            "-p" + PASSWORD.decode(),
            "-mmt=1",
            str(source),
            "sample.csv",
            "other.csv",
        ],
        cwd=tmp_path,
        capture_output=True,
        check=True,
        timeout=30,
    )
    answers = iter((b"incorrect-audit-pass", PASSWORD))
    prompts = []

    def ask(label, retry):
        prompts.append(retry)
        return next(answers)

    extract_exact(
        source,
        tmp_path / "out",
        {"sample.csv": CSV, "other.csv": OTHER},
        kind="zip",
        request_password=ask,
    )
    assert prompts == [False, True]


@pytest.mark.parametrize("extension", ["7z", "zip"])
def test_encrypted_split_archive_select_last_volume_and_hash_all(tmp_path, extension):
    require("7zip")
    inputs = tmp_path / "input"
    inputs.mkdir()
    for name, data in CONTENTS.items():
        path = inputs / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    volumes = tmp_path / "volumes"
    volumes.mkdir()
    target = volumes / f"capture.{extension}"
    subprocess.run(
        [
            external_archives.tool("7zz"),
            "a",
            "-t" + extension,
            "-v128b",
            "-mmt=1",
            "-p" + PASSWORD.decode(),
            "-mhe=on" if extension == "7z" else "-mem=AES256",
            str(target),
            *CONTENTS,
        ],
        cwd=inputs,
        capture_output=True,
        check=True,
        timeout=30,
    )
    parts = tuple(sorted(volumes.iterdir()))
    assert len(parts) > 2 and external_archives.volume_paths(parts[-1]) == parts
    hashes = {part: digest(part) for part in parts}
    ctimes = {part: part.stat().st_ctime_ns for part in parts}
    seen = []

    def ask(label, retry):
        assert not retry
        seen.append(label)
        return PASSWORD

    extract_exact(parts[-1], tmp_path / "out", CONTENTS, kind="7zip", request_password=ask)
    assert len(seen) == 1
    assert {part: digest(part) for part in parts} == hashes
    assert {part: part.stat().st_ctime_ns for part in parts} == ctimes


def test_skipping_one_protected_archive_keeps_other_input_readable(tmp_path):
    require("7zip")
    (tmp_path / "sample.csv").write_bytes(CSV)
    protected = tmp_path / "protected.zip"
    subprocess.run(
        [
            external_archives.tool("7zz"),
            "a",
            "-tzip",
            "-mem=AES256",
            "-p" + PASSWORD.decode(),
            str(protected),
            "sample.csv",
        ],
        cwd=tmp_path,
        capture_output=True,
        check=True,
        timeout=30,
    )
    normal = tmp_path / "normal.zip"
    with zipfile.ZipFile(normal, "w") as archive:
        archive.writestr("other.csv", OTHER)
    hashes = {p: digest(p) for p in (protected, normal)}
    prompts = []

    def skip(label, retry):
        prompts.append(label)
        raise ArchiveCredentialSkipped()

    passwords = ImportPasswords(skip)
    try:
        files, problems = archives.extract(
            protected, tmp_path / "skipped", request_password=passwords
        )
        assert not files and any("skipped" in problem for problem in problems)
        extract_exact(
            normal,
            tmp_path / "out",
            {"other.csv": OTHER},
            kind="zip",
            request_password=passwords,
        )
        assert prompts == ["protected.zip"]
        assert {p: digest(p) for p in hashes} == hashes
    finally:
        passwords.clear()


@pytest.mark.parametrize("encoding", ["gzip", "bzip2", "xz", "lzma", "zstd", "lz4", "tar", "tgz"])
def test_numbered_raw_split_assembly_keeps_actual_inner_file(tmp_path, encoding):
    import bz2
    import gzip
    import lzma

    import lz4.frame
    import zstandard

    from tests.core.test_import_audit_archives import tar_blob

    require("7zip")
    compression = {
        "gzip": (".csv.gz", gzip.compress),
        "bzip2": (".csv.bz2", bz2.compress),
        "xz": (".csv.xz", lzma.compress),
        "lzma": (".csv.lzma", lambda data: lzma.compress(data, format=lzma.FORMAT_ALONE)),
        "zstd": (".csv.zst", zstandard.ZstdCompressor().compress),
        "lz4": (".csv.lz4", lz4.frame.compress),
        "tar": (".tar", lambda data: tar_blob({"sample.csv": data})),
        "tgz": (".tgz", lambda data: gzip.compress(tar_blob({"sample.csv": data}))),
    }
    suffix, writer = compression[encoding]
    blob = writer(CSV)
    first, second = (
        tmp_path / ("capture" + suffix + ".001"),
        tmp_path / ("capture" + suffix + ".002"),
    )
    first.write_bytes(blob[: len(blob) // 2])
    second.write_bytes(blob[len(blob) // 2 :])
    before = {part: digest(part) for part in (first, second)}
    combined = tmp_path / "assembly"
    extract_exact(
        second,
        combined,
        {"capture" + suffix: blob},
        kind="7zip",
    )
    assert {part: digest(part) for part in before} == before
    inner_kind = "tar" if encoding in ("tar", "tgz") else encoding
    inner_name = "sample.csv" if inner_kind == "tar" else "capture.csv"
    extract_exact(
        combined / ("capture" + suffix), tmp_path / "out", {inner_name: CSV}, kind=inner_kind
    )


@pytest.mark.parametrize("selected", [1, 3])
def test_number_gap_in_raw_split_not_silently_complete(tmp_path, selected):
    import gzip

    require("7zip")
    parts = {}
    # Two complete frames from an ordinary concatenated GZIP split during
    # transfer; volume two is missing but volumes one and three remain.
    for number, data in [(1, CSV), (3, OTHER)]:
        part = tmp_path / f"capture.csv.gz.{number:03}"
        part.write_bytes(gzip.compress(data))
        parts[number] = part
    before = {part: digest(part) for part in parts.values()}
    destination = tmp_path / "out"
    with pytest.raises(ValueError, match="volume"):
        archives.extract(parts[selected], destination)
    assert not list(destination.rglob("*"))
    assert {part: digest(part) for part in before} == before


def test_selecting_nonprimary_without_first_volume_is_partial(tmp_path):
    import gzip

    require("7zip")
    later = tmp_path / "capture.csv.gz.002"
    later.write_bytes(gzip.compress(OTHER))
    before = digest(later)
    destination = tmp_path / "out"
    with pytest.raises(ValueError, match="volume"):
        archives.extract(later, destination)
    assert not list(destination.rglob("*"))
    assert digest(later) == before


@pytest.mark.parametrize("method,code", [("Deflate64", 9), ("PPMd", 98)])
@pytest.mark.parametrize("encryption", [None, "ZipCrypto", "AES256"])
def test_zip_less_common_codec_uses_verified_external_member_reader(
    tmp_path, method, code, encryption
):
    require("7zip")
    data = b"Asset,Count\n" + b"".join(f"fixture-{i},{i}\n".encode() for i in range(100))
    (tmp_path / "table.csv").write_bytes(data)
    source = tmp_path / "capture.zip"
    args = [
        external_archives.tool("7zz"),
        "a",
        "-tzip",
        f"-mm={method}",
        "-mmt=1",
        str(source),
        "table.csv",
    ]
    if encryption:
        args[3:3] = ["-p" + PASSWORD.decode(), "-mem=" + encryption]
    subprocess.run(args, cwd=tmp_path, check=True, capture_output=True, timeout=30)
    with zipfile.ZipFile(source, "a") as archive:
        # Independent native member beside the external-codec member must
        # remain readable via either ordinary or encrypted archive.
        info = archive.getinfo("table.csv")
        if encryption == "AES256":
            assert info.compress_type == 99
            assert any(
                kind == 0x9901 and struct.unpack_from("<H", field, 5)[0] == code
                for kind, field in archives._extra_fields(info.extra)
            )
        else:
            assert info.compress_type == code
        archive.writestr("other.csv", OTHER)
    answers = iter((b"incorrect-fixture", PASSWORD))
    seen = []

    def ask(label, retry):
        seen.append(retry)
        return next(answers)

    renamed = tmp_path / "capture.payload"
    source.rename(renamed)
    extract_exact(
        renamed,
        tmp_path / "out",
        {"table.csv": data, "other.csv": OTHER},
        kind="zip",
        request_password=ask if encryption else None,
    )
    assert seen == ([False, True] if encryption else [])


def test_nested_split_archive_library_import_exact_receipts_and_rows(tmp_path):
    require("7zip")
    from fireblade.web.service import Library

    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / "table.csv").write_bytes(CSV)
    parts = tmp_path / "parts"
    parts.mkdir()
    subprocess.run(
        [
            external_archives.tool("7zz"),
            "a",
            "-t7z",
            "-v64b",
            "-mmt=1",
            "-p" + PASSWORD.decode(),
            "-mhe=on",
            str(parts / "capture.7z"),
            "table.csv",
        ],
        cwd=plain,
        check=True,
        capture_output=True,
        timeout=30,
    )
    expected_hashes = {p.name: digest(p) for p in sorted(parts.iterdir())}
    source = tmp_path / "outer.zip"
    with zipfile.ZipFile(source, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for part in sorted(parts.iterdir()):
            archive.write(part, "nested/" + part.name)
        archive.writestr("outer.csv", OTHER)
    before = digest(source)
    library = Library(tmp_path / "cases")
    try:
        identifier = library.create_case("Nested volume fixture")["id"]
        requests = []

        def ask(label, retry):
            assert not retry
            requests.append(label)
            return PASSWORD

        def remember(collection):
            collection.request_archive_password = ImportPasswords(ask)

        outcome = library.import_source(
            identifier, source, on_collection=remember, organization="files"
        )
        assert outcome["status"] == "complete" and outcome["analyses"] == 2
        receipts = library.collection_files(identifier)["files"]
        assert sum(entry["status"] == "companion" for entry in receipts) == len(expected_hashes) - 1
        assert len(requests) == 1
        for name, expected in expected_hashes.items():
            receipt = next(entry for entry in receipts if entry["name"].endswith(name))
            assert receipt["sha256"] == expected
        analyses = library.case(identifier)["analyses"]
        rows = {
            item["label"]: library.rows(identifier, item["index"], limit=10)["rows"]
            for item in analyses
        }
        assert rows == {
            "outer.csv": [[1, "East", "3"]],
            "table.csv": [[1, "North", "1"], [2, "South", "2"]],
        }
        assert digest(source) == before
    finally:
        library.close()


@pytest.mark.parametrize("suffix", [".deb", ".udeb", ".payload"])
def test_actual_debian_package_control_and_data_recursion(tmp_path, suffix):
    require("ar")
    source = tmp_path / ("capture" + suffix)
    source.write_bytes((FIXTURES / "synthetic.deb").read_bytes())
    before = digest(source)
    assert archives.archive_kind(source) == "ar"
    files, problems = archives.extract(source, tmp_path / "outer")
    # 7-Zip's Ar handler recognizes the debian-binary format marker as
    # package metadata; the two actual documented payloads remain distinct.
    assert not problems
    assert {file.name for file in files} == {"control.tar.xz", "data.tar.xz"}
    control = (
        b"Package: archive-audit-fixture\n"
        b"Version: 1.0-1\n"
        b"Section: misc\n"
        b"Priority: optional\n"
        b"Architecture: all\n"
        b"Maintainer: Synthetic Fixture <fixture@example.invalid>\n"
        b"Description: Ordinary archive import qualification sample\n"
    )
    extract_exact(
        next(file for file in files if file.name == "control.tar.xz"),
        tmp_path / "control",
        {"control": control},
        kind="tar",
    )
    extract_exact(
        next(file for file in files if file.name == "data.tar.xz"),
        tmp_path / "data",
        {"usr/share/audit/table.csv": CSV},
        kind="tar",
    )
    assert digest(source) == before
