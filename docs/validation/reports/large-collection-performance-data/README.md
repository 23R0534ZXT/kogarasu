# Machine-readable large-collection qualification results

These are compact, sanitized reports from the benchmark scripts, not evidence
exports. They contain timing/resource measurements, aggregate counts, schema
and corpus hashes, reader dispositions and public-source provenance. Absolute
scratch paths and original record values are not published.

See the [narrative report](../large-collection-performance.md) and
[reproduction guide](../../../development/BENCHMARK-COLLECTION.md) for scope,
hardware limitations and commands. No successful 100 GB folder qualification
is claimed on the 32 GiB filesystem.

## Native reader equivalence

| Report | Scope |
|---|---|
| [Windows 11 native baseline](windows11-native-import-baseline.json) | Clean HEAD `3caeb79e`, pinned readers, first import of 497 genuine VM files |
| [Windows 11 native optimized](windows11-native-import-optimized.json) | Same source and settings, two qualified directory batches covering 60 Prefetch and 183 EVTX files |
| [Strict full-result comparison](windows11-native-import-exact-comparison.json) | Every relative source path, fingerprint, disposition, reader, schema, ordered row ID and value: 482 grids, 67,701 rows, 1,751,181 cells, zero mismatches |
| [Rathbun native import baseline](rathbun-native-import-baseline.json) and [optimized](rathbun-native-import-optimized.json) | Earlier 22-file, 282,525-row native import-only pair |
| [Rathbun exact comparison](rathbun-native-import-exact-comparison.json) | Strictly reports 2,582 different generated `PluginDetailFile` path strings; independently verified all 28 corresponding case-owned generated CSVs have identical SHA-256 content and basename, no other fields differ |
| [Rathbun native layout qualification](win11-rathbun-native.json) | 57 raw grids → 6 family grids → 1 combined grid → 57 raw grids; reader limitations retained |

The Windows 11 first-import wall measurement decreased from 165.315 s to
69.989 s, but the machine was shared with development tests in the optimized
run. The strict value comparison is independent of timing and did not omit any
reader fields. The actual source SHA-256 aggregate was unchanged.

## Synthetic and no-native-reader campaigns

| Report | Scope |
|---|---|
| [Mixed synthetic baseline](synthetic-baseline.json) and [optimized](synthetic-optimized.json) | 48 exports, 316.7 MB, 576,000 rows; repeated layout comparison |
| [Genuine Windows 11 no-reader baseline](windows11-no-readers-baseline.json) and [optimized](windows11-no-readers-optimized.json) | 497 real VM files; native pack absent, only 10,652 rows available; not native-reader qualification |
| [Wide synthetic optimized](wide-synthetic-optimized.json) | 640,000 rows and 1,542 logical columns; sparse layout stress |
| [Physical 4 GB synthetic source manifest](scale-4gb-synthetic-manifest.json) | 72 deterministic CSV files, 4,242,016,704 bytes, 7,200,000 records; six families, repeated compressible blocks, not acquired evidence |
| [Initial 4 GB stress failure](scale-4gb-synthetic-initial-failure.json) | Import and raw grid checks passed; first family materialization failed during a DuckDB automatic checkpoint with `fsync failed` despite free disk. Failed layout is not a pass. |
| [Post-failure integrity](scale-4gb-synthetic-post-failure-integrity.json) | Complete source re-hash, all 72 original grids and 7,200,000 row-ID ranges independently verified. No partial layout was published. |
| [Same-case 4 GB recovery](scale-4gb-synthetic-recovery.json) | Two complete layout cycles on the original committed raw case after the checkpoint patch: 72→6→1→72→6→1→72 grids, exactly 7,200,000 rows each time, sampled values/deep pages and complete source SHA-256 verified. 249 traced sync calls, zero errors. |

Wall times from concurrent functional runs are descriptive, not controlled
performance comparisons. File sizes refer to actual logical file bytes;
physical allocation is reported where supported, and RSS sums can count shared
memory more than once.

The 4 GB first import took 132.071 s and committed all original grids before
the initial layout failure. The traced same-case retry succeeded: first family
and combined builds took 287.508 s and 479.552 s under the concurrent native
corpus campaign. Cached second family and combined switches were 1.097 s and
0.503 s respectively. The first-build duration includes substantial concurrent
and tracing overhead; the recovery demonstrates correctness and reuse, not a
controlled first-build speed improvement.

- `rawwindows-native-full.json`: completed full genuine 1.149 GB reference corpus,
  all three initial layouts, reader dispositions and exact source integrity;
  restart cache obstruction, isolated WAL checkpoint comparison and actual
  17/17 owned-analysis WAL settlement. No unperformed full hot cycle is claimed.
