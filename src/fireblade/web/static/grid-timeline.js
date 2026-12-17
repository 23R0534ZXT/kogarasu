/* Timeline for the source behind the shared analysis grid. */
"use strict";

const gridTimeline = (() => {
  const panel = $("grid-timeline"), toggle = $("grid-timeline-toggle");
  const bars = $("grid-timeline-bars"), axis = $("grid-timeline-axis"), status = $("grid-timeline-status");
  const events = $("grid-timeline-events"), picker = $("grid-timeline-row");
  const previous = $("grid-timeline-previous"), next = $("grid-timeline-next"), jump = $("grid-timeline-jump");
  const retry = $("grid-timeline-retry");
  let open = false, key = null, request = null, histogram = null, bucket = null;
  let page = null;

  function invalidate() {
    request?.abort();
    request = key = page = histogram = bucket = null;
    bars.replaceChildren();
    axis.replaceChildren();
    picker.replaceChildren();
    bars.hidden = axis.hidden = events.hidden = retry.hidden = true;
    panel.hidden = true;
    toggle.disabled = true;
    toggle.setAttribute("aria-expanded", "false");
  }

  function paintHistogram(hist) {
    const counts = Array(hist.bins).fill(0);
    for (const [, index, count] of hist.rows) counts[index] += count;
    const maximum = Math.max(...counts, 1);
    bars.replaceChildren(...counts.map((count, index) => {
      const bar = document.createElement(count ? "button" : "span");
      bar.className = "bar";
      if (!count) { bar.setAttribute("aria-hidden", "true"); return bar; }
      bar.type = "button";
      bar.dataset.bucket = index;
      bar.setAttribute("aria-pressed", "false");
      bar.title = `${bucketBounds(hist, index).map(value => instantLabel(value)).join(" – ")} · ${count.toLocaleString()} event(s)`;
      bar.setAttribute("aria-label", bar.title);
      const segment = document.createElement("span");
      segment.className = "seg";
      segment.style.height = `${Math.max(1, count / maximum * 46)}px`;
      bar.append(segment);
      return bar;
    }));
    axis.replaceChildren(...[hist.ns[0], hist.ns[1]].map(value => {
      const label = document.createElement("time");
      label.textContent = instantLabel(value);
      return label;
    }));
    bars.hidden = axis.hidden = false;
  }

  async function load(offset = 0) {
    request?.abort();
    const controller = new AbortController();
    request = controller;
    const grid = capturedGrid(), interval = bucket;
    const revision = caseOpenRevision;
    const current = () => open && request === controller && revision === caseOpenRevision && key === gridSourceKey();
    const params = new URLSearchParams({recorded_path: grid.recordedPath, bins: 48, offset});
    if (interval !== null) {
      const [start, end] = bucketBounds(histogram, interval);
      params.set("start", start);
      params.set("end", end);
      params.set("rows_only", "true");
    }
    events.hidden = retry.hidden = true;
    status.textContent = interval === null ? "Reading dates…" : "Reading records…";
    try {
      const result = await apiAbortable(`${grid.path}/timeline?${params}`, controller.signal);
      if (!current()) return;
      if (interval === null) {
        histogram = result.histogram || null;
        const dated = result.extent.dated, undated = result.extent.rows - dated;
        status.textContent = dated ? `${dated.toLocaleString()} dated record(s)${undated ? ` · ${undated.toLocaleString()} without a date` : ""}`
          : "No usable timestamps in this source.";
        if (histogram) paintHistogram(histogram);
        return;
      }
      page = result;
      picker.replaceChildren(...result.rows.map((row, i) => {
        const source = result.sources.find(item => item.id === row[0]);
        return new Option(`${instantLabel(row[9])} · Row ${row[1] + (source?.row_offset || 0)} · ${String(row[4] || "").slice(0, 100)}`, i);
      }));
      status.textContent = `${result.count.toLocaleString()} record(s) in this interval`;
      previous.disabled = offset <= 0;
      next.disabled = offset + result.rows.length >= result.count;
      jump.disabled = !result.rows.length;
      events.hidden = false;
    } catch (error) {
      if (current()) { status.textContent = error.message; retry.hidden = false; }
    } finally {
      if (request === controller) request = null;
    }
  }

  function sync() {
    const source = currentAnalysis();
    toggle.disabled = !source?.recorded_path || state.columnContext !== gridSourceKey();
    const visible = open && !toggle.disabled;
    toggle.setAttribute("aria-expanded", String(visible));
    panel.hidden = !visible;
    if (!visible || key === gridSourceKey()) return;
    key = gridSourceKey();
    $("grid-timeline-source").textContent = source.label;
    load();
  }

  toggle.onclick = () => {
    open = !open;
    if (!open) invalidate();
    sync();
  };
  bars.onclick = event => {
    const bar = event.target.closest("button[data-bucket]");
    if (!bar || !histogram) return;
    bars.querySelector('[aria-pressed="true"]')?.setAttribute("aria-pressed", "false");
    bar.setAttribute("aria-pressed", "true");
    bucket = Number(bar.dataset.bucket);
    load();
  };
  $("grid-timeline-clear").onclick = () => {
    bars.querySelector('[aria-pressed="true"]')?.setAttribute("aria-pressed", "false");
    bucket = null;
    load();
  };
  retry.onclick = () => load();
  previous.onclick = () => page && load(Math.max(0, page.offset - page.page_size));
  next.onclick = () => page && load(page.offset + page.page_size);
  jump.onclick = async () => {
    const row = page?.rows[Number(picker.value)];
    const source = row && page.sources.find(item => item.id === row[0]);
    const grid = capturedGrid();
    if (!source || source.recorded_path !== grid.recordedPath || source.analysis_index !== grid.index) return;
    const rowId = row[1] + source.row_offset;
    const confirm = async signal => {
      const proof = await readSourceProof(grid.caseId, grid.index, rowId, grid.recordedPath, null, signal);
      if (proof.recorded_path !== grid.recordedPath || proof.row_id !== rowId) throw new Error("The source record changed.");
    };
    const workspace = $("tab-search-results").classList.contains("active") ? "search-results" : "analyses";
    try {
      await openGridRecord(grid.index, rowId, "Analysis timeline", {
        recordedPath: grid.recordedPath, current: grid.current, confirm, preserveFilters: true,
      }, workspace);
    } catch (error) {
      if (grid.current()) status.textContent = error.message;
    }
  };
  return {invalidate, sync};
})();
