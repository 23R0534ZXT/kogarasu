import time
from pathlib import Path
from threading import Event

from fastapi.testclient import TestClient

from fireblade.web.server import create_app


def _terminal(client, job):
    until = time.monotonic() + 10
    while time.monotonic() < until:
        progress = client.get(f"/api/import-jobs/{job}").raise_for_status().json()
        if progress["status"] not in ("running", "cancelling"):
            return progress
        time.sleep(0.02)
    raise AssertionError("The import did not finish")


def _finished(client, reply):
    progress = _terminal(client, reply.raise_for_status().json()["job"])
    assert progress["status"] == "complete", progress.get("error") or progress["message"]
    return progress["result"]


def test_upload_and_parse_destination_is_per_import(tmp_path, monkeypatch):
    from fireblade.web import service

    cases = tmp_path / "cases"
    storage = tmp_path / "volumes"
    drive = storage / "Invest"
    drive.mkdir(parents=True)
    archive_partition = storage / "Archives"
    archive_partition.mkdir()
    monkeypatch.setenv("FIREBLADE_IMPORT_STORAGE", str(storage))
    disk_usage = service.shutil.disk_usage
    measured = []

    def usage(path):
        path = Path(path)
        measured.append(path)
        result = disk_usage(path)
        # Two mounted partitions can share a physical disk and have different free space.
        if path.is_relative_to(archive_partition):
            return result._replace(free=2 * 1024**3)
        if path.is_relative_to(drive):
            return result._replace(free=5 * 1024**3)
        return result

    monkeypatch.setattr(service.shutil, "disk_usage", usage)
    with TestClient(create_app(cases)) as client:
        identifier = client.post("/api/cases", json={"name": "Investigation"}).json()["id"]
        case = f"/api/cases/{identifier}"
        area = drive / identifier
        choices = client.get(f"{case}/import-destinations").raise_for_status().json()
        assert [(option["id"], option["available"]) for option in choices] == [
            ("", True),
            ("Archives", True),
            ("Invest", True),
        ]
        assert Path(choices[1]["path"]) == archive_partition / identifier
        assert Path(choices[2]["path"]) == area
        estimate = client.post(
            f"{case}/import-space",
            json={"kind": "folder", "size": 20, "files": 2, "destination": "Invest"},
        )
        assert estimate.raise_for_status().json()["free"] == 5 * 1024**3
        assert measured[-1] == drive
        assert not area.exists()
        archive_estimate = client.post(
            f"{case}/import-space", json={"kind": "file", "destination": "Archives"}
        )
        assert archive_estimate.raise_for_status().json()["free"] == 2 * 1024**3
        assert measured[-1] == archive_partition

        data = b"Name,Value\nAlice,001\n"
        upload = (
            client.post(
                f"{case}/upload-folder-batch",
                params={"destination": "Invest"},
                files=[
                    ("batch", (None, "upload-" + "0" * 32)),
                    ("relatives", (None, "Sources/Logs/data.csv")),
                    ("files", ("data.csv", data)),
                ],
            )
            .raise_for_status()
            .json()
        )
        root = Path(upload["root"])
        assert root.is_relative_to(area / "evidence")
        assert (root / "Logs/data.csv").read_bytes() == data
        result = _finished(
            client,
            client.post(
                f"{case}/import-jobs",
                data={"source": str(root), "destination": "Invest", "organization": "files"},
            ),
        )
        collection = Path(result["collection"])
        assert collection.is_relative_to(area / "collections")
        assert measured[-1] == area
        assert client.get(f"{case}/imports").json()["collections"][0]["name"] == collection.name
        tree = client.post(f"{case}/import-directory-tree", json={"collections": [collection.name]})
        assert tree.status_code == 200 and "Logs" in tree.text
        assert not (cases / identifier / "evidence").exists()
        assert not (cases / identifier / "collections").exists()

        source = tmp_path / "server.csv"
        source.write_bytes(b"Name,Value\nBob,002\n")
        result = _finished(
            client,
            client.post(
                f"{case}/import-jobs", data={"source": str(source), "destination": "Archives"}
            ),
        )
        assert Path(result["collection"]).is_relative_to(
            archive_partition / identifier / "collections"
        )
        result = _finished(client, client.post(f"{case}/import-jobs", data={"source": str(source)}))
        assert Path(result["collection"]).is_relative_to(cases / identifier / "collections")
        assert len(client.get(case).json()["analyses"]) == 3
        refused = client.post(
            f"{case}/import-jobs", data={"source": str(source), "destination": "../cases"}
        )
        assert refused.status_code == 400


