"""Import qualification on ordinary, independently generated archive evidence."""

import bz2
import gzip
import hashlib
import io
import lzma
import struct
import subprocess
import tarfile
import zipfile

import lz4.block
import lz4.frame
import pytest
import zstandard

from fireblade.core import archives, external_archives
from fireblade.core.errors import OperationCancelled
from fireblade.core.protected_zip import ImportPasswords

CSV = b"Asset,Count\nNorth,1\nSouth,2\n"
OTHER = b"Asset,Count\nEast,3\n"
PASSWORD = b"audit-qualification-only"
EMPTY = b""
EXPECTED = {"Folder/é sample.csv": CSV, "empty.txt": EMPTY}
STREAMS = (
    ("gz", "gzip", gzip.compress),
    ("bz2", "bzip2", bz2.compress),
    ("xz", "xz", lzma.compress),
    ("lzma", "lzma", lambda blob: lzma.compress(blob, format=lzma.FORMAT_ALONE)),
    ("zst", "zstd", lambda blob: zstandard.ZstdCompressor(write_checksum=True).compress(blob)),
    ("lz4", "lz4", lambda blob: lz4.frame.compress(blob, content_checksum=True)),
)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_members(files, destination):
    return {path.relative_to(destination).as_posix(): path.read_bytes() for path in files}


def tar_blob(contents=EXPECTED, *, format=tarfile.PAX_FORMAT):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=format) as archive:
        for name, data in contents.items():
            item = tarfile.TarInfo(name)
            item.mtime = 1700000000
            item.size = len(data)
            archive.addfile(item, io.BytesIO(data))
    return buffer.getvalue()


def extract_exact(source, destination, expected, *, kind, request_password=None):
    before = digest(source)
    assert archives.archive_kind(source) == kind
    files, problems = archives.extract(source, destination, request_password=request_password)
    assert not problems
    assert read_members(files, destination) == expected
    assert len(files) == len(expected)
    assert digest(source) == before


@pytest.mark.parametrize(
    "method",
    [
        zipfile.ZIP_STORED,
        zipfile.ZIP_DEFLATED,
        zipfile.ZIP_BZIP2,
        zipfile.ZIP_LZMA,
    ],
)
def test_zip_compression_methods_renamed_multimember(tmp_path, method):
    source = tmp_path / "capture.payload"
    with zipfile.ZipFile(source, "w", compression=method) as archive:
        archive.writestr("Folder/", b"")
        for name, data in EXPECTED.items():
            archive.writestr(name, data)
    extract_exact(source, tmp_path / "out", EXPECTED, kind="zip")


def test_renamed_zip_distinguishes_mozilla_json_blocks_and_regular_lz4_frames(tmp_path):
    from fireblade.core.collection import Collection, ToolPack

    source = tmp_path / "evidence"
    raw = b'[{"id":1},{"id":2}]'
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr("browser.lz4", b"mozLz40\0" + lz4.block.compress(raw))
        archive.writestr("plain.csv.lz4", lz4.frame.compress(CSV))
    assert archives.archive_kind(source) == "zip"
    case = Collection(source, tmp_path / "case", ToolPack(tmp_path / "tools"))
    case.read_everything = True
    result = case.parse()
    members = {e["label"].rsplit("!/", 1)[-1]: e for e in result["files"] if e.get("container")}
    assert members["browser.lz4"]["status"] == "complete"
    assert members["browser.lz4"]["reader_settings"]["kind"] == "mozlz4"
    assert members["plain.csv.lz4"]["kind"] == "archive"
    assert members["plain.csv"]["status"] == "complete"
    assert sorted(d["source"]["rows"] for d in result["documents"]) == [2, 2]


@pytest.mark.parametrize("format", [tarfile.USTAR_FORMAT, tarfile.GNU_FORMAT, tarfile.PAX_FORMAT])
def test_tar_encoding_multimember(tmp_path, format):
    source = tmp_path / "capture.payload"
    source.write_bytes(tar_blob(format=format))
    extract_exact(source, tmp_path / "out", EXPECTED, kind="tar")


