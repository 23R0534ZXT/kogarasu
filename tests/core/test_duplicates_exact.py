"""Duplicates are decided on content, and a look-alike is told apart from a copy."""

import os
from pathlib import Path

import pytest

from fireblade.core.collection import Collection
from fireblade.core.i18n import current_language, set_language


@pytest.fixture
def report_language(request):
    previous = current_language()
    set_language(request.param)
    try:
        yield request.param
    finally:
        set_language(previous)


def entry(tmp_path, name, body, folder="a"):
    path = tmp_path / folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body)
    import hashlib

    return dict(
        path=str(path),
        size=path.stat().st_size,
        sha256=hashlib.sha256(body).hexdigest(),
        status="pending",
    )


class Bare:
    """Just enough of a Collection to exercise duplicate_of."""

    _seen = {}
    _similar = {}
    deduplicate_content = True

    def __init__(self, tmp_path):
        import threading

        self._seen = {}
        self._similar = {}
        self._seen_lock = threading.Lock()
        self.known = {}
        self.root = tmp_path

    duplicate_of = Collection.duplicate_of

    def event(self, name, **fields):
        return None

    def label_for(self, path):
        return Path(str(path)).name


def test_two_identical_files_are_one_piece_of_evidence(tmp_path):
    collection = Bare(tmp_path)
    first = entry(tmp_path, "Security.evtx", b"EVTX" + b"x" * 400, folder="a")
    copy = entry(tmp_path, "Security - copie.evtx", b"EVTX" + b"x" * 400, folder="b")
    assert collection.duplicate_of(first) is None
    assert collection.duplicate_of(copy) is copy
    assert copy["status"] == "duplicate"
    assert copy["duplicate_of"] == first["path"]


def test_two_files_that_only_look_alike_are_both_imported(tmp_path):
    collection = Bare(tmp_path)
    first = entry(tmp_path, "Security.evtx", b"EVTX" + b"x" * 400)
    lookalike = entry(tmp_path, "Security.evtx", b"EVTX" + b"x" * 399 + b"y", folder="b")
    assert collection.duplicate_of(first) is None
    assert collection.duplicate_of(lookalike) is None
    assert lookalike["status"] == "pending", "a different file was marked as a duplicate"
    assert lookalike["similar_to"] == first["path"]


def test_a_copy_of_a_file_read_by_an_earlier_import_is_still_a_duplicate(tmp_path):
    collection = Bare(tmp_path)
    first = entry(tmp_path, "amcache.hve", b"regf" + b"z" * 300)
    collection.known = {
        first["sha256"]: dict(path=first["path"], collection=str(tmp_path / "ancien"))
    }
    again = entry(tmp_path, "amcache.hve", b"regf" + b"z" * 300, folder="b")
    assert collection.duplicate_of(again) is again
    assert "Already imported" in again["reason"]


def empty_evtx():
    """Synthetic EVTX v3 header and empty allocated chunk (no record bytes)."""
    import struct

    header = bytearray(4096)
    struct.pack_into("<8sQQQIHHHH", header, 0, b"ElfFile\0", 0, 0, 1, 128, 1, 3, 4096, 1)
    chunk = bytearray(65536)
    struct.pack_into("<8sQQQQIIII", chunk, 0, b"ElfChnk\0", 0, 0, 0, 0, 128, 0, 512, 0)
    return bytes(header + chunk)


def test_empty_event_logs_keep_their_distinct_channel_names(tmp_path):
    collection = Bare(tmp_path)
    first = entry(tmp_path, "Internet Explorer.evtx", empty_evtx())
    second = entry(tmp_path, "Microsoft-Windows-WMI-Activity%4Operational.evtx", empty_evtx())
    copy = entry(tmp_path, "INTERNET EXPLORER.evtx", empty_evtx(), folder="b")
    for item in (first, second, copy):
        item["tools"] = ["EvtxECmd"]
    assert collection.duplicate_of(first) is None
    assert collection.duplicate_of(second) is None
    assert collection.duplicate_of(copy) is copy
    assert copy["duplicate_of"] == first["path"]


def test_a_legacy_digest_index_does_not_merge_different_empty_channels(tmp_path):
    collection = Bare(tmp_path)
    first = entry(tmp_path, "Internet Explorer.evtx", empty_evtx())
    second = entry(tmp_path, "System.evtx", empty_evtx())
    copy = entry(tmp_path, "Internet Explorer.evtx", empty_evtx(), folder="b")
    for item in (second, copy):
        item["tools"] = ["EvtxECmd"]
    collection.known = {
        first["sha256"]: dict(path=first["path"], collection=str(tmp_path / "earlier"))
    }
    assert collection.duplicate_of(second) is None
    assert collection.duplicate_of(copy) is copy
    assert copy["duplicate_of"] == first["path"]


