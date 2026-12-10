"""What the three import layouts actually produce.

A folder of a hundred EVTX files is the case these tests are written for: "one grid per
artifact family" must give one EVTX grid, not a hundred, and "one grid for everything"
must give a single grid whose grouping cannot be removed.
"""

import threading
from pathlib import Path

import pytest

from fireblade.core.collection_organization import organize
from fireblade.core.engine import Case
from fireblade.core.models import View


def analysis(root, name, headers, rows):
    source = root / (name + ".csv")
    source.write_text(
        ",".join(headers) + "\n" + "\n".join(",".join(map(str, row)) for row in rows) + "\n",
        encoding="utf-8",
    )
    case = Case(root / (name + ".timeline"))
    try:
        info = case.import_csv(source)
        return dict(path=str(case.path), source=info)
    finally:
        case.close()


class FakeCollection:
    """The shape organize() needs, without parsing a single byte of evidence."""

    def __init__(self, root, documents, files, organization):
        self.output = root / "collection"
        (self.output / "results").mkdir(parents=True)
        self.settings = None
        self._case_lock = threading.Lock()
        self._active_case = None
        self._cases = set()
        self.report = dict(
            organization=organization, documents=[dict(doc) for doc in documents], files=files
        )

    def progress(self, message):
        pass

    def import_result(self, target, tool, view=None, register=False):
        merged = self.output / "results" / (target.stem + "-.timeline")
        case = Case(merged)
        try:
            info = case.import_csv(target)
        finally:
            case.close()
        return dict(
            path=str(case.path),
            source=dict(info, csv=str(target)),
            view=View(groups=[0]).to_json() if view else View().to_json(),
            header="",
        )


def evidence(root):
    documents = [
        analysis(
            root,
            "evtx-app",
            ["TimeCreated", "EventId", "Channel"],
            [["2026-11-17 10:00", 4624, "Application"]],
        ),
        analysis(
            root,
            "evtx-system",
            ["TimeCreated", "EventId", "Channel"],
            [["2026-11-17 10:01", 7045, "System"]],
        ),
        analysis(
            root,
            "evtx-security",
            ["TimeCreated", "EventId", "Channel"],
            [["2026-11-17 10:02", 4625, "Security"]],
        ),
        analysis(root, "amcache", ["Application Name", "SHA1"], [["update.exe", "aa"]]),
    ]
    files = [
        dict(
            path="C:/evidence/Security.evtx",
            runs=[
                dict(
                    tool="EvtxECmd",
                    outputs=[dict(csv="Security.csv", analysis=documents[2]["path"])],
                )
            ],
        ),
        dict(
            path="C:/evidence/Application.evtx",
            runs=[
                dict(
                    tool="EvtxECmd",
                    outputs=[dict(csv="Application.csv", analysis=documents[0]["path"])],
                )
            ],
        ),
        dict(
            path="C:/evidence/System.evtx",
            runs=[
                dict(
                    tool="EvtxECmd", outputs=[dict(csv="System.csv", analysis=documents[1]["path"])]
                )
            ],
        ),
        dict(
            path="C:/evidence/Amcache.hve",
            runs=[
                dict(
                    tool="AmcacheParser",
                    outputs=[dict(csv="Amcache.csv", analysis=documents[3]["path"])],
                )
            ],
        ),
    ]
    return documents, files


