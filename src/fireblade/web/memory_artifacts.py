"""Case-local YARA rules and defensive views over verified memory results."""

import csv
import ipaddress
import json
import os
import re
import subprocess
from collections import defaultdict
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from hashlib import sha256
from itertools import islice
from pathlib import Path
from threading import RLock
from uuid import UUID, uuid4

from fireblade.core.ioc_hunt import indicator
from fireblade.web.memory_sources import _directory, _open_file

MAX_RULE_BYTES = 256 * 1024
MAX_LIBRARY_BYTES = 16 * 1024**2
MAX_PROCESS_ROWS = 10000
MAX_EXPLORE_RESPONSE_BYTES = 2 * 1024**2
MAX_EXPLORE_RESULTS = 64
MAX_EXPLORE_PROCESS_ROWS = 2000
MAX_EXPLORE_ARTIFACT_ROWS = 300
_EXPLORE_PLUGINS = {
    "process": {"pstree", "pslist", "psscan", "psxview", "pidhashtable"},
    "socket": {"netscan", "netstat", "sockstat"},
    "module": {
        "dlllist",
        "ldrmodules",
        "librarylist",
        "modules",
        "modscan",
        "modxview",
        "lsmod",
        "hiddenmodules",
        "unloadedmodules",
    },
    "file": {"elfs", "files", "filescan", "handles", "lsof", "maps", "recoverfs", "vadinfo"},
    "context": {
        "bash",
        "capabilities",
        "cmdline",
        "cmdscan",
        "consoles",
        "debugregisters",
        "envars",
        "getservicesids",
        "getsids",
        "hollowprocesses",
        "iat",
        "info",
        "joblinks",
        "kthreads",
        "malfind",
        "mutantscan",
        "perfevents",
        "privileges",
        "privs",
        "processghosting",
        "psaux",
        "pscallstack",
        "ptrace",
        "sessions",
        "suspendedthreads",
        "suspiciousthreads",
        "svclist",
        "svcscan",
        "svcdiff",
        "threads",
        "thrdscan",
        "timeliner",
    },
}
_EXPLORE_LINKS = {"socket": "owns", "module": "loads", "file": "references", "context": "context"}
_RULES_LOCK = RLock()
_YARA_TOKENS = re.compile(
    r'/\*.*?\*/|//[^\r\n]*|"(?:\\.|[^"\\])*"|/(?:\\.|[^/\\\r\n])+/|(?P<include>\binclude)\s*(?=")',
    re.S,
)
_STIX_HASHES = {"md5": "MD5", "sha1": "SHA-1", "sha256": "SHA-256", "sha512": "SHA-512"}


def _digest(data):
    return sha256(data.encode("utf-8")).hexdigest()


def _verified_source(state, digest):
    text = state["sources"][digest]
    if not isinstance(text, str) or _digest(text) != digest:
        raise ValueError("YARA source does not match its saved SHA-256")
    return text


def _name(value):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 160:
        raise ValueError("A name of 1–160 characters is required")
    if any(ord(character) < 32 or ord(character) == 127 for character in value):
        raise ValueError("The name contains a control character")
    return value.strip()


def _identifiers(values):
    if isinstance(values, (str, bytes)) or not isinstance(values, (list, tuple)):
        raise ValueError("Expected a list of identifiers")
    if any(not isinstance(value, str) for value in values):
        raise ValueError("Expected string identifiers")
    return dict.fromkeys(values)


def _active(rows, identifier):
    item = rows[identifier]
    if not item["enabled"]:
        raise ValueError("The selected YARA entry is disabled")
    return item


class YaraCompilerUnavailable(RuntimeError):
    """The isolated runtime cannot validate YARA source."""


