/* Analyst navigation, grid preferences and evidence review. */
"use strict";

function analysisAt(index) {
  const analyses = state.openCase?.analyses;
  if (!analyses) return undefined;
  // Session indices are normally dense. Imported legacy cases can have holes.
  // Keep a fallback for those cases without a linear scan for every tree node.
  const item = analyses[index];
  return item?.index === index ? item : analyses.find(item => item.index === index);
}

function currentAnalysis() {
  return analysisAt(state.analysis);
}

let bookmarkPageRequest = 0, bookmarkWorkspaceCase = null, bookmarkWorkspaceOffset = 0;
function openBookmarkWorkspace() {
  if (!state.openCase) { say("Open a case first", true); return; }
  if (bookmarkWorkspaceCase !== state.openCase.id) {
    bookmarkWorkspaceCase = state.openCase.id;
    bookmarkWorkspaceOffset = 0;
    $("case-bookmark-scope").value = "case";
    $("case-bookmark-query").value = "";
    $("case-bookmark-source").value = "";
    $("case-bookmark-note-state").value = "all";
  }
  if (!currentAnalysis()) $("case-bookmark-scope").value = "case";
  $("case-bookmark-scope").querySelector('[value="current"]').disabled = !currentAnalysis();
  $("case-bookmark-current-filter").disabled = !currentAnalysis();
  $("case-bookmark-current-filter").textContent = state.bookmarksOnly ? "Show all rows in current grid" : "Filter current grid to bookmarks";
  showCaseBookmarks($("case-bookmark-scope").value === "current" ? 0 : bookmarkWorkspaceOffset);
}
async function showCaseBookmarks(offset = 0) {
  const caseId = state.openCase?.id;
  if (!caseId) return;
  const revision = ++bookmarkPageRequest;
  const modal = $("case-bookmarks-modal"), body = $("case-bookmark-rows");
  const status = $("case-bookmark-status"), prev = $("case-bookmark-prev"), next = $("case-bookmark-next");
  const current = () => revision === bookmarkPageRequest && state.openCase?.id === caseId && modal.classList.contains("show");
  modal.classList.add("show");
  body.replaceChildren();
  prev.disabled = next.disabled = true;
  status.textContent = "Reading bookmarks…";
  try {
    const params = new URLSearchParams({
      offset, query: $("case-bookmark-query").value, source: $("case-bookmark-source").value,
      note_state: $("case-bookmark-note-state").value,
    });
    if ($("case-bookmark-scope").value === "current") params.set("analysis_path", currentAnalysis()?.recorded_path || "");
    const page = await api(`/api/cases/${caseId}/bookmarks?${params}`);
    if (!current()) return;
    bookmarkWorkspaceOffset = offset;
    if (offset > 0 && !page.rows.length) {
      return showCaseBookmarks(Math.max(0, Math.floor((page.total - 1) / page.limit) * page.limit));
    }
    for (const entry of page.rows) {
      const row = body.insertRow();
      const source = row.insertCell();
      source.textContent = entry.analysis;
      const file = document.createElement("small");
      file.textContent = entry.file || entry.record;
      file.title = file.textContent;
      source.append(file);
      row.insertCell().textContent = entry.line;
      const note = document.createElement("button");
      note.type = "button";
      note.className = "grid-note-button";
      note.textContent = bookmarkNoteText(entry.note) || "Add note…";
      note.title = "Edit bookmark note";
      note.setAttribute("aria-label", "Edit bookmark note");
      row.insertCell().append(note);
      row.insertCell().textContent = entry.excerpt;
      const open = document.createElement("button");
      open.type = "button";
      open.className = "btn";
      open.textContent = "Open in analysis";
      row.insertCell().append(open);
      const reveal = async () => {
        open.disabled = note.disabled = true;
        try {
          const found = await apiPost(`/api/cases/${caseId}/bookmarks/open`, { record: entry.record, line: entry.line });
          if (!current()) return;
          closeModals();
          if (found.reopened || state.openCase.analyses.find(item => item.index === found.analysis)?.recorded_path !== found.recorded_path) {
            if (!await openCase(caseId, found.recorded_path)) return;
          }
          await openGridRecord(found.analysis, found.row, "Case bookmarks",
            verifiedSource(caseId, found.analysis, found.row, found.recorded_path, {record: entry.record, line: entry.line}));
        } catch (error) {
          if (current()) status.textContent = error.message;
        } finally { open.disabled = note.disabled = false; }
      };
      open.onclick = reveal;
      note.onclick = () => {
        const cell = note.parentElement;
        const input = document.createElement("textarea");
        input.rows = 3; input.maxLength = 16384; input.value = entry.note || "";
        input.setAttribute("aria-label", "Edit bookmark note");
        const save = document.createElement("button"), cancel = document.createElement("button");
        save.type = cancel.type = "button"; save.className = cancel.className = "btn";
        save.textContent = "Save bookmark note"; cancel.textContent = "Cancel";
        cell.replaceChildren(input, save, cancel);
        input.focus();
        cancel.onclick = () => cell.replaceChildren(note);
        save.onclick = async () => {
          save.disabled = cancel.disabled = true;
          try {
            const saved = await apiPost(`/api/cases/${caseId}/bookmarks/note`, {
              record: entry.record, line: entry.line, note: input.value, expected: entry.note || "",
            });
            if (current()) {
              // A closed analysis was reopened to save its note. Refresh the
              // case tree without changing the active source grid.
              if (saved.reopened) await openCase(caseId, currentAnalysis()?.recorded_path);
              else await loadRows(false);
              if (current()) await showCaseBookmarks(offset);
            }
          } catch (error) { if (current()) status.textContent = error.message; }
          finally { save.disabled = cancel.disabled = false; }
        };
      };
      if (entry.closed) note.title = "Edit note (this reopens the closed source)";
      if (entry.closed) {
        const badge = document.createElement("small"); badge.textContent = "Closed grid"; source.append(badge);
      }
    }
    prev.disabled = offset === 0;
    next.disabled = offset + page.rows.length >= page.total;
    prev.onclick = () => showCaseBookmarks(Math.max(0, offset - page.limit));
    next.onclick = () => showCaseBookmarks(offset + page.limit);
    status.textContent = page.total
      ? `${offset + 1}–${offset + page.rows.length} of ${page.total} bookmarked rows`
      : "No bookmarked rows match these filters.";
  } catch (error) { if (current()) status.textContent = error.message; }
}

function reviewSetting(key, fallback) {
  try { return JSON.parse(localStorage.getItem(key)) ?? fallback; }
  catch (_) { return fallback; }
}

function storeReviewSetting(key, value) {
  try { localStorage.setItem(key, JSON.stringify(value)); return true; }
  catch (error) { say(error.message, true); return false; }
}

function reviewFamilyKey() {
  const item = currentAnalysis();
  return item?.family && ["artifacts", "schemas"].includes(item.collection?.layout)
    ? "fireblade.familyColumns." + item.family : "";
}

const reviewColumnKeys = new WeakMap();
function columnKeysForReview() {
  if (reviewColumnKeys.has(state.columns)) return reviewColumnKeys.get(state.columns);
  const counts = new Map();
  const keys = state.columns.map((name, index) => {
    if (!index) return "row-number";
    const count = (counts.get(name) || 0) + 1;
    counts.set(name, count);
    return JSON.stringify([name, count]);
  });
  reviewColumnKeys.set(state.columns, keys);
  return keys;
}

function readWrapSetting(key) {
  try { return JSON.parse(browserPreferences.getItem(key)) || {}; }
  catch (_) { return {}; }
}

function gridWrapSettings() {
  const caseKey = `fireblade.gridWrap.${state.openCase?.id}`;
  const item = currentAnalysis();
  const gridKey = `${caseKey}.${JSON.stringify(item?.recorded_path || item?.path || state.analysis)}`;
  return { caseKey, gridKey, caseWrap: readWrapSetting(caseKey), gridWrap: readWrapSetting(gridKey) };
}

function cellWrapSetting(settings, columnKey, row) {
  return settings.gridWrap[JSON.stringify([row, columnKey])] ?? settings.gridWrap[columnKey]
    ?? settings.gridWrap.all ?? settings.caseWrap[columnKey] ?? settings.caseWrap.all;
}

function wrapSettingTarget(scope, column, row) {
  const { caseKey, gridKey } = gridWrapSettings();
  const columnKey = column == null ? null : columnKeysForReview()[column + 1];
  if (scope === "cell") return [gridKey, JSON.stringify([row, columnKey])];
  if (scope === "column") return [gridKey, columnKey];
  if (scope === "case-column") return [caseKey, columnKey];
  return [scope === "case" ? caseKey : gridKey, "all"];
}

function saveWrapSetting(scope, column, row, enabled) {
  const [key, entry] = wrapSettingTarget(scope, column, row);
  const settings = readWrapSetting(key);
  if (enabled === null) delete settings[entry];
  else settings[entry] = enabled;
  if (Object.keys(settings).length) browserPreferences.setItem(key, JSON.stringify(settings));
  else browserPreferences.removeItem(key);

  // Keep the first visible record in place when rows above it grow or shrink.
  const before = gridWindowGeometry();
  const top = before?.rowTop(before.firstVisible);
  renderGrid(false, false);
  const after = before && gridWindowGeometry();
  if (after) $("gridbody").scrollTop += (after.rowTop(before.firstVisible) - top) / after.scale;
}

