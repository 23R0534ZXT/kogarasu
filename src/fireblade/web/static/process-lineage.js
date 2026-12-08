/* The map draws only launch and activity links established by source records. */
const processLineage = (() => {
  const dialog = $("pivot-modal");
  const parentNotes = {
    no_identity: "The source does not identify a process instance by a recorded unique identifier.",
    unrecorded: "No matching parent creation record was found in the analyses read.",
    ambiguous: "The recorded identity points to more than one possible creation record.",
    unresolved_time: "The available timestamps do not establish which process started first.",
  };
  let caseId = null;
  let result = null;
  let nodes = new Map();
  let links = new Map();
  let incoming = new Map();
  let outgoing = new Map();
  let trail = [];
  let selection = null;
  let records = [];
  let opener = null;
  let request = 0;
  let sourceRequest = 0;

  const anchorId = () => result.node_id || result.anchor.id;
  const currentId = () => trail.at(-1);
  const asProcess = (id) => id === anchorId() && result.summary.process_node_id || id;
  const displayName = (node) => String(node?.label || "Process identity unavailable");
  const readableTime = (time) => caseTime(time);
  const fileName = (path) => String(path || "").split(/[\\/]/).at(-1);
  const hasSource = (node) => Boolean((node?.reference?.record && node.reference.line > 0)
    || (node?.recorded_path && node.analysis != null && node.row > 0));
  const relationshipName = (edge) => edge.relation === "parent_of" ? "Recorded launch" : "Same process identity";
  const quantity = (count, singular, plural) => `${count} ${count === 1 ? singular : plural}`;
  const emptyLabel = (label) => `<p class="lineage-empty">${label}</p>`;

  function nodeCard(node, variant = "") {
    const title = displayName(node);
    const meta = [node.pid && `PID ${node.pid}`, node.time && readableTime(node.time)].filter(Boolean);
    const detail = node.kind === "activity" ? node.detail : node.command;
    return `<button type="button" class="lineage-node ${variant}" data-lineage-node="${escapeHtml(node.id)}"
      aria-pressed="${selection?.node === node.id}" title="${escapeHtml([title, detail].filter(Boolean).join(" · "))}">
      <span class="lineage-node-name">${escapeHtml(title)}</span>
      ${variant === "lineage-direct-parent" ? '<span class="lineage-parent-label">Recorded parent</span>' : ""}
      ${meta.length ? `<span class="lineage-node-meta">${escapeHtml(meta.join(" · "))}</span>` : ""}
      ${detail && detail !== title ? `<span class="lineage-node-detail">${escapeHtml(detail)}</span>` : ""}
    </button>`;
  }

  function edgeButton(edge, direction) {
    const label = relationshipName(edge);
    const name = edge.relation === "parent_of" ? `${label} by ${displayName(nodes.get(edge.source))}` : label;
    return `<button type="button" class="lineage-edge lineage-edge-${direction}" data-lineage-edge="${escapeHtml(edge.id)}"
      aria-label="${escapeHtml(name)}" aria-pressed="${selection?.edge === edge.id}"><span>${label}</span></button>`;
  }

  function reportedParent(node) {
    const fields = [
      ["Image", node?.parent_image], ["PID", node?.parent_pid],
      ["GUID", node?.parent_guid], ["Unique ID", node?.parent_unique_id], ["Command", node?.parent_command],
    ].filter(([, value]) => value != null && value !== "");
    if (!fields.length) return "";
    return `<div class="lineage-reported"><strong>Parent reported by this row</strong>
      <dl>${fields.map(([name, value]) => `<dt>${name}</dt><dd>${escapeHtml(value)}</dd>`).join("")}</dl></div>`;
  }

  function parentEdge(id) {
    const edges = incoming.get(id) || [];
    return edges.length === 1 ? edges[0] : null;
  }

  function renderAncestors(focused, process) {
    const chain = [];
    const seen = new Set([process?.id]);
    let edge = process && parentEdge(process.id);
    while (edge && !seen.has(edge.source)) {
      chain.unshift(edge);
      seen.add(edge.source);
      edge = parentEdge(edge.source);
    }
    const target = $("lineage-ancestors");
    if (!chain.length) {
      const fromAnchor = focused.id === anchorId();
      const reason = fromAnchor && (result.summary.parent_explanation || parentNotes[result.summary.parent_status]);
      const source = process || focused;
      const candidates = (result.candidates || []).filter((item) => item.child.id === source.id);
      const reports = (result.parent_reports || []).filter((item) => item.child.id === source.id);
      target.innerHTML = `${reportedParent(source)}
        <div class="lineage-unresolved"><strong>Parent not established</strong>
        <p>${escapeHtml(reason || "The current result contains no verified parent creation record.")}</p></div>
        ${reports.map((item) => `<article class="lineage-pid-lead"><strong>Parent reported in a matching child record</strong>
          <p>${escapeHtml([item.record.parent_image, item.record.parent_pid && `PID ${item.record.parent_pid}`, item.record.parent_guid, item.record.parent_unique_id].filter(Boolean).join(" · "))}</p>
          <button type="button" class="btn" data-lineage-report="${result.parent_reports.indexOf(item)}">Inspect matching child record</button></article>`).join("")}
        ${candidates.map((item) => `<article class="lineage-pid-lead"><strong>Possible parent · ${item.basis === "reported_identity" ? "creator identity" : item.basis === "same_snapshot" ? "snapshot PID" : "PID match"}</strong>
          <p>${escapeHtml(displayName(item.record))} · ${escapeHtml(readableTime(item.record.time))}</p>
          <button type="button" class="btn" data-lineage-candidate="${result.candidates.indexOf(item)}">Inspect candidate</button></article>`).join("")}`;
      return;
    }
    target.innerHTML = `<ol class="lineage-chain">${chain.map((edge, index) => {
      const direct = index === chain.length - 1;
      return `<li>${nodeCard(nodes.get(edge.source), direct ? "lineage-direct-parent" : "")}
        ${edgeButton(edge, direct ? "across" : "down")}</li>`;
    }).join("")}</ol>`;
  }

  function renderSelected(focused, process) {
    $("lineage-anchor-title").textContent = focused.kind === "process" ? "Selected process" : "Selected record";
    const association = process?.id !== focused.id && (outgoing.get(process?.id) || [])
      .find((edge) => edge.relation === "same_process" && edge.target === focused.id);
    $("lineage-anchor").innerHTML = association
      ? `${nodeCard(process, "lineage-node-focus")}${edgeButton(association, "down")}${nodeCard(focused, "lineage-node-origin")}`
      : nodeCard(focused, "lineage-node-focus");
  }

  function renderBranches(focused, process) {
    const related = outgoing.get(process?.id) || [];
    const block = (relation, empty) => {
      const edges = related.filter((edge) => edge.relation === relation && edge.target !== focused.id);
      return edges.length ? `<ul class="lineage-branches-list">${edges.map((edge) => `<li>
        ${edgeButton(edge, "incoming")}${nodeCard(nodes.get(edge.target))}</li>`).join("")}</ul>` : emptyLabel(empty);
    };
    $("lineage-children").innerHTML = block("parent_of", "No verified child process in this result.");
    $("lineage-activity").innerHTML = block("same_process", "No activity linked by process identity.");
  }

  function renderContext(focused) {
    $("lineage-artifact-context")?.remove();
    if (focused.id !== anchorId() || !result.context?.length) return;
    const section = document.createElement("section");
    section.id = "lineage-artifact-context";
    section.setAttribute("aria-label", "Related artifact records");
    section.innerHTML = `<h4>Related artifact records</h4>${result.context.map((item, index) =>
      `<button type="button" class="btn" data-lineage-context="${index}">${escapeHtml(item.family)} · ${escapeHtml(displayName(item.record))}</button>`).join("")}`;
    $("lineage-activity").closest("section").after(section);
  }

  function renderTrail() {
    $("lineage-path").innerHTML = trail.map((id, index) => {
      const label = escapeHtml(displayName(nodes.get(id)));
      return index === trail.length - 1
        ? `<span aria-current="location">${label}</span>`
        : `<button type="button" class="btn lineage-path-step" data-lineage-trail="${index}">${label}</button>`;
    }).join('<span class="lineage-path-separator" aria-hidden="true">›</span>');
    $("lineage-recentre").hidden = trail.length < 2;
  }

  function sourceCard(record, index) {
    const name = displayName(record);
    const line = record.reference?.line || record.row;
    const identityFields = [
      ["Process GUID", record.guid], ["Parent GUID", record.parent_guid],
      ["Process unique ID", record.unique_id], ["Creator unique ID", record.parent_unique_id],
      ["Device", record.device_id], ["EPID (source field)", record.epid], ["Parent image", record.parent_image], ["Parent PID", record.parent_pid],
    ].filter(([, value]) => value);
    const location = [fileName(record.file), line && `row ${line}`,
      record.source_span && `text lines ${record.source_span.join("–")}`].filter(Boolean).join(" · ");
    const clock = { capture: "Capture", start: "Start" }[record.time_basis];
    const stamp = [clock, readableTime(record.time)].filter(Boolean).join(" ");
    const time = [record.host, stamp, record.pid && `PID ${record.pid}`].filter(Boolean).join(" · ");
    const details = [record.image, record.command, record.detail]
      .filter((value, position, values) => value && value !== name && values.indexOf(value) === position);
    return `<article class="lineage-source">
      <h5>${escapeHtml(name)}</h5>
      ${time ? `<p>${escapeHtml(time)}</p>` : ""}
      ${identityFields.length ? `<dl class="lineage-identity-fields">${identityFields.map(([key, value]) =>
        `<dt>${key}</dt><dd>${escapeHtml(value)}</dd>`).join("")}</dl>` : ""}
      ${details.map((value) => `<p class="lineage-evidence-value">${escapeHtml(value)}</p>`).join("")}
      ${location ? `<p class="lineage-source-location" title="${escapeHtml(record.file || "")}">${escapeHtml(location)}</p>` : ""}
      ${hasSource(record) ? `<button type="button" class="btn" data-lineage-source="${index}">${record.analysis == null ? "View source row" : "Open in Analyses"}</button>`
        : "<p>Source row unavailable.</p>"}
      ${record.parent_reference && record.parent_reference.line !== line ? `<button type="button" class="btn" data-lineage-parent-field="${index}">Open parent PID field</button>` : ""}
    </article>`;
  }

  function renderEvidence() {
    const candidate = result.candidates?.[selection?.candidate];
    const report = result.parent_reports?.[selection?.report];
    const context = result.context?.[selection?.context];
    const link = links.get(selection?.edge);
    const node = nodes.get(selection?.node);
    let label, kind, reason;
    if (context) {
      const descriptors = {
        SRUM: ["Usage record", "SRUM records application usage for this executable."],
        "Process creation": ["Matching image", "This creation record names the executable shown in the selected artifact."],
      };
      const [category, description] = descriptors[context.family] || ["Configuration record", "This configuration names the executable."];
      const host = context.host_status === "matched" ? "The host matches the selected row."
        : "The full image paths match. At least one row lacks a recorded host.";
      label = displayName(context.record);
      kind = category;
      reason = `${description} ${host} A launch relationship requires separate evidence.`;
      records = [context.record];
    } else if (report) {
      label = "Parent reported by a matching child record";
      kind = "Correlated child record";
      reason = report.explanation;
      records = [report.record, report.child];
    } else if (candidate) {
      label = `${displayName(candidate.record)} → ${displayName(candidate.child)}`;
      kind = candidate.basis === "reported_identity" ? "Correlated parent" : "PID candidate";
      reason = candidate.explanation;
      records = candidate.records || [candidate.record, candidate.child];
    } else if (link) {
      label = `${displayName(nodes.get(link.source))} → ${displayName(nodes.get(link.target))}`;
      kind = "Observed link";
      reason = link.explanation;
      records = link.records || [];
    } else {
      label = displayName(node);
      kind = node?.kind === "process" ? "Process creation" : "Source event";
      reason = node?.kind === "process" ? "Process creation recorded in the source." : "Event recorded in the source.";
      records = node ? [node] : [];
    }
    const evidence = $("lineage-evidence");
    evidence.innerHTML = `<div class="lineage-inspected">
      <span class="lineage-evidence-kind" data-observed="${Boolean(link)}">${kind}</span>
      <h4 id="lineage-inspected-title" tabindex="-1">${escapeHtml(label)}</h4>
      ${link ? `<p class="lineage-inspected-relation">${relationshipName(link)}</p>` : ""}
      <p class="lineage-explanation">${escapeHtml(reason)}</p>
      ${node?.kind === "process" && node.id !== currentId() ? `<button type="button" class="btn" data-lineage-focus="${escapeHtml(node.id)}">Focus in map</button>` : ""}
    </div>
    <h5 class="lineage-source-title">${quantity(records.length, "source record", "source records")}</h5>
    ${records.map(sourceCard).join("")}`;
    evidence.scrollTop = 0;
  }

  function drawWires() {
    const stage = $("lineage-map");
    const layer = $("lineage-wires");
    const focus = $("lineage-anchor").querySelector(".lineage-node-focus");
    if (!focus || !stage.offsetWidth) return;
    const area = stage.getBoundingClientRect();
    const scale = area.width / stage.offsetWidth;
    const coordinates = (card) => {
      const box = card.getBoundingClientRect();
      return {
        left: (box.left - area.left) / scale,
        right: (box.right - area.left) / scale,
        y: (box.top + box.height / 2 - area.top) / scale,
      };
    };
    const wire = (source, target, edge) => {
      if (!edge || target.left <= source.right) return "";
      const bend = (source.right + target.left) / 2;
      const top = Math.min(source.y, target.y);
      const height = Math.abs(source.y - target.y);
      const end = edge.relation === "parent_of" ? "arrow" : "dot";
      return `<div class="lineage-wire" data-active="${selection?.edge === edge.id}">
        <i style="left:${source.right}px;top:${source.y}px;width:${bend - source.right}px;height:1px"></i>
        <i style="left:${bend}px;top:${top}px;width:1px;height:${height}px"></i>
        <i style="left:${bend}px;top:${target.y}px;width:${target.left - bend}px;height:1px"></i>
        <i class="lineage-wire-${end}" style="left:${target.left}px;top:${target.y}px"></i>
      </div>`;
    };
    const middle = coordinates(focus);
    const direct = $("lineage-ancestors").querySelector(".lineage-direct-parent");
    const parent = direct ? wire(coordinates(direct), middle, parentEdge(focus.dataset.lineageNode)) : "";
    const branches = [...stage.querySelectorAll(".lineage-branches-list li")].map((item) => {
      const edge = links.get(item.querySelector(".lineage-edge").dataset.lineageEdge);
      return wire(middle, coordinates(item.querySelector(".lineage-node")), edge);
    });
    layer.innerHTML = parent + branches.join("");
  }

  function render() {
    const focused = nodes.get(currentId());
    const candidate = nodes.get(asProcess(focused.id));
    const process = candidate?.kind === "process" ? candidate : null;
    renderTrail();
    renderAncestors(focused, process);
    renderSelected(focused, process);
    renderBranches(focused, process);
    renderContext(focused);
    renderEvidence();
    requestAnimationFrame(drawWires);
  }

  function fill(payload) {
    result = payload;
    nodes = new Map(payload.nodes.map((node) => [node.id, node]));
    nodes.set(payload.anchor.id, payload.anchor);
    links = new Map(payload.edges.filter((edge) => edge.confidence === "observed"
      && nodes.has(edge.source) && nodes.has(edge.target)).map((edge) => [edge.id, edge]));
    incoming = new Map();
    outgoing = new Map();
    for (const edge of links.values()) {
      if (edge.relation === "parent_of") {
        if (!incoming.has(edge.target)) incoming.set(edge.target, []);
        incoming.get(edge.target).push(edge);
      }
      if (!outgoing.has(edge.source)) outgoing.set(edge.source, []);
      outgoing.get(edge.source).push(edge);
    }
    trail = [anchorId()];
    const parent = parentEdge(asProcess(anchorId()));
    selection = parent ? { edge: parent.id } : { node: anchorId() };
    const anchor = payload.anchor;
    const location = [fileName(anchor.file), anchor.reference?.line && `row ${anchor.reference.line}`].filter(Boolean).join(" · ");
    $("lineage-context").textContent = [anchor.host, readableTime(anchor.time), location].filter(Boolean).join(" · ");
    const summary = payload.summary;
    const scope = summary.scanned > 0 && Number.isFinite(summary.analyses)
      ? `${quantity(summary.analyses, "analysis", "analyses")} in scope` : "Selected record only";
    $("lineage-scan").textContent = [scope,
      summary.limited && "Result limited"].filter(Boolean).join(" · ");
    render();
  }

  async function open(parameters, originalRow) {
    const id = state.openCase?.id;
    if (!id) return;
    const revision = ++request;
    sourceRequest += 1;
    try {
      const task = {};
      const payload = await runTask("process-lineage", parameters, "Tracing process lineage", id, task);
      if (!payload || !task.operation?.foreground || revision !== request || state.openCase?.id !== id) return;
      caseId = id;
      opener = originalRow;
      fill(payload);
      dialog.classList.add("show");
      $("lineage-overview").scrollTo(0, 0);
      $("lineage-title").focus();
    } catch (error) {
      if (revision === request && state.openCase?.id === id) say(error.message, true);
    }
  }

  async function openEvidence(index, parentField = false) {
    const record = records[index];
    if (!hasSource(record)) return;
    const revision = ++sourceRequest;
    const current = () => revision === sourceRequest && state.openCase?.id === caseId && dialog.classList.contains("show");
    try {
      const reference = parentField ? record.parent_reference : record.reference;
      if (reference?.record && reference.line > 0) {
        const params = new URLSearchParams({ record: reference.record, line: reference.line });
        const proof = await api(`/api/cases/${caseId}/tracking/source?${params}`);
        if (!current()) return;
        closeModals();
        await openVerifiedSource(proof, caseId, "Process lineage");
      } else if (current() && record.recorded_path) {
        closeModals();
        await openGridRecord(record.analysis, record.row, "Process lineage",
          verifiedSource(caseId, record.analysis, record.row, record.recorded_path));
      }
    } catch (error) {
      if (revision === sourceRequest && state.openCase?.id === caseId) say(error.message, true);
    }
  }

  function setTrail(next) {
    trail = next;
    selection = { node: currentId() };
    sourceRequest += 1;
    render();
    $("lineage-overview").scrollTo(0, 0);
    $("lineage-inspected-title").focus({ preventScroll: true });
  }

  function close() {
    closeModals();
    if (!opener?.isConnected) return;
    opener.tabIndex = -1;
    opener.focus({ preventScroll: true });
  }

  dialog.addEventListener("click", (event) => {
    const button = event.target.closest("button");
    if (!button) return;
    const { lineageNode: node, lineageEdge: edge, lineageSource: source,
      lineageFocus: focus, lineageTrail: position } = button.dataset;
    if (source != null) { openEvidence(Number(source)); return; }
    if (button.dataset.lineageParentField != null) { openEvidence(Number(button.dataset.lineageParentField), true); return; }
    const inspection = [["candidate", button.dataset.lineageCandidate], ["report", button.dataset.lineageReport],
      ["context", button.dataset.lineageContext]].find(([, index]) => index != null);
    if (inspection) {
      selection = { [inspection[0]]: Number(inspection[1]) };
      sourceRequest += 1;
      render();
      $("lineage-inspected-title").focus({preventScroll: true});
      return;
    }
    if (position != null) { setTrail(trail.slice(0, Number(position) + 1)); return; }
    if (focus) {
      const previous = trail.indexOf(focus);
      setTrail(previous >= 0 ? trail.slice(0, previous + 1) : [...trail, focus]);
      return;
    }
    if (!node && !edge) return;
    selection = node ? { node } : { edge };
    sourceRequest += 1;
    render();
    $("lineage-inspected-title").focus({ preventScroll: true });
  });
  $("lineage-recentre").addEventListener("click", () => setTrail(trail.slice(0, 1)));
  $("lineage-close").addEventListener("click", close);
  dialog.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      event.stopPropagation();
      close();
    } else if (event.key === "Tab") {
      const buttons = [...dialog.querySelectorAll("button:not(:disabled)")].filter((button) => button.getClientRects().length);
      const index = buttons.indexOf(document.activeElement);
      if (event.shiftKey ? index <= 0 : index === buttons.length - 1) {
        event.preventDefault();
        (event.shiftKey ? buttons.at(-1) : buttons[0])?.focus();
      }
    }
  });
  new ResizeObserver(drawWires).observe($("lineage-map"));

  return { open };
})();
