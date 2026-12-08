/* Client report drafts are edited inside a scriptless, same-origin frame. */
"use strict";

const DRAFT_EDITOR_STYLE = `
html{background:#e8ecf1;color:#202936;min-height:100%;overflow:auto}
body{box-sizing:border-box;max-width:794px;min-height:95vh;margin:16px auto 24px;padding:48px 56px;background:#fff;box-shadow:0 2px 12px #25354a26;border:1px solid #d5dce5;font:15px/1.53 Arial,sans-serif;overflow-wrap:anywhere;outline:none}
h1,h2,h3,h4{color:#314763;line-height:1.2}
h1{font-size:2em}h2{font-size:1.5em}h3{font-size:1.2em}
.cover{padding:42px 0 30px;border-bottom:1px solid #d5dce5}
.cover>p{font-size:1.25em}.cover>.confidential{font-size:.77em;letter-spacing:.08em;color:#53657c}
.page-break{height:16px;border-top:1px dashed #d5dce5;margin:22px 0}
blockquote{border-inline-start:3px solid #9aacc3;margin-inline:0;padding-inline:14px;color:#40546e}
table{width:100%;border-collapse:collapse;table-layout:fixed;margin:14px 0}
td,th{border:1px solid #bdc9d6;padding:6px;vertical-align:top;overflow-wrap:anywhere}
th{background:#eef2f8;text-align:start}a{color:#165994}
@media(max-width:850px){body{margin:12px auto;width:calc(100% - 24px);padding:clamp(16px,7vw,72px);min-height:90vh}}
`;
const DRAFT_FRAME_POLICY = `<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">`;
const DRAFT_HEADINGS = "h1,h2,h3,h4,h5,h6";
const DRAFT_PASTE_TAGS = new Set(("p div span h1 h2 h3 h4 h5 h6 blockquote br hr b strong i em u s strike sub sup a ul ol li table thead tbody tfoot tr td th").split(" "));
const DRAFT_PASTE_STYLES = ["color", "background-color", "font-family", "font-size", "font-weight",
  "font-style", "text-decoration", "text-align", "vertical-align", "margin-left"];
let reportDraftWorkspace = null;
let draftFrameRevision = 0;
let draftExportGeneration = 0;

const draftFrame = () => $("draft-editor");
const draftDocument = () => draftFrame().contentDocument;
const draftActive = workspace => reportDraftWorkspace === workspace && state.openCase?.id === workspace.caseId;

function draftPath(workspace, id) {
  const base = `/api/cases/${workspace.caseId}/report-drafts`;
  return id ? `${base}/${encodeURIComponent(id)}` : base;
}

function draftStatus(message, failed = false) {
  const box = $("draft-status");
  box.textContent = message;
  box.classList.toggle("err", failed);
  reportStudio.sync();
}

function showDraftControls(workspace) {
  const open = Boolean(workspace.current && workspace.ready);
  const editing = open && !workspace.switching;
  for (const id of ["draft-title", "draft-preview", "draft-open-export", "draft-formatting", "draft-zoom",
    "draft-section-search", "draft-full-document", "draft-add-section"]) {
    $(id).disabled = !editing;
  }
  $("draft-section-bar").hidden = !open;
  if (open) draftDocument().body.contentEditable = editing ? "true" : "false";
  $("draft-save").disabled = !editing || Boolean(workspace.saving) || workspace.conflict;
  $("draft-new").disabled = workspace.switching;
  $("draft-reload").hidden = !workspace.conflict;
  $("draft-copy").hidden = !workspace.conflict;
  if (!editing) {
    $("draft-table-tools").hidden = true;
    setDraftPanel("draft-table-insert", "draft-insert-table", false);
  }
  if (!open) $("draft-word-count").textContent = "";
  updateDraftSectionControls(workspace);
  reportStudio.sync(workspace);
}

function showDraftNavigation(open) {
  $("draft-navigation").classList.toggle("expanded", open);
  $("draft-navigation-toggle").setAttribute("aria-expanded", String(open));
}

function renderDraftList(workspace) {
  const target = $("draft-list");
  target.replaceChildren();
  if (!workspace.drafts.length) {
    const empty = document.createElement("p");
    empty.className = "note";
    empty.textContent = "No drafts yet.";
    target.append(empty);
  }
  for (const draft of workspace.drafts) {
    const button = document.createElement("button");
    button.type = "button";
    const label=document.createElement("span");label.className="draft-card-title";label.textContent=draft.title;
    const meta=document.createElement("span");meta.className="draft-card-meta";
    meta.textContent=`Revision ${draft.revision} · ${draft.language==="fr"?"FR":"EN"}`;
    button.append(label,meta);
    button.setAttribute("aria-label",draft.title);
    button.title = draft.title;
    button.dataset.draft = draft.id;
    if (draft.id === workspace.current?.id) button.setAttribute("aria-current", "true");
    target.append(button);
  }
}

function rememberReportDraft(workspace, draft) {
  const { id, title, language, revision, updated } = draft;
  workspace.drafts = [{ id, title, language, revision, updated }, ...workspace.drafts.filter(item => item.id !== id)];
  renderDraftList(workspace);
}

