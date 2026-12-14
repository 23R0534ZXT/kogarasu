import os
import shutil
import subprocess
from pathlib import Path

import pytest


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
