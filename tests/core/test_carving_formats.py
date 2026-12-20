"""Synthetic byte extents for bounded file-format framing, never executable input."""

import gzip
import io
import struct
import zipfile
from contextlib import contextmanager
from pathlib import Path

import pytest

from fireblade.core import recovery
from fireblade.core.carving_formats import FORMAT_CATALOG, SUPPORTED_FORMATS


def pe_fixture():
    data = bytearray(512)
    data[:2] = b"MZ"
    struct.pack_into("<I", data, 60, 64)
    data[64:68] = b"PE\0\0"
    struct.pack_into("<HHIIIHH", data, 68, 0x14C, 1, 0, 0, 0, 224, 2)
    struct.pack_into("<H", data, 88, 0x10B)
    struct.pack_into("<I", data, 88 + 60, 352)
    struct.pack_into("<I", data, 88 + 92, 16)
    # Certificate table uses file offsets, unlike the other PE directories.
    struct.pack_into("<II", data, 88 + 96 + 4 * 8, 504, 8)
    data[312:320] = b".text\0\0\0"
    struct.pack_into("<II", data, 312 + 16, 152, 352)
    data[352:504] = b"S" * 152
    data[504:] = b"CERTDATA"
    return bytes(data)


def elf_fixture(bits=64, endian="<"):
    header_size, ph_size, sh_size = (64, 56, 64) if bits == 64 else (52, 32, 40)
    table_end = header_size + ph_size + sh_size
    data = bytearray(table_end + 9)
    data[:7] = b"\x7fELF" + bytes((2 if bits == 64 else 1, 1 if endian == "<" else 2, 1))
    if bits == 64:
        struct.pack_into(
            endian + "HHIQQQIHHHHHH",
            data,
            16,
            2,
            62,
            1,
            0,
            header_size,
            header_size + ph_size,
            0,
            header_size,
            ph_size,
            1,
            sh_size,
            1,
            0,
        )
        struct.pack_into(endian + "IIQQQQQQ", data, header_size, 1, 0, table_end, 0, 0, 5, 5, 1)
        struct.pack_into(
            endian + "IIQQQQIIQQ",
            data,
            header_size + ph_size,
            0,
            1,
            0,
            0,
            table_end + 5,
            4,
            0,
            0,
            1,
            0,
        )
    else:
        struct.pack_into(
            endian + "HHIIIIIHHHHHH",
            data,
            16,
            2,
            3,
            1,
            0,
            header_size,
            header_size + ph_size,
            0,
            header_size,
            ph_size,
            1,
            sh_size,
            1,
            0,
        )
        struct.pack_into(endian + "IIIIIIII", data, header_size, 1, table_end, 0, 0, 5, 5, 0, 1)
        struct.pack_into(
            endian + "IIIIIIIIII",
            data,
            header_size + ph_size,
            0,
            1,
            0,
            0,
            table_end + 5,
            4,
            0,
            0,
            1,
            0,
        )
    data[table_end:] = b"PROGRAM!!"
    return bytes(data)


