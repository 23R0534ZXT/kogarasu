"""Private JSONL worker entry point."""

import argparse
import json
import os
import signal
import sys
import tempfile
import time
from dataclasses import dataclass
from functools import partial
from pathlib import Path, PurePosixPath
from types import SimpleNamespace

from . import catalog as inventory


@dataclass(frozen=True)
class Request:
    source: Path
    operating_system: str
    plugins: list
    symbols: tuple
    operation: str
    options: dict
    preferred_symbol: Path | None = None
    source_identity: tuple[int, int, int, int, int] | None = None


def verified_path(value, description, file_kind):
    if not isinstance(value, str) or not Path(value).is_absolute():
        raise ValueError(f"{description} must be an absolute path")
    path = Path(value)
    if path != path.resolve(strict=True):
        raise ValueError(f"{description} must not contain symbolic links or parent references")
    if not getattr(path, file_kind)():
        raise ValueError(f"Invalid {description}")
    return path


def load_document(path):
    if path.stat().st_size > 8 * 1024 * 1024:
        raise ValueError("Worker request exceeds the 8 MiB limit")
    with path.open(encoding="utf-8") as stream:
        request = json.load(stream)
    if (
        not isinstance(request, dict)
        or type(request.get("version")) is not int
        or request["version"] != 1
    ):
        raise ValueError("Unsupported worker request version")
    return request


def read_source_identity(request):
    if "source_identity" not in request:
        return None
    identity = request["source_identity"]
    if (
        not isinstance(identity, list)
        or len(identity) != 5
        or any(type(value) is not int for value in identity)
    ):
        raise ValueError("source_identity must be a list of five integers")
    return tuple(identity)


def load_request(path):
    request = load_document(path)
    operating_system = request.get("os")
    if operating_system not in ("windows", "linux"):
        raise ValueError("os must be windows or linux")
    operation = request.get("operation", "plugins")
    if operation not in ("plugins", "timeline", "yara", "extract"):
        raise ValueError("Unknown worker operation")
    raw_plugins = request.get("plugins", [])
    if not isinstance(raw_plugins, list) or len(raw_plugins) > 256:
        raise ValueError("plugins must be a list of at most 256 descriptors")
    plugins = []
    for descriptor in raw_plugins:
        if not isinstance(descriptor, dict):
            raise ValueError("Invalid plugin descriptor")
        identifier = descriptor.get("id")
        parameters = descriptor.get("parameters", {})
        if (
            not isinstance(identifier, str)
            or not identifier.strip()
            or len(identifier) > 240
            or "\0" in identifier
            or not isinstance(parameters, dict)
        ):
            raise ValueError("Invalid plugin descriptor id or parameters")
        plugins.append((identifier, parameters))
    if len(plugins) != len({identifier for identifier, _ in plugins}):
        raise ValueError("Duplicate plugin id")
    if operation in {"plugins", "extract"} and not plugins:
        raise ValueError(f"{operation} requires at least one plugin")
    raw_symbols = request.get("symbol_paths", [])
    if not isinstance(raw_symbols, list) or len(raw_symbols) > 64:
        raise ValueError("symbol_paths must be a list of at most 64 directories")
    symbols = tuple(verified_path(path, "symbol path", "is_dir") for path in raw_symbols)
    preferred = request.get("preferred_symbol")
    if preferred is not None:
        preferred = verified_path(preferred, "preferred_symbol", "is_file")
        if not any(preferred.is_relative_to(path) for path in symbols):
            raise ValueError("preferred_symbol must be inside one of the symbol_paths")
    options = request.get("options", {})
    if not isinstance(options, dict):
        raise ValueError("options must be an object")
    return Request(
        verified_path(request.get("source_path"), "source_path", "is_file"),
        operating_system,
        plugins,
        symbols,
        operation,
        options,
        preferred,
        read_source_identity(request),
    )


