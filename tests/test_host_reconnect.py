"""Reconnect an existing destination without replacing its identity or mount name."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(
    sys.platform != "linux" or shutil.which("bash") is None,
    reason="Host reconnect exercises the Linux Bash/findmnt and POSIX uid deployment contract",
)

UPDATE = Path(__file__).resolve().parents[1] / "deploy/host/update.sh"


@pytest.fixture()
def reconnect_host(tmp_path):
    partition = tmp_path / "Data disk"
    source = partition / "kogarasu-imports"
    source.mkdir(parents=True)
    marker = source / ".case-example.json"
    marker.write_text('{"token":"unchanged"}')
    commands = tmp_path / "bin"
    commands.mkdir()
    findmnt = commands / "findmnt"
    findmnt.write_text("#!/bin/sh\nprintf '%s\\n' '/dev/sdb1 rw,relatime 42'\n")
    findmnt.chmod(0o755)
    docker = commands / "docker"
    docker.write_text(
        f"#!{sys.executable}\n"
        + """import json, os, re, sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
args = sys.argv[1:]
with open(os.environ["TEST_COMMANDS"], "a") as out:
    out.write(json.dumps(args) + "\\n")
source = os.environ["TEST_SOURCE"]
if args[:2] == ["container", "inspect"]:
    if "--format" not in args:
        raise SystemExit(1)
    field = args[args.index("--format") + 1]
    if field == "{{.Id}}": print("original-container")
    elif field == "{{.Config.Image}}": print("ghcr.io/23r0534zxt/kogarasu:latest")
    elif field == "{{.Image}}": print("same-image")
    elif "PortBindings" in field: print("127.0.0.1 8080 8080/tcp")
    elif field == "{{.HostConfig.NetworkMode}}": print("bridge")
    elif field == "{{.HostConfig.AutoRemove}}": print("false")
    elif field.startswith("{{.HostConfig.NanoCpus}}|"): print("0|0|0|0|||0|0|0|null")
    elif field == "{{.State.Running}}": print(os.environ.get("TEST_RUNNING", "true"))
    elif field == "{{.State.Health.Status}}": print("healthy")
    elif field.startswith("{{json .Config.Cmd}}"): print("default-settings")
    elif field == "{{range .Mounts}}{{println .Destination}}{{end}}":
        print("/data/cases\\n/data/plugins\\n/data/import-destinations/Data")
    elif field == "{{range .Mounts}}{{println .Source}}{{end}}":
        print("/cases\\n/plugins\\n" + source)
    elif "if eq .Destination" in field:
        if '"/data/import-destinations/Data"' in field: print(source)
    else: raise AssertionError(field)
elif args[:2] == ["image", "inspect"]:
    print("default-settings" if args[args.index("--format") + 1].startswith("{{json .Config.Cmd}}") else "same-image")
elif args[0] == "pull": pass
elif args[0] == "run":
    code = args[args.index("-c") + 1].replace('Path("/partition/kogarasu-imports")', 'Path(os.environ["TEST_SOURCE"])')
    sys.argv = ["-c", *args[args.index("-c") + 2:]]
    user = SimpleNamespace(pw_uid=os.getuid(), pw_gid=os.getgid())
    with patch("pwd.getpwnam", return_value=user), patch("os.setgroups"), patch("os.setgid"), patch("os.setuid"):
        exec(compile(code, "destination-probe", "exec"))
elif args[0] == "create": print("replacement-container")
elif args[0] in ("stop", "start", "rename", "rm"): pass
else: raise AssertionError(args)
"""
    )
    docker.chmod(0o755)
    log = tmp_path / "commands.jsonl"
    environment = {
        **os.environ,
        "PATH": f"{commands}:{os.environ['PATH']}",
        "TEST_COMMANDS": str(log),
        "TEST_SOURCE": str(source),
    }
    return partition, marker, log, environment


@pytest.mark.parametrize("running", [True, False])
def test_same_image_reconnects_same_destination_without_a_duplicate_mount(reconnect_host, running):
    partition, marker, log, environment = reconnect_host
    environment["TEST_RUNNING"] = str(running).lower()
    before = marker.read_bytes()
    result = subprocess.run(
        ["bash", str(UPDATE), "--add-destination", "Data", str(partition)],
        env=environment,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Reconnected destination Data" in result.stdout
    commands = [json.loads(line) for line in log.read_text().splitlines()]
    create = next(command for command in commands if command[0] == "create")
    assert create[create.index("--volumes-from") + 1] == "original-container"
    assert "--mount" not in create
    assert (["start", "replacement-container"] in commands) is running
    assert marker.read_bytes() == before


@pytest.mark.parametrize("conflict", ["different-name", "different-path"])
def test_reconnect_keeps_the_existing_destination_mapping(reconnect_host, conflict):
    partition, marker, log, environment = reconnect_host
    before = marker.read_bytes()
    destination = "Data2" if conflict == "different-name" else "Data"
    if conflict == "different-path":
        environment["TEST_SOURCE"] = str(partition.parent / "Other disk" / "kogarasu-imports")
    result = subprocess.run(
        ["bash", str(UPDATE), "--add-destination", destination, str(partition)],
        env=environment,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode != 0
    expected = "existing destination name" if conflict == "different-name" else "different path"
    assert expected in result.stderr
    commands = [json.loads(line) for line in log.read_text().splitlines()]
    assert not any(command[0] in ("create", "stop", "rename", "rm", "run") for command in commands)
    assert marker.read_bytes() == before


def test_reconnect_refuses_a_disk_missing_the_original_import_folder(reconnect_host):
    partition, marker, log, environment = reconnect_host
    marker.unlink()
    marker.parent.rmdir()
    result = subprocess.run(
        ["bash", str(UPDATE), "--add-destination", "Data", str(partition)],
        env=environment,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode != 0
    assert "original" in result.stderr.lower()
    commands = [json.loads(line) for line in log.read_text().splitlines()]
    assert not any(command[0] in ("create", "stop", "rename", "rm") for command in commands)
    assert not marker.parent.exists()