function gridContextWrapEnabled(scope, column, row) {
  const settings = gridWrapSettings();
  const key = columnKeysForReview()[column + 1];
  const prefs = rowHeightPrefs();
  return cellWrapSetting(settings, key, scope === "cell" ? row : null) ?? (prefs.wrap || prefs.fit);
}

function toggleGridContextWrap(scope) {
  const column = contextColumnIndex(), row = contextRow?.dataset.row;
  if (column === null || column < 0 || column >= state.columns.length - 1 || (scope === "cell" && !row)) return;
  saveWrapSetting(scope, column, row, !gridContextWrapEnabled(scope, column, row));
}

function openGridWrap(trigger) {
  const grid = capturedGrid();
  const scope = $("grid-wrap-scope"), column = $("grid-wrap-column"), mode = $("grid-wrap-mode");
  const find = $("grid-wrap-find"), apply = $("grid-wrap-apply");
  const row = activeCell?.id, cellColumn = activeCell?.column;
  const columns = state.columns.slice(1);
  const cellOption = scope.querySelector('[value="cell"]');
  cellOption.disabled = !row;
  cellOption.textContent = row ? `Selected cell · Row ${row}` : "Selected cell";
  find.value = "";
  scope.value = "grid";
  const selectedColumn = () => scope.value === "cell" ? cellColumn : Number(column.value);
  const sync = () => {
    const columnScope = ["column", "case-column"].includes(scope.value);
    $("grid-wrap-find-field").hidden = !columnScope || columns.length <= 100;
    $("grid-wrap-column-field").hidden = !columnScope;
    apply.disabled = mode.disabled = columnScope && column.selectedIndex < 0;
    const [key, entry] = wrapSettingTarget(scope.value, selectedColumn(), row);
    const enabled = readWrapSetting(key)[entry];
    mode.value = typeof enabled === "boolean" ? String(enabled) : "inherit";
  };
  const updateColumns = (preferred) => {
    const matches = [], query = find.value.trim().toLowerCase();
    for (let index = 0; index < columns.length && matches.length < 100; index++) {
      if (columns[index].toLowerCase().includes(query)) matches.push(new Option(columns[index], index));
    }
    if (!query && preferred >= matches.length && columns[preferred]) matches.push(new Option(columns[preferred], preferred));
    column.replaceChildren(...matches);
    if (matches.some(option => Number(option.value) === preferred)) column.value = String(preferred);
    sync();
  };
  find.oninput = () => updateColumns(Number(column.value));
  scope.onchange = column.onchange = sync;
  $("grid-wrap-form").onsubmit = event => {
    event.preventDefault();
    if (apply.disabled) return;
    if (grid.current()) saveWrapSetting(scope.value, selectedColumn(), row, mode.value === "inherit" ? null : mode.value === "true");
    closeModals();
    if (trigger.isConnected) trigger.focus({ preventScroll: true });
  };
  updateColumns(cellColumn ?? 0);
  $("grid-wrap-modal").classList.add("show");
  scope.focus();
}

function familyDisplay(stored) {
  const key = reviewFamilyKey();
  const family = key && reviewSetting(key, null);
  if (!family || stored.configured || Object.keys(stored.widths || {}).length
    || ["hidden", "pinned", "pinned_right", "order"].some(field => stored[field]?.length)) return stored;
  const indexByKey = new Map(columnKeysForReview().map((key, index) => [key, index]));
  const positions = keys => keys.map(key => indexByKey.get(key)).filter(index => index !== undefined);
  return {
    widths: Object.fromEntries(Object.entries(family.widths)
      .filter(([key]) => indexByKey.has(key)).map(([key, width]) => [indexByKey.get(key), width])),
    hidden: positions(family.hidden), pinned: positions(family.pinned).map(index => index - 1),
    pinned_right: positions(family.pinned_right).map(index => index - 1),
    order: positions(family.order).map(index => index - 1),
  };
}

function saveFamilyDisplay() {
  const key = reviewFamilyKey();
  if (!key) return;
  const keys = columnKeysForReview(), display = currentDisplay();
  const names = (indexes, offset = 0) => indexes.map(index => keys[index + offset]).filter(Boolean);
  const remembered = {
    widths: Object.fromEntries(Object.entries(display.widths).filter(([index]) => keys[index])
      .map(([index, width]) => [keys[index], width])),
    hidden: names(display.hidden.filter(column => !state.hiddenEmpty.has(column))), pinned: names(display.pinned, 1),
    pinned_right: names(display.pinned_right, 1), order: names(display.order, 1),
  };
  if (!storeReviewSetting(key, remembered)) return;
  saveLayoutSoon();
  renderPaneTabs();
  say(`Column preferences saved for ${currentAnalysis().family}`);
}

function renderGridPreferences(item) {
  const key = reviewFamilyKey();
  const firstVisit = key && !reviewSetting(key, null);
  const input = item.source_info || {};
  const isFamily = input.parser === "organized" || /\/results\/organisation-/.test(item.source.replaceAll("\\", "/"));
  const source = isFamily || input.storage_format ? "Merged source files" : item.source || "Source unavailable";
  $("pane-tabs").insertAdjacentHTML("beforeend", `
    <button class="ptab grid-preferences${firstVisit ? " first-visit" : ""}" type="button" data-grid-preferences
      title="${firstVisit ? "Set and save the column layout for this artifact family" : "Arrange, hide or restore columns"}">Grid preferences</button>
    <button class="btn grid-wrap-button" type="button" data-grid-wrap aria-haspopup="dialog">Wrap text…</button>
    <button class="btn grid-source" type="button" data-grid-provenance title="${escapeHtml(source)}">${escapeHtml(isFamily || input.storage_format ? source : "Source details")}</button>`);
}

function resetGridReview() {
  if (gridScrollFrame) cancelAnimationFrame(gridScrollFrame);
  gridScrollFrame = 0;
  gridScrollPending = false;
  gridGroupPositions.clear();
  $("gridbody").scrollTop = 0;
  $("grid-hidden-columns").hidden = true;
}

function groupPathValue(value) {
  return value == null || value === "" ? "(empty)" : String(value);
}

function renderGroupTrail(element, path, label, back) {
  element.hidden = path.length === 0;
  element.replaceChildren();
  path.forEach((value, depth) => {
    if (depth) element.append(" › ");
    const text = label(value, depth);
    if (depth + 1 === path.length) { element.append(text); return; }
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = text;
    button.title = "Return to this parent";
    button.onclick = () => back(depth + 1);
    element.append(button);
  });
}

const gridGroupPositions = new Map();

function drillGridGroup(path) {
  gridGroupPositions.set(JSON.stringify(state.path), {
    offset: state.offset, scrollTop: $("gridbody").scrollTop,
  });
  state.path = path.map(value => value == null ? null : String(value));
  loadRows(true);
}

async function returnToGridGroup(depth) {
  state.path = state.path.slice(0, depth);
  const previous = gridGroupPositions.get(JSON.stringify(state.path));
  state.offset = previous?.offset || 0;
  if (await loadRows(false)) $("gridbody").scrollTop = previous?.scrollTop || 0;
}

let gridScrollFrame = 0;
let gridScrollPending = false;

function gridIsContinuous() {
  return Boolean(state.openCase && state.columns.length);
}

function gridPageTotal() {
  return state.payload?.page_total ?? state.total;
}

function gridVirtualHeight() {
  const prefs = rowHeightPrefs();
  const natural = state.grouped ? prefs.groups : prefs.rows;
  return Math.min(natural, 12000000 / Math.max(1, gridPageTotal()));
}

function updateGridPager() {
  const continuous = gridIsContinuous();
  $("gridbody").classList.toggle("continuous", continuous);
  $("grid-tools").disabled = !continuous;
  $("grid-go-to").disabled = !continuous;
  $("grid-inherit-hide-empty").hidden = state.gridEmptyOverride === null && !state.shownEmpty.size;
  $("hide-empty-columns").textContent = `${state.hideEmpty ? "Show" : "Hide"} empty columns in this ${state.path.length ? "group" : "grid"}`;
  const parent = $("grid-group-back");
  parent.hidden = !state.path.length;
  const hidden = allHiddenColumns().size;
  $("grid-hidden-columns").hidden = !hidden;
  $("grid-hidden-columns").textContent = `Hidden columns (${hidden})`;
}

function syncGridGoMode() {
  const byEvent = $("grid-go-mode").value === "event";
  $("grid-go-column-row").hidden = !byEvent;
  $("grid-go-label").textContent = byEvent ? "Exact value" : "Position";
  $("grid-go-value").inputMode = byEvent ? "text" : "numeric";
  $("grid-go-status").textContent = byEvent ? "" : `${gridPageTotal().toLocaleString()} results in this view`;
  $("grid-go-submit").disabled = false;
  const select = $("grid-go-column");
  select.replaceChildren();
  if (!byEvent) return;
  const fields = Array.from({ length: state.columns.length - 1 }, (_, index) => index);
  const preferred = fields.find(index =>
    /^(eventrecordid|recordid|eventidentifier)$/i.test(state.columns[index + 1].replace(/[^a-z]/gi, "")));
  pageColumnChoices("grid-go-fields", fields, index => state.columns[index + 1], shown => {
    const options = shown.sort((a, b) => a - b).map(index => new Option(state.columns[index + 1], index));
    select.replaceChildren(...options);
    if (shown.includes(preferred)) select.value = String(preferred);
    $("grid-go-submit").disabled = !shown.length;
  }, preferred === undefined ? [] : [preferred]);
}

function openGridGo() {
  if (!state.openCase || !state.columns.length) return;
  $("grid-go-mode").value = "position";
  $("grid-go-value").value = "";
  syncGridGoMode();
  $("grid-go-modal").classList.add("show");
  $("grid-go-value").focus();
}

