/* Scope typed indicators to the acquired image or to one verified memory cell. */
const memoryIndicators = (() => {
  const dialog = $("memory-indicator-modal"), value = $("memory-indicator-value");
  const kind = $("memory-indicator-kind"), label = $("memory-indicator-label");
  const description = $("memory-indicator-description");
  const submit = $("memory-indicator-submit"), status = $("memory-indicator-status");
  const base = id => `/api/cases/${encodeURIComponent(id)}/memory`;
  const existingHuntKinds = ["ip", "domain", "url", "md5", "sha1", "sha256", "sha512"];
  let scope, pivot = 0, huntKinds = new Set(existingHuntKinds);
  const canHunt = type => huntKinds.has(type);

  function group(title, kinds) {
    const element = document.createElement("optgroup");
    element.label = title;
    for (const type of kinds) element.append(new Option(type, type));
    return element;
  }

  async function open(parameters) {
    const request = scope = { ...parameters, busy: false };
    const observed = Boolean(request.cell);
    const route = base(request.caseId);
    const current = () => scope === request && state.openCase?.id === request.caseId && dialog.classList.contains("show");
    value.readOnly = observed;
    value.value = observed ? request.cell.value : "";
    label.value = "";
    description.value = "";
    kind.replaceChildren(new Option("Automatic detection", ""));
    kind.disabled = submit.disabled = true;
    $("memory-indicator-origin").textContent = [request.sourceName, request.cell?.plugin_id,
      observed && `Row ${request.cell.row_id}`, request.cell?.column].filter(Boolean).join(" · ");
    $("memory-indicator-export").href = url(`${route}/indicators/stix?${new URLSearchParams({ source_id: request.sourceId })}`);
    status.textContent = "Loading indicator types…";
    dialog.classList.add("show");
    try {
      const { hunt, stix } = await api(`${route}/indicators/types`);
      if (!current()) return;
      huntKinds = new Set(hunt);
      kind.append(group("Searchable indicators", hunt), group("STIX observables", stix));
      kind.disabled = submit.disabled = false;
      status.textContent = "";
      (observed ? kind : value).focus();
    } catch (error) {
      if (current()) status.textContent = error.message;
    }
  }

  async function fromGrid(context, reference) {
    const { caseId, analysis, row, column, recordedPath, current } = context;
    const proof = await readSourceProof(caseId, analysis, row, recordedPath);
    if (!current()) return;
    const raw = proof.values[column];
    const header = proof.columns[column];
    if (!header || raw == null || !String(raw).trim()) throw new Error("Choose a nonempty memory evidence cell.");
    return open({ caseId, sourceId: reference.sourceId, sourceName: reference.sourceName, cell: {
      value: String(raw), run_id: reference.runId, plugin_id: reference.pluginId,
      attempt: reference.attempt, row_id: row, column: header,
    } });
  }

  async function save(event) {
    event.preventDefault();
    const request = scope;
    if (!request || request.busy || submit.disabled) return;
    const fields = { source_id: request.sourceId, label: label.value.trim() };
    const note = description.value.trim();
    if (note) fields.description = note;
    if (kind.value) fields.kind = kind.value;
    if (request.cell) {
      const { run_id, plugin_id, attempt, row_id, column } = request.cell;
      Object.assign(fields, { run_id, plugin_id, row_id, column });
      if (Number.isSafeInteger(attempt)) fields.attempt = attempt;
    } else fields.value = value.value.trim();
    submit.disabled = request.busy = true;
    try {
      const saved = await apiPost(`${base(request.caseId)}/indicators`, fields);
      if (scope !== request || state.openCase?.id !== request.caseId) return;
      dialog.classList.remove("show");
      say(`Tracking ${saved.value} with memory evidence provenance`);
    } catch (error) {
      if (scope === request) status.textContent = error.message;
    } finally {
      request.busy = false;
      if (scope === request) submit.disabled = false;
    }
  }

  async function showEvidence(origin) {
    const caseId = state.openCase?.id;
    if (!caseId || !origin?.source_id || !origin.run_id || !origin.plugin_id || !Number.isSafeInteger(origin.row_id)) return;
    const request = ++pivot;
    let revision = caseOpenRevision;
    const current = () => request === pivot && caseOpenRevision === revision && state.openCase?.id === caseId;
    try {
      const run = await api(`${base(caseId)}/runs/${encodeURIComponent(origin.run_id)}`);
      if (!current()) return;
      const result = run.source_id === origin.source_id && run.results.find(item =>
        item.plugin_id === origin.plugin_id && item.attempt === origin.attempt && item.sha256 === origin.sha256 &&
        !item.removed_at && item.recorded_path && origin.row_id > 0 && origin.row_id <= item.row_count);
      if (!result) throw new Error("The published memory evidence row is unavailable.");
      const find = () => state.openCase?.analyses.find(item => item.recorded_path === result.recorded_path && !item.unavailable_destination);
      if (!find()) {
        revision += 1;
        await openCase(caseId, result.recorded_path, false, undefined, true);
      }
      if (!current()) return;
      const grid = find();
      if (!grid) throw new Error("The published memory evidence row is unavailable.");
      const evidence = verifiedSource(caseId, grid.index, origin.row_id, grid.recorded_path);
      await openGridRecord(grid.index, origin.row_id, "Memory indicator", {
        ...evidence, current: () => current() && evidence.current(),
      });
    } catch (error) {
      if (current()) say(error.message, true);
    }
  }

  function reset() {
    scope = undefined;
    pivot++;
    dialog.classList.remove("show");
  }

  $("memory-indicator-form").addEventListener("submit", save);
  $("memory-indicator-view").addEventListener("click", () => {
    closeModals();
    showTab("actions");
    showWorkspaceSub("indicators");
  });
  return { open, fromGrid, reset, showEvidence, canHunt };
})();
