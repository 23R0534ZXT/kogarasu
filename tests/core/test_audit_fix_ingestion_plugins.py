"""Real helper qualification for dictionary-backed readers (when built)."""

import csv
import os
from pathlib import Path

import pytest

from fireblade.core.tle_plugins import run_host


@pytest.mark.parametrize(
    "host_var,fixture_var,reader",
    [
        ("FIREBLADE_PLUGIN_HOST", "FIREBLADE_PLUGIN_FIXTURE", "FixtureDictionaryReader"),
        (
            "FIREBLADE_LEGACY_PLUGIN_HOST",
            "FIREBLADE_LEGACY_PLUGIN_FIXTURE",
            "LegacyDictionaryReader",
        ),
    ],
)
def test_dictionary_reader_keeps_the_union_and_nonnull_types(
    tmp_path, host_var, fixture_var, reader
):
    fixture = os.environ.get(fixture_var)
    if not fixture or not os.environ.get(host_var):
        pytest.skip("Build the real helper and QA reader first")
    source, target = tmp_path / "evidence.csv", tmp_path / "converted.csv"
    source.write_text("ordinary test input")
    result = run_host(["convert", Path(fixture), reader, source, target], lambda: None)
    with target.open(encoding="utf-8-sig", newline="") as stream:
        assert list(csv.reader(stream)) == [
            ["Label", "Count", "Comment"],
            ["first", "", ""],
            ["second", "7", "extra"],
        ]
    assert result["rows"] == 2
    columns = {column["name"]: column for column in result["columns"]}
    assert columns["Count"]["type"] == "System.Int32"
    assert not columns["Count"]["complex"]


def test_incompatible_dictionary_value_types_are_not_silently_coerced(tmp_path):
    fixture = os.environ.get("FIREBLADE_PLUGIN_FIXTURE")
    if not fixture or not os.environ.get("FIREBLADE_PLUGIN_HOST"):
        pytest.skip("Build the real helper and QA reader first")
    source, target = tmp_path / "evidence.csv", tmp_path / "converted.csv"
    source.write_text("ordinary test input")
    with pytest.raises(ValueError, match="CLR type"):
        run_host(
            ["convert", Path(fixture), "FixtureMixedDictionaryReader", source, target], lambda: None
        )


def test_dictionary_iterator_preserves_values_at_each_yield(tmp_path):
    fixture = os.environ.get("FIREBLADE_PLUGIN_FIXTURE")
    if not fixture or not os.environ.get("FIREBLADE_PLUGIN_HOST"):
        pytest.skip("Build the real helper and QA reader first")
    source, target = tmp_path / "evidence.csv", tmp_path / "converted.csv"
    source.write_text("ordinary test input")
    result = run_host(
        ["convert", Path(fixture), "FixtureReusedDictionaryReader", source, target], lambda: None
    )
    with target.open(encoding="utf-8-sig", newline="") as stream:
        assert list(csv.reader(stream)) == [
            ["Label", "Count", "Comment"],
            ["first", "1", ""],
            ["second", "2", "extra"],
        ]
    assert result["rows"] == 2
