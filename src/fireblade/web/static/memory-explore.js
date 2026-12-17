/* Explore recorded process relationships and their evidence rows. */
const memoryExplore = (() => {
  const view = $("memory-explore-view");
  const status = $("memory-explore-status");
  const canvas = $("memory-explore-canvas");
  const world = $("memory-explore-world");
  const stage = $("memory-explore-stage");
  const wires = $("memory-explore-edges").querySelector("g");
  const layer = $("memory-explore-nodes");
  const detail = $("memory-explore-detail");
  const filter = $("memory-explore-filter");
  const scope = document.createElement("select");
  scope.className = "select";
  scope.setAttribute("aria-label", "Explore scope");
  scope.append(new Option("This image", "source"), new Option("Selected run", "run"));
  filter.before(scope);
  const kind = $("memory-explore-kind");
  const depth = $("memory-explore-depth");
  const layout = $("memory-explore-layout");
  const related = $("memory-explore-neighborhood");
  const rows = $("memory-explore-rows");
  const pageSize = 96;
  const previous = $("memory-graph-prev"), next = $("memory-graph-next");
  const nodeWidth = 158, nodeHeight = 44, inset = 16, columnGap = 36, rowGap = 16;
  const typeNames = { process: "Process", socket: "Connection", module: "Module", file: "File", context: "Context" };
  const linkBasis = { "process-offset": "Matching process offset", "pid-and-time": "Matching PID and time",
    "pid-and-name": "Matching PID and name", "pid-name-and-time": "Matching PID, name and time" };
  const parentStates = { ambiguous: "Multiple possible parents", missing: "Parent record missing",
    none: "No recorded parent", unresolved_time: "Parent timestamps conflict" };
  const entityStates = { ambiguous: "Multiple possible processes", unverified: "PID only", unmatched: "Process record missing", none: "No process recorded" };
  const button = (label, action) => {
    const element = document.createElement("button");
    element.type = "button";
    element.className = "btn";
    element.textContent = label;
    element.addEventListener("click", action);
    return element;
  };
  const label = node => node.pid == null || node.kind !== "process" ? node.name : `${node.name} · PID ${node.pid}`;
  let model, geometry, selected, focused, neighborhood, zoom = 1, drag;
  let page = 0, supplemental;
  let controls = new Map(), visible = [];

  function indexRecords(payload) {
    const records = new Map();
    for (const [items, isProcess] of [[payload.nodes, true], [payload.entities, false]]) {
      for (const entry of items || []) {
        if (typeof entry.id !== "string" || !entry.id || records.has(entry.id)) continue;
        const type = isProcess ? "process" : entry.kind;
        const name = String(entry.name || `Unknown ${typeNames[type]?.toLowerCase() || "record"}`);
        const terms = [name, entry.pid, entry.ppid, entry.offset, ...Object.values(entry.fields || {})];
        records.set(entry.id, { ...entry, name, kind: type,
          terms: terms.map(value => String(value ?? "").toLowerCase()) });
      }
    }
    const edges = [], adjacencies = new Map(), incoming = new Map(), outgoing = new Map();
    const append = (map, id, item) => {
      if (!map.has(id)) map.set(id, []);
      map.get(id).push(item);
    };
    for (const entry of [...(payload.edges || []), ...(payload.relationships || [])]) {
      if (!records.has(entry.source) || !records.has(entry.target) || entry.source === entry.target) continue;
      edges.push(entry);
      append(incoming, entry.target, entry);
      append(outgoing, entry.source, entry);
      append(adjacencies, entry.source, entry.target);
      append(adjacencies, entry.target, entry.source);
    }
    return { records, edges, adjacencies, incoming, outgoing };
  }

  function neighborhoodIds(id) {
    const seen = new Set([id]);
    let boundary = [id];
    for (let distance = 0; distance < Number(depth.value) && boundary.length; distance++) {
      const next = [];
      for (const node of boundary) {
        for (const candidate of model.adjacencies.get(node) || []) {
          if (seen.has(candidate)) continue;
          seen.add(candidate);
          next.push(candidate);
        }
      }
      boundary = next;
    }
    return seen;
  }

  function displayRecords() {
    const scope = neighborhood && selected ? neighborhoodIds(selected) : null;
    const query = filter.value.trim().toLowerCase();
    const type = kind.value;
    const candidates = scope ? [...scope].map(id => model.records.get(id)) : [...model.records.values()];
    const matches = candidates.filter(node =>
      (!type || node.kind === type) && (!query || node.terms.some(term => term.includes(query))));
    const pages = Math.max(1, Math.ceil(matches.length / pageSize));
    page = Math.min(page, pages - 1);
    const chosen = new Map(matches.slice(page * pageSize, (page + 1) * pageSize).map(node => [node.id, node]));
    if (query || type) {
      for (const node of [...chosen.values()]) {
        for (const edge of model.incoming.get(node.id) || []) {
          if (chosen.size < pageSize) chosen.set(edge.source, model.records.get(edge.source));
        }
      }
    }
    $("memory-graph-pages").hidden = pages <= 1;
    $("memory-graph-page").textContent = `${page + 1} / ${pages}`;
    previous.disabled = page === 0;
    next.disabled = page + 1 >= pages;
    return { nodes: [...chosen.values()], count: matches.length };
  }

  function positionGraph(nodes, edges) {
    const degrees = new Map(nodes.map(node => [node.id, 0]));
    const ranks = new Map(degrees);
    const down = new Map();
    for (const edge of edges) {
      degrees.set(edge.target, degrees.get(edge.target) + 1);
      if (!down.has(edge.source)) down.set(edge.source, []);
      down.get(edge.source).push(edge.target);
    }
    const queue = nodes.filter(node => degrees.get(node.id) === 0).map(node => node.id);
    for (let current = 0; current < queue.length; current++) {
      const id = queue[current];
      for (const child of down.get(id) || []) {
        degrees.set(child, degrees.get(child) - 1);
        ranks.set(child, Math.max(ranks.get(child), ranks.get(id) + 1));
        if (degrees.get(child) === 0) queue.push(child);
      }
    }
    const laneRows = new Map(), positions = new Map();
    let width = nodeWidth + inset * 2, height = nodeHeight + inset * 2;
    for (const node of nodes) {
      const rank = ranks.get(node.id), row = laneRows.get(rank) || 0;
      laneRows.set(rank, row + 1);
      const x = inset + rank * (nodeWidth + columnGap), y = inset + row * (nodeHeight + rowGap);
      positions.set(node.id, { x, y });
      width = Math.max(width, x + nodeWidth + inset);
      height = Math.max(height, y + nodeHeight + inset);
    }
    return { positions, width, height };
  }

  function positionMap(nodes, edges) {
    if (!nodes.length) return positionGraph(nodes, edges);
    const points = nodes.map(({ id }, index) => {
      const angle = index * Math.PI * (3 - Math.sqrt(5));
      const radius = 54 * Math.sqrt(index);
      return { id, x: Math.cos(angle) * radius, y: Math.sin(angle) * radius, dx: 0, dy: 0 };
    });
    const byId = new Map(points.map(point => [point.id, point]));
    const links = edges.map(({ source, target }) => [byId.get(source), byId.get(target)]);
    for (let step = 0; step < 48; step++) {
      for (const point of points) {
        point.dx = -point.x * .045;
        point.dy = -point.y * .045;
      }
      for (let i = 0; i < points.length; i++) {
        const a = points[i];
        for (let j = i + 1; j < points.length; j++) {
          const b = points[j], x = a.x - b.x, y = a.y - b.y;
          const weight = 2400 / Math.max(100, x * x + y * y);
          a.dx += x * weight; b.dx -= x * weight;
          a.dy += y * weight; b.dy -= y * weight;
        }
      }
      for (const [a, b] of links) {
        const x = b.x - a.x, y = b.y - a.y;
        const distance = Math.max(1, Math.hypot(x, y));
        const weight = (distance - 160) * .16 / distance;
        a.dx += x * weight; b.dx -= x * weight;
        a.dy += y * weight; b.dy -= y * weight;
      }
      const movement = 26 * (1 - step / 56);
      for (const point of points) {
        point.x += Math.max(-movement, Math.min(movement, point.dx));
        point.y += Math.max(-movement, Math.min(movement, point.dy));
      }
    }
    // Keep every card clickable, including disconnected records in a dense graph.
    const occupied = new Set();
    for (const point of points) {
      const column = Math.round(point.x / (nodeWidth + 24));
      let row = Math.round(point.y / (nodeHeight + 18));
      while (occupied.has(`${column}:${row}`)) row++;
      occupied.add(`${column}:${row}`);
      point.x = column * (nodeWidth + 24);
      point.y = row * (nodeHeight + 18);
    }
    const minX = Math.min(...points.map(point => point.x));
    const minY = Math.min(...points.map(point => point.y));
    const positions = new Map(points.map(point => [point.id, { x: point.x - minX + inset, y: point.y - minY + inset }]));
    return {
      positions,
      width: Math.max(...points.map(point => point.x)) - minX + nodeWidth + 2 * inset,
      height: Math.max(...points.map(point => point.y)) - minY + nodeHeight + 2 * inset,
    };
  }

  function connectorPath(from, to, mapped) {
    if (mapped) {
      const dx = to.x - from.x, dy = to.y - from.y;
      const scale = 1 / Math.max(Math.abs(dx) / (nodeWidth / 2), Math.abs(dy) / (nodeHeight / 2));
      const x = nodeWidth / 2, y = nodeHeight / 2;
      return `M ${from.x + x + dx * scale} ${from.y + y + dy * scale} L ${to.x + x - dx * scale} ${to.y + y - dy * scale}`;
    }
    const start = from.x + nodeWidth, end = to.x;
    const y1 = from.y + nodeHeight / 2, y2 = to.y + nodeHeight / 2;
    const bend = Math.max(12, (end - start) / 2);
    return `M ${start} ${y1} C ${start + bend} ${y1}, ${end - bend} ${y2}, ${end} ${y2}`;
  }

  function paintZoom(next = zoom, anchorX = canvas.clientWidth / 2, anchorY = canvas.clientHeight / 2) {
    if (!geometry) return;
    const x = (canvas.scrollLeft + anchorX - stage.offsetLeft) / zoom;
    const y = (canvas.scrollTop + anchorY - stage.offsetTop) / zoom;
    zoom = Math.min(2.5, Math.max(.25, next));
    const width = Math.ceil(geometry.width * zoom), height = Math.ceil(geometry.height * zoom);
    const left = Math.max(0, Math.floor((canvas.clientWidth - width) / 2));
    const top = Math.max(0, Math.floor((canvas.clientHeight - height) / 2));
    stage.style.width = `${geometry.width}px`;
    stage.style.height = `${geometry.height}px`;
    stage.style.left = `${left}px`;
    stage.style.top = `${top}px`;
    stage.style.transform = `scale(${zoom})`;
    world.style.width = `${width + left}px`;
    world.style.height = `${height + top}px`;
    canvas.scrollTo(x * zoom + left - anchorX, y * zoom + top - anchorY);
    $("memory-explore-zoom").value = `${Math.round(zoom * 100)}%`;
  }

  function paintGraph() {
    const { nodes, count } = displayRecords();
    visible = nodes;
    const ids = new Set(nodes.map(node => node.id));
    const edges = model.edges.filter(edge => ids.has(edge.source) && ids.has(edge.target));
    const mapped = layout.value === "map";
    geometry = mapped ? positionMap(nodes, edges) : positionGraph(nodes, edges);
    controls = new Map();
    layer.replaceChildren();
    wires.replaceChildren();
    rows.replaceChildren();
    if (!ids.has(focused)) focused = ids.has(selected) ? selected : nodes[0]?.id;
    for (const node of nodes) {
      const option = button(label(node), () => select(node.id, true));
      option.className = "memory-explore-node";
      option.dataset.kind = node.kind;
      option.setAttribute("aria-label", label(node));
      option.title = label(node);
      const name = document.createElement("strong"), meta = document.createElement("span");
      name.textContent = node.name;
      meta.textContent = [typeNames[node.kind] || node.kind, node.pid == null ? "" : `PID ${node.pid}`].filter(Boolean).join(" · ");
      option.replaceChildren(name, meta);
      const { x, y } = geometry.positions.get(node.id);
      Object.assign(option.style, { left: `${x}px`, top: `${y}px`, width: `${nodeWidth}px`, height: `${nodeHeight}px` });
      controls.set(node.id, option);
      layer.append(option);
      const row = rows.insertRow();
      const nameCell = row.insertCell();
      nameCell.append(button(node.name, () => select(node.id, true)));
      const parent = (model.incoming.get(node.id) || []).find(edge => edge.type === "parent");
      const parentNode = model.records.get(parent?.source);
      for (const value of [node.pid, parentNode ? `${parentNode.name} (${parentNode.pid})` : parentStates[node.parent_status] || "", node.offset])
        row.insertCell().textContent = value ?? "";
    }
    for (const edge of edges) {
      const from = geometry.positions.get(edge.source), to = geometry.positions.get(edge.target);
      const connector = document.createElementNS("http://www.w3.org/2000/svg", "path");
      connector.setAttribute("d", connectorPath(from, to, mapped));
      connector.dataset.source = edge.source;
      connector.dataset.target = edge.target;
      connector.dataset.relation = edge.type === "parent" ? "parent" : "entity";
      wires.append(connector);
    }
    $("memory-explore-lineage-key").hidden = !edges.some(edge => edge.type === "parent");
    $("memory-explore-artifact-key").hidden = !edges.some(edge => edge.type !== "parent");
    paintZoom();
    paintSelection();
    status.textContent = [
      model.records.size ? `${nodes.length} of ${model.records.size} records shown · ${edges.length} relationships`
        : "No process or artifact records to explore.",
      model.latestPerPlugin ? "Latest per plugin · Default parameters preferred" : "",
      count > pageSize ? `${count.toLocaleString()} matching records · use graph pages` : "",
      model.truncated ? "Some results could not be included in this graph preview · browse all plugin records" : "",
    ].filter(Boolean).join(" · ");
  }

  function addLinks(title, links) {
    if (!links.length) return;
    const heading = document.createElement("h4"), choices = document.createElement("div");
    heading.textContent = title;
    choices.className = "memory-explore-links";
    choices.append(...links);
    detail.append(heading, choices);
  }

  function linkButton(edge, id) {
    const target = model.records.get(id);
    const link = button(label(target), () => select(id, true));
    if (edge.basis) link.title = linkBasis[edge.basis] || edge.basis;
    return link;
  }

  function paintSelection() {
    const neighbors = new Set(model.adjacencies.get(selected) || []);
    for (const [id, control] of controls) {
      control.classList.toggle("is-neighbor", neighbors.has(id));
      control.tabIndex = id === focused ? 0 : -1;
      control.setAttribute("aria-pressed", String(id === selected));
    }
    for (const wire of wires.children) wire.dataset.related = selected === wire.dataset.source || selected === wire.dataset.target;
    rows.querySelector(".sel")?.classList.remove("sel");
    const selectedRow = visible.findIndex(node => node.id === selected);
    rows.rows[selectedRow]?.classList.add("sel");
    const node = model.records.get(selected);
    detail.replaceChildren();
    detail.setAttribute("aria-label", node?.kind && node.kind !== "process" ? "Selected artifact" : "Selected process");
    related.disabled = !node;
    related.setAttribute("aria-pressed", String(Boolean(neighborhood)));
    $("memory-explore-depth-label").hidden = !neighborhood;
    const heading = document.createElement("h3");
    heading.textContent = node?.name || "Select a process or artifact";
    detail.append(heading);
    if (!node) return;
    const outgoing = model.outgoing.get(node.id) || [], incoming = model.incoming.get(node.id) || [];
    const properties = document.createElement("dl");
    const parents = incoming.filter(edge => edge.type === "parent");
    const owners = incoming.filter(edge => edge.type !== "parent");
    const relation = node.kind === "process" ? parentStates[node.parent_status] : entityStates[node.process_status];
    const reportedParent = node.reported_parent;
    const fields = [
      ["PID", node.pid], ["Parent PID", node.ppid], ["Offset", node.offset], ["Layer", node.layer],
      ["Created", node.created_at], ["Exited", node.exited_at],
      ["Relationship", parents.length || owners.length ? owners.map(edge => linkBasis[edge.basis]).filter(Boolean).join(" · ") : relation],
      ["PsTree parent", reportedParent && label({ ...reportedParent, kind: "process", name: reportedParent.name || "Unknown process" })],
      ...Object.entries(node.fields || {}).slice(0, 24),
    ];
    for (const [key, value] of fields) {
      if (value == null || value === "") continue;
      const term = document.createElement("dt"), description = document.createElement("dd");
      term.textContent = key;
      description.textContent = String(value);
      properties.append(term, description);
    }
    detail.append(properties);
    if (/^\d{1,10}$/.test(String(node.pid ?? ""))) {
      addLinks("Plugin records", [button(`Find records with PID ${node.pid}`, () => memoryExploreRecords.browsePid(node.pid))]);
    }
    addLinks("Recorded parent", parents.map(edge => linkButton(edge, edge.source)));
    const parentProof = reportedParent?.reference && model.reference(reportedParent.reference);
    if (parentProof) {
      addLinks("PsTree evidence", [button(`Open PsTree parent row ${parentProof.rowId}`, () => model.openSource(parentProof))]);
    }
    addLinks("Related process", owners.map(edge => linkButton(edge, edge.source)));
    addLinks("Child processes", outgoing.filter(edge => edge.type === "parent").slice(0, 30).map(edge => linkButton(edge, edge.target)));
    addLinks("Related artifacts", outgoing.filter(edge => edge.type !== "parent").slice(0, 30).map(edge => linkButton(edge, edge.target)));
    const proof = (node.rows || []).map(model.reference).filter(Boolean).slice(0, 20);
    addLinks("Published evidence", proof.map(item => {
      const control = button(`Open source row ${item.rowId}`, () => model.openSource(item));
      control.title = item.plugin || "Open the published evidence row";
      return control;
    }));
  }

  function select(id, focus = false) {
    if (!model.records.has(id)) return;
    if (!controls.has(id)) {
      page = 0;
      filter.value = kind.value = "";
      neighborhood = true;
    }
    selected = focused = id;
    if (neighborhood) paintGraph();
    else paintSelection();
    if (focus) {
      controls.get(id)?.focus({ preventScroll: true });
      controls.get(id)?.scrollIntoView({ block: "nearest", inline: "nearest" });
    }
  }

  function focusSelection() {
    (controls.get(focused) || canvas).focus({ preventScroll: true });
  }

  function focusRecord(item, reference, openSource) {
    if (!model) show({}, reference, openSource);
    if (supplemental) model.records.delete(supplemental);
    supplemental = undefined;
    const proof = item.reference;
    const existing = [...model.records.values()].find(node => (node.rows || []).some(row =>
      row.run_id === proof.run_id && row.plugin === proof.plugin && row.attempt === proof.attempt
      && row.recorded_path === proof.recorded_path && row.row_id === proof.row_id));
    if (existing) {
      select(existing.id, true);
      return;
    }
    // A row outside the preview is an evidence node. It has no graph edge unless
    // the relationship builder has already verified that relationship.
    const fields = Object.fromEntries(Object.entries(item.fields).map(([key, value]) =>
      [key.toLowerCase().replace(/[^a-z0-9]/g, ""), value]));
    const name = fields.path || fields.filename || fields.name || fields.imagefilename
      || fields.process || fields.comm || `${item.title} · row ${item.row_id}`;
    supplemental = `published:${item.result}:${item.row_id}`;
    model.records.set(supplemental, {
      id: supplemental, kind: item.kind, name, pid: fields.pid,
      fields: item.fields, rows: [proof], terms: [name.toLowerCase()],
    });
    controls.delete(supplemental);
    select(supplemental, true);
  }

  function reset() {
    if (model && supplemental) model.records.delete(supplemental);
    supplemental = undefined;
    filter.value = kind.value = "";
    depth.value = "2";
    page = 0;
    selected = focused = undefined;
    neighborhood = false;
    if (model) {
      zoom = 1;
      paintGraph();
    }
    canvas.scrollTo(0, 0);
  }

  function clear(message) {
    model = geometry = supplemental = undefined;
    $("memory-graph-pages").hidden = true;
    controls.clear();
    visible = [];
    layer.replaceChildren();
    wires.replaceChildren();
    rows.replaceChildren();
    detail.replaceChildren();
    $("memory-explore-zoom").value = "100%";
    kind.hidden = true;
    related.disabled = true;
    $("memory-explore-lineage-key").hidden = $("memory-explore-artifact-key").hidden = true;
    status.textContent = message;
    reset();
  }

  function show(payload, reference, openSource) {
    supplemental = undefined;
    model = { ...indexRecords(payload), truncated: payload.truncated, reference, openSource,
      latestPerPlugin: payload.result_policy === "latest_published_prefer_default_parameters" };
    const types = [...new Set([...model.records.values()].map(item => item.kind))];
    kind.replaceChildren(new Option("All record types", ""), ...types.map(type => new Option(typeNames[type] || type, type)));
    kind.hidden = types.length < 2;
    reset();
  }

  function setScope(value, change) {
    scope.value = value;
    scope.onchange = () => change(scope.value);
  }

  function navigate(event) {
    if (!model || event.ctrlKey || event.metaKey || event.altKey) return;
    const id = focused, ordinal = visible.findIndex(node => node.id === id);
    const incoming = model.incoming.get(id) || [], outgoing = model.outgoing.get(id) || [];
    const parent = incoming.find(edge => edge.type === "parent") || incoming[0];
    const child = outgoing.find(edge => edge.type === "parent") || outgoing[0];
    let target;
    switch (event.key) {
      case "+": case "=": paintZoom(zoom * 1.25); break;
      case "-": paintZoom(zoom / 1.25); break;
      case "Home": target = visible[0]?.id; break;
      case "End": target = visible.at(-1)?.id; break;
      case "ArrowLeft": target = parent?.source; break;
      case "ArrowRight": target = child?.target; break;
      case "ArrowUp": target = visible[Math.max(0, ordinal - 1)]?.id; break;
      case "ArrowDown": target = visible[Math.min(visible.length - 1, ordinal + 1)]?.id; break;
      default: return;
    }
    event.preventDefault();
    if (target) select(target, true);
    else if (event.key === "ArrowLeft" || event.key === "ArrowRight") canvas.scrollBy(event.key === "ArrowLeft" ? -80 : 80, 0);
  }

  new ResizeObserver(() => {
    if (canvas.clientWidth && canvas.clientHeight && geometry) paintZoom();
  }).observe(canvas);

  function changePage(position) {
    if (!model) return;
    page = position;
    paintGraph();
  }
  filter.addEventListener("input", () => changePage(0));
  kind.addEventListener("change", () => changePage(0));
  depth.addEventListener("change", () => changePage(0));
  previous.addEventListener("click", () => changePage(page - 1));
  next.addEventListener("click", () => changePage(page + 1));
  related.addEventListener("click", () => {
    if (!model || !selected) return;
    neighborhood = !neighborhood;
    page = 0;
    if (neighborhood) filter.value = kind.value = "";
    paintGraph();
    controls.get(selected)?.scrollIntoView({ block: "nearest", inline: "nearest" });
  });
  $("memory-explore-in").addEventListener("click", () => paintZoom(zoom * 1.25));
  $("memory-explore-out").addEventListener("click", () => paintZoom(zoom / 1.25));
  $("memory-explore-reset").addEventListener("click", reset);
  function fit(minZoom = .25) {
    if (!geometry) return;
    const scale = Math.min(1, canvas.clientWidth / geometry.width, canvas.clientHeight / geometry.height);
    paintZoom(Math.max(scale, minZoom), 0, 0);
    canvas.scrollTo(0, 0);
  }
  $("memory-explore-fit").addEventListener("click", () => fit());
  layout.addEventListener("change", () => {
    if (!model) return;
    paintGraph();
    fit(.7);
    controls.get(selected)?.scrollIntoView({ block: "nearest", inline: "nearest" });
  });
  view.addEventListener("keydown", event => { if (canvas.contains(event.target)) navigate(event); });
  canvas.addEventListener("wheel", event => {
    if (!event.ctrlKey || !geometry) return;
    event.preventDefault();
    const bounds = canvas.getBoundingClientRect();
    paintZoom(zoom * (event.deltaY < 0 ? 1.15 : 1 / 1.15), event.clientX - bounds.left, event.clientY - bounds.top);
  }, { passive: false });
  canvas.addEventListener("pointerdown", event => {
    if (event.button !== 0 || event.pointerType === "touch" || event.target.closest("button")) return;
    drag = { id: event.pointerId, x: event.clientX, y: event.clientY, left: canvas.scrollLeft, top: canvas.scrollTop };
    canvas.setPointerCapture(event.pointerId);
    canvas.classList.add("is-panning");
  });
  canvas.addEventListener("pointermove", event => {
    if (drag?.id === event.pointerId) canvas.scrollTo(drag.left + drag.x - event.clientX, drag.top + drag.y - event.clientY);
  });
  canvas.addEventListener("lostpointercapture", () => { drag = undefined; canvas.classList.remove("is-panning"); });
  return { clear, show, setScope, focusSelection, focusRecord };
})();
