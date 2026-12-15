"""Physical text rows, saved pages and actual PDF text layers; independent exact values."""

import csv
import threading
from email import policy
from email.message import EmailMessage
from pathlib import Path

import pytest
from pdf_sample import build_pdf

from fireblade.core import generic_files, pdfreader, textreader
from fireblade.core.errors import OperationCancelled, cancellation_scope


def read_csv(path):
    with Path(path).open(encoding="utf-8", newline="") as stream:
        return list(csv.reader(stream))


@pytest.mark.parametrize("delimiter", [",", ";", "\t", "|"])
@pytest.mark.parametrize("manual", [False, True])
def test_structured_text_retains_header_raw_lines_and_disambiguates_labels(
    tmp_path, delimiter, manual
):
    source = tmp_path / "notes.txt"
    # These names collide with the raw provenance column and with each other.
    header = delimiter.join(["Source", "source", "Description"])
    raw_first = delimiter.join(["001", "002", f'"a{delimiter}b"'])
    raw_second = delimiter.join(["003", "004", '"""quoted"""'])
    physical_lines = ["", header, raw_first, raw_second, "unstructured note"]
    payload = ("\r\n".join(physical_lines) + "\r\n").encode("utf-16-be")
    source.write_bytes(b"\xfe\xff" + payload)
    if manual:
        target = tmp_path / "manual.csv"
        result = textreader.write_csv(source, target, kind="text")
        base = ["Source", "Ligne", "Horodatage", "Texte", "Lien"]
        assert not result["truncated"]
    else:
        output = tmp_path / "out"
        output.mkdir()
        result = generic_files.parse(source, output, delimiter=delimiter)
        [table] = result["outputs"]
        target = table["csv"]
        base = ["Source", "Line", "Timestamp", "Text", "Link"]
        assert result["warnings"] == [
            "1 record(s) did not fit the detected columns. Their original text is available."
        ]
    expected = [
        [*base, "Source (2)", "source (3)", "Description"],
        [str(source), "1", "", "", "", "", "", ""],
        [str(source), "2", "", header, "", "", "", ""],
        [str(source), "3", "", raw_first, "", "001", "002", f"a{delimiter}b"],
        [str(source), "4", "", raw_second, "", "003", "004", '"quoted"'],
        [str(source), "5", "", "unstructured note", "", "", "", ""],
    ]
    actual = read_csv(target)
    assert set(actual[0]) == set(expected[0])
    assert [dict(zip(actual[0], row, strict=True)) for row in actual[1:]] == [
        dict(zip(expected[0], row, strict=True)) for row in expected[1:]
    ]
    assert source.read_bytes() == b"\xfe\xff" + payload


@pytest.mark.parametrize("codec", ["utf-8-sig", "utf-16", "utf-32", "cp1252"])
def test_text_structured_keys_timestamps_and_syslog_keep_source_values(tmp_path, codec):
    source = tmp_path / "service.txt"
    lines = [
        "Station = PC-001",
        "Comment: Renée",
        "2026-12-08T09:10:11.123+01:00 WARN: Note",
        "2026-12-08T08:10:13Z server service[42]: Finished",
        "  continuation",
        "",
    ]
    # Mix ordinary line endings; text (not CSV) is a physical-line reader.
    payload = ("\r\n".join(lines[:2]) + "\r" + "\n".join(lines[2:]) + "\n").encode(codec)
    source.write_bytes(payload)
    target = tmp_path / "out.csv"
    result = textreader.write_csv(source, target)
    assert result["rows"] == 6 and not result["truncated"]
    assert read_csv(target) == [
        [
            "Source",
            "Ligne",
            "Horodatage",
            "Texte",
            "Lien",
            "Key",
            "Value",
            "Host",
            "Process",
            "PID",
            "Level",
            "Message",
        ],
        [str(source), "1", "", lines[0], "", "Station", "PC-001", "", "", "", "", ""],
        [str(source), "2", "", lines[1], "", "Comment", "Renée", "", "", "", "", ""],
        [
            str(source),
            "3",
            "2026-12-08T09:10:11.123+01:00",
            lines[2],
            "",
            "",
            "",
            "",
            "",
            "",
            "WARN",
            "Note",
        ],
        [
            str(source),
            "4",
            "2026-12-08T08:10:13Z",
            lines[3],
            "",
            "",
            "",
            "server",
            "service",
            "42",
            "",
            "Finished",
        ],
        [str(source), "5", "", lines[4], "", "", "", "", "", "", "", ""],
        [str(source), "6", "", "", "", "", "", "", "", "", "", ""],
    ]
    assert source.read_bytes() == payload