def worker_yara_compiler(command):
    """Use the installed worker's stdin-only validation command."""
    argv = [*command, "validate-yara"]

    def compile_rules(text):
        try:
            result = subprocess.run(
                argv,
                input=text,
                encoding="utf-8",
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                env={"PATH": os.defpath, "LANG": "C.UTF-8"},
                timeout=30,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise YaraCompilerUnavailable("YARA validation worker is unavailable") from error
        if result.returncode == 2:
            raise ValueError(result.stderr.strip()[:4096] or "Invalid YARA syntax")
        if result.returncode != 0:
            raise YaraCompilerUnavailable("YARA validation worker is unavailable")

    return compile_rules


class MemoryArtifacts:
    """Store editable YARA entries and retain immutable SHA-256 revisions."""

    def __init__(self, case_folder, *, yara_compiler=None):
        self.path = Path(case_folder).absolute() / "memory" / "yara.json"
        self.yara_compiler = yara_compiler

    def _read(self):
        try:
            with _open_file(self.path) as file:
                data = file.read(MAX_LIBRARY_BYTES + 1)
        except FileNotFoundError:
            return {
                "version": 1,
                "rules": {},
                "sets": {},
                "sources": {},
                "rule_versions": {},
                "set_versions": {},
            }
        if len(data) > MAX_LIBRARY_BYTES:
            raise ValueError("The YARA catalog exceeds its storage limit")
        state = json.loads(data)
        if (
            not isinstance(state, dict)
            or state.get("version") != 1
            or any(
                not isinstance(state.get(key), dict)
                for key in ("rules", "sets", "sources", "rule_versions", "set_versions")
            )
        ):
            raise ValueError("Invalid YARA catalog format")
        return state

    def _write(self, state):
        data = json.dumps(state, ensure_ascii=False, indent=2).encode("utf-8")
        if len(data) > MAX_LIBRARY_BYTES:
            raise ValueError("The YARA catalog exceeds its storage limit")
        with _directory(self.path.parent, create=True) as directory:
            temporary = uuid4().hex + ".partial"
            descriptor = os.open(
                temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory
            )
            try:
                with os.fdopen(descriptor, "wb") as stream:
                    stream.write(data)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, self.path.name, src_dir_fd=directory, dst_dir_fd=directory)
                os.fsync(directory)
            finally:
                with suppress(FileNotFoundError):
                    os.unlink(temporary, dir_fd=directory)

    def _list(self, section):
        return sorted(
            self._read()[section].values(), key=lambda item: (item["name"].casefold(), item["id"])
        )

    def list_rules(self):
        return self._list("rules")

    def list_rule_sets(self):
        return self._list("sets")

    def validate_rules(self, text):
        """Check input bounds, disable external includes, and compile if available."""
        if not isinstance(text, str) or not text.strip() or "\0" in text:
            raise ValueError("A nonempty YARA source without NUL characters is required")
        if len(text.encode("utf-8")) > MAX_RULE_BYTES:
            raise ValueError("YARA source exceeds its size limit")
        if any(match["include"] for match in _YARA_TOKENS.finditer(text)):
            raise ValueError("YARA include directives are disabled")
        if self.yara_compiler is None or self.yara_compiler(text) is False:
            return "unavailable"
        return "compiled"

    def get_rules(self, id):
        return self._read()["rules"][id]

    def save_rules(self, name, text, id=None, *, enabled=None):
        name = _name(name)
        validation = self.validate_rules(text)
        digest = _digest(text)
        with _RULES_LOCK:
            state = self._read()
            previous = (
                state["rules"][id] if id is not None else {"id": uuid4().hex, "enabled": True}
            )
            entry = {
                "id": previous["id"],
                "name": name,
                "sha256": digest,
                "enabled": previous["enabled"] if enabled is None else enabled,
                "validation": validation,
            }
            if not isinstance(entry["enabled"], bool):
                raise ValueError("YARA activation requires a boolean value")
            state["sources"][digest] = text
            state["rule_versions"].setdefault(entry["id"], {})[digest] = True
            state["rules"][entry["id"]] = entry
            self._write(state)
        return entry

    def import_rules(self, filename, content, *, name=None):
        if (
            not isinstance(filename, str)
            or "/" in filename
            or "\\" in filename
            or Path(filename).suffix.lower() not in {".yar", ".yara"}
        ):
            raise ValueError("Choose a local .yar or .yara file")
        if not isinstance(content, (str, bytes)):
            raise ValueError("Expected UTF-8 YARA source")
        if isinstance(content, bytes):
            if len(content) > MAX_RULE_BYTES:
                raise ValueError("YARA source exceeds its size limit")
            content = content.decode("utf-8")
        return self.save_rules(Path(filename).stem if name is None else name, content)

    def export_rules(self, id, *, sha256=None):
        state = self._read()
        if sha256 is None:
            sha256 = state["rules"][id]["sha256"]
        state["rule_versions"][id][sha256]
        return _verified_source(state, sha256)

    def _copy(self, section, versions, identifier, name):
        name = _name(name)
        with _RULES_LOCK:
            state = self._read()
            original = state[section][identifier]
            entry = {**original, "id": uuid4().hex, "name": name}
            digest = entry["sha256"]
            state[section][entry["id"]] = entry
            state[versions][entry["id"]] = {digest: state[versions][identifier][digest]}
            self._write(state)
        return entry

    def copy_rules(self, id, name):
        return self._copy("rules", "rule_versions", id, name)

    def _delete(self, section, identifier):
        with _RULES_LOCK:
            state = self._read()
            if state[section].pop(identifier, None) is None:
                return False
            self._write(state)
        return True

    def delete_rules(self, id):
        return self._delete("rules", id)

    def save_rule_set(self, name, rule_ids, id=None, *, enabled=None):
        name = _name(name)
        identifiers = _identifiers(rule_ids)
        if not identifiers:
            raise ValueError("A YARA set must contain a rule")
        with _RULES_LOCK:
            state = self._read()
            previous = state["sets"][id] if id is not None else {"id": uuid4().hex, "enabled": True}
            rules = []
            for identifier in identifiers:
                rule = _active(state["rules"], identifier)
                rules.append({key: rule[key] for key in ("id", "name", "sha256")})
            digest = _digest(
                json.dumps([(rule["id"], rule["sha256"]) for rule in rules], separators=(",", ":"))
            )
            entry = {
                "id": previous["id"],
                "name": name,
                "sha256": digest,
                "enabled": previous["enabled"] if enabled is None else enabled,
                "rules": rules,
            }
            if not isinstance(entry["enabled"], bool):
                raise ValueError("YARA activation requires a boolean value")
            state["set_versions"].setdefault(entry["id"], {}).setdefault(digest, rules)
            state["sets"][entry["id"]] = entry
            self._write(state)
        return entry

    def delete_rule_set(self, id):
        return self._delete("sets", id)

    def get_rule_set(self, id):
        return self._read()["sets"][id]

    def copy_rule_set(self, id, name):
        return self._copy("sets", "set_versions", id, name)

    def export_rule_set(self, id, *, sha256=None):
        state = self._read()
        if sha256 is None:
            sha256 = state["sets"][id]["sha256"]
        revisions = state["set_versions"][id][sha256]
        sources = (
            _verified_source(state, digest)
            for digest in dict.fromkeys(item["sha256"] for item in revisions)
        )
        return "\n".join(sources)

    def expand_rules(self, ids=(), *, set_ids=(), set_revisions=None):
        """Return enabled selections as versioned source snapshots for a run."""
        state = self._read()
        set_revisions = set_revisions or {}
        selected = [_active(state["rules"], identifier) for identifier in _identifiers(ids)]
        for identifier in _identifiers(set_ids):
            if identifier in set_revisions:
                selected.extend(state["set_versions"][identifier][set_revisions[identifier]])
            else:
                selected.extend(_active(state["sets"], identifier)["rules"])
        snapshots = {}
        for entry in selected:
            digest = entry["sha256"]
            if digest not in snapshots:
                snapshots[digest] = {key: entry[key] for key in ("id", "name", "sha256")}
                snapshots[digest]["text"] = _verified_source(state, digest)
        return list(snapshots.values())


