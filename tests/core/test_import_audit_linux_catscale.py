"""Independent CatScale fixture oracles: each family and nested file disposition."""

import csv
import gzip
import hashlib
import io
import json
import lzma
import shutil
import stat
import struct
import subprocess
import tarfile
import threading
import zipfile
from pathlib import Path

import pytest

from fireblade.core import catscale
from fireblade.core.errors import OperationCancelled, cancellation_scope

COLLECTION = "20240207-0910"
HOST = "laboratory"
ROOT = "catscale_out"
PREFIX = "laboratory-20240207-0910-"


# Each fixture carries its expected mode, every emitted raw physical record and
# its literal selected fields; no collector scripts or host data are executed.
MATRIX = [
    (
        f"Process_and_Network/{PREFIX}processes-ef.txt",
        "Processus et réseau",
        "processes",
        "UID PID PPID C STIME TTY TIME CMD\nlucie 513 1 0 09:10 ? 00:02 /usr/bin/date -u\n",
        [
            (
                2,
                2,
                "lucie 513 1 0 09:10 ? 00:02 /usr/bin/date -u",
                {
                    "Utilisateur": "lucie",
                    "PID": "513",
                    "PPID": "1",
                    "Horodatage": "09:10",
                    "Commande": "/usr/bin/date -u",
                },
            )
        ],
        [{"line": 1, "text": "UID PID PPID C STIME TTY TIME CMD"}],
    ),
    (
        f"Process_and_Network/{PREFIX}lsof-anP.txt",
        "Processus et réseau",
        "lsof",
        "COMMAND PID USER FD TYPE DEVICE SIZE/OFF NODE NAME\nmonitor 513 lucie 3r REG 8,1 120 202 /home/lucie/a b.txt\n",
        [
            (
                2,
                2,
                "monitor 513 lucie 3r REG 8,1 120 202 /home/lucie/a b.txt",
                {
                    "Commande": "monitor",
                    "PID": "513",
                    "Utilisateur": "lucie",
                    "Chemin": "/home/lucie/a b.txt",
                },
            )
        ],
        [{"line": 1, "text": "COMMAND PID USER FD TYPE DEVICE SIZE/OFF NODE NAME"}],
    ),
    (
        f"Process_and_Network/{PREFIX}ss-anepo.txt",
        "Processus et réseau",
        "ss",
        'Netid State Recv-Q Send-Q Local Address:Port Peer Address:Port Process\ntcp ESTAB 0 0 [2001:db8::5]:443 [2001:db8::6]:41234 users:(("monitor",pid=513,fd=7))\n',
        [
            (
                2,
                2,
                'tcp ESTAB 0 0 [2001:db8::5]:443 [2001:db8::6]:41234 users:(("monitor",pid=513,fd=7))',
                {
                    "Protocole": "tcp",
                    "État": "ESTAB",
                    "Adresse locale": "2001:db8::5",
                    "Port local": "443",
                    "Adresse distante": "2001:db8::6",
                    "Port distant": "41234",
                    "PID": "513",
                    "Détail": 'users:(("monitor",pid=513,fd=7))',
                },
            )
        ],
        [
            {
                "line": 1,
                "text": "Netid State Recv-Q Send-Q Local Address:Port Peer Address:Port Process",
            }
        ],
    ),
    (
        f"Process_and_Network/{PREFIX}netstat-antup.txt",
        "Processus et réseau",
        "netstat",
        "tcp 0 0 192.0.2.5:443 192.0.2.6:41234 ESTABLISHED 513/monitor\n",
        [
            (
                1,
                1,
                "tcp 0 0 192.0.2.5:443 192.0.2.6:41234 ESTABLISHED 513/monitor",
                {
                    "Protocole": "tcp",
                    "État": "ESTABLISHED",
                    "PID": "513",
                    "Processus": "monitor",
                    "Adresse locale": "192.0.2.5",
                    "Port local": "443",
                    "Adresse distante": "192.0.2.6",
                    "Port distant": "41234",
                },
            )
        ],
        [],
    ),
    (
        f"Process_and_Network/{PREFIX}process-details.txt",
        "Processus et réseau",
        "proc-status",
        "Name:\tmonitor\nState:\tS (sleeping)\nPid:\t513\nPPid:\t1\nUid:\t1001 1001 1001 1001\n\nName:\tprinter\nPid:\t514\n",
        [
            (
                1,
                6,
                "Name:\tmonitor\nState:\tS (sleeping)\nPid:\t513\nPPid:\t1\nUid:\t1001 1001 1001 1001\n",
                {
                    "Processus": "monitor",
                    "État": "S (sleeping)",
                    "PID": "513",
                    "PPID": "1",
                    "UID": "1001 1001 1001 1001",
                },
            ),
            (7, 8, "Name:\tprinter\nPid:\t514", {"Processus": "printer", "PID": "514", "PPID": ""}),
        ],
        [],
    ),
    (
        f"Process_and_Network/{PREFIX}processhashes.txt",
        "Processus et réseau",
        "hashes",
        "a9993e364706816aba3e25717850c26c9cd0d89d  /proc/513/exe\nba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad */home/lucie/file\n",
        [
            (
                1,
                1,
                "a9993e364706816aba3e25717850c26c9cd0d89d  /proc/513/exe",
                {"SHA1": "a9993e364706816aba3e25717850c26c9cd0d89d", "Chemin": "/proc/513/exe"},
            ),
            (
                2,
                2,
                "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad */home/lucie/file",
                {
                    "SHA256": "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
                    "Chemin": "/home/lucie/file",
                },
            ),
        ],
        [],
    ),
    (
        f"Process_and_Network/{PREFIX}process-exe-links.txt",
        "Processus et réseau",
        "links",
        "lrwxrwxrwx 1 lucie lucie 0 Feb 7 09:10 /proc/513/exe -> /usr/bin/date\n",
        [
            (
                1,
                1,
                "lrwxrwxrwx 1 lucie lucie 0 Feb 7 09:10 /proc/513/exe -> /usr/bin/date",
                {"PID": "513", "Chemin": "/proc/513/exe", "Cible": "/usr/bin/date"},
            )
        ],
        [],
    ),
    (
        f"Process_and_Network/{PREFIX}PROCESS-CMDLINE.txt",
        "Processus et réseau",
        "head-blocks",
        "==> /proc/513/cmdline <==\n/usr/bin/date\x00-u\x00\n",
        [
            (1, 1, "==> /proc/513/cmdline <==", {"Chemin": "/proc/513/cmdline"}),
            (
                2,
                2,
                "/usr/bin/date\x00-u\x00",
                {"PID": "513", "Chemin": "/proc/513/cmdline", "Commande": "/usr/bin/date ␀ -u ␀ "},
            ),
        ],
        [],
    ),
    (
        f"Process_and_Network/{PREFIX}process-environment.txt",
        "Processus et réseau",
        "head-blocks",
        "==> /proc/513/environ <==\nLANG=C\x00PATH=/usr/bin\x00\n",
        [
            (1, 1, "==> /proc/513/environ <==", {"Chemin": "/proc/513/environ"}),
            (
                2,
                2,
                "LANG=C\x00PATH=/usr/bin\x00",
                {"PID": "513", "Valeur": "LANG=C ␀ PATH=/usr/bin ␀ "},
            ),
        ],
        [],
    ),
    (
        f"Misc/{PREFIX}full-timeline.csv",
        "Fichiers et chronologie",
        "timeline",
        "Inode,Links,Path,Atime,Mtime,Ctime,Btime,User,Group,Mode,Size\n42,1,/home/lucie/a,b,2024-02-07,2024-02-06,2024-02-05,-,lucie,users,-rw-r--r--,15\n",
        [
            (
                2,
                2,
                "42,1,/home/lucie/a,b,2024-02-07,2024-02-06,2024-02-05,-,lucie,users,-rw-r--r--,15",
                {
                    "Inode": "42",
                    "Liens": "1",
                    "Chemin": "/home/lucie/a,b",
                    "Dernier accès": "2024-02-07",
                    "Dernière modification": "2024-02-06",
                    "Changement métadonnées": "2024-02-05",
                    "Création": "-",
                    "Utilisateur": "lucie",
                    "Groupe": "users",
                    "Permissions": "-rw-r--r--",
                    "Taille": "15",
                },
            )
        ],
        [{"line": 1, "text": "Inode,Links,Path,Atime,Mtime,Ctime,Btime,User,Group,Mode,Size"}],
    ),
    (
        f"Persistence/{PREFIX}cron-tab-list.txt",
        "Persistance",
        "cron",
        "lucie\n15 9 * * 1 /usr/bin/date -u\n@reboot /usr/bin/printf welcome\nENDOFUSERCRON\n",
        [
            (1, 1, "lucie", {"Utilisateur": "lucie", "Détail": "Début de crontab"}),
            (
                2,
                2,
                "15 9 * * 1 /usr/bin/date -u",
                {
                    "Utilisateur": "lucie",
                    "Planification": "15 9 * * 1",
                    "Commande": "/usr/bin/date -u",
                },
            ),
            (
                3,
                3,
                "@reboot /usr/bin/printf welcome",
                {
                    "Utilisateur": "lucie",
                    "Planification": "@reboot",
                    "Commande": "/usr/bin/printf welcome",
                },
            ),
            (4, 4, "ENDOFUSERCRON", {"Détail": "Fin de crontab", "Utilisateur": ""}),
        ],
        [],
    ),
    (
        f"Persistence/{PREFIX}systemctl_service_status.txt",
        "Persistance",
        "services",
        "● example.service loaded active running Example service\n",
        [
            (
                1,
                1,
                "● example.service loaded active running Example service",
                {
                    "Service": "example.service",
                    "Chargement": "loaded",
                    "État": "active",
                    "Sous-état": "running",
                    "Description": "Example service",
                },
            )
        ],
        [],
    ),
    (
        f"Persistence/{PREFIX}systemctl_all.txt",
        "Persistance",
        "unit-files",
        "example.timer enabled enabled\n",
        [
            (
                1,
                1,
                "example.timer enabled enabled",
                {"Service": "example.timer", "État": "enabled", "Détail": "enabled"},
            )
        ],
        [],
    ),
    (
        f"Persistence/{PREFIX}persistence-systemdlist.txt",
        "Persistance",
        "systemd",
        "[Unit]\nDescription=Example timer job\n[Service]\nExecStart=/usr/bin/date -u\n",
        [
            (1, 1, "[Unit]", {"Section": "Unit"}),
            (
                2,
                2,
                "Description=Example timer job",
                {"Section": "Unit", "Clé": "Description", "Valeur": "Example timer job"},
            ),
            (3, 3, "[Service]", {"Section": "Service"}),
            (
                4,
                4,
                "ExecStart=/usr/bin/date -u",
                {"Section": "Service", "Clé": "ExecStart", "Valeur": "/usr/bin/date -u"},
            ),
        ],
        [],
    ),
    (
        "User_Files/home/lucie/passwd",
        "Utilisateurs",
        "passwd",
        "lucie:x:1001:1002:Lucie:/home/lucie:/bin/bash\n",
        [
            (
                1,
                1,
                "lucie:x:1001:1002:Lucie:/home/lucie:/bin/bash",
                {
                    "Utilisateur": "lucie",
                    "UID": "1001",
                    "GID": "1002",
                    "GECOS": "Lucie",
                    "Dossier personnel": "/home/lucie",
                    "Shell": "/bin/bash",
                },
            )
        ],
        [],
    ),
    (
        "System_Info/etc/group",
        "Système",
        "group",
        "users:x:1002:lucie,olivier\n",
        [
            (
                1,
                1,
                "users:x:1002:lucie,olivier",
                {"Groupe": "users", "GID": "1002", "Utilisateur": "lucie,olivier"},
            )
        ],
        [],
    ),
    (
        "User_Files/home/lucie/.bash_history",
        "Utilisateurs",
        "history",
        "#1707297011\n/usr/bin/date -u\n",
        [
            (1, 1, "#1707297011", {"Horodatage": "1707297011"}),
            (
                2,
                2,
                "/usr/bin/date -u",
                {"Horodatage": "1707297011", "Commande": "/usr/bin/date -u"},
            ),
        ],
        [],
    ),
    (
        "User_Files/home/lucie/.zsh_history",
        "Utilisateurs",
        "history",
        ": 1707297011:2;/usr/bin/date -u\n",
        [
            (
                1,
                1,
                ": 1707297011:2;/usr/bin/date -u",
                {"Horodatage": "1707297011", "Commande": "/usr/bin/date -u"},
            )
        ],
        [],
    ),
    (
        f"System_Info/{PREFIX}deb-package-verify.txt",
        "Système",
        "dpkg-verify",
        "missing     /usr/share/doc/example/README\n??5?????? c /etc/example.conf\n",
        [
            (
                1,
                1,
                "missing     /usr/share/doc/example/README",
                {"État": "missing", "Chemin": "/usr/share/doc/example/README"},
            ),
            (
                2,
                2,
                "??5?????? c /etc/example.conf",
                {"État": "??5??????", "Type de fichier": "c", "Chemin": "/etc/example.conf"},
            ),
        ],
        [],
    ),
    (
        f"System_Info/{PREFIX}deb-packages.txt",
        "Système",
        "dpkg-list",
        "ii  tzdata  2024a  all  Time zones\niU  example  1.2  amd64  Example unpacked\n",
        [
            (
                1,
                1,
                "ii  tzdata  2024a  all  Time zones",
                {
                    "État": "ii",
                    "Clé": "tzdata",
                    "Valeur": "2024a",
                    "Architecture": "all",
                    "Description": "Time zones",
                },
            ),
            (
                2,
                2,
                "iU  example  1.2  amd64  Example unpacked",
                {
                    "État": "iU",
                    "Clé": "example",
                    "Valeur": "1.2",
                    "Architecture": "amd64",
                    "Description": "Example unpacked",
                },
            ),
        ],
        [],
    ),
    (
        "Logs/var/log/dpkg.log.1",
        "Journaux et connexions",
        "dpkg-log",
        "2024-02-07 09:10:11 upgrade tzdata:all 2023c 2024a\n2024-02-07 09:10:12 status installed tzdata:all 2024a\n",
        [
            (
                1,
                1,
                "2024-02-07 09:10:11 upgrade tzdata:all 2023c 2024a",
                {
                    "Horodatage": "2024-02-07 09:10:11",
                    "État": "upgrade",
                    "Clé": "tzdata:all",
                    "Valeur": "2023c 2024a",
                },
            ),
            (
                2,
                2,
                "2024-02-07 09:10:12 status installed tzdata:all 2024a",
                {
                    "Horodatage": "2024-02-07 09:10:12",
                    "État": "status",
                    "Sous-état": "installed",
                    "Clé": "tzdata:all",
                    "Valeur": "2024a",
                },
            ),
        ],
        [],
    ),
    (
        "Logs/var/log/apt/history.log",
        "Journaux et connexions",
        "apt-log",
        "Start-Date: 2024-02-07  09:10:11\nCommandline: apt install tzdata\n",
        [
            (
                1,
                1,
                "Start-Date: 2024-02-07  09:10:11",
                {"Clé": "Start-Date", "Valeur": "2024-02-07  09:10:11"},
            ),
            (
                2,
                2,
                "Commandline: apt install tzdata",
                {"Clé": "Commandline", "Valeur": "apt install tzdata"},
            ),
        ],
        [],
    ),
    (
        "Logs/var/log/auth.log",
        "Journaux et connexions",
        "logs",
        "Feb  7 09:10:11 declared-host sshd[513]: Accepted publickey for lucie from 192.0.2.4 port 43210 ssh2\n",
        [
            (
                1,
                1,
                "Feb  7 09:10:11 declared-host sshd[513]: Accepted publickey for lucie from 192.0.2.4 port 43210 ssh2",
                {
                    "Format": "Syslog",
                    "Horodatage": "Feb  7 09:10:11",
                    "Hôte déclaré": "declared-host",
                    "PID": "513",
                    "Processus": "sshd",
                    "Utilisateur": "lucie",
                    "Adresse distante": "192.0.2.4",
                    "Port distant": "43210",
                },
            )
        ],
        [],
    ),
    (
        "Logs/var/log/audit/audit.log",
        "Journaux et connexions",
        "logs",
        'node=declared-host type=SYSCALL msg=audit(1707297011.123:77): pid=513 ppid=1 uid=1001 comm="date" exe=2F7573722F62696E2F64617465\n',
        [
            (
                1,
                1,
                'node=declared-host type=SYSCALL msg=audit(1707297011.123:77): pid=513 ppid=1 uid=1001 comm="date" exe=2F7573722F62696E2F64617465',
                {
                    "Format": "Linux audit",
                    "Hôte déclaré": "declared-host",
                    "Horodatage": "1707297011.123",
                    "Horodatage UTC": "2024-02-07T09:10:11.123000+00:00",
                    "Événement": "77",
                    "PID": "513",
                    "PPID": "1",
                    "UID": "1001",
                    "Processus": "date",
                    "Chemin": "/usr/bin/date",
                    "Clé de corrélation": "declared-host|1707297011.123:77",
                },
            )
        ],
        [],
    ),
    (
        "Logs/var/log/nginx/access.log",
        "Journaux et connexions",
        "logs",
        '192.0.2.7 - lucie [07/Feb/2024:09:10:11 +0100] "GET /index HTTP/1.1" 200 12\n',
        [
            (
                1,
                1,
                '192.0.2.7 - lucie [07/Feb/2024:09:10:11 +0100] "GET /index HTTP/1.1" 200 12',
                {
                    "Format": "HTTP access",
                    "Horodatage UTC": "2024-02-07T08:10:11+00:00",
                    "Méthode": "GET",
                    "Chemin": "/index",
                    "Statut": "200",
                    "Octets": "12",
                    "Utilisateur": "lucie",
                    "Adresse distante": "192.0.2.7",
                },
            )
        ],
        [],
    ),
    (
        "Logs/var/log/journal.log",
        "Journaux et connexions",
        "logs",
        '{"__REALTIME_TIMESTAMP":"1707297011123456","_HOSTNAME":"declared-host","_PID":"513","MESSAGE":"completed","_COMM":"monitor"}\n',
        [
            (
                1,
                1,
                '{"__REALTIME_TIMESTAMP":"1707297011123456","_HOSTNAME":"declared-host","_PID":"513","MESSAGE":"completed","_COMM":"monitor"}',
                {
                    "Format": "JSON Lines",
                    "Horodatage UTC": "2024-02-07T09:10:11.123456+00:00",
                    "Hôte déclaré": "declared-host",
                    "PID": "513",
                    "Processus": "monitor",
                    "Détail": "completed",
                },
            )
        ],
        [],
    ),
    (
        f"System_Info/{PREFIX}release.txt",
        "Système",
        "text",
        "NAME=Debian\nVERSION: 12\n",
        [
            (1, 1, "NAME=Debian", {"Clé": "NAME", "Valeur": "Debian"}),
            (2, 2, "VERSION: 12", {"Clé": "VERSION", "Valeur": "12"}),
        ],
        [],
    ),
    *[
        (
            f"{family}/{PREFIX}{family.lower()}-info.txt",
            "Conteneurs et virtualisation",
            "text",
            "Containers: 2\n",
            [(1, 1, "Containers: 2", {"Clé": "Containers", "Valeur": "2"})],
            [],
        )
        for family in ("Docker", "Podman", "Virsh")
    ],
]


