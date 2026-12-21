"""Bounded, offline adapters for additional archive/encryption formats.

Only trusted installed readers execute. Evidence paths are arguments, never shell
code; members flow through stdout rather than an extraction command that could
write archive-controlled paths. Passwords travel through anonymous pipes, never
arguments, environment values, reports, or temporary files. A failed decoder's
partial plaintext is discarded before anything is published.
"""

import base64
import contextlib
import os
import re
import selectors
import shutil
import signal
import subprocess
import tempfile
import time
import zlib
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from fireblade.core.protected_zip import BadArchivePassword, ImportPasswords

MAX_METADATA = 64 * 1024**2
MAX_DIAGNOSTIC = 64 * 1024
COMMAND_TIMEOUT = 60 * 60
TOOL_DIRECTORY = Path("/opt/fireblade/archive-tools")

# Restrict this adapter to archive formats. Disk images, PE files and office
# documents retain their own forensic readers even though 7-Zip can open them.
ARCHIVE_SUFFIXES = {
    ".7z": "7zip",
    ".rar": "rar",
    ".cab": "cab",
    ".cpio": "cpio",
    ".ar": "ar",
    ".deb": "ar",
    ".udeb": "ar",
    ".xar": "xar",
    ".arj": "arj",
    ".lzh": "lzh",
    ".lha": "lzh",
    ".z": "compress",
    ".taz": "compress",
    ".rpm": "rpm",
}
ARCHIVE_MAGIC = (
    (b"7z\xbc\xaf\x27\x1c", "7zip"),
    (b"Rar!\x1a\x07", "rar"),
    (b"MSCF\0\0\0\0", "cab"),
    (b"!<arch>\n", "ar"),
    (b"070701", "cpio"),
    (b"070702", "cpio"),
    (b"070707", "cpio"),
    (b"\x71\xc7", "cpio"),
    (b"\xc7\x71", "cpio"),
    (b"xar!\0", "xar"),
    (b"\x60\xea", "arj"),
    (b"\x1f\x9d", "compress"),
    (b"\xed\xab\xee\xdb", "rpm"),
)
ENCRYPTION_SUFFIXES = {".gpg": "openpgp", ".pgp": "openpgp", ".age": "age", ".enc": "openssl"}
ENCRYPTION_MAGIC = (
    (b"-----BEGIN PGP MESSAGE-----", "openpgp"),
    (b"Salted__", "openssl"),
    (b"age-encryption.org/v1", "age"),
    (b"-----BEGIN AGE ENCRYPTED FILE-----", "age"),
)
COMPRESSION_KINDS = frozenset({"compress"})
ARCHIVE_KINDS = frozenset(ARCHIVE_SUFFIXES.values()) - COMPRESSION_KINDS
ENCRYPTION_KINDS = frozenset(ENCRYPTION_SUFFIXES.values())
KINDS = ARCHIVE_KINDS | ENCRYPTION_KINDS | COMPRESSION_KINDS
_RAW_SPLIT_TYPES = "tar|tgz|gz|tbz|tbz2|bz2|txz|xz|lzma|tzst|zst|zstd|lz4|z|taz"
_NUMBERED_SPLIT_TYPES = rf"(?:7z|zip|rar|{_RAW_SPLIT_TYPES})"

# Salted OpenSSL enc does not identify its cipher/KDF in the file. Ask the
# examiner for the known acquisition profile instead of guessing credentials.
OPENSSL_PROFILES = (
    ("aes256-pbkdf2", "AES-256-CBC · PBKDF2 / SHA-256 (10,000 iterations)"),
    ("aes192-pbkdf2", "AES-192-CBC · PBKDF2 / SHA-256 (10,000 iterations)"),
    ("aes128-pbkdf2", "AES-128-CBC · PBKDF2 / SHA-256 (10,000 iterations)"),
    ("aes256-sha256", "AES-256-CBC · legacy SHA-256"),
    ("aes256-md5", "AES-256-CBC · legacy MD5"),
    ("aes192-sha256", "AES-192-CBC · legacy SHA-256"),
    ("aes192-md5", "AES-192-CBC · legacy MD5"),
    ("aes128-sha256", "AES-128-CBC · legacy SHA-256"),
    ("aes128-md5", "AES-128-CBC · legacy MD5"),
)


def _packet(prefix, offset=0):
    """Read only the bounded first OpenPGP packet header and declared length."""
    if offset >= len(prefix) or not prefix[offset] & 0x80:
        return None
    first = prefix[offset]
    offset += 1
    if first & 0x40:
        tag = first & 63
        if offset >= len(prefix):
            return None
        length = prefix[offset]
        offset += 1
        if 192 <= length < 224:
            if offset >= len(prefix):
                return None
            length = ((length - 192) << 8) + prefix[offset] + 192
            offset += 1
        elif length == 255:
            if offset + 4 > len(prefix):
                return None
            length = int.from_bytes(prefix[offset : offset + 4], "big")
            offset += 4
        elif length >= 224:
            length = 1 << (length & 31)
    else:
        tag = (first >> 2) & 15
        width = (1, 2, 4, 0)[first & 3]
        if not width or offset + width > len(prefix):
            return None
        length = int.from_bytes(prefix[offset : offset + width], "big")
        offset += width
    return tag, offset, length