async function goToGridResult(event) {
  event.preventDefault();
  const value = $("grid-go-value").value.trim();
  const byEvent = $("grid-go-mode").value === "event";
  const status = $("grid-go-status");
  if (!byEvent && (!/^\d+$/.test(value) || !Number.isSafeInteger(Number(value)) || Number(value) < 1)) {
    status.textContent = "Enter a positive whole position.";
    return;
  }
  const locate = byEvent ? { event_column: $("grid-go-column").value, event_value: value } : { position: value };
  $("grid-go-submit").disabled = true;
  try {
    if (!await loadRows(false, true, false, locate)) return;
    const { located_position: position, located_row: row, offset } = state.payload;
    const rows = $("body").querySelectorAll("tr:not(.grid-spacer)");
    const target = row === null ? rows[position - offset - 1] : $("body").querySelector(`[data-row="${row}"]`);
    closeModals();
    if (target?.dataset.row) selectRow(target, {});
    target?.scrollIntoView({ block: "center", inline: "nearest" });
    say(`Result ${position.toLocaleString()} of ${gridPageTotal().toLocaleString()}`);
  } catch (error) {
    status.textContent = error.message;
  } finally {
    $("grid-go-submit").disabled = false;
  }
}

function evidenceHref(caseId, reference) {
  const link = new URL(url("/"), location.href);
  const params = new URLSearchParams({ evidence: caseId, record: reference.record, line: reference.line });
  for (const column of reference.columns || []) params.append("field", column);
  link.hash = params;
  return link.href;
}

async function copyEvidenceLink(caseId, reference) {
  const href = evidenceHref(caseId, reference);
  const field = $("evidence-link-value");
  try {
    await navigator.clipboard.writeText(href);
    say("Evidence link copied");
  } catch (_) {
    field.hidden = false;
    field.value = href;
    field.focus();
    field.select();
  }
}

async function openEvidenceFragment() {
  const fragment = location.hash;
  if (!fragment.startsWith("#evidence=")) return;
  const params = new URLSearchParams(fragment.slice(1));
  const id = params.get("evidence"), record = params.get("record"), line = params.get("line");
  if (!/^[0-9a-f]{32}$/.test(id || "") || !record || !/^[1-9]\d*$/.test(line || "")) {
    say("Invalid evidence link", true);
    return;
  }
  try {
    const query = new URLSearchParams({ record, line });
    const proof = await api(`/api/cases/${id}/tracking/source?${query}`);
    if (location.hash !== fragment) return;
    if (state.openCase?.id !== id && !await openCase(id, proof.analysis)) return;
    if (location.hash === fragment && state.openCase?.id === id) {
      await openSourceRow(proof.analysis, proof.row_id, false, params.getAll("field"), proof);
    }
  } catch (error) {
    if (location.hash === fragment) say(error.message, true);
  }
}

function gridVirtualSpacer(colspan, count) {
  if (!gridIsContinuous() || count <= 0) return "";
  return `<tr class="grid-spacer" aria-hidden="true"><td colspan="${colspan}" style="height:${Math.floor(count * gridVirtualHeight())}px"></td></tr>`;
}

// Physical heights belong to mounted rows. Only the two unmounted stretches
// use an estimate (compressed for grids larger than the browser's scroll limit).
function gridWindowGeometry() {
  const box = $("gridbody");
  if (!box.offsetHeight) return null;
  const rows = $("body").rows;
  const count = state.payload?.outline?.length ?? state.rows.length;
  const start = state.offset;
  const first = start > 0 ? 1 : 0;
  if (!count || !rows[first + count - 1]) return null;
  const bounds = box.getBoundingClientRect();
  const scale = bounds.height / box.offsetHeight;
  const top = rows[first].getBoundingClientRect().top;
  const bottom = rows[first + count - 1].getBoundingClientRect().bottom;
  const estimate = gridVirtualHeight() * scale;
  const end = start + count;
  function positionAt(y) {
    if (y < top) return Math.max(0, start + Math.floor((y - top) / estimate));
    if (y >= bottom) return Math.min(gridPageTotal() - 1, end + Math.floor((y - bottom) / estimate));
    let low = 0, high = count - 1;
    while (low < high) {
      const mid = Math.floor((low + high) / 2);
      if (rows[first + mid].getBoundingClientRect().bottom <= y) low = mid + 1;
      else high = mid;
    }
    return start + low;
  }
  function rowTop(position) {
    if (position < start) return top + (position - start) * estimate;
    if (position >= end) return bottom + (position - end) * estimate;
    return rows[first + position - start].getBoundingClientRect().top;
  }
  const viewTop = bounds.top + box.clientTop * scale;
  return {
    firstVisible: positionAt(viewTop + $("head").getBoundingClientRect().height),
    lastVisible: positionAt(viewTop + box.clientHeight * scale - 1),
    end, rowTop, scale,
  };
}

function scrollReviewRows() {
  if (!gridIsContinuous() || gridScrollFrame) return;
  gridScrollFrame = requestAnimationFrame(async () => {
    gridScrollFrame = 0;
    if (!gridIsContinuous() || gridPageTotal() <= PAGE) return;
    if (rowsRequest) {
      gridScrollPending = true;
      return;
    }
    const geometry = gridWindowGeometry();
    if (!geometry) return;
    if ((state.offset === 0 || geometry.firstVisible >= state.offset + 16)
      && (geometry.end >= gridPageTotal() || geometry.lastVisible < geometry.end - 16)) return;
    const offset = Math.min(gridPageTotal() - PAGE, Math.max(0, geometry.firstVisible - 60));
    if (offset === state.offset) return;
    await loadRows(false, true, { offset });
  });
}

const reviewHistory = [];
let restoringReviewPlace = false;

function rememberReviewPlace() {
  if (restoringReviewPlace) return;
  const tab = $("doctabs").querySelector(".active")?.dataset.tab;
  if (!tab) return;
  const place = {
    tab, caseId: state.openCase?.id, analysis: state.analysis, offset: state.offset,
    analysisPath: currentAnalysis()?.path,
    scrollTop: $("gridbody").scrollTop, scrollLeft: $("gridbody").scrollLeft,
    path: [...state.path], expandAll: state.expandAll, branches: [...state.groupBranches],
    parents: structuredClone(gridGroupPositions),
    view: structuredClone(currentViewFields()),
    sub: $("actions-view").querySelector(".subtab.active")?.dataset.sub,
  };
  const previous = reviewHistory.at(-1);
  if (previous && ["tab", "caseId", "analysis", "offset", "sub"].every(key => previous[key] === place[key])
    && place.expandAll === previous.expandAll && JSON.stringify(place.branches) === JSON.stringify(previous.branches)
    && JSON.stringify(place.path) === JSON.stringify(previous.path)
    && JSON.stringify(place.view) === JSON.stringify(previous.view)) return;
  reviewHistory.push(place);
  if (reviewHistory.length > 50) reviewHistory.shift();
  $("workspace-back").disabled = false;
}

async function reviewBack() {
  if (restoringReviewPlace || !reviewHistory.length) return;
  const place = reviewHistory.pop();
  restoringReviewPlace = true;
  try {
    closeModals();
    if (place.caseId && place.caseId !== state.openCase?.id) {
      if (!await openCase(place.caseId, place.analysis, false, () => reviewHistory.push(place))) return;
    } else if (!place.caseId && state.openCase && !closeCase()) {
      reviewHistory.push(place);
      return;
    }
    if (place.caseId && place.tab === "analyses") {
      const target = state.openCase.analyses.find(item => item.path === place.analysisPath);
      if (!target) { showTab("analyses"); say("The previous grid is outside the current layout.", true); return; }
      state.analysis = target.index;
      resetAnalysisQuery();
      applyViewFields(place.view);
      state.expandAll = place.expandAll;
      state.groupBranches = new Set(place.branches);
      state.path = place.path;
      for (const [key, offset] of place.parents) gridGroupPositions.set(key, offset);
      state.offset = place.offset;
      renderTree();
      showTab("analyses");
      if (await loadRows(false)) {
        $("gridbody").scrollTop = place.scrollTop;
        $("gridbody").scrollLeft = place.scrollLeft;
      }
    } else {
      showTab(place.tab);
      if (place.tab === "actions" && place.sub) showWorkspaceSub(place.sub);
    }
  } finally {
    restoringReviewPlace = false;
    $("workspace-back").disabled = reviewHistory.length === 0;
  }
}

async function selectReviewAnalysis(index, filter = null) {
  if (!state.openCase) return false;
  if (index !== state.analysis || filter) rememberReviewPlace();
  state.analysis = index;
  resetAnalysisQuery();
  const restored = currentAnalysis()?.session_view;
  if (!filter && restored) applyViewFields(restored);
  if (filter) state.filters = [filter];
  renderTreeSelection();
  return loadRows(true);
}

let reviewSearchRevision = 0;

function openReviewSearch(scope, text = $("search").value) {
  reviewSearchRevision++;
  $("global-scope").value = scope;
  $("global-text").value = text;
  $("search-modal").classList.add("show");
  $("global-text").focus();
}

function submitReviewSearch() {
  const text = $("search").value.trim(), scope = $("search-scope").value;
  if (scope === "analysis") { state.search = text; return loadRows(true); }
  openReviewSearch(scope, text);
  return runGlobalSearch();
}

