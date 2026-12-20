"""Release-review regressions for byte-exact recovery of ordinary images."""

import io
import struct
import zlib

import pytest
from PIL import ExifTags, Image

from fireblade.core import recovery


@pytest.mark.parametrize("chunk_bytes", [1, 2, 7, 65536])
def test_jpeg_exif_thumbnail_does_not_end_the_outer_image(tmp_path, monkeypatch, chunk_bytes):
    monkeypatch.setattr(recovery, "CHUNK_BYTES", chunk_bytes)
    thumbnail = io.BytesIO()
    with Image.new("RGB", (1, 1), "red") as image:
        image.save(thumbnail, format="JPEG")
    thumbnail_bytes = thumbnail.getvalue()
    outer = io.BytesIO()
    with Image.new("RGB", (24, 16), "blue") as image:
        image.save(outer, format="JPEG")

    # TIFF IFD0 has no entries and points at IFD1. The thumbnail IFD describes
    # the JPEG at TIFF offset 44 with its ordinary interchange-format tags.
    tiff = (
        b"II*\0"
        + struct.pack("<IHIH", 8, 0, 14, 2)
        + struct.pack("<HHII", 0x0201, 4, 1, 44)
        + struct.pack("<HHII", 0x0202, 4, 1, len(thumbnail_bytes))
        + struct.pack("<I", 0)
        + thumbnail_bytes
    )
    exif = b"Exif\0\0" + tiff
    expected = (
        outer.getvalue()[:2]
        + b"\xff\xe1"
        + struct.pack(">H", len(exif) + 2)
        + exif
        + outer.getvalue()[2:]
    )
    with Image.open(io.BytesIO(expected)) as image:
        image.load()
        assert image.size == (24, 16)
        assert image.getexif().get_ifd(ExifTags.IFD.IFD1)[0x0201] == 44

    source = tmp_path / "camera-image.raw"
    source.write_bytes(b"padding" + expected + b"padding")
    output = tmp_path / "recovered"
    result = recovery.run_recovery(source, output, operation="carve", formats=["jpeg"])

    assert result["status"] == "complete"
    assert len(result["files"]) == 1
    entry = result["files"][0]
    assert entry["offset"] == 7
    assert (output / entry["path"]).read_bytes() == expected


@pytest.mark.parametrize("chunk_bytes", [1, 5, 65536])
def test_progressive_jpeg_comment_keeps_embedded_markers_and_following_file(
    tmp_path, monkeypatch, chunk_bytes
):
    monkeypatch.setattr(recovery, "CHUNK_BYTES", chunk_bytes)
    outer = io.BytesIO()
    with Image.new("RGB", (40, 24), "green") as image:
        image.save(outer, format="JPEG", progressive=True)
    comment = b"%PDF-1.7\nthis is metadata, not a document\n%%EOF\xff\xd9"
    expected = (
        outer.getvalue()[:2]
        + b"\xff\xfe"
        + struct.pack(">H", len(comment) + 2)
        + comment
        + outer.getvalue()[2:]
    )
    with Image.open(io.BytesIO(expected)) as image:
        image.load()
        assert image.size == (40, 24)
    following = b"%PDF-1.7\nseparate document\n%%EOF"
    source = tmp_path / "mixed.raw"
    source.write_bytes(b"_" * 19 + expected + b"_" * 11 + following)
    output = tmp_path / "recovered"
    report = recovery.run_recovery(source, output, operation="carve", formats=["jpeg", "pdf"])
    assert report["status"] == "complete"
    assert [entry["offset"] for entry in report["files"]] == [19, 19 + len(expected) + 11]
    assert [(output / entry["path"]).read_bytes() for entry in report["files"]] == [
        expected,
        following,
    ]


