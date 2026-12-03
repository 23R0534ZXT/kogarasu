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
    return item;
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
    $("artifact-checks").replaceChildren(...(filtered.length ? filtered.map(card) :
      [node("p", checks.length ? "No artifact reviews match these filters." : "No artifact reviews available.", "note")]));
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
      workspaceState.checklist = result.checklist || [];
      loadedCase = caseId;
      $("checklist-load-status").textContent = "";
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
        const previous = $("artifact-checks").querySelector('[data-check="' + CSS.escape(check.id) + '"]');
        (previous || $("checklist-search")).focus();
      }
      say(check.label + " review saved");
    } catch (error) {
      if (current()) {
        $("artifact-review-result").textContent = error.message;
        await load(true);
      }
    } finally {
      if (current()) {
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
    $("artifact-checks").addEventListener("click", event => {
      const button = event.target.closest("button");
      if (button?.dataset.check) edit(button.dataset.check);
      if (button?.dataset.checkAreas) checklistEvidence.relatedTo(button.dataset.checkAreas);
    });
    $("artifact-review-form").addEventListener("submit", saveReview);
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
