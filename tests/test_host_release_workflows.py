import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


def workflow(name):
    path = ROOT / ".github" / "workflows" / f"{name}.yml"
    return yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)


@pytest.mark.parametrize(
    ("version", "tag", "stable"),
    [
        ("1.2.3", "v1.2.3", True),
        ("1.2.3-rc.1", "v1.2.3-rc.1", False),
        ("1.2.3", "v1.2.2", None),
        ("1.2.3", "v1.2.3-rc.1", None),
        ("1.2.3-rc.1", "v1.2.3", None),
        ("1.2.3", "vv1.2.3", None),
        ("1.2.3", "1.2.3", None),
        ("1.2.3", "v1.2.3\n", None),
        ("1.02.3", "v1.02.3", None),
        ("1.2.3-rc.01", "v1.2.3-rc.01", None),
    ],
)
def test_tag_must_match_the_checkout_before_emitting_stable_metadata(
    tmp_path, version, tag, stable
):
    (tmp_path / "pyproject.toml").write_text(f'[project]\nversion = "{version}"\n')
    helper = ROOT / "scripts" / "host_release.py"
    assert helper.is_file(), "The Host workflows need a shared local version check"
    result = subprocess.run(
        [sys.executable, str(helper), tag], cwd=tmp_path, capture_output=True, text=True
    )
    if stable is None:
        assert result.returncode != 0
        assert not result.stdout
    else:
        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines() == [f"stable={str(stable).lower()}"]


def test_release_validates_manual_or_pushed_tag_before_creating_release():
    job = workflow("release")["jobs"]["release"]
    assert job["env"]["TAG"] == "${{ inputs.tag || github.ref_name }}"
    steps = job["steps"]
    guard = next((step for step in steps if step.get("id") == "release_tag"), None)
    assert guard and 'python -m scripts.host_release "$TAG" >> "$GITHUB_OUTPUT"' in guard["run"]
    publish = next(step for step in steps if "gh release create" in step.get("run", ""))
    assert steps.index(guard) < steps.index(publish)
    assert publish["env"]["PRERELEASE"] == "${{ steps.release_tag.outputs.stable != 'true' }}"
    assert '--prerelease="$PRERELEASE"' in publish["run"]
    assert "--verify-tag --draft" in publish["run"]
    assert "--draft=false" not in publish["run"]


@pytest.mark.parametrize("image", ["host", "driver"])
def test_tag_images_require_the_checkout_version_for_stable_aliases(image):
    containers = workflow("containers")
    assert "pyproject.toml" in containers["on"]["push"]["paths"]
    steps = containers["jobs"][image]["steps"]
    guard = next((step for step in steps if step.get("id") == "release_tag"), None)
    assert guard and guard["if"] == "github.ref_type == 'tag'"
    assert (
        'python -m scripts.host_release "$GITHUB_REF_NAME" --container >> "$GITHUB_OUTPUT"'
        in guard["run"]
    )
    login = next(step for step in steps if step.get("uses", "").startswith("docker/login-action@"))
    meta = next(
        step for step in steps if step.get("uses", "").startswith("docker/metadata-action@")
    )
    build = next(
        step for step in steps if step.get("uses", "").startswith("docker/build-push-action@")
    )
    assert steps.index(guard) < steps.index(login) < steps.index(meta) < steps.index(build)
    assert meta["with"]["flavor"] == "latest=false"
    aliases = meta["with"]["tags"].splitlines()
    assert not [rule for rule in aliases if "value=latest" in rule or "type=semver" in rule]
    assert build["with"]["tags"] == "${{ steps.meta.outputs.tags }}"


@pytest.mark.parametrize(
    "version,tag,accepted",
    [
        ("0.16.3", "container/v0.16.3-r1", True),
        ("0.16.3", "container/v0.16.4-r1", False),
        ("0.16.3", "container/v0.16.3-r0", False),
        ("0.16.3", "container/v0.16.3-r01", False),
        ("0.16.3-rc.1", "container/v0.16.3-r1", False),
    ],
)
def test_container_revision_is_opt_in_and_never_a_stable_alias(tmp_path, version, tag, accepted):
    (tmp_path / "pyproject.toml").write_text(f'[project]\nversion = "{version}"\n')
    helper = ROOT / "scripts" / "host_release.py"
    cmd = [sys.executable, str(helper), tag]
    assert subprocess.run(cmd, cwd=tmp_path, capture_output=True).returncode != 0
    result = subprocess.run(cmd + ["--container"], cwd=tmp_path, capture_output=True, text=True)
    assert (result.returncode == 0) is accepted
    if accepted:
        assert result.stdout.splitlines() == ["revision=0.16.3-r1", "stable=false"]


