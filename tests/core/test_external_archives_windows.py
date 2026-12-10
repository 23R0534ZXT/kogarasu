import io
import os
import subprocess
import tarfile
from dataclasses import replace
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


@pytest.fixture
def solid_cab(tmp_path, installed):
    system = Path(os.environ["SystemRoot"]) / "System32"
    if not (system / "makecab.exe").is_file() or not (system / "tar.exe").is_file():
        pytest.skip("Windows CAB and TAR tools unavailable")
    contents = {f"member-{i:02}.txt": bytes([i]) * (8000 + i) for i in range(20)}
    for name, payload in contents.items():
        (tmp_path / name).write_bytes(payload)
    spec = tmp_path / "input.ddf"
    spec.write_text(
        "\n".join(
            (
                ".Set CabinetNameTemplate=test.cab",
                ".Set DiskDirectoryTemplate=.",
                ".Set Cabinet=on",
                ".Set Compress=on",
                ".Set CompressionType=LZX",
                *contents,
            )
        ),
        encoding="ascii",
    )
    subprocess.run(
        [system / "makecab.exe", "/F", spec], cwd=tmp_path, check=True, capture_output=True
    )
    return tmp_path / "test.cab", contents


def test_solid_cab_reads_named_verified_members_together(tmp_path, solid_cab, monkeypatch):
    source, expected = solid_cab

    def individual(_self, _member):
        pytest.fail("the solid block was decompressed once per member")

    monkeypatch.setattr(external_archives.ExternalArchive, "open", individual)
    extract_exact(source, tmp_path / "out", expected, kind="cab")


@pytest.fixture
def solid_seven_zip(tmp_path, installed):
    root = tmp_path / "tree"
    root.mkdir()
    expected = {"tree/empty": b""}
    (root / "empty").touch()
    for i in range(20):
        name = f"sub/file-{i:02}.txt"
        data = f"Data {i:02} ".encode() * 1100
        path = root / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(data)
        expected["tree/" + name] = data
    source = tmp_path / "solid.7z"
    subprocess.run(
        [installed, "a", "-t7z", "-ms=on", source, "tree"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )
    return source, expected


def test_solid_7zip_reads_named_members_including_nested_directories(
    tmp_path, solid_seven_zip, monkeypatch
):
    source, expected = solid_seven_zip

    def individual(_self, _member):
        pytest.fail("the solid 7z block was decompressed once per member")

    monkeypatch.setattr(external_archives.ExternalArchive, "open", individual)
    extract_exact(source, tmp_path / "out", expected, kind="7zip")


def test_solid_7zip_retries_individually_on_crc_mismatch(tmp_path, solid_seven_zip, monkeypatch):
    source, expected = solid_seven_zip
    original_listing = external_archives.ExternalArchive.members
    original_open = external_archives.ExternalArchive.open
    individual = []

    def altered_listing(reader):
        members = original_listing(reader)
        index = next(i for i, member in enumerate(members) if member.size)
        members[index] = replace(members[index], crc32=members[index].crc32 ^ 1)
        return members

    def individually(reader, member):
        individual.append(member.name)
        return original_open(reader, member)

    monkeypatch.setattr(external_archives.ExternalArchive, "members", altered_listing)
    monkeypatch.setattr(external_archives.ExternalArchive, "open", individually)
    extract_exact(source, tmp_path / "out", expected, kind="7zip")
    assert len(individual) == len(expected)


@pytest.mark.parametrize("mismatch", ["bytes", "missing_name"])
def test_solid_cab_retries_individually_if_decoders_disagree(
    tmp_path, solid_cab, monkeypatch, mismatch
):
    source, expected = solid_cab
    original = external_archives._run
    individual = []

    def disagree(args, *rest, **kwargs):
        result = original(args, *rest, **kwargs)
        if mismatch == "missing_name" and Path(args[0]).name.casefold() == "tar.exe":
            result[2].close()
            substituted = io.BytesIO()
            with tarfile.open(fileobj=substituted, mode="w") as archive:
                for name, payload in list(expected.items())[1:]:
                    item = tarfile.TarInfo(name)
                    item.size = len(payload)
                    archive.addfile(item, io.BytesIO(payload))
            substituted.seek(0)
            return 0, b"", substituted
        if args[1] == "x":
            if any(arg.startswith("-i!") for arg in args):
                individual.append(args)
            elif mismatch == "bytes":
                # Both decoders report success and the size is correct. The
                # disagreement must be caught before a member is published.
                spool = result[2]
                spool.write(b"!")
                spool.seek(0)
        return result

    monkeypatch.setattr(external_archives, "_run", disagree)
    extract_exact(source, tmp_path / "out", expected, kind="cab")
    assert len(individual) == len(expected)


def test_solid_cab_preserves_shared_budget_and_cancels_before_publication(
    tmp_path, solid_cab, monkeypatch
):
    source, expected = solid_cab
    original = external_archives._run
    tar_started = False

    def track(args, *rest, **kwargs):
        nonlocal tar_started
        if Path(args[0]).name.casefold() == "tar.exe":
            tar_started = True
        return original(args, *rest, **kwargs)

    monkeypatch.setattr(external_archives, "_run", track)
    budget = archives.ExtractionBudget()
    budget.bytes = archives.MAX_BYTES - len(expected["member-00.txt"])
    files, issues = archives.extract(source, tmp_path / "limited", budget=budget)
    assert not tar_started
    assert len(files) == 1 and files[0].read_bytes() == expected["member-00.txt"]
    assert any("limit reached" in issue for issue in issues)

    def check():
        if tar_started:
            raise OperationCancelled()

    with pytest.raises(OperationCancelled):
        archives.extract(source, tmp_path / "cancelled", check)
    assert not list((tmp_path / "cancelled").iterdir())
