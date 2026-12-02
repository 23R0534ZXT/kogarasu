/* A disk directory is a live read-only view, separate from the case's parsed analyses. */
let diskExplorer = null;
const DISK_DIRECTORY_PAGE = 200;

function diskPath(parent, name) {
  return `${parent === "/" ? "" : parent}/${name}`;
}

function diskImage() {
  return diskExplorer?.images.find(image => image.id === $("image-list").value);
}

function diskExplorerCurrent(session) {
  return diskExplorer === session && state.openCase?.id === session.caseId;
}

function imageReadOptions(session) {
  const key = session.keys.get($("image-list").value);
  return key ? { cache: "no-store", headers: { "X-BitLocker-Recovery-Key": key } } : {};
}

function diskPartitionLocked(session) {
  const partition = diskImage()?.partitions.find(p => p.index === Number($("image-partition").value));
  return partition?.bitlocker && (partition.locked || !session.keys.has(diskImage().id));
}

function diskImageURL(session) {
  return `/api/cases/${session.caseId}/disk-images/${$("image-list").value}`;
}

function diskFilesURL(session, path, options = {}) {
  const params = new URLSearchParams({ partition: $("image-partition").value, path, ...options });
  return `${diskImageURL(session)}/files?${params}`;
}

function resetDiskExplorer() {
  diskExplorer = null;
  $("image-source").value = "";
  $("image-recovery-key").value = "";
  $("image-list").replaceChildren(new Option("No image open", ""));
  $("image-partition").replaceChildren(new Option("No file system", ""));
  $("image-open").disabled = !state.openCase;
  $("image-analyse").disabled = true;
  $("image-list").disabled = true;
  $("image-partition").disabled = true;
  $("image-filter").value = $("image-kind").value = "";
  $("image-entries").replaceChildren();
  $("image-tree").replaceChildren();
  $("image-count").textContent = "";
  for (const id of ["image-next", "image-prev"]) $(id).hidden = true;
  updateDiskNavigation("/");
  updateDiskGridControls(false);
  selectDiskEntry(null);
  $("image-status").textContent = state.openCase
    ? "Open an E01 or raw image mounted on Host." : "Open a case to explore a disk image.";
}

async function loadDiskExplorer() {
  const caseId = state.openCase?.id;
  if (!caseId) { resetDiskExplorer(); return; }
  let session = diskExplorer?.caseId === caseId ? diskExplorer : null;
  if (session?.loading || session?.catalogueLoaded) return;
  session ??= diskExplorer = {
    caseId, images: [], keys: new Map(), tree: new Map(), history: ["/"], position: 0,
    entries: [], path: "/", offset: 0, next: null, sort: "", descending: false,
  };
  session.loading = true;
  $("image-status").textContent = "Reading this case’s images…";
  $("image-open").disabled = true;
  try {
    const { images } = await api(`/api/cases/${caseId}/disk-images`);
    if (!diskExplorerCurrent(session)) return;
    session.catalogueLoaded = true;
    const known = new Set(session.images.map(image => image.id));
    session.images.push(...images.filter(image => !known.has(image.id)));
    if (diskImage()) {
      for (const image of images.filter(image => !known.has(image.id))) {
        $("image-list").add(new Option(image.name, image.id));
      }
      $("image-status").textContent = "";
    } else updateDiskImages();
  } catch (error) {
    if (diskExplorerCurrent(session)) {
      $("image-status").textContent = error.message;
    }
  } finally {
    session.loading = false;
    if (diskExplorerCurrent(session)) {
      $("image-open").disabled = false;
    }
  }
}

function openDiskExplorer() {
  if (!state.openCase) { say("Open a case first", true); return; }
  const source = $("disk-source").value.trim();
  closeModals();
  showTab("disks");
  if (/\.(e01|img|dd|raw)$/i.test(source)) $("image-source").value = source;
  $("image-source").focus();
}

function updateDiskImages(selected = "") {
  const images = diskExplorer.images;
  $("image-list").replaceChildren(...(images.length
    ? images.map(image => new Option(image.name, image.id, false, image.id === selected))
    : [new Option("No image open", "")]));
  $("image-list").disabled = !images.length;
  selectDiskImage();
}

function selectDiskImage() {
  const image = diskImage();
  $("image-list").title = image?.source || "";
  $("image-partition").replaceChildren(...(image?.partitions.length
    ? image.partitions.map(partition => new Option(`${partition.index} · ${partition.type}`, String(partition.index)))
    : [new Option("No file system", "")]));
  $("image-partition").disabled = !image?.partitions.length;
  $("image-analyse").disabled = !image?.source;
  resetDiskPartition();
}

