"""Real archive/password formats, using generated evidence and public RAR fixtures."""

import io
import os
import subprocess
import tarfile
from pathlib import Path

import pytest

from fireblade.core import archives, catscale, external_archives, linux_logs
from fireblade.core.errors import OperationCancelled
from fireblade.core.protected_zip import ImportPasswords

FIXTURES = Path(__file__).parents[1] / "fixtures" / "rar"
PASSWORD = b"qualification-only"
CSV = b"Asset,Count\nFixture,42\n"
LOG = b"Nov  1 10:00:00 fixture kernel: example\n"


def correct_password(label, retry, *options):
    # Fixture callbacks must never loop if a decoder regresses on another OS.
    assert not retry, f"Correct fixture credential was rejected: {label}"
    return PASSWORD


def require(kind):
    if os.name != "posix" or not external_archives.available(kind):
        pytest.skip(f"{kind} Host decoder is not installed")


def make_7z(tmp_path, *, header=True, name="fixture.csv", data=CSV):
    require("7zip")
    source = tmp_path / name
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(data)
    target = tmp_path / "encrypted.7z"
    # Fixture password is public synthetic data; production never uses -pVALUE.
    subprocess.run(
        [
            external_archives.tool("7zz"),
            "a",
            "-t7z",
            "-p" + PASSWORD.decode(),
            "-mhe=" + ("on" if header else "off"),
            str(target),
            name,
        ],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )
    return target


def make_gpg(tmp_path, data, *, armor=False):
    require("openpgp")
    home = tmp_path / "fixture-keyring"
    home.mkdir(mode=0o700)
    source, target = tmp_path / "plain", tmp_path / "encrypted.gpg"
    source.write_bytes(data)
    args = [
        external_archives.tool("gpg"),
        "--homedir",
        str(home),
        "--batch",
        "--yes",
        "--pinentry-mode",
        "loopback",
        "--passphrase-fd",
        "0",
        "--symmetric",
        "--cipher-algo",
        "AES256",
    ]
    if armor:
        args.append("--armor")
    subprocess.run(
        args + ["-o", str(target), str(source)],
        input=PASSWORD + b"\n",
        check=True,
        capture_output=True,
    )
    return target


def make_age(tmp_path, data, *, armor=False):
    require("age")
    source, target = tmp_path / "plain", tmp_path / "encrypted.age"
    source.write_bytes(data)
    cmd = [external_archives.tool("age"), "-e", "-j", "batchpass"]
    if armor:
        cmd.append("-a")
    rc, _, result = external_archives._run(
        cmd + [str(source)], 1024 * 1024, lambda: None, PASSWORD, age_fd=True
    )
    with result:
        assert rc == 0
        target.write_bytes(result.read())
    return target


def make_openssl(tmp_path, data, *, profile="aes256-pbkdf2"):
    require("openssl")
    source, target = tmp_path / "plain", tmp_path / "encrypted.enc"
    source.write_bytes(data)
    cipher, kdf = profile.split("-")
    cmd = [
        external_archives.tool("openssl"),
        "enc",
        f"-aes-{cipher.removeprefix('aes')}-cbc",
        "-salt",
        "-pass",
        "stdin",
        "-in",
        str(source),
        "-out",
        str(target),
    ]
    cmd += ["-pbkdf2", "-md", "sha256"] if kdf == "pbkdf2" else ["-md", kdf]
    subprocess.run(cmd, input=PASSWORD + b"\n", check=True, capture_output=True)
    return target


@pytest.mark.parametrize("header", [True, False])
def test_real_7zip_retry_and_original_preserved(tmp_path, header):
    source = make_7z(tmp_path, header=header, name="nested/fixture.csv")
    before = source.read_bytes()
    wrong, correct = b"incorrect-fixture", PASSWORD
    answers = iter((wrong, correct))
    requests = []

    def ask(label, retry):
        requests.append(retry)
        return next(answers)

    files, problems = archives.extract(source, tmp_path / "out", request_password=ask)
    assert not problems and len(files) == 1 and files[0].read_bytes() == CSV
    assert requests == [False, True] and source.read_bytes() == before


@pytest.mark.parametrize(
    "name", ["rar5-hpsw.rar", "rar5-psw.rar", "rar3-comment-hpsw.rar", "rar3-comment-psw.rar"]
)
def test_real_rar3_rar5_password_and_header_protection(tmp_path, name):
    require("rar")
    asks = []

    def ask(label, retry):
        assert not retry, "RAR fixture password was rejected"
        asks.append(retry)
        return b"password"

    source = FIXTURES / name
    files, problems = archives.extract(source, tmp_path / "out", request_password=ask)
    assert not problems and len(files) == 2 and asks == [False]
    assert [f.stat().st_size for f in files] == (
        [2048, 2048] if name.startswith("rar5") else [0, 0]
    )


