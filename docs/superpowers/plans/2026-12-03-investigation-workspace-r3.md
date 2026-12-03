# Investigation workspace 0.16.3-r3 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:test-driven-development; isolated independent problem domains may be executed concurrently per superpowers:dispatching-parallel-agents.

**Goal:** Improve interactive review, tracking, analysis and source correctness in the Host.

**Architecture:** Existing Host static client and FastAPI service, DuckDB core; solve each concern in its owning module with real regression tests. No replacement UI framework.
**Tech Stack:** Python 3.12, vanilla JavaScript/CSS, DuckDB, FastAPI, pytest/Playwright.
**Spec:** docs/superpowers/specs/2026-12-03-investigation-workspace-r3-design.md

## Global constraints
English UI and commits; original evidence bytes/source references preserved; existing case formats supported; synthetic fixtures only; v0.16.3 release tag immutable, container revision workflow.

## Review focus
- Switching analyses while a slow response is pending must not display rows under the wrong grid.
- Group path empty-column visibility should restore when leaving a branch, and remember the case toggle.
- Empty but differently named event logs and duplicate copies must be distinguishable.
- Missing process parent, reused PIDs across clocks/hosts, and indirect activity must remain honest.
- Repeated search/start-checklist actions must be idempotent and not mix cases or stale rows.

## Tasks (independent implementation lanes; test first, observe failure, implement, rerun, review)
- [x] 1. Core import correctness: `core/srum.py`, `core/collection.py`; tests validating provider decoding and distinct empty records/log identities vs actual duplicate copies.
- [x] 2. Evidence lineage: `web/process_lineage.py` and its tests; assert source-backed parent correlation across heterogeneous artifacts/snapshots, ambiguous PID/host/time, and provenance.
- [x] 3. Graph usability: `web/static/analyst-graphs.js`, `diagram-stencils.js`, graph CSS/HTML and tests. Assert sorted types, actor addition, rectangle/modifier selection, multi-move/delete, templates persisted with editable nodes.
- [x] 4. Checklist and tracking: `web/static/artifact-checklist.js`, `investigation.js`, `web/checklist_evidence.py`, `tracking.py`, relevant service/routes/UI. Assert case-present families, one linked action, tag count & go-to, editable checklist notes, chronology template/filter/group.
- [x] 5. Grid columns: `app.js` layout/header/manager, `grid_review.py`, `service.py` column stats, `shortcuts.js`, scoped HTML/CSS. Assert case hide-empty and branch scope, reorder/quick move/pin independence, fit rightmost, readable labels, stats and highlights.
- [x] 6. Selection/detail/docking: `app.js` selection/details handlers, `review.js` quick mark and note UI, workspace dock styles; assert row/cell ctrl/shift, unpin, full cell and drag tree docking.
- [x] 7. Navigation/search/encoding: `app.js` request/navigation/search/tree functions, service/route search and decoding. Assert stale request prevention, source-only filtering, reusable source-linked results grid and non-destructive decoding. Rename Hayabusa controls.
- [x] 8. Integration: read changes, run repository checks, review actual cross-feature behavior, update release/validation documentation, commit, publish container revision if verified.