@pytest.mark.parametrize(
    ("report_language", "empty_reason"),
    [("en", "Empty log: no entry"), ("fr", "Journal vide : aucune entrée")],
    indirect=["report_language"],
)
def test_distinct_empty_evtx_channels_have_separate_persisted_index_entries(
    tmp_path, monkeypatch, report_language, empty_reason
):
    from fireblade.core.collection import ToolPack
    from fireblade.core.import_index import load
    from fireblade.core.settings import Settings

    root = tmp_path / "evidence"
    root.mkdir()
    body = empty_evtx()
    first = root / "Security.evtx"
    second = root / "System.evtx"
    copy = root / "copy" / "Security.evtx"
    copy.parent.mkdir()
    for path in (first, second, copy):
        path.write_bytes(body)
    pack = tmp_path / "pack"
    (pack / "EvtxECmd").mkdir(parents=True)
    (pack / "EvtxECmd" / "EvtxECmd.dll").touch()
    (pack / "dotnet").mkdir()
    (pack / "dotnet" / ("dotnet.exe" if os.name == "nt" else "dotnet")).touch()
    index = tmp_path / "index"
    collection = Collection(
        root, tmp_path / "work", ToolPack(pack), settings=Settings(threads=1), index_folder=index
    )
    parsed = []

    def no_events(command, cwd, log, timeout=3600):
        parsed.append(command[command.index("-f") + 1])
        Path(log).write_text("No records")

    monkeypatch.setattr("fireblade.core.collection.execute", no_events)
    report = collection.parse()
    logs = {Path(item["path"]): item for item in report["files"]}
    assert set(logs) == {first, second, copy}
    assert logs[second]["status"] == "attention"
    assert logs[second]["reason"] == empty_reason
    security = [logs[path] for path in (first, copy)]
    assert sorted(item["status"] for item in security) == ["attention", "duplicate"]
    assert len(parsed) == 2
    assert len(load(index)) == 2
    assert all(path.read_bytes() == body for path in (first, second, copy))
    again = Collection(
        root, tmp_path / "work2", ToolPack(pack), settings=Settings(threads=1), index_folder=index
    ).parse()
    assert all(item["status"] == "duplicate" for item in again["files"])
    assert len(parsed) == 2


def test_event_logs_with_records_keep_digest_deduplication_even_if_renamed(tmp_path):
    collection = Bare(tmp_path)
    body = bytearray(empty_evtx())
    import struct

    struct.pack_into("<II", body, 4096 + 44, 512, 544)
    struct.pack_into("<II", body, 4096 + 512, 0x2A2A, 32)
    first = entry(tmp_path, "Security.evtx", bytes(body))
    copy = entry(tmp_path, "Renamed.evtx", bytes(body))
    for item in (first, copy):
        item["tools"] = ["EvtxECmd"]
    assert collection.duplicate_of(first) is None
    assert collection.duplicate_of(copy) is copy


def test_reindexing_an_old_report_does_not_claim_an_unread_empty_channel_was_read(tmp_path):
    from copy import deepcopy

    from fireblade.core.collection import ToolPack, legacy_evtx_reviews
    from fireblade.core.import_index import load

    first = entry(tmp_path, "Internet Explorer.evtx", empty_evtx())
    second = entry(tmp_path, "System.evtx", empty_evtx())
    first.update(
        tools=["EvtxECmd"],
        status="attention",
        runs=[dict(tool="EvtxECmd", status="no_output", outputs=[], reason="Empty log: no entry")],
    )
    second.update(tools=["EvtxECmd"], status="duplicate", duplicate_of=first["path"])
    index = tmp_path / "index"
    collection = Collection(
        Path(first["path"]).parent,
        tmp_path / "work",
        ToolPack(tmp_path / "pack"),
        index_folder=index,
    )
    collection.report["files"] = [first, second]
    before = deepcopy(collection.report["files"])
    assert legacy_evtx_reviews(collection.report)[second["path"]]["status"] == "attention"
    collection.record_index()
    records = load(index)
    # Neither historical receipt proves that the source was read successfully:
    # the first only recorded a no-output message, the second was skipped.
    assert records == {}
    assert collection.report["files"] == before
    assert legacy_evtx_reviews(collection.report)[second["path"]]["status"] == "attention"
    resumed = collection.resume()
    assert resumed["files"] == before
    assert legacy_evtx_reviews(resumed)[second["path"]]["status"] == "attention"


def test_stale_record_bytes_in_an_empty_chunk_do_not_merge_channel_names(tmp_path):
    collection = Bare(tmp_path)
    body = bytearray(empty_evtx())
    # A cleared chunk can still contain bytes beyond its allocated records.
    body[4096 + 512 : 4096 + 516] = b"\x2a\x2a\x00\x00"
    first = entry(tmp_path, "Security.evtx", bytes(body))
    second = entry(tmp_path, "System.evtx", bytes(body))
    for item in (first, second):
        item["tools"] = ["EvtxECmd"]
    assert collection.duplicate_of(first) is None
    assert collection.duplicate_of(second) is None
