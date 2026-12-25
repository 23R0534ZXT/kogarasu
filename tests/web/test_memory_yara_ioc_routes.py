import hashlib
import os
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from fireblade.core import case_workspace
from fireblade.core.case_package import verify_package
from fireblade.web import memory_artifacts
from fireblade.web.server import create_app

pytestmark = pytest.mark.skipif(
    os.name != "posix", reason="Memory evidence and the YARA library use POSIX storage"
)


def _case(client, name):
    identifier = client.post("/api/cases", json={"name": name}).raise_for_status().json()["id"]
    return f"/api/cases/{identifier}/memory"


def _source(client, prefix, name):
    return (
        client.post(
            prefix + "/sources",
            params={"name": name, "os": "windows"},
            headers={"Content-Type": "application/octet-stream"},
            content=b"test fixture capture",
        )
        .raise_for_status()
        .json()["id"]
    )


def test_yara_copies_and_downloads_a_set_of_pinned_rules(tmp_path):
    worker = tmp_path / "rules_worker.py"
    worker.write_text(
        "import sys\nassert sys.argv[1:] == ['validate-yara']\nassert sys.stdin.read()\n"
    )
    with TestClient(
        create_app(tmp_path / "cases", memory_worker=[sys.executable, str(worker)])
    ) as client:
        prefix = _case(client, "Case YARA")
        source = b"rule Example { condition: true }\n"
        first = (
            client.post(
                prefix + "/yara-rules/import",
                params={"name": "first.yar"},
                headers={"Content-Type": "application/octet-stream"},
                content=source,
            )
            .raise_for_status()
            .json()
        )
        assert first["origin"] == {"type": "file", "name": "first.yar"}
        copied = (
            client.post(prefix + f"/yara-rules/{first['id']}/copy", json={"name": "Copy"})
            .raise_for_status()
            .json()
        )
        assert copied["id"] != first["id"]
        assert copied["sha256"] == first["sha256"]
        group = (
            client.post(prefix + "/yara-sets", json={"name": "Set", "rule_ids": [first["id"]]})
            .raise_for_status()
            .json()
        )
        copied_group = (
            client.post(prefix + f"/yara-sets/{group['id']}/copy", json={"name": "Set copy"})
            .raise_for_status()
            .json()
        )
        assert copied_group["id"] != group["id"]
        assert (
            client.get(prefix + f"/yara-sets/{copied_group['id']}").raise_for_status().json()
            == copied_group
        )
        assert (
            client.get(prefix + f"/yara-sets/{copied_group['id']}/download")
            .raise_for_status()
            .content
            == source
        )