def fixture(kind):
    if kind == "png":
        return b"\x89PNG\r\n\x1a\n\0\0\0\x04tEXtDATA\0\0\0\0\0\0\0\0IEND\xaeB`\x82"
    if kind == "jpeg":
        return b"\xff\xd8\xff\xe0\x00\x06DATA\xff\xd9"
    if kind == "gif":
        # A semicolon inside image data must not be mistaken for the trailer.
        return b"GIF89a\x01\0\x01\0\0\0\0,\0\0\0\0\x01\0\x01\0\0\x02\x02;!\0;"
    if kind == "bmp":
        return (
            b"BM"
            + struct.pack("<IHHI", 57, 0, 0, 54)
            + struct.pack("<IiiHHIIIIII", 40, 1, 1, 1, 24, 0, 3, 0, 0, 0, 0)
            + b"RGB"
        )
    if kind == "pdf":
        return b"%PDF-1.7\nDATA\n%%EOF"
    if kind == "rtf":
        return b"{\\rtf1 {inner} \\{escaped\\} \\bin3 {}}}"
    if kind == "zip":
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("file.txt", "archive fixture")
            archive.comment = b"comment PK\x05\x06 inside"
        return stream.getvalue()
    if kind == "rar":
        return (
            b"Rar!\x1a\x07\0"
            + struct.pack("<HBHH", 0, 0x73, 0, 13)
            + b"\0" * 6
            + struct.pack("<HBHH", 0, 0x7B, 0, 7)
        )
    if kind == "sevenzip":
        return b"7z\xbc\xaf\x27\x1c\0\x04" + b"\0" * 4 + struct.pack("<QQI", 4, 3, 0) + b"DATAEND"
    if kind == "gzip":
        return gzip.compress(b"GZIP discarded bytes", mtime=0)
    if kind == "pe":
        return pe_fixture()
    if kind == "elf":
        return elf_fixture()
    if kind == "sqlite":
        data = bytearray(512)
        data[:16] = b"SQLite format 3\0"
        data[16:18] = (512).to_bytes(2, "big")
        data[18:20] = b"\x01\x01"
        data[21:24] = b"\x40\x20\x20"
        data[28:32] = (1).to_bytes(4, "big")
        return bytes(data)
    if kind == "evtx":
        data = bytearray(4096 + 65536)
        data[:8] = b"ElfFile\0"
        struct.pack_into("<IHHHH", data, 32, 128, 1, 3, 4096, 1)
        data[4096:4104] = b"ElfChnk\0"
        return bytes(data)
    if kind == "registry":
        data = bytearray(8192)
        data[:4] = b"regf"
        struct.pack_into("<II", data, 20, 1, 5)
        struct.pack_into("<I", data, 40, 4096)
        data[4096:4100] = b"hbin"
        return bytes(data)
    if kind == "prefetch":
        return struct.pack("<I4sII", 30, b"SCCA", 0, 84) + b"P" * 68
    if kind == "lnk":
        data = bytearray(76)
        data[:20] = bytes.fromhex("4c0000000114020000000000c000000000000046")
        struct.pack_into("<I", data, 20, 0x84)  # Unicode NameString
        return (
            bytes(data)
            + struct.pack("<H", 4)
            + "name".encode("utf-16le")
            + struct.pack("<II", 8, 0xA0000001)
            + b"\0" * 4
        )
    raise AssertionError(kind)


@pytest.mark.parametrize("kind", SUPPORTED_FORMATS)
@pytest.mark.parametrize("chunk_bytes", [3, 65536])
def test_catalog_formats_have_byte_exact_streamed_extents(tmp_path, monkeypatch, kind, chunk_bytes):
    monkeypatch.setattr(recovery, "CHUNK_BYTES", chunk_bytes)
    expected = fixture(kind)
    source = tmp_path / "disk.raw"
    source.write_bytes(b"_" * 23 + expected + b"_" * 29)
    before = source.read_bytes()
    output = tmp_path / "out"
    report = recovery.run_recovery(source, output, operation="carve", formats=[kind])
    assert report["status"] == "complete", report
    assert len(report["files"]) == 1, report
    record = report["files"][0]
    assert record["format"] == kind
    assert record["offset"] == 23
    assert record["status"] == "candidate"
    assert (output / record["path"]).read_bytes() == expected
    assert record["warnings"]
    assert source.read_bytes() == before


@pytest.mark.parametrize("kind", SUPPORTED_FORMATS)
def test_every_format_has_bounded_partial_candidates(tmp_path, kind):
    expected = fixture(kind)
    source = tmp_path / "disk.raw"
    source.write_bytes(b"noise" + expected)
    output = tmp_path / "out"
    report = recovery.run_recovery(
        source, output, operation="carve", formats=[kind], max_file_bytes=7, max_files=1
    )
    assert report["status"] == "limited", report
    assert len(report["files"]) == 1, report
    record = report["files"][0]
    assert record["status"] == "partial"
    assert (output / record["path"]).read_bytes() == expected[:7]


