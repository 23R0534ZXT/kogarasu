"""The Host client carries the surfaces HOST-PARITY.md claims.

A parity claim is only as good as the thing it points at: these tests read the
client files and fail when a menu entry exists without its handler, or when a
handler exists without its entry. They are the cheap half of the proof; the
browser pass is the other half.
"""

import re
from pathlib import Path

WEB = Path(__file__).resolve().parents[2] / "src" / "fireblade" / "web"
APP = WEB / "static" / "app.js"
INDEX = WEB / "static" / "index.html"
SERVICE = WEB / "service.py"
SERVER = WEB / "server.py"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_the_row_menu_offers_every_cell_action():
    """One entry in the menu, one handler in the switch, for each action."""
    js, html = _read(APP), _read(INDEX)
    actions = (
        "cell-json",
        "copy-value",
        "copy-row",
        "filter-value",
        "exclude-value",
        "sort-asc",
        "sort-desc",
        "group-by-column",
        "pin-column",
        "hide-column",
        "mark-selection",
        "unmark-selection",
        "rule-from-cell",
        "pivot",
        "cell-note",
        "note-selection",
        "search-value",
        "correlate-value",
    )
    for action in actions:
        assert f'data-act="{action}"' in html, f"no menu entry for {action}"
        assert f'case "{action}":' in js, f"no handler for {action}"


def test_the_import_dialog_offers_the_csv_options():
    """The desktop offers a separator and an encoding; so does the Host."""
    js, html = _read(APP), _read(INDEX)
    assert 'id="preview-delimiter"' in html
    assert 'id="preview-encoding"' in html
    for name in ("fillCsvOptions", "csvOptions", "refreshPreviews"):
        assert f"function {name}(" in js, name
    # The choice must reach the service on both preview routes and on the import.
    assert 'body.append("delimiter"' in js and 'body.append("encoding"' in js
    # previewFiles, previewServerPath, refreshPreviews and confirmImport all read them.
    assert js.count("csvOptions()") >= 3


def test_the_grid_selects_a_range_and_a_selection():
    js = _read(APP)
    assert "function selectRow(" in js
    assert "event.shiftKey" in js and "event.ctrlKey" in js
    assert "function selectedIds(" in js
    assert "function markSelection(" in js
    # A mark is a note: the import must not invent a bookmark without one.
    assert "postBookmark(" in js


def test_the_grouped_view_draws_its_chart():
    js, html = _read(APP), _read(INDEX)
    assert 'id="group-chart"' in html
    assert "function renderGroupChart(" in js
    # Drawn from the same page of groups as the table, not from a second request.
    assert "state.rows.slice(0, CHART_ROWS)" in js
    assert "renderGroupChart();" in js
    assert 'if (!state.grouped) $("group-chart").hidden = true;' in js
    # `display:flex` beats the [hidden] attribute: the panel must hide itself.
    css = (WEB / "static" / "app.css").read_text(encoding="utf-8")
    assert ".group-chart[hidden]{display:none}" in css


def test_a_column_can_be_frozen_on_either_edge():
    js, html = _read(APP), _read(INDEX)
    assert 'data-act="pin-column"' in html
    assert 'data-act="pin-column-right"' in html
    assert "function pinOffsets(" in js
    assert "state.pinnedRight" in js
    # The offsets accumulate real widths, or two pinned columns overlap.
    assert "offset += header.offsetWidth;" in js
    assert "applyPinning();" in js


def test_a_hayabusa_finding_opens_and_marks_its_alerts():
    js = _read(APP)
    assert "function showFindingInGrid(" in js
    assert "function markFinding(" in js
    assert 'data-want="show"' in js and 'data-want="mark"' in js
    assert 'data-want="evidence"' in js
    assert "/bookmark-finding" in js
    assert "/detection/" in js and "/sources" in js
    # The run adds its alert analysis to the case: the client must not leave the tab.
    assert "const detail = await api(`/api/cases/${id}?include_headers=false`);" in js
    assert "await loadFindings(true);" in js


