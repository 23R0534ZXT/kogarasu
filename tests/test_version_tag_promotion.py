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


@pytest.mark.parametrize(
    "problem",
    [
        None,
        "no receipt",
        "wrong receipt tag",
        "wrong receipt commit",
        "invalid receipt digest",
        "retagged images",
        "wrong OCI commit",
        "retagged Git ref",
    ],
)
def test_version_tags_replace_stale_manifests_only_after_all_sources_match(tmp_path, problem):
    workflow = yaml.load(
        (ROOT / ".github/workflows/containers.yml").read_text(), Loader=yaml.BaseLoader
    )
    promotion_steps = workflow["jobs"]["promote-version"]["steps"]
    prepare = promotion_steps[1]["run"]
    promote = promotion_steps[-1]["run"]
    qualify_steps = workflow["jobs"]["qualify-pair"]["steps"]
    record = qualify_steps[-2]["run"]
    assert qualify_steps[-1]["with"]["name"] == "qualified-revision-${{ github.run_attempt }}"
    assert qualify_steps[-1]["with"]["path"] == "${{ runner.temp }}/qualified-revision.json"
    workspace = tmp_path / "checkout"
    workspace.mkdir()
    (workspace / "pyproject.toml").write_text('[project]\nversion = "0.18.4"\n')
    (workspace / "scripts").symlink_to(ROOT / "scripts", target_is_directory=True)
    binaries = tmp_path / "bin"
    binaries.mkdir()
    docker = binaries / "docker"
    gh = binaries / "gh"
    git = binaries / "git"
    gh.write_text(
        f"#!{sys.executable}\n"
        + r"""import json, os, shutil, sys
from pathlib import Path
root = Path(os.environ["RUNNER_TEMP"])
args = sys.argv[1:]
if args[:2] == ["release", "view"]:
    print("v0.18.4")
elif args[:3] == ["api", "--method", "GET"]:
    assert "branch=container/v0.18.4-r9" in args and "head_sha=" + "a" * 40 in args
    assert "status=success" in args
    print(json.dumps({"workflow_runs": [
        {"head_branch": "container/v0.18.4-r9", "head_sha": "b" * 40, "conclusion": "success", "id": 16, "run_attempt": 3},
        {"head_branch": "container/v0.18.4-r9", "head_sha": "a" * 40, "conclusion": "success", "id": 17, "run_attempt": 3},
    ]}))
elif args[:2] == ["api", "--paginate"]:
    assert args[2].endswith("/17/artifacts?per_page=100")
    artifacts = [{"name": "unrelated", "expired": False}, {"name": "qualified-revision-4", "expired": False}]
    if os.environ["TEST_PROBLEM"] != "no receipt":
        artifacts.append({"name": "qualified-revision-2", "expired": False})
    print(json.dumps({"artifacts": artifacts}))
else:
    assert args[:7] == ["run", "download", "17", "--repo", "example/kogarasu", "--name", "qualified-revision-2"]
    assert args[7] == "--dir"
    target = Path(args[8])
    target.mkdir()
    shutil.copyfile(root / "qualified-revision.json", target / "qualified-revision.json")
"""
    )
    gh.chmod(0o755)
    git.write_text(
        f"#!{sys.executable}\n"
        + r"""import os, sys
from pathlib import Path
args = sys.argv[1:]
if args[0] == "fetch":
    assert args == ["fetch", "--depth=1", "origin", "refs/tags/container/v0.18.4-r9"]
    with (Path(os.environ["RUNNER_TEMP"]) / "git-fetches").open("a") as log:
        log.write("fetch\n")
elif args == ["rev-parse", "HEAD^{commit}"]:
    print("a" * 40)
else:
    assert args == ["rev-parse", "FETCH_HEAD^{commit}"]
    fetches = (Path(os.environ["RUNNER_TEMP"]) / "git-fetches").read_text().splitlines()
    moved = os.environ["TEST_PROBLEM"] == "retagged Git ref" and len(fetches) == 2
    print(("b" if moved else "a") * 40)
"""
    )
    git.chmod(0o755)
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
        assert "@sha256:" in ref
        commit = "b" * 40 if os.environ["TEST_PROBLEM"] == "wrong OCI commit" and "/kagarasu-host@" in ref else "a" * 40
        print(json.dumps({"config": {"Labels": {"org.opencontainers.image.revision": commit}}}))
    elif "@" in ref:
        source, digest = ref.split("@")
        assert state[source + ":0.18.4-r9"] == digest
        print("Digest: " + digest)
    else:
        print("Digest: " + state[ref])