@pytest.mark.parametrize("chunk_bytes", [1, 17, 65536])
def test_png_end_marker_inside_ancillary_chunk_does_not_truncate_image(
    tmp_path, monkeypatch, chunk_bytes
):
    monkeypatch.setattr(recovery, "CHUNK_BYTES", chunk_bytes)
    encoded = io.BytesIO()
    with Image.new("RGB", (6, 4), "yellow") as image:
        image.save(encoded, format="PNG")
    payload = b"metadata prefix\0\0\0\0IEND\xaeB`\x82metadata suffix"
    chunk_type = b"raNd"  # Private ancillary chunk with a valid reserved bit.
    chunk = (
        struct.pack(">I", len(payload))
        + chunk_type
        + payload
        + struct.pack(">I", zlib.crc32(chunk_type + payload))
    )
    expected = encoded.getvalue()[:33] + chunk + encoded.getvalue()[33:]
    with Image.open(io.BytesIO(expected)) as image:
        image.load()
        assert image.size == (6, 4)
    source = tmp_path / "metadata-image.raw"
    source.write_bytes(b"_" * 13 + expected)
    output = tmp_path / "recovered"
    report = recovery.run_recovery(source, output, operation="carve", formats=["png"])
    assert report["status"] == "complete"
    assert len(report["files"]) == 1
    entry = report["files"][0]
    assert entry["offset"] == 13
    assert (output / entry["path"]).read_bytes() == expected


@pytest.mark.parametrize("chunk_bytes", [1, 17, 65536])
@pytest.mark.parametrize("length,kind", [(1, b"IEND"), (2**31, b"IDAT")])
def test_invalid_png_chunk_never_claims_completion_or_hides_a_following_document(
    tmp_path, monkeypatch, chunk_bytes, length, kind
):
    monkeypatch.setattr(recovery, "CHUNK_BYTES", chunk_bytes)
    prefix = b"\x89PNG\r\n\x1a\n" + struct.pack(">I4s", length, kind)
    following = b"%PDF-1.7\nnext\n%%EOF"
    source = tmp_path / "invalid-chunk.raw"
    source.write_bytes(prefix + b"padding" + following)
    output = tmp_path / "recovered"
    report = recovery.run_recovery(source, output, operation="carve", formats=["png", "pdf"])
    assert report["status"] == "limited"
    assert [entry["status"] for entry in report["files"]] == ["partial", "candidate"]
    assert [(output / entry["path"]).read_bytes() for entry in report["files"]] == [
        prefix,
        following,
    ]


@pytest.mark.parametrize("chunk_bytes", [1, 17, 65536])
def test_png_with_truncated_final_crc_retains_exact_partial_prefix(
    tmp_path, monkeypatch, chunk_bytes
):
    monkeypatch.setattr(recovery, "CHUNK_BYTES", chunk_bytes)
    encoded = io.BytesIO()
    with Image.new("RGB", (6, 4), "yellow") as image:
        image.save(encoded, format="PNG")
    expected = encoded.getvalue()[:-2]
    source = tmp_path / "short-crc.raw"
    source.write_bytes(expected)
    output = tmp_path / "recovered"
    report = recovery.run_recovery(source, output, operation="carve", formats=["png"])
    assert report["status"] == "limited"
    assert len(report["files"]) == 1
    entry = report["files"][0]
    assert entry["status"] == "partial"
    assert (output / entry["path"]).read_bytes() == expected


@pytest.mark.parametrize("chunk_bytes", [1, 17, 65536])
def test_png_declared_payload_larger_than_output_budget_is_bounded(
    tmp_path, monkeypatch, chunk_bytes
):
    monkeypatch.setattr(recovery, "CHUNK_BYTES", chunk_bytes)
    candidate = b"\x89PNG\r\n\x1a\n" + struct.pack(">I4s", 1024**2, b"IDAT") + b"x" * 100
    following = b"%PDF-1.7\n%%EOF"
    source = tmp_path / "budget.raw"
    source.write_bytes(candidate + following)
    output = tmp_path / "recovered"
    report = recovery.run_recovery(
        source, output, operation="carve", formats=["png", "pdf"], max_file_bytes=32
    )
    assert report["status"] == "limited"
    assert [entry["status"] for entry in report["files"]] == ["partial", "candidate"]
    assert [(output / entry["path"]).read_bytes() for entry in report["files"]] == [
        candidate[:32],
        following,
    ]
