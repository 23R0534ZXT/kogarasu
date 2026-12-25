import csv
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

SRC = Path(__file__).resolve().parents[1] / "src"
PSLIST = "volatility3.plugins.windows.pslist.PsList"


def cli(*args, input_text=None):
    return subprocess.run(
        [sys.executable, "-m", "kogarasu_volweb_worker", *map(str, args)],
        env={**os.environ, "PYTHONPATH": str(SRC)},
        text=True,
        input=input_text,
        capture_output=True,
        timeout=30,
    )


def test_catalog_exposes_installed_typed_analysis_plugins():
    completed = cli("catalog", "--os", "windows")
    assert completed.returncode == 0, completed.stderr
    entries = json.loads(completed.stdout)
    pslist = next(entry for entry in entries if entry["id"] == PSLIST)
    assert pslist["title"] == "PsList"
    assert pslist["category"] == "Processes"
    assert pslist["available"] is True
    assert pslist["parameters"]["pid"]["type"] == "array"
    assert "dump" not in pslist["parameters"]
    assert not any(entry["available"] and entry["id"].endswith(".Hashdump") for entry in entries)


def test_catalog_diagnostics_distinguish_missing_disabled_and_unlisted_plugins(monkeypatch):
    from kogarasu_volweb_worker import catalog

    removed = "volatility3.plugins.windows.removed.Removed"
    disabled = "volatility3.plugins.windows.hashdump.Hashdump"
    unlisted = "volatility3.plugins.windows.misc.Unlisted"
    alias = "volatility3.plugins.windows.old.New"
    target = "volatility3.plugins.windows.malware.old.New"

    class InstalledPlugin:
        @staticmethod
        def get_requirements():
            return []

    installed = (PSLIST, disabled, unlisted, target, catalog.PROCESS_YARA["windows"])
    registry = dict.fromkeys(
        (*installed, "volatility3.plugins.linux.pslist.PsList"), InstalledPlugin
    )
    declared = dict.fromkeys((PSLIST, removed, disabled, alias), {"category": "Test"})
    monkeypatch.setattr(catalog, "source_entries", lambda _os: declared)
    monkeypatch.setattr(catalog, "EXTRACT", {"windows": {}})
    monkeypatch.setattr(catalog, "runtime_registry", lambda: registry)

    assert catalog.catalog_diagnostics("windows") == {
        "declared_count": 4,
        "installed_count": 4,
        "not_installed": [removed],
        "disabled": [disabled],
        "installed_only": [unlisted],
    }


@pytest.mark.parametrize("plugin_id", ("modules.Modules", "modscan.ModScan", "dlllist.DllList"))
def test_windows_base_filters_accept_exact_64_bit_addresses(plugin_id):
    from kogarasu_volweb_worker.__main__ import checked_parameters
    from kogarasu_volweb_worker.catalog import PREFIX, catalog, runtime_plugin

    identifier = f"{PREFIX}windows.{plugin_id}"
    entry = next(entry for entry in catalog("windows") if entry["id"] == identifier)
    assert entry["parameters"]["base"]["format"] == "address"
    plugin = runtime_plugin(identifier)
    assert checked_parameters(plugin, {"base": "0xfffff80000123457"}) == {
        "base": 0xFFFFF80000123457
    }
    assert checked_parameters(plugin, {"base": 0xFFFFF80000123457}) == {"base": 0xFFFFF80000123457}
    with pytest.raises(ValueError, match="Invalid address for base"):
        checked_parameters(plugin, {"base": "0x10000000000000000"})


