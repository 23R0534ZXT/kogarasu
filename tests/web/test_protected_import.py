"""A protected member can be unlocked in the same Host import, including after a retry."""

import base64
import io
import json
import tarfile
import threading
import time
import zipfile

import httpx
import pytest
import pyzipper


def protected(name, content, password):
    buffer = io.BytesIO()
    with pyzipper.AESZipFile(buffer, "w", encryption=pyzipper.WZ_AES) as archive:
        archive.setpassword(password.encode())
        archive.writestr(name, content)
    return buffer.getvalue()


def traditional():
    # Info-ZIP traditional encryption with an ordinary one-row CSV.
    return base64.b64decode(
        "UEsDBAoACQAAAIZsgV2HNwDxIAAAABQAAAAKAAAAbGVnYWN5LmNzduBSVpMzbakh/9Q7"
        "XyH65frqnS6CAg+cMN3F2c8Cq67gUEsHCIc3APEgAAAAFAAAAFBLAQIeAwoACQAAAIZs"
        "gV2HNwDxIAAAABQAAAAKAAAAAAAAAAEAAACAgQAAAABsZWdhY3kuY3N2UEsFBgAAAAAB"
        "AAEAOAAAAFgAAAAAAA=="
    )


def test_traditional_zip_retries_a_password_rejected_after_open(tmp_path, monkeypatch):
    from fireblade.core import archives

    source = tmp_path / "legacy.zip"
    source.write_bytes(traditional())
    candidates = iter((b"mistyped", b"legacy-reader"))
    prompts = []
    open_member = zipfile.ZipFile.open

    class FailedIntegrity(io.RawIOBase):
        def __init__(self):
            super().__init__()
            self.prefix = io.BytesIO(b"invalid")

        def readable(self):
            return True

        def readinto(self, buffer):
            count = self.prefix.readinto(buffer)
            if count:
                return count
            raise zipfile.BadZipFile("Bad CRC-32 for the test member")

    def open_with_weak_header(archive, member, mode="r", pwd=None, **options):
        if pwd == b"mistyped":
            return FailedIntegrity()
        return open_member(archive, member, mode, pwd, **options)

    def ask(_label, retry):
        prompts.append(retry)
        return next(candidates)

    with zipfile.ZipFile(source) as archive:
        expected = archive.read("legacy.csv", pwd=b"legacy-reader")
    monkeypatch.setattr(zipfile.ZipFile, "open", open_with_weak_header)

    files, problems = archives.extract(source, tmp_path / "out", request_password=ask)

    assert prompts == [False, True]
    assert not problems
    assert [file.read_bytes() for file in files] == [expected]
    assert source.read_bytes() == traditional()


def test_traditional_zip_reports_damage_after_same_credential_is_reentered(tmp_path):
    from fireblade.core import archives

    source = tmp_path / "damaged.zip"
    payload = bytearray(traditional())
    # Alter one byte in the stored member after the 12-byte encryption header.
    payload[30 + len(b"legacy.csv") + 12] ^= 1
    source.write_bytes(payload)
    with zipfile.ZipFile(source, "a") as archive:
        archive.writestr("unprotected.csv", b"ID\nintact\n")
    prompts = []

    def ask(_label, retry):
        prompts.append(retry)
        assert len(prompts) <= 2
        return b"legacy-reader"

    files, problems = archives.extract(source, tmp_path / "out", request_password=ask)

    assert prompts == [False, True]
    assert len(problems) == 1 and "CRC-32" in problems[0]
    assert [file.name for file in files] == ["unprotected.csv"]
    assert not (tmp_path / "out/legacy.csv").exists()


def wait_state(url, predicate):
    deadline = time.monotonic() + 15
    with httpx.Client() as client:
        while time.monotonic() < deadline:
            state = client.get(url).json()
            if predicate(state) or state["finished"]:
                return state
            time.sleep(0.05)
    pytest.fail("No archive password request or terminal result")


