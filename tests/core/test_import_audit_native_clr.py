"""Real managed reader import checks for ordinary dynamic and empty schemas."""

import csv
import hashlib
import os
import shutil
from pathlib import Path

import pytest

from fireblade.core.engine import Case
from fireblade.core.filter_text import parse_filter
from fireblade.core.models import View
from fireblade.core.reader_detection import detect_reader, reader_directories
from fireblade.core.tle_plugins import import_plugin, register_functions, run_host

HOST = os.environ.get("FIREBLADE_PLUGIN_HOST")
FIXTURE = os.environ.get("FIREBLADE_PLUGIN_FIXTURE")
pytestmark = pytest.mark.skipif(
    not HOST or not FIXTURE, reason="Build the real .NET helper and current QA fixture first"
)


def test_string_valued_dynamic_dictionary_reader_preserves_evidence_columns(tmp_path):
    source = tmp_path / "source.csv"
    source.write_text("Label,Code,Comment\nRenée,0001\nAndré,0002,extra\n", encoding="utf-8")
    original = source.read_bytes()
    directory = reader_directories()[0]
    directory.mkdir(parents=True, exist_ok=True)
    reader = directory / Path(FIXTURE).name
    shutil.copyfile(FIXTURE, reader)
    assert detect_reader(source) == (reader, "FixtureStringDictionaryReader")
    case = Case(tmp_path / "case.timeline")
    try:
        import_plugin(case, source, reader, "FixtureStringDictionaryReader")
        assert case.headers == ["Label", "Code", "Comment"]
        assert case.page(View()) == [(1, "Renée", "0001", None), (2, "André", "0002", "extra")]
        assert case.info["sha256"] == hashlib.sha256(original).hexdigest()
        assert case.info["plugin"]["sha256"] == hashlib.sha256(reader.read_bytes()).hexdigest()
        assert case.info["plugin"]["columns"] == [
            {"name": name, "type": "System.String", "source_name": name, "complex": False}
            for name in ["Label", "Code", "Comment"]
        ]
        register_functions(case, reader)
        view = View(expression=parse_filter("FixtureEcho([Code])='0001'", case.headers))
        assert case.count(view) == 1
    finally:
        case.close()
    assert source.read_bytes() == original


def test_empty_typed_reader_keeps_the_same_clr_column_types(tmp_path):
    source = tmp_path / "notes.txt"
    source.write_text("ordinary input")
    normal = tmp_path / "with-rows.csv"
    empty = tmp_path / "empty.csv"
    expected = run_host(["convert", Path(FIXTURE), "FixtureReader", source, normal])
    result = run_host(["convert", Path(FIXTURE), "FixtureEmptyTypedReader", source, empty])
    assert result["rows"] == 0
    with empty.open(encoding="utf-8-sig", newline="") as stream:
        assert list(csv.reader(stream)) == [
            ["Text", "Identifier", "Flag", "Time", "LargeId", "Details"]
        ]
    assert expected["rows"] == 1
    assert result["columns"] == expected["columns"]
    assert result["columns"][-1]["complex"] is True


def test_empty_dynamic_reader_does_not_invent_dictionary_object_columns(tmp_path):
    source = tmp_path / "notes.txt"
    source.write_text("ordinary input")
    with pytest.raises(ValueError, match="Schéma de sortie vide ou inconnu"):
        run_host(
            [
                "convert",
                Path(FIXTURE),
                "FixtureEmptyDictionaryReader",
                source,
                tmp_path / "empty.csv",
            ]
        )


def test_reader_replaced_during_conversion_is_not_recorded_as_the_new_dll(tmp_path, monkeypatch):
    from fireblade.core import plugin_registry, tle_plugins

    source = tmp_path / "ordinary.txt"
    source.write_text("original text")
    plugin = tmp_path / Path(FIXTURE).name
    shutil.copyfile(FIXTURE, plugin)
    successor = Path(FIXTURE).with_name("Fireblade.PluginFunctionsFixture.dll")
    if not successor.is_file():
        pytest.skip("Build the second ordinary QA assembly first")
    actual_run_host = tle_plugins.run_host

    def convert_with_local_upgrade(arguments, *args, **kwargs):
        outcome = actual_run_host(arguments, *args, **kwargs)
        # Simulate an ordinary local installation/update finishing while
        # the conversion has just returned from the managed process.
        shutil.copyfile(successor, plugin)
        return outcome

    monkeypatch.setattr(tle_plugins, "run_host", convert_with_local_upgrade)
    case = Case(tmp_path / "case.timeline")
    try:
        with pytest.raises(ValueError, match="DLL.*modifi"):
            import_plugin(case, source, plugin, "FixtureReader")
        assert not case.info
        assert plugin_registry.reader_for_source(source) is None
        assert source.read_text() == "original text"
    finally:
        case.close()


def test_reader_changed_during_indexing_cannot_approve_an_unrelated_assembly(tmp_path, monkeypatch):
    from fireblade.core import plugin_registry

    source = tmp_path / "ordinary.txt"
    source.write_text("original text")
    plugin = tmp_path / Path(FIXTURE).name
    shutil.copyfile(FIXTURE, plugin)
    expected_hash = hashlib.sha256(plugin.read_bytes()).hexdigest()
    successor = Path(FIXTURE).with_name("Fireblade.PluginFunctionsFixture.dll")
    if not successor.is_file():
        pytest.skip("Build the second ordinary QA assembly first")
    case = Case(tmp_path / "case.timeline")
    actual_import = case._import_table

    def import_with_update(*args, **kwargs):
        info = actual_import(*args, **kwargs)
        shutil.copyfile(successor, plugin)
        return info

    monkeypatch.setattr(case, "_import_table", import_with_update)
    try:
        with pytest.raises(ValueError, match="DLL.*modifi"):
            import_plugin(case, source, plugin, "FixtureReader")
        assert case.info["plugin"]["sha256"] == expected_hash
        assert case.page(View())[0][1:3] == ("original text", "0001")
        assert plugin_registry.reader_for_source(source) is None
    finally:
        case.close()