def test_the_compatibility_dialog_lists_and_installs_profiles():
    js, html = _read(APP), _read(INDEX)
    assert 'id="compat-modal"' in html
    assert 'data-act="plugin-install"' in html
    assert 'data-act="profile-create"' in html
    for name in (
        "openCompatibility",
        "loadCompatibility",
        "installPluginFile",
        "createProfileFromAnalysis",
    ):
        assert f"function {name}(" in js, name
    assert '"/api/plugins"' in js
    assert "/profiles`" in js


def test_the_evtx_actions_only_appear_for_an_alert_analysis():
    js, html = _read(APP), _read(INDEX)
    assert 'data-act="alert-context"' in html and 'data-act="alert-source"' in html
    assert "function isAlertAnalysis(" in js
    assert "function showAlertContext(" in js and "function openSourceEvent(" in js
    assert "Fireblade_EVTX_Source" in js
    # A menu entry hidden for every analysis would be a dead control.
    assert "item.hidden = !alerts;" in js
    assert "/rows/${row}/context" in js
    assert 'id="alert-evidence-modal"' in html and 'id="alert-evidence-open"' in html
    assert "/rows/${row}/alert-evidence" in _read(APP.with_name("alert-evidence.js"))


def test_the_timeline_offers_the_three_date_readings():
    js, html = _read(APP), _read(INDEX)
    assert 'id="timeline-dates"' in html
    assert "function renderTimelineDates(" in js
    assert "function applyTimelineDates(" in js
    for value in ('value="auto"', 'value="none"', 'value="split"'):
        assert value in js, value
    assert 'list="timeline-zones"' in js


def test_the_palette_offers_presets_and_custom_colours():
    js, html, css = (
        _read(APP),
        _read(INDEX),
        (WEB / "static" / "app.css").read_text(encoding="utf-8"),
    )
    assert 'id="palette-theme"' in html
    for value in ('value="light"', 'value="dark"', 'value="custom"'):
        assert value in html, value
    # The six colours of the desktop's own dialog, in its order.
    for key in ("window", "text", "base", "alternate", "highlight", "selection_text"):
        assert f'data-colour="{key}"' in html, key
    assert 'data-theme="dark"' in css and '[data-theme="dark"]' in css
    assert "function applyPalette(" in js and "function loadPalette(" in js
    # Preferences still read and write the same durable key, through the
    # storage adapter that also handles browsers without usable storage.
    assert 'browserPreferences.setItem("fireblade.palette", JSON.stringify(paletteState))' in js
    assert 'browserPreferences.getItem("fireblade.palette")' in js
    assert "window.localStorage.setItem(key, value)" in js
    assert "window.localStorage.getItem(key)" in js
    assert "loadPalette();" in js


def test_the_graph_takes_a_free_node():
    js, html = _read(APP), _read(INDEX)
    assert 'id="graph-node"' in html and 'id="graph-node-modal"' in html
    assert "function openGraphNode(" in js and "function saveGraphNode(" in js
    assert "/graph/nodes" in js
    assert "await buildGraph();" in js


def test_the_tracking_tab_holds_three_lists():
    js, html = _read(APP), _read(INDEX)
    for sub in ("actions", "indicators", "entities"):
        assert f'data-sub="{sub}"' in html, sub
        assert f'id="sub-{sub}"' in html, sub
    assert "function showWorkspaceSub(" in js
    assert "function renderEntities(" in js and "function renderIndicators(" in js
    assert "/entities" in js and "/iocs" in js
    assert "function addEntity(" in js and "function addIndicators(" in js
    assert "function removeIndicator(" in js


def test_no_function_is_declared_twice():
    """A classic script lets the last definition win, silently: one handler dies."""
    js = _read(APP)
    names = re.findall(r"^(?:async )?function ([A-Za-z_][\w]*)\(", js, flags=re.M)
    duplicates = sorted({name for name in names if names.count(name) > 1})
    assert not duplicates, f"functions declared twice: {duplicates}"


