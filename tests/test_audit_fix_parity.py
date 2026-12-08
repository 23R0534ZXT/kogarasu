"""A declared parity claim must identify the UI command and its actual test candidate."""

from scripts import desktop_surface, host_parity_map, host_parity_report, parity_inventory


def test_menu_inventory_handles_the_local_action_helper_and_does_not_read_callbacks(tmp_path):
    source = tmp_path / "menu.py"
    source.write_text(
        """
label = "Named action"
action(file_menu, "Open document", window.open_file, "Ctrl+O")
menu.addAction("Visible label", lambda: print("Unrelated callback text"))
menu.addAction(label, window.run)
""",
        encoding="utf-8",
    )
    labels = parity_inventory.collect([source])
    assert {"Open document", "Visible label", "Named action"} <= labels.keys()
    assert "Unrelated callback text" not in labels
    assert "Ctrl+O" not in labels  # a shortcut is not a menu label


def test_desktop_surface_includes_a_literal_set_on_a_button_later(tmp_path):
    source = tmp_path / "window.py"
    source.write_text(
        """
button = QPushButton()
button.setText("Save")
label = "Dynamic action"
menu.addAction(label, lambda: print("Callback output"))
""",
        encoding="utf-8",
    )
    found = desktop_surface.collect([source])
    assert "Save" in found["button"]
    assert "Dynamic action" in found["action"]
    assert "Callback output" not in found["action"]


def test_parity_map_records_previously_omitted_main_menu_and_uses_qualified_tests():
    labels = {entry["label"]: entry for entry in host_parity_map.build()}
    assert "Ouvrir un fichier…" in labels
    png = labels["Exporter PNG…"]
    assert png["test"] == "tests/web/test_browser_commands.py::test_the_graph_leaves_as_a_png"
    for entry in labels.values():
        if entry["status"] == "covered":
            assert "::test_" in entry["test"]
            assert entry["evidence"] in ("browser", "backend")
            assert "test_web_client.py" not in entry["test"]


def test_parity_report_does_not_claim_universal_coverage_from_a_literal_inventory():
    page = host_parity_report.render({"commands": []})
    assert "every desktop command is covered" not in page.lower()
    assert "static" in page.lower() and "not" in page.lower()