def test_job_reuses_confirmed_passwords_across_nested_and_sibling_archives(server):
    from fireblade.core.investigations import InvestigationLibrary

    base, root, evidence = server
    library = InvestigationLibrary(root)
    identifier = library.create("Archive credential scope", "", "windows")["id"]
    first, second, mistyped = "legacy-reader", "maple-fixture", "manual-mistype"
    source = evidence / "case.zip"
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr("01.zip", protected("one.csv", b"ID\none\n", first))
        archive.writestr("02.zip", protected("two.csv", b"ID\ntwo\n", second))
        archive.writestr("03.zip", protected("inner.zip", traditional(), first))
        archive.writestr("04.zip", protected("four.csv", b"ID\nfour\n", mistyped))

    def start(path):
        response = httpx.post(
            f"{base}/api/cases/{identifier}/import-jobs", data={"source": str(path)}
        )
        response.raise_for_status()
        return f"{base}/api/import-jobs/{response.json()['job']}"

    def answer(name, retry, password):
        state = wait_state(url, lambda value: value.get("password_request"))
        prompt = state.get("password_request")
        assert prompt and name in prompt["archive"] and prompt["retry"] is retry, state
        response = httpx.post(url + "/password", json={"id": prompt["id"], "password": password})
        response.raise_for_status()

    url = start(source)
    try:
        answer("01.zip", False, first)
        answer("02.zip", False, mistyped)
        answer("02.zip", True, second)
        # A credential rejected by 02 has to be explicitly supplied for 04.
        answer("04.zip", False, mistyped)
        state = wait_state(url, lambda value: value.get("password_request"))
        assert state["finished"] and state["status"] == "complete", state
        assert state["result"]["analyses"] == 4
        texts = [json.dumps(state)]
        for path in library.folder(identifier).rglob("*"):
            if path.suffix in (".json", ".jsonl"):
                texts.append(path.read_text())
        assert all(secret not in text for secret in (first, second, mistyped) for text in texts)
    finally:
        httpx.post(url + "/cancel")

    separate = evidence / "later.zip"
    separate.write_bytes(protected("more.csv", b"ID\nlater\n", first))
    url = start(separate)
    try:
        answer("later.zip", False, first)
        assert wait_state(url, lambda value: value["finished"])["status"] == "complete"
    finally:
        httpx.post(url + "/cancel")


def test_cancel_nested_prompt_and_resume_loose_archive(server):
    from fireblade.core.collection import Collection, ToolPack
    from fireblade.core.investigations import InvestigationLibrary

    base, root, evidence = server
    identifier = InvestigationLibrary(root).create("Protected collection", "", "windows")["id"]
    source = evidence / "case.zip"
    password = "test archive secret"
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr(
            "capture/nested.zip", protected("items.csv", b"Host,User\nPC,Ada\n", password)
        )
    job_url = f"{base}/api/import-jobs/"
    start = httpx.post(f"{base}/api/cases/{identifier}/import-jobs", data={"source": str(source)})
    url = job_url + start.json()["job"]
    state = wait_state(url, lambda s: s.get("password_request"))
    assert state.get("password_request"), state
    assert state["password_request"]["archive"] == "case.zip!/capture/nested.zip"
    imports = httpx.get(f"{base}/api/cases/{identifier}/imports").json()["collections"]
    assert imports[0]["waiting_job"] == start.json()["job"]
    assert imports[0]["waiting_archive"] == "case.zip!/capture/nested.zip"
    stale = httpx.post(url + "/password", json={"id": "stale", "cancel": True})
    assert stale.status_code == 409
    stopped = httpx.post(
        url + "/password", json={"id": state["password_request"]["id"], "cancel": True}
    )
    assert stopped.is_success and stopped.json()["cancelled"]
    cancelled = wait_state(url, lambda s: s["finished"])
    assert cancelled["status"] == "cancelled"
    case_dir = InvestigationLibrary(root).folder(identifier)
    output = next((case_dir / "collections").glob("import-*"))
    restarted = httpx.post(f"{base}/api/cases/{identifier}/import-jobs/{output.name}/resume")
    url = job_url + restarted.json()["job"]
    request = wait_state(url, lambda s: s.get("password_request"))["password_request"]
    assert (
        httpx.post(url + "/password", json={"id": "stale", "password": password}).status_code == 409
    )
    assert httpx.post(
        url + "/password", json={"id": request["id"], "password": password}
    ).is_success
    outcome = wait_state(url, lambda s: s["finished"])
    assert outcome["status"] == "complete" and outcome["result"]["analyses"] == 1, outcome
    report = json.loads((output / "collection.json").read_text())
    assert any(
        item.get("label") == "case.zip!/capture/nested.zip!/items.csv" for item in report["files"]
    )
    reopened = Collection.reopen(output, ToolPack(root))
    member = next(item for item in report["files"] if item.get("label", "").endswith("!/items.csv"))
    assert reopened.label_for(member["path"]) == "case.zip!/capture/nested.zip!/items.csv"
    assert password not in json.dumps(outcome)
    for path in output.rglob("*"):
        if path.suffix in (".json", ".jsonl"):
            assert password not in path.read_text()


