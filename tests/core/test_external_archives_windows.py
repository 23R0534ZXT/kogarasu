import os
import subprocess
from pathlib import Path

import pytest

from fireblade.core import archives, external_archives
from fireblade.core.errors import OperationCancelled
from tests.core.test_import_audit_archives import extract_exact

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows 7-Zip adapter")
CAB = Path(__file__).parents[1] / "fixtures/import-audit-archives/test_read_format_cab_2.cab"


@pytest.fixture
def installed():
    for variable in ("ProgramFiles", "ProgramFiles(x86)"):
        root = os.environ.get(variable)
        if root and (path := Path(root) / "7-Zip" / "7z.exe").is_file():
            return path
    pytest.skip("System installation of Windows 7-Zip unavailable")


def test_installed_7zip_reads_ordinary_cab_and_7z(tmp_path, installed):
    assert Path(external_archives.tool("7zz")).is_file()
    extract_exact(
        CAB,
        tmp_path / "cab",
        {
            "empty": b"",
            "dir1/file1": b" " * 26 + b"file 1 contents\n" + b"hello\n" * 3,
            "dir2/file2": b" " * 26 + b"file 2 contents\n" + b"hello\n" * 6,
            "zero": b"\0" * 33000,
        },
        kind="cab",
    )
    name = "évènements.csv"
    payload = b"Key,Value\n00001,20261210\n" * 65000
    (tmp_path / name).write_bytes(payload)
    sample = tmp_path / "fixture.7z"
    subprocess.run(
        [installed, "a", "-t7z", sample, name], cwd=tmp_path, check=True, capture_output=True
    )
    extract_exact(sample, tmp_path / "7z", {name: payload}, kind="7zip")


def test_windows_pipes_enforce_bounds_and_cancellation(installed):
    args = [str(installed), "x", "-so", "-bso0", "-bsp0", "-bse2", "--", str(CAB), "zero"]
    with pytest.raises(ValueError, match="expansion limit"):
        external_archives._run(args, 1024, lambda: None)

    def cancel():
        raise OperationCancelled()

    with pytest.raises(OperationCancelled):
        external_archives._run(args, 33000, cancel)


def test_failed_windows_7zip_member_keeps_no_corrupt_output(tmp_path, installed):
    payload = b"Intact unique content to check via archive CRC.\n"
    (tmp_path / "member.txt").write_bytes(payload)
    sample = tmp_path / "stored.7z"
    subprocess.run(
        [installed, "a", "-t7z", "-m0=Copy", sample, "member.txt"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )
    packed = sample.read_bytes()
    assert packed.count(payload) == 1
    sample.write_bytes(packed.replace(payload, b"!" + payload[1:]))
    files, problems = archives.extract(sample, tmp_path / "out")
    assert not files and not (tmp_path / "out/member.txt").exists()
    assert any("integrity" in problem for problem in problems)


def test_windows_encrypted_headers_verify_before_returning_members(tmp_path, installed):
    payload = b"Public test data\n"
    password = b"public-fixture-credential"
    (tmp_path / "member.txt").write_bytes(payload)
    sample = tmp_path / "protected.7z"
    subprocess.run(
        [installed, "a", "-t7z", "-mhe=on", "-p" + password.decode(), sample, "member.txt"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )
    prompts = []
    answers = iter((b"incorrect", password))

    def ask(_label, retry, *_options):
        prompts.append(retry)
        return next(answers)

    extract_exact(
        sample, tmp_path / "out", {"member.txt": payload}, kind="7zip", request_password=ask
    )
    assert prompts == [False, True]


def test_windows_decoder_discovery_ignores_files_in_current_directory(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "7z.exe").write_bytes(b"fixture")
    for key in ("FIREBLADE_ARCHIVE_TOOLS", "ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"):
        monkeypatch.delenv(key, raising=False)
    with pytest.raises(ValueError, match="unavailable"):
        external_archives.tool("7zz")
