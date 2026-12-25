import hashlib
import json
from pathlib import Path

import pytest

from fireblade.core.investigations import InvestigationLibrary
from fireblade.web.service import Library


@pytest.mark.parametrize("external", [False, True])
def test_verified_chainsaw_result_is_a_separate_persistent_analysis(
    tmp_path, monkeypatch, external
):
    from fireblade.web import chainsaw

    root = tmp_path / "cases"
    identifier = InvestigationLibrary(root).create("Event review")["id"]
    pack = tmp_path / "tools" / "Chainsaw"
    (pack / "rules").mkdir(parents=True)
    (pack / "rules" / "test.yml").touch()
    (pack / "chainsaw").touch(mode=0o700)
    volumes = tmp_path / "volumes"
    (volumes / "External").mkdir(parents=True)
    monkeypatch.setenv("FIREBLADE_IMPORT_STORAGE", str(volumes))
    library = Library(root, tools_root=pack.parent)
    folder = library.library.folder(identifier)
    evidence = folder / "sample.evtx"
    evidence.write_bytes(b"ElfFile\x00" + b"\x00" * 64)
    item = {
        "path": str(evidence),
        "sha256": hashlib.sha256(evidence.read_bytes()).hexdigest(),
        "tools": ["EvtxECmd"],
    }
    collection = (
        library.import_storage.folder(identifier, "External", create=True)
        / "collections"
        / "import-evtx"
        if external
        else folder / "collections" / "0000"  # Older portable archives number collections.
    )
    collection.mkdir(parents=True)
    (collection / "collection.json").write_text(json.dumps({"files": [item]}))

    def detector(command, cwd, log):
        folder = Path(command[command.index("hunt") + 1])
        original = next(folder.glob("*.evtx"))
        assert original.read_bytes() == evidence.read_bytes()
        hit = {
            "name": "Training rule",
            "group": "Review",
            "level": "high",
            "kind": "individual",
            "timestamp": "2026-01-02T03:04:05Z",
            "document": {
                "path": str(original),
                "data": {
                    "Event": {"System": {"Computer": "LAB-01", "EventID": 104, "EventRecordID": 25}}
                },
            },
        }
        Path(command[command.index("--output") + 1]).write_text(json.dumps(hit) + "\n")

    monkeypatch.setattr(chainsaw, "execute", detector)
    try:
        result = library.run_chainsaw(identifier)
        assert result["rows"] == result["files"] == 1
        table = library.rows(identifier, result["analysis"])
        row = dict(zip(table["columns"], table["rows"][0]))
        assert (row["Chainsaw rule"], row["Source SHA-256"]) == ("Training rule", item["sha256"])
        assert row["Source file"] == str(evidence)
        assert "Training rule" in (folder / result["run"] / "results.jsonl").read_text()
        assert not (folder / result["run"] / "inputs").exists()
        import zipfile

        exported = library.export_package(identifier)
        with zipfile.ZipFile(library.root / "exports" / exported["name"]) as archive:
            assert any(name.endswith("/results.jsonl") for name in archive.namelist())
        evidence.write_bytes(evidence.read_bytes() + b"changed")
        with pytest.raises(ValueError, match="changed"):
            library.run_chainsaw(identifier)
        assert len(library.case(identifier)["analyses"]) == 1
    finally:
        library.close()


def test_aggregate_chainsaw_result_preserves_each_source_record(tmp_path):
    import csv

    from fireblade.web import chainsaw

    paths = {
        "/inputs/0.evtx": ("/original/a.evtx", "a" * 64),
        "/inputs/1.evtx": ("/original/b.evtx", "b" * 64),
    }
    documents = [
        {"path": path, "data": {"Event": {"System": {"Computer": host, "EventRecordID": record}}}}
        for path, host, record in [("/inputs/0.evtx", "WK-A", 17), ("/inputs/1.evtx", "WK-B", 33)]
    ]
    raw = tmp_path / "aggregate.jsonl"
    raw.write_text(
        json.dumps({"name": "Grouped sign-ins", "kind": "aggregate", "documents": documents}) + "\n"
    )
    output = tmp_path / "findings.csv"
    chainsaw.result_table(raw, output, paths)
    with output.open() as stream:
        rows = list(csv.DictReader(stream))
    assert [
        (
            row["Computer"],
            row["Event record ID"],
            row["Source file"],
            row["Source SHA-256"],
            row["Result line"],
        )
        for row in rows
    ] == [
        ("WK-A", "17", "/original/a.evtx", "a" * 64, "1"),
        ("WK-B", "33", "/original/b.evtx", "b" * 64, "1"),
    ]