async function openReportDrafts() {
  const caseId = state.openCase?.id;
  if (!caseId) { say("Open a case first", true); return; }
  const carriedOptions = $("report-modal").classList.contains("show") && $("report-type").value === "client"
    ? clientReportOptions({}) : null;
  $("report-modal").classList.remove("show");
  $("report-drafts-modal").classList.add("show");
  if (reportDraftWorkspace?.caseId === caseId && reportDraftWorkspace.dirty) {
    showDraftControls(reportDraftWorkspace);
    return;
  }
  const workspace = { caseId, drafts: [], version: 0, carriedOptions,
    redactions: carriedOptions ? $("client-redactions").value : "" };
  reportDraftWorkspace = workspace;
  draftFrame().hidden = true;
  draftFrame().removeAttribute("srcdoc");
  $("draft-empty").hidden = false;
  $("draft-title").value = "";
  $("draft-title").removeAttribute("aria-invalid");
  $("draft-section-search").value = "";
  $("draft-outline").replaceChildren();
  setDraftPanel("draft-find", "draft-open-find", false);
  setDraftPanel("draft-table-insert", "draft-insert-table", false);
  showDraftNavigation(true);
  reportStudio.reset(workspace);
  renderDraftList(workspace);
  showDraftControls(workspace);
  draftStatus("Loading drafts…");
  try {
    const result = await api(draftPath(workspace));
    if (!draftActive(workspace)) return;
    workspace.drafts = result.drafts || [];
    renderDraftList(workspace);
    draftStatus((result.warnings || []).join(" · "), Boolean(result.warnings?.length));
  } catch (error) {
    if (draftActive(workspace)) draftStatus(error.message, true);
  }
}

async function closeReportDrafts() {
  const workspace = reportDraftWorkspace;
  if (!workspace || workspace.switching || !await flushReportDraft(workspace)) return;
  $("report-drafts-modal").classList.remove("show");
}

async function selectReportDraft(id, discard = false) {
  const workspace = reportDraftWorkspace;
  if (!workspace || workspace.switching || (!discard && workspace.current?.id === id)) return;
  workspace.switching = true;
  showDraftControls(workspace);
  try {
    if (!discard && !await flushReportDraft(workspace)) return;
    draftStatus("Opening draft…");
    const draft = await api(draftPath(workspace, id));
    if (draftActive(workspace)) mountReportDraft(workspace, draft);
  } catch (error) {
    if (draftActive(workspace)) draftStatus(error.message, true);
  } finally {
    workspace.switching = false;
    if (draftActive(workspace)) showDraftControls(workspace);
  }
}

function mountReportDraft(workspace, draft) {
  clearTimeout(workspace.timer);
  clearTimeout(workspace.outlineTimer);
  Object.assign(workspace, {
    current: draft, ready: false, dirty: false, conflict: false, reviewed: "", confirmedPreview: "", selection: null, countVersion: null, titleBeforeEdit: draft.title,
  });
  $("draft-title").value = draft.title;
  $("draft-title").removeAttribute("aria-invalid");
  $("draft-section-search").value = "";
  $("draft-empty").hidden = true;
  rememberReportDraft(workspace, draft);
  showDraftControls(workspace);
  const marker = String(++draftFrameRevision);
  const frame = draftFrame();
  frame.hidden = false;
  frame.onload = () => {
    const doc = frame.contentDocument;
    if (!draftActive(workspace) || doc?.documentElement?.dataset.draftEditor !== marker) return;
    frame.onload = null;
    // Keep both sides of a focused section as DOM nodes. Switching sections moves
    // them intact, including old drafts with tables, links or no headings at all.
    workspace.before = doc.createElement("div");
    workspace.after = doc.createElement("div");
    workspace.heading = null;
    doc.body.contentEditable = "true";
    doc.body.spellcheck = true;
    doc.body.setAttribute("aria-label", "Report text");
    doc.execCommand("defaultParagraphSeparator", false, "p");
    doc.execCommand("styleWithCSS", false, true);
    doc.addEventListener("input", () => noteDraftChange(workspace));
    doc.addEventListener("selectionchange", () => trackDraftSelection(workspace));
    doc.addEventListener("keydown", event => {
      if (event.key === "Tab" && !event.ctrlKey && !event.metaKey && !event.altKey) {
        const cell = selectionElement(doc.getSelection())?.closest("td,th");
        if (cell) {
          const row = cell.parentElement, table = cell.closest("table");
          const adjacentRow = table.rows[row.rowIndex + (event.shiftKey ? -1 : 1)];
          const adjacent = event.shiftKey
            ? cell.previousElementSibling || adjacentRow?.lastElementChild
            : cell.nextElementSibling || adjacentRow?.firstElementChild;
          if (adjacent) {
            event.preventDefault();
            placeDraftCaret(adjacent);
            return;
          }
        }
      }
      handleDraftShortcut(event);
    });
    doc.addEventListener("paste", pasteIntoDraft);
    doc.addEventListener("click", event => {
      if (event.target.closest?.("a")) event.preventDefault();
    });
    doc.addEventListener("drop", event => {
      if (event.dataTransfer?.files.length || event.dataTransfer?.types.includes("text/uri-list")) event.preventDefault();
    });
    workspace.ready = true;
    showDraftNavigation(false);
    showDraftControls(workspace);
    applyDraftZoom();
    refreshDraftOutline();
    draftStatus(`Saved · Revision ${draft.revision}`);
  };
  frame.srcdoc = `<!doctype html><html data-draft-editor="${marker}" lang="${draft.language === "fr" ? "fr" : "en"}"><head><meta charset="utf-8">${DRAFT_FRAME_POLICY}<style>${DRAFT_EDITOR_STYLE}</style></head><body>${draft.body}</body></html>`;
}

function openDraftCreation() {
  const workspace = reportDraftWorkspace;
  if (!workspace || workspace.switching) return;
  $("draft-create-form").reset();
  if (workspace.carriedOptions) {
    const options = workspace.carriedOptions;
    $("draft-create-title").value = options.title;
    $("draft-create-analyst").value = options.analyst;
    $("draft-create-language").value = options.language;
    $("draft-create-findings").checked = options.findings;
    $("draft-create-coverage").checked = options.coverage;
  }
  $("draft-create-status").textContent = "";
  reportStudio.beginCreation();
  $("draft-create-modal").classList.add("show");
}