def test_no_top_level_name_is_declared_twice():
    """A const or a function declared twice is a silent override, not an error."""
    js = _read(APP)
    names = re.findall(r"^(?:async )?function ([A-Za-z_][\w]*)\(", js, flags=re.M)
    names += re.findall(r"^(?:const|let|var) ([A-Za-z_][\w]*)\s*=", js, flags=re.M)
    duplicates = sorted({name for name in names if names.count(name) > 1})
    assert not duplicates, f"declared twice at the top level: {duplicates}"


def test_the_window_keeps_its_messages_and_its_commands():
    js, html = _read(APP), _read(INDEX)
    for name in ("palette-modal", "messages-modal", "analyses-modal", "history-modal"):
        assert f'id="{name}"' in html, name
    for name in (
        "openPalette",
        "openMessages",
        "openAnalysesDialog",
        "openCaseHistory",
        "restoreHistory",
        "saveAnalysesOrder",
        "paletteEntries",
    ):
        assert f"function {name}(" in js, name
    assert "rememberMessage(" in js and "messageLog" in js
    assert "/history" in js and "analyses/reorder" in js


def test_no_element_id_appears_twice():
    """A duplicated id is a dead control: one of the two is never updated."""
    html = _read(INDEX)
    ids = re.findall(r'id="([^"]+)"', html)
    duplicates = sorted({value for value in ids if ids.count(value) > 1})
    assert not duplicates, f"duplicate ids in the window: {duplicates}"


def test_the_detection_rules_dialog_edits_a_rule():
    js, html = _read(APP), _read(INDEX)
    assert 'id="detrules-open"' in html and 'id="detrules-modal"' in html
    for name in (
        "openDetectionRules",
        "loadDetectionRules",
        "selectDetectionRule",
        "saveDetectionRule",
        "resetDetectionRule",
        "toggleDetectionRule",
    ):
        assert f"function {name}(" in js, name
    assert "apiPut(" in js and "/rules/" in js
    # An edit is kept beside the tool pack, and a reset gives the pack's rule back.
    assert "reset to the pack" in js.lower() or "Reset to the pack" in html


def test_the_colour_rules_carry_two_scopes():
    js, html = _read(APP), _read(INDEX)
    assert 'data-scope="analysis"' in html and 'data-scope="global"' in html
    for name in ("showRulesScope", "loadGlobalRules", "persistGlobalRules", "refreshPaint"):
        assert f"function {name}(" in js, name
    assert "/api/global-rules" in js
    # The grid never evaluates a rule itself: the core says which rule each row answers to.
    assert "matchesRule" not in js and "state.styles" in js and "state.ruleSet" in js
    assert 'id="rule-global-export"' in html and 'id="rule-global-import"' in html


def test_the_import_verification_shows_what_was_not_attested():
    js, html = _read(APP), _read(INDEX)
    assert 'id="coverage-open"' in html and 'id="coverage-modal"' in html
    for name in ("openCoverage", "renderCoverage", "runCoverage", "showCoverage"):
        assert f"function {name}(" in js, name
    assert "/coverage" in js and "coverage/export" in js
    assert 'id="coverage-level"' in html and 'id="coverage-search"' in html
    # the page must never present an absence as a proof
    assert "never a proof" in html


def test_the_timeline_exports_and_shows_undated_rows():
    js, html = _read(APP), _read(INDEX)
    assert 'id="timeline-undated"' in html and 'id="timeline-export"' in html
    assert "include_undated" in js
    assert "timeline/export" in js


def test_the_indicator_hunt_covers_the_case_and_reads_a_file():
    js, html = _read(APP), _read(INDEX)
    for name in ("ioc-all", "ioc-filters", "ioc-subdomains", "ioc-file-open", "ioc-file"):
        assert f'id="{name}"' in html, name
    for name in ("runIocFile", "iocOptions", "iocSummary"):
        assert f"function {name}(" in js, name
    # The scan now runs as a task: the window names the command, the service
    # binds it to ioc_scan(); the file upload keeps its own route.
    assert 'runTask("scan"' in js and "/ioc-list" in js
    service = _read(SERVICE)
    assert 'kind == "scan"' in service and "ioc_scan(" in service
    assert "<th>Analysis</th>" in html


