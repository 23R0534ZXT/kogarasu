/* Explicitly applied column conditions and advanced expressions for this grid. */
const filterHistory = (() => {
  const panel = $("filter-history-modal"), list = $("filter-history-rows");
  const status = $("filter-history-status");
  const exportHistory = $("filter-history-export");
  const clearHistory = $("filter-history-clear");
  const writes = new Map();
  let dialog = null;

  function identity(condition) {
    return condition?.children
      ? [condition.logic || "and", condition.children.map(identity)]
      : [condition?.column, condition?.operator, String(condition?.value ?? "")];
  }

  const same = (left, right) => JSON.stringify(identity(left)) === JSON.stringify(identity(right));

  function columnsFor(condition, result = {}) {
    if (condition.children) {
      condition.children.forEach(child => columnsFor(child, result));
    } else result[condition.column] = state.columns[condition.column + 1];
    return result;
  }

  function describe(condition, columns) {
    if (condition.children) {
      const joined = condition.children.map(child => describe(child, columns))
        .join(condition.logic === "or" ? " OR " : " AND ");
      return condition.logic === "not" ? `NOT (${joined})` : `(${joined})`;
    }
    const label = EXPR_OPERATORS.find(([code]) => code === condition.operator)?.[1]
      || FILTER_OPERATORS.find(([code]) => code === condition.operator)?.[2] || condition.operator;
    const value = ["empty", "not_empty"].includes(condition.operator) ? "" : ` ${condition.value}`;
    return `${columns[condition.column] || "Column"} · ${label}${value}`;
  }

  function visible(opened) {
    return dialog === opened && panel.classList.contains("show") && opened.grid.current();
  }

  function entryState(entry) {
    const available = Object.entries(entry.columns).every(([index, name]) =>
      state.columns[Number(index) + 1] === name);
    const active = available && (entry.kind === "advanced"
      ? Boolean(state.expression && same(state.expression, entry.condition))
      : state.filters.some(filter => same(filter, entry.condition)));
    return {available, active};
  }

  function download(opened, entries, suffix) {
    if (!opened || !visible(opened) || !entries.length) return;
    const payload = {
      format: "fireblade-filters",
      version: 1,
      filters: entries.map(entry => ({
        kind: entry.kind, condition: entry.condition, columns: entry.columns, active: entryState(entry).active,
      })),
    };
    const blob = new Blob([JSON.stringify(payload, null, 2) + "\n"], {type: "application/json"});
    const link = document.createElement("a");
    const href = URL.createObjectURL(blob);
    link.href = href;
    link.download = `kogarasu-${suffix}.json`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(href), 1000);
  }

  function render(opened, entries) {
    if (!visible(opened)) return;
    opened.entries = entries;
    exportHistory.disabled = !entries.length;
    clearHistory.disabled = !entries.length || opened.deleting;
    status.textContent = entries.length ? "" : "Applied filters will appear here.";
    list.replaceChildren();
    for (const entry of entries) {
      const advanced = entry.kind === "advanced";
      const condition = entry.condition;
      const {available, active} = entryState(entry);
      const row = list.insertRow();
      row.insertCell().textContent = advanced ? "Advanced" : "Column";
      const description = row.insertCell();
      description.textContent = describe(condition, entry.columns);
      description.title = description.textContent;
      row.insertCell().textContent = !available ? "Columns changed" : active ? "Active" : "Inactive";
      const actions = document.createElement("div");
      actions.className = "filter-history-actions";
      row.insertCell().append(actions);
      const toggle = document.createElement("button");
      toggle.type = "button";
      toggle.className = "btn";
      toggle.textContent = active ? "Deactivate" : "Activate";
      toggle.disabled = !available || opened.deleting;
      toggle.onclick = () => applySaved(opened, entry, active);
      actions.append(toggle);
      if (advanced) {
        const edit = document.createElement("button");
        edit.type = "button";
        edit.className = "btn";
        edit.textContent = "Edit";
        edit.disabled = !available || opened.deleting;
        edit.onclick = () => {
          if (!visible(opened)) return;
          closeModals();
          openExpressionDialog(condition);
        };
        actions.append(edit);
      }
      const exportButton = document.createElement("button");
      exportButton.type = "button";
      exportButton.className = "btn";
      exportButton.textContent = "Export";
      exportButton.setAttribute("aria-label", "Export filter");
      exportButton.onclick = () => download(opened, [entry], "filter");
      actions.append(exportButton);
      const deleteButton = document.createElement("button");
      deleteButton.type = "button";
      deleteButton.className = "btn";
      deleteButton.textContent = "Delete";
      deleteButton.setAttribute("aria-label", "Delete filter from history");
      deleteButton.disabled = opened.deleting || !entry.id;
      deleteButton.onclick = () => remove(opened, entry.id);
      actions.append(deleteButton);
    }
  }

  async function applySaved(opened, entry, active) {
    if (!visible(opened)) return;
    const {condition} = entry;
    const before = {filters: state.filters, expression: state.expression, filterOps: state.filterOps};
    clearTimeout(filterTimer);
    if (entry.kind === "advanced") state.expression = active ? null : structuredClone(condition);
    else {
      state.filters = state.filters.filter(filter => active ? !same(filter, condition) : filter.column !== condition.column);
      state.filterOps = {...state.filterOps};
      delete state.filterOps[condition.column];
      if (!active) {
        state.filters.push(structuredClone(condition));
        if (FILTER_OPERATORS.some(([operator]) => operator === condition.operator)) {
          state.filterOps[condition.column] = condition.operator;
        }
      }
    }
    list.querySelectorAll("button").forEach(button => { button.disabled = true; });
    const applied = await loadRows(true);
    if (!opened.grid.current()) return;
    if (!applied) Object.assign(state, before);
    render(opened, opened.entries);
  }

  async function open() {
    if (!state.columns.length || !currentAnalysis()) {
      say("Open an analysis first", true);
      return;
    }
    const grid = capturedGrid();
    const key = gridSourceKey();
    const path = `${grid.path}/filter-history${recordedQuery(grid.recordedPath)}`;
    const opened = dialog = {grid, path, key, entries: [], deleting: false};
    list.replaceChildren();
    status.textContent = "Reading filter history…";
    exportHistory.disabled = true;
    clearHistory.disabled = true;
    panel.classList.add("show");
    try {
      const response = await api(path);
      if (!opened.receivedWrite) render(opened, response.filters);
    } catch (error) {
      if (visible(opened)) status.textContent = error.message;
    }
  }

  function queueWrite(key, action) {
    const previous = writes.get(key);
    const write = Promise.resolve(previous).catch(() => {}).then(action).finally(() => {
      if (writes.get(key) === write) writes.delete(key);
    });
    writes.set(key, write);
    return write;
  }

  function showHistory(key, entries) {
    if (dialog?.key !== key || !visible(dialog)) return;
    dialog.receivedWrite = true;
    render(dialog, entries);
  }

  async function remove(opened, id) {
    if (!opened || !visible(opened) || opened.deleting) return;
    if (!id && !window.confirm("Clear all saved filters for this grid? Applied filters stay active.")) return;
    opened.deleting = true;
    clearHistory.disabled = true;
    list.querySelectorAll("button").forEach(button => { button.disabled = true; });
    try {
      await queueWrite(opened.key, async () => {
        const path = id ? `${opened.path}&filter_id=${encodeURIComponent(id)}` : opened.path;
        const response = await apiDelete(path);
        opened.deleting = false;
        showHistory(opened.key, response.filters);
      });
    } catch (error) {
      opened.deleting = false;
      if (visible(opened)) {
        render(opened, opened.entries);
        status.textContent = error.message;
      }
    }
  }

  async function apply(kind, conditions) {
    if (!currentAnalysis()) return loadRows(true);
    const grid = capturedGrid(), key = gridSourceKey();
    const path = `${grid.path}/filter-history${recordedQuery(grid.recordedPath)}`;
    const entries = conditions.filter(condition => condition && !hasExactSourceCondition(condition))
      .map(condition => ({kind, condition: structuredClone(condition), columns: columnsFor(condition)}));
    const applied = loadRows(true);
    if (!entries.length) return applied;
    queueWrite(key, async () => {
      try {
        if (!await applied || !grid.current()) return;
        for (const entry of entries) {
          const response = await apiPost(path, entry);
          showHistory(key, response.filters);
        }
      } catch (error) {
        if (grid.current()) say(`Filter applied. History could not save it: ${error.message}`, true);
      }
    });
    return applied;
  }

  exportHistory.addEventListener("click", () => download(dialog, dialog?.entries || [], "filter-history"));
  clearHistory.addEventListener("click", () => remove(dialog));

  return {
    open,
    column: column => apply("column", state.filters.filter(item => item.column === column)),
    advanced: () => apply("advanced", [state.expression]),
  };
})();
