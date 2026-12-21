"""Preserve upstream map paths within concrete Win32 extraction roots."""

import hashlib
import zipfile
from pathlib import PureWindowsPath

import pytest

from scripts.windows import build_forensic_tools, verify

MAP_NAME = (
    "Microsoft-Windows-Application-Experience-Program-Compatibility-Assistant_"
    "Microsoft-Windows-Program-Compatibility-Assistant_17.map"
)
MAP_RESOURCE = "forensic-tools/EvtxECmd/Maps/" + MAP_NAME
MAP_BUNDLE = "_internal/resources/" + MAP_RESOURCE
MAP_BYTES = b"Channel: Microsoft-Windows-Program-Compatibility-Assistant\nEventId: 17\n"


@pytest.fixture
def map_archive(tmp_path):
    archive = tmp_path / "complete.zip"
    with zipfile.ZipFile(archive, "w") as stream:
        stream.writestr("Fireblade/" + MAP_BUNDLE, MAP_BYTES)
    expected = [
        {
            "path": MAP_BUNDLE,
            "bytes": len(MAP_BYTES),
            "sha256": hashlib.sha256(MAP_BYTES).hexdigest(),
        }
    ]
    return archive, expected


def test_explicit_windows_budget_preserves_the_upstream_map_name(tmp_path):
    resource = tmp_path / MAP_RESOURCE
    resource.parent.mkdir(parents=True)
    resource.write_bytes(MAP_BYTES)
    # 259 non-NUL UTF-16 units minus D:\q\ (5 units) leaves 254.
    budget = build_forensic_tools.archive_path_budget(PureWindowsPath("D:/q"))
    assert budget == 254

    assert build_forensic_tools.shorten_paths(tmp_path, contract_limit=budget) == {}
    assert resource.read_bytes() == MAP_BYTES


def test_default_distribution_budget_still_rejects_the_long_contract_path(tmp_path):
    resource = tmp_path / MAP_RESOURCE
    resource.parent.mkdir(parents=True)
    resource.write_bytes(MAP_BYTES)

    with pytest.raises(ValueError, match="preserve its contractual name"):
        build_forensic_tools.shorten_paths(tmp_path)
    assert resource.read_bytes() == MAP_BYTES


def test_contract_budget_failure_precedes_any_rule_rename(tmp_path):
    resource = tmp_path / MAP_RESOURCE
    resource.parent.mkdir(parents=True)
    resource.write_bytes(MAP_BYTES)
    rule = (
        tmp_path / "forensic-tools/Hayabusa/rules/sigma" / ("deep-" * 20) / ("rule-" * 20 + ".yml")
    )
    rule.parent.mkdir(parents=True)
    rule.write_bytes(b"title: Sample\n")

    with pytest.raises(ValueError, match="preserve its contractual name"):
        build_forensic_tools.shorten_paths(tmp_path, contract_limit=187)
    assert rule.read_bytes() == b"title: Sample\n"
    assert resource.read_bytes() == MAP_BYTES


def test_explicit_contract_budget_keeps_the_existing_short_rule_budget(tmp_path):
    resource = tmp_path / MAP_RESOURCE
    resource.parent.mkdir(parents=True)
    resource.write_bytes(MAP_BYTES)
    rule = (
        tmp_path / "forensic-tools/Hayabusa/rules/sigma" / ("deep-" * 20) / ("rule-" * 20 + ".yml")
    )
    rule.parent.mkdir(parents=True)
    rule.write_bytes(b"title: Sample\n")

    renamed = build_forensic_tools.shorten_paths(tmp_path, contract_limit=220)

    assert resource.read_bytes() == MAP_BYTES
    assert list(renamed) == [rule.relative_to(tmp_path).as_posix()]
    shortened = tmp_path / renamed[rule.relative_to(tmp_path).as_posix()]
    assert shortened.read_bytes() == b"title: Sample\n"
    assert len("Fireblade/_internal/resources/" + renamed[next(iter(renamed))]) <= 160


def test_shortened_rule_prefix_respects_utf16_units_without_splitting_a_character(tmp_path):
    family = tmp_path / "forensic-tools/Hayabusa/rules/sigma"
    family.mkdir(parents=True)
    # 204 UTF-8 bytes is a valid component; its stem needs 100 UTF-16 units.
    rule = family / ("💾" * 50 + ".yml")
    rule.write_bytes(b"title: Emoji rule\n")
    original = rule.relative_to(tmp_path).as_posix()

    renamed = build_forensic_tools.shorten_paths(tmp_path)

    assert list(renamed) == [original]
    assert not rule.exists()
    shortened = tmp_path / renamed[original]
    assert shortened.parent == family
    assert shortened.read_bytes() == b"title: Emoji rule\n"
    # The 79-unit stem allowance holds 39 whole two-unit characters.
    assert shortened.stem.rsplit("-", 1)[0] == "💾" * 39
    member = "Fireblade/_internal/resources/" + renamed[original]
    assert len(member.encode("utf-16-le")) // 2 == 159


@pytest.mark.parametrize("directory", ["q", "x" * 67, "x" * 65 + "💾"])
def test_archive_readback_accepts_the_exact_map_within_259_units(map_archive, directory):
    archive, expected = map_archive

    digest = verify.verify_bundle_archive(
        archive, expected, extraction_roots=(PureWindowsPath("D:/") / directory,)
    )

    assert digest == hashlib.sha256(archive.read_bytes()).hexdigest()


@pytest.mark.parametrize("directory", ["x" * 68, "x" * 66 + "💾"])
def test_archive_readback_rejects_a_full_windows_path_at_260_units(map_archive, directory):
    archive, expected = map_archive
    # C:\ (3) + directory (68 UTF-16 units) + separator (1) + member (188) = 260.
    root = PureWindowsPath("C:/") / directory

    with pytest.raises(ValueError, match="path too long"):
        verify.verify_bundle_archive(
            archive, expected, extraction_roots=(PureWindowsPath("D:/q"), root)
        )


def test_archive_readback_keeps_its_default_budget_without_a_qualified_root(map_archive):
    archive, expected = map_archive

    with pytest.raises(ValueError, match="path too long"):
        verify.verify_bundle_archive(archive, expected)


def test_private_relocation_root_extracts_the_unchanged_map(map_archive):
    archive, expected = map_archive

    with verify.relocation_directory() as root:
        verify.verify_bundle_archive(archive, expected, extraction_roots=(root,))
        with zipfile.ZipFile(archive) as stream:
            stream.extractall(root)
        extracted = root / "Fireblade" / MAP_BUNDLE
        assert extracted.read_bytes() == MAP_BYTES
        assert verify.bundle_manifest(root / "Fireblade") == expected
    assert not root.exists()
