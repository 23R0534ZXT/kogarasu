"""The investigation report takes the desktop dialog's options: selection, limit, chart, coverage."""

import base64
import json
import struct
import zlib
from hashlib import sha256
from pathlib import Path

import pytest
from _audit import standard_csv

from fireblade.core.investigations import InvestigationLibrary
from fireblade.web.service import Library, ServiceError


def _png():
    def chunk(kind, data):
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    raw = zlib.compress(b"\x00\xff\x00\x00")
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", raw)
        + chunk(b"IEND", b"")
    )


@pytest.fixture()
def library(tmp_path):
    root = tmp_path / "cases"
    root.mkdir()
    source = tmp_path / "events.csv"
    source.write_text(standard_csv())
    lib = Library(root)
    identifier = InvestigationLibrary(root).create("Report case", "", "windows")["id"]
    lib.import_source(identifier, source, organization="files")
    yield lib, identifier
    lib.close()


def _html(lib, identifier, result):
    return (lib.library.folder(identifier) / "reports" / result["name"]).read_text(encoding="utf-8")


def test_only_the_rows_selected_in_the_active_grid_are_in_the_report(library):
    lib, identifier = library
    result = lib.report(
        identifier, "Selection", selected={"index": 0, "row_ids": [2, 3, 5]}, bookmarks_only=True
    )
    assert result["records"] == 3


@pytest.mark.parametrize(
    ("organization", "portable_copies"),
    [("files", 0), ("artifacts", 0), ("artifacts", 1), ("sparse", 2)],
)
def test_report_identifies_the_original_record_and_hash(
    tmp_path, monkeypatch, organization, portable_copies
):
    from fireblade.core import collection_organization

    folder = tmp_path / "evidence"
    folder.mkdir()
    first = folder / "amcache-a.csv"
    first.write_text("RecordID,Host\nA-FIRST,LAB-A\nA-SECOND,LAB-A\n", encoding="utf-8")
    source = folder / "amcache-b.csv"
    source.write_text("RecordID,Host\nB-FIRST,LAB-B\nB-SECOND,LAB-B\n", encoding="utf-8")
    digest = sha256(source.read_bytes()).hexdigest()
    layout = organization
    if organization == "sparse":
        monkeypatch.setattr(collection_organization, "MAX_COLUMNS", 1)
        layout = "combined"

    lib = Library(tmp_path / "cases")
    try:
        identifier = lib.create_case("Report source identity", "", "windows")["id"]
        lib.import_source(identifier, folder, organization=layout)
        for _ in range(portable_copies):
            lib.export_package(identifier)
            identifier = lib.import_package(lib.package_file(identifier))["id"]

        grids = lib.case(identifier)["analyses"]
        if organization == "files":
            index = next(grid["index"] for grid in grids if grid["label"] == source.name)
            row = 2
        else:
            [grid] = grids
            index, row = grid["index"], 4
            assert bool(grid["source_info"].get("storage_format")) == (organization == "sparse")
        result = lib.report(
            identifier, "Selected source record", selected={"index": index, "row_ids": [row]}
        )
        assert result["records"] == 1 and not result["errors"]
        markup = _html(lib, identifier, result)
        assert "<h3>Source record no. 2</h3>" in markup
        assert source.name in markup and digest in markup
        assert "B-SECOND" in markup and "A-SECOND" not in markup and "B-FIRST" not in markup
    finally:
        lib.close()


def test_report_does_not_use_a_changed_sparse_source_manifest(library, tmp_path, monkeypatch):
    from fireblade.core import collection_organization

    lib, identifier = library
    folder = tmp_path / "sparse-source"
    folder.mkdir()
    for name in ("a", "b"):
        (folder / f"{name}.csv").write_text(f"Host,RecordID\nLAB,{name.upper()}-ONLY\n")
    monkeypatch.setattr(collection_organization, "MAX_COLUMNS", 1)
    lib.import_source(identifier, folder, organization="combined")
    grid = next(
        item
        for item in lib.case(identifier)["analyses"]
        if item["source_info"].get("storage_format")
    )
    manifest_path = Path(grid["source_info"]["path"])
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    false_digest = "f" * 64
    manifest["sources"][1]["source_sha256"] = false_digest
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    selected = {"index": grid["index"], "row_ids": [2]}
    result = lib.report(identifier, "Source manifest changed", selected=selected)
    markup = _html(lib, identifier, result)
    assert result["records"] == 1 and "B-ONLY" in markup
    assert "<h3>Analysis row no. 2</h3>" in markup and false_digest not in markup


