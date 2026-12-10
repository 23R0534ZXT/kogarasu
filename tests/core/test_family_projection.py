import json
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

from fireblade.core import collection_organization as organization
from fireblade.core import family_projection
from fireblade.core.collection import Collection
from fireblade.core.engine import Case
from fireblade.core.models import View
from fireblade.core.settings import Settings


@pytest.fixture
def mixed(tmp_path, monkeypatch):
    source = tmp_path / "input"
    source.mkdir()
    collection = Collection(
        source,
        tmp_path / "case",
        SimpleNamespace(root=tmp_path),
        settings=Settings(memory_mb=256, threads=1),
    )
    (collection.output / "results").mkdir(parents=True)
    for i, (family, text) in enumerate(
        (
            ("A", "Value,value,TimeCreated\nx,y,2026-01-02T03:04:05Z\n"),
            ("B", "Branch,Value\nq,other\nr,\n"),
            ("A", "Third,Value,Other\né,0001,z\n"),
            ("B", "Missing,Branch\n,second\n"),
            ("A", "Value,Clock\nlast,raw\n"),
        )
    ):
        csv = source / f"{i}.csv"
        csv.write_text(text, encoding="utf-8")
        raw = collection._import_once(csv, "native", View(), False, collection.settings)
        collection.report["documents"].append(raw)
        collection.report["files"].append(
            dict(
                path=str(csv),
                runs=[
                    dict(
                        tool="native",
                        outputs=[dict(csv=str(csv), analysis=raw["path"], family=family)],
                    )
                ],
            )
        )
    monkeypatch.setattr(organization, "MAX_COLUMNS", 1)
    original = list(collection.report["documents"])
    collection.report["organization"] = "artifacts"
    organization.organize(collection)
    families = collection.report["documents"]
    assert all(f.get("family_projection") for f in families)
    return collection, original, families


def global_grid(collection, original, families):
    collection.compact_families = families
    collection.report.update(organization="combined", documents=original)
    organization.organize(collection)
    (out,) = collection.report["documents"]
    with closing(Case(out["path"], read_only=True)) as case:
        rows = case.db.execute("SELECT * FROM events ORDER BY __row_id").fetchall()
    return (
        rows,
        out["source"]["headers"],
        json.loads(Path(out["source"]["path"]).read_bytes())["sources"],
    )


@pytest.mark.parametrize("change", ["none", "raw", "family", "manifest", "absent", "mid-copy"])
def test_family_shortcut_preserves_every_source_and_falls_back(mixed, monkeypatch, change):
    collection, original, families = mixed
    if change == "raw":
        with closing(Case(original[0]["path"])) as grid:
            grid.db.execute("UPDATE events SET c0='updated'")
    if change == "family":
        with closing(Case(families[0]["path"])) as grid:
            grid.db.execute("UPDATE events SET c0='untrusted'")
    if change == "manifest":
        Path(families[0]["source"]["path"]).write_text("{}")
    if change == "absent":
        families[0].pop("family_projection")
    expected = global_grid(collection, original, [])
    reused = []
    copy = family_projection.FamilyReader.copy

    def tracked(reader, run, offset):
        reused.extend(member[0]["path"] for member in run.members)
        yield from copy(reader, run, offset)
        if change == "mid-copy":
            raise family_projection.FamilyChanged("Intermediate changed")

    monkeypatch.setattr(family_projection.FamilyReader, "copy", tracked)
    before = len(list((collection.output / "analyses").glob("*.timeline")))
    assert global_grid(collection, original, families) == expected
    if change == "none":
        assert reused == [doc["path"] for doc in original]
    elif change == "mid-copy":
        assert reused == [original[0]["path"]]
    else:
        assert set(reused) == {original[1]["path"], original[3]["path"]}
    assert len(list((collection.output / "analyses").glob("*.timeline"))) == before + 1


def test_family_notes_and_cells_survive_while_other_families_are_reused(mixed):
    from fireblade.core.collection_annotations import capture, restore

    collection, original, families = mixed
    with closing(Case(families[0]["path"])) as family:
        family.bookmark(2, "record in the second A source")
        family.set_cell_note(2, family.headers.index("Third"), "original field")
    annotations = capture(collection)
    global_grid(collection, original, families)
    (merged,) = collection.report["documents"]
    assert merged["verification"]["projected_from_families"] == {
        "families": 1,
        "sources": 2,
        "rows": 3,
    }
    restore(collection, annotations)
    with closing(Case(merged["path"], read_only=True)) as grid:
        assert grid.db.execute("SELECT * FROM bookmarks ORDER BY row_id,column_id").fetchall() == [
            (4, -1, "record in the second A source"),
            (4, grid.headers.index("Third"), "original field"),
        ]


@pytest.mark.parametrize("compact_global", [False, True])
def test_dense_families_are_reused_with_the_same_rows_clocks_and_origins(
    mixed, monkeypatch, compact_global
):
    collection, original, _ = mixed
    collection.report.update(organization="artifacts", documents=original)
    monkeypatch.setattr(organization, "MAX_COLUMNS", 3000)
    organization.organize(collection)
    dense_families = collection.report["documents"]
    assert all(not d["source"].get("storage_format") for d in dense_families)
    if compact_global:
        monkeypatch.setattr(organization, "MAX_COLUMNS", 1)
    baseline = global_grid(collection, original, [])
    assert global_grid(collection, original, dense_families) == baseline
    (merged,) = collection.report["documents"]
    assert merged["verification"]["projected_from_families"] == {
        "families": 2,
        "sources": 5,
        "rows": 6,
    }
    with closing(Case(original[0]["path"])) as changed:
        changed.db.execute("UPDATE events SET c0='changed after family publication'")
    updated = global_grid(collection, original, [])
    assert global_grid(collection, original, dense_families) == updated
    (rebuilt,) = collection.report["documents"]
    assert rebuilt["verification"]["projected_from_families"] == {
        "families": 1,
        "sources": 2,
        "rows": 3,
    }


