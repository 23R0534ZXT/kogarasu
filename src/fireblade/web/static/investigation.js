/* Observation log and read-only disk explorer. Shares the Host's case and dialog state. */

let trackingRevision = 0;
let scenarioRevision = 0;
let editedObservation = null;
let displayedEvents = new Map();
const trackingPageSize = 100;
let trackingOffset = 0;
let visibleConnections = [];
let trackingFilterTimer;

function resetTracking() {
  if (typeof resetTrackingSheet === "function") resetTrackingSheet();
  trackingRevision++;
  editedObservation = null;
  clearTrackingFilters();
  $("tracking-tags").replaceChildren();
  $("tracking-observed-machines").replaceChildren();
  $("tracking-rows").replaceChildren();
  $("tracking-network").replaceChildren();
  $("tracking-sequences").replaceChildren();
  displayedEvents.clear();
  visibleConnections = [];
  $("tracking-count").textContent = "";
  resetScenario();
}

function resetScenario() {
  scenarioRevision++;
  $("scenario-panel").open = false;
  $("scenario-edges").replaceChildren();
  $("scenario-status").textContent = "";
}

function trackingParams() {
  const params = new URLSearchParams();
  for (const choice of $("tracking-tags").selectedOptions) params.append("tag", choice.value);
  if ($("tracking-fp").checked) params.set("fp", "true");
  if ($("tracking-machine-filter").value.trim()) params.set("machine", $("tracking-machine-filter").value.trim());
  if ($("tracking-search").value.trim()) params.set("q", $("tracking-search").value.trim());
  return params;
}

function clearTrackingFilters() {
  clearTimeout(trackingFilterTimer);
  $("tracking-search").value = $("tracking-machine-filter").value = "";
  $("tracking-fp").checked = false;
  for (const option of $("tracking-tags").options) option.selected = false;
  trackingOffset = 0;
}

function observationSource(origin) {
  return [origin.file, origin.artifact, origin.line && `row ${origin.line}`, origin.column]
    .filter(Boolean).join(" · ");
}

function trackingSourceLink(caseId, origin, label) {
  const text = escapeHtml(label);
  if (!caseId || !origin.record || !origin.line || origin.record_resolution === "ambiguous" || origin.unavailable) return text;
  const ref = origin.column && !origin.columns ? {...origin, columns: [origin.column]} : origin;
  return `<a href="${escapeHtml(evidenceHref(caseId, ref))}" target="_blank" rel="noopener">${text}</a>`;
}

