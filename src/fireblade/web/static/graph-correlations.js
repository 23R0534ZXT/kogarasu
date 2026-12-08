/* Evidence relationships stay anchored to the source reference supplied by the Host. */
const correlationGraph = (() => {
  const lanes = {
    observed: {
      title: "Observed relationships",
      badge: "Observed",
      help: "The source rows name these values together or share a process identifier.",
    },
    candidate: {
      title: "Timeline candidates",
      badge: "Timeline candidate",
      help: "Two observations occurred close together on the same host. Review their order as a lead.",
    },
  };
  const entityKinds = {
    host: ["Host", "Hosts"],
    account: ["Account", "Accounts"],
    ip: ["IP address", "IP addresses"],
    domain: ["Domain", "Domains"],
    url: ["URL", "URLs"],
    hash: ["File hash", "File hashes"],
    observation: ["Observation", "Observations"],
  };
  const relations = {
    recorded_host: "Recorded host",
    host_account: "Account on host",
    host_source_ip: "Source IP on host",
    host_destination_ip: "Destination IP on host",
    host_remote_ip: "Remote IP on host",
    host_inbound_ip: "Inbound connection",
    host_outbound_ip: "Outbound connection",
    host_hash: "File hash on host",
    host_indicator: "Indicator on host",
    same_process_id: "Shared process identity",
    same_host_sequence: "Same-host sequence",
  };
  const pageSize = 12;
  const formatter = new Intl.NumberFormat();
  let payload = null;
  let entities = new Map();
  let edges = new Map();
  let adjacency = new Map();
  let focus = "";
  let selected = null;
  let activeRequest = null;
  let sourceRevision = 0;
  let laneLimits = {};
  let entityLimits = {};

  const kindLabel = (kind) => entityKinds[kind]?.[0] || "Entity";
  const relationLabel = (edge) => relations[edge.relation] || edge.relation.replaceAll("_", " ");
  const quantity = (count, singular, plural = `${singular}s`) =>
    `${formatter.format(count)} ${count === 1 ? singular : plural}`;
  const relationshipOrder = (left, right) =>
    Number(left.relation === "recorded_host") - Number(right.relation === "recorded_host");
  const caseIsCurrent = (id) => state.openCase?.id === id && $("graph-scope").value === "correlations";
  const confidence = () => $("correlation-confidence").value;
  const visibleEdges = () => (focus ? adjacency.get(focus) || [] : payload?.edges || [])
    .filter((edge) => !confidence() || edge.confidence === confidence());

  function renderIndex() {
    const search = $("correlation-search").value.trim().toLocaleLowerCase();
    const matching = [...entities.values()].filter((node) => !search
      || `${node.label} ${kindLabel(node.kind)}`.toLocaleLowerCase().includes(search));
    const groups = Object.entries(entityKinds).map(([kind, [, label]]) => {
      const nodes = matching.filter((node) => node.kind === kind);
      if (!nodes.length) return "";
      const limit = entityLimits[kind] || pageSize;
      return `<div class="correlation-entity-group"><h4>${label}<span>${formatter.format(nodes.length)}</span></h4>
        ${nodes.slice(0, limit).map((node) => nodeButton(node, true)).join("")}
        ${nodes.length > limit ? `<button type="button" class="btn correlation-more" data-correlation-entities="${kind}">Show more ${label.toLowerCase()}</button>` : ""}</div>`;
    });
    $("correlation-entities").innerHTML = groups.join("")
      || `<p class="correlation-empty">${search ? "No entities match this search." : "No entities available."}</p>`;
  }

  function nodeButton(node, index = false) {
    const label = escapeHtml(node.label);
    const active = focus === node.id;
    return `<button type="button" class="correlation-entity${index ? " correlation-index-item" : ""}"
      data-correlation-node="${escapeHtml(node.id)}" aria-pressed="${active}"
      ${index ? "" : `title="${kindLabel(node.kind)} · ${label}"`}>
      <span class="correlation-dot" data-kind="${escapeHtml(node.kind)}" aria-hidden="true"></span>
      <span class="correlation-node-label">${label}</span>
      ${index ? `<span class="correlation-node-count" aria-label="${quantity(node.count, "record")}">${formatter.format(node.count)}</span>` : ""}
    </button>`;
  }

  function relationCard(edge) {
    const source = entities.get(edge.source);
    const target = entities.get(edge.target);
    if (!source || !target) return "";
    return `<div class="correlation-relation" data-confidence="${edge.confidence}" ${selected?.edge === edge.id ? 'data-active="true"' : ""}>
      ${nodeButton(source)}
      <button type="button" class="correlation-link" data-correlation-edge="${escapeHtml(edge.id)}"
        aria-pressed="${selected?.edge === edge.id}" title="${escapeHtml(edge.explanation || "")}">
        <span>${escapeHtml(relationLabel(edge))}</span>
      </button>
      ${nodeButton(target)}
      <span class="correlation-record-count" title="${quantity(edge.count, "record")}">${formatter.format(edge.count)}</span>
    </div>`;
  }

  function renderLanes(links) {
    const focused = entities.get(focus);
    $("correlation-focus-label").textContent = focused
      ? `Focused on ${focused.label} · ${quantity(links.length, "relationship")}` : "All entities";
    const clear = $("correlation-clear");
    clear.hidden = !focus && !selected;
    clear.textContent = focus ? "Clear focus" : "Clear selection";
    $("correlation-lanes").innerHTML = Object.entries(lanes).filter(([key]) => !confidence() || confidence() === key)
      .map(([key, lane]) => {
        const matching = links.filter((edge) => edge.confidence === key).sort(relationshipOrder);
        const limit = laneLimits[key] || pageSize;
        return `<section class="correlation-lane" data-confidence="${key}" aria-labelledby="correlation-lane-${key}">
          <h4 id="correlation-lane-${key}"><i class="correlation-sample" aria-hidden="true"></i>${lane.title}<span>${formatter.format(matching.length)}</span></h4>
          <p>${lane.help}</p>
          ${matching.slice(0, limit).map(relationCard).join("")}
          ${matching.length ? "" : '<p class="correlation-empty">No matching relationships.</p>'}
          ${matching.length > limit ? `<button type="button" class="btn correlation-more" data-correlation-lane="${key}">Show more relationships</button>` : ""}
        </section>`;
      }).join("");
  }

  function sourceCard(record, index) {
    const details = [record.machine, caseTime(record.time)].filter(Boolean);
    const hasReference = record.record && record.line > 0;
    const hasPosition = record.recorded_path && record.analysis != null && record.row > 0;
    const name = record.description || "Source record";
    const fields = Object.entries(record.fields || {});
    const fileName = record.file?.split(/[\\/]/).at(-1);
    return `<article class="correlation-source">
      <h5>${escapeHtml(name)}</h5>
      ${details.length ? `<p>${escapeHtml(details.join(" · "))}</p>` : ""}
      ${fileName ? `<p class="correlation-source-file" title="${escapeHtml(record.file)}">${escapeHtml(fileName)}</p>` : ""}
      ${fields.length ? `<details class="correlation-fields"><summary>Original fields</summary><dl>${fields.map(([name, value]) =>
        `<dt>${escapeHtml(name)}</dt><dd>${escapeHtml(value)}</dd>`).join("")}</dl></details>` : ""}
      ${hasReference || hasPosition
        ? `<button type="button" class="btn" data-correlation-record="${index}">Open source row ${escapeHtml(record.line || record.row)}</button>`
        : "<p>Source row unavailable.</p>"}
    </article>`;
  }

  function selectedItem() {
    return selected?.edge ? edges.get(selected.edge) : entities.get(selected?.node);
  }

  function renderEvidence() {
    const item = selectedItem();
    const panel = $("correlation-evidence");
    if (!item) {
      panel.innerHTML = '<p class="correlation-empty">Select an entity or a relationship to inspect its evidence.</p>';
      return;
    }
    const isEdge = Boolean(selected.edge);
    const category = isEdge ? lanes[item.confidence]?.badge : kindLabel(item.kind);
    const joiner = item.confidence === "candidate" ? " → " : " ↔ ";
    const heading = isEdge ? `${entities.get(item.source).label}${joiner}${entities.get(item.target).label}` : item.label;
    const description = isEdge ? item.explanation : item.kind === "observation"
      ? "Saved observation from the investigation log." : "Source records that name this entity.";
    const records = item.records || [];
    const next = item.confidence === "candidate"
      ? "Compare both source rows for a shared identifier or an action that connects the events."
      : "Open a source row to check its original fields.";
    panel.innerHTML = `<span class="correlation-badge" data-confidence="${isEdge ? item.confidence : ""}">${escapeHtml(category || "Relationship")}</span>
      <h4 id="correlation-selection-title" tabindex="-1">${escapeHtml(heading)}</h4>
      ${isEdge ? `<p class="correlation-relation-name">${escapeHtml(relationLabel(item))}</p>` : ""}
      ${description ? `<p>${escapeHtml(description)}</p>` : ""}
      ${isEdge ? `<p class="correlation-next">${next}</p>` : ""}
      <h5 class="correlation-record-heading">Supporting records <span>${formatter.format(records.length)}${item.count > records.length ? ` of ${formatter.format(item.count)}` : ""}</span></h5>
      ${records.map(sourceCard).join("") || '<p class="correlation-empty">No source rows are available for this item.</p>'}`;
    panel.scrollTop = 0;
  }

  function selectFirstRelationship() {
    const links = visibleEdges().slice().sort(relationshipOrder);
    const first = links.find((edge) => edge.confidence === "observed") || links[0];
    selected = first ? { edge: first.id } : null;
  }

  function render() {
    const links = visibleEdges();
    renderIndex();
    renderLanes(links);
    renderEvidence();
    const total = payload.edges.length;
    const observations = payload.summary?.observations ?? payload.nodes.filter((node) => node.kind === "observation").length;
    $("correlation-export").disabled = !payload.nodes.length;
    const linkCount = links.length === total ? quantity(total, "relationship")
      : `${formatter.format(links.length)} of ${quantity(total, "relationship")} visible`;
    $("correlation-summary").textContent = [
      quantity(observations, "saved observation"), linkCount,
      payload.summary?.unresolved ? `${formatter.format(payload.summary.unresolved)} observation(s) without verified source rows` : "",
      payload.summary?.omitted ? "Graph size limit reached" : "",
    ].filter(Boolean).join(" · ");
  }

  function loadMessage(message) {
    $("correlation-summary").textContent = message;
    $("correlation-start").hidden = true;
    $("correlation-content").hidden = true;
    $("correlation-export").disabled = true;
  }

  async function load() {
    const id = state.openCase.id;
    activeRequest?.abort();
    const request = new AbortController();
    activeRequest = request;
    sourceRevision += 1;
    loadMessage("Building evidence correlations…");
    const params = new URLSearchParams({
      minutes: $("correlation-minutes").value,
      include_false_positives: $("correlation-false-positives").checked,
    });
    try {
      const graph = await apiAbortable(`/api/cases/${id}/graph/correlations?${params}`, request.signal);
      if (request !== activeRequest || !caseIsCurrent(id)) return;
      payload = graph;
      entities = new Map(graph.nodes.map((node) => [node.id, node]));
      edges = new Map(graph.edges.map((edge) => [edge.id, edge]));
      adjacency = new Map(graph.nodes.map((node) => [node.id, []]));
      const hosts = new Map(graph.nodes.filter((node) => node.kind === "host")
        .map((node) => [node.label.toLowerCase(), node.id]));
      for (const edge of graph.edges) {
        adjacency.get(edge.source)?.push(edge);
        if (edge.target !== edge.source) adjacency.get(edge.target)?.push(edge);
        if (edge.relation === "same_process_id" || edge.relation === "same_host_sequence") {
          const host = hosts.get(edge.records[0]?.machine?.toLowerCase());
          if (host) adjacency.get(host).push(edge);
        }
      }
      if (!entities.has(focus)) focus = "";
      if (!selectedItem() || (selected?.edge && !visibleEdges().some((edge) => edge.id === selected.edge))) selectFirstRelationship();
      if (!entities.size) {
        loadMessage("No saved observations yet. In Analyses, tag a row that names a host or account. Return here to inspect its relationships.");
        $("correlation-start").hidden = false;
        return;
      }
      $("correlation-content").hidden = false;
      render();
    } catch (error) {
      if (request !== activeRequest || !caseIsCurrent(id) || error.name === "AbortError") return;
      payload = null;
      loadMessage(`Evidence correlations could not be loaded. ${error.message}`);
    }
  }

  function reset() {
    activeRequest?.abort();
    activeRequest = null;
    payload = null;
    entities.clear();
    edges.clear();
    adjacency.clear();
    focus = "";
    selected = null;
    sourceRevision += 1;
    laneLimits = {};
    entityLimits = {};
    $("correlation-search").value = "";
    $("correlation-confidence").value = "";
    $("correlation-minutes").value = "30";
    $("correlation-false-positives").checked = false;
    loadMessage("");
    for (const id of ["correlation-entities", "correlation-lanes", "correlation-evidence"]) $(id).replaceChildren();
  }

  async function openRecord(index) {
    const record = selectedItem()?.records?.[index];
    const id = state.openCase?.id;
    if (!record || !id) return;
    const revision = ++sourceRevision;
    const current = () => revision === sourceRevision && caseIsCurrent(id) && $("graph-view").style.display !== "none";
    try {
      if (record.record && record.line > 0) {
        const params = new URLSearchParams({ record: record.record, line: record.line });
        const proof = await api(`/api/cases/${id}/tracking/source?${params}`);
        if (!current()) return;
        await openVerifiedSource(proof, id, "Evidence correlations");
      } else if (current() && record.recorded_path && record.analysis != null && record.row > 0) {
        await openGridRecord(record.analysis, record.row, "Evidence correlations",
          verifiedSource(id, record.analysis, record.row, record.recorded_path));
      }
    } catch (error) {
      if (revision === sourceRevision && caseIsCurrent(id)) say(error.message, true);
    }
  }

  function exportView() {
    if (!payload || !entities.size) return;
    const links = visibleEdges();
    const visible = new Set(links.flatMap((edge) => [edge.source, edge.target]));
    if (focus) visible.add(focus);
    const nodes = focus || confidence() ? payload.nodes.filter((node) => visible.has(node.id)) : payload.nodes;
    const data = {
      minutes: payload.minutes,
      include_false_positives: $("correlation-false-positives").checked,
      confidence: confidence() || "all",
      focused_entity: focus || null,
      nodes,
      edges: links,
    };
    const href = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: "application/json" }));
    const link = document.createElement("a");
    link.href = href;
    link.download = `kogarasu-correlations-${state.openCase.id.slice(0, 8)}.json`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(href), 1000);
  }

  function activate(event) {
    const item = event.target.closest("button");
    if (!item) return;
    const { correlationNode: node, correlationEdge: edge, correlationRecord: record,
      correlationEntities: group, correlationLane: lane } = item.dataset;
    if (record != null) { openRecord(Number(record)); return; }
    if (group) {
      entityLimits[group] = (entityLimits[group] || pageSize) + pageSize;
      renderIndex();
      $("correlation-entities").querySelector(`[data-correlation-entities="${group}"]`)?.focus();
      return;
    }
    if (lane) {
      laneLimits[lane] = (laneLimits[lane] || pageSize) + pageSize;
      renderLanes(visibleEdges());
      $("correlation-lanes").querySelector(`[data-correlation-lane="${lane}"]`)?.focus();
      return;
    }
    if (node) {
      focus = node;
      selected = { node };
      laneLimits = {};
    } else if (edge) {
      selected = { edge };
    } else {
      return;
    }
    sourceRevision += 1;
    render();
    if (node) $("correlation-lanes").scrollTop = 0;
    $("correlation-selection-title")?.focus({ preventScroll: true });
  }

  $("correlation-start").addEventListener("click", () => showTab("analyses"));
  $("correlation-content").addEventListener("click", activate);
  $("correlation-search").addEventListener("input", () => {
    entityLimits = {};
    renderIndex();
    $("correlation-entities").scrollTop = 0;
  });
  $("correlation-clear").addEventListener("click", () => {
    focus = "";
    selected = null;
    laneLimits = {};
    sourceRevision += 1;
    render();
    $("correlation-lanes").scrollTop = 0;
    $("correlation-search").focus();
  });
  $("correlation-minutes").addEventListener("change", load);
  $("correlation-false-positives").addEventListener("change", load);
  $("correlation-confidence").addEventListener("change", () => {
    if (!payload || $("correlation-content").hidden) return;
    if (!selected || (selected.edge && !visibleEdges().some((edge) => edge.id === selected.edge))) selectFirstRelationship();
    laneLimits = {};
    sourceRevision += 1;
    render();
    $("correlation-lanes").scrollTop = 0;
  });
  $("correlation-export").addEventListener("click", exportView);
  return { load, reset };
})();
