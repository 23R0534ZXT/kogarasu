/* Present the server's durable per-run outcomes, independently from live progress. */
const memoryJournal = (() => {
  const dialog = $("memory-journal-modal");
  const rows = $("memory-journal-rows"), status = $("memory-journal-status");
  const previous = $("memory-journal-previous"), next = $("memory-journal-next");
  const pageSize = 50;
  const labels = {
    queued: "Queued", running: "Running", publishing: "Publishing", complete: "Complete",
    completed: "Complete", empty: "No rows", timeout: "Timed out", unsupported: "Unavailable",
    partial: "Partial results", needs_symbols: "Waiting for symbols", paused: "Paused", pausing: "Pausing",
    error: "Failed", failed: "Failed", interrupted: "Interrupted", cancelled: "Cancelled", cancelled_by_user: "Cancelled",
  };
  const label = value => labels[value] || String(value || "").replaceAll("_", " ");
  let scope, request;

  async function load(offset) {
    const currentScope = scope;
    if (!currentScope) return;
    request?.abort();
    const mine = request = new AbortController();
    const current = () => scope === currentScope && !mine.signal.aborted && dialog.classList.contains("show");
    previous.disabled = next.disabled = true;
    status.textContent = "Reading the run journal…";
    try {
      const { events } = await apiAbortable(
        `${currentScope.endpoint}/events?${new URLSearchParams({ after: offset, limit: pageSize + 1 })}`, mine.signal,
      );
      if (!current()) return;
      currentScope.offset = offset;
      rows.replaceChildren();
      for (const event of events.slice(0, pageSize)) {
        const row = rows.insertRow();
        for (const value of [event.sequence, event.time, event.plugin_id, label(event.status), event.message || event.error]) {
          const cell = row.insertCell();
          cell.textContent = value ?? "";
          if (value) cell.title = value;
        }
      }
      status.textContent = rows.rows.length ? `${offset + 1}–${offset + rows.rows.length} events` : "No plugin outcomes recorded yet.";
      previous.disabled = !offset;
      next.disabled = events.length <= pageSize;
    } catch (error) {
      if (current()) {
        status.textContent = error.message;
        previous.disabled = !currentScope.offset;
      }
    }
  }

  function open(endpoint, source, run) {
    scope = { endpoint, offset: 0 };
    rows.replaceChildren();
    $("memory-journal-summary").textContent = [source?.name, run.operation, run.attempt && `Attempt ${run.attempt}`, label(run.status)]
      .filter(Boolean).join(" · ");
    dialog.classList.add("show");
    load(0);
  }

  function close() {
    request?.abort();
    scope = undefined;
    dialog.classList.remove("show");
  }

  previous.addEventListener("click", () => { if (scope) load(Math.max(0, scope.offset - pageSize)); });
  next.addEventListener("click", () => { if (scope) load(scope.offset + pageSize); });
  $("memory-journal-refresh").addEventListener("click", () => { if (scope) load(scope.offset); });
  return { open, close, label };
})();