def openpgp_message(prefix):
    # Public keyrings are not encrypted messages; never infer from '.gpg' alone.
    first = _packet(prefix)
    if not first:
        return False
    tag, start, length = first
    if tag not in (1, 3) or not 4 <= length <= 4096 or start >= len(prefix):
        return False
    if prefix[start] not in (3, 4, 5, 6):
        return False
    next_packet = _packet(prefix, start + length)
    return bool(next_packet and next_packet[0] in (1, 3, 9, 18, 20))


def _openssl_base64(prefix):
    """Recognize the ASCII form of the ordinary salted OpenSSL envelope."""
    compact = b"".join(prefix[:64].split())[:12]
    if len(compact) != 12 or not compact.startswith(b"U2FsdGVk"):
        return False
    try:
        return base64.b64decode(compact, validate=True).startswith(b"Salted__")
    except ValueError:
        return False


def split_kind(name):
    leaf = Path(str(name)).name.casefold()
    if re.search(rf"\.{_NUMBERED_SPLIT_TYPES}\.\d{{3,}}$", leaf) or re.search(r"\.z\d{2,}$", leaf):
        return "7zip"
    if re.search(r"\.r\d{2,}$", leaf) or re.search(r"\.part\d+\.rar$", leaf):
        return "rar"
    return None


NESTED_VOLUME_REASON = "Nested archive volume requires its siblings. Extract the set into one folder and import it together."


def volume_kind(path):
    """Identify a selected on-disk volume, including the final part of a spanned ZIP."""
    path = Path(path)
    kind = split_kind(path.name)
    if not kind and path.suffix.casefold() == ".zip" and volume_paths(path):
        kind = "7zip"
    return kind


def volume_paths(path):
    """Return the primary and adjacent, regular companion volumes in order."""
    path = Path(path)
    name = path.name.casefold()
    part = re.fullmatch(r"(.*)\.part(\d+)\.rar", name)
    split = re.fullmatch(rf"(.*\.{_NUMBERED_SPLIT_TYPES})\.(\d{{3,}})", name)
    old_rar = re.fullmatch(r"(.*)\.(?:rar|r\d{2,})", name)
    split_zip = re.fullmatch(r"(.*)\.(?:zip|z\d{2,})", name)
    if part:
        pattern = re.compile(re.escape(part[1]) + r"\.part(\d+)\.rar$")
        primary_number = 1
    elif split:
        pattern = re.compile(re.escape(split[1]) + r"\.(\d{3,})$")
        primary_number = 1
    elif old_rar:
        pattern = re.compile(re.escape(old_rar[1]) + r"\.(rar|r\d{2,})$")
        primary_number = -1
    elif split_zip:
        pattern = re.compile(re.escape(split_zip[1]) + r"\.(zip|z\d{2,})$")
        primary_number = -1
    else:
        return ()
    matches = {}
    try:
        for item in path.parent.iterdir():
            match = pattern.fullmatch(item.name.casefold())
            if not match or item.is_symlink() or not item.is_file():
                continue
            value = match[1]
            number = (
                -1 if value in ("rar", "zip") else int(value[1:] if value[0] in "rz" else value)
            )
            if number in matches:
                return ()  # ambiguous volume names: let the decoder report it
            matches[number] = item
    except OSError:
        return ()
    if primary_number not in matches or len(matches) < 2:
        return ()
    return tuple(matches[number] for number in sorted(matches))


def _arj_header(prefix):
    """An ARJ main header: bounded basic header, main-header type and its CRC-32."""
    size = int.from_bytes(prefix[2:4], "little")
    if not 30 <= size <= 2600 or len(prefix) < 8 + size:
        return False
    header = prefix[4 : 4 + size]
    return (
        header[0] <= size
        and header[6] == 2
        and zlib.crc32(header) == int.from_bytes(prefix[4 + size : 8 + size], "little")
    )


def _binary_cpio_header(prefix):
    """A binary CPIO entry: a NUL-terminated name of its declared length."""
    if len(prefix) < 28:
        return False
    order = "little" if prefix[:2] == b"\xc7\x71" else "big"
    size = int.from_bytes(prefix[20:22], order)
    if not 2 <= size <= 4096 or len(prefix) < 26 + size:
        return False
    name = prefix[26 : 26 + size]
    return name[-1] == 0 and 0 not in name[:-1] and name[:-1].isascii()


def _compress_header(prefix):
    """UNIX compress: 9 to 16 code bits and the reserved flag bits clear."""
    return len(prefix) >= 3 and not prefix[2] & 0x60 and 9 <= prefix[2] & 0x1F <= 16


# A two-byte signature matches one opaque binary in 65,536 by chance. These
# formats are claimed by content only when their first header is consistent;
# a damaged file keeps its declared archive name as the format decision.
SHORT_MAGIC_CHECKS = {
    "arj": _arj_header,
    "cpio": _binary_cpio_header,
    "compress": _compress_header,
}