def test_native_modules_filter_distinguishes_adjacent_addresses(tmp_path, monkeypatch):
    from kogarasu_volweb_worker.__main__ import checked_parameters
    from kogarasu_volweb_worker.render import write_grid
    from volatility3.framework import contexts
    from volatility3.plugins.windows.modules import Modules

    def module(name, base):
        return SimpleNamespace(
            vol=SimpleNamespace(offset=base + 0x100),
            DllBase=base,
            SizeOfImage=0x1000,
            BaseDllName=SimpleNamespace(get_string=lambda: name),
            FullDllName=SimpleNamespace(get_string=lambda: f"Windows\\{name}"),
        )

    neighbors = [
        module("first.sys", 0xFFFFF80000123456),
        module("selected.sys", 0xFFFFF80000123457),
    ]
    monkeypatch.setattr(Modules, "unsatisfied", lambda *_: {})
    monkeypatch.setattr(Modules, "list_modules", lambda *_args, **_kwargs: iter(neighbors))

    configuration = "plugins.Modules"
    ctx = contexts.Context()
    ctx.config[f"{configuration}.kernel"] = "test-kernel"
    selected = checked_parameters(Modules, {"base": "0xfffff80000123457"})
    ctx.config[f"{configuration}.base"] = selected["base"]
    grid = Modules(ctx, configuration).run()
    output = tmp_path / "modules.csv"
    assert write_grid(grid, output, 10)["row_count"] == 1
    with output.open(newline="", encoding="utf-8") as stream:
        [row] = csv.DictReader(stream)
    assert row["Name"] == "selected.sys"
    assert row["Base"] == "0xfffff80000123457"


def test_native_syscall_detectors_reject_unused_yara_options_for_both_aliases():
    from kogarasu_volweb_worker.__main__ import checked_parameters
    from kogarasu_volweb_worker.catalog import catalog, implementation_id, runtime_plugin

    entries = {entry["id"]: entry for entry in catalog("windows")}
    options = {
        "yara_string": "irrelevant",
        "yara_file": "file:///outside/request",
        "yara_compiled_file": "file:///outside/request",
        "insensitive": True,
        "wide": True,
        "max_size": 100,
    }
    for package in ("", "malware."):
        for module, name in (
            ("direct_system_calls", "DirectSystemCalls"),
            ("indirect_system_calls", "IndirectSystemCalls"),
        ):
            identifier = f"volatility3.plugins.windows.{package}{module}.{name}"
            entry = entries[identifier]
            assert entry["available"] is True
            assert options.keys().isdisjoint(entry["parameters"])
            plugin = runtime_plugin(implementation_id(identifier))
            assert checked_parameters(plugin, {}) == {}
            for key, value in options.items():
                with pytest.raises(ValueError, match=f"Unsupported parameters: {key}"):
                    checked_parameters(plugin, {key: value})


def test_bad_request_does_not_publish_manifest(tmp_path):
    request = tmp_path / "request.json"
    request.write_text('{"version": 2}', encoding="utf-8")
    output = tmp_path / "out"
    completed = cli("run", "--request", request, "--output", output)
    assert completed.returncode == 2, completed.stderr
    assert "version" in completed.stderr
    assert not (output / "manifest.json").exists()


def test_real_volatility_reports_unreadable_capture(tmp_path):
    source = tmp_path / "capture.raw"
    source.write_bytes(bytes(1024 * 1024))
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "version": 1,
                "source_path": str(source),
                "os": "windows",
                "plugins": [{"id": PSLIST, "parameters": {}}],
                "symbol_paths": [],
                "operation": "plugins",
                "options": {},
            }
        ),
        encoding="utf-8",
    )
    output = tmp_path / "out"
    result = cli("run", "--request", request, "--output", output)
    from kogarasu_volweb_worker.sandbox import landlock_abi

    if landlock_abi() < 3:
        assert result.returncode == 2, result.stderr
        assert "Landlock ABI 3" in result.stderr
        assert not (output / "manifest.json").exists()
        return
    assert result.returncode == 0, result.stderr
    events = [json.loads(line) for line in result.stdout.splitlines()]
    assert events[0]["event"] == "plugin_started"
    assert events[0]["plugin_id"] == PSLIST
    assert events[-1]["event"] == "plugin_finished"
    assert events[-1]["status"] == "error"
    manifest = json.loads((output / "manifest.json").read_text())
    assert manifest["version"] == 1
    assert manifest["files"] == []
    analysis = manifest["results"][0]
    assert analysis["status"] == "error"
    assert analysis["row_count"] == 0
    assert "requirements" in analysis["error"].lower()


