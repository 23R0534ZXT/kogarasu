import hashlib
import json
import sys
from importlib import import_module

import pytest

from fireblade.core.case_workspace import add_ioc, load
from fireblade.core.ioc_hunt import indicator


@pytest.fixture
def artifacts_module():
    try:
        return import_module("fireblade.web.memory_artifacts")
    except ModuleNotFoundError as error:
        if error.name != "fireblade.web.memory_artifacts":
            raise
        pytest.fail("The case-local memory artifacts module is missing")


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


def test_yara_without_worker_reports_unavailable_without_compiling(tmp_path, artifacts_module):
    artifacts = artifacts_module.MemoryArtifacts(tmp_path)
    record = artifacts.save_rules("Uncompiled", "rule Example { condition: true }")
    assert record["validation"] == "unavailable"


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