def detect(prefix, name):
    for magic, kind in ARCHIVE_MAGIC + ENCRYPTION_MAGIC:
        if prefix.startswith(magic):
            check = SHORT_MAGIC_CHECKS.get(kind) if len(magic) == 2 else None
            if check is None or check(prefix):
                return kind
            break
    # LHA/LArc identifies its compression method at offset two rather than
    # the start of the header; the usual header levels store their level at 20.
    if (
        len(prefix) >= 21
        and prefix[20] <= 3
        and re.fullmatch(rb"-l(?:h[0-9d]|z[45s])-", prefix[2:7])
    ):
        return "lzh"
    if openpgp_message(prefix):
        return "openpgp"
    if _openssl_base64(prefix):
        return "openssl"
    name = PurePosixPath(str(name).replace("\\", "/")).name.casefold()
    suffix = Path(name).suffix
    if volume := split_kind(name):
        return volume
    if suffix in ARCHIVE_SUFFIXES:
        return ARCHIVE_SUFFIXES[suffix]
    # Name-based detection is appropriate for a damaged encrypted *archive*,
    # but not plain .gpg public keyrings or arbitrary .enc binary artifacts.
    if suffix in ENCRYPTION_SUFFIXES and name[: -len(suffix)].endswith(
        (".tar", ".tar.gz", ".tgz", ".zip", ".7z", ".rar", ".csv", ".json", ".log")
    ):
        return ENCRYPTION_SUFFIXES[suffix]
    return None


def decoded_name(name):
    leaf = PurePosixPath(str(name).replace("\\", "/")).name
    suffix = Path(leaf).suffix.casefold()
    if suffix == ".taz":
        return leaf[:-4] + ".tar"
    if suffix == ".z":
        return leaf[:-2] or "decompressed"
    if suffix in ENCRYPTION_SUFFIXES:
        return leaf[: -len(suffix)] or "decrypted"
    # A misleading archive extension must not cause a second incorrect decoder.
    return leaf + ".decrypted"


def tool(name):
    directory = Path(os.environ.get("FIREBLADE_ARCHIVE_TOOLS", str(TOOL_DIRECTORY)))
    if os.name == "nt" and name == "7zz":
        # A document directory may be the current directory on Windows.
        # Resolve this decoder only from configured or installed locations.
        candidates = []
        if os.environ.get("FIREBLADE_ARCHIVE_TOOLS"):
            candidates.extend((directory / "7zz.exe", directory / "7z.exe"))
        for key in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)"):
            if location := os.environ.get(key):
                candidates.append(Path(location) / "7-Zip" / "7z.exe")
        for candidate in candidates:
            if candidate.is_absolute() and candidate.is_file():
                return str(candidate.resolve())
        raise ValueError("Archive decoder 7-Zip is unavailable in this Host installation")
    configured = directory / name
    if configured.is_file() and os.access(configured, os.X_OK):
        return str(configured.resolve())
    available = shutil.which(name)
    if available:
        return available
    raise ValueError(f"Archive decoder {name} is unavailable in this Host installation")


def available(kind):
    try:
        if kind in ARCHIVE_KINDS | COMPRESSION_KINDS:
            tool("7zz")
        elif kind == "age":
            tool("age")
            tool("age-plugin-batchpass")
        elif kind == "openpgp":
            tool("gpg")
        elif kind == "openssl":
            tool("openssl")
        else:
            return False
        return True
    except ValueError:
        return False


def _password_line(password):
    if (
        not isinstance(password, bytes)
        or not password
        or len(password) > ImportPasswords.MAX_PASSWORD_BYTES
        or any(c in password for c in (b"\n", b"\r", b"\0"))
    ):
        raise ValueError("This decoder requires a non-empty single-line password")
    return password + b"\n"


def _windows_decoder(args, maximum, check, password, output, env, *, input_data=None):
    """Drain both Windows anonymous pipes while the caller checks limits and cancellation."""
    diagnostic = bytearray()

    def read_output(stream):
        while block := stream.read(64 * 1024):
            if len(block) > maximum - output.tell():
                raise ValueError("Archive expansion limit reached")
            output.write(block)

    def read_errors(stream):
        while block := stream.read(64 * 1024):
            diagnostic.extend(block[: MAX_DIAGNOSTIC - len(diagnostic)])

    def write_input(stream, data):
        with contextlib.suppress(BrokenPipeError), stream:
            stream.write(data)

    pending_input = (
        input_data
        if input_data is not None
        else (_password_line(password) if password is not None else None)
    )
    with (
        subprocess.Popen(
            args,
            stdin=subprocess.PIPE if pending_input is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            creationflags=subprocess.CREATE_NO_WINDOW,
        ) as proc,
        ThreadPoolExecutor(max_workers=3) as pool,
    ):
        deadline = time.monotonic() + COMMAND_TIMEOUT
        try:
            pending = {pool.submit(read_output, proc.stdout), pool.submit(read_errors, proc.stderr)}
            if pending_input is not None:
                pending.add(pool.submit(write_input, proc.stdin, pending_input))
            while pending or proc.poll() is None:
                check()
                if time.monotonic() >= deadline:
                    raise ValueError("Archive decoder time limit reached")
                if pending:
                    done, pending = wait(pending, timeout=0.1, return_when=FIRST_COMPLETED)
                    for future in done:
                        future.result()
                else:
                    with contextlib.suppress(subprocess.TimeoutExpired):
                        proc.wait(timeout=0.1)
            output.seek(0)
            return proc.returncode, bytes(diagnostic), output
        finally:
            # Killing the leaf decoder releases blocked pipe workers before join.
            if proc.poll() is None:
                proc.kill()
                proc.wait()