def test_github_yara_import_is_disabled_while_local_evidence_is_available_offline(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("FIREBLADE_OFFLINE", "1")
    with TestClient(create_app(tmp_path / "cases")) as client:
        prefix = _case(client, "Offline case")
        response = client.post(
            prefix + "/yara-rules/import/github", json={"url": "https://github.com/Test/rules"}
        )
        assert response.status_code == 503
        assert "offline" in response.json()["detail"]
        assert client.get(prefix + "/yara-rules").raise_for_status().json() == {
            "rules": [],
            "sets": [],
        }


@pytest.mark.skipif(
    os.environ.get("FIREBLADE_TEST_PUBLIC_GITHUB_YARA") != "1",
    reason="Run explicitly to contact the pinned public GitHub fixture",
)
def test_public_github_yara_case_round_trip(tmp_path, monkeypatch):
    yara = pytest.importorskip("yara")
    assert yara.__version__ == "4.5.4"
    # Run the real pinned compiler through the stdin contract. The production
    # worker's Linux sandbox is exercised by the separate worker tests.
    compiler = tmp_path / "compiler.py"
    compiler.write_text(
        "import sys\n"
        f"sys.path.insert(0, {str(Path(yara.__file__).parent)!r})\n"
        "import yara\n"
        "assert sys.argv[1:] == ['validate-yara']\n"
        "try:\n"
        "    yara.compile(source=sys.stdin.read(), includes=False)\n"
        "except yara.Error as error:\n"
        "    print(error, file=sys.stderr)\n"
        "    sys.exit(2)\n",
        encoding="utf-8",
    )
    commit = "7ff39042be5c63682a037e13a75221d59393cf8b"
    expected_sha = "7a33544b8ae3eca15e6fe8e2174b0f6968e46212f9538105ae371e8b5e459dd6"
    root = "https://github.com/VirusTotal/yara"
    urls = [f"{root}/blob/{commit}/tests/data/baz.yar", f"{root}/tree/{commit}/tests/data"]
    monkeypatch.delenv("FIREBLADE_OFFLINE", raising=False)
    online = create_app(tmp_path / "online", memory_worker=[sys.executable, str(compiler)])
    with TestClient(online) as client:
        prefix = _case(client, "Public YARA fixture")
        imported = [
            client.post(prefix + "/yara-rules/import/github", json={"url": url})
            .raise_for_status()
            .json()
            for url in urls
        ]
        for index, (receipt, url) in enumerate(zip(imported, urls, strict=True)):
            [rule] = receipt["rules"]
            assert rule["validation"] == "compiled"
            assert rule["sha256"] == expected_sha
            assert rule["origin"] == {
                "type": "github",
                "url": url,
                "commit": commit,
                "member": "tests/data/baz.yar" if index else "baz.yar",
            }
            assert receipt["set"]["origin"] == {"type": "github", "url": url, "commit": commit}
            content = (
                client.get(prefix + f"/yara-sets/{receipt['set']['id']}/download")
                .raise_for_status()
                .content
            )
            assert hashlib.sha256(content).hexdigest() == expected_sha
        assert {item["member"] for item in imported[1]["skipped"]} == {
            "tests/data/foo.yar",
            "tests/data/include/bar.yar",
        }
        original = client.get(prefix + "/yara-rules").raise_for_status().json()
        case_id = prefix.split("/")[-2]
        online.state.library.export_package(case_id, include_sources=False)
        package = online.state.library.package_file(case_id)
        assert "case-extra/memory/yara.json" in {
            entry["path"] for entry in verify_package(package)["files"]
        }

    monkeypatch.setenv("FIREBLADE_OFFLINE", "true")

    def unexpected_network(*args):
        pytest.fail("An offline YARA operation attempted to read GitHub")

    monkeypatch.setattr(memory_artifacts, "_read_github", unexpected_network)
    restored = create_app(tmp_path / "restored", memory_worker=[str(tmp_path / "absent-worker")])
    case_id = restored.state.library.import_package(package)["id"]
    with TestClient(restored) as client:
        prefix = f"/api/cases/{case_id}/memory"
        assert client.get(prefix + "/yara-rules").raise_for_status().json() == original
        for receipt in imported:
            content = (
                client.get(prefix + f"/yara-sets/{receipt['set']['id']}/download")
                .raise_for_status()
                .content
            )
            assert hashlib.sha256(content).hexdigest() == expected_sha
        response = client.post(prefix + "/yara-rules/import/github", json={"url": urls[1]})
        assert response.status_code == 503
        assert "offline" in response.json()["detail"]


def test_memory_ioc_tracks_and_exports_a_source_without_copying_case_indicators(tmp_path):
    with TestClient(create_app(tmp_path / "cases")) as client:
        prefix = _case(client, "Memory IOC")
        other = _case(client, "Other case")
        capture_a = _source(client, prefix, "alpha.raw")
        capture_b = _source(client, prefix, "beta.raw")
        immutable = {"kind": "ip", "value": "192.0.2.7", "label": "Synthetic IOC"}
        entry = (
            client.post(prefix + "/indicators", json={**immutable, "source_id": capture_a})
            .raise_for_status()
            .json()
        )
        linked = (
            client.post(prefix + "/indicators", json={**immutable, "source_id": capture_b})
            .raise_for_status()
            .json()
        )
        assert linked["id"] == entry["id"]
        assert (
            client.get(prefix + "/indicators", params={"source_id": capture_a})
            .raise_for_status()
            .json()["count"]
            == 1
        )
        assert client.get(other + "/indicators", params={"source_id": capture_a}).status_code == 404
        bundle = (
            client.get(prefix + "/indicators/stix", params={"source_id": capture_a})
            .raise_for_status()
            .json()
        )
        [ioc] = bundle["objects"]
        assert "description" not in ioc and ioc["modified"] == ioc["created"]
        refs = {item["external_id"] for item in ioc["external_references"]}
        assert capture_a in refs and capture_b not in refs
        assert (
            client.delete(prefix + f"/indicators/{entry['id']}/sources/{capture_a}").status_code
            == 204
        )
        assert (
            client.get(prefix + "/indicators", params={"source_id": capture_a})
            .raise_for_status()
            .json()["count"]
            == 0
        )
        assert (
            client.get(prefix + "/indicators", params={"source_id": capture_b})
            .raise_for_status()
            .json()["count"]
            == 1
        )


def test_memory_indicator_descriptions_follow_provenance_and_survive_a_portable_case(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(case_workspace, "stamp", lambda: "2026-01-02T03:04:05+00:00")
    app = create_app(tmp_path / "cases")
    with TestClient(app) as client:
        prefix = _case(client, "Described memory IOC")
        capture_a = _source(client, prefix, "alpha.raw")
        capture_b = _source(client, prefix, "beta.raw")
        indicator = {"kind": "ip", "value": "192.0.2.7", "label": "Independent label"}

        def attach(source, **fields):
            return (
                client.post(
                    prefix + "/indicators", json={**indicator, "source_id": source, **fields}
                )
                .raise_for_status()
                .json()
            )

        def exported(source=None):
            return (
                client.get(
                    prefix + "/indicators/stix", params={"source_id": source} if source else {}
                )
                .raise_for_status()
                .json()["objects"][0]
            )

        first = attach(capture_a, description="First evidence note.\nSecond line.")
        initial = exported(capture_a)
        global_initial = exported()
        assert initial["name"] == indicator["label"]
        assert initial["description"] == "First evidence note.\nSecond line."
        assert initial["created"] == initial["modified"] == initial["valid_from"]

        assert attach(capture_b, description="Other evidence note.")["id"] == first["id"]
        at_b = exported()
        assert at_b["description"] == "Other evidence note."
        assert at_b["id"] == global_initial["id"] and at_b["modified"] > initial["modified"]
        from_a, from_b = exported(capture_a), exported(capture_b)
        assert len({from_a["id"], from_b["id"], at_b["id"]}) == 3
        assert from_a["id"] == initial["id"]
        assert from_a["description"] == initial["description"]
        assert from_b["description"] == at_b["description"]

        attach(capture_a)
        attach(capture_a, description="")
        assert exported() == at_b
        assert exported(capture_a)["description"] == initial["description"]

        attach(capture_a, description="Revised first evidence note.")
        latest = exported()
        assert latest["description"] == "Revised first evidence note."
        assert latest["modified"] > at_b["modified"]
        assert [latest[key] for key in ("id", "created", "valid_from", "name", "pattern")] == [
            global_initial[key] for key in ("id", "created", "valid_from", "name", "pattern")
        ]
        assert exported(capture_b)["description"] == at_b["description"]

        original_id = prefix.split("/")[-2]
        app.state.library.export_package(original_id, include_sources=True)
        package = app.state.library.package_file(original_id)

        response = client.delete(prefix + f"/indicators/{first['id']}/sources/{capture_a}")
        assert response.status_code == 204
        remaining = exported()
        assert remaining["description"] == at_b["description"]
        assert remaining["id"] == latest["id"] and remaining["modified"] > latest["modified"]

    restored = create_app(tmp_path / "restored")
    restored_id = restored.state.library.import_package(package)["id"]
    with TestClient(restored) as client:
        prefix = f"/api/cases/{restored_id}/memory"
        assert exported()["description"] == latest["description"]
        assert exported()["modified"] == latest["modified"]
        for source, description in (
            (capture_a, latest["description"]),
            (capture_b, at_b["description"]),
        ):
            entry = exported(source)
            assert entry["description"] == description
            assert {ref["external_id"] for ref in entry["external_references"]} == {
                restored_id,
                source,
            }


@pytest.mark.parametrize(("description", "status"), [("x" * 8001, 422), ("Unsafe\x01text", 400)])
def test_memory_indicator_rejects_invalid_description_before_publishing(
    tmp_path, description, status
):
    with TestClient(create_app(tmp_path / "cases")) as client:
        prefix = _case(client, "Description boundary")
        capture = _source(client, prefix, "alpha.raw")
        response = client.post(
            prefix + "/indicators",
            json={
                "source_id": capture,
                "kind": "ip",
                "value": "192.0.2.7",
                "description": description,
            },
        )
        assert response.status_code == status
        assert client.get(prefix + "/indicators").raise_for_status().json()["count"] == 0


def test_memory_ioc_routes_accept_a_declared_registry_key(tmp_path):
    with TestClient(create_app(tmp_path / "cases")) as client:
        prefix = _case(client, "Case typed IOC")
        source_id = _source(client, prefix, "captured.raw")
        supported = client.get(prefix + "/indicators/types").raise_for_status().json()
        assert "windows-registry-key" in supported["stix"]
        assert "windows-registry-key" not in supported["hunt"]
        entry = (
            client.post(
                prefix + "/indicators",
                json={
                    "source_id": source_id,
                    "kind": "windows-registry-key",
                    "value": r"HKLM\Software\Test",
                },
            )
            .raise_for_status()
            .json()
        )
        exported = client.get(prefix + "/indicators/stix").raise_for_status().json()["objects"]
        assert entry["value"] == r"HKEY_LOCAL_MACHINE\Software\Test"
        assert (
            exported[0]["pattern"]
            == r"[windows-registry-key:key = 'HKEY_LOCAL_MACHINE\\Software\\Test']"
        )


def test_yara_history_pages_verified_matches_and_anchors_an_ioc_to_a_cell(tmp_path):
    worker = tmp_path / "matches_worker.py"
    worker.write_text(r"""
import hashlib
import json
import sys
from pathlib import Path

if sys.argv[1] == "catalog":
    print("[]")
    raise SystemExit(0)
output = Path(sys.argv[sys.argv.index("--output") + 1])
contents = b"Rule,Address,Value\nTestRule,0x10,192.0.2.1\nTestRule,0x20,192.0.2.2\n"
(output / "matches.csv").write_bytes(contents)
plugin = "volatility3.plugins.yarascan.YaraScan"
(output / "manifest.json").write_text(json.dumps({"version": 1, "results": [{
    "plugin_id": plugin, "title": "YARA matches", "status": "complete", "file": "matches.csv",
    "sha256": hashlib.sha256(contents).hexdigest(), "row_count": 2,
}], "files": []}))
""")
    inline = "rule TestRule { condition: true }"
    with TestClient(
        create_app(tmp_path / "cases", memory_worker=[sys.executable, str(worker)])
    ) as client:
        prefix = _case(client, "Case scans")
        source_id = _source(client, prefix, "captured.raw")
        unrelated = _source(client, prefix, "elsewhere.raw")
        response = client.post(
            prefix + "/runs",
            json={
                "source_id": source_id,
                "operation": "yara",
                "options": {"rules_text": inline, "rule_versions": []},
            },
        )
        assert response.status_code == 400
        run = (
            client.post(
                prefix + "/runs",
                json={
                    "source_id": source_id,
                    "operation": "yara",
                    "options": {"rules_text": inline},
                },
            )
            .raise_for_status()
            .json()
        )
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            run = client.get(prefix + f"/runs/{run['id']}").raise_for_status().json()
            if run["status"] == "complete":
                break
            assert run["status"] != "failed", run
            time.sleep(0.04)
        assert run["status"] == "complete", run
        [scan] = (
            client.get(prefix + "/yara-scans", params={"source_id": source_id})
            .raise_for_status()
            .json()["scans"]
        )
        assert scan["rule_versions"] == [
            {"sha256": hashlib.sha256(inline.encode()).hexdigest(), "origin": {"type": "inline"}}
        ]
        assert inline not in str(scan)
        scan_url = prefix + f"/yara-scans/{run['id']}"
        matches = (
            client.get(scan_url + "/matches", params={"offset": 1, "limit": 1})
            .raise_for_status()
            .json()
        )
        assert matches["count"] == 2
        assert matches["rows"] == [
            {"row_id": 2, "values": {"Rule": "TestRule", "Address": "0x20", "Value": "192.0.2.2"}}
        ]
        assert (
            b"TestRule,0x10,192.0.2.1"
            in client.get(scan_url + "/download").raise_for_status().content
        )
        pivot = {
            "source_id": source_id,
            "run_id": run["id"],
            "plugin_id": matches["plugin_id"],
            "attempt": matches["attempt"],
            "row_id": 2,
            "column": "Value",
        }
        assert client.post(prefix + "/indicators", json={**pivot, "attempt": 2}).status_code == 404
        assert (
            client.post(prefix + "/indicators", json={**pivot, "source_id": unrelated}).status_code
            == 404
        )
        assert (
            client.post(prefix + "/indicators", json={**pivot, "value": "192.0.2.9"}).status_code
            == 400
        )
        ioc = client.post(prefix + "/indicators", json=pivot).raise_for_status().json()
        assert ioc["value"] == "192.0.2.2"
        [observation] = ioc["observations"]
        assert observation["memory"]["sha256"] == run["results"][0]["sha256"]
        assert observation["memory"]["row_id"] == 2