def test_catalog_and_capabilities_are_consistent(monkeypatch):
    monkeypatch.setattr(recovery.shutil, "which", lambda _name: None)
    result = recovery.capabilities()
    assert result["formats"] == list(SUPPORTED_FORMATS)
    assert result["format_catalog"] == list(FORMAT_CATALOG.values())
    assert set(result["families"]) == {
        "images",
        "documents",
        "archives",
        "executables",
        "artifacts",
    }


@pytest.mark.parametrize("bits,endian", [(32, "<"), (32, ">"), (64, ">")])
def test_elf_word_size_and_byte_order(tmp_path, bits, endian):
    expected = elf_fixture(bits, endian)
    source = tmp_path / "disk.raw"
    source.write_bytes(b"noise" + expected + b"trailing overlay")
    output = tmp_path / "out"
    report = recovery.run_recovery(source, output, operation="carve", formats=["elf"])
    assert (output / report["files"][0]["path"]).read_bytes() == expected
    assert "overlay" in " ".join(report["files"][0]["warnings"]).lower()


@pytest.mark.parametrize("kind", SUPPORTED_FORMATS)
def test_truncated_format_is_a_partial_prefix(tmp_path, kind):
    expected = fixture(kind)[:-1]
    source = tmp_path / "disk.raw"
    source.write_bytes(b"noise" + expected)
    output = tmp_path / "out"
    report = recovery.run_recovery(source, output, operation="carve", formats=[kind])
    assert report["status"] == "limited", report
    assert len(report["files"]) == 1, report
    record = report["files"][0]
    assert record["status"] == "partial"
    assert (output / record["path"]).read_bytes() == expected


@pytest.mark.parametrize(
    "kind,mutate",
    [
        ("bmp", lambda data: data.__setitem__(slice(2, 6), b"\x01\0\0\0")),
        ("pe", lambda data: data.__setitem__(slice(60, 64), b"\0" * 4)),
        ("elf", lambda data: data.__setitem__(4, 3)),
        ("sqlite", lambda data: data.__setitem__(slice(16, 18), b"\x01\x01")),
        ("evtx", lambda data: data.__setitem__(slice(40, 42), b"\0" * 2)),
        ("registry", lambda data: data.__setitem__(slice(40, 44), b"\x01\0\0\0")),
        ("sevenzip", lambda data: data.__setitem__(slice(12, 20), b"\xff" * 8)),
        ("gzip", lambda data: data.__setitem__(3, 0xE0)),
    ],
)
def test_false_minimal_headers_do_not_hide_later_candidates(tmp_path, kind, mutate):
    malformed = bytearray(fixture(kind))
    mutate(malformed)
    expected = fixture("png")
    source = tmp_path / "disk.raw"
    source.write_bytes(b"noise" + malformed + expected)
    output = tmp_path / "out"
    report = recovery.run_recovery(source, output, operation="carve", formats=[kind, "png"])
    assert [item["format"] for item in report["files"]] == ["png"], report
    assert (output / report["files"][0]["path"]).read_bytes() == expected


@pytest.mark.parametrize(
    "kind", ["pe", "elf", "zip", "sqlite", "evtx", "registry", "prefetch", "lnk"]
)
def test_header_metadata_and_signatures_cross_numbered_segments(tmp_path, kind):
    expected = fixture(kind)
    data = b"padding" + expected
    split = min(len(data) - 1, 45)
    first = tmp_path / "disk.001"
    first.write_bytes(data[:split])
    (tmp_path / "disk.002").write_bytes(data[split:])
    output = tmp_path / "out"
    report = recovery.run_recovery(first, output, operation="carve", formats=[kind])
    assert report["files"][0]["offset"] == 7
    assert (output / report["files"][0]["path"]).read_bytes() == expected


