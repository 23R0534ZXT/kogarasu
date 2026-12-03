# Investigation workspace — 0.16.3 container revision 3

## Intent
Make a large forensic case fast to navigate, easier to annotate, and easier to follow from source evidence through checklist, actions, chronology and diagrams. Preserve the exact original evidence and source references; never present inference as an observed fact.

## Scope and approach
The request spans independent Host client, service and core-reader changes. Keep the established plain JavaScript / FastAPI / DuckDB architecture and frozen Desktop, avoid introducing a UI framework or changing case schemas unnecessarily. Prefer small testable changes in the subsystems that own the behavior over either replacing the whole grid or patching visual symptoms without fixing state. Case-scoped preferences should survive analysis switches and reopening; unique grid layouts and selections remain local. Use stable source references for derived results and allow missing data explicitly.

- Grid: accurate scoped empty detection while drilling/grouping, restore columns on exit, case-level hide-empty preference, visual drag-to-reorder and quick move immediately after the synthetic record number; left/right pin remains separate. Preserve readable header widths (including URL), fit via context menu on either edge, delayed data-backed column stats, meaningful artifact value badges/highlights; command palette pin shortcuts.
- Selection and workspace: row selection remains available; individual cell selection supports range and noncontiguous selection. Quick tag boxes support selection modifiers without unintentionally toggling every row. Notes can be unpinned independently. Row details offer the current cell's complete text in a low, wide dock and the existing detail view. The tree can be dragged to any dock edge.
- Navigation: keep the previous complete view or a clear loading state while an analysis page/layout resolves. Ignore stale responses, and expose only matching source artifacts in tree search, including combined grids.
- Search: case/library results appear as a distinct, reusable results grid with original row links, not just a summary. Cache repeated queries for unchanged evidence, avoid stale cross-case data, and page results.
- Text encoding: permit explicit re-decoding of an original text file in place in the review workflow; preserve original bytes and make the chosen decoding visible.
- Checklist/tracking: reflect present artifact families, direct navigation, reusable notes and tagged evidence counts/links. Starting a family creates one linked, prefilled action; repeated transitions do not duplicate it. The investigation log follows Date/Time, Interest level, Description, Information source, Impacted machine, Comments; retain existing evidence/metadata and offer filters/grouping.
- Graph: alphabetical component types, attacker/actor representation (manual descriptive node), multiple selections, moving and deleting selected components and diverse editable investigation templates.
- Data correctness: SRUM reader robustly decodes provider records; do not classify distinct empty logs as interchangeable duplicates by content alone. Historical process lineage uses corroborating case evidence, including collection text (process snapshots, services, tasks), SRUM and other artifact families. Explicitly distinguish known parent links and uncertain correlations; no guessing by filename or reused PID.
- Rename Run the detection to Run Hayabusa where the action is Hayabusa.

## Global constraints
Use English product strings and commit messages. Test with synthetic fixtures only; source bytes immutable. Existing portable cases, annotations, filters, grouping and saved graphs remain compatible. Preserve original release tag v0.16.3; use the next container revision according to repository workflows. No unsupported assertions of certainty or tests passing.

## Release verification
Run browser contracts, the core/web suite, JavaScript syntax and Ruff checks. Record actual verification and any environment omissions. Publish only the verified revision without moving existing tags.
