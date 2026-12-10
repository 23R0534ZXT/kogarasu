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
