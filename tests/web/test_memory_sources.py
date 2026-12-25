import hashlib
import os
import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import PurePosixPath

import pytest
from fastapi.testclient import TestClient

from fireblade.core.case_package import export_package, import_package, verify_package
from fireblade.core.investigations import InvestigationLibrary
from fireblade.web import memory_sources
from fireblade.web.server import create_app

pytestmark = pytest.mark.skipif(os.name != "posix", reason="Memory acquisition uses POSIX storage")

PAYLOAD = b"memory evidence"
DIGEST = hashlib.sha256(PAYLOAD).hexdigest()


def test_streamed_source_reopens_with_public_identity(tmp_path):
    store = memory_sources.MemorySources(tmp_path)
    source = store.add_source(
        "capture.raw", "linux", iter((b"memory ", b"evidence")), expected_size=15
    )
    assert source["id"] == "61287ab26dad4d281ae61fc451d2a839849f8166e88ad680576c9ec3b53acc55"

    reopened = memory_sources.MemorySources(tmp_path)
    assert reopened.list_sources() == [source]
    assert reopened.get_source(source["id"]) == {
        "id": source["id"],
        "name": "capture.raw",
        "size": 15,
        "sha256": DIGEST,
        "os": "linux",
    }
    assert reopened.source_path(source["id"]).read_bytes() == PAYLOAD


def test_source_label_preserves_the_run_snapshot_and_repeat_acquisition(tmp_path):
    store = memory_sources.MemorySources(tmp_path)
    provenance = {
        "id": "a" * 64,
        "sha256": "b" * 64,
        "member": "nested/capture.raw",
        "index": 2,
        "format": "zip",
    }
    source = store.add_source("capture.raw", "linux", [PAYLOAD], archive=provenance)
    identity = store.analysis_source(source)

    labeled = store.set_source_label(source["id"], "  Production image  ")
    assert labeled == {**source, "label": "Production image"}
    assert store.analysis_source(source, previous=identity) == identity
    assert store.analysis_source(labeled, previous=identity) == identity
    assert store.get_source(source["id"]) == source
    assert store.add_source("capture.raw", "linux", [PAYLOAD], archive=provenance) == labeled
    assert store.list_sources() == [labeled]


@pytest.mark.parametrize("include_sources", [False, True])
def test_source_label_survives_a_portable_case(tmp_path, include_sources):
    library = InvestigationLibrary(tmp_path / "cases")
    case = library.create("Captured workstation")
    store = memory_sources.MemorySources(library.folder(case["id"]))
    source = store.add_source("capture.raw", "linux", [PAYLOAD])
    labeled = store.set_source_label(source["id"], "Workstation α")
    archive = tmp_path / "label.fireblade"
    export_package(
        library, case, [], -1, archive, include_case_files=True, include_sources=include_sources
    )
    files = {item["path"] for item in verify_package(archive)["files"]}
    assert f"case-extra/memory/sources/{source['id']}.json" in files
    assert all(".upload-staging" not in PurePosixPath(path).parts for path in files)

    app = create_app(tmp_path / "restored")
    target = app.state.library.library
    restored = import_package(target, archive)["case"]["id"]
    folder = target.folder(restored)
    prefix = f"/api/cases/{restored}/memory"
    endpoint = f"{prefix}/sources/{source['id']}"
    updated = {**source, "label": "Restored workstation"}
    with TestClient(app) as client:
        assert client.get(prefix).raise_for_status().json()["sources"] == [labeled]
        assert not (folder / ".upload-staging").exists()
        assert (
            client.patch(endpoint, json={"label": updated["label"]}).raise_for_status().json()
            == updated
        )
        assert client.patch(endpoint, json={"label": None}).raise_for_status().json() == source
        assert client.get(prefix).raise_for_status().json()["sources"] == [source]
        assert (
            client.patch(endpoint, json={"label": labeled["label"]}).raise_for_status().json()
            == labeled
        )
        assert client.get(prefix).raise_for_status().json()["sources"] == [labeled]

    reopened = memory_sources.MemorySources(folder)
    assert reopened.get_source(source["id"]) == source
    if include_sources:
        path = reopened.source_path(source["id"])
        assert hashlib.sha256(path.read_bytes()).hexdigest() == DIGEST == source["sha256"]
        assert reopened.analysis_source(labeled)[0] == path
    else:
        with pytest.raises(FileNotFoundError):
            reopened.source_path(source["id"])