def configure_runtime(cache, symbols=()):
    os.environ["XDG_CACHE_HOME"] = str(cache)
    from volatility3 import symbols as volume_symbols
    from volatility3.framework import constants

    constants.CACHE_PATH = str(cache)
    constants.OFFLINE = True
    constants.PARALLELISM = constants.Parallelism.Off
    volume_symbols.__path__ = [str(path) for path in symbols] + constants.SYMBOL_BASEPATHS


def emit(event, plugin_id, **attributes):
    print(json.dumps({"event": event, "plugin_id": plugin_id, **attributes}), flush=True)


def progress_emitter(plugin_id):
    last_event = 0.0

    def progress(percentage, description):
        nonlocal last_event
        now = time.monotonic()
        if now - last_event >= 0.2:
            last_event = now
            percent = max(0.0, min(100.0, float(percentage)))
            emit("progress", plugin_id, percent=percent, message=str(description)[:500])

    return progress


def integer_option(options, key, default, *, minimum=0, maximum):
    value = options.get(key, default)
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"{key} must be an integer between {minimum} and {maximum}")
    return value


def checked_address(value, key):
    if isinstance(value, str) and value.lower().startswith("0x"):
        value = int(value, 16)
    if type(value) is not int or not 0 <= value < 2**64:
        raise ValueError(f"Invalid address for {key}")
    return value


def checked_parameters(plugin, inputs, *, schema=None):
    if schema is None:
        schema = inventory.parameter_schema(plugin)
    if unknown := inputs.keys() - schema.keys():
        raise ValueError(f"Unsupported parameters: {', '.join(sorted(unknown))}")

    types = {"integer": int, "boolean": bool, "string": str}
    checked = {}
    for key, value in inputs.items():
        field = schema[key]
        kind = field["type"]
        if field.get("format") == "address":
            if kind == "array" and isinstance(value, list):
                value = [checked_address(item, key) for item in value]
            elif kind == "integer":
                value = checked_address(value, key)
        if kind == "array":
            valid = (
                isinstance(value, list)
                and field["minItems"] <= len(value) <= field.get("maxItems", 4096)
                and all(type(item) is types[field["items"]["type"]] for item in value)
            )
        else:
            valid = type(value) is types[kind] and ("enum" not in field or value in field["enum"])
        if not valid:
            raise ValueError(f"Invalid value for {key}")
        checked[key] = value
    return checked


def check_cached_file_path(value):
    if not isinstance(value, str) or not value:
        raise ValueError("Extraction requires an exact normalized path in the captured filesystem")
    path = PurePosixPath(value)
    if (
        not path.is_absolute()
        or path.anchor != "/"
        or len(path.parts) < 2
        or str(path) != value
        or ".." in path.parts
        or len(value.encode("utf-8")) > 4096
        or not value.isprintable()
        or any(character in value for character in "*?[]")
    ):
        raise ValueError("Extraction requires an exact normalized path in the captured filesystem")
    credential_locations = {"/etc/shadow", "/etc/gshadow", "/etc/krb5.keytab"}
    credential_directories = {".ssh", ".gnupg", ".aws", ".kube", ".docker"}
    if (
        value in credential_locations
        or path.is_relative_to("/etc/ssh")
        or credential_directories.intersection(path.parts)
    ):
        raise ValueError("Cached file extraction cannot target a credential location")


def resolve_analysis(operating_system, identifier):
    if identifier not in inventory.source_entries(operating_system):
        raise ValueError("Plugin is outside the catalog for this evidence OS")
    if identifier.rsplit(".", 1)[-1] in inventory.EXCLUDED:
        raise ValueError("Plugin is outside defensive worker scope")
    implementation = inventory.implementation_id(identifier)
    plugin = inventory.runtime_plugin(implementation)
    if not plugin:
        raise ValueError("Plugin is unavailable in the pinned Volatility runtime")
    return plugin


