"""Portable checks using the real 7-Zip 26.06 Windows qualification fixture.

Captured on Windows Server 2022 in Actions run 50693436100, artifact 17393605470
(ZIP SHA256 00bf1007377f4494524c220c6e7552a31bd5060a53b27aeb0b0e752dfb7012fe).
These unit checks do not substitute for the unchanged native Windows suite.
"""

import hashlib
import io
import json
import tarfile
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from fireblade.core import archives, external_archives, solid_archives

FIXTURES = Path(__file__).parents[1] / "fixtures/import-audit-archives"
SOURCE = FIXTURES / "windows-solid-7zip-26.06.7z"
LISTING = FIXTURES / "windows-solid-7zip-26.06-listing.json"


@pytest.mark.parametrize("setting", [None, "bsdtar.exe", "tools/bsdtar.exe"])
def test_optional_bsdtar_never_uses_current_directory(tmp_path, monkeypatch, setting):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "tools").mkdir()
    for path in (tmp_path / "bsdtar.exe", tmp_path / "tools/bsdtar.exe"):
        path.touch()
    if setting is None:
        monkeypatch.delenv("FIREBLADE_BSDTAR", raising=False)
    else:
        monkeypatch.setenv("FIREBLADE_BSDTAR", setting)
    assert solid_archives._configured_bsdtar() is None


def test_optional_bsdtar_accepts_only_an_existing_named_absolute_file(tmp_path, monkeypatch):
    folder = tmp_path / "Trusted backend with spaces"
    folder.mkdir()
    backend = folder / "bsdtar.exe"
    monkeypatch.setenv("FIREBLADE_BSDTAR", str(backend))
    assert solid_archives._configured_bsdtar() is None
    backend.mkdir()
    assert solid_archives._configured_bsdtar() is None
    backend.rmdir()
    backend.touch()
    assert solid_archives._configured_bsdtar() == backend.resolve()
    other = folder / "other.exe"
    other.touch()
    monkeypatch.setenv("FIREBLADE_BSDTAR", str(other))
    assert solid_archives._configured_bsdtar() is None


def test_optional_7zip_backend_does_not_replace_the_cab_decoder(tmp_path, monkeypatch):
    backend = tmp_path / "bsdtar.exe"
    backend.touch()
    monkeypatch.setenv("FIREBLADE_BSDTAR", str(backend))
    assert solid_archives._system_bsdtar("cab") != backend


def windows_members():
    receipt = json.loads(LISTING.read_text())
    raw = receipt["listing"].encode(receipt["encoding"])
    assert hashlib.sha256(raw).hexdigest() == receipt["raw_sha256"]
    return external_archives._listing(io.BytesIO(raw), 100, kind="7zip")


def payload(member):
    if not member.size:
        return b""
    number = int(member.name.replace("\\", "/").rsplit("-", 1)[1][:-4])
    return f"Data {number:02} ".encode() * 1100


@pytest.mark.parametrize("defect", [None, "crc", "bytes", "missing", "duplicate", "unsafe"])
def test_real_windows_listing_keeps_named_double_decoder_verification(
    tmp_path, monkeypatch, defect
):
    members = windows_members()
    assert len(members) == 23
    assert members[1].name == "tree\\sub" and members[1].directory
    assert members[2].name == "tree\\empty" and members[2].size == 0
    named = io.BytesIO()
    with tarfile.open(fileobj=named, mode="w", format=tarfile.GNU_FORMAT) as table:
        for index, member in enumerate(members):
            if defect == "missing" and index == 3:
                continue
            data = payload(member)
            name = member.name.replace("\\", "/")
            if defect == "unsafe" and index == 3:
                name = "../" + name
            item = tarfile.TarInfo(name)
            item.type = tarfile.DIRTYPE if member.directory else tarfile.REGTYPE
            item.size = len(data)
            table.addfile(item, None if member.directory else io.BytesIO(data))
            if defect == "duplicate" and index == 3:
                table.addfile(item, io.BytesIO(data))
    canonical = b"".join(payload(member) for member in members if member.regular)
    if defect == "bytes":
        canonical = b"!" + canonical[1:]
    if defect == "crc":
        members[3] = replace(members[3], crc32=members[3].crc32 ^ 1)
    backend = tmp_path / "bsdtar.exe"
    commands = []

    def decode(arguments, limit, check):
        check()
        commands.append(arguments)
        output = named.getvalue() if arguments[0] == str(backend) else canonical
        assert len(output) <= limit
        return 0, b"", io.BytesIO(output)

    monkeypatch.setattr(solid_archives, "_system_bsdtar", lambda kind: backend)
    monkeypatch.setattr(external_archives, "_run", decode)
    reader = SimpleNamespace(
        source=str(SOURCE),
        command="installed-7zip",
        kind="7zip",
        header_encrypted=False,
        check=lambda: None,
    )
    with ExitStack() as stack:
        verified = solid_archives._verified_members(reader, members, 1024**2, archives._safe, stack)
        if defect is not None:
            assert verified is None
            return
        assert verified is not None
        assert len(commands) == 2
        for member in members:
            if member.regular:
                with verified(member) as incoming:
                    assert incoming.read() == payload(member)


def test_absent_optional_backend_preserves_the_individual_member_fallback(monkeypatch):
    members = windows_members()
    opened = []

    @contextmanager
    def individual(member):
        opened.append(member.name)
        yield io.BytesIO(payload(member))

    monkeypatch.setattr(solid_archives, "_system_bsdtar", lambda kind: None)
    reader = SimpleNamespace(header_encrypted=False, kind="7zip", open=individual)
    with solid_archives.open_members(reader, members, 1024**2, archives._safe) as open_member:
        for member in members:
            if member.regular:
                with open_member(member) as incoming:
                    assert incoming.read() == payload(member)
    assert opened == [member.name for member in members if member.regular]
