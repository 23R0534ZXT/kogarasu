# Recette of the Host

A forensic tool is trusted for what it can account for: every file it was given, every row it read,
and what it did not. This page says how the Host is put to that test, what each level proves, and
what still needs qualification for an investigation that cannot afford a mistake.
The [0.15.3 qualification](../validation/reports/20261130-release-audit/README.md) records
Docker, Chromium and evidence-integrity checks against the 0.15.2 baseline and the corrections.

## What "correct" means here

1. **Accounted for.** Every file of a source has a line in the import report, read or not, with the
   reason when it was not.
2. **Counted.** A family of rows has the count the reader was measured to produce on that input, and
   the same count as the Desktop on the same file.
3. **Unaltered.** Evidence is read, never modified: the bytes of a source before and after are the
   same, and a value shown is the value in the file.
4. **Reproducible.** The same input gives the same case, today and next year, on any machine.
5. **Honest when it cannot.** A reader that cannot run says so, with the reason, and the report counts
   the file as not read; it never reports a smaller number as if it were the whole.

## The levels

| Level | What it exercises | Where | Status |
| --- | --- | --- | --- |
| 0 — engine | parsers, filters, expressions, timeline, rules, case files | `tests/core` | automated, in CI |
| 1 — service | every route of the Host on a real case | `tests/web` | automated, in CI |
| 2 — browser | the page, with a real mouse: menus, shortcuts, dialogs, grid, timeline, hunt, reports, export, portable case, erasure, the page behind the per-case driver | `tests/web/test_browser*.py` | automated, in CI |
| 3 — image and pack | the **real image** (its .NET readers included) imports the **test pack** built from pinned public artifacts, and the counts are compared with `RESULTATS-ATTENDUS.json` | `scripts/recette/host_recette.py`, job *Recette on the real image* | automated in CI; expectations being calibrated |
| 4 — against the Desktop | compare outputs on identical reference inputs | `docs/host/LINUX-READERS.md` and the 0.15.3 qualification | row counts matched across the reference matrix. Cell-by-cell parity is partial. |
| 5 — scale | a 3 GiB / 2.4 M-row CSV, a 15 GiB engine run, 320 analyses | `scripts/benchmarks`, `docs/validation/reports` | Windows qualification and separate Host measurements |
| 6 — failure | truncated inputs, dirty hives, stopped imports and full temporary storage | 0.15.3 qualification and `docs/validation/reports/20261127-host-gui/CONTINUED.md` | individual failure scenarios exercised |
| 7 — integrity | source SHA-256, read-only mounts, copied evidence and destruction certificates | 0.15.3 qualification | verified on the selected sources and cases |
| 8 — security | origin checks, hostile page, path escapes, crafted evidence | — | later, see `SECURITY.md` |

## Level 3 in detail

The pack is built by `scripts/test_pack/package.py` from artifacts pinned by SHA-256 in
`config/forensic-qa-fixtures.json` and `config/forensic-toolchain.json`, plus a synthetic CatScale
collection. It is imported **one source at a time**, as its own guide says (the extracted CatScale
folder and its archive are the same collection: importing both reads every row twice, which the
first run of this recette showed).

| Scenario | Source in the pack | Compared with |
| --- | --- | --- |
| catscale-folder | `02-Linux-CatScale/01-Dossier-extrait` | rows per family counted by the parser |
| catscale-archive | `02-Linux-CatScale/02-Archive` | the same counts, through the archive reader |
| volume | `02-Linux-CatScale/03-Volume` | `volume_rows` |
| exports | `03-Exports` | `exports_rows` per readable file |
| windows-evtx | `01-Windows/01-Collecte-principale/EvtxECmd` | `evtx_events` |
| windows-shellbags | `01-Windows/02-Shellbags` | `shellbags` (523 rows on the 0.15.2 image) |
| windows-webcache | `01-Windows/03-WebCache` | `webcache_rows_including_metadata` |

Every scenario also checks the three things an import owes: it ends, every file has a line in the
report, and nothing is in error. The run fails on any failed check. Use `--strict`
to also require pinned expectations for measured results. The public 0.15.2 pack
passed all 47 strict checks, including Hayabusa, its graph and the Navigator layer.

```bash
python -m scripts.test_pack.package --out artifacts/pack --volume-rows 2000
python -m scripts.recette.host_recette --pack artifacts/pack/Fireblade-Test-Pack-v1 \
    --image fireblade:ci --report artifacts/recette.json
```

`tests/recette` runs the same harness against an in-process service on the part of the pack that
needs no network (CatScale, volume, exports), so the harness itself is tested on every change.

## What the recette has already found

- The Host read each CatScale family twice when the extracted folder and its archive were imported
  together (an input error, now a scenario of its own).
- Analyses organised into families were named in French (`Persistance.csv`); they read in English.

## What is missing

1. Extend the Desktop comparison to individual cells for every reader reference.
2. Extend failure and integrity coverage across filesystems, segmented images and longer imports.
3. Qualify more physical devices, deployment configurations and resource limits.
