import csv
from contextlib import closing

import duckdb
import pytest
from test_collection_organization import FakeCollection, evidence

from fireblade.core import collection_organization as organization
from fireblade.core.engine import Case
from fireblade.core.models import Filter, FilterGroup, FormatRule, View


def test_columnar_and_map_global_have_identical_rows_filters_exports_and_notes(
    tmp_path, monkeypatch
):
    from fireblade.core import columnar_union

    documents, files = evidence(tmp_path)
    collection = FakeCollection(tmp_path, documents, files, "combined")
    collection._cases = set()
    (collection.output / "results").mkdir(exist_ok=True)
    monkeypatch.setattr(organization, "MAX_COLUMNS", 1)

    def build():
        collection.report["documents"] = list(documents)
        organization.organize(collection)
        return collection.report["documents"][0]

    baseline = build()
    monkeypatch.setattr(columnar_union, "MIN_SOURCE_ROWS", 1)
    monkeypatch.setattr(columnar_union, "MAX_SHAPES", 1)
    monkeypatch.setattr(columnar_union, "MIN_TOTAL_ROWS", 1)
    monkeypatch.setattr(columnar_union, "MIN_WIDTH", 1)
    monkeypatch.setattr(organization, "_small_candidate", lambda _doc: False)
    optimized = build()
    assert optimized["source"]["columnar_shapes"]
    assert "columnar_shapes" not in baseline["source"]
    canonical = "SELECT __row_id,c0,c1,c2,c3,__fireblade_fields FROM events ORDER BY __row_id"
    with closing(Case(baseline["path"])) as old, closing(Case(optimized["path"])) as new:
        assert old.db.execute(canonical).fetchall() == new.db.execute(canonical).fetchall()
        assert old.headers == new.headers
        assert old.page(View()) == new.page(View())
        event = old.headers.index("EventId")
        for case in (old, new):
            case.bookmark(2, "note")
            case.add_derived_columns(
                [dict(name="Copy", operation="expression", expression="[EventId]")]
            )
        for view in (
            View(),
            View(filters=[Filter(event, "eq", "4625")]),
            View(search="update.exe"),
            View(bookmarks_only=True),
        ):
            assert old.page(view) == new.page(view)
        styled = View(
            format_rules=[FormatRule(condition=FilterGroup(children=[Filter(event, "eq", "4625")]))]
        )
        assert (
            old.page_styles(styled, old.page(styled))
            == new.page_styles(styled, new.page(styled))
            != {}
        )
        from fireblade.web.grid_review import leaf_page

        selected = [0, event + 1, new.headers.index("SHA1") + 1]
        assert leaf_page(new, View(), (), 1, 3, 4, selected) == leaf_page(
            old, View(), (), 1, 3, 4, selected
        )
        data = []
        for i, case in enumerate((old, new)):
            target = tmp_path / f"{i}.csv"
            case.export(target, View(), include_annotations=True)
            with target.open(encoding="utf-8-sig", newline="") as stream:
                data.append(list(csv.reader(stream)))
        assert data[0] == data[1]
    with closing(Case(optimized["path"])) as reopened:
        assert reopened.bookmarks() == {2: "note"}
        assert reopened.rows_by_ids([3])[3][-1] == "4625"
    from fireblade.core.case_package import export_package, import_package
    from fireblade.core.investigations import InvestigationLibrary
    from fireblade.core.models import AnalysisSnapshot
    from fireblade.core.sessions import read_session

    snapshot = AnalysisSnapshot(optimized["path"], optimized["source"], View(), b"")
    library = InvestigationLibrary(tmp_path / "cases")
    data = library.create("Columnar", "")
    package = tmp_path / "closed.fireblade-case"
    export_package(
        library, data, [], -1, package, closed_documents=[snapshot], include_sources=True
    )
    restored = import_package(library, package)["case"]
    _, _, closed = read_session(library.session_path(restored), with_closed=True)
    with closing(Case(closed[0].path, read_only=True)) as reopened:
        assert reopened.bookmarks() == {2: "note"}
        assert reopened.page(View(filters=[Filter(event, "eq", "4625")]))[0][-1] == "4625"
    with closing(duckdb.connect(optimized["path"])) as db:
        db.execute("DROP VIEW events")
        db.execute("DROP VIEW __fireblade_source_events")
        db.execute(
            "CREATE VIEW __fireblade_source_events AS SELECT * FROM __fireblade_columnar_events WHERE false"
        )
        db.execute("CREATE VIEW events AS SELECT * FROM __fireblade_source_events")
    with pytest.raises(ValueError, match="Invalid columnar analysis projection"):
        Case(optimized["path"], read_only=True)


def test_columnar_memory_fallback_and_preview_use_the_original_map(tmp_path, monkeypatch):
    from fireblade.core import columnar_union

    documents, files = evidence(tmp_path)
    collection = FakeCollection(tmp_path, documents, files, "combined")
    samples = []
    collection.on_layout_preview = samples.append
    for key in ("MIN_SOURCE_ROWS", "MIN_TOTAL_ROWS", "MIN_WIDTH"):
        monkeypatch.setattr(columnar_union, key, 1)
    monkeypatch.setattr(organization, "MAX_COLUMNS", 1)
    monkeypatch.setattr(organization, "_small_candidate", lambda _doc: False)

    def oom(*args):
        raise duckdb.OutOfMemoryException("memory pressure")

    monkeypatch.setattr(columnar_union, "publish", oom)
    organization.organize(collection)
    first, discarded, last = samples
    assert first == last and discarded is None
    assert "columnar_shapes" not in collection.report["documents"][0]["source"]
