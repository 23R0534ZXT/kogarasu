"""Tiny synthetic, independent checks of benchmark reporting contracts."""

import json
import sys

import pytest

from scripts.benchmarks import benchmark


def test_benchmark_reports_effective_duckdb_threads(tmp_path, monkeypatch):
    original = benchmark.Case
    observed = {}

    def make_case(*args, **kwargs):
        case = original(*args, **kwargs)
        observed["threads"] = int(
            case.db.execute("SELECT current_setting('threads')").fetchone()[0]
        )
        return case

    monkeypatch.setattr(benchmark, "Case", make_case)
    monkeypatch.setattr(sys, "argv", ["benchmark", "--directory", str(tmp_path), "--gib", "0"])
    benchmark.main()
    result = json.loads((tmp_path / "results.json").read_text())
    assert result["threads"] == observed["threads"]
    assert result["rows"] == 10000


def test_sort_benchmark_refuses_a_campaign_of_only_empty_pages(tmp_path, monkeypatch):
    from fireblade.core.engine import Case
    from scripts.benchmarks import benchmark_sort

    source = tmp_path / "source.csv"
    source.write_text("Value\n1\n2\n")
    database = tmp_path / "tiny.timeline"
    case = Case(database)
    try:
        case.import_csv(source)
    finally:
        case.close()
    result = tmp_path / "results.json"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "sort",
            "--case",
            str(database),
            "--output",
            str(result),
            "--column",
            "0",
            "--offsets",
            "10",
            "20",
        ],
    )
    with pytest.raises(SystemExit) as exc:
        benchmark_sort.main()
    assert exc.value.code == 2
    assert not result.exists()
