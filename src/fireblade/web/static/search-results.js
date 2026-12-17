/* Search history and cross-source overview, with the shared grid for an open source. */
"use strict";
const searchResults = (() => {
  const pageSize = 50, maxHistory = 8, maxCases = 5;
  const histories = new Map();
  let caseId = null, active = null, sequence = 0, pending = false, bound = null, overview = null;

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
    $("search-result-overview").hidden = !active?.valid || Boolean(selectedSource() && !selectedSource().analysis.closed);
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
    bound = null;
    syncGrid();
  }

  function leaveGrid() {
    if (!activeTab()) return;
    if (pending === "source") { sequence++; pending = false; }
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
      $("search-result-rows").replaceChildren();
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
      key, scope, term: payload.text, total: payload.total, source: previous?.source ?? "", offset: 0,
      skipped: payload.skipped || [],
      unavailable: (payload.cases || [payload]).flatMap(result => result.unavailable || []), signature,
      pages: cached && previous?.signature === signature ? previous.pages : new Map(), cached, valid: true,
      sources: (payload.cases || [payload]).flatMap(result =>
        result.analyses.filter(analysis => analysis.count).map(analysis => ({
          caseId: result.case, caseName: result.case_name, analysis
        })))
    };
    if (!previous || (entry.source && !entry.sources.some(item => sourceKey(item) === entry.source))) {
      const firstGrid = entry.sources.find(item => !item.analysis.closed);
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

  function sources() {
    return active.source ? active.sources.filter(item => sourceKey(item) === active.source) : active.sources;
  }

  function showSummary(item) {
    $("search-result-status").textContent = `${item.total.toLocaleString()} hits` + (item.cached ? " · Cached search" : "")
      + (item.skipped.length ? ` · ${item.skipped.length} unreadable case(s)` : "")
      + (item.unavailable.length ? ` · ${item.unavailable.length} unavailable analysis(es): ${item.unavailable.map(entry => entry.label).join(", ")}` : "");
  }

  async function showSelection(offset = 0) {
    if (!active?.valid) return;
    const entry = active, match = selectedSource();
    pending = false;
    unbind();
    if (!match || match.analysis.closed) return showPage(offset);
    const request = ++sequence;
    const current = () => request === sequence && active === entry;
    pending = "source";
    $("search-result-source").disabled = false;
    $("search-result-status").textContent = "Opening matching grid…";
    try {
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
    const source = selectedSource();
    if (source && !source.analysis.closed) {
      if (!canMount() || state.search !== active.term) showSelection();
    } else if (overview?.entry !== active || overview.source !== active.source) {
      showPage(active.offset);
    }
  }

  function renderRows(rows, term) {
    const body = $("search-result-rows");
    body.innerHTML = rows.map((item, i) => {
      const matches = (item.row.matches || []).map(match =>
        `<div><b>${escapeHtml(match.column)}</b> · ${markText(match.value, [term])}</div>`).join("");
      return `<tr data-search-result="${i}">
        <td title="${escapeHtml(item.caseName)}">${escapeHtml(item.caseName)}</td>
        <td title="${escapeHtml(item.analysis.label)}">${escapeHtml(item.analysis.label)}${item.analysis.closed ? " · closed" : ""}</td>
        <td class="num">${escapeHtml(String(item.row.row_id))}</td>
        <td title="${escapeHtml(item.row.file || "")}">${escapeHtml(item.row.file || "")}</td>
        <td class="search-match-values">${matches || '<span class="muted">Open the source record</span>'}</td>
        <td><button type="button" class="btn" data-search-open="${i}">Open source row</button></td></tr>`;
    }).join("");
    if (!rows.length) body.innerHTML = '<tr><td colspan="6" class="cellnull">No matching record.</td></tr>';
    body.onclick = async event => {
      const button = event.target.closest("[data-search-open]");
      const row = event.target.closest("tr[data-search-result]");
      const item = button && rows[Number(button.dataset.searchOpen)];
      if (item) {
        await openSearchHit(item.caseId, item.analysis.recorded_path, item.analysis.index,
          item.row.row_id, (item.row.matches || []).map(match => match.column), "", item.row.reference);
        return;
      }
      if (row && row.parentNode === body) {
        body.querySelectorAll(".sel").forEach(node => node.classList.remove("sel"));
        row.classList.add("sel");
      }
    };
  }

  async function showPage(offset = 0) {
    if (!active?.valid) return;
    const item = active, request = ++sequence, selected = sources();
    overview = {entry: item, source: item.source};
    const total = selected.reduce((sum, source) => sum + source.analysis.count, 0);
    const start = Math.min(Math.max(0, offset), Math.max(0, Math.floor((total - 1) / pageSize) * pageSize));
    item.offset = start;
    const key = JSON.stringify([item.source, start]);
    const prev = $("search-result-prev"), next = $("search-result-next");
    const info = $("search-result-status");
    prev.disabled = next.disabled = true;
    $("search-result-source").disabled = false;
    info.textContent = "Reading matching records…";
    $("search-result-page").textContent = "";
    const body = $("search-result-rows");
    body.onclick = null;
    body.innerHTML = '<tr><td colspan="6" class="cellnull">Reading matching records…</td></tr>';
    body.inert = true;
    try {
      let rows = item.pages.get(key);
      if (!rows) {
        rows = [];
        let skip = start;
        for (const source of selected) {
          const analysis = source.analysis;
          if (skip >= analysis.count) { skip -= analysis.count; continue; }
          const count = Math.min(pageSize - rows.length, analysis.count - skip);
          let found;
          if (analysis.rows.length >= skip + count) found = analysis.rows.slice(skip, skip + count);
          else {
            const query = new URLSearchParams({ text: item.term, recorded_path: analysis.recorded_path, limit: count, offset: skip });
            if (!analysis.closed && analysis.index != null) query.set("index", String(analysis.index));
            const result = await api(`/api/cases/${source.caseId}/search?${query}`);
            if (request !== sequence || active !== item) return;
            const page = result.analyses[0];
            if (!page || page.recorded_path !== analysis.recorded_path || page.count !== analysis.count) {
              throw new Error("The evidence changed. Refresh this search before reviewing another result.");
            }
            found = page.rows;
          }
          rows.push(...found.map(row => ({ ...source, row })));
          skip = 0;
          if (rows.length >= pageSize) break;
        }
        // Keep a few pages of this search in the client; the Host also caches repeated reads.
        item.pages.set(key, rows);
        while (item.pages.size > 5) item.pages.delete(item.pages.keys().next().value);
      }
      if (request !== sequence || active !== item) return;
      renderRows(rows, item.term);
      body.inert = false;
      $("search-result-body").scrollTop = 0;
      $("search-result-page").textContent = total ? `${start + 1}–${start + rows.length} of ${total.toLocaleString()} rows` : "0 rows";
      showSummary(item);
      prev.disabled = start === 0;
      next.disabled = start + rows.length >= total;
    } catch (error) {
      if (request !== sequence || active !== item) return;
      // No stale rows may remain under the new search's title.
      $("search-result-rows").replaceChildren();
      body.inert = false;
      $("search-result-page").textContent = "";
      info.textContent = error.message;
    }
  }

  async function selectSearch(key) {
    const entry = history().get(key);
    if (!entry) return;
    active = entry;
    installSourceChoices();
    const revision = ++sequence, id = caseId;
    entry.valid = false;
    overview = null;
    pending = "history";
    unbind();
    $("search-result-source").disabled = true;
    $("search-result-prev").disabled = $("search-result-next").disabled = true;
    $("search-result-page").textContent = "";
    const body = $("search-result-rows");
    body.replaceChildren(); body.onclick = null; body.inert = true;
    const current = () => revision === sequence && active === entry && caseId === id;
    $("search-result-status").textContent = "Checking the saved search…";
    try {
      const params = new URLSearchParams({text: entry.term, scope: entry.scope});
      const probe = await api(`/api/cases/${id}/search/cached?${params}`);
      if (!current()) return;
      if (!probe.cached) {
        entry.pages.clear();
        $("search-result-status").textContent = "Evidence changed or the cache expired. Refresh search.";
        return;
      }
      const signature = JSON.stringify((probe.result.cases || [probe.result]).map(result => result.cache_id));
      if (signature !== entry.signature) return register(id, entry.scope, probe.result, true,
        $("tab-search-results").classList.contains("active"));
      entry.valid = entry.cached = true;
      return activeTab() ? showSelection(entry.offset) : null;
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
  $("search-result-prev").onclick = () => active && showPage(active.offset - pageSize);
  $("search-result-next").onclick = () => active && showPage(active.offset + pageSize);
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
  return { register, setCase, enterGrid, leaveGrid, gridTerm: () => activeTab() && canMount() ? active.term : "" };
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