def test_source_label_endpoint_is_case_scoped_and_preserves_the_acquisition_name(tmp_path):
    with TestClient(create_app(tmp_path / "cases")) as client:
        cases = [
            client.post("/api/cases", json={"name": name}).raise_for_status().json()["id"]
            for name in ("First", "Second")
        ]
        prefix, other = [f"/api/cases/{case}/memory" for case in cases]

        def acquire(url):
            return (
                client.post(
                    url + "/sources",
                    params={"name": "capture.raw", "os": "linux"},
                    headers={"content-type": "application/octet-stream"},
                    content=PAYLOAD,
                )
                .raise_for_status()
                .json()
            )

        source = acquire(prefix)
        item = f"/sources/{source['id']}"
        assert client.patch(other + item, json={"label": "Outside"}).status_code == 404
        assert acquire(other) == source
        labeled = (
            client.patch(prefix + item, json={"label": "  Workstation A  "})
            .raise_for_status()
            .json()
        )
        assert labeled == {**source, "label": "Workstation A"}
        for label in ("", "   ", "x" * 161, "hidden\x08text", "\nOther line"):
            assert client.patch(prefix + item, json={"label": label}).status_code == 400
        assert (
            client.patch(prefix + item, json={"label": None, "name": "other.raw"}).status_code
            == 422
        )
        assert client.get(prefix).raise_for_status().json()["sources"] == [labeled]
        assert client.get(other).raise_for_status().json()["sources"] == [source]
        assert client.patch(prefix + item, json={"label": None}).raise_for_status().json() == source
        assert client.delete(prefix + item).status_code == 204
        assert client.patch(prefix + item, json={"label": "Retired"}).status_code == 404
        assert client.get(prefix).raise_for_status().json()["sources"] == []


@pytest.mark.parametrize("hint", [{"expected_size": 14}, {"expected_sha256": "0" * 64}])
def test_bad_fingerprint_leaves_no_visible_source(tmp_path, hint):
    store = memory_sources.MemorySources(tmp_path)
    with pytest.raises(ValueError):
        store.add_source("capture.raw", "linux", [PAYLOAD], **hint)
    assert store.list_sources() == []
    assert not list(tmp_path.rglob("*.data"))


def test_interrupted_transfer_leaves_no_visible_source(tmp_path):
    def interrupted():
        yield b"memory "
        raise OSError("browser disconnected")

    store = memory_sources.MemorySources(tmp_path)
    with pytest.raises(OSError, match="disconnected"):
        store.add_source("capture.raw", "windows", interrupted())
    assert store.list_sources() == []
    assert not list(tmp_path.rglob("*.data"))


def test_concurrent_retries_keep_one_copy(tmp_path):
    def upload(_):
        return memory_sources.MemorySources(tmp_path).add_source("capture.raw", "linux", [PAYLOAD])

    with ThreadPoolExecutor(max_workers=2) as workers:
        first, second = workers.map(upload, range(2))

    assert first == second
    assert len(list(tmp_path.rglob("*.data"))) == 1
    assert memory_sources.MemorySources(tmp_path).list_sources() == [first]


def test_tampered_copy_is_unavailable_for_analysis(tmp_path):
    store = memory_sources.MemorySources(tmp_path)
    source = store.add_source("capture.raw", "linux", [PAYLOAD])
    path = store.source_path(source["id"])
    path.chmod(0o600)
    path.write_bytes(b"corrupt importe")
    with pytest.raises(ValueError, match="changed"):
        store.source_path(source["id"])
    assert store.list_sources() == [source]


def test_source_file_replaced_with_link_cannot_be_read(tmp_path):
    store = memory_sources.MemorySources(tmp_path)
    source = store.add_source("capture.raw", "linux", [PAYLOAD])
    path = store.source_path(source["id"])
    original = tmp_path / "other.raw"
    original.write_bytes(PAYLOAD)
    path.unlink()
    path.symlink_to(original)

    with pytest.raises(ValueError, match="link"):
        store.source_path(source["id"])


def test_store_rejects_link_in_parent_on_upload(tmp_path):
    case = tmp_path / "case"
    case.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (case / "evidence").symlink_to(outside, target_is_directory=True)
    store = memory_sources.MemorySources(case)

    with pytest.raises(ValueError, match="link"):
        store.add_source("capture.raw", "linux", [PAYLOAD])
    assert list(outside.iterdir()) == []
    assert store.list_sources() == []


