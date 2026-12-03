"""Case-local graph components are portable, bounded and contain only raster pixels."""

import base64
import hashlib
import io
import json
import random
import re
import zipfile

import pytest
from fastapi.testclient import TestClient
from PIL import Image, PngImagePlugin

from fireblade.core import case_workspace as ws
from fireblade.web.server import create_app

BUILT_INS = (
    "laptop",
    "mobile",
    "access-point",
    "vpn",
    "load-balancer",
    "proxy",
    "endpoint",
    "identity",
    "mail",
    "printer",
    "sensor",
    "virtual-machine",
    "container",
    "internet",
    "subnet",
    "dns",
    "certificate",
    "file",
    "log",
    "alert",
    "process",
    "disk",
    "application",
    "repository",
)


@pytest.fixture
def host(tmp_path):
    app = create_app(tmp_path / "cases")
    with TestClient(app) as client:
        library = app.state.library
        case = library.create_case("Network equipment", "", "windows")["id"]
        yield client, library, case, f"/api/cases/{case}/graph"


def image_url(raw, mime="png"):
    return "data:image/" + mime + ";base64," + base64.b64encode(raw).decode("ascii")


def icon(fmt="PNG", size=(320, 160), metadata=False):
    im = Image.new("RGBA", size, (170, 35, 40, 100))
    if fmt == "JPEG":
        im = im.convert("RGB")
    options = {}
    if metadata:
        note = PngImagePlugin.PngInfo()
        note.add_text("Description", "Metadata to remove")
        options["pnginfo"] = note
    stream = io.BytesIO()
    im.save(stream, format=fmt, **options)
    return image_url(stream.getvalue(), fmt.lower())


def diagram(component_id):
    return {
        "name": "Equipment plan",
        "nodes": [
            {
                "id": "a" * 32,
                "kind": "custom",
                "component_id": component_id,
                "label": "Asset 01",
                "details": "Rack 12",
                "accent": "cyan",
                "x": 35,
                "y": 45,
            }
        ],
        "edges": [],
    }


@pytest.mark.parametrize("fmt", ["PNG", "JPEG", "WEBP"])
def test_upload_removes_metadata_and_returns_a_resized_png_from_the_case(host, fmt):
    client, library, case, base = host
    assert client.get(base + "/components").json() == {"components": []}
    created = (
        client.post(
            base + "/components",
            json={"name": "  Fleet scanner  ", "image": icon(fmt, metadata=fmt == "PNG")},
        )
        .raise_for_status()
        .json()
    )
    assert set(created) == {"id", "name", "image"}
    assert re.fullmatch(r"[a-f0-9]{32}", created["id"])
    assert created["name"] == "Fleet scanner"
    assert created["image"].startswith("data:image/png;base64,")
    raw = base64.b64decode(created["image"].partition(",")[2], validate=True)
    with Image.open(io.BytesIO(raw)) as im:
        assert (im.format, im.mode, im.size) == ("PNG", "RGBA", (128, 64))
        assert not im.info
        assert im.getpixel((40, 30))[3] == (255 if fmt == "JPEG" else 100)
    assert b"Metadata to remove" not in raw
    assert client.get(base + "/components").json() == {"components": [created]}
    assert ws.load(library.library.folder(case))["graph_components"] == [created]


def test_components_and_custom_nodes_survive_two_portable_transfers(host):
    client, library, case, base = host
    created = (
        client.post(base + "/components", json={"name": "Scanner", "image": icon()})
        .raise_for_status()
        .json()
    )
    original = (
        client.post(base + "/diagrams", json=diagram(created["id"])).raise_for_status().json()
    )
    current = case
    for _ in range(2):
        library.export_package(current)
        current = library.import_package(library.package_file(current))["id"]
        copied = f"/api/cases/{current}/graph"
        assert client.get(copied + "/components").json() == {"components": [created]}
        assert client.get(copied + "/diagrams").json() == {"graphs": [original]}


def test_only_custom_nodes_can_reference_components_and_only_in_their_own_case(host):
    client, library, _, base = host
    cid = (
        client.post(base + "/components", json={"name": "Scanner", "image": icon()})
        .raise_for_status()
        .json()["id"]
    )
    existing = client.post(base + "/diagrams", json=diagram(cid)).raise_for_status().json()
    for variant in (
        {"component_id": "f" * 32},
        {"component_id": None},
        {"component_id": "bad-id"},
        {"kind": "server"},
    ):
        candidate = {**existing, "nodes": [{**existing["nodes"][0], **variant}]}
        assert client.post(base + "/diagrams", json=candidate).status_code == 400
    missing = diagram(cid)
    del missing["nodes"][0]["component_id"]
    assert client.post(base + "/diagrams", json=missing).status_code == 400
    assert client.get(base + "/diagrams").json() == {"graphs": [existing]}
    other = library.create_case("Separate site", "", "windows")["id"]
    other_root = f"/api/cases/{other}/graph"
    assert client.get(other_root + "/components").json() == {"components": []}
    assert client.post(other_root + "/diagrams", json=diagram(cid)).status_code == 400
    assert client.get(other_root + "/diagrams").json() == {"graphs": []}


