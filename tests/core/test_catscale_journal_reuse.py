"""Shared journal DATA reads stay bounded without changing logical entries."""

import io
import json
import lzma
import struct
from collections import Counter

import lz4.block
import pytest
import zstandard

from fireblade.core import linux_logs as linux
from tests.core.test_linux_logs import journal_fixture


class ObservedJournal(io.BytesIO):
    def __init__(self, content):
        super().__init__(content)
        self.reads = Counter()

    def read(self, size=-1):
        self.reads[self.tell()] += 1
        return super().read(size)


def shared_journal(*, compact=False, compression=0, payloads=None, entries=None):
    """Extend the existing published-layout fixture with distinct live ENTRYs."""
    original = journal_fixture(compact, compression)
    header = bytearray(original[:208])
    original_entry = struct.unpack_from("<Q", original, 176)[0]
    original_entry = struct.unpack_from("<I" if compact else "<Q", original, original_entry + 24)[0]
    objects = bytearray(original[208:original_entry]) if payloads is None else bytearray()
    references = []
    if payloads is None:
        width = 4 if compact else 16
        size = struct.unpack_from("<Q", original, original_entry + 8)[0]
        references = [
            struct.unpack_from("<I" if compact else "<Q", original, position)[0]
            for position in range(original_entry + 64, original_entry + size, width)
        ]
    else:
        for payload in payloads:
            if compression == 1:
                payload = lzma.compress(payload)
            elif compression == 2:
                payload = struct.pack("<Q", len(payload)) + lz4.block.compress(
                    payload, store_size=False
                )
            elif compression == 4:
                payload = zstandard.ZstdCompressor().compress(payload)
            body = b"\0" * (56 if compact else 48) + payload
            references.append(208 + len(objects))
            objects.extend(struct.pack("<BB6xQ", 1, compression, 16 + len(body)) + body)
            objects.extend(b"\0" * (-len(objects) % 8))
    offsets = []
    for index, selected in enumerate(entries or [range(len(references))] * 3):
        items = b"".join(
            struct.pack("<I", references[i]) if compact else struct.pack("<QQ", references[i], 0)
            for i in selected
        )
        body = struct.pack("<QQQ", index + 1, 1793707200123456 + index, 123 + index)
        body += b"\0" * 24 + items
        offsets.append(208 + len(objects))
        objects.extend(struct.pack("<BB6xQ", 3, 0, 16 + len(body)) + body)
        objects.extend(b"\0" * (-len(objects) % 8))
    array_offset = 208 + len(objects)
    body = struct.pack("<Q", 0) + b"".join(
        struct.pack("<I" if compact else "<Q", offset) for offset in offsets
    )
    objects.extend(struct.pack("<BB6xQ", 6, 0, 16 + len(body)) + body)
    struct.pack_into("<Q", header, 96, len(objects))
    struct.pack_into("<Q", header, 136, array_offset)
    struct.pack_into("<Q", header, 152, len(offsets))
    struct.pack_into("<Q", header, 176, array_offset)
    return bytes(header) + bytes(objects), references, offsets


@pytest.mark.parametrize("compact", [False, True])
@pytest.mark.parametrize("compression", [0, 1, 2, 4])
def test_shared_data_is_read_and_decoded_once_for_distinct_entries(
    compact, compression, monkeypatch
):
    content, references, offsets = shared_journal(compact=compact, compression=compression)
    observed = ObservedJournal(content)
    decoded = Counter()
    original_display = linux.display

    def observe_display(value):
        decoded[value] += 1
        return original_display(value)

    monkeypatch.setattr(linux, "display", observe_display)
    rows = list(linux.journal_rows(observed))

    assert [row["Horodatage"] for row in rows] == [
        "2026-11-03T12:00:00.123456+00:00",
        "2026-11-03T12:00:00.123457+00:00",
        "2026-11-03T12:00:00.123458+00:00",
    ]
    assert [row["Offset"] for row in rows] == [str(offset) for offset in offsets]
    assert [row["Événement"] for row in rows] == ["1", "2", "3"]
    assert [json.loads(row["Champs"]) for row in rows] == [
        {
            "fields": {"MESSAGE": ["hello"], "_PID": ["42"]},
            "monotonic_us": 123 + index,
            "boot_id": "0" * 32,
        }
        for index in range(3)
    ]
    assert all(row["Détail"] == "hello" and row["PID"] == "42" for row in rows)
    assert all(row["Texte brut"] == '{"MESSAGE":["hello"],"_PID":["42"]}' for row in rows)
    assert [observed.reads[reference + 16] for reference in references] == [1, 1]
    assert decoded == Counter({b"MESSAGE": 1, b"hello": 1, b"_PID": 1, b"42": 1})