function renderReviewSearch(payload, scope) {
  const cases = payload.cases || [payload];
  const count = cases.reduce((sum, item) => sum + item.analyses.filter(analysis => analysis.count).length, 0);
  const skipped = payload.skipped || [];
  const unavailable = cases.flatMap(item => item.unavailable || []);
  $("global-summary").textContent = `${payload.total} hit(s) in ${count} analysis(es)`
    + (scope === "library" ? ` · ${cases.length} matching case(s) of ${payload.searched}` : "")
    + (skipped.length ? ` · ${skipped.length} unreadable case(s)` : "")
    + (unavailable.length ? ` · ${unavailable.length} unavailable analysis(es)` : "");
  const term = payload.text;
  $("global-results").innerHTML = cases.map(item => {
    const analyses = item.analyses.filter(analysis => analysis.count);
    if (!analyses.length) return "";
    const contents = analyses.map(analysis => {
      const path = `data-review-case="${escapeHtml(item.case)}" data-review-index="${analysis.index ?? ""}"
        data-review-path="${escapeHtml(analysis.recorded_path || "")}"`;
      return `<div class="analysis-hit"><header><b>${escapeHtml(analysis.label)}${analysis.closed ? " · closed" : ""}</b>
        ${analysis.closed ? '<span class="note">Open a matching row to inspect or reopen its source.</span>'
          : `<button class="btn" ${path} data-review-grid>Open filtered grid</button>`}</header>
        ${reviewSearchRows(analysis, term, path)}</div>`;
    }).join("");
    return scope === "library" ? `<section><h4>${escapeHtml(item.case_name)}</h4>${contents}</section>` : contents;
  }).join("") + skipped.map(item => `<p class="note">${escapeHtml(item.case)} · ${escapeHtml(item.error)}</p>`).join("")
    + unavailable.map(item => `<p class="note">${escapeHtml(item.label)} — source unavailable</p>`).join("");
  if (!payload.total && !skipped.length && !unavailable.length) $("global-results").textContent = "No matching row.";
  $("global-results").dataset.term = term;
}

function reviewSearchRows(analysis, term, path, offset = 0) {
  const rows = analysis.rows.slice(0, 8);
  const end = offset + rows.length;
  return `<div class="review-search-page">
    <div class="pager">
      <button type="button" class="btn" ${path} data-review-offset="${Math.max(0, offset - 8)}" ${offset ? "" : "disabled"}>Previous</button>
      <span role="status">${rows.length ? `${offset + 1}–${end}` : "0"} of ${analysis.count}</span>
      <button type="button" class="btn" ${path} data-review-offset="${rows.length ? end : offset}" ${end < analysis.count ? "" : "disabled"}>${rows.length ? "Next" : "Show matches"}</button>
    </div>
    ${rows.map(row => `<button type="button" class="hit" ${path} data-review-row="${row.row_id}"
      data-review-record="${escapeHtml(row.reference?.record || "")}" data-review-line="${row.reference?.line || ""}"
      title="${escapeHtml(row.file || "")}"><strong>Row ${row.row_id}</strong>
      ${(row.matches || []).map(match => `<span>${escapeHtml(match.column)} · ${markText(match.value, [term])}</span>`).join("")}
      ${row.file ? `<small>${escapeHtml(row.file)}</small>` : ""}</button>`).join("")}
  </div>`;
}

async function pageReviewSearch(button, id, index, term) {
  const page = button.closest(".review-search-page");
  const offset = Number(button.dataset.reviewOffset);
  const previous = button.textContent === "Previous";
  const params = new URLSearchParams({ text: term, recorded_path: button.dataset.reviewPath, limit: 8, offset });
  if (index != null) params.set("index", String(index));
  page.querySelectorAll("button[data-review-offset]").forEach(control => {
    control.dataset.wasDisabled = String(control.disabled);
    control.disabled = true;
  });
  try {
    const result = await api(`/api/cases/${id}/search?${params}`);
    if (!page.isConnected) return;
    const section = page.parentElement;
    if (button.dataset.reviewPath && result.analyses[0]?.recorded_path !== button.dataset.reviewPath) {
      throw new Error("The original analysis changed. Refresh the search.");
    }
    const path = `data-review-case="${escapeHtml(id)}" data-review-index="${index ?? ""}"
      data-review-path="${escapeHtml(result.analyses[0]?.recorded_path || "")}"`;
    page.outerHTML = reviewSearchRows(result.analyses[0], term, path, offset);
    const buttons = section.querySelectorAll("button[data-review-offset]:not([disabled])");
    (previous ? buttons[0] : buttons[buttons.length - 1])?.focus();
  } catch (error) {
    if (page.isConnected) {
      page.querySelectorAll("button[data-review-offset]").forEach(control => {
        control.disabled = control.dataset.wasDisabled === "true";
      });
      say(error.message, true);
    }
  }
}

let facet = null;

const RECMD_FIELD_LABELS = {
  category: "Category", rule: "Rule", hive: "Source hive", key: "Registry key", value: "Value name",
  file: "Collected file",
};

function currentRecmdColumns() {
  if (!state.openCase || state.columnContext !== gridSourceKey()) return {};
  return state.payload?.recmd_columns || {};
}

function openRecmdReview() {
  const fields = currentRecmdColumns();
  if (!Object.keys(fields).length) return;
  const source = fields.hive === undefined ? "file" : "hive";
  const order = fields.category === undefined ? ["key", "value", source] : ["category", "rule", source];
  const columns = roles => roles.map(role => fields[role]).filter(index => index !== undefined);
  const button = (label, action) => {
    const element = document.createElement("button");
    element.type = "button";
    element.className = "btn";
    element.textContent = label;
    element.onclick = action;
    return element;
  };
  const group = roles => {
    rememberReviewPlace();
    state.groups = columns(roles);
    state.interval = "";
    state.order = "value";
    state.orderDesc = false;
    reloadRecmdView();
  };
  const presets = [
    button(`Group by ${order.filter(role => fields[role] !== undefined)
      .map(role => RECMD_FIELD_LABELS[role].toLowerCase()).join(" → ")}`, () => group(order)),
    button(`Sort by ${RECMD_FIELD_LABELS[order[0]].toLowerCase()}`, () => {
      rememberReviewPlace();
      state.groups = [];
      state.multiSort = columns(order).map(column => ({ column, descending: false, kind: "text" }));
      state.sort = state.multiSort[0].column;
      state.sortType = "text";
      state.descending = false;
      reloadRecmdView();
    }),
  ];
  if (fields[source] !== undefined) {
    presets.splice(1, 0, button(`Group by ${RECMD_FIELD_LABELS[source].toLowerCase()} first`, () =>
      group([source, ...order.filter(role => role !== source)])));
  }
  if (fields.file !== undefined && source !== "file") {
    presets.splice(-1, 0, button("Group by collected file first", () =>
      group(["file", ...order])));
  }
  $("recmd-presets").replaceChildren(...presets);
  $("recmd-filters").replaceChildren(...Object.entries(fields).map(([role, index]) =>
    button(`Filter by ${RECMD_FIELD_LABELS[role].toLowerCase()}`, () => {
      closeModals();
      openColumnValues(index);
    })));
  $("recmd-modal").classList.add("show");
  presets[0].focus();
}

function reloadRecmdView() {
  state.groupBranches.clear();
  state.expandAll = false;
  state.path = [];
  gridGroupPositions.clear();
  closeModals();
  loadRows(true);
}

function readColumnValues(column) {
  const item = state.filters.find(filter => filter.column === column && filter.operator === "one_of");
  if (!item) return [];
  try { return JSON.parse(item.value); } catch (_) { return []; }
}

function openColumnValues(column) {
  if (!state.openCase) return;
  facet = {
    column, analysis: state.analysis, caseId: state.openCase.id, offset: 0, seq: 0,
    checked: new Set(readColumnValues(column)),
  };
  $("column-values-title").textContent = `Values in ${state.columns[column + 1]}`;
  $("column-values-search").value = "";
  $("column-values-modal").classList.add("show");
  $("column-values-search").focus();
  loadColumnValues(facet, 0);
}

async function loadColumnValues(current, offset) {
  if (!current || state.openCase?.id !== current.caseId || state.analysis !== current.analysis) return;
  const seq = ++current.seq;
  $("column-values-status").textContent = "Counting matching values…";
  try {
    const result = await apiPost(`/api/cases/${current.caseId}/analyses/${current.analysis}/column-values`, {
      column: current.column, offset, text: $("column-values-search").value,
      context: { ...liveView(), filters: state.filters.map(item => [item.column, item.operator, item.value]),
        groups: [...state.groups], interval: state.interval, path: [...state.path] },
    });
    if (facet !== current || current.seq !== seq || state.openCase?.id !== current.caseId
      || state.analysis !== current.analysis) return;
    current.offset = offset;
    current.next = result.next;
    const list = $("column-values-list");
    list.replaceChildren(...result.values.map(([value, count]) => {
      const label = document.createElement("label");
      const input = document.createElement("input");
      input.type = "checkbox";
      input.checked = current.checked.has(value);
      const name = document.createElement("span"), total = document.createElement("span");
      name.textContent = groupPathValue(value);
      name.title = value;
      total.textContent = count.toLocaleString();
      total.className = "pin";
      input.onchange = () => {
        if (input.checked) current.checked.add(value); else current.checked.delete(value);
        updateFacetStatus(current, result.values.length);
      };
      label.append(input, name, total);
      return label;
    }));
    $("column-values-prev").disabled = !offset;
    $("column-values-more").disabled = result.next == null;
    updateFacetStatus(current, result.values.length);
  } catch (error) {
    if (facet === current && current.seq === seq) $("column-values-status").textContent = error.message;
  }
}