def test_archive_keeps_sources_from_external_import_and_requires_matching_volume(
    tmp_path, monkeypatch
):
    cases = tmp_path / "cases"
    storage = tmp_path / "volumes"
    drive = storage / "External"
    drive.mkdir(parents=True)
    monkeypatch.setenv("FIREBLADE_IMPORT_STORAGE", str(storage))
    with TestClient(create_app(cases)) as client:
        identifier = client.post("/api/cases", json={"name": "External case"}).json()["id"]
        case = f"/api/cases/{identifier}"
        data = b"Name,Value\nAlice,001\n"
        preview = (
            client.post(
                f"{case}/preview-upload",
                params={"destination": "External"},
                files={"file": ("sample.csv", data)},
            )
            .raise_for_status()
            .json()
        )
        _finished(
            client,
            client.post(
                f"{case}/import-jobs", data={"source": preview["path"], "destination": "External"}
            ),
        )

        detached = tmp_path / "detached"
        drive.rename(detached)
        drive.mkdir()
        destinations = client.get(f"{case}/import-destinations").raise_for_status().json()
        assert [(item["id"], item["available"]) for item in destinations] == [
            ("", True),
            ("External", False),
        ]
        assert destinations[1]["reason"] == "reconnect the original drive"
        replaced = client.post(
            f"{case}/preview-upload",
            params={"destination": "External"},
            files={"file": ("sample.csv", b"Name,Value\nNew drive,777\n")},
        )
        assert replaced.status_code == 400
        assert not list(drive.iterdir())
        second_drive = storage / "Spare"
        second_drive.mkdir()
        second = tmp_path / "second.csv"
        second.write_bytes(b"Name,Value\nBob,002\n")
        result = _finished(
            client,
            client.post(
                f"{case}/import-jobs", data={"source": str(second), "destination": "Spare"}
            ),
        )
        assert Path(result["collection"]).is_relative_to(second_drive / identifier)
        offline, online = client.get(case).raise_for_status().json()["analyses"]
        assert not offline["found"] and offline["unavailable_destination"] == "External"
        assert online["found"]
        client.post(f"{case}/save", json={}).raise_for_status()
        client.delete(f"{case}/analyses/{online['index']}").raise_for_status()
        client.post(f"{case}/closed/0/reopen", json={}).raise_for_status()
        refused = client.post(f"{case}/archive")
        assert refused.status_code == 400
        assert "Reconnect" in refused.text
        assert (cases / identifier / "case.json").is_file()
        drive.rmdir()
        detached.rename(drive)

        client.post(f"{case}/archive").raise_for_status()
        assert not (drive / identifier).exists()
        restored = client.post(f"{case}/restore").raise_for_status().json()["id"]
        analyses = client.get(f"/api/cases/{restored}").json()["analyses"]
        assert {Path(item["source_info"]["path"]).read_bytes() for item in analyses} == {
            data,
            second.read_bytes(),
        }
        assert all(Path(item["path"]).is_relative_to(cases / restored) for item in analyses)


def test_full_destination_does_not_create_an_import_on_the_default_disk(tmp_path, monkeypatch):
    from fireblade.web import service

    cases = tmp_path / "cases"
    drive = cases / ".import-storage" / "Full"
    drive.mkdir(parents=True)
    real = service.shutil.disk_usage

    def usage(path):
        result = real(path)
        return result._replace(free=0) if Path(path).is_relative_to(drive) else result

    monkeypatch.setattr(service.shutil, "disk_usage", usage)
    with TestClient(create_app(cases)) as client:
        identifier = client.post("/api/cases", json={"name": "Full drive"}).json()["id"]
        case = f"/api/cases/{identifier}"
        path = tmp_path / "input.csv"
        path.write_text("Name,Value\nAlice,001\n", encoding="utf-8")
        status = (
            client.post(
                f"{case}/import-space",
                json={"kind": "file", "source": str(path), "destination": "Full"},
            )
            .raise_for_status()
            .json()
        )
        assert status["status"] == "insufficient" and status["free"] == 0
        refusal = client.post(
            f"{case}/import-jobs", data={"source": str(path), "destination": "Full"}
        )
        assert refusal.status_code == 400
        assert "Not enough free disk space" in refusal.text
        assert not list(drive.iterdir())
        assert not (cases / identifier / "collections").exists()


