import csv
from pathlib import Path

import pytest

from fireblade.core import catscale
from fireblade.core.collection import Collection, ToolPack
from fireblade.core.sessions import read_session
from fireblade.core.timeline import TimelineStore
from fireblade.core.workspace_reader import WorkspaceReader


@pytest.mark.parametrize(
    "name,text,expected_rows",
    [
        (".bash_history", "#1707297011\n/usr/bin/date -u\n", 2),
        (".zsh_history", ": 1707297011:0;/usr/bin/date -u\n", 1),
    ],
)
def test_shell_history_explicit_epoch_is_usable_in_timeline(tmp_path, name, text, expected_rows):
    source = tmp_path / "catscale_out" / "User_Files" / "home" / "analyst" / name
    source.parent.mkdir(parents=True)
    source.write_text(text, encoding="utf-8")
    output = tmp_path / "parsed"
    output.mkdir()
    parsed = catscale.parse(source, output)
    with Path(parsed["outputs"][0]["csv"]).open(newline="", encoding="utf-8") as incoming:
        rows = list(csv.DictReader(incoming))
    assert len(rows) == expected_rows
    assert all(row["Horodatage"] == "1707297011" for row in rows)
    assert all(row.get("Horodatage UTC") == "2024-02-07T09:10:11+00:00" for row in rows)
    assert [row["Texte brut"] for row in rows] == text.splitlines()

    collection = Collection(source.parents[3], tmp_path / "work", ToolPack(tmp_path / "no-tools"))
    report = collection.parse()
    assert report["status"] == "complete"
    documents, _ = read_session(collection.output / "collection.fireblade-session")
    store = TimelineStore(memory_mb=64)
    try:
        store.build(WorkspaceReader(documents), {})
        result = store.page(clock_details=True)
        assert len(result["rows"]) == expected_rows
        assert all(row[2] == 1707297011000000000 for row in result["rows"])
        assert all(row[8] == "Horodatage UTC" for row in result["rows"])
    finally:
        store.close()


def test_undated_shell_history_never_borrows_a_collection_date(tmp_path):
    source = tmp_path / "catscale_out" / "User_Files" / "node-20240209-1000" / ".bash_history"
    source.parent.mkdir(parents=True)
    source.write_text("/usr/bin/date -u\n")
    output = tmp_path / "out"
    output.mkdir()
    report = catscale.parse(source, output)
    with Path(report["outputs"][0]["csv"]).open(encoding="utf-8", newline="") as incoming:
        (row,) = list(csv.DictReader(incoming))
    assert row["Collecte"] == "20240209-1000"
    assert not row.get("Horodatage") and not row.get("Horodatage UTC")
