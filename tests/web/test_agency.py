"""The driver: one container per case, and nothing that outlives the case.

Docker is a fake binary here (``_fake_docker.py``): what this file checks is the
driver's own decisions — when a container is created, what it mounts, what the ceiling
does, what a destruction removes — and none of them needs a daemon.
"""

import asyncio
import json
import socket
import sys
from contextlib import asynccontextmanager
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import uvicorn
from fastapi import FastAPI, Request

from fireblade.core.investigations import InvestigationLibrary
from fireblade.web import agency

FAKE = Path(__file__).with_name("_fake_docker.py")


@pytest.fixture()
def driver(tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_DOCKER_STATE", str(tmp_path / "docker.json"))
    # No daemon to answer /health: the wait is the one part the fake cannot provide.
    monkeypatch.setattr(agency.CaseContainer, "wait_healthy", lambda self, timeout=25.0: None)
    monkeypatch.setattr(agency.CaseContainer, "busy", lambda self: False)
    return agency.Agency(
        tmp_path / "volumes",
        tmp_path / "certificates",
        docker=agency.Docker([sys.executable, str(FAKE)]),
        max_open=2,
    )


def calls(tmp_path) -> list:
    path = tmp_path / "docker.json"
    return json.loads(path.read_text(encoding="utf-8"))["calls"] if path.exists() else []


@pytest.mark.parametrize(
    "source", [r"C:\Users\Analyst\Case volumes\case", "/srv/case volumes/case"]
)
def test_fake_daemon_reports_the_complete_bind_source(tmp_path, monkeypatch, source):
    monkeypatch.setenv("FAKE_DOCKER_STATE", str(tmp_path / "docker.json"))
    docker = agency.Docker([sys.executable, str(FAKE)])
    docker.run("run", "--name", "mount-fixture", "-v", source + ":/data/library", "fixture-image")

    inspected = docker.run("container", "inspect", "-f", "fixture", "mount-fixture").splitlines()

    assert len(inspected) == 5
    assert json.loads(inspected[4]) == [
        {"Source": source, "Destination": "/data/library", "Type": "bind"}
    ]


def test_a_case_gets_its_own_volume_with_the_desktop_layout(driver):
    identifier = driver.create("Driver case")["id"]
    volume = driver.volumes.folder(identifier)
    assert (volume / identifier / "case.json").is_file()
    assert (volume / "exports").is_dir() and (volume / "archives").is_dir()
    # The desktop reads the case back where it was written, nothing translated.
    assert InvestigationLibrary(volume).read(identifier)["name"] == "Driver case"
    # The staging folder that made the volume took the case's name and left nothing else.
    assert [item.name for item in driver.volumes.root.iterdir()] == [identifier]


def test_opening_a_case_creates_one_container_over_that_volume(driver, tmp_path):
    identifier = driver.create("One case")["id"]
    case = driver.open(identifier)
    assert case.name == f"fireblade-case-{case.driver_id}-{identifier}"
    assert len(case.name.encode("idna")) <= 63
    assert case.running()
    launched = [call for call in calls(tmp_path) if call[0] == "run"]
    assert len(launched) == 1
    arguments = launched[0]
    assert f"{driver.volumes.folder(identifier)}:/data/library" in arguments
    assert f"fireblade.case={identifier}" in arguments
    assert "fireblade.role=case" in arguments
    assert arguments[-1] == "/opt/fireblade/tools"
    assert "--root" in arguments and "/data/library" in arguments
    # Opening it again is not a second container.
    driver.open(identifier)
    assert len([call for call in calls(tmp_path) if call[0] == "run"]) == 1


def test_case_hosts_inherit_explicit_feedback_receiver_and_offline_mode(
    driver, tmp_path, monkeypatch
):
    monkeypatch.setenv("FIREBLADE_FEEDBACK_URL", "https://feedback.example.test")
    monkeypatch.setenv("FIREBLADE_OFFLINE", "1")
    identifier = driver.create("Private feedback case")["id"]
    driver.open(identifier)
    [launched] = [call for call in calls(tmp_path) if call[0] == "run"]
    assert "FIREBLADE_FEEDBACK_URL=https://feedback.example.test" in launched
    assert "FIREBLADE_OFFLINE=1" in launched


def test_the_ceiling_stops_the_oldest_case_container(driver):
    first, second, third = (driver.create(name)["id"] for name in ("First", "Second", "Third"))
    driver.open(first)
    driver.open(second)
    driver.open(third)
    assert driver.container(third).running()
    assert driver.container(second).running()
    assert not driver.container(first).running(), "max_open is a ceiling on running containers"
    assert driver.container(first).exists(), "stopping is not destroying"


@pytest.mark.parametrize("method", ["dod3", "quick"])
def test_destroying_a_case_removes_its_container_volume_and_residue(driver, method):
    kept = driver.create("Kept case")["id"]
    gone = driver.create("Gone case")["id"]
    driver.open(kept)
    driver.open(gone)
    package = driver.volumes.folder(gone) / "exports" / f"{gone}.fireblade"
    package.write_bytes(b"portable package")
    archive = driver.volumes.folder(gone) / "archives" / f"{gone}.fireblade-archive.zip"
    archive.write_bytes(b"archive")

    result = driver.destroy(gone, {"confirmation": "Gone case", "method": method})

    assert not driver.container(gone).exists()
    assert not driver.volumes.folder(gone).exists()
    assert not package.exists() and not archive.exists()
    certificate = Path(result["certificate"])
    assert certificate.is_file() and certificate.parent == driver.certificates
    assert result["outside"] == 2
    assert result["deleted_files"] == result["files"]
    assert result["verified_files"] == (0 if method == "quick" else result["files"])
    # The other case is untouched, container included.
    assert driver.volumes.has(kept)
    assert driver.container(kept).running()


def test_a_wrong_confirmation_destroys_nothing(driver):
    identifier = driver.create("Careful")["id"]
    driver.open(identifier)
    with pytest.raises(ValueError):
        driver.destroy(identifier, {"confirmation": "careful"})
    assert driver.container(identifier).running()
    assert driver.volumes.has(identifier)


@pytest.mark.parametrize("failure", ["ps", "container", "stop", "rm"])
def test_erasure_preserves_case_when_docker_cannot_confirm_it_is_stopped(
    driver, monkeypatch, failure
):
    identifier = driver.create("Keep files on Docker error")["id"]
    driver.open(identifier)
    folder = driver.volumes.case_folder(identifier)
    evidence = folder / "evidence.csv"
    evidence.write_bytes(b"column\nsynthetic\n")
    docker_run = driver.docker.run

    def unavailable(*args, check=True):
        if args[0] == failure:
            if check:
                raise agency.DockerError("Docker could not confirm the requested operation")
            return ""
        return docker_run(*args, check=check)

    monkeypatch.setattr(driver.docker, "run", unavailable)
    monkeypatch.setattr(agency, "destroy_case", lambda *a, **k: pytest.fail("Reached erasure"))
    with pytest.raises(agency.DockerError, match="could not confirm"):
        driver.destroy(identifier, {"confirmation": "Keep files on Docker error"})
    assert evidence.read_bytes() == b"column\nsynthetic\n"
    assert identifier not in driver.erasing


def test_erasure_checks_a_renamed_case_container_by_its_owned_label(driver, tmp_path, monkeypatch):
    identifier = driver.create("Renamed case container")["id"]
    case = driver.open(identifier)
    state_file = tmp_path / "docker.json"
    snapshot = json.loads(state_file.read_text())
    snapshot["containers"]["a-renamed-case"] = snapshot["containers"].pop(case.name)
    state_file.write_text(json.dumps(snapshot))
    reached = RuntimeError("reached the inert erasure callback")

    def observe(*args, **kwargs):
        assert json.loads(state_file.read_text())["containers"] == {}
        raise reached

    monkeypatch.setattr(agency, "destroy_case", observe)
    with pytest.raises(RuntimeError, match="inert erasure callback"):
        driver.destroy(identifier, {"confirmation": "Renamed case container"})
    assert driver.volumes.has(identifier)


def test_destroy_refuses_a_second_case_folder_even_without_readable_metadata(driver):
    identifier = driver.create("Owner")["id"]
    driver.open(identifier)
    damaged = driver.volumes.library(identifier) / ("a" * 32)
    damaged.mkdir()
    (damaged / "case.json").write_text("{", encoding="utf-8")
    artifact = damaged / "keep.txt"
    artifact.write_bytes(b"A previous case's evidence")

    with pytest.raises(ValueError, match="Erasure refused.*" + damaged.name):
        driver.destroy(identifier, {"confirmation": "Owner", "method": "quick"})
    assert artifact.read_bytes() == b"A previous case's evidence"
    assert driver.container(identifier).running()
    assert not list(driver.certificates.iterdir())


def test_the_case_proxy_refuses_to_open_a_volume_containing_a_second_case(driver, tmp_path):
    from fastapi.testclient import TestClient

    identifier = driver.create("Owner")["id"]
    sibling = InvestigationLibrary(driver.volumes.library(identifier)).create("Nested", "", "linux")
    app = agency.create_app(tmp_path / "volumes", tmp_path / "certificates", agency=driver)
    with TestClient(app) as client:
        portal = client.get(f"/case/{identifier}/", follow_redirects=False)
        result = client.get(f"/case/{identifier}/api/cases")
    assert portal.status_code == 303 and sibling["id"] in portal.headers["location"]
    assert result.status_code == 409, result.text
    assert sibling["id"] in result.json()["detail"]
    assert not driver.container(identifier).exists()


@asynccontextmanager
async def serving_asgi(app):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        host, port = listener.getsockname()
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False))
        task = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(4):
                while not server.started:
                    await asyncio.sleep(0.01)
            yield host, port
        finally:
            server.should_exit = True
            await asyncio.wait_for(task, 4)


