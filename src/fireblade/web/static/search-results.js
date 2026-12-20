/* Search history and cross-source overview, with the shared grid for an open source. */
"use strict";
const resultGrid = (() => {
  let selected = null, previous = null;
  const analysis = index => selected?.index === index && previous.caseId === state.openCase?.id ? selected : undefined;

  function select(entry) {
    release();
    previous = {caseId: state.openCase.id, analysis: state.analysis,
      recordedPath: analysisAt(state.analysis)?.recorded_path,
      view: structuredClone(currentViewFields()), display: structuredClone(currentDisplay()), live: liveView()};
    selected = entry;
    state.analysis = entry.index;
    resetAnalysisQuery();
  }

  function release(reload = false) {
    if (!selected) return;
    const saved = previous, owned = Boolean(analysis(state.analysis));
    selected = previous = null;
    if (!owned) return;
    state.analysis = saved.analysis;
    resetAnalysisQuery();
    applyViewFields(saved.view);
    if (reload) {
      const expected = gridSourceKey();
      queueMicrotask(() => { if (!rowsRequest && gridSourceKey() === expected) loadRows(true); });
    }
  }

  async function openSource(row) {
    const grid = capturedGrid();
    try {
      const target = await api(`${grid.path}/result-source/${row}${recordedQuery(grid.recordedPath)}`);
      if (!grid.current()) return;
      await openSearchHit(target.case, target.recorded_path, target.analysis, target.row,
        target.fields || [], "", target.reference);
    } catch (error) {
      if (grid.current()) say(error.message, true);
    }
  }

  function originSession() {
    if (!analysis(state.analysis)) return null;
    const source = analysisAt(previous.analysis);
    if (!source || source.recorded_path !== previous.recordedPath) return null;
    return {analysis: source.index, view: structuredClone(previous.view), display: structuredClone(previous.display)};
  }

  return {analysis, select, release, openSource, originLive: () => previous?.live, originSession};
})();

