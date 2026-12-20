"""Bounded framing for forensic candidates; no recovered content is executed.

Framing establishes a candidate byte extent, not validity or authenticity.  Archive
members are never extracted.  GZIP output is discarded with an expansion budget.
"""

import struct
import zlib
from dataclasses import dataclass


def _entry(identifier, label, family, extension, description):
    return dict(
        id=identifier, label=label, family=family, extension=extension, description=description
    )


FORMAT_CATALOG = {
    item["id"]: item
    for item in (
        _entry(
            "png",
            "PNG image",
            "images",
            "png",
            "PNG chunk lengths through the zero-length IEND chunk; content and checksums remain unverified.",
        ),
        _entry(
            "jpeg",
            "JPEG image",
            "images",
            "jpg",
            "JPEG segments and entropy-coded scans through EOI; embedded thumbnails stay inside their metadata segment.",
        ),
        _entry(
            "gif", "GIF image", "images", "gif", "GIF records and sub-blocks through the trailer."
        ),
        _entry("bmp", "BMP image", "images", "bmp", "Bitmap file extent from its file header."),
        _entry(
            "pdf",
            "PDF document",
            "documents",
            "pdf",
            "PDF signature through the first EOF marker; later revisions may be absent.",
        ),
        _entry(
            "rtf",
            "RTF document",
            "documents",
            "rtf",
            "Balanced RTF groups, escaped braces and bounded binary controls.",
        ),
        _entry(
            "zip",
            "ZIP / Office Open XML archive",
            "archives",
            "zip",
            "ZIP directory records through EOCD and comment; data-descriptor, ZIP64 and split archives remain partial candidates.",
        ),
        _entry(
            "rar",
            "RAR archive",
            "archives",
            "rar",
            "RAR 4/5 record lengths through the end-of-archive record; no extraction.",
        ),
        _entry(
            "sevenzip",
            "7-Zip archive",
            "archives",
            "7z",
            "7-Zip start-header next-header offset and size; no extraction.",
        ),
        _entry(
            "gzip",
            "GZIP member",
            "archives",
            "gz",
            "One GZIP member, with discarded output and a bounded expansion budget.",
        ),
        _entry(
            "pe",
            "Windows executable (EXE / DLL / SYS)",
            "executables",
            "exe",
            "Bounded DOS-to-PE header offset, section extents and certificate-table extent; overlays are ambiguous.",
        ),
        _entry(
            "elf",
            "ELF executable / shared object",
            "executables",
            "elf",
            "ELF32/64 program and section table file extents; overlays are ambiguous.",
        ),
        _entry(
            "sqlite",
            "SQLite database",
            "artifacts",
            "sqlite",
            "SQLite page size and database page count; WAL and journal files are separate.",
        ),
        _entry(
            "evtx",
            "Windows event log",
            "artifacts",
            "evtx",
            "EVTX file header and allocated 64 KiB chunk count.",
        ),
        _entry(
            "registry",
            "Windows registry hive",
            "artifacts",
            "hive",
            "REGF base block and declared hive-bin extent; transaction logs are separate.",
        ),
        _entry(
            "prefetch",
            "Windows Prefetch (uncompressed)",
            "artifacts",
            "pf",
            "SCCA header and declared file size; compressed MAM files are unsupported.",
        ),
        _entry(
            "lnk",
            "Windows shortcut",
            "artifacts",
            "lnk",
            "Shell Link structures and ExtraData terminal block; targets are never opened.",
        ),
    )
}
SUPPORTED_FORMATS = tuple(FORMAT_CATALOG)
FORMAT_FAMILIES = tuple(dict.fromkeys(item["family"] for item in FORMAT_CATALOG.values()))

MAX_FORMAT_METADATA = 8 * 1024**2
MAX_GZIP_EXPANDED_BYTES = 128 * 1024**2
MAX_EXTENT = 2**63 - 1
SIGNATURES = {
    "png": (b"\x89PNG\r\n\x1a\n",),
    "jpeg": (b"\xff\xd8\xff",),
    "gif": (b"GIF87a", b"GIF89a"),
    "bmp": (b"BM",),
    "pdf": (b"%PDF-",),
    "rtf": (b"{\\rtf",),
    "zip": (b"PK\x03\x04", b"PK\x05\x06"),
    "rar": (b"Rar!\x1a\x07\0", b"Rar!\x1a\x07\x01\0"),
    "sevenzip": (b"7z\xbc\xaf\x27\x1c",),
    "gzip": (b"\x1f\x8b\x08",),
    "pe": (b"MZ",),
    "elf": (b"\x7fELF",),
    "sqlite": (b"SQLite format 3\0",),
    "evtx": (b"ElfFile\0",),
    "registry": (b"regf",),
    "prefetch": tuple(struct.pack("<I", version) + b"SCCA" for version in (17, 23, 26, 30, 31)),
    "lnk": (bytes.fromhex("4c0000000114020000000000c000000000000046"),),
}
SIGNATURE_OVERLAP = max(len(magic) for values in SIGNATURES.values() for magic in values) - 1