def compiled_rules(text, compiler=None):
    if compiler is None:
        import yara as compiler

    if not isinstance(text, str) or not text.strip():
        raise ValueError("YARA requires nonempty rule text")
    if len(text.encode("utf-8")) > 2 * 1024 * 1024:
        raise ValueError("YARA rule text exceeds the 2 MiB limit")
    try:
        return compiler.compile(source=text, includes=False)
    except compiler.Error as exc:
        raise ValueError(str(exc)) from exc


def yara_options(request, cache):
    options = request.options
    scope = options.get("scope", options.get("scan_scope", "kernel"))
    if scope not in ("kernel", "process", "vad", "vma"):
        raise ValueError("YARA scope must be kernel or process")
    identifier = (
        inventory.BASE_YARA
        if scope == "kernel"
        else inventory.PROCESS_YARA[request.operating_system]
    )
    text = options.get("rules_text")
    if text is None:
        rules = options.get("rules")
        if not isinstance(rules, list) or any(not isinstance(rule, str) for rule in rules):
            raise ValueError("YARA rules must be rule source strings")
        text = "\n".join(dict.fromkeys(rules))
    path = cache / "compiled.yarc"
    compiled_rules(text).save(str(path))
    plugin = inventory.runtime_plugin(identifier)
    inputs = {}
    if "pid" in options:
        inputs["pid"] = options["pid"]
    inputs = checked_parameters(plugin, inputs)
    inputs["yara_compiled_file"] = path.as_uri()
    return identifier, plugin, inputs


def denied_file_handler():
    from volatility3.framework.interfaces.plugins import FileHandlerInterface

    class NoFiles(FileHandlerInterface):
        def __init__(self, _filename):
            raise ValueError("File output requires an explicit extraction")

        def close(self):
            pass

    return NoFiles


def extraction_handler(output, plugin_id, files, budget, tag, scratch=None):
    from volatility3.framework.interfaces.plugins import FileHandlerInterface

    from .render import ResultLimitError, sha256_file

    remaining = budget
    sequence = 0

    class CapturedFile(FileHandlerInterface):
        def __init__(self, filename):
            nonlocal sequence
            if sequence >= 256:
                raise ResultLimitError("Extraction exceeds the file count limit")
            sequence += 1
            basename = str(filename).replace("\\", "/").rsplit("/", 1)[-1]
            title = "".join(char if char.isprintable() else " " for char in basename)
            self.title = title.strip(". ")[:150] or "memory artefact"
            self.name = f"extracted-{tag:04d}-{sequence:04d}.bin"
            super().__init__(self.name)
            self._stream = tempfile.NamedTemporaryFile(
                mode="w+b", dir=scratch or output, delete=False
            )
            self._temporary = Path(self._stream.name)
            self._written = 0

        def write(self, data):
            end = self._stream.tell() + len(data)
            if end > remaining:
                raise ResultLimitError("Extraction exceeds the byte limit")
            count = self._stream.write(data)
            self._written = max(self._written, self._stream.tell())
            return count

        def seek(self, offset, whence=os.SEEK_SET):
            return self._stream.seek(offset, whence)

        def tell(self):
            return self._stream.tell()

        def readable(self):
            return True

        def writable(self):
            return True

        def seekable(self):
            return True

        def read(self, size=-1):
            return self._stream.read(size)

        def truncate(self, size=None):
            size = self._stream.tell() if size is None else size
            if size > remaining:
                raise ResultLimitError("Extraction exceeds the byte limit")
            self._written = size
            return self._stream.truncate(size)

        def __exit__(self, exc_type, exc_value, traceback):
            if exc_type is None:
                self.close()
            else:
                self._discard()

        def __del__(self):
            # Some native dump producers return without closing after a read
            # failure. IOBase finalization must never commit a partial file.
            try:
                self._discard()
            except OSError:
                pass

        def _discard(self):
            stream = getattr(self, "_stream", None)
            if stream is not None and not stream.closed:
                stream.close()
                self._temporary.unlink(missing_ok=True)

        def close(self):
            nonlocal remaining
            stream = getattr(self, "_stream", None)
            if stream is None or stream.closed:
                return
            try:
                stream.flush()
                os.fsync(stream.fileno())
                stream.close()
                if not self._written:
                    return
                if self._written > remaining:
                    raise ResultLimitError("Extraction exceeds the byte limit")
                target = output / self.name
                digest = sha256_file(self._temporary)
                os.replace(self._temporary, target)
                files.append(
                    {
                        "plugin_id": plugin_id,
                        "file": target.name,
                        "title": self.title,
                        "size": self._written,
                        "sha256": digest,
                    }
                )
                remaining -= self._written
            finally:
                stream.close()
                self._temporary.unlink(missing_ok=True)

    return CapturedFile


