"""What no dedicated reader knows, read anyway: nothing a collection holds is left unread.

A collection from an offline collector holds more than event logs and hives: the binaries of the
running processes, browser profiles (SQLite, Firefox's compressed JSON, key-value stores), command
outputs, configuration. A file that no reader recognises is classified by its content and read by the
generic reader of that kind:

* **SQLite** — every table becomes a table of the analysis (blobs as hex);
* **mozlz4** (Firefox's compressed JSON) and **JSON** — flattened to rows;
* **text** — one row per line;
* **PE** (exe, dll, sys…) and every other **binary** — one row of the *Files inventory*: size, dates,
  SHA-256, type and, for a PE, its machine, compile time, subsystem and whether it carries a signature.

Nothing is decoded that the file does not state, and the source is only ever read.
"""

import codecs
import csv
import hashlib
import io
import json
import re
import sqlite3
import stat
import struct
import sys
import tempfile
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager
from contextvars import copy_context
from datetime import UTC, datetime
from pathlib import Path

from fireblade.core import textreader
from fireblade.core.csv_chunks import file_identity
from fireblade.core.encodings import filesystem_display
from fireblade.core.errors import OperationCancelled, job_cancelled
from fireblade.core.timestamps import canonical_time, stat_time

TEXT_BYTES = (
    4 * 1024 * 1024
)  # a text file is read to here; the rest is counted, not dropped silently
JSON_BYTES = 32 * 1024**2
JSON_SUFFIXES = {".json", ".jsonl", ".js"}
MOZLZ4_MAGIC = b"mozLz40\0"

INVENTORY_HEADER = [
    "Path",
    "Name",
    "Extension",
    "Size",
    "Modified (UTC)",
    "SHA-256",
    "Type",
    "Machine",
    "Compiled (UTC)",
    "Subsystem",
    "Sections",
    "Signed",
    "Note",
]
MACHINES = {0x14C: "x86", 0x8664: "x64", 0x1C0: "ARM", 0xAA64: "ARM64", 0x200: "IA-64"}
SUBSYSTEMS = {
    1: "Native",
    2: "Windows GUI",
    3: "Windows console",
    5: "OS/2",
    7: "POSIX",
    9: "Windows CE",
    10: "EFI",
}


def classify(path, *, head=None, pe_header=None):
    """The kind of a file, from its first bytes and, failing that, its name."""
    path = Path(path)
    if head is None:
        try:
            with path.open("rb") as stream:
                head = stream.read(4096)
        except OSError:
            return "binary"
    if head.startswith(b"SQLite format 3\x00"):
        return "sqlite"
    if head.startswith(MOZLZ4_MAGIC):
        return "mozlz4"
    if head[:2] == b"MZ" and (pe_header if pe_header is not None else pe_fields(path, head=head)):
        return "pe"
    suffix = path.suffix.casefold()
    textish = (
        suffix in (*textreader.TEXT_SUFFIXES, *textreader.HTML_SUFFIXES)
        or suffix in textreader.STRUCTURED_SUFFIXES
        or suffix in JSON_SUFFIXES
    )
    encoding = textreader.bom_encoding(head) or (
        textreader.unicode_without_bom(head) if textish else None
    )
    if encoding:
        decoded = head.decode(encoding, errors="replace")
    else:
        if b"\x00" in head[:2048]:
            return "binary"
        # A prefix may end inside a perfectly valid UTF-8 character. Decode it
        # as a sample, not a complete document, before checking the JSON token.
        decoded, used = textreader.decode_bytes(head, partial=True)
        controls = sum(byte < 9 or 13 < byte < 32 for byte in head)
        if head and controls >= len(head) * 0.02 and (not textish or used != "utf-8"):
            return "binary"
    start = decoded.lstrip()
    if suffix in JSON_SUFFIXES and start[:1] in ("{", "["):
        return "json"
    # JSON and JSON Lines also allow top-level strings, numbers and literals.
    # Do not apply that rule to JavaScript files, which may contain source code.
    if (
        suffix in (".json", ".jsonl")
        and start
        and (start[0] in '"-0123456789' or start.startswith(("true", "false", "null")))
    ):
        return "json"
    return "text"


