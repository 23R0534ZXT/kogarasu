"""Legitimate supplied credentials and integrity checks for encrypted evidence."""

import hashlib
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

from fireblade.core import archives, external_archives
from tests.core.test_external_archives import make_openssl
from tests.core.test_import_audit_archives import CSV, PASSWORD, digest
from tests.core.test_import_audit_archives_external import require


@pytest.mark.parametrize("method", ["ed25519", "rsa"])
def test_age_encrypted_ssh_private_identity_supplied_passphrase(tmp_path, method):
    require("age")
    if not shutil.which("ssh-keygen"):
        pytest.skip("SSH fixture producer is not installed")
    key = tmp_path / "synthetic-key"
    # All credentials here are disposable fixture credentials. The import
    # under test must keep the supplied actual bytes on anonymous pipes.
    subprocess.run(
        ["ssh-keygen", "-q", "-t", method, "-N", PASSWORD.decode(), "-f", str(key)],
        check=True,
        capture_output=True,
        timeout=30,
    )
    source = tmp_path / "renamed.payload"
    source.write_bytes(
        subprocess.check_output(
            [external_archives.tool("age"), "-e", "-R", str(key) + ".pub"],
            input=CSV,
            stderr=subprocess.DEVNULL,
            timeout=30,
        )
    )
    before = digest(source)
    identity = key.read_bytes()
    seen = []

    def ask(label, retry, profiles, kind):
        seen.append((retry, kind))
        assert len(seen) <= 2
        return (PASSWORD if retry else b"wrong-synthetic-passphrase"), identity

    files, problems = archives.extract(source, tmp_path / "out", request_password=ask)
    assert not problems and len(files) == 1 and files[0].read_bytes() == CSV
    assert seen == [(False, "age"), (True, "age")]
    assert digest(source) == before and key.read_bytes() == identity


@pytest.mark.parametrize("armor", [False, True])
def test_age_encrypted_native_identity_and_recipient(tmp_path, armor):
    require("age")
    keygen = external_archives.tool("age-keygen")
    key = subprocess.check_output([keygen], stderr=subprocess.DEVNULL, timeout=30)
    recipient = (
        subprocess.check_output([keygen, "-y"], input=key, stderr=subprocess.DEVNULL, timeout=30)
        .decode()
        .strip()
    )
    args = [external_archives.tool("age"), "-e", "-r", recipient]
    if armor:
        args.append("-a")
    source = tmp_path / "renamed.payload"
    source.write_bytes(
        subprocess.check_output(args, input=CSV, stderr=subprocess.DEVNULL, timeout=30)
    )
    before = digest(source)
    read_fd, write_fd = os.pipe()
    try:
        os.write(write_fd, PASSWORD + b"\n")
        os.close(write_fd)
        write_fd = None
        env = {
            **os.environ,
            "PATH": str(Path(external_archives.tool("age-plugin-batchpass")).parent)
            + os.pathsep
            + os.environ.get("PATH", ""),
            "AGE_PASSPHRASE_FD": str(read_fd),
        }
        encrypted_key = subprocess.check_output(
            [external_archives.tool("age"), "-e", "-j", "batchpass", "-a"],
            input=key,
            env=env,
            pass_fds=(read_fd,),
            stderr=subprocess.DEVNULL,
            timeout=30,
        )
    finally:
        if write_fd is not None:
            os.close(write_fd)
        os.close(read_fd)
    seen = []

    def ask(label, retry, profiles, kind):
        seen.append((retry, kind))
        assert not retry
        return PASSWORD, encrypted_key

    files, problems = archives.extract(source, tmp_path / "out", request_password=ask)
    assert not problems and len(files) == 1 and files[0].read_bytes() == CSV
    assert seen == [(False, "age")] and digest(source) == before


@pytest.mark.parametrize("wrap", [True, False])
@pytest.mark.parametrize("saltlen", [8, 16])
def test_openssl_salted_base64_with_known_profile(tmp_path, wrap, saltlen):
    require("openssl")
    plain = tmp_path / "sample.csv"
    plain.write_bytes(CSV)
    source = tmp_path / "renamed.payload"
    tool = external_archives.tool("openssl")
    args = [
        tool,
        "enc",
        "-aes-256-cbc",
        "-pbkdf2",
        "-md",
        "sha256",
        "-a",
        "-pass",
        "stdin",
        "-in",
        str(plain),
        "-out",
        str(source),
    ]
    help_text = subprocess.run([tool, "enc", "-help"], capture_output=True, timeout=10).stderr
    if b"-saltlen" in help_text:
        args += ["-saltlen", str(saltlen)]
    elif saltlen != 8:
        pytest.skip("This OpenSSL writer does not support longer salts")
    if not wrap:
        args.append("-A")
    subprocess.run(args, input=PASSWORD + b"\n", capture_output=True, check=True, timeout=30)
    before = digest(source)
    seen = []

    def ask(label, retry, profiles):
        assert not retry and "aes256-pbkdf2" in dict(profiles)
        seen.append(label)
        return PASSWORD, "aes256-pbkdf2"

    assert archives.archive_kind(source) == "openssl"
    files, problems = archives.extract(source, tmp_path / "out", request_password=ask)
    assert len(files) == 1 and files[0].read_bytes() == CSV
    assert len(problems) == 1 and isinstance(problems[0], archives.ArchiveCaution)
    assert seen == ["renamed.payload"] and digest(source) == before


