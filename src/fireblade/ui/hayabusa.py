"""The Hayabusa + AI tab of a case: findings grouped, a map of them, and the assistant.

The tab exists once per window and follows the active document. It refuses to invent
anything: before a Hayabusa analysis is loaded it says why, and it reads its content
from the DuckDB tables Fireblade already wrote.

Layout, top to bottom:

- the run section (what is loaded, how many findings, re-run);
- the selector of the three map views, then the map itself with the selected group's
  card beside it;
- the grid of groups, then the detail of the selected group and the ask box.

Every string is written in English: from 0.4.2 the product is English only, and a new
surface must not add French to the interface.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import time
from pathlib import Path

from PySide6.QtCore import Qt, QThread, QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QRadioButton,
    QSizePolicy,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from fireblade.core.assistant import (
    Assistant,
    answer,
    catalogue,
    install_model,
    install_runtime,
    write_manifest,
)
from fireblade.core.assistant_chat import Chat
from fireblade.core.assistant_history import History
from fireblade.core.case_tools import CaseTools
from fireblade.core.explain import (
    SCHEMA,
    build_pack,
    describe_without_model,
    read_answer,
    render_structured,
)
from fireblade.core.findings import finding_rows, group_alerts, group_alerts_sql, summarise
from fireblade.core.i18n import translate
from fireblade.ui.language import add_data_item
from fireblade.ui.maps import ChainMap, CircularMap, HeatMap

COLUMNS = ("Time", "Level", "Rule", "Host", "Count", "Event IDs", "MITRE")
VIEWS = (("Clock", CircularMap), ("Heat map", HeatMap), ("Chain", ChainMap))
FALLBACK_ROWS = 5_000
FALLBACK_BYTES = 8 * 1024**2


def shrinkable(label):
    """A label that may be narrower than its text.

    The panel lives in a tab, and a tab's minimum width becomes the whole window's: a
    one-line summary long enough to be useful would otherwise stop Fireblade being usable
    on a 1024-pixel screen. The full text stays in the tooltip.
    """
    label.setWordWrap(False)
    label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
    label.setMinimumWidth(0)
    label.setToolTip(label.text())
    return label


class HayabusaPanel(QWidget):
    """Findings of the loaded Hayabusa analysis, grouped and mapped."""

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.groups, self.incidents = [], []
        self.selected = -1
        self.summary = dict(groups=0, hits=0, levels={})
        self.assistant = Assistant()
        self.chat = None
        self._case_scope = None
        self._loaded_case = None
        self._fallback_case = None
        self.install_job = None
        self._request_context = None
        self._build()

    # ---------------------------------------------------------------- interface
    def _build(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 6)
        layout.setSpacing(6)

        run = QHBoxLayout()
        self.state = QLabel()
        self.state.setWordWrap(True)
        self.state.setMinimumWidth(0)
        run.addWidget(self.state, 1)
        self.rerun = QPushButton("Run Hayabusa…")
        self.rerun.setToolTip("Runs Hayabusa from the Imports tab; the results come back here.")
        self.rerun.clicked.connect(self.open_imports)
        run.addWidget(self.rerun)
        self.refresh_button = QPushButton("Refresh")
        self.refresh_button.clicked.connect(self.reload)
        run.addWidget(self.refresh_button)
        layout.addLayout(run)

        bar = QHBoxLayout()
        bar.addWidget(QLabel("View"))
        self.view_box = QComboBox()
        for label, _factory in VIEWS:
            self.view_box.addItem(label)
        self.view_box.currentIndexChanged.connect(self.change_view)
        bar.addWidget(self.view_box)
        bar.addWidget(QLabel("Grouped by"))
        self.level_box = QComboBox()
        for label, code in (
            ("All levels", None),
            ("Critical only", "critical"),
            ("High and above", "high"),
            ("Medium and above", "medium"),
        ):
            self.level_box.addItem(label, code)
        self.level_box.currentIndexChanged.connect(lambda *_: self.render())
        bar.addWidget(self.level_box)
        bar.addStretch()
        self.filter_box = QLineEdit()
        self.filter_box.setPlaceholderText("filter: rule, host, event id…")
        self.filter_box.setClearButtonEnabled(True)
        self.filter_box.textChanged.connect(lambda *_: self.render())
        bar.addWidget(self.filter_box, 1)
        layout.addLayout(bar)

        # Two columns, and both of them drag: the map beside the card and the chat, with the
        # grid as its own band under both. Each band is a splitter handle, so the analyst
        # decides how much room the day, the list and the answer get on this screen.
        self.maps = {}
        self.map_host = QWidget()
        host_layout = QVBoxLayout(self.map_host)
        host_layout.setContentsMargins(0, 0, 0, 0)
        self.map_stack = QWidget()
        self.map_layout = QVBoxLayout(self.map_stack)
        self.map_layout.setContentsMargins(0, 0, 0, 0)
        host_layout.addWidget(self.map_stack, 1)
        for _label, factory in VIEWS:
            widget = factory()
            widget.group_selected.connect(self.select_visible_group)
            widget.hide()
            self.map_layout.addWidget(widget)
            self.maps[factory] = widget
        self.map_host.setMinimumWidth(240)

        side_widget = QWidget()
        side_layout = QVBoxLayout(side_widget)
        side_layout.setContentsMargins(0, 0, 0, 0)
        self.card = QLabel()
        self.card.setWordWrap(True)
        self.card.setFrameShape(QFrame.StyledPanel)
        self.card.setMinimumHeight(38)
        self.card.setMinimumWidth(0)
        self.card.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.card.setMargin(8)
        side_layout.addWidget(self.card)
        history_row = QHBoxLayout()
        self.conversations = QComboBox()
        self.conversations.setToolTip("Conversations are saved inside this case.")
        self.conversations.activated.connect(self.open_conversation)
        history_row.addWidget(self.conversations, 1)
        self.new_conversation = QPushButton("New")
        self.new_conversation.setToolTip(
            "Start a conversation that does not carry the previous one."
        )
        self.new_conversation.clicked.connect(self.start_conversation)
        history_row.addWidget(self.new_conversation)
        side_layout.addLayout(history_row)
        self.explanation = QPlainTextEdit()
        self.explanation.setReadOnly(True)
        self.explanation.setPlaceholderText(
            "Select a finding to see what Fireblade knows about it."
        )
        self.explanation.setMinimumHeight(72)
        side_layout.addWidget(self.explanation, 1)
        ask_row = QHBoxLayout()
        self.ask = QLineEdit()
        self.ask.setPlaceholderText("Ask anything about this case…")
        self.ask.returnPressed.connect(self.ask_question)
        ask_row.addWidget(self.ask, 1)
        self.ask_button = QPushButton("Ask")
        self.ask_button.clicked.connect(self.ask_question)
        ask_row.addWidget(self.ask_button)
        side_layout.addLayout(ask_row)
        # The questions worth asking next, read from the case by core.suggestions: a small
        # model asked "what next" invents a priority, the findings do not.
        self.chips_row = QWidget()
        self.chips = QHBoxLayout(self.chips_row)
        self.chips.setContentsMargins(0, 0, 0, 0)
        self.chips.setSpacing(4)
        self.chip_buttons = []
        side_layout.addWidget(self.chips_row)
        self.assistant_state = shrinkable(QLabel())
        side_layout.addWidget(self.assistant_state)
        side_widget.setMinimumWidth(260)
        side_widget.setMaximumWidth(900)

        self.columns = QSplitter(Qt.Horizontal)
        self.columns.addWidget(self.map_host)
        self.columns.addWidget(side_widget)
        self.columns.setSizes([620, 460])
        self.columns.setStretchFactor(0, 3)
        self.columns.setStretchFactor(1, 2)
        self.columns.setChildrenCollapsible(False)

        # A handful of rows, not the whole list: the map stays readable and the rest of the
        # findings are one click away. Its height is a handle too.
        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(list(COLUMNS))
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setMinimumHeight(72)
        self.table.setMinimumWidth(0)
        self.table.itemSelectionChanged.connect(self.table_selection)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self.grid_menu)
        header = self.table.horizontalHeader()
        # Every column is draggable: a width chosen by the code cut the date in half, and the
        # analyst knows which column matters on this screen. Rule starts wide because it
        # carries the sentence, and it is the one that gives space back.
        header.setSectionResizeMode(QHeaderView.Interactive)
        self.table.setColumnWidth(0, 150)
        self.table.setColumnWidth(1, 78)
        self.table.setColumnWidth(2, 230)
        self.table.setColumnWidth(3, 84)
        self.table.setColumnWidth(4, 52)
        self.table.setColumnWidth(5, 82)
        self.table.setColumnWidth(6, 74)
        header.setStretchLastSection(False)
        header.setSectionsMovable(False)

        self.main = QSplitter(Qt.Vertical)
        self.main.addWidget(self.columns)
        self.main.addWidget(self.table)
        self.main.setSizes([430, 175])
        self.main.setStretchFactor(0, 1)
        self.main.setChildrenCollapsible(False)
        layout.addWidget(self.main, 1)

        self.actions_row = QHBoxLayout()
        self.explain_button = QPushButton("Explain this finding")
        self.explain_button.setEnabled(False)
        self.explain_button.setToolTip(
            "Ask the local model to read this finding and say what it shows."
        )
        self.explain_button.clicked.connect(self.explain_group)
        self.actions_row.addWidget(self.explain_button)
        self.setup_button = QPushButton("Set up the local model…")
        self.setup_button.setToolTip(
            "Download the engine and the weights once; everything runs offline after that."
        )
        self.setup_button.clicked.connect(self.setup_assistant)
        self.actions_row.addWidget(self.setup_button)
        self.rules_button = QPushButton(translate("Règles de détection…"))
        self.rules_button.setToolTip(
            translate(
                "Lire et ajuster les règles Hayabusa ; les changements "
                "s’appliquent à la prochaine analyse."
            )
        )
        self.rules_button.clicked.connect(self.open_rules)
        self.actions_row.addWidget(self.rules_button)
        self.progress_label = shrinkable(QLabel())
        self.actions_row.addWidget(self.progress_label, 1)
        layout.addLayout(self.actions_row)

        self.status = shrinkable(QLabel())
        self.status.setFrameShape(QFrame.StyledPanel)
        layout.addWidget(self.status)
        # The panel is a tab of the workbench, so its minimum becomes the window's.
        self.setMinimumHeight(0)
        self.assistant_state.setText(self.assistant.status().detail)
        self._answers = {}
        self._busy_since = None
        self._ticker = QTimer(self)
        self._ticker.setInterval(1000)
        self._ticker.timeout.connect(self.tick_progress)
        self._active = CircularMap
        self.maps[CircularMap].show()
        self.refresh_suggestions()

    # ---------------------------------------------------------------- content
    def showEvent(self, event):
        """Read the case again when the tab comes forward: the analyst may have run a new pass."""
        super().showEvent(event)
        QTimer.singleShot(0, self.reload_if_stale)

    def reload_if_stale(self):
        self.ensure_assistant_scope()
        case = self.analysis()
        if self._fallback_case is None and (case is not self._loaded_case or not self.groups):
            self.reload()

    def analysis(self):
        """The loaded Hayabusa analysis: the open document when it is one, else the case's."""
        case = getattr(self.window, "case", None)
        if case is None:
            return None
        headers = set(getattr(case, "headers", []))
        if {"RuleTitle", "Level", "Timestamp"}.issubset(headers):
            return case
        return None

    def assistant_scope(self):
        case = getattr(self.window, "case", None)
        if case is None:
            return None
        data = getattr(self.window, "active_investigation", None) or {}
        # Keep different imports (including same-content files) distinct, as
        # well as the same analysis used in different investigations.
        return (
            data.get("id", ""),
            str(Path(case.path).resolve()),
            case.info.get("sha256", ""),
        )

    def reset_assistant_context(self):
        self._case_scope = self.assistant_scope()
        self.chat = None
        self._answers.clear()
        self._pack = None
        self.selected = -1
        self._loaded_case = None
        self.groups, self.incidents = [], []
        self.summary = summarise([])
        self.explanation.clear()
        self.ask.clear()
        self.maps[ChainMap].set_pack(None)
        self.refresh_conversations()
        self.render()
        self.refresh_suggestions()
        self.update_assistant_controls()

    def ensure_assistant_scope(self):
        if self.assistant_scope() != self._case_scope:
            self.reset_assistant_context()

    def update_assistant_controls(self):
        available = self._busy_since is None
        has_pack = bool(getattr(self, "_pack", None) and self._pack.facts)
        ready = available and self.assistant.status().can_answer
        self.explain_button.setEnabled(ready and has_pack)
        self.ask_button.setEnabled(ready and getattr(self.window, "case", None) is not None)
        self.conversations.setEnabled(available)
        self.new_conversation.setEnabled(available)

    def reload(self):
        if self._fallback_case is not None:
            return
        self.ensure_assistant_scope()
        case = self.analysis()
        self._loaded_case = case
        self.groups, self.incidents = [], []
        self.summary = summarise([])
        self.selected = -1
        self._pack = None
        self.explanation.clear()
        self.maps[ChainMap].set_pack(None)
        self.update_assistant_controls()
        self.mode = "none"
        if case is None:
            self.refresh_suggestions()
            self.state.setText(
                "No Hayabusa analysis is loaded. Parse a collection in Imports, then click "
                "Run Hayabusa; Fireblade keeps every alert and this tab reads them."
            )
            self.render()
            return
        # DuckDB handles large analyses without loading the input into Python.
        try:
            with case.operation():
                groups, incidents = group_alerts_sql(case)
        except Exception as exc:
            self.start_bounded_fallback(case, str(exc))
            return
        self.show_findings(groups, incidents, "sql")

    def show_findings(self, groups, incidents, mode):
        self.groups, self.incidents, self.mode = groups, incidents, mode
        self.summary = summarise(self.groups)
        self.selected = -1
        self.refresh_suggestions()
        # 'incident' is a word the French heuristic flags, so the sentence avoids it.
        self.state.setText(
            "%d alerts grouped into %d findings over %d time windows (%s)."
            % (
                self.summary["hits"],
                self.summary["groups"],
                len(self.incidents),
                "grouped in DuckDB" if self.mode == "sql" else "grouped in memory",
            )
        )
        self.render()

    def start_bounded_fallback(self, case, sql_error):
        self._fallback_case = case
        self.refresh_button.setEnabled(False)
        self.state.setText(
            "DuckDB grouping failed. Checking whether the bounded fallback can read this table…"
        )
        self.render()

        def work():
            rows = self.read_rows(case)
            groups, incidents = group_alerts(rows)
            for group in groups:
                # The Python grouping returns sample positions; callers use row IDs.
                group.samples = [rows[index]["__row_id"] for index in group.samples]
            return groups, incidents

        def release():
            self._fallback_case = None
            self.refresh_button.setEnabled(True)
            return self._loaded_case is case and self.analysis() is case

        def done(result):
            if release():
                self.show_findings(*result, "python")

        def failed(message="Grouping was interrupted"):
            if release():
                self.state.setText(
                    f"The Hayabusa table could not be grouped: {message} ({sql_error})"
                )
                self.refresh_suggestions()
                self.render()

        self.window.run(work, done, on_error=failed, on_cancel=failed)

    def read_rows(self, case):
        """Read the complete fallback population only if it fits both input budgets."""
        headers = list(case.headers)
        wanted = self.wanted_columns(case)
        columns = [
            case.column(headers.index(name)) if name != "__row_id" else "__row_id"
            for name in wanted
        ]
        projection = ",".join(f"{column} AS value_{index}" for index, column in enumerate(columns))
        population = f"SELECT {projection} FROM events LIMIT {FALLBACK_ROWS + 1}"
        widths = "+".join(
            f"coalesce(octet_length(encode(CAST(value_{index} AS VARCHAR))), 0)"
            for index in range(len(columns))
        )
        with case.operation():
            count, size = case.db.execute(
                f"SELECT count(*), coalesce(sum({widths}), 0) FROM ({population}) AS bounded"
            ).fetchone()
            if count > FALLBACK_ROWS or size > FALLBACK_BYTES:
                raise ValueError(
                    "The complete table exceeds the fallback limit (5,000 alerts or 8 MiB)"
                )
            return [dict(zip(wanted, values)) for values in case.db.execute(population).fetchall()]

    def visible_groups(self):
        floors = {
            "critical": ["critical"],
            "high": ["critical", "high"],
            "medium": ["critical", "high", "medium"],
        }
        allowed = floors.get(self.level_box.currentData())
        text = self.filter_box.text().strip().casefold()
        result = []
        for index, group in enumerate(self.groups):
            if allowed and group.level not in allowed:
                continue
            if (
                text
                and text
                not in " ".join(
                    (
                        group.title,
                        group.host,
                        " ".join(group.event_ids),
                        group.techniques,
                        group.tactics,
                    )
                ).casefold()
            ):
                continue
            result.append((index, group))
        return result

    def render(self):
        visible = self.visible_groups()
        self.fill_table(visible)
        widget = self.maps[self._active]
        widget.set_data([group for _index, group in visible], self.incidents)
        if self.selected not in self._visible and visible:
            self.select_group(visible[0][0])
        else:
            if not visible:
                self.selected = -1
                self._pack = None
                self.explanation.clear()
                widget.select("")
                self.maps[ChainMap].set_pack(None)
                self.update_assistant_controls()
            self.show_card()
        levels = self.summary.get("levels", {})
        self.status.setText(
            "critical %d · high %d · medium %d · low %d · info %d   |   showing %d of %d"
            % (
                levels.get("critical", 0),
                levels.get("high", 0),
                levels.get("medium", 0),
                levels.get("low", 0),
                levels.get("informational", 0),
                len(visible),
                len(self.groups),
            )
        )

    def fill_table(self, visible):
        self.table.blockSignals(True)
        self.table.setRowCount(len(visible))
        for row, (index, group) in enumerate(visible):
            values = (
                group.start.strftime("%Y-%m-%d %H:%M:%S") if group.start else "no date",
                group.level,
                group.title,
                group.host,
                str(group.count),
                ", ".join(group.event_ids[:4]),
                group.techniques or group.tactics,
            )
            for column, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                if column == 4:
                    item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                item.setData(Qt.UserRole, index)
                self.table.setItem(row, column, item)
        self.table.blockSignals(False)
        self._visible = [index for index, _group in visible]

    def change_view(self, _index):
        factory = VIEWS[max(0, self.view_box.currentIndex())][1]
        self._active = factory
        for klass, widget in self.maps.items():
            widget.setVisible(klass is factory)
        self.render()

    # ---------------------------------------------------------------- selection
    def select_visible_group(self, index):
        if 0 <= index < len(self._visible):
            self.select_group(self._visible[index])

    def select_group(self, index):
        if not 0 <= index < len(self.groups):
            return
        self.selected = index
        group = self.groups[index]
        for row, visible_index in enumerate(getattr(self, "_visible", [])):
            if visible_index == index:
                self.table.blockSignals(True)
                self.table.selectRow(row)
                self.table.blockSignals(False)
                break
        self.maps[self._active].select(group.key)
        self.show_explanation(group)
        self.show_card()

    def table_selection(self):
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return
        item = self.table.item(rows[0].row(), 0)
        if item is not None:
            self.select_group(int(item.data(Qt.UserRole)))

    def current_group(self):
        return self.groups[self.selected] if 0 <= self.selected < len(self.groups) else None

    def group_rows(self, group):
        """The alert rows of one finding, read by identifier, bounded by the pack."""
        case = self.analysis()
        if case is None or case is not self._loaded_case:
            return []
        ids = [int(value) for value in group.samples][:200]
        if not ids:
            return []
        wanted = self.wanted_columns(case)
        columns = ",".join(
            "__row_id" if name == "__row_id" else case.column(case.headers.index(name))
            for name in wanted
        )
        placeholders = ",".join("?" for _ in ids)
        with case.operation():
            rows = case.db.execute(
                "SELECT %s FROM events WHERE __row_id IN (%s) ORDER BY __row_id"
                % (columns, placeholders),
                ids,
            ).fetchall()
        return [dict(zip(wanted, values)) for values in rows]

    def wanted_columns(self, case):
        names = [
            name
            for name in (
                "Timestamp",
                "RuleTitle",
                "Level",
                "Computer",
                "Channel",
                "EventID",
                "MitreTactics",
                "MitreTags",
                "Details",
                "DetailsShort",
                "RuleID",
                "RuleFile",
                "EvtxFile",
                "RecordID",
            )
            if name in case.headers
        ]
        return ["__row_id"] + names

    def tick_progress(self):
        """A model call takes a minute: the panel says how long it has been running."""
        if self._busy_since is None:
            return
        elapsed = int(time.monotonic() - self._busy_since)
        self.progress_label.setText("The local model is reading this finding - %d s" % elapsed)

    def show_explanation(self, group):
        pack = build_pack(group, self.group_rows(group), self.groups, self.incidents)
        pack.links = []
        self._pack = pack
        chain = self.maps[ChainMap]
        chain.set_pack(pack)
        self.update_assistant_controls()
        text = describe_without_model(pack)
        remembered = self._answers.get(group.key)
        if remembered:
            text += "\n\n--- local assistant ---\n" + remembered
        elif self.assistant.status().enabled:
            text += "\n\nAssistant: " + self.assistant.status().detail
        self.explanation.setPlainText(text)

    def show_card(self):
        group = self.current_group()
        if group is None:
            self.card.setText("No finding selected.")
            return
        window = "context ±5 min" if group.start else "no usable timestamp"
        self.card.setText(
            "<b>%s</b> · %s · %s<br>%d occurrence(s) between %s and %s · %s"
            % (
                group.title.replace("&", "&amp;"),
                group.level,
                group.host or "unknown host",
                group.count,
                group.start.strftime("%H:%M:%S") if group.start else "—",
                group.end.strftime("%H:%M:%S") if group.end else "—",
                window,
            )
        )

    def refresh_suggestions(self):
        """Rewrite the suggestion chips from what the case now holds."""
        from fireblade.core.i18n import translate
        from fireblade.core.suggestions import suggest

        for button in self.chip_buttons:
            button.deleteLater()
        self.chip_buttons = []
        workspace = None
        case = getattr(self.window, "active_investigation", None)
        if case is not None and getattr(self.window, "case", None) is not None:
            try:
                from fireblade.core import case_workspace

                workspace = case_workspace.load(
                    self.window.investigation_library.folder(case["id"])
                )
            except (OSError, ValueError):
                workspace = None
        for question in suggest(list(getattr(self, "groups", []) or []), workspace, limit=3):
            text = translate(question)
            button = QPushButton(text)
            button.setFlat(True)
            button.setCursor(Qt.PointingHandCursor)
            button.setToolTip(text)
            button.setStyleSheet("text-align:left;color:#457b9d;")
            button.clicked.connect(lambda _checked=False, value=text: self.use_suggestion(value))
            self.chips.addWidget(button, 1)
            self.chip_buttons.append(button)
        self.chips_row.setVisible(bool(self.chip_buttons))

    def use_suggestion(self, question):
        """A chip only fills the box: nothing is sent until the analyst presses Ask."""
        self.ask.setText(question)
        self.ask.setFocus()

    def ask_question(self):
        """Talk to the assistant: the whole case is in reach, a selection is not required."""
        self.ensure_assistant_scope()
        text = self.ask.text().strip()
        if not text or self._busy_since is not None:
            return
        self.ask.clear()
        self.explanation.appendPlainText("\nYou: " + text)
        self.run_chat(text)

    def finding_rows(self):
        """The detections as plain dicts: the assistant reads the same list the table shows."""
        rows = []
        for group in getattr(self, "groups", []) or []:
            rows.append(
                dict(
                    key=group.key,
                    level=group.level,
                    title=group.title,
                    host=group.host,
                    count=group.count,
                    start=group.start.isoformat(sep=" ", timespec="seconds")
                    if group.start
                    else "unknown",
                )
            )
        rows.sort(
            key=lambda item: (
                item["level"] != "critical",
                item["level"] != "high",
                item["level"] != "medium",
                item["start"],
            )
        )
        return rows

    def selection_brief(self):
        """The finding on screen, handed to the assistant as the words and rows it holds."""
        pack = getattr(self, "_pack", None)
        if pack is None or not pack.facts:
            return ""
        lines = [
            "SELECTED FINDING: [%s] %s on %s, %s, %s occurrence(s)"
            % (pack.level, pack.title, pack.host, pack.start, pack.count)
        ]
        for row in pack.facts[:8]:
            lines.append("  %s %s id=%s %s" % (row.stamp, row.host, row.event_id, row.text[:180]))
        return "\n".join(lines)

    def case_history(self):
        """The conversations of this case, read from the case folder, not from the window."""
        case = getattr(self.window, "case", None)
        if case is None:
            return None
        try:
            _, analysis, digest = self.assistant_scope()
            if not re.fullmatch(r"[0-9a-f]{64}", digest):
                raise ValueError("The analysis has no verified source fingerprint")
            data = getattr(self.window, "active_investigation", None)
            # Old unscoped assistant/*.jsonl files have no demonstrable
            # analysis identity. Leave them in place, but never attach them
            # automatically to a different source's conversation.
            if data:
                from fireblade.core.layout import write_json

                folder = self.window.investigation_library.folder(data["id"])
                indices = [
                    root / "assistant" / "scopes.json"
                    for root in (folder, folder / "case-extra")
                    if (root / "assistant" / "scopes.json").exists()
                ]
                if len(indices) > 1:
                    raise ValueError("Ambiguous assistant history locations")
                index = indices[0] if indices else folder / "assistant" / "scopes.json"
                root = index.parent
                if root.is_symlink() or index.is_symlink():
                    raise ValueError("Linked assistant history location")
                scopes = {}
                if index.exists():
                    if index.stat().st_size > 1024 * 1024:
                        raise ValueError("Assistant history index too large")
                    scopes = json.loads(index.read_text(encoding="utf-8"))
                    if (
                        not isinstance(scopes, dict)
                        or any(
                            not isinstance(path, str)
                            or not isinstance(entry, dict)
                            or not re.fullmatch(r"[0-9a-f]{64}", str(entry.get("key", "")))
                            or not re.fullmatch(
                                r"[0-9a-f]{64}", str(entry.get("source_sha256", ""))
                            )
                            for path, entry in scopes.items()
                        )
                        or len({entry["key"] for entry in scopes.values()}) != len(scopes)
                    ):
                        raise ValueError("Invalid assistant history identity index")
                entry = scopes.get(analysis)
                if entry is None or entry["source_sha256"] != digest:
                    entry = dict(source_sha256=digest, key=secrets.token_hex(32))
                    scopes[analysis] = entry
                    root.mkdir(parents=True, exist_ok=True)
                    write_json(index, scopes, max_bytes=1024 * 1024)
                key = entry["key"]
            else:
                root = Path(case.path).resolve().parent / "assistant"
                key = hashlib.sha256(json.dumps((analysis, digest)).encode("utf-8")).hexdigest()
            if root.is_symlink() or (root / key).is_symlink():
                raise ValueError("Linked assistant conversation location")
            return History(case.path, folder=root / key)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            self.status.setText("Assistant history unavailable: " + str(exc))
            return None

    def refresh_conversations(self, select=""):
        """The list the analyst sees: one line per conversation, newest first."""
        history = self.case_history()
        self._conversations = history.conversations() if history is not None else []
        self.conversations.blockSignals(True)
        self.conversations.clear()
        self.conversations.addItem("New conversation", "")
        for conversation in self._conversations:
            when = conversation.updated[11:16] if len(conversation.updated) >= 16 else ""
            label = conversation.title if not when else "%s  ·  %s" % (conversation.title, when)
            add_data_item(self.conversations, label, conversation.identifier)
        index = self.conversations.findData(select)
        self.conversations.setCurrentIndex(max(0, index))
        self.conversations.blockSignals(False)

    def open_conversation(self, index=0):
        """Reopen what was said in this case, and keep going from there."""
        self.ensure_assistant_scope()
        if self._busy_since is not None:
            return
        identifier = self.conversations.itemData(index) or ""
        if not identifier:
            self.start_conversation()
            return
        history = self.case_history()
        conversation = history.load(identifier) if history is not None else None
        if conversation is None:
            self.explanation.appendPlainText("That conversation could not be read.")
            return
        self.chat = Chat(
            str(self.assistant.root), self.case_tools(), history=history, conversation=conversation
        )
        self.explanation.clear()
        for message in conversation.messages:
            if message.role == "user":
                self.explanation.appendPlainText("You: " + message.text)
            else:
                self.explanation.appendPlainText("\n" + message.text)
        self.explanation.verticalScrollBar().setValue(
            self.explanation.verticalScrollBar().maximum()
        )

    def start_conversation(self):
        self.ensure_assistant_scope()
        if self._busy_since is not None:
            return
        self.chat = None
        self.explanation.clear()
        self.explanation.setPlaceholderText("Ask anything about this case.")
        self.conversations.setCurrentIndex(0)
        self.refresh_conversations()

    def case_tools(self):
        """The case as the assistant can read it: a bounded query on the open connection."""
        case = getattr(self.window, "case", None)
        findings = self.finding_rows()
        selection = self.selection_brief()
        inventory = self.case_inventory()
        if case is None:
            return CaseTools(lambda sql, params: [])

        def query(sql, params):
            with case.lock:
                return case.db.execute(sql, params).fetchall()

        return CaseTools(
            query,
            findings=lambda: findings,
            context=lambda: selection,
            inventory=lambda: inventory,
        )

    def case_inventory(self):
        """The other analyses of the case, named: one analysis is not the whole case."""
        documents = [
            *getattr(self.window, "documents", []),
            *getattr(self.window, "closed_documents", []),
        ]
        if len(documents) < 2:
            return ""
        active = str(getattr(getattr(self.window, "case", None), "path", ""))
        names = []
        for document in documents:
            path = str(getattr(document, "path", ""))
            if path == active:
                continue
            info = getattr(document, "source_info", None)
            if info is None and isinstance(document, dict):
                info = document.get("source_info") or {}
            info = info or {}
            name = Path(str(info.get("path", path))).name
            rows = info.get("rows")
            names.append(name + (" (%s rows)" % rows if rows not in (None, "") else ""))
        if not names:
            return ""
        return (
            "The case also holds: "
            + ", ".join(names[:12])
            + ". The rows above come from the analysis open in the window; say so if the "
            "question is about one of the others."
        )

    def run_chat(self, question):
        """One conversation turn from a worker thread, with the lookups the model asked for."""
        self.ensure_assistant_scope()
        status = self.assistant.status()
        if self._busy_since is not None:
            self.progress_label.setText("An operation is already running; try again after it.")
            self.explanation.appendPlainText(
                "\nA question is already running: this one was not sent."
            )
            return
        if not status.can_answer or getattr(self.window, "case", None) is None:
            self.explanation.appendPlainText(
                "\nThe local assistant cannot answer in this context: " + status.detail
            )
            return
        if self.chat is None or self.chat.root != str(self.assistant.root):
            history = self.case_history()
            identifier = self.conversations.currentData()
            conversation = history.load(identifier) if history is not None and identifier else None
            self.chat = Chat(
                str(self.assistant.root),
                self.case_tools(),
                history=history,
                conversation=conversation,
            )
        else:
            # A connection or selected finding may have changed since the last
            # turn; rebind the read-only tools to this turn's actual evidence.
            self.chat.tools = self.case_tools()
        self._busy_since = time.monotonic()
        self._request_context = (self.assistant_scope(), self._pack)
        self._ticker.start()
        self.update_assistant_controls()
        self.progress_label.setText("The local model is reading the case…")
        chat = self.chat
        self.window.run(
            lambda: chat.ask(question),
            self.chat_ready,
            on_error=self.chat_failed,
            on_cancel=lambda: self.chat_failed("Cancelled"),
        )

    def finish_assistant_request(self):
        scope, pack = self._request_context or (None, None)
        self._request_context = None
        self._busy_since = None
        self._ticker.stop()
        self.progress_label.setText("")
        self.update_assistant_controls()
        # Even a group with the same key may belong to another document or a
        # rebuilt snapshot. Never attribute its result to the new selection.
        return scope == self.assistant_scope() and pack is self._pack

    def chat_ready(self, turn):
        belongs = self.finish_assistant_request()
        self._engine_used = True
        if not belongs:
            self.progress_label.setText("Answer stored in its original conversation.")
            self.refresh_conversations()
            return
        if turn is None or not getattr(turn, "text", ""):
            self.explanation.appendPlainText("The local assistant did not answer.")
            return
        self.refresh_conversations(getattr(turn, "conversation", "") or "")
        lines = [turn.text]
        if turn.steps:
            lines.append(
                "Read: "
                + ", ".join("%s (%d row(s))" % (step.tool, step.rows) for step in turn.steps)
            )
        lines.append("(%s s)" % turn.seconds)
        self.explanation.appendPlainText("\n" + "\n".join(lines))

    def chat_failed(self, error):
        if self.finish_assistant_request():
            self.explanation.appendPlainText("\nThe local assistant failed: %s" % error)

    def explain_group(self):
        """Explain the selected finding with the local model, without freezing the window."""
        pack = getattr(self, "_pack", None)
        if pack is None or self.current_group() is None:
            return
        self.run_assistant("")

    def run_assistant(self, question):
        """One model call from a worker thread; both the button and the box go through it."""
        self.ensure_assistant_scope()
        pack = getattr(self, "_pack", None)
        status = self.assistant.status()
        if self._busy_since is not None:
            # window.run queues a second job instead of refusing it, and two model calls
            # against one engine would only make both slower.
            self.progress_label.setText("An operation is already running; try again after it.")
            self.explanation.appendPlainText(
                "\nA question is already running: this one was not sent."
            )
            return
        if pack is None or not status.can_answer:
            self.explanation.appendPlainText("The local assistant cannot answer: " + status.detail)
            return
        if not question:
            self.explanation.appendPlainText(
                "\nLocal assistant, reading %d event(s) of this finding…" % len(pack.facts)
            )
        self._pending_question = question
        self._busy_since = time.monotonic()
        self._request_context = (self.assistant_scope(), pack)
        self.update_assistant_controls()
        self._ticker.start()
        first = not getattr(self, "_engine_used", False)
        self.progress_label.setText(
            "Loading the local model…"
            if first
            else "The local model is reading %d event(s)…" % len(pack.facts)
        )
        self.window.run(
            lambda: answer(str(self.assistant.root), pack, question, schema=SCHEMA),
            self.explanation_ready,
            on_error=self.explanation_failed,
            on_cancel=lambda: self.explanation_failed("Cancelled"),
        )

    def explanation_ready(self, result):
        pack = self._request_context[1]
        belongs = self.finish_assistant_request()
        self._engine_used = True
        question = getattr(self, "_pending_question", "")
        self._pending_question = ""
        if not belongs:
            self.progress_label.setText("Selection changed; the previous answer was not attached.")
            return
        if not result or not result.get("ok"):
            self.explanation.appendPlainText(
                "The local assistant did not answer: %s"
                % ((result or {}).get("text") or "no reason given")
            )
            return
        decoded = read_answer(result.get("text", ""), pack)
        structured = decoded.get("structured") or {}
        structured["links"] = structured.get("links") or []
        pack.links = structured["links"]
        self.maps[ChainMap].set_pack(pack)
        lines = []
        if decoded.get("valid"):
            lines.append(render_structured(structured))
        else:
            lines.append(
                "The draft was discarded: "
                + "; ".join(decoded.get("dropped") or ["the answer could not be read"])
            )
        for item in decoded.get("dropped") or []:
            lines.append("Dropped: " + item)
        cost = "%s s" % result.get("seconds")
        if result.get("completion_tokens"):
            cost += " · %s tokens out" % result["completion_tokens"]
        if question:
            cost += " · answer to your question"
        rendered = "\n".join(lines) + "\n(" + cost + ")"
        start = len(self.explanation.toPlainText())
        self.explanation.appendPlainText("\n" + rendered)
        # An answer that arrives below the fold looks like no answer at all: bring its first
        # line into view (the end of a long answer is not what an analyst wants to land on),
        # and leave a line saying it landed even when the box is scrolled back up.
        cursor = self.explanation.textCursor()
        cursor.setPosition(min(start + 1, len(self.explanation.toPlainText())))
        self.explanation.setTextCursor(cursor)
        self.explanation.ensureCursorVisible()
        self.progress_label.setText(
            "Answered in %s s - %s" % (result.get("seconds", 0), "read it below")
        )
        if pack is not None and decoded.get("valid"):
            self._answers[pack.group_key] = rendered

    def explanation_failed(self, message):
        self._pending_question = ""
        if self.finish_assistant_request():
            self.explanation.appendPlainText("The local assistant failed: %s" % message)

    # ---------------------------------------------------------------- installation
    def open_rules(self):
        from pathlib import Path

        from fireblade.ui.hayabusa_rules_dialog import HayabusaRulesDialog

        pack = self.window.toolpack() if hasattr(self.window, "toolpack") else None
        root = Path(getattr(pack, "root", "")) / "Hayabusa" / "rules" if pack else None
        if root is None or not root.is_dir():
            self.window.error(
                translate(
                    "Les règles Hayabusa ne sont pas installées dans cette "
                    "construction : rien à modifier."
                )
            )
            return
        HayabusaRulesDialog(root, self).exec()

    def setup_assistant(self):
        """Fetch the engine and the weights, with a progress the analyst can read."""
        if self.install_job is not None:
            return
        chooser = ModelChooser(self.assistant.status().available_mb, self)
        if chooser.exec() != QDialog.DialogCode.Accepted:
            chooser.deleteLater()
            return
        model = chooser.model()
        chooser.deleteLater()
        if model is None:
            return
        self.setup_button.setEnabled(False)
        self.progress_label.setText("Starting the download of %s…" % model)
        job = InstallJob(self, model)
        self.install_job = job
        job.progress.connect(self.install_progress)
        job.done.connect(self.install_done)
        job.failed.connect(self.install_failed)
        job.finished.connect(self.install_finished)
        job.start()

    def install_progress(self, received, total):
        if total:
            self.progress_label.setText(
                "%d%% of %s MB downloaded · the window stays usable"
                % (int(100 * received / total), round(total / 1024 / 1024))
            )
        else:
            self.progress_label.setText("%s MB downloaded" % round(received / 1024 / 1024))

    def install_done(self, root):
        self.assistant = Assistant(root)
        status = self.assistant.status()
        self.assistant_state.setText(status.detail)
        self.progress_label.setText("Installed · " + status.state)
        group = self.current_group()
        if group is not None:
            self.show_explanation(group)

    def install_failed(self, message):
        self.setup_button.setEnabled(self.install_job is None)
        self.progress_label.setText("")
        self.explanation.appendPlainText("Installation failed: %s" % message)

    def install_finished(self):
        job = self.install_job
        self.install_job = None
        self.setup_button.setEnabled(True)
        job.deleteLater()

    # ---------------------------------------------------------------- the grid
    def open_imports(self):
        index = self.window.workbench.indexOf(getattr(self.window, "detection_panel", None))
        if index >= 0:
            self.window.workbench.setCurrentIndex(index)

    def grid_menu(self, point):
        index = self.table.indexAt(point).row()
        if index < 0:
            return
        item = self.table.item(index, 0)
        group = self.groups[int(item.data(Qt.UserRole))]
        menu = QMenu(self)
        menu.addAction("Show the alerts in the grid", lambda: self.open_in_grid(group))
        sample_count = len(group.samples)
        whole = self.mode == "sql" and group.count <= 100_000 or sample_count == group.count
        label = (
            "Bookmark every alert of this finding"
            if whole
            else f"Bookmark {sample_count} sampled alerts of this finding ({group.count} total)"
        )
        menu.addAction(label, lambda: self.bookmark(group))
        menu.exec(self.table.viewport().mapToGlobal(point))

    def open_in_grid(self, group):
        """Leave this tab and search the case's own grid for the rule's alerts."""
        window = self.window
        if not window.documents or window.case is None:
            return
        target = next(
            (
                i
                for i, snapshot in enumerate(window.documents)
                if snapshot.path == str(window.case.path)
            ),
            0,
        )
        window.switch_document(target)
        QTimer.singleShot(0, lambda: self.apply_search(group))

    def apply_search(self, group):
        """One search on the rule title, so the alert appears selected rather than hunted."""
        window = self.window
        if not getattr(window, "model", None):
            return
        window.search.setText(group.title or "")
        window.search.returnPressed.emit()
        window.workbench.setCurrentIndex(0)

    def bookmark(self, group):
        case = self.analysis()
        if (
            case is None
            or case is not self._loaded_case
            or not any(item is group for item in self.groups)
        ):
            return
        try:
            # SQL findings can resolve their complete row population. Large
            # findings and fallback samples are explicitly bounded.
            if self.mode == "sql" and group.count <= 100_000:
                with case.operation():
                    recent, _ = group_alerts_sql(case)
                    current = next((item for item in recent if item.key == group.key), None)
                    if current is None or current.count != group.count:
                        raise ValueError("The finding population changed; refresh the findings.")
                    ids = finding_rows(case, current, limit=100_000)
            else:
                ids = list(dict.fromkeys(int(value) for value in group.samples))
            if not ids:
                self.status.setText("Bookmarking needs the row identifiers of this analysis.")
                return
            case.bookmark_many(ids, mode="mark")
        except Exception as exc:
            self.status.setText("Bookmarking failed: %s" % exc)
            return
        self.window.apply()
        self.status.setText(
            "Bookmarked %d of %d alert(s) of this finding%s."
            % (len(ids), group.count, " (sample only)" if len(ids) != group.count else "")
        )


