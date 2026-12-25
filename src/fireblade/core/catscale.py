"""Offline CatScale reader. Inputs are data, including archived shell scripts.

Format reference: WithSecureLabs/LinuxCatScale, commit
0014f234a472f536d28664902daed90527ff5858 (Cat-Scale.sh).
No upstream code or collector is executed or bundled.
"""

import bz2
import csv
import gzip
import hashlib
import io
import lzma
import os
import re
import stat
import tarfile
import time
import zipfile
import zlib
from contextlib import ExitStack, nullcontext
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from tempfile import SpooledTemporaryFile

from zstandard import ZstdError

from fireblade.core import archives, external_archives
from fireblade.core.encodings import filesystem_display
from fireblade.core.errors import OperationCancelled, job_cancelled
from fireblade.core.protected_zip import archive_error_status

COLLECTION_ROOTS = frozenset(
    ("catscale_out", "catscale_output", "catscale output", "fsecure-out", "fsecure_out")
)
INVENTORY_FAMILY = "Inventaire des fichiers CatScale"
UNREAD_STATUSES = frozenset(("skipped", "unsupported", "error"))
TAR_SUFFIXES = tuple(suffix for suffix in archives.SUFFIXES if suffix != ".zip")
COMPRESSIONS = frozenset(archives.STREAM_SUFFIXES)
TAR_COMPRESSIONS = {
    ".tgz": ".gz",
    ".txz": ".xz",
    ".tbz": ".bz2",
    ".tbz2": ".bz2",
    ".tzst": ".zst",
}

FAMILIES = {
    "process_and_network": "Processus et réseau",
    "persistence": "Persistance",
    "logs": "Journaux et connexions",
    "system_info": "Système",
    "user_files": "Utilisateurs",
    "misc": "Fichiers et chronologie",
    "docker": "Conteneurs et virtualisation",
    "podman": "Conteneurs et virtualisation",
    "virsh": "Conteneurs et virtualisation",
}


def is_raw(row):
    """A row kept as raw text. Older analyses wrote the French word."""
    return row.get("Lecture") in ("Brute", "Raw")


def unread_members(entry):
    for run in entry.get("runs") or ():
        for member in (run.get("catscale") or {}).get("members") or ():
            if member.get("status") in UNREAD_STATUSES:
                yield member


HEADERS = [
    "Hôte",
    "Type",
    "Type de fichier",
    "Lecture",
    "Horodatage",
    "Utilisateur",
    "PID",
    "PPID",
    "Commande",
    "État",
    "Protocole",
    "Adresse locale",
    "Port local",
    "Adresse distante",
    "Port distant",
    "Inode local",
    "Inode distant",
    "Chemin",
    "Cible",
    "SHA1",
    "SHA256",
    "Clé",
    "Valeur",
    "Section",
    "Planification",
    "Service",
    "Chargement",
    "Sous-état",
    "Description",
    "Architecture",
    "UID",
    "GID",
    "GECOS",
    "Dossier personnel",
    "Shell",
    "Inode",
    "Liens",
    "Dernier accès",
    "Dernière modification",
    "Changement métadonnées",
    "Création",
    "Groupe",
    "Permissions",
    "Taille",
    "Processus",
    "Détail",
    "Famille",
    "Collecte",
    "Source",
    "Ligne",
    "Fin de ligne",
    "Texte brut",
    "Format",
    "Événement",
    "Offset",
    "Champs",
    "Hôte déclaré",
    "Horodatage UTC",
    "Clé de corrélation",
    "Utilisateur cible",
    "Adresse source",
    "Adresse destination",
    "Port source",
    "Port destination",
    "Agent",
    "Méthode",
    "Statut",
    "Octets",
    "Dossier",
]
MAX_LINE = 1024 * 1024
MAX_MEMBER = 256 * 1024 * 1024
MAX_SMALL_SPARSE = 1024 * 1024
GZIP_TAR_BLOCK_SIZE = 1024 * 1024
MAX_EXPANDED = archives.MAX_BYTES
MAX_MEMBERS = 100000
MAX_DEPTH = archives.MAX_DEPTH
_SEGMENT_FIELD = re.compile(r'("[^"]*(?:""[^"]*)*"|[^,"\r\n]*)(,|\r\n\Z)')


def _segment_records(stream):
    """Keep generated CSV cells verbatim without changing Python's process-wide CSV limit."""
    parts = []
    quoted = False
    for physical_line in stream:
        parts.append(physical_line)
        quoted ^= bool(physical_line.count('"') % 2)
        if quoted:
            continue
        record = "".join(parts)
        parts.clear()
        fields = []
        end = 0
        for field in _SEGMENT_FIELD.finditer(record):
            if field.start() != end:
                break
            fields.append(field[1])
            end = field.end()
        if end != len(record) or not record.endswith("\r\n"):
            raise ValueError("Invalid generated CatScale table record")
        yield fields
    if parts:
        raise ValueError("CatScale table segment was truncated")


def check_cancel():
    if job_cancelled():
        raise OperationCancelled()


def location(path):
    legacy = None
    for segment in reversed(str(path).replace("\\", "/").split("!/")):
        parts = PurePosixPath(segment).parts
        root = next(
            (i for i in range(len(parts) - 1, -1, -1) if parts[i].casefold() in COLLECTION_ROOTS),
            None,
        )
        if root is not None:
            family = FAMILIES.get(parts[root + 1].casefold()) if root + 1 < len(parts) else None
            return (family, parts[root + 2 :]) if family else (None, ())
        if legacy is None:
            for index, part in enumerate(parts[:-1]):
                if part.casefold() in FAMILIES:
                    legacy = FAMILIES[part.casefold()], parts[index + 1 :]
                    break
    return legacy or (None, ())


def recognized(path):
    name = Path(path).name.casefold()
    family, _ = location(path)
    context = any(part.casefold() in COLLECTION_ROOTS for part in Path(path).parts)
    if family and not context:
        for parent in Path(path).parents:
            if parent.name.casefold() in FAMILIES:
                siblings = {
                    item.name.casefold() for item in parent.parent.iterdir() if item.is_dir()
                }
                context = len(siblings & set(FAMILIES)) >= 2
                break
    return bool(
        (family and (context or re.search(r"-(?:\d{8}|\d{6})-\d{4}-", name)))
        or re.search(r"-(?:console-error-log|host-date-timezone)\.txt$", name)
        or (
            name.startswith(("catscale_", "fsecure_", "cat-scale_"))
            and name.endswith(archives.SUFFIXES)
        )
    )


def identity(path):
    # Filenames retain the collection hostname/date even after upstream extraction.
    for part in reversed(PurePosixPath(str(path).replace("\\", "/")).parts):
        match = re.search(r"^(.*)-((?:\d{8}|\d{6})-\d{4})(?:-|\.|$)", part)
        if match:
            return re.sub(r"(?i)^(?:catscale_|fsecure_|cat-scale_)", "", match[1]), match[2]
    return "", ""


def _report_stem(path):
    name = PurePosixPath(str(path).replace("\\", "/")).name.casefold()
    return PurePosixPath(name.removesuffix(".decompressed")).stem.lstrip(".")