def test_stream_retry_and_quick_erase_apply_to_the_chosen_destination(tmp_path):
    cases = tmp_path / "cases"
    drive = cases / ".import-storage" / "External"
    drive.mkdir(parents=True)
    with TestClient(create_app(cases)) as client:
        name = "Synthetic destruction case"
        identifier = client.post("/api/cases", json={"name": name}).json()["id"]
        case = f"/api/cases/{identifier}"
        payload = b"ABCD" * (512 * 1024)
        params = {"destination": "External", "batch": "upload-" + "0" * 32, "size": len(payload)}
        headers = {
            "Content-Type": "application/octet-stream",
            "X-Kogarasu-Relative": "Logs/test.bin",
        }

        def send(data):
            return client.post(
                f"{case}/upload-folder-stream", params=params, headers=headers, content=data
            )

        assert send(payload[:-1]).status_code == 400
        area = drive / identifier
        assert not list(area.rglob("*.partial"))
        upload = send(payload).raise_for_status().json()
        path = Path(upload["path"])
        assert path.is_relative_to(area)
        assert path.read_bytes() == payload
        assert send(payload).raise_for_status().json() == upload
        assert send(payload[::-1]).status_code == 409

        detached = tmp_path / "detached"
        drive.rename(detached)
        refused = client.post(f"{case}/destroy", json={"method": "quick", "confirmation": name})
        assert refused.status_code == 400
        assert (cases / identifier / "case.json").is_file()
        detached.rename(drive)
        erased = (
            client.post(f"{case}/destroy", json={"method": "quick", "confirmation": name})
            .raise_for_status()
            .json()
        )
        assert erased["folder_removed"]
        assert not (cases / identifier).exists()
        assert not list(drive.iterdir())


def test_stopped_import_resumes_on_its_original_destination_after_reconnect(tmp_path, monkeypatch):
    from fireblade.core.collection import Collection

    cases = tmp_path / "cases"
    drive = cases / ".import-storage" / "External"
    drive.mkdir(parents=True)
    collection = tmp_path / "Collection"
    collection.mkdir()
    (collection / "a.csv").write_bytes(b"Name,Value\nAlice,001\n")
    (collection / "b.csv").write_bytes(b"Name,Value\nBob,002\n")
    checkpoint, release = Event(), Event()
    merge = Collection._merge

    def pause_after_first(collection, entry, documents):
        merge(collection, entry, documents)
        if not checkpoint.is_set():
            collection.save()
            checkpoint.set()
            assert release.wait(10)

    monkeypatch.setattr(Collection, "_merge", pause_after_first)
    with TestClient(create_app(cases)) as client:
        identifier = client.post("/api/cases", json={"name": "Resume external import"}).json()["id"]
        case = f"/api/cases/{identifier}"
        job = (
            client.post(
                f"{case}/import-jobs",
                data={
                    "source": str(collection),
                    "organization": "files",
                    "destination": "External",
                    "parsing_threads": "1",
                },
            )
            .raise_for_status()
            .json()["job"]
        )
        try:
            assert checkpoint.wait(10)
            client.post(f"/api/import-jobs/{job}/cancel").raise_for_status()
        finally:
            release.set()
        stopped = _terminal(client, job)
        assert stopped["status"] == "cancelled", stopped
        output = Path(stopped["result"]["collection"])
        resume = f"{case}/import-jobs/{output.name}/resume"
        assert output.is_relative_to(drive / identifier)

        detached = tmp_path / "detached"
        drive.rename(detached)
        drive.mkdir()
        refused = client.post(resume)
        assert refused.status_code == 400
        assert "Reconnect" in refused.text
        assert not list(drive.iterdir())
        drive.rmdir()
        detached.rename(drive)
        resumed = _finished(client, client.post(resume))
        assert Path(resumed["collection"]) == output
        analyses = client.get(case).json()["analyses"]
        assert len(analyses) == 2
        assert all(item["found"] for item in analyses)
        assert {Path(item["source_info"]["path"]).name for item in analyses} == {"a.csv", "b.csv"}