@pytest.mark.parametrize(
    "kind,armor", [("openpgp", False), ("openpgp", True), ("age", False), ("age", True)]
)
def test_password_envelopes_use_signature_and_integrity(tmp_path, kind, armor):
    source = (make_gpg if kind == "openpgp" else make_age)(tmp_path, CSV, armor=armor)
    misleading = tmp_path / "renamed.tar.gz"
    source.rename(misleading)
    assert archives.archive_kind(misleading) == kind
    answers = iter((b"incorrect-fixture", PASSWORD))
    requests = []

    def ask(label, retry):
        requests.append(retry)
        return next(answers)

    files, problems = archives.extract(misleading, tmp_path / "out", request_password=ask)
    assert not problems and files[0].read_bytes() == CSV and requests == [False, True]


@pytest.mark.parametrize("profile", ["aes256-pbkdf2", "aes128-sha256", "aes192-md5"])
def test_openssl_explicit_profile_and_unauthenticated_warning(tmp_path, profile):
    source = make_openssl(tmp_path, CSV, profile=profile)
    seen = []

    def ask(label, retry, profiles):
        assert not retry, "OpenSSL fixture profile was rejected"
        seen.append(dict(profiles))
        return PASSWORD, profile

    files, problems = archives.extract(source, tmp_path / "out", request_password=ask)
    assert files[0].read_bytes() == CSV and profile in seen[0]
    assert any("unauthenticated" in p for p in problems)


def test_age_recipient_identity_prompt(tmp_path):
    require("age")
    keygen = external_archives.tool("age-keygen")
    key = tmp_path / "identity.txt"
    subprocess.run([keygen, "-o", str(key)], check=True, capture_output=True)
    recipient = subprocess.check_output([keygen, "-y", str(key)]).decode().strip()
    target = tmp_path / "recipient.age"
    target.write_bytes(
        subprocess.check_output([external_archives.tool("age"), "-e", "-r", recipient], input=CSV)
    )
    prompts = []

    def ask(label, retry, profiles, identity):
        assert not retry, "age fixture identity was rejected"
        prompts.append(identity)
        return b"", key.read_bytes()

    files, problems = archives.extract(target, tmp_path / "out", request_password=ask)
    assert not problems and files[0].read_bytes() == CSV and prompts == ["age"]


def test_password_cache_across_external_and_zip_archive(tmp_path):
    require("7zip")
    import pyzipper

    source = make_7z(tmp_path)
    zipped = tmp_path / "another.zip"
    with pyzipper.AESZipFile(zipped, "w", encryption=pyzipper.WZ_AES) as archive:
        archive.setpassword(PASSWORD)
        archive.writestr("other.csv", CSV)
    requests = []
    with external_archives.password_cache(
        lambda label, retry: (requests.append(label), correct_password(label, retry))[1]
    ) as passwords:
        assert archives.extract(source, tmp_path / "one", request_password=passwords)[0]
        assert archives.extract(zipped, tmp_path / "two", request_password=passwords)[0]
    assert len(requests) == 1


@pytest.mark.parametrize("reader", ["catscale", "linux"])
def test_external_encryption_nested_inside_native_tar(tmp_path, reader):
    inner = make_7z(tmp_path, name="auth.log", data=LOG)
    encrypted = make_gpg(tmp_path, inner.read_bytes())
    source = tmp_path / ("catscale_fixture.tar.gz" if reader == "catscale" else "linux-logs.tar.gz")
    with tarfile.open(source, "w:gz") as archive:
        blob = encrypted.read_bytes()
        item = tarfile.TarInfo("catscale_out/Logs/nested/renamed.payload")
        item.size = len(blob)
        archive.addfile(item, io.BytesIO(blob))
    out = tmp_path / "out"
    out.mkdir()
    asks = []
    prompt = ImportPasswords(
        lambda label, retry: (asks.append(label), correct_password(label, retry))[1]
    )
    report = (catscale.parse if reader == "catscale" else linux_logs.parse)(
        source, out, request_password=prompt
    )
    assert report["structured"] == 1 and len(asks) == 1
    assert all(x["status"] not in ("error", "skipped", "unsupported") for x in report["members"])


def test_external_decoder_bounded_output_and_cancel(tmp_path, monkeypatch):
    source = make_7z(tmp_path)
    monkeypatch.setattr(archives, "MAX_BYTES", 10)
    files, problems = archives.extract(source, tmp_path / "out", request_password=correct_password)
    assert not files and problems

    def cancelled():
        raise OperationCancelled()

    with pytest.raises(OperationCancelled):
        archives.extract(
            source, tmp_path / "cancelled", check=cancelled, request_password=correct_password
        )