def test_tree_grid_retains_paths_exact_addresses_and_column_order(tmp_path):
    from kogarasu_volweb_worker.render import write_grid
    from volatility3.framework import renderers
    from volatility3.framework.renderers import format_hints

    rows = iter(
        [
            (0, (42, format_hints.Hex(2**63 + 13))),
            (1, (44, format_hints.Hex(2**63 + 14))),
            (0, (111, format_hints.Hex(0))),
        ]
    )
    grid = renderers.TreeGrid([("PID", int), ("Address", format_hints.Hex)], rows)
    result = write_grid(grid, tmp_path / "rows.csv", 10)
    path = tmp_path / "rows.csv"
    with path.open(newline="", encoding="utf-8") as file:
        csv_rows = list(csv.reader(file))
    assert csv_rows == [
        ["PID", "Address", "__depth", "__path", "__parent_path"],
        ["42", "0x800000000000000d", "0", "0", ""],
        ["44", "0x800000000000000e", "1", "0|0", "0"],
        ["111", "0x0", "0", "1", ""],
    ]
    assert result["fields"] == csv_rows[0]
    assert result["row_count"] == 3
    assert result["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()


def test_bounded_grid_does_not_publish_partial_file(tmp_path):
    from kogarasu_volweb_worker.render import ResultLimitError, write_grid
    from volatility3.framework import renderers

    grid = renderers.TreeGrid([("Program", str)], iter([(0, ("é",)), (0, ("x",))]))
    filename = tmp_path / "rows.csv"
    with pytest.raises(ResultLimitError):
        write_grid(grid, filename, 1)
    assert not filename.exists()
    assert not list(tmp_path.iterdir())


def test_native_engine_reports_missing_requirements_for_capture(tmp_path):
    from kogarasu_volweb_worker.__main__ import Request, configure_runtime, run_item

    source = tmp_path / "capture.raw"
    source.write_bytes(bytes(1024 * 1024))
    output, cache = tmp_path / "result", tmp_path / "cache"
    output.mkdir()
    cache.mkdir()
    configure_runtime(cache)
    request = Request(source, "windows", [], (), "plugins", {})
    result = run_item(request, PSLIST, {}, output, cache, 0, (0, 100, 1024), [])
    assert result["status"] == "error"
    assert "requirements" in result["error"].lower()
    assert not list(output.iterdir())


def test_native_yara_file_layer_retains_actual_match_bytes(tmp_path):
    from kogarasu_volweb_worker.__main__ import Request, yara_options
    from kogarasu_volweb_worker.render import write_grid
    from volatility3.framework import contexts
    from volatility3.framework.layers.physical import FileLayer

    source = tmp_path / "sample.raw"
    source.write_bytes(b"00LAN_DFIR_SENTINEL!11")
    request = Request(
        source,
        "windows",
        [],
        (),
        "yara",
        {"rules": ['rule benign { strings: $text = "LAN_DFIR_SENTINEL!" condition: $text }']},
    )
    _, plugin, options = yara_options(request, tmp_path)
    ctx = contexts.Context()
    ctx.config["layers.raw.location"] = source.as_uri()
    ctx.layers.add_layer(FileLayer(ctx, "layers.raw", "raw", {"architecture": "Intel64"}))
    ctx.config["plugins.YaraScan.primary"] = "raw"
    for name, value in options.items():
        ctx.config[f"plugins.YaraScan.{name}"] = value
    grid = plugin(ctx, "plugins.YaraScan").run()
    result = write_grid(grid, tmp_path / "matches.csv", 10)
    with (tmp_path / "matches.csv").open(newline="", encoding="utf-8") as file:
        rows = list(csv.DictReader(file))
    assert result["row_count"] == 1
    assert rows[0]["Offset"] == "0x2"
    assert rows[0]["Rule"] == "benign"
    assert bytes.fromhex(rows[0]["Value"]) == b"LAN_DFIR_SENTINEL!"


def test_yara_validator_compiles_source_but_does_not_read_includes(tmp_path):
    from kogarasu_volweb_worker.sandbox import landlock_abi

    if landlock_abi() < 3:
        result = cli("validate-yara", input_text="rule benign { condition: true }")
        assert result.returncode == 3, result.stderr
        assert "Landlock ABI 3" in result.stderr
        return
    path = tmp_path / "local.yar"
    path.write_text("rule unrelated { condition: false }", encoding="utf-8")
    good = cli("validate-yara", input_text="rule benign { condition: true }")
    bad = cli("validate-yara", input_text=f'include "{path}"')
    assert good.returncode == 0, good.stderr
    assert bad.returncode == 2
    assert "include" in bad.stderr.lower()


def test_linux_maps_catalog_separates_metadata_filters_from_extraction():
    response = cli("catalog", "--os", "linux")
    assert response.returncode == 0, response.stderr
    entries = json.loads(response.stdout)
    maps = next(entry for entry in entries if entry["id"].endswith(".proc.Maps"))
    assert maps["analysis_available"] is True
    assert set(maps["parameters"]) == {"pid", "address"}
    assert maps["parameters"]["address"]["format"] == "address"
    assert maps["extraction"]["required"] == ["pid", "address"]
    assert set(maps["extraction"]["parameters"]) == {"pid", "address", "maxsize"}
    assert maps["extraction"]["parameters"]["address"]["format"] == "address"


def test_extraction_file_handler_does_not_publish_partial_file(tmp_path):
    from kogarasu_volweb_worker.__main__ import extraction_handler

    files = []
    handler = extraction_handler(tmp_path, PSLIST, files, 32, 0)
    with pytest.raises(RuntimeError, match="interrupted"):
        with handler("test.bin") as extracted:
            extracted.write(b"abc")
            raise RuntimeError("interrupted")
    assert files == []
    assert not list(tmp_path.iterdir())


def test_compiler_disables_rule_includes(tmp_path):
    from kogarasu_volweb_worker.__main__ import compiled_rules

    nested = tmp_path / "nested.yar"
    nested.write_text("rule other { condition: false }", encoding="utf-8")
    with pytest.raises(ValueError, match="include"):
        compiled_rules(f'include "{nested}"')


def test_request_cannot_follow_a_substituted_source_path(tmp_path):
    source = tmp_path / "capture.raw"
    source.write_bytes(b"synthetic capture")
    alternate = tmp_path / "alternate.raw"
    alternate.symlink_to(source)
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "version": 1,
                "source_path": str(alternate),
                "os": "windows",
                "plugins": [{"id": PSLIST, "parameters": {}}],
            }
        ),
        encoding="utf-8",
    )
    result = cli("run", "--request", request, "--output", tmp_path / "out")
    assert result.returncode == 2
    assert "symbolic" in result.stderr.lower()
    assert not (tmp_path / "out").exists()


