import hashlib
import struct
import threading
import zipfile
from contextlib import contextmanager

import pytest

from fireblade.core import archives
from fireblade.core.errors import OperationCancelled


def fixture(path, names):
    clocks = struct.pack("<HHIHHQQQ", 10, 32, 0, 1, 24, *([132000000000000000] * 3))
    with zipfile.ZipFile(path, "w") as archive:
        for i, name in enumerate(names):
            info = zipfile.ZipInfo(name)
            info.extra = clocks
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, (bytes([65 + i]) * 4000))


def snapshot(result, path, times):
    files, issues = result
    return (
        [(p.relative_to(path), hashlib.sha256(p.read_bytes()).digest(), times[p]) for p in files],
        [str(i).replace(repr(str(path))[1:-1], "<work>") for i in issues],
    )


def test_parallel_zip_orders_receipts_and_preserves_crc_failures(tmp_path, monkeypatch):
    source = tmp_path / "source.zip"
    fixture(source, [f"work/{i}.bin" for i in range(8)])
    # Damage a member's declared CRC without changing any compressed payload.
    data = bytearray(source.read_bytes())
    position = data.index(b"PK\x01\x02")
    data[position + 16] ^= 0x10
    source.write_bytes(data)
    original = archives.ArchiveZipMembers.open
    event = threading.Barrier(2)
    threads = set()

    def wrapped(self, info):
        threads.add(threading.get_ident())
        if (
            info.filename.endswith(("0.bin", "1.bin"))
            and threading.current_thread() is not threading.main_thread()
        ):
            event.wait(5)
        return original(self, info)

    monkeypatch.setattr(archives.ArchiveZipMembers, "open", wrapped)
    monkeypatch.setattr(archives, "PARALLEL_ZIP_MIN_BYTES", 0)
    results = []
    for workers in (1, 2):
        dest = tmp_path / f"out{workers}"
        clocks = {}
        budget = archives.ExtractionBudget()
        result = archives.extract(source, dest, budget=budget, member_times=clocks, workers=workers)
        results.append(snapshot(result, dest, clocks))
        assert (budget.bytes, budget.members) == (32000, 8), (workers, result[1])
    assert len(threads) >= 3
    assert results[0] == results[1]
    assert len(results[0][0]) == 7 and "CRC" in results[0][1][0]


def test_parallel_zip_shared_limit_refusals_and_cancellation(tmp_path, monkeypatch):
    source = tmp_path / "source.zip"
    fixture(source, ["a", "b", "c", "d", "../unsafe", "A", "g", "h"])
    monkeypatch.setattr(archives, "PARALLEL_ZIP_MIN_BYTES", 0)
    monkeypatch.setattr(archives, "MAX_BYTES", 24001)
    outcomes = []
    for workers in (1, 4):
        dest = tmp_path / f"out{workers}"
        clocks = {}
        budget = archives.ExtractionBudget(bytes=1)
        result = archives.extract(source, dest, budget=budget, member_times=clocks, workers=workers)
        outcomes.append(snapshot(result, dest, clocks))
        assert budget.bytes == 24001
    assert outcomes[0] == outcomes[1]
    stopped = threading.Event()

    def cancel():
        if threading.current_thread() is not threading.main_thread():
            stopped.set()
        if stopped.is_set():
            raise OperationCancelled()

    dest = tmp_path / "cancel"
    with pytest.raises(OperationCancelled):
        archives.extract(source, dest, check=cancel, workers=4)
    assert not [p for p in dest.rglob("*") if p.is_file()]


def test_cancel_after_ordered_member_removes_later_completed_outputs(tmp_path, monkeypatch):
    source = tmp_path / "source.zip"
    fixture(source, ["a", "b", "c", "d"])
    monkeypatch.setattr(archives, "PARALLEL_ZIP_MIN_BYTES", 0)
    original = archives.ArchiveZipMembers.open

    @contextmanager
    def cancel_second(self, info):
        if info.filename == "b":
            raise OperationCancelled()
        with original(self, info) as stream:
            yield stream

    monkeypatch.setattr(archives.ArchiveZipMembers, "open", cancel_second)
    for workers in (1, 4):
        dest = tmp_path / f"out{workers}"
        clocks = {}
        with pytest.raises(OperationCancelled):
            archives.extract(source, dest, workers=workers, member_times=clocks)
        assert [p.name for p in dest.iterdir()] == ["a"]
        assert set(clocks) == {dest / "a"}


@pytest.mark.parametrize(
    "existing,names",
    [
        (True, ["a", "b", "c", "d"]),
        (False, ["a", "a/b", "c", "d"]),
        (False, ["old~1.txt", "long name.txt", "c", "d"]),
    ],
)
def test_ambiguous_destinations_and_existing_directories_use_serial_reader(
    tmp_path, monkeypatch, existing, names
):
    source = tmp_path / "source.zip"
    fixture(source, names)
    monkeypatch.setattr(archives, "PARALLEL_ZIP_MIN_BYTES", 0)
    original = archives.ArchiveZipMembers.open

    def on_main(self, member):
        assert threading.current_thread() is threading.main_thread()
        return original(self, member)

    monkeypatch.setattr(archives.ArchiveZipMembers, "open", on_main)
    dest = tmp_path / "out"
    if existing:
        dest.mkdir()
    archives.extract(source, dest, workers=4)
