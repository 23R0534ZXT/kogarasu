/* The case's manual artifact reviews. Area browsing never changes a review. */
"use strict";

const artifactChecklist = (() => {
  const statuses = {
    pending: "To review", in_progress: "In progress", reviewed: "Reviewed",
    unavailable: "Unavailable", not_applicable: "Not applicable",
  };
  let statusFilter = "";
  let editing = null;
  let loadRevision = 0;
  let loadedCase = null;
  let loadingCase = null;

  function node(tag, value, className) {
    const result = document.createElement(tag);
    if (value !== undefined) result.textContent = value;
    if (className) result.className = className;
    return result;
  }

  const open = check => check.status === "in_progress" || check.status === "pending";
  function rank(check) {
    if (check.follow_up) return 0;
    if (check.status === "in_progress") return 1;
    return check.status === "pending" ? 2 : 3;
  }

  function matchingChecks(includeOtherStatuses = false) {
    const words = $("checklist-search").value.trim().toLocaleLowerCase().split(/\s+/).filter(Boolean);
    const platform = $("checklist-platform").value;
    const followOnly = $("checklist-follow-only").checked;
    return workspaceState.checklist.filter(check => {
      if ((platform && check.platform !== platform) || (!includeOtherStatuses && statusFilter && check.status !== statusFilter) ||
          (followOnly && !check.follow_up)) return false;
      const text = [check.label, check.platform, check.prompt, check.note].join(" ").toLocaleLowerCase();
      return words.every(word => text.includes(word));
    }).sort((left, right) => rank(left) - rank(right));
  }

  const actionable = check => check.follow_up || open(check);

  function nextCheck(checks, previous) {
    const position = checks.findIndex(check => check.id === previous);
    return checks.slice(position + 1).find(actionable) || checks.slice(0, Math.max(0, position)).find(actionable);
  }

  function card(check) {
    const item = node("article", undefined, "artifact-check");
    const title = node("button", check.label, "checklist-item-title");
    title.type = "button";
    title.dataset.check = check.id;
    const status = node("span", statuses[check.status], "review-state");
    status.dataset.state = check.status;
    const platform = node("span", check.platform, "checklist-platform-label");
    item.append(title, status, platform);
    if (check.follow_up) item.append(node("span", "Follow-up", "checklist-flag"));
    const text = node("p", check.note || check.prompt, "checklist-excerpt");
    if (check.note) text.prepend(node("strong", "Note · "));
    item.append(text);
    if (check.areas?.length) {
      const areas = node("button", "Related evidence areas", "checklist-area-link");
      areas.type = "button";
      areas.dataset.checkAreas = check.id;
      areas.setAttribute("aria-label", "Evidence areas for " + check.label);
      item.append(areas);
    }
    if (check.action_id) {
      const action = node("button", "Open linked action", "checklist-area-link");
      action.type = "button";
      action.onclick = async () => {
        const caseId = state.openCase?.id;
        try {
          const workspace = await api(`/api/cases/${caseId}/workspace`);
          if (state.openCase?.id !== caseId || !action.isConnected) return;
          const linked = workspace.actions.find(item => item.id === check.action_id);
          if (!linked) throw new Error("The linked action was removed.");
          setOpen(false, false);
          showTab("actions");
          showWorkspaceSub("actions");
          openActionEditor({...linked, _caseId: caseId});
        } catch (error) {
          if (state.openCase?.id === caseId) say(error.message, true);
        }
      };
      item.append(action);
    }
    if (check.sources && !check.sources.length) {
      item.append(node("span", "Source unavailable", "checklist-excerpt"));
    } else if (check.sources) {
      const links = node("div", undefined, "checklist-source-links");
      for (const source of check.sources) {
        const go = node("button", "Go to " + source.label, "checklist-area-link");
        go.type = "button";
        go.title = source.record;
        go.onclick = () => openFamilySource(source);
        links.append(go);
      }
      const count = check.tagged_count;
      const button = node("button", count + (count === 1 ? " tagged item" : " tagged items"), "checklist-area-link");
      button.type = "button";
      button.disabled = !count;
      button.setAttribute("aria-expanded", "false");
      const records = node("div", undefined, "checklist-tagged-rows");
      const toggle = () => {
        if (button.getAttribute("aria-expanded") === "true") {
          button.setAttribute("aria-expanded", "false");
          records.replaceChildren();
        } else {
          button.setAttribute("aria-expanded", "true");
          showTagged(check, records);
        }
      };
      button.onclick = toggle;
      button.oncontextmenu = event => {
        event.preventDefault();
        if (button.getAttribute("aria-expanded") !== "true") toggle();
      };
      item.append(links, button, records);
    }
    return item;
  }

  async function openFamilySource(source) {
    const caseId = state.openCase?.id;
    const current = () => Boolean(caseId) && state.openCase?.id === caseId;
    if (!current()) return;
    try {
      if (source.analysis == null) {
        await apiPost(`/api/cases/${caseId}/closed/${source.closed_index}/reopen`, {recorded_path: source.recorded_path});
        if (!current() || !await openCase(caseId, source.recorded_path)) return;
      }
      const analysis = state.openCase.analyses.find(item => item.recorded_path === source.recorded_path);
      if (!current() || !analysis) throw new Error("The analysis changed. Reopen the checklist.");
      setOpen(false, false);
      if (!source.rows) {
        showTab("analyses");
        await selectReviewAnalysis(analysis.index);
        return;
      }
      const confirm = async signal => {
        const params = new URLSearchParams({record: source.record, line: 1});
        const proof = await apiAbortable(`/api/cases/${caseId}/tracking/source?${params}`, signal);
        if (proof.analysis !== analysis.index || proof.row_id !== source.first_row)
          throw new Error("The source moved. Reopen the checklist.");
      };
      await openGridRecord(analysis.index, source.first_row, source.label, {recordedPath: source.recorded_path, current, confirm});
    } catch (error) {
      if (current()) say(error.message, true);
    }
  }

  async function showTagged(check, list, offset = 0) {
    const caseId = state.openCase?.id;
    const marker = node("span", "Reading tagged rows…", "note");
    list.append(marker);
    try {
      const result = await api(`/api/cases/${caseId}/checklist/${encodeURIComponent(check.id)}/tagged?offset=${offset}`);
      if (!marker.isConnected || state.openCase?.id !== caseId) return;
      marker.remove();
      for (const row of result.rows) {
        const link = node("a", `${row.source} · row ${row.line} · ${row.tags}`);
        link.href = evidenceHref(caseId, row);
        link.target = "_blank";
        link.rel = "noopener";
        list.append(link);
      }
      if (result.next_offset != null) {
        const more = node("button", "More tagged rows", "checklist-area-link");
        more.type = "button";
        more.onclick = () => { more.remove(); showTagged(check, list, result.next_offset); };
        list.append(more);
      } else if (!list.childElementCount) list.append(node("span", "No tagged rows.", "note"));
    } catch (error) {
      marker.textContent = error.message;
    }
  }

  function renderQueue() {
    const checks = workspaceState.checklist;
    const counts = Object.fromEntries(Object.keys(statuses).map(status => [status, 0]));
    let followUps = 0;
    for (const check of checks) {
      counts[check.status]++;
      if (check.follow_up) followUps++;
    }
    $("checklist-case").textContent = state.openCase?.name || "";
    $("artifact-check-count").textContent = checks.length ? counts.reviewed + " of " + checks.length + " reviewed" : "";
    const trigger = $("checklist-toggle");
    trigger.disabled = !state.openCase;
    $("checklist-badge").textContent = checks.length ? counts.reviewed + "/" + checks.length : "—";
    trigger.title = checks.length ? counts.pending + " to review · " + counts.in_progress + " in progress · " + followUps + " flagged" : "Open the case investigation checklist";
    trigger.setAttribute("aria-label", "Investigation checklist" + (checks.length ? " · " + counts.reviewed + " of " + checks.length + " reviewed" : ""));
    $("artifact-check-progress").max = checks.length || 1;
    $("artifact-check-progress").value = counts.reviewed;
    $("artifact-check-progress").setAttribute("aria-valuetext", $("artifact-check-count").textContent);
    const distribution = $("checklist-distribution");
    distribution.setAttribute("aria-label", "Case review status. " + Object.entries(statuses).map(
      ([status, label]) => label + " " + counts[status]).join(", "));
    for (const segment of distribution.children) segment.style.flexGrow = counts[segment.dataset.state];
    const scoped = matchingChecks(true);
    for (const control of $("checklist-states").children) {
      const state = control.dataset.state;
      control.lastElementChild.textContent = state ? scoped.filter(check => check.status === state).length : scoped.length;
      control.setAttribute("aria-pressed", String(state === statusFilter));
    }
    $("checklist-follow-count").textContent = "(" + followUps + ")";
    const filtered = scoped.filter(check => !statusFilter || statusFilter === check.status);
    const next = nextCheck(filtered);
    $("checklist-next").disabled = !next;
    $("checklist-next").title = next ? "Continue with " + next.label + ". Flagged reviews come first, then work in progress." : "";
    $("checklist-match-count").textContent = filtered.length + " of " + checks.length + " reviews shown";
    $("checklist-clear").hidden = !($("checklist-platform").value || $("checklist-search").value ||
      statusFilter || $("checklist-follow-only").checked);
    const present = filtered.filter(check => check.sources);
    const guides = filtered.filter(check => !check.sources);
    $("case-artifact-families").replaceChildren(...(present.length ? present.map(card) : [node("p",
      checks.some(check => check.sources) ? "No case artifact families match these filters." : "No source families are registered in this case.", "note")]));
    $("artifact-checks").replaceChildren(...(guides.length ? guides.map(card) : [node("p", "No other reviews match these filters.", "note")]));
  }

  function render() {
    renderQueue();
    checklistEvidence.syncArtifacts();
  }

  function clearFilters() {
    statusFilter = "";
    $("checklist-platform").value = "";
    $("checklist-search").value = "";
    $("checklist-follow-only").checked = false;
  }

  function positionPanel() {
    const top = $("menubar").getBoundingClientRect().bottom + 5;
    $("artifact-checklist").style.setProperty("--checklist-panel-top", top + "px");
  }

  function setOpen(value, focus = true) {
    if (value && !state.openCase) return;
    const panel = $("artifact-checklist");
    panel.open = value;
    $("checklist-toggle").setAttribute("aria-expanded", String(value));
    if (value) {
      positionPanel();
      if (loadingCase !== state.openCase?.id) load(true);
      if (focus) panel.querySelector("summary").focus();
    } else if (focus) $("checklist-toggle").focus();
  }

  async function load(force = false) {
    const caseId = state.openCase?.id;
    if (!caseId || (!force && (loadedCase === caseId || loadingCase === caseId))) return;
    const revision = ++loadRevision;
    loadingCase = caseId;
    $("checklist-load-status").textContent = "Reading case reviews…";
    try {
      const result = await api("/api/cases/" + encodeURIComponent(caseId) + "/checklist");
      if (revision !== loadRevision || state.openCase?.id !== caseId) return;
      const families = result.families || [];
      const present = new Set(families.map(item => item.id));
      workspaceState.checklist = [...families, ...(result.checklist || []).filter(item => !present.has(item.id))];
      loadedCase = caseId;
      $("checklist-load-status").textContent = (result.notes || []).join(" ");
      render();
    } catch (error) {
      if (revision === loadRevision && state.openCase?.id === caseId)
        $("checklist-load-status").textContent = error.message + " · Close and reopen to retry.";
    } finally {
      if (revision === loadRevision) loadingCase = null;
    }
  }

  function reset() {
    editing = null;
    loadRevision++;
    loadedCase = loadingCase = null;
    $("checklist-load-status").textContent = "";
    setOpen(false, false);
    $("artifact-review-modal").classList.remove("show");
    clearFilters();
    render();
    load();
  }

  function edit(key) {
    const check = workspaceState.checklist.find(item => item.id === key);
    if (!check || !state.openCase) return;
    editing = {check, caseId: state.openCase.id};
    $("artifact-review-title").textContent = check.platform + " · " + check.label;
    $("artifact-review-prompt").textContent = check.prompt;
    $("artifact-review-status").value = check.status;
    $("artifact-review-note").value = check.note;
    $("artifact-review-follow-up").checked = Boolean(check.follow_up);
    $("artifact-review-result").textContent = "";
    $("artifact-review-save").disabled = false;
    $("artifact-review-next").disabled = !nextCheck(matchingChecks(), key);
    $("artifact-review-reopen").hidden = true;
    $("artifact-review-modal").classList.add("show");
    $("artifact-review-status").focus();
  }

  async function saveReview(event) {
    event.preventDefault();
    const review = editing;
    if (!review || review.caseId !== state.openCase?.id || $("artifact-review-save").disabled) return;
    const {check, caseId} = review;
    const keepReviewing = event.submitter === $("artifact-review-next");
    const plannedNext = keepReviewing && nextCheck(matchingChecks(), check.id);
    const current = () => editing === review && state.openCase?.id === caseId;
    $("artifact-review-save").disabled = true;
    $("artifact-review-next").disabled = true;
    $("artifact-review-result").textContent = "Saving…";
    let conflicted = false;
    try {
      const saved = await apiPatch("/api/cases/" + encodeURIComponent(caseId) + "/checklist/" + encodeURIComponent(check.id), {
        previous: {status: check.status, note: check.note, follow_up: Boolean(check.follow_up)},
        status: $("artifact-review-status").value, note: $("artifact-review-note").value,
        follow_up: $("artifact-review-follow-up").checked,
      });
      if (!current()) return;
      // Ignore a refresh started before this committed change.
      loadRevision++;
      loadedCase = caseId;
      loadingCase = null;
      $("checklist-load-status").textContent = "";
      workspaceState.checklist = workspaceState.checklist.map(item => item.id === saved.id ? saved : item);
      render();
      if (!current() || !$("artifact-review-modal").classList.contains("show")) return;
      const visible = matchingChecks();
      const next = keepReviewing && (visible.find(item => item.id === plannedNext?.id && actionable(item)) ||
        nextCheck(visible, check.id));
      if (next) {
        edit(next.id);
      } else {
        $("artifact-review-modal").classList.remove("show");
        const previous = $("artifact-checklist").querySelector('[data-check="' + CSS.escape(check.id) + '"]');
        (previous || $("checklist-search")).focus();
      }
      if (saved.status === "in_progress" && $("tab-actions").classList.contains("active")) loadActions();
      say(check.label + " review saved");
    } catch (error) {
      if (current()) {
        conflicted = error.status === 409;
        $("artifact-review-result").textContent = error.message;
        await load(true);
        if (conflicted && current()) {
          const saved = workspaceState.checklist.find(item => item.id === check.id);
          review.conflicted = true;
          $("artifact-review-reopen").hidden = false;
          $("artifact-review-result").textContent = error.message +
            (saved ? ` Saved review: ${statuses[saved.status] || saved.status}; ${saved.note || "(no note)"}`
              + (saved.follow_up ? " (follow-up flagged)." : ".") : "")
            + " Your unsaved text is still in this form. Reopen the saved review to reconcile it.";
        }
      }
    } finally {
      if (current() && !conflicted) {
        $("artifact-review-save").disabled = false;
        $("artifact-review-next").disabled = !nextCheck(matchingChecks(), check.id);
      }
    }
  }

  function wire() {
    for (const [status, label] of Object.entries({"": "All", ...statuses})) {
      const button = node("button", label + " ", "checklist-state-filter");
      button.type = "button";
      button.dataset.state = status;
      button.append(node("span", "0"));
      $("checklist-states").append(button);
      if (status) {
        $("artifact-review-status").add(new Option(label, status));
        const segment = node("span");
        segment.dataset.state = status;
        $("checklist-distribution").append(segment);
      }
    }
    $("checklist-states").addEventListener("click", event => {
      const control = event.target.closest("[data-state]");
      if (control) {
        statusFilter = control.dataset.state;
        renderQueue();
      }
    });
    $("checklist-platform").addEventListener("change", renderQueue);
    $("checklist-search").addEventListener("input", renderQueue);
    $("checklist-follow-only").addEventListener("change", renderQueue);
    $("checklist-clear").addEventListener("click", () => {
      clearFilters();
      renderQueue();
      $("checklist-search").focus();
    });
    $("checklist-next").addEventListener("click", () => edit(nextCheck(matchingChecks())?.id));
    $("checklist-jump-reviews").addEventListener("click", () => $("checklist-search").focus());
    $("checklist-jump-areas").addEventListener("click", () => $("checklist-area-search").focus());
    $("checklist-queue-heading").closest("section").addEventListener("click", event => {
      const button = event.target.closest("button");
      if (button?.dataset.check) edit(button.dataset.check);
      if (button?.dataset.checkAreas) checklistEvidence.relatedTo(button.dataset.checkAreas);
    });
    $("artifact-review-form").addEventListener("submit", saveReview);
    $("artifact-review-reopen").addEventListener("click", async () => {
      const review = editing;
      if (!review?.conflicted || state.openCase?.id !== review.caseId) return;
      await load(true);
      if (editing === review && state.openCase?.id === review.caseId)
        edit(review.check.id);
    });
    $("checklist-toggle").addEventListener("click", () => setOpen(!$("artifact-checklist").open));
    $("artifact-checklist").addEventListener("toggle", event => {
      $("checklist-toggle").setAttribute("aria-expanded", String(event.target.open));
      if (event.target.open) { positionPanel(); load(); }
      else if (event.target.contains(document.activeElement)) $("checklist-toggle").focus();
    });
    // The panel is a popover, not a modal: clicking another workspace
    // dismisses it before that workspace receives the click.
    document.addEventListener("pointerdown", event => {
      if (!$("artifact-checklist").open || document.querySelector(".modal.show")) return;
      if (!event.target.closest("#artifact-checklist, #checklist-toggle")) setOpen(false, false);
    }, true);
    window.addEventListener("resize", positionPanel);
    renderQueue();
  }

  return {wire, reset, render, setOpen, load};
})();