def _run(
    args, maximum, check, password=None, *, age_fd=False, gpg_fd=False, input_data=None, home=None
):
    """Return a verified process result and an anonymous, bounded output spool."""
    if maximum < 0:
        raise ValueError("Archive expansion limit reached")
    output = tempfile.SpooledTemporaryFile(max_size=1024 * 1024)
    diagnostic = bytearray()
    proc = None
    read_fd = None
    try:
        # Do not expose deployment secrets or inherited key settings to native readers.
        env = {"PATH": os.defpath, "LC_ALL": "C.UTF-8", "LANG": "C.UTF-8"}
        if home is not None:
            # Some GnuPG builds need HOME when starting an agent. Never use
            # the Host account's keyring or config for an evidence identity.
            env.update(HOME=home, GNUPGHOME=home)
        if os.name == "nt":
            if age_fd or gpg_fd:
                raise ValueError(
                    "Decoder requires separate password descriptors unavailable on Windows"
                )
            return _windows_decoder(
                args, maximum, check, password, output, env, input_data=input_data
            )
        kwargs = {}
        if age_fd or gpg_fd:
            read_fd, write_fd = os.pipe()
            try:
                os.write(write_fd, _password_line(password) if password else b"\n")
            finally:
                os.close(write_fd)
            if age_fd:
                plugin = tool("age-plugin-batchpass")
                env["PATH"] = str(Path(plugin).parent) + os.pathsep + env.get("PATH", "")
                env["AGE_PASSPHRASE_FD"] = str(read_fd)
            else:
                args = [args[0], "--passphrase-fd", str(read_fd), *args[1:]]
            kwargs["pass_fds"] = (read_fd,)
        proc = subprocess.Popen(
            args,
            stdin=subprocess.PIPE
            if input_data is not None or (password is not None and not (age_fd or gpg_fd))
            else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            start_new_session=True,
            **kwargs,
        )
        if read_fd is not None:
            os.close(read_fd)
            read_fd = None
        pending = (
            input_data
            if input_data is not None
            else (_password_line(password) if proc.stdin is not None else b"")
        )
        sent = 0
        deadline = time.monotonic() + COMMAND_TIMEOUT
        with selectors.DefaultSelector() as selector:
            selector.register(proc.stdout, selectors.EVENT_READ, True)
            selector.register(proc.stderr, selectors.EVENT_READ, False)
            if proc.stdin is not None:
                os.set_blocking(proc.stdin.fileno(), False)
                selector.register(proc.stdin, selectors.EVENT_WRITE, "input")
            while selector.get_map():
                check()
                if time.monotonic() > deadline:
                    raise ValueError("Archive decoder time limit reached")
                for event, _ in selector.select(0.2):
                    if event.data == "input":
                        try:
                            if sent < len(pending):
                                sent += os.write(
                                    event.fileobj.fileno(), pending[sent : sent + 4096]
                                )
                        except BlockingIOError:
                            continue
                        except BrokenPipeError:
                            sent = len(pending)
                        if sent >= len(pending):
                            selector.unregister(event.fileobj)
                            event.fileobj.close()
                        continue
                    block = os.read(event.fileobj.fileno(), 64 * 1024)
                    if not block:
                        selector.unregister(event.fileobj)
                    elif event.data:
                        if len(block) > maximum - output.tell():
                            raise ValueError("Archive expansion limit reached")
                        output.write(block)
                    elif len(diagnostic) < MAX_DIAGNOSTIC:
                        diagnostic.extend(block[: MAX_DIAGNOSTIC - len(diagnostic)])
        try:
            rc = proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            raise ValueError("Archive decoder did not exit after completing its output") from None
        output.seek(0)
        return rc, bytes(diagnostic), output
    except BaseException:
        output.close()
        raise
    finally:
        if read_fd is not None:
            os.close(read_fd)
        if proc is not None:
            if proc.poll() is None:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
            if proc.stdout is not None:
                proc.stdout.close()
            if proc.stderr is not None:
                proc.stderr.close()
            if proc.stdin is not None and not proc.stdin.closed:
                proc.stdin.close()


@contextlib.contextmanager
def volume_source(source, check):
    """Expose only the inventoried regular volumes to an auto-volume decoder."""
    source = Path(source)
    if not split_kind(source.name) and source.suffix.casefold() not in (".rar", ".zip"):
        yield source
        return
    volumes = volume_paths(source) or (source,)

    # Check contiguous positions ourselves. A raw split decoder can otherwise
    # successfully open only .001, silently ignoring a visible .003 across a
    # missing .002. A later selected volume also cannot substitute for .001.
    def position(path):
        name = path.name.casefold()
        if match := re.search(rf"\.{_NUMBERED_SPLIT_TYPES}\.(\d{{3,}})$", name):
            return int(match[1])
        if match := re.search(r"\.part(\d+)\.rar$", name):
            return int(match[1])
        if match := re.search(r"\.r(\d{2,})$", name):
            return int(match[1]) + 2  # .rar first, then .r00, .r01...
        if match := re.search(r"\.z(\d{2,})$", name):
            number = int(match[1])
            return number + 1 if number else 0  # .zip first, then .z01...
        return 1

    if [position(part) for part in volumes] != list(range(1, len(volumes) + 1)):
        raise ValueError("Missing or nonconsecutive archive volumes")
    with tempfile.TemporaryDirectory(prefix="kogarasu-volumes-") as folder:
        target = Path(folder)
        for volume in volumes:
            check()
            if volume.is_symlink() or not volume.is_file():
                raise ValueError("Archive volume is not a regular evidence file")
            destination = target / volume.name
            # Hard-linking changes the source inode's ctime. Preserve evidence
            # metadata as well as bytes, and expose only the known volumes.
            with volume.open("rb") as incoming, destination.open("xb") as outgoing:
                while block := incoming.read(1024 * 1024):
                    check()
                    outgoing.write(block)
        yield target / volumes[0].name


