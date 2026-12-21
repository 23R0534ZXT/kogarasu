import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(
    sys.platform != "linux" or shutil.which("bash") is None,
    reason="Host update exercises the Linux Bash/findmnt deployment contract",
)


@pytest.mark.parametrize("arguments", [[], ["Invest", "/not-mounted"]])
def test_add_destination_refuses_unmounted_paths_before_touching_docker(tmp_path, arguments):
    script = Path(__file__).resolve().parents[1] / "deploy/host/update.sh"
    docker_log = tmp_path / "docker-called"
    for name, body in {
        "findmnt": 'test "$1" != --mountpoint',
        "docker": 'touch "$TEST_DOCKER_LOG"; exit 1',
    }.items():
        command = tmp_path / name
        command.write_text(f"#!/bin/sh\n{body}\n")
        command.chmod(0o755)
    result = subprocess.run(
        ["bash", str(script), "--add-destination", *arguments],
        env=dict(
            os.environ, PATH=f"{tmp_path}:{os.environ['PATH']}", TEST_DOCKER_LOG=str(docker_log)
        ),
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 1
    assert not docker_log.exists()
    assert "mount" in result.stderr.lower()


def test_add_destination_lists_partitions_with_real_findmnt_flags(tmp_path):
    findmnt = shutil.which("findmnt")
    if not findmnt:
        pytest.skip("findmnt is required to verify Linux mount enumeration")
    script = Path(__file__).resolve().parents[1] / "deploy/host/update.sh"
    wrapper = tmp_path / "findmnt"
    wrapper.write_text(
        '#!/bin/sh\n"$TEST_FINDMNT" "$@" >/dev/null || exit $?\n'
        "cat <<'MOUNTS'\n"
        "/dev/nvme0n1p3 / ro,relatime\n"
        "/dev/nvme0n1p4 /media/analyst/Data\\x20Archive rw,relatime\n"
        "MOUNTS\n"
    )
    wrapper.chmod(0o755)
    result = subprocess.run(
        ["bash", str(script), "--add-destination"],
        env=dict(os.environ, PATH=f"{tmp_path}:{os.environ['PATH']}", TEST_FINDMNT=findmnt),
        input="",
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 1
    assert "1) /media/analyst/Data Archive" in result.stderr
    assert "No mounted partition was selected" in result.stderr


@pytest.mark.parametrize(
    ("interactive", "endpoint", "offers_partitions"),
    [(True, "unix:///var/run/docker.sock", True), (False, "", False), (True, "ssh://host", False)],
)
def test_plain_update_offers_only_new_writable_partitions_on_a_local_terminal(
    tmp_path, interactive, endpoint, offers_partitions
):
    terminal = shutil.which("script")
    if interactive and not terminal:
        pytest.skip("util-linux script is required for a terminal session")
    update = Path(__file__).resolve().parents[1] / "deploy/host/update.sh"
    commands = {
        "findmnt": r"""
cat <<'MOUNTS'
/dev/nvme0n1p3 / rw,relatime
/dev/nvme0n1p4 /media/analyst/Data\x20Archive rw,relatime
/dev/sdb1 /media/analyst/Evidence ro,relatime
/dev/sdc1 /media/analyst/AlreadyMounted rw,relatime
MOUNTS
""",
        "docker": """
case "$1 $2 ${4:-}" in
    'context inspect {{.Endpoints.docker.Host}}') printf '%s\n' "$TEST_DOCKER_ENDPOINT" ;;
    'container inspect {{.Id}}') echo container ;;
    'container inspect {{.Config.Image}}') echo ghcr.io/23r0534zxt/kogarasu:latest ;;
    'container inspect {{.Image}}'|'image inspect {{.Id}}') echo image ;;
    'container inspect {{range .Mounts}}{{println .Source}}{{end}}')
        printf '%s\n' /cases /plugins /media/analyst/AlreadyMounted/kogarasu-imports ;;
    'container inspect {{range .Mounts}}{{println .Destination}}{{end}}')
        printf '%s\n' /data/cases /data/plugins /data/import-destinations/AlreadyMounted ;;
    'pull --platform ghcr.io/23r0534zxt/kogarasu:latest') ;;
    *) printf 'Unexpected Docker command: %s\n' "$*" >&2; exit 99 ;;
esac
""",
    }
    for name, body in commands.items():
        command = tmp_path / name
        command.write_text(f"#!/bin/sh\n{body}\n")
        command.chmod(0o755)
    args = ["bash", str(update)]
    if interactive:
        args = [terminal, "-qec", shlex.join(args), "/dev/null"]
    result = subprocess.run(
        args,
        env=dict(
            os.environ,
            PATH=f"{tmp_path}:{os.environ['PATH']}",
            DOCKER_HOST="",
            DOCKER_CONTEXT="",
            TEST_DOCKER_ENDPOINT=endpoint,
        ),
        input="\n",
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    output = result.stdout + result.stderr
    assert "Kogarasu is already up to date." in output
    assert ("/media/analyst/Data Archive" in output) == offers_partitions
    assert "Evidence" not in output
    assert "AlreadyMounted" not in output
