import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from fireblade.core.collection import Collection, ToolPack
from fireblade.core.engine import Case
from fireblade.web.service import Library, ServiceError


@pytest.mark.parametrize("layout", ["files", "artifacts", "combined"])
def test_verified_later_file_offers_preview_while_first_reader_is_still_running(tmp_path, layout):
    source = tmp_path / "source"
    source.mkdir()
    slow, fast = [source / name for name in ("slow.csv", "fast.csv")]
    output = tmp_path / "collection"
    (output / "analyses").mkdir(parents=True)
    collection = Collection(
        source, output, ToolPack(tmp_path / "tools"), organization=layout, _reopening=True
    )
    documents = {}
    for path in (slow, fast):
        path.write_text(f"Field\n{path.stem}\n", encoding="utf-8")
        db = Case(output / "analyses" / (path.stem + ".timeline"))
        try:
            db.import_csv(path, delimiter=",")
            documents[path] = dict(
                path=str(db.path), source=db.info, verification={"rows": 1, "status": "ok"}
            )
        finally:
            db.close()
    library = Library(tmp_path / "cases")
    job = dict(id="fixture", status="running", cancel=threading.Event())
    library._jobs[job["id"]] = job
    ready_calls = []
    collection.ready = lambda docs: ready_calls.extend(d["path"] for d in docs)
    library._enable_import_preview(job, collection)
    release = threading.Event()
    fast_finished = threading.Event()

    def verified_reader(path, entry):
        if path == slow:
            assert release.wait(5), "The test did not release its slow reader"
        else:
            fast_finished.set()
        entry["status"] = "complete"
        return [documents[path]]

    collection._read_entry = verified_reader
    collection.workers = lambda: 2
    collection._last_checkpoint = time.monotonic()
    pending = [(path, {"path": str(path)}) for path in (slow, fast)]
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            done = pool.submit(collection._run_entries, pending)
            try:
                assert fast_finished.wait(2)
                deadline = time.monotonic() + 2
                while "preview" not in job and time.monotonic() < deadline:
                    time.sleep(0.01)
                assert library.import_preview("fixture")["rows"] == [("fast",)]
                assert not ready_calls and not collection.report["documents"]
            finally:
                release.set()
            done.result(timeout=5)
        paths = [documents[path]["path"] for path in (slow, fast)]
        assert [doc["path"] for doc in collection.report["documents"]] == paths
        assert ready_calls == (paths if layout == "files" else [])
        assert library.import_preview("fixture")["rows"] == [("fast",)]
    finally:
        library._jobs.clear()
        library.close()


@pytest.mark.parametrize("layout", ["files", "artifacts", "combined"])
def test_preview_only_contains_the_first_closed_verified_nonempty_source(tmp_path, layout):
    source = tmp_path / "source.csv"
    headers = ["Code", "Message", *[f"Field {i}" for i in range(11)]]
    source.write_text(
        ",".join(headers) + "\n" + "".join(f"{i:04d},{'é' * 600}{',' * 11}\n" for i in range(35)),
        encoding="utf-8",
    )
    output = tmp_path / "collection"
    (output / "analyses").mkdir(parents=True)
    target = output / "analyses" / "first.timeline"
    db = Case(target)
    try:
        db.import_csv(source, delimiter=",")
        info = db.info
    finally:
        db.close()
    fingerprint = target.read_bytes()
    library = Library(tmp_path / "cases")
    collection = Collection(
        source, output, ToolPack(tmp_path / "tools"), organization=layout, _reopening=True
    )
    job = dict(id="fixture", status="running", cancel=threading.Event())
    library._jobs[job["id"]] = job
    try:
        library._enable_import_preview(job, collection)
        document = dict(path=str(target), source=info, verification=dict(rows=35, status="ok"))

        def finish_reader(doc, status):
            collection._read_entry = lambda path, entry: [doc]
            collection._parse_entry(source, {"status": status, "path": str(source)})

        for state, verdict, n in [
            ("error", "ok", 35),
            ("complete", "mismatch", 35),
            ("complete", "ok", 0),
        ]:
            finish_reader(dict(document, verification=dict(rows=n, status=verdict)), state)
            with pytest.raises(ServiceError):
                library.import_preview("fixture")
        finish_reader(document, "complete")
        sample = library.import_preview("fixture")
        assert sample["label"] == "source.csv"
        assert sample["columns"] == headers[:12]
        assert sample["total_columns"] == 13
        assert sample["total_rows"] == 35
        assert [row[0] for row in sample["rows"]] == [f"{i:04d}" for i in range(20)]
        assert sample["rows"][0][1] == "é" * 511 + "…"
        finish_reader(dict(document, source=dict(info, label="later")), "complete")
        assert library.import_preview("fixture") is sample
        job["status"] = "cancelled"
        with pytest.raises(ServiceError):
            library.import_preview("fixture")
        assert target.read_bytes() == fingerprint
    finally:
        library._jobs.clear()
        library.close()