def tabular_log(path, size, *, delimiter=None, encoding=None):
    """Use text columns for an ordinary export named like a log file."""
    if size > TEXT_BYTES or path.suffix.casefold() not in textreader.STRUCTURED_SUFFIXES:
        return False
    limit = 64 * 1024
    with path.open("rb") as stream:
        sample = stream.read(limit + 1)
    if classify(path, head=sample[:4096]) != "text":
        return False
    table = textreader.text_table(
        path,
        limit_bytes=limit,
        limit_lines=textreader.LAYOUT_LINES,
        delimiter=delimiter,
        encoding=encoding,
        source_bytes=sample,
    )
    return table.layout in {"delimited", "fixed-width"}


def _text(raw, encoding=None, *, partial=False):
    if encoding and encoding != "auto":
        decoder = codecs.getincrementaldecoder(encoding)(errors="strict")
        return decoder.decode(raw, final=not partial).removeprefix("\ufeff")
    declared = (
        textreader.bom_encoding(raw)
        or textreader.unicode_without_bom(raw)
        or textreader.xml_encoding(raw)
    )
    if declared:
        decoder = codecs.getincrementaldecoder(declared)(errors="strict")
        return decoder.decode(raw, final=not partial)
    try:
        return codecs.getincrementaldecoder("utf-8-sig")(errors="strict").decode(
            raw, final=not partial
        )
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="strict")


def _cell(value):
    if value is None:
        return ""
    if isinstance(value, (bytes, bytearray, memoryview)):
        return "hex:" + bytes(value).hex()
    return str(value)


def _path_key(key):
    # Keep ordinary dotted paths, but escape literal separators in field names.
    # Escaping the escape character first makes the mapping unambiguous.
    return re.sub(r"([\\.\[\]])", r"\\\1", key) if key else r"\e"


class _JSONNumber(str):
    """A JSON numeric token, kept exactly as written rather than rounded to float."""


def _json_decoder(warnings):
    def object_fields(pairs):
        fields = dict(pairs)
        if len(fields) != len(pairs):
            warning = (
                "Duplicate JSON object names: only the last value of each repeated name is shown."
            )
            if warning not in warnings:
                warnings.append(warning)
        return fields

    return json.JSONDecoder(
        parse_int=_JSONNumber, parse_float=_JSONNumber, object_pairs_hook=object_fields
    )


def _dump_json(value):
    # The ordinary JSON serializer would quote our numeric strings. Preserve the
    # token as a number inside serialized arrays too (including mixed structures).
    if isinstance(value, _JSONNumber):
        return str(value)
    if isinstance(value, list):
        return "[" + ", ".join(_dump_json(item) for item in value) + "]"
    if isinstance(value, dict):
        return (
            "{"
            + ", ".join(
                json.dumps(key, ensure_ascii=False) + ": " + _dump_json(item)
                for key, item in value.items()
            )
            + "}"
        )
    return json.dumps(value, ensure_ascii=False)


def _flatten(value, prefix=""):
    if isinstance(value, dict):
        if not value:
            # Empty objects are evidence too: do not emit a zero-field CSV
            # record (a physical empty line, which is ignored on import).
            yield prefix or "Value", "{}"
        for key, item in value.items():
            key = _path_key(str(key))
            yield from _flatten(item, f"{prefix}.{key}" if prefix else key)
    elif isinstance(value, list) and not (value and all(isinstance(item, dict) for item in value)):
        yield prefix or "Value", _dump_json(value)
    elif isinstance(value, list):
        for number, item in enumerate(value):
            yield from _flatten(item, f"{prefix}[{number}]")
    else:
        yield prefix, _cell(value)


