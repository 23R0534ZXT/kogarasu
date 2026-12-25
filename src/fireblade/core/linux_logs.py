"""Offline Linux log reader; streaming input, explicit provenance and dispositions.

Never executes collected files. Unknown text remains raw; unsupported binaries
and malformed/truncated records are reported. Timestamps retain source semantics.
"""

import bz2
import csv
import errno
import gzip
import io
import ipaddress
import json
import lzma
import math
import os
import re
import stat
import struct
import tarfile
import tempfile
import zipfile
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from pathlib import Path, PurePosixPath

from fireblade.core import external_archives
from fireblade.core.catscale import CheckedTarInfo, check_cancel, check_tar_end, safe_member
from fireblade.core.encodings import filesystem_display
from fireblade.core.errors import OperationCancelled
from fireblade.core.protected_zip import archive_error_status

HEADERS = [
    "Format",
    "Lecture",
    "Horodatage",
    "Hôte",
    "Processus",
    "PID",
    "PPID",
    "Horodatage UTC",
    "Clé de corrélation",
    "Commande",
    "Dossier",
    "Utilisateur cible",
    "Adresse source",
    "Adresse destination",
    "Port source",
    "Port destination",
    "Port distant",
    "Protocole",
    "Utilisateur",
    "UID",
    "Adresse distante",
    "Adresse locale",
    "Agent",
    "Méthode",
    "Chemin",
    "Statut",
    "Octets",
    "Événement",
    "Détail",
    "Champs",
    "Source",
    "Ligne",
    "Fin de ligne",
    "Offset",
    "Texte brut",
]
MAX_LINE = 8 * 1024 * 1024
MAX_OBJECT = 64 * 1024 * 1024
MAX_EXPANDED = 1024**4  # Per input, including archive traversal (1 TiB).
MAX_MEMBERS = 100000
MAX_DEPTH = 8
COMPRESSIONS = (".gz", ".bz2", ".xz", ".lzma", ".zst", ".zstd", ".lz4")
KNOWN = re.compile(
    r"^(?:syslog|messages|secure|auth\.log|kern\.log|daemon\.log|"
    r"user\.log|mail\.(?:log|info|warn|err)|cron|boot\.log|dmesg|"
    r"audit\.log|access\.log|error\.log|dpkg\.log|alternatives\.log|"
    r"fail2ban\.log|ufw\.log|wtmp|btmp|utmp|lastlog|pacct|acct)(?:[.-].*)?$"
)


class ReadBudgetExceeded(ValueError):
    """Global traversal stopped; already emitted records remain usable."""


def raw_warning(count):
    return f"{count} ligne(s) non structurée(s), conservée(s) en texte brut"


def plain_name(path):
    name = PurePosixPath(str(path).replace("\\", "/")).name.casefold()
    while name.endswith(COMPRESSIONS):
        name = name.rsplit(".", 1)[0]
    return name


def recognized(path, magic=b""):
    parts = str(path).replace("\\", "/").casefold().split("/")
    in_var_log = any(parts[i : i + 2] == ["var", "log"] for i in range(len(parts) - 1))
    name = plain_name(path)
    return bool(
        in_var_log
        or "log" in parts[:-1]
        or KNOWN.fullmatch(name)
        or re.fullmatch(r"(?:var[-_]log|linux[-_]logs).*\.(?:tar|tgz|tbz|tbz2|txz|tzst|zip)", name)
        or re.search(r"\.log(?:[.-].*)?$", name)
        or name.endswith((".journal", ".journal~"))
        or magic.startswith(b"LPKSHHRH")
    )


def display(value):
    return value.decode("utf-8", "backslashreplace") if isinstance(value, bytes) else str(value)


