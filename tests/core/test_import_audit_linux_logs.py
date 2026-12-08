"""Independent import oracles for ordinary Linux log inputs (0.16.4 audit).

Tests specify literal source records, expected fields, byte positions and
dispositions; they do not use parser helpers to calculate expected answers.
"""

import bz2
import csv
import gzip
import hashlib
import io
import json
import lzma
import struct
import tarfile
import threading
import zipfile
from pathlib import Path

import lz4.block
import lz4.frame
import pytest
import zstandard

from fireblade.core import linux_logs, linux_slices
from fireblade.core.errors import OperationCancelled, cancellation_scope
from fireblade.core.parse_pool import ParsePool


def read_rows(report):
    rows = []
    for item in report["outputs"]:
        with Path(item["csv"]).open(encoding="utf-8", newline="") as stream:
            result = list(csv.DictReader(stream))
        assert len(result) == item["rows"]
        rows += result
    return rows


def parse_file(tmp_path, data, filename="syslog", **kwargs):
    source = tmp_path / filename
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(data)
    output = tmp_path / "result"
    output.mkdir()
    digest = hashlib.sha256(data).hexdigest()
    report = linux_logs.parse(source, output, **kwargs)
    assert hashlib.sha256(source.read_bytes()).hexdigest() == digest
    rows = read_rows(report)
    assert sum(m.get("rows", 0) for m in report["members"]) == len(rows)
    assert sum(m.get("raw_rows", 0) for m in report["members"]) == report["raw"]
    assert report["structured"] == sum(row["Lecture"] == "Structured" for row in rows)
    return report, rows, source


TEXT_CASES = [
    (
        "Feb  7 09:10:11 workstation sshd[321]: Accepted publickey for lucie from 192.0.2.11 port 43210 ssh2",
        {
            "Format": "Syslog",
            "Horodatage": "Feb  7 09:10:11",
            "Hôte": "workstation",
            "Processus": "sshd",
            "PID": "321",
            "Événement": "SSH Accepted",
            "Utilisateur": "lucie",
            "Statut": "Accepted",
            "Adresse distante": "192.0.2.11",
            "Port distant": "43210",
            "Horodatage UTC": "",
        },
    ),
    (
        "2024-02-07T09:10:11.123456789+02:00 workstation sshd[322]: Failed password for invalid user guest from 2001:db8::11 port 43122 ssh2",
        {
            "Format": "Syslog",
            "Horodatage UTC": "2024-02-07T07:10:11.123456789+00:00",
            "Utilisateur": "guest",
            "Adresse distante": "2001:db8::11",
            "Port distant": "43122",
            "Événement": "SSH Failed",
        },
    ),
    (
        '<34>1 2024-02-07T09:10:12Z lab monitor 0123 ID47 [meta@32473 note="hello \\] world"][more n="2"] ready',
        {
            "Format": "Syslog RFC5424",
            "Horodatage": "2024-02-07T09:10:12Z",
            "Horodatage UTC": "2024-02-07T09:10:12+00:00",
            "Hôte": "lab",
            "PID": "0123",
            "Processus": "monitor",
            "Événement": "ID47",
            "Détail": "ready",
            "Champs": '{"priority":"34","version":"1","structured_data":"[meta@32473 note=\\"hello \\\\] world\\"][more n=\\"2\\"]"}',
        },
    ),
    (
        "<13>1 - localhost worker - - -",
        {
            "Format": "Syslog RFC5424",
            "Horodatage": "-",
            "Horodatage UTC": "",
            "PID": "-",
            "Détail": "",
            "Champs": '{"priority":"13","version":"1","structured_data":"-"}',
        },
    ),
    (
        "Feb  7 09:10:13 lab sudo: lucie : TTY=pts/1 ; PWD=/home/lucie ; USER=root ; COMMAND=/usr/bin/printf ready",
        {
            "Format": "Syslog",
            "Utilisateur": "lucie",
            "Utilisateur cible": "root",
            "Dossier": "/home/lucie",
            "Commande": "/usr/bin/printf ready",
            "Événement": "sudo",
            "Horodatage UTC": "",
        },
    ),
    (
        "Feb  7 09:10:14 lab CRON[513]: (lucie) CMD (/usr/bin/date)",
        {
            "Format": "Syslog",
            "PID": "513",
            "Processus": "CRON",
            "Détail": "(lucie) CMD (/usr/bin/date)",
        },
    ),
    (
        "Feb  7 09:10:15 lab systemd[1]: Started example.service.",
        {
            "Format": "Syslog",
            "PID": "1",
            "Processus": "systemd",
            "Détail": "Started example.service.",
        },
    ),
    (
        'node=lab type=SYSCALL msg=audit(1707297011.123:77): pid=513 ppid=1 uid=1001 auid=1001 comm="date" exe="/usr/bin/date"',
        {
            "Format": "Linux audit",
            "Hôte": "lab",
            "PID": "513",
            "PPID": "1",
            "UID": "1001",
            "Utilisateur": "1001",
            "Processus": "date",
            "Chemin": "/usr/bin/date",
            "Horodatage": "1707297011.123",
            "Horodatage UTC": "2024-02-07T09:10:11.123000+00:00",
            "Événement": "77",
            "Clé de corrélation": "lab|1707297011.123:77",
        },
    ),
    (
        "node=lab type=PROCTITLE msg=audit(1707297011.123:77): proctitle=64617465002D75",
        {
            "Format": "Linux audit",
            "Commande": "date ␀ -u",
            "Événement": "77",
            "Clé de corrélation": "lab|1707297011.123:77",
        },
    ),
    (
        "Feb  7 09:10:16 lab kernel: [UFW ALLOW] IN=eth0 OUT= SRC=192.0.2.10 DST=198.51.100.6 SPT=40000 DPT=443 PROTO=TCP",
        {
            "Format": "Syslog",
            "Événement": "UFW",
            "Statut": "ALLOW",
            "Adresse source": "192.0.2.10",
            "Adresse destination": "198.51.100.6",
            "Port source": "40000",
            "Port destination": "443",
            "Protocole": "TCP",
        },
    ),
    (
        '203.0.113.10 - lucie [07/Feb/2024:23:59:59 -0500] "GET /index?q=a HTTP/1.1" 200 007 "-" "Browser"',
        {
            "Format": "HTTP access",
            "Horodatage": "07/Feb/2024:23:59:59 -0500",
            "Horodatage UTC": "2024-02-08T04:59:59+00:00",
            "Utilisateur": "lucie",
            "Adresse distante": "203.0.113.10",
            "Méthode": "GET",
            "Chemin": "/index?q=a",
            "Statut": "200",
            "Octets": "007",
        },
    ),
    (
        "2024/02/07 09:10:17 [notice] 67#85: reload complete",
        {
            "Format": "Nginx error",
            "PID": "67",
            "Statut": "notice",
            "Horodatage": "2024/02/07 09:10:17",
            "Horodatage UTC": "",
            "Détail": "reload complete",
        },
    ),
    (
        "[Wed Feb 07 09:10:18.999 2024] [core:notice] [pid 32] ready",
        {
            "Format": "Apache error",
            "Statut": "core:notice",
            "Horodatage UTC": "",
            "Détail": " [pid 32] ready",
        },
    ),
    (
        "[    0.123456] device ready",
        {
            "Format": "Kernel monotonic",
            "Horodatage": "0.123456",
            "Horodatage UTC": "",
            "Détail": "device ready",
        },
    ),
    (
        "2024-02-07 09:10:19 upgrade tzdata:all 2023c 2024a",
        {
            "Format": "Application timestamp",
            "Horodatage": "2024-02-07 09:10:19",
            "Détail": "upgrade tzdata:all 2023c 2024a",
            "Horodatage UTC": "",
        },
    ),
    (
        '{"timestamp":"2024-02-07T09:10:20+01:00","host":"lab","msg":"loaded","pid":0,"nested":{"révision":[1,2]}}',
        {
            "Format": "JSON Lines",
            "Horodatage": "2024-02-07T09:10:20+01:00",
            "Horodatage UTC": "2024-02-07T08:10:20+00:00",
            "Hôte": "lab",
            "Détail": "loaded",
            "PID": "0",
        },
    ),
]


