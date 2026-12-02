import csv
from pathlib import Path

import pytest

from fireblade.core import generic_files, textreader


def read_output(source, folder, reader):
    if reader == "auto":
        result = generic_files.parse(source, folder)
        csv_path = Path(result["outputs"][0]["csv"])
    else:
        csv_path = folder / "retry.csv"
        textreader.write_csv(source, csv_path)
    with csv_path.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


@pytest.mark.parametrize("reader", ["auto", "retry"])
@pytest.mark.parametrize("encoding", ["utf-16-le", "utf-16-be", "cp1252"])
def test_delimited_txt_keeps_physical_lines_and_quoted_fields(tmp_path, reader, encoding):
    source = tmp_path / "users.txt"
    source.write_bytes('Host;User\nPC01;"Renée; admin"\nPC02;Bob\n'.encode(encoding))
    assert generic_files.classify(source) == "text"
    rows = read_output(source, tmp_path, reader)
    assert rows[-2]["User"] == "Renée; admin"
    assert rows[-1]["Host"] == "PC02"
    assert rows[-2]["Source"] == str(source)
    raw = rows[-2].get("Text", rows[-2].get("Texte"))
    line = rows[-2].get("Line", rows[-2].get("Ligne"))
    assert raw == 'PC01;"Renée; admin"' and line == "2"


@pytest.mark.parametrize("reader", ["auto", "retry"])
def test_key_values_and_timestamped_logs_preserve_unstructured_lines(tmp_path, reader):
    source = tmp_path / "service.txt"
    lines = [
        "Host=PC-01",
        "Account: Alice",
        "2026-03-01T12:05:08.321+01:00 [WARN] Database offline",
        "  continued",
    ]
    source.write_text("\n".join(lines))
    rows = read_output(source, tmp_path, reader)
    assert [(row["Key"], row["Value"]) for row in rows[:2]] == [
        ("Host", "PC-01"),
        ("Account", "Alice"),
    ]
    assert rows[2].get("Timestamp", rows[2].get("Horodatage")) == "2026-03-01T12:05:08.321+01:00"
    assert rows[2]["Level"] == "WARN" and rows[2]["Message"] == "Database offline"
    assert [row.get("Text", row.get("Texte")) for row in rows] == lines


def test_text_limits_count_raw_lines_and_keep_wide_or_malformed_rows(tmp_path, monkeypatch):
    monkeypatch.setattr(textreader, "LIMIT_LINES", 4)
    source = tmp_path / "table.txt"
    source.write_text('Host|User\nA|Alice\nB|Bob\n"unterminated\nC|Charlie\n')
    out = tmp_path / "lines.csv"
    result = textreader.write_csv(source, out)
    assert result["truncated"]
    with out.open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert rows[-1]["Texte"] == '"unterminated' and rows[-1]["Host"] == ""
    assert len(rows) == 4


def test_iso_syslog_fields_survive_in_a_generic_text_export(tmp_path):
    source = tmp_path / "events.txt"
    source.write_text("2026-03-01T10:12:30Z workstation sshd[204]: Session opened\n")
    [row] = read_output(source, tmp_path, "auto")
    assert (row["Host"], row["Process"], row["PID"], row["Message"]) == (
        "workstation",
        "sshd",
        "204",
        "Session opened",
    )
    assert row["Timestamp"] == "2026-03-01T10:12:30Z"


def test_utf8_sampling_boundary_does_not_change_the_encoding_of_earlier_lines(
    tmp_path, monkeypatch
):
    source = tmp_path / "notes.txt"
    prefix = "Première ligne\n".encode()
    source.write_bytes(prefix + "évidence".encode())
    monkeypatch.setattr(textreader, "LIMIT_BYTES", len(prefix) + 1)
    result = textreader.write_csv(source, tmp_path / "out.csv")
    assert result["truncated"]
    with (tmp_path / "out.csv").open(newline="") as stream:
        assert next(csv.DictReader(stream))["Texte"] == "Première ligne"
