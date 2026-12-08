"""Regressions for installation and qualification of tiny, inert reader packs."""

import hashlib
import io
import json
import tarfile
import zipfile

import pytest

from scripts import fetch_readers, install_archive_tools
from scripts.raw_pack import finalize as raw_finalize
from scripts.raw_pack import package as raw_package
from scripts.test_pack import package as test_package


def zip_pin(tmp_path, filename, members):
    target = tmp_path / filename
    with zipfile.ZipFile(target, "w") as archive:
        for name, body in members.items():
            archive.writestr(name, body)
    return file_pin(target)


def file_pin(path):
    data = path.read_bytes()
    return {"url": path.as_uri(), "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def test_chainsaw_upgrade_removes_rules_absent_from_new_distribution(tmp_path, monkeypatch):
    monkeypatch.delenv("KOGARASU_READER_CACHE", raising=False)
    src = tmp_path / "source.tar.gz"
    src.write_bytes(b"inert source fixture")
    base = {"chainsaw/chainsaw_x86_64-unknown-linux-gnu": b"fixture", "chainsaw/LICENCE": b"MIT"}
    old = zip_pin(tmp_path, "old.zip", {**base, "chainsaw/rules/evtx/old.yml": b"title: Old"})
    new = zip_pin(tmp_path, "new.zip", {**base, "chainsaw/rules/evtx/new.yml": b"title: New"})
    dest = tmp_path / "tools"
    target = fetch_readers.install_chainsaw(
        dest, {"Chainsaw": old, "Chainsaw source": file_pin(src)}
    )
    fetch_readers.install_chainsaw(dest, {"Chainsaw": new, "Chainsaw source": file_pin(src)})
    assert sorted(p.name for p in (target / "rules/evtx").glob("*.yml")) == ["new.yml"]


def test_rejected_managed_reader_upgrade_preserves_previous_install(tmp_path, monkeypatch):
    monkeypatch.delenv("KOGARASU_READER_CACHE", raising=False)
    old = zip_pin(tmp_path, "old.zip", {"build/Managed.dll": b"A" * 2048})
    new = zip_pin(tmp_path, "new.zip", {"build/Managed.dll": b"too short"})
    dest = tmp_path / "tools"
    target = fetch_readers.install("Managed", dest, old)
    with pytest.raises(SystemExit):
        fetch_readers.install("Managed", dest, new)
    assert (target / "Managed.dll").read_bytes() == b"A" * 2048


def test_rejected_hayabusa_upgrade_preserves_previous_install(tmp_path, monkeypatch):
    monkeypatch.delenv("KOGARASU_READER_CACHE", raising=False)
    old = zip_pin(tmp_path, "old.zip", {"hayabusa-fixture": b"old", "rules/a.yml": b"title: A"})
    new = zip_pin(tmp_path, "new.zip", {"rules/b.yml": b"title: B"})
    dest = tmp_path / "tools"
    target = fetch_readers.install_hayabusa(dest, old)
    with pytest.raises(SystemExit):
        fetch_readers.install_hayabusa(dest, new)
    assert (target / "hayabusa").read_bytes() == b"old"
    assert (target / "rules/a.yml").exists()


def test_partial_reader_update_records_only_installed_versions(tmp_path, monkeypatch):
    monkeypatch.delenv("KOGARASU_READER_CACHE", raising=False)
    batch = tmp_path / "batch.reb"
    batch.write_bytes(b"ordinary batch")

    def make_manifest(version):
        entries = {
            name: zip_pin(
                tmp_path, f"{name}-{version}.zip", {name + ".dll": version.encode() * 2048}
            )
            for name in ("Alpha", "Beta")
        }
        entries["Kroll_Batch.reb"] = file_pin(batch)
        p = tmp_path / f"manifest-{version}.json"
        p.write_text(json.dumps({"linux_distribution": entries}), encoding="utf-8")
        return p, entries

    old, old_entries = make_manifest("a")
    new, new_entries = make_manifest("b")
    dest = tmp_path / "tools"
    base = ["--dest", str(dest)]
    fetch_readers.main([*base, "--manifest", str(old), "--tools", "Alpha", "Beta"])
    fetch_readers.main([*base, "--manifest", str(new), "--tools", "Alpha"])
    installed = json.loads((dest / "manifest.json").read_text())["linux_distribution"]
    assert installed["Alpha"] == new_entries["Alpha"]
    assert installed["Beta"] == old_entries["Beta"]
    assert (dest / "Beta/Beta.dll").read_bytes() == b"a" * 2048


def test_archive_reader_install_is_validated_before_replacing_any_file(tmp_path, monkeypatch):
    payload = io.BytesIO()
    with tarfile.open(fileobj=payload, mode="w") as archive:
        info = tarfile.TarInfo("notice.txt")
        body = b"new notice"
        info.size = len(body)
        archive.addfile(info, io.BytesIO(body))
    archive_file = tmp_path / "reader.tar"
    archive_file.write_bytes(payload.getvalue())
    monkeypatch.setattr(
        install_archive_tools,
        "TOOLS",
        (
            (
                archive_file.as_uri(),
                file_pin(archive_file)["sha256"],
                {"notice.txt": "notice.txt", "other.txt": "other.txt"},
            ),
        ),
    )
    dest = tmp_path / "archive-tools"
    dest.mkdir()
    (dest / "notice.txt").write_bytes(b"old notice")
    with pytest.raises((KeyError, ValueError)):
        install_archive_tools.install(dest)
    assert (dest / "notice.txt").read_bytes() == b"old notice"


def test_cached_raw_source_must_match_declared_size_even_with_correct_hash(tmp_path):
    cached = tmp_path / "cache"
    cached.write_bytes(b"abc")
    with pytest.raises(ValueError, match="size|mismatch"):
        raw_package.download(cached.as_uri(), cached, file_pin(cached)["sha256"], expected_bytes=4)


def pack_item(path, content, kind="public-native"):
    return {
        "path": path,
        "bytes": len(content),
        "sha256": hashlib.sha256(content).hexdigest(),
        "origin": {"kind": kind},
    }


def make_archive(path, root, manifest, files):
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(f"{root}/MANIFEST.json", json.dumps(manifest))
        for name, body in files.items():
            archive.writestr(f"{root}/{name}", body)
    return path


def test_small_pack_rejects_repeated_manifest_path(tmp_path):
    item = pack_item("evidence.csv", b"header")
    path = make_archive(
        tmp_path / "small.zip",
        test_package.ROOT,
        {"files": [item, item]},
        {"evidence.csv": b"header"},
    )
    with pytest.raises(ValueError, match="Duplicate"):
        test_package.verify_archive(path)


def test_raw_pack_rejects_repeated_manifest_path(tmp_path, monkeypatch):
    # Use a tiny size threshold to exercise the manifest relationship, not a
    # multi-gigabyte performance qualification.
    monkeypatch.setattr(raw_finalize, "GIB", 1)
    item = pack_item("01-Windows/evidence.bin", b"abcd")
    manifest = {"raw_bytes": 4, "windows_bytes": 4, "linux_raw_bytes": 0, "files": [item, item]}
    path = make_archive(tmp_path / "raw.zip", raw_package.ROOT, manifest, {item["path"]: b"abcd"})
    with pytest.raises(ValueError, match="Duplicate"):
        raw_finalize.verify_archive(path)


def test_raw_pack_rejects_inconsistent_inventory_subtotals(tmp_path, monkeypatch):
    monkeypatch.setattr(raw_finalize, "GIB", 1)
    item = pack_item("01-Windows/evidence.bin", b"abcd")
    manifest = {"raw_bytes": 4, "windows_bytes": 5, "linux_raw_bytes": 0, "files": [item]}
    path = make_archive(tmp_path / "raw.zip", raw_package.ROOT, manifest, {item["path"]: b"abcd"})
    with pytest.raises(ValueError, match="size|subtotal"):
        raw_finalize.verify_archive(path)


def raw_qualification_fixture(tmp_path):
    from scripts.test_pack.package import APP_COMMIT, APP_SHA256

    folder = tmp_path / raw_package.ROOT
    (folder / "01-Windows").mkdir(parents=True)
    item = pack_item("01-Windows/evidence.bin", b"abcd")
    (folder / item["path"]).write_bytes(b"abcd")
    scenario = b'{"logs":[]}'
    (folder / "SCENARIO-LINUX.json").write_bytes(scenario)
    manifest = {
        "raw_bytes": 4,
        "windows_bytes": 4,
        "linux_raw_bytes": 0,
        "files": [item, pack_item("SCENARIO-LINUX.json", scenario, "metadata")],
    }
    manifest_path = folder / "MANIFEST.json"
    manifest_path.write_text(json.dumps(manifest))
    binding = hashlib.sha256(
        json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    report_path = folder / "validation-windows.json"
    report = {
        "status": "passed",
        "application_commit": APP_COMMIT,
        "application_sha256": APP_SHA256,
        "validation_source_sha256": binding,
        "raw_bytes": 4,
        "source_unchanged": True,
        "parsed_input_files": 1,
        "linux_rows": 0,
        "readers": ["Example"],
        "required_readers": ["Example"],
        "successful_readers": {"Example": item["path"]},
        "native_bytes_with_rows": 4,
        "files": [
            {
                "path": item["path"],
                "bytes": 4,
                "runs": [{"tool": "Example", "rows": 1, "status": "complete"}],
            }
        ],
        "errors": [],
        "warnings": [],
    }
    report_path.write_text(json.dumps(report))
    return folder, item, manifest, report


def test_revalidation_refreshes_only_generated_manifest_entries(tmp_path, monkeypatch):
    monkeypatch.setattr(raw_finalize, "GIB", 1)
    folder, item, _, report = raw_qualification_fixture(tmp_path)
    report_path = folder / "validation-windows.json"
    raw_finalize.finalize(tmp_path)
    report["warnings"] = [{"path": "01-Windows/evidence.bin", "warning": "fixture note"}]
    report_path.write_text(json.dumps(report))
    raw_finalize.finalize(tmp_path)
    verified = raw_finalize.verify_archive(tmp_path / raw_package.ARCHIVE)
    entries = {r["path"]: r for r in verified["files"]}
    assert entries[item["path"]] == item
    assert entries[report_path.name]["sha256"] == file_pin(report_path)["sha256"]


def test_raw_pack_needs_receipt_bound_to_current_inputs(tmp_path, monkeypatch):
    monkeypatch.setattr(raw_finalize, "GIB", 1)
    folder, item, manifest, _ = raw_qualification_fixture(tmp_path)
    data = b"new!"
    (folder / item["path"]).write_bytes(data)
    manifest["files"][0] = pack_item(item["path"], data)
    (folder / "MANIFEST.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="validation.*(input|manifest)|receipt"):
        raw_finalize.finalize(tmp_path)


def test_unplanned_output_is_not_added_to_raw_pack_as_validation_metadata(tmp_path, monkeypatch):
    monkeypatch.setattr(raw_finalize, "GIB", 1)
    folder, _, _, _ = raw_qualification_fixture(tmp_path)
    (folder / "unplanned.csv").write_text("Notes\nExample\n")
    with pytest.raises(ValueError, match="undeclared|unexpected|Unplanned|Unexpected"):
        raw_finalize.finalize(tmp_path)


def test_raw_finalize_does_not_normalize_duplicate_source_manifest(tmp_path, monkeypatch):
    monkeypatch.setattr(raw_finalize, "GIB", 1)
    folder = tmp_path / raw_package.ROOT
    (folder / "01-Windows").mkdir(parents=True)
    item = pack_item("01-Windows/evidence.bin", b"abcd")
    (folder / item["path"]).write_bytes(b"abcd")
    manifest_path = folder / "MANIFEST.json"
    manifest_path.write_text(
        json.dumps(
            {"raw_bytes": 4, "windows_bytes": 4, "linux_raw_bytes": 0, "files": [item, item]}
        )
    )
    (folder / "validation-windows.json").write_text(
        json.dumps(
            {
                "status": "passed",
                "parsed_input_files": 1,
                "linux_rows": 0,
                "readers": ["Example"],
                "errors": [],
                "warnings": [],
            }
        )
    )
    before = manifest_path.read_bytes()
    with pytest.raises(ValueError, match="Duplicate"):
        raw_finalize.finalize(tmp_path)
    assert manifest_path.read_bytes() == before
    assert not (tmp_path / raw_package.ARCHIVE).exists()


def test_failed_pack_output_promotion_keeps_previous_files(tmp_path, monkeypatch):
    folder = tmp_path / "staged"
    folder.mkdir()
    targets = [tmp_path / "receipt.json", tmp_path / "pack.zip"]
    sources = [folder / p.name for p in targets]
    for source, target in zip(sources, targets):
        source.write_bytes(b"new fixture")
        target.write_bytes(b"old fixture")
    replace = type(folder).replace

    def fail_one(path, target):
        if path == sources[1]:
            raise OSError("simulated promotion failure")
        return replace(path, target)

    monkeypatch.setattr(type(folder), "replace", fail_one)
    with pytest.raises(OSError, match="simulated promotion failure"):
        raw_finalize.promote_outputs(tmp_path, list(zip(sources, targets)))
    assert [p.read_bytes() for p in targets] == [b"old fixture", b"old fixture"]
