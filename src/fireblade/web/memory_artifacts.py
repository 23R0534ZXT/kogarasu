"""Case-local YARA rules and defensive views over verified memory results."""

import csv
import ipaddress
import json
import os
import re
import subprocess
from collections import defaultdict
from collections.abc import Callable, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from hashlib import sha256
from io import BytesIO, TextIOWrapper
from itertools import islice
from pathlib import Path, PurePosixPath
from stat import S_ISLNK
from threading import RLock
from time import monotonic
from urllib.parse import quote, unquote, urlsplit
from uuid import UUID, uuid4, uuid5
from zipfile import BadZipFile, ZipFile

import httpx

from fireblade.core import case_workspace
from fireblade.core.linux_streams import validate_zip
from fireblade.web import offline
from fireblade.web.memory_sources import _directory, _open_file

MAX_RULE_BYTES = 256 * 1024
MAX_SCAN_RULE_BYTES = 2 * 1024**2
MAX_GITHUB_ARCHIVE_BYTES = 16 * 1024**2
MAX_GITHUB_ARCHIVE_MEMBERS = 4096
MAX_GITHUB_ARCHIVE_METADATA = 2 * 1024**2
MAX_GITHUB_RULES = 64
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
_STIX_FIELDS = {
    "artifact-url": "artifact:url",
    "directory": "directory:path",
    "email-addr": "email-addr:value",
    "file-name": "file:name",
    "mac-addr": "mac-addr:value",
    "mutex": "mutex:name",
    "process-cmdline": "process:command_line",
    "process-cwd": "process:cwd",
    "process-name": "process:image_ref.name",
    "software": "software:name",
    "user-account": "user-account:user_id",
    "windows-registry-key": "windows-registry-key:key",
    "x509-certificate": "x509-certificate:hashes.'SHA-1'",
}
_STIX_NUMERIC_FIELDS = {
    "autonomous-system": "autonomous-system:number",
    "network-traffic": "network-traffic:src_port",
}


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


class YaraSourceUnavailable(ValueError):
    """The approved remote rule source cannot be read."""


@dataclass(frozen=True)
class _GitHubRuleSource:
    origin: str
    download: str
    name: str
    archive: bool
    commit: str | None = None
    directory: tuple[str, ...] = ()


def _github_rule_url(url):
    try:
        parts = urlsplit(url)
        host = parts.hostname
        if (
            parts.scheme != "https"
            or host not in {"github.com", "www.github.com", "raw.githubusercontent.com"}
            or parts.netloc.lower() != host
            or parts.query
            or parts.fragment
            or any(char.isspace() for char in url)
        ):
            raise ValueError
        segments = [unquote(piece, errors="strict") for piece in parts.path.strip("/").split("/")]
        owner, repository = segments[:2]
        repository = repository.removesuffix(".git")
        if (
            not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}", owner)
            or not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", repository)
            or repository in {".", ".."}
        ):
            raise ValueError
        if any(
            piece in {"", ".", ".."}
            or len(piece) > 255
            or any(ord(char) < 32 or ord(char) == 127 or char in "/\\" for char in piece)
            for piece in segments[2:]
        ):
            raise ValueError
        base = f"https://github.com/{owner}/{repository}"
        if host != "raw.githubusercontent.com" and len(segments) == 2:
            return _GitHubRuleSource(
                base,
                f"https://codeload.github.com/{owner}/{repository}/zip/HEAD",
                repository,
                True,
            )
        if host != "raw.githubusercontent.com" and segments[2:3] == ["tree"]:
            if len(segments) < 4 or not re.fullmatch(r"[0-9a-fA-F]{40}", segments[3]):
                raise ValueError
            commit = segments[3].lower()
            directory = tuple(segments[4:])
            path = "/".join(quote(piece, safe="") for piece in (commit, *directory))
            return _GitHubRuleSource(
                f"{base}/tree/{path}",
                f"https://codeload.github.com/{owner}/{repository}/zip/{commit}",
                directory[-1] if directory else repository,
                True,
                commit,
                directory,
            )
        if host != "raw.githubusercontent.com" and segments[2:3] != ["blob"]:
            raise ValueError
        target = segments[3:] if host != "raw.githubusercontent.com" else segments[2:]
        if len(target) < 2 or PurePosixPath(target[-1]).suffix.lower() not in {".yar", ".yara"}:
            raise ValueError
        path = "/".join(quote(piece, safe="") for piece in target)
        commit = target[0].lower() if re.fullmatch(r"[0-9a-fA-F]{40}", target[0]) else None
        return _GitHubRuleSource(
            f"{base}/blob/{path}",
            f"https://raw.githubusercontent.com/{owner}/{repository}/{path}",
            target[-1],
            False,
            commit,
        )
    except (AttributeError, TypeError, UnicodeError, ValueError):
        raise ValueError(
            "Choose a public HTTPS GitHub repository, commit tree, or .yar/.yara file URL."
        ) from None


