# Investigation spreadsheet Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a persistent, editable spreadsheet view to the investigation log.
**Architecture:** Optional case workspace metadata stores column configuration and
custom values. Atomic transactions use per-cell expected values and a column revision,
apply existing observation validation/provenance rules, and return inverse edits for
undo. A focused browser module owns selection, editing and column controls.
**Tech Stack:** Python/FastAPI, case workspace JSON, native JavaScript/CSS, pytest/Playwright.
**Spec:** [Workspace spec](2026-12-15-investigation-workspace-spec.md)

## Global Constraints

- Package version remains `0.16.7`; current log and all its actions remain available.
- Source references are read-only; unedited fields keep their evidence links.
- New sheet metadata is optional and fits the existing 8 MiB workspace limit.
- Bound bulk edits to 10,000 cells and custom columns to 32.

## Review Focus

- Invalid values inside a multi-cell paste: reject the complete transaction.
- Another window changed a cell or the columns: refuse stale writes and stale undo.
- Filtered/sorted rows or reordered columns: edits follow stable IDs and field keys.
- Multiline clipboard text, HTML and formula-like text: preserve literal text safely.
- Switching cases during a save: never apply old responses or history to the new case.

### Task 1: Atomic sheet storage and export

**Files:** Create `src/fireblade/web/tracking_sheet.py`; modify
`src/fireblade/web/investigation.py`, `src/fireblade/web/tracking.py`.
Test `tests/web/test_tracking_sheet.py`.

**Interfaces:** `tracking_sheet.layout(data) -> dict` returns columns/revision;
`tracking_sheet.apply(folder, payload, timezone) -> dict` accepts optional column
layout and `{id, field, value, expected}` cell changes, returning updated events,
layout and an inverse transaction. Routes: GET/PATCH `/tracking/sheet`.

- [ ] Write and run failing API tests for persistence, atomic rejection, conflicts,
  provenance, custom columns, inverse transactions and XLSX values.
- [ ] Implement bounded schema validation and workspace mutations using existing
  `tracking.event_fields` and `row_tags.edit_event`.
- [ ] Include custom fields in tracking XLSX exports; verify case restart persistence.
- [ ] Run focused tracking/export regressions and commit.

### Task 2: Spreadsheet interface

**Files:** Create `src/fireblade/web/static/tracking-sheet.js`; modify
`src/fireblade/web/static/investigation.js`, `src/fireblade/web/static/index.html`,
`src/fireblade/web/static/app.css`. Test `tests/web/test_browser_tracking_sheet.py`.

**Interfaces:** `resetTrackingSheet()` clears per-case UI/history;
`renderTrackingSheet()` reads displayed observations and current filters;
sheet transactions call GET/PATCH `/tracking/sheet` and update shared observations.

- [ ] Add failing browser journeys for editing and keyboard navigation, rectangular
  paste, undo/redo, custom column persistence and case-switch isolation.
- [ ] Add view toggle, sheet toolbar, accessible grid, selection and formula-style
  value bar; wire direct editing and literal clipboard operations.
- [ ] Add column controls, sorting/filtering, CSV export and links to source/details.
- [ ] Implement save state, inverse history and conflict messages; preserve old log.
- [ ] Run new browser tests and existing investigation journeys; inspect screenshots.
- [ ] Document keyboard gestures, persistence and source protection; commit.

### Task 3: Integrated qualification

- [ ] Run formatting/lint, all client syntax checks and the relevant API/browser suites.
- [ ] Review the final diff against the spec and five review conditions above.
- [ ] Open a reviewable PR, qualify the full Host workflow and publish the intended
  0.16.7 maintenance revision after all required gates pass.
