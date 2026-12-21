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
| Unix socket peer columns were shifted | Preserve local/peer addresses and label their numeric identifiers as local/remote inodes, separately from IP ports |
| Native `u_seq`, `icmp6` and `v_str` records stayed raw | Honor the declared Netid layout and retain the complete source line |
| Hostnames or custom undated `OUTFILE` values containing reader tokens selected another reader | Match the actual collector report suffix; arbitrary prefixes do not change its format |
| Parent or output-prefix names could change environment records into commands, or Bash commands into dated Zsh history | Select these subtypes from the actual leaf report name; retain the complete original Bash command and avoid an invented UTC date |
| Hash paths lost trailing whitespace | Parse the original line without stripping significant path characters |
| The eight-stage archive cap stopped deep inputs | Allow 32 decoding stages, enough for ten compressed TARs with unknown suffixes inside an outer ZIP; preserve bounded limits and explicit unread outcomes |
| Every family wrote a wide CSV and rewrote it to remove empty columns | Write stable schemas directly; stream schema-growth segments once into the canonical column union |
| Shared systemd DATA objects were repeatedly read and decoded | Cache at most 4,096 objects per invocation, with 4 MiB accounted retained data plus bounded dictionary overhead; fields over 64 KiB are not cached; logical entry expansion accounting is unchanged |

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
`232f7385e54ec28480a9a3364dab2c81f7f60997` after the suffix/subtype corrections:
the complete result and cell fingerprints were identical. The corrected cell digest is
`9341542054fc7d008f15c23521a262a8457de756e927f215366adcabf7957109`.

| Check | Result |
| --- | --- |
| Imported records before / after | 212,631 / 212,631 |
| Lost, duplicated or unexpectedly added records | 0 |
| Rows with audited field corrections | 146 socket rows |
| Other unexpected cell differences | 0 |
| Raw text / source / physical references | Preserved for every record |
| Top-level text/CSV physical-line accounting | 140,481 lines across 58 files, no gaps or duplicate coverage, including multiline record spans |

The remaining raw records are retained and reported, rather than claimed as
fully structured. Journal hash/seal verification is outside the reader's existing scope.

## Performance evidence and open target

These are unprofiled diagnostic wall times on the shared Linux environment with
one parsing thread. They are individual observations, subject to host load and
cache state, not statistical guarantees.

| Input | Baseline | Corrected | Observed ratio |
| --- | ---: | ---: | ---: |
| Public collection, all 65 files / 212,631 rows | 29.78 s | 22.54 s | 1.32× |
| Synthetic CatScale timeline, 100,000 rows | 10.87 s | 8.16 s after CSV change | 1.33× |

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

## Validation and release gate

The new tests exercise real parsers, databases, source fingerprints, archive
decoders and Chromium import → timeline → CSV export. Resource regressions count
actual serialization or DATA-read work rather than imposing machine-specific times.
All 67 new CatScale cases passed together, without skips, including the actual RAR
decoder and Chromium. This targeted result is distinct from the final whole-project gate.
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

One replay unit test needed the same simulated disk-availability precondition as
the adjacent tiny-file tests. Its integrity scenario otherwise stopped at the
production 8-GiB safety margin on a loaded workspace. Only the test precondition
changed; real copy, mutation detection and production space checks remain intact.

Local diagnostic material is retained under `artifacts/catscale-performance/`:
acquisition manifest, format inventory, RED/GREEN logs, profiles, complete row
oracle and the interrupted pre-review run. A review correction narrowed the
`Collecte` exclusion to CatScale receipts and added a native-CSV counterexample.
The earlier run and a subsequent run during ongoing source edits were stopped;
neither counts as final immutable-tree qualification. Final validation uses a
fresh frozen checkout state after all review corrections.

The actual user collection was not provided. This public corpus and archive
matrix cannot establish compatibility, completeness or 10× performance for every
distribution, locale, damaged archive, encryption variant or future collector version.