def _read_github(client, url, limit):
    deadline = monotonic() + 30
    try:
        with client.stream(
            "GET",
            url,
            follow_redirects=False,
            headers={"Accept-Encoding": "identity", "User-Agent": "Kogarasu-memory"},
        ) as response:
            if response.is_redirect:
                raise YaraSourceUnavailable("The GitHub rule source returned a redirect.")
            response.raise_for_status()
            if response.headers.get("content-encoding", "identity").lower() != "identity":
                raise YaraSourceUnavailable(
                    "The GitHub rule source returned an unsupported encoding."
                )
            content = bytearray()
            blocks = (response.content,) if response.is_stream_consumed else response.iter_raw()
            for block in blocks:
                if monotonic() > deadline:
                    raise YaraSourceUnavailable("The GitHub rule source timed out.")
                if len(content) + len(block) > limit:
                    raise ValueError("The GitHub rule source exceeds the import limit.")
                content.extend(block)
    except httpx.HTTPError:
        raise YaraSourceUnavailable("The public GitHub rule source is unavailable.") from None
    return bytes(content)


def _github_archive_members(content, source):
    stream = BytesIO(content)
    try:
        validate_zip(stream, MAX_GITHUB_ARCHIVE_MEMBERS, MAX_GITHUB_ARCHIVE_METADATA)
    except (OSError, ValueError) as error:
        raise ValueError(
            "The GitHub ZIP metadata is invalid or exceeds the import limit."
        ) from error
    try:
        with ZipFile(stream) as archive:
            comment = archive.comment.decode("ascii", errors="replace")
            commit = comment if re.fullmatch(r"[0-9a-f]{40}", comment) else None
            if source.commit is not None and commit != source.commit:
                raise ValueError("The GitHub ZIP does not identify the requested commit.")
            members = []
            for info in archive.infolist():
                path = PurePosixPath(info.filename)
                if path.suffix.lower() not in {".yar", ".yara"} or info.is_dir():
                    continue
                if source.directory and (
                    len(path.parts) < len(source.directory) + 2
                    or path.parts[1 : 1 + len(source.directory)] != source.directory
                ):
                    continue
                if (
                    path.is_absolute()
                    or len(path.parts) < 2
                    or ".." in path.parts
                    or len(info.filename) > 1024
                    or "\\" in info.filename
                    or any(ord(char) < 32 or ord(char) == 127 for char in info.filename)
                    or S_ISLNK(info.external_attr >> 16)
                ):
                    raise ValueError("The GitHub ZIP contains an unsafe YARA member name.")
                if len(members) >= MAX_GITHUB_RULES:
                    raise ValueError(
                        "The GitHub repository has too many YARA files. Import individual file URLs."
                    )
                members.append(info)
            total = 0
            for item in sorted(members, key=lambda member: member.filename):
                name = str(PurePosixPath(*PurePosixPath(item.filename).parts[1:]))
                if item.file_size > MAX_RULE_BYTES:
                    yield name, None, commit
                    continue
                with archive.open(item) as file:
                    contents = file.read(MAX_RULE_BYTES + 1)
                if len(contents) > MAX_RULE_BYTES:
                    yield name, None, commit
                    continue
                total += len(contents)
                if total > MAX_SCAN_RULE_BYTES:
                    raise ValueError("The GitHub repository exceeds the decoded YARA source limit.")
                yield name, contents, commit
    except (BadZipFile, EOFError, RuntimeError, NotImplementedError) as error:
        raise ValueError(
            "The GitHub rule repository did not return a readable ZIP archive."
        ) from error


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

    def save_rules(self, name, text, id=None, *, enabled=None, origin=None):
        name = _name(name)
        validation = self.validate_rules(text)
        with _RULES_LOCK:
            state = self._read()
            entry = self._save_rule(state, name, text, validation, id, enabled, origin)
            self._write(state)
        return entry

    @staticmethod
    def _save_rule(state, name, text, validation, id, enabled, origin):
        digest = _digest(text)
        previous = state["rules"][id] if id is not None else {"id": uuid4().hex, "enabled": True}
        entry = {
            "id": previous["id"],
            "name": name,
            "sha256": digest,
            "enabled": previous["enabled"] if enabled is None else enabled,
            "validation": validation,
        }
        if not isinstance(entry["enabled"], bool):
            raise ValueError("YARA activation requires a boolean value")
        history = state["rule_versions"].setdefault(entry["id"], {})
        if origin is not None:
            history[digest] = {"origin": origin}
        revision = history.setdefault(digest, True)
        if isinstance(revision, dict) and revision.get("origin"):
            entry["origin"] = revision["origin"]
        state["sources"][digest] = text
        state["rules"][entry["id"]] = entry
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
        return self.save_rules(
            Path(filename).stem if name is None else name,
            content,
            origin={"type": "file", "name": _name(filename)},
        )

    def import_github(self, url, *, name=None, client=None):
        """Explicitly import a public GitHub YARA file or repository into a pinned set."""
        if offline.enabled():
            raise YaraSourceUnavailable("GitHub YARA import is unavailable in offline mode.")
        source = _github_rule_url(url)
        default_name = source.name if source.archive else PurePosixPath(source.name).stem
        name = _name(default_name if name is None else name)
        limit = MAX_GITHUB_ARCHIVE_BYTES if source.archive else MAX_RULE_BYTES
        if client is None:
            with httpx.Client(timeout=httpx.Timeout(8), follow_redirects=False) as transport:
                content = _read_github(transport, source.download, limit)
        else:
            content = _read_github(client, source.download, limit)
        members = (
            _github_archive_members(content, source)
            if source.archive
            else [(source.name, content, source.commit)]
        )
        prepared = []
        skipped = []
        seen = set()
        set_origin = {"type": "github", "url": source.origin}
        for member, data, commit in members:
            try:
                if data is None:
                    raise ValueError("YARA source exceeds its size limit")
                text = data.decode("utf-8")
                label = _name(PurePosixPath(member).stem)
                if text in seen:
                    raise ValueError("Duplicate rule source")
                validation = self.validate_rules(text)
            except ValueError as error:
                if not source.archive:
                    raise
                skipped.append({"member": member, "reason": str(error)[:300]})
                continue
            seen.add(text)
            if commit is not None:
                set_origin["commit"] = commit
            prepared.append((label, text, validation, {**set_origin, "member": member}))
        if not prepared:
            raise ValueError("The GitHub repository contains no importable YARA files.")
        combined = "\n".join(text for _, text, _, _ in prepared)
        if len(combined.encode("utf-8")) > MAX_SCAN_RULE_BYTES:
            raise ValueError("The combined GitHub YARA rule source exceeds the scan limit.")
        if len(prepared) > 1 and self.yara_compiler is not None:
            self.yara_compiler(combined)
        with _RULES_LOCK:
            state = self._read()
            rules = [
                self._save_rule(state, label, text, validation, None, True, origin)
                for label, text, validation, origin in prepared
            ]
            entry = self._save_set(
                state, name, [rule["id"] for rule in rules], None, True, set_origin
            )
            self._write(state)
        return {"rules": rules, "set": entry, "skipped": skipped}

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
            entry = self._save_set(state, name, identifiers, id, enabled, None)
            self._write(state)
        return entry

    @staticmethod
    def _save_set(state, name, identifiers, id, enabled, origin):
        previous = state["sets"][id] if id is not None else {"id": uuid4().hex, "enabled": True}
        rules = []
        for identifier in identifiers:
            rule = _active(state["rules"], identifier)
            rules.append(
                {key: rule[key] for key in ("id", "name", "sha256", "origin") if key in rule}
            )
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
        if origin is None and previous.get("sha256") == digest:
            origin = previous.get("origin")
        if origin is not None:
            entry["origin"] = origin
        state["set_versions"].setdefault(entry["id"], {}).setdefault(digest, rules)
        state["sets"][entry["id"]] = entry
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

    def _expand_rules(self, ids, set_ids, set_revisions):
        state = self._read()
        set_revisions = set_revisions or {}
        selected = [_active(state["rules"], identifier) for identifier in _identifiers(ids)]
        groups = []
        for identifier in _identifiers(set_ids):
            if identifier in set_revisions:
                digest = set_revisions[identifier]
                selected.extend(state["set_versions"][identifier][digest])
                groups.append({"id": identifier, "sha256": digest})
            else:
                group = _active(state["sets"], identifier)
                selected.extend(group["rules"])
                groups.append(
                    {key: group[key] for key in ("id", "name", "sha256", "origin") if key in group}
                )
        snapshots = {}
        for entry in selected:
            digest = entry["sha256"]
            if digest not in snapshots:
                snapshots[digest] = {
                    key: entry[key] for key in ("id", "name", "sha256", "origin") if key in entry
                }
                snapshots[digest]["text"] = _verified_source(state, digest)
        return list(snapshots.values()), groups

    def expand_rules(self, ids=(), *, set_ids=(), set_revisions=None):
        """Return enabled selections as versioned source snapshots for a run."""
        snapshots, _ = self._expand_rules(ids, set_ids, set_revisions)
        return snapshots

    def yara_run_options(self, requested):
        """Freeze one explicit source of YARA rules and their digests for a run."""
        if {"rule_versions", "rule_set_versions"} & requested.keys():
            raise ValueError("YARA rule versions are recorded by Host.")
        options = dict(requested)
        rule_ids = options.pop("rule_ids", [])
        set_ids = options.pop("set_ids", [])
        _identifiers(rule_ids)
        _identifiers(set_ids)
        sources = options.pop("rules", None)
        submitted = options.pop("rules_text", None)
        if sum((bool(rule_ids or set_ids), sources is not None, submitted is not None)) != 1:
            raise ValueError("Choose one source of rules for this YARA scan.")
        scope = options.pop("scan_scope", "kernel")
        scope = options.get("scope", scope)
        if scope not in ("kernel", "process", "vad", "vma"):
            raise ValueError("YARA scope must be kernel or process.")
        if "pid" in options:
            pid = options["pid"]
            if (
                scope == "kernel"
                or not isinstance(pid, list)
                or not pid
                or len(pid) > 1024
                or any(type(value) is not int or not 1 <= value < 2**32 for value in pid)
            ):
                raise ValueError("Choose process identifiers only for a process YARA scan.")
        groups = []
        if rule_ids or set_ids:
            snapshots, groups = self._expand_rules(rule_ids, set_ids, None)
            text = "\n".join(item.pop("text") for item in snapshots)
        elif sources is not None:
            if (
                not isinstance(sources, list)
                or not sources
                or any(not isinstance(item, str) or not item.strip() for item in sources)
            ):
                raise ValueError("YARA rules must be nonempty source strings.")
            distinct = list(dict.fromkeys(sources))
            snapshots = [
                {"sha256": _digest(item), "origin": {"type": "inline"}} for item in distinct
            ]
            text = "\n".join(distinct)
        else:
            if not isinstance(submitted, str):
                raise ValueError("YARA requires nonempty rule text.")
            text = submitted
            snapshots = [{"sha256": _digest(text), "origin": {"type": "inline"}}]
        if not text.strip() or "\0" in text or len(text.encode("utf-8")) > MAX_SCAN_RULE_BYTES:
            raise ValueError("YARA requires valid rule source within the 2 MiB scan limit.")
        if any(match["include"] for match in _YARA_TOKENS.finditer(text)):
            raise ValueError("YARA include directives are disabled")
        return {
            **options,
            "scope": scope,
            "rules_text": text,
            "rule_versions": snapshots,
            "rule_set_versions": groups,
        }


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


