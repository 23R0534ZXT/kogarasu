"""The Host air-gap bundle ships and verifies its third-party notices."""

import hashlib
import os
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest


@pytest.mark.skipif(sys.platform != "linux", reason="The air-gap builder targets Linux")
def test_offline_builder_includes_and_checks_license_notices(tmp_path):
    root = Path(__file__).resolve().parents[2]
    docker = tmp_path / "docker"
    docker.write_text(
        """#!/bin/sh
set -eu
case "$1 $2" in
    'image inspect')
        case "$4" in
            '{{.Id}}') printf 'sha256:%064d\\n' 0 ;;
            '{{.Os}}/{{.Architecture}}') printf 'linux/amd64\\n' ;;
            *) exit 2 ;;
        esac ;;
    'run --rm'|'tag sha256:'*) ;;
    'save --output') printf 'synthetic image export\\n' > "$3" ;;
    *) exit 2 ;;
esac
""",
        encoding="utf-8",
    )
    docker.chmod(0o755)
    out = tmp_path / "out"
    built = subprocess.run(
        ["bash", str(root / "scripts/build_offline_package.sh"), "fixture:host", "1.2.3", str(out)],
        cwd=tmp_path,
        env={"PATH": f"{tmp_path}{os.pathsep}{os.defpath}", "TMPDIR": str(tmp_path)},
        check=True,
        capture_output=True,
        text=True,
        timeout=20,
    )

    bundle = "kogarasu-offline-v1.2.3-linux-amd64"
    archive = out / f"{bundle}.tar.gz"
    assert built.stdout.strip() == str(archive)
    transport_checksum = archive.with_name(archive.name + ".sha256")
    assert transport_checksum.read_text().split() == [
        hashlib.sha256(archive.read_bytes()).hexdigest(),
        archive.name,
    ]
    with tarfile.open(archive, "r:gz") as package:
        manifest = package.extractfile(f"{bundle}/SHA256SUMS").read().decode("ascii").splitlines()
        for name in ("LICENSE", "licenses/THIRD_PARTY.md", "licenses/Kogarasu-MIT.txt"):
            entry = package.getmember(f"{bundle}/{name}")
            notice = package.extractfile(entry).read()
            assert entry.mode == 0o644
            assert notice == (root / name).read_bytes()
            assert f"{hashlib.sha256(notice).hexdigest()}  {name}" in manifest
