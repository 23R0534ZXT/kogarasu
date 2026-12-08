"""BOM-based CSV decoding; unmarked text retains the explicit UTF-8 default."""

import os
from pathlib import Path


def bom_encoding(path):
    with Path(path).open("rb") as source:
        prefix = source.read(4)
    if prefix.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")):
        return "utf-32"
    if prefix.startswith((b"\xff\xfe", b"\xfe\xff")):
        return "utf-16"
    return "utf-8"


def filesystem_display(path):
    """A UTF-8-safe, unambiguous display label for arbitrary POSIX filenames.

    The filesystem path itself must be retained separately for later reads.
    Escape the reserved display prefix too, so a literal basename cannot
    impersonate an encoded one.
    """
    text = str(path)
    marker = "[filesystem bytes] "
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return marker + repr(os.fsencode(text))
    return marker + repr(os.fsencode(text)) if text.startswith(marker) else text
