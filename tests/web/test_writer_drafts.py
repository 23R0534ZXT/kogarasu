"""A reviewed case snapshot can be taken into Writer and returned as a separate draft."""

import shutil
from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile

import pytest
from fastapi.testclient import TestClient
from lxml import html

from fireblade.core import case_workspace as ws
from fireblade.core.investigations import InvestigationLibrary
from fireblade.web.server import create_app

MIME = "application/vnd.oasis.opendocument.text"
NS = {
    name: f"urn:oasis:names:tc:opendocument:xmlns:{alias}:1.0"
    for name, alias in (
        ("office", "office"),
        ("text", "text"),
        ("table", "table"),
        ("style", "style"),
        ("fo", "xsl-fo-compatible"),
    )
}
NS["xlink"] = "http://www.w3.org/1999/xlink"
PREFIXES = " ".join(f'xmlns:{key}="{value}"' for key, value in NS.items())


def odt(text="<text:p>Editable paragraph</text:p>", *, styles="", extra=(), mime=MIME, preamble=""):
    data = BytesIO()
    document = (
        f"{preamble}<office:document-content {PREFIXES}>"
        f"<office:automatic-styles>{styles}</office:automatic-styles>"
        f"<office:body><office:text>{text}</office:text></office:body></office:document-content>"
    )
    with ZipFile(data, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr("mimetype", mime)
        archive.writestr("content.xml", document)
        for name, value in extra:
            archive.writestr(name, value)
    return data.getvalue()


def upload(client, path, body, revision=1, **fields):
    return client.post(
        path + "/writer-import",
        data={"revision": revision, **fields},
        files={"file": ("revised.odt", body, MIME)},
    )


def case_and_draft(client, name="Response review"):
    case = client.post("/api/cases", json={"name": name}).raise_for_status().json()["id"]
    root = f"/api/cases/{case}/report-drafts"
    data = client.post(root, json={"title": "Original report"}).raise_for_status().json()
    return root, root + "/" + data["id"], data


def test_create_uses_reviewed_snapshot_and_consumes_token_only_on_success(tmp_path, monkeypatch):
    from fireblade.web import report_drafts

    library = InvestigationLibrary(tmp_path)
    case = library.create("Reviewed snapshot")["id"]
    other = library.create("Other case")["id"]
    base = f"/api/cases/{case}"
    with TestClient(create_app(tmp_path)) as client:
        ws.add_action(library.folder(case), "Evidence action at preview", owner="client")
        options = dict(title="Titre examiné", language="fr", preview=True)
        snapshot = client.post(base + "/client-report", json=options).raise_for_status().json()
        token = {"preview_token": snapshot["preview_token"]}
        assert client.post(f"/api/cases/{other}/report-drafts", json=token).status_code >= 400
        ws.add_action(library.folder(case), "Later action outside snapshot", owner="client")
        with monkeypatch.context() as changes:

            def interrupted(*args, **kwargs):
                raise OSError("Write interrupted")

            changes.setattr(report_drafts, "write_json", interrupted)
            assert client.post(base + "/report-drafts", json=token).status_code == 400
        made = client.post(
            base + "/report-drafts", json={**token, "title": "Overridden?", "language": "en"}
        )
        assert made.status_code == 201
        info = made.json()
        assert (
            info["language"] == "fr" and info["title"] == options["title"] and info["actions"] == 1
        )
        assert (
            "Evidence action at preview" in info["body"]
            and "Later action outside snapshot" not in info["body"]
        )
        assert client.post(base + "/report-drafts", json=token).status_code >= 400
        assert len(client.get(base + "/report-drafts").json()["drafts"]) == 1
        assert (
            client.post(base + "/report-drafts", json={}).raise_for_status().json()["actions"] == 2
        )


def test_writer_copy_imports_text_lists_and_tables_without_changing_original(tmp_path, monkeypatch):
    import subprocess

    monkeypatch.setattr(
        subprocess, "run", lambda *a, **k: pytest.fail("Import ran an external process")
    )
    styles = (
        '<style:style style:name="T1" style:family="text"><style:text-properties fo:font-weight="bold"/></style:style>'
        '<text:list-style style:name="L1"><text:list-level-style-number text:level="1" style:num-format="1"/></text:list-style>'
    )
    content = (
        '<text:h text:outline-level="2">Imported observations</text:h>'
        '<text:p>Case <text:span text:style-name="T1">review</text:span><text:line-break/>Next line</text:p>'
        '<text:list text:style-name="L1"><text:list-item text:start-value="4"><text:p>One item</text:p>'
        "<text:list><text:list-item><text:p>Nested note</text:p></text:list-item></text:list></text:list-item></text:list>"
        "<table:table><table:table-header-rows><table:table-row><table:table-cell><text:p>Source</text:p></table:table-cell></table:table-row></table:table-header-rows>"
        '<table:table-row><table:table-cell table:number-columns-repeated="2"><text:p>Source row 6</text:p></table:table-cell></table:table-row></table:table>'
    )
    with TestClient(create_app(tmp_path)) as client:
        root, path, src = case_and_draft(client)
        other, _, _ = case_and_draft(client, "Other case")
        body = odt(content, styles=styles)
        assert upload(client, other + "/" + src["id"], body).status_code == 404
        assert upload(client, path, body, revision=2).status_code == 409
        result = upload(client, path, body, title="Writer revision")
        assert result.status_code == 201, result.text
        copy = result.json()
        assert (
            copy["id"] != src["id"] and copy["title"] == "Writer revision" and copy["revision"] == 1
        )
        assert all(
            copy[key] == src[key]
            for key in ("findings", "analyses", "actions", "indicators", "language")
        )
        tree = html.document_fromstring(copy["html"]).find("body")
        assert tree.findtext("h2") == "Imported observations" and tree.find("p/br") is not None
        assert tree.find("p/strong") is not None or "font-weight: bold" in copy["body"]
        assert tree.find("ol").get("start") == "4" and tree.xpath(".//ol/li/*/li")
        assert (
            tree.xpath("string(.//table//th)") == "Source" and len(tree.xpath(".//table//td")) == 2
        )
        assert client.get(path).json() == src and client.get(root + "/" + copy["id"]).json() == copy


@pytest.mark.parametrize(
    "bad",
    [
        odt(mime="application/vnd.oasis.opendocument.spreadsheet"),
        odt(extra=(("../outside.txt", "plain"),)),
        odt(extra=(("Basic/Standard/Module1.xml", "plain"),)),
        odt('<text:p><text:a xlink:href="file:///unavailable-reference">file</text:a></text:p>'),
        odt("<text:p>text</text:p>", preamble='<!DOCTYPE root [<!ENTITY note "plain">]>'),
        odt('<text:p><text:s text:c="1000000000"/></text:p>'),
        odt("<text:section>" * 75 + "<text:p>nested</text:p>" + "</text:section>" * 75),
        odt(
            '<text:p/><table:table><table:table-row table:number-rows-repeated="400000"/></table:table>'
        ),
        odt(
            "<text:p><office:annotation><text:p>unreviewed comment</text:p></office:annotation></text:p>"
        ),
        b"Not a document package",
    ],
)
def test_unsupported_uploads_leave_no_partial_drafts(tmp_path, bad):
    with TestClient(create_app(tmp_path)) as client:
        root, path, src = case_and_draft(client)
        result = upload(client, path, bad)
        assert result.status_code == 400, result.text
        assert len(client.get(root).json()["drafts"]) == 1 and client.get(path).json() == src


@pytest.mark.skipif(
    not (shutil.which("soffice") or shutil.which("libreoffice")), reason="Writer not installed"
)
def test_real_writer_export_and_semantic_round_trip(tmp_path):
    with TestClient(create_app(tmp_path)) as client:
        root, path, src = case_and_draft(client)
        source = '<h2>Assessment</h2><p><strong>Documented</strong> observation <a href="https://example.invalid/evidence">Evidence record</a></p><ol start="4"><li>First<ul><li>Nested note</li></ul></li><li>Second</li></ol><table><thead><tr><th>Reference</th></tr></thead><tbody><tr><td>Evidence row 15</td></tr></tbody></table>'
        saved = (
            client.put(path, json={"title": "Report", "revision": src["revision"], "body": source})
            .raise_for_status()
            .json()
        )
        receipt = client.post(
            path + "/export", json={"revision": saved["revision"], "format": "odt"}
        )
        assert receipt.status_code == 200, receipt.text
        response = client.get(receipt.json()["url"]).raise_for_status()
        assert response.headers["content-type"].startswith(MIME)
        with ZipFile(BytesIO(response.content)) as archive:
            assert archive.read(
                "mimetype"
            ) == MIME.encode() and b"office:document-content" in archive.read("content.xml")
        # Re-save our own generated file in real Writer before posting it back.
        import subprocess

        original = tmp_path / "handoff.odt"
        original.write_bytes(response.content)
        changed = tmp_path / "writer-save"
        changed.mkdir()
        subprocess.run(
            [
                shutil.which("soffice") or shutil.which("libreoffice"),
                "-env:UserInstallation=" + (tmp_path / "writer-profile").as_uri(),
                "--headless",
                "--convert-to",
                "odt:writer8",
                "--outdir",
                str(changed),
                str(original),
            ],
            check=True,
            capture_output=True,
            timeout=60,
        )
        imported = upload(
            client, path, (changed / original.name).read_bytes(), revision=saved["revision"]
        )
        assert imported.status_code == 201, imported.text
        copy = imported.json()
        assert copy["title"] != saved["title"]
        body = html.document_fromstring(copy["html"]).find("body")
        assert body.xpath("string(.//a/@href)") == "https://example.invalid/evidence"
        assert body.findtext("h2") == "Assessment" and body.find("ol") is not None
        assert body.find("ol").get("start") == "4" and len(body.findall("ol/li")) == 2
        assert body.xpath("string(.//ol/li/ul/li)").strip() == "Nested note"
        assert body.xpath("string(.//table//td)") == "Evidence row 15"
        assert client.get(path).json() == saved


def test_scope_is_immutable_across_save_writer_import_restart_and_legacy_load(tmp_path):
    import json
    import time

    from fireblade.core.layout import write_json

    library = InvestigationLibrary(tmp_path)
    case = library.create("Scoped report")["id"]
    app = create_app(tmp_path)
    counts = dict.fromkeys(
        (
            "confirmed",
            "open_excluded",
            "false_positive_excluded",
            "unsourced_excluded",
            "duplicate_excluded",
            "detector_only_excluded",
            "observations_omitted",
            "actions_included",
            "actions_excluded",
            "recommendations",
            "indicators_included",
            "indicators_excluded",
            "hypotheses_included",
            "hypotheses_excluded",
            "inventory_count",
            "analyses",
            "archives",
        ),
        0,
    )
    reasons = {
        name: "Reviewed case scope"
        for name in (
            "observations",
            "detectors",
            "hypotheses",
            "actions",
            "indicators",
            "inventory",
            "impact",
        )
    }
    scope = {
        **counts,
        "confirmed": 2,
        "detector_summary_included": False,
        "detector_groups": None,
        "detector_hits": None,
        "rationale": reasons,
    }
    document = {
        "html": '<html lang="en"><body><p>Reviewed body</p></body></html>',
        "title": "Saved scope",
        "actions": 0,
        "analyses": 0,
        "findings": 2,
        "indicators": 0,
        "scope": scope,
    }
    token = "b" * 32
    app.state.library._client_previews[token] = (case, time.monotonic() + 900, document)
    root = f"/api/cases/{case}/report-drafts"
    with TestClient(app) as client:
        draft = (
            client.post(root, json={"preview_token": token, "scope": {}}).raise_for_status().json()
        )
        assert draft["scope"] == scope
        source = root + "/" + draft["id"]
        saved = (
            client.put(
                source,
                json={
                    "revision": 1,
                    "title": "Written revision",
                    "body": "<p>New wording</p>",
                    "scope": {"confirmed": 800},
                },
            )
            .raise_for_status()
            .json()
        )
        assert saved["scope"] == scope
        copied = upload(client, source, odt(), revision=2).raise_for_status().json()
        assert copied["scope"] == scope and "scope" not in client.get(root).json()["drafts"][0]
    path = library.folder(case) / "report-drafts" / (draft["id"] + ".json")
    stored = json.loads(path.read_text())
    with TestClient(create_app(tmp_path)) as client:
        assert client.get(root + "/" + copied["id"]).json()["scope"] == scope
        del stored["scope"]
        write_json(path, stored)
        assert "scope" not in client.get(source).raise_for_status().json()
        for malformed in (
            {**scope, "unrecognized": 1},
            {**scope, "confirmed": True},
            {**scope, "rationale": {"unknown": "large"}},
        ):
            write_json(path, {**stored, "scope": malformed})
            assert client.get(source).status_code == 400


@pytest.mark.parametrize("limiter", ["MAX_NODES", "MAX_DEPTH"])
def test_xml_complexity_is_checked_before_reading_the_rest(tmp_path, monkeypatch, limiter):
    from fireblade.web import writer_import

    monkeypatch.setattr(writer_import, limiter, 6)
    early = "<text:section>" * 7 + "<text:p>bounded review</text:p>" + "</text:section>" * 7
    body = odt(early + "<text:p>" + "case notes " * 7500 + "</text:p><text:unknown")
    with TestClient(create_app(tmp_path)) as client:
        _, path, _ = case_and_draft(client)
        result = upload(client, path, body)
        assert result.status_code == 400 and "complexity" in result.json()["detail"]


@pytest.mark.parametrize("fmt", ["html", "docx", "odt"])
def test_masking_removes_authored_and_template_brand_from_output_metadata(tmp_path, fmt):
    from docx import Document

    if fmt == "odt" and not (shutil.which("soffice") or shutil.which("libreoffice")):
        pytest.skip("Writer not installed")
    with TestClient(create_app(tmp_path)) as client:
        draft_root, path, original = case_and_draft(client)
        case_url = draft_root.removesuffix("/report-drafts")
        template = Document()
        template.styles["Normal"].font.name = "Meridian Template"
        template.add_heading("Summary", level=1).runs[0].font.name = "Meridian Typeset"
        template.add_paragraph("Layout example")
        stream = BytesIO()
        template.save(stream)
        token = (
            client.post(
                case_url + "/export-templates/report",
                files={"file": ("Meridian model.docx", stream.getvalue())},
            )
            .raise_for_status()
            .json()["token"]
        )
        body = '<h2>Summary</h2><p style="font-family: Meridian Sans; color: #445566">Meridian observation.</p><p style="color: Meridian">Second paragraph</p>'
        saved = (
            client.put(path, json={"revision": 1, "title": "Meridian review", "body": body})
            .raise_for_status()
            .json()
        )
        options = {
            "revision": saved["revision"],
            "redactions": [{"value": "Meridian", "replacement": "Organisation A"}],
            "template_token": token,
            "format": fmt,
        }
        preview = (
            client.post(path + "/export", json={**options, "preview": True})
            .raise_for_status()
            .json()
        )
        assert "Meridian" not in preview["html"] and "meridian" not in preview["html"]
        assert "#445566" in preview["html"] and "Organisation A observation." in preview["html"]
        for endpoint, payload in (
            (path + "/export", options),
            (case_url + "/client-report", {**options, "title": "Meridian review"}),
        ):
            receipt = client.post(endpoint, json=payload).raise_for_status().json()
            exported = client.get(receipt["url"]).raise_for_status().content
            if fmt != "html":
                with ZipFile(BytesIO(exported)) as archive:
                    exported = b"\n".join(
                        archive.read(k)
                        for k in archive.namelist()
                        if k.endswith((".xml", ".rels", ".rdf"))
                    )
            assert b"meridian" not in exported.lower()
            assert b"Organisation A" in exported
        assert client.get(path).json() == saved


def test_source_revision_is_checked_again_after_reading_the_odt(tmp_path, monkeypatch):
    from fireblade.web import writer_import

    base = create_app(tmp_path)
    with TestClient(base) as client:
        root, path, original = case_and_draft(client)
        render = writer_import.editable_body

        def changed(stream, *, allow_link):
            edited = client.put(
                path,
                json={
                    "revision": original["revision"],
                    "title": "Saved in a different window",
                    "body": "<p>Newer analysis</p>",
                },
            )
            assert edited.status_code == 200
            return render(stream, allow_link=allow_link)

        monkeypatch.setattr(writer_import, "editable_body", changed)
        result = upload(client, path, odt())
        assert result.status_code == 409
        assert len(client.get(root).json()["drafts"]) == 1
        assert client.get(path).json()["title"] == "Saved in a different window"


def test_upload_and_package_limits_reject_without_creating_a_draft(tmp_path, monkeypatch):
    from fireblade.web import writer_import

    with TestClient(create_app(tmp_path)) as client:
        root, path, _ = case_and_draft(client)
        valid = odt()
        for field, limit in [("MAX_UPLOAD", 120), ("MAX_MEMBERS", 1), ("MAX_EXPANDED", 80)]:
            with monkeypatch.context() as tiny:
                tiny.setattr(writer_import, field, limit)
                assert upload(client, path, valid).status_code == 400
        with monkeypatch.context() as tiny:
            tiny.setattr(writer_import, "MAX_UPLOAD", 120)
            result = upload(client, path, b"case sample " * 6500)
            assert result.status_code == 400 and "16 MiB" in result.json()["detail"]
        assert len(client.get(root).json()["drafts"]) == 1


@pytest.mark.parametrize("authored", [False, True])
def test_generic_word_table_uses_the_authored_header_widths(authored):
    from docx import Document

    from fireblade.web.client_documents import word

    body = (
        "<table><thead><tr>"
        + "".join(
            f'<th style="width: {width}%">Column {i}</th>'
            for i, width in enumerate((7, 21, 15, 37, 20))
        )
        + "</tr></thead><tbody><tr>"
        + "<td>Note</td>" * 5
        + "</tr></tbody></table>"
    )
    layout = ' data-report-draft="true"' if authored else ""
    data = word("<html" + layout + "><body>" + body + "</body></html>", "Layout")
    grid = Document(BytesIO(data)).tables[0]
    widths = [column.width.twips for column in grid.columns]
    assert [round(width * 100 / sum(widths)) for width in widths] == [7, 21, 15, 37, 20]
    assert [cell.width.twips for cell in grid.rows[-1].cells] == widths
    assert grid.autofit is False