def test_data_cache_is_scoped_to_one_journal_invocation():
    content, references, _ = shared_journal()
    observed = ObservedJournal(content)
    first = list(linux.journal_rows(observed))
    second = list(linux.journal_rows(observed))
    assert second == first
    assert [observed.reads[reference + 16] for reference in references] == [2, 2]


def test_cached_data_still_counts_per_reference_in_entry_expansion_budget(monkeypatch):
    content, _, _ = shared_journal(payloads=[b"MESSAGE=" + b"x" * 100], entries=[[0], [0, 0, 0]])
    monkeypatch.setattr(linux, "MAX_OBJECT", 256)
    rows = linux.journal_rows(io.BytesIO(content))
    assert next(rows)["Détail"] == "x" * 100
    with pytest.raises(ValueError, match="Entrée journal développée"):
        next(rows)


def test_repeated_data_references_preserve_repeated_fields():
    content, references, _ = shared_journal(entries=[[0, 0, 1], [1, 0, 1]])
    observed = ObservedJournal(content)
    first, second = linux.journal_rows(observed)
    assert json.loads(first["Texte brut"]) == {"MESSAGE": ["hello", "hello"], "_PID": ["42"]}
    assert json.loads(second["Texte brut"]) == {"_PID": ["42", "42"], "MESSAGE": ["hello"]}
    assert [observed.reads[reference + 16] for reference in references] == [1, 1]


def test_large_data_is_not_retained_in_the_reuse_cache():
    content, references, _ = shared_journal(
        payloads=[b"MESSAGE=hello", b"LARGE=" + b"x" * (64 * 1024)], entries=[[0, 1], [0, 1]]
    )
    observed = ObservedJournal(content)
    for row in linux.journal_rows(observed):
        assert row["Détail"] == "hello"
        assert len(json.loads(row["Texte brut"])["LARGE"][0]) == 64 * 1024
    assert [observed.reads[reference + 16] for reference in references] == [1, 2]


def test_data_cache_entry_capacity_is_bounded():
    content, references, _ = shared_journal(
        payloads=[f"K{index}=v".encode() for index in range(4097)],
        entries=[range(4097), range(4097)],
    )
    observed = ObservedJournal(content)
    for row in linux.journal_rows(observed):
        assert len(json.loads(row["Texte brut"])) == 4097
    reused = [reference for reference in references if observed.reads[reference + 16] == 1]
    assert 0 < len(reused) <= 4096
    assert all(observed.reads[reference + 16] in (1, 2) for reference in references)


def test_data_cache_byte_capacity_counts_decoded_strings():
    payloads = [f"K{index}=".encode() + b"\xff" * (32 * 1024) for index in range(40)]
    content, references, _ = shared_journal(payloads=payloads, entries=[range(40), range(40)])
    observed = ObservedJournal(content)
    for row in linux.journal_rows(observed):
        assert len(json.loads(row["Texte brut"])) == 40
    reused = [
        payload
        for payload, reference in zip(payloads, references, strict=True)
        if observed.reads[reference + 16] == 1
    ]
    assert reused
    assert (
        sum(len(payload.decode("utf-8", "backslashreplace")) for payload in reused)
        <= 4 * 1024 * 1024
    )
    assert len(reused) < len(payloads)


@pytest.mark.parametrize(
    "corruption", ["type", "bounds", "compression", "short_data", "separator", "xz"]
)
def test_first_data_reference_is_validated_before_reuse(corruption):
    content, references, _ = shared_journal(compression=1 if corruption == "xz" else 0)
    content = bytearray(content)
    first = references[0]
    if corruption == "type":
        content[first] = 3
    elif corruption == "bounds":
        struct.pack_into("<Q", content, first + 8, len(content) + 1)
    elif corruption == "compression":
        content[first + 1] = 8
    elif corruption == "short_data":
        struct.pack_into("<Q", content, first + 8, 63)
    elif corruption == "separator":
        content[first + 64 : first + 77] = b"without-equal"
    else:
        size = struct.unpack_from("<Q", content, first + 8)[0]
        struct.pack_into("<Q", content, first + 8, size - 5)
    with pytest.raises(ValueError):
        list(linux.journal_rows(io.BytesIO(content)))