@pytest.mark.parametrize("suffix", ["zip", "tar"])
def test_empty_archive_has_no_regular_members(tmp_path, suffix):
    source = tmp_path / f"empty.{suffix}"
    if suffix == "zip":
        with zipfile.ZipFile(source, "w"):
            pass
    else:
        source.write_bytes(tar_blob({}))
    extract_exact(source, tmp_path / "out", {}, kind=suffix)


@pytest.mark.parametrize("compression", ["tar", "gzip"])
def test_incomplete_tar_second_end_record_retains_recovered_members(tmp_path, compression):
    # A normally created archive, with transport cut off just after its first
    # EOF record. The regular member remains valid; the TAR itself is partial.
    original = tar_blob({"sample.csv": CSV})
    with tarfile.open(fileobj=io.BytesIO(original)) as reader:
        member = reader.getmember("sample.csv")
        end = member.offset_data + ((member.size + 511) // 512) * 512
    truncated = original[: end + 512]
    source = tmp_path / ("capture.tar.gz" if compression == "gzip" else "capture.tar")
    source.write_bytes(gzip.compress(truncated) if compression == "gzip" else truncated)
    before = digest(source)
    destination = tmp_path / "out"
    files, problems = archives.extract(source, destination)
    assert read_members(files, destination) == {"sample.csv": CSV}
    assert problems, "An incomplete TAR is not an integrity-verified archive"
    assert digest(source) == before


@pytest.mark.parametrize("corrupt_footer", [False, True])
def test_gzip_tar_batches_reads_and_retains_members_before_footer_error(
    tmp_path, monkeypatch, corrupt_footer
):
    expected = {"sample.csv": CSV * 16000, "other.csv": OTHER}
    compressed = bytearray(gzip.compress(tar_blob(expected)))
    if corrupt_footer:
        compressed[-8] ^= 1
    source = tmp_path / "capture.tar.gz"
    source.write_bytes(compressed)
    reads = []
    read1 = gzip.GzipFile.read1

    def observe(payload, size):
        reads.append(size)
        return read1(payload, size)

    monkeypatch.setattr(gzip.GzipFile, "read1", observe)
    destination = tmp_path / "out"
    files, problems = archives.extract(source, destination)
    assert read_members(files, destination) == expected
    assert bool(problems) == corrupt_footer
    assert source.read_bytes() == compressed
    assert any(size >= 128 * 1024 for size in reads)


def test_gzip_tar_recovers_first_member_with_little_traversal_budget_left(tmp_path):
    source = tmp_path / "capture.tar.gz"
    source.write_bytes(gzip.compress(tar_blob({"sample.csv": CSV, "image.bin": b"x" * 2**21})))
    before = digest(source)
    budget = archives.ExtractionBudget(tar_bytes=archives.MAX_BYTES - 64 * 1024)
    destination = tmp_path / "out"

    files, problems = archives.extract(source, destination, budget=budget)

    assert read_members(files, destination) == {"sample.csv": CSV}
    assert sorted(path.name for path in destination.iterdir()) == ["sample.csv"]
    assert any("Archive traversal limit reached" in problem for problem in problems)
    assert digest(source) == before


@pytest.mark.parametrize("extension,kind,compress", STREAMS)
def test_stream_concat_and_renamed_signature(tmp_path, extension, kind, compress):
    source = tmp_path / "table.payload"
    source.write_bytes(compress(CSV) + compress(OTHER))
    extract_exact(source, tmp_path / "out", {"table.payload.decompressed": CSV + OTHER}, kind=kind)


@pytest.mark.parametrize("extension,kind,compress", STREAMS)
def test_valid_empty_stream(tmp_path, extension, kind, compress):
    source = tmp_path / f"table.csv.{extension}"
    source.write_bytes(compress(b""))
    extract_exact(source, tmp_path / "out", {"table.csv": b""}, kind=kind)


@pytest.mark.parametrize("extension,kind,compress", STREAMS)
def test_truncated_renamed_stream_remains_a_reader_candidate(tmp_path, extension, kind, compress):
    source = tmp_path / "table.payload"
    source.write_bytes(compress(CSV)[:-2])
    before = digest(source)
    assert archives.archive_kind(source) == kind
    destination = tmp_path / "out"
    files, problems = archives.extract(source, destination)
    assert not files and problems
    assert not list(destination.iterdir())
    assert digest(source) == before


@pytest.mark.parametrize("extension,kind,compress", STREAMS)
def test_compression_not_tar_despite_filename(tmp_path, extension, kind, compress):
    source = tmp_path / f"capture.tar.{extension}"
    source.write_bytes(compress(CSV))
    before = digest(source)
    assert archives.archive_kind(source) == kind
    files, problems = archives.extract(source, tmp_path / "out")
    assert not problems and len(files) == 1 and files[0].read_bytes() == CSV
    assert digest(source) == before


@pytest.mark.parametrize("extension,kind,compress", STREAMS)
def test_compressed_tar_recursion_exact(tmp_path, extension, kind, compress):
    source = tmp_path / f"capture.tar.{extension}"
    source.write_bytes(compress(tar_blob()))
    before = digest(source)
    destination = tmp_path / "out"
    files, problems = archives.extract(source, destination)
    assert not problems
    if archives.archive_kind(source) != "tar":
        assert len(files) == 1 and archives.archive_kind(files[0]) == "tar"
        destination = tmp_path / "inner"
        files, problems = archives.extract(files[0], destination)
    assert not problems
    assert read_members(files, destination) == EXPECTED
    assert digest(source) == before


@pytest.mark.parametrize("extension,kind,compress", STREAMS)
def test_empty_physical_file_is_not_valid_compression(tmp_path, extension, kind, compress):
    source = tmp_path / f"empty.csv.{extension}"
    source.touch()
    destination = tmp_path / "out"
    files, problems = archives.extract(source, destination)
    assert not files and problems
    assert not list(destination.iterdir())
    assert source.read_bytes() == b""


@pytest.mark.parametrize(
    "kind,compress",
    [
        ("zstd", zstandard.ZstdCompressor().compress),
        ("lz4", lz4.frame.compress),
    ],
)
def test_skippable_metadata_frame_precedes_regular_frame(tmp_path, kind, compress):
    # Both formats allow ordinary skip frames interspersed with their normal
    # frames (metadata that a decoder may ignore). The following frame identifies it.
    source = tmp_path / "capture.payload"
    metadata = b"capture metadata"
    source.write_bytes(struct.pack("<II", 0x184D2A50, len(metadata)) + metadata + compress(CSV))
    extract_exact(source, tmp_path / "out", {"capture.payload.decompressed": CSV}, kind=kind)


@pytest.mark.parametrize("kind", ["zip", "tar", "gzip"])
def test_cancelled_archive_copy_keeps_original(tmp_path, kind):
    source = tmp_path / "data.payload"
    if kind == "zip":
        with zipfile.ZipFile(source, "w") as archive:
            archive.writestr("a.csv", CSV)
    elif kind == "tar":
        source.write_bytes(tar_blob({"a.csv": CSV}))
    else:
        source.write_bytes(gzip.compress(CSV))
    before = digest(source)

    def cancelled():
        raise OperationCancelled()

    destination = tmp_path / "out"
    with pytest.raises(OperationCancelled):
        archives.extract(source, destination, check=cancelled)
    assert digest(source) == before
    assert not any(path.is_file() for path in destination.rglob("*"))


def make_openssl(source, data, profile):
    if not external_archives.available("openssl"):
        pytest.skip("OpenSSL is unavailable")
    plain = source.with_suffix(".original")
    plain.write_bytes(data)
    cipher, kdf = profile.split("-")
    args = [
        external_archives.tool("openssl"),
        "enc",
        f"-aes-{cipher.removeprefix('aes')}-cbc",
        "-salt",
        "-pass",
        "stdin",
        "-in",
        str(plain),
        "-out",
        str(source),
    ]
    args += ["-pbkdf2", "-md", "sha256"] if kdf == "pbkdf2" else ["-md", kdf]
    subprocess.run(args, input=PASSWORD + b"\n", check=True, capture_output=True, timeout=30)


@pytest.mark.parametrize(
    "profile", [profile for profile, _label in external_archives.OPENSSL_PROFILES]
)
def test_openssl_profiles_exact_and_explicit_after_verified_credential(tmp_path, profile):
    import pyzipper

    known = tmp_path / "prior.zip"
    with pyzipper.AESZipFile(known, "w", encryption=pyzipper.WZ_AES) as archive:
        archive.setpassword(PASSWORD)
        archive.writestr("sample.csv", CSV)
    source = tmp_path / "sample.csv.enc"
    make_openssl(source, OTHER, profile)
    before = digest(source)
    prompts = []

    def ask(label, retry, profiles=None):
        assert not retry
        prompts.append((label, profiles is not None))
        return (PASSWORD, profile) if profiles else PASSWORD

    passwords = ImportPasswords(ask)
    try:
        extract_exact(
            known, tmp_path / "known", {"sample.csv": CSV}, kind="zip", request_password=passwords
        )
        files, problems = archives.extract(source, tmp_path / "out", request_password=passwords)
        assert read_members(files, tmp_path / "out") == {"sample.csv": OTHER}
        assert len(problems) == 1 and isinstance(problems[0], archives.ArchiveCaution)
        assert prompts == [("prior.zip", False), ("sample.csv.enc", True)]
        assert digest(source) == before
    finally:
        passwords.clear()


@pytest.mark.parametrize("suffix", [".xlsx", ".docx", ".apk", ".whl"])
def test_ordinary_zip_with_document_suffix_is_still_archive(tmp_path, suffix):
    source = tmp_path / ("capture" + suffix)
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr("sample.csv", CSV)
    extract_exact(source, tmp_path / "out", {"sample.csv": CSV}, kind="zip")


@pytest.mark.parametrize("suffix", [".xlsx", ".apk"])
def test_nonzip_archive_signature_overrides_document_suffix(tmp_path, suffix):
    source = tmp_path / ("capture" + suffix)
    source.write_bytes(gzip.compress(CSV))
    extract_exact(
        source, tmp_path / "out", {"capture" + suffix + ".decompressed": CSV}, kind="gzip"
    )


def test_actual_ooxml_documents_stay_with_their_own_reader(tmp_path):
    import openpyxl
    from docx import Document

    workbook = tmp_path / "workbook.xlsx"
    book = openpyxl.Workbook()
    book.active.append(["Asset", "Count"])
    book.active.append(["North", 1])
    book.save(workbook)
    book.close()
    document = tmp_path / "report.docx"
    doc = Document()
    doc.add_paragraph("Synthetic qualification document.")
    doc.save(document)

    before = {path: digest(path) for path in (workbook, document)}
    assert archives.archive_kind(workbook) is None
    assert archives.archive_kind(document) is None
    assert not archives.is_archive(workbook) and not archives.is_archive(document)
    assert {path: digest(path) for path in before} == before


@pytest.mark.parametrize(
    "suffix,compress",
    [
        (".tbz", bz2.compress),
        (".tar.zst", zstandard.ZstdCompressor().compress),
        (".tar.zstd", zstandard.ZstdCompressor().compress),
        (".tzst", zstandard.ZstdCompressor().compress),
        (".tar.lz4", lz4.frame.compress),
    ],
)
def test_compressed_tar_aliases_confirm_actual_tar(tmp_path, suffix, compress):
    source = tmp_path / ("capture" + suffix)
    source.write_bytes(compress(tar_blob()))
    assert archives.named_archive_kind(source) == "tar"
    assert archives.is_archive(source)
    extract_exact(source, tmp_path / "out", EXPECTED, kind="tar")


def test_archive_read_failure_is_not_empty_success(tmp_path, monkeypatch):
    from pathlib import Path

    source = tmp_path / "capture.csv.gz"
    source.write_bytes(gzip.compress(CSV))
    before = digest(source)
    original_open = Path.open

    def failed_read(path, *args, **kwargs):
        if path == source:
            raise PermissionError("Synthetic read failure")
        return original_open(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", failed_read)
        assert archives.archive_kind(source) == "gzip"  # named damaged candidate retained
        files, problems = archives.extract(source, tmp_path / "out")
        assert not files and any("Synthetic read failure" in issue for issue in problems)
    assert digest(source) == before


@pytest.mark.parametrize("format", [tarfile.GNU_FORMAT, tarfile.PAX_FORMAT])
def test_tar_extended_long_name_member_exact(tmp_path, format):
    name = "nested/" + "long-segment-" * 11 + "sample.csv"
    source = tmp_path / "longname.tar"
    source.write_bytes(tar_blob({name: CSV}, format=format))
    extract_exact(source, tmp_path / "out", {name: CSV}, kind="tar")


def test_standard_zip64_index_with_small_fixture(tmp_path, monkeypatch):
    source = tmp_path / "capture.zip"
    # Exercise the ordinary writer's ZIP64 path without allocating gigabytes.
    with monkeypatch.context() as patch:
        patch.setattr(zipfile, "ZIP64_LIMIT", 1)
        with zipfile.ZipFile(source, "w", allowZip64=True) as archive:
            archive.writestr("sample.csv", CSV)
    assert b"PK\x06\x06" in source.read_bytes()
    with zipfile.ZipFile(source) as independent:
        assert independent.testzip() is None
    extract_exact(source, tmp_path / "out", {"sample.csv": CSV}, kind="zip")


def _zip64_with_trailer(monkeypatch, trailer):
    import struct

    stream = io.BytesIO()
    with monkeypatch.context() as patch:
        patch.setattr(zipfile, "ZIP64_LIMIT", 1)
        with zipfile.ZipFile(stream, "w") as archive:
            archive.writestr("sample.csv", CSV)
            archive.writestr("empty", b"")
    data = bytearray(stream.getvalue())
    end = data.rindex(b"PK\x05\x06")
    struct.pack_into("<HH", data, end + 8, 65535, 65535)
    return data + trailer


def test_complete_zip64_with_short_postamble_retains_members_and_reports_extra_bytes(
    tmp_path, monkeypatch
):
    from fireblade.core.linux_streams import validate_zip

    source = tmp_path / "collection.zip"
    original = _zip64_with_trailer(monkeypatch, bytes(range(48)))
    source.write_bytes(original)
    with source.open("rb") as stream, pytest.raises(ValueError):
        validate_zip(stream, 10, 65536)  # callers that cannot report the caveat remain strict
    files, problems = archives.extract(source, tmp_path / "out")
    assert read_members(files, tmp_path / "out") == {"sample.csv": CSV, "empty": b""}
    assert len(problems) == 1 and isinstance(problems[0], archives.ArchiveCaution)
    assert "48" in problems[0] and source.read_bytes() == original


def test_zip64_trailer_preserves_per_member_crc_validation(tmp_path, monkeypatch):
    source = tmp_path / "collection.zip"
    data = _zip64_with_trailer(monkeypatch, bytes(range(48)))
    data[data.index(CSV)] ^= 1
    source.write_bytes(data)
    files, problems = archives.extract(source, tmp_path / "out")
    assert read_members(files, tmp_path / "out") == {"empty": b""}
    assert any("CRC" in problem for problem in problems)


@pytest.mark.parametrize(
    "damage", ["count", "directory-offset", "central-disk", "oversize", "another-header"]
)
def test_zip64_postamble_needs_one_exact_bounded_directory(tmp_path, monkeypatch, damage):
    import struct

    data = _zip64_with_trailer(monkeypatch, b"private trailer")
    end = data.rindex(b"PK\x06\x06")
    directory = data.index(b"PK\x01\x02")
    if damage == "count":
        struct.pack_into("<QQ", data, end + 24, 1, 1)
    elif damage == "directory-offset":
        struct.pack_into("<Q", data, end + 48, directory - 1)
    elif damage == "central-disk":
        struct.pack_into("<H", data, directory + 34, 1)
    elif damage == "oversize":
        data.extend(bytes(4097))
    else:
        data.extend(b"PK\x03\x04")
    source = tmp_path / "collection.zip"
    source.write_bytes(data)
    with pytest.raises(ValueError):
        archives.extract(source, tmp_path / "out")
    assert not list((tmp_path / "out").rglob("*.csv"))


def test_streamed_zip_data_descriptor_exact(tmp_path):
    class SequentialZip(io.BytesIO):
        def seek(self, *_args, **_kwargs):
            raise OSError("Sequential fixture writer")

    incoming = SequentialZip()
    with zipfile.ZipFile(incoming, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("sample.csv", CSV)
    source = tmp_path / "streamed.zip"
    source.write_bytes(incoming.getvalue())
    with zipfile.ZipFile(source) as independent:
        assert independent.getinfo("sample.csv").flag_bits & (1 << 3)
        assert independent.testzip() is None
    extract_exact(source, tmp_path / "out", {"sample.csv": CSV}, kind="zip")
