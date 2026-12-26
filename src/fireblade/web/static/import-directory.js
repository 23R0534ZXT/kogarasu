const importDirectory = (() => {
  const panel = $("import-directory-window");
  const body = $("import-directory-body");
  const summary = $("import-directory-summary");
  const review = $("import-directory-review");
  const note = $("import-directory-note");
  const batchSize = 120;
  const fields = ["read", "review", "related", "gaps"];
  let request;
  let trees = [];

  function close() {
    request?.abort();
    request = null;
    trees = [];
    panel.hidden = true;
    body.replaceChildren();
  }

  function counts(node) {
    return [
      `${node.read.toLocaleString()} read`,
      `${node.review.toLocaleString()} to review`,
      node.related ? `${node.related.toLocaleString()} companions or duplicates` : "",
      node.gaps ? `${node.gaps.toLocaleString()} coverage gap(s)` : "",
    ].filter(Boolean).join(" · ");
  }

  function paint() {
    body.replaceChildren();
    const totals = {read: 0, review: 0, related: 0, gaps: 0};
    for (const {nodes, children} of trees) {
      const roots = children.get(null) || [];
      for (const index of roots) {
        for (const field of fields) totals[field] += nodes[index][field];
      }
      const list = document.createElement("ul");
      renderLevel(list, nodes, children, null);
      if (list.childElementCount) body.append(list);
    }
    if (!body.childElementCount) {
      body.textContent = review.checked ? "No branches need review in the recorded inventory." : "No directories were recorded.";
    }
    summary.textContent = counts(totals);
  }

  function renderLevel(list, nodes, children, parent) {
    const branchIds = (children.get(parent) || []).filter(id => !review.checked || nodes[id].review || nodes[id].gaps);
    let offset = 0;
    function showMore() {
      more.remove();
      for (const id of branchIds.slice(offset, offset + batchSize)) {
        const node = nodes[id];
        const li = document.createElement("li");
        const expandable = (children.get(id) || []).some(child => !review.checked || nodes[child].review || nodes[child].gaps);
        const row = document.createElement(expandable ? "summary" : "div");
        row.className = "import-directory-row";
        if (node.review || node.gaps) row.classList.add("has-review");
        const name = document.createElement("strong");
        name.textContent = node.name;
        name.title = node.location || node.name;
        const figures = document.createElement("small");
        figures.textContent = (node.kind === "archive" ? "Archive · " : "") + counts(node);
        row.append(name, figures);
        if (node.reason) {
          const reason = document.createElement("span");
          reason.textContent = node.reason;
          row.append(reason);
        }
        if (expandable) {
          const details = document.createElement("details");
          const branch = document.createElement("ul");
          details.append(row, branch);
          details.addEventListener("toggle", () => {
            if (details.open && !branch.childElementCount) renderLevel(branch, nodes, children, id);
          });
          details.open = parent === null;
          li.append(details);
        } else {
          li.append(row);
        }
        list.append(li);
      }
      offset += batchSize;
      if (offset < branchIds.length) list.append(more);
    }
    const more = document.createElement("li");
    const button = document.createElement("button");
    button.className = "btn";
    button.type = "button";
    button.textContent = "Show more folders";
    button.onclick = showMore;
    more.append(button);
    showMore();
  }

  async function open(caseId, collections, message = "") {
    close();
    const controller = new AbortController();
    request = controller;
    review.checked = false;
    review.disabled = true;
    summary.textContent = "Loading the recorded directory tree…";
    note.textContent = message || "Coverage reflects the entries available to this import.";
    panel.hidden = false;
    try {
      const payload = await apiAbortable(`/api/cases/${caseId}/import-directory-tree`, controller.signal, {collections});
      if (request !== controller) return;
      trees = payload.trees.map(({nodes}) => {
        const children = new Map();
        nodes.forEach((node, id) => {
          if (!children.has(node.parent)) children.set(node.parent, []);
          children.get(node.parent).push(id);
        });
        for (const siblings of children.values()) siblings.sort((a, b) => nodes[a].name.localeCompare(nodes[b].name));
        return {nodes, children};
      });
      review.disabled = false;
      paint();
    } catch (error) {
      if (request === controller) summary.textContent = error.message;
    }
  }

  $("import-directory-close").onclick = close;
  review.onchange = paint;
  // The floating tree covers the row details. Yield to mouse and keyboard
  // users returning to the grid, including the bookmark note editor.
  $("analysis-view").addEventListener("focusin", () => {
    if (!panel.hidden) close();
  });
  panel.addEventListener("keydown", event => {
    if (event.key === "Escape") {
      event.stopPropagation();
      close();
    }
  });
  return {open, close, key: path => path.split(/[\\/]/).pop()};
})();