def pe_fields(path, *, head=None, stream=None):
    """The few things a PE header says: enough to tell binaries apart without running anything."""
    try:
        with ExitStack() as files:
            if head is None:
                if stream is None:
                    stream = files.enter_context(Path(path).open("rb"))
                head = stream.read(4096)
            offset = struct.unpack_from("<I", head, 0x3C)[0]
            if offset > 1 << 20:
                return {}
            end = offset + 4 + 20 + 240
            if end <= len(head) or len(head) < 4096:
                header = head[offset:end]
            else:
                if stream is None:
                    stream = files.enter_context(Path(path).open("rb"))
                stream.seek(offset)
                header = stream.read(end - offset)
    except (OSError, struct.error):
        return {}
    if header[:4] != b"PE\x00\x00" or len(header) < 24:
        return {}
    machine, sections, stamp = struct.unpack_from("<HHI", header, 4)
    size_optional = struct.unpack_from("<H", header, 20)[0]
    fields = {
        "Machine": MACHINES.get(machine, hex(machine)),
        "Sections": str(sections),
        "Compiled (UTC)": (
            datetime.fromtimestamp(stamp, UTC).isoformat() if stamp not in (0, 0xFFFFFFFF) else ""
        ),
    }
    optional = header[24 : 24 + size_optional]
    if len(optional) >= 70:
        magic = struct.unpack_from("<H", optional, 0)[0]
        fields["Subsystem"] = SUBSYSTEMS.get(struct.unpack_from("<H", optional, 68)[0], "")
        directories = 96 if magic == 0x10B else 112
        if len(optional) >= directories + 5 * 8:
            security = struct.unpack_from("<II", optional, directories + 4 * 8)
            fields["Signed"] = "yes (Authenticode present)" if security[1] else "no"
    return fields


def _describe_inventory(path, observed, digest, kind, fields):
    row = {
        "Path": str(path),
        "Name": path.name,
        "Extension": path.suffix.casefold(),
        "Size": str(observed.st_size),
        "Modified (UTC)": stat_time(observed, "st_mtime"),
        "SHA-256": digest,
        "Type": {"pe": "PE executable or library", "binary": "binary"}.get(kind, kind),
    }
    row.update(fields)
    if not observed.st_size:
        row["Note"] = "empty file"
    return row


def inventory_sample(path, observed, data):
    """Keep only the fingerprint and PE fields of a fully read signature sample."""
    fields = pe_fields(path, head=data, stream=io.BytesIO(data)) if data.startswith(b"MZ") else {}
    kind = classify(path, head=data, pe_header=fields)
    if kind in ("pe", "binary"):
        return file_identity(observed), hashlib.sha256(data).hexdigest(), kind, fields
    return None


def inventory_row(path, *, check=lambda: None, sample=None):
    path = Path(path)
    if sample is not None:
        identity, digest, kind, fields = sample
        observed = path.lstat()
        if not stat.S_ISREG(observed.st_mode):
            raise OSError("The source is no longer a regular inventory file.")
        if file_identity(observed) == identity:
            return _describe_inventory(path, observed, digest, kind, fields)
    observed = path.stat()
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        block = stream.read(1 << 20)
        head = block[:4096]
        while block:
            check()
            digest.update(block)
            block = stream.read(1 << 20)
        # A PE signature may be beyond the prefix; reuse this verified byte
        # stream instead of reopening the evidence for each header inspection.
        fields = pe_fields(path, head=head, stream=stream) if head.startswith(b"MZ") else {}
    kind = classify(path, head=head, pe_header=fields)
    if file_identity(observed) != file_identity(path.stat()):
        raise OSError("The source changed while reading its inventory metadata.")
    return _describe_inventory(path, observed, digest.hexdigest(), kind, fields)


