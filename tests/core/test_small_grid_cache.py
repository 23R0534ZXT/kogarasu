from contextlib import closing
from types import SimpleNamespace

import pytest

from fireblade.core import collection_organization as organization
from fireblade.core.collection import Collection
from fireblade.core.collection_annotations import capture, restore
from fireblade.core.engine import Case
from fireblade.core.models import View
from fireblade.core.settings import Settings


@pytest.mark.parametrize("sparse", [False, True])
def test_new_collection_reuses_sealed_small_rows_without_opening_source_databases(
    tmp_path, monkeypatch, sparse
):
    source = tmp_path / "input"
    source.mkdir()
    collection = Collection(
        source,
        tmp_path / "work",
        SimpleNamespace(root=tmp_path),
        settings=Settings(memory_mb=256, threads=2),
    )
    (collection.output / "results").mkdir(parents=True)
    for i in range(3):
        csv = source / f"{i}.csv"
        csv.write_text(f"Value,value,TimeCreated\nx{i},,2026-01-02T03:04:05Z\n", encoding="utf-8")
        doc = collection._import_once(csv, "native", View(), False, collection.settings)
        assert doc["layout_rows"]
        collection.report["documents"].append(doc)
        collection.report["files"].append(
            dict(
                path=str(csv),
                runs=[dict(tool="native", outputs=[dict(csv=str(csv), analysis=doc["path"])])],
            )
        )
    original = list(collection.report["documents"])
    opened = []
    real = Case

    def track(path, *args, **kwargs):
        if str(path) in {d["path"] for d in original}:
            opened.append(str(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(organization, "Case", track)
    monkeypatch.setattr("fireblade.core.engine.Case", track)
    if sparse:
        monkeypatch.setattr(organization, "MAX_COLUMNS", 1)
    collection.report["organization"] = "combined"
    organization.organize(collection)
    assert not opened
    output = collection.report["documents"][0]
    with closing(Case(output["path"], read_only=True)) as merged:
        assert merged.sparse is sparse
        assert merged.info["rows"] == 3
        assert merged.headers.count("Value") == 1
        pos = merged.headers.index("Value")
        rows = merged.page(View())
        assert [row[pos + 1] for row in rows] == ["x0", "x1", "x2"]
        second = merged.headers.index(original[0]["source"]["headers"][1])
        assert second != pos and [row[second + 1] for row in rows] == [None] * 3
        if sparse:
            assert [r[4] for r in merged.page(View())] == ["2026-01-02T03:04:05Z"] * 3
    # A corrupted cache block and a changed database must independently fall
    # back to the verified original even when the remaining entries are valid.
    block = original[0]["layout_rows"]
    with (collection.output / block["pack"]).open("r+b") as handle:
        handle.seek(block["offset"])
        handle.write(b"!")
    with closing(Case(original[1]["path"])) as changed:
        changed.db.execute("UPDATE events SET c0='changed'")
        changed.set_cell_note(1, 0, "source cell note")
    collection.report["documents"] = original
    annotations = capture(collection)
    organization.organize(collection)
    assert set(opened) == {original[0]["path"], original[1]["path"]}
    restore(collection, annotations)
    with closing(Case(collection.report["documents"][0]["path"], read_only=True)) as merged:
        pos = merged.headers.index("Value")
        assert [row[pos + 1] for row in merged.page(View())] == ["x0", "changed", "x2"]
        assert merged.db.execute("SELECT row_id,column_id,note FROM bookmarks").fetchall() == [
            (2, pos, "source cell note")
        ]

    # Older receipts have no pack. Their first native read seeds blocks for
    # the next, previously unbuilt layout, including single-thread settings.
    for doc in original:
        del doc["layout_rows"]
    opened.clear()
    collection.settings = Settings(memory_mb=256, threads=1)
    collection.report.update(organization="artifacts", documents=original)
    organization.organize(collection)
    assert set(opened) == {doc["path"] for doc in original}
    assert all(doc.get("layout_rows") for doc in original)
    opened.clear()
    collection.report.update(organization="combined", documents=original)
    organization.organize(collection)
    assert not opened


def test_optional_row_pack_budget_keeps_originals_usable(tmp_path, monkeypatch):
    from fireblade.core import small_grid_cache

    csv = tmp_path / "input.csv"
    csv.write_text("Name\nalpha\nbeta\n", encoding="utf-8")
    col = Collection(csv, tmp_path / "case", SimpleNamespace(root=tmp_path))
    monkeypatch.setattr(small_grid_cache, "PACK_LIMIT", 1)
    doc = col._import_once(csv, "native", View(), False, col.settings)
    assert "layout_rows" not in doc
    assert not list(col.output.glob(".layout-rows-*.bin"))
    with closing(Case(doc["path"], read_only=True)) as original:
        assert [row[1] for row in original.page(View())] == ["alpha", "beta"]


def test_medium_reader_output_is_bounded_by_its_own_table(tmp_path):
    from fireblade.core import small_grid_cache

    evidence = tmp_path / "source.bin"
    evidence.write_bytes(bytes(512 * 1024))
    parsed = tmp_path / "output.csv"
    parsed.write_text(
        "ID,Value\n" + "\n".join(f"{i:04d},test" for i in range(900)), encoding="utf-8"
    )
    collection = Collection(evidence, tmp_path / "case", SimpleNamespace(root=tmp_path))
    doc = collection._import_once(
        parsed,
        "reader",
        View(),
        False,
        collection.settings,
        evidence={
            "path": str(evidence),
            "size": evidence.stat().st_size,
            "artifact": evidence.name,
            "parser": "reader",
        },
    )
    assert doc["source"]["size"] == 512 * 1024
    rows = small_grid_cache.read_rows(collection, doc)
    assert len(rows) == 900 and rows[0][2] == "0000" and rows[-1][2] == "0899"