@contextlib.contextmanager
def source_path(incoming, consume, check, original=None):
    """External readers need a seekable path; nested members spool privately."""
    if original is not None:
        yield Path(original)
        return
    with tempfile.TemporaryDirectory(prefix="kogarasu-archive-") as folder:
        target = Path(folder) / "member"
        with target.open("xb") as output:
            while block := incoming.read(1024 * 1024):
                check()
                consume(len(block))
                output.write(block)
        yield target


@contextlib.contextmanager
def password_cache(request):
    own = request is not None and not isinstance(request, ImportPasswords)
    passwords = ImportPasswords(request) if own else request
    try:
        yield passwords
    finally:
        if own:
            passwords.clear()


def _unlock(passwords, label, operation, *, profiles=None, cache=True):
    if passwords is None:
        raise ValueError("A password is required for this encrypted archive")
    return passwords.verified(label, operation, profiles=profiles, cache=cache)


@dataclass(frozen=True)
class Member:
    name: str
    size: int
    encrypted: bool
    directory: bool
    regular: bool
    times: dict
    block: str | None = None
    crc32: int | None = None


def _listing(stream, maximum, *, kind=None):
    """Strict machine listing: never interpret archive-controlled paths as commands."""
    records = []
    current = {}

    def finish():
        if not current:
            return
        if "Path" not in current or "Size" not in current:
            raise ValueError("Incomplete archive member metadata")
        name = current["Path"]
        if not name or "\0" in name or "\r" in name or "\n" in name:
            raise ValueError("Unsupported archive member name")
        member_type = current.get("Type")
        # 7-Zip exposes the XAR table of contents as a synthetic extra entry.
        # Keep real members only (a similarly named real file has a type and ID).
        if kind == "xar" and name == "[TOC].xml" and not member_type and not current.get("ID"):
            current.clear()
            return
        if len(records) >= maximum:
            raise ValueError("Archive member limit reached")
        attrs = current.get("Attributes", "").split()
        mode = current.get("Mode", "")
        directory = (
            current.get("Folder") == "+"
            or bool(attrs and attrs[0].startswith("D"))
            or mode.startswith("d")
            or (kind == "xar" and member_type == "directory")
        )
        unix = next((v for v in attrs if len(v) >= 10 and v[0] in "-dlbcps"), "")
        if not unix and mode and mode[0] in "-dlbcps":
            unix = mode
        regular = (
            not directory
            and (kind != "xar" or member_type == "file")
            and not any(
                current.get(k) not in (None, "", "-")
                for k in ("Symbolic Link", "Hard Link", "Copy Link", "Alternate Stream")
            )
            and (not unix or unix[0] == "-")
        )
        try:
            # XAR files with no data element are legitimate zero-byte files.
            # XAR directory/special entries also omit Size. Do not infer
            # unknown sizes for regular data entries or other formats.
            no_data = kind == "xar" and not current.get("Packed Size") and not current.get("Offset")
            size = int(current["Size"] or ("0" if directory or no_data else "-1"))
        except ValueError:
            raise ValueError("Invalid archive member size") from None
        if size < 0:
            raise ValueError("Invalid archive member size")
        times = {"modified": None, "created": None}
        if current.get("Modified"):
            times["archive_modified_local"] = current["Modified"]
        crc = current.get("CRC", "")
        records.append(
            Member(
                name,
                size,
                current.get("Encrypted") == "+",
                directory,
                regular,
                times,
                current.get("Block"),
                int(crc, 16) if re.fullmatch(r"[a-fA-F0-9]{8}", crc) else None,
            )
        )
        current.clear()

    for raw in stream:
        line = raw.decode("utf-8", "strict").rstrip("\r\n")
        if not line:
            finish()
        elif not current and (
            line == "Enter password:"
            or (os.name == "nt" and not records and line == "Enter password (will not be echoed):")
        ):
            continue
        elif " = " in line:
            key, value = line.split(" = ", 1)
            if key in current or (not current and key != "Path"):
                raise ValueError("Ambiguous archive member listing")
            current[key] = value
        else:
            raise ValueError("Ambiguous archive member listing")
    finish()
    return records