def test_adjacent_mixed_schemas_share_one_transfer_and_keep_their_own_clocks(mixed, monkeypatch):
    collection, docs, _ = mixed
    order = [docs[i] for i in (0, 2, 4, 1, 3)]
    order[1]["view"]["timestamp_columns"] = [0]
    monkeypatch.setattr(organization, "MAX_COLUMNS", 3000)
    collection.report.update(organization="artifacts", documents=order)
    organization.organize(collection)
    families = collection.report["documents"]
    monkeypatch.setattr(organization, "MAX_COLUMNS", 1)
    expected = global_grid(collection, order, [])
    ranges = []
    original = family_projection.FamilyReader.copy

    def observe(reader, run, start):
        ranges.append(len(run.members))
        yield from original(reader, run, start)

    monkeypatch.setattr(family_projection.FamilyReader, "copy", observe)
    assert global_grid(collection, order, families) == expected
    assert ranges == [3, 2]


@pytest.mark.parametrize("compact", [False, True])
def test_combined_preview_is_the_prefix_of_the_published_grid(mixed, monkeypatch, compact):
    collection, docs, families = mixed
    if not compact:
        monkeypatch.setattr(organization, "MAX_COLUMNS", 3000)
    samples = []
    collection.on_layout_preview = samples.append
    global_grid(collection, docs, families)
    (sample,) = [s for s in samples if s is not None]
    (document,) = collection.report["documents"]
    with closing(Case(document["path"], read_only=True)) as final:
        headers = final.headers[:12]
        fields = ",".join(final.column(i) for i in range(len(headers)))
        assert (
            sample["rows"]
            == final.db.execute(
                f"SELECT {fields} FROM events ORDER BY __row_id LIMIT 20"
            ).fetchall()
        )
        assert sample["columns"] == headers
        assert sample["total_columns"] == len(final.headers)
        assert sample["total_rows"] == final.info["rows"]


def test_combined_preview_is_withdrawn_before_retrying_from_raw(mixed, monkeypatch):
    collection, docs, families = mixed
    samples = []
    collection.on_layout_preview = samples.append
    verify = family_projection.verified_reuse

    def changed_at_publication(collection, reused):
        if reused:
            assert samples and samples[-1] is not None
            raise family_projection.FamilyChanged("Intermediate changed")
        return verify(collection, reused)

    monkeypatch.setattr(family_projection, "verified_reuse", changed_at_publication)
    global_grid(collection, docs, families)
    first, withdrawn, rebuilt = samples
    assert withdrawn is None
    assert first == rebuilt


def test_native_columnar_sources_and_partial_family_reuse_preserve_ranges(mixed, monkeypatch):
    from fireblade.core import columnar_union

    collection, docs, _ = mixed
    sources = [docs[i] for i in (0, 1, 3)]
    collection.report.update(organization="artifacts", documents=sources)
    organization.organize(collection)
    families = collection.report["documents"]
    expected, headers, refs = global_grid(collection, sources, families)
    monkeypatch.setattr(columnar_union, "MIN_SOURCE_ROWS", 2)
    monkeypatch.setattr(columnar_union, "MIN_TOTAL_ROWS", 1)
    monkeypatch.setattr(columnar_union, "MIN_WIDTH", 1)
    monkeypatch.setattr(organization, "_small_candidate", lambda _doc: False)
    rows, h, r = global_grid(collection, sources, families)
    assert headers == h and refs == r
    assert [row[:6] for row in rows] == expected
    (final,) = collection.report["documents"]
    assert final["source"]["columnar_shapes"]
    assert final["verification"]["projected_from_families"] == dict(families=2, sources=2, rows=2)


@pytest.mark.parametrize("clock_type", ["derived", "old-pack"])
def test_unproven_clocks_use_the_original_when_merging_dense_families(
    mixed, monkeypatch, clock_type
):
    from fireblade.core import small_grid_cache

    collection, original, _ = mixed
    doc = original[2]
    if clock_type == "derived":
        with closing(Case(doc["path"])) as case:
            case.add_derived_columns(
                [{"name": "Custom clock", "operation": "expression", "expression": "[Value]"}]
            )
            doc["view"]["timestamp_columns"] = [len(case.info["headers"])]
    else:
        # Older blocks remain readable, but they do not prove which clock
        # fields a dense family would need in a future global projection.
        block = doc["layout_rows"]
        block.pop("base_clock")
        with (collection.output / block["pack"]).open("rb") as stream:
            stream.seek(block["offset"])
            block["sha256"] = small_grid_cache._digest(doc, stream.read(block["size"]))
        assert small_grid_cache.read_rows(collection, doc)
    collection.report.update(organization="artifacts", documents=original)
    monkeypatch.setattr(organization, "MAX_COLUMNS", 3000)
    organization.organize(collection)
    families = collection.report["documents"]
    assert [d["family_base_clock"] for d in families] == [False, True]
    monkeypatch.setattr(organization, "MAX_COLUMNS", 1)
    expected = global_grid(collection, original, [])
    assert global_grid(collection, original, families) == expected
    (merged,) = collection.report["documents"]
    assert merged["verification"]["projected_from_families"] == {
        "families": 1,
        "sources": 2,
        "rows": 3,
    }
    if clock_type == "derived":
        assert expected[0][3][4] == "0001"