function observationTagText(tags) {
  return tags.map(tag => /[",]/.test(tag) ? `"${tag.replaceAll('"', '""')}"` : tag).join(", ");
}

function observationTags(text) {
  const fields = text.match(/\s*"(?:[^"]|"")*"\s*(?=,|$)|[^,]+/g) || [];
  return fields.map(field => {
    const tag = field.trim();
    return tag.startsWith('"') && tag.endsWith('"') && tag.length > 1
      ? tag.slice(1, -1).replaceAll('""', '"') : tag;
  }).filter(Boolean);
}

async function refreshTracking() {
  clearTimeout(trackingFilterTimer);
  const id = state.openCase?.id;
  if (!id) return;
  const revision = ++trackingRevision;
  const params = trackingParams();
  params.set("minutes", $("tracking-minutes").value);
  try {
    const { events, tags, machines, connections, sheet } = await api(`/api/cases/${id}/tracking?${params}`);
    if (state.openCase?.id !== id || revision !== trackingRevision) return;
    const selected = new Set(params.getAll("tag"));
    $("tracking-tags").replaceChildren(...tags.map(tag => new Option(tag, tag, false, selected.has(tag))));
    $("tracking-observed-machines").replaceChildren(...machines.map(name => new Option(name, name)));
    displayedEvents = new Map(events.map(event => [event.id, event]));
    visibleConnections = connections;
    if (typeof renderTrackingSheet === "function") renderTrackingSheet(sheet);
    renderTrackingPage();
    renderTrackingRelationships();
    return true;
  } catch (error) {
    if (revision === trackingRevision) say(error.message, true);
    return false;
  }
}

function renderTrackingPage() {
  const id = state.openCase?.id, total = displayedEvents.size;
  trackingOffset = Math.min(trackingOffset, Math.floor(Math.max(0, total - 1) / trackingPageSize) * trackingPageSize);
  const end = Math.min(trackingOffset + trackingPageSize, total);
  const events = [...displayedEvents.values()].slice(trackingOffset, end);
  const filtered = [...trackingParams().keys()].some(key => key !== "fp");
  const empty = filtered ? "No observations match the filters." : "Tag an analysis row to add an observation here.";
  $("tracking-prev").disabled = trackingOffset === 0;
  $("tracking-next").disabled = end >= total;
  $("tracking-count").textContent = total ? `${trackingOffset + 1}–${end} of ${total} observations` : "0 observations";
  $("tracking-rows").innerHTML = events.length ? events.map(event =>
      `<tr data-tags="${escapeHtml(event.tags.join(", "))}" data-confidence="${escapeHtml(event.confidence)}" data-verdict="${escapeHtml(event.verdict)}">
        <td>${escapeHtml(caseTime(event.time) || "Undated")}</td>
        <td>${escapeHtml(event.level)}</td>
        <td><button class="btn" data-edit-observation="${escapeHtml(event.id)}" title="${escapeHtml([...event.tags, event.confidence, event.verdict].join(" · "))}">${escapeHtml(event.description || event.kind)}</button>
          ${event.tags.length ? `<div class="note">${escapeHtml(event.tags.join(", "))}</div>` : ""}
          ${event.context?.summary && !event.description.includes(event.context.summary) ? `<div class="note">${escapeHtml(event.context.summary)}</div>` : ""}</td>
        <td>${trackingSourceLink(id, event.origin, observationSource(event.origin))}</td>
        <td>${escapeHtml(event.machine)}</td><td>${escapeHtml(event.comment)}</td></tr>`
  ).join("") : `<tr><td colspan="6">${empty}</td></tr>`;
  if (typeof renderTrackingSheet === "function") renderTrackingSheet();
}

function renderTrackingRelationships() {
  if ($("tracking-sequences-panel").open) {
    const hostEvents = new Map();
    for (const event of displayedEvents.values()) {
      if (!event.machine || !event.time) continue;
      const key = event.machine.toLowerCase();
      if (!hostEvents.has(key)) hostEvents.set(key, []);
      hostEvents.get(key).push(event);
    }
    $("tracking-sequences").innerHTML = hostEvents.size ? [...hostEvents.values()].map(items => {
      const nodes = items.map(event => `<button class="btn" data-edit-observation="${escapeHtml(event.id)}">
        <time>${escapeHtml(caseTime(event.time))}</time><b>${escapeHtml(event.description || event.kind)}</b>
        <span>${escapeHtml(event.tags.join(", "))}</span></button>`);
      return `<div class="observation-sequence"><b>${escapeHtml(items[0].machine)}</b>
        <div>${nodes.join('<span aria-hidden="true">→</span>')}</div></div>`;
    }).join("") : "<p>No dated observations with a machine in this selection.</p>";
  }
  if ($("tracking-network-panel").open) {
    $("tracking-network").innerHTML = visibleConnections.length ? visibleConnections.map(connection => {
      const related = connection.followed_by.map(key => displayedEvents.get(key))
        .filter(Boolean)
        .map(event => `<button class="btn" data-edit-observation="${escapeHtml(event.id)}">${escapeHtml(event.file || event.description || event.kind)}</button>`);
      return `<div class="connection-edge"><button class="btn" data-edit-observation="${escapeHtml(connection.event)}">
        ${escapeHtml(connection.source)} → ${escapeHtml(connection.destination)} (${escapeHtml(connection.direction)})</button>
        ${related.length ? `<span>Later on the same machine → </span>${related.join(" ")}` : ""}</div>`;
    }).join("") : "<p>No tagged network connections in this selection.</p>";
  }
}

function showObservation(context, record) {
  const event = record.event || {};
  editedObservation = { ...context, id: event.id, savedEvent: event.id ? event : null };
  $("tracking-create-action").hidden = !event.id || context.caseId !== state.openCase?.id;
  const fields = $("tracking-form").elements;
  for (const [name, fallback] of Object.entries({
    time: record.time || "", machine: record.origin.machine || "", tags: [],
    description: record.selection || "", level: "medium", confidence: "medium",
    verdict: "open", kind: "observation", direction: "unknown",
    source_ip: "", destination_ip: "", file: "", comment: "",
  })) {
    const value = event.id ? event[name] ?? "" : record.suggestions?.[name] ?? fallback;
    fields[name].value = name === "time" ? caseTime(value) : name === "tags" ? observationTagText(value) : value;
  }
  const sources = event.id ? event.field_sources || {} : record.field_sources || {};
  const labels = {time: "Event time", machine: "Machine", description: "Description",
    source_ip: "Source IP", destination_ip: "Destination IP", file: "File path",
    kind: "Event type", direction: "Direction"};
  $("tracking-form").querySelectorAll(".track-proof").forEach(link => link.remove());
  for (const [name, label] of Object.entries(labels)) {
    const input = fields[name], ref = sources[name];
    if (input.tagName !== "SELECT") input.placeholder = "No supporting evidence found";
    if (!ref?.columns?.length || (name === "time" ? caseTime(ref.value) : String(ref.value)) !== input.value) continue;
    const link = document.createElement("a");
    link.className = "btn track-proof";
    link.href = evidenceHref(context.caseId, ref);
    link.target = "_blank";
    link.rel = "noopener";
    link.textContent = "Source";
    link.setAttribute("aria-label", `Source for ${label}`);
    const conversion = ref.conversion && `${ref.conversion.column}: ${ref.conversion.format}, timezone ${ref.conversion.timezone}`;
    const assumption = ref.assumed_timezone && `Clock read in ${ref.assumed_timezone}`;
    link.title = [ref.columns.join(" + "), ref.file, `row ${ref.line}`, ref.match, conversion, assumption,
      ...Object.entries(ref.inputs || {}).map(([column, raw]) => `${column} = ${raw}`)].filter(Boolean).join(" · ");
    link.dataset.value = input.value;
    input.after(link);
  }
  $("tracking-origin").innerHTML = trackingSourceLink(context.caseId, record.origin, observationSource(record.origin));
  renderObservationContext(context.caseId, event.context || record.context);
  const canEdit = context.caseId === state.openCase?.id;
  $("tracking-delete").hidden = !event.id || !canEdit;
  $("tracking-refresh-context").hidden = !event.id || !canEdit || !record.origin.record || !record.origin.line || record.origin.record_resolution === "ambiguous";
  $("tracking-form").querySelector('[type="submit"]').disabled = !canEdit;
  showObservationFields();
  $("tracking-modal").classList.add("show");
  $("track-rewrite").hidden = true;
  $("track-suggestion-row").hidden = true;
  $("track-suggestion").value = "";
  const current = editedObservation;
  const savedTags = $("track-existing-tag");
  savedTags.replaceChildren(new Option("Choose a saved tag…", ""));
  savedTags.disabled = true;
  api(`/api/cases/${current.caseId}/tracking/tags`).then(({ tags }) => {
    if (editedObservation !== current || state.openCase?.id !== current.caseId) return;
    savedTags.append(...tags.map(tag => new Option(tag, tag)));
    savedTags.disabled = !tags.length;
  }).catch(() => {});
  api(`/api/cases/${current.caseId}/tracking/rewrite`).then(settings => {
    if (editedObservation === current) $("track-rewrite").hidden = !settings.enabled;
  }).catch(() => {});
}

function renderObservationContext(caseId, context) {
  const panel = $("track-context");
  panel.hidden = !context || (!context.summary && !context.limited);
  panel.replaceChildren();
  if (panel.hidden) return;
  const summary = document.createElement("p");
  summary.textContent = context.summary || "Case correlations";
  const sources = document.createElement("ul");
  for (const match of context.matches || []) {
    const item = document.createElement("li");
    const label = [match.reason, match.detail].filter(Boolean).join(" · ");
    item.innerHTML = `${escapeHtml(label)} · ${trackingSourceLink(caseId, match, observationSource(match))}`;
    sources.append(item);
  }
  panel.append(summary, sources);
  const field = $("track-description");
  if (context.summary && field.value !== context.summary && caseId === state.openCase?.id) {
    const use = document.createElement("button");
    use.type = "button";
    use.className = "btn";
    use.textContent = "Use case summary as description";
    use.onclick = () => {
      field.value = context.summary;
      field.dispatchEvent(new Event("input", {bubbles: true}));
      use.remove();
      field.focus();
    };
    panel.append(use);
  }
  if (context.limited) {
    const limit = document.createElement("p");
    limit.className = "note";
    limit.textContent = "Correlation coverage was limited by unavailable sources or the match limit.";
    panel.append(limit);
  }
}

async function openLinkedObservation(action) {
  if (!action?.observation) return;
  try {
    const event = await api(`/api/cases/${action._caseId}/tracking/events/${encodeURIComponent(action.observation)}`);
    if (editingAction !== action || !$("action-modal").classList.contains("show")) return;
    closeModals();
    showObservation({caseId: action._caseId}, {event, origin: event.origin});
  } catch (error) { say(error.message, true); }
}

function showObservationFields() {
  const kind = $("track-kind").value;
  const hasEndpoint = $("track-source-ip").value || $("track-destination-ip").value;
  $("track-network-fields").hidden = kind !== "connection" && !(kind === "observation" && hasEndpoint);
  $("track-file-row").hidden = $("track-kind").value !== "file_creation";
}

function gridContext() {
  const id = state.openCase?.id;
  const row = Number(contextRow?.dataset.row);
  if (!id || !Number.isSafeInteger(row) || row < 1) throw new Error("Choose an analysis row.");
  const column = contextColumnIndex();
  const grid = capturedGrid();
  return { caseId: id, analysis: grid.index, recordedPath: grid.recordedPath, current: grid.current,
    row, column: column >= 0 ? column : null };
}

async function openTaggedRow() {
  try {
    const context = gridContext();
    const { caseId, analysis, recordedPath, row, column } = context;
    if (!recordedPath) throw new Error("The source analysis identity is unavailable.");
    const query = new URLSearchParams({ analysis, row, recorded_path: recordedPath });
    if (column !== null) query.set("column", column);
    const record = await api(`/api/cases/${caseId}/tracking/row?${query}`);
    if (context.current() && String(contextRow?.dataset.row) === String(row)) showObservation(context, record);
  } catch (error) { say(error.message, true); }
}

async function importGridBookmarks() {
  try {
    const grid = capturedGrid(), { caseId } = grid;
    if (!caseId || !state.bookmarkCount) throw new Error("Bookmark a row in this analysis first.");
    const result = await apiPost(`/api/cases/${caseId}/tracking/bookmarks`, {analysis: grid.index, recorded_path: grid.recordedPath});
    if (!grid.current()) return;
    say(`${result.added} observation(s) added from bookmarks · ${result.already_tagged} already in the log`);
    showTab("actions");
    showWorkspaceSub("tracking");
  } catch (error) { say(error.message, true); }
}

function looksLikeIP(value) {
  const text = String(value).trim();
  return /^\d{1,3}(?:\.\d{1,3}){3}$/.test(text) || /^[\da-f:]+:[\da-f:.]+$/i.test(text);
}

async function useGridIndicator(declare) {
  try {
    const grid = gridContext();
    const { caseId, analysis, recordedPath, row, column, current } = grid;
    if (column === null || column < 0) throw new Error("Choose an evidence cell.");
    const memory = declare && memoryWorkspace.resultReference();
    if (memory) return await memoryIndicators.fromGrid(grid, memory);
    const result = await apiPost(`/api/cases/${caseId}/tracking/indicator`, {
      analysis, row, column, recorded_path: recordedPath,
      declare, kind: declare ? undefined : "ip",
    });
    if (!current()) return;
    if (declare) {
      say(`Tracking ${result.kind.toUpperCase()} ${result.value} with source provenance`);
    } else {
      showTab("ioc");
      $("ioc-input").value = result.value;
      $("ioc-all").checked = true;
      await runIocScan();
    }
  } catch (error) { say(error.message, true); }
}

function lastInvestigationAnalysis(caseDetail) {
  const path = reviewSetting(`fireblade.lastAnalysis.${caseDetail.id}`, "");
  return caseDetail.analyses.find(item => item.found && item.path === path);
}

function rememberInvestigationAnalysis(path) {
  const key = `fireblade.lastAnalysis.${state.openCase.id}`;
  try {
    const value = JSON.stringify(path);
    if (localStorage.getItem(key) !== value) localStorage.setItem(key, value);
  } catch (_) { /* The workspace still works with browser storage disabled. */ }
}

let resumeInvestigationRevision = 0;

async function openInvestigationResume() {
  const revision = ++resumeInvestigationRevision;
  const detail = state.openCase;
  if (!detail) return;
  const modal = $("resume-investigation-modal");
  const analysis = lastInvestigationAnalysis(detail) || detail.analyses.find(item => item.active && item.found);
  const last = $("resume-last-analysis");
  last.textContent = analysis ? "" : "No analysis has been opened.";
  if (analysis) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "btn";
    button.textContent = `Open last analysis · ${analysis.label}`;
    button.onclick = () => {
      closeModals();
      showTab("analyses");
      if (state.analysis !== analysis.index) selectReviewAnalysis(analysis.index);
    };
    last.append(button);
  }
  const observations = $("resume-observations"), files = $("resume-files");
  observations.textContent = files.textContent = "Loading…";
  modal.classList.add("show");
  const [tracking, imports] = await Promise.allSettled([
    api(`/api/cases/${detail.id}/tracking`), api(`/api/cases/${detail.id}/imports`),
  ]);
  if (revision !== resumeInvestigationRevision || state.openCase !== detail ||
      !modal.classList.contains("show")) return;
  if (tracking.status === "fulfilled") {
    const open = tracking.value.events.filter(event => event.verdict === "open");
    observations.textContent = open.length ? `${open.length} open` : "No open observations.";
    for (const event of open.slice(-8).reverse()) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "btn";
      button.textContent = [event.description || event.kind, event.machine].filter(Boolean).join(" · ");
      button.onclick = () => {
        closeModals();
        showTab("actions");
        showWorkspaceSub("tracking");
        showObservation({ caseId: detail.id }, { event, origin: event.origin });
      };
      observations.append(button);
    }
    if (open.length > 8) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "btn";
      button.textContent = "Open investigation log";
      button.onclick = () => { closeModals(); showTab("actions"); showWorkspaceSub("tracking"); };
      observations.append(button);
    }
  } else observations.textContent = tracking.reason.message;
  if (imports.status === "fulfilled") {
    const collections = imports.value.collections;
    const unread = collections.flatMap(collection => collection.files)
      .filter(file => ["partial", "unread"].includes(importReadState(file)));
    files.textContent = unread.length ? `${unread.length} file(s) need review` : "No files need review.";
    if (unread.length || collections.some(collection => collection.resumable)) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "btn";
      button.textContent = "Open import diagnostics";
      button.onclick = () => {
        closeModals();
        $("imports-status").value = "needs-review";
        showTab("imports");
      };
      files.append(button);
    }
  } else files.textContent = imports.reason.message;
}