def _matches_process_parent(parent, child):
    return (
        parent["id"] != child["id"]
        and parent["layer"] == child["layer"]
        and parent["address_space"] == child["address_space"]
        and (child["ppid"] is None or child["ppid"] == parent["pid"])
    )


def _process_candidate(parent, child):
    if not _matches_process_parent(parent, child):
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
    is_pstree = plugin is not None and _column_key(plugin.rsplit(".", 1)[-1]) == "pstree"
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
            if row_path:
                paths[row_path] = None if row_path in paths else (node, reference)
            if identifier in nodes:
                nodes[identifier]["rows"].append(reference)
                continue
            nodes[identifier] = node
            processes[(memory_layer, pid)].append(node)
            parents[identifier] = original.get("__parent_path") or ""

    edges = []
    for identifier, child in nodes.items():
        path_parent = None
        reported = paths.get(parents[identifier])
        if reported is not None:
            observation, reference = reported
            if (
                is_pstree
                and not _process_candidate(observation, child)
                and _matches_process_parent(observation, child)
            ):
                # Preserve the exact TreeGrid observation without substituting a PID-only parent.
                child["parent_status"] = "unresolved_time"
                child["reported_parent"] = {
                    "pid": observation["pid"],
                    "name": observation["name"][:256],
                    "reference": reference,
                }
                continue
            path_parent = nodes[observation["id"]]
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
    run_id: str | None = field(default=None, kw_only=True)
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
        "run_id": result.run_id or run_id,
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
                run_id=result.run_id or run_id,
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
            reported = node.get("reported_parent")
            if reported:
                original = reported["reference"]
                reported["reference"] = _explore_reference(
                    result, case_id, source_id, run_id, original["row"], original["path"]
                )
            if len(node["rows"]) > len(refs):
                incomplete.append(True)
            if current is not None:
                if reported and "reported_parent" not in current:
                    annotation = {"reported_parent": reported, "parent_status": "unresolved_time"}
                    size = _explore_size(annotation)
                    if size <= budget:
                        current.update(annotation)
                        budget -= size
                    else:
                        current["parent_status"] = "unresolved_time"
                        incomplete.append(True)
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
        if node["parent_status"] == "unresolved_time":
            continue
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
                                result.run_id or run_id,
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


