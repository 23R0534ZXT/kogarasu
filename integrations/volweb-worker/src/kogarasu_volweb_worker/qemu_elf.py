"""Recognize active five-level paging from QEMU x86-64 ELF core notes."""

import os
import struct

_ELF_HEADER = struct.Struct("<16sHHIQQQIHHHHHH")
_PROGRAM_HEADER = struct.Struct("<IIQQQQQQ")
_NOTE_HEADER = struct.Struct("<III")
_MAX_PROGRAM_HEADERS = 1024
_MAX_NOTE_BYTES = 1024 * 1024

# QEMU v10.0.13 target/i386/arch_dump.c, QEMUCPUState version 1.
_CONTROL_REGISTERS = struct.Struct("<5Q")
_CONTROL_OFFSET = 2 * 4 + 18 * 8 + 10 * 24
_CR0_PAGING = 1 << 31
_CR4_PAE_AND_LA57 = (1 << 5) | (1 << 12)


def _qemu_paging_modes(notes):
    modes = []
    offset = 0
    while offset < len(notes):
        if len(notes) - offset < _NOTE_HEADER.size:
            return None
        name_size, desc_size, kind = _NOTE_HEADER.unpack_from(notes, offset)
        name = offset + _NOTE_HEADER.size
        desc = name + ((name_size + 3) & ~3)
        offset = desc + ((desc_size + 3) & ~3)
        if offset > len(notes):
            return None
        if kind != 0 or name_size != 5 or notes[name : name + 5] != b"QEMU\0":
            continue
        if desc_size < _CONTROL_OFFSET + _CONTROL_REGISTERS.size:
            return None
        version, size = struct.unpack_from("<II", notes, desc)
        if version != 1 or size != desc_size:
            return None
        cr0, _, _, _, cr4 = _CONTROL_REGISTERS.unpack_from(notes, desc + _CONTROL_OFFSET)
        if cr0 & _CR0_PAGING:
            modes.append(cr4 & _CR4_PAE_AND_LA57 == _CR4_PAE_AND_LA57)
    return modes


def _elf_reports_la57(stream, file_size):
    raw_header = stream.read(_ELF_HEADER.size)
    if len(raw_header) != _ELF_HEADER.size:
        return False
    header = _ELF_HEADER.unpack(raw_header)
    # ELF64, little-endian, current version, ET_CORE, EM_X86_64.
    if header[0][:7] != b"\x7fELF\x02\x01\x01" or header[1:4] != (4, 62, 1):
        return False
    table_at, header_size, entry_size, count = header[5], header[8], header[9], header[10]
    table_end = table_at + entry_size * count
    # QEMU v10.0.13 dump/dump.c writes the pointer size in e_ehsize.
    if (
        header_size not in (8, _ELF_HEADER.size)
        or entry_size != _PROGRAM_HEADER.size
        or not 1 <= count <= _MAX_PROGRAM_HEADERS
        or not _ELF_HEADER.size <= table_at <= table_end <= file_size
    ):
        return False
    stream.seek(table_at)
    headers = stream.read(entry_size * count)
    if len(headers) != entry_size * count:
        return False

    modes = []
    note_bytes = 0
    has_memory = False
    for kind, _, position, _, _, stored, memory, _ in _PROGRAM_HEADER.iter_unpack(headers):
        within_file = table_end <= position <= position + stored <= file_size
        if kind == 1:  # PT_LOAD
            has_memory |= within_file and 0 < stored == memory
        elif kind == 4:  # PT_NOTE
            note_bytes += stored
            if not within_file or not 0 < note_bytes <= _MAX_NOTE_BYTES:
                return False
            stream.seek(position)
            notes = stream.read(stored)
            if len(notes) != stored:
                return False
            segment_modes = _qemu_paging_modes(notes)
            if segment_modes is None:
                return False
            modes.extend(segment_modes)
    return has_memory and bool(modes) and all(modes)


def reports_five_level_paging(source):
    """Check bounded headers and notes, leaving unknown capture layouts undecided."""
    with source.open("rb") as stream:
        return _elf_reports_la57(stream, os.fstat(stream.fileno()).st_size)
