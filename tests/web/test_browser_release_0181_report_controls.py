"""New report-editor crossings for controls missing from the release capture.

FIREBLADE_REPORT_CONTROLS_URL may select a real running Host with LibreOffice.
Otherwise the ordinary real-Host fixture is used. The native Writer roundtrip
requires that explicit URL. No application request is intercepted.
"""

import os
from io import BytesIO
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from uuid import uuid4
from zipfile import ZipFile

import httpx
import pytest
from _browser import browser_page
from conftest import make_case
from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Mm
from lxml import html
from playwright.sync_api import expect


@pytest.fixture()
def study(request, tmp_path):
    target = os.environ.get("FIREBLADE_REPORT_CONTROLS_URL", "").rstrip("/")
    name = "0181 report controls " + request.node.name[5:43] + " " + uuid4().hex[:6]
    csv = "Timestamp,Host,Record\n2026-12-19T10:00:00Z,LAB-CONTROLS,SOURCE-0181\n"
    if target:
        case = (
            httpx.post(
                target + "/api/cases", json={"name": name, "environment": "windows"}, timeout=60
            )
            .raise_for_status()
            .json()["id"]
        )
        httpx.post(
            f"{target}/api/cases/{case}/upload",
            params={"organization": "files"},
            files={"file": ("controls.csv", csv.encode(), "text/csv")},
            timeout=60,
        ).raise_for_status()
    else:
        server = request.getfixturevalue("server")
        target = server[0]
        case = make_case(server, name, csv)
    folder = Path(os.environ.get("FIREBLADE_REPORT_CONTROL_ARTIFACTS") or tmp_path)
    folder.mkdir(parents=True, exist_ok=True)
    with httpx.Client(base_url=target, timeout=240) as client:
        base = f"/api/cases/{case}"
        client.post(
            base + "/tracking/events",
            json={
                "analysis": 0,
                "row": 1,
                "verdict": "confirmed",
                "description": "Verified source for the control exercise",
            },
        ).raise_for_status()
        yield client, target, name, base, folder


def _studio(page, title=None):
    page.click('[data-menu="case"]')
    page.locator('[data-for="case"] [data-act="report-drafts"]').click()
    expect(page.locator("#draft-studio-title")).to_be_visible()
    if title:
        page.get_by_role("button", name=title, exact=True).click()
        expect(
            page.frame_locator("#draft-editor").locator("body[contenteditable=true]")
        ).to_be_visible()
        page.uncheck("#draft-autosave")


def _seed(study, title, body):
    client, _, _, base, _ = study
    draft = (
        client.post(base + "/report-drafts", json={"title": title, "language": "fr"})
        .raise_for_status()
        .json()
    )
    path = base + "/report-drafts/" + draft["id"]
    client.put(path, json={"revision": 1, "title": title, "body": body}).raise_for_status()
    return path


def _select(page, editor, text):
    editor.get_by_text(text, exact=True).click()
    page.keyboard.press("Home")
    page.keyboard.press("Shift+End")


def _download(page, suffix, folder, label):
    link = page.locator(f'#draft-export-result a[href$=".{suffix}"]')
    expect(link).to_be_visible(timeout=60000)
    href = urljoin(page.url, link.get_attribute("href"))
    with page.expect_download(timeout=60000) as downloaded:
        link.click()
    download = downloaded.value
    assert download.suggested_filename == urlsplit(href).path.rsplit("/", 1)[-1]
    path = folder / f"{label}.{suffix}"
    download.save_as(path)
    payload = path.read_bytes()
    assert payload == httpx.get(href, timeout=60).raise_for_status().content
    return payload