class ExternalArchive:
    """List and read 7-Zip-supported members without extracting to their paths."""

    def __init__(self, source, label, passwords, check, max_members, *, kind=None):
        self.source = str(Path(source).resolve())
        self.label, self.passwords, self.check = label, passwords, check
        self.command = tool("7zz")
        self.max_members = max_members
        self.header_encrypted = False
        if kind is None:
            with open(self.source, "rb") as incoming:
                kind = detect(incoming.read(4096), self.source)
        self.kind = kind
        # 7-Zip silently opens an RPM's or Debian package's compressed
        # payload by default, and may then list a nameless, unknown-size
        # inner stream (or omit the package's control archive). Keep the
        # outer payload members and let our bounded recursive readers open them.
        if kind == "rpm":
            self.format_options = ["-tRpm"]
        elif kind == "ar":
            self.format_options = ["-tAr"]
        elif re.search(rf"\.(?:{_RAW_SPLIT_TYPES})\.\d{{3,}}$", Path(self.source).name.casefold()):
            # The numbered parts of a raw compressed stream/TAR form an
            # implicit outer split container. Reassemble exact bytes first;
            # the subsequent native reader understands the stream's integrity.
            self.format_options = ["-tSplit"]
        else:
            self.format_options = []

    def members(self):
        def listing(password):
            rc, error, result = _run(
                [
                    self.command,
                    "l",
                    *self.format_options,
                    "-slt",
                    "-ba",
                    "-sccUTF-8",
                    "-bsp0",
                    "-bse2",
                    "--",
                    self.source,
                ],
                MAX_METADATA,
                self.check,
                password,
            )
            with result:
                if rc:
                    prefix = result.read(MAX_DIAGNOSTIC) + error
                    if (
                        b"Enter password" in prefix
                        or b"Wrong password" in prefix
                        or b"encrypted archive" in prefix
                    ):
                        raise BadArchivePassword()
                    raise ValueError(
                        f"Archive listing failed (decoder status {rc}); check format and volume completeness"
                    )
                return _listing(result, self.max_members, kind=self.kind)

        try:
            return listing(None)
        except BadArchivePassword:
            self.header_encrypted = True
            return _unlock(self.passwords, self.label, listing)

    @contextlib.contextmanager
    def open(self, member):
        def extract(password):
            rc, error, result = _run(
                [
                    self.command,
                    "x",
                    *self.format_options,
                    "-so",
                    "-spd",
                    "-ssc",
                    "-sccUTF-8",
                    "-bso0",
                    "-bsp0",
                    "-bse2",
                    "-i!" + member.name,
                    "--",
                    self.source,
                ],
                member.size,
                self.check,
                password,
            )
            if rc:
                result.close()
                if (
                    b"Wrong password" in error
                    or b"encrypted file" in error
                    or b"encrypted archive" in error
                    or b"Enter password" in error
                ):
                    raise BadArchivePassword()
                raise ValueError(f"Archive member failed integrity/decoding (decoder status {rc})")
            result.seek(0, 2)
            if result.tell() != member.size:
                result.close()
                raise ValueError("Archive member length does not match its declared size")
            result.seek(0)
            return result

        if member.encrypted or self.header_encrypted:
            result = _unlock(self.passwords, self.label, extract)
        else:
            try:
                result = extract(None)
            except BadArchivePassword:
                # Encrypted headers can require the password even for a plain member.
                result = _unlock(self.passwords, self.label, extract)
        with result:
            yield result


def _gpg(source, maximum, check, password):
    with tempfile.TemporaryDirectory(prefix="kogarasu-gpg-") as home:
        args = [
            tool("gpg"),
            "--no-options",
            "--homedir",
            home,
            "--batch",
            "--no-tty",
            "--no-symkey-cache",
            "--no-autostart",
            "--pinentry-mode",
            "loopback",
            "--passphrase-fd",
            "0",
            "--status-fd",
            "2",
            "--output",
            "-",
            "--decrypt",
            str(source),
        ]
        rc, error, result = _run(args, maximum, check, password, home=home)
        if rc or b"[GNUPG:] DECRYPTION_OKAY" not in error:
            result.close()
            # GnuPG also emits DECRYPTION_FAILED for truncated/corrupt
            # ciphertext *after* the correct key opened the plaintext packet.
            # Only retry an actual credential rejection; the partial plaintext
            # has already been discarded. A mixed recipient/password envelope
            # can legitimately report NO_SECKEY for its unused recipient too.
            if b"[GNUPG:] PLAINTEXT " not in error and b"[GNUPG:] BADMDC" not in error:
                if (
                    b"BAD_PASSPHRASE" in error
                    or b"Bad session key" in error
                    or (b"NEED_PASSPHRASE_SYM" in error and password is None)
                ):
                    raise BadArchivePassword()
                if b"NO_SECKEY" in error and b"NEED_PASSPHRASE_SYM" not in error:
                    raise ValueError(
                        "OpenPGP public-key encryption requires the recipient's private key; a password alone cannot decrypt it"
                    )
            raise ValueError("OpenPGP decoding or integrity verification failed")
        return result


def _age(source, maximum, check, password):
    rc, error, result = _run(
        [tool("age"), "-d", "-j", "batchpass", str(source)], maximum, check, password, age_fd=True
    )
    if rc:
        result.close()
        if b"incorrect passphrase" in error.lower() or b"incorrect password" in error.lower():
            raise BadArchivePassword()
        if b"no identity matched" in error.lower() or b"no matching keys" in error.lower():
            raise ValueError(
                "age recipient encryption requires its private identity; a password alone cannot decrypt it"
            )
        raise ValueError("age decoding or authentication failed")
    return result


