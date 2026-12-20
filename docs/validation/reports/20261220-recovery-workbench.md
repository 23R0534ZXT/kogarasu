# Graphical recovery and expanded carving qualification — 2026-12-20

## Delivered scope

The Host **Files & recovery** workspace uses the existing Qt-style palettes,
square controls, group boxes and split panes. Source selection, two recovery
methods and format families are visible in a three-step setup. Partition discovery
can happen on Start; multiple partitions require an explicit choice. Advanced
geometry and limits remain available. On wide screens the launch control stays
outside the scrolling settings area.

Results have family filters and counts, keyboard row navigation and an inspector
with Preview, Text, Hex and Details tabs. Source paths, inodes or logical offsets,
SHA-256, partial status and warnings remain available. PNG/JPEG/GIF/BMP previews
verify stored bytes and emit a bounded, metadata-free static PNG. Other content is
shown through inert icons, text/hex and verified attachment downloads.

Native carving now recognizes 17 structures across five families:

- PNG, JPEG, GIF and BMP.
- PDF and RTF.
- ZIP, RAR 4/5, 7-Zip and GZIP.
- PE executable images (including EXE/DLL/SYS) and ELF32/64.
- SQLite, EVTX, REGF registry hives, uncompressed Prefetch and LNK.

The registry supplies engine validation, capability metadata and client selection.
Deleted filesystem extraction remains independent of file type. Neither method
executes recovered content or modifies the source image.

## Verification

| Check | Result |
| --- | --- |
| Recovery engine, 17-format framing, package/schema, service/API and Qt-free import tests together | **285 passed**, 244.40 s |
| Existing recovery browser scenarios on final layout | **8 passed**, 231.74 s |
| New graphical browser scenarios | All **5** covered successfully on final application source; four passed together, then the corrected empty-source expectation passed separately |
| Existing general browser scenarios | **23 passed**, 188.59 s |
| Actual mixed-format image through jobs, counts and verified downloads | **17 outputs**, exact expected bytes, SHA-256 and source offsets; source unchanged |
| Actual mixed-format browser workflow | **17 rows** and counts of 4 images, 2 documents, 4 archives, 2 executables and 5 artifacts; source unchanged |
| CI Ruff lint and formatting (`src scripts tests`) | Passed; **811** Python files formatted |
| Client JavaScript syntax | **33 files passed** |
| Wheel build and exact-content inspection | Passed; **12** engine/API/client files match source bytes |
| Independent format, thumbnail/API and graphical reviews | Completed; important findings fixed and regression-tested |
| Visual inspection | Wide and 390-pixel views in both palettes, including a mixed-format run with PE selected |

The graphical tests cover source/manual-path selection, method controls, advanced
options, automatic and explicit partition choices, all family filters, inspector
tabs, stale responses, case switching, sanitized previews and exact downloads.
Review regressions cover empty history, fallback run pagination, keyboard focus
after filter repaint and kind-value allowlisting. The final empty-source change
intentionally hides the unavailable image picker: an old visible-picker assertion
failed, was updated to require it hidden, and passed on rerun. Earlier combined
recovery browser checks also passed all 13 scenarios before the final layout
refinement.

Engine checks use small-chunk and normal streaming, split RAW and mocked EWF
streams, bounded malformed/truncated headers, count/size/time limits and public
RAR fixtures. A real `/bin/ls` ELF image was framed byte-exactly without execution.
Independent review identified a misleading embedded ZIP footer and GZIP error
resynchronization; both were fixed with regression tests.

The general Linux selection (excluding Windows, Desktop UI and
`tests/web/test_browser*.py`, which were checked separately as listed above) ran
with four pytest-xdist workers, installed Chromium and a short temporary root.
It finished with **4,265 passed, 239 skipped and 3 failed** in 2,014.07 s.
The three failures all passed in a subsequent serial invocation (**3 passed** in
26.38 s), without any product changes:

- `test_host_reconnect.py::test_same_image_reconnects_same_destination_without_a_duplicate_mount[True]`
  exceeded its 15-second subprocess deadline in the broad run.
- `web/test_import_resilience_service.py::test_uncommitted_session_is_not_published_when_final_collection_receipt_fails[False]`
  did not raise its expected `ServiceError` in the broad run.
- `web/test_alert_evidence.py::test_compare_alert_evidence_from_findings_and_open_exact_analysis_row`
  exceeded its five-second click deadline in the broad run.

This is a failing broad invocation followed by successful targeted reruns, not a
single all-green suite. The import-receipt scenario also passed independently
against the original HEAD snapshot (**1 passed**, 1.79 s), with baseline module
paths asserted. The retained broad-run artifacts explain its timing assumption:
parsing took 1.147 seconds, crossing the existing one-second checkpoint interval,
so a running receipt already contained the completed document. The injected final
receipt error occurred, but the existing import finalizer retained that committed
document and returned an interrupted result. A fast run has no intermediate
document checkpoint and raises as the test expects. The collection implementation
and this test are unchanged from HEAD; the scenario remains sensitive to timing.

## Limits and interpretation

This catalog is a set of bounded structural framers, not a promise to recover every
file type or validate complete content. Fragmentation, reuse, overwritten data and
TRIM can prevent recovery. Deleted entries can recover unlisted types when their
metadata and bytes survive.

ZIP descriptor/ZIP64/split cases, encrypted RAR headers and ELF extended numbering
are explicitly partial. PE/ELF overlays and later PDF revisions may be absent.
Office Open XML is recovered as ZIP. Compressed MAM Prefetch, SQLite WAL/journals,
registry transaction logs and OLE compound files are outside this catalog.
Encrypted payloads are copied only as opaque bytes when clear container sizes
permit framing; recovery performs no decryption.

The existing bounds remain: 16 GiB scan, shared 600-second processing budget,
8 GiB EWF spool for deleted-entry recovery, and configurable retained-output
limits. GZIP framing discards decompression output and stops after 128 MiB of
expansion. Image previews accept at most 16 MiB and 16 million pixels and emit at
most 640×480. Original retained outputs and provenance are unchanged.

Windows/Desktop UI and the full Docker image build were not executed here.
The wheel was built locally; no deployment or publication was performed. See the
[operating guide](../../host/RECOVERY.md) for precise support and bounds and the
[initial recovery qualification](20261220-files-recovery.md) for the earlier
three-format implementation and its original broader-suite results.