@pytest.mark.parametrize("cancel_task", [False, True], ids=["client-disconnect", "task-cancel"])
def test_interrupted_driver_archive_inventory_releases_its_upstream_and_lease(
    driver, tmp_path, monkeypatch, cancel_task
):
    identifier = driver.create("Archive inventory case")["id"]
    source_id = "a" * 64
    inventory = f"/api/cases/{identifier}/memory/sources/{source_id}/members"

    async def exercise():
        started = asyncio.Event()
        disconnected = asyncio.Event()
        responded = asyncio.Event()
        upstream = FastAPI()
        proxy_task = None

        @upstream.get(inventory)
        async def members(request: Request):
            assert await request.body() == b""
            if request.query_params.get("retry") == "1":
                return {"source_id": source_id, "members": []}
            started.set()
            try:
                message = await asyncio.wait_for(request.receive(), 2)
            except TimeoutError:
                responded.set()
            else:
                assert message["type"] == "http.disconnect"
                disconnected.set()
            return {"source_id": source_id, "members": []}

        async with serving_asgi(upstream) as (host, port):
            upstream_case = SimpleNamespace(url=f"http://{host}:{port}")
            monkeypatch.setattr(driver, "open", lambda _: upstream_case)
            app = agency.create_app(tmp_path / "volumes", tmp_path / "certificates", agency=driver)
            path = f"/case/{identifier}{inventory}"

            async def track_request(scope, receive, send):
                nonlocal proxy_task
                if scope.get("path") == path:
                    proxy_task = asyncio.current_task()
                await app(scope, receive, send)

            async with serving_asgi(track_request) as (host, port):
                _, client = await asyncio.open_connection(host, port)
                try:
                    client.write(f"GET {path} HTTP/1.1\r\nHost: {host}:{port}\r\n\r\n".encode())
                    await client.drain()
                    await asyncio.wait_for(started.wait(), 2)
                    with driver.lock:
                        assert driver.active[identifier] == 1
                    if cancel_task:
                        assert proxy_task is not None
                        proxy_task.cancel()
                    else:
                        client.close()
                    await asyncio.wait_for(disconnected.wait(), 1)
                finally:
                    client.close()
                    await client.wait_closed()

                assert not responded.is_set()
                async with asyncio.timeout(1):
                    while True:
                        with driver.lock:
                            if identifier not in driver.active:
                                break
                        await asyncio.sleep(0.01)

                async with httpx.AsyncClient(trust_env=False) as client:
                    result = await client.request(
                        "GET", f"http://{host}:{port}{path}?retry=1", content=b"discarded GET body"
                    )
                assert result.status_code == 200
                assert result.json() == {"source_id": source_id, "members": []}

    asyncio.run(exercise())