def read_report(report):
    rows = []
    for item in report["outputs"]:
        with Path(item["csv"]).open(encoding="utf-8", newline="") as stream:
            values = list(csv.DictReader(stream))
        assert len(values) == item["rows"]
        rows.extend(values)
    assert len(rows) == report["structured"] + report["raw"] + report["inventoried"]
    return rows


@pytest.mark.parametrize(
    "relative,family,mode,content,expected,headers",
    MATRIX,
    ids=[item[0].split("/")[-1].replace(PREFIX, "") for item in MATRIX],
)
def test_catscale_exact_per_file_family_oracle(
    tmp_path, relative, family, mode, content, expected, headers
):
    source = tmp_path / ROOT / relative
    source.parent.mkdir(parents=True)
    from fireblade.core.collection import identify

    # Actual extracted-folder dispatch, independent of the supplied report label.
    # A file under this collector tree must be owned by the appropriate reader.

    data = content.encode()
    source.write_bytes(data)
    assert identify(source) == ["CatScale"]
    label = f"acquisition.zip!/laboratory-20240207-0910/{ROOT}/{relative}"
    output = tmp_path / "out"
    output.mkdir()
    report = catscale.parse(source, output, label=label)
    rows = read_report(report)
    assert len(rows) == len(expected)
    assert report["raw"] == 0 and report["structured"] == len(expected)
    assert len(report["outputs"]) == 1 and report["outputs"][0]["family"] == family
    member = report["members"][0]
    assert member["status"] == "complete" and member["path"] == label
    assert member["rows"] == len(expected) and member["raw_rows"] == 0
    assert member.get("headers", []) == headers
    for row, (start, end, raw, fields) in zip(rows, expected):
        assert row["Type"] == mode and row["Famille"] == family and row["Lecture"] == "Structured"
        assert row["Hôte"] == HOST and row["Collecte"] == COLLECTION and row["Source"] == label
        assert row["Ligne"] == str(start) and row["Fin de ligne"] == str(end)
        assert row["Texte brut"] == raw
        assert {key: row.get(key, "") for key in fields} == fields
    assert hashlib.sha256(source.read_bytes()).digest() == hashlib.sha256(data).digest()


