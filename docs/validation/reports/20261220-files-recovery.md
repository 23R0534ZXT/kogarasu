# Files & recovery qualification — 2026-12-20

## Delivered scope

Host has a case-owned **Files & recovery** workspace using the existing compact Qt-style controls and palettes. Deleted file extraction uses Sleuth Kit. Native PNG/JPEG/PDF signature carving scans the whole logical image, including allocated data; its results are candidates, not validated intact documents.

RAW, split RAW and EWF sources are read-only. EWF decoding uses the existing Dissect reader; deleted-entry recovery uses a bounded transient RAW spool rather than Sleuth Kit's EWF reader. Receipts retain segment SHA-256 fingerprints, engine versions, source paths/inodes or logical byte offsets, output hashes, limits and warnings. Long original filesystem paths are preserved.

Case lifecycle reservations protect processing and active downloads. Previews render bounded text/hex. Downloads verify the stored fingerprint and use pinned descriptors. Portable handoffs preserve and validate durable receipts and outputs while excluding staging and retaining historical source provenance.

## Verification

| Check | Result |
| --- | --- |
| Engine, package/schema and service tests together | **131 passed** in 81.96 s |
| Recovery browser workflows and existing browser regressions together | **28 passed** in 319.63 s |
| Existing service/routes/tasks and disk regressions | **177 passed** |
| Existing portable-package regressions | **41 passed** |
| Project Ruff lint and formatting | Passed; 807 Python files formatted |
| All client JavaScript syntax checks | Passed |
| Python wheel build | Passed; recovery modules and client bytes verified against current sources |
| Independent task and whole-change review | Completed; important findings fixed and regression-tested |
| Visual inspection | Light/dark, wide/390-pixel views; existing Qt-style layout preserved |

Tests use synthetic acquired images and public repository fixtures. The real Sleuth Kit 4.12.1 was exercised on deleted FAT entries, selected partitions and EWF decoding. Browser tests exercise actual carving, exact downloaded bytes, source preservation, case switching, cancellation and narrow navigation.

The general Linux selection (excluding Windows, Desktop UI and `tests/web/test_browser*.py`; only the 28 browser scenarios listed above were run separately) was run with four pytest-xdist workers. It finished with **4,039 passed, 304 skipped and 11 failed** in 965.89 s. All **11 passed** in a subsequent serial rerun (47.68 s), using the installed Chromium via `FIREBLADE_CHROMIUM=/usr/bin/chromium` and a short temporary directory. The broad run is recorded as a failing invocation followed by successful targeted reruns, not as a single all-green command.

The eleven rerun cases were:

- `test_audit_fix_coverage.py::test_control_identity_distinguishes_commands_and_repeated_controls`
- `test_audit_fix_coverage.py::test_closing_one_context_does_not_consume_the_other_pages_capture`
- `test_host_reconnect.py::test_same_image_reconnects_same_destination_without_a_duplicate_mount[True]`
- `core/test_external_archives.py::test_password_envelopes_use_signature_and_integrity[openpgp-False]`
- `core/test_external_archives.py::test_password_envelopes_use_signature_and_integrity[openpgp-True]`
- `core/test_external_archives.py::test_openpgp_recipient_private_key_and_passphrase[True]`
- `core/test_external_archives.py::test_openpgp_recipient_private_key_and_passphrase[False]`
- `core/test_import_audit_archives_encryption.py::test_gpg_mixed_recipient_and_password_wrong_then_correct[False]`
- `core/test_import_audit_archives_encryption.py::test_gpg_mixed_recipient_and_password_wrong_then_correct[True]`
- `web/test_product_film.py::test_product_player_uses_local_media_and_downloads_it`
- `web/test_product_film.py::test_chapter_selection_keeps_only_latest_pending_seek_and_reports_error`

Four initial failures explicitly reported a missing default Playwright browser executable. Six involved GnuPG fixture setup in the long temporary hierarchy; the reconnect scenario exceeded its 15-second deadline under the parallel load. No product changes were made to clear these cases. An independent rerun of the same eleven tests against an original `HEAD` source snapshot, with baseline imports explicitly asserted, also passed all eleven (47.87 s). The short-path/serial settings were changed together, so those causes were not isolated independently.

## Limits

Defaults retain at most 1,000 files, 64 MiB per file and 512 MiB total. Carving scans at most 16 GiB; deleted EWF recovery spools at most 8 GiB. Source fingerprinting, extraction and publication share a 600-second budget. Limits and interrupted/cancelled states are recorded explicitly. See [the operating guide](../../host/RECOVERY.md) for maximum settings and recovery limitations.

Deleted directories are not recursively recovered by `fls -r`. Fragmentation, reuse, overwriting and TRIM can prevent recovery. No OCR, filesystem-unallocated-only mapping, physical acquisition or complete-file validation is claimed. The full Docker image build was not executed in this qualification; the Dockerfile and Linux CI now install Sleuth Kit.