def _has_report_suffix(stem, suffix):
    return stem == suffix or stem.endswith("-" + suffix)


def kind(path):
    name = PurePosixPath(str(path).replace("\\", "/")).name.casefold()
    # A hostname can itself contain a reader token (for example hashes-node).
    # Only the collector's output suffix describes this file's format.
    dated = re.fullmatch(r".*-(?:\d{8}|\d{6})-\d{4}-(.+)", name)
    if dated:
        name = dated[1]
    if name in ("eipp.log", "history.log") and "/apt/" in str(path).lower().replace("\\", "/"):
        return "apt-log"
    if re.fullmatch(r"dpkg\.log(?:\.\d+)?", name):
        return "dpkg-log"
    stem = _report_stem(name)
    for token, label in [
        ("processes-axwwso", "processes"),
        ("processes-auxsww", "processes"),
        ("processes-auxww", "processes"),
        ("processes-ef", "processes"),
        ("processes-e", "processes"),
        ("process-details", "proc-status"),
        ("processhashes", "hashes"),
        ("hashes", "hashes"),
        ("module-sha1", "hashes"),
        ("binhashes", "hashes"),
        ("exec-perm-files", "hashes"),
        ("ss-anepo", "ss"),
        ("netstat-pvwanoee", "netstat"),
        ("netstat-pvtanoee", "netstat"),
        ("netstat-antup", "netstat"),
        ("netstat-an", "netstat"),
        ("lsof-list-open-files", "lsof"),
        ("lsof-anp", "lsof"),
        ("full-timeline", "timeline"),
        ("deb-package-verify", "dpkg-verify"),
        ("deb-packages", "dpkg-list"),
        ("cron-tab-list", "cron"),
        ("systemctl_service_status", "services"),
        ("systemctl_all", "unit-files"),
        ("persistence-systemdlist", "systemd"),
        ("process-cmdline", "head-blocks"),
        ("process-environment", "head-blocks"),
        ("pot-webshell-first-1000", "head-blocks"),
        ("bash_history", "history"),
        ("bashhistory", "history"),
        ("zsh_history", "history"),
    ]:
        # Custom OUTFILE values need not contain a date and can contain
        # another reader's name. Match the report suffix, not its prefix.
        if _has_report_suffix(stem, token):
            return label
    if name in ("passwd", "shadow", "group"):
        return name
    if _has_report_suffix(stem, "links"):
        return "links"
    if location(path)[0] == "Journaux et connexions":
        return "logs"
    return "text"


def endpoint(value):
    if ":" not in value:
        return value, ""
    address, port = value.rsplit(":", 1)
    return address.strip("[]"), port


