"""Minimal native formats emitted by LinuxCatScale, without running its collector.

Reference: WithSecureLabs/LinuxCatScale 0014f234a472f536d28664902daed90527ff5858,
Cat-Scale.sh lines 210, 216, 269 and Cat-Scale-logstash.conf lines 934-940.
The socket layouts also occur in d0ublew/ctf commit
7bf8a3eebf915c84f95b02ae65ef2cf54a6c01d0's public CatScale collection.
All fixture identities, identifiers and paths below are synthetic.
"""

import csv
from pathlib import Path

import pytest

from fireblade.core import catscale


def import_text(tmp_path, suffix, text, *, host="reference", outfile=None):
    prefix = outfile + "-" if outfile is not None else host + "-20230813-1347-"
    source = tmp_path / "catscale_out" / "Process_and_Network" / (prefix + suffix)
    source.parent.mkdir(parents=True)
    source.write_text(text + "\n", encoding="utf-8")
    output = tmp_path / "out"
    output.mkdir()
    report = catscale.parse(source, output)
    with Path(report["outputs"][0]["csv"]).open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    return source, report, rows


@pytest.mark.parametrize(
    "protocol,state", [("u_str", "LISTEN"), ("u_dgr", "UNCONN"), ("u_seq", "LISTEN")]
)
def test_ss_unix_endpoints_keep_both_addresses_and_identifiers(tmp_path, protocol, state):
    header = "Netid State Recv-Q Send-Q Local Address:Port Peer Address:Port Process"
    raw = f'{protocol} {state} 0 128 /run/demo.sock 123 * 0 users:(("demo",pid=42,fd=3)) <->'

    source, report, rows = import_text(tmp_path, "ss-anepo.txt", header + "\n" + raw)

    assert report["structured"] == 1 and report["raw"] == 0
    (row,) = rows
    assert row["Adresse locale"] == "/run/demo.sock"
    assert row["Adresse distante"] == "*"
    assert row.get("Inode local") == "123"
    assert row.get("Inode distant") == "0"
    assert row["Protocole"] == protocol and row["PID"] == "42"
    assert row["Texte brut"] == raw
    assert row["Source"] == str(source) and row["Ligne"] == "2"
    assert report["members"][0]["headers"] == [{"line": 1, "text": header}]


@pytest.mark.parametrize(
    "raw,protocol,local,local_port,peer,peer_port",
    [
        ("icmp6 UNCONN 0 0 *%eth0:58 *:* ino:456 sk:1", "icmp6", "*%eth0", "58", "*", "*"),
        ("v_str ESTAB 0 0 1234:1023 0:976 ino:456 sk:1", "v_str", "1234", "1023", "0", "976"),
    ],
)
def test_ss_native_protocols_use_the_declared_netid_column(
    tmp_path, raw, protocol, local, local_port, peer, peer_port
):
    header = "Netid State Recv-Q Send-Q Local Address:Port Peer Address:Port Process"

    source, report, rows = import_text(tmp_path, "ss-anepo.txt", header + "\n" + raw)

    assert report["structured"] == 1 and report["raw"] == 0
    (row,) = rows
    assert row["Protocole"] == protocol
    assert row["Adresse locale"] == local and row["Port local"] == local_port
    assert row["Adresse distante"] == peer and row["Port distant"] == peer_port
    assert row["Texte brut"] == raw
    assert row["Source"] == str(source) and row["Ligne"] == "2"


def test_hashsum_path_keeps_its_significant_trailing_space(tmp_path):
    raw = "a" * 40 + "  /tmp/trailing "

    source, report, rows = import_text(tmp_path, "processhashes.txt", raw)

    assert report["structured"] == 1 and report["raw"] == 0
    (row,) = rows
    assert row["Chemin"] == "/tmp/trailing "
    assert row["SHA1"] == "a" * 40 and row["Texte brut"] == raw
    assert row["Source"] == str(source) and row["Ligne"] == "1"


def test_unix_socket_inodes_are_not_reported_as_ip_ports(tmp_path):
    raw = "u_str LISTEN 0 128 /run/demo.sock 123 * 0"
    _source, report, rows = import_text(tmp_path, "ss-anepo.txt", raw)
    assert report["structured"] == 1
    (row,) = rows
    assert row.get("Inode local") == "123"
    assert row.get("Inode distant") == "0"
    assert not row.get("Port local") and not row.get("Port distant")


