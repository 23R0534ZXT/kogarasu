"""End-to-end external archive formats, profile and private identity prompts."""

import io
import os
import subprocess
import tarfile
from pathlib import Path

import pytest
from _audit import pick_import_source

from fireblade.core import external_archives

PASSWORD = "qualification-only"
FIXTURES = Path(__file__).parents[1] / "fixtures" / "rar"


def require(kind):
    if os.name != "posix" or not external_archives.available(kind):
        pytest.skip(f"{kind} Host decoder unavailable")


def answer(page, name, password):
    page.wait_for_function(
        "name => document.querySelector('#ask-modal.show') && document.getElementById('ask-note').textContent.includes(name)",
        arg=name,
        timeout=30000,
    )
    prompt = page.locator('#ask-modal.show input[type="password"]')
    prompt.fill(password)
    with page.expect_response("**/password") as response:
        prompt.press("Enter")
    assert response.value.ok


def finish(page):
    page.wait_for_function(
        "!document.querySelector('#import-progress-modal.show') && document.getElementById('status').textContent.includes('imported') && document.querySelector('#body tr[data-row]')",
        timeout=90000,
    )
    assert not page.locator("#ask-modal.show").count()


def tar(path, members):
    with tarfile.open(path, "w:gz") as archive:
        for name, content in members.items():
            item = tarfile.TarInfo(name)
            item.size = len(content)
            archive.addfile(item, io.BytesIO(content))


@pytest.mark.parametrize("entrypoint", ["import-file", "import-folder"])
def test_mixed_7z_rar_gpg_nested_file_and_folder(empty_page, tmp_path, entrypoint):
    require("7zip")
    require("openpgp")
    folder = tmp_path / "capture"
    nested = folder / "nested"
    nested.mkdir(parents=True)
    csv = tmp_path / "first.csv"
    csv.write_text("Asset,Count\n7zip fixture,42\n")
    inner = tmp_path / "nested.7z"
    subprocess.run(
        [
            external_archives.tool("7zz"),
            "a",
            "-t7z",
            "-p" + PASSWORD,
            "-mhe=on",
            str(inner),
            csv.name,
        ],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )
    (nested / "01-wrapper.tar.gz").write_bytes(inner.read_bytes())
    (nested / "02-rar.rar").write_bytes((FIXTURES / "rar5-hpsw.rar").read_bytes())
    home = tmp_path / "gpg"
    home.mkdir(mode=0o700)
    gpg = [
        external_archives.tool("gpg"),
        "--homedir",
        str(home),
        "--batch",
        "--yes",
        "--pinentry-mode",
        "loopback",
        "--passphrase-fd",
        "0",
        "--symmetric",
        "--cipher-algo",
        "AES256",
    ]
    csv.write_text("Asset,Count\nGPG fixture,13\n")
    subprocess.run(
        gpg + ["-o", str(nested / "03-gpg.csv.gpg"), str(csv)],
        input=PASSWORD.encode() + b"\n",
        check=True,
        capture_output=True,
    )
    source = tmp_path / "mixed.tar.gz"
    tar(
        source,
        {
            p.relative_to(folder).as_posix(): p.read_bytes()
            for p in folder.rglob("*")
            if p.is_file()
        },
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
    page.click("#preview-import")
    answer(page, "01-wrapper.tar.gz", PASSWORD)
    answer(page, "02-rar.rar", "password")
    finish(page)
    assert "imported" in page.inner_text("#status")
    assert page.locator("#import-layout").input_value() == "artifacts"
    page.select_option("#import-layout", "files")
    page.wait_for_function(
        "state.openCase?.layout === 'files' && !document.getElementById('import-layout').disabled",
        timeout=30000,
    )
    # Source folders can keep nested archive branches collapsed on entry.
    page.locator("#tree-expand").click()
    assert page.locator("#tree .node.child").count() >= 3


def test_browser_openssl_profile_and_age_private_identity(empty_page, tmp_path):
    require("openssl")
    require("age")
    source = tmp_path / "plain.csv"
    source.write_text("Asset,Count\nOpenSSL fixture,42\n")
    encrypted = tmp_path / "table.csv.enc"
    subprocess.run(
        [
            external_archives.tool("openssl"),
            "enc",
            "-aes-128-cbc",
            "-md",
            "md5",
            "-salt",
            "-pass",
            "stdin",
            "-in",
            str(source),
            "-out",
            str(encrypted),
        ],
        input=PASSWORD.encode() + b"\n",
        check=True,
        capture_output=True,
    )
    page = empty_page
    pick_import_source(page, "import-file")
    page.set_input_files("#preview-input", str(encrypted))
    page.wait_for_selector("#preview-body .preview-card")
    page.click("#preview-import")
    page.wait_for_selector("#ask-profile-row:visible")
    page.select_option("#ask-profile", "aes128-md5")
    answer(page, "table.csv.enc", PASSWORD)
    finish(page)
    assert "OpenSSL fixture" in page.inner_text("#body")
    key = tmp_path / "identity.txt"
    keygen = external_archives.tool("age-keygen")
    subprocess.run([keygen, "-o", str(key)], check=True, capture_output=True)
    recipient = subprocess.check_output([keygen, "-y", str(key)]).decode().strip()
    encrypted = tmp_path / "table.csv.age"
    encrypted.write_bytes(
        subprocess.check_output(
            [external_archives.tool("age"), "-e", "-r", recipient],
            input=b"Asset,Count\nAge fixture,29\n",
        )
    )
    pick_import_source(page, "import-file")
    page.set_input_files("#preview-input", str(encrypted))
    page.wait_for_selector("#preview-body .preview-card")
    page.click("#preview-import")
    page.wait_for_selector("#ask-identity-row:visible")
    page.set_input_files("#ask-identity", str(key))
    answer(page, "table.csv.age", "")
    finish(page)
    assert page.locator("#tree .node.child").count() >= 2


def test_skip_protected_archive_keeps_other_files_and_no_repeated_prompt(empty_page, tmp_path):
    require("rar")
    source = tmp_path / "capture.tar.gz"
    tar(
        source,
        {
            "nested/locked.rar": (FIXTURES / "rar5-psw.rar").read_bytes(),
            "plain.csv": b"Asset,Count\nPlain fixture,7\n",
        },
    )
    page = empty_page
    pick_import_source(page, "import-file")
    page.set_input_files("#preview-input", str(source))
    page.wait_for_selector("#preview-body .preview-card")
    page.click("#preview-import")
    page.wait_for_selector("#ask-skip:visible")
    with page.expect_response("**/password") as submitted:
        page.click("#ask-skip")
    assert submitted.value.ok
    finish(page)
    assert "Plain fixture" in page.inner_text("#body")
    assert "imported" in page.inner_text("#status")