def records(lines, path, warnings, *, headers=None, mode=None):
    """Yield physical line references and parsed fields; failed matches remain raw."""
    mode = mode or kind(path)
    stem = _report_stem(path)
    columns = None
    section = ""
    owner = ""
    block = None
    history_time = ""
    history_epoch, history_utc = None, ""
    if mode == "history":
        from fireblade.core.linux_log_formats import utc_time
    if mode == "logs":
        from fireblade.core.linux_log_formats import enrich
        from fireblade.core.linux_logs import TextLogDecoder

        log_decoder = TextLogDecoder(path)

    def row(number, raw, fields=None, end=None):
        return dict(
            zip(
                ("Ligne", "Fin de ligne", "Lecture", "Texte brut"),
                (str(number), str(end or number), "Structured" if fields else "Raw", raw),
            ),
            **(fields or {}),
        )

    for number, raw in lines:
        check_cancel()
        text = raw.strip()
        fields = {}
        if mode == "proc-status":
            if text.startswith("Name:") and block:
                yield row(block[0], "\n".join(block[1]), block[2], block[3])
                block = None
            if block is None:
                block = [number, [], {}, number, 0]
            block[4] += len(raw)
            if block[4] > MAX_LINE:
                raise ValueError("Bloc proc/status supérieur à 1 Mio")
            block[1].append(raw)
            block[3] = number
            if ":" in text:
                key, value = text.split(":", 1)
                key = {
                    "Name": "Processus",
                    "Pid": "PID",
                    "PPid": "PPID",
                    "Uid": "UID",
                    "Gid": "GID",
                    "State": "État",
                }.get(key)
                if key:
                    block[2][key] = value.strip()
            continue
        if mode == "head-blocks":
            match = re.fullmatch(r"==> (.*) <==", text)
            if match:
                section = match[1]
                fields = {"Chemin": section}
            elif section:
                match = re.search(r"/proc/(\d+)/", section)
                fields = {
                    "Chemin": section,
                    "PID": match[1] if match else "",
                    "Commande"
                    if _has_report_suffix(stem, "process-cmdline")
                    else "Valeur": raw.replace("\0", " ␀ "),
                }
        elif mode in ("processes", "lsof"):
            if (
                columns is None
                and re.search(r"\bPID\b", text)
                and re.search(r"\b(?:CMD|COMMAND|ARGS|NAME)\b", text)
            ):
                columns = text.split()
                if headers is not None:
                    headers.append({"line": number, "text": raw})
                continue
            elif columns and text:
                values = text.split(None, len(columns) - 1)
                if len(values) == len(columns):
                    mapping = {
                        "PID": "PID",
                        "PPID": "PPID",
                        "USER": "Utilisateur",
                        "UID": "Utilisateur",
                        "CMD": "Commande",
                        "COMMAND": "Commande",
                        "ARGS": "Commande",
                        "NAME": "Chemin",
                        "STAT": "État",
                        "S": "État",
                        "STIME": "Horodatage",
                        "START": "Horodatage",
                        "STARTED": "Horodatage",
                        "VSZ": "Taille",
                    }
                    fields = {
                        mapping[key]: value for key, value in zip(columns, values) if key in mapping
                    }
        elif mode == "ss":
            values = text.split()
            if columns is None and text.startswith(("Netid ", "State ")):
                columns = values
                if headers is not None:
                    headers.append({"line": number, "text": raw})
                continue
            elif values:
                with_protocol = bool(columns and columns[0] == "Netid") or values[0].lower() in (
                    "tcp",
                    "udp",
                    "u_str",
                    "u_dgr",
                    "u_seq",
                    "raw",
                    "nl",
                    "p_raw",
                    "dccp",
                    "sctp",
                    "icmp",
                    "icmp6",
                    "v_str",
                )
                offset = 1 if with_protocol else 0
                if (
                    len(values) >= offset + 5
                    and values[offset + 1].isdigit()
                    and values[offset + 2].isdigit()
                ):
                    unix = with_protocol and values[0].casefold() in ("u_str", "u_dgr", "u_seq")
                    if unix:
                        if (
                            len(values) < offset + 7
                            or not values[offset + 4].isdigit()
                            or not values[offset + 6].isdigit()
                        ):
                            yield row(number, raw)
                            continue
                        local, lp = values[offset + 3 : offset + 5]
                        remote, rp = values[offset + 5 : offset + 7]
                    else:
                        local, lp = endpoint(values[offset + 3])
                        remote, rp = endpoint(values[offset + 4])
                    fields = {
                        "Protocole": values[0] if with_protocol else "",
                        "État": values[offset],
                        "Adresse locale": local,
                        "Inode local" if unix else "Port local": lp,
                        "Adresse distante": remote,
                        "Inode distant" if unix else "Port distant": rp,
                        "Détail": " ".join(values[offset + (7 if unix else 5) :]),
                    }
                    match = re.search(r"pid=(\d+)", text)
                    if match:
                        fields["PID"] = match[1]
        elif mode == "netstat":
            values = text.split()
            if (
                len(values) >= 5
                and re.fullmatch(r"(?:tcp|udp|raw|sctp)[46]?", values[0])
                and values[1].isdigit()
                and values[2].isdigit()
            ):
                local, lp = endpoint(values[3])
                remote, rp = endpoint(values[4])
                fields = {
                    "Protocole": values[0],
                    "Adresse locale": local,
                    "Port local": lp,
                    "Adresse distante": remote,
                    "Port distant": rp,
                    "Détail": " ".join(values[5:]),
                }
                if len(values) > 5 and re.fullmatch("[A-Z_]+", values[5]):
                    fields["État"] = values[5]
                match = re.search(r"\b(\d+)/([^\s]+)", text)
                if match:
                    fields.update(PID=match[1], Processus=match[2])
        elif mode == "hashes":
            match = re.fullmatch(r"(\\?)([0-9a-fA-F]{40}|[0-9a-fA-F]{64}) [ *](.*)", raw)
            if match:
                fields = {"SHA1" if len(match[2]) == 40 else "SHA256": match[2], "Chemin": match[3]}
                if match[1]:
                    fields["Détail"] = "Chemin échappé par sha1sum/sha256sum"
        elif mode == "timeline":
            if number == 1 and text.startswith("Inode,"):
                if headers is not None:
                    headers.append({"line": number, "text": raw})
                continue
            else:
                first = raw.split(",", 2)
                if len(first) == 3:
                    tail = first[2].rsplit(",", 8)
                    if (
                        len(tail) == 9
                        and first[0].isdigit()
                        and first[1].isdigit()
                        and tail[-1].isdigit()
                    ):
                        fields = dict(
                            zip(
                                [
                                    "Inode",
                                    "Liens",
                                    "Chemin",
                                    "Dernier accès",
                                    "Dernière modification",
                                    "Changement métadonnées",
                                    "Création",
                                    "Utilisateur",
                                    "Groupe",
                                    "Permissions",
                                    "Taille",
                                ],
                                first[:2] + tail,
                            )
                        )
        elif mode == "cron":
            if text == "ENDOFUSERCRON":
                owner = ""
                fields = {"Détail": "Fin de crontab"}
            elif re.fullmatch(r"[a-zA-Z_][\w.-]*\$?", text):
                owner = text
                fields = {"Utilisateur": owner, "Détail": "Début de crontab"}
            elif text and not text.startswith("#"):
                match = re.match(r"(@\w+|(?:\S+\s+){4}\S+)\s+(.+)", text)
                if match:
                    fields = {"Utilisateur": owner, "Planification": match[1], "Commande": match[2]}
        elif mode in ("services", "unit-files"):
            values = text.lstrip("● ").split(None, 4 if mode == "services" else 2)
            if values and re.search(
                r"\.(?:service|timer|socket|target|path|mount|automount|slice|scope|swap|device)$",
                values[0],
            ):
                if mode == "services" and len(values) == 5:
                    fields = dict(
                        zip(["Service", "Chargement", "État", "Sous-état", "Description"], values)
                    )
                elif mode == "unit-files" and len(values) >= 2:
                    fields = {
                        "Service": values[0],
                        "État": values[1],
                        "Détail": values[2] if len(values) > 2 else "",
                    }
        elif mode == "links":
            match = re.search(r"(/proc/\d+/.*?) -> (.*)$", text)
            if match:
                fields = {"Chemin": match[1], "Cible": match[2], "PID": match[1].split("/")[2]}
        elif mode == "dpkg-verify":
            match = re.fullmatch(r"(missing|[.?A-Z0-9]{9})\s+(?:([a-z])\s+)?(/.+)", text)
            if match:
                fields = {"État": match[1], "Type de fichier": match[2] or "", "Chemin": match[3]}
        elif mode == "dpkg-list":
            match = re.fullmatch(r"([a-z][a-zA-Z]\S?)\s+(\S+)\s+(\S+)\s+(\S+)(?:\s+(.*))?", text)
            if match:
                fields = {
                    "État": match[1],
                    "Clé": match[2],
                    "Valeur": match[3],
                    "Architecture": match[4],
                    "Description": match[5] or "",
                }
        elif mode == "apt-log":
            match = re.fullmatch(r"([A-Za-z][A-Za-z0-9-]*):\s*(.*)", raw)
            if match:
                fields = {"Clé": match[1], "Valeur": match[2]}
        elif mode == "dpkg-log":
            match = re.fullmatch(r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) (\S+) (.+)", text)
            if match:
                stamp, action, detail = match.groups()
                fields = {"Horodatage": stamp, "État": action, "Détail": detail}
                if action == "status":
                    state, _, detail = detail.partition(" ")
                    fields["Sous-état"] = state
                if action in (
                    "install",
                    "upgrade",
                    "configure",
                    "trigproc",
                    "remove",
                    "purge",
                    "status",
                ):
                    package, _, versions = detail.partition(" ")
                    fields.update({"Clé": package, "Valeur": versions})
        elif mode == "passwd" and len(text.split(":")) == 7:
            values = text.split(":")
            fields = dict(
                zip(
                    ["Utilisateur", "Détail", "UID", "GID", "GECOS", "Dossier personnel", "Shell"],
                    values,
                )
            )
        elif mode == "group" and len(text.split(":")) == 4:
            values = text.split(":")
            fields = dict(zip(["Groupe", "Détail", "GID", "Utilisateur"], values))
        elif mode == "history":
            extended = (
                re.fullmatch(r": (\d+):(\d+);(.*)", raw)
                if _has_report_suffix(stem, "zsh_history")
                else None
            )
            if extended:
                fields = {"Horodatage": extended[1], "Commande": extended[3]}
            elif re.fullmatch(r"#\d{9,}", text):
                history_time = text[1:]
                fields = {"Horodatage": history_time}
            elif text:
                fields = {"Commande": raw, "Horodatage": history_time}
        elif mode == "logs":
            # CatScale copies ordinary Linux log files. Use the same payload
            # schemas as their standalone reader, rather than a narrower second
            # implementation which can lose fields merely at import dispatch.
            fields, declaration = log_decoder.decode(raw)
            if declaration:
                if headers is not None:
                    headers.append({"line": number, "text": raw})
                continue
            if fields:
                fields = enrich(fields, raw)
        if mode == "history" and fields.get("Horodatage"):
            if fields["Horodatage"] != history_epoch:
                history_epoch = fields["Horodatage"]
                history_utc = utc_time(history_epoch, epoch=True)
            fields["Horodatage UTC"] = history_utc
        if not fields and mode in ("text", "systemd"):
            if re.fullmatch(r"\[[^\]]+\]", text):
                section = text[1:-1]
                fields = {"Section": section}
            elif not text.startswith(("#", ";")):
                match = re.match(r"([\w. /()-]+?)\s*[:=]\s*(.*)", text)
                if match:
                    fields = {"Clé": match[1].strip(), "Valeur": match[2], "Section": section}
        yield row(number, raw, fields)
    if block:
        yield row(block[0], "\n".join(block[1]), block[2], block[3])