@pytest.mark.parametrize(
    "line,expected", TEXT_CASES, ids=[f"text-{i}" for i in range(len(TEXT_CASES))]
)
def test_linux_text_field_matrix(tmp_path, line, expected):
    # Blank and arbitrary lines stay as evidence, with physical line positions.
    content = (line + "\r\n\r\n note inconnue \n").encode()
    name = "var/log/dpkg.log" if "upgrade tzdata:all" in line else "var/log/unknown"
    report, rows, source = parse_file(tmp_path, content, filename=name)
    first, second, third = rows
    assert {key: first[key] for key in expected} == expected
    assert first["Texte brut"] == line
    assert [r["Lecture"] for r in rows] == ["Structured", "Raw", "Raw"]
    assert [r["Texte brut"] for r in rows[1:]] == ["", " note inconnue "]
    assert [r["Ligne"] for r in rows] == ["1", "2", "3"]
    assert [r["Fin de ligne"] for r in rows] == ["1", "2", "3"]
    assert [int(r["Offset"]) for r in rows] == [0, len(line.encode()) + 2, len(line.encode()) + 4]
    assert [r["Source"] for r in rows] == [str(source)] * 3
    assert report["members"] == [dict(path=str(source), status="complete", rows=3, raw_rows=2)]
    assert report["structured"] == 1 and report["raw"] == 2
    if line.startswith("{"):
        assert json.loads(first["Champs"]) == json.loads(line)


def test_bare_cef_is_a_structured_event_with_escaped_header_and_extension(tmp_path):
    line = r"CEF:0|Vendor\\|Product\|Suite|1|42|Job done|4|src=192.0.2.4 suser=lucie msg=key\=value; literal \\n"
    report, rows, _ = parse_file(tmp_path, (line + "\n").encode())
    row = rows[0]
    assert row["Lecture"] == "Structured" and row["Format"] == "CEF"
    assert row["Événement"] == "42" and row["Statut"] == "4"
    assert row["Adresse source"] == "192.0.2.4" and row["Utilisateur"] == "lucie"
    assert json.loads(row["Champs"]) == {
        "header": ["CEF:0", "Vendor\\", "Product|Suite", "1", "42", "Job done", "4"],
        "extension": {"src": "192.0.2.4", "suser": "lucie", "msg": r"key=value; literal \n"},
    }
    assert row["Texte brut"] == line
    assert report["structured"] == 1 and report["raw"] == 0


