"""VolWeb catalog data and the pinned Volatility runtime registry."""

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

PREFIX = "volatility3.plugins."
EXCLUDED = frozenset({"Hashdump", "Lsadump", "Cachedump", "Passphrase", "RecoverFs"})
TIMELINER = PREFIX + "timeliner.Timeliner"
BASE_YARA = PREFIX + "yarascan.YaraScan"
PROCESS_YARA = {
    "linux": PREFIX + "linux.vmayarascan.VmaYaraScan",
    "windows": PREFIX + "windows.vadyarascan.VadYaraScan",
}
INODE_PAGES = PREFIX + "linux.pagecache.InodePages"
DUMP_FILES = PREFIX + "windows.dumpfiles.DumpFiles"
RECOVER_FILESYSTEM = PREFIX + "linux.pagecache.RecoverFs"
LINUX_MAPS = PREFIX + "linux.proc.Maps"


@dataclass(frozen=True)
class Extraction:
    required: tuple[str, ...]
    dump: bool = True
    optional: tuple[str, ...] = ()
    implementation_id: str | None = None
    title: str | None = None


EXTRACT = {
    "windows": {
        PREFIX + "windows.pslist.PsList": Extraction(("pid",), optional=("physical",)),
        DUMP_FILES: Extraction(("virtaddr",), dump=False),
        DUMP_FILES + "Physical": Extraction(
            ("physaddr",),
            dump=False,
            implementation_id=DUMP_FILES,
            title="File by physical address",
        ),
    },
    "linux": {
        PREFIX + "linux.pslist.PsList": Extraction(("pid",)),
        LINUX_MAPS: Extraction(("pid", "address"), optional=("maxsize",)),
        INODE_PAGES: Extraction(("inode",)),
        INODE_PAGES + "ByPath": Extraction(
            ("find",),
            implementation_id=INODE_PAGES,
            title="Cached file by exact path",
        ),
    },
}
ADDRESS_PARAMETERS = frozenset({"address", "base", "inode", "physaddr", "virtaddr", "offset"})
SYSCALL_DETECTORS = frozenset({"DirectSystemCalls", "IndirectSystemCalls"})
SYSCALL_UNUSED_OPTIONS = frozenset(
    {"insensitive", "wide", "yara_string", "yara_file", "yara_compiled_file", "max_size"}
)
EXTRA_ANALYSIS = {
    "windows": {PREFIX + "windows.handles.Handles": "Processes"},
    "linux": {LINUX_MAPS: "Processes"},
}


@lru_cache(maxsize=2)
def source_entries(operating_system):
    records = {}
    catalog_dir = Path(__file__).with_name("catalogs")
    for filename in ("main.json", "stable.json", "misc.json"):
        content = json.loads((catalog_dir / filename).read_text(encoding="utf-8"))
        for identifier, details in content["plugins"][operating_system].items():
            records[identifier] = details
    for identifier, category in EXTRA_ANALYSIS[operating_system].items():
        records[identifier] = {"category": category}
    return records


@lru_cache(maxsize=1)
def runtime_registry():
    import volatility3.plugins
    from volatility3 import framework

    framework.import_files(volatility3.plugins, True)
    return {PREFIX + name: plugin for name, plugin in framework.list_plugins().items()}


def runtime_plugin(identifier):
    return runtime_registry().get(identifier)


def implementation_id(identifier):
    registry = runtime_registry()
    if identifier in registry:
        return identifier
    components = identifier.removeprefix(PREFIX).split(".")
    if len(components) != 3:
        return None
    operating_system, module, name = components
    for subpackage in ("malware", "registry"):
        candidate = f"{PREFIX}{operating_system}.{subpackage}.{module}.{name}"
        if candidate in registry:
            return candidate
    return None