async function createReportDraft(event) {
  event.preventDefault();
  const workspace = reportDraftWorkspace;
  if (!workspace || workspace.switching) return;
  const previewToken=reportStudio.token(workspace);
  if(!previewToken){await reportStudio.reviewCaseData();return;}
  workspace.switching = true;
  showDraftControls(workspace);
  const button = $("draft-create-submit");
  const status = $("draft-create-status");
  button.disabled = true;
  try {
    if (!await flushReportDraft(workspace)) {
      status.textContent = "Resolve the open draft’s unsaved changes before creating another draft.";
      return;
    }
    status.textContent = "Building the draft from this case…";
    const draft = await apiPost(draftPath(workspace), { preview_token:previewToken });
    if (!draftActive(workspace)) return;
    $("draft-create-modal").classList.remove("show");
    mountReportDraft(workspace, draft);
    reportStudio.stage(2);
  } catch (error) {
    if (draftActive(workspace)) status.textContent = error.message;
  } finally {
    workspace.switching = false;
    button.disabled = false;
    if (draftActive(workspace)) showDraftControls(workspace);
  }
}

function scheduleDraftSave(workspace) {
  clearTimeout(workspace.timer);
  if (workspace.dirty && !workspace.conflict && $("draft-autosave").checked) {
    workspace.timer = setTimeout(() => saveReportDraft(workspace), 1400);
  }
}

function noteDraftChange(workspace) {
  if (!draftActive(workspace) || !workspace.ready) return;
  workspace.version++;
  workspace.dirty = true;
  clearDraftPreview();
  draftStatus(workspace.conflict ? "These edits are unsaved. A newer revision is available." : "Unsaved changes", workspace.conflict);
  clearTimeout(workspace.outlineTimer);
  workspace.outlineTimer = setTimeout(() => {
    if (draftActive(workspace)) refreshDraftOutline();
  }, 140);
  scheduleDraftSave(workspace);
}

function draftConflict(workspace, message) {
  workspace.conflict = true;
  clearTimeout(workspace.timer);
  showDraftControls(workspace);
  draftStatus(message || "A newer revision is available. Your edits are still open.", true);
}

async function saveReportDraft(workspace = reportDraftWorkspace) {
  if (!workspace || !draftActive(workspace) || !workspace.current || !workspace.ready) return true;
  clearTimeout(workspace.timer);
  if (workspace.saving) {
    const saved = await workspace.saving;
    return saved && saveReportDraft(workspace);
  }
  if (!workspace.dirty) return true;
  if (workspace.conflict) return false;
  const version = workspace.version;
  const previous = workspace.current;
  const title = $("draft-title").value.trim();
  if (!title) {
    $("draft-title").setAttribute("aria-invalid", "true");
    draftStatus("Enter a report title to save your changes.", true);
    return false;
  }
  const body = reportDraftBody(workspace);
  draftStatus("Saving…");
  workspace.saving = (async () => {
    try {
      const response = await fetch(url(draftPath(workspace, previous.id)), {
        method: "PUT",
        headers: { "Content-Type": "application/json", "Prefer": "return=minimal" },
        body: JSON.stringify({ revision: previous.revision, title, body }),
      });
      const result = await response.json().catch(() => ({}));
      if (!draftActive(workspace)) return false;
      if (response.status === 409) {
        draftConflict(workspace, result.detail);
        return false;
      }
      if (!response.ok) throw new Error(result.detail || response.statusText);
      workspace.current = { ...previous, ...result, body };
      workspace.dirty = workspace.version !== version;
      if (!workspace.dirty) $("draft-title").value = result.title;
      rememberReportDraft(workspace, result);
      draftStatus(workspace.dirty ? "Unsaved changes" : `Saved · Revision ${result.revision}`);
      if (workspace.dirty) scheduleDraftSave(workspace);
      return true;
    } catch (error) {
      if (draftActive(workspace)) draftStatus(`Draft could not be saved. ${error.message}`, true);
      return false;
    } finally {
      workspace.saving = null;
      if (draftActive(workspace)) showDraftControls(workspace);
    }
  })();
  showDraftControls(workspace);
  return workspace.saving;
}

async function flushReportDraft(workspace) {
  while (workspace?.dirty && workspace.ready && draftActive(workspace)) {
    if (!await saveReportDraft(workspace)) return false;
  }
  return !workspace || draftActive(workspace);
}

function reportDraftBody(workspace) {
  return workspace.before.innerHTML + draftDocument().body.innerHTML + workspace.after.innerHTML;
}

function selectionElement(selection) {
  const node = selection?.anchorNode;
  return node?.nodeType === Node.ELEMENT_NODE ? node : node?.parentElement;
}

function trackDraftSelection(workspace) {
  if (!draftActive(workspace) || !workspace.ready) return;
  const doc = draftDocument();
  const selection = doc.getSelection();
  if (!selection?.rangeCount || !doc.body.contains(selection.anchorNode)) return;
  workspace.selection = selection.getRangeAt(0).cloneRange();
  const element = selectionElement(selection);
  const cell = element?.closest("td,th");
  $("draft-table-tools").hidden = !cell;
  if (cell) {
    $("draft-table-position").textContent = `Row ${cell.parentElement.rowIndex + 1} · Column ${cell.cellIndex + 1}`;
  }
  const block = element?.closest(DRAFT_HEADINGS + ",p,blockquote");
  const style = block?.localName;
  $("draft-paragraph-style").value = ["h1", "h2", "h3", "h4", "blockquote"].includes(style) ? style : "p";
  for (const button of $("draft-formatting").querySelectorAll("[aria-pressed][data-draft-command]")) {
    button.setAttribute("aria-pressed", String(doc.queryCommandState(button.dataset.draftCommand)));
  }
  $("draft-align").value = ["justifyCenter", "justifyRight", "justifyFull"].find(command =>
    doc.queryCommandState(command)) || "justifyLeft";
}

