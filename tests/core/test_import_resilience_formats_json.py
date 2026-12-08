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