const hypothesisVerdicts = {
  open: "Open", supported: "Supported", refuted: "Refuted", inconclusive: "Inconclusive",
};
let hypothesisView = null;

async function openHypotheses() {
  const id = state.openCase?.id;
  if (!id) { say("Open a case first", true, "actions"); return; }
  const view = { id, items: [], observations: new Map(), draft: null };
  hypothesisView = view;
  $("hypotheses-overview").hidden = false;
  $("hypothesis-form").hidden = true;
  $("hypothesis-new").disabled = true;
  $("hypotheses-list").replaceChildren();
  $("hypotheses-status").textContent = "Loading…";
  $("hypotheses-modal").classList.add("show");
  try {
    const data = await api(`/api/cases/${id}/hypotheses`);
    if (!currentHypotheses(view)) return;
    view.items = data.hypotheses;
    view.observations = new Map(data.observations.map(event => [event.id, event]));
    $("hypothesis-new").disabled = false;
    renderHypotheses(view);
  } catch (error) {
    if (currentHypotheses(view)) $("hypotheses-status").textContent = error.message;
  }
}

function currentHypotheses(view) {
  return view === hypothesisView && state.openCase?.id === view?.id
    && $("hypotheses-modal").classList.contains("show");
}

function renderHypotheses(view) {
  view.draft = null;
  $("hypotheses-overview").hidden = false;
  $("hypothesis-form").hidden = true;
  $("hypotheses-status").textContent = view.items.length ? "" : "No hypotheses recorded.";
  $("hypotheses-list").innerHTML = view.items.map(item => {
    const pending = item.checks.filter(check => !check.done).length;
    return `<li><button type="button" class="btn" data-hypothesis="${item.id}">${escapeHtml(item.question)}</button>
      <span>${hypothesisVerdicts[item.verdict]} · ${pending} remaining check(s)</span></li>`;
  }).join("");
}