@contextmanager
def _result_csv(source):
    stream = TextIOWrapper(source, encoding="utf-8-sig", newline="")
    try:
        yield stream
    finally:
        stream.detach()


def read_memory_cell(source, row_id, column):
    """Read a one-based evidence cell from a verified published CSV."""
    if not column or column.startswith("__") or row_id < 1:
        raise ValueError("Choose a row and an evidence column.")
    csv.field_size_limit(max(csv.field_size_limit(), 16 * 1024**2))
    try:
        with _result_csv(source) as stream:
            reader = csv.DictReader(stream)
            if (reader.fieldnames or []).count(column) != 1:
                raise ValueError("The result does not have a unique column with that name.")
            row = next(islice(reader, row_id - 1, None), None)
            if row is None:
                raise FileNotFoundError("The evidence row no longer exists.")
            return row.get(column) or ""
    except csv.Error as error:
        raise ValueError("The memory result cannot be read as CSV.") from error


def yara_matches(source, offset, limit):
    """Stream one bounded page of a verified match result; preserve original row IDs."""
    csv.field_size_limit(max(csv.field_size_limit(), 16 * 1024**2))
    rows = []
    budget = 1024**2
    abbreviated = False
    try:
        with _result_csv(source) as stream:
            reader = csv.DictReader(stream)
            columns = [
                column for column in (reader.fieldnames or []) if not column.startswith("__")
            ]
            for index, row in enumerate(islice(reader, offset, offset + limit), start=offset + 1):
                preview = {column: (row.get(column) or "")[:4096] for column in columns}
                item = {"row_id": index, "values": preview}
                size = _explore_size(item)
                if size > budget:
                    abbreviated = True
                    break
                if any(len(row.get(column) or "") > 4096 for column in columns):
                    abbreviated = True
                rows.append(item)
                budget -= size
    except csv.Error as error:
        raise ValueError("The YARA match result cannot be read as CSV.") from error
    return {"columns": columns, "rows": rows, "abbreviated": abbreviated}


