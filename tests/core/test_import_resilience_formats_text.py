"""Preserve original document text, declared encodings, and visible page boundaries."""

import csv
import errno
import hashlib
from email import policy
from email.message import EmailMessage
from pathlib import Path

import pytest

from fireblade.core import generic_files, textreader


def csv_rows(path):
    with Path(path).open(encoding="utf-8", newline="") as stream:
        return list(csv.reader(stream))


@pytest.mark.parametrize("codec", ["utf-8", "utf-16-le", "utf-16-be", "utf-32-le", "utf-32-be"])
def test_mixed_xml_content_and_unicode_separators_stay_on_physical_lines(tmp_path, codec):
    source = tmp_path / "readings.xml"
    lines = [
        '<r:survey xmlns:r="urn:obs" xmlns:m="urn:measure" r:label="Δ">',
        '  <r:unit id="0007">left\u2028<m:n>9</m:n>tail\u0085text</r:unit>',
        '  <r:unit id="0008"><m:n>7</m:n><m:n>6</m:n>\u2029</r:unit>',
        "</r:survey>",
    ]
    payload = ("\r\n".join(lines[:2]) + "\r" + "\n".join(lines[2:]) + "\r\n").encode(codec)
    source.write_bytes(payload)
    output = tmp_path / "tables"
    output.mkdir()
    result = generic_files.parse(source, output)
    assert result["kind"] == "text" and not result["warnings"]
    [table] = result["outputs"]
    assert csv_rows(table["csv"]) == [
        ["Line", "Text"],
        *[[str(i), s] for i, s in enumerate(lines, 1)],
    ]
    assert source.read_bytes() == payload


def test_xml_text_reader_honors_the_declared_central_european_charset(tmp_path):
    source = tmp_path / "opis.xml"
    lines = [
        '<?xml version="1.0" encoding="ISO-8859-2"?>',
        '<opis miejscowość="Łódź">Zażółć gęślą jaźń.</opis>',
    ]
    payload = ("\n".join(lines) + "\n").encode("iso-8859-2")
    source.write_bytes(payload)
    output = tmp_path / "out"
    output.mkdir()
    result = generic_files.parse(source, output)
    [table] = result["outputs"]
    assert csv_rows(table["csv"]) == [["Line", "Text"], ["1", lines[0]], ["2", lines[1]]]
    assert [row[3] for row in textreader.rows(source)] == lines
    assert source.read_bytes() == payload


@pytest.mark.parametrize("codec", ["utf-32-le", "utf-32-be"])
def test_unmarked_unicode_plain_text_uses_the_same_encoding_for_sniff_and_rows(tmp_path, codec):
    source = tmp_path / "schedule.txt"
    payload = "2024-09-11 13:15 Équipe\r\n東京 🗓\r\n".encode(codec)
    source.write_bytes(payload)
    result = textreader.write_csv(source, tmp_path / "out.csv")
    assert result["kind"] == "text" and result["rows"] == 2 and not result["truncated"]
    assert csv_rows(result["csv"]) == [
        list(textreader.HEADERS),
        [str(source), "1", "2024-09-11 13:15", "2024-09-11 13:15 Équipe", ""],
        [str(source), "2", "", "東京 🗓", ""],
    ]
    assert source.read_bytes() == payload


@pytest.mark.parametrize("encoding", ["utf-32-le", "utf-32-be"])
def test_heterogeneous_jsonl_unicode_numeric_lexemes_and_paths(tmp_path, encoding):
    source = tmp_path / "survey.jsonl"
    content = (
        '{"":{"a.b":-0.00E+02},"values":[{"v":7},{"v":"0008"}]}\n'
        '{"values":[0.0000000000000000009,"0004",{},[false,null]],"note":"東京"}\n'
        "1.000000000000000000000000010\n"
    )
    source.write_bytes(content.encode(encoding))
    output = tmp_path / "out"
    output.mkdir()
    result = generic_files.parse(source, output)
    [table] = result["outputs"]
    assert result["kind"] == "json" and table["rows"] == 3 and not result["warnings"]
    assert csv_rows(table["csv"]) == [
        [r"\e.a\.b", "values[0].v", "values[1].v", "values", "note", "Value"],
        ["-0.00E+02", "7", "0008", "", "", ""],
        ["", "", "", '[0.0000000000000000009, "0004", {}, [false, null]]', "東京", ""],
        ["", "", "", "", "", "1.000000000000000000000000010"],
    ]
    assert source.read_bytes() == content.encode(encoding)


