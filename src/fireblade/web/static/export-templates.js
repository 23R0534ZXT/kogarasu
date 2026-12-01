/* Optional Office templates selected for the current export. */
"use strict";

const exportTemplateControls = new Map();
const exportTemplateUploads = new Map();

function exportTemplateSlot(control) {
  return `${control.selection.caseId}/${control.panel.dataset.exportTemplate}`;
}

function templateControlsInSlot(slot) {
  return [...exportTemplateControls.values()].filter(control => exportTemplateSlot(control) === slot);
}

function renderExportTemplate(control) {
  const { choose, clear, name, message, selection } = control;
  const uploading = exportTemplateUploads.has(exportTemplateSlot(control));
  choose.textContent = selection.template ? "Replace template…" : "Import a template…";
  choose.disabled = !selection.caseId || uploading;
  clear.hidden = !selection.template;
  clear.disabled = uploading;
  name.textContent = selection.template?.name || "Generic layout";
  name.title = selection.template?.name || "";
  message.textContent = uploading ? "Importing template…" : selection.status || "";
}

function resetExportTemplate(id, caseId) {
  const control = exportTemplateControls.get(id);
  control.selection = { caseId };
  control.input.value = "";
  renderExportTemplate(control);
}

function exportTemplateOptions(id, caseId) {
  const control = exportTemplateControls.get(id);
  const { selection } = control;
  if (selection.caseId !== caseId) return {};
  const uploading = exportTemplateUploads.get(exportTemplateSlot(control));
  if (uploading && (uploading === selection || selection.template)) {
    say("Wait for the template to finish importing", true);
    return null;
  }
  return selection.template ? { template_token: selection.template.token } : {};
}

async function uploadExportTemplate(control, file) {
  const { panel, selection } = control;
  const slot = exportTemplateSlot(control);
  if (!selection.caseId || exportTemplateUploads.has(slot)) return;
  exportTemplateUploads.set(slot, selection);
  selection.status = "";
  templateControlsInSlot(slot).forEach(renderExportTemplate);
  try {
    const body = new FormData();
    body.append("file", file);
    const path = `/api/cases/${selection.caseId}/export-templates/${panel.dataset.exportTemplate}`;
    const response = await fetch(url(path), { method: "POST", body });
    const result = await response.json().catch(() => ({}));
    if (!response.ok || !result.token) {
      throw new Error(typeof result.detail === "string" ? result.detail : "Please choose a valid Office template.");
    }
    for (const target of templateControlsInSlot(slot)) {
      const current = target.selection;
      if (current === selection) {
        current.template = { token: result.token, name: result.name || file.name };
      } else if (current.template && current.template.token !== result.token) {
        current.template = null;
        current.status = "The template was replaced in another export. Import it again to use it here.";
      } else {
        continue;
      }
      target.panel.dispatchEvent(new Event("export-template-change"));
    }
  } catch (error) {
    selection.status = `Template import failed. ${error.message}`;
  } finally {
    exportTemplateUploads.delete(slot);
    templateControlsInSlot(slot).forEach(renderExportTemplate);
  }
}

function wireExportTemplates() {
  const markup = $("export-template-controls");
  for (const panel of document.querySelectorAll("[data-export-template]")) {
    panel.append(markup.content.cloneNode(true));
    const control = {
      panel,
      input: panel.querySelector('input[type="file"]'),
      choose: panel.querySelector(".export-template-choose"),
      clear: panel.querySelector(".export-template-clear"),
      name: panel.querySelector(".export-template-name"),
      message: panel.querySelector(".export-template-status"),
    };
    exportTemplateControls.set(panel.id, control);
    const { input, choose, clear } = control;
    input.accept = panel.dataset.extension;
    input.id = `${panel.id}-file`;
    choose.addEventListener("click", () => input.click());
    input.addEventListener("change", () => {
      const file = input.files[0];
      input.value = "";
      if (file) uploadExportTemplate(control, file);
    });
    clear.addEventListener("click", () => {
      resetExportTemplate(panel.id, control.selection.caseId);
      panel.dispatchEvent(new Event("export-template-change"));
      choose.focus();
    });
    resetExportTemplate(panel.id);
  }
}
