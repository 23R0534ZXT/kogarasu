/* One directory for local Help and the public project site. The catalogue contains only shipped controls. */
(() => {
  "use strict";
  const loaded = new Map();
  const element = (tag, className, value) => {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (value) node.textContent = value;
    return node;
  };
  const normalize = value => String(value).toLowerCase().normalize("NFKD")
    .replace(/\p{M}/gu, "").replace(/œ/g, "oe").replace(/æ/g, "ae").replace(/[^\p{L}\p{N}]+/gu, " ").trim();

  function getFeatures(source) {
    if (!loaded.has(source)) {
      loaded.set(source, fetch(source).then(response => {
        if (!response.ok) throw new Error("Catalogue unavailable");
        return response.json();
      }).then(({features}) => features.map(feature => ({
        feature,
        name: normalize(feature.name),
        aliases: normalize(feature.aliases.join(" ")),
        text: normalize([feature.workspace, feature.purpose, ...feature.where, feature.description, ...feature.includes].join(" "))
      }))).catch(error => {
        loaded.delete(source);
        throw error;
      }));
    }
    return loaded.get(source);
  }

  function featureCard(feature, navigate) {
    const item = element("article", "fd-card");
    item.append(element("h4", "", feature.name));
    if (feature.description) item.append(element("p", "fd-description", feature.description));
    item.append(element("p", "fd-path", feature.where[0]));
    if (feature.where.length > 1 || feature.includes.length) {
      const details = element("details", "fd-more");
      details.append(element("summary", "", "Locations and controls"));
      const list = element("ul");
      for (const path of feature.where.slice(1)) list.append(element("li", "", path));
      if (feature.includes.length) list.append(element("li", "", feature.includes.join(" · ")));
      details.append(list);
      item.append(details);
    }
    const action = navigate?.(feature);
    if (action) {
      const button = element("button", "fd-go", action.label);
      button.type = "button";
      button.addEventListener("click", action.open);
      item.append(button);
    }
    return item;
  }

  function mount(container, source, navigate) {
    const toolbar = element("div", "fd-toolbar");
    const findLabel = element("label", "fd-find", "Search features");
    const input = element("input");
    input.type = "search";
    input.placeholder = "Try bookmarks, BitLocker, or SHA-256";
    input.autocomplete = "off";
    findLabel.append(input);
    const groupLabel = element("label", "fd-group-label", "Group by");
    const select = element("select");
    for (const [value, name] of [["workspace", "Workspace"], ["purpose", "Purpose"], ["none", "All features"]]) {
      select.add(new Option(name, value));
    }
    groupLabel.append(select);
    toolbar.append(findLabel, groupLabel);
    const status = element("p", "fd-count", "Loading features…");
    status.setAttribute("role", "status");
    const results = element("div", "fd-results");
    container.replaceChildren(toolbar, status, results);
    let entries;
    let expanded = new Set();

    function render() {
      if (!entries) return;
      const words = normalize(input.value).split(" ").filter(Boolean);
      const matches = [];
      for (const entry of entries) {
        let rank = 0;
        for (const word of words) {
          if (entry.name.includes(word)) rank += 4;
          else if (entry.aliases.includes(word)) rank += 2;
          else if (entry.text.includes(word)) rank += 1;
          else { rank = -1; break; }
        }
        if (rank >= 0) matches.push({feature: entry.feature, rank});
      }
      matches.sort((a, b) => b.rank - a.rank || a.feature.name.localeCompare(b.feature.name, "en"));
      results.replaceChildren();
      status.textContent = words.length
        ? `${matches.length} of ${entries.length} features`
        : `${entries.length} features`;
      if (!matches.length) {
        results.append(element("p", "fd-empty", "No matching features. Try a shorter name or another term."));
        return;
      }
      const groups = new Map();
      for (const {feature} of matches) {
        const name = select.value === "none" ? "All features" : feature[select.value];
        if (!groups.has(name)) groups.set(name, []);
        groups.get(name).push(feature);
      }
      for (const [name, features] of [...groups].sort(([a],[b]) => a.localeCompare(b, "en"))) {
        const group = element("details", "fd-group");
        const summary = element("summary");
        summary.append(element("span", "", name), element("span", "fd-group-count", String(features.length)));
        const cards = element("div", "fd-cards");
        group.append(summary, cards);
        function showCards() {
          if (group.open && !cards.childElementCount) {
            cards.append(...features.map(feature => featureCard(feature, navigate)));
          }
        }
        group.open = Boolean(words.length || select.value === "none" || expanded.has(name));
        showCards();
        group.addEventListener("toggle", () => {
          showCards();
          if (!group.isConnected || words.length) return;
          if (group.open) expanded.add(name);
          else expanded.delete(name);
        });
        results.append(group);
      }
    }
    function refresh() {
      getFeatures(source).then(data => { entries = data; render(); }).catch(() => {
        status.textContent = "The feature directory could not be loaded.";
        const retry = element("button", "fd-go", "Retry");
        retry.type = "button";
        retry.addEventListener("click", refresh);
        results.replaceChildren(retry);
      });
    }
    input.addEventListener("input", render);
    select.addEventListener("change", () => { expanded = new Set(); render(); });
    refresh();
    return { search(query) { input.value = query; render(); }, focus() { input.focus(); } };
  }
  window.featureDirectory = {mount};

  const form = document.getElementById("feature-menu-form");
  if (!form) return;
  const helpButton = document.querySelector('[data-menu="help"]');
  const menuInput = form.querySelector('input[type="search"]');
  const dialog = element("dialog", "fd-dialog");
  dialog.id = "feature-dialog";
  dialog.setAttribute("aria-labelledby", "feature-dialog-title");
  const heading = element("h2", "", "Feature directory");
  heading.id = "feature-dialog-title";
  const dismiss = element("button", "btn", "Close");
  dismiss.type = "button";
  dismiss.addEventListener("click", () => dialog.close());
  const titleBar = element("header", "fd-titlebar");
  titleBar.append(heading, dismiss);
  const contents = element("div", "fd-content");
  dialog.append(titleBar, contents);
  document.body.append(dialog);

  // The driver can display the same paths even when no case container is running.
  const tabs = {"Cases":"cases","Imports":"imports","Disk explorer":"disks","Analyses":"analyses",
    "Files & recovery":"recovery","Memory":"memory",
    "Timeline":"timeline","Findings":"graph","Actions & tracking":"actions"};
  let restoreMenuFocus = true;
  function leaveForAction() {
    restoreMenuFocus = false;
    dialog.close();
  }
  function navigation(feature) {
    if (!helpButton) return null;
    const command = feature.action;
    if (["shortcuts", "palette"].includes(command)) {
      return {label: `Open ${feature.name}`, open() { leaveForAction(); act(command); }};
    }
    const tab = tabs[feature.workspace];
    if (!tab && !command) return null;
    if (command === "case-information" && (targetCase() || state.openCase)) {
      return {label: "Open Case information", open() {
        const chosen = targetCase() || state.openCase;
        leaveForAction();
        caseInformation.open(chosen);
      }};
    }
    if (!state.openCase && (tab || command)) {
      return {label: "Open case library", open() { leaveForAction(); showTab("cases"); document.getElementById("tab-cases").focus(); }};
    }
    if (command === "checklist-evidence") {
      return {label: "Open evidence by investigation area", open() { leaveForAction(); checklistEvidence.openChecklist(); }};
    }
    if (["analyst", "tagged", "correlations"].includes(command)) {
      return {label: `Open ${feature.name}`, open() {
        leaveForAction();
        const scope = document.getElementById("graph-scope");
        if ([...scope.options].some(option => option.value === command)) scope.value = command;
        showTab("graph");
        scope.focus();
      }};
    }
    const target = ["imports","disks","analyses","timeline","hayabusa","ioc","actions"].includes(command) ? command : tab;
    if (target) return {label: `Open ${feature.workspace}`, open() { leaveForAction(); showTab(target); document.querySelector('[role="tab"][aria-selected="true"]')?.focus(); }};
    return null;
  }

  let directory;
  function open(query = "") {
    restoreMenuFocus = true;
    if (helpButton) closeMenus();
    if (!directory) {
      const source = helpButton ? url("/api/features") : "/api/features";
      directory = mount(contents, source, navigation);
    }
    if (!dialog.open) dialog.showModal();
    directory.search(query);
    directory.focus();
  }
  form.addEventListener("submit", event => { event.preventDefault(); open(menuInput.value); });
  form.addEventListener("keydown", event => {
    if (event.key !== "Escape") event.stopPropagation();
  });
  dialog.addEventListener("keydown", event => {
    event.stopPropagation();
    if (event.key === "Escape") { event.preventDefault(); dialog.close(); }
  });
  dialog.addEventListener("close", () => { if (restoreMenuFocus) (helpButton || menuInput).focus(); });
  window.featureHelp = {open};
})();
