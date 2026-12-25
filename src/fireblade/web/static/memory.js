/* Memory result navigation in the existing case workspace. */
const memoryWorkspace = (() => {
  let caseId, snapshot, sourceId, runId, openedResult, revision = 0;
  let poll, opening = 0, imageRequest, configuration, transition;
  let exploreRequest, symbolRequest, ruleLibrary, exploreEvidence = false;
  let workspaceTab = "memory-investigate";
  const workspaceTabs = ["memory-investigate", "memory-explore", "memory-files-tab"];
  let timelineOpening;
  let sourceRemoval, sourceLabel;
  let statisticsRequest;
  const defaultRunTimeout = 180;
  const chunkSize = 16 * 1024 ** 2;
  const uploadReceipts = new WeakMap();
  const binaryHeaders = { "Content-Type": "application/octet-stream" };
  const pending = new Set(["queued", "running", "pausing", "publishing", "cancelling"]);
  const resumable = new Set(["paused", "interrupted", "needs_symbols"]);
  const removable = new Set(["complete", "failed", "cancelled"]);
  const partialOutcomes = new Set(["partial", "error", "timeout", "unsupported"]);
  const removing = new Set();
  const active = () => $("tab-memory").getAttribute("aria-selected") === "true";
  const endpoint = (id = caseId) => `/api/cases/${encodeURIComponent(id)}/memory`;
  const currentSource = () => snapshot?.sources?.find(source => source.id === sourceId);
  const currentTransfer = () => imageRequest && imageRequest.id === caseId && (imageRequest.busy || imageRequest.retry) ? imageRequest : null;
  const archiveIds = new Set();
  const isArchive = source => archiveIds.has(source?.id) || looksLikeMemoryArchive(source);
  const archiveWorkflow = createMemoryArchiveWorkflow({
    endpoint,
    currentCaseId: () => state.openCase?.id,
    onCatalog: id => {
      archiveIds.add(id);
      if (currentSource()?.id === id) render();
    },
    onImported: source => {
      sourceId = source.id;
      runId = openedResult = exploreRequest = undefined;
      exploreEvidence = false;
      workspaceTab = "memory-investigate";
      $("memory-result-filter").value = $("memory-result-scope").value = "";
      opening++;
      showTab("memory");
    },
  });
  const runs = () => (snapshot?.runs || []).filter(run => run.source_id === sourceId);
  const currentRun = () => runs().find(run => run.id === runId);
  const hasAnalysis = result => Number.isInteger(result.analysis_index) || Boolean(result.recorded_path);
  function incompletePlugins(run) {
    if (run?.operation !== "plugins" || !removable.has(run.status)) return [];
    const latest = new Map();
    for (const result of run.results || []) {
      if (result.operation && result.operation !== "plugins") continue;
      const previous = latest.get(result.plugin_id);
      if ((result.attempt ?? 0) >= (previous?.attempt ?? 0)) latest.set(result.plugin_id, result);
    }
    return (run.plugins || []).filter(plugin => latest.get(plugin.id)?.status !== "complete");
  }

  function matchesAnalysis(result, analysis) {
    return Boolean(analysis && (result.recorded_path
      ? analysis.recorded_path === result.recorded_path : analysis.index === result.analysis_index));
  }

  function gridVisible() {
    return active() && Boolean(openedResult) && caseId === state.openCase?.id
      && matchesAnalysis(openedResult, currentAnalysis());
  }

  function syncGrid() {
    const show = gridVisible();
    $("memory-view").dataset.gridVisible = String(show);
    $("memory-back-results").hidden = !show;
    $("memory-return-explore").hidden = !exploreEvidence || active()
      || $("tab-analyses").getAttribute("aria-selected") !== "true";
    $("memory-active-result").textContent = show ? openedResult.title || openedResult.plugin_id : "";
    const grid = $("analysis-view");
    grid.setAttribute("aria-labelledby", show ? "tab-memory" : "tab-analyses");
    if (show) $("memory-view").setAttribute("aria-owns", "analysis-bar analysis-view");
    else $("memory-view").removeAttribute("aria-owns");
    if (active()) {
      $("analysis-bar").hidden = !show;
      grid.style.display = show ? "flex" : "none";
    }
  }

  function selectOptions(control, items, value, label, empty) {
    control.replaceChildren(...(items.length
      ? items.map(item => new Option(label(item), item.id))
      : [new Option(empty, "")]));
    if (items.some(item => item.id === value)) control.value = value;
    control.disabled = !items.length;
    return control.value;
  }

  function render() {
    sourceId = selectOptions($("memory-source"), snapshot?.sources || [], sourceId,
      item => item.label ? `${item.label} · ${item.name}` : item.name, "No image");
    runId = selectOptions($("memory-run"), runs(), runId, item => [item.operation, item.status, item.created]
      .filter(Boolean).join(" · "), "No runs");
    const source = currentSource();
    $("memory-source").title = source?.name || "";
    const meta = $("memory-source-meta");
    const size = source?.size;
    const platform = { windows: "Windows", linux: "Linux" }[source?.os] || source?.os;
    const sizeLabel = size >= 1024 ** 3 ? `${(size / 1024 ** 3).toLocaleString(undefined, { maximumFractionDigits: 1 })} GiB`
      : size >= 1024 ** 2 ? `${(size / 1024 ** 2).toLocaleString(undefined, { maximumFractionDigits: 1 })} MiB`
      : size == null ? "" : `${size.toLocaleString()} bytes`;
    meta.textContent = source && !gridVisible()
      ? [platform, sizeLabel, source.archive?.member].filter(Boolean).join(" · ") : "";
    const provenance = $("memory-image-provenance");
    provenance.textContent = source ? [source.name, size == null ? "" : `${size.toLocaleString()} bytes`,
      source.sha256 && `SHA-256 ${source.sha256}`, source.archive?.member,
      source.archive?.sha256 && `Archive SHA-256 ${source.archive.sha256}`].filter(Boolean).join("\n") : "";
    provenance.hidden = !provenance.textContent;
    const run = currentRun();
    const results = run?.results || [];
    if ((!source && workspaceTab === "memory-files-tab") || (!run && workspaceTab === "memory-explore")) {
      workspaceTab = "memory-investigate";
    }
    renderResults(run);
    syncGrid();
    const selectedTab = workspaceTab;
    for (const id of workspaceTabs) {
      const tab = $(id), selected = id === selectedTab;
      tab.setAttribute("aria-selected", String(selected));
      tab.tabIndex = selected ? 0 : -1;
      tab.classList.toggle("active", selected);
    }
    const investigate = selectedTab === "memory-investigate" && !gridVisible();
    $("memory-investigate-view").hidden = !investigate;
    $("memory-image-menu").hidden = !caseId || gridVisible();
    if ($("memory-image-menu").hidden) $("memory-image-menu").open = false;
    $("memory-run-strip").hidden = !caseId || (!run && gridVisible());
    $("memory-refresh").disabled = !caseId;
    $("memory-add").disabled = !caseId;
    $("memory-add").textContent = currentTransfer() ? "Image import…" : "Add image…";
    $("memory-symbols-open").disabled = !caseId;
    $("memory-yara-library-open").disabled = !caseId;
    $("memory-archive-open").disabled = !source || Boolean(source.archive);
    $("memory-edit-label").disabled = !source || Boolean(sourceLabel?.busy);
    $("memory-remove-source").disabled = !source || Boolean(sourceRemoval?.busy);
    $("memory-track-indicator").disabled = !source || isArchive(source);
    $("memory-run-open").disabled = !sourceId || isArchive(source) || snapshot?.available !== true;
    const busy = pending.has(run?.status);
    const paused = resumable.has(run?.status);
    $("memory-run-tools").hidden = !run;
    $("memory-pause").hidden = !["queued", "running"].includes(run?.status);
    $("memory-resume").hidden = !paused;
    $("memory-add-matching-symbols").hidden = run?.status !== "needs_symbols";
    $("memory-cancel").hidden = !(busy || paused) || ["publishing", "cancelling"].includes(run?.status);
    for (const action of ["pause", "resume", "cancel"]) $("memory-" + action).disabled = Boolean(transition);
    $("memory-progress").hidden = !busy;
    const progress = run?.progress;
    if (Number.isFinite(progress?.percent)) $("memory-progress").value = progress.percent;
    else if (progress?.total && Number.isFinite(progress.completed)) $("memory-progress").value = 100 * progress.completed / progress.total;
    else $("memory-progress").removeAttribute("value");
    const resolution = run?.symbol_resolution;
    const partial = run?.status === "complete" && results.some(result => partialOutcomes.has(result.status));
    const published = (partial || run?.status !== "complete") && results.filter(result => hasAnalysis(result) && !result.removed_at).length;
    const runProgress = [partial ? "Completed with partial results" : resolution?.status === "resolving" ? "Retrieving matching kernel symbols…" :
      run?.progress?.message || run?.message || run?.reason || memoryJournal.label(run?.status),
      progress?.total && `${progress.completed ?? 0}/${progress.total} plugins`, progress?.plugin,
      published && `${published} published ${published === 1 ? "result" : "results"} available`, resolution?.message].filter(Boolean).join(" · ");
    if ($("memory-run-progress").textContent !== runProgress) $("memory-run-progress").textContent = runProgress;
    $("memory-rerun").disabled = !run || busy || snapshot?.available !== true;
    $("memory-retry-incomplete").hidden = !incompletePlugins(run).length;
    $("memory-retry-incomplete").disabled = $("memory-run-open").disabled;
    $("memory-clear-yara").hidden = run?.operation !== "yara" || !removable.has(run.status) || Boolean(run.removed_at);
    $("memory-clear-yara").disabled = Boolean(run && removing.has(`${caseId}:${run.id}`));
    $("memory-open-timeline").hidden = !timelinePaths(run).length;
    $("memory-open-timeline").disabled = Boolean(timelineOpening);
    $("memory-explore").disabled = !run;
    $("memory-files-tab").disabled = !source;
    $("memory-explore-view").hidden = workspaceTab !== "memory-explore" || gridVisible();
    renderStatistics();
    renderFiles(run);
    $("memory-status").textContent = !caseId ? "Open a case to analyse a memory image."
      : !snapshot ? "Loading memory analyses…"
      : isArchive(source) ? "Choose a memory image from this archive."
      : snapshot.available === false ? "The memory analysis engine is unavailable."
      : !sourceId ? "No memory image in this case."
      : !runId ? "This image has no runs."
      : run?.error !== resolution?.message ? run?.error || "" : "";
  }

  function renderResults(run) {
    const results = run?.results || [];
    const rows = $("memory-result-rows");
    const filter = $("memory-result-filter").value.trim().toLowerCase();
    const scope = $("memory-result-scope").value;
    const visible = results.filter(result => {
      const removed = result.removed_at || run.removed_at;
      return (!filter || [result.title, result.plugin_id, result.category].some(value =>
        String(value ?? "").toLowerCase().includes(filter)))
        && (scope !== "open" || hasAnalysis(result) && !removed)
        && (scope !== "issues" || partialOutcomes.has(result.status));
    });
    const focused = document.activeElement?.dataset.memoryResult;
    rows.replaceChildren();
    for (const result of visible) {
      const { plugin_id: plugin, title, status, row_count: count, error } = result;
      const row = rows.insertRow();
      const output = row.insertCell();
      const removed = result.removed_at || run.removed_at;
      if (hasAnalysis(result) && !removed) {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "memory-result-link";
        button.textContent = title || plugin;
        button.setAttribute("aria-label", `Open ${button.textContent}`);
        button.dataset.memoryResult = result.recorded_path || String(result.analysis_index);
        button.addEventListener("click", () => openResult(result));
        output.append(button);
      } else output.textContent = title || plugin;
      const state = document.createElement("span");
      state.className = "memory-result-status";
      state.dataset.state = removed ? "removed" : partialOutcomes.has(status) ? "issue" : status;
      state.textContent = removed ? "Removed" : memoryJournal.label(status);
      row.insertCell().append(state);
      row.insertCell().textContent = count ?? "";
      const details = row.insertCell();
      details.textContent = [error, removed && `Removed ${removed}`].filter(Boolean).join(" · ");
      details.title = details.textContent;
      const download = row.insertCell();
      if (result.file && plugin && !removed) {
        const link = document.createElement("a");
        const attempt = Number.isSafeInteger(result.attempt) ? `?attempt=${result.attempt}` : "";
        link.href = url(`${endpoint()}/runs/${encodeURIComponent(runId)}/results/${encodeURIComponent(plugin)}/download${attempt}`);
        link.textContent = "Download CSV";
        link.setAttribute("aria-label", `Download CSV for ${title || plugin}`);
        download.append(link);
      }
    }
    $("memory-result-tools").hidden = !results.length;
    $("memory-results").hidden = !visible.length;
    $("memory-result-count").textContent = `${visible.length} of ${results.length} results`;
    const empty = $("memory-result-empty");
    empty.hidden = !run || Boolean(visible.length);
    empty.textContent = results.length ? "No plugin results match these filters."
      : "This run has no published plugin results yet.";
    if (focused !== undefined) focusResult(focused);
  }

  function focusResult(resultKey) {
    const button = [...$("memory-result-rows").querySelectorAll("[data-memory-result]")]
      .find(control => control.dataset.memoryResult === resultKey);
    if (button && !$("memory-investigate-view").hidden) button.focus({ preventScroll: true });
    else $("memory-investigate").focus({ preventScroll: true });
  }

  function setCase(id) {
    if (caseId === id) return;
    caseId = id;
    snapshot = undefined;
    sourceId = runId = openedResult = undefined;
    workspaceTab = "memory-investigate";
    exploreEvidence = false;
    $("memory-result-filter").value = $("memory-result-scope").value = "";
    $("memory-image-menu").open = false;
    $("memory-files-all").checked = false;
    $("memory-statistics").open = false;
    archiveIds.clear();
    archiveWorkflow.reset();
    revision++;
    opening++;
    clearTimeout(poll);
    $("memory-image-modal").classList.remove("show");
    $("memory-run-modal").classList.remove("show");
    $("memory-symbol-modal").classList.remove("show");
    memoryJournal.close();
    $("memory-remove-source-modal").classList.remove("show");
    $("memory-label-modal").classList.remove("show");
    sourceRemoval = sourceLabel = undefined;
    memoryIndicators.reset();
    $("memory-yara-library-modal").classList.remove("show");
    configuration = exploreRequest = symbolRequest = ruleLibrary = undefined;
    render();
    renderActiveOperations();
  }

  async function refresh() {
    if (!caseId) return;
    clearTimeout(poll);
    const request = ++revision;
    try {
      const details = await api(endpoint());
      if (request !== revision || caseId !== state.openCase?.id) return;
      snapshot = details;
      render();
      if (workspaceTab === "memory-explore"
          && (exploreRequest?.runId !== runId || exploreRequest?.sourceId !== sourceId)) {
        loadExplore(exploreRequest?.mode || "source");
      }
      if (symbolRequest) renderSymbols();
      renderActiveOperations();
    } catch (error) {
      if (request === revision && caseId === state.openCase?.id) $("memory-status").textContent = error.message;
    } finally {
      if (request === revision && snapshot?.runs?.some(run => pending.has(run.status))) poll = setTimeout(refresh, 1200);
    }
  }

  function enter(id) {
    setCase(id);
    if (openedResult && !gridVisible()) openResult(openedResult);
    refresh();
  }

  async function openResult(result) {
    const owner = caseId;
    const request = ++opening;
    const current = () => active() && request === opening && owner === state.openCase?.id && owner === caseId;
    const findAnalysis = () => state.openCase?.analyses.find(item => !item.unavailable_destination && matchesAnalysis(result, item));
    try {
      let analysis = findAnalysis();
      if (!analysis) {
        await openCase(owner, result.recorded_path || result.analysis_index, false, undefined, true);
        analysis = findAnalysis();
      }
      if (!current()) return;
      if (!analysis) throw new Error("This result's analysis is unavailable in the case.");
      const gridLoaded = analysis.index === state.analysis && state.payload
        && state.columnContext === gridSourceKey();
      if ((!gridLoaded && !await selectReviewAnalysis(analysis.index)) || !current()) return;
      openedResult = result;
      workspaceTab = "memory-investigate";
      render();
      $("analysis-view").focus();
    } catch (error) {
      if (current()) $("memory-status").textContent = error.message;
    }
  }

  function timelinePaths(run) {
    return (run?.results || []).filter(result =>
      (result.operation || run.operation) === "timeline" && result.recorded_path && !result.removed_at
    ).map(result => result.recorded_path);
  }

  async function openRunTimeline() {
    const paths = new Set(timelinePaths(currentRun()));
    if (!paths.size || timelineOpening) return;
    const scope = timelineOpening = { caseId, runId };
    const current = () => scope === timelineOpening && active() && state.openCase?.id === scope.caseId && runId === scope.runId;
    const scopedIndices = () => new Set(state.openCase.analyses.filter(item => paths.has(item.recorded_path)
      && !item.unavailable_destination).map(item => item.index));
    $("memory-open-timeline").disabled = true;
    try {
      if (scopedIndices().size < paths.size) await openCase(scope.caseId, null, false, undefined, true);
      if (!current()) return;
      const indices = scopedIndices();
      if (indices.size !== paths.size) throw new Error("Some Timeline results are unavailable in the case.");
      const dates = timelineState.dates;
      resetTimeline();
      timelineState.dates = dates;
      if (!await loadTimeline(true) || !current()) return;
      const sources = timelineState.payload.sources;
      const lanes = sources.filter(item => indices.has(item.analysis_index));
      if (!lanes.length) throw new Error("The run's published results are absent from this Timeline.");
      timelineState.hidden = new Set(sources.filter(item => !indices.has(item.analysis_index)).map(item => item.id));
      if (!await loadTimeline(true) || !current()) return;
      $("timeline-lane").value = lanes.length === 1 ? String(lanes[0].id) : "";
      showTab("timeline");
      say(`${lanes.length} ${lanes.length === 1 ? "lane" : "lanes"} from this memory run`);
    } catch (error) {
      if (current()) say(error.message, true);
    } finally {
      if (timelineOpening === scope) {
        timelineOpening = undefined;
        $("memory-open-timeline").disabled = false;
      }
    }
  }

  async function renderStatistics(retry = false) {
    const section = $("memory-statistics"), grid = $("memory-statistics-grid");
    const status = $("memory-statistics-status"), button = $("memory-statistics-retry");
    const rows = $("memory-statistics-rows"), owner = caseId, image = currentSource()?.id;
    section.hidden = !image || $("memory-investigate-view").hidden;
    if (statisticsRequest && (statisticsRequest.owner !== owner || statisticsRequest.image !== image)) {
      statisticsRequest.controller.abort();
      statisticsRequest = undefined;
      grid.hidden = button.hidden = true;
      rows.replaceChildren();
      status.textContent = "";
    }
    if (section.hidden || !section.open || !active()) return;
    const version = JSON.stringify(runs().map(run => [run.id, run.updated, run.results?.length, run.removed_at]));
    if (!retry && statisticsRequest?.version === version) return;
    statisticsRequest?.controller.abort();
    const request = statisticsRequest = { owner, image, version, controller: new AbortController() };
    const current = () => statisticsRequest === request && state.openCase?.id === owner && sourceId === image;
    grid.hidden = button.hidden = true;
    status.textContent = "Reading plugin statistics…";
    rows.replaceChildren();
    try {
      const statistics = await apiAbortable(`${endpoint(owner)}/sources/${encodeURIComponent(image)}/statistics`, request.controller.signal);
      if (!current()) return;
      if (statistics.source_id !== image) throw new Error("The statistics do not match the selected image.");
      if (!statistics.plugin_count) {
        status.textContent = "No plugin results for this image.";
        return;
      }
      for (const category of [{ ...statistics, name: "Total" }, ...statistics.categories]) {
        const row = rows.insertRow();
        const name = document.createElement("th");
        name.scope = "row";
        name.textContent = category.name;
        row.append(name);
        const { complete, empty, partial = 0, error, timeout } = category.statuses;
        for (const count of [category.plugin_count, complete, empty, partial, error, timeout, category.row_count]) {
          row.insertCell().textContent = count.toLocaleString();
        }
      }
      status.textContent = "";
      grid.hidden = false;
    } catch (error) {
      if (!current()) return;
      status.textContent = error.message;
      button.hidden = false;
    }
  }

  function renderFiles(run) {
    const inventory = runs().filter(item => !item.removed_at).flatMap(item =>
      (item.files || []).filter(file => !file.removed_at).map(file => ({ run: item, file })),
    );
    const section = $("memory-files");
    section.hidden = workspaceTab !== "memory-files-tab" || !currentSource() || gridVisible();
    if (section.hidden) return;
    const files = $("memory-files-all").checked ? inventory : inventory.filter(entry => entry.run.id === run?.id);
    const bytes = files.reduce((size, { file }) => size + (file.size ?? 0), 0);
    const count = files.length;
    const total = `${count.toLocaleString()} ${count === 1 ? "file" : "files"} · `
      + `${bytes.toLocaleString()} ${bytes === 1 ? "byte" : "bytes"}`;
    const summary = $("memory-files-total");
    if (summary.textContent !== total) summary.textContent = total;
    const rows = $("memory-file-rows");
    rows.replaceChildren();
    if (!files.length) {
      const empty = rows.insertRow().insertCell();
      empty.colSpan = 6;
      empty.className = "cellnull";
      empty.textContent = "No extracted files in this run.";
    }
    for (const { run: producer, file } of files) {
      const row = rows.insertRow();
      const name = file.name || String(file.file || "").split("/").at(-1);
      const link = document.createElement("a");
      link.textContent = name;
      link.href = url(`${endpoint()}/runs/${encodeURIComponent(producer.id)}/files/${encodeURIComponent(file.id)}`);
      row.insertCell().append(link);
      row.insertCell().textContent = file.size ?? "";
      const digest = row.insertCell();
      digest.textContent = digest.title = file.sha256 || "";
      const analysis = row.insertCell();
      const result = producer.results?.find(item => item.plugin_id === file.plugin_id && item.attempt === file.attempt);
      analysis.textContent = result?.title || file.plugin_id || "";
      analysis.title = [analysis.textContent, `Run ${producer.id}`].filter(Boolean).join(" · ");
      const generated = row.insertCell();
      const published = producer.events?.find(event => event.plugin_id === file.plugin_id)?.time;
      const date = published || producer.created;
      if (date) {
        const time = document.createElement("time");
        time.dateTime = date;
        time.textContent = date.slice(0, 19).replace("T", " ");
        time.title = published ? "Publication time (UTC)" : "Run creation time (UTC)";
        generated.append(time);
      }
      const actions = row.insertCell();
      if (file.id && removable.has(producer.status)) {
        const remove = document.createElement("button");
        remove.type = "button";
        remove.className = "btn";
        remove.textContent = "Remove…";
        remove.setAttribute("aria-label", `Remove extracted file ${name}`);
        remove.disabled = removing.has(`${caseId}:${producer.id}/${file.id}`);
        remove.onclick = () => removeRunOutput(producer, file, name);
        actions.append(remove);
      }
    }
  }

  async function removeRunOutput(run, file, name) {
    const owner = caseId;
    const key = `${owner}:${run.id}${file ? `/${file.id}` : ""}`;
    if (removing.has(key)) return;
    const question = file ? `Remove the extracted copy ${name} from this case?` : "Clear the published results from this YARA scan?";
    if (!window.confirm(question)) return;
    removing.add(key);
    render();
    const target = `${endpoint(owner)}/runs/${encodeURIComponent(run.id)}`;
    try {
      await apiDelete(file ? `${target}/files/${encodeURIComponent(file.id)}` : target);
      if (caseId !== owner) return;
      if (!file) {
        if (runId === run.id) {
          workspaceTab = "memory-investigate";
          resetRunView();
        }
        await openCase(owner, null, false, undefined, true);
      }
      await refresh();
      if (caseId === owner) say(file ? "Extracted file removed. The run receipt was kept." : "YARA results cleared. The run receipt was kept.");
    } catch (error) {
      if (caseId === owner) say(error.message, true);
    } finally {
      removing.delete(key);
      if (caseId === owner) render();
    }
  }

  function openSourceLabel() {
    const source = currentSource();
    if (!source || sourceLabel?.busy) return;
    sourceLabel = { owner: caseId, id: source.id, busy: false };
    $("memory-label-origin").textContent = `Acquisition: ${source.name}`;
    $("memory-label-value").value = source.label || "";
    $("memory-label-status").textContent = "";
    $("memory-label-save").disabled = false;
    $("memory-label-modal").classList.add("show");
  }

  async function saveSourceLabel(event) {
    event.preventDefault();
    const request = sourceLabel;
    if (!request || request.busy || request.owner !== caseId || request.id !== sourceId) return;
    const save = $("memory-label-save"), status = $("memory-label-status");
    const label = $("memory-label-value").value.trim() || null;
    save.disabled = request.busy = $("memory-edit-label").disabled = true;
    status.textContent = "Saving image label…";
    try {
      await apiPatch(`${endpoint(request.owner)}/sources/${encodeURIComponent(request.id)}`, { label });
      if (sourceLabel !== request) return;
      $("memory-label-modal").classList.remove("show");
      await refresh();
    } catch (error) {
      if (sourceLabel === request) status.textContent = error.message;
    } finally {
      request.busy = false;
      if (sourceLabel === request) {
        save.disabled = false;
        $("memory-edit-label").disabled = !currentSource();
      }
    }
  }

  function confirmSourceRemoval() {
    const source = currentSource();
    if (!source || sourceRemoval?.busy) return;
    sourceRemoval = { owner: caseId, source };
    $("memory-remove-source-question").textContent = `Remove the case copy of ${source.name}?`;
    $("memory-remove-source-status").textContent = "";
    $("memory-remove-source-confirm").disabled = false;
    $("memory-remove-source-modal").classList.add("show");
  }

  async function removeSource() {
    const request = sourceRemoval;
    if (!request || request.busy || caseId !== request.owner || currentSource()?.id !== request.source.id) return;
    const confirm = $("memory-remove-source-confirm");
    const dialog = $("memory-remove-source-modal");
    const status = $("memory-remove-source-status");
    request.busy = true;
    confirm.disabled = true;
    status.textContent = "Removing the case copy…";
    try {
      await apiDelete(`${endpoint(request.owner)}/sources/${encodeURIComponent(request.source.id)}`);
      if (caseId !== request.owner) return;
      if (sourceId === request.source.id) {
        sourceId = runId = undefined;
        workspaceTab = "memory-investigate";
        resetRunView();
      }
      archiveIds.delete(request.source.id);
      if (sourceRemoval === request) dialog.classList.remove("show");
      await refresh();
      if (caseId === request.owner) say(`${request.source.name} removed from the case.`);
    } catch (error) {
      if (sourceRemoval === request) status.textContent = error.message;
    } finally {
      request.busy = false;
      if (sourceRemoval === request) {
        confirm.disabled = false;
        $("memory-remove-source").disabled = !currentSource();
      }
    }
  }

  function resultReference() {
    const evidence = currentAnalysis()?.source_info?.memory;
    if (evidence?.source?.id && evidence.run_id && evidence.plugin_id) {
      return { sourceId: evidence.source.id, sourceName: evidence.source.name,
        runId: evidence.run_id, pluginId: evidence.plugin_id, attempt: evidence.attempt };
    }
    if (gridVisible() && openedResult?.plugin_id) {
      return { sourceId, sourceName: currentSource()?.name, runId, pluginId: openedResult.plugin_id, attempt: openedResult.attempt };
    }
    return null;
  }

  function selectWorkspaceTab(id) {
    if ($(id).disabled) return;
    if (id === workspaceTab && !openedResult && id !== "memory-explore") return;
    const previous = openedResult;
    opening++;
    openedResult = undefined;
    workspaceTab = id;
    if (id === "memory-explore" && !exploreRequest) {
      loadExplore("source");
      return;
    }
    render();
    if (id === "memory-investigate" && previous) {
      focusResult(previous.recorded_path || String(previous.analysis_index));
    }
  }

  async function loadExplore(mode) {
    const run = currentRun();
    if (!run) return;
    workspaceTab = "memory-explore";
    const request = exploreRequest = { caseId, runId: run.id, sourceId, sourceSha: currentSource()?.sha256, mode };
    const current = () => exploreRequest === request && state.openCase?.id === request.caseId
      && runId === request.runId && sourceId === request.sourceId;
    openedResult = undefined;
    render();
    memoryExplore.setScope(mode, next => { if (current()) loadExplore(next); });
    memoryExplore.clear("Reading process relationships…");
    memoryExploreRecords.configure(
      `${endpoint(request.caseId)}/runs/${encodeURIComponent(run.id)}/explore/records?scope=${mode}`,
      reference => exploreReference(request, reference),
      target => openExploreSource(request, target, current),
    );
    try {
      const graph = await api(`${endpoint(request.caseId)}/runs/${encodeURIComponent(run.id)}/explore?scope=${mode}`);
      if (!current()) return;
      memoryExplore.show(graph, reference => exploreReference(request, reference),
        target => openExploreSource(request, target, current));
    } catch (error) {
      if (current()) memoryExplore.clear(error.message);
    }
  }

  function exploreReference(scope, reference) {
    if ((reference.case_id && reference.case_id !== scope.caseId)
      || (reference.source_id && reference.source_id !== scope.sourceId)) return null;
    const acrossRuns = reference.run_id !== scope.runId;
    if (acrossRuns && (scope.mode !== "source" || reference.case_id !== scope.caseId
      || reference.source_id !== scope.sourceId || !reference.run_id || !reference.recorded_path
      || !Number.isSafeInteger(reference.attempt) || reference.attempt < 1 || !scope.sourceSha)) return null;
    const owner = (snapshot?.runs || []).find(run => run.id === reference.run_id);
    if (owner && (owner.source_id !== scope.sourceId || owner.removed_at
      || (owner.source?.sha256 && owner.source.sha256 !== scope.sourceSha))) return null;
    const rowId = reference.row_id ?? (Number.isSafeInteger(reference.row) ? reference.row + 1 : null);
    if (!Number.isSafeInteger(rowId) || rowId < 1) return null;
    const candidates = owner?.results?.filter(item => item.plugin_id === reference.plugin && item.recorded_path
      && !item.removed_at
      && (reference.attempt == null || item.attempt === reference.attempt)
      && (!reference.recorded_path || item.recorded_path === reference.recorded_path)
      && (!Number.isSafeInteger(item.row_count) || rowId <= item.row_count));
    // A verified graph may reference a result published since the last listing refresh.
    const sameEvidence = reference.case_id === scope.caseId && reference.source_id === scope.sourceId;
    const recordedPath = candidates?.length === 1 ? candidates[0].recorded_path
      : sameEvidence && reference.recorded_path;
    return recordedPath ? { recordedPath, rowId, plugin: reference.plugin, acrossRuns,
      runId: reference.run_id, attempt: reference.attempt } : null;
  }

  async function openExploreSource(scope, target, current) {
    if (!active() || workspaceTab !== "memory-explore" || !current()) return;
    const navigation = ++opening;
    const pending = () => navigation === opening && current();
    const find = () => state.openCase?.analyses.find(item => {
      if (item.recorded_path !== target.recordedPath || item.unavailable_destination) return false;
      if (!target.acrossRuns) return true;
      const lineage = item.source_info?.memory;
      return lineage?.source?.id === scope.sourceId && lineage.source.sha256 === scope.sourceSha
        && lineage.run_id === target.runId && lineage.attempt === target.attempt && lineage.plugin_id === target.plugin;
    });
    try {
      if (!find()) {
        const refreshPath = target.acrossRuns ? currentAnalysis()?.recorded_path : target.recordedPath;
        await openCase(scope.caseId, refreshPath, false, undefined, true);
      }
      if (!pending() || !active() || workspaceTab !== "memory-explore") return;
      const analysis = find();
      if (!analysis) throw new Error("This process source no longer has a published grid in the case.");
      const proof = verifiedSource(scope.caseId, analysis.index, target.rowId, target.recordedPath);
      const row = await openGridRecord(analysis.index, target.rowId, "Memory Explore", {
        ...proof, current: () => pending() && proof.current(),
      });
      if (row && pending()) {
        exploreEvidence = true;
        syncGrid();
      }
    } catch (error) {
      if (current()) say(error.message, true);
    }
  }

  function renderJobs(list) {
    const jobs = (snapshot?.runs || []).filter(run => pending.has(run.status) || resumable.has(run.status));
    const mounted = new Map([...list.querySelectorAll("[data-memory-job]")].map(node => [node.dataset.memoryJob, node]));
    for (const run of jobs) {
      let button = mounted.get(run.id);
      if (!button) {
        button = document.createElement("button");
        button.type = "button";
        button.className = "btn";
        button.dataset.memoryJob = run.id;
        button.addEventListener("click", () => {
          closeModals();
          sourceId = run.source_id;
          runId = run.id;
          openedResult = undefined;
          render();
          showTab("memory");
        });
        list.append(button);
      }
      const source = snapshot.sources?.find(item => item.id === run.source_id);
      button.textContent = `${state.openCase?.name || "Case"} — Memory: ${source?.name || run.operation} · ${run.status}`;
      mounted.delete(run.id);
    }
    mounted.forEach(button => button.remove());
    const transfer = currentTransfer();
    let imageJob = list.querySelector("[data-memory-upload]");
    if (transfer) {
      if (!imageJob) {
        imageJob = document.createElement("button");
        imageJob.type = "button";
        imageJob.className = "btn";
        imageJob.dataset.memoryUpload = "";
        imageJob.onclick = () => {
          closeModals();
          openAdd();
        };
        list.append(imageJob);
      }
      imageJob.textContent = `${state.openCase?.name || "Case"} — Memory import: ${transfer.name} · ${transfer.message}`;
    } else imageJob?.remove();
    return jobs.length + Number(Boolean(transfer));
  }

  function renderTransfer(request) {
    if (imageRequest !== request || caseId !== request.id) return;
    const progress = $("memory-image-progress");
    progress.hidden = !request.busy && !request.retry;
    if (Number.isFinite(request.offset) && request.size > 0) {
      progress.max = request.size;
      progress.value = request.offset;
    } else progress.removeAttribute("value");
    $("memory-image-note").textContent = request.message;
    $("memory-image-fields").disabled = request.busy;
    $("memory-image-submit").disabled = request.busy;
    $("memory-image-submit").textContent = request.retry ? "Resume upload" : "Add image";
    $("memory-image-pause").hidden = !request.busy || !request.chunked || request.verifying;
    $("memory-image-pause").disabled = Boolean(request.pause);
    $("memory-image-close").textContent = request.busy || request.retry ? "Hide" : "Close";
    $("memory-add").textContent = currentTransfer() ? "Image import…" : "Add image…";
    renderActiveOperations();
  }

  async function openAdd(source = "") {
    const id = state.openCase?.id;
    if (!id) { say("Open a case before importing", true); return; }
    const dialog = $("memory-image-modal");
    closeMenus();
    if (currentTransfer()) { dialog.classList.add("show"); return; }
    const request = imageRequest = { id, busy: false, message: "Choose a local file or a path Host can read." };
    $("memory-image-file").value = "";
    $("memory-image-path").value = source;
    $("memory-image-digest").value = "";
    $("memory-image-digest").disabled = Boolean(source);
    $("memory-image-browse-archive").checked = false;
    $("memory-remote-row").hidden = true;
    $("memory-remote-fields").hidden = true;
    $("memory-remote-key").value = $("memory-remote-version").value = "";
    $("memory-remote-connector").replaceChildren(new Option("Choose a connector…", ""));
    $("memory-image-os").value = state.openCase.os === "linux" ? "linux" : "windows";
    renderTransfer(request);
    const destination = $("memory-image-destination");
    destination.replaceChildren(new Option("Case storage", ""));
    dialog.classList.add("show");
    try {
      const [storage, remote] = await Promise.allSettled([
        api(`/api/cases/${id}/import-destinations`), api(`${endpoint(id)}/remote-connectors`),
      ]);
      if (imageRequest !== request || request.busy || !dialog.classList.contains("show")) return;
      const connectors = remote.value?.connectors || [];
      if (connectors.length) {
        $("memory-remote-connector").append(...connectors.map(connector => new Option(connector.id, connector.id)));
        $("memory-remote-row").hidden = false;
      }
      if (storage.status === "rejected") throw storage.reason;
      const destinations = storage.value;
      if (destinations.length) destination.replaceChildren(...destinations.map(item => {
        const option = new Option(item.available ? item.name : `${item.name} (${item.reason || "unavailable"})`, item.id);
        option.disabled = !item.available;
        option.title = item.path;
        return option;
      }));
    } catch (error) {
      if (imageRequest === request) $("memory-image-note").textContent = error.message;
    }
  }

  async function sendChunks(file, path, { os, destination, sha256 }, progress) {
    const key = JSON.stringify([path, os, destination, file.name, file.size, sha256]);
    const storageKey = `fireblade.memory-upload:${key}`;
    const receipts = uploadReceipts.get(file) || new Map();
    uploadReceipts.set(file, receipts);
    const savedId = receipts.get(key) || (sha256 && browserPreferences.getItem(storageKey));
    let upload;
    if (savedId) {
      try { upload = await api(`${path}/uploads/${encodeURIComponent(savedId)}`); }
      catch (error) { if (error.status !== 404) throw error; }
    }
    if (!upload) {
      upload = await apiPost(`${path}/uploads`, {
        name: file.name, size: file.size, os, destination, ...(sha256 ? { sha256 } : {}),
      });
      receipts.set(key, upload.id);
      if (sha256) browserPreferences.setItem(storageKey, upload.id);
    }
    const uploadPath = `${path}/uploads/${encodeURIComponent(upload.id)}`;
    for (let retries = 0; upload.offset < file.size;) {
      const offset = upload.offset;
      const end = Math.min(file.size, offset + chunkSize);
      if (!progress(offset)) return null;
      try {
        upload = await api(`${uploadPath}/chunks/${offset}`, {
          method: "PUT", headers: binaryHeaders, body: file.slice(offset, end),
        });
        if (upload.offset !== end) throw new Error("Host returned an unexpected upload offset.");
        retries = 0;
      } catch (error) {
        if (retries++ || (error.status && error.status !== 409 && error.status < 500)) throw error;
        upload = await api(uploadPath);
        if (upload.offset < offset || upload.offset > file.size) throw error;
      }
    }
    if (!progress(file.size, true)) return null;
    const source = upload.source || await apiPost(`${uploadPath}/complete`, {});
    receipts.delete(key);
    if (sha256) browserPreferences.removeItem(storageKey);
    return source;
  }

  async function addImage(event) {
    event.preventDefault();
    const request = imageRequest;
    const dialog = $("memory-image-modal");
    if (!request || request.busy) return;
    const file = $("memory-image-file").files[0];
    const source = $("memory-image-path").value.trim();
    const os = $("memory-image-os").value;
    const destination = $("memory-image-destination").value;
    const browseArchive = $("memory-image-browse-archive").checked;
    const sha256 = $("memory-image-digest").value.trim().toLowerCase();
    const connector = $("memory-remote-connector").value;
    const key = $("memory-remote-key").value;
    const version = $("memory-remote-version").value.trim();
    const note = $("memory-image-note");
    if (connector && !key.trim()) { note.textContent = "Enter the object key for the remote image."; return; }
    if (!file && !source && !connector) { note.textContent = "Choose a memory image first."; return; }
    const chunked = Boolean(file && (file.size > chunkSize || sha256));
    const offset = chunked ? request.retry ? request.offset : 0 : undefined;
    Object.assign(request, { busy: true, retry: false, pause: false, verifying: false, chunked,
      name: file?.name || source || key, size: file?.size, offset,
      message: "Adding and verifying the image…" });
    renderTransfer(request);
    const path = endpoint(request.id);
    try {
      let result;
      if (chunked) {
        result = await sendChunks(file, path, { os, destination, sha256 }, (offset, verifying = false) => {
          request.offset = offset;
          const confirmed = `${offset.toLocaleString()} of ${file.size.toLocaleString()} bytes confirmed`;
          request.verifying = verifying && !request.pause;
          request.message = request.pause ? `Upload paused · ${confirmed}` :
            verifying ? "Verifying the complete image…" : `Uploading image · ${confirmed}`;
          renderTransfer(request);
          return !request.pause;
        });
        if (!result) { request.retry = true; return; }
      } else if (file) {
        result = await api(`${path}/sources?${new URLSearchParams({ name: file.name, os, destination })}`, {
          method: "POST", headers: binaryHeaders, body: file,
        });
      } else if (connector) {
        result = await apiPost(`${path}/sources/remote`, {
          connector_id: connector, key, os, destination, ...(version ? { version_id: version } : {}),
        });
      } else {
        result = await apiPost(`${path}/sources/attach`, { source, os, destination });
      }
      if (imageRequest !== request || state.openCase?.id !== request.id) {
        rememberMessage(`Memory image ${result.name || ""} added to its case.`);
        return;
      }
      setCase(request.id);
      sourceId = result.id;
      runId = openedResult = undefined;
      const browse = browseArchive || isArchive(result);
      if (browse) archiveIds.add(result.id);
      if (dialog.classList.contains("show")) {
        dialog.classList.remove("show");
        showTab("memory");
        if (browse) archiveWorkflow.open(request.id, result, { os, storage: destination });
      } else refresh();
    } catch (error) {
      request.verifying = false;
      request.retry = chunked;
      request.message = error.message;
    } finally {
      request.busy = false;
      renderTransfer(request);
    }
  }

  function renderSymbols() {
    const rows = $("memory-symbol-rows");
    rows.replaceChildren();
    for (const symbol of snapshot?.symbols || []) {
      const row = rows.insertRow();
      for (const value of [symbol.name, symbol.os, symbol.sha256]) {
        const cell = row.insertCell();
        cell.textContent = cell.title = value || "";
      }
      if (symbol.archive) row.cells[0].title = `${symbol.archive.member}\nPackage SHA-256 ${symbol.archive.sha256}`;
      const actions = row.insertCell();
      if (!symbol.id) continue;
      const button = document.createElement("button");
      button.type = "button";
      button.className = "btn";
      button.textContent = "Remove…";
      button.setAttribute("aria-label", `Remove symbols ${symbol.name}`);
      button.disabled = Boolean(symbolRequest?.busy);
      button.onclick = () => removeSymbols(symbol);
      actions.append(button);
    }
  }

  async function removeSymbols(symbol) {
    const request = symbolRequest;
    if (!request || request.busy || !window.confirm(`Remove ${symbol.name} from this case's symbol files?`)) return;
    request.busy = true;
    const status = $("memory-symbol-status"), submit = $("memory-symbol-submit");
    submit.disabled = true;
    renderSymbols();
    try {
      await apiDelete(`${endpoint(request.caseId)}/symbols/${encodeURIComponent(symbol.id)}`);
      if (symbolRequest !== request) return;
      await refresh();
      if (symbolRequest === request) status.textContent = "Symbols removed.";
    } catch (error) {
      if (symbolRequest === request) status.textContent = error.message;
    } finally {
      request.busy = false;
      if (symbolRequest === request) {
        submit.disabled = false;
        renderSymbols();
      }
    }
  }

  function showSymbolPackageFields({ reset = false } = {}) {
    const file = $("memory-symbol-file").files[0];
    const isZip = /\.zip$/i.test(file?.name || "");
    const sha = $("memory-symbol-sha"), member = $("memory-symbol-member");
    const busy = Boolean(symbolRequest?.busy);
    if (reset) {
      member.replaceChildren();
      $("memory-symbol-status").textContent = "";
    }
    $("memory-symbol-sha-row").hidden = !isZip;
    $("memory-symbol-member-row").hidden = !isZip || !member.options.length;
    sha.disabled = !isZip || busy;
    member.disabled = $("memory-symbol-member-row").hidden || busy;
    $("memory-symbol-file").disabled = $("memory-symbol-os").disabled = busy;
  }

  function openSymbols() {
    if (!caseId) return;
    const run = currentRun();
    const needsSymbols = run?.status === "needs_symbols";
    const requirement = $("memory-symbol-requirement"), kernel = $("memory-symbol-kernel");
    const resolution = run?.symbol_resolution;
    requirement.textContent = needsSymbols ? resolution?.message || run.error || "" : "";
    requirement.hidden = !requirement.textContent;
    const hint = needsSymbols && resolution?.hint;
    kernel.textContent = hint?.kind === "windows-pdb" && hint.database && hint.guid && Number.isInteger(hint.age)
      ? `Windows kernel PDB · ${hint.database} · GUID ${hint.guid} · age ${hint.age}` : "";
    kernel.hidden = !kernel.textContent;
    $("memory-symbol-guidance").textContent = needsSymbols
      ? "Choose a matching Volatility ISF or ZIP symbol package, then resume this run."
      : "Choose a Volatility ISF or a ZIP symbol package matching the image's kernel.";
    symbolRequest = { caseId, busy: false };
    $("memory-symbol-os").value = currentSource()?.os || "windows";
    $("memory-symbol-file").value = "";
    $("memory-symbol-sha").value = "";
    $("memory-symbol-submit").disabled = false;
    $("memory-symbol-status").textContent = "";
    showSymbolPackageFields({ reset: true });
    renderSymbols();
    $("memory-symbol-modal").classList.add("show");
  }

  async function addSymbols(event) {
    event.preventDefault();
    const request = symbolRequest;
    if (!request || request.busy) return;
    const note = $("memory-symbol-status");
    const file = $("memory-symbol-file").files[0];
    if (!file) { note.textContent = "Choose a symbol file first."; return; }
    const isZip = /\.zip$/i.test(file.name);
    const member = $("memory-symbol-member");
    const params = new URLSearchParams({ os: $("memory-symbol-os").value });
    if (isZip) {
      params.set("sha256", $("memory-symbol-sha").value.toLowerCase());
      if (member.value) params.set("member", member.value);
    } else params.set("name", file.name);
    request.busy = true;
    $("memory-symbol-submit").disabled = true;
    showSymbolPackageFields();
    note.textContent = isZip ? "Verifying the symbol package…" : "Adding symbols…";
    let chooseMember = false;
    try {
      const route = isZip ? "symbols/package" : "symbols";
      const result = await api(`${endpoint(request.caseId)}/${route}?${params}`, {
        method: "POST", headers: { "Content-Type": "application/octet-stream" }, body: file,
      });
      if (symbolRequest !== request) {
        if (caseId === request.caseId && result?.id) await refresh();
        return;
      }
      if (isZip && result?.members?.length) {
        member.replaceChildren(new Option("Choose a symbol file…", ""),
          ...result.members.map(item => new Option(item.name, item.id)));
        note.textContent = "Package verified. Choose a symbol file to add.";
        chooseMember = true;
        return;
      }
      $("memory-symbol-file").value = "";
      $("memory-symbol-sha").value = "";
      showSymbolPackageFields({ reset: true });
      note.textContent = currentRun()?.status === "needs_symbols"
        ? "Symbols added. Resume this run to use them." : "Symbols added. Start a new run to use them.";
      await refresh();
    } catch (error) {
      if (symbolRequest === request) note.textContent = error.message;
    } finally {
      request.busy = false;
      if (symbolRequest === request) {
        $("memory-symbol-submit").disabled = false;
        showSymbolPackageFields();
        if (chooseMember && $("memory-symbol-modal").classList.contains("show")) member.focus();
      }
    }
  }

  function parameterField(key, schema, value) {
    const label = document.createElement("label");
    const row = document.createElement("div");
    row.className = "row";
    const choices = Array.isArray(schema.enum) ? schema.enum : null;
    const input = document.createElement(choices ? "select" : "input");
    if (choices) input.append(new Option("Default", ""), ...choices.map(choice => new Option(choice, choice)));
    else input.type = schema.format === "address" ? "text" : { boolean: "checkbox", integer: "number", number: "number" }[schema.type] || "text";
    if (schema.format === "address") input.placeholder = schema.type === "array" ? "Comma-separated decimal or hex addresses" : "Decimal or 0x…";
    else if (schema.type === "array") input.placeholder = "Separate values with commas";
    if (schema.type === "number") input.step = "any";
    if (schema.description) input.title = schema.description;
    if (input.type === "checkbox") input.checked = value ?? schema.default ?? false;
    else input.value = Array.isArray(value) ? value.join(", ") : value ?? "";
    input.disabled = true;
    input.required = schema.required === true && input.type !== "checkbox";
    label.textContent = schema.title || key;
    label.append(input);
    row.append(label);
    return { row, input };
  }

  function selectablePlugins() {
    return configuration?.entries.filter(({ checkbox }) => !checkbox.disabled) || [];
  }

  function updatePluginSelection() {
    const button = $("memory-plugin-select-all");
    const entries = selectablePlugins();
    button.hidden = $("memory-run-operation").value !== "plugins";
    button.disabled = !entries.length;
    button.textContent = entries.length && entries.every(({ checkbox }) => checkbox.checked)
      ? "Clear selection" : "Select all";
  }

  function togglePluginSelection() {
    if ($("memory-run-operation").value !== "plugins") return;
    const entries = selectablePlugins();
    const selected = entries.some(({ checkbox }) => !checkbox.checked);
    for (const { checkbox, toggleParameters } of entries) {
      checkbox.checked = selected;
      toggleParameters();
    }
    updatePluginSelection();
  }

  function renderCatalog(plugins, configured = []) {
    const container = $("memory-plugin-catalog");
    container.replaceChildren();
    configuration.entries = [];
    for (const plugin of plugins) {
      const item = document.createElement("div");
      item.className = "memory-plugin";
      item.dataset.search = `${plugin.title} ${plugin.id} ${plugin.category}`.toLowerCase();
      const label = document.createElement("label");
      const checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.disabled = plugin.available === false;
      if (plugin.description || plugin.reason) item.title = plugin.reason || plugin.description;
      checkbox.setAttribute("aria-label", plugin.title || plugin.id);
      const values = configured.find(entry => entry.id === plugin.id)?.parameters;
      checkbox.checked = Boolean(values) && !checkbox.disabled;
      const category = document.createElement("span");
      category.textContent = plugin.category || "";
      label.append(checkbox, plugin.title || plugin.id, category);
      item.append(label);
      const fields = document.createElement("div");
      fields.className = "memory-plugin-parameters";
      const parameters = Object.entries(plugin.parameters || {}).map(([key, schema]) => {
        const { row, input } = parameterField(key, schema, values?.[key]);
        fields.append(row);
        return { key, schema, input };
      });
      const toggleParameters = () => {
        fields.hidden = !checkbox.checked || !parameters.length;
        for (const parameter of parameters) parameter.input.disabled = !checkbox.checked;
      };
      checkbox.addEventListener("change", () => {
        toggleParameters();
        updatePluginSelection();
      });
      toggleParameters();
      item.append(fields);
      container.append(item);
      configuration.entries.push({ plugin, checkbox, parameters, toggleParameters });
    }
    updatePluginSelection();
  }

  async function openConfiguration(repeat, onlyIncomplete = false) {
    const source = currentSource();
    if (!source || isArchive(source)) return;
    const request = configuration = { caseId, source, entries: [], busy: false };
    const operation = $("memory-run-operation");
    const initialOperation = repeat?.operation || "plugins";
    operation.value = initialOperation;
    $("memory-run-timeout").value = repeat?.timeout ?? defaultRunTimeout;
    $("memory-include-timeline").checked = !onlyIncomplete && repeat?.include_timeline === true;
    $("memory-include-timeline-row").hidden = initialOperation !== "plugins";
    $("memory-plugin-filter").value = "";
    $("memory-yara-scope").value = "kernel";
    $("memory-yara-text").value = "";
    $("memory-yara-ids").replaceChildren();
    $("memory-yara-sets").replaceChildren();
    $("memory-plugin-catalog").replaceChildren();
    updatePluginSelection();
    $("memory-run-submit").disabled = true;
    $("memory-config-status").textContent = "Loading plugins…";
    $("memory-run-modal").classList.add("show");
    $("memory-yara-options").hidden = !repeat || repeat.operation !== "yara";
    try {
      const os = source.os || "unknown";
      const response = await api(`${endpoint(request.caseId)}/catalog?${new URLSearchParams({ os })}`);
      if (configuration !== request) return;
      request.plugins = response.plugins || [];
      if (operation.value !== initialOperation) await configureOperation();
      else await configureOperation(onlyIncomplete ? incompletePlugins(repeat) : repeat?.plugins, onlyIncomplete);
    } catch (error) {
      if (configuration === request) $("memory-config-status").textContent = error.message;
    }
  }

  async function configureOperation(previous, onlyIncomplete = false) {
    const request = configuration;
    if (!request) return;
    const operation = $("memory-run-operation").value;
    const yara = operation === "yara";
    const extract = operation === "extract";
    $("memory-include-timeline-row").hidden = operation !== "plugins";
    $("memory-yara-options").hidden = !yara;
    $("memory-plugin-filter-row").hidden = $("memory-plugin-catalog").hidden = yara;
    if (!request.plugins) {
      updatePluginSelection();
      return;
    }
    const choices = extract ? request.plugins.filter(plugin => plugin.extraction).map(plugin => {
      const { parameters, required_parameter: mandatory } = plugin.extraction;
      return { ...plugin, parameters: Object.fromEntries(Object.entries(parameters).map(([key, schema]) => [
        key, key === mandatory ? { ...schema, required: true } : schema,
      ])) };
    }) : request.plugins.filter(plugin => plugin.analysis_available !== false || plugin.available === false);
    renderCatalog(yara ? [] : choices, previous);
    $("memory-plugin-filter").value = "";
    const unavailable = onlyIncomplete ? previous.filter(entry =>
      !choices.some(plugin => plugin.id === entry.id && plugin.available !== false)) : [];
    request.unavailableChecks = unavailable.length
      ? ["Unavailable checks", ...unavailable.map(entry => entry.id)].join(" · ") : "";
    $("memory-config-status").textContent = request.unavailableChecks || (operation === "timeline"
      ? "Choose timeline sources or run all available sources."
      : yara || choices.length ? "" : "No plugins available for this operation.");
    $("memory-run-submit").disabled = !(yara || operation === "timeline" || choices.length);
    if (!yara || request.yaraLoaded) return;
    try {
      const { rules, sets } = await api(`${endpoint(request.caseId)}/yara-rules`);
      if (configuration !== request) return;
      for (const [control, items] of [["memory-yara-ids", rules], ["memory-yara-sets", sets]]) {
        $(control).replaceChildren(...(items || []).filter(item => item.enabled !== false).map(item => new Option(item.name, item.id)));
      }
      request.yaraLoaded = true;
    } catch (error) {
      if (configuration === request && $("memory-run-operation").value === "yara") $("memory-config-status").textContent = error.message;
    }
  }

  function yaraOptions() {
    const selections = id => [...$(id).selectedOptions].map(option => option.value);
    const ruleIds = selections("memory-yara-ids"), setIds = selections("memory-yara-sets");
    const rulesText = $("memory-yara-text").value.trim();
    const scope = $("memory-yara-scope").value;
    if (rulesText && (ruleIds.length || setIds.length)) throw new Error("Use rule text or saved rules for this scan.");
    if (rulesText) return { scope, rules_text: rulesText };
    if (ruleIds.length || setIds.length) return { scope, ...(ruleIds.length ? { rule_ids: ruleIds } : {}), ...(setIds.length ? { set_ids: setIds } : {}) };
    throw new Error("Choose saved rules or provide rule text for the scan.");
  }

  const libraryStatus = () => $("memory-yara-library-status");
  const libraryKind = () => $("memory-yara-kind").value;
  const libraryPath = id => `${endpoint(id)}/yara-${libraryKind()}`;
  const librarySaveBlocked = request => request.busy || request.selection?.loading || request.selection?.failed;

  function syncLibrarySave(request) {
    if (ruleLibrary === request) $("memory-yara-save").disabled = Boolean(librarySaveBlocked(request));
  }

  function setLibraryBusy(request, busy) {
    request.busy = busy;
    if (ruleLibrary === request) $("memory-yara-library-fields").disabled = busy;
    syncLibrarySave(request);
  }

  async function loadLibrary(id = "", message = "") {
    const request = ruleLibrary;
    $("memory-yara-import").disabled = true;
    try {
      request.data = await api(`${endpoint(request.caseId)}/yara-rules`);
      if (ruleLibrary !== request) return;
      if (configuration) configuration.yaraLoaded = false;
      const loaded = await selectLibraryItem(id);
      if (ruleLibrary === request && loaded) libraryStatus().textContent = message;
    } catch (error) {
      if (ruleLibrary === request) libraryStatus().textContent = error.message;
    } finally {
      if (ruleLibrary === request) $("memory-yara-import").disabled = false;
    }
  }

  async function selectLibraryItem(id = "") {
    const request = ruleLibrary;
    if (!request) return;
    request.localRule = undefined;
    const kind = libraryKind(), rules = kind === "rules";
    const items = request.data[kind] || [];
    const select = $("memory-yara-item");
    select.replaceChildren(new Option("New item", ""), ...items.map(item => new Option(item.name, item.id)));
    const item = items.find(entry => entry.id === id);
    const selection = request.selection = { loading: Boolean(item && rules), edited: false, failed: false };
    const current = () => ruleLibrary === request && request.selection === selection;
    select.value = item?.id || "";
    $("memory-yara-source-row").hidden = $("memory-yara-import-row").hidden = !rules;
    $("memory-yara-members-row").hidden = rules;
    const textarea = $("memory-yara-source");
    textarea.value = "";
    textarea.required = rules;
    $("memory-yara-name").value = item?.name || "";
    $("memory-yara-enabled").checked = item?.enabled !== false;
    $("memory-yara-download").disabled = !item;
    $("memory-yara-download").textContent = rules ? "Download rule" : "Download rule set";
    $("memory-yara-copy").disabled = !item;
    $("memory-yara-delete").disabled = !item;
    $("memory-yara-members").replaceChildren(...(request.data.rules || []).filter(entry => entry.enabled !== false)
      .map(entry => new Option(entry.name, entry.id, false, item?.rules?.some(member => member.id === entry.id))));
    syncLibrarySave(request);
    if (!item || !rules) {
      libraryStatus().textContent = "";
      return true;
    }
    libraryStatus().textContent = "Reading rule source…";
    try {
      const response = await hostFetch(`${libraryPath(request.caseId)}/${encodeURIComponent(id)}/download`);
      if (!response.ok) await apiJson(response);
      const source = await response.text();
      if (!current()) return false;
      if (!selection.edited) textarea.value = source;
      libraryStatus().textContent = selection.edited ? "Rule source read. Your edits were kept." : "";
      return true;
    } catch (error) {
      if (current()) {
        selection.failed = true;
        libraryStatus().textContent = `${error.message} Select the rule again to retry.`;
      }
      return false;
    } finally {
      if (current()) {
        selection.loading = false;
        syncLibrarySave(request);
      }
    }
  }

  async function openLibrary() {
    if (!caseId) return;
    const request = ruleLibrary = { caseId, data: {}, busy: true };
    const fields = $("memory-yara-library-fields");
    $("memory-yara-kind").value = "rules";
    $("memory-yara-import").value = "";
    fields.disabled = $("memory-yara-save").disabled = $("memory-yara-github").disabled = true;
    $("memory-yara-github").title = state.offline === true ? "Available in online Host sessions" : "";
    libraryStatus().textContent = "Loading rules…";
    selectLibraryItem();
    $("memory-yara-library-modal").classList.add("show");
    await loadLibrary();
    if (ruleLibrary !== request) return;
    setLibraryBusy(request, false);
    $("memory-yara-github").disabled = state.offline !== false;
  }

  async function saveLibrary(event) {
    event.preventDefault();
    const request = ruleLibrary;
    if (!request || librarySaveBlocked(request)) return;
    const id = $("memory-yara-item").value;
    const name = $("memory-yara-name").value.trim();
    const enabled = $("memory-yara-enabled").checked;
    const rules = libraryKind() === "rules";
    const fields = rules ? { text: $("memory-yara-source").value }
      : { rule_ids: [...$("memory-yara-members").selectedOptions].map(option => option.value) };
    const local = request.localRule;
    const preserveOrigin = rules && !id && enabled && local && name === local.name && fields.text === local.text;
    setLibraryBusy(request, true);
    try {
      const saved = preserveOrigin
        ? await api(`${libraryPath(request.caseId)}/import?${new URLSearchParams({ name: local.file.name })}`, {
          method: "POST", headers: binaryHeaders, body: local.file,
        })
        : await apiPost(libraryPath(request.caseId), { ...fields, name, enabled, ...(id ? { id } : {}) });
      if (ruleLibrary === request) await loadLibrary(saved.id, preserveOrigin ? "Rule imported." : rules ? "Rule saved." : "Rule set saved.");
    } catch (error) {
      if (ruleLibrary === request) libraryStatus().textContent = error.message;
    } finally {
      setLibraryBusy(request, false);
    }
  }

  async function deleteLibraryItem() {
    const request = ruleLibrary;
    const id = $("memory-yara-item").value;
    const name = $("memory-yara-name").value;
    if (!request || !id || !window.confirm(`Remove ${name} from the YARA library?`)) return;
    try {
      await apiDelete(`${libraryPath(request.caseId)}/${encodeURIComponent(id)}`);
      if (ruleLibrary === request) await loadLibrary("", "Item removed.");
    } catch (error) {
      if (ruleLibrary === request) libraryStatus().textContent = error.message;
    }
  }

  async function copyLibraryItem() {
    const request = ruleLibrary;
    const id = $("memory-yara-item").value;
    if (!request || !id || request.busy) return;
    const path = libraryPath(request.caseId);
    const title = libraryKind() === "rules" ? "Copy YARA rule" : "Copy YARA rule set";
    const name = (await ask({ title, label: "New name", value: `${$("memory-yara-name").value} copy` }))?.trim();
    if (!name || ruleLibrary !== request || $("memory-yara-item").value !== id) return;
    setLibraryBusy(request, true);
    $("memory-yara-copy").disabled = true;
    try {
      const saved = await apiPost(`${path}/${encodeURIComponent(id)}/copy`, { name });
      if (ruleLibrary === request) await loadLibrary(saved.id, "Copy saved.");
    } catch (error) {
      if (ruleLibrary === request) libraryStatus().textContent = error.message;
    } finally {
      setLibraryBusy(request, false);
      if (ruleLibrary === request) $("memory-yara-copy").disabled = !$("memory-yara-item").value;
    }
  }

  async function importLibraryFromGitHub() {
    const request = ruleLibrary;
    const control = $("memory-yara-github");
    if (!request || request.busy || state.offline !== false) return;
    const address = (await ask({ title: "Import YARA rules from GitHub", label: "Public GitHub URL",
      note: "Enter a public repository or a direct link to a .yar or .yara file." }))?.trim();
    if (!address || ruleLibrary !== request) return;
    setLibraryBusy(request, true);
    control.disabled = true;
    libraryStatus().textContent = "Importing rules…";
    try {
      const { rules, set, skipped } = await apiPost(`${endpoint(request.caseId)}/yara-rules/import/github`, { url: address });
      if (ruleLibrary !== request) return;
      $("memory-yara-kind").value = set ? "sets" : "rules";
      const count = rules?.length || 0;
      const details = skipped?.slice(0, 3).map(item => `${item.member}: ${item.reason}`).join(" · ");
      const message = [`${count} ${count === 1 ? "rule" : "rules"} imported`, skipped?.length && `${skipped.length} skipped`, details]
        .filter(Boolean).join(" · ");
      await loadLibrary(set?.id || rules?.[0]?.id || "", message);
    } catch (error) {
      if (ruleLibrary === request) libraryStatus().textContent = error.message;
    } finally {
      setLibraryBusy(request, false);
      if (ruleLibrary === request) control.disabled = state.offline !== false;
    }
  }

  async function importRuleText(event) {
    const request = ruleLibrary;
    const file = event.target.files[0];
    if (!request || !file) return;
    if (file.size > 1024 ** 2) { libraryStatus().textContent = "Choose a rule file smaller than 1 MiB."; return; }
    try {
      const source = await file.text();
      if (ruleLibrary !== request || libraryKind() !== "rules") return;
      await selectLibraryItem();
      const name = file.name.replace(/\.yara?$/i, "");
      $("memory-yara-name").value = name;
      $("memory-yara-source").value = source;
      request.localRule = { file, name, text: $("memory-yara-source").value };
    } catch (error) {
      if (ruleLibrary === request) libraryStatus().textContent = error.message;
    }
  }

  function parameterValue({ schema, input }) {
    if (input.type === "checkbox") return input.checked || schema.default === true ? input.checked : undefined;
    const raw = input.value.trim();
    if (!raw) return undefined;
    if (schema.format === "address") {
      const address = value => {
        if (!/^(?:0x[0-9a-f]{1,16}|\d{1,20})$/i.test(value) || BigInt(value) >= 2n ** 64n)
          throw new Error("Enter a 64-bit address in decimal or hexadecimal.");
        return `0x${BigInt(value).toString(16)}`;
      };
      return schema.type === "array" ? raw.split(",").map(item => address(item.trim())) : address(raw);
    }
    if (schema.type === "array") {
      return raw.split(",").map(item => item.trim()).filter(Boolean).map(item => {
        if (schema.items?.type === "integer") {
          if (!Number.isSafeInteger(Number(item))) throw new Error("Enter a list of integers separated by commas.");
          return Number(item);
        }
        if (schema.items?.type === "boolean") {
          if (!/^(true|false)$/i.test(item)) throw new Error("Enter true or false for each value.");
          return item.toLowerCase() === "true";
        }
        return item;
      });
    }
    return input.type === "number" ? input.valueAsNumber : raw;
  }

  async function startRun(event) {
    event.preventDefault();
    const request = configuration;
    if (!request || request.busy) return;
    const note = $("memory-config-status");
    try {
      const operation = $("memory-run-operation").value;
      const timeoutField = $("memory-run-timeout");
      const timeout = timeoutField.valueAsNumber;
      if (!timeoutField.validity.valid || !Number.isInteger(timeout)) {
        throw new Error("Choose a timeout between 1 and 3600 seconds.");
      }
      const plugins = request.entries.filter(entry => entry.checkbox.checked).map(entry => ({
        id: entry.plugin.id,
        parameters: Object.fromEntries(entry.parameters.map(parameter => [parameter.key, parameterValue(parameter)])
          .filter(([, value]) => value !== undefined)),
      }));
      if (operation === "plugins" && !plugins.length) throw new Error("Choose at least one plugin.");
      if (operation === "extract" && plugins.length !== 1) throw new Error("Choose one extraction plugin.");
      const options = operation === "yara" ? yaraOptions() : {};
      if (timeout !== defaultRunTimeout) options.timeout = timeout;
      const fields = { source_id: request.source.id, plugins, operation, options };
      if (operation === "plugins" && $("memory-include-timeline").checked) fields.include_timeline = true;
      const signature = JSON.stringify(fields);
      if (signature !== request.signature) {
        request.signature = signature;
        request.key = Array.from(crypto.getRandomValues(new Uint8Array(16)), value => value.toString(16).padStart(2, "0")).join("");
      }
      request.busy = true;
      $("memory-run-submit").disabled = true;
      const run = await apiPost(`${endpoint(request.caseId)}/runs`, { ...fields, request_id: request.key });
      if (configuration !== request || state.openCase?.id !== request.caseId) return;
      sourceId = request.source.id;
      runId = run.id;
      openedResult = undefined;
      $("memory-run-modal").classList.remove("show");
      await refresh();
    } catch (error) {
      if (configuration === request) note.textContent = [error.message, request.unavailableChecks].filter(Boolean).join(" · ");
    } finally {
      request.busy = false;
      if (configuration === request) $("memory-run-submit").disabled = false;
    }
  }

  async function transitionRun(action) {
    const run = currentRun();
    if (!run || transition) return;
    const id = caseId;
    transition = true;
    render();
    try {
      await apiPost(`${endpoint(id)}/runs/${encodeURIComponent(run.id)}/${action}`, {});
      if (caseId === id) await refresh();
    } catch (error) {
      if (caseId === id) $("memory-status").textContent = error.message;
    } finally {
      transition = false;
      for (const name of ["pause", "resume", "cancel"]) $("memory-" + name).disabled = false;
    }
  }

  function resetRunView() {
    opening++;
    openedResult = exploreRequest = undefined;
    exploreEvidence = false;
    $("memory-result-filter").value = $("memory-result-scope").value = "";
    render();
    if (workspaceTab === "memory-explore") loadExplore("source");
  }

  $("memory-source").addEventListener("change", event => {
    sourceId = event.target.value;
    runId = undefined;
    resetRunView();
  });
  $("memory-run").addEventListener("change", event => {
    runId = event.target.value;
    resetRunView();
  });
  $("memory-result-filter").addEventListener("input", () => renderResults(currentRun()));
  $("memory-result-scope").addEventListener("change", () => renderResults(currentRun()));
  $("memory-files-all").addEventListener("change", () => renderFiles(currentRun()));
  $("memory-statistics").addEventListener("toggle", () => renderStatistics());
  $("memory-statistics-retry").addEventListener("click", () => renderStatistics(true));
  $("memory-back-results").addEventListener("click", () => selectWorkspaceTab("memory-investigate"));
  $("memory-explore-reload").addEventListener("click", () => loadExplore(exploreRequest?.mode || "source"));
  $("memory-return-explore").addEventListener("click", () => {
    showTab("memory");
    selectWorkspaceTab("memory-explore");
    if (!memoryExploreRecords.focus()) memoryExplore.focusSelection();
  });
  const imageMenu = $("memory-image-menu");
  imageMenu.addEventListener("click", event => {
    if (event.target.closest("#memory-image-tools button")) imageMenu.open = false;
  });
  document.addEventListener("click", event => {
    if (imageMenu.open && !imageMenu.contains(event.target)) imageMenu.open = false;
  });
  imageMenu.addEventListener("keydown", event => {
    if (event.key !== "Escape" || !imageMenu.open) return;
    event.preventDefault();
    event.stopPropagation();
    imageMenu.open = false;
    imageMenu.querySelector("summary").focus();
  });
  $("memory-refresh").addEventListener("click", refresh);
  $("memory-add").addEventListener("click", () => openAdd());
  $("memory-edit-label").addEventListener("click", openSourceLabel);
  $("memory-label-form").addEventListener("submit", saveSourceLabel);
  $("memory-remove-source").addEventListener("click", confirmSourceRemoval);
  $("memory-remove-source-confirm").addEventListener("click", removeSource);
  $("memory-track-indicator").addEventListener("click", () => {
    const source = currentSource();
    if (source && !isArchive(source)) memoryIndicators.open({ caseId, sourceId: source.id, sourceName: source.name });
  });
  $("memory-archive-open").addEventListener("click", () => {
    const source = currentSource();
    if (source && !source.archive) archiveWorkflow.open(caseId, source);
  });
  $("memory-image-form").addEventListener("submit", addImage);
  $("memory-image-pause").addEventListener("click", () => {
    const request = currentTransfer();
    if (!request?.busy || !request.chunked || request.verifying) return;
    request.pause = true;
    request.message = "Pausing after the current upload block is confirmed…";
    renderTransfer(request);
  });
  $("memory-image-fields").addEventListener("input", () => {
    const request = currentTransfer();
    if (!request?.retry || request.busy) return;
    request.retry = false;
    request.message = "Add the selected image when ready.";
    renderTransfer(request);
  });
  $("memory-image-file").addEventListener("change", () => {
    $("memory-image-path").value = "";
    $("memory-remote-connector").value = "";
    $("memory-remote-fields").hidden = true;
    $("memory-image-digest").disabled = false;
  });
  $("memory-image-path").addEventListener("input", event => {
    $("memory-image-file").value = "";
    $("memory-remote-connector").value = "";
    $("memory-remote-fields").hidden = true;
    $("memory-image-digest").disabled = Boolean(event.target.value.trim());
  });
  $("memory-remote-connector").addEventListener("change", event => {
    const selected = Boolean(event.target.value);
    $("memory-remote-fields").hidden = !selected;
    if (selected) {
      $("memory-image-file").value = $("memory-image-path").value = "";
      $("memory-image-digest").disabled = true;
    } else $("memory-image-digest").disabled = false;
  });
  $("memory-run-open").addEventListener("click", () => openConfiguration());
  $("memory-rerun").addEventListener("click", () => openConfiguration(currentRun()));
  $("memory-retry-incomplete").addEventListener("click", () => openConfiguration(currentRun(), true));
  $("memory-run-form").addEventListener("submit", startRun);
  $("memory-run-operation").addEventListener("change", () => configureOperation());
  for (const id of workspaceTabs) $(id).addEventListener("click", () => selectWorkspaceTab(id));
  $("memory-tabs").addEventListener("keydown", event => {
    const keys = ["ArrowLeft", "ArrowRight", "Home", "End"];
    if (!keys.includes(event.key)) return;
    const tabs = workspaceTabs.filter(id => !$(id).disabled);
    const current = tabs.indexOf(event.target.id);
    if (current < 0) return;
    const next = event.key === "Home" ? 0 : event.key === "End" ? tabs.length - 1
      : (current + (event.key === "ArrowRight" ? 1 : -1) + tabs.length) % tabs.length;
    event.preventDefault();
    selectWorkspaceTab(tabs[next]);
    $(tabs[next]).focus();
  });
  $("memory-open-timeline").addEventListener("click", openRunTimeline);
  $("memory-open-journal").addEventListener("click", () => {
    const run = currentRun();
    if (run) memoryJournal.open(`${endpoint()}/runs/${encodeURIComponent(run.id)}`, currentSource(), run);
  });
  $("memory-clear-yara").addEventListener("click", () => {
    const run = currentRun();
    if (run?.operation === "yara" && removable.has(run.status) && !run.removed_at) removeRunOutput(run);
  });
  $("memory-symbols-open").addEventListener("click", openSymbols);
  $("memory-add-matching-symbols").addEventListener("click", openSymbols);
  $("memory-symbol-file").addEventListener("change", () => {
    $("memory-symbol-sha").value = "";
    showSymbolPackageFields({ reset: true });
  });
  $("memory-symbol-sha").addEventListener("input", () => showSymbolPackageFields({ reset: true }));
  $("memory-symbol-os").addEventListener("change", () => showSymbolPackageFields({ reset: true }));
  $("memory-symbol-form").addEventListener("submit", addSymbols);
  $("memory-yara-library-open").addEventListener("click", openLibrary);
  $("memory-yara-library-form").addEventListener("submit", saveLibrary);
  $("memory-yara-source").addEventListener("input", () => {
    if (ruleLibrary?.selection) ruleLibrary.selection.edited = true;
  });
  $("memory-yara-kind").addEventListener("change", () => selectLibraryItem());
  $("memory-yara-item").addEventListener("change", event => selectLibraryItem(event.target.value));
  $("memory-yara-import").addEventListener("change", importRuleText);
  $("memory-yara-delete").addEventListener("click", deleteLibraryItem);
  $("memory-yara-copy").addEventListener("click", copyLibraryItem);
  $("memory-yara-github").addEventListener("click", importLibraryFromGitHub);
  $("memory-yara-download").addEventListener("click", () => {
    const id = $("memory-yara-item").value;
    if (ruleLibrary && id) window.location.href = url(`${libraryPath(ruleLibrary.caseId)}/${encodeURIComponent(id)}/download`);
  });
  $("memory-plugin-select-all").addEventListener("click", togglePluginSelection);
  $("memory-plugin-filter").addEventListener("input", event => {
    const filter = event.target.value.trim().toLowerCase();
    for (const item of $("memory-plugin-catalog").children) item.hidden = !item.dataset.search.includes(filter);
  });
  for (const action of ["pause", "resume", "cancel"]) $("memory-" + action).addEventListener("click", () => transitionRun(action));
  return { setCase, enter, syncGrid, gridVisible, renderJobs, openAdd, resultReference };
})();