class InvalidHeader(ValueError):
    """The minimal header does not support a candidate of this format."""


@dataclass
class Step:
    count: int
    done: bool = False
    warning: str = ""
    again: bool = False


def _extent(offset, length):
    if offset < 0 or length < 0 or offset > MAX_EXTENT - length:
        raise InvalidHeader("A declared file extent overflows the supported offset range.")
    return offset + length


class ExtentFrame:
    def __init__(self, end, warnings=()):
        self.end = end
        self.position = 0
        self.warnings = list(warnings)

    def feed(self, data):
        count = min(len(data), self.end - self.position)
        self.position += count
        return Step(count, self.position == self.end)


class PartialExtentFrame(ExtentFrame):
    def __init__(self, end, warning):
        super().__init__(end)
        self.warning = warning

    def feed(self, data):
        result = super().feed(data)
        if result.done:
            result.warning = self.warning
        return result


class FooterFrame:
    def __init__(self, footer, start=0, warnings=()):
        self.footer = footer
        self.start = start
        self.position = 0
        self.warnings = list(warnings)

    def feed(self, data):
        index = data.find(self.footer, max(0, self.start - self.position))
        count = index + len(self.footer) if index >= 0 else max(0, len(data) - len(self.footer) + 1)
        self.position += count
        return Step(count, index >= 0)


class TableFrame(ExtentFrame):
    """Sample bounded metadata ranges while streaming intervening bytes to disk."""

    def __init__(self, end, warnings=()):
        super().__init__(end, warnings)
        self.ranges = []
        self.captured = bytearray()

    def request(self, offset, length, callback):
        end = _extent(offset, length)
        if offset < self.position or not 1 <= length <= MAX_FORMAT_METADATA:
            raise InvalidHeader("Unsupported or overlapping format metadata range.")
        if any(
            offset < old_offset + old_length and old_offset < end
            for old_offset, old_length, _ in self.ranges
        ):
            raise InvalidHeader("Format metadata ranges overlap.")
        self.ranges.append((offset, length, callback))
        self.ranges.sort(key=lambda item: item[0])
        self.end = max(self.end, end)

    def feed(self, data):
        if not self.ranges:
            return super().feed(data)
        offset, length, callback = self.ranges[0]
        count = min(len(data), offset + length - self.position)
        start = max(0, offset - self.position)
        if start < count:
            self.captured.extend(data[start:count])
        self.position += count
        if self.position == offset + length:
            self.ranges.pop(0)
            captured = bytes(self.captured)
            self.captured.clear()
            try:
                callback(captured)
            except (InvalidHeader, struct.error) as exc:
                return Step(count, True, f"Malformed or unsupported metadata: {exc}")
        return Step(count, not self.ranges and self.position == self.end)


class SequenceFrame:
    """Walk length-prefixed records without retaining skipped payloads."""

    def __init__(self):
        self.warnings = []
        self.remaining = 0
        self.callback = None
        self.capture = False
        self.data = bytearray()
        self.done = False
        self.warning = ""

    def take(self, length, callback, *, capture=True):
        if length < 0 or length > MAX_EXTENT or (capture and length > MAX_FORMAT_METADATA):
            raise InvalidHeader("Format record exceeds the metadata bound.")
        self.remaining = length
        self.callback = callback
        self.capture = capture
        self.data.clear()
        if length == 0:
            callback(b"")

    def skip(self, length, callback):
        self.take(length, callback, capture=False)

    def finish(self, warning=""):
        self.done = True
        self.warning = warning

    def feed(self, data):
        count = min(len(data), self.remaining)
        if self.capture:
            self.data.extend(data[:count])
        self.remaining -= count
        if self.remaining == 0 and not self.done:
            try:
                self.callback(bytes(self.data))
            except (InvalidHeader, struct.error) as exc:
                self.finish(f"Malformed or unsupported structure: {exc}")
        return Step(count, self.done, self.warning)


class GifFrame(SequenceFrame):
    def __init__(self):
        super().__init__()
        self.take(13, self.header)

    def header(self, data):
        packed = data[10]
        length = 3 * 2 ** ((packed & 7) + 1) if packed & 128 else 0
        self.skip(length, lambda _: self.take(1, self.record))

    def record(self, data):
        if data == b";":
            self.finish()
        elif data == b"!":
            self.take(1, lambda _: self.take(1, self.subblock))
        elif data == b",":
            self.take(9, self.image)
        else:
            raise InvalidHeader("Unknown GIF record marker.")

    def image(self, data):
        if not int.from_bytes(data[4:6], "little") or not int.from_bytes(data[6:8], "little"):
            raise InvalidHeader("Zero-sized GIF image descriptor.")
        length = 3 * 2 ** ((data[8] & 7) + 1) if data[8] & 128 else 0
        self.skip(length, lambda _: self.take(1, self.lzw))

    def lzw(self, data):
        if not 2 <= data[0] <= 8:
            raise InvalidHeader("Invalid GIF LZW minimum code size.")
        self.take(1, self.subblock)

    def subblock(self, data):
        if data[0]:
            self.skip(data[0], lambda _: self.take(1, self.subblock))
        else:
            self.take(1, self.record)