def test_journal_json_lines_keep_epoch_clock_and_original_nested_fields(tmp_path):
    # journalctl -o json writes its UNIX microsecond clock as a decimal string.
    entry = {
        "__CURSOR": "test-seq",
        "__REALTIME_TIMESTAMP": "1707297011123456",
        "__MONOTONIC_TIMESTAMP": "884",
        "_BOOT_ID": "00112233445566778899aabbccddeeff",
        "_HOSTNAME": "lab",
        "_UID": "1001",
        "_PID": "513",
        "_COMM": "monitor",
        "SYSLOG_IDENTIFIER": "example",
        "MESSAGE": "[UFW ALLOW] SRC=192.0.2.3 DST=198.51.100.8",
        "TAG": ["first", "second"],
    }
    line = json.dumps(entry, ensure_ascii=False)
    report, rows, _ = parse_file(tmp_path, (line + "\n").encode(), "journal.log")
    row = rows[0]
    assert report["structured"] == 1 and report["members"][0]["status"] == "complete"
    assert row["Format"] == "JSON Lines"
    assert row["Horodatage"] == row["Horodatage UTC"] == "2024-02-07T09:10:11.123456+00:00"
    assert row["Hôte"] == "lab" and row["UID"] == "1001" and row["PID"] == "513"
    assert row["Processus"] == "example"
    assert row["Détail"] == entry["MESSAGE"]
    assert json.loads(row["Champs"]) == entry
    assert row["Texte brut"] == line


def test_zeek_header_changes_and_w3c_incomplete_rows_keep_schema_and_raw_positions(tmp_path):
    lines = [
        "#separator \\x09",
        "#set_separator ,",
        "#fields\tts\tid.orig_h\tuid",
        "1707297011.125\t192.0.2.4\tC1",
        "#fields\tts\tid.orig_h\tid.resp_h\tuid",
        "1707297012.25\t192.0.2.5\t198.51.100.8\tC2",
        "#close\t2024-02-07-09-10-00",
        "#Software: Example HTTP",
        "#Fields: date time s-ip cs-method cs-uri-stem c-ip sc-status",
        "2024-02-07 09:10:13 198.51.100.8 GET /index 192.0.2.6 200",
        "2024-02-07 09:10:14 198.51.100.8 POST /lost 192.0.2.7",  # no status field
    ]
    data = ("\n".join(lines) + "\n").encode()
    report, rows, source = parse_file(tmp_path, data, "conn.log")
    assert [r["Texte brut"] for r in rows] == lines
    assert [r["Lecture"] for r in rows] == [
        "Declaration",
        "Declaration",
        "Declaration",
        "Structured",
        "Declaration",
        "Structured",
        "Declaration",
        "Declaration",
        "Declaration",
        "Structured",
        "Raw",
    ]
    assert rows[3]["Horodatage UTC"] == "2024-02-07T09:10:11.125000+00:00"
    assert rows[3]["Adresse distante"] == "192.0.2.4"
    assert json.loads(rows[5]["Champs"]) == {
        "ts": "1707297012.25",
        "id.orig_h": "192.0.2.5",
        "id.resp_h": "198.51.100.8",
        "uid": "C2",
    }
    assert rows[9]["Format"] == "W3C extended"
    assert rows[9]["Horodatage"] == "2024-02-07 09:10:13" and rows[9]["Horodatage UTC"] == ""
    assert rows[9]["Adresse destination"] == "198.51.100.8" and rows[9]["Statut"] == "200"
    assert report["structured"] == 3 and report["raw"] == 1
    assert rows[-1]["Offset"] == str(data.index(lines[-1].encode()))
    assert report["members"][0]["path"] == str(source)


@pytest.mark.parametrize(
    "encoding", ["utf-8-sig", "utf-16-le", "utf-16-be", "utf-32-le", "utf-32-be"]
)
def test_encoded_logs_exact_byte_provenance(tmp_path, encoding):
    bom = {
        "utf-8-sig": b"\xef\xbb\xbf",
        "utf-16-le": b"\xff\xfe",
        "utf-16-be": b"\xfe\xff",
        "utf-32-le": b"\xff\xfe\x00\x00",
        "utf-32-be": b"\x00\x00\xfe\xff",
    }[encoding]
    lines = ["Feb  7 09:10:11 lab app[123]: café 🦉", "résumé, inconnu", "fin sans LF"]
    codec = "utf-8" if encoding == "utf-8-sig" else encoding
    data = bom + "\r\n".join(lines).encode(codec)
    report, rows, _ = parse_file(tmp_path, data)
    assert [r["Texte brut"] for r in rows] == lines
    assert rows[0]["Détail"] == "café 🦉"
    assert report["structured"] == 1 and report["raw"] == 2
    assert [int(r["Offset"]) for r in rows] == [
        0,
        len(bom + (lines[0] + "\r\n").encode(codec)),
        len(bom + ("\r\n".join(lines[:2]) + "\r\n").encode(codec)),
    ]


def test_raw_invalid_utf8_unknown_binary_and_empty_are_distinct(tmp_path):
    for index, (data, name, status, want) in enumerate(
        [
            (b"unmatched \xff\r\n\n", "misc.log", "complete", [r"unmatched \xff", ""]),
            (b"\x00\x01", "opaque.log", "unsupported", []),
            (b"", "empty.log", "empty", []),
        ]
    ):
        result, rows, _ = parse_file(tmp_path / str(index), data, name)
        assert result["members"][0]["status"] == status
        assert [r["Texte brut"] for r in rows] == want
        assert all(r["Lecture"] == "Raw" for r in rows)
        assert result["raw"] == len(want)


LINE = b"Feb  7 09:10:11 lab app[513]: job completed\n"
SECOND = b"2024-02-07T10:10:12+01:00 lab app[514]: another completed\n"


