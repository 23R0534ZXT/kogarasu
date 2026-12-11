"""Open individual ZIP members, asking for an encrypted archive's password on demand."""

import inspect
import io
import lzma
import threading
import zipfile
import zlib
from contextlib import ExitStack, contextmanager
from tempfile import SpooledTemporaryFile

from fireblade.core.errors import OperationCancelled


class BadArchivePassword(ValueError):
    """An explicitly supplied archive credential was rejected."""


class ArchiveCredentialSkipped(ValueError):
    """The examiner explicitly chose to continue without this protected archive."""

    def __init__(self):
        super().__init__("Protected archive skipped by the examiner; original evidence retained")


def archive_error_status(error):
    return "skipped" if isinstance(error, ArchiveCredentialSkipped) else "error"


class ImportPasswords:
    """Credentials verified by encrypted members during one import."""

    MAX_PASSWORDS = 8
    MAX_PASSWORD_BYTES = 4096

    def __init__(self, request):
        self._request = request
        self._condition = threading.Condition()
        self._accepted = []
        self._pending = {}
        self._skipped = set()
        self._closed = False

    def clear(self):
        with self._condition:
            self._closed = True
            self._accepted.clear()
            self._pending.clear()
            self._skipped.clear()
            self._condition.notify_all()

    def _check_skipped(self, label):
        with self._condition:
            if label in self._skipped:
                raise ArchiveCredentialSkipped()

    def _ask(self, label, retry, *options):
        self._check_skipped(label)
        try:
            return self._request(label, retry, *options)
        except ArchiveCredentialSkipped:
            with self._condition:
                self._skipped.add(label)
            raise

    def _candidate(self, tried, token, *, reuse=True):
        thread = threading.get_ident()
        with self._condition:
            while not self._closed:
                if reuse:
                    tried.intersection_update(self._accepted)
                    for password in self._accepted:
                        if password not in tried:
                            return password
                # Another reader may be verifying its first answer. Already accepted
                # passwords are available to all readers during that verification.
                if not self._pending or thread in self._pending.values():
                    self._pending[token] = thread
                    return None
                self._condition.wait()
        raise OperationCancelled()

    def _release(self, token, password=None):
        with self._condition:
            if (
                not self._closed
                and password is not None
                and len(password) <= self.MAX_PASSWORD_BYTES
            ):
                if password in self._accepted:
                    self._accepted.remove(password)
                self._accepted.insert(0, password)
                del self._accepted[self.MAX_PASSWORDS :]
            self._pending.pop(token, None)
            self._condition.notify_all()

    def verified(self, label, operation, *, profiles=None, cache=True):
        """Run a complete integrity-checked decode, retrying only supplied credentials.

        Unlike streaming ZIP reads, an external decoder returns only after its
        complete output has been checked. Profiles are acquisition settings, not
        additional password guesses.
        """
        tried, token, retry = set(), object(), False
        try:
            while True:
                self._check_skipped(label)
                # An unauthenticated format with an acquisition profile must
                # always ask for that profile. A cached credential cannot
                # authenticate a guessed profile, even if padding happens to fit.
                password = self._candidate(tried, token, reuse=cache and not profiles)
                manual = password is None
                profile = profiles[0][0] if profiles else None
                if manual:
                    if profiles:
                        try:
                            inspect.signature(self._request).bind(label, retry, profiles)
                        except (TypeError, ValueError):
                            answer = self._ask(label, retry)
                        else:
                            answer = self._ask(label, retry, profiles)
                        if isinstance(answer, tuple):
                            password, profile = answer
                        else:
                            password = answer
                    else:
                        password = self._ask(label, retry)
                else:
                    tried.add(password)
                try:
                    result = operation(password, profile) if profiles else operation(password)
                except BadArchivePassword:
                    if manual:
                        retry = True
                    continue
                self._release(token, password if cache else None)
                return result
        finally:
            self._release(token)

    def identity(self, label, kind, operation):
        """Request a private identity only for recipient-encrypted evidence.

        Do not cache private keys. A worker holds the supplied bytes solely while
        opening the current envelope; the prompt rendezvous clears its answer.
        """
        retry = False
        while True:
            with self._condition:
                if self._closed:
                    raise OperationCancelled()
            password, identity = self._ask(label, retry, None, kind)
            try:
                return operation(password, identity)
            except BadArchivePassword:
                retry = True

    @contextmanager
    def open(self, label, size, opener):
        tried, token, retry = set(), object(), False
        try:
            while True:
                self._check_skipped(label)
                password = self._candidate(tried, token)
                manual = password is None
                if manual:
                    password = self._ask(label, retry)
                else:
                    tried.add(password)
                try:
                    incoming = opener(password)
                except RuntimeError as exc:
                    if not str(exc).startswith("Bad password for file "):
                        raise
                    if manual:
                        retry = True
                    continue
                break
            tried.clear()
            with incoming:
                if manual:
                    verified = _ConfirmOnRead(
                        incoming, size, lambda: self._release(token, password)
                    )
                    with io.BufferedReader(verified) as stream:
                        yield stream
                else:
                    self._release(token, password)
                    yield incoming
        finally:
            self._release(token)