function updateFacetStatus(current, shown) {
  $("column-values-status").textContent = `${current.checked.size} selected · ${shown} values shown`;
}

function applyColumnValues() {
  if (!facet || state.openCase?.id !== facet.caseId || state.analysis !== facet.analysis) return;
  const value = JSON.stringify([...facet.checked]);
  if (facet.checked.size > 100) { say("Select up to 100 values.", true); return; }
  state.filters = state.filters.filter(item => item.column !== facet.column);
  if (facet.checked.size) state.filters.push({ column: facet.column, operator: "one_of", value });
  closeModals();
  loadRows(true);
}

const sourceTree = new Map();
let treeMenuTarget = null;

function treeSourceKey(index) {
  const item = typeof index === "object" && index !== null ? index : analysisAt(Number(index));
  return item ? `${state.openCase.id}/${item.path || item.recorded_path}` : "";
}

function treeSourceChildren(item, depth) {
  const key = treeSourceKey(item);
  const entry = sourceTree.get(key);
  if (!entry?.open) return "";
  const files = entry.values.map(([file, count], index) =>
    item.tree_source_files?.some(source => source.path === file && source.deleted) ? "" :
    `<button type="button" class="node tree-source" style="padding-left:${20 + depth * 12}px" data-source-index="${item.index}"
      data-source-file="${index}" title="${escapeHtml(file)}"><span class="nlabel">${escapeHtml(file.split(/[\\/]/).at(-1) || "(source unavailable)")}</span>
      <small>${count.toLocaleString()}</small></button>`).join("");
  return files + (entry.loading ? '<div class="node">Reading source files…</div>' : "")
    + (entry.next != null ? `<button class="node tree-source" style="padding-left:${20 + depth * 12}px"
      data-source-index="${item.index}" data-source-more>More files…</button>` : "");
}

async function expandTreeSources(index, offset = 0) {
  const id = state.openCase?.id;
  if (!id) return;
  const key = treeSourceKey(index);
  if (!key) return;
  let entry = sourceTree.get(key);
  if (!offset && entry?.open) { entry.open = false; renderTree(); return; }
  if (!offset) {
    entry = { open: true, loading: true, values: [], next: null };
    sourceTree.set(key, entry);
  } else if (!entry || entry.loading) return;
  entry.loading = true;
  entry.next = null;
  renderTree();
  try {
    const result = await apiPost(`/api/cases/${id}/analyses/${index}/column-values`, { offset, recorded_path: analysisAt(index)?.recorded_path });
    if (sourceTree.get(key) !== entry) return;
    entry.values.push(...result.values);
    entry.column = result.column;
    entry.next = result.next;
  } catch (error) {
    if (state.openCase?.id === id) say(error.message, true);
  } finally {
    entry.loading = false;
    if (state.openCase?.id === id) renderTree();
  }
}

function provenanceSummary(origin) {
  if (!origin || ![origin.file, origin.recorded_file, origin.reader].some(Boolean)) return "";
  const hive = origin.recmd?.hive;
  const rows = [
    [hive && hive === origin.file ? "Source hive" : "Source file", origin.file],
    ["Source hive", hive === origin.file ? "" : hive],
    ["File recorded by the reader", origin.recorded_file],
    ["Reader", origin.reader], ["Parser output", origin.working_file],
    ["Registry batch", origin.batch],
    ["RECmd category", origin.recmd?.category], ["RECmd rule", origin.recmd?.rule],
  ].filter(([, value]) => value);
  return `<dl class="evidence-origin">${rows.map(([name, value]) =>
    `<dt>${escapeHtml(name)}</dt><dd>${escapeHtml(String(value))}</dd>`).join("")}</dl>`;
}

function reviewRowProvenance(row) {
  if (row.provenance) return provenanceSummary(row.provenance);
  const item = currentAnalysis();
  const info = item?.source_info || {};
  const merged = info.parser === "organized" || /\/results\/organisation-/.test((item?.source || "").replaceAll("\\", "/"));
  const normalize = name => name.toLowerCase().replace(/[^a-z0-9]/g, "");
  const fields = new Map(state.columns.map((name, index) => [normalize(name), row[index]]));
  const file = (merged ? row[2] : item?.source) || "";
  const reader = merged ? row[3] : info.parser;
  const recorded = ["hivepath", "sourcefile", "sourcefilename", "firebladeevtxsource"].map(key => fields.get(key)).find(Boolean);
  return provenanceSummary({ file, recorded_file: recorded === file ? "" : recorded, reader,
    batch: reader === "RECmd" ? "Kroll_Batch.reb" : "", working_file: merged ? "" : info.working_path });
}

const LNK_DATES = {
  sourcecreated: "Creation of the shortcut file read by the parser",
  sourcemodified: "Modification of the shortcut file read by the parser",
  sourceaccessed: "Last access recorded for the shortcut file read by the parser",
  targetcreated: "Target creation recorded inside the shortcut",
  targetmodified: "Target modification recorded inside the shortcut",
  targetaccessed: "Target access recorded inside the shortcut",
  trackercreatedon: "Timestamp from the shortcut tracking block",
};

function reviewDateRows(columns, values, provided) {
  const keys = columns.map(name => name.toLowerCase().replace(/[^a-z0-9]/g, ""));
  if (!provided && !(keys.includes("sourcecreated") && keys.includes("targetcreated"))) return "";
  const rows = columns.map((column, index) => {
    const label = provided ? provided[column] : LNK_DATES[keys[index]];
    if (!label) return "";
    return `<tr><th title="${escapeHtml(column)}">${escapeHtml(label)}</th>
      <td>${escapeHtml(String(values[index] ?? "(empty)"))}</td>
      <td><button class="btn" data-lnk-clock="${index}">Use in timeline</button></td></tr>`;
  }).filter(Boolean).join("");
  return rows ? `<div class="lnk-dates"><b>Shortcut timestamps</b>
    <div class="note">Use a shortcut date to study the .lnk file. If it was copied or extracted, check the original filesystem metadata. Target dates describe metadata saved inside the shortcut. Corroborate execution with another artifact.</div>
    <table>${rows}</table></div>` : "";
}

const defaultQuickMarks = [
  { code: "H", label: "High" }, { code: "M", label: "Medium" },
  { code: "L", label: "Low" }, { code: "FP", label: "False positive" },
];
const markRequests = new Set();
const ROW_MARK_HELP = "Click to cycle quick observation tags. Ctrl-click toggles selection; Shift-click another square selects a range. Click a selected square to tag multiple selected rows. Alt-click to bookmark.";
const BOOKMARK_HELP = "Click to toggle the bookmark for this row. Ctrl-click toggles row selection; Shift-click another square selects a range.";
const defaultTagColours = { row: "#ffeb8a", letter: "#252011" };

function rowMarkLabel(id, quick, bookmark, quickTagCount) {
  const action = quickTagCount ? "Quick tag for" : "Toggle bookmark for";
  return [`${action} row ${id}`, quick?.label, bookmark && "bookmarked"].filter(Boolean).join(", ");
}

function quickMarks() {
  return reviewSetting("fireblade.quickMarks", defaultQuickMarks);
}

function markColours(mark) {
  const colour = key => /^#[0-9a-f]{6}$/i.test(mark?.[key]) ? mark[key] : defaultTagColours[key];
  return { row: colour("row"), letter: colour("letter") };
}

function tagRowStyle(colours) {
  const [red, green, blue] = colours.row.slice(1).match(/../g).map(hex => parseInt(hex, 16));
  const text = red * .299 + green * .587 + blue * .114 > 145 ? "#191919" : "#ffffff";
  return `--tag-row:${colours.row};--tag-letter:${colours.letter};--tag-text:${text};`;
}

function readQuickMarks() {
  return $("quick-marks-text").value.split(/\r?\n/).map(line => line.trim()).filter(Boolean).map(line => {
    const at = line.indexOf("=");
    const code = (at < 0 ? line : line.slice(0, at)).trim().toUpperCase();
    return { code, label: (at < 0 ? code : line.slice(at + 1)).trim() || code };
  });
}

function renderMarkColours() {
  const list = $("quick-mark-colours");
  const colours = new Map(quickMarks().map(mark => [mark.code, markColours(mark)]));
  for (const row of list.children) {
    colours.set(row.dataset.code, {row: row.querySelector("[data-colour=row]").value,
                                    letter: row.querySelector("[data-colour=letter]").value});
  }
  list.replaceChildren(...readQuickMarks().slice(0, 20).map(mark => {
    const row = document.createElement("div");
    row.className = "row";
    row.dataset.code = mark.code;
    const name = document.createElement("b");
    name.textContent = mark.code;
    row.append(name);
    for (const key of ["row", "letter"]) {
      const label = document.createElement("label"), input = document.createElement("input");
      input.type = "color";
      input.dataset.colour = key;
      input.value = (colours.get(mark.code) || defaultTagColours)[key];
      input.setAttribute("aria-label", `${mark.code} ${key} colour`);
      label.append(key === "row" ? "Row " : "Letter ", input);
      row.append(label);
    }
    return row;
  }));
}

function openQuickMarks() {
  $("quick-marks-text").value = quickMarks().map(mark => `${mark.code} = ${mark.label}`).join("\n");
  $("quick-mark-colours").replaceChildren();
  renderMarkColours();
  $("quick-marks-error").textContent = "";
  $("quick-marks-modal").classList.add("show");
}