def yara_scan_summary(run):
    """Return scan history with captured rule identities and no rule source text."""
    options = run.get("request", {}).get("options", {})
    metadata = {
        key: run.get(key)
        for key in ("id", "source_id", "status", "created", "attempt", "error", "removed_at")
    }
    for key in ("rule_versions", "rule_set_versions"):
        version_list = options.get(key)
        metadata[key] = []
        if not isinstance(version_list, list):
            continue
        for item in version_list:
            if not isinstance(item, Mapping) or not re.fullmatch(
                r"[0-9a-f]{64}", str(item.get("sha256"))
            ):
                continue
            entry = {
                name: item[name]
                for name in ("id", "name", "sha256")
                if isinstance(item.get(name), str)
            }
            origin = item.get("origin")
            if isinstance(origin, Mapping):
                public_origin = _public_yara_origin(origin)
                if public_origin:
                    entry["origin"] = public_origin
            metadata[key].append(entry)
    if not metadata["rule_versions"]:
        previous = options.get("rules_text")
        rules = [previous] if isinstance(previous, str) else options.get("rules")
        if isinstance(rules, list):
            metadata["rule_versions"] = [
                {"sha256": _digest(text), "origin": {"type": "inline"}}
                for text in dict.fromkeys(item for item in rules if isinstance(item, str))
            ]
    metadata["scope"] = options.get("scope", options.get("scan_scope", "kernel"))
    metadata["count"] = sum(result.get("row_count", 0) for result in run["results"])
    return metadata


