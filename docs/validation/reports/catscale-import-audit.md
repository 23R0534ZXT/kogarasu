# CatScale import audit — 0.18.2 candidate

This audit addresses incorrect clocks, native record parsing, deep archive traversal
and slow imports. It does not certify that every possible collection is bug-free,
and the requested **10× speedup has not been reached**. The candidate remains unpublished.

## Independent format references

- Official collector and Logstash definitions: [WithSecureLabs/LinuxCatScale,
  0014f234a472f536d28664902daed90527ff5858](https://github.com/WithSecureLabs/LinuxCatScale/tree/0014f234a472f536d28664902daed90527ff5858).
  The review catalogued 123 output templates. No collector or archived script was executed.
- Public collection: [d0ublew/ctf, 7bf8a3eebf915c84f95b02ae65ef2cf54a6c01d0,
  Siber Siaga IR](https://github.com/d0ublew/ctf/tree/7bf8a3eebf915c84f95b02ae65ef2cf54a6c01d0/siber-siaga-23/qual/ir/catscale_out).
  All 65 files, totalling 23,404,776 bytes, were acquired and checked against their
  Git blob identifiers and independent SHA-256 fingerprints. The data is not bundled.
  The sorted `[relative_path, byte_size, sha256]` JSON manifest digest is
  `08539a4e52cb66a9c113101c4c8780727228940919bb04a02e31c67bdd18303d`.

The official filename clock is a collection identifier, with no timezone in its
name. It is not the event time. The body of `host-date-timezone.txt` contains a
UTC collection observation, not a hostname. Missing years/timezones in other logs
are not invented from those names.

## Corrected behavior

| Problem | Result and regression coverage |
| --- | --- |
| French stat fields were inferred from sample order, favoring access time; date-only fields could be missed | Prefer modification, access, metadata change, then birth time; preserve explicit choices, UTC offsets and nanoseconds, missing-clock fallbacks, reopen and export |
| Parseable `Collecte` metadata could be selected as an event clock | Exclude it from automatic discovery only for recognizable CatScale receipts; ordinary native CSV clocks and explicit selections remain available |
| Bash/Zsh epoch strings were not usable as calendar clocks | Retain the original epoch and add `Horodatage UTC`; normalize a shared history timestamp once per block |
| Complete Apache/ctime dates put the year after the time and were left unplaced | Parse the calendar ordering without rewriting the source; retain nanoseconds, explicit offsets and the analyst's chosen source timezone |
| Eight-field `utmpdump` records were mistaken for kernel uptime seconds | Read the actual ISO timestamp and named accounting fields; retain padded originals, reject malformed candidates and match report hints without hostname collisions |
| Unix socket peer columns were shifted | Preserve local/peer addresses and label their numeric identifiers as local/remote inodes, separately from IP ports |
| Native `u_seq`, `icmp6` and `v_str` records stayed raw | Honor the declared Netid layout and retain the complete source line |
| Hostnames or custom undated `OUTFILE` values containing reader tokens selected another reader | Match the actual collector report suffix; arbitrary prefixes do not change its format |
| Parent or output-prefix names could change environment records into commands, or Bash commands into dated Zsh history | Select these subtypes from the actual leaf report name; retain the complete original Bash command and avoid an invented UTC date |
| Hash paths lost trailing whitespace | Parse the original line without stripping significant path characters |
| The eight-stage archive cap stopped deep inputs | Allow 32 decoding stages, enough for ten compressed TARs with unknown suffixes inside an outer ZIP; preserve bounded limits and explicit unread outcomes |
| Every family wrote a wide CSV and rewrote it to remove empty columns | Write stable schemas directly; stream schema-growth segments once into the canonical column union |
| Shared systemd DATA objects were repeatedly read and decoded | Cache at most 4,096 objects per invocation, with 4 MiB accounted retained data plus bounded dictionary overhead; fields over 64 KiB are not cached; logical entry expansion accounting is unchanged |
| Already-extracted native journals were copied to temporary storage before decoding | Reuse only the original regular seekable top-level source; charge its complete size and retain record/object budgets, cancellation and before/after source checksums |

The archive tests check each side branch, deepest log, independent CSV, binary
fingerprint and link disposition, including ten TAR.GZ wrappers all named `.blob`.
Real RAR5 fixtures are read with their published test password and every plaintext
line is reconstructed and fingerprinted. Reading plaintext as raw data is a valid,
explicit outcome; it is not mislabelled as binary inventory.

The official 123 output templates were also checked with thirteen dated and
undated prefixes (1,599 dispatch combinations). Their expected reader modes remain
unchanged. The exact suffix registry retains the collector's six PS filename
variants, four netstat variants, `lsof-list-open-files`, and the tested `lsof-anP`
alias. Real payload regressions cover the prefix collisions and subtype errors.

## Full public-corpus comparison

The baseline is `b1f151f17902670ac9fe878a77f086e9de6866c6`; the initial corrected
runtime and measurements are `c3a7c6b399947afa99288a5e0bcecaaf244f99fa`.
The oracle opens every original analysis and compares every cell by source path,
physical line/span or native record offset. It does not compare just a first page.
The comparison was repeated on core commit
`232f7385e54ec28480a9a3364dab2c81f7f60997` after the suffix/subtype corrections,
then again on `3d519765d58b697900db6a02000cfacd99e91f8d` after the additional
clock and direct-journal corrections. The final pass checks all 63 raw documents
and 5,158,311 named cells. It derives expected corrected cells independently
from the original socket reports and eight-field `utmpdump` text, rather than
ignoring an allowed set of changed fields. Its expected and actual cell digests
match:
`0f48496288232b1bf98c4e376832b943fff5cddfa25a7c06c4cc926caf8a72ca`.

| Check | Result |
| --- | --- |
| Imported records before / after | 212,631 / 212,631 |
| Lost, duplicated or unexpectedly added records | 0 |
| Rows with audited field corrections | 146 socket rows and five `utmpdump` rows |
| Other unexpected cell differences | 0 |
| Raw text / source / physical references | Preserved for every record |
| Top-level text/CSV physical-line accounting | 140,481 lines across 58 files, no gaps or duplicate coverage, including multiline record spans |

The remaining raw records are retained and reported, rather than claimed as
fully structured. Journal hash/seal verification is outside the reader's existing scope.

## Complete public-clock audit

The final independent oracle checked every one of the 83,945 official stat records,
17,514 live native journal entries, 51 Apache date headers and five `utmpdump`
records against the original source bytes. It computed integer UTC nanoseconds
independently, compared selected fields and timezone provenance, and found no
mismatches in those 101,515 dated references. This includes 12,738 stat clocks with
nonzero submicrosecond digits. `Collecte` was never selected across all 151,156 rows
of the two corresponding artifact analyses.

Extending this audit to every other invalid clock identified 51 complete Apache
dates and five `utmpdump` records needing corrections. All 25,129 affected raw
records were independently traced to original standalone or archive bytes. The
other 23,699 yearless Syslog clocks and 1,374 genuine kernel uptime clocks lack
an absolute calendar anchor and remain unplaced. The new reader/calendar cases
cover all 56 corrected clocks, malformed input, explicit and selected zones,
nanosecond precision and misleading filename prefixes. The final UTC timeline has
111,779 dated rows, 25,073 partial/relative clocks left unplaced and 14,304 rows
without an event clock. A separate Europe/Paris timeline verifies all 51 Apache
dates under the selected source zone while native and `utmpdump` explicit clocks
remain fixed.

A separate extension derives every remaining dated clock from the original
payloads: 7,372 dpkg records, 1,922 ISO Syslog records, 854 application records,
31 zoned MySQL records, 48 HTTP records, 28 VMware records, eight qualified
glibc-LE wtmp records and one qualified glibc-LE lastlog record. All 10,264 rows
match both existing UTC and Europe/Paris indices (20,528 exact tuple checks).
Combined independent coverage is therefore **all 111,779 dated timeline rows**:
101,580 explicit clocks and 10,199 analyst-source-zone clocks, with zero errors.
The original wtmp and utmpdump snapshots contain two differing event values;
each remains faithful to its own bytes rather than being forced to agree.
The seven non-Apache wget diagnostic lines in `apache2/error.log` remain raw and
unchanged.

## Performance evidence and open target

These are unprofiled diagnostic wall times on the shared Linux environment with
one parsing thread. They are individual observations, subject to host load and
cache state, not statistical guarantees.

| Input | Baseline | Corrected | Observed ratio |
| --- | ---: | ---: | ---: |
| Public collection, all 65 files / 212,631 rows | 29.78 s | 22.54 s | 1.32× |
| Synthetic CatScale timeline, 100,000 rows | 10.87 s | 8.16 s after CSV change | 1.33× |

A later controlled local campaign uses exact source snapshots of the baseline
and corrected `3d519765` runtime, one parsing thread and 1,024 MiB. Each workload
has a warmup per version followed by three alternating measurements per version.
The table below gives medians; it does not extrapolate to the user's acquisition.

| Repeated workload | Baseline median | Corrected median | Ratio |
| --- | ---: | ---: | ---: |
| Complete Collection import, the same 65 files / 212,631 rows | 36.786 s | 31.770 s | 1.158× |
| Parser only, real 16 MiB native journal / 17,489 rows | 5.080 s | 3.514 s | 1.445× |

All 16 warmup/measured captures were read back and checked. Source/evidence
fingerprints agree, each version's full semantic fingerprint is stable, and the
journal's semantics agree between versions. Peak transient output was below
333 MiB. Each new timing output was removed only after verified capture; original
corpus and reference outputs remain. A preceding harness-only exit race was
corrected and its incomplete campaign is excluded from these medians. **The 10×
target remains unmet.**

A separate ZIP with 500 tiny CatScale files and one independent CSV took 26.13 s
through the baseline core and 31.72 s through the Host service. Profiling located
the dominant cost in individual DuckDB creation/initialization. Retaining individual
analyses is part of current session, source-pivot, annotation and resume behavior.
Experiments with database attachment/copying did not establish a safe 10× result
and were not adopted. No integrity check or record is skipped for timing gains.

The journal cache tests use actual shared DATA objects across distinct entries,
standard/compact layouts, supported compressions, corrupt first references and
capacity/entry-budget boundaries. All imported journal cells also match in the
full public-corpus oracle.

The direct-journal regression uses a real 2 MiB native source with unused arena
space. Its decoder reads fewer than 16 KiB and writes no spool bytes. The complete
source length is still charged before decoding, and Collection still hashes the
source before and after parsing. Archived, compressed, nonseekable and export
inputs retain the existing spool and compression-verification order. This is a
bounded I/O-work improvement, not a measured 10× end-to-end result.

## The reported 1 GB / 70 GB acquisition

The user reports approximately 1 GB compressed and 70 GB decompressed. Validation
uses pinned public and synthetic collections. The reported expanded size alone
does not establish the acquisition's physical data size or its import duration.

A new whole-Collection test imports an outer ZIP containing a real GNU-sparse
TAR.GZ plus an independent CSV. Its `lastlog` is 75,044,000,292 logical bytes with
two far-UID accounting records, but occupies only 8,192 physical bytes. Both
records retain exact dates, offsets, raw bytes and provenance; all sources finish
without an inventory fallback. The test observes 4,964 sparse-member bytes read,
10,752 gzip bytes read and 299,008 output bytes allocated. It first probes sparse
filesystem support with at most 1 MiB, and fails immediately if a reader attempts
to traverse a large zero hole. This verifies sparse handling, not 1 GB throughput.

Expanded end-to-end fixtures cover the exact `CatScale_Output` and `CatScale Output`
root aliases, opaque container names, ten opaque TAR.GZ wrappers and independent
branches. A first whole-ZIP delegation attempt failed a native-CSV counterexample
and was replaced with generic extraction that retains the collector family in a
fixed staging context. Per-child dispatch preserves structured CSV and SQLite rows;
a genuine workbook keeps the existing binary-inventory treatment, rather than
being misread as CatScale text. Member labels and evidence provenance stay relative
to the extraction root. Named archives already owned by the CatScale decoder retain
their existing family-reader semantics: an ordinary CSV there may remain raw text,
rather than becoming an independent native table. This is not a claim that every
native file type receives a separate parser at every depth.

The final routing/sparse matrix passes 29 cases, including a public encrypted RAR
and a rotated GNU-sparse `lastlog.1`. The rotated member now follows the same
lastlog-name rule as the existing binary reader and retains the two independently
specified UID/date/offset records. `lastlogger.1` remains refused without reading
its large logical body. The glibc record layout and sparse extent checks are unchanged.

The generic archive inventory and each CatScale invocation still have a 64 GiB
work budget (68,719,476,736 bytes). TAR traversal and leaf reads both consume work,
and nesting adds wrapper work. Ordinary archived CatScale members larger than
256 MiB are explicitly skipped. Native CatScale sparse `lastlog` uses stored
record extents instead of its logical size; generic sparse archive members follow
different, explicitly reported refusal rules. A true 70 GB of ordinary expanded
bytes cannot be certified as a complete single-job import under these unchanged
limits. A larger-input design needs explicit resource and resume semantics;
raising a constant is not a validated solution.

## Validation and release gate

The new tests exercise real parsers, databases, source fingerprints, archive
decoders and Chromium import → timeline → CSV export. Resource regressions count
actual serialization or DATA-read work rather than imposing machine-specific times.
All 129 new CatScale cases passed as part of a 424-case combined regression run,
without skips, including the actual RAR decoder and Chromium. The runtime was
frozen at `3d519765d58b697900db6a02000cfacd99e91f8d`; formatting and lint also passed.
This targeted result is distinct from the final whole-project gate.
The complete suite and native CI must pass on the final candidate before publication;
their live results are attached to [draft PR #61](https://github.com/23R0534ZXT/kogarasu/pull/61).

Native Windows qualification also exposed two build/test infrastructure failures:
Writer's directory shadowed setup-python's executable, and a 188-unit upstream
map member exceeded the legacy 160-unit archive policy. The workflow now selects
the intended Python executable explicitly. Build qualification derives a separate
contractual path budget from concrete absolute extraction roots, bounded to 259
UTF-16 units. Default and independent-rule budgets remain 160. All resource names,
bytes, complete ZIP readback and relocated executable checks remain verified;
non-BMP rule stems shorten at whole-character boundaries. The focused build,
archive and replay validation passed 47 cases. Native execution is a separate CI gate.

An auxiliary Windows build at `c7327974a421e654c8b9830bb5f07de029049fc8`
passed all 47 relocated executable checks, all 43 checks of the 3-GiB workload,
and all four checks with 320 analyses. Its visual matrix exposed two probe bugs:
the actual tab bar inside `WorkspaceTabs` was not measured, and readable muted
dark text was filtered out before the contrast test. Reviewed real-Qt regressions
correct these measurements while preserving the 4.5:1 contrast and five-pixel
requirements. These results precede the final clock/direct-journal changes and
do not qualify the final candidate by themselves.

The full Windows source matrix timed out with unresolved failures. Three proven
provisioning defects are corrected: byte-preserving checkout, an editable project
installation for child processes, and one absolute browser directory exported
before installation and testing. The source-job time budget now includes room
for setup and reporting. No suite is skipped or ignored to obtain a green result.
Linux core CI also timed out while downloading system packages, before tests ran.
Fresh final-candidate CI is required; the earlier failures are not counted as passes.

Native diagnostics subsequently isolated a real Windows shared-core refusal:
Python 3.12's path and handle `st_ctime_ns` values differed while both explicit
birth times matched. Identity now uses that explicit creation time only on
Windows; POSIX change-time checks, missing-birth fallback, all six identity slots,
source hashes and link/replacement refusals remain. A separate real-PDF regression
fixes flushing a certificate through a read-only Windows handle. Focused tests
pass. A diagnostic-only native Python 3.12.10 run at `31ef1e8f` subsequently
completed the actual three-pass operation, verified and deleted its private
fixture, and observed all 23 identity calls. This confirms the creation-time
correction on Windows; it does not replace full source/EXE qualification.

A separate Windows decoder defect sent commands other than 7z/bsdtar through
POSIX pipe polling and then masked the failure with an unavailable `killpg` call.
All launchable Windows decoders now use the existing bounded pipe transport;
raw or empty stdin and isolated GnuPG home settings remain intact. Ten new
real-process tests verify input, output/diagnostic limits, cancellation and cleanup.
Modes requiring separate POSIX password descriptors are explicitly refused before
launch on Windows; no substitute secret channel was introduced.

Windows alert evidence had a second independently reproduced identity mismatch:
direct paths were normalized, but paths resolved through package aliases retained
native separators and case. Common normalization fixes sparse-manifest joins while
preserving case-sensitive POSIX paths and refusal of aliases outside the case.
Twelve lexical path cases and both existing layout modes with two full package
cycles pass locally. The complete native Windows path is assessed separately by the
source/EXE workflows linked from the PR, rather than certified by these lexical tests.

The complete local GUI campaign at `23c24d2f` recorded 484 passes, four skips and
one Silver disabled-caption failure. Fresh-process captures confirmed marginal
light muted text, not font pollution. The minimal style correction increases
contrast from 4.60 to 5.46 at the same 9-point system font; the dark replacement
remains unchanged. All 24 gallery themes plus focused font/palette/refusal cases
pass, with 81 further checks at three display scales. The appearance measurement
thresholds remain unchanged. The earlier failed GUI run is retained as diagnostic
evidence rather than counted as full final qualification.

One replay unit test needed the same simulated disk-availability precondition as
the adjacent tiny-file tests. Its integrity scenario otherwise stopped at the
production 8-GiB safety margin on a loaded workspace. Only the test precondition
changed; real copy, mutation detection and production space checks remain intact.

Local diagnostic material is retained under `artifacts/catscale-performance/`:
acquisition manifest, format inventory, RED/GREEN logs, profiles, complete row
oracle and the interrupted pre-review run. A review correction narrowed the
`Collecte` exclusion to CatScale receipts and added a native-CSV counterexample.
The earlier run and a subsequent run during ongoing source edits were stopped;
neither counts as final immutable-tree qualification. A later frozen `e5502512`
run was gracefully interrupted after 4,574 passes and 153 skips when the expanded
public audit found the additional Apache and `utmpdump` defects. Its results are
retained as partial evidence. Final global CI and GUI qualification must use the
corrected code; the old-state campaign does not qualify those later changes.

The actual user collection was not provided. This public corpus and archive
matrix cannot establish compatibility, completeness or 10× performance for every
distribution, locale, damaged archive, encryption variant or future collector version.

## Frozen-runtime qualification and Windows source follow-up

At `6f96f8ab`, the complete independent public oracles passed again: 212,631 rows,
5,158,311 cells, exactly 151 justified corrections and all 111,779 dated clocks.
The focused campaign passed 582 tests, including 157 new CatScale cases. The full
GUI campaign passed 488 cases with four helper-dependent skips; two dialog cases
subsequently passed with a real isolated .NET helper, and the other two use the
same validation functions executed by the native Windows EXE. An additional 49
managed-reader cases passed; a CLR4-specific case remained skipped on Linux.

The exact-source [Host CI](https://github.com/23R0534ZXT/kogarasu/actions/runs/50869019001)
passed 4,772 core cases, 934 browser cases, 22 real-image cases and the actual
Driver lifecycle. Three build commands were verified with `--no-cache --pull`;
standard offline installation and the required real-kernel isolation case passed.
Conditional skips remain recorded. The recette retains one explicit known limit:
a pinned dirty UsrClass.dat has no transaction logs, so only its readable base is
available. Native Windows passed 47 relocated-EXE checks, 56 visual checks, 43
3-GiB checks, four 320-analysis checks and three UNC/long-path cases.

The three monolithic Windows source suites reached 45 minutes with failures and
were stopped automatically. They do not qualify the entire source suite. The
follow-up partitions Pytest's actual complete collection into seven disjoint file
groups per Python version, retains all test files, and reports separate manifests
and JUnit. Portable fixtures now use native paths, executable names and filesystem
timestamps actually stored. Linux-only shell and acquisition-store prerequisites
are explicit and narrowly scoped; all 51 portable Recovery cases remain active
on Windows, while its 23 POSIX-store scenarios continue to execute on Linux.

Qualification tooling also fixes a cross-drive translation-inventory failure,
false-zero Windows latency measurements by using the high-resolution interval
clock, and generated-file accounting by using the API's explicit receipt flag.
The latency threshold and source-integrity assertions are unchanged. The Qt focus
probe waits for its original scrollbar-range precondition within the existing
deadline; the three sharded Windows Desktop jobs subsequently passed 488 cases
each. That follow-up changed tests, CI and qualification tools while preserving
the qualified `6f96f8ab` application and worker trees. Final source-job results
are tracked on [PR #61](https://github.com/23R0534ZXT/kogarasu/pull/61).


## Native Windows Writer profile correction

A subsequent [native diagnostic](https://github.com/23R0534ZXT/kogarasu/actions/runs/50892468157)
found that PDF and ODT export succeeded with a 57-character private profile path,
but failed with a 156-character case-scoped profile: Writer returned zero with
no output file or diagnostic text. The executable was already `soffice.COM`,
LibreOffice 26.8.3.1. In [two isolated controls](https://github.com/23R0534ZXT/kogarasu/actions/runs/50895117675),
both deep exports succeeded when only the `UserInstallation` argument changed
to a 34-character private profile; document and output directories stayed deep.
Original failures remain preserved as failures.

The correction gives each conversion a separate private system-temporary profile.
DOCX input and converted output stay beside the final report, preserving atomic
publication on the same volume. Filters, document generation, the 180-second
renderer deadline, error handling and ODT list-style processing stay unchanged.
Eight new PDF/ODT cases first failed against the previous code, then passed with
the correction, including renderer refusal, timeout, publication failure,
previous-deliverable retention and temporary-directory cleanup.

Release qualification includes the normal Windows source matrix and a fresh
Host build; the final source-job results are tracked on [PR #61](https://github.com/23R0534ZXT/kogarasu/pull/61).
Diagnostic runs confine their default temporary directory to a private short
root for observation; their reports explicitly do not certify standard
operating-system temporary-directory settings. Normal source jobs do not apply
this diagnostic override. The performance target and archive limits above remain
unchanged.


## Recovery workspace on narrow screens

The final Host browser campaign exposed a status row covering the JSON-manifest
download button after switching the recovery inspector on a narrow viewport.
The mobile workbench inherited a shrinking flex allocation while its content
remained visible outside that allocation. Giving this workbench natural vertical
flow at the existing 980-pixel breakpoint leaves the status after the content.
Wide-screen flex behavior stays unchanged.

The regression retains real recovery, source hashes and downloaded bytes. Eight
native hit checks and eight actual file/manifest downloads cover 1,400- and
390-pixel widths in both themes. The original failing flow and an actual status
interception at a nearby viewport height remain preserved as evidence; clicking
is not forced and no pointer interception or timeout is suppressed.

## Concurrent receipt publication on Windows

The final source matrix exposed an NTFS permission refusal when two threads
replaced the same receipt concurrently. A process-local mutex now covers only
the final `os.replace`; encoding, unique temporary files and stream closure remain
parallel. Errors propagate without retries, and unsuccessful publication retains
the previous complete receipt and removes its temporary file.

The deterministic regression first reproduced three overlapping-publication
failures, then passed all five new cases. A separate [native Windows/Python 3.11
run](https://github.com/23R0534ZXT/kogarasu/actions/runs/50913449348) passed all six
targeted tests without skips and all 800 real concurrent calls: 400 complete JSON
receipts, no exceptions, no leaked temporary files. This is an in-process
publication correction; the probe does not establish interprocess coordination
or a comparative speedup.
