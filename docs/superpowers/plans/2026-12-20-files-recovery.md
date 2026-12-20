# Files & recovery Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** Recover deleted files and carve candidates into traceable, case-owned results available through Host.

**Architecture:** A Qt-free recovery engine invokes Sleuth Kit read-only and performs bounded streaming signature extraction. A case-owned service persists receipts and runs through existing cancellable tasks. An isolated browser module displays the workflow.

**Tech Stack:** Python 3.11+, Sleuth Kit CLI, FastAPI, existing JavaScript client, pytest and Playwright.

**Spec:** docs/superpowers/specs/files-recovery.md

## Global Constraints

- English product copy; source images never modified.
- Case-owned relative output paths; source fingerprints and extraction provenance retained.
- Explicit bounded resources, cancellation, candidate/partial status and portable persistence.
- Existing case lifecycle and background tasks govern recovery.

## Review Focus

- Changed/missing/symlinked source or output must fail safely.
- Cancellation and host restart retain an honest run state and verified completed outputs.
- Malformed metadata, unsupported filesystems and missing tools show actionable errors.
- Huge/fragmented/truncated signature candidates cannot exhaust resources or claim intact recovery.
- Case switching and portable export/import retain results without stale UI or external-file exposure.

### Task 1: Read-only engine
**Files:** Create core/recovery.py and tests/core/test_recovery.py.
**Interfaces:** capabilities() -> dict; partitions(source, *, sector_size=512) -> list[dict]; run_recovery(source, output, *, operation, offset=0, sector_size=512, formats=None, max_files=1000, max_file_bytes=67108864, max_total_bytes=536870912, progress=None) -> dict. Result includes files, warnings, status, engine, scope, limits. Files have id/name/path/method/status/size/sha256 and original_path/inode or offset.
- [x] Write and run failing tests for deleted recovery, raw signature extraction, limits and cancellation.
- [x] Implement engine and verify exact extracted bytes and provenance against synthetic fixtures.

### Task 2: Case service and API
**Files:** Create web/recovery.py, web/recovery_routes.py, tests/web/test_recovery_service.py; modify web/service.py and web/server.py.
**Interfaces:** Standard task kind recovery. Payload source, operation, offset, sector_size, formats, limits. GET /api/cases/{id}/recovery returns capabilities and runs; GET /recovery/partitions?source=; GET /recovery/{run}/files?offset=&limit=&text=; GET /recovery/{run}/files/{file}/preview and /download; GET /recovery/{run}/manifest.
- [x] Add failing API behavior tests before implementation.
- [x] Implement verified storage, task dispatch and preview/download with bounded inputs and lifecycle protection.
- [x] Run API tests including cancellation, tampering and missing engine.

### Task 3: Browser workflow
**Files:** Create web/static/recovery.js, tests/web/test_browser_recovery.py; modify static/index.html, app.js, app.css and hardcoded workspace-tab test.
**Interfaces:** recoveryWorkspace.setCase(caseId|null), enter(caseId); runTask('recovery',payload,...); APIs in Task 2.
- [x] Write a failing real-browser workflow test.
- [x] Add source/partition/mode/limits controls, run selection, paged results, escaped preview, downloads and manifest.
- [x] Verify case switching and narrow viewport.

### Task 4: Deployment and handoff
**Files:** Dockerfile, core/case_package.py, tests/core/test_recovery_package.py, README.md, docs/host/RECOVERY.md, licenses/THIRD_PARTY.md.
- [x] Test portable round-trip and exclusion of transient outputs.
- [x] Include Sleuth Kit in Docker and document actual supported formats, resource budgets and limitations.
- [x] Run project formatting, lint, client syntax and Linux tests, then independent whole-change review.