function focusDraftSelection(workspace) {
  const doc = draftDocument();
  if (!doc?.body) return null;
  const selection = doc.getSelection();
  const live = selection.rangeCount ? selection.getRangeAt(0) : null;
  const range = live && doc.body.contains(live.commonAncestorContainer) ? live.cloneRange() : workspace.selection;
  doc.body.focus({ preventScroll: true });
  if (range && doc.body.contains(range.commonAncestorContainer)) {
    selection.removeAllRanges();
    selection.addRange(range);
  }
  return doc;
}

function runDraftCommand(command, value = null) {
  const workspace = reportDraftWorkspace;
  if (!workspace?.ready) return;
  const doc = focusDraftSelection(workspace);
  if (!doc) return;
  const version = workspace.version;
  if (doc.execCommand(command, false, value) && workspace.version === version) {
    noteDraftChange(workspace);
  }
  trackDraftSelection(workspace);
}

function placeDraftCaret(node, atEnd = false) {
  const doc = draftDocument();
  doc.body.focus({ preventScroll: true });
  const range = doc.createRange();
  range.selectNodeContents(node);
  range.collapse(!atEnd);
  const selection = doc.getSelection();
  selection.removeAllRanges();
  selection.addRange(range);
  trackDraftSelection(reportDraftWorkspace);
}

function takeDraftContents(node) {
  const range = node.ownerDocument.createRange();
  range.selectNodeContents(node);
  return range.extractContents();
}

function focusDraftSection(heading = null) {
  const workspace = reportDraftWorkspace, doc = draftDocument();
  if (!workspace?.ready || workspace.switching) return;
  doc.body.prepend(takeDraftContents(workspace.before));
  doc.body.append(takeDraftContents(workspace.after));
  workspace.heading = heading;
  showDraftNavigation(false);
  if (heading && doc.body.contains(heading)) {
    let first = heading;
    while (first.parentElement !== doc.body) first = first.parentElement;
    // A major section contains its subsections. A cover or nested legacy block is atomic.
    let next = first.nextElementSibling;
    if (first === heading) {
      const level = Number(heading.localName[1]);
      while (next && !(next.matches(DRAFT_HEADINGS) && Number(next.localName[1]) <= level)) {
        next = next.nextElementSibling;
      }
    }
    const before = doc.createRange();
    before.setStart(doc.body, 0);
    before.setEndBefore(first);
    workspace.before.append(before.extractContents());
    if (next) {
      const after = doc.createRange();
      after.setStartBefore(next);
      after.setEnd(doc.body, doc.body.childNodes.length);
      workspace.after.append(after.extractContents());
    }
  }
  workspace.selection = null;
  $("draft-table-tools").hidden = true;
  if (heading) placeDraftCaret(heading);
  doc.scrollingElement.scrollTop = 0;
  refreshDraftOutline();
}

function draftSectionStructure(workspace) {
  const doc=draftDocument(),heading=workspace?.heading;
  if(!workspace?.ready||workspace.switching||!heading||heading.parentElement!==doc?.body||!/^h[2-6]$/.test(heading.localName))return null;
  const nodes=[...workspace.before.childNodes,...doc.body.childNodes,...workspace.after.childNodes];
  const start=nodes.indexOf(heading),level=Number(heading.localName[1]);
  if(start<0)return null;
  const boundary=node=>node.nodeType===Node.ELEMENT_NODE&&node.matches(DRAFT_HEADINGS)&&Number(node.localName[1])<=level;
  let previous=start-1;
  while(previous>=0&&!boundary(nodes[previous]))previous--;
  let next=start+1;
  while(next<nodes.length&&!boundary(nodes[next]))next++;
  let afterNext=next+1;
  while(afterNext<nodes.length&&!boundary(nodes[afterNext]))afterNext++;
  return {
    heading, block:nodes.slice(start,next),
    earlier:previous>=0&&nodes[previous].localName===heading.localName?nodes[previous]:null,
    later:next<nodes.length&&nodes[next].localName===heading.localName,
    afterLater: nodes[afterNext]||null
  };
}

function updateDraftSectionControls(workspace=reportDraftWorkspace) {
  const shape=draftSectionStructure(workspace);
  $("draft-section-up").disabled=!shape?.earlier;
  $("draft-section-down").disabled=!shape?.later;
}

function moveDraftSection(direction) {
  const workspace=reportDraftWorkspace,shape=draftSectionStructure(workspace);
  if(!shape||(direction<0?!shape.earlier:!shape.later))return;
  const doc=draftDocument();
  focusDraftSection();
  const block=doc.createDocumentFragment();
  block.append(...shape.block);
  doc.body.insertBefore(block,direction<0?shape.earlier:shape.afterLater);
  noteDraftChange(workspace);
  focusDraftSection(shape.heading);
}

function insertDraftPageBreak() {
  const workspace=reportDraftWorkspace,doc=focusDraftSelection(workspace);
  if(!doc?.body)return;
  if(selectionElement(doc.getSelection())?.closest("table")){
    draftStatus("Insert a page break between paragraphs, outside the table.",true);
    return;
  }
  runDraftCommand("insertHTML",'<div class="page-break"></div><p><br></p>');
}