class PngFrame(SequenceFrame):
    """Walk chunk extents without treating bytes inside a payload as markers."""

    def __init__(self):
        super().__init__()
        self.skip(8, lambda _: self.next_chunk())

    def next_chunk(self):
        self.take(8, self.chunk_header)

    def chunk_header(self, data):
        length = int.from_bytes(data[:4], "big")
        kind = data[4:8]
        if length > 2**31 - 1 or not kind.isalpha():
            raise InvalidHeader("Invalid PNG chunk length or type.")
        if kind == b"IEND" and length:
            raise InvalidHeader("PNG IEND chunk must have zero payload length.")
        # Skip the checksum as part of the extent without interpreting it as
        # evidence of integrity. A short payload or checksum stays partial.
        self.skip(length + 4, lambda _: self.finish() if kind == b"IEND" else self.next_chunk())


class JpegFrame(SequenceFrame):
    """Skip length-delimited metadata before looking for markers in scan data."""

    def __init__(self):
        super().__init__()
        self.scanning = False
        self.scan_after_payload = False
        self.skip(2, lambda _: self.next_marker())

    def next_marker(self):
        self.take(1, self.marker_prefix)

    def marker_prefix(self, data):
        if data != b"\xff":
            raise InvalidHeader("JPEG segment has no marker prefix.")
        self.take(1, self.marker)

    def marker(self, data):
        marker = data[0]
        if marker == 0xFF:  # Marker fill bytes.
            self.take(1, self.marker)
        elif marker == 0xD9:
            self.finish()
        elif marker in (0x00, 0xD8):
            raise InvalidHeader("Unexpected JPEG stuffed byte or nested image marker.")
        elif marker == 0x01 or 0xD0 <= marker <= 0xD7:
            self.next_marker()
        else:
            self.scan_after_payload = marker == 0xDA or (marker == 0xDC and self.scan_after_payload)
            self.scanning = False
            self.take(2, self.segment_size)

    def segment_size(self, data):
        length = int.from_bytes(data, "big")
        if length < 2:
            raise InvalidHeader("JPEG segment is shorter than its length field.")
        self.skip(length - 2, lambda _: self.after_payload())

    def after_payload(self):
        self.scanning = self.scan_after_payload
        if not self.scanning:
            self.next_marker()

    def feed(self, data):
        if self.scanning:
            index = data.find(b"\xff")
            if index < 0:
                return Step(len(data))
            if index:
                return Step(index)
            if len(data) < 2:
                return Step(0)
            if data[1] == 0x00 or 0xD0 <= data[1] <= 0xD7:
                return Step(2)  # Escaped entropy byte or restart marker.
            if data[1] == 0xFF:
                return Step(1)
            # DNL can occur inside an entropy-coded segment; every other
            # length-delimited marker returns to marker parsing until SOS.
            self.scan_after_payload = data[1] == 0xDC
            self.next_marker()
            self.scanning = False
        return super().feed(data)


class RtfFrame:
    def __init__(self):
        self.warnings = []
        self.depth = 0
        self.mode = "text"
        self.word = bytearray()
        self.parameter = bytearray()
        self.binary = 0
        self.hex_left = 0

    def feed(self, data):
        for index, value in enumerate(data):
            if self.binary:
                self.binary -= 1
                continue
            if self.mode == "hex":
                if value not in b"0123456789abcdefABCDEF":
                    return Step(index + 1, True, "Malformed RTF hexadecimal escape.")
                self.hex_left -= 1
                if not self.hex_left:
                    self.mode = "text"
                continue
            if self.mode == "escape":
                self.mode = "text"
                if value == 39:
                    self.mode, self.hex_left = "hex", 2
                elif 65 <= value <= 90 or 97 <= value <= 122:
                    self.word = bytearray((value,))
                    self.parameter.clear()
                    self.mode = "word"
                continue
            if self.mode == "word":
                if (65 <= value <= 90 or 97 <= value <= 122) and not self.parameter:
                    if len(self.word) >= 32:
                        return Step(index + 1, True, "RTF control word exceeded the framing bound.")
                    self.word.append(value)
                    continue
                if 48 <= value <= 57 or (value == 45 and not self.parameter):
                    if len(self.parameter) >= 20:
                        return Step(
                            index + 1, True, "RTF control parameter exceeded the framing bound."
                        )
                    self.parameter.append(value)
                    continue
                self.mode = "text"
                if self.word == b"bin":
                    try:
                        self.binary = int(self.parameter)
                    except ValueError:
                        return Step(index + 1, True, "Malformed RTF binary control.")
                    if not 0 <= self.binary <= MAX_EXTENT:
                        return Step(index + 1, True, "RTF binary extent is out of bounds.")
                if value == 32:
                    continue
                if self.binary:
                    self.binary -= 1
                    continue
            if value == 92:
                self.mode = "escape"
            elif value == 123:
                self.depth += 1
            elif value == 125:
                self.depth -= 1
                if self.depth == 0:
                    return Step(index + 1, True)
        return Step(len(data))


