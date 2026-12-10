import threading

import pytest

from fireblade.core.collection import Collection, ToolPack
from fireblade.core.engine import Case
from fireblade.web.service import Library, ServiceError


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
        for state, verdict, n in [
            ("error", "ok", 35),
            ("complete", "mismatch", 35),
            ("complete", "ok", 0),
        ]:
            collection.report["documents"] = [
                dict(document, verification=dict(rows=n, status=verdict))
            ]
            collection.publish_results(0, {"status": state})
            with pytest.raises(ServiceError):
                library.import_preview("fixture")
        collection.report["documents"] = [document]
        collection.publish_results(0, {"status": "complete"})
        sample = library.import_preview("fixture")
        assert sample["label"] == "source.csv"
        assert sample["columns"] == headers[:12]
        assert sample["total_columns"] == 13
        assert sample["total_rows"] == 35
        assert [row[0] for row in sample["rows"]] == [f"{i:04d}" for i in range(20)]
        assert sample["rows"][0][1] == "é" * 511 + "…"
        collection.report["documents"] = [dict(document, source=dict(info, label="later"))]
        collection.publish_results(0, {"status": "complete"})
        assert library.import_preview("fixture") is sample
        job["status"] = "cancelled"
        with pytest.raises(ServiceError):
            library.import_preview("fixture")
        assert target.read_bytes() == fingerprint
    finally:
        library._jobs.clear()
        library.close()
