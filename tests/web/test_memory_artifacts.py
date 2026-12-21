import csv
import hashlib
import json
import os
import sys
from importlib import import_module
from io import BytesIO
from zipfile import ZipFile

import httpx
import pytest
from _host_requirements import requires_posix_host_store

from fireblade.core.case_workspace import add_ioc, load
from fireblade.core.ioc_hunt import indicator

requires_host_storage = pytest.mark.skipif(
    os.name != "posix", reason="The YARA catalog uses POSIX storage"
)


@pytest.fixture
def artifacts_module():
    try:
        return import_module("fireblade.web.memory_artifacts")
    except ModuleNotFoundError as error:
        if error.name != "fireblade.web.memory_artifacts":
            raise
        pytest.fail("The case-local memory artifacts module is missing")


@requires_host_storage
def test_yara_rule_revision_survives_edit_and_reopen(tmp_path, artifacts_module):
    store = artifacts_module.MemoryArtifacts(tmp_path)
    first = "rule Example { condition: true }\n"
    second = "rule Example { condition: false }\n"
    entry = store.import_rules("example.yara", first.encode())
    updated = store.save_rules("Renamed", second, entry["id"])

    reopened = artifacts_module.MemoryArtifacts(tmp_path)
    assert reopened.list_rules() == [updated]
    assert updated["sha256"] == hashlib.sha256(second.encode()).hexdigest()
    assert reopened.export_rules(entry["id"]) == second
    assert reopened.export_rules(entry["id"], sha256=entry["sha256"]) == first
    assert reopened.delete_rules(entry["id"])
    assert store.list_rules() == []


@requires_host_storage
def test_yara_export_and_run_selection_check_source_against_recorded_digest(
    tmp_path, artifacts_module
):
    store = artifacts_module.MemoryArtifacts(tmp_path)
    entry = store.save_rules("Sample", "rule Example { condition: true }")
    catalog = json.loads(store.path.read_text())
    catalog["sources"][entry["sha256"]] = "rule Example { condition: false }"
    store.path.write_text(json.dumps(catalog))

    with pytest.raises(ValueError, match="SHA-256"):
        store.export_rules(entry["id"])
    with pytest.raises(ValueError, match="SHA-256"):
        store.expand_rules([entry["id"]])


@requires_host_storage
def test_yara_catalog_does_not_follow_links_to_another_case(tmp_path, artifacts_module):
    original = artifacts_module.MemoryArtifacts(tmp_path / "case-a")
    saved = original.save_rules("Sample", "rule Example { condition: true }")
    other = artifacts_module.MemoryArtifacts(tmp_path / "case-b")
    other.path.parent.parent.mkdir()
    other.path.parent.symlink_to(original.path.parent, target_is_directory=True)

    with pytest.raises(ValueError, match="link"):
        other.list_rules()
    with pytest.raises(ValueError, match="link"):
        other.save_rules("Injected", "rule Example { condition: false }")
    assert original.list_rules() == [saved]


@requires_host_storage
def test_yara_set_pins_member_revisions_and_deduplicates_content(tmp_path, artifacts_module):
    store = artifacts_module.MemoryArtifacts(tmp_path)
    original = "rule Example { condition: true }"
    first = store.save_rules("First", original)
    duplicate = store.save_rules("Duplicate", original)
    group = store.save_rule_set("Baseline", [first["id"], duplicate["id"]])
    newer = store.save_rules("First", "rule Example { condition: false }", first["id"])
    assert [item["text"] for item in store.expand_rules(set_ids=[group["id"]])] == [original]

    revised = store.save_rule_set("Baseline", [first["id"]], group["id"])
    assert group["sha256"] != revised["sha256"]
    assert store.expand_rules(set_ids=[group["id"]])[0]["sha256"] == newer["sha256"]
    assert (
        store.expand_rules(set_ids=[group["id"]], set_revisions={group["id"]: group["sha256"]})[0][
            "sha256"
        ]
        == first["sha256"]
    )
    assert store.list_rule_sets() == [revised]
    assert store.delete_rule_set(group["id"])
    assert store.list_rule_sets() == []


@requires_host_storage
def test_yara_set_copy_and_export_use_pinned_members_after_removal(tmp_path, artifacts_module):
    store = artifacts_module.MemoryArtifacts(tmp_path)
    rule = store.save_rules("Sample", "rule Example { condition: true }")
    copied = store.copy_rules(rule["id"], "Sample copy")
    group = store.save_rule_set("Sample set", [rule["id"], copied["id"]])
    store.delete_rules(rule["id"])
    store.delete_rules(copied["id"])
    copied_set = store.copy_rule_set(group["id"], "Set copy")
    assert copied_set["id"] != group["id"]
    assert copied_set["sha256"] == group["sha256"]
    assert store.export_rule_set(copied_set["id"]) == "rule Example { condition: true }"