function refreshDraftOutline() {
  const workspace = reportDraftWorkspace, doc = draftDocument();
  if (!workspace?.ready || !doc?.body) return;
  const outline = $("draft-outline");
  const parts = [workspace.before, doc.body, workspace.after];
  const headings = parts.flatMap(part => [...part.querySelectorAll(DRAFT_HEADINGS)])
    .filter(node => node.textContent.trim());
  const term = $("draft-section-search").value.trim().toLowerCase();
  const buttons = [];
  for (const heading of headings) {
    const title = heading.textContent.trim();
    if (term && !title.toLowerCase().includes(term)) continue;
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = button.title = title;
    if (heading === workspace.heading) button.setAttribute("aria-current", "true");
    button.style.paddingInlineStart = `${6 + 8 * Math.max(0, Number(heading.localName[1]) - 2)}px`;
    button.addEventListener("click", () => focusDraftSection(heading));
    buttons.push(button);
  }
  if (!buttons.length) {
    const message = document.createElement("p");
    message.className = "note";
    message.textContent = term ? "No matching sections." : "Use a heading to mark a section.";
    buttons.push(message);
  }
  outline.replaceChildren(...buttons);
  updateDraftSectionControls(workspace);
  reportStudio.sync(workspace);
  $("draft-current-section").textContent = workspace.heading?.textContent.trim() || "Full document";
  $("draft-find").querySelector("label").textContent = workspace.heading ? "Find in section" : "Find in draft";
  $("draft-full-document").setAttribute("aria-pressed", String(!workspace.heading));
  // Count the editable view only. Hidden evidence tables can span thousands of rows.
  if (workspace.countVersion !== workspace.version || workspace.countHeading !== workspace.heading) {
    const text = doc.body.innerText;
    const tokens = /\S+/g;
    let words = 0;
    while (tokens.test(text)) words++;
    $("draft-word-count").textContent = `${words.toLocaleString()} ${words === 1 ? "word" : "words"}${workspace.heading ? " in section" : ""}`;
    workspace.countVersion = workspace.version;
    workspace.countHeading = workspace.heading;
  }
}

async function addDraftSection() {
  const workspace = reportDraftWorkspace;
  if (!workspace?.ready) return;
  const value = await ask({ title: "Add report section", label: "Section heading" });
  if (value === null || !draftActive(workspace)) return;
  const label = value.trim();
  if (!label || label.length > 240) {
    draftStatus("Enter a section heading between 1 and 240 characters.", true);
    return;
  }
  focusDraftSection();
  const doc = draftDocument();
  const heading = doc.createElement("h2"), paragraph = doc.createElement("p");
  heading.textContent = label;
  paragraph.append(doc.createElement("br"));
  doc.body.append(heading, paragraph);
  noteDraftChange(workspace);
  focusDraftSection(heading);
  placeDraftCaret(paragraph);
}

function applyDraftZoom() {
  const doc = draftDocument();
  if (doc?.documentElement) doc.documentElement.style.zoom = $("draft-zoom").value;
}

function setDraftPanel(panel, button, open) {
  $(panel).hidden = !open;
  $(button).setAttribute("aria-expanded", String(open));
}

function showDraftFind() {
  setDraftPanel("draft-find", "draft-open-find", true);
  $("draft-find-text").focus();
  $("draft-find-text").select();
}

function findInDraft(backwards = false) {
  const term = $("draft-find-text").value;
  if (!term) return;
  const found = draftFrame().contentWindow.find(term, false, backwards, true, false, false, false);
  $("draft-find-status").textContent = found ? "Match selected" : "No match";
}

function safeDraftLink(value) {
  try {
    const url = new URL(value);
    return ["http:", "https:", "mailto:"].includes(url.protocol) ? url.href : "";
  } catch (_) {
    return "";
  }
}

function pasteIntoDraft(event) {
  if (!event.clipboardData) return;
  event.preventDefault();
  const workspace = reportDraftWorkspace;
  trackDraftSelection(workspace);
  const html = event.clipboardData.getData("text/html");
  if (!html) {
    runDraftCommand("insertText", event.clipboardData.getData("text/plain"));
    return;
  }
  const copied = draftDocument().createElement("template");
  copied.innerHTML = html;
  for (const blocked of copied.content.querySelectorAll("script,style,link,meta,iframe,object,embed,svg,math,form,template")) blocked.remove();
  for (const element of copied.content.querySelectorAll("*")) {
    if (!DRAFT_PASTE_TAGS.has(element.localName)) {
      element.replaceWith(...element.childNodes);
      continue;
    }
    const link = element.localName === "a" ? safeDraftLink(element.getAttribute("href")) : "";
    const style = DRAFT_PASTE_STYLES.map(name => [name, element.style.getPropertyValue(name)]);
    const spans = ["td", "th"].includes(element.localName)
      ? ["colspan", "rowspan"].map(name => [name, element.getAttribute(name)]) : [];
    for (const attribute of [...element.attributes]) element.removeAttribute(attribute.name);
    if (link) element.setAttribute("href", link);
    for (const [name, value] of spans) if (/^\d{1,2}$/.test(value || "")) element.setAttribute(name, value);
    for (const [name, value] of style) if (value) element.style.setProperty(name, value);
  }
  runDraftCommand("insertHTML", copied.innerHTML);
}