def add_tar(archive, path, data=b"", kind=None, target=""):
    member = tarfile.TarInfo(path)
    member.size = len(data)
    if kind is not None:
        member.type = kind
        member.linkname = target
    archive.addfile(member, io.BytesIO(data))


def test_nested_catscale_archives_exact_families_member_paths_and_hash(tmp_path):
    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("empty/", b"")
        archive.writestr("binary", b"\x00\x01\x02\x7f")
        link = zipfile.ZipInfo("notes-link")
        link.create_system = 3
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        archive.writestr(link, "notes.txt")
        archive.writestr("notes.txt", "Name: Debian\n")
        archive.writestr("auth.log.xz", lzma.compress(b"Feb  7 09:10:11 lab app[513]: complete\n"))
    outer = tmp_path / "catscale_laboratory-20240207-0910.tar.gz"
    with tarfile.open(outer, "w:gz") as archive:
        add_tar(archive, f"{ROOT}/Logs", kind=tarfile.DIRTYPE)
        add_tar(archive, f"{ROOT}/Logs/nested.zip", inner.getvalue())
        add_tar(archive, f"{ROOT}/System_Info/empty.txt")
        add_tar(
            archive,
            f"{ROOT}/System_Info/alias",
            kind=tarfile.LNKTYPE,
            target=f"{ROOT}/Logs/nested.zip",
        )
        add_tar(archive, f"{ROOT}/System_Info/unknown.txt", b"unmatched \xff\n")
        add_tar(archive, f"{ROOT}/Docker/service.txt", b"Containers: 1\n")
    original = hashlib.sha256(outer.read_bytes()).digest()
    output = tmp_path / "out"
    output.mkdir()
    report = catscale.parse(outer, output)
    rows = read_report(report)
    root = str(outer)
    nested = root + "[entry 2]!/" + ROOT + "/Logs/nested.zip"
    assert [(m["path"], m["status"]) for m in report["members"]] == [
        (root, "archive"),
        (root + "[entry 1]!/" + ROOT + "/Logs", "directory"),
        (nested, "archive"),
        (nested + "[entry 1]!/empty/", "directory"),
        (nested + "[entry 2]!/binary", "inventoried"),
        (nested + "[entry 3]!/notes-link", "inventoried"),
        (nested + "[entry 4]!/notes.txt", "complete"),
        (nested + "[entry 5]!/auth.log.xz", "archive"),
        (nested + "[entry 5]!/auth.log.xz!/auth.log", "complete"),
        (root + "[entry 3]!/" + ROOT + "/System_Info/empty.txt", "empty"),
        (root + "[entry 4]!/" + ROOT + "/System_Info/alias", "inventoried"),
        (root + "[entry 5]!/" + ROOT + "/System_Info/unknown.txt", "complete"),
        (root + "[entry 6]!/" + ROOT + "/Docker/service.txt", "complete"),
    ]
    assert report["structured"] == 2  # auth and container; notes under Logs is unknown raw
    assert report["raw"] == 2 and report["inventoried"] == 3
    binary = next(row for row in rows if row["Type"] == "binary")
    assert binary["Taille"] == "4"
    assert binary["SHA256"] == hashlib.sha256(b"\x00\x01\x02\x7f").hexdigest()
    assert next(row for row in rows if row["Type"] == "symlink")["Cible"] == "notes.txt"
    assert (
        next(row for row in rows if row["Type"] == "hardlink")["Cible"] == f"{ROOT}/Logs/nested.zip"
    )
    raw_rows = [row["Texte brut"] for row in rows if row["Lecture"] == "Raw"]
    assert raw_rows == ["Name: Debian", r"unmatched \xff"]
    assert hashlib.sha256(outer.read_bytes()).digest() == original