@contextmanager
def _new_csv(target):
    """Keep exclusively created output only when every record and the close succeeded."""
    path = Path(target)
    outgoing = path.open("x", encoding="utf-8", newline="")
    try:
        with outgoing:
            yield outgoing
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def _inventory_clocks(entry):
    """Keep local filesystem clocks separate from instants recorded with an offset."""
    clocks = {"Modified (UTC)": ""}
    for field in ("modified", "created", "accessed"):
        value = entry.get(field)
        if not value:
            continue
        if re.search(r"(?:Z|[+-]\d\d:\d\d)$", value):
            if not value.endswith(("Z", "+00:00")):
                value = canonical_time(value)
            clocks[f"{field.title()} (UTC)"] = (
                value.removesuffix("Z") + "+00:00" if value.endswith("Z") else value
            )
        else:
            clocks[f"{field.title()} (local)"] = value
    if local := entry.get("archive_modified_local"):
        clocks["Archive modified (local)"] = local
    return clocks


def _inventory_rows(paths, check, workers, samples):
    """Read/hash files concurrently with a bounded, deterministic result window."""

    def read(path):
        check()
        try:
            sample = samples.get(path) if samples else None
            if sample is None:
                return inventory_row(path, check=check)
            return inventory_row(path, check=check, sample=sample)
        except OSError as exc:
            return {"Path": str(path), "Name": Path(path).name, "Note": f"unreadable: {exc}"}

    if workers <= 1:
        for path in paths:
            yield path, read(path)
        return

    context = copy_context()
    paths = iter(paths)
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="fireblade-inventory") as pool:
        inflight = deque()

        def schedule():
            try:
                path = next(paths)
            except StopIteration:
                return
            inflight.append((path, pool.submit(context.copy().run, read, path)))

        for _ in range(workers * 2):
            schedule()
        try:
            while inflight:
                path, future = inflight[0]
                row = future.result()
                inflight.popleft()
                # Publish a completed fingerprint even if the stop arrived
                # while waiting on that file. A retry may not replace it.
                yield path, row
                check()
                schedule()
        except OperationCancelled:
            for _path, future in inflight:
                future.cancel()
            for path, future in inflight:
                if future.cancelled():
                    continue
                try:
                    row = future.result()
                except OperationCancelled:
                    continue
                yield path, row
            raise
        finally:
            for _path, future in inflight:
                future.cancel()


def write_inventory(
    paths,
    target,
    label=filesystem_display,
    check=lambda: None,
    *,
    archive_entries=None,
    evidence_entries=None,
    on_row=None,
    workers=1,
    samples=None,
):
    """One CSV for every file given: the inventory of what has no richer reader."""
    rows = 0
    entries = evidence_entries or {}
    if archive_entries:
        entries = {**entries, **archive_entries}
    optional = set()
    for entry in entries.values():
        optional.update(_inventory_clocks(entry))
    headers = [*INVENTORY_HEADER, *sorted(optional.difference(INVENTORY_HEADER))]
    with (
        _new_csv(target) as outgoing,
        closing(_inventory_rows(paths, check, workers, samples)) as incoming,
    ):
        writer = csv.writer(outgoing)
        writer.writerow(headers)
        for path, row in incoming:
            if path in entries:
                row.update(_inventory_clocks(entries[path]))
            if on_row:
                on_row(path, row)
            row["Path"] = label(path)
            for field in ("Name", "Extension"):
                if row.get(field):
                    row[field] = filesystem_display(row[field])
            # The diagnostic can contain the original OS pathname.
            if row.get("Note"):
                row["Note"] = row["Note"].encode("utf-8", "backslashreplace").decode("utf-8")
            writer.writerow([row.get(name, "") for name in headers])
            rows += 1
    return rows


def _write_rows(target, header, rows):
    count = 0
    with _new_csv(target) as outgoing:
        writer = csv.writer(outgoing)
        writer.writerow(header)
        for row in rows:
            writer.writerow(row)
            count += 1
    return count


def _incomplete_wal(path):
    """Detect missing header/frame bytes in an ordinary incomplete WAL copy.

    This is a structural check, not validation/recovery of every WAL checksum.
    SQLite decides which committed transactions it can actually read.
    """
    size = path.stat().st_size
    if size < 32:
        return True
    with path.open("rb") as stream:
        magic, _version, page_size = struct.unpack(">III", stream.read(12))
    if magic not in (0x377F0682, 0x377F0683) or not (
        512 <= page_size <= 65536 and page_size & (page_size - 1) == 0
    ):
        return True
    return (size - 32) % (24 + page_size) != 0


