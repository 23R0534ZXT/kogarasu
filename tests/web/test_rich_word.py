"""Editable client drafts retain authored formatting in Word exports."""

from io import BytesIO

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Mm, Pt

from fireblade.web.client_documents import word

_DRAFT = """<!doctype html><html lang="en" data-report-draft="true"><body>
<h1>Reviewed investigation</h1>
<p style="text-align:right"><strong>Bold</strong> <em>Italic</em> <u>Underline</u>
<s>Strike</s> <span style="color:rgb(24,49,64);font-size:16px">Color</span>
<a href="https://example.invalid/evidence">Evidence source</a></p>
<h2 style="text-align:center">Findings</h2>
<blockquote>Our verified observation.</blockquote>
<ol start="4"><li>Review<ul><li>Correlate</li></ul></li><li>Report</li></ol>
<table><thead><tr><th colspan="2">Recorded evidence</th></tr></thead>
<tbody><tr><td rowspan="2" style="background-color:#e1e9fa">Source</td><td>Report</td></tr>
<tr><td><strong>Notes</strong></td></tr></tbody></table>
</body></html>"""


def test_draft_word_preserves_authored_runs_lists_links_and_table_spans():
    doc = Document(BytesIO(word(_DRAFT, "Reviewed investigation")))
    paragraphs = doc.paragraphs
    content = paragraphs[1]
    assert content.alignment == WD_ALIGN_PARAGRAPH.RIGHT
    runs = {run.text: run for run in content.runs}
    assert runs["Bold"].bold
    assert runs["Italic"].italic
    assert runs["Underline"].underline
    assert runs["Strike"].font.strike
    assert str(runs["Color"].font.color.rgb) == "183140"
    assert runs["Color"].font.size == Pt(12)
    assert content.hyperlinks[0].url == "https://example.invalid/evidence"
    assert paragraphs[2].style.name == "Heading 1"
    assert paragraphs[2].alignment == WD_ALIGN_PARAGRAPH.CENTER
    assert paragraphs[3].style.name == "Quote"
    assert [p.text for p in paragraphs[4:]] == ["4. Review", "• Correlate", "5. Report"]
    table = doc.tables[0]
    assert table.cell(0, 0).text == table.cell(0, 1).text == "Recorded evidence"
    assert table.cell(1, 0).text == table.cell(2, 0).text == "Source"
    assert table.cell(2, 1).paragraphs[0].runs[0].bold
    assert 'w:fill="E1E9FA"' in table.cell(1, 0)._tc.xml


def test_anonymous_rich_draft_keeps_template_geometry_and_drops_link_targets():
    model = Document()
    model.sections[0].top_margin = Mm(17)
    model.add_heading("Findings", 1).runs[0].font.size = Pt(19)
    model.sections[0].header.paragraphs[0].text = "Previous case letterhead"
    payload = BytesIO()
    model.save(payload)
    anonymous = _DRAFT.replace(
        'data-report-draft="true"', 'data-report-draft="true" data-layout="anonymous"'
    )

    doc = Document(BytesIO(word(anonymous, "Reviewed investigation", template=payload.getvalue())))
    assert doc.sections[0].top_margin == model.sections[0].top_margin
    assert doc.paragraphs[2].runs[0].font.size == Pt(19)
    assert "Evidence source" in doc.paragraphs[1].text
    assert not doc.paragraphs[1].hyperlinks
    assert doc.sections[0].header.is_linked_to_previous