def test_prepare_cover_context_and_missing_coverage_survive_aborted_new_preparation(study):
    """Starting another preparation must preserve the open report's unsaved editorial note."""
    client, target, name, base, _ = study
    with browser_page(target, name, width=1700, height=1100) as page:
        _studio(page)
        page.click("#draft-first-create")
        page.fill("#draft-create-title", "Rapport des contrôles")
        page.fill("#draft-create-analyst", "Anaïs Duval")
        page.fill("#draft-create-description", "Revue dédiée aux pièces synthétiques.")
        page.select_option("#draft-create-language", "fr")
        page.check("#draft-create-coverage")
        page.click("#draft-create-next")
        preview = page.frame_locator("#draft-create-preview")
        expect(preview.locator("body")).to_contain_text("Revue dédiée aux pièces synthétiques.")
        expect(preview.locator("body")).to_contain_text("Anaïs Duval")
        expect(preview.locator("body")).to_contain_text("Couverture de la collecte")
        expect(preview.locator("body")).to_contain_text(
            "Aucun contrôle de collecte enregistré n’était disponible."
        )
        page.click("#draft-create-submit")
        editor = page.frame_locator("#draft-editor")
        expect(editor.locator("body[contenteditable=true]")).to_be_visible()
        page.uncheck("#draft-autosave")
        editor.locator("body").press("Control+End")
        page.keyboard.press("Enter")
        page.keyboard.type("Note de revue conservée pendant la préparation.")
        page.get_by_role("button", name="1 Prepare", exact=True).click()
        page.fill("#draft-create-title", "Preparation to abandon")
        page.click("#draft-create-close")
        page.get_by_role("button", name="2 Edit", exact=True).click()
        expect(page.locator("#draft-editor")).to_be_focused()
        expect(editor.locator("body")).to_contain_text(
            "Note de revue conservée pendant la préparation."
        )
        page.click("#draft-save")
        expect(page.locator("#draft-status")).to_contain_text("Revision 2")
        [draft] = client.get(base + "/report-drafts").raise_for_status().json()["drafts"]
        saved = client.get(base + "/report-drafts/" + draft["id"]).raise_for_status().json()
        assert saved["title"] == "Rapport des contrôles" and saved["language"] == "fr"
        tree = html.fragment_fromstring(saved["body"], create_parent="div")
        assert (
            tree.xpath(".//section[@class='cover']")[0]
            .text_content()
            .count("Rapport des contrôles")
            == 1
        )
        assert "Anaïs Duval" in tree.text_content()
        assert "Note de revue conservée pendant la préparation." in tree.text_content()
        assert "Preparation to abandon" not in tree.text_content()