def companion_paths(source, suffixes):
    """Resolve adjacent companions, preserving distinct source names on case-sensitive media."""
    name = source.name.casefold()
    expected = {name + suffix.casefold(): suffix for suffix in suffixes}
    owners, candidates = set(), []
    for path in source.parent.iterdir():
        folded = path.name.casefold()
        if folded == name:
            owners.add(path.name)
        elif suffix := expected.get(folded):
            candidates.append((path, suffix))

    matched = {}
    for path, suffix in candidates:
        stem = path.name[: -len(suffix)]
        if len(owners) > 1:
            if stem not in owners:
                raise ValueError(f"Ambiguous companion owner: {path.name}")
            if stem != source.name:
                continue
        if suffix in matched:
            raise ValueError(f"Ambiguous companion filenames: {matched[suffix].name}, {path.name}")
        matched[suffix] = path
    return list(matched.values())


@contextmanager
def _sqlite_connection(source, output, warnings):
    """Read committed WAL data on a private copy without modifying the evidence."""
    wal = None
    for path in companion_paths(source, ("-wal", "-journal")):
        if path.name.casefold().endswith("-wal"):
            wal = path
        else:
            try:
                present = path.is_symlink() or not path.is_file() or bool(path.stat().st_size)
            except OSError:
                present = True
            if present:
                warnings.append(
                    "SQLite rollback journal companion not replayed; "
                    "the main database contents require verification."
                )
    with ExitStack() as resources:
        working = source
        immutable = True
        if wal and (wal.is_symlink() or not wal.is_file()):
            raise ValueError("SQLite WAL is not an accessible regular file; reader refused")
        if wal and wal.stat().st_size:
            directory = resources.enter_context(
                tempfile.TemporaryDirectory(prefix="sqlite-work-", dir=output)
            )
            working = Path(directory) / "database.sqlite"
            _copy_sqlite_file(source, working)
            working_wal = working.with_name(working.name + "-wal")
            _copy_sqlite_file(wal, working_wal)
            if _incomplete_wal(working_wal):
                warnings.append(
                    "SQLite WAL is incomplete or unrecognized; "
                    "only recoverable committed data will be read."
                )
            # immutable=1 disables WAL reading. The private writable directory lets
            # SQLite rebuild its WAL index while the database is opened read-only.
            immutable = False
        uri = working.resolve().as_uri() + "?mode=ro" + ("&immutable=1" if immutable else "")
        connection = sqlite3.connect(uri, uri=True)
        resources.callback(connection.close)
        yield connection


def _copy_sqlite_file(source, target):
    with source.open("rb") as incoming, target.open("xb") as outgoing:
        while block := incoming.read(1024 * 1024):
            _check_cancelled()
            outgoing.write(block)


def _check_cancelled():
    if job_cancelled():
        raise OperationCancelled()


def _sqlite_rows(cursor):
    for row in cursor:
        _check_cancelled()
        yield ["hex:" + value.hex() if type(value) is bytes else value for value in row]


def _json_text(source, compressed, encoding=None, source_bytes=None):
    """Bound the in-memory JSON reader before asking LZ4 to allocate an output buffer."""
    with io.BytesIO(source_bytes) if source_bytes is not None else source.open("rb") as stream:
        if compressed:
            import lz4.block

            header = stream.read(12)
            if len(header) != 12 or not header.startswith(MOZLZ4_MAGIC):
                raise ValueError("Invalid Firefox compressed JSON header.")
            declared = int.from_bytes(header[8:12], "little")
            if declared > JSON_BYTES:
                raise ValueError("Firefox JSON exceeds the in-memory reader limit.")
            # LZ4's maximum encoded block size includes overhead for incompressible data.
            compressed_limit = declared + declared // 255 + 16
            data = stream.read(compressed_limit + 1)
            if len(data) > compressed_limit:
                raise ValueError("Firefox JSON block exceeds its declared size limit.")
            raw = lz4.block.decompress(data, uncompressed_size=declared)
            if len(raw) != declared:
                raise ValueError("Firefox JSON length differs from its declared size.")
        else:
            raw = stream.read(JSON_BYTES + 1)
            if len(raw) > JSON_BYTES:
                raise ValueError("JSON exceeds the in-memory reader limit.")
    return _text(raw, encoding)