def test_all_new_builtin_kinds_and_legacy_nodes_reopen_unchanged(host):
    client, _, _, base = host
    nodes = [
        {"id": f"{i:032x}", "label": kind, "kind": kind, "x": 4 * i, "y": 60}
        for i, kind in enumerate(BUILT_INS)
    ]
    nodes.append({"id": "f" * 32, "label": "Pre-0.16.3 node", "x": 0, "y": 0})
    response = client.post(
        base + "/diagrams", json={"name": "Stencil library", "nodes": nodes, "edges": []}
    )
    assert response.raise_for_status().json()["nodes"] == nodes
    assert client.get(base + "/diagrams").json()["graphs"][0]["nodes"] == nodes


def test_rejected_uploads_do_not_change_any_case_content(host):
    client, library, case, base = host
    valid = icon()
    stored = (
        client.post(base + "/components", json={"name": "Original", "image": valid})
        .raise_for_status()
        .json()
    )
    revision = ws.load(library.library.folder(case))["revision"]
    wrong_inputs = (
        {"image": "https://example.invalid/icon.png"},
        {"image": image_url(b"<svg/>", "svg+xml")},
        {"image": image_url(b"not an image")},
        {"image": icon("JPEG").replace("image/jpeg", "image/png")},
        {"image": "data:image/png;base64,?"},
        {"image": icon(size=(1025, 1))},
        {"image": icon("WEBP", size=(1, 1025))},
        {"image": "data:image/png;base64," + "A" * (256 * 1024 + 4)},
        {"name": "  "},
        {"name": "N" * 81},
        {"name": None},
    )
    for fields in wrong_inputs:
        assert (
            client.post(
                base + "/components", json={"name": "Invalid", "image": valid, **fields}
            ).status_code
            == 400
        )
    huge = client.post(
        base + "/components",
        content=b" " * (1024 * 1024 + 1),
        headers={"Content-Type": "application/json"},
    )
    assert huge.status_code == 413
    assert client.get(base + "/components").json() == {"components": [stored]}
    assert ws.load(library.library.folder(case))["revision"] == revision


def test_component_capacity_bounds_the_number_and_total_encoded_image_data(host):
    client, library, case, base = host
    url = base + "/components"
    stamp = client.post(url, json={"name": "Equipment", "image": icon()}).raise_for_status().json()
    folder = library.library.folder(case)

    def populate(data):
        data["graph_components"] = [
            {**stamp, "id": f"{i:032x}", "name": f"Unit {i}"} for i in range(64)
        ]

    ws.mutate(folder, populate)
    assert client.post(url, json={"name": "One more", "image": icon()}).status_code == 400
    assert len(client.get(url).json()["components"]) == 64

    different = library.create_case("Detailed icons", "", "windows")["id"]
    dense = Image.frombytes("RGBA", (128, 128), random.Random(231).randbytes(128 * 128 * 4))
    stream = io.BytesIO()
    dense.save(stream, format="PNG")
    endpoint = f"/api/cases/{different}/graph/components"
    original = {"name": "Detailed asset", "image": image_url(stream.getvalue())}
    first = client.post(endpoint, json=original).raise_for_status().json()
    capacity = (2 * 1024 * 1024) // len(first["image"])
    assert 1 < capacity < 64
    ws.mutate(
        library.library.folder(different),
        lambda data: data.update(
            graph_components=[
                {**first, "id": f"{i:032x}", "name": f"Unit {i}"} for i in range(capacity)
            ]
        ),
    )
    assert client.post(endpoint, json=original).status_code == 400
    assert len(client.get(endpoint).json()["components"]) == capacity


def test_portable_import_rejects_noncanonical_images_and_dangling_components(host, tmp_path):
    client, library, case, base = host
    component = (
        client.post(base + "/components", json={"name": "Custom printer", "image": icon()})
        .raise_for_status()
        .json()
    )
    client.post(base + "/diagrams", json=diagram(component["id"])).raise_for_status()
    library.export_package(case)
    with zipfile.ZipFile(library.package_file(case)) as package:
        members = {part: package.read(part) for part in package.namelist()}
    workspace = "case-extra/workspace.json"
    assert workspace in members
    valid_bytes = base64.b64decode(component["image"].partition(",")[2])
    for number, replacement in enumerate(
        (
            [],
            [{**component, "image": icon("JPEG")}],
            [{**component, "image": icon(size=(32, 32), metadata=True)}],
            [{**component, "image": image_url(valid_bytes + b"Trailing data")}],
            [{**component, "image": image_url(valid_bytes[:-12])}],
            [component, component],
            [component, {**component, "id": "b" * 32, "name": "CUSTOM PRINTER"}],
        )
    ):
        data = json.loads(members[workspace])
        data["graph_components"] = replacement
        raw = json.dumps(data).encode()
        manifest = json.loads(members["manifest.json"])
        item = next(item for item in manifest["files"] if item["path"] == workspace)
        item.update(size=len(raw), sha256=hashlib.sha256(raw).hexdigest())
        damaged = tmp_path / f"case-{number}.zip"
        with zipfile.ZipFile(damaged, "w") as out:
            for name, value in {
                **members,
                workspace: raw,
                "manifest.json": json.dumps(manifest).encode(),
            }.items():
                out.writestr(name, value)
        with pytest.raises(ValueError):
            library.import_package(damaged)
    assert [item["id"] for item in library.cases()["cases"]] == [case]