function editHypothesis(item) {
  if (!currentHypotheses(hypothesisView)) return;
  const draft = item ? structuredClone(item) : { question: "", verdict: "open", notes: "", checks: [], links: [] };
  hypothesisView.draft = draft;
  for (const key of ["question", "verdict", "notes"]) $(`hypothesis-${key}`).value = draft[key];
  $("hypotheses-overview").hidden = true;
  $("hypothesis-form").hidden = false;
  $("hypothesis-delete").hidden = !draft.id;
  $("hypothesis-check").value = "";
  $("hypotheses-status").textContent = "";
  renderHypothesisEvidence();
  renderHypothesisChecks();
  $("hypothesis-question").focus();
}

function renderHypothesisEvidence() {
  const { observations, draft, id } = hypothesisView;
  const select = $("hypothesis-observation");
  const linked = new Set(draft.links.map(link => link.event));
  select.replaceChildren(...[...observations.values()].filter(event => !linked.has(event.id)).map(event =>
    new Option([event.description || "Observation", event.machine, caseTime(event.time)].filter(Boolean).join(" · "), event.id)));
  $("hypothesis-link").disabled = !select.options.length;
  $("hypothesis-links").innerHTML = draft.links.map((link, index) => {
    const event = observations.get(link.event);
    const origin = event?.origin;
    const href = origin?.record && origin.line
      ? evidenceHref(id, { record: origin.record, line: origin.line }) : "";
    return `<div class="row"><span>${escapeHtml(event?.description || "Observation unavailable")}</span>
      <select data-hypothesis-stance="${index}" aria-label="Stance for linked observation ${index + 1}">
        <option value="supports" ${link.stance === "supports" ? "selected" : ""}>Supports</option>
        <option value="contradicts" ${link.stance === "contradicts" ? "selected" : ""}>Contradicts</option>
      </select>
      ${href ? `<a href="${escapeHtml(href)}" target="_blank" rel="noopener">Open evidence</a>` : ""}
      <button type="button" class="btn" data-hypothesis-unlink="${index}">Unlink</button></div>`;
  }).join("");
}

