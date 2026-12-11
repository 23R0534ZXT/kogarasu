import hashlib
import threading
from collections import Counter
from pathlib import Path

import pytest

from fireblade.core import generic_files
from fireblade.core.collection import Collection, ToolPack
from fireblade.core.errors import OperationCancelled, cancellation_scope


@pytest.mark.parametrize("pe_offset", [None, 96, 6000])
def test_inventory_row_hash_and_pe_fields_share_the_same_open_file(
    tmp_path, monkeypatch, pe_offset
):
    path = tmp_path / "unnamed.bin"
    payload = bytearray(7000)
    if pe_offset:
        payload[:2] = b"MZ"
        payload[0x3C:0x40] = pe_offset.to_bytes(4, "little")
        payload[pe_offset : pe_offset + 8] = b"PE\0\0\x64\x86\x03\0"
    path.write_bytes(payload)
    original_open = Path.open
    reads = []

    def observe(file, *args, **kwargs):
        if file == path:
            reads.append(file)
        return original_open(file, *args, **kwargs)

    monkeypatch.setattr(Path, "open", observe)
    row = generic_files.inventory_row(path)
    assert row["SHA-256"] == hashlib.sha256(payload).hexdigest()
    assert row["Type"] == ("PE executable or library" if pe_offset else "binary")
    if pe_offset:
        assert row["Sections"] == "3"
    assert len(reads) == 1


def test_inventory_shares_one_prefix_and_preserves_input_order(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    binaries = [source / f"part-{i}.bin" for i in reversed(range(20))]
    for path in binaries:
        path.write_bytes(b"\x00\x01" * 24)
    pe = bytearray(384)
    pe[:2] = b"MZ"
    pe[0x3C:0x40] = (96).to_bytes(4, "little")
    pe[96:100] = b"PE\0\0"
    binaries[1].write_bytes(pe)
    dedicated = source / "renamed.bin"
    dedicated.write_bytes(b"ElfFile\0" + b"\0" * 32)
    text = source / "content.txt"
    text.write_text("test text\n")
    unreadable = source / "unavailable.bin"
    unreadable.touch()
    paths = [dedicated, *binaries[:5], text, unreadable, *binaries[5:]]
    pending = [(path, {"path": str(path)}) for path in paths]
    original = Path.open
    counts = Counter()
    threads = set()
    lock = threading.Lock()
    second = threading.Event()

    def observe(path, *args, **kwargs):
        if path == unreadable:
            raise PermissionError("test evidence unavailable")
        if path in binaries:
            with lock:
                counts[path] += 1
                threads.add(threading.get_ident())
                if len(threads) > 1:
                    second.set()
            if path == binaries[0]:
                second.wait(0.3)
        return original(path, *args, **kwargs)

    listed = []

    class Routed(Exception):
        pass

    def capture(members, *args, **kwargs):
        listed.extend(members)
        raise Routed()

    job = Collection(source, tmp_path / "out", ToolPack(tmp_path / "tools"))
    job.read_everything = True
    monkeypatch.setattr(job, "workers", lambda: 3)
    monkeypatch.setattr(generic_files, "write_inventory", capture)
    monkeypatch.setattr(Path, "open", observe)
    with pytest.raises(Routed):
        job.inventory_unowned(pending)
    assert listed == binaries
    assert dict(pending)[unreadable]["status"] == "error"
    assert counts == dict.fromkeys(binaries, 1)
    assert 1 < len(threads) <= 3


def test_cancel_before_routing_opens_no_source(tmp_path, monkeypatch):
    source = tmp_path / "file.bin"
    source.write_bytes(b"\0" * 16)
    job = Collection(source, tmp_path / "out", ToolPack(tmp_path / "tools"))
    job.read_everything = True

    def forbid(*args, **kwargs):
        pytest.fail("A cancelled routing pass opened the evidence")

    monkeypatch.setattr(Path, "open", forbid)
    cancel = threading.Event()
    cancel.set()
    with cancellation_scope(cancel), pytest.raises(OperationCancelled):
        job.inventory_unowned([(source, {})])


def test_pe_signature_beyond_prefix_still_gets_read(tmp_path):
    pe = bytearray(8192)
    pe[:2] = b"MZ"
    pe[0x3C:0x40] = (5000).to_bytes(4, "little")
    pe[5000:5004] = b"PE\0\0"
    path = tmp_path / "renamed.bin"
    path.write_bytes(pe)
    prefix = bytes(pe[:4096])
    assert generic_files.classify(path, head=prefix) == "pe"
    assert generic_files.pe_fields(path, head=prefix) == generic_files.pe_fields(path)


def test_folder_inventory_reuses_complete_probe_and_rechecks_replaced_sources(
    tmp_path, monkeypatch
):
    source = tmp_path / "source"
    source.mkdir()
    files = [source / f"part-{i:02}.bin" for i in range(24)]
    for path in files:
        path.write_bytes(b"\x00\x01" * 24)
    work = Collection(source, tmp_path / "work", ToolPack(tmp_path / "tools"))
    work.read_everything = True
    work.prepare_output()
    monkeypatch.setattr(work, "workers", lambda: 3)
    calls = Counter()
    original_open = Path.open

    def observe(path, *args, **kwargs):
        if path in files and args and args[0] == "rb":
            calls[path] += 1
        return original_open(path, *args, **kwargs)

    original = work.inventory_unowned

    def replace_before_classification(pending, **kwargs):
        files[-1].write_bytes(b"plain different text")
        return original(pending, **kwargs)

    monkeypatch.setattr(Path, "open", observe)
    monkeypatch.setattr(work, "inventory_unowned", replace_before_classification)
    rest = work.open_archives([(p, {"path": str(p)}) for p in files])
    assert files[-1] in {p for p, _ in rest}
    # The signature read contains every byte.
    assert [calls[p] for p in files[:-1]] == [1] * (len(files) - 1)
    assert calls[files[-1]] == 2  # signature, then a fresh routing read after the change


def test_inventory_rehashes_a_changed_binary_after_routing(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    files = [source / f"part-{number:02}.bin" for number in range(24)]
    for path in files:
        path.write_bytes(b"\x00\x01" * 24)
    work = Collection(source, tmp_path / "work", ToolPack(tmp_path / "tools"))
    work.read_everything = True
    work.prepare_output()
    monkeypatch.setattr(work, "workers", lambda: 3)
    write = generic_files.write_inventory
    changed = files[-1]
    replacement = b"\x00\x03" * 25

    def replace_before_write(paths, target, **kwargs):
        assert changed in kwargs["samples"]
        changed.write_bytes(replacement)
        return write(paths, target, **kwargs)

    monkeypatch.setattr(generic_files, "write_inventory", replace_before_write)
    entries = [(p, {"path": str(p)}) for p in files]
    work.open_archives(entries)
    for path, entry in entries:
        assert entry["status"] == "complete"
        assert entry["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