def test_reconcile_removes_a_container_whose_case_is_gone(driver):
    identifier = driver.create("Orphan")["id"]
    driver.open(identifier)
    driver.volumes.folder(identifier).rename(driver.volumes.root / (".orphaned-" + identifier))
    assert driver.container(identifier).exists()
    assert driver.reconcile() == [identifier]
    assert not driver.container(identifier).exists()


def test_a_folder_that_is_not_a_case_is_reported_not_deleted(driver):
    stranger = driver.volumes.root / "notes-from-the-analyst"
    stranger.mkdir(parents=True)
    (stranger / "todo.txt").write_text("keep me", encoding="utf-8")
    catalogue = driver.cases()
    assert catalogue["cases"] == []
    assert any("notes-from-the-analyst" in item for item in catalogue["errors"])
    assert (stranger / "todo.txt").is_file()


def test_the_driver_page_lists_the_cases_and_their_prefix(driver, tmp_path):
    from fastapi.testclient import TestClient

    identifier = driver.create("Shown case")["id"]
    app = agency.create_app(
        tmp_path / "volumes", tmp_path / "certificates", agency=driver, version="0.7.9"
    )
    with TestClient(app) as client:
        page = client.get("/")
        assert page.status_code == 200
        assert page.headers["cache-control"] == "no-cache"
        assert page.headers["referrer-policy"] == "same-origin"
        css = (agency.STATIC / "app.css").read_bytes()
        asset = f"/static/app.css?v={sha256(css).hexdigest()[:16]}"
        assert client.get(asset).content == css

    markup = page.text
    assert "Shown case" in markup
    assert f"/case/{identifier}/" in markup
    assert f"/destroy/{identifier}" in markup
    assert "0.7.9" in markup
    # The page wears the client's own stylesheet: no second palette for the driver.
    assert f'href="{asset}"' in markup