@requires_host_storage
def test_yara_external_include_and_disabled_rules_are_rejected(tmp_path, artifacts_module):
    store = artifacts_module.MemoryArtifacts(tmp_path)
    with pytest.raises(ValueError, match="include"):
        store.save_rules("External", 'include "elsewhere.yar"\nrule Test { condition: true }')
    entry = store.save_rules(
        "Contains literal", '/* include "example.yar" */\nrule Test { condition: true }'
    )
    store.save_rules("Disabled", store.export_rules(entry["id"]), entry["id"], enabled=False)
    with pytest.raises(ValueError, match="disabled"):
        store.expand_rules([entry["id"]])
    with pytest.raises(ValueError, match="disabled"):
        store.save_rule_set("Disabled", [entry["id"]])


@requires_host_storage
def test_yara_compiler_accepts_valid_rules_and_leaves_catalog_unchanged_on_invalid_input(
    tmp_path, artifacts_module
):
    yara = pytest.importorskip("yara")

    def compiler(text):
        try:
            yara.compile(source=text, includes=False)
        except yara.Error as error:
            raise ValueError(str(error)) from error

    store = artifacts_module.MemoryArtifacts(tmp_path, yara_compiler=compiler)
    source = 'rule Example { strings: $text = /include "literal"/ condition: $text }'
    rule = store.save_rules("Example", source)
    assert rule["validation"] == "compiled"
    with pytest.raises(ValueError):
        store.save_rules("Invalid", "rule Example { condition: }", rule["id"])
    assert store.list_rules() == [rule]


@requires_host_storage
def test_yara_without_worker_reports_unavailable_without_compiling(tmp_path, artifacts_module):
    artifacts = artifacts_module.MemoryArtifacts(tmp_path)
    record = artifacts.save_rules("Uncompiled", "rule Example { condition: true }")
    assert record["validation"] == "unavailable"


@requires_host_storage
def test_github_repository_import_pins_rule_content_and_member_provenance(
    tmp_path, artifacts_module
):
    archive = BytesIO()
    with ZipFile(archive, "w") as package:
        package.writestr("test-head/rules/fixture.yar", "rule Example { condition: true }")
        package.writestr("test-head/rules/external.yar", 'include "elsewhere.yar"')
        package.writestr("test-head/readme.txt", "Not a YARA rule")
        package.comment = b"f" * 40

    def response(request):
        assert str(request.url) == "https://codeload.github.com/Example/test/zip/HEAD"
        assert "authorization" not in request.headers
        return httpx.Response(200, content=archive.getvalue())

    store = artifacts_module.MemoryArtifacts(tmp_path, yara_compiler=lambda text: True)
    with httpx.Client(transport=httpx.MockTransport(response)) as client:
        result = store.import_github("https://github.com/Example/test", client=client)
    [rule] = result["rules"]
    assert rule["origin"] == {
        "type": "github",
        "url": "https://github.com/Example/test",
        "member": "rules/fixture.yar",
        "commit": "f" * 40,
    }
    assert result["set"]["origin"]["url"] == rule["origin"]["url"]
    assert [item["member"] for item in result["skipped"]] == ["rules/external.yar"]
    assert store.export_rule_set(result["set"]["id"]) == "rule Example { condition: true }"
    assert store.list_rules() == [rule]


@requires_host_storage
def test_github_import_refuses_offline_unapproved_origins_and_redirects(
    tmp_path, artifacts_module, monkeypatch
):
    store = artifacts_module.MemoryArtifacts(tmp_path)
    seen = []

    def response(request):
        seen.append(str(request.url))
        return httpx.Response(302, headers={"Location": "https://example.test/other.yar"})

    with httpx.Client(transport=httpx.MockTransport(response), follow_redirects=True) as client:
        monkeypatch.setenv("FIREBLADE_OFFLINE", "yes")
        with pytest.raises(artifacts_module.YaraSourceUnavailable, match="offline"):
            store.import_github("https://github.com/Example/test", client=client)
        monkeypatch.setenv("FIREBLADE_OFFLINE", "")
        for url in (
            "http://github.com/Example/test",
            "https://github.com@127.0.0.1/Example/test",
            "https://github.com/Example/test?token=forbidden",
            "https://github.com/Example/test/blob/main/../bad.yar",
        ):
            with pytest.raises(ValueError):
                store.import_github(url, client=client)
        assert seen == []
        with pytest.raises(artifacts_module.YaraSourceUnavailable, match="redirect"):
            store.import_github(
                "https://github.com/Example/test/blob/main/example.yara", client=client
            )
    assert seen == ["https://raw.githubusercontent.com/Example/test/main/example.yara"]
    assert store.list_rules() == []