def test_catscale_truncated_tar_reports_error_without_discarding_read_record(tmp_path):
    original = io.BytesIO()
    with tarfile.open(fileobj=original, mode="w") as archive:
        add_tar(archive, f"{ROOT}/System_Info/notes.txt", b"Name: lab\n")
    source = tmp_path / "catscale_laboratory-20240207-0910.tar"
    # Header + body record + one (rather than two) zero EOF record.
    source.write_bytes(original.getvalue()[:1536])
    digest = hashlib.sha256(source.read_bytes()).digest()
    output = tmp_path / "out"
    output.mkdir()
    report = catscale.parse(source, output)
    [row] = read_report(report)
    assert row["Clé"] == "Name" and row["Valeur"] == "lab"
    assert report["members"][0]["status"] == "error"
    assert report["members"][1]["status"] == "complete"
    assert report["warnings"] and report["structured"] == 1
    assert hashlib.sha256(source.read_bytes()).digest() == digest


def test_native_gnu_sparse_lastlog_archive_reads_records_at_original_uids(tmp_path):
    tar = shutil.which("tar")
    if tar is None or "GNU tar" not in subprocess.check_output([tar, "--version"], text=True):
        pytest.skip("GNU tar is needed to create native sparse fixture")
    root = tmp_path / "tree" / "catscale_out" / "Logs"
    root.mkdir(parents=True)
    lastlog = root / "lastlog"
    uid1, uid2 = 2, 20000
    payload1 = struct.pack("<i", 1707297011) + b"tty1".ljust(32, b"\0") + b"node1".ljust(256, b"\0")
    payload2 = struct.pack("<i", 1707297012) + b"tty2".ljust(32, b"\0") + b"node2".ljust(256, b"\0")
    with lastlog.open("wb") as stream:
        stream.seek(uid1 * 292)
        stream.write(payload1)
        stream.seek(uid2 * 292)
        stream.write(payload2)
    if lastlog.stat().st_blocks * 512 >= lastlog.stat().st_size // 4:
        pytest.skip("Filesystem does not preserve the sparse fixture")
    archive = tmp_path / "catscale_laboratory-20240207-0910.tar"
    subprocess.run(
        [
            tar,
            "--format=gnu",
            "--sparse",
            "-cf",
            str(archive),
            "-C",
            str(tmp_path / "tree"),
            "catscale_out",
        ],
        check=True,
    )
    before = hashlib.sha256(archive.read_bytes()).digest()
    assert archive.stat().st_size < 64 * 1024
    output = tmp_path / "out"
    output.mkdir()
    report = catscale.parse(archive, output)
    rows = read_report(report)
    assert [r["UID"] for r in rows] == ["2", "20000"]
    assert [r["Offset"] for r in rows] == ["584", "5840000"]
    assert [r["Texte brut"] for r in rows] == [payload1.hex(), payload2.hex()]
    assert [r["Horodatage"] for r in rows] == [
        "2024-02-07T09:10:11+00:00",
        "2024-02-07T09:10:12+00:00",
    ]
    assert [r["Hôte déclaré"] for r in rows] == ["node1", "node2"]
    member = report["members"][-1]
    assert member["kind"] == "sparse lastlog" and member["status"] == "complete"
    assert member["size"] == lastlog.stat().st_size and member["stored_size"] < member["size"] // 4
    assert report["structured"] == 2 and report["raw"] == report["inventoried"] == 0
    assert hashlib.sha256(archive.read_bytes()).digest() == before


