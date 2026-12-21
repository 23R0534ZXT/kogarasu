"""Portable recovery packages, plus Host API checks requiring its POSIX store."""

import hashlib
import json
import os
import shutil
import time
import zipfile

import pytest

from fireblade.core.case_package import export_package, import_package, verify_package
from fireblade.core.investigations import InvestigationLibrary

POSIX_HOST_STORE = pytest.mark.skipif(
    os.name != "posix", reason="Host recovery API uses secure POSIX storage in its Linux container"
)

RUN_ID = "a" * 32


def make_run(folder, source, status="complete"):
    run = folder / "recovery" / RUN_ID
    output = run / "recovered.timeline"
    output.parent.mkdir(parents=True)
    output.write_bytes(b"recovered evidence, not an analysis database\x00\xff")
    companion = run / "case.json"
    companion.write_bytes(b"a recovered file can have a reserved application filename")
    manifest = {
        "version": 1,
        "id": RUN_ID,
        "status": status,
        "operation": "deleted",
        "source": {
            "path": str(source),
            "image_type": "ewf",
            "segments": [
                {
                    "path": str(source),
                    "size": source.stat().st_size,
                    "sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
                }
            ],
        },
        "files": [
            {
                "id": f"{index:032x}",
                "name": path.name,
                "path": path.relative_to(run).as_posix(),
                "method": "deleted",
                "status": "recovered",
                "size": path.stat().st_size,
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "original_path": "/deleted/" + path.name,
                "inode": "12",
            }
            for index, path in enumerate((output, companion))
        ],
        "warnings": ["The run stopped at its configured file limit."]
        if status == "partial"
        else [],
    }
    receipt = json.dumps(manifest, indent=2).encode()
    (run / "manifest.json").write_bytes(receipt)
    return (
        run,
        receipt,
        {entry["path"]: (run / entry["path"]).read_bytes() for entry in manifest["files"]},
    )


@pytest.mark.parametrize("status", ["complete", "partial"])
def test_portable_round_trip_preserves_recovery_outputs_and_historical_source(tmp_path, status):
    library = InvestigationLibrary(tmp_path / "cases")
    data = library.create("Recovered files")
    folder = library.folder(data["id"])
    source = tmp_path / "external" / "capture.E01"
    source.parent.mkdir()
    source.write_bytes(b"external acquired image is not implicitly transported")
    run, receipt, outputs = make_run(folder, source, status)
    archive = tmp_path / "recovery.fireblade-case"

    export_package(library, data, [], -1, archive, include_case_files=True, include_sources=True)
    members = {entry["path"] for entry in verify_package(archive)["files"]}
    base = f"case-extra/recovery/{RUN_ID}"
    assert base + "/manifest.json" in members
    assert {base + "/" + path for path in outputs} <= members
    assert not any(path.endswith("capture.E01") for path in members)

    # A portable handoff must work after the sender and its evidence mount disappear.
    source.unlink()
    shutil.rmtree(run)
    target = InvestigationLibrary(tmp_path / "restored")
    restored = import_package(target, archive)["case"]
    restored_folder = target.folder(restored["id"])
    received = restored_folder / "recovery" / RUN_ID
    assert (received / "manifest.json").read_bytes() == receipt
    manifest = json.loads((received / "manifest.json").read_bytes())
    assert manifest["status"] == status
    assert manifest["source"]["path"] == str(source)
    assert manifest["source"]["segments"][0]["path"] == str(source)
    assert not source.exists()
    for entry in manifest["files"]:
        content = (received / entry["path"]).read_bytes()
        assert content == outputs[entry["path"]]
        assert hashlib.sha256(content).hexdigest() == entry["sha256"]

    # A second transfer must not bury results in successive case-extra directories.
    second = tmp_path / "second.fireblade-case"
    export_package(target, restored, [], -1, second, include_case_files=True)
    final_library = InvestigationLibrary(tmp_path / "final")
    final = import_package(final_library, second)["case"]
    final_run = final_library.folder(final["id"]) / "recovery" / RUN_ID
    assert (final_run / "manifest.json").read_bytes() == receipt
    assert (final_run / "recovered.timeline").read_bytes() == outputs["recovered.timeline"]