def _column_key(value):
    return re.sub(r"[^a-z0-9]", "", value.casefold())


def _row_value(row, *keys):
    return next((row[key] for key in keys if row.get(key)), "")


def _integer(value):
    if not value:
        return None
    try:
        number = int(value, 16 if value.lower().startswith("0x") else 10)
    except ValueError:
        return None
    return number if 0 <= number < 2**64 else None


def _time(value):
    if not value:
        return None
    try:
        stamp = datetime.fromisoformat(value)
        return stamp.astimezone(UTC) if stamp.tzinfo else stamp.replace(tzinfo=UTC)
    except (ValueError, OverflowError):
        return None


def _process_candidate(parent, child):
    if (
        parent["id"] == child["id"]
        or parent["layer"] != child["layer"]
        or parent["address_space"] != child["address_space"]
    ):
        return False
    if child["ppid"] is not None and child["ppid"] != parent["pid"]:
        return False
    created = _time(child["created_at"])
    if created is None:
        return True
    start = _time(parent["created_at"])
    end = _time(parent["exited_at"])
    return (start is None or start <= created) and (end is None or end >= created)


def process_graph(
    path,
    source_id,
    *,
    layer=None,
    run_id=None,
    plugin=None,
    _row_limit=MAX_PROCESS_ROWS,
    _truncated=None,
):
    """Read a verified process result and resolve parent relationships in its capture."""
    nodes = {}
    paths = {}
    processes = defaultdict(list)
    parents = {}
    path = Path(path)
    with path.open(newline="", encoding="utf-8-sig") as file:
        csv_rows = csv.DictReader(file)
        columns = {_column_key(column): column for column in (csv_rows.fieldnames or [])}
        if not (columns.keys() & {"pid", "processid", "tgid"}):
            raise ValueError("The memory result does not contain a process identifier column")
        for row_number, original in enumerate(csv_rows):
            if row_number >= _row_limit:
                if _truncated is not None:
                    _truncated.append(True)
                    break
                raise ValueError("The process graph exceeds its row limit")
            row = {key: (original[column] or "").strip() for key, column in columns.items()}
            address = _integer(
                _row_value(
                    row, "offsetv", "offsetp", "offset", "taskoffset", "eprocess", "taskstruct"
                )
            )
            address_kind = (
                "virtual" if row.get("offsetv") else "physical" if row.get("offsetp") else "unknown"
            )
            memory_layer = (
                _row_value(row, "layer", "layername", "memorylayer") or layer or address_kind
            )
            if address_kind == "unknown" and memory_layer.casefold() in {"virtual", "physical"}:
                address_kind = memory_layer.casefold()
            offset = None if address is None else hex(address)
            pid = _integer(_row_value(row, "pid", "processid", "tgid"))
            tid = _integer(_row_value(row, "tid", "threadid"))
            if pid is not None and tid is not None and tid != pid:
                # Linux PsList/PsTree can include every thread under the same process PID.
                continue
            if pid is None and offset is None:
                continue
            row_path = original.get("__path") or ""
            if offset is not None:
                identity = [source_id, memory_layer, address_kind, offset]
            else:
                identity = [source_id, memory_layer, run_id, plugin or path.name, row_number]
            identifier = _digest(json.dumps(identity, separators=(",", ":")))
            reference = {"run_id": run_id, "plugin": plugin, "row": row_number, "path": row_path}
            if row_path:
                paths[row_path] = identifier
            if identifier in nodes:
                nodes[identifier]["rows"].append(reference)
                continue
            node = {
                "id": identifier,
                "source_id": source_id,
                "layer": memory_layer,
                "address_space": address_kind,
                "offset": offset,
                "pid": pid,
                "ppid": _integer(_row_value(row, "ppid", "parentpid", "parentprocessid")),
                "name": _row_value(row, "imagefilename", "comm", "processname", "name", "process"),
                "created_at": _row_value(
                    row, "createtime", "createdat", "starttime", "creationtime", "created"
                )
                or None,
                "exited_at": _row_value(row, "exittime", "exitedat", "endtime", "exit") or None,
                "parent_status": "none",
                "rows": [reference],
            }
            nodes[identifier] = node
            processes[(memory_layer, pid)].append(node)
            parents[identifier] = original.get("__parent_path") or ""

    edges = []
    for identifier, child in nodes.items():
        path_parent = nodes.get(paths.get(parents[identifier]))
        ppid = child["ppid"]
        if path_parent is not None and _process_candidate(path_parent, child):
            candidates = [path_parent]
        elif ppid is not None:
            candidates = list(
                islice(
                    (
                        parent
                        for parent in processes[(child["layer"], ppid)]
                        if _process_candidate(parent, child)
                    ),
                    2,
                )
            )
        else:
            candidates = []
        if len(candidates) == 1:
            child["parent_status"] = "linked"
            edges.append({"source": candidates[0]["id"], "target": identifier, "type": "parent"})
        elif len(candidates) > 1:
            child["parent_status"] = "ambiguous"
        elif parents[identifier] or ppid not in (0, None):
            child["parent_status"] = "missing"
    return {"nodes": list(nodes.values()), "edges": edges}


