"""Atomic CSV rendering for Volatility TreeGrid results."""

import csv
import hashlib
import json
import os
import tempfile
from datetime import datetime
from pathlib import Path

from volatility3.framework import renderers
from volatility3.framework.interfaces import renderers as renderer_interfaces
from volatility3.framework.renderers import format_hints


class ResultLimitError(ValueError):
    """Output exceeded a measured worker limit."""


def sha256_file(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def csv_value(value):
    if isinstance(value, renderer_interfaces.BaseAbsentValue):
        return ""
    if isinstance(value, format_hints.Hex):
        return hex(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, renderers.LayerData):
        if value.length > 1024 * 1024:
            raise ResultLimitError("A memory cell exceeds the 1 MiB limit")
        layer = value.context.layers[value.layer_name]
        value = layer.read(value.offset, value.length, pad=True)
    if isinstance(value, bytes):
        return value.hex(" ")
    if isinstance(value, renderer_interfaces.Disassembly):
        from volatility3.cli.text_renderer import display_disassembly

        return display_disassembly(value)
    return value


def write_grid(grid, path, max_rows, *, max_bytes=256 * 1024 * 1024, plugin_id=None):
    columns = [column.name for column in grid.columns]
    fields = columns + ["__depth", "__path", "__parent_path"]
    # Volatility b114a82 emits the command-line flag before the image-path flag.
    # Recheck this mapping when updating the pinned engine.
    swap_peb_flags = (
        plugin_id == "volatility3.plugins.windows.malware.pebmasquerade.PebMasquerade"
        and columns[-2:] == ["PEB_ImageFilePath_Spoofed", "PEB_CommandLine_Spoofed"]
    )
    row_count = 0
    bytes_written = 0

    class BoundedCSV:
        def __init__(self, stream):
            self.stream = stream

        def write(self, text):
            nonlocal bytes_written
            bytes_written += len(text.encode("utf-8"))
            if bytes_written > max_bytes:
                raise ResultLimitError(f"Result exceeds the {max_bytes} byte limit")
            return self.stream.write(text)

    def write_node(node, writer):
        nonlocal row_count
        if row_count >= max_rows:
            raise ResultLimitError(f"Result exceeds the {max_rows} row limit")
        values = node.values
        if swap_peb_flags:
            values = [*values[:-2], values[-1], values[-2]]
        writer.writerow(
            [
                *(csv_value(value) for value in values),
                node.path_depth - 1,
                node.path,
                node.parent.path if node.parent is not None else "",
            ]
        )
        row_count += 1
        return writer

    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="", dir=path.parent, delete=False
        ) as stream:
            temporary = Path(stream.name)
            writer = csv.writer(BoundedCSV(stream), lineterminator="\n")
            writer.writerow(fields)
            if grid.populated:
                grid.visit(None, write_node, writer)
            else:
                grid.populate(write_node, writer)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return {
        "file": path.name,
        "fields": fields,
        "row_count": row_count,
        "sha256": sha256_file(path),
    }


def write_manifest(path, value):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, delete=False
        ) as stream:
            temporary = Path(stream.name)
            json.dump(value, stream, ensure_ascii=False, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
