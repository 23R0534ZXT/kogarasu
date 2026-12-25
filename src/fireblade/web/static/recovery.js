/* The recovery workbench uses native Qt-style controls and case-scoped requests. */
const recoveryWorkspace = (() => {
  const PAGE_SIZE = 100, MIB = 1024 * 1024;
  const kinds = [
    ["all", "All files", "files"], ["images", "Images", "image"],
    ["documents", "Documents", "document"], ["archives", "Archives", "archive"],
    ["executables", "Executables", "executable"], ["artifacts", "Artifacts", "artifact"],
    ["other", "Other files", "file"],
  ];
  const drawings = {
    disk: '<rect x="3" y="4" width="18" height="16" rx="1"/><path d="M3 15h18M6 17h1m3 0h1M7 4v7h10V4"/>',
    folder: '<path d="M3 6h7l2 3h9v11H3Z"/><path d="M3 9V4h7l2 2h7v3"/>',
    file: '<path d="M5 2h9l5 5v15H5Z"/><path d="M14 2v6h5"/>',
    document: '<path d="M5 2h9l5 5v15H5Z"/><path d="M14 2v6h5M8 12h8M8 15h8M8 18h6"/>',
    image: '<rect x="3" y="3" width="18" height="18"/><circle cx="8" cy="8" r="2"/><path d="m4 18 5-6 4 4 3-5 5 7"/>',
    archive: '<path d="M5 2h14v20H5Z"/><path d="M11 3h3m-3 3h3m-3 3h3m-3 3h3m-3 3h3m-3 3h3"/>',
    executable: '<path d="M5 2h9l5 5v15H5Z"/><path d="m10 11-3 3 3 3m4-6 3 3-3 3"/>',
    artifact: '<path d="M4 3h13v6M4 3v18h13v-3"/><circle cx="16" cy="12" r="5"/><path d="m20 16 3 4M7 7h6M7 11h3M7 15h3"/>',
    files: '<path d="M7 3h13v17H7ZM4 6H2v17h14v-2M10 8h7m-7 4h7m-7 4h5"/>',
    search: '<circle cx="10" cy="10" r="7"/><path d="m15 15 7 7M7 10h6m-3-3v6"/>',
    restore: '<path d="M8 3h11v18H8v-4M8 3v5M1 12h11m-7-4-4 4 4 4"/>',
    run: '<path d="m7 3 14 9-14 9Z"/>',
    refresh: '<path d="M20 9a8 8 0 1 0 0 7M20 3v6h-6"/>',
    properties: '<rect x="3" y="3" width="18" height="18"/><path d="M3 9h18M9 9v12M3 15h18"/>',
    download: '<path d="M12 2v13m-5-5 5 5 5-5M4 16v5h16v-5"/>',
    jobs: '<rect x="3" y="4" width="18" height="16"/><path d="M7 8h10M7 12h7M7 16h4"/>',
    warning: '<path d="m12 2 11 20H1Z"/><path d="M12 8v6m0 3v1"/>',
    check: '<circle cx="12" cy="12" r="10"/><path d="m6 12 4 4 8-8"/>',
  };
  const familyIcon = family => ({ images: "image", documents: "document", archives: "archive", executables: "executable", artifacts: "artifact" })[family] || "file";
  const icon = (name, family = "") => `<svg class="recovery-icon${family ? ` recovery-type-${family}` : ""}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="square" stroke-linejoin="miter" aria-hidden="true">${drawings[name] || drawings.file}</svg>`;
  let session = null, filterTimer = null;
  const current = value => session === value && Boolean(value?.caseId);
  const endpoint = value => `/api/cases/${encodeURIComponent(value.caseId)}/recovery`;
  const runEndpoint = value => `${endpoint(value)}/${encodeURIComponent(value.runId)}`;
  const fileEndpoint = (value, file) => `${runEndpoint(value)}/files/${encodeURIComponent(file.id)}`;
  const status = text => { $("recovery-status").textContent = text; };
  const isCarving = () => $("recovery-operation").value === "carve";
  const warnings = items => Array.isArray(items) ? items.map(item => typeof item === "string" ? item : JSON.stringify(item)).join("; ") : String(items || "");
  const basename = path => String(path || "").split(/[\\/]/).pop();
  const bytes = size => size < 1024 ? `${size} B` : size < MIB ? `${(size / 1024).toFixed(1)} KiB` : `${(size / MIB).toFixed(1)} MiB`;
  const family = file => (kinds.some(([key]) => key !== "all" && key === file.kind) ? file.kind : "") || (/\.(png|jpe?g|gif|bmp|tiff?|webp|ico)$/i.test(file.name || file.path || "") || ["png", "jpeg", "gif", "bmp"].includes(file.format) ? "images" : /\.(pdf|txt|log|csv|docx?|xlsx?|odt|rtf|json|xml|eml)$/i.test(file.name || file.path || "") || ["pdf", "rtf"].includes(file.format) ? "documents" : ["pe", "elf"].includes(file.format) || /\.(exe|dll|sys|elf)$/i.test(file.name || "") ? "executables" : ["zip", "rar", "sevenzip", "gzip"].includes(file.format) ? "archives" : ["sqlite", "evtx", "registry", "prefetch", "lnk"].includes(file.format) ? "artifacts" : "other");

  function setupOpen(open) {
    $("recovery-setup").hidden = !open;
    $("recovery-new").setAttribute("aria-expanded", String(open));
  }
  function inspectorTab(tab, focus = false) {
    if (session) session.inspectorTab = tab;
    for (const button of $("recovery-selection").querySelectorAll("[data-recovery-tab]")) {
      const active = button.dataset.recoveryTab === tab;
      button.classList.toggle("active", active);
      button.setAttribute("aria-selected", String(active));
      button.tabIndex = active ? 0 : -1;
      $(`recovery-panel-${button.dataset.recoveryTab}`).hidden = !active;
      if (active && focus) button.focus();
    }
  }
  function renderKinds(counts = session?.counts || {}) {
    const active = document.activeElement?.closest?.("[data-recovery-kind]");
    const focused = active && $("recovery-kinds").contains(active) ? active.dataset.recoveryKind : null;
    if (session) session.counts = counts;
    $("recovery-kinds").innerHTML = kinds.map(([key, label, symbol]) => `<button type="button" data-recovery-kind="${key}" aria-pressed="${(session?.kind || "all") === key}">${icon(symbol, key)}<span>${label}</span><span class="recovery-kind-count">${Number(counts[key] || 0).toLocaleString()}</span></button>`).join("");
    if (focused) [...$("recovery-kinds").querySelectorAll("button")].find(button => button.dataset.recoveryKind === focused)?.focus({ preventScroll: true });
  }
  function paintSource() {
    const source = $("recovery-source").value.trim();
    $("recovery-source-name").textContent = basename(source) || "Choose an image";
    $("recovery-source-name").title = source;
    const known = session?.images?.some(image => image.source === source);
    $("recovery-source-list").value = known ? source : "";
    $("recovery-ready").innerHTML = icon(source ? "check" : "disk") + `<span>${source ? `${escapeHtml(basename(source))} → this case` : "Choose a source image first."}</span>`;
  }
  function updateControls() {
    const active = Boolean(session?.caseId), carving = isCarving(), capabilities = session?.capabilities;
    const supported = carving ? capabilities?.raw_carving !== false : capabilities?.available === true;
    $("recovery-method-note").textContent = carving
      ? "Searches the whole image and may include present files. Found content remains unverified."
      : "Deleted names can survive after their contents have changed. Verify recovered files before using them.";
    $("recovery-filesystem").hidden = carving;
    $("recovery-formats").hidden = !carving;
    for (const control of $("recovery-form").querySelectorAll("input,select,button")) control.disabled = !active || Boolean(session?.busy);
    $("recovery-start").disabled = !active || !capabilities || !supported || Boolean(session?.busy || session?.detecting);
    $("recovery-detect").disabled = !active || !capabilities?.available || Boolean(session?.busy || session?.detecting);
    $("recovery-partition").disabled = !active || $("recovery-partition").options.length < 2 || Boolean(session?.busy);
    $("recovery-source-list").disabled = !active || !session?.images?.length || Boolean(session?.busy);
    $("recovery-source-list").hidden = !session?.images?.length;
    $("recovery-form").querySelector('label[for="recovery-source-list"]').hidden = !session?.images?.length;
    $("recovery-refresh").disabled = !active;
    $("recovery-run").disabled = !session?.runs.length;
    $("recovery-manifest").disabled = !session?.runId;
    $("recovery-browse").disabled = $("recovery-new").disabled = !active;
    const reason = capabilities?.reason || capabilities?.error || warnings(capabilities?.missing) || warnings(capabilities?.warnings);
    $("recovery-capabilities").textContent = !active ? "" : capabilities?.available === false
      ? `${reason || "Install Sleuth Kit for deleted-file recovery."} File-type recovery remains available.`
      : !capabilities ? "Checking recovery tools…" : "Source images stay read-only. Progress and Stop are available in Jobs.";
    paintSource();
  }
  function clearSelection() {
    if (session) { session.previewRequest++; session.selected = null; }
    const image = $("recovery-image-preview");
    image.onload = image.onerror = null;
    image.removeAttribute("src"); image.hidden = true;
    $("recovery-selection").hidden = true;
    $("recovery-inspector-empty").hidden = false;
    for (const id of ["recovery-selected-name", "recovery-provenance", "recovery-preview-text", "recovery-preview-hex", "recovery-preview-status", "recovery-image-note"]) $(id).replaceChildren();
    for (const row of $("recovery-entries").rows) { row.classList.remove("sel"); row.setAttribute("aria-selected", "false"); }
  }
  function resetResults() {
    clearSelection(); $("recovery-entries").replaceChildren(); $("recovery-range").textContent = "";
    $("recovery-prev").disabled = $("recovery-next").disabled = true;
  }
  function renderFormats(capabilities) {
    const ids = capabilities.formats || ["png", "jpeg", "pdf"];
    const fallback = id => ({ id, label: id.toUpperCase(), family: ["png", "jpeg", "gif", "bmp"].includes(id) ? "images" : ["pdf", "rtf"].includes(id) ? "documents" : ["pe", "elf"].includes(id) ? "executables" : ["zip", "rar", "sevenzip", "gzip"].includes(id) ? "archives" : "artifacts" });
    const supplied = capabilities.format_catalog;
    const catalog = Array.isArray(supplied) ? supplied : supplied ? Object.values(supplied) : ids.map(fallback);
    const enabled = session.enabledFormats || new Set(ids);
    session.catalog = catalog;
    session.enabledFormats = new Set(ids.filter(id => enabled.has(id)));
    $("recovery-format-groups").innerHTML = kinds.filter(([key]) => catalog.some(item => item.family === key)).map(([key, label, symbol]) => {
      const entries = catalog.filter(item => item.family === key);
      return `<div class="recovery-format-family"><label><input type="checkbox" data-recovery-family="${key}" aria-label="${label}">${icon(symbol, key)}${label}</label><details><summary>${entries.length} format${entries.length === 1 ? "" : "s"}</summary>${entries.map(item => `<label title="${escapeHtml(item.description || item.label)}"><input type="checkbox" data-recovery-format value="${escapeHtml(item.id)}" ${session.enabledFormats.has(item.id) ? "checked" : ""}>${escapeHtml(item.label)}</label>`).join("")}</details></div>`;
    }).join("");
    syncFamilies();
  }
  function syncFamilies() {
    for (const box of $("recovery-formats").querySelectorAll("[data-recovery-family]")) {
      const entries = session.catalog.filter(item => item.family === box.dataset.recoveryFamily);
      const selected = entries.filter(item => session.enabledFormats.has(item.id)).length;
      box.checked = selected === entries.length;
      box.indeterminate = selected > 0 && selected < entries.length;
    }
  }
  function setCase(caseId) {
    caseId ||= null;
    if (session?.caseId === caseId) return;
    clearTimeout(filterTimer);
    session = caseId ? { caseId, runs: [], images: [], files: [], runId: "", kind: "all", offset: 0, total: 0,
      catalogueRequest: 0, filesRequest: 0, previewRequest: 0, partitionRequest: 0,
      busy: false, capabilities: null, partitions: null, partitionChosen: false, geometryOverride: false, inspectorTab: "preview", enabledFormats: null, catalog: [] } : null;
    $("recovery-form").reset();
    $("recovery-source").value = $("recovery-filter").value = "";
    $("recovery-operation").value = "deleted";
    $("recovery-source-list").replaceChildren(new Option("No images in this case", ""));
    $("recovery-partition").replaceChildren(new Option("File system at sector 0", ""));
    $("recovery-partition-map").replaceChildren();
    $("recovery-run").replaceChildren(new Option("No recovery runs", ""));
    $("recovery-run-summary").replaceChildren(); $("recovery-format-groups").replaceChildren();
    $("recovery-results").hidden = false; $("recovery-no-results").hidden = false;
    $("recovery-manual-source").open = true;
    $("recovery-options").open = $("recovery-geometry").open = $("recovery-limits").open = false;
    setupOpen(true); resetResults(); renderKinds(); inspectorTab("preview");
    status(caseId ? "Choose a source image to begin." : "Open a case to recover files."); updateControls();
  }
  function describeRun() {
    const run = session?.runs.find(item => item.id === session.runId), area = $("recovery-run-summary");
    area.replaceChildren(); if (!run) return;
    const count = run.total_files ?? (Array.isArray(run.files) ? run.files.length : run.files) ?? 0;
    const source = typeof run.source === "string" ? run.source : run.source?.path || "";
    const line = document.createElement("div"); line.className = "recovery-run-line";
    const complete = run.status === "complete";
    line.innerHTML = icon(complete ? "check" : "warning") + `<strong>${escapeHtml(basename(source) || "Recovery results")}</strong><span>${escapeHtml(run.status || "unknown")}</span><span class="recovery-run-count">${Number(count).toLocaleString()} files</span>`;
    area.append(line);
    const details = document.createElement("details"); details.id = "recovery-run-info";
    const summary = document.createElement("summary"); summary.textContent = "Run details and warnings"; details.append(summary);
    for (const text of [source, run.operation === "carve" ? "Whole-image file-type search; includes allocated data. Candidates are not guaranteed intact." : "Deleted file-system entries; original content remains unverified.", !complete ? "This run is not complete. Review its limits and warnings." : "", ...run.warnings || [], run.error || ""]) {
      if (!text) continue; const p = document.createElement("p"); p.textContent = String(text); details.append(p);
    }
    if (!complete) details.open = true;
    area.append(details);
  }
  async function loadCatalogue(preferred = "") {
    const value = session; if (!current(value)) return;
    const request = ++value.catalogueRequest;
    try {
      const payload = await api(endpoint(value));
      if (!current(value) || request !== value.catalogueRequest) return;
      value.capabilities = payload.capabilities || { available: false }; value.runs = payload.runs || [];
      value.images = payload.images || [];
      const source = $("recovery-source").value;
      $("recovery-source-list").replaceChildren(...(value.images.length ? value.images.map(image => new Option(`▣ ${image.name || basename(image.source)}`, image.source)) : [new Option("No images in this case", "")]));
      $("recovery-source-list").value = source;
      if (!source) $("recovery-manual-source").open = !value.images.length;
      renderFormats(value.capabilities);
      const previousRun = value.runId, selected = preferred || value.runId;
      value.runId = value.runs.some(run => run.id === selected) ? selected : value.runs[0]?.id || "";
      if (value.runId !== previousRun || !value.runId) {
        value.filesRequest++; value.offset = 0; value.kind = "all"; value.total = 0; value.files = [];
        $("recovery-filter").value = ""; resetResults(); renderKinds({});
      }
      $("recovery-run").replaceChildren(...(value.runs.length ? value.runs.map(run => new Option(`${run.created ? new Date(run.created).toLocaleString() : run.id} · ${run.operation === "carve" ? "File types" : "Deleted files"} · ${run.status || "unknown"}`, run.id, false, run.id === value.runId)) : [new Option("No recovery runs", "")]));
      describeRun(); updateControls(); $("recovery-results").hidden = false; $("recovery-no-results").hidden = Boolean(value.runId);
      if (value.runId) await loadFiles(); else if (!value.busy) status("Choose a source image, then start recovery.");
    } catch (error) { if (current(value) && request === value.catalogueRequest) status(error.message); }
  }
  async function loadFiles() {
    const value = session; if (!current(value) || !value.runId) return;
    const request = ++value.filesRequest, selectedRun = value.runId;
    resetResults(); status("Reading recovered files…");
    const query = new URLSearchParams({ offset: value.offset, limit: PAGE_SIZE, text: $("recovery-filter").value.trim(), kind: value.kind });
    try {
      const payload = await api(`${runEndpoint(value)}/files?${query}`);
      if (!current(value) || request !== value.filesRequest || selectedRun !== value.runId) return;
      value.files = payload.files || []; $("recovery-no-results").hidden = Boolean(value.files.length); value.total = payload.total || 0; value.offset = payload.offset ?? value.offset;
      renderKinds(payload.counts || { all: value.total });
      $("recovery-entries").innerHTML = value.files.map(file => `<tr data-recovery-row="${escapeHtml(file.id)}" tabindex="0" aria-selected="false"><td title="${escapeHtml(file.name)}"><button type="button" class="recovery-file" data-recovery-file="${escapeHtml(file.id)}" aria-label="Inspect ${escapeHtml(file.name)}">${icon(familyIcon(family(file)), family(file))}<span>${escapeHtml(file.name)}</span></button></td><td><span class="recovery-file-status">${icon(file.status === "partial" ? "warning" : "file")}<span>${escapeHtml(file.status || "")}</span></span></td><td title="${escapeHtml(String(file.size || 0))} bytes">${bytes(file.size || 0)}</td><td title="${escapeHtml(file.original_path || "")}">${escapeHtml(file.original_path || (file.offset != null ? `Byte ${file.offset}` : file.inode != null ? `Inode ${file.inode}` : "—"))}</td></tr>`).join("");
      $("recovery-range").textContent = value.total ? `${value.offset + 1}–${Math.min(value.offset + value.files.length, value.total)} / ${value.total}` : "0 files";
      $("recovery-prev").disabled = value.offset === 0; $("recovery-next").disabled = value.offset + PAGE_SIZE >= value.total;
      status(value.total ? "Select a file to preview it. Use Details for source references." : "No files match this selection.");
    } catch (error) { if (current(value) && request === value.filesRequest && selectedRun === value.runId) status(error.message); }
  }
  function visualPreview(value, file, request) {
    const placeholder = $("recovery-preview-placeholder"), image = $("recovery-image-preview"), kind = family(file);
    placeholder.hidden = false;
    placeholder.innerHTML = icon(familyIcon(kind), kind) + `<strong>${escapeHtml(file.name)}</strong><span>${bytes(file.size || 0)} · ${escapeHtml(file.status || "unverified")}</span>`;
    $("recovery-image-note").textContent = "Use Text, Hex or Details to inspect this file. Download verifies its stored fingerprint.";
    const raster = ["png", "jpeg", "gif", "bmp"].includes(file.format) || /\.(png|jpe?g|gif|bmp)$/i.test(file.name || file.path || "") || (file.format === undefined && /\.(png|jpe?g|gif|bmp)$/i.test(file.path || ""));
    if (!raster) return;
    const matches = () => current(value) && value.previewRequest === request && value.selected === file;
    image.onload = () => { if (!matches()) return; image.hidden = false; placeholder.hidden = true; $("recovery-image-note").textContent = "Image preview. The stored original is unchanged; recovered content may be incomplete."; };
    image.onerror = () => { if (!matches()) return; image.hidden = true; placeholder.hidden = false; $("recovery-image-note").textContent = "An image preview is unavailable. Text, Hex and download remain available."; };
    image.src = url(`${fileEndpoint(value, file)}/thumbnail`);
  }
  async function selectFile(file) {
    const value = session; if (!current(value)) return;
    clearSelection(); value.selected = file; const request = ++value.previewRequest;
    $("recovery-selection").hidden = false; $("recovery-inspector-empty").hidden = true;
    for (const row of $("recovery-entries").rows) { const selected = row.dataset.recoveryRow === file.id; row.classList.toggle("sel", selected); row.setAttribute("aria-selected", String(selected)); }
    $("recovery-selected-name").textContent = file.name; $("recovery-selected-icon").innerHTML = icon(familyIcon(family(file)), family(file));
    $("recovery-file-state").textContent = file.status === "partial" ? "Partial file — some content is missing." : "Unverified recovered content — confirm it before using it as a finding.";
    for (const [label, content] of [["Method", file.method], ["Status", file.status], ["Bytes", file.size], ["SHA-256", file.sha256], ["Original path", file.original_path], ["Inode", file.inode], ["Logical byte offset", file.offset], ["Stored case path", file.path], ["Warnings", warnings(file.warnings)]]) {
      if (content == null || content === "") continue;
      const term = document.createElement("dt"), definition = document.createElement("dd"); term.textContent = label; definition.textContent = String(content); $("recovery-provenance").append(term, definition);
    }
    inspectorTab(value.inspectorTab || "preview"); visualPreview(value, file, request);
    $("recovery-preview-status").textContent = "Reading file preview…";
    try {
      const payload = await api(`${fileEndpoint(value, file)}/preview`);
      if (!current(value) || request !== value.previewRequest || value.selected !== file) return;
      $("recovery-preview-text").textContent = payload.text || "";
      $("recovery-preview-hex").textContent = payload.hex || "";
      $("recovery-preview-status").textContent = payload.truncated ? "Text preview truncated. Recovered content may be incomplete." : "Text and hex are shown without executing the recovered file.";
    } catch (error) { if (current(value) && request === value.previewRequest) $("recovery-preview-status").textContent = error.message; }
  }
  function sourceChanged() {
    if (!session) return;
    session.partitionRequest++; session.detecting = false; session.partitions = null; session.partitionChosen = false; session.geometryOverride = false;
    $("recovery-offset").value = "0"; $("recovery-partition").replaceChildren(new Option("File system at sector 0", "")); $("recovery-partition-map").replaceChildren(); updateControls();
  }
  function choosePartition(offset) {
    if (session) session.partitionChosen = true;
    $("recovery-offset").value = offset; $("recovery-partition").value = offset;
    for (const button of $("recovery-partition-map").querySelectorAll("button")) button.setAttribute("aria-pressed", String(button.dataset.recoveryPartition === offset));
  }
  async function detectPartitions() {
    const value = session, source = $("recovery-source").value.trim();
    if (!current(value) || !source) { status("Choose an image first."); return; }
    const request = ++value.partitionRequest; value.detecting = true; updateControls(); status("Reading image partitions…");
    try {
      const query = new URLSearchParams({ source, sector_size: $("recovery-sector-size").value });
      const payload = await api(`${endpoint(value)}/partitions?${query}`);
      if (!current(value) || request !== value.partitionRequest) return;
      value.partitions = payload.partitions || []; value.partitionChosen = false;
      $("recovery-partition").replaceChildren(new Option("Choose a partition", ""), ...(payload.partitions || []).map(partition => new Option(`${partition.description || "File system"} · sector ${partition.offset}`, String(partition.offset))));
      $("recovery-partition-map").innerHTML = (payload.partitions || []).map(partition => `<button type="button" data-recovery-partition="${Number(partition.offset)}" aria-pressed="false">${icon("disk")} ${escapeHtml(partition.description || "File system")}<br><small>Sector ${Number(partition.offset)}</small></button>`).join("");
      if (payload.partitions?.length === 1) choosePartition(String(payload.partitions[0].offset));
      status(payload.partitions?.length ? "Select the partition to recover deleted files from." : "No partitions found. Open Advanced options to set the sector offset.");
      return value.partitions;
    } catch (error) { if (current(value) && request === value.partitionRequest) status(error.message); }
    finally { if (current(value) && request === value.partitionRequest) { value.detecting = false; updateControls(); } }
  }
  async function startRecovery(event) {
    event.preventDefault(); const value = session;
    if (!current(value) || value.busy || $("recovery-start").disabled) return;
    const invalid = $("recovery-form").querySelector("input:invalid,select:invalid");
    if (invalid) { for (let parent = invalid.parentElement; parent && parent !== $("recovery-form"); parent = parent.parentElement) if (parent.tagName === "DETAILS") parent.open = true; invalid.reportValidity(); invalid.focus(); return; }
    const source = $("recovery-source").value.trim();
    const operation = $("recovery-operation").value;
    const sectorSize = Number($("recovery-sector-size").value);
    const carving = isCarving();
    const limits = {
      max_files: Number($("recovery-max-files").value),
      max_file_bytes: Number($("recovery-max-file").value) * MIB,
      max_total_bytes: Number($("recovery-max-total").value) * MIB,
    };
    if (!carving && !value.geometryOverride && value.capabilities?.partitions !== false) {
      if (value.partitions === null) {
        const found = await detectPartitions();
        if (!current(value) || source !== $("recovery-source").value.trim() || !found) return;
        if (operation !== $("recovery-operation").value) {
          status("Recovery method changed. Select Start recovery to confirm the new method.");
          return;
        }
      }
      if (!value.partitionChosen) {
        status(value.partitions?.length ? "Choose a partition, then select Start recovery." : "No partition was found. Set the offset in Advanced options to continue.");
        if (value.partitions?.length) $("recovery-partition").focus();
        else { $("recovery-options").open = $("recovery-geometry").open = true; $("recovery-offset").focus(); }
        return;
      }
    }
    const formats = [...value.enabledFormats || []];
    if (carving && !formats.length) { status("Select at least one file type."); return; }
    const payload = { source, operation, offset: carving ? 0 : Number($("recovery-offset").value), sector_size: sectorSize, ...(carving ? { formats } : {}), ...limits };
    value.busy = true; $("recovery-manual-source").open = false; updateControls(); status("Recovery is running. Use Jobs for progress or Stop.");
    let result, failure = "";
    try { result = await runTask("recovery", payload, carving ? "Carve file candidates" : "Recover deleted entries", value.caseId); }
    catch (error) { failure = error.message; }
    finally { value.busy = false; if (current(value)) { value.offset = 0; value.kind = "all"; $("recovery-filter").value = ""; updateControls(); await loadCatalogue(result?.id); if (result?.id && window.innerWidth < 981) setupOpen(false); if (failure) { setupOpen(true); $("recovery-manual-source").open = true; status(failure); } } }
  }
  $("recovery-form").addEventListener("submit", startRecovery);
  $("recovery-form").addEventListener("invalid", event => { for (let node = event.target.parentElement; node && node !== $("recovery-form"); node = node.parentElement) if (node.tagName === "DETAILS") node.open = true; }, true);
  for (const radio of $("recovery-form").querySelectorAll('[name="recovery-method"]')) radio.addEventListener("change", () => { $("recovery-operation").value = radio.value; updateControls(); });
  $("recovery-source").addEventListener("input", sourceChanged);
  $("recovery-source-list").addEventListener("change", () => { if (!$("recovery-source-list").value) return; $("recovery-source").value = $("recovery-source-list").value; sourceChanged(); });
  $("recovery-sector-size").addEventListener("change", sourceChanged);
  $("recovery-offset").addEventListener("input", () => { if (session) session.geometryOverride = true; });
  $("recovery-detect").addEventListener("click", detectPartitions);
  $("recovery-partition").addEventListener("change", () => { if ($("recovery-partition").value) choosePartition($("recovery-partition").value); });
  $("recovery-partition-map").addEventListener("click", event => { const button = event.target.closest("[data-recovery-partition]"); if (button) choosePartition(button.dataset.recoveryPartition); });
  $("recovery-formats").addEventListener("change", event => {
    if (!session) return; const input = event.target;
    if (input.matches("[data-recovery-family]")) for (const entry of session.catalog.filter(item => item.family === input.dataset.recoveryFamily)) input.checked ? session.enabledFormats.add(entry.id) : session.enabledFormats.delete(entry.id);
    else if (input.matches("[data-recovery-format]")) input.checked ? session.enabledFormats.add(input.value) : session.enabledFormats.delete(input.value);
    for (const box of $("recovery-formats").querySelectorAll("[data-recovery-format]")) box.checked = session.enabledFormats.has(box.value);
    syncFamilies();
  });
  $("recovery-refresh").addEventListener("click", () => loadCatalogue());
  $("recovery-run").addEventListener("change", () => { if (!session) return; session.runId = $("recovery-run").value; session.offset = 0; session.kind = "all"; $("recovery-filter").value = ""; describeRun(); updateControls(); loadFiles(); });
  $("recovery-kinds").addEventListener("click", event => { const button = event.target.closest("[data-recovery-kind]"); if (session && button) { session.kind = button.dataset.recoveryKind; session.offset = 0; renderKinds(); loadFiles(); } });
  $("recovery-filter").addEventListener("input", () => { clearTimeout(filterTimer); const value = session; if (!current(value)) return; value.filesRequest++; resetResults(); filterTimer = setTimeout(() => { if (current(value)) { value.offset = 0; loadFiles(); } }, 180); });
  $("recovery-prev").addEventListener("click", () => { if (session) { session.offset = Math.max(0, session.offset - PAGE_SIZE); loadFiles(); } });
  $("recovery-next").addEventListener("click", () => { if (session) { session.offset += PAGE_SIZE; loadFiles(); } });
  $("recovery-entries").addEventListener("click", event => { const id = event.target.closest("[data-recovery-row]")?.dataset.recoveryRow, file = session?.files.find(item => item.id === id); if (file) selectFile(file); });
  $("recovery-entries").addEventListener("keydown", event => { const row = event.target.closest("[data-recovery-row]"); if (!session || !row) return; const index = session.files.findIndex(file => file.id === row.dataset.recoveryRow); let next = index; if (event.key === "ArrowDown") next++; else if (event.key === "ArrowUp") next--; else if (!["Enter", " "].includes(event.key)) return; event.preventDefault(); next = Math.max(0, Math.min(session.files.length - 1, next)); const file = session.files[next]; if (file) { selectFile(file); $("recovery-entries").rows[next].focus(); } });
  $("recovery-selection").addEventListener("click", event => { const button = event.target.closest("[data-recovery-tab]"); if (button) inspectorTab(button.dataset.recoveryTab); });
  $("recovery-selection").addEventListener("keydown", event => { const button = event.target.closest("[data-recovery-tab]"); if (!button || !["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return; event.preventDefault(); const tabs = ["preview", "text", "hex", "details"], index = tabs.indexOf(button.dataset.recoveryTab); inspectorTab(event.key === "Home" ? tabs[0] : event.key === "End" ? tabs[3] : tabs[(index + (event.key === "ArrowRight" ? 1 : 3)) % tabs.length], true); });
  async function download(path, value) { await downloadFrom(path, undefined, () => { if (!current(value)) throw new Error("The case changed. Reopen its recovery run to download the file."); }); }
  $("recovery-download").addEventListener("click", () => { const value = session; if (current(value) && value.selected) download(`${fileEndpoint(value, value.selected)}/download`, value); });
  $("recovery-manifest").addEventListener("click", () => { const value = session; if (current(value) && value.runId) download(`${runEndpoint(value)}/manifest`, value); });
  $("recovery-browse").addEventListener("click", () => { const source = $("recovery-source").value; showTab("disks"); if (source) $("image-source").value = source; $("image-source").focus(); });
  $("recovery-new").addEventListener("click", () => { setupOpen(true); if (!$("recovery-setup").hidden) { if (!session?.images.length) $("recovery-manual-source").open = true; (session?.images.length ? $("recovery-source-list") : $("recovery-source")).focus(); } });
  $("recovery-jobs").addEventListener("click", () => $("background-jobs").click());
  for (const node of $("recovery-view").querySelectorAll("[data-recovery-icon]")) node.innerHTML = icon(node.dataset.recoveryIcon);
  setCase(null);
  return { setCase, enter(caseId) { setCase(caseId); if (caseId) loadCatalogue(); } };
})();
