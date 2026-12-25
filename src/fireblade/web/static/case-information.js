/* Each archive has its own receipt. Only the analyst and contents are editable. */
const caseInformation = (() => {
  const panel = $("case-information-modal");
  let active;
  function current(request) { return active === request && panel.classList.contains("show"); }

  function unavailable(info) {
    const missing = info.unavailable_destinations || [];
    return missing.length ? `Import storage unavailable: ${missing.join(", ")}.` : "";
  }

  function show(receipts) {
    const list = $("case-info-archives");
    list.replaceChildren();
    if (!receipts.length) list.textContent = "No archive imports recorded in this case.";
    for (const receipt of receipts) {
      const field = document.createElement("fieldset");
      const name = document.createElement("legend");
      name.textContent = receipt.name;
      const size = document.createElement("p");
      size.textContent = "Size · " + (receipt.size == null ? "Not recorded" : receipt.size.toLocaleString("en") + " bytes");
      const hash = document.createElement("p");
      const digest = document.createElement("code");
      digest.textContent = receipt.sha256 || "Not recorded";
      hash.append("SHA-256 · ", digest);
      const label = document.createElement("label");
      label.textContent = "Archive contents";
      const description = document.createElement("textarea");
      description.id = "case-info-description-" + receipt.key;
      description.dataset.receipt = receipt.key;
      description.maxLength = 4000;
      description.rows = 2;
      label.htmlFor = description.id;
      description.value = receipt.description;
      field.append(name, size, hash, label, description);
      list.append(field);
    }
  }

  async function open(target) {
    if (!target) { say("Select a case to view its information.", true); return; }
    const request = active = { path: "/api/cases/" + encodeURIComponent(target.id) + "/information" };
    $("case-info-title").textContent = "Case information — " + target.name;
    $("case-info-status").textContent = "Loading import records…";
    $("case-info-analyst").value = "";
    $("case-info-analyst").disabled = true;
    $("case-info-save").disabled = true;
    $("case-info-archives").replaceChildren();
    panel.classList.add("show");
    try {
      const info = await api(request.path);
      if (!current(request)) return;
      request.revision = info.revision;
      $("case-info-analyst").value = info.analyst;
      $("case-info-analyst").disabled = false;
      show(info.archives);
      $("case-info-save").disabled = false;
      $("case-info-status").textContent = unavailable(info);
      $("case-info-analyst").focus();
    } catch (error) {
      if (current(request)) $("case-info-status").textContent = error.message;
    }
  }

  async function save() {
    const request = active;
    if (!request?.revision || !current(request)) return;
    const descriptions = {};
    for (const input of panel.querySelectorAll("textarea[data-receipt]")) descriptions[input.dataset.receipt] = input.value;
    const payload = { revision: request.revision, analyst: $("case-info-analyst").value, descriptions };
    $("case-info-save").disabled = true;
    try {
      const saved = await api(request.path, {method: "PUT", headers: {"Content-Type": "application/json"}, body: JSON.stringify(payload)});
      if (!current(request)) return;
      request.revision = saved.revision;
      $("case-info-status").textContent = ["Case information saved.", unavailable(saved)].filter(Boolean).join(" ");
    } catch (error) {
      if (current(request)) $("case-info-status").textContent = error.message;
    } finally {
      if (current(request)) $("case-info-save").disabled = false;
    }
  }
  return { open, save };
})();
