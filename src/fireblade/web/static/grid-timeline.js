/* Timeline for the source behind the shared analysis grid. */
"use strict";

const gridTimeline = (() => {
  const panel = $("grid-timeline"), toggle = $("grid-timeline-toggle");
  const bars = $("grid-timeline-bars"), axis = $("grid-timeline-axis"), status = $("grid-timeline-status");
  const events = $("grid-timeline-events"), picker = $("grid-timeline-row");
  const previous = $("grid-timeline-previous"), next = $("grid-timeline-next"), jump = $("grid-timeline-jump");
  const retry = $("grid-timeline-retry");
  const settings = $("grid-clock-settings"), clockForm = $("grid-clock-form");
  const clockSource = $("grid-clock-source"), clockColumn = $("grid-clock-column");
  const clockZone = $("grid-clock-zone"), clockOrder = $("grid-clock-order");
  let open = false, key = null, request = null, histogram = null, bucket = null;
  let page = null, sources = [];

  function invalidate() {
    request?.abort();
    request = key = page = histogram = bucket = null;
    bars.replaceChildren();
    axis.replaceChildren();
    picker.replaceChildren();
    sources = [];
    settings.open = false;
    settings.hidden = true;
    bars.hidden = axis.hidden = events.hidden = retry.hidden = true;
    panel.hidden = true;
    toggle.disabled = true;
    toggle.setAttribute("aria-expanded", "false");
  }

  function showClock() {
    const source = sources.find(item => String(item.id) === clockSource.value);
    if (!source) return;
    const columns = [new Option("Automatic detection", "auto"), new Option("No date", "none")];
    if (source.split) columns.push(new Option("Date + time (separate columns)", "split"));
    for (const [index, header] of source.headers.entries()) columns.push(new Option(source.labels[index] || header, header));
    clockColumn.replaceChildren(...columns);
    clockColumn.value = source.chosen || "auto";
    clockZone.value = source.timezone || "UTC";
    clockOrder.value = source.date_order || "auto";
    const fields = source.clock_fields || [];
    const example = source.example;
    const details = [fields.length ? `Date fields: ${fields.join(", ")}` : "No date field detected. Choose a column to review it."];
    if (example) details.push(`${example.field}: ${example.raw} → ${instantLabel(example.ns, "UTC")} · ${clockReadingLabel(example.status, example.zone, example.offset_seconds)}`);
    if (source.invalid_examples?.length) {
      details.push(...source.invalid_examples.map(item => `Row ${(source.row_offset || 0) + item.row_id}: ${item.value} · ${clockReadingLabel(item.status)}`));
    }
    $("grid-clock-diagnostic").textContent = details.join("\n");
  }

  function renderClocks(items) {
    const previousPath = sources.find(item => String(item.id) === clockSource.value)?.clock_path;
    sources = items;
    settings.hidden = !sources.length;
    $("grid-clock-source-field").hidden = sources.length < 2;
    clockSource.replaceChildren(...sources.map(item => new Option(item.name, item.id)));
    const previousSource = sources.find(item => item.clock_path === previousPath);
    if (previousSource) clockSource.value = previousSource.id;
    showClock();
  }

  function summarize(result) {
    const dated = result.extent.dated, undated = result.extent.rows - dated;
    const counts = name => result.sources.reduce((total, item) => total + (item.clock_counts?.[name] || 0), 0);
    const assumed = result.sources.reduce((total, item) => total + (item.naive || 0), 0);
    const zones = [...new Set(result.sources.filter(item => item.naive).map(item => item.timezone || "UTC"))];
    const repeated = counts("repeated"), gaps = counts("gap"), dates = counts("date_only"), conflicts = counts("conflict");
    return [dated ? `${dated.toLocaleString()} dated record(s)` : "No usable timestamps in this source.",
      undated && `${undated.toLocaleString()} unplaced`, assumed && `${assumed.toLocaleString()} with an assumed zone${zones.length === 1 ? ` (${zones[0]})` : ""}`,
      repeated && `${repeated.toLocaleString()} repeated local time(s)`, gaps && `${gaps.toLocaleString()} in a skipped local hour`,
      dates && `${dates.toLocaleString()} date-only`, conflicts && `${conflicts.toLocaleString()} UTC offset conflict(s)`].filter(Boolean).join(" · ");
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
        status.textContent = summarize(result);
        renderClocks(result.sources);
        if (histogram) paintHistogram(histogram);
        return;
      }
      page = result;
      picker.replaceChildren(...result.rows.map((row, i) => {
        const source = result.sources.find(item => item.id === row[0]);
        return new Option(`${instantLabel(row[9])} · Row ${row[1] + (source?.row_offset || 0)} · ${clockReadingLabel(row[10], row[11], row[12])} · ${String(row[4] || "").slice(0, 100)}`, i);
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
  clockSource.onchange = showClock;
  clockForm.onsubmit = async event => {
    event.preventDefault();
    const source = sources.find(item => String(item.id) === clockSource.value);
    if (!source) return;
    const grid = capturedGrid(), button = clockForm.querySelector('button[type="submit"]');
    button.disabled = true;
    try {
      await apiPut(`/api/cases/${grid.caseId}/timeline/clock`, {
        recorded_path: source.clock_path, column: clockColumn.value,
        timezone: clockZone.value.trim() || "UTC", date_order: clockOrder.value,
      });
      if (grid.current() && open) {
        bucket = histogram = page = null;
        bars.hidden = axis.hidden = events.hidden = true;
        await load();
      }
    } catch (error) {
      if (grid.current()) $("grid-clock-diagnostic").textContent = error.message;
    } finally { button.disabled = false; }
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