@pytest.mark.parametrize("multipart", [False, True])
def test_saved_page_table_headers_and_linked_inline_text_are_distinct(tmp_path, multipart):
    source = tmp_path / ("page.mhtml" if multipart else "page.html")
    markup = (
        "<table><tr><th>Qty</th><th>Item</th></tr>"
        "<tr><td>12</td><td>co<a href='#glossary'>op</a>erative</td></tr></table>"
        "<dl><dt>Office</dt><dd>Łódź</dd></dl>"
    )
    if multipart:
        message = EmailMessage(policy=policy.SMTP)
        message.make_related()
        message.set_param("start", "<report>")
        extra = EmailMessage()
        extra.set_content("<p>different HTML resource</p>", subtype="html")
        extra["Content-ID"] = "<related>"
        main = EmailMessage()
        main.set_content(markup, subtype="html", charset="iso-8859-2", cte="quoted-printable")
        main["Content-ID"] = "<report>"
        message.attach(extra)
        message.attach(main)
        payload = message.as_bytes()
    else:
        payload = markup.encode()
    source.write_bytes(payload)
    digest = hashlib.sha256(payload).hexdigest()
    result = textreader.write_csv(source, tmp_path / "out.csv")
    assert not result["truncated"]
    rows = csv_rows(result["csv"])
    assert [r[3:] for r in rows[1:]] == [
        ["Qty", ""],
        ["Item", ""],
        ["12", ""],
        ["cooperative", ""],
        ["Office", ""],
        ["Łódź", ""],
        ["", "#glossary"],
    ]
    assert hashlib.sha256(source.read_bytes()).hexdigest() == digest


@pytest.mark.parametrize("kind", [None, "html"])
def test_saved_page_read_failure_never_creates_a_successful_empty_table(
    tmp_path, monkeypatch, kind
):
    source = tmp_path / "receipt.html"
    source.write_text("<p>Ordinary readable receipt.</p>")
    target = tmp_path / "receipt.csv"
    real_open = Path.open

    def open_path(path, mode="r", *args, **kwargs):
        if path == source and mode == "rb":
            raise OSError(errno.EIO, "simulated read failure")
        return real_open(path, mode, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", open_path)
        with pytest.raises(OSError, match="simulated read failure"):
            textreader.write_csv(source, target, kind=kind)
    assert not target.exists()
    assert textreader.write_csv(source, target, kind=kind)["rows"] == 1
    assert csv_rows(target)[1] == [str(source), "1", "", "Ordinary readable receipt.", ""]


@pytest.mark.parametrize(
    "head,declaration,codec",
    [
        ("<!-- historical configuration: charset=iso-8859-2 -->", "", "utf-8"),
        ("<title>charset=windows-1252</title>", '<meta charset="iso-8859-2">', "iso-8859-2"),
        (
            '<meta name="description" content="example charset=windows-1252">',
            '<meta content="text/html; charset=iso-8859-2" http-equiv="Content-Type">',
            "iso-8859-2",
        ),
    ],
)
def test_saved_page_uses_only_an_actual_charset_declaration(tmp_path, head, declaration, codec):
    source = tmp_path / "guide.html"
    markup = f"<html><head>{head}{declaration}</head><body><p>Łódź</p></body></html>"
    source.write_bytes(markup.encode(codec))
    result = textreader.rows(source)
    assert result[-1][3] == "Łódź"
