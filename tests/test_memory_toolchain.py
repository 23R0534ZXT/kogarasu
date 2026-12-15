import hashlib
import io
import tarfile
from dataclasses import replace
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_manifest_locks_the_stable_reference_and_volatility_fork():
    from scripts.fetch_memory_worker import load_memory_toolchain, verify_fixture

    toolchain = load_memory_toolchain(ROOT / "config/memory-toolchain.json")
    assert toolchain.volweb_stable.commit == "83cc22cc6952d0f9972d650f22836b3a0371fdfc"
    assert toolchain.volatility.commit == "b114a82bea153648c9f9614fdfce78c2a5ee09cc"
    assert toolchain.volatility.license_path == "LICENSE.txt"
    verify_fixture(
        ROOT / "integrations/volweb-worker/requirements.txt", toolchain.requirements_sha256
    )


def test_sha256_mismatch_never_accepts_a_changed_fixture(tmp_path):
    from scripts.fetch_memory_worker import verify_fixture

    fixture = tmp_path / "sample.raw"
    fixture.write_bytes(b"abc")
    verify_fixture(fixture, "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad")
    fixture.write_bytes(b"abcd")
    with pytest.raises(ValueError, match="SHA-256"):
        verify_fixture(fixture, "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad")


def test_checked_source_is_published_only_after_its_licence_is_found(tmp_path, monkeypatch):
    from scripts import fetch_memory_worker
    from scripts.fetch_memory_worker import fetch_archive, load_memory_toolchain

    toolchain = load_memory_toolchain(ROOT / "config/memory-toolchain.json")
    source = toolchain.volatility
    archive_path = tmp_path / "remote.tar.gz"
    with tarfile.open(archive_path, "w:gz") as archive:
        content = b"source license"
        member = tarfile.TarInfo("upstream/LICENSE.txt")
        member.size = len(content)
        archive.addfile(member, io.BytesIO(content))
    monkeypatch.setattr(
        fetch_memory_worker, "urlopen", lambda *_args, **_kw: archive_path.open("rb")
    )
    expected = replace(source, sha256=hashlib.sha256(archive_path.read_bytes()).hexdigest())
    with pytest.raises(ValueError, match="licen[cs]e"):
        fetch_archive(replace(expected, license_path="MISSING"), tmp_path / "staged")
    assert not (tmp_path / "staged").exists()
    fetch_archive(expected, tmp_path / "staged")
    assert (tmp_path / "staged/LICENSE.txt").read_bytes() == b"source license"
