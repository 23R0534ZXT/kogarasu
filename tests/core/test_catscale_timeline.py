"""CatScale clocks keep their source meaning across import, reopen and export."""

import csv
from contextlib import contextmanager

import pytest

from fireblade.core.collection import Collection, ToolPack
from fireblade.core.engine import Case
from fireblade.core.models import AnalysisSnapshot, View
from fireblade.core.sessions import read_session
from fireblade.core.timeline import TimelineStore
from fireblade.core.workspace_reader import WorkspaceReader


@contextmanager
def timeline(documents, *, timezones=None, columns=None):
    store = TimelineStore(memory_mb=64)
    try:
        store.build(WorkspaceReader(documents), columns or {}, timezones=timezones)
        assert all(not source["error"] for source in store.sources), store.sources
        yield store
    finally:
        store.close()


def catscale_collection(tmp_path, clocks):
    source = tmp_path / "catscale_out" / "Misc" / "node-20240209-1000-full-timeline.csv"
    source.parent.mkdir(parents=True)
    with source.open("w", encoding="utf-8", newline="") as output:
        writer = csv.writer(output)
        writer.writerow(
            [
                "Inode",
                "Links",
                "Path",
                "Atime",
                "Mtime",
                "Ctime",
                "Btime",
                "User",
                "Group",
                "Mode",
                "Size",
            ]
        )
        for inode, times in enumerate(clocks, 1):
            writer.writerow(
                [inode, 1, f"/home/user/file{inode}", *times, "user", "users", "-rw-r--r--", 12]
            )
    collection = Collection(
        source.parent.parent, tmp_path / "work", ToolPack(tmp_path / "no-engines")
    )
    report = collection.parse()
    assert report["status"] == "complete", report
    documents, _ = read_session(collection.output / "collection.fireblade-session")
    assert len(documents) == 1
    return collection, documents


def test_catscale_stat_clocks_prefer_mtime_and_keep_exact_fallbacks_after_reopen(tmp_path):
    atime = "2024-02-08 10:10:11.987654321 +0100"
    mtime = "2024-02-07 10:10:11.123456789 +0100"
    fallback_atime = "2024-02-07 10:10:11.123456788 +0100"
    ctime = "2024-02-07 10:10:11.123456790 +0100"
    btime = "2024-02-07 10:10:11.123456791 +0100"
    collection, documents = catscale_collection(
        tmp_path,
        [
            [atime, mtime, "2024-02-06 10:10:11.000000001 +0100", "-"],
            [fallback_atime, "-", "-", "-"],
            ["-", "-", ctime, "-"],
            ["-", "-", "-", btime],
            ["-", "-", "-", "-"],
        ],
    )
    expected = {
        1: (1707297011123456789, mtime, "Dernière modification"),
        2: (1707297011123456788, fallback_atime, "Dernier accès"),
        3: (1707297011123456790, ctime, "Changement métadonnées"),
        4: (1707297011123456791, btime, "Création"),
    }
    with timeline(documents) as store:
        first_rows = store.page(clock_details=True)["rows"]
        rows = {row[1]: row for row in first_rows}
        assert {
            index: (rows[index][2], rows[index][3], rows[index][8]) for index in expected
        } == expected
        assert all(rows[index][9:] == ("explicit", "+01:00", 3600) for index in expected)
        assert rows[5][2] is None
        assert rows[5][8] != "Collecte"
        assert (store.sources[0]["dated"], store.sources[0]["undated"]) == (4, 1)

    reopened = Collection.reopen(collection.output, collection.pack)
    documents, _ = read_session(reopened.output / "collection.fireblade-session")
    with timeline(documents) as store:
        assert store.page(clock_details=True)["rows"] == first_rows
        target = tmp_path / "timeline.csv"
        store.export_csv(target)
    with target.open(encoding="utf-8-sig", newline="") as exported:
        rows = {int(row["Ligne_source"]): row for row in csv.DictReader(exported)}
    assert rows[1]["Date_UTC"] == "2024-02-07 09:10:11.123456789 UTC"
    assert rows[1]["Date_source"] == mtime
    assert rows[1]["Champ_de_date"] == "Dernière modification"
    assert rows[2]["Date_UTC"] == "2024-02-07 09:10:11.123456788 UTC"
    assert rows[5]["Date_UTC"] == "Sans date"