def compression(name):
    return {
        "gz": gzip.compress,
        "bz2": bz2.compress,
        "xz": lzma.compress,
        "lzma": lambda data: lzma.compress(data, format=lzma.FORMAT_ALONE),
        "zst": zstandard.ZstdCompressor().compress,
        "zstd": zstandard.ZstdCompressor().compress,
        "lz4": lz4.frame.compress,
    }[name]


@pytest.mark.parametrize("suffix", ["gz", "bz2", "xz", "lzma", "zst", "zstd", "lz4"])
def test_rotated_compressed_and_concatenated_log_frames(tmp_path, suffix):
    compress = compression(suffix)
    frames = compress(LINE) + (b"\0" * 4 if suffix == "xz" else b"") + compress(SECOND)
    result, rows, source = parse_file(tmp_path, frames, f"syslog.2.{suffix}")
    leaf = f"{source}!/syslog.2"
    assert [m["status"] for m in result["members"]] == ["archive", "complete"]
    assert result["members"][1]["path"] == leaf
    assert [r["Source"] for r in rows] == [leaf, leaf]
    assert [r["PID"] for r in rows] == ["513", "514"]
    assert [r["Texte brut"] for r in rows] == [LINE[:-1].decode(), SECOND[:-1].decode()]
    assert [r["Offset"] for r in rows] == ["0", str(len(LINE))]
    assert result["structured"] == 2 and result["raw"] == 0


def make_container(kind, name, content):
    out = io.BytesIO()
    if kind == "zip":
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("empty/", b"")
            archive.writestr(name, content)
    else:
        with tarfile.open(fileobj=out, mode="w", format=tarfile.USTAR_FORMAT) as archive:
            member = tarfile.TarInfo("empty")
            member.type = tarfile.DIRTYPE
            archive.addfile(member)
            member = tarfile.TarInfo(name)
            member.size = len(content)
            archive.addfile(member, io.BytesIO(content))
    return out.getvalue()


@pytest.mark.parametrize("kind", ["zip", "tar"])
def test_linux_log_archive_keeps_directory_and_exact_nested_labels(tmp_path, kind):
    nested = gzip.compress(LINE + SECOND)
    content = make_container(kind, "var/log/auth.log.gz", nested)
    label = f"ingest.zip!/var-log.{kind}"
    report, rows, _ = parse_file(tmp_path, content, f"var-log.{kind}", label=label)
    directory = f"{label}[entry 1]!/empty" + ("/" if kind == "zip" else "")
    member = f"{label}[entry 2]!/var/log/auth.log.gz"
    leaf = member + "!/auth.log"
    assert [(m["path"], m["status"]) for m in report["members"]] == [
        (label, "archive"),
        (directory, "directory"),
        (member, "archive"),
        (leaf, "complete"),
    ]
    assert [r["Source"] for r in rows] == [leaf, leaf]
    assert [r["PID"] for r in rows] == ["513", "514"]
    assert report["structured"] == 2 and report["raw"] == 0
    assert report["warnings"] == []


@pytest.mark.parametrize("kind", ["zip", "tar"])
@pytest.mark.parametrize("misleading_suffix", ["gz", "zst", "lzma"])
def test_linux_nested_archive_format_is_decided_from_content(tmp_path, kind, misleading_suffix):
    payload = make_container(kind, "var/log/auth.log", LINE)
    report, rows, source = parse_file(tmp_path, payload, "syslog." + misleading_suffix)
    assert report["members"][0]["status"] == "archive"
    assert len(rows) == 1 and rows[0]["PID"] == "513"
    assert rows[0]["Source"] == f"{source}[entry 2]!/var/log/auth.log"
    assert report["warnings"] == []


def test_ordinary_truncated_tar_reports_partial_rows(tmp_path):
    # One actual member plus only the first of the two end-of-archive blocks.
    data = make_container("tar", "auth.log", LINE)
    # directory header 512 + file header 512 + file block 512 + one EOF record.
    truncated = data[:2048]
    report, rows, source = parse_file(tmp_path, truncated, "var-log.tar")
    assert rows[0]["PID"] == "513"
    assert report["members"][0]["status"] == "error"
    assert report["members"][0]["reason"] and report["warnings"]
    assert rows[0]["Source"] == f"{source}[entry 2]!/auth.log"


def utmp_record(user, seconds, microseconds, ip, typ=7):
    # Linux/glibc x86-64 <bits/utmp.h>; fixed ABI and network-order IP bytes.
    raw = bytearray(384)
    struct.pack_into("<h", raw, 0, typ)
    struct.pack_into("<i", raw, 4, 513)
    raw[8:40] = b"pts/7".ljust(32, b"\0")
    raw[40:44] = b"ts/7"
    raw[44:76] = user.encode().ljust(32, b"\0")
    raw[76:332] = b"node".ljust(256, b"\0")
    struct.pack_into("<hhi", raw, 332, 0, 0, 99)
    struct.pack_into("<ii", raw, 340, seconds, microseconds)
    raw[348 : 348 + len(ip)] = ip
    return bytes(raw)


