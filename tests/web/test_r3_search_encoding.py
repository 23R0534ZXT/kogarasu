"""Derived search grids and analyst-selected decoding preserve source evidence."""

import json

from fireblade.core.engine import Case
from fireblade.core.investigations import InvestigationLibrary
from fireblade.web.service import Library


def test_repeated_search_reuses_results_and_new_import_invalidates(tmp_path, monkeypatch):
    store = InvestigationLibrary(tmp_path / "cases")
    identifier = store.create("Reusable search", "", "windows")["id"]
    sample = tmp_path / "one.csv"
    sample.write_text("Name,Message\nPC1,Needle 1\nPC2,Other\n")
    later = tmp_path / "two.csv"
    later.write_text("Name,Message\nPC3,Needle 2\n")
    service = Library(store.root)
    try:
        service.import_source(identifier, sample)
        first = service.search(identifier, "Needle", limit=8)
        assert first["total"] == 1
        original = Case.count
        calls = []

        def observed_count(case, *args, **kwargs):
            calls.append(case.path)
            return original(case, *args, **kwargs)

        monkeypatch.setattr(Case, "count", observed_count)
        repeated = service.search(identifier, "Needle", limit=8)
        assert repeated == first
        assert calls == []
        assert service.cached_search(identifier, "Needle", "case") == first
        service.import_source(identifier, later)
        assert service.cached_search(identifier, "Needle", "case") is None
        assert service.search(identifier, "Needle", limit=8)["total"] == 2
        assert calls
    finally:
        service.close()


def test_redecode_original_text_preserves_old_view_and_records_codec(tmp_path):
    store = InvestigationLibrary(tmp_path / "cases")
    identifier = store.create("Re-decode a source", "", "windows")["id"]
    sample = tmp_path / "volatile.txt"
    content = b"Host,User\nPC01,\x80\n"
    sample.write_bytes(content)
    service = Library(store.root)
    try:
        service.import_source(identifier, sample, encoding="latin-1", delimiter=",")
        original = service.rows(identifier, 0)
        assert "\x80" in str(original["rows"]) or any(
            "\x80" in str(cell) for row in original["rows"] for cell in row
        )
        collection = service.case(identifier)["collections"][0]["name"]
        result = service.retry_file(identifier, collection, str(sample), "text", encoding="cp1252")
        assert result["analyses_added"] == 1
        assert result["encoding"] == "cp1252"
        decoded = service.rows(identifier, result["first_analysis"])
        assert any("€" in str(cell) for row in decoded["rows"] for cell in row)
        assert service.rows(identifier, 0)["rows"] == original["rows"]
        assert sample.read_bytes() == content
        report = json.loads(
            (store.folder(identifier) / "collections" / collection / "collection.json").read_text()
        )
        assert report["files"][0]["runs"][-1]["encoding"] == "cp1252"
    finally:
        service.close()


def test_library_search_reuses_each_case_and_pages_without_cross_case_results(
    tmp_path, monkeypatch
):
    store = InvestigationLibrary(tmp_path / "cases")
    one, two = (store.create(name, "", "windows")["id"] for name in ("First case", "Second case"))
    service = Library(store.root)
    try:
        a, b = tmp_path / "first.csv", tmp_path / "second.csv"
        a.write_text("Message\n" + "".join(f"Needle A{i}\n" for i in range(65)))
        b.write_text("Message\nNeedle B\n")
        service.import_source(one, a)
        service.import_source(two, b)
        found = service.search_library(one, "Needle", lambda _: None)
        assert found["total"] == 66
        assert [result["case"] for result in found["cases"]] == [one, two]
        assert service.cached_search(one, "Needle", "library") == found
        page = service.search(one, "Needle", limit=50, index=0, offset=50)
        assert len(page["analyses"][0]["rows"]) == 15
        assert page["analyses"][0]["rows"][0]["matches"][0]["value"] == "Needle A50"

        called = []
        original = Case.count

        def observe(case, *args, **kwargs):
            called.append(case.path)
            return original(case, *args, **kwargs)

        monkeypatch.setattr(Case, "count", observe)
        assert service.search_library(one, "Needle", lambda _: None) == found
        assert not called
        third = tmp_path / "third.csv"
        third.write_text("Message\nNeedle C\n")
        service.import_source(two, third)
        assert service.cached_search(one, "Needle", "library") is None
        assert service.search_library(one, "Needle", lambda _: None)["total"] == 67
        # Only the changed case needs scanning; the original case is still cached.
        assert called and all(two in str(path) for path in called)
    finally:
        service.close()


def test_encoding_override_refuses_unrecorded_files(tmp_path):
    import pytest

    from fireblade.web.service import ServiceError

    store = InvestigationLibrary(tmp_path / "cases")
    case_id = store.create("Tracked sources only", "", "windows")["id"]
    original = tmp_path / "recorded.txt"
    original.write_text("Recorded evidence\n")
    other = tmp_path / "unrecorded.txt"
    other.write_text("Not part of this case\n")
    service = Library(store.root)
    try:
        service.import_source(case_id, original)
        collection = service.case(case_id)["collections"][0]["name"]
        with pytest.raises(ServiceError, match="recorded in this collection"):
            service.retry_file(case_id, collection, str(other), "text", encoding="cp1252")
        assert len(service.case(case_id)["analyses"]) == 1
    finally:
        service.close()


def test_adding_a_derived_field_invalidates_an_identical_cached_query(tmp_path):
    store = InvestigationLibrary(tmp_path / "cases")
    identifier = store.create("Derived case", "", "windows")["id"]
    source = tmp_path / "dates.csv"
    source.write_text("Timestamp\n2026-12-01 10:00:00\n")
    service = Library(store.root)
    try:
        service.import_source(identifier, source)
        result = service.search(identifier, "2026", limit=8)
        assert service.cached_search(identifier, "2026", "case") == result
        service.add_derived(
            identifier,
            0,
            {
                "name": "UTC time",
                "operation": "timestamp",
                "columns": ["Timestamp"],
                "format": "iso",
            },
        )
        assert service.cached_search(identifier, "2026", "case") is None
        new = service.search(identifier, "2026", limit=8)
        assert new["cache_id"] != result["cache_id"]
        assert new["total"] == result["total"]
    finally:
        service.close()