function renderHypothesisChecks() {
  $("hypothesis-checks").innerHTML = hypothesisView.draft.checks.map((check, index) =>
    `<div class="row"><label><input type="checkbox" data-hypothesis-check="${index}" ${check.done ? "checked" : ""}>
      ${escapeHtml(check.text)}</label><button type="button" class="btn" data-hypothesis-remove-check="${index}">Remove check</button></div>`).join("");
}

async function saveHypothesis(event) {
  event.preventDefault();
  const view = hypothesisView;
  if (!currentHypotheses(view) || !view.draft) return;
  const form = $("hypothesis-form");
  try {
    const draft = view.draft;
    const pending = $("hypothesis-check").value.trim();
    const checks = pending ? [...draft.checks, { text: pending, done: false }] : draft.checks;
    const fields = Object.fromEntries(["question", "verdict", "notes"].map(key => [key, $(`hypothesis-${key}`).value]));
    form.querySelector('button[type="submit"]').disabled = true;
    const result = await apiPost(`/api/cases/${view.id}/hypotheses`, { ...draft, ...fields, checks });
    if (!currentHypotheses(view) || view.draft !== draft) return;
    view.items = [...view.items.filter(item => item.id !== result.id), result];
    renderHypotheses(view);
    $("hypotheses-status").textContent = "Hypothesis saved.";
  } catch (error) {
    if (currentHypotheses(view)) $("hypotheses-status").textContent = error.message;
  } finally {
    form.querySelector('button[type="submit"]').disabled = false;
  }
}