def test_ewf_decoder_stream_retains_logical_offsets_for_broad_formats(tmp_path, monkeypatch):
    from fireblade.core import disk_browser

    monkeypatch.setattr(recovery, "CHUNK_BYTES", 7)
    expected = [fixture(kind) for kind in ("pe", "elf", "zip", "sqlite")]
    logical = b"noise" + b"padding".join(expected)

    @contextmanager
    def logical_ewf(_source):
        stream = io.BytesIO(logical)
        stream.size = len(logical)
        yield stream

    monkeypatch.setattr(disk_browser, "open_ewf_disk", logical_ewf)
    monkeypatch.setattr(recovery, "_ewf_available", lambda: True)
    source = tmp_path / "image.E01"
    source.write_bytes(b"EVF\x09\x0d\x0a\xff\0" + b"container metadata")
    output = tmp_path / "out"
    report = recovery.run_recovery(
        source, output, operation="carve", formats=["pe", "elf", "zip", "sqlite"]
    )
    assert report["engine"]["image_type"] == "ewf"
    assert [(output / item["path"]).read_bytes() for item in report["files"]] == expected
    assert [item["offset"] for item in report["files"]] == [
        logical.index(blob) for blob in expected
    ]


def test_parser_lookahead_cannot_accumulate_past_retained_budget(tmp_path):
    expected = fixture("pdf")
    output = tmp_path / "out"
    report = {
        "files": [],
        "warnings": [],
        "status": "complete",
        "limits": {"max_files": 1, "max_file_bytes": 7, "max_total_bytes": 7},
    }
    output.mkdir()
    observed = []

    def chunks():
        yield expected
        # A partial output must already exist before another image read is made.
        observed.extend(output.glob("*.pdf"))
        yield b"_" * 65536

    with pytest.raises(recovery._BudgetReached):
        recovery._carve(chunks(), output, ["pdf"], report, float("inf"), None)
    assert len(report["files"]) == 1
    assert report["files"][0]["size"] == 7
    assert (output / report["files"][0]["path"]).read_bytes() == expected[:7]
    # Reaching the total budget stops the image iterator immediately.
    assert observed == []


def test_gzip_expansion_budget_discards_output_and_stops(tmp_path, monkeypatch):
    from fireblade.core import carving_formats

    monkeypatch.setattr(carving_formats, "MAX_GZIP_EXPANDED_BYTES", 128)
    expected = gzip.compress(b"A" * 10000, mtime=0)
    source = tmp_path / "disk.raw"
    source.write_bytes(b"noise" + expected)
    output = tmp_path / "out"
    report = recovery.run_recovery(source, output, operation="carve", formats=["gzip"])
    assert report["status"] == "limited"
    assert report["files"][0]["status"] == "partial"
    assert "expansion limit" in " ".join(report["files"][0]["warnings"])
    assert sum(item["size"] for item in report["files"]) <= len(expected)
    assert len(list(output.iterdir())) == 1


@pytest.mark.parametrize("expanded", [65536, 65537, 131072, 1_000_000])
def test_gzip_large_member_keeps_full_compressed_extent(tmp_path, expanded):
    expected = gzip.compress(b"A" * expanded, mtime=0)
    next_member = fixture("gzip")
    source = tmp_path / "disk.raw"
    source.write_bytes(b"noise" + expected + b"padding" + next_member + b"trailing")
    output = tmp_path / "out"
    report = recovery.run_recovery(source, output, operation="carve", formats=["gzip"])
    assert [item["status"] for item in report["files"]] == ["candidate", "candidate"]
    assert [(output / item["path"]).read_bytes() for item in report["files"]] == [
        expected,
        next_member,
    ]
    assert [item["offset"] for item in report["files"]] == [5, 5 + len(expected) + 7]


@pytest.mark.parametrize("chunk_bytes", [1, 3, 7, 65536])
def test_gzip_bad_crc_cannot_consume_the_following_signature(tmp_path, monkeypatch, chunk_bytes):
    monkeypatch.setattr(recovery, "CHUNK_BYTES", chunk_bytes)
    damaged = bytearray(gzip.compress(b"ABCD" * 100, mtime=0))
    damaged[-8] ^= 1
    following = fixture("png")
    source = tmp_path / "disk.raw"
    source.write_bytes(b"noise" + damaged + following)
    output = tmp_path / "out"
    report = recovery.run_recovery(source, output, operation="carve", formats=["gzip", "png"])
    assert [item["format"] for item in report["files"]] == ["gzip", "png"]
    assert report["files"][0]["status"] == "partial"
    assert report["files"][0]["size"] == 24
    assert report["files"][1]["offset"] == 5 + len(damaged)
    assert (output / report["files"][1]["path"]).read_bytes() == following