@requires_host_storage
def test_github_import_uses_the_hosts_configured_connection(
    artifacts_module, tmp_path, monkeypatch
):
    import httpx

    monkeypatch.delenv("FIREBLADE_OFFLINE", raising=False)
    native_client = httpx.Client
    origin = "https://github.com/VirusTotal/yara/blob/" + "7" * 40 + "/tests/data/baz.yar"

    def public_fixture(request):
        assert request.url.host == "raw.githubusercontent.com"
        return httpx.Response(200, content=b"rule baz { condition: true }")

    def configured_client(*args, **kwargs):
        assert kwargs.get("trust_env", True), (
            "use the Host's configured proxy and certificate bundle"
        )
        return native_client(*args, transport=httpx.MockTransport(public_fixture), **kwargs)

    monkeypatch.setattr(artifacts_module.httpx, "Client", configured_client)
    store = artifacts_module.MemoryArtifacts(tmp_path)
    result = store.import_github(origin)
    assert result["rules"][0]["origin"]["url"] == origin


@requires_host_storage
def test_github_rule_zip_bounds_the_entire_directory_before_import(
    tmp_path, artifacts_module, monkeypatch
):
    monkeypatch.setattr(artifacts_module, "MAX_GITHUB_ARCHIVE_MEMBERS", 2)
    archive = BytesIO()
    with ZipFile(archive, "w") as package:
        package.writestr("test-head/default.yar", "rule Example { condition: true }")
        package.writestr("test-head/copying.txt", "example")
        package.writestr("test-head/readme.txt", "example")
    transport = httpx.MockTransport(lambda _: httpx.Response(200, content=archive.getvalue()))
    store = artifacts_module.MemoryArtifacts(tmp_path)
    with httpx.Client(transport=transport) as client, pytest.raises(ValueError, match="metadata"):
        store.import_github("https://github.com/Test/rules", client=client)
    assert store.list_rules() == []


@requires_posix_host_store
def test_github_import_limits_a_pinned_tree_to_its_path_components(tmp_path, artifacts_module):
    anchor = "f" * 40
    url = f"https://github.com/Example/test/tree/{anchor}/tests/data"
    archive = BytesIO()
    with ZipFile(archive, "w") as package:
        package.writestr("test-head/tests/data/fixture.yar", "rule Fixture { condition: true }")
        package.writestr("test-head/tests/data-old/other.yar", "rule Wrong { condition: true }")
        package.writestr("test-head/example.yar", "rule Example { condition: true }")
        package.comment = anchor.encode()

    def response(request):
        assert str(request.url) == f"https://codeload.github.com/Example/test/zip/{anchor}"
        return httpx.Response(200, content=archive.getvalue())

    validated = []
    store = artifacts_module.MemoryArtifacts(tmp_path, yara_compiler=validated.append)
    with httpx.Client(transport=httpx.MockTransport(response)) as client:
        result = store.import_github(url, client=client)
    [rule] = result["rules"]
    assert validated == ["rule Fixture { condition: true }"]
    assert rule["origin"] == {
        "type": "github",
        "url": url,
        "member": "tests/data/fixture.yar",
        "commit": anchor,
    }
    assert result["set"]["origin"] == {"type": "github", "url": url, "commit": anchor}
    assert result["skipped"] == []


@requires_posix_host_store
def test_github_pinned_tree_rejects_a_zip_with_different_commit(tmp_path, artifacts_module):
    archive = BytesIO()
    with ZipFile(archive, "w") as package:
        package.writestr("test-head/tests/data/fixture.yar", "rule Fixture { condition: true }")
        package.comment = b"a" * 40
    store = artifacts_module.MemoryArtifacts(tmp_path)
    url = f"https://github.com/Example/test/tree/{'b' * 40}/tests/data"
    transport = httpx.MockTransport(lambda _: httpx.Response(200, content=archive.getvalue()))
    with httpx.Client(transport=transport) as client, pytest.raises(ValueError, match="commit"):
        store.import_github(url, client=client)
    assert store.list_rules() == store.list_rule_sets() == []


def test_yara_scan_summary_excludes_untrusted_legacy_metadata(artifacts_module):
    versions = [
        {
            "sha256": "a" * 64,
            "text": "rule text",
            "origin": {
                "type": "github",
                "url": "https://github.com/Test/rules?token=private",
                "access_token": "private",
            },
        }
    ]
    payload = artifacts_module.yara_scan_summary(
        {
            "request": {"options": {"rule_versions": versions}},
            "results": [{"row_count": 2}],
        }
    )
    assert payload["rule_versions"] == [{"sha256": "a" * 64}]
    assert payload["count"] == 2