@contextlib.contextmanager
def _openssl_source(source, maximum, check):
    """Decode optional base64 transport wrapping into a private ciphertext spool."""
    with source.open("rb") as incoming:
        if not _openssl_base64(incoming.read(64)):
            yield source
            return
        incoming.seek(0)
        with tempfile.TemporaryDirectory(prefix="kogarasu-enc-") as folder:
            target = Path(folder) / "envelope"
            pending = b""
            ended = False
            with target.open("xb") as outgoing:
                while block := incoming.read(64 * 1024):
                    check()
                    pending += b"".join(block.split())
                    if ended and pending:
                        raise ValueError("Invalid OpenSSL base64 envelope")
                    count = len(pending) // 4 * 4
                    encoded, pending = pending[:count], pending[count:]
                    try:
                        data = base64.b64decode(encoded, validate=True)
                    except ValueError:
                        raise ValueError("Invalid OpenSSL base64 envelope") from None
                    ended |= b"=" in encoded
                    # Allow only the small salt/header/CBC padding overhead
                    # beyond the plaintext expansion budget.
                    if len(data) > maximum + 64 - outgoing.tell():
                        raise ValueError("Archive expansion limit reached")
                    outgoing.write(data)
                if pending:
                    raise ValueError("Incomplete OpenSSL base64 envelope")
            yield target


def _openssl(source, maximum, check, password, profile):
    if profile not in dict(OPENSSL_PROFILES):
        raise ValueError("Unknown OpenSSL cipher/KDF profile")
    cipher, kdf = profile.split("-")
    bits = cipher.removeprefix("aes")
    length = source.stat().st_size
    if length < 32 or length % 16 not in (0, 8):
        raise ValueError("OpenSSL enc ciphertext is incomplete or has an unsupported envelope")
    args = [tool("openssl"), "enc", "-d", f"-aes-{bits}-cbc", "-in", str(source), "-pass", "stdin"]
    if kdf == "pbkdf2":
        args.extend(["-pbkdf2", "-md", "sha256"])
        # OpenSSL 3.2+ can use 16-byte PBKDF2 salts; CBC length disambiguates
        # the two common salted envelope layouts (legacy salt was 8 bytes).
        if length % 16 == 8:
            args.extend(["-saltlen", "16"])
    else:
        if length % 16 == 8:
            raise BadArchivePassword()  # legacy profile requires an 8-byte salt
        args.extend(["-md", kdf])
    rc, error, result = _run(args, maximum, check, password)
    if rc:
        result.close()
        if b"bad decrypt" in error.lower():
            raise BadArchivePassword()
        raise ValueError(
            "OpenSSL decryption failed; verify the acquisition cipher, KDF, salt and iteration parameters"
        )
    return result


