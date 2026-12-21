# Private Feedback Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Send anonymous feedback inside Kogarasu into the maintainer's protected, durable web inbox.

**Architecture:** A bounded local Host API forwards explicit submissions to a hosted Worker/D1 collector. The collector accepts anonymous writes and requires the maintainer's ChatGPT identity for all inbox operations.

**Tech Stack:** Existing FastAPI/HTML/CSS/JavaScript, Worker ES modules, D1, Node test runner with real SQLite, existing Chromium/pytest tooling.

**Spec:** [Private feedback](../specs/2026-12-21-private-feedback-design.md).

## Global Constraints

- No sender account, external form page, attachments or automatic case data.
- Startup invitation and public feedback form are English (latest explicit user correction).
- Message is 1–10,000 characters; optional email is at most 254; JSON at most 48 KiB including multibyte text.
- No network before explicit Send; offline mode never calls the collector.
- One stable submission ID across an uncertain delivery and explicit retry.
- Owner email is hosted server configuration; stable Site identity authorizes the inbox.
- Preserve the published v0.18.1 tag and native Desktop packaging policy.

## Review Focus

- Startup completion must not close a Feedback form opened from the welcome.
- Lost responses must not create duplicates or erase unsent edits.
- Anonymous, other-account and unconfigured-admin reads must fail closed.
- Unicode limits and streamed oversized bodies must be bounded at both servers.
- Offline mode and redirects must not send data to unexpected destinations.

### Task 1: Durable hosted collector and owner inbox

**Files:** `deploy/feedback/worker/index.js`, `deploy/feedback/tests/feedback.test.mjs`, `deploy/feedback/drizzle/0000_feedback.sql`, `deploy/feedback/scripts/{build.mjs,validate.mjs}`, `deploy/feedback/package.json`, `deploy/feedback/README.md`.

**Interfaces:** Worker `fetch(request, env)` consumes D1 `env.DB` and secret `env.FEEDBACK_OWNER_EMAIL`. `GET /api/feedback/challenge` returns a short-lived challenge. `POST /api/feedback` accepts `{submission_id,challenge,kind,message,contact,version}` and returns `{id,received}`. `/api/inbox` and `/api/inbox/:id` require the configured owner identity; POST changes only `new`, `read`, `archived`.

- [x] Write and observe failing Node tests for anonymous storage, real SQLite idempotency, owner isolation, status changes, payload limits and challenge/rate bounds.
- [x] Implement the minimal Worker, migrations and text-only inbox UI; run the complete Node suite green.
- [x] Build and validate the supported single-module artifact, register a Site, configure owner access server-side, and deploy. Verify public submission and denial of anonymous reads. Commit canonical receiver source and record measured evidence.

### Task 2: Local feedback transport

**Files:** `src/fireblade/web/feedback.py`, `src/fireblade/web/server.py`, `src/fireblade/web/agency.py`, `tests/web/test_feedback.py`, `tests/integration/test_release_0181_driver.py`, `deploy/host/README.md`.

**Interfaces:** `feedback_router(version: str) -> APIRouter` adds `GET /api/feedback/status` and `POST /api/feedback`; it consumes the collector interface from Task 1. `FIREBLADE_FEEDBACK_URL` overrides the fixed published collector origin on the server only.

- [x] Write and run failing API tests for successful forwarding, explicit field minimization, bad bodies, offline no-transport, TLS URL requirements, redirect refusal, failed delivery and stable retry IDs.
- [x] Implement the router with bounded input/response handling and timeout; include it in Host and run the complete API tests green.
- [x] Verify a real local Host sends a synthetic message into the deployed collector. Commit and record the receipt.

### Task 3: In-app dialog and complete qualification

**Files:** `src/fireblade/web/static/{index.html,app.css,app.js}`, `tests/web/test_browser_release_0181_feedback.py`, `tests/web/test_browser_feedback_submission.py`, `tests/web/feature*` if catalog behavior requires it, `CHANGELOG.md`, `docs/validation/reports/private-feedback.md`.

**Interfaces:** `feedback-open` opens the form; `feedback-send` posts via the existing relative `api()` helper. Existing `showFeedbackWelcome()` dismissal behavior remains. Dialog draft/receipt state is independent of case loading.

- [ ] Write real Chromium regressions and observe the old GitHub-link behavior fail the new form contract.
- [ ] Implement the classic Qt form, explicit sending/confirmation/failure states and retained drafts; update the welcome copy and the two old navigation contracts to the agreed behavior.
- [ ] Verify startup race, both palettes, compact layout, keyboard, network failures, duplicate clicks, explicit retry, private-field minimization, Driver prefix and offline refusal. Run relevant neighboring suites and the established complete Host workflow.
- [ ] Obtain one fresh whole-branch review, address demonstrated important findings with RED→GREEN tests, and record accepted scope and live deployment limits. Leave the feature branch reviewable; no replacement of the published 0.18.1.