def encoded(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


class _JSONNumber(str):
    """Keep the original numeric token, including trailing zeros/exponents."""


def _encode_json_lexemes(value):
    if isinstance(value, _JSONNumber):
        return str(value)
    if isinstance(value, list):
        return "[" + ",".join(_encode_json_lexemes(item) for item in value) + "]"
    if isinstance(value, dict):
        return (
            "{"
            + ",".join(
                encoded(key) + ":" + _encode_json_lexemes(item) for key, item in value.items()
            )
            + "}"
        )
    return encoded(value)


MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _syslog_shape(text):
    """True when a syslog line can start here: a month name or an ISO date, after any <pri>."""
    head = text[text.index(">") + 1 :] if text.startswith("<") and ">" in text[:6] else text
    return head[:3] in MONTHS or (head[4:5] == "-" and head[7:8] == "-")


@lru_cache(maxsize=1024)
def _package_log(path):
    return bool(re.fullmatch(r"(?:dpkg|alternatives)\.log(?:[.-].*)?", plain_name(path)))


def text_fields(text, path=""):
    """Decode one physical line without guessing a year, timezone or custom schema."""
    stripped = text.strip()
    if not stripped:
        return {}
    if stripped.startswith("{"):
        try:
            obj = json.loads(stripped, parse_int=_JSONNumber, parse_float=_JSONNumber)
        except (ValueError, RecursionError):
            pass
        else:
            if isinstance(obj, dict):
                fields = {"Format": "JSON Lines", "Champs": _encode_json_lexemes(obj)}
                for keys, target in [
                    (("timestamp", "@timestamp", "time", "ts"), "Horodatage"),
                    (("hostname", "host", "_HOSTNAME"), "Hôte"),
                    (("message", "msg", "MESSAGE"), "Détail"),
                    (("pid", "_PID"), "PID"),
                    (("SYSLOG_IDENTIFIER", "_COMM"), "Processus"),
                    (("_UID",), "UID"),
                ]:
                    for key in keys:
                        if key in obj:
                            if target == "Horodatage" and obj[key] is None:
                                continue
                            fields[target] = (
                                _encode_json_lexemes(obj[key])
                                if isinstance(obj[key], (dict, list))
                                else str(obj[key])
                            )
                            break
                if not fields.get("Horodatage"):
                    # journalctl's JSON mode writes an explicit UNIX clock
                    # in microseconds, not a date string or epoch seconds.
                    realtime = str(obj.get("__REALTIME_TIMESTAMP", ""))
                    if realtime.isascii() and realtime.isdigit():
                        try:
                            micros = int(realtime)
                            fields["Horodatage"] = timestamp(micros // 1000000, micros % 1000000)
                        except ValueError:
                            pass
                return fields
    if stripped.startswith("CEF:"):
        from fireblade.core.linux_log_formats import cef_fields

        return cef_fields(stripped)
    audit = (
        re.match(r"(?:node=(\S+)\s+)?type=(\S+)\s+msg=audit\(([^:]+):(\d+)\):\s*(.*)", stripped)
        if "msg=audit(" in stripped
        else None
    )
    if audit:
        fields = {
            "Format": "Linux audit",
            "Hôte": audit[1] or "",
            "Horodatage": audit[3],
            "Événement": audit[4],
            "Détail": audit[5],
        }
        pairs = dict(re.findall(r'\b([\w]+)=("[^"\n]*"|\S+)', stripped))
        fields["Champs"] = encoded(pairs)
        for key, target in [
            ("pid", "PID"),
            ("ppid", "PPID"),
            ("uid", "UID"),
            ("auid", "Utilisateur"),
            ("exe", "Chemin"),
            ("addr", "Adresse distante"),
        ]:
            if key in pairs:
                fields[target] = pairs[key].strip('"')
        # Each audit record keeps its event serial; no adjacency-based merging.
        return fields
    rfc5424 = (
        re.match(r"^<(\d{1,3})>([1-9]\d*) (\S+) (\S+) (\S+) (\S+) (\S+) (.*)$", stripped)
        if stripped.startswith("<")
        else None
    )
    if rfc5424:
        from fireblade.core.linux_log_formats import rfc5424_body

        body = rfc5424_body(rfc5424[8])
        if body is None or int(rfc5424[1]) > 191:
            return {}
        structured_data, message = body
        return {
            "Format": "Syslog RFC5424",
            "Horodatage": rfc5424[3],
            "Hôte": rfc5424[4],
            "Processus": rfc5424[5],
            "PID": rfc5424[6],
            "Événement": rfc5424[7],
            "Détail": message,
            "Champs": encoded(
                {"priority": rfc5424[1], "version": rfc5424[2], "structured_data": structured_data}
            ),
        }
    # A dpkg/alternatives log begins with a local date followed by its action
    # and package name, e.g. "upgrade tzdata:all". The colon in a package
    # architecture would otherwise be mistaken for a syslog process delimiter.
    if _syslog_shape(stripped) and not _package_log(path):
        syslog = re.match(
            r"^(?:<\d{1,3}>)?(\w{3}\s+\d{1,2}\s+\d\d:\d\d:\d\d|"
            r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d\S*)\s+(\S+)\s+"
            r"([^\s:\[]+)(?:\[(\d+)\])?:\s?(.*)$",
            stripped,
        )
    else:
        syslog = None
    if syslog:
        return {
            "Format": "Syslog",
            "Horodatage": syslog[1],
            "Hôte": syslog[2],
            "Processus": syslog[3],
            "PID": syslog[4] or "",
            "Détail": syslog[5],
        }
    web = (
        re.match(r'^(\S+) (\S+) (\S+) \[([^\]]+)\] "([^"\n]*)" (\d{3}|-) (\d+|-)(.*)$', stripped)
        if '] "' in stripped
        else None
    )
    if web:
        request = web[5].split(" ", 2)
        return {
            "Format": "HTTP access",
            "Horodatage": web[4],
            "Adresse distante": web[1],
            "Utilisateur": web[3],
            "Méthode": request[0],
            "Chemin": request[1] if len(request) > 1 else "",
            "Statut": web[6],
            "Octets": web[7],
            "Détail": web[8],
        }
    if stripped.startswith("["):
        # util-linux utmpdump prints eight bracketed fields: type, PID, ID,
        # user, line, host, address, ISO time. The type is not seconds since boot.
        dump = re.fullmatch(
            r"\[(-?\d{1,5})\] +\[(-?\d{1,10})\]" + r" +\[([^\]\r\n]*)\]" * 6,
            stripped,
        )
        if dump:
            parts = dump.groups()
            stamp = parts[7]
            valid = (
                0 <= int(parts[0]) <= 9
                and -(2**31) <= int(parts[1]) < 2**31
                and re.fullmatch(
                    r"\d{4}-\d{2}-\d{2}T(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d"
                    r"(?:[.,]\d{1,9})?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)",
                    stamp,
                )
            )
            if valid:
                try:
                    datetime.fromisoformat(stamp)
                    ipaddress.ip_address(parts[6].strip())
                except ValueError:
                    valid = False
            if valid:
                return {
                    "Format": "utmpdump",
                    "Événement": parts[0],
                    "PID": parts[1],
                    "Utilisateur": parts[3].rstrip(),
                    "Chemin": parts[4].rstrip(),
                    "Hôte": parts[5].rstrip(),
                    "Adresse distante": parts[6].strip(),
                    "Horodatage": stamp,
                    "Champs": encoded(
                        dict(
                            zip(
                                (
                                    "ut_type",
                                    "ut_pid",
                                    "ut_id",
                                    "ut_user",
                                    "ut_line",
                                    "ut_host",
                                    "ut_addr_v6",
                                    "ut_tv",
                                ),
                                parts,
                                strict=True,
                            )
                        )
                    ),
                }
        name = plain_name(path)
        if (
            re.match(r"\[-?\d+\](?: +\[[^\]\r\n]*\]){7}", stripped)
            or name in ("utmpdump", "utmpdump.txt", "last-utmpdump.txt")
            or name.endswith("-last-utmpdump.txt")
        ):
            return {}  # A malformed report remains raw, including its original clock text.
    kernel = (
        re.match(r"^\[\s*(\d+(?:\.\d+)?)\]\s*(.*)", stripped) if stripped.startswith("[") else None
    )
    if kernel:
        return {"Format": "Kernel monotonic", "Horodatage": kernel[1], "Détail": kernel[2]}
    dated = (
        re.match(
            r"^(\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d(?:[.,]\d+)?(?:Z|[+-]\d\d:?\d\d)?)\s+(.*)",
            stripped,
        )
        if stripped[4:5] == "-" and stripped[7:8] == "-"
        else None
    )
    if dated:
        return {"Format": "Application timestamp", "Horodatage": dated[1], "Détail": dated[2]}
    nginx = (
        re.match(r"^(\d{4}/\d\d/\d\d \d\d:\d\d:\d\d) \[([^\]]+)\] (\d+)#\d+: (.*)", stripped)
        if stripped[4:5] == "/" and stripped[7:8] == "/"
        else None
    )
    if nginx:
        return {
            "Format": "Nginx error",
            "Horodatage": nginx[1],
            "Statut": nginx[2],
            "PID": nginx[3],
            "Détail": nginx[4],
        }
    apache = (
        re.match(r"^\[([^\]]+)\]\s+\[([^\]]+)\](.*)", stripped)
        if stripped.startswith("[")
        else None
    )
    if apache and re.search(r"\d\d:\d\d:\d\d", apache[1]):
        return {
            "Format": "Apache error",
            "Horodatage": apache[1],
            "Statut": apache[2],
            "Détail": apache[3],
        }
    return {}


class TextLogDecoder:
    """One text log's declaration state, shared by standalone and CatScale readers."""

    def __init__(self, path):
        self.path = path
        self.columns = None
        self.separator = None
        self.table_format = ""

    def decode(self, text):
        declaration_text = False
        fields = text_fields(text, self.path)
        if text.startswith("#separator "):
            token = text[len("#separator ") :]
            match = re.fullmatch(r"\\x([0-9a-fA-F]{2})", token)
            self.separator = chr(int(match[1], 16)) if match else token
            if len(self.separator) != 1:
                raise ValueError("Séparateur Zeek non reconnu")
            self.table_format = "Zeek TSV"
            self.columns = None
        elif text.startswith("#fields") and self.separator:
            self.columns = text.split(self.separator)[1:]
        elif text.startswith("#Fields: "):
            self.columns = text[len("#Fields: ") :].split()
            self.separator = None
            self.table_format = "W3C extended"
        elif text.startswith(("#Software:", "#Version:", "#Date:", "#Remark:")):
            # IIS writes four comment lines before #Fields; they describe the log, they
            # are not events. Kept as declarations so the raw count stays the data's.
            self.table_format = "W3C extended"
            declaration_text = True
        elif self.columns and not text.startswith("#"):
            values = text.split(self.separator)
            # After a declaration this record belongs to that schema; a
            # short W3C row isn't a different application timestamp format.
            fields = {}
            if len(values) == len(self.columns):
                obj = dict(zip(self.columns, values))
                fields = {"Format": self.table_format, "Champs": encoded(obj)}
                if self.table_format == "Zeek TSV":
                    fields.update(
                        Horodatage=obj.get("ts", ""),
                        **{
                            "Adresse distante": obj.get("id.orig_h", ""),
                            "Adresse source": obj.get("id.orig_h", ""),
                            "Adresse destination": obj.get("id.resp_h", ""),
                            "Port source": obj.get("id.orig_p", ""),
                            "Port destination": obj.get("id.resp_p", ""),
                            "Protocole": obj.get("proto", ""),
                        },
                    )
                else:
                    fields.update(
                        Horodatage=" ".join(obj.get(k, "") for k in ("date", "time")).strip(),
                        **{
                            "Adresse distante": obj.get("c-ip", ""),
                            "Adresse locale": obj.get("s-ip", ""),
                            "Adresse source": obj.get("c-ip", ""),
                            "Adresse destination": obj.get("s-ip", ""),
                            "Port destination": obj.get("s-port", ""),
                            "Méthode": obj.get("cs-method", ""),
                            "Chemin": obj.get("cs-uri-stem", ""),
                            "Statut": obj.get("sc-status", ""),
                            "Utilisateur": obj.get("cs-username", ""),
                            "Agent": obj.get("cs(User-Agent)", ""),
                            "Octets": obj.get("sc-bytes", "") or obj.get("cs-bytes", ""),
                        },
                    )
        declaration = bool(declaration_text) or (
            not fields and bool(self.table_format) and text.startswith("#")
        )
        if declaration:
            # '#separator', '#fields', '#Software': a declaration of the format, not a
            # record. Counting it as a raw line inflated the raw count of every Zeek
            # and W3C file by its header, and showed declarations among the data rows.
            fields = {"Format": self.table_format}
        if "\0" in text:
            fields = {}  # Later binary data is visibly raw, never structured text.
        return fields, bool(declaration and fields)


def timestamp(seconds, micros=0):
    try:
        return (
            datetime(1970, 1, 1, tzinfo=UTC) + timedelta(seconds=seconds, microseconds=micros)
        ).isoformat()
    except (OverflowError, ValueError):
        raise ValueError("Horodatage binaire hors plage") from None


def binary_rows(stream, path, *, start_offset=0):
    """Linux glibc little-endian utmp (384 B), lastlog (292 B); never guess ABI."""
    name = plain_name(path)
    lastlog = bool(re.fullmatch(r"lastlog(?:[.-].*)?", name))
    size = 292 if lastlog else 384
    if start_offset < 0 or start_offset % size:
        raise ValueError("Unaligned Linux accounting record offset")
    ordinal = start_offset // size

    def chunks():
        nonlocal ordinal
        while True:
            check_cancel()
            block = stream.read(size * 2048)
            if not block:
                return
            complete = len(block) // size * size
            if complete == len(block) and not any(block):
                ordinal += len(block) // size
                continue
            for index in range(0, complete, size):
                raw = block[index : index + size]
                offset = ordinal * size
                ordinal += 1
                if any(raw):
                    yield offset, ordinal, raw
            if complete != len(block):
                raise ValueError(
                    f"Enregistrement Linux tronqué à {ordinal * size} ; ABI attendu : glibc LE {size} octets"
                )

    for offset, ordinal, raw in chunks():
        check_cancel()
        if lastlog:
            (seconds,) = struct.unpack_from("<i", raw)
            line, host = raw[4:36], raw[36:292]
            fields = {
                "Format": "lastlog glibc LE",
                "UID": str(ordinal - 1),
                "Horodatage": timestamp(seconds),
                "Chemin": display(line.split(b"\0")[0]),
                "Hôte": display(host.split(b"\0")[0]),
            }
        else:
            (typ,) = struct.unpack_from("<h", raw)
            (pid,) = struct.unpack_from("<i", raw, 4)
            seconds, micros = struct.unpack_from("<ii", raw, 340)
            if not 0 <= typ <= 9 or not 0 <= micros < 1000000:
                raise ValueError(f"ABI utmp inconnu ou fichier corrompu à {offset}")
            address = raw[348:364]
            remote = (
                str(ipaddress.ip_address(address[:4] if not any(address[4:]) else address))
                if any(address)
                else ""
            )
            fields = {
                "Adresse distante": remote,
                "Champs": encoded(
                    {
                        "ut_id": display(raw[40:44].split(b"\0")[0]),
                        "session": struct.unpack_from("<i", raw, 336)[0],
                        "exit": list(struct.unpack_from("<hh", raw, 332)),
                    }
                ),
                "Format": "utmp glibc LE",
                "Événement": str(typ),
                "PID": str(pid),
                "Horodatage": timestamp(seconds, micros),
                "Utilisateur": display(raw[44:76].split(b"\0")[0]),
                "Hôte": display(raw[76:332].split(b"\0")[0]),
                "Chemin": display(raw[8:40].split(b"\0")[0]),
            }
        yield dict(fields, Offset=str(offset), Lecture="Structured", **{"Texte brut": raw.hex()})


def sparse_lastlog_file_rows(stream, path, consume):
    """Use filesystem data extents for an extracted sparse glibc lastlog.

    Return None when the filesystem cannot expose holes; the caller then
    uses its ordinary sequential reader and read budget. Extents are aligned
    to the accounting ABI, so a record crossing a filesystem block boundary
    is reconstructed in full, with its original UID and byte offset.
    """
    if not hasattr(os, "SEEK_DATA") or not hasattr(os, "SEEK_HOLE"):
        return None
    width = 292
    try:
        fd = stream.fileno()
        info = os.fstat(fd)
        allocated = info.st_blocks * 512
        if (
            not stat.S_ISREG(info.st_mode)
            or not info.st_size
            or info.st_size % width
            or allocated >= info.st_size
        ):
            return None
        # The stream may be buffered. Save and restore the *underlying*
        # descriptor's position, so probing does not invalidate read-ahead.
        saved = os.lseek(fd, 0, os.SEEK_CUR)
    except (AttributeError, OSError):
        return None
    intervals = []
    cursor = 0
    try:
        while cursor < info.st_size:
            check_cancel()
            try:
                start = os.lseek(fd, cursor, os.SEEK_DATA)
            except OSError as exc:
                if exc.errno == errno.ENXIO:
                    break  # no stored data remains
                raise
            end = os.lseek(fd, start, os.SEEK_HOLE)
            if start < cursor or end <= start or end > info.st_size:
                return None
            first = start // width * width
            last = min(info.st_size, (end + width - 1) // width * width)
            if intervals and intervals[-1][1] >= first:
                intervals[-1] = (intervals[-1][0], last)
            else:
                intervals.append((first, last))
                if len(intervals) > MAX_MEMBERS:
                    raise ValueError("Too many sparse lastlog record extents")
            cursor = end
    except OSError:
        return None
    finally:
        os.lseek(fd, saved, os.SEEK_SET)

    class Extent:
        def __init__(self, first, last):
            stream.seek(first)
            self.remaining = last - first

        def read(self, size):
            check_cancel()
            value = stream.read(min(size, self.remaining))
            consume(len(value))
            self.remaining -= len(value)
            if not value and self.remaining:
                raise ValueError("Truncated sparse lastlog extent")
            return value

    def records():
        for start, end in intervals:
            yield from binary_rows(Extent(start, end), path, start_offset=start)

    return records(), dict(size=info.st_size, stored_size=allocated)


def accounting_rows(stream):
    """Linux acct_v3: the record version explicitly encodes its byte order."""
    offset = 0
    while True:
        check_cancel()
        raw = stream.read(64)
        if not raw:
            return
        if len(raw) != 64 or raw[1] & 0x7F != 3:
            raise ValueError(f"Comptabilité Linux acct_v3 invalide/tronquée à {offset}")
        endian = ">" if raw[1] & 0x80 else "<"
        tty, exit_code, uid, gid, pid, ppid, seconds, elapsed = struct.unpack_from(
            endian + "H6If", raw, 2
        )
        if not math.isfinite(elapsed) or elapsed < 0:
            raise ValueError(f"Durée acct_v3 invalide à {offset}")
        counters = struct.unpack_from(endian + "8H", raw, 32)
        counters = [(value & 8191) << (3 * (value >> 13)) for value in counters]
        command = display(raw[48:64].split(b"\0")[0])
        yield {
            "Format": "Linux acct_v3",
            "Lecture": "Structured",
            "Offset": str(offset),
            "Horodatage": timestamp(seconds),
            "PID": str(pid),
            "PPID": str(ppid),
            "UID": str(uid),
            "Commande": command,
            "Statut": str(exit_code),
            "Champs": encoded(
                dict(
                    gid=gid,
                    tty=tty,
                    flags=raw[0],
                    exit_code=exit_code,
                    elapsed_seconds=elapsed,
                    counters=counters,
                )
            ),
            "Texte brut": raw.hex(),
        }
        offset += 64


def journal_rows(stream):
    """Read systemd journal objects directly (standard and compact layouts).

    References: systemd JOURNAL_FILE_FORMAT. Hash/seal verification is not done.
    Random access uses the original file or a disk spool for compressed streams.
    """
    from sys import getsizeof

    stream.seek(0, 2)
    length = stream.tell()
    stream.seek(0)
    header = stream.read(208)
    if len(header) < 208 or header[:8] != b"LPKSHHRH":
        raise ValueError("En-tête systemd journal invalide ou tronqué")
    (incompatible,) = struct.unpack_from("<I", header, 12)
    if incompatible & ~31:
        raise ValueError(f"Options incompatibles systemd journal inconnues : {incompatible:#x}")
    compact = bool(incompatible & 16)
    header_size, arena_size = struct.unpack_from("<QQ", header, 88)
    (tail,) = struct.unpack_from("<Q", header, 136)
    (expected_entries,) = struct.unpack_from("<Q", header, 152)
    if header_size < 208 or header_size > length or arena_size > length - header_size:
        raise ValueError("Tailles systemd journal invalides ou source tronquée")
    end = header_size + arena_size

    def object_at(offset, expected=None):
        if offset < header_size or offset % 8 or offset + 16 > end:
            raise ValueError(f"Offset systemd journal invalide : {offset}")
        stream.seek(offset)
        head = stream.read(16)
        typ, flags, size = struct.unpack("<BB6xQ", head)
        if expected is not None and typ != expected:
            raise ValueError(f"Type systemd journal inattendu à {offset}")
        if not 1 <= typ <= 7 or size < 16 or offset + size > end:
            raise ValueError(f"Objet systemd journal invalide ou tronqué à {offset}")
        load_payload = expected is not None or typ == 3
        if load_payload and size > MAX_OBJECT:
            raise ValueError(f"Objet systemd journal supérieur à 64 Mio à {offset}")
        data = stream.read(size - 16) if load_payload else b""
        if load_payload and len(data) != size - 16:
            raise ValueError(f"Objet systemd journal tronqué à {offset}")
        return typ, flags, size, data

    (array_offset,) = struct.unpack_from("<Q", header, 176)

    def entry_offsets():
        # Only linked entries are live. Scanning OBJECT_ENTRY would incorrectly
        # import orphaned objects that journalctl deliberately excludes.
        current = array_offset
        seen = set()
        emitted = 0
        previous = 0
        while current:
            check_cancel()
            if current in seen or len(seen) >= MAX_MEMBERS:
                raise ValueError("Cycle ou nombre excessif de tableaux journal")
            seen.add(current)
            _, flags, _, data = object_at(current, 6)
            width = 4 if compact else 8
            if flags or len(data) < 8 or (len(data) - 8) % width:
                raise ValueError("Tableau d’entrées journal invalide")
            (next_array,) = struct.unpack_from("<Q", data)
            for position in range(8, len(data), width):
                check_cancel()
                (reference,) = struct.unpack_from("<I" if compact else "<Q", data, position)
                if not reference:
                    continue
                if reference <= previous or emitted >= expected_entries:
                    raise ValueError("Référence journal dupliquée, désordonnée ou surnuméraire")
                previous = reference
                emitted += 1
                yield reference
            current = next_array

    # DATA objects are immutable and may supply many distinct ENTRY objects.
    # Bound decoded records separately from the per-entry expansion budget;
    # large fields remain uncached, and each invocation owns its own cache.
    data_cache = {}
    cached_bytes = 0
    count = 0
    for offset in entry_offsets():
        typ, flags, size, data = object_at(offset, 3)
        if flags or len(data) < 48:
            raise ValueError(f"Enregistrement journal invalide à {offset}")
        seq, realtime, monotonic = struct.unpack_from("<QQQ", data)
        width = 4 if compact else 16
        if (len(data) - 48) % width:
            raise ValueError("Références de données journal tronquées")
        fields = {}
        entry_bytes = 0
        for position in range(48, len(data), width):
            check_cancel()
            (ref,) = struct.unpack_from("<I" if compact else "<Q", data, position)
            cached = data_cache.get(ref)
            if cached is None:
                _, compression, _, payload = object_at(ref, 1)
                skip = 56 if compact else 48
                if len(payload) < skip:
                    raise ValueError("Objet DATA journal tronqué")
                payload = payload[skip:]
                if compression == 1:
                    decoder = lzma.LZMADecompressor(memlimit=MAX_OBJECT)
                    payload = decoder.decompress(payload, max_length=MAX_OBJECT + 1)
                    if len(payload) > MAX_OBJECT or not decoder.eof:
                        raise ValueError("Données XZ journal tronquées ou supérieures à 64 Mio")
                elif compression == 2:
                    import lz4.block

                    if len(payload) < 8:
                        raise ValueError("Données LZ4 journal tronquées")
                    (expanded,) = struct.unpack_from("<Q", payload)
                    if expanded > MAX_OBJECT:
                        raise ValueError("Données LZ4 journal supérieures à 64 Mio")
                    payload = lz4.block.decompress(payload[8:], uncompressed_size=expanded)
                    if len(payload) != expanded:
                        raise ValueError("Taille LZ4 journal incohérente")
                elif compression == 4:
                    from fireblade.core.linux_streams import StrictZstd

                    with io.BufferedReader(StrictZstd(io.BytesIO(payload))) as reader:
                        payload = reader.read(MAX_OBJECT + 1)
                    if len(payload) > MAX_OBJECT:
                        raise ValueError("Données Zstandard journal supérieures à 64 Mio")
                elif compression:
                    raise ValueError("Compression systemd journal inconnue")
                payload_size = len(payload)
            else:
                key, value, payload_size = cached
            entry_bytes += payload_size
            if entry_bytes > MAX_OBJECT:
                raise ValueError("Entrée journal développée supérieure à 64 Mio")
            if cached is None:
                key, sep, value = payload.partition(b"=")
                if not sep:
                    raise ValueError("Champ systemd journal sans séparateur")
                key, value = display(key), display(value)
                if payload_size <= 64 * 1024 and len(data_cache) < 4096:
                    decoded = (key, value, payload_size)
                    retained = getsizeof(ref) + getsizeof(decoded)
                    retained += sum(getsizeof(item) for item in decoded)
                    if cached_bytes + retained <= 4 * 1024 * 1024:
                        data_cache[ref] = decoded
                        cached_bytes += retained
                del payload
            fields.setdefault(key, []).append(value)
        values = {key: value[0] for key, value in fields.items()}
        count += 1
        yield {
            "Format": "systemd journal",
            "Lecture": "Structured",
            "Offset": str(offset),
            "Horodatage": timestamp(realtime // 1000000, realtime % 1000000),
            "Hôte": values.get("_HOSTNAME", ""),
            "Processus": values.get("SYSLOG_IDENTIFIER", values.get("_COMM", "")),
            "PID": values.get("_PID", ""),
            "UID": values.get("_UID", ""),
            "Détail": values.get("MESSAGE", ""),
            "Événement": str(seq),
            "Champs": encoded(
                {"fields": fields, "monotonic_us": monotonic, "boot_id": data[24:40].hex()}
            ),
            "Texte brut": encoded(fields),
        }
    if count != expected_entries:
        raise ValueError(
            f"Nombre d’entrées journal incohérent : {count} lu(es), {expected_entries} annoncé(es)"
        )


def export_rows(stream):
    """systemd Journal Export Format, including length-prefixed binary fields."""
    fields = {}
    field_bytes = 0
    start = stream.tell()
    while True:
        check_cancel()
        offset = stream.tell()
        raw = stream.readline(MAX_LINE + 1)
        if len(raw) > MAX_LINE:
            raise ValueError("Champ journal export supérieur à 8 Mio")
        if raw and not raw.endswith(b"\n"):
            raise ValueError(f"Champ texte journal export tronqué à {offset}")
        if not raw or raw == b"\n":
            if fields:
                values = {k: v[0] for k, v in fields.items()}
                micros = values.get("__REALTIME_TIMESTAMP", "")
                yield {
                    "Format": "Journal export",
                    "Lecture": "Structured",
                    "Offset": str(start),
                    "Horodatage": timestamp(int(micros) // 1000000, int(micros) % 1000000)
                    if micros.isdigit()
                    else "",
                    "Hôte": values.get("_HOSTNAME", ""),
                    "PID": values.get("_PID", ""),
                    "UID": values.get("_UID", ""),
                    "Processus": values.get("SYSLOG_IDENTIFIER", values.get("_COMM", "")),
                    "Détail": values.get("MESSAGE", ""),
                    "Champs": encoded(fields),
                    "Texte brut": encoded(fields),
                }
                fields = {}
                field_bytes = 0
            if not raw:
                return
            start = stream.tell()
            continue
        line = raw.rstrip(b"\n")
        key, sep, value = line.partition(b"=")
        if not sep:
            length = stream.read(8)
            if len(length) != 8:
                raise ValueError(f"Longueur de champ export tronquée à {offset}")
            (size,) = struct.unpack("<Q", length)
            if size > MAX_LINE:
                raise ValueError("Champ binaire journal export supérieur à 8 Mio")
            value = stream.read(size)
            if len(value) != size or stream.read(1) != b"\n":
                raise ValueError(f"Champ binaire export tronqué à {offset}")
        if not re.fullmatch(rb"[A-Z_][A-Z_0-9]*", key):
            raise ValueError(f"Nom de champ journal export invalide à {offset}")
        fields.setdefault(display(key), []).append(display(value))
        field_bytes += len(key) + len(value)
        if field_bytes > MAX_OBJECT:
            raise ValueError("Entrée journal export supérieure à 64 Mio")


class BoundedLzma(io.RawIOBase):
    """Bound dictionary allocation and output chunks, including concatenated streams."""

    def __init__(self, incoming, xz=False):
        super().__init__()
        self.incoming = incoming
        self.xz = xz
        self.decoder = lzma.LZMADecompressor(memlimit=MAX_OBJECT)
        self.pending = b""
        self.finished = False

    def readable(self):
        return True

    def readinto(self, destination):
        if not destination or self.finished:
            return 0
        while True:
            check_cancel()
            if self.decoder.eof:
                self.pending = self.decoder.unused_data or self.incoming.read(65536)
                if self.xz:
                    padding = 0
                    while self.pending.startswith(b"\0"):
                        stripped = self.pending.lstrip(b"\0")
                        padding += len(self.pending) - len(stripped)
                        self.pending = stripped or self.incoming.read(65536)
                    if padding % 4:
                        raise ValueError("Padding XZ non multiple de quatre octets")
                if not self.pending:
                    self.finished = True
                    return 0
                self.decoder = lzma.LZMADecompressor(memlimit=MAX_OBJECT)
            if self.decoder.needs_input:
                data = self.pending or self.incoming.read(65536)
                self.pending = b""
                if not data:
                    raise ValueError("Flux XZ/LZMA tronqué")
            else:
                data = b""
            result = self.decoder.decompress(data, max_length=len(destination))
            if result:
                destination[: len(result)] = result
                return len(result)


def parse(source, output, progress=lambda _: None, span=None, *, request_password=None, label=None):
    """Stream into disk CSVs. Partial outputs survive with explicit error status."""
    source, output = Path(source), Path(output)
    members, warnings, outputs = [], [], []
    total = structured = raw_count = expanded = member_count = 0
    target = output / "Linux — journaux.csv"
    handle = None
    writer = None

    def consume(size):
        nonlocal expanded
        expanded += size
        if expanded > MAX_EXPANDED:
            raise ReadBudgetExceeded("Budget Linux de 1 Tio de données lues/décompressées atteint")

    class Counted:
        def __init__(self, incoming):
            self.incoming = incoming

        def read(self, size=-1):
            check_cancel()
            value = self.incoming.read(size)
            consume(len(value))
            return value

        def readline(self, size=-1):
            check_cancel()
            value = self.incoming.readline(size)
            consume(len(value))
            return value

    def emit(row, path, entry):
        nonlocal total, structured, raw_count, handle, writer
        if writer is None:
            handle = target.open("x", encoding="utf-8", newline="")
            writer = csv.writer(handle)
            writer.writerow(HEADERS)
        from fireblade.core.linux_log_formats import enrich

        row.update(enrich(row, row.get("Texte brut", "")))
        row["Source"] = filesystem_display(path)
        writer.writerow([row.get(name, "") for name in HEADERS])
        total += 1
        is_raw = row.get("Lecture") in ("Brute", "Raw")
        declaration = row.get("Lecture") == "Declaration"
        raw_count += is_raw
        structured += not is_raw and not declaration
        entry["rows"] += 1
        entry["raw_rows"] += is_raw
        if total % 100000 == 0:
            progress(f"Linux : {total:,} enregistrements ; {expanded:,} octets parcourus")

    def plain_lines(line_stream, path, entry, number, offset, stop, encoding):
        """One line at a time, from an absolute line number and byte offset."""
        decoder = TextLogDecoder(path)
        while True:
            check_cancel()
            if stop is not None and offset >= stop:
                break
            raw = line_stream.readline(MAX_LINE + 1)
            if not raw:
                break
            consume(len(raw))
            number += 1
            if len(raw) > MAX_LINE:
                raise ValueError(
                    f"Ligne {number} supérieure à 8 Mio ; lecture interrompue explicitement"
                )
            text = raw.decode(
                encoding or ("utf-8-sig" if number == 1 else "utf-8"), "backslashreplace"
            ).rstrip("\r\n")
            if number == 1:
                text = text.removeprefix("\ufeff")
            fields, declaration = decoder.decode(text)
            row = dict(
                fields,
                Lecture="Declaration"
                if declaration and fields
                else ("Structured" if fields else "Raw"),
                Ligne=str(number),
                Offset=str(offset),
                **{"Fin de ligne": str(number), "Texte brut": text},
            )
            emit(row, path, entry)
            offset += len(raw)

    def read(stream, path, depth=0):
        nonlocal member_count
        if depth == 0 and span is not None:
            # One range of a plain text log: the caller already proved the format,
            # so the range starts on a line boundary and its line number is known.
            entry = dict(path=path, status="pending", rows=0, raw_rows=0)
            members.append(entry)
            try:
                stream.seek(span["start"])
                plain_lines(stream, path, entry, span["line"] - 1, span["start"], span["end"], None)
            except OperationCancelled:
                raise
            except Exception as exc:
                entry.update(status="error", reason=str(exc))
            if entry["status"] == "pending":
                entry["status"] = "complete" if entry["rows"] else "empty"
            return
        check_cancel()
        member_count += 1
        if member_count > MAX_MEMBERS:
            raise ReadBudgetExceeded("Limite de 100000 membres Linux atteinte")
        entry = dict(path=path, status="pending", rows=0, raw_rows=0)
        members.append(entry)
        try:
            from fireblade.core.linux_streams import bom_encoding

            prefix = stream.read(4096)

            class Prefix:
                def __init__(self):
                    self.buffer = io.BytesIO(prefix)

                def read(self, size=-1):
                    if size < 0:
                        raise ValueError("Lecture non bornée interdite")
                    first = self.buffer.read(size)
                    return first + stream.read(size - len(first)) if len(first) < size else first

                def readline(self, size=-1):
                    first = self.buffer.readline(size)
                    return (
                        first
                        if first.endswith(b"\n") or len(first) == size
                        else first + stream.readline(size - len(first))
                    )

                def readable(self):
                    return True

            incoming = Prefix()
            name = path.casefold()
            from fireblade.core import archives

            is_zip = prefix.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08"))
            is_tar = archives.tar_header(prefix, named=name.endswith(".tar"))
            compression = None if is_zip or is_tar else archives.compression_kind(prefix)
            if depth and external_archives.split_kind(path):
                entry.update(status="unsupported", reason=external_archives.NESTED_VOLUME_REASON)
                return
            volume_kind = None if depth else external_archives.volume_kind(source)
            external_kind = volume_kind or external_archives.detect(prefix, "")
            if not external_kind and not is_zip and not is_tar and not compression:
                external_kind = external_archives.detect(b"", path)
            if external_kind:
                if depth >= MAX_DEPTH:
                    raise ValueError("Profondeur de compression/archives supérieure à 8")
                with (
                    external_archives.source_path(
                        incoming, consume, check_cancel, original=source if depth == 0 else None
                    ) as origin,
                    external_archives.volume_source(origin, check_cancel) as local,
                ):
                    if external_kind in external_archives.ARCHIVE_KINDS:
                        reader = external_archives.ExternalArchive(
                            local,
                            path,
                            request_password,
                            check_cancel,
                            MAX_MEMBERS - member_count,
                            kind=external_kind,
                        )
                        for ordinal, item in enumerate(reader.members(), 1):
                            check_cancel()
                            member_path = path + f"[entry {ordinal}]!/" + item.name
                            if item.directory or not item.regular or not safe_member(item.name):
                                member_count += 1
                                if member_count > MAX_MEMBERS:
                                    raise ReadBudgetExceeded(
                                        "Limite de 100000 membres Linux atteinte"
                                    )
                                members.append(
                                    dict(
                                        path=member_path,
                                        status="directory"
                                        if item.directory and safe_member(item.name)
                                        else "skipped",
                                        reason=""
                                        if item.directory and safe_member(item.name)
                                        else "Unsafe name, link or special file refused",
                                    )
                                )
                                continue
                            try:
                                consume(item.size)
                                with reader.open(item) as child:
                                    read(child, member_path, depth + 1)
                            except (OperationCancelled, ReadBudgetExceeded):
                                raise
                            except (OSError, ValueError, RuntimeError) as exc:
                                members.append(
                                    dict(
                                        path=member_path,
                                        status=archive_error_status(exc),
                                        reason=str(exc),
                                    )
                                )
                                if expanded > MAX_EXPANDED:
                                    raise
                    else:
                        with external_archives.decrypted(
                            local,
                            external_kind,
                            path,
                            request_password,
                            min(archives.MAX_BYTES, MAX_EXPANDED - expanded),
                            check_cancel,
                        ) as child:
                            child.seek(0, 2)
                            consume(child.tell())
                            child.seek(0)
                            read(
                                child, path + "!/" + external_archives.decoded_name(path), depth + 1
                            )
                        if external_kind == "openssl":
                            entry["note"] = (
                                "OpenSSL enc is unauthenticated; verify the decrypted payload against the acquisition checksum"
                            )
                entry["status"] = "archive"
                return
            if not compression and not (is_zip or is_tar):
                if name.endswith(".lzma"):
                    compression = "lzma"
                elif name.endswith(".lz4"):
                    compression = "lz4"
                elif name.endswith((".zst", ".zstd")):
                    compression = "zstd"
                elif name.endswith(COMPRESSIONS):
                    raise ValueError("Signature de compression absente ou fichier tronqué")
            if compression:
                if depth >= MAX_DEPTH:
                    raise ValueError("Profondeur de compression/archives supérieure à 8")
                child = path.rsplit(".", 1)[0] if name.endswith(COMPRESSIONS) else path + ".decoded"
                if name.endswith((".tgz", ".tbz", ".tbz2", ".txz", ".tzst")):
                    child = path.rsplit(".", 1)[0] + ".tar"
                if compression == "gzip":
                    decoder = gzip.GzipFile(fileobj=incoming)
                elif compression == "bzip2":
                    from fireblade.core.linux_streams import StrictBlocks

                    decoder = io.BufferedReader(
                        StrictBlocks(incoming, bz2.BZ2Decompressor, "BZip2")
                    )
                elif compression in ("xz", "lzma"):
                    decoder = io.BufferedReader(BoundedLzma(incoming, xz=compression == "xz"))
                elif compression == "lz4":
                    import lz4.frame

                    from fireblade.core.linux_streams import StrictBlocks

                    decoder = io.BufferedReader(
                        StrictBlocks(incoming, lz4.frame.LZ4FrameDecompressor, "LZ4")
                    )
                else:
                    from fireblade.core.linux_streams import StrictZstd

                    decoder = io.BufferedReader(StrictZstd(incoming))
                child = path + "!/" + PurePosixPath(child.replace("\\", "/")).name
                with decoder:
                    counted = Counted(decoder)
                    read(counted, child, depth + 1)
                    # TAR stops at its own marker, not necessarily the end of the
                    # compression frame. Verify EOF/CRC even if all data rows fit.
                    while counted.read(1024 * 1024):
                        pass
                entry["status"] = "archive"
                return
            if is_zip or (not is_tar and name.endswith(".zip")):
                if depth >= MAX_DEPTH:
                    raise ValueError("Profondeur de compression/archives supérieure à 8")
                # ZIP central-directory access requires a bounded disk spool.
                with tempfile.TemporaryFile() as spool:
                    while block := incoming.read(1024 * 1024):
                        check_cancel()
                        consume(len(block))
                        spool.write(block)
                    from fireblade.core.linux_streams import validate_zip

                    validate_zip(spool, MAX_MEMBERS - member_count, MAX_OBJECT)
                    with archives.ArchiveZipMembers(
                        spool,
                        path,
                        request_password,
                        check=check_cancel,
                        original=None if depth else source,
                        consume=consume,
                    ) as archive:
                        for ordinal, item in enumerate(archive.archive.infolist(), 1):
                            check_cancel()
                            member_path = path + f"[entry {ordinal}]!/" + item.filename
                            mode = item.external_attr >> 16
                            if item.is_dir():
                                member_count += 1
                                if member_count > MAX_MEMBERS:
                                    raise ReadBudgetExceeded(
                                        "Limite de 100000 membres Linux atteinte"
                                    )
                                members.append(dict(path=member_path, status="directory"))
                                continue
                            if (
                                not safe_member(item.filename)
                                or (stat.S_IFMT(mode) not in (0, stat.S_IFREG))
                                or (item.flag_bits & 1 and request_password is None)
                            ):
                                member_count += 1
                                if member_count > MAX_MEMBERS:
                                    raise ReadBudgetExceeded(
                                        "Limite de 100000 membres Linux atteinte"
                                    )
                                members.append(
                                    dict(
                                        path=member_path,
                                        status="skipped",
                                        reason="Chemin non sûr, fichier spécial ou ZIP chiffré",
                                    )
                                )
                                continue
                            with ExitStack() as opened:
                                try:
                                    child = opened.enter_context(archive.open(item))
                                except (OperationCancelled, ReadBudgetExceeded):
                                    raise
                                except (
                                    ValueError,
                                    RuntimeError,
                                    EOFError,
                                    OSError,
                                    zipfile.BadZipFile,
                                ) as exc:
                                    member_count += 1
                                    if member_count > MAX_MEMBERS:
                                        raise ReadBudgetExceeded(
                                            "Limite de 100000 membres Linux atteinte"
                                        ) from exc
                                    members.append(
                                        dict(
                                            path=member_path,
                                            status=archive_error_status(exc),
                                            reason=str(exc),
                                        )
                                    )
                                    continue
                                # A verified spool already charged its decoded bytes.
                                if not archive.decodes_before_read(item):
                                    child = Counted(child)
                                read(child, member_path, depth + 1)
                entry["status"] = "archive"
                return
            if is_tar or name.endswith(".tar"):
                if depth >= MAX_DEPTH:
                    raise ValueError("Profondeur de compression/archives supérieure à 8")
                with tarfile.open(
                    fileobj=Counted(incoming), mode="r|", tarinfo=CheckedTarInfo
                ) as archive:
                    for ordinal, item in enumerate(archive, 1):
                        check_cancel()
                        member_path = path + f"[entry {ordinal}]!/" + item.name
                        if item.isdir():
                            member_count += 1
                            if member_count > MAX_MEMBERS:
                                raise ReadBudgetExceeded("Limite de 100000 membres Linux atteinte")
                            members.append(dict(path=member_path, status="directory"))
                            continue
                        if not safe_member(item.name) or not item.isfile() or item.issparse():
                            member_count += 1
                            if member_count > MAX_MEMBERS:
                                raise ReadBudgetExceeded("Limite de 100000 membres Linux atteinte")
                            members.append(
                                dict(
                                    path=member_path,
                                    status="skipped",
                                    reason="Lien, chemin non sûr ou fichier spécial/sparse",
                                )
                            )
                            continue
                        with archive.extractfile(item) as child:
                            read(child, member_path, depth + 1)
                    check_tar_end(archive)
                entry["status"] = "archive"
                return
            if prefix.startswith(b"LPKSHHRH"):
                if depth == 0:
                    # Plain files already support random access; avoid a second disk copy.
                    stream.seek(0, 2)
                    consume(stream.tell())
                    stream.seek(0)
                    for row in journal_rows(stream):
                        consume(len(row["Texte brut"].encode("utf-8")))
                        emit(row, path, entry)
                else:
                    with tempfile.TemporaryFile() as spool:
                        while block := incoming.read(1024 * 1024):
                            check_cancel()
                            consume(len(block))
                            spool.write(block)
                        spool.seek(0)
                        for row in journal_rows(spool):
                            consume(len(row["Texte brut"].encode("utf-8")))
                            emit(row, path, entry)
                entry["note"] = "Objets décodés ; scellement et hachages internes non vérifiés"
            elif re.fullmatch(r"(?:pacct|acct)(?:[.-].*)?", plain_name(path)):
                for row in accounting_rows(Counted(incoming)):
                    emit(row, path, entry)
            elif re.fullmatch(r"(?:utmp|wtmp|btmp|lastlog)(?:[.-].*)?", plain_name(path)):
                sparse = (
                    sparse_lastlog_file_rows(stream, path, consume)
                    if depth == 0 and plain_name(path).startswith("lastlog")
                    else None
                )
                if sparse is None:
                    records = binary_rows(Counted(incoming), path)
                else:
                    records, sizes = sparse
                    entry.update(kind="sparse lastlog", **sizes)
                for row in records:
                    emit(row, path, entry)
            elif prefix.startswith((b"__CURSOR=", b"__REALTIME_TIMESTAMP=")):
                with tempfile.TemporaryFile() as spool:
                    while block := incoming.read(1024 * 1024):
                        consume(len(block))
                        spool.write(block)
                    spool.seek(0)
                    for row in export_rows(spool):
                        emit(row, path, entry)
            elif b"\0" in prefix and not bom_encoding(prefix):
                entry.update(
                    status="unsupported", reason="Binaire inconnu ; aucun décodage arbitraire"
                )
                return
            elif name.endswith((".journal", ".journal~")):
                raise ValueError("Signature systemd journal absente")
            else:
                from fireblade.core.linux_streams import AlignedLines, bom_encoding

                encoding = bom_encoding(prefix)
                line_stream = AlignedLines(incoming, encoding) if encoding else incoming
                plain_lines(line_stream, path, entry, 0, 0, None, encoding)
            entry["status"] = "complete" if entry["rows"] else "empty"
        except OperationCancelled:
            raise
        except ReadBudgetExceeded as exc:
            entry.update(status="error", reason=str(exc))
            raise
        except Exception as exc:
            entry.update(status=archive_error_status(exc), reason=str(exc))

    try:
        with (
            external_archives.password_cache(request_password) as request_password,
            source.open("rb") as stream,
        ):
            read(stream, label or str(source))
    except ReadBudgetExceeded as exc:
        # Stop traversal, not the receipt. A limit before the first member still
        # has an explicit source disposition; previous complete rows are kept.
        if not members:
            members.append(
                dict(path=label or str(source), status="error", reason=str(exc), rows=0, raw_rows=0)
            )
    finally:
        if handle:
            handle.close()
    if total:
        outputs.append(dict(csv=str(target), family="Journaux Linux", rows=total))
    if raw_count:
        warnings.append(raw_warning(raw_count))
    for entry in members:
        if entry["status"] in ("error", "unsupported", "skipped"):
            warnings.append(entry["path"] + " : " + entry.get("reason", entry["status"]))
        if entry.get("note"):
            warnings.append(entry["path"] + " : " + entry["note"])
    return dict(
        outputs=outputs,
        members=members,
        warnings=warnings,
        structured=structured,
        raw=raw_count,
        expanded_bytes=expanded,
    )
