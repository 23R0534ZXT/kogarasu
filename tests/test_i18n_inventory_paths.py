"""Inventory real source files with native and Windows cross-drive path rules."""

import ntpath
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import i18n_inventory


def windows_paths(monkeypatch, actual_root, file_root, inventory_root):
    def relpath(path, start):
        parts = Path(path).relative_to(actual_root).parts
        return ntpath.relpath(ntpath.join(file_root, *parts), start)

    monkeypatch.setattr(i18n_inventory, "ROOT", inventory_root)
    # Keep real file reads and AST parsing; only the path rules are Windows'.
    monkeypatch.setattr(
        i18n_inventory, "os", SimpleNamespace(path=SimpleNamespace(relpath=relpath))
    )


def test_real_button_source_on_a_different_windows_drive_is_inventoried(tmp_path, monkeypatch):
    source = tmp_path / "widget.py"
    source.write_text('button = QPushButton("Quitter")\n', encoding="utf-8")
    windows_paths(monkeypatch, tmp_path, r"C:\runner\temp", r"D:\repo\src\fireblade")

    assert i18n_inventory.strings_in(source) == ["Quitter"]


@pytest.mark.parametrize("windows", [False, True], ids=["native-path", "windows-separators"])
def test_parser_constants_are_data_while_identical_widget_text_is_inventoried(
    tmp_path, monkeypatch, windows
):
    source = tmp_path / "core" / "timestamps.py"
    source.parent.mkdir()
    source.write_text(
        '_MONTHS = {"février": 2}\n'
        '_WORD = "février|décembre"\n'
        '_DATE_SEPARATOR = " à partir de "\n'
        'button = QPushButton("Quitter")\n'
        'label = QLabel("février")\n',
        encoding="utf-8",
    )
    if windows:
        root = r"D:\repo\src\fireblade"
        windows_paths(monkeypatch, tmp_path, root, root)
    else:
        monkeypatch.setattr(i18n_inventory, "ROOT", str(tmp_path))

    assert i18n_inventory.strings_in(source) == ["Quitter", "février"]