def build_grid(
    request, plugin, identifier, parameters, file_handler, timeline_sources=None, failures=None
):
    from volatility3.framework import automagic, contexts, plugins
    from volatility3.framework.automagic.stacker import choose_os_stackers
    from volatility3.plugins.timeliner import TimeLinerInterface

    context = contexts.Context()
    context.config["automagic.LayerStacker.single_location"] = request.source.as_uri()
    reference = resolve_analysis(
        request.operating_system,
        inventory.PREFIX + f"{request.operating_system}.pslist.PsList",
    )
    selected_automagics = automagic.choose_automagic(automagic.available(context), reference)
    context.config["automagic.LayerStacker.stackers"] = choose_os_stackers(reference)
    for name, value in parameters.items():
        context.config[f"plugins.{plugin.__name__}.{name}"] = value
    callback = progress_emitter(identifier)
    if request.preferred_symbol is not None:
        from .symbols import prefer_symbol_in_automagics

        selected_automagics = prefer_symbol_in_automagics(
            context, selected_automagics, reference, request, callback
        )

    selected_timeline = {}
    if timeline_sources is not None:
        requested_parameters = dict(request.plugins)
        for key in timeline_sources:
            source = resolve_analysis(request.operating_system, key)
            if not issubclass(source, TimeLinerInterface):
                continue
            selected_timeline.setdefault(source, key)
            source_parameters = checked_parameters(source, requested_parameters.get(key, {}))
            for name, value in source_parameters.items():
                context.config[f"plugins.{plugin.__name__}.{source.__name__}.{name}"] = value
        if not selected_timeline:
            raise ValueError("No timeline-capable plugins in the selection")
        # Timeliner can otherwise report an empty result for an unreadable image.
        plugins.construct_plugin(
            context, selected_automagics, reference, "plugins", callback, denied_file_handler()
        )
    constructed = plugins.construct_plugin(
        context, selected_automagics, plugin, "plugins", callback, file_handler
    )
    if request.operation == "extract" and identifier == inventory.LINUX_MAPS:
        [address] = parameters["address"]
        native_list_vmas = constructed.list_vmas

        def list_vmas(task, filter_func):
            # Linux vm_end is exclusive; the pinned selector includes it.
            return native_list_vmas(task, lambda vma: filter_func(vma) and address < vma.vm_end)

        constructed.list_vmas = list_vmas
    if identifier == inventory.PREFIX + "linux.capabilities.Capabilities":
        from volatility3.framework.symbols.linux.extensions import kernel_cap_struct, kernel_cap_t

        native_decode_cap = constructed._decode_cap

        def decode_cap(cap):
            if type(cap) is kernel_cap_t and cap.has_member("cap") and not cap.has_member("val"):
                # Older ISFs can give the struct's cap array the name of the newer typedef.
                value = kernel_cap_struct.get_capabilities(cap)
                cap = SimpleNamespace(
                    get_capabilities=lambda: value,
                    get_kernel_cap_full=cap.get_kernel_cap_full,
                    enumerate_capabilities=lambda: kernel_cap_struct.capabilities_to_string(value),
                )
            return native_decode_cap(cap)

        constructed._decode_cap = decode_cap
    if timeline_sources is not None:
        from .timeline_events import timeline_rows

        constructed.usable_plugins = list(selected_timeline)
        constructed._generator = partial(
            timeline_rows, constructed, planned=selected_timeline, failures=failures
        )
        if request.preferred_symbol is not None:
            constructed.automagics = selected_automagics
    return constructed.run()