@requires_host_storage
def test_yara_scan_request_keeps_group_version_and_relative_rule_text(tmp_path, artifacts_module):
    store = artifacts_module.MemoryArtifacts(tmp_path)
    initial = "rule Example { condition: true }"
    rule = store.save_rules("Sample", initial)
    group = store.save_rule_set("Baseline", [rule["id"]])
    store.save_rules("Latest", "rule Example { condition: false }", rule["id"])

    request = store.yara_run_options({"scope": "process", "pid": [42], "set_ids": [group["id"]]})
    assert request["rules_text"] == initial
    assert request["pid"] == [42]
    assert request["rule_versions"] == [
        {"id": rule["id"], "name": "Sample", "sha256": rule["sha256"]}
    ]
    assert request["rule_set_versions"] == [
        {"id": group["id"], "name": "Baseline", "sha256": group["sha256"]}
    ]
    with pytest.raises(ValueError, match="one source"):
        store.yara_run_options({"rules_text": initial, "set_ids": [group["id"]]})


def test_yara_and_ioc_csv_pivots_use_the_callers_verified_stream(artifacts_module):
    verified = BytesIO(b"Rule,Value\nFixture,192.0.2.1\nFixture,192.0.2.2\n")
    matches = artifacts_module.yara_matches(verified, 1, 1)
    assert matches["rows"] == [{"row_id": 2, "values": {"Rule": "Fixture", "Value": "192.0.2.2"}}]
    assert not verified.closed
    verified.seek(0)
    assert artifacts_module.read_memory_cell(verified, 2, "Value") == "192.0.2.2"
    assert not verified.closed


@requires_host_storage
def test_yara_validation_worker_does_not_inherit_secret_environment(
    tmp_path, artifacts_module, monkeypatch
):
    monkeypatch.setenv("MEMORY_TEST_SECRET", "private")
    script = (
        "import os, sys\n"
        "assert 'MEMORY_TEST_SECRET' not in os.environ\n"
        "assert sys.argv[1] == 'validate-yara'\n"
        "sys.exit(0 if sys.stdin.read() == 'rule Example { condition: true }' else 3)\n"
    )
    compiler = artifacts_module.worker_yara_compiler([sys.executable, "-c", script])
    artifacts = artifacts_module.MemoryArtifacts(tmp_path, yara_compiler=compiler)
    saved = artifacts.save_rules("Example", "rule Example { condition: true }")
    assert saved["validation"] == "compiled"
    with pytest.raises(artifacts_module.YaraCompilerUnavailable, match="unavailable"):
        artifacts.save_rules("Example", "rule Example { condition: false }", saved["id"])
    assert artifacts.list_rules() == [saved]


def test_explore_preserves_process_identity_when_pid_is_reused(tmp_path, artifacts_module):
    result = tmp_path / "processes.csv"
    result.write_text(
        "PID,PPID,ImageFileName,Offset(V),CreateTime,ExitTime,__path,__parent_path\n"
        "100,0,first.exe,0x8000000000000010,2024-01-02T00:00:00Z,2024-01-02T01:00:00Z,0,\n"
        "100,0,second.exe,0x8000000000000020,2024-01-02T02:00:00Z,,1,\n"
        "200,100,child.exe,0x8000000000000021,2024-01-02T03:00:00Z,,2,\n"
        "300,100,orphan.exe,0x8000000000000022,,,3,\n"
        "400,999,missing.exe,0x8000000000000023,,,4,\n",
        encoding="utf-8",
    )
    graph = artifacts_module.process_graph(result, "capture-a", run_id="run-1", plugin="PsList")
    nodes = {item["name"]: item for item in graph["nodes"]}
    assert len({node["id"] for node in nodes.values()}) == 5
    assert nodes["second.exe"]["offset"] == "0x8000000000000020"
    assert nodes["second.exe"]["layer"] == "virtual"
    assert nodes["child.exe"]["rows"] == [
        {"run_id": "run-1", "plugin": "PsList", "row": 2, "path": "2"}
    ]
    assert graph["edges"] == [
        {"source": nodes["second.exe"]["id"], "target": nodes["child.exe"]["id"], "type": "parent"}
    ]
    assert nodes["orphan.exe"]["parent_status"] == "ambiguous"
    assert nodes["missing.exe"]["parent_status"] == "missing"
    assert (
        artifacts_module.process_graph(result, "capture-b")["nodes"][0]["id"]
        != nodes["first.exe"]["id"]
    )


def test_explore_uses_treegrid_parent_path_and_distinguishes_layers(tmp_path, artifacts_module):
    result = tmp_path / "tree.csv"
    result.write_text(
        "PID,PPID,COMM,OFFSET (V),Layer,__path,__parent_path\n"
        "6,0,parent-kernel,0x100,kernel,0,\n"
        "6,0,other-kernel,0x200,kernel,1,\n"
        "6,0,parent-physical,0x100,physical,2,\n"
        "8,6,child,0x300,kernel,0|0,0\n"
        "9,6,cross-layer,0x300,user,2|0,2\n",
        encoding="utf-8",
    )
    graph = artifacts_module.process_graph(result, "capture-a")
    nodes = {item["name"]: item for item in graph["nodes"]}
    assert nodes["parent-kernel"]["id"] != nodes["parent-physical"]["id"]
    assert graph["edges"] == [
        {"source": nodes["parent-kernel"]["id"], "target": nodes["child"]["id"], "type": "parent"}
    ]
    assert nodes["cross-layer"]["parent_status"] == "missing"