function resetDiskPartition() {
  const session = diskExplorer;
  session.tree = new Map();
  session.history = ["/"];
  session.position = 0;
  session.sort = "";
  session.descending = false;
  renderDiskTree();
  loadDiskFolder("/");
}

function updateDiskNavigation(path) {
  $("image-path").textContent = path;
  const parts = path.split("/").filter(Boolean);
  const items = [["Root", "/"], ...parts.map((name, index) => [name, "/" + parts.slice(0, index + 1).join("/")])];
  $("image-breadcrumb").innerHTML = items.map(([name, target]) =>
    `<button type="button" class="btn" data-disk-crumb="${escapeHtml(target)}"${target === path ? ' aria-current="location" disabled' : ""}>${escapeHtml(name)}</button>`
  ).join('<span class="disk-crumb-separator" aria-hidden="true">›</span>');
  $("image-up").disabled = path === "/";
  $("image-back").disabled = !diskExplorer?.position;
  $("image-forward").disabled = !diskExplorer || diskExplorer.position === diskExplorer.history.length - 1;
}

function updateDiskGridControls(available) {
  $("image-filter").disabled = $("image-kind").disabled = !available;
  document.querySelectorAll("[data-image-sort]").forEach(button => {
    button.disabled = !available;
    const active = button.dataset.imageSort === diskExplorer?.sort;
    const header = button.closest("th");
    if (active) header.setAttribute("aria-sort", diskExplorer.descending ? "descending" : "ascending");
    else header.removeAttribute("aria-sort");
  });
}

function navigateDiskFolder(path) {
  const session = diskExplorer;
  if (!session || path === session.path) return;
  session.history.splice(session.position + 1, Infinity, path);
  session.position++;
  loadDiskFolder(path);
}

function moveDiskHistory(step) {
  const position = diskExplorer.position + step;
  if (position < 0 || position >= diskExplorer.history.length) return;
  diskExplorer.position = position;
  loadDiskFolder(diskExplorer.history[position]);
}

function loadDiskFolder(path) {
  $("image-filter").value = $("image-kind").value = "";
  diskExplorer.path = path;
  updateDiskNavigation(path);
  const partition = $("image-partition").value;
  readDiskDirectory();
  if (partition && !diskPartitionLocked(diskExplorer)) {
    const parts = path.split("/").filter(Boolean);
    for (let depth = 0; depth <= parts.length; depth++) {
      const parent = "/" + parts.slice(0, depth).join("/");
      const branch = diskExplorer.tree.get(parent);
      if (branch) branch.open = true;
      else loadDiskBranch(parent);
    }
    renderDiskTree();
    revealDiskFolder();
  }
}

function revealDiskFolder() {
  const tree = $("image-tree");
  const current = tree.querySelector('[aria-current="location"]');
  if (!current || $("tab-disks").getAttribute("aria-selected") !== "true") return;
  const frame = tree.getBoundingClientRect();
  const item = current.getBoundingClientRect();
  if (item.bottom > frame.bottom) tree.scrollTop += item.bottom - frame.bottom;
  else if (item.top < frame.top) tree.scrollTop -= frame.top - item.top;
}

async function loadDiskBranch(path, append = false) {
  const session = diskExplorer;
  const tree = session.tree;
  const branch = tree.get(path) || { entries: [], open: true, next: null };
  if (branch.loading) return;
  tree.set(path, branch);
  branch.loading = true;
  branch.error = "";
  renderDiskTree();
  try {
    const offset = append ? branch.next : 0;
    const result = await api(diskFilesURL(session, path, { offset, kind: "directory" }), imageReadOptions(session));
    if (!diskExplorerCurrent(session) || session.tree !== tree) return;
    branch.entries = append ? branch.entries.concat(result.entries) : result.entries;
    branch.next = result.next;
  } catch (error) {
    branch.error = error.message;
    branch.retryAppend = append;
  } finally {
    branch.loading = false;
    if (diskExplorerCurrent(session) && session.tree === tree) renderDiskTree();
  }
}

