"""Bound CSV ingestion queries without splitting quoted or multiline records."""

import csv
import glob
import hashlib
import os
import string
import tempfile
import unicodedata
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

CHUNK_BYTES = 16 * 1024 * 1024


def file_identity(stat):
    """Stable identity/contents metadata; reading may itself change access time."""
    return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)


@dataclass(frozen=True)
class CsvFingerprint:
    source: Path
    delimiter: str | None
    sha256: str
    needs_validation: bool
    identity: tuple

    def matches(self, source, delimiter, stat):
        return (
            self.source == source
            and self.delimiter == delimiter
            and self.identity == file_identity(stat)
        )


def inspect_source(source, delimiter, check_cancelled):
    """Fingerprint a source and flag strict CSV validation in the same read."""
    source = Path(source).resolve()
    before = file_identity(source.stat())
    separators = (delimiter,) if delimiter else (",", ";", "\t", "|")
    field_ends = tuple(value.encode() for value in separators)
    record_ends = tuple(value + end for value in field_ends for end in (b"\r", b"\n"))
    # A multibyte separator can straddle raw buffer boundaries.
    needs_validation = any(len(value) > 1 for value in field_ends)
    digest = hashlib.sha256()
    with source.open("rb") as stream:
        while chunk := stream.read(4 * 1024 * 1024):
            check_cancelled()
            digest.update(chunk)
            if not needs_validation:
                needs_validation = (
                    b'"' in chunk
                    or chunk.endswith(field_ends)
                    or any(marker in chunk for marker in record_ends)
                )
    if before != file_identity(source.stat()):
        raise ValueError("Le fichier source a changé pendant le calcul SHA-256")
    return CsvFingerprint(source, delimiter, digest.hexdigest(), needs_validation, before)


@contextmanager
def native_scan_path(path):
    """Give DuckDB a literal local file even if its glob syntax also matches siblings."""
    name = str(path)
    escaped = glob.escape(name)
    if os.name != "posix" or "\\" not in name or name == escaped:
        yield escaped
        return
    # In a glob, DuckDB treats a POSIX basename's backslash as a directory
    # separator. Escaping brackets alone could then select a different file.
    # A private symlink supplies an unambiguous name without copying the data.
    scratch = tempfile.gettempdir()
    if "\\" in scratch and glob.escape(scratch) != scratch:
        scratch = "/tmp"
    with tempfile.TemporaryDirectory(prefix=".fireblade-scan-", dir=scratch) as temporary:
        alias = Path(temporary) / "input"
        alias.symlink_to(Path(path).absolute())
        yield glob.escape(str(alias))


def fallback_headers(row):
    """Match the native CSV reader's labels when its schema sample cannot fit."""
    ascii_lower = str.maketrans(string.ascii_uppercase, string.ascii_lowercase)
    digits = len(str(len(row) - 1))
    seen = {}
    labels = []
    for index, value in enumerate(row):
        if value.strip(string.whitespace):
            # The native sniffer trims Unicode space separators, preserving
            # literal tabs and line breaks around nonempty names.
            spaces = "".join({char for char in value if unicodedata.category(char) == "Zs"})
            name = value.strip(spaces)
        else:
            name = f"column{index:0{digits}d}"
        key = name.translate(ascii_lower)
        while key in seen:
            seen[key] += 1
            name = f"{name}_{seen[key]}"
            key = name.translate(ascii_lower)
        seen[key] = 0
        labels.append(name)
    return labels


def multiline_header(path, delimiter, skiprows):
    """Return a parsed header when a quoted field spans physical lines."""
    matches = []
    with path.open(encoding="utf-8-sig", newline="") as stream:
        for _ in range(skiprows):
            stream.readline()
        start = stream.tell()
        if stream.readline().count('"') % 2 == 0:
            return None
        for separator in ((delimiter,) if delimiter else (",", ";", "\t", "|")):
            stream.seek(start)
            reader = csv.reader(stream, delimiter=separator, strict=True)
            try:
                header = next(reader, [])
            except csv.Error:
                continue
            if reader.line_num > 1:
                matches.append((separator, header))
    if matches:
        return max(matches, key=lambda match: len(match[1]))
    return None


def leading_blank_records(source, check_cancelled):
    """Count empty physical records before the header in the normalized UTF-8 input.

    Never treat whitespace or a quoted empty field as an unquoted empty record.
    DuckDB's header sniffer can otherwise recognize the header but return it as
    the first data row; this also distinguishes a BOM-only input from a header.
    """
    count = 0
    with Path(source).open(encoding="utf-8-sig", newline="") as stream:
        while True:
            prefix = stream.readline(3)
            if prefix not in ("\r", "\n", "\r\n"):
                break
            count += 1
            if count % 1024 == 0:
                check_cancelled()
        if prefix.strip():
            return count
        # An entirely whitespace-only file has no header. Check without keeping
        # a possibly long line in memory; the usual nonempty header returns above.
        while block := stream.read(1024 * 1024):
            check_cancelled()
            if block.strip():
                return count
    raise ValueError("Fichier vide : aucune donnée à importer")


def transaction_limit(memory_mb):
    """Checkpoint multi-gigabyte imports before uncommitted strings dominate RAM."""
    budget = int(memory_mb or 1024)
    # Constrained profiles favour a bounded transaction; the normal import path
    # keeps its throughput when the analyst has not selected a small budget.
    multiplier = 2 if budget <= 512 else 8
    return max(2 * 1024**3, multiplier * budget * 1024 * 1024)


class _Utf8Writer:
    def __init__(self, output):
        self.output, self.bytes_written = output, 0

    def write(self, value):
        data = value.encode("utf-8")
        self.output.write(data)
        self.bytes_written += len(data)
        return len(value)


def csv_chunks(source, headers, delimiter, directory, byte_limit, check_cancelled):
    # Native read_csv -> CREATE TABLE can retain a query's string arena even
    # after table pages spill. A fresh native query for each bounded file frees
    # that arena; all queries still belong to the caller's single transaction.
    csv.field_size_limit(max(csv.field_size_limit(), 16 * 1024 * 1024))
    with tempfile.TemporaryDirectory(prefix=".fireblade-import-", dir=directory) as temporary:
        chunk = Path(temporary) / "records.csv"
        with Path(source).open(encoding="utf-8-sig", newline="") as incoming:
            reader = csv.reader(
                incoming, delimiter=delimiter, quotechar='"', doublequote=True, strict=True
            )
            next(
                (record for record in reader if record), None
            )  # Native-normalized headers supplied separately.
            done = False
            while not done:
                check_cancelled()
                count = 0
                with chunk.open("wb") as outgoing:
                    sink = _Utf8Writer(outgoing)
                    writer = csv.writer(sink)
                    writer.writerow(headers)
                    for record in reader:
                        if not record:
                            continue
                        if len(record) != len(headers):
                            raise ValueError(
                                f"CSV incohérent à la ligne physique {reader.line_num} : "
                                f"{len(record)} colonnes au lieu de {len(headers)}"
                            )
                        writer.writerow(record)
                        count += 1
                        if count % 256 == 0:
                            check_cancelled()
                        # Byte counting avoids flushing/seeking for every row,
                        # and a wide row cannot overshoot by another 255 rows.
                        if sink.bytes_written >= byte_limit:
                            break
                    else:
                        done = True
                if count:
                    yield chunk, count
