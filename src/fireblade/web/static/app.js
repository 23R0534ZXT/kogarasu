/* Kogarasu Host — grid client. Palette and density live in app.css. */
"use strict";

const PAGE = 200;
const GRID_COLUMN_WINDOW_THRESHOLD = 24;
let filterTimer = null;
const $ = (id) => document.getElementById(id);

// Browser storage is an optional convenience. Keep preferences for this page even
// when the browser denies storage or a quota has been reached.
const browserPreferences = (() => {
  const local = new Map();
  return {
    getItem(key) {
      if (local.has(key)) return local.get(key);
      try { return window.localStorage.getItem(key); } catch (_) { return null; }
    },
    setItem(key, value) {
      try { window.localStorage.setItem(key, value); local.delete(key); }
      catch (_) { local.set(key, String(value)); }
    },
    removeItem(key) {
      try { window.localStorage.removeItem(key); local.delete(key); }
      catch (_) { local.set(key, null); }
    },
  };
})();

/* A case is served by its own container under /case/<32 hex>/. Every absolute path
   the client asks for goes through url(), which leaves it alone when there is no
   prefix: the one-container Host behaves exactly as before. */
const CASE_PREFIX = (window.location.pathname.match(/^\/case\/[0-9a-f]{32}/) || [""])[0];
function url(path) {
  return typeof path === "string" && path.startsWith("/") && !path.startsWith("//")
    ? CASE_PREFIX + path
    : path;
}

const state = {
  offline: null,
  cases: [],
  openCase: null,      // case detail
  analysis: 0,         // index in the open case
  columns: [],
  rows: [],
  total: 0,
  offset: 0,
  search: "",
  filters: [],         // [{column, operator, value}]
  sort: null,
  descending: false,
  widths: {},
  selected: null,
  bookmarks: new Map(), // row notes in the mounted grid window
  bookmarkCount: 0,     // all row bookmarks in this analysis
  cellNotes: new Map(),
  bookmarksOnly: false,
  groups: [],          // column indexes, outer first
  groupBranches: new Set(),
  expandAll: false,    // paginated outline of group headers and evidence rows
  interval: "",        // date interval applied to the grouped column
  expression: null,    // FilterGroup sent to the core
  path: [],            // drill-down values
  multiSort: [],       // [{column, descending, kind}] in application order
  sortType: "text",    // how a click on a header compares: text, number or timestamp
  hidden: new Set(),    // column indexes hidden by the analyst
  caseHidden: new Set(), // case-wide names resolved against the current grid
  hiddenEmpty: new Set(), // automatically hidden in the current filter and group scope
  shownEmpty: new Set(),  // explicitly shown while automatic hiding is enabled
  hideEmpty: false,
  gridHideEmpty: false,
  gridEmptyOverride: null,
  branchEmptyModes: [],
  emptyScan: null,
  pinned: new Set(),    // column indexes frozen on the left
  pinnedRight: new Set(), // column indexes frozen on the right
  colOrder: [],         // the order the analyst gave the columns (header indexes; the row id stays first)
  selection: new Set(), // row ids selected on this page (Shift extends, Ctrl toggles)
  anchor: null,         // the row a Shift-click extends from
  summaries: [],        // [{column, operation, kind, footer}] shown beside each group
  totalSummaries: [],   // the same, over the whole filtered analysis (the totals line)
  footerMode: "hidden", // a group's summaries under its rows: hidden, expanded or always
  showTotal: true,      // show the totals line
  order: "",            // how the groups are ordered: count, value or a summary
  orderDesc: true,
  orderSummary: 0,
  payload: null,        // the last rows answer, kept for its summary labels
  timestamps: [],       // columns the case marks as dates
  filterOps: {},        // column -> the comparison its filter field uses
  styles: {},           // {row id: [indexes into ruleSet]} — the rules each row of the page matched
  ruleSet: [],          // the rules the page was evaluated against, as each paints
};

/* ---------- the recognised import profile ---------- */

async function applyDetectedProfile() {
  if (!state.openCase) { say("Open a case first", true); return; }
  const grid = capturedGrid();
  const note = $("profile-note");
  note.textContent = "Reading the profile…";
  try {
    const found = await api(`${grid.path}/profile${recordedQuery(grid.recordedPath)}`);
    if (!grid.current()) return;
    if (!found.matched) {
      note.textContent = "No import profile matches the columns in this grid.";
      commandResult(note.textContent);
      return;
    }
    const applied = await apiPost(`${grid.path}/profile`, {recorded_path: grid.recordedPath});
    if (!grid.current()) return;
    note.textContent = `${applied.profile}: ${applied.timestamps.length} date column(s), `
      + `${applied.booleans.length} boolean(s)`
      + (applied.sort ? `, sorted by ${applied.sort}` : "")
      + `, ${applied.rules} colour rule(s), ${applied.derived || 0} derived column(s) added`;
    if (await loadRows(true) && grid.current()) commandResult(`Profile applied: ${note.textContent}`);
  } catch (error) {
    if (!grid.current()) return;
    note.textContent = error.message;
    commandResult(error.message, true);
  }
}

/* ---------- analysing a disk ---------- */

let diskCapacity = null;
let diskSpaceFree = null;

function openDiskDialog(source = "", kind = "mounted", imageId = "") {
  if (!state.openCase) { say("Open a case first", true); return; }
  const caseId = state.openCase.id;
  const capacity = { loading: true, imageId };
  diskCapacity = capacity;
  diskSpaceFree = null;
  $("disk-source").value = source;
  $("disk-source").readOnly = Boolean(imageId);
  $("disk-kind").value = kind;
  updateDiskKeyField();
  $("disk-kind").disabled = Boolean(imageId);
  $("disk-modal").classList.add("show");
  $("disk-start").disabled = true;
  const current = () => diskCapacity === capacity && state.openCase?.id === caseId;
  loadImportCapacity("disk", capacity, current).then(() => {
    if (current()) $("disk-start").disabled = false;
  });
  refreshDiskSpace(0);
}

function updateDiskKeyField() {
  const mounted = $("disk-kind").value === "mounted";
  $("disk-key-row").hidden = mounted;
  $("disk-mounted-note").hidden = !mounted;
  $("disk-recovery-key").value = "";
}

async function startDiskAnalysis() {
  const caseId = state.openCase?.id;
  if (!caseId || diskCapacity?.loading) return;
  const source = $("disk-source").value.trim();
  if (!source) { say("Give the volume or image to analyse", true); return; }
  const kind = $("disk-kind").value;
  const options = diskCapacity?.imageId ? { image_id: diskCapacity.imageId, kind } : { source, kind };
  if (kind !== "mounted") {
    const key = $("disk-recovery-key").value || diskExplorer?.keys.get(diskCapacity?.imageId);
    if (key) options.recovery_key = key;
  }
  if (diskCapacity?.available) options.parsing_threads = $("disk-threads").valueAsNumber;
  const revision = caseOpenRevision;
  const operation = createOperation("import", "Importing", caseId);
  say("Preparing the disk walk…");
  try {
    const started = await apiPost(`/api/cases/${caseId}/disk-jobs`, options);
    delete options.recovery_key;
    const outcome = await followImportJob(started.job, operation);
    finishOperation(operation);
    if (state.openCase?.id !== caseId || revision !== caseOpenRevision || !operation.foreground) {
      await refreshBackgroundImport(caseId);
      rememberMessage(`${operation.caseName}: disk analysis ${outcome.status}`, outcome.status !== "complete");
      return;
    }
    addAnalysedDisk(caseId, outcome.result?.image);
    await openCase(caseId);
    if (["complete", "complete_with_warnings"].includes(outcome.status)) {
      const disk = (outcome.result && outcome.result.disk) || {};
      const errors = disk.errors || [];
      for (const error of errors) rememberMessage(error, true);
      const warning = outcome.status === "complete_with_warnings";
      const notice = [warning && outcome.message, outcome.result?.notice, outcome.result?.image_warning]
        .filter(Boolean).join(" ");
      say(`Disk analysed: ${disk.visited ?? 0} path(s) visited, ${disk.extracted ?? 0} artifact(s), `
        + `${(outcome.result && outcome.result.analyses_added) || 0} analysis(es) added`
        + (errors.length ? `, ${errors.length} error(s) — see Messages` : "")
        + (notice ? ` — ${notice}` : ""), warning || errors.length > 0);
    } else {
      say(outcome.message || outcome.error || outcome.status, true);
    }
  } catch (error) {
    finishOperation(operation, error.message, true);
  }
}

/* ---------- reading a file again ---------- */

const retryState = { files: [], readers: [], caseId: null };

const retryReaderOption = reader =>
  `<option value="${reader}">${reader === "sqlite" ? "SQLite (raw tables)" : reader}</option>`;
const retryFile = (path, collection) => retryState.files.find(entry =>
  entry.path === path && entry.collection === collection);

function reportFilter() {
  return $("report-filter").value || "unread";
}

function renderRetryList() {
  const caseId = retryState.caseId;
  const filter = reportFilter();
  const files = retryState.files.filter((item) => {
    if (filter === "all") return true;
    if (filter === "aside") return item.ignored;
    if (filter === "imported") return item.status === "complete" && !item.ignored;
    if (filter === "duplicate") return item.status === "duplicate";
    if (item.ignored) return false;
    // A file only the generic reader read stays here: a reader the analyst names may read it better.
    const generic = (item.tools || []).length === 1 && ["Files", "Inventory"].includes(item.tools[0]);
    return generic || (item.status !== "complete" && item.status !== "companion");
  });
  const aside = retryState.files.filter((item) => item.ignored).length;
  $("report-summary").textContent = `${retryState.files.length} file(s) in the reports`
    + (aside ? `, ${aside} set aside` : "");
  $("retry-list").innerHTML = files.length
    ? files.map((item) => `<div class="retry-line${item.ignored ? " aside" : ""}" data-collection="${escapeHtml(item.collection)}">
        <input type="checkbox" data-retry-tick="${escapeHtml(item.path)}" title="Tick to read it with the reader chosen above">
        <span class="retry-path" title="${escapeHtml(item.path)}">${escapeHtml(item.path.split(/[\\/]/).pop())}
          <em>${escapeHtml(["Files", "Inventory"].includes((item.tools || []).join()) && item.status === "complete" ? "read generically" : item.status)}${item.ignored ? " · set aside" : ""}${item.reason ? " — " + escapeHtml(item.reason) : ""}</em></span>
        <span class="pin">
          <select data-retry-reader="${escapeHtml(item.path)}">${retryState.readers.map(retryReaderOption).join("")}</select>
          <button class="btn" data-retry-run="${escapeHtml(item.path)}">Read</button>
          <button class="btn" data-report-aside="${escapeHtml(item.path)}"
            data-collection="${escapeHtml(item.collection)}" data-ignored="${item.ignored ? "1" : ""}"
            >${item.ignored ? "Bring back" : "Set aside"}</button>
          <button class="btn" data-report-remove="${escapeHtml(item.path)}"
            data-collection="${escapeHtml(item.collection)}">Remove</button>
        </span></div>`).join("")
    : '<div class="emptygrid">Nothing matches this filter in the collection reports.</div>';
  $("retry-bulk-reader").innerHTML = retryState.readers.map(retryReaderOption).join("");
  $("retry-list").querySelectorAll("[data-retry-run]").forEach((node) => {
    node.addEventListener("click", () => runRetry(node.dataset.retryRun,
      node.parentElement.querySelector("[data-retry-reader]").value,
      node.closest(".retry-line").dataset.collection));
  });
  $("retry-list").querySelectorAll("[data-report-aside]").forEach((node) => {
    node.addEventListener("click", () => setFileAside(node.dataset.collection,
      node.dataset.reportAside, !node.dataset.ignored, caseId));
  });
  $("retry-list").querySelectorAll("[data-report-remove]").forEach((node) => {
    node.addEventListener("click", async () => {
      const outcome = await removeCollectedFile(node.dataset.collection, node.dataset.reportRemove, caseId);
      if (outcome) say(outcome.text, Boolean(outcome.error));
    });
  });
}

async function loadReports() {
  const caseId = state.openCase?.id;
  const revision = caseOpenRevision;
  if (!caseId) return;
  const [unread, files] = await Promise.all([
    api(`/api/cases/${encodeURIComponent(caseId)}/unread`),
    api(`/api/cases/${encodeURIComponent(caseId)}/collection-files`),
  ]);
  if (state.openCase?.id !== caseId || revision !== caseOpenRevision) return;
  retryState.caseId = caseId;
  retryState.files = (files.files || []).length ? files.files : (unread.files || []);
  retryState.readers = unread.readers || ["text"];
  renderRetryList();
}

async function setFileAside(collection, path, ignored, caseId = state.openCase?.id) {
  if (!caseId || state.openCase?.id !== caseId) return;
  try {
    await apiPost(`/api/cases/${caseId}/collection-files/aside`,
      { collection, path, ignored });
    if (state.openCase?.id !== caseId) return;
    if ($("retry-modal").classList.contains("show") && retryState.caseId === caseId) await loadReports();
    if (state.openCase?.id !== caseId) return;
    say(ignored ? `Set aside: ${path.split(/[\\/]/).pop()}` : `Back in the counts: ${path.split(/[\\/]/).pop()}`);
  } catch (error) {
    say(error.message, true);
  }
}

async function removeCollectedFile(collection, path, caseId = state.openCase?.id, retireAnalyses = false) {
  if (!caseId || state.openCase?.id !== caseId) return null;
  const name = path.split(/[\\/]/).pop();
  if (!window.confirm(`Delete the imported copy of ${name} from case storage? `
    + (retireAnalyses ? "Its exclusive analysis views will be closed; shared grids are kept. " : "")
    + `Parsed results and its recorded hash stay in the case. Deletion is refused if the file changed since collection.`)) return null;
  try {
    const payload = await apiPost(`/api/cases/${caseId}/collection-files/remove`,
      { collection, path, ...(retireAnalyses ? {retire_analyses: true} : {}) });
    if (state.openCase?.id !== caseId) return null;
    if ($("retry-modal").classList.contains("show") && retryState.caseId === caseId) await loadReports();
    if (state.openCase?.id !== caseId) return null;
    return { text: `Deleted: ${name} (${payload.status}, ${String(payload.sha256).slice(0, 12)}…)`
      + (payload.warning ? ` — ${payload.warning}` : ""), warning: payload.warning };
  } catch (error) {
    return { text: error.message, error: true };
  }
}

async function openRetry() {
  if (!state.openCase) { say("Open a case first", true); return; }
  retryState.caseId = null;
  retryState.files = [];
  $("retry-list").innerHTML = '<div class="emptygrid">Reading the collection reports…</div>';
  $("retry-modal").classList.add("show");
  try {
    await loadReports();
  } catch (error) {
    $("retry-list").innerHTML = "";
    say(error.message, true);
  }
}

/* Tick all / none, and one reader for every ticked file, as the desktop's import history does. */
async function runRetryTicked() {
  const caseId = retryState.caseId;
  if (!caseId || state.openCase?.id !== caseId) return;
  const revision = caseOpenRevision;
  const ticked = [...$("retry-list").querySelectorAll("input[data-retry-tick]:checked")]
    .map(box => retryFile(box.dataset.retryTick, box.closest(".retry-line").dataset.collection)).filter(Boolean);
  if (!ticked.length) { say("Tick at least one file first", true); return; }
  const reader = $("retry-bulk-reader").value;
  closeModals();
  let done = 0;
  for (const item of ticked) {
    try {
      await apiPost(`/api/cases/${caseId}/collections/${encodeURIComponent(item.collection)}/retry`,
        { path: item.path, reader });
      done += 1;
    } catch (error) {
      rememberMessage(`${operationLabel(caseId)} — ${item.path.split(/[\\/]/).pop()}: ${error.message}`, true);
    }
  }
  const message = `${done} of ${ticked.length} file(s) read with ${reader}`;
  if (state.openCase?.id === caseId && revision === caseOpenRevision) {
    await openCase(caseId);
    if (state.openCase?.id === caseId) say(message);
  } else rememberMessage(`${operationLabel(caseId)}: ${message}`);
}

async function runRetry(path, reader, collection) {
  const caseId = retryState.caseId;
  const revision = caseOpenRevision;
  const item = retryFile(path, collection);
  if (!item || !caseId || state.openCase?.id !== caseId) return;
  closeModals();
  say(`Reading ${item.path.split(/[\\/]/).pop()} with ${reader}…`);
  try {
    const payload = await apiPost(
      `/api/cases/${caseId}/collections/${encodeURIComponent(item.collection)}/retry`,
      { path: item.path, reader });
    const message = `Read with ${payload.reader}: ${payload.status}`
      + (payload.error ? ` — ${payload.error}` : "")
      + `, ${payload.analyses_added} analysis(es) added`;
    if (state.openCase?.id === caseId && revision === caseOpenRevision) {
      await openCase(caseId, payload.first_analysis);
      if (state.openCase?.id === caseId) say(message);
    } else rememberMessage(`${operationLabel(caseId)}: ${message}`);
  } catch (error) {
    rememberMessage(`${operationLabel(caseId)}: ${error.message}`, true);
    if (state.openCase?.id === caseId) say(error.message, true);
  }
}

/* ---------- display preferences ---------- */

/* Kept in the browser: they say how this analyst reads the data, not what the
   case contains. The desktop stores the same three choices in its profile. */
const copyPrefs = { headers: true, dateFormat: "source", pattern: "", rightCopy: false, details: "bottom", tree: "right", detailsVisible: true, treeVisible: null, timeline: "tab", pins: [], notePinned: true };

function loadCopyPrefs() {
  try {
    const stored = JSON.parse(browserPreferences.getItem("fireblade.display") || "{}");
    if (typeof stored.headers === "boolean") copyPrefs.headers = stored.headers;
    if (["source", "iso", "iso7", "custom"].includes(stored.dateFormat)) copyPrefs.dateFormat = stored.dateFormat;
    if (typeof stored.pattern === "string") copyPrefs.pattern = stored.pattern.slice(0, 120);
    if (typeof stored.rightCopy === "boolean") copyPrefs.rightCopy = stored.rightCopy;
    if (typeof stored.notePinned === "boolean") copyPrefs.notePinned = stored.notePinned;
    for (const panel of ["details", "tree"]) {
      if (["left", "right", "top", "bottom"].includes(stored[panel])) copyPrefs[panel] = stored[panel];
      const visible = panel + "Visible";
      if (typeof stored[visible] === "boolean") copyPrefs[visible] = stored[visible];
    }
    if (["tab", "left", "right"].includes(stored.timeline)) copyPrefs.timeline = stored.timeline;
    if (Array.isArray(stored.pins)) copyPrefs.pins = stored.pins.filter((name) => typeof name === "string").slice(0, 32);
  } catch (_) { /* a first visit, or storage disabled */ }
}

function applyTreePosition() {
  const work = document.querySelector(".work");
  for (const side of ["left", "top", "bottom"]) work.classList.toggle("tree-" + side, copyPrefs.tree === side);
  syncArtifacts();
}

function applyDetailsPosition() {
  const view = $("analysis-view");
  if (!view) return;
  for (const side of ["left", "right", "top"]) {
    view.classList.toggle("details-" + side, copyPrefs.detailsVisible && copyPrefs.details === side);
  }
  view.classList.toggle("details-hidden", !copyPrefs.detailsVisible);
  $("details").style.display = copyPrefs.detailsVisible ? "" : "none";
  $("details-toggle").setAttribute("aria-expanded", String(copyPrefs.detailsVisible));
  syncDockControls("details", copyPrefs.detailsVisible);
}

function syncDockControls(panel, visible) {
  for (const prefix of ["workspace", "prefs"]) {
    $(prefix + "-" + panel).value = visible ? copyPrefs[panel] : "hidden";
  }
}

function changeDock(panel, side) {
  copyPrefs[panel + "Visible"] = side !== "hidden";
  if (side !== "hidden") copyPrefs[panel] = side;
  saveCopyPrefs();
  if (panel === "tree") applyTreePosition();
  else applyDetailsPosition();
}

function wireTreeDockDrag() {
  const handle = $("artifacts").querySelector(".head span");
  const work = document.querySelector(".work");
  let drag = null;
  const edge = event => {
    const bounds = work.getBoundingClientRect();
    if (event.clientX < bounds.left || event.clientX > bounds.right ||
        event.clientY < bounds.top || event.clientY > bounds.bottom) return "";
    return Object.entries({ left: event.clientX - bounds.left, right: bounds.right - event.clientX,
      top: event.clientY - bounds.top, bottom: bounds.bottom - event.clientY })
      .sort((a, b) => a[1] - b[1])[0][0];
  };
  handle.addEventListener("pointerdown", event => {
    if (event.button !== 0) return;
    drag = { pointer: event.pointerId, x: event.clientX, y: event.clientY, moved: false };
    handle.setPointerCapture(event.pointerId);
    event.preventDefault();
  });
  handle.addEventListener("pointermove", event => {
    if (!drag || drag.pointer !== event.pointerId) return;
    drag.moved ||= Math.hypot(event.clientX - drag.x, event.clientY - drag.y) > 6;
    if (drag.moved) work.dataset.treeDockPreview = edge(event);
  });
  const stop = event => {
    if (!drag || drag.pointer !== event.pointerId) return;
    const side = event.type === "pointerup" && drag.moved ? edge(event) : "";
    drag = null;
    delete work.dataset.treeDockPreview;
    if (side) changeDock("tree", side);
  };
  for (const type of ["pointerup", "pointercancel", "lostpointercapture"]) handle.addEventListener(type, stop);
}

function saveCopyPrefs() {
  try {
    browserPreferences.setItem("fireblade.display", JSON.stringify(copyPrefs));
  } catch (_) { /* nothing to do: the choice lives for this page only */ }
}

/* One timestamp, written the way the analyst asked for it. A value that is not a
   date is left exactly as the source wrote it. */

function formatTimestamp(text, mode) {
  if (mode === "source" || text === null || text === undefined) return text;
  const raw = String(text).trim();
  const match = raw.match(/^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2}):(\d{2})(?:\.(\d+))?(Z|[+-]\d{2}:?\d{2})?$/);
  if (!match) return text;
  const [, year, month, day, hour, minute, second, fraction = "", zone] = match;
  const stamp = `${year}-${month}-${day}T${hour}:${minute}:${second}`;
  const tail = mode === "iso7" ? "." + (fraction + "0000000").slice(0, 7) : "";
  return `${stamp}${tail}${zone || "Z"}`;
}

/* ---------- messages ---------- */

/* The window's own log: every line the status bar showed, newest first. */
const messageLog = [];

function rememberMessage(text, error, links = []) {
  messageLog.unshift({ when: caseTime(new Date()),
                       text: String(text || ""), error: Boolean(error), links });
  if (messageLog.length > 500) messageLog.length = 500;
}

function openMessages() {
  $("messages-list").innerHTML = messageLog.length
    ? messageLog.map((item) => `<div class="message ${item.error ? "bad" : ""}">
        <span class="when">${escapeHtml(item.when)}</span>
        <span>${escapeHtml(item.text)}${item.links.map(link =>
          ` · <a href="${escapeHtml(url(link.url))}" target="_blank" rel="noopener">${escapeHtml(link.label)}</a>`).join("")}</span></div>`).join("")
    : '<div class="emptygrid">Nothing reported yet.</div>';
  $("messages-modal").classList.add("show");
}

/* ---------- commands ---------- */

/* Index the menu commands and the active workspace once per opening. Actions that
   have several entry points share a result, but retain their alternative search terms. */
function paletteEntries() {
  const entries = new Map();
  const views = { "cases-list": "cases", "show-timeline": "timeline", "show-imports": "imports", "show-ioc": "ioc" };
  function add(key, node, label, context, shortcut = "") {
    label = label.replace(/\s+/g, " ").trim();
    if (!label) return;
    const terms = [label, context, shortcut].join(" ").toLowerCase();
    const previous = entries.get(key);
    if (previous) {
      previous.terms += " " + terms;
    } else {
      entries.set(key, { node, label, context, shortcut, terms });
    }
  }
  for (const tab of workspaceTabs()) {
    if (tab.id === "tab-findings") continue;
    add("view-" + tab.dataset.tab, tab, "Show " + (tab.getAttribute("aria-label") || tab.textContent), "Workspace");
  }
  for (const item of document.querySelectorAll("[data-finding-view]")) {
    add("view-" + item.dataset.findingView, item, "Show " + item.textContent, "Workspace");
  }
  const menus = [...document.querySelectorAll(".menubar .menu")];
  const grid = $("grid-tools");
  if (!grid.disabled && grid.getClientRects().length) menus.push($("grid-menu"));
  for (const menu of menus) {
    const trigger = document.querySelector(`[data-menu="${menu.dataset.for}"]`);
    const context = (trigger.getAttribute("aria-label") || trigger.textContent).trim();
    for (const item of menuItems(menu, { includeCollapsed: true })) {
      if (!item.hasAttribute("data-act") || item.matches("[aria-disabled=true]") || item.dataset.act === "palette") continue;
      const key = item.dataset.act;
      const shortcut = item.querySelector(".key")?.textContent || "";
      const label = item.closest("details") ? item.getAttribute("aria-label") : null;
      const text = shortcut ? item.textContent.slice(0, -shortcut.length) : item.textContent;
      add(views[key] ? "view-" + views[key] : key, item, label || text, context, shortcut);
    }
  }
  for (const node of document.querySelectorAll(".app button[data-act], .app button[id]")) {
    if (node.disabled || node.closest(".modal, .menu, #doctabs") || !node.getClientRects().length) continue;
    const key = node.dataset.act || node.id;
    const tab = node.closest("[role=tabpanel]")?.getAttribute("aria-labelledby");
    add(views[key] ? "view-" + views[key] : key, node,
        node.getAttribute("aria-label") || node.textContent, tab ? $(tab).textContent : "Workspace");
  }
  return [...entries.values()];
}

const commandState = { entries: [], shown: [], active: -1 };

function selectPaletteItem(position) {
  const list = $("palette-list");
  list.querySelector('[aria-selected=true]')?.setAttribute("aria-selected", "false");
  commandState.active = position;
  const item = list.children[position];
  const input = $("palette-input");
  if (!item?.hasAttribute("data-palette")) {
    input.removeAttribute("aria-activedescendant");
    return;
  }
  item.setAttribute("aria-selected", "true");
  input.setAttribute("aria-activedescendant", item.id);
  item.scrollIntoView({ block: "nearest" });
}

function renderPalette() {
  const query = $("palette-input").value.trim().toLowerCase();
  const words = query.split(/\s+/);
  commandState.shown = commandState.entries.filter(entry => words.every(word => entry.terms.includes(word)));
  if (query) {
    const rank = entry => entry.label.toLowerCase().startsWith(query) ? 0
      : entry.label.toLowerCase().includes(query) || entry.shortcut.toLowerCase() === query ? 1 : 2;
    commandState.shown.sort((left, right) => rank(left) - rank(right));
  }
  $("palette-list").innerHTML = commandState.shown.length
    ? commandState.shown.map((item, index) => `<div class="palette-item" role="option" aria-selected="false"
        id="palette-item-${index}" data-palette="${index}"><span>${escapeHtml(item.label)}</span>
        <small>${escapeHtml(item.context)}</small>${item.shortcut ? `<kbd>${escapeHtml(item.shortcut)}</kbd>` : ""}</div>`).join("")
    : '<div class="emptygrid">No command matches.</div>';
  selectPaletteItem(commandState.shown.length ? 0 : -1);
}

function runPalette(position) {
  const entry = commandState.shown[position];
  if (!entry) return;
  closeModals();
  entry.node.click();
}

function openPalette() {
  commandState.entries = paletteEntries();
  $("palette-input").value = "";
  $("palette-modal").classList.add("show");
  renderPalette();
  $("palette-input").focus();
}

/* ---------- open analyses ---------- */

let analysesDialog = null;

async function openAnalysesDialog() {
  const caseId = state.openCase?.id;
  if (!caseId) { say("Open a case first", true); return; }
  const context = { caseId, revision: caseOpenRevision, busy: false, entries: [] };
  analysesDialog = context;
  $("analyses-list").textContent = "Reading analyses…";
  $("analyses-save").disabled = true;
  $("analyses-modal").classList.add("show");
  try {
    const answers = await api(`/api/cases/${encodeURIComponent(caseId)}`);
    if (!analysesDialogCurrent(context)) return;
    context.entries = answers.analyses || [];
    renderAnalysesDialog(context);
  } catch (error) {
    if (analysesDialogCurrent(context)) say(error.message, true);
  }
}

function analysesDialogCurrent(context) {
  return context && analysesDialog === context && state.openCase?.id === context.caseId &&
    caseOpenRevision === context.revision && $("analyses-modal").classList.contains("show");
}

function arrangeAnalysisButtons(context) {
  const lines = [...$("analyses-list").querySelectorAll("[data-analysis-line]")];
  for (const line of lines) {
    line.querySelector("[data-analysis-up]").disabled = context.busy || !line.previousElementSibling;
    line.querySelector("[data-analysis-down]").disabled = context.busy || !line.nextElementSibling;
    line.querySelector("[data-analysis-close]").disabled = context.busy;
    line.querySelector("[data-analysis-open]").disabled = context.busy;
  }
  $("analyses-save").disabled = context.busy || !lines.length;
}

function renderAnalysesDialog(context) {
  const entries = context.entries;
  $("analyses-list").innerHTML = entries.map(item => `
    <div class="analysis-line" data-analysis-line="${item.index}">
      <span class="analysis-name${item.recorded_path === currentAnalysis()?.recorded_path ? " sel" : ""}"
        title="${escapeHtml(item.path || "")}">${escapeHtml(item.label)}</span>
      <span class="pin">
        <button class="btn" data-analysis-open="${item.index}">Open</button>
        <button class="btn" data-analysis-up="${item.index}" aria-label="Move ${escapeHtml(item.label)} up">↑</button>
        <button class="btn" data-analysis-down="${item.index}" aria-label="Move ${escapeHtml(item.label)} down">↓</button>
        <button class="btn" data-analysis-close="${item.index}">Close</button>
      </span></div>`).join("") || '<div class="emptygrid">No analysis in this case.</div>';
  arrangeAnalysisButtons(context);
  $("analyses-list").querySelectorAll("[data-analysis-open]").forEach(node => {
    node.addEventListener("click", async () => {
      if (!analysesDialogCurrent(context) || context.busy) return;
      const entry = entries.find(item => item.index === Number(node.dataset.analysisOpen));
      context.busy = true;
      arrangeAnalysisButtons(context);
      try {
        const detail = await api(`/api/cases/${context.caseId}`);
        if (!analysesDialogCurrent(context)) return;
        const resolved = detail.analyses.find(item => item.recorded_path === entry.recorded_path);
        if (!resolved) throw new Error("The analysis is no longer open. Refresh the case.");
        closeModals();
        if (await openCase(context.caseId, entry.recorded_path) &&
            state.openCase?.id === context.caseId && currentAnalysis()?.recorded_path === entry.recorded_path) {
          say(`Analysis ${state.analysis + 1} opened`);
        }
      } catch (error) { if (state.openCase?.id === context.caseId) say(error.message, true); }
      finally { if (analysesDialogCurrent(context)) { context.busy = false; arrangeAnalysisButtons(context); } }
    });
  });
  $("analyses-list").querySelectorAll("[data-analysis-up], [data-analysis-down]").forEach(node => {
    node.addEventListener("click", () => {
      if (!analysesDialogCurrent(context) || context.busy) return;
      const line = node.closest("[data-analysis-line]");
      if (node.hasAttribute("data-analysis-up")) line.previousElementSibling?.before(line);
      else line.nextElementSibling?.after(line);
      arrangeAnalysisButtons(context);
      (node.disabled ? line.querySelector("[data-analysis-up]:enabled, [data-analysis-down]:enabled") : node)?.focus();
      say("Order changed — save it to keep it");
    });
  });
  $("analyses-list").querySelectorAll("[data-analysis-close]").forEach(node => {
    node.addEventListener("click", async () => {
      if (!analysesDialogCurrent(context) || context.busy) return;
      const index = Number(node.dataset.analysisClose);
      const entry = entries.find(item => item.index === index);
      context.busy = true;
      arrangeAnalysisButtons(context);
      try {
        await apiDelete(`/api/cases/${context.caseId}/analyses/${index}${recordedQuery(entry.recorded_path)}`);
        if (!analysesDialogCurrent(context)) return;
        closeModals();
        await openCase(context.caseId);
        if (state.openCase?.id === context.caseId) say("Analysis closed in the case");
      } catch (error) { if (analysesDialogCurrent(context)) say(error.message, true); }
      finally { if (analysesDialogCurrent(context)) { context.busy = false; arrangeAnalysisButtons(context); } }
    });
  });
}

async function saveAnalysesOrder() {
  const context = analysesDialog;
  if (!analysesDialogCurrent(context) || context.busy) return;
  const order = [...$("analyses-list").querySelectorAll("[data-analysis-line]")]
    .map(item => Number(item.dataset.analysisLine));
  context.busy = true;
  arrangeAnalysisButtons(context);
  try {
    const payload = await apiPost(`/api/cases/${context.caseId}/analyses/reorder`,
      { order, expected_paths: context.entries.map(item => item.recorded_path) });
    if (!analysesDialogCurrent(context)) return;
    closeModals();
    await openCase(context.caseId);
    if (state.openCase?.id === context.caseId) say(`Order saved: ${payload.analyses} analysis(es)`);
  } catch (error) {
    if (analysesDialogCurrent(context)) say(error.message, true);
  } finally {
    if (analysesDialogCurrent(context)) { context.busy = false; arrangeAnalysisButtons(context); }
  }
}

/* ---------- case history ---------- */

async function openCaseHistory(identifier = state.openCase?.id) {
  if (!identifier) { say("Open a case first", true); return; }
  $("history-modal").dataset.caseId = identifier;
  $("history-list").innerHTML = '<div class="emptygrid">Reading the history…</div>';
  $("history-modal").classList.add("show");
  try {
    const payload = await api(`/api/cases/${encodeURIComponent(identifier)}/history`);
    if ($("history-modal").dataset.caseId !== identifier) return;
    $("history-list").innerHTML = (payload.entries || []).length
      ? payload.entries.map((item) => `<div class="analysis-line">
          <span class="analysis-name" title="${escapeHtml(payload.folder + "/" + item.name)}">${escapeHtml(caseTime(item.when, state.cases.find(item => item.id === identifier)?.display_timezone || "UTC"))} — ${escapeHtml(item.label || item.name)}</span>
          <span class="pin"><button class="btn" data-history-restore="${escapeHtml(item.name)}">Restore</button></span>
        </div>`).join("")
      : '<div class="emptygrid">No recorded state for this case yet.</div>';
    $("history-list").querySelectorAll("[data-history-restore]").forEach((node) => {
      node.addEventListener("click", () => restoreHistory(identifier, node.dataset.historyRestore));
    });
  } catch (error) {
    $("history-list").innerHTML = "";
    say(error.message, true);
  }
}

async function restoreHistory(identifier, name) {
  if (!window.confirm(`Restore the state ${name}? The present state is kept in the same folder first.`)) return;
  try {
    await flushLayouts();
    const payload = await apiPost(
      `/api/cases/${identifier}/history/${encodeURIComponent(name)}/restore`, {});
    closeModals();
    await openCase(identifier);
    say(`State restored: ${payload.analyses} analysis(es), updated ${caseTime(payload.updated, state.cases.find(item => item.id === identifier)?.display_timezone || "UTC")}`);
  } catch (error) {
    say(error.message, true);
  }
}

/* ---------- small helpers ---------- */

function responseError(response, payload) {
  const detail = payload?.detail ?? payload?.error ?? response.statusText;
  const messageText = value => typeof value === "string" ? value : "";
  const message = typeof detail === "string" ? detail
    : Array.isArray(detail) ? detail.map(item => typeof item === "string" ? item :
      [Array.isArray(item?.loc) ? item.loc.filter(part => ["string", "number"].includes(typeof part)).join(".") : "",
        messageText(item?.msg) || messageText(item?.message) || "Invalid value"]
        .filter(Boolean).join(": ")).join(" · ")
    : messageText(detail?.message) || messageText(detail?.msg) || "The service could not complete the request.";
  return Object.assign(new Error(message || `HTTP ${response.status}`), { status: response.status });
}

async function hostFetch(path, options) {
  try { return await fetch(url(path), options); }
  catch (error) {
    if (error.name === "AbortError") throw error;
    const message = error.name === "TimeoutError" ? "The service request timed out."
      : "Could not connect to the service. Check the connection and try again.";
    throw Object.assign(new Error(message, {cause: error}), {status: 0});
  }
}

async function apiJson(response) {
  let payload;
  try {
    payload = response.status === 204 ? {} : await response.json();
  } catch (error) {
    if (error.name === "AbortError") throw error;
    if (response.ok) throw Object.assign(
      new Error("The service returned an unreadable response.", {cause: error}), {status: response.status});
  }
  if (!response.ok) throw responseError(response, payload);
  return payload;
}

async function api(path, options = {}) {
  return apiJson(await hostFetch(path, { ...options, headers: { Accept: "application/json", ...options.headers } }));
}

async function apiAbortable(path, signal, body) {
  const options = { headers: { Accept: "application/json" }, signal };
  if (body !== undefined) {
    options.method = "POST";
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  return apiJson(await hostFetch(path, options));
}

function say(message, error, view = "") {
  if (view && !$(`tab-${view}`).classList.contains("active")) return;
  const node = $("status");
  node.dataset.view = view;
  node.textContent = message;
  node.title = message;
  node.classList.toggle("err", Boolean(error));
  // The Messages window is the same log, kept: nothing is reported nowhere.
  rememberMessage(message, error);
}

let commandResultTimer;
function commandResult(message, error = false) {
  say(message, error);
  const notice = $("command-result");
  notice.textContent = message;
  notice.hidden = false;
  clearTimeout(commandResultTimer);
  commandResultTimer = setTimeout(() => { notice.hidden = true; }, 6500);
}

function escapeHtml(value) {
  return String(value).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

const FILTER_PREFIX = { eq: "= ", ne: "!= ", gt: "> ", ge: ">= ", lt: "< ", le: "<= ",
                       starts: "^ ", ends: "$ ", contains: "", empty: "empty", not_empty: "notempty" };

function filterPrefix(operator) {
  return FILTER_PREFIX[operator] === undefined ? "" : FILTER_PREFIX[operator];
}

/* The comparisons a column filter offers: the core's own, with the glyph the small button shows. */
const FILTER_GLYPHS = { contains: "≈", not_contains: "≉", eq: "=", ne: "≠", starts: "^", ends: "$",
  regex: ".*", gt: ">", ge: "≥", lt: "<", le: "≤", empty: "∅", not_empty: "●" };
const FILTER_OPERATORS = [
  ["contains", "≈", "contains"], ["not_contains", "≉", "does not contain"],
  ["eq", "=", "equals (exact)"], ["ne", "≠", "differs from (exact)"],
  ["starts", "^", "starts with"], ["ends", "$", "ends with"],
  ["regex", ".*", "matches the regular expression"],
  ["gt", ">", "number greater than"], ["ge", "≥", "number at least"],
  ["lt", "<", "number less than"], ["le", "≤", "number at most"],
  ["empty", "∅", "is empty"], ["not_empty", "●", "is not empty"],
];

function parseFilterValue(raw, fallback = "contains") {
  const text = String(raw);
  const rules = [
    ["!=", "ne"], [">=", "ge"], ["<=", "le"], ["=", "eq"], [">", "gt"], ["<", "lt"],
    ["^", "starts"], ["$", "ends"], ["~", "contains"],
  ];
  for (const [prefix, operator] of rules) {
    if (text.startsWith(prefix)) return { operator, value: text.slice(prefix.length).trim() };
  }
  if (/^empty$/i.test(text.trim())) return { operator: "empty", value: "" };
  if (/^notempty$/i.test(text.trim())) return { operator: "not_empty", value: "" };
  return { operator: fallback, value: text.trim() };
}

function columnFilterValue(column, raw) {
  // A comparison chosen in the menu treats prefixes such as "^" as part of the value.
  const operator = state.filterOps[column];
  return operator ? { operator, value: raw.trim() } : parseFilterValue(raw);
}

function restoreFilterEditor(previous) {
  const column = Number(previous.dataset.filter);
  const input = $("head").querySelector(`input[data-filter="${column}"]`);
  if (!input) return;
  const applied = state.filters.find(item => item.column === column);
  const edit = columnFilterValue(column, previous.value);
  // Preserve the literal being edited (including an operator prefix or trailing space)
  // while still allowing a command that replaced the filter to show its new value.
  if (applied ? applied.operator === edit.operator && applied.value === edit.value : !previous.value.trim()) {
    input.value = previous.value;
  }
  input.focus({ preventScroll: true });
  input.setSelectionRange(previous.selectionStart, previous.selectionEnd, previous.selectionDirection);
}

/* The small list under a filter's icon: choosing a comparison re-filters at once. */
function openFilterOperators(button) {
  const column = Number(button.dataset.fop);
  const box = $("filter-operators");
  box.innerHTML = FILTER_OPERATORS.map(([code, glyph, label]) =>
    `<div class="item" data-fop-choose="${code}"><span class="fglyph">${glyph}</span> ${escapeHtml(label)}</div>`).join("");
  const rect = button.getBoundingClientRect();
  box.hidden = false;
  placePopup(box, rect.left, rect.bottom);
  box.querySelectorAll("[data-fop-choose]").forEach((item) => {
    item.addEventListener("click", async () => {
      const operator = item.dataset.fopChoose;
      box.hidden = true;
      state.filterOps[column] = operator;
      const current = state.filters.find((entry) => entry.column === column);
      const value = current ? current.value : "";
      state.filters = state.filters.filter((entry) => entry.column !== column);
      if (operator === "empty" || operator === "not_empty" || value) {
        state.filters.push({ column, operator, value: operator === "empty" || operator === "not_empty" ? "" : value });
      }
      const label = (FILTER_OPERATORS.find(([code]) => code === operator) || [])[2];
      if (current || operator === "empty" || operator === "not_empty") {
        await loadRows(true);
      } else {
        button.textContent = FILTER_GLYPHS[operator];
        button.title = `Comparison: ${label}`;
      }
      say(`Column filter: ${label}`);
    });
  });
}

function defaultWidth(name, index) {
  if (index === 0) return 30;
  const lower = name.toLowerCase();
  const header = Math.min(380, name.length * 8 + 36);
  if (/(timestamp|date|time|created|modified)/.test(lower)) return Math.max(header, 168);
  if (/(description|message|path|command|target)/.test(lower)) return Math.max(header, 260);
  if (/(user|account|computer|host)/.test(lower)) return Math.max(header, 130);
  if (/(ip|address|port)/.test(lower)) return Math.max(header, 120);
  return Math.max(90, header);
}

/* ---------- one bar for the long commands ---------- */

/* An import, a scan, a timeline, a detection, a report, a portable case: they all
   run as a job on the service, and the window shows the percentage the job knows.
   Without a count the bar slides — a fake number is worse than no number. */
const activeOperations = new Map();
const pendingLayoutChanges = new Set();
const JOB_REQUEST_TIMEOUT = 15000;
let operationCounter = 0;
let displayedOperation = null;
let modalDismissRevision = 0;

function operationLabel(caseId) {
  return state.cases.find(item => item.id === caseId)?.name || caseId;
}

function layoutBlockReason(caseId = state.openCase?.id) {
  if (!caseId) return "";
  if ([...activeOperations.values()].some(operation => operation.caseId === caseId && operation.kind === "import"))
    return "An import is running for this case. Finish or stop it in Jobs before changing the layout.";
  if (pendingLayoutChanges.has(caseId)
      || [...activeOperations.values()].some(operation => operation.caseId === caseId
        && ["reorganize", "family-layout"].includes(operation.taskKind)))
    return "This case's layout is changing. Finish or stop it in Jobs before another layout change.";
  return "";
}

function syncLayoutAvailability() {
  const reason = layoutBlockReason();
  const select = $("import-layout");
  select.disabled = Boolean(reason);
  select.title = reason || "How the results are laid out";
  $("tree").querySelectorAll("[data-family-layout]").forEach(button => {
    button.disabled = Boolean(reason);
    button.title = reason || button.getAttribute("aria-label");
  });
}

function renderActiveOperations() {
  const list = $("background-job-list");
  const mounted = new Map([...list.querySelectorAll("[data-operation]")]
    .map(button => [Number(button.dataset.operation), button]));
  for (const operation of activeOperations.values()) {
    let button = mounted.get(operation.token);
    if (!button) {
      button = document.createElement("button");
      button.className = "btn";
      button.dataset.operation = operation.token;
      button.addEventListener("click", () => progressOpen(operation));
      list.append(button);
    }
    const label = `${operation.caseName} — ${operation.title}: ${operation.payload?.message || operation.payload?.status || "Starting…"}`;
    if (button.textContent !== label) button.textContent = label;
    mounted.delete(operation.token);
  }
  mounted.forEach(button => button.remove());
  const count = activeOperations.size + memoryWorkspace.renderJobs(list);
  $("background-jobs").hidden = !count;
  $("background-jobs").textContent = `Jobs (${count})`;
  syncLayoutAvailability();
}

function createOperation(kind, title, caseId, show = true, taskKind = null) {
  const operation = {
    token: ++operationCounter, kind, taskKind, title, caseId, caseName: operationLabel(caseId),
    job: null, payload: null, stopping: false, stopRequested: false, foreground: false,
  };
  activeOperations.set(operation.token, operation);
  renderActiveOperations();
  if (kind === "import" && state.openCase?.id === caseId && !state.openCase.analyses.length) renderEmptyCaseGrid();
  if (show) progressOpen(operation);
  return operation;
}

function operationVisible(operation) {
  return displayedOperation === operation && $("import-progress-modal").classList.contains("show");
}

function progressOpen(operation) {
  if (!activeOperations.has(operation.token)) return;
  // Close the requesting dialog without treating this intentional transition as dismissal.
  closeModals({ progressTransition: true });
  displayedOperation = operation;
  $("import-progress-title").textContent = operation.title;
  $("import-progress-case").textContent = `Case: ${operation.caseName}`;
  $("import-progress-message").textContent = "Starting…";
  $("import-progress-info").textContent = "Starting…";
  const bar = $("import-progress-bar");
  bar.style.width = "0%";
  bar.classList.add("indeterminate");
  $("import-progress-log").innerHTML = "";
  $("import-progress-note").textContent = operation.note || (operation.kind === "import"
    ? "Stop ends this import at the next checkpoint. Completed analysis grids stay in the case."
    : "The command runs on the service. Close this window to work elsewhere; Jobs lets you return to it.");
  $("import-progress-stop").hidden = operation.kind === "erasure";
  $("import-progress-stop").disabled = !operation.job || operation.stopping || operation.stopRequested;
  bar.parentElement.removeAttribute("aria-valuenow");
  $("import-progress-modal").classList.add("show");
  paintProgressPreview(operation);
  if (operation.payload) progressPaint(operation.payload);
}

function updateOperation(operation, payload) {
  operation.payload = payload;
  if (operation.taskKind === "reorganize" && operation.preview &&
      (!payload.preview_available || operation.preview.revision !== payload.preview_revision)) operation.preview = null;
  renderActiveOperations();
  if (operation.kind === "import" && state.openCase?.id === operation.caseId && !state.openCase.analyses.length) {
    if (payload.preview_available) loadImportPreview(operation);
    else if (operation.preview || payload.preview_error) {
      operation.preview = null;
      renderEmptyCaseGrid();
    }
  }
  if (!operationVisible(operation)) return;
  paintProgressPreview(operation);
  $("import-progress-stop").disabled = !operation.job || operation.stopping || operation.stopRequested;
  progressPaint(payload);
}

function finishOperation(operation, message, error = false) {
  if (!activeOperations.has(operation.token)) {
    if (message) rememberMessage(`${operation.caseName}: ${message}`, error);
    return;
  }
  operation.foreground = operationVisible(operation);
  activeOperations.delete(operation.token);
  if (displayedOperation === operation) {
    paintProgressPreview(null);
    displayedOperation = null;
    $("import-progress-modal").classList.remove("show");
  }
  renderActiveOperations();
  if (message && operation.kind === "import" && state.openCase?.id === operation.caseId && !state.openCase.analyses.length) renderEmptyCaseGrid();
  if (message) {
    if (operation.foreground && state.openCase?.id === operation.caseId) say(message, error);
    else rememberMessage(`${operation.caseName}: ${message}`, error);
  }
}

function progressPaint(payload) {
  const progress = payload.progress || {};
  const bar = $("import-progress-bar");
  const message = payload.message || payload.status || "";
  $("import-progress-message").textContent = message;
  const discovering = progress.phase === "inventory" && !progress.total;
  const percent = !discovering && typeof progress.percent === "number" ? progress.percent : null;
  if (percent === null) bar.parentElement.removeAttribute("aria-valuenow");
  else bar.parentElement.setAttribute("aria-valuenow", String(percent));
  const count = progress.total ? `${progress.done}/${progress.total} ${progress.unit || ""}`.trim() : "";
  if (percent === null) {
    bar.classList.add("indeterminate");
    bar.style.width = "35%";
    $("import-progress-info").textContent =
      [discovering ? "Inventory" : count,
       progress.rows ? `${progress.rows} row(s)` : "",
       progress.elapsed ? `${Math.round(progress.elapsed)} s` : ""].filter(Boolean).join(" · ")
      || "Working…";
  } else {
    bar.classList.remove("indeterminate");
    bar.style.width = `${Math.max(0, Math.min(100, percent))}%`;
    $("import-progress-info").textContent =
      [ `${percent}%`,
        count,
        progress.rows ? `${progress.rows} row(s)` : "",
        progress.elapsed ? `${Math.round(progress.elapsed)} s` : "",
        progress.remaining ? `~${Math.round(progress.remaining)} s left` : "" ].filter(Boolean).join(" · ");
  }
  $("import-progress-log").innerHTML = (payload.log || []).slice(-8).reverse()
    .map((line) => `<div>${escapeHtml(line)}</div>`).join("");
}

async function runTask(kind, params, title, caseId = state.openCase?.id, context = {}) {
  if (!caseId) { say("Open a case first", true); return null; }
  const operation = createOperation("task", title, caseId, context.show !== false, kind);
  context.operation = operation;
  const layout = kind === "family-layout" || kind === "reorganize";
  if (layout) {
    operation.note = "Large cases can take several minutes or longer. "
      + "Progress follows completed layout stages and records, not a timer. "
      + "The original evidence stays intact. Stop ends the operation at the next checkpoint.";
    if (operationVisible(operation)) $("import-progress-note").textContent = operation.note;
    updateOperation(operation, {message: "Preparing analysis grids", progress: {percent: null}});
  } else updateOperation(operation, { message: "Waiting for the service to start this job…" });
  try {
    const signal = AbortSignal.timeout(JOB_REQUEST_TIMEOUT);
    let started;
    try {
      started = await apiPost(`/api/cases/${caseId}/tasks`, { kind, params: params || {} }, signal);
    } catch (error) {
      if (signal.aborted || error.status === 0) {
        throw new Error("The service could not confirm that the job started.", { cause: error });
      }
      throw error;
    }
    if (typeof started?.job !== "string" || !started.job) {
      throw new Error("The service did not return a job ID.");
    }
    operation.job = started.job;
    updateOperation(operation, {
      ...operation.payload, message: layout ? operation.payload.message : "Waiting for job progress…",
    });
    for (;;) {
      await new Promise(resolve => setTimeout(resolve, 500));
      let payload;
      try {
        payload = await api(`/api/tasks/${operation.job}`, {
          cache: "no-store", signal: AbortSignal.timeout(JOB_REQUEST_TIMEOUT),
        });
      } catch (error) {
        if (error.status === 404) throw error;
        // A connection failure does not terminate a server-side job.
        updateOperation(operation, { ...operation.payload, message: `Progress unavailable — retrying: ${error.message}` });
        await new Promise(resolve => setTimeout(resolve, 1500));
        continue;
      }
      if (payload.status === "cancelling") operation.stopRequested = true;
      updateOperation(operation, payload);
      if (payload.status === "done") {
        const outcome = kind === "recovery" && payload.result?.status && payload.result.status !== "complete"
          ? payload.result.status : "completed";
        finishOperation(operation, `${title}: ${outcome}`);
        return payload.result;
      }
      if (kind === "recovery" && payload.status === "limited") {
        finishOperation(operation, `${title}: stopped at a limit`);
        return payload.result;
      }
      if (payload.status === "failed") throw new Error(payload.error || "The task failed");
      if (payload.status === "cancelled") {
        finishOperation(operation, `${title}: stopped`);
        return kind === "recovery" ? payload.result : null;
      }
    }
  } catch (error) {
    finishOperation(operation, error.message, true);
    throw error;
  }
}

/* ---------- import preview ---------- */

const previewState = { items: [], capacity: null, folder: false, reading: null,
  destinationLocked: false, destinationRequest: null, destinationError: "", spaceFields: null };

function currentPreview(caseId, items) {
  return state.openCase?.id === caseId && previewState.items === items &&
    $("import-modal").classList.contains("show");
}


const DELIMITER_NAMES = { ",": "comma", "\t": "tab", ";": "semicolon", "|": "pipe" };

/* The desktop's import dialog offers a separator and an encoding; the preview must
   answer with the same choices, and the import must read the file with them. */
async function fillCsvOptions() {
  const delimiter = $("preview-delimiter");
  if (delimiter.dataset.ready) return;
  let payload = {};
  try { payload = await api("/api/settings"); } catch (_) { payload = {}; }
  // Another dialog may have initialized these shared controls while this
  // request was in flight. Its selected decoding now belongs to its preview.
  if (delimiter.dataset.ready) return;
  const delimiters = payload.csv_delimiters || [",", "\t", ";", "|"];
  delimiter.innerHTML = ['<option value="">automatic</option>'].concat(delimiters.map((code) =>
    `<option value="${escapeHtml(code)}">${escapeHtml(DELIMITER_NAMES[code] || code)}</option>`)).join("");
  const encodings = payload.csv_encodings || ["auto", "utf-8", "utf-16", "utf-32", "cp1252", "latin-1"];
  $("preview-encoding").innerHTML = encodings.map((code) =>
    `<option value="${escapeHtml(code)}">${code === "auto" ? "automatic (BOM)" : escapeHtml(code)}</option>`).join("");
  delimiter.dataset.ready = "1";
}

function csvOptions() {
  return { delimiter: $("preview-delimiter").value || null,
           encoding: $("preview-encoding").value || "auto" };
}

/* The action types are the core's, not the window's: the first version offered
   "containment"/"investigation", which the service refuses, so the New action
   button could never succeed with the type it opened on. */
async function loadHostOptions() {
  const select = $("action-type");
  if (!select || select.dataset.ready) return;
  let payload = {};
  try { payload = await api("/api/settings"); } catch (_) { payload = {}; }
  const types = Array.isArray(payload.action_types) ? payload.action_types : [];
  themePresets = payload.themes || {};
  const chooser = $("palette-theme");
  for (const mode of ["light", "dark"]) {
    const group = document.createElement("optgroup");
    group.label = mode === "dark" ? "Dark palettes" : "Light palettes";
    for (const [id, preset] of Object.entries(themePresets)) {
      if (preset.mode === mode) group.append(new Option(id.replaceAll("-", " ").replace(/^./, c => c.toUpperCase()), id));
    }
    if (group.children.length) chooser.append(group);
  }
  applyPalette();
  if (types.length) {
    const current = select.value;
    select.innerHTML = types.map((name) =>
      `<option value="${escapeHtml(name)}">${escapeHtml(actionText("type", name))}</option>`).join("");
    if (types.includes(current)) select.value = current;
  }
  select.dataset.ready = "1";
}

const previewWorkbook = item => Array.isArray(item.payload?.sheets) && item.payload.sheets.length > 0;
const previewImportable = item => !item.error && item.payload?.path && item.payload.importable !== false;

function renderPreviewSheets() {
  const workbooks = previewState.items.filter(previewWorkbook);
  $("preview-sheet-row").style.display = workbooks.length ? "" : "none";
  $("preview-sheets").replaceChildren(...workbooks.map((item, ordinal) => {
    const row = document.createElement("div");
    row.className = "row preview-sheet-row";
    const select = document.createElement("select");
    select.className = "select";
    select.id = ordinal === 0 ? "preview-sheet" : `preview-sheet-${ordinal + 1}`;
    select.replaceChildren(...item.payload.sheets.map(name => new Option(name, name)));
    select.value = item.sheet || item.payload.sheet;
    select.disabled = Boolean(previewState.reading);
    const label = document.createElement("label");
    label.htmlFor = select.id;
    label.textContent = `${item.name} — Sheet`;
    row.append(label, select);
    select.addEventListener("change", () => {
      item.sheet = select.value;
      refreshPreviews([item]);
    });
    return row;
  }));
}

function previewReading(items) {
  if (previewState.reading) return null;
  const reading = {};
  previewState.reading = reading;
  renderPreview();
  return reading;
}

function finishPreviewReading(reading, caseId, items) {
  if (previewState.reading !== reading || !currentPreview(caseId, items)) return;
  previewState.reading = null;
  renderPreview();
}

function cancelPreviewReading() {
  previewState.reading?.controller?.abort();
  previewState.reading = null;
}

function openImportSourceChooser() {
  if (!state.openCase) { say("Open a case before importing", true); return; }
  const chooser = $("import-source-modal");
  chooser.classList.add("show");
}

function importDestinationQuery(endpoint, destination) {
  if (!destination) return endpoint;
  return endpoint + (endpoint.includes("?") ? "&" : "?") + "destination=" + encodeURIComponent(destination);
}

function importDestinationFields(fields, destination = $("import-destination").value) {
  return destination ? {...fields, destination} : fields;
}

async function loadImportDestinations(caseId) {
  const select = $("import-destination");
  const request = previewState.destinationRequest = new AbortController();
  const timeout = setTimeout(() => request.abort(new DOMException("Destination check timed out.", "TimeoutError")), 8000);
  previewState.destinationError = "";
  const current = () => previewState.destinationRequest === request && state.openCase?.id === caseId
    && $("import-modal").classList.contains("show");
  renderPreview();
  try {
    const destinations = await apiAbortable(`/api/cases/${caseId}/import-destinations`, request.signal);
    if (!current()) return;
    const previous = select.selectedOptions[0];
    const value = previous?.value || "";
    const options = destinations.map(({id, name, path, available, reason}) => {
      const option = new Option(available ? name : `${name} (${reason || "unavailable"})`, id);
      option.disabled = !available;
      option.title = path;
      return option;
    });
    if (value && !destinations.some(item => item.id === value)) {
      const missing = new Option(`${value} (disconnected)`, value);
      missing.disabled = true;
      missing.title = previous.title;
      options.push(missing);
    }
    select.replaceChildren(...options);
    select.value = value;
    select.title = select.selectedOptions[0]?.title || "";
  } catch (error) {
    if (current()) previewState.destinationError = error.message;
  } finally {
    clearTimeout(timeout);
    if (current()) {
      previewState.destinationRequest = null;
      const dialog = $("import-modal").querySelector(".dialog");
      const restoreInitialFocus = document.activeElement === dialog;
      renderPreview();
      if (restoreInitialFocus && !$("preview-choose").disabled) {
        $("preview-choose").focus({preventScroll: true});
      }
    }
  }
}

function cancelImportDestinations() {
  previewState.destinationRequest?.abort();
  previewState.destinationRequest = null;
}

function openImportDialog(folder = false) {
  if (!state.openCase) { say("Open a case before importing", true); return; }
  previewState.items = [];
  cancelPreviewReading();
  cancelImportDestinations();
  previewState.capacity = null;
  previewState.folder = folder;
  previewState.destinationLocked = false;
  previewState.spaceFields = null;
  const destination = $("import-destination");
  destination.replaceChildren(new Option("Case storage", ""));
  destination.title = "";
  $("import-title").textContent = folder ? "Parse a folder" : "Import a file";
  $("preview-source-label").textContent = folder ? "Folder" : "Files";
  $("preview-choose").textContent = folder ? "Choose a folder…" : "Choose a file…";
  $("folder-path-hint").hidden = !folder || !/win/i.test(navigator.userAgentData?.platform || navigator.platform);
  $("preview-input").value = "";
  $("preview-server").value = "";
  $("preview-delimiter").value = "";
  $("preview-encoding").value = "auto";
  $("preview-sheet-row").style.display = "none";
  $("preview-sheets").replaceChildren();
  fillCsvOptions();
  $("preview-note").textContent = folder
    ? "Choose a folder or enter its path on the server to preview its files."
    : "Choose a file or enter its path on the server to preview its columns and recognised profile.";
  $("preview-note").classList.remove("err");
  renderPreview();
  $("import-modal").classList.add("show");
  importSpaceRequests.import = null;
  $("import-space").hidden = true;
  loadImportDestinations(state.openCase.id);
  refreshImportSpace("import", { kind: folder ? "folder" : "file" });
}

const importSpaceRequests = { import: null, disk: null };

function storageSize(bytes) {
  const units = ["B", "KiB", "MiB", "GiB", "TiB", "PiB"];
  let unit = 0;
  while (bytes >= 1024 && unit < units.length - 1) {
    bytes /= 1024;
    unit += 1;
  }
  return `${bytes.toLocaleString(undefined, { maximumFractionDigits: 1 })} ${units[unit]}`;
}

function showImportSpace(id, space, checking = false, prompt = "") {
  const panel = $(`${id}-space`);
  panel.hidden = false;
  const warning = space?.status === "tight" || space?.status === "insufficient";
  panel.classList.toggle("space-warning", warning);
  const location = id === "import" && $("import-destination").value ? "destination" : "case storage";
  if (checking) {
    panel.textContent = `Checking available ${location}…`;
    return;
  }
  const available = Number.isFinite(space?.free) ? storageSize(space.free) : "unavailable";
  const details = [`Available ${location}: ${available}`];
  if (Number.isFinite(space?.recommended)) {
    details.push(`Recommended free space: ${storageSize(space.recommended)}`);
  }
  const basis = {
    upload: "Includes upload staging",
    mounted: "Based on recognized artifacts",
    "image-logical": "Based on the full logical image size",
    "image-segments": "Based on stored image segments and may underestimate",
    "physical-unknown": "A physical device cannot be estimated before scanning",
  }[space?.basis];
  if (basis) details.push(basis);
  if (warning) details.push(
    space.status === "insufficient" ? "Below the minimum free space" : "Below the recommendation");
  if (prompt) details.push(prompt);
  panel.textContent = details.join(" · ");
}

async function refreshImportSpace(id, fields, debounce = 0) {
  const caseId = state.openCase?.id;
  if (!caseId) return;
  if (id === "import") {
    previewState.spaceFields = fields;
    fields = importDestinationFields(fields);
  }
  const request = {};
  const modal = $(`${id}-modal`);
  importSpaceRequests[id] = request;
  const current = () => importSpaceRequests[id] === request &&
    state.openCase?.id === caseId && modal.classList.contains("show");
  showImportSpace(id, null, true);
  if (debounce) await new Promise(resolve => setTimeout(resolve, debounce));
  if (!current()) return;
  let estimate = null;
  try {
    estimate = await apiPost(`/api/cases/${caseId}/import-space`, fields, AbortSignal.timeout(8000));
  } catch (_) { /* the import's normal checks still apply */ }
  if (current()) {
    if (id === "disk" && Number.isFinite(estimate?.free)) diskSpaceFree = estimate.free;
    const prompt = !fields.source && fields.size === undefined
      ? "Choose a source to see a recommendation" : "";
    showImportSpace(id, estimate, false, prompt);
  }
}

function refreshDiskSpace(debounce = 350) {
  const kind = $("disk-kind").value;
  const source = $("disk-source").value.trim();
  refreshImportSpace("disk", source ? { kind, source } : { kind }, debounce);
}

function diskSourceEdited() {
  importSpaceRequests.disk = null;
  const prompt = $("disk-source").value.trim()
    ? "Press Enter or leave the path field to estimate the required space"
    : "Enter a source path to see a recommendation";
  showImportSpace("disk", { free: diskSpaceFree }, false, prompt);
}

function showFolderPreviewSpace(payload) {
  if (payload?.kind !== "folder") return;
  previewState.spaceFields = { kind: "folder", source: payload.path };
  importSpaceRequests.import = null;
  if (payload.space) showImportSpace("import", payload.space, false,
    `Estimate for ${payload.name}; additional selected sources may require more space`);
  else refreshImportSpace("import", { kind: "folder", source: payload.path });
}

function showImportThreadCount(id) {
  const slider = $(`${id}-threads`);
  const count = `${slider.value} of ${slider.max} threads selected`;
  $(`${id}-thread-count`).textContent = count;
  slider.setAttribute("aria-valuetext", count);
}

async function loadImportCapacity(id, capacity, current) {
  const slider = $(`${id}-threads`);
  const info = $(`${id}-capacity-info`);
  slider.disabled = true;
  $(`${id}-thread-count`).textContent = "";
  info.textContent = "Checking the server’s import capacity…";
  try {
    const settings = await apiAbortable("/api/import-capacity", AbortSignal.timeout(8000));
    if (!current()) return;
    const { max_threads, recommended_threads, cpu_threads, memory_mb } = settings;
    if (!Number.isInteger(max_threads) || max_threads < 1 ||
        !Number.isInteger(recommended_threads) || recommended_threads < 1 ||
        recommended_threads > max_threads) throw new Error("Invalid import capacity");
    capacity.available = true;
    slider.max = max_threads;
    slider.value = recommended_threads;
    slider.disabled = max_threads === 1;
    const details = [`${recommended_threads} recommended`];
    if (cpu_threads > 0) details.push(`${cpu_threads} server CPU threads`);
    if (memory_mb > 0) details.push(`${memory_mb.toLocaleString()} MiB RAM`);
    info.textContent = details.join(" · ");
    showImportThreadCount(id);
  } catch (_) {
    if (current()) info.textContent = "Capacity unavailable. The server’s default will be used.";
  } finally {
    capacity.loading = false;
  }
}

function renderFolderCapacity() {
  const panel = $("import-capacity");
  const folder = previewState.folder ||
    previewState.items.some((item) => !item.error && item.payload?.kind === "folder");
  panel.hidden = !folder;
  if (!folder || previewState.capacity) return;

  const capacity = { loading: true };
  previewState.capacity = capacity;
  const caseId = state.openCase?.id;
  const current = () => previewState.capacity === capacity && state.openCase?.id === caseId;
  loadImportCapacity("import", capacity, current).then(() => {
    if (current()) renderPreview();
  });
}

function newUploadBatch() {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  return "upload-" + Array.from(bytes, byte => byte.toString(16).padStart(2, "0")).join("");
}

function memberUploadBody(file, batch) {
  const body = new FormData();
  body.append("file", file);
  body.append("relative", file.webkitRelativePath || file.name);
  body.append("batch", batch);
  return body;
}

function smallFolderMember(file) {
  return file.size <= 1024 * 1024 && (file.webkitRelativePath || file.name).length <= 4096;
}

function folderUploadGroups(ordered, batchSmall) {
  const groups = [];
  let batch = null, bytes = 0;
  for (const file of ordered) {
    if (!batchSmall || !smallFolderMember(file)) {
      groups.push([file]);
      batch = null;
      continue;
    }
    // Reserve room for multipart headers and UTF-8 paths, including quotes and line breaks.
    const cost = file.size + 640 + 3 * ((file.webkitRelativePath || file.name).length + file.name.length);
    if (!batch || batch.length >= 128 || bytes + cost > 4 * 1024 * 1024) {
      batch = [];
      groups.push(batch);
      bytes = 0;
    }
    batch.push(file);
    bytes += cost;
  }
  return groups;
}

function folderBatchBody(group, batch) {
  const body = new FormData();
  body.append("batch", batch);
  for (const file of group) {
    body.append("files", file);
    body.append("relatives", file.webkitRelativePath || file.name);
  }
  return body;
}

async function unreadableEmptyMember(empty, current) {
  // Chromium on Windows can report an inaccessible nonempty file as zero bytes.
  // Reading its original File rejects; a zero-length slice always succeeds.
  let next = 0, failed = null;
  const check = async () => {
    while (next < empty.length && !failed && current()) {
      const file = empty[next++];
      try {
        if ((await file.arrayBuffer()).byteLength !== 0) failed ||= file;
      } catch (_) {
        failed ||= file;
      }
    }
  };
  await Promise.all(Array.from({length: Math.min(4, empty.length)}, check));
  return failed;
}

function companionOwner(path) {
  return path.replace(/(?:-(?:wal|shm|journal)|\.log[12])$/i, "");
}

/* A collection is a tree. Allocate its upload batch first, then send files in a
   small bounded pool, retaining each relative path and previewing only when
   every transfer has succeeded. */
async function importFolder(files, retry = null) {
  if (!state.openCase) { say("Open a case before importing", true); return; }
  const identifier = state.openCase.id;
  $("import-modal").classList.add("show");
  if (previewState.reading) return;
  if (!retry) previewState.items = [];
  const note = $("preview-note");
  note.classList.remove("err");
  const items = previewState.items;
  const slot = retry ? items.findIndex(item => item.folderTransfer === retry) : 0;
  if (slot < 0) return;
  const transfer = retry || { files, root: "", batch: newUploadBatch(), sent: new Set() };
  const destination = $("import-destination").value;
  const pending = files.filter(file => !transfer.sent.has(file));
  const reading = previewReading(items);
  const controller = reading.controller = new AbortController();
  const current = () => previewState.reading === reading && currentPreview(identifier, items);
  const empty = pending.filter(file => file.size === 0);
  if (empty.length) note.textContent = `Checking ${empty.length} file(s) reported as empty…`;
  const inaccessible = empty.length ? await unreadableEmptyMember(empty, current) : null;
  if (!current()) return;
  if (inaccessible) {
    const name = inaccessible.webkitRelativePath || inaccessible.name;
    const error = `The browser reported zero bytes for ${name} and could not read the file. Enter the folder’s full path on Host under Server path, or choose an accessible copy.`;
    items.splice(slot, 1, {name, error, folderTransfer: transfer, useServerPath: true});
    note.textContent = error;
    note.classList.add("err");
    finishPreviewReading(reading, identifier, items);
    return;
  }
  const size = files.reduce((total, file) => total + file.size, 0);
  let completedBytes = files.reduce((total, file) => total + (transfer.sent.has(file) ? file.size : 0), 0);
  note.textContent = `Estimating storage for ${files.length} file(s)…`;
  await refreshImportSpace("import", { kind: "folder", size, files: files.length });
  if (!current()) return;
  if (!files.length) { finishPreviewReading(reading, identifier, items); return; }
  previewState.destinationLocked = true;
  // The first request establishes the destination batch. Don't serialize the
  // potentially largest file before parallel uploads can begin. Send a small
  // member first, then schedule the longest transfers before the remaining ones.
  pending.sort((a, b) => b.size - a.size);
  const first = pending.pop();
  const batchSmall = files.filter(smallFolderMember).length >= 8;
  const groups = folderUploadGroups(pending, batchSmall);
  let next = 0;
  let failure = null;
  let lastProgress = -Infinity;
  const updateProgress = (file, force = false) => {
    if (!current()) return;
    const now = performance.now();
    if (!force && now - lastProgress < 100 && transfer.sent.size !== files.length) return;
    lastProgress = now;
    note.textContent = `Sending ${transfer.sent.size}/${files.length} · ${storageSize(completedBytes)} / ${storageSize(size)} completed — ${file.webkitRelativePath || file.name}`;
  };
  const send = async (group) => {
    const file = group[0];
    const multiple = group.length > 1;
    const relative = encodeURIComponent(file.webkitRelativePath || file.name);
    // Keep unusually long paths in the multipart body, clear of HTTP header limits.
    const stream = file.size > 1024 * 1024 && relative.length <= 4096;
    const endpoint = multiple ? `/api/cases/${identifier}/upload-folder-batch` : stream
      ? `/api/cases/${identifier}/upload-folder-stream?batch=${transfer.batch}&size=${file.size}`
      : `/api/cases/${identifier}/upload-folder`;
    const response = await fetch(url(importDestinationQuery(endpoint, destination)), {
      method: "POST", signal: controller.signal,
      body: multiple ? folderBatchBody(group, transfer.batch) : stream ? file : memberUploadBody(file, transfer.batch),
      headers: stream ? {
        "Content-Type": "application/octet-stream",
        "X-Kogarasu-Relative": relative,
      } : undefined,
    });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(payload.detail || response.statusText);
    if (!payload.root || !payload.batch || (multiple && payload.count !== group.length))
      throw new Error("Invalid folder upload response.");
    if (transfer.batch !== payload.batch || (transfer.root && transfer.root !== payload.root))
      throw new Error("The folder upload changed unexpectedly.");
    transfer.root = payload.root;
    for (const member of group) {
      transfer.sent.add(member);
      completedBytes += member.size;
    }
    if (current()) updateProgress(file);
    else controller.abort();
  };
  // Establish the upload before opening the remaining bounded transfers.
  if (first) {
    updateProgress(first, true);
    try {
      await send([first]);
    } catch (error) {
      failure = { name: first.name, error: error.message };
    }
  }
  const worker = async () => {
    while (next < groups.length && !failure && current()) {
      const group = groups[next++];
      try {
        await send(group);
      } catch (error) {
        if (!failure && current()) {
          failure = { name: group.length === 1 ? group[0].name : "Folder upload", error: error.message };
        }
        controller.abort();
      }
    }
  };
  if (!failure && current()) {
    await Promise.all(Array.from({ length: Math.min(4, groups.length) }, worker));
  }
  if (!current()) return;
  if (failure) {
    items.splice(slot, 1, { ...failure, folderTransfer: transfer });
    note.textContent = failure.error;
    note.classList.add("err");
    finishPreviewReading(reading, identifier, items);
    return;
  }
  note.textContent = `${files.length} file(s) sent — reading the folder…`;
  try {
    const payload = await apiAbortable(`/api/cases/${identifier}/preview`, controller.signal,
      importDestinationFields({ source: transfer.root, ...csvOptions() }, destination));
    if (!current()) return;
    items.splice(slot, 1, { name: payload.name || transfer.root, payload });
    showFolderPreviewSpace(payload);
    note.textContent = `${files.length} file(s) ready. Nothing has been read into the case yet.`;
  } catch (error) {
    if (!current()) return;
    items.splice(slot, 1, { name: transfer.root, error: error.message, folderTransfer: transfer });
    note.textContent = error.message;
    note.classList.add("err");
  }
  finishPreviewReading(reading, identifier, items);
}

function uploadFilePreview(identifier, body, onProgress, endpoint = "preview-upload", relative = "") {
  // XHR reports progress for both multipart uploads and streamed evidence.
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest();
    request.open("POST", url(`/api/cases/${identifier}/${endpoint}`));
    if (relative) {
      request.setRequestHeader("Content-Type", "application/octet-stream");
      request.setRequestHeader("X-Kogarasu-Relative", relative);
    }
    request.responseType = "json";
    request.upload.onprogress = onProgress;
    request.onload = () => {
      const payload = request.response || {};
      if (request.status >= 200 && request.status < 300) resolve(payload);
      else reject(new Error(payload.detail || payload.error || request.statusText || `HTTP ${request.status}`));
    };
    request.onerror = () => reject(new Error("The upload connection was interrupted. No import was started."));
    request.onabort = () => reject(new Error("The upload was stopped."));
    request.send(body);
  });
}

async function previewFiles(files) {
  if (!state.openCase) { say("Open a case before importing", true); return; }
  $("import-modal").classList.add("show");
  const identifier = state.openCase.id;
  const destination = $("import-destination").value;
  const items = previewState.items;
  const reading = previewReading(items);
  if (!reading) return;
  const options = csvOptions();
  const multiple = files.length > 1;
  const sharedBatch = multiple ? newUploadBatch() : null;
  const names = new Map();
  for (const file of files) {
    const key = (file.webkitRelativePath || file.name).toLowerCase();
    names.set(key, (names.get(key) || 0) + 1);
  }
  for (const [name, count] of names) {
    const owner = companionOwner(name);
    if (owner !== name && names.has(owner) && (count > 1 || names.get(owner) > 1)) {
      const error = "These repeated filenames cannot be matched to their companions. Choose each acquisition separately or choose its enclosing folder.";
      items.push({name, error});
      $("preview-note").textContent = error;
      $("preview-note").classList.add("err");
      finishPreviewReading(reading, identifier, items);
      return;
    }
  }
  const staged = [];
  const failedBatches = new Set();
  previewState.destinationLocked = true;
  renderPreview();
  const size = files.reduce((total, file) => total + file.size, 0);
  await refreshImportSpace("import", { kind: "file", size, files: files.length });
  for (const [index, file] of files.entries()) {
    if (!currentPreview(identifier, items)) return;
    const key = (file.webkitRelativePath || file.name).toLowerCase();
    const relative = encodeURIComponent(file.webkitRelativePath || file.name);
    const stream = file.size > 1024 * 1024 && relative.length <= 4096;
    const batch = names.get(key) > 1 || (stream && !multiple) ? newUploadBatch() : sharedBatch;
    let body;
    let endpoint;
    if (stream) {
      body = file;
      endpoint = `upload-folder-stream?batch=${batch}&size=${file.size}`;
    } else if (batch) {
      body = memberUploadBody(file, batch);
      endpoint = "upload-folder";
    } else {
      body = new FormData();
      endpoint = "preview-upload";
      body.append("file", file);
      if (options.delimiter) body.append("delimiter", options.delimiter);
      if (options.encoding) body.append("encoding", options.encoding);
    }
    const label = `Uploading ${file.name} (${index + 1}/${files.length})`;
    $("preview-note").textContent = `${label} · ${storageSize(file.size)}…`;
    const item = { name: file.name, uploaded: true };
    try {
      const payload = await uploadFilePreview(identifier, body, event => {
        if (!currentPreview(identifier, items) || !event.lengthComputable) return;
        const percent = Math.min(100, Math.floor(100 * event.loaded / Math.max(1, event.total)));
        $("preview-note").textContent = percent === 100
          ? `Upload complete · checking ${file.name}…`
          : `${label} · ${percent}% (${storageSize(event.loaded)} / ${storageSize(event.total)})`;
      }, importDestinationQuery(endpoint, destination), stream ? relative : "");
      if (!currentPreview(identifier, items)) return;
      if (!payload.path || (batch && payload.batch !== batch))
        throw new Error("The server did not return the selected upload.");
      if (batch) staged.push({item, batch, path: payload.path});
      else Object.assign(item, {payload, sheet: payload.sheet || ""});
    } catch (error) {
      if (!currentPreview(identifier, items)) return;
      item.error = error.message;
      if (batch) failedBatches.add(batch);
    }
    items.push(item);
  }
  // Companions must be in place before inspecting their primary. An incomplete
  // group must never become importable against only the files that arrived.
  for (const {item, batch, path} of staged) {
    if (!currentPreview(identifier, items)) return;
    if (failedBatches.has(batch)) {
      item.error = "The selected files were not all transferred. Choose the selection again.";
      continue;
    }
    $("preview-note").textContent = `Reading the preview for ${item.name}…`;
    try {
      const payload = await apiPost(`/api/cases/${identifier}/preview`,
        importDestinationFields({ source: path, ...options }, destination));
      if (!currentPreview(identifier, items)) return;
      if (!payload.path) throw new Error("The server did not return a readable file preview.");
      Object.assign(item, {payload, sheet: payload.sheet || ""});
    } catch (error) {
      if (!currentPreview(identifier, items)) return;
      item.error = error.message;
    }
  }
  const ready = items.filter(previewImportable).length;
  const failed = items.length - ready;
  $("preview-note").textContent = `${ready} file(s) ready${failed ? ` · ${failed} could not be previewed` : ""}. Nothing has been read into the case yet.`;
  $("preview-note").classList.toggle("err", !ready);
  finishPreviewReading(reading, identifier, items);
}

async function previewServerPath() {
  const source = $("preview-server").value.trim();
  if (!source) { $("preview-note").textContent = "Give a path on the server first."; return; }
  const identifier = state.openCase?.id;
  if (!identifier) return;
  const items = previewState.items;
  const reading = previewReading(items);
  if (!reading) return;
  const controller = reading.controller = new AbortController();
  $("preview-note").textContent = "Reading the preview…";
  try {
    const payload = await apiAbortable(`/api/cases/${identifier}/preview`, controller.signal,
      importDestinationFields({ source, ...csvOptions() }));
    if (!currentPreview(identifier, items)) return;
    const replacement = { name: payload.name, payload, sheet: payload.sheet || "" };
    const failed = payload.kind === "folder" ? items.findIndex(item => item.useServerPath) : -1;
    if (failed >= 0) items.splice(failed, 1, replacement);
    else items.push(replacement);
    if (payload.kind === "folder") showFolderPreviewSpace(payload);
    else refreshImportSpace("import", { kind: "file", source: payload.path });
    $("preview-note").textContent = payload.importable === false
      ? "This source cannot be imported with the chosen options. Choose another sheet or source."
      : "Preview ready. Nothing has been read into the case yet.";
    $("preview-note").classList.toggle("err", payload.importable === false);
  } catch (error) {
    if (!currentPreview(identifier, items)) return;
    $("preview-note").textContent = error.message;
    $("preview-note").classList.add("err");
  } finally {
    finishPreviewReading(reading, identifier, items);
  }
}

function previewRoleLabel(role) {
  return { timestamp: "timestamp", boolean: "boolean", column: "text" }[role] || "text";
}

function renderPreview() {
  const box = $("preview-body");
  renderFolderCapacity();
  const busy = Boolean(previewState.reading);
  const destination = $("import-destination");
  const loadingDestination = Boolean(previewState.destinationRequest);
  const unavailable = Boolean(destination.selectedOptions[0]?.disabled);
  const sourceBlocked = busy || loadingDestination || unavailable;
  destination.disabled = busy || loadingDestination || previewState.destinationLocked;
  $("import-destination-refresh").disabled = busy || loadingDestination;
  const destinationNote = $("import-destination-note");
  const message = loadingDestination ? "Checking the destinations visible to Host…"
    : unavailable ? "This destination is unavailable. Reconnect its drive or choose another destination."
    : previewState.destinationError ? `Could not check the destinations. ${previewState.destinationError}`
    : previewState.destinationLocked ? "Browser files are staged here. Reopen the import to choose a different destination."
    : [...destination.options].some(option => option.value && !option.disabled) ? ""
    : "Case storage is the only destination available. Add a writable disk or partition to the Host deployment, then refresh destinations.";
  destinationNote.hidden = !message;
  destinationNote.textContent = message;
  $("import-destination-guide").hidden = state.offline;
  for (const id of ["preview-delimiter", "preview-encoding"]) $(id).disabled = busy;
  for (const id of ["preview-choose", "preview-server"]) $(id).disabled = sourceBlocked;
  document.querySelector('[data-act="preview-path"]').disabled = sourceBlocked;
  renderPreviewSheets();
  $("preview-import").disabled = sourceBlocked || previewState.capacity?.loading ||
    !previewState.items.some(previewImportable);
  if (!previewState.items.length) { box.innerHTML = ""; return; }
  box.innerHTML = previewState.items.map((item, index) => {
    if (item.error) {
      return `<div class="preview-card"><div class="preview-head"><b>${escapeHtml(item.name)}</b>
        <span class="preview-bad">not readable</span></div>
        <div class="note">${escapeHtml(item.error)}</div>
        ${item.useServerPath ? '<button type="button" class="btn" data-folder-server>Use Server path</button>' : ""}
        ${item.folderTransfer ? `<button type="button" class="btn" data-retry-folder="${index}" ${busy ? "disabled" : ""}>Retry folder upload</button>` : ""}</div>`;
    }
    const payload = item.payload || {};
    const size = payload.size === undefined ? "" : storageSize(payload.size);
    if (payload.kind === "folder") {
      return `<div class="preview-card"><div class="preview-head"><b>${escapeHtml(payload.name)}</b>
        <span class="preview-ok">folder · ${payload.count} file(s)</span></div>
        <div class="note">${escapeHtml(payload.note || "")}</div>
        <div class="preview-files">${(payload.files || []).slice(0, 12).map((entry) =>
          `<div>${escapeHtml(entry.name)} — ${entry.kind === "archive" ? escapeHtml((entry.archive_format || "").toUpperCase() + " archive · recursive") + (entry.readers.length ? " · " + escapeHtml(entry.readers.join(", ")) : "") : entry.readers.length ? escapeHtml(entry.readers.join(", ")) : "no reader"}</div>`).join("")}
          ${payload.count > 12 ? `<div>… ${payload.count - 12} more</div>` : ""}</div></div>`;
    }
    if (payload.kind !== "table") {
      return `<div class="preview-card"><div class="preview-head"><b>${escapeHtml(payload.name)}</b>
        <span class="preview-neutral">${payload.kind === "archive" ? escapeHtml((payload.archive_format || "").toUpperCase() + " archive") : escapeHtml(payload.kind)} · ${size}</span></div>
        <div class="note">${escapeHtml(payload.note || "")}</div>
        <div class="note">Readers that would run: ${(payload.readers || []).length ? escapeHtml(payload.readers.join(", ")) : payload.kind === "archive" ? "detected per file" : "none"}</div></div>`;
    }
    const mapping = payload.mapping || {};
    const columns = (payload.columns || []).map((column) =>
      `<tr><td>${column.index + 1}</td><td>${escapeHtml(column.name)}</td><td>${previewRoleLabel(column.role)}</td></tr>`).join("");
    const rows = payload.rows || [];
    const sample = rows.length
      ? `<table class="preview-table preview-sample"><thead><tr>${(payload.columns || []).map((column) =>
          `<th>${escapeHtml(column.name)}</th>`).join("")}</tr></thead>
          <tbody>${rows.map((row) => `<tr>${(payload.columns || []).map((_, cell) =>
            `<td>${escapeHtml(String(row[cell] ?? "")).slice(0, 120)}</td>`).join("")}</tr>`).join("")}</tbody></table>`
      : "<div class=\"note\">No sample row in the first block.</div>";
    const derived = (mapping.derived || []).map((item) =>
      `<li>${escapeHtml(item.name || "")} — ${escapeHtml(item.operation || "")}${item.format ? " (" + escapeHtml(item.format) + ")" : ""}</li>`).join("");
    return `<div class="preview-card">
      <div class="preview-head"><b>${escapeHtml(payload.name)}</b>
        <span class="${payload.importable === false ? "preview-bad" : payload.profile ? "preview-ok" : "preview-neutral"}">${payload.importable === false ? "not readable" : payload.profile ? "profile: " + escapeHtml(payload.profile) : "no declared profile"}</span>
        <span class="preview-size">${size}</span></div>
      <div class="note">${escapeHtml(payload.note || "")}</div>
      <div class="preview-columns"><table class="preview-table"><thead>
        <tr><th>#</th><th>Column</th><th>Role</th></tr></thead><tbody>${columns}</tbody></table></div>
      <div class="preview-facts">
        <span>Delimiter: ${escapeHtml(payload.delimiter || "")}</span>
        <span>Encoding: ${escapeHtml(payload.encoding || "")}</span>
        <span>Sort: ${escapeHtml(mapping.sort || "none")}</span>
        <span>Timestamps: ${escapeHtml((mapping.timestamps || []).join(", ") || "none")}</span>
        <span>Booleans: ${escapeHtml((mapping.booleans || []).join(", ") || "none")}</span>
        <span>Colour rules: ${mapping.format_rules || 0}</span>
      </div>
      ${derived ? `<div class="note">Derived on import:<ul>${derived}</ul></div>` : ""}
      ${(mapping.missing || []).length ? `<div class="note">Profile fields absent from this file: ${escapeHtml(mapping.missing.join(", "))}</div>` : ""}
      ${sample}
      <input type="hidden" class="preview-source" value="${escapeHtml(payload.path || "")}">
    </div>`;
  }).join("");
}

/* A new separator or encoding changes what the file would become: re-read the
   previews already on screen rather than importing under the old reading. */
async function refreshPreviews(changedItems) {
  if (!previewState.items.length) return;
  const identifier = state.openCase?.id;
  if (!identifier) return;
  const items = previewState.items;
  const reading = previewReading(items);
  if (!reading) return;
  const options = csvOptions();
  $("preview-note").textContent = "Re-reading the chosen preview…";
  try {
    for (const item of Array.isArray(changedItems) ? changedItems : items) {
      if (!currentPreview(identifier, items)) return;
      const source = item.payload?.path;
      if (!source) continue;
      try {
        const sheet = item.sheet || item.payload.sheet;
        const payload = await apiPost(`/api/cases/${identifier}/preview`,
          importDestinationFields({ source, ...options, sheet }));
        if (!currentPreview(identifier, items)) return;
        if (sheet && payload.sheet !== sheet) throw new Error("The preview did not read the chosen sheet.");
        item.payload = payload;
        item.sheet = payload.sheet || "";
        delete item.error;
      } catch (error) {
        if (!currentPreview(identifier, items)) return;
        item.error = error.message;
      }
    }
    if (!currentPreview(identifier, items)) return;
    const failed = items.filter(item => !previewImportable(item)).length;
    $("preview-note").textContent = `Re-read with the chosen options: ${items.length - failed} file(s) ready`
      + (failed ? `; ${failed} could not be previewed. They will not be imported.` : ". Nothing has been read into the case yet.");
    $("preview-note").classList.toggle("err", Boolean(failed));
  } finally {
    finishPreviewReading(reading, identifier, items);
  }
}

/* An import runs on the server, in the background: the window stays usable, the
   progress is visible, and the run can be stopped without losing what was read. */
async function startImportJob(caseId, source, layout, options, sheet, parsingThreads, destination) {
  const body = new FormData();
  body.append("organization", layout);
  if (destination) body.append("destination", destination);
  if (Array.isArray(source)) source.forEach((item) => body.append("sources", item));
  else body.append("source", source);
  if (options.delimiter) body.append("delimiter", options.delimiter);
  if (options.encoding) body.append("encoding", options.encoding);
  if (sheet) body.append("sheet", sheet);
  if (Number.isInteger(parsingThreads)) body.append("parsing_threads", String(parsingThreads));
  const response = await fetch(url(`/api/cases/${caseId}/import-jobs`), { method: "POST", body });
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.detail || response.statusText);
  return payload.job;
}

async function followImportJob(job, operation) {
  const own = !operation;
  operation ||= createOperation("import", "Importing", state.openCase?.id);
  operation.job = job;
  operation.preview = null;
  operation.stopRequested = false;
  if (operationVisible(operation)) $("import-progress-stop").disabled = false;
  for (;;) {
    let payload;
    try {
      payload = await api(`/api/import-jobs/${job}`, {
        cache: "no-store", signal: AbortSignal.timeout(JOB_REQUEST_TIMEOUT),
      });
    } catch (error) {
      if (error.status === 404) {
        const outcome = { status: "error", error: error.message };
        if (own) finishOperation(operation, error.message, true);
        return outcome;
      }
      updateOperation(operation, { ...operation.payload, message: `Import progress unavailable — retrying: ${error.message}` });
      await new Promise(resolve => setTimeout(resolve, 1500));
      continue;
    }
    if (payload.status === "cancelling") operation.stopRequested = true;
    updateOperation(operation, payload);
    if (payload.password_request && !operation.stopRequested) {
      const request = payload.password_request;
      if (!operationVisible(operation) || askState.resolve) {
        updateOperation(operation, { ...payload, message: "Waiting for the archive credentials. Reopen this job to respond." });
        await new Promise(resolve => setTimeout(resolve, 1200));
        continue;
      }
      const password = await ask({
        title: "Unlock archive", label: request.identity ? "Key passphrase (if needed)" : "Password", password: true,
        note: (request.identity ? (request.retry ? "Identity or key passphrase rejected. Try again for " : "Private identity required for ") : request.retry ? (request.profiles ? "Incorrect password or encryption profile. Try again for " : "Incorrect password. Try again for ") : "Password required for ") + request.archive,
        profiles: request.profiles,
        identity: request.identity,
        allowSkip: true,
      });
      // A different dialog taking the screen must not cancel a password request.
      if (!operationVisible(operation)) continue;
      try {
        const answer = password === null ? { id: request.id, cancel: true } : { id: request.id, ...(typeof password === "object" ? password : { password }) };
        if (answer.identity instanceof File) {
          const bytes = new Uint8Array(await answer.identity.arrayBuffer());
          let binary = "";
          for (let offset = 0; offset < bytes.length; offset += 32768) binary += String.fromCharCode(...bytes.subarray(offset, offset + 32768));
          answer.identity = btoa(binary);
        }
        await apiPost(`/api/import-jobs/${job}/password`, answer);
      } catch (error) { if (operationVisible(operation)) say(error.message, true); }
      continue;
    }
    if (!["running", "cancelling", "pending", "queued"].includes(payload.status)) {
      operation.job = null;
      if (own) finishOperation(operation);
      return payload;
    }
    await new Promise(resolve => setTimeout(resolve, 1200));
  }
}

async function stopImportJob() {
  const operation = displayedOperation;
  const job = operation?.job;
  if (!job || operation.stopping || operation.stopRequested || operation.kind === "erasure") return;
  operation.stopping = true;
  // Stop the remaining selection even if this particular server job has
  // already committed by the time the cancellation reaches it.
  if (operation.kind === "import") operation.stopAfterCurrent = true;
  $("import-progress-stop").disabled = true;
  $("import-progress-message").textContent = "Stopping at the next checkpoint…";
  try {
    const root = operation.kind === "task" ? "tasks" : "import-jobs";
    const result = await apiPost(`/api/${root}/${job}/cancel`, {}, AbortSignal.timeout(JOB_REQUEST_TIMEOUT));
    if (operation.job !== job) return;
    operation.stopRequested = result.cancelled !== false || result.status === "cancelling";
    if (operationVisible(operation) && !operation.stopRequested)
      $("import-progress-message").textContent = "Finishing this operation…";
  } catch (error) {
    if (!activeOperations.has(operation.token) || operation.job !== job || operation.stopRequested) return;
    if (operationVisible(operation)) say(error.message, true);
    else rememberMessage(`${operation.caseName}: Stop failed — ${error.message}`, true);
  } finally {
    operation.stopping = false;
    if (operationVisible(operation))
      $("import-progress-stop").disabled = !operation.job || operation.stopRequested;
  }
}

/* What a stopped import leaves in the case, said the way the analyst needs it. */
function importStoppedMessage(files, kept) {
  const parts = [];
  if (files) parts.push(`${files} file(s) imported`);
  if (kept) parts.push(`${kept} completed analysis grid${kept === 1 ? "" : "s"} kept`);
  return "Import stopped — " + (parts.length ? parts.join(", ") : "no analysis grid was created");
}

function importReadIssues(result) {
  const unread = [];
  if (result.failed_files) unread.push(`${result.failed_files} file(s)`);
  if (result.incomplete_members) unread.push(`${result.incomplete_members} archive member(s)`);
  const issues = unread.length ? [`${unread.join(" and ")} could not be read.`] : [];
  if (result.warning_files) issues.push(`${result.warning_files} file(s) were read with warnings or incomplete results.`);
  return issues.length ? `${issues.join(" ")} See Imports.` : "";
}

async function confirmImport() {
  const caseId = state.openCase?.id;
  if (!caseId || !previewState.items.length || previewState.reading || previewState.capacity?.loading) return;
  const revision = caseOpenRevision;
  const parsingThreads = previewState.capacity?.available ? $("import-threads").valueAsNumber : null;
  const layout = $("import-layout").value || "artifacts";
  const destination = $("import-destination").value;
  const options = csvOptions();
  let imported = 0;
  let kept = 0;
  let stopped = false;
  let interruption = "";
  let notice = "";
  const failures = [];
  const collectionKeys = [];
  const finishedMessage = () => interruption || (stopped ? importStoppedMessage(imported, kept)
    : failures.length ? `${imported ? `Import finished with errors — ${imported} file(s) imported` : "Import failed"} — ${failures.join(" · ")}`
    : `${imported} file(s) imported${notice ? " — " + notice : ""}`);
  const failedMessage = (outcome) => outcome.error || outcome.result?.message
    || "No analysis could be read. See Imports for file diagnostics.";
  const ready = structuredClone(previewState.items.filter(previewImportable));
  if (!ready.length) return;
  const operation = createOperation("import", "Importing", caseId);
  const foreground = () => state.openCase?.id === caseId
    && revision === caseOpenRevision && operationVisible(operation);
  const refresh = async () => {
    const message = finishedMessage();
    const wasForeground = foreground();
    // Closing the progress dialog must not expose a previous import's success
    // while the refreshed case and its analyses have not arrived yet.
    if (wasForeground) say("Refreshing case after import…");
    finishOperation(operation);
    if (wasForeground) {
      const refreshRevision = caseOpenRevision + 1;
      const refreshed = await openCase(caseId);
      if (refreshed && state.openCase?.id === caseId && caseOpenRevision === refreshRevision) {
        say(message, stopped || failures.length > 0);
        if (collectionKeys.length) importDirectory.open(caseId, collectionKeys, stopped || failures.length ? message : "");
        return;
      }
    }
    if (!wasForeground && await refreshBackgroundImport(caseId)) {
      rememberMessage(`${operation.caseName}: ${message}`, stopped || failures.length > 0);
      return;
    }
    rememberMessage(`${operation.caseName}: ${message}. Refresh that case to read its results.`, stopped || failures.length > 0);
  };
  // Files chosen together are one collection: the layout (per file, per artifact family, or one
  // grid for everything) is how that collection is laid out, so it is imported in one go. A
  // workbook is read sheet by sheet and keeps its own import.
  // Archives and folders form one operation even in per-file layout, so
  // adjacent volumes, duplicate files and verified passwords are shared.
  // A chosen worksheet must not prevent the other sources from being merged.
  const collection = ready.filter(item => !previewWorkbook(item));
  const paths = new Set(collection.map(item => item.payload.path.toLowerCase()));
  const hasCompanions = [...paths].some(path => companionOwner(path) !== path && paths.has(companionOwner(path)));
  const together = collection.length > 1 && (layout !== "files" || hasCompanions ||
    collection.some(item => ["folder", "archive"].includes(item.payload.kind)));
  const batches = [];
  for (const item of ready) {
    if (!together || previewWorkbook(item)) batches.push([item]);
    else if (item === collection[0]) batches.push(collection);
  }
  for (const batch of batches) {
    const item = batch[0];
    const grouped = batch.length > 1;
    const source = grouped ? batch.map(entry => entry.payload.path) : item.payload.path;
    const name = grouped ? `${batch.length} sources` : item.name;
    if (operation.stopAfterCurrent) { stopped = true; break; }
    const message = `Importing ${name}…`;
    if (foreground()) say(message);
    updateOperation(operation, {message});
    try {
      const job = await startImportJob(caseId, source, layout, options,
        grouped ? "" : item.sheet || item.payload.sheet || "",
        batch.some(entry => entry.payload.kind === "folder") ? parsingThreads : null, destination);
      const outcome = await followImportJob(job, operation);
      if (outcome.result?.collection) collectionKeys.push(importDirectory.key(outcome.result.collection));
      // A folder is one source holding several files: say how many were read, not "1".
      if (["complete", "complete_with_warnings"].includes(outcome.status) && outcome.result?.analyses) {
        notice = outcome.result.notice || notice;
        imported += outcome.result.read_files ?? batch.reduce((count, entry) =>
          count + Math.max(1, Number(entry.payload.count || 0)), 0);
        const issues = importReadIssues(outcome.result);
        if (issues) failures.push(grouped ? issues : `${name} — ${issues}`);
      } else if (outcome.status === "cancelled" || outcome.status === "interrupted") {
        stopped = true;
        kept = (outcome.result && outcome.result.analyses) || 0;
        if (outcome.status === "interrupted") interruption = outcome.message || "";
        break;
      } else {
        failures.push(`${name}: ${failedMessage(outcome)}`);
      }
    } catch (error) {
      failures.push(`${name}: ${error.message}`);
      break;
    }
  }
  await refresh();
}

/* ---------- import ---------- */

/* ---------- cases ---------- */

let caseDialogMode = "create";

function openCaseDialog(mode) {
  caseDialogMode = mode;
  const current = mode === "rename" ? targetCase() : null;
  if (mode === "rename" && !current) { say("Select or open a case first", true); return; }
  $("case-modal-title").textContent = mode === "rename" ? "Edit the case" : "New case";
  $("case-name").value = current ? current.name : "";
  clearCaseNameError();
  $("case-description").value = current ? current.description || "" : "";
  $("case-zone").value = current?.display_timezone || "UTC";
  $("case-environment").value = current ? current.environment || "unspecified" : "unspecified";
  $("case-status").value = current ? current.status || "open" : "open";
  $("case-status-row").style.display = mode === "rename" ? "flex" : "none";
  $("case-name").closest(".row").style.display = "flex";
  $("case-confirm").textContent = mode === "rename" ? "Save" : "Create";
  $("case-modal").dataset.target = current ? current.id : "";
  $("case-modal").classList.add("show");
}

function clearCaseNameError() {
  $("case-name").removeAttribute("aria-invalid");
  $("case-name-error").textContent = "";
}

async function saveCase() {
  // Save case: everything the case holds is written as it changes; what is still only on
  // screen is the layout of the analysis in view, so that is written now, and said.
  if (!state.openCase) { say("No case is open", true); return; }
  const identifier = state.openCase.id;
  const origin = resultGrid.originSession();
  const payload = origin ? {analysis: origin.analysis, display: origin.display} : state.openCase.analyses.length && !currentAnalysis()?.result_grid
    ? { analysis: state.analysis, display: currentDisplay() } : {};
  try {
    await flushLayouts();
    const saved = await apiPost(`/api/cases/${identifier}/save`, payload);
    say(`Case saved at ${caseTime(new Date())} — `
      + `${saved.recovery_points} recovery point(s) in History`);
  } catch (error) {
    say(error.message, true);
  }
}

async function confirmCaseDialog() {
  const field = $("case-name");
  const name = field.value.trim();
  if (!name) {
    $("case-name-error").textContent = "A name is required";
    field.setAttribute("aria-invalid", "true");
    field.focus();
    return;
  }
  const target = $("case-modal").dataset.target;
  closeModals();
  try {
    if (caseDialogMode === "rename") {
      await apiPatch(`/api/cases/${target}`, {
        name, description: $("case-description").value,
        environment: $("case-environment").value, display_timezone: $("case-zone").value.trim(), status: $("case-status").value });
      if (state.openCase && state.openCase.id === target) await openCase(target);
      say(`Case saved: ${name}`);
    } else {
      // A new case belongs to the driver library, outside this case's volume.
      const endpoint = CASE_PREFIX ? new URL("/api/cases", location.origin).href : "/api/cases";
      const created = await apiPost(endpoint, { name, description: $("case-description").value,
                                               environment: $("case-environment").value, display_timezone: $("case-zone").value.trim() });
      if (CASE_PREFIX) {
        location.assign(`/case/${created.id}/`);
        return;
      }
      await loadCases();
      // Like the desktop, a case that has just been created is the one being worked on.
      await openCase(created.id);
      say(`Case created: ${created.name}`);
      return;
    }
    await loadCases();
    showTab("cases");
  } catch (error) {
    say(error.message, true);
  }
}

/* Archive / Reactivate: the status of the case, as the desktop's Archive button sets it. */
async function toggleArchive() {
  const target = targetCase();
  if (!target) { say("Select or open a case first", true); return; }
  const status = target.status === "archived" ? "open" : "archived";
  try {
    await apiPatch(`/api/cases/${target.id}`, { status });
    await loadCases();
    say(status === "archived"
      ? `${target.name} is archived: it leaves the list unless “Include archived” is ticked`
      : `${target.name} is back in progress`);
  } catch (error) {
    say(error.message, true);
  }
}

/* Archive and free the space: the case is packed outside its folder, the folder is emptied, and
   the catalogue keeps the entry, which Restore brings back as a working case. */
async function freeCaseSpace() {
  if (CASE_PREFIX) {
    say("Archive and free the space is available in standalone Host. Use Archive to change the case status.", true);
    return;
  }
  const target = targetCase();
  if (!target) { say("Select or open a case first", true); return; }
  if (!window.confirm(`Pack “${target.name}” into an archive outside its folder and free the folder?\n`
    + "The case stays in the list; Restore brings it back.")) return;
  if (state.openCase?.id === target.id && !analystGraphs.confirmLeave()) return;
  try {
    const result = await apiPost(`/api/cases/${target.id}/archive`, {});
    if (state.openCase?.id === target.id) closeCase({ discardConfirmed: true });
    await loadCases();
    say(`Archived: ${Math.round(result.removed_bytes / 1024)} kB freed, archive of ${Math.round(result.bytes / 1024)} kB at ${result.archive}`);
  } catch (error) {
    say(error.message, true);
  }
}

async function restoreCaseFromArchive() {
  if (CASE_PREFIX) {
    say("Restore a case storage archive in standalone Host.", true);
    return;
  }
  const target = targetCase();
  if (!target || !target.storage_archive) { say("Select a case kept in an archive first", true); return; }
  try {
    const result = await apiPost(`/api/cases/${target.id}/restore`, {});
    await loadCases();
    state.selectedCase = result.id;
    renderCases();
    say(`Restored as “${result.name}”: ${result.analyses} analysis(es)`);
  } catch (error) {
    say(error.message, true);
  }
}

let destructionDraft = null;
let driverCaseErased = false;

async function openDestroyDialog() {
  const target = targetCase();
  if (!target) { say("Select a case to erase", true); return; }
  const caseId = target.id;
  const name = target.name;
  const dialog = $("destroy-modal");
  const draft = { caseId, name, attachments: [] };
  destructionDraft = draft;
  resetExportTemplate("destruction-template", caseId);
  $("destroy-photos").value = "";
  $("destroy-photos").disabled = false;
  dialog.querySelector('[data-act="destroy-run"]').disabled = false;
  $("destroy-photo-count").textContent = "";
  $("destroy-certificate").value = "";
  $("destroy-reason").value = "";
  $("destroy-confirm").value = "";
  $("destroy-method").value = "dod3";
  $("destroy-target").textContent = `Case: ${name} — type that name to confirm.`;
  $("destroy-modal").classList.add("show");
  /* Where the certificate goes: the analyst decides, because a document nobody can find
     was not written. The service gives its own default; the driver's folder cannot move. */
  try {
    const settings = await api("/api/settings");
    if (destructionDraft !== draft) return;
    const field = $("destroy-certificate");
    field.value = settings.certificate_folder || "";
    field.readOnly = settings.certificate_choice === false;
    $("destroy-certificate-note").textContent = settings.certificate_choice === false
      ? "the driver writes it there, outside the case volume"
      : "an absolute path on the server, outside the case";
  } catch (_) { /* the service's default stands */ }
  /* A portable package or an archive of this case is the case: the dialog says
     how much of it lives outside the folder, before the analyst commits. */
  try {
    const response = await fetch(url(`/api/cases/${caseId}/residue`));
    if (!response.ok) return;
    const residue = await response.json();
    if (destructionDraft !== draft) return;
    const names = (residue.items || []).map(item => `${item.folder}/${item.name}`);
    const shown = names.slice(0, 3).join(", ") + (names.length > 3 ? ", …" : "");
    $("destroy-target").textContent = residue.files
      ? `Case: ${name} — type that name to confirm. ${residue.files} file(s) outside the folder (${shown}) are erased with it.`
      : `Case: ${name} — type that name to confirm. Nothing was left outside the folder.`;
  } catch (error) {
    /* The destruction still works without the inventory; the note stays plain. */
  }
}

/* The photos go with the case, not with the browser: they are stored beside it and
   fingerprinted, then embedded in the certificate by the core generator. */
async function uploadDestroyPhotos(files, draft) {
  const {caseId} = draft;
  const sources = [];
  for (const file of files) {
    const data = new FormData();
    data.append("file", file);
    const response = await fetch(url(`/api/cases/${caseId}/preview-upload`),
                                 { method: "POST", body: data });
    if (!response.ok) throw new Error(await response.text());
    const saved = await response.json();
    sources.push(saved.path || saved.source);
  }
  const response = await fetch(url(`/api/cases/${caseId}/destruction/attachments`), {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ sources }),
  });
  if (!response.ok) throw new Error(await response.text());
  const kept = await response.json();
  if (destructionDraft !== draft) return;
  draft.attachments = kept.attachments || [];
  $("destroy-photo-count").textContent = `${kept.count} photo(s)`;
  say(`${kept.count} photo(s) for the certificate`);
}

async function runDestroy() {
  if (!destructionDraft) return;
  const {caseId, name, attachments} = destructionDraft;
  const confirmation = $("destroy-confirm").value.trim();
  if (confirmation !== name) { say("The typed name does not match", true); return; }
  const template = exportTemplateOptions("destruction-template", caseId);
  if (!template) return;
  if (state.openCase?.id === caseId && !analystGraphs.confirmLeave()) return;
  const body = {
    method: $("destroy-method").value,
    operator: $("destroy-operator").value,
    witness: $("destroy-witness").value,
    reason: $("destroy-reason").value,
    confirmation,
    attachments,
    certificate_folder: $("destroy-certificate").value.trim(),
    ...template,
  };
  if ([...activeOperations.values()].some(op => op.caseId === caseId && op.kind === "erasure")) return;
  const operation = createOperation("erasure", "Erasing case", caseId);
  operation.note = "The certificate is written after the files have been processed.";
  $("import-progress-note").textContent = operation.note;
  updateOperation(operation, {message: "Preparing erasure", progress: {percent: 0}});
  try {
    const payload = await followErasure(url(`/api/cases/${caseId}/destruction/jobs`), body,
      snapshot => updateOperation(operation, snapshot));
    finishOperation(operation);
    const partial = payload.status === "partial";
    if (state.openCase?.id === caseId) closeCase({ discardConfirmed: true });
    if (CASE_PREFIX && (!partial || payload.folder_removed === true)) {
      // A removed case directory no longer has a routable API prefix, even if
      // the Driver reports a partial outcome because other material remains.
      // Keep that outcome truthful while removing only the unavailable case.
      driverCaseErased = true;
      state.cases = state.cases.filter(item => item.id !== caseId);
      const remainingHistory = reviewHistory.filter(place => place.caseId !== caseId);
      reviewHistory.splice(0, reviewHistory.length, ...remainingHistory);
      $("workspace-back").disabled = reviewHistory.length === 0;
      renderCases();
    } else {
      await loadCases();
    }
    showTab("cases");
    const outside = payload.outside ? `, ${payload.outside} outside the folder` : "";
    const word = payload.certificate_word ? ` · Word: ${payload.certificate_word}` : "";
    const diagnostics = [
      payload.volume_error && `Volume: ${payload.volume_error}`,
      payload.operation_error && `Operation: ${payload.operation_error}`,
      payload.certificate_error && `Certificate: ${payload.certificate_error}`,
      payload.journal_error && `Journal: ${payload.journal_error}`,
      payload.certificate_word_error && `Word export failed: ${payload.certificate_word_error}`,
      partial && payload.journal && `Journal: ${payload.journal}`,
      partial && payload.residue?.length && `Reported residue: ${payload.residue.join(", ")}`,
    ].filter(Boolean);
    const outcome = partial ? "Erasure incomplete" : "Case erased";
    const files = payload.method === "quick"
      ? `${payload.deleted_files}/${payload.files} file(s) deleted without overwrite`
      : `${payload.verified_files ?? payload.files}/${payload.files} file(s) verified and removed`;
    const details = diagnostics.length ? " · " + diagnostics.join(" · ") : "";
    say(`${outcome}: ${files}${outside}, certificate ${payload.certificate || "unavailable"}${word}${details}`,
      partial || Boolean(diagnostics.length));
  } catch (error) {
    finishOperation(operation, error.message, true);
  }
}

async function apiPut(path, body) {
  return apiJson(await hostFetch(path, {
    method: "PUT", headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body ?? {}) }));
}

async function apiDelete(path) {
  return apiJson(await hostFetch(path, { method: "DELETE", headers: { Accept: "application/json" } }));
}

async function apiPost(path, body, signal) {
  return apiJson(await hostFetch(path, { method: "POST", headers: { "Content-Type": "application/json" },
                                       body: JSON.stringify(body), signal }));
}

async function apiPatch(path, body) {
  return apiJson(await hostFetch(path, { method: "PATCH", headers: { "Content-Type": "application/json" },
                                        body: JSON.stringify(body) }));
}

async function loadCases() {
  try {
    const payload = await api("/api/cases");
    state.cases = payload.cases;
    $("caseroot").textContent = payload.root;
    renderCases();
    $("casecombo-label").textContent = state.openCase ? state.openCase.name : "No case open";
    say(`${payload.cases.length} case(s) in the library${payload.errors.length ? " — " + payload.errors.length + " unreadable" : ""}`);
  } catch (error) {
    say(error.message, true);
  }
}

const CASE_STATUS = { open: "In progress", closed: "Finished", archived: "Archived" };

/* Library actions follow the visible selection. Elsewhere the workspace belongs
   to the open case, even if a different library row was selected earlier. */
function targetCase() {
  return $("tab-cases").getAttribute("aria-selected") === "true"
    ? state.cases.find(item => item.id === state.selectedCase)
    : state.openCase;
}

function renderCases() {
  const term = ($("case-search").value || "").toLowerCase();
  const archived = $("case-archived").checked;
  const matches = state.cases.filter((item) => {
    if (!archived && item.status === "archived") return false;
    return !term || [item.name, item.description, item.environment, item.id, item.status]
      .join(" ").toLowerCase().includes(term);
  });
  if (!matches.some(item => item.id === state.selectedCase)) state.selectedCase = null;
  const body = $("cases-body");
  body.innerHTML = matches.map((item) => `
    <tr data-case="${escapeHtml(item.id)}" tabindex="-1" class="${
      [state.openCase && state.openCase.id === item.id ? "sel" : "",
       state.selectedCase === item.id ? "selected" : ""].filter(Boolean).join(" ")}">
      <td title="${escapeHtml([item.name, item.description].filter(Boolean).join(" — "))}">${escapeHtml(item.name || "(unnamed)")}</td>
      <td>${escapeHtml(String(item.collection_count ?? (item.collections || []).length ?? 0))}</td>
      <td>${escapeHtml(CASE_STATUS[item.status] || item.status || "—")}${item.storage_archive ? " · kept in an archive" : ""}</td>
      <td>${escapeHtml(String(item.analysis_count ?? 0))}</td>
      <td>${escapeHtml(caseTime(item.created, item.display_timezone || "UTC") || "—")}</td>
      <td>${escapeHtml(caseTime(item.updated, item.display_timezone || "UTC") || "—")}</td>
      <td>${escapeHtml(item.environment && item.environment !== "unspecified" ? item.environment : "—")}</td>
    </tr>`).join("");
  $("case-count").textContent = `${matches.length} case(s) displayed`;
  renderCaseSelection();
  $("cases-empty").hidden = matches.length > 0;
  const empty = $("cases-empty");
  if (state.cases.length) {
    empty.textContent = "No case matches this filter.";
  } else {
    empty.innerHTML = "<h2>Your case library is empty</h2><p>Create a case or import a portable case to begin. Desktop cases appear here when their folders are added to the library.</p>";
  }
}

/* What depends on the selected case, without rebuilding the table: a click must not replace the
   rows, or the second click of a double click lands on a row that is no longer there. */
function renderCaseSelection() {
  const target = state.cases.find(item => item.id === state.selectedCase);
  const rows = $("cases-body").querySelectorAll("tr[data-case]");
  const focusable = target?.id || rows[0]?.dataset.case;
  rows.forEach((row) => {
    row.tabIndex = row.dataset.case === focusable ? 0 : -1;
    row.classList.toggle("selected", row.dataset.case === state.selectedCase);
    row.classList.toggle("sel", Boolean(state.openCase) && row.dataset.case === state.openCase.id);
  });
  for (const button of $("cases-view").querySelectorAll("button[data-case-selection]")) button.disabled = !target;
  $("case-footer-description").textContent = target
    ? (target.description || "No description for this case.")
    : "Select a case to read its description.";
  $("archive-case").textContent = target && target.status === "archived" ? "Reactivate" : "Archive";
  $("restore-case").hidden = !(target && target.storage_archive);
}

let caseOpenRevision = 0;
let importCatalogueRequest = 0;

async function loadImportPreview(operation) {
  const job = operation.job;
  const layout = operation.taskKind === "reorganize";
  const revision = operation.payload?.preview_revision;
  const request = layout ? `${job}/${revision}` : job;
  if (!job || !operation.payload?.preview_available || operation.preview || operation.previewRequest === request) return;
  operation.previewRequest = request;
  try {
    const preview = await api(`/api/${layout ? "tasks" : "import-jobs"}/${job}/preview`);
    if (activeOperations.get(operation.token) !== operation || operation.job !== job || !operation.payload?.preview_available) return;
    if (layout && (preview.revision !== revision || operation.payload.preview_revision !== revision)) return;
    operation.preview = preview;
    if (!layout && state.openCase?.id === operation.caseId && !state.openCase.analyses.length) renderEmptyCaseGrid();
    if (operationVisible(operation)) paintProgressPreview(operation);
  } catch (error) {
    if (error.status !== 404 && operation.job === job && !operation.previewWarning) {
      operation.previewWarning = true;
      rememberMessage(`${operation.caseName}: ${error.message}`, true);
    }
  } finally {
    if (operation.previewRequest === request) operation.previewRequest = null;
  }
}

function importPreviewTable(preview, layout = false) {
  const table = document.createElement("table");
  table.className = "import-preview";
  table.setAttribute("aria-label", layout ? "Combined grid preview" : "Verified import preview");
  const status = layout ? "Read-only preview while the full grid is being built" : "Read-only preview during import";
  const collection = layout && preview.collections > 1 ? ` · Collection ${preview.collection} of ${preview.collections}` : "";
  table.createCaption().textContent = `${preview.label}${collection} · ${status} · First ${preview.rows.length} of ${preview.total_rows} rows · ${preview.columns.length} of ${preview.total_columns} fields`;
  const header = table.createTHead().insertRow();
  for (const name of preview.columns) {
    const th = document.createElement("th");
    th.scope = "col";
    th.textContent = name;
    header.append(th);
  }
  const body = table.createTBody();
  for (const values of preview.rows) {
    const row = body.insertRow();
    for (const value of values) row.insertCell().textContent = value ?? "";
  }
  return table;
}

function paintProgressPreview(operation) {
  const panel = $("import-preview-panel"), target = $("import-preview-rows");
  const layout = operation?.taskKind === "reorganize";
  const job = operation?.payload?.preview_available
    ? (layout ? `${operation.job}/${operation.payload.preview_revision}` : operation.job) : "";
  if (panel.dataset.job !== job) {
    panel.open = Boolean(layout && job);
    panel.dataset.job = job;
    panel.querySelector("summary").textContent = layout ? "Combined grid preview" : "Preview verified rows";
    target.replaceChildren();
  }
  panel.hidden = !job;
  if (!job || !panel.open) return;
  if (!operation.preview) loadImportPreview(operation);
  else if (!target.firstChild) target.append(importPreviewTable(operation.preview, layout));
}

function renderEmptyCaseGrid() {
  const imports = [...activeOperations.values()].filter(op => op.kind === "import" && op.caseId === state.openCase?.id);
  const operation = imports.find(op => op.preview) || imports[0];
  if (operation) {
    clearGrid("Import in progress. Waiting for verified analyses.");
    if (operation.preview) $("grid-empty").replaceChildren(importPreviewTable(operation.preview));
    else if (operation.payload?.preview_error) $("grid-empty").textContent = "Import in progress. The verified preview could not be opened.";
    else loadImportPreview(operation);
  } else {
    clearGrid("Import the first evidence", [["Import evidence…", "import-evidence"]],
      "Choose a file, a collection folder or a disk image for this case.");
  }
}

function updateCaseSummary(detail) {
  const summary = state.cases.find(item => item.id === detail.id);
  if (summary) Object.assign(summary, {
    analysis_count: detail.analysis_count,
    collection_count: detail.collection_count,
    updated: detail.updated,
  });
}

function initialCaseAnalysis(detail) {
  const available = detail.analyses.filter(item => !item.unavailable_destination);
  const first = available[0];
  // Supporting-file unions may precede the artifact grids in the saved session.
  return mergedSupportingGrid(first)
    ? available.find(item => !["Supporting files", "Files inventory"].includes(item.family)) || first
    : first;
}

async function refreshBackgroundImport(identifier) {
  const previous = state.openCase, revision = caseOpenRevision;
  if (previous?.id !== identifier) return false;
  const request = ++importCatalogueRequest;
  const isCurrent = () => revision === caseOpenRevision && request === importCatalogueRequest && previous === state.openCase;
  try {
    const detail = await api(`/api/cases/${identifier}?include_headers=false`);
    if (!isCurrent()) return false;
    const selected = currentAnalysis();
    const kept = selected && detail.analyses.find(item => item.recorded_path === selected.recorded_path);
    Object.assign(previous, detail, {closed: previous.closed});
    updateCaseSummary(detail);
    // Keep an existing grid's filters, selection and viewport. A new grid
    // can load beneath the current tab without navigating away from it.
    const loadGrid = !kept || kept.index !== state.analysis;
    if (loadGrid) {
      const next = kept || detail.analyses.find(item => item.active && item.session_view) || initialCaseAnalysis(detail);
      state.analysis = next?.index ?? 0;
      resetAnalysisQuery();
      if (next?.session_view) applyViewFields(next.session_view);
    }
    syncCaseLayout(detail);
    renderTree();
    renderCases();
    if ($("tab-imports").classList.contains("active")) loadImports();
    if (!detail.analyses.length) renderEmptyCaseGrid();
    else if (loadGrid) return await loadRows(true);
    return true;
  } catch (error) {
    if (!isCurrent()) return false;
    if (!previous.analyses.length) clearGrid("Unable to refresh the imported analyses. Reopen the case to retry.");
    rememberMessage(`${operationLabel(identifier)}: ${error.message}`, true);
    return false;
  }
}

function syncCaseLayout(detail, changedCase = false) {
  const layout = $("import-layout");
  if (detail.layout && [...layout.options].some(option => option.value === detail.layout)) {
    layout.value = detail.layout;
  } else if (detail.layout === "mixed" || (!detail.layout && detail.analyses.some(item => item.collection?.layout))) {
    layout.value = "";
  } else if (changedCase || !layout.value) {
    layout.value = "artifacts";
  }
}

async function openCase(identifier, analysisIndex = null, familyLayout = false, onDiscardCanceled, preserveTab = false, searchNavigation = null, initialNavigation = false) {
  const revision = ++caseOpenRevision;
  try {
    const kept = state.cases.find((item) => item.id === identifier);
    if (kept && kept.storage_archive) {
      state.selectedCase = identifier;
      renderCaseSelection();
      say("This case is kept in an archive: press Restore… to bring it back", true);
      return;
    }
    const detail = await api(`/api/cases/${identifier}?include_headers=false`);
    if (revision !== caseOpenRevision || (searchNavigation && !searchNavigation.current())) return false;
    const changedCase = state.openCase?.id !== detail.id;
    const workspaceTab = preserveTab && !changedCase
      ? $("doctabs").querySelector(".tab.active")?.dataset.tab : null;
    if (changedCase && !analystGraphs.confirmLeave()) {
      onDiscardCanceled?.();
      return false;
    }
    try { await migrateSourceClocks(detail); } catch (error) { say(error.message, true); }
    if (revision !== caseOpenRevision || (searchNavigation && !searchNavigation.current())) return false;
    detail.closed = [];
    state.selectedCase = identifier;
    const previousAnalyses = state.openCase?.analyses || [];
    const analysisPathsChanged = changedCase || detail.analyses.length !== previousAnalyses.length
      || detail.analyses.some((item, index) => item.recorded_path !== previousAnalyses[index]?.recorded_path);
    if (changedCase) {
      rememberReviewPlace();
      recentGridSchemas.clear();
      dismissClientDialog();
    }
    state.openCase = detail;
    if (changedCase) memoryWorkspace.setCase(detail.id);
    if (changedCase) recoveryWorkspace.setCase(detail.id);
    if (!searchNavigation) searchResults.setCase(detail.id, !changedCase && analysisPathsChanged);
    updateCaseSummary(detail);
    const keepTimeline = familyLayout && !changedCase && Boolean(timelineState.payload);
    const timelineVisible = keepTimeline && $("tab-timeline").classList.contains("active");
    if (analysisPathsChanged) {
      resetCoverage();
      if (!changedCase) $("coverage-modal").classList.remove("show");
      if (!keepTimeline || $("timeline-filters").checked || Object.keys(timelineState.dates).length) resetTimeline();
      else {
        sourceRowRequest++;
        clearTimelineRecordSelection();
        setTimelineRowActions(false);
      }
      resetFindings();
      resetGraph(!changedCase);
    }
    if (changedCase) {
      importDirectory.close();
      if (displayedOperation) closeModals();
      $("retry-modal").classList.remove("show");
      $("analyses-modal").classList.remove("show");
      analysesDialog = null;
      retryState.caseId = null;
      resetCoverage();
      coverageTools = null;
      $("coverage-modal").classList.remove("show");
      $("coverage-plan-modal").classList.remove("show");
      previewState.items = [];
      cancelPreviewReading();
      cancelImportDestinations();
      $("import-modal").classList.remove("show");
      resetExportTemplate("tracking-template", detail.id);
      resetExportTemplate("tracking-report-template", detail.id);
      $("client-redactions").value = "";
      resetClientPreview();
      resetWorkspace();
      resetIoc();
      resetImports();
    } else {
      // A layout rebuild can assign different grid indices to the same case.
      resetScenario();
    }
    const analysis = detail.analyses.find(item => !item.unavailable_destination
      && (item.index === analysisIndex || item.recorded_path === analysisIndex))
      || (changedCase && lastInvestigationAnalysis(detail))
      || detail.analyses.find(item => item.active && item.session_view && !item.unavailable_destination)
      || initialCaseAnalysis(detail);
    state.analysis = analysis?.index ?? 0;
    if (familyLayout && analysis?.family_layout) revealFamilyTree(detail, analysis);
    resetAnalysisQuery();
    if (analysis?.session_view) applyViewFields(analysis.session_view);
    syncCaseLayout(detail, changedCase);
    $("casecombo-label").textContent = detail.name || "Case";
    $("resume-investigation").hidden = false;
    // Startup's case request may finish after the analyst has already chosen a tab.
    const requestedTab = initialNavigation && tabChosen
      ? $("doctabs").querySelector(".tab.active")?.dataset.tab : workspaceTab;
    const restoredTab = requestedTab === "search-results" && $("tab-search-results").hidden ? null : requestedTab;
    showTab(searchNavigation ? "search-results" : timelineVisible ? "timeline" : restoredTab || "analyses");
    renderTree();
    if (familyLayout) {
      const tree = $("tree");
      const selected = tree.querySelector("[data-split-analysis].sel") || tree.querySelector("[data-analysis].sel");
      selected?.scrollIntoView({block: "nearest"});
    }
    renderCases();
    // Closed analyses populate a secondary tree section after the active grid can open.
    api(`/api/cases/${identifier}/closed`).then(({ closed }) => {
      if (revision !== caseOpenRevision || state.openCase !== detail || !closed?.length) return;
      detail.closed = closed;
      renderTree();
    }).catch(() => {});
    if (!analysis) {
      renderEmptyCaseGrid();
      const offline = [...new Set(detail.analyses.map(item => item.unavailable_destination).filter(Boolean))];
      say(offline.length ? `Reconnect import storage: ${offline.join(", ")}` : "Case opened", offline.length > 0);
      return true;
    }
    const loaded = await loadRows(true);
    // A hidden timeline is not a prerequisite for painting the new grid.
    // Its source indices still need refreshing after a family split.
    if (loaded && keepTimeline && !timelineVisible && state.openCase === detail
        && revision === caseOpenRevision && !timelineState.loading
        && !$("tab-timeline").classList.contains("active")) loadTimeline(false, false, true);
    return loaded;
  } catch (error) {
    if (revision === caseOpenRevision) say(error.message, true);
  }
}

function closeCase({ discardConfirmed = false } = {}) {
  if (!discardConfirmed && !analystGraphs.confirmLeave()) return false;
  recentGridSchemas.clear();
  rememberReviewPlace();
  caseOpenRevision += 1;
  dismissClientDialog();
  const searchVisible = $("tab-search-results").classList.contains("active");
  state.openCase = null;
  memoryWorkspace.setCase(null);
  recoveryWorkspace.setCase(null);
  if (displayedOperation) closeModals();
  $("retry-modal").classList.remove("show");
  $("analyses-modal").classList.remove("show");
  analysesDialog = null;
  retryState.caseId = null;
  resetCoverage();
  coverageTools = null;
  $("coverage-modal").classList.remove("show");
  $("coverage-plan-modal").classList.remove("show");
  previewState.items = [];
  cancelPreviewReading();
  cancelImportDestinations();
  $("import-modal").classList.remove("show");
  searchResults.setCase(null);
  if (searchVisible) showTab("analyses");
  resetExportTemplate("tracking-template");
  resetExportTemplate("tracking-report-template");
  if ($("analysis-bar").parentElement.classList.contains("split-timeline")) showTab("analyses");
  syncArtifacts();
  resetTimeline();
  resetFindings();
  resetGraph();
  resetWorkspace();
  resetIoc();
  resetImports();
  resetAnalysisQuery();
  state.columns = [];
  state.rows = [];
  state.total = 0;
  $("casecombo-label").textContent = "No case open";
  $("resume-investigation").hidden = true;
  renderTree();
  $("pane-tabs").innerHTML = "";
  showCaseStart();
  renderCases();
  say("Case closed");
  return true;
}

/* ---------- column layout ---------- */

const pendingLayouts = new Map();
const layoutWrites = new Map();

function allHiddenColumns() {
  return new Set([...state.hidden, ...state.caseHidden, ...state.hiddenEmpty]);
}

function resolveCaseHiddenColumns() {
  const names = new Set(state.openCase?.hidden_columns);
  state.caseHidden = new Set();
  if (names.size) state.columns.forEach((name, index) => {
    if (index && names.has(name)) state.caseHidden.add(index);
  });
}

function restoreHiddenColumns(layout) {
  resolveCaseHiddenColumns();
  const hidden = layout.hidden || [];
  const automatic = new Set(layout.hidden_empty || []);
  state.hidden = new Set(hidden.filter(index => !automatic.has(index)));
  const current = (layout.empty_column_revision ?? 0) === (state.openCase?.empty_column_revision ?? 0);
  state.gridHideEmpty = current && (layout.hide_empty ?? (automatic.size > 0));
  state.gridEmptyOverride = current ? layout.hide_empty_override ?? null : null;
  state.branchEmptyModes = state.branchEmptyModes.filter(mode => mode.key === branchVisibilityKey(mode.depth));
  state.hideEmpty = state.branchEmptyModes.at(-1)?.enabled ?? gridHidesEmptyColumns();
  state.shownEmpty = new Set(current ? layout.shown_empty : []);
  state.hiddenEmpty = new Set();
}

function gridHidesEmptyColumns() {
  return state.gridEmptyOverride ?? state.openCase?.hide_empty_columns ?? state.gridHideEmpty;
}

function branchVisibilityKey(depth = state.path.length) {
  return depth && depth <= state.path.length
    ? JSON.stringify([gridSourceKey(), state.groups, state.interval, state.path.slice(0, depth)]) : null;
}

function shownEmptyColumns() {
  return state.branchEmptyModes.at(-1)?.shown ?? state.shownEmpty;
}

function showGridColumn(index) {
  state.hidden.delete(index);
  state.hiddenEmpty.delete(index);
  if (state.hideEmpty) shownEmptyColumns().add(index);
}

function resetHiddenColumns() {
  state.hidden.clear();
  state.hiddenEmpty.clear();
  state.shownEmpty.clear();
  state.branchEmptyModes = [];
  state.gridHideEmpty = false;
  state.gridEmptyOverride = null;
  state.hideEmpty = Boolean(state.openCase?.hide_empty_columns);
  if (state.hideEmpty) {
    // “Show all” restores this grid without changing the case default on other grids.
    state.columns.slice(1).forEach((_, column) => state.shownEmpty.add(column + 1));
  }
  state.emptyScan = null;
}

function currentDisplay() {
  const automatic = state.path.length ? [] : [...state.hiddenEmpty];
  return {
    widths: { ...state.widths }, hidden: [...new Set([...state.hidden, ...automatic])], hidden_empty: automatic,
    empty_column_revision: state.openCase?.empty_column_revision ?? 0,
    hide_empty: state.gridHideEmpty, shown_empty: [...state.shownEmpty], pinned: [...state.pinned],
    ...(state.gridEmptyOverride === null ? {} : {hide_empty_override: state.gridEmptyOverride}),
    pinned_right: [...state.pinnedRight], order: [...state.colOrder],
  };
}

async function loadLayout(signal, fetched) {
  if (!state.openCase) return;
  const { id } = state.openCase;
  const analysis = state.analysis, source = gridSourceKey();
  try {
    const path = `/api/cases/${id}/analyses/${analysis}/display`;
    const stored = pendingLayouts.get(source)?.display
      || fetched || (signal ? await apiAbortable(path, signal) : await api(path));
    if (signal?.aborted || gridSourceKey() !== source) return;
    const payload = familyDisplay(stored);
    state.layoutConfigured = Boolean(stored.configured);
    state.widths = payload.widths || {};
    restoreHiddenColumns(payload);
    state.pinned = new Set(payload.pinned || []);
    state.pinnedRight = new Set(payload.pinned_right || []);
    state.colOrder = Array.isArray(payload.order) ? payload.order : [];
    if (!stored.configured && !state.pinned.size && !state.pinnedRight.size && copyPrefs.pins.length) {
      // Preferences > default pinning: the named columns start frozen on the left of an analysis nobody has laid out.
      state.columns.slice(1).forEach((name, index) => { if (copyPrefs.pins.includes(name)) state.pinned.add(index); });
    }
    // A full empty-column scan can take minutes on a large collection. Apply
    // manual display choices immediately; refine automatic hiding when an exact
    // scan for this filter/group scope is available.
    applyCachedEmptyColumns();
    renderGrid();
    refreshEmptyColumns();
  } catch (error) {
    if (!signal?.aborted && gridSourceKey() === source) {
      renderGrid(false, false);
      say(`Could not read the saved layout: ${error.message}`, true);
    }
  }
}

async function flushLayouts(caseId = null) {
  const pending = [];
  for (const [key, entry] of pendingLayouts) {
    if (caseId !== null && caseId !== entry.caseId) continue;
    pending.push(entry);
    if (!entry.timer) continue;
    clearTimeout(entry.timer);
    queueLayoutWrite(key, entry);
  }
  if (caseId === null) await Promise.all(layoutWrites.values());
  else await layoutWrites.get(caseId);
  return pending.every(entry => !entry.error);
}

function queueLayoutWrite(key, entry) {
  entry.timer = null;
  const previous = layoutWrites.get(entry.caseId) || Promise.resolve();
  const write = previous.then(async () => {
    try { await apiPost(entry.path, entry.display); }
    catch (error) { entry.error = error; say(error.message, true); }
    finally {
      if (pendingLayouts.get(key) === entry) pendingLayouts.delete(key);
      if (layoutWrites.get(entry.caseId) === write) layoutWrites.delete(entry.caseId);
    }
  });
  layoutWrites.set(entry.caseId, write);
}

function saveLayoutSoon() {
  if (!state.openCase) return;
  const path = `/api/cases/${state.openCase.id}/analyses/${state.analysis}/display`;
  const key = gridSourceKey();
  state.layoutConfigured = true;
  const display = { ...currentDisplay(), configured: true, recorded_path: currentAnalysis()?.recorded_path };
  clearTimeout(pendingLayouts.get(key)?.timer);
  const entry = { path, display, caseId: state.openCase.id };
  pendingLayouts.set(key, entry);
  entry.timer = setTimeout(() => queueLayoutWrite(key, entry), 300);
}

/* A layout leaves as a file and comes back the same way: the desktop exports and
   imports its own, and the shape here is the one the display endpoint stores. */
function layoutDocument() {
  return {
    format: "fireblade-layout",
    version: 1,
    analysis: state.openCase ? state.openCase.analyses[state.analysis]?.label || "" : "",
    ...currentDisplay(),
    sort: state.sort,
    descending: state.descending,
    multiSort: state.multiSort,
    sortType: state.sortType,
    groups: state.groups,
  };
}

function exportLayout() {
  if (!state.openCase) { say("Open a case first", true); return; }
  const document_ = layoutDocument();
  const blob = new Blob([JSON.stringify(document_, null, 1)], { type: "application/json" });
  const link = window.document.createElement("a");
  link.href = URL.createObjectURL(blob);
  link.download = `${(document_.analysis || "layout").replace(/[^\w.-]+/g, "-")}.layout.json`;
  link.click();
  URL.revokeObjectURL(link.href);
  say(`Layout exported: ${Object.keys(document_.widths || {}).length} column width(s)`);
}

function validatedLayout(document_, columnCount) {
  if (!document_ || document_.format !== "fireblade-layout" || document_.version !== 1)
    throw new Error("This file is not a supported Kogarasu layout");
  const positions = (field, minimum, maximum) => {
    const indexes = document_[field] ?? [];
    if (!Array.isArray(indexes) || indexes.some(index =>
        !Number.isSafeInteger(index) || index < minimum || index > maximum) ||
        new Set(indexes).size !== indexes.length)
      throw new Error(`Invalid ${field} for this grid`);
    return indexes;
  };
  const widths = document_.widths ?? {};
  if (typeof widths !== "object" || Array.isArray(widths) || !widths ||
      Object.entries(widths).some(([index, width]) => !/^\d+$/.test(index) ||
        Number(index) >= columnCount || !Number.isSafeInteger(width) || width <= 0))
    throw new Error("Invalid column widths for this grid");
  const sort = document_.sort ?? null;
  const sortTypes = ["text", "number", "timestamp"];
  const dataIndex = index => Number.isSafeInteger(index) && index >= 0 && index < columnCount - 1;
  if (sort !== null && !dataIndex(sort)) throw new Error("Invalid sort column for this grid");
  const sortType = document_.sortType ?? "text";
  const multiSort = document_.multiSort ?? [];
  if (!sortTypes.includes(sortType) || !Array.isArray(multiSort) ||
      multiSort.some(item => !item || !dataIndex(item.column) ||
        typeof item.descending !== "boolean" || (item.kind != null && !sortTypes.includes(item.kind))))
    throw new Error("Invalid sort keys for this grid");
  const hidden = positions("hidden", 1, columnCount - 1);
  const hidden_empty = positions("hidden_empty", 1, columnCount - 1);
  const pinned = positions("pinned", 0, columnCount - 2);
  const pinned_right = positions("pinned_right", 0, columnCount - 2);
  if (pinned.some(index => pinned_right.includes(index)) ||
      hidden_empty.some(index => !hidden.includes(index)))
    throw new Error("Conflicting column layout");
  for (const field of ["hide_empty", "hide_empty_override", "descending"]) {
    if (document_[field] !== undefined && typeof document_[field] !== "boolean")
      throw new Error(`Invalid ${field} in layout`);
  }
  return {
    display: { widths, hidden, hidden_empty, hide_empty: document_.hide_empty ?? hidden_empty.length > 0,
      ...(document_.hide_empty_override === undefined ? {} : {hide_empty_override: document_.hide_empty_override}),
      shown_empty: positions("shown_empty", 1, columnCount - 1), pinned, pinned_right,
      order: positions("order", 0, columnCount - 2), configured: true },
    sort, sortType, multiSort, descending: Boolean(document_.descending),
    groups: positions("groups", -3, columnCount - 2).map(index => {
      if (index === -1) throw new Error("Invalid grouping field for this grid");
      return index;
    }),
  };
}

async function importLayout(file) {
  if (!state.openCase || !currentAnalysis()) { say("Open an analysis first", true); return; }
  const source = gridSourceKey(), revision = treeNavigationRevision;
  const path = activeAnalysisPath(), recordedPath = currentAnalysis()?.recorded_path;
  const columns = state.columns.length;
  const current = () => gridSourceKey() === source && treeNavigationRevision === revision;
  try {
    const layout = validatedLayout(JSON.parse(await file.text()), columns);
    if (!current()) return;
    // Keep the current view unchanged until the validated display was actually stored.
    await flushLayouts();
    if (!current()) return;
    layout.display.empty_column_revision = state.openCase.empty_column_revision ?? 0;
    await apiPost(`${path}/display`, { ...layout.display, recorded_path: recordedPath });
    if (!current()) return;
    state.layoutConfigured = true;
    state.path = [];
    state.widths = layout.display.widths;
    restoreHiddenColumns(layout.display);
    state.pinned = new Set(layout.display.pinned);
    state.pinnedRight = new Set(layout.display.pinned_right);
    state.colOrder = layout.display.order;
    state.sort = layout.sort;
    state.descending = layout.descending;
    state.multiSort = layout.multiSort;
    state.sortType = layout.sortType;
    state.groups = layout.groups;
    state.groupBranches.clear();
    state.path = [];
    if (await loadRows(true) && current()) {
      say(`Layout imported: ${Object.keys(state.widths).length} column width(s), `
        + `${allHiddenColumns().size} hidden, ${state.pinned.size + state.pinnedRight.size} pinned`);
    }
  } catch (error) {
    if (current()) say(`Layout not imported: ${error.message}`, true);
  }
}

/* ---------- advanced filter ---------- */

/* The operators of the engine, named as the desktop names them. */
const EXPR_OPERATORS = [
  ["contains", "Contains"], ["not_contains", "Does not contain"], ["eq", "Equals (exact)"],
  ["ne", "Differs (exact)"], ["starts", "Starts with"], ["ends", "Ends with"],
  ["regex", "Regular expression (RE2)"], ["empty", "Empty / NULL"], ["not_empty", "Not empty"],
  ["gt", "Number >"], ["ge", "Number ≥"], ["lt", "Number <"], ["le", "Number ≤"],
  ["after", "Date ≥ (ISO)"], ["before", "Date ≤ (ISO)"], ["date_before", "Date < (ISO)"],
  ["date_after", "Date > (ISO)"], ["date_eq", "Date equals"], ["date_ne", "Date differs"],
  ["text_gt", "Text >"], ["text_ge", "Text ≥"], ["text_lt", "Text <"], ["text_le", "Text ≤"],
  ["one_of", "One of these values"],
  ["expression", "Named expression"],
];
const EXPR_MAX_DEPTH = 3;

// Exact source predicates are supplied by the service. The general-purpose
// editor must preserve them rather than turning their hidden row-id/identity
// expression into a comparison on the first ordinary evidence column.
function isExactSourceCondition(condition) {
  return condition?.column === -1 && ["finding_members", "one_of"].includes(condition.operator);
}

function hasExactSourceCondition(condition) {
  return isExactSourceCondition(condition) || Boolean(condition?.children?.some(hasExactSourceCondition));
}

function exprConditionNode(condition = {}) {
  const row = document.createElement("div");
  const operators = condition.operator && !EXPR_OPERATORS.some(([code]) => code === condition.operator)
    ? [...EXPR_OPERATORS, [condition.operator, condition.operator]]
    : EXPR_OPERATORS;
  row.className = "row expr-row";
  row.dataset.kind = "condition";
  if (isExactSourceCondition(condition)) {
    row.dataset.exactCondition = JSON.stringify(condition);
    row.innerHTML = '<span class="note">Exact finding membership (source-bound). Add other conditions or remove this selection to change its scope.</span>'
      + '<button class="btn" data-expr-remove title="Remove this condition">✕</button>';
  } else row.innerHTML = `<select data-expr-col aria-label="Condition column">${state.columns.slice(1).map((name, index) =>
      `<option value="${index}" ${index === (condition.column ?? 0) ? "selected" : ""}>${escapeHtml(name)}</option>`).join("")}</select>
    <select data-expr-op aria-label="Condition operator">${operators.map(([code, label]) =>
      `<option value="${escapeHtml(code)}" ${code === (condition.operator || "contains") ? "selected" : ""}>${escapeHtml(label)}</option>`).join("")}</select>
    <input data-expr-value value="${escapeHtml(condition.value ?? "")}" placeholder="value">
    <button class="btn" data-expr-remove title="Remove this condition">✕</button>`;
  row.querySelector("[data-expr-remove]").addEventListener("click", () => {
    const box = row.closest(".expr-children");
    row.remove();
    if (box && !box.querySelector(":scope > *")) box.appendChild(exprConditionNode());
  });
  return row;
}

function exprGroupNode(group = { logic: "and", children: [] }, depth = 0) {
  const box = document.createElement("div");
  box.className = "expr-group";
  box.dataset.kind = "group";
  box.dataset.depth = String(depth);
  const label = depth === 0 ? "Match" : "Match this group";
  const head = document.createElement("div");
  head.className = "expr-head";
  head.innerHTML = `<label>${label}</label>
    <select data-expr-logic aria-label="${depth === 0 ? "Filter" : "Group"} logic">
      <option value="and">all of them (AND)</option>
      <option value="or">any of them (OR)</option>
      <option value="not">none of them (NOT)</option>
    </select>
    ${depth === 0 ? "" : '<button class="btn" data-expr-group-remove title="Remove this group">✕</button>'}`;
  head.querySelector("[data-expr-logic]").value = group.logic || "and";
  const children = document.createElement("div");
  children.className = "expr-children";
  box.append(head, children);
  if (depth > 0) {
    head.querySelector("[data-expr-group-remove]").addEventListener("click", () => {
      const parent = box.parentElement && box.parentElement.closest(".expr-group");
      box.remove();
      if (parent && !parent.querySelector(".expr-children > *")) {
        parent.querySelector(".expr-children").appendChild(exprConditionNode());
      }
    });
  }
  for (const child of group.children || []) {
    children.appendChild(child && child.children ? exprGroupNode(child, depth + 1) : exprConditionNode(child || {}));
  }
  if (!children.children.length) children.appendChild(exprConditionNode());
  const actions = document.createElement("div");
  actions.className = "row expr-actions";
  actions.innerHTML = `<button class="btn" data-expr-add>Add a condition</button>
    <button class="btn" data-expr-group-add ${depth >= EXPR_MAX_DEPTH ? "disabled" : ""}>Add a group</button>`;
  actions.querySelector("[data-expr-add]").addEventListener("click", () => {
    children.appendChild(exprConditionNode());
  });
  actions.querySelector("[data-expr-group-add]").addEventListener("click", () => {
    const nested = exprGroupNode({ logic: "or", children: [] }, depth + 1);
    children.appendChild(nested);
  });
  box.appendChild(actions);
  return box;
}

function readExpressionGroup(node) {
  const logic = node.querySelector(":scope > .expr-head [data-expr-logic]").value;
  const children = [];
  for (const child of node.querySelectorAll(":scope > .expr-children > *")) {
    if (child.dataset.kind === "group") {
      const nested = readExpressionGroup(child);
      if (nested.children.length) children.push(nested);
      continue;
    }
    if (child.dataset.exactCondition) {
      children.push(JSON.parse(child.dataset.exactCondition));
      continue;
    }
    const operator = child.querySelector("[data-expr-op]").value;
    const value = child.querySelector("[data-expr-value]").value;
    if (operator !== "empty" && operator !== "not_empty" && value === "") continue;
    children.push({ column: Number(child.querySelector("[data-expr-col]").value), operator, value });
  }
  return { logic, children };
}

/* "Text expression…": Contains([Column], 'text') And [ID] >= 10, parsed by the desktop's own parser. */
async function openTextExpression() {
  if (!state.columns.length) { say("Open an analysis first", true); return; }
  const grid = capturedGrid();
  const text = await ask({
    title: "Filter expression",
    label: "Expression",
    note: "Syntax: Contains([Column], 'text') And [ID] >= 10. Functions: Contains, Iif, InRange, DateTimeFromParts, AddTimeSpan, GetYear…" });
  if (text === null || !text.trim() || !grid.current()) return;
  try {
    const payload = await apiPost(`${grid.path}/filter-text`, {text});
    if (!grid.current()) return;
    state.filters = [];
    state.expression = payload.expression;
    if (await filterHistory.advanced() && grid.current()) say(`Text expression applied: ${state.total} row(s)`);
  } catch (error) {
    say(error.message, true);
  }
}

function openExpressionDialog(preset = state.expression) {
  if (!state.columns.length) { say("Open an analysis first", true); return; }
  let group = { logic: "and", children: [] };
  if (preset && Array.isArray(preset.children) && preset.children.length) {
    group = preset;
  }
  const root = $("expr-root");
  root.innerHTML = "";
  root.appendChild(exprGroupNode(group, 0));
  $("expression-modal").classList.add("show");
}

function applyExpression() {
  const root = $("expr-root").firstElementChild;
  if (!root) return;
  const expression = readExpressionGroup(root);
  state.expression = expression.children.length ? expression : null;
  closeModals();
  filterHistory.advanced();
  const count = state.expression ? countConditions(state.expression) : 0;
  say(state.expression
    ? `Advanced filter: ${count} condition(s), ${state.expression.logic.toUpperCase()} at the top`
    : "Advanced filter cleared");
}

/* ---------- the window's own commands, the ones a menu carries ---------- */

/* A row height is a reading comfort, not case data: it lives in the browser. */
function toggleDetails() {
  changeDock("details", copyPrefs.detailsVisible ? "hidden" : copyPrefs.details);
}

/* The desktop's RowHeightDialog: two behaviours and three heights, each one kept as
   a browser preference and never written into the case. */
function openRowHeight() {
  const prefs = rowHeightPrefs();
  $("rowheight-wrap").checked = Boolean(prefs.wrap);
  $("rowheight-fit").checked = Boolean(prefs.fit);
  $("rowheight-rows").value = prefs.rows;
  $("rowheight-groups").value = prefs.groups;
  $("rowheight-headers").value = prefs.headers;
  $("rowheight-modal").classList.add("show");
}

function rowHeightPrefs() {
  let stored = {};
  try { stored = JSON.parse(browserPreferences.getItem("fireblade.rowHeightBox") || "{}"); } catch (_) { stored = {}; }
  return { rows: stored.rows || 20, groups: stored.groups || 22, headers: stored.headers || 22,
           wrap: Boolean(stored.wrap), fit: Boolean(stored.fit) };
}

function applyRowHeightPrefs() {
  const clamp = (value, low, high, fallback) =>
    Math.max(low, Math.min(high, Number(value) || fallback));
  const prefs = {
    rows: clamp($("rowheight-rows").value, 14, 120, 20),
    groups: clamp($("rowheight-groups").value, 14, 120, 22),
    headers: clamp($("rowheight-headers").value, 14, 120, 22),
    wrap: $("rowheight-wrap").checked,
    fit: $("rowheight-fit").checked,
  };
  browserPreferences.setItem("fireblade.rowHeightBox", JSON.stringify(prefs));
  document.documentElement.style.setProperty("--row-height", `${prefs.rows}px`);
  document.documentElement.style.setProperty("--group-height", `${prefs.groups}px`);
  document.documentElement.style.setProperty("--head-height", `${prefs.headers}px`);
  document.documentElement.style.setProperty("--wrap", prefs.wrap || prefs.fit ? "normal" : "nowrap");
  document.documentElement.classList.toggle("rowclip", prefs.wrap && !prefs.fit);
  renderGrid();
  closeModals();
  say(`Row height: ${prefs.rows} px${prefs.wrap || prefs.fit ? " — text wrapped" : ""}`);
}

function applyStoredRowHeight() {
  const prefs = rowHeightPrefs();
  document.documentElement.style.setProperty("--row-height", `${prefs.rows}px`);
  document.documentElement.style.setProperty("--group-height", `${prefs.groups}px`);
  document.documentElement.style.setProperty("--head-height", `${prefs.headers}px`);
  document.documentElement.style.setProperty("--wrap", prefs.wrap || prefs.fit ? "normal" : "nowrap");
  document.documentElement.classList.toggle("rowclip", prefs.wrap && !prefs.fit);
}

/* Query indexes only have meaning for the analysis that supplied the columns. */
let paintedGrid = null;
let gridTransitionSource = null;

function endGridTransition(source = null) {
  if (source !== null && gridTransitionSource !== source) return;
  gridTransitionSource = null;
  $("grid-loading").hidden = true;
  $("gridbody").inert = false;
  $("gridbody").removeAttribute("aria-busy");
}

function beginGridTransition(source) {
  const label = currentAnalysis()?.label || "analysis";
  const previous = paintedGrid?.caseId === state.openCase?.id && $("head").children.length;
  // Do not show records belonging to another case. Within a case, retain the last
  // complete paint behind a labelled, inert preview rather than flashing an empty table.
  if (!previous) clearGrid("Opening analysis…");
  gridTransitionSource = source;
  $("gridbody").inert = true;
  $("gridbody").setAttribute("aria-busy", "true");
  $("grid-loading").textContent = `Opening ${label}…` + (previous
    ? ` · Previous view: ${paintedGrid.label} (read-only preview)` : "");
  $("grid-loading").hidden = false;
  $("grid-tools").disabled = true;
  $("grid-go-to").disabled = true;
  $("pane-tabs").innerHTML = `<div class="ptab active" title="${escapeHtml(label)}">${escapeHtml(label)} · Opening…</div>`;
}

function resetAnalysisQuery() {
  gridTimeline.invalidate();
  groupHeaderPage = 0;
  treeNavigationRevision++;
  rowsRequest?.abort();
  gridRulesRequest?.abort();
  cancelEmptyColumnScan();
  gridProjectionPending = false;
  if (state.columnContext !== gridSourceKey()) {
    if (state.openCase && currentAnalysis()) beginGridTransition(gridSourceKey());
    else clearGrid("No analysis open.");
    state.rows = [];
    state.columns = [];
    state.payload = null;
    state.layoutConfigured = false;
    state.widths = {};
    state.hidden = new Set(); state.caseHidden = new Set(); state.hiddenEmpty = new Set(); state.shownEmpty = new Set();
    state.pinned = new Set(); state.pinnedRight = new Set(); state.colOrder = [];
    state.gridHideEmpty = false; state.gridEmptyOverride = null; state.hideEmpty = Boolean(state.openCase?.hide_empty_columns);
    state.bookmarks.clear();
    state.bookmarkCount = 0;
    state.total = 0;
    rulesCache = [];
    globalRules = null;
  }
  clearTimeout(filterTimer);
  showDetails(null);
  contextRow = contextCell = null;
  state.columnContext = null;
  state.emptyScan = null;
  state.branchEmptyModes = [];
  resetGridReview();
  $("gridbody").scrollLeft = 0;
  state.filters = []; state.search = ""; state.expression = null; state.bookmarksOnly = false;
  state.sort = null; state.descending = false; state.multiSort = []; state.groups = []; state.path = [];
  state.groupBranches.clear();
  state.expandAll = false;
  state.interval = ""; state.summaries = []; state.totalSummaries = []; state.order = ""; state.filterOps = {};
  state.sortType = "text"; state.footerMode = "hidden"; state.showTotal = true;
  state.offset = 0; state.selected = null;
  state.selection.clear(); state.anchor = null;
  $("search").value = "";
  $("bookmarks-only").classList.remove("active");
  renderGroupBar();
}

/* "Reset the view": the desktop's reset: no filter, no sort, no group, nothing hidden or pinned. */
function resetView() {
  if (!state.columns.length) { say("Open an analysis first", true); return; }
  const searchTerm = searchResults.gridTerm();
  resetAnalysisQuery();
  state.search = $("search").value = searchTerm;
  resetHiddenColumns();
  state.pinned = new Set(); state.pinnedRight = new Set(); state.widths = {}; state.colOrder = [];
  saveLayoutSoon();
  loadRows(true);
  say("View reset");
}

function resetWidths() {
  state.widths = {};
  saveLayoutSoon();
  renderGrid();
  say("Column widths reset to their defaults");
}

async function openAddFilter() {
  if (!state.columns.length) { say("Open an analysis first", true); return; }
  const names = state.columns.map((name, index) => `${index - 1}=${name}`).join(", ");
  const answer = await ask({ title: "Add a filter", label: "Column, by name or by index",
                             note: names, placeholder: "Score" });
  if (!answer) return;
  const text = answer.trim();
  let column = state.columns.findIndex((name) => name.toLowerCase() === text.toLowerCase()) - 1;
  if (column < -1 && /^\d+$/.test(text)) column = Number(text);
  if (column < 0 || column >= state.columns.length - 1) {
    say(`No column is named ${text}`, true);
    return;
  }
  const value = await ask({ title: "Add a filter",
                            label: `Value to find in ${state.columns[column + 1]}` });
  if (value === null) return;
  state.filters = state.filters.filter((item) => item.column !== column);
  if (value.trim()) state.filters.push({ column, operator: "contains", value: value.trim() });
  state.offset = 0;
  filterHistory.column(column);
  say(`Filter added on ${state.columns[column + 1]}`);
}

/* Everything that narrows the grid, as the desktop's own command clears it: the search, the column
   filters, the advanced filter (the date windows live there) and the bookmarks-only switch. */
function clearEveryFilter() {
  state.filters = [];
  state.search = searchResults.gridTerm();
  state.expression = null;
  state.bookmarksOnly = false;
  state.offset = 0;
  $("search").value = state.search;
  $("bookmarks-only").classList.remove("active");
  $("expr-root").innerHTML = "";
  $("expr-root").appendChild(exprGroupNode({ logic: "and", children: [] }, 0));
  loadRows(true);
  say("Filters cleared");
}

/* ---- the IOC hunt leaves as two files, as the desktop offers ---- */

const RAW_CSV_NOTICE = "Raw CSV preserves source text. In spreadsheet software, import all columns as text and do not evaluate formulas. For grid review, Excel export writes text cells.";

function downloadCsv(name, lines) {
  const csv = lines.map((line) => line.map((cell) =>
    '"' + String(cell === null || cell === undefined ? "" : cell).replace(/"/g, '""') + '"').join(",")).join("\n");
  const blob = new Blob([csv], { type: "text/csv" });
  const link = document.createElement("a");
  link.href = URL.createObjectURL(blob);
  link.download = name;
  link.click();
  URL.revokeObjectURL(link.href);
  commandResult(RAW_CSV_NOTICE);
}

function exportIocMatches() { exportHunt(false); }
function exportIocSummary() { exportHunt(true); }

/* ---- the imports table's own commands, one file at a time ---- */

function selectedCollectedFile() {
  if (!importState.selected) return null;
  for (const collection of importState.collections) {
    if (importState.collection && collection.name !== importState.collection) continue;
    for (const file of collection.files || []) {
      if (file.path === importState.selected) return { file, collection };
    }
  }
  return null;
}

let encodingCandidates = [], encodingCase = null;

function encodingReader(path) {
  if (/\.(?:csv|tsv)$/i.test(path)) return "csv";
  if (/\.html?$/i.test(path)) return "html";
  return "text";
}

function treeEncodingCandidates(node) {
  if (!node || !state.openCase) return [];
  const index = Number(node.dataset.treeMatchIndex ?? node.dataset.analysis);
  const item = state.openCase.analyses.find(analysis => analysis.index === index);
  if (!item?.collection?.key) return [];
  const files = node.dataset.treeMatch
    ? [{ path: node.dataset.treeMatch, label: node.dataset.treeMatch }]
    : item.tree_source_files || [{ path: item.source_info?.path || item.source, label: item.label }];
  return files.filter(file => file.path && !/\.(?:evtx?|dat|dll|exe|sqlite|db|zip|gz|e01|pdf|xls[xm]?|lnk|pf)$/i.test(file.path))
    .map(file => ({ path: file.path, label: file.label || file.path, collection: item.collection.key }));
}

function treeDeleteCandidate(node) {
  if (!node || !state.openCase) return null;
  const rawIndex = node.dataset.treeMatchIndex ?? node.dataset.sourceIndex ?? node.dataset.analysis;
  if (rawIndex === undefined) return null;
  const item = analysisAt(Number(rawIndex));
  if (!item?.collection?.key || item.unavailable_destination || item.source_deleted) return null;
  let files = item.tree_source_files || [{path: item.source_info?.path || item.source, label: item.label}];
  if (node.dataset.treeMatch) files = files.filter(file => file.path === node.dataset.treeMatch);
  else if (node.dataset.sourceFile !== undefined) {
    const value = sourceTree.get(treeSourceKey(item))?.values[Number(node.dataset.sourceFile)]?.[0];
    files = files.filter(file => file.path === value || file.label === value);
  }
  files = files.filter(file => file.path && !file.deleted);
  if (files.length !== 1) return null;
  return {collection: item.collection.key, path: files[0].path, label: files[0].label || item.label};
}

async function deleteTreeFile(candidate, caseId) {
  if (!candidate || state.openCase?.id !== caseId) return;
  const outcome = await removeCollectedFile(candidate.collection, candidate.path, caseId, true);
  if (!outcome || state.openCase?.id !== caseId) return;
  if (!outcome.error) {
    const active = currentAnalysis()?.recorded_path;
    sourceTree.clear();
    await openCase(caseId, active);
  }
  if (state.openCase?.id === caseId) say(outcome.text, Boolean(outcome.error || outcome.warning));
}

function openEncodingChooser(candidates) {
  if (!state.openCase || !candidates.length) {
    say("Select an original collected text file first", true);
    return;
  }
  encodingCase = state.openCase.id;
  encodingCandidates = candidates;
  $("encoding-file").replaceChildren(...candidates.map((item, index) =>
    new Option(item.label || item.path, index)));
  $("encoding-reader").value = encodingReader(candidates[0].path);
  $("encoding-status").textContent = "";
  $("encoding-apply").disabled = false;
  $("encoding-modal").classList.add("show");
}

async function applyFileEncoding() {
  const item = encodingCandidates[Number($("encoding-file").value)], caseId = encodingCase;
  if (!item || state.openCase?.id !== caseId) return;
  const codec = $("encoding-codec").value, reader = $("encoding-reader").value;
  const control = $("encoding-apply");
  control.disabled = true;
  $("encoding-status").textContent = `Reading with ${codec}…`;
  try {
    const result = await apiPost(
      `/api/cases/${caseId}/collections/${encodeURIComponent(item.collection)}/retry`,
      { path: item.path, reader, encoding: codec });
    if (state.openCase?.id !== caseId || encodingCase !== caseId) return;
    if (!result.analyses_added) throw new Error(result.error || "The selected decoding produced no new grid.");
    closeModals();
    await openCase(caseId, result.first_analysis);
    say(`Opened a separate ${codec} grid; original evidence and annotations are unchanged.`);
  } catch (error) {
    if (state.openCase?.id === caseId && encodingCase === caseId)
      $("encoding-status").textContent = error.message;
  } finally { control.disabled = false; }
}

async function viewCollectedFile() {
  const chosen = selectedCollectedFile();
  if (!chosen) { say("Select a file first", true); return; }
  const caseId = state.openCase.id;
  const isCurrent = () => state.openCase?.id === caseId && importState.selected === chosen.file.path
    && importState.collection === chosen.collection.name;
  try {
    const payload = await apiPost(`/api/cases/${caseId}/preview`,
      { source: chosen.file.path, ...(chosen.file.sheet ? { sheet: chosen.file.sheet } : {}) });
    if (!isCurrent()) return;
    const note = payload.kind === "table" ? payload.note : chosen.file.output_count > 0
      ? "Open the parsed analysis to view records from this file."
      : "A content preview is unavailable for this file.";
    const table = payload.columns?.length
      ? `<table class="preview-table preview-sample"><thead><tr>${payload.columns.map((column) =>
        `<th>${escapeHtml(column.name)}</th>`).join("")}</tr></thead><tbody>${(payload.rows || []).map((row) =>
        `<tr>${row.map((cell) => `<td>${escapeHtml(cell === null ? "" : String(cell))}</td>`).join("")}</tr>`).join("")}
      </tbody></table>` : "";
    $("collected-preview-body").innerHTML = `<div class="preview-card"><div class="preview-head">
        <b>${escapeHtml(payload.name)}</b><span class="preview-neutral">${escapeHtml(payload.kind)}</span></div>
      <div class="note">${escapeHtml(note || "")}</div>${table}</div>`;
    $("collected-preview-modal").classList.add("show");
  } catch (error) {
    if (isCurrent()) say(error.message, true);
  }
}

async function copyUnprocessedFiles() {
  const paths = [];
  for (const collection of importState.collections) {
    for (const file of collection.files || []) {
      if (["unread", "partial"].includes(importReadState(file))) paths.push(file.path);
    }
  }
  if (!paths.length) { say("Every collected file was read", true); return; }
  try {
    await navigator.clipboard.writeText(paths.join("\n"));
    say(`${paths.length} unprocessed path(s) copied`);
  } catch (error) {
    say(error.message, true);
  }
}

function exportCollectedList() {
  const lines = [["collection", "status", "path", "readers", "reason", "sha256", "parked"]];
  for (const [collection, file] of importState.matches) {
    lines.push([collection.name, file.status, file.path, (file.tools || []).join(" "),
                file.reason || "", file.sha256 || "", file.ignored ? "yes" : ""]);
  }
  downloadCsv("imports.csv", lines);
  say(`${lines.length - 1} file(s) exported`);
}

async function parkCollectedFile() {
  const caseId = state.openCase?.id;
  const chosen = selectedCollectedFile();
  if (!chosen) { say("Select a file first", true); return; }
  await setFileAside(chosen.collection.name || chosen.file.collection,
                     chosen.file.path, !chosen.file.ignored, caseId);
  if (state.openCase?.id === caseId) await loadImports();
}

async function deleteCollectedFile() {
  const caseId = state.openCase?.id;
  const chosen = selectedCollectedFile();
  if (!chosen) { say("Select a file first", true); return; }
  const outcome = await removeCollectedFile(chosen.collection.name || chosen.file.collection, chosen.file.path, caseId);
  if (state.openCase?.id !== caseId) return;
  importState.selected = null;
  await loadImports();
  // said after the table is read again: loading the report writes its own summary to the status
  if (outcome) say(outcome.text, Boolean(outcome.error));
}

/* The bookmarks and their notes, as a CSV the analyst can keep outside the case. */
async function exportAnnotations() {
  if (!state.openCase) { say("Open a case first", true); return; }
  // The desktop's own export: the bookmarked rows of the filtered view, with their notes in columns.
  if (await exportRows({ annotations: true })) say("Bookmarks and their notes exported");
}

/* The desktop's export: the view as the grid shows it (filters, sorts and their types, groups),
   the visible columns only, the rows or the counts per group. */
function exportRows(options) {
  if (!state.openCase) { say("No case open", true); return; }
  const params = query();
  params.delete("offset"); params.delete("limit"); params.delete("path");
  if (options.annotations) {
    params.delete("group");
  } else {
    const shown = visibleColumns().map((item) => item.index - 1).filter((index) => index >= 0);
    if (!shown.length) { say("Choose at least one visible column to export", true); return; }
    if (shown.length !== state.columns.length - 1 || shown.some((column, index) => column !== index)) {
      for (const index of shown) params.append("column", String(index));
    }
  }
  if (options.grouped) {
    if (!state.groups.length) { say("Group the analysis first: the counts are per group", true); return; }
    params.set("grouped", "true");
  }
  if (options.annotations) params.set("annotations", "true");
  if (options.format) params.set("format", options.format);
  const path = `${activeAnalysisPath()}/export`;
  if (currentAnalysis()?.recorded_path) params.set("recorded_path", currentAnalysis().recorded_path);
  if (params.toString().length <= 6000) return downloadFrom(`${path}?${params.toString()}`);
  const body = {};
  const repeated = new Set(["column", "filter", "group", "sortkey", "summary", "total"]);
  for (const [key, value] of params) {
    if (repeated.has(key)) { (body[key] ||= []).push(value); }
    else body[key] = value;
  }
  return downloadFrom(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
}

/* A file the server writes: fetched, so a refusal is said in the status line instead of replacing the page. */
async function downloadFrom(path, options, validate) {
  try {
    const response = await hostFetch(path, options);
    if (!response.ok) {
      const body = await response.json().catch(() => ({}));
      throw responseError(response, body);
    }
    const blob = await response.blob();
    if (validate) await validate(response, blob);
    const disposition = response.headers.get("content-disposition") || "";
    const named = /filename\*?=(?:UTF-8'')?"?([^";]+)"?/i.exec(disposition);
    const link = document.createElement("a");
    link.href = URL.createObjectURL(blob);
    link.download = named ? decodeURIComponent(named[1]) : "fireblade-export";
    link.click();
    URL.revokeObjectURL(link.href);
    if (/\.csv$/i.test(link.download) || (response.headers.get("content-type") || "").includes("text/csv"))
      commandResult(RAW_CSV_NOTICE);
    return true;
  } catch (error) {
    say(error.message, true);
    return false;
  }
}

/* A portable case comes in as a file the browser sends: the server verifies every
   byte before it becomes a case, so a truncated archive never half-opens. */
async function uploadPortableCase(event) {
  const file = event.target.files && event.target.files[0];
  event.target.value = "";
  if (!file) return;
  const body = new FormData();
  body.append("file", file);
  say(`Importing ${file.name}…`);
  try {
    const response = await fetch(url("/api/cases/import-package"), { method: "POST", body });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(payload.detail || response.statusText);
    await loadCases();
    say(`Portable case imported: ${payload.name} (${payload.analyses} analysis(es))`);
  } catch (error) {
    say(error.message, true);
  }
}

/* The session file is the desktop's own: the same tabs, the same views, read by the
   same core module on either side. */
async function saveSession() {
  if (!state.openCase) { say("Open a case first", true); return; }
  try {
    // Search/timeline overviews are temporary grids, outside the saved session.
    const current = resultGrid.originSession() || (currentAnalysis()?.result_grid ? {} : {
      analysis: state.analysis, view: currentViewFields(), display: currentDisplay(),
    });
    const saved = await apiPost(`/api/cases/${state.openCase.id}/session`, current);
    const bytes = Uint8Array.from(atob(saved.content), (char) => char.charCodeAt(0));
    const link = document.createElement("a");
    link.href = URL.createObjectURL(new Blob([bytes], { type: "application/octet-stream" }));
    link.download = saved.name;
    link.click();
    URL.revokeObjectURL(link.href);
    say(`Session saved: ${saved.documents} analysis(es), ${saved.bytes} bytes`);
  } catch (error) { say(`The session was not saved: ${error.message}`, true); }
}

function openSessionFile() {
  if (!state.openCase) { say("Open a case first", true); return; }
  $("session-file").value = "";
  $("session-file").click();
}

async function readSessionFile(file) {
  const caseId = state.openCase?.id;
  const revision = caseOpenRevision;
  if (!caseId) return;
  try {
    if (file.size > 64 * 1024 * 1024) throw new Error("The session file exceeds 64 MiB.");
    const bytes = new Uint8Array(await file.arrayBuffer());
    const chunks = [];
    for (let i = 0; i < bytes.length; i += 32768) {
      chunks.push(String.fromCharCode(...bytes.subarray(i, i + 32768)));
    }
    await flushLayouts();
    if (caseOpenRevision !== revision) return;
    const result = await apiPost(`/api/cases/${caseId}/session/open`, { content: btoa(chunks.join("")) });
    if (caseOpenRevision !== revision || !(await openCase(caseId, result.active))) return;
    const missing = result.missing.length ? ` — ${result.missing.length} missing from this case` : "";
    say(`Session opened: ${result.added} analysis(es)${missing}`);
  } catch (error) {
    if (state.openCase?.id === caseId) say(`The session was not opened: ${error.message}`, true);
  }
}

async function exportPortable(caseId = state.openCase?.id) {
  if (!caseId) { say("Open a case first", true); return; }
  try {
    const payload = await runTask("package", { include_sources: true }, "Portable case", caseId);
    if (!payload) return;
    const refreshed = (payload.repaired || []).length
      ? ` — ${payload.repaired.length} analysis fingerprint(s) refreshed from their file`
      : "";
    say(`Portable case: ${payload.name} — ${(payload.bytes / 1048576).toFixed(1)} MB${refreshed}`);
    window.location.href = url(payload.url);
  } catch (error) {
    say(error.message, true);
  }
}

const PLAIN_BOOKMARK = "bookmarked";

function bookmarkNoteText(note) {
  return note === PLAIN_BOOKMARK ? "" : note || "";
}

async function noteSelection(mode) {
  const ids = selectedIds();
  if (!ids.length) { say("Select a row first", true); return; }
  const limited = ids.slice(0, 200);
  const path = activeAnalysisPath();
  const recordedPath = currentAnalysis()?.recorded_path;
  const bookmarks = state.bookmarks;
  const text = await ask({
    title: mode === "replace" ? "Replace bookmark notes" : "Add to bookmark notes",
    label: mode === "replace" ? "Replacement note" : "Bookmark note",
    note: `This applies to ${limited.length} selected row(s). It also bookmarks any of those rows that are unbookmarked.` });
  if (text === null || !text.trim()) return;
  const edits = limited.map(id => {
    const before = bookmarkNoteText(bookmarks.get(String(id)));
    return [id, mode === "append" && before ? `${before}\n${text.trim()}` : text.trim()];
  });
  await saveBookmarkEdits(path, edits, "saved with a bookmark note", undefined, recordedPath);
}

/* Next and previous analysis, the way the desktop walks its tabs. */
function stepAnalysis(direction) {
  const analyses = (state.openCase && state.openCase.analyses) || [];
  if (analyses.length < 2) { say("This case holds a single analysis", true); return; }
  const here = analyses.findIndex((item) => item.index === state.analysis);
  const next = analyses[(here + direction + analyses.length) % analyses.length];
  selectReviewAnalysis(next.index);
  say(`Analysis: ${next.label}`);
}

function collapseEveryGroup() {
  if (!state.groups.length) { say("This analysis is not grouped", true); return; }
  state.groupBranches.clear();
  state.expandAll = false;
  state.path = [];
  loadRows(true);
}

async function expandEveryGroup() {
  if (!state.groups.length) { say("This analysis is not grouped", true); return; }
  state.groupBranches.clear();
  state.expandAll = true;
  state.path = [];
  if (await loadRows(true)) say("All group levels expanded in a paginated view");
}

/* Every analysis is a file the case holds: its source, its hash, its rows. */
function renderMergedSources(box, entry, sources) {
  const total = sources.reduce((sum, item) => sum + item.rows, 0);
  $("integrity-note").textContent = `${entry.label} · ${sources.length} source grids · ${total.toLocaleString()} rows`;
  box.innerHTML = '<input class="search" type="search" aria-label="Find a source" placeholder="Find a file, reader or fingerprint">'
    + '<div class="merged-source-list"></div><button class="btn" type="button" hidden>Show more sources</button>';
  const search = box.firstElementChild, list = search.nextElementSibling, more = box.lastElementChild;
  let limit = 100;
  function draw() {
    const term = search.value.toLowerCase().trim();
    const matches = sources.filter(item => [item.path, item.output, item.reader, item.sha256]
      .some(value => value.toLowerCase().includes(term)));
    list.innerHTML = matches.slice(0, limit).map(item => {
      const name = item.path.replaceAll("\\", "/").split("/").pop() || "Unrecorded source";
      const range = item.rows ? `Rows ${item.first_row}–${item.first_row + item.rows - 1}` : "Empty grid";
      return `<article><div><strong>${escapeHtml(name)}</strong><small>${escapeHtml(item.reader)} · ${range}</small></div>
        ${item.rows ? `<button class="btn" type="button" data-source-row="${item.first_row}">Open first row</button>` : ""}
        <details><summary>Path and fingerprint</summary><dl>
        <dt>Evidence</dt><dd>${escapeHtml(item.path || "Not recorded")}</dd>
        <dt>Parser output</dt><dd>${escapeHtml(item.output || "Not recorded")}</dd>
        <dt>SHA-256</dt><dd>${escapeHtml(item.sha256 || "Not recorded")}</dd></dl></details></article>`;
    }).join("") || '<div class="empty">No sources match.</div>';
    more.hidden = limit >= matches.length;
  }
  search.oninput = () => { limit = 100; draw(); };
  more.onclick = () => { limit += 100; draw(); };
  list.onclick = event => {
    const button = event.target.closest("[data-source-row]");
    if (!button) return;
    closeModals();
    openSourceRow(entry.index, Number(button.dataset.sourceRow), false, [], null, null, null, entry.recorded_path);
  };
  draw();
}

async function openIntegrity() {
  if (!state.openCase || state.analysis === null) { say("Open an analysis first", true); return; }
  const entry = state.openCase.analyses.find((item) => item.index === state.analysis);
  const box = $("integrity-body");
  const merged = Boolean(entry?.source_info?.row_sources || entry?.source_info?.storage_format
    || /\/results\/organisation-/.test((entry?.source || "").replaceAll("\\", "/")));
  $("integrity-title").textContent = merged ? "Merged source files" : "Provenance and SHA-256";
  $("integrity-note").textContent = "Source details recorded during import.";
  box.innerHTML = '<div class="emptygrid">Reading the collection reports…</div>';
  $("integrity-modal").classList.add("show");
  try {
    if (merged) {
      const payload = await api(`/api/cases/${state.openCase.id}/analyses/${entry.index}/merged-sources`);
      if (currentAnalysis() === entry) renderMergedSources(box, entry, payload.sources);
      return;
    }
    const payload = await api(`/api/cases/${state.openCase.id}/collection-files`);
    const source = String((entry && entry.source) || "");
    const match = (payload.files || []).find((item) => item.path === source)
      || (payload.files || []).find((item) => source.endsWith("/" + item.name));
    const { parser, working_path: working } = entry?.source_info || {};
    const lines = [
      ["Analysis", entry ? entry.label : ""],
      ["Source", source || "(nothing recorded)"],
      ["Reader", parser || ""],
      ...(parser === "RECmd" ? [["Registry batch", "Kroll_Batch.reb — reads keys and values from the selected registry hive."]] : []),
      ...(working ? [["Parser output", working]] : []),
      ["SHA-256", match ? match.sha256 || "(not recorded)" : "(this source is not in a collection report)"],
      ["Status", match ? match.status : "unknown"],
      ["Reason", match ? match.reason || "" : ""],
      ["Rows read", entry ? String((entry.source_info && entry.source_info.rows) ?? entry.rows ?? "") : ""],
      ["Bytes", entry && entry.source_info && entry.source_info.size
        ? String(entry.source_info.size) : ""],
      ["Analysis file", entry ? entry.path : ""],
    ];
    box.innerHTML = `<table class="integrity-table">${lines.map(([name, value]) =>
      `<tr><th>${escapeHtml(name)}</th><td>${escapeHtml(value)}</td></tr>`).join("")}</table>`;
  } catch (error) {
    box.innerHTML = `<div class="emptygrid">${escapeHtml(error.message)}</div>`;
  }
}

function showHelp(name) {
  const pages = {
    coverage: ["Collection coverage and diagnostics", [
      "Analysis > Collection coverage reopens every analysis and checks what can be attested:",
      "hashes, empty columns, dates without a timezone, rows declared against rows read.",
      "Imports > Import report lists every collected file with its status and its reason,",
      "and lets a file be read again, set aside, or removed after its hash is verified.",
    ]],
    ioc: ["IOC hunting", [
      "The IOC tab scans one analysis or the whole case for indicators, domains and hashes.",
      "Sub-domains are followed, the grid's filters are respected, and the format of the",
      "list can be declared instead of guessed.",
    ]],
    timeline: ["Timeline, backups and reports", [
      "The timeline draws every dated row of the case, by source, and exports a verified CSV",
      "with its receipt. Drag on the chart to select a duration, shift-drag to pan.",
      "History and recovery keeps a state of the case each time it changes and restores it.",
      "Reports writes the technical report and the client report, as HTML or PDF.",
    ]],
    autosave: ["Case autosave", [
      "There is no autosave toggle here, because there is nothing to toggle: every change",
      "to a case — an import, a bookmark, a rule, a note, a tab closed — is written at once,",
      "and History and recovery keeps the state it replaced.",
    ]],
    legend: ["Supertimeline legend", [
      "These rules apply with recognised timeline profiles. A colour alone does not prove",
      "the nature of an event: it says which family the row belongs to.",
      "Execution / registry — processes launched, services installed, keys written.",
      "File / folder opening — files read, written, renamed or deleted.",
      "Suppression — logs cleared, services stopped, accounts disabled.",
      "Navigation Web — browsing, downloads, user agents.",
      "Event logs — the records the machine wrote itself, by channel and event id.",
      "Each colour in the chart is one source: the analysis the rows come from. The legend",
      "above the chart names them and their counts, and a click on a chip hides that source.",
    ]],
    workspace: ["Workspace", [
      "The window holds one case at a time. The Artifacts panel lists its analyses.",
      "The workspace tabs are Cases, Imports, Analyses, Timeline & correlations,",
      "IOC hunting, Hayabusa findings, Attack graph, and Actions & tracking.",
      "View > Workspace… moves or hides the tree and row details, and docks Timeline beside Analyses.",
      "Drag a panel divider to resize it. Workspace also controls the colour palette and text size.",
      "View > Preferences… controls the grid's date display.",
      "View > Columns…, Row height…, and Reset the widths shape the grid.",
      "Analysis > Export the layout… saves the layout to a file.",
    ]],
    licenses: ["Licences", [
      "Kogarasu Host is distributed under the GNU Affero General Public License, version 3.",
      "Bundled readers and dependencies retain their respective licences.",
    ]],
  };
  const page = pages[name];
  $("help-title").textContent = page[0];
  $("help-body").innerHTML = page[1].map((line) => `<p>${escapeHtml(line)}</p>`).join("");
  if (name === "licenses") {
    const repository = "https://github.com/23R0534ZXT/kogarasu";
    const version = /^Kogarasu (\d+\.\d+\.\d+) ·/.exec($("version").textContent)?.[1];
    const source = document.createElement("a");
    source.href = version ? `${repository}/archive/refs/tags/v${version}.tar.gz` : repository;
    source.textContent = "Get the source code";
    $("help-body").append(source);
  }
  $("help-modal").classList.add("show");
}

/* ---------- the findings, and their three maps ---------- */

const LEVEL_COLOURS = { critical: "#8b1c1c", high: "#c05621", medium: "#b7791f",
                        low: "#2b6cb0", informational: "#4a5568" };
const FINDINGS_PAGE_SIZE = 100;
const findingState = { groups: [], incidents: [], source: "", analysis: null, shown: [], loaded: false, offset: 0 };
let findingReadRevision = 0;

function resetFindings() {
  findingReadRevision += 1;
  Object.assign(findingState, { groups: [], incidents: [], source: "", analysis: null, shown: [], loaded: false, offset: 0 });
  $("finding-search").value = "";
  $("hayabusa-summary").textContent = "No detection run yet.";
  renderFindingView();
}

function findingLevelColour(level) {
  return LEVEL_COLOURS[String(level || "informational").toLowerCase()] || LEVEL_COLOURS.informational;
}

function findingGroupKey(group) {
  const field = $("finding-group").value;
  const value = group[field] === undefined ? group.title : group[field];
  return value === null || value === "" ? "(none)" : String(value);
}

async function loadFindings(force) {
  if (!state.openCase) return;
  if (findingState.loaded && !force) { renderFindingView(); return; }
  const { id } = state.openCase;
  const revision = ++findingReadRevision;
  try {
    const payload = await api(`/api/cases/${encodeURIComponent(id)}/findings`);
    if (state.openCase?.id !== id || revision !== findingReadRevision) return;
    findingState.groups = payload.groups || [];
    findingState.incidents = payload.incidents || [];
    findingState.source = payload.source || "";
    findingState.analysis = payload.analysis === undefined ? null : payload.analysis;
    findingState.loaded = true;
    findingState.offset = 0;
    if (payload.error) say(payload.error, true);
    renderFindingView();
  } catch (error) {
    if (state.openCase?.id !== id || revision !== findingReadRevision) return;
    findingState.groups = [];
    say(error.message, true);
    renderFindingView();
  }
}

/* The event logs the detection will read: the analyses that came from an .evtx file. */
function eventLogCount() {
  const analyses = (state.openCase && state.openCase.analyses) || [];
  return analyses.filter((item) => /\.evtx/i.test(String(item.source || "")) || /\.evtx/i.test(String(item.label || ""))).length;
}

function renderFindingView() {
  const view = $("finding-view").value;
  $("finding-table").style.display = view === "table" ? "" : "none";
  $("finding-map-box").style.display = view === "table" ? "none" : "";
  const hits = findingState.groups.reduce((sum, group) => sum + (group.count || 0), 0);
  $("finding-summary").textContent = findingState.groups.length || findingState.source || findingState.analysis !== null
    ? `${findingState.groups.length} finding(s), ${hits} alert(s)`
      + (findingState.source ? ` — ${findingState.source}` : "")
    : `${eventLogCount()} event log(s) in the case — no finding yet: run Hayabusa, or open the alert analysis.`;
  // Findings kept in the case from an earlier run are not "no detection yet".
  const ran = $("hayabusa-summary");
  if ((findingState.source || findingState.analysis !== null) && ran.textContent.startsWith("No detection run yet")) {
    ran.textContent = hits
      ? `${hits} alert(s) kept from the last detection: run it again to refresh them.`
      : "The last detection found no alerts.";
  }
  const groups = shownFindings();
  renderFindingSeverity(groups);
  if (view === "table") renderFindingTable(groups);
  else {
    $("finding-pager").hidden = true;
    drawFindingMap(view, groups);
  }
}

/* The findings on screen: the filter reads the rule, the host and the event ids,
   the way the desktop's own field does. */
const FINDING_RANK = { critical: 4, high: 3, medium: 2, low: 1, informational: 0 };

function shownFindings() {
  const term = ($("finding-search").value || "").trim().toLowerCase();
  const floor = $("finding-level").value;
  const base = floor
    ? findingState.groups.filter((group) => (FINDING_RANK[String(group.level || "").toLowerCase()] ?? 0) >= FINDING_RANK[floor])
    : findingState.groups;
  if (!term) return base;
  return base.filter((group) =>
    [group.title, group.host, group.channel, group.rule_id, group.rule_file, (group.event_ids || []).join(" "), group.tactics,
     group.techniques, group.level].join(" ").toLowerCase().includes(term));
}

function findingTableValue(finding, field) {
  switch (String(field)) {
    case "1": return finding.level || "";
    case "2": return [finding.title, finding.rule_id || finding.rule_file].filter(Boolean).join(" ");
    case "3": return finding.host || "";
    case "5": return (finding.event_ids || []).join(", ");
    case "6": return finding.techniques || "";
    case "7": return finding.channel || "(none)";
    default: return "";
  }
}

function firstFindingPage() {
  findingState.offset = 0;
  renderFindingView();
}

function renderFindingTable(findings) {
  const body = $("hayabusa-rows");
  const group = tableGroups.get(body);
  const field = group?.levels[group.path.length];
  const matches = group?.path.length ? findings.filter(finding =>
    group.path.every((value, i) => findingTableValue(finding, group.levels[i]) === value)) : findings;
  let groups = null;
  if (field !== undefined) {
    groups = new Map();
    for (const finding of matches) {
      const key = findingTableValue(finding, field);
      groups.set(key, (groups.get(key) || 0) + 1);
    }
  }
  const total = groups?.size ?? matches.length;
  const start = findingState.offset = Math.max(0,
    Math.min(findingState.offset, Math.floor((total - 1) / FINDINGS_PAGE_SIZE) * FINDINGS_PAGE_SIZE));
  const end = Math.min(start + FINDINGS_PAGE_SIZE, total);
  $("finding-pager").hidden = total <= FINDINGS_PAGE_SIZE;
  $("finding-prev").disabled = start === 0;
  $("finding-next").disabled = end === total;
  $("finding-range").textContent = `${total ? start + 1 : 0}–${end} of ${total} ${groups ? "groups" : "findings"}`;
  if (group) paintTableGroupTrail(group);
  findingState.shown = groups ? [] : matches.slice(start, end);
  if (groups?.size) {
    body.replaceChildren(tableGroupRows(group, field, [...groups].slice(start, end), 9));
    return;
  }
  body.innerHTML = findingState.shown.length
    ? findingState.shown.map((group, position) => `<tr>
        <td>${escapeHtml(caseTime(group.start) || "(undated)")}${group.end && group.end !== group.start
          ? `<br><small>to ${escapeHtml(caseTime(group.end))}</small>` : ""}</td>
        <td>${escapeHtml(group.level || "")}</td>
        <td title="${escapeHtml([group.source, group.details].filter(Boolean).join(" · "))}">${escapeHtml(group.title || "")}
          ${group.rule_id || group.rule_file ? `<br><small>${escapeHtml(group.rule_id || group.rule_file)}</small>` : ""}</td>
        <td>${escapeHtml(group.host || "")}</td>
        <td>${group.count || 0}</td>
        <td>${escapeHtml((group.event_ids || []).join(", "))}</td>
        <td title="${escapeHtml(group.tactics || "")}">${escapeHtml(group.techniques || "")}</td>
        <td>${escapeHtml(group.channel || "(none)")}</td>
        <td><div class="finding-actions"><button class="btn" data-finding="${position}" data-want="show" ${group.analysis === null ? "disabled" : ""}
            title="Open the exact alerts of this finding in the grid">Show</button>
          <button class="btn" data-finding="${position}" data-want="mark" ${group.analysis === null ? "disabled" : ""}
            title="Mark every alert of this finding">Mark</button>
          <button type="button" class="btn" data-finding="${position}" data-want="evidence"
            ${group.analysis === null || !group.samples?.length ? "disabled" : ""}>Compare evidence</button></div></td>
      </tr>`).join("")
    : '<tr><td colspan="9" class="cellnull">No finding matches this filter.</td></tr>';
}

/* The severity bar the desktop keeps under its table: one count per level, and how
   many findings the filter left on screen. */
function renderFindingSeverity(groups) {
  const levels = ["critical", "high", "medium", "low", "informational"];
  const counts = new Map(levels.map((level) => [level, 0]));
  for (const group of groups) {
    const level = String(group.level || "informational").toLowerCase();
    counts.set(level, (counts.get(level) || 0) + 1);
  }
  $("finding-counts").innerHTML = levels.map((level) =>
    `<span class="chip" style="opacity:${counts.get(level) ? 1 : 0.45}">`
    + `<span class="swatch" style="background:${findingLevelColour(level)}"></span>`
    + `${level} ${counts.get(level) || 0}</span>`).join("")
    + `<span class="note" style="margin-left:auto">showing ${groups.length} of ${findingState.groups.length}</span>`;
}

function findingCanvas() {
  const canvas = $("finding-map");
  const ratio = window.devicePixelRatio || 1;
  const width = canvas.clientWidth || 900;
  const height = canvas.clientHeight || 380;
  canvas.width = Math.round(width * ratio);
  canvas.height = Math.round(height * ratio);
  const context = canvas.getContext("2d");
  context.setTransform(ratio, 0, 0, ratio, 0, 0);
  context.clearRect(0, 0, width, height);
  context.font = "11px Segoe UI, Arial, sans-serif";
  context.textBaseline = "middle";
  return { context, width, height };
}

function findingDates(group) {
  const start = group.start ? new Date(caseTime(group.start, "UTC").replace(" ", "T")) : null;
  const end = group.end ? new Date(caseTime(group.end, "UTC").replace(" ", "T")) : null;
  const ok = start && !Number.isNaN(start.getTime());
  return { start: ok ? start : null, end: end && !Number.isNaN(end.getTime()) ? end : null };
}

function drawFindingMap(view, groups) {
  const { context, width, height } = findingCanvas();
  if (!groups.length) {
    const message = findingState.groups.length
      ? "No finding matches this filter."
      : findingState.source || findingState.analysis !== null
        ? "The alert analysis has no findings."
        : "No finding to draw: run Hayabusa first.";
    context.canvas.setAttribute("aria-label", message);
    context.fillStyle = "#666";
    context.fillText(message, 16, 24);
    return;
  }
  context.canvas.removeAttribute("aria-label");
  if (view === "clock") drawClockMap(context, width, height, groups);
  if (view === "heat") drawHeatMap(context, width, height, groups);
  if (view === "chain") drawChainMap(context, width, height, groups);
}

function drawFindingLegend(context, width, keys) {
  let x = 16;
  context.fillStyle = "#333";
  context.fillText("Levels:", x, 18);
  x += 52;
  for (const level of ["critical", "high", "medium", "low", "informational"]) {
    context.fillStyle = LEVEL_COLOURS[level];
    context.fillRect(x, 12, 10, 10);
    context.fillStyle = "#333";
    context.fillText(level, x + 14, 18);
    x += 20 + context.measureText(level).width;
  }
  if (keys && keys.length) {
    context.fillStyle = "#666";
    const note = `grouped by ${$("finding-group").value} · ${keys.length} value(s)`;
    context.fillText(note, Math.max(x + 24, width - context.measureText(note).width - 16), 18);
  }
}

function drawClockMap(context, width, height, groups) {
  const outer = Math.min(width, height) / 2 - 46;
  if (outer <= 8) {
    const message = "Enlarge the view to draw the clock.";
    context.canvas.setAttribute("aria-label", message);
    context.fillStyle = "#666";
    context.fillText(message, 16, 24);
    return;
  }
  const centreX = width / 2;
  const centreY = height / 2 + 10;
  const keys = [...new Set(groups.map(findingGroupKey))].sort();
  const ringStep = keys.length > 1 ? Math.min(26, (outer - 90) / keys.length) : 0;
  drawFindingLegend(context, width, keys);
  // The dial: hours radiate from midnight at the top, clockwise.
  context.strokeStyle = "#dfe4ea";
  for (let hour = 0; hour < 24; hour += 1) {
    const angle = (hour / 24) * Math.PI * 2 - Math.PI / 2;
    context.beginPath();
    context.moveTo(centreX + Math.cos(angle) * (outer - 8), centreY + Math.sin(angle) * (outer - 8));
    context.lineTo(centreX + Math.cos(angle) * outer, centreY + Math.sin(angle) * outer);
    context.stroke();
    if (hour % 3 === 0) {
      context.fillStyle = "#666";
      const labelX = centreX + Math.cos(angle) * (outer + 12);
      const labelY = centreY + Math.sin(angle) * (outer + 12);
      context.fillText(`${String(hour).padStart(2, "0")}h`, labelX - 10, labelY);
    }
  }
  context.strokeStyle = "#c3cad4";
  context.beginPath();
  context.arc(centreX, centreY, outer - 8, 0, Math.PI * 2);
  context.stroke();
  let undated = 0;
  for (const group of groups) {
    const { start } = findingDates(group);
    if (!start) { undated += 1; continue; }
    const key = findingGroupKey(group);
    const ring = keys.indexOf(key);
    const local = caseTime(start);
    const hour = Number(local.slice(11, 13)) + Number(local.slice(14, 16)) / 60;
    const angle = (hour / 24) * Math.PI * 2 - Math.PI / 2;
    const radius = Math.max(34, outer - 24 - ring * ringStep);
    const size = Math.max(3.5, Math.min(14, 3.5 + Math.log2(1 + (group.count || 1)) * 2.6));
    context.beginPath();
    context.fillStyle = findingLevelColour(group.level);
    context.globalAlpha = 0.85;
    context.arc(centreX + Math.cos(angle) * radius, centreY + Math.sin(angle) * radius,
                size, 0, Math.PI * 2);
    context.fill();
    context.globalAlpha = 1;
  }
  context.fillStyle = "#333";
  context.fillText(`${groups.length - undated} group(s) on the dial`
    + (undated ? ` · ${undated} without a date` : ""), 16, height - 14);
}

function drawHeatMap(context, width, height, groups) {
  const keys = [...new Set(groups.map(findingGroupKey))].sort();
  const rows = Math.max(1, keys.length);
  const left = 16;
  const labelWidth = Math.min(220, Math.max(90, width * 0.22));
  const top = 58;   // below the legend, which owns the first line
  const gridWidth = width - left - labelWidth - 20;
  const gridHeight = height - top - 40;
  const columnWidth = gridWidth / 24;
  const rowHeight = gridHeight / rows;
  drawFindingLegend(context, width, keys);
  const cells = new Map();
  let peak = 1;
  for (const group of groups) {
    const { start } = findingDates(group);
    if (!start) continue;
    const cell = `${findingGroupKey(group)}|${Number(caseTime(start).slice(11, 13))}`;
    const value = (cells.get(cell) || 0) + (group.count || 1);
    cells.set(cell, value);
    peak = Math.max(peak, value);
  }
  context.fillStyle = "#666";
  for (let hour = 0; hour < 24; hour += 3) {
    context.fillText(`${String(hour).padStart(2, "0")}h`, left + labelWidth + hour * columnWidth, top - 10);
  }
  keys.forEach((key, row) => {
    const y = top + row * rowHeight;
    context.fillStyle = "#333";
    const text = key.length > 24 ? `${key.slice(0, 24)}…` : key;
    context.fillText(text, left, y + rowHeight / 2);
    for (let hour = 0; hour < 24; hour += 1) {
      const value = cells.get(`${key}|${hour}`) || 0;
      const x = left + labelWidth + hour * columnWidth;
      context.fillStyle = value ? "#174b73" : "#eef1f4";
      context.globalAlpha = value ? 0.25 + 0.75 * (value / peak) : 1;
      context.fillRect(x + 1, y + 2, columnWidth - 2, Math.max(4, rowHeight - 4));
      context.globalAlpha = 1;
      if (value && rowHeight > 22) {
        context.fillStyle = "#fff";
        context.fillText(String(value), x + columnWidth / 2 - 3, y + rowHeight / 2);
      }
    }
  });
  const undated = groups.filter((group) => !findingDates(group).start).length;
  context.fillStyle = "#333";
  context.fillText(`${groups.length - undated} group(s), hour by hour`
    + (undated ? ` · ${undated} without a date (not placed)` : ""), 16, height - 12);
}

function drawChainMap(context, width, height, groups) {
  const dated = groups.filter((group) => findingDates(group).start);
  drawFindingLegend(context, width, [...new Set(dated.map(findingGroupKey))]);
  if (!dated.length) {
    context.fillStyle = "#666";
    context.fillText("No dated finding: the chain needs a timestamp.", 16, 60);
    return;
  }
  const stamps = dated.flatMap((group) => {
    const { start, end } = findingDates(group);
    return [start.getTime(), (end || start).getTime()];
  });
  const low = Math.min(...stamps);
  const high = Math.max(...stamps);
  const span = Math.max(1, high - low);
  const left = 40;
  const right = width - 24;
  const axisY = Math.round(height * 0.45);
  const position = (value) => left + ((value - low) / span) * (right - left);

  context.strokeStyle = "#c3cad4";
  context.beginPath();
  context.moveTo(left, axisY);
  context.lineTo(right, axisY);
  context.stroke();

  // The marks first: a bar per group, on the side its label will take.
  const lanes = { up: [], down: [] };
  let index = 0;
  for (const group of dated) {
    const { start, end } = findingDates(group);
    const x = position(start.getTime());
    const width2 = Math.max(2, position((end || start).getTime()) - x);
    const up = index % 2 === 0;
    index += 1;
    context.fillStyle = findingLevelColour(group.level);
    context.globalAlpha = 0.85;
    context.fillRect(x, up ? axisY - 10 : axisY, Math.max(2, width2), 10);
    context.globalAlpha = 1;
    context.strokeStyle = findingLevelColour(group.level);
    context.beginPath();
    context.moveTo(x, axisY);
    context.lineTo(x, axisY + (up ? -22 : 22));
    context.stroke();
    (up ? lanes.up : lanes.down).push({ x, group, end: x + width2 });
  }

  // Then the labels, lane by lane, skipping any that would overprint the previous one.
  const label = (group) => {
    const text = `${group.title} (${group.count})`;
    return text.length > 34 ? `${text.slice(0, 34)}…` : text;
  };
  // Two rows per side: a neighbour too close moves up (or down) one row instead of
  // losing its label.
  let drawn = 0;
  for (const [side, items] of Object.entries(lanes)) {
    const cursors = [-Infinity, -Infinity];
    for (const item of items) {
      const text = label(item.group);
      const textWidth = context.measureText(text).width;
      const row = item.x >= cursors[0] + 8 ? 0 : (item.x >= cursors[1] + 8 ? 1 : -1);
      if (row < 0) continue;
      cursors[row] = item.x + textWidth;
      context.fillStyle = "#333";
      const offset = side === "up" ? -(30 + row * 18) : 34 + row * 18;
      const x = Math.min(item.x, right - textWidth - 2);
      context.fillText(text, x, axisY + offset);
      drawn += 1;
    }
  }

  // The dates go under everything, where nothing else is written.
  context.fillStyle = "#666";
  for (const stamp of [low, low + span / 2, high]) {
    const text = caseTime(new Date(stamp)).slice(0, 16);
    context.fillText(text, Math.min(position(stamp), right - context.measureText(text).width),
                     axisY + 76);
  }
  context.fillStyle = "#333";
  context.fillText(`${dated.length} dated group(s) from `
    + `${caseTime(new Date(low)).slice(0, 16)} to `
    + `${caseTime(new Date(high)).slice(0, 16)}`
    + (drawn < dated.length ? ` · ${dated.length - drawn} label(s) left out for room` : ""),
    16, height - 12);
}

/* ---------- the desktop's visual formats, on a cell ----------
   Exactly the desktop's arithmetic: a bounded colour scale, a data bar that fills
   from the left, an icon set whose level comes from the thresholds. The bounds
   arrive already resolved by the server; nothing is guessed here. */

function colourOf(text) {
  const raw = String(text || "").trim();
  const match = raw.match(/^#([0-9a-f]{6})$/i);
  if (!match) return [200, 200, 200];
  const value = parseInt(match[1], 16);
  return [(value >> 16) & 255, (value >> 8) & 255, value & 255];
}

function mixColour(from, to, weight) {
  const a = colourOf(from);
  const b = colourOf(to);
  const rgb = a.map((value, index) => Math.round(value + (b[index] - value) * weight));
  return `rgb(${rgb.join(",")})`;
}

function visualNumber(rule) {
  const low = Number(rule.minimum);
  const high = Number(rule.maximum);
  if (!Number.isFinite(low) || !Number.isFinite(high) || low > high) return null;
  return { low, high };
}

function visualCell(rule, columnIndex, raw) {
  const visual = rule.visual || "none";
  if (visual === "none") return null;
  // A visual is about one column: the one the rule names, or its target.
  const target = rule.target === null || rule.target === undefined ? rule.column : rule.target;
  if (target !== null && target !== undefined && Number(target) !== Number(columnIndex)) return null;
  const number = Number(String(raw === null || raw === undefined ? "" : raw).trim());
  if (String(raw === null || raw === undefined ? "" : raw).trim() === "" || !Number.isFinite(number)) {
    return null;
  }
  const bounds = visualNumber(rule);
  if (!bounds) return null;
  const { low, high } = bounds;
  let fraction = low === high ? 0.5 : (number - low) / (high - low);
  fraction = Math.max(0, Math.min(1, fraction));
  if (visual === "bar") {
    const colour = number < 0 ? (rule.negative_color || "#d64c4c") : mixColour(rule.background, rule.foreground, fraction);
    return { cls: "vbar", style: `background:linear-gradient(90deg, ${colour} ${Math.round(fraction * 100)}%, transparent ${Math.round(fraction * 100)}%)`, ink: "" };
  }
  if (visual === "scale2") {
    const colour = mixColour(rule.background, rule.foreground, fraction);
    return { cls: "", style: `background:${colour}`, ink: "" };
  }
  if (visual === "scale3") {
    let middle = Number(rule.middle_value);
    if (rule.middle_mode === "percent") middle = low + (high - low) * middle / 100;
    let colour;
    if (low === high) colour = rule.middle_color;
    else if (low < middle && middle < high) {
      colour = number <= middle
        ? mixColour(rule.background, rule.middle_color, (number - low) / (middle - low))
        : mixColour(rule.middle_color, rule.foreground, (number - middle) / (high - middle));
    } else if (middle <= low) colour = rule.middle_color;
    else colour = rule.middle_color;
    return { cls: "", style: `background:${colour}`, ink: "" };
  }
  if (visual === "icon") {
    const colours = (rule.icon_colors && rule.icon_colors.length) ? rule.icon_colors : ["#c62828", "#c58b00", "#218739"];
    const thresholds = (rule.icon_thresholds || []).map(Number);
    let level = Math.min(colours.length - 1, Math.max(0, Math.floor(fraction * colours.length)));
    if (thresholds.length) {
      level = 0;
      for (let index = thresholds.length - 1; index >= 0; index -= 1) {
        const threshold = rule.icon_threshold_mode === "number" ? thresholds[index] : fraction * 100;
        if (rule.icon_threshold_mode === "number" ? number >= threshold : number >= threshold) {
          level = Math.min(colours.length - 1, index + 1);
          break;
        }
      }
    }
    const ink = colours[Math.min(level, colours.length - 1)];
    const glyph = ["▼", "●", "▲"][Math.min(2, level)] || "●";
    return { cls: "viconcell", style: `background:${ink}22`, ink, icon: glyph };
  }
  return null;
}

/* ---------- sort priority ---------- */

const SORT_TYPES = [["text", "Text"], ["number", "Number"], ["timestamp", "ISO date"]];

function sortRow(key = { column: 0, descending: false, kind: "text" }) {
  const row = document.createElement("tr");
  row.innerHTML = `<td><select data-sort-column>${state.columns.slice(1).map((name, index) =>
      `<option value="${index}" ${index === key.column ? "selected" : ""}>${escapeHtml(name)}</option>`).join("")}</select></td>
    <td><select data-sort-direction>
      <option value="asc" ${key.descending ? "" : "selected"}>A → Z</option>
      <option value="desc" ${key.descending ? "selected" : ""}>Z → A</option></select></td>
    <td><select data-sort-kind>${SORT_TYPES.map(([code, label]) =>
      `<option value="${code}" ${code === (key.kind || state.sortType) ? "selected" : ""}>${label}</option>`).join("")}</select></td>
    <td><button class="btn" data-sort-up title="Move up">↑</button></td>
    <td><button class="btn" data-sort-remove title="Remove this key">✕</button></td>`;
  const table = $("sort-rows");
  row.querySelector("[data-sort-up]").addEventListener("click", () => {
    const previous = row.previousElementSibling;
    if (previous) table.insertBefore(row, previous);
  });
  row.querySelector("[data-sort-remove]").addEventListener("click", () => row.remove());
  return row;
}

function openSortPriority() {
  if (!state.columns.length) { say("Open an analysis first", true); return; }
  $("sort-rows").innerHTML = "";
  const keys = state.multiSort.length
    ? state.multiSort
    : (state.sort !== null ? [{ column: state.sort, descending: state.descending, kind: state.sortType }] : []);
  $("sort-header-type").value = state.sortType;
  for (const key of keys) $("sort-rows").appendChild(sortRow(key));
  $("sort-modal").classList.add("show");
}

async function applySortPriority() {
  const keys = [];
  $("sort-rows").querySelectorAll("tr").forEach((row) => {
    keys.push({ column: Number(row.querySelector("[data-sort-column]").value),
                descending: row.querySelector("[data-sort-direction]").value === "desc",
                kind: row.querySelector("[data-sort-kind]").value });
  });
  state.multiSort = keys;
  state.sortType = keys.length ? keys[0].kind : $("sort-header-type").value;
  state.sort = keys.length ? keys[0].column : null;
  state.descending = keys.length ? keys[0].descending : false;
  closeModals();
  if (!await loadRows(true)) return;
  commandResult(keys.length ? "Sorted by " + keys.map(key =>
    `${state.columns[key.column + 1]} ${key.descending ? "↓" : "↑"}`).join(", then ") : "Sorting cleared");
}

/* ---------- group summaries ---------- */

const SUMMARY_OPERATIONS = [
  ["rows", "Rows"], ["count", "Not empty"], ["distinct", "Distinct values"],
  ["sum", "Sum"], ["avg", "Average"], ["min", "Minimum"], ["max", "Maximum"],
];
const SUMMARY_KINDS = [["number", "Number"], ["text", "Text"], ["timestamp", "ISO date"]];

function summaryRow(summary = { column: 0, operation: "count", kind: "number", footer: -1 }, withFooter = true) {
  const row = document.createElement("tr");
  const footer = summary.footer === undefined ? -1 : summary.footer;
  const footerChoice = withFooter
    ? `<td><select data-summary-footer aria-label="Summary placement">
        <option value="-1" ${footer === -1 ? "selected" : ""}>In the group header</option>
        <option value="none" ${footer === null ? "selected" : ""}>In the value column</option>
        ${state.columns.slice(1).map((name, index) =>
          `<option value="${index}" ${footer === index ? "selected" : ""}>${escapeHtml(name)}</option>`).join("")}</select></td>`
    : "";
  row.innerHTML = `<td><select data-summary-column aria-label="Summary column">${state.columns.slice(1).map((name, index) =>
      `<option value="${index}" ${index === summary.column ? "selected" : ""}>${escapeHtml(name)}</option>`).join("")}</select></td>
    <td><select data-summary-operation aria-label="Summary operation">${SUMMARY_OPERATIONS.map(([code, label]) =>
      `<option value="${code}" ${code === summary.operation ? "selected" : ""}>${escapeHtml(label)}</option>`).join("")}</select></td>
    <td><select data-summary-kind aria-label="Summary value type">${SUMMARY_KINDS.map(([code, label]) =>
      `<option value="${code}" ${code === summary.kind ? "selected" : ""}>${escapeHtml(label)}</option>`).join("")}</select></td>
    ${footerChoice}<td><button class="btn" data-summary-remove title="Remove this summary">✕</button></td>`;
  row.querySelector("[data-summary-remove]").addEventListener("click", () => {
    row.remove();
    refreshSummaryOrderChoices();
  });
  return row;
}

function openSummaries() {
  if (!state.columns.length) { say("Open an analysis first", true); return; }
  $("summary-rows").innerHTML = "";
  const chosen = state.summaries.length ? state.summaries
    : (state.groups.length ? [{ column: 0, operation: "count", kind: "number" }] : []);
  for (const summary of chosen) $("summary-rows").appendChild(summaryRow(summary));
  $("total-rows").innerHTML = "";
  for (const summary of state.totalSummaries) $("total-rows").appendChild(summaryRow(summary, false));
  $("summary-footer-mode").value = state.footerMode;
  $("summary-show-total").checked = state.showTotal;
  $("summary-order").value = state.order || "";
  $("summary-desc").checked = state.orderDesc !== false;
  refreshSummaryOrderChoices();
  $("summaries-modal").classList.add("show");
}

function refreshSummaryOrderChoices() {
  const count = $("summary-rows").querySelectorAll("tr").length;
  $("summary-which").style.display = $("summary-order").value === "summary" ? "" : "none";
  $("summary-which").innerHTML = Array.from({ length: count }, (_, index) =>
    `<option value="${index}">summary ${index + 1}</option>`).join("")
    || '<option value="0">no summary yet</option>';
  $("summary-which").value = String(Math.min(state.orderSummary || 0, Math.max(0, count - 1)));
}

async function applySummaries() {
  const summaries = [];
  $("summary-rows").querySelectorAll("tr").forEach((row) => {
    summaries.push({
      column: Number(row.querySelector("[data-summary-column]").value),
      operation: row.querySelector("[data-summary-operation]").value,
      kind: row.querySelector("[data-summary-kind]").value,
      footer: (() => { const value = row.querySelector("[data-summary-footer]").value; return value === "none" ? null : Number(value); })(),
    });
  });
  state.summaries = summaries;
  state.totalSummaries = [...$("total-rows").querySelectorAll("tr")].map((row) => ({
    column: Number(row.querySelector("[data-summary-column]").value),
    operation: row.querySelector("[data-summary-operation]").value,
    kind: row.querySelector("[data-summary-kind]").value,
    footer: -1,
  }));
  state.footerMode = $("summary-footer-mode").value;
  state.showTotal = $("summary-show-total").checked;
  state.order = $("summary-order").value;
  state.orderDesc = $("summary-desc").checked;
  state.orderSummary = Number($("summary-which").value || 0);
  closeModals();
  await loadRows(true);
  say(summaries.length
    ? `${summaries.length} group summar${summaries.length === 1 ? "y" : "ies"}`
    : "Group summaries cleared");
}

/* ---------- date windows ---------- */

const dateState = { ranges: [], columns: [] };

async function openDateFilter() {
  if (!state.columns.length) { say("Open an analysis first", true); return; }
  const looksLikeDate = (name) => /date|time|jour|créé|created|modified|timestamp/i.test(name);
  const columns = state.columns.slice(1).map((name, index) => ({ name, index }));
  dateState.columns = columns;
  $("date-column").innerHTML = columns
    .map((item) => `<option value="${item.index}">${escapeHtml(item.name)}</option>`)
    .join("");
  // A date column first: the others are still offered, the analyst knows the data.
  const first = columns.find((item) => looksLikeDate(item.name));
  if (first) $("date-column").value = String(first.index);
  await loadDateRanges();
  if (!$("date-day").value) $("date-day").value = new Date().toISOString().slice(0, 10);
  showDateMode();
  $("date-summary").textContent = state.expression
    ? `${countConditions(state.expression)} condition(s) already in the advanced filter`
    : "The advanced filter is empty.";
  $("date-modal").classList.add("show");
}

/* The core names its windows in CamelCase ("EarlierThisWeek", "MonthAgo3"): the list reads them. */
function dateRangeLabel(name) {
  const months = name.match(/^Month(Ago|After)(\d+)$/);
  if (months) {
    const count = Number(months[2]);
    const unit = count === 1 ? "month" : "months";
    return months[1] === "Ago" ? `${count} ${unit} ago` : `In ${count} ${unit}`;
  }
  const words = name.replace(/([a-z])([A-Z])/g, "$1 $2").toLowerCase();
  return words.charAt(0).toUpperCase() + words.slice(1);
}

async function loadDateRanges() {
  if (dateState.ranges.length) return;
  try {
    const payload = await api("/api/date-ranges");
    dateState.ranges = payload.ranges || [];
    $("date-range").innerHTML = dateState.ranges
      .map((item) => `<option value="${escapeHtml(item.name)}">${escapeHtml(dateRangeLabel(item.name))}</option>`)
      .join("");
  } catch (error) {
    say(error.message, true);
  }
}

function showDateMode() {
  const mode = $("date-mode").value;
  $("date-range-row").style.display = mode === "range" ? "flex" : "none";
  $("date-day-row").style.display = mode === "range" ? "none" : "flex";
}

function dateCondition() {
  const column = Number($("date-column").value);
  const name = state.columns[column + 1] || "";
  const mode = $("date-mode").value;
  const quoted = `[${String(name).replace("]", "]]")}]`;
  if (mode === "range") {
    const range = $("date-range").value || "Today";
    // One condition, wrapped in a list: the caller walks a list in both branches.
    return [[{ column, operator: "expression", value: `InDateRange(${quoted}, '${range}')` }],
            `${name} in ${range}`];
  }
  const chosen = $("date-day").value;
  if (!chosen) return [null, ""];
  const [year, month, day] = chosen.split("-").map(Number);
  const pad = (value) => String(value).padStart(2, "0");
  const start = `${year}-${pad(mode === "year" ? 1 : month)}-${pad(mode === "day" ? day : 1)}`;
  let end;
  if (mode === "year") end = `${year + 1}-01-01`;
  else if (mode === "month") end = month === 12 ? `${year + 1}-01-01` : `${year}-${pad(month + 1)}-01`;
  else {
    const next = new Date(Date.UTC(year, month - 1, day + 1));
    end = next.toISOString().slice(0, 10);
  }
  return [[{ column, operator: "after", value: start }, { column, operator: "date_before", value: end }],
          `${name} from ${start} to ${end}`];
}

async function addDateCondition() {
  try {
    const [atoms, label] = dateCondition();
    if (!atoms || !atoms.length) { say("Pick a date first", true); return; }
    const previous = state.expression;
    const children = !previous?.children?.length ? []
      : previous.logic === "and" ? previous.children : [previous];
    state.expression = { logic: "and", children: [...children, ...atoms] };
    closeModals();
    if (!await filterHistory.advanced()) return;
    commandResult(`Date filter: ${$("date-column").selectedOptions[0].textContent} · ${label} · ${state.total} results`);
  } catch (error) {
    say(error.message, true);
  }
}

function countConditions(group) {
  return (group.children || []).reduce((sum, child) =>
    sum + (child.children ? countConditions(child) : 1), 0);
}

/* ---------- row actions ---------- */

let contextCell = null;
// Data cells are a separate selection mode. Keys use source row IDs and
// absolute column indexes, so a re-render never changes the selected evidence.
const cellSelection = new Map();
let cellAnchor = null, activeCell = null;

function cellSelected(id, column) {
  return cellSelection.get(String(id))?.has(Number(column)) || false;
}

function clearCellSelection() {
  if (activeCell || cellSelection.size) state.selection.clear();
  cellSelection.clear();
  cellAnchor = activeCell = null;
  $("selected-cell").hidden = true;
}

function pruneCellSelection(visibleIds) {
  for (const id of cellSelection.keys()) if (!visibleIds.has(id)) cellSelection.delete(id);
  if (cellAnchor && !visibleIds.has(cellAnchor.id)) cellAnchor = null;
  if (activeCell && !visibleIds.has(activeCell.id)) {
    activeCell = null;
    $("selected-cell").hidden = true;
  }
}

function selectedRowValues() {
  const id = contextRow ? contextRow.dataset.row : null;
  const row = state.rows.find((item) => String(item[0]) === String(id));
  return row || null;
}

function rowSelected(id) {
  return !activeCell && !cellSelection.size && state.selection.has(String(id));
}

function paintSelection() {
  $("body").querySelectorAll("tr[data-row]").forEach((node) => {
    const selected = rowSelected(node.dataset.row);
    node.classList.toggle("sel", selected);
    node.querySelector("[data-row-select]")?.setAttribute("aria-pressed", String(selected));
    node.querySelectorAll("td[data-cell]").forEach(cell => {
      cell.classList.toggle("cell-selected", cellSelected(node.dataset.row, cell.dataset.cell));
      cell.classList.toggle("activecell", activeCell?.id === node.dataset.row && activeCell.column === Number(cell.dataset.cell));
    });
  });
}

function selectCell(tr, column, event) {
  const id = String(tr.dataset.row);
  const toggle = event.ctrlKey || event.metaKey;
  const rows = state.rows.map(row => String(row[0]));
  const columns = visibleColumns().filter(item => item.index > 0).map(item => item.index - 1);
  const range = event.shiftKey && cellAnchor && rows.includes(cellAnchor.id) && columns.includes(cellAnchor.column);
  if (!toggle || !activeCell) cellSelection.clear();
  if (range) {
    const first = rows.indexOf(cellAnchor.id), last = rows.indexOf(id);
    const left = columns.indexOf(cellAnchor.column), right = columns.indexOf(column);
    const span = columns.slice(Math.min(left, right), Math.max(left, right) + 1);
    for (const row of rows.slice(Math.min(first, last), Math.max(first, last) + 1)) {
      cellSelection.set(row, new Set([...(cellSelection.get(row) || []), ...span]));
    }
  } else {
    const selected = cellSelection.get(id) || new Set();
    if (toggle && selected.has(column)) selected.delete(column); else selected.add(column);
    if (selected.size) cellSelection.set(id, selected); else cellSelection.delete(id);
    cellAnchor = { id, column };
  }
  activeCell = cellSelection.get(id)?.has(column) ? { id, column } : null;
  if (!activeCell && cellSelection.size) {
    const [remainingId, remainingColumns] = cellSelection.entries().next().value;
    activeCell = { id: remainingId, column: remainingColumns.values().next().value };
  }
  state.anchor = null;
  state.selection = new Set(cellSelection.keys());
  const row = state.rows.find(item => String(item[0]) === activeCell?.id);
  state.selected = row ? row[0] : null;
  contextRow = activeCell ? $("body").querySelector(`tr[data-row="${CSS.escape(activeCell.id)}"]`) : null;
  contextCell = activeCell?.column ?? null;
  paintSelection();
  if (event.shiftKey || toggle) window.getSelection()?.removeAllRanges();
  const count = [...cellSelection.values()].reduce((sum, cells) => sum + cells.size, 0);
  say(`${count} cell(s) selected`);
  return showDetails(row);
}

/* The desktop selects a range with Shift and adds one row with Ctrl; the actions
   that follow (copy, mark, note) apply to the whole selection. */
function selectRow(tr, event) {
  if (activeCell) {
    state.selection.clear();
    state.anchor = null;
  }
  clearCellSelection();
  if (contextRow !== tr) contextCell = null;
  contextRow = tr;
  const id = String(tr.dataset.row);
  const row = state.rows.find((item) => String(item[0]) === id);
  if (event.shiftKey && state.anchor !== null) {
    const ids = state.rows.map((item) => String(item[0]));
    const from = ids.indexOf(String(state.anchor));
    const to = ids.indexOf(id);
    if (from >= 0 && to >= 0) {
      state.selection = new Set(ids.slice(Math.min(from, to), Math.max(from, to) + 1));
    }
  } else if (event.ctrlKey || event.metaKey) {
    // Ctrl toggles one row: a row already selected leaves the selection.
    if (state.selection.has(id)) state.selection.delete(id); else state.selection.add(id);
    state.anchor = id;
  } else {
    state.selection = new Set([id]);
    state.anchor = id;
  }
  const inspected = state.selection.has(id) ? row
    : state.rows.find(item => state.selection.has(String(item[0])));
  state.selected = inspected ? inspected[0] : null;
  if (inspected !== row) {
    contextRow = inspected ? $("body").querySelector(`tr[data-row="${CSS.escape(String(inspected[0]))}"]`) : null;
    contextCell = null;
  }
  paintSelection();
  if (event.shiftKey || event.ctrlKey || event.metaKey) window.getSelection()?.removeAllRanges();
  const details = showDetails(inspected);
  say(`${state.selection.size} row${state.selection.size === 1 ? "" : "s"} selected`);
  return details;
}

async function editGridRowNote(tr) {
  if (!copyPrefs.detailsVisible) toggleDetails();
  await selectRow(tr, {});
  if (String(state.selected) === tr.dataset.row) $("note-input")?.focus({ preventScroll: true });
}

function selectedIds() {
  return [...state.selection];
}

/* Rows leave as a tab-separated table, the way the desktop copies them: a
   spreadsheet takes it directly. The header line is the analyst's choice. */
function tabularCell(value) {
  const text = value === null || value === undefined ? "" : String(value);
  return /[\t\n\r"]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text;
}

async function copySelectedRows() {
  const ids = selectedIds();
  if (!ids.length) { say("Select a row first", true); return; }
  // As the desktop copies: the columns on screen, without the row number, one tab-separated
  // line per row, a cell quoted when it holds a tab, a quote or a line break.
  const grid = capturedGrid(), rows = state.rows;
  const shown = visibleColumns().filter((item) => item.index > 0);
  const lines = [];
  if (copyPrefs.headers) lines.push(shown.map((item) => tabularCell(item.name)).join("\t"));
  for (const id of ids) {
    if (!grid.current()) return;
    let row = rows.find((item) => String(item[0]) === id);
    if (!row) continue;
    try { row = await completeRow(row); }
    catch (error) { say(error.message, true); return; }
    if (!row || !grid.current()) return;
    lines.push(shown.map((item) => tabularCell(row[item.index])).join("\t"));
  }
  if (!grid.current()) return;
  try {
    await navigator.clipboard.writeText(lines.join("\n"));
    say(`${ids.length} row(s) copied as a table`);
  } catch (_) {
    say("The browser refused clipboard access", true);
  }
}

async function copySelectedCells() {
  const grid = capturedGrid();
  const chosen = new Map([...cellSelection].map(([id, cells]) => [id, new Set(cells)]));
  const columns = visibleColumns().map(item => item.index - 1)
    .filter(column => column >= 0 && [...chosen.values()].some(cells => cells.has(column)));
  let count = 0, lastValue = "";
  const lines = [];
  for (let row of state.rows.filter(item => chosen.has(String(item[0])))) {
    const selected = chosen.get(String(row[0]));
    try { row = await completeRow(row); }
    catch (error) { say(error.message, true); return; }
    if (!row || !grid.current()) return;
    // Retain holes in a noncontiguous selection without copying unselected data.
    lines.push(columns.map(column => {
      if (!selected.has(column)) return "";
      count++;
      lastValue = row[column + 1] === null || row[column + 1] === undefined ? "" : String(row[column + 1]);
      return tabularCell(lastValue);
    }).join("\t"));
  }
  if (!count || !grid.current()) return;
  try {
    await navigator.clipboard.writeText(count === 1 ? lastValue : lines.join("\n"));
    say(`${count} cell(s) copied`);
  } catch (_) { say("The browser refused clipboard access", true); }
}

function activeAnalysisPath() {
  return state.openCase && `/api/cases/${state.openCase.id}/analyses/${state.analysis}`;
}

function gridSourceKey() {
  return `${activeAnalysisPath()}|${currentAnalysis()?.recorded_path || ""}`;
}

function capturedGrid() {
  const source = gridSourceKey(), revision = caseOpenRevision, navigation = treeNavigationRevision;
  const recordedPath = currentAnalysis()?.recorded_path;
  return {
    caseId: state.openCase?.id, index: state.analysis, path: activeAnalysisPath(), recordedPath,
    current: () => caseOpenRevision === revision && treeNavigationRevision === navigation && gridSourceKey() === source,
  };
}

function recordedQuery(recordedPath) {
  return recordedPath ? "?" + new URLSearchParams({ recorded_path: recordedPath }) : "";
}

async function readSourceProof(caseId, index, rowId, recordedPath, reference = null, signal) {
  if (!caseId || !recordedPath) throw new Error("The original source identity is unavailable. Refresh the case.");
  const path = reference?.record
    ? `/api/cases/${caseId}/tracking/source?${new URLSearchParams({record: reference.record, line: reference.line})}`
    : `/api/cases/${caseId}/timeline/row/${index}/${rowId}${recordedQuery(recordedPath)}`;
  const proof = await (signal ? apiAbortable(path, signal) : api(path));
  if (!recordedPath || proof.recorded_path !== recordedPath || proof.analysis !== index ||
      String(proof.row_id) !== String(rowId) ||
      (reference?.record && (proof.reference?.record !== reference.record || proof.reference?.line !== reference.line))) {
    throw new Error("The source record changed. Refresh the case before opening this row.");
  }
  return proof;
}

function verifiedSource(caseId, index, rowId, recordedPath, reference = null) {
  const revision = caseOpenRevision;
  return {
    recordedPath,
    current: () => state.openCase?.id === caseId && caseOpenRevision === revision,
    confirm: signal => readSourceProof(caseId, index, rowId, recordedPath, reference, signal),
  };
}

async function openVerifiedSource(proof, caseId, origin) {
  if (state.openCase?.id !== caseId) return;
  if (proof.analysis == null) return openSourceRow(null, proof.row_id, false, [], proof);
  return openGridRecord(proof.analysis, proof.row_id, origin,
    verifiedSource(caseId, proof.analysis, proof.row_id, proof.recorded_path, proof.reference));
}

let annotationRevision = 0;
let annotationWrites = Promise.resolve();

function writeAnnotation(save) {
  // Commit in click order even when the previous annotation is still in flight.
  const result = annotationWrites.then(save);
  annotationWrites = result.catch(() => {});
  return result;
}

function postBookmark(path, rowId, note, mode, recordedPath) {
  return writeAnnotation(async () => {
    const saved = await apiPost(`${path}/bookmark`, {
      row_id: Number(rowId), note, mode, recorded_path: recordedPath,
    });
    if (path === activeAnalysisPath() && (!recordedPath || recordedPath === currentAnalysis()?.recorded_path)) {
      annotationRevision++;
      state.emptyScan = null;
      state.bookmarkCount = saved.bookmark_count;
      if (!state.grouped && state.rows.some(row => String(row[0]) === String(rowId))) {
        if (saved.bookmarked || saved.note) state.bookmarks.set(String(rowId), saved.note);
        else state.bookmarks.delete(String(rowId));
      }
    }
    return saved;
  });
}

/* A selection belongs to the analysis in which the analyst made it, even if
   they open another grid while the writes are in flight. */
async function saveBookmarkEdits(path, edits, action, mode, recordedPath = currentAnalysis()?.recorded_path) {
  let written = 0;
  let failure = "";
  try {
    for (const [id, note] of edits) {
      await postBookmark(path, id, note, mode, recordedPath);
      written++;
    }
  } catch (error) {
    failure = error.message;
  }
  const message = failure ? `${written} of ${edits.length} row(s) ${action}. ${failure}`
    : `${written} row(s) ${action}`;
  const stillHere = () => path === activeAnalysisPath() && recordedPath === currentAnalysis()?.recorded_path;
  if (stillHere()) await refreshBookmarksView();
  if (stillHere()) say(message, Boolean(failure));
  else rememberMessage(message, Boolean(failure));
}

async function markSelection(bookmark, ids = selectedIds()) {
  if (!ids.length) { say("Select a row first", true); return; }
  const path = activeAnalysisPath();
  const wanted = ids.slice(0, 200).filter(id => state.bookmarks.has(String(id)) !== bookmark);
  if (!wanted.length) {
    say(bookmark ? "Selected rows are already bookmarked" : "No selected rows are bookmarked");
    return;
  }
  if (!bookmark && wanted.some(id => bookmarkNoteText(state.bookmarks.get(String(id))))
      && !window.confirm("Remove the selected bookmarks and their attached notes?")) return;
  const edits = wanted.map(id => [id, ""]);
  await saveBookmarkEdits(path, edits, bookmark ? "bookmarked" : "removed from bookmarks",
    bookmark ? "mark" : undefined);
}

/* An alert analysis carries the EVTX reference of the event it came from: only
   there do the two EVTX actions mean anything. */
function isAlertAnalysis(row) {
  const source = state.columns.indexOf("Fireblade_EVTX_Source");
  if (source < 0 || !row) return false;
  const values = state.rows.find(item => String(item[0]) === String(row));
  const context = state.columns.indexOf("Fireblade_AlertRule");
  return !values?.[context] && values?.[source] !== null && values?.[source] !== "";
}

function selectedAlertRow(node) {
  return node?.closest("#row-menu") && contextRow?.isConnected
    ? Number(contextRow.dataset.row) : state.selected;
}

async function showAlertContext(index = state.analysis, row = selectedAlertRow(),
                                recordedPath = currentAnalysis()?.recorded_path) {
  const caseId = state.openCase?.id;
  if (!caseId || !row || !recordedPath) { say("Choose a Hayabusa alert first", true); return; }
  const revision = caseOpenRevision, navigation = treeNavigationRevision;
  const current = () => state.openCase?.id === caseId && caseOpenRevision === revision && treeNavigationRevision === navigation;
  try {
    const payload = await apiPost(
      `/api/cases/${caseId}/analyses/${index}/rows/${row}/context${recordedQuery(recordedPath)}`);
    if (!current()) return;
    // The context is a new analysis of the case: resolve its stable identity
    // before changing the selected grid or exposing row actions.
    const detail = await api(`/api/cases/${caseId}`);
    if (!current()) return;
    const target = detail.analyses.find(item => payload.recorded_path && item.recorded_path === payload.recorded_path);
    if (!target) throw new Error("The created context analysis is no longer open. Refresh the case.");
    rememberReviewPlace();
    showTab("analyses");
    state.openCase = detail;
    state.analysis = target.index;
    resetAnalysisQuery();
    renderTree();
    if (!await loadRows(true)) return;
    const notes = (payload.notes || []).length ? ` — ${payload.notes.join(" · ")}` : "";
    say(`Context of "${payload.rule}" ±${payload.minutes} min: ${payload.events} event(s), `
      + `${payload.references} reference(s), association ${payload.association}${notes}`);
  } catch (error) {
    if (state.openCase?.id === caseId) say(error.message, true);
  }
}

function openSourceEvent(row) {
  alertEvidence.open(state.analysis, [row]);
}

function contextColumnIndex() {
  return contextCell === null || contextCell === undefined ? null : Number(contextCell);
}

async function copyCellValue() {
  const column = contextColumnIndex();
  if (column === null) { say("Right-click a cell first", true); return; }
  const row = selectedRowValues();
  const value = row ? String(row[column + 1] ?? "") : "";
  try {
    await navigator.clipboard.writeText(value);
    say("Value copied to the clipboard");
  } catch (_) {
    say("The browser refused clipboard access", true);
  }
}

/* The right-click commands that act on the cell under the pointer, as the desktop's cell menu does. */
async function editCellNote(row = contextRow?.dataset.row, column = contextColumnIndex()) {
  const path = activeAnalysisPath();
  if (!path || !row || !Number.isInteger(column) || column < 0) { say("Choose a cell first", true); return; }
  const source = gridSourceKey(), recordedPath = currentAnalysis()?.recorded_path;
  const current = notesForRow(row)[String(column)] || "";
  const note = await ask({ title: "Cell note", label: `Note for ${state.columns[column + 1] || "this cell"}`,
    value: current, note: "This note belongs to one cell. Clear the text to remove it." });
  if (note === null) return;
  try {
    const saved = await writeAnnotation(() => apiPost(`${path}/cellnote`, {
      row_id: Number(row), column, note, recorded_path: recordedPath,
    }));
    if (gridSourceKey() !== source) return;
    annotationRevision++;
    if (state.grouped || !state.rows.some(item => String(item[0]) === String(row))) return;
    const notes = { ...notesForRow(row) };
    if (saved.note) notes[String(column)] = saved.note;
    else delete notes[String(column)];
    if (Object.keys(notes).length) state.cellNotes.set(String(row), notes);
    else state.cellNotes.delete(String(row));
    renderGrid();
    if (String(state.selected) === String(row)) {
      await showDetails(state.rows.find(item => String(item[0]) === String(row)) || null);
    }
    say(note.trim() ? "Cell note saved" : "Cell note removed");
  } catch (error) {
    say(error.message, true);
  }
}

function valueOfActiveCell() {
  const column = contextColumnIndex();
  const row = selectedRowValues();
  return column === null || !row ? "" : String(row[column + 1] ?? "");
}

async function searchValueEverywhere() {
  const value = valueOfActiveCell();
  if (!value) { say("Right-click a cell with a value first", true); return; }
  openReviewSearch("case", value);
  await runGlobalSearch();
}

async function correlateValue() {
  const value = valueOfActiveCell();
  const column = contextColumnIndex();
  if (!value) { say("Right-click a cell with a value first", true); return; }
  const name = String(state.columns[column + 1] || "").toLowerCase().replace(/[^a-z0-9]/g, "");
  const kind = /user|account/.test(name) ? "user" : /ip(address)?$|sourceip|destinationip/.test(name) ? "ip"
    : /path|filename/.test(name) ? "path" : /sha|md5|hash/.test(name) ? "hash" : "text";
  showTab("timeline");
  $("timeline-kind").value = kind;
  $("timeline-search").value = value;
  timelineState.kind = kind;
  timelineState.text = value;
  // The desktop compares the whole value when the field is an identity, an address, a path or a hash.
  $("timeline-exact").checked = kind !== "text";
  await loadTimeline(true);
  say(`Correlating ${value} across the case`);
}

function filterFromCell(operator) {
  const column = contextColumnIndex();
  if (column === null) { say("Right-click a cell first", true); return; }
  const row = selectedRowValues();
  const value = row ? String(row[column + 1] ?? "") : "";
  // The desktop appends: excluding two values of one column keeps both exclusions. The same
  // condition twice is one condition.
  const same = (item) => item.column === column && item.operator === operator && String(item.value || "") === value;
  if ((operator === "empty" || operator === "not_empty" || value !== "") && !state.filters.some(same)) {
    state.filters.push({ column, operator, value });
  }
  const input = document.querySelector(`input[data-filter="${column}"]`);
  if (input) input.value = value;
  filterHistory.column(column);
  say(`${operator === "ne" ? "Excluding" : "Filtering on"} ${state.columns[column + 1]} ${operator === "ne" ? "≠" : "="} ${value || "(empty)"}`);
}

function sortFromCell(descending) {
  const column = contextColumnIndex();
  if (column === null) { say("Right-click a cell first", true); return; }
  state.multiSort = [];
  state.sort = column;
  state.descending = Boolean(descending);
  loadRows(true);
  say(`Sorted by ${state.columns[column + 1]} ${descending ? "descending" : "ascending"}`);
}

function groupFromCell() {
  const column = contextColumnIndex();
  if (column === null) { say("Right-click a cell first", true); return; }
  if (state.groups.includes(column)) { say("This column is already grouped", true); return; }
  state.groupBranches.clear();
  state.groups.push(column);
  state.interval = "";
  state.path = [];
  renderGroupBar();
  loadRows(true);
}

function pinFromCell(side = "left") {
  const column = contextColumnIndex();
  if (column === null) { say("Right-click a cell first", true); return; }
  const pinned = side === "left" ? state.pinned : state.pinnedRight;
  setColumnPin(column, side, !pinned.has(column));
}

function setColumnPin(column, side, pinned) {
  const set = side === "left" ? state.pinned : state.pinnedRight;
  const other = side === "left" ? state.pinnedRight : state.pinned;
  if (pinned) { set.add(column); other.delete(column); } else set.delete(column);
  saveLayoutSoon();
  renderGrid();
  say(`${pinned ? `Pinned to the ${side}` : "Unpinned"} ${state.columns[column + 1]}`);
}

function hideFromCell(caseWide = false) {
  const column = contextColumnIndex();
  if (column === null) { say("Right-click a cell first", true); return; }
  return caseWide ? setCaseColumnVisibility(state.columns[column + 1], true) : hideGridColumn(column);
}

let caseColumnWrite = Promise.resolve();

async function setCaseColumnVisibility(column, hidden) {
  const id = state.openCase?.id;
  if (!id || !column) return false;
  const write = caseColumnWrite.then(() => apiPatch(`/api/cases/${id}/column-visibility`, {column, hidden}));
  caseColumnWrite = write.catch(() => {});
  try {
    const result = await write;
    if (state.openCase?.id !== id) return false;
    state.openCase.hidden_columns = result.hidden_columns;
    resolveCaseHiddenColumns();
    applyCachedEmptyColumns();
    renderGrid(false, false);
    if ($("columns-modal").classList.contains("show")) openColumnManager();
    say(`${column} ${hidden ? "hidden" : "restored"} in this case.`);
    return true;
  } catch (error) {
    if (state.openCase?.id === id) say(error.message, true);
    return false;
  }
}

function hideGridColumn(column) {
  const index = column + 1; // Layout indexes include the row number.
  if (!Number.isInteger(column) || column < 0 || index >= state.columns.length) return;
  state.hidden.add(index);
  state.hiddenEmpty.delete(index);
  shownEmptyColumns().delete(index);
  saveLayoutSoon();
  renderGrid();
  say(`${state.columns[index]} hidden. Use Hidden columns to restore it.`);
}

function showCellJson() {
  const row = selectedRowValues();
  if (!row) { say("Select a row first", true); return; }
  const column = contextCell === null ? 0 : Number(contextCell);
  showFullCell(state.columns[column + 1] || `column ${column + 1}`, row[column + 1]);
}

function showFullCell(name, value) {
  $("cell-modal-title").textContent = name;
  $("cell-full").value = String(value ?? "");
  $("cell-modal").classList.add("show");
}

async function ruleFromCell() {
  const row = selectedRowValues();
  if (!row) { say("Select a row first", true); return; }
  const column = Number(contextCell || 0);
  const value = String(row[column + 1] ?? "");
  if (!value) { say("This cell is empty", true); return; }
  const source = gridSourceKey();
  if (!await loadRules(false) || gridSourceKey() !== source) {
    if (gridSourceKey() === source) say("The saved colour rules could not be read.", true);
    return;
  }
  rulesCache.push({ column, operator: "eq", value, background: "#ffe08a", foreground: "#202020",
                    bold: false, enabled: true });
  try {
    await persistRules();
    say(`Colour rule added for ${state.columns[column + 1]} = ${value}`);
  } catch (error) {
    rulesCache.pop();
    say(error.message, true);
  }
}

/* ---------- attack graph ---------- */

/* A node the data does not carry: the desktop's "Nœud libre…". */
function openGraphNode() {
  if (!state.openCase) { say("Open a case first", true); return; }
  $("graph-node-label").value = "";
  $("graph-node-tags").value = "";
  $("graph-node-modal").classList.add("show");
  $("graph-node-label").focus();
}

async function saveGraphNode() {
  const label = $("graph-node-label").value.trim();
  if (!label) { say("Give the node a name first", true); return; }
  try {
    const payload = await apiPost(`/api/cases/${state.openCase.id}/graph/nodes`,
      { label, tags: $("graph-node-tags").value });
    closeModals();
    say(`Node added: ${payload.label}${payload.tags.length ? " — " + payload.tags.join(", ") : ""}`);
    await buildGraph();
  } catch (error) {
    say(error.message, true);
  }
}

async function buildGraph() {
  if (!state.openCase) { say("Open a case first", true); return; }
  const revision = ++graphReadRevision;
  const scope = $("graph-scope").value;
  const correlations = scope === "correlations";
  $("graph-view").dataset.graphScope = scope;
  $("correlation-workspace").hidden = !correlations;
  $("analyst-workspace").hidden = scope !== "analyst";
  if (scope === "analyst") {
    $("graph-heading").textContent = "My graphs";
    $("graph-description").textContent = "Map your interpretation of the case. Drag nodes or move a focused node with the arrow keys.";
    await analystGraphs.open();
    return;
  }
  if (correlations) {
    $("graph-heading").textContent = "Evidence correlations";
    $("graph-description").textContent = "Choose a relationship to see which source rows support it. Use Entities to narrow the list.";
    await correlationGraph.load();
    return;
  }
  const tagged = scope === "tagged";
  $("graph-heading").textContent = tagged ? "Tagged rows" : "Attack graph";
  $("graph-description").textContent = tagged
    ? "Links show successive tagged rows on the same machine within 30 minutes. Select a card to open its source."
    : "Hosts, observed techniques and tracked indicators, ordered along the attack chain. Click anything to see what it rests on: the exact lines it was read from.";
  for (const id of ["graph-level", "graph-tag-filter", "graph-node", "graph-navigator"]) $(id).hidden = tagged;
  for (const id of ["graph-row-tag", "graph-page-prev", "graph-page-next"]) $(id).hidden = !tagged;
  if (tagged || graphPayload.scope === "tagged") {
    graphSelection = null;
    renderGraph({ scope: "loading", nodes: [], edges: [] });
  }
  $("graph-page-prev").disabled = true;
  $("graph-page-next").disabled = true;
  $("graph-summary").textContent = "Building…";
  try {
    const payload = await api(graphPath());
    if (graphReadRevision !== revision) return;
    if (payload.empty) {
      // Nothing to draw yet: say what to do, as a hint rather than an error.
      renderGraph({ nodes: [], edges: [] });
      $("graph-summary").textContent = payload.message;
      return;
    }
    renderGraph(payload);
  } catch (error) {
    if (graphReadRevision !== revision) return;
    $("graph-summary").textContent = error.message;
    say(error.message, true);
  }
}

function graphPath() {
  const base = `/api/cases/${state.openCase.id}`;
  if ($("graph-scope").value === "attack") return `${base}/graph`;
  const params = new URLSearchParams({ tag: $("graph-row-tag").value, offset: graphTaggedOffset });
  return `${base}/tracking/graph?${params}`;
}

/* The graph is laid out and drawn in the window (see renderGraph); a zoom scales the whole
   stage, edges and cards together, and Recentre puts it back to 1. */
let graphScale = 1;
let graphFit = 1; // the scale that shows the whole chain in the window: Recentre goes back to it

function graphZoom(factor) {
  const stage = $("graph-stage");
  if (!stage || !$("graph-nodes").children.length) { say("Build the graph first", true); return; }
  graphScale = Math.max(0.4, Math.min(3, graphScale * factor));
  stage.style.transform = `scale(${graphScale})`;
  $("graph-summary").textContent = `Zoom ${Math.round(graphScale * 100)} %`;
}

function graphReset() {
  graphScale = graphFit;
  const stage = $("graph-stage");
  if (stage) stage.style.transform = graphFit === 1 ? "" : `scale(${graphFit})`;
  const wrap = $("graph-wrap");
  if (wrap) wrap.scrollTo({ left: 0, top: 0 });
  if ($("graph-nodes").children.length) renderGraphSummary(graphVisible(graphPayload), graphPayload.tags_omitted);
  say("Graph recentred");
}

function exportGraphPng() {
  if (!state.openCase) { say("Open a case first", true); return; }
  const caseId = state.openCase.id;
  try {
    const payload = graphVisible(graphPayload);
    if (!(payload.nodes || []).length) { say("The graph is empty", true); return; }
    const tagged = payload.scope === "tagged";
    const layout = graphLayout(payload);
    const canvas = document.createElement("canvas");
    const scale = 2;
    canvas.width = layout.width * scale;
    canvas.height = (layout.height + 28) * scale;
    const context = canvas.getContext("2d");
    context.scale(scale, scale);
    context.fillStyle = "#ffffff";
    context.fillRect(0, 0, layout.width, layout.height + 28);
    context.textBaseline = "alphabetic";
    context.font = "600 10px 'Segoe UI', Arial, sans-serif";
    context.fillStyle = "#6b7a8a";
    for (const column of layout.columns) context.fillText(column.title.toUpperCase(), column.x, 18);
    for (const edge of layout.edges) {
      context.beginPath();
      context.moveTo(edge.x1, edge.y1);
      context.bezierCurveTo(edge.cx1, edge.y1, edge.cx2, edge.y2, edge.x2, edge.y2);
      context.strokeStyle = "#9aa9ba";
      context.lineWidth = edge.width;
      context.stroke();
      if (tagged) {
        const rear = edge.x2 - Math.sign(edge.x2 - edge.cx2) * 7;
        context.beginPath();
        context.moveTo(edge.x2, edge.y2);
        context.lineTo(rear, edge.y2 - 3.5);
        context.lineTo(rear, edge.y2 + 3.5);
        context.closePath();
        context.fillStyle = "#9aa9ba";
        context.fill();
        if (edge.badgeLeader) {
          context.beginPath();
          context.moveTo(edge.badgeLeader.x, edge.badgeLeader.y);
          context.lineTo(edge.bx, edge.by);
          context.stroke();
        }
      }
    }
    for (const node of layout.nodes) {
      context.fillStyle = "#ffffff";
      context.strokeStyle = "#b5b5b5";
      context.lineWidth = 1;
      context.beginPath();
      context.roundRect(node.x, node.y, GRAPH_CARD_W, GRAPH_CARD_H, 7);
      context.fill();
      context.stroke();
      context.fillStyle = node.colour;
      context.fillRect(node.x, node.y + 1, 6, GRAPH_CARD_H - 2);
      context.fillStyle = "#6b7a8a";
      context.font = "9px 'Segoe UI', Arial, sans-serif";
      context.fillText(graphKindLabel(node).toUpperCase(), node.x + 14, node.y + 15, GRAPH_CARD_W - 22);
      context.fillStyle = "#202020";
      context.font = "600 12px 'Segoe UI', Arial, sans-serif";
      context.fillText(String(node.label || "").slice(0, 30), node.x + 14, node.y + 31);
      context.fillStyle = "#6b7a8a";
      context.font = "10.5px 'Segoe UI', Arial, sans-serif";
      context.fillText(graphMeta(node).slice(0, 38), node.x + 14, node.y + 46);
    }
    if (tagged) {
      context.font = "10px 'Segoe UI', Arial, sans-serif";
      context.textAlign = "center";
      for (const edge of layout.edges) {
        const width = 12 + 6 * edge.label.length;
        context.beginPath();
        context.roundRect(edge.bx - width / 2, edge.by - 9, width, 18, 9);
        context.fillStyle = "#ffffff";
        context.strokeStyle = "#9aa9ba";
        context.fill();
        context.stroke();
        context.fillStyle = "#435264";
        context.fillText(edge.label, edge.bx, edge.by + 3.5);
      }
      context.textAlign = "start";
    }
    context.fillStyle = "#6b7a8a";
    context.font = "10px 'Segoe UI', Arial, sans-serif";
    const caption = tagged
      ? `Kogarasu · Tagged rows ${payload.offset + 1}–${payload.offset + payload.nodes.length} of ${payload.total}`
      : `Kogarasu — ${state.openCase.name || "case"} — open the graph to inspect the evidence behind each node.`;
    context.fillText(caption,
      GRAPH_LEFT, layout.height + 14);
    canvas.toBlob((blob) => {
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      const suffix = tagged ? "-tagged" : "";
      link.download = `fireblade-graph-${caseId.slice(0, 8)}${suffix}.png`;
      link.click();
      URL.revokeObjectURL(url);
      say("Graph exported as PNG");
    }, "image/png");
  } catch (error) {
    say(error.message, true);
  }
}

async function exportNavigator() {
  if (!state.openCase) { say("Open a case first", true); return; }
  if ($("graph-scope").value === "tagged") return;
  try {
    const payload = await api(`/api/cases/${state.openCase.id}/graph?navigator=true`);
    const blob = new Blob([JSON.stringify(payload.layer, null, 2)], { type: "application/json" });
    const link = window.document.createElement("a");
    link.href = URL.createObjectURL(blob);
    link.download = `fireblade-attack-layer-${state.openCase.id.slice(0, 8)}.json`;
    link.click();
    URL.revokeObjectURL(link.href);
    say(`ATT&CK Navigator layer: ${payload.techniques} technique(s), ${Math.round(payload.bytes / 1024)} kB`);
  } catch (error) {
    say(error.message, true);
  }
}

let graphPayload = { nodes: [], edges: [] };
let graphSelection = null;
let graphReadRevision = 0;
let graphTaggedOffset = 0;

function resetGraph(preserveAnalyst = false) {
  graphReadRevision += 1;
  graphSelection = null;
  graphTaggedOffset = 0;
  correlationGraph.reset();
  const keepDraft = preserveAnalyst && analystGraphs.hasDraftFor(state.openCase?.id);
  if (!keepDraft) analystGraphs.reset();
  const scope = keepDraft && $("graph-scope").value === "analyst" ? "analyst" : "attack";
  $("analyst-workspace").hidden = scope !== "analyst";
  $("graph-view").dataset.graphScope = scope;
  $("correlation-workspace").hidden = true;
  $("graph-scope").value = scope;
  $("graph-tag-filter").value = "";
  $("graph-row-tag").replaceChildren(new Option("All tagged rows", ""));
  renderGraph({ nodes: [], edges: [] });
  $("graph-summary").textContent = "";
}

const GRAPH_CARD_W = 216;
const GRAPH_CARD_H = 58;
const GRAPH_GAP_X = 70;
const GRAPH_GAP_Y = 14;
const GRAPH_TOP = 34;
const GRAPH_LEFT = 24;
const GRAPH_KIND = { host: "Host", account: "Account", technique: "Technique", stage: "Tactic", ioc: "Indicator", custom: "Free node", tag: "Saved tag", observation: "Tagged row" };
const GRAPH_COLOUR = { host: "#4c9a5e", account: "#4c9a5e", technique: "#d28a3c", stage: "#7b6cc4", ioc: "#c4506e", custom: "#6f7f90", tag: "#6a49b2", observation: "#6a49b2" };

/* "Which levels of the chain to show": hosts, techniques or indicators; free nodes always stay. */
function graphVisible(payload) {
  if (payload.scope === "tagged") return payload;
  const level = $("graph-level").value;
  const tag = $("graph-tag-filter").value;
  if (!level && !tag) return payload;
  const related = new Set([tag]);
  for (const edge of payload.edges) {
    if (edge.source === tag) related.add(edge.target);
    if (edge.target === tag) related.add(edge.source);
  }
  const nodes = payload.nodes.filter(node => (!tag || related.has(node.id))
    && (!level || node.kind === level || !["host", "technique", "ioc"].includes(node.kind)));
  const kept = new Set(nodes.map((node) => node.id));
  return { ...payload, nodes, edges: payload.edges.filter((edge) => kept.has(edge.source) && kept.has(edge.target)) };
}

function graphKindLabel(node) {
  const base = GRAPH_KIND[node.kind] || "Node";
  if (node.kind === "observation" && node.machine) return `${base} · ${node.machine}`;
  return node.kind === "technique" && node.code ? `${base} ${node.code}` : (node.kind === "ioc" && node.code ? `${base} · ${node.code}` : base);
}

function graphMeta(node) {
  if (node.kind === "tag") return `${node.records} marked record(s)`;
  if (node.kind === "observation") return [graphMoment(node.time) || "Undated", ...node.tags].join(" · ");
  const labels = (node.tags || []).join(" · ");
  if (labels) return labels;
  const alerts = Number(node.alerts || 0);
  if (alerts) return `${alerts} alert(s)${node.level ? " · " + node.level : ""}`;
  if (node.kind === "ioc") return node.level ? `status ${node.level}` : "tracked indicator";
  return node.auto === false ? "declared by you" : "no alert";
}

function graphNodeColour(node) {
  return node.level && node.alerts ? findingLevelColour(node.level) : (GRAPH_COLOUR[node.kind] || "#6f7f90");
}

/* Columns along the chain: indicators, hosts and accounts, then one column per tactic with its
   techniques under it, then what the analyst added by hand. Deterministic: the same data gives
   the same picture, which is what makes a screenshot in a report reproducible. */
function graphLayout(payload) {
  const nodes = payload.nodes || [];
  const rank = (node) => [-(Number(node.alerts) || 0), String(node.label || "")];
  const order = (a, b) => (rank(a)[0] - rank(b)[0]) || rank(a)[1].localeCompare(rank(b)[1]);
  const stageOf = new Map();
  for (const edge of payload.edges || []) {
    if (edge.label === "tactic") stageOf.set(edge.source, edge.target);
  }
  const columns = [];
  const add = (title, members) => { if (members.length) columns.push({ title, members }); };
  add("Tagged rows", nodes.filter(node => node.kind === "observation"));
  add("Saved tags and row marks", nodes.filter(node => node.kind === "tag").sort(order));
  add("Indicators", nodes.filter((node) => node.kind === "ioc").sort(order));
  add("Hosts and accounts", nodes.filter((node) => node.kind === "host" || node.kind === "account").sort(order));
  const stages = nodes.filter((node) => node.kind === "stage").sort((a, b) => (a.order ?? 99) - (b.order ?? 99));
  for (const stage of stages) {
    const techniques = nodes.filter((node) => node.kind === "technique" && stageOf.get(node.id) === stage.id).sort(order);
    add("ATT&CK tactic", [stage, ...techniques]);
  }
  const placed = new Set(columns.flatMap((column) => column.members.map((node) => node.id)));
  add("Technique without tactic", nodes.filter((node) => node.kind === "technique" && !placed.has(node.id)).sort(order));
  add("Added by hand", nodes.filter((node) => !placed.has(node.id) && !["technique", "ioc", "host", "account", "stage", "tag", "observation"].includes(node.kind)).sort(order));
  const where = new Map();
  columns.forEach((column, index) => {
    column.x = GRAPH_LEFT + index * (GRAPH_CARD_W + GRAPH_GAP_X);
    column.members.forEach((node, row) => {
      where.set(node.id, { ...node, x: column.x, y: GRAPH_TOP + row * (GRAPH_CARD_H + GRAPH_GAP_Y), colour: graphNodeColour(node) });
    });
  });
  const placedNodes = [...where.values()];
  const edges = [];
  const taken = []; // the badges already placed
  const rightEdge = (columns.at(-1)?.x ?? GRAPH_LEFT) + GRAPH_CARD_W;
  const rows = Math.max(1, ...columns.map((column) => column.members.length));
  let width = rightEdge + GRAPH_LEFT;
  let height = GRAPH_TOP + rows * (GRAPH_CARD_H + GRAPH_GAP_Y) + 20;
  for (const edge of payload.edges || []) {
    if (edge.label === "tactic") continue; // a technique sits in the column of its tactic
    const a = where.get(edge.source);
    const b = where.get(edge.target);
    if (!a || !b || a === b) continue;
    const sameLane = a.x === b.x && a.kind === "observation" && b.kind === "observation";
    const forward = a.x < b.x;
    const x1 = forward || sameLane ? a.x + GRAPH_CARD_W : a.x;
    const x2 = forward ? b.x : b.x + GRAPH_CARD_W;
    const y1 = a.y + GRAPH_CARD_H / 2;
    const y2 = b.y + GRAPH_CARD_H / 2;
    const pull = sameLane ? GRAPH_GAP_X : Math.max(40, Math.abs(x2 - x1) / 2);
    const cx1 = x1 + (forward || sameLane ? pull : -pull);
    const cx2 = x2 - (forward ? pull : -pull);
    if (sameLane) width = Math.max(width, x1 + pull + GRAPH_LEFT);
    const mix = (t, a0, a1, a2, a3) => (1 - t) ** 3 * a0 + 3 * (1 - t) ** 2 * t * a1 + 3 * (1 - t) * t ** 2 * a2 + t ** 3 * a3;
    // The badge sits in the gap beside a card, where no card can hide it, at the first spot no other badge holds.
    const labelWidth = (edge.alerts ? String(edge.alerts) : (edge.label === "observed on" ? "on" : (edge.label || ""))).length * 6 + 14;
    const sourceGap = (x) => (forward || sameLane ? x > x1 + labelWidth / 2 && x < x1 + GRAPH_GAP_X - labelWidth / 2 : x < x1 - labelWidth / 2 && x > x1 - GRAPH_GAP_X + labelWidth / 2);
    const targetGap = (x) => (forward ? x < x2 - labelWidth / 2 && x > x2 - GRAPH_GAP_X + labelWidth / 2 : x > x2 + labelWidth / 2 && x < x2 + GRAPH_GAP_X - labelWidth / 2);
    const overlapsBadge = (x, y) => taken.some(box =>
      Math.abs(box.x - x) < (box.w + labelWidth) / 2 + 2 && Math.abs(box.y - y) < 20);
    let spot = null;
    let anchor = null;
    if (sameLane) {
      const x = mix(0.5, x1, cx1, cx2, x2);
      const y = (y1 + y2) / 2;
      anchor = { x, y };
      if (!overlapsBadge(x, y)) spot = anchor;
    }
    for (let t = 0.01; t < 0.99 && !spot; t += 0.01) {
      const x = mix(t, x1, cx1, cx2, x2);
      const y = mix(t, y1, y1, y2, y2);
      if (!sourceGap(x) && !targetGap(x)) continue;
      anchor ??= { x, y };
      if (overlapsBadge(x, y)) continue;
      spot = { x, y };
    }
    let badgeLeader = null;
    if (!spot) {
      // When the curve is crowded, keep its badge clickable in the source-side
      // gap and connect it to the original curve with a short leader.
      badgeLeader = anchor || { x: mix(0.5, x1, cx1, cx2, x2), y: (y1 + y2) / 2 };
      const gap = forward || a.x === b.x ? a.x + GRAPH_CARD_W : a.x - GRAPH_GAP_X;
      const x = labelWidth < GRAPH_GAP_X ? gap + GRAPH_GAP_X / 2 : rightEdge + labelWidth / 2 + 4;
      let y = badgeLeader.y;
      while (overlapsBadge(x, y)) y += 20;
      width = Math.max(width, x + labelWidth / 2 + 4);
      height = Math.max(height, y + 14);
      spot = { x, y };
    }
    taken.push({ x: spot.x, y: spot.y, w: labelWidth });
    edges.push({
      ...edge, x1, y1, x2, y2, cx1, cx2, bx: spot.x, by: spot.y, badgeLeader,
      width: 1.2 + Math.min(4, Math.log2(1 + (Number(edge.alerts) || 0))),
    });
  }
  return { nodes: placedNodes, edges, columns, width, height };
}

function renderGraph(whole) {
  graphPayload = whole;
  if (whole.scope === "tagged") {
    const selector = $("graph-row-tag");
    const tag = selector.value;
    selector.replaceChildren(new Option("All tagged rows", ""), ...whole.tags.map(label => new Option(label, label)));
    // Keep an active filter if editing the last row removes its tag from the catalogue.
    if (tag && !whole.tags.includes(tag)) selector.add(new Option(tag, tag));
    selector.value = tag;
    graphTaggedOffset = whole.offset;
    $("graph-page-prev").disabled = whole.offset === 0;
    $("graph-page-next").disabled = whole.offset + whole.page_size >= whole.total;
  } else if (!whole.scope) {
    const tags = $("graph-tag-filter");
    const selectedTag = tags.value;
    const nodesWithTags = whole.nodes.filter(node => node.kind === "tag");
    tags.replaceChildren(new Option("All saved tags", ""), ...nodesWithTags.map(node => new Option(node.label, node.id)));
    tags.value = nodesWithTags.some(node => node.id === selectedTag) ? selectedTag : "";
    tags.disabled = !nodesWithTags.length;
  }
  const payload = graphVisible(whole);
  const layout = graphLayout(payload);
  const width = Math.max(layout.width, 420);
  const height = Math.max(layout.height, 220);
  const stage = $("graph-stage");
  stage.style.width = width + "px";
  stage.style.height = height + "px";
  $("graph-nodes").style.width = width + "px";
  $("graph-nodes").style.height = height + "px";
  $("graph-nodes").innerHTML = layout.nodes.map((node) =>
    `<div class="gnode ${escapeHtml(node.kind)}" data-node="${escapeHtml(node.id)}" tabindex="0" role="button"
       style="left:${node.x}px;top:${node.y}px;width:${GRAPH_CARD_W}px;--gcolor:${node.colour}"
       title="${escapeHtml(node.label)} — click to see what it rests on">
       <span class="gkind">${escapeHtml(graphKindLabel(node))}</span>
       <span class="gtitle">${escapeHtml(node.label)}</span>
       <span class="gmeta">${escapeHtml(graphMeta(node))}</span></div>`).join("");
  const svg = $("graph-edges");
  svg.setAttribute("width", width);
  svg.setAttribute("height", height);
  svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
  const heads = layout.columns.map((column) =>
    `<text class="gcol" x="${column.x}" y="20">${escapeHtml(column.title)}</text>`).join("");
  const labelOf = (edge) => (edge.alerts ? String(edge.alerts) : (edge.label === "observed on" ? "on" : (edge.label || "")));
  const lines = layout.edges.map((edge) => {
    const d = `M${edge.x1},${edge.y1} C${edge.cx1},${edge.y1} ${edge.cx2},${edge.y2} ${edge.x2},${edge.y2}`;
    const leader = edge.badgeLeader;
    return `<g class="gedge" data-edge="${escapeHtml(edge.id)}" data-from="${escapeHtml(edge.source)}" data-to="${escapeHtml(edge.target)}">
      <path class="line" d="${d}" stroke-width="${edge.width}" marker-end="url(#garrow)"/>
      ${leader ? `<path class="line badge-leader" d="M${leader.x},${leader.y} L${edge.bx},${edge.by}"/>` : ""}
      <path class="hit" d="${d}"><title>${escapeHtml(edge.evidence ? edge.evidence.what : edge.label)} — click for the evidence</title></path></g>`;
  }).join("");
  // The badges are drawn last, above every link, so a link never hides the badge of another.
  const pills = layout.edges.map((edge) => {
    const label = labelOf(edge);
    return label ? `<g class="gpill" data-edge="${escapeHtml(edge.id)}" data-from="${escapeHtml(edge.source)}" data-to="${escapeHtml(edge.target)}">
      <rect x="${edge.bx - (6 + 3 * label.length)}" y="${edge.by - 9}" width="${12 + 6 * label.length}" height="18" rx="9"/>
      <text x="${edge.bx}" y="${edge.by + 3.5}" text-anchor="middle">${escapeHtml(label)}</text>
      <title>${escapeHtml(edge.evidence ? edge.evidence.what : label)} — click for the evidence</title></g>` : "";
  }).join("");
  svg.innerHTML = `<defs><marker id="garrow" markerWidth="7" markerHeight="7" refX="6" refY="3.5" orient="auto">
    <path d="M0,0 L7,3.5 L0,7 z" fill="#9aa9ba"/></marker></defs>${heads}${lines}${pills}`;

  renderGraphSummary(payload, whole.tags_omitted);
  $("graph-legend").innerHTML = payload.nodes.length && payload.scope !== "tagged"
    ? graphLegendItems() + '<span class="gnote">Click a card or a link: its evidence opens, with the exact lines it rests on. The colour bar is the worst alert level; the badge on a link is its alert count.</span>' : "";
  const known = graphSelection && (graphSelection.type === "node"
    ? payload.nodes.some((node) => node.id === graphSelection.id)
    : payload.edges.some((edge) => edge.id === graphSelection.id));
  if (!known) graphSelection = null;
  const room = $("graph-wrap").clientWidth;
  graphFit = room && width > room ? Math.max(0.7, (room - 8) / width) : 1;
  graphScale = graphFit;
  stage.style.transform = graphFit === 1 ? "" : `scale(${graphFit})`;
  graphHighlight();
  renderGraphEvidence();
}

function renderGraphSummary(payload, tagsOmitted) {
  if (payload.scope === "tagged") {
    $("graph-summary").textContent = payload.nodes.length
      ? `Rows ${payload.offset + 1}–${payload.offset + payload.nodes.length} of ${payload.total} · ${payload.edges.length} link(s) on this page`
      : payload.message;
    return;
  }
  const kinds = {};
  for (const node of payload.nodes) kinds[node.kind] = (kinds[node.kind] || 0) + 1;
  $("graph-summary").textContent = `${payload.nodes.length} node(s), ${payload.edges.length} edge(s) — ` +
    Object.entries(kinds).map(([kind, count]) => `${count} ${kind}`).join(", ")
    + (tagsOmitted ? ` · ${tagsOmitted} additional tags beyond the graph limit` : "");
}

/* The selection lights its own links and dims the rest, so the chain around one claim reads at a glance. */
function graphHighlight() {
  const nodes = [...$("graph-nodes").children];
  const edges = [...$("graph-edges").querySelectorAll(".gedge, .gpill")];
  const chosen = graphSelection;
  const near = new Set();
  for (const edge of edges) {
    const mine = chosen && ((chosen.type === "edge" && edge.dataset.edge === chosen.id)
      || (chosen.type === "node" && (edge.dataset.from === chosen.id || edge.dataset.to === chosen.id)));
    edge.classList.toggle("hot", Boolean(mine));
    edge.classList.toggle("selected", Boolean(chosen && chosen.type === "edge" && edge.dataset.edge === chosen.id));
    edge.classList.toggle("dim", Boolean(chosen && !mine));
    if (mine) { near.add(edge.dataset.from); near.add(edge.dataset.to); }
  }
  for (const node of nodes) {
    const id = node.dataset.node;
    node.classList.toggle("selected", Boolean(chosen && chosen.type === "node" && chosen.id === id));
    node.classList.toggle("dim", Boolean(chosen && chosen.id !== id && !near.has(id)));
  }
}

function graphSelect(type, id) {
  graphSelection = graphSelection && graphSelection.type === type && graphSelection.id === id ? null : { type, id };
  graphHighlight();
  renderGraphEvidence();
  if (graphSelection && graphSelection.type === "node") graphReveal(graphSelection.id);
}

/* The evidence drawer covers the right of the picture: a card it would hide is scrolled into the clear part. */
function graphReveal(id) {
  const wrap = $("graph-wrap");
  const card = [...$("graph-nodes").children].find((node) => node.dataset.node === id);
  if (!card || !wrap) return;
  const box = card.getBoundingClientRect();
  const view = wrap.getBoundingClientRect();
  const clear = view.right - Math.min(410, view.width * 0.88) - 12;
  if (box.right > clear) wrap.scrollLeft += box.right - clear;
  if (box.left < view.left) wrap.scrollLeft -= view.left - box.left + 12;
}

function graphMoment(value) {
  return caseTime(value);
}

function graphLegendItems() {
  const kinds = [["host", "Host or account"], ["technique", "ATT&CK technique"], ["stage", "ATT&CK tactic"], ["ioc", "Tracked indicator"], ["custom", "Free node"], ["tag", "Saved tag or mark"]];
  return kinds.map(([kind, label]) => `<span style="--gcolor:${GRAPH_COLOUR[kind]}"><i></i>${label}</span>`).join("");
}

function graphItemHtml(item, analysis) {
  if (item.analysis !== undefined) analysis = item.analysis;
  const rows = (item.rows || []).map((row) => analysis !== null && analysis !== undefined
    ? `<button class="btn" data-act="graph-line" data-analysis="${analysis}" data-row="${row}"
         data-path="${escapeHtml(item.recorded_path || "")}"
         title="Show this line exactly as the detection engine wrote it">row ${row}</button>`
    : `<span class="gm">line ${row}</span>`).join("");
  const more = item.rows_total > (item.rows || []).length
    ? `<span class="gm">… ${item.rows_total - item.rows.length} more row(s) in the grid</span>` : "";
  const when = item.start ? `${graphMoment(item.start)}${item.end && item.end !== item.start ? " → " + graphMoment(item.end) : ""}` : "";
  return `<div class="gitem" style="--gcolor:${findingLevelColour(item.level)}">
    <div class="gt">${escapeHtml(item.title)}</div>
    <div class="gm">${escapeHtml(item.level || "")} · ${escapeHtml(item.host || "")} · ${escapeHtml(item.channel || "")}
      ${item.event_ids && item.event_ids.length ? "· event " + escapeHtml(item.event_ids.join(", ")) : ""}
      · ${item.count} alert(s)${when ? " · " + escapeHtml(when) : ""}</div>
    <div class="gm">${item.source ? escapeHtml(item.source) + " · " : ""}${item.rule_id ? "rule " + escapeHtml(item.rule_id) : ""}${item.rule_file ? " · " + escapeHtml(item.rule_file) : ""}
      ${item.techniques ? " · " + escapeHtml(item.techniques) : ""}</div>
    <div class="grows">${rows}${more}
      ${analysis !== null && analysis !== undefined ? `<button class="btn gshow" data-act="graph-show"
        data-analysis="${analysis}" data-title="${escapeHtml(item.title)}" data-key="${escapeHtml(item.key || "")}"
        data-path="${escapeHtml(item.recorded_path || "")}" data-count="${item.count}"
        title="Open the exact alerts of this finding in the grid">Show in the grid</button>` : ""}</div>
    <div class="gslot"></div></div>`;
}

function renderGraphEvidence() {
  const box = $("graph-evidence");
  box.hidden = !graphSelection;
  if (!graphSelection) { box.innerHTML = ""; return; }
  const node = graphSelection.type === "node" ? graphPayload.nodes.find((item) => item.id === graphSelection.id) : null;
  const edge = graphSelection.type === "edge" ? graphPayload.edges.find((item) => item.id === graphSelection.id) : null;
  const entity = node || edge;
  if (!entity) { box.hidden = true; box.innerHTML = ""; return; }
  const evidence = entity.evidence || {};
  const analysis = graphPayload.source ? graphPayload.source.analysis : null;
  const names = new Map(graphPayload.nodes.map((item) => [item.id, item.label]));
  const title = node ? node.label : `${names.get(edge.source) || edge.source} → ${names.get(edge.target) || edge.target}`;
  const kind = node ? graphKindLabel(node) : `Link${edge.label ? " · " + edge.label : ""}`;
  const stats = [["alerts", evidence.alerts], ["rules", evidence.rules], ["machines", evidence.hosts]]
    .filter(([, value]) => value).map(([label, value]) => `<div><b>${value}</b>${label}</div>`).join("");
  const declared = evidence.declared
    ? `<h4>Recorded by the analyst</h4><div class="gdecl">${Object.entries(evidence.declared).map(([key, value]) =>
      `<div><span class="gm">${escapeHtml(key)}</span> ${escapeHtml(Array.isArray(value) ? value.join(", ") : String(value))}</div>`).join("")}</div>` : "";
  const items = (evidence.items || []).map((item) => graphItemHtml(item, analysis)).join("");
  const records = (evidence.records || []).map(item => `<div class="graph-record">
    ${item.event ? `<button class="btn" data-graph-observation="${escapeHtml(item.event)}">Open observation</button>` : ""}
    ${item.record ? `<button class="btn" data-graph-record="${escapeHtml(item.record)}" data-graph-record-line="${item.line}">Open source row</button>` : ""}
    ${item.unresolved ? '<p class="note">The original analysis could not be identified in this imported case.</p>' : ""}
    <b>${escapeHtml(item.description || "")}</b>
    <div class="note">${escapeHtml([item.machine, item.file, `row ${item.line}`].filter(Boolean).join(" · "))}</div>
    </div>`).join("");
  const span = evidence.first ? `<p class="gm">First alert ${escapeHtml(graphMoment(evidence.first))} · last ${escapeHtml(graphMoment(evidence.last))}</p>` : "";
  box.innerHTML = `<button class="gclose" data-act="graph-close" title="Close the evidence">✕</button><h3>${escapeHtml(title)}</h3>
    <p><span class="gk">${escapeHtml(kind)}</span>${evidence.level ? `<span class="gk" style="border-color:${findingLevelColour(evidence.level)}">worst: ${escapeHtml(evidence.level)}</span>` : ""}</p>
    <h4>What this is</h4><p>${escapeHtml(evidence.what || "")}</p>
    <h4>How Kogarasu got it</h4><p>${escapeHtml(evidence.how || "")}</p>
    ${stats ? `<div class="gstats">${stats}</div>` : ""}${span}${declared}
    ${records ? `<h4>${graphPayload.scope === "tagged" ? "Tagged source rows" : "Marked evidence"} · ${evidence.records.length} of ${evidence.records_total}</h4>${records}` : ""}
    ${items ? `<h4>Evidence — ${evidence.items_total} alert group(s)${evidence.items_total > evidence.items.length ? `, ${evidence.items.length} shown` : ""}</h4>${items}` : ""}`;
}

/* One row, exactly as the alert analysis holds it: every column the engine wrote. */
async function graphOpenLine(analysis, row, button) {
  const target = button && button.closest(".gitem") ? button.closest(".gitem").querySelector(".gslot") : null;
  if (!target || !state.openCase) return;
  const caseId = state.openCase.id;
  const panel = target.closest("#graph-evidence, #scenario-edges");
  panel.querySelectorAll(".gslot").forEach((slot) => { if (slot !== target) slot.innerHTML = ""; });
  target.innerHTML = '<div class="gm">Reading the row…</div>';
  try {
    const recordedPath = button.dataset.path;
    const payload = await readSourceProof(caseId, analysis, row, recordedPath);
    if (state.openCase?.id !== caseId || !target.isConnected) return;
    const lines = payload.columns.map((name, position) => [name, payload.values[position]])
      .filter(([, value]) => value !== null && value !== "");
    const hidden = payload.columns.length - lines.length;
    target.innerHTML = `<div class="gline"><header>${escapeHtml(payload.label)} — row ${payload.row_id}</header>
      <table>${lines.map(([name, value]) => `<tr><td>${escapeHtml(name)}</td><td>${escapeHtml(String(value))}</td></tr>`).join("")}</table>
      ${hidden ? `<div class="gm" style="padding:3px 8px">${hidden} empty column(s) not shown</div>` : ""}</div>`;
  } catch (error) {
    target.innerHTML = "";
    say(error.message, true);
  }
}

/* ---------- Hayabusa ---------- */

const hayabusaState = { runs: [] };

async function runHayabusa() {
  if (!state.openCase) { say("Open a case first", true); return; }
  const { id } = state.openCase;
  const revision = caseOpenRevision;
  const current = () => state.openCase?.id === id && caseOpenRevision === revision;
  const level = $("hayabusa-level").value;
  $("hayabusa-summary").textContent = "Running the detection engine — this can take a minute…";
  say("Hayabusa: running…");
  try {
    const payload = await runTask("detect", { min_level: level, summary_only: true }, "Hayabusa");
    if (!current()) return;
    const stopped = payload?.runs?.some((run) => run.status === "cancelled")
      || (!payload && $("status").textContent === "Hayabusa: stopped");
    if (stopped) {
      $("hayabusa-summary").textContent = "Detection stopped.";
      if (payload) say("Hayabusa: stopped");
      return;
    }
    if (!payload) return;
    hayabusaState.runs = payload.runs || [];
    const failed = hayabusaState.runs.filter((run) => run.status === "error");
    const runs = hayabusaState.runs.map((run) => {
      const collection = escapeHtml(run.collection);
      if (run.status === "error") return `${collection}: ${escapeHtml(run.error || "Detection failed")}`;
      const warnings = run.warnings || [];
      const diagnostics = warnings.length ? `<details><summary>${warnings.length} engine warning(s)</summary><ul>`
        + warnings.map(message => `<li>${escapeHtml(message)}</li>`).join("") + "</ul></details>" : "";
      return `${collection}: ${run.summary?.detections ?? 0} detection(s)` +
        (run.sources ? ` · <a href="#" class="lnk" data-sources="${collection}">export the sources</a>` : "") + diagnostics;
    }).join(" · ");
    $("hayabusa-summary").innerHTML = `${payload.total} finding(s) — ${runs}`;
    // The run adds its alert analysis to the case: refresh the tree without
    // leaving the findings the analyst just asked for.
    say("Hayabusa: loading findings…");
    const detail = await api(`/api/cases/${id}?include_headers=false`);
    if (!current()) return;
    detail.closed = state.openCase.closed;
    state.openCase = detail;
    renderTree();
    await loadFindings(true);
    if (!current()) return;
    say(failed.length ? `Hayabusa: ${failed.length} collection(s) failed` :
      `Hayabusa: ${payload.total} finding(s) at level ${level}+`, failed.length > 0);
  } catch (error) {
    if (!current()) return;
    $("hayabusa-summary").textContent = error.message;
    say(error.message, true);
  }
}

/* A finding is one identified burst in one stable source analysis. */
let findingActionRevision = 0;

async function showFindingInGrid(group) {
  const id = state.openCase?.id;
  const analysis = group.analysis;
  const recordedPath = group.recorded_path;
  if (!id || analysis == null || !group.key || !recordedPath) {
    say("The exact finding source is not available. Refresh findings first.", true);
    return;
  }
  const revision = caseOpenRevision, intent = ++findingActionRevision;
  const tab = $("doctabs").querySelector(".active")?.dataset.tab, navigation = treeNavigationRevision;
  const current = () => state.openCase?.id === id && caseOpenRevision === revision && findingActionRevision === intent;
  try {
    const scope = await apiPost(`/api/cases/${id}/analyses/${analysis}/finding-scope`,
      {key: group.key, recorded_path: recordedPath});
    if (!current() || treeNavigationRevision !== navigation || $("doctabs").querySelector(".active")?.dataset.tab !== tab) return;
    if (scope.recorded_path !== recordedPath || scope.count !== group.count || !scope.expression)
      throw new Error("This finding has changed. Refresh findings before opening it.");
    const entry = state.openCase.analyses.find(item => item.index === analysis && item.recorded_path === recordedPath);
    if (!entry) throw new Error("The source analysis has changed. Refresh the case.");
    rememberReviewPlace();
    showTab("analyses");
    state.analysis = analysis;
    resetAnalysisQuery();
    state.expression = scope.expression;
    renderTree();
    if (await loadRows(true) && current() && state.analysis === analysis)
      say(`${state.total} alert(s) of this rule — ${group.title}`);
  } catch (error) {
    if (current()) say(error.message, true);
  }
}

async function markFinding(group) {
  const id = state.openCase?.id;
  if (!id || group.analysis == null || !group.key || !group.recorded_path) {
    say("The exact finding source is not available. Refresh findings first.", true);
    return;
  }
  const revision = caseOpenRevision;
  try {
    const payload = await apiPost(`/api/cases/${id}/analyses/${group.analysis}/bookmark-finding`,
      {finding: {key: group.key, recorded_path: group.recorded_path}});
    const message = `${payload.marked} alert(s) marked` +
      (payload.matched > payload.marked ? ` of ${payload.matched}` : "");
    if (state.openCase?.id === id && revision === caseOpenRevision) {
      if (currentAnalysis()?.recorded_path === group.recorded_path) await refreshBookmarksView();
      say(message);
    } else rememberMessage(`${operationLabel(id)}: ${message}`);
  } catch (error) {
    if (state.openCase?.id === id && revision === caseOpenRevision) say(error.message, true);
  }
}

/* ---------- coverage and diagnostics ---------- */

const coverageState = { report: null, caseId: null, caseRevision: 0, revision: 0, note: "" };

function resetCoverage(note = "") {
  coverageState.revision++;
  coverageState.report = null;
  coverageState.caseId = state.openCase?.id ?? null;
  coverageState.caseRevision = caseOpenRevision;
  coverageState.note = note;
  $("coverage-summary").textContent = "";
  renderCoverage();
  return coverageState.revision;
}

function currentCoverage(caseId, revision) {
  return coverageState.revision === revision && state.openCase?.id === caseId &&
    coverageState.caseRevision === caseOpenRevision;
}

async function openCoverage() {
  const id = state.openCase?.id;
  if (!id) { say("Open a case first", true); return; }
  const revision = resetCoverage("Reading the last check kept with this case…");
  $("coverage-modal").classList.add("show");
  try {
    const payload = await api(`/api/cases/${encodeURIComponent(id)}/coverage?run=false`);
    if (!currentCoverage(id, revision)) return;
    if (!payload.report) {
      coverageState.note = 'No check kept yet: press "Check the coverage".';
      renderCoverage();
      return;
    }
    showCoverage(payload);
  } catch (error) {
    if (!currentCoverage(id, revision)) return;
    coverageState.note = `Could not read the coverage report: ${error.message}`;
    renderCoverage();
    say(error.message, true);
  }
}

function showCoverage(payload) {
  coverageState.caseId = state.openCase?.id;
  coverageState.caseRevision = caseOpenRevision;
  coverageState.report = payload.report || null;
  const counts = payload.report?.counts || {};
  $("coverage-summary").textContent = payload.report
    ? `${counts.error || 0} error(s), ${counts.warning || 0} to verify, ${counts.info || 0} information`
    : "";
  coverageState.note = payload.report
    ? `Checked on ${caseTime(payload.report.created)} — ${payload.report.expected_profile} profile.`
      + (payload.report.stale ? " This check is out of date. Rerun it before exporting the CSV." : "")
      + (payload.report.unavailable_destinations?.length
        ? ` Import storage unavailable: ${payload.report.unavailable_destinations.join(", ")}.` : "")
      + " An absence is a point to verify, never a proof that the machine had nothing."
    : "";
  renderCoverage();
}

function renderCoverage() {
  const report = coverageState.caseId === state.openCase?.id && coverageState.caseRevision === caseOpenRevision
    ? coverageState.report : null;
  for (const id of ["coverage-export-json", "coverage-export-csv", "coverage-level", "coverage-search"])
    $(id).disabled = !report;
  $("coverage-export-csv").disabled = !report || report.stale === true;
  const box = $("coverage-rows");
  $("coverage-note").textContent = coverageState.note;
  if (!report) {
    box.replaceChildren();
    return;
  }
  const level = $("coverage-level").value;
  const needle = $("coverage-search").value.trim().toLowerCase();
  const shown = (report.findings || []).filter((item) =>
    (!level || item.severity === level)
    && (!needle || `${item.stage} ${item.path} ${item.label} ${item.reason} ${item.code}`
      .toLowerCase().includes(needle)));
  box.innerHTML = shown.length
    ? shown.slice(0, 800).map((item) => `<tr class="sev-${escapeHtml(item.severity)}">
        <td>${escapeHtml(item.stage || "")}</td>
        <td>${escapeHtml(item.severity || "")}</td>
        <td title="${escapeHtml(item.path || "")}">${escapeHtml(item.label || String(item.path || "").split(/[\\/]/).pop())}</td>
        <td title="${escapeHtml(item.reason || "")}">${escapeHtml(item.reason || "")}</td>
        <td title="${escapeHtml(item.impact || "")}">${escapeHtml(item.impact || "")}</td>
        <td title="${escapeHtml(item.action || "")}">${escapeHtml(item.action || "")}</td></tr>`).join("")
    : '<tr><td colspan="6" class="cellnull">Nothing matches this filter.</td></tr>';
  if (shown.length > 800) {
    $("coverage-note").textContent += ` ${shown.length - 800} more finding(s): narrow the filter or export the report.`;
  }
}

async function exportCoverage(csv = false) {
  const { report, caseId, caseRevision } = coverageState;
  if (!report || caseId !== state.openCase?.id || caseRevision !== caseOpenRevision) { say("Read the coverage report first", true); return; }
  const params = new URLSearchParams({ created: report.created, csv: String(csv) });
  await downloadFrom(`/api/cases/${encodeURIComponent(caseId)}/coverage/export?${params}`);
}

let coverageTools = null;   // the families the analyst expects, when the plan was adjusted

async function openCoveragePlan() {
  const id = state.openCase?.id, revision = caseOpenRevision;
  if (!id) { say("Open a case first", true); return; }
  try {
    const plan = await api("/api/coverage-plan");
    if (state.openCase?.id !== id || revision !== caseOpenRevision || !$("coverage-modal").classList.contains("show")) return;
    const chosen = new Set(coverageTools || plan.profiles[$("coverage-profile").value] || []);
    $("coverage-plan-list").innerHTML = plan.families.map((name) =>
      `<label><input type="checkbox" data-family="${escapeHtml(name)}" ${chosen.has(name) ? "checked" : ""}> ${escapeHtml(name)}</label>`).join("");
    $("coverage-plan-modal").classList.add("show");
  } catch (error) {
    say(error.message, true);
  }
}

function applyCoveragePlan() {
  coverageTools = [...$("coverage-plan-list").querySelectorAll("input[data-family]")]
    .filter((box) => box.checked).map((box) => box.dataset.family);
  $("coverage-plan-modal").classList.remove("show");
  say(`Expected families adjusted: ${coverageTools.length} chosen — a missing one is a point to verify, not a proof of absence`);
}

async function runCoverage() {
  if (!state.openCase) { say("Open a case first", true); return; }
  const id = state.openCase.id;
  const dismissal = modalDismissRevision, task = {};
  const revision = resetCoverage("Checking…");
  say("Checking every analysis: this reads them again, it can take a while…");
  try {
    const payload = await runTask("coverage", {
      expected: $("coverage-profile").value,
      tools: coverageTools,
      verify_hashes: $("coverage-hashes").checked,
      deep_checks: $("coverage-deep").checked,
    }, "Coverage check", id, task);
    if (!currentCoverage(id, revision) || modalDismissRevision !== dismissal || !task.operation?.foreground) return;
    $("coverage-modal").classList.add("show"); // the task's progress window had taken the screen
    if (!payload) {
      coverageState.note = "The check was stopped: reopen coverage to read the last kept result.";
      renderCoverage();
      return;
    }
    showCoverage(payload);
    commandResult(`Coverage checked · ${$("coverage-summary").textContent}`);
  } catch (error) {
    if (!currentCoverage(id, revision)) return;
    coverageState.note = error.message;
    renderCoverage();
    say(error.message, true);
  }
}

/* ---------- detection rules ---------- */

const rulesState = { rules: [], selected: null, creating: false, filter: "", read: 0 };
const RULES_SHOWN = 400;   // 5 000 rules in a table is a scrollbar, not a list

async function openDetectionRules() {
  rulesState.read++;
  rulesState.creating = false;
  rulesState.selected = null;
  $("detrules-filename-row").hidden = true;
  $("detrules-text").value = "";
  $("detrules-name").textContent = "No rule selected";
  for (const id of ["detrules-toggle", "detrules-reset", "detrules-save"]) $(id).disabled = true;
  $("detrules-modal").classList.add("show");
  await loadDetectionRules();
}

async function loadDetectionRules() {
  try {
    const changed = $("detrules-changed").checked ? "?changed=true" : "";
    const payload = await api(`/api/rules${changed}`);
    rulesState.rules = payload.rules || [];
    rulesState.total = payload.count;
    rulesState.base = payload.base;
    rulesState.overrides = payload.overrides;
    rulesState.disabled = payload.disabled;
    renderRules();
  } catch (error) {
    say(error.message, true);
    $("detrules-summary").textContent = error.message;
  }
}

function renderRules() {
  const needle = rulesState.filter.trim().toLowerCase();
  const matching = needle
    ? rulesState.rules.filter((rule) => `${rule.name} ${rule.title}`.toLowerCase().includes(needle))
    : rulesState.rules;
  const shown = matching.slice(0, RULES_SHOWN);
  $("detrules-rows").innerHTML = shown.length
    ? shown.map((rule) => `<tr data-rule="${escapeHtml(rule.name)}"
        class="${rulesState.selected === rule.name ? "sel" : ""}">
        <td title="${escapeHtml(rule.name)}">${escapeHtml(rule.title || rule.name)}</td>
        <td>${escapeHtml(rule.level || "")}</td>
        <td>${escapeHtml(rule.custom ? "custom" : rule.source === "user" ? "edited" : "pack")}</td>
        <td>${rule.enabled ? "✔" : "✖"}</td></tr>`).join("")
    : '<tr><td colspan="4" class="cellnull">No rule matches this filter.</td></tr>';
  $("detrules-summary").textContent = `${matching.length} of ${rulesState.total} rule(s), `
    + `${rulesState.overrides} edited, ${rulesState.disabled} disabled`
    + (matching.length > shown.length ? ` — ${shown.length} shown, narrow the filter` : "")
    + ` — ${rulesState.base}`;
  $("detrules-rows").querySelectorAll("tr[data-rule]").forEach((row) => {
    row.addEventListener("click", () => selectDetectionRule(row.dataset.rule));
  });
}

async function selectDetectionRule(name) {
  const read = ++rulesState.read;
  try {
    const payload = await api(`/api/rules/${encodeURIComponent(name)}`);
    if (read !== rulesState.read) return;
    rulesState.creating = false;
    $("detrules-filename-row").hidden = true;
    rulesState.selected = payload.name;
    $("detrules-name").textContent = payload.name;
    $("detrules-text").value = payload.text;
    const rule = rulesState.rules.find((item) => item.name === payload.name);
    $("detrules-reset").textContent = rule?.custom ? "Delete custom rule" : "Reset to the pack";
    $("detrules-toggle").textContent = rule && rule.enabled === false ? "Enable" : "Disable";
    for (const id of ["detrules-toggle", "detrules-reset", "detrules-save"]) $(id).disabled = false;
    $("detrules-rows").querySelectorAll("tr[data-rule]").forEach((row) =>
      row.classList.toggle("sel", row.dataset.rule === payload.name));
  } catch (error) {
    say(error.message, true);
  }
}

function newDetectionRule() {
  rulesState.read++;
  rulesState.creating = true;
  rulesState.selected = null;
  $("detrules-name").textContent = "New custom rule";
  $("detrules-filename-row").hidden = false;
  $("detrules-filename").value = "";
  $("detrules-save").disabled = false;
  $("detrules-reset").disabled = $("detrules-toggle").disabled = true;
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 15) | 64;
  bytes[8] = (bytes[8] & 63) | 128;
  const hex = Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
  const uuid = [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join("-");
  const date = new Date().toISOString().slice(0, 10);
  $("detrules-text").value = ["title: Local service installation", "id: " + uuid,
    "author: Local analyst", "date: " + date,
    "status: test", "level: informational", "logsource:", "  product: windows", "  service: system",
    "detection:", "  selection:", "    EventID: 7045", "  condition: selection", ""].join("\n");
  $("detrules-note").textContent = "Name the file and edit the YAML. Enabled rules are included in the next Hayabusa run.";
  $("detrules-filename").focus();
}

async function saveDetectionRule() {
  if (!rulesState.selected && !rulesState.creating) return;
  try {
    if (rulesState.creating) {
      const result = await apiPost("/api/rules", { name: $("detrules-filename").value.trim(),
        text: $("detrules-text").value });
      $("detrules-filter").value = rulesState.filter = result.name;
      await loadDetectionRules();
      await selectDetectionRule(result.name);
      $("detrules-note").textContent = "Custom rule created and enabled for the next Hayabusa run.";
      return;
    }
    await apiPut(`/api/rules/${encodeURIComponent(rulesState.selected)}`,
      { text: $("detrules-text").value });
    $("detrules-note").textContent = "Saved beside the tool pack: the next detection uses this version.";
    await loadDetectionRules();
    say("Rule saved");
  } catch (error) {
    $("detrules-note").textContent = error.message;
    say(error.message, true);
  }
}

async function resetDetectionRule() {
  if (!rulesState.selected) return;
  try {
    const custom = rulesState.rules.find(rule => rule.name === rulesState.selected)?.custom;
    if (custom && !window.confirm("Delete this custom detection rule?")) return;
    await apiPost(`/api/rules/${encodeURIComponent(rulesState.selected)}/reset`, {});
    if (custom) {
      await openDetectionRules();
      $("detrules-note").textContent = "Custom rule deleted.";
      return;
    }
    await loadDetectionRules();
    await selectDetectionRule(rulesState.selected);
    say("Rule reset to the pack's version");
  } catch (error) {
    say(error.message, true);
  }
}

async function toggleDetectionRule() {
  if (!rulesState.selected) return;
  const rule = rulesState.rules.find((item) => item.name === rulesState.selected);
  // The button offers the opposite of the current state, so the request is its negation.
  const enabled = rule ? rule.enabled === false : true;
  try {
    await apiPost(`/api/rules/${encodeURIComponent(rulesState.selected)}/enabled`, { enabled });
    await loadDetectionRules();
    await selectDetectionRule(rulesState.selected);
    say(`Rule ${enabled ? "enabled" : "disabled"}`);
  } catch (error) {
    say(error.message, true);
  }
}

/* ---------- preferences ---------- */

async function loadResourcePrefs() {
  try {
    const payload = await api("/api/preferences");
    $("prefs-auto-profile").checked = payload.auto_profiles !== false;
    $("prefs-memory").value = payload.resource_memory_mb;
    $("prefs-query-threads").value = payload.query_threads;
    $("prefs-parsing-threads").value = payload.parsing_threads;
    $("prefs-memory").placeholder = `Automatic · ${payload.automatic_memory_mb} MB`;
    $("prefs-query-threads").placeholder = $("prefs-parsing-threads").placeholder = `Automatic · ${payload.automatic_threads} threads`;
  } catch (error) { say(error.message, true); }
}

async function saveResourcePrefs() {
  try {
    await apiPut("/api/preferences", {
      auto_profiles: $("prefs-auto-profile").checked,
      resource_memory_mb: Number($("prefs-memory").value) || 0,
      query_threads: Number($("prefs-query-threads").value) || 0,
      parsing_threads: Number($("prefs-parsing-threads").value) || 0,
    });
    say("Saved for the next analyses opened: the ones running keep their resources");
  } catch (error) { say(error.message, true); await loadResourcePrefs(); }
}

async function openPreferences() {
  $("prefs-scale").value = interfaceScale();
  $("prefs-copy-headers").checked = copyPrefs.headers;
  $("prefs-date-format").value = copyPrefs.dateFormat;
  $("prefs-date-pattern").value = copyPrefs.pattern;
  $("prefs-right-copy").checked = copyPrefs.rightCopy;
  applyDetailsPosition();
  syncArtifacts();
  $("prefs-pins").value = copyPrefs.pins.join("\n");
  loadResourcePrefs();
  $("prefs-runtime").innerHTML = '<div class="emptygrid">Reading the runtime…</div>';
  $("prefs-modal").classList.add("show");
  try {
    const payload = await api("/api/settings");
    const readers = Object.entries(payload.readers || {})
      .map(([name, ready]) => `<label><span>${ready ? "✔" : "✖"} ${escapeHtml(name)}</span></label>`).join("");
    $("prefs-runtime").innerHTML = `
      <label><span>Cases folder</span><span class="pin">${escapeHtml(payload.cases_root)}</span></label>
      <label><span>Tool pack</span><span class="pin">${escapeHtml(payload.tools_root || "none")}</span></label>
      <label><span>Rows per page</span><span class="pin">${payload.page_size}</span></label>
      <label><span>Hayabusa</span><span class="pin">${payload.hayabusa ? "present" : "absent"}</span></label>
      <label><span>Readers</span><span class="pin">${payload.readers_ready}/${Object.keys(payload.readers || {}).length} present</span></label>
      ${readers}`;
  } catch (error) {
    $("prefs-runtime").innerHTML = `<div class="emptygrid">${escapeHtml(error.message)}</div>`;
  }
  $("prefs-profiles").innerHTML = '<div class="emptygrid">Reading the import profiles…</div>';
  try {
    const payload = await api("/api/profiles");
    $("prefs-profiles").innerHTML = payload.profiles.map((profile) => {
      const head = profile.signature.slice(0, 3).join(" + ");
      const more = profile.signature.length > 3 ? ` +${profile.signature.length - 3}` : "";
      return `<label title="${escapeHtml(profile.signature.join(" + "))}"><span>${escapeHtml(profile.name)}</span><span class="pin">${escapeHtml(head)}${more}</span></label>`;
    }).join("");
  } catch (error) {
    $("prefs-profiles").innerHTML = `<div class="emptygrid">${escapeHtml(error.message)}</div>`;
  }
}

/* ---------- profiles and plugins ---------- */

/* The desktop's "Profils et plugins" dialog: what the core recognises, what this
   instance loads, and the two ways to add one. */
async function openCompatibility() {
  closeModals();
  $("compat-note").hidden = true;
  $("compat-note").textContent = "";
  $("compat-profiles").innerHTML = '<div class="emptygrid">Reading…</div>';
  $("compat-plugins").innerHTML = "";
  $("compat-modal").classList.add("show");
  await loadCompatibility();
}

async function loadCompatibility() {
  try {
    const [profiles, plugins] = await Promise.all([api("/api/profiles"), api("/api/plugins")]);
    $("compat-where").textContent = `Presentation plugins folder: ${plugins.directory}` +
      (plugins.exists ? "" : " (not created yet)");
    $("compat-profiles").innerHTML = profiles.profiles.map((profile) =>
      `<label><span>${escapeHtml(profile.name)}</span><span class="pin">${profile.signature.length} field(s)
        · ${profile.columns.length} column(s) · ${profile.timestamps.length} date(s)
        · ${profile.booleans.length} boolean(s)</span></label>`).join("");
    $("compat-plugins").innerHTML = (plugins.plugins || []).length
      ? plugins.plugins.map((plugin) => `<label><span>${escapeHtml(plugin.name)}</span>
          <span class="pin">${(plugin.signature || []).length} field(s) · ${(plugin.columns || []).length} column(s)
          · ${(plugin.transforms || []).length} transform(s)</span></label>`).join("")
      : '<div class="emptygrid">No presentation plugin installed on this instance.</div>';
    const errors = plugins.errors || [];
    $("compat-note").hidden = !errors.length;
    $("compat-note").textContent = errors.join("\n");
  } catch (error) {
    $("compat-note").hidden = false;
    $("compat-note").textContent = error.message;
  }
}

async function installPluginFile(file) {
  try {
    const text = await file.text();
    if (text.length > 2 * 1024 * 1024) throw new Error("A presentation plugin is limited to 2 MB.");
    const plugin = JSON.parse(text);
    const payload = await apiPost("/api/plugins", { plugin });
    say(`Plugin installed: ${payload.name}`);
    await loadCompatibility();
  } catch (error) {
    $("compat-note").hidden = false;
    $("compat-note").textContent = error.message;
  }
}

async function createProfileFromAnalysis() {
  if (!state.openCase || !state.columns.length) { say("Open an analysis first", true); return; }
  const name = $("compat-name").value.trim();
  if (!name) { say("Give the profile a name first", true); return; }
  try {
    const payload = await apiPost(
      `/api/cases/${state.openCase.id}/analyses/${state.analysis}/profiles`, { name });
    $("compat-name").value = "";
    say(`Profile created: ${payload.name} (${payload.fields.columns} column(s))`);
    await loadCompatibility();
  } catch (error) {
    $("compat-note").hidden = false;
    $("compat-note").textContent = error.message;
  }
}

/* ---------- saved views ---------- */

async function loadViews(grid = capturedGrid()) {
  if (!grid.caseId) return [];
  const payload = await api(`${grid.path}/views${recordedQuery(grid.recordedPath)}`);
  return payload.views || [];
}

async function openViewsDialog() {
  if (!state.columns.length) { say("Open an analysis first", true); return; }
  const grid = capturedGrid(), dismissal = modalDismissRevision;
  let names;
  try { names = await loadViews(grid); }
  catch (error) { if (grid.current()) say(error.message, true); return; }
  if (!grid.current() || modalDismissRevision !== dismissal) return;
  $("views-list").innerHTML = names.map((name) => `
    <label><span>${escapeHtml(name)}</span>
      <span class="pin"><button class="btn" data-view-apply="${escapeHtml(name)}">Apply</button></span></label>`).join("")
    || '<div class="emptygrid">No saved view yet.</div>';
  $("views-list").querySelectorAll("[data-view-apply]").forEach((button) => {
    button.addEventListener("click", () => {
      if (grid.current()) applyView(button.dataset.viewApply);
      else say("The analysis changed. Reopen saved views.", true);
    });
  });
  $("views-modal").classList.add("show");
}

async function saveCurrentView() {
  const name = $("view-name").value.trim();
  if (!name) { say("A name is required", true); return; }
  const grid = capturedGrid(), dismissal = modalDismissRevision;
  try {
    await apiPost(`${grid.path}/views`, {
      name,
      view: {...currentViewFields(), recorded_path: grid.recordedPath},
    });
    if (!grid.current() || modalDismissRevision !== dismissal) return;
    say(`View saved: ${name}`);
    $("view-name").value = "";
    await openViewsDialog();
  } catch (error) {
    say(error.message, true);
  }
}

/* The grid state a saved view keeps: the same fields the desktop's view carries. */
function currentViewFields() {
  return {
    search: state.search,
    filters: state.filters,
    expression: state.expression,
    groups: state.groups,
    interval: state.interval,
    sort: state.sort,
    descending: state.descending,
    sort_type: state.sortType,
    sorts: state.multiSort.map((key) => ({ column: key.column, descending: key.descending, kind: key.kind || state.sortType })),
    bookmarks_only: state.bookmarksOnly,
    highlight: state.highlight || "",
    summaries: state.summaries,
    total_summaries: state.totalSummaries,
    footer_mode: state.footerMode,
    show_total: state.showTotal,
    order: state.order,
    order_descending: state.orderDesc !== false,
    order_summary: state.orderSummary || 0,
  };
}

function applyViewFields(view) {
  state.search = view.search || "";
  $("search").value = state.search;
  state.filters = (view.filters || []).map((item) => ({ column: item.column, operator: item.operator, value: item.value }));
  state.expression = view.expression && view.expression.children && view.expression.children.length ? view.expression : null;
  state.groupBranches.clear();
  state.groups = view.groups || [];
  state.interval = view.interval || "";
  state.path = [];
  state.sortType = ["text", "number", "timestamp"].includes(view.sort_type) ? view.sort_type : "text";
  state.multiSort = (view.sorts || []).length && (view.sorts || []).length > 1
    ? view.sorts.map((key) => ({ column: key.column, descending: key.descending, kind: key.kind }))
    : [];
  state.sort = view.sort === undefined || view.sort === null ? null : view.sort;
  state.descending = Boolean(view.descending);
  state.bookmarksOnly = Boolean(view.bookmarks_only);
  state.highlight = view.highlight || "";
  state.summaries = (view.summaries || []).map((item) => ({ ...item }));
  state.totalSummaries = (view.total_summaries || []).map((item) => ({ ...item }));
  state.footerMode = view.footer_mode || "hidden";
  state.showTotal = view.show_total !== false;
  state.order = view.order || "";
  state.orderDesc = view.order_descending !== false;
  state.orderSummary = view.order_summary || 0;
  $("bookmarks-only").classList.toggle("active", state.bookmarksOnly);
}

async function applyView(name) {
  const grid = capturedGrid(), dismissal = modalDismissRevision;
  const current = () => grid.current() && modalDismissRevision === dismissal;
  try {
    const view = await api(`${grid.path}/views/${encodeURIComponent(name)}${recordedQuery(grid.recordedPath)}`);
    if (!current()) return;
    applyViewFields(view);
    closeModals();
    if (await loadRows(true) && grid.current()) say(`View applied: ${name}`);
  } catch (error) {
    if (current()) say(error.message, true);
  }
}

/* ---------- colour rules ---------- */

let rulesCache = [];
let globalRules = null;      // what the shared book says, once, for every analysis
let rulesScope = "analysis";

/* Which rule paints a row is the core's answer, not the page's: the server evaluates every rule
   with the evaluator the desktop's grid uses (`state.styles`, the rows each rule matched, and
   `state.ruleSet`, what each one paints), so an operator means what it means in the desktop. */

/* The values of a column, as the desktop's rules dialog charts them: the shape of
   the data first, the rule second. Clicking a bar fills the value field. */
async function loadRuleValues() {
  if (!state.openCase || !state.columns.length) return;
  const column = rulesScope === "global"
    ? state.columns.slice(1).indexOf($("rule-column").value) : Number($("rule-column").value);
  const box = $("rule-values");
  if (column < 0) {
    box.replaceChildren();
    $("rule-values-note").textContent = "This grid has no values for the selected column.";
    return;
  }
  if (!Number.isInteger(column) || column < 0) return;
  const source = gridSourceKey(), requested = $("rule-column").value;
  const current = () => gridSourceKey() === source && $("rule-column").value === requested;
  box.innerHTML = '<div class="emptygrid">Reading the values…</div>';
  try {
    const params = new URLSearchParams({ offset: "0", limit: "12" });
    params.append("group", String(column));
    if (currentAnalysis()?.recorded_path) params.set("recorded_path", currentAnalysis().recorded_path);
    const payload = await api(`${activeAnalysisPath()}/rows?${params}`);
    if (!current()) return;
    const rows = (payload.rows || []).map((row) => ({ value: row[0], count: Number(row[1]) || 0 }));
    const peak = Math.max(1, ...rows.map((row) => row.count));
    box.innerHTML = rows.map((row, index) => {
      const text = row.value === null || row.value === "" ? "(empty)"
        : row.value === "(empty)" ? '"(empty)"' : String(row.value);
      return `<div class="value-bar" data-value-index="${index}" title="${escapeHtml(text)}">
        <span class="value-name">${escapeHtml(text)}</span>
        <span class="value-track"><span style="width:${Math.round((row.count / peak) * 100)}%"></span></span>
        <span class="value-count">${row.count}</span></div>`;
    }).join("") || '<div class="emptygrid">No value in this column.</div>';
    box.querySelectorAll(".value-bar").forEach((node) => {
      node.addEventListener("click", () => {
        if (!current()) return;
        const value = rows[Number(node.dataset.valueIndex)].value;
        if (value === null || value === "") {
          $("rule-operator").value = "empty";
          $("rule-value").value = "";
        } else {
          if (["empty", "not_empty"].includes($("rule-operator").value)) $("rule-operator").value = "eq";
          $("rule-value").value = String(value);
        }
        previewRule();
        $("rule-value").focus();
      });
    });
    $("rule-values-note").textContent =
      `${rows.length} most frequent value(s) of ${state.columns[column + 1] || "this column"}`
      + " — click one to use it";
  } catch (error) {
    if (!current()) return;
    box.innerHTML = "";
    $("rule-values-note").textContent = error.message;
  }
}

let gridRulesRequest = null;
async function loadRules(editor = true) {
  const path = activeAnalysisPath();
  if (!path) return false;
  gridRulesRequest?.abort();
  const controller = new AbortController();
  gridRulesRequest = controller;
  const { signal } = controller;
  try {
    const [payload] = await Promise.all([
      apiAbortable(path + "/rules?resolve=false", signal),
      editor ? loadGlobalRules(signal) : null,
    ]);
    if (signal.aborted || path !== activeAnalysisPath()) return false;
    rulesCache = payload.rules || [];
    if ($("rules-modal").classList.contains("show")) renderRulesList();
    return true;
  } catch (_) {
    return false;
  } finally {
    if (gridRulesRequest === controller) gridRulesRequest = null;
  }
}

async function loadGlobalRules(signal) {
  const path = activeAnalysisPath();
  if (!path) return;
  try {
    const payload = await apiAbortable(
      `/api/global-rules?identifier=${encodeURIComponent(state.openCase.id)}&index=${state.analysis}`, signal);
    if (!signal?.aborted && activeAnalysisPath() === path) globalRules = payload;
  } catch (_) {
    if (!signal?.aborted && activeAnalysisPath() === path) globalRules = null;
  }
}

function analysisColumnOptions() {
  $("rule-column").innerHTML = state.columns.slice(1)
    .map((name, index) => `<option value="${index}">${escapeHtml(name)}</option>`).join("");
}

async function openRulesDialog() {
  if (!state.columns.length) { say("Open an analysis first", true); return; }
  const source = gridSourceKey();
  if (!await loadRules() || source !== gridSourceKey()) {
    if (source === gridSourceKey()) say("The saved colour rules could not be read.", true);
    return;
  }
  $("rules-modal").classList.add("show");
  showRulesScope("analysis");
}

function showRulesScope(scope) {
  rulesScope = scope;
  document.querySelectorAll(".subtab[data-scope]").forEach(tab => {
    tab.classList.toggle("active", tab.dataset.scope === scope);
    tab.setAttribute("aria-pressed", String(tab.dataset.scope === scope));
  });
  $("rule-global-row").style.display = scope === "global" ? "flex" : "none";
  if (scope === "global") {
    // The book names its columns: a name travels between analyses, an index does not.
    const names = [...new Set([...((globalRules && globalRules.book_headers) || []),
                               ...state.columns.slice(1)])];
    $("rule-column").innerHTML = names
      .map((name) => `<option value="${escapeHtml(name)}">${escapeHtml(name)}</option>`).join("");
    $("rule-global-enabled").checked = !globalRules || globalRules.enabled !== false;
  } else {
    analysisColumnOptions();
  }
  renderRulesList();
  previewRule();
  loadRuleValues();
}

function previewRule() {
  const column = $("rule-column").selectedOptions[0]?.textContent || "Column";
  const index = state.columns.slice(1).indexOf(column);
  const operator = $("rule-operator").value;
  const value = $("rule-value").value;
  const condition = ruleConditionPayload({ column: index, operator, value });
  const operand = ["empty", "not_empty"].includes(operator) ? "" : value ? `“${value}”` : "your value";
  const comparison = condition ? conditionSentence(condition) : [column, RULE_OPERATORS[operator], operand].filter(Boolean).join(" ");
  const target = $("rule-target").value === "cell" ? "the matching cell" : "the whole row";
  const visual = $("rule-visual").value === "none" ? "" : ` · ${$("rule-visual").selectedOptions[0].textContent}`;
  const preview = $("rule-preview");
  preview.textContent = `When ${comparison}, format ${target}${visual}.`;
  preview.style.backgroundColor = $("rule-use-background").checked ? $("rule-colour").value : "";
  preview.style.color = $("rule-use-foreground").checked ? $("rule-ink").value : "";
  preview.style.fontWeight = $("rule-use-font").checked && $("rule-bold").checked ? "bold" : "";
}

function ruleColumnName(rule) {
  if (rulesScope === "global") {
    return rule.column_name
      || (globalRules && (globalRules.book_headers || [])[rule.column]) || "";
  }
  return state.columns[rule.column + 1] || "";
}

function renderRulesList() {
  const list = rulesScope === "global" ? ((globalRules && globalRules.rules) || []) : rulesCache;
  // A rule is read as a sentence: the operator's own name, and a value only when it
  // means something (an empty one printed as "" was noise).
  $("rules-list").innerHTML = list.map((rule, index) => `
    <label><span class="swatch" style="background:${rule.background};width:12px;height:12px;display:inline-block;border:1px solid #999"></span>
      <span>${escapeHtml(ruleSentence(rule))}</span>
      <span class="pin"><button class="btn" data-rule-remove="${index}">Remove</button></span></label>`).join("")
    || `<div class="emptygrid">${rulesScope === "global"
        ? "No shared rule yet: a column absent from an analysis simply skips its rule."
        : "No rule yet."}</div>`;
  if (rulesScope === "global") {
    const skipped = (globalRules && globalRules.skipped) || [];
    $("rules-note").textContent = globalRules
      ? `${globalRules.stored} shared rule(s); ${globalRules.applied} applied to this analysis`
        + (skipped.length ? `; ${skipped.length} skipped — ${skipped.slice(0, 2).join(" · ")}` : "")
        + (globalRules.error ? ` — unreadable: ${globalRules.error}` : "")
      : "Shared rules not loaded yet.";
  } else {
    $("rules-note").textContent = rulesCache.length
      ? `${rulesCache.length} rule(s) for this analysis only` : "No rule for this analysis yet.";
  }
  $("rules-list").querySelectorAll("[data-rule-remove]").forEach((button) => {
    button.addEventListener("click", async () => {
      if (rulesScope === "global") {
        const kept = ((globalRules && globalRules.rules) || []).slice();
        kept.splice(Number(button.dataset.ruleRemove), 1);
        await persistGlobalRules(kept);
      } else {
        rulesCache.splice(Number(button.dataset.ruleRemove), 1);
        await persistRules();
      }
      renderRulesList();
    });
  });
}

async function persistGlobalRules(rules) {
  await apiPut("/api/global-rules", {
    rules, headers: (globalRules && globalRules.case_headers) || state.columns.slice(1) });
  await loadGlobalRules();
  await refreshPaint();
}

/* A rule changed: ask the server again which rule each row of this page answers to. The selection,
   the notes and the page itself stay as they are. */
async function refreshPaint() {
  if (!state.openCase || !state.columns.length || state.grouped) { renderGrid(); return; }
  const source = gridSourceKey(), rows = state.rows;
  try {
    const payload = await readGridPage();
    if (source !== gridSourceKey() || rows !== state.rows) return;
    state.styles = payload.styles || {};
    state.ruleSet = payload.rule_set || [];
    renderGrid();
  } catch (error) {
    say(error.message, true);
  }
}

async function persistRules() {
  const source = gridSourceKey();
  const response = await fetch(url(`/api/cases/${state.openCase.id}/analyses/${state.analysis}/rules`),
    { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ rules: rulesCache, recorded_path: currentAnalysis()?.recorded_path }) });
  if (!response.ok) throw new Error((await response.json()).detail || response.statusText);
  if (source !== gridSourceKey()) return;
  // Read the rules back, then the page again: the server resolves a statistic and decides which
  // rule each row answers to, and the grid only paints what it is told.
  await loadRules();
  await refreshPaint();
}

/* The comparisons a rule can make are the core's own list, the one the advanced filter offers:
   written once, and the sentence of a rule reads them lower-cased ("Event equals (exact) 4625"). */
const RULE_OPERATORS = Object.fromEntries(EXPR_OPERATORS
  .filter(([code]) => code !== "expression")
  .map(([code, label]) => [code, label.charAt(0).toLowerCase() + label.slice(1)]));

function populateRuleOperators() {
  $("rule-operator").innerHTML = Object.entries(RULE_OPERATORS).map(([code, label]) =>
    `<option value="${code}">${escapeHtml(label)}</option>`).join("");
}

function conditionSentence(node) {
  if (!node) return "";
  if (Array.isArray(node.children)) {
    const parts = node.children.map((child) => conditionSentence(child)).filter(Boolean);
    if (!parts.length) return "";
    const joiner = node.logic === "or" ? " or " : (node.logic === "not" ? " and not " : " and ");
    return parts.length === 1 ? parts[0] : `(${parts.join(joiner)})`;
  }
  const column = state.columns[node.column + 1] || `column ${node.column + 1}`;
  const operator = RULE_OPERATORS[node.operator] || node.operator;
  const value = String(node.value ?? "").trim();
  if (!value || node.operator === "empty" || node.operator === "not_empty") return `${column} ${operator}`;
  return `${column} ${operator} “${value}”`;
}

function ruleSentence(rule) {
  if (rule.condition) {
    const text = conditionSentence(rule.condition);
    const visual = rule.visual && rule.visual !== "none" ? ` — ${rule.visual}` : "";
    return text ? `${text}${visual}` : "no condition";
  }
  const column = ruleColumnName(rule);
  const operator = RULE_OPERATORS[rule.operator] || rule.operator;
  const value = String(rule.value === null || rule.value === undefined ? "" : rule.value).trim();
  const visual = rule.visual && rule.visual !== "none" ? ` — ${rule.visual}` : "";
  if (!value || rule.operator === "empty" || rule.operator === "not_empty") {
    return `${column} ${operator}${visual}`;
  }
  return `${column} ${operator} “${value}”${visual}`;
}

function showRuleVisual() {
  const visual = $("rule-visual").value;
  $("rule-visual-row").style.display = visual === "none" ? "none" : "";
  $("rule-icon-row").style.display = visual === "icon" ? "" : "none";
  $("rule-middle-label").style.display = visual === "scale3" ? "" : "none";
  $("rule-middle-value").style.display = visual === "scale3" ? "" : "none";
  $("rule-middle-colour").style.display = visual === "scale3" ? "" : "none";
  $("rule-middle-colour-label").style.display = visual === "scale3" ? "" : "none";
  // The middle value and its colour speak only to a three-colour scale; a bar and
  // an icon set read one direction, from the minimum to the maximum.
  const middle = visual === "scale3";
  $("rule-middle-label").style.display = middle ? "" : "none";
  $("rule-middle-value").style.display = middle ? "" : "none";
  // A data bar reads a scale in one direction; three colours need a middle.
}

/* A group is edited as rows: each row is one comparison, and the group's logic says
   how they combine — the desktop's "Add a subgroup" and its AND / OR / NOT. */
function conditionRows() {
  return [...$("rule-conditions").querySelectorAll("[data-condition]")].map((row) => ({
    column: Number(row.querySelector("[data-cond-column]").value),
    operator: row.querySelector("[data-cond-operator]").value,
    value: row.querySelector("[data-cond-value]").value,
  }));
}

function addConditionRow() {
  const row = document.createElement("div");
  row.className = "row";
  row.dataset.condition = "1";
  row.innerHTML = `<select data-cond-column aria-label="Additional rule column">${state.columns.slice(1).map((name, index) =>
      `<option value="${index}">${escapeHtml(name)}</option>`).join("")}</select>
    <select data-cond-operator aria-label="Additional rule operator">${Object.entries(RULE_OPERATORS).map(([value, label]) =>
      `<option value="${escapeHtml(value)}">${escapeHtml(label)}</option>`).join("")}</select>
    <input data-cond-value placeholder="value">
    <button class="btn" data-condition-remove="1">Remove</button>`;
  row.querySelector("[data-condition-remove]").addEventListener("click", () => {
    row.remove();
    $("rule-logic").value = $("rule-conditions").children.length ? $("rule-logic").value : "single";
  });
  $("rule-conditions").append(row);
}

function ruleConditionPayload(flat) {
  const logic = $("rule-logic").value;
  const extra = conditionRows();
  if (logic === "single" || !extra.length) return null;
  // The core's NOT takes one child: "none of them" is NOT over an OR of the comparisons.
  if (logic === "not") return { logic: "not", children: [{ logic: "or", children: [flat, ...extra] }] };
  return { logic, children: [flat, ...extra] };
}

async function addRule() {
  const columnValue = $("rule-column").value;
  const rule = {
    column: rulesScope === "global" ? columnValue : Number(columnValue),
    operator: $("rule-operator").value,
    value: $("rule-value").value,
    background: $("rule-colour").value,
    foreground: $("rule-ink").value,
    bold: $("rule-bold").checked,
    italic: $("rule-italic").checked,
    underline: $("rule-underline").checked,
    strikeout: $("rule-strikeout").checked,
    font_family: $("rule-font-family").value.trim(),
    font_size: Number($("rule-font-size").value) || 0,
    use_background: $("rule-use-background").checked,
    use_foreground: $("rule-use-foreground").checked,
    use_font: $("rule-use-font").checked,
    stop_if_true: $("rule-stop").checked,
    stat_percent: $("rule-stat-percent").checked,
    stat_include_null: $("rule-stat-null").checked,
    all_source_rows: $("rule-stat-all").checked,
    draw_axis: $("rule-axis").checked,
    axis_color: $("rule-axis-colour").value,
    // "This cell only" is the column of the rule, by name for a shared rule and by index here.
    target: $("rule-target").value !== "cell" ? null
      : (rulesScope === "global" ? columnValue : Number(columnValue)),
    enabled: true,
    condition: null,
    statistic: $("rule-statistic").value || "",
    stat_rank: $("rule-stat-rank").value || "10",
    visual: $("rule-visual").value,
    bound_mode: $("rule-bound").value,
    minimum: $("rule-min").value || "0",
    maximum: $("rule-max").value || "100",
    middle_value: $("rule-middle-value").value || "50",
    middle_color: $("rule-middle-colour").value,
    negative_color: $("rule-negative").value,
    icon_thresholds: $("rule-icon-thresholds").value.split(",").map((item) => item.trim()).filter(Boolean),
    icon_threshold_mode: $("rule-icon-mode").value,
    icon_colors: $("rule-icon-colours").value.split(",").map((item) => item.trim()).filter(Boolean),
  };
  // The whole group travels as one condition tree, and the flat fields stay for the
  // server's own validation and for a client that only reads them.
  // A comparison with nothing to compare would match every row: it is refused, not saved.
  const open = (item) => !["empty", "not_empty"].includes(item.operator) && !String(item.value).trim();
  if (open(rule) || conditionRows().some(open)) {
    say("Give every condition of the rule a value", true);
    return;
  }
  const tree = ruleConditionPayload({ column: Number(columnValue), operator: rule.operator,
                                       value: rule.value });
  if (tree) rule.condition = tree;
  if (rulesScope === "global") {
    try {
      await persistGlobalRules([...((globalRules && globalRules.rules) || []), rule]);
      renderRulesList();
      clearConditionRows();
      commandResult("Shared rule saved for analyses containing this column");
    } catch (error) {
      say(error.message, true);
    }
    return;
  }
  rulesCache.push(rule);
  try {
    await persistRules();
    renderRulesList();
    clearConditionRows();
    commandResult("Colour rule applied to this grid");
  } catch (error) {
    rulesCache.pop();
    say(error.message, true);
  }
}

/* The extra comparisons belong to the rule just added: the next rule starts from one. */
function clearConditionRows() {
  $("rule-conditions").innerHTML = "";
  $("rule-logic").value = "single";
}

/* ---------- process pivot ---------- */

let contextRow = null;

async function runPivot() {
  if (!contextRow) return;
  $("row-menu").hidden = true;
  await processLineage.open({ analysis: state.analysis, row_id: Number(contextRow.dataset.row) }, contextRow);
}

/* ---------- derived columns ---------- */
async function checkDerivedColumns() {
  if (!state.columns.length || state.analysis === null || state.analysis === undefined) {
    say("Open an analysis first", true); return;
  }
  const list = $("derived-check-list");
  try {
    const found = await api(`/api/cases/${state.openCase.id}/analyses/${state.analysis}/derived`);
    const rows = found.derived || [];
    list.className = rows.length ? "" : "muted";
    list.innerHTML = rows.length
      ? "<ul>" + rows.map(item => {
        const source = item.expression || (item.columns || []).join(" + ") || item.source || item.column || "";
        return `<li><b>${escapeHtml(item.name || "")}</b> · ${escapeHtml(item.operation || "")}
          <span class="muted">${escapeHtml([source, item.format, item.timezone].filter(Boolean).join(" · "))}</span></li>`;
      }).join("") + "</ul>"
      : "No derived columns. Use Date conversion and computed column to add one.";
  } catch (error) {
    list.className = "muted";
    list.textContent = `The derived columns cannot be read: ${error.message}`;
  }
  $("derived-check-modal").classList.add("show");
}

let derivedOptions = null;

async function openDerivedDialog() {
  if (!state.columns.length) { say("Open an analysis first", true); return; }
  const columns = state.columns.slice(1)
    .map((name, index) => `<option value="${index}">${escapeHtml(name)}</option>`).join("");
  $("derived-source").innerHTML = columns;
  $("derived-time").innerHTML = `<option value="">(date and time in the same column)</option>${columns}`;
  $("derived-name").value = "";
  $("derived-expression").value = "";
  $("derived-operation").value = "timestamp";
  derivedOperationChanged();
  try {
    // The formats and the zones are the core's own tables: written once, there.
    derivedOptions = derivedOptions || await api("/api/derived-options");
    $("derived-format").innerHTML = derivedOptions.formats.map((item) =>
      `<option value="${escapeHtml(item.code)}">${escapeHtml(item.label)}</option>`).join("");
    let browserZone = "";
    try { browserZone = Intl.DateTimeFormat().resolvedOptions().timeZone || ""; } catch (_) { /* no Intl */ }
    const zones = [...new Set(["UTC", browserZone, ...derivedOptions.zones].filter(Boolean))];
    $("derived-zones").innerHTML = zones.map((zone) => `<option value="${escapeHtml(zone)}">`).join("");
  } catch (error) {
    say(error.message, true);
  }
  $("derived-modal").classList.add("show");
}

function derivedOperationChanged() {
  const timestamp = $("derived-operation").value === "timestamp";
  for (const row of ["source", "time", "format", "zone"]) {
    $(`derived-${row}-row`).style.display = timestamp ? "flex" : "none";
  }
  $("derived-expression-row").style.display = timestamp ? "none" : "flex";
}

async function addDerived() {
  const name = $("derived-name").value.trim();
  if (!name) { say("A name is required", true); return; }
  const operation = $("derived-operation").value;
  const definition = { name, operation };
  if (operation === "expression") {
    definition.expression = $("derived-expression").value.trim();
    if (!definition.expression) { say("An expression is required", true); return; }
  } else {
    const columns = [state.columns[Number($("derived-source").value) + 1]];
    if ($("derived-time").value !== "") columns.push(state.columns[Number($("derived-time").value) + 1]);
    definition.columns = columns;
    definition.format = $("derived-format").value;
    definition.timezone = $("derived-zone").value.trim() || "UTC";
  }
  closeModals();
  try {
    const response = await fetch(url(`/api/cases/${state.openCase.id}/analyses/${state.analysis}/derived`),
      { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(definition) });
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.detail || response.statusText);
    await loadRows(true);
    commandResult(`Derived column added: ${payload.added} · ${definition.expression || definition.columns.join(" + ")}`);
  } catch (error) {
    say(error.message, true);
  }
}

/* ---------- import history ---------- */

const importState = { collections: [], selected: null, collection: "", revision: 0, page: 1, matches: [] };
const IMPORT_PAGE_SIZE = 200;
const importMembersState = { caseId: null, collection: "", path: "", offset: 0, limit: 200, revision: 0 };

function openImportMembers() {
  const chosen = selectedCollectedFile();
  if (!chosen?.file.member_count || !state.openCase) return;
  Object.assign(importMembersState, { caseId: state.openCase.id, collection: chosen.collection.name,
    path: chosen.file.path, offset: 0 });
  $("import-members-source").textContent = chosen.file.name;
  $("import-members-search").value = "";
  $("import-members-filter").value = "all";
  $("import-members-modal").classList.add("show");
  loadImportMembers(0);
}

async function loadImportMembers(offset) {
  const scope = importMembersState;
  const revision = ++scope.revision;
  const current = () => revision === scope.revision && state.openCase?.id === scope.caseId &&
    $("import-members-modal").classList.contains("show");
  const query = new URLSearchParams({ collection: scope.collection, path: scope.path,
    offset: Math.max(0, offset), limit: scope.limit, search: $("import-members-search").value,
    unread: $("import-members-filter").value === "unread" });
  $("import-members-summary").textContent = "Reading the archive inventory…";
  $("import-members-rows").replaceChildren();
  $("import-members-prev").disabled = $("import-members-next").disabled = true;
  try {
    const result = await api(`/api/cases/${scope.caseId}/collection-members?${query}`);
    if (!current()) return;
    scope.offset = result.offset;
    scope.limit = result.limit;
    const first = result.total ? result.offset + 1 : 0;
    const last = Math.min(result.total, result.offset + result.members.length);
    $("import-members-summary").textContent = `${first}–${last} of ${result.total} matching member(s) · ` +
      Object.entries(result.counts).map(([status, count]) => `${count} ${status}`).join(" · ");
    $("import-members-rows").innerHTML = result.members.map(member => {
      const details = [member.reason, member.kind,
        Number.isFinite(member.size) ? `Size: ${storageSize(member.size)}` : "",
        Number.isFinite(member.stored_size) ? `Stored: ${storageSize(member.stored_size)}` : "",
        member.sha256 ? `SHA-256: ${member.sha256}` : ""].filter(Boolean).join(" · ");
      return `<tr><td>${escapeHtml(member.status || "")}</td><td style="overflow-wrap:anywhere" title="${escapeHtml(member.path || "")}">${escapeHtml(member.path || "")}</td><td>${escapeHtml(String(member.rows ?? ""))}</td><td style="overflow-wrap:anywhere">${escapeHtml(details)}</td></tr>`;
    }).join("") || '<tr><td colspan="4" class="cellnull">No archive member matches this filter.</td></tr>';
    $("import-members-prev").disabled = result.offset === 0;
    $("import-members-next").disabled = last >= result.total;
  } catch (error) {
    if (current()) $("import-members-summary").textContent = error.message;
  }
}

function resetImports() {
  Object.assign(importState, { collections: [], selected: null, collection: "", revision: importState.revision + 1, page: 1, matches: [] });
  $("imports-status").value = "";
  $("imports-search").value = "";
  renderImports();
}

async function loadImports() {
  if (!state.openCase) return;
  const { id } = state.openCase;
  const revision = ++importState.revision;
  try {
    const collections = await api(`/api/cases/${id}/imports?inventory=true`);
    if (revision !== importState.revision) return;
    importState.collections = collections.collections || [];
    renderImports();
  } catch (error) {
    if (revision === importState.revision) say(error.message, true);
  }
}

/* The imports table is the desktop's: one row per collected file, its status, the
   readers that ran, the reason when it did not, and where its output went. */
function enableImportColumnResizing() {
  const table = $("imports-table");
  const headers = [...table.tHead.rows[0].cells];
  const columns = [...table.querySelectorAll("col")];
  const min = 48, max = 4096;
  function widths() { return headers.map(header => header.getBoundingClientRect().width); }
  function resize(sizes, index, width, grip) {
    sizes[index] = Math.max(min, Math.min(max, Math.round(width)));
    table.style.width = sizes.reduce((sum, size) => sum + size, 0) + "px";
    columns.forEach((column, i) => { column.style.width = sizes[i] + "px"; });
    grip.setAttribute("aria-valuenow", sizes[index]);
  }

  headers.forEach((header, index) => {
    const grip = document.createElement("span");
    grip.className = "import-column-grip";
    grip.tabIndex = 0;
    grip.setAttribute("role", "separator");
    grip.setAttribute("aria-label", `Resize ${header.textContent}`);
    grip.setAttribute("aria-orientation", "vertical");
    grip.setAttribute("aria-valuemin", min);
    grip.setAttribute("aria-valuemax", max);
    grip.title = "Drag or use the left and right arrow keys";
    header.append(grip);
    const measure = () => grip.setAttribute("aria-valuenow", Math.round(header.getBoundingClientRect().width));
    grip.addEventListener("focus", measure);
    let drag;
    grip.addEventListener("pointerdown", event => {
      if (event.button !== 0) return;
      const sizes = widths();
      drag = { startX: event.clientX, startWidth: sizes[index], sizes };
      grip.setPointerCapture(event.pointerId);
      event.preventDefault();
    });
    grip.addEventListener("pointermove", event => {
      if (drag) resize(drag.sizes, index, drag.startWidth + event.clientX - drag.startX, grip);
    });
    grip.addEventListener("lostpointercapture", () => { drag = null; });
    grip.addEventListener("keydown", event => {
      if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
      event.preventDefault();
      event.stopPropagation();
      const sizes = widths();
      resize(sizes, index, sizes[index] + (event.key === "ArrowRight" ? 16 : -16), grip);
    });
  });
}

function importReadState(file) {
  if (file.ignored) return "parked";
  if (file.status === "companion") return "companion";
  if (["complete", "duplicate"].includes(file.status)) return "read";
  return file.status === "attention" && Number(file.output_count) > 0 ? "partial" : "unread";
}

function importGroupValue(file, field) {
  switch (String(field)) {
    case "0": return file.status + (file.generated ? " · generated output" : "") + (file.ignored ? " · parked" : "");
    case "1": return (file.name || "").trim();
    case "2": return (file.tools || []).join(", ").trim();
    case "3": return (file.reason || "").trim();
    default: return "";
  }
}

function firstImportPage() {
  importState.page = 1;
  renderImports();
}

function renderImports() {
  const wanted = $("imports-status").value;
  const recoverable = importState.collections.filter(collection => collection.resumable || collection.waiting_job);
  const recovery = $("imports-resumable");
  recovery.hidden = !recoverable.length;
  recovery.replaceChildren(...recoverable.map(collection => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "btn";
    const name = collection.source.split(/[\\/]/).filter(Boolean).pop() || collection.name;
    const pending = ["pending", "running", "cancelled"]
      .reduce((total, status) => total + (collection.counts[status] || 0), 0);
    button.textContent = collection.waiting_job ? `Unlock archive · ${collection.waiting_archive}`
      : `Resume import · ${name}${pending ? ` (${pending} pending)` : ""}`;
    button.title = collection.source;
    button.onclick = () => resumeCollection(collection.name, button, collection.waiting_job);
    return button;
  }));
  const term = ($("imports-search").value || "").trim().toLowerCase();
  // What a file produced, when it produced an analysis: the desktop's "Outputs".
  // The same source can be read by more than one import (e.g. different sheets).
  // Associate an output with both its collection and its source path.
  const sourceKey = (collection, path) => JSON.stringify([collection, path]);
  const outputs = new Map();
  for (const analysis of (state.openCase && state.openCase.analyses) || []) {
    if (analysis.source) {
      const key = sourceKey(analysis.collection?.key || "", analysis.source);
      const labels = outputs.get(key) || [];
      labels.push(analysis.label);
      outputs.set(key, labels);
    }
  }
  const body = $("imports-rows");
  const group = tableGroups.get(body);
  const field = group?.levels[group.path.length];
  const groups = new Map();
  const matches = [];
  let imported = 0, failed = 0, companions = 0, partial = 0, parked = 0, generated = 0;
  for (const collection of importState.collections) {
    for (const file of collection.files || []) {
      const readState = importReadState(file);
      if (file.generated) generated += 1;
      else if (readState === "parked") parked += 1;
      else if (readState === "companion") companions += 1;
      else if (readState === "read") imported += 1;
      else if (readState === "partial") partial += 1;
      else failed += 1;
      if (wanted === "needs-review") {
        if (!["partial", "unread"].includes(readState)) continue;
      } else if (wanted === "ignored" ? !file.ignored : (wanted && file.status !== wanted)) continue;
      if (!wanted && file.ignored) continue;
      if (term && !`${file.name} ${file.path} ${file.reason} ${(file.tools || []).join(" ")}`
        .toLowerCase().includes(term)) continue;
      if (group && !group.path.every((value, i) => importGroupValue(file, group.levels[i]) === value)) continue;
      matches.push([collection, file]);
      if (field !== undefined) {
        const key = importGroupValue(file, field);
        groups.set(key, (groups.get(key) || 0) + 1);
      }
    }
  }
  importState.matches = matches;
  const total = field === undefined ? matches.length : groups.size;
  const pages = Math.max(1, Math.ceil(total / IMPORT_PAGE_SIZE));
  importState.page = Math.max(1, Math.min(importState.page, pages));
  const start = (importState.page - 1) * IMPORT_PAGE_SIZE;
  const end = Math.min(start + IMPORT_PAGE_SIZE, total);
  $("imports-pager").hidden = pages <= 1;
  $("imports-page").max = pages;
  $("imports-page").value = importState.page;
  $("imports-prev").disabled = importState.page === 1;
  $("imports-next").disabled = importState.page === pages;
  $("imports-range").textContent = `of ${pages} · ${total ? start + 1 : 0}–${end} of ${total} ${field === undefined ? "files" : "groups"}`;
  if (group) paintTableGroupTrail(group);
  if (field !== undefined && groups.size) {
    body.replaceChildren(tableGroupRows(group, field, [...groups].slice(start, end), 5));
  } else {
    const rows = matches.slice(start, end).map(([collection, file]) => {
      const labels = outputs.get(sourceKey(collection.name, file.path));
      const output = labels?.length === 1 && file.output_count <= 1 ? labels[0] : file.outputs;
      return `<tr data-import="${escapeHtml(file.path)}" data-collection="${escapeHtml(collection.name)}"
          class="${importState.selected === file.path && importState.collection === collection.name ? "sel" : ""}">
        <td>${escapeHtml(file.status)}${file.generated ? " · generated output" : ""}${file.ignored ? " · parked" : ""}</td>
        <td title="${escapeHtml(file.path)}">${escapeHtml(file.name)}</td>
        <td>${escapeHtml((file.tools || []).join(", "))}</td>
        <td title="${escapeHtml(file.reason)}">${escapeHtml(file.reason)}</td>
        <td title="${escapeHtml(file.sha256 || "")}">${escapeHtml(output || "")}${file.member_count ? ` · ${file.member_count} members` : ""}</td></tr>`;
    });
    body.innerHTML = rows.join("") || '<tr><td colspan="5" class="cellnull">No collected file matches this filter.</td></tr>';
  }
  $("imports-summary").textContent =
    `${importState.collections.length} import(s) — ${imported} file(s) read, ${failed} not read`
    + (partial ? `, ${partial} partially read` : "")
    + (companions ? `, ${companions} companion file(s) associated with their primary source` : "")
    + (parked ? `, ${parked} parked` : "")
    + (generated ? `, ${generated} generated reader output(s)` : "");
  $("imports-members").disabled = !selectedCollectedFile()?.file.member_count;
  $("import-directory-open").disabled = !importState.collections.length;
  if ($("imports-view").style.display !== "none") say($("imports-summary").textContent);
}

async function resumeCollection(name, button, activeJob) {
  const id = state.openCase?.id;
  if (!id || [...activeOperations.values()].some(op => op.caseId === id && op.kind === "import")) return;
  const revision = caseOpenRevision;
  button.disabled = true;
  const operation = createOperation("import", "Importing", id);
  try {
    const job = activeJob || (await apiPost(`/api/cases/${id}/import-jobs/${name}/resume`, {})).job;
    const outcome = await followImportJob(job, operation);
    finishOperation(operation);
    const message = outcome.error || outcome.message || outcome.status;
    const error = outcome.status !== "complete";
    if (operation.foreground && state.openCase?.id === id && caseOpenRevision === revision) {
      if (await refreshBackgroundImport(id)) {
        say(message, error);
        if (outcome.result?.collection) importDirectory.open(id, [importDirectory.key(outcome.result.collection)], error ? message : "");
        return;
      }
    } else {
      await refreshBackgroundImport(id);
    }
    rememberMessage(`${operation.caseName}: ${message}`, error);
  } catch (error) {
    finishOperation(operation, error.message, true);
  } finally {
    button.disabled = false;
  }
}

/* ---------- global search ---------- */

async function runGlobalSearch() {
  if (!state.openCase) { say("Open a case first", true); return; }
  const text = $("global-text").value.trim();
  if (!text) { say("Type something to search", true); return; }
  const scope = $("global-scope").value;
  const caseId = state.openCase.id;
  const revision = ++reviewSearchRevision, caseRevision = caseOpenRevision, dismissal = modalDismissRevision;
  const task = {};
  const current = () => revision === reviewSearchRevision && state.openCase?.id === caseId &&
    caseOpenRevision === caseRevision && modalDismissRevision === dismissal &&
    (task.operation ? task.operation.foreground : $("search-modal").classList.contains("show"));
  $("global-results").replaceChildren();
  $("global-show-grid").disabled = true;
  $("global-summary").textContent = "Searching…";
  try {
    // The server checks the evidence/session identity, not just the string. A hit
    // skips the costly case scan (and the progress-task polling) entirely.
    const probe = await api(`/api/cases/${caseId}/search/cached?text=${encodeURIComponent(text)}&scope=${encodeURIComponent(scope)}`);
    if (!current()) return;
    // A case of hundreds of analyses takes a while: it runs as a job, with progress and a Stop.
    const payload = probe.cached ? probe.result : scope === "library"
      ? await runTask("search-library", { text }, "Search across cases", caseId, task)
      : state.openCase.analyses.length > 40
        ? await runTask("search", { text }, "Search this case", caseId, task)
        : await api(`/api/cases/${caseId}/search?text=${encodeURIComponent(text)}&limit=8`);
    if (!current()) return;
    $("search-modal").classList.add("show");
    if (!payload) { $("global-summary").textContent = "Search stopped"; return; }
    renderReviewSearch(payload, scope);
    await searchResults.register(caseId, scope, payload, probe.cached);
  } catch (error) {
    if (current()) {
      $("global-summary").textContent = error.message;
      $("search-modal").classList.add("show");
    }
  }
}

// Enter in the box searches, as the field's own Search button does.
$("global-text").addEventListener("keydown", (event) => {
  if (event.key === "Enter") { event.preventDefault(); runGlobalSearch(); }
});

/* ---------- actions and tracking ---------- */

const actionState = { items: [], shown: [], selected: null, columns: [], scope: null,
  failedCases: 0, revision: 0 };

const workspaceState = { entities: [], indicators: [], checklist: [], selected: null };

function resetWorkspace() {
  resetDiskExplorer();
  resetTracking();
  checklistEvidence.reset();
  $("source-row-modal").classList.remove("show");
  $("source-row-list").replaceChildren();
  $("source-row-grid").onclick = $("copy-evidence-link").onclick = null;
  Object.assign(actionState, { items: [], shown: [], selected: null, columns: [], scope: null,
    failedCases: 0, revision: actionState.revision + 1 });
  Object.assign(workspaceState, { entities: [], indicators: [], checklist: [], selected: null });
  for (const id of ["entity-search", "indicator-search", "indicator-values", "indicator-label"]) $(id).value = "";
  $("entity-compromised-only").checked = false;
  $("case-machine-names").replaceChildren();
  artifactChecklist.reset();
  clearActionFilters();
  stopEditingEntity();
  renderActions();
  renderEntities();
  renderIndicators();
}

async function loadActions(includeQueue = $("subtab-actions").getAttribute("aria-selected") === "true") {
  if (!state.openCase) return;
  const { id, name } = state.openCase;
  const scope = $("action-scope").value;
  const revision = ++actionState.revision;
  if (includeQueue) actionState.scope = null;
  try {
    const payload = await api(`/api/cases/${id}/workspace`);
    if (actionState.revision !== revision) return;
    workspaceState.entities = payload.entities || [];
    workspaceState.indicators = payload.iocs || [];
    const machines = new Set(workspaceState.entities.filter(item => item.kind === "machine")
      .map(item => item.hostname || item.label));
    $("case-machine-names").replaceChildren(...[...machines].map(name => new Option(name, name)));
    renderEntities();
    renderIndicators();
    if (!includeQueue) return;
    const withCase = (workspace, caseId, caseName, zone) => (workspace.actions || []).map(action => ({
      ...action, _caseId: caseId, _caseName: caseName, _clientName: workspace.client?.name || "", _zone: zone || "UTC",
    }));
    let items = withCase(payload, id, name, state.openCase.display_timezone);
    let failedCases = 0;
    const clientName = (payload.client?.name || "").trim().toLowerCase();
    if (scope === "all" || (scope === "client" && clientName)) {
      const others = state.cases.filter((item) => item.id !== id && !item.storage_archive);
      const lists = await Promise.allSettled(others.map(async (item) => {
        const other = await api(`/api/cases/${item.id}/workspace?actions_only=true`);
        if (scope === "client" && (other.client?.name || "").trim().toLowerCase() !== clientName) {
          return [];
        }
        return withCase(other, item.id, item.name, item.display_timezone);
      }));
      if (actionState.revision !== revision) return;
      const loaded = lists.filter(result => result.status === "fulfilled");
      failedCases = lists.length - loaded.length;
      items = items.concat(...loaded.map(result => result.value));
    }
    Object.assign(actionState, { items, columns: payload.action_columns, scope, failedCases });
    renderActions();
  } catch (error) {
    if (actionState.revision === revision) say(error.message, true);
  }
}

function trackingTabs() {
  return [...$("tracking-tabs").querySelectorAll(".subtab[data-sub]")];
}

function showWorkspaceSub(name) {
  if ($("tracking-tabs").querySelector(".subtab.active")?.dataset.sub !== name) rememberReviewPlace();
  for (const tab of trackingTabs()) {
    const active = tab.dataset.sub === name;
    tab.classList.toggle("active", active);
    tab.setAttribute("aria-selected", String(active));
    tab.tabIndex = active ? 0 : -1;
    $(tab.getAttribute("aria-controls")).style.display = active ? "flex" : "none";
  }
  if (name === "tracking") refreshTracking();
  else if (state.openCase) loadActions(name === "actions");
}

function renderEntities() {
  const search = $("entity-search").value.trim().toLowerCase();
  const compromised = item => (item.tags || []).some(tag => tag.toLowerCase() === "compromised");
  const items = workspaceState.entities.filter(item => (!$("entity-compromised-only").checked || compromised(item))
    && (!search || [item.label, item.hostname, item.ip, item.os, item.kind, item.notes].join(" ").toLowerCase().includes(search)));
  $("entity-rows").innerHTML = items.length
    ? items.map((item) => `<tr data-entity="${escapeHtml(item.id)}">
        <td>${escapeHtml(item.kind || "")}</td>
        <td title="${escapeHtml(item.notes || "")}">${escapeHtml(item.label || "")}${compromised(item) ? " · Compromised" : ""}</td>
        <td>${escapeHtml(item.hostname || "")}</td>
        <td>${escapeHtml(item.ip || "")}</td>
        <td>${escapeHtml(item.os || "")}</td>
        <td>${item.kind === "machine" ? `<button class="btn" data-entity-log="${escapeHtml(item.hostname || item.label)}">Observations</button>` : ""}
          <button class="btn" data-entity-edit="${escapeHtml(item.id)}">Edit</button>
          <button class="btn" data-entity-remove="${escapeHtml(item.id)}">Remove</button></td></tr>`).join("")
    : `<tr><td colspan="6" class="cellnull">${workspaceState.entities.length ? "No matching entries." : "No machine or account declared in this case."}</td></tr>`;
  const hosts = workspaceState.entities.filter((item) => item.kind === "machine").length;
  const accounts = workspaceState.entities.filter((item) => item.kind === "account").length;
  const total = workspaceState.entities.length;
  $("entity-summary").textContent = `${total} entr${total === 1 ? "y" : "ies"} — `
    + `${hosts} machine(s), ${accounts} account(s)` + (items.length < total ? ` · ${items.length} shown` : "");
}

function renderIndicators() {
  const search = $("indicator-search").value.trim().toLowerCase();
  const id = state.openCase?.id;
  const items = workspaceState.indicators.filter(item => !search || [item.kind, item.value, item.label, item.status, item.source,
    ...(item.observations || []).flatMap(origin => [origin.machine, origin.file])].join(" ").toLowerCase().includes(search));
  const selected = items.find(item => item.id === workspaceState.selected);
  if (!selected) workspaceState.selected = null;
  $("indicator-rows").innerHTML = items.length
    ? items.map((item) => `<tr data-indicator="${escapeHtml(item.id)}" tabindex="0"
        class="${workspaceState.selected === item.id ? "sel" : ""}">
        <td>${escapeHtml(item.kind || "")}</td>
        <td title="${escapeHtml(item.value || "")}">${escapeHtml(item.value || "")}</td>
        <td>${escapeHtml(item.label || "")}</td>
        <td>${escapeHtml(item.status || "")}</td>
        <td>${(item.observations || []).map((origin, index) => {
          const label = [origin.machine, observationSource(origin)].filter(Boolean).join(" · ");
          const source = origin.memory?.run_id && Number.isSafeInteger(origin.memory.row_id)
            ? `<button type="button" class="btn indicator-source-button"
              data-memory-indicator-origin="${index}" aria-label="Open memory evidence row ${origin.memory.row_id}">${escapeHtml(label)}</button>`
            : trackingSourceLink(id, origin, label);
          const description = origin.memory?.description;
          return `<div title="${escapeHtml(label)}">${source}${description
            ? `<div class="indicator-source-description">${escapeHtml(description)}</div>` : ""}</div>`;
        }).join("") || escapeHtml(item.source || "")}</td></tr>`).join("")
    : `<tr><td colspan="5" class="cellnull">${workspaceState.indicators.length ? "No matching indicators." : "No indicator tracked in this case."}</td></tr>`;
  for (const control of ["indicator-remove", "indicator-hunt", "indicator-status"]) $(control).disabled = !selected;
  $("indicator-hunt").disabled = !selected || !memoryIndicators.canHunt(selected.kind);
  $("indicator-status").value = selected?.status || "new";
  const total = workspaceState.indicators.length;
  $("indicator-summary").textContent = `${total} indicator(s) tracked` + (items.length < total ? ` · ${items.length} shown` : "");
}

async function setIndicatorStatus() {
  const caseId = state.openCase?.id, item = workspaceState.indicators.find(item => item.id === workspaceState.selected);
  if (!caseId || !item) return;
  const field = $("indicator-status"), status = field.value;
  field.disabled = true;
  try {
    await apiPatch(`/api/cases/${caseId}/iocs/${encodeURIComponent(item.id)}`, {status});
    if (state.openCase?.id === caseId) await loadActions(false);
  } catch (error) {
    if (state.openCase?.id === caseId) { renderIndicators(); say(error.message, true); }
  }
}

async function huntSelectedIndicator() {
  const indicator = workspaceState.indicators.find(item => item.id === workspaceState.selected);
  if (!indicator || !state.openCase || !memoryIndicators.canHunt(indicator.kind)) return;
  showTab("ioc");
  $("ioc-input").value = indicator.value;
  $("ioc-all").checked = true;
  $("ioc-filters").checked = false;
  await runIocScan();
}

/* The same form adds and changes: `editing` holds the id while a row is being
   corrected, and the button says which of the two it will do. */
let editingEntity = null;

function loadEntityForEdit(entityId) {
  const item = workspaceState.entities.find((entry) => entry.id === entityId);
  if (!item) return;
  editingEntity = entityId;
  $("entity-kind").value = item.kind || "machine";
  $("entity-label").value = item.label || "";
  $("entity-hostname").value = item.hostname || "";
  $("entity-ip").value = item.ip || "";
  $("entity-os").value = item.os || "";
  $("entity-notes").value = item.notes || "";
  $("entity-compromised").checked = (item.tags || []).some(tag => tag.toLowerCase() === "compromised");
  $("entity-add").textContent = "Save";
  $("entity-cancel").style.display = "";
  $("entity-label").focus();
}

function stopEditingEntity() {
  editingEntity = null;
  $("entity-label").value = "";
  $("entity-hostname").value = "";
  $("entity-ip").value = "";
  $("entity-os").value = "";
  $("entity-notes").value = "";
  $("entity-compromised").checked = false;
  $("entity-add").textContent = "Add";
  $("entity-cancel").style.display = "none";
}

async function removeEntity(entityId) {
  const item = workspaceState.entities.find((entry) => entry.id === entityId);
  const name = item ? `${item.kind} ${item.label}` : "this entry";
  if (!window.confirm(`Remove ${name} from the case?`)) return;
  try {
    await fetch(url(`/api/cases/${state.openCase.id}/entities/${encodeURIComponent(entityId)}`),
      { method: "DELETE" }).then(async (response) => {
        const payload = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(payload.detail || response.statusText);
        return payload;
      });
    await loadActions();
    say(`${name} removed from the case`);
    if (editingEntity === entityId) stopEditingEntity();
  } catch (error) {
    say(error.message, true);
  }
}

async function addEntity() {
  if (!state.openCase) { say("Open a case first", true); return; }
  const label = $("entity-label").value.trim();
  if (!label) { say("Give the machine or the account a name", true); return; }
  const previous = workspaceState.entities.find(entry => entry.id === editingEntity);
  const tags = (previous?.tags || []).filter(tag => tag.toLowerCase() !== "compromised");
  if ($("entity-compromised").checked) tags.push("compromised");
  const fields = {
    kind: $("entity-kind").value, label, tags,
    notes: $("entity-notes").value.trim(),
    hostname: $("entity-hostname").value.trim(),
    ip: $("entity-ip").value.trim(),
    os: $("entity-os").value.trim(),
  };
  try {
    if (editingEntity) {
      const response = await fetch(url(
        `/api/cases/${state.openCase.id}/entities/${encodeURIComponent(editingEntity)}`),
        { method: "PATCH", headers: { "Content-Type": "application/json" },
          body: JSON.stringify(fields) });
      const payload = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(payload.detail || response.statusText);
      stopEditingEntity();
      await loadActions();
      say(`${fields.kind} updated: ${fields.label}`);
      return;
    }
    const payload = await apiPost(`/api/cases/${state.openCase.id}/entities`, fields);
    stopEditingEntity();
    await loadActions();
    say(`${payload.kind} added: ${payload.label}`);
  } catch (error) {
    say(error.message, true);
  }
}

async function addIndicators() {
  if (!state.openCase) { say("Open a case first", true); return; }
  const values = $("indicator-values").value.trim();
  if (!values) { say("Paste at least one indicator", true); return; }
  try {
    const payload = await apiPost(`/api/cases/${state.openCase.id}/iocs`, {
      values, label: $("indicator-label").value.trim(), source: "typed in the Host edition",
    });
    $("indicator-values").value = "";
    $("indicator-label").value = "";
    await loadActions();
    say(`${payload.added} indicator(s) tracked`
      + (payload.skipped ? `, ${payload.skipped} skipped (already there or unreadable)` : ""));
  } catch (error) {
    say(error.message, true);
  }
}

async function removeIndicator() {
  if (!state.openCase || !workspaceState.selected) return;
  try {
    await apiDelete(`/api/cases/${state.openCase.id}/iocs/${encodeURIComponent(workspaceState.selected)}`);
    workspaceState.selected = null;
    await loadActions();
    say("Indicator removed");
  } catch (error) {
    say(error.message, true);
  }
}

function clearActionFilters() {
  for (const id of ["action-search", "action-filter-owner", "action-filter-status"]) $(id).value = "";
  for (const id of ["action-open-only", "action-overdue"]) $(id).checked = false;
}

const actionClosed = item => ["done", "cancelled"].includes(item.status);
const ACTION_PRIORITY = { critical: 0, high: 1, medium: 2, low: 3 };

function actionOverdue(item, now) {
  if (!item.due || actionClosed(item)) return false;
  if (item.due.length === 10) return item.due < caseTime(now, item._zone).slice(0, 10);
  return Date.parse(caseTime(item.due, "UTC").replace(" ", "T")) < now.getTime();
}

function shownActions() {
  const term = $("action-search").value.trim().toLowerCase();
  const openOnly = $("action-open-only").checked, overdueOnly = $("action-overdue").checked;
  const owner = $("action-filter-owner").value, status = $("action-filter-status").value;
  const now = new Date();
  const queue = [];
  for (const item of actionState.items) {
    if ((openOnly && actionClosed(item)) || (status && item.status !== status) ||
        (owner && item.owner !== owner)) continue;
    const overdue = actionOverdue(item, now);
    if (overdueOnly && !overdue) continue;
    const fields = [item.title, item.detail, item.machine, item.reference, item.intervenant,
      item._caseName, actionText("owner", item.owner), actionText("status", item.status), item.type];
    if (term && !fields.join(" ").toLowerCase().includes(term)) continue;
    const rank = (actionClosed(item) ? 20 : overdue ? 0 : 10) + (ACTION_PRIORITY[item.priority] ?? 4);
    queue.push({ item, rank });
  }
  return queue.sort((a, b) => a.rank - b.rank).map(entry => entry.item);
}

function exportActions() {
  const id = state.openCase?.id;
  if (!id) { say("Open a case first", true); return; }
  const scope = $("action-scope").value;
  const { columns } = actionState;
  if (actionState.scope !== scope) { say("Wait for the action list to load", true); return; }
  if (actionState.failedCases) { say("Refresh the action list before exporting", true, "actions"); return; }
  const combined = scope !== "case";
  const rows = shownActions().map(item => {
    const values = columns.map(key => Array.isArray(item[key]) ? item[key].join("; ") : item[key]);
    return combined ? [item._caseId, item._caseName, item._clientName, ...values] : values;
  });
  const headers = combined ? ["case_id", "case", "client", ...columns] : columns;
  downloadCsv(`fireblade-${id.slice(0, 8)}-actions.csv`, [headers, ...rows]);
}

// What a code stored in the case reads as on screen; an unknown code is shown as it is.
const ACTION_TEXT = {
  owner: { us: "Our team", client: "Client", third_party: "Third party", vendor: "Vendor",
           unassigned: "Unassigned" },
  status: { todo: "To do", in_progress: "In progress", waiting_client: "Waiting for the client",
            waiting_us: "Waiting on our side", blocked: "Blocked", done: "Done", cancelled: "Cancelled" },
  priority: { low: "Low", medium: "Medium", high: "High", critical: "Critical" },
  type: { collect: "Collection", analysis: "Analysis", remediation: "Remediation",
          coordination: "Coordination", meeting: "Meeting", report: "Report",
          destruction: "Destruction", legal: "Legal", other: "Other" },
};

function actionText(kind, code) {
  return (ACTION_TEXT[kind] && ACTION_TEXT[kind][code]) || code || "";
}

function selectedAction() {
  const selected = actionState.selected;
  return selected && actionState.items.find(item => item.id === selected.id
    && item._caseId === selected._caseId);
}

function renderActions() {
  const items = shownActions();
  actionState.shown = items;
  let selected = selectedAction();
  if (!items.includes(selected)) selected = actionState.selected = null;
  const everywhere = $("action-scope").value !== "case";
  const person = (item) => (item.intervenant || actionText("owner", item.owner))
    + (everywhere && item._caseName ? ` · ${item._caseName}` : "");
  const empty = actionState.items.length ? "No matching actions. Clear filters to see the queue."
    : "No action recorded in this scope.";
  const now = new Date();
  $("action-rows").innerHTML = items.length ? items.map((item, index) => `
    <tr data-action="${escapeHtml(item.id)}" data-index="${index}" tabindex="0" class="${selected === item ? "sel" : ""}">
      <td class="action-name" title="${escapeHtml(item.detail || "")}">${escapeHtml(item.title || "")}</td>
      <td><span class="queue-status" data-status="${escapeHtml(item.status)}">${escapeHtml(actionText("status", item.status))}</span></td>
      <td><span class="queue-priority" data-priority="${escapeHtml(item.priority)}">${escapeHtml(actionText("priority", item.priority))}</span></td>
      <td>${escapeHtml(person(item))}</td>
      <td class="${actionOverdue(item, now) ? "queue-overdue" : ""}">${escapeHtml(caseTime(item.due, item._zone))}</td>
      <td>${escapeHtml(actionText("type", item.type))}</td>
      <td>${escapeHtml(caseTime(item.date, item._zone))}</td>
      <td><button class="btn" data-action-close="${escapeHtml(item.id)}">${actionClosed(item) ? "Reopen" : "Done"}</button></td>
    </tr>`).join("") : `<tr><td colspan="8" class="cellnull">${empty}</td></tr>`;
  const open = actionState.items.filter(item => !actionClosed(item)).length;
  const overdue = actionState.items.filter(item => actionOverdue(item, now)).length;
  const scope = { all: "every case", client: "the same client", case: "the open case" }[$("action-scope").value];
  const { failedCases } = actionState;
  $("action-summary").textContent = `${actionState.items.length} action(s) · ${open} open · `
    + `${overdue} overdue · ${scope}`
    + (failedCases ? ` · ${failedCases} ${failedCases === 1 ? "case" : "cases"} could not be read. Refresh to retry.`
      : actionState.items.length !== items.length ? ` · ${items.length} shown` : "");
}

async function removeActionRow(item) {
  if (!item) return;
  const { title } = item;
  if (!window.confirm(`Remove "${title}" from the case?`)) return;
  try {
    const response = await fetch(url(
      `/api/cases/${item._caseId}/actions/${encodeURIComponent(item.id)}`),
      { method: "DELETE" });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(payload.detail || response.statusText);
    await loadActions();
    say(`Action removed: ${title}`);
  } catch (error) {
    say(error.message, true);
  }
}

async function addAction() {
  if (!state.openCase) { say("Open a case first", true); return; }
  const title = $("action-title").value.trim();
  if (!title) { say("An action needs a title", true); return; }
  try {
    await apiPost(`/api/cases/${state.openCase.id}/actions`, {
      title, owner: $("action-owner").value, priority: $("action-priority").value,
      type: $("action-type").value,
    });
    $("action-title").value = "";
    await loadActions();
    say("Action added");
  } catch (error) {
    say(error.message, true);
  }
}

/* Every field of an action, as the desktop's action window has them. */
let editingAction = null;

function openActionEditor(item) {
  if (!item) { say("Select an action first", true); return; }
  editingAction = item;
  $("action-modal-title").textContent = item.id ? `Action — ${item.title}` : "New action";
  $("ae-title").value = item.title || "";
  $("ae-status").value = item.status || "todo";
  $("ae-priority").value = item.priority || "medium";
  $("ae-type").value = item.type || "other";
  $("ae-owner").value = item.owner || "unassigned";
  $("ae-person").value = item.intervenant || "";
  $("ae-machine").value = item.machine || "";
  $("ae-date").value = item.date || "";
  $("ae-due").value = item.due || "";
  $("ae-reference").value = item.reference || "";
  $("ae-detail").value = item.detail || "";
  $("ae-observation-row").hidden = !item.observation;
  $("ae-observation-label").textContent = item.id ? "Linked observation" : "Links to the observation you opened";
  $("ae-open-observation").hidden = !item.id;
  $("action-modal").classList.add("show");
  $("ae-title").focus();
}

function newActionWithDetails(observation = null) {
  if (!state.openCase) { say("Open a case first", true); return; }
  openActionEditor({
    _caseId: state.openCase.id, title: observation ? "" : $("action-title").value.trim(),
    owner: observation ? "us" : $("action-owner").value,
    priority: observation ? "medium" : $("action-priority").value,
    type: observation ? "analysis" : $("action-type").value,
    machine: observation?.machine, detail: observation?.description, observation: observation?.id,
  });
}

async function saveActionEditor() {
  if (!editingAction) return;
  const title = $("ae-title").value.trim();
  if (!title) { say("An action needs a title", true); return; }
  const fields = {
    title, status: $("ae-status").value, priority: $("ae-priority").value, type: $("ae-type").value,
    owner: $("ae-owner").value, intervenant: $("ae-person").value.trim(),
    machine: $("ae-machine").value.trim(), date: $("ae-date").value, due: $("ae-due").value,
    reference: $("ae-reference").value.trim(), detail: $("ae-detail").value,
  };
  const target = editingAction;
  // A title-only edit should not resend an independently updated date or field.
  const changed = Object.fromEntries(Object.entries(fields)
    .filter(([key, value]) => value !== (target[key] ?? "")));
  const submit = $("ae-save");
  if (submit.disabled) return;
  submit.disabled = true;
  try {
    const path = `/api/cases/${target._caseId}/actions`;
    if (!target.id) {
      await apiPost(path, { ...fields, observation: target.observation });
    } else if (Object.keys(changed).length) {
      await apiPatch(`${path}/${target.id}`, changed);
    }
    if (editingAction !== target || !$("action-modal").classList.contains("show")) return;
    closeModals();
    await loadActions();
    say(target.id ? `Action saved: ${title}` : `Action added: ${title}`);
  } catch (error) {
    say(error.message, true);
  } finally { submit.disabled = false; }
}

async function toggleAction(item) {
  try {
    await apiPatch(`/api/cases/${item._caseId}/actions/${item.id}`,
      { status: actionClosed(item) ? "todo" : "done" });
    await loadActions();
  } catch (error) {
    say(error.message, true);
  }
}

/* ---------- IOC hunting ---------- */

const iocState = { hits: [], summary: "", rejected: [], hunt: null, list: [], count: 0, offset: 0, pageSize: 250, selected: null, payload: null, revision: 0 };
let iocSourceRequest = 0;

function resetIoc() {
  resetIocGrouping();
  Object.assign(iocState, { hits: [], summary: "", rejected: [], hunt: null, list: [], count: 0, offset: 0,
    pageSize: 250, selected: null, payload: null, revision: iocState.revision + 1 });
  $("ioc-input").value = "";
  $("ioc-summary").textContent = "Nothing scanned yet.";
  $("ioc-history").innerHTML = '<option value="">Saved hunts…</option>';
  renderIoc();
}

/* What the grid shows, for the commands that "respect the filter": the page keeps the search,
   the column filters and the advanced filter, so it tells the server which they are. */
function liveView() {
  return {
    index: state.analysis, recorded_path: currentAnalysis()?.recorded_path,
    search: state.search, filters: state.filters,
    expression: state.expression && (state.expression.children || []).length ? state.expression : null,
    bookmarks_only: state.bookmarksOnly,
  };
}

function iocOptions() {
  return {
    all: $("ioc-all").checked,
    filters: $("ioc-filters").checked,
    subdomains: $("ioc-subdomains").checked,
    limit: Number($("ioc-limit").value) || 250000,
    index: state.analysis, recorded_path: currentAnalysis()?.recorded_path,
    live: liveView(),
  };
}

function iocSummary(payload) {
  const state_ = { complete: "Complete", partial: "Partial", running: "Unfinished — run it again" }[payload.status] || "Unknown state";
  let text = `${state_} · ${Number(payload.scanned).toLocaleString("en-US")} rows read · ${Number(payload.matching_fields).toLocaleString("en-US")} matching fields · ${Number(payload.stored_hits).toLocaleString("en-US")} details kept.`;
  if (payload.truncated) text += " Details limited: the counters cover the whole reading.";
  text += payload.respect_filters ? " Scope: the saved filters." : " Scope: every row of the analyses read.";
  text += ` ${payload.rejected || 0} IOC(s) rejected.`;
  if ((payload.errors || []).length) text += " " + payload.errors.map((item) => `${item.path}: ${item.error}`).join(" ; ");
  return text;
}

/* A hunt, as the desktop shows it: the indicators with their counters, then one page of details. */
function applyHunt(payload) {
  resetIocGrouping();
  iocState.payload = payload;
  iocState.rejected = payload.rejected_lines || [];
  iocState.hunt = payload.hunt;
  iocState.list = payload.list || [];
  iocState.hits = payload.hits || [];
  iocState.count = payload.count || 0;
  iocState.offset = payload.offset || 0;
  iocState.pageSize = payload.page_size || 250;
  iocState.selected = payload.selected || null;
  $("ioc-summary").textContent = iocSummary(payload);
  say($("ioc-summary").textContent);
  renderIoc();
}

async function iocPage(delta, ioc) {
  if (!iocState.hunt || !state.openCase) { say("Hunt first", true); return; }
  const revision = ++iocState.revision;
  const selected = ioc === undefined ? iocState.selected : ioc;
  const offset = ioc === undefined ? Math.max(0, iocState.offset + delta) : 0;
  const params = new URLSearchParams({ offset: String(offset) });
  if (selected) params.set("ioc", String(selected));
  if (ioc !== undefined) iocGrouping.path = [];
  for (const field of iocGrouping.levels) params.append("groups", field);
  if (iocGrouping.path.length) params.set("group_path", JSON.stringify(iocGrouping.path));
  try {
    const payload = await api(`/api/cases/${state.openCase.id}/hunts/${iocState.hunt}?${params}`);
    if (revision !== iocState.revision) return;
    iocState.hits = payload.hits || [];
    iocState.groups = payload.groups;
    iocState.groupSources = payload.group_sources || {};
    iocState.count = payload.count;
    iocState.offset = payload.offset;
    iocState.selected = selected || null;
    renderIoc();
  } catch (error) {
    if (revision === iocState.revision) say(error.message, true);
  }
}

async function stopIocHunt() {
  if (!state.openCase) return;
  try {
    const payload = await apiPost(`/api/cases/${state.openCase.id}/ioc-stop`, {});
    say(payload.stopped ? "Hunt interrupted: incomplete results are discarded; previous saved hunts stay" : "No hunt is running", !payload.stopped && false);
  } catch (error) {
    say(error.message, true);
  }
}

async function exportHunt(summary) {
  if (!state.openCase || !iocState.hunt) { say("Nothing to export: hunt first", true); return; }
  if (await downloadFrom(`/api/cases/${state.openCase.id}/hunts/${iocState.hunt}/export?summary=${summary ? "true" : "false"}`))
    say(summary ? "Hunt summary exported" : "Hunt details exported");
}

async function runIocScan() {
  if (!state.openCase) { say("Open a case first", true); return; }
  const text = $("ioc-input").value;
  if (!text.trim()) { say("Paste at least one indicator", true); return; }
  const revision = ++iocState.revision;
  try {
    const payload = await runTask("scan", { text, ...iocOptions() }, "IOC hunting");
    if (!payload || revision !== iocState.revision) return;
    applyHunt(payload);
    loadHuntHistory();
  } catch (error) {
    if (revision !== iocState.revision) return;
    say(error.message, true);
    $("ioc-summary").textContent = error.message;
  }
}

/* "Import TXT / CSV / TSV": the list is read and put in the box, normalised; the hunt is a separate gesture. */
async function runIocFile(file) {
  if (!state.openCase || !file) return;
  const { id } = state.openCase;
  const body = new FormData();
  body.append("file", file);
  say(`Reading ${file.name}…`);
  try {
    const response = await fetch(url(`/api/cases/${id}/ioc-list`), { method: "POST", body });
    const payload = await response.json();
    if (state.openCase?.id !== id) return;
    if (!response.ok) throw new Error(payload.detail || response.statusText);
    $("ioc-input").value = payload.text;
    const refused = (payload.rejected || []).map((item) => `Line ${item.line}: ${item.reason}`).join(" ; ");
    const message = `${payload.valid} valid IOC(s) · ${payload.duplicates} duplicate(s) · ${payload.rejected_total} line(s) rejected. ${refused}`;
    $("ioc-summary").textContent = message;
    say(message);
  } catch (error) {
    if (state.openCase?.id !== id) return;
    say(error.message, true);
    $("ioc-summary").textContent = error.message;
  }
}

async function loadHuntHistory() {
  if (!state.openCase) return;
  const { id } = state.openCase;
  try {
    const payload = await api(`/api/cases/${id}/hunts`);
    if (state.openCase?.id !== id) return;
    $("ioc-history").innerHTML = '<option value="">Saved hunts…</option>' +
      payload.hunts.map((hunt) => `<option value="${escapeHtml(hunt.name)}">${escapeHtml(caseTime(hunt.started))} · ${hunt.hits} hit(s) · ${escapeHtml(hunt.status)}</option>`).join("");
  } catch (_) { /* an empty list is not an error worth a banner */ }
}

async function openHunt(name) {
  if (!state.openCase || !name) return;
  const revision = ++iocState.revision;
  try {
    const payload = await api(`/api/cases/${state.openCase.id}/hunts/${encodeURIComponent(name)}`);
    if (revision !== iocState.revision) return;
    $("ioc-input").value = payload.text || "";
    applyHunt(payload);
  } catch (error) {
    if (revision === iocState.revision) say(error.message, true);
  }
}

/* Every non-empty line of the box is an indicator: `value`, or `type,value,label` when
   a CSV line names them, which is the shape the desktop accepts too. */
function iocLines() {
  const rows = [];
  for (const raw of ($("ioc-input").value || "").split(/\r?\n/)) {
    const line = raw.trim();
    if (!line) continue;
    const parts = line.split(",").map((part) => part.trim());
    if (parts.length >= 3 && /^(ip|domain|url|hash|md5|sha1|sha256)$/i.test(parts[0])) {
      rows.push({ kind: parts[0].toLowerCase(), value: parts[1], label: parts.slice(2).join(",") });
    } else {
      rows.push({ kind: "", value: parts[0], label: parts.slice(1).join(",") });
    }
  }
  return rows;
}

function iocKind(value) {
  const text = String(value || "");
  if (/^\d{1,3}(\.\d{1,3}){3}$/.test(text)) return "ip";
  if (/^[0-9a-f]{32}$/i.test(text)) return "md5";
  if (/^[0-9a-f]{40}$/i.test(text)) return "sha1";
  if (/^[0-9a-f]{64}$/i.test(text)) return "sha256";
  if (/^https?:\/\//i.test(text)) return "url";
  if (/^[\w.-]+\.[a-z]{2,}$/i.test(text)) return "domain";
  return "text";
}

function renderIoc() {
  $("ioc-prev").disabled = iocState.offset === 0;
  $("ioc-next").disabled = iocState.offset + iocState.pageSize >= iocState.count;
  // The list above the matches: what was asked, and what each indicator found.
  $("ioc-list-rows").innerHTML = iocState.list.length ? iocState.list.map((item) =>
    `<tr data-ioc="${item.id}" class="${iocState.selected === item.id ? "sel" : ""}" title="Show the details of this indicator">
      <td>${escapeHtml(item.kind_label || item.kind)}</td>
      <td title="${escapeHtml(item.original)}">${escapeHtml(item.original)}</td>
      <td title="${escapeHtml(item.value)}">${escapeHtml(item.value)}</td>
      <td>${escapeHtml(item.label || "")}</td>
      <td>${item.fields}</td><td>${item.rows}</td><td>${item.details}</td></tr>`).join("")
    : '<tr><td colspan="7" class="cellnull">Paste a list above, then Hunt.</td></tr>';
  // A line the parser refused is told apart from a line with no hit: it was not searched.
  $("ioc-list-rows").innerHTML += iocState.rejected.map((item) =>
    `<tr title="${escapeHtml(item.reason)}"><td>—</td><td>${escapeHtml(item.value)}</td><td></td><td></td>
      <td>0</td><td>0</td><td>not searched: ${escapeHtml(item.reason)}</td></tr>`).join("");

  if (renderIocGrouped()) return;
  $("ioc-rows").innerHTML = iocState.hits.map((hit, position) =>
    `<tr data-hit="${position}" title="Double-click to open the source row">
     <td>${escapeHtml(caseTime(hit.when))}</td>
     <td title="${escapeHtml(hit.original)}">${escapeHtml(hit.original)}</td>
     <td title="${escapeHtml(hit.analysis_label || "")}">${escapeHtml(hit.analysis_label || "this analysis")}</td>
     <td class="rowid">${escapeHtml(String(hit.row_id))}</td>
     <td>${escapeHtml(hit.column_name || String(hit.column))}</td>
     <td title="${escapeHtml(hit.observed)}">${escapeHtml(hit.observed)}</td>
     <td title="${escapeHtml(hit.excerpt || "")}">${escapeHtml((hit.excerpt || "").slice(0, 160))}</td>
     <td>${escapeHtml(hit.rule)}</td>
     <td class="pinned-right"><button type="button" class="btn" data-ioc-open title="Open the matched record in Analyses">Open in Analyses</button></td></tr>`).join("")
    || '<tr><td colspan="9" class="cellnull">No hit.</td></tr>';
  const first = iocState.count ? iocState.offset + 1 : 0;
  $("ioc-status").textContent = `${first}–${iocState.offset + iocState.hits.length} / ${iocState.count} details`
    + (iocState.selected ? " (one indicator)" : "");
}

async function openIocMatch(row, button = null) {
  const caseId = state.openCase?.id;
  const { hunt, revision } = iocState;
  const hit = iocState.hits[Number(row.dataset.hit)];
  if (!caseId || !hunt || !hit) return;
  const request = ++iocSourceRequest;
  const current = () => state.openCase?.id === caseId && iocState.revision === revision &&
    iocSourceRequest === request && $("tab-findings").classList.contains("active") &&
    $("tab-findings").dataset.tab === "ioc";
  if (button) button.disabled = true;
  try {
    const source = await api(`/api/cases/${caseId}/hunts/${encodeURIComponent(hunt)}/hits/${hit.id}/source`);
    if (!current()) return;
    if (button) await openGridRecord(source.analysis, source.row, "IOC hunting",
      verifiedSource(caseId, source.analysis, source.row, source.recorded_path, source.reference));
    else await openSourceRow(source.analysis, source.row, false, [hit.column_name], null, null, null, source.recorded_path);
  } catch (error) {
    if (state.openCase?.id === caseId && request === iocSourceRequest) say(error.message, true);
  } finally {
    if (button) button.disabled = false;
  }
}

/* ---------- timeline ---------- */

const TIMELINE_COLORS = ["#2d9cdb", "#e6a23c", "#27ae82", "#bb6bd9", "#eb6577", "#56bfc4", "#9fa8da", "#b4a34a"];
const TIMELINE_RECORD_COLUMNS = ["Date UTC", "Analysis", "Source row", "Summary", "Note"];
const timelineState = { offset: 0, text: "", kind: "text", payload: null, dates: {},
                       row: null, source: null, rangeRecords: false,
                       window: null, history: [], hidden: new Set(), start: null, end: null, seq: 0,
                       columnFilters: {}, sort: "date", descending: false, request: null, loading: false,
                       selectedEvent: null, selectedColumn: 3, clockSource: null };
let timelineNoteDraft = null;
let timelineBookmarkWrite = false;
/* The window is a pair of bucket indices, the selection a pair of times: the chart
   can be zoomed without touching the rows, and a duration is the analyst's filter. */

let sourceRowRequest = 0;
let timelineScrollFrame = 0;
let timelineFilterTimer = 0;

function resetTimeline() {
  sourceRowRequest++;
  timelineState.request?.abort();
  clearTimeout(timelineFilterTimer);
  timelineFilterTimer = 0;
  Object.assign(timelineState, {
    offset: 0, text: "", kind: "text", payload: null, dates: {},
    row: null, source: null, window: null, history: [], start: null, end: null, rangeRecords: false,
    columnFilters: {}, sort: "date", descending: false, request: null, loading: false,
    selectedEvent: null, selectedColumn: 3, clockSource: null,
  });
  timelineNoteDraft = null;
  timelineState.seq++;
  timelineState.hidden.clear();
  $("timeline-search").value = "";
  $("timeline-kind").value = "text";
  for (const id of ["timeline-exact", "timeline-bookmarks", "timeline-undated", "timeline-filters"]) {
    $(id).checked = $(id).defaultChecked;
  }
  for (const id of ["timeline-dates", "timeline-rows", "timeline-legend", "timeline-hist",
                    "timeline-window", "timeline-info", "timeline-info-extra", "timeline-selection"]) {
    $(id).textContent = "";
  }
  document.querySelector('[data-act="tl-clear-range"]').disabled = true;
  setTimelineRowActions(false);
  Object.assign(timelineGrouping, { levels: [], path: [], parents: new Map() });
  renderTimelineGroupBar();
  renderTimelineTableHeader(false);
  $("timeline-column-filters").querySelectorAll("input").forEach(input => { input.value = ""; });
  renderTimelineColumnFilterChips();
  document.querySelector(".timeline-clock-options").open = false;
  $("timeline-body").scrollTop = 0;
  $("timeline-group-path").hidden = true;
  $("timeline-key").textContent = "";
  $("timeline-axis").hidden = true;
  renderTimelineLanes([]);
  clearTimelineOverview();
}

function clearTimelineOverview() {
  const canvas = $("timeline-overview-canvas");
  canvas.width = canvas.width; // Reset pixels and the drawing context's transform.
  canvas.onclick = null;
}

async function migrateSourceClocks(detail) {
  const key = `fireblade.timelineDates.${detail.id}`;
  const choices = reviewSetting(key, {});
  if (!Object.keys(choices).length) return;
  for (const source of detail.analyses) {
    if (!source.found || !Object.hasOwn(choices, source.recorded_path)) continue;
    const value = choices[source.recorded_path];
    const choice = typeof value === "string" ? { column: value, timezone: "UTC" } : value;
    await apiPut(`/api/cases/${detail.id}/timeline/clock`, {
      ...choice, recorded_path: source.recorded_path, migrate: true,
    });
    const pending = reviewSetting(key, {});
    if (JSON.stringify(pending[source.recorded_path]) !== JSON.stringify(value)) continue;
    delete pending[source.recorded_path];
    if (Object.keys(pending).length) storeReviewSetting(key, pending);
    else {
      try { browserPreferences.removeItem(key); } catch (_) { /* Browser storage is optional. */ }
    }
  }
}

function renderTimelineDates(payload) {
  const zone = state.openCase?.display_timezone || "UTC";
  const dateLabel = `Date ${zone}`;
  TIMELINE_RECORD_COLUMNS[0] = dateLabel;
  TIMELINE_GROUP_LABELS.day = zone + " day";
  const dateHeader = $("timeline-sort-head").querySelector('[data-timeline-sort="date"]');
  dateHeader.firstChild.nodeValue = dateLabel + " ";
  dateHeader.setAttribute("aria-label", "Sort by " + dateLabel);
  dateHeader.title = "Drag to Group by to group by " + TIMELINE_GROUP_LABELS.day;
  $("timeline-column-filters").querySelector('[data-timeline-column="date"]').setAttribute("aria-label", "Filter " + dateLabel);
  $("timeline-chart-title").querySelector("small").textContent = zone;
  $("timeline-axis").setAttribute("aria-label", zone + " time axis");
  renderTimelineClocks(payload);
}

function clockReadingLabel(status, zone, offsetSeconds) {
  const descriptions = {
    explicit: "Recorded zone", declared_utc: "UTC declared by the column", declared_zone: "Zone declared by the column", epoch: "Encoded UTC instant",
    assumed: "Assumed zone", repeated: "Repeated local time · later occurrence shown",
    gap: "Local time did not occur", date_only: "Date only · midnight used for placement",
    conflict: "Offset conflicts with the column's declared zone", invalid: "Unrecognized or ambiguous date or zone",
  };
  let readingZone = zone;
  if (Number.isInteger(offsetSeconds) && zone && !/^(?:UTC(?:[+-]|$)|[+-])/.test(zone)) {
    const absolute = Math.abs(offsetSeconds);
    const hours = String(Math.floor(absolute / 3600)).padStart(2, "0");
    const minutes = String(Math.floor(absolute / 60) % 60).padStart(2, "0");
    const seconds = absolute % 60;
    readingZone += ` (UTC${offsetSeconds < 0 ? "-" : "+"}${hours}:${minutes}${seconds ? ":" + String(seconds).padStart(2, "0") : ""})`;
  }
  return [descriptions[status], readingZone].filter(Boolean).join(" · ");
}

function renderTimelineClocks(payload) {
  const box = $("timeline-dates");
  if (!box.parentElement.open) { box.replaceChildren(); return; }
  const sources = payload?.sources || [];
  const chooseSource = sources.length > 12;
  const current = sources.find(item => item.id === timelineState.clockSource) || sources[0];
  const sourcePicker = chooseSource ? `<label>Source <select class="select" id="timeline-clock-source">
    ${sources.map(source => `<option value="${source.id}" ${source === current ? "selected" : ""}>${escapeHtml(source.name)}</option>`).join("")}
    </select></label>` : "";
  const items = (chooseSource ? [current] : sources).map((source) => {
    const analysis = source.id;
    const chosen = source.chosen || "auto";
    const zone = source.timezone || "UTC";
    const options = [
      `<option value="auto" ${chosen === "auto" ? "selected" : ""}>detected${source.column_name ? ": " + escapeHtml(source.column_label || source.column_name) : ""}</option>`,
      `<option value="none" ${chosen === "none" ? "selected" : ""}>no date (correlation only)</option>`,
    ];
    if (source.split) {
      options.push(`<option value="split" ${chosen === "split" ? "selected" : ""}>date + time (separate columns)</option>`);
    }
    (source.headers || []).forEach((name, position) => {
      const label = (source.labels && source.labels[position]) || name;
      options.push(`<option value="${escapeHtml(name)}" ${chosen === name ? "selected" : ""}>${escapeHtml(label)}</option>`);
    });
    const help = source.date_help?.[chosen === "auto" ? source.column_name : chosen];
    const fields = source.clock_fields || [];
    const counts = `${source.dated} dated · ${source.undated} undated`;
    const alternatives = chosen === "auto" && fields.length > 1 ? `First valid clock per row: ${fields.join(", ")}` : "";
    const example = source.example;
    const display = state.openCase?.display_timezone || "UTC";
    const steps = example ? [
      ["Source value", example.raw],
      [example.assumed ? "Assumed source zone" : "Source clock", clockReadingLabel(example.status, example.zone, example.offset_seconds)],
      ["UTC", instantLabel(example.ns, "UTC")],
      [`Case time · ${display}`, instantLabel(example.ns, display)],
    ] : [];
    const preview = steps.length ? `<ol class="clock-preview" aria-label="Source clock conversion">${steps.map(([label, value]) =>
      `<li><small>${escapeHtml(label)}</small><span>${escapeHtml(value)}</span></li>`).join("")}</ol>` : "";
    const assumption = source.naive ? `${source.naive} without a source offset · using ${zone}` : "";
    return `<div class="tsrc"><span class="tname" title="${escapeHtml(source.original || source.name)}">${escapeHtml(source.name)}</span>
      <select class="select" data-source="${analysis}" aria-label="Date column for ${escapeHtml(source.name)}">${options.join("")}</select>
      <label>Assume time zone <input type="text" class="search timeline-source-zone" data-timeline-zone="${analysis}"
        aria-label="Time zone for ${escapeHtml(source.name)}" list="timeline-zones" value="${escapeHtml(zone)}"
        title="Named zone such as Europe/Paris or fixed offset such as UTC+01:00"></label>
      <label>Numeric date order <select class="select" data-timeline-order>
        <option value="auto">Automatic</option>
        <option value="dmy" ${source.date_order === "dmy" ? "selected" : ""}>Day/month/year</option>
        <option value="mdy" ${source.date_order === "mdy" ? "selected" : ""}>Month/day/year</option>
      </select></label>
      <span class="tdates-description" title="${escapeHtml(alternatives || counts)}">${escapeHtml([help || counts, alternatives && `${fields.length} clock fields`, assumption].filter(Boolean).join(" · "))}</span>${preview}</div>`;
  }).join("");
  box.innerHTML = sourcePicker + (items || '<p class="note">Build the timeline to see its source clocks.</p>');
}

async function applyTimelineDates(event) {
  const card = event.target.closest(".tsrc");
  if (!card || !state.openCase) return;
  const select = card.querySelector("select[data-source]");
  const input = card.querySelector("[data-timeline-zone]");
  const order = card.querySelector("[data-timeline-order]");
  const source = timelineState.payload?.sources.find(item => item.id === Number(select.dataset.source));
  if (!source) return;
  const caseId = state.openCase.id;
  select.disabled = input.disabled = order.disabled = true;
  try {
    await apiPut(`/api/cases/${caseId}/timeline/clock`, {
      recorded_path: source.clock_path, column: select.value, timezone: input.value.trim() || "UTC",
      date_order: order.value,
    });
    if (caseId !== state.openCase?.id) return;
    timelineState.dates = {};
    timelineState.window = null;
    timelineState.start = timelineState.end = null;
    timelineState.history = [];
    await loadTimeline(true);
  } catch (error) {
    if (caseId === state.openCase?.id) {
      say(error.message, true);
      renderTimelineDates(timelineState.payload);
    }
  } finally { select.disabled = input.disabled = order.disabled = false; }
}

/* One timeline entry, opened in its own analysis: the value the evidence holds. */
async function openSourceRow(index, rowId, copy = false, fields = [], resolved = null, reopen = null, openVerified = null, sourcePath = null) {
  if (!state.openCase) return;
  const caseId = state.openCase.id;
  const revision = caseOpenRevision;
  const recordedPath = sourcePath || resolved?.recorded_path ||
    state.openCase.analyses.find(item => item.index === index)?.recorded_path;
  const request = ++sourceRowRequest;
  const current = () => request === sourceRowRequest && state.openCase?.id === caseId &&
    caseOpenRevision === revision && $("source-row-modal").classList.contains("show");
  $("source-row-title").textContent = "The source line";
  $("source-row-grid").disabled = true;
  $("source-row-grid").onclick = null;
  $("source-row-grid").textContent = "Show in Analyses";
  $("source-row-status").hidden = !reopen;
  $("source-row-status").textContent = reopen ? "This analysis is closed. Its source is kept in the case." : "";
  $("copy-evidence-link").disabled = true;
  $("copy-evidence-link").onclick = null;
  $("evidence-link-value").hidden = true;
  $("source-row-list").reviewDateContext = null;
  $("source-row-list").innerHTML = '<div class="emptygrid">Reading the row…</div>';
  $("source-row-modal").classList.add("show");
  try {
    const payload = await readSourceProof(caseId, index, rowId, recordedPath, resolved?.reference);
    if (!current()) return;
    const location = reopen ? `line ${payload.reference.line}` : `row ${payload.row_id}`;
    $("source-row-title").textContent = `${payload.label} — ${location}`;
    const showGrid = $("source-row-grid");
    showGrid.disabled = index == null && !reopen;
    if (reopen) showGrid.textContent = "Reopen source in Analyses";
    const show = async () => {
      if (reopen) {
        const active = () => state.openCase?.id === caseId && showGrid.onclick === show &&
          $("source-row-modal").classList.contains("show");
        if (active()) {
          showGrid.disabled = true;
          try { await reopen(active); }
          catch (error) { if (active()) say(error.message, true); }
          finally { if (active()) showGrid.disabled = false; }
        }
        return;
      }
      if (!current()) return;
      if (openVerified) {
        try { await openVerified(current); }
        catch (error) { say(error.message, true); }
        return;
      }
      closeModals();
      try { await openVerifiedSource(payload, caseId, "Source row"); }
      catch (error) { if (state.openCase?.id === caseId) say(error.message, true); }
    };
    showGrid.onclick = show;
    $("source-row-list").reviewDateContext = payload;
    if (payload.reference) {
      $("copy-evidence-link").disabled = false;
      $("copy-evidence-link").onclick = async () => {
        try {
          await readSourceProof(caseId, index, rowId, recordedPath, payload.reference);
          if (current()) await copyEvidenceLink(caseId, {...payload.reference, columns: fields});
        } catch (error) { if (current()) say(error.message, true); }
      };
      if (copy) await copyEvidenceLink(caseId, payload.reference);
      if (!current()) return;
    }
    const conversions = (payload.date_conversions || []).filter(spec => fields.includes(spec.name))
      .map(spec => `<p><b>${escapeHtml(spec.name)}</b> uses ${escapeHtml(spec.columns.join(" + "))}
        (${escapeHtml(spec.format || "iso")}, timezone ${escapeHtml(spec.timezone_column || spec.timezone || "UTC")}).</p>`).join("");
    $("source-row-list").innerHTML = conversions + provenanceSummary(payload.provenance)
      + (index == null ? "" : reviewDateRows(payload.columns, payload.values, payload.date_help))
      + payload.columns.map((name, position) => {
      const value = payload.values[position];
      if (payload.columns.length > 128 && (value === null || value === "")) return "";
      const shown = value === null || value === "" ? "(empty)" : String(value).slice(0, 160);
      return `<div class="analysis-line${fields.includes(name) ? " field-evidence" : ""}"><span class="analysis-name">${escapeHtml(name)}</span>
        <span class="pin" title="${escapeHtml(value === null ? "" : String(value))}">${escapeHtml(shown)}</span></div>`;
    }).join("");
    $("source-row-list").querySelector(".field-evidence")?.scrollIntoView({block: "nearest"});
  } catch (error) {
    if (!current()) return;
    $("source-row-list").innerHTML = "";
    say(error.message, true);
  }
}

function instantLabel(ns, zone = state.openCase?.display_timezone || "UTC") {
  // Decimal strings carry source precision across JSON and JavaScript's Number boundary.
  if (typeof ns === "string") {
    const value = BigInt(ns);
    const fraction = ((value % 1000000000n) + 1000000000n) % 1000000000n;
    const iso = new Date(Number((value - fraction) / 1000000n)).toISOString();
    return caseTime(iso.slice(0, -5) + (fraction ? "." + String(fraction).padStart(9, "0") : "") + "Z", zone);
  }
  return caseTime(new Date(Number(ns) / 1e6), zone);
}

/* The sources still shown: a lane or a legend chip that hides one removes its events from the list
   and the counts too, as the desktop's lanes do, not only from the chart. */
function timelineVisibleSources() {
  const sources = (timelineState.payload && timelineState.payload.sources) || [];
  if (!timelineState.hidden.size || !sources.length) return null;
  return sources.filter((item) => !timelineState.hidden.has(item.id)).map((item) => item.id);
}

const timelineNative = (() => {
  let requested = false, mounted = false, source = null, pending = null, built = null, generation = 0;
  const active = () => $("tab-timeline").classList.contains("active");
  const button = $("timeline-native-toggle");

  function detach(reload = false) {
    if (!mounted) return;
    $("search-results-view").before($("analysis-bar"), $("analysis-view"));
    $("analysis-bar").hidden = true;
    $("analysis-view").style.display = "none";
    $("analysis-view").setAttribute("aria-labelledby", "tab-analyses");
    $("import-layout").hidden = false;
    $("timeline-native-grid").hidden = true;
    $("timeline-classic-grid").hidden = $("timeline-pager").hidden = false;
    mounted = false;
    resultGrid.release(reload);
  }

  async function refresh() {
    if (!requested || !active() || !state.openCase || timelineState.loading) return;
    const caseId = state.openCase.id, revision = caseOpenRevision;
    const options = timelineQuery();
    const key = JSON.stringify([caseId, revision, generation, options]);
    if (pending || (mounted && built === key)) return;
    const task = pending = {key};
    $("timeline-native-status").textContent = "Preparing event grid in background…";
    try {
      const grid = await runTask("timeline-grid", options, "Timeline event grid", caseId, {show: false});
      if (!requested || !active() || caseOpenRevision !== revision || state.openCase?.id !== caseId) return;
      if (!grid) {
        $("timeline-native-status").textContent = "Event grid preparation stopped.";
        return;
      }
      if (key !== JSON.stringify([caseId, revision, generation, timelineQuery()])) {
        pending = null;
        refresh();
        return;
      }
      const view = mounted ? structuredClone(currentViewFields()) : null;
      resultGrid.select(grid);
      if (view) applyViewFields(view);
      const target = $("timeline-native-grid"), pane = $("timeline-view").parentElement;
      pane.classList.remove("split-timeline");
      target.append($("analysis-bar"), $("analysis-view"));
      target.hidden = $("analysis-bar").hidden = false;
      $("analysis-view").style.display = "flex";
      $("analysis-view").setAttribute("aria-labelledby", "tab-timeline");
      $("import-layout").hidden = true;
      $("timeline-classic-grid").hidden = $("timeline-pager").hidden = true;
      mounted = true;
      built = key;
      if (await loadRows(true) && pending === task) $("timeline-native-status").textContent = "";
    } catch (error) {
      if (requested && active() && state.openCase?.id === caseId) $("timeline-native-status").textContent = error.message;
    } finally {
      if (pending === task) pending = null;
    }
  }

  button.addEventListener("click", () => {
    requested = !requested;
    source = state.openCase?.id;
    button.setAttribute("aria-pressed", String(requested));
    button.textContent = requested ? "Timeline list" : "Analyses grid";
    if (requested) refresh();
    else {
      detach(false);
      $("timeline-native-status").textContent = "";
      if (copyPrefs.timeline !== "tab") showTab("timeline");
    }
  });

  function enter() {
    if (source !== state.openCase?.id) {
      detach(false);
      requested = false;
      button.setAttribute("aria-pressed", "false");
      button.textContent = "Analyses grid";
      $("timeline-native-status").textContent = "";
    }
    if (mounted) {
      $("analysis-view").style.display = "flex";
      $("analysis-view").setAttribute("aria-labelledby", "tab-timeline");
      $("analysis-bar").hidden = false;
    }
    refresh();
  }

  return {enter, leave: () => detach(true), refresh, invalidate: () => { generation++; }, requested: () => requested && source === state.openCase?.id};
})();

function timelineQuery() {
  const { text, kind, start, end, columnFilters, sort, descending } = timelineState;
  const groups = timelineState.rangeRecords && timelineState.start !== null
    ? timelineGrouping.levels.slice(0, timelineGrouping.path.length) : timelineGrouping.levels;
  const respect = $("timeline-filters").checked;
  return {
    text, kind, start, end, sort, descending, column_filters: columnFilters,
    exact: $("timeline-exact").checked,
    bookmarks: $("timeline-bookmarks").checked,
    include_undated: $("timeline-undated").checked,
    respect_filters: respect,
    live: respect ? (resultGrid.originLive() || liveView()) : null,
    dates: Object.keys(timelineState.dates).length ? timelineState.dates : null,
    sources: timelineVisibleSources(),
    groups,
    group_path: timelineGrouping.path,
  };
}

function timelineParams(options) {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(options)) {
    if (value === null || value === undefined || value === "") continue;
    if (key === "groups") value.forEach(field => params.append(key, field));
    else if (key === "sources") params.set(key, value.join(","));
    else params.set(key, typeof value === "object" ? JSON.stringify(value) : String(value));
  }
  return params;
}

async function loadTimeline(reset, force, background = false, viewport = null) {
  const caseId = state.openCase?.id;
  if (!caseId) return;
  if (force) timelineNative.invalidate();
  const sliding = viewport && viewport.scrollTop === undefined;
  if (!sliding) {
    clearTimeout(timelineFilterTimer);
    timelineFilterTimer = 0;
  }
  const probe = !force && !timelineState.payload && !background;
  const bins = Math.max(1, Math.min(120, Math.floor((($("timeline-hist").clientWidth || 800) - 6) / 25)));
  const offset = viewport?.offset ?? (reset ? 0 : timelineState.offset);
  const options = { ...timelineQuery(), offset, bins };
  // Reads overlap (a search typed while a window loads): only the latest one may paint, or a slower
  // earlier answer would put an older state back on the screen.
  const mine = ++timelineState.seq;
  timelineState.request?.abort();
  const controller = new AbortController();
  timelineState.request = controller;
  timelineState.loading = true;
  let rendered = false;
  try {
    let payload = force
      ? await runTask("timeline", { ...options, rebuild: true }, "Timeline")
      : await apiAbortable(`/api/cases/${caseId}/timeline?${timelineParams(
        { ...options, rows_only: Boolean(sliding), reuse_only: probe })}`, controller.signal);
    if (payload?.needs_build && mine === timelineState.seq) {
      payload = await runTask("timeline", options, "Timeline");
    }
    if (!payload || mine !== timelineState.seq) return;
    if (offset > 0 && !(payload.groups ?? payload.rows).length) {
      return await loadTimeline(true, false, background);
    }
    const previousWindow = sliding ? timelineScrollGeometry() : null;
    const anchorTop = previousWindow?.rowTop(previousWindow.first);
    const box = $("timeline-body");
    const atTop = box.scrollTop <= 1;
    const atBottom = box.scrollTop + box.clientHeight >= box.scrollHeight - 1;
    timelineState.offset = payload.offset ?? offset;
    timelineState.payload = sliding ? { ...timelineState.payload, ...payload } : payload;
    if (sliding) {
      renderTimelineRows(timelineState.payload, true);
      const nextWindow = timelineScrollGeometry();
      if (atTop) box.scrollTop = 0;
      else if (atBottom) box.scrollTop = box.scrollHeight;
      else if (previousWindow && nextWindow) {
        box.scrollTop += (nextWindow.rowTop(previousWindow.first) - anchorTop) / nextWindow.scale;
      }
    } else {
      renderTimelineLanes(payload.sources);
      renderTimeline(payload, !reset && !force && !viewport);
      if (viewport || reset) box.scrollTop = viewport?.scrollTop ?? 0;
    }
    rendered = true;
    return true;
  } catch (error) {
    if (mine === timelineState.seq && error.name !== "AbortError") say(error.message, true);
  } finally {
    if (mine === timelineState.seq) {
      timelineState.request = null;
      timelineState.loading = false;
      if (rendered && !sliding) {
        scrollTimelineRows();
        timelineNative.refresh();
      }
    }
  }
}

function renderTimelineLanes(sources) {
  const lane = $("timeline-lane");
  const previous = lane.value;
  lane.innerHTML = '<option value="">All lanes</option>'
    + sources.map((source) => `<option value="${source.id}">${escapeHtml(source.name)}</option>`).join("");
  if (sources.some((source) => String(source.id) === previous)) lane.value = previous;
}

function renderTimeline(payload, preserveSelection = true) {
  const hasRange = timelineState.start !== null;
  document.querySelector('[data-act="tl-clear-range"]').disabled = !hasRange;
  $("timeline-selection").textContent = hasRange
    ? `${instantLabel(timelineState.start)} → ${instantLabel(timelineState.end)}` : "All dates";
  renderTimelineDates(payload);
  const shown = payload.sources.map((source, index) => ({ source, index }))
    .filter(({ source }) => !timelineState.hidden.has(source.id));
  const legend = $("timeline-legend");
  const focusedSource = document.activeElement?.dataset.tlSourceChip;
  legend.innerHTML = payload.sources.map((source, index) => {
    const off = timelineState.hidden.has(source.id);
    return `<button type="button" class="chip${off ? " off" : ""}" data-tl-source-chip="${source.id}"
      aria-pressed="${!off}" title="${off ? "Show this source again" : "Hide this source"}"
      style="${off ? "opacity:.55" : ""}"><span class="swatch" style="background:${TIMELINE_COLORS[index % TIMELINE_COLORS.length]}"></span>${escapeHtml(source.name)} · ${source.dated} dated / ${source.rows} row(s)</button>`;
  }).join("");
  legend.querySelectorAll("[data-tl-source-chip]").forEach((chip) => {
    if (chip.dataset.tlSourceChip === focusedSource) chip.focus({ preventScroll: true });
    chip.addEventListener("click", () => {
      const id = Number(chip.dataset.tlSourceChip);
      if (timelineState.hidden.has(id)) timelineState.hidden.delete(id);
      else timelineState.hidden.add(id);
      loadTimeline(true);
    });
  });

  const hist = payload.histogram;
  const box = $("timeline-hist");
  if (!hist || !hist.rows.length) {
    box.onmousedown = box.onmousemove = box.onmouseup = box.onclick = box.onkeydown = box.onwheel = box.ondblclick = null;
    box.innerHTML = '<div class="emptygrid">No dated row to chart.</div>';
    $("timeline-window").textContent = "";
    clearTimelineOverview();
  } else {
    box.innerHTML = timelineBars(hist, shown);
    drawOverview(hist);
    timelineWindowLabel(hist);
    timelineDrag(box, hist);
  }
  renderTimelineAxis(hist);

  const correlation = timelineState.text
    ? `${$("timeline-kind").selectedOptions[0].textContent} ${$("timeline-exact").checked ? "matches" : "contains"} “${timelineState.text}” · ` : "";
  const sourceIds = new Set((hist?.rows || []).map(([id]) => id));
  const names = payload.sources.filter(item => sourceIds.has(item.id)).map(item => item.name);
  const scope = names.slice(0, 3).join(", ") + (names.length > 3 ? ` and ${names.length - 3} more` : "");
  $("timeline-key").textContent = hist?.rows.length
    ? correlation + (hasRange ? `${payload.extent.dated.toLocaleString()} dated records · ${scope}`
        : "Select a bar to see its records. Colors identify analyses. Drag across bars for a range.")
    : correlation + "No dated records in this view.";
  renderTimelineRows(payload, preserveSelection);
  say(`Timeline: ${payload.extent.rows} row(s), ${payload.extent.dated} dated`, false, "timeline");
}

function renderTimelineRows(payload, preserveSelection) {
  if (renderTimelineGrouped(payload)) return;
  const selectedEvent = payload.rows.find((row) =>
    row[0] === timelineState.source && row[1] === timelineState.row);
  const selected = Boolean(selectedEvent || (preserveSelection && timelineState.selectedEvent));
  if (selectedEvent) timelineState.selectedEvent = selectedEvent;
  if (!selected) clearTimelineRecordSelection();
  const rowLabel = (rowId, sourceId) => {
    const source = payload.sources.find(item => item.id === sourceId);
    if (!source) return `Row ${rowId}`;
    const namesakes = payload.sources.filter(item => item.name === source.name);
    let label = source.name;
    if (namesakes.length > 1) {
      const uniquePath = source.original && !namesakes.some(item =>
        item.id !== source.id && item.original === source.original);
      label = uniquePath ? source.original : `${source.name} (source ${source.id + 1})`;
    }
    return `Row ${rowId} · ${label}`;
  };
  $("timeline-info-extra").textContent = selected
    ? rowLabel(timelineState.row, timelineState.source) : "";
  setTimelineRowActions(selected);
  const markup = payload.rows.map((row) => {
    const [source, rowId, timeNs, sourceTime, summary, note, bookmarked, assumedZone, field, exactNs, clockStatus, clockZone, clockOffset] = row;
    const analysis = payload.sources.find(item => item.id === source);
    const color = TIMELINE_COLORS[Math.max(0, payload.sources.indexOf(analysis)) % TIMELINE_COLORS.length];
    const assumption = assumedZone && `No source offset; interpreted in ${analysis?.timezone || "UTC"}`;
    const reading = clockReadingLabel(clockStatus, clockZone, clockOffset);
    const dateTitle = [field || analysis?.column_label, sourceTime, reading || assumption].filter(Boolean).join(" · ");
    return `<tr class="${source === timelineState.source && rowId === timelineState.row ? "sel" : ""}" data-tl-row="${rowId}" data-tl-source="${source}" title="Open the source line">
      <td title="${escapeHtml(dateTitle)}">${timeNs === null ? "(undated)" : escapeHtml(instantLabel(exactNs ?? timeNs))}
        ${field ? `<small>${escapeHtml([field, reading || assumption].filter(Boolean).join(" · "))}</small>` : ""}</td>
      <td title="${escapeHtml(analysis?.original || analysis?.name || "")}"><span class="timeline-date-swatch" style="background:${color}"></span>${escapeHtml(analysis?.name || String(source))}</td>
      <td class="rowid"><button type="button" class="timeline-row-link" data-grid-record
        aria-label="Show row ${rowId} in Analyses" title="Show this record in the Analyses grid">Row ${rowId} ↗</button></td>
      <td title="${escapeHtml(summary)}">${bookmarked ? "\u2605 " : ""}${escapeHtml(summary)}</td>
      <td data-row-note title="Double-click to edit the row note">${escapeHtml(bookmarkNoteText(note))}</td></tr>`;
  }).join("");
  renderTimelineWindow(payload, markup, payload.rows.length, 5);
  $("timeline-rows").querySelectorAll("tr[data-tl-row]").forEach((node, index) => {
    const select = (event) => {
      // One click selects the row, a double click opens it: the desktop's own
      // gesture, and "Open the source row" does the same on the selection.
      $("timeline-rows").querySelectorAll("tr.sel").forEach((row) => row.classList.remove("sel"));
      node.classList.add("sel");
      timelineState.row = Number(node.dataset.tlRow);
      timelineState.source = Number(node.dataset.tlSource);
      timelineState.selectedEvent = payload.rows[index];
      timelineState.selectedColumn = event.target.closest("td")?.cellIndex ?? 3;
      setTimelineRowActions(true);
      $("timeline-info-extra").textContent =
        rowLabel(timelineState.row, timelineState.source);
    };
    node.addEventListener("click", select);
    node.addEventListener("contextmenu", event => {
      if (!event.target.closest("td")) return;
      event.preventDefault();
      select(event);
      const menu = openMenu("timeline-record");
      if (menu) placePopup(menu, event.clientX, event.clientY);
    });
    node.querySelector("[data-grid-record]").onclick = () => {
      const analysis = payload.sources.find(item => item.id === Number(node.dataset.tlSource));
      const rowId = Number(node.dataset.tlRow) + analysis.row_offset;
      const caseId = state.openCase?.id;
      const verified = verifiedSource(caseId, analysis.analysis_index, rowId, analysis.recorded_path);
      openGridRecord(analysis.analysis_index, rowId, "Timeline", verified)
        .catch(error => { if (state.openCase?.id === caseId) say(error.message, true); });
    };
    node.addEventListener("dblclick", event => {
      if (event.target.closest("[data-row-note]")) editTimelineBookmarkNote();
      else if (!event.target.closest("button")) openSelectedTimelineRow();
    });
  });

  const from = payload.count ? timelineState.offset + 1 : 0;
  const to = Math.min(timelineState.offset + payload.rows.length, payload.count);
  $("timeline-info").textContent = `${from}\u2013${to} / ${payload.count} event(s) — ${payload.extent.dated} dated`;
}

function timelineVirtualRowHeight(payload) {
  // Browsers cap scrollable height, even though the query can hold many more events.
  return Math.min(payload.groups ? 26 : 30, 12000000 / Math.max(1, payload.count));
}

function renderTimelineWindow(payload, markup, size, columns) {
  const spacer = (count) => count > 0
    ? `<tr class="grid-spacer" aria-hidden="true"><td colspan="${columns}" style="height:${Math.floor(count * timelineVirtualRowHeight(payload))}px"></td></tr>`
    : "";
  const offset = timelineState.offset;
  $("timeline-rows").innerHTML =
    spacer(offset) + markup + spacer(payload.count - offset - size);
}

function updateTimelineColumnFilters() {
  const entries = [...$("timeline-column-filters").querySelectorAll("[data-timeline-column]")]
    .map(input => [input.dataset.timelineColumn, input.value.trim()]).filter(([, value]) => value);
  timelineState.columnFilters = Object.fromEntries(entries);
  timelineGrouping.parents.clear();
  renderTimelineColumnFilterChips();
}

function renderTimelineColumnFilterChips() {
  const entries = Object.entries(timelineState.columnFilters);
  $("timeline-column-clear").hidden = !entries.length;
  $("timeline-filter-chips").innerHTML = entries.map(([field, value]) => {
    const input = $("timeline-column-filters").querySelector(`[data-timeline-column="${field}"]`);
    const label = input.getAttribute("aria-label").replace(/^Filter /, "");
    const description = `${label}: ${value}`;
    return `<span class="gchip" title="${escapeHtml(description)}"><span class="gname">${escapeHtml(description)}</span>
      <button type="button" class="gx" data-timeline-remove-filter="${field}" aria-label="Remove ${label} filter">×</button></span>`;
  }).join("");
}

function installTimelineColumns() {
  const fields = $("timeline-column-filters");
  fields.addEventListener("input", () => {
    updateTimelineColumnFilters();
    clearTimeout(timelineFilterTimer);
    timelineFilterTimer = setTimeout(() => loadTimeline(true), 260);
  });
  fields.addEventListener("keydown", event => {
    if (event.key === "Enter") loadTimeline(true);
  });
  $("timeline-column-clear").addEventListener("click", () => {
    fields.querySelectorAll("input").forEach(input => { input.value = ""; });
    updateTimelineColumnFilters();
    loadTimeline(true);
  });
  $("timeline-filter-chips").addEventListener("click", event => {
    const field = event.target.closest("[data-timeline-remove-filter]")?.dataset.timelineRemoveFilter;
    if (!field) return;
    fields.querySelector(`[data-timeline-column="${field}"]`).value = "";
    updateTimelineColumnFilters();
    loadTimeline(true);
  });
  $("timeline-sort-head").addEventListener("click", event => {
    const sort = event.target.closest("[data-timeline-sort]")?.dataset.timelineSort;
    if (!sort) return;
    timelineState.descending = sort === timelineState.sort && !timelineState.descending;
    timelineState.sort = sort;
    timelineGrouping.parents.clear();
    loadTimeline(true);
  });
}

function timelineScrollGeometry() {
  const payload = timelineState.payload;
  const size = (payload.groups ?? payload.rows).length;
  const box = $("timeline-body");
  if (!size || !box.clientHeight) return null;
  const start = timelineState.offset;
  const end = start + size;
  const firstIndex = start ? 1 : 0; // the top spacer is outside the result window
  const rows = $("timeline-rows").rows;
  const bounds = box.getBoundingClientRect();
  const scale = bounds.height / box.offsetHeight;
  const top = rows[firstIndex].getBoundingClientRect().top;
  const bottom = rows[firstIndex + size - 1].getBoundingClientRect().bottom;
  const estimate = timelineVirtualRowHeight(payload) * scale;
  function rowTop(position) {
    if (position < start) return top + (position - start) * estimate;
    if (position >= end) return bottom + (position - end) * estimate;
    return rows[firstIndex + position - start].getBoundingClientRect().top;
  }
  function at(y) {
    if (y < top) return Math.max(0, start + Math.floor((y - top) / estimate));
    if (y >= bottom) return Math.min(payload.count - 1, end + Math.floor((y - bottom) / estimate));
    let low = 0, high = size - 1;
    while (low < high) {
      const mid = Math.floor((low + high) / 2);
      if (rows[firstIndex + mid].getBoundingClientRect().bottom <= y) low = mid + 1;
      else high = mid;
    }
    return start + low;
  }
  const viewTop = bounds.top + box.clientTop * scale;
  return { first: at(viewTop + $("timeline-table-head").getBoundingClientRect().height),
    last: at(viewTop + box.clientHeight * scale - 1), end, rowTop, scale };
}

function scrollTimelineRows() {
  if (timelineScrollFrame || timelineState.loading || timelineFilterTimer) return;
  timelineScrollFrame = requestAnimationFrame(async () => {
    timelineScrollFrame = 0;
    const payload = timelineState.payload;
    if (!payload || timelineState.loading || timelineFilterTimer || payload.count <= payload.page_size) return;
    const window = timelineScrollGeometry();
    if (!window) return;
    const start = timelineState.offset;
    if ((!start || window.first >= start + 16)
      && (window.end >= payload.count || window.last < window.end - 16)) return;
    const offset = Math.min(payload.count - payload.page_size, Math.max(0, window.first - 60));
    if (offset !== start && await loadTimeline(false, false, false, { offset })) scrollTimelineRows();
  });
}

/* ---------- the timeline chart, by hand ----------
   The desktop's timeline zooms, pans, fits, goes back, isolates a source and lets the
   analyst select a duration. The chart here is built from the same histogram; the
   window is a pair of buckets, the selection a pair of times, and the rows follow the
   selection because that is the filter the analyst asked for. */

/* The window by two dates, the way the desktop's "Duration…" asks for them. The
   dates are read as the rows are: ISO, and the end of the day when only a day is given. */
async function timelineDuration() {
  const payload = timelineState.payload;
  if (!payload || !payload.extent) { say("Build the timeline first", true); return; }
  if (payload.extent.start === null) { say("No dated event; choose a date column first", true); return; }
  const zone = state.openCase?.display_timezone || "UTC";
  const first = payload.histogram?.ns?.[0] ?? payload.extent.start;
  const last = payload.histogram?.ns?.[1] ?? payload.extent.end;
  const band = (ns) => instantLabel(ns).replace(" ", "T");
  const from = await ask({ title: `Time range (${zone})`,
                           label: `From (${zone}, ISO date or time with optional offset)`, value: band(first) });
  if (from === null) return;
  const to = await ask({ title: `Time range (${zone})`,
                         label: `To (${zone}, inclusive)`, value: band(last) });
  if (to === null) return;
  let bounds;
  try {
    const params = new URLSearchParams({ start: from.trim() || band(first), end: to.trim() || band(last) });
    bounds = await api(`/api/cases/${state.openCase.id}/timeline/range?${params}`);
  } catch (error) { say(error.message, true); return; }
  if (BigInt(bounds.start) > BigInt(bounds.end)) {
    say("Those dates do not make a duration", true);
    return;
  }
  timelineState.rangeRecords = false;
  timelineState.start = bounds.start;
  timelineState.end = bounds.end;
  if (await loadTimeline(true)) {
    say(`Duration: ${band(timelineState.start)} → ${band(timelineState.end)}`);
  }
}

function setTimelineRowActions(enabled) {
  for (const action of ["timeline-open-row", "timeline-tag-row"]) {
    document.querySelector(`[data-act="${action}"]`).disabled = !enabled;
  }
  $("timeline-record-actions").disabled = !enabled || timelineBookmarkWrite;
}

function clearTimelineRecordSelection() {
  Object.assign(timelineState, { row: null, source: null, selectedEvent: null, selectedColumn: 3 });
}

function selectedTimelineRecord() {
  const { row } = timelineState;
  const caseId = state.openCase?.id;
  if (!caseId || !row) return null;
  const source = timelineState.payload?.sources.find(item => item.id === timelineState.source);
  return { caseId, row: row + (source?.row_offset || 0), analysis: source?.analysis_index ?? timelineState.source,
    recordedPath: source?.recorded_path };
}

function selectedTimelineEvidence() {
  const record = selectedTimelineRecord();
  const data = timelineState.selectedEvent;
  if (!record || !data || $("timeline-record-actions").disabled) return null;
  const source = timelineState.payload.sources.find(item => item.id === timelineState.source);
  const [, row, ns, , summary, rawNote, bookmarked, , , exactNs] = data;
  const note = bookmarkNoteText(rawNote);
  const sourceName = source?.name || "Analysis";
  return {
    ...record, sourceName, recordedPath: source?.recorded_path, note, bookmarked,
    values: [ns === null ? "(undated)" : instantLabel(exactNs ?? ns), sourceName, row, summary, note],
    column: timelineState.selectedColumn,
  };
}

function updateTimelineEvidenceMenu(menu) {
  const record = selectedTimelineEvidence();
  const toggle = menu.querySelector('[data-act="timeline-bookmark-record"]');
  toggle.textContent = record?.bookmarked ? "Remove bookmark" : "Bookmark row";
  toggle.disabled = !record?.recordedPath;
  const note = menu.querySelector('[data-act="timeline-bookmark-note"]');
  note.textContent = record?.note ? "Edit bookmark note…" : "Add bookmark note…";
  note.disabled = !record?.recordedPath;
  menu.querySelector('[data-act="timeline-clear-note"]').hidden = !record?.note || !record.recordedPath;
}

async function copyTimelineEvidence(cellOnly) {
  const record = selectedTimelineEvidence();
  if (!record) return;
  const lines = [record.values.map(tabularCell).join("\t")];
  if (copyPrefs.headers) lines.unshift(TIMELINE_RECORD_COLUMNS.join("\t"));
  try {
    await navigator.clipboard.writeText(cellOnly ? String(record.values[record.column] ?? "") : lines.join("\n"));
    say(cellOnly ? "Timeline cell copied" : "Timeline row copied");
  } catch (_) {
    say("The browser refused clipboard access", true);
  }
}

function editTimelineBookmarkNote() {
  timelineNoteDraft = selectedTimelineEvidence();
  if (!timelineNoteDraft?.recordedPath) return;
  $("timeline-note-source").textContent = $("timeline-info-extra").textContent;
  $("timeline-note-text").value = timelineNoteDraft.note;
  $("timeline-note-modal").classList.add("show");
  $("timeline-note-text").focus();
}

async function writeTimelineBookmark(record, note, mode, action) {
  if (!record?.recordedPath || timelineBookmarkWrite || state.openCase?.id !== record.caseId) return;
  timelineBookmarkWrite = true;
  $("timeline-record-actions").disabled = true;
  const path = `/api/cases/${record.caseId}/analyses/${record.analysis}`;
  try {
    const saved = await postBookmark(path, record.row, note, mode, record.recordedPath);
    if (state.openCase?.id !== record.caseId) return;
    if (path === activeAnalysisPath() && currentAnalysis()?.recorded_path === record.recordedPath)
      await refreshBookmarksView();
    const current = selectedTimelineRecord();
    if (current?.row === record.row && current.analysis === record.analysis && current.recordedPath === record.recordedPath) {
      const marked = saved.bookmarked ?? Boolean(saved.note);
      const noteFilter = timelineState.columnFilters.note?.toLowerCase();
      const bookmarkLevel = timelineGrouping.levels.indexOf("bookmark");
      const group = timelineGrouping.path[bookmarkLevel];
      if (($("timeline-bookmarks").checked && !marked) ||
          (noteFilter && !saved.note.toLowerCase().includes(noteFilter)) ||
          (group && group !== (marked ? "Bookmarked" : "Unmarked"))) {
        clearTimelineRecordSelection();
      } else {
        timelineState.selectedEvent[5] = saved.note;
        timelineState.selectedEvent[6] = marked;
      }
    }
    if ($("timeline-body").offsetHeight) await loadTimeline(false);
    if (state.openCase?.id === record.caseId) say(`Row ${record.row} ${action}`);
  } catch (error) {
    if (state.openCase?.id === record.caseId) say(error.message, true);
  } finally {
    timelineBookmarkWrite = false;
    $("timeline-record-actions").disabled = document.querySelector('[data-act="timeline-open-row"]').disabled;
  }
}

async function toggleTimelineBookmark() {
  const record = selectedTimelineEvidence();
  if (!record) return;
  if (record.bookmarked && record.note && !window.confirm("Remove this bookmark and its attached note?")) return;
  await writeTimelineBookmark(record, "", record.bookmarked ? undefined : "mark",
    record.bookmarked ? "removed from bookmarks" : "bookmarked");
}

async function openSelectedTimelineRow() {
  const record = selectedTimelineRecord();
  if (!record) { say("Select a row of the timeline first", true); return; }
  await openSourceRow(record.analysis, record.row, false, [], null, null, null, record.recordedPath);
}

async function tagSelectedTimelineRow() {
  const record = selectedTimelineRecord();
  if (!record) return;
  const { caseId, analysis, row, recordedPath } = record;
  if (!recordedPath) { say("The source identity is unavailable. Build the timeline again.", true); return; }
  const query = new URLSearchParams({ analysis, row, recorded_path: recordedPath });
  try {
    const proof = await readSourceProof(caseId, analysis, row, recordedPath);
    const source = await api(`/api/cases/${caseId}/tracking/row?${query}`);
    await readSourceProof(caseId, analysis, row, recordedPath, proof.reference);
    const current = selectedTimelineRecord();
    if ($("timeline-body").offsetHeight && current?.caseId === caseId &&
        current.analysis === analysis && current.row === row && current.recordedPath === recordedPath) {
      showObservation(record, source);
    }
  } catch (error) {
    if (state.openCase?.id === caseId) say(error.message, true, "timeline");
  }
}

async function openGridRecord(index, rowId, origin = "Timeline", verified = null, workspace = "analyses") {
  if (!state.openCase) return;
  const caseId = state.openCase.id;
  const entry = state.openCase.analyses.find(item => item.index === index);
  if (!entry || (verified && (!verified.recordedPath || entry.recorded_path !== verified.recordedPath))) {
    const error = new Error("The source analysis changed. Refresh the case before opening this row.");
    if (verified) throw error;
    say(error.message, true);
    return;
  }
  const current = () => state.openCase?.id === caseId && state.analysis === index &&
    (!verified || verified.current());
  showTab(workspace);
  if (state.analysis !== index) {
    state.analysis = index;
    resetAnalysisQuery();
    const saved = currentAnalysis()?.session_view;
    if (saved) applyViewFields(saved);
    renderTree();
  }
  try {
    let cleared = false;
    try {
      if (!await loadRows(false, true, false, { source_row: rowId }, verified)) return;
    } catch (error) {
      if (verified?.preserveFilters || !current() || !error.message.includes("No matching event in the current view")) throw error;
      rememberReviewPlace();
      resetAnalysisQuery();
      cleared = true;
      if (!await loadRows(false, true, false, { source_row: rowId }, verified)) return;
    }
    const target = $("body").querySelector(`tr[data-row="${rowId}"]`);
    if (!current() || !target) return;
    selectRow(target, {});
    target.scrollIntoView({ block: "center", inline: "nearest" });
    target.tabIndex = -1;
    target.focus({ preventScroll: true });
    say(`${origin} → ${currentAnalysis()?.label} · row ${rowId}${cleared ? " · filters cleared to reveal this record" : ""}`);
    return target;
  } catch (error) {
    if (verified && current()) throw error;
    if (current()) say(error.message, true);
  }
}

function bucketBounds(hist, first, last = first) {
  const [origin, end, width] = hist.ns.map(BigInt);
  const low = origin + BigInt(first) * width;
  const next = origin + BigInt(last + 1) * width - 1n;
  return [String(low), String(next < end ? next : end)];
}

async function drillTimeline(hist, first, last = first) {
  timelineState.rangeRecords = true;
  [timelineState.start, timelineState.end] = bucketBounds(hist, first, last);
  timelineState.window = null;
  timelineState.history = [];
  if (first === last) $("timeline-undated").checked = false;
  if (await loadTimeline(true)) $("timeline-info").focus({ preventScroll: true });
}

function timelineRange(hist) {
  const start = timelineState.window ? timelineState.window[0] : 0;
  const end = timelineState.window ? timelineState.window[1] : hist.bins - 1;
  return { start: Math.max(0, start), end: Math.min(hist.bins - 1, end) };
}

function timelineBars(hist, shown) {
  const totals = new Map();
  const visible = new Map(shown.map(({ source }) => [source.id, source.name]));
  for (const [sourceIndex, bucket, count] of hist.rows) {
    if (!visible.has(sourceIndex)) continue;
    if (!totals.has(bucket)) totals.set(bucket, { count: 0, segments: [] });
    const total = totals.get(bucket);
    total.count += count;
    total.segments.push([sourceIndex, count]);
  }
  const { start, end } = timelineRange(hist);
  let peak = 1;
  for (let bucket = start; bucket <= end; bucket += 1) peak = Math.max(peak, totals.get(bucket)?.count || 0);
  const bars = [];
  const chartHeight = Math.max(24, $("timeline-hist").clientHeight - 6);
  for (let bucket = start; bucket <= end; bucket += 1) {
    const total = totals.get(bucket);
    if (!total?.count) {
      bars.push(`<span class="bar empty-bin" data-bucket="${bucket}" aria-hidden="true"></span>`);
      continue;
    }
    const { count, segments } = total;
    const [from, to] = bucketBounds(hist, bucket);
    const details = segments.slice(0, 6).map(([id, rows]) => `${visible.get(id)}: ${rows}`).join(", ");
    const other = segments.length > 6 ? ` and ${segments.length - 6} more sources` : "";
    const label = escapeHtml(`${instantLabel(from)} to ${instantLabel(to)} · ${count} event(s) · ${details}${other}`);
    // One stack per bucket keeps the DOM bounded even when thousands of sources overlap.
    let rows = 0;
    const stops = segments.map(([id, amount]) => {
      const top = 100 * rows / count;
      rows += amount;
      return `${TIMELINE_COLORS[id % TIMELINE_COLORS.length]} ${top}% ${100 * rows / count}%`;
    });
    const colour = segments.length === 1 ? TIMELINE_COLORS[segments[0][0] % TIMELINE_COLORS.length]
      : `linear-gradient(to bottom, ${stops.join(",")})`;
    bars.push(`<button type="button" class="bar" data-bucket="${bucket}" title="${label}"
        aria-label="${label}" aria-controls="timeline-rows"><span class="seg"
        style="height:${Math.max(1, count / peak * chartHeight)}px;background:${colour}"></span></button>`);
  }
  return bars.join("");
}

function renderTimelineAxis(hist) {
  const axis = $("timeline-axis");
  axis.hidden = !hist?.rows.length;
  if (axis.hidden) return;
  const { start, end } = timelineRange(hist);
  const [low, high] = bucketBounds(hist, start, end).map(BigInt);
  const span = high - low;
  const short = span < 86_400_000_000_000n;
  const points = [...new Set([low, low + span / 2n, high])];
  axis.replaceChildren(...points.map(value => {
    const label = document.createElement("time");
    const stamp = instantLabel(String(value));
    label.title = stamp;
    const [clock, offset] = stamp.slice(11).split(/(?=Z|[+-])/);
    label.textContent = short
      ? (span < 1_000_000_000n ? clock : clock.slice(0, 8)) + " " + (offset === "Z" ? "UTC" : offset)
      : stamp.slice(0, 10);
    return label;
  }));
}

/* The whole extent, the events as a thin profile, and the window on screen as a band
   the analyst can move by clicking. The desktop calls this its Overview. */
function drawOverview(hist) {
  const canvas = $("timeline-overview-canvas");
  if (!canvas || !hist || !hist.bins) return;
  const ratio = window.devicePixelRatio || 1;
  const width = canvas.clientWidth || 800;
  const height = 34;
  canvas.width = Math.round(width * ratio);
  canvas.height = Math.round(height * ratio);
  const context = canvas.getContext("2d");
  context.setTransform(ratio, 0, 0, ratio, 0, 0);
  context.clearRect(0, 0, width, height);

  const totals = new Array(hist.bins).fill(0);
  let peak = 1;
  for (const [sourceIndex, bucket, count] of hist.rows) {
    if (timelineState.hidden.has(sourceIndex)) continue;
    totals[bucket] += count;
    peak = Math.max(peak, totals[bucket]);
  }
  const columnWidth = width / hist.bins;
  context.fillStyle = "#9fb3c8";
  totals.forEach((count, bucket) => {
    if (!count) return;
    const bar = Math.max(1, Math.round((count / peak) * (height - 6)));
    context.fillRect(bucket * columnWidth, height - 3 - bar, Math.max(1, columnWidth), bar);
  });

  const { start, end } = timelineRange(hist);
  context.fillStyle = "rgba(23, 75, 115, .18)";
  context.fillRect(start * columnWidth, 0, (end - start + 1) * columnWidth, height);
  context.strokeStyle = "#174b73";
  context.lineWidth = 1;
  context.strokeRect(start * columnWidth + 0.5, 0.5,
                     (end - start + 1) * columnWidth - 1, height - 1);

  canvas.onclick = (event) => {
    const box = canvas.getBoundingClientRect();
    const span = end - start + 1;
    const centre = Math.round(((event.clientX - box.left) / box.width) * hist.bins);
    let low = Math.max(0, Math.min(hist.bins - span, centre - Math.floor(span / 2)));
    timelineState.history.push([start, end]);
    timelineState.window = [low, low + span - 1];
    renderTimeline(timelineState.payload);
  };
}

function timelineWindowLabel(hist) {
  const { start, end } = timelineRange(hist);
  const [low, high] = bucketBounds(hist, start, end);
  const band = (ns) => instantLabel(ns);
  const whole = start === 0 && end === hist.bins - 1;
  const selection = timelineState.start !== null
    ? ` · selection ${band(timelineState.start)} → ${band(timelineState.end)}` : "";
  $("timeline-window").textContent =
    `${whole ? "whole extent" : `window ${band(low)} → ${band(high)}`} (${end - start + 1}/${hist.bins} bins)${selection}`;
}

function timelineZoom(factor, anchor) {
  const hist = timelineState.payload && timelineState.payload.histogram;
  if (!hist) return;
  const { start, end } = timelineRange(hist);
  const span = end - start + 1;
  const next = Math.max(4, Math.round(span * factor));
  if (next === span) return;
  const middle = anchor === undefined ? start + span / 2 : anchor;
  let low = Math.round(middle - next / 2);
  low = Math.max(0, Math.min(hist.bins - next, low));
  timelineState.history.push([start, end]);
  timelineState.window = [low, low + next - 1];
  renderTimeline(timelineState.payload);
}

function timelinePan(factor) {
  const hist = timelineState.payload && timelineState.payload.histogram;
  if (!hist) return;
  const { start, end } = timelineRange(hist);
  const span = end - start + 1;
  const shift = Math.round(span * factor) || (factor > 0 ? 1 : -1);
  const low = Math.max(0, Math.min(hist.bins - span, start + shift));
  if (low === start) return;
  timelineState.history.push([start, end]);
  timelineState.window = [low, low + span - 1];
  renderTimeline(timelineState.payload);
}

/* "15 minutes", "1 hour"…: a duration centred on the selected event, or on the middle of the extent. */
function timelinePreset(seconds) {
  const payload = timelineState.payload;
  if (!seconds || !payload || !payload.extent || payload.extent.start === null) return;
  const selected = payload.rows && timelineState.row
    ? payload.rows.find((row) => row[0] === timelineState.source && row[1] === timelineState.row) : null;
  const [low, high] = (payload.extent.ns || payload.histogram.ns).slice(0, 2).map(BigInt);
  const centre = selected && selected[9] != null ? BigInt(selected[9]) : low + (high - low) / 2n;
  const half = BigInt(seconds) * 500_000_000n;
  timelineState.rangeRecords = false;
  timelineState.start = String(centre - half);
  timelineState.end = String(centre + half);
  loadTimeline(true);
  say(`Duration: ${instantLabel(timelineState.start).slice(0, 16)} → ${instantLabel(timelineState.end).slice(0, 16)}`);
}

function timelineFit() {
  if (!timelineState.window) return;
  timelineState.history.push(timelineState.window);
  timelineState.window = null;
  renderTimeline(timelineState.payload);
}

function timelineBack() {
  if (!timelineState.history.length) return;
  timelineState.window = timelineState.history.pop();
  renderTimeline(timelineState.payload);
}

function findingShownSources() {
  const sources = (timelineState.payload && timelineState.payload.sources) || [];
  return sources.map((source, index) => ({ source, index }))
    .filter(({ source }) => !timelineState.hidden.has(source.id));
}

/* Single-bin buttons and drag ranges share the same inclusive nanosecond bounds. */
function timelineDrag(box, hist) {
  let from = null;
  let panning = null;
  let dragged = false;
  const bucketAt = (event) => {
    const bars = [...box.querySelectorAll(".bar")];
    if (!bars.length) return null;
    const first = bars[0].getBoundingClientRect();
    const last = bars[bars.length - 1].getBoundingClientRect();
    const width = (last.right - first.left) / bars.length;
    const position = Math.floor((event.clientX - first.left) / width);
    return Math.max(0, Math.min(bars.length - 1, position));
  };
  box.onmousedown = (event) => {
    if (event.button !== 0) return;
    dragged = false;
    if (event.shiftKey) {
      // Shift-drag slides the window: the same gesture as the desktop's pan.
      panning = { bucket: bucketAt(event), window: timelineRange(hist) };
    } else {
      from = bucketAt(event);
    }
    event.preventDefault();
  };
  box.onmousemove = (event) => {
    if (panning) {
      const shift = bucketAt(event) - panning.bucket;
      const span = panning.window.end - panning.window.start + 1;
      let low = Math.max(0, Math.min(hist.bins - span, panning.window.start + shift));
      timelineState.window = [low, low + span - 1];
      box.innerHTML = timelineBars(hist, findingShownSources());
      return;
    }
    if (from === null) return;
    const to = bucketAt(event);
    box.querySelectorAll(".bar.sel").forEach((bar) => bar.classList.remove("sel"));
    const low = Math.min(from, to);
    const high = Math.max(from, to);
    [...box.querySelectorAll(".bar")].forEach((bar) => {
      const bucket = Number(bar.dataset.bucket);
      if (bucket >= low && bucket <= high) bar.classList.add("sel");
    });
  };
  box.onmouseup = (event) => {
    if (panning) {
      panning = null;
      box.onmousemove = null;
      renderTimeline(timelineState.payload);
      return;
    }
    if (from === null) return;
    const to = bucketAt(event);
    const low = Math.min(from, to);
    const high = Math.max(from, to);
    from = null;
    const { start } = timelineRange(hist);
    dragged = high > low;
    if (dragged) drillTimeline(hist, start + low, start + high);
  };
  box.onclick = event => {
    const button = event.target.closest("button[data-bucket]");
    if (button && !event.shiftKey && (!event.detail || !dragged) && event.detail <= 1) drillTimeline(hist, Number(button.dataset.bucket));
  };
  const enabled = () => [...box.querySelectorAll("button[data-bucket]")];
  enabled().forEach((button, index) => { button.tabIndex = index ? -1 : 0; });
  box.onkeydown = event => {
    const buttons = enabled(), at = buttons.indexOf(event.target);
    if (at < 0) return;
    const to = { ArrowRight: at + 1, ArrowLeft: at - 1, Home: 0, End: buttons.length - 1 }[event.key];
    if (to === undefined) return;
    event.preventDefault();
    event.target.tabIndex = -1;
    const target = buttons[Math.max(0, Math.min(to, buttons.length - 1))];
    target.tabIndex = 0;
    target.focus();
  };
  box.ondblclick = () => timelineFit();
  box.onwheel = (event) => {
    if (Math.abs(event.deltaY) < 2) return;
    event.preventDefault();
    timelineZoom(event.deltaY < 0 ? 0.6 : 1.8, timelineRange(hist).start + bucketAt(event));
  };
}

/* ---------- artifacts tree ---------- */

/* Browse a collection by original folders, artifact family, or analysis. */
const TREE_LARGE_GROUP = 250;
const TREE_FILE_MATCH_CACHE_THRESHOLD = 100;
const treeFolderNames = new Intl.Collator(undefined, {numeric: true});
let treeSearchTimer = null;
const treeState = {
  mode: "folders", collapsed: new Set(), initialized: new Set(), caseId: null,
  renderedCase: null, term: "", analyses: null,
  filtered: null, grouped: null, fileMatches: new WeakMap(), selectedSource: null,
};

function treeMatchesFile(file, term) {
  return [file.path, file.label, file.folders?.join("/")].some(value => String(value || "").toLowerCase().includes(term));
}

function mergedSupportingGrid(item) {
  // A raw supporting document still gets its ordinary, directly visible
  // leaf. Only a merged grid backed by multiple original files needs the
  // synthetic Supporting files group when it is the family's only grid.
  return item?.family === "Supporting files" && (item.tree_source_files || []).length > 1;
}

function treeFileMatches(item) {
  if (!treeState.term) return [];
  const files = (item.tree_source_files || []).filter(file => !file.deleted);
  if (files.length <= TREE_FILE_MATCH_CACHE_THRESHOLD) return files.filter(file => treeMatchesFile(file, treeState.term));
  let matches = treeState.fileMatches.get(item);
  if (!matches) {
    matches = files.filter(file => treeMatchesFile(file, treeState.term));
    treeState.fileMatches.set(item, matches);
  }
  return matches;
}

function loadTreeMode() {
  try {
    const stored = browserPreferences.getItem("fireblade.treeMode");
    if (["families", "flat", "folders"].includes(stored)) treeState.mode = stored;
  } catch (_) { /* a first visit */ }
}

function familyLayoutButton(item) {
  const action = item.family_layout;
  if (!action) return "";
  const label = action.split ? `Reassemble ${item.family}` : `Split ${item.family} into ${action.files} grids`;
  return `<button class="btn family-layout" type="button" data-family-layout="${item.index}"
    title="${escapeHtml(label)}" aria-label="${escapeHtml(label)}">${action.split ? "Reassemble" : "Split"}</button>`;
}

async function changeFamilyLayout(index) {
  const item = analysisAt(index);
  if (!item?.family_layout) return;
  const caseId = state.openCase.id, revision = caseOpenRevision;
  const blocked = layoutBlockReason(caseId);
  if (blocked) { say(blocked, true); return; }
  const family = item.family_layout, split = !family.split;
  const current = () => state.openCase?.id === caseId && caseOpenRevision === revision;
  pendingLayoutChanges.add(caseId);
  syncLayoutAvailability();
  try {
    if (!await flushLayouts(caseId) || !current()) return;
    rowsRequest?.abort();
    gridRulesRequest?.abort();
    const result = await runTask("family-layout", { family, split },
      split ? `Splitting ${item.family}` : `Reassembling ${item.family}`, caseId);
    if (!result || !current()) return;
    resetIoc();
    sourceTree.clear();
    if (await openCase(caseId, result.first_path, true, undefined, true)
        && state.openCase?.id === caseId && caseOpenRevision === revision + 1)
      say(`${item.family} · ${result.grids} grids · ${result.rows} rows`);
  } catch (error) {
    if (current()) say(error.message, true);
  } finally {
    pendingLayoutChanges.delete(caseId);
    syncLayoutAvailability();
  }
}

function treeLeaf(item, depth, label = item.tree_label || item.label, controls = true, matchFiles = true) {
  const term = treeState.term;
  const matches = matchFiles ? treeFileMatches(item) : [];
  if (matches.length) {
    // A reassembled grid can contain hundreds of sources. A filename search exposes only the
    // matching original files, opening the merged grid with its exact source-file filter.
    return matches.map(file => `<button type="button" class="node child tree-source"
      data-tree-match="${escapeHtml(file.path)}" data-tree-match-index="${item.index}"
      style="padding-left:${20 + depth * 12}px" title="${escapeHtml(file.label)}">
      <span class="nlabel">${escapeHtml(file.label.split(/[\\\\/]/).at(-1) || file.path)}</span>
      <small>${Number(file.rows).toLocaleString()}</small></button>`).join("");
  }
  // Full source paths remain available through the source-files menu. Avoid
  // copying every path into an invisible DOM tooltip for a collection grid.
  const sources = item.tree_sources || [];
  const title = [item.label, ...sources.slice(0, 6), sources.length > 6 ? `… ${sources.length - 6} more sources` : "",
    item.source || item.path,
    item.unavailable_destination ? `Reconnect import destination: ${item.unavailable_destination}` : ""]
    .filter(Boolean).join("\n");
  const action = controls && !(treeState.mode === "flat" && item.family_layout?.split)
    ? familyLayoutButton(item) : "";
  return `<div class="node child ${item.index === state.analysis ? "sel" : ""}" data-analysis="${item.index}"
       style="padding-left:${20 + depth * 12}px" title="${escapeHtml(title)}">
      <span class="caret"></span><span class="nlabel">${escapeHtml(label)}</span>${item.source_deleted ? '<small>Source deleted</small>' : ""}${action}</div>`
    + (term ? "" : treeSourceChildren(item, depth + 1));
}

function treeGroup(key, label, depth, open, active = false, action = "") {
  return `<div class="node grp ${active && !open ? "contains-active" : ""}" data-group-key="${escapeHtml(key)}" style="padding-left:${6 + depth * 12}px" title="${escapeHtml(label)}" aria-expanded="${open}">
      <span class="caret">${open ? "▼" : "▷"}</span><span class="nlabel">${escapeHtml(label)}</span>${action}</div>`;
}

function treeGridLeaves(members, depth, controls = true) {
  return members.map(item => treeLeaf(item, depth, undefined, controls)).join("");
}

function treeCollections(analyses) {
  if (treeState.grouped?.analyses === analyses) return treeState.grouped.collections;
  const collections = new Map();
  for (const item of analyses) {
    const owner = item.collection || { key: "", name: "Analyses outside a collection" };
    if (!collections.has(owner.key)) collections.set(owner.key, { key: owner.key, name: owner.name,
      members: [], families: new Map(), splitFamilies: new Map() });
    const entry = collections.get(owner.key);
    entry.members.push(item);
    const family = item.family || "Other artifacts";
    if (!entry.families.has(family)) entry.families.set(family, { family, members: [] });
    entry.families.get(family).members.push(item);
    if (item.family_layout?.split) {
      const key = splitFamilyTreeKey(item);
      if (!entry.splitFamilies.has(key)) entry.splitFamilies.set(key, {key, members: []});
      entry.splitFamilies.get(key).members.push(item);
    }
  }
  const rank = family => family === "Supporting files" ? 2 : family === "Files inventory" ? 1 : 0;
  const indexed = [...collections.values()];
  for (const entry of indexed) {
    entry.groups = [...entry.families.values()].sort((a, b) => rank(a.family) - rank(b.family));
    for (const group of entry.groups) {
      const first = group.members[0];
      group.oneGrid = first.family_layout?.split && group.members.every(item => item.family_layout?.grid === first.family_layout.grid);
    }
  }
  treeState.grouped = { analyses, collections: indexed };
  return indexed;
}

function treeFolderKey(parent, name) {
  return `${parent}/${JSON.stringify(name)}`;
}

function splitFamilyTreeKey(item) {
  return `split|${item.collection?.key || ""}|${item.family_layout.grid}`;
}

function revealFamilyTree(detail, analysis) {
  const collection = analysis.collection?.key || "";
  const family = analysis.family_layout.grid;
  const branches = new Set([`c|${collection}`, `f|${collection}|${analysis.family || "Other artifacts"}`]);
  if (analysis.family_layout.split) branches.add(splitFamilyTreeKey(analysis));
  for (const member of detail.analyses) {
    if (member.family_layout?.grid !== family || member.collection?.key !== collection) continue;
    let key = `d|${collection}`;
    for (const name of member.tree_folders || []) {
      key = treeFolderKey(key, name);
      branches.add(key);
    }
  }
  for (const key of branches) {
    treeState.initialized.add(key);
    treeState.collapsed.delete(key);
  }
}

function treeFolderIndex(owner) {
  if (owner.folderTree) return owner.folderTree;
  const root = {key: `d|${owner.key}`, children: new Map(), leaves: [], analyses: new Set()};
  owner.folderTree = root;
  const recorded = treeState.term ? [] : state.openCase.collections?.find(collection => collection.name === owner.key)?.folders || [];
  if (!recorded.length && !owner.members.some(item => item.tree_folders?.length ||
      (item.tree_source_files || []).some(file => file.folders?.length))) return root;
  function branch(parts, index) {
    let node = root;
    for (const name of parts) {
      if (!node.children.has(name)) {
        const key = treeFolderKey(node.key, name);
        node.children.set(name, {key, name, children: new Map(), leaves: [], analyses: new Set()});
      }
      node = node.children.get(name);
      if (index != null) node.analyses.add(index);
    }
    return node;
  }
  for (const folders of recorded) branch(folders);
  for (const item of owner.members) {
    const files = (item.tree_source_files || []).filter(file => !file.deleted);
    for (const file of treeState.term ? treeFileMatches(item) : files) {
      branch(file.folders || [], item.index).leaves.push({item, file});
    }
    if (!treeState.term || !treeFileMatches(item).length) {
      branch(item.tree_folders || [], item.index).leaves.push({item});
    }
  }
  return root;
}

function treeSelectedSource() {
  const selected = treeState.selectedSource;
  return selected && selected.caseId === state.openCase?.id && selected.index === state.analysis &&
    state.filters.some(filter => filter.column === 1 && filter.operator === "one_of" && filter.value === selected.value)
    ? selected : null;
}

function treeSplitFamilies(owner, active) {
  return [...owner.splitFamilies.values()].map(group => {
    const {key, members} = group;
    const first = members[0];
    const selected = members.includes(active) ? active : null;
    const open = !treeState.collapsed.has(key);
    const heading = treeGroup(key, `${first.family} (${first.family_layout.files})`, 1,
      open, Boolean(selected), familyLayoutButton(first));
    if (!open) return heading;
    return heading + members.map(item =>
      `<button type="button" class="node child tree-source${item === selected ? " sel" : ""}"
        data-split-analysis="${item.index}" style="padding-left:44px"
        title="${escapeHtml(item.source || item.path)}"><span class="nlabel">${escapeHtml(item.tree_label || item.label)}</span></button>`
    ).join("");
  }).join("");
}

function treeFolderHtml(folder, depth, active) {
  const children = folder.sortedChildren ||= [...folder.children.values()].sort((a, b) => treeFolderNames.compare(a.name, b.name));
  const html = [];
  for (const child of children) {
    if (!treeState.initialized.has(child.key)) {
      treeState.initialized.add(child.key);
      if (!child.analyses.has(active?.index) && (depth > 2 || children.length > 8)) treeState.collapsed.add(child.key);
    }
    const open = Boolean(treeState.term) || !treeState.collapsed.has(child.key);
    html.push(treeGroup(child.key, child.name, depth, open, child.analyses.has(active?.index)));
    if (open) html.push(treeFolderHtml(child, depth + 1, active));
  }
  const leafName = leaf => leaf.file?.name || leaf.item.tree_label || leaf.item.label;
  const leaves = folder.sortedLeaves ||= folder.leaves.sort((a, b) => treeFolderNames.compare(leafName(a), leafName(b)));
  const selected = treeSelectedSource();
  for (const {item, file} of leaves) {
    if (file) {
      const name = file.name || file.label.split(/[\\/]/).at(-1);
      const current = item.index === selected?.index && file.path === selected.path;
      html.push(`<button type="button" class="node child tree-source${current ? " sel" : ""}" data-tree-match="${escapeHtml(file.path)}"
        data-tree-match-index="${item.index}" style="padding-left:${20 + depth * 12}px"
        title="${escapeHtml(`${file.label}\n${item.label}`)}"><span class="nlabel">${escapeHtml(name)}</span>
        <small>${Number(file.rows).toLocaleString()}</small></button>`);
    } else {
      html.push(treeLeaf(item, depth, undefined, !item.family_layout?.split, false));
    }
  }
  return html.join("");
}

function treeHtml(analyses) {
  const collections = treeCollections(analyses);
  const html = [];
  const searching = Boolean(treeState.term);
  const narrowSearch = searching && analyses.length <= TREE_LARGE_GROUP;
  const selected = currentAnalysis();
  const activeOwner = collections.find(owner => owner.key === (selected?.collection?.key || ""));
  const active = activeOwner?.members.includes(selected) ? selected : null;
  for (const owner of collections) {
    const rootKey = `c|${owner.key}`;
    if (collections.length > 8 && !treeState.initialized.has(rootKey)) {
      treeState.initialized.add(rootKey);
      if (owner !== activeOwner || !active) treeState.collapsed.add(rootKey);
    }
  }
  const rootOpen = owner => narrowSearch || !treeState.collapsed.has(`c|${owner.key}`);
  for (const owner of collections) {
    const key = owner.key;
    const rootActive = owner === activeOwner && Boolean(active);
    const rootKey = `c|${key}`;
    const open = rootOpen(owner);
    html.push(treeGroup(rootKey, `${owner.name} (${owner.members.length})`, 0, open,
      rootActive));
    if (!open) continue;
    if (treeState.mode === "folders") {
      const folders = treeFolderIndex(owner);
      if (folders.children.size) {
        html.push(treeSplitFamilies(owner, rootActive ? active : null));
        html.push(treeFolderHtml(folders, 1, rootActive ? active : null));
        continue;
      }
    }
    if (treeState.mode === "flat") {
      html.push(treeSplitFamilies(owner, rootActive ? active : null));
      html.push(treeGridLeaves(owner.members, 1));
      continue;
    }
    const activeFamily = rootActive ? owner.families.get(active.family || "Other artifacts") : null;
    const families = owner.groups;
    const familyKeyFor = family => `f|${key}|${family}`;
    const groupedFamily = group => group.members.length > 1 || mergedSupportingGrid(group.members[0]);
    for (const group of families) {
      const familyKey = familyKeyFor(group.family);
      if (groupedFamily(group) && (group.family === "Supporting files" || group.members.length > TREE_LARGE_GROUP || owner.groups.length > 8)
          && !treeState.initialized.has(familyKey)) {
        treeState.initialized.add(familyKey);
        if (group !== activeFamily) treeState.collapsed.add(familyKey);
      }
    }
    for (const { family, members, oneGrid } of families) {
      if (members.length === 1 && !mergedSupportingGrid(members[0])) {
        const item = members[0];
        html.push(treeLeaf(item, 1));
        continue;
      }
      const familyKey = familyKeyFor(family);
      const familyActive = activeFamily?.family === family;
      const familyOpen = narrowSearch || !treeState.collapsed.has(familyKey);
      const first = members[0];
      html.push(treeGroup(familyKey, `${family} (${members.length})`, 1, familyOpen,
        familyActive, oneGrid ? familyLayoutButton(first) : ""));
      if (familyOpen) html.push(treeGridLeaves(members, 2, !oneGrid));
    }
  }
  return html.join("");
}

function renderTree() {
  clearTimeout(treeSearchTimer);
  treeSearchTimer = null;
  const tree = $("tree");
  if (!state.openCase) {
    treeState.renderedCase = null;
    treeState.analyses = treeState.filtered = treeState.grouped = null;
    treeState.fileMatches = new WeakMap();
    tree.innerHTML = '<div class="empty">No case open.</div>';
    syncLayoutAvailability();
    return;
  }
  if (treeState.caseId !== state.openCase.id) {
    treeState.caseId = state.openCase.id;
    treeState.collapsed.clear();
    treeState.initialized.clear();
    treeState.selectedSource = null;
  }
  const term = ($("tree-search").value || "").trim().toLowerCase();
  if (treeState.term !== term || treeState.renderedCase !== state.openCase
      || treeState.analyses !== state.openCase.analyses) {
    treeState.filtered = treeState.grouped = null;
    treeState.fileMatches = new WeakMap();
  }
  treeState.term = term;
  treeState.renderedCase = state.openCase;
  treeState.analyses = state.openCase.analyses;
  const analyses = !term ? treeState.analyses : treeState.filtered ||= treeState.analyses.filter((item) =>
    [item.label, item.tree_label, item.family, item.family_layout?.label, item.collection?.name, item.source, item.tree_folders?.join("/")]
      .some((value) => String(value || "").toLowerCase().includes(term))
      || (item.tree_sources || []).some(value => String(value || "").toLowerCase().includes(term))
      || treeFileMatches(item).length);
  const closed = (state.openCase.closed || []).filter(item =>
    !term || [item.label, item.source, item.path].some(value => String(value || "").toLowerCase().includes(term)));
  if (!analyses.length && !closed.length) {
    tree.innerHTML = '<div class="empty">' + (state.openCase.analyses.length ? "No analysis matches this filter." : "No analysis in this case.") + "</div>";
    syncLayoutAvailability();
    return;
  }
  tree.innerHTML = treeHtml(analyses) +
    (closed.length ? '<div class="node grp closed-group"><span class="caret">▷</span>Closed (kept in the case)</div>'
      + closed.map((item) => `
      <div class="node child closed" data-reopen="${item.index}"
           title="Open this analysis again — ${escapeHtml(item.source || item.path)}">
        <span class="caret"></span><span class="nlabel">${escapeHtml(item.label)}</span>
      </div>`).join("") : "");
  syncLayoutAvailability();
}

function scheduleTreeSearch() {
  clearTimeout(treeSearchTimer);
  const analyses = state.openCase?.analyses || [];
  if (analyses.length >= 10000 || analyses.some(item => (item.tree_source_files || []).length >= 10000)) {
    // Let typing and paint finish before filtering the next large metadata view.
    treeSearchTimer = setTimeout(renderTree, 120);
  } else renderTree();
}

function renderTreeSelection() {
  const tree = $("tree"), item = currentAnalysis();
  if (treeState.renderedCase !== state.openCase || !item) { renderTree(); return; }
  // Clicking a grid need only change selection, not recreate thousands of
  // siblings, discard scrolling and rebuild their metadata/tooltips.
  const selected = treeSelectedSource();
  const sourceLeaf = selected && tree.querySelector(`[data-tree-match-index="${item.index}"][data-tree-match="${CSS.escape(selected.path)}"]`);
  const leaf = sourceLeaf || (!selected && tree.querySelector(`[data-analysis="${item.index}"]`));
  const shortcut = tree.querySelector(`[data-split-analysis="${item.index}"]`);
  const collection = item.collection?.key || "";
  const keys = [`c|${collection}`, `f|${collection}|${item.family || "Other artifacts"}`];
  if (item.family_layout?.split) keys.push(splitFamilyTreeKey(item));
  const groups = keys
    .map(key => tree.querySelector(`[data-group-key="${CSS.escape(key)}"][aria-expanded="false"]`))
    .filter(Boolean);
  if (!leaf && !groups.length && !treeState.term) { renderTree(); return; }
  tree.querySelectorAll(".node.sel, .node.contains-active").forEach(node => node.classList.remove("sel", "contains-active"));
  if (leaf) leaf.classList.add("sel");
  else groups.forEach(group => group.classList.add("contains-active"));
  if (shortcut) shortcut.classList.add("sel");
}

let treeNavigationRevision = 0;

async function selectTreeSource(index, path, revision) {
  const caseId = state.openCase?.id;
  const item = state.openCase?.analyses.find(analysis => analysis.index === index);
  const file = item?.tree_source_files?.find(source => source.path === path);
  if (!caseId || !item || !file) return;
  const current = () => revision === treeNavigationRevision && state.openCase?.id === caseId
    && state.openCase.analyses.some(analysis => analysis.recorded_path === item.recorded_path && analysis.index === index);
  try {
    const values = new Set();
    // Report paths may have been rebound when the case was transferred. The File
    // column deliberately keeps the original evidence spelling. Read one record
    // per source range rather than using the relocated filesystem path as a filter.
    for (const firstRow of file.first_rows || []) {
      const params = new URLSearchParams({ recorded_path: item.recorded_path });
      const proof = await api(`/api/cases/${caseId}/timeline/row/${index}/${firstRow}?${params}`);
      if (!current()) return;
      if (proof.recorded_path !== item.recorded_path || proof.values[1] == null)
        throw new Error("Cannot verify this source file in the grid.");
      values.add(String(proof.values[1]));
    }
    if (!current()) return;
    showTab("analyses");
    const value = JSON.stringify(values.size ? [...values] : [path]);
    treeState.selectedSource = {caseId, index, path, value};
    await selectReviewAnalysis(index, { column: 1, operator: "one_of", value });
  } catch (error) { if (current()) say(error.message, true); }
}

/* "Expand the whole tree" / "Collapse the whole tree". */
function treeExpandAll(open) {
  treeState.collapsed.clear();
  if (state.openCase) {
    if (treeState.mode === "folders") {
      const pending = treeCollections(treeState.term ? treeState.filtered || [] : state.openCase.analyses)
        .flatMap(owner => [...treeFolderIndex(owner).children.values()]);
      while (pending.length) {
        const folder = pending.pop();
        treeState.initialized.add(folder.key);
        if (!open) treeState.collapsed.add(folder.key);
        for (const child of folder.children.values()) pending.push(child);
      }
    }
    for (const item of state.openCase.analyses) {
      const owner = item.collection || { key: "" };
      const keys = [`c|${owner.key}`, `f|${owner.key}|${item.family || "Other artifacts"}`];
      if (item.family_layout?.split) keys.push(splitFamilyTreeKey(item));
      for (const key of keys) {
        treeState.initialized.add(key);
        if (!open) treeState.collapsed.add(key);
      }
    }
  }
  renderTree();
}

async function reopenAnalysis(position) {
  if (!state.openCase) return;
  try {
    const payload = await apiPost(
      `/api/cases/${state.openCase.id}/closed/${position}/reopen`, {});
    await openCase(state.openCase.id);
    state.analysis = payload.index;
    renderTree();
    await loadRows(true);
    say(`Analysis opened again: ${payload.analyses} tab(s), ${payload.closed} still closed`);
  } catch (error) {
    say(error.message, true);
  }
}

function renderPaneTabs() {
  gridTimeline.sync();
  if (!state.openCase) { $("pane-tabs").innerHTML = ""; return; }
  const current = currentAnalysis();
  $("pane-tabs").innerHTML = current
    ? `<div class="ptab active ptab-with-close" title="${escapeHtml(current.label)}">
         <span class="ptab-label">${escapeHtml(current.label)}</span>
         ${current.result_grid ? "" : `<button type="button" class="ptab-close" id="close-analysis" aria-label="Close analysis"
           title="Close this analysis — the file stays in the case">✕</button>`}</div>`
    : '<div class="ptab active">No analysis</div>';
  if (current) renderGridPreferences(current);
}

/* ---------- grid ---------- */

function query(offset = state.offset) {
  const params = new URLSearchParams();
  params.set("offset", String(offset));
  params.set("limit", String(PAGE));
  if (state.search) params.set("search", state.search);
  if (state.bookmarksOnly) params.set("bookmarks_only", "true");
  for (const column of state.groups) params.append("group", String(column));
  if (state.interval && state.groups.length) params.set("interval", state.interval);
  if (state.expression) params.set("expression_json", JSON.stringify(state.expression));
  for (const summary of state.summaries) {
    const footer = summary.footer === undefined ? -1 : (summary.footer === null ? "none" : summary.footer);
    params.append("summary", `${summary.column}:${summary.operation}:${summary.kind}:${footer}`);
  }
  for (const summary of state.totalSummaries) {
    params.append("total", `${summary.column}:${summary.operation}:${summary.kind}`);
  }
  if (state.footerMode !== "hidden") params.set("footer_mode", state.footerMode);
  if (copyPrefs.dateFormat !== "source") {
    params.set("date_format", copyPrefs.dateFormat);
    if (copyPrefs.dateFormat === "custom") params.set("date_pattern", copyPrefs.pattern);
  }
  if (!state.showTotal) params.set("show_total", "false");
  if (state.order) {
    params.set("order", state.order);
    params.set("order_descending", state.orderDesc === false ? "false" : "true");
    params.set("order_summary", String(state.orderSummary || 0));
  }
  if (state.path.length) params.set("group_path", JSON.stringify(state.path));
  if (state.multiSort.length) {
    for (const key of state.multiSort) params.append("sortkey", `${key.column}:${key.descending ? "desc" : "asc"}:${key.kind || state.sortType}`);
  } else if (state.sort !== null) {
    params.set("sort", String(state.sort));
    params.set("sort_type", state.sortType);
    params.set("descending", state.descending ? "true" : "false");
  }
  for (const item of state.filters) params.append("filter", `${item.column}:${item.operator}:${item.value}`);
  return params;
}

// Only retain labels for two wide grids. A reopened analysis must confirm their digest.
const recentGridSchemas = new Map();

function readGridPage(signal, locate, offset = state.offset, includeDisplay = false) {
  const base = `/api/cases/${state.openCase.id}/analyses/${state.analysis}/rows`;
  const params = query(offset);
  const recordedPath = currentAnalysis()?.recorded_path;
  if (recordedPath) params.set("recorded_path", recordedPath);
  if (includeDisplay) params.set("include_display", "true");
  if (state.columns.length > GRID_COLUMN_WINDOW_THRESHOLD && state.columnContext === gridSourceKey()) {
    if (state.payload?.column_schema) params.set("column_schema", state.payload.column_schema);
    for (const item of columnWindow()) {
      if (item.index !== undefined) params.append("column", String(item.index));
    }
  } else if (state.columnContext !== gridSourceKey()) {
    const previous = recentGridSchemas.get(gridSourceKey());
    if (previous) params.set("column_schema", previous.digest);
    // Cover the viewport and its horizontal overscan before we know the schema.
    const initial = Math.ceil(($("gridbody").clientWidth + 400) / 90) + 2;
    params.set("initial_columns", String(Math.min(64, Math.max(GRID_COLUMN_WINDOW_THRESHOLD, initial))));
  }
  let branches;
  if (state.groups.length && !state.path.length) {
    if (state.expandAll) params.set("expanded", "true");
    if (state.groupBranches.size || (!state.expandAll && state.footerMode === "always")) {
      branches = [...state.groupBranches].map(key => JSON.parse(key));
    }
  }
  for (const [key, value] of Object.entries(locate || {})) params.set(key, String(value));
  return apiAbortable(`${base}?${params.toString()}`, signal, branches);
}

/* One request may be in flight on the grid. The menu can stop it: the browser
   abandons the query, the server keeps its own state, and nothing is written. */
let rowsRequest = null;
let gridProjectionPending = false;

function refreshGridProjection() {
  const projection = state.payload?.projection;
  if (!projection || state.grouped || state.columnContext !== gridSourceKey()) return;
  const loaded = new Set(projection);
  const missing = columnWindow().some(item => item.index !== undefined && !loaded.has(item.index));
  if (!missing) return;
  // Never start a nested request from renderGrid while loadRows is applying a
  // page or saved layout. It would abort the very request painting that grid.
  if (rowsRequest) gridProjectionPending = true;
  else loadRows(false, true);
}

function stopQuery() {
  if (!rowsRequest && !backgroundEmptyScan) { commandResult("No query is running"); return; }
  rowsRequest?.abort();
  rowsRequest = null;
  gridProjectionPending = false;
  cancelEmptyColumnScan();
  if (gridTransitionSource !== null) clearGrid("Opening stopped. Select an analysis to retry.");
  commandResult("Query stopped");
}

async function loadRows(reset, preserveSelection = false, viewport = null, locate = null, verified = null) {
  if (!state.openCase) return;
  if (reset) {
    state.offset = 0;
    $("gridbody").scrollTop = 0;
  }
  // A new page is a new set of rows: a selection of ids that are no longer on
  // screen must not survive into "copy the selected rows".
  if (!preserveSelection) {
    clearTimeout(filterTimer);
    state.selection.clear();
    state.anchor = null;
    state.selected = null;
    showDetails(null);
  }
  rowsRequest?.abort();
  const controller = new AbortController();
  rowsRequest = controller;
  try {
    const source = gridSourceKey();
    const needsLayout = state.columnContext !== source;
    let payload, revision;
    do {
      // A note saved while this response was in transit must survive a sort, filter or scroll.
      revision = annotationRevision;
      payload = await readGridPage(controller.signal, locate, viewport?.offset, needsLayout);
      if (controller.signal.aborted || gridSourceKey() !== source) return false;
      if (verified) {
        if (!verified.current()) return false;
        if (payload.recorded_path !== verified.recordedPath) {
          throw new Error("The source grid changed. Refresh the investigation area.");
        }
      }
      if (currentAnalysis()?.recorded_path && payload.recorded_path !== currentAnalysis().recorded_path)
        throw new Error("The source analysis changed. Refresh the case before reading this grid.");
      if (verified) {
        await verified.confirm(controller.signal);
        if (controller.signal.aborted || gridSourceKey() !== source || !verified.current()) return false;
      }
    } while (revision !== annotationRevision);
    if (locate) {
      state.path = payload.path;
      state.selection.clear();
      state.selected = state.anchor = null;
      showDetails(null);
    }
    if (!Array.isArray(payload.columns)) {
      const previous = recentGridSchemas.get(source);
      if (state.columnContext === source && payload.column_schema && payload.column_schema === state.payload?.column_schema)
        payload.columns = state.columns;
      else if (previous && previous.digest === payload.column_schema)
        payload.columns = previous.columns;
      else
        throw new Error("The displayed columns changed. Reload the analysis.");
    }
    if (payload.column_schema && recentGridSchemas.get(source)?.columns !== payload.columns) {
      recentGridSchemas.delete(source);
      recentGridSchemas.set(source, {digest: payload.column_schema, columns: payload.columns});
      if (recentGridSchemas.size > 2) recentGridSchemas.delete(recentGridSchemas.keys().next().value);
    }
    const rows = payload.projection ? payload.rows.map((values) => {
      // A projected page contains only mounted cells, even on a 145k-column grid.
      const row = [];
      payload.projection.forEach((column, position) => { row[column] = values[position]; });
      return row;
    }) : payload.rows;
    state.bookmarks = new Map(Object.entries(payload.row_bookmarks));
    state.bookmarkCount = payload.bookmark_count;
    state.cellNotes = new Map(Object.entries(payload.cell_notes || {}));
    const previousWindow = viewport && gridWindowGeometry();
    const anchorTop = previousWindow ? previousWindow.rowTop(previousWindow.firstVisible) : null;
    state.columns = payload.columns;
    state.columnContext = source;
    state.rows = rows;
    state.total = payload.total;
    state.offset = payload.offset;
    state.grouped = Boolean(payload.grouped);
    state.payload = payload;
    state.timestamps = payload.timestamps || [];
    state.styles = payload.styles || {};
    state.ruleSet = payload.rule_set || [];
    if (viewport) {
      const visibleIds = new Set(rows.map(row => String(row[0])));
      state.selection = new Set([...state.selection].filter(id => visibleIds.has(id)));
      pruneCellSelection(visibleIds);
      if (!visibleIds.has(String(state.anchor))) state.anchor = null;
      if (state.selected !== null && !visibleIds.has(String(state.selected))) {
        state.selected = null;
        showDetails(null);
      }
      renderGrid(false, false);
      const nextWindow = gridWindowGeometry();
      if (previousWindow && nextWindow) {
        $("gridbody").scrollTop += (nextWindow.rowTop(previousWindow.firstVisible) - anchorTop) / nextWindow.scale;
      }
      return true;
    }
    await loadLayout(controller.signal, payload.display || (needsLayout ? undefined : {
      ...currentDisplay(), configured: state.layoutConfigured,
    }));
    if (controller.signal.aborted || gridSourceKey() !== source) return false;
    paintedGrid = { caseId: state.openCase.id, label: currentAnalysis()?.label || "Analysis" };
    endGridTransition(source);
    renderPaneTabs();
    // Row paint uses the rules returned with the page. Editor metadata can finish afterwards.
    loadRules(false);
    const analysis = currentAnalysis();
    if (analysis?.path) rememberInvestigationAnalysis(analysis.path);
    return true;
  } catch (error) {
    if (!controller.signal.aborted && error.name !== "AbortError") {
      if (error.message.toLowerCase().includes("source analysis changed")) {
        state.columns = []; state.rows = []; state.payload = null; state.columnContext = null;
        state.selection.clear(); showDetails(null);
        clearGrid("The source changed. Refresh the case before opening the analysis.");
      } else if (gridTransitionSource === gridSourceKey()) clearGrid("Unable to open the analysis. Select it to retry.");
      if (locate) throw error;
      say(error.message, true);
    }
    return false;
  } finally {
    if (rowsRequest === controller) {
      rowsRequest = null;
      if (gridProjectionPending) {
        gridProjectionPending = false;
        if (!controller.signal.aborted && gridTransitionSource === null) refreshGridProjection();
      }
      if (gridScrollPending) {
        gridScrollPending = false;
        scrollReviewRows();
      }
    }
  }
}

function notesForRow(rowId) {
  return state.cellNotes.get(String(rowId)) || {};
}

async function refreshBookmarksView() {
  if (state.bookmarksOnly || state.groups.includes(BOOKMARK_GROUP_COLUMN)) {
    await loadRows(true);
  } else {
    renderGrid();
  }
  const selected = state.rows.find(row => String(row[0]) === String(state.selected));
  if (selected) await showDetails(selected);
}

function showCaseStart() {
  if (state.cases.length) {
    clearGrid("Open an investigation", [["Open case library", "cases-list"], ["New case…", "new-case"]],
      "Select a case to review its evidence, findings and investigation history.");
  } else {
    clearGrid("Start an investigation", [["New case…", "new-case"], ["Import portable case…", "import-portable"]],
      "Create a case for your evidence or open a portable Kogarasu case.");
  }
}

function clearGrid(message, actions = [], description = "") {
  endGridTransition();
  paintedGrid = null;
  $("head").innerHTML = "";
  $("body").innerHTML = "";
  $("cols").innerHTML = "";
  $("grid-empty").hidden = false;
  const empty = $("grid-empty");
  empty.textContent = message;
  if (actions.length) {
    const title = document.createElement("h2");
    title.textContent = message;
    const detail = document.createElement("p");
    detail.textContent = description;
    empty.replaceChildren(title, detail);
    const controls = document.createElement("div");
    controls.className = "empty-grid-actions";
    for (const [label, action] of actions) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "btn";
      button.textContent = label;
      button.addEventListener("click", () => act(action, button));
      controls.append(button);
    }
    empty.append(controls);
  }
  $("pageinfo").textContent = "";
  updateGridPager();
}

/* Every column in the order the analyst gave them: the row id first, then the order kept with the analysis,
   the columns it does not name following in their own order. */
function orderedColumns() {
  const all = state.columns.map((name, index) => ({ name, index }));
  if (!state.colOrder.length) return all;
  const rank = new Map(state.colOrder.map((header, position) => [header + 1, position]));
  return all.sort((a, b) => {
    if (a.index === 0 || b.index === 0) return a.index === 0 ? -1 : 1;
    return (rank.has(a.index) ? rank.get(a.index) : 1e6 + a.index) - (rank.has(b.index) ? rank.get(b.index) : 1e6 + b.index);
  });
}

/* What a rule paints, as the desktop's rule says it: the colours it applies, the font it sets. */
function ruleCss(rule) {
  const parts = [];
  if (rule.use_background !== false) parts.push(`background:${rule.background}`);
  if (rule.use_foreground !== false) parts.push(`color:${rule.foreground}`);
  if (rule.use_font !== false) {
    if (rule.bold) parts.push("font-weight:600");
    if (rule.italic) parts.push("font-style:italic");
    const lines = [rule.underline ? "underline" : "", rule.strikeout ? "line-through" : ""].filter(Boolean);
    if (lines.length) parts.push(`text-decoration:${lines.join(" ")}`);
    if (rule.font_family) parts.push(`font-family:${String(rule.font_family).replace(/[^\w ,'"-]/g, "")}`);
    if (Number(rule.font_size) > 0) parts.push(`font-size:${Number(rule.font_size)}pt`);
  }
  return parts.join(";");
}

const GRID_MARK_WIDTH = 30;
const GRID_NOTE_WIDTH = 112;
const GRID_LEADING_WIDTH = GRID_MARK_WIDTH + GRID_NOTE_WIDTH;
const MAX_SCROLL_WIDTH = 8_000_000;

function pinSide(column) {
  return state.pinned.has(column) ? "left" : state.pinnedRight.has(column) ? "right" : "";
}

function visibleColumns() {
  const hidden = allHiddenColumns();
  const columns = orderedColumns().filter(item => !hidden.has(item.index));
  const bands = { left: [], right: [], "": [] };
  for (const item of columns) bands[pinSide(item.index - 1)].push(item);
  return [...bands.left, ...bands[""], ...bands.right];
}

/* Keep the real column order and scroll width, but create cells only around the
   viewport. Sparse response arrays distinguish an unloaded value from SQL NULL. */
let columnGeometry;
function gridColumnGeometry() {
  const settings = JSON.stringify([state.colOrder, state.widths, [...state.hidden], [...state.caseHidden], [...state.hiddenEmpty],
    [...state.pinned], [...state.pinnedRight]]);
  if (columnGeometry?.names === state.columns && columnGeometry.settings === settings) return columnGeometry;
  const columns = visibleColumns();
  const edges = new Float64Array(columns.length + 1);
  edges[0] = GRID_LEADING_WIDTH;
  let leftPins = 0, rightPins = 0;
  columns.forEach(({ name, index }, i) => {
    edges[i + 1] = edges[i] + (state.widths[index] || defaultWidth(name, index));
    if (state.pinned.has(index - 1)) leftPins++;
    else if (state.pinnedRight.has(index - 1)) rightPins++;
  });
  columnGeometry = { names: state.columns, settings, columns, edges, leftPins, rightPins };
  return columnGeometry;
}

function columnWindow() {
  if (state.columns.length <= GRID_COLUMN_WINDOW_THRESHOLD) {
    columnGeometry = null;
    return visibleColumns();
  }
  const { columns, edges, leftPins, rightPins } = gridColumnGeometry();
  const wrap = $("gridbody");
  const count = columns.length, width = edges[count], viewport = wrap.clientWidth;
  // Browsers cap element widths. Compress only the unmounted gaps, preserving
  // the real widths of pinned fields and every cell in the viewport.
  const displayWidth = Math.min(width, MAX_SCROLL_WIDTH);
  const scroll = Math.max(0, Math.min(wrap.scrollLeft, displayWidth - viewport));
  const logical = displayWidth === width ? scroll : scroll * (width - viewport) / Math.max(1, displayWidth - viewport);
  function firstEdgeBeyond(x) {
    let low = 0, high = count;
    while (low < high) {
      const mid = Math.floor((low + high) / 2);
      if (edges[mid] <= x) low = mid + 1;
      else high = mid;
    }
    return low;
  }
  const start = Math.max(leftPins, Math.min(count - rightPins, firstEdgeBeyond(logical - 400) - 1));
  const end = Math.max(start, Math.min(count - rightPins, firstEdgeBeyond(logical + viewport + 400)));
  const before = edges[start] - edges[leftPins], after = edges[count - rightPins] - edges[end];
  const reduction = Math.min(before + after, width - displayWidth);
  const reduceBefore = Math.max(0, Math.min(before, Math.max(reduction - after, logical - scroll)));
  const result = [];
  function addFields(first, last) {
    for (let i = first; i < last; i++) result.push({ ...columns[i], width: edges[i + 1] - edges[i] });
  }
  addFields(0, leftPins);
  if (before > reduceBefore) result.push({ width: before - reduceBefore });
  addFields(start, end);
  const reduceAfter = reduction - reduceBefore;
  if (after > reduceAfter) result.push({ width: after - reduceAfter });
  addFields(count - rightPins, count);
  return result;
}

let columnWindowTimer;
let columnWindowFrame = null;
let columnWindowLeft = $("gridbody").scrollLeft;
let columnWindowWidth = $("gridbody").clientWidth;
function refreshColumnViewport() {
  const current = () => state.openCase && state.columns.length > GRID_COLUMN_WINDOW_THRESHOLD && !state.grouped
    && $("gridbody").clientWidth > 0
    && state.columnContext === gridSourceKey();
  if (!current()) return;
  if (columnWindowFrame === null) columnWindowFrame = requestAnimationFrame(() => {
    columnWindowFrame = null;
    if (current()) renderGrid(true);
  });
  clearTimeout(columnWindowTimer);
  columnWindowTimer = setTimeout(() => {
    if (current()) refreshGridProjection();
  }, 100);
}
$("gridbody").addEventListener("scroll", () => {
  const left = $("gridbody").scrollLeft;
  if (left === columnWindowLeft) return;
  columnWindowLeft = left;
  refreshColumnViewport();
}, { passive: true });
new ResizeObserver(() => {
  const width = $("gridbody").clientWidth;
  if (width === columnWindowWidth) return;
  columnWindowWidth = width;
  refreshColumnViewport();
}).observe($("gridbody"));

/* "Highlight matches (empty = disable)", the desktop's own control: the text is cut
   around the term, each piece escaped, and only the pieces are marked. */
function markText(text, terms) {
  const raw = String(text === null || text === undefined ? "" : text);
  const wanted = [...new Set((Array.isArray(terms) ? terms : [terms]).filter(Boolean).map((term) => String(term).toLowerCase()))];
  if (!wanted.length) return escapeHtml(raw);
  const lower = raw.toLowerCase();
  // Every occurrence of every term, case-insensitive; overlapping ones are one mark (the desktop paints the union).
  const spans = [];
  for (const needle of wanted) {
    for (let at = lower.indexOf(needle); at >= 0; at = lower.indexOf(needle, at + needle.length)) {
      spans.push([at, at + needle.length]);
    }
  }
  spans.sort((x, y) => x[0] - y[0] || y[1] - x[1]);
  const merged = [];
  for (const span of spans) {
    const last = merged[merged.length - 1];
    if (last && span[0] <= last[1]) last[1] = Math.max(last[1], span[1]);
    else merged.push([...span]);
  }
  let out = "";
  let from = 0;
  for (const [start, end] of merged) {
    out += escapeHtml(raw.slice(from, start)) + "<mark>" + escapeHtml(raw.slice(start, end)) + "</mark>";
    from = end;
  }
  return out + escapeHtml(raw.slice(from));
}

async function openHighlight() {
  if (!state.columns.length) { say("Open an analysis first", true); return; }
  const answer = await ask({ title: "Highlight text", label: "Text to highlight",
                             note: "Empty turns the highlight off.", value: state.highlight || "" });
  if (answer === null) return;
  state.highlight = answer.trim();
  renderGrid();
  say(state.highlight ? `Highlighting “${state.highlight}”` : "Highlight off");
}

/* ---------- the grouping bar (desktop parity: drag a header, numbered levels, × per level) ---------- */
const GROUP_MIME = "application/x-fireblade-column";
const GROUP_LEVEL_MIME = "application/x-fireblade-group-level";
const BOOKMARK_GROUP_COLUMN = -2;
const TAG_GROUP_COLUMN = -3;
const BOOKMARK_GROUP_LABEL = "Bookmark status";
function markGroupColumn() {
  return state.bookmarkCount && !state.payload?.has_row_tags && !Object.keys(state.payload?.row_marks || {}).length
    ? BOOKMARK_GROUP_COLUMN : TAG_GROUP_COLUMN;
}
function markGroupHeader() {
  const name = groupColumnName(markGroupColumn());
  return `<th draggable="true" data-bookmark-group aria-label="${name}" title="Drag to group by ${name.toLowerCase()}">
  <button type="button" class="mark-settings" data-row-mark-settings aria-label="Configure quick tags"
    title="Configure quick observation tags and their grid colours.">#</button></th>`;
}

function noteColumnHeader() {
  $("grid").classList.toggle("note-unpinned", !copyPrefs.notePinned);
  const label = copyPrefs.notePinned ? "Unpin note column" : "Pin note column";
  return `<th scope="col" class="grid-note-column">Note<button type="button" class="note-pin" aria-label="${label}" title="${label}" aria-pressed="${copyPrefs.notePinned}"></button></th>`;
}

function groupColumnName(column) {
  if (column === TAG_GROUP_COLUMN) return "Row tags";
  return column === BOOKMARK_GROUP_COLUMN ? BOOKMARK_GROUP_LABEL : state.columns[column + 1];
}

function renderGroupBar() {
  const chips = $("group-chips");
  const hint = $("group-label");
  const clear = $("group-clear");
  if (!chips) return;
  $("recmd-review").hidden = !Object.keys(currentRecmdColumns()).length;
  $("finding-scope-indicator").hidden = !hasExactSourceCondition(state.expression);
  renderGroupTrail($("group-path"), state.path, (value, depth) =>
    `${groupColumnName(state.groups[depth])}: ${groupPathValue(value)}`, returnToGridGroup);
  $("grid-group-back").hidden = !state.path.length;
  chips.innerHTML = "";
  if (!state.groups.length) {
    hint.hidden = false;
    hint.textContent = "Drag headers to reorder, group here, or hide at the top";
    clear.hidden = true;
    return;
  }
  hint.hidden = true;
  clear.hidden = false;
  state.groups.forEach((column, level) => {
    if (level) chips.appendChild(groupSeparator(level));
    chips.appendChild(groupChip(level, column));
  });
  chips.appendChild(groupSeparator(state.groups.length));
}

function groupChip(level, column) {
  const chip = document.createElement("span");
  chip.className = "gchip";
  chip.dataset.level = String(level);
  chip.innerHTML = `<span class="gnum">${level + 1}</span><span class="gname">${escapeHtml(groupColumnName(column) || `column ${column + 1}`)}</span>`;
  const close = document.createElement("button");
  close.className = "gx";
  close.title = "Remove this grouping level";
  close.textContent = "×";
  close.addEventListener("click", () => removeGroupLevel(level));
  chip.appendChild(close);
  return chip;
}

function groupSeparator(position) {
  const sep = document.createElement("span");
  sep.className = "gsep";
  sep.dataset.position = String(position);
  sep.textContent = position === state.groups.length ? "+" : "›";
  sep.title = position === state.groups.length
    ? "Drop a header here to add a level at the end"
    : "Drop a header here to insert a level at this position";
  return sep;
}

function addGroupColumn(groupIndex, position) {
  if (groupIndex !== BOOKMARK_GROUP_COLUMN && groupIndex !== TAG_GROUP_COLUMN &&
      (!Number.isInteger(groupIndex) || groupIndex < 0 || groupIndex >= state.columns.length - 1)) return;
  if (state.groups.includes(groupIndex)) { say("This column is already grouped", true); return; }
  const at = position === undefined || position === null ? state.groups.length : Math.min(position, state.groups.length);
  state.groupBranches.clear();
  state.groups.splice(at, 0, groupIndex);
  state.path = [];
  renderGroupBar();
  loadRows(true);
}

function removeGroupLevel(level) {
  if (level < 0 || level >= state.groups.length) return;
  state.groupBranches.clear();
  state.groups.splice(level, 1);
  state.path = [];
  renderGroupBar();
  loadRows(true);
}

function clearGrouping() {
  state.groups = [];
  state.groupBranches.clear();
  state.expandAll = false;
  state.path = [];
  state.interval = "";
  renderGroupBar();
  loadRows(true);
}

/* ---------- column auto-fit: double-click the grip to size the column to its content ---------- */
function fitColumnToContent(column) {
  const canvas = document.createElement("canvas");
  const ctx = canvas.getContext("2d");
  ctx.font = getComputedStyle(document.body).font || "13px sans-serif";
  const header = $("head").querySelector(`th[data-column="${column}"]`);
  if (header) ctx.font = getComputedStyle(header).font;
  let max = Math.ceil(ctx.measureText(String(state.columns[column] || "")).width) + 52;
  ctx.font = getComputedStyle(document.body).font || "13px sans-serif";
  for (const row of state.rows) {
    const value = row[column];
    if (value === null || value === undefined || value === "") continue;
    const width = ctx.measureText(String(value)).width;
    if (width > max) max = width;
  }
  state.widths[column] = Math.max(24, Math.min(1200, Math.ceil(max + 16)));
  renderGrid();
  saveLayoutSoon();
}

const artifactFieldLabels = new Map([
  ["eventid", "Event identifier"], ["eventcode", "Event identifier"],
  ["processid", "Process identifier"], ["parentprocessid", "Parent process identifier"],
  ["executablepath", "Executable path"], ["executablename", "Executable name"],
  ["executable", "Executable"], ["commandline", "Command line"], ["entrynumber", "Entry number"],
  ["targetpath", "Target path"], ["keypath", "Registry key"], ["batchkeypath", "Registry key"],
  ["url", "URL"], ["visiturl", "Visited URL"], ["downloadurl", "Download URL"],
  ["remoteaddress", "Remote endpoint"], ["destinationip", "Destination address"],
  ["appid", "Application identifier"], ["sha256", "SHA-256 digest"],
]);
const securityEventNames = new Map([
  ["4624", "Successful logon"], ["4625", "Failed logon"], ["4648", "Explicit credentials"],
  ["4672", "Special privileges assigned"], ["4688", "Process created"],
  ["4697", "Service installed"], ["4698", "Scheduled task created"],
  ["4720", "Account created"], ["4726", "Account deleted"], ["4740", "Account locked out"],
]);

function artifactValueLabel(role, value, provider) {
  if (!role || value == null || value === "") return "";
  if (role === "Event identifier" && String(provider).toLowerCase() === "microsoft-windows-security-auditing") {
    const event = securityEventNames.get(String(value));
    if (event) return "Windows Security · " + event;
  }
  return role;
}

let columnTipRequest;
let columnTipTimer;
let columnTipHeader;

function dismissColumnTip() {
  clearTimeout(columnTipTimer);
  columnTipRequest?.abort();
  columnTipRequest = null;
  columnTipHeader?.removeAttribute("aria-describedby");
  columnTipHeader = null;
  $("grid-column-tip").hidden = true;
}

function scheduleColumnTip(event) {
  const header = event.target.closest("th[data-column]");
  if (!header || Number(header.dataset.column) <= 0 || columnTipHeader === header) return;
  dismissColumnTip();
  columnTipHeader = header;
  const source = gridSourceKey(), column = Number(header.dataset.column) - 1;
  const context = emptyColumnScope(), key = JSON.stringify(context);
  const current = () => header.isConnected && columnTipHeader === header && gridSourceKey() === source
    && key === JSON.stringify(emptyColumnScope());
  columnTipTimer = setTimeout(async () => {
    if (!current()) return;
    const controller = new AbortController();
    columnTipRequest = controller;
    try {
      const stats = await apiAbortable(`${activeAnalysisPath()}/column-stats`, controller.signal, {
        column, context, recorded_path: currentAnalysis()?.recorded_path,
      });
      if (!current() || controller.signal.aborted) return;
      const tip = $("grid-column-tip");
      tip.textContent = `${state.columns[column + 1]} · ${stats.rows} rows · ${stats.filled} filled · ${stats.rows - stats.filled} empty · ${stats.distinct} distinct`;
      tip.hidden = false;
      header.setAttribute("aria-describedby", tip.id);
      const rect = header.getBoundingClientRect();
      placePopup(tip, rect.left, rect.bottom + 3);
    } catch (error) {
      if (!controller.signal.aborted && current()) say(error.message, true);
    }
  }, 650);
}

const fieldRolesBySchema = new WeakMap();
function gridFieldRoles(columns) {
  let fields = fieldRolesBySchema.get(columns);
  if (fields) return fields;
  const roles = new Map();
  let providerColumn = -1;
  columns.forEach((name, index) => {
    const key = name.toLowerCase().replace(/[^a-z0-9]/g, "");
    if (artifactFieldLabels.has(key)) roles.set(index, artifactFieldLabels.get(key));
    if (providerColumn < 0 && ["provider", "providername", "eventprovider"].includes(key)) providerColumn = index;
  });
  fields = {roles, providerColumn};
  fieldRolesBySchema.set(columns, fields);
  return fields;
}

function renderGrid(deferColumns = false, announce = true) {
  const loading = $("grid-loading");
  if (loading && !loading.hidden && state.columnContext !== gridSourceKey()) return;
  dismissColumnTip();
  const empty = $("grid-empty");
  renderGroupBar();
  if (!state.grouped) $("group-chart").hidden = true;
  updateGridPager();
  if (state.grouped) { renderGroupedGrid(announce); return; }
  const shown = columnWindow();
  if (!state.columns.length) {
    clearGrid("No analysis open.");
    return;
  }
  const outline = state.payload?.outline;
  empty.hidden = (outline || state.rows).length > 0;
  if (state.total) empty.textContent = "No rows in this range.";
  else if (state.bookmarksOnly) empty.textContent = "No bookmarked rows match this view.";
  else if (state.search || state.filters.length || state.expression) empty.textContent = "No row matches these filters.";
  else empty.textContent = "This analysis is empty.";

  // The header follows `shown`, like the body: a hidden column must not leave its
  // title behind. An absolute index keeps the filters, sorts and widths addressed.
  const widths = shown.map(item => item.width || state.widths[item.index] || defaultWidth(state.columns[item.index], item.index));
  $("grid").style.width = `${GRID_LEADING_WIDTH + widths.reduce((total, width) => total + width, 0)}px`;
  $("cols").innerHTML = `<col style="width:${GRID_MARK_WIDTH}px"><col style="width:${GRID_NOTE_WIDTH}px">` + shown.map(({ index, width }) =>
    `<col style="width:${width || state.widths[index] || defaultWidth(state.columns[index], index)}px">`).join("");

  const head = ['<tr>', markGroupHeader(), noteColumnHeader()];
  shown.forEach(({ index }) => {
    if (index === undefined) { head.push('<th class="column-spacer"></th>'); return; }
    const name = state.columns[index];
    const multi = state.multiSort.findIndex((item) => item.column === index - 1);
    // state.sort names a column by its position without the row-id column, like multiSort does
    const sorted = state.sort === index - 1 || multi >= 0;
    const flag = state.sort === index - 1 ? state.descending : (multi >= 0 ? state.multiSort[multi].descending : false);
    const arrow = sorted ? (flag ? "▼" : "▲") + (multi >= 0 ? String(multi + 1) : "") : "";
    const sortOrder = sorted && multi <= 0 ? ` aria-sort="${flag ? "descending" : "ascending"}"` : "";
    const label = escapeHtml(name);
    head.push(`<th scope="col" class="${sorted ? "sorted" : ""}"${sortOrder} data-column="${index}" draggable="${index === 0 ? "false" : "true"}" title="${label}"${index ? ' aria-description="Drag to reorder, group, or hide at the top. The column values menu also offers Hide column."' : ""}>
      ${index ? `<div class="column-heading">
        <button type="button" class="column-sort" aria-label="Sort by ${label}" title="Sort by ${label}"><span class="column-name">${label}</span><span class="sort" aria-hidden="true">${arrow}</span></button>
        <button type="button" class="column-values" data-column-values="${index - 1}" aria-label="Values in ${label}" title="View values or hide this column"></button>
      </div>` : '<span class="column-name">Row</span>'}
      <span class="grip" data-grip="${index}"></span></th>`);
  });
  head.push("</tr>");
  // One leading cell for the checkbox column, then one per column.
  head.push('<tr class="colfilter"><th></th><th class="grid-note-column"></th>');
  shown.forEach(({ index }) => {
    if (index === undefined) { head.push('<th class="column-spacer"></th>'); return; }
    if (index === 0) { head.push("<th></th>"); return; }
    const current = state.filters.find((item) => item.column === index - 1);
    // The operator is shown as a small icon on the left of the field and chosen from a list; the
    // field holds the value alone. (Typing a prefix such as "=" or "!=" still works.)
    const operator = current ? current.operator : (state.filterOps[index - 1] || "contains");
    const meaning = (FILTER_OPERATORS.find(([code]) => code === operator) || [])[2] || operator;
    const valueFilter = operator === "one_of" ? JSON.parse(current.value).length + " selected" : null;
    head.push(`<th data-filter-column="${index}"><div class="fcell"><button class="fop" data-fop="${index - 1}" aria-label="Filter comparison for ${escapeHtml(state.columns[index])}: ${escapeHtml(meaning)}" title="Comparison: ${escapeHtml(meaning)}">${FILTER_GLYPHS[operator] || "≈"}</button>`
      + `<input data-filter="${index - 1}" aria-label="Filter ${escapeHtml(state.columns[index])}" placeholder="${valueFilter || "Filter…"}" value="${escapeHtml(current && !valueFilter ? current.value : "")}"></div></th>`);
  });
  head.push("</tr>");
  const filterEditor = document.activeElement?.closest("#head input[data-filter]");
  const headerButton = document.activeElement?.closest("#head th[data-column] button");
  $("head").innerHTML = head.join("");
  if (filterEditor) {
    restoreFilterEditor(filterEditor);
  } else if (headerButton) {
    const column = headerButton.closest("th").dataset.column;
    const control = headerButton.matches(".column-sort") ? ".column-sort" : ".column-values";
    $("head").querySelector(`th[data-column="${column}"] ${control}`)?.focus({ preventScroll: true });
  }

  const clipped = document.documentElement.classList.contains("rowclip");
  const wrapSettings = gridWrapSettings();
  const wrapColumns = Object.keys(wrapSettings.gridWrap).length || Object.keys(wrapSettings.caseWrap).length
    ? columnKeysForReview() : null;
  const tagPalette = new Map(quickMarks().map(mark => [mark.code, markColours(mark)]));
  const booleanFields = booleanColumns();
  const { roles, providerColumn } = gridFieldRoles(state.columns);
  const dataRows = state.rows.map((row) => {
    const id = row[0];
    const rowId = String(id), selected = rowSelected(id);
    const evidence = alertEvidence.columnsForRow(id);
    // Column 0 is the row identifier: it gets its own cell, after the checkbox one.
    const rowNotes = notesForRow(id);
    // The rule is found once, before the cells: a visual needs it per cell.
    const matched = state.styles[String(id)];
    const rule = matched && matched.length ? state.ruleSet[matched[0]] : null;
    const cells = shown.map(({ index }) => {
      if (index === undefined) return '<td class="column-spacer"></td>';
      const wrap = index && wrapColumns ? cellWrapSetting(wrapSettings, wrapColumns[index], rowId) : undefined;
      const value = row[index];
      const clock = state.payload?.clock_display?.[rowId]?.[index];
      const text = clock ?? (value === undefined ? "…" : value === null || value === ""
        ? "∅" : String(value));
      const noted = rowNotes[String(index - 1)];
      const cls = [value === null || value === "" ? "cellnull" : (index === 0 ? "rowid" : ""),
                   noted ? "noted" : "", evidence?.has(index - 1) ? "alert-evidence-match" : "",
                   wrap === true ? "grid-wrap-text" : wrap === false ? "grid-nowrap-text" : "",
                   cellSelected(id, index - 1) ? "cell-selected" : "",
                   activeCell?.id === String(id) && activeCell.column === index - 1 ? "activecell" : ""
      ].filter(Boolean).join(" ");
      const title = noted || clock ? ` title="${escapeHtml([noted, clock && value].filter(Boolean).join("\n"))}"` : "";
      const visual = rule ? visualCell(rule, index - 1, row[index]) : null;
      // A rule aimed at one cell colours that cell and leaves the row alone.
      const cellRule = rule && rule.target !== null && rule.target !== undefined
        && (!rule.visual || rule.visual === "none") && Number(rule.target) === index - 1;
      const painted = visual ? ` style="${visual.style}"`
        : (cellRule ? ` style="${ruleCss(rule)}"` : "");
      // Wrapped but not fitted: the text lives in a box as tall as the row.
      const [open, close] = clipped && wrap === undefined ? ['<div class="clip">', "</div>"] : ["", ""];
      const meaning = artifactValueLabel(roles.get(index), value, row[providerColumn]);
      const content = (state.highlight || state.search) ? markText(text, [state.highlight, state.search])
        : booleanFields.has(index - 1) ? renderBoolean(text) : escapeHtml(text);
      return `<td class="${cls}${visual ? ` ${visual.cls}` : ""}"${title}${painted} data-cell="${index - 1}">${open}`
        + (visual && visual.icon ? `<span class="vicon" style="color:${visual.ink}">${visual.icon}</span>` : "")
        + (meaning ? `<span class="artifact-value" title="${escapeHtml(meaning)}">${content}</span>` : content)
        + `${noted ? '<span class="notemark"></span>' : ""}${close}</td>`;
    }).join("");
    const bookmark = state.bookmarks.has(String(id));
    const note = bookmarkNoteText(state.bookmarks.get(String(id)));
    const quick = state.payload?.row_marks?.[id];
    const markHelp = tagPalette.size ? ROW_MARK_HELP : BOOKMARK_HELP;
    // "none" is a string, and a string is true: a rule without a visual format must
    // still paint its row. (This cost a silent regression: every plain colour rule
    // stopped painting the day the server started sending visual: "none".)
    const plain = rule && (!rule.visual || rule.visual === "none")
      && (rule.target === null || rule.target === undefined);
    const paint = (plain ? ruleCss(rule) : "") + (quick ? ";" + tagRowStyle(tagPalette.get(quick.code) || defaultTagColours) : "");
    const style = paint ? ` style="${paint}"` : "";
    const result = currentAnalysis()?.result_grid;
    const noteControl = result
      ? '<button type="button" class="grid-note-button" data-result-source aria-label="Open source row" title="Open source row">↗</button>'
      : `<button type="button" class="grid-note-button" data-row-note aria-label="Edit row note"
        title="${escapeHtml(note || "Edit row note")}">${escapeHtml(note) || '<span class="grid-note-empty" aria-hidden="true">✎</span>'}</button>`;
    return `<tr data-row="${escapeHtml(rowId)}" class="${selected ? "sel" : ""}${quick ? " tagged-row" : ""}"${style}>
      <td class="markcell"><div class="grid-row-controls"><button data-row-select type="button"
        aria-label="Select row ${escapeHtml(rowId)}" aria-pressed="${selected}" title="Select row"></button>${result ? "" : `<button class="cb${quick ? " quick-mark" : ""}${bookmark ? " marked" : ""}" type="button"
        title="${escapeHtml(note || [quick?.label, bookmark && "Bookmarked", markHelp].filter(Boolean).join(" · "))}"
        aria-label="${escapeHtml(rowMarkLabel(id, quick, bookmark, tagPalette.size))}" aria-description="${markHelp}">${quick ? escapeHtml(quick.code || "●") : ""}</button>`}</div></td>
      <td class="grid-note-column">${noteControl}</td>${cells}</tr>`;
  });
  let nextRow = 0;
  const rendered = outline
    ? outline.map((record) => record ? outlineRow(record, shown.length + 2) : dataRows[nextRow++])
    : dataRows;
  $("body").innerHTML = gridVirtualSpacer(shown.length + 2, state.offset) + rendered.join("")
    + gridVirtualSpacer(shown.length + 2, gridPageTotal() - state.offset - rendered.length)
    + footerRowsHtml(shown, 1);

  const total = gridPageTotal();
  const from = total ? state.offset + 1 : 0;
  const to = Math.min(state.offset + rendered.length, total);
  $("pageinfo").textContent = `${from}–${to} / ${total} ${outline ? "entries" : "row(s)"}`;
  if (announce && $("analysis-view").style.display !== "none") {
    say(`${state.total} row(s) in this analysis${state.filters.length ? ` — ${state.filters.length} filter(s)` : ""}`);
  }
  applyPinning();
  if (deferColumns !== true) refreshGridProjection();
}

function groupControls(path, open) {
  const name = escapeHtml(groupPathValue(path.at(-1)));
  return `<button type="button" class="group-toggle" data-branch="${escapeHtml(JSON.stringify(path))}" aria-expanded="${open}"
    aria-label="${open ? "Collapse" : "Expand"} ${name}">${open ? "▾" : "▸"}</button>
    <button type="button" class="group-focus" title="Show only this group" aria-label="Focus ${name}">↗</button>`;
}

function outlineRow(record, colspan) {
  const depth = record.path.length;
  const name = groupColumnName(state.groups[depth - 1]);
  const [value, count, ...summaries] = record.values;
  const label = `${name}: ${value === null || value === "" ? "(empty)" : value}`;
  const summary = summaries.length ? ` · ${summaries.map((item, index) =>
    summaryText(state.payload.summaries[index], item)).join(" · ")}` : "";
  const open = state.expandAll !== state.groupBranches.has(JSON.stringify(record.path));
  const path = record.footer ? "" : ` data-outline-path="${escapeHtml(JSON.stringify(record.path))}"`;
  return `<tr class="${record.footer ? "gfooter" : "outline-group"}"${path}>
    <td colspan="${colspan}" style="padding-left:${8 + (depth - 1) * 14}px">
    ${record.footer ? "Total · " : groupControls(record.path, open)}<b>${escapeHtml(label)}</b> — ${count} row(s)${escapeHtml(summary)}</td></tr>`;
}

/* The desktop charts the grouped counts; this is the same page of groups as the
   grid, so the bars and the table can never disagree. */
const CHART_ROWS = 14;

function renderGroupChart() {
  const box = $("group-chart");
  if (!state.grouped || !state.rows.length) { box.hidden = true; box.innerHTML = ""; return; }
  const name = groupColumnName(state.groups[state.path.length]) || "group";
  const entries = state.rows.slice(0, CHART_ROWS).map((row) => ({
    label: row[0] === null || row[0] === "" ? "(empty)" : String(row[0]),
    count: Number(row[1]) || 0,
  }));
  const peak = Math.max(1, ...entries.map((entry) => entry.count));
  const bars = entries.map((entry) => `<div class="bar" title="${escapeHtml(entry.label)}">
      <span class="label">${escapeHtml(entry.label)}</span>
      <span class="track"><span class="fill" style="width:${Math.round(entry.count / peak * 100)}%"></span></span>
      <span class="count">${entry.count}</span></div>`).join("");
  const more = state.rows.length > CHART_ROWS
    ? `<div class="more">… ${state.rows.length - CHART_ROWS} more group(s) in this range</div>` : "";
  box.hidden = false;
  box.innerHTML = `<div class="bar"><span class="label"><b>${escapeHtml(name)}</b></span>
      <span class="track"></span><span class="count">rows</span></div>${bars}${more}`;
}

let groupHeaderPage = 0;

function sourceGroupHeaders(colspan) {
  const fields = visibleColumns().filter(item => item.index > 0);
  const size = 64;
  groupHeaderPage = Math.min(groupHeaderPage, Math.max(0, Math.ceil(fields.length / size) - 1));
  const move = (direction, disabled, label) => fields.length <= size ? "" :
    `<button type="button" class="btn" data-group-field-page="${direction}" aria-label="${label}" ${disabled ? "disabled" : ""}>${direction < 0 ? "‹" : "›"}</button>`;
  const start = groupHeaderPage * size;
  const headers = fields.slice(start, start + size).map(({ index, name }) =>
    `<span role="columnheader" draggable="true" data-group-field="${index - 1}" title="Drag to group by ${escapeHtml(name)}, or drop at the top to hide">${escapeHtml(name)}</span>`).join("");
  return `<tr><td colspan="${colspan}"><div class="group-field-strip">
    ${move(-1, !start, "Previous source columns")}<div role="row" class="group-field-list">${headers}</div>
    ${move(1, start + size >= fields.length, "Next source columns")}</div></td></tr>`;
}

function renderGroupedGrid(announce = true) {
  $("grid").style.width = "";
  const column = state.groups[state.path.length];
  const name = groupColumnName(column) || `column ${column + 1}`;
  const empty = $("grid-empty");
  empty.hidden = state.rows.length > 0;
  empty.textContent = "No group at this level.";

  const summaries = (state.payload && state.payload.summaries) || [];
  $("cols").innerHTML = `<col style="width:${GRID_MARK_WIDTH}px"><col style="width:${GRID_NOTE_WIDTH}px"><col style="width:44px"><col style="width:72px"><col>`
    + summaries.map(() => '<col style="width:130px">').join("");
  $("head").innerHTML = `<tr>${markGroupHeader()}${noteColumnHeader()}<th>#</th><th>Rows</th><th>${escapeHtml(name)}</th>`
    + summaries.map((item) => `<th title="${escapeHtml(item.name)}">`
      + `${escapeHtml(item.operation)} ${escapeHtml(item.name)}</th>`).join("") + "</tr>";

  const colspan = 5 + summaries.length;
  $("head").insertAdjacentHTML("beforeend", sourceGroupHeaders(colspan));
  $("body").innerHTML = gridVirtualSpacer(colspan, state.offset) + state.rows.map((row, position) => {
    const value = row[0];
    const count = row[1];
    const text = value === null || value === "" ? "(empty)" : String(value);
    return `<tr data-group="${escapeHtml(text)}" data-group-depth="${state.path.length}" data-value="${escapeHtml(String(value ?? ""))}"${value === null ? " data-group-null" : ""}>
      <td><span class="cb"></span></td><td class="grid-note-column"></td>
      <td class="rowid">${state.offset + position + 1}</td>
      <td class="group-count">${count}</td>
      <td title="${escapeHtml(text)}">${groupControls([...state.path, value], false)} ${escapeHtml(text)}</td>
      ${summaries.map((_item, offset) => {
        const value = row[2 + offset];
        return `<td class="group-summary">${value === null || value === undefined ? "" : escapeHtml(String(value))}</td>`;
      }).join("")}</tr>`;
  }).join("") + gridVirtualSpacer(colspan, gridPageTotal() - state.offset - state.rows.length)
    + footerRowsHtml([], 4 + summaries.length);

  const count = gridPageTotal();
  const from = count ? state.offset + 1 : 0;
  const to = Math.min(state.offset + state.rows.length, count);
  renderGroupChart();
  $("pageinfo").textContent = `${from}–${to} / ${count} group(s) — ${state.total} row(s)`;
  if (announce && $("analysis-view").style.display !== "none") {
    say(`Grouped by ${name} — ${state.rows.length} group(s) in this range, ${state.total} row(s) in the analysis`);
  }
}

/* The summary lines under the rows: a group's own (placed in the column each summary names) and
   the totals of the whole filtered analysis, as the desktop's grid draws its footers. */
function summaryText(item, value) {
  return `${item.operation} ${value === null || value === undefined ? "∅" : value}`;
}

function footerRowsHtml(columns, leading) {
  const payload = state.payload || {};
  let html = "";
  if (payload.footer && (payload.summaries || []).length && payload.footer_mode !== "hidden") {
    const placed = new Map();
    (payload.summaries || []).forEach((item, offset) => {
      const target = (payload.summary_footers || [])[offset];
      const column = target === null || target === undefined ? item.column : target;
      if (column >= 0) placed.set(column, (placed.get(column) ? placed.get(column) + " · " : "") + summaryText(item, payload.footer[offset]));
    });
    if (placed.size) {
      html += `<tr class="gfooter" title="The summaries of this group"><td></td><td></td>${columns.map(({ index }) =>
        `<td>${index === 0 ? "Σ" : escapeHtml(placed.get(index - 1) || "")}</td>`).join("")}</tr>`;
    }
  }
  if (payload.totals && (payload.total_summaries || []).length) {
    const text = payload.total_summaries.map((item, offset) =>
      `${escapeHtml(item.name)}: ${escapeHtml(summaryText(item, payload.totals[offset]))}`).join(" · ");
    html += `<tr class="gtotal" title="The totals of the whole filtered analysis"><td></td><td colspan="${Math.max(1, columns.length + leading)}"><b>Total</b> — ${text}</td></tr>`;
  }
  return html;
}

async function completeRow(row, readProvenance = false) {
  const projected = state.payload?.projection;
  if (!row || (!projected && !readProvenance) || row._complete) return row;
  const grid = capturedGrid(), columns = state.columns;
  const payload = await readSourceProof(grid.caseId, grid.index, row[0], grid.recordedPath);
  if (!grid.current() || state.columns !== columns) return null;
  if (projected) {
    if (payload.values.length !== columns.length - 1) throw new Error("The source columns changed. Reload the analysis.");
    const values = [...payload.values];
    // The source endpoint is the raw evidence. Timestamp and translated reader
    // representations can differ from that evidence in the displayed grid.
    const formatted = new Set(copyPrefs.dateFormat === "source" ? [] : state.timestamps.map(index => index + 1));
    for (const conversion of payload.date_conversions || []) {
      const index = payload.columns.indexOf(conversion.name) + 1;
      if (index > 0) formatted.add(index);
    }
    const artifact = columns.findIndex(name => ["Artifact", "Artefact"].includes(name));
    if (artifact > 0) formatted.add(artifact);
    const missing = [...formatted].filter(index => row[index] === undefined);
    // Only missing display-sensitive fields need another read. Preserve all
    // already mounted values verbatim, including null and formatted dates.
    for (let start = 0; start < missing.length; start += 300) {
      const params = new URLSearchParams({limit: "1", source_row: String(row[0]), recorded_path: grid.recordedPath,
        date_format: copyPrefs.dateFormat, date_pattern: copyPrefs.pattern});
      for (const index of missing.slice(start, start + 300)) params.append("column", String(index));
      const page = await api(`${grid.path}/rows?${params}`);
      if (!grid.current() || state.columns !== columns) return null;
      if (page.recorded_path !== grid.recordedPath || String(page.rows[0]?.[0]) !== String(row[0]))
        throw new Error("The source row changed. Reload the analysis.");
      (page.projection || []).forEach((index, position) => {
        if (index > 0) values[index - 1] = page.rows[0][position];
      });
    }
    values.forEach((value, index) => { if (row[index + 1] === undefined) row[index + 1] = value; });
  }
  row._complete = true;
  row.provenance = payload.provenance;
  return row;
}

let detailsRequest = 0;
function showSelectedCell(row, reading = false, error = "") {
  const strip = $("selected-cell");
  const selected = activeCell && row && activeCell.id === String(row[0]);
  strip.hidden = !selected;
  if (!selected) return;
  $("selected-cell-label").textContent = `Row ${row[0]} · ${state.columns[activeCell.column + 1]}`;
  const value = row[activeCell.column + 1];
  $("selected-cell-content").textContent = error || (reading ? "Reading the complete value…" :
    value === null ? "(null)" : value === "" ? "(empty)" : String(value ?? ""));
  $("selected-cell-content").scrollTop = 0;
}

async function showDetails(row) {
  const request = ++detailsRequest;
  const box = $("details");
  if (!row) {
    clearCellSelection();
    box.innerHTML = '<div class="ph">Details of the selected row</div>';
    return;
  }
  if (currentAnalysis()?.result_grid) {
    showSelectedCell(row);
    box.innerHTML = '<div class="detail-fields"><button type="button" class="btn">Open source row</button></div>';
    box.querySelector("button").onclick = () => resultGrid.openSource(row[0]);
    return;
  }
  const recmd = Object.keys(currentRecmdColumns()).length > 0;
  if ((state.payload?.projection || recmd) && !row._complete) {
    showSelectedCell(row, true);
    box.innerHTML = '<div class="ph">Reading all fields of the selected row…</div>';
    try { row = await completeRow(row, recmd); }
    catch (error) { if (request === detailsRequest) { box.textContent = error.message; showSelectedCell(row, false, error.message); } return; }
    if (request !== detailsRequest || !row) return;
  }
  showSelectedCell(row);
  const rowNotes = notesForRow(row[0]);
  const dates = reviewDateRows(state.columns.slice(1), row.slice(1));
  const source = reviewRowProvenance(row);
  const pairs = visibleColumns().map(({ name, index }) => {
    const value = row[index];
    if (index === 0) return "";
    if (value === null || value === undefined || value === "") return "";
    const note = rowNotes[String(index - 1)];
    return `<tr><td class="k">${escapeHtml(name)}</td>
      <td>${escapeHtml(String(value))}</td>
      <td class="k"><button class="btn" data-cellnote="${index - 1}" aria-label="${note ? "Edit" : "Add"} cell note for ${escapeHtml(name)}">${note ? "Edit cell note" : "Cell note"}</button>
      ${note ? `<span class="cellnote">${escapeHtml(note)}</span>` : ""}</td></tr>`;
  }).join("");
  const id = String(row[0]), grid = capturedGrid();
  const note = bookmarkNoteText(state.bookmarks.get(id));
  box.innerHTML = `<div class="detail-fields">${source}${dates}<table>${pairs}</table></div>
    <div class="note-editor">
      <label for="note-input">Bookmark note</label>
      <textarea id="note-input" rows="1" placeholder="${state.bookmarks.has(id) ? "Optional note for this bookmark…" : "Save a note to bookmark this row…"}"></textarea>
      <button class="btn" id="note-save">Save note</button>
      <button class="btn" id="note-clear" ${note ? "" : "disabled"}>Clear note</button>
    </div>`;
  $("note-input").value = note;
  box.querySelectorAll("[data-cellnote]").forEach((button) => {
    button.addEventListener("click", () => editCellNote(id, Number(button.dataset.cellnote)));
  });
  const saveNote = (value) => {
    if (!grid.current()) return;
    const text = value.trim();
    if (!text && !state.bookmarks.has(id)) return;
    saveBookmarkEdits(grid.path, [[id, text]],
      text ? "saved with a bookmark note" : "kept as a bookmark without a note",
      text ? undefined : "clear_note", grid.recordedPath);
  };
  $("note-save").addEventListener("click", () => saveNote($("note-input").value));
  $("note-clear").addEventListener("click", () => saveNote(""));
  $("note-input").addEventListener("keydown", (event) => {
    if (event.key !== "Enter" || event.shiftKey) return;
    event.preventDefault();
    saveNote($("note-input").value);
  });
}

/* ---------- tabs and panels ---------- */

let tabChosen = false;

function syncArtifacts() {
  const app = document.querySelector(".app");
  const scale = Number(getComputedStyle(app).zoom) || 1;
  const compact = document.documentElement.clientWidth / scale <= 560;
  app.classList.toggle("compact-workspace", compact);
  const browsingDisk = ["tab-disks", "tab-recovery"].some(id => $(id).getAttribute("aria-selected") === "true");
  const available = Boolean(state.openCase) && !browsingDisk;
  $("artifacts-toggle").hidden = browsingDisk;
  const treeShown = copyPrefs.treeVisible ?? !compact;
  const visible = available && treeShown;
  syncDockControls("tree", treeShown);
  $("artifacts").hidden = !visible;
  $("artifacts-toggle").disabled = !available;
  $("artifacts-toggle").setAttribute("aria-expanded", String(visible));
  document.querySelector(".work").classList.toggle("artifacts-hidden", !visible);
}

function workspaceTabs() {
  return [...$("doctabs").querySelectorAll(".tab[data-tab]:not([hidden])")];
}

function moveWorkspaceTab(event, tabs = workspaceTabs()) {
  const index = tabs.indexOf(event.target);
  if (index < 0 || event.altKey || event.ctrlKey || event.metaKey) return;
  let destination;
  if (event.key === "ArrowLeft") destination = (index - 1 + tabs.length) % tabs.length;
  else if (event.key === "ArrowRight") destination = (index + 1) % tabs.length;
  else if (event.key === "Home") destination = 0;
  else if (event.key === "End") destination = tabs.length - 1;
  else return;
  event.preventDefault();
  tabs.forEach((tab, i) => { tab.tabIndex = i === destination ? 0 : -1; });
  tabs[destination].focus({ preventScroll: true });
  tabs[destination].scrollIntoView({ block: "nearest", inline: "nearest" });
}

function showTab(name) {
  const tabs = workspaceTabs();
  const findings = $("tab-findings");
  const choices = [...$("findings-menu").querySelectorAll("[data-finding-view]")];
  const choice = choices.find(item => item.dataset.findingView === name);
  const selected = choice ? findings : tabs.find(tab => tab !== findings && tab.dataset.tab === name);
  if (!selected) return;
  if (name !== "search-results") searchResults.leaveGrid();
  if (name !== "timeline") timelineNative.leave();
  if ($("doctabs").querySelector(".tab.active")?.dataset.tab !== name) rememberReviewPlace();
  findings.dataset.tab = choice ? name : "findings";
  $("findings-label").textContent = choice ? choice.textContent : "Findings";
  if (choice) findings.setAttribute("aria-controls", choice.getAttribute("aria-controls"));
  const status = $("status");
  if (status.dataset.view && status.dataset.view !== name) {
    status.textContent = status.title = "";
    status.dataset.view = "";
    status.classList.remove("err");
  }
  const focused = document.activeElement;
  const split = copyPrefs.timeline !== "tab" && ["analyses", "timeline"].includes(name) && state.openCase
    && !(name === "timeline" && timelineNative.requested());
  const pane = $("search-results-view").parentElement;
  pane.classList.toggle("split-timeline", Boolean(split));
  pane.dataset.timelineSide = copyPrefs.timeline;
  $("analysis-bar").hidden = name !== "analyses" && !split;
  const previousPanel = focused?.closest('[role="tabpanel"]');
  tabChosen = true;
  for (const tab of tabs) {
    const active = tab === selected;
    tab.classList.toggle("active", active);
    tab.setAttribute("aria-selected", String(active));
    tab.tabIndex = active ? 0 : -1;
    if (tab !== findings) $(tab.getAttribute("aria-controls")).style.display = active ? "flex" : "none";
  }
  for (const item of choices) {
    $(item.getAttribute("aria-controls")).style.display = item === choice ? "flex" : "none";
    item.setAttribute("aria-current", item === choice ? "true" : "false");
  }
  if (split) {
    $("analysis-view").style.display = "flex";
    $("timeline-view").style.display = "flex";
  }
  memoryWorkspace.syncGrid();
  if (name === "search-results") searchResults.enterGrid();
  if (name === "timeline") timelineNative.enter();
  if (tabs.includes(focused) || previousPanel?.style.display === "none") {
    selected.focus({ preventScroll: true });
  }
  selected.scrollIntoView({ block: "nearest", inline: "nearest" });
  if (name === "hayabusa" && state.openCase) loadFindings(false);
  if (name === "graph" && state.openCase) buildGraph();
  if (name === "imports" && state.openCase) loadImports();
  if (name === "disks") loadDiskExplorer();
  if (name === "recovery") recoveryWorkspace.enter(state.openCase?.id);
  if (name === "memory") memoryWorkspace.enter(state.openCase?.id);
  if (name === "actions" && state.openCase) {
    loadActions();
    if (document.querySelector('[data-sub="tracking"]').classList.contains("active")) refreshTracking();
  }
  syncArtifacts();
  if ((name === "timeline" || (split && !timelineState.payload)) && state.openCase && !timelineState.loading) {
    loadTimeline(!timelineState.payload, false, Boolean(split));
  }
}

function pageColumnChoices(prefix, columns, label, render, initiallySelected = [], readSelected = () => []) {
  const search = $(prefix + "-search"), previous = $(prefix + "-prev"), next = $(prefix + "-next");
  const limit = 100;
  $(prefix + "-tools").hidden = columns.length <= limit;
  search.value = "";
  let offset = 0;
  function draw(selected = readSelected()) {
    const chosen = new Set(selected);
    const query = search.value.trim().toLocaleLowerCase();
    const matches = columns.filter(col => !chosen.has(col) && (!query || label(col).toLocaleLowerCase().includes(query)));
    offset = Math.min(offset, Math.max(0, Math.floor((matches.length - 1) / limit) * limit));
    previous.disabled = offset === 0;
    next.disabled = offset + limit >= matches.length;
    $(prefix + "-range").textContent = matches.length
      ? `${offset + 1}–${Math.min(offset + limit, matches.length)} / ${matches.length}` : "0 matches";
    render([...selected, ...matches.slice(offset, offset + limit)], chosen);
  }
  search.oninput = () => { offset = 0; draw(); };
  previous.onclick = () => { offset = Math.max(0, offset - limit); draw(); };
  next.onclick = () => { offset += limit; draw(); };
  draw(initiallySelected);
}

function openGroupPicker() {
  if (!state.columns.length) { say("Open an analysis first", true); return; }
  const list = $("group-levels");
  const columns = [TAG_GROUP_COLUMN, BOOKMARK_GROUP_COLUMN, ...state.columns.slice(1).map((_, column) => column)];
  function render(order, selected) {
    list.innerHTML = order.map((column) => `
    <div class="row" draggable="true" data-group-choice>
      <label><input type="checkbox" data-group-level="${column}" ${selected.has(column) ? "checked" : ""}>
        ${escapeHtml(groupColumnName(column))}</label>
      <button type="button" class="btn" data-group-up aria-label="Move ${escapeHtml(groupColumnName(column))} up">↑</button>
      <button type="button" class="btn" data-group-down aria-label="Move ${escapeHtml(groupColumnName(column))} down">↓</button>
    </div>`).join("");
  }
  const selected = () => [...list.querySelectorAll("[data-group-level]:checked")].map(input => Number(input.dataset.groupLevel));
  pageColumnChoices("group-fields", columns, groupColumnName, render, state.groups, selected);
  list.onclick = (event) => {
    const button = event.target.closest("[data-group-up], [data-group-down]");
    if (!button) return;
    const row = button.parentElement;
    if (button.hasAttribute("data-group-up")) row.previousElementSibling?.before(row);
    else row.nextElementSibling?.after(row);
    button.focus();
  };
  $("group-interval").value = state.interval;
  $("group-modal").classList.add("show");
}

function setColumnPosition(column, position) {
  const order = orderedColumns().filter(item => item.index > 0).map(item => item.index - 1);
  const from = order.indexOf(column);
  if (from < 0 || position < 0 || position >= order.length) return;
  order.splice(from, 1);
  order.splice(position, 0, column);
  state.colOrder = order;
  renderGrid();
  saveLayoutSoon();
}

function moveColumn(header, direction) {
  const at = orderedColumns().findIndex(item => item.index === header + 1) - 1;
  setColumnPosition(header, at + direction);
  openColumnManager();
}

function pinActiveColumn(side, pin = true) {
  if (!$("analysis-view").getClientRects().length || !state.columns.length) return;
  const pinned = side === "left" ? state.pinned : state.pinnedRight;
  const column = contextColumnIndex();
  if (column !== null && column >= 0 && column < state.columns.length - 1
      && (pin || pinned.has(column))) {
    setColumnPin(column, side, pin);
    return;
  }
  const select = $("pin-field");
  const columns = pin
    ? visibleColumns().filter(item => item.index > 0).map(item => item.index - 1)
    : [...pinned];
  if (!columns.length) {
    if (!pin) say(`No columns pinned on the ${side}`);
    return;
  }
  const label = col => state.columns[col + 1];
  pageColumnChoices("pin-fields", columns, label, page => {
    select.replaceChildren(...page.map(col => new Option(label(col), String(col))));
    $("pin-field-apply").disabled = page.length === 0;
  });
  $("pin-field-title").textContent = pin ? `Pin a column to the ${side}` : `Unpin a column from the ${side}`;
  $("pin-field-modal").classList.add("show");
  $("pin-field-apply").textContent = pin ? "Pin" : "Unpin";
  $("pin-field-apply").onclick = () => {
    closeModals();
    setColumnPin(Number(select.value), side, pin);
  };
  select.focus();
}

let columnManagerOffset = 0;
function openColumnManager() {
  if (!state.columns.length) { say("Open an analysis first", true); return; }
  if (!$("columns-modal").classList.contains("show")) {
    $("column-search").value = "";
    $("columns-hidden-only").checked = false;
    columnManagerOffset = 0;
  }
  $("family-save").hidden = !reviewFamilyKey();
  $("case-hide-empty").checked = Boolean(state.openCase?.hide_empty_columns);
  const list = $("columns-list");
  const query = $("column-search").value.trim().toLocaleLowerCase();
  const hiddenOnly = $("columns-hidden-only").checked;
  const hidden = allHiddenColumns();
  const booleanFields = booleanColumns();
  const matches = orderedColumns().filter(({ name, index }) =>
    (!hiddenOnly || hidden.has(index)) && (index === 0 ? "Row number" : name).toLocaleLowerCase().includes(query));
  columnManagerOffset = Math.min(columnManagerOffset, Math.max(0, Math.floor((matches.length - 1) / 100) * 100));
  const page = matches.slice(columnManagerOffset, columnManagerOffset + 100);
  const pager = matches.length > 100 ? `<div class="row"><button class="btn" data-column-page="-1" ${columnManagerOffset ? "" : "disabled"}>Previous</button>
    <span>${columnManagerOffset + 1}–${columnManagerOffset + page.length} / ${matches.length} columns</span>
    <button class="btn" data-column-page="1" ${columnManagerOffset + 100 < matches.length ? "" : "disabled"}>Next</button></div>` : "";
  list.innerHTML = pager + page.map(({ name, index }) => {
    const title = escapeHtml(index === 0 ? "Row number" : name);
    const column = index - 1;
    const caseHidden = state.caseHidden.has(index);
    return `<div class="column-setting" data-layout-column="${index}" draggable="${index > 0}">
      <span class="column-handle" aria-hidden="true">${index ? "⠿" : ""}</span>
      <label class="column-visibility"><input type="checkbox" data-col="${index}" aria-label="Show ${title}" ${hidden.has(index) ? "" : "checked"}>
        <span data-column-label>${title}</span>${caseHidden ? '<small class="note">Hidden in this case</small>' : ""}</label>
      ${index ? `<div class="column-controls">
        <button type="button" class="btn" data-move="${column}" data-dir="-1" aria-label="Move ${title} earlier">↑</button>
        <button type="button" class="btn" data-move="${column}" data-dir="1" aria-label="Move ${title} later">↓</button>
        <label>Width <input type="number" data-width="${index}" aria-label="Width of ${title}" min="30" max="1200" value="${state.widths[index] || ""}" placeholder="Auto"></label>
        <select data-column-pin="${column}" aria-label="Pin ${title}">
          <option value="">Unpinned</option><option value="left" ${pinSide(column) === "left" ? "selected" : ""}>Pin left</option>
          <option value="right" ${pinSide(column) === "right" ? "selected" : ""}>Pin right</option></select>
        <label><input type="checkbox" data-bool="${column}" ${booleanFields.has(column) ? "checked" : ""}> Boolean</label>
        <button type="button" class="btn" data-jump-column="${index}" ${caseHidden ? "disabled" : ""}>Go to</button></div>` : ""}
    </div>`;
  }).join("");
  const layoutRows = [...list.querySelectorAll("[draggable=true]")];
  const order = orderedColumns().slice(1).map(item => item.index - 1);
  let dragged = null;
  const clearDrop = () => list.querySelector("[data-drop-side]")?.removeAttribute("data-drop-side");
  for (const row of layoutRows) {
    const column = Number(row.dataset.layoutColumn) - 1;
    row.querySelector('[data-dir="-1"]').disabled = order[0] === column;
    row.querySelector('[data-dir="1"]').disabled = order.at(-1) === column;
    row.ondragstart = event => {
      dragged = column;
      event.dataTransfer.effectAllowed = "move";
      event.dataTransfer.setData("text/plain", state.columns[column + 1]);
      row.classList.add("dragging");
    };
    row.ondragover = event => {
      if (dragged === null || dragged === column) return;
      event.preventDefault();
      clearDrop();
      const bounds = row.getBoundingClientRect();
      row.dataset.dropSide = event.clientY < bounds.top + bounds.height / 2 ? "before" : "after";
    };
    row.ondrop = event => {
      if (dragged === null || dragged === column) return;
      event.preventDefault();
      const others = order.filter(item => item !== dragged);
      setColumnPosition(dragged, others.indexOf(column) + Number(row.dataset.dropSide === "after"));
      openColumnManager();
    };
    row.ondragend = () => { dragged = null; row.classList.remove("dragging"); clearDrop(); };
  }
  list.querySelectorAll("[data-column-page]").forEach((button) => button.addEventListener("click", () => {
    columnManagerOffset += Number(button.dataset.columnPage) * 100;
    openColumnManager();
    list.scrollTop = 0;
  }));
  list.querySelectorAll("[data-jump-column]").forEach((button) => button.addEventListener("click", async (event) => {
    event.preventDefault();
    const index = Number(button.dataset.jumpColumn);
    showGridColumn(index);
    closeModals();
    if (state.grouped) { state.groups = []; state.path = []; state.expandAll = false; await loadRows(true); }
    renderGrid();
    const { columns, edges } = gridColumnGeometry();
    const position = columns.findIndex(item => item.index === index);
    const wrap = $("gridbody"), logicalWidth = edges[columns.length];
    const scale = Math.min(1, (MAX_SCROLL_WIDTH - wrap.clientWidth) / Math.max(1, logicalWidth - wrap.clientWidth));
    if (position >= 0) wrap.scrollLeft = Math.max(0, (edges[position] - GRID_LEADING_WIDTH) * scale);
    renderGrid();
    saveLayoutSoon();
  }));
  list.querySelectorAll("button[data-move]").forEach((button) => {
    button.addEventListener("click", (event) => { event.preventDefault(); moveColumn(Number(button.dataset.move), Number(button.dataset.dir)); });
  });
  list.querySelectorAll("input[data-width]").forEach((input) => {
    input.addEventListener("change", () => {
      const index = Number(input.dataset.width);
      const width = Math.round(Number(input.value));
      if (width >= 30) state.widths[index] = Math.min(1200, width); else delete state.widths[index];
      renderGrid();
      saveLayoutSoon();
    });
  });
  list.querySelectorAll("input[data-col]").forEach((box) => {
    box.addEventListener("change", async () => {
      const index = Number(box.dataset.col);
      if (box.checked) {
        if (state.caseHidden.has(index)) {
          const source = gridSourceKey();
          box.disabled = true;
          const saved = await setCaseColumnVisibility(state.columns[index], false);
          if (source !== gridSourceKey()) return;
          if (!saved) { updateColumnList(); return; }
        }
        showGridColumn(index);
      }
      else { state.hidden.add(index); shownEmptyColumns().delete(index); }
      updateColumnList();
      renderGrid();
      saveLayoutSoon();
    });
  });
  list.querySelectorAll("input[data-bool]").forEach((box) => {
    box.addEventListener("change", () => {
      const column = Number(box.dataset.bool);
      const set = booleanColumns();
      if (box.checked) set.add(column); else set.delete(column);
      browserPreferences.setItem("fireblade.boolean", JSON.stringify([...set]));
      renderGrid();
    });
  });
  list.querySelectorAll("[data-column-pin]").forEach(select => {
    select.onchange = () => {
      const column = Number(select.dataset.columnPin);
      state.pinned.delete(column);
      state.pinnedRight.delete(column);
      if (select.value === "left") state.pinned.add(column);
      if (select.value === "right") state.pinnedRight.add(column);
      renderGrid();
      saveLayoutSoon();
    };
  });
  $("columns-no-match").hidden = matches.length > 0;
  $("column-visibility").textContent = `${hidden.size} hidden`;
  $("columns-modal").classList.add("show");
}

function updateColumnList() {
  columnManagerOffset = 0;
  openColumnManager();
}

function emptyColumnScope() {
  const scope = {
    search: state.search, expression: state.expression, bookmarks_only: state.bookmarksOnly,
    filters: state.filters.map(({ column, operator, value }) => [column, operator, value]),
    groups: state.groups, interval: state.interval, path: state.path,
  };
  if (state.groups.length && !state.path.length && state.groupBranches.size) {
    scope.outline = {
      expanded: state.expandAll,
      branches: [...state.groupBranches].sort().map(key => JSON.parse(key)),
    };
  }
  return scope;
}

function emptyColumnScopeKey(scope = emptyColumnScope()) {
  return JSON.stringify([activeAnalysisPath(), currentAnalysis()?.recorded_path, state.columns.length, scope,
    markedEmptyColumnScope(scope) ? annotationRevision : null]);
}

function markedEmptyColumnScope(scope = emptyColumnScope()) {
  const depth = scope.outline ? scope.groups.length : scope.path.length;
  return scope.bookmarks_only || scope.groups.slice(0, depth).some(column => column < 0);
}

function applyCachedEmptyColumns() {
  const scan = state.emptyScan;
  if (!state.hideEmpty || markedEmptyColumnScope() || scan?.key !== emptyColumnScopeKey()) return false;
  applyEmptyColumnVisibility(scan.columns);
  return true;
}

function applyEmptyColumnVisibility(columns) {
  const shown = shownEmptyColumns();
  state.hiddenEmpty = new Set(columns.filter(column => !state.hidden.has(column) && !state.caseHidden.has(column) && !shown.has(column)));
}

let backgroundEmptyScan = null;

function cancelEmptyColumnScan() {
  backgroundEmptyScan?.controller.abort();
  backgroundEmptyScan = null;
}

function refreshEmptyColumns() {
  if (!state.hideEmpty) { cancelEmptyColumnScan(); return; }
  const key = emptyColumnScopeKey();
  if (applyCachedEmptyColumns() || backgroundEmptyScan?.key === key) return;
  cancelEmptyColumnScan();
  const controller = new AbortController();
  const request = {key, controller};
  backgroundEmptyScan = request;
  scanEmptyColumns(controller.signal).then(updated => {
    if (updated && backgroundEmptyScan === request && !controller.signal.aborted && key === emptyColumnScopeKey()) {
      const branch = document.activeElement?.closest("#body .group-toggle")?.dataset.branch;
      renderGrid(false, false);
      if (branch) $("body").querySelector(`.group-toggle[data-branch="${CSS.escape(branch)}"]`)?.focus({preventScroll: true});
      if ($("columns-modal").classList.contains("show")) openColumnManager();
    }
  }).catch(error => {
    if (!controller.signal.aborted && key === emptyColumnScopeKey()) say(error.message, true);
  }).finally(() => {
    if (backgroundEmptyScan === request) backgroundEmptyScan = null;
  });
}

async function scanEmptyColumns(signal) {
  const path = activeAnalysisPath();
  const scope = emptyColumnScope();
  const key = emptyColumnScopeKey(scope);
  const detail = state.openCase;
  const current = () => !signal?.aborted && state.hideEmpty && state.openCase === detail && key === emptyColumnScopeKey();
  let scan = state.emptyScan;
  if (markedEmptyColumnScope(scope) || scan?.key !== key) {
    try {
      const { columns } = await apiAbortable(`${path}/empty-columns`, signal, scope);
      if (!current()) return false;
      scan = state.emptyScan = { key, columns };
    } catch (error) {
      if (current()) throw error;
      return false;
    }
  }
  if (!current()) return false;
  applyEmptyColumnVisibility(scan.columns);
  return true;
}

async function hideEmptyColumns(scope = "view", requested) {
  if (!state.openCase || !currentAnalysis()) return;
  const path = activeAnalysisPath();
  const id = state.openCase.id;
  const branch = branchVisibilityKey();
  const caseWide = scope === "case";
  const branchOnly = scope === "view" && branch !== null;
  const option = $("case-hide-empty");
  const buttons = [option, $("hide-empty-columns"), $("grid-inherit-hide-empty"),
    ...$("grid-menu").querySelectorAll("details button")];
  const previous = {
    hideEmpty: state.hideEmpty, gridHideEmpty: state.gridHideEmpty, branchEmptyModes: state.branchEmptyModes,
    gridEmptyOverride: state.gridEmptyOverride,
    hiddenEmpty: state.hiddenEmpty, shownEmpty: state.shownEmpty, emptyScan: state.emptyScan,
  };
  let savedForCase = false;
  buttons.forEach(button => { button.disabled = true; });
  try {
    if (caseWide) {
      const {empty_column_revision} = await apiPatch(`/api/cases/${id}`, { hide_empty_columns: requested });
      if (state.openCase?.id !== id) return;
      state.openCase.hide_empty_columns = requested;
      state.openCase.empty_column_revision = empty_column_revision;
      savedForCase = true;
      state.gridEmptyOverride = null;
      state.gridHideEmpty = false;
      state.shownEmpty = new Set();
      state.branchEmptyModes = [];
      if (activeAnalysisPath() !== path || branch !== branchVisibilityKey()) {
        await loadRows(false, true);
        return;
      }
    } else if (branchOnly) {
      state.branchEmptyModes = state.branchEmptyModes.filter(mode => mode.key !== branch);
      state.branchEmptyModes.push({ key: branch, depth: state.path.length, enabled: !state.hideEmpty, shown: new Set() });
    } else {
      state.gridEmptyOverride = scope === "inherit" ? null : requested ?? !gridHidesEmptyColumns();
      if (scope === "inherit") state.gridHideEmpty = false;
      state.branchEmptyModes = [];
    }
    const previouslyHidden = state.hiddenEmpty.size;
    const enabled = state.branchEmptyModes.at(-1)?.enabled ?? gridHidesEmptyColumns();
    state.hideEmpty = enabled;
    if (!branchOnly) state.shownEmpty = new Set();
    state.hiddenEmpty = new Set();
    state.emptyScan = null;
    cancelEmptyColumnScan();
    if (!branchOnly && !caseWide) saveLayoutSoon();
    if (enabled) {
      say("Checking this view for empty columns…");
      if (!await scanEmptyColumns()) return;
    }
    renderGrid();
    if ($("columns-modal").classList.contains("show")) openColumnManager();
    if (!branchOnly && !caseWide) saveLayoutSoon();
    say(enabled ? (state.hiddenEmpty.size ? `${state.hiddenEmpty.size} empty column(s) hidden` : "No visible empty columns")
      : `${previouslyHidden} empty column(s) shown`);
  } catch (error) {
    if (activeAnalysisPath() === path && branchVisibilityKey() === branch) {
      if (!savedForCase) {
        Object.assign(state, previous);
        if (!branchOnly) saveLayoutSoon();
      }
      renderGrid();
      if ($("columns-modal").classList.contains("show")) openColumnManager();
      say(savedForCase ? `Case preference saved. Column scan failed: ${error.message}` : error.message, true);
    }
  } finally {
    buttons.forEach(button => { button.disabled = false; });
    option.checked = Boolean(state.openCase?.hide_empty_columns);
  }
}

/* A pinned column freezes on its edge. The offsets accumulate the real widths, so
   two pinned columns sit side by side instead of on top of each other. */
function pinOffsets() {
  const left = new Map(), right = new Map();
  if (!state.pinned.size && !state.pinnedRight.size) return { left, right };
  const headers = [...$("head").querySelectorAll("tr:first-child th[data-column]")];
  const leading = $("head").querySelector("tr:first-child");
  let offset = leading.cells[0].offsetWidth + (copyPrefs.notePinned === false ? 0 : leading.cells[1].offsetWidth);
  for (const header of headers) {
    const column = Number(header.dataset.column) - 1;
    if (!state.pinned.has(column)) continue;
    left.set(column, offset);
    offset += header.offsetWidth;
  }
  offset = 0;
  for (const header of headers.reverse()) {
    const column = Number(header.dataset.column) - 1;
    if (!state.pinnedRight.has(column)) continue;
    right.set(column, offset);
    offset += header.offsetWidth;
  }
  return { left, right };
}

function applyPinning() {
  // The freshly mounted header and body are unpinned by default.
  if (!state.pinned.size && !state.pinnedRight.size) return;
  const grid = $("grid");
  const { left, right } = pinOffsets();
  const place = (node, column) => {
    const side = left.has(column) ? "left" : (right.has(column) ? "right" : null);
    node.style.left = side === "left" ? `${left.get(column)}px` : "";
    node.style.right = side === "right" ? `${right.get(column)}px` : "";
    node.classList.toggle("pinned-left", side === "left");
    node.classList.toggle("pinned-right", side === "right");
    return side;
  };
  grid.querySelectorAll("thead th[data-column]").forEach((th) => {
    place(th, Number(th.dataset.column) - 1);
  });
  grid.querySelectorAll(".colfilter th[data-filter-column]").forEach((th) => {
    place(th, Number(th.dataset.filterColumn) - 1);
  });
  grid.querySelectorAll("tbody td[data-cell]").forEach((td) => {
    place(td, Number(td.dataset.cell));
  });
}

function applyGrouping() {
  const checked = [...$("group-levels").querySelectorAll("[data-group-level]:checked")];
  state.groupBranches.clear();
  state.groups = checked.map((input) => Number(input.dataset.groupLevel));
  state.interval = $("group-interval").value;
  state.path = [];
  closeModals();
  renderGroupBar();
  loadRows(true);
}

/* ---------- one text box ---------- */

/* window.prompt blocks the whole page — the CDP capture stops answering and the
   browser's own box cannot be styled. This is the same question, asked in the
   window, and it resolves null when the analyst cancels. */
const askState = { resolve: null, profiles: false, identity: false };

function ask(options) {
  const settings = options || {};
  return new Promise((resolve) => {
    $("ask-title").textContent = settings.title || "Value";
    $("ask-label").textContent = settings.label || "Value";
    $("ask-input").type = settings.password ? "password" : "text";
    $("ask-input").autocomplete = settings.password ? "off" : "";
    $("ask-input").value = settings.value === undefined || settings.value === null
      ? "" : String(settings.value);
    $("ask-input").placeholder = settings.placeholder || "";
    const note = $("ask-note");
    note.textContent = settings.note || "";
    note.style.display = settings.note ? "" : "none";
    $("ask-skip").hidden = !settings.allowSkip;
    askState.identity = Boolean(settings.identity);
    $("ask-identity-row").hidden = !askState.identity;
    $("ask-identity").value = "";
    askState.profiles = Boolean(settings.profiles?.length);
    $("ask-profile-row").hidden = !askState.profiles;
    $("ask-profile").replaceChildren(...(settings.profiles || []).map(profile => new Option(profile.label, profile.id)));
    askState.resolve = resolve;
    $("ask-modal").classList.add("show");
    setTimeout(() => { $("ask-input").focus(); $("ask-input").select(); }, 30);
  });
}

function answerAsk(value) {
  const resolve = askState.resolve;
  let response = value;
  if (value !== null && value?.skip !== true && askState.identity) {
    const file = $("ask-identity").files?.[0];
    if (!file || !file.size || file.size > 1024 * 1024) {
      $("ask-note").textContent = "Choose the requested private identity file (at most 1 MiB).";
      $("ask-note").style.display = "";
      return;
    }
    response = { password: value, identity: file };
  } else if (value !== null && value?.skip !== true && askState.profiles) {
    response = { password: value, profile: $("ask-profile").value };
  }
  askState.resolve = null;
  $("ask-input").value = "";
  $("ask-identity").value = "";
  $("ask-modal").classList.remove("show");
  if (resolve) resolve(response);
  askState.profiles = askState.identity = false;
}

/* ---------- palette ---------- */

/* The desktop offers presets and a custom palette of six colours. The Host keeps
   the same six, in the browser: a preset swaps the variables, a custom palette
   overrides them, and the choice belongs to the analyst's browser. */
const PALETTE_KEYS = [["window", "--window"], ["text", "--text"], ["base", "--base"],
                      ["alternate", "--alt"], ["highlight", "--sel"],
                      ["selection_text", "--sel-text"]];
const paletteState = { theme: "light", customBase: "light", custom: {} };
let themePresets = {};

function currentPalette() {
  const computed = getComputedStyle(document.documentElement);
  const values = {};
  for (const [key, variable] of PALETTE_KEYS) {
    values[key] = computed.getPropertyValue(variable).trim() || "#ffffff";
  }
  return values;
}

function applyPalette() {
  const root = document.documentElement;
  const preset = themePresets[paletteState.theme];
  root.toggleAttribute("data-preset", Boolean(preset));
  const base = paletteState.theme === "custom" ? paletteState.customBase : preset?.mode || paletteState.theme;
  const colors = paletteState.theme === "custom" ? paletteState.custom : preset?.colors;
  root.dataset.theme = base === "dark" ? "dark" : "";
  for (const [key, variable] of PALETTE_KEYS) {
    if (colors?.[key]) {
      root.style.setProperty(variable, colors[key]);
    } else {
      root.style.removeProperty(variable);
    }
  }
  const select = $("palette-theme");
  if (select) select.value = paletteState.theme;
  const colours = $("palette-colours");
  if (colours) {
    colours.hidden = paletteState.theme !== "custom";
    for (const [key] of PALETTE_KEYS) {
      const input = colours.querySelector(`input[data-colour="${key}"]`);
      if (input && paletteState.custom[key]) input.value = paletteState.custom[key];
    }
  }
}

function savePalette() {
  try {
    browserPreferences.setItem("fireblade.palette", JSON.stringify(paletteState));
  } catch (_) { /* a full quota must not break the window */ }
}

function loadPalette() {
  try {
    const saved = JSON.parse(browserPreferences.getItem("fireblade.palette") || "{}");
    if (typeof saved.theme === "string") paletteState.theme = saved.theme;
    if (saved.customBase === "dark") paletteState.customBase = "dark";
    if (saved.custom && typeof saved.custom === "object") paletteState.custom = saved.custom;
  } catch (_) { /* a broken preference falls back to the light theme */ }
  applyPalette();
}

function choosePalette(theme) {
  if (theme === "custom" && !Object.keys(paletteState.custom).length) {
    // Start from what is on screen: the analyst edits colours, not guesses them.
    paletteState.customBase = document.documentElement.dataset.theme === "dark" ? "dark" : "light";
    paletteState.custom = currentPalette();
  }
  paletteState.theme = theme;
  applyPalette();
  savePalette();
}

/* ---------- display settings ---------- */

function applyRowHeight() {
  // The three heights are one preference now: the dialog writes them together.
  applyStoredRowHeight();
}

function booleanColumns() {
  try { return new Set(JSON.parse(browserPreferences.getItem("fireblade.boolean") || "[]")); }
  catch (_) { return new Set(); }
}

function renderBoolean(text) {
  if (/^(true|vrai|1)$/i.test(text)) return "✓";
  if (/^(false|faux|0)$/i.test(text)) return "✗";
  return escapeHtml(text);
}

function interfaceScale() {
  const value = browserPreferences.getItem("fireblade.scale");
  return [...$("scale").options].some(option => option.value === value) ? value : "1";
}

function applyScale() {
  const value = interfaceScale();
  document.documentElement.style.setProperty("--ui-scale", value);
  $("scale").value = value;
  syncArtifacts();
}

/* ---------- events ---------- */

function placePopup(popup, x, y) {
  popup.style.left = "0px";
  popup.style.top = "0px";
  const origin = popup.getBoundingClientRect();
  const scale = origin.width / popup.offsetWidth || 1;
  const width = document.documentElement.clientWidth;
  const height = document.documentElement.clientHeight;
  popup.style.setProperty("--popup-max-width", `${width / scale}px`);
  popup.style.maxHeight = `${height / scale}px`;
  const bounds = popup.getBoundingClientRect();
  popup.style.left = `${(Math.max(0, Math.min(x, width - bounds.width)) - bounds.left) / scale}px`;
  popup.style.top = `${(Math.max(0, Math.min(y, height - bounds.height)) - bounds.top) / scale}px`;
}

function closeMenus() {
  $("grid-menu").querySelectorAll("details[open]").forEach(section => { section.open = false; });
  document.querySelectorAll(".menu.show").forEach((menu) => menu.classList.remove("show"));
  document.querySelectorAll("[data-menu].open").forEach((cell) => {
    cell.classList.remove("open");
    cell.setAttribute("aria-expanded", "false");
  });
}

function updateBookmarkActions(menu) {
  const ids = selectedIds();
  const bookmarked = ids.filter(id => state.bookmarks.has(String(id)));
  const hasNotes = bookmarked.some(id => bookmarkNoteText(state.bookmarks.get(String(id))));
  for (const [action, enabled] of [
    ["track-row", ids.length > 0],
    ["mark-selection", bookmarked.length < ids.length],
    ["unmark-selection", bookmarked.length > 0],
    ["note-selection", ids.length > 0],
    ["note-replace", hasNotes],
    ["track-bookmarks", state.bookmarkCount > 0],
  ]) {
    const item = menu.querySelector(`[data-act="${action}"]`);
    if (item) item.hidden = !enabled;
  }
}

function openMenu(name) {
  const cell = document.querySelector(`[data-menu="${name}"]`);
  const menu = document.querySelector(`.menu[data-for="${name}"]`);
  if (!cell || !menu || cell.disabled) return;
  closeMenus();
  if (name === "edit") updateBookmarkActions(menu);
  if (name === "timeline-record") updateTimelineEvidenceMenu(menu);
  menu.classList.add("show");
  cell.classList.add("open");
  cell.setAttribute("aria-expanded", "true");
  const anchor = cell.getBoundingClientRect();
  const top = name === "timeline-record" ? anchor.top - menu.getBoundingClientRect().height : anchor.bottom;
  placePopup(menu, anchor.left, top);
  return menu;
}

function menuItems(menu, { includeCollapsed = false } = {}) {
  return [...menu.querySelectorAll(".item:not(.disabled, :disabled, [hidden])")]
    .filter(item => includeCollapsed || item.matches("summary") || !item.closest("details:not([open])"));
}

function moveMenuFocus(event) {
  if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) return;
  const items = menuItems(event.currentTarget);
  if (!items.length) return;
  const index = items.indexOf(document.activeElement);
  const next = event.key === "Home" ? 0
    : event.key === "End" ? items.length - 1
    : (index + (event.key === "ArrowDown" ? 1 : -1) + items.length) % items.length;
  event.preventDefault();
  items[next].focus();
}

function wireDialogAccessibility() {
  const dialogs = new Map();
  const open = [];
  const visibility = new MutationObserver((records) => {
    const previous = open.at(-1);
    const active = document.activeElement;
    for (const { target } of records) {
      const entry = dialogs.get(target);
      const index = open.indexOf(entry);
      if (target.classList.contains("show")) {
        if (index !== -1) continue;
        entry.opener = previous?.dialog.contains(active) || active === document.body
          ? previous?.opener : active;
        open.push(entry);
      } else if (index !== -1) {
        open.splice(index, 1);
      }
    }
    const current = open.at(-1);
    if (current === previous) return;
    if (current && !current.dialog.contains(document.activeElement)) {
      const first = current.dialog.querySelector("[data-initial-focus]:not(:disabled)") || current.dialog;
      first.focus({ preventScroll: true });
    } else if (!current && (document.activeElement === document.body ||
        previous?.dialog.contains(document.activeElement))) {
      const opener = previous?.opener;
      if (opener?.isConnected && opener.getClientRects().length) {
        opener.focus({ preventScroll: true });
      }
    }
  });

  document.addEventListener("keydown", (event) => {
    const dialog = open.at(-1)?.dialog;
    if (event.key !== "Tab" || !dialog) return;
    const controls = [...dialog.querySelectorAll("button, input, select, textarea, a[href], [tabindex]")]
      .filter(el => el.tabIndex >= 0 && !el.matches(":disabled") && el.getClientRects().length);
    const first = controls[0] || dialog;
    const last = controls.at(-1) || dialog;
    const active = document.activeElement;
    if (!dialog.contains(active) || (event.shiftKey ? (active === first || active === dialog) : active === last)) {
      event.preventDefault();
      (event.shiftKey ? last : first).focus();
    }
  });

  document.querySelectorAll(".modal > .dialog").forEach((dialog) => {
    const modal = dialog.parentElement;
    const title = dialog.querySelector(
      ":scope > h3, :scope > .draft-studio-heading h3, :scope > .draft-dialog-heading h3"
    );
    if (!title) return;
    if (!title.id) title.id = `${modal.id}-title`;
    dialog.setAttribute("role", "dialog");
    dialog.setAttribute("aria-labelledby", title.id);
    dialog.setAttribute("aria-modal", "true");
    dialog.tabIndex = -1;
    dialogs.set(modal, { dialog, opener: null });
    visibility.observe(modal, { attributes: true, attributeFilter: ["class"] });
  });
}

function wire() {
  for (const id of ["feedback-kind", "feedback-message", "feedback-contact"]) {
    $(id).addEventListener("input", feedbackDraftChanged);
    $(id).addEventListener("change", feedbackDraftChanged);
  }
  wireExportTemplates();
  wireReportDrafts();
  alertEvidence.wire();
  checklistEvidence.wire();
  wireDialogAccessibility();
  keyboardShortcuts.wire();
  const gridMenu = $("grid-menu");
  gridMenu.querySelectorAll("details").forEach(section => {
    const summary = section.querySelector("summary");
    section.addEventListener("toggle", () => {
      if (!section.open || !gridMenu.classList.contains("show")) return;
      const anchor = $("grid-tools").getBoundingClientRect();
      placePopup(gridMenu, anchor.left, anchor.bottom);
    });
    section.addEventListener("keydown", event => {
      if (event.key === "ArrowRight" && event.target === summary) {
        section.open = true;
        section.querySelector("button.item:not(:disabled)")?.focus();
      } else if (section.open && ["ArrowLeft", "Escape"].includes(event.key)) {
        section.open = false;
        summary.focus();
      } else return;
      event.preventDefault();
      event.stopPropagation();
    });
  });
  window.addEventListener("resize", syncArtifacts);
  document.querySelectorAll("[data-menu]").forEach((node) => {
    if (!node.matches("button")) {
      node.tabIndex = 0;
      node.setAttribute("role", "button");
    }
    node.setAttribute("aria-expanded", "false");
    node.addEventListener("click", () => {
      if (node.classList.contains("open")) closeMenus();
      else openMenu(node.dataset.menu);
    });
    node.addEventListener("keydown", (event) => {
      if (!["Enter", " ", "ArrowDown", "ArrowUp"].includes(event.key)) return;
      event.preventDefault();
      const menu = openMenu(node.dataset.menu);
      if (!menu) return;
      if (node.dataset.menu === "help" && event.key !== "ArrowUp") {
        menu.querySelector('input[type="search"]').focus();
        return;
      }
      const items = menuItems(menu);
      const selected = items.find(item => item.getAttribute("aria-current") === "true");
      (selected || items.at(event.key === "ArrowUp" ? -1 : 0))?.focus();
    });
  });
  document.querySelectorAll(".menu[data-for]").forEach(menu => {
    menu.addEventListener("keydown", moveMenuFocus);
    menu.addEventListener("focusout", (event) => {
      if (!event.relatedTarget || event.relatedTarget.dataset.menu === menu.dataset.for) return;
      if (!menu.contains(event.relatedTarget) && menu.classList.contains("show")) closeMenus();
    });
  });
  // A press inside an open menu must reach its item: closing the menu on mousedown hides
  // the item before the click can land on it, and no menu command would ever run.
  document.addEventListener("mousedown", (event) => {
    if (event.target.closest && event.target.closest(".menu, [data-menu]")) return;
    closeMenus();
  });

  document.querySelectorAll("[data-act]").forEach((node) => {
    if (node.matches(".menu .item")) {
      node.tabIndex = 0;
      if (!node.matches("button")) {
        node.setAttribute("role", "button");
        node.addEventListener("keydown", (event) => {
          if (!["Enter", " "].includes(event.key) || node.classList.contains("disabled")) return;
          event.preventDefault();
          node.click();
        });
      }
    }
    node.addEventListener("click", () => {
      // The menu closes first, then the command runs: a command that opens a dialog or
      // reads the page must not find the menu still on screen.
      if (node.closest(".menu")) {
        if (document.activeElement === node) document.querySelector("[data-menu].open")?.focus();
        closeMenus();
      }
      act(node.dataset.act, node);
    });
  });

  document.querySelectorAll(".subtab[data-scope]").forEach((tab) => {
    tab.addEventListener("click", () => showRulesScope(tab.dataset.scope));
  });
  enableImportColumnResizing();
  $("disk-start").addEventListener("click", startDiskAnalysis);
  $("disk-source").addEventListener("input", diskSourceEdited);
  $("disk-source").addEventListener("change", () => refreshDiskSpace());
  $("disk-source").addEventListener("keydown", (event) => {
    if (event.key === "Enter") refreshDiskSpace();
  });
  $("disk-kind").addEventListener("change", () => { updateDiskKeyField(); refreshDiskSpace(); });
  $("import-destination").addEventListener("change", () => {
    const select = $("import-destination");
    select.title = select.selectedOptions[0]?.title || "";
    renderPreview();
    refreshImportSpace("import", previewState.spaceFields || { kind: previewState.folder ? "folder" : "file" });
  });
  $("import-destination-refresh").addEventListener("click", () => {
    if (state.openCase) loadImportDestinations(state.openCase.id);
  });
  $("import-progress-stop").addEventListener("click", stopImportJob);
  $("import-preview-panel").addEventListener("toggle", () => paintProgressPreview(displayedOperation));
  $("background-jobs").addEventListener("click", () => {
    closeModals();
    renderActiveOperations();
    $("jobs-modal").classList.add("show");
  });
  $("retry-open").addEventListener("click", openRetry);
  $("imports-encoding").onclick = () => {
    const choice = selectedCollectedFile();
    openEncodingChooser(choice ? [{ path: choice.file.path, label: choice.file.name,
      collection: choice.collection.name }] : []);
  };
  $("encoding-file").onchange = () => {
    const item = encodingCandidates[Number($("encoding-file").value)];
    if (item) $("encoding-reader").value = encodingReader(item.path);
  };
  $("encoding-apply").onclick = applyFileEncoding;
  $("coverage-open").addEventListener("click", openCoverage);
  $("coverage-run").addEventListener("click", runCoverage);
  $("coverage-level").addEventListener("change", renderCoverage);
  $("coverage-search").addEventListener("input", renderCoverage);
  $("coverage-export-json").addEventListener("click", () => exportCoverage());
  $("coverage-export-csv").addEventListener("click", () => exportCoverage(true));
  $("rule-global-enabled").addEventListener("change", async (event) => {
    try {
      await apiPost("/api/global-rules/enabled", { enabled: event.target.checked });
      await loadGlobalRules();
      await refreshPaint();
      say(event.target.checked ? "Shared rules applied to this analysis"
                               : "Shared rules left out of this analysis");
    } catch (error) {
      say(error.message, true);
    }
  });
  $("rule-global-export").addEventListener("click", () => {
    window.location.href = url("/api/global-rules/file");
  });
  $("rule-global-import").addEventListener("click", () => $("rule-global-file").click());
  $("rule-global-file").addEventListener("change", async (event) => {
    const file = event.target.files && event.target.files[0];
    if (!file) return;
    const body = new FormData();
    body.append("file", file);
    try {
      const response = await fetch(url("/api/global-rules/import"), { method: "POST", body });
      if (!response.ok) throw new Error((await response.json()).detail || response.statusText);
      const payload = await response.json();
      await loadGlobalRules();
      await refreshPaint();
      renderRulesList();
      say(`${payload.imported} shared rule(s) imported`);
    } catch (error) {
      say(error.message, true);
    } finally {
      event.target.value = "";
    }
  });

  const tabList = $("doctabs");
  tabList.addEventListener("click", (event) => {
    const tab = event.target.closest(".tab[data-tab]");
    if (tab && !tab.hasAttribute("data-menu")) showTab(tab.dataset.tab);
  });
  tabList.addEventListener("keydown", moveWorkspaceTab);
  tabList.addEventListener("focusout", (event) => {
    if (tabList.contains(event.relatedTarget)) return;
    workspaceTabs().forEach(tab => {
      tab.tabIndex = tab.getAttribute("aria-selected") === "true" ? 0 : -1;
    });
  });

  $("cases-body").addEventListener("click", (event) => {
    const row = event.target.closest("tr[data-case]");
    if (!row) return;
    state.selectedCase = row.dataset.case;
    renderCaseSelection();
  });
  $("cases-body").addEventListener("keydown", (event) => {
    const row = event.target.closest("tr[data-case]");
    if (!row) return;
    if (event.key === "Enter") {
      event.preventDefault();
      openCase(row.dataset.case);
      return;
    }
    const move = { ArrowDown: row.nextElementSibling, ArrowUp: row.previousElementSibling,
                   Home: row.parentElement.firstElementChild, End: row.parentElement.lastElementChild };
    if (!(event.key in move)) return;
    event.preventDefault();
    const next = move[event.key] || row;
    state.selectedCase = next.dataset.case;
    renderCaseSelection();
    next.focus();
  });
  $("cases-body").addEventListener("dblclick", (event) => {
    const row = event.target.closest("tr[data-case]");
    if (row) openCase(row.dataset.case);
  });
  $("case-name").addEventListener("input", clearCaseNameError);
  $("case-search").addEventListener("input", renderCases);
  $("case-archived").addEventListener("change", renderCases);
  $("package-input").addEventListener("change", uploadPortableCase);

  $("tree").addEventListener("click", (event) => {
    const treeRevision = ++treeNavigationRevision;
    const closed = event.target.closest("[data-reopen]");
    if (closed) { reopenAnalysis(Number(closed.dataset.reopen)); return; }
    const matchedFile = event.target.closest("[data-tree-match]");
    if (matchedFile) {
      selectTreeSource(Number(matchedFile.dataset.treeMatchIndex), matchedFile.dataset.treeMatch, treeRevision);
      return;
    }
    const action = event.target.closest("[data-family-layout]");
    if (action) { changeFamilyLayout(Number(action.dataset.familyLayout)); return; }
    const group = event.target.closest("[data-group-key]");
    if (group) {
      const key = group.dataset.groupKey;
      if (treeState.collapsed.has(key)) treeState.collapsed.delete(key); else treeState.collapsed.add(key);
      renderTree();
      return;
    }
    const node = event.target.closest("[data-analysis], [data-split-analysis]");
    if (!node) return;
    showTab("analyses");
    selectReviewAnalysis(Number(node.dataset.analysis ?? node.dataset.splitAnalysis));
  });
  $("tree-search").addEventListener("input", scheduleTreeSearch);
  $("tree-mode").value = treeState.mode;
  $("tree-mode").addEventListener("change", (event) => {
    treeState.mode = event.target.value;
    try { browserPreferences.setItem("fireblade.treeMode", treeState.mode); } catch (_) { /* kept for this page */ }
    renderTree();
  });
  $("retry-tick-all").addEventListener("click", () => $("retry-list").querySelectorAll("input[data-retry-tick]").forEach((box) => { box.checked = true; }));
  $("retry-tick-none").addEventListener("click", () => $("retry-list").querySelectorAll("input[data-retry-tick]").forEach((box) => { box.checked = false; }));
  $("retry-bulk-run").addEventListener("click", runRetryTicked);
  $("tree-expand").addEventListener("click", () => treeExpandAll(true));
  $("tree-collapse").addEventListener("click", () => treeExpandAll(false));

  $("search").addEventListener("keydown", (event) => {
    if (event.key === "Enter") { event.preventDefault(); submitReviewSearch(); }
  });
  $("bookmarks-only").addEventListener("click", () => openBookmarkWorkspace());

  // The toolbar button and the menu command are the same command: one function clears them.
  $("clear").addEventListener("click", clearEveryFilter);

  for (const event of ["pointerover", "focusin"]) $("head").addEventListener(event, scheduleColumnTip);
  for (const event of ["pointerout", "focusout"]) $("head").addEventListener(event, e => {
    if (columnTipHeader && !columnTipHeader.contains(e.relatedTarget)) dismissColumnTip();
  });
  $("gridbody").addEventListener("scroll", dismissColumnTip, { passive: true });
  $("gridbody").addEventListener("wheel", event => {
    const box = event.currentTarget;
    if (event.ctrlKey || !event.cancelable || box.scrollWidth <= box.clientWidth) return;
    const mode = event.deltaMode;
    const horizontal = event.deltaX || (event.shiftKey ? event.deltaY : 0);
    if (!horizontal || (!event.shiftKey && Math.abs(horizontal) < Math.abs(event.deltaY))) return;
    const unit = mode === 1 ? rowHeightPrefs().rows : mode === 2 ? box.clientWidth : 1;
    event.preventDefault();
    box.scrollLeft += horizontal * unit;
  }, { passive: false });
  $("head").addEventListener("contextmenu", dismissColumnTip);
  $("head").addEventListener("focusin", event => {
    const header = event.target.closest("th[data-column]");
    if (header) contextCell = Number(header.dataset.column) - 1;
  });
  $("case-hide-empty").onchange = event => hideEmptyColumns("case", event.target.checked);
  let resizing = null;
  $("head").addEventListener("mousedown", (event) => {
    const grip = event.target.closest("[data-grip]");
    if (!grip || event.button !== 0) return;
    event.preventDefault();
    const index = Number(grip.dataset.grip);
    const th = grip.closest("th");
    // The <col> of a header sits at the header's own position (the mark column comes first, and
    // a hidden column leaves a gap in the numbering): not at the column's absolute index.
    const position = [...th.parentNode.children].indexOf(th);
    resizing = { index, position, startX: event.clientX, startWidth: th.getBoundingClientRect().width,
      tableWidth: $("grid").getBoundingClientRect().width, moved: false };
    document.body.style.cursor = "col-resize";
  });
  document.addEventListener("mousemove", (event) => {
    if (!resizing) return;
    const delta = event.clientX - resizing.startX;
    if (!delta && !resizing.moved) return;
    resizing.moved = true;
    const width = Math.max(24, Math.round(resizing.startWidth + delta));
    $("grid").style.width = `${resizing.tableWidth + width - resizing.startWidth}px`;
    state.widths[resizing.index] = width;
    const cols = $("cols").children;
    if (cols[resizing.position]) cols[resizing.position].style.width = width + "px";
  });
  document.addEventListener("mouseup", () => {
    if (!resizing) return;
    const changed = resizing.moved;
    resizing = null;
    document.body.style.cursor = "";
    if (!changed) return;
    renderGrid();
    saveLayoutSoon();
  });

  $("head").addEventListener("click", (event) => {
    const th = event.target.closest("th[data-column]");
    if (!th || event.target.closest("[data-grip], [data-column-values]")) return;
    const index = Number(th.dataset.column);
    if (index === 0) return;
    const column = index - 1;
    if (event.shiftKey) {
      const existing = state.multiSort.find((item) => item.column === column);
      if (existing) existing.descending = !existing.descending;
      else state.multiSort.push({ column, descending: false, kind: state.sortType });
      state.sort = null;
    } else {
      state.multiSort = [];
      if (state.sort === column) state.descending = !state.descending;
      else { state.sort = column; state.descending = false; }
    }
    loadRows(true);
  });

  // Drag a header onto the grouping bar; double-click the grip to fit the column.
  $("head").addEventListener("click", event => {
    const move = event.target.closest("[data-group-field-page]");
    if (move) {
      groupHeaderPage += Number(move.dataset.groupFieldPage);
      renderGroupedGrid();
    }
  });
  let columnDrag = null;
  const hideDrop = $("grid-hide-drop");
  const clearColumnDrop = () => $("head").querySelector("[data-drop-side]")?.removeAttribute("data-drop-side");
  const finishColumnDrag = () => {
    if (!columnDrag) return;
    columnDrag = null;
    clearColumnDrop();
    hideDrop.hidden = true;
    hideDrop.classList.remove("dropready");
    $("grid-hide-name").textContent = "";
  };
  const currentColumnDrag = () => columnDrag && columnDrag.source === gridSourceKey();
  document.addEventListener("dragstart", finishColumnDrag, true);
  $("head").addEventListener("dragstart", (event) => {
    const header = event.target.closest("th[data-column], th[data-bookmark-group], [data-group-field]");
    if (!header) return;
    if (header.hasAttribute("data-bookmark-group")) {
      event.dataTransfer.setData(GROUP_MIME, String(markGroupColumn()));
      event.dataTransfer.effectAllowed = "copy";
      return;
    }
    const column = header.dataset.groupField === undefined
      ? Number(header.dataset.column) - 1 : Number(header.dataset.groupField);
    if (column < 0) return; // The row number is a utility column.
    event.dataTransfer.setData(GROUP_MIME, String(column));
    event.dataTransfer.effectAllowed = "copyMove";
    columnDrag = { column, source: gridSourceKey() };
    $("grid-hide-name").textContent = state.columns[column + 1];
    hideDrop.hidden = false;
  });

  hideDrop.addEventListener("dragover", event => {
    if (!currentColumnDrag() || !event.dataTransfer.types.includes(GROUP_MIME)) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = "move";
    hideDrop.classList.add("dropready");
  });
  hideDrop.addEventListener("dragleave", event => {
    if (!hideDrop.contains(event.relatedTarget)) hideDrop.classList.remove("dropready");
  });
  hideDrop.addEventListener("drop", event => {
    if (!currentColumnDrag() || event.dataTransfer.getData(GROUP_MIME) !== String(columnDrag.column)) return;
    event.preventDefault();
    const column = columnDrag.column;
    finishColumnDrag();
    hideGridColumn(column);
  });

  const columnTarget = event => {
    const header = event.target.closest("th[data-column]");
    const target = Number(header?.dataset.column) - 1;
    if (!header || target < 0 || !currentColumnDrag() ||
        columnDrag.column === target || pinSide(target) !== pinSide(columnDrag.column)) return null;
    const rect = header.getBoundingClientRect();
    return { header, target, after: event.clientX > rect.left + rect.width / 2 };
  };
  $("head").addEventListener("dragover", event => {
    const drop = columnTarget(event);
    clearColumnDrop();
    if (!drop) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = "move";
    drop.header.dataset.dropSide = drop.after ? "after" : "before";
  });
  $("head").addEventListener("dragleave", event => {
    if (!$("head").contains(event.relatedTarget)) clearColumnDrop();
  });
  $("head").addEventListener("drop", event => {
    const drop = columnTarget(event);
    clearColumnDrop();
    if (!drop) return;
    event.preventDefault();
    event.stopPropagation();
    const draggedColumn = columnDrag.column;
    const order = orderedColumns().filter(item => item.index > 0).map(item => item.index - 1)
      .filter(column => column !== draggedColumn);
    finishColumnDrag();
    setColumnPosition(draggedColumn, order.indexOf(drop.target) + Number(drop.after));
  });
  document.addEventListener("dragend", finishColumnDrag);
  document.addEventListener("drop", finishColumnDrag);

  $("head").addEventListener("dblclick", (event) => {
    const grip = event.target.closest("[data-grip]");
    if (!grip) return;
    event.preventDefault();
    fitColumnToContent(Number(grip.dataset.grip));
  });

  const groupbar = $("groupbar");
  if (groupbar) {
    const clearDrop = () => {
      groupbar.classList.remove("dropready");
      groupbar.querySelector(".drop-target")?.classList.remove("drop-target");
    };
    const dropTarget = (event) => event.target.closest(".gsep") || groupbar.querySelector(".gsep:last-child");
    groupbar.addEventListener("dragover", (event) => {
      if (![...(event.dataTransfer?.types || [])].includes(GROUP_MIME)) return;
      event.preventDefault();
      event.stopPropagation();
      clearDrop();
      groupbar.classList.add("dropready");
      dropTarget(event)?.classList.add("drop-target");
    });
    groupbar.addEventListener("dragleave", (event) => {
      if (!groupbar.contains(event.relatedTarget)) clearDrop();
    });
    $("head").addEventListener("dragend", clearDrop);
    groupbar.addEventListener("drop", (event) => {
      const value = event.dataTransfer.getData(GROUP_MIME);
      if (value === "") return;
      event.preventDefault();
      event.stopPropagation();
      const sep = dropTarget(event);
      clearDrop();
      finishColumnDrag();
      const position = sep ? Number(sep.dataset.position) : state.groups.length;
      addGroupColumn(Number(value), position);
    });
  }
  const groupLevels = $("group-levels");
  const clearLevelTarget = () => groupLevels.querySelector(".drop-before, .drop-after")
    ?.classList.remove("drop-before", "drop-after");
  const beforeLevel = (row, y) => {
    const bounds = row.getBoundingClientRect();
    return y < bounds.top + bounds.height / 2;
  };
  groupLevels.addEventListener("dragstart", (event) => {
    const row = event.target.closest("[data-group-choice]");
    if (!row) return;
    row.classList.add("dragging");
    event.dataTransfer.setData(GROUP_LEVEL_MIME, "reorder");
    event.dataTransfer.effectAllowed = "move";
  });
  groupLevels.addEventListener("dragover", (event) => {
    if (!event.dataTransfer.types.includes(GROUP_LEVEL_MIME)) return;
    clearLevelTarget();
    const row = event.target.closest("[data-group-choice]:not(.dragging)");
    if (!row) return;
    event.preventDefault();
    row.classList.add(beforeLevel(row, event.clientY) ? "drop-before" : "drop-after");
  });
  groupLevels.addEventListener("dragleave", (event) => {
    if (!groupLevels.contains(event.relatedTarget)) clearLevelTarget();
  });
  groupLevels.addEventListener("drop", (event) => {
    const source = groupLevels.querySelector(".dragging");
    const target = event.target.closest("[data-group-choice]:not(.dragging)");
    if (!source || !target) return;
    event.preventDefault();
    if (beforeLevel(target, event.clientY)) target.before(source);
    else target.after(source);
    clearLevelTarget();
  });
  groupLevels.addEventListener("dragend", () => {
    groupLevels.querySelector(".dragging")?.classList.remove("dragging");
    clearLevelTarget();
  });
  const clearButton = $("group-clear");
  if (clearButton) clearButton.addEventListener("click", clearGrouping);

  $("head").addEventListener("keydown", (event) => {
    const input = event.target.closest("input[data-filter]");
    if (!input) return;
    if (event.key !== "Enter") return;
    event.preventDefault();
    clearTimeout(filterTimer);
    filterHistory.column(Number(input.dataset.filter));
  });

  $("head").addEventListener("click", (event) => {
    const button = event.target.closest("button[data-fop]");
    if (!button) return;
    event.stopPropagation();
    openFilterOperators(button);
  });
  $("head").addEventListener("input", (event) => {
    const input = event.target.closest("input[data-filter]");
    if (!input) return;
    // A sort or page response can replace the header while the analyst types.
    // Cancel that rendering before waiting to submit the new filter.
    rowsRequest?.abort();
    const column = Number(input.dataset.filter);
    const parsed = columnFilterValue(column, input.value);
    state.filters = state.filters.filter((item) => item.column !== column);
    if (input.value.trim() || parsed.operator === "empty" || parsed.operator === "not_empty") {
      state.filters.push({ column, ...parsed });
    }
    clearTimeout(filterTimer);
    filterTimer = setTimeout(() => filterHistory.column(column), 320);
  });

  $("grid").addEventListener("contextmenu", (event) => {
    const tr = event.target.closest("tr[data-row]");
    const header = event.target.closest("th[data-column]");
    if (!tr && !(header && Number(header.dataset.column) > 0)) return;
    if (event.target.closest('input, textarea')) return;
    event.preventDefault();
    const cell = event.target.closest("td[data-cell]");
    contextCell = header ? Number(header.dataset.column) - 1 : cell?.dataset.cell ?? null;
    contextRow = tr;
    if (tr && !rowSelected(tr.dataset.row) && !cellSelected(tr.dataset.row, contextCell)) selectRow(tr, {});
    if (copyPrefs.rightCopy && !event.shiftKey && cell) {
      copyCellValue();
      return;
    }
    const menu = $("row-menu");
    const hasValue = Boolean(cell && Number(contextCell) >= 0);
    menu.querySelector('[data-context="cell"]').hidden = !hasValue;
    menu.querySelector('[data-act="copy-cells"]').hidden = !hasValue || !cellSelection.size;
    menu.querySelector('[data-context="related"]').hidden = !hasValue;
    menu.querySelector('[data-context="column"]').hidden = !header && !hasValue;
    menu.querySelector('[data-context="row"]').hidden = !tr;
    const field = (header || hasValue) ? state.columns[Number(contextCell) + 1] : "";
    $("grid-menu-target").textContent = [tr && `Row ${tr.dataset.row}`, field].filter(Boolean).join(" · ");
    menu.dataset.columnOnly = String(Boolean(header));
    const column = Number(contextCell);
    if (hasValue) menu.querySelector('[data-act="wrap-cell"]').textContent =
      gridContextWrapEnabled("cell", column, tr.dataset.row) ? "Unwrap this cell" : "Wrap this cell";
    if (header || hasValue) menu.querySelector('[data-act="wrap-column"]').textContent =
      gridContextWrapEnabled("column", column) ? "Unwrap this column" : "Wrap this column";
    menu.querySelector('[data-act="pin-column"]').textContent = state.pinned.has(column) ? "Unpin left" : "Pin left";
    menu.querySelector('[data-act="pin-column-right"]').textContent = state.pinnedRight.has(column) ? "Unpin right" : "Pin right";
    // The two EVTX actions only mean something in an alert analysis.
    menu.querySelector('[data-act="hunt-ip"]').hidden = !cell || !looksLikeIP(cell.textContent);
    const alerts = isAlertAnalysis(tr?.dataset.row);
    for (const action of ["alert-context", "alert-source"]) {
      const item = menu.querySelector(`[data-act="${action}"]`);
      if (item) item.hidden = !alerts;
    }
    updateBookmarkActions(menu);
    menu.hidden = false;
    placePopup(menu, event.clientX, event.clientY);
    menu.querySelector("section:not([hidden]) button:not([hidden])")?.focus({ preventScroll: true });
  });
  $("body").addEventListener("dblclick", event => {
    const cell = event.target.closest("tr[data-row] td[data-cell]");
    if (!cell) return;
    contextCell = cell.dataset.cell;
    contextRow = cell.closest("tr");
    showCellJson();
  });
  document.addEventListener("click", () => { $("row-menu").hidden = true; $("filter-operators").hidden = true; });

  $("body").addEventListener("click", async (event) => {
    const group = event.target.closest("tr[data-outline-path], tr[data-group]");
    if (group) {
      const toggle = group.querySelector(".group-toggle");
      const key = toggle.dataset.branch;
      const path = JSON.parse(key);
      if (event.target.closest(".group-focus")) {
        drillGridGroup(path);
      } else {
        if (state.path.length) {
          for (let depth = 1; depth <= path.length; depth++) {
            const ancestor = JSON.stringify(path.slice(0, depth));
            if (state.expandAll) state.groupBranches.delete(ancestor); else state.groupBranches.add(ancestor);
          }
          state.path = [];
          state.offset = 0;
        } else if (!state.groupBranches.delete(key)) {
          state.groupBranches.add(key);
        }
        const toggleHadFocus = document.activeElement === toggle;
        if (await loadRows(false) && toggleHadFocus && document.activeElement === document.body) {
          $("body").querySelector(`.group-toggle[data-branch="${CSS.escape(key)}"]`)?.focus({ preventScroll: true });
        }
      }
      return;
    }
    const tr = event.target.closest("tr[data-row]");
    if (!tr) return;
    if (event.target.closest("[data-row-select]")) {
      contextCell = null;
      selectRow(tr, event);
      return;
    }
    if (event.target.closest("[data-result-source]")) {
      await resultGrid.openSource(tr.dataset.row);
      return;
    }
    if (event.target.closest("[data-row-note]")) {
      await editGridRowNote(tr);
      return;
    }
    if (event.target.closest(".markcell")) {
      const id = tr.dataset.row;
      contextRow = tr;
      contextCell = null;
      const range = event.shiftKey && state.anchor !== null &&
        String(state.anchor) !== id && state.rows.some(row => String(row[0]) === String(state.anchor));
      if (event.ctrlKey || event.metaKey || range) {
        selectRow(tr, event);
      } else {
        const bookmark = event.shiftKey || event.altKey;
        if (!bookmark && rowSelected(id) && state.selection.size > 1 && quickMarks().length) {
          const visible = new Set(state.rows.map(row => String(row[0])));
          const ids = selectedIds().filter(key => visible.has(key));
          if (ids.length > 1) {
            openSelectionQuickTags(ids);
            return;
          }
        }
        // Keep the existing single-square bookmark gesture. From an anchored
        // square, Shift to a different row selects a range; Alt always bookmarks.
        selectRow(tr, {});
        cycleRowMark(id, bookmark).catch((error) => say(error.message, true));
      }
      return;
    }
    // The cell clicked is the active cell, as in the desktop: the commands that act on "the
    // active cell" (filter on it, copy it, highlight it) no longer need a right-click first.
    const cell = event.target.closest("td[data-cell]");
    if (cell) {
      contextCell = cell.dataset.cell;
      contextRow = tr;
      const column = Number(cell.dataset.cell);
      if (column >= 0) {
        if ((event.ctrlKey || event.metaKey) && !event.altKey && !event.shiftKey) {
          contextCell = null;
          $("analysis-view").focus({ preventScroll: true });
          selectRow(tr, event);
        } else {
          selectCell(tr, column, event);
        }
        return;
      }
    }
    selectRow(tr, event);
  });

  $("pane-tabs").addEventListener("click", async (event) => {
    const button = event.target.closest("#close-analysis");
    if (!button || !state.openCase || button.disabled) return;
    const grid = capturedGrid();
    button.disabled = true;
    try {
      await apiDelete(`${grid.path}${recordedQuery(grid.recordedPath)}`);
      if (!grid.current()) return;
      await openCase(grid.caseId);
      if (state.openCase?.id === grid.caseId) say("Analysis closed — its file stays in the case");
    } catch (error) {
      if (grid.current()) say(error.message, true);
    } finally { button.disabled = false; }
  });

  $("details-toggle").addEventListener("click", toggleDetails);
  $("head").addEventListener("click", event => {
    if (!event.target.closest(".note-pin")) return;
    copyPrefs.notePinned = !copyPrefs.notePinned;
    saveCopyPrefs();
    renderGrid();
    $("head").querySelector(".note-pin")?.focus({ preventScroll: true });
  });
  $("column-search").addEventListener("input", updateColumnList);

  $("palette-theme").addEventListener("change", (event) => choosePalette(event.target.value));
  $("palette-reset").addEventListener("click", () => {
    paletteState.custom = {};
    if (paletteState.theme === "custom") paletteState.theme = "light";
    applyPalette();
    savePalette();
  });
  $("palette-colours").addEventListener("input", (event) => {
    const key = event.target.dataset.colour;
    if (!key) return;
    paletteState.custom[key] = event.target.value;
    applyPalette();
    savePalette();
  });
  $("plugin-input").addEventListener("change", (event) => {
    const file = (event.target.files || [])[0];
    event.target.value = "";
    if (file) installPluginFile(file);
  });
  $("preview-input").addEventListener("change", (event) => {
    const files = [...(event.target.files || [])];
    event.target.value = "";
    if (files.length) previewFiles(files);
  });
  // The layout is also a view of what is already in the case: choosing one lays the imports out again.
  $("import-layout").addEventListener("change", async (event) => {
    if (!state.openCase || !(state.openCase.collections || []).length) return;
    const select = event.currentTarget;
    const mode = select.value;
    const { id, layout } = state.openCase;
    const blocked = layoutBlockReason(id);
    if (blocked) {
      if (layout) select.value = layout;
      say(blocked, true);
      return;
    }
    const revision = caseOpenRevision;
    const current = () => state.openCase?.id === id && caseOpenRevision === revision;
    pendingLayoutChanges.add(id);
    syncLayoutAvailability();
    say("Laying the analyses out again…");
    try {
      if (!await flushLayouts(id) || !current()) {
        if (current()) select.value = layout === "mixed" ? "" : (layout || "");
        return;
      }
      rowsRequest?.abort();
      gridRulesRequest?.abort();
      const done = await runTask("reorganize", { mode }, "Changing analysis layout", id);
      if (!done) {
        if (current()) {
          if (layout) select.value = layout;
          if (await openCase(id, currentAnalysis()?.recorded_path, false, undefined, true)
              && state.openCase?.id === id && caseOpenRevision === revision + 1) say("Layout change stopped");
        }
        return;
      }
      if (current() && done.collections) {
        resetTimeline(); resetFindings(); resetGraph(true); resetIoc();
      }
      if (current() && await openCase(id, currentAnalysis()?.recorded_path, false, undefined, true)
          && state.openCase?.id === id && caseOpenRevision === revision + 1) {
        const message = done.collections ? "Layout changed" : "Already laid out that way";
        say([message, `${done.grids} grids · ${done.rows.toLocaleString()} rows`, ...(done.notices || [])].join(" · "));
      }
    } catch (error) {
      if (current()) {
        if (layout) select.value = layout;
        // Earlier collections may already have published new grid indices.
        await openCase(id, currentAnalysis()?.recorded_path, false, undefined, true);
        if (state.openCase?.id === id && caseOpenRevision === revision + 1) say(error.message, true);
      }
    } finally {
      pendingLayoutChanges.delete(id);
      syncLayoutAvailability();
    }
  });
  $("preview-body").addEventListener("click", (event) => {
    if (event.target.closest("[data-folder-server]")) {
      $("preview-server").focus();
      return;
    }
    const button = event.target.closest("[data-retry-folder]");
    const transfer = button && previewState.items[Number(button.dataset.retryFolder)]?.folderTransfer;
    if (transfer) importFolder(transfer.files, transfer);
  });
  $("folder-input").addEventListener("change", (event) => {
    const files = [...(event.target.files || [])];
    event.target.value = "";        // the same folder can be picked again
    if (files.length) importFolder(files);
  });
  for (const id of ["import", "disk"]) {
    $(`${id}-threads`).addEventListener("input", () => showImportThreadCount(id));
  }
  for (const id of ["preview-delimiter", "preview-encoding"]) {
    $(id).addEventListener("change", refreshPreviews);
  }

  document.addEventListener("dragover", (event) => {
    if (!state.openCase) return;
    if (![...(event.dataTransfer?.types || [])].includes("Files")) return;
    event.preventDefault();
    document.body.classList.add("dropping");
  });
  document.addEventListener("dragleave", () => document.body.classList.remove("dropping"));
  document.addEventListener("drop", (event) => {
    if (!state.openCase || !event.dataTransfer?.files?.length) return;
    event.preventDefault();
    document.body.classList.remove("dropping");
    if ($("import-modal").classList.contains("show")) {
      if ($("preview-choose").disabled) return;
    } else openImportDialog();
    previewFiles([...event.dataTransfer.files]);
  });

  $("rule-column").addEventListener("change", loadRuleValues);
  $("palette-input").addEventListener("input", renderPalette);
  $("ask-input").addEventListener("keydown", (event) => {
    if (event.key === "Enter") { event.preventDefault(); answerAsk($("ask-input").value); }
    if (event.key === "Escape") { event.preventDefault(); answerAsk(null); }
  });
  $("ask-modal").addEventListener("click", (event) => {
    if (event.target.id === "ask-modal") answerAsk(null);
  });

  $("palette-list").addEventListener("click", (event) => {
    const row = event.target.closest("[data-palette]");
    if (row) runPalette(Number(row.dataset.palette));
  });
  $("palette-input").addEventListener("keydown", (event) => {
    if (event.key === "Enter") {
      event.preventDefault();
      runPalette(commandState.active);
    } else if (["ArrowDown", "ArrowUp"].includes(event.key) && commandState.shown.length) {
      event.preventDefault();
      const step = event.key === "ArrowDown" ? 1 : -1;
      selectPaletteItem(Math.max(0, Math.min(commandState.active + step, commandState.shown.length - 1)));
    }
  });
  $("messages-clear").addEventListener("click", () => {
    messageLog.length = 0;
    openMessages();
    say("Messages cleared");
  });
  $("analyses-save").addEventListener("click", saveAnalysesOrder);
  $("sort-add").addEventListener("click", () => {
    $("sort-rows").appendChild(sortRow({ column: 0, descending: false }));
  });
  $("sort-apply").addEventListener("click", applySortPriority);
  $("summary-add").addEventListener("click", () => {
    $("summary-rows").appendChild(summaryRow());
    refreshSummaryOrderChoices();
  });
  $("total-add").addEventListener("click", () => $("total-rows").appendChild(summaryRow(undefined, false)));
  $("summary-order").addEventListener("change", refreshSummaryOrderChoices);
  $("summary-apply").addEventListener("click", applySummaries);
  $("prefs-copy-headers").addEventListener("change", (event) => {
    copyPrefs.headers = event.target.checked;
    saveCopyPrefs();
    say(event.target.checked ? "Copy includes the headers" : "Copy leaves the headers out");
  });
  $("prefs-date-format").addEventListener("change", (event) => {
    copyPrefs.dateFormat = event.target.value;
    saveCopyPrefs();
    renderGrid();
    say(`Dates shown ${event.target.value}`);
  });
  $("rule-visual").addEventListener("change", showRuleVisual);
  $("rules-modal").addEventListener("input", previewRule);
  $("rules-modal").addEventListener("change", previewRule);
  $("rule-conditions").addEventListener("click", previewRule);
  $("session-file").addEventListener("change", (event) => {
    const file = (event.target.files || [])[0];
    if (file) readSessionFile(file);
  });
  $("destroy-photos").addEventListener("change", async (event) => {
    const input = event.currentTarget;
    const draft = destructionDraft;
    if (!draft || !input.files.length) return;
    const submit = $("destroy-modal").querySelector('[data-act="destroy-run"]');
    input.disabled = submit.disabled = true;
    try { await uploadDestroyPhotos([...input.files], draft); }
    catch (error) {
      if (destructionDraft === draft) say(`The photos were not kept: ${error.message}`, true);
    } finally {
      if (destructionDraft === draft) input.disabled = submit.disabled = false;
    }
  });
  $("rule-add-condition").addEventListener("click", () => {
    addConditionRow();
    if ($("rule-logic").value === "single") $("rule-logic").value = "and";
    previewRule();
  });
  $("entity-cancel").addEventListener("click", stopEditingEntity);
  $("report-filter").addEventListener("change", renderRetryList);
  $("layout-file").addEventListener("change", async (event) => {
    const file = event.target.files && event.target.files[0];
    if (file) await importLayout(file);
    event.target.value = "";
  });
  $("finding-search").addEventListener("input", firstFindingPage);
  $("finding-view").addEventListener("change", renderFindingView);
  $("finding-group").addEventListener("change", renderFindingView);
  $("finding-level").addEventListener("change", firstFindingPage);
  for (const [direction, steps] of [["prev", -1], ["next", 1]]) {
    $(`finding-${direction}`).addEventListener("click", () => {
      findingState.offset += steps * FINDINGS_PAGE_SIZE;
      $("finding-table").querySelector(".gridbody").scrollTop = 0;
      renderFindingView();
    });
  }
  $("coverage-plan").addEventListener("click", openCoveragePlan);
  $("coverage-plan-apply").addEventListener("click", applyCoveragePlan);
  $("coverage-profile").addEventListener("change", () => { coverageTools = null; });
  window.addEventListener("resize", () => {
    if ($("finding-view").value !== "table") renderFindingView();
  });
  $("report-type").addEventListener("change", showReportType);
  $("report-template").addEventListener("export-template-change", resetClientPreview);
  $("report-client-fields").addEventListener("input", resetClientPreview);
  $("client-preview-button").onclick = previewClientReport;
  $("date-mode").addEventListener("change", showDateMode);
  $("date-add").addEventListener("click", addDateCondition);
  $("ioc-scan").addEventListener("click", runIocScan);
  $("ioc-file-open").addEventListener("click", () => $("ioc-file").click());
  $("ioc-file").addEventListener("change", async (event) => {
    const file = event.target.files && event.target.files[0];
    event.target.value = "";
    if (file) await runIocFile(file);
  });
  $("ioc-history").addEventListener("change", (event) => openHunt(event.target.value));
  $("ioc-stop").addEventListener("click", stopIocHunt);
  $("ioc-all-iocs").addEventListener("click", () => iocPage(0, null));
  $("ioc-prev").addEventListener("click", () => iocPage(-iocState.pageSize));
  $("ioc-next").addEventListener("click", () => iocPage(iocState.pageSize));
  $("ioc-list-rows").addEventListener("click", (event) => {
    const row = event.target.closest("tr[data-ioc]");
    if (row) iocPage(0, Number(row.dataset.ioc));
  });
  $("ioc-rows").addEventListener("click", (event) => {
    const button = event.target.closest("[data-ioc-open]");
    if (button) openIocMatch(button.closest("tr[data-hit]"), button);
  });
  $("ioc-rows").addEventListener("dblclick", (event) => {
    if (event.target.closest("[data-ioc-open]")) return;
    const row = event.target.closest("tr[data-hit]");
    if (row) openIocMatch(row);
  });
  $("ioc-history").addEventListener("focus", loadHuntHistory);
  $("derived-operation").addEventListener("change", derivedOperationChanged);
  $("hayabusa-run").addEventListener("click", runHayabusa);
  $("chainsaw-run").addEventListener("click", async () => {
    const id = state.openCase?.id;
    if (!id) { say("Open a case first", true); return; }
    try {
      const result = await runTask("chainsaw", {}, "Chainsaw", id);
      if (!result || state.openCase?.id !== id) return;
      await openCase(id, result.analysis);
      commandResult(`Chainsaw · ${result.rows} matching event row(s) in ${result.files} verified event log(s)`);
    } catch (error) { say(error.message, true); }
  });
  $("detrules-open").addEventListener("click", openDetectionRules);
  $("detrules-reload").addEventListener("click", loadDetectionRules);
  $("detrules-changed").addEventListener("change", loadDetectionRules);
  $("detrules-filter").addEventListener("input", (event) => {
    rulesState.filter = event.target.value;
    renderRules();
  });
  $("detrules-new").addEventListener("click", newDetectionRule);
  $("detrules-save").addEventListener("click", saveDetectionRule);
  $("detrules-reset").addEventListener("click", resetDetectionRule);
  $("detrules-toggle").addEventListener("click", toggleDetectionRule);
  $("hayabusa-rows").addEventListener("click", (event) => {
    const button = event.target.closest("button[data-finding]");
    if (!button) return;
    const group = findingState.shown[Number(button.dataset.finding)];
    if (!group) return;
    if (button.dataset.want === "mark") markFinding(group);
    else if (button.dataset.want === "evidence") alertEvidence.open(group.analysis, group.samples || [], group.recorded_path);
    else showFindingInGrid(group);
  });
  $("hayabusa-summary").addEventListener("click", (event) => {
    const link = event.target.closest("a[data-sources]");
    if (!link || !state.openCase) return;
    event.preventDefault();
    window.location = url(`/api/cases/${state.openCase.id}/detection/${encodeURIComponent(link.dataset.sources)}/sources`);
  });
  $("graph-build").addEventListener("click", buildGraph);
  $("graph-scope").addEventListener("change", buildGraph);
  $("graph-row-tag").addEventListener("change", () => {
    graphTaggedOffset = 0;
    buildGraph();
  });
  for (const [id, direction] of [["graph-page-prev", -1], ["graph-page-next", 1]]) {
    $(id).addEventListener("click", () => {
      graphTaggedOffset += direction * graphPayload.page_size;
      buildGraph();
    });
  }
  $("graph-level").addEventListener("change", () => renderGraph(graphPayload));
  $("graph-navigator").addEventListener("click", exportNavigator);
  $("graph-png").addEventListener("click", exportGraphPng);
  $("graph-node").addEventListener("click", openGraphNode);
  // Cards, links and the evidence panel are drawn again at every build: one listener each, on the box.
  $("graph-nodes").addEventListener("click", (event) => {
    const card = event.target.closest(".gnode");
    if (card) { event.stopPropagation(); graphSelect("node", card.dataset.node); }
  });
  $("graph-nodes").addEventListener("keydown", (event) => {
    const card = event.target.closest(".gnode");
    if (card && (event.key === "Enter" || event.key === " ")) { event.preventDefault(); graphSelect("node", card.dataset.node); }
  });
  $("graph-edges").addEventListener("click", (event) => {
    const link = event.target.closest(".gedge, .gpill");
    if (link) { event.stopPropagation(); graphSelect("edge", link.dataset.edge); }
  });
  $("graph-wrap").addEventListener("click", (event) => {
    if (graphSelection && !event.target.closest(".gnode, .gedge, .gpill")) { graphSelection = null; graphHighlight(); renderGraphEvidence(); }
  });
  $("graph-evidence").addEventListener("click", (event) => {
    if (event.target.closest('[data-act="graph-close"]')) { graphSelection = null; graphHighlight(); renderGraphEvidence(); return; }
    const line = event.target.closest('[data-act="graph-line"]');
    if (line) { graphOpenLine(Number(line.dataset.analysis), Number(line.dataset.row), line); return; }
    const show = event.target.closest('[data-act="graph-show"]');
    if (show) showFindingInGrid({ title: show.dataset.title, key: show.dataset.key,
      recorded_path: show.dataset.path, count: Number(show.dataset.count), analysis: Number(show.dataset.analysis) });
  });
  $("imports-refresh").addEventListener("click", loadImports);
  $("imports-status").addEventListener("change", firstImportPage);
  $("imports-search").addEventListener("input", firstImportPage);
  $("imports-prev").onclick = () => { importState.page--; renderImports(); };
  $("imports-next").onclick = () => { importState.page++; renderImports(); };
  $("imports-page").onchange = event => {
    importState.page = Math.trunc(Number(event.target.value)) || 1;
    renderImports();
  };
  $("imports-page").onkeydown = event => { if (event.key === "Enter") event.target.blur(); };
  $("imports-rows").addEventListener("click", event => {
    const row = event.target.closest("tr[data-import]");
    if (!row) return;
    $("imports-rows").querySelector("tr.sel")?.classList.remove("sel");
    row.classList.add("sel");
    importState.selected = row.dataset.import;
    importState.collection = row.dataset.collection;
    $("imports-members").disabled = !selectedCollectedFile()?.file.member_count;
  });
  $("imports-members").addEventListener("click", openImportMembers);
  $("import-members-find").addEventListener("click", () => loadImportMembers(0));
  $("import-members-search").addEventListener("keydown", event => { if (event.key === "Enter") loadImportMembers(0); });
  $("import-members-filter").addEventListener("change", () => loadImportMembers(0));
  $("import-members-prev").addEventListener("click", () => loadImportMembers(importMembersState.offset - importMembersState.limit));
  $("import-members-next").addEventListener("click", () => loadImportMembers(importMembersState.offset + importMembersState.limit));
  $("action-add").addEventListener("click", addAction);
  $("action-new-details").addEventListener("click", () => newActionWithDetails());
  $("ae-open-observation").addEventListener("click", () => openLinkedObservation(editingAction));
  $("action-title").addEventListener("keydown", event => { if (event.key === "Enter") addAction(); });
  for (const kind of ["owner", "status"]) {
    for (const [value, label] of Object.entries(ACTION_TEXT[kind])) {
      $("action-filter-" + kind).add(new Option(label, value));
    }
    $("action-filter-" + kind).addEventListener("change", renderActions);
  }
  $("action-overdue").addEventListener("change", renderActions);
  $("action-clear").addEventListener("click", () => { clearActionFilters(); renderActions(); });
  const actionRows = $("action-rows");
  const rowItem = target => actionState.shown[target.closest("tr[data-action]")?.dataset.index];
  actionRows.addEventListener("click", event => {
    const item = rowItem(event.target);
    if (!item) return;
    if (event.target.closest("[data-action-close]")) { toggleAction(item); return; }
    actionState.selected = item;
    actionRows.querySelector(".sel")?.classList.remove("sel");
    event.target.closest("tr").classList.add("sel");
  });
  actionRows.addEventListener("dblclick", event => {
    if (!event.target.closest("button") && rowItem(event.target)) openActionEditor(rowItem(event.target));
  });
  actionRows.addEventListener("keydown", event => {
    if (event.key === "Enter" && event.target.matches("tr[data-action]")) openActionEditor(rowItem(event.target));
  });
  artifactChecklist.wire();
  const trackingTabList = $("tracking-tabs");
  trackingTabList.addEventListener("click", (event) => {
    const tab = event.target.closest(".subtab[data-sub]");
    if (tab) showWorkspaceSub(tab.dataset.sub);
  });
  trackingTabList.addEventListener("keydown", (event) => moveWorkspaceTab(event, trackingTabs()));
  trackingTabList.addEventListener("focusout", (event) => {
    if (trackingTabList.contains(event.relatedTarget)) return;
    trackingTabs().forEach(tab => {
      tab.tabIndex = tab.getAttribute("aria-selected") === "true" ? 0 : -1;
    });
  });
  $("entity-add").addEventListener("click", addEntity);
  $("entity-search").addEventListener("input", renderEntities);
  $("entity-compromised-only").addEventListener("change", renderEntities);
  $("entity-rows").addEventListener("click", event => {
    const button = event.target.closest("button");
    if (!button) return;
    if (button.dataset.entityEdit) loadEntityForEdit(button.dataset.entityEdit);
    if (button.dataset.entityRemove) removeEntity(button.dataset.entityRemove);
    if (button.dataset.entityLog) {
      clearTrackingFilters();
      $("tracking-machine-filter").value = button.dataset.entityLog;
      showWorkspaceSub("tracking");
    }
  });
  $("indicator-add").addEventListener("click", addIndicators);
  $("indicator-remove").addEventListener("click", removeIndicator);
  $("indicator-search").addEventListener("input", renderIndicators);
  $("indicator-status").addEventListener("change", setIndicatorStatus);
  $("indicator-hunt").addEventListener("click", huntSelectedIndicator);
  for (const gesture of ["click", "keydown"]) $("indicator-rows").addEventListener(gesture, event => {
    const row = event.target.closest("tr[data-indicator]");
    if (!row || event.target.closest("a") || (gesture === "keydown" && !["Enter", " "].includes(event.key))) return;
    const memoryOrigin = event.target.closest("[data-memory-indicator-origin]");
    if (memoryOrigin) {
      if (gesture === "click") {
        const indicator = workspaceState.indicators.find(item => item.id === row.dataset.indicator);
        memoryIndicators.showEvidence(indicator?.observations?.[Number(memoryOrigin.dataset.memoryIndicatorOrigin)]?.memory);
      }
      return;
    }
    event.preventDefault();
    const id = row.dataset.indicator;
    workspaceState.selected = workspaceState.selected === id ? null : id;
    renderIndicators();
    if (gesture === "keydown") $("indicator-rows").querySelector(`[data-indicator="${CSS.escape(id)}"]`)?.focus();
  });
  $("client-open").addEventListener("click", openClientDialog);
  $("client-save").addEventListener("click", saveClientDialog);
  $("action-export").addEventListener("click", exportActions);
  $("action-search").addEventListener("input", renderActions);
  $("action-open-only").addEventListener("change", renderActions);
  $("action-scope").addEventListener("change", () => loadActions());
  $("action-edit").addEventListener("click", () => openActionEditor(selectedAction()));
  $("action-refresh").addEventListener("click", () => loadActions());
  $("action-delete").addEventListener("click", () => removeActionRow(selectedAction()));
  const zones = ["UTC", ...(Intl.supportedValuesOf?.("timeZone") || ["Europe/Paris", "America/New_York", "Asia/Tokyo"])];
  $("timeline-zones").replaceChildren(...zones.map(zone => new Option(zone)));
  $("timeline-dates").parentElement.addEventListener("toggle", () => renderTimelineClocks(timelineState.payload));
  $("timeline-dates").addEventListener("change", event => {
    if (event.target.id !== "timeline-clock-source") { applyTimelineDates(event); return; }
    timelineState.clockSource = Number(event.target.value);
    renderTimelineClocks(timelineState.payload);
    $("timeline-clock-source").focus();
  });
  $("timeline-lane").addEventListener("change", (event) => {
    const selected = event.target.value;
    const sources = timelineState.payload?.sources || [];
    timelineState.hidden.clear();
    if (selected !== "") {
      for (const source of sources) {
        if (String(source.id) !== selected) timelineState.hidden.add(source.id);
      }
    }
    loadTimeline(true);
  });
  $("timeline-build").addEventListener("click", () => loadTimeline(false, true));
  $("timeline-undated").addEventListener("change", () => loadTimeline(true));
  $("timeline-exact").addEventListener("change", () => { if (timelineState.text) loadTimeline(true); });
  $("timeline-bookmarks").addEventListener("change", () => loadTimeline(true));
  $("timeline-preset").addEventListener("change", () => {
    timelinePreset(Number($("timeline-preset").value));
    $("timeline-preset").value = "0";
  });
  $("timeline-correlate").addEventListener("click", () => {
    timelineState.text = $("timeline-search").value.trim();
    timelineState.kind = $("timeline-kind").value;
    loadTimeline(true);
  });
  $("timeline-filters").addEventListener("change", () => loadTimeline(true));
  $("timeline-export").addEventListener("click", async () => {
    if (!state.openCase) { say("Open a case first", true); return; }
    const caseId = state.openCase.id;
    const params = timelineParams(timelineQuery());
    const button = $("timeline-export");
    button.disabled = true;
    try {
      // A failure remains in this workspace rather than navigating to the JSON error response.
      if (await downloadFrom(`/api/cases/${caseId}/timeline/export?${params}`, undefined,
        async (response, blob) => {
          const written = response.headers.get("X-Fireblade-Written");
          const expected = response.headers.get("X-Fireblade-Expected");
          const digest = response.headers.get("X-Fireblade-Sha256");
          if (!/^\d+$/.test(written || "") || expected !== written || !/^[a-f0-9]{64}$/i.test(digest || ""))
            throw new Error("The timeline export did not return a matching row-count and SHA-256 receipt.");
          if (window.crypto?.subtle) {
            const actual = [...new Uint8Array(await crypto.subtle.digest("SHA-256", await blob.arrayBuffer()))]
              .map(byte => byte.toString(16).padStart(2, "0")).join("");
            if (actual !== digest.toLowerCase()) throw new Error("The timeline export checksum did not match.");
          }
        })) {
        const message = "Timeline exported: the file carries only rows that were written and counted";
        if (state.openCase?.id === caseId) say(message);
        else rememberMessage(`${operationLabel(caseId)}: ${message}`);
      }
    } finally { button.disabled = false; }
  });
  $("timeline-search").addEventListener("keydown", (event) => {
    if (event.key !== "Enter") return;
    timelineState.text = $("timeline-search").value.trim();
    timelineState.kind = $("timeline-kind").value;
    loadTimeline(true);
  });
  $("timeline-body").addEventListener("scroll", scrollTimelineRows, { passive: true });
  installTimelineColumns();
  $("timeline-note-form").addEventListener("submit", async event => {
    event.preventDefault();
    const record = timelineNoteDraft;
    const note = $("timeline-note-text").value.trim();
    if (!record || (!note && !record.bookmarked)) return;
    timelineNoteDraft = null;
    closeModals();
    await writeTimelineBookmark(record, note, note ? undefined : "clear_note",
      note ? "bookmark note saved" : "bookmark note cleared");
  });

  $("prefs-date-pattern").addEventListener("change", (event) => {
    copyPrefs.pattern = event.target.value.slice(0, 120);
    saveCopyPrefs();
    if (state.openCase && state.columns.length) loadRows(false);
  });
  $("prefs-right-copy").addEventListener("change", (event) => { copyPrefs.rightCopy = event.target.checked; saveCopyPrefs(); });
  for (const panel of ["tree", "details"]) {
    $("workspace-" + panel).innerHTML = $("prefs-" + panel).innerHTML;
    for (const prefix of ["prefs", "workspace"]) {
      $(prefix + "-" + panel).addEventListener("change", event => changeDock(panel, event.target.value));
    }
  }
  applyTreePosition();
  applyDetailsPosition();
  wireTreeDockDrag();
  $("workspace-timeline").value = copyPrefs.timeline;
  $("workspace-timeline").addEventListener("change", event => {
    copyPrefs.timeline = event.target.value;
    saveCopyPrefs();
    showTab($("doctabs").querySelector(".tab.active").dataset.tab);
  });
  $("prefs-pins").addEventListener("change", (event) => {
    copyPrefs.pins = event.target.value.split(/\r?\n/).map((name) => name.trim()).filter(Boolean).slice(0, 32);
    saveCopyPrefs();
  });
  for (const id of ["prefs-auto-profile", "prefs-memory", "prefs-query-threads", "prefs-parsing-threads"]) {
    $(id).addEventListener("change", saveResourcePrefs);
  }
  $("prefs-scale").addEventListener("change", (event) => {
    browserPreferences.setItem("fireblade.scale", event.target.value);
    applyScale();
    $("scale").value = event.target.value;
  });
  $("scale").addEventListener("change", (event) => {
    browserPreferences.setItem("fireblade.scale", event.target.value);
    applyScale();
  });
  $("settings-modal").addEventListener("click", (event) => {
    if (event.target.id === "settings-modal") closeModals();
  });
  $("about-modal").addEventListener("click", (event) => {
    if (event.target.id === "about-modal") closeModals();
  });

  document.addEventListener("keydown", (event) => {
    const command = event.ctrlKey || event.metaKey;
    const onTimeline = !document.querySelector(".modal.show") &&
      !event.target.closest?.("#analysis-view") &&
      (event.target.closest?.("#timeline-view") || $("tab-timeline").classList.contains("active"));
    const editing = event.target.closest?.("input, textarea, select, [contenteditable]:not([contenteditable=false])");
    const onGrid = !document.querySelector(".modal.show") &&
      (event.target.closest?.("#analysis-view, #groupbar") ||
        (event.target === document.body && ($("tab-analyses").getAttribute("aria-selected") === "true" || memoryWorkspace.gridVisible())));
    const shortcut = keyboardShortcuts.match(event, onGrid);
    if (onTimeline && !editing && shortcut === "mark-selection") {
      event.preventDefault();
      const record = selectedTimelineEvidence();
      if (record && !record.bookmarked) writeTimelineBookmark(record, "", "mark", "bookmarked");
      return;
    }
    if (command) {
      const key = event.key.toLowerCase();
      if (onTimeline && !editing && !event.shiftKey && !event.altKey && key === "c") {
        if (!String(window.getSelection()) && selectedTimelineEvidence()) {
          event.preventDefault();
          copyTimelineEvidence(false);
        }
        return;
      }
      if (onGrid && !editing && !event.shiftKey && !event.altKey && state.groups.length && ["m", "k"].includes(key)) {
        event.preventDefault();
        if (key === "m") expandEveryGroup(); else collapseEveryGroup();
        return;
      }
      // Ctrl+C copies selected cells or rows, unless the analyst selected text.
      if (onGrid && !editing && event.key.toLowerCase() === "c" && !event.shiftKey && !event.altKey
          && !String(window.getSelection()) && state.selection.size) {
        event.preventDefault();
        (cellSelection.size ? copySelectedCells() : act("copy-row")).catch((error) => say(error.message, true));
        return;
      }
    }
    if (shortcut) {
      event.preventDefault();
      if (shortcut.startsWith("view:")) showTab(shortcut.slice(5));
      else if (!keyboardShortcuts.clickControl(shortcut)) act(shortcut).catch((error) => say(error.message, true));
      return;
    }
    if (event.key === "F5") { event.preventDefault(); loadCases(); }
    if (event.key === "Escape") {
      if ($("artifact-checklist").open && !document.querySelector(".modal.show") && !document.querySelector("[data-menu].open")) {
        artifactChecklist.setOpen(false);
        return;
      }
      const trigger = document.querySelector("[data-menu].open");
      closeModals();
      $("row-menu").hidden = true;
      $("filter-operators").hidden = true;
      trigger?.focus();
    }
    if (event.key === "/" && !event.ctrlKey && !event.metaKey && !event.altKey &&
        !document.querySelector(".modal.show") && $("search").getClientRects().length &&
        !event.target.closest?.("input, textarea, select, [contenteditable]")) {
      event.preventDefault();
      $("search").focus();
    }
  });
}

let feedbackIntroResolve = null;
let feedbackAvailable = false;
let feedbackSending = false;
let feedbackSubmission = null;
let feedbackStatusRevision = 0;
let feedbackNoticeSource = "";

function feedbackDraft() {
  return { kind: $("feedback-kind").value, message: $("feedback-message").value, contact: $("feedback-contact").value.trim() };
}

function feedbackNotice(text, error = false, source = "delivery") {
  $("feedback-result").textContent = text;
  $("feedback-result").classList.toggle("is-error", error);
  feedbackNoticeSource = source;
}

function updateFeedbackForm() {
  const draft = feedbackDraft();
  const count = Array.from(draft.message).length;
  $("feedback-count").textContent = `${count} / 10000`;
  $("feedback-count").classList.toggle("is-error", count > 10000);
  const valid = draft.message.trim().length > 0 && count <= 10000 && $("feedback-contact").checkValidity();
  for (const id of ["feedback-kind", "feedback-message", "feedback-contact"]) $(id).disabled = feedbackSending;
  $("feedback-send").disabled = feedbackSending || !feedbackAvailable || !valid;
  $("feedback-send").textContent = feedbackSending ? "Sending…" : "Send";
}

function feedbackDraftChanged() {
  if (!feedbackSending && feedbackAvailable) feedbackNotice("");
  updateFeedbackForm();
}

function waitForFeedbackClose() {
  const modal = $("feedback-modal");
  if (!modal.classList.contains("show")) return Promise.resolve();
  return new Promise(resolve => {
    const observer = new MutationObserver(() => {
      if (modal.classList.contains("show")) return;
      observer.disconnect();
      resolve();
    });
    observer.observe(modal, { attributes: true, attributeFilter: ["class"] });
  });
}

async function openFeedback() {
  closeModals();
  $("feedback-modal").classList.add("show");
  feedbackAvailable = false;
  updateFeedbackForm();
  const revision = ++feedbackStatusRevision;
  try {
    const status = await api("/api/feedback/status", { redirect: "error" });
    if (revision !== feedbackStatusRevision) return;
    feedbackAvailable = status.available === true;
    if (status.offline) feedbackNotice("Offline mode: sending needs an Internet connection. You can copy your message and send it later.", false, "availability");
    else if (!feedbackAvailable) feedbackNotice("The feedback service is not configured. Your text remains available.", true, "availability");
    else if (feedbackNoticeSource === "availability") feedbackNotice("");
  } catch (_) {
    if (revision === feedbackStatusRevision) feedbackNotice("Could not check the feedback service. Close this window and try again; your text is kept.", true, "availability");
  }
  updateFeedbackForm();
}

async function sendFeedback() {
  if (feedbackSending || !feedbackAvailable || $("feedback-send").disabled) return;
  const draft = feedbackDraft(), fingerprint = JSON.stringify(draft);
  if (!feedbackSubmission || feedbackSubmission.fingerprint !== fingerprint) {
    const bytes = new Uint8Array(16);
    crypto.getRandomValues(bytes);
    const id = Array.from(bytes, value => value.toString(16).padStart(2, "0")).join("");
    feedbackSubmission = { fingerprint, payload: Object.freeze({ ...draft, submission_id: id }) };
  }
  const submitted = feedbackSubmission;
  feedbackSending = true;
  feedbackNotice("Sending your feedback…");
  updateFeedbackForm();
  try {
    const receipt = await api("/api/feedback", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(submitted.payload), redirect: "error",
    });
    if (receipt.received !== true || !/^[0-9a-f]{32}$/.test(receipt.id || "")) throw Error("The service did not confirm delivery. Your text is kept.");
    const unchanged = JSON.stringify(feedbackDraft()) === submitted.fingerprint;
    if (unchanged) {
      $("feedback-message").value = "";
      $("feedback-contact").value = "";
    }
    feedbackSubmission = null;
    feedbackNotice(`Thank you! Your feedback was received. Reference: ${receipt.id}` + (unchanged ? "" : " Your edits have been kept."));
  } catch (error) {
    feedbackNotice(error.message || "Delivery is not confirmed. Your text is kept; you can try again.", true);
  } finally {
    feedbackSending = false;
    updateFeedbackForm();
  }
}

function showFeedbackWelcome() {
  try {
    if (document.cookie.split(";").some(item => item.trim() === "kogarasu-feedback-intro=dismissed")) return Promise.resolve();
  } catch (_) { /* A refused cookie can fall back to storage for this tab. */ }
  try {
    if (window.sessionStorage.getItem("kogarasu-feedback-intro") === "dismissed") return Promise.resolve();
  } catch (_) { /* The invitation must work when browser storage is unavailable. */ }
  $("feedback-button").focus({ preventScroll: true });
  $("feedback-intro").classList.add("show");
  return new Promise(resolve => { feedbackIntroResolve = resolve; });
}

function closeModals({ progressTransition = false } = {}) {
  if (feedbackIntroResolve) {
    const resolve = feedbackIntroResolve;
    feedbackIntroResolve = null;
    try {
      document.cookie = "kogarasu-feedback-intro=dismissed; Path=/; SameSite=Strict"
        + (location.protocol === "https:" ? "; Secure" : "");
    } catch (_) { /* Remembering the invitation never prevents dismissal. */ }
    try { window.sessionStorage.setItem("kogarasu-feedback-intro", "dismissed"); }
    catch (_) { /* Closing the invitation never depends on browser storage. */ }
    resolve();
  }
  if (!progressTransition) modalDismissRevision++;
  dismissClientDialog();
  if (displayedOperation) paintProgressPreview(null);
  displayedOperation = null;
  $("disk-recovery-key").value = "";
  if (askState.resolve) answerAsk(null);
  if ($("import-modal").classList.contains("show")) {
    cancelPreviewReading();
    cancelImportDestinations();
  }
  document.querySelectorAll(".modal").forEach((node) => node.classList.remove("show"));
  closeMenus();
}

function showReportType() {
  const client = $("report-type").value === "client";
  $("report-investigation-fields").style.display = client ? "none" : "";
  $("report-client-fields").style.display = client ? "" : "none";
  resetClientPreview();
}

function reportResult(message, links = []) {
  // The result stays in the dialog, with a link the analyst clicks: a window opened after a
  // long task is taken for a pop-up by the browser, and the report would be written for nothing.
  const box = $("report-result");
  box.textContent = "";
  box.append(message);
  for (const item of links) {
    const link = document.createElement("a");
    link.href = url(item.url);
    link.target = "_blank";
    link.rel = "noopener";
    link.textContent = item.label;
    box.append(" · ", link);
  }
  // The progress window closed every dialog while the report was written: the dialog that
  // asked for it comes back with the answer in it.
  if (box.textContent) $("report-modal").classList.add("show");
}

/* The timeline's current chart as a PNG, with the caption the desktop writes under it: what was
   correlated, exactly or not, which window — and what the picture does not show. */
function timelineChart() {
  const payload = timelineState.payload;
  const hist = payload && payload.histogram;
  if (!hist) return null;
  const sources = payload.sources || [];
  const width = 900;
  const height = 240;
  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  const context = canvas.getContext("2d");
  context.fillStyle = "#ffffff";
  context.fillRect(0, 0, width, height);
  const { start, end } = timelineRange(hist);
  const totals = new Map();
  for (const [sourceIndex, bucket, count] of hist.rows) {
    if (timelineState.hidden.has(sourceIndex) || bucket < start || bucket > end) continue;
    if (!totals.has(bucket)) totals.set(bucket, []);
    totals.get(bucket).push([sourceIndex, count]);
  }
  const peak = Math.max(1, ...[...totals.values()].map((segments) => segments.reduce((sum, item) => sum + item[1], 0)));
  const span = end - start + 1;
  const bar = (width - 40) / span;
  for (const [bucket, segments] of totals) {
    let y = height - 30;
    for (const [sourceIndex, count] of segments) {
      const part = (count / peak) * (height - 60);
      context.fillStyle = TIMELINE_COLORS[sources.findIndex((item) => item.id === sourceIndex) % TIMELINE_COLORS.length] || "#2d9cdb";
      context.fillRect(20 + (bucket - start) * bar, y - part, Math.max(1, bar - 1), part);
      y -= part;
    }
  }
  context.fillStyle = "#444";
  context.font = "11px sans-serif";
  const [from, to] = bucketBounds(hist, start, end);
  context.fillText(`${instantLabel(from)} → ${instantLabel(to)}`, 20, height - 10);
  const kinds = { text: "Any text", user: "User", ip: "IP address", path: "Path", hash: "Hash" };
  let caption = "Visible view of the timeline, a snapshot after indexing. Correlation: "
    + (kinds[timelineState.kind] || "Any text") + " · " + (timelineState.text || "none");
  caption += " · " + ($("timeline-exact").checked ? "exact value" : "contains the text");
  if ($("timeline-bookmarks").checked) caption += " · bookmarks only";
  if ($("timeline-filters").checked) caption += " · the analyses' filters applied when the index was built";
  if (timelineState.start !== null && timelineState.end !== null) {
    caption += ` · ${instantLabel(timelineState.start)} — ${instantLabel(timelineState.end)}`;
  }
  caption += " · The tracks outside the visible view are not drawn in this picture.";
  return { png: canvas.toDataURL("image/png").split(",")[1], caption };
}

/* "Client and mission": who the case is for and the engagement; the client report reads them. */
const CLIENT_FIELDS = [["client", "name", "cm-name"], ["client", "reference", "cm-reference"],
  ["client", "sector", "cm-sector"], ["client", "contact", "cm-contact"],
  ["engagement", "contract", "cm-contract"], ["engagement", "lead", "cm-lead"],
  ["engagement", "start", "cm-start"], ["engagement", "end", "cm-end"], ["engagement", "notes", "cm-notes"]];

let clientDialogContext = null;

function dismissClientDialog() {
  clientDialogContext = null;
  $("client-modal").classList.remove("show");
}

function currentClientDialog(context) {
  return clientDialogContext === context && state.openCase?.id === context.caseId
    && caseOpenRevision === context.caseRevision;
}

async function openClientDialog() {
  const caseId = state.openCase?.id;
  if (!caseId) { say("Open a case first", true); return; }
  dismissClientDialog();
  const context = { caseId, caseRevision: caseOpenRevision, saving: false };
  clientDialogContext = context;
  try {
    const payload = await api(`/api/cases/${caseId}/client`);
    if (!currentClientDialog(context)) return;
    for (const [group, field, id] of CLIENT_FIELDS) $(id).value = (payload[group] || {})[field] || "";
    $("cm-result").textContent = "";
    $("client-save").disabled = false;
    $("client-modal").classList.add("show");
  } catch (error) {
    if (currentClientDialog(context)) say(error.message, true);
  }
}

async function saveClientDialog() {
  const context = clientDialogContext;
  if (!context || !currentClientDialog(context) || context.saving
      || !$("client-modal").classList.contains("show")) return;
  const body = { client: {}, engagement: {} };
  for (const [group, field, id] of CLIENT_FIELDS) body[group][field] = $(id).value;
  context.saving = true;
  $("client-save").disabled = true;
  try {
    await apiPut(`/api/cases/${context.caseId}/client`, body);
    if (!currentClientDialog(context)) return;
    closeModals();
    say("Client and mission saved");
  } catch (error) {
    if (!currentClientDialog(context)) return;
    $("cm-result").textContent = error.message;
    say(error.message, true);
  } finally {
    if (currentClientDialog(context)) {
      context.saving = false;
      $("client-save").disabled = false;
    }
  }
}

let clientPreview = null;
let clientPreviewRevision = 0;

function reportRedactions(value) {
  return value.split(/\r?\n/).map(line => line.trim()).filter(Boolean).map(line => {
    const separator = line.indexOf("=>");
    return separator < 0 ? { value: line } : {
      value: line.slice(0, separator).trim(), replacement: line.slice(separator + 2).trim(),
    };
  });
}

function clientReportOptions(template) {
  return {
    client: true, title: $("client-title").value, analyst: $("client-analyst").value,
    language: $("client-language").value,
    findings: $("client-findings").checked, coverage: $("client-coverage").checked,
    redactions: reportRedactions($("client-redactions").value),
    ...template,
  };
}

function resetClientPreview() {
  clientPreviewRevision++;
  clientPreview = null;
  const frame = $("client-preview-frame");
  frame.hidden = true;
  frame.removeAttribute("srcdoc");
  $("report-result").replaceChildren();
}

async function previewClientReport() {
  const id = state.openCase?.id;
  if (!id) { say("Open a case first", true); return; }
  const template = exportTemplateOptions("report-template", id);
  if (!template) return;
  const params = clientReportOptions(template);
  resetClientPreview();
  const revision = clientPreviewRevision;
  const button = $("client-preview-button");
  button.disabled = true;
  reportResult("Generating preview…");
  const current = () => clientPreviewRevision === revision && state.openCase?.id === id
    && $("report-modal").classList.contains("show");
  try {
    const response = await apiPost(`/api/cases/${id}/client-report`, { ...params, preview: true });
    if (!current()) return;
    clientPreview = { id, options: JSON.stringify(params), token: response.preview_token };
    const frame = $("client-preview-frame");
    frame.srcdoc = response.html;
    frame.hidden = false;
    reportResult(params.redactions.length
      ? `${response.replacements} replacement(s) in the preview. Review the report, then generate an export.`
      : "Preview ready.");
  } catch (error) {
    if (current()) reportResult(error.message);
  } finally {
    button.disabled = false;
  }
}

async function buildReport(asPdf, format = "") {
  const id = state.openCase?.id;
  if (!id) { say("Open a case first", true); return; }
  const template = exportTemplateOptions("report-template", id);
  if (!template) return;
  const caseRevision = caseOpenRevision, dismissal = modalDismissRevision;
  let task = {};
  const current = () => state.openCase?.id === id && caseOpenRevision === caseRevision &&
    modalDismissRevision === dismissal && (!task.operation || task.operation.foreground);
  const deliver = (message, links = [], error = false) => {
    if (current()) {
      reportResult(message, links);
      if (message) say(message, error);
    } else if (message || links.length) {
      rememberMessage(`${operationLabel(id)}: ${message}`, error, links);
    }
  };
  const client = $("report-type").value === "client";
  const params = client
    ? clientReportOptions(template)
    : { title: $("report-title").value || "Investigation report",
        description: $("report-description").value || "",
        bookmarks_only: $("report-bookmarks").value === "true",
        respect_filters: $("report-filters").checked,
        limit: Math.max(1, Math.min(10000, Number($("report-limit").value) || 2000)),
        live: liveView() };
  try {
    if (!client && $("report-selection").checked) {
      const selection = selectedIds();
      if (!selection.length) { reportResult("Select rows in the grid first."); say("Select rows in the grid first", true); return; }
      // DOM selection uses textual row keys. The report API requires exact
      // integer identifiers; never silently round an unrepresentable key.
      const ids = selection.map(Number);
      if (!ids.every((id, position) => Number.isSafeInteger(id) && id > 0 && String(id) === String(selection[position]))) {
        throw new Error("A selected row identifier is not representable. Refresh the selection.");
      }
      const recordedPath = currentAnalysis()?.recorded_path;
      if (!recordedPath) throw new Error("The source analysis identity is unavailable. Refresh the selection.");
      params.selected = { index: state.analysis, recorded_path: recordedPath, row_ids: ids };
      params.bookmarks_only = false;
    }
    if (!client && $("report-timeline").checked) {
      const chart = timelineChart();
      if (!chart) { reportResult("Build the timeline first: its chart is what the report would carry."); say("Build the timeline first", true); return; }
      params.timeline = chart;
    }
    if (client) {
      // The client report is one task: it reads the workspace, groups the
      // findings and writes the document, and the bar follows each step.
      const reviewed = clientPreview?.id === id && clientPreview.options === JSON.stringify(params);
      if (params.redactions.length && !reviewed) {
        await previewClientReport();
        return;
      }
      const options = reviewed ? { ...template, client: true, preview_token: clientPreview.token } : params;
      const payload = await runTask("report", { ...options, pdf: asPdf, format }, "Client report", id, task);
      if (!payload) return;
      const scope=payload.scope;
      const message=scope
        ? `Client report: ${scope.confirmed} cited observation(s), ${scope.actions_included} recorded action(s), ${scope.indicators_included} confirmed indicator(s)`+(scope.detector_summary_included?` · ${scope.detector_groups} detector groups (aggregate only)`:"")
        : `Client report: ${payload.findings} detection group(s), ${payload.actions} action(s), ${payload.indicators} indicator(s)`;
      deliver(message, [{ url: payload.url, label: `Open ${payload.name}` }]);
      return;
    }
    const payload = await runTask("report", params, asPdf ? "Report as PDF" : "Report", id, task);
    if (!payload) return;
    const empty = !payload.records
      ? " Nothing was selected: bookmark rows, or include every row, to fill the report." : "";
    if (!asPdf) {
      deliver(`Report: ${payload.records} finding(s).${empty}`,
        [{ url: payload.url, label: `Open ${payload.name}` }]);
      return;
    }
    task = {show: current()};
    const converted = await runTask("report", { ...template, pdf: true, name: payload.name },
      "Report as PDF", id, task);
    if (!converted) {
      deliver("PDF generation stopped; the HTML report was kept.", [{ url: payload.url, label: "HTML version" }]);
      return;
    }
    deliver(`Report as PDF: ${payload.records} finding(s).${empty}`,
      [{ url: converted.url, label: `Open ${converted.name}` }, { url: payload.url, label: "HTML version" }]);
  } catch (error) {
    deliver(error.message, [], true);
  }
}

async function act(name, node) {
  // A button inside a dialog belongs to that dialog: closing every modal first
  // used to make "Add a condition" dismiss the filter it was editing.
  if (!node || !node.closest(".dialog")) closeModals();
  if (["import-file", "import-folder", "disk-open", "memory-import"].includes(name)) {
    $("import-source-modal").classList.remove("show");
  }
  switch (name) {
    case "refresh-cases":
      if (driverCaseErased) {
        location.replace("/");
        break;
      }
      await loadCases();
      if (state.openCase && ($("tab-analyses").getAttribute("aria-selected") === "true" || memoryWorkspace.gridVisible())) await loadRows(true);
      break;
    case "close-case": closeCase(); break;
    case "reload-analysis":
      if (!state.openCase?.analyses.length) commandResult("Open an analysis to reload it");
      else if (await loadRows(true)) commandResult(`Analysis reloaded · ${currentAnalysis()?.label || "Grid"} · ${state.total} results`);
      break;
    case "export-csv":
      if (!state.openCase) { say("No case open", true); break; }
      exportRows({});
      break;
    case "export-groups":
      exportRows({ grouped: true });
      break;
    case "export-xlsx":
      if (!state.openCase) { say("No case open", true); break; }
      if (await exportRows({ format: "xlsx" })) say("Excel export: the same rows, as a workbook");
      break;
    case "import-evidence": openImportSourceChooser(); break;
    case "memory-import": memoryWorkspace.openAdd(); break;
    case "memory-import-recorded": {
      const selected = selectedCollectedFile();
      if (selected) memoryWorkspace.openAdd(selected.file.path);
      else say("Select an evidence file first", true);
      break;
    }
    case "import-file": openImportDialog(); break;
    case "import-folder": openImportDialog(true); break;
    case "import-view-file": await viewCollectedFile(); break;
    case "import-copy-unread": await copyUnprocessedFiles(); break;
    case "import-export-list": exportCollectedList(); break;
    case "import-park": await parkCollectedFile(); break;
    case "import-delete": await deleteCollectedFile(); break;
    case "analysis-layout":
      showTab("analyses");
      $("import-layout").focus();
      break;
    case "grid-go": openGridGo(); break;
    case "resume-investigation": await openInvestigationResume(); break;
    case "preview-choose": $(previewState.folder ? "folder-input" : "preview-input").click(); break;
    case "preview-path": await previewServerPath(); break;
    case "layout-export": exportLayout(); break;
    case "layout-import": $("layout-file").click(); break;
    case "timeline-duration": await timelineDuration(); break;
    case "timeline-open-row": await openSelectedTimelineRow(); break;
    case "timeline-tag-row": await tagSelectedTimelineRow(); break;
    case "timeline-bookmark-record": await toggleTimelineBookmark(); break;
    case "timeline-bookmark-note": editTimelineBookmarkNote(); break;
    case "timeline-clear-note":
      await writeTimelineBookmark(selectedTimelineEvidence(), "", "clear_note", "bookmark note cleared");
      break;
    case "timeline-copy-row": await copyTimelineEvidence(false); break;
    case "timeline-copy-cell": await copyTimelineEvidence(true); break;
    case "timeline-show-cell": {
      const record = selectedTimelineEvidence();
      if (record) showFullCell(TIMELINE_RECORD_COLUMNS[record.column], record.values[record.column]);
      break;
    }
    case "tl-zoom-in": timelineZoom(0.6); break;
    case "tl-zoom-out": timelineZoom(1.8); break;
    case "tl-fit": timelineFit(); break;
    case "tl-clear-range":
      timelineState.start = null;
      timelineState.end = null;
      await loadTimeline(true);
      break;
    case "tl-pan-left": timelinePan(-0.5); break;
    case "tl-pan-right": timelinePan(0.5); break;
    case "tl-back": timelineBack(); break;
    case "tl-isolate":
      // Clicking a chip hides one source, the way the desktop isolates one; this
      // brings them all back without rebuilding anything.
      timelineState.hidden.clear();
      $("timeline-lane").value = "";
      if (await loadTimeline(true)) say("Every source is shown again");
      break;
    case "preview-import": await confirmImport(); break;
    case "copy-value": await copyCellValue(); break;
    case "cell-note": await editCellNote(); break;
    case "search-value": await searchValueEverywhere(); break;
    case "correlate-value": await correlateValue(); break;
    case "filter-value": filterFromCell("eq"); break;
    case "exclude-value": filterFromCell("ne"); break;
    case "sort-asc": sortFromCell(false); break;
    case "sort-desc": sortFromCell(true); break;
    case "group-by-column": groupFromCell(); break;
    case "fit-column": fitColumnToContent(contextColumnIndex() + 1); break;
    case "column-first": {
      const column = contextColumnIndex();
      if (column !== null) {
        setColumnPosition(column, 0);
        $("gridbody").scrollLeft = 0;
      }
      break;
    }
    case "pin-active-left": pinActiveColumn("left"); break;
    case "pin-active-right": pinActiveColumn("right"); break;
    case "unpin-active-left": pinActiveColumn("left", false); break;
    case "unpin-active-right": pinActiveColumn("right", false); break;
    case "pin-column": pinFromCell("left"); break;
    case "graph-node-save": await saveGraphNode(); break;
    case "alert-context": await showAlertContext(state.analysis, selectedAlertRow(node)); break;
    case "alert-source": openSourceEvent(selectedAlertRow(node)); break;
    case "pin-column-right": pinFromCell("right"); break;
    case "hide-column": hideFromCell(); break;
    case "hide-case-column": await hideFromCell(true); break;
    case "wrap-cell": toggleGridContextWrap("cell"); break;
    case "wrap-column": toggleGridContextWrap("column"); break;
    case "unmark-selection": await markSelection(false); break;
    case "group-column": openCurrentGrouping(); break;
    case "row-height": openRowHeight(); break;
    case "coverage-open": await openCoverage(); break;
    case "detrules-open": await openDetectionRules(); break;
    case "details-toggle": toggleDetails(); break;
    case "reset-widths": resetWidths(); break;
    case "add-filter": await openAddFilter(); break;
    case "clear-filters": clearEveryFilter(); break;
    case "note-selection": await noteSelection("append"); break;
    case "note-replace": await noteSelection("replace"); break;
    case "filter-active-cell": filterFromCell("eq"); break;
    case "expression-andor": openExpressionDialog(); break;
    case "help-hayabusa-source":
      if (state.offline === false) window.open("https://github.com/Yamato-Security/hayabusa/tree/v4.3.1", "_blank", "noopener");
      say("Hayabusa 4.3.1 is the unmodified upstream release: its sources are published at github.com/Yamato-Security/hayabusa");
      break;
    case "reset-view": resetView(); break;
    case "expression-text": await openTextExpression(); break;
    case "show-timeline": showTab("timeline"); break;
    case "highlight-text": await openHighlight(); break;
    case "rowheight-apply": applyRowHeightPrefs(); break;
    case "derived-check": checkDerivedColumns(); break;
    case "session-save": saveSession(); break;
    case "session-open": openSessionFile(); break;
    case "graph-zoom-in": graphZoom(1.2); break;
    case "graph-zoom-out": graphZoom(1 / 1.2); break;
    case "graph-recentre": graphReset(); break;
    case "show-ioc": showTab("ioc"); break;
    case "show-hayabusa": showTab("hayabusa"); break;
    case "show-graph": showTab("graph"); break;
    case "detect-run": await runHayabusa(); break;
    case "export-annotations": await exportAnnotations(); break;
    case "export-portable": await exportPortable(node?.closest("#cases-view") ? state.selectedCase : state.openCase?.id); break;
    case "import-portable":
      if (CASE_PREFIX) say("Import a portable case from the case library in standalone Host.", true);
      else $("package-input").click();
      break;
    case "show-imports": showTab("imports"); break;
    case "stop-query": stopQuery(); break;
    case "ioc-export-matches": exportIocMatches(); break;
    case "ioc-export-summary": exportIocSummary(); break;
    case "case-autosave": showHelp("autosave"); break;
    case "cases-list": showTab("cases"); break;
    case "profiles-plugins": await openCompatibility(); break;
    case "legend": showHelp("legend"); break;
    case "workspace-guide": showHelp("workspace"); break;
    case "mark-selection": await markSelection(true); break;
    case "integrity": await openIntegrity(); break;
    case "next-tab": stepAnalysis(1); break;
    case "previous-tab": stepAnalysis(-1); break;
    case "expand-groups": expandEveryGroup(); break;
    case "collapse-groups": collapseEveryGroup(); break;
    case "help-coverage": showHelp("coverage"); break;
    case "help-ioc": showHelp("ioc"); break;
    case "help-timeline": showHelp("timeline"); break;
    case "help-licenses": showHelp("licenses"); break;
    case "global-search": openReviewSearch("case"); break;
    case "global-run": await runGlobalSearch(); break;
    case "new-case": openCaseDialog("create"); break;
    case "import-directory-open": {
      const selected = selectedCollectedFile();
      const keys = selected ? [selected.collection.name] : importState.collections.map(collection => collection.name);
      if (state.openCase && keys.length) importDirectory.open(state.openCase.id, keys);
      break;
    }
    case "open-selected-case":
      if (state.selectedCase) await openCase(state.selectedCase);
      else say("Select a case first", true);
      break;
    case "rename-case": openCaseDialog("rename"); break;
    case "archive-case": await toggleArchive(); break;
    case "free-space": await freeCaseSpace(); break;
    case "restore-case": await restoreCaseFromArchive(); break;
    case "case-save": await saveCase(); break;
    case "case-confirm": await confirmCaseDialog(); break;
    case "action-save": await saveActionEditor(); break;
    case "destroy-case": openDestroyDialog(); break;
    case "destroy-run": await runDestroy(); break;
    case "report":
      resetExportTemplate("report-template", state.openCase?.id);
      resetClientPreview();
      $("report-modal").classList.add("show");
      break;
    case "report-build": await buildReport(false); break;
    case "report-build-pdf": await buildReport(true); break;
    case "report-build-word": await buildReport(false, "docx"); break;
    case "report-drafts": await openReportDrafts(); break;
    case "columns": openColumnManager(); break;
    case "preferences": await openPreferences(); break;
    case "filter-history": await filterHistory.open(); break;
    case "expr-apply": applyExpression(); break;
    case "expr-clear":
      state.expression = null;
      $("expr-root").innerHTML = "";
      $("expr-root").appendChild(exprGroupNode({ logic: "and", children: [] }, 0));
      loadRows(true);
      say("Advanced filter cleared");
      break;
    case "views": await openViewsDialog(); break;
    case "view-save": await saveCurrentView(); break;
    case "rules": openRulesDialog(); break;
    case "date-filter": await openDateFilter(); break;
    case "summaries": openSummaries(); break;
    case "sort-priority": openSortPriority(); break;
    case "palette": openPalette(); break;
    case "feature-directory": window.featureHelp.open(); break;
    case "shortcuts": keyboardShortcuts.open(); break;
    case "messages": openMessages(); break;
    case "open-analyses": await openAnalysesDialog(); break;
    case "tracking-open": closeModals(); showTab("actions"); showWorkspaceSub("tracking"); break;
    case "track-bookmarks": await importGridBookmarks(); break;
    case "track-row": await openTaggedRow(); break;
    case "track-indicator": await useGridIndicator(true); break;
    case "hunt-ip": await useGridIndicator(false); break;
    case "disk-open": openDiskDialog(); break;
    case "disk-explorer": await openDiskExplorer(); break;
    case "profile-apply": await applyDetectedProfile(); break;
    case "case-information": await caseInformation.open(targetCase()); break;
    case "case-information-save": await caseInformation.save(); break;
    case "case-history": await openCaseHistory(node?.closest("#cases-view") ? state.selectedCase : state.openCase?.id); break;
    case "rule-add": await addRule(); break;
    case "pivot": await runPivot(); break;
    case "select-entire-row":
      if (contextRow?.isConnected) {
        contextCell = null;
        window.getSelection()?.removeAllRanges();
        $("analysis-view").focus({ preventScroll: true });
        await selectRow(contextRow, {});
      }
      break;
    case "copy-row": await copySelectedRows(); break;
    case "copy-cells": await copySelectedCells(); break;
    case "cell-json": showCellJson(); break;
    case "rule-from-cell": await ruleFromCell(); break;
    case "copy-row-link": {
      const row = contextRow?.dataset.row;
      if (row) await openSourceRow(state.analysis, row, true);
      else say("Choose an evidence row first", true);
      break;
    }
    case "cell-copy": await navigator.clipboard.writeText($("cell-full").value).then(() => say("Cell copied")); break;
    case "derived": openDerivedDialog(); break;
    case "derived-add": await addDerived(); break;
    case "hide-empty-columns": await hideEmptyColumns(); break;
    case "hide-grid-empty-columns":
    case "show-grid-empty-columns": await hideEmptyColumns("grid", name === "hide-grid-empty-columns"); break;
    case "hide-case-empty-columns":
    case "show-case-empty-columns": await hideEmptyColumns("case", name === "hide-case-empty-columns"); break;
    case "inherit-case-empty-columns": await hideEmptyColumns("inherit"); break;
    case "columns-reset": resetHiddenColumns(); renderGrid(); openColumnManager(); saveLayoutSoon(); break;
    case "group-apply": applyGrouping(); break;
    case "group-remove":
      clearGrouping();
      say("Grouping removed");
      break;
    case "group-none":
      clearGrouping();
      break;
    case "display-settings": $("settings-modal").classList.add("show"); break;
    case "settings-close": closeModals(); break;
    case "ask-ok": answerAsk($("ask-input").value); break;
    case "ask-skip": answerAsk({ skip: true }); break;
    case "ask-cancel": answerAsk(null); break;
    case "compat-open": await openCompatibility(); break;
    case "compat-reload": await loadCompatibility(); break;
    case "plugin-install": $("plugin-input").click(); break;
    case "profile-create": await createProfileFromAnalysis(); break;
    case "about":
      $("about-text").textContent =
        `Kogarasu Host ${$("version").textContent.replace("Kogarasu ", "")} — the same core as the Windows edition, ` +
        "served over HTTP. The palette, the density and the grid behaviour are carried over from the desktop window. " +
        (state.offline
          ? "Offline mode: external update checks, feedback sending and connected rewriting are disabled."
          : "Case data stays on this machine unless an optional inference service is configured. Feedback sends only what you enter and only when you choose Send. The release check is optional.");
      $("about-modal").classList.add("show");
      break;
    case "about-close": closeModals(); break;
    case "feedback-open":
      await openFeedback();
      break;
    case "feedback-close": closeModals(); break;
    case "feedback-form-close": closeModals(); break;
    case "feedback-send": await sendFeedback(); break;
    case "toggle-artifacts":
      changeDock("tree", $("artifacts").hidden ? copyPrefs.tree : "hidden");
      break;
    default: break;
  }
}

/* ---------- boot ---------- */

/* A newer release? The service has already asked the registry (and cached the answer);
   this only decides whether to show the band. It never blocks, never retries in a loop,
   and a dismissed version stays dismissed. */
async function checkForUpdate() {
  try {
    const info = await api("/api/version");
    if (!info || !info.available) return;
    if (browserPreferences.getItem("fb-update-dismissed") === info.latest) return;
    const commands = info.command || [];
    $("update-text").textContent = `Kogarasu ${info.latest} is available — you run ${info.current}.`;
    $("update-command").textContent = commands[0] || "";
    $("update-command").title = info.note || "";
    $("update-copy").onclick = async () => {
      try { await navigator.clipboard.writeText(commands.join("\n")); say("Update command copied"); }
      catch (_) { say(commands.join(" · ")); }
    };
    $("update-link").onclick = () => { if (info.url) window.open(info.url, "_blank", "noreferrer"); };
    $("update-dismiss").onclick = () => {
      browserPreferences.setItem("fb-update-dismissed", info.latest);
      $("update-bar").hidden = true;
    };
    $("update-bar").hidden = false;
  } catch (_) { /* a comfort, not a dependency: the page works without the answer */ }
}

async function boot() {
  loadCopyPrefs();
  loadTreeMode();
  applyDetailsPosition();
  applyTreePosition();
  loadPalette();
  applyScale();
  applyRowHeight();
  populateRuleOperators();
  wire();
  await showFeedbackWelcome();
  loadHostOptions();
  try {
    const health = await api("/health");
    state.offline = health.offline === true;
    $("version").textContent = `Kogarasu ${health.version} · Host${state.offline ? " · Offline" : ""}`;
  } catch (_) { /* the version is cosmetic */ }
  await loadCases();
  // A first start can be slow (a case container is starting): do not take the analyst
  // back from the tab they already chose while the list was loading.
  const linkedCase = CASE_PREFIX.slice("/case/".length);
  window.addEventListener("hashchange", openEvidenceFragment);
  if (location.hash.startsWith("#evidence=")) await openEvidenceFragment();
  if (!tabChosen && state.cases.some((item) => item.id === linkedCase)) {
    await openCase(linkedCase, null, false, undefined, false, null, true);
  }
  if (!tabChosen) showTab(state.cases.length === 1 ? "analyses" : "cases");
  tabChosen = false;
  if (!state.openCase) {
    showCaseStart();
    $("tree").innerHTML = '<div class="empty">No case open.</div>';
  }
  if (!state.offline) checkForUpdate();
}

document.addEventListener("DOMContentLoaded", boot);