def _result(module, folder, plugin, contents, *, attempt=1, index=2):
    filename = folder / f"result-{index}-{attempt}.csv"
    filename.write_text(contents, encoding="utf-8")
    return module.ExploreResult(
        plugin,
        filename,
        attempt=attempt,
        recorded_path=f"analyses/{filename.name}",
        analysis_index=index,
    )


def test_explore_preserves_the_pstree_parent_claim_when_times_conflict(tmp_path, artifacts_module):
    pstree = "volatility3.plugins.windows.pstree.PsTree"
    header = "PID,PPID,ImageFileName,Offset(V),CreateTime,ExitTime"
    tree = _result(
        artifacts_module,
        tmp_path,
        pstree,
        header + ",__path,__parent_path\n"
        "4,0,System,0x840f65d02080,2025-03-06T17:48:02+00:00,,0,\n"
        "72,4,Registry,0x840f65d0f080,2025-03-06T17:47:55+00:00,,1|0,1\n"
        "4,0,System,0x840f65d02080,2025-03-06T17:48:02+00:00,,1,\n",
        attempt=2,
        index=7,
    )
    other = _result(
        artifacts_module,
        tmp_path,
        "volatility3.plugins.windows.pslist.PsList",
        header + "\n"
        "4,0,Reused,0x8000,2025-03-06T17:47:00+00:00,\n"
        "72,4,Registry,0x840f65d0f080,2025-03-06T17:47:55+00:00,\n",
    )

    for results in ([tree], [other, tree]):
        graph = artifacts_module.explore_graph(results, "capture", case_id="case-1", run_id="run-1")
        child = next(node for node in graph["nodes"] if node["pid"] == 72)
        assert graph["edges"] == []
        assert child["parent_status"] == "unresolved_time"
        assert child["reported_parent"] == {
            "pid": 4,
            "name": "System",
            "reference": {
                "case_id": "case-1",
                "source_id": "capture",
                "run_id": "run-1",
                "plugin": pstree,
                "attempt": 2,
                "recorded_path": tree.recorded_path,
                "analysis_index": 7,
                "row": 2,
                "row_id": 3,
                "path": "1",
            },
        }


@pytest.mark.parametrize("has_paths", [False, True])
def test_explore_pstree_preserves_missing_and_ambiguous_parents_without_a_claim(
    tmp_path, artifacts_module, has_paths
):
    rows = [
        ("4,0,System,0x20,2025-03-06T17:48:02+00:00", "0,"),
        ("4,0,System,0x21,2025-03-06T17:49:02+00:00", "1,"),
        ("72,4,Registry,0x30,2025-03-06T17:47:55+00:00", "2|0,2"),
        ("91,4,UnknownStart,0x40,", "3,"),
        ("92,5,Orphan,0x50,", "4,"),
    ]
    result = _result(
        artifacts_module,
        tmp_path,
        "volatility3.plugins.windows.pstree.PsTree",
        "PID,PPID,ImageFileName,Offset(V),CreateTime"
        + (",__path,__parent_path" if has_paths else "")
        + "\n"
        + "\n".join(f"{record},{paths}" if has_paths else record for record, paths in rows)
        + "\n",
    )
    graph = artifacts_module.explore_graph([result], "capture", case_id="case-1", run_id="run-1")
    nodes = {node["pid"]: node for node in graph["nodes"]}
    assert graph["edges"] == []
    assert {pid: nodes[pid]["parent_status"] for pid in (72, 91, 92)} == {
        72: "missing",
        91: "ambiguous",
        92: "missing",
    }
    assert all("reported_parent" not in node for node in graph["nodes"])