def test_browser_can_retry_protected_zip(empty_page, tmp_path):
    from _audit import pick_import_source

    source = tmp_path / "session.zip"
    source.write_bytes(protected("activity.csv", b"Host,User\nLAB,Emily\n", "unit-test-value"))
    page = empty_page
    pick_import_source(page, "import-file")
    with page.expect_file_chooser() as chooser:
        page.click('[data-act="preview-choose"]')
    chooser.value.set_files(str(source))
    page.wait_for_selector("#preview-body .preview-card")
    assert "archive" in page.inner_text("#preview-body").lower()
    page.click("#preview-import")
    prompt = page.locator('#ask-modal.show input[type="password"]')
    prompt.fill("wrong", timeout=10000)
    prompt.press("Enter")
    page.wait_for_function("document.getElementById('ask-note').innerText.includes('Incorrect')")
    prompt.fill("unit-test-value")
    prompt.press("Enter")
    page.wait_for_selector("#body tr[data-row]", timeout=30000)
    assert "Emily" in page.inner_text("#body")
    assert page.locator("#ask-input").input_value() == ""


def test_reopened_case_can_unlock_traditional_zip_from_imports(empty_page, server):
    base, _, evidence = server
    identifier = empty_page.evaluate("state.openCase.id")
    source = evidence / "traditional.zip"
    source.write_bytes(traditional())
    job = httpx.post(
        f"{base}/api/cases/{identifier}/import-jobs", data={"source": str(source)}
    ).json()["job"]
    url = f"{base}/api/import-jobs/{job}"
    assert wait_state(url, lambda s: s.get("password_request")).get("password_request")
    empty_page.click('[data-tab="imports"]')
    empty_page.get_by_role("button", name="Unlock archive · traditional.zip").click(timeout=5000)
    prompt = empty_page.locator('#ask-modal.show input[type="password"]')
    prompt.fill("legacy-reader")
    prompt.press("Enter")
    outcome = wait_state(url, lambda s: s["finished"])
    assert outcome["result"]["analyses"] == 1 and outcome["status"] == "complete", outcome


@pytest.mark.parametrize("outer_name", ["linux-logs.zip", "catscale_HOST-20261101-1000.tar"])
def test_specialized_reader_unlocks_nested_zip(server, outer_name):
    from fireblade.core.investigations import InvestigationLibrary

    base, root, evidence = server
    identifier = InvestigationLibrary(root).create(outer_name, "", "linux")["id"]
    source = evidence / outer_name
    inner = protected("auth.log", b"Nov  1 11:00:00 srv kernel: testing\n", "reader-secret")
    if source.suffix == ".tar":
        with tarfile.open(source, "w") as archive:
            member = tarfile.TarInfo("capture.zip")
            member.size = len(inner)
            archive.addfile(member, io.BytesIO(inner))
    else:
        with zipfile.ZipFile(source, "w") as archive:
            archive.writestr("capture.zip", inner)
    job = httpx.post(
        f"{base}/api/cases/{identifier}/import-jobs", data={"source": str(source)}
    ).json()["job"]
    url = f"{base}/api/import-jobs/{job}"
    state = wait_state(url, lambda s: s.get("password_request"))
    assert state.get("password_request"), state
    request = state["password_request"]
    assert outer_name in request["archive"] and "capture.zip" in request["archive"]
    assert httpx.post(
        url + "/password", json={"id": request["id"], "password": "reader-secret"}
    ).is_success
    outcome = wait_state(url, lambda s: s["finished"])
    assert outcome["status"] == "complete" and outcome["result"]["analyses"] >= 1, outcome


