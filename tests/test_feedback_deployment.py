"""Render the real Compose files without a daemon, preserving unset vs empty settings."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    "filename,service",
    [
        ("docker-compose.yml", "fireblade-host"),
        ("deploy/host/docker-compose.driver.yml", "fireblade-driver"),
    ],
)
@pytest.mark.parametrize(
    "settings",
    [
        {},
        {"FIREBLADE_FEEDBACK_URL": "", "FIREBLADE_OFFLINE": "1"},
        {"FIREBLADE_FEEDBACK_URL": "https://private.example.test", "FIREBLADE_OFFLINE": "0"},
    ],
)
def test_compose_preserves_feedback_delivery_settings(filename, service, settings):
    docker = shutil.which("docker")
    if not docker:
        pytest.skip("Docker Compose is required to render the supplied deployment")
    env = dict(os.environ)
    for name in ("FIREBLADE_FEEDBACK_URL", "FIREBLADE_OFFLINE"):
        env.pop(name, None)
    env.update(settings)
    result = subprocess.run(
        [
            docker,
            "compose",
            "--env-file",
            os.devnull,
            "-f",
            str(ROOT / filename),
            "config",
            "--format",
            "json",
        ],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=True,
        timeout=30,
    )
    actual = json.loads(result.stdout)["services"][service]["environment"]
    for name in ("FIREBLADE_FEEDBACK_URL", "FIREBLADE_OFFLINE"):
        if name in settings:
            assert actual.get(name) == settings[name]
        else:
            # Compose renders unresolved passthrough entries as null and unsets
            # them in the container; this must remain distinct from empty "".
            assert actual.get(name) is None