class ZipFrame:
    """Validate bounded directory records and their local-header references.

    Known-size payloads are skipped.  Data-descriptor payloads are searched for
    metadata, then directory references must resolve to observed local headers.
    No archive member is decompressed or written separately.
    """

    def __init__(self):
        self.position = 0
        self.warnings = [
            "ZIP framing does not verify members or include a self-extracting prefix; Office Open XML remains a ZIP candidate."
        ]
        self.locals = {}
        self.metadata_bytes = 0
        self.payload = 0
        self.seeking = False
        self.cd_start = None
        self.cd_end = None
        self.cd_count = 0

    def advance(self, count):
        self.position += count
        return Step(count)

    def clear_directory(self):
        self.cd_start = None
        self.cd_end = None
        self.cd_count = 0

    def feed(self, data):
        if self.payload:
            count = min(self.payload, len(data))
            self.payload -= count
            return self.advance(count)
        markers = (b"PK\x03\x04", b"PK\x01\x02", b"PK\x05\x06", b"PK\x06\x06", b"PK\x06\x07")
        found = [(data.find(marker), marker) for marker in markers if data.find(marker) >= 0]
        if not found:
            count = max(0, len(data) - 3)
            if count:
                self.clear_directory()
            return self.advance(count)
        index, marker = min(found)
        if index:
            self.clear_directory()
            return self.advance(index)
        if marker in (b"PK\x06\x06", b"PK\x06\x07"):
            if self.cd_end == self.position:
                return Step(
                    4,
                    True,
                    "ZIP64 framing is unsupported; only a bounded archive prefix is retained.",
                )
            return self.advance(1)
        if marker == b"PK\x03\x04":
            self.clear_directory()
            if len(data) < 30:
                return Step(0)
            version, flags, method = struct.unpack_from("<HHH", data, 4)
            crc, compressed, expanded, name_size, extra_size = struct.unpack_from(
                "<IIIHH", data, 14
            )
            if not 10 <= version <= 63 or not name_size:
                return self.advance(1)
            end = 30 + name_size + extra_size
            if len(data) < end:
                return Step(0)
            if compressed == 0xFFFFFFFF or expanded == 0xFFFFFFFF:
                return Step(
                    end,
                    True,
                    "ZIP64 framing is unsupported; only a bounded archive prefix is retained.",
                )
            if (
                len(self.locals) >= 20000
                or self.metadata_bytes + name_size + 64 > MAX_FORMAT_METADATA
            ):
                return Step(end, True, "ZIP local-header metadata limit was reached.")
            self.locals[self.position] = (
                flags,
                method,
                crc,
                compressed,
                expanded,
                bytes(data[30 : 30 + name_size]),
                self.position + end,
            )
            self.metadata_bytes += name_size + 64
            if flags & 8:
                self.seeking = True
            elif not self.seeking:
                self.payload = compressed
            return self.advance(end)
        if marker == b"PK\x01\x02":
            if len(data) < 46:
                return Step(0)
            version, flags, method = struct.unpack_from("<HHH", data, 6)
            crc, compressed, expanded, name_size, extra_size, comment_size, disk = (
                struct.unpack_from("<IIIHHHH", data, 16)
            )
            local_offset = int.from_bytes(data[42:46], "little")
            end = 46 + name_size + extra_size + comment_size
            if len(data) < end:
                return Step(0)
            if compressed == 0xFFFFFFFF or expanded == 0xFFFFFFFF or local_offset == 0xFFFFFFFF:
                return Step(
                    end,
                    True,
                    "ZIP64 framing is unsupported; only a bounded archive prefix is retained.",
                )
            local = self.locals.get(local_offset)
            valid = 10 <= version <= 63 and name_size and not disk and local is not None
            if valid:
                (
                    local_flags,
                    local_method,
                    local_crc,
                    local_compressed,
                    local_expanded,
                    local_name,
                    payload_offset,
                ) = local
                valid = (
                    flags == local_flags
                    and method == local_method
                    and bytes(data[46 : 46 + name_size]) == local_name
                )
                valid = valid and _extent(payload_offset, compressed) <= self.position
                if not local_flags & 8:
                    valid = valid and (crc, compressed, expanded) == (
                        local_crc,
                        local_compressed,
                        local_expanded,
                    )
            if not valid:
                self.clear_directory()
                return self.advance(1)
            if self.cd_end != self.position:
                self.cd_start, self.cd_count = self.position, 0
            self.cd_count += 1
            self.cd_end = self.position + end
            return self.advance(end)
        if len(data) < 22:
            return Step(0)
        disk, cd_disk, count_disk, count_all, cd_size, cd_offset, comment = struct.unpack_from(
            "<HHHHIIH", data, 4
        )
        end = 22 + comment
        if len(data) < end:
            return Step(0)
        if disk or cd_disk or count_disk != count_all:
            if self.cd_end == self.position:
                return Step(
                    end,
                    True,
                    "Split ZIP archives are unsupported; only a bounded archive prefix is retained.",
                )
            return self.advance(1)
        if cd_size == 0xFFFFFFFF or cd_offset == 0xFFFFFFFF or count_all == 0xFFFF:
            if self.cd_end == self.position:
                return Step(
                    end,
                    True,
                    "ZIP64 framing is unsupported; only a bounded archive prefix is retained.",
                )
            return self.advance(1)
        empty = self.position == 0 and not count_all and not cd_size and not cd_offset
        directory = (
            self.cd_start == cd_offset
            and self.cd_end == self.position
            and self.cd_count == count_all
            and cd_size == self.position - cd_offset
        )
        if not empty and not directory:
            self.clear_directory()
            return self.advance(1)
        self.position += end
        warning = (
            "ZIP data-descriptor sizes require ambiguous payload scanning; the retained extent is a partial candidate and may end at embedded metadata."
            if self.seeking
            else ""
        )
        return Step(end, True, warning)