@dataclass(frozen=True)
class ExploreResult:
    """One published CSV with a verified path and its exact grid provenance."""

    plugin_id: str
    path: Path | str | Callable[[], Path]
    attempt: int | None = field(default=None, kw_only=True)
    recorded_path: str | None = field(default=None, kw_only=True)
    analysis_index: int | None = field(default=None, kw_only=True)


def explore_category(plugin_id):
    """Identify the Explore-compatible result types in the public catalogs."""
    plugin = _column_key(plugin_id.rsplit(".", 1)[-1])
    return next((kind for kind, known in _EXPLORE_PLUGINS.items() if plugin in known), None)


def _explore_reference(result, case_id, source_id, run_id, row, path):
    return {
        "case_id": case_id,
        "source_id": source_id,
        "run_id": run_id,
        "plugin": result.plugin_id,
        "attempt": result.attempt,
        "recorded_path": result.recorded_path,
        "analysis_index": result.analysis_index,
        "row": row,
        "row_id": row + 1,
        "path": path,
    }


def _compatible_lifetime(node, observed):
    start = _time(node["created_at"])
    end = _time(node["exited_at"])
    if start is not None and observed < start or end is not None and observed > end:
        return False
    return True if start is not None else None


def _match_process(row, kind, plugin, processes, addresses):
    pid = _integer(_row_value(row, "pid", "processid", "tgid", "ownerpid"))
    scope = _row_value(row, "processlayer", "layername", "layer")
    address_space = ""
    if _row_value(row, "processoffsetv", "eprocess", "taskstruct"):
        address_space = "virtual"
    elif row.get("processoffsetp"):
        address_space = "physical"
    address = _integer(
        _row_value(
            row, "processoffsetv", "processoffsetp", "processoffset", "eprocess", "taskstruct"
        )
    )
    label = _row_value(row, "processname", "process", "comm", "imagefilename", "owner")
    if not label and plugin == "librarylist":
        label = row.get("name", "")
    if label.casefold() in {"-", "?", "n/a", "none", "unknown", "not available"}:
        label = ""
    observed = _time(_row_value(row, "eventtime", "observedat", "connectiontime", "socketcreated"))
    if observed is None and kind == "socket":
        observed = _time(_row_value(row, "created", "createtime"))
    elif observed is None and plugin == "dlllist":
        observed = _time(row.get("loadtime"))

    if address is not None:
        candidates = addresses.get(hex(address), ())
    elif pid is not None:
        candidates = processes.get(pid, ())
    else:
        return pid, "none", None, None

    matches = []
    for node in candidates:
        if (
            pid is not None
            and pid != node["pid"]
            or scope
            and scope.casefold() != node["layer"].casefold()
            or address_space
            and address_space != node["address_space"]
        ):
            continue
        if label and node["name"] and label.casefold() != node["name"].casefold():
            continue
        lifetime = _compatible_lifetime(node, observed) if observed is not None else None
        if lifetime is False:
            continue
        name_match = bool(label and node["name"])
        matches.append((node, name_match, lifetime is True))
        if len(matches) > 1:
            return pid, "ambiguous", None, None

    if not matches:
        return pid, "unmatched", None, None
    node, name_match, time_match = matches[0]
    if address is not None and (scope or address_space):
        basis = "process-offset"
    elif pid is not None and name_match and time_match:
        basis = "pid-name-and-time"
    elif pid is not None and name_match:
        basis = "pid-and-name"
    elif pid is not None and time_match:
        basis = "pid-and-time"
    else:
        return pid, "unverified", None, None
    return pid, "linked", node["id"], basis