class LimitReached(ValueError):
    """The reader must stop expanding this input and keep the rows already read."""


@dataclass
class Budget:
    expanded: int = 0
    members: int = 0

    def consume(self, size):
        self.expanded += size
        if self.expanded > MAX_EXPANDED:
            raise LimitReached(
                f"CatScale : limite de données décompressées atteinte ({MAX_EXPANDED:,} octets)"
            )

    def count_member(self):
        check_cancel()
        self.members += 1
        if self.members > MAX_MEMBERS:
            raise LimitReached("CatScale : limite de 100000 fichiers atteinte")


def numbered_lines(stream, budget, encoding=None):
    number = 0
    while True:
        check_cancel()
        raw = stream.readline(MAX_LINE + 1)
        if not raw:
            break
        budget.consume(len(raw))
        number += 1
        if len(raw) > MAX_LINE:
            raise ValueError("CatScale : ligne supérieure à 1 Mio")
        # Surrogate escapes are rendered explicitly; invalid bytes are never silently discarded.
        codec = encoding or ("utf-8-sig" if number == 1 else "utf-8")
        text = raw.decode(codec, errors="backslashreplace")
        if number == 1:
            text = text.removeprefix("\ufeff")
        yield number, text.rstrip("\r\n")


def safe_member(name):
    normalized = name.replace("\\", "/")
    parts = PurePosixPath(normalized).parts
    return (
        bool(parts)
        and not normalized.startswith("/")
        and not re.match(r"^[A-Za-z]:", parts[0])
        and ".." not in parts
    )


class CheckedTarInfo(tarfile.TarInfo):
    @classmethod
    def fromtarfile(cls, archive):
        try:
            return super().fromtarfile(archive)
        except (
            tarfile.InvalidHeaderError,
            tarfile.TruncatedHeaderError,
            tarfile.EmptyHeaderError,
        ) as exc:
            # TarFile.next otherwise suppresses these errors after the first member.
            raise tarfile.ReadError(str(exc)) from exc


def check_tar_end(archive):
    """A complete TAR ends with two zero records, not just the first marker.

    TarFile stops iteration after reading the first one; the second may
    already be in its read-ahead buffer, so check the archive stream itself.
    """
    check_cancel()
    if archive.fileobj.read(tarfile.BLOCKSIZE) != b"\0" * tarfile.BLOCKSIZE:
        raise tarfile.ReadError("Missing second TAR end-of-archive record")
    # Tape-block padding may follow the end markers. A joined transfer can
    # instead contain another complete TAR, including in the read-ahead buffer.
    while block := archive.fileobj.read(64 * 1024):
        check_cancel()
        if block.strip(b"\0"):
            raise tarfile.ReadError("Additional data after the TAR end records was not imported")


class GzipTarStream:
    """Forward-only TAR cursor with a view onto each decoded gzip block."""

    def __init__(self, stream, budget):
        self.stream = stream
        self.budget = budget
        self.block = memoryview(b"")
        self.position = 0

    def tell(self):
        return self.position

    def seekable(self):
        return False

    def seek(self, position):
        if position < self.position:
            raise tarfile.StreamError("seeking backwards is not allowed")
        for _ in self.views(position - self.position):
            pass
        return self.position

    def views(self, size):
        while size > 0:
            check_cancel()
            if not self.block:
                remaining = max(1, MAX_EXPANDED - self.budget.expanded)
                self.block = memoryview(self.stream.read1(min(GZIP_TAR_BLOCK_SIZE, remaining)))
                if not self.block:
                    return
            width = min(size, len(self.block))
            # Charge traversal at the cursor. Read-ahead must leave room for
            # the member reader to account for the bytes it interprets.
            self.budget.consume(width)
            view = self.block[:width]
            self.block = self.block[width:]
            self.position += width
            size -= width
            yield view

    def read(self, size):
        return b"".join(self.views(size))