def test_allowed_mounted_file_is_copied(tmp_path):
    case = tmp_path / "case"
    case.mkdir()
    root = tmp_path / "mounted"
    root.mkdir()
    disk_image = root / "capture.raw"
    disk_image.write_bytes(PAYLOAD)
    store = memory_sources.MemorySources(case, allowed_roots=(root,))

    source = store.add_path(disk_image, "windows")
    disk_image.unlink()
    assert store.source_path(source["id"]).read_bytes() == PAYLOAD


def test_mounted_source_cannot_escape_through_link_or_parent(tmp_path):
    case = tmp_path / "case"
    case.mkdir()
    root = tmp_path / "mounted"
    root.mkdir()
    outside = tmp_path / "forbidden.raw"
    outside.write_bytes(PAYLOAD)
    (root / "fake.raw").symlink_to(outside)
    store = memory_sources.MemorySources(case, allowed_roots=(root,))

    for path in (root / "fake.raw", root / ".." / outside.name, outside):
        with pytest.raises(ValueError):
            store.add_path(path, "linux")
    assert store.list_sources() == []


@pytest.mark.parametrize("os_family", ["windows", "linux"])
def test_configured_evidence_mount_is_an_opt_in_source_only(tmp_path, monkeypatch, os_family):
    monkeypatch.delenv("FIREBLADE_MEMORY_EVIDENCE_ROOT", raising=False)
    case = tmp_path / "case"
    case.mkdir()
    root = tmp_path / "evidence-mount"
    root.mkdir()
    capture = root / "capture.raw"
    capture.write_bytes(PAYLOAD)
    sibling = tmp_path / "evidence-mount-other" / "capture.raw"
    sibling.parent.mkdir()
    sibling.write_bytes(PAYLOAD)
    (root / "link.raw").symlink_to(sibling)

    with pytest.raises(ValueError, match="allowed mount"):
        memory_sources.MemorySources(case).add_path(capture, os_family)
    monkeypatch.setenv("FIREBLADE_MEMORY_EVIDENCE_ROOT", str(root))
    store = memory_sources.MemorySources(case)
    for outside in (sibling, root / "link.raw", root / ".." / sibling.parent.name / sibling.name):
        with pytest.raises(ValueError):
            store.add_path(outside, os_family)
    source = store.add_path(capture, os_family, expected_sha256=DIGEST)
    assert source["sha256"] == DIGEST
    assert source["os"] == os_family
    assert store.source_path(source["id"]).is_relative_to(case / "evidence")
    assert capture.read_bytes() == PAYLOAD
    assert sorted(path.name for path in root.iterdir()) == ["capture.raw", "link.raw"]

    capture.unlink()
    monkeypatch.delenv("FIREBLADE_MEMORY_EVIDENCE_ROOT")
    assert memory_sources.MemorySources(case).source_path(source["id"]).read_bytes() == PAYLOAD


@pytest.mark.parametrize("configured", ["relative/evidence", "/"])
def test_invalid_configured_evidence_root_does_not_authorize_paths(
    tmp_path, monkeypatch, configured
):
    case = tmp_path / "case"
    case.mkdir()
    outside = tmp_path / "outside.raw"
    outside.write_bytes(PAYLOAD)
    monkeypatch.setenv("FIREBLADE_MEMORY_EVIDENCE_ROOT", configured)
    with pytest.raises(ValueError, match="allowed mount"):
        memory_sources.MemorySources(case).add_path(outside, "windows")


def test_source_on_external_destination_is_reopened_only_when_attached(tmp_path):
    case = tmp_path / "case"
    case.mkdir()
    destination = tmp_path / "disk" / "case"
    destination.mkdir(parents=True)
    store = memory_sources.MemorySources(case, destinations={"SSD": destination})

    source = store.add_source("capture.raw", "linux", [PAYLOAD], destination="SSD")
    assert store.source_path(source["id"]).is_relative_to(destination)
    detached = memory_sources.MemorySources(case)
    assert detached.get_source(source["id"]) == source
    with pytest.raises(ValueError, match="destination"):
        detached.source_path(source["id"])


