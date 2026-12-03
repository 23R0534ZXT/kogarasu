"""Client reports carry the case attribution and the submitted archive manifest."""

from io import BytesIO

from docx import Document
from lxml import html

from fireblade.core.case_workspace import empty
from fireblade.web import client_documents, report_drafts
from fireblade.web.report_redaction import redact


def test_archive_manifest_and_analyst_are_consistent_in_both_languages_and_masked_exports(tmp_path):
    info = {
        "case_name": "North <Site>",
        "analyst": "Case Analyst A",
        "archives": [
            {
                "name": "Machine & <West>.zip",
                "size": 0,
                "sha256": "92" * 32,
                "description": 'West site <img src="photo"> inventory',
            },
            {"name": "Earlier.tar", "size": None, "sha256": "", "description": ""},
        ],
    }
    evidence = [
        {"name": "sample.zip", "kind": "archive", "file": "/private/cases/sample.zip"},
        {
            "name": "log.csv",
            "kind": "table",
            "file": "/private/staging/extracted/001/log.csv",
            "container": "/private/cases/sample.zip",
            "label": "sample.zip!/capture/log.csv",
        },
    ]
    for language, heading, unknown in (
        ("en", "Source archives", "Not recorded"),
        ("fr", "Archives sources", "Non renseigné"),
    ):
        markup = client_documents.report(
            "Catalog name",
            empty(),
            [],
            evidence,
            language=language,
            title="Review",
            analyst="Report Author B",
            case_information=info,
        )
        parsed = html.document_fromstring(markup)
        assert not parsed.xpath("//img")
        assert "/private/" not in markup
        assert "sample.zip!/capture/log.csv" not in parsed.text_content()
        assert ("2 entries" if language == "en" else "2 entrées") in parsed.text_content()
        assert "North <Site>" in parsed.text_content()
        for name in ("Case Analyst A", "Report Author B"):
            assert parsed.xpath("//td[text()=$name]", name=name)
        section = parsed.xpath("//h4[text()=$title]", title=heading)[0]
        rows = section.xpath("following-sibling::table[1]/tbody/tr")
        assert [c.text_content() for c in rows[0]] == [
            "Machine & <West>.zip",
            "0",
            "92" * 32,
            'West site <img src="photo"> inventory',
        ]
        assert [c.text_content() for c in rows[1]][:3] == ["Earlier.tar", unknown, unknown]

        options = [
            {"value": "Machine & <West>.zip", "replacement": "Archive 1"},
            {"value": "Case Analyst A", "replacement": "Investigator"},
            {"value": "West site", "replacement": "Site A"},
            {"value": "92" * 32, "replacement": "Hash 1"},
        ]
        standard, _, _ = redact(markup, "Review", options)
        draft = {
            "title": "Review",
            "language": language,
            "body": report_drafts._body(parsed.find("body")),
        }
        reviewed, _, _ = report_drafts._export_markup(draft, options)
        for document in (standard, reviewed):
            tree = html.document_fromstring(document)
            assert all(rule["value"] not in tree.text_content() for rule in options)
            assert all(rule["replacement"] in tree.text_content() for rule in options)
            word = Document(BytesIO(client_documents.word(document, "Review")))
            cells = [cell.text for table in word.tables for row in table.rows for cell in row.cells]
            assert "Archive 1" in cells and "Hash 1" in cells and "Investigator" in cells
            assert 'Site A <img src="photo"> inventory' in cells

    from pypdf import PdfReader

    target = tmp_path / "review.pdf"
    client_documents.pdf(reviewed, "Review", target)
    pdf_text = "\n".join(page.extract_text() for page in PdfReader(target).pages)
    assert "Archive 1" in pdf_text and "Hash 1" in pdf_text
    assert "Case Analyst A" not in pdf_text and "West site" not in pdf_text


def test_reviewed_draft_snapshots_archive_descriptions_and_reporter_from_case_info(tmp_path):
    from hashlib import sha256
    from zipfile import ZipFile

    from fastapi.testclient import TestClient

    from fireblade.core.investigations import InvestigationLibrary
    from fireblade.web.server import create_app

    root = tmp_path / "cases"
    case = InvestigationLibrary(root).create("Review of acquisition")["id"]
    source = tmp_path / "North & West.zip"
    with ZipFile(source, "w") as archive:
        archive.writestr("system.csv", "Host,Observation\nSite A,Record reviewed\n")
    submitted = source.read_bytes()
    base = f"/api/cases/{case}"
    with TestClient(create_app(root)) as http:
        http.post(base + "/import", json={"source": str(source)}).raise_for_status()
        info_path = base + "/information"
        info = http.get(info_path).raise_for_status().json()
        archive = next(item for item in info["archives"] if item["name"] == source.name)
        assert archive["sha256"] == sha256(submitted).hexdigest() and archive["size"] == len(
            submitted
        )
        saved = (
            http.put(
                info_path,
                json={
                    "revision": info["revision"],
                    "analyst": "Investigator Rivera",
                    "descriptions": {archive["key"]: "First description <North>"},
                },
            )
            .raise_for_status()
            .json()
        )
        draft = http.post(base + "/report-drafts", json={}).raise_for_status().json()
        path = base + f"/report-drafts/{draft['id']}"
        assert "First description &lt;North&gt;" in draft["body"]
        assert str(tmp_path) not in draft["body"]
        http.put(
            info_path,
            json={
                "revision": saved["revision"],
                "analyst": "Investigator Rivera",
                "descriptions": {archive["key"]: "Updated after review"},
            },
        ).raise_for_status()
        masked = (
            http.post(
                path + "/export",
                json={
                    "revision": draft["revision"],
                    "preview": True,
                    "redactions": [
                        {"value": "Investigator Rivera", "replacement": "Case analyst A"}
                    ],
                },
            )
            .raise_for_status()
            .json()["html"]
        )
        assert "First description &lt;North&gt;" in masked and "Updated after review" not in masked
        assert "Case analyst A" in masked and "Investigator Rivera" not in masked
        assert source.name in html.document_fromstring(masked).text_content()
        for markup in (
            http.post(base + "/client-report", json={"preview": True})
            .raise_for_status()
            .json()["html"],
            http.get(base + "/tracking/export/html", params={"language": "en"})
            .raise_for_status()
            .text,
        ):
            assert "Updated after review" in markup and "First description" not in markup
            assert archive["sha256"] in markup and f"<td>{len(submitted)}</td>" in markup
            assert "Investigator Rivera" in markup
