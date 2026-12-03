"""Open individual ZIP members, asking for an encrypted archive's password on demand."""

import io
import threading
import zipfile
from contextlib import ExitStack, contextmanager

from fireblade.core.errors import OperationCancelled


class ImportPasswords:
    """Credentials verified by encrypted members during one import."""

    MAX_PASSWORDS = 8
    MAX_PASSWORD_BYTES = 4096

    def __init__(self, request):
        self._request = request
        self._condition = threading.Condition()
        self._accepted = []
        self._pending = {}
        self._closed = False

    def clear(self):
        with self._condition:
            self._closed = True
            self._accepted.clear()
            self._pending.clear()
            self._condition.notify_all()

    def _candidate(self, tried, token):
        thread = threading.get_ident()
        with self._condition:
            while not self._closed:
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

    @contextmanager
    def open(self, label, size, opener):
        tried, token, retry = set(), object(), False
        try:
            while True:
                password = self._candidate(tried, token)
                manual = password is None
                if manual:
                    password = self._request(label, retry)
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
    def __init__(self, stream, label, request_password=None):
        super().__init__()
        self.archive = self.enter_context(zipfile.ZipFile(stream))
        self.label = label
        self.passwords = request_password
        self._own_passwords = request_password is not None and not isinstance(
            request_password, ImportPasswords
        )
        if self._own_passwords:
            self.passwords = ImportPasswords(request_password)
        self._aes = None
        self._aes_entries = None

    @contextmanager
    def open(self, info):
        archive, member = self.archive, info
        invalid = zipfile.BadZipFile
        if info.flag_bits & (1 << 6):
            raise ValueError("Unsupported ZIP encryption method")
        encrypted = bool(info.flag_bits & 1)
        if encrypted and self.passwords is None:
            raise ValueError("A password is required for this ZIP member")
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