const searchResults = (() => {
  const maxHistory = 8, maxCases = 5;
  const histories = new Map();
  let caseId = null, active = null, sequence = 0, pending = false, bound = null;

  const history = () => histories.get(caseId) || new Map();
  const searchKey = (scope, term) => JSON.stringify([scope, term]);
  const sourceKey = item => JSON.stringify([item.caseId, item.analysis.recorded_path]);
  const activeTab = () => $("tab-search-results").classList.contains("active");
  const selectedSource = () => active?.sources.find(item => sourceKey(item) === active.source);
  const canMount = () => bound && bound.entry === active && bound.key === gridSourceKey()
    && bound.source === active.source && active.valid;

  function syncGrid() {
    const target = $("search-result-native"), panel = $("search-results-view");
    const bar = $("analysis-bar"), grid = $("analysis-view");
    const mounted = activeTab() && canMount();
    target.hidden = !mounted;
    if (mounted) {
      const moved = grid.parentElement !== target;
      if (moved) target.append(bar, grid);
      bar.hidden = false;
      grid.style.display = "flex";
      grid.setAttribute("aria-labelledby", "tab-search-results");
      $("import-layout").hidden = true;
      if (moved) renderGrid(false, false);
    } else if (grid.parentElement === target) {
      panel.before(bar, grid);
      bar.hidden = true;
      grid.style.display = "none";
      grid.setAttribute("aria-labelledby", "tab-analyses");
      $("import-layout").hidden = false;
    }
  }

  function unbind() {
    if (bound?.resultGrid) resultGrid.release();
    bound = null;
    syncGrid();
  }

  function leaveGrid() {
    if (!activeTab()) return;
    if (pending === "source") { sequence++; pending = false; }
    if (bound?.resultGrid) {
      resultGrid.release(true);
      bound = null;
    }
    if ($("analysis-view").parentElement === $("search-result-native")) {
      $("search-results-view").before($("analysis-bar"), $("analysis-view"));
      $("search-result-native").hidden = true;
      $("import-layout").hidden = false;
    }
  }

  function updatePicker() {
    const choices = $("search-result-history");
    choices.replaceChildren(...[...history()].reverse().map(([key, item]) =>
      new Option(item.term + (item.scope === "library" ? " · Across cases" : " · This case"), key)));
    if (active) choices.value = active.key;
    $("tab-search-results").hidden = !history().size;
  }

  function setCase(id, changedEvidence = false) {
    if (caseId === id && !changedEvidence) return;
    sequence++;
    caseId = id;
    if (changedEvidence) histories.delete(id);
    active = [...history().values()].at(-1) || null;
    pending = false;
    unbind();
    updatePicker();
    if (!active) {
      $("search-results-view").style.display = "none";
      $("tab-search-results").classList.remove("active");
      $("tab-search-results").setAttribute("aria-selected", "false");
    } else {
      selectSearch(active.key);
    }
  }

  function installSourceChoices() {
    const picker = $("search-result-source");
    picker.replaceChildren(new Option("All matches · overview", ""),
      ...active.sources.map(item => new Option(
        (active.scope === "library" ? item.caseName + " · " : "") +
          item.analysis.label + (item.analysis.closed ? " · closed" : "") + " (" + item.analysis.count.toLocaleString() + ")", sourceKey(item))));
    picker.value = active.source || "";
  }

  function register(origin, scope, payload, cached = false, activate = true) {
    setCase(origin);
    const items = histories.get(origin) || new Map();
    const key = searchKey(scope, payload.text);
    const signature = JSON.stringify((payload.cases || [payload]).map(result => result.cache_id));
    const previous = items.get(key);
    const entry = {
      key, scope, term: payload.text, total: payload.total, source: previous?.source ?? "",
      skipped: payload.skipped || [],
      unavailable: (payload.cases || [payload]).flatMap(result => result.unavailable || []), signature,
      cached, valid: true,
      sources: (payload.cases || [payload]).flatMap(result =>
        result.analyses.filter(analysis => analysis.count).map(analysis => ({
          caseId: result.case, caseName: result.case_name, analysis
        })))
    };
    if (!previous || (entry.source && !entry.sources.some(item => sourceKey(item) === entry.source))) {
      const firstGrid = entry.sources.find(item => item.caseId === origin && !item.analysis.closed);
      entry.source = firstGrid ? sourceKey(firstGrid) : "";
    }
    items.delete(key);
    items.set(key, entry);
    while (items.size > maxHistory) items.delete(items.keys().next().value);
    histories.delete(origin);
    histories.set(origin, items);
    while (histories.size > maxCases) histories.delete(histories.keys().next().value);
    active = entry;
    pending = false;
    updatePicker();
    installSourceChoices();
    $("global-show-grid").disabled = false;
    const loading = activate ? showSelection() : null;
    if (activate) showTab("search-results");
    return loading;
  }

  function showSummary(item) {
    $("search-result-status").textContent = `${item.total.toLocaleString()} hits` + (item.cached ? " · Cached search" : "")
      + (item.skipped.length ? ` · ${item.skipped.length} unreadable case(s)` : "")
      + (item.unavailable.length ? ` · ${item.unavailable.length} unavailable analysis(es): ${item.unavailable.map(entry => entry.label).join(", ")}` : "");
  }

  async function showSelection() {
    if (!active?.valid) return;
    const entry = active, match = selectedSource();
    pending = false;
    unbind();
    const request = ++sequence;
    const current = () => request === sequence && active === entry;
    pending = "source";
    $("search-result-source").disabled = false;
    $("search-result-status").textContent = "Opening matching grid…";
    try {
      if (!match || match.analysis.closed) {
        if (state.openCase?.id !== caseId) {
          if (!await openCase(caseId, undefined, false, undefined, false, {current}) || !current()) return;
        }
        const grid = await runTask("search-overview", {
          text: entry.term, scope: entry.scope,
          ...(match ? {source_case: match.caseId, recorded_path: match.analysis.recorded_path} : {}),
        }, "Search results", caseId, {show: false});
        if (!current()) return;
        if (!grid) {
          $("search-result-status").textContent = "Opening stopped. Select a source or refresh search.";
          return;
        }
        resultGrid.select(grid);
        bound = {entry, key: gridSourceKey(), source: entry.source, resultGrid: true};
        syncGrid();
        if (!await loadRows(true)) throw new Error("Could not read the matching grid. Refresh search.");
        if (current()) showSummary(entry);
        return;
      }
      const detail = await api(`/api/cases/${match.caseId}?include_headers=false`);
      if (!current()) return;
      const path = match.analysis.recorded_path;
      const source = detail.analyses.find(item => item.recorded_path === path);
      if (!source || source.unavailable_destination) throw new Error("This source changed or is unavailable. Refresh search.");
      const local = state.openCase?.analyses.find(item => item.recorded_path === path);
      if (state.openCase?.id !== match.caseId || local?.index !== source.index) {
        if (!await openCase(match.caseId, path, false, undefined, false, {current}) || !current()) return;
      }
      const target = state.openCase?.analyses.find(item => item.recorded_path === path);
      if (!target) throw new Error("The original analysis changed. Refresh search.");
      state.analysis = target.index;
      resetAnalysisQuery();
      state.search = entry.term;
      $("search").value = entry.term;
      $("search-scope").value = "analysis";
      renderTree();
      if (!await loadRows(true)) throw new Error("Could not read the matching grid. Refresh search.");
      if (!current()) return;
      bound = {entry, key: gridSourceKey(), source: sourceKey(match)};
      showSummary(entry);
      syncGrid();
    } catch (error) {
      if (current()) $("search-result-status").textContent = error.message;
    } finally {
      if (current()) pending = false;
    }
  }

  function enterGrid() {
    syncGrid();
    if (pending || !active?.valid) return;
    if (!canMount()) showSelection();
  }

  async function selectSearch(key) {
    const entry = history().get(key);
    if (!entry) return;
    active = entry;
    installSourceChoices();
    const revision = ++sequence, id = caseId;
    entry.valid = false;
    pending = "history";
    unbind();
    $("search-result-source").disabled = true;
    const current = () => revision === sequence && active === entry && caseId === id;
    $("search-result-status").textContent = "Checking the saved search…";
    try {
      const params = new URLSearchParams({text: entry.term, scope: entry.scope});
      const probe = await api(`/api/cases/${id}/search/cached?${params}`);
      if (!current()) return;
      if (!probe.cached) {
        $("search-result-status").textContent = "Evidence changed or the cache expired. Refresh search.";
        return;
      }
      const signature = JSON.stringify((probe.result.cases || [probe.result]).map(result => result.cache_id));
      if (signature !== entry.signature) return register(id, entry.scope, probe.result, true,
        $("tab-search-results").classList.contains("active"));
      entry.valid = entry.cached = true;
      return activeTab() ? showSelection() : null;
    } catch (error) {
      if (current()) $("search-result-status").textContent = error.message + " Refresh search.";
    } finally {
      if (current()) pending = false;
    }
  }

  $("search-result-history").onchange = event => selectSearch(event.target.value);
  $("search-result-source").onchange = event => {
    if (active) { active.source = event.target.value; pending = false; showSelection(); }
  };
  $("search-result-new").onclick = () => openReviewSearch(active?.scope || "case", "");
  $("search-result-refresh").onclick = () => {
    if (!active) return;
    openReviewSearch(active.scope, active.term);
    runGlobalSearch();
  };
  $("global-show-grid").onclick = () => {
    closeModals();
    if (active) showTab("search-results");
  };
  return { register, setCase, enterGrid, leaveGrid, gridTerm: () => activeTab() && canMount() && !bound.resultGrid ? active.term : "" };
})();