@pytest.mark.parametrize("host", ["hashes-node", "processes-node"])
def test_ss_format_comes_from_the_output_suffix_even_when_hostname_contains_tokens(tmp_path, host):
    header = "Netid State Recv-Q Send-Q Local Address:Port Peer Address:Port Process"
    raw = 'tcp ESTAB 0 0 192.0.2.10:22 198.51.100.10:5000 users:(("demo",pid=42,fd=3))'

    source, report, rows = import_text(tmp_path, "ss-anepo.txt", header + "\n" + raw, host=host)

    assert report["structured"] == 1 and report["raw"] == 0
    (row,) = rows
    assert row["Type"] == "ss" and row["Protocole"] == "tcp"
    assert row["Adresse distante"] == "198.51.100.10" and row["Port distant"] == "5000"
    assert row["Hôte"] == host and row["Texte brut"] == raw
    assert row["Source"] == str(source) and row["Ligne"] == "2"


@pytest.mark.parametrize(
    "outfile", ["hashes-capture", "processes-capture", "full-timeline-capture"]
)
def test_custom_outfile_without_a_date_uses_the_actual_report_suffix(tmp_path, outfile):
    header = "Netid State Recv-Q Send-Q Local Address:Port Peer Address:Port Process"
    raw = 'tcp ESTAB 0 0 192.0.2.10:22 198.51.100.10:5000 users:(("demo",pid=42,fd=3))'
    source, report, rows = import_text(
        tmp_path, "ss-anepo.txt", header + "\n" + raw, outfile=outfile
    )
    assert report["structured"] == 1 and report["raw"] == 0
    (row,) = rows
    assert row["Type"] == "ss" and row["Protocole"] == "tcp"
    assert row["Adresse distante"] == "198.51.100.10" and row["Port distant"] == "5000"
    assert row["Texte brut"] == raw and row["Source"] == str(source)


@pytest.mark.parametrize(
    "outfile",
    ["hashes-capture", "processes-capture", "links-capture", "processes", "netstat", "lsof"],
)
def test_custom_outfile_tokens_do_not_override_generic_report_text(tmp_path, outfile):
    source, report, rows = import_text(
        tmp_path, "release.txt", "NAME=Reference Linux", outfile=outfile
    )
    assert report["structured"] == 1 and report["raw"] == 0
    (row,) = rows
    assert (row["Type"], row["Clé"], row["Valeur"]) == ("text", "NAME", "Reference Linux")
    assert row["Texte brut"] == "NAME=Reference Linux" and row["Source"] == str(source)


@pytest.mark.parametrize("outfile", [None, "hashes-capture"])
def test_official_lsof_long_suffix_keeps_its_declared_table(tmp_path, outfile):
    header = "COMMAND PID USER FD TYPE DEVICE SIZE/OFF NODE NAME"
    raw = "demo 42 root cwd DIR 8,1 4096 123 /tmp/demo directory"
    source, report, rows = import_text(
        tmp_path, "lsof-list-open-files.txt", header + "\n" + raw, outfile=outfile
    )
    assert report["structured"] == 1 and report["raw"] == 0
    (row,) = rows
    assert row["Type"] == "lsof" and row["PID"] == "42"
    assert row["Commande"] == "demo" and row["Chemin"] == "/tmp/demo directory"
    assert row["Texte brut"] == raw and row["Source"] == str(source)
    assert report["members"][0]["headers"] == [{"line": 1, "text": header}]


def test_process_environment_does_not_inherit_cmdline_from_its_custom_prefix(tmp_path):
    text = "==> /proc/42/environ <==\nPATH=/usr/bin"
    source, report, rows = import_text(
        tmp_path, "process-environment.txt", text, outfile="cmdline-capture"
    )
    assert report["structured"] == 2 and report["raw"] == 0
    row = rows[1]
    assert row.get("Valeur") == "PATH=/usr/bin" and not row.get("Commande")
    assert row["PID"] == "42" and row["Chemin"] == "/proc/42/environ"
    assert row["Texte brut"] == "PATH=/usr/bin" and row["Source"] == str(source)