def parameter_schema(plugin, *, extract=False):
    from volatility3.framework.configuration import requirements

    ignored = {"dump"}
    if not extract:
        ignored.update(("create-bodyfile", "record-config"))
        if f"{plugin.__module__}.{plugin.__name__}" == LINUX_MAPS:
            ignored.add("maxsize")
    if plugin.__name__ in SYSCALL_DETECTORS:
        # Both pinned detectors always scan using their built-in signatures.
        ignored.update(SYSCALL_UNUSED_OPTIONS)
    scalar_types = {
        requirements.BooleanRequirement: "boolean",
        requirements.IntRequirement: "integer",
        requirements.StringRequirement: "string",
        requirements.ChoiceRequirement: "string",
    }
    parameters = {}
    for requirement in plugin.get_requirements():
        key = requirement.name
        if key in ignored:
            continue
        if type(requirement) is requirements.ListRequirement:
            element_type = {str: "string", int: "integer", bool: "boolean"}.get(
                requirement.element_type
            )
            if element_type is None:
                continue
            schema = {
                "type": "array",
                "items": {"type": element_type},
                "minItems": requirement.min_elements,
            }
            if requirement.max_elements:
                schema["maxItems"] = requirement.max_elements - 1
        elif type(requirement) in scalar_types:
            schema = {"type": scalar_types[type(requirement)]}
            if isinstance(requirement, requirements.ChoiceRequirement):
                schema["enum"] = requirement.choices
        else:
            continue
        if key in ADDRESS_PARAMETERS:
            schema["format"] = "address"
        schema.update(description=requirement.description, required=not requirement.optional)
        if requirement.default is not None:
            schema["default"] = requirement.default
        parameters[key] = schema
    return parameters


def extraction_parameter_schema(plugin, policy):
    fields = parameter_schema(plugin, extract=True)
    return {
        name: {**fields[name], "required": name in policy.required}
        for name in (*policy.required, *policy.optional)
    }


def catalog(operating_system):
    entries = []
    analysis_entries = source_entries(operating_system)
    extraction_entries = EXTRACT[operating_system]
    all_entries = {identifier: {"category": "Extraction"} for identifier in extraction_entries}
    all_entries.update(analysis_entries)
    for identifier, details in all_entries.items():
        policy = extraction_entries.get(identifier)
        title = policy.title if policy and policy.title else identifier.rsplit(".", 1)[-1]
        native_id = policy.implementation_id if policy else None
        installed_id = implementation_id(native_id or identifier)
        plugin = runtime_plugin(installed_id)
        withheld = title in EXCLUDED
        extraction = None
        if plugin and policy and not withheld:
            extraction = {
                "parameters": extraction_parameter_schema(plugin, policy),
                "required": list(policy.required),
            }
        available = plugin is not None and not withheld
        analysis_available = available and identifier in analysis_entries
        entries.append(
            {
                "id": identifier,
                "title": title,
                "category": details["category"],
                "description": details.get("description", ""),
                "available": available,
                "analysis_available": analysis_available,
                "extraction": extraction,
                "implementation_id": installed_id,
                "reason": (
                    "Bulk recovery is unavailable. Use a single cached file by inode or exact path."
                    if identifier == RECOVER_FILESYSTEM
                    else "Outside defensive worker scope"
                    if withheld
                    else "Unavailable in pinned runtime"
                    if plugin is None
                    else None
                ),
                "parameters": parameter_schema(plugin) if analysis_available else {},
            }
        )
    return sorted(entries, key=lambda entry: (entry["category"], entry["id"]))


def catalog_diagnostics(operating_system):
    """Compare the declared catalog and the installed engine without a capture."""
    entries = catalog(operating_system)
    prefix = f"{PREFIX}{operating_system}."
    installed = {
        identifier
        for identifier in runtime_registry()
        if identifier.startswith(prefix) and "yarascan" not in identifier.lower()
    }
    implementations = {entry["implementation_id"] for entry in entries}
    return {
        "declared_count": len(entries),
        "installed_count": len(installed),
        "not_installed": sorted(entry["id"] for entry in entries if not entry["implementation_id"]),
        "disabled": sorted(entry["id"] for entry in entries if entry["title"] in EXCLUDED),
        "installed_only": sorted(installed - implementations),
    }