def test_catscale_journal_export_and_process_accounting_use_native_reader(tmp_path):
    # Both formats are natively supported Linux records, even in a collected Logs folder.
    journal = b"__CURSOR=test\n__REALTIME_TIMESTAMP=1707297011123456\n_HOSTNAME=declared-host\n_PID=513\nMESSAGE=ready\n\n"
    acct = (
        struct.pack("BB", 0, 3)
        + struct.pack("<H6If8H", 7, 0, 1001, 1002, 513, 1, 1707297011, 1.25, *range(8))
        + b"date".ljust(16, b"\0")
    )
    source = tmp_path / "catscale_laboratory-20240207-0910.tar"
    with tarfile.open(source, "w") as archive:
        add_tar(archive, f"{ROOT}/Logs/journal-export", journal)
        add_tar(archive, f"{ROOT}/Logs/pacct.1.gz", gzip.compress(acct))
        add_tar(archive, f"{ROOT}/Logs/wtmp", b"\x07" + b"\x00" * 18)  # ordinary truncated record
    digest = hashlib.sha256(source.read_bytes()).digest()
    output = tmp_path / "out"
    output.mkdir()
    report = catscale.parse(source, output)
    rows = read_report(report)
    assert report["structured"] == 2 and report["raw"] == report["inventoried"] == 0
    assert [r["Format"] for r in rows] == ["Journal export", "Linux acct_v3"]
    assert rows[0]["Horodatage UTC"] == "2024-02-07T09:10:11.123456+00:00"
    assert rows[0]["PID"] == "513" and rows[0]["Hôte déclaré"] == "declared-host"
    assert rows[1]["Horodatage UTC"] == "2024-02-07T09:10:11+00:00"
    assert rows[1]["PID"] == "513" and rows[1]["UID"] == "1001" and rows[1]["Commande"] == "date"
    assert json.loads(rows[1]["Champs"])["elapsed_seconds"] == 1.25
    assert [m["status"] for m in report["members"]] == [
        "archive",
        "complete",
        "archive",
        "complete",
        "error",
    ]
    assert hashlib.sha256(source.read_bytes()).digest() == digest