@pytest.mark.parametrize("prefix", ["", "case-extra/"])
def test_portable_export_omits_recovery_staging(tmp_path, prefix):
    library = InvestigationLibrary(tmp_path / "cases")
    data = library.create("Interrupted recovery staging")
    folder = library.folder(data["id"])
    recovery = folder / prefix / "recovery"
    staging = recovery / ("." + "b" * 32 + ".tmp")
    staging.mkdir(parents=True)
    (staging / "manifest.json").write_text('{"status":"running"}')
    (staging / "unfinished.bin").write_bytes(b"unpublished bytes")
    archive = tmp_path / "without-staging.fireblade-case"

    export_package(library, data, [], -1, archive, include_case_files=True)

    members = {entry["path"] for entry in verify_package(archive)["files"]}
    assert not any("." + "b" * 32 + ".tmp" in path for path in members)


@pytest.mark.parametrize("same_size", [False, True])
def test_portable_export_rejects_changed_recovery_output(tmp_path, same_size):
    library = InvestigationLibrary(tmp_path / "cases")
    data = library.create("Changed recovery output")
    source = tmp_path / "capture.raw"
    source.write_bytes(b"acquired image")
    run, _receipt, _outputs = make_run(library.folder(data["id"]), source)
    output = run / "case.json"
    output.write_bytes(b"x" * output.stat().st_size if same_size else b"tampered output")

    with pytest.raises(ValueError):
        export_package(
            library, data, [], -1, tmp_path / "changed.fireblade-case", include_case_files=True
        )


@pytest.mark.parametrize("change", ["path", "sha256", "missing"])
def test_portable_import_rejects_invalid_recovery_references(tmp_path, change):
    library = InvestigationLibrary(tmp_path / "cases")
    data = library.create("Invalid recovery reference")
    source = tmp_path / "capture.raw"
    source.write_bytes(b"acquired image")
    make_run(library.folder(data["id"]), source)
    original = tmp_path / "original.fireblade-case"
    export_package(library, data, [], -1, original, include_case_files=True)
    with zipfile.ZipFile(original) as archive:
        content = {name: archive.read(name) for name in archive.namelist()}
    member = f"case-extra/recovery/{RUN_ID}/manifest.json"
    receipt = json.loads(content[member])
    receipt["files"][0]["path" if change != "sha256" else "sha256"] = {
        "path": "../outside.bin",
        "sha256": "0" * 64,
        "missing": "files/missing.bin",
    }[change]
    content[member] = json.dumps(receipt).encode()
    package_manifest = json.loads(content["manifest.json"])
    for item in package_manifest["files"]:
        if item["path"] == member:
            item.update(
                size=len(content[member]), sha256=hashlib.sha256(content[member]).hexdigest()
            )
    content["manifest.json"] = json.dumps(package_manifest).encode()
    invalid = tmp_path / "invalid.fireblade-case"
    with zipfile.ZipFile(invalid, "w") as archive:
        for name, value in content.items():
            archive.writestr(name, value)

    # ZIP and package hashes are valid; recovery's own references must still be checked.
    verify_package(invalid)
    target = InvestigationLibrary(tmp_path / "restored")
    with pytest.raises(ValueError):
        import_package(target, invalid)
    assert not list(target.root.glob("*/case.json"))


