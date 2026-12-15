import hashlib
import shutil
from concurrent.futures import ThreadPoolExecutor

import pytest

from fireblade.web import memory_sources

PAYLOAD = b"memory evidence"
DIGEST = hashlib.sha256(PAYLOAD).hexdigest()


def test_streamed_source_reopens_with_public_identity(tmp_path):
    store = memory_sources.MemorySources(tmp_path)
    source = store.add_source(
        "capture.raw", "linux", iter((b"memory ", b"evidence")), expected_size=15
    )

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