def test_an_empty_selection_is_refused(library):
    lib, identifier = library
    with pytest.raises(ServiceError):
        lib.report(identifier, "Nothing", selected={"index": 0, "row_ids": []})


def test_the_findings_limit_bounds_the_report(library):
    lib, identifier = library
    every = lib.report(identifier, "All", bookmarks_only=False, limit=2000)
    few = lib.report(identifier, "Few", bookmarks_only=False, limit=7)
    assert every["records"] > 7 and few["records"] == 7


def test_the_timeline_chart_and_its_caption_ride_in_the_report(library):
    lib, identifier = library
    png = base64.b64encode(_png()).decode("ascii")
    result = lib.report(
        identifier,
        "Chart",
        selected={"index": 0, "row_ids": [1]},
        timeline={"png": png, "caption": "Visible view of the timeline"},
    )
    text = _html(lib, identifier, result)
    assert png[:40] in text and "Visible view of the timeline" in text


def test_the_last_coverage_check_is_part_of_the_report(library):
    lib, identifier = library
    coverage = lib.coverage(identifier)
    assert coverage["saved"]
    result = lib.report(identifier, "Coverage", selected={"index": 0, "row_ids": [1]})
    text = _html(lib, identifier, result)
    assert f"Snapshot of {coverage['report']['created'][:10]}" in text
    assert "last check performed" in text
    assert "No coverage check attached" not in text


def test_the_date_columns_apply_the_recorded_offset_and_keep_the_fraction(tmp_path):
    from test_browser_findings import _alerts_text

    root = tmp_path / "cases"
    root.mkdir()
    source = tmp_path / "Alertes Hayabusa.csv"
    stamp = "2026-11-02T10:00:00.1234+05:30"
    source.write_text(
        _alerts_text().replace("2026-11-02T10:00:00Z", stamp, 1), encoding="utf-8-sig"
    )
    lib = Library(root)
    try:
        identifier = InvestigationLibrary(root).create("Dates", "", "windows")["id"]
        lib.import_source(identifier, source, organization="files")
        plain = lib.rows(identifier, 0, limit=1)
        assert plain["timestamps"], "a recognised profile names its date columns"
        raw = plain["rows"][0][1 + plain["timestamps"][0]]
        assert raw == "2026-11-02T04:30:00.123400000Z"
        iso = lib.rows(identifier, 0, limit=1, date_format="iso")["rows"][0][
            1 + plain["timestamps"][0]
        ]
        iso7 = lib.rows(identifier, 0, limit=1, date_format="iso7")["rows"][0][
            1 + plain["timestamps"][0]
        ]
        custom = lib.rows(
            identifier,
            0,
            limit=1,
            date_format="custom",
            date_pattern="dd/MM/yyyy HH:mm:ss.fffffff zzz",
        )["rows"][0][1 + plain["timestamps"][0]]
        assert iso == "2026-11-02 04:30:00.123400000Z"
        assert iso7 == "2026-11-02 04:30:00.123400000Z"
        assert custom == "02/11/2026 04:30:00.123400000 +00:00"
    finally:
        lib.close()


def test_the_resource_preferences_are_kept_and_reach_the_engine(tmp_path):
    lib = Library(tmp_path)
    try:
        assert lib.preferences()["resource_memory_mb"] == 0
        saved = lib.set_preferences(
            {"resource_memory_mb": 1536, "query_threads": 2, "parsing_threads": 3}
        )
        assert (saved["resource_memory_mb"], saved["query_threads"], saved["parsing_threads"]) == (
            1536,
            2,
            3,
        )
        assert lib._settings().memory_mb == 1536 and lib._settings().threads == 2
        assert lib._settings("parsing").threads == 3
        with pytest.raises(ServiceError):
            lib.set_preferences({"query_threads": 99})
    finally:
        lib.close()


def test_the_coverage_plan_the_analyst_adjusts_is_the_one_audited(library):
    lib, identifier = library
    plan = lib.coverage(identifier, "windows", expected_tools=["EvtxECmd"])
    assert "EvtxECmd" in plan["families"]