def corrupt_schema(record, corruption):
    if corruption == "nested-path":
        record["files"][0]["path"] = "nested/" + record["files"][0]["path"]
    elif corruption == "missing-run-id":
        record.pop("id")
    elif corruption == "missing-version":
        record.pop("version")
    elif corruption == "wrong-version":
        record["version"] = 2
    elif corruption == "invalid-file-id":
        record["files"][0]["id"] = "invalid"
    elif corruption == "numeric-file-id":
        record["files"][0]["id"] = int("1" * 32)
    elif corruption == "duplicate-file-id":
        record["files"][1]["id"] = record["files"][0]["id"]
    elif corruption == "missing-name":
        record["files"][0].pop("name")
    elif corruption == "nontext-method":
        record["files"][0]["method"] = 3
    elif corruption == "oversized-status":
        record["files"][0]["status"] = "x" * 4097
    elif corruption == "top-status-list":
        record["status"] = []
    elif corruption == "top-status-long":
        record["status"] = "x" * 101
    elif corruption == "created-list":
        record["created"] = []
    elif corruption == "created-long":
        record["created"] = "x" * 101
    elif corruption == "finished-dict":
        record["finished"] = {}
    elif corruption == "source-list":
        record["source"] = []
    elif corruption == "source-path-list":
        record["source"]["path"] = []
    elif corruption == "source-path-long":
        record["source"]["path"] = "x" * 4097
    elif corruption == "warnings-text":
        record["warnings"] = "invalid"
    elif corruption == "warnings-item":
        record["warnings"] = [3]
    elif corruption == "error-list":
        record["error"] = []
    else:
        raise AssertionError(corruption)


@pytest.mark.parametrize(
    "direction", ["export", "import", pytest.param("api", marks=POSIX_HOST_STORE, id="api")]
)
@pytest.mark.parametrize(
    "corruption",
    [
        "nested-path",
        "missing-run-id",
        "missing-version",
        "wrong-version",
        "invalid-file-id",
        "numeric-file-id",
        "duplicate-file-id",
        "missing-name",
        "nontext-method",
        "oversized-status",
        "top-status-list",
        "top-status-long",
        "created-list",
        "created-long",
        "finished-dict",
        "source-list",
        "source-path-list",
        "source-path-long",
        "warnings-text",
        "warnings-item",
        "error-list",
    ],
)
def test_portable_rejects_recovery_schema_that_host_cannot_read(tmp_path, direction, corruption):
    library = InvestigationLibrary(tmp_path / "cases")
    data = library.create("Malformed recovery schema")
    source = tmp_path / "capture.raw"
    source.write_bytes(b"acquired image")
    run, receipt, _outputs = make_run(library.folder(data["id"]), source)
    record = json.loads(receipt)
    old_output = record["files"][0]["path"]
    archive = tmp_path / "schema.fireblade-case"
    if direction == "api":
        from fastapi.testclient import TestClient

        from fireblade.web.server import create_app

        corrupt_schema(record, corruption)
        (run / "manifest.json").write_text(json.dumps(record))
        with TestClient(create_app(library.root), raise_server_exceptions=False) as client:
            base = f"/api/cases/{data['id']}/recovery"
            response = client.get(base + f"/{RUN_ID}/manifest")
            assert response.status_code == 400, response.text
            listing = client.get(base).raise_for_status().json()
            assert listing["runs"][0]["status"] == "unavailable"
        return
    if direction == "export":
        corrupt_schema(record, corruption)
        (run / "manifest.json").write_text(json.dumps(record))
        if corruption == "nested-path":
            nested = run / record["files"][0]["path"]
            nested.parent.mkdir()
            (run / old_output).rename(nested)
        with pytest.raises(ValueError):
            export_package(library, data, [], -1, archive, include_case_files=True)
        assert not archive.exists()
        return

    export_package(library, data, [], -1, archive, include_case_files=True)
    with zipfile.ZipFile(archive) as package:
        contents = {name: package.read(name) for name in package.namelist()}
    base = f"case-extra/recovery/{RUN_ID}/"
    corrupt_schema(record, corruption)
    contents[base + "manifest.json"] = json.dumps(record).encode()
    package_manifest = json.loads(contents["manifest.json"])
    if corruption == "nested-path":
        old, new = base + old_output, base + record["files"][0]["path"]
        contents[new] = contents.pop(old)
        for item in package_manifest["files"]:
            if item["path"] == old:
                item["path"] = new
        for path, member in package_manifest["relocation"].items():
            if member == old:
                package_manifest["relocation"][path] = new
    for item in package_manifest["files"]:
        if item["path"] == base + "manifest.json":
            encoded = contents[item["path"]]
            item.update(size=len(encoded), sha256=hashlib.sha256(encoded).hexdigest())
    contents["manifest.json"] = json.dumps(package_manifest).encode()
    invalid = tmp_path / "invalid-schema.fireblade-case"
    with zipfile.ZipFile(invalid, "w") as package:
        for name, value in contents.items():
            package.writestr(name, value)
    verify_package(invalid)
    target = InvestigationLibrary(tmp_path / "restored")
    with pytest.raises(ValueError):
        import_package(target, invalid)
    assert not list(target.root.glob("*/case.json"))


