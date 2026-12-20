"""Read four real rendered deliveries from a running 0.18.1 image.

No server or renderer is replaced. Set FIREBLADE_IMAGE_URL for the image and,
optionally, FIREBLADE_RENDERED_REPORT_ARTIFACTS to retain the exported files.
"""

import json
import os
from io import BytesIO
from pathlib import Path
from uuid import uuid4
from zipfile import ZipFile

import httpx
import pytest
from lxml import etree, html


def _text(value):
    return " ".join(value.split())


@pytest.fixture(scope="module")
def saved_french_report(base, tmp_path_factory):
    folder = Path(
        os.environ.get("FIREBLADE_RENDERED_REPORT_ARTIFACTS")
        or tmp_path_factory.mktemp("rendered-french-report")
    )
    folder.mkdir(parents=True, exist_ok=True)
    with httpx.Client(base_url=base, timeout=240) as client:
        health = client.get("/health").raise_for_status().json()
        (folder / "image-health.json").write_text(json.dumps(health, indent=2), encoding="utf-8")
        case = (
            client.post(
                "/api/cases",
                json={
                    "name": "Rendu français 0181 " + uuid4().hex[:8],
                    "description": "Données entièrement synthétiques pour la qualification des exports.",
                    "environment": "windows",
                    "display_timezone": "Europe/Paris",
                },
            )
            .raise_for_status()
            .json()["id"]
        )
        case_path = f"/api/cases/{case}"
        client.post(
            case_path + "/upload",
            params={"organization": "files"},
            files={
                "file": (
                    "horodatage.csv",
                    "Timestamp,Host,Message\n"
                    "2026-12-19T23:15:30Z,HÔTE-ÉTÉ-0181,Contrôle synthétique\n".encode("utf-8-sig"),
                    "text/csv",
                )
            },
        ).raise_for_status()
        client.post(
            case_path + "/tracking/events",
            json={
                "analysis": 0,
                "row": 1,
                "time": "2026-12-19T23:15:30Z",
                "machine": "HÔTE-ÉTÉ-0181",
                "description": "Élévation écartée après contrôle — activité légitime.",
                "verdict": "confirmed",
            },
        ).raise_for_status()
        draft = (
            client.post(
                case_path + "/report-drafts",
                json={"language": "fr", "title": "Rapport d’été — HÔTE-ÉTÉ-0181"},
            )
            .raise_for_status()
            .json()
        )
        assert draft["scope"]["confirmed"] == 1
        original = html.fragment_fromstring(draft["body"], create_parent="div")
        [evidence_table] = original.xpath(
            ".//table[.//td[contains(., 'Élévation écartée après contrôle')]]"
        )
        source_row = [
            _text(" ".join(cell.itertext()))
            for cell in evidence_table.xpath(".//tr[td]")[0].xpath("./td")
        ]
        assert source_row == [
            "O1",
            "2026-12-20 00:15:30+01:00",
            "HÔTE-ÉTÉ-0181",
            "Élévation écartée après contrôle — activité légitime.",
            "S1 · horodatage.csv · ligne 1",
        ]
        body = (
            '<section class="cover"><p>Rapport d’été — HÔTE-ÉTÉ-0181</p>'
            "<p>Qualification synthétique · Équipe enquête</p></section>"
            '<div class="page-break"></div>'
            "<h2>Synthèse approuvée</h2>"
            "<p>Contrôle croisé terminé pour HÔTE-ÉTÉ-0181.</p>"
            "<h2>Chronologie vérifiée</h2><p>Heures locales : Europe/Paris.</p>"
            + html.tostring(evidence_table, encoding="unicode")
            + "<h2>Limites et suites</h2>"
            "<p>Pièce synthétique, sans donnée client.</p>"
            "<p>Relecture prévue le 2026-12-23.</p>"
        )
        path = case_path + "/report-drafts/" + draft["id"]
        saved = (
            client.put(
                path,
                json={"revision": 1, "title": "Rapport d’été — HÔTE-ÉTÉ-0181", "body": body},
            )
            .raise_for_status()
            .json()
        )
        assert saved["revision"] == 2 and saved["language"] == "fr"
        (folder / "saved-french-draft.json").write_text(
            json.dumps({"case": case, "path": path, **saved}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        yield client, path, folder


def _read_delivery(output_format, data):
    """Use independent document readers; return user-visible content and structure."""
    if output_format == "html":
        document = html.document_fromstring(data)
        assert document.get("lang") == "fr"
        return {
            "title": document.find("head/title").text,
            "text": _text(" ".join(document.find("body").itertext())),
            "headings": [node.text_content() for node in document.xpath("//h2")],
            "rows": [
                [_text(" ".join(cell.itertext())) for cell in row.xpath("./th|./td")]
                for row in document.xpath("//table/tr|//table/thead/tr|//table/tbody/tr")
            ],
            "table_count": len(document.xpath("//table")),
            "raw_text": data.decode("utf-8"),
        }
    if output_format == "docx":
        from docx import Document

        document = Document(BytesIO(data))
        rows = [
            [cell.text for cell in row.cells] for table in document.tables for row in table.rows
        ]
        with ZipFile(BytesIO(data)) as archive:
            raw = " ".join(
                archive.read(name).decode("utf-8")
                for name in archive.namelist()
                if name.endswith(".xml")
            )
        return {
            "title": document.core_properties.title,
            "text": _text(
                " ".join([paragraph.text for paragraph in document.paragraphs] + sum(rows, []))
            ),
            "headings": [
                paragraph.text
                for paragraph in document.paragraphs
                if paragraph.style.name == "Heading 1"
            ],
            "rows": rows,
            "table_count": len(document.tables),
            "raw_text": raw,
        }
    if output_format == "odt":
        namespaces = {
            "text": "urn:oasis:names:tc:opendocument:xmlns:text:1.0",
            "table": "urn:oasis:names:tc:opendocument:xmlns:table:1.0",
            "office": "urn:oasis:names:tc:opendocument:xmlns:office:1.0",
            "dc": "http://purl.org/dc/elements/1.1/",
        }
        with ZipFile(BytesIO(data)) as archive:
            document = etree.fromstring(archive.read("content.xml"))
            metadata = etree.fromstring(archive.read("meta.xml"))
            raw = " ".join(
                archive.read(name).decode("utf-8")
                for name in archive.namelist()
                if name.endswith(".xml")
            )
        return {
            "title": metadata.xpath("string(//dc:title)", namespaces=namespaces),
            "text": _text(" ".join(document.xpath("//office:body//text()", namespaces=namespaces))),
            "headings": [
                _text(" ".join(node.itertext()))
                for node in document.xpath("//text:h", namespaces=namespaces)
            ],
            "rows": [
                [_text(" ".join(cell.itertext())) for cell in row]
                for row in document.xpath("//table:table-row", namespaces=namespaces)
            ],
            "table_count": len(document.xpath("//table:table", namespaces=namespaces)),
            "raw_text": raw,
        }
    if output_format == "pdf":
        from pypdf import PdfReader

        document = PdfReader(BytesIO(data))
        assert len(document.pages) == 2, "the explicit cover break must leave one content page"
        cover = _text(document.pages[0].extract_text())
        content = _text(document.pages[1].extract_text())
        assert "Rapport d’été — Poste témoin" in cover
        assert "Synthèse approuvée" not in cover
        assert "Synthèse approuvée" in content
        text = cover + " " + content
        return {
            "title": document.metadata.title,
            "text": text,
            "raw_text": text + " " + str(document.metadata),
        }
    raise AssertionError(f"Unexpected test format: {output_format}")


@pytest.mark.parametrize("output_format", ["html", "docx", "odt", "pdf"])
def test_real_image_renders_saved_french_table_and_masked_evidence(
    saved_french_report, output_format
):
    """A lossy Writer conversion, stale draft or unmasked metadata must fail this delivery."""
    client, path, folder = saved_french_report
    result = (
        client.post(
            path + "/export",
            json={
                "revision": 2,
                "format": output_format,
                "redactions": [{"value": "HÔTE-ÉTÉ-0181", "replacement": "Poste témoin"}],
            },
        )
        .raise_for_status()
        .json()
    )
    response = client.get(result["url"]).raise_for_status()
    assert result["name"].endswith("." + output_format)
    (folder / ("rapport-francais-masque." + output_format)).write_bytes(response.content)
    (folder / (output_format + "-response.json")).write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    rendered = _read_delivery(output_format, response.content)
    (folder / (output_format + "-text.txt")).write_text(rendered["text"], encoding="utf-8")
    assert rendered["title"] == "Rapport d’été — Poste témoin"
    assert "HÔTE-ÉTÉ-0181" not in rendered["raw_text"]
    for expected in (
        "Rapport d’été — Poste témoin",
        "Qualification synthétique · Équipe enquête",
        "Contrôle croisé terminé pour Poste témoin.",
        "Heures locales : Europe/Paris.",
        "2026-12-20 00:15:30+01:00",
        "Élévation écartée après contrôle — activité légitime.",
        "S1 · horodatage.csv · ligne 1",
        "Pièce synthétique, sans donnée client.",
        "Relecture prévue le 2026-12-23.",
    ):
        assert expected in rendered["text"], f"{output_format}: missing {expected!r}"
    for heading in ("Synthèse approuvée", "Chronologie vérifiée", "Limites et suites"):
        assert rendered["text"].count(heading) == 1
    if output_format != "pdf":
        assert rendered["headings"] == [
            "Synthèse approuvée",
            "Chronologie vérifiée",
            "Limites et suites",
        ]
        assert rendered["table_count"] == 1
        assert rendered["rows"] == [
            ["Réf.", "Date et heure", "Actif", "Observation", "Source et ligne"],
            [
                "O1",
                "2026-12-20 00:15:30+01:00",
                "Poste témoin",
                "Élévation écartée après contrôle — activité légitime.",
                "S1 · horodatage.csv · ligne 1",
            ],
        ]
    source = client.get(path).raise_for_status().json()
    assert source["revision"] == 2
    assert source["title"] == "Rapport d’été — HÔTE-ÉTÉ-0181"
    assert "HÔTE-ÉTÉ-0181" in source["body"]
    assert "Poste témoin" not in source["body"]