def run_item(request, identifier, parameters, output, cache, index, limits, files, *, la57=False):
    from volatility3.framework.configuration.requirements import (
        ModuleRequirement,
        SymbolTableRequirement,
    )
    from volatility3.framework.exceptions import UnsatisfiedException

    from .gui import gui_pool_offsets
    from .render import write_grid
    from .symbols import report_netstat_symbol_errors

    title = identifier.rsplit(".", 1)[-1]
    result = {"plugin_id": identifier, "title": title, "row_count": 0}
    emit("plugin_started", identifier)
    limit, rows, size = limits
    local_files = []
    timeline_sources = None
    timeline_failures = []
    handler = denied_file_handler()
    succeeded = False

    def timed_out(_signum, _frame):
        raise TimeoutError(f"Plugin exceeded {limit} seconds")

    previous_handler = signal.signal(signal.SIGALRM, timed_out)
    signal.alarm(limit)
    try:
        if request.operation == "timeline":
            plugin = inventory.runtime_plugin(inventory.TIMELINER)
            timeline_sources = [key for key, _ in request.plugins if key != inventory.TIMELINER]
            if not timeline_sources:
                timeline_sources = [
                    entry["id"]
                    for entry in inventory.catalog(request.operating_system)
                    if entry["analysis_available"]
                ]
            parameters = {}
        elif request.operation == "yara":
            _, plugin, parameters = yara_options(request, cache)
        elif request.operation == "extract":
            policy = inventory.EXTRACT[request.operating_system].get(identifier)
            if policy is None:
                raise ValueError("Extraction requires an approved extraction plugin")
            plugin = inventory.runtime_plugin(policy.implementation_id or identifier)
            parameters = checked_parameters(
                plugin, parameters, schema=inventory.extraction_parameter_schema(plugin, policy)
            )
            for selector in policy.required:
                selected = parameters.get(selector)
                if selector == "find":
                    check_cached_file_path(selected)
                    continue
                if isinstance(selected, list):
                    selected = selected[0] if len(selected) == 1 else None
                if type(selected) is not int or selected <= 0:
                    raise ValueError(f"Extraction requires one positive {selector}")
            if policy.dump:
                parameters["dump"] = True
            used = sum(file["size"] for file in files)
            handler = extraction_handler(
                output, identifier, local_files, size - used, index, scratch=cache
            )
        else:
            plugin = resolve_analysis(request.operating_system, identifier)
            parameters = checked_parameters(plugin, parameters)

        if la57 and (
            request.operation in {"timeline", "yara"}
            or any(isinstance(item, ModuleRequirement) for item in plugin.get_requirements())
        ):
            raise ValueError(
                "This QEMU ELF capture reports active five-level paging (LA57). "
                "This analysis requires page-table translation and the pinned Volatility engine "
                "supports four-level x86-64 paging."
            )

        with report_netstat_symbol_errors(identifier), gui_pool_offsets(identifier):
            grid = build_grid(
                request,
                plugin,
                identifier,
                parameters,
                handler,
                timeline_sources,
                timeline_failures,
            )
            result.update(
                write_grid(
                    grid,
                    output / f"result-{index:04d}.csv",
                    rows,
                    max_bytes=size,
                    plugin_id=identifier,
                )
            )
        if timeline_failures:
            result.update(
                status="partial",
                error="Timeline sources incomplete: " + "; ".join(timeline_failures),
            )
        else:
            result["status"] = "complete" if result["row_count"] or local_files else "empty"
        succeeded = True
    except TimeoutError as exc:
        result.update(status="timeout", error=str(exc))
    except UnsatisfiedException as exc:
        missing = sorted(exc.unsatisfied)
        requires_symbols = any(
            isinstance(requirement, SymbolTableRequirement)
            or key.rsplit(".", 1)[-1] in {"symbol_table_name", "symbol_table"}
            for key, requirement in exc.unsatisfied.items()
        )
        requirements = ", ".join(missing)
        guidance = (
            "Use the symbol probe to identify the exact Linux banner or Windows PDB."
            if requires_symbols
            else "Verify that the capture contains readable memory for the chosen OS."
        )
        result.update(
            status="error",
            error=f"Volatility requirements unavailable ({requirements}). {guidance}",
            requirements=missing,
            requires_symbols=requires_symbols,
        )
    except Exception as exc:
        result.update(status="error", error=f"{type(exc).__name__}: {exc}"[:1000])
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous_handler)
        if succeeded:
            files.extend(local_files)
        else:
            for file in local_files:
                (output / file["file"]).unlink(missing_ok=True)
    emit("plugin_finished", identifier, status=result["status"], row_count=result["row_count"])
    return result


