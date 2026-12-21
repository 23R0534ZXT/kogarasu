"""Opt-in real Docker Driver lifecycle; no Docker, HTTP or application replacement.

Run sequentially with FIREBLADE_DRIVER_TEST_IMAGE and FIREBLADE_HOST_TEST_IMAGE
set to already loaded qualification images and DOCKER_HOST to a local Unix socket.
FIREBLADE_DRIVER_TEST_ARTIFACTS optionally retains traces, source hashes and cases.
The test adds one Driver and at most one real Host case container at any time.
It explicitly stops/removes idle cases between switches; automatic --max-open
eviction is outside this regression's scope.
"""

import csv
import hashlib
import json
import os
import shutil
import socket
import subprocess
import time
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
import pytest

from fireblade import __version__

NOTE = "Driver lifecycle: synthetic annotation retained after recreation"
FEEDBACK_RECEIVER = "https://feedback-qualification.example.invalid"
pytestmark = pytest.mark.skipif(
    not (
        os.environ.get("FIREBLADE_DRIVER_TEST_IMAGE")
        and os.environ.get("FIREBLADE_HOST_TEST_IMAGE")
    ),
    reason="Set FIREBLADE_DRIVER_TEST_IMAGE and FIREBLADE_HOST_TEST_IMAGE to qualify real local images",
)