@pytest.mark.parametrize("protected", [True, False])
def test_openpgp_recipient_private_key_and_passphrase(tmp_path, monkeypatch, protected):
    require("openpgp")
    passphrase = PASSWORD if protected else b""
    home = tmp_path / "keyring"
    home.mkdir(mode=0o700)
    gpg = [
        external_archives.tool("gpg"),
        "--homedir",
        str(home),
        "--batch",
        "--yes",
        "--pinentry-mode",
        "loopback",
        "--passphrase-fd",
        "0",
    ]
    uid = "Fixture <archive-fixture@example.invalid>"
    try:
        subprocess.run(
            gpg + ["--quick-generate-key", uid, "default", "default", "1d"],
            input=passphrase + b"\n",
            capture_output=True,
            check=True,
            timeout=60,
        )
        private = subprocess.check_output(
            gpg + ["--armor", "--export-secret-keys", uid],
            input=passphrase + b"\n",
            stderr=subprocess.DEVNULL,
            timeout=30,
        )
        target = tmp_path / "recipient.gpg"
        target.write_bytes(
            subprocess.check_output(
                [
                    external_archives.tool("gpg"),
                    "--homedir",
                    str(home),
                    "--batch",
                    "--yes",
                    "--trust-model",
                    "always",
                    "--encrypt",
                    "--recipient",
                    uid,
                ],
                input=CSV,
                stderr=subprocess.DEVNULL,
                timeout=30,
            )
        )
        seen = []
        diagnostics = []
        run = external_archives._run

        def capture(*args, **kwargs):
            rc, error, result = run(*args, **kwargs)
            # These are generated, disposable test keys only. Surface the
            # native decoder's status if a platform rejects this fixture.
            diagnostics.append((rc, error.decode(errors="replace")))
            return rc, error, result

        monkeypatch.setattr(external_archives, "_run", capture)

        def ask(label, retry, profiles, identity):
            assert not retry, f"OpenPGP fixture identity was rejected: {diagnostics}"
            seen.append(identity)
            return passphrase, private

        files, problems = archives.extract(target, tmp_path / "out", request_password=ask)
        assert not problems and files[0].read_bytes() == CSV and seen == ["openpgp"], (
            problems,
            diagnostics,
        )
    finally:
        subprocess.run(
            [external_archives.tool("gpgconf"), "--homedir", str(home), "--kill", "gpg-agent"],
            capture_output=True,
            check=False,
            timeout=10,
        )


def test_split_7zip_imports_all_volumes_once_and_records_receipts(tmp_path):
    require("7zip")
    from fireblade.web.service import Library

    folder = tmp_path / "volumes"
    folder.mkdir()
    original = tmp_path / "table.csv"
    original.write_bytes(CSV)
    subprocess.run(
        [
            external_archives.tool("7zz"),
            "a",
            "-t7z",
            "-p" + PASSWORD.decode(),
            "-mhe=on",
            "-v64b",
            str(folder / "capture.7z"),
            original.name,
        ],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )
    volumes = sorted(folder.iterdir())
    assert len(volumes) > 2
    before = {p: p.stat().st_ctime_ns for p in volumes}
    # Selecting a later volume alone still reads the first when adjacent parts exist.
    seen = []
    files, problems = archives.extract(
        volumes[1],
        tmp_path / "out",
        request_password=lambda label, retry: (seen.append(label), correct_password(label, retry))[
            1
        ],
    )
    assert not problems and files[0].read_bytes() == CSV and len(seen) == 1
    assert all(p.stat().st_ctime_ns == stamp for p, stamp in before.items())
    library = Library(tmp_path / "cases")
    identifier = library.create_case("Multipart fixture")["id"]
    try:

        def remember(collection):
            collection.request_archive_password = ImportPasswords(correct_password)

        report = library.import_source(identifier, folder, on_collection=remember)
        assert report["analyses"] == 1 and report["status"] == "complete"
        entries = library.collection_files(identifier)["files"]
        assert sum(x["status"] == "companion" for x in entries) == len(volumes) - 1
        assert all(p.stat().st_ctime_ns == stamp for p, stamp in before.items())
    finally:
        library.close()


