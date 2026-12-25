"""Document fidelity regressions with real local renderers and synthetic text."""

import base64
import shutil
from io import BytesIO

import pytest
from docx import Document
from lxml import html
from openpyxl import Workbook, load_workbook

from fireblade.web import client_documents, pdf, report_drafts, tracking


def test_workbook_retains_complete_long_observation_in_a_keyed_annex():
    """Excel cell bounds must not discard any tail of a recorded observation (WF-13)."""
    value = "=ordinary evidence " + "record\n" * 6000 + "END"
    exported = load_workbook(
        BytesIO(
            tracking.workbook(
                [
                    ("Test", ("Observation",), [(value,)]),
                ]
            )
        )
    )
    assert "Long values" in exported["Test"]["A2"].value
    assert exported["Test"]["A2"].data_type == "s"
    annex = list(exported["Long values"].values)
    assert annex[0] == ("Worksheet", "Cell", "Part", "Parts", "Text")
    assert [row[:4] for row in annex[1:]] == [
        ("Test", "A2", 1, 2),
        ("Test", "A2", 2, 2),
    ]
    assert "".join(row[-1] for row in annex[1:]) == value
    assert all(exported["Long values"].cell(i, 5).data_type == "s" for i in (2, 3))


@pytest.mark.parametrize("language", ("en", "fr"))
def test_client_and_tracking_documents_label_old_coverage(tmp_path, language):
    """An old check must never be offered as present coverage (H11)."""
    from fireblade.core import case_workspace as ws
    from fireblade.web import client_report_scope

    workspace = ws.load(tmp_path)
    coverage = {
        "available": True,
        "stale": True,
        "created": "2026-01-01T12:00:00Z",
        "scope": "Previous collection scope",
        "findings": [],
    }
    selection = client_report_scope.select(workspace, [], [], language=language)
    current = client_documents.render_client_report(
        "Review",
        workspace,
        selection,
        language=language,
        coverage=coverage,
    )
    tracking_doc = client_documents.tracking_report(
        "Review",
        workspace,
        [],
        [],
        language=language,
        coverage=coverage,
    )
    label = "outdated" if language == "en" else "actualiser"
    for markup in (current, tracking_doc):
        visible = html.fromstring(markup).text_content().casefold()
        assert label in visible
        assert "2026-01-01" in visible


def _draft_markup(body, title="Layout review"):
    return report_drafts._markup({"title": title, "language": "en"}, body)


@pytest.mark.skipif(
    not (shutil.which("soffice") or shutil.which("libreoffice")), reason="Writer not installed"
)
def test_writer_roundtrip_preserves_explicit_break_and_independent_numbered_lists(tmp_path):
    """Two independent sublists should retain their authored starts after a Writer handoff (WF-10)."""
    from fireblade.web import writer_import

    body = (
        '<p>Before break</p><div class="page-break"></div><p>After break</p>'
        '<ol><li>First<ol start="4"><li>Subitem four</li></ol></li>'
        '<li>Second<ol start="7"><li>Subitem seven</li></ol></li></ol>'
    )
    target = tmp_path / "review.odt"
    client_documents.odt(_draft_markup(report_drafts._sanitize(body)), "Layout review", target)
    with target.open("rb") as stream:
        returned = writer_import.editable_body(stream, allow_link=report_drafts._link)
    parsed = html.fragment_fromstring(returned, create_parent=True)
    assert parsed.xpath("./ol/li/ol/@start") == ["4", "7"]
    assert parsed.xpath("./div[@class='page-break']")
    assert [p.text_content() for p in parsed.xpath("./p") if p.text_content()] == [
        "Before break",
        "After break",
    ]


def test_docx_list_keeps_multiple_paragraphs_and_one_marker():
    """Independent observations in a single list item never join without separators (WF-11)."""
    body = '<ol start="4"><li><p>First line</p><p>Second line</p></li><li>Next item</li></ol>'
    doc = Document(BytesIO(client_documents.word(_draft_markup(body), "Layout review")))
    assert [paragraph.text for paragraph in doc.paragraphs] == [
        "4. First line",
        "Second line",
        "5. Next item",
    ]
    assert (
        doc.paragraphs[1].paragraph_format.left_indent
        == doc.paragraphs[0].paragraph_format.left_indent
    )
    assert doc.paragraphs[1].paragraph_format.first_line_indent == 0


@pytest.mark.parametrize(
    "body",
    (
        "<table><tr>" + "".join(f"<td>Column {i}</td>" for i in range(64)) + "</tr></table>",
        '<table><tr><td colspan="64">Spanning evidence</td></tr></table>',
        '<table><tr><td rowspan="2" colspan="63">Recorded</td></tr><tr><td>Additional</td></tr></table>',
    ),
)
def test_draft_rejects_a_table_beyond_word_column_limit(body):
    """An accepted draft must not later drop columns during export (WF-12)."""
    with pytest.raises(ValueError, match="63 columns"):
        report_drafts._sanitize(body)
    with pytest.raises(ValueError, match="63 columns"):
        client_documents.word(_draft_markup(body), "Layout review")