def test_extraction_retains_original_title_in_manifest_and_hashes_bytes(tmp_path):
    from kogarasu_volweb_worker.__main__ import extraction_handler

    files = []
    handler = extraction_handler(tmp_path, PSLIST, files, 32, 0)
    with handler("échantillon mémoire.bin") as extracted:
        extracted.seek(2)
        extracted.write(b"ab")
    assert len(files) == 1
    assert files[0]["title"] == "échantillon mémoire.bin"
    assert files[0]["file"] != "échantillon mémoire.bin"
    assert files[0]["size"] == 4
    actual = (tmp_path / files[0]["file"]).read_bytes()
    assert actual == bytes(2) + b"ab"
    assert files[0]["sha256"] == hashlib.sha256(actual).hexdigest()


def test_csv_rejects_oversized_results_before_publication(tmp_path):
    from kogarasu_volweb_worker.render import ResultLimitError, write_grid
    from volatility3.framework import renderers

    grid = renderers.TreeGrid([("Text", str)], iter([(0, ("x" * 2048,))]))
    filename = tmp_path / "rows.csv"
    with pytest.raises(ResultLimitError, match="byte"):
        write_grid(grid, filename, 100, max_bytes=1024)
    assert not filename.exists()
    assert not list(tmp_path.iterdir())