def test_only_unused_components_in_the_current_case_can_be_removed(host):
    client, library, case, base = host
    component = (
        client.post(base + "/components", json={"name": "Spare", "image": icon()})
        .raise_for_status()
        .json()
    )
    key = component["id"]
    graph = client.post(base + "/diagrams", json=diagram(key)).raise_for_status().json()
    revision = ws.load(library.library.folder(case))["revision"]
    assert client.delete(base + "/components/" + key).status_code == 409
    assert ws.load(library.library.folder(case))["revision"] == revision
    other = library.create_case("Isolation", "", "windows")["id"]
    assert client.delete(f"/api/cases/{other}/graph/components/{key}").status_code == 404
    assert client.get(base + "/components").json() == {"components": [component]}
    client.post(base + "/diagrams", json={**graph, "nodes": []}).raise_for_status()
    assert client.delete(base + "/components/" + key).raise_for_status().json() == {"deleted": True}
    assert client.delete(base + "/components/" + key).status_code == 404
    assert client.get(base + "/components").json() == {"components": []}


def test_component_names_are_unique_within_each_case_and_can_match_a_builtin(host):
    client, library, case, base = host
    url = base + "/components"
    component = (
        client.post(url, json={"name": " printer ", "image": icon()}).raise_for_status().json()
    )
    revision = ws.load(library.library.folder(case))["revision"]
    rejected = client.post(url, json={"name": "PRINTER", "image": icon()})
    assert rejected.status_code == 400
    assert "name" in rejected.json()["detail"].lower()
    assert client.get(url).json() == {"components": [component]}
    assert ws.load(library.library.folder(case))["revision"] == revision
    other = library.create_case("Separate naming", "", "windows")["id"]
    client.post(
        f"/api/cases/{other}/graph/components", json={"name": "Printer", "image": icon()}
    ).raise_for_status()


def test_png_metadata_is_removed_before_pixel_decoding_and_palette_transparency_survives(
    host, monkeypatch
):
    client, _, _, base = host
    image = Image.new("P", (2, 1))
    image.putpalette([20, 50, 90, 40, 100, 160] + [0] * (256 * 3 - 6))
    image.putdata([0, 1])
    metadata = PngImagePlugin.PngInfo()
    metadata.add_text("Inventory", "Component source", zip=True)
    stream = io.BytesIO()
    image.save(stream, format="PNG", pnginfo=metadata, transparency=0, icc_profile=b"Profile note")

    parsed = []

    def observe(handler):
        def watch(*args):
            parsed.append(handler.__name__)
            return handler(*args)

        return watch

    for key in ("chunk_zTXt", "chunk_iCCP"):
        monkeypatch.setattr(
            PngImagePlugin.PngStream, key, observe(getattr(PngImagePlugin.PngStream, key))
        )
    stored = (
        client.post(
            base + "/components",
            json={"name": "Indexed icon", "image": image_url(stream.getvalue())},
        )
        .raise_for_status()
        .json()
    )
    with Image.open(io.BytesIO(base64.b64decode(stored["image"].partition(",")[2]))) as rebuilt:
        assert rebuilt.getpixel((0, 0)) == (20, 50, 90, 0)
        assert rebuilt.getpixel((1, 0)) == (40, 100, 160, 255)
        assert not rebuilt.info
    assert parsed == []


def test_component_save_rejects_an_oversized_serialized_workspace_without_replacing_it(
    host, monkeypatch
):
    client, library, case, base = host
    url = base + "/components"
    component = (
        client.post(url, json={"name": "Device A", "image": icon()}).raise_for_status().json()
    )
    path = ws.path_of(library.library.folder(case))
    original = path.read_bytes()
    proposed = json.loads(original)
    proposed["graph_components"].append({**component, "id": "a" * 32, "name": "Device B"})
    compact = len(json.dumps(proposed, ensure_ascii=False).encode())
    written = len(json.dumps(proposed, ensure_ascii=False, indent=2).encode())
    limit = (max(len(original), compact) + written) // 2
    assert len(original) < limit and compact < limit < written
    monkeypatch.setattr(ws, "MAX_BYTES", limit)
    response = client.post(url, json={"name": "Device B", "image": icon()})
    assert response.status_code == 400
    assert path.read_bytes() == original
    assert client.get(url).raise_for_status().json() == {"components": [component]}