@pytest.mark.parametrize("name", ["wtmp", "btmp.1", "utmp"])
def test_login_accounting_offsets_addresses_and_utc_native_layout(tmp_path, name):
    first = utmp_record("lucie", 1707297011, 123456, b"\xc0\x00\x02\x04")
    second = utmp_record(
        "olivier", 1707297012, 0, bytes.fromhex("20010db8000000000000000000000005")
    )
    report, rows, source = parse_file(tmp_path, first + b"\0" * 384 + second, name)
    assert report["structured"] == 2 and report["members"][0]["status"] == "complete"
    assert [r["Offset"] for r in rows] == ["0", "768"]
    assert [r["Utilisateur"] for r in rows] == ["lucie", "olivier"]
    assert [r["Adresse distante"] for r in rows] == ["192.0.2.4", "2001:db8::5"]
    assert [r["Horodatage UTC"] for r in rows] == [
        "2024-02-07T09:10:11.123456+00:00",
        "2024-02-07T09:10:12+00:00",
    ]
    assert [json.loads(r["Champs"]) for r in rows] == [
        {"ut_id": "ts/7", "session": 99, "exit": [0, 0]},
    ] * 2
    assert [r["Texte brut"] for r in rows] == [first.hex(), second.hex()]
    assert [r["Source"] for r in rows] == [str(source)] * 2


def test_lastlog_and_partial_login_record_counts(tmp_path):
    record = (
        struct.pack("<i", 1707297011) + b"tty2".ljust(32, b"\0") + b"login-lab".ljust(256, b"\0")
    )
    report, rows, _ = parse_file(tmp_path / "last", b"\0" * 292 * 7 + record, "lastlog")
    row = rows[0]
    assert row["UID"] == "7" and row["Offset"] == "2044"
    assert row["Horodatage"] == row["Horodatage UTC"] == "2024-02-07T09:10:11+00:00"
    assert row["Chemin"] == "tty2" and row["Hôte"] == "login-lab"
    assert row["Texte brut"] == record.hex() and report["structured"] == 1

    login = utmp_record("lucie", 1707297011, 0, b"\xc0\x00\x02\x04")
    partial, recovered, _ = parse_file(tmp_path / "partial", login + login[:19], "wtmp")
    assert [m["status"] for m in partial["members"]] == ["error"]
    assert partial["structured"] == 1 and len(recovered) == 1
    assert "tronqué" in partial["members"][0]["reason"]


@pytest.mark.parametrize("endian,version", [("<", 3), (">", 131)])
def test_acct_v3_exact_accounting_counters_and_fields(tmp_path, endian, version):
    raw = (
        struct.pack("BB", 0x20, version)
        + struct.pack(
            endian + "H6If8H",
            7,
            256,
            1001,
            1002,
            512,
            1,
            1707297011,
            2.25,
            0x2002,
            3,
            4,
            5,
            6,
            7,
            8,
            9,
        )
        + b"sample-job".ljust(16, b"\0")
    )
    report, rows, _ = parse_file(tmp_path, gzip.compress(raw), "pacct.2.gz")
    row = rows[0]
    assert row["Format"] == "Linux acct_v3"
    assert row["UID"] == "1001" and row["PID"] == "512" and row["PPID"] == "1"
    assert row["Commande"] == "sample-job" and row["Statut"] == "256"
    assert row["Horodatage UTC"] == "2024-02-07T09:10:11+00:00"
    assert json.loads(row["Champs"]) == {
        "gid": 1002,
        "tty": 7,
        "flags": 32,
        "exit_code": 256,
        "elapsed_seconds": 2.25,
        "counters": [16, 3, 4, 5, 6, 7, 8, 9],
    }
    assert row["Texte brut"] == raw.hex()
    assert report["structured"] == 1


def make_journal(compact, codec):
    """Two live entries with repeated fields, per journal-file-format objects."""
    header = bytearray(256)
    header[:8] = b"LPKSHHRH"
    struct.pack_into("<I", header, 12, (16 if compact else 0) | codec)
    struct.pack_into("<Q", header, 88, 256)
    objects = bytearray()

    def add(typ, flags, data):
        offset = 256 + len(objects)
        size = 16 + len(data)
        objects.extend(struct.pack("<BB6xQ", typ, flags, size) + data + b"\0" * (-size % 8))
        return offset

    messages = (
        b"MESSAGE=lucie : TTY=pts/1 ; PWD=/home/lucie ; USER=root ; COMMAND=/usr/bin/printf ready",
        b"MESSAGE=[UFW ALLOW] SRC=192.0.2.3 DST=198.51.100.8",
    )
    payloads = [
        b"_HOSTNAME=lab",
        b"_PID=513",
        b"_UID=1001",
        b"_COMM=monitor",
        b"TAG=alpha",
        b"TAG=beta",
        *messages,
    ]
    references = []
    for payload in payloads:
        if codec == 1:
            stored = lzma.compress(payload)
        elif codec == 2:
            stored = struct.pack("<Q", len(payload)) + lz4.block.compress(payload, store_size=False)
        elif codec == 4:
            stored = zstandard.ZstdCompressor().compress(payload)
        else:
            stored = payload
        references.append(add(1, codec, bytes(56 if compact else 48) + stored))
    entry_offsets = []
    for idx in range(2):
        items = [*references[:6], references[6 + idx]]
        data = struct.pack("<QQQ", 101 + idx, 1707297011123456 + 1000000 * idx, 884 + idx)
        data += bytes.fromhex("00112233445566778899aabbccddeeff") + bytes(8)
        data += b"".join(
            struct.pack("<I" if compact else "<QQ", *([ref] if compact else [ref, 0]))
            for ref in items
        )
        entry_offsets.append(add(3, 0, data))
    array = add(
        6,
        0,
        bytes(8) + b"".join(struct.pack("<I" if compact else "<Q", ref) for ref in entry_offsets),
    )
    struct.pack_into("<Q", header, 96, len(objects))
    struct.pack_into("<Q", header, 136, array)
    struct.pack_into("<Q", header, 152, 2)
    struct.pack_into("<Q", header, 176, array)
    return bytes(header + objects), entry_offsets, [m.decode().split("=", 1)[1] for m in messages]


