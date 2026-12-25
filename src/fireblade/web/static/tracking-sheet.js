/* Spreadsheet controls over the case's existing investigation observations. */
const investigationSheet = (() => {
  const sheet = {active: false, layout: null, selected: new Set(), focus: null, anchor: null,
    filters: new Map(), sorts: [], undo: [], redo: [], busy: false, editor: null,
    epoch: 0, status: "Ready", error: false, draft: null, draftLayout: null, valueEdit: null, dragged: null};
  const choices = {level: ["low", "medium", "high", "critical"], confidence: ["low", "medium", "high", "confirmed"],
    verdict: ["open", "confirmed", "false_positive"], kind: ["observation", "connection", "file_creation", "process", "authentication"],
    direction: ["inbound", "outbound", "unknown"]};
  const defaults = {level: "medium", confidence: "medium", verdict: "open", kind: "observation", direction: "unknown"};
  const compare = new Intl.Collator(undefined, {numeric: true, sensitivity: "base"});
  let filterTimer;
  const keyOf = (id, field) => `${id}:${field}`;
  const grid = () => $("tracking-sheet-grid");
  const equal = (a, b) => JSON.stringify(a) === JSON.stringify(b);
  const columns = () => (sheet.layout?.columns || []).filter(column => !column.hidden)
    .map((column, index) => ({...column, index})).sort((a, b) => Number(b.frozen) - Number(a.frozen) || a.index - b.index);
  const raw = (event, field) => field.startsWith("custom_") ? event.sheet_values?.[field] || ""
    : event[field] ?? (field === "tags" ? [] : field === "time" ? null : "");
  const text = (event, field) => field === "source" ? observationSource(event.origin)
    : field === "time" ? caseTime(event.time) || "" : field === "tags" ? observationTagText(event.tags || []) : String(raw(event, field));
  function rows() {
    const utc = new Map();
    function instant(event) {
      if (!utc.has(event.id)) utc.set(event.id, caseTime(event.time, "UTC").replace(/Z$/, ""));
      return utc.get(event.id);
    }
    return [...displayedEvents.values()].filter(event => [...sheet.filters].every(([field, term]) =>
      text(event, field).toLocaleLowerCase().includes(term.toLocaleLowerCase())))
      .sort((a, b) => {
        for (const sort of sheet.sorts) {
          const result = sort.field === "time"
            ? Number(instant(a) > instant(b)) - Number(instant(a) < instant(b))
            : compare.compare(text(a, sort.field), text(b, sort.field));
          if (result) return result * sort.direction;
        }
        return 0;
      });
  }
  function letters(index) {
    let result = "";
    for (let value = index + 1; value; value = Math.floor((value - 1) / 26)) result = String.fromCharCode(65 + (value - 1) % 26) + result;
    return result;
  }
  function status(message, error = false) {
    sheet.status = message; sheet.error = error;
    const node = $("tracking-sheet-status");
    node.textContent = message; node.classList.toggle("error", error);
  }
  function controls() {
    $("tracking-sheet-undo").disabled = sheet.busy || !sheet.undo.length;
    $("tracking-sheet-redo").disabled = sheet.busy || !sheet.redo.length;
    for (const action of ["cut", "paste", "clear", "fill", "add-column", "columns", "refresh"])
      $(`tracking-sheet-${action}`).disabled = sheet.busy;
    grid().setAttribute("aria-busy", String(sheet.busy));
  }
  function reset() {
    clearTimeout(filterTimer);
    sheet.epoch++; sheet.layout = null; sheet.selected.clear(); sheet.focus = sheet.anchor = null;
    sheet.filters.clear(); sheet.sorts = []; sheet.undo = []; sheet.redo = [];
    sheet.busy = false; sheet.editor = null; sheet.draft = null; sheet.draftLayout = null; sheet.valueEdit = null;
    sheet.dragged = null;
    $("tracking-sheet-value").value = "";
    $("tracking-sheet-value").disabled = true;
    $("tracking-sheet-address").textContent = "—";
    $("tracking-sheet-selection").textContent = "0 cell(s) selected";
    grid().querySelector("tbody").replaceChildren();
    grid().querySelector("thead").replaceChildren();
    $("tracking-sheet-columns-modal").classList.remove("show");
    status("Ready"); controls();
  }
  function paint() {
    const visible = columns(), ordered = rows();
    const validRows = new Set(ordered.map(event => event.id)), validFields = new Set(visible.map(column => column.key));
    for (const key of sheet.selected) {
      const [id, field] = key.split(":");
      if (!validRows.has(id) || !validFields.has(field)) sheet.selected.delete(key);
    }
    if (sheet.focus && (!validRows.has(sheet.focus.id) || !validFields.has(sheet.focus.field))) sheet.focus = null;
    grid().querySelectorAll("[data-sheet-event][data-sheet-field]").forEach(cell => {
      const selected = sheet.selected.has(keyOf(cell.dataset.sheetEvent, cell.dataset.sheetField));
      cell.classList.toggle("sheet-selected", selected);
      cell.classList.toggle("sheet-focus", sheet.focus?.id === cell.dataset.sheetEvent && sheet.focus.field === cell.dataset.sheetField);
      cell.setAttribute("aria-selected", String(selected));
    });
    const row = sheet.focus && displayedEvents.get(sheet.focus.id), column = sheet.focus && visible.findIndex(item => item.key === sheet.focus.field);
    $("tracking-sheet-address").textContent = row && column >= 0 ? `${letters(column)}${ordered.findIndex(item => item.id === row.id) + 1}` : "—";
    $("tracking-sheet-value").disabled = !row || sheet.focus.field === "source" || sheet.busy;
    if (document.activeElement !== $("tracking-sheet-value")) {
      $("tracking-sheet-value").value = row ? text(row, sheet.focus.field) : "";
      sheet.valueEdit = null;
    }
    $("tracking-sheet-selection").textContent = `${sheet.selected.size.toLocaleString()} cell(s) selected`;
    controls();
  }
  function render(layout) {
    if (layout) sheet.layout = layout;
    if (!sheet.active || !sheet.layout || sheet.editor) return;
    const activeFilter = document.activeElement?.dataset.sheetFilter;
    const filterPosition = activeFilter ? document.activeElement.selectionStart : null;
    const visible = columns(), ordered = rows(), total = ordered.length;
    trackingOffset = Math.min(trackingOffset, Math.floor(Math.max(0, total - 1) / trackingPageSize) * trackingPageSize);
    const page = ordered.slice(trackingOffset, trackingOffset + trackingPageSize);
    const table = grid(), scroll = table.parentElement;
    const left = scroll.scrollLeft, top = scroll.scrollTop;
    let fixed = 44;
    const positions = new Map(visible.filter(column => column.frozen).map(column => {
      const position = fixed; fixed += column.width; return [column.key, position];
    }));
    const frozen = column => column.frozen ? ` class="sheet-frozen" style="left:${positions.get(column.key)}px"` : "";
    table.style.width = `${44 + visible.reduce((width, column) => width + column.width, 0)}px`;
    table.querySelector("colgroup").innerHTML = '<col style="width:44px">' + visible.map(column => `<col style="width:${column.width}px">`).join("");
    table.querySelector("thead").innerHTML = `<tr><th class="sheet-row-head"><button class="sheet-row-select" data-sheet-all aria-label="Select all spreadsheet cells">▦</button></th>`
      + visible.map((column, index) => {
        const sort = sheet.sorts.find(item => item.field === column.key);
        return `<th data-sheet-col="${column.key}" draggable="true"${frozen(column)} aria-sort="${sort ? sort.direction > 0 ? "ascending" : "descending" : "none"}">
          <div class="sheet-col-head"><button class="sheet-col-letter" data-sheet-select-column="${column.key}" aria-label="Select column ${letters(index)}">${letters(index)}</button>
          <button class="sheet-col-sort" data-sheet-sort="${column.key}" aria-label="Sort ${escapeHtml(column.label)}" title="Click to sort; Shift-click adds a sort">${escapeHtml(column.label)}${sort ? sort.direction > 0 ? " ↑" : " ↓" : ""}${column.frozen ? " ▌" : ""}</button>
          <span class="sheet-column-resize" data-sheet-resize="${column.key}" role="separator" aria-label="Resize ${escapeHtml(column.label)}" aria-orientation="vertical"></span></div></th>`;
      }).join("") + `</tr><tr class="sheet-filters"><th class="sheet-row-head">Filter</th>`
      + visible.map(column => `<th${frozen(column)}><input type="search" data-sheet-filter="${column.key}" aria-label="Filter ${escapeHtml(column.label)}" value="${escapeHtml(sheet.filters.get(column.key) || "")}"></th>`).join("") + "</tr>";
    table.querySelector("tbody").innerHTML = page.length ? page.map((event, index) =>
      `<tr data-event="${event.id}"><th class="sheet-row-head"><button class="sheet-row-select" data-sheet-select-row="${event.id}" aria-label="Select observation row ${trackingOffset + index + 1}">${trackingOffset + index + 1}</button></th>`
      + visible.map(column => {
        const content = column.key === "source" ? trackingSourceLink(state.openCase.id, event.origin, text(event, "source")) : escapeHtml(text(event, column.key));
        return `<td role="gridcell" data-sheet-event="${event.id}" data-sheet-field="${column.key}" aria-readonly="${column.key === "source"}"${frozen(column)}>${content}</td>`;
      }).join("") + "</tr>"
    ).join("") : `<tr><td colspan="${visible.length + 1}">No observations match the filters.</td></tr>`;
    table.classList.toggle("sheet-wrap", $("tracking-sheet-wrap").checked);
    $("tracking-prev").disabled = trackingOffset === 0;
    $("tracking-next").disabled = trackingOffset + page.length >= total;
    $("tracking-count").textContent = total ? `${trackingOffset + 1}–${trackingOffset + page.length} of ${total} observations` : "0 observations";
    scroll.scrollLeft = left; scroll.scrollTop = top;
    if (activeFilter) {
      const input = table.querySelector(`[data-sheet-filter="${activeFilter}"]`);
      input?.focus({preventScroll: true});
      if (input && filterPosition !== null) input.setSelectionRange(filterPosition, filterPosition);
    }
    paint();
  }
  function select(id, field, event = {}) {
    const ordered = rows(), visible = columns();
    if (event.shiftKey && sheet.anchor) {
      const start = ordered.findIndex(row => row.id === sheet.anchor.id), end = ordered.findIndex(row => row.id === id);
      const left = visible.findIndex(column => column.key === sheet.anchor.field), right = visible.findIndex(column => column.key === field);
      if ([start, end, left, right].every(value => value >= 0)) {
        if (!event.ctrlKey && !event.metaKey) sheet.selected.clear();
        for (const row of ordered.slice(Math.min(start, end), Math.max(start, end) + 1))
          for (const column of visible.slice(Math.min(left, right), Math.max(left, right) + 1)) sheet.selected.add(keyOf(row.id, column.key));
      }
    } else {
      const key = keyOf(id, field);
      if (event.ctrlKey || event.metaKey) { if (sheet.selected.has(key)) sheet.selected.delete(key); else sheet.selected.add(key); }
      else sheet.selected = new Set([key]);
      sheet.anchor = {id, field};
    }
    sheet.focus = {id, field}; paint(); grid().focus({preventScroll: true});
  }
  function selectRowsOrColumns(kind, value, event) {
    const ordered = rows(), visible = columns();
    let selectedRows = ordered, selectedColumns = visible;
    if (kind === "row") {
      const current = ordered.findIndex(row => row.id === value);
      const start = event.shiftKey && sheet.anchor ? ordered.findIndex(row => row.id === sheet.anchor.id) : current;
      selectedRows = ordered.slice(Math.min(Math.max(0, start), current), Math.max(start, current) + 1);
    } else if (kind === "column") selectedColumns = visible.filter(column => column.key === value);
    if (!event.ctrlKey && !event.metaKey) sheet.selected.clear();
    for (const row of selectedRows) for (const column of selectedColumns) sheet.selected.add(keyOf(row.id, column.key));
    if (selectedRows.length && selectedColumns.length) sheet.focus = {id: selectedRows[0].id, field: selectedColumns[0].key};
    if (!event.shiftKey) sheet.anchor = sheet.focus && {...sheet.focus};
    paint(); grid().focus({preventScroll: true});
  }
  function normalize(field, value) {
    if (field === "tags") return observationTags(value);
    if (choices[field]) {
      const normalized = value.trim().toLowerCase().replaceAll(" ", "_");
      return field === "level" ? ({h: "high", m: "medium", l: "low"}[normalized] || normalized)
        : field === "verdict" && normalized === "fp" ? "false_positive" : normalized;
    }
    return value;
  }
  function changes(assignments, baseline) {
    const result = [];
    for (const {id, field, value} of assignments) {
      if (!displayedEvents.has(id)) throw new Error("This observation is no longer in the investigation log. Keep the draft and refresh.");
      const event = baseline?.get(id) || displayedEvents.get(id);
      if (field === "source") continue;
      if (value === text(event, field)) continue;
      const next = normalize(field, value), expected = raw(event, field);
      if (!equal(next, expected)) result.push({id, field, value: next, expected});
    }
    if (result.length > 10000) throw new Error("Edit up to 10,000 cells at a time.");
    return result;
  }
  async function save(transaction, mode = "normal") {
    if (sheet.busy || !state.openCase) return false;
    if (!transaction.columns && !transaction.cells?.length) { status("No changes"); return true; }
    const id = state.openCase.id, epoch = sheet.epoch;
    sheet.busy = true; status("Saving…"); controls();
    try {
      if (transaction.columns && !Object.hasOwn(transaction, "expected_removed")) {
        const kept = new Set(transaction.columns.map(column => column.key));
        transaction.expected_removed = Object.fromEntries(sheet.layout.columns.filter(column => !kept.has(column.key))
          .map(column => [column.key, sheet.layout.column_revisions[column.key]]));
      }
      const result = await apiPatch(`/api/cases/${id}/tracking/sheet`, {expected_layout: sheet.layout.revision, ...transaction});
      if (state.openCase?.id !== id || sheet.epoch !== epoch) return false;
      sheet.layout = result.sheet;
      for (const event of result.events) displayedEvents.set(event.id, event);
      const inverse = {...result.inverse, expectedColumns: JSON.parse(JSON.stringify(result.sheet.columns))};
      const changed = Boolean(result.inverse.columns || result.inverse.cells.length || result.inverse.restore);
      if (mode === "undo") { sheet.undo.pop(); if (changed) sheet.redo.push(inverse); }
      else if (mode === "redo") { sheet.redo.pop(); if (changed) sheet.undo.push(inverse); }
      else if (changed) { sheet.undo.push(inverse); sheet.redo = []; if (sheet.undo.length > 100) sheet.undo.shift(); }
      annotationRevision++;
      await refreshTracking();
      if (state.openCase?.id !== id || sheet.epoch !== epoch) return false;
      status("Saved");
      return true;
    } catch (error) {
      if (state.openCase?.id === id && sheet.epoch === epoch) { status(error.message, true); say(error.message, true); }
      return false;
    } finally {
      if (sheet.epoch === epoch) { sheet.busy = false; controls(); paint(); }
    }
  }
  function move(horizontal, vertical, extend = false) {
    const ordered = rows(), visible = columns();
    if (!ordered.length || !visible.length) return;
    let row = Math.max(0, ordered.findIndex(item => item.id === sheet.focus?.id));
    let column = Math.max(0, visible.findIndex(item => item.key === sheet.focus?.field));
    row = Math.max(0, Math.min(ordered.length - 1, row + vertical));
    column = Math.max(0, Math.min(visible.length - 1, column + horizontal));
    const offset = Math.floor(row / trackingPageSize) * trackingPageSize;
    if (offset !== trackingOffset) { trackingOffset = offset; renderTrackingPage(); }
    select(ordered[row].id, visible[column].key, {shiftKey: extend});
    grid().querySelector(`[data-sheet-event="${ordered[row].id}"][data-sheet-field="${visible[column].key}"]`)?.scrollIntoView({block: "nearest", inline: "nearest"});
  }
  function tab(direction) {
    const ordered = rows(), visible = columns();
    if (!ordered.length || !visible.length) return;
    const currentRow = Math.max(0, ordered.findIndex(item => item.id === sheet.focus?.id));
    const currentColumn = Math.max(0, visible.findIndex(item => item.key === sheet.focus?.field));
    let row = currentRow, column = currentColumn + direction;
    if (column < 0 && row > 0) { row--; column = visible.length - 1; }
    else if (column >= visible.length && row < ordered.length - 1) { row++; column = 0; }
    column = Math.max(0, Math.min(visible.length - 1, column));
    move(column - currentColumn, row - currentRow);
  }
  function closeEditor() {
    const editor = sheet.editor;
    if (!editor) return;
    sheet.editor = null; editor.cell.classList.remove("sheet-editing");
    const event = displayedEvents.get(editor.id);
    editor.cell.textContent = event ? text(event, editor.field) : "";
  }
  function edit(initial) {
    if (sheet.busy || sheet.editor || !sheet.focus) return;
    const {id, field} = sheet.focus;
    if (field === "source") { status("Source references are read-only."); return; }
    const cell = grid().querySelector(`[data-sheet-event="${id}"][data-sheet-field="${field}"]`);
    if (!cell) return;
    const input = document.createElement(choices[field] ? "select" : "textarea");
    input.id = "tracking-sheet-editor";
    input.setAttribute("aria-label", `Edit ${sheet.layout.columns.find(column => column.key === field).label}`);
    if (choices[field]) input.replaceChildren(...choices[field].map(value => new Option(value.replaceAll("_", " "), value)));
    else { input.rows = 2; input.maxLength = field === "comment" ? 2000 : field === "machine" ? 200 : 4000; }
    input.value = initial === undefined ? text(displayedEvents.get(id), field) : initial;
    cell.replaceChildren(input); cell.classList.add("sheet-editing");
    const editor = sheet.editor = {id, field, cell, input, pending: null, epoch: sheet.epoch,
      baseline: new Map([[id, structuredClone(displayedEvents.get(id))]]), layoutRevision: sheet.layout.revision};
    input.addEventListener("keydown", event => {
      event.stopPropagation();
      if (event.key === "Escape") { event.preventDefault(); closeEditor(); render(); grid().focus(); }
      else if (event.key === "Tab" || event.key === "Enter" && !event.shiftKey) {
        event.preventDefault(); commitEditor(event.key === "Tab" ? ["tab", event.shiftKey ? -1 : 1] : [0, 1]);
      }
    });
    input.addEventListener("blur", () => { if (sheet.editor === editor && !editor.pending) commitEditor(); });
    input.focus(); if (!choices[field] && initial === undefined) input.select();
  }
  function commitEditor(direction) {
    const editor = sheet.editor;
    if (!editor) return Promise.resolve(true);
    if (editor.pending) return editor.pending;
    let cells;
    try { cells = changes([{id: editor.id, field: editor.field, value: editor.input.value}], editor.baseline); }
    catch (error) { status(error.message, true); return Promise.resolve(false); }
    editor.input.disabled = true;
    editor.pending = save({cells, expected_layout: editor.layoutRevision}).then(saved => {
      if (sheet.editor !== editor || editor.epoch !== sheet.epoch) return saved;
      editor.pending = null;
      if (saved) {
        closeEditor(); render();
        if (direction?.[0] === "tab") tab(direction[1]);
        else if (direction) move(...direction); else grid().focus({preventScroll: true});
      } else { editor.input.disabled = false; editor.input.focus(); }
      return saved;
    });
    return editor.pending;
  }
  async function history(mode) {
    if (!await commitEditor() || sheet.busy) return;
    const entry = (mode === "undo" ? sheet.undo : sheet.redo).at(-1);
    if (!entry) return;
    const {expectedColumns, ...transaction} = entry;
    if (!equal(expectedColumns, sheet.layout.columns)) { status("The columns changed since this action. Restore their layout before undoing it.", true); return; }
    transaction.expected_layout = sheet.layout.revision;
    if (await save(transaction, mode)) { render(); grid().focus({preventScroll: true}); }
  }
  function parseTsv(input) {
    const rows = [], row = []; let value = "", quoted = false, explicitCell = false;
    const text = input.replace(/^\uFEFF/, "");
    for (let index = 0; index < text.length; index++) {
      const character = text[index];
      if (quoted) {
        if (character === '"' && text[index + 1] === '"') { value += '"'; index++; }
        else if (character === '"') quoted = false;
        else value += character;
      } else if (character === '"' && !value) { quoted = true; explicitCell = true; }
      else if (character === "\t") { row.push(value); value = ""; }
      else if (character === "\n" || character === "\r") {
        if (character === "\r" && text[index + 1] === "\n") index++;
        row.push(value); rows.push([...row]); row.length = 0; value = ""; explicitCell = false;
      } else value += character;
    }
    if (quoted) throw new Error("The pasted text has an unclosed quoted cell.");
    if (value || row.length || explicitCell || !rows.length) { row.push(value); rows.push(row); }
    return rows;
  }
  function selectedMatrix() {
    const ordered = rows(), visible = columns();
    const rowIndices = [], columnIndices = [];
    ordered.forEach((row, index) => { if (visible.some(column => sheet.selected.has(keyOf(row.id, column.key)))) rowIndices.push(index); });
    visible.forEach((column, index) => { if (ordered.some(row => sheet.selected.has(keyOf(row.id, column.key)))) columnIndices.push(index); });
    if (!rowIndices.length || !columnIndices.length) throw new Error("Select spreadsheet cells first.");
    const selectedRows = ordered.slice(rowIndices[0], rowIndices.at(-1) + 1);
    const selectedColumns = visible.slice(columnIndices[0], columnIndices.at(-1) + 1);
    return {selectedRows, selectedColumns};
  }
  function copiedText() {
    const {selectedRows, selectedColumns} = selectedMatrix();
    const quote = value => /[\t\r\n"]/.test(value) ? '"' + value.replaceAll('"', '""') + '"' : value;
    return selectedRows.map(row => selectedColumns.map(column =>
      quote(sheet.selected.has(keyOf(row.id, column.key)) ? text(row, column.key) : "")).join("\t")).join("\n");
  }
  function clearedCells() {
    return changes([...sheet.selected].map(key => {
      const [id, field] = key.split(":");
      return {id, field, value: defaults[field] || ""};
    }));
  }
  async function writeClipboard(cut = false) {
    if (!await commitEditor() || cut && sheet.busy) return;
    try {
      const epoch = sheet.epoch, cells = cut ? clearedCells() : null;
      await navigator.clipboard.writeText(copiedText());
      if (sheet.epoch !== epoch) return;
      if (cut) { if (await save({cells})) { render(); grid().focus({preventScroll: true}); } }
      else status("Selected cells copied");
    } catch (error) { status(error.message, true); }
  }
  async function paste(input) {
    if (sheet.busy || !sheet.focus || !await commitEditor()) return;
    try {
      const matrix = parseTsv(input), ordered = rows(), visible = columns();
      const row = ordered.findIndex(event => event.id === sheet.focus.id), column = visible.findIndex(item => item.key === sheet.focus.field);
      if (row < 0 || column < 0) return;
      if (matrix.length + row > ordered.length || matrix.some(values => values.length + column > visible.length))
        throw new Error("The pasted range exceeds the existing observations or visible columns.");
      const assignments = [];
      if (matrix.length === 1 && matrix[0].length === 1 && sheet.selected.size > 1) {
        for (const key of sheet.selected) { const [id, field] = key.split(":"); if (field !== "source") assignments.push({id, field, value: matrix[0][0]}); }
      } else matrix.forEach((values, offset) => values.forEach((value, position) => {
        const event = ordered[row + offset], field = visible[column + position].key;
        if (field === "source") { if (value !== text(event, field)) throw new Error("Source references are read-only. Paste into editable columns."); }
        else assignments.push({id: event.id, field, value});
      }));
      const cells = changes(assignments);
      if (await save({cells})) {
        sheet.selected = new Set(assignments.map(item => keyOf(item.id, item.field)));
        render(); grid().focus({preventScroll: true});
      }
    } catch (error) { status(error.message, true); }
  }
  async function clear() {
    if (!await commitEditor() || sheet.busy) return;
    try { if (await save({cells: clearedCells()})) { render(); grid().focus({preventScroll: true}); } }
    catch (error) { status(error.message, true); }
  }
  async function fill() {
    if (!await commitEditor() || sheet.busy) return;
    try {
      const {selectedRows, selectedColumns} = selectedMatrix();
      if (selectedRows.length < 2) throw new Error("Select at least two rows to fill down.");
      const assignments = [];
      for (const column of selectedColumns) for (const row of selectedRows.slice(1))
        if (sheet.selected.has(keyOf(row.id, column.key))) assignments.push({id: row.id, field: column.key, value: text(selectedRows[0], column.key)});
      if (await save({cells: changes(assignments)})) { render(); grid().focus({preventScroll: true}); }
    } catch (error) { status(error.message, true); }
  }
  async function addColumn() {
    if (!await commitEditor() || sheet.busy) return;
    const caseId = state.openCase?.id;
    const label = await ask({title: "Add investigation column", label: "Column name", placeholder: "Analyst decision"});
    if (!label?.trim() || state.openCase?.id !== caseId) return;
    const columns = sheet.layout.columns.map(column => ({...column}));
    columns.push({key: "custom_" + crypto.randomUUID().replaceAll("-", ""), label: label.trim(), width: 220, hidden: false, frozen: false});
    if (await save({columns})) render();
  }
  function readDraft() {
    for (const node of $("tracking-sheet-column-list").children) {
      const column = sheet.draft.find(item => item.key === node.dataset.column);
      column.label = node.querySelector('[data-property="label"]').value;
      column.width = Number(node.querySelector('[data-property="width"]').value);
      column.hidden = !node.querySelector('[data-property="visible"]').checked;
      column.frozen = node.querySelector('[data-property="frozen"]').checked;
    }
  }
  function renderColumns() {
    $("tracking-sheet-column-list").innerHTML = sheet.draft.map((column, index) => `<div class="sheet-column-setting" data-column="${column.key}">
      <button class="btn" data-column-move="-1" aria-label="Move ${escapeHtml(column.label)} earlier" ${index ? "" : "disabled"}>↑</button>
      <button class="btn" data-column-move="1" aria-label="Move ${escapeHtml(column.label)} later" ${index === sheet.draft.length - 1 ? "disabled" : ""}>↓</button>
      <input type="text" data-property="label" value="${escapeHtml(column.label)}" maxlength="80" aria-label="Name of ${escapeHtml(column.label)}">
      <label>Width <input type="number" data-property="width" min="60" max="1200" value="${column.width}" aria-label="Width of ${escapeHtml(column.label)}"></label>
      <label><input type="checkbox" data-property="visible" aria-label="Show ${escapeHtml(column.label)}" ${column.hidden ? "" : "checked"}> Show</label>
      <label><input type="checkbox" data-property="frozen" aria-label="Freeze ${escapeHtml(column.label)}" ${column.frozen ? "checked" : ""}> Freeze</label>
      ${column.key.startsWith("custom_") ? `<button class="btn" data-column-remove aria-label="Remove ${escapeHtml(column.label)}">Remove</button>` : ""}</div>`).join("");
  }
  async function openColumns() {
    if (!await commitEditor() || sheet.busy || !sheet.layout) return;
    sheet.draft = sheet.layout.columns.map(column => ({...column}));
    sheet.draftLayout = structuredClone(sheet.layout);
    $("tracking-sheet-column-error").textContent = "";
    renderColumns(); $("tracking-sheet-columns-modal").classList.add("show");
  }
  async function details() {
    if (!sheet.focus || !await commitEditor()) return;
    const id = state.openCase.id, epoch = sheet.epoch;
    try {
      const event = await api(`/api/cases/${id}/tracking/events/${sheet.focus.id}`);
      if (state.openCase?.id === id && sheet.epoch === epoch) showObservation({caseId: id}, {event, origin: event.origin});
    } catch (error) { status(error.message, true); }
  }
  function setView(active) {
    sheet.active = active;
    $("tracking-sheet").hidden = !active; $("tracking-log-table").hidden = active;
    $("tracking-log-view").setAttribute("aria-pressed", String(!active));
    $("tracking-sheet-view").setAttribute("aria-pressed", String(active));
    storeReviewSetting("fireblade.trackingSheet", active);
    renderTrackingPage();
  }
  document.addEventListener("DOMContentLoaded", () => {
    $("tracking-log-view").onclick = async () => { if (await commitEditor()) setView(false); };
    $("tracking-sheet-view").onclick = () => setView(true);
    setView(reviewSetting("fireblade.trackingSheet", false));
    $("tracking-sheet-undo").onclick = () => history("undo");
    $("tracking-sheet-redo").onclick = () => history("redo");
    $("tracking-sheet-clear").onclick = clear;
    $("tracking-sheet-fill").onclick = fill;
    $("tracking-sheet-add-column").onclick = addColumn;
    $("tracking-sheet-columns").onclick = openColumns;
    $("tracking-sheet-details").onclick = details;
    $("tracking-sheet-refresh").onclick = async () => { if (await commitEditor()) await refreshTracking(); };
    $("tracking-sheet-wrap").onchange = () => render();
    $("tracking-sheet-copy").onclick = () => writeClipboard();
    $("tracking-sheet-cut").onclick = () => writeClipboard(true);
    $("tracking-sheet-paste").onclick = async () => {
      try { await paste(await navigator.clipboard.readText()); } catch (error) { status(error.message, true); }
    };
    $("tracking-sheet-export").onclick = () => downloadCsv("investigation-sheet.csv", [columns().map(column => column.label), ...rows().map(event => columns().map(column => text(event, column.key)))]);
    $("tracking-sheet-value").addEventListener("focus", () => {
      if (sheet.focus && displayedEvents.has(sheet.focus.id)) sheet.valueEdit = {
        baseline: new Map([[sheet.focus.id, structuredClone(displayedEvents.get(sheet.focus.id))]]),
        layoutRevision: sheet.layout.revision};
    });
    $("tracking-sheet-value").addEventListener("keydown", async event => {
      if (event.key === "Escape") { event.preventDefault(); event.target.value = sheet.focus ? text(displayedEvents.get(sheet.focus.id), sheet.focus.field) : ""; grid().focus(); }
      if (event.key === "Enter" && !event.shiftKey && sheet.focus) {
        event.preventDefault(); event.stopPropagation();
        const focus = {...sheet.focus};
        try { if (await save({cells: changes([{...focus, value: event.target.value}], sheet.valueEdit?.baseline),
          expected_layout: sheet.valueEdit ? sheet.valueEdit.layoutRevision : sheet.layout.revision})) { render(); grid().focus(); } }
        catch (error) { status(error.message, true); }
      }
    });
    $("tracking-sheet-column-list").onclick = event => {
      const move = event.target.closest("[data-column-move]"), remove = event.target.closest("[data-column-remove]");
      if (!move && !remove) return;
      readDraft();
      const key = event.target.closest("[data-column]").dataset.column, index = sheet.draft.findIndex(column => column.key === key);
      if (remove) {
        if (!window.confirm(`Remove ${sheet.draft[index].label} and its custom values?`)) return;
        sheet.draft.splice(index, 1);
      } else { const destination = index + Number(move.dataset.columnMove); [sheet.draft[index], sheet.draft[destination]] = [sheet.draft[destination], sheet.draft[index]]; }
      renderColumns();
    };
    $("tracking-sheet-apply-columns").onclick = async () => {
      readDraft();
      const kept = new Set(sheet.draft.map(column => column.key));
      const expected_removed = Object.fromEntries(sheet.draftLayout.columns.filter(column => !kept.has(column.key))
        .map(column => [column.key, sheet.draftLayout.column_revisions[column.key]]));
      if (await save({columns: sheet.draft, expected_layout: sheet.draftLayout.revision, expected_removed})) { $("tracking-sheet-columns-modal").classList.remove("show"); render(); }
      else $("tracking-sheet-column-error").textContent = sheet.status;
    };
    grid().addEventListener("click", async event => {
      if (event.target.closest("#tracking-sheet-editor, a")) return;
      if (!await commitEditor()) return;
      const sort = event.target.closest("[data-sheet-sort]");
      if (sort) {
        const field = sort.dataset.sheetSort, previous = sheet.sorts.find(item => item.field === field);
        const next = {field, direction: previous?.direction === 1 ? -1 : 1};
        sheet.sorts = event.shiftKey ? [...sheet.sorts.filter(item => item.field !== field), next] : [next];
        trackingOffset = 0; render(); return;
      }
      const row = event.target.closest("[data-sheet-select-row]"), column = event.target.closest("[data-sheet-select-column]");
      if (row) { selectRowsOrColumns("row", row.dataset.sheetSelectRow, event); return; }
      if (column) { selectRowsOrColumns("column", column.dataset.sheetSelectColumn, event); return; }
      if (event.target.closest("[data-sheet-all]")) { selectRowsOrColumns("all", null, event); return; }
      const cell = event.target.closest("[data-sheet-event][data-sheet-field]");
      if (cell) select(cell.dataset.sheetEvent, cell.dataset.sheetField, event);
    });
    grid().addEventListener("dblclick", event => {
      const cell = event.target.closest("[data-sheet-event][data-sheet-field]");
      if (cell && !event.target.closest("a")) { event.preventDefault(); select(cell.dataset.sheetEvent, cell.dataset.sheetField); edit(); }
    });
    grid().addEventListener("input", event => {
      const field = event.target.dataset.sheetFilter;
      if (!field) return;
      if (event.target.value) sheet.filters.set(field, event.target.value); else sheet.filters.delete(field);
      trackingOffset = 0; clearTimeout(filterTimer); filterTimer = setTimeout(render, 160);
    });
    grid().addEventListener("copy", event => {
      if (sheet.editor || event.target.matches("input,textarea,select")) return;
      try { event.clipboardData.setData("text/plain", copiedText()); event.preventDefault(); event.stopPropagation(); }
      catch (error) { status(error.message, true); }
    });
    grid().addEventListener("paste", event => {
      if (sheet.editor || event.target.matches("input,textarea,select")) return;
      event.preventDefault(); event.stopPropagation(); paste(event.clipboardData.getData("text/plain"));
    });
    grid().addEventListener("cut", event => {
      if (sheet.editor || event.target.matches("input,textarea,select")) return;
      event.preventDefault(); event.stopPropagation();
      if (sheet.busy) return;
      try {
        const cells = clearedCells();
        event.clipboardData.setData("text/plain", copiedText());
        save({cells}).then(saved => { if (saved) { render(); grid().focus({preventScroll: true}); } });
      } catch (error) { status(error.message, true); }
    });
    grid().addEventListener("keydown", event => {
      if (event.target.matches("input,textarea,select")) return;
      const command = event.ctrlKey || event.metaKey, key = event.key.toLowerCase();
      if (command && ["c", "v", "x"].includes(key)) { event.stopPropagation(); return; }
      if (command && ["z", "y", "d", "a"].includes(key)) {
        event.preventDefault(); event.stopPropagation();
        if (key === "z" || key === "y") history(key === "y" || event.shiftKey ? "redo" : "undo");
        else if (key === "d") fill(); else selectRowsOrColumns("all", null, {});
      } else if (["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Tab", "Enter"].includes(event.key)) {
        event.preventDefault(); event.stopPropagation();
        if (event.key === "Tab") { tab(event.shiftKey ? -1 : 1); return; }
        const directions = {ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1], Tab: [event.shiftKey ? -1 : 1, 0], Enter: [0, event.shiftKey ? -1 : 1]};
        move(...directions[event.key], event.shiftKey && event.key.startsWith("Arrow"));
      } else if (["Delete", "Backspace"].includes(event.key)) { event.preventDefault(); event.stopPropagation(); clear(); }
      else if (event.key === "F2") { event.preventDefault(); event.stopPropagation(); edit(); }
      else if (!command && !event.altKey && event.key.length === 1) { event.preventDefault(); event.stopPropagation(); edit(event.key); }
    });
    grid().addEventListener("dragstart", event => {
      const header = event.target.closest("[data-sheet-col]");
      if (!header || sheet.busy) { event.preventDefault(); return; }
      sheet.dragged = header.dataset.sheetCol; event.dataTransfer.setData("text/plain", sheet.dragged);
    });
    grid().addEventListener("dragover", event => { if (sheet.dragged && event.target.closest("[data-sheet-col]")) event.preventDefault(); });
    grid().addEventListener("drop", async event => {
      event.preventDefault();
      const target = event.target.closest("[data-sheet-col]")?.dataset.sheetCol, from = sheet.dragged;
      sheet.dragged = null;
      if (!target || !from || target === from || sheet.busy) return;
      const columns = sheet.layout.columns.filter(column => column.key !== from).map(column => ({...column}));
      columns.splice(columns.findIndex(column => column.key === target), 0, {...sheet.layout.columns.find(column => column.key === from)});
      if (await save({columns})) render();
    });
    grid().addEventListener("dragend", () => { sheet.dragged = null; });
    grid().addEventListener("pointerdown", event => {
      const handle = event.target.closest("[data-sheet-resize]");
      if (!handle || sheet.busy || sheet.editor) return;
      event.preventDefault(); event.stopPropagation();
      const field = handle.dataset.sheetResize, column = sheet.layout.columns.find(column => column.key === field), start = event.clientX, epoch = sheet.epoch;
      handle.setPointerCapture(event.pointerId);
      let width = column.width;
      const move = next => {
        if (epoch !== sheet.epoch) return;
        width = Math.max(60, Math.min(1200, Math.round(column.width + next.clientX - start)));
        const index = columns().findIndex(item => item.key === field);
        grid().querySelectorAll("col")[index + 1].style.width = `${width}px`;
      };
      const finish = async () => {
        handle.removeEventListener("pointermove", move); handle.removeEventListener("pointerup", finish); handle.removeEventListener("pointercancel", cancel);
        if (epoch === sheet.epoch && width !== column.width) await save({columns: sheet.layout.columns.map(item => item.key === field ? {...item, width} : {...item})});
        render();
      };
      const cancel = () => { handle.removeEventListener("pointermove", move); handle.removeEventListener("pointerup", finish); handle.removeEventListener("pointercancel", cancel); render(); };
      handle.addEventListener("pointermove", move); handle.addEventListener("pointerup", finish); handle.addEventListener("pointercancel", cancel);
    });
  });
  return {reset, render};
})();

function resetTrackingSheet() { investigationSheet.reset(); }
function renderTrackingSheet(layout) { investigationSheet.render(layout); }
