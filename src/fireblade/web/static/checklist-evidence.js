/* Read-only drill-down from the pinned case checklist to original records. */
"use strict";

const checklistEvidence = (() => {
  let directory = null;
  let view = null;
  const modal = () => $("checklist-evidence-modal");
  const path = id => `/api/cases/${encodeURIComponent(id)}/checklist-evidence`;
  const status = message => { $("checklist-evidence-status").textContent = message; };

  function element(tag, value, className) {
    const node = document.createElement(tag);
    if (value !== undefined) node.textContent = value;
    if (className) node.className = className;
    return node;
  }

  function button(label, run) {
    const node = element("button", label, "btn");
    node.type = "button";
    node.addEventListener("click", run);
    return node;
  }

  function syncArtifacts() {
    const select = $("checklist-area-artifact");
    const previous = select.value;
    const checks = workspaceState.checklist.filter(check => check.areas?.length);
    select.replaceChildren(new Option("All artifacts", ""),
      ...checks.map(check => new Option(check.platform + " · " + check.label, check.id)));
    if (checks.some(check => check.id === previous)) select.value = previous;
    if (previous !== select.value && directory?.areas) renderAreas();
  }

  function renderAreas() {
    if (!directory?.areas) return;
    const filter = $("checklist-area-artifact").value;
    const check = workspaceState.checklist.find(item => item.id === filter);
    const query = $("checklist-area-search").value.trim().toLocaleLowerCase();
    const words = query.split(/\s+/).filter(Boolean);
    const visible = directory.areas.filter(area => {
      const text = (area.label + " " + area.description).toLocaleLowerCase();
      return (!check || check.areas.includes(area.id)) && words.every(word => text.includes(word));
    });
    const choices = $("checklist-evidence-areas");
    choices.replaceChildren(...visible.map(area => {
      const choice = button(area.label, () => openArea(area));
      choice.title = area.description;
      choice.setAttribute("aria-haspopup", "dialog");
      return choice;
    }));
    $("checklist-area-clear").hidden = !query && !filter;
    $("checklist-areas-status").textContent = visible.length
      ? visible.length + " of " + directory.areas.length + " areas shown"
      : directory.areas.length ? "No investigation areas match these filters." : "No investigation areas available.";
  }

  function relatedTo(key) {
    const select = $("checklist-area-artifact");
    select.value = key;
    $("checklist-area-search").value = "";
    select.focus();
    renderAreas();
    $("checklist-evidence-areas").querySelector("button")?.focus();
    loadAreas();
  }

  async function loadAreas() {
    const caseId = state.openCase?.id;
    if (!caseId || directory?.caseId === caseId) return;
    const entry = {caseId, controller: new AbortController()};
    directory = entry;
    const current = () => directory === entry && state.openCase?.id === caseId;
    const choices = $("checklist-evidence-areas");
    choices.replaceChildren();
    $("checklist-areas-status").textContent = "Reading investigation areas…";
    try {
      const result = await apiAbortable(path(caseId), entry.controller.signal);
      if (!current()) return;
      entry.areas = result.areas;
      renderAreas();
      $("checklist-evidence-area").replaceChildren(...entry.areas.map(area => new Option(area.label, area.id)));
      if (document.activeElement === $("checklist-area-artifact") && $("checklist-area-artifact").value) {
        choices.querySelector("button")?.focus();
      }
    } catch (error) {
      if (!current()) return;
      directory = null;
      $("checklist-areas-status").textContent = error.message;
      choices.replaceChildren(button("Retry investigation areas", loadAreas));
    }
  }

  function isCurrent(session) {
    return view === session && state.openCase?.id === session.caseId && modal().classList.contains("show");
  }

  function clearResults() {
    for (const kind of ["findings", "candidates"]) {
      const list = $("checklist-evidence-" + kind);
      list.replaceChildren();
      list.closest("section").hidden = false;
    }
    $("checklist-evidence-notes").replaceChildren();
    $("checklist-findings-empty").textContent = "";
    $("checklist-candidates-empty").textContent = "";
    $("checklist-evidence-more").hidden = true;
    status("");
  }

  function cancelView() {
    view?.controller.abort();
    view = null;
  }

  function openArea(area, keepFilters = false) {
    if (!area || directory?.caseId !== state.openCase?.id) return;
    cancelView();
    view = {
      caseId: directory.caseId, area, controller: new AbortController(),
      notes: new Set(), cursors: new Set(), cursor: null, pages: 0,
    };
    clearResults();
    if (!keepFilters) {
      $("checklist-record-type").value = "";
      $("checklist-record-search").value = "";
    }
    $("checklist-evidence-title").textContent = `${area.label} evidence`;
    $("checklist-evidence-area").value = area.id;
    $("checklist-evidence-description").textContent = area.description;
    modal().classList.add("show");
    modal().querySelector(".body").scrollTop = 0;
    loadPage(view);
  }

  async function resolveRecord(caseId, item, signal) {
    const {record, line, proof} = item;
    const target = await apiAbortable(path(caseId) + "/source", signal, {record, line, proof});
    if (target.reference?.record !== record || target.reference.line !== line ||
        !target.recorded_path || !Number.isSafeInteger(target.row_id) || target.row_id <= 0 ||
        (target.analysis != null && (!Number.isSafeInteger(target.analysis) || target.analysis < 0))) {
      throw new Error("The source reference changed. Refresh results to locate the record again.");
    }
    return target;
  }

  async function reveal(caseId, item, target, areaLabel, dialog, active) {
    let revision = caseOpenRevision;
    const current = () => revision === caseOpenRevision && active();
    const matches = () => state.openCase.analyses.some(analysis =>
      analysis.index === target.analysis && analysis.recorded_path === target.recorded_path);
    if (!matches()) {
      // A different client can close, reorder or reopen the case's analyses.
      const opening = openCase(caseId, target.recorded_path);
      revision = caseOpenRevision;
      const opened = await opening;
      if (!current()) return;
      if (!opened || !matches()) throw new Error("The source grid changed. Refresh the investigation area.");
    }
    // A replacement may reuse the same filename and index while the grid request is in flight.
    const confirm = async signal => {
      const proof = await resolveRecord(caseId, item, signal);
      if (target.recorded_path !== proof.recorded_path || target.analysis !== proof.analysis ||
          target.row_id !== proof.row_id) {
        throw new Error("The source grid changed. Refresh the investigation area.");
      }
    };
    const selected = await openGridRecord(target.analysis, target.row_id, `${areaLabel} evidence`,
      {recordedPath: target.recorded_path, current, confirm});
    if (!current()) return;
    if (!selected) throw new Error("The row could not be opened. Refresh the investigation area.");
    dialog.classList.remove("show");
  }

  async function reopenRecord(caseId, item, areaLabel, active) {
    if (!active()) return;
    const control = $("source-row-grid");
    const message = $("source-row-status");
    const revision = caseOpenRevision;
    const current = () => revision === caseOpenRevision && active();
    control.disabled = true;
    message.textContent = "Locating the original record…";
    try {
      let target = await resolveRecord(caseId, item);
      if (!current()) return;
      if (target.analysis == null) {
        if (!Number.isSafeInteger(target.closed_index) || target.closed_index < 0) {
          throw new Error("The closed analysis changed. Refresh the investigation area.");
        }
        await apiAbortable(`/api/cases/${encodeURIComponent(caseId)}/closed/${target.closed_index}/reopen`,
          undefined, {recorded_path: target.recorded_path});
        if (!current()) return;
        target = await resolveRecord(caseId, item);
        if (!current()) return;
        if (target.analysis == null) throw new Error("The source analysis is still closed.");
      }
      await reveal(caseId, item, target, areaLabel, $("source-row-modal"), active);
    } catch (error) {
      if (active()) message.textContent = error.message;
    } finally {
      if (active()) control.disabled = false;
    }
  }

  async function openRecord(session, item, trigger) {
    if (!isCurrent(session)) return;
    const revision = caseOpenRevision;
    session.selection = trigger;
    const active = () => isCurrent(session) && session.selection === trigger;
    trigger.disabled = true;
    status("Locating the original record…");
    try {
      const target = await resolveRecord(session.caseId, item, session.controller.signal);
      if (!active() || revision !== caseOpenRevision) return;
      if (target.analysis == null) {
        modal().classList.remove("show");
        await openSourceRow(null, target.row_id, false, [], target,
          current => reopenRecord(session.caseId, item, session.area.label, current));
      } else {
        await reveal(session.caseId, item, target, session.area.label, modal(), active);
      }
    } catch (error) {
      if (active()) status(error.message);
    } finally {
      trigger.disabled = false;
    }
  }

  function recordCard(session, item, finding) {
    const card = element("article");
    const open = button(finding ? "Open finding" : "Open source row", () => openRecord(session, item, open));
    card.append(element("h5", item.title), element("p", `${item.source} · line ${item.line}`, "note"),
      element("p", item.reason), open);
    return card;
  }

  function appendPage(session, result) {
    const findings = result.findings.map(item => recordCard(session, item, true));
    const candidates = result.candidates.map(item => recordCard(session, item, false));
    $("checklist-evidence-findings").append(...findings);
    $("checklist-evidence-candidates").append(...candidates);
    for (const note of result.notes) {
      if (session.notes.has(note)) continue;
      session.notes.add(note);
      $("checklist-evidence-notes").append(element("li", note));
    }
    return [...findings, ...candidates];
  }

  function resultCount(session, searching) {
    const scope = session.cursor ? "on the pages loaded so far." : "matched in the records checked.";
    const type = $("checklist-record-type").value;
    const words = $("checklist-record-search").value.trim().toLocaleLowerCase().split(/\s+/).filter(Boolean);
    let visible = 0;
    for (const [kind, label] of [["findings", "tactic-tagged findings"], ["candidates", "candidate artifact records"]]) {
      const list = $("checklist-evidence-" + kind);
      const hidden = Boolean(type && type !== kind);
      list.closest("section").hidden = hidden;
      if (hidden) continue;
      let matches = list.childElementCount;
      if (words.length) {
        for (const card of list.children) {
          const text = card.textContent.toLocaleLowerCase();
          card.hidden = !words.every(word => text.includes(word));
          if (card.hidden) matches--;
        }
      } else {
        for (const card of list.querySelectorAll("[hidden]")) card.hidden = false;
      }
      visible += matches;
      $("checklist-" + kind + "-empty").textContent = matches ? "" : (words.length
        ? "No " + label + " match the search in loaded records." : "No " + label + " " + scope);
    }
    const findings = $("checklist-evidence-findings").childElementCount;
    const candidates = $("checklist-evidence-candidates").childElementCount;
    const count = `${findings} finding${findings === 1 ? "" : "s"} · ${candidates} candidate record${candidates === 1 ? "" : "s"}`;
    const progress = searching ? `Checking page ${session.pages + 1}…` : "More records to check.";
    const filtered = type || words.length ? " · " + visible + " of " + (findings + candidates) + " loaded records match" : "";
    status(count + filtered + (session.cursor ? " · " + progress : ""));
  }

  async function loadPage(session) {
    if (!isCurrent(session) || session.loading) return;
    const more = $("checklist-evidence-more");
    const fromMore = document.activeElement === more;
    session.loading = true;
    more.disabled = true;
    status("Checking case records…");
    try {
      let newCards;
      do {
        const query = new URLSearchParams({area: session.area.id});
        if (session.cursor) query.set("cursor", session.cursor);
        const result = await apiAbortable(path(session.caseId) + "?" + query, session.controller.signal);
        if (!isCurrent(session)) return;
        if (result.next_cursor && session.cursors.has(result.next_cursor)) {
          session.cursor = null;
          throw new Error("The search returned a repeated page. Refresh results to start again.");
        }
        newCards = appendPage(session, result);
        session.pages++;
        session.cursor = result.next_cursor;
        if (session.cursor) session.cursors.add(session.cursor);
        resultCount(session, !newCards.length);
      } while (!newCards.length && session.cursor);
      if (fromMore && (document.activeElement === more || document.activeElement === document.body)) {
        const nextControl = newCards.find(card => !card.hidden && !card.closest("section").hidden)?.querySelector("button") ||
          (session.cursor ? more : $("checklist-evidence-refresh"));
        nextControl.focus();
      }
    } catch (error) {
      if (isCurrent(session)) status(error.message);
    } finally {
      session.loading = false;
      if (isCurrent(session)) {
        more.hidden = !session.cursor;
        more.disabled = false;
      }
    }
  }

  function reset() {
    directory?.controller.abort();
    directory = null;
    cancelView();
    modal().classList.remove("show");
    $("checklist-evidence-areas").replaceChildren();
    $("checklist-evidence-area").replaceChildren();
    $("checklist-areas-status").textContent = "";
    $("checklist-area-search").value = "";
    $("checklist-area-artifact").value = "";
    $("checklist-area-clear").hidden = true;
    clearResults();
  }

  function openChecklist() {
    showTab("actions");
    showWorkspaceSub("actions");
    const checklist = $("artifact-checklist");
    checklist.open = true;
    checklist.querySelector("summary").focus();
    loadAreas();
  }

  function wire() {
    $("artifact-checklist").addEventListener("toggle", event => { if (event.target.open) loadAreas(); });
    $("checklist-area-search").addEventListener("input", renderAreas);
    $("checklist-area-artifact").addEventListener("change", renderAreas);
    $("checklist-area-clear").addEventListener("click", () => {
      $("checklist-area-search").value = "";
      $("checklist-area-artifact").value = "";
      renderAreas();
      $("checklist-area-search").focus();
    });
    $("checklist-evidence-area").addEventListener("change", event =>
      openArea(directory?.areas.find(area => area.id === event.target.value)));
    $("checklist-evidence-refresh").addEventListener("click", () => { if (view) openArea(view.area, true); });
    const filterRecords = () => { if (view?.pages) resultCount(view, view.loading); };
    $("checklist-record-type").addEventListener("change", filterRecords);
    $("checklist-record-search").addEventListener("input", filterRecords);
    $("checklist-evidence-more").addEventListener("click", () => { if (view?.cursor) loadPage(view); });
    new MutationObserver(() => { if (!modal().classList.contains("show")) cancelView(); })
      .observe(modal(), {attributes: true, attributeFilter: ["class"]});
  }

  return {wire, reset, openChecklist, syncArtifacts, relatedTo};
})();
