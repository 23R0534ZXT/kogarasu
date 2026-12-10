# Large Windows collection performance qualification

Date: 2026-12-10. Baseline: `3caeb79e` (Kogarasu Host 0.16.4); optimized:
local development changes. Environment: Linux x86-64, Python 3.12, DuckDB
1.5.6, 4 CPUs effective, 16 GiB cgroup memory, 32 GiB overlay filesystem.

## Scope and limitation

The available disk had about 30 GiB free at the start. A physically acquired
100 GB collection **was not imported**: the source alone exceeds this volume,
and analysis storage requires additional space. Host's existing conservatively
sized preflight requires about 150 GB free for the working case (recommend 300
GB, beyond the 100 GB of source evidence). No extrapolated 100 GB duration is
reported. Run the reproducible [large-collection benchmark](../../development/BENCHMARK-COLLECTION.md)
on a suitably provisioned volume with a permitted collection.

The datasets used here are lab/reference artifacts or deliberately synthetic
rows; no customer evidence. The real archives were downloaded from their
public publishers and verified. The synthetic scale/shape tests are separate
from reader qualification.

## Implementation

- Bounded parser submission and aggregate memory admission; byte-weighted
  progress, bounded receipt/checkpoint overhead, native CSV initial fingerprint
  reuse without removing the final SHA-256 or changed-source checks.
- Native, self-contained DuckDB materialization for dense grids. Small analyses
  use bounded vector batches; larger analyses use bounded Parquet bridges
  containing only source fields, with exact row-identifier/cardinality checks.
  A compact provenance manifest replaces the former full merged CSV copy.
- Sparse typed-map storage for very wide or heterogeneous families, without
  silently creating separate shape grids when the analyst requested an artifact
  family. Original analysis references preserve source hashes, order and rows.
- Reuse of verified previously materialized Host layouts, with invalidation
  on changes and canonical row/cell annotations carried across switches.
  Repeated unchanged switches do not create more union databases. Historical
  files are not destructively erased; the retained modes cost working storage.
- Bounded session/catalogue/provenance/empty-column/count caches; direct
  row-ID window reads and narrow projections in the ordinary Host grid;
  horizontal/vertical rendering and tree navigation use bounded DOM.
- Desktop: bounded visible header controls and adaptive page windows, selective
  receipt table updates rather than rebuilding the entire import receipt.

## Controlled component measurements

The following are measured component comparisons, not predictions of complete
100 GB import time.

| Scenario | Baseline | Optimized |
|---|---:|---:|
| 100,000-entry receipt checkpoint | 2.309 s, 31.1 MB | 0.522 s, 22.9 MB |
| 10,000 small unsupported files (inventory, exact dispositions) | 20.303 s | 15.383 s |
| Direct CSV, 240,000,019 bytes / 2M rows, 2 passes per variant | 14.024 s mean | 11.512 s mean |
| Chromium, 90 columns × 200-row page, 5-trial median paint | 3,178.8 ms (18,601 cells) | 603.6 ms (4,001 cells) |
| Chromium, 10,000 analyses, first tree paint, 5-trial median | 1,807.2 ms (10,000 leaves) | 87.8 ms (250 leaves) |
| Qt, one 512-column header | 1.089 s / +63.8 MiB RSS (511 control sets) | 0.039 s / +1.1 MiB (9 sets) |
| Qt, 20,000 file receipt panel opening | 12.251 s | 0.287 s |

The native CSV comparison simulated the duplicate initial hash only, keeping
both integrity checks and the same final row count. UI measurements concern the
specific synthetic fixtures. They do not measure network transfers.

## Real public artifacts