class _ConfirmOnRead(io.RawIOBase):
    """Publish a new password once a complete ZIP read has verified its CRC or MAC."""

    def __init__(self, stream, size, confirm):
        self.stream, self.size, self.confirm = stream, size, confirm
        self.position = 0

    def readable(self):
        return True

    def seekable(self):
        return self.stream.seekable()

    def seek(self, offset, whence=io.SEEK_SET):
        self.position = self.stream.seek(offset, whence)
        return self.position

    def tell(self):
        return self.position

    def readinto(self, buffer):
        count = self.stream.readinto(buffer)
        self.position += count
        if self.confirm is not None and len(buffer) and self.position == self.size:
            self.confirm()
            self.confirm = None
        return count


class ZipMembers(ExitStack):
    def __init__(
        self, stream, label, request_password=None, *, check=lambda: None, consume=lambda size: None
    ):
        super().__init__()
        self.archive = self.enter_context(zipfile.ZipFile(stream))
        self.label = label
        self.check, self.consume = check, consume
        self.passwords = request_password
        self._own_passwords = request_password is not None and not isinstance(
            request_password, ImportPasswords
        )
        if self._own_passwords:
            self.passwords = ImportPasswords(request_password)
        self._aes = None
        self._aes_entries = None

    @staticmethod
    def uses_zipcrypto(info):
        return (
            bool(info.flag_bits & 1) and not info.flag_bits & (1 << 6) and info.compress_type != 99
        )

    @contextmanager
    def _open_zipcrypto(self, info):
        # A legacy header check can accept a wrong password. Confirm the full
        # member before exposing any bytes to a parser or an extraction target.
        with SpooledTemporaryFile(max_size=1024 * 1024) as output:
            rejected, reserved = None, False

            def verify(password):
                nonlocal rejected, reserved
                self.check()
                try:
                    incoming = self.archive.open(info, pwd=password)
                except RuntimeError as exc:
                    if not str(exc).startswith("Bad password for file "):
                        raise
                    raise BadArchivePassword() from exc
                with incoming:
                    if not reserved:
                        self.consume(info.file_size)
                        reserved = True
                    output.seek(0)
                    output.truncate()
                    remaining = info.file_size
                    while True:
                        self.check()
                        try:
                            block = incoming.read(min(1024 * 1024, remaining + 1))
                        except (
                            zipfile.BadZipFile,
                            zlib.error,
                            lzma.LZMAError,
                            EOFError,
                            OSError,
                        ) as exc:
                            # The bzip2 decoder reports invalid compressed data as an OSError.
                            if isinstance(exc, OSError) and not (
                                info.compress_type == zipfile.ZIP_BZIP2
                                and exc.args == ("Invalid data stream",)
                            ):
                                raise
                            if password == rejected:
                                raise zipfile.BadZipFile(str(exc)) from exc
                            rejected = password
                            raise BadArchivePassword() from exc
                        if not block:
                            break
                        remaining -= len(block)
                        if remaining < 0:
                            raise zipfile.BadZipFile("ZIP member exceeds its declared size")
                        output.write(block)
                    if remaining:
                        raise zipfile.BadZipFile("Truncated ZIP member")
                output.seek(0)

            self.passwords.verified(self.label, verify)
            yield output

    @contextmanager
    def open(self, info):
        archive, member = self.archive, info
        invalid = zipfile.BadZipFile
        if info.flag_bits & (1 << 6):
            raise ValueError("Unsupported ZIP encryption method")
        encrypted = bool(info.flag_bits & 1)
        if encrypted and self.passwords is None:
            raise ValueError("A password is required for this ZIP member")
        if self.uses_zipcrypto(info):
            with self._open_zipcrypto(info) as incoming:
                yield incoming
            return
        if info.compress_type == 99:
            import pyzipper

            if self._aes is None:
                try:
                    self._aes = self.enter_context(pyzipper.AESZipFile(self.archive.fp))
                except pyzipper.BadZipFile as exc:
                    raise zipfile.BadZipFile(str(exc)) from exc
                self._aes_entries = {item.header_offset: item for item in self._aes.infolist()}
            archive, member = self._aes, self._aes_entries[info.header_offset]
            if (
                member.wz_aes_vendor_id != b"AE"
                or member.wz_aes_version not in (1, 2)
                or member.wz_aes_strength not in (1, 2, 3)
            ):
                raise ValueError("Unsupported ZIP AES encryption parameters")
            invalid = pyzipper.BadZipFile
        try:
            if encrypted:
                incoming = self.passwords.open(
                    self.label, info.file_size, lambda password: archive.open(member, pwd=password)
                )
            else:
                incoming = archive.open(member)
            with incoming as stream:
                yield stream
        except invalid as exc:
            raise zipfile.BadZipFile(str(exc)) from exc

    def __exit__(self, *exc):
        if self._own_passwords:
            self.passwords.clear()
        return super().__exit__(*exc)
