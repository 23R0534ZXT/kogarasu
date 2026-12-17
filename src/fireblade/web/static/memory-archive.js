/* Select one image from an archive that Host already preserved as evidence. */
function looksLikeMemoryArchive(source) {
  return Boolean(source && !source.archive && (source.archive_format || /\.(zip|tar|gz|tgz)$/i.test(source.name)));
}

function createMemoryArchiveWorkflow({ endpoint, currentCaseId, onCatalog, onImported }) {
  const modal = $("memory-archive-modal");
  const member = $("memory-archive-member");
  const targetOs = $("memory-archive-os");
  const destination = $("memory-archive-destination");
  const status = $("memory-archive-status");
  const submit = $("memory-archive-submit");
  const closeButton = $("memory-archive-close");
  let active;

  function isCurrent(request) {
    return active === request && currentCaseId() === request.caseId && modal.classList.contains("show");
  }

  function reset() {
    active?.listing.abort();
    active = undefined;
    modal.classList.remove("show");
  }

  function close() {
    reset();
    $("memory-image-menu").querySelector("summary").focus();
  }

  function updateSelection() {
    const item = active?.members?.get(member.value);
    $("memory-archive-member-size").textContent = item ? `${item.name} · ${item.size.toLocaleString()} bytes` : "";
    submit.disabled = !item || active.busy;
  }

  async function open(caseId, source, { os = source.os, storage = "" } = {}) {
    const path = `${endpoint(caseId)}/sources/${encodeURIComponent(source.id)}/members`;
    active?.listing.abort();
    const listing = new AbortController();
    const request = active = { caseId, path, busy: false, listing };
    $("memory-archive-origin").textContent = [source.name, `${source.size.toLocaleString()} bytes`,
      source.sha256 && `SHA-256 ${source.sha256}`].filter(Boolean).join(" · ");
    member.replaceChildren(new Option("Choose a member…", ""));
    member.disabled = true;
    targetOs.value = os;
    targetOs.disabled = false;
    destination.replaceChildren(new Option("Case storage", ""));
    destination.disabled = false;
    status.textContent = "Reading the verified archive…";
    updateSelection();
    modal.classList.add("show");
    $("memory-archive-title").focus();

    const [inventory, locations] = await Promise.allSettled([
      api(path, { signal: listing.signal }),
      api(`/api/cases/${encodeURIComponent(caseId)}/import-destinations`, { signal: listing.signal }),
    ]);
    if (!isCurrent(request)) return;
    if (locations.status === "fulfilled") {
      for (const item of locations.value) {
        if (!item.id) continue;
        const option = new Option(item.available ? item.name : `${item.name} (${item.reason || "unavailable"})`, item.id);
        option.disabled = !item.available;
        destination.add(option);
      }
      if ([...destination.options].some(option => option.value === storage && !option.disabled)) destination.value = storage;
    }
    if (inventory.status === "rejected") {
      status.textContent = inventory.reason.message;
      return;
    }
    if (inventory.value.source_id !== source.id || !Array.isArray(inventory.value.members)) {
      status.textContent = "Host returned an unexpected archive inventory.";
      return;
    }
    const { format, members } = inventory.value;
    request.members = new Map(members.map(item => [item.id, item]));
    onCatalog(source.id);
    for (const item of members) member.add(new Option(item.name, item.id));
    if (members.length) {
      member.disabled = false;
      status.textContent = `${format.toUpperCase()} archive · ${members.length} ${members.length === 1 ? "candidate" : "candidates"}`;
      member.focus();
    } else status.textContent = "The archive has no importable memory image members.";
  }

  async function importMember(event) {
    event.preventDefault();
    const request = active;
    if (!request || !isCurrent(request) || request.busy || !request.members?.has(member.value)) return;
    const selection = { member_id: member.value, os: targetOs.value, destination: destination.value };
    request.busy = true;
    member.disabled = targetOs.disabled = destination.disabled = true;
    updateSelection();
    status.textContent = "Importing and verifying the selected image…";
    try {
      const source = await apiPost(request.path, selection);
      if (!isCurrent(request)) {
        rememberMessage(`Memory image ${source.name} added to its case.`);
        return;
      }
      reset();
      onImported(source);
      $("memory-source").focus();
    } catch (error) {
      if (isCurrent(request)) status.textContent = error.message;
    } finally {
      if (isCurrent(request)) {
        request.busy = false;
        member.disabled = targetOs.disabled = destination.disabled = false;
        updateSelection();
      }
    }
  }

  member.addEventListener("change", updateSelection);
  $("memory-archive-form").addEventListener("submit", importMember);
  closeButton.addEventListener("click", close);
  modal.addEventListener("keydown", event => {
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      close();
    } else if (event.key === "Tab") {
      const controls = [member, targetOs, destination, submit, closeButton].filter(control => !control.disabled);
      const focused = controls.indexOf(document.activeElement);
      if (event.shiftKey ? focused <= 0 : focused === controls.length - 1) {
        event.preventDefault();
        controls[event.shiftKey ? controls.length - 1 : 0].focus();
      }
    }
  });
  return { open, reset };
}