def test_timeline_worker_publishes_the_volweb_graph_alongside_original_events(
    tmp_path, monkeypatch
):
    from datetime import UTC, datetime

    from kogarasu_volweb_worker import __main__ as worker
    from kogarasu_volweb_worker.catalog import TIMELINER
    from volatility3.framework import renderers

    first = datetime(2026, 3, 20, 12, 0, tzinfo=UTC)
    second = datetime(2026, 3, 20, 12, 1, tzinfo=UTC)
    third = datetime(2026, 3, 20, 12, 2, tzinfo=UTC)
    source = tmp_path / "capture.raw"
    source.write_bytes(b"synthetic test capture")
    output, cache = tmp_path / "output", tmp_path / "cache"
    output.mkdir()
    cache.mkdir()
    request = worker.Request(source, "windows", [(PSLIST, {})], (), "timeline", {})

    def decode_fixture(
        _request, _plugin, identifier, parameters, _handler, timeline_sources, failures
    ):
        assert identifier == TIMELINER
        assert timeline_sources == [PSLIST]
        assert parameters == {}
        assert failures == []
        return renderers.TreeGrid(
            [("Plugin", str), ("Created Date", datetime)],
            iter(
                [
                    (0, ("PsList", first)),
                    (0, ("PsList", first)),
                    (0, ("PsList", second)),
                    (0, ("PsList", third)),
                    (0, ("PsList", renderers.NotApplicableValue())),
                ]
            ),
        )

    monkeypatch.setattr(worker, "build_grid", decode_fixture)
    worker.run_plugins(request, output, cache, (0, 100, 64 * 1024))
    manifest = json.loads((output / "manifest.json").read_text())
    primary, graph = manifest["results"]
    assert primary["plugin_id"] == TIMELINER
    assert primary["row_count"] == 5
    assert graph["plugin_id"] == "volatility3.plugins.timeliner.TimelinerGraph"
    assert graph["status"] == "complete"
    assert graph["row_count"] == 3
    assert manifest["files"] == []
    path = output / graph["file"]
    with path.open(newline="", encoding="utf-8") as file:
        observed = [(row["Created Date"], row["Count"]) for row in csv.DictReader(file)]
    assert observed == [
        ("2026-03-20T12:00:00+00:00", "2"),
        ("2026-03-20T12:01:00+00:00", "1"),
        ("2026-03-20T12:02:00+00:00", "1"),
    ]
    assert graph["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert primary["sha256"] == hashlib.sha256((output / primary["file"]).read_bytes()).hexdigest()


def test_timeline_applies_pid_to_the_native_child_plugin_config(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from kogarasu_volweb_worker import __main__ as worker
    from kogarasu_volweb_worker.catalog import TIMELINER, runtime_plugin
    from volatility3.framework import plugins

    worker.configure_runtime(tmp_path)
    request = worker.Request(
        tmp_path / "capture.raw", "windows", [(PSLIST, {"pid": [42]})], (), "timeline", {}
    )

    def construct_without_capture(context, automagics, plugin, *_):
        return SimpleNamespace(
            run=lambda: context.config.get("plugins.Timeliner.PsList.pid"),
        )

    monkeypatch.setattr(plugins, "construct_plugin", construct_without_capture)
    result = worker.build_grid(
        request, runtime_plugin(TIMELINER), TIMELINER, {}, worker.denied_file_handler(), [PSLIST]
    )
    assert result == [42]
