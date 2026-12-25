import ast
import gzip
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import duckdb
import pytest

from scripts.benchmarks import audit_native_readers, benchmark_collection


def test_benchmark_rejects_a_missing_id_replaced_with_a_duplicate():
    with duckdb.connect() as database:
        database.execute("CREATE TABLE events (__row_id INTEGER)")
        database.execute("INSERT INTO events VALUES (1), (2), (3), (4)")
        case = SimpleNamespace(db=database)
        benchmark_collection.verify_stored_ids(case, 4)
        database.execute("UPDATE events SET __row_id = 2 WHERE __row_id = 3")
        with pytest.raises(AssertionError, match="identifiers differ"):
            benchmark_collection.verify_stored_ids(case, 4)


def test_native_reader_manifest_verifies_shellbags_build_metadata(tmp_path, monkeypatch):
    config = tmp_path / "config"
    config.mkdir()
    pack = tmp_path / "pack"
    (pack / "Shellbags").mkdir(parents=True)
    binary = pack / "Shellbags" / "Shellbags.dll"
    binary.write_bytes(b"synthetic reader build")
    qa = pack / "qa"
    registry = qa / "registry"
    registry.mkdir(parents=True)
    (qa / "System.evtx").write_bytes(b"synthetic pinned event log")
    for name in ("SYSTEM", "SYSTEM.LOG1", "SYSTEM.LOG2"):
        (registry / (name + ".gz")).write_bytes(gzip.compress(b"sample"))
    for name, config_file in [
        ("matrix", "forensic-qa-fixtures.json"),
        ("browser", "forensic-browser-qa-fixtures.json"),
    ]:
        (config / config_file).write_text("[]")
        (qa / (name + "-sources.json")).write_text("[]")
    pins = {
        "parsers": [],
        "hayabusa": {"version": "test"},
        "shellbags": {"libraries": []},
        "evtx_fixture": {"sha256": hashlib.sha256((qa / "System.evtx").read_bytes()).hexdigest()},
    }
    (config / "forensic-toolchain.json").write_text(json.dumps(pins))
    manifest = pins | {
        "shellbags": {
            **pins["shellbags"],
            "source_commit": "a" * 40,
            "binary_sha256": hashlib.sha256(binary.read_bytes()).hexdigest(),
        }
    }
    (pack / "manifest.json").write_text(json.dumps(manifest))
    monkeypatch.setattr(audit_native_readers, "CONFIG_DIR", config)
    tools = SimpleNamespace(root=pack, command=lambda _name: [binary])
    assert audit_native_readers.verify_pack(tools)["manifest"] == manifest
    binary.write_bytes(b"different reader build")
    with pytest.raises(ValueError, match="binary SHA-256"):
        audit_native_readers.verify_pack(tools)


def test_demo_score_supports_the_guide_buffer_length_and_seed():
    path = Path(__file__).resolve().parents[1] / "media" / "demo" / "score.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    score = next(
        node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "Score"
    )
    constructor = next(
        node for node in score.body if isinstance(node, ast.FunctionDef) and node.name == "__init__"
    )
    numpy = SimpleNamespace(
        zeros=lambda shape, dtype: shape,
        float64=float,
        random=SimpleNamespace(default_rng=lambda seed: seed),
    )
    scope = {"np": numpy, "SAMPLE_RATE": 48_000, "DURATION": 145}
    exec(compile(ast.Module(body=[constructor], type_ignores=[]), str(path), "exec"), scope)
    short = SimpleNamespace()
    scope["__init__"](short, 0.1, seed=7)
    assert short.mix == (4_800, 2) and short.random == 7