@pytest.mark.parametrize("chunk_bytes", [1, 3, 7, 65536])
@pytest.mark.parametrize("descriptor", [False, True])
def test_zip_member_fake_eocd_is_not_a_file_boundary(
    tmp_path, monkeypatch, chunk_bytes, descriptor
):
    monkeypatch.setattr(recovery, "CHUNK_BYTES", chunk_bytes)
    fake_end = b"PK\x05\x06" + struct.pack("<HHHHIIH", 0, 0, 1, 1, 47, 0, 0)
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr("x", b"A" * 16 + fake_end + b"B" * 12)
    expected = bytearray(stream.getvalue())
    if descriptor:
        # A writer using bit 3 leaves local sizes unknown until the directory.
        expected[6:8] = (8).to_bytes(2, "little")
        expected[14:26] = b"\0" * 12
        directory = expected.index(b"PK\x01\x02")
        expected[directory + 8 : directory + 10] = (8).to_bytes(2, "little")
    source = tmp_path / "disk.raw"
    source.write_bytes(b"noise" + expected + b"padding")
    output = tmp_path / "out"
    report = recovery.run_recovery(source, output, operation="carve", formats=["zip"])
    assert [item["status"] for item in report["files"]] == [
        "partial" if descriptor else "candidate"
    ], report
    assert (output / report["files"][0]["path"]).read_bytes() == expected


def test_zip_directory_reference_must_resolve_to_a_local_header(tmp_path):
    expected = bytearray(fixture("zip"))
    directory = expected.index(b"PK\x01\x02")
    expected[directory + 42 : directory + 46] = (1).to_bytes(4, "little")
    source = tmp_path / "disk.raw"
    source.write_bytes(b"noise" + expected)
    report = recovery.run_recovery(source, tmp_path / "out", operation="carve", formats=["zip"])
    assert report["files"][0]["status"] == "partial"


@pytest.mark.parametrize("chunk_bytes", [1, 3, 7, 65536])
def test_zip_descriptor_payload_embedded_directory_is_explicitly_partial(
    tmp_path, monkeypatch, chunk_bytes
):
    monkeypatch.setattr(recovery, "CHUNK_BYTES", chunk_bytes)

    class NonSeekable(io.BytesIO):
        def seek(self, *_args):
            raise io.UnsupportedOperation("non-seekable ZIP writer fixture")

    fake_directory = (
        b"PK\x01\x02"
        + struct.pack("<HHHHHHIIIHHHHHII", 20, 20, 8, 0, 0, 0, 0, 16, 16, 1, 0, 0, 0, 0, 0, 0)
        + b"x"
    )
    fake_end = b"PK\x05\x06" + struct.pack("<HHHHIIH", 0, 0, 1, 1, 47, 47, 0)
    stream = NonSeekable()
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr("x", b"A" * 16 + fake_directory + fake_end + b"B" * 12)
    expected = stream.getvalue()
    assert len(expected) == 213
    source = tmp_path / "disk.raw"
    source.write_bytes(b"noise" + expected)
    report = recovery.run_recovery(source, tmp_path / "out", operation="carve", formats=["zip"])
    assert report["status"] == "limited"
    assert all(item["status"] == "partial" for item in report["files"])
    assert report["files"][0]["size"] == 116
    assert "ambiguous payload scanning" in " ".join(report["files"][0]["warnings"])