class GzipFrame:
    def __init__(self):
        self.decoder = zlib.decompressobj(31)
        self.expanded = 0
        self.position = 0
        self.warnings = [
            "One GZIP member only; decompressed bytes were discarded, and subsequent members are separate candidates."
        ]

    def feed(self, data):
        snapshot = self.decoder.copy()
        output_limit = min(65536, MAX_GZIP_EXPANDED_BYTES - self.expanded + 1)
        try:
            output = self.decoder.decompress(data, output_limit)
        except zlib.error:
            # zlib does not expose consumed input on an exception.  Replay only
            # bounded prefixes of the saved decoder state, so malformed trailers
            # cannot swallow the beginning of a following forensic candidate.
            lower, upper = 0, len(data)
            while lower + 1 < upper:
                middle = (lower + upper) // 2
                try:
                    snapshot.copy().decompress(data[:middle], output_limit)
                    lower = middle
                except zlib.error:
                    upper = middle
            return Step(
                lower if self.position else max(1, lower),
                True,
                "GZIP decoding stopped on malformed or incomplete member metadata.",
            )
        self.expanded += len(output)
        # At EOF zlib can expose the same suffix in both attributes.  Subtract
        # unused_data once, otherwise a large member can acquire a short extent.
        tail = self.decoder.unused_data if self.decoder.eof else self.decoder.unconsumed_tail
        count = len(data) - len(tail)
        self.position += count
        if self.expanded > MAX_GZIP_EXPANDED_BYTES:
            return Step(count, True, "GZIP framing reached the discarded-output expansion limit.")
        return Step(count, self.decoder.eof, again=bool(output))


class LnkFrame(SequenceFrame):
    def __init__(self):
        super().__init__()
        self.flags = 0
        self.strings = []
        self.take(76, self.header)

    def header(self, data):
        self.flags = int.from_bytes(data[20:24], "little")
        self.strings = [flag for flag in (4, 8, 16, 32, 64) if self.flags & flag]
        if self.flags & 1:
            self.take(2, self.idlist)
        else:
            self.linkinfo()

    def idlist(self, data):
        length = int.from_bytes(data, "little")
        if length < 2:
            raise InvalidHeader("Shell Link IDList has no terminal item.")
        self.skip(length, lambda _: self.linkinfo())

    def linkinfo(self):
        if self.flags & 2:
            self.take(4, self.info_size)
        else:
            self.string()

    def info_size(self, data):
        length = int.from_bytes(data, "little")
        if length < 28:
            raise InvalidHeader("Shell Link LinkInfo is shorter than its header.")
        self.skip(length - 4, lambda _: self.string())

    def string(self):
        if self.strings:
            self.strings.pop(0)
            self.take(2, self.string_size)
        else:
            self.take(4, self.extra_size)

    def string_size(self, data):
        length = int.from_bytes(data, "little") * (2 if self.flags & 128 else 1)
        self.skip(length, lambda _: self.string())

    def extra_size(self, data):
        length = int.from_bytes(data, "little")
        if length == 0:
            self.finish()
        elif length < 8:
            raise InvalidHeader("Shell Link ExtraData block is too short.")
        else:
            self.skip(length - 4, lambda _: self.take(4, self.extra_size))


