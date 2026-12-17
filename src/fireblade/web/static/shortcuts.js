/* One set of bindings per browser. The command keeps its normal case and selection checks. */
const keyboardShortcuts = (() => {
  const storageKey = "kogarasu.keyboard.v1";
  const defaults = {
    "import-file": "Ctrl+O", "import-folder": "Ctrl+Shift+I", "case-save": "Ctrl+S",
    "export-csv": "Ctrl+Shift+E", "global-search": "Ctrl+F", palette: "Ctrl+K",
    "mark-selection": "Ctrl+Alt+B", "view:analyses": "Alt+1", "view:timeline": "Alt+2",
    "view:actions": "Alt+3",
  };
  const reserved = new Set(["Ctrl+A", "Ctrl+C", "Ctrl+V", "Ctrl+X", "Ctrl+Z", "Ctrl+Y", "Ctrl+M",
    "Ctrl+T", "Ctrl+L", "Ctrl+W", "Ctrl+N", "Ctrl+R", "Ctrl+P", "Ctrl+D", "Ctrl+H",
    "Ctrl+J", "Ctrl+U", "Ctrl+Shift+T", "Ctrl+Shift+N", "Ctrl+Shift+W", "Ctrl+Shift+J",
    "Ctrl+Shift+C", "Alt+F4", ...Array.from({ length: 10 }, (_, n) => "Ctrl+" + n)]);
  const fixed = new Set(["shortcuts", "copy-row", "expand-groups", "collapse-groups", "refresh-cases"]);
  const gridCommands = new Set(["pin-active-left", "pin-active-right", "unpin-active-left",
    "unpin-active-right", "select-entire-row"]);
  const controls = {
    "grid-timeline": ["#grid-timeline-toggle", "Show or hide the grid timeline"],
    "grid-wrap": ["[data-grid-wrap]", "Wrap grid text…"],
    "memory-investigate": ["#memory-investigate", "Show Memory Investigate"],
    "memory-explore": ["#memory-explore", "Show Memory Explore"],
    "memory-extracted": ["#memory-files-tab", "Show Memory Extracted files"],
  };
  let overrides = {};
  let options = new Map();

  function combination(event) {
    if (event.isComposing || event.getModifierState?.("AltGraph")) return "";
    const key = event.key.toUpperCase();
    if (!/^[A-Z0-9]$/.test(key) || !(event.ctrlKey || event.metaKey || event.altKey)) return "";
    return [event.ctrlKey || event.metaKey ? "Ctrl" : "", event.altKey ? "Alt" : "",
      event.shiftKey ? "Shift" : "", key].filter(Boolean).join("+");
  }

  function commands() {
    const result = new Map();
    for (const node of document.querySelectorAll(
      '.menubar .menu [data-act], #grid-menu [data-act], #row-menu [data-act="select-entire-row"]'
    )) {
      const key = node.dataset.act;
      if (fixed.has(key) || result.has(key)) continue;
      const label = node.cloneNode(true);
      label.querySelector(".key")?.remove();
      result.set(key, node.getAttribute("aria-label") || label.textContent.trim());
    }
    for (const key of ["analyses", "timeline", "actions", "imports", "cases", "disks", "memory", "search-results"]) {
      const tab = document.querySelector('#doctabs [data-tab="' + key + '"]');
      if (tab) result.set("view:" + key, "Show " + tab.textContent.trim());
    }
    for (const [key, [, label]] of Object.entries(controls)) result.set(key, label);
    for (const [key, label] of [
      ["import-file", "Import a file"], ["import-folder", "Parse a folder"],
      ["unpin-active-left", "Unpin left"], ["unpin-active-right", "Unpin right"],
    ]) {
      result.set(key, label);
    }
    return result;
  }

  function binding(key) { return Object.hasOwn(overrides, key) ? overrides[key] : defaults[key] || ""; }

  function renderAssigned() {
    const list = $("shortcut-assigned");
    const entries = [...options].filter(([key]) => binding(key)).sort((a, b) => a[1].localeCompare(b[1]));
    list.replaceChildren(...entries.map(([key, label]) => {
      const item = document.createElement("li"), keys = document.createElement("kbd");
      keys.textContent = binding(key);
      item.append(keys, " " + label);
      return item;
    }));
    if (!entries.length) {
      const item = document.createElement("li");
      item.textContent = "No shortcuts assigned.";
      list.append(item);
    }
  }

  function availableControl(key) {
    const selector = controls[key]?.[0];
    if (!selector) return null;
    return [...document.querySelectorAll(selector)].find(node => !node.disabled && node.getClientRects().length);
  }

  function clickControl(key) {
    const node = availableControl(key);
    if (!node) return false;
    node.click();
    return true;
  }

  function hints() {
    for (const node of document.querySelectorAll(".menu [data-act], #import-source-modal [data-act]")) {
      const id = node.dataset.act;
      if (fixed.has(id)) continue;
      let hint = node.querySelector(".key");
      const keys = binding(id);
      if (!keys) { hint?.remove(); continue; }
      if (!hint) {
        hint = document.createElement("span");
        hint.className = "key";
        node.appendChild(hint);
      }
      hint.textContent = keys;
    }
  }

  function changed(value) {
    const id = $("shortcut-command").value;
    if (!options.has(id)) return;
    if (value) {
      const conflict = [...options.keys()].find(other => other !== id && binding(other) === value);
      if (conflict || reserved.has(value) || (value === "Ctrl+K" && id !== "palette")) {
        $("shortcut-feedback").textContent = conflict ? "Already assigned to " + options.get(conflict) + "." :
          "This combination belongs to a browser or grid command.";
        return;
      }
    }
    const next = { ...overrides, [id]: value };
    if (value === (defaults[id] || "")) delete next[id];
    try { localStorage.setItem(storageKey, JSON.stringify(next)); }
    catch (_) { $("shortcut-feedback").textContent = "The browser could not save this shortcut."; return; }
    overrides = next;
    hints();
    renderAssigned();
    $("shortcut-keys").value = value;
    $("shortcut-feedback").textContent = value ? options.get(id) + " uses " + value + "." : "Shortcut cleared.";
  }

  function open() {
    closeModals();
    options = commands();
    const select = $("shortcut-command");
    select.replaceChildren(...[...options].sort((a, b) => a[1].localeCompare(b[1])).map(
      ([key, label]) => new Option(label, key)));
    select.value = "palette";
    $("shortcut-keys").value = binding(select.value);
    $("shortcut-feedback").textContent = "";
    renderAssigned();
    $("shortcuts-modal").classList.add("show");
    select.focus();
  }

  function wire() {
    options = commands();
    try {
      const saved = JSON.parse(localStorage.getItem(storageKey) || "{}");
      overrides = Object.fromEntries(Object.entries(saved).filter(([id, value]) =>
        options.has(id) && typeof value === "string" && value.length < 24));
    } catch (_) { overrides = {}; }
    hints();
    $("shortcut-command").onchange = event => {
      $("shortcut-keys").value = binding(event.target.value);
      $("shortcut-feedback").textContent = "";
    };
    $("shortcut-keys").onkeydown = event => {
      if (["Tab", "Escape"].includes(event.key)) return;
      event.preventDefault();
      event.stopPropagation();
      const keys = combination(event);
      if (keys) { event.target.value = keys; $("shortcut-feedback").textContent = ""; }
      else if (!["Control", "Meta", "Alt", "Shift"].includes(event.key)) {
        $("shortcut-feedback").textContent = "Use Ctrl or Alt and a letter or digit. Shift is optional.";
      }
    };
    $("shortcut-save").onclick = () => changed($("shortcut-keys").value);
    $("shortcut-clear").onclick = () => changed("");
    $("shortcut-default").onclick = () => changed(defaults[$("shortcut-command").value] || "");
  }

  function match(event, onGrid) {
    const chord = combination(event);
    if (!chord || event.defaultPrevented || event.repeat || document.querySelector(".modal.show")) return "";
    const editor = event.target.closest?.("input, textarea, select, [contenteditable]:not([contenteditable=false])");
    if (editor && editor.getClientRects().length) return "";
    const key = [...options.keys()].find(key => binding(key) === chord);
    if (!key || (gridCommands.has(key) && !onGrid) || (controls[key] && !availableControl(key))) return "";
    if (key.startsWith("view:") && $("tab-" + key.slice(5))?.hidden) return "";
    return key;
  }
  return { binding, clickControl, match, open, wire };
})();