async function cycleRowMark(id, bookmark) {
  const marks = quickMarks();
  if (bookmark || !marks.length) {
    await markSelection(!state.bookmarks.has(String(id)), [id]);
    return;
  }
  const row = quickMarkEdit(id);
  const next = marks[marks.findIndex(item => item.code === row.expected) + 1] || {};
  await saveQuickMark(capturedGrid(), [row], next);
}

function quickMarkEdit(id) {
  return { row: Number(id), expected: state.payload?.row_marks?.[id]?.code || "" };
}

function openSelectionQuickTags(ids) {
  const dialog = $("selection-quick-tags-modal");
  const grid = capturedGrid(), rows = ids.map(quickMarkEdit);
  $("selection-quick-tags-title").textContent = `Tag ${rows.length} selected rows`;
  const buttons = [...quickMarks(), {code: "", label: "Clear quick tag"}].map(mark => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "btn";
    button.textContent = mark.code && mark.code !== mark.label ? `${mark.code} · ${mark.label}` : mark.label;
    button.onclick = async () => {
      dialog.classList.remove("show");
      if (!grid.current()) return;
      try {
        await saveQuickMark(grid, rows, mark);
      } catch (error) {
        if (grid.current()) await loadRows(false, true);
        say(error.message, true);
      }
    };
    return button;
  });
  $("selection-quick-tags").replaceChildren(...buttons);
  dialog.classList.add("show");
  buttons[0]?.focus();
}

async function saveQuickMark(grid, rows, mark) {
  if (!grid.caseId) return;
  const source = gridSourceKey();
  const keys = rows.map(({row}) => `${source}/${row}`);
  const multiple = rows.length > 1;
  if (keys.some(key => markRequests.has(key))) {
    if (multiple) say("A selected quick tag is still saving. Try again when it finishes.", true);
    return;
  }
  keys.forEach(key => markRequests.add(key));
  if (multiple) say(`Saving quick tags for ${rows.length} rows…`);
  try {
    const response = await apiPost(`${grid.path}/${multiple ? "row-marks" : "row-mark"}`, {
      ...(multiple ? {rows} : rows[0]), code: mark.code || "", label: mark.label || "",
      recorded_path: grid.recordedPath,
    });
    annotationRevision++;
    if (gridSourceKey() !== source || !state.payload) return;
    const result = multiple ? response : {[rows[0].row]: response};
    const stored = state.payload.row_marks ||= {};
    const visible = new Set(state.rows.map(row => String(row[0])));
    for (const [id, value] of Object.entries(result)) {
      if (!visible.has(id)) continue;
      if (value.code) stored[id] = value; else delete stored[id];
    }
    renderGrid();
    if (Object.values(result).some(value => !value.code) || state.groups.includes(TAG_GROUP_COLUMN)) {
      await loadRows(false, true);
    }
    if (multiple && grid.current()) {
      say(mark.code ? `${mark.code} applied to ${rows.length} rows` : `Quick tags cleared from ${rows.length} rows`);
    }
  } finally { keys.forEach(key => markRequests.delete(key)); }
}

const TIMELINE_GROUP_LABELS = {
  analysis: "Analysis", day: "UTC day", date_status: "Date availability", bookmark: "Bookmark status",
};
const TIMELINE_GROUP_MIME = "application/x-fireblade-timeline-group";
let tableGroupEditor = null;

function chooseTableGrouping(options, selected, onApply) {
  tableGroupEditor = onApply;
  const list = $("table-group-levels");
  const keys = [...selected, ...Object.keys(options).filter(key => !selected.includes(key))];
  list.replaceChildren(...keys.map(key => {
    const row = document.createElement("div");
    row.className = "row";
    const label = document.createElement("label"), input = document.createElement("input");
    input.type = "checkbox";
    input.value = key;
    input.checked = selected.includes(key);
    label.append(input, options[key]);
    row.append(label);
    for (const [text, direction] of [["↑", -1], ["↓", 1]]) {
      const move = document.createElement("button");
      move.className = "btn";
      move.type = "button";
      move.textContent = text;
      move.setAttribute("aria-label", `Move ${options[key]} ${direction < 0 ? "up" : "down"}`);
      move.onclick = () => direction < 0 ? row.previousElementSibling?.before(row) : row.nextElementSibling?.after(row);
      row.append(move);
    }
    return row;
  }));
  $("table-group-modal").classList.add("show");
}

const timelineGrouping = { levels: [], path: [], parents: new Map() };

function timelineGroupLabel(field, value, payload) {
  if (field === "analysis") return payload.sources.find(source => String(source.id) === value)?.name || groupPathValue(value);
  return groupPathValue(value);
}

function renderTimelineGroupBar() {
  const { levels } = timelineGrouping;
  $("timeline-group").classList.toggle("active", levels.length > 0);
  $("timeline-group-clear").hidden = !levels.length;
  $("timeline-group-chips").innerHTML = levels.map(field => {
    const label = TIMELINE_GROUP_LABELS[field];
    return `<span class="gchip"><span class="gname">${label}</span>
      <button type="button" class="gx" data-timeline-remove-group="${field}" aria-label="Remove ${label} grouping">×</button></span>`;
  }).join('<span class="gsep" aria-hidden="true">›</span>');
}

function applyTimelineGroups(levels) {
  timelineState.rangeRecords = false;
  Object.assign(timelineGrouping, { levels, path: [], parents: new Map() });
  renderTimelineGroupBar();
  loadTimeline(true);
}

function returnToTimelineGroup(depth) {
  timelineGrouping.path = timelineGrouping.path.slice(0, depth);
  const saved = timelineGrouping.parents.get(JSON.stringify(timelineGrouping.path));
  loadTimeline(true, false, false, saved || null);
}

function renderTimelineTableHeader(grouped) {
  $("timeline-table-cols").hidden = grouped;
  $("timeline-group-cols").hidden = !grouped;
  $("timeline-group-head").hidden = !grouped;
  $("timeline-sort-head").hidden = grouped;
  $("timeline-column-filters").hidden = grouped;
  $("timeline-column-clear").hidden = !Object.keys(timelineState.columnFilters).length;
  const { sort, descending } = timelineState;
  $("timeline-sort-head").querySelectorAll("[data-timeline-sort]").forEach(button => {
    const sorted = button.dataset.timelineSort === sort;
    const header = button.closest("th");
    if (sorted) header.setAttribute("aria-sort", descending ? "descending" : "ascending");
    else header.removeAttribute("aria-sort");
    header.classList.toggle("sorted", sorted);
    button.querySelector(".sort").textContent = sorted ? (descending ? "▾" : "▴") : "";
  });
}

function renderTimelineGrouped(payload) {
  const trail = $("timeline-group-path");
  renderGroupTrail(trail, timelineGrouping.path, (value, depth) =>
    timelineGroupLabel(timelineGrouping.levels[depth], value, payload), returnToTimelineGroup);
  if (timelineGrouping.path.length) {
    const root = document.createElement("button");
    root.type = "button";
    root.textContent = "All groups";
    root.onclick = () => returnToTimelineGroup(0);
    trail.prepend(root, " › ");
  }
  const hasGroups = Array.isArray(payload.groups);
  renderTimelineTableHeader(hasGroups);
  if (!hasGroups) return false;
  const field = timelineGrouping.levels[timelineGrouping.path.length];
  $("timeline-group-heading").textContent = TIMELINE_GROUP_LABELS[field];
  const markup = payload.groups.map(([value, count], index) =>
    `<tr class="outline-group"><td><button type="button" class="group-focus" data-timeline-group="${index}" data-group-depth="${timelineGrouping.path.length}">▸ ${escapeHtml(timelineGroupLabel(field, value, payload))}</button></td>
      <td class="group-count">${count.toLocaleString()}</td></tr>`).join("");
  renderTimelineWindow(payload, markup, payload.groups.length, 2);
  const first = payload.count ? timelineState.offset + 1 : 0;
  const last = timelineState.offset + payload.groups.length;
  $("timeline-info").textContent = `${first}–${last} / ${payload.count} group(s) · ${payload.extent.rows} event(s)`;
  $("timeline-info-extra").textContent = "";
  setTimelineRowActions(false);
  return true;
}

const tableGroups = new Map();

function openCurrentGrouping() {
  const tab = $("doctabs").querySelector(".active")?.dataset.tab;
  const view = { timeline: "timeline-group", hayabusa: "finding-table-group", ioc: "ioc-group" }[tab];
  if (view) { $(view).click(); return; }
  const sub = $("actions-view").querySelector(".subtab.active")?.dataset.sub;
  const body = tab === "actions" ? {
    actions: "action-rows", indicators: "indicator-rows", entities: "entity-rows", tracking: "tracking-rows",
  }[sub] : { imports: "imports-rows", cases: "cases-body" }[tab];
  if (body) { tableGroups.get($(body))?.button.click(); return; }
  if (tab === "analyses" || memoryWorkspace.gridVisible()) openGroupPicker();
}

function installTableGrouping(id, button, options, render) {
  const body = $(id), wrap = body.closest(".gridwrap, .caseswrap");
  const controls = document.createElement("div");
  controls.className = "table-group-controls";
  if (!button) {
    button = document.createElement("button");
    button.type = "button";
    button.className = "btn";
    button.textContent = "Group…";
    controls.append(button);
  }
  const trail = document.createElement("nav");
  trail.setAttribute("aria-label", "Grouping path");
  trail.className = "group-trail";
  controls.append(trail);
  wrap.before(controls);
  const group = { levels: [], path: [], options, button, trail };
  group.refresh = render || (() => paintTableGroups(body, group));
  tableGroups.set(body, group);
  button.onclick = () => chooseTableGrouping(options, group.levels, levels => {
    group.levels = levels;
    group.path = [];
    group.refresh();
  });
  if (render) return;
  new MutationObserver(records => {
    if (records.some(record => [...record.addedNodes, ...record.removedNodes].some(node =>
      node.nodeType === Node.ELEMENT_NODE && !node.classList.contains("table-review-group")))) paintTableGroups(body, group);
  }).observe(body, { childList: true });
  paintTableGroups(body, group);
}