def _unarmor(prefix):
    if prefix.startswith(b"-----BEGIN "):
        try:
            lines = prefix.splitlines()
            start = next(
                i
                for i, line in enumerate(lines[1:], 1)
                if not line or not line.startswith((b"Version:", b"Comment:"))
            )
            encoded = b"".join(
                line for line in lines[start:] if line and not line.startswith((b"-----", b"="))
            )
            return base64.b64decode(encoded[: len(encoded) // 4 * 4])
        except (ValueError, StopIteration):
            return b""
    return prefix


def _recipient_encrypted(source, kind):
    with source.open("rb") as incoming:
        prefix = _unarmor(incoming.read(64 * 1024))
    if kind == "age":
        # age's unencrypted envelope names the recipient stanza types.
        return (
            prefix.startswith(b"age-encryption.org/v1")
            and b"-> scrypt " not in prefix.split(b"\n---", 1)[0]
        )
    if kind == "openpgp":
        offset, recipient = 0, False
        while packet := _packet(prefix, offset):
            tag, start, size = packet
            if tag == 3:
                return False  # symmetric session key is available
            if tag != 1:
                return recipient
            recipient = True
            offset = start + size
        return recipient
    return False


def _stop_gpg_agent(home):
    # gpgconf kills only the agent for this ephemeral homedir.
    with contextlib.suppress(OSError, ValueError, subprocess.TimeoutExpired):
        subprocess.run(
            [tool("gpgconf"), "--homedir", home, "--kill", "gpg-agent"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env={"PATH": os.defpath, "HOME": home, "GNUPGHOME": home, "LC_ALL": "C.UTF-8"},
            timeout=10,
            check=False,
        )


def _gpg_identity(source, maximum, check, password, identity):
    # The isolated mode-0700 keyring is removed and its agent is stopped even
    # on cancellation. No user's existing keyring or network keyserver is used.
    with tempfile.TemporaryDirectory(prefix="kgpg-") as folder:
        keyring = Path(folder) / "keyring"
        keyring.mkdir(mode=0o700)
        home = str(keyring)
        command = [
            tool("gpg"),
            "--no-options",
            "--homedir",
            home,
            "--batch",
            "--no-tty",
            "--no-auto-key-retrieve",
            "--pinentry-mode",
            "loopback",
            "--status-fd",
            "2",
        ]
        try:
            # Older GnuPG releases may need the key's passphrase during
            # import, not just decryption. Keep key data and password on
            # separate anonymous descriptors rather than invoking pinentry.
            rc, error, imported = _run(
                command + ["--import"],
                MAX_DIAGNOSTIC,
                check,
                password,
                gpg_fd=True,
                input_data=identity,
                home=home,
            )
            imported.close()
            if rc:
                if any(
                    marker in error.lower()
                    for marker in (
                        b"passphrase",
                        b"no valid openpgp data",
                        b"secret key import failed",
                    )
                ):
                    raise BadArchivePassword()
                raise ValueError("OpenPGP private identity import failed")
            # Start decryption with a fresh agent, not one holding transient
            # import/cache state. GnuPG 2.4.8 can otherwise reject the very
            # passphrase used to import the protected secret key.
            _stop_gpg_agent(home)
            check()
            args = command + [
                "--output",
                "-",
                "--decrypt",
                str(source),
            ]
            rc, error, result = _run(args, maximum, check, password, gpg_fd=True, home=home)
            if rc or b"[GNUPG:] DECRYPTION_OKAY" not in error:
                result.close()
                if (
                    b"[GNUPG:] PLAINTEXT " not in error
                    and b"[GNUPG:] BADMDC" not in error
                    and any(
                        marker in error
                        for marker in (
                            b"NO_SECKEY",
                            b"BAD_PASSPHRASE",
                            b"Bad passphrase",
                            b"No secret key",
                            b"public key decryption failed",
                        )
                    )
                ):
                    raise BadArchivePassword()
                raise ValueError("OpenPGP decoding or integrity verification failed")
            return result
        finally:
            _stop_gpg_agent(home)


def _age_ssh_identity(identity, password, check):
    """Unlock a supplied SSH identity in memory; age's TTY is unavailable."""
    if not identity.lstrip().startswith(
        (
            b"-----BEGIN OPENSSH PRIVATE KEY-----",
            b"-----BEGIN RSA PRIVATE KEY-----",
            b"-----BEGIN PRIVATE KEY-----",
            b"-----BEGIN ENCRYPTED PRIVATE KEY-----",
        )
    ):
        return identity
    from Crypto import IncorrectPassphraseError, PassphraseRequiredError
    from Crypto.PublicKey import ECC, RSA

    openssh = identity.lstrip().startswith(b"-----BEGIN OPENSSH PRIVATE KEY-----")
    for importer in (ECC.import_key, RSA.import_key):
        check()
        try:
            key = importer(
                identity,
                passphrase=password or None,
                max_iteration_count=1024 if openssh else None,
                max_memory=64 * 1024**2,
            )
        except (IncorrectPassphraseError, PassphraseRequiredError):
            raise BadArchivePassword() from None
        except (ValueError, TypeError, IndexError):
            continue
        check()
        if not key.has_private():
            raise ValueError("A private SSH identity is required")
        # age supports the unencrypted PEM encodings over stdin. The
        # clear key is never written to a file, argument or environment.
        exported = key.export_key(format="PEM")
        return exported.encode("ascii") if isinstance(exported, str) else exported
    raise ValueError("Unsupported SSH private identity format or resource limit")


def _age_identity(source, maximum, check, password, identity):
    if identity.startswith((b"age-encryption.org/v1", b"-----BEGIN AGE ENCRYPTED FILE-----")):
        if not password:
            raise BadArchivePassword()
        rc, error, decoded = _run(
            [tool("age"), "-d", "-j", "batchpass"],
            1024 * 1024,
            check,
            password,
            age_fd=True,
            input_data=identity,
        )
        with decoded:
            if rc:
                if b"incorrect passphrase" in error.lower():
                    raise BadArchivePassword()
                raise ValueError("Encrypted age identity could not be decoded")
            identity = decoded.read()
    identity = _age_ssh_identity(identity, password, check)
    rc, error, result = _run(
        [tool("age"), "-d", "-i", "-", str(source)], maximum, check, input_data=identity
    )
    if rc:
        result.close()
        if any(
            marker in error.lower()
            for marker in (
                b"no identity matched",
                b"no matching keys",
                b"invalid identity",
                b"error reading identity",
            )
        ):
            raise BadArchivePassword()
        raise ValueError("age identity could not decrypt or authenticate the evidence")
    return result


@contextlib.contextmanager
def decrypted(source, kind, label, passwords, maximum, check):
    source = Path(source).resolve()
    if kind in ENCRYPTION_KINDS:
        # Check the offline reader before requesting a password or private identity.
        tool("gpg" if kind == "openpgp" else kind)
    if kind == "compress":
        rc, _, result = _run(
            [tool("7zz"), "x", "-so", "-bso0", "-bsp0", "-bse2", "--", str(source)], maximum, check
        )
        if rc:
            result.close()
            raise ValueError("Unix Compress decoding failed")
    elif kind in ("openpgp", "age") and _recipient_encrypted(source, kind):
        if passwords is None:
            raise ValueError(f"A private {kind} identity is required for this encrypted archive")
        decoder = _gpg_identity if kind == "openpgp" else _age_identity
        result = passwords.identity(
            label,
            kind,
            lambda password, identity: decoder(source, maximum, check, password, identity),
        )
    elif kind == "openpgp":
        result = _unlock(passwords, label, lambda password: _gpg(source, maximum, check, password))
    elif kind == "age":
        tool("age-plugin-batchpass")
        result = _unlock(passwords, label, lambda password: _age(source, maximum, check, password))
    elif kind == "openssl":
        # OpenSSL enc is not authenticated: padding success alone does not verify
        # a credential, so never promote that password into the verified cache.
        with _openssl_source(source, maximum, check) as binary:
            result = _unlock(
                passwords,
                label,
                lambda password, profile: _openssl(binary, maximum, check, password, profile),
                profiles=OPENSSL_PROFILES,
                cache=False,
            )
    else:
        raise ValueError("Unsupported encryption format")
    with result:
        yield result