function renderDiskTree() {
  const container = $("image-tree");
  const session = diskExplorer;
  if (!session || !$("image-partition").value) { container.replaceChildren(); return; }

  function folder(path, name, depth) {
    const branch = session.tree.get(path);
    const selected = path === session.path;
    const safePath = escapeHtml(path);
    const safeName = escapeHtml(name);
    const indentation = ` style="--folder-depth:${depth}"`;
    const row = `<div class="disk-folder-row${selected ? " sel" : ""}"${indentation}>
      <button type="button" class="disk-folder-toggle" data-disk-toggle="${safePath}" aria-expanded="${Boolean(branch?.open)}" aria-label="${branch?.open ? "Collapse" : "Expand"} ${safeName}">${branch?.open ? "▾" : "▸"}</button>
      <button type="button" class="disk-folder-name" data-disk-folder="${safePath}" title="${safePath}"${selected ? ' aria-current="location"' : ""}>${safeName}</button>
    </div>`;
    if (!branch?.open) return row;
    const children = branch.entries.map(entry => folder(diskPath(path, entry.name), entry.name, depth + 1)).join("");
    const status = branch.loading ? "Reading folders…" : branch.error || "";
    const retry = branch.error ? ` <button type="button" class="btn" data-disk-retry="${safePath}">Retry</button>` : "";
    const note = status ? `<div class="disk-folder-note" style="--folder-depth:${depth + 1}">${escapeHtml(status)}${retry}</div>` : "";
    const more = branch.next !== null && !status ? `<button type="button" class="disk-folder-next" data-disk-more="${safePath}" style="--folder-depth:${depth + 1}">More folders…</button>` : "";
    return row + children + note + more;
  }

  const active = document.activeElement;
  const focusAttribute = ["data-disk-folder", "data-disk-toggle", "data-disk-more", "data-disk-retry"]
    .find(attribute => active?.hasAttribute(attribute));
  const focusPath = focusAttribute && active.getAttribute(focusAttribute);
  container.innerHTML = folder("/", "Root", 0);
  if (focusAttribute) {
    const restored = [...container.querySelectorAll(`[${focusAttribute}]`)]
      .find(button => button.getAttribute(focusAttribute) === focusPath);
    restored?.focus({ preventScroll: true });
  }
}

let diskFilterTimer;

async function readDiskDirectory(offset = 0) {
  window.clearTimeout(diskFilterTimer);
  const session = diskExplorer;
  if (!session) return;
  const { path, sort, descending } = session;
  const locked = diskPartitionLocked(session);
  const available = Boolean(diskImage() && $("image-partition").value && !locked);
  const request = session.directoryRequest = {};
  session.entries = [];
  session.offset = offset;
  $("image-entries").replaceChildren();
  $("image-count").textContent = "";
  $("image-prev").hidden = $("image-next").hidden = true;
  selectDiskEntry(null);
  updateDiskGridControls(available);
  if (!available) {
    if (locked) $("image-source").value = diskImage().source;
    $("image-status").textContent = locked ? "Enter the BitLocker recovery key and select Open image."
      : "Open an E01 or raw image mounted on Host.";
    return;
  }
  const q = $("image-filter").value.trim();
  const kind = $("image-kind").value;
  $("image-status").textContent = "Reading the directory…";
  try {
    const result = await api(diskFilesURL(session, path, { offset, q, kind, sort, descending }), imageReadOptions(session));
    if (!diskExplorerCurrent(session) || session.directoryRequest !== request) return;
    session.next = result.next;
    session.entries = result.entries;
    $("image-prev").hidden = !offset;
    $("image-next").hidden = result.next === null;
    renderDiskEntries();
    const count = result.entries.length;
    $("image-count").textContent = count ? `${offset + 1}–${offset + count} entries` : "";
    $("image-status").textContent = count ? "" : q || kind ? "No entries match the filter." : "This folder is empty.";
  } catch (error) {
    if (diskExplorerCurrent(session) && session.directoryRequest === request) {
      $("image-status").textContent = error.message;
      $("image-prev").hidden = !offset;
    }
  }
}

function diskDate(date) {
  return date ? date.replace("T", " ").replace(/\+00:00$/, "") : "—";
}

function renderDiskEntries() {
  $("image-entries").innerHTML = diskExplorer.entries.map((entry, index) => {
    const { name, kind, size, created, modified } = entry;
    const label = escapeHtml(name);
    const folder = kind === "directory";
    const cell = folder ? `<button type="button" class="disk-directory" data-image-dir="${index}" title="${label}">${label}/</button>` : label;
    const actions = kind === "file" ? `<button type="button" class="btn" data-image-preview="${index}">Preview</button>
      <button type="button" class="btn" data-image-file="${index}">Collect</button>` : "";
    return `<tr data-image-entry="${index}" data-image-kind="${escapeHtml(kind)}">
      <td title="${label}">${cell}</td><td>${escapeHtml(kind)}</td>
      <td class="disk-size">${kind === "file" ? size.toLocaleString() : "—"}</td>
      <td>${escapeHtml(diskDate(created))}</td><td>${escapeHtml(diskDate(modified))}</td><td>${actions}</td></tr>`;
  }).join("");
  $("image-grid-body").scrollTop = 0;
}