def _explore_label(kind, row, raw):
    if kind == "socket":
        local = _row_value(row, "localaddr", "sourceaddr")
        remote = _row_value(row, "foreignaddr", "destinationaddr", "remoteaddr")
        if local or remote:
            return " → ".join(address for address in (local, remote) if address)
    return (
        _row_value(
            row, "path", "filename", "name", "process", "processname", "comm", "variable", "key"
        )
        or raw
    )


def _explore_size(value):
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) + 1


def _explore_processes(published, graph, source_id, case_id, run_id, budget, incomplete):
    nodes = {}
    parent_ids = defaultdict(set)
    for category, result in published:
        if category != "process":
            break
        path = result.path() if callable(result.path) else result.path
        try:
            partial = process_graph(
                path,
                source_id,
                run_id=run_id,
                plugin=result.plugin_id,
                _row_limit=MAX_EXPLORE_PROCESS_ROWS,
                _truncated=incomplete,
            )
        except csv.Error as error:
            raise ValueError("The process result cannot be read as CSV.") from error
        local_ids = {}
        for node in partial["nodes"]:
            identifier = node["id"]
            identity = [case_id, identifier]
            if node["offset"] is None:
                identity.extend((result.attempt, result.recorded_path))
            key = _digest(json.dumps(identity))
            current = nodes.get(key)
            if current is not None and (
                current["pid"] != node["pid"]
                or current["created_at"]
                and node["created_at"]
                and _time(current["created_at"]) != _time(node["created_at"])
            ):
                key = _digest(json.dumps([*identity, node["pid"], node["created_at"]]))
                current = nodes.get(key)
            local_ids[identifier] = key
            refs = [
                _explore_reference(result, case_id, source_id, run_id, item["row"], item["path"])
                for item in node["rows"][:6]
            ]
            if len(node["rows"]) > len(refs):
                incomplete.append(True)
            if current is not None:
                for reference in refs:
                    size = _explore_size(reference)
                    if len(current["rows"]) >= 8 or size > budget:
                        incomplete.append(True)
                        break
                    current["rows"].append(reference)
                    budget -= size
                for name in ("created_at", "exited_at"):
                    if not current[name] and node[name] and _explore_size(node[name]) <= budget:
                        current[name] = node[name]
                        budget -= _explore_size(node[name])
                continue
            node["id"] = key
            node["name"] = node["name"][:256]
            node["rows"] = refs
            size = _explore_size(node) + 10
            if size > budget:
                incomplete.append(True)
                break
            nodes[key] = node
            budget -= size
        for edge in partial["edges"]:
            parent = local_ids.get(edge["source"])
            child = local_ids.get(edge["target"])
            if parent in nodes and child in nodes:
                parent_ids[child].add(parent)

    processes = defaultdict(list)
    addresses = defaultdict(list)
    for node in nodes.values():
        if node["pid"] is not None:
            processes[node["pid"]].append(node)
        if node["offset"] is not None:
            addresses[node["offset"]].append(node)
    graph["nodes"] = list(nodes.values())
    graph["categories"]["process"] = len(nodes)
    for key, node in nodes.items():
        candidates = parent_ids.get(key, set())
        if not candidates and node["ppid"] not in (0, None):
            candidates = set(
                islice(
                    (
                        parent["id"]
                        for parent in processes[node["ppid"]]
                        if _process_candidate(parent, node)
                    ),
                    2,
                )
            )
        if len(candidates) > 1:
            node["parent_status"] = "ambiguous"
        elif candidates:
            edge = {"source": next(iter(candidates)), "target": key, "type": "parent"}
            size = _explore_size(edge)
            if size <= budget:
                graph["edges"].append(edge)
                node["parent_status"] = "linked"
                budget -= size
            else:
                node["parent_status"] = "omitted"
                incomplete.append(True)
        elif node["parent_status"] == "linked":
            node["parent_status"] = "missing"

    return processes, addresses, budget