def _vint(data, offset=0):
    value = 0
    for index in range(10):
        if offset + index >= len(data):
            raise InvalidHeader("Truncated RAR variable integer.")
        byte = data[offset + index]
        if index == 9 and byte > 1:
            raise InvalidHeader("RAR variable integer overflow.")
        value |= (byte & 127) << (7 * index)
        if not byte & 128:
            return value, offset + index + 1
    raise InvalidHeader("RAR variable integer exceeds ten bytes.")


class RarFrame(SequenceFrame):
    def __init__(self, version):
        super().__init__()
        self.version = version
        self.base = b""
        self.varint = bytearray()
        self.skip(7 if version == 4 else 8, lambda _: self.next_record())

    def next_record(self):
        if self.version == 4:
            self.take(7, self.rar4_base)
        else:
            self.skip(4, lambda _: self.varint_start())

    def rar4_base(self, data):
        self.base = data
        length = int.from_bytes(data[5:7], "little")
        if length < 7:
            raise InvalidHeader("RAR 4 record header is too short.")
        self.take(length - 7, self.rar4_header)

    def rar4_header(self, rest):
        data = self.base + rest
        kind, flags = data[2], int.from_bytes(data[3:5], "little")
        if kind == 0x73 and len(data) < 13:
            raise InvalidHeader("RAR 4 main header is too short.")
        if kind == 0x74 and (len(data) < 32 or not flags & 0x8000):
            raise InvalidHeader("RAR 4 file header is too short or has no packed size.")
        if kind == 0x73 and flags & 0x80:
            self.finish("Encrypted RAR headers cannot be framed; no decryption was attempted.")
            return
        if kind == 0x7B:
            self.finish()
            return
        if not 0x72 <= kind <= 0x7A:
            raise InvalidHeader("Unknown RAR 4 record type.")
        size = 0
        if flags & 0x8000:
            if len(data) < 11:
                raise InvalidHeader("RAR 4 long-block size is missing.")
            size = int.from_bytes(data[7:11], "little")
        if kind == 0x74 and flags & 0x100:
            if len(data) < 40:
                raise InvalidHeader("RAR 4 large-file size is missing.")
            size += int.from_bytes(data[32:36], "little") << 32
        if kind == 0x73 and flags & 1:
            self.warnings.append(
                "RAR volume may depend on other volumes; only this contiguous volume was framed."
            )
        self.skip(size, lambda _: self.next_record())

    def varint_start(self):
        self.varint.clear()
        self.take(1, self.rar5_size)

    def rar5_size(self, data):
        self.varint.extend(data)
        if data[0] & 128:
            if len(self.varint) >= 10:
                raise InvalidHeader("RAR 5 header-size integer is too long.")
            self.take(1, self.rar5_size)
            return
        size, _ = _vint(self.varint)
        if size < 2:
            raise InvalidHeader("RAR 5 record header is too short.")
        self.take(size, self.rar5_header)

    def rar5_header(self, data):
        kind, offset = _vint(data)
        flags, offset = _vint(data, offset)
        if flags & 1:
            extra, offset = _vint(data, offset)
            if extra > len(data) - offset:
                raise InvalidHeader("RAR 5 extra area exceeds the header.")
        size = 0
        if flags & 2:
            size, offset = _vint(data, offset)
        if kind == 4:
            self.finish("Encrypted RAR headers cannot be framed; no decryption was attempted.")
        elif kind == 5:
            self.finish()
        elif kind not in (1, 2, 3):
            raise InvalidHeader("Unknown RAR 5 record type.")
        else:
            self.skip(size, lambda _: self.next_record())