function selectDiskEntry(entry) {
  const session = diskExplorer;
  if (session?.selected?.entry === entry || (!session?.selected && !entry && $("image-selection").hidden)) return;
  const selection = entry ? { entry, path: diskPath(session.path, entry.name) } : null;
  if (session) session.selected = selection;
  for (const row of $("image-entries").rows) {
    row.classList.toggle("sel", Boolean(entry) && session.entries[Number(row.dataset.imageEntry)] === entry);
  }
  $("image-selection").hidden = !entry;
  $("image-preview").hidden = true;
  $("image-file-status").textContent = $("image-preview-status").textContent = "";
  if (entry) {
    $("image-selection-path").textContent = selection.path;
    $("image-selection-meta").textContent = [
      entry.kind, entry.kind === "file" ? `${entry.size.toLocaleString()} bytes` : "",
      entry.created ? `Created ${diskDate(entry.created)} UTC` : "",
      entry.modified ? `Modified ${diskDate(entry.modified)} UTC` : "",
    ].filter(Boolean).join(" · ");
  }
}

function imageHexDump(content) {
  const bytes = content.split(" ");
  const rows = [];
  for (let offset = 0; offset < bytes.length; offset += 16) {
    const group = bytes.slice(offset, offset + 16);
    const printable = group.map(hex => {
      const value = parseInt(hex, 16);
      return value >= 32 && value < 127 ? String.fromCharCode(value) : ".";
    }).join("");
    rows.push(`${offset.toString(16).padStart(8, "0")}  ${group.join(" ").padEnd(47)}  ${printable}`);
  }
  return rows.join("\n");
}

async function previewDiskEntry(session, selection) {
  const panel = $("image-preview");
  panel.hidden = true;
  $("image-preview-status").textContent = `Reading ${selection.entry.name}…`;
  const current = () => diskExplorerCurrent(session) && session.selected === selection;
  try {
    const params = new URLSearchParams({ partition: $("image-partition").value, path: selection.path });
    const sample = await api(`${diskImageURL(session)}/preview?${params}`, imageReadOptions(session));
    if (!current()) return;
    panel.textContent = (sample.binary ? imageHexDump(sample.content) : sample.content) + (sample.truncated ? "\n[…]" : "");
    panel.classList.toggle("binary-preview", sample.binary);
    $("image-preview-title").textContent = `${selection.entry.name} · ${sample.binary ? "Hexadecimal preview" : "Text preview"}`;
    panel.hidden = false;
    $("image-preview-status").textContent = "";
  } catch (error) {
    if (current()) $("image-preview-status").textContent = error.message;
  }
}

async function collectDiskEntry(session, selection, button) {
  button.disabled = true;
  $("image-file-status").textContent = "Copying and hashing the evidence…";
  const current = () => diskExplorerCurrent(session) && session.selected === selection;
  try {
    const result = await apiPost(`${diskImageURL(session)}/files`,
      { partition: Number($("image-partition").value), path: selection.path, recovery_key: session.keys.get($("image-list").value) });
    if (!current()) return;
    const link = document.createElement("a");
    link.textContent = "Download case copy";
    link.href = url(`/api/cases/${session.caseId}/disk-files/${result.id}`);
    $("image-file-status").replaceChildren(`Collected ${result.name} · SHA-256 ${result.sha256} · `, link);
  } catch (error) {
    if (current()) $("image-file-status").textContent = error.message;
  } finally {
    button.disabled = false;
  }
}

function addAnalysedDisk(caseId, image) {
  const session = diskExplorer;
  if (!image || session?.caseId !== caseId || session.images.some(item => item.id === image.id)) return;
  session.images.push(image);
  if (diskImage()) $("image-list").add(new Option(image.name, image.id));
  else updateDiskImages(image.id);
}

async function registerDiskImage(event) {
  event.preventDefault();
  const session = diskExplorer;
  const source = $("image-source").value.trim();
  if (!source || !session) return;
  const key = $("image-recovery-key").value;
  $("image-recovery-key").value = "";
  $("image-open").disabled = true;
  $("image-status").textContent = "Opening the image read-only…";
  try {
    const image = await apiPost(`/api/cases/${session.caseId}/disk-images`, { source, recovery_key: key });
    if (!diskExplorerCurrent(session)) return;
    if (key && image.partitions.some(p => p.bitlocker && !p.locked)) session.keys.set(image.id, key);
    else session.keys.delete(image.id);
    const index = session.images.findIndex(item => item.id === image.id);
    if (index >= 0) session.images[index] = image;
    else session.images.push(image);
    $("image-source").value = "";
    updateDiskImages(image.id);
  } catch (error) {
    if (diskExplorerCurrent(session)) $("image-status").textContent = error.message;
  } finally {
    if (diskExplorerCurrent(session)) $("image-open").disabled = false;
  }
}

