import hashlib
import time

from fastapi.testclient import TestClient

from fireblade.core.investigations import InvestigationLibrary
from fireblade.web.server import create_app
from tests.core.test_bitlocker import IMAGE_HASH, RECOVERY_PASSWORD, WRONG_PASSWORD, encrypted_image
from tests.core.test_disk import LOG


def test_registration_preview_collection_and_scan_require_the_supplied_key(tmp_path):
    root = tmp_path / "cases"
    case = InvestigationLibrary(root).create("Locked disk", "", "linux")["id"]
    source = encrypted_image(tmp_path / "volume.img")
    secret = {"recovery_key": RECOVERY_PASSWORD}
    headers = {"X-BitLocker-Recovery-Key": RECOVERY_PASSWORD}
    base = f"/api/cases/{case}"
    with TestClient(create_app(root)) as client:
        for password in ("", WRONG_PASSWORD):
            reply = client.post(
                base + "/disk-images", json={"source": str(source), "recovery_key": password}
            )
            assert reply.status_code == 400
            assert "BitLocker" in reply.text
            assert not password or password not in reply.text
        reply = client.post(base + "/disk-images", json={"source": str(source), **secret})
        assert reply.is_success, reply.text
        image = reply.json()
        assert image["partitions"] == [{"index": 1, "type": "fat", "bitlocker": True}]
        url = f"{base}/disk-images/{image['id']}"
        params = {"partition": 1, "path": "/VAR/LOG/AUTH.LOG"}
        assert client.get(url + "/preview", params=params).status_code == 400
        assert (
            client.get(url + "/preview", params=params, headers=headers).json()["content"]
            == LOG.decode()
        )
        copied = client.post(url + "/files", json={**params, **secret}).json()
        assert copied["sha256"] == hashlib.sha256(LOG).hexdigest()
        assert client.get(f"{base}/disk-files/{copied['id']}").content == LOG
        for request, outcome in (
            ({"source": str(source), "recovery_key": WRONG_PASSWORD}, "error"),
            ({"image_id": image["id"], **secret}, "complete"),
        ):
            job = client.post(base + "/disk-jobs", json={"kind": "image", **request}).json()["job"]
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                reply = client.get(f"/api/import-jobs/{job}")
                if reply.json()["finished"]:
                    break
                time.sleep(0.05)
            assert reply.json()["status"] == outcome, reply.text
            assert WRONG_PASSWORD not in reply.text and RECOVERY_PASSWORD not in reply.text
            if outcome == "complete":
                assert reply.json()["result"]["analyses_added"] == 1
        assert RECOVERY_PASSWORD not in client.get(base + "/disk-images").text
    for path in (root / case).rglob("*.json"):
        assert RECOVERY_PASSWORD not in path.read_text() and WRONG_PASSWORD not in path.read_text()
    with source.open("rb") as stream:
        assert hashlib.file_digest(stream, "sha256").hexdigest() == IMAGE_HASH


def test_analyst_can_unlock_browse_and_copy_from_the_browser(empty_page, server):
    page = empty_page
    source = encrypted_image(server[2] / "browser-bitlocker.img")
    urls = []
    page.on("request", lambda request: urls.append(request.url))
    page.click("#tab-disks")
    page.fill("#image-source", str(source))
    page.click("#image-open")
    page.locator("#image-status").get_by_text("BitLocker", exact=False).wait_for(timeout=5000)
    key = page.locator("#image-recovery-key")
    assert key.get_attribute("type") == "password"
    key.fill(RECOVERY_PASSWORD)
    page.click("#image-open")
    page.get_by_role("button", name="VAR/", exact=True).click()
    page.get_by_role("button", name="LOG/", exact=True).click()
    row = page.locator("#image-entries tr", has_text="AUTH.LOG")
    row.get_by_role("button", name="Preview").click()
    page.locator("#image-preview").get_by_text("Accepted publickey", exact=False).wait_for()
    row.get_by_role("button", name="Collect").click()
    page.get_by_role("link", name="Download case copy").wait_for()
    assert key.input_value() == ""
    assert not any(RECOVERY_PASSWORD in url for url in urls)
    assert RECOVERY_PASSWORD not in page.evaluate("JSON.stringify([localStorage, sessionStorage])")