@pytest.mark.parametrize("compact", [False, True])
@pytest.mark.parametrize("codec", [0, 1, 2, 4])
def test_journal_keeps_native_sequence_repeated_fields_and_clocks(tmp_path, compact, codec):
    data, offsets, messages = make_journal(compact, codec)
    report, rows, source = parse_file(tmp_path, data, "system.journal")
    assert report["structured"] == 2 and report["members"][0]["status"] == "complete"
    assert "non vérifiés" in report["members"][0]["note"]
    for idx, row in enumerate(rows):
        assert row["Format"] == "systemd journal"
        assert row["Événement"] == str(101 + idx)
        assert row["Offset"] == str(offsets[idx])
        assert (
            row["Horodatage"]
            == row["Horodatage UTC"]
            == f"2024-02-07T09:10:{11 + idx}.123456+00:00"
        )
        assert row["Hôte"] == "lab" and row["PID"] == "513" and row["UID"] == "1001"
        assert row["Processus"] == "monitor" and row["Détail"] == messages[idx]
        expected = {
            "_HOSTNAME": ["lab"],
            "_PID": ["513"],
            "_UID": ["1001"],
            "_COMM": ["monitor"],
            "TAG": ["alpha", "beta"],
            "MESSAGE": [messages[idx]],
        }
        assert json.loads(row["Champs"]) == {
            "fields": expected,
            "monotonic_us": 884 + idx,
            "boot_id": "00112233445566778899aabbccddeeff",
        }
        assert json.loads(row["Texte brut"]) == expected
        assert row["Source"] == str(source)


def test_journal_export_binary_repeated_fields_and_exact_clocks(tmp_path):
    first = (
        b"__CURSOR=first\n__REALTIME_TIMESTAMP=1707297011123456\n__MONOTONIC_TIMESTAMP=884\n"
        b"_HOSTNAME=lab\n_UID=1001\n_PID=513\n_COMM=monitor\nTAG=alpha\nTAG=beta\nMESSAGE\n"
    )
    binary = b"ready\nfinished\x00\xff"
    first += struct.pack("<Q", len(binary)) + binary + b"\n\n"
    second = (
        b"__CURSOR=second\n__REALTIME_TIMESTAMP=1707297012000000\n_HOSTNAME=lab\n"
        b"MESSAGE=[UFW ALLOW] SRC=192.0.2.3 DST=198.51.100.8\n\n"
    )
    report, rows, _ = parse_file(tmp_path, first + second, "journal-export.log")
    assert report["structured"] == 2 and report["members"][0]["status"] == "complete"
    assert [r["Offset"] for r in rows] == ["0", str(len(first))]
    assert [r["Horodatage UTC"] for r in rows] == [
        "2024-02-07T09:10:11.123456+00:00",
        "2024-02-07T09:10:12+00:00",
    ]
    assert rows[0]["Détail"] == "ready\nfinished\x00" + r"\xff"
    assert json.loads(rows[0]["Champs"])["TAG"] == ["alpha", "beta"]
    assert json.loads(rows[1]["Champs"]) == {
        "__CURSOR": ["second"],
        "__REALTIME_TIMESTAMP": ["1707297012000000"],
        "_HOSTNAME": ["lab"],
        "MESSAGE": ["[UFW ALLOW] SRC=192.0.2.3 DST=198.51.100.8"],
    }
    assert json.loads(rows[1]["Texte brut"]) == json.loads(rows[1]["Champs"])


def test_pool_and_slices_use_original_label_and_identical_physical_rows(tmp_path, monkeypatch):
    source = tmp_path / "private" / "auth.log"
    source.parent.mkdir()
    # Deliberately mixed CRLF, LF, unicode and a final physical line without LF.
    lines = [LINE[:-1].decode(), "raw café", SECOND[:-1].decode(), "raw 🦉", "last"]
    data = (
        lines[0] + "\r\n" + lines[1] + "\n" + lines[2] + "\r\n" + lines[3] + "\n" + lines[4]
    ).encode()
    source.write_bytes(data)
    label = "evidence.zip!/var/log/auth.log"
    whole_folder = tmp_path / "whole"
    whole_folder.mkdir()
    whole = linux_logs.parse(source, whole_folder, label=label)
    whole_rows = read_rows(whole)
    assert [r["Texte brut"] for r in whole_rows] == lines
    assert [r["Source"] for r in whole_rows] == [label] * 5
    offsets = [0] + [i + 1 for i, value in enumerate(data) if value == 10]
    assert [int(r["Offset"]) for r in whole_rows] == offsets

    monkeypatch.setattr(linux_slices, "MIN_SLICE_BYTES", 0)
    spans = linux_slices.plan(source, 3)
    assert len(spans) >= 2
    out_pool = tmp_path / "pool"
    out_pool.mkdir()
    out_slices = tmp_path / "slices"
    out_slices.mkdir()
    pool = ParsePool(2)
    try:
        single = pool.run(source, out_pool, label=label)
        sliced = linux_slices.read_in_slices(pool, source, out_slices, spans, label=label)
    finally:
        pool.close()
    for report in (single, sliced):
        assert read_rows(report) == whole_rows
        assert report["members"] == [dict(path=label, status="complete", rows=5, raw_rows=3)]
        assert report["structured"] == 2 and report["raw"] == 3
        assert report["expanded_bytes"] == len(data)
    assert hashlib.sha256(source.read_bytes()).digest() == hashlib.sha256(data).digest()


