# Tree file deletion Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** Delete an imported copy directly from its tree context menu with confirmation.
**Architecture:** Reuse the collected-file removal route and its recorded hash. Resolve
tree leaves to collection/path pairs and extend ownership checks to registered,
attached import storage. Parsed grids and audit receipts retain their existing meaning.
**Tech Stack:** Python, FastAPI, existing JavaScript tree menus, Playwright, pytest.
**Spec:** [Workspace spec](2026-12-15-investigation-workspace-spec.md)

## Global Constraints

- Package version remains `0.16.7`.
- Original files outside case-owned storage cannot be deleted.
- Existing source hashes and other imported files must remain unchanged.

## Review Focus

- A right-clicked file differs from the currently open analysis: delete the clicked copy.
- A registered external drive is detached: refuse instead of using a substitute root.
- A source changed after collection: refuse without changing its report.
- A source leaf belongs to a merged grid: retain siblings and parsed results.
- Confirmation cancellation or case navigation: perform no deletion in another case.

### Task 1: Case-owned deletion and tree action

**Files:** Modify `src/fireblade/web/service.py`, `src/fireblade/web/static/app.js`,
`src/fireblade/web/static/review.js`, `src/fireblade/web/static/index.html`.
Test `tests/web/test_tree_file_delete.py`, `tests/web/test_browser_tree_file_delete.py`.

**Interfaces:** Reuse `Library.remove_collection_file(identifier, collection, path)`;
add `treeDeleteCandidate(node)` returning one `{collection, path, label}` or `null`.

- [x] Add failing API tests for case-owned external copies, protected originals,
  changed sources and sibling retention.
- [x] Add failing browser tests for context-menu deletion, cancellation, a nonactive
  tree target and a source leaf in a combined grid.
- [x] Extend the existing ownership check using attached registered case roots;
  wire the tree action to the existing confirmation and removal endpoint.
- [x] Refresh inventory/status after success and explain retained parsed results.
- [x] Run focused API and browser tests, lint, formatting and JavaScript syntax.
- [x] Commit and document the new context-menu command.