@pytest.mark.parametrize("codec", ["utf-8", "utf-16", "utf-32"])
def test_text_byte_cap_does_not_invent_a_replacement_character(tmp_path, monkeypatch, codec):
    source = tmp_path / "cut.txt"
    full = "retained line\ncafé"
    payload = full.encode(codec)
    source.write_bytes(payload)
    # One byte of the final accent is sampled, not enough to decode a character.
    monkeypatch.setattr(textreader, "LIMIT_BYTES", len("retained line\ncaf".encode(codec)) + 1)
    target = tmp_path / "out.csv"
    result = textreader.write_csv(source, target)
    assert result["truncated"] and result["rows"] == 2
    assert read_csv(target) == [
        ["Source", "Ligne", "Horodatage", "Texte", "Lien"],
        [str(source), "1", "", "retained line", ""],
        [str(source), "2", "", "caf", ""],
    ]
    assert source.read_bytes() == payload


@pytest.mark.parametrize("extra,expected_truncated", [("", False), ("fourth\n", True)])
def test_plain_log_line_limit_distinguishes_exactly_full_from_truncated(
    tmp_path, monkeypatch, extra, expected_truncated
):
    source = tmp_path / "notes.log"
    source.write_text("first\n\nthird\n" + extra)
    monkeypatch.setattr(textreader, "LIMIT_LINES", 3)
    target = tmp_path / "out.csv"
    result = textreader.write_csv(source, target)
    assert result["rows"] == 3 and result["truncated"] is expected_truncated
    assert read_csv(target) == [
        ["Source", "Ligne", "Horodatage", "Texte", "Lien"],
        [str(source), "1", "", "first", ""],
        [str(source), "2", "", "", ""],
        [str(source), "3", "", "third", ""],
    ]


def test_unknown_binary_without_nul_is_refused_by_text_sniffer(tmp_path):
    source = tmp_path / "unknown.blob"
    source.write_bytes(bytes([1, 2, 3, 4, 5, 6, 7, 8]))
    assert textreader.sniff(source) is None
    assert textreader.rows(source) == []


@pytest.mark.parametrize("codec", ["utf-8-sig", "utf-16", "utf-32", "cp1252"])
def test_saved_html_decodes_entities_once_and_keeps_visible_text_links(tmp_path, codec):
    source = tmp_path / "saved.html"
    markup = (
        "<html><head><title>Document &amp;lt;</title>"
        "<style>.note {color: red;}</style></head><body>"
        "<p>2026-12-08 08:30:00 Café &amp;amp; détails &copy;</p>"
        '<p><a href="https://example.test/?a=1&amp;amp;b=2">Lien</a></p>'
        "</body></html>"
    )
    payload = markup.encode(codec)
    source.write_bytes(payload)
    target = tmp_path / "page.csv"
    result = textreader.write_csv(source, target, kind="html")
    assert result["rows"] == 4 and not result["truncated"]
    assert read_csv(target) == [
        ["Source", "Ligne", "Horodatage", "Texte", "Lien"],
        [str(source), "1", "", "Document &lt;", ""],
        [str(source), "2", "2026-12-08 08:30:00", "2026-12-08 08:30:00 Café &amp; détails ©", ""],
        [str(source), "3", "", "Lien", ""],
        [str(source), "", "", "", "https://example.test/?a=1&amp;b=2"],
    ]
    assert source.read_bytes() == payload


def test_html_automatic_encoding_still_uses_the_declared_charset(tmp_path):
    source = tmp_path / "page.html"
    source.write_bytes(
        '<html><head><meta charset="iso-8859-15"></head><body><p>Réunion €</p></body></html>'.encode(
            "iso-8859-15"
        )
    )
    assert textreader.rows(source, encoding="auto") == [(str(source), 1, "", "Réunion €", "")]


@pytest.mark.parametrize("overflow", [False, True])
def test_saved_page_caps_text_and_links_independently_and_reports_only_real_omissions(
    tmp_path, monkeypatch, overflow
):
    source = tmp_path / "page.html"
    source.write_text(
        "<p>first</p><p><a href='https://example.test/second'>second</a></p>"
        + ("<p>third</p>" if overflow else "")
    )
    monkeypatch.setattr(textreader, "LIMIT_LINES", 2)
    target = tmp_path / "page.csv"
    result = textreader.write_csv(source, target, kind="html")
    assert result["rows"] == 3
    assert result["truncated"] is overflow
    assert read_csv(target) == [
        ["Source", "Ligne", "Horodatage", "Texte", "Lien"],
        [str(source), "1", "", "first", ""],
        [str(source), "2", "", "second", ""],
        [str(source), "", "", "", "https://example.test/second"],
    ]


@pytest.mark.parametrize("multipart", [False, True])
def test_mhtml_saved_page_reads_the_encoded_html_part_not_mime_headers(tmp_path, multipart):
    source = tmp_path / ("saved.mhtml" if multipart else "saved.mht")
    message = EmailMessage(policy=policy.SMTP)
    message.set_content(
        "<html><body><p>Été €</p><p>suite</p></body></html>",
        subtype="html",
        charset="cp1252",
        cte="base64" if multipart else "quoted-printable",
    )
    if multipart:
        message.make_related()
        # An ordinary related part is not the visible HTML document.
        message.add_related("not visible attachment", subtype="plain", charset="utf-8")
    payload = message.as_bytes()
    source.write_bytes(payload)
    target = tmp_path / "page.csv"
    result = textreader.write_csv(source, target)
    assert result["kind"] == "html" and result["rows"] == 2 and not result["truncated"]
    assert read_csv(target) == [
        ["Source", "Ligne", "Horodatage", "Texte", "Lien"],
        [str(source), "1", "", "Été €", ""],
        [str(source), "2", "", "suite", ""],
    ]
    assert source.read_bytes() == payload


