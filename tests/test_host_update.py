import os
import subprocess
from pathlib import Path

import pytest


@pytest.mark.parametrize("arguments", [[], ["Invest", "/not-mounted"]])
def test_add_destination_refuses_unmounted_paths_before_touching_docker(tmp_path, arguments):
    script = Path(__file__).resolve().parents[1] / "deploy/host/update.sh"
    docker_log = tmp_path / "docker-called"
    for name, body in {
        "findmnt": "exit 1",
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
