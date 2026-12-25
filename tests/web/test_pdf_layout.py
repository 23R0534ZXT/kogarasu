"""The Host's PDF keeps the report's structure: headings, table columns, page numbers."""

import pytest

pypdf = pytest.importorskip("pypdf")

from fireblade.web.pdf import _width, text_pdf, wrap_width  # noqa: E402

REPORT = (
    "<html><head><style>p{}</style></head><body><h1>Client report</h1>"
    '<table class="kpi"><tr><td><b>3</b><br>Critical</td><td><b>1</b><br>High</td></tr></table>'
    "<h2>Findings</h2><table><thead><tr><th style='width:30%'>Level</th>"
    "<th style='width:70%'>Finding</th></tr></thead><tbody>"
    "<tr><td>High</td><td>Suspicious Service Path 10:02 → 10:15</td></tr></tbody></table>"
    "<p>Done.</p></body></html>"
)


def read(path):
    return [page.extract_text() for page in pypdf.PdfReader(str(path)).pages]


def test_a_summary_tile_reads_number_then_label(tmp_path):
    target = text_pdf(REPORT, tmp_path / "r.pdf", "Client report")
    text = read(target)[0]
    assert "3 Critical" in text and "1 High" in text


def test_document_properties_use_the_report_heading_and_preserve_unicode(tmp_path):
    target = text_pdf(
        "<h1>Étude &amp; 報告</h1>", tmp_path / "r.pdf", subject="Investigation report"
    )
    metadata = pypdf.PdfReader(target).metadata
    assert metadata.title == "Étude & 報告"
    assert metadata.subject == "Investigation report"


def test_a_table_keeps_its_columns_and_an_arrow_is_not_lost(tmp_path):
    text = read(text_pdf(REPORT, tmp_path / "r.pdf"))[0]
    assert "Level" in text and "Finding" in text
    assert "10:02 → 10:15" in text and "?" not in text


def test_every_page_says_where_it_is_and_a_long_table_repeats_its_header(tmp_path):
    rows = "".join(f"<tr><td>Medium</td><td>Rule number {n}</td></tr>" for n in range(200))
    markup = (
        "<h1>T</h1><table><thead><tr><th>Level</th><th>Finding</th></tr></thead>"
        f"<tbody>{rows}</tbody></table>"
    )
    pages = read(text_pdf(markup, tmp_path / "r.pdf", "Long"))
    assert len(pages) > 2
    assert all(f"page {n} / {len(pages)}" in page for n, page in enumerate(pages, start=1))
    assert all("Level" in page and "Finding" in page for page in pages)


def test_wrapping_is_by_width_so_capitals_do_not_overrun():
    token = "BACKGROUNDTASKHOST.EXE-04A46BB6.pf"
    for line in wrap_width(token, 100, 8.5):
        assert _width(line, 8.5) <= 100
    assert "".join(wrap_width(token, 100, 8.5)) == token


def test_wide_table_label_wraps_before_the_next_column(tmp_path):
    label = "W" * 60
    target = text_pdf(f"<table><tr><td>{label}</td><td>OK</td></tr></table>", tmp_path / "wide.pdf")
    measured = []

    def positioned(text, _ctm, tm, _font, size):
        if text.strip():
            measured.append((text.strip(), tm[4], tm[5], size))

    pypdf.PdfReader(target).pages[0].extract_text(visitor_text=positioned)
    west = [item for item in measured if set(item[0]) == {"W"}]
    east = [item for item in measured if item[0] == "OK"]
    assert "".join(item[0] for item in west) == label
    assert len(east) == 1 and len({item[2] for item in west}) > 1
    assert all(x + len(text) * 0.944 * size < east[0][1] for text, x, _y, size in west)


def test_first_table_header_wraps_with_bold_widths(tmp_path):
    label = "w" * 34
    markup = (
        f"<table><tr><th style='width:21%'>{label}</th><th style='width:79%'>Notes</th></tr>"
        "<tr><td>Reviewed</td><td>Evidence</td></tr></table>"
    )
    target = text_pdf(markup, tmp_path / "header.pdf")
    fragments = []

    def positioned(text, _ctm, tm, _font, size):
        line = text.strip()
        if line:
            fragments.append((line, tm[4], tm[5], size))

    visible = pypdf.PdfReader(target).pages[0].extract_text(visitor_text=positioned)
    wrapped = [fragment for fragment in fragments if set(fragment[0]) == {"w"}]
    (notes,) = [fragment for fragment in fragments if fragment[0] == "Notes"]
    assert "".join(text for text, *_ in wrapped) == label
    assert all(x + len(text) * 0.778 * size < notes[1] for text, x, _, size in wrapped)
    assert "Reviewed" in visible and "Evidence" in visible