def _public_yara_origin(origin):
    kind = origin.get("type")
    if kind == "inline":
        return {"type": kind}
    if kind == "file":
        name = origin.get("name")
        if isinstance(name, str) and not any(char in name for char in "/\\\r\n\0"):
            return {"type": kind, "name": name}
    if kind == "github":
        try:
            source = _github_rule_url(origin.get("url"))
        except ValueError:
            return None
        exposed = {"type": kind, "url": source.origin}
        member = origin.get("member")
        if (
            isinstance(member, str)
            and len(member) <= 1024
            and not any(ord(char) < 32 for char in member)
        ):
            exposed["member"] = member
        commit = origin.get("commit")
        if isinstance(commit, str) and re.fullmatch(r"[0-9a-f]{40}", commit):
            exposed["commit"] = commit
        return exposed
    return None


def _memory_origin(observation):
    origin = observation.get("memory") if isinstance(observation, Mapping) else None
    return origin if isinstance(origin, Mapping) else {}


def source_indicators(records, source_id=None):
    """Filter tracked case indicators to the requested image and its observations."""
    if source_id is None:
        return records
    found = []
    for record in records:
        observations = [
            observation
            for observation in record.get("observations", [])
            if _memory_origin(observation).get("source_id") == source_id
        ]
        if observations:
            found.append({**record, "observations": observations})
    return found