def test_the_grid_offers_dates_summaries_and_sort_priority():
    js, html = _read(APP), _read(INDEX)
    for name in ("date-modal", "summaries-modal", "sort-modal", "rule-values"):
        assert f'id="{name}"' in html, name
    for name in (
        "openDateFilter",
        "addDateCondition",
        "openSummaries",
        "applySummaries",
        "openSortPriority",
        "applySortPriority",
        "loadRuleValues",
    ):
        assert f"function {name}(" in js, name
    assert "/api/date-ranges" in js
    # a summary is sent as column:operation:kind, the shape the route reads
    assert 'params.append("summary"' in js


def test_an_import_is_followed_and_can_be_stopped():
    js, html = _read(APP), _read(INDEX)
    assert 'id="import-progress-modal"' in html and 'id="import-progress-stop"' in html
    assert 'id="retry-open"' in html and 'id="retry-modal"' in html
    for name in ("startImportJob", "followImportJob", "stopImportJob", "openRetry", "runRetry"):
        assert f"function {name}(" in js, name
    assert "/import-jobs" in js and "/unread" in js


def test_the_report_can_be_generated_as_a_pdf():
    js, html = _read(APP), _read(INDEX)
    assert 'data-act="report-build-pdf"' in html
    assert "buildReport(true)" in js
    # The PDF is a second task on the same route the API exposes.
    assert "pdf: true, name: payload.name" in js
    assert "report_pdf(" in _read(SERVICE) and "/pdf" in _read(SERVER)


def test_the_display_preferences_are_remembered_and_applied():
    js, html = _read(APP), _read(INDEX)
    assert 'id="prefs-copy-headers"' in html and 'id="prefs-date-format"' in html
    for name in ("loadCopyPrefs", "saveCopyPrefs", "formatTimestamp"):
        assert f"function {name}(" in js, name
    assert "copyPrefs.headers" in js and "state.timestamps" in js
    assert 'browserPreferences.setItem("fireblade.display", JSON.stringify(copyPrefs))' in js
    assert 'browserPreferences.getItem("fireblade.display")' in js
    assert "window.localStorage.setItem(key, value)" in js
    assert "window.localStorage.getItem(key)" in js


def test_a_disk_can_be_analysed_from_the_window():
    js, html = _read(APP), _read(INDEX)
    assert 'id="disk-modal"' in html and 'id="import-source-modal"' in html
    assert 'data-act="disk-open"' in html
    for name in ("openDiskDialog", "startDiskAnalysis"):
        assert f"function {name}(" in js, name
    assert "/disk-jobs" in js


def test_a_rule_statistic_is_read_from_the_server():
    js, html = _read(APP), _read(INDEX)
    assert 'id="rule-statistic"' in html and 'id="rule-stat-rank"' in html
    assert "state.ruleSet" in js and "payload.rule_set" in js
    for statistic in ("top", "duplicate", "above_avg", "unique"):
        assert f'<option value="{statistic}"' in html, statistic


def test_the_detected_profile_can_be_applied_by_hand():
    js, html = _read(APP), _read(INDEX)
    assert 'data-act="profile-apply"' in html and 'id="profile-note"' in html
    assert "function applyDetectedProfile(" in js
    assert "/profile" in js


def test_a_timeline_row_opens_its_source_line():
    js, html = _read(APP), _read(INDEX)
    assert 'id="timeline-filters"' in html and 'id="source-row-modal"' in html
    assert "function openSourceRow(" in js
    assert "/timeline/row/" in js
    assert "respect_filters" in js


def test_a_rule_is_read_as_a_sentence():
    js = _read(APP)
    assert "function ruleSentence(" in js
    assert "Not empty" in js and "Does not contain" in js
    assert "${escapeHtml(ruleSentence(rule))}" in js