def test_catscale_confirms_password_after_streaming_large_log_lines(tmp_path):
    from fireblade.core import catscale
    from fireblade.core.protected_zip import ImportPasswords

    password = "authorized-fixture"
    content = b"Nov  2 10:00:00 node sshd[614]: example event\n" * 1000
    source = tmp_path / "catscale_HOST-20261101-1000.tar"
    with tarfile.open(source, "w") as archive:
        for label in ("first.zip", "second.zip"):
            blob = protected("Logs/auth.log", content, password)
            member = tarfile.TarInfo(label)
            member.size = len(blob)
            archive.addfile(member, io.BytesIO(blob))

    questions = []

    def ask(label, _retry):
        questions.append(label)
        return password.encode()

    output = tmp_path / "read"
    output.mkdir()
    result = catscale.parse(source, output, request_password=ImportPasswords(ask))
    assert result["structured"] == 2000
    assert len(questions) == 1


def test_concurrent_archives_share_verified_password_before_first_reader_closes():
    from concurrent.futures import ThreadPoolExecutor

    from fireblade.core.protected_zip import ImportPasswords, ZipMembers

    secret = "parallel-fixture"
    blob = protected("data.csv", b"ID\n" + b"example\n" * 2000, secret)
    questions = []

    def ask(label, _retry):
        questions.append(label)
        return secret.encode()

    passwords = ImportPasswords(ask)
    first_open, second_started, second_done = (threading.Event() for _ in range(3))

    def read(label):
        if label == "second":
            assert first_open.wait(3)
            second_started.set()
        with ZipMembers(io.BytesIO(blob), label, passwords) as archive:
            with archive.open(archive.archive.infolist()[0]) as stream:
                if label == "first":
                    first_open.set()
                    assert second_started.wait(3)
                    assert list(stream)[-1] == b"example\n"
                    assert second_done.wait(3)
                else:
                    assert stream.read() == b"ID\n" + b"example\n" * 2000
                    second_done.set()

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(read, ("first", "second")))
    assert questions == ["first"]


def test_cache_requires_completed_reads_evicts_old_passwords_and_stops_on_cancel():
    from fireblade.core.errors import OperationCancelled
    from fireblade.core.protected_zip import ImportPasswords, ZipMembers
    from fireblade.web.archive_password import ArchivePasswordPrompt

    asked = []

    class FixturePrompt(ArchivePasswordPrompt):
        def request(self, label, _retry):
            asked.append(label)
            return label.encode()

    prompt = FixturePrompt(threading.Event())
    content = b"fixture line\n" * 2000

    def unlock(label, partial=False):
        blob = protected("large.txt", content, label)
        with ZipMembers(io.BytesIO(blob), label, prompt.passwords) as archive:
            with archive.open(archive.archive.infolist()[0]) as stream:
                if partial:
                    assert stream.read(1) == b"f"
                else:
                    assert stream.read() == content

    unlock("first", partial=True)
    unlock("first")
    unlock("first")
    assert asked == ["first", "first"]
    for n in range(ImportPasswords.MAX_PASSWORDS):
        unlock(f"fixture-{n}")
    unlock("first")
    assert asked.count("first") == 3

    prompt.stop()
    with pytest.raises(OperationCancelled):
        unlock("first")
    assert asked.count("first") == 3


def test_unsupported_encryption_does_not_prompt_or_hide_ordinary_members(tmp_path):
    from fireblade.core import archives

    content = io.BytesIO()
    with pyzipper.AESZipFile(content, "w", encryption=pyzipper.WZ_AES) as encrypted:
        encrypted.setpassword(b"test-value")
        encrypted.writestr("sealed.csv", b"a,b\none,two\n")
    # An unrecognised key-size code in the local and central AES extra records.
    blob = content.getvalue().replace(b"AE\x03", b"AE\x04")
    source = tmp_path / "unknown-encryption.zip"
    source.write_bytes(blob)
    with zipfile.ZipFile(source, "a") as archive:
        archive.writestr("other.csv", b"a,b\nthree,four\n")
    files, problems = archives.extract(
        source,
        tmp_path / "out",
        request_password=lambda *_: pytest.fail("Unsupported encryption prompted for a password"),
    )
    assert [file.name for file in files] == ["other.csv"]
    assert len(problems) == 1 and "encryption" in problems[0].lower()
    from fireblade.core import linux_logs

    output = tmp_path / "linux"
    output.mkdir()
    logs = linux_logs.parse(
        source, output, request_password=lambda *_: pytest.fail("Unexpected prompt")
    )
    assert logs["outputs"] and logs["outputs"][0]["rows"] >= 1
    assert any(
        item["path"].endswith("!/sealed.csv") and item["status"] == "error"
        for item in logs["members"]
    )
