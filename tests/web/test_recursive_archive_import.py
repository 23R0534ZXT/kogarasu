"""Real browser imports of ordinary synthetic nested archives."""

import gzip
import io
import tarfile
from pathlib import Path

import pytest
import pyzipper
from _audit import pick_import_source


def protected(name, content, password):
    buffer = io.BytesIO()
    with pyzipper.AESZipFile(buffer, "w", encryption=pyzipper.WZ_AES) as archive:
        archive.setpassword(password.encode())
        archive.writestr(name, content)
    return buffer.getvalue()


def write_tar(path, members, mode="w"):
    with tarfile.open(path, mode) as archive:
        for name, content in members.items():
            member = tarfile.TarInfo(name)
            member.size = len(content)
            archive.addfile(member, io.BytesIO(content))


def answer(page, name, password):
    page.wait_for_function(
        "(name) => document.querySelector('#ask-modal.show') && "
        "document.getElementById('ask-note').textContent.includes(name)",
        arg=name,
        timeout=30000,
    )
    prompt = page.locator('#ask-modal.show input[type="password"]')
    prompt.fill(password)
    # A second encryption prompt may replace the first before a browser poll
    # observes the hidden state. Verify the answer actually reached the worker.
    with page.expect_response("**/password") as submitted:
        prompt.press("Enter")
    assert submitted.value.ok


def finish_without_another_password(page):
    page.wait_for_function(
        "document.querySelector('#ask-modal.show') || "
        "(!document.querySelector('#import-progress-modal.show') && "
        "document.getElementById('status').textContent.includes('imported'))",
        timeout=60000,
    )
    assert not page.locator("#ask-modal.show").count(), page.inner_text("#ask-note")
    assert "imported" in page.inner_text("#status")


def test_folder_uploads_preserve_paths_with_bounded_parallel_requests(empty_page, tmp_path):
    folder = tmp_path / "capture"
    sub = folder / "sub"
    sub.mkdir(parents=True)
    for i in range(300):
        (sub / f"sample-{i:02}.csv").write_text(f"Asset,Count\nTraining,{i}\n")
    page = empty_page
    in_flight = set()
    peak = batches = 0

    def starting(request):
        nonlocal peak, batches
        if request.url.endswith("/upload-folder-batch"):
            batches += 1
        if request.url.endswith(("/upload-folder", "/upload-folder-batch")):
            in_flight.add(request)
            peak = max(peak, len(in_flight))

    def finished(request):
        in_flight.discard(request)

    page.on("request", starting)
    page.on("requestfinished", finished)
    page.on("requestfailed", finished)
    pick_import_source(page, "import-folder")
    page.set_input_files("#folder-input", str(folder))
    page.wait_for_function("document.getElementById('preview-note').textContent.includes('ready')")
    assert batches == 3
    assert 1 <= peak <= 4, peak
    staged = Path(page.evaluate("previewState.items[0].payload.path"))
    assert {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*.csv")} == {
        p.relative_to(staged).as_posix(): p.read_bytes() for p in staged.rglob("*.csv")
    }


def test_folder_nested_archives_ask_only_for_distinct_passwords(empty_page, tmp_path):
    folder = tmp_path / "capture"
    sub = folder / "nested"
    sub.mkdir(parents=True)

    def csv(value):
        return f"Asset,State\n{value},Reviewed\n".encode()

    (sub / "01-first.zip").write_bytes(protected("first.csv", csv("First"), "demo-one"))
    write_tar(
        sub / "02-wrapper.tar",
        {"inside/inner.zip": protected("inner.csv", csv("Inner"), "demo-one")},
    )
    (sub / "03-other.zip").write_bytes(protected("other.csv", csv("Other"), "demo-two"))
    (sub / "04-shared.zip").write_bytes(protected("shared.csv", csv("Shared"), "demo-one"))
    page = empty_page
    pick_import_source(page, "import-folder")
    page.set_input_files("#folder-input", str(folder))
    page.wait_for_function("document.getElementById('preview-note').textContent.includes('ready')")
    assert "archive" in page.inner_text("#preview-body").lower()
    page.select_option("#import-layout", "files")
    page.click("#preview-import")
    answer(page, "01-first.zip", "demo-one")
    answer(page, "03-other.zip", "demo-two")
    finish_without_another_password(page)
    page.locator("#tree-expand").click()
    page.wait_for_function("document.querySelectorAll('#tree .node.child').length === 4")