def test_explore_windows_uses_lifetime_and_source_pivots_for_socket_relationships(
    tmp_path, artifacts_module
):
    windows = "volatility3.plugins.windows."
    results = [
        _result(
            artifacts_module,
            tmp_path,
            windows + "pslist.PsList",
            (
                "PID,PPID,ImageFileName,Offset(V),CreateTime,ExitTime,__path,__parent_path\n"
                "41,0,reused.exe,0x100,2024-01-02T00:00:00Z,2024-01-02T01:00:00Z,0,\n"
                "41,0,reused.exe,0x200,2024-01-02T03:00:00Z,,1,\n"
            ),
        ),
        _result(
            artifacts_module,
            tmp_path,
            windows + "pstree.PsTree",
            (
                "PID,PPID,ImageFileName,Offset(V),CreateTime,ExitTime,__path,__parent_path\n"
                "41,0,reused.exe,0x200,2024-01-02T03:00:00Z,,0,\n"
                "42,41,child.exe,0x300,2024-01-02T04:00:00Z,,0|0,0\n"
            ),
            index=3,
        ),
        _result(
            artifacts_module,
            tmp_path,
            windows + "netscan.NetScan",
            (
                "Offset,Proto,LocalAddr,LocalPort,ForeignAddr,ForeignPort,State,PID,Owner,Created,__path\n"
                "0x100,TCPv4,192.0.2.1,443,198.51.100.31,5000,ESTABLISHED,41,reused.exe,2024-01-02T00:45:00Z,4\n"
                "0x500,TCPv4,192.0.2.1,443,198.51.100.32,5000,ESTABLISHED,41,reused.exe,,5\n"
            ),
            attempt=2,
            index=4,
        ),
        _result(
            artifacts_module,
            tmp_path,
            windows + "dlllist.DllList",
            (
                "PID,Process,Base,Name,Path,LoadTime,__path\n"
                "42,child.exe,0x100,library.dll,C:\\Test\\library.dll,,6\n"
                "41,reused.exe,0x101,reused.dll,C:\\Test\\reused.dll,2024-01-02T03:30:00Z,7\n"
            ),
            index=5,
        ),
    ]
    graph = artifacts_module.explore_graph(results, "capture", case_id="case-1", run_id="run-1")
    nodes = {item["offset"]: item for item in graph["nodes"]}
    socket_a, socket_b = [item for item in graph["entities"] if item["kind"] == "socket"]
    module, reused_module = [item for item in graph["entities"] if item["kind"] == "module"]
    assert len(nodes) == 3
    assert len(nodes["0x200"]["rows"]) == 2
    assert graph["edges"] == [
        {"source": nodes["0x200"]["id"], "target": nodes["0x300"]["id"], "type": "parent"}
    ]
    assert {item["target"]: item for item in graph["relationships"]} == {
        socket_a["id"]: {
            "source": nodes["0x100"]["id"],
            "target": socket_a["id"],
            "type": "owns",
            "basis": "pid-name-and-time",
        },
        module["id"]: {
            "source": nodes["0x300"]["id"],
            "target": module["id"],
            "type": "loads",
            "basis": "pid-and-name",
        },
        reused_module["id"]: {
            "source": nodes["0x200"]["id"],
            "target": reused_module["id"],
            "type": "loads",
            "basis": "pid-name-and-time",
        },
    }
    assert socket_b["process_status"] == "ambiguous"
    assert socket_a["rows"] == [
        {
            "case_id": "case-1",
            "source_id": "capture",
            "run_id": "run-1",
            "plugin": windows + "netscan.NetScan",
            "attempt": 2,
            "recorded_path": "analyses/result-4-2.csv",
            "analysis_index": 4,
            "row": 0,
            "row_id": 1,
            "path": "4",
        }
    ]
    assert graph["categories"] == {"process": 3, "socket": 2, "module": 2, "file": 0, "context": 0}


def test_explore_linux_shows_files_libraries_and_process_context(tmp_path, artifacts_module):
    linux = "volatility3.plugins.linux."
    results = [
        _result(
            artifacts_module,
            tmp_path,
            linux + "pslist.PsList",
            ("OFFSET (V),PID,PPID,COMM,__path\n0x100,15,0,sample,0\n"),
        ),
        _result(
            artifacts_module,
            tmp_path,
            linux + "lsof.Lsof",
            (
                "PID,TID,Process,FD,Path,Changed,__path\n15,15,sample,2,/tmp/report.log,2001-01-01T00:00:00Z,0\n"
            ),
            index=3,
        ),
        _result(
            artifacts_module,
            tmp_path,
            linux + "library_list.LibraryList",
            ("Name,Pid,LoadAddress,Path,__path\nsample,15,0x100,/usr/lib/sample.so,0\n"),
            index=4,
        ),
        _result(
            artifacts_module,
            tmp_path,
            linux + "sockstat.Sockstat",
            (
                "NetNS,Process Name,PID,Sock Offset,Source Addr,Source Port,Destination Addr,Destination Port,__path\n"
                "1,sample,15,0x100,192.0.2.1,5000,198.51.100.1,80,0\n"
            ),
            index=5,
        ),
        _result(
            artifacts_module,
            tmp_path,
            linux + "psaux.PsAux",
            ("PID,PPID,COMM,ARGS,__path\n15,0,sample,/usr/bin/sample --readonly,0\n"),
            index=6,
        ),
        _result(
            artifacts_module,
            tmp_path,
            linux + "capabilities.Capabilities",
            ("PID,Capability,__path\n15,CAP_CHOWN,0\n"),
            index=7,
        ),
    ]
    graph = artifacts_module.explore_graph(results, "capture", case_id="case-1", run_id="run-1")
    items = {item["rows"][0]["plugin"].split(".")[-2]: item for item in graph["entities"]}
    assert items["lsof"]["fields"]["Path"] == "/tmp/report.log"
    assert items["library_list"]["fields"]["Path"] == "/usr/lib/sample.so"
    assert items["sockstat"]["fields"]["Destination Addr"] == "198.51.100.1"
    assert items["psaux"]["fields"]["ARGS"] == "/usr/bin/sample --readonly"
    assert items["capabilities"]["process_status"] == "unverified"
    assert {edge["target"] for edge in graph["relationships"]} == {
        item["id"] for item in items.values() if item["process_status"] == "linked"
    }
    assert len(graph["relationships"]) == 4