document.addEventListener("DOMContentLoaded", () => {
  window.addEventListener("resize", revealDiskFolder);
  $("disk-browse").addEventListener("click", openDiskExplorer);
  $("image-open-form").addEventListener("submit", registerDiskImage);
  $("image-list").addEventListener("change", selectDiskImage);
  $("image-partition").addEventListener("change", resetDiskPartition);
  $("image-analyse").addEventListener("click", () => {
    const image = diskImage();
    if (image?.source) openDiskDialog(image.source, "image", image.id);
  });
  $("image-up").addEventListener("click", () => navigateDiskFolder(diskExplorer.path.slice(0, diskExplorer.path.lastIndexOf("/")) || "/"));
  $("image-back").addEventListener("click", () => moveDiskHistory(-1));
  $("image-forward").addEventListener("click", () => moveDiskHistory(1));
  $("image-prev").addEventListener("click", () => readDiskDirectory(Math.max(0, diskExplorer.offset - DISK_DIRECTORY_PAGE)));
  $("image-next").addEventListener("click", () => readDiskDirectory(diskExplorer.next));
  $("image-filter").addEventListener("input", () => {
    if (!diskExplorer) return;
    diskExplorer.directoryRequest = null;
    $("image-prev").hidden = $("image-next").hidden = true;
    window.clearTimeout(diskFilterTimer);
    diskFilterTimer = window.setTimeout(() => readDiskDirectory(), 180);
  });
  $("image-kind").addEventListener("change", () => readDiskDirectory());
  $("image-breadcrumb").addEventListener("click", event => {
    const button = event.target.closest("[data-disk-crumb]");
    if (button) navigateDiskFolder(button.dataset.diskCrumb);
  });
  $("image-tree-toggle").addEventListener("click", event => {
    const tree = $("image-folders");
    tree.hidden = !tree.hidden;
    event.currentTarget.setAttribute("aria-expanded", String(!tree.hidden));
  });
  $("image-tree").addEventListener("click", event => {
    const button = event.target.closest("button");
    if (!button) return;
    const { diskFolder, diskToggle, diskMore, diskRetry } = button.dataset;
    if (diskFolder) navigateDiskFolder(diskFolder);
    else if (diskMore) loadDiskBranch(diskMore, true);
    else if (diskRetry) loadDiskBranch(diskRetry, diskExplorer.tree.get(diskRetry).retryAppend);
    else if (diskToggle) {
      const branch = diskExplorer.tree.get(diskToggle);
      if (branch) { branch.open = !branch.open; renderDiskTree(); }
      else loadDiskBranch(diskToggle);
    }
  });
  $("image-grid-body").addEventListener("click", event => {
    const header = event.target.closest("[data-image-sort]");
    if (header) {
      const sort = header.dataset.imageSort;
      diskExplorer.descending = sort === diskExplorer.sort && !diskExplorer.descending;
      diskExplorer.sort = sort;
      readDiskDirectory();
      return;
    }
    const row = event.target.closest("[data-image-entry]");
    if (!row) return;
    const session = diskExplorer;
    const entry = session.entries[Number(row.dataset.imageEntry)];
    if (event.target.closest("[data-image-dir]")) {
      navigateDiskFolder(diskPath(session.path, entry.name));
      if (event.detail === 0) $("image-grid-body").focus();
      return;
    }
    selectDiskEntry(entry);
    const preview = event.target.closest("[data-image-preview]");
    const collect = event.target.closest("[data-image-file]");
    if (preview) previewDiskEntry(session, session.selected);
    if (collect) collectDiskEntry(session, session.selected, collect);
  });
  $("image-entries").addEventListener("dblclick", event => {
    const row = event.target.closest("[data-image-entry]");
    if (!row || event.target.closest("button")) return;
    const session = diskExplorer;
    const entry = session.entries[Number(row.dataset.imageEntry)];
    if (entry.kind === "directory") navigateDiskFolder(diskPath(session.path, entry.name));
    else if (entry.kind === "file") previewDiskEntry(session, session.selected);
  });
  resetDiskExplorer();
});