async function deleteHypothesis() {
  const view = hypothesisView, draft = view?.draft;
  if (!currentHypotheses(view) || !draft?.id || !window.confirm("Remove this hypothesis?")) return;
  try {
    const params = new URLSearchParams({ revision: draft.revision });
    await apiDelete(`/api/cases/${view.id}/hypotheses/${draft.id}?${params}`);
    if (!currentHypotheses(view) || view.draft !== draft) return;
    view.items = view.items.filter(item => item.id !== draft.id);
    renderHypotheses(view);
    $("hypotheses-status").textContent = "Hypothesis removed.";
  } catch (error) {
    if (currentHypotheses(view)) $("hypotheses-status").textContent = error.message;
  }
}

function wireHypotheses() {
  $("hypotheses-open").onclick = openHypotheses;
  $("hypothesis-new").onclick = () => editHypothesis(null);
  $("hypothesis-back").onclick = () => renderHypotheses(hypothesisView);
  $("hypothesis-delete").onclick = deleteHypothesis;
  $("hypothesis-form").onsubmit = saveHypothesis;
  $("hypotheses-list").onclick = event => {
    const button = event.target.closest("[data-hypothesis]");
    if (button) editHypothesis(hypothesisView.items.find(item => item.id === button.dataset.hypothesis));
  };
  $("hypothesis-link").onclick = () => {
    const event = $("hypothesis-observation").value;
    if (!event) return;
    hypothesisView.draft.links.push({ event, stance: $("hypothesis-stance").value });
    renderHypothesisEvidence();
  };
  $("hypothesis-links").onchange = event => {
    const index = event.target.dataset.hypothesisStance;
    if (index !== undefined) hypothesisView.draft.links[index].stance = event.target.value;
  };
  $("hypothesis-links").onclick = event => {
    const index = event.target.dataset.hypothesisUnlink;
    if (index === undefined) return;
    hypothesisView.draft.links.splice(Number(index), 1);
    renderHypothesisEvidence();
  };
  $("hypothesis-add-check").onclick = () => {
    const field = $("hypothesis-check"), text = field.value.trim();
    if (!text) return;
    hypothesisView.draft.checks.push({ text, done: false });
    field.value = "";
    renderHypothesisChecks();
  };
  $("hypothesis-checks").onchange = event => {
    const index = event.target.dataset.hypothesisCheck;
    if (index !== undefined) hypothesisView.draft.checks[index].done = event.target.checked;
  };
  $("hypothesis-checks").onclick = event => {
    const index = event.target.dataset.hypothesisRemoveCheck;
    if (index === undefined) return;
    hypothesisView.draft.checks.splice(Number(index), 1);
    renderHypothesisChecks();
  };
}