async function insertDraftLink() {
  const workspace = reportDraftWorkspace;
  if (!workspace?.ready) return;
  const doc = draftDocument();
  const currentAnchor = selectionElement(doc.getSelection())?.closest("a");
  const value = await ask({
    title: "Insert link",
    label: "Address",
    value: currentAnchor?.getAttribute("href") || "",
    placeholder: "https://example.com",
  });
  if (value === null || !draftActive(workspace)) return;
  if (!value.trim() && currentAnchor) { runDraftCommand("unlink"); return; }
  const link = safeDraftLink(value.trim());
  if (!link) {
    draftStatus("Enter a complete HTTP, HTTPS, or email link.", true);
    return;
  }
  if (workspace.selection?.collapsed && !currentAnchor) {
    const anchor = doc.createElement("a");
    anchor.href = link;
    anchor.textContent = link;
    runDraftCommand("insertHTML", anchor.outerHTML);
  } else {
    runDraftCommand("createLink", link);
  }
}

function newDraftCell(doc, header = false) {
  const cell = doc.createElement(header ? "th" : "td");
  cell.append(doc.createElement("br"));
  return cell;
}

function insertDraftTable(event) {
  event.preventDefault();
  const doc = draftDocument();
  const rows = $("draft-table-rows").valueAsNumber;
  const columns = $("draft-table-columns").valueAsNumber;
  const header = $("draft-table-header").checked;
  const table = doc.createElement("table");
  const head = header ? table.createTHead() : null;
  const body = table.createTBody();
  for (let r = 0; r < rows; r++) {
    const row = (r === 0 && head ? head : body).insertRow();
    for (let c = 0; c < columns; c++) row.append(newDraftCell(doc, r === 0 && header));
  }
  table.rows[0].cells[0].setAttribute("data-draft-caret", "");
  runDraftCommand("insertHTML", table.outerHTML + "<p><br></p>");
  focusInsertedDraftCell();
  setDraftPanel("draft-table-insert", "draft-insert-table", false);
}

function focusInsertedDraftCell() {
  const cell = draftDocument()?.body?.querySelector("[data-draft-caret]");
  if (!cell) return;
  cell.removeAttribute("data-draft-caret");
  placeDraftCaret(cell);
}

function editDraftTable(action) {
  const workspace = reportDraftWorkspace;
  if (!workspace?.ready) return;
  const doc = focusDraftSelection(workspace);
  const selection = doc.getSelection();
  const cell = selectionElement(selection)?.closest("td,th");
  if (!cell) return;
  const table = cell.closest("table");
  // DOM cellIndex is not a logical column when any cell spans rows or columns.
  // Keep the imported table intact rather than performing an ambiguous edit.
  if (action !== "table-delete" && [...table.querySelectorAll("td,th")].some(item =>
      item.rowSpan !== 1 || item.colSpan !== 1)) {
    draftStatus("This table contains merged cells. Row and column operations are unavailable until the cells are unmerged.", true);
    return;
  }
  const row = cell.parentElement;
  const clone = table.cloneNode(true);
  const rowIndex = row.rowIndex;
  const cellIndex = cell.cellIndex;
  const targetRow = clone.rows[rowIndex];
  let nextCell;
  if (action === "row-after") {
    const added = doc.createElement("tr");
    for (let index = 0; index < row.cells.length; index++) added.append(newDraftCell(doc));
    nextCell = added.cells[cellIndex];
    const section = targetRow.parentElement;
    if (section.localName === "thead") {
      const body = clone.tBodies[0] || clone.createTBody();
      body.prepend(added);
    } else {
      targetRow.after(added);
    }
  } else if (action === "row-delete") {
    targetRow.remove();
    nextCell = clone.rows[Math.min(rowIndex, clone.rows.length - 1)]?.cells[cellIndex];
  } else if (action === "column-after") {
    for (const item of clone.rows) {
      const sibling = item.cells[cellIndex];
      const added = newDraftCell(doc, item.parentElement.localName === "thead");
      if (sibling) sibling.after(added);
      else item.append(added);
      if (item === targetRow) nextCell = added;
    }
  } else if (action === "column-delete") {
    for (const item of clone.rows) item.cells[cellIndex]?.remove();
    nextCell = targetRow.cells[Math.min(cellIndex, targetRow.cells.length - 1)];
  }
  nextCell?.setAttribute("data-draft-caret", "");
  const range = doc.createRange();
  range.selectNode(table);
  selection.removeAllRanges();
  selection.addRange(range);
  workspace.selection = range.cloneRange();
  if (action === "table-delete" || !clone.querySelector("td,th")) {
    runDraftCommand("insertHTML", "<p><br></p>");
  } else {
    runDraftCommand("insertHTML", clone.outerHTML);
    focusInsertedDraftCell();
  }
}

function clearDraftPreview() {
  const frame = $("draft-preview-frame");
  frame.hidden = true;
  frame.removeAttribute("srcdoc");
  $("draft-export-result").replaceChildren();
  if (reportDraftWorkspace) {
    reportDraftWorkspace.reviewed = "";
    reportDraftWorkspace.confirmedPreview = "";
  }
  $("draft-review-confirm").checked=false;
  $("draft-review-confirm").disabled=true;
  reportStudio.previewState(false);
}

async function openDraftExport(showPreview = false) {
  const workspace = reportDraftWorkspace;
  if (!workspace?.ready || workspace.switching || !await flushReportDraft(workspace)) return;
  if (!draftActive(workspace)) return;
  draftExportGeneration++;
  clearDraftPreview();
  resetExportTemplate("draft-template", workspace.caseId);
  $("draft-redactions").value = workspace.redactions || "";
  setDraftExportBusy(false);
  $("draft-export-modal").classList.add("show");
  reportStudio.stage(showPreview?3:4);
  reportStudio.delivery(workspace);
  await exportReportDraft("html", true);
}

function closeDraftExport() {
  draftExportGeneration++;
  if (reportDraftWorkspace) reportDraftWorkspace.exporting = null;
  $("draft-export-modal").classList.remove("show");
  reportStudio.stage(2);
}