def test_typography_link_and_scoped_find_reach_saved_word_without_changing_zoomed_content(study):
    """Toolbar formatting must reach the saved document; searching and zooming must not edit it."""
    client, target, name, _, folder = study
    path = _seed(
        study,
        "Editorial styles",
        "<h2>Assessment</h2><p>Approved finding</p><p>Obsolete label</p>"
        "<p><strong><em>Pasted sample</em></strong></p><p>Reference alpha</p>"
        "<p>Supporting details</p><h2>Evidence</h2><p>Reference beta</p>",
    )
    with browser_page(target, name, width=1700, height=1100) as page:
        _studio(page, "Editorial styles")
        editor = page.frame_locator("#draft-editor")
        _select(page, editor, "Approved finding")
        for label in ("Bold", "Italic", "Underline"):
            page.get_by_role("button", name=label, exact=True).click()
        page.select_option("#draft-align", "justifyCenter")
        page.click("#draft-more")
        page.select_option("#draft-font", "Georgia")
        page.fill("#draft-text-color", "#123456")
        page.fill("#draft-highlight", "#ffe680")
        _select(page, editor, "Obsolete label")
        page.get_by_role("button", name="Strikethrough", exact=True).click()
        _select(page, editor, "Pasted sample")
        page.get_by_role("button", name="Clear style", exact=True).click()
        assert editor.get_by_text("Pasted sample", exact=True).evaluate(
            "node => [getComputedStyle(node).fontWeight, getComputedStyle(node).fontStyle]"
        ) == ["400", "normal"]
        _select(page, editor, "Supporting details")
        page.select_option("#draft-paragraph-style", "h3")
        expect(editor.get_by_role("heading", name="Supporting details", level=3)).to_be_visible()
        _select(page, editor, "Reference alpha")
        page.click("#draft-link")
        page.locator("#ask-input").fill("https://example.invalid/review/0181")
        page.locator("#ask-input").press("Enter")
        expect(editor.get_by_role("link", name="Reference alpha")).to_have_attribute(
            "href", "https://example.invalid/review/0181"
        )
        page.click("#draft-save")
        expect(page.locator("#draft-status")).to_contain_text("Revision 3")
        before_view = client.get(path).raise_for_status().json()
        page.select_option("#draft-zoom", "1.25")
        assert editor.locator("html").evaluate("node => node.style.zoom") == "1.25"
        page.locator("#draft-outline").get_by_role("button", name="Evidence", exact=True).click()
        page.click("#draft-open-find")
        page.fill("#draft-find-text", "Reference")
        page.locator("#draft-find button[type=submit]").click()
        expect(page.locator("#draft-find-status")).to_have_text("Match selected")
        assert (
            editor.locator("body").evaluate(
                "node => node.ownerDocument.getSelection().anchorNode.parentElement.closest('p').textContent"
            )
            == "Reference beta"
        )
        page.click("#draft-find-close")
        expect(page.locator("#draft-find")).not_to_be_visible()
        page.click("#draft-full-document")
        editor.locator("body").press("Control+Home")
        page.click("#draft-open-find")
        page.fill("#draft-find-text", "Reference")
        page.locator("#draft-find button[type=submit]").click()
        assert (
            editor.locator("body").evaluate(
                "node => node.ownerDocument.getSelection().anchorNode.parentElement.closest('p').textContent"
            )
            == "Reference alpha"
        )
        page.locator("#draft-find button[type=submit]").click()
        assert (
            editor.locator("body").evaluate(
                "node => node.ownerDocument.getSelection().anchorNode.parentElement.closest('p').textContent"
            )
            == "Reference beta"
        )
        page.click("#draft-find-prev")
        assert (
            editor.locator("body").evaluate(
                "node => node.ownerDocument.getSelection().anchorNode.parentElement.closest('p').textContent"
            )
            == "Reference alpha"
        )
        page.click("#draft-find-close")
        assert client.get(path).raise_for_status().json() == before_view
        page.click("#draft-open-export")
        page.get_by_role("button", name="Export Word", exact=True).click()
        payload = _download(page, "docx", folder, "typography")
        document = Document(BytesIO(payload))
        assert document.core_properties.title == "Editorial styles"
        paragraphs = {paragraph.text: paragraph for paragraph in document.paragraphs}
        approved = paragraphs["Approved finding"]
        assert approved.alignment == WD_ALIGN_PARAGRAPH.CENTER
        assert all(run.bold and run.italic and run.underline for run in approved.runs if run.text)
        assert all(run.font.name == "Georgia" for run in approved.runs if run.text)
        assert all(str(run.font.color.rgb) == "123456" for run in approved.runs if run.text)
        assert "ffe680" in approved._p.xml.lower()
        assert any(run.font.strike for run in paragraphs["Obsolete label"].runs)
        assert all(not run.bold and not run.italic for run in paragraphs["Pasted sample"].runs)
        assert paragraphs["Supporting details"].style.name == "Heading 2"
        with ZipFile(BytesIO(payload)) as package:
            assert (
                "https://example.invalid/review/0181"
                in package.read("word/_rels/document.xml.rels").decode()
            )