@pytest.mark.parametrize(
    "header",
    ["Dernière modification", "Dernier accès", "Changement métadonnées", "Création"],
)
def test_existing_french_catscale_date_only_columns_are_discovered(tmp_path, header):
    source = tmp_path / "legacy-catscale.csv"
    with source.open("w", encoding="utf-8", newline="") as output:
        writer = csv.writer(output)
        writer.writerow(
            [header, "Collecte", "Chemin", "Type", "Lecture", "Famille", "Source", "Ligne"]
        )
        receipt = ["timeline", "Structured", "Fichiers et chronologie", "legacy/full-timeline.csv"]
        writer.writerow(["2024-02-07", "2024-02-09 10:00:00", "/home/user/legacy", *receipt, "1"])
        writer.writerow(["-", "2024-02-09 10:00:00", "/home/user/undated", *receipt, "2"])
    case = Case(tmp_path / "legacy.timeline")
    try:
        info = case.import_csv(source)
    finally:
        case.close()
    document = AnalysisSnapshot(str(case.path), info, View(), b"")
    with timeline([document], timezones={document.path: "Europe/Paris"}) as store:
        row, missing = store.page(clock_details=True)["rows"]
        assert (row[2], row[3], row[8]) == (1707260400000000000, "2024-02-07", header)
        assert row[9:] == ("date_only", "Europe/Paris", 3600)
        assert missing[2] is None
        assert missing[8] != "Collecte"


@pytest.mark.parametrize(
    ("choice", "expected", "header"),
    [
        (1, 1707383411000000000, "Dernier accès"),
        (2, 1707469200000000000, "Collecte"),
    ],
)
def test_explicit_clock_choice_overrides_catscale_automatic_preferences(
    tmp_path, choice, expected, header
):
    source = tmp_path / "catscale.csv"
    with source.open("w", encoding="utf-8", newline="") as output:
        writer = csv.writer(output)
        writer.writerow(["Dernière modification", "Dernier accès", "Collecte"])
        writer.writerow(
            ["2024-02-07 10:10:11 +0100", "2024-02-08 10:10:11 +0100", "2024-02-09 10:00:00 +0100"]
        )
    case = Case(tmp_path / "selected.timeline")
    try:
        info = case.import_csv(source)
    finally:
        case.close()
    document = AnalysisSnapshot(str(case.path), info, View(), b"")
    with timeline([document], columns={document.path: choice}) as store:
        (row,) = store.page()["rows"]
        assert (row[2], row[8]) == (expected, header)


def test_native_collection_event_date_keeps_automatic_discovery(tmp_path):
    source = tmp_path / "sample-collection.csv"
    source.write_text("Collecte,Échantillon\n2024-02-07 10:10:11,sample-1\n", encoding="utf-8")
    case = Case(tmp_path / "sample.timeline")
    try:
        info = case.import_csv(source)
    finally:
        case.close()
    document = AnalysisSnapshot(str(case.path), info, View(), b"")
    with timeline([document]) as store:
        (row,) = store.page()["rows"]
        assert (row[2], row[8]) == (1707300611000000000, "Collecte")


@pytest.mark.parametrize(
    ("raw", "zone", "expected", "clock"),
    [
        (
            "2024-02-07 10:10:11.123456789 -0330",
            "Asia/Tokyo",
            1707313211123456789,
            ("explicit", "-03:30", -12600),
        ),
        (
            "2024-02-07 10:10:11.123456789",
            "Europe/Paris",
            1707297011123456789,
            ("assumed", "Europe/Paris", 3600),
        ),
        (
            "2024-07-07 10:10:11.123456789",
            "Europe/Paris",
            1720339811123456789,
            ("assumed", "Europe/Paris", 7200),
        ),
    ],
)
def test_catscale_stat_clocks_respect_explicit_and_selected_source_zones(
    tmp_path, raw, zone, expected, clock
):
    _, documents = catscale_collection(tmp_path, [["-", raw, "-", "-"]])
    with timeline(documents, timezones={documents[0].path: zone}) as store:
        (row,) = store.page(clock_details=True)["rows"]
        assert (row[2], row[3], row[8]) == (expected, raw, "Dernière modification")
        assert row[9:] == clock
