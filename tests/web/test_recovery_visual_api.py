"""Visual recovery APIs classify receipts and sanitize selected image previews."""

import hashlib
import io
import json
import struct
import zlib

import pytest
from _host_requirements import requires_posix_host_store
from fastapi.testclient import TestClient
from PIL import Image, PngImagePlugin

from fireblade.web import recovery
from fireblade.web.server import create_app


@pytest.fixture
def visual_case(tmp_path):
    app = create_app(tmp_path / "cases")
    with TestClient(app) as client:
        identifier = client.post("/api/cases", json={"name": "Visual recovery"}).json()["id"]
        yield client, app.state.library, identifier


def store_run(visual_case, entries, *, identifier=None, run="a" * 32):
    client, library, case = visual_case
    case = identifier or case
    folder = library.library.folder(case) / "recovery" / run
    folder.mkdir(parents=True)
    rows = []
    for index, values in enumerate(entries, start=1):
        values = dict(values)
        data = values.pop("data", b"recovered bytes")
        row = {
            "id": f"{index:032x}",
            "path": f"output-{index}.bin",
            "name": f"file-{index}.bin",
            "method": "carve",
            "status": "candidate",
            **values,
            "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
        }
        (folder / row["path"]).write_bytes(data)
        rows.append(row)
    record = {"version": 1, "id": run, "status": "complete", "files": rows}
    (folder / "manifest.json").write_text(json.dumps(record))
    base = f"/api/cases/{case}/recovery/{run}"
    return base, folder, rows


def encoded_image(format):
    output = io.BytesIO()
    with Image.new("RGB", (1200, 900), "#4a8fce") as image:
        if format == "PNG":
            metadata = PngImagePlugin.PngInfo()
            metadata.add_text("untrusted", "<script>metadata</script>")
            image.save(output, format, pnginfo=metadata)
        elif format == "JPEG":
            metadata = Image.Exif()
            metadata[270] = "untrusted metadata"
            image.save(output, format, exif=metadata)
        elif format == "GIF":
            image.save(output, format, comment=b"untrusted metadata")
        else:
            image.save(output, format, dpi=(96, 96))
    return output.getvalue()


@requires_posix_host_store
def test_options_use_supported_format_registry_for_defaults_and_validation(tmp_path, monkeypatch):
    catalog = {key: {} for key in ("png", "jpeg", "pdf", "pe", "zip")}
    monkeypatch.setattr(recovery, "FORMAT_CATALOG", catalog)
    source = tmp_path / "source.img"
    source.write_bytes(b"acquired image")
    assert recovery.options({"source": str(source)})["formats"] == list(catalog)
    assert recovery.options({"source": str(source), "formats": list(catalog)})["formats"] == list(
        catalog
    )
    with pytest.raises(ValueError, match="supported"):
        recovery.options({"source": str(source), "formats": ["INVALID"]})


@requires_posix_host_store
def test_counts_follow_text_before_kind_and_pagination_without_changing_manifest(visual_case):
    client, _, _ = visual_case
    base, folder, rows = store_run(
        visual_case,
        [
            {"name": "search-photo.JPG"},
            {"name": "search-result", "format": "png", "status": "partial"},
            {"name": "search-report.PDF"},
            {"name": "search-export.JSON"},
            {"name": "search-bundle.zip"},
            {"name": "search-program.exe"},
            {"name": "search-event.evtx"},
            {"name": "search-unknown.bin"},
            {"name": "outside.png", "status": "partial"},
        ],
    )
    manifest = (folder / "manifest.json").read_bytes()
    payload = (
        client.get(
            base + "/files", params={"text": "SEARCH", "kind": "images", "offset": 1, "limit": 1}
        )
        .raise_for_status()
        .json()
    )
    assert payload["counts"] == {
        "all": 8,
        "images": 2,
        "documents": 2,
        "archives": 1,
        "executables": 1,
        "artifacts": 1,
        "other": 1,
        "partial": 1,
    }
    assert payload["total"] == 2
    assert payload["offset"] == 1
    assert payload["limit"] == 1
    assert payload["files"] == [dict(rows[1], kind="images")]
    assert (folder / "manifest.json").read_bytes() == manifest
    assert all("kind" not in row for row in json.loads(manifest)["files"])
    legacy = client.get(base + "/files").raise_for_status().json()
    assert legacy["total"] == 9
    assert legacy["counts"]["partial"] == 2
    assert client.get(base + "/files", params={"kind": "invalid"}).status_code == 422


@pytest.mark.parametrize(
    ("name", "format", "kind"),
    [
        ("photo.WeBP", None, "images"),
        ("unknown.bin", "jpeg", "images"),
        ("letter.eml", None, "documents"),
        ("unknown.bin", "pdf", "documents"),
        ("archive.7z", None, "archives"),
        ("archive.tar.gz", None, "archives"),
        ("program.dll", None, "executables"),
        ("unknown.bin", "pe", "executables"),
        ("unknown.bin", "elf", "executables"),
        ("NTUSER.DAT", None, "artifacts"),
        ("application.pf", None, "artifacts"),
        ("unknown.bin", "sqlite", "artifacts"),
        ("unknown.bin", None, "other"),
        ("not-a-photo.png.exe", None, "executables"),
    ],
)
def test_file_type_uses_name_or_explicit_format(name, format, kind):
    assert recovery.file_type({"name": name, "format": format}) == kind


