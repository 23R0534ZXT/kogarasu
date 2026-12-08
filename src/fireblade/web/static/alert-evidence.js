/* Compare a saved Hayabusa detection with the exact original grid record. */
"use strict";

const alertEvidence = (() => {
  let session = null;
  let highlighted = null;
  const modal = () => $("alert-evidence-modal");

  function status(message, verified = false, error = false) {
    const node = $("alert-evidence-status");
    node.textContent = message;
    node.classList.toggle("verified", verified);
    node.classList.toggle("err", error);
  }

  function showFields(parent, fields, side) {
    parent.replaceChildren(...fields.map(field => {
      const row = document.createElement("div");
      row.className = "alert-evidence-field";
      row.classList.toggle("verified", field.verified);
      row.dataset.proofKey = field.key;
      const label = document.createElement("dt");
      label.textContent = field.label;
      const value = document.createElement("dd");
      value.textContent = field[side] || "—";
      if (field.verified) value.setAttribute("aria-description", "Verified match");
      row.append(label, value);
      return row;
    }));
  }

  function render(payload) {
    const { alert, source, fields } = payload;
    $("alert-evidence-rule").textContent = alert.rule;
    $("alert-evidence-rule-meta").textContent = [
      alert.level && alert.level[0].toUpperCase() + alert.level.slice(1),
      alert.rule_id && `Rule ${alert.rule_id}`, `Alert row ${alert.row_id}`,
    ].filter(Boolean).join(" · ");
    $("alert-evidence-detail").textContent = alert.details;
    const file = (source?.file || alert.source_file || "").split(/[\\/]/).at(-1);
    $("alert-evidence-original").textContent = source?.description || (
      source ? `Event record ${source.record_id}` : "Exact source unavailable");
    $("alert-evidence-file").textContent = source
      ? `${file} · Analysis row ${source.row_id}` : file;
    $("alert-evidence-file").title = source?.file || alert.source_file || "";
    showFields($("alert-evidence-left"), fields, "alert");
    showFields($("alert-evidence-right"), fields, "source");
    $("alert-evidence-compare").hidden = false;
    $("alert-evidence-context").disabled = false;
    $("alert-evidence-open").disabled = !source;
    status(source ? `Exact source verified · ${file} · Record ${source.record_id}` : payload.message, Boolean(source));
  }

  function isCurrent(view, request) {
    return session === view && view.request === request && state.openCase?.id === view.caseId &&
      caseOpenRevision === view.caseRevision && modal().classList.contains("show");
  }

  async function load(view, row) {
    const request = ++view.request;
    view.row = row;
    view.result = null;
    $("alert-evidence-compare").hidden = true;
    $("alert-evidence-open").disabled = $("alert-evidence-context").disabled = true;
    status("Verifying the source record…");
    try {
      const payload = await api(`/api/cases/${view.caseId}/analyses/${view.index}/rows/${row}/alert-evidence${recordedQuery(view.recordedPath)}`);
      if (!isCurrent(view, request)) return;
      view.result = payload;
      render(payload);
    } catch (error) {
      if (isCurrent(view, request)) status(error.message, false, true);
    }
  }

  function open(index, rows, recordedPath = state.openCase?.analyses.find(item => item.index === index)?.recorded_path) {
    const caseId = state.openCase?.id;
    const candidates = [...new Set(rows.map(Number).filter(row => Number.isSafeInteger(row) && row > 0))];
    if (!caseId || !recordedPath || !Number.isInteger(index) || !candidates.length) {
      say("Choose a Hayabusa alert first", true);
      return;
    }
    const view = { caseId, index, recordedPath, caseRevision: caseOpenRevision, request: 0 };
    session = view;
    const select = $("alert-evidence-row");
    select.replaceChildren(...candidates.map(row => new Option(`Grid row ${row}`, row)));
    $("alert-evidence-choice").hidden = candidates.length < 2;
    modal().classList.add("show");
    load(view, candidates[0]);
  }

  async function jump() {
    const view = session;
    const source = view?.result?.source;
    if (!source || state.openCase?.id !== view.caseId) return;
    const request = view.request;
    const fields = view.result.fields.filter(field => field.verified);
    const button = $("alert-evidence-open");
    button.disabled = true;
    try {
      let target = source;
      if (source.reference) {
        const { record, line } = source.reference;
        const params = new URLSearchParams({ record, line });
        target = await api(`/api/cases/${view.caseId}/tracking/source?${params}`);
      }
      if (!isCurrent(view, request)) return;
      if (target.analysis == null) throw new Error("Open an analysis of this source file first.");
      highlighted = {
        caseId: view.caseId, analysis: target.analysis, recordedPath: target.recorded_path, row: String(target.row_id),
        columns: new Set(fields.map(field => target.columns.indexOf(field.source_column)).filter(index => index >= 0)),
      };
      closeModals();
      await openVerifiedSource(target, view.caseId, "Source event");
      if (state.openCase?.id === view.caseId && state.analysis === target.analysis &&
          currentAnalysis()?.recorded_path === target.recorded_path && String(state.selected) === String(target.row_id)) {
        $("body").querySelector("tr.sel td.alert-evidence-match")?.scrollIntoView({
          block: "nearest", inline: "nearest",
        });
      }
    } catch (error) {
      if (isCurrent(view, request)) status(error.message, false, true);
      else if (state.openCase?.id === view.caseId) say(error.message, true);
    } finally {
      if (isCurrent(view, request)) button.disabled = false;
    }
  }

  function columnsForRow(row) {
    return highlighted && highlighted.caseId === state.openCase?.id && highlighted.analysis === state.analysis &&
      highlighted.recordedPath === currentAnalysis()?.recorded_path && highlighted.row === String(row) ? highlighted.columns : null;
  }

  function wire() {
    $("alert-evidence-row").addEventListener("change", event => {
      if (session) load(session, Number(event.target.value));
    });
    $("alert-evidence-open").addEventListener("click", jump);
    $("alert-evidence-context").addEventListener("click", () => {
      if (session?.result && state.openCase?.id === session.caseId) {
        const { index, row, recordedPath } = session;
        closeModals();
        showAlertContext(index, row, recordedPath);
      }
    });
  }

  return { open, columnsForRow, wire };
})();