document.addEventListener("DOMContentLoaded", () => {
  $("tracking-form").addEventListener("input", event => {
    const link = event.target.nextElementSibling;
    if (link?.matches(".track-proof")) link.hidden = event.target.value !== link.dataset.value;
  });
  wireHypotheses();
  for (const id of ["tracking-tags", "tracking-fp", "tracking-minutes"]) $(id).addEventListener("change", () => {
    trackingOffset = 0;
    refreshTracking();
  });
  for (const id of ["tracking-search", "tracking-machine-filter"]) $(id).addEventListener("input", () => {
    trackingOffset = 0;
    trackingRevision++;
    clearTimeout(trackingFilterTimer);
    trackingFilterTimer = setTimeout(refreshTracking, 180);
  });
  $("tracking-clear").addEventListener("click", () => { clearTrackingFilters(); refreshTracking(); });
  for (const [direction, steps] of [["prev", -1], ["next", 1]]) $(`tracking-${direction}`).addEventListener("click", () => {
    trackingOffset += steps * trackingPageSize;
    renderTrackingPage();
    $("tracking-rows").closest(".gridbody").scrollTop = 0;
    $("tracking-sheet-grid").closest(".gridbody").scrollTop = 0;
  });
  for (const panel of ["tracking-network-panel", "tracking-sequences-panel"]) $(panel).addEventListener("toggle", renderTrackingRelationships);
  $("tracking-create-action").addEventListener("click", () => {
    const context = editedObservation;
    if (!context?.savedEvent || context.caseId !== state.openCase?.id) return;
    closeModals();
    newActionWithDetails(context.savedEvent);
  });
  $("tracking-refresh-context").addEventListener("click", async () => {
    const current = editedObservation;
    if (!current?.id || current.caseId !== state.openCase?.id) return;
    const button = $("tracking-refresh-context");
    button.disabled = true;
    say("Matching the original evidence against this case…");
    try {
      const context = await apiPost(`/api/cases/${current.caseId}/tracking/events/${current.id}/context`, {});
      if (editedObservation !== current || !$("tracking-modal").classList.contains("show")) return;
      renderObservationContext(current.caseId, context);
      refreshTracking();
      say(context.summary ? "Case correlations refreshed" : "No case correlations found for this record");
    } catch (error) { say(error.message, true); }
    finally { button.disabled = false; }
  });
  $("tracking-graph").addEventListener("click", () => {
    $("graph-scope").value = "tagged";
    showTab("graph");
  });
  for (const format of ["xlsx", "docx"]) {
    $(`tracking-${format}`).addEventListener("click", async () => {
      const id = state.openCase?.id;
      if (!id) { say("Open a case first", true, "actions"); return; }
      const templateId = format === "xlsx" ? "tracking-template" : "tracking-report-template";
      const template = exportTemplateOptions(templateId, id);
      if (!template) return;
      const params = trackingParams();
      if (template.template_token) params.set("template_token", template.template_token);
      if (format === "docx") params.set("language", $("tracking-report-language").value);
      await downloadFrom(`/api/cases/${id}/tracking/export/${format}?${params}`);
    });
  }
  for (const id of ["tracking-rows", "tracking-network", "tracking-sequences"]) $(id).addEventListener("click", (event) => {
    const button = event.target.closest("[data-edit-observation]");
    const entry = displayedEvents.get(button?.dataset.editObservation);
    if (entry && state.openCase) showObservation({ caseId: state.openCase.id }, { event: entry, origin: entry.origin });
  });
  $("track-kind").addEventListener("change", showObservationFields);
  $("track-existing-tag").addEventListener("change", (event) => {
    const select = event.target;
    const tag = select.value;
    if (!tag) return;
    const field = $("track-tags");
    const tags = observationTags(field.value);
    if (!tags.some(value => value.toLowerCase() === tag.toLowerCase())) {
      field.value = observationTagText([...tags, tag]);
    }
    select.value = "";
  });
  $("track-rewrite").addEventListener("click", async () => {
    const current = editedObservation;
    const input = $("track-description");
    const description = input.value.trim();
    if (!current || !description) return;
    const button = $("track-rewrite");
    button.disabled = true;
    try {
      const suggestion = await apiPost(`/api/cases/${current.caseId}/tracking/rewrite`, { description });
      if (editedObservation !== current || state.openCase?.id !== current.caseId ||
          !$("tracking-modal").classList.contains("show")) return;
      if (input.value.trim() === description) {
        $("track-suggestion").value = suggestion.description;
        $("track-suggestion-row").hidden = false;
      }
    } catch (error) { say(error.message, true); }
    finally { button.disabled = false; }
  });
  $("track-description").addEventListener("input", () => { $("track-suggestion-row").hidden = true; });
  $("track-use-suggestion").addEventListener("click", () => {
    if ($("track-suggestion-row").hidden) return;
    $("track-description").value = $("track-suggestion").value;
    $("track-description").dispatchEvent(new Event("input", { bubbles: true }));
    $("track-suggestion-row").hidden = true;
    $("track-description").focus();
  });
  $("tracking-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const context = editedObservation;
    if (!context || state.openCase?.id !== context.caseId) return;
    const fields = Object.fromEntries(new FormData(event.target));
    fields.tags = observationTags(fields.tags);
    const { caseId, recordedPath, current, savedEvent, ...record } = context;
    if (!record.id && (!recordedPath || (current && !current()))) {
      say("The source analysis changed. Reopen the source record before saving.", true);
      return;
    }
    const submit = event.submitter;
    submit.disabled = true;
    try {
      await apiPost(`/api/cases/${caseId}/tracking/events`, {
        ...record, ...fields, recorded_path: recordedPath,
      });
      if (state.openCase?.id !== caseId || editedObservation !== context) return;
      closeModals();
      say("Observation saved");
      refreshTracking();
      if (state.analysis != null) loadRows(false);
      if ($("tab-findings").dataset.tab === "graph") buildGraph();
    } catch (error) { say(error.message, true); }
    finally { submit.disabled = false; }
  });
  $("tracking-delete").addEventListener("click", async () => {
    const current = editedObservation;
    if (!current?.id || state.openCase?.id !== current.caseId ||
        !window.confirm("Remove this observation from the investigation log?")) return;
    try {
      await apiDelete(`/api/cases/${current.caseId}/tracking/events/${current.id}`);
      if (current !== editedObservation) return;
      closeModals();
      if (state.analysis != null) loadRows(false);
      refreshTracking();
      if ($("tab-findings").dataset.tab === "graph") buildGraph();
    } catch (error) { say(error.message, true); }
  });

});

