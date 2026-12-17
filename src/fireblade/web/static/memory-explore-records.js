/* Browse published memory grids independently of the bounded graph preview. */
const memoryExploreRecords = (() => {
  const panel = $("memory-record-browser");
  const opener = $("memory-record-browser-open");
  const plugin = $("memory-record-plugin");
  const query = $("memory-record-query");
  const previous = $("memory-record-prev");
  const next = $("memory-record-next");
  const status = $("memory-record-status");
  const rows = $("memory-record-rows");
  let endpoint, resolve, openSource, nextPage, request, loaded, history = [{}];
  let appliedQuery = "", appliedResult = "";

  function switchView(show) {
    panel.hidden = !show;
    $("memory-graph-content").hidden = show;
    opener.setAttribute("aria-expanded", String(show));
  }

  function configure(path, reference, open) {
    request?.abort();
    request = undefined;
    endpoint = path;
    resolve = reference;
    openSource = open;
    loaded = false;
    history = [{}];
    nextPage = undefined;
    query.value = appliedQuery = appliedResult = "";
    plugin.replaceChildren(new Option("All plugin results", ""));
    rows.replaceChildren();
    switchView(false);
  }

  function action(cell, label, callback) {
    const control = document.createElement("button");
    control.type = "button";
    control.className = "btn";
    control.textContent = label;
    control.addEventListener("click", callback);
    cell.append(control);
    return control;
  }

  function paint(items) {
    rows.replaceChildren();
    for (const item of items) {
      const row = rows.insertRow();
      const label = row.insertCell();
      label.textContent = item.title;
      label.title = `${item.reference.plugin} · Run ${item.reference.run_id} · Attempt ${item.reference.attempt}`;
      row.insertCell().textContent = item.row_id;
      const preview = row.insertCell();
      const fields = item.matches.length ? item.matches : Object.entries(item.fields).slice(0, 4);
      preview.textContent = fields.map(([column, value]) => `${column}: ${value}`).join(" · ");
      preview.title = preview.textContent;
      const controls = row.insertCell();
      const target = resolve(item.reference);
      action(controls, "Show on graph", () => {
        switchView(false);
        memoryExplore.focusRecord(item, resolve, openSource);
      });
      if (target) action(controls, "Open source row", () => openSource(target));
    }
    $("memory-record-grid").scrollTo(0, 0);
  }

  async function load() {
    request?.abort();
    const pending = request = new AbortController();
    const parameters = new URLSearchParams({
      query: appliedQuery,
      result: appliedResult,
      ...history.at(-1),
    });
    if (!loaded) parameters.set("catalog", "true");
    previous.disabled = next.disabled = true;
    rows.replaceChildren();
    status.textContent = "Reading published records…";
    try {
      const page = await api(`${endpoint}&${parameters}`, { signal: pending.signal });
      if (request !== pending) return;
      if (page.results) {
        plugin.replaceChildren(new Option("All plugin results", ""), ...page.results.map(item =>
          new Option(`${item.title} · ${item.rows.toLocaleString()} rows · ${item.run_id.slice(0, 8)} / ${item.attempt}`, item.key)));
        loaded = true;
      }
      nextPage = page.next;
      paint(page.rows);
      status.textContent = [
        page.rows.length ? `Page ${history.length} · ${page.rows.length} records`
          : nextPage ? "No matches on this page. More plugin results are available." : "No records on this page.",
        page.incomplete ? "Some run receipts could not be read." : "",
        page.unavailable ? `${page.unavailable} published grids unavailable.` : "",
        page.unreadable?.length ? `Could not read: ${page.unreadable.join(", ")}` : "",
      ].filter(Boolean).join(" · ");
    } catch (error) {
      if (request !== pending || error.name === "AbortError") return;
      status.textContent = error.message;
      nextPage = undefined;
    }
    if (request !== pending) return;
    previous.disabled = history.length <= 1;
    next.disabled = !nextPage;
  }

  function restart() {
    history = [{}];
    appliedQuery = query.value.trim();
    appliedResult = plugin.value;
    nextPage = undefined;
    load();
  }

  function browsePid(pid) {
    switchView(true);
    query.value = `pid:${pid}`;
    plugin.value = "";
    query.focus();
    restart();
  }

  opener.addEventListener("click", () => {
    switchView(true);
    query.focus();
    if (!loaded) load();
  });
  $("memory-record-browser-back").addEventListener("click", () => {
    switchView(false);
    opener.focus();
  });
  $("memory-record-form").addEventListener("submit", event => {
    event.preventDefault();
    restart();
  });
  plugin.addEventListener("change", restart);
  next.addEventListener("click", () => {
    if (!nextPage) return;
    history.push(nextPage);
    load();
  });
  previous.addEventListener("click", () => {
    if (history.length > 1) {
      history.pop();
      load();
    }
  });

  function focus() {
    if (panel.hidden) return false;
    query.focus({ preventScroll: true });
    return true;
  }

  return { configure, browsePid, focus };
})();