def test_slice_planner_refuses_late_context_and_pool_cancel_keeps_source(tmp_path, monkeypatch):
    # Header declarations after the first chunk; a slice must never lose context.
    source = tmp_path / "access.log"
    source.write_bytes(
        LINE * 1700 + b"#Fields: date time c-ip cs-method\n2024-02-07 09:10:11 192.0.2.4 GET\n"
    )
    monkeypatch.setattr(linux_slices, "MIN_SLICE_BYTES", 0)
    monkeypatch.setattr(linux_slices, "BLOCK", 127)
    assert linux_slices.plan(source, 3) == []
    digest = hashlib.sha256(source.read_bytes()).digest()
    output = tmp_path / "cancelled"
    output.mkdir()
    cancellation = threading.Event()
    pool = ParsePool(1).start()
    try:
        cancellation.set()
        with cancellation_scope(cancellation), pytest.raises(OperationCancelled):
            pool.run(source, output)
        assert not list(output.iterdir())
        cancellation.clear()
        report = pool.run(source, output)
        assert report["structured"] == 1701
    finally:
        pool.close()
    assert hashlib.sha256(source.read_bytes()).digest() == digest


def test_sliced_partial_read_retains_same_prefix_counts_and_warnings(tmp_path, monkeypatch):
    source = tmp_path / "auth.log"
    raw_line = b"raw before long record\n"
    bad_line = b"x" * 80 + b"\n"
    content = LINE + raw_line + bad_line + SECOND
    source.write_bytes(content)
    monkeypatch.setattr(linux_logs, "MAX_LINE", 60)
    whole_folder = tmp_path / "whole"
    whole_folder.mkdir()
    whole = linux_logs.parse(source, whole_folder, label="original.log")
    assert [r["Texte brut"] for r in read_rows(whole)] == [
        LINE.decode().strip(),
        raw_line.decode().strip(),
    ]
    assert whole["members"][0]["status"] == "error"
    # Independently specified physical byte ranges. The later range is valid but
    # a non-sliced read stops at the failed physical record.
    starts = [0, len(LINE) + len(raw_line), len(LINE) + len(raw_line) + len(bad_line)]
    ends = [starts[1], starts[2], len(content)]
    spans = [dict(start=s, end=e, line=n) for s, e, n in zip(starts, ends, [1, 3, 4])]
    results = []
    for index, span in enumerate(spans):
        folder = tmp_path / str(index)
        folder.mkdir()
        results.append(linux_logs.parse(source, folder, span=span, label="original.log"))
    output = tmp_path / "merged"
    output.mkdir()
    merged = linux_slices.merge(output, source, results, label="original.log")
    assert read_rows(merged) == read_rows(whole)
    for key in ("members", "warnings", "structured", "raw", "expanded_bytes"):
        assert merged[key] == whole[key]


def test_sliced_raw_warning_counts_are_aggregate_not_per_range(tmp_path, monkeypatch):
    source = tmp_path / "auth.log"
    source.write_bytes(b"raw\n" * 11)
    monkeypatch.setattr(linux_slices, "MIN_SLICE_BYTES", 0)
    spans = linux_slices.plan(source, 3)
    assert len(spans) == 3
    whole_dir = tmp_path / "whole"
    whole_dir.mkdir()
    whole = linux_logs.parse(source, whole_dir, label="auth.log")
    output = tmp_path / "merged"
    output.mkdir()
    pool = ParsePool(2)
    try:
        sliced = linux_slices.read_in_slices(pool, source, output, spans, label="auth.log")
    finally:
        pool.close()
    assert read_rows(sliced) == read_rows(whole)
    assert sliced["warnings"] == whole["warnings"]
    assert sliced["raw"] == 11


def test_slice_planner_refuses_a_named_incomplete_compression_and_global_budget(
    tmp_path, monkeypatch
):
    source = tmp_path / "syslog.gz"
    source.write_bytes(b"incomplete transfer\n" * 4)
    monkeypatch.setattr(linux_slices, "MIN_SLICE_BYTES", 0)
    assert linux_slices.plan(source, 2) == []
    plain = tmp_path / "syslog"
    plain.write_bytes(LINE * 3)
    monkeypatch.setattr(linux_logs, "MAX_EXPANDED", len(LINE) * 2)
    assert linux_slices.plan(plain, 2) == []


@pytest.mark.parametrize("decoder", ["zstd", "lz4", "lzma"])
def test_named_and_unnamed_normal_compression_prefix_detection(tmp_path, decoder):
    if decoder == "lzma":
        payload = lzma.compress(LINE + SECOND, format=lzma.FORMAT_ALONE)
    else:
        # The frame format explicitly allows an ordinary metadata/skippable frame.
        prefix = struct.pack("<II", 0x184D2A50, 9) + b"test info"
        compress = zstandard.ZstdCompressor().compress if decoder == "zstd" else lz4.frame.compress
        payload = prefix + compress(LINE + SECOND)
    report, rows, source = parse_file(tmp_path, payload, "syslog")
    assert [m["status"] for m in report["members"]] == ["archive", "complete"]
    assert [r["PID"] for r in rows] == ["513", "514"]
    assert [r["Source"] for r in rows] == [f"{source}!/syslog.decoded"] * 2