def test_source_removal_retires_the_case_copy_and_restores_the_receipt(tmp_path):
    library = InvestigationLibrary(tmp_path / "cases")
    case = library.create("Memory evidence")
    case_folder = library.folder(case["id"])
    mounted = tmp_path / "mounted"
    mounted.mkdir()
    acquisition = mounted / "acquisition.raw"
    acquisition.write_bytes(PAYLOAD)
    store = memory_sources.MemorySources(case_folder, allowed_roots=(mounted,))
    source = store.add_path(acquisition, "linux", expected_sha256=DIGEST)
    retained = store.add_source("different.raw", "linux", [b"another capture"])
    payload = store.source_path(source["id"])

    assert store.remove_source(source["id"]) == source
    assert not payload.exists()
    assert acquisition.read_bytes() == PAYLOAD
    assert store.list_sources() == [retained]
    with pytest.raises(FileNotFoundError):
        store.get_source(source["id"])

    archive = tmp_path / "case.fireblade-case"
    export_package(library, case, [], -1, archive, include_case_files=True, include_sources=True)
    target_library = InvestigationLibrary(tmp_path / "restored")
    restored = import_package(target_library, archive)["case"]
    reopened = memory_sources.MemorySources(target_library.folder(restored["id"]))
    assert reopened.list_sources() == [retained]
    assert reopened.remove_source(source["id"]) == source
    assert not tuple(reopened.case_folder.rglob(payload.name))
    assert reopened.add_source("acquisition.raw", "linux", [PAYLOAD]) == source
    assert reopened.source_path(source["id"]).read_bytes() == PAYLOAD


@pytest.mark.parametrize("substitution", ["changed", "symlink", "hardlink", "missing"])
def test_source_removal_requires_the_verified_case_copy(tmp_path, substitution):
    store = memory_sources.MemorySources(tmp_path / "case")
    source = store.add_source("acquisition.raw", "windows", [PAYLOAD])
    payload = store.source_path(source["id"])
    outside = tmp_path / "original.raw"
    outside.write_bytes(PAYLOAD)
    payload.unlink()
    if substitution == "changed":
        payload.write_bytes(b"corrupt importe")
    elif substitution == "symlink":
        payload.symlink_to(outside)
    elif substitution == "hardlink":
        payload.hardlink_to(outside)

    with pytest.raises((ValueError, FileNotFoundError)):
        store.remove_source(source["id"])
    assert store.list_sources() == [source]
    assert outside.read_bytes() == PAYLOAD


def test_source_on_external_destination_cannot_be_removed_while_detached(tmp_path):
    case = tmp_path / "case"
    destination = tmp_path / "disk" / "case"
    destination.mkdir(parents=True)
    store = memory_sources.MemorySources(case, destinations={"SSD": destination})
    source = store.add_source("capture.raw", "linux", [PAYLOAD], destination="SSD")
    payload = store.source_path(source["id"])
    detached = memory_sources.MemorySources(case)

    with pytest.raises(ValueError, match="destination"):
        detached.remove_source(source["id"])
    assert detached.get_source(source["id"]) == source
    assert payload.read_bytes() == PAYLOAD

    assert store.remove_source(source["id"]) == source
    assert not payload.exists()
    assert detached.remove_source(source["id"]) == source


def test_source_removal_recovers_after_unlink_of_locally_restored_destination(
    tmp_path, monkeypatch
):
    library = InvestigationLibrary(tmp_path / "cases")
    case = library.create("Memory on attached storage")
    destination = tmp_path / "disk" / case["id"]
    destination.mkdir(parents=True)
    store = memory_sources.MemorySources(
        library.folder(case["id"]), destinations={"SSD": destination}
    )
    source = store.add_source("capture.raw", "linux", [PAYLOAD], destination="SSD")

    archive = tmp_path / "case.fireblade-case"
    export_package(
        library,
        case,
        [],
        -1,
        archive,
        include_case_files=True,
        include_sources=True,
        external_folders=(("SSD", destination),),
    )
    target_library = InvestigationLibrary(tmp_path / "restored")
    restored = import_package(target_library, archive)["case"]
    restored_folder = target_library.folder(restored["id"])
    reopened = memory_sources.MemorySources(restored_folder)
    restored_copy = reopened.source_path(source["id"])
    move_receipt = reopened._move_receipt

    def interrupt_final_receipt(directory, identifier, old, new):
        if new == "removed":
            raise OSError("interrupted")
        move_receipt(directory, identifier, old, new)

    with monkeypatch.context() as patch:
        patch.setattr(reopened, "_move_receipt", interrupt_final_receipt)
        with pytest.raises(OSError, match="interrupted"):
            reopened.remove_source(source["id"])

    assert not restored_copy.exists()
    assert store.source_path(source["id"]).read_bytes() == PAYLOAD
    assert memory_sources.MemorySources(restored_folder).remove_source(source["id"]) == source