def _pe_frame(data):
    pe_offset = int.from_bytes(data[60:64], "little")
    if pe_offset < 64:
        raise InvalidHeader("PE header overlaps the DOS header.")
    frame = TableFrame(
        64,
        [
            "PE section and certificate extents do not establish integrity; trailing padding or overlays may be omitted."
        ],
    )

    def coff(header):
        if header[:4] != b"PE\0\0":
            raise InvalidHeader("DOS header does not point to a PE signature.")
        _, sections, _, symbols, symbol_count, optional_size, _ = struct.unpack_from(
            "<HHIIIHH", header, 4
        )
        if not 1 <= sections <= 4096 or not 96 <= optional_size <= 4096:
            raise InvalidHeader("PE section count or optional-header size is out of bounds.")
        table_end = _extent(pe_offset + 24 + optional_size, sections * 40)

        def optional_table(table):
            magic = int.from_bytes(table[:2], "little")
            directory, count_offset = (96, 92) if magic == 0x10B else (112, 108)
            if magic not in (0x10B, 0x20B) or optional_size < directory:
                raise InvalidHeader("Unsupported PE optional header.")
            header_size = int.from_bytes(table[60:64], "little")
            if header_size < table_end:
                raise InvalidHeader("PE SizeOfHeaders does not cover its section table.")
            frame.end = max(frame.end, header_size)
            directories = int.from_bytes(table[count_offset : count_offset + 4], "little")
            if directories > (optional_size - directory) // 8:
                raise InvalidHeader("PE data-directory count exceeds its optional header.")
            if directories > 4:
                offset, length = struct.unpack_from("<II", table, directory + 32)
                if offset or length:
                    if not offset or not length or offset < header_size:
                        raise InvalidHeader("Invalid PE certificate-table file extent.")
                    frame.end = max(frame.end, _extent(offset, length))
            for index in range(sections):
                length, offset = struct.unpack_from("<II", table, optional_size + index * 40 + 16)
                if length:
                    if offset < header_size:
                        raise InvalidHeader("PE section data overlaps its headers.")
                    frame.end = max(frame.end, _extent(offset, length))
            if symbols or symbol_count:
                if (
                    not symbols
                    or not symbol_count
                    or symbols < table_end
                    or symbol_count > 1_000_000
                ):
                    raise InvalidHeader("PE COFF symbol table is out of bounds.")
                string_offset = _extent(symbols, symbol_count * 18)

                def strings(value):
                    length = int.from_bytes(value, "little")
                    if length < 4:
                        raise InvalidHeader("PE COFF string table is too short.")
                    frame.end = max(frame.end, _extent(string_offset, length))

                frame.request(string_offset, 4, strings)

        frame.request(pe_offset + 24, optional_size + sections * 40, optional_table)

    frame.request(pe_offset, 24, coff)
    return frame


def _elf_frame(data):
    bits = data[4]
    order = "<" if data[5] == 1 else ">"
    if data[5] not in (1, 2) or data[6] != 1:
        raise InvalidHeader("Unsupported ELF byte order or identifier version.")
    if bits == 1:
        fields = struct.unpack_from(order + "HHIIIIIHHHHHH", data, 16)
        header_size, program_size, section_size = 52, 32, 40
    elif bits == 2:
        fields = struct.unpack_from(order + "HHIQQQIHHHHHH", data, 16)
        header_size, program_size, section_size = 64, 56, 64
    else:
        raise InvalidHeader("Unsupported ELF word size.")
    _, _, version, _, phoff, shoff, _, ehsize, phsize, phcount, shsize, shcount, _ = fields
    if version != 1 or ehsize != header_size:
        raise InvalidHeader("Invalid ELF header size or version.")
    if phcount == 0xFFFF or (shcount == 0 and shoff):
        return PartialExtentFrame(
            header_size, "ELF extended table numbering is unsupported; only its header is retained."
        )
    frame = TableFrame(
        header_size,
        [
            "ELF table-declared file extents do not establish integrity; trailing padding or overlays may be omitted."
        ],
    )
    for offset, size, count, minimum, kind in (
        (phoff, phsize, phcount, program_size, "program"),
        (shoff, shsize, shcount, section_size, "section"),
    ):
        if count == 0:
            continue
        if not header_size <= offset or not minimum <= size <= 256 or count > 4096:
            raise InvalidHeader("ELF metadata-table geometry is out of bounds.")

        def table(value, *, entry_size=size, entry_count=count, table_kind=kind):
            for index in range(entry_count):
                base = index * entry_size
                if table_kind == "program":
                    if bits == 1:
                        file_offset = struct.unpack_from(order + "I", value, base + 4)[0]
                        length = struct.unpack_from(order + "I", value, base + 16)[0]
                    else:
                        file_offset = struct.unpack_from(order + "Q", value, base + 8)[0]
                        length = struct.unpack_from(order + "Q", value, base + 32)[0]
                else:
                    section_type = struct.unpack_from(order + "I", value, base + 4)[0]
                    if section_type in (0, 8):  # SHT_NULL / SHT_NOBITS occupy no payload.
                        continue
                    file_offset, length = struct.unpack_from(
                        order + ("II" if bits == 1 else "QQ"),
                        value,
                        base + (16 if bits == 1 else 24),
                    )
                if length:
                    frame.end = max(frame.end, _extent(file_offset, length))

        frame.request(offset, size * count, table)
    return frame