def test_the_container_mounts_the_folder_as_the_daemon_sees_it(tmp_path, monkeypatch):
    """In a container the driver reads /data/volumes; docker needs the host's own path."""
    monkeypatch.setenv("FAKE_DOCKER_STATE", str(tmp_path / "docker.json"))
    monkeypatch.setattr(agency.CaseContainer, "wait_healthy", lambda self, timeout=25.0: None)
    daemon_volumes = (tmp_path / "daemon-visible-volumes").absolute()
    driver = agency.Agency(
        tmp_path / "volumes",
        tmp_path / "certificates",
        docker=agency.Docker([sys.executable, str(FAKE)]),
        host_volumes=daemon_volumes,
    )
    identifier = driver.create("Mounted case")["id"]
    driver.open(identifier)
    launched = next(call for call in calls(tmp_path) if call[0] == "run")
    expected = f"{daemon_volumes / identifier}:/data/library"
    assert expected in launched, launched
    assert driver.volumes.folder(identifier).is_dir()


def test_a_new_volume_is_handed_to_the_case_containers_user(driver, monkeypatch):
    """The case image runs unprivileged: a volume owned by root would be unreadable."""
    seen = []
    monkeypatch.setattr(
        agency, "_chown_tree", lambda path, uid, gid: seen.append((Path(path).name, uid, gid))
    )
    identifier = driver.create("Owned case")["id"]
    assert seen == [(identifier, 10001, 10001)]