def test_portable_store_reopens_metadata_before_raw_bytes_are_restored(tmp_path):
    original = tmp_path / "case"
    original.mkdir()
    store = memory_sources.MemorySources(original)
    source = store.add_source("capture.raw", "linux", [PAYLOAD])
    portable = tmp_path / "restored" / "case-extra"
    portable.mkdir(parents=True)
    shutil.copytree(original / "memory", portable / "memory")

    reopened = memory_sources.MemorySources(portable.parent)
    assert reopened.list_sources() == [source]
    with pytest.raises(FileNotFoundError):
        reopened.source_path(source["id"])

    shutil.copytree(original / "evidence", portable / "evidence")
    assert reopened.source_path(source["id"]).read_bytes() == PAYLOAD


def test_symbols_stay_in_case_with_their_volatility_suffix(tmp_path):
    store = memory_sources.MemorySources(tmp_path)
    payload = b'{"metadata": {"linux": {"banner": "Zm9v"}}, "symbols": {}}'
    symbols = store.add_symbols(
        "qualification.json", "linux", [payload], expected_size=len(payload)
    )

    reopened = memory_sources.MemorySources(tmp_path)
    assert reopened.list_symbols() == [symbols]
    assert reopened.get_symbols(symbols["id"]) == symbols
    path = reopened.symbol_path(symbols["id"])
    assert path.suffix == ".json"
    assert path.read_bytes() == payload
    assert reopened.list_sources() == []


@pytest.mark.parametrize(
    "name", ["../escape.json", r"..\escape.json", "plugin.py", "linux.json.zip"]
)
def test_symbol_names_cannot_escape_or_load_unapproved_formats(tmp_path, name):
    store = memory_sources.MemorySources(tmp_path)
    with pytest.raises(ValueError):
        store.add_symbols(name, "linux", [b"{}"])
    assert store.list_symbols() == []


def test_removed_symbol_receipt_survives_case_package_without_payload(tmp_path):
    library = InvestigationLibrary(tmp_path / "cases")
    case = library.create("Memory symbols")
    store = memory_sources.MemorySources(library.folder(case["id"]))
    removed = store.add_symbols("unneeded.json.xz", "windows", [b"unneeded symbols"])
    retained = store.add_symbols("retained.json", "windows", [b"different symbols"])
    payload = store.symbol_path(removed["id"])

    assert store.remove_symbol(removed["id"]) == removed
    assert not payload.exists()
    assert store.list_symbols() == [retained]
    with pytest.raises(FileNotFoundError):
        store.symbol_path(removed["id"])

    archive = tmp_path / "case.fireblade-case"
    export_package(library, case, [], -1, archive, include_case_files=True, include_sources=True)
    restored_library = InvestigationLibrary(tmp_path / "restored")
    restored = import_package(restored_library, archive)["case"]
    reopened = memory_sources.MemorySources(restored_library.folder(restored["id"]))
    assert reopened.list_symbols() == [retained]
    assert reopened.remove_symbol(removed["id"]) == removed
    assert not tuple(reopened.case_folder.rglob(payload.name))


@pytest.mark.parametrize("substitution", ["changed", "symlink", "hardlink"])
def test_remove_symbol_requires_an_intact_case_owned_file(tmp_path, substitution):
    store = memory_sources.MemorySources(tmp_path / "case")
    symbol = store.add_symbols("kernel.json", "linux", [b"kernel symbols"])
    payload = store.symbol_path(symbol["id"])
    outside = tmp_path / "outside.json"
    outside.write_bytes(b"kernel symbols")
    payload.unlink()
    if substitution == "changed":
        payload.write_bytes(b"kernel invalid")
    elif substitution == "symlink":
        payload.symlink_to(outside)
    else:
        payload.hardlink_to(outside)

    with pytest.raises(ValueError):
        store.remove_symbol(symbol["id"])
    assert store.list_symbols() == [symbol]
    assert payload.exists()
    assert outside.read_bytes() == b"kernel symbols"


