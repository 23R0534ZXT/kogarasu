# Kogarasu Host 0.15.2 qualification

The local release candidate at application commit `d5741ff` passed 218 targeted
tests on Debian 13 with Python 3.12.14 and Chromium 156.0.8078.79. Ruff lint,
formatting, JavaScript syntax and the version check passed. The Host health response
reported `0.15.2`.

| Area | Result |
| --- | --- |
| Imports | Stopping an Excel import before publication left no analysis. Restarting after a forced process stop produced the same records as a continuous import in both per-file and combined layouts. Chromium resumed a pending import from the Imports tab. |
| Evidence review | Chromium jumped to a sorted position, found an exact event identifier in continuous view and followed a copied source link after the collection changed to a combined layout. A grouped lookup honored filters and refused ambiguous identifiers. |
| Chronology and search | Chromium verified winter and summer conversions for a selected source time zone, preservation of explicit offsets, reopening the source settings, and search pagination. CSV export retained nanosecond precision. |
| Investigation follow-up | Chromium reopened an investigation summary, linked supporting and contradictory observations to a hypothesis and retained its remaining checks. The API refused a stale edit. |
| Reports | The downloaded HTML matched the client preview. The PDF used the masked title and omitted the selected source literals from its text. |
| Compatibility | Targeted coverage included older case workspaces, portable case packages, existing report and analysis routes, and the release helpers. |

The local run used synthetic fixtures. The pull request checks cover the full Linux
suite, Docker image smoke tests and the public reference pack. [Release candidate and checks](https://github.com/23R0534ZXT/kogarasu/pull/29/checks)

## Reproduce the local run

Run the following in the development environment with the web, browser and PDF
extras installed and with Chromium available.

```bash
QT_QPA_PLATFORM=offscreen FIREBLADE_UPDATE_CHECK=off python -m pytest -q \
  tests/web/test_web_routes.py tests/web/test_documents_english.py \
  tests/web/test_web_client.py tests/web/test_browser_review.py \
  tests/web/test_browser_investigation.py tests/web/test_browser_evidence_workflow.py \
  tests/web/test_import_recovery.py tests/web/test_browser_graph.py \
  tests/core/test_case_workspace.py tests/core/test_case_package.py tests/test_release.py
```