def test_catscale_magic_compression_without_filename_suffix(tmp_path):
    source = tmp_path / "catscale_out" / "System_Info" / "release.txt"
    source.parent.mkdir(parents=True)
    text = b"NAME=Debian\n"
    source.write_bytes(lzma.compress(text, format=lzma.FORMAT_ALONE))
    output = tmp_path / "out"
    output.mkdir()
    result = catscale.parse(source, output)
    [row] = read_report(result)
    assert [m["status"] for m in result["members"]] == ["archive", "complete"]
    assert row["Clé"] == "NAME" and row["Valeur"] == "Debian"
    assert row["Source"].startswith(str(source) + "!/")


def test_catscale_cancel_during_member_read_stops_next_member(tmp_path):
    source = tmp_path / "catscale_laboratory-20240207-0910.tar"
    with tarfile.open(source, "w") as archive:
        add_tar(archive, f"{ROOT}/System_Info/first.txt", b"NAME=Debian\n")
        add_tar(archive, f"{ROOT}/System_Info/second.txt", b"NAME=Other\n")
    digest = hashlib.sha256(source.read_bytes()).digest()
    output = tmp_path / "out"
    output.mkdir()
    cancellation = threading.Event()
    progress = []

    def on_progress(fraction, emitted, member):
        progress.append((fraction, emitted, member))
        if member.endswith("second.txt"):
            cancellation.set()

    with cancellation_scope(cancellation), pytest.raises(OperationCancelled):
        catscale.parse(source, output, on_progress=on_progress)
    assert any(member.endswith("second.txt") and count == 1 for _, count, member in progress)
    with next(output.glob("*.csv")).open(encoding="utf-8", newline="") as stream:
        [row] = list(csv.DictReader(stream))
    assert row["Valeur"] == "Debian"
    assert hashlib.sha256(source.read_bytes()).digest() == digest