def _json_record(value):
    return dict(_flatten(value)) if isinstance(value, (dict, list)) else {"Value": _cell(value)}


def _jsonl_records(stream, decoder):
    encoding = codecs.lookup(stream.encoding).name
    # TextIO strips the file BOM. Count the bytes of this physical record,
    # without adding a fresh BOM when checking an unusually long line.
    encoding = {"utf-8-sig": "utf-8", "utf-16": "utf-16-le", "utf-32": "utf-32-le"}.get(
        encoding, encoding
    )
    line_number = 0
    while True:
        if job_cancelled():
            raise OperationCancelled()
        line = stream.readline(JSON_BYTES + 1)
        if not line:
            break
        if len(line) > JSON_BYTES or (
            len(line) > JSON_BYTES // 4 and len(line.encode(encoding)) > JSON_BYTES
        ):
            raise ValueError(f"JSON Lines record {line_number + 1} exceeds the reader limit.")
        if line_number == 0:
            line = line.removeprefix("\ufeff")
        line_number += 1
        if line.strip():
            yield _json_record(decoder.decode(line))


def _write_jsonl(source, target, encoding, warnings):
    """Scan once for ordered columns, then stream rows from the same open file."""
    observed = source.stat()
    identity = file_identity(observed)

    def rows(stream, decoder, columns):
        for record in _jsonl_records(stream, decoder):
            if not record.keys() <= columns.keys():
                raise ValueError("JSON Lines source changed while reading.")
            yield [record.get(key, "") for key in columns]
        if file_identity(source.stat()) != identity:
            raise ValueError("JSON Lines source changed while reading.")

    with source.open("rb") as incoming:
        head = incoming.read(4096)
    declared = (
        encoding
        if encoding and encoding != "auto"
        else (textreader.bom_encoding(head) or textreader.unicode_without_bom(head))
    )
    codecs_to_try = (declared,) if declared else ("utf-8-sig", "cp1252")
    for codec in codecs_to_try:
        columns = {}
        header_bytes = 0
        decoder = _json_decoder(warnings)
        with source.open(encoding=codec, newline="") as incoming:
            try:
                for record in _jsonl_records(incoming, decoder):
                    for key in record:
                        if key not in columns:
                            columns[key] = None
                            header_bytes += sys.getsizeof(key)
                            if (
                                observed.st_size > JSON_BYTES
                                and header_bytes + sys.getsizeof(columns) > JSON_BYTES
                            ):
                                raise ValueError("JSON Lines column names exceed the reader limit.")
            except UnicodeDecodeError:
                if codec == codecs_to_try[-1]:
                    raise
                # The regular JSON reader uses a single encoding for the
                # entire file, even if a legacy byte occurs near the end.
                warnings.clear()
                continue
            except json.JSONDecodeError:
                # A bounded, pretty-printed JSON document may have a .jsonl
                # name. Only its first nonblank line can be incomplete.
                if not columns and observed.st_size <= JSON_BYTES:
                    return None
                raise
            incoming.seek(0)

            return _write_rows(target, list(columns) or ["Value"], rows(incoming, decoder, columns))


