import threading
from types import SimpleNamespace

from fireblade.core import collection_annotations
from fireblade.core.settings import Settings


def test_cold_capture_overlaps_independent_grids_and_keeps_canonical_notes(monkeypatch):
    docs = [
        {"path": f"analysis-{i}", "source": {"rows": 1, "headers": ["Value"]}} for i in range(12)
    ]
    collection = SimpleNamespace(
        report={"documents": docs}, settings=Settings(threads=2, memory_mb=512)
    )
    barrier = threading.Barrier(2)
    workers = set()

    def read(path, settings):
        workers.add(threading.get_ident())
        if path in ("analysis-0", "analysis-1"):
            barrier.wait(timeout=5)
        assert settings.threads == 1
        assert settings.memory_mb <= 256
        return [(1, -1, "note " + path)], ()

    monkeypatch.setattr(collection_annotations, "_read_annotations", read)
    notes = collection_annotations.capture(collection)
    assert len(workers) == 2
    assert len(notes) == len(docs)
    assert {key[0]: value for key, value in notes.items()} == {
        d["path"]: "note " + d["path"] for d in docs
    }