@pytest.mark.parametrize("kind", ["openpgp", "openssl"])
def test_transport_truncation_not_an_endless_wrong_password_prompt(tmp_path, kind):
    from tests.core.test_external_archives import PASSWORD as FIXTURE_PASSWORD

    if kind == "openpgp":
        require("openpgp")
        plain, source = tmp_path / "plain.csv", tmp_path / "encrypted.gpg"
        plain.write_bytes(CSV)
        # GnuPG agent sockets have a platform path limit; pytest's nested
        # test names must not make a valid encryption fixture fail to create.
        with tempfile.TemporaryDirectory(prefix="ia-gpg-") as home:
            try:
                subprocess.run(
                    [
                        external_archives.tool("gpg"),
                        "--homedir",
                        home,
                        "--batch",
                        "--yes",
                        "--pinentry-mode",
                        "loopback",
                        "--passphrase-fd",
                        "0",
                        "--symmetric",
                        "--cipher-algo",
                        "AES256",
                        "-o",
                        str(source),
                        str(plain),
                    ],
                    input=FIXTURE_PASSWORD + b"\n",
                    capture_output=True,
                    check=True,
                    timeout=30,
                )
            finally:
                subprocess.run(
                    [external_archives.tool("gpgconf"), "--homedir", home, "--kill", "gpg-agent"],
                    capture_output=True,
                    check=False,
                    timeout=10,
                )
    else:
        source = make_openssl(tmp_path, CSV)
    renamed = tmp_path / "renamed.payload"
    renamed.write_bytes(source.read_bytes()[: -(4 if kind == "openpgp" else 1)])
    before = digest(renamed)
    seen = []

    def ask(label, retry, *options):
        assert not retry, "A corrupted ciphertext is not a rejected correct credential"
        seen.append(label)
        return (FIXTURE_PASSWORD, "aes256-pbkdf2") if options else FIXTURE_PASSWORD

    assert archives.archive_kind(renamed) == kind
    destination = tmp_path / "out"
    files, problems = archives.extract(renamed, destination, request_password=ask)
    assert not files and problems and len(seen) <= 1
    assert not list(destination.iterdir())
    assert digest(renamed) == before


@pytest.mark.parametrize("armor", [False, True])
def test_gpg_mixed_recipient_and_password_wrong_then_correct(tmp_path, armor):
    require("openpgp")
    home = tmp_path / "keyring"
    home.mkdir(mode=0o700)
    tool = external_archives.tool("gpg")
    base = [
        tool,
        "--homedir",
        str(home),
        "--batch",
        "--yes",
        "--pinentry-mode",
        "loopback",
        "--passphrase-fd",
        "0",
    ]
    uid = "Archive audit <fixture@example.invalid>"

    def run(args, data):
        return subprocess.run(args, input=data, check=True, capture_output=True, timeout=60).stdout

    try:
        run(base + ["--quick-generate-key", uid, "ed25519", "cert", "1d"], b"\n")
        listing = run([tool, "--homedir", str(home), "--with-colons", "--list-keys", uid], b"")
        fingerprint = next(
            line.split(":")[9] for line in listing.decode().splitlines() if line.startswith("fpr:")
        )
        run(base + ["--quick-add-key", fingerprint, "cv25519", "encr", "1d"], b"\n")
        plain = tmp_path / "sample.csv"
        plain.write_bytes(CSV)
        source = tmp_path / "renamed.payload"
        command = base + ["--encrypt", "--symmetric", "--trust-model", "always", "--recipient", uid]
        if armor:
            command.append("--armor")
        source.write_bytes(run(command + ["--output", "-", str(plain)], PASSWORD + b"\n"))
        before = digest(source)
        seen = []

        def ask(label, retry, *options):
            assert not options and len(seen) < 2
            seen.append(retry)
            return PASSWORD if retry else b"wrong-synthetic-passphrase"

        assert archives.archive_kind(source) == "openpgp"
        files, problems = archives.extract(source, tmp_path / "out", request_password=ask)
        assert not problems and len(files) == 1 and files[0].read_bytes() == CSV
        assert seen == [False, True] and digest(source) == before
    finally:
        subprocess.run(
            [external_archives.tool("gpgconf"), "--homedir", str(home), "--kill", "gpg-agent"],
            capture_output=True,
            check=False,
            timeout=10,
        )


@pytest.mark.parametrize(
    "name",
    [
        "rar5-hpsw.rar",
        "rar5-psw.rar",
        "rar3-comment-hpsw.rar",
        "rar3-comment-psw.rar",
    ],
)
def test_rar_public_fixture_exact_member_hashes(tmp_path, name):
    require("rar")
    source = Path(__file__).parents[1] / "fixtures" / "rar" / name
    before = digest(source)
    seen = []

    def ask(label, retry):
        assert not retry
        seen.append(label)
        return b"password"

    files, problems = archives.extract(source, tmp_path / "out", request_password=ask)
    # Independent RAR5 reference: upstream rar5-crc.rar (same pinned rarfile
    # commit as these encrypted fixtures), decoded with system libarchive.
    expected = (
        {
            "stest1.txt": "2eaebb4c18cdef7f20089f8a2fa3475bc59c2a193f66e2f1513609a4bef13e22",
            "stest2.txt": "2eaebb4c18cdef7f20089f8a2fa3475bc59c2a193f66e2f1513609a4bef13e22",
        }
        if name.startswith("rar5")
        else {
            "file1.txt": hashlib.sha256(b"").hexdigest(),
            "file2.txt": hashlib.sha256(b"").hexdigest(),
        }
    )
    assert not problems and len(files) == 2
    assert {file.name: digest(file) for file in files} == expected
    assert seen == [name] and digest(source) == before