def test_every_menu_entry_has_a_handler():
    """A menu is a promise: each entry must reach a handler, and each handler a route."""
    import re

    js, html = _read(APP), _read(INDEX)
    acts = set(re.findall(r'data-act="([a-z0-9-]+)"', html))
    handled = set(re.findall(r'case "([a-z0-9-]+)":', js))
    missing = sorted(acts - handled - {"settings-close"})
    assert not missing, f"entries with no handler: {missing}"


def test_the_eight_menus_of_the_desktop():
    """The desktop's menu bar, in the desktop's order."""
    import re

    _js, html = _read(APP), _read(INDEX)
    names = re.findall(r'<div class="m" data-menu="([a-z]+)"', html)
    assert names == [
        "case",
        "analysis",
        "detection",
        "edit",
        "view",
        "filters",
        "exporter",
        "help",
    ], names
    for name in names:
        assert f'data-for="{name}"' in html, name
    # A menu is not a dead label: no entry may sit on a greyed "off" class.
    assert 'class="m off"' not in html


def test_the_two_report_types_share_one_dialog():
    js, html = _read(APP), _read(INDEX)
    assert 'id="report-type"' in html and 'id="report-client-fields"' in html
    assert 'id="client-analyst"' in html and 'id="client-coverage"' in html
    assert "function showReportType(" in js
    assert "client: true" in js
    assert "self.client_report(" in _read(SERVICE)
    assert "/client-report" in _read(SERVER)


def test_the_header_follows_the_visible_columns():
    """A hidden column must not leave its title, its width or its filter behind."""

    js = _read(APP)
    body = js[js.index("function renderGrid(") : js.index("function renderGroupChart()")]
    assert '$("cols").innerHTML' in body
    assert "columnWindow()" in body
    assert "shown.map(({ index, width })" in body
    assert "shown.forEach(({ index })" in body
    # The header loop must not iterate every column any more.
    head_block = body[body.index("const head = [") : body.index('$("head").innerHTML')]
    assert "state.columns.forEach" not in head_block
    # The absolute index still addresses the filter, the sort and the grip.
    assert 'data-filter="${index - 1}"' in body and 'data-grip="${index}"' in body


def test_a_layout_leaves_as_a_file():
    js, html = _read(APP), _read(INDEX)
    assert 'data-act="layout-export"' in html and 'data-act="layout-import"' in html
    assert 'id="layout-file"' in html
    for name in ("exportLayout", "importLayout", "layoutDocument", "validatedLayout"):
        assert f"function {name}(" in js, name
    assert 'format: "fireblade-layout"' in js and "version: 1" in js
    # Imported layouts must be validated and saved to the captured analysis
    # before they replace the displayed column positions.
    importer = js[js.index("async function importLayout(") : js.index("const EXPR_OPERATORS")]
    assert (
        importer.index("validatedLayout(JSON.parse(await file.text()), columns)")
        < importer.index(
            "await apiPost(`${path}/display`, { ...layout.display, recorded_path: recordedPath })"
        )
        < importer.index("state.widths = layout.display.widths")
    )
    assert "if (!current()) return;" in importer
    assert "`Layout imported:" in importer


def test_the_imports_panel_lists_files_like_the_desktop():
    js, html = _read(APP), _read(INDEX)
    for column in ("Status", "File", "Readers", "Reason", "Outputs"):
        assert f"<th>{column}</th>" in html, column
    assert 'id="imports-search"' in html
    for action in (
        "import-view-file",
        "import-copy-unread",
        "import-export-list",
        "import-park",
        "import-delete",
    ):
        assert f'data-act="{action}"' in html, action
    for name in (
        "viewCollectedFile",
        "copyUnprocessedFiles",
        "exportCollectedList",
        "parkCollectedFile",
        "deleteCollectedFile",
    ):
        assert f"function {name}(" in js, name


def test_the_import_report_sets_a_file_aside():
    js, html = _read(APP), _read(INDEX)
    assert 'id="report-filter"' in html and "Set aside parks a file" in html
    for name in ("renderRetryList", "loadReports", "setFileAside", "removeCollectedFile"):
        assert f"function {name}(" in js, name
    assert "/collection-files/aside" in js and "/collection-files/remove" in js