def test_explore_bounded_response_keeps_original_row_pivots(
    tmp_path, artifacts_module, monkeypatch
):
    monkeypatch.setattr(artifacts_module, "MAX_EXPLORE_RESPONSE_BYTES", 1500)
    result = _result(
        artifacts_module,
        tmp_path,
        "windows.filescan.FileScan",
        (
            "Offset,Name,__path\n"
            + "".join(f"{idx},C:\\Report-{idx:03d}.txt,{idx}\n" for idx in range(50))
        ),
    )
    graph = artifacts_module.explore_graph([result], "capture", case_id="case-1", run_id="run-1")
    assert graph["truncated"] is True
    assert 0 < len(graph["entities"]) < 50
    assert len(json.dumps(graph, separators=(",", ":")).encode()) <= 1500
    assert graph["entities"][0]["rows"][0]["row_id"] == 1


def test_explore_previews_large_cells_from_published_csv(tmp_path, artifacts_module):
    result = _result(
        artifacts_module,
        tmp_path,
        "windows.cmdline.CmdLine",
        ("PID,Process,Args,__path\n42,sample," + "x" * (200 * 1024) + ",0\n"),
    )
    previous_limit = csv.field_size_limit(128 * 1024)
    try:
        graph = artifacts_module.explore_graph(
            [result], "capture", case_id="case-1", run_id="run-1"
        )
    finally:
        csv.field_size_limit(previous_limit)
    assert graph["entities"][0]["fields"]["Args"] == "x" * 256
    assert graph["entities"][0]["rows"][0]["row_id"] == 1


def test_explore_does_not_count_linux_tasks_as_separate_processes(tmp_path, artifacts_module):
    result = _result(
        artifacts_module,
        tmp_path,
        "linux.pslist.PsList",
        ("OFFSET (V),PID,TID,PPID,COMM,__path\n0x100,15,15,0,sample,0\n0x200,15,16,15,worker,1\n"),
    )
    graph = artifacts_module.explore_graph([result], "capture", case_id="case-1", run_id="run-1")
    assert [node["name"] for node in graph["nodes"]] == ["sample"]
    assert graph["edges"] == []


def test_explore_keeps_same_offset_in_different_layers_distinct(tmp_path, artifacts_module):
    results = [
        _result(
            artifacts_module,
            tmp_path,
            "windows.pslist.PsList",
            "PID,ImageFileName,Offset(V)\n42,sample,0x100\n",
        ),
        _result(
            artifacts_module,
            tmp_path,
            "windows.psscan.PsScan",
            "PID,ImageFileName,Offset(P)\n42,sample,0x100\n",
            index=3,
        ),
        _result(
            artifacts_module,
            tmp_path,
            "windows.handles.Handles",
            (
                "PID,Process,Process Offset(P),Offset,Type,Name\n"
                "42,sample,0x100,0x200,File,sample.txt\n"
                "42,sample,,0x300,Key,Registry object\n"
            ),
            index=4,
        ),
    ]
    graph = artifacts_module.explore_graph(results, "capture", case_id="case-1", run_id="run-1")
    nodes = {node["layer"]: node for node in graph["nodes"]}
    file_entry, registry_entry = graph["entities"]
    assert nodes.keys() == {"virtual", "physical"}
    assert file_entry["kind"] == "file"
    assert registry_entry["kind"] == "context"
    assert registry_entry["process_status"] == "ambiguous"
    assert graph["relationships"] == [
        {
            "source": nodes["physical"]["id"],
            "target": file_entry["id"],
            "type": "references",
            "basis": "process-offset",
        }
    ]


