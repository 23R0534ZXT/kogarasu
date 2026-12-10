"""The Imports table follows a running collection without being rebuilt."""

from PySide6.QtCore import Qt

from fireblade.ui.collection_report import CollectionReport


def test_rows_appear_and_states_change_without_a_reset(qt_application):
    panel = CollectionReport()
    resets = []
    panel.model.modelAboutToBeReset.connect(lambda: resets.append(True))
    report = {
        "status": "running",
        "source": "C:/web01",
        "output": "C:/out",
        "files": [],
        "documents": [],
    }
    panel.set_report(report, "running")
    resets.clear()  # opening the report legitimately resets the model
    assert panel.model.rowCount() == 0

    report["files"].append({"path": "C:/web01/a.log", "status": "running", "tools": []})
    panel.refresh(report, "running")
    assert panel.model.rowCount() == 1
    assert panel.model.entries[0] is report["files"][0]

    report["files"][0]["status"] = "complete"
    panel.refresh(report, "running")
    assert panel.model.index(0, 0).data() != "complete", "the status is shown, not the raw code"
    report["files"].append({"path": "C:/web01/b.log", "status": "running", "tools": []})
    panel.refresh(report, "running")
    assert panel.model.rowCount() == 2
    assert not resets, "a running collection must grow without resetting the model"

    report["files"].clear()
    panel.refresh(report, "running")
    assert panel.model.rowCount() == 0
    assert resets, "a file that leaves the report resets the model"
    panel.close()


def test_only_changed_receipt_rows_are_invalidated_and_text_is_lazy(qt_application):
    panel = CollectionReport()
    changes, built = [], []
    panel.model.dataChanged.connect(lambda a, b, *_: changes.append((a.row(), b.row())))
    files = [dict(path=f"file-{i:05}", status="running", tools=[]) for i in range(2000)]
    report = dict(status="running", source="source", output="output", files=files, documents=[])

    def full_text():
        built.append(True)
        return "Full report"

    try:
        panel.set_report(report, full_text)
        assert panel.proxy.sortColumn() == -1
        panel.refresh(report, full_text)
        assert not changes and not built
        panel.status.setCurrentIndex(panel.status.findData("complete"))
        assert panel.proxy.rowCount() == 0

        # An existing row changes in the same checkpoint as a new row appears.
        files[1234]["status"] = "complete"
        files.append(dict(path="new", status="running", tools=[]))
        panel.refresh(report, full_text)
        assert changes == [(1234, 1234)]
        assert panel.proxy.rowCount() == 1
        assert panel.proxy.mapToSource(panel.proxy.index(0, 0)).row() == 1234
        assert not built
        assert panel.toPlainText() == "Full report" and built == [True]
        panel.status.setCurrentIndex(panel.status.findData(""))
        assert panel.proxy.index(0, 1).data() == "file-00000"
        panel.table.sortByColumn(1, Qt.DescendingOrder)
        assert panel.proxy.index(0, 1).data() == "new"
    finally:
        panel.close()


def test_live_checkpoint_is_decoded_only_after_replacement(tmp_path):
    import json
    from types import SimpleNamespace

    from fireblade.ui.collection import CollectionMixin

    snapshots = iter([{"done": 1}, {"done": 2}, {"done": 3}])
    collection = SimpleNamespace(
        output=tmp_path, progress_state=SimpleNamespace(snapshot=lambda: next(snapshots))
    )
    window = SimpleNamespace(collection_worker_owns=lambda _: True)
    path = tmp_path / "collection.json"
    path.write_text(json.dumps(dict(files=[dict(path="first")], status="running")))
    first = CollectionMixin.collection_read_snapshot(window, collection)
    second = CollectionMixin.collection_read_snapshot(window, collection)
    assert second is first and second["progress"]["done"] == 2

    new = tmp_path / "new.json"
    new.write_text(json.dumps(dict(files=[dict(path="second")], status="running")))
    new.replace(path)
    third = CollectionMixin.collection_read_snapshot(window, collection)
    assert third is not first and third["files"][0]["path"] == "second"
    assert third["progress"]["done"] == 3


def test_oversized_receipt_still_updates_live_counters(tmp_path, qt_application):
    from types import SimpleNamespace

    from fireblade.ui.collection import CollectionMixin

    panel = CollectionReport()
    progress = dict(total=1, done=0, current="Security.evtx", rows=123, percent=60)
    collection = SimpleNamespace(
        output=tmp_path, progress_state=SimpleNamespace(snapshot=lambda: progress)
    )
    path = tmp_path / "collection.json"
    with path.open("wb") as stream:
        stream.truncate(33 * 1024 * 1024)
    window = SimpleNamespace(
        collection=collection,
        collection_worker_owns=lambda _: True,
        collection_report=panel,
    )
    window.collection_read_snapshot = lambda item: CollectionMixin.collection_read_snapshot(
        window, item
    )
    try:
        CollectionMixin.refresh_collection_report_live(window)
        assert panel.progress_bar.value() == 600
        assert "Security.evtx" in panel.progress_text.text()
    finally:
        panel.close()