def test_a_machine_and_an_action_can_be_changed_or_removed():
    js, html = _read(APP), _read(INDEX)
    assert 'id="entity-cancel"' in html and 'id="entity-add"' in html
    for name in ("loadEntityForEdit", "removeEntity", "stopEditingEntity", "removeActionRow"):
        assert f"function {name}(" in js, name
    assert 'method: "DELETE"' in js and 'method: "PATCH"' in js
    assert "data-reopen" in js and "/closed/" in js


def test_the_session_is_the_desktop_file():
    js, html = _read(APP), _read(INDEX)
    assert 'id="session-file"' in html and 'accept=".fireblade-session"' in html
    assert 'data-act="session-save"' in html and 'data-act="session-open"' in html
    for name in ("saveSession", "openSessionFile", "readSessionFile"):
        assert f"function {name}(" in js, name
    assert "/session/open" in js and "/session`" in js


def test_a_rule_without_a_visual_still_paints_its_row():
    """`visual: "none"` is a string, and a truthy one: the row must still be coloured."""
    js = _read(APP)
    assert 'rule.visual === "none"' in js
    assert 'const plain = rule && (!rule.visual || rule.visual === "none")' in js


def test_a_rule_combines_conditions():
    js, html = _read(APP), _read(INDEX)
    assert 'id="rule-logic"' in html and 'id="rule-add-condition"' in html
    assert 'id="rule-conditions"' in html
    for name in (
        "conditionSentence",
        "ruleConditionPayload",
        "addConditionRow",
    ):
        assert f"function {name}(" in js, name
    assert '"and", "or", "not"' in js or 'logic === "not"' in js


def test_the_row_height_dialog_asks_the_three_heights():
    js, html = _read(APP), _read(INDEX)
    assert 'id="rowheight-modal"' in html and 'id="rowheight-wrap"' in html
    assert "Fit the height to the displayed text" in html and "Wrap the text by default" in html
    for field in ("rowheight-rows", "rowheight-groups", "rowheight-headers"):
        assert f'id="{field}"' in html, field
    for name in ("applyRowHeightPrefs", "rowHeightPrefs", "applyStoredRowHeight"):
        assert f"function {name}(" in js, name


def test_the_highlight_marks_without_breaking_escaping():
    js = _read(APP)
    assert "function markText(" in js and "function openHighlight(" in js
    assert "<mark>" in js and "escapeHtml(raw.slice(from, start))" in js
    assert "state.highlight = answer.trim()" in js


def test_the_derived_dialog_asks_what_the_desktop_asks():
    js, html = _read(APP), _read(INDEX)
    assert 'id="derived-zone"' in html and "Time zone of dates without an offset" in html
    assert "Source values remain intact" in html
    assert "Convert a date" in html and "Expression" in html
    assert '["Bytes", entry' in js


def test_the_timeline_has_lanes_and_a_duration():
    js, html = _read(APP), _read(INDEX)
    assert 'id="timeline-lane"' in html and "All lanes" in html
    assert 'data-act="timeline-duration"' in html and 'id="timeline-dates"' in html
    assert "function timelineDuration(" in js
    assert "timelineState.hidden.add(source.id)" in js


def test_the_timeline_has_its_overview():
    js, html = _read(APP), _read(INDEX)
    assert 'id="timeline-overview"' in html and 'id="timeline-overview-canvas"' in html
    assert "function drawOverview(" in js
    assert "timelineState.window = [low, low + span - 1]" in js
    css = (WEB / "static" / "app.css").read_text(encoding="utf-8")
    assert ".timeline-overview" in css


def test_the_detection_has_one_screen_not_two():
    """The EVTX tab ran the very detection the Hayabusa tab runs: it is gone, and its one useful
    line, how many event logs the case holds, is on the findings screen."""
    js, html = _read(APP), _read(INDEX)
    assert 'id="evtx-view"' not in html and 'data-tab="evtx"' not in html
    assert 'id="hayabusa-run"' in html and "eventLogCount" in js
    assert "runEvtxDetection" not in js and "show-evtx" not in html