def test_direct_catscale_tar_gz_recursively_unlocks_nested_zip(empty_page, tmp_path):
    source = tmp_path / "catscale_TRAINING-20260729-1644.tar.gz"
    write_tar(
        source,
        {
            "catscale_out/Logs/first.zip": protected(
                "auth.log", b"Nov  1 10:00:01 training app[10]: sample one\n", "demo"
            ),
            "catscale_out/Logs/second.zip": protected(
                "auth.log", b"Nov  1 10:00:02 training app[11]: sample two\n", "demo"
            ),
        },
        mode="w:gz",
    )
    page = empty_page
    pick_import_source(page, "import-file")
    page.set_input_files("#preview-input", str(source))
    page.wait_for_selector("#preview-body .preview-card")
    assert "CatScale" in page.inner_text("#preview-body")
    page.click("#preview-import")
    answer(page, "first.zip", "demo")
    finish_without_another_password(page)
    page.wait_for_selector("#body tr[data-row]")
    assert "sample one" in page.inner_text("#body") and "sample two" in page.inner_text("#body")


def test_multiple_uploaded_archives_share_password_in_per_file_layout(empty_page, tmp_path):
    one, two = tmp_path / "a.zip", tmp_path / "b.zip"
    one.write_bytes(protected("a.csv", b"Asset,State\nA,Reviewed\n", "demo"))
    two.write_bytes(protected("b.csv", b"Asset,State\nB,Reviewed\n", "demo"))
    page = empty_page
    pick_import_source(page, "import-file")
    page.set_input_files("#preview-input", [str(one), str(two)])
    page.wait_for_function("document.querySelectorAll('#preview-body .preview-card').length === 2")
    page.select_option("#import-layout", "files")
    page.click("#preview-import")
    answer(page, "a.zip", "demo")
    finish_without_another_password(page)
    page.wait_for_function("document.querySelectorAll('#tree .node.child').length === 2")


def test_cat_scale_unlocks_zip_disguised_as_tar_and_retries(empty_page, tmp_path):
    source = tmp_path / "catscale_TRAINING-20260729-1644.tar.gz"
    write_tar(
        source,
        {
            "catscale_out/Logs/nested/first.tar.gz": protected(
                "auth.log", b"Nov  1 10:00:01 training app[10]: fixture one\n", "demo"
            ),
            "catscale_out/Logs/second": protected(
                "auth.log", b"Nov  1 10:00:02 training app[11]: fixture two\n", "demo"
            ),
        },
        mode="w:gz",
    )
    page = empty_page
    pick_import_source(page, "import-file")
    page.set_input_files("#preview-input", str(source))
    page.wait_for_selector("#preview-body .preview-card")
    assert "TAR archive" in page.inner_text("#preview-body")
    page.click("#preview-import")
    answer(page, "first.tar.gz", "incorrect")
    page.wait_for_function(
        "document.getElementById('ask-note').textContent.includes('Incorrect password')"
    )
    answer(page, "first.tar.gz", "demo")
    finish_without_another_password(page)
    page.wait_for_selector("#body tr[data-row]")
    assert "fixture one" in page.inner_text("#body") and "fixture two" in page.inner_text("#body")