def test_ar_and_cpio_readers_dispatch_regular_members(tmp_path):
    require("ar")
    # Ordinary ar package format and newc CPIO: synthetic CSV, no host data.
    cpio = tmp_path / "fixture.cpio"

    def entry(name, data):
        raw = name.encode() + b"\0"
        fields = (1, 0o100644, 0, 0, 1, 0, len(data), 0, 0, 0, 0, len(raw), 0)
        header = b"070701" + b"".join(f"{value:08x}".encode() for value in fields)
        item = header + raw
        item += b"\0" * (-len(item) % 4)
        item += data
        item += b"\0" * (-len(item) % 4)
        return item

    cpio.write_bytes(entry("table.csv", CSV) + entry("TRAILER!!!", b""))
    ar = tmp_path / "fixture.ar"
    name = b"table.csv/"
    header = (
        name.ljust(16)
        + b"0".ljust(12)
        + b"0".ljust(6)
        + b"0".ljust(6)
        + b"100644".ljust(8)
        + str(len(CSV)).encode().ljust(10)
        + b"`\n"
    )
    ar.write_bytes(b"!<arch>\n" + header + CSV + (b"\n" if len(CSV) % 2 else b""))
    for source in (ar, cpio):
        files, problems = archives.extract(source, tmp_path / (source.suffix[1:] + "-out"))
        assert not problems and len(files) == 1 and files[0].read_bytes() == CSV


def test_unix_compress_single_stream_without_declared_size(tmp_path):
    require("compress")
    # A valid small .Z LZW stream containing literal 9-bit codes, without a
    # stored uncompressed size. This exercises the bounded stream decoder.
    bits = sum(value << (9 * index) for index, value in enumerate(CSV))
    source = tmp_path / "table.csv.Z"
    source.write_bytes(b"\x1f\x9d\x90" + bits.to_bytes((9 * len(CSV) + 7) // 8, "little"))
    files, problems = archives.extract(source, tmp_path / "out")
    assert not problems and files[0].read_bytes() == CSV


def test_openssl_success_is_not_reported_as_unread(tmp_path):
    from fireblade.web.service import Library

    source = make_openssl(tmp_path, CSV)
    renamed = tmp_path / "table.csv.enc"
    source.rename(renamed)
    library = Library(tmp_path / "cases")
    identifier = library.create_case("Authenticated-status fixture")["id"]
    try:

        def remember(collection):
            collection.request_archive_password = ImportPasswords(correct_password)

        outcome = library.import_source(identifier, renamed, on_collection=remember)
        assert outcome["analyses"] == 1 and outcome["status"] == "complete"
        receipt = next(
            item
            for item in library.collection_files(identifier)["files"]
            if item["name"] == renamed.name
        )
        assert receipt["status"] == "complete" and "Integrity caution" in receipt["reason"]
    finally:
        library.close()


SHORT_MAGIC_NOISE = bytes.fromhex("aace16698dd6511a8b36a658") + bytes(range(256)) * 4


@pytest.mark.parametrize(
    "magic",
    [b"\x60\xea", b"\x71\xc7", b"\xc7\x71", b"\x1f\x9d"],
    ids=["arj", "cpio-le", "cpio-be", "compress"],
)
def test_two_byte_archive_magic_alone_does_not_claim_an_opaque_binary(tmp_path, magic):
    # About one binary in 16,384 starts with one of these short signatures by
    # chance. Without a consistent header it stays in the binary inventory
    # instead of becoming an archive the decoder then fails to open.
    source = tmp_path / "blob.dat"
    source.write_bytes(magic + SHORT_MAGIC_NOISE)
    assert external_archives.detect(source.read_bytes()[:4096], source.name) is None
    assert archives.archive_kind(source) is None


def test_consistent_short_magic_headers_are_still_archives(tmp_path):
    arj = (Path(__file__).parents[1] / "fixtures/import-audit-archives/synthetic.arj").read_bytes()
    assert external_archives.detect(arj[:4096], "capture.payload") == "arj"
    # A binary little-endian CPIO entry ("070707" stored as c7 71).
    name = b"table.csv\0"
    fields = (0o070707, 1, 2, 0o100644, 0, 0, 1, 0, 0, 0, len(name), 0, len(CSV))
    header = b"".join(value.to_bytes(2, "little") for value in fields)
    cpio = header + name + CSV
    assert external_archives.detect(cpio, "capture.payload") == "cpio"
    big = b"".join(value.to_bytes(2, "big") for value in fields) + name + CSV
    assert external_archives.detect(big, "capture.payload") == "cpio"
    assert external_archives.detect(b"\x1f\x9d\x90" + CSV, "capture.payload") == "compress"
    # A damaged archive keeps its declared name as the format decision.
    assert external_archives.detect(b"\x60\xea" + SHORT_MAGIC_NOISE, "evidence.arj") == "arj"
