"""The translation qualification must reject malformed and nonexistent labels."""

import pytest

from scripts import i18n_inventory, i18n_merge


def test_inventory_recognizes_single_french_word_on_a_button(tmp_path):
    path = tmp_path / "widget.py"
    path.write_text('button = QPushButton("Quitter")\n', encoding="utf-8")
    assert i18n_inventory.strings_in(path) == ["Quitter"]
    assert not i18n_inventory.looks_french("quit_button")


def test_inventory_counts_a_qt_warning_without_picking_up_logs(tmp_path):
    path = tmp_path / "dialog.py"
    path.write_text(
        'QMessageBox.warning(parent, "Lecture arrêtée", "Aucun fichier sélectionné")\n'
        'logger.warning("Erreur terminale enregistrée dans le journal")\n',
        encoding="utf-8",
    )
    assert i18n_inventory.strings_in(path) == ["Lecture arrêtée", "Aucun fichier sélectionné"]


def test_gather_rejects_duplicate_json_keys(tmp_path):
    path = tmp_path / "labels.json"
    path.write_text('{"Nom": "Name", "Nom": "Display name"}', encoding="utf-8")
    _, problems = i18n_merge.gather([path], {})
    assert problems and any("duplicate" in problem.lower() for problem in problems)


def test_gather_rejects_unknown_source_but_accepts_known_label(tmp_path):
    path = tmp_path / "labels.json"
    path.write_text('{"Quitter":"Quit", "Libellé fictif inexistant":"Unknown"}', encoding="utf-8")
    additions, problems = i18n_merge.gather([path], {})
    assert additions == {"Quitter": "Quit"}
    assert problems and "Libellé fictif inexistant" in problems[0]


def test_translation_table_keeps_previous_source_if_promotion_fails(tmp_path, monkeypatch):
    path = tmp_path / "i18n.py"
    payload = b'EN = {\n    "Nom": "Name",\n}\n'
    path.write_bytes(payload)

    def failed(*_args):
        raise OSError("simulated write failure")

    monkeypatch.setattr(i18n_merge.os, "replace", failed)
    with pytest.raises(OSError, match="simulated write"):
        i18n_merge.merge(path, {"Quitter": "Quit"}, {"Nom": "Name"})
    assert path.read_bytes() == payload