def test_import_history_exposes_nested_archive_dispositions(empty_page, tmp_path):
    source = tmp_path / "catscale_TRAINING-20260729-1644.tar.gz"
    with tarfile.open(source, "w:gz") as archive:
        directory = tarfile.TarInfo("catscale_out/Logs/subdirectory")
        directory.type = tarfile.DIRTYPE
        archive.addfile(directory)
        for name, content in (
            ("report_2026-07-29T05:18:13Z.txt", b"Nov  1 10:00:01 training app[10]: example\n"),
            ("unread.tar.gz", b"broken archive"),
        ):
            member = tarfile.TarInfo("catscale_out/Logs/subdirectory/" + name)
            member.size = len(content)
            archive.addfile(member, io.BytesIO(content))
    page = empty_page
    pick_import_source(page, "import-file")
    page.set_input_files("#preview-input", str(source))
    page.wait_for_selector("#preview-body .preview-card")
    page.click("#preview-import")
    page.wait_for_selector("#body tr[data-row]", timeout=30000)
    page.click('[data-tab="imports"]')
    page.wait_for_selector("#imports-rows tr[data-import]")
    page.click("#imports-rows tr[data-import]")
    page.click("#imports-members")
    page.wait_for_selector("#import-members-rows tr")
    assert "directory" in page.inner_text("#import-members-rows")
    assert "report_2026-07-29T05:18:13Z.txt" in page.inner_text("#import-members-rows")
    page.select_option("#import-members-filter", "unread")
    page.wait_for_function(
        "document.getElementById('import-members-summary').textContent.includes('1 matching member')"
    )
    assert "unread.tar.gz" in page.inner_text("#import-members-rows")
    assert "report_2026" not in page.inner_text("#import-members-rows")


def test_encrypted_zip_named_like_catscale_tar_uses_signature(empty_page, tmp_path):
    source = tmp_path / "catscale_TRAINING-20260729-1644.tar.gz"
    source.write_bytes(
        protected("capture/nested/inventory.csv", b"Asset,Count\nTraining,42\n", "demo")
    )
    page = empty_page
    pick_import_source(page, "import-file")
    page.set_input_files("#preview-input", str(source))
    page.wait_for_selector("#preview-body .preview-card")
    assert "ZIP archive" in page.inner_text("#preview-body")
    page.click("#preview-import")
    answer(page, source.name, "demo")
    finish_without_another_password(page)
    page.wait_for_selector("#body tr[data-row]")
    assert "Training" in page.inner_text("#body")


@pytest.mark.parametrize("entrypoint", ["import-file", "import-folder"])
def test_same_nested_encrypted_tree_imports_from_file_or_folder(empty_page, tmp_path, entrypoint):
    def csv(value):
        return f"Asset,State\n{value},Reviewed\n".encode()

    inner = protected("deep/record-a.csv", csv("A"), "second-password")
    outer = protected("nested/renamed.payload", inner, "first-password")
    folder = tmp_path / "capture"
    sub = folder / "subfolder"
    sub.mkdir(parents=True)
    # A compressed stream containing a protected ZIP, with another protected ZIP inside.
    (sub / "01-wrapper.blob").write_bytes(gzip.compress(outer))
    write_tar(
        sub / "02-second.tar",
        {"further/record.zip": protected("record-b.csv", csv("B"), "first-password")},
    )
    (sub / "03-record.csv").write_bytes(csv("C"))
    source = tmp_path / "capture.tar.gz"
    write_tar(
        source,
        {
            p.relative_to(folder).as_posix(): p.read_bytes()
            for p in folder.rglob("*")
            if p.is_file()
        },
        mode="w:gz",
    )
    page = empty_page
    pick_import_source(page, entrypoint)
    page.set_input_files(
        "#preview-input" if entrypoint == "import-file" else "#folder-input",
        str(source if entrypoint == "import-file" else folder),
    )
    page.wait_for_function(
        "document.getElementById('preview-note').textContent.includes('ready')", timeout=30000
    )
    page.select_option("#import-layout", "files")
    page.click("#preview-import")
    answer(page, "01-wrapper.blob", "first-password")
    answer(page, "renamed.payload", "second-password")
    finish_without_another_password(page)
    page.locator("#tree-expand").click()
    page.wait_for_function("document.querySelectorAll('#tree .node.child').length === 3")
