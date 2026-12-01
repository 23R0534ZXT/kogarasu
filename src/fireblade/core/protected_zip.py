"""Open individual ZIP members, asking for an encrypted archive's password on demand."""

import zipfile
from contextlib import ExitStack, contextmanager


class ZipMembers(ExitStack):
    def __init__(self, stream, label, request_password=None):
        super().__init__()
        self.archive = self.enter_context(zipfile.ZipFile(stream))
        self.label = label
        self.request_password = request_password
        self._password = None
        self._aes = None
        self._aes_entries = None

    @contextmanager
    def open(self, info):
        archive, member = self.archive, info
        invalid = zipfile.BadZipFile
        if info.flag_bits & (1 << 6):
            raise ValueError("Unsupported ZIP encryption method")
        encrypted = bool(info.flag_bits & 1)
        if encrypted and self.request_password is None:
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
        retry = False
        while True:
            if encrypted and self._password is None:
                self._password = self.request_password(self.label, retry)
            try:
                incoming = archive.open(member, pwd=self._password if encrypted else None)
            except RuntimeError as exc:
                if encrypted and str(exc).startswith("Bad password for file "):
                    self._password = None
                    retry = True
                    continue
                raise
            except invalid as exc:
                raise zipfile.BadZipFile(str(exc)) from exc
            break
        try:
            with incoming:
                yield incoming
        except invalid as exc:
            raise zipfile.BadZipFile(str(exc)) from exc

    def __exit__(self, *exc):
        self._password = None
        return super().__exit__(*exc)