def _explore_entities(
    published, graph, source_id, case_id, run_id, processes, addresses, budget, incomplete
):
    for kind, result in published:
        if kind == "process":
            continue
        if budget < 250:
            incomplete.append(True)
            break
        path = result.path() if callable(result.path) else result.path
        plugin = _column_key(result.plugin_id.rsplit(".", 1)[-1])
        try:
            with Path(path).open(newline="", encoding="utf-8-sig") as file:
                for index, original in enumerate(csv.DictReader(file)):
                    if index >= MAX_EXPLORE_ARTIFACT_ROWS:
                        incomplete.append(True)
                        break
                    fields = {
                        column: value.strip()
                        for column, value in original.items()
                        if column and value and not column.startswith("__")
                    }
                    row = {_column_key(column): value for column, value in fields.items()}
                    if not row:
                        continue
                    entity_kind = (
                        "context"
                        if plugin == "handles" and row.get("type", "").casefold() != "file"
                        else kind
                    )
                    pid, status, process, basis = _match_process(
                        row, entity_kind, plugin, processes, addresses
                    )
                    identifier = _digest(
                        json.dumps(
                            [
                                case_id,
                                source_id,
                                run_id,
                                result.plugin_id,
                                result.attempt,
                                result.recorded_path,
                                index,
                            ]
                        )
                    )
                    reference = _explore_reference(
                        result, case_id, source_id, run_id, index, original.get("__path") or ""
                    )
                    entity = {
                        "id": identifier,
                        "kind": entity_kind,
                        "name": _explore_label(entity_kind, row, result.plugin_id)[:256],
                        "pid": pid,
                        "process_status": status,
                        "fields": {
                            column[:128]: value[:256] for column, value in list(fields.items())[:20]
                        },
                        "rows": [reference],
                    }
                    edge = (
                        {
                            "source": process,
                            "target": identifier,
                            "type": _EXPLORE_LINKS[entity_kind],
                            "basis": basis,
                        }
                        if process
                        else None
                    )
                    size = _explore_size(entity) + (_explore_size(edge) if edge else 0)
                    if size > budget:
                        incomplete.append(True)
                        break
                    graph["entities"].append(entity)
                    graph["categories"][entity_kind] += 1
                    if edge:
                        graph["relationships"].append(edge)
                    budget -= size
        except csv.Error as error:
            raise ValueError("The memory result cannot be read as CSV.") from error