@requires_posix_host_store
@pytest.mark.parametrize("format", ["PNG", "JPEG", "GIF", "BMP"])
def test_thumbnail_is_sanitized_bounded_png_and_leaves_original_unchanged(visual_case, format):
    client, library, identifier = visual_case
    original = encoded_image(format)
    base, folder, rows = store_run(
        visual_case, [{"name": "picture." + format.lower(), "data": original}]
    )
    response = client.get(base + f"/files/{rows[0]['id']}/thumbnail")
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-content-type-options"] == "nosniff"
    with Image.open(io.BytesIO(response.content)) as thumbnail:
        assert thumbnail.format == "PNG"
        assert thumbnail.size == (640, 480)
        assert thumbnail.mode in ("RGB", "RGBA")
        assert not thumbnail.info
        thumbnail.load()
    assert (folder / rows[0]["path"]).read_bytes() == original
    assert client.get(base + f"/files/{rows[0]['id']}/download").content == original
    other = client.post("/api/cases", json={"name": "Other case"}).json()["id"]
    run = folder.name
    assert (
        client.get(f"/api/cases/{other}/recovery/{run}/files/{rows[0]['id']}/thumbnail").status_code
        == 404
    )
    assert client.get(base + f"/files/{'f' * 32}/thumbnail").status_code == 404
    assert library._inflight == 0
    assert library.library.folder(identifier).is_dir()


@requires_posix_host_store
def test_animated_gif_thumbnail_contains_only_first_frame(visual_case):
    client, _, _ = visual_case
    output = io.BytesIO()
    with Image.new("RGB", (32, 24), "red") as first, Image.new("RGB", (32, 24), "blue") as second:
        first.save(
            output,
            "GIF",
            save_all=True,
            append_images=[second],
            duration=50,
            loop=0,
            comment=b"untrusted animation metadata",
        )
    original = output.getvalue()
    with Image.open(io.BytesIO(original)) as animation:
        assert animation.n_frames == 2
    base, folder, rows = store_run(visual_case, [{"name": "animation.gif", "data": original}])
    response = client.get(base + f"/files/{rows[0]['id']}/thumbnail")
    assert response.status_code == 200
    with Image.open(io.BytesIO(response.content)) as thumbnail:
        assert thumbnail.format == "PNG"
        assert getattr(thumbnail, "n_frames", 1) == 1
        assert not getattr(thumbnail, "is_animated", False)
        assert thumbnail.convert("RGB").getpixel((0, 0)) == (255, 0, 0)
        assert not thumbnail.info
    assert (folder / rows[0]["path"]).read_bytes() == original


@requires_posix_host_store
@pytest.mark.parametrize(
    ("name", "data", "status"),
    [
        ("spoofed.png", b"<svg xmlns='http://www.w3.org/2000/svg'><script/></svg>", 422),
        ("invalid.jpeg", b"\xff\xd8\xffnot a valid JPEG", 422),
        pytest.param("unsupported.tiff", encoded_image("TIFF"), 415, id="unsupported-tiff"),
        ("active.html", b"<html><script>alert(1)</script></html>", 415),
        ("report.pdf", b"%PDF-1.7\nunsafe preview\n%%EOF", 415),
    ],
)
def test_thumbnail_rejects_unsupported_and_malformed_content(visual_case, name, data, status):
    client, _, _ = visual_case
    base, folder, rows = store_run(visual_case, [{"name": name, "data": data}])
    response = client.get(base + f"/files/{rows[0]['id']}/thumbnail")
    assert response.status_code == status
    assert (folder / rows[0]["path"]).read_bytes() == data


@requires_posix_host_store
def test_thumbnail_checks_dimensions_before_decoding(visual_case, monkeypatch):
    client, _, _ = visual_case
    original = encoded_image("PNG")
    ihdr = struct.pack(">IIBBBBB", 4001, 4000, 8, 2, 0, 0, 0)
    oversized = original[:16] + ihdr + struct.pack(">I", zlib.crc32(b"IHDR" + ihdr)) + original[33:]
    base, _, rows = store_run(visual_case, [{"name": "huge.png", "data": oversized}])

    def forbidden_load(*args, **kwargs):
        pytest.fail("oversized image was decoded before its dimensions were checked")

    monkeypatch.setattr(Image.Image, "load", forbidden_load)
    assert client.get(base + f"/files/{rows[0]['id']}/thumbnail").status_code == 413


@requires_posix_host_store
def test_thumbnail_bounds_compressed_input_and_rejects_tampering(visual_case):
    client, _, _ = visual_case
    original = encoded_image("PNG")
    base, folder, rows = store_run(
        visual_case,
        [
            {"name": "oversized.png", "data": b"x" * (16 * 1024**2 + 1)},
            {"name": "changed.png", "data": original},
        ],
    )
    assert client.get(base + f"/files/{rows[0]['id']}/thumbnail").status_code == 413
    changed = folder / rows[1]["path"]
    changed.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
    assert client.get(base + f"/files/{rows[1]['id']}/thumbnail").status_code == 409


@requires_posix_host_store
def test_thumbnail_decode_holds_case_operation_guard(visual_case, monkeypatch):
    client, library, _ = visual_case
    base, _, rows = store_run(visual_case, [{"name": "picture.png", "data": encoded_image("PNG")}])
    original_open = Image.open

    def guarded_open(*args, **kwargs):
        assert library._local.operation_depth >= 1
        assert library._inflight >= 1
        return original_open(*args, **kwargs)

    monkeypatch.setattr(Image, "open", guarded_open)
    assert client.get(base + f"/files/{rows[0]['id']}/thumbnail").status_code == 200
