"""One physical JSON Lines value retains its identity when it contains an array."""

import csv
from pathlib import Path

import pytest

from fireblade.core import generic_files


def read_table(table):
    with Path(table["csv"]).open(encoding="utf-8", newline="") as stream:
        return list(csv.reader(stream))


@pytest.mark.parametrize(
    "value,expected",
    [
        ("[]", [["Value"], ["[]"]]),
        ('[{"id":"0001"},{"id":1.2300e+4}]', [["[0].id", "[1].id"], ["0001", "1.2300e+4"]]),
    ],
)
def test_one_jsonl_array_is_one_record_even_when_it_is_the_only_line(tmp_path, value, expected):
    source = tmp_path / "records.jsonl"
    content = "\r\n" + value + "\r\n"
    source.write_text(content, encoding="utf-8", newline="")
    output = tmp_path / "tables"
    output.mkdir()
    result = generic_files.parse(source, output)
    [table] = result["outputs"]
    assert table["rows"] == 1
    assert read_table(table) == expected
    assert not result["warnings"]


def test_pretty_printed_array_with_jsonl_name_remains_readable_as_existing_json(tmp_path):
    source = tmp_path / "saved.jsonl"
    source.write_text('[\n  {"id":"0001"},\n  {"id":"0002"}\n]\n')
    output = tmp_path / "tables"
    output.mkdir()
    [table] = generic_files.parse(source, output)["outputs"]
    assert read_table(table) == [["id"], ["0001"], ["0002"]]


@pytest.mark.parametrize("suffix", [".json", ".jsonl"])
def test_duplicate_json_names_are_reported_with_the_retained_last_value(tmp_path, suffix):
    source = tmp_path / ("legacy" + suffix)
    content = '{"name":"sample","a":{"value":1.123456789012345,"value":2.00000000000000001}}'
    if suffix == ".jsonl":
        content += '\r\n{"name":"other","a":{"value":4}}'
    source.write_text(content, encoding="utf-8", newline="")
    output = tmp_path / "tables"
    output.mkdir()
    result = generic_files.parse(source, output)
    [table] = result["outputs"]
    assert read_table(table) == [
        ["name", "a.value"],
        ["sample", "2.00000000000000001"],
        *([["other", "4"]] if suffix == ".jsonl" else []),
    ]
    assert len(result["warnings"]) == 1 and "duplicate" in result["warnings"][0].lower()
    assert source.read_bytes() == content.encode()


def test_jsonl_streams_past_the_document_limit_and_keeps_late_fields(tmp_path, monkeypatch):
    monkeypatch.setattr(generic_files, "JSON_BYTES", 512)
    source = tmp_path / "large.jsonl"
    content = '{"n":1.2300,"meta":{"a.b":"001"}}\r\n' * 24 + '{"late":"fin","n":-2e+3}\r\n'
    source.write_bytes(content.encode("utf-8"))
    output = tmp_path / "out"
    output.mkdir()
    [table] = generic_files.parse(source, output)["outputs"]
    assert table["rows"] == 25
    assert read_table(table) == [
        ["n", r"meta.a\.b", "late"],
        *([["1.2300", "001", ""]] * 24),
        ["-2e+3", "", "fin"],
    ]


def test_streaming_jsonl_uses_one_encoding_when_legacy_byte_occurs_late(tmp_path, monkeypatch):
    monkeypatch.setattr(generic_files, "JSON_BYTES", 512)
    source = tmp_path / "legacy.jsonl"
    source.write_bytes(
        b'{"name":"caf\xc3\xa9"}\n' + b'{"name":"sample"}\n' * 1024 + b'{"name":"\xe9"}\n'
    )
    output = tmp_path / "out"
    output.mkdir()
    [table] = generic_files.parse(source, output)["outputs"]
    rows = read_table(table)
    assert rows[1] == ["caf\xc3\xa9"] and rows[-1] == ["\xe9"]
    assert table["rows"] == 1026


@pytest.mark.parametrize("tail", ['{"value":"broken"', '{"value":"' + "a" * 540 + '"}'])
def test_jsonl_rejects_bad_or_oversized_record_without_partial_output(tmp_path, monkeypatch, tail):
    monkeypatch.setattr(generic_files, "JSON_BYTES", 512)
    source = tmp_path / "records.jsonl"
    source.write_text('{"value":1}\n' * 60 + tail)
    output = tmp_path / "out"
    output.mkdir()
    with pytest.raises(ValueError):
        generic_files.parse(source, output)
    assert not list(output.iterdir())


def test_jsonl_cancelled_during_csv_write_leaves_no_partial_table(tmp_path, monkeypatch):
    import threading

    from fireblade.core import errors

    source = tmp_path / "records.jsonl"
    source.write_text('{"value":1}\n' * 30)
    output = tmp_path / "out"
    output.mkdir()
    stop = threading.Event()
    real_write = generic_files._write_rows

    def stop_before_writing(*args):
        stop.set()
        return real_write(*args)

    monkeypatch.setattr(generic_files, "_write_rows", stop_before_writing)
    with errors.cancellation_scope(stop), pytest.raises(errors.OperationCancelled):
        generic_files.parse(source, output)
    assert not list(output.iterdir())


def test_jsonl_record_limit_counts_encoded_bytes_for_non_ascii(tmp_path, monkeypatch):
    monkeypatch.setattr(generic_files, "JSON_BYTES", 512)
    source = tmp_path / "records.jsonl"
    source.write_text('{"value":"' + "界" * 200 + '"}\n', encoding="utf-8")
    output = tmp_path / "out"
    output.mkdir()
    with pytest.raises(ValueError, match="record 1.*limit"):
        generic_files.parse(source, output)
    assert not list(output.iterdir())


def test_large_jsonl_keeps_schema_memory_bounded(tmp_path, monkeypatch):
    monkeypatch.setattr(generic_files, "JSON_BYTES", 1024)
    source = tmp_path / "wide.jsonl"
    source.write_text("".join('{"%x":"sample"}\n' % number for number in range(120)))
    output = tmp_path / "out"
    output.mkdir()
    with pytest.raises(ValueError, match="column names.*limit"):
        generic_files.parse(source, output)
    assert not list(output.iterdir())