async function showScenario() {
  const id = state.openCase?.id;
  if (!id || !$("scenario-panel").open) return;
  const revision = ++scenarioRevision;
  $("scenario-status").textContent = "Reading source records…";
  $("scenario-edges").replaceChildren();
  try {
    const result = await api(`/api/cases/${id}/scenario`);
    if (state.openCase?.id !== id || revision !== scenarioRevision) return;
    const nodes = new Map(result.nodes.map(node => [node.id, node]));
    const card = node => `<div class="gitem"><button class="btn scenario-record" data-analysis="${node.analysis}" data-row="${node.row}"
      data-path="${escapeHtml(node.recorded_path || "")}" ${node.recorded_path ? "" : 'disabled title="The source identity is unavailable"'}>
      <b>${escapeHtml(node.kind)}</b> ${escapeHtml(node.detail)}
      <small>${escapeHtml([node.host, caseTime(node.time), node.source].filter(Boolean).join(" · "))}</small>
      </button><div class="gslot"></div></div>`;
    $("scenario-edges").innerHTML = result.edges.map(edge => `<div class="scenario-edge">
      ${card(nodes.get(edge.source))}<span>${escapeHtml(edge.reason)} →</span>${card(nodes.get(edge.target))}
    </div>`).join("");
    $("scenario-status").textContent = `${result.edges.length} link(s) across ${result.scanned} compatible analyses` +
      (result.limited ? " · scan limit reached" : "");
  } catch (error) {
    if (state.openCase?.id === id) $("scenario-status").textContent = error.message;
  }
}

document.addEventListener("DOMContentLoaded", () => {
  $("scenario-panel").addEventListener("toggle", showScenario);
  $("scenario-edges").addEventListener("click", event => {
    const button = event.target.closest(".scenario-record");
    if (button) graphOpenLine(Number(button.dataset.analysis), Number(button.dataset.row), button);
  });
  $("incident-open").addEventListener("click", async () => {
    const id = state.openCase?.id;
    if (!id) { say("Open a case first", true, "actions"); return; }
    try {
      const result = await api(`/api/cases/${id}/incident-context`);
      if (state.openCase?.id !== id) return;
      const form = $("incident-form");
      form.dataset.case = id;
      resetExportTemplate("intake-template", id);
      $("incident-fields").replaceChildren(...Object.entries(result.fields).map(([key, label]) => {
        const row = document.createElement("label");
        row.className = "row";
        const name = document.createElement("span");
        name.textContent = label;
        const input = document.createElement(["discovered", "severity", "incident_type"].includes(key) ? "input" : "textarea");
        input.name = key;
        input.maxLength = key === "discovered" ? 40 : 4000;
        if (input.tagName === "TEXTAREA") input.rows = 2;
        input.value = key === "discovered" ? caseTime(result.values[key]) : result.values[key] || "";
        row.append(name, input);
        return row;
      }));
      $("incident-modal").classList.add("show");
    } catch (error) { say(error.message, true); }
  });
  $("incident-form").addEventListener("submit", async event => {
    event.preventDefault();
    const id = event.target.dataset.case;
    if (state.openCase?.id !== id) return;
    const template = exportTemplateOptions("intake-template", id);
    if (!template) return;
    try {
      await apiPut(`/api/cases/${id}/incident-context`, Object.fromEntries(new FormData(event.target)));
      if (state.openCase?.id !== id) return;
      closeModals();
      const params = new URLSearchParams(template);
      const query = params.size ? `?${params}` : "";
      await downloadFrom(`/api/cases/${id}/incident-context.docx${query}`);
    } catch (error) { say(error.message, true); }
  });
});