def test_promotion_waits_for_image_pair_update_and_offline_qualification():
    containers = workflow("containers")
    assert "container/v*" in containers["on"]["push"]["tags"]
    assert "inputs.promote_revision" in containers["concurrency"]["group"]
    assert "github.ref_type != 'tag'" in containers["concurrency"]["cancel-in-progress"]
    promotion = containers["jobs"]["promote-release"]
    assert promotion["needs"] == ["host", "driver", "offline", "qualify-pair"]
    assert "'refs/tags/v'" in promotion["if"] and "'refs/tags/container/v'" in promotion["if"]
    script = next(step["run"] for step in promotion["steps"] if "run" in step)
    assert script.index('export PUBLISH_TAG="$tag"') < script.rindex("promote_host_images.sh")
    transaction = (ROOT / "scripts/promote_host_images.sh").read_text(encoding="utf-8")
    assert transaction.index("trap rollback EXIT") < transaction.index("gh release edit")
    assert promotion["concurrency"] == containers["jobs"]["promote-version"]["concurrency"]
    pair = containers["jobs"]["qualify-pair"]
    qualification = "\n".join(step.get("run", "") for step in pair["steps"])
    assert (
        "kogarasu@$HOST_DIGEST" in qualification
        and "kogarasu-driver@$DRIVER_DIGEST" in qualification
    )
    assert "test_real_driver_lifecycle_preserves_notes_and_isolates_cases" in qualification
    assert '"$UPDATE_CANDIDATE"' in qualification and '"$UPDATE_ALIAS"' in qualification
    assert "imagetools create" not in qualification
    for image in ("host", "driver"):
        assert containers["jobs"][image]["outputs"]["digest"] == "${{ steps.build.outputs.digest }}"


def test_offline_package_uses_host_digest_and_is_tested_before_upload():
    job = workflow("containers")["jobs"]["offline"]
    assert job["needs"] == ["host"]
    assert "startsWith(github.ref, 'refs/tags/v')" in job["if"]
    assert "startsWith(github.ref, 'refs/tags/container/v')" in job["if"]
    assert job["env"]["HOST_DIGEST"] == "${{ needs.host.outputs.digest }}"
    script = "\n".join(step.get("run", "") for step in job["steps"])
    assert "kogarasu@$HOST_DIGEST" in script
    assert script.index("build_offline_package.sh") < script.index("docker image rm")
    assert script.index("docker image rm") < script.index("test_offline_package.sh")
    assert script.index("test_offline_package.sh") < script.index("gh release upload")
    assert script.index('upload "$asset"') < script.index('upload "$asset.sha256"')


def test_offline_revision_routes_to_the_base_release_and_preserves_existing_assets():
    job = workflow("containers")["jobs"]["offline"]
    assert job["env"]["REVISION"] == "${{ needs.host.outputs.revision }}"
    steps = job["steps"]
    names = next(step for step in steps if step.get("id") == "package")
    assert 'release="v${REVISION%-r*}"' in names["run"]
    assert 'asset="kogarasu-offline-v$REVISION-linux-amd64.tar.gz"' in names["run"]
    upload = next(
        step for step in steps if step.get("name") == "Attach the qualified archive and SHA-256"
    )
    assert upload["env"]["TAG"] == "${{ steps.package.outputs.release }}"
    assert "--clobber" not in upload["run"]
    assert 'upload "$asset"' in upload["run"]
    assert upload["run"].index('upload "$asset"') < upload["run"].index('upload "$asset.sha256"')


def test_release_notes_and_host_recette_include_the_offline_distribution():
    notes = "\n".join(
        step.get("run", "") for step in workflow("release")["jobs"]["release"]["steps"]
    )
    assert "kogarasu-offline-v{tag}-linux-amd64.tar.gz" in notes
    assert "deploy/offline/README.md" in notes
    recette = "\n".join(
        step.get("run", "") for step in workflow("host")["jobs"]["recette"]["steps"]
    )
    assert "scripts/build_offline_package.sh fireblade:ci" in recette
    assert "scripts/test_offline_package.sh" in recette


def test_existing_release_backfill_is_explicit_and_does_not_publish_regular_images():
    containers = workflow("containers")
    assert "offline_release" in containers["on"]["workflow_dispatch"]["inputs"]
    for image in ("host", "driver"):
        assert "inputs.offline_release == ''" in containers["jobs"][image]["if"]
    backfill = containers["jobs"]["offline-backfill"]
    assert "inputs.offline_release != ''" in backfill["if"]
    assert backfill["permissions"]["contents"] == "write"
    build = next(
        step
        for step in backfill["steps"]
        if step.get("uses", "").startswith("docker/build-push-action@")
    )
    assert build["with"]["load"] == "true"
    assert "push" not in build["with"]
    script = "\n".join(step.get("run", "") for step in backfill["steps"])
    assert 'python -m scripts.host_release "$TAG"' in script
    assert script.index("build_offline_package.sh") < script.index("test_offline_package.sh")
    assert script.index("test_offline_package.sh") < script.index("gh release upload")
    assert "--clobber" not in script
