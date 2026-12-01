"""Browser-selected Office templates stay scoped to the local case and export."""

from io import BytesIO
from threading import Event
from zipfile import ZipFile

import pytest
from docx import Document
from fastapi.testclient import TestClient

from fireblade.core.investigations import InvestigationLibrary
from fireblade.web import export_templates
from fireblade.web.server import create_app


def document(label):
    output = BytesIO()
    doc = Document()
    doc.add_paragraph(label)
    doc.save(output)
    return output.getvalue()


def test_templates_are_case_and_export_scoped_and_excluded_from_portable_packages(tmp_path):
    root = tmp_path / "cases"
    library = InvestigationLibrary(root)
    case = library.create("Exercise")["id"]
    other = library.create("Another exercise")["id"]
    source = document("Old report data")
    with TestClient(create_app(root)) as http:
        base = f"/api/cases/{case}"
        report = base + "/export-templates/report"
        result = http.post(report, files={"file": ("model.docx", source)}).raise_for_status().json()
        token = result["token"]
        assert result["name"] == "model.docx"
        assert http.post(report, files={"file": ("broken.docx", b"invalid ZIP")}).status_code == 400
        assert export_templates.selected(library.folder(case), "report", token) == source
        for folder, kind in ((library.folder(other), "report"), (library.folder(case), "intake")):
            with pytest.raises(ValueError, match="Import the Office template again"):
                export_templates.selected(folder, kind, token)

        assert (
            http.get(base + "/incident-context.docx", params={"template_token": token}).status_code
            == 400
        )
        export = http.post(base + "/package", json={"include_sources": False}).raise_for_status()
        assert export.is_success
        download = http.get(export.json()["url"]).raise_for_status()
        with ZipFile(BytesIO(download.content)) as archive:
            assert not any(export_templates.DIRECTORY in path for path in archive.namelist())
            assert not any("report.docx" in path for path in archive.namelist())

        replacement = document("New model")
        new_token = (
            http.post(report, files={"file": ("model.docx", replacement)})
            .raise_for_status()
            .json()["token"]
        )
        with pytest.raises(ValueError, match="template changed"):
            export_templates.selected(library.folder(case), "report", token)
        assert export_templates.selected(library.folder(case), "report", new_token) == replacement


def test_bad_certificate_template_stops_erasure_before_deleting(tmp_path):
    root = tmp_path / "cases"
    library = InvestigationLibrary(root)
    case = library.create("Exercise")["id"]
    with TestClient(create_app(root)) as http:
        result = http.post(
            f"/api/cases/{case}/destroy",
            json={
                "method": "quick",
                "confirmation": "Exercise",
                "template_token": "a" * 64,
            },
        )
        assert result.status_code == 400
        assert "Import the Office template again" in result.json()["detail"]
    assert library.folder(case).is_dir()


def test_template_upload_and_case_erasure_share_the_case_lock(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    from fireblade.core import case_destruction
    from fireblade.web.service import Library

    library = Library(tmp_path / "cases")
    case = library.create_case("Template race", "", "windows")["id"]
    folder = library.library.folder(case)
    upload_started, allow_upload, erasure_started = Event(), Event(), Event()
    store = export_templates.store
    destroy = case_destruction.destroy_case

    def held_upload(*args):
        upload_started.set()
        assert allow_upload.wait(10)
        return store(*args)

    def observe_erasure(*args, **kwargs):
        erasure_started.set()
        return destroy(*args, **kwargs)

    monkeypatch.setattr(export_templates, "store", held_upload)
    monkeypatch.setattr(case_destruction, "destroy_case", observe_erasure)
    with ThreadPoolExecutor(max_workers=2) as pool:
        upload = pool.submit(
            library.store_export_template,
            case,
            "report",
            "model.docx",
            BytesIO(document("Old report")),
        )
        try:
            assert upload_started.wait(10)
            erasure = pool.submit(library.destroy, case, "quick", confirmation="Template race")
            assert not erasure_started.wait(0.25)
        finally:
            allow_upload.set()
        upload.result(timeout=10)
        assert erasure.result(timeout=10)["status"] == "complete"
    library.close()
    assert not folder.exists()


def test_macro_enabled_office_package_does_not_replace_the_local_selection(tmp_path):
    stream = BytesIO()
    source = document("Use this layout")
    old = export_templates.store(tmp_path, "intake", "model.docx", BytesIO(source))
    with ZipFile(BytesIO(source)) as template, ZipFile(stream, "w") as modified:
        for record in template.namelist():
            modified.writestr(record, template.read(record))
        modified.writestr("word/vbaProject.bin", "synthetic field")
    stream.seek(0)
    with pytest.raises(ValueError, match="macro-free"):
        export_templates.store(tmp_path, "intake", "model.docx", stream)
    assert export_templates.selected(tmp_path, "intake", old["token"]) == source


@pytest.mark.parametrize("kind", ["report", "tracking"])
def test_office_named_zip_without_a_readable_document_is_rejected(tmp_path, kind):
    extension, document = export_templates.FORMATS[kind]
    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        archive.writestr("[Content_Types].xml", "<x/>")
        archive.writestr(document, "<x/>")
    stream.seek(0)
    with pytest.raises(ValueError, match="readable, macro-free"):
        export_templates.store(tmp_path, kind, "model." + extension, stream)
