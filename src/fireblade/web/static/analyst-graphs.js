/* Each named diagram is an analyst's reading of a case. Only its linked rows are citations. */
const analystGraphs = (() => {
  const panel = $("analyst-workspace");
  const width = 154;
  const height = 44;
  const uuid = () => [...crypto.getRandomValues(new Uint8Array(16))]
    .map((byte) => byte.toString(16).padStart(2, "0")).join("");
  const fresh = () => ({ id: uuid(), name: "", nodes: [], edges: [] });
  const point = () => draft?.nodes.find((node) => node.id === selected);
  const position = (value) => Math.max(0, Math.min(8000, Math.round(value)));
  let owner = null, saved = [], draft = null, selected = "", dirty = false, epoch = 0, drag = null;

  function status(message) { $("diagram-status").textContent = message; }

  function changed() {
    dirty = true;
    status("Unsaved changes");
  }

  function refreshPicker() {
    const picker = $("diagram-picker");
    picker.replaceChildren(new Option("New diagram", ""), ...saved.map((item) => new Option(item.name, item.id)));
    picker.value = saved.some((item) => item.id === draft.id) ? draft.id : "";
  }

  function use(item) {
    draft = item ? structuredClone(item) : fresh();
    selected = "";
    dirty = false;
    drag = null;
    $("diagram-name").value = draft.name;
    $("diagram-new-label").value = "";
    $("diagram-edge-label").value = "";
    refreshPicker();
    render();
    status(item ? "Saved in this case" : "");
    $("diagram-stage").parentElement.scrollTo(0, 0);
  }

  function draw() {
    const stage = $("diagram-stage");
    stage.style.width = Math.max(0, ...draft.nodes.map((node) => node.x + width + 32)) + "px";
    stage.style.height = Math.max(0, ...draft.nodes.map((node) => node.y + height + 32)) + "px";
    const nodes = new Map(draft.nodes.map((node) => [node.id, node]));
    const lines = draft.edges.map((edge) => {
      const a = nodes.get(edge.source), b = nodes.get(edge.target);
      const dx = b.x - a.x, dy = b.y - a.y;
      const distance = Math.max(Math.abs(dx) / (width / 2 + 3), Math.abs(dy) / (height / 2 + 3));
      if (distance < 2) return "";
      const x1 = a.x + width / 2 + dx / distance, y1 = a.y + height / 2 + dy / distance;
      const x2 = b.x + width / 2 - dx / distance, y2 = b.y + height / 2 - dy / distance;
      return `<line x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" marker-end="url(#diagram-arrow)"></line>
        <text x="${(x1+x2)/2}" y="${(y1+y2)/2-5}" text-anchor="middle">${escapeHtml(edge.label)}</text>`;
    });
    $("diagram-wires").querySelector("g").innerHTML = lines.join("");
  }

  function selection() {
    const node = point();
    $("diagram-inspector").hidden = !node;
    for (const button of $("diagram-nodes").children) button.setAttribute("aria-pressed", String(button.dataset.point === selected));
    if (!node) return;
    $("diagram-label").value = node.label;
    const target = $("diagram-target"), previous = target.value;
    target.replaceChildren(...draft.nodes.filter((other) => other.id !== node.id)
      .map((other) => new Option(other.label, other.id)));
    if ([...target.options].some((option) => option.value === previous)) target.value = previous;
    $("diagram-connect").querySelector("button").disabled = !target.options.length;
    const ready = state.selected != null && state.analysis != null && state.selection.size === 1;
    $("diagram-attach").disabled = !ready;
    $("diagram-source-hint").textContent = ready
      ? `Selected in Analyses · row ${state.selected}` : "Select one row in Analyses to attach it here.";
    if (node.reference?.unavailable) $("diagram-source-hint").textContent = `Source row ${node.reference.line} was unavailable when this case was transferred.`;
    $("diagram-source").hidden = !node.reference || node.reference.unavailable === true;
    if (node.reference) $("diagram-source").textContent = `Open source row ${node.reference.line}`;
  }

  function render() {
    $("diagram-empty").hidden = draft.nodes.length > 0;
    $("diagram-nodes").innerHTML = draft.nodes.map((node) => {
      const label = escapeHtml(node.label);
      return `<button type="button" class="diagram-node" data-point="${node.id}" title="${label}" style="left:${node.x}px;top:${node.y}px">${label}</button>`;
    }).join("");
    const nodes = new Map(draft.nodes.map((node) => [node.id, node.label]));
    $("diagram-links").hidden = !draft.edges.length;
    $("diagram-links").querySelector("ul").innerHTML = draft.edges.map((edge, index) => {
      const label = escapeHtml(`${nodes.get(edge.source)} → ${nodes.get(edge.target)}${edge.label ? " · " + edge.label : ""}`);
      return `<li><span>${label}</span><button class="btn" type="button" data-disconnect="${index}" aria-label="Remove connection ${label}">Remove connection</button></li>`;
    }).join("");
    selection();
    draw();
  }

  async function open(force = false) {
    const id = state.openCase?.id;
    if (!id) return;
    if (!force && owner === id && draft) { selection(); return; }
    const token = ++epoch;
    owner = id;
    panel.inert = true;
    status("Reading saved graphs…");
    try {
      const response = await api(`/api/cases/${id}/graph/diagrams`);
      if (epoch !== token || state.openCase?.id !== id) return;
      saved = response.graphs;
      use(saved.find((item) => item.id === draft?.id) || saved[0]);
    } catch (error) {
      if (epoch === token) { status(error.message); say(error.message, true); }
    } finally {
      if (epoch === token) panel.inert = false;
    }
  }

  function reset() {
    epoch++;
    owner = null;
    saved = [];
    draft = drag = null;
    selected = "";
    dirty = false;
    panel.inert = false;
    $("diagram-nodes").replaceChildren();
    $("diagram-wires").querySelector("g").replaceChildren();
  }

  function switchTo(item) {
    if (dirty && !window.confirm("Discard unsaved changes to this graph?")) { refreshPicker(); return; }
    use(item);
    $("diagram-name").focus();
  }

  $("diagram-picker").addEventListener("change", (event) => switchTo(saved.find((item) => item.id === event.target.value)));
  $("diagram-new").addEventListener("click", () => switchTo(null));
  $("diagram-name").addEventListener("input", (event) => { if (draft) { draft.name = event.target.value; changed(); } });
  $("diagram-save").addEventListener("click", async () => {
    if (!draft) return;
    if (!draft.name.trim()) { status("Give the graph a name."); $("diagram-name").focus(); return; }
    const token = epoch;
    panel.inert = true;
    try {
      const item = await apiPost(`/api/cases/${owner}/graph/diagrams`, draft);
      if (token !== epoch) return;
      saved = [...saved.filter((graph) => graph.id !== item.id), item];
      draft = structuredClone(item);
      dirty = false;
      refreshPicker();
      status("Saved in this case");
    } catch (error) {
      if (token !== epoch) return;
      status(error.message);
      if (error.status === 409 && window.confirm("Reload the saved graph and discard your unsaved changes?")) await open(true);
    } finally {
      if (token === epoch) panel.inert = false;
    }
  });

  $("diagram-add").addEventListener("submit", (event) => {
    event.preventDefault();
    const label = $("diagram-new-label").value.trim();
    if (!draft || !label) return;
    if (draft.nodes.length >= 250) { status("This graph already has 250 nodes."); return; }
    const index = draft.nodes.length;
    const node = { id: uuid(), label, x: 24 + index % 3 * 190, y: 30 + Math.floor(index / 3) * 70 };
    draft.nodes.push(node);
    selected = node.id;
    $("diagram-new-label").value = "";
    changed();
    render();
  });
  $("diagram-edit").addEventListener("submit", (event) => {
    event.preventDefault();
    const label = $("diagram-label").value.trim();
    if (!point() || !label) return;
    point().label = label;
    changed();
    render();
  });
  $("diagram-remove").addEventListener("click", () => {
    if (!point()) return;
    draft.nodes = draft.nodes.filter((item) => item.id !== selected);
    draft.edges = draft.edges.filter((edge) => edge.source !== selected && edge.target !== selected);
    selected = "";
    changed();
    render();
    $("diagram-new-label").focus();
  });
  $("diagram-connect").addEventListener("submit", (event) => {
    event.preventDefault();
    const target = $("diagram-target").value, label = $("diagram-edge-label").value.trim();
    if (!target || !point()) return;
    const edge = draft.edges.find((item) => item.source === selected && item.target === target);
    if (edge) edge.label = label;
    else if (draft.edges.length < 500) draft.edges.push({ source: selected, target, label });
    else { status("This graph already has 500 connections."); return; }
    $("diagram-edge-label").value = "";
    changed();
    render();
  });
  $("diagram-links").addEventListener("click", (event) => {
    const button = event.target.closest("[data-disconnect]");
    if (!button) return;
    draft.edges.splice(Number(button.dataset.disconnect), 1);
    changed();
    render();
  });

  function select(button) {
    selected = button.dataset.point;
    selection();
  }

  const layer = $("diagram-nodes");
  layer.addEventListener("click", (event) => { const button = event.target.closest("button"); if (button) select(button); });
  layer.addEventListener("pointerdown", (event) => {
    const button = event.target.closest("button");
    if (!button || event.button !== 0 || !event.isPrimary) return;
    select(button);
    button.focus({preventScroll:true});
    const node = point();
    drag = { button, id: event.pointerId, x: node.x, y: node.y, px: event.clientX, py: event.clientY,
      scale: button.getBoundingClientRect().width / button.offsetWidth };
    button.setPointerCapture(event.pointerId);
  });
  function move(button, x, y) {
    const node = point();
    if (node.x === x && node.y === y) return;
    node.x = x; node.y = y;
    button.style.left = x + "px"; button.style.top = y + "px";
    changed();
    draw();
  }
  layer.addEventListener("pointermove", (event) => {
    if (drag?.id !== event.pointerId) return;
    move(drag.button, position(drag.x + (event.clientX - drag.px) / drag.scale),
      position(drag.y + (event.clientY - drag.py) / drag.scale));
  });
  layer.addEventListener("lostpointercapture", () => { drag = null; });
  layer.addEventListener("keydown", (event) => {
    const button = event.target.closest("button");
    const direction = { ArrowLeft: [-1,0], ArrowRight: [1,0], ArrowUp: [0,-1], ArrowDown: [0,1] }[event.key];
    if (!button || !direction) return;
    event.preventDefault();
    select(button);
    const step = event.shiftKey ? 40 : 10;
    move(button, position(point().x + direction[0]*step), position(point().y + direction[1]*step));
    button.scrollIntoView({block:"nearest", inline:"nearest"});
  });
  $("diagram-attach").addEventListener("click", async () => {
    const id = owner, node = point(), graph = draft;
    if (!node || state.selected == null || state.selection.size !== 1) return;
    try {
      const row = await api(`/api/cases/${id}/timeline/row/${state.analysis}/${state.selected}`);
      if (owner !== id || draft !== graph || point() !== node) return;
      if (!row.reference) { status("This row has no original source reference."); return; }
      node.reference = row.reference;
      changed();
      selection();
    } catch (error) { if (owner === id) status(error.message); }
  });
  $("diagram-source").addEventListener("click", async () => {
    const id = owner, node = point();
    if (!node?.reference || node.reference.unavailable) return;
    try {
      const row = await api(`/api/cases/${id}/tracking/source?${new URLSearchParams(node.reference)}`);
      if (state.openCase?.id !== id || panel.hidden || point() !== node) return;
      if (row.analysis == null) await openSourceRow(null, row.row_id, false, [], row);
      else await openGridRecord(row.analysis, row.row_id, "My graphs");
    } catch (error) { if (owner === id) status(error.message); }
  });
  return { open, reset };
})();