1. [Windows 11 sample collection](https://github.com/23R0534ZXT/kogarasu/releases/download/test-pack-v2/Fireblade-Sample-Collection-2026-11-18.zip):
   497 files, 93,793,011 bytes unpacked; archive SHA-256
   `b3482b9bcc393e6bcdc2b2900b7128268596a6624e1c0d7bcca6f25031d7e4e7`.
   Published genuine artifacts from a disposable Windows 11 VM.
2. [DFIR Artifact Museum](https://github.com/AndrewRathbun/DFIRArtifactMuseum),
   pinned commit `b26e860e0168a47870da9ce8e7681b87691c7ab7`: curated
   benign Windows metadata selection of 1,478 files, 580,572,329 bytes,
   verified against Git blob hashes. An independent reader campaign was
   stopped at a checkpoint; it is not a complete qualification.
3. [Fireblade Raw Artifacts v1](https://github.com/23R0534ZXT/kogarasu/releases/tag/raw-artifacts-v1):
   publisher archive SHA-256
   `bb363f7b0a04f1e4ffdce98a6f85a79809e6f48d001c7abf5b4149163289e8d2`.
   Selected 2,285 original Windows lab artifacts, 1,148,998,839 bytes,
   individually verified against the published manifest. A 22-file,
   263,205,059-byte Win11/RathbunVM subset was selected deliberately for
   MFT, USN, registry, Prefetch, LNK, Amcache, SRUM and timeline reader
   coverage with official .NET 10.0.16 and pinned project readers.

Reader startup, decoding, evidence hashing and storage throughput remain
physical costs. Unsupported/failed readers and incomplete qualification are
reported explicitly, not counted as successful decoding.

## End-to-end campaigns


### Genuine Win11/RathbunVM subset, pinned native readers

Completed, with reader warnings explicitly retained. 22 files / 263,205,059
bytes; 57 raw grids, 282,525 parsed rows (including 267,563 MFT/USN rows).
The exact row total survived:

| Layout | Grids | Rows |
|---|---:|---:|
| Files | 57 | 282,525 |
| Artifact families | 6 | 282,525 |
| All | 1 | 282,525 |
| Files again | 57 | 282,525 |

The benchmark verified the complete source-row range partition, 19 sampled
records against original grids, deep-page navigation and independent pre/post
SHA-256 of every original. Source bytes were unchanged. Under concurrent load,
import took 52.026 s, first family build 38.496 s, first combined build 53.691 s,
return to files 0.145 s; combined first page 103 ms, repeat 15 ms, last page
221 ms. Peak sampled process-tree RSS 935 MiB. Engine budget 1024 MB, two
parsing threads and four query threads. These are functional qualification
measurements, not a controlled before/after speed comparison.

File disposition: nine complete, eight companion logs, five attention.
Three failed files (dirty Amcache without its missing logs; two missing custom
Shellbags reader runs), one SRUM warning, one empty Windows Timeline output.
MFTECmd, RECmd, PECmd, LECmd, AppCompatCacheParser and SRUM produced output.
No incomplete archive members. The full 1.149 GB selection was downloaded
and verified, **not** fully parsed in this run.

### Partial independent Museum qualification

A 1,273-file / 362,683,657-byte frozen selection was imported with pinned readers.
At the deliberately stopped checkpoint after 201.2 s, 109 of 1,470 parse
units were processed (archive members expanded); 102 entries complete, 30
attention, four companions, 1,360 pending. It is **not** an end-to-end pass.
The observed cost of launching external .NET readers separately for thousands
of small artifacts remains a limitation.

### Mixed synthetic CSV workload, paired layout comparison

48 deterministic exports, 316,669,470 bytes, 576,000 rows, three artifact
families. Two complete cycles, unchanged source SHA-256, exact source partition
and sampled cell verification, zero reader errors.

| Operation | Baseline | Optimized snapshot |
|---|---:|---:|
| Import (files) | 22.69 s | 23.91 s |
| First family build | 59.00 s | 59.14 s |
| First combined build | 55.97 s | 46.57 s |
| Second family switch | 52.93 s | 3.84 s |
| Second combined switch | 56.14 s | 0.280 s |
| Return to file grids (median) | 0.192 s | 0.112 s |
| Files catalogue (median) | 170 ms | 35 ms |
| First family grid page (median) | 297 ms | 125 ms |
| Repeated family grid page (median) | 110 ms | 28 ms |
| Peak process-tree RSS | 831 MiB | 711 MiB |

These campaigns shared the VM with other tests, so first-build and import
durations are not a controlled CPU/I/O comparison. In particular, this run
does not establish an end-to-end import speedup. The second switch demonstrates
materialization reuse instead of rebuilding either entire table. The optimized
snapshot includes native union/early CSV fingerprint reuse, but predates the
last known-empty annotation cache.

Working case logical size after the two cycles: 2,035,886,949 bytes before
and 404,551,049 bytes after (80.1% lower). This includes the legacy repeated
CSV/results/database copies versus the new manifest and reused layouts;
actual disk usage varies with filesystem and source schemas.

### Sparse wide-grid scale stress

64 deterministic CSVs, 203,541,120 bytes, 640,000 rows, 1,538 original
logical union fields plus four common fields. Both requested merged layouts
had exactly one `sparse-union-v1` grid with 1,542 logical headers: 986,880,000
possible cells, mostly absent. All 640,000 rows were retained; the source
reference partition and sampled records matched, deep pages were reachable,
and independent source SHA-256 remained unchanged. No import errors/warnings.

On the 512 MB engine budget (two parsing/query threads), sampled total process
RSS peaked at 629 MiB. Import 26.55 s; first artifact and combined builds
66.30 s and 68.36 s respectively, return to file grids 0.165 s. Combined
first/repeat/last pages 102/14/261 ms. The working directory held about
433 MB logical bytes after the campaign (both layouts retained).
This is a synthetic functional scale test, not a 100 GB physical test or
a paired timing comparison; other VM workloads ran alongside it.

### Genuine Windows 11 sample, no native reader pack (layout-only comparison)

497 original files, 93,793,011 bytes. In both baseline and final runs there
were exactly 253 raw analyses with 10,652 rows; 244 reader failures and one
warning due to absent native readers. This deliberately tests the same
available grids and layout path, not the success of native Windows decoding
(see the separate pinned-reader campaign above).

| Operation | Baseline | Final snapshot |
|---|---:|---:|
| Import | 9.85 s | 18.59 s |
| First family build | 38.73 s | 53.87 s |
| First combined build | 26.58 s | 36.40 s |
| Second family switch | 40.111 s | 0.251 s |
| Second combined switch | 28.094 s | 0.332 s |
| Peak process-tree RSS | 151.5 MiB | 147.9 MiB |

First-build/import measured wall time is worse in the later run, which shared
resources with other tests for part of the campaign; these are not controlled
end-to-end comparisons. Do not claim a speedup for those operations. The
second switch exercises the durable layout/known-empty annotation caches and
does not rebuild the entire merged grid. Source SHA-256 was independently
verified unchanged in the final run.

## Raw benchmark results

Machine-readable operation timings, exact counts, memory samples and reported
reader dispositions are retained in
[large-collection-performance-data/](large-collection-performance-data/).
Paths to local scratch and evidence rows are not published.

## Regression verification

Final shared-worktree integration pass: **71 passed** (collection organization,
large-import performance, import/layout room, large-layout cache, paging,
benchmark, sessions). Additional targeted runs included 192 core import tests,
119 Host service/audit/cache regressions (one skipped), 43 Chromium tests,
and extended Qt desktop/receipt tests (76 passed, one skipped, plus targeted
suites). These suites overlap and were run over evolving development snapshots;
do not add their counts into a claim for an independent full-suite run.
Ruff, JS syntax checks and `git diff --check` passed.

### Isolated native import-only recheck (one pair)

After the other tests/benchmarks finished, the same 22-file Win11/RathbunVM
folder was imported consecutively with the baseline and final worktree,
using the same pinned reader tools, 1024 MB budget, two parsing threads,
four query threads, files layout. Baseline **27.03 s**, optimized **27.79 s**.
Both produced exactly 57 grids / 282,525 rows and identical file/reader
dispositions (three failed files, one warning). No OS cache flush, one pair
only. **This run shows no first-import acceleration** on this native-reader
subset; external reader startup/decoding remains a meaningful cost. The
bounded parsing/checkpoint/fingerprint changes target large-collection
resource pressure and redundant work, not skipping forensic verification.

## 100 GB qualification: provisioning and source

The follow-up verified the storage constraint again rather than treating a
sparse or repeated file as a real 100 GB collection. The cloud machine provides
one 32 GiB overlay volume; there is no usable FUSE device, configured remote
filesystem, or capacity-change operation in its environment API. The original
Windows files and the case working storage both need a suitable volume. The
Host preflight for a declared 100,000,000,000-byte folder and 10,000 files
returned `insufficient` (about 23.09 GB free, 310.75 GB recommended).
No preflight or archive expansion safety limit was bypassed.

A real, public near-100-GB Windows-on-ARM forensic training source was identified:
[TheTechHiveScenario.zip](https://drive.google.com/file/d/195cj9Rlct60Pa60t6fVzjdqFyBVWSMM5/view),
88,662,599,713 bytes, SHA-256
`466ef20266d1eceb163dfd3d0bca00666a8cc3499e627fec20665de607995551`
(public Google Drive object metadata). It is a compressed forensic E01 image,
**not** a ready-to-import 100 GB triage folder; its contents would need
authorized read-only acquisition/extraction and separate validation of the
actual folder size. It was not downloaded or parsed on this machine.

For a physical 100 GB folder test, provision at least a 512 GB SSD, preferably
1 TB if acquiring and extracting a disk image, or separate source and case
volumes (100 GB source plus at least 150 GB free for case preflight, preferably
300 GB or more). Use the benchmark guide with the 100,000,000,000-byte minimum
and exact manifest guard. It will refuse an undersized source instead of
mislabeling a smaller test. A self-hosted larger machine is a prerequisite;
no service or paid storage has been provisioned without authorization.

## 0.16.5 follow-up: first native Windows import and large workspaces

The follow-up groups only completely selected homogeneous directory trees
when the pinned EvtxECmd, PECmd and LECmd tool versions are qualified. It
takes original file fingerprints, invokes the directory reader once, routes
every complete CSV record by the reader's original full source path, validates
per-file record counts and diagnostics, and falls back to independent file
reads when the result is ambiguous. A zero-record EVTX receipt is accepted
only when the pinned reader explicitly reports zero records/errors/drops,
not merely because a source is absent from aggregated CSV. The original
deduplication policy, source-change and terminal disposition checks remain
in force; mixed/oversized/unqualified directories retain individual reading.

Matched genuine Windows 11 sample (93,793,011 bytes, 497 original files,
pinned tools and four parser threads):

| Metric | 0.16.4 clean baseline | Optimized |
|---|---:|---:|
| First import | 165.315 s | 69.989 s |
| Process CPU time | 143.818 s | 110.6 s |
| Sampled peak process-tree RSS | 460 MiB | 256 MiB |
| Raw grids | 482 | 482 |
| Rows | 67,701 | 67,701 |
| Logical working output | 743 MB | 605 MB |

Both imports accounted for 421 complete and 76 attention files, the same
reader dispositions (108 EVTX with records, 75 explicit empty EVTX,
60 successful Prefetch, and the other readers), zero failed files and one
warning. Independent source SHA-256 remained unchanged. The optimized
campaign shared VM load with development checks, so this is a measured
comparison, not an isolated throughput guarantee. The follow-up also
qualifies exact per-source values with a separate streaming comparison
oracle rather than merely comparing totals.

Additional measured component comparisons:

| Scenario | Earlier implementation | Follow-up |
|---|---:|---:|
| 300 distinct one-row profile-compatible CSV grids, actual import | 77.49 s | 34.24 s |
| Profile publication reopen count | 300 | 0 |
| First annotation capture, same 300 verified unchanged grids | 36.49 s | 0.037 s |
| 10,000-grid metadata-only session to one grid | 4.69 s | 1.85 s |
| Metadata-only switch from one to 10,000 grids | 6.23 s | 2.56 s |
| Desktop opening 200 actual copied DuckDB analyses | 38.220 s | 1.783 s |
| Desktop session database opens | 201 | 1 |
| Desktop display of 5,000 logical tabs | 23.709 s | 0.308 s |
| Desktop navigation tree of 5,000 logical analyses | 28.098 s | 0.897 s |

The 10,000-grid metadata test isolates publication (not decoding or
first-time materialization of 10,000 DBs); Desktop opens inactive databases
only when they are accessed, with validation retained at use. The browser
also passed actual Chromium stress on 50,000 mocked catalogue entries with
bounded page sizes (250 leaf links, 100 source matches), and a real
40,000-row/200-file background import with continued navigation, safe
same-case layout refusal while the import is active and independent case
layout work. These are distinct from the large on-disk data test.

New bounded dense/sparse small-grid vector batches and ordered read-only
prefetch retain source ranges, null/empty distinctions, cancellation
cleanup and exact row order. A same-machine but heavily concurrent
comparison of first materialization of the 482 existing Windows raw grids
showed 114.5/132.2 s (family/combined) previously and 116.5/127.6 s after
the follow-up; this test does not establish a meaningful first materialization
speedup. The established repeated-switch cache gains remain the more
significant change.

A further actual Chromium test imported eight CSVs with 50,000 records
and 1,287 columns in the combined layout. It exercised family → files →
combined → cached family → cached combined, retaining 50,000 rows throughout.
The final cached layouts took approximately 2.3–2.5 s including browser UI;
the last record (50,000) and a distant column were actually selected through
the visible grid controls. The follow-up five browser stress tests passed.

Follow-up targeted regression suites: 87 integrated organization, release,
session, layout and storage cases passed; 110 core import regressions and nine
new native directory-batch cases passed; Host recovery/service/paging 148
passed (one skip), additional session/profile and receipt tests passed;
Desktop 50 and 51 passing tests in two broadened suites. Counts overlap
other runs and are not intended as a full-suite total.

The strict, full ordered cross-run comparison of the matched Windows 11
native import completed with **zero mismatches**: all 497 source entries and
their SHA-256/dispositions, all 482 raw grids and ordered schemas, all
67,701 row IDs and 1,751,181 original cell values were identical. The
whole raw-grid corpus digest was
`62d1b9dfb405d20a9c3adae9a77cb53756e7dcb6d017cb0a6249c5e5b479272c`
in both runs. This is stronger evidence than sampled row verification.

### Several-gigabyte stress: observed checkpoint failure and recovery fix

A new deterministic **physical**, non-sparse CSV source was generated on disk:
72 files in six families, 4,242,016,704 bytes, 7,200,000 rows, exact external
manifest verified (corpus SHA-256
`f26e8228ac674b7ed10625eacde0e7507623631ae68dde2415c63453f662e228`).
The initial import finished with all 72 raw grids and 7.2 million rows,
zero errors and warnings. During the initial native family build, however,
DuckDB reported a fatal checkpoint `fsync failed!` in the third family.
About 15 GB remained free and inode/file descriptor limits did not explain
the failure; a small independent fsync probe succeeded. This attempt is
recorded as **failed**, not as a passed layout qualification.

Independent post-failure verification rehashed every original and counted
all rows and row-ID ranges in all 72 raw DBs: source bytes and all 7.2
million raw records were intact, the previous files layout remained
committed, and no partially organized grid was published.

The follow-up fix configures bounded durable staged-writer checkpoint
intervals instead of the 16 MiB bulk-write default, retains the explicit
final checkpoint, cleans only newly staged DB/WAL/spill files if a build
fails, and retries the affected unpublished grid once on a transient sync
error. The retry uses one query thread, retains successfully staged
siblings, honors cancellation, and does not hide a persistent storage
failure. Regression tests simulate both recoverable and persistent sync
failures and verify that original grids and source bytes remain unchanged.

The recovery was then carried out on the **same committed raw case, without
re-importing the sources**, with two complete switching cycles:

| Operation | Verified grids | Rows |
|---|---:|---:|
| Original files | 72 | 7,200,000 |
| First families | 6 | 7,200,000 |
| First combined | 1 | 7,200,000 |
| Return to files | 72 | 7,200,000 |
| Cached families | 6 | 7,200,000 |
| Cached combined | 1 | 7,200,000 |
| Return to files | 72 | 7,200,000 |

**PASS**: all source reference partitions and sampled values (24 in each
distinct layout), first/repeat and deep-page queries, and full pre/post
source manifest hashes matched. No new reader import was performed. The
raw source import had taken 132.07 s (72 complete files; 598.5 MiB sampled
process-tree RSS). The recovered layout campaign observed 249 fsync/fdatasync
calls and zero syscall errors. Under syscall tracing and simultaneous native
corpus work, first family and combined builds took 287.51 and 479.55 s;
these are functional measurements under concurrent load, not isolated
first-build throughput. The second family switch took **1.097 s**,
the second combined switch **0.503 s**, and the second return to files
**0.460 s**. Combined first/repeat page median 0.916/0.239 s; sampled deep
family pages median 3.997 s. Peak process RSS 1,374.8 MiB; minimum free
storage 9.20 GB. See the separate initial failure, integrity, and recovery
JSON reports. This is a real physical 4.242 GB synthetic scale qualification,
not a 100 GB acquisition.

The CI follow-up also found and fixed deterministic bookmark ordering
with parallel queries, compact supporting-file navigation for a very wide
merged family, legacy memory-fault injection for native layout builds, and
missing translations. Targeted tests for these fixes passed; intentional
layout behavior still verifies both original configuration sources and
their exact far-column values.

### Full genuine 1.149 GB Windows reference corpus

Completed the previously staged public native-only Windows selection in full
with pinned Windows readers and a three-worker parser (a multi-origin lab
reference corpus, not a single customer acquisition). 2,285 physical regular
source files, 1,148,998,839 bytes; source corpus digest
`ba4b677739e82aaebcd01eac7533e623301609a5abe6ddf6ddf69b408521ae0d`.
The receipt contained 2,286 entries including an expanded member. Source
SHA-256 before and after the complete qualification matched.

| Layout | Verified grids | Rows |
|---|---:|---:|
| Files | 3,224 | 843,494 |
| Families | 16 | 843,494 |
| Combined | 1 | 843,494 |
| Files again | 3,224 | 843,494 |

The complete original row-range partition, 26 sampled original records in
each distinct layout, first/repeat pages and deep pages also passed. The
reader dispositions recorded 2,081 complete, 45 companions, 45 duplicates
and 115 attention entries; import ended `complete_with_warnings` (29 failed
files, one warning file, no incomplete archive members). Missing custom
Shellbags and other actual reader errors/no-output remain explicit, not
reported as successfully decoded data. 1,494 source receipts used qualified
native batching (791 PF, 501 LNK, 137 nonempty and 65 explicit-empty EVTX).

Measured wall import was 800.700 s (13m21s), first family and combined
builds 516.321 and 546.377 s (8m36s and 9m06s); return to files 2.579 s.
Combined first/repeat page 188.8/17.94 ms; sampled final page 510 ms.
Peak sampled process-tree RSS 1,381,572,608 bytes, final case storage
4,895,214,530 bytes. These are the functional, concurrent-load measurements,
not paired speed comparisons. The first build remains costly for thousands
of tiny DuckDB source grids even when there are few rows in each. A warm
layout does not require reconstructing these grids.

A restart follow-up on the complete genuine corpus discovered another real
scalability blocker: 17 of the 3,224 generated raw analysis databases retained
ordinary committed WAL files after closure, accounting for 39 records. The
previous conservative cache refused any WAL, so neither merged layout had
been cached and a further switch began rebuilding. The attempt was stopped
before publication, with the committed raw case preserved. On copies of all
17 database/WAL pairs, validated writable open + explicit DuckDB
`CHECKPOINT` + close removed the WAL in every case, and exact event values,
bookmarks and metadata remained identical. No WAL was removed manually.

This prompted a further owned-analysis-only recovery step before layout
identity calculation; it must never modify original acquired evidence or
trust an ambiguous/unsettled WAL. The complete genuine first layout cycle
passed, but a full second real 3,224-grid hot cycle is not claimed. The
successful 7.2M-row physical synthetic two-cycle test and focused cache
regressions establish repeated-layout behavior in their measured scopes.

The final owned-analysis WAL settlement was then run on the actual full
genuine case (only generated analysis DBs, not acquired files). **17 settled,
zero failed in 2.248 s**; residual WALs zero, all 39 records, bookmarks and
recorded source metadata identical, committed collection receipt unchanged,
and the layout input cache key valid. The source corpus SHA-256 was
independently recomputed unchanged. A focused regression created a real
nonempty committed WAL with a bookmark, settled it through DuckDB,
preserved the note and verified repeated artifact layout cache reuse.
A third full rebuild of the genuine case was not run.
