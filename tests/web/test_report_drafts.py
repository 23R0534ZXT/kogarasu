"""Saved client drafts retain edited content through restart, export and case transfer."""

from io import BytesIO

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Pt
from fastapi.testclient import TestClient
from lxml import html

from fireblade.core.investigations import InvestigationLibrary
from fireblade.web.server import create_app


def test_draft_reopens_with_its_own_evidence_and_rejects_stale_saves(tmp_path):
    root = tmp_path / "cases"
    case = InvestigationLibrary(root).create("Incident review")["id"]
    base = f"/api/cases/{case}"
    drafts = base + "/report-drafts"
    with TestClient(create_app(root)) as http:
        assert http.get(drafts).raise_for_status().json() == {"drafts": []}
        http.put(
            base + "/incident-context", json={"objectives": "Review original evidence"}
        ).raise_for_status()
        draft = http.post(drafts, json={"language": "fr"}).raise_for_status().json()
        assert draft["title"] == "Rapport d’investigation — Incident review"
        assert "Review original evidence" in draft["body"]
        assert 'lang="fr"' in draft["html"]
        path = f"{drafts}/{draft['id']}"
        http.put(
            base + "/incident-context", json={"objectives": "Later case change"}
        ).raise_for_status()
        formatted = draft["body"].replace(
            "<p>Rapport d’investigation — Incident review</p>",
            "<p><strong>Rapport d’investigation — Incident review</strong></p>",
        )
        saved = (
            http.put(
                path,
                json={
                    "title": "Review <approved>",
                    "revision": draft["revision"],
                    "body": formatted
                    + '<p style="text-align: center"><strong>Analyst note</strong></p>',
                },
            )
            .raise_for_status()
            .json()
        )
        assert saved["revision"] > draft["revision"]
        assert (
            http.put(
                path,
                json={"title": "Stale", "revision": draft["revision"], "body": "<p>Stale text</p>"},
            ).status_code
            == 409
        )

    with TestClient(create_app(root)) as http:
        restored = http.get(path).raise_for_status().json()
        assert restored == saved
        assert "Review original evidence" in restored["body"]
        assert "Later case change" not in restored["body"]
        assert "<strong>Analyst note</strong>" in restored["body"]
        assert "<title>Review &lt;approved&gt;</title>" in restored["html"]
        assert (
            html.document_fromstring(restored["html"]).find("body/section/p/strong").text
            == "Review <approved>"
        )
        assert http.get(drafts).raise_for_status().json()["drafts"] == [
            {key: restored[key] for key in ("id", "title", "language", "revision", "updated")}
        ]


def test_draft_exports_the_reviewed_saved_revision_and_removes_unsafe_markup(tmp_path):
    case = InvestigationLibrary(tmp_path).create("Containment")["id"]
    with TestClient(create_app(tmp_path)) as http:
        base = f"/api/cases/{case}/report-drafts"
        current = http.post(base, json={"title": "Review"}).raise_for_status().json()
        path = f"{base}/{current['id']}"
        edited = (
            http.put(
                path,
                json={
                    "title": "Sensitive title",
                    "revision": current["revision"],
                    "body": '<p style="text-align:center; color: #181818; font-size: xx-large; position:fixed" onclick="handler()">'
                    "<strong>Sen</strong><em>sitive</em> saved note</p>"
                    '<p><a href="javascript:handler()">Unsafe link</a> '
                    '<a href="https://example.invalid/review">Reference</a></p>'
                    '<img src="https://example.invalid/track">'
                    '<script>script body</script><iframe src="https://example.invalid/embed"></iframe>',
                },
            )
            .raise_for_status()
            .json()
        )
        body = html.document_fromstring(edited["html"]).find("body")
        assert body.find("p/strong").text == "Sen"
        assert dict(body.find("p").attrib) == {
            "style": "text-align: center; color: #181818; font-size: 24pt"
        }
        assert [node.get("href") for node in body.findall("p/a")] == [
            None,
            "https://example.invalid/review",
        ]
        assert body.xpath(".//script|.//img|.//iframe") == []
        assert "script body" not in body.text_content()
        assert (
            http.post(
                path + "/export", json={"revision": current["revision"], "format": "docx"}
            ).status_code
            == 409
        )

        options = {
            "revision": edited["revision"],
            "redactions": [{"value": "Sensitive", "replacement": "Client A"}],
        }
        preview = (
            http.post(path + "/export", json={**options, "preview": True}).raise_for_status().json()
        )
        assert preview["title"] == "Client A title" and preview["masked"] == 2
        assert "Client A" in preview["html"] and "Sensitive" not in preview["html"]
        assert "example.invalid" not in preview["html"]
        result = (
            http.post(
                path + "/export", json={**options, "format": "docx", "body": "Forged draft content"}
            )
            .raise_for_status()
            .json()
        )
        report = Document(BytesIO(http.get(result["url"]).raise_for_status().content))
        assert report.paragraphs[0].text == "Client A saved note"
        assert report.paragraphs[0].runs[0].bold
        assert report.paragraphs[0].runs[0].font.size == Pt(24)
        assert report.paragraphs[0].alignment == WD_ALIGN_PARAGRAPH.CENTER
        assert "Forged draft content" not in report.element.xml
        assert "Sensitive saved note" not in report.element.xml
        source = html.document_fromstring(http.get(path).raise_for_status().json()["html"])
        assert source.find("body/p").text_content() == "Sensitive saved note"


def test_draft_survives_two_portable_case_transfers(tmp_path):
    case = InvestigationLibrary(tmp_path).create("Portable investigation")["id"]
    with TestClient(create_app(tmp_path)) as http:
        base = f"/api/cases/{case}/report-drafts"
        draft = http.post(base, json={"title": "Working report"}).raise_for_status().json()
        for copy in range(2):
            case_path = f"/api/cases/{case}"
            platform = http.post(case_path + "/package").raise_for_status().json()
            archive = http.get(platform["url"]).raise_for_status().content
            case = (
                http.post("/api/cases/import-package", files={"file": ("case.fireblade", archive)})
                .raise_for_status()
                .json()["id"]
            )
            path = f"/api/cases/{case}/report-drafts/{draft['id']}"
            assert http.get(path).raise_for_status().json() == draft
            draft = (
                http.put(
                    path,
                    json={
                        "revision": draft["revision"],
                        "title": draft["title"],
                        "body": f"<p>Copy {copy + 1}</p>",
                    },
                )
                .raise_for_status()
                .json()
            )
        assert draft["body"] == "<p>Copy 2</p>"