function paintTableGroups(body, group) {
  body.querySelectorAll(".table-review-group").forEach(row => row.remove());
  const columns = body.closest("table").tHead.rows[0].cells.length;
  const rows = [...body.rows].filter(row => row.cells.length === columns);
  const value = (row, level) => {
    const field = group.levels[level];
    return row.dataset[field] ?? row.cells[Number(field)]?.textContent.trim() ?? "";
  };
  const matches = rows.filter(row => group.path.every((key, level) => value(row, level) === key));
  const shown = new Set(matches);
  const field = group.levels[group.path.length];
  for (const row of rows) row.hidden = Boolean(group.levels.length && (field !== undefined || !shown.has(row)));
  paintTableGroupTrail(group);
  if (field === undefined) return;
  const groups = new Map();
  for (const row of matches) {
    const key = value(row, group.path.length);
    groups.set(key, (groups.get(key) || 0) + 1);
  }
  body.prepend(tableGroupRows(group, field, groups, columns));
}

function paintTableGroupTrail(group) {
  renderGroupTrail(group.trail, group.path, (key, depth) =>
    `${group.options[group.levels[depth]]} · ${groupPathValue(key)}`, depth => {
    group.path = group.path.slice(0, depth);
    group.refresh();
  });
  if (group.path.length) {
    const root = document.createElement("button");
    root.textContent = "All groups";
    root.type = "button";
    root.onclick = () => { group.path = []; group.refresh(); };
    const back = document.createElement("button");
    back.type = "button";
    back.textContent = "← Parent";
    back.onclick = () => { group.path.pop(); group.refresh(); };
    group.trail.prepend(root, back, " › ");
  }
  group.button.classList.toggle("active", group.levels.length > 0);
}

function tableGroupRows(group, field, groups, columns) {
  const fragment = document.createDocumentFragment();
  for (const [key, count] of groups) {
    const row = document.createElement("tr");
    row.className = "table-review-group";
    const cell = row.insertCell();
    cell.colSpan = columns;
    const button = document.createElement("button");
    button.type = "button";
    button.className = "btn";
    button.textContent = `▸ ${group.options[field]} · ${groupPathValue(key)} (${count})`;
    button.onclick = () => { group.path.push(key); group.refresh(); };
    cell.append(button);
    fragment.append(row);
  }
  return fragment;
}