def _docker(endpoint, *args, check=True, timeout=300):
    environment = dict(os.environ)
    for key in (
        "DOCKER_HOST",
        "DOCKER_CONTEXT",
        "DOCKER_TLS",
        "DOCKER_TLS_VERIFY",
        "DOCKER_CERT_PATH",
    ):
        environment.pop(key, None)
    result = subprocess.run(
        ["docker", "--host=" + endpoint, *args],
        env=environment,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if check and result.returncode:
        raise AssertionError(
            {
                "docker_args": args,
                "returncode": result.returncode,
                "stdout": result.stdout,
                "stderr": result.stderr,
            }
        )
    return result


def _free_port():
    reserved = {22, 8000, 8001, 8080, 8081, 8082, 8083, 8085, 9222, 31460, 50002}
    for _ in range(20):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        if port not in reserved:
            return port
    raise AssertionError("No unreserved loopback port available")


def _assert_acquisition_readback(out, cases):
    """Compare acquisition bytes copied from the stopped case volumes with the GUI inputs."""
    records = []
    for key, case in cases.items():
        source = out / ("synthetic-" + key + ".csv")
        expected = source.read_bytes()
        expected_hash = hashlib.sha256(expected).hexdigest()
        assert expected_hash == case["sha256"]
        evidence = out / "proofs" / "case-volumes" / case["id"] / case["id"] / "evidence"
        [acquired] = evidence.rglob("driver-" + key + ".csv")
        assert acquired.resolve().is_relative_to(evidence.resolve())
        actual = acquired.read_bytes()
        actual_hash = hashlib.sha256(actual).hexdigest()
        record = {
            "case": case["id"],
            "input": str(source),
            "acquisition_readback": str(acquired),
            "expected_sha256": expected_hash,
            "readback_sha256": actual_hash,
            "input_bytes": len(expected),
            "readback_bytes": len(actual),
        }
        assert actual == expected and actual_hash == expected_hash, record
        records.append(record)
    return records


class DriverSession:
    def __init__(self, out, driver_image, host_image, endpoint, port, make_playwright, expect):
        self.out = out
        self.driver_image = driver_image
        self.host_image = host_image
        self.endpoint = endpoint
        self.socket_path = urlsplit(endpoint).path
        self.port = port
        self.driver_name = "kogarasu-driver-it-" + uuid4().hex[:12]
        self.network_name = self.driver_name
        self.base = f"http://127.0.0.1:{port}"
        self.volumes = out / "data" / "volumes"
        self.certificates = out / "data" / "certificates"
        self.driver_id = hashlib.sha256(os.fsencode(self.volumes)).hexdigest()[:12]
        self.expected_css = hashlib.sha256(
            (
                Path(__file__).resolve().parents[2] / "src/fireblade/web/static/memory-explore.css"
            ).read_bytes()
        ).hexdigest()
        self.make_playwright = make_playwright
        self.expect = expect
        self.client = httpx.Client(base_url=self.base, timeout=300, trust_env=False)
        self.events = []
        self.errors = []
        self.failed = []
        self.cases = {}
        self.generations = {}
        self.created_driver = False
        self.created_network = False
        self.browser = self.context = self.page = self.playwright = None

    def docker(self, *args, **kwargs):
        return _docker(self.endpoint, *args, **kwargs)

    def write(self, name, value):
        (self.out / name).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")

    def inspect_case(self, reference):
        result = self.docker(
            "container",
            "inspect",
            "--format",
            '{"id":{{json .Id}},"name":{{json .Name}},"image":{{json .Image}},'
            '"status":{{json .State.Status}},"labels":{{json .Config.Labels}},'
            '"mounts":{{json .Mounts}},"environment":{{json .Config.Env}}}',
            reference,
            check=False,
        )
        if result.returncode:
            assert "No such" in result.stderr, result.stderr
            return None
        value = json.loads(result.stdout)
        value["environment"] = {
            key: content
            for entry in value["environment"]
            for key, _, content in [entry.partition("=")]
            if key in {"FIREBLADE_FEEDBACK_URL", "FIREBLADE_OFFLINE"}
        }
        assert value["environment"] == {
            "FIREBLADE_FEEDBACK_URL": FEEDBACK_RECEIVER,
            "FIREBLADE_OFFLINE": "1",
        }, value["environment"]
        labels = value["labels"]
        identifier = labels.get("fireblade.case")
        assert (
            labels.get("fireblade.role") == "case"
            and labels.get("fireblade.driver") == self.driver_id
        ), value
        assert value["image"] == self.host_image, value
        assert any(
            m["Destination"] == "/data/library"
            and m["Type"] == "bind"
            and m["Source"] == str(self.volumes / identifier)
            for m in value["mounts"]
        ), value
        return value

    def record(self, action, **data):
        self.events.append({"action": action, **data})
        self.write("runtime-ledger.json", self.events)

    def owned_cases(self, *, enforce_limit=True):
        values = self.docker(
            "container",
            "ls",
            "-a",
            "--no-trunc",
            "--filter",
            "label=fireblade.driver=" + self.driver_id,
            "--format",
            "{{.ID}}",
        ).stdout.split()
        if enforce_limit:
            assert len(values) <= 1, {"simultaneous_case_containers": values}
        return [self.inspect_case(value) for value in values]

    def start(self):
        assert shutil.disk_usage(self.out).free >= 10 * 1024**3
        assert self.docker("container", "inspect", self.driver_name, check=False).returncode != 0
        assert self.docker("network", "inspect", self.network_name, check=False).returncode != 0
        with socket.socket() as check:
            check.bind(("127.0.0.1", self.port))
        self.volumes.mkdir(parents=True, exist_ok=True)
        self.certificates.mkdir(parents=True, exist_ok=True)
        self.docker(
            "network",
            "create",
            "--driver",
            "bridge",
            "--label",
            "io.kogarasu.qualification=0181-driver",
            self.network_name,
        )
        self.created_network = True
        args = [
            "run",
            "-d",
            "--pull=never",
            "--name",
            self.driver_name,
            "--network",
            self.network_name,
            "-p",
            f"127.0.0.1:{self.port}:8080",
            "--mount",
            f"type=bind,src={self.socket_path},dst=/var/run/docker.sock",
            "--mount",
            f"type=bind,src={self.volumes},dst=/data/volumes",
            "--mount",
            f"type=bind,src={self.certificates},dst=/data/certificates",
            "-e",
            "DOCKER_HOST=unix:///var/run/docker.sock",
            "-e",
            "FIREBLADE_UPDATE_CHECK=off",
            "-e",
            "FIREBLADE_FEEDBACK_URL=" + FEEDBACK_RECEIVER,
            "-e",
            "FIREBLADE_OFFLINE=1",
            self.driver_image,
            "python",
            "-m",
            "fireblade.web.agency",
            "serve",
            "--volumes",
            "/data/volumes",
            "--host-volumes",
            str(self.volumes),
            "--certificates",
            "/data/certificates",
            "--host-certificates",
            str(self.certificates),
            "--image",
            self.host_image,
            "--network",
            self.network_name,
            "--max-open",
            "1",
            "--host",
            "0.0.0.0",
            "--port",
            "8080",
        ]
        self.created_driver = True
        result = self.docker(*args)
        self.record("driver_started", id=result.stdout.strip(), image=self.driver_image)
        deadline = time.monotonic() + 60
        while True:
            try:
                health = self.client.get("/health").raise_for_status().json()
                break
            except Exception:
                assert time.monotonic() < deadline
                time.sleep(0.25)
        assert (
            health["version"] == __version__ and health["errors"] == 0 and health["cases"] == 0
        ), health
        css = self.client.get("/static/memory-explore.css").raise_for_status().content
        assert hashlib.sha256(css).hexdigest() == self.expected_css
        self.write("driver-health-before.json", health)
        self.playwright = self.make_playwright().start()
        self.browser = self.playwright.chromium.launch(
            executable_path=os.environ.get("FIREBLADE_CHROMIUM") or None
        )
        self.context = self.browser.new_context(
            viewport={"width": 1400, "height": 850}, accept_downloads=True
        )
        self.context.tracing.start(screenshots=True, snapshots=True, sources=True)
        self.page = self.context.new_page()
        self.page.set_default_timeout(30000)
        self.page.set_default_navigation_timeout(300000)
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        self.page.on("response", self.record_failed_response)
        self.page.goto(self.base + "/")
        self.expect(
            self.page.get_by_role("heading", name="Case library", exact=True)
        ).to_be_visible()
        self.screenshot("01-driver-empty.png")

    def screenshot(self, name):
        self.page.screenshot(path=str(self.out / name), full_page=True)

    def record_failed_response(self, response):
        if response.status < 400 or "/api/" not in response.url:
            return
        failure = {
            "status": response.status,
            "url": response.url,
            "method": response.request.method,
        }
        if (
            response.status == 404
            and response.request.method == "GET"
            and "/api/import-jobs/" in urlsplit(response.url).path
            and urlsplit(response.url).path.endswith("/preview")
        ):
            try:
                failure["body"] = response.json()
            except Exception:  # noqa: BLE001 — unreadable evidence remains an unexpected failure
                pass
        self.failed.append(failure)

    def create(self, key):
        name = f"Driver real 0181 {key} {uuid4().hex[:6]}"
        self.page.get_by_role("textbox", name="New case name").fill(name)
        self.page.get_by_label("Display time zone").fill("UTC")
        with self.page.expect_response(
            lambda r: r.url == self.base + "/new" and r.request.method == "POST"
        ) as answer:
            self.page.get_by_role("button", name="Create case", exact=True).click()
        assert answer.value.status == 303
        link = self.page.get_by_role("link", name=name, exact=True)
        self.expect(link).to_be_visible()
        identifier = link.get_attribute("href").split("/")[2]
        self.cases[key] = {"id": identifier, "name": name}
        self.record("case_created_by_gui", key=key, id=identifier, name=name)
        self.screenshot("02-library-created-" + key + ".png")

    def open(self, key):
        case = self.cases[key]
        current = self.owned_cases()
        assert not current or current[0]["labels"]["fireblade.case"] == case["id"], current
        if not current:
            assert shutil.disk_usage(self.out).free >= 9.3 * 1024**3, (
                "Need floor6 + case VFS headroom"
            )
        self.page.get_by_role("link", name=case["name"], exact=True).click(timeout=300000)
        self.page.wait_for_selector("#menubar", timeout=60000)
        self.page.wait_for_load_state()
        invitation = self.page.locator("#feedback-intro")
        if invitation.is_visible():
            invitation.get_by_role("button", name="Got it", exact=True).click()
        self.expect(self.page.locator("#casecombo-label")).to_have_text(case["name"], timeout=60000)
        self.expect(self.page).to_have_url(self.base + "/case/" + case["id"] + "/")
        containers = self.owned_cases()
        assert len(containers) == 1 and containers[0]["status"] == "running"
        item = containers[0]
        old = self.generations.setdefault(key, [])
        if not old or old[-1] != item["id"]:
            old.append(item["id"])
        self.write("case-container-" + key + "-" + str(len(old)) + ".json", item)
        self.record(
            "case_opened", key=key, container=item["id"], generation=len(old), simultaneous=1
        )
        assert self.api(key, "/health")["version"] == __version__
        assert self.api(key, "/api/feedback/status") == {
            "available": False,
            "offline": True,
            "configured": True,
        }
        denied = self.client.post(
            "/case/" + case["id"] + "/api/feedback",
            json={
                "submission_id": uuid4().hex,
                "kind": "bug",
                "message": "Offline qualification must not send this message",
                "contact": "",
            },
        )
        assert denied.status_code == 409, denied.text
        css = (
            self.client.get("/case/" + case["id"] + "/static/memory-explore.css")
            .raise_for_status()
            .content
        )
        assert hashlib.sha256(css).hexdigest() == self.expected_css
        scoped = self.api(key, "/api/cases")["cases"]
        assert [row["id"] for row in scoped] == [case["id"]], scoped

    def api(self, key, path):
        return self.client.get("/case/" + self.cases[key]["id"] + path).raise_for_status().json()

    def command(self, action):
        menu = self.page.evaluate(
            "action => document.querySelector('.menu [data-act=\"'+action+'\"]').closest('.menu').dataset.for",
            action,
        )
        self.page.locator('[data-menu="' + menu + '"]').click()
        item = self.page.locator('.menu.show [data-act="' + action + '"]')
        ancestor = item.locator("xpath=ancestor::details[1]/summary")
        if ancestor.count():
            ancestor.click()
        item.click()

    def import_csv(self, key):
        markers = (
            ("DRIVER-ALPHA", "DRIVER-BETA") if key == "A" else ("DRIVER-GAMMA", "DRIVER-DELTA")
        )
        content = (
            "Id,Message\nROW-" + key + "1," + markers[0] + "\nROW-" + key + "2," + markers[1] + "\n"
        ).encode()
        self.cases[key]["sha256"] = hashlib.sha256(content).hexdigest()
        (self.out / ("synthetic-" + key + ".csv")).write_bytes(content)
        self.page.locator('.toolbar [data-act="import-evidence"]').click()
        self.page.locator('#import-source-modal [data-act="import-file"]').click()
        self.page.wait_for_selector("#import-modal.show")
        self.page.set_input_files(
            "#preview-input",
            {"name": "driver-" + key + ".csv", "mimeType": "text/csv", "buffer": content},
        )
        self.expect(self.page.locator("#preview-import")).to_be_enabled(timeout=60000)
        self.page.select_option("#import-layout", "files")
        self.page.click("#preview-import")
        self.expect(self.page.locator("#body tr[data-row]")).to_have_count(2, timeout=60000)
        assert self.page.locator("#body tr[data-row]").count() == 2
        report = self.assert_source_hash(key)
        [collection] = report["collections"]
        job = collection["name"].removeprefix("import-")
        self.cases[key]["import_job"] = self.api(key, "/api/import-jobs/" + job)
        self.cases[key]["import_collection"] = collection
        self.cases[key]["import_verified"] = True
        tree_close = self.page.get_by_role("button", name="Close directory tree", exact=True)
        if tree_close.is_visible():
            tree_close.click()
            self.expect(self.page.locator("#import-directory-window")).not_to_be_visible()
        self.record("csv_imported_by_gui", key=key, rows=2, sha256=self.cases[key]["sha256"])

    def assert_source_hash(self, key):
        report = self.api(
            key, "/api/cases/" + self.cases[key]["id"] + "/imports?reader_details=true"
        )
        files = [source for collection in report["collections"] for source in collection["files"]]
        self.write("import-" + key + ".json", report)
        assert len(files) == 1 and files[0]["sha256"] == self.cases[key]["sha256"], files
        return report

    def close_and_release(self, key):
        self.command("close-case")
        self.expect(self.page.locator("#casecombo-label")).to_have_text("No case open")
        self.page.go_back(wait_until="domcontentloaded")
        self.expect(self.page).to_have_url(self.base + "/")
        self.expect(
            self.page.get_by_role("link", name=self.cases[key]["name"], exact=True)
        ).to_be_visible()
        self.screenshot(
            "library-after-close-" + key + "-" + str(len(self.generations[key])) + ".png"
        )
        self.release_host()

    def release_host(self):
        for item in self.owned_cases(enforce_limit=False):
            result = self.docker("logs", item["id"], check=False)
            (self.out / ("case-log-" + item["id"][:12] + ".txt")).write_text(
                result.stdout + result.stderr
            )
            self.docker("stop", "--time", "10", item["id"])
            self.docker("rm", item["id"])
            self.record("case_container_released_volume_retained", id=item["id"])
        assert not self.owned_cases()

    def cleanup(self):
        failures = []
        if self.page is not None:
            try:
                self.screenshot("last-browser-state.png")
            except Exception:
                pass
        self.write(
            "browser-errors.json", {"page_errors": self.errors, "failed_api_responses": self.failed}
        )
        # End browser requests before releasing backends, so a late poll cannot
        # reopen a case while its container is being removed.
        if self.context is not None:
            self.context.tracing.stop(path=str(self.out / "browser-trace.zip"))
            self.context.close()
            self.context = None
        if self.browser is not None:
            self.browser.close()
            self.browser = None
        if self.playwright is not None:
            self.playwright.stop()
            self.playwright = None
        if self.created_driver:
            try:
                self.release_host()
                destination = self.out / "proofs" / "case-volumes"
                destination.mkdir(parents=True, exist_ok=True)
                self.docker("cp", self.driver_name + ":/data/volumes/.", str(destination))
                self.record("case_volumes_copied_for_review", path=str(destination))
                self.write(
                    "physical-source-readback.json",
                    _assert_acquisition_readback(
                        self.out,
                        {
                            key: case
                            for key, case in self.cases.items()
                            if case.get("import_verified")
                        },
                    ),
                )
                result = self.docker("logs", self.driver_name, check=False)
                (self.out / "driver-server.log").write_text(result.stdout + result.stderr)
                self.write(
                    "driver-health-after.json", self.client.get("/health").raise_for_status().json()
                )
                script = "import json,re,shutil,sys;from pathlib import Path;root=Path('/data/volumes');ids=json.loads(sys.argv[1]);assert all(re.fullmatch(r'[0-9a-f]{32}',x) for x in ids);[shutil.rmtree(root/x) for x in ids if (root/x).exists()]"
                self.docker(
                    "exec",
                    "--user",
                    "0:0",
                    self.driver_name,
                    "python",
                    "-c",
                    script,
                    json.dumps([c["id"] for c in self.cases.values()]),
                )
            except Exception as error:
                failures.append({"stage": "capture", "error": str(error)})
            finally:
                result = self.docker("rm", "-f", self.driver_name, check=False)
                if result.returncode:
                    failures.append({"stage": "remove_driver", "error": result.stderr})
                else:
                    self.record("driver_container_removed")
        if self.created_network:
            result = self.docker("network", "rm", self.network_name, check=False)
            if result.returncode:
                failures.append({"stage": "remove_network", "error": result.stderr})
            else:
                self.record("driver_network_removed")
        self.client.close()
        self.write("cleanup-errors.json", failures)
        assert not failures, failures


def _images_and_library(live, record_testsuite_property):
    record_testsuite_property("driver_image", live.driver_image)
    record_testsuite_property("host_case_image", live.host_image)
    assert live.client.get("/health").raise_for_status().json()["version"] == __version__
    assert not live.owned_cases()


def _create_import_search_note_save(live):
    live.create("A")
    live.open("A")
    live.import_csv("A")
    page = live.page
    page.fill("#search", "DRIVER-ALPHA")
    page.press("#search", "Enter")
    live.expect(page.locator("#body tr[data-row]")).to_have_count(1, timeout=60000)
    live.expect(page.locator("#body")).to_contain_text("DRIVER-ALPHA")
    live.screenshot("03-prefixed-search-one-row.png")
    page.click("#clear")
    live.expect(page.locator("#body tr[data-row]")).to_have_count(2, timeout=60000)
    page.locator("#body tr[data-row]").first.locator('td[data-cell="1"]').click()
    page.fill("#note-input", NOTE)
    page.click("#note-save")
    live.expect(page.locator("#body .cb.marked")).to_have_attribute("title", NOTE)
    path = "/api/cases/" + live.cases["A"]["id"]
    history_before = live.api("A", path + "/history")["count"]
    with page.expect_response(
        lambda r: r.request.method == "POST" and r.url.endswith("/save")
    ) as saved:
        page.keyboard.press("Control+s")
    assert saved.value.ok and saved.value.url.startswith(
        live.base + "/case/" + live.cases["A"]["id"] + "/api/"
    )
    history_after = live.api("A", path + "/history")["count"]
    assert history_after > history_before
    live.cases["A"]["history"] = history_after
    live.screenshot("04-note-and-saved-case.png")
    live.record(
        "search_annotation_and_save_by_gui",
        case=live.cases["A"]["id"],
        history_before=history_before,
        history_after=history_after,
    )
    live.close_and_release("A")


def _reopen_saved_case(live):
    live.open("A")
    live.expect(live.page.locator("#body tr[data-row]")).to_have_count(2, timeout=60000)
    live.expect(live.page.locator("#body .cb.marked")).to_have_attribute("title", NOTE)
    assert len(live.generations["A"]) == 2 and live.generations["A"][0] != live.generations["A"][1]
    assert (
        live.api("A", "/api/cases/" + live.cases["A"]["id"] + "/history")["count"]
        >= live.cases["A"]["history"]
    )
    live.assert_source_hash("A")
    live.screenshot("05-reopened-note-retained.png")
    live.close_and_release("A")


def _second_case_and_reconnection(live, record_testsuite_property):
    live.create("B")
    live.open("B")
    live.import_csv("B")
    assert live.cases["A"]["id"] != live.cases["B"]["id"]
    live.expect(live.page.locator("#body")).to_contain_text("DRIVER-GAMMA")
    live.expect(live.page.locator("#body")).not_to_contain_text("DRIVER-ALPHA")
    assert live.page.locator("#body .cb.marked").count() == 0
    assert live.generations["B"][0] not in live.generations["A"]
    live.screenshot("06-second-case-isolated.png")
    live.close_and_release("B")
    live.open("A")
    live.expect(live.page.locator("#body tr[data-row]")).to_have_count(2, timeout=60000)
    live.expect(live.page.locator("#body")).to_contain_text("DRIVER-ALPHA")
    live.expect(live.page.locator("#body")).not_to_contain_text("DRIVER-GAMMA")
    live.expect(live.page.locator("#body .cb.marked")).to_have_attribute("title", NOTE)
    live.assert_source_hash("A")
    live.screenshot("07-first-case-reconnected.png")
    record_testsuite_property("case_generations", json.dumps(live.generations))
    record_testsuite_property("synthetic_sources", json.dumps(live.cases))
    live.record("case_isolation_and_reconnection_verified", generations=live.generations)


def _prefixed_export(live):
    with (
        live.page.expect_response(lambda r: urlsplit(r.url).path.endswith("/export")) as response,
        live.page.expect_download() as downloaded,
    ):
        live.command("export-csv")
    value = downloaded.value
    assert response.value.ok and response.value.url.startswith(
        live.base + "/case/" + live.cases["A"]["id"] + "/api/"
    )
    target = live.out / "proofs" / "driver-A-export.csv"
    target.parent.mkdir(exist_ok=True)
    value.save_as(str(target))
    content = target.read_text(encoding="utf-8-sig")
    assert len(list(csv.reader(content.splitlines()))) == 3
    assert "DRIVER-ALPHA" in content and "DRIVER-BETA" in content and "DRIVER-GAMMA" not in content
    _assert_no_api_failures(live)
    live.record(
        "prefixed_export_verified",
        url=response.value.url,
        download_blob_url=value.url,
        sha256=hashlib.sha256(target.read_bytes()).hexdigest(),
    )


def _assert_no_api_failures(live):
    expected, unexpected = [], []
    for failure in live.failed:
        target = expected if _completed_import_preview_expiration(live, failure) else unexpected
        target.append(failure)
    # Keep every raw failure; only this documented, independently verified race
    # belongs to the preview lifecycle rather than to a failed import.
    live.write(
        "import-preview-lifecycle.json",
        {
            "failed_api_responses": live.failed,
            "expected_preview_expirations": expected,
            "unexpected_api_responses": unexpected,
            "completed_imports": live.cases,
        },
    )
    assert not live.errors and not unexpected, {
        "errors": live.errors,
        "failed": live.failed,
        "unexpected": unexpected,
    }


def _completed_import_preview_expiration(live, failure):
    if (
        failure.get("status") != 404
        or failure.get("method") != "GET"
        or failure.get("body") != {"detail": "The verified import preview is unavailable."}
    ):
        return False
    for case in live.cases.values():
        job = case.get("import_job") or {}
        result = job.get("result") or {}
        collection = case.get("import_collection") or {}
        sources = collection.get("files") or []
        identifier = job.get("job")
        if not identifier or failure.get("url") != (
            f"{live.base}/case/{case['id']}/api/import-jobs/{identifier}/preview"
        ):
            continue
        return bool(
            case.get("import_verified")
            and job.get("status") == "complete"
            and job.get("finished")
            and job.get("preview_available") is False
            and result.get("status") == "complete"
            and result.get("analyses") == 1
            and result.get("read_files") == 1
            and result.get("failed_files") == 0
            and Path(result.get("collection", "")).name == "import-" + identifier
            and collection.get("name") == "import-" + identifier
            and collection.get("status") == "complete"
            and collection.get("analyses") == 1
            and collection.get("publication_pending") is False
            and not collection.get("publication_error")
            and collection.get("failed_files") == 0
            and len(sources) == 1
            and sources[0].get("status") == "complete"
            and sources[0].get("sha256") == case.get("sha256")
        )
    return False


def test_real_driver_lifecycle_preserves_notes_and_isolates_cases(
    tmp_path, record_testsuite_property
):
    endpoint = os.environ.get("DOCKER_HOST") or "unix:///var/run/docker.sock"
    parsed = urlsplit(endpoint)
    if parsed.scheme != "unix" or parsed.netloc or not parsed.path.startswith("/"):
        pytest.skip("This qualification requires a local Docker Unix socket")
    if not shutil.which("docker"):
        pytest.skip("Docker CLI is unavailable")
    available = _docker(endpoint, "info", "--format", "{{.OSType}}", check=False, timeout=15)
    if available.returncode:
        pytest.skip("Local Docker daemon is unavailable")
    assert available.stdout.strip() == "linux"
    images = []
    for variable in ("FIREBLADE_DRIVER_TEST_IMAGE", "FIREBLADE_HOST_TEST_IMAGE"):
        reference = os.environ[variable]
        result = _docker(endpoint, "image", "inspect", "--format", "{{.Id}}", reference)
        images.append(result.stdout.strip())
    playwright = pytest.importorskip(
        "playwright.sync_api", reason="Real Driver GUI needs Playwright"
    )
    directory = os.environ.get("FIREBLADE_DRIVER_TEST_ARTIFACTS")
    out = (
        Path(directory).resolve() / ("run-" + uuid4().hex[:12])
        if directory
        else tmp_path / "driver-runtime"
    )
    out.mkdir(parents=True)
    live = DriverSession(
        out,
        images[0],
        images[1],
        endpoint,
        _free_port(),
        playwright.sync_playwright,
        playwright.expect,
    )
    phases = []
    record_testsuite_property("driver_artifacts", str(out))
    try:
        live.start()
        for name, function, extra in (
            ("images_and_library", _images_and_library, [record_testsuite_property]),
            ("create_import_search_note_save", _create_import_search_note_save, []),
            ("reopen_saved_case", _reopen_saved_case, []),
            (
                "second_case_and_reconnection",
                _second_case_and_reconnection,
                [record_testsuite_property],
            ),
            ("prefixed_export", _prefixed_export, []),
        ):
            function(live, *extra)
            phases.append({"phase": name, "status": "passed"})
            live.write("phases.json", phases)
        assert set(live.cases) == {"A", "B"}
        assert all(case.get("import_verified") for case in live.cases.values())
        record_testsuite_property("driver_runtime_phases", json.dumps(phases))
    finally:
        live.cleanup()