def create_frame(kind, data):
    """Return a framer, None for a short initial header, or reject a false hit.

    Initial headers are bounded; PE signature lookup may retain up to the format
    metadata budget. Later metadata and payloads are consumed incrementally;
    callers retain the final candidate bytes on disk.
    """
    minimum = {
        "png": 8,
        "jpeg": 3,
        "gif": 13,
        "bmp": 26,
        "pdf": 5,
        "rtf": 5,
        "zip": 4,
        "rar": 8,
        "sevenzip": 32,
        "gzip": 10,
        "pe": 64,
        "elf": 16,
        "sqlite": 100,
        "evtx": 128,
        "registry": 512,
        "prefetch": 16,
        "lnk": 76,
    }[kind]
    if len(data) < minimum:
        return None
    if kind == "png":
        return PngFrame()
    if kind == "jpeg":
        return JpegFrame()
    if kind == "pdf":
        return FooterFrame(
            b"%%EOF", 5, ["The first PDF EOF marker may omit later incremental revisions."]
        )
    if kind == "rtf":
        return RtfFrame()
    if kind == "gif":
        if not int.from_bytes(data[6:8], "little") or not int.from_bytes(data[8:10], "little"):
            raise InvalidHeader("GIF logical screen has zero dimensions.")
        return GifFrame()
    if kind == "bmp":
        length = int.from_bytes(data[2:6], "little")
        pixel = int.from_bytes(data[10:14], "little")
        dib = int.from_bytes(data[14:18], "little")
        if (
            dib not in (12, 16, 40, 52, 56, 64, 108, 124)
            or data[6:10] != b"\0" * 4
            or length < 14 + dib
            or not 14 + dib <= pixel <= length
        ):
            raise InvalidHeader("Invalid BMP header geometry.")
        return ExtentFrame(length)
    if kind == "zip":
        minimum = 22 if data[:4] == b"PK\x05\x06" else 30
        if len(data) < minimum:
            return None
        if minimum == 30:
            (version,) = struct.unpack_from("<H", data, 4)
            if not 10 <= version <= 63 or int.from_bytes(data[26:28], "little") == 0:
                raise InvalidHeader("Invalid ZIP local-file header.")
        return ZipFrame()
    if kind == "rar":
        return RarFrame(4 if data[:7] == b"Rar!\x1a\x07\0" else 5)
    if kind == "sevenzip":
        if data[6] != 0:
            raise InvalidHeader("Unsupported 7-Zip major version.")
        offset, size = struct.unpack_from("<QQ", data, 12)
        return ExtentFrame(_extent(_extent(32, offset), size))
    if kind == "gzip":
        if data[3] & 0xE0:
            raise InvalidHeader("Reserved GZIP flags are set.")
        return GzipFrame()
    if kind == "pe":
        # MZ alone occurs frequently in disk noise.  Require its bounded target
        # signature before reserving a recovery output or streaming DOS-stub
        # bytes, so a false DOS hit cannot absorb later unrelated candidates.
        offset = int.from_bytes(data[60:64], "little")
        if not 64 <= offset <= MAX_FORMAT_METADATA - 24:
            raise InvalidHeader("PE header offset exceeds the bounded metadata window.")
        if len(data) < offset + 24:
            return None
        if data[offset : offset + 4] != b"PE\0\0":
            raise InvalidHeader("DOS header does not point to a PE signature.")
        return _pe_frame(data)
    if kind == "elf":
        required = 52 if data[4] == 1 else 64
        if data[4] not in (1, 2):
            raise InvalidHeader("Unsupported ELF word size.")
        if len(data) < required:
            return None
        return _elf_frame(data)
    if kind == "sqlite":
        size = int.from_bytes(data[16:18], "big")
        size = 65536 if size == 1 else size
        pages = int.from_bytes(data[28:32], "big")
        if (
            size < 512
            or size > 65536
            or size & (size - 1)
            or not pages
            or data[18] not in (1, 2)
            or data[19] not in (1, 2)
            or data[21:24] != b"\x40\x20\x20"
        ):
            raise InvalidHeader("Invalid or unknown SQLite database geometry.")
        warnings = [
            "SQLite header page count can be stale; separate WAL and journal files are not included or replayed."
        ]
        return ExtentFrame(_extent(0, size * pages), warnings)
    if kind == "evtx":
        header_size, minor, major, block_size, chunks = struct.unpack_from("<IHHHH", data, 32)
        if header_size != 128 or block_size != 4096 or major != 3 or minor not in (1, 2):
            raise InvalidHeader("Invalid EVTX file-header geometry.")
        return ExtentFrame(
            4096 + chunks * 65536,
            [
                "EVTX allocated chunk count is framing metadata; event records and checksums were not validated."
            ],
        )
    if kind == "registry":
        major, minor = struct.unpack_from("<II", data, 20)
        size = int.from_bytes(data[40:44], "little")
        if major != 1 or not 3 <= minor <= 6 or not size or size % 4096:
            raise InvalidHeader("Invalid registry hive-bin geometry.")
        return ExtentFrame(
            _extent(4096, size),
            [
                "Registry transaction logs are separate; hive consistency, cells and checksums were not validated."
            ],
        )
    if kind == "prefetch":
        size = int.from_bytes(data[12:16], "little")
        if size < 84:
            raise InvalidHeader("Uncompressed Prefetch size is shorter than its header.")
        return ExtentFrame(
            size,
            [
                "Only uncompressed SCCA Prefetch is supported; compressed MAM files require separate decoding."
            ],
        )
    if kind == "lnk":
        return LnkFrame()
    raise InvalidHeader("Unsupported format.")