def test_the_client_erase_button_reaches_the_driver_through_the_prefix(driver, tmp_path):
    """The case cannot destroy its own container: the driver answers the prefixed call."""
    from fastapi.testclient import TestClient

    app = agency.create_app(tmp_path / "volumes", tmp_path / "certificates", agency=driver)
    identifier = driver.create("Prefixed case")["id"]
    driver.open(identifier)
    with TestClient(app) as client:
        response = client.post(
            f"/case/{identifier}/api/cases/{identifier}/destroy",
            json={"confirmation": "Prefixed case", "method": "dod3"},
        )
    assert response.status_code == 200, response.text
    body = response.json()
    assert Path(body["certificate"]).is_file()
    assert not driver.volumes.has(identifier)
    assert not driver.container(identifier).exists()


def test_the_driver_page_erases_a_case_through_its_form(driver, tmp_path):
    """The page posts a form, not JSON: both verbs have to reach the same destruction."""
    from fastapi.testclient import TestClient

    app = agency.create_app(tmp_path / "volumes", tmp_path / "certificates", agency=driver)
    identifier = driver.create("Form case")["id"]
    with TestClient(app) as client:
        response = client.post(
            f"/destroy/{identifier}",
            data={"confirmation": "Form case", "method": "dod3"},
            follow_redirects=False,
        )
    assert response.status_code == 303, response.text
    assert not driver.volumes.has(identifier)
    assert any(path.suffix == ".html" for path in driver.certificates.iterdir())


def test_an_upgrade_rebuilds_the_case_container_and_keeps_its_volume(driver, tmp_path):
    """The image moves; the case container must follow, the case itself must not move."""
    identifier = driver.create("Upgraded case")["id"]
    driver.open(identifier)
    before = driver.container(identifier).current_image_id()
    assert before, "the fake records the image it was built from"
    driver.image = "ghcr.io/23r0534zxt/kagarasu:0.9.0"
    driver.open(identifier)
    after = driver.container(identifier).current_image_id()
    assert after and after != before
    assert len([call for call in calls(tmp_path) if call[0] == "run"]) == 2
    assert driver.volumes.has(identifier)


def test_reconcile_drops_a_case_container_built_from_another_image(driver):
    """At start-up the stale containers go; a case nobody opens is still up to date."""
    identifier = driver.create("Stale case")["id"]
    driver.open(identifier)
    driver.image = "ghcr.io/23r0534zxt/kagarasu:0.9.0"
    assert driver.reconcile() == [identifier]
    assert not driver.container(identifier).exists()
    assert driver.volumes.has(identifier), "an upgrade never touches the case itself"


def test_two_drivers_can_open_copies_of_the_same_case_independently(driver, tmp_path):
    import shutil

    other = agency.Agency(tmp_path / "second-library", docker=driver.docker)
    identifier = driver.create("Copied for review")["id"]
    shutil.copytree(driver.volumes.folder(identifier), other.volumes.folder(identifier))
    first = driver.open(identifier)
    second = other.open(identifier)
    assert first.name != second.name
    assert len(list(driver.managed_containers())) == len(list(other.managed_containers())) == 1
    other.volumes.folder(identifier).rename(other.volumes.root / (".orphaned-" + identifier))
    assert driver.reconcile() == []
    assert other.reconcile() == [identifier]
    assert first.running()
    assert not second.exists()