def test_action_lists_history_and_table_cleanup_preserve_the_final_review(study):
    """Undo/redo and removing scratch table rows must keep the actual recommendations intact."""
    client, target, name, _, _ = study
    path = _seed(
        study,
        "Action checklist",
        "<h2>Remediation</h2><p>Contact the custodian</p><p>Verify the archive</p><p>Table insertion point</p>",
    )
    with browser_page(target, name, width=1700, height=1100) as page:
        _studio(page, "Action checklist")
        editor = page.frame_locator("#draft-editor")
        _select(page, editor, "Contact the custodian")
        page.get_by_role("button", name="Bullets", exact=True).click()
        item = editor.locator("li").filter(has_text="Contact the custodian")
        expect(item).to_have_count(1)
        left = item.bounding_box()["x"]
        page.click("#draft-more")
        page.get_by_role("button", name="+ Indent", exact=True).click()
        assert item.bounding_box()["x"] > left + 10
        page.get_by_role("button", name="− Indent", exact=True).click()
        assert abs(item.bounding_box()["x"] - left) < 2
        _select(page, editor, "Verify the archive")
        page.get_by_role("button", name="Numbering", exact=True).click()
        expect(editor.locator("ol li")).to_have_text(["Verify the archive"])
        editor.get_by_text("Verify the archive", exact=True).click()
        page.keyboard.press("End")
        page.keyboard.type(" - checked")
        page.get_by_role("button", name="Undo", exact=True).click()
        expect(editor.locator("ol li")).to_have_text(["Verify the archive"])
        page.get_by_role("button", name="Redo", exact=True).click()
        expect(editor.locator("ol li")).to_have_text(["Verify the archive - checked"])
        editor.get_by_text("Table insertion point", exact=True).click()
        page.keyboard.press("End")
        page.keyboard.press("Enter")
        page.click("#draft-insert-table")
        page.fill("#draft-table-rows", "2")
        page.fill("#draft-table-columns", "2")
        page.uncheck("#draft-table-header")
        page.get_by_role("button", name="Insert table", exact=True).click()
        for position, value in enumerate(("Source exact", "Confirmed", "Temporary", "Remove me")):
            if position:
                page.keyboard.press("Tab")
            page.keyboard.type(value)
        editor.get_by_role("cell", name="Temporary", exact=True).click()
        page.get_by_role("button", name="Delete row", exact=True).click()
        expect(editor.locator("table tr")).to_have_count(1)
        expect(editor.locator("table th")).to_have_count(0)
        editor.locator("body").press("Control+End")
        page.keyboard.press("Enter")
        page.click("#draft-insert-table")
        page.fill("#draft-table-rows", "1")
        page.fill("#draft-table-columns", "1")
        page.get_by_role("button", name="Insert table", exact=True).click()
        page.keyboard.type("Discarded scratch")
        page.get_by_role("button", name="Delete table", exact=True).click()
        expect(editor.locator("table")).to_have_count(1)
        page.click("#draft-save")
        expect(page.locator("#draft-status")).to_contain_text("Revision 3")
        saved = client.get(path).raise_for_status().json()
        tree = html.fragment_fromstring(saved["body"], create_parent="div")
        assert tree.xpath(".//ul/li/text()") == ["Contact the custodian"]
        assert tree.xpath(".//ol/li/text()") == ["Verify the archive - checked"]
        assert [[cell.text_content() for cell in row] for row in tree.xpath(".//table//tr")] == [
            ["Source exact", "Confirmed"]
        ]
        for removed in ("Temporary", "Remove me", "Discarded scratch"):
            assert removed not in tree.text_content()


def _template(margin):
    document = Document()
    document.sections[0].left_margin = Mm(margin)
    document.add_paragraph("OBSOLETE-MODEL-CONTENT")
    stream = BytesIO()
    document.save(stream)
    return stream.getvalue()


def test_gui_template_replacement_and_clear_download_the_current_saved_word_revision(study):
    """Replacing and clearing an export layout must affect the new download, never its saved source."""
    client, target, name, _, folder = study
    path = _seed(study, "Template review", "<h2>Delivery</h2><p>Current reviewed content.</p>")
    with browser_page(target, name, width=1700, height=1100) as page:
        _studio(page, "Template review")
        editor = page.frame_locator("#draft-editor")
        editor.get_by_text("Current reviewed content.", exact=True).click()
        page.keyboard.press("End")
        page.keyboard.type(" Approved revision three.")
        page.get_by_role("button", name="4 Deliver", exact=True).click()
        panel = page.locator("#draft-template")
        for label, margin in (("first-model.docx", 14), ("replacement-model.docx", 37)):
            with page.expect_file_chooser() as chooser:
                panel.locator(".export-template-choose").click()
            chooser.value.set_files(
                {
                    "name": label,
                    "mimeType": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    "buffer": _template(margin),
                }
            )
            expect(panel.locator(".export-template-name")).to_have_text(label)
            page.get_by_role("button", name="Export Word", exact=True).click()
            data = _download(page, "docx", folder, label.removesuffix(".docx"))
            document = Document(BytesIO(data))
            assert document.core_properties.title == "Template review"
            assert round(document.sections[0].left_margin.mm) == margin
            assert "Current reviewed content. Approved revision three." in document.element.xml
            assert "OBSOLETE-MODEL-CONTENT" not in document.element.xml
        panel.locator(".export-template-clear").click()
        expect(panel.locator(".export-template-name")).to_have_text("Generic layout")
        page.get_by_role("button", name="Export Word", exact=True).click()
        generic = Document(BytesIO(_download(page, "docx", folder, "generic-after-clear")))
        assert generic.core_properties.title == "Template review"
        assert round(generic.sections[0].left_margin.mm) != 37
        assert "Current reviewed content. Approved revision three." in generic.element.xml
        saved = client.get(path).raise_for_status().json()
        assert saved["revision"] == 3
        assert "Approved revision three." in saved["body"]
        assert "OBSOLETE-MODEL-CONTENT" not in saved["body"]


