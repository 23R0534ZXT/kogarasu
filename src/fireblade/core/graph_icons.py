"""Decode uploaded diagram icons and validate the metadata-free PNGs carried by a case."""

import base64
import io
import struct
import zlib

MAX_SOURCE_BASE64 = 256 * 1024
MAX_COMPONENTS = 64
MAX_LIBRARY_BYTES = 2 * 1024 * 1024
MAX_DIMENSION = 128
PNG_PREFIX = "data:image/png;base64,"
FORMATS = {PNG_PREFIX: "PNG", "data:image/jpeg;base64,": "JPEG", "data:image/webp;base64,": "WEBP"}
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def _decode(value):
    try:
        return base64.b64decode(value, validate=True)
    except ValueError as exc:
        raise ValueError("The component icon is not valid base64.") from exc


def _png_chunks(raw):
    """Read CRC-checked chunks without expanding any ancillary metadata."""
    error = "The component icon must be a complete PNG file."
    if not raw.startswith(PNG_SIGNATURE):
        raise ValueError(error)
    offset = len(PNG_SIGNATURE)
    while offset + 12 <= len(raw):
        length, chunk = struct.unpack_from(">I4s", raw, offset)
        end = offset + 8 + length
        if end + 4 > len(raw):
            raise ValueError(error)
        content = raw[offset + 8 : end]
        if zlib.crc32(chunk + content) != struct.unpack_from(">I", raw, end)[0]:
            raise ValueError(error)
        if chunk == b"IEND" and (length or end + 4 != len(raw)):
            raise ValueError(error)
        yield chunk, content, raw[offset : end + 4]
        if chunk == b"IEND":
            return
        offset = end + 4
    raise ValueError(error)


def _png_pixels_only(raw):
    """Keep palette and transparency, but discard text and profiles before Pillow sees them."""
    source = bytearray(PNG_SIGNATURE)
    for kind, _, framed in _png_chunks(raw):
        if kind in (b"IHDR", b"PLTE", b"tRNS", b"IDAT", b"IEND"):
            source.extend(framed)
        elif kind in (b"acTL", b"fcTL", b"fdAT"):
            raise ValueError("Choose a static image for the component icon.")
        elif not kind[0] & 32:  # PNG readers must reject unknown critical chunks.
            raise ValueError("Unsupported PNG component image.")
    return source


def normalize(value):
    """Produce a single RGBA PNG with no embedded metadata, profiles or extra frames."""
    from PIL import Image, ImageOps, WebPImagePlugin

    if not isinstance(value, str) or len(value) > MAX_SOURCE_BASE64 + 32:
        raise ValueError("The encoded component icon is limited to 256 KiB.")
    header, separator, encoded = value.partition(",")
    fmt = FORMATS.get(header + separator)
    if not fmt:
        raise ValueError("Choose a PNG, JPEG or WebP component icon.")
    if not encoded or len(encoded) > MAX_SOURCE_BASE64:
        raise ValueError("The encoded component icon is limited to 256 KiB.")
    raw = _decode(encoded)
    if fmt == "PNG":
        raw = _png_pixels_only(raw)
    elif fmt == "WEBP":
        # The WebP decoder allocates its canvas in Image.open. Pillow's pinned codec
        # can read the RIFF dimensions before that allocation, without decoding pixels.
        size = WebPImagePlugin._get_size(raw[:30])
        if size is None or min(size) < 1 or max(size) > 1024:
            raise ValueError("A WebP component icon must be at most 1024 by 1024 pixels.")
    try:
        with Image.open(io.BytesIO(raw), formats=(fmt,)) as original:
            if original.format != fmt:
                raise ValueError("The component icon does not match its image format.")
            if min(original.size) < 1 or max(original.size) > 1024:
                raise ValueError("A component icon must be at most 1024 by 1024 pixels.")
            if getattr(original, "n_frames", 1) != 1:
                raise ValueError("Choose a static image for the component icon.")
            icon = ImageOps.exif_transpose(original).convert("RGBA")
    except (OSError, SyntaxError, struct.error, Image.DecompressionBombError) as exc:
        raise ValueError("The component icon cannot be read as a raster image.") from exc
    icon.thumbnail((MAX_DIMENSION, MAX_DIMENSION), Image.Resampling.LANCZOS)
    icon.info.clear()
    output = io.BytesIO()
    icon.save(output, format="PNG")
    return PNG_PREFIX + base64.b64encode(output.getvalue()).decode("ascii")


def validate_stored(value):
    """Accept only a complete, bounded static RGBA PNG, independent of encoder version."""
    error = "A stored component icon must be a metadata-free RGBA PNG of at most 128 by 128 pixels."
    if not isinstance(value, str) or not value.startswith(PNG_PREFIX) or len(value) > 96 * 1024:
        raise ValueError(error)
    encoded = value[len(PNG_PREFIX) :]
    raw = _decode(encoded)
    if base64.b64encode(raw).decode("ascii") != encoded:
        raise ValueError(error)
    parts = []
    width = height = 0
    for chunk, content, _ in _png_chunks(raw):
        if not width:
            if chunk != b"IHDR" or len(content) != 13:
                raise ValueError(error)
            width, height = struct.unpack_from(">II", content)
            if not (1 <= width <= MAX_DIMENSION and 1 <= height <= MAX_DIMENSION):
                raise ValueError(error)
            if content[8:] != bytes((8, 6, 0, 0, 0)):  # RGBA, 8 bits, noninterlaced.
                raise ValueError(error)
        elif chunk == b"IDAT":
            parts.append(content)
        elif chunk != b"IEND" or not parts:
            raise ValueError(error)
    stride = 1 + width * 4
    expected = stride * height
    decoder = zlib.decompressobj()
    try:
        pixels = decoder.decompress(b"".join(parts), expected + 1)
    except zlib.error as exc:
        raise ValueError(error) from exc
    if len(pixels) != expected or not decoder.eof or decoder.unused_data or decoder.unconsumed_tail:
        raise ValueError(error)
    if any(row_filter > 4 for row_filter in pixels[::stride]):
        raise ValueError(error)