document.addEventListener("DOMContentLoaded", () => {
  $("workspace-back").onclick = reviewBack;
  document.addEventListener("keydown", event => {
    if (event.altKey && event.key === "ArrowLeft" && reviewHistory.length) {
      event.preventDefault();
      reviewBack();
    }
  });
  $("search-submit").onclick = submitReviewSearch;
  $("recmd-review").onclick = openRecmdReview;
  if (CASE_PREFIX) {
    for (const id of ["search-scope", "global-scope"]) {
      const option = $(id).querySelector('option[value="library"]');
      option.disabled = true;
      option.textContent = "Across cases (single-container Host)";
    }
  }
  $("global-results").addEventListener("click", async event => {
    const button = event.target.closest("[data-review-case]");
    if (!button) return;
    const index = button.dataset.reviewIndex === "" ? null : Number(button.dataset.reviewIndex), id = button.dataset.reviewCase;
    const term = $("global-results").dataset.term;
    if (button.hasAttribute("data-review-offset")) {
      await pageReviewSearch(button, id, index, term);
      return;
    }
    await openSearchHit(id, button.dataset.reviewPath, index,
      button.hasAttribute("data-review-row") ? Number(button.dataset.reviewRow) : null, [], term,
      button.dataset.reviewRecord ? {record: button.dataset.reviewRecord, line: Number(button.dataset.reviewLine)} : null);
  });
  $("columns-hidden-only").onchange = updateColumnList;
  $("family-save").onclick = saveFamilyDisplay;
  $("pane-tabs").addEventListener("click", event => {
    if (event.target.closest("[data-grid-preferences]")) openColumnManager();
    const wrap = event.target.closest("[data-grid-wrap]");
    if (wrap) openGridWrap(wrap);
    if (event.target.closest("[data-grid-provenance]")) openIntegrity();
  });
  $("grid-hidden-columns").onclick = () => {
    openColumnManager();
    $("columns-hidden-only").checked = true;
    updateColumnList();
  };
  $("case-bookmark-filters").onsubmit = event => { event.preventDefault(); showCaseBookmarks(); };
  $("case-bookmark-scope").onchange = () => showCaseBookmarks();
  $("case-bookmark-note-state").onchange = () => showCaseBookmarks();
  $("case-bookmark-reset").onclick = () => {
    $("case-bookmark-query").value = $("case-bookmark-source").value = "";
    $("case-bookmark-note-state").value = "all";
    showCaseBookmarks();
  };
  $("case-bookmark-current-filter").onclick = () => {
    if (!currentAnalysis()) return;
    closeModals();
    state.bookmarksOnly = !state.bookmarksOnly;
    $("bookmarks-only").classList.toggle("active", state.bookmarksOnly);
    loadRows(true);
  };
  $("grid-group-back").onclick = () => returnToGridGroup(state.path.length - 1);
  $("grid-go-mode").onchange = syncGridGoMode;
  $("grid-go-form").onsubmit = goToGridResult;
  $("gridbody").addEventListener("scroll", scrollReviewRows, { passive: true });
  $("head").addEventListener("click", event => {
    const values = event.target.closest("[data-column-values]");
    if (values) openColumnValues(Number(values.dataset.columnValues));
    if (event.target.closest("[data-row-mark-settings]")) openQuickMarks();
  });
  $("column-values-apply").onclick = applyColumnValues;
  const hideFacetColumn = async (caseWide = false) => {
    if (!facet || state.analysis !== facet.analysis || state.openCase?.id !== facet.caseId) return;
    const column = facet.column;
    const source = gridSourceKey();
    closeModals();
    if (caseWide) await setCaseColumnVisibility(state.columns[column + 1], true);
    else hideGridColumn(column);
    if (gridSourceKey() === source) $("grid-hidden-columns").focus({preventScroll: true});
  };
  $("column-values-hide").onclick = () => hideFacetColumn();
  $("column-values-hide-case").onclick = () => hideFacetColumn(true);
  let facetTimer;
  $("column-values-search").oninput = () => {
    clearTimeout(facetTimer);
    const current = facet;
    if (current) current.seq++;
    facetTimer = setTimeout(() => loadColumnValues(current, 0), 200);
  };
  $("column-values-prev").onclick = () => loadColumnValues(facet, Math.max(0, facet.offset - 100));
  $("column-values-more").onclick = () => { if (facet?.next != null) loadColumnValues(facet, facet.next); };
  $("quick-marks-text").oninput = renderMarkColours;
  $("quick-marks-save").onclick = () => {
    const marks = readQuickMarks();
    if (marks.length > 20 || new Set(marks.map(mark => mark.code)).size !== marks.length
      || marks.some(mark => !/^[\p{L}\d_-]{1,8}$/u.test(mark.code) || mark.label.length > 80)) {
      $("quick-marks-error").textContent = "Enter up to 20 unique codes with 1–8 letters, numbers, hyphens or underscores, and labels up to 80 characters.";
      return;
    }
    for (const [index, controls] of [...$("quick-mark-colours").children].entries()) {
      for (const input of controls.querySelectorAll("input")) marks[index][input.dataset.colour] = input.value;
    }
    if (storeReviewSetting("fireblade.quickMarks", marks)) {
      closeModals();
      renderGrid();
    }
  };
  $("tree").addEventListener("contextmenu", event => {
    const node = event.target.closest("[data-analysis], [data-group-key], [data-tree-match], [data-source-file]");
    if (!node) return;
    event.preventDefault();
    treeMenuTarget = node;
    const button = $("tree-expose-sources");
    const key = treeSourceKey(node.dataset.analysis);
    button.hidden = node.hasAttribute("data-tree-match") || node.hasAttribute("data-source-file");
    button.textContent = sourceTree.get(key)?.open ? "Hide source files" : "Show source files";
    $("tree-encoding").hidden = !treeEncodingCandidates(node).length;
    $("tree-delete-file").hidden = !treeDeleteCandidate(node);
    $("tree-menu").hidden = false;
    placePopup($("tree-menu"), event.clientX, event.clientY);
  });
  $("tree-expose-sources").onclick = () => {
    $("tree-menu").hidden = true;
    if (!treeMenuTarget?.isConnected) return;
    if (treeMenuTarget.hasAttribute("data-analysis")) {
      expandTreeSources(Number(treeMenuTarget.dataset.analysis));
    } else {
      treeState.collapsed.delete(treeMenuTarget.dataset.groupKey);
      renderTree();
    }
    treeMenuTarget = null;
  };
  $("tree-encoding").onclick = () => {
    $("tree-menu").hidden = true;
    const candidates = treeEncodingCandidates(treeMenuTarget);
    treeMenuTarget = null;
    openEncodingChooser(candidates);
  };
  $("tree-delete-file").onclick = () => {
    $("tree-menu").hidden = true;
    const node = treeMenuTarget, caseId = state.openCase?.id;
    treeMenuTarget = null;
    if (!node?.isConnected) return;
    deleteTreeFile(treeDeleteCandidate(node), caseId).catch(error => {
      if (state.openCase?.id === caseId) say(error.message, true);
    });
  };
  document.addEventListener("click", event => {
    if (!event.target.closest("#tree-menu")) $("tree-menu").hidden = true;
  });
  $("tree").addEventListener("click", event => {
    const file = event.target.closest("[data-source-index]");
    if (!file) return;
    const index = Number(file.dataset.sourceIndex);
    const entry = sourceTree.get(treeSourceKey(index));
    if (!entry) return;
    if (file.hasAttribute("data-source-more")) { expandTreeSources(index, entry.next); return; }
    const [value] = entry.values[Number(file.dataset.sourceFile)];
    selectReviewAnalysis(index, entry.column == null ? null : { column: entry.column, operator: "one_of", value: JSON.stringify([value]) });
  });
  for (const node of [$("details"), $("source-row-list")]) {
    node.addEventListener("click", event => {
      const button = event.target.closest("[data-lnk-clock]");
      if (!button || !state.openCase) return;
      const column = Number(button.dataset.lnkClock);
      const context = node === $("details")
        ? { index: state.analysis, header: state.columns[column + 1] }
        : node.reviewDateContext && { index: node.reviewDateContext.analysis, header: node.reviewDateContext.columns[column] };
      if (!context?.header) return;
      selectTimelineClock(context);
    });
  }
  $("table-group-apply").onclick = () => {
    const callback = tableGroupEditor;
    const levels = [...$("table-group-levels").querySelectorAll("input:checked")].map(input => input.value);
    closeModals();
    callback?.(levels);
  };
  $("timeline-group").onclick = () =>
    chooseTableGrouping(TIMELINE_GROUP_LABELS, timelineGrouping.levels, applyTimelineGroups);
  $("timeline-group-clear").onclick = () => {
    applyTimelineGroups([]);
    $("timeline-group").focus();
  };
  $("timeline-group-chips").onclick = event => {
    const field = event.target.closest("[data-timeline-remove-group]")?.dataset.timelineRemoveGroup;
    if (!field) return;
    applyTimelineGroups(timelineGrouping.levels.filter(level => level !== field));
    $("timeline-group").focus();
  };
  const timelineGroupBar = $("timeline-groupbar");
  $("timeline-sort-head").addEventListener("dragstart", event => {
    const field = event.target.closest("[data-timeline-group-field]")?.dataset.timelineGroupField;
    if (!field) return;
    event.dataTransfer.setData(TIMELINE_GROUP_MIME, field);
    event.dataTransfer.effectAllowed = "copy";
  });
  timelineGroupBar.addEventListener("dragover", event => {
    if (!event.dataTransfer.types.includes(TIMELINE_GROUP_MIME)) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = "copy";
    timelineGroupBar.classList.add("dropready");
  });
  timelineGroupBar.addEventListener("dragleave", event => {
    if (!timelineGroupBar.contains(event.relatedTarget)) timelineGroupBar.classList.remove("dropready");
  });
  timelineGroupBar.addEventListener("drop", event => {
    timelineGroupBar.classList.remove("dropready");
    const field = event.dataTransfer.getData(TIMELINE_GROUP_MIME);
    if (!Object.hasOwn(TIMELINE_GROUP_LABELS, field)) return;
    event.preventDefault();
    if (!timelineGrouping.levels.includes(field)) applyTimelineGroups([...timelineGrouping.levels, field]);
  });
  $("timeline-rows").addEventListener("click", event => {
    const group = event.target.closest("[data-timeline-group]");
    if (!group || Number(group.dataset.groupDepth) !== timelineGrouping.path.length) return;
    timelineGrouping.parents.set(JSON.stringify(timelineGrouping.path), {
      offset: timelineState.offset, scrollTop: $("timeline-body").scrollTop,
    });
    timelineGrouping.path.push(timelineState.payload.groups[Number(group.dataset.timelineGroup)][0]);
    loadTimeline(true);
  });
  $("ioc-group").onclick = () => chooseTableGrouping(IOC_GROUP_LABELS, iocGrouping.levels, levels => {
    if (!iocState.hunt) { say("Run or open a hunt to group its matches.", true); return; }
    Object.assign(iocGrouping, { levels, path: [], parents: new Map() });
    $("ioc-group").classList.toggle("active", levels.length > 0);
    iocPage(-iocState.offset);
  });
  $("ioc-rows").addEventListener("click", event => {
    const group = event.target.closest("[data-ioc-group]");
    if (!group || Number(group.dataset.groupDepth) !== iocGrouping.path.length) return;
    iocGrouping.parents.set(JSON.stringify(iocGrouping.path), iocState.offset);
    iocGrouping.path.push(iocState.groups[Number(group.dataset.iocGroup)][0]);
    iocPage(-iocState.offset);
  });
  const tables = {
    "hayabusa-rows": [ "finding-table-group", { 1: "Severity", 2: "Rule", 3: "Computer", 5: "Event ID", 6: "Technique", 7: "Channel" }, firstFindingPage],
    "imports-rows": [null, { 0: "Status", 1: "File", 2: "Reader", 3: "Reason" }, firstImportPage],
    "tracking-rows": [null, { 1: "Interest level", 3: "Information source", 4: "Impacted machine", tags: "Tags", confidence: "Confidence", verdict: "Verdict" }],
    "action-rows": [null, { 1: "Status", 2: "Priority", 3: "Owner" }],
    "indicator-rows": [null, { 0: "Type", 3: "Status" }],
    "entity-rows": [null, { 0: "Kind", 2: "Hostname" }],
    "ioc-list-rows": [null, { 0: "Type", 3: "Label" }],
    "cases-body": [null, { 2: "Status" }],
  };
  Object.entries(tables).forEach(([id, [button, options, render]]) => installTableGrouping(id, button && $(button), options, render));
  $("graph-tag-filter").onchange = () => renderGraph(graphPayload);
  $("graph-evidence").addEventListener("click", async event => {
    const button = event.target.closest("[data-graph-observation], [data-graph-record]");
    const caseId = state.openCase?.id;
    if (!button || !caseId) return;
    try {
      if (button.hasAttribute("data-graph-record")) {
        const params = new URLSearchParams({ record: button.dataset.graphRecord, line: button.dataset.graphRecordLine });
        const proof = await api(`/api/cases/${caseId}/tracking/source?${params}`);
        if (state.openCase?.id === caseId) openSourceRow(proof.analysis, proof.row_id, false, [], proof);
        return;
      }
      const entry = await api(`/api/cases/${caseId}/tracking/events/${button.dataset.graphObservation}`);
      if (state.openCase?.id !== caseId) return;
      showObservation({ caseId }, { event: entry, origin: entry.origin });
    } catch (error) { say(error.message, true); }
  });
});

function selectTimelineClock({ index, header }) {
  // "Use in timeline" is a one-off pivot from this grid. The Source clocks
  // panel explicitly saves a clock for subsequent case sessions and exports.
  timelineState.dates = { ...timelineState.dates, [index]: header };
  closeModals();
  rememberReviewPlace();
  if ($("tab-timeline").classList.contains("active")) loadTimeline(true);
  else showTab("timeline");
}

const IOC_GROUP_LABELS = { indicator: "IOC", source: "Analysis", column: "Column", rule: "Match rule" };
const iocGrouping = { levels: [], path: [], parents: new Map() };

function resetIocGrouping() {
  Object.assign(iocGrouping, { levels: [], path: [], parents: new Map() });
  Object.assign(iocState, { groups: null, groupSources: {} });
  $("ioc-group").classList.remove("active");
  $("ioc-group-path").hidden = true;
}

function renderIocGrouped() {
  const label = (field, value) => field === "source" ? iocState.groupSources[value] || groupPathValue(value) : groupPathValue(value);
  const trail = $("ioc-group-path");
  const back = depth => {
    iocGrouping.path = iocGrouping.path.slice(0, depth);
    iocPage((iocGrouping.parents.get(JSON.stringify(iocGrouping.path)) || 0) - iocState.offset);
  };
  renderGroupTrail(trail, iocGrouping.path, (key, depth) => label(iocGrouping.levels[depth], key), back);
  if (iocGrouping.path.length) {
    const root = document.createElement("button");
    root.type = "button";
    root.textContent = "All groups";
    root.onclick = () => back(0);
    trail.prepend(root, " › ");
  }
  const hasGroups = Array.isArray(iocState.groups);
  $("ioc-match-cols").hidden = hasGroups;
  const field = iocGrouping.levels[iocGrouping.path.length];
  $("ioc-match-head").innerHTML = hasGroups
    ? `<tr><th>${IOC_GROUP_LABELS[field]}</th><th>Matches</th></tr>`
    : '<tr><th>Source date</th><th>IOC</th><th>Analysis</th><th>Source row</th><th>Column</th><th>Observed value</th><th>Excerpt</th><th>Rule</th><th class="pinned-right">Source</th></tr>';
  if (!hasGroups) return false;
  $("ioc-rows").innerHTML = iocState.groups.map(([value, count], index) =>
    `<tr><td><button class="btn" data-ioc-group="${index}" data-group-depth="${iocGrouping.path.length}">▸ ${escapeHtml(label(field, value))}</button></td><td>${count.toLocaleString()}</td></tr>`).join("");
  $("ioc-status").textContent = `${iocState.count} group(s) of stored matches`;
  return true;
}