def detach_memory_indicator(folder, ioc_id, source_id):
    def update(workspace):
        entry = next((record for record in workspace["iocs"] if record["id"] == ioc_id), None)
        if entry is None:
            raise KeyError(ioc_id)
        observations = entry.get("observations", [])
        retained = [
            item for item in observations if _memory_origin(item).get("source_id") != source_id
        ]
        if len(observations) == len(retained):
            raise FileNotFoundError("The indicator has no link to this memory source.")
        if any(
            _memory_origin(item).get("source_id") == source_id
            and _memory_origin(item).get("description")
            for item in observations
        ):
            case_workspace.advance_indicator_stix_time(entry)
        entry["observations"] = retained

    case_workspace.mutate(folder, update)


def _stix_literal(value):
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


def _stix_pattern(kind, value):
    if kind in _STIX_NUMERIC_FIELDS:
        return f"[{_STIX_NUMERIC_FIELDS[kind]} = {value}]"
    if kind in _STIX_FIELDS:
        return f"[{_STIX_FIELDS[kind]} = {_stix_literal(value)}]"
    if kind == "file-path":
        path = case_workspace.observable_path(value)
        return (
            f"[file:name = {_stix_literal(path.name)} "
            f"AND file:parent_directory_ref.path = {_stix_literal(str(path.parent))}]"
        )
    if kind.startswith("artifact-"):
        return f"[artifact:hashes.'{_STIX_HASHES[kind[9:]]}' = {_stix_literal(value)}]"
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


def stix_bundle(indicators, *, case_id, source_id=None, created_at=None):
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
            case_workspace.normalize_indicator(
                record["value"], record["kind"], record.get("label", "")
            )
            if record
            else case_workspace.normalize_indicator(existing.value, existing.kind, existing.label)
        )
        key = normalized.kind, normalized.value
        if key in seen:
            continue
        seen.add(key)
        record_id = record.get("id")
        stix_id = UUID(record_id, version=4) if record_id else uuid4()
        if source_id is not None:
            # An image projection carries distinct references and a source-specific description.
            stix_id = uuid5(stix_id, f"kogarasu-memory:{source_id}")
        added = _time(record.get("added"))
        date = _stix_timestamp(added) if added else timestamp
        modified = _time(record.get("stix_modified"))
        origins = [_memory_origin(observation) for observation in record.get("observations", [])]
        references = [{"source_name": "Kogarasu", "external_id": case_id}]
        source_ids = {
            source
            for origin in origins
            if isinstance(source := origin.get("source_id"), str)
            and re.fullmatch(r"[0-9a-f]{64}", source)
        }
        references.extend(
            {"source_name": "Kogarasu memory evidence", "external_id": source_id}
            for source_id in sorted(source_ids)
        )
        item = {
            "type": "indicator",
            "spec_version": "2.1",
            "id": f"indicator--{stix_id}",
            "created": date,
            "modified": max(date, _stix_timestamp(modified)) if modified else date,
            "valid_from": date,
            "name": normalized.label or normalized.value,
            "pattern": _stix_pattern(*key),
            "pattern_type": "stix",
            "pattern_version": "2.1",
            "external_references": references,
        }
        latest_description = max(
            (origin for origin in origins if origin.get("description")),
            key=lambda origin: (
                _time(origin.get("description_modified")) or datetime.min.replace(tzinfo=UTC),
                origin["description"],
            ),
            default=None,
        )
        if latest_description is not None:
            item["description"] = latest_description["description"]
        objects.append(item)
    return {"type": "bundle", "id": f"bundle--{uuid4()}", "objects": objects}