def test_the_graph_carries_the_desktop_controls():
    js, html = _read(APP), _read(INDEX)
    for action in ("graph-zoom-in", "graph-zoom-out", "graph-recentre"):
        assert f'data-act="{action}"' in html, action
    assert 'id="graph-level"' in html and "All levels" in html
    for name in ("graphZoom", "graphReset"):
        assert f"function {name}(" in js, name
    assert "Attack graph" in html and "ordered along the attack chain" in html


def test_the_ioc_panel_lists_indicators_and_matches():
    js, html = _read(APP), _read(INDEX)
    for column in (
        "Type",
        "IOC original",
        "Normalised value",
        "Label",
        "Fields",
        "Rows",
        "Details",
    ):
        assert f"<th>{column}</th>" in html, column
    for column in (
        "Source date",
        "IOC",
        "Analysis",
        "Source row",
        "Column",
        "Observed value",
        "Excerpt",
        "Rule",
    ):
        assert f"<th>{column}</th>" in html, column
    for name in ("iocLines", "iocKind", "exportIocMatches", "exportIocSummary"):
        assert f"function {name}(" in js, name
    assert "<h2>IOC hunting</h2>" in html
    assert "The search runs locally in the open case." in html


def test_the_timeline_table_reads_like_the_desktop():
    js, html = _read(APP), _read(INDEX)
    for column in ("Date UTC", "Analysis", "Source row", "Summary"):
        assert f'aria-label="Sort by {column}"' in html, column
    assert 'data-act="timeline-open-row"' in html
    for button in ("timeline-prev", "timeline-next"):
        assert f'id="{button}"' not in html, button
    for name in ("scrollTimelineRows", "openSelectedTimelineRow"):
        assert f"function {name}(" in js, name


def test_the_timeline_is_worked_by_hand():
    js, html = _read(APP), _read(INDEX)
    for action in ("tl-zoom-in", "tl-zoom-out", "tl-fit", "tl-back", "tl-isolate"):
        assert f'data-act="{action}"' in html, action
    for name in ("timelineZoom", "timelineFit", "timelineBack", "timelineDrag", "timelineBars"):
        assert f"function {name}(" in js, name
    assert "timelineState.start" in js and "function timelineQuery()" in js


def test_a_workbook_asks_which_sheet():
    js, html = _read(APP), _read(INDEX)
    # Each previewed workbook gets its own dynamically generated selector,
    # rather than the obsolete shared selector in the static markup.
    assert 'id="preview-sheet-row"' in html and 'id="preview-sheets"' in html
    assert "function renderPreviewSheets(" in js and "function refreshPreviews(" in js
    assert '$("preview-sheets").replaceChildren(...workbooks.map' in js
    assert "item.payload.sheets.map" in js
    assert "item.sheet = select.value" in js and "refreshPreviews([item])" in js
    # The selected sheet is used both for the new preview and for that same
    # workbook's confirmed import, with the server's multipart field intact.
    assert "{ source, ...options, sheet }" in js
    assert 'item.sheet || item.payload.sheet || ""' in js
    assert 'body.append("sheet", sheet)' in js


def test_a_rule_can_be_a_bar_a_scale_or_an_icon_set():
    js, html = _read(APP), _read(INDEX)
    assert 'id="rule-visual"' in html and 'id="rule-bound"' in html
    assert 'id="rule-icon-thresholds"' in html and 'id="rule-middle-colour"' in html
    assert 'id="rule-negative"' in html
    for name in ("visualCell", "mixColour", "colourOf"):
        assert f"function {name}(" in js, name
    assert "linear-gradient(90deg" in js, "a data bar fills from the left"


def test_the_artifacts_tree_sits_on_the_right():
    """The desktop's order: grid left, artifacts right."""
    css = (WEB / "static" / "app.css").read_text(encoding="utf-8")
    assert "order:2" in css and ".pane{order:1}" in css


