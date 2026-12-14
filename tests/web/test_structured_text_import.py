from fastapi.testclient import TestClient

from fireblade.core.investigations import InvestigationLibrary
from fireblade.web.server import create_app


def test_text_upload_preview_and_import_report_the_same_fields(tmp_path):
    from fireblade.web.service import Library

    root = tmp_path / "cases"
    store = InvestigationLibrary(root)
    case = store.create("Structured text", "", "linux")["id"]
    source = tmp_path / "accounts.txt"
    source.write_bytes("Host\tAccount\nPC01\tRenée\nPC02\tBob\n".encode("utf-16-le"))
    with TestClient(create_app(root)) as client:
        preview = client.post(f"/api/cases/{case}/preview", json={"source": str(source)}).json()
        assert preview["kind"] == "table"
        assert "Account" in [column["name"] for column in preview["columns"]]
        assert preview["encoding"] == "utf-16-le"
    service = Library(root)
    try:
        service.import_source(case, source, organization="files")
        result = service.rows(case, 0)
        columns = result["columns"]
        assert any(row[columns.index("Account")] == "Renée" for row in result["rows"])
        assert any(row[columns.index("Text")] == "PC01\tRenée" for row in result["rows"])
    finally:
        service.close()


def test_selected_text_encoding_is_used_on_the_evidence_only(tmp_path):
    from fireblade.web.service import Library

    root = tmp_path / "cases"
    case = InvestigationLibrary(root).create("Text encoding", "", "linux")["id"]
    source = tmp_path / "users.txt"
    source.write_bytes("Host;Account\nPC01;Renée\n".encode("cp1252"))
    service = Library(root)
    try:
        service.import_source(case, source, organization="files", encoding="cp1252", delimiter=";")
        result = service.rows(case, 0)
        assert any(row[result["columns"].index("Account")] == "Renée" for row in result["rows"])
    finally:
        service.close()


def test_uploading_structured_text_shows_quoted_fields_in_preview_and_analysis(empty_page):
    from _audit import pick_import_source

    page = empty_page
    pick_import_source(page, "import-file")
    page.locator("#preview-input").set_input_files(
        {
            "name": "accounts.txt",
            "mimeType": "text/plain",
            "buffer": 'Host;Account\nPC01;"Renée; admin"\nPC02;Bob\n'.encode("cp1252"),
        }
    )
    sample = page.locator("#preview-body .preview-sample")
    sample.get_by_role("columnheader", name="Account", exact=True).wait_for()
    assert sample.get_by_role("cell", name="Renée; admin", exact=True).is_visible()
    page.click("#preview-import")
    page.locator("#body").get_by_role("cell", name="Renée; admin", exact=True).first.wait_for(
        timeout=30000
    )


def test_preview_and_import_recognize_columns_in_a_delimited_log(tmp_path):
    from fireblade.web.service import Library

    root = tmp_path / "cases"
    identifier = InvestigationLibrary(root).create("Delimiters")["id"]
    source = tmp_path / "transfer.log"
    source.write_text(
        "Report generated on workstation\nFILE|Method|Status\naccount.txt|GET|200\nnotes.txt|POST|201\n"
    )
    service = Library(root)
    try:
        preview = service.preview_source(source)
        assert preview["kind"] == "table"
        assert [column["name"] for column in preview["columns"][:3]] == ["FILE", "Method", "Status"]
        assert preview["rows"][0][:3] == ["account.txt", "GET", "200"]
        service.import_source(identifier, source, organization="files")
        grid = service.rows(identifier, 0)
        status = grid["columns"].index("Status")
        assert any(row[status] == "200" for row in grid["rows"])
    finally:
        service.close()