elif args[:3] == ["buildx", "imagetools", "create"]:
    assert "--prefer-index=false" in args
    target = args[args.index("-t") + 1]
    assert target.endswith(":0.18.4")
    source, digest = args[-1].split("@")
    assert state[source + ":0.18.4-r9"] == digest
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
    host = "sha256:" + "1" * 64
    driver = "sha256:" + "2" * 64
    state = {}
    for image in IMAGES:
        ref = f"{registry}/{image}"
        digest = driver if image.endswith("driver") else host
        if problem == "retagged images":
            digest = "sha256:" + ("4" if image.endswith("driver") else "3") * 64
        state[ref + ":0.18.4"] = "sha256:" + "0" * 64
        state[ref + ":0.18.4-r9"] = digest
        state[ref + ":latest"] = state[ref + ":0.18.4"]
    (tmp_path / "registry.json").write_text(json.dumps(state))
    environment = {
        **os.environ,
        "PATH": f"{binaries}:{os.environ['PATH']}",
        "GITHUB_REPOSITORY": "example/kogarasu",
        "GITHUB_REPOSITORY_OWNER": "example",
        "GITHUB_REF": "refs/tags/container/v0.18.4-r9",
        "GITHUB_ENV": str(tmp_path / "environment"),
        "RUNNER_TEMP": str(tmp_path),
        "REVISION": "0.18.4-r9",
        "OFFLINE_RELEASE": "",
        "HOST_DIGEST": host,
        "DRIVER_DIGEST": driver,
        "TEST_PROMOTION_DIR": str(tmp_path),
        "TEST_PROBLEM": problem or "",
    }
    subprocess.run(["bash", "-c", record], cwd=workspace, env=environment, timeout=30, check=True)
    receipt = tmp_path / "qualified-revision.json"
    evidence = json.loads(receipt.read_text())
    assert evidence == {
        "ref": environment["GITHUB_REF"],
        "commit": "a" * 40,
        "host_digest": host,
        "driver_digest": driver,
    }
    if problem == "wrong receipt tag":
        evidence["ref"] += "0"
    if problem == "wrong receipt commit":
        evidence["commit"] = "b" * 40
    if problem == "invalid receipt digest":
        evidence["driver_digest"] = "sha256:123"
    receipt.write_text(json.dumps(evidence))
    prepared = subprocess.run(
        ["bash", "-c", prepare],
        cwd=workspace,
        capture_output=True,
        text=True,
        env=environment,
        timeout=30,
    )
    if problem and "receipt" in problem:
        assert prepared.returncode != 0
        assert not (tmp_path / "environment").exists()
        assert not (tmp_path / "inspections.jsonl").exists()
        assert not (tmp_path / "writes.jsonl").exists()
        return
    assert prepared.returncode == 0, prepared.stderr
    environment.update(
        line.split("=", 1) for line in (tmp_path / "environment").read_text().splitlines()
    )
    result = subprocess.run(
        ["bash", "-c", promote],
        cwd=workspace,
        capture_output=True,
        text=True,
        env=environment,
        timeout=30,
    )
    actual = json.loads((tmp_path / "registry.json").read_text())
    inspections = tmp_path / "inspections.jsonl"
    assert inspections.is_file(), result.stdout + result.stderr
    inspected_sources = [
        call[3]
        for line in inspections.read_text(encoding="utf-8").splitlines()
        if (call := json.loads(line))[3].endswith(":0.18.4-r9")
    ]
    expected_sources = [f"{registry}/{image}:0.18.4-r9" for image in IMAGES]
    expected_count = {"retagged images": 1, "wrong OCI commit": 4}.get(problem, len(IMAGES))
    assert inspected_sources == expected_sources[:expected_count]
    if problem:
        assert result.returncode != 0
        assert actual == state
        assert not (tmp_path / "writes.jsonl").exists()
    else:
        assert result.returncode == 0, result.stderr
        writes = [json.loads(line) for line in (tmp_path / "writes.jsonl").read_text().splitlines()]
        assert len(writes) == len(IMAGES)
        for image in IMAGES:
            ref = f"{registry}/{image}"
            assert actual[ref + ":0.18.4"] == state[ref + ":0.18.4-r9"]
            assert actual[ref + ":0.18.4-r9"] == state[ref + ":0.18.4-r9"]
            assert actual[ref + ":latest"] == state[ref + ":latest"]


@pytest.mark.parametrize(
    "outcome",
    ["commit", "copy fails", "inspect fails", "publish fails", "publication response lost"],
)
def test_qualified_pair_restores_previous_aliases_on_promotion_failure(tmp_path, outcome):
    docker = tmp_path / "docker"
    state_file = tmp_path / "registry.json"
    gh = tmp_path / "gh"
    gh.write_text(
        f"#!{sys.executable}\n"
        + r"""import json, os, sys
from pathlib import Path
data = json.loads(Path(os.environ["TEST_REGISTRY"]).read_text())
if sys.argv[1:3] == ["release", "edit"]:
    assert sys.argv[3:] == ["v0.18.4", "--draft=false", "--latest=true"]
    if data["outcome"] != "commit":
        sys.exit("release edit request failed")
else:
    assert sys.argv[1:] == ["release", "view", "v0.18.4", "--json", "isDraft", "--jq", ".isDraft"]
    print("false" if data["outcome"] == "publication response lost" else "true")
""",
        encoding="utf-8",
    )
    gh.chmod(0o755)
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
    tags = ("0.18.4", "latest")
    before = {f"{registry}/{image}:{tag}": base for image in IMAGES for tag in tags}
    state_file.write_text(json.dumps({"outcome": outcome, "tags": before, "changes": []}))
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/promote_host_images.sh"), registry, host, driver, *tags],
        env={
            **os.environ,
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "TEST_REGISTRY": str(state_file),
            "PUBLISH_TAG": "v0.18.4",
            "PUBLISH_LATEST": "true",
        },
        capture_output=True,
        text=True,
        timeout=30,
    )
    after = json.loads(state_file.read_text())
    if outcome in {"commit", "publication response lost"}:
        assert result.returncode == 0, result.stderr
        assert after["tags"] == {
            f"{registry}/{image}:{tag}": driver if image.endswith("driver") else host
            for image in IMAGES
            for tag in tags
        }
    else:
        assert result.returncode != 0
        assert after["tags"] == before
        if outcome == "inspect fails":
            assert after["changes"] == []