function setDraftExportBusy(busy) {
  for (const button of $("draft-export-modal").querySelectorAll("[data-draft-export],#draft-export-preview")) {
    button.disabled = busy;
  }
}

function draftExportStatus(message, href = "", label = "") {
  const box = $("draft-export-result");
  box.textContent = message;
  if (!href) return;
  const link = document.createElement("a");
  link.href = url(href);
  link.target = "_blank";
  link.rel = "noopener";
  link.textContent = label;
  box.append(" ", link);
}

async function exportReportDraft(format, preview = false) {
  const workspace = reportDraftWorkspace;
  if (!workspace?.ready || workspace.exporting) return;
  const draftId = workspace.current.id;
  const generation = draftExportGeneration;
  const currentView = () => draftActive(workspace) && workspace.current?.id === draftId &&
    draftExportGeneration === generation && $("draft-export-modal").classList.contains("show");
  if (!await flushReportDraft(workspace) || !currentView() || workspace.exporting) return;
  const template = exportTemplateOptions("draft-template", workspace.caseId);
  if (!template) return;
  const redactions = reportRedactions($("draft-redactions").value);
  const params = { revision: workspace.current.revision, ...template, redactions };
  const fingerprint = JSON.stringify({ draftId, ...params });
  const needsReview = redactions.length > 0 && workspace.reviewed !== fingerprint;
  const previewOnly = preview || needsReview;
  if (!previewOnly && redactions.length > 0 && workspace.confirmedPreview !== fingerprint) {
    // Building the masked preview is not the same as the analyst acknowledging it.
    draftExportStatus("Confirm that you reviewed this masked preview before delivery.");
    $("draft-review-confirm").focus();
    return;
  }
  const request = {};
  workspace.exporting = request;
  setDraftExportBusy(true);
  draftExportStatus(previewOnly ? "Building preview…" : "Exporting…");
  try {
    const response = await fetch(url(draftPath(workspace, draftId) + "/export"), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...params, format, preview: previewOnly }),
    });
    const result = await response.json().catch(() => ({}));
    if (!currentView()) return;
    if (response.status === 409) draftConflict(workspace, result.detail);
    if (!response.ok) throw new Error(result.detail || response.statusText);
    const currentTemplate = exportTemplateOptions("draft-template", workspace.caseId);
    const current = {
      draftId, revision: workspace.current.revision, ...currentTemplate, redactions: reportRedactions($("draft-redactions").value),
    };
    if (!currentTemplate || JSON.stringify(current) !== fingerprint) return;
    if (previewOnly) {
      workspace.reviewed = fingerprint;
      $("draft-review-confirm").disabled=false;
      $("draft-review-confirm").checked=workspace.confirmedPreview===fingerprint;
      const frame = $("draft-preview-frame");
      frame.srcdoc = result.html;
      frame.hidden = false;
      reportStudio.previewState(true);
      draftExportStatus(redactions.length ? "Review the masked preview, then export." : "Preview ready.");
    } else {
      const message=format==="odt"?"Editable ODT copy ready. You can import a revised document as a separate draft, or continue editing here.":"Draft exported.";
      draftExportStatus(message, result.url, `Download ${result.name}`);
    }
  } catch (error) {
    if (currentView()) draftExportStatus(error.message);
  } finally {
    if (workspace.exporting === request) workspace.exporting = null;
    if (currentView()) setDraftExportBusy(false);
  }
}

function handleDraftShortcut(event) {
  if (!$("report-drafts-modal").classList.contains("show") || event.defaultPrevented) return;
  const key = event.key.toLowerCase();
  if (key === "escape") {
    event.preventDefault();
    event.stopPropagation();
    if ($("ask-modal").classList.contains("show")) { answerAsk(null); return; }
    if ($("draft-export-modal").classList.contains("show")) { closeDraftExport(); return; }
    if ($("draft-writer-import-modal").classList.contains("show")) { reportStudio.closeWriterImport(); return; }
    if ($("draft-create-modal").classList.contains("show")) { reportStudio.cancelCreation(); return; }
    if (!$("draft-find").hidden) { setDraftPanel("draft-find", "draft-open-find", false); return; }
    if (!$("draft-table-insert").hidden) { setDraftPanel("draft-table-insert", "draft-insert-table", false); return; }
    closeReportDrafts();
  } else if ((event.ctrlKey || event.metaKey) && key === "s") {
    event.preventDefault();
    event.stopPropagation();
    saveReportDraft();
  } else if ((event.ctrlKey || event.metaKey) && key === "f" &&
             reportDraftWorkspace?.ready && !document.querySelector("#draft-create-modal.show,#draft-export-modal.show,#draft-writer-import-modal.show,#ask-modal.show")) {
    event.preventDefault();
    event.stopPropagation();
    showDraftFind();
  }
}

function updateDraftTitle() {
  const workspace = reportDraftWorkspace;
  if (!workspace?.ready) return;
  const doc = draftDocument();
  const cover = [workspace.before, doc.body, workspace.after]
    .map(part => part.querySelector(".cover > p")).find(Boolean);
  const title = $("draft-title").value.trim();
  if (title) $("draft-title").removeAttribute("aria-invalid");
  if (title && cover?.textContent === workspace.titleBeforeEdit) {
    const text = doc.createTreeWalker(cover, NodeFilter.SHOW_TEXT);
    const first = text.nextNode();
    if (first) {
      first.data = title;
      for (let node = text.nextNode(); node; node = text.nextNode()) node.data = "";
    } else {
      cover.textContent = title;
    }
  }
  if (title) workspace.titleBeforeEdit = title;
  noteDraftChange(workspace);
}