def read_rows(path):
    import csv

    with open(path, encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def grid_rows(document):
    case = Case(document["path"], read_only=True)
    try:
        return [dict(zip(case.headers, row[1:])) for row in case.page(View())]
    finally:
        case.close()


def test_wide_reader_table_retains_every_field_across_reopen_and_union(tmp_path):
    import csv

    from fireblade.core import collection_organization

    headers = [f"field.{i}" for i in range(1100)]
    values = [f"value {i}" if i % 3 else "" for i in range(len(headers))]
    values[9] = 'quoted, text\nwith "punctuation"'
    source = tmp_path / "records.csv"
    with source.open("w", encoding="utf-8", newline="") as stream:
        csv.writer(stream).writerows([headers, values, list(reversed(values))])
    target = tmp_path / "original.timeline"
    case = Case(target)
    try:
        info = case.import_csv(
            source,
            delimiter=",",
            provenance={
                "parser": "Files",
                "artifact": "evidence.json",
                "working_path": str(source),
            },
        )
        assert case.sparse
    finally:
        case.close()
    expected = [
        [value or None for value in row] + ["evidence.json", "Files"]
        for row in (values, reversed(values))
    ]
    case = Case(target, read_only=True)
    try:
        assert case.headers == headers + ["Fireblade_ArtifactSource", "Fireblade_Parser"]
        assert [list(row[1:]) for row in case.page(View())] == expected
        assert case.count(View(search="punctuation")) == 2
    finally:
        case.close()
    documents, files = evidence(tmp_path)
    documents.append(dict(path=str(target), source=info))
    files.append(
        dict(
            path="evidence.json",
            runs=[
                dict(
                    tool="Files",
                    outputs=[dict(csv=str(source), analysis=str(target), family="JSON")],
                )
            ],
        )
    )
    collection = FakeCollection(tmp_path, documents, files, "combined")
    collection_organization.organize(collection)
    (merged,) = collection.report["documents"]
    result = Case(merged["path"], read_only=True)
    try:
        assert result.sparse and result.count(View()) == 6
        rows = result.rows_by_ids([5, 6])
        indices = [result.headers.index(name) + 1 for name in info["headers"]]
        assert [[rows[n][i] for i in indices] for n in (5, 6)] == expected
    finally:
        result.close()


def test_by_artifact_merges_every_evtx_into_one_grid(tmp_path):
    documents, files = evidence(tmp_path)
    collection = FakeCollection(tmp_path, documents, files, "artifacts")
    organize(collection)
    merged = collection.report["documents"]
    assert len(merged) == 2, [Path(doc["path"]).name for doc in merged]
    names = {doc["source"]["label"]: doc for doc in merged}
    assert set(names) == {"EVTX", "Amcache"}
    rows = grid_rows(names["EVTX"])
    assert len(rows) == 3
    assert {row["Channel"] for row in rows} == {"Application", "System", "Security"}
    assert all(row["Parseur"] == "EvtxECmd" for row in rows)
    assert len(collection.report["raw_documents"]) == 4


def test_one_grid_for_everything_keeps_a_fixed_grouping(tmp_path):
    documents, files = evidence(tmp_path)
    collection = FakeCollection(tmp_path, documents, files, "combined")
    organize(collection)
    merged = collection.report["documents"]
    assert len(merged) == 1
    assert merged[0]["source"]["label"] == "Collecte complète"
    rows = grid_rows(merged[0])
    assert len(rows) == 4
    assert {row["Artefact"] for row in rows} == {"EVTX", "Amcache"}


def test_the_per_file_layout_organizes_nothing(tmp_path):
    documents, files = evidence(tmp_path)
    collection = FakeCollection(tmp_path, documents, files, "files")
    organize(collection)
    assert len(collection.report["documents"]) == 4
    assert "raw_documents" not in collection.report


def test_wide_combined_collection_is_one_queryable_portable_grid(tmp_path, monkeypatch):
    from fireblade.core import collection_organization
    from fireblade.core.models import Filter

    documents, files = evidence(tmp_path)
    collection = FakeCollection(tmp_path, documents, files, "combined")
    collection._cases = set()
    (collection.output / "analyses").mkdir()
    monkeypatch.setattr(collection_organization, "MAX_COLUMNS", 3)
    organize(collection)
    merged = collection.report["documents"]
    assert len(merged) == 1
    assert len(collection.report["raw_documents"]) == 4
    case = Case(merged[0]["path"])
    try:
        assert case.info["rows"] == 4
        assert case.sparse
        assert len(case.headers) == 9
        event = case.headers.index("EventId")
        rows = case.page(View(filters=[Filter(event, "eq", "4625")]))
        assert len(rows) == 1
        assert rows[0][event + 1] == "4625"
        assert case.page(View(search="update.exe"))[0][-2:] == ("update.exe", "aa")
        assert case.count(View()) == 4
        assert merged[0]["view"]["groups"] == [0]
        from fireblade.core.models import SortKey

        ordered = case.page(View(sorts=[SortKey(event, "number", True)]))
        assert [row[event + 1] for row in ordered] == ["7045", "4625", "4624", None]
        assert sorted(case.page(View(groups=[0]))) == [("Amcache", 1), ("EVTX", 3)]
        case.bookmark(3, "reviewed")
        assert case.page(View(bookmarks_only=True))[0][0] == 3
        target = tmp_path / "selected.csv"
        case.export(target, View(filters=[Filter(event, "eq", "4625")]), columns=[0, event])
        assert list(read_rows(target)) == [{"Artefact": "EVTX", "EventId": "4625"}]
        case.export(target, View(bookmarks_only=True), include_annotations=True)
        exported = list(read_rows(target))
        assert len(exported) == 1 and exported[0]["EventId"] == "4625"
        assert exported[0]["Fireblade_Note"] == "reviewed"
        case.add_derived_columns(
            [{"name": "Event copy", "operation": "expression", "expression": "[EventId]"}]
        )
        assert case.page(View(filters=[Filter(event, "eq", "4625")]))[0][-1] == "4625"
    finally:
        case.close()
    reopened = Case(merged[0]["path"])
    try:
        assert reopened.rows_by_ids([3])[3][event + 1] == "4625"
        assert reopened.page(View(search="update.exe"))[0][-3:] == ("update.exe", "aa", None)
        assert reopened.bookmarks() == {3: "reviewed"}
    finally:
        reopened.close()


@pytest.mark.parametrize("columnar", [False, True])
def test_sparse_combined_chronology_and_ioc_keep_original_fields(tmp_path, monkeypatch, columnar):
    import json

    from fireblade.core import collection_organization
    from fireblade.core.ioc_hunt import parse_indicators
    from fireblade.core.ioc_results import hunt
    from fireblade.core.models import AnalysisSnapshot
    from fireblade.core.timeline import TimelineStore
    from fireblade.core.workspace_reader import WorkspaceReader

    documents, files = evidence(tmp_path)
    collection = FakeCollection(tmp_path, documents, files, "combined")
    collection._cases = set()
    (collection.output / "analyses").mkdir()
    monkeypatch.setattr(collection_organization, "MAX_COLUMNS", 3)
    if columnar:
        from fireblade.core import columnar_union

        monkeypatch.setattr(columnar_union, "MIN_SOURCE_ROWS", 1)
        monkeypatch.setattr(columnar_union, "MIN_TOTAL_ROWS", 1)
        monkeypatch.setattr(columnar_union, "MIN_WIDTH", 1)
        monkeypatch.setattr(collection_organization, "_small_candidate", lambda _doc: False)
    organize(collection)
    item = collection.report["documents"][0]
    assert bool(item["source"].get("columnar_shapes")) == columnar
    doc = AnalysisSnapshot(
        item["path"], item["source"], View.from_json(json.dumps(item["view"])), b""
    )
    from fireblade.core.investigation_report import build_report

    report = build_report(
        WorkspaceReader([doc]), "Sparse evidence", bookmarks_only=False, row_ids={doc.path: [4]}
    )
    assert report["records"] == 1 and not report["errors"]
    assert "<th>Application Name</th><td><pre>update.exe</pre>" in report["html"]
    assert "<th>SHA1</th><td><pre>aa</pre>" in report["html"]
    timeline = TimelineStore(memory_mb=128)
    try:
        sources = timeline.build(WorkspaceReader([doc]), {})
        assert [(source["rows"], source["dated"]) for source in sources] == [(4, 3)]
        assert timeline.page(text="Security")["count"] == 1
    finally:
        timeline.close()
    store = hunt(WorkspaceReader([doc]), parse_indicators("update.exe"), tmp_path / "hunts")
    try:
        assert store.metadata["scanned_rows"] == 4
        assert store.metadata["matching_fields"] == 1
        assert store.page()["count"] == 1
    finally:
        store.close()
    from fireblade.core.case_package import export_package, import_package
    from fireblade.core.investigations import InvestigationLibrary
    from fireblade.core.sessions import read_session

    library = InvestigationLibrary(tmp_path / "cases")
    data = library.create("Sparse portable", "")
    data = library.save(data["id"], [doc], 0, [], None, data["revision"])
    package = tmp_path / "combined.fireblade-case"
    export_package(library, data, [doc], 0, package, include_sources=True)
    destination = InvestigationLibrary(tmp_path / "restored")
    restored = import_package(destination, package)["case"]
    snapshots, active = read_session(destination.session_path(restored))
    assert active == 0 and len(snapshots) == 1
    portable = Case(snapshots[0].path)
    try:
        assert portable.sparse and portable.count(View()) == 4
        assert portable.page(View(search="update.exe"))[0][-2:] == ("update.exe", "aa")
    finally:
        portable.close()


def test_cancelled_sparse_build_keeps_sources_and_publishes_nothing(tmp_path, monkeypatch):
    from fireblade.core import collection as collection_module
    from fireblade.core import collection_organization
    from fireblade.core.errors import OperationCancelled

    documents, files = evidence(tmp_path)
    collection = FakeCollection(tmp_path, documents, files, "combined")
    collection._cases = set()
    (collection.output / "analyses").mkdir()
    monkeypatch.setattr(collection_organization, "MAX_COLUMNS", 3)
    before = {doc["path"]: Path(doc["path"]).read_bytes() for doc in documents}
    checks = 0

    def cancel_after_copy():
        nonlocal checks
        checks += 1
        if checks == 2:
            raise OperationCancelled()

    monkeypatch.setattr(collection_module, "check_cancel", cancel_after_copy)
    with pytest.raises(OperationCancelled):
        organize(collection)
    assert collection.report["documents"] == documents
    assert "raw_documents" not in collection.report
    assert not collection._cases and collection._active_case is None
    assert not list((collection.output / "analyses").iterdir())
    assert not list((collection.output / "results").iterdir())
    assert before == {doc["path"]: Path(doc["path"]).read_bytes() for doc in documents}


def test_combined_timeline_uses_common_time_when_an_original_timestamp_is_not_a_date(
    tmp_path, monkeypatch
):
    from fireblade.core import collection_organization
    from fireblade.core.models import AnalysisSnapshot
    from fireblade.core.timeline import TimelineStore
    from fireblade.core.workspace_reader import WorkspaceReader

    documents, files = evidence(tmp_path)
    telemetry = analysis(
        tmp_path, "configuration", ["Timestamp", "Setting"], [["not-a-date", "true"]]
    )
    documents.append(telemetry)
    files.append(
        dict(
            path="configuration.csv",
            runs=[
                dict(
                    tool="native",
                    outputs=[dict(csv="configuration.csv", analysis=telemetry["path"])],
                )
            ],
        )
    )
    event_time = "2026-11-17T10:03:00Z"
    network = analysis(
        tmp_path, "network", ["TimeCreated", "SourceIP"], [[event_time, "192.0.2.21"]]
    )
    documents.append(network)
    files.append(
        dict(
            path="network.csv",
            runs=[dict(tool="native", outputs=[dict(csv="network.csv", analysis=network["path"])])],
        )
    )
    collection = FakeCollection(tmp_path, documents, files, "combined")
    collection._cases = set()
    (collection.output / "analyses").mkdir()
    monkeypatch.setattr(collection_organization, "MAX_COLUMNS", 3)
    organize(collection)
    item = collection.report["documents"][0]
    # Ignoring grid filters must not make an unrelated Timestamp column the
    # clock of every file in the combined collection.
    document = AnalysisSnapshot(item["path"], item["source"], View(), b"")
    store = TimelineStore(memory_mb=128)
    try:
        sources = store.build(WorkspaceReader([document]), {})
        assert sources[0]["rows"] == 6 and sources[0]["dated"] == 4
        assert sources[0]["column"] == 3
        explicit = item["source"]["headers"].index("Timestamp")
        sources = store.build(WorkspaceReader([document]), {document.path: explicit})
        assert sources[0]["column"] == explicit and sources[0]["dated"] == 0
    finally:
        store.close()
    from fireblade.core.ioc_hunt import parse_indicators
    from fireblade.core.ioc_results import hunt

    hunted = hunt(WorkspaceReader([document]), parse_indicators("192.0.2.21"), tmp_path / "hunts")
    try:
        assert hunted.page()["rows"][0][8] == event_time
    finally:
        hunted.close()


@pytest.mark.parametrize("storage_format", ["sparse-union-v1", "unrecognized"])
def test_received_analysis_cannot_claim_an_incompatible_storage_format(tmp_path, storage_format):
    import json

    document = analysis(tmp_path, "source", ["Field", "Value"], [["a", "b"]])
    case = Case(document["path"])
    info = dict(case.info, storage_format=storage_format)
    case.db.execute("UPDATE metadata SET value=? WHERE key='source'", [json.dumps(info)])
    case.close()
    with pytest.raises(ValueError, match="stockage|Schéma"):
        Case(document["path"])


def test_sparse_common_clock_keeps_its_original_field_and_zone(tmp_path, monkeypatch):
    from fireblade.core import collection_organization
    from fireblade.core.models import AnalysisSnapshot
    from fireblade.core.timeline import TimelineStore, utc_label
    from fireblade.core.workspace_reader import WorkspaceReader

    doc = analysis(
        tmp_path,
        "visits",
        ["LastModifiedTimeUTC", "LastVisitTime", "User"],
        [["2026-04-04 12:00:00", "", "a"], ["", "2026-04-05 13:00:00", "b"]],
    )
    files = [
        dict(
            path="visits.csv",
            runs=[dict(tool="native", outputs=[dict(csv="visits.csv", analysis=doc["path"])])],
        )
    ]
    collection = FakeCollection(tmp_path, [doc], files, "combined")
    collection._cases = set()
    (collection.output / "analyses").mkdir()
    monkeypatch.setattr(collection_organization, "MAX_COLUMNS", 1)
    organize(collection)
    item = collection.report["documents"][0]
    document = AnalysisSnapshot(item["path"], item["source"], View(), b"")
    store = TimelineStore(memory_mb=64)
    try:
        combined = Case(item["path"])
        try:
            assert combined.db.execute("SELECT c3 FROM events ORDER BY __row_id").fetchall() == [
                ("2026-04-04 12:00:00",),
                ("2026-04-05 13:00:00",),
            ]
        finally:
            combined.close()
        store.build(WorkspaceReader([document]), {}, timezones={document.path: "Europe/Paris"})
        assert [(utc_label(r[2]), r[8], r[7]) for r in store.page()["rows"]] == [
            ("2026-04-04 12:00:00 UTC", "LastModifiedTimeUTC", False),
            ("2026-04-05 11:00:00 UTC", "LastVisitTime", True),
        ]
    finally:
        store.close()


def test_cancellation_after_memory_fallback_never_removes_original_grids(tmp_path, monkeypatch):
    import duckdb

    from fireblade.core.collection import OperationCancelled

    documents, files = evidence(tmp_path)
    collection = FakeCollection(tmp_path, documents, files, "artifacts")

    def memory_limit(*args, **kwargs):
        raise duckdb.OutOfMemoryException("synthetic memory limit")

    def cancel_at_fallback(message):
        if "Keeping original grids" in message:
            raise OperationCancelled()

    from fireblade.core import collection_organization, sparse_union

    monkeypatch.setattr(collection_organization, "_build_dense_grid", memory_limit)
    monkeypatch.setattr(sparse_union, "build_sparse_grid", memory_limit)
    monkeypatch.setattr(collection, "progress", cancel_at_fallback)
    before = {doc["path"]: Path(doc["path"]).read_bytes() for doc in documents}
    with pytest.raises(OperationCancelled):
        organize(collection)
    assert before == {path: Path(path).read_bytes() for path in before}


def test_wide_artifact_family_is_never_split(tmp_path, monkeypatch):
    from fireblade.core import collection_organization

    documents, files = evidence(tmp_path)
    collection = FakeCollection(tmp_path, documents, files, "artifacts")
    monkeypatch.setattr(collection_organization, "MAX_COLUMNS", 2)
    organize(collection)
    merged = {doc["source"]["label"]: doc for doc in collection.report["documents"]}
    assert set(merged) == {"EVTX", "Amcache"}
    case = Case(merged["EVTX"]["path"], read_only=True)
    try:
        assert case.sparse
        assert case.count(View()) == 3
        assert {row[case.headers.index("Channel") + 1] for row in case.page(View())} == {
            "Application",
            "System",
            "Security",
        }
    finally:
        case.close()


def test_dense_native_merge_has_provenance_and_no_full_csv_copy(tmp_path):
    import hashlib
    import json

    documents, files = evidence(tmp_path)
    collection = FakeCollection(tmp_path, documents, files, "combined")
    organize(collection)
    merged = collection.report["documents"][0]
    info = merged["source"]
    manifest = Path(info["path"])
    assert not list((collection.output / "results").rglob("*.csv"))
    assert hashlib.sha256(manifest.read_bytes()).hexdigest() == info["sha256"]
    assert json.loads(manifest.read_bytes())["sources"] == info["row_sources"]
    assert [ref["first_row"] for ref in info["row_sources"]] == [1, 2, 3, 4]
    assert [ref["path"] for ref in info["row_sources"]] == [doc["path"] for doc in documents]
    case = Case(merged["path"], read_only=True)
    try:
        assert case.count(View()) == 4
        assert case.rows_by_ids([1, 4])[1][case.headers.index("EventId") + 1] == "4624"
        assert (
            case.rows_by_ids([1, 4])[4][case.headers.index("Application Name") + 1] == "update.exe"
        )
    finally:
        case.close()


def test_dense_merge_rejects_duplicate_row_identifiers(tmp_path):
    documents, files = evidence(tmp_path)
    case = Case(documents[0]["path"])
    try:
        # The schema by itself does not establish row identifier uniqueness.
        case.db.execute("INSERT INTO events SELECT * FROM events")
    finally:
        case.close()
    collection = FakeCollection(tmp_path, documents, files, "combined")
    with pytest.raises(Exception, match="inconsistent row identifiers"):
        organize(collection)
    assert collection.report["documents"] == documents
    assert not list((collection.output / "analyses").iterdir())
    assert not list((collection.output / "results").iterdir())


@pytest.mark.parametrize("sparse", [False, True])
@pytest.mark.parametrize("mode", ["artifacts", "combined"])
def test_large_sources_need_no_writable_copy_beside_the_original_grid(
    tmp_path, sparse, mode, monkeypatch
):
    from fireblade.core import collection_organization

    doc = analysis(
        tmp_path, "evtx", ["ID", "Label"], [[f"{n:04}", f"record-{n}"] for n in range(1200)]
    )
    files = [
        dict(
            path="System.evtx",
            runs=[dict(tool="EvtxECmd", outputs=[dict(csv="System.csv", analysis=doc["path"])])],
        )
    ]
    collection = FakeCollection(tmp_path, [doc], files, mode)
    if sparse:
        monkeypatch.setattr(collection_organization, "MAX_COLUMNS", 1)
    # A read-only original need not provide writable staging space beside its DB.
    # A file occupies the default spill path on Windows and POSIX alike.
    spill = Path(doc["path"] + ".tmp")
    spill.write_bytes(b"keep")
    organize(collection)
    [item] = collection.report["documents"]
    case = Case(item["path"], read_only=True)
    try:
        assert case.sparse == sparse
        assert case.count(View()) == 1200
        records = case.rows_by_ids([1, 1200])
        field = case.headers.index("ID") + 1
        assert records[1][field] == "0000"
        assert records[1200][field] == "1199"
    finally:
        case.close()
    assert spill.read_bytes() == b"keep"


@pytest.mark.parametrize("sparse", [False, True])
def test_native_union_uses_bounded_ranges_and_stable_row_ids(tmp_path, monkeypatch, sparse):
    from fireblade.core import collection_organization

    doc = analysis(tmp_path, "prefetch", ["Entry", "Field"], [[n, f"value-{n}"] for n in range(5)])
    files = [
        dict(
            path="Prefetch.csv",
            runs=[dict(tool="native", outputs=[dict(csv="Prefetch.csv", analysis=doc["path"])])],
        )
    ]
    collection = FakeCollection(tmp_path, [doc], files, "combined")
    monkeypatch.setattr(collection_organization, "MERGE_BATCH_ROWS", 2)
    if sparse:
        monkeypatch.setattr(collection_organization, "MAX_COLUMNS", 1)
    organize(collection)
    item = collection.report["documents"][0]
    case = Case(item["path"], read_only=True)
    try:
        assert case.sparse == sparse
        assert case.info["rows"] == 5
        col = case.headers.index("Field")
        assert [(row[0], row[col + 1]) for row in case.page(View())] == [
            (i + 1, f"value-{i}") for i in range(5)
        ]
    finally:
        case.close()
    assert not list(tmp_path.rglob("records.parquet"))
    assert not collection._cases and collection._active_case is None


@pytest.mark.parametrize(
    "mode, sparse", [("combined", False), ("combined", True), ("artifacts", False)]
)
def test_bounded_parallel_small_grid_batches_keep_exact_source_order(
    tmp_path, monkeypatch, mode, sparse
):
    import json

    from fireblade.core import collection_organization
    from fireblade.core.settings import Settings

    documents, files = [], []
    for i in range(8):
        headers = ["TimeCreated", "Value", "First" if i % 2 == 0 else "Second"]
        doc = analysis(
            tmp_path,
            f"amcache-{i:02d}",
            headers,
            [["2026-11-01T10:00:00Z", str(i), ""], ["2026-11-01T10:00:01Z", f"r{i}", "data"]],
        )
        documents.append(doc)
        files.append(
            dict(
                path=f"original-{i}.csv",
                runs=[
                    dict(
                        tool="native", outputs=[dict(csv=f"amcache-{i}.csv", analysis=doc["path"])]
                    )
                ],
            )
        )
    collection = FakeCollection(tmp_path, documents, files, mode)
    collection.settings = Settings(memory_mb=512, threads=4)
    monkeypatch.setattr(collection_organization, "SMALL_BATCH_ROWS", 4)
    writes = []
    monkeypatch.setattr(
        collection_organization, "rows_written", lambda _, count: writes.append(count)
    )
    if sparse:
        monkeypatch.setattr(collection_organization, "MAX_COLUMNS", 1)
    prepared = []
    lock = threading.Lock()
    original = collection_organization._prepare_small

    def prepare(*args):
        result = original(*args)
        with lock:
            prepared.append(args[1]["path"])
        return result

    monkeypatch.setattr(collection_organization, "_prepare_small", prepare)
    organize(collection)
    if mode == "artifacts":
        assert writes == [4] * 4
    assert set(prepared) == {doc["path"] for doc in documents}
    item = collection.report["documents"][0]
    case = Case(item["path"], read_only=True)
    try:
        assert case.sparse == sparse
        assert case.count(View()) == 16
        rows = case.page(View(), limit=16)
        assert [row[0] for row in rows] == list(range(1, 17))
        value = case.headers.index("Value") + 1
        assert [row[value] for row in rows] == [
            value for i in range(8) for value in (str(i), f"r{i}")
        ]
        first, second = case.headers.index("First") + 1, case.headers.index("Second") + 1
        for i, row in enumerate(rows):
            assert row[second if (i // 2) % 2 == 0 else first] is None
        manifest = json.loads(Path(case.info["path"]).read_bytes())
        assert [r["path"] for r in manifest["sources"]] == [doc["path"] for doc in documents]
        assert [r["first_row"] for r in manifest["sources"]] == list(range(1, 16, 2))
    finally:
        case.close()
    assert not collection._cases and collection._active_case is None
    assert not list(tmp_path.rglob("records.parquet"))


def test_many_source_references_use_manifest_only_storage_before_metadata_limit(
    tmp_path, monkeypatch
):
    from fireblade.core import collection_organization

    documents, files = evidence(tmp_path)
    collection = FakeCollection(tmp_path, documents, files, "combined")
    monkeypatch.setattr(collection_organization, "MAX_INLINE_REFERENCE_BYTES", 1)
    organize(collection)
    item = collection.report["documents"][0]
    assert item["source"]["storage_format"] == "sparse-union-v1"
    assert "row_sources" not in item["source"]
    case = Case(item["path"], read_only=True)
    try:
        assert case.count(View()) == 4
    finally:
        case.close()


def test_cancel_parallel_source_prefetch_cleans_staged_union(tmp_path, monkeypatch):
    from fireblade.core import collection_organization
    from fireblade.core.errors import OperationCancelled, cancellation_scope
    from fireblade.core.settings import Settings

    documents, files = evidence(tmp_path)
    collection = FakeCollection(tmp_path, documents, files, "combined")
    collection.settings = Settings(memory_mb=512, threads=4)
    stop = threading.Event()
    original = collection_organization._prepare_small

    def prepare(*args):
        result = original(*args)
        stop.set()
        return result

    monkeypatch.setattr(collection_organization, "_prepare_small", prepare)
    before = {doc["path"]: Path(doc["path"]).read_bytes() for doc in documents}
    with cancellation_scope(stop), pytest.raises(OperationCancelled):
        organize(collection)
    assert collection.report["documents"] == documents
    assert not list((collection.output / "analyses").iterdir())
    assert not list((collection.output / "results").iterdir())
    assert not collection._cases and collection._active_case is None
    assert before == {path: Path(path).read_bytes() for path in before}


@pytest.mark.parametrize("persistent", [False, True])
def test_transient_storage_sync_failure_retries_only_staged_family(
    tmp_path, monkeypatch, persistent
):
    import duckdb

    from fireblade.core import collection_organization
    from fireblade.core.settings import Settings

    documents, files = evidence(tmp_path)
    collection = FakeCollection(tmp_path, documents, files, "artifacts")
    collection.settings = Settings(memory_mb=512, threads=4)
    original = collection_organization._build_dense_grid
    attempts = []

    def build(collection, title, *args):
        attempts.append((title, collection.settings.threads))
        if title == "Amcache" and (
            persistent or attempts.count(("Amcache", 4)) == 1 and collection.settings.threads == 4
        ):
            raise duckdb.FatalException(
                "FATAL Error: Failed to create checkpoint because of error: fsync failed!"
            )
        return original(collection, title, *args)

    monkeypatch.setattr(collection_organization, "_build_dense_grid", build)
    before = {doc["path"]: Path(doc["path"]).read_bytes() for doc in documents}
    if persistent:
        with pytest.raises(duckdb.FatalException, match="fsync failed"):
            organize(collection)
        assert collection.report["documents"] == documents
        assert not list((collection.output / "analyses").iterdir())
        assert not list((collection.output / "results").iterdir())
    else:
        organize(collection)
        assert len(collection.report["documents"]) == 2
        assert sum(doc["source"]["rows"] for doc in collection.report["documents"]) == 4
    assert attempts == [("EVTX", 4), ("Amcache", 4), ("Amcache", 1)]
    assert collection.settings.threads == 4
    assert before == {path: Path(path).read_bytes() for path in before}
    assert not collection._cases and collection._active_case is None


def test_failed_staged_union_cleans_its_wal_and_spill_only(tmp_path):
    from fireblade.core.collection_organization import _remove_staged_grid

    original = tmp_path / "original.timeline"
    original.touch()
    target = tmp_path / "staged.timeline"
    target.touch()
    wal = Path(str(target) + ".wal")
    wal.touch()
    spill = Path(str(target) + ".tmp")
    spill.mkdir()
    (spill / "chunk").touch()
    manifest = tmp_path / "staged.json"
    manifest.touch()
    _remove_staged_grid(target, manifest)
    assert list(tmp_path.iterdir()) == [original]