def test_a_legacy_short_name_is_adopted_only_with_its_own_bind_mount(driver, tmp_path):
    import shutil

    identifier = driver.create("Legacy case")["id"]
    other = agency.Agency(tmp_path / "second-library", docker=driver.docker)
    shutil.copytree(driver.volumes.folder(identifier), other.volumes.folder(identifier))
    legacy_name = f"fireblade-case-{identifier[:8]}"
    driver.docker.run(
        "run",
        "-d",
        "--name",
        legacy_name,
        "--label",
        f"fireblade.case={identifier}",
        "--label",
        "fireblade.role=case",
        "-v",
        f"{driver.volumes.folder(identifier)}:/data/library",
        driver.image,
    )
    assert other.reconcile() == []
    assert other.open(identifier).name != legacy_name
    assert driver.open(identifier).name == legacy_name
    driver.volumes.folder(identifier).rename(driver.volumes.root / (".orphaned-" + identifier))
    assert driver.reconcile() == [identifier]
    assert other.container(identifier).running()


@pytest.mark.parametrize("surface", ["workspace", "library", "api"])
def test_erasure_preserves_a_volume_that_contains_other_cases(driver, tmp_path, surface):
    from fastapi.testclient import TestClient

    owner = driver.create("Case that owns the volume")["id"]
    case = driver.open(owner)
    volume = driver.volumes.folder(owner)
    nested = InvestigationLibrary(volume).create("Case from an older scoped workspace")["id"]
    manifests = {
        identifier: (volume / identifier / "case.json").read_bytes()
        for identifier in (owner, nested)
    }
    contents = volume / nested / "fixture.txt"
    contents.write_text("Synthetic data belonging to the nested case.", encoding="utf-8")
    payload = {"confirmation": "Case that owns the volume", "method": "quick"}
    app = agency.create_app(tmp_path / "volumes", tmp_path / "certificates", agency=driver)
    with TestClient(app) as client:
        if surface == "workspace":
            response = client.post(f"/case/{owner}/api/cases/{owner}/destroy", json=payload)
            assert response.status_code == 400, response.text
            message = response.json()["detail"]
        elif surface == "api":
            response = client.post(f"/api/cases/{owner}/destroy", json=payload)
            assert response.status_code == 400, response.text
            message = response.json()["detail"]
        else:
            response = client.post(f"/destroy/{owner}", data=payload)
            assert response.url.params.get("error"), response.text
            message = response.url.params["error"]

    assert nested in message and str(volume) in message
    assert case.running()
    assert contents.read_text(encoding="utf-8") == "Synthetic data belonging to the nested case."
    for identifier, before in manifests.items():
        assert (volume / identifier / "case.json").read_bytes() == before
    assert list(driver.certificates.iterdir()) == []


def test_prefixed_erasure_progress_outlives_the_volume(driver, tmp_path):
    from time import monotonic, sleep

    from fastapi.testclient import TestClient

    app = agency.create_app(tmp_path / "volumes", tmp_path / "certificates", agency=driver)
    identifier = driver.create("Progress case")["id"]
    route = f"/case/{identifier}/api/cases/{identifier}/destruction/jobs"
    with TestClient(app) as client:
        response = client.post(route, json={"confirmation": "Progress case", "method": "quick"})
        assert response.status_code == 200, response.text
        job = response.json()["job"]
        deadline = monotonic() + 15
        while monotonic() < deadline:
            status = client.get(f"{route}/{job}").json()
            if status["status"] != "running":
                break
            sleep(0.02)
        assert status["status"] == "done", status
        assert status["progress"]["percent"] == 100
        assert any("certificate" in step.lower() for step in status["log"])
        assert Path(status["result"]["certificate"]).is_file()
        assert not driver.volumes.has(identifier)


def test_empty_driver_library_can_search_workspace_features(tmp_path, driver):
    from fastapi.testclient import TestClient

    app = agency.create_app(tmp_path / "volumes", tmp_path / "certificates", agency=driver)
    with TestClient(app) as client:
        assert 'aria-label="Search all features"' in client.get("/").text
        features = client.get("/api/features").json()["features"]
        assert any(item["name"] == "Case bookmarks" for item in features)
