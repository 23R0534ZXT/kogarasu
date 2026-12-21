"""Portable alert joins use the same identity for direct and aliased paths."""

import ntpath
import posixpath
from pathlib import PurePosixPath, PureWindowsPath

import pytest

from fireblade.core.case_package import relocate
from fireblade.web.alert_evidence import path_key


class LexicalWindowsPath(PureWindowsPath):
    """Exercise Windows path semantics without requiring a Windows filesystem."""

    def resolve(self):
        return type(self)(ntpath.normpath(str(self)))


class LexicalPosixPath(PurePosixPath):
    def resolve(self):
        return type(self)(posixpath.normpath(str(self)))


@pytest.mark.parametrize("folder", [r"C:\Cases\NEW", r"\\Server\Share\Cases\NEW"])
@pytest.mark.parametrize("normalized_alias", [False, True])
def test_windows_sparse_alias_and_dense_relocated_reference_join_the_same_catalogue(
    folder, normalized_alias
):
    folder = LexicalWindowsPath(folder)
    old = r"C:\Cases\OLD\collections\run\analyses\Raw.timeline"
    member = "collections/0000/analyses/Raw.timeline"
    current = str(folder / member)
    aliases = {old.replace("\\", "/") if normalized_alias else old: member}
    dense = relocate({"path": old}, {old: current})["path"]
    catalogue = {path_key(folder, aliases, current): "original record"}

    assert catalogue.get(path_key(folder, aliases, old)) == "original record"
    assert catalogue.get(path_key(folder, aliases, dense)) == "original record"
    assert path_key(folder, aliases, old) == current.replace("\\", "/").casefold()


@pytest.mark.parametrize("folder", [r"C:\Cases\NEW", r"\\Server\Share\Cases\NEW"])
def test_relative_windows_reference_matches_its_absolute_catalogue_key(folder):
    folder = LexicalWindowsPath(folder)
    relative = "collections/0000/analyses/Raw.timeline"
    assert path_key(folder, {}, relative) == path_key(folder, {}, str(folder / relative))


def test_posix_sparse_dense_and_relative_references_preserve_distinct_case():
    folder = LexicalPosixPath("/Cases/NEW")
    upper, lower = "/Cases/OLD/Raw.timeline", "/Cases/OLD/raw.timeline"
    aliases = {upper: "analyses/Raw.timeline", lower: "analyses/raw.timeline"}
    current_upper, current_lower = str(folder / aliases[upper]), str(folder / aliases[lower])
    mapping = {upper: current_upper, lower: current_lower}

    assert path_key(folder, aliases, upper) == path_key(
        folder, {}, relocate({"path": upper}, mapping)["path"]
    )
    assert path_key(folder, aliases, lower) == path_key(
        folder, {}, relocate({"path": lower}, mapping)["path"]
    )
    assert path_key(folder, aliases, upper) != path_key(folder, aliases, lower)
    assert path_key(folder, {}, "analyses/Raw.timeline") == current_upper
    assert path_key(folder, {}, "analyses/raw.timeline") == current_lower


@pytest.mark.parametrize(
    ("folder", "old", "member"),
    [
        (
            LexicalWindowsPath(r"C:\Cases\NEW"),
            r"C:\Cases\OLD\Raw.timeline",
            "../outside/Raw.timeline",
        ),
        (
            LexicalWindowsPath(r"C:\Cases\NEW"),
            r"C:\Cases\OLD\Raw.timeline",
            r"D:\outside\Raw.timeline",
        ),
        (
            LexicalWindowsPath(r"C:\Cases\NEW"),
            r"C:\Cases\OLD\Raw.timeline",
            r"C:\Cases\outside\Raw.timeline",
        ),
        (LexicalPosixPath("/Cases/NEW"), "/Cases/OLD/Raw.timeline", "../outside/Raw.timeline"),
        (LexicalPosixPath("/Cases/NEW"), "/Cases/OLD/Raw.timeline", "/outside/Raw.timeline"),
    ],
)
def test_alias_outside_case_is_not_followed(folder, old, member):
    expected = path_key(folder, {}, old)
    outside = str((folder / member).resolve())
    assert path_key(folder, {old: member}, old) == expected
    assert path_key(folder, {old: member}, old) != path_key(folder, {}, outside)
