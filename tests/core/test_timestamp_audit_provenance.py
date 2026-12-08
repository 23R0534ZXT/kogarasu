"""Independent clock oracles for the collection boundary and durable views."""

import hashlib
import os
import zipfile

import pytest

from fireblade.core.collection import Collection, ToolPack
from fireblade.core.engine import Case
from fireblade.core.profiles import Profile, all_profiles, profile_transformations, profile_view
from fireblade.core.sessions import read_session
from fireblade.core.settings import Settings
from fireblade.core.timestamps import range_bound


def _collection(tmp_path, source):
    return Collection(
        source,
        tmp_path / "work",
        ToolPack(tmp_path / "tools"),
        settings=Settings(threads=1),
    )


@pytest.mark.parametrize("kind", ["csv", "zip", "binary"])
def test_source_clock_snapshot_precedes_reader_probes(tmp_path, kind):
    source = tmp_path / {"csv": "data.csv", "zip": "data.zip", "binary": "data.bin"}[kind]
    if kind == "zip":
        with zipfile.ZipFile(source, "w") as archive:
            archive.writestr("events.csv", "Time,Record\n2025-06-01T12:00:00.123456789Z,alpha\n")
    elif kind == "csv":
        source.write_text("Time,Record\n2025-06-01T12:00:00.123456789Z,alpha\n")
    else:
        source.write_bytes(bytes(range(256)))
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    # Capture host's actual stored nanoseconds rather than assume filesystem
    # precision. The old access time makes a subsequent ordinary read visible.
    os.utime(source, ns=(1_546_300_800_123_456_789, 1_735_689_600_987_654_321))
    before = source.stat()
    work = _collection(tmp_path, source)
    work.read_everything = True
    report = work.parse()
    entry = next(item for item in report["files"] if item["path"] == str(source))
    assert range_bound(entry["modified"], "UTC") == before.st_mtime_ns
    assert range_bound(entry["accessed"], "UTC") == before.st_atime_ns
    assert entry["sha256"] == digest
    if os.name != "nt":
        assert range_bound(entry["changed"], "UTC") == before.st_ctime_ns
    assert hashlib.sha256(source.read_bytes()).hexdigest() == digest
    if kind == "csv":
        [snapshot], _active = read_session(work.output / "collection.fireblade-session")
        assert snapshot.source_info["accessed"] == entry["accessed"]
        assert snapshot.source_info["modified"] == entry["modified"]
        case = Case(snapshot.path, read_only=True)
        try:
            assert case.info["accessed"] == entry["accessed"]
            assert case.info["modified"] == entry["modified"]
        finally:
            case.close()


def test_manual_reader_does_not_refresh_original_acquisition_clock(tmp_path):
    source = tmp_path / "notes.txt"
    source.write_text("2026-10-25T00:30:00.123456789Z first note\n")
    os.utime(source, ns=(1_546_300_800_123_456_789, 1_735_689_600_987_654_321))
    old = source.stat().st_atime_ns
    work = _collection(tmp_path, source)
    original = work.parse()["files"][0]
    recorded = {key: original[key] for key in ("collected", "accessed", "modified", "created")}
    os.utime(source, ns=(old + 10_000_000_000, source.stat().st_mtime_ns))
    again = Collection.reopen(work.output, work.pack, settings=work.settings)
    entry = again.analyse_single(source, "text")
    assert {key: entry[key] for key in recorded} == recorded
    assert range_bound(recorded["accessed"], "UTC") == old
    assert again.report["documents"][-1]["source"]["accessed"] == recorded["accessed"]


def test_known_local_profile_does_not_synthesize_unqualified_utc():
    profile = next(p for p in all_profiles() if p.name == "RecmdKnownNetworks")
    headers = list(profile.signature)
    definitions = profile_transformations(profile, headers)
    assert not any(d["operation"] == "timestamp" for d in definitions)
    view, _ = profile_view(profile, headers)
    assert set(view.timestamp_columns) == {
        headers.index("FirstConnectLOCAL"),
        headers.index("LastConnectedLOCAL"),
    }


def test_profile_prefers_declared_clock_even_if_csv_columns_are_reordered():
    profile = Profile(
        "Ordinary", ("Kind",), ("Created", "Modified"), ("Kind", "Created", "Modified")
    )
    headers = ["Kind", "Modified", "Created"]
    view, _ = profile_view(profile, headers)
    assert view.sort_column == 2 and view.sort_type == "timestamp"
    assert view.timestamp_columns == [2, 1]


def test_profile_uses_unique_tolerant_alias_but_does_not_guess_between_two():
    profile = Profile("Ordinary", ("Kind",), ("VisitTime",), ())
    view, _ = profile_view(profile, ["Kind", "Visit Time"])
    assert view.timestamp_columns == [1] and view.sort_column == 1
    view, _ = profile_view(profile, ["Kind", "Visit Time", "Visit-Time"])
    assert view.timestamp_columns == [] and view.sort_column is None