def test_pdf_real_multiline_text_mix_of_blank_pages_and_timestamps(tmp_path):
    pytest.importorskip("pypdf")
    source = tmp_path / "packet.pdf"
    payload = build_pdf(
        ["2026-12-08 08:30:00 première ligne\nsecond line", None, "last page"], pages=3
    )
    source.write_bytes(payload)
    target = tmp_path / "out.csv"
    result = pdfreader.write_csv(source, target)
    assert {
        key: result[key]
        for key in ("status", "pages", "pages_read", "text_pages", "rows", "warnings")
    } == {
        "status": "ok",
        "pages": 3,
        "pages_read": 3,
        "text_pages": 2,
        "rows": 3,
        "warnings": [],
    }
    assert read_csv(target) == [
        ["Source", "Page", "Horodatage", "Texte", "Lien"],
        [str(source), "1", "2026-12-08 08:30:00", "2026-12-08 08:30:00 première ligne", ""],
        [str(source), "1", "", "second line", ""],
        [str(source), "3", "", "last page", ""],
    ]
    produced, info = pdfreader.rows(source, limit_lines=2)
    assert [(r[1], r[3]) for r in produced] == [
        (1, "2026-12-08 08:30:00 première ligne"),
        (1, "second line"),
    ]
    assert info["status"] == "partial" and info["pages"] == 3 and info["warnings"]
    assert source.read_bytes() == payload


def test_pdf_exact_line_and_page_limits_are_not_truncation(tmp_path):
    pytest.importorskip("pypdf")
    source = tmp_path / "packet.pdf"
    source.write_bytes(build_pdf(["line one", "line two"], pages=2))
    rows, info = pdfreader.rows(source, limit_pages=2, limit_lines=2)
    assert rows == [(str(source), 1, "", "line one", ""), (str(source), 2, "", "line two", "")]
    assert info["status"] == "ok" and info["pages_read"] == 2 and not info["warnings"]


def test_pdf_read_error_on_one_page_retains_real_other_pages(tmp_path, monkeypatch):
    pypdf = pytest.importorskip("pypdf")
    source = tmp_path / "packet.pdf"
    payload = build_pdf(["first", "not read", "third"], pages=3)
    source.write_bytes(payload)
    extract = pypdf.PageObject.extract_text
    calls = 0

    def read_page(page, *args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            # Only the inaccessible page read is fault-injected; the first and
            # last pages still go through the real PDF dependency.
            raise OSError("page read interrupted")
        return extract(page, *args, **kwargs)

    monkeypatch.setattr(pypdf.PageObject, "extract_text", read_page)
    rows, info = pdfreader.rows(source)
    assert rows == [(str(source), 1, "", "first", ""), (str(source), 3, "", "third", "")]
    assert info["status"] == "partial" and info["pages_read"] == 3 and info["text_pages"] == 2
    assert len(info["warnings"]) == 1 and "Page 2" in info["warnings"][0]
    assert source.read_bytes() == payload


def test_cancelled_real_pdf_read_does_not_publish_a_csv(tmp_path):
    pytest.importorskip("pypdf")
    source = tmp_path / "packet.pdf"
    payload = build_pdf(["first", "second"], pages=2)
    source.write_bytes(payload)
    target = tmp_path / "out.csv"
    stop = threading.Event()
    stop.set()
    with cancellation_scope(stop), pytest.raises(OperationCancelled):
        pdfreader.write_csv(source, target)
    assert not target.exists()
    assert source.read_bytes() == payload


def test_binary_with_text_filename_is_not_decoded_automatically(tmp_path):
    source = tmp_path / "mislabelled.txt"
    source.write_bytes(b"\x01\x00\x02\x00\x03\x00")
    assert textreader.sniff(source) is None
    assert textreader.rows(source) == []


def test_visible_text_at_html_block_boundaries_is_not_concatenated(tmp_path):
    source = tmp_path / "page.html"
    source.write_text(
        "<html><head><title>Document</title></head><body>"
        "<h1>Section</h1>Summary <span>text</span><p>Detail</p>Tail"
        "</body></html>"
    )
    assert textreader.rows(source) == [
        (str(source), 1, "", "Document", ""),
        (str(source), 2, "", "Section", ""),
        (str(source), 3, "", "Summary text", ""),
        (str(source), 4, "", "Detail", ""),
        (str(source), 5, "", "Tail", ""),
    ]