def test_explore_keeps_physical_and_virtual_addresses_in_a_shared_named_layer_distinct(
    tmp_path, artifacts_module
):
    results = [
        _result(
            artifacts_module,
            tmp_path,
            "windows.pslist.PsList",
            "PID,ImageFileName,Offset(V),Layer\n42,sample,0x100,kernel\n",
        ),
        _result(
            artifacts_module,
            tmp_path,
            "windows.psscan.PsScan",
            "PID,ImageFileName,Offset(P),Layer\n42,sample,0x100,kernel\n",
            index=3,
        ),
        _result(
            artifacts_module,
            tmp_path,
            "windows.handles.Handles",
            (
                "PID,Process,Process Offset(P),Process Layer,Type,Name\n"
                "42,sample,0x100,kernel,File,sample.txt\n"
            ),
            index=4,
        ),
    ]
    graph = artifacts_module.explore_graph(results, "capture", case_id="case-1", run_id="run-1")
    nodes = {node["address_space"]: node for node in graph["nodes"]}
    item = graph["entities"][0]
    assert nodes.keys() == {"virtual", "physical"}
    assert graph["relationships"] == [
        {
            "source": nodes["physical"]["id"],
            "target": item["id"],
            "type": "references",
            "basis": "process-offset",
        }
    ]


def test_stix_bundle_reuses_tracked_ioc_identifiers_and_carries_case_reference(
    tmp_path, artifacts_module
):
    stored = add_ioc(tmp_path, "2001:DB8::5", label="Documentation IPv6")
    bundle = artifacts_module.stix_bundle(load(tmp_path)["iocs"], case_id="case-123")
    item = bundle["objects"][0]
    assert bundle["type"] == "bundle"
    assert item["id"].split("--")[1].replace("-", "") == stored["id"]
    assert item["spec_version"] == "2.1"
    assert item["pattern"] == "[ipv6-addr:value = '2001:db8::5']"
    assert item["external_references"] == [{"source_name": "Kogarasu", "external_id": "case-123"}]
    assert item["name"] == "Documentation IPv6"


def test_stix_bundle_escapes_literals_and_deduplicates_patterns(artifacts_module):
    items = [
        indicator("192.0.2.5"),
        indicator("*.example.test"),
        indicator("https://example.test/it\\'s", "url"),
        indicator("9" * 128),
        indicator("192.0.2.5"),
    ]
    bundle = artifacts_module.stix_bundle(
        items, case_id="case-123", created_at="2024-01-02T03:04:05Z"
    )
    assert [item["pattern"] for item in bundle["objects"]] == [
        "[ipv4-addr:value = '192.0.2.5']",
        r"[domain-name:value MATCHES '^.+\\.example\\.test$']",
        r"[url:value = 'https://example.test/it\\\'s']",
        "[file:hashes.'SHA-512' = '" + "9" * 128 + "']",
    ]
    assert {item["valid_from"] for item in bundle["objects"]} == {"2024-01-02T03:04:05.000Z"}


def test_stix_bundle_is_readable_by_a_stix_21_consumer(artifacts_module):
    stix2 = pytest.importorskip("stix2")
    bundle = artifacts_module.stix_bundle(
        [
            indicator("*.example.test"),
            indicator("9" * 128),
            indicator("https://example.test/it\\'s", "url"),
        ],
        case_id="case-123",
    )
    assert len(stix2.parse(bundle, version="2.1").objects) == 3


def test_stix_exports_declared_observables_with_stix_21_object_properties(
    tmp_path, artifacts_module
):
    values = {
        "file-path": r"C:\Test\it's.exe",
        "process-name": "sample.exe",
        "process-cmdline": r'"C:\Test\sample.exe" --inspect',
        "mac-addr": "AA-BB-CC-00-11-22",
        "mutex": r"Global\test-mutex",
        "windows-registry-key": r"HKLM\Software\Test",
        "network-traffic": "443",
        "x509-certificate": "b" * 40,
    }
    for kind, value in values.items():
        add_ioc(tmp_path, value, kind, label=kind)
    bundle = artifacts_module.stix_bundle(load(tmp_path)["iocs"], case_id="case-123")
    patterns = {item["name"]: item["pattern"] for item in bundle["objects"]}
    assert patterns == {
        "file-path": r"[file:name = 'it\'s.exe' AND file:parent_directory_ref.path = 'C:\\Test']",
        "process-name": "[process:image_ref.name = 'sample.exe']",
        "process-cmdline": r"""[process:command_line = '"C:\\Test\\sample.exe" --inspect']""",
        "mac-addr": "[mac-addr:value = 'aa:bb:cc:00:11:22']",
        "mutex": r"[mutex:name = 'Global\\test-mutex']",
        "windows-registry-key": r"[windows-registry-key:key = 'HKEY_LOCAL_MACHINE\\Software\\Test']",
        "network-traffic": "[network-traffic:src_port = 443]",
        "x509-certificate": "[x509-certificate:hashes.'SHA-1' = '" + "b" * 40 + "']",
    }
    reader = pytest.importorskip("stix2")
    assert len(reader.parse(bundle, version="2.1").objects) == len(values)