def test_reimporting_a_removed_symbol_reactivates_the_same_identity(tmp_path):
    store = memory_sources.MemorySources(tmp_path)
    symbol = store.add_symbols("kernel.json", "linux", [b"kernel symbols"])
    store.remove_symbol(symbol["id"])

    assert store.add_symbols("kernel.json", "linux", [b"kernel symbols"]) == symbol
    assert store.list_symbols() == [symbol]
    payload = store.symbol_path(symbol["id"])
    assert payload.read_bytes() == b"kernel symbols"
    assert store.remove_symbol(symbol["id"]) == symbol
    assert not payload.exists()


def test_remove_symbol_retries_payload_cleanup_after_interruption(tmp_path, monkeypatch):
    store = memory_sources.MemorySources(tmp_path)
    symbol = store.add_symbols("kernel.json", "linux", [b"kernel symbols"])
    payload = store.symbol_path(symbol["id"])
    unlink = memory_sources.os.unlink

    def interrupt_payload_cleanup(name, *, dir_fd=None):
        if name == payload.name:
            raise OSError("interrupted")
        unlink(name, dir_fd=dir_fd)

    with monkeypatch.context() as patch:
        patch.setattr(memory_sources.os, "unlink", interrupt_payload_cleanup)
        with pytest.raises(OSError, match="interrupted"):
            store.remove_symbol(symbol["id"])

    reopened = memory_sources.MemorySources(tmp_path)
    assert reopened.list_symbols() == []
    assert payload.exists()
    assert reopened.remove_symbol(symbol["id"]) == symbol
    assert not payload.exists()


def test_symbol_listing_survives_removal_during_inventory(tmp_path, monkeypatch):
    store = memory_sources.MemorySources(tmp_path)
    symbol = store.add_symbols("kernel.json", "linux", [b"kernel symbols"])
    writer = memory_sources.MemorySources(tmp_path)
    read_receipt = store._read_receipt

    def remove_before_reading(base, kind, identifier, state):
        writer.remove_symbol(identifier)
        return read_receipt(base, kind, identifier, state)

    monkeypatch.setattr(store, "_read_receipt", remove_before_reading)
    assert store.list_symbols() == []
    with pytest.raises(FileNotFoundError):
        writer.symbol_path(symbol["id"])


def test_remove_symbol_rejects_an_id_owned_by_another_case(tmp_path):
    owner = memory_sources.MemorySources(tmp_path / "owner")
    other = memory_sources.MemorySources(tmp_path / "other")
    symbol = owner.add_symbols("kernel.json", "windows", [b"owned symbols"])
    with pytest.raises(FileNotFoundError):
        other.remove_symbol(symbol["id"])
    assert owner.symbol_path(symbol["id"]).read_bytes() == b"owned symbols"


def test_upload_resumes_at_acknowledged_offset_after_reopen(tmp_path):
    store = memory_sources.MemorySources(tmp_path)
    token = store.begin_upload("capture.raw", "linux", len(PAYLOAD), expected_sha256=DIGEST)["id"]
    assert store.write_upload(token, 0, [PAYLOAD[:7]])["offset"] == 7
    assert store.list_sources() == []

    reopened = memory_sources.MemorySources(tmp_path)
    assert reopened.get_upload(token)["offset"] == 7
    with pytest.raises(memory_sources.UploadOffsetConflict) as conflict:
        reopened.write_upload(token, 6, [PAYLOAD[6:]])
    assert conflict.value.expected_offset == 7
    assert reopened.write_upload(token, 7, [PAYLOAD[7:]])["offset"] == len(PAYLOAD)
    source = reopened.complete_upload(token)
    assert reopened.source_path(source["id"]).read_bytes() == PAYLOAD
    assert store.complete_upload(token) == source
    assert store.get_upload(token)["source"] == source
    assert len(list(tmp_path.rglob("*.data"))) == 1


def test_upload_completion_retries_removal_of_the_staging_link(tmp_path, monkeypatch):
    store = memory_sources.MemorySources(tmp_path)
    token = store.begin_upload("capture.raw", "linux", len(PAYLOAD))["id"]
    store.write_upload(token, 0, [PAYLOAD])
    unlink = memory_sources.os.unlink

    def interrupted(path, *args, **kwargs):
        if path == token + ".upload":
            raise OSError("temporary staging cleanup failure")
        return unlink(path, *args, **kwargs)

    with monkeypatch.context() as disabled:
        disabled.setattr(memory_sources.os, "unlink", interrupted)
        with pytest.raises(OSError, match="temporary staging cleanup failure"):
            store.complete_upload(token)
    source = store.get_upload(token)["source"]
    payload = store.source_path(source["id"])
    assert payload.stat().st_nlink == 2
    assert store.complete_upload(token) == source
    assert not list(tmp_path.rglob(token + ".upload"))
    assert payload.stat().st_nlink == 1
    assert store.remove_source(source["id"]) == source