@pytest.mark.parametrize("schema", ["zeek", "w3c"])
def test_catscale_schema_driven_log_preserves_declarations_and_actual_events(tmp_path, schema):
    if schema == "zeek":
        declarations = [
            "#separator \\x09",
            "#fields\tts\tid.orig_h\tid.orig_p\tid.resp_h\tid.resp_p\tproto",
        ]
        data = "1707297011.125\t192.0.2.4\t41000\t198.51.100.8\t443\ttcp"
        expected = {
            "Format": "Zeek TSV",
            "Horodatage": "1707297011.125",
            "Horodatage UTC": "2024-02-07T09:10:11.125000+00:00",
            "Adresse source": "192.0.2.4",
            "Port source": "41000",
            "Adresse destination": "198.51.100.8",
            "Port destination": "443",
            "Protocole": "tcp",
        }
    else:
        declarations = [
            "#Software: Example HTTP",
            "#Version: 1.0",
            "#Fields: date time c-ip cs-method cs-uri-stem sc-status",
        ]
        data = "2024-02-07 09:10:11 192.0.2.6 GET /index 200"
        expected = {
            "Format": "W3C extended",
            "Horodatage": "2024-02-07 09:10:11",
            "Adresse distante": "192.0.2.6",
            "Méthode": "GET",
            "Chemin": "/index",
            "Statut": "200",
        }
    source = tmp_path / "catscale_out" / "Logs" / f"{schema}.log"
    source.parent.mkdir(parents=True)
    source.write_text("\n".join([*declarations, data]) + "\n", encoding="utf-8")
    out = tmp_path / "out"
    out.mkdir()
    report = catscale.parse(source, out)
    [row] = read_report(report)
    assert report["structured"] == 1 and report["raw"] == 0
    assert row["Texte brut"] == data and row["Ligne"] == str(len(declarations) + 1)
    assert {key: row[key] for key in expected} == expected
    assert report["members"][0]["headers"] == [
        {"line": i, "text": line} for i, line in enumerate(declarations, 1)
    ]


@pytest.mark.parametrize("reader_name", ["linux", "catscale"])
def test_extracted_sparse_lastlog_uses_stored_record_extents_not_zero_filled_holes(
    tmp_path, monkeypatch, reader_name
):
    from fireblade.core import linux_logs

    # Sparse ordinary records at two UIDs. The physical data fits in 64 KiB;
    # the logical zero-filled address space is several MB.
    source = tmp_path / "catscale_out" / "Logs" / "lastlog"
    source.parent.mkdir(parents=True)
    prefix = (
        struct.pack("<i", 1707297011)
        + b"tty1".ljust(32, b"\0")
        + b"workstation-a".ljust(256, b"\0")
    )
    suffix = (
        struct.pack("<i", 1707297012)
        + b"tty2".ljust(32, b"\0")
        + b"workstation-b".ljust(256, b"\0")
    )
    with source.open("wb") as stream:
        stream.seek(2 * 292)
        stream.write(prefix)
        stream.seek(20000 * 292)
        stream.write(suffix)
    import os

    if not all(hasattr(os, flag) for flag in ("SEEK_DATA", "SEEK_HOLE")) or not hasattr(
        source.stat(), "st_blocks"
    ):
        pytest.skip("Sparse extent API is unavailable")
    with source.open("rb", buffering=0) as stream:
        try:
            hole = os.lseek(stream.fileno(), 0, os.SEEK_HOLE)
        except OSError:
            pytest.skip("Filesystem does not support sparse extent queries")
    if source.stat().st_blocks * 512 >= 64 * 1024 or hole >= source.stat().st_size:
        pytest.skip("Filesystem does not expose fixture holes")
    before = hashlib.sha256(source.read_bytes()).digest()
    output = tmp_path / "out"
    output.mkdir()
    if reader_name == "linux":
        reader = linux_logs.parse
        monkeypatch.setattr(linux_logs, "MAX_EXPANDED", 64 * 1024)
    else:
        reader = catscale.parse
        monkeypatch.setattr(catscale, "MAX_EXPANDED", 64 * 1024)
    report = reader(source, output)
    assert report["structured"] == 2 and report["raw"] == 0
    assert report["members"][0]["status"] == "complete"
    rows = []
    for item in report["outputs"]:
        with Path(item["csv"]).open(encoding="utf-8", newline="") as stream:
            rows += list(csv.DictReader(stream))
    assert [r["UID"] for r in rows] == ["2", "20000"]
    assert [r["Offset"] for r in rows] == ["584", "5840000"]
    assert [r["Texte brut"] for r in rows] == [prefix.hex(), suffix.hex()]
    assert hashlib.sha256(source.read_bytes()).digest() == before