def test_rar5_record_lengths_and_end_marker(tmp_path, monkeypatch):
    monkeypatch.setattr(recovery, "CHUNK_BYTES", 3)
    expected = b"Rar!\x1a\x07\x01\0" + b"\0" * 4 + b"\x03\x01\0\0" + b"\0" * 4 + b"\x03\x05\0\0"
    source = tmp_path / "disk.raw"
    source.write_bytes(b"noise" + expected + b"padding")
    output = tmp_path / "out"
    report = recovery.run_recovery(source, output, operation="carve", formats=["rar"])
    assert report["files"][0]["status"] == "candidate", report
    assert (output / report["files"][0]["path"]).read_bytes() == expected


@pytest.mark.parametrize("filename", ["rar3-comment-psw.rar", "rar5-psw.rar"])
def test_real_rar_payloads_are_framed_without_extracting_or_decrypting(tmp_path, filename):
    expected = (Path(__file__).parents[1] / "fixtures/rar" / filename).read_bytes()
    source = tmp_path / "disk.raw"
    source.write_bytes(b"noise" + expected + b"padding")
    output = tmp_path / "out"
    report = recovery.run_recovery(source, output, operation="carve", formats=["rar"])
    assert [item["status"] for item in report["files"]] == ["candidate"]
    assert (output / report["files"][0]["path"]).read_bytes() == expected
    assert len(list(output.iterdir())) == 1


@pytest.mark.parametrize("filename", ["rar3-comment-hpsw.rar", "rar5-hpsw.rar"])
def test_encrypted_rar_headers_stop_with_an_explicit_partial_prefix(tmp_path, filename):
    expected = (Path(__file__).parents[1] / "fixtures/rar" / filename).read_bytes()
    source = tmp_path / "disk.raw"
    source.write_bytes(b"noise" + expected)
    output = tmp_path / "out"
    report = recovery.run_recovery(source, output, operation="carve", formats=["rar"])
    record = report["files"][0]
    assert record["status"] == "partial"
    assert 0 < record["size"] < len(expected)
    assert (output / record["path"]).read_bytes() == expected[: record["size"]]
    assert "Encrypted RAR headers" in " ".join(record["warnings"])


@pytest.mark.parametrize("kind", ["pe", "elf"])
def test_malformed_later_executable_tables_are_partial(tmp_path, kind):
    malformed = bytearray(fixture(kind))
    if kind == "pe":
        struct.pack_into("<I", malformed, 312 + 20, 1)
    else:
        struct.pack_into("<QQ", malformed, 64 + 56 + 24, 2**64 - 2, 4)
    source = tmp_path / "disk.raw"
    source.write_bytes(b"noise" + malformed + fixture("png"))
    report = recovery.run_recovery(
        source, tmp_path / "out", operation="carve", formats=[kind, "png"]
    )
    assert [item["format"] for item in report["files"]] == [kind, "png"]
    assert report["files"][0]["status"] == "partial"
    assert "metadata" in " ".join(report["files"][0]["warnings"]).lower()


@pytest.mark.parametrize("pe_offset", [64, 2**32 - 1])
def test_weak_dos_magic_cannot_absorb_later_files(tmp_path, pe_offset):
    noise = bytearray(128)
    noise[:2] = b"MZ"
    struct.pack_into("<I", noise, 60, pe_offset)
    expected = fixture("png")
    source = tmp_path / "disk.raw"
    source.write_bytes(b"noise" + noise + expected)
    output = tmp_path / "out"
    report = recovery.run_recovery(source, output, operation="carve", formats=["pe", "png"])
    assert [item["format"] for item in report["files"]] == ["png"]
    assert (output / report["files"][0]["path"]).read_bytes() == expected


def test_elf_extended_numbering_is_explicitly_partial(tmp_path, monkeypatch):
    monkeypatch.setattr(recovery, "CHUNK_BYTES", 3)
    data = bytearray(elf_fixture())
    struct.pack_into("<H", data, 56, 0xFFFF)
    source = tmp_path / "disk.raw"
    source.write_bytes(b"noise" + data)
    report = recovery.run_recovery(source, tmp_path / "out", operation="carve", formats=["elf"])
    assert report["files"][0]["size"] == 64
    assert report["files"][0]["status"] == "partial"
    assert "extended" in " ".join(report["files"][0]["warnings"])