def test_interrupted_chunk_rolls_back_to_previous_offset(tmp_path):
    def interrupted():
        yield PAYLOAD[7:]
        raise OSError("browser disconnected")

    store = memory_sources.MemorySources(tmp_path)
    token = store.begin_upload("capture.raw", "windows", len(PAYLOAD))["id"]
    store.write_upload(token, 0, [PAYLOAD[:7]])
    with pytest.raises(OSError, match="disconnected"):
        store.write_upload(token, 7, interrupted())
    assert store.get_upload(token)["offset"] == 7
    with pytest.raises(ValueError, match="incomplete"):
        store.complete_upload(token)
    store.write_upload(token, 7, [PAYLOAD[7:]])
    assert store.complete_upload(token)["sha256"] == DIGEST


def test_wrong_upload_hash_cannot_publish_and_can_be_discarded(tmp_path):
    store = memory_sources.MemorySources(tmp_path)
    token = store.begin_upload("capture.raw", "linux", len(PAYLOAD), expected_sha256="0" * 64)["id"]
    store.write_upload(token, 0, [PAYLOAD])
    with pytest.raises(ValueError, match="SHA-256"):
        store.complete_upload(token)
    assert store.list_sources() == []
    store.abort_upload(token)
    with pytest.raises(FileNotFoundError):
        store.get_upload(token)


def test_upload_status_and_delete_respond_during_sha_verification(tmp_path, monkeypatch):
    from threading import Event

    from fastapi.testclient import TestClient

    from fireblade.web.server import create_app

    digest = memory_sources.hashlib.file_digest
    started = Event()
    release = Event()

    def slow_sha(stream, algorithm):
        started.set()
        assert release.wait(8), "The upload verification did not receive its release signal."
        return digest(stream, algorithm)

    with TestClient(create_app(tmp_path / "cases")) as client, ThreadPoolExecutor(3) as threads:
        case_id = client.post("/api/cases", json={"name": "Verifying memory upload"}).json()["id"]
        uploads = f"/api/cases/{case_id}/memory/uploads"
        upload = client.post(
            uploads, json={"name": "capture.raw", "os": "linux", "size": len(PAYLOAD)}
        )
        endpoint = f"{uploads}/{upload.raise_for_status().json()['id']}"
        client.put(
            f"{endpoint}/chunks/0",
            content=PAYLOAD,
            headers={"content-type": "application/octet-stream"},
        ).raise_for_status()

        monkeypatch.setattr(memory_sources.hashlib, "file_digest", slow_sha)
        completion = threads.submit(client.post, f"{endpoint}/complete")
        try:
            assert started.wait(3)
            status = (
                threads.submit(client.get, endpoint).result(timeout=2).raise_for_status().json()
            )
            assert status["offset"] == len(PAYLOAD) and "source" not in status
            assert threads.submit(client.delete, endpoint).result(timeout=2).status_code == 409
            assert client.get("/health").status_code == 200
        finally:
            release.set()
        assert completion.result(timeout=3).raise_for_status().json()["sha256"] == DIGEST
        assert client.get(endpoint).json()["source"]["sha256"] == DIGEST


def test_concurrent_chunks_cannot_acknowledge_the_same_offset(tmp_path):
    store = memory_sources.MemorySources(tmp_path)
    token = store.begin_upload("capture.raw", "linux", len(PAYLOAD))["id"]

    def upload(_):
        reopened = memory_sources.MemorySources(tmp_path)
        try:
            return reopened.write_upload(token, 0, [PAYLOAD])["offset"]
        except memory_sources.UploadOffsetConflict as exc:
            return -exc.expected_offset

    with ThreadPoolExecutor(max_workers=2) as workers:
        assert sorted(workers.map(upload, range(2))) == [-len(PAYLOAD), len(PAYLOAD)]
    assert store.complete_upload(token)["sha256"] == DIGEST