def test_pool_inflight_cancellation_reaps_job_and_allows_next_source(tmp_path):
    source = tmp_path / "syslog"
    data = LINE * 50000
    source.write_bytes(data)
    digest = hashlib.sha256(data).digest()
    output = tmp_path / "cancelled"
    output.mkdir()
    target = output / "Linux — journaux.csv"
    cancellation = threading.Event()
    observer_finished = threading.Event()

    def cancel_when_writing():
        # The actual CSV is created by the child before its first row. Don't
        # cancel before the expensive job starts.
        import time

        until = time.monotonic() + 5
        while not target.exists() and time.monotonic() < until:
            if observer_finished.wait(0.005):
                return
        if target.exists():
            cancellation.set()

    pool = ParsePool(1).start()
    observer = threading.Thread(target=cancel_when_writing, daemon=True)
    observer.start()
    try:
        with cancellation_scope(cancellation), pytest.raises(OperationCancelled):
            pool.run(source, output)
        assert cancellation.is_set() and not target.exists()
        cancellation.clear()
        retry = tmp_path / "auth.log"
        retry.write_bytes(SECOND)
        report = pool.run(retry, output)
        assert [r["PID"] for r in read_rows(report)] == ["514"]
    finally:
        observer_finished.set()
        observer.join(timeout=5)
        pool.close()
    assert hashlib.sha256(source.read_bytes()).digest() == digest


def test_native_journal_obeys_same_input_read_budget_as_streams(tmp_path, monkeypatch):
    data, _offsets, _messages = make_journal(False, 4)
    monkeypatch.setattr(linux_logs, "MAX_EXPANDED", len(data) - 1)
    report, rows, _ = parse_file(tmp_path, data, "system.journal")
    assert rows == []
    assert report["members"][0]["status"] == "error"
    assert "Budget Linux" in report["members"][0]["reason"]


def test_rfc5424_cef_enrichment_preserves_enclosing_structured_data(tmp_path):
    line = '<34>1 2024-02-07T09:10:12Z lab monitor 123 ID47 [meta@123 site="lab"] CEF:0|Vendor|Product|1|42|Job done|4|src=192.0.2.5'
    report, [row], _ = parse_file(tmp_path, (line + "\n").encode())
    assert report["structured"] == 1
    assert row["Format"] == "CEF" and row["Événement"] == "42"
    assert row["Horodatage UTC"] == "2024-02-07T09:10:12+00:00"
    fields = json.loads(row["Champs"])
    assert fields["priority"] == "34" and fields["version"] == "1"
    assert fields["structured_data"] == '[meta@123 site="lab"]' and fields["message_id"] == "ID47"
    assert fields["extension"] == {"src": "192.0.2.5"}
    assert row["Texte brut"] == line


@pytest.mark.parametrize("suffix", ["txz", "tbz2", "tbz", "tzst", "tar.zstd", "tar.lz4"])
def test_linux_tar_aliases_recognition_and_exact_decoded_member_labels(tmp_path, suffix):
    plain = make_container("tar", "var/log/auth.log", LINE)
    kind = {
        "txz": "xz",
        "tbz2": "bz2",
        "tbz": "bz2",
        "tzst": "zst",
        "tar.zstd": "zstd",
        "tar.lz4": "lz4",
    }[suffix]
    data = compression(kind)(plain)
    name = "linux-logs." + suffix
    assert linux_logs.recognized(name)
    report, [row], source = parse_file(tmp_path, data, name)
    decoded = str(source) + "!/linux-logs.tar"
    assert row["PID"] == "513"
    assert row["Source"] == decoded + "[entry 2]!/var/log/auth.log"
    assert [m["status"] for m in report["members"]] == [
        "archive",
        "archive",
        "directory",
        "complete",
    ]


@pytest.mark.parametrize("kind", ["tar", "zip"])
def test_empty_complete_archive_has_explicit_empty_member_inventory(tmp_path, kind):
    buffer = io.BytesIO()
    if kind == "tar":
        with tarfile.open(fileobj=buffer, mode="w"):
            pass
    else:
        with zipfile.ZipFile(buffer, "w"):
            pass
    report, rows, source = parse_file(tmp_path, buffer.getvalue(), "var-log." + kind)
    assert rows == [] and report["outputs"] == []
    assert report["members"] == [dict(path=str(source), status="archive", rows=0, raw_rows=0)]
    assert report["warnings"] == []


def test_json_log_preserves_numeric_lexemes_in_clock_fields_and_nested_values(tmp_path):
    # Ordinary measurement/identifier values. Keep the exact numbers and JSON
    # number types; an unzoned generic numeric time has no inferred UTC instant.
    message = '{"value":0.123456789123456789,"samples":[1.2300,1.2345E-9,true,null,"1.2300"]}'
    line = (
        '{"timestamp":1707297011.123456789,"pid":9007199254740993,'
        '"ratio":0.987654321987654321,"message":' + message + "}"
    )
    report, [row], _ = parse_file(tmp_path, (line + "\n").encode(), "metrics.log")
    assert report["structured"] == 1 and report["raw"] == 0
    assert row["Format"] == "JSON Lines"
    assert row["Horodatage"] == "1707297011.123456789" and row["Horodatage UTC"] == ""
    assert row["PID"] == "9007199254740993"
    assert row["Champs"] == line and row["Détail"] == message and row["Texte brut"] == line