def test_the_findings_panel_reads_like_the_desktop():
    js, html = _read(APP), _read(INDEX)
    assert 'id="finding-search"' in html and 'id="finding-counts"' in html
    for column in ("Time", "Level", "Rule", "Host", "Count", "Event IDs", "MITRE"):
        assert f"<th>{column}</th>" in html, column
    for name in ("shownFindings", "renderFindingSeverity"):
        assert f"function {name}(" in js, name
    assert "showing ${groups.length} of" in js


def test_the_findings_have_three_maps():
    js, html = _read(APP), _read(INDEX)
    assert 'id="finding-view"' in html and 'id="finding-map"' in html
    for value in ("clock", "heat", "chain"):
        assert f'<option value="{value}"' in html, value
    for name in ("loadFindings", "drawClockMap", "drawHeatMap", "drawChainMap", "drawFindingMap"):
        assert f"function {name}(" in js, name
    assert 'id="finding-group"' in html


def test_the_filter_input_keeps_the_operator():
    """A value filtered with "=" must not silently become "contains"."""
    js = _read(APP)
    assert "function filterPrefix(" in js
    assert 'eq: "= "' in js and 'ne: "!= "' in js


def test_the_destroy_dialog_says_what_lives_outside_the_case():
    """A portable package left in exports/ is the case: the dialog must say so."""
    js = _read(APP)
    assert "/residue`" in js, "the dialog asks the service what the case left outside"
    assert "outside the folder" in js
    assert "payload.outside" in js, "the result counts what was destroyed outside"


def test_every_request_carries_the_case_prefix():
    """Served under /case/<id>/, a bare path would reach the driver's own root."""
    js, page = _read(APP), _read(INDEX)
    assert "function url(" in js, "one place has to know the prefix"
    assert not re.search(r"fetch\(\s*(?!url\()", js), "a fetch bypasses url()"
    navigations = re.findall(r"window\.location(?:\.href)?\s*=\s*([^;]+);", js)
    assert navigations, "downloads are navigations too: they must be prefixed"
    assert all(value.strip().startswith("url(") for value in navigations), navigations
    # The shell's own assets are relative, or the prefix never reaches them.
    assert 'href="static/app.css"' in page and 'src="static/app.js"' in page


def test_the_client_has_an_update_band_and_it_never_bypasses_the_prefix():
    """The band reads /api/version through api(), so it works under /case/<id>/ too."""
    js, page = _read(APP), _read(INDEX)
    assert 'id="update-bar"' in page and 'id="update-command"' in page
    assert "checkForUpdate" in js and 'api("/api/version")' in js
    assert "fb-update-dismissed" in js, "a dismissed version stays dismissed"


def test_a_folder_can_be_sent_from_the_browser_and_keeps_its_tree():
    """A collection is a tree: the picker hands each file over with its relative path."""
    js, page = _read(APP), _read(INDEX)
    assert 'id="folder-input"' in page and "webkitdirectory" in page
    assert 'data-act="import-folder"' in page and 'id="import-source-modal"' in page
    assert "async function importFolder(" in js
    assert "upload-folder`" in js, "the files go to the tree-preserving route"
    assert 'body.append("relative"' in js


def test_the_destroy_dialog_asks_where_the_certificate_goes():
    """A document nobody can find was not written: the folder is named, not assumed."""
    js, page = _read(APP), _read(INDEX)
    assert 'id="destroy-certificate"' in page
    assert "certificate_folder" in js, "the chosen folder travels with the destruction"
    assert "certificate_choice" in js, "the driver's own folder is shown read-only"


def test_the_changed_only_box_of_the_detection_rules_reloads_the_detection_rules():
    """It was wired to the colour rules' loader, so ticking it did nothing to the list."""
    from pathlib import Path

    source = (Path(__file__).resolve().parents[2] / "src/fireblade/web/static/app.js").read_text(
        encoding="utf-8"
    )
    assert '$("detrules-changed").addEventListener("change", loadDetectionRules);' in source