def run_timeline_graph(primary, output, limits):
    import csv

    from volatility3.framework import renderers

    from .render import write_grid
    from .volweb_timeline import build_timeline

    identifier = inventory.TIMELINER + "Graph"
    result = {"plugin_id": identifier, "title": "Timeline event counts", "row_count": 0}
    emit("plugin_started", identifier)
    _, max_rows, max_bytes = limits
    previous_limit = csv.field_size_limit(max_bytes)
    try:
        with (output / primary["file"]).open(encoding="utf-8", newline="") as stream:
            dates = build_timeline(csv.DictReader(stream, strict=True))
            grid = renderers.TreeGrid(
                [("Created Date", str), ("Count", int)], ((0, row) for row in dates)
            )
            result.update(
                write_grid(grid, output / "timeline-graph.csv", max_rows, max_bytes=max_bytes)
            )
        if primary["status"] == "partial":
            result.update(status="partial", error=primary["error"])
        else:
            result["status"] = "complete" if result["row_count"] else "empty"
    except (OSError, ValueError, KeyError, csv.Error) as exc:
        result.update(status="error", error=f"{type(exc).__name__}: {exc}"[:1000])
    finally:
        csv.field_size_limit(previous_limit)
    emit("plugin_finished", identifier, status=result["status"], row_count=result["row_count"])
    return result


def run_plugins(request, output, cache, limits):
    from .qemu_elf import reports_five_level_paging
    from .render import write_manifest

    la57 = request.operating_system == "linux" and reports_five_level_paging(request.source)
    plugins = request.plugins
    if request.operation == "timeline":
        plugins = [(inventory.TIMELINER, {})]
    elif request.operation == "yara":
        scope = request.options.get("scope", request.options.get("scan_scope", "kernel"))
        identifier = (
            inventory.BASE_YARA
            if scope == "kernel"
            else inventory.PROCESS_YARA[request.operating_system]
        )
        plugins = [(identifier, {})]
    files = []
    results = [
        run_item(request, identifier, parameters, output, cache, index, limits, files, la57=la57)
        for index, (identifier, parameters) in enumerate(plugins)
    ]
    if request.operation == "timeline" and "file" in results[0]:
        results.append(run_timeline_graph(results[0], output, limits))
    write_manifest(output / "manifest.json", {"version": 1, "results": results, "files": files})


def prepare_output(source, output):
    output = output.absolute()
    if output != output.resolve():
        raise ValueError("Worker output must not contain symbolic links or parent references")
    output.mkdir(parents=True, exist_ok=True)
    if any(output.iterdir()):
        raise ValueError("Worker output directory must be empty")
    if source.is_relative_to(output):
        raise ValueError("Source must not be in the worker output directory")
    return output


