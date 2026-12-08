"""Generated timeline bridge files must be read literally, like their sources."""

import pytest

from fireblade.core.engine import Case
from fireblade.core.models import AnalysisSnapshot, View
from fireblade.core.timeline import TimelineStore, utc_label
from fireblade.core.workspace_reader import WorkspaceReader


@pytest.mark.parametrize("directory_name", ["source=42", "[review]"])
def test_imported_timeline_bridge_preserves_its_recorded_source_and_row(directory_name, tmp_path):
    directory = tmp_path / directory_name
    directory.mkdir()
    source = tmp_path / "observations.csv"
    source.write_text("Timestamp,Host\n2026-12-08T12:34:56Z,LAB-A\n2026-12-08T12:34:57Z,LAB-B\n")
    case = Case(tmp_path / "observations.timeline")
    case.import_csv(source)
    document = AnalysisSnapshot(str(case.path), case.info, View(), b"")
    store = TimelineStore(directory=directory, memory_mb=64)
    try:
        stats = store.build(WorkspaceReader([document], active=case), {document.path: 0})
        assert stats[0]["rows"] == 2 and not stats[0]["error"]
        records = store.page()["rows"]
        assert [(row[0], row[1], utc_label(row[2])) for row in records] == [
            (0, 1, "2026-12-08 12:34:56 UTC"),
            (0, 2, "2026-12-08 12:34:57 UTC"),
        ]
    finally:
        store.close()
        case.close()