def test_technical_pdf_long_narrow_cell_remains_on_visible_pages(tmp_path):
    """Every line of a very tall row is drawn inside page margins (WF-03)."""
    from pypdf import PdfReader

    text = "ordinary record " * 200 + "FINAL-OBSERVATION"
    markup = (
        "<table><tr><th style='width:75%'>Key</th><th style='width:25%'>Notes</th></tr>"
        "<tr><td>Reviewed</td><td>" + text + "</td></tr></table>"
    )
    target = pdf.text_pdf(markup, tmp_path / "report.pdf", title="Long report")
    reader = PdfReader(target)
    fragments = []

    def visit(fragment, _cm, tm, _font, _size):
        line = fragment.strip()
        if line and line.split(maxsplit=1)[0] in {"ordinary", "record", "FINAL-OBSERVATION"}:
            fragments.append((line, tm[5]))

    assert len(reader.pages) >= 2
    for page in reader.pages:
        start = len(fragments)
        page.extract_text(visitor_text=visit)
        lines = fragments[start:]
        assert lines and all(48 <= y <= float(page.mediabox.top) - 48 for _, y in lines)
    assert " ".join(line for line, _ in fragments) == text


@pytest.mark.skipif(
    not (shutil.which("soffice") or shutil.which("libreoffice")), reason="Writer not installed"
)
def test_technical_pdf_retains_unicode_and_embedded_timeline(tmp_path):
    """An exported PDF includes its local timeline image and multilingual filename (WF-03)."""
    from PIL import Image
    from pypdf import PdfReader

    image = BytesIO()
    Image.new("RGB", (40, 20), (20, 130, 220)).save(image, format="PNG")
    png = base64.b64encode(image.getvalue()).decode()
    markup = (
        "<h1>Review</h1><p>Evidence file: 報告.txt</p>"
        '<img alt="Timeline chart" width="300" src="data:image/png;base64,' + png + '">'
    )
    reader = PdfReader(pdf.text_pdf(markup, tmp_path / "report.pdf"))
    assert "報告.txt" in "\n".join(page.extract_text() for page in reader.pages)
    assert any(len(page.images) for page in reader.pages)


def test_tracking_trace_excludes_an_explicitly_unresolved_historical_reference(tmp_path):
    from fireblade.core import case_workspace as ws

    data = ws.load(tmp_path)
    events = []
    for label, stamp, resolution in (
        ("Earlier historical note", "2026-01-01T10:00:00Z", "ambiguous"),
        ("Later confirmed record", "2026-01-01T12:00:00Z", "bound"),
    ):
        event = tracking.event_fields(
            {
                "description": label,
                "time": stamp,
                "machine": "office",
                "verdict": "confirmed",
            }
        )
        events.append(
            dict(
                event,
                id=ws.identifier(),
                origin={
                    "record": label + ".timeline",
                    "line": 1,
                    "file": label + ".csv",
                    "record_resolution": resolution,
                },
            )
        )
    markup = client_documents.tracking_report("Review", data, events, [], language="en")
    parsed = html.fromstring(markup)
    first = parsed.xpath("string(//tr[td[1]='First confirmed trace in scope']/td[2])")
    assert "Later confirmed record.csv" in first
    assert "Earlier historical note.csv" not in first
    assert "Historical reference — unresolved" in parsed.text_content()


def test_selected_spreadsheet_template_inspection_failure_is_reported(monkeypatch):
    """A read failure in an otherwise valid Office model must not silently change layout."""
    model = Workbook()
    model.active.title = "Indicators"
    model.active.append(["Type", "Value", "Comment"])
    stream = BytesIO()
    model.save(stream)

    # External workbook inspection is unavailable after the model was validated.
    def unreadable(*args, **kwargs):
        raise OSError("Spreadsheet reader unavailable")

    monkeypatch.setattr(tracking, "load_workbook", unreadable)
    workbook = load_workbook(
        BytesIO(
            tracking.workbook(
                tracking.tables({"actions": [], "iocs": [], "entities": []}, [], []),
                template=stream.getvalue(),
            )
        )
    )
    assert "IoCs" in workbook.sheetnames
    assert "Export notes" in workbook.sheetnames
    assert "template" in workbook["Export notes"]["A2"].value.lower()
    assert "default" in workbook["Export notes"]["A2"].value.lower()


def test_literal_masks_share_canonical_caseless_matching_with_rule_validation():
    """Ordinary typographic variants of a recorded name use one consistent literal rule."""
    from fireblade.web import report_redaction

    text = "Cafe\u0301 — Chloe\u0301 and CHLOÉ"
    rendered, title, count = report_redaction.redact(
        "<p>" + text + "</p>",
        "Review for Chloe\u0301",
        [{"value": "Chloé", "replacement": "Person A"}],
    )
    assert html.fromstring(rendered).text_content() == "Cafe\u0301 — Person A and Person A"
    assert title == "Review for Person A"
    assert count == 2
    with pytest.raises(ValueError, match="only be masked once"):
        report_redaction.compile_rules(
            [
                {"value": "Chloé", "replacement": "Person A"},
                {"value": "Chloe\u0301", "replacement": "Person B"},
            ]
        )