def parse(source, output, *, label=None, link_target=None, request_password=None, on_progress=None):
    """Write one CSV per family, return outputs and a complete input disposition list.

    Archive paths are evidence labels. TAR members are streamed and nested ZIP
    containers spool anonymously for random access. Links are never followed.
    """
    from fireblade.core.linux_streams import AlignedLines, StrictBlocks, bom_encoding, validate_zip

    source, output = Path(source), Path(output)
    source_family = location(source)[0]
    outputs = {}
    writers = {}
    used = {}
    segments = {}
    allowed_fields = set(HEADERS)
    handles = []
    members = []
    warnings = []
    budget = Budget()
    host, collection = identity(source)
    totals = {"structured": 0, "raw": 0, "inventoried": 0}
    source_stream = None
    source_size = source.stat().st_size if not source.is_symlink() and source.is_file() else 0
    last_progress = 0.0
    progress_fraction = 0.0

    def report_progress(member, *, force=False, fraction=None):
        nonlocal last_progress, progress_fraction
        if on_progress is None:
            return
        now = time.monotonic()
        if not force and now - last_progress < 1:
            return
        if fraction is None:
            position = source_stream.tell() if source_stream is not None else 0
            fraction = 0.8 * min(1.0, position / max(1, source_size))
        progress_fraction = max(progress_fraction, fraction)
        on_progress(progress_fraction, totals["structured"] + totals["raw"], member)
        last_progress = now

    def write(family, row):
        extra = row.keys() - allowed_fields
        if extra:
            raise ValueError(f"Unknown CatScale fields: {sorted(extra)}")
        present = {key for key, value in row.items() if value or value == 0}
        if family not in writers or not present <= used[family]:
            # Start a new schema segment only when a later row introduces a
            # field. Stable families are written directly in their final shape;
            # earlier records are never rewritten on each schema change.
            target = output / ("CatScale — " + family + ".csv")
            previous = writers.get(family)
            available_fields = used.get(family, set()) | present
            if previous is not None:
                target = target.with_suffix(f".segment-{len(segments[family])}")
            fields = [field for field in HEADERS if field in available_fields]
            handle = target.open("x", encoding="utf-8", newline="")
            handles.append(handle)
            writer = csv.writer(handle)
            try:
                writer.writerow(fields)
                if previous is not None:
                    previous[2].close()
            except BaseException:
                handle.close()
                target.unlink(missing_ok=True)
                raise
            if previous is None:
                outputs[family] = dict(csv=str(target), family=family, rows=0)
                segments[family] = []
            used[family] = available_fields
            writers[family] = writer, fields, handle
            segments[family].append((target, fields))
        if row.get("Source"):
            row["Source"] = filesystem_display(row["Source"])
        writer, fields, _handle = writers[family]
        writer.writerow([row.get(field, "") for field in fields])
        outputs[family]["rows"] += 1

    def metadata(entry, category, *, target="", size=None, digest="", detail=""):
        path = entry["path"]
        record_host, record_collection = identity(path)
        row = {
            "Hôte": record_host or host,
            "Collecte": record_collection or collection,
            "Famille": INVENTORY_FAMILY,
            "Type": category,
            "Lecture": "Metadata",
            "Source": path,
            "Chemin": filesystem_display(path.rsplit("!/", 1)[-1]),
            "Cible": filesystem_display(target),
            "Taille": size,
            "SHA256": digest,
            "Détail": detail,
        }
        write(INVENTORY_FAMILY, row)
        entry.update(status="inventoried", kind=category, rows=1)
        if target:
            entry["target"] = target
        if size is not None:
            entry["size"] = size
        if digest:
            entry["sha256"] = digest
        totals["inventoried"] += 1

    def chunks(stream):
        while True:
            check_cancel()
            data = stream.read(1024 * 1024)
            if not data:
                return
            budget.consume(len(data))
            yield data

    def binary_chunks(stream, tar_tail):
        if tar_tail is None:
            yield from chunks(stream)
            return
        cursor, end = tar_tail
        # The member reader may have fetched bytes beyond the signature.
        # Consume those bytes before borrowing directly from the TAR cursor.
        buffered = stream.raw.tell() - stream.tell()
        if buffered:
            data = stream.read(buffered)
            budget.consume(len(data))
            yield data
        for view in cursor.views(end - cursor.tell()):
            budget.consume(len(view))
            yield view
        if cursor.tell() != end:
            raise tarfile.ReadError("unexpected end of data")

    def decompress(stream, suffix):
        if suffix == ".gz":
            return gzip.GzipFile(fileobj=stream)
        if suffix == ".bz2":
            return io.BufferedReader(StrictBlocks(stream, bz2.BZ2Decompressor, "BZip2"))
        if suffix in (".zst", ".zstd"):
            from fireblade.core.linux_streams import StrictZstd

            return io.BufferedReader(StrictZstd(stream))
        if suffix == ".lz4":
            import lz4.frame

            return io.BufferedReader(StrictBlocks(stream, lz4.frame.LZ4FrameDecompressor, "LZ4"))
        from fireblade.core.linux_logs import BoundedLzma

        return io.BufferedReader(BoundedLzma(stream, xz=suffix == ".xz"))

    def rejected(name, path, size, *, regular, special, container_limit):
        reason = None
        if not safe_member(name):
            reason = "Unsafe archive path"
        elif special:
            reason = "Special or sparse archive member"
        elif regular and (
            name.casefold().endswith(archives.SUFFIXES + tuple(COMPRESSIONS))
            or external_archives.detect(b"", name)
        ):
            if size > container_limit:
                reason = f"Archive exceeds the available CatScale expansion limit ({container_limit} bytes)"
        elif size > MAX_MEMBER:
            reason = f"Archived file exceeds the CatScale per-file limit ({MAX_MEMBER} bytes)"
        if reason:
            members.append(dict(path=path, status="skipped", reason=reason))
        return reason is not None

    class Counted:
        def __init__(self, stream):
            self.stream = stream

        def read(self, size):
            check_cancel()
            remaining = max(1, MAX_EXPANDED - budget.expanded)
            data = self.stream.read(remaining if size < 0 else min(size, remaining))
            budget.consume(len(data))
            return data

        def readline(self, size):
            check_cancel()
            data = self.stream.readline(size)
            budget.consume(len(data))
            return data

    def emit_binary(row, entry, path, family, record_host, record_collection, mode):
        from fireblade.core.linux_log_formats import enrich

        row = enrich(row, row.get("Texte brut", ""))
        observed_host = row.get("Hôte", "")
        if observed_host and record_host and observed_host != record_host:
            row["Hôte déclaré"] = observed_host
        row.update(
            {
                "Hôte": record_host or observed_host,
                "Collecte": record_collection,
                "Famille": family,
                "Type": row.get("Format", mode),
                "Source": path,
            }
        )
        write(family, row)
        totals["structured"] += 1
        entry["rows"] += 1
        if entry["rows"] % 4096 == 0:
            report_progress(path)

    def checked_sparse_extents(item):
        if item.size < 0 or len(item.sparse) > MAX_MEMBERS:
            raise ValueError("Invalid sparse extent map")
        extents, previous = [], 0
        for offset, length in item.sparse:
            check_cancel()
            if offset < 0 or length < 0 or offset + length > item.size:
                raise ValueError("Invalid sparse extent map")
            if not length:
                continue
            if offset < previous:
                raise ValueError("Overlapping or unordered sparse extents")
            previous = offset + length
            extents.append((offset, previous))
        return extents

    def sparse_lastlog(archive, item, path, stored, extents):
        """Read only record-aligned extents of a sparse lastlog, not its zero holes."""
        from fireblade.core.linux_logs import binary_rows

        width = 292  # the already-supported glibc LE lastlog format
        if item.size % width:
            raise ValueError("Unsupported sparse lastlog layout")
        intervals = []
        for offset, end_offset in extents:
            start = offset // width * width
            end = (end_offset + width - 1) // width * width
            if intervals and intervals[-1][1] >= start:
                intervals[-1] = (intervals[-1][0], max(intervals[-1][1], end))
            else:
                intervals.append((start, end))
        if sum(end - start for start, end in intervals) > MAX_MEMBER:
            raise ValueError("Sparse lastlog stored records exceed the CatScale per-file budget")

        class Extent:
            def __init__(self, raw, start, end):
                raw.seek(start)
                self.raw, self.remaining = raw, end - start

            def read(self, size):
                block = self.raw.read(min(size, self.remaining))
                self.remaining -= len(block)
                if not block and self.remaining:
                    raise ValueError("Truncated sparse lastlog extent")
                return block

        entry = dict(
            path=path,
            status="pending",
            kind="sparse lastlog",
            size=item.size,
            stored_size=stored,
            rows=0,
            raw_rows=0,
        )
        members.append(entry)
        family = location(path)[0] or source_family or "Collecte CatScale"
        found_host, found_collection = identity(path)
        report_progress(path, force=True)
        try:
            with archive.extractfile(item) as incoming:
                # Use the raw TAR member instead of a read-ahead buffer: physical
                # extents are consumed in order even when logical offsets are huge.
                for start, end in intervals:
                    for row in binary_rows(
                        Counted(Extent(incoming.raw, start, end)), path, start_offset=start
                    ):
                        emit_binary(
                            row,
                            entry,
                            path,
                            family,
                            found_host or host,
                            found_collection or collection,
                            "lastlog",
                        )
            entry.update(
                status="complete" if entry["rows"] else "empty",
                note="Sparse lastlog records decoded from stored extents; zero holes were not expanded",
            )
        except (OperationCancelled, LimitReached):
            raise
        except (OSError, ValueError, tarfile.TarError, EOFError) as exc:
            entry.update(status="error", reason=str(exc))
            warnings.append(path + " : " + str(exc))

    def read_tar(stream, path, suffix, depth):
        compression = TAR_COMPRESSIONS.get(suffix, Path(suffix).suffix)
        with decompress(stream, compression) if compression else nullcontext(stream) as payload:
            gzip_payload = isinstance(payload, gzip.GzipFile)
            # read1 delivers decoded data before a later call checks the gzip
            # footer. The TAR reader can retain complete members on corruption.
            cursor = GzipTarStream(payload, budget) if gzip_payload else None
            with tarfile.open(
                fileobj=cursor if cursor else Counted(payload),
                mode="r:" if cursor else "r|",
                tarinfo=CheckedTarInfo,
            ) as archive:
                for ordinal, item in enumerate(archive, 1):
                    budget.count_member()
                    member_path = path + f"[entry {ordinal}]!/" + item.name
                    link = item.issym() or item.islnk()
                    if item.isdir() and item.name.replace("\\", "/").rstrip("/") == ".":
                        members.append(dict(path=member_path, status="directory", kind="directory"))
                        continue
                    if item.issparse() and safe_member(item.name):
                        # Never materialize a sparse logical address space (which can be hundreds
                        # of GiB). Preserve its location, logical and archived extent sizes.
                        stored = sum(size for _offset, size in item.sparse or ())
                        try:
                            extents = checked_sparse_extents(item)
                        except ValueError as exc:
                            reason = str(exc)
                            entry = dict(path=member_path, stored_size=stored)
                            members.append(entry)
                            metadata(entry, "sparse", size=item.size, detail=reason)
                            entry.update(status="skipped", reason=reason)
                            continue
                        if item.isfile() and item.size <= min(MAX_SMALL_SPARSE, MAX_MEMBER):
                            before = len(members)
                            with archive.extractfile(item) as incoming:
                                read(incoming, member_path, depth + 1)
                            members[before].update(size=item.size, stored_size=stored)
                            continue
                        if item.isfile() and re.fullmatch(
                            r"lastlog(?:[.-].*)?", PurePosixPath(item.name).name.casefold()
                        ):
                            try:
                                sparse_lastlog(archive, item, member_path, stored, extents)
                                continue
                            except (OperationCancelled, LimitReached):
                                raise
                            except ValueError as exc:
                                warnings.append(member_path + " : " + str(exc))
                        reason = f"Sparse file not expanded: {item.size:,} logical bytes, {stored:,} stored bytes"
                        entry = dict(path=member_path, stored_size=stored)
                        members.append(entry)
                        metadata(entry, "sparse", size=item.size, detail=reason)
                        entry.update(status="skipped", reason=reason)
                        continue
                    if rejected(
                        item.name,
                        member_path,
                        item.size,
                        regular=item.isfile(),
                        special=not (item.isdir() or item.isfile() or link) or item.issparse(),
                        # The streaming TAR reader has already charged its read-ahead bytes.
                        container_limit=MAX_EXPANDED,
                    ):
                        continue
                    if item.isdir():
                        members.append(dict(path=member_path, status="directory", kind="directory"))
                    elif link:
                        entry = dict(path=member_path)
                        members.append(entry)
                        metadata(
                            entry, "symlink" if item.issym() else "hardlink", target=item.linkname
                        )
                    elif item.isfile():
                        with archive.extractfile(item) as incoming:
                            tar_tail = (cursor, item.offset_data + item.size) if cursor else None
                            read(incoming, member_path, depth + 1, tar_tail=tar_tail)
                check_tar_end(archive)
            # tar stops at its end marker. Drain the decompressor to check its integrity.
            for _ in chunks(payload):
                pass

    def read_zip(stream, path, depth):
        with (
            SpooledTemporaryFile(max_size=1024 * 1024) if depth else nullcontext(stream) as seekable
        ):
            if depth:
                for block in chunks(stream):
                    seekable.write(block)
                seekable.seek(0)
            validate_zip(seekable, MAX_MEMBERS, 64 * 1024 * 1024)
            with archives.ArchiveZipMembers(
                seekable,
                path,
                request_password,
                check=check_cancel,
                original=None if depth else source,
                consume=budget.consume,
            ) as archive:
                for ordinal, item in enumerate(archive.archive.infolist(), 1):
                    budget.count_member()
                    member_path = path + f"[entry {ordinal}]!/" + item.filename
                    mode = stat.S_IFMT(item.external_attr >> 16) if item.create_system == 3 else 0
                    if rejected(
                        item.filename,
                        member_path,
                        item.file_size,
                        regular=not item.is_dir() and mode in (0, stat.S_IFREG),
                        special=mode not in (0, stat.S_IFDIR, stat.S_IFREG, stat.S_IFLNK),
                        container_limit=MAX_EXPANDED - budget.expanded,
                    ):
                        continue
                    if item.is_dir():
                        members.append(dict(path=member_path, status="directory", kind="directory"))
                        continue
                    try:
                        with archive.open(item) as incoming:
                            if mode == stat.S_IFLNK:
                                target = incoming.read(MAX_LINE + 1)
                                budget.consume(len(target))
                                if len(target) > MAX_LINE:
                                    raise ValueError("Archived link target exceeds 1 MiB")
                                entry = dict(path=member_path)
                                members.append(entry)
                                metadata(
                                    entry,
                                    "symlink",
                                    target=target.decode("utf-8", "backslashreplace"),
                                )
                            else:
                                # Nested ZIPs are charged while spooling. Charge streamed TAR
                                # wrappers at the ZIP layer as well as their expanded TAR contents.
                                if item.filename.casefold().endswith(TAR_SUFFIXES):
                                    incoming = Counted(incoming)
                                read(incoming, member_path, depth + 1)
                    except (OperationCancelled, LimitReached):
                        raise
                    except (OSError, RuntimeError, zipfile.BadZipFile, ValueError) as exc:
                        members.append(
                            dict(
                                path=member_path, status=archive_error_status(exc), reason=str(exc)
                            )
                        )

    def read(stream, path, depth=0, *, tar_tail=None):
        check_cancel()
        report_progress(path, force=True)
        family = location(path)[0] or source_family or "Collecte CatScale"
        entry = dict(path=path, status="pending")
        members.append(entry)
        name = path.casefold()
        found_host, found_collection = identity(path)
        record_host, record_collection = found_host or host, found_collection or collection
        try:
            tar_suffix = next((suffix for suffix in TAR_SUFFIXES if name.endswith(suffix)), None)
            suffix = Path(name).suffix
            # Names are not evidence of a format. A ZIP can have a misleading name,
            # including a TAR suffix; detect it before the named reader has a chance
            # to reject it without ever asking for its password.
            prefix = stream.read(4096)

            class Prefixed:
                def __init__(self):
                    self.prefix = io.BytesIO(prefix)

                def read(self, size=-1):
                    first = self.prefix.read(size)
                    if size < 0:
                        return first + stream.read()
                    return first + stream.read(size - len(first)) if len(first) < size else first

                def readline(self, limit=-1):
                    first = self.prefix.readline(limit)
                    if first.endswith(b"\n") or len(first) == limit:
                        return first
                    return first + stream.readline(limit - len(first) if limit >= 0 else -1)

            incoming = Prefixed()
            content_compression = archives.compression_kind(prefix)
            if depth and external_archives.split_kind(path):
                entry.update(status="unsupported", reason=external_archives.NESTED_VOLUME_REASON)
                return
            volume_kind = None if depth else external_archives.volume_kind(source)
            external_kind = volume_kind or external_archives.detect(prefix, "")
            if (
                not external_kind
                and not tar_suffix
                and suffix not in COMPRESSIONS
                and suffix != ".zip"
                and not prefix.startswith((b"PK\x03\x04", b"PK\x05\x06"))
                and not archives.tar_header(prefix)
                and not content_compression
            ):
                external_kind = external_archives.detect(b"", path)
            if external_kind:
                if depth >= MAX_DEPTH:
                    raise ValueError("Limite de profondeur des archives atteinte")
                with (
                    external_archives.source_path(
                        incoming,
                        budget.consume,
                        check_cancel,
                        original=source if depth == 0 else None,
                    ) as origin,
                    external_archives.volume_source(origin, check_cancel) as local,
                    ExitStack() as decoder_scope,
                ):
                    if external_kind in external_archives.ARCHIVE_KINDS:
                        reader = external_archives.ExternalArchive(
                            local,
                            path,
                            request_password,
                            check_cancel,
                            MAX_MEMBERS - budget.members,
                            kind=external_kind,
                        )
                        archive_members = reader.members()
                        open_member = reader.open
                        if external_kind in ("cab", "7zip"):
                            from fireblade.core import solid_archives

                            # Reuse the two independently verified decoder streams.
                            # Otherwise reopening each member restarts the solid block.
                            open_member = decoder_scope.enter_context(
                                solid_archives.open_members(
                                    reader,
                                    archive_members,
                                    MAX_EXPANDED - budget.expanded,
                                    archives._safe,
                                )
                            )
                        for ordinal, member in enumerate(archive_members, 1):
                            budget.count_member()
                            member_path = path + f"[entry {ordinal}]!/" + member.name
                            if rejected(
                                member.name,
                                member_path,
                                member.size,
                                regular=member.regular,
                                special=not (member.regular or member.directory),
                                container_limit=MAX_EXPANDED - budget.expanded,
                            ):
                                continue
                            if member.directory:
                                members.append(
                                    dict(path=member_path, status="directory", kind="directory")
                                )
                                continue
                            try:
                                # Count the decoder's work even if the next reader
                                # rejects the member before consuming all of it.
                                budget.consume(member.size)
                                with open_member(member) as child:
                                    read(child, member_path, depth + 1)
                            except (OperationCancelled, LimitReached):
                                raise
                            except (OSError, ValueError, RuntimeError) as exc:
                                members.append(
                                    dict(
                                        path=member_path,
                                        status=archive_error_status(exc),
                                        reason=str(exc),
                                    )
                                )
                    else:
                        with external_archives.decrypted(
                            local,
                            external_kind,
                            path,
                            request_password,
                            MAX_EXPANDED - budget.expanded,
                            check_cancel,
                        ) as child:
                            child.seek(0, 2)
                            budget.consume(child.tell())
                            child.seek(0)
                            budget.count_member()
                            read(
                                child, path + "!/" + external_archives.decoded_name(path), depth + 1
                            )
                        if external_kind == "openssl":
                            entry["note"] = (
                                "OpenSSL enc is unauthenticated; verify the decrypted payload against the acquisition checksum"
                            )
                            warnings.append(entry["note"])
                entry["status"] = "archive"
                return
            if (
                prefix.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08"))
                and suffix not in archives.ZIP_DOCUMENT_SUFFIXES
            ):
                tar_suffix, suffix = None, ".zip"
            elif archives.tar_header(prefix, named=tar_suffix == ".tar"):
                tar_suffix = ".tar"
            elif content_compression:
                compression = {
                    "gzip": ".gz",
                    "bzip2": ".bz2",
                    "xz": ".xz",
                    "lzma": ".lzma",
                    "zstd": ".zst",
                    "lz4": ".lz4",
                }[content_compression]
                if tar_suffix:
                    tar_suffix = ".tar" + compression
                else:
                    tar_suffix = None
                    suffix = compression
            if tar_suffix or suffix in COMPRESSIONS or suffix == ".zip":
                if depth >= MAX_DEPTH:
                    raise ValueError("Limite de profondeur des archives atteinte")
                if tar_suffix:
                    read_tar(incoming, path, tar_suffix, depth)
                elif suffix == ".zip":
                    if depth == 0:
                        stream.seek(0)
                        read_zip(stream, path, depth)
                    else:
                        read_zip(incoming, path, depth)
                else:
                    name = PurePosixPath(path.replace("\\", "/")).name
                    with decompress(incoming, suffix) as decoded:
                        budget.count_member()
                        original_suffix = Path(name.casefold()).suffix
                        leaf = (
                            name[: -len(original_suffix)]
                            if original_suffix in COMPRESSIONS
                            else name + ".decompressed"
                        )
                        read(decoded, path + "!/" + leaf, depth + 1)
                entry["status"] = "archive"
                return
            # Peek without assuming seek support on streamed tar members.
            mode = kind(path)
            if mode == "text" and family == "Journaux et connexions":
                mode = "logs"
            encoding = bom_encoding(prefix)
            from fireblade.core import linux_logs

            is_journal = prefix.startswith(b"LPKSHHRH")
            is_export = prefix.startswith((b"__CURSOR=", b"__REALTIME_TIMESTAMP="))
            if is_journal or is_export:
                # Only a plain native journal can reuse the selected regular
                # source. Archived/decompressed streams and export envelopes
                # still finish their verified spool before any row is decoded.
                entry.update(
                    kind="systemd journal" if is_journal else "Journal export", rows=0, raw_rows=0
                )
                direct_journal = (
                    is_journal
                    and depth == 0
                    and stream is source_stream
                    and stream.seekable()
                    and stat.S_ISREG(os.fstat(stream.fileno()).st_mode)
                )
                with (
                    nullcontext(stream)
                    if direct_journal
                    else SpooledTemporaryFile(max_size=1024 * 1024)
                ) as spool:
                    if direct_journal:
                        # Account for the complete physical source, including
                        # unreferenced padding, exactly as the former copy did.
                        spool.seek(0, os.SEEK_END)
                        budget.consume(spool.tell())
                    else:
                        for data in chunks(incoming):
                            spool.write(data)
                            report_progress(path)
                    spool.seek(0)
                    decoder = linux_logs.journal_rows if is_journal else linux_logs.export_rows
                    for row in decoder(spool):
                        budget.consume(len(row.get("Texte brut", "").encode("utf-8")))
                        emit_binary(row, entry, path, family, record_host, record_collection, mode)
                if is_journal:
                    entry["note"] = (
                        "Journal objects decoded; internal seals and hashes not verified"
                    )
                entry["status"] = "complete" if entry["rows"] else "empty"
                return
            binary_name = linux_logs.plain_name(path)
            is_login_log = re.fullmatch(r"(?:utmp|wtmp|btmp|lastlog)(?:[.-].*)?", binary_name)
            is_accounting = re.fullmatch(r"(?:pacct|acct)(?:[.-].*)?", binary_name)
            lastlog = binary_name.startswith("lastlog")
            # A short, opaque file merely named wtmp needn't be a glibc
            # record. For a recognizable record header, however, report a
            # truncated first record as a reading error, not complete metadata.
            plausible_login = (
                len(prefix) >= (292 if lastlog else 384)
                or (lastlog and len(prefix) >= 4)
                or (not lastlog and len(prefix) >= 2 and int.from_bytes(prefix[:2], "little") <= 9)
            )
            if is_login_log and b"\0" in prefix and not encoding and plausible_login:
                entry.update(kind="Linux login accounting", rows=0, raw_rows=0)
                sparse = (
                    linux_logs.sparse_lastlog_file_rows(stream, path, budget.consume)
                    if depth == 0 and lastlog
                    else None
                )
                if sparse is None:
                    binary_records = linux_logs.binary_rows(Counted(incoming), path)
                else:
                    binary_records, sizes = sparse
                    entry.update(kind="sparse lastlog", **sizes)
                for row in binary_records:
                    emit_binary(row, entry, path, family, record_host, record_collection, mode)
                entry["status"] = "complete" if entry["rows"] else "empty"
                return
            if is_accounting and b"\0" in prefix and not encoding:
                entry.update(kind="Linux process accounting", rows=0, raw_rows=0)
                for row in linux_logs.accounting_rows(Counted(incoming)):
                    emit_binary(row, entry, path, family, record_host, record_collection, mode)
                entry["status"] = "complete" if entry["rows"] else "empty"
                return
            if b"\0" in prefix and not encoding and mode != "head-blocks":
                digest = hashlib.sha256(prefix)
                size = len(prefix)
                budget.consume(size)
                for data in binary_chunks(stream, tar_tail):
                    digest.update(data)
                    size += len(data)
                metadata(entry, "binary", size=size, digest=digest.hexdigest())
                return

            total = raw_count = 0
            headers = []
            lines = AlignedLines(incoming, encoding) if encoding else incoming
            for row in records(
                numbered_lines(lines, budget, encoding), path, warnings, headers=headers, mode=mode
            ):
                observed_host = row.get("Hôte", "")
                if observed_host and record_host and observed_host != record_host:
                    row["Hôte déclaré"] = observed_host
                row.update(
                    {
                        "Hôte": record_host or observed_host,
                        "Collecte": record_collection,
                        "Famille": family,
                        "Type": mode,
                        "Source": path,
                    }
                )
                write(family, row)
                total += 1
                raw = is_raw(row)
                totals["raw" if raw else "structured"] += 1
                raw_count += raw
                entry.update(rows=total, raw_rows=raw_count)
                if total % 4096 == 0:
                    report_progress(path)
            entry.update(status="complete" if total else "empty", rows=total, raw_rows=raw_count)
            if headers:
                entry["headers"] = headers
        except (OperationCancelled, LimitReached):
            raise
        except (
            OSError,
            ValueError,
            tarfile.TarError,
            zipfile.BadZipFile,
            lzma.LZMAError,
            ZstdError,
            RuntimeError,
            zlib.error,
            EOFError,
        ) as exc:
            entry.update(status=archive_error_status(exc), reason=str(exc))
            warnings.append(path + " : " + str(exc))

    path = label or str(source)
    try:
        budget.count_member()
        if link_target is None and source.is_symlink():
            link_target = os.readlink(source)
        if link_target is not None:
            entry = dict(path=path)
            members.append(entry)
            metadata(entry, "symlink", target=link_target)
        else:
            with (
                external_archives.password_cache(request_password) as request_password,
                source.open("rb") as stream,
            ):
                source_stream = stream
                read(stream, path)
                source_stream = None
    except LimitReached as exc:
        pending = [member for member in members if member["status"] == "pending"]
        if not pending:
            pending = [dict(path=path)]
            members.extend(pending)
        for member in pending[:-1]:
            member["status"] = "partial"
        pending[-1].update(status="error", reason=str(exc))
        warnings.append(pending[-1]["path"] + " : " + str(exc))
    finally:
        for handle in handles:
            handle.close()
    # Consolidate only families whose schema grew. Every segment is streamed
    # once, in source order, with the final canonical union of nonempty fields.
    compacted = 0
    row_total = sum(item["rows"] for item in outputs.values())
    report_progress("Preparing CatScale tables", force=True, fraction=0.8)
    for family, item in outputs.items():
        check_cancel()
        if len(segments[family]) == 1:
            compacted += item["rows"]
            continue
        target = Path(item["csv"])
        compact = target.with_suffix(".compact")
        fields = [field for field in HEADERS if field in used[family]]
        earlier = segments[family][:-1]
        final_segment, final_columns = segments[family][-1]
        family_end = compacted + item["rows"]
        header = io.StringIO(newline="")
        csv.writer(header).writerow(fields)
        header_text = header.getvalue()
        with compact.open("x", encoding="utf-8", newline="") as outgoing:
            outgoing.write(header_text)
            for segment, columns in earlier:
                positions = {field: index for index, field in enumerate(columns)}
                indices = [positions.get(field) for field in fields]
                with segment.open(encoding="utf-8", newline="") as incoming:
                    reader = _segment_records(incoming)
                    next(reader)
                    for row in reader:
                        check_cancel()
                        outgoing.write(
                            ",".join(row[index] if index is not None else "" for index in indices)
                            + "\r\n"
                        )
                        compacted += 1
                        if compacted % 4096 == 0:
                            report_progress(
                                "Preparing CatScale tables",
                                fraction=0.8 + 0.2 * compacted / max(1, row_total),
                            )
            # The final segment already has the canonical schema. Copy its
            # generated UTF-8 records verbatim, including quoted multiline cells.
            outgoing.flush()
            header_bytes = header_text.encode("utf-8")
            with final_segment.open("rb") as incoming:
                if final_columns != fields or incoming.read(len(header_bytes)) != header_bytes:
                    raise ValueError("Invalid final CatScale table segment header")
                size = os.fstat(incoming.fileno()).st_size - len(header_bytes)
                copied = 0
                while copied < size:
                    check_cancel()
                    block = incoming.read(min(size - copied, 1024 * 1024))
                    if not block:
                        raise ValueError("CatScale table segment was truncated")
                    outgoing.buffer.write(block)
                    copied += len(block)
                    approximate = compacted + (family_end - compacted) * copied / max(1, size)
                    report_progress(
                        "Preparing CatScale tables",
                        fraction=0.8 + 0.2 * approximate / max(1, row_total),
                    )
                if size < 0 or incoming.read(1):
                    raise ValueError("CatScale table segment length changed")
            compacted = family_end
        compact.replace(target)
        for segment, _columns in segments[family][1:]:
            segment.unlink()
    report_progress("CatScale tables ready", force=True, fraction=1.0)
    if totals["raw"]:
        warnings.append(
            str(totals["raw"]) + " ligne(s) conservée(s) en lecture brute (colonne Lecture)"
        )
    skipped = sum(entry["status"] in UNREAD_STATUSES for entry in members)
    if skipped:
        warnings.append(str(skipped) + " entrée(s) non parsée(s) ; consulter le détail CatScale")
    return dict(outputs=list(outputs.values()), members=members, warnings=warnings, **totals)