function wireReportDrafts() {
  const dock = $("report-drafts-modal");
  document.addEventListener("keydown", handleDraftShortcut, true);
  window.addEventListener("beforeunload", event => {
    if (!reportDraftWorkspace?.dirty) return;
    event.preventDefault();
    event.returnValue = true;
  });
  $("draft-close").addEventListener("click", closeReportDrafts);
  $("draft-new").addEventListener("click", openDraftCreation);
  $("client-start-draft").addEventListener("click", async () => {
    await openReportDrafts();
    if (reportDraftWorkspace?.caseId === state.openCase?.id) openDraftCreation();
  });
  $("draft-full-document").addEventListener("click", () => focusDraftSection());
  $("draft-add-section").addEventListener("click", addDraftSection);
  $("draft-section-up").addEventListener("click",()=>moveDraftSection(-1));
  $("draft-section-down").addEventListener("click",()=>moveDraftSection(1));
  $("draft-page-break").addEventListener("click",insertDraftPageBreak);
  $("draft-navigation-toggle").addEventListener("click", () =>
    showDraftNavigation(!$("draft-navigation").classList.contains("expanded")));
  $("draft-section-search").addEventListener("input", refreshDraftOutline);
  $("draft-more").addEventListener("click", () =>
    setDraftPanel("draft-more-tools", "draft-more", $("draft-more-tools").hidden));
  reportStudio.wire();
  $("draft-create-form").addEventListener("submit", createReportDraft);
  $("draft-list").addEventListener("click", event => {
    const id = event.target.closest("[data-draft]")?.dataset.draft;
    if (id) selectReportDraft(id);
  });
  $("draft-title").addEventListener("input", updateDraftTitle);
  $("draft-autosave").addEventListener("change", () => {
    if (reportDraftWorkspace) scheduleDraftSave(reportDraftWorkspace);
  });
  $("draft-save").addEventListener("click", () => saveReportDraft());
  $("draft-reload").addEventListener("click", () => {
    const workspace = reportDraftWorkspace;
    if (workspace?.current && window.confirm("Reload the saved revision and discard your current edits?")) {
      selectReportDraft(workspace.current.id, true);
    }
  });
  $("draft-copy").addEventListener("click", async () => {
    try {
      const full = draftDocument().createElement("div");
      full.innerHTML = reportDraftBody(reportDraftWorkspace);
      if (typeof ClipboardItem === "function" && navigator.clipboard.write) {
        await navigator.clipboard.write([new ClipboardItem({
          "text/html": new Blob([full.innerHTML], {type: "text/html"}),
          "text/plain": new Blob([full.textContent], {type: "text/plain"}),
        })]);
      } else {
        await navigator.clipboard.writeText(full.textContent);
      }
      draftStatus("Your edits were copied. A newer revision is available.", true);
    } catch (error) { draftStatus(error.message, true); }
  });
  $("draft-preview").addEventListener("click", () => openDraftExport(true));
  $("draft-open-export").addEventListener("click", () => openDraftExport());
  $("draft-export-close").addEventListener("click", closeDraftExport);
  $("draft-export-preview").addEventListener("click", () => exportReportDraft("html", true));
  $("draft-review-confirm").addEventListener("change",()=>{
    const workspace=reportDraftWorkspace;
    if(!workspace?.reviewed)return;
    workspace.confirmedPreview=$("draft-review-confirm").checked?workspace.reviewed:"";
    reportStudio.sync(workspace);
  });
  $("draft-redactions").addEventListener("input", () => {
    if (reportDraftWorkspace) reportDraftWorkspace.redactions = $("draft-redactions").value;
    clearDraftPreview();
  });
  $("draft-template").addEventListener("export-template-change", clearDraftPreview);
  $("draft-export-modal").querySelectorAll("[data-draft-export]").forEach(button =>
    button.addEventListener("click", () => exportReportDraft(button.dataset.draftExport)));
  $("draft-formatting").addEventListener("mousedown", event => {
    if (event.target.closest("[data-draft-command]")) event.preventDefault();
  });
  dock.addEventListener("click", event => {
    const command = event.target.closest("[data-draft-command]")?.dataset.draftCommand;
    if (command) runDraftCommand(command);
    const table = event.target.closest("[data-draft-table]")?.dataset.draftTable;
    if (table) editDraftTable(table);
  });
  for (const [id, command] of [
    ["draft-paragraph-style", "formatBlock"], ["draft-font", "fontName"], ["draft-font-size", "fontSize"],
    ["draft-text-color", "foreColor"], ["draft-highlight", "hiliteColor"],
  ]) {
    $(id).addEventListener("change", event => {
      if (event.target.value) runDraftCommand(command, event.target.value);
    });
  }
  $("draft-align").addEventListener("change", event => runDraftCommand(event.target.value));
  $("draft-link").addEventListener("click", insertDraftLink);
  $("draft-insert-table").addEventListener("click", () => {
    const open = $("draft-table-insert").hidden;
    setDraftPanel("draft-table-insert", "draft-insert-table", open);
    if (open) $("draft-table-rows").focus();
  });
  $("draft-table-insert").addEventListener("submit", insertDraftTable);
  $("draft-open-find").addEventListener("click", showDraftFind);
  $("draft-find-close").addEventListener("click", () => setDraftPanel("draft-find", "draft-open-find", false));
  $("draft-find").addEventListener("submit", event => { event.preventDefault(); findInDraft(); });
  $("draft-find-prev").addEventListener("click", () => findInDraft(true));
  $("draft-zoom").addEventListener("change", applyDraftZoom);
}
