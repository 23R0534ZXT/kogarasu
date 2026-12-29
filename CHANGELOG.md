# Changelog

All notable changes to Fireblade are recorded here, newest first. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project follows
[Semantic Versioning](https://semver.org/); the case format on disk is the compatibility promise.
The full notes of each release are in [docs/development/RELEASE-NOTES.md](docs/development/RELEASE-NOTES.md).

## [Unreleased]

## [0.19.1] — 2026-12-29

- Show and copy the README's update command in the Host release banner.
- Preserve keyboard focus when Firefox navigates to the feature directory.
- Remove the VolWeb milestone from the roadmap now that Host includes memory analysis.

## [0.19.0] — 2026-12-26

- Preserve the committed case session across partial history reads, locked entries and clock rollback.
- Reject incomplete sessions and invalid portable tab selections. Check workspace and collection metadata, local collections and standalone analyses before replacing a cold archive. Hold the catalogue lock through cleanup.
- Keep bookmark notes accessible after import and retain access to table headers and indicator details on narrow screens.
- Keep keyboard focus in the report studio and preserve access to rule names and MITRE references in the Hayabusa findings grid.
- Publish a one-minute case walkthrough with English and French captions, five new workspace views and the matching downloadable CSV.

## [0.18.4] — 2026-12-25

- Keep complete TAR.GZ members read before an expansion limit and preserve oversized CSV rows, their order, and their provenance under a limited memory budget.
- Preserve available memory results in portable cases and identify partial memory timelines and graphs.
- Keep case forms tied to their original case, verify that the Host has stopped before case erasure, and account for registered external collections in evidence review.
- Qualify the exact Host and Driver images and the offline package before promoting release tags and making the release public.

## [0.18.3] — 2026-12-22

- Read nested CatScale TAR.GZ archives in larger blocks and hash binary members directly from decoded blocks. Retain complete members and report a corrupt gzip footer.
- Reuse verified solid 7-Zip decoders inside CatScale and avoid rewriting rows already using a family's final CSV schema.
- Open small generated CSVs through a single staged analysis writer and batch inserts for wide SQLite exports and low-memory CSV imports.

## [0.18.2] — 2026-12-21

- Send feedback directly from Kogarasu without a GitHub account, using an optional reply email and a private maintainer inbox; retain failed drafts and deduplicate explicit retries.
- Show the startup invitation and public feedback form in English, with classic Qt styling and no automatically attached case data.
- Propagate explicit feedback receiver and offline settings from the Driver to case Hosts.
- Preserve retry identity after undone edits, keep linked evidence from interrupting feedback, honor delivery settings in Compose, and refuse browser redirects.

## [0.18.1] — 2026-12-21

- Add a prominent classic-style Feedback button beside Checklist and a startup invitation to report bugs or suggest improvements.
- Preserve imports awaiting session publication when archiving a case, and accept verified portable source directories during subsequent archival.
- Retain fully verified recovered files after cancellation, a scan deadline or a later publication I/O failure; frame JPEG segments and PNG chunks without stopping at embedded terminators.
- Allow deleted-file recovery after deselecting carving formats, while rejecting an empty carving selection clearly.
- Preserve YARA edits during source loading and prevent edits from being discarded by a pending save or a stale response.
- Keep both memory-record actions visible and clickable when they need to wrap inside the Actions column.
- Avoid a Desktop startup hang with Qt 6.12 while preserving pinned-grid scrolling, selection and keyboard focus.
- Keep keyboard selection and copied rows aligned after navigation from a pinned Desktop column, including Ctrl/Shift navigation.
- Preserve Shift-click range selection and copied evidence when moving between the central and pinned Desktop panes or changing pinned columns.
- Keep bundled licence notices readable by the Host service user in a clean Docker build.
- Support an explicitly configured native bsdtar with LZMA for verified Windows solid 7-Zip batch reading, retaining the existing individual-member fallback.
- Save cases and native sessions from search and timeline result grids without persisting their temporary analysis identifiers or settings.
- Keep homonymous provenance columns addressable in new and legacy analyses, accept signed minimum values and preserve declared CLR types through signed and nested numeric expressions.
- Make Memory and Files & recovery discoverable and reachable from Help, and repair the visual audit's traversal of conditional tabs.

## [0.18.0] — 2026-12-20

- Simplify recovery with a Qt-style image chooser, graphical partition selection, file-family filters and a tabbed inspector with sanitized image previews.
- Expand carving to 17 image, document, archive, executable and forensic-artifact structures, retaining partial-result warnings and format-specific limits.
- Add a Qt-style **Files & recovery** workspace for deleted-file extraction and bounded file-type candidate carving from RAW and EWF images.
- Retain source fingerprints, extraction provenance, partial-run warnings and verified outputs in portable case handoffs.

## [0.17.10] — 2026-12-17

- Keep the active case open when a cross-case search finds matches in other cases.
- Load saved YARA rules before enabling the library editor.
- Distribute Kogarasu under GNU AGPL v3 with the original MIT notice retained for earlier releases.

## [0.17.9] — 2026-12-17

- Display AM/PM timestamps in 24-hour format and sort them chronologically in the analysis grid.
- Delete one saved filter or clear the grid’s history while keeping current filters active.
- Refresh the shortcut list and add configurable **Unpin left** and **Unpin right** commands.

## [0.17.8] — 2026-12-17

- Select an entire row from a cell’s context menu or toggle it with Ctrl+click
  (Command+click on macOS).
- Add individual cells to a selection with Ctrl+Alt+click or Command+Option+click.
- Export a single saved filter or the grid’s full filter history as JSON.

## [0.17.7] — 2026-12-17

- Save applied column filters and advanced expressions automatically.
- Add **Filter history** to the grid with activation, deactivation and editing
  for advanced expressions.

## [0.17.6] — 2026-12-17

- Use the native Analyses grid for **All matches · overview**, with continuous scrolling, grouping, filters and source-row links.
- Open the current **Timeline** events in the same grid from the Timeline tab.
- Allow reads and filters on published grids while timeline builds and search tasks work in the background.

## [0.17.5] — 2026-12-17

- Browse and search published memory plugin grids in **Explore**, including
  results outside the initial graph preview.
- Add paged graph navigation, process ID lookup and source-row pivots.
- Refresh the Memory workspace layout, add result filters and preserve the
  graph selection and zoom when returning from the evidence grid.

## [0.17.4] — 2026-12-17

- Organize Memory into **Investigate**, **Explore** and **Extracted files**.
- Name memory collections after their image and run, and grids after their plugin.
- Show all entries in expanded Artifacts tree branches and source file lists.

## [0.17.3] — 2026-12-17

- Detect additional timestamp columns and parse common forensic export formats.
- Show original values, UTC conversions and applied offsets in **Source clock**.
- Configure the assumed source zone and numeric date order. Flag repeated or
  skipped local times and conflicts with a column's declared zone.

## [0.17.2] — 2026-12-17

- Open search hits in the native analysis grid with the source's columns,
  grouping, filters, sorting and evidence actions.
- Open a compact timeline above the grid for the current source, browse an
  interval and jump to a matching record.

## [0.17.1] — 2026-12-17

- Wrap long analysis values by cell, column, grid or case from the grid toolbar
  and context menus.
- Select full rows with a separate indicator beside the quick-tag control.
- Scroll wide grids with horizontal trackpad gestures and Shift-wheel.
- Restore results from the four Windows GUI memory plugins on interactive
  Windows 10 captures with matching kernel symbols.

## [0.17.0] — 2026-12-16

- Add a **Memory** workspace for Windows and Linux captures in Kogarasu Host.
- Attach or upload captures, select images from supported archives and import
  matching ISF files or symbol packs.
- Review plugin results in the native analysis grid, follow **Explore** pivots
  to their evidence rows and open memory events in **Timeline**.
- Scan captures with case-local YARA rules, track indicators and export STIX
  bundles with evidence references.
- Retain source fingerprints, archive member details and analysis provenance
  through portable case handoffs.

### Container revision 0.17.0-r1

- Refresh browser styles and scripts together after a Host or Driver update.
- Select or clear all available artifact plugins from the Memory analysis dialog.

## [0.16.7] — 2026-12-14

- Choose the destination for file and folder imports. Store different imports
  from the same case on different partitions or drives.
- Reconnect a registered drive to reopen its analyses or resume an import.
  Keep working on available destinations while a drive is disconnected.
- Reduce repeated text parsing, CSV detection and index writes when combining
  collections.

### Container revision 0.16.7-r10

- Add a spreadsheet view to Investigation log with inline edits, range selection,
  multiline copy/cut/paste, fill down, undo/redo, sorting and column filters.
- Save custom columns and their order, names, widths, visibility and frozen state
  in the case. Include custom values in follow-up XLSX and export sheet CSV.
- Refuse conflicting or invalid bulk edits atomically and retain source links.
- Delete an imported copy from its tree context menu after confirmation and hash
  validation, including copies on registered external storage. Close its exclusive
  views while keeping parsed results, shared grids and the recorded fingerprint.

### Container revision 0.16.7-r9

- Recheck file identity and fingerprints before an overwrite. Retain changed or
  replaced inputs and report an incomplete erasure instead of a successful one.
- Include archive receipts and editable descriptions from attached import
  destinations in case information, reports and portable handoffs.
- Preserve time-based observation correlations when external imports are
  regrouped into dense or compact combined grids.
- Bound wide CSV reader retries by the container's available memory.
- Refuse malformed grid, view, profile, report, coverage and action parameters
  with a client error instead of a server error.
- Keep recognized text-table fields when a later sampled row is malformed,
  retaining the original text and the parsing diagnostic.
- Restore keyboard focus to the source chooser after destination discovery,
  while preserving a focus choice the analyst has already made.

### Container revision 0.16.7-r4

- Keep a named split-family group in Artifacts so its grids stay accessible when
  their source folders are on a different page.
- Add `--add-destination` to the Host script to connect a mounted Linux partition
  while retaining the existing case and plug-in volumes.

### Container revision 0.16.7-r3

- Refresh import destinations, report unavailable volumes and keep the selected
  partition when files are dropped into the import dialog.
- Keep task progress dialogs at a stable size and reduce the browser rendering
  work when a large timeline or Hayabusa run finishes.
- Reveal the original source folders when splitting a family in Artifacts.
- Add one-command updates for a standalone Host installed with Quick start.

### Container revision 0.16.7-r2

- Reuse the qualified amd64 readers from 0.16.6-r5 when the pinned toolchain
  manifest matches. This restores builds when an upstream archive changes.
- Check the offline installer's bind mount and verify the imported files as the
  service user, which has access to the protected evidence directory.

## [0.16.6] — 2026-12-10

### Container revision 0.16.6-r5

- Organize the Artifacts tree by the original source folders, including
  subfolders inside archives. Selecting a source filters its merged grid.
- Detect delimited and aligned columns in text exports, including after a
  preamble and in tables without headers. Preserve quoted multiline values,
  original text and line numbers. Report records that do not fit the columns.

### Container revision 0.16.6-r4

- Open a directory coverage tree after file, archive and folder imports. View
  read and review counts by folder and expand the branches inside archives.

### Container revision 0.16.6-r3

- Write small native CSV analyses with the staged compact writer. Folder
  imports of many small files parse about twice as fast and use about a fifth
  of the analysis storage.
- Require a consistent header before a two-byte ARJ, binary CPIO or compress
  signature marks a file as an archive. Other binaries that start with these
  bytes are now inventoried normally instead of failing as damaged archives.
- Keep family and combined grids building when a source file name is not
  valid UTF-8.
- Reject an invalid regular expression or number in a grid filter with a
  message, instead of a server error, for rows, exports and column tools.
- Return "Case not found" for a malformed or removed case identifier, instead
  of a server error.

### Container revision 0.16.6-r2

- Retry a rejected password for legacy encrypted ZIP members when the initial
  check accepts it but full decoding fails. Expose member data only after it
  passes its integrity check.

### Container revision 0.16.6-r1

- Read one sample per file in the folder preview. Reuse the full signature
  read for the inventory of small binaries whose file identity still matches.
- Batch qualified Prefetch folders with up to 1,024 sources. Keep the individual
  reader for files the batch cannot verify.
- Let grid titles fill the header. Narrow columns wrap titles and put the
  values menu below them. The filter row follows the header while scrolling.

### Changed

- New collections open with one grid per artifact family. Analysts can preview
  verified records during import and while Host builds the combined grid.
- Speed up folder inventory, browser transfers and ZIP extraction. Reuse verified
  family rows when building a combined grid and batch small alternating tables
  such as Prefetch detail and timeline results.
- Size the first row request and the rendered column window to the viewport. Combined grids
  with a few dominant dense sources can store their frequent fields in native
  columns while keeping other fields in compact maps.

### Fixed

- Read supported ZIP64 collector trailers and preserve member timestamps. Use the
  file signature to route Firefox JSON backups, and retry generated CSV records
  that exceed the initial record-size limit.
- Preserve the paths and bytes of batched browser folder uploads across retries
  and concurrent directory creation. Analysts can keep reading a published grid
  while another layout is built.

## [0.16.5] — 2026-12-10

### Large collection performance

- Batch qualified EvtxECmd, PECmd and LECmd reads of completely selected homogeneous
  folders, including explicit zero-record EVTX dispositions, with exact original
  source-path routing and automatic individual-reader fallback on ambiguity.
- Bound import work and aggregate memory usage; eliminate redundant fingerprint reads
  while retaining evidence integrity, and reduce collection and session checkpoint work.
- Build verified artifact-family and combined grids with bounded native transfer,
  compact sparse storage, and reusable layouts. Keep record ranges, notes, and
  original sources across switches without repeated full CSV copies.
- Speed up Host publication, catalogue and grid queries; virtualize large browser
  trees and grid columns and bound Desktop display work.
- Add reproducible collection benchmarks and large-scale independent regressions;
  document measured gains, native-reader dispositions, and the remaining physical
  storage requirement for a 100 GB qualification.

## [0.16.4] — 2026-12-08

### Import audit refresh

- Integrate the complete import audit: 621 new passing regression cases, exact source and table identities, archive and disk integrity, reader precision, cancellation and recovery. See the [audit and qualification record](docs/validation/reports/20261208-import-audit/README.md).

### Import resilience refresh (second independent campaign)

- Add 256 further regression cases for large and wide files, native readers, mixed/concurrent acquisition, incomplete transfers, storage failures, restart, archive variants, disk geometry and portable recovery.
- Verify 4.2 million CSV rows (33.6 million cells) in a real 2.05 GiB source after 262 checkpoints and reopening the derived database; preserve the original SHA-256.
- Make upload acquisition identity, committed collection receipts and publication recovery consistent across Host, browser, Desktop and portable cases. See the [second qualification record](docs/validation/reports/20261208-import-resilience/README.md).

### Timestamp integrity refresh

- Add 80 independent timestamp regression cases covering signed epochs and subsecond precision, timezone offsets and DST, source and media clocks, Excel calendars, temporal ordering and filtering, timeline boundaries and exports, and Chromium/Qt.
- Preserve original clock metadata before reader probes, keep unknown local clocks distinct from verified UTC, and retain exact inclusive nanosecond boundaries. See the [timestamp qualification](docs/validation/reports/20261208-timestamps/README.md).

### Fixed

- Improve import and reader reliability for nested archives, text, spreadsheets, Linux logs, native readers and plugins. Preserve source identities, fingerprints, partial-read dispositions and import progress.
- Improve case storage, transfers, annotation persistence, cancellation and recovery; keep incomplete operations distinguishable from completed work.
- Correct filtering, sorting, grouping, timeline clocks and source navigation, evidence correlations, findings, investigation notes and review state.
- Improve the Host and Driver's asynchronous workflows, case isolation, grid identity, dialog lifecycle, tracking and report generation, including document exchange and masked delivery.
- Correct shared-core and legacy Desktop behavior, diagnostic reporting, reader installation, build scripts, benchmark oracles, documentation and qualification tooling.
- Add independent regression coverage across the core, API, browser, Desktop and development tooling.

### Distribution

- Incorporate the corrective Host revisions since 0.16.3 and the subsequent air-gapped Host distribution. The Linux/amd64 offline package is qualified by the container workflow before attachment to the release with its SHA-256 checksum.
- Publish the matching online Host and per-case Driver images. The native Windows Desktop distribution remains frozen at 0.7.9.

## [0.16.3] — 2026-12-03

### Container revision 4

- Restore the compact Qt-inspired Host workspace: one-row checklist entries and evidence-area lists, dense graph component and template palettes, compact correlation and lineage panes, and a list-based in-app feature directory.
- Bring the report studio, preparation, document exchange and delivery dialogs back to the active workspace palette with compact step tabs, property lists and toolbars. Preserve the document content, preview, export formats and existing case behavior.
- Refresh the README graph, checklist, report, grid and import screenshots with real Host captures from synthetic training cases, including the dark graph theme.

### Container revision 3

- Keep the last complete analysis visible as a labelled, read-only preview during a grid switch. Discard obsolete responses and validate the recorded analysis identity on every grid read. Search the tree for an original file, even inside a reassembled or transferred artifact grid, and open only that file's records.
- Review case/library search hits in a dedicated paged grid with original source-row links, recent searches and an evidence-sensitive, bounded result cache. Re-read a tracked text or delimited file with an explicit encoding into a separate labelled grid, preserving its source bytes and previous annotations.
- Reorder columns visually in **Grid preferences**, move fields beside the row number without pinning, fit headings and content at either edge, and inspect filtered value/row statistics on hover. Hide empty columns per group branch or remember the toggle for the case. Highlight meaningful artifact fields, including provider-qualified Windows event IDs.
- Select rows using their record numbers and individual cells using click, Ctrl and Shift, copy selected cells, select quick-tag squares in ranges, and unpin the Note column. Read the complete selected cell in the expandable lower detail strip and drag the artifact tree to any edge of the workspace.
- Review the artifact families actually present in the case from the Checklist. Persist family notes and source references; opening a review creates one linked action, and the tagged-record count opens the matching evidence. Unavailable sources do not hide saved reviews. The investigation log uses Date/Time, Interest level, Description, Information source, Impacted machine and Comments, with grouping and filtering.
- Build and edit diagrams with an alphabetically ordered component picker, a descriptive **Attacker** component, group selection/movement/deletion, undo and six additional investigation diagram templates.
- Follow recorded parent-process evidence across creation events and process snapshots, including tabular and multi-line WMI collection text. Show SRUM, service and scheduled-task evidence as context when it does not prove a parent relationship; conflicting absolute paths and reused process identities remain unresolved.
- Improve native SRUM parsing and partial-read diagnostics, avoid conflating distinct empty EVTX channels with identical bytes, and expose confirmed historical across-channel skips as needing review without modifying the original import report. The Hayabusa control now reads **Run Hayabusa**.

### Container revision 2

- Open the investigation checklist from every workspace using the persistent top-right control. The overlay preserves the active workspace and case-local progress. Review 35 acquisition, host, Windows, Linux, network and impact checks with direct evidence links.

- Use one Bookmarks entry to review the current analysis or entire case in a dedicated, server-filtered grid. Find evidence and notes across pages, edit notes at the original record, and open the bookmarked source for full grid actions.

### Container revision 1

- Recursively inspect ZIP and TAR archives uploaded as evidence, including mislabeled archives and nested CatScale containers. Reuse verified ZIP passwords only within the active import, and ask again when necessary.
- Transfer folder uploads with bounded concurrency and reduce CatScale CSV consolidation overhead.
- Show real layout preparation, annotation and record-copy checkpoints, with elapsed time and a warning for large cases. Preserve the original evidence and application version.

- Prepare, write, review and deliver a client report in Kogarasu’s integrated editor. Reorder sections with their subsections, format tables, insert page breaks, preview masking and export PDF, HTML or DOCX. For optional document exchange, export an editable OpenDocument (ODT) or import a returned copy as a separate case draft.
- Build the client chronology from confirmed observations with original source-row citations. Report the analyst’s assessment, impact, limitations and actions alongside a compact collection inventory. Optional detector context gives unvalidated totals. Individual alerts and unresolved observations stay in the technical case.
- Draw network and investigation diagrams with 37 built-in components, editable zones, labelled connections, source-row links and SVG or PNG export.
- Import a named PNG, JPEG, WebP or simple SVG icon for reuse within a case. Portable cases carry the icon library. Remove a custom component once its placements have been removed or replaced in saved diagrams and the current draft.
- Keep an unsaved diagram and its undo history when reorganizing evidence. Case changes, archive and erase actions check for an open graph draft before proceeding.
- Hide a data column by dropping its header at the top of Analyses. Restore it from **Hidden columns** or use **Hide column** in the header menu.
- Work through 22 artifact reviews with follow-up flags, search, filters and **Save and next**. Related evidence areas link a review to a finding or candidate and its source row.
- Explore the new workflows in the README screenshots and the **My graphs** and **Report studio** views on the project site. The 0.16.2 investigation walkthrough remains available.

## [0.16.2] — 2026-12-02

- Review case-wide bookmarks in Analyses, edit notes beside row tags, and create an indicator from a cell with its evidence reference. Move, resize and pin columns. Empty-column detection follows the active filter and group.
- Choose the case time zone in Host or Driver. Inspect the UTC instant and the source clock, edit a timeline note directly, and keep the timeline available when splitting artifact families.
- Build named graphs on a visual canvas, move nodes and save layouts. Evidence correlations explain which records support a link. Process lineage follows evidence across more import layouts.
- Open case evidence for persistence, execution and impact from the artifact checklist. Inspect the reason for each match, open its source row and record your review.
- Record the analyst and describe imported archives alongside their measured size and SHA-256. Include those details in editable, exportable client reports.
- Unlock supported BitLocker volumes using a recovery password for read-only collection. Resize Imports columns and parse additional structured text exports with source-line attribution.
- Find features through Help, configure keyboard shortcuts, use a custom Hayabusa rule, and run Chainsaw's native rules against recorded Windows event logs.
- Explore the feature catalog and watch the new synthetic-case walkthrough on GitHub Pages.

## [0.16.1] — 2026-12-01

- Use **Open in Analyses** on an IOC match to inspect the exact evidence row.
- Compare a Hayabusa alert with its original EVTX record and verify the link in Analyses.
- Follow a recorded process parent, descendants and activity with source-backed lineage.
- Explore observed evidence and timeline candidates in **Attack graph → Evidence correlations**.
- Filter and sort Timeline events by column, group them and scroll through the results.
  Use the selected record's actions to tag, bookmark, take notes or copy a cell.
- Tags automatically add observations to the Investigation log. Use bookmarks to
  save rows for review and notes to record commentary.
- Start a prefilled client report draft from the case. Edit sections and tables in
  Kogarasu, save your work, reopen it later, and export in HTML, Word or PDF.

- Arrange the artifact tree, row details and timeline around the analysis grid.
  Choose from 24 named themes and scroll large grids vertically and horizontally.
- Date each timeline event from its applicable source field. Open a chart bar to
  inspect its records and jump to their original rows in Analyses.
- Group and count row tags, customize quick-mark colours and review the evidence
  behind suggested observation fields. Carry source references through grid layout
  changes and portable case transfers.
- Split one artifact family into its contributing grids and reassemble it from the
  same case. Inspect original source names, fingerprints and record ranges.
- Import password-protected ZIPs, including nested archives with traditional ZIP
  encryption or AES. Follow import progress through collection and merge stages.
- Follow workbook imports through worksheet reading, indexing and publication.
- Preview English or French client reports and export HTML, Word or PDF. Use
  generic export layouts or upload local DOCX templates for investigation reports,
  incident intake forms and destruction certificates, and XLSX templates for
  follow-up workbooks. Use the template layout and fields with current case data.
- Follow erasure progress through certificate generation.

## [0.15.6] — 2026-12-01

- Browse E01 and other supported disk images from the **Disk explorer** workspace.
  Navigate partitions and directories, filter and sort files, and preview or collect evidence.
- Open deeper CatScale archives and compressed logs, including XZ. Keep artifact
  families, evidence paths and copies at distinct paths in the import.
- Inspect archived links and opaque binaries in the CatScale file inventory. The
  import reports unread archive members and keeps the analyses already produced.

## [0.15.5] — 2026-12-01

- Use the **Case** menu to save, resume, refresh or close a case. The compact
  toolbar keeps **Back**, the case picker and **Import evidence** within reach.
- Open **Cases** and **Imports** together, move between **Analyses** and **Timeline**,
  and use **Findings** to switch between IOC hunting, Hayabusa and the attack graph.
- Set the analysis layout, group records, hide empty columns or jump to a
  result from the controls beside the open analysis. The command palette can
  still find the grid commands.

## [0.15.4] — 2026-11-30

- Enter custom observation tags from an analysis row and reuse tags already saved in the case.
- Display tagged rows in a dedicated graph scope, filter by tag and export the displayed page as PNG.
- Open the original row from a tagged observation. Preserve row references and tags through portable case imports.
- Use a circular Kogarasu-maru blade mark in Host and the Driver portal.

## [0.15.3] — 2026-11-30

- Expand several branches of a grouped analysis grid side by side, drag headers
  to add levels, and use Ctrl+M or Ctrl+K to expand or collapse the groups.
- Preserve calculated columns when switching analysis layouts and select the
  requested row when **Go to…** displays ISO timestamps.
- Keep case creation and erasure scoped to one Driver volume. Refuse to open or
  erase a volume with files from another case and retain the erasure receipt.
- Preview collected files without changing the case, include disk inventories in
  evidence coverage, and reopen saved coverage reports with their source references.
- Distinguish Timeline sources with identical file names, correct IOC pagination,
  and apply the active scope and filters to cross-case action exports.
- Use the latest completed Hayabusa results for each collection in findings, the
  attack graph and reports. Keep those results after an interrupted run.
- Improve graph badge selection, case-name validation, library counts, dark palettes
  and clipboard preferences. Add a desktop browser qualification report.

## [0.15.2] — 2026-11-30

- Jump to a result position or an exact event identifier within the current analysis view.
- Copy links to original records from Analyses, Timeline and search results. Links follow
  the source record when the collection layout changes.
- Track investigative hypotheses with supporting and contradictory observations, checks
  and a verdict in the case workspace.
- Preview a client report with selected values masked or pseudonymized, then export the
  reviewed HTML or PDF.

- Honour Stop on Excel imports until the worksheet is ready to join the case.
- Resume an interrupted file or folder collection from Imports after restarting Host.
- Choose an IANA time zone for timestamps without an explicit offset, and see the
  original value beside its converted time in the timeline.
- Use Resume investigation to return to the last analysis and see open observations
  and import diagnostics. Page through search matches within each analysis.

## [0.15.1] — 2026-11-28

- Corrected the spelling to Kogarasu in the Host interface, repository and deployment guides.
- Added Kogarasu image names and documented how existing deployments reuse their storage.

## [0.15.0] — 2026-11-27

- Added direct case creation and library access from the Host start screen, refined the
  Fusion palettes and clarified navigation in compact windows.
- Ordered the workspace tabs from case intake through analysis and follow-up, with a single
  toolbar entry for evidence import and library refresh.
- Made the command palette keyboard navigable and grouped duplicate command entries.
- Scoped library actions and portable exports to the selected case and cleared actions
  when filtering hides the selection.
- Improved grid sorting, row marks, bookmark feedback and timeline source controls.
- Preserved independently uploaded collections with identical names and bound pending
  preview work to the originating case.
- Restored saved session tabs, filters and column layout. Kept pending bookmark writes
  with their originating analysis.
- Added byte offsets and printable characters to binary disk previews.
- Corrected PDF downloads, report metadata and workbook print layouts.
- Isolated Docker reconciliation by deployment and case mount. Upgrade commands now pull
  the new images while the existing deployment continues to serve.
- Added a guided sample investigation and linked the browser qualification evidence.

## [0.14.0] — 2026-11-27

- Show source files and readers in row details. Expand collected files from the artifact tree.
  Group and filter RECmd results by category, rule, hive or collected file, with a quick category sort.
- Save column layouts by artifact family, hide empty columns, restore fields individually and
  filter by checked column values. Browse large grids with continuous scrolling.
- Return to the previous workspace view and drill through nested groups in analysis grids,
  Timeline, Hayabusa findings and IOC matches.
- Search the grid, the open case or the library from Analyses. Search hits show their
  matching fields and open the source row. Library search uses the single-container deployment.
- Add an interactive timeline legend and UTC axis. Explain shortcut and embedded target dates
  from LNK exports and allow the analyst to choose the timeline date.
- Save customizable row marks with the case and open marked source records from the Attack graph.

## [0.13.0] — 2026-11-27

- Restored the Desktop Fusion palette, compact toolbar, and classic workspace tabs in Host.
- Kept case commands in view when the toolbar wraps on narrow windows.
- Merged the original README reference tables with the current Host guide.
- Updated the one-line Docker quick start to pull the current stable image.

## [0.10.2] — 2026-11-27

### Imports and case storage

- Added quick case erasure with deletion-only records in HTML and Word.
- Unified file, folder and disk workflows under **Import evidence**.
- Added a host-aware worker slider for folder imports and disk analysis, with a
  recommendation and per-job override based on the resources available to Host.
- Show available case storage and a recommended free-space estimate for folder
  and disk imports, including the staging copy for browser uploads.

### Workspace navigation

- Made **Import evidence** easier to find, made the active workspace tab clearer, and
  improved control contrast and the wrapping of long status and error messages.
- Made case toolbar commands keyboard-accessible and added arrow-key navigation between
  workspace tabs. Screen readers announce changes in the workspace status.
- Gave dialogs accessible titles and moved keyboard focus into each dialog and back to
  its originating command on close.

## [0.10.1] — 2026-11-27

### Investigation workflow

- Enabled automatic parallel Host imports and applied detected profiles in one case save.
- Reserved 100% import progress for completed jobs, after verification and case registration.

- Added editable incident intake and destruction records in Word format.
- Added source-linked correlation between compatible process, network and file records.
- Added direct E01 explorer access and verified extraction of an NTFS journal stream.

- Added a tagged case chronology, including existing bookmarks, false-positive verdicts,
  and a directed connection view with later tagged events on the same machine.
- Added source-backed indicator declaration from grid cells and case-wide IP hunting.
- Added the six-sheet follow-up workbook and the editable investigation report from case data.
- Added read-only E01 navigation, previews, and hashed collection of selected files.
- Added a same-client action scope, compromised entity marking and optional private inference
  for analyst-reviewed rewrites.

### Added
- Host analysts can nest grouping levels by dragging column headers, reorder them in the grouping
  dialog, and use the bookmark column to group marked and unmarked rows.
- The Host column manager can find columns by name, count hidden columns, and hide columns that
  are empty across the entire analysis.

### Fixed
- Host refreshes open grids when the import layout changes, persists restored column visibility,
  opens the retried analysis, and retains column settings when recovering an earlier session.
- Timeline CSV exports apply the active filters. Timeline, Hayabusa, and graph results follow the
  open case even when an older request finishes late.
- The timeline can index an analysis while its grid is open. Action results follow the active case
  and the selected scope, and late progress responses stay with their original task.
- The container ships PDF text extraction, the per-case driver forwards grid query parameters,
  and key controls stay accessible in narrower browser windows.
- Host menus and context menus stay within the viewport. Compact workspaces put Artifacts in a
  drawer, keep controls reachable at high interface zoom, and resize relocated panels from their
  actual dividers.
- Host dialogs fit compact windows and keep their confirmation buttons in view after resizing or
  restoring a saved position.
- Opening another case clears the previous case’s IOC and import results. Late case and import
  responses can no longer replace the current selection.

## [0.9.4] — 2026-11-26

### Changed
- **The layout step names the family it is merging and counts families** (see 0.9.3 notes below for the
  related import fixes): "[3/40] Registre — Disk import · 5,247 records written…" instead of counters that
  restart for each family.

## [0.9.3] — 2026-11-26

### Changed
- **The layout step says where it is**: the progress shows the family being merged ("[3/40] Registre — Disk
  import · 5,247 records written…") and counts families (3/40) instead of staying on "1236/1236" while the
  record counters start again for each family, which looked like a loop.
- **Faster layout step**: merging a collection by family no longer opens each analysis twice (the columns are
  read from what the import already recorded): 1245 files, 121 s → 80 s in the same test.

### Fixed
- **A collection of 1000+ files no longer stalls at 99 % in a huge merged table.** When "one grid per file"
  would make more than 1000 grids, files with exactly the same columns are now merged into one grid (1245
  files of 300 shapes make 300 grids, no row lost, no wider table); only if there are still too many
  shapes does it fall back to one grid per artifact family, then to one grid.
- **"One grid per artifact family" on a family with thousands of columns no longer stalls at 99 %.** A family
  whose merged table would pass 3000 columns (a thousand files of many shapes) is laid out as one grid per
  shape — files with exactly the same columns — and the import says so.
- **Timeline**: overlapping reads (a search typed while a window loads) no longer let a slower, older answer
  repaint an older state: only the latest read paints.

### Changed
- **SRUM on Linux reads like SrumECmd**: the providers SrumECmd also writes come out with its columns, its
  order and its names (`Id`, `Timestamp`, `ExeInfo`, `Sid`, `BytesReceived`…), so the profiles and searches
  apply to either reader's tables. The user name behind a SID, the description and timestamp of an
  executable and the network profile name stay empty rather than guessed. Other tables are unchanged.

## [0.9.2] — 2026-11-26

### Added
- **The disk is checked before an import starts**: the size and file count of the source against the free
  space where the case is stored. An import that cannot fit is refused with the figures (nothing is written);
  a tight disk starts and says so in the log.
- **An import cut short keeps what it wrote.** If the disk fills (or the run crashes) after some analyses
  were written, they are added to the case and the message says why the rest is missing; if none was
  written, the message says "Nothing was imported".

### Fixed
- **More grids than a case can open no longer ends with an empty Analyses tab.** "One grid per file" on
  more than 1000 files read everything, then the case refused the 1000+ grids and showed nothing. The
  collection is now laid out by artifact family (or as a single grid if that is still too many) from the
  grids it already wrote, and the import says so. "One grid per file" after the fact is refused with the
  reason when it would not fit; the layout selector changes the layout of what is already imported.
- **Timeline**: one request at a time reads or replaces the index ("Connection already closed").
- **An import of a very wide file no longer spins at 99 %.** Merging a family of a big collection
  gives thousands of columns; the native CSV reader exceeded its memory budget and the import fell
  back to row-by-row inserts (hours). It is now read natively with a budget that follows the width
  (one thread, at most three times the configured memory), in seconds; the fallback stays as the last
  resort. The layout step reports its progress and honours a stop between analyses.

## [0.8.8] — 2026-11-26

### Added — parity with the desktop (found by replaying its commands on the Host)
- **Sorts compare as the type they are given** (text, number, ISO date), per key, as the desktop's sort type does:
  100 now comes after 9 when the column is sorted as numbers. A saved view keeps the type.
- **The export is the desktop's export**: the filtered, sorted, visible columns (no provenance columns),
  the group counts, and the bookmarks-and-notes export with their notes. A refusal is said in the status line.
- **Group footers and global summaries**: where each summary's footer is shown, the totals line, the group
  footer mode. **Saved views** keep the whole view: expression, typed sorts, summaries, totals, footers, order,
  highlight.
- **The IOC hunt is the core's hunt**: indicators normalised (a defanged address is read as an address) with their
  fields and rows counts, details with source date and excerpt, pages of 250, "All IOCs", Interrupt, a detail
  limit, saved hunts replayed from their store, a double-click on a detail opens its source row, an export in
  English with a verified receipt. Importing a list fills the box; the hunt is a gesture of its own.
- **Timeline**: Correlate, Exact value, Bookmarks, a preset duration (15 min – 7 days), sliding arrows; Build /
  refresh reads the analyses again; the rows without a date start included, as in the desktop.
- **Investigation report options**: the filters each analysis saved, only the selected rows, the timeline's chart,
  the findings limit, and the last coverage check.
- **Client and mission** (client, reference, sector, contact, contract, lead, dates, notes), the findings level
  filter, the expected families of the coverage check (and Interrupt), the text filter expression, Reset the view.
- **Preferences**: custom date format, row-details position (bottom / right / top), copy on right-click (Shift opens
  the menu), default pinning, auto-profile, memory and threads. The date columns are written by the core's own
  functions, and the recognised profile (with its derived columns) is applied when a table is imported.
- **Columns**: reorder them (earlier / later), give each a width, and the order is kept with the analysis and in the
  layout file. **The Artifacts tree** groups by collection and artifact family, or lists by collection, folds and
  unfolds, and sits on the right or on the left.
- **Colour rules** carry the rest of the desktop's rule: italic, underline, strike-out, font and size, which parts
  they apply (background, text colour, font), stop at the first match, the statistic's options, the axis.
- **Import report**: tick files (all / none) and read them with one reader; filters for the files imported and the
  duplicates. The cell menu offers to edit the note of a selection that already has one.
- **Every command of the desktop's menus is accounted for**: `docs/host/desktop-menu-map.json` lists the 126
  commands read from the real window against the Host's page (or the reason a browser has none), and a test keeps
  the map and the window in step.
- The files read only by the generic reader stay on the retry list, so a reader the analyst names can read them
  better.

### Fixed
- Filtering or excluding on a cell **appends** to the column's filters, as the desktop does.
- The search text is highlighted with the highlight text.

## [0.8.7] — 2026-11-26

### Fixed
- **A new case opens at once**, as in the desktop, instead of waiting in the Cases list.
- **The attack graph places techniques on the kill chain.** Hayabusa 4 writes tactics in short form
  (`Exec ¦ DefImpair`); only the full names were recognised, so no technique ever had a tactic.
- **The PDF keeps the report's structure.** Bold headings, real table columns with the header
  repeated on every page, summary tiles in reading order, page numbers, and `→` is no longer a `?`.
  The client report names each analysis by its file instead of a path on the server.
- **IOC hunt:** a line the parser rejects (`backdoor` is not a domain) is listed as "not searched"
  with its reason, not shown as "no hit"; the hunt covers the whole case by default, like the desktop.
- **Folder import:** the preview counts every file (it stopped at 200), and the message says how many
  files were imported rather than "1".
- **Names:** "Linux — journaux" is "Linux — logs"; Prefetch tables are "Prefetch" and "Prefetch
  timeline" rather than "PECmd_Output"; two files of one name are told apart by their folder, not "(2)".
  Exported files are named after the case and the analysis.
- **Global search** runs on Enter, and on a case of hundreds of analyses it is a job with progress and
  a Stop (it was one silent request, quadratic in the number of analyses).
- **Detection:** reopening a case no longer says "No detection run yet" above its findings.
- **Imports:** transaction logs beside a hive are no longer counted as "not read"; the failure reason
  of an engine says "log", not "journal".
- The toolbar scrolls in a narrow window, long names in the artifacts tree are cut with an ellipsis,
  and "Collection coverage" no longer causes a 400 when no check has been kept yet.
- **A portable case keeps the names of its files.** The package renamed every source `0000.pf`,
  `0003.db`…, so the imported case showed those numbers as analysis names; sources now travel under
  their own name (a name Windows would refuse falls back to its number), and the download is named
  after the case.
- **Disk analysis** speaks English while it works, and a path that does not exist is refused with a
  plain message instead of an internal "RawLoader" one.
- **Coverage check** names each finding by its analysis (it showed internal file names), and the
  About box no longer says the import "is not wired yet".
- **History** lists each recorded state by what it holds ("Case state — 482 analyses, status open")
  rather than by a hash file name; the file name is in the tooltip.
- **Detection rules** no longer lists the engine's 13 field-mapping files (no level, not rules).
- **The timeline's event summary** leaves out the path of the evidence file and Fireblade's own
  columns, and reads the payload and provider of an event.
- The disk workspace folder is `Disks`, not `Disques`.
- `scripts/fetch_readers.py` counted the Hayabusa rules without looking in sub-folders ("0 rule(s)").

## [0.8.6] — 2026-11-25

### Added
- **The attack graph proves what it shows.** Every card and every link opens its evidence: what it
  represents, how Fireblade got it (the column or the record it was read from), and the alert groups
  behind it with the row identifiers of the alert analysis. A row chip shows the exact line the
  detection engine wrote, and "Show in the grid" opens those alerts. What the analyst entered by hand
  (a machine, an indicator, a free node) says so and shows its record. The graph is redrawn in
  columns along the attack chain, with badges that carry each link's alert count.
- **The cell right-click menu is complete.** Added the desktop's cell note, bookmark / note, note on
  the selection, "search every analysis for this value" and "correlate this value across the case".

- **Parity with the desktop's menus.** Found by walking every command of the desktop window (126) against
  the Host: the text filter expression (`Contains([User], 'a') And [ID] >= 10`, parsed by the desktop's
  own parser), Reset the view, and the Hayabusa sources pointer.

### Fixed
- **Filtering on a cell appends, as the desktop does.** Excluding two values of one column now keeps both
  exclusions; the Host used to replace the first. Found by replaying the same commands on the desktop window and
  on the Host (`tests/web/test_parity_grid.py`: 35 commands compared row for row).
- CatScale family names ("Utilisateurs", "Processus et réseau"…) are English in the Artifact column
  and in the timeline; the reasons of a file read by two missing engines are translated; the severity
  counts of the findings tab are spaced and coloured.

## [0.8.5] — 2026-11-25

### Added
- **Everything a collection holds is read.** A file no dedicated reader owns used to end as "No reader
  recognised this file" — 1 900 of 2 600 files of an offline collector. It is now read as what it is:
  a SQLite database (every table), Firefox's compressed JSON and any JSON (flattened), a text file
  (one row per line), and the binaries — executables, libraries, opaque data — in one *Files inventory*
  (size, dates, SHA-256 and, for a PE, machine, compile time, subsystem, signature present). A database
  no SQLECmd map knows is read table by table. The desktop is unchanged.

### Changed
- **The layout select (one grid per file, per artifact family, one grid for everything) changes the
  view of the case.** It only applied to the next import and did nothing on what was already
  imported: it now lays the existing imports out again, without reading them again.
- The EVTX detection tab is gone: it ran the very detection the Hayabusa findings tab runs. The
  findings screen says how many event logs the case holds.

### Fixed
- **The sort arrow and the "sorted" highlight were drawn on the column to the left of the one clicked**
  (the data was sorted by the right column, the header said otherwise).

## [0.8.4] — 2026-11-25

Every control was pressed again and judged by what it leaves on screen, on the real image with a real
pack and real collections. Most of what follows is what that found.

### Added
- **Archives inside a folder are opened.** A `/var/log` with sub-folders and, here and there, a zip, a tar,
  a `.tar.gz`/`.tgz`/`.tar.bz2`/`.tar.xz` — even an archive inside an archive — is read whole: each
  archive is unpacked into the collection's own work folder (the evidence is never written to), its
  members join the inventory, and the Imports tab names them `archive!/path/inside`. Links, devices and
  names that climb out of the archive are refused and reported; a bomb stops at a size bound.
- **SRUDB.dat is read on Linux** (native reader; SrumECmd cannot start outside Windows).
- **Shellbags is read in the image** (523 rows on the pack's hive, the count it states).
- **A comparison icon left of every column filter** (contains, does not contain, equals, differs,
  starts, ends, regular expression, number comparisons, empty, not empty).
- The derived-column window offers every date format of the core, a separate time column, and a
  free time zone with the Windows and IANA names.
- Browser tests that press the controls and read the result: every named date window against the
  calendar, group intervals, summaries, date formats and zones, every colour-rule operator, bar,
  scale, icon and statistic, the findings table, and — in CI — the real image driven in a browser
  (readers, Hayabusa, findings, graph and Navigator layer, rules window, alert context).

### Fixed
- **Colour rules painted every other row**, and their comparisons were a private copy of the core's
  (equals ignored case, regex/dates/text fell back to "contains", "does not contain" meant
  "differs"). The core's own evaluator now decides, statistics are the core's ("highest/lowest
  values", not frequencies), and a shared rule keeps its visual format and statistic.
- **The Hayabusa findings table had lost Show and Mark**, unreachable behind a table that replaced it.
- **A stopped import said "Import complete"** or "format not recognised"; it now says it was stopped,
  and a stop that arrives first is honoured.
- The derived-column time zone was ignored; an unknown zone left an analysis that failed on every page.
- "Clear the filters" left the advanced filter and the bookmarks-only switch; the toolbar had a
  second implementation of it. Row height's group-header height and wrap/fit did nothing distinct.
- Filters accepted eleven of the core's twenty-four comparisons.
- A file that could not be read said "the format was not recognised" and gave a French reason; it now
  says how many files could not be read and why, in English. Columns an organised collection adds and
  the alert-context analysis are named in English.
- The File menu repeated the Profiles and plugins window.

## [0.8.3] — 2026-11-24

### Fixed
- **A file chosen in the Import dialog could not be imported in the image**: the service ran as an
  unprivileged user with `HOME=/root`, so the profile detection answered `Permission denied`. The
  Profiles and plugins window and the Preferences answered 500 for the same reason.
- Several tables written from one file (registry hive, SQLite database, WebCache) all showed the
  file's name in the tree; each now carries the table's own name.
- The page no longer takes the analyst back from the tab they chose while the case list loads.
- `/favicon.ico` answered 404.

### Added
- A recette scenario that imports a file the way the dialog does; it fails on 0.8.2.

## [0.8.2] — 2026-11-24

### Added
- Dialogs can be moved and resized; the artifact tree and row details have splitters.
- `FIREBLADE_UPDATE_CHECK=off` switches the check for a newer release off.
- A recette that puts a pack of known content through the real image and compares the counts
  (`scripts/recette`, `docs/host/RECETTE.md`); first measurements: 13/13 EVTX events, 1612/1612
  WebCache rows.
- Browser tests that drive the Host with a real mouse, including behind the per-case driver.
- A Linux CI workflow for the Host: formatting, lint, the suite, the case and driver images, the recette.
- `SECURITY.md`, `CODEOWNERS`, `CONTRIBUTING.md` in English, a pull request template,
  `.editorconfig` and a `pre-commit` configuration.

### Changed
- Reports, the destruction certificate, diagnostics and refusals are in English; columns generated
  by a Fireblade reader and the analyses it organises are named in English.
- Menu entries that opened the same window are one command each, and announced shortcuts exist.
- The update band gives one line to run; the start command says that Fireblade is starting.
- Save case saves, and leaves a recovery point.
- The code base is formatted with `ruff format`, and `ruff check` enforces a real rule set.
- The Windows workflow, for the frozen Desktop, runs by hand only.

### Fixed
- **The published per-case driver image could not start** (from 0.8.1): its Dockerfile did not copy
  the modules the driver imports.
- No menu command could be run with a mouse.
- Exporting the portable case failed once an analysis had been opened.
- Reports opened in a blocked pop-up and, behind the driver, outside the case's prefix.
- Analysis > Detection rules opened the colour-rule editor; the owner "third-party" was refused;
  Group by this column answered 500; an empty attack graph was an error.
- A Common Log Format date with its offset was left undated; Windows paths recorded by a case
  written on Windows showed in full under Linux.
- `python-multipart` was missing from the development requirements.

## [0.8.1] — 2026-11-23
Update band, folders sent from the browser, certificate folder chosen by the analyst.

## [0.8.0] — 2026-11-23
One container per case, driven by a small driver; erasing a case removes its container and volume.

[Unreleased]: https://github.com/23R0534ZXT/kogarasu/compare/v0.18.3...HEAD
[0.18.3]: https://github.com/23R0534ZXT/kogarasu/compare/v0.18.2...v0.18.3
[0.18.2]: https://github.com/23R0534ZXT/kogarasu/compare/v0.18.1...v0.18.2
[0.18.1]: https://github.com/23R0534ZXT/kogarasu/compare/v0.18.0...v0.18.1
[0.17.10]: https://github.com/23R0534ZXT/kogarasu/compare/v0.17.9...v0.17.10
[0.17.9]: https://github.com/23R0534ZXT/kogarasu/compare/v0.17.8...v0.17.9
[0.17.8]: https://github.com/23R0534ZXT/kogarasu/compare/v0.17.7...v0.17.8
[0.17.7]: https://github.com/23R0534ZXT/kogarasu/compare/v0.17.6...v0.17.7
[0.17.6]: https://github.com/23R0534ZXT/kogarasu/compare/v0.17.5...v0.17.6
[0.17.5]: https://github.com/23R0534ZXT/kogarasu/compare/v0.17.4...v0.17.5
[0.17.4]: https://github.com/23R0534ZXT/kogarasu/compare/v0.17.3...v0.17.4
[0.17.3]: https://github.com/23R0534ZXT/kogarasu/compare/v0.17.2...v0.17.3
[0.17.2]: https://github.com/23R0534ZXT/kogarasu/compare/v0.17.1...v0.17.2
[0.17.1]: https://github.com/23R0534ZXT/kogarasu/compare/v0.17.0...v0.17.1
[0.17.0]: https://github.com/23R0534ZXT/kogarasu/compare/v0.16.7...v0.17.0
[0.16.7]: https://github.com/23R0534ZXT/kogarasu/compare/v0.16.6...v0.16.7
[0.16.6]: https://github.com/23R0534ZXT/kogarasu/compare/v0.16.5...v0.16.6
[0.16.5]: https://github.com/23R0534ZXT/kogarasu/compare/v0.16.4...v0.16.5
[0.16.4]: https://github.com/23R0534ZXT/kogarasu/compare/v0.16.3...v0.16.4
[0.16.3]: https://github.com/23R0534ZXT/kogarasu/compare/v0.16.2...v0.16.3
[0.16.2]: https://github.com/23R0534ZXT/kogarasu/compare/v0.16.1...v0.16.2
[0.16.1]: https://github.com/23R0534ZXT/kogarasu/compare/v0.15.6...v0.16.1
[0.15.6]: https://github.com/23R0534ZXT/kogarasu/compare/v0.15.5...v0.15.6
[0.15.5]: https://github.com/23R0534ZXT/kogarasu/compare/v0.15.4...v0.15.5
[0.15.1]: https://github.com/23R0534ZXT/kogarasu/compare/v0.15.0...v0.15.1
[0.15.0]: https://github.com/23R0534ZXT/kogarasu/compare/v0.14.0...v0.15.0
[0.14.0]: https://github.com/23R0534ZXT/kogarasu/compare/v0.13.0...v0.14.0
[0.13.0]: https://github.com/23R0534ZXT/kogarasu/compare/v0.10.2...v0.13.0
[0.10.2]: https://github.com/23R0534ZXT/kogarasu/compare/v0.10.1...v0.10.2
[0.10.1]: https://github.com/23R0534ZXT/kogarasu/releases/tag/v0.10.1
[0.8.3]: https://github.com/23R0534ZXT/kogarasu/compare/v0.8.2...v0.8.3
[0.8.2]: https://github.com/23R0534ZXT/kogarasu/compare/v0.8.1...v0.8.2
[0.8.1]: https://github.com/23R0534ZXT/kogarasu/compare/v0.8.0...v0.8.1
[0.8.0]: https://github.com/23R0534ZXT/kogarasu/releases/tag/v0.8.0