@pytest.mark.skipif(
    not os.environ.get("FIREBLADE_REPORT_CONTROLS_URL"),
    reason="Set FIREBLADE_REPORT_CONTROLS_URL to a real Host with LibreOffice for the GUI Writer roundtrip",
)
def test_masked_writer_exchange_cancel_then_import_and_pdf_deliver_the_revised_copy(study):
    """Cancel must not import; a later Writer exchange must deliver the new copy's saved revision."""
    from pypdf import PdfReader

    client, target, name, base, folder = study
    path = _seed(
        study,
        "Masked Writer source",
        "<h2>Échanges vérifiés</h2><p>HOST-MASK-0181 sous revue.</p><table><tr><th>Source</th><th>État</th></tr><tr><td>controls.csv · ligne 1</td><td>Confirmé</td></tr></table>",
    )
    original = client.get(path).raise_for_status().json()
    with browser_page(target, name, width=1700, height=1100) as page:
        _studio(page, "Masked Writer source")
        page.click("#draft-writer-export")
        page.fill("#draft-redactions", "HOST-MASK-0181 => Poste atelier")
        page.get_by_role("button", name="Export ODT", exact=True).click()
        expect(page.frame_locator("#draft-preview-frame").locator("body")).to_contain_text(
            "Poste atelier sous revue."
        )
        page.check("#draft-review-confirm")
        page.get_by_role("button", name="Export ODT", exact=True).click()
        exported = _download(page, "odt", folder, "masked-writer-source")
        revised = BytesIO()
        with ZipFile(BytesIO(exported)) as source, ZipFile(revised, "w") as destination:
            content = source.read("content.xml")
            assert b"HOST-MASK-0181" not in content
            assert content.count(b"sous revue.") == 1
            for entry in source.infolist():
                data = source.read(entry)
                if entry.filename == "content.xml":
                    data = data.replace(b"sous revue.", b"revu par le second analyste.")
                destination.writestr(entry, data)
        page.click("#draft-export-close")
        page.click("#draft-writer-import")
        page.set_input_files(
            "#draft-writer-file",
            {
                "name": "reviewed.odt",
                "mimeType": "application/vnd.oasis.opendocument.text",
                "buffer": revised.getvalue(),
            },
        )
        page.fill("#draft-writer-title", "Abandoned imported copy")
        page.click("#draft-writer-close")
        assert len(client.get(base + "/report-drafts").raise_for_status().json()["drafts"]) == 1
        page.click("#draft-writer-import")
        expect(page.locator("#draft-writer-title")).to_have_value("")
        expect(page.locator("#draft-writer-file")).to_have_value("")
        page.set_input_files(
            "#draft-writer-file",
            {
                "name": "reviewed.odt",
                "mimeType": "application/vnd.oasis.opendocument.text",
                "buffer": revised.getvalue(),
            },
        )
        page.fill("#draft-writer-title", "Writer approved copy")
        page.click("#draft-writer-submit")
        editor = page.frame_locator("#draft-editor")
        expect(editor.locator("body")).to_contain_text(
            "Poste atelier revu par le second analyste.", timeout=60000
        )
        page.uncheck("#draft-autosave")
        editor.locator("body").press("Control+End")
        page.keyboard.press("Enter")
        page.keyboard.type("Accord final conservé.")
        page.get_by_role("button", name="4 Deliver", exact=True).click()
        page.fill("#draft-redactions", "")
        page.click("#draft-export-preview")
        expect(page.frame_locator("#draft-preview-frame").locator("body")).to_contain_text(
            "Accord final conservé."
        )
        page.get_by_role("button", name="Export PDF", exact=True).click()
        pdf = PdfReader(BytesIO(_download(page, "pdf", folder, "writer-approved-copy")))
        assert pdf.metadata.title == "Writer approved copy"
        text = " ".join(" ".join(p.extract_text() for p in pdf.pages).split())
        assert "Poste atelier revu par le second analyste." in text
        assert "controls.csv · ligne 1" in text
        assert "Accord final conservé." in text
        assert "HOST-MASK-0181" not in text
        assert client.get(path).raise_for_status().json() == original
        drafts = client.get(base + "/report-drafts").raise_for_status().json()["drafts"]
        assert {item["title"] for item in drafts} == {
            "Masked Writer source",
            "Writer approved copy",
        }
        copied = next(item for item in drafts if item["title"] == "Writer approved copy")
        assert copied["revision"] == 2
