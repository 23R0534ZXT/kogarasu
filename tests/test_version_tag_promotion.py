"""Exercise registry promotion with existing, stale version tags."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.skipif(
    sys.platform != "linux" or shutil.which("bash") is None,
    reason="Container promotion exercises its Ubuntu Bash workflow and executable POSIX stubs",
)

ROOT = Path(__file__).resolve().parents[1]
IMAGES = [
    "kogarasu",
    "kogarasu-host",
    "kagarasu",
    "kagarasu-host",
    "kogarasu-driver",
    "kagarasu-driver",
]


@pytest.mark.parametrize("changed_source", [False, True])
def test_version_tags_replace_stale_manifests_only_after_all_sources_match(
    tmp_path, changed_source
):
    workflow = yaml.load(
        (ROOT / ".github/workflows/containers.yml").read_text(), Loader=yaml.BaseLoader
    )
    script = workflow["jobs"]["promote-version"]["steps"][-1]["run"]
    binaries = tmp_path / "bin"
    binaries.mkdir()
    docker = binaries / "docker"
    docker.write_text(
        f"#!{sys.executable}\n"
        + """import json, os, sys
from pathlib import Path
root = Path(os.environ["TEST_PROMOTION_DIR"])
args = sys.argv[1:]
state = json.loads((root / "registry.json").read_text())
if args[:3] == ["buildx", "imagetools", "inspect"]:
    with (root / "inspections.jsonl").open("a", encoding="utf-8") as log:
        log.write(json.dumps(args) + "\\n")
    ref = args[3]
    if "--format" in args:
        commit = "b" * 40 if os.environ["TEST_CHANGED_SOURCE"] == "1" and "/kagarasu-host:" in ref else "a" * 40
        print(json.dumps({"config": {"Labels": {"org.opencontainers.image.revision": commit}}}))
    else:
        print("Digest: " + state[ref])
elif args[:3] == ["buildx", "imagetools", "create"]:
    assert "--prefer-index=false" in args
    target = args[args.index("-t") + 1]
    assert target.endswith(":0.16.7")
    source, digest = args[-1].split("@")
    assert state[source + ":0.16.7-r9"] == digest
    state[target] = digest
    (root / "registry.json").write_text(json.dumps(state))
    with (root / "writes.jsonl").open("a") as log:
        log.write(json.dumps({"target": target, "digest": digest}) + "\\n")
else:
    raise AssertionError(args)
"""
    )
    docker.chmod(0o755)
    registry = "ghcr.io/example"
    state = {}
    for image in IMAGES:
        ref = f"{registry}/{image}"
        state[ref + ":0.16.7"] = "sha256:" + "0" * 64
        state[ref + ":0.16.7-r9"] = "sha256:" + ("2" if image.endswith("driver") else "1") * 64
        state[ref + ":latest"] = state[ref + ":0.16.7-r9"]
    (tmp_path / "registry.json").write_text(json.dumps(state))
    result = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "PATH": f"{binaries}:{os.environ['PATH']}",
            "GITHUB_REPOSITORY_OWNER": "example",
            "REVISION": "0.16.7-r9",
            "SOURCE_COMMIT": "a" * 40,
            "TEST_PROMOTION_DIR": str(tmp_path),
            "TEST_CHANGED_SOURCE": str(int(changed_source)),
        },
        timeout=30,
    )
    actual = json.loads((tmp_path / "registry.json").read_text())
    inspections = tmp_path / "inspections.jsonl"
    assert inspections.is_file(), result.stdout + result.stderr
    inspected_sources = [
        call[3]
        for line in inspections.read_text(encoding="utf-8").splitlines()
        if "--format" in (call := json.loads(line))
    ]
    expected_sources = [f"{registry}/{image}:0.16.7-r9" for image in IMAGES]
    assert inspected_sources == (expected_sources[:4] if changed_source else expected_sources)
    if changed_source:
        assert result.returncode != 0
        assert actual == state
        assert not (tmp_path / "writes.jsonl").exists()
    else:
        assert result.returncode == 0, result.stderr
        writes = [json.loads(line) for line in (tmp_path / "writes.jsonl").read_text().splitlines()]
        assert len(writes) == len(IMAGES)
        for image in IMAGES:
            ref = f"{registry}/{image}"
            assert actual[ref + ":0.16.7"] == state[ref + ":0.16.7-r9"]
            assert actual[ref + ":0.16.7-r9"] == state[ref + ":0.16.7-r9"]
            assert actual[ref + ":latest"] == state[ref + ":latest"]


@pytest.mark.parametrize("outcome", ["commit", "copy fails", "inspect fails"])
def test_qualified_pair_restores_previous_aliases_on_promotion_failure(tmp_path, outcome):
    docker = tmp_path / "docker"
    state_file = tmp_path / "registry.json"
    docker.write_text(
        f"#!{sys.executable}\n"
        + r"""import json, os, sys
from pathlib import Path
path = Path(os.environ["TEST_REGISTRY"])
data = json.loads(path.read_text())
_, _, action, *args = sys.argv[1:]
if action == "inspect":
    ref = args[0]
    if data["outcome"] == "inspect fails" and ref.endswith("/kagarasu-host:latest"):
        sys.exit("registry unavailable")
    if '@' in ref:
        digest = ref.split('@')[1]
    else:
        digest = data["tags"].get(ref)
        if digest is None:
            sys.exit(f"ERROR: {ref}: not found")
    print("Digest: " + digest)
else:
    assert action == "create" and args[:2] == ["--prefer-index=false", "-t"]
    target, source = args[2:]
    digest = source.split('@')[1]
    data["tags"][target] = digest
    data["changes"].append(target)
    path.write_text(json.dumps(data))
    if data["outcome"] == "copy fails" and len(data["changes"]) == 3:
        sys.exit("connection lost after updating a tag")
""",
        encoding="utf-8",
    )
    docker.chmod(0o755)
    registry = "ghcr.io/example"
    base = "sha256:" + "0" * 64
    host = "sha256:" + "1" * 64
    driver = "sha256:" + "2" * 64
    before = {f"{registry}/{image}:latest": base for image in IMAGES}
    state_file.write_text(json.dumps({"outcome": outcome, "tags": before, "changes": []}))
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/promote_host_images.sh"), registry, host, driver, "latest"],
        env={
            **os.environ,
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "TEST_REGISTRY": str(state_file),
        },
        capture_output=True,
        text=True,
        timeout=30,
    )
    after = json.loads(state_file.read_text())
    if outcome == "commit":
        assert result.returncode == 0, result.stderr
        assert after["tags"] == {
            f"{registry}/{image}:latest": driver if image.endswith("driver") else host
            for image in IMAGES
        }
    else:
        assert result.returncode != 0
        assert after["tags"] == before
        if outcome == "inspect fails":
            assert after["changes"] == []