def parse(
    source,
    output,
    progress=lambda _: None,
    kind=None,
    *,
    delimiter=None,
    encoding=None,
    source_bytes=None,
):
    """Read one file as what it is. Returns {"outputs": [{"csv", "rows", "table"}], "warnings"}."""
    source, output = Path(source), Path(output)
    kind = kind or classify(source)
    outputs, warnings = [], []
    name = source.name

    if kind == "sqlite":
        with _sqlite_connection(source, output, warnings) as connection:
            connection.text_factory = lambda raw: raw.decode("utf-8", errors="replace")
            tables = [
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
                )
            ]
            for number, table in enumerate(tables):
                progress(f"{name} : {table}")
                _check_cancelled()
                try:
                    cursor = connection.execute(
                        f'SELECT * FROM "{table.replace(chr(34), chr(34) * 2)}"'
                    )
                    header = [item[0] for item in cursor.description]
                    # The original identifier remains the table label. Only a portable
                    # component may be used for a file in the case workspace.
                    label = re.sub(r"[^a-zA-Z0-9_. -]", "_", table)[:100]
                    target = output / f"{number:03d}-{label}.csv"
                    # sqlite3 returns strings, numbers, None and bytes. The CSV
                    # writer already serializes the first three as _cell does.
                    # Convert BLOBs explicitly so their bytes remain reversible.
                    count = _write_rows(target, header, _sqlite_rows(cursor))
                except sqlite3.Error as exc:
                    warnings.append(f"{table}: {exc}")
                    continue
                if count:
                    outputs.append(dict(csv=str(target), rows=count, table=table))
    elif kind in ("mozlz4", "json"):
        target = output / "records.csv"
        if kind == "json" and source.suffix.casefold() == ".jsonl":
            count = _write_jsonl(source, target, encoding, warnings)
            if count is not None:
                return dict(
                    outputs=[dict(csv=str(target), rows=count, table=name)],
                    warnings=warnings,
                    kind=kind,
                )
        text = _json_text(source, kind == "mozlz4", encoding, source_bytes)
        decoder = _json_decoder(warnings)
        try:
            documents = [decoder.decode(text)]
        except ValueError:
            # splitlines() also splits U+2028, NEL and paragraph separators,
            # which are valid characters inside a JSON string. JSONL boundaries
            # are physical newline records, not Unicode presentation breaks.
            with io.StringIO(text, newline=None) as lines:
                documents = [decoder.decode(line) for line in lines if line.strip()]
        records = (
            documents[0]
            if len(documents) == 1
            and isinstance(documents[0], list)
            and all(isinstance(i, dict) for i in documents[0])
            # One physical JSONL line is one record, even when its value is
            # an empty array. Keep accepting a pretty-printed JSON document.
            and (source.suffix.casefold() != ".jsonl" or re.search(r"[\r\n]", text.strip()))
            else documents
        )
        flat = [_json_record(record) for record in records]
        header = list(dict.fromkeys(key for record in flat for key in record))
        count = _write_rows(
            target,
            header or ["Value"],
            ([record.get(key, "") for key in header] for record in flat),
        )
        outputs.append(dict(csv=str(target), rows=count, table=name))
    elif kind == "text":
        table = textreader.text_table(
            source,
            headers=textreader.HOST_HEADERS,
            limit_bytes=TEXT_BYTES,
            delimiter=delimiter,
            encoding=encoding,
            force_encoding=bool(encoding and encoding != "auto"),
            source_bytes=source_bytes,
            compact_plain=source.suffix.casefold() not in textreader.STRUCTURED_SUFFIXES,
            structured_first=True,
        )
        target = output / "lines.csv"
        count = _write_rows(target, table.headers, table.rows)
        if table.truncated:
            warnings.append(f"Text read in part: {count} lines within the {TEXT_BYTES}-byte limit.")
        if table.unmapped:
            warnings.append(
                f"{table.unmapped} record(s) did not fit the detected columns. Their original text is available."
            )
        outputs.append(dict(csv=str(target), rows=count, table=name))
    else:
        target = output / "inventory.csv"

        def inventory_warning(path, row):
            if not row.get("SHA-256"):
                warnings.append(row.get("Note") or f"Unreadable inventory file: {path}")

        count = write_inventory([source], target, on_row=inventory_warning)
        outputs.append(dict(csv=str(target), rows=count, table=name))
    return dict(outputs=outputs, warnings=warnings, kind=kind)