/* A result can outlive the grid index that produced it. Re-resolve by recorded
   identity and refuse an obsolete link instead of displaying an unrelated row. */
let searchOpenRevision = 0;
async function openSearchHit(id, recordedPath, index, row, fields = [], term = "", reference = null) {
  const revision = ++searchOpenRevision;
  const origin = state.openCase?.id, opening = () => revision === searchOpenRevision;
  closeModals();
  try {
    const readReference = signal => {
      if (reference?.record) {
        const params = new URLSearchParams({record: reference.record, line: reference.line});
        return apiAbortable(`/api/cases/${id}/tracking/source?${params}`, signal);
      }
      if (index == null) throw new Error("The closed source has no stable row reference. Refresh the search.");
      const params = new URLSearchParams({ recorded_path: recordedPath });
      return apiAbortable(`/api/cases/${id}/timeline/row/${index}/${row}?${params}`, signal);
    };
    // Resolve citations at the server, not against a possibly stale set of analysis indexes
    // in this browser. A closed/reassembled grid can still have the original source record.
    let proof = row != null ? await readReference() : null;
    if (!opening() || state.openCase?.id !== origin) return;
    let path = proof?.recorded_path || recordedPath;
    if (proof && proof.analysis != null) index = proof.analysis;
    const detail = await api(`/api/cases/${id}`);
    if (!opening() || state.openCase?.id !== origin) return;
    const source = detail.analyses.find(item => item.recorded_path === path);
    if ((!proof || proof.analysis != null) && !source)
      throw new Error("The original analysis changed. Refresh the search.");
    const local = state.openCase?.analyses.find(item => item.recorded_path === path);
    if (state.openCase?.id !== id || (source && local?.index !== source.index)) {
      if (!await openCase(id, path || index) || !opening()) return;
    }
    if (!opening() || state.openCase?.id !== id) return;
    if (proof) {
      // Check again after any case refresh. The displayed data and the
      // navigation button must both describe the exact same source record.
      proof = await readReference();
      if (!opening() || state.openCase?.id !== id) return;
      path = proof.recorded_path || path;
      const current = () => opening() && state.openCase?.id === id;
      const source = state.openCase.analyses.find(item => item.recorded_path === path);
      if (proof.analysis != null && source?.index !== proof.analysis)
        throw new Error("The source analysis changed. Reopen the result to refresh its location.");
      const reopen = proof.analysis == null ? async modalCurrent => {
        let fresh = await readReference();
        if (!modalCurrent() || !current()) return;
        if (fresh.analysis == null) {
          const kept = await api(`/api/cases/${id}/closed`);
          if (!modalCurrent() || !current()) return;
          const entry = kept.closed.find(item => item.recorded_path === path);
          if (!entry) throw new Error("The kept analysis changed. Refresh the search.");
          await apiPost(`/api/cases/${id}/closed/${entry.index}/reopen`, {recorded_path: path});
          if (!modalCurrent() || !current()) return;
          fresh = await readReference();
        }
        if (!modalCurrent() || !current()) return;
        if (fresh.analysis == null || !fresh.recorded_path) throw new Error("The source could not be reopened.");
        closeModals();
        if (!await openCase(id, fresh.recorded_path) || !opening() || state.openCase?.id !== id) return;
        await openVerifiedSource(fresh, id, "Search result");
      } : null;
      const showInGrid = async modalCurrent => {
        const fresh = await readReference();
        if (!modalCurrent() || !current()) return;
        if (fresh.recorded_path !== path || fresh.analysis !== proof.analysis || fresh.row_id !== proof.row_id)
          throw new Error("The original source moved. Reopen the search result.");
        const confirm = async signal => {
          const verified = await readReference(signal);
          if (verified.recorded_path !== path || verified.analysis !== proof.analysis ||
             verified.row_id !== proof.row_id) throw new Error("The original source moved. Reopen the search result.");
        };
        closeModals();
        return openGridRecord(proof.analysis, proof.row_id, "Search result", {recordedPath: path, current, confirm});
      };
      return openSourceRow(proof.analysis, proof.row_id, false, fields, proof, reopen, showInGrid, path);
    }
    const target = state.openCase.analyses.find(item => item.recorded_path === path);
    if (!target) throw new Error("The original analysis changed. Refresh the search.");
    showTab("analyses");
    // Start with the result's own filter, not with a separate scroll/query that can race.
    state.analysis = target.index;
    resetAnalysisQuery();
    state.search = term;
    $("search").value = term;
    $("search-scope").value = "analysis";
    renderTree();
    return loadRows(true);
  } catch (error) {
    if (opening()) say(error.message, true);
  }
}