@POSIX_HOST_STORE
def test_portable_transfer_retains_interrupted_receipt_without_claiming_completion(tmp_path):
    from fastapi.testclient import TestClient

    from fireblade.web.server import create_app

    library = InvestigationLibrary(tmp_path / "cases")
    data = library.create("Interrupted recovery")
    source = tmp_path / "capture.raw"
    source.write_bytes(b"acquired image")
    run, receipt, _outputs = make_run(library.folder(data["id"]), source, "running")
    record = json.loads(receipt)
    record["files"] = []  # An interrupted worker has not published its staged files.
    receipt = json.dumps(record).encode()
    (run / "manifest.json").write_bytes(receipt)
    archive = tmp_path / "interrupted.fireblade-case"
    export_package(library, data, [], -1, archive, include_case_files=True)
    source.unlink()

    app = create_app(tmp_path / "restored")
    with TestClient(app) as client:
        imported = import_package(app.state.library.library, archive)["case"]
        base = f"/api/cases/{imported['id']}/recovery/{RUN_ID}"
        displayed = client.get(base + "/manifest").raise_for_status().json()
        assert displayed["status"] == "interrupted"
        persisted = app.state.library.library.folder(imported["id"]) / "recovery" / RUN_ID
        assert (persisted / "manifest.json").read_bytes() == receipt


@POSIX_HOST_STORE
def test_real_carving_remains_downloadable_after_portable_transfer_without_source(tmp_path):
    from fastapi.testclient import TestClient

    from fireblade.web.server import create_app

    candidate = b"%PDF-1.7\nSynthetic carving candidate, not a validated document.\n%%EOF"
    source = tmp_path / "external.raw"
    source.write_bytes(b"prefix" + candidate + b"suffix")
    archive = tmp_path / "real-carving.fireblade-case"
    app = create_app(tmp_path / "cases")
    with TestClient(app) as client:
        identifier = client.post("/api/cases", json={"name": "Real carving"}).json()["id"]
        response = client.post(
            f"/api/cases/{identifier}/tasks",
            json={"kind": "recovery", "params": {"source": str(source), "operation": "carve"}},
        ).raise_for_status()
        job = response.json()["job"]
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            task = client.get(f"/api/tasks/{job}").raise_for_status().json()
            if task["status"] not in ("running", "cancelling"):
                break
            time.sleep(0.01)
        assert task["status"] == "done", task
        run = task["result"]["id"]
        receipt = (
            client.get(f"/api/cases/{identifier}/recovery/{run}/manifest").raise_for_status().json()
        )
        assert receipt["files"][0]["status"] == "candidate"
        library = app.state.library.library
        export_package(
            library,
            library.read(identifier),
            [],
            -1,
            archive,
            include_case_files=True,
            include_sources=True,
        )

    source.unlink()
    restored_app = create_app(tmp_path / "restored")
    with TestClient(restored_app) as client:
        restored = import_package(restored_app.state.library.library, archive)["case"]
        base = f"/api/cases/{restored['id']}/recovery/{run}"
        received = client.get(base + "/manifest").raise_for_status().json()
        assert received == receipt
        entry = received["files"][0]
        response = client.get(base + f"/files/{entry['id']}/download").raise_for_status()
        assert response.content == candidate
        assert hashlib.sha256(response.content).hexdigest() == entry["sha256"]
        assert "attachment" in response.headers["content-disposition"]