class ModelChooser(QDialog):
    """Which model to install: the smallest that works is not always the one wanted.

    The weights decide how well the assistant follows an instruction, and the machine
    decides how large they can be, so both facts are on screen before anything is
    downloaded. Nothing is preselected that this machine cannot run.
    """

    def __init__(self, available_mb=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Install the local model")
        self.resize(560, 320)
        layout = QVBoxLayout(self)
        intro = QLabel(
            "Everything runs offline after this download. The larger the model, "
            "the better it follows instructions, and the slower it answers on a "
            "machine without a graphics card."
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)
        self.buttons = []
        entries = catalogue()
        fits = lambda spec: available_mb is None or available_mb >= spec["weights_mb"] + 1300
        for spec in entries:
            radio = QRadioButton("%s  -  %s" % (spec["name"], spec["label"]))
            radio.setToolTip("%s GB to download" % round(spec["bytes"] / 1024**3, 1))
            radio.setEnabled(fits(spec))
            self.buttons.append((radio, spec["name"]))
            layout.addWidget(radio)
            if not fits(spec):
                radio.setText(radio.text() + "  (needs more memory than this machine has)")
        chosen = next((radio for radio, _name in self.buttons if radio.isEnabled()), None)
        preferred = next(
            (
                radio
                for radio, name in self.buttons
                if radio.isEnabled() and name == "Qwen3-4B-Instruct-2507"
            ),
            None,
        )
        selected = preferred or chosen
        if selected is not None:
            selected.setChecked(True)
        layout.addStretch(1)
        box = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        box.button(QDialogButtonBox.Ok).setText("Download")
        box.button(QDialogButtonBox.Ok).setEnabled(selected is not None)
        box.button(QDialogButtonBox.Cancel).setText("Cancel")
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)
        layout.addWidget(box)

    def model(self):
        for radio, name in self.buttons:
            if radio.isChecked():
                return name
        return None


class InstallJob(QThread):
    """Download outside the UI thread: 1.6 GB over a home link is minutes, not seconds."""

    progress = Signal(object, object)
    done = Signal(str)
    failed = Signal(str)

    def __init__(self, panel, model=None):
        super().__init__(panel)
        self.panel = panel
        self.model = model or panel.assistant.model

    def run(self):
        try:
            root = self.panel.assistant.root
            install_runtime(
                root, progress=lambda received, total: self.progress.emit(received, total)
            )
            weights = install_model(
                root,
                model=self.model,
                progress=lambda received, total: self.progress.emit(received, total),
            )
            write_manifest(root, enabled=True, model=self.model, weights=weights.name)
            self.done.emit(str(root))
        except Exception as exc:  # a failed download must reach the panel, not the log
            self.failed.emit("%s: %s" % (type(exc).__name__, exc))