@pytest.mark.parametrize("suffix", ["tar.zst", "tar.zstd", "tzst", "tar.lz4", "tbz", "tbz2"])
def test_catscale_named_tar_aliases_preserve_direct_member_receipt(tmp_path, suffix):
    import bz2

    import lz4.frame
    import zstandard

    payload = io.BytesIO()
    with tarfile.open(fileobj=payload, mode="w") as archive:
        add_tar(archive, "catscale_out/System_Info/release.txt", b"NAME=Debian\n")
    compress = (
        bz2.compress
        if suffix in ("tbz", "tbz2")
        else lz4.frame.compress
        if suffix == "tar.lz4"
        else zstandard.ZstdCompressor().compress
    )
    source = tmp_path / ("catscale_laboratory-20240207-0910." + suffix)
    source.write_bytes(compress(payload.getvalue()))
    out = tmp_path / "out"
    out.mkdir()
    assert catscale.recognized(source)
    result = catscale.parse(source, out)
    [row] = read_report(result)
    assert [(m["path"], m["status"]) for m in result["members"]] == [
        (str(source), "archive"),
        (str(source) + "[entry 1]!/catscale_out/System_Info/release.txt", "complete"),
    ]
    assert row["Clé"] == "NAME" and row["Valeur"] == "Debian" and row["Hôte"] == HOST
    assert row["Source"] == result["members"][1]["path"]


def test_shadow_and_unknown_data_remain_raw_or_inventoried_without_guessing_schema(tmp_path):
    # A disabled demo account only; no real password hashes or data.
    source = tmp_path / "catscale_out" / "System_Info" / "etc" / "shadow"
    source.parent.mkdir(parents=True)
    raw = "demo:!:19700:0:99999:7:::"
    source.write_text(raw + "\n", encoding="utf-8")
    out = tmp_path / "out"
    out.mkdir()
    report = catscale.parse(source, out)
    assert report["structured"] == 0 and report["raw"] == 1
    [row] = read_report(report)
    assert row["Type"] == "shadow" and row["Lecture"] == "Raw" and row["Texte brut"] == raw


@pytest.mark.parametrize("route", ["file", "archive"])
def test_catscale_sudo_and_audit_keep_working_directory_fields(tmp_path, route):
    sudo = (
        "Feb  7 09:10:11 lab sudo: lucie : TTY=pts/1 ; PWD=/home/lucie ; "
        "USER=root ; COMMAND=/usr/bin/printf ready"
    )
    audit = 'node=lab type=CWD msg=audit(1707297012.125:77): cwd="/home/lucie/projects"'
    data = (sudo + "\n" + audit + "\n").encode()
    relative = "catscale_out/Logs/var/log/auth.log"
    if route == "file":
        source = tmp_path / relative
        source.parent.mkdir(parents=True)
        source.write_bytes(data)
        label = str(source)
    else:
        source = tmp_path / "catscale_laboratory-20240207-0910.tar.gz"
        with tarfile.open(source, "w:gz") as archive:
            add_tar(archive, relative, data)
        label = f"{source}[entry 1]!/{relative}"
    digest = hashlib.sha256(source.read_bytes()).digest()
    output = tmp_path / "out"
    output.mkdir()

    report = catscale.parse(source, output)

    assert report["structured"] == 2 and report["raw"] == 0
    assert report["warnings"] == [] and report["members"][-1]["status"] == "complete"
    assert report["members"][-1]["rows"] == 2
    rows = read_report(report)
    assert [row["Texte brut"] for row in rows] == [sudo, audit]
    assert [row["Dossier"] for row in rows] == ["/home/lucie", "/home/lucie/projects"]
    assert [row["Source"] for row in rows] == [label, label]
    assert rows[0]["Commande"] == "/usr/bin/printf ready"
    assert rows[0]["Utilisateur"] == "lucie" and rows[0]["Utilisateur cible"] == "root"
    assert rows[1]["Horodatage UTC"] == "2024-02-07T09:10:12.125000+00:00"
    assert rows[1]["Clé de corrélation"] == "lab|1707297012.125:77"
    assert hashlib.sha256(source.read_bytes()).digest() == digest
