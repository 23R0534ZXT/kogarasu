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
import zipfile
import zlib
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from tempfile import SpooledTemporaryFile

from fireblade.core import archives
from fireblade.core.errors import OperationCancelled, job_cancelled
from fireblade.core.protected_zip import ZipMembers

COLLECTION_ROOTS = frozenset(("catscale_out", "fsecure-out", "fsecure_out"))
INVENTORY_FAMILY = "Inventaire des fichiers CatScale"
UNREAD_STATUSES = frozenset(("skipped", "unsupported", "error"))
TAR_SUFFIXES = tuple(suffix for suffix in archives.SUFFIXES if suffix != ".zip")
COMPRESSIONS = frozenset((".gz", ".xz", ".lzma", ".bz2"))
TAR_COMPRESSIONS = {
    ".tgz": ".gz",
    ".txz": ".xz",
    ".tbz2": ".bz2",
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
]
MAX_LINE = 1024 * 1024
MAX_MEMBER = 256 * 1024 * 1024
MAX_EXPANDED = archives.MAX_BYTES
MAX_MEMBERS = 100000
MAX_DEPTH = archives.MAX_DEPTH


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


def kind(path):
    name = PurePosixPath(str(path).replace("\\", "/")).name.casefold()
    if name in ("eipp.log", "history.log") and "/apt/" in str(path).lower().replace("\\", "/"):
        return "apt-log"
    if re.fullmatch(r"dpkg\.log(?:\.\d+)?", name):
        return "dpkg-log"
    for token, label in [
        ("processes-", "processes"),
        ("process-details", "proc-status"),
        ("processhashes", "hashes"),
        ("hashes", "hashes"),
        ("module-sha1", "hashes"),
        ("binhashes", "hashes"),
        ("exec-perm-files", "hashes"),
        ("ss-anepo", "ss"),
        ("netstat-", "netstat"),
        ("lsof-", "lsof"),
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
        if token in name:
            return label
    if name in ("passwd", "shadow", "group"):
        return name
    if "links" in name:
        return "links"
    if location(path)[0] == "Journaux et connexions":
        return "logs"
    return "text"


def endpoint(value):
    if ":" not in value:
        return value, ""
    address, port = value.rsplit(":", 1)
    return address.strip("[]"), port


def records(lines, path, warnings, *, headers=None):
    """Yield physical line references and parsed fields; failed matches remain raw."""
    mode = kind(path)
    columns = None
    section = ""
    owner = ""
    block = None
    history_time = ""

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
                    "Commande" if "cmdline" in str(path) else "Valeur": raw.replace("\0", " ␀ "),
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
                with_protocol = values[0].lower() in (
                    "tcp",
                    "udp",
                    "u_str",
                    "u_dgr",
                    "raw",
                    "nl",
                    "p_raw",
                    "dccp",
                    "sctp",
                )
                offset = 1 if with_protocol else 0
                if (
                    len(values) >= offset + 5
                    and values[offset + 1].isdigit()
                    and values[offset + 2].isdigit()
                ):
                    local, lp = endpoint(values[offset + 3])
                    remote, rp = endpoint(values[offset + 4])
                    fields = {
                        "Protocole": values[0] if with_protocol else "",
                        "État": values[offset],
                        "Adresse locale": local,
                        "Port local": lp,
                        "Adresse distante": remote,
                        "Port distant": rp,
                        "Détail": " ".join(values[offset + 5 :]),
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
            match = re.fullmatch(r"(\\?)([0-9a-fA-F]{40}|[0-9a-fA-F]{64}) [ *](.*)", text)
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
            match = re.fullmatch(r"([a-z]{2}\S?)\s+(\S+)\s+(\S+)\s+(\S+)(?:\s+(.*))?", text)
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
            if re.fullmatch(r"#\d{9,}", text):
                history_time = text[1:]
                fields = {"Horodatage": history_time}
            elif text:
                fields = {"Commande": raw, "Horodatage": history_time}
        elif mode == "logs":
            match = re.match(
                r"(?P<date>\w{3}\s+\d{1,2}\s+\d\d:\d\d:\d\d|\d{4}-\d\d-\d\dT\S+)\s+(?P<host>\S+)\s+(?P<proc>[^\s:\[]+)(?:\[(?P<pid>\d+)\])?:\s?(?P<msg>.*)",
                text,
            )
            if match:
                fields = {
                    "Horodatage": match["date"],
                    "Processus": match["proc"],
                    "PID": match["pid"] or "",
                    "Détail": match["msg"],
                    "Hôte": match["host"],
                }
            elif text.startswith("type=") and "msg=audit(" in text:
                fields = {"Détail": text}
                for key, target in [
                    ("pid", "PID"),
                    ("ppid", "PPID"),
                    ("uid", "UID"),
                    ("exe", "Chemin"),
                    ("comm", "Processus"),
                ]:
                    match = re.search(r"\b" + key + r'=("[^"]*"|\S+)', text)
                    if match:
                        fields[target] = match[1].strip('"')
                match = re.search(r"msg=audit\(([^:]+):", text)
                if match:
                    fields["Horodatage"] = match[1]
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
        and not any(p == ".." or ":" in p for p in parts)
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


def parse(source, output, *, label=None, link_target=None, request_password=None):
    """Write one CSV per family, return outputs and a complete input disposition list.

    Archive paths are evidence labels. TAR members are streamed and nested ZIP
    containers spool anonymously for random access. Links are never followed.
    """
    from fireblade.core.linux_streams import AlignedLines, StrictBlocks, bom_encoding, validate_zip

    csv.field_size_limit(2**31 - 1)
    source, output = Path(source), Path(output)
    outputs = {}
    writers = {}
    used = {}
    handles = []
    members = []
    warnings = []
    budget = Budget()
    host, collection = identity(source)
    totals = {"structured": 0, "raw": 0, "inventoried": 0}

    def write(family, row):
        if family not in writers:
            target = output / ("CatScale — " + family + ".csv")
            handle = target.open("x", encoding="utf-8", newline="")
            handles.append(handle)
            writer = csv.DictWriter(handle, HEADERS)
            writer.writeheader()
            writers[family] = writer
            outputs[family] = dict(csv=str(target), family=family, rows=0)
            used[family] = set()
        writers[family].writerow(row)
        outputs[family]["rows"] += 1
        used[family].update(key for key, value in row.items() if value or value == 0)

    def metadata(entry, category, *, target="", size=None, digest=""):
        path = entry["path"]
        record_host, record_collection = identity(path)
        row = {
            "Hôte": record_host or host,
            "Collecte": record_collection or collection,
            "Famille": INVENTORY_FAMILY,
            "Type": category,
            "Lecture": "Metadata",
            "Source": path,
            "Chemin": path.rsplit("!/", 1)[-1],
            "Cible": target,
            "Taille": size,
            "SHA256": digest,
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

    def decompress(stream, suffix):
        if suffix == ".gz":
            return gzip.GzipFile(fileobj=stream)
        if suffix == ".bz2":
            return io.BufferedReader(StrictBlocks(stream, bz2.BZ2Decompressor, "BZip2"))
        from fireblade.core.linux_logs import BoundedLzma

        return io.BufferedReader(BoundedLzma(stream, xz=suffix == ".xz"))

    def rejected(name, path, size, *, regular, special, container_limit):
        reason = None
        if not safe_member(name):
            reason = "Unsafe archive path"
        elif special:
            reason = "Special or sparse archive member"
        elif regular and name.casefold().endswith(archives.SUFFIXES):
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
            data = self.stream.read(size)
            budget.consume(len(data))
            return data

    def read_tar(stream, path, suffix, depth):
        compression = TAR_COMPRESSIONS.get(suffix, Path(suffix).suffix)
        with decompress(stream, compression) if compression else nullcontext(stream) as payload:
            with tarfile.open(
                fileobj=Counted(payload), mode="r|", tarinfo=CheckedTarInfo
            ) as archive:
                for ordinal, item in enumerate(archive, 1):
                    budget.count_member()
                    member_path = path + f"[entry {ordinal}]!/" + item.name
                    link = item.issym() or item.islnk()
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
                    if link:
                        entry = dict(path=member_path)
                        members.append(entry)
                        metadata(
                            entry, "symlink" if item.issym() else "hardlink", target=item.linkname
                        )
                    elif item.isfile():
                        with archive.extractfile(item) as incoming:
                            read(incoming, member_path, depth + 1)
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
            with ZipMembers(seekable, path, request_password) as archive:
                for ordinal, item in enumerate(archive.archive.infolist(), 1):
                    budget.count_member()
                    member_path = path + f"[entry {ordinal}]!/" + item.filename
                    mode = stat.S_IFMT(item.external_attr >> 16) if item.create_system == 3 else 0
                    if (
                        rejected(
                            item.filename,
                            member_path,
                            item.file_size,
                            regular=not item.is_dir() and mode in (0, stat.S_IFREG),
                            special=mode not in (0, stat.S_IFDIR, stat.S_IFREG, stat.S_IFLNK),
                            container_limit=MAX_EXPANDED - budget.expanded,
                        )
                        or item.is_dir()
                    ):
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
                        members.append(dict(path=member_path, status="error", reason=str(exc)))

    def read(stream, path, depth=0):
        check_cancel()
        family = location(path)[0] or "Collecte CatScale"
        entry = dict(path=path, status="pending")
        members.append(entry)
        name = path.casefold()
        found_host, found_collection = identity(path)
        record_host, record_collection = found_host or host, found_collection or collection
        try:
            tar_suffix = next((suffix for suffix in TAR_SUFFIXES if name.endswith(suffix)), None)
            suffix = Path(name).suffix
            if tar_suffix or suffix in COMPRESSIONS or suffix == ".zip":
                if depth >= MAX_DEPTH:
                    raise ValueError("Limite de profondeur des archives atteinte")
                if tar_suffix:
                    read_tar(stream, path, tar_suffix, depth)
                elif suffix == ".zip":
                    read_zip(stream, path, depth)
                else:
                    name = PurePosixPath(path.replace("\\", "/")).name
                    with decompress(stream, suffix) as incoming:
                        budget.count_member()
                        read(incoming, path + "!/" + name[: -len(suffix)], depth + 1)
                entry["status"] = "archive"
                return
            # Peek without assuming seek support on streamed tar members.
            prefix = stream.read(4096)
            mode = kind(path)
            encoding = bom_encoding(prefix)
            if b"\0" in prefix and not encoding and mode != "head-blocks":
                digest = hashlib.sha256(prefix)
                size = len(prefix)
                budget.consume(size)
                for data in chunks(stream):
                    digest.update(data)
                    size += len(data)
                metadata(entry, "binary", size=size, digest=digest.hexdigest())
                return

            class Prefixed:
                def __init__(self):
                    self.prefix = io.BytesIO(prefix)

                def read(self, size):
                    first = self.prefix.read(size)
                    return first + stream.read(size - len(first)) if len(first) < size else first

                def readline(self, limit):
                    first = self.prefix.readline(limit)
                    if first.endswith(b"\n") or len(first) == limit:
                        return first
                    return first + stream.readline(limit - len(first))

            total = raw_count = 0
            headers = []
            incoming = Prefixed()
            lines = AlignedLines(incoming, encoding) if encoding else incoming
            for row in records(
                numbered_lines(lines, budget, encoding), path, warnings, headers=headers
            ):
                row.update(
                    {
                        "Hôte": record_host or row.get("Hôte", ""),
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
            zlib.error,
            EOFError,
        ) as exc:
            entry.update(status="error", reason=str(exc))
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
            with source.open("rb") as stream:
                read(stream, path)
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
    # Remove entirely empty fields using a disk-backed second pass, so each
    # family's grid shows relevant columns without loading the CSV into memory.
    for family, item in outputs.items():
        target = Path(item["csv"])
        compact = target.with_suffix(".compact")
        with (
            target.open(encoding="utf-8", newline="") as incoming,
            compact.open("x", encoding="utf-8", newline="") as outgoing,
        ):
            reader = csv.reader(incoming)
            header = next(reader)
            indices = [index for index, field in enumerate(header) if field in used[family]]
            writer = csv.writer(outgoing)
            writer.writerow([header[index] for index in indices])
            for row in reader:
                check_cancel()
                writer.writerow([row[index] for index in indices])
        compact.replace(target)
    if totals["raw"]:
        warnings.append(
            str(totals["raw"]) + " ligne(s) conservée(s) en lecture brute (colonne Lecture)"
        )
    skipped = sum(entry["status"] in UNREAD_STATUSES for entry in members)
    if skipped:
        warnings.append(str(skipped) + " entrée(s) non parsée(s) ; consulter le détail CatScale")
    return dict(outputs=list(outputs.values()), members=members, warnings=warnings, **totals)
