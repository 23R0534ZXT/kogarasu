"""Case-local YARA rules and defensive views over verified memory results."""

import csv
import ipaddress
import json
import os
import re
import subprocess
from collections import defaultdict
from collections.abc import Mapping
from contextlib import suppress
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from threading import RLock
from uuid import UUID, uuid4

from fireblade.core.ioc_hunt import indicator
from fireblade.web.memory_sources import _directory, _open_file

MAX_RULE_BYTES = 256 * 1024
MAX_LIBRARY_BYTES = 16 * 1024**2
MAX_PROCESS_ROWS = 10000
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
    if parent["id"] == child["id"] or parent["layer"] != child["layer"]:
        return False
    if child["ppid"] is not None and child["ppid"] != parent["pid"]:
        return False
    created = _time(child["created_at"])
    if created is None:
        return True
    start = _time(parent["created_at"])
    end = _time(parent["exited_at"])
    return (start is None or start <= created) and (end is None or end >= created)


def process_graph(path, source_id, *, layer=None, run_id=None, plugin=None):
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
            if row_number >= MAX_PROCESS_ROWS:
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
            offset = None if address is None else hex(address)
            pid = _integer(_row_value(row, "pid", "processid", "tgid"))
            if pid is None and offset is None:
                continue
            row_path = original.get("__path") or ""
            if offset is not None:
                identity = [source_id, memory_layer, offset]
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
            candidates = [
                parent
                for parent in processes[(child["layer"], ppid)]
                if _process_candidate(parent, child)
            ]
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