def run(request, output):
    limits = (
        integer_option(request.options, "timeout", 0, maximum=3600),
        integer_option(request.options, "max_rows", 500_000, minimum=1, maximum=2_000_000),
        integer_option(
            request.options,
            "max_file_bytes",
            256 * 1024 * 1024,
            minimum=1,
            maximum=8 * 1024**3,
        ),
    )
    output = prepare_output(request.source, output)

    with tempfile.TemporaryDirectory(prefix=".worker-", dir=output) as location:
        cache = Path(location)
        configure_runtime(cache, request.symbols)
        inventory.runtime_registry()
        from .sandbox import restrict

        restrict(request.source, output, request.symbols, source_identity=request.source_identity)
        run_plugins(request, output, cache, limits)


def run_symbol_operation(command, request, output):
    from .symbols import convert_pdb, pdb_hint, probe_symbols

    source = verified_path(request.get("source_path"), "source_path", "is_file")
    options = request.get("options", {})
    if not isinstance(options, dict):
        raise ValueError("options must be an object")
    timeout = integer_option(options, "timeout", 90, minimum=1, maximum=300)
    identity = read_source_identity(request) if command == "probe" else None
    if command == "probe":
        os_name = request.get("os")
        if os_name not in ("windows", "linux"):
            raise ValueError("os must be windows or linux")
        max_scan_bytes = integer_option(
            options, "max_scan_bytes", 8 * 1024**3, minimum=1, maximum=64 * 1024**3
        )
    else:
        hint = pdb_hint(request.get("hint"))

    output = prepare_output(source, output)

    def timed_out(_signum, _frame):
        raise TimeoutError("Symbol operation exceeded its time limit")

    with tempfile.TemporaryDirectory(prefix=".worker-", dir=output) as location:
        configure_runtime(Path(location))
        from .render import write_manifest
        from .sandbox import restrict

        restrict(source, output, (), source_identity=identity)
        previous_handler = signal.signal(signal.SIGALRM, timed_out)
        signal.alarm(timeout)
        try:
            if command == "probe":
                result = probe_symbols(source, os_name, max_scan_bytes)
            else:
                result = convert_pdb(source, hint, output)
            write_manifest(output / "manifest.json", result)
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, previous_handler)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    catalog_parser = commands.add_parser("catalog")
    catalog_parser.add_argument("--os", choices=("linux", "windows"), required=True)
    catalog_parser.add_argument(
        "--diagnostics", action="store_true", help="compare the catalog and the installed engine"
    )
    for command in ("run", "probe", "convert-pdb"):
        operation = commands.add_parser(command)
        operation.add_argument("--request", type=Path, required=True)
        operation.add_argument("--output", type=Path, required=True)
    commands.add_parser("validate-yara")
    args = parser.parse_args()
    try:
        if args.command == "catalog":
            with tempfile.TemporaryDirectory() as location:
                configure_runtime(Path(location))
                load_catalog = (
                    inventory.catalog_diagnostics if args.diagnostics else inventory.catalog
                )
                print(json.dumps(load_catalog(args.os), ensure_ascii=False))
        elif args.command == "validate-yara":
            import yara  # Load the native compiler before restricting filesystem access.

            from .sandbox import restrict_validation

            limit = 2 * 1024 * 1024
            data = sys.stdin.buffer.read(limit + 1)
            if len(data) > limit:
                raise ValueError("YARA rule text exceeds the 2 MiB limit")
            restrict_validation()
            signal.alarm(30)
            try:
                compiled_rules(data.decode("utf-8"), compiler=yara)
            finally:
                signal.alarm(0)
        elif args.command == "run":
            run(load_request(args.request), args.output)
        else:
            run_symbol_operation(args.command, load_document(args.request), args.output)
    except (ImportError, OSError, RuntimeError, ValueError) as exc:
        print(str(exc)[:1000], file=sys.stderr)
        if args.command == "validate-yara" and not isinstance(exc, ValueError):
            return 3
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