def explore_graph(results, source_id, *, case_id, run_id):
    """Stream published result rows into a bounded process graph and contextual pivots."""
    # Match the Host's CSV importer. Explore previews only bounded excerpts of large cells.
    csv.field_size_limit(max(csv.field_size_limit(), 16 * 1024**2))
    graph = {
        "nodes": [],
        "edges": [],
        "entities": [],
        "relationships": [],
        "categories": dict.fromkeys(_EXPLORE_PLUGINS, 0),
        "truncated": False,
    }
    budget = MAX_EXPLORE_RESPONSE_BYTES - _explore_size(graph) - 48
    incomplete = []
    published = []
    for result in results:
        category = explore_category(result.plugin_id)
        if category is not None:
            if len(published) >= MAX_EXPLORE_RESULTS:
                incomplete.append(True)
                break
            published.append((category, result))
    process_order = {"pstree": 0, "pslist": 1, "psscan": 2, "psxview": 3, "pidhashtable": 4}
    published.sort(
        key=lambda pair: process_order.get(_column_key(pair[1].plugin_id.rsplit(".", 1)[-1]), 5)
    )
    processes, addresses, budget = _explore_processes(
        published, graph, source_id, case_id, run_id, budget, incomplete
    )
    _explore_entities(
        published, graph, source_id, case_id, run_id, processes, addresses, budget, incomplete
    )
    graph["truncated"] = bool(incomplete)
    return graph


def _stix_literal(value):
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


def _stix_pattern(kind, value):
    if kind == "ip":
        kind = f"ipv{ipaddress.ip_address(value).version}-addr"
    elif kind == "domain":
        if value.startswith("*."):
            expression = r"^.+\." + re.escape(value[2:]) + "$"
            return f"[domain-name:value MATCHES {_stix_literal(expression)}]"
        kind = "domain-name"
    elif kind in _STIX_HASHES:
        return f"[file:hashes.'{_STIX_HASHES[kind]}' = {_stix_literal(value)}]"
    return f"[{kind}:value = {_stix_literal(value)}]"


def _stix_timestamp(value):
    stamp = value.astimezone(UTC) if value.tzinfo else value.replace(tzinfo=UTC)
    return stamp.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def stix_bundle(indicators, *, case_id, created_at=None):
    """Export existing tracked case indicators or Indicator objects as STIX 2.1."""
    if not isinstance(case_id, str) or not case_id.strip():
        raise ValueError("A case identifier is required for STIX export")
    if isinstance(created_at, str):
        created_at = _time(created_at)
        if created_at is None:
            raise ValueError("Invalid STIX export timestamp")
    timestamp = _stix_timestamp(created_at or datetime.now(UTC))
    objects = []
    seen = set()
    for existing in indicators:
        record = existing if isinstance(existing, Mapping) else {}
        normalized = (
            indicator(record["value"], record["kind"], record.get("label", ""))
            if record
            else indicator(existing.value, existing.kind, existing.label)
        )
        key = normalized.kind, normalized.value
        if key in seen:
            continue
        seen.add(key)
        record_id = record.get("id")
        stix_id = UUID(record_id, version=4) if record_id else uuid4()
        added = _time(record.get("added"))
        date = _stix_timestamp(added) if added else timestamp
        objects.append(
            {
                "type": "indicator",
                "spec_version": "2.1",
                "id": f"indicator--{stix_id}",
                "created": date,
                "modified": date,
                "valid_from": date,
                "name": normalized.label or normalized.value,
                "pattern": _stix_pattern(*key),
                "pattern_type": "stix",
                "pattern_version": "2.1",
                "external_references": [{"source_name": "Kogarasu", "external_id": case_id}],
            }
        )
    return {"type": "bundle", "id": f"bundle--{uuid4()}", "objects": objects}
