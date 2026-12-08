"""Language and assistant context regressions; no model calls or external data."""

from types import SimpleNamespace

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication, QComboBox, QFileDialog, QTableWidgetItem
from test_audit_fix_desktop_state import load, new_analysis, wait_idle
from test_audit_fix_desktop_state import window as window_fixture

from fireblade.core.i18n import set_language
from fireblade.core.models import View
from fireblade.ui.language import apply_language, install, source_text

window = window_fixture

ALERTS = (
    "Timestamp,RuleTitle,Level,Computer\n"
    "2026-01-02T12:00:00Z,First sample,high,HostA\n"
    "2026-01-02T12:00:00Z,Second sample,high,HostB\n"
)


def test_assistant_history_is_separate_for_analyses_in_same_folder(window, tmp_path):
    load(window, new_analysis(tmp_path, "A", ALERTS))
    panel = window.hayabusa_panel
    panel.reload()
    history = panel.case_history()
    old = history.start("Sample question")
    history.append(old, "user", "Sample question")
    panel.refresh_conversations()
    panel.open_conversation(1)
    assert panel.chat.conversation.identifier == old.identifier
    load(window, new_analysis(tmp_path, "B", ALERTS))
    panel.reload()
    panel.refresh_conversations()
    assert panel.case_history().folder != history.folder
    assert panel.chat is None
    assert panel.conversations.count() == 1
    assert "Sample question" not in panel.explanation.toPlainText()


def test_assistant_tool_context_is_bound_to_selection_at_creation(window, tmp_path):
    load(window, new_analysis(tmp_path, "A", ALERTS))
    panel = window.hayabusa_panel
    panel.reload()
    panel.select_group(0)
    assert panel.current_group().title == "First sample"
    tools = panel.case_tools()
    panel.select_group(1)
    assert "First sample" in tools.context()
    assert "Second sample" not in tools.context()


def test_late_explanation_is_not_displayed_under_new_selection(window, tmp_path, monkeypatch):
    load(window, new_analysis(tmp_path, "A", ALERTS))
    panel = window.hayabusa_panel
    panel.reload()
    monkeypatch.setattr(
        panel.assistant,
        "status",
        lambda: SimpleNamespace(
            can_answer=True,
            enabled=True,
            detail="test assistant",
        ),
    )
    # Capture completion, not the model execution; the production state machine
    # and Qt selection are exercised, no inference engine or network is used.
    callbacks = []
    monkeypatch.setattr(window, "run", lambda fn, done, **kw: callbacks.append(done))
    panel.select_group(0)
    panel.run_assistant("")
    assert len(callbacks) == 1
    panel.select_group(1)
    before = panel.explanation.toPlainText()
    callbacks[0]({"ok": False, "text": "Only the first selection", "seconds": 1})
    assert panel.explanation.toPlainText() == before
    assert panel._busy_since is None


def test_case_menu_still_permits_catalog_actions_in_english(window):
    install(QApplication.instance())
    try:
        window.require_case = True
        set_language("en")
        apply_language(window)
        window.update_case_gate()
        commands = {
            source_text(action): action.isEnabled()
            for menu_action in window.menuBar().actions()
            if menu_action.menu()
            for action in menu_action.menu().actions()
        }
        assert all(
            commands.get(text)
            for text in (
                "Nouveau case…",
                "Cases…",
                "Quitter",
                "Importer un case portable…",
            )
        )
    finally:
        set_language("fr")
        apply_language(window)


def test_english_grouped_export_uses_group_counts(window, tmp_path, monkeypatch):
    load(window, new_analysis(tmp_path, "A", "Name,Note\nalice,one\nalice,two\n"))
    window.set_view(View(groups=[0]))
    wait_idle(window)
    target = tmp_path / "groups.csv"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **kw: (str(target), ""))
    install(QApplication.instance())

    def choose():
        dialog = QApplication.activeModalWidget()
        combo = dialog.findChild(QComboBox)
        combo.setCurrentIndex(1)
        dialog.accept()

    try:
        set_language("en")
        QTimer.singleShot(50, choose)
        window.export_csv()
        wait_idle(window)
        # A grouped export has one group row, not both individual source records.
        contents = target.read_text(encoding="utf-8-sig").splitlines()
        assert len(contents) == 2
        assert "alice" in contents[1]
    finally:
        set_language("fr")


def test_data_labels_remain_verbatim_in_english(window, tmp_path):
    install(QApplication.instance())
    try:
        set_language("en")
        load(window, new_analysis(tmp_path, "A", "Aucun,Non précisé\nalice,test\n"))
        apply_language(window)
        assert QTableWidgetItem("Aucun").text() == "Aucun"
        assert window.model.headerData(1, Qt.Horizontal, Qt.DisplayRole) == "Aucun"
        assert window.sort_column.itemText(1) == "Aucun"
        assert window.sort_column.itemText(2) == "Non précisé"
    finally:
        set_language("fr")
        apply_language(window)


def test_scoped_conversation_survives_portable_analysis_relocation(window, tmp_path):
    window.create_investigation("Original case")
    original = window.active_investigation["id"]
    load(window, new_analysis(tmp_path, "A", ALERTS))
    panel = window.hayabusa_panel
    history = panel.case_history()
    conversation = history.start("Question about this sample")
    history.append(conversation, "user", "Question about this sample")
    target = tmp_path / "portable.fireblade-case"
    window.export_investigation_package(target, include_sources=True)
    wait_idle(window)
    window.import_investigation_package(target)
    wait_idle(window)
    cases, errors = window.investigation_library.list()
    assert not errors
    imported = next(data["id"] for data in cases if data["id"] != original)
    assert window.open_investigation(imported)
    wait_idle(window)
    assert window.case.path != tmp_path / "A.timeline"
    history = panel.case_history()
    assert history.latest().identifier == conversation.identifier
    assert history.latest().messages[0].text == "Question about this sample"


def test_combo_switch_language_preserves_raw_data_and_ui_captions(qt_application):
    from fireblade.ui.language import add_data_item, apply_to_items

    install(qt_application)
    combo = QComboBox()
    try:
        set_language("fr")
        combo.addItem("Aucun", "none")
        add_data_item(combo, "Aucun", "source-field")
        set_language("en")
        apply_to_items(combo)
        assert [combo.itemText(i) for i in range(2)] == ["None", "Aucun"]
        set_language("fr")
        apply_to_items(combo)
        assert [combo.itemText(i) for i in range(2)] == ["Aucun", "Aucun"]
        assert [combo.itemData(i) for i in range(2)] == ["none", "source-field"]
    finally:
        set_language("fr")
        combo.deleteLater()
