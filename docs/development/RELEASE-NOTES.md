# Kogarasu 0.19.1 — Host update banner

When a new version is available, the yellow Host banner shows and copies the
same command as the README. For a Quick start installation, run it on the machine
that runs Docker. Press Enter at the disk selection prompt to update Host.

The feature directory also preserves keyboard focus when you navigate to it in Firefox.
The public roadmap now reflects that memory analysis is already available in Host.

[Update instructions](https://github.com/23R0534ZXT/kogarasu/blob/v0.19.1/README.md#operate-the-container) · [Validation](https://github.com/23R0534ZXT/kogarasu/blob/v0.19.1/docs/validation/reports/0.19.1.md)

# Kogarasu 0.19.0 — From a source record to a client report

Kogarasu Host 0.19 brings Windows artifacts, Linux logs, disk images and memory
captures into a local investigation. Start with the [one-minute film](https://23r0534zxt.github.io/kogarasu/demo/)
and [sample CSV](https://github.com/23R0534ZXT/kogarasu/blob/v0.19.0/examples/demo.csv).
Find the 09:00 sign-in, bookmark it and follow its citation into an HTML report.
The [feature directory](https://23r0534zxt.github.io/kogarasu/#features) links
the investigation steps to their controls.

## What changed since 0.18.4

- **Session recovery.** History cleanup protects the committed revision when
  the clock moves backwards, a history entry cannot be read or an old revision
  cannot be removed.
- **Case integrity.** Host checks the session against its recorded analysis counts.
  Archiving holds both the case and catalogue locks. An unregistered standalone
  analysis or a missing required local collection blocks the operation before
  local files are removed or an earlier archive is replaced. Host checks
  workspace data and rejects unreadable collection and timeline metadata.
- **Working in the grid.** Returning to the analysis closes the floating import
  tree so it cannot hide Save note. On narrow screens, scroll within tables to
  read case metadata, timeline and indicator details. Hayabusa keeps rule
  names and MITRE references accessible beside the Artifacts panel.
- **Report studio.** Tab and Shift+Tab now move between controls in the active
  dialog without selecting commands in the workspace behind it.

## Before updating

Keep a separate backup of your cases and external evidence. Reuse your existing
mounts and keep Host bound to loopback. If Host reports an incomplete session,
preserve the case folder and check recovery history and mounted sources before
retrying. The Host and Driver images target Linux/amd64. The browser interface
is in English and client reports support English and French.

[Upgrade instructions](https://github.com/23R0534ZXT/kogarasu/blob/v0.19.0/README.md#operate-the-container) · [Qualification record and limitations](https://github.com/23R0534ZXT/kogarasu/blob/v0.19.0/docs/validation/reports/0.19.0.md)

# Kogarasu 0.18.4 — Evidence integrity and release qualification

TAR.GZ imports retain the complete members read before an expansion limit. Wide CSV imports
preserve oversized rows, their order, and their source references when DuckDB runs with a
limited memory budget.

A memory timeline reports partial coverage when one of its sources fails and keeps events
from sources that completed. Before erasing a Driver case, Kogarasu verifies that its Host
container has stopped. Case forms stay tied to the case that opened them.

Portable cases retain their memory results when another collection is unavailable. The Host
accounts for registered external collections in coverage and evidence review. Timeline, filter,
and report changes preserve the recorded evidence and show when results are incomplete.

The release workflow qualifies the Host and Driver images by digest and verifies the offline
package before promoting the public image tags and publishing the release.

# Kogarasu 0.18.3 — Faster CatScale and collection imports

Kogarasu reads nested CatScale TAR.GZ archives in larger blocks and computes
binary file fingerprints directly from the decoded data. Gzip integrity checks
still report damaged archives and keep complete members recovered before the error.
Nested solid 7-Zip archives reuse a verified decoder, and CatScale copies CSV
segments already written in their final schema.

Small generated CSVs now open through a single analysis writer. Wide SQLite
exports and the low-memory CSV reader insert rows in batches while preserving
row order, cell values and source provenance.

On Linux, two complete imports of the same synthetic collection took **50.8 s**
and **59.0 s**, compared with **382.2 s** on the original baseline. The collection
held 1.004 GB compressed and 70 GB of dense files across four CatScale branches,
each with ten TAR.GZ layers. Both runs used four workers on the normal import
path. The 352 binary fingerprints and all 5,196 table rows matched after reopening
the results. Timings depend on the workload. [Import performance validation](https://github.com/23R0534ZXT/kogarasu/blob/v0.18.3/docs/validation/reports/0.18.3-import-performance.md)

# Kogarasu 0.18.2 — Direct feedback and CatScale corrections

The gold **Feedback** button opens a form inside Kogarasu. Send a bug report or
suggestion without a GitHub or ChatGPT account. A reply email is optional.
Messages go to the project's private maintainer inbox, with a receipt after
storage; they are not published as GitHub Issues.

Only the entered feedback and Kogarasu version are sent after **Send**. Case
contents, paths, logs and screenshots are not attached. Failed deliveries retain
the draft, and retrying an unchanged submission does not create duplicates.
Offline mode keeps the text available and prevents delivery.

The startup invitation and public feedback form are now in English. They retain
Kogarasu's classic Qt appearance, keyboard navigation and compact layouts.
The Driver forwards explicit feedback receiver and offline settings when creating
case containers; existing containers need recreation after an environment change.
Both Compose deployments honor these settings. Feedback refuses redirects, keeps
the same retry identity after undone edits, and waits before opening linked evidence
so keyboard focus stays in the form.

See the [acceptance record](https://github.com/23R0534ZXT/kogarasu/blob/v0.18.2/docs/validation/reports/private-feedback.md)
and [receiver source](https://github.com/23R0534ZXT/kogarasu/tree/v0.18.2/deploy/feedback).

CatScale file timelines now choose the recorded modification date before access,
metadata-change and birth dates. Explicit analyst choices remain honored. Collection
metadata does not become an event date, and Bash/Zsh Unix epochs also have a usable
UTC clock. Original timestamp strings, offsets, nanoseconds and raw lines remain available.
Complete Apache dates with a trailing year and `utmpdump` ISO timestamps now enter
the timeline with their source timezone semantics. Partial Syslog dates and kernel
uptime values remain visible without an invented calendar date.

Recursive imports cover ten nested ZIP/TAR/TAR.GZ containers, including misleading
extensions and RAR members. The finite limit is now 32 decoding stages; byte and
member limits still apply and unread members remain explicit. Unix socket addresses
and inodes are separated correctly, hostname and custom output-prefix tokens no longer select the wrong
reader, and hash paths keep significant trailing spaces.
Exact `CatScale_Output` and `CatScale Output` roots are recognized. Generic archive
extraction retains their collector context while keeping independent CSV and SQLite
tables on their normal readers.

Stable CatScale CSV schemas avoid an unnecessary rewrite, journal DATA objects
use a bounded per-file cache, and direct native journals avoid a redundant temporary
copy. Source verification and bounded archive processing remain in place. These
changes do **not** establish the requested 10×
import speedup. See the [CatScale audit](https://github.com/23R0534ZXT/kogarasu/blob/v0.18.2/docs/validation/reports/catscale-import-audit.md)
for the pinned public corpus, full-row comparison, measured timings and remaining limits.

Windows destruction certificates flush through a writable handle. File identity
uses the explicit Windows creation timestamp where available, avoiding false
replacement refusals caused by Python 3.12 path/handle ctime differences. Source
fingerprints and replacement/link/change checks remain in place. Muted light-theme
captions also have more contrast at small system font sizes, including Silver.
External archive commands use bounded Windows pipe handling instead of POSIX pipe
polling. Alert evidence also resolves relocated Windows paths consistently after
exporting and importing a case.

PDF and ODT export keep a private Writer profile outside deeply nested case paths.
This fixes silent Windows conversion failures while keeping report publication
atomic on the destination volume. A failed conversion or publication retains the
previous deliverable.

Concurrent receipt writers now serialize the final atomic replacement on Windows.
Receipt encoding remains parallel; failed publication keeps the previous receipt
and reports the error.

On narrow screens, Files & recovery keeps its status below the workspace content.
The status no longer covers the JSON-manifest download button; file and manifest
downloads remain reachable in both themes.

The pinned public collection was independently checked across all 212,631 rows,
5,158,311 cells and 111,779 dated clocks. Controlled benchmark medians were 1.158×
for complete import and 1.445× for the native journal parser; these are not a 10×
claim or a throughput prediction for other collections. Existing 64-GiB work and
256-MiB ordinary archived-member limits remain explicit. Large GNU-sparse lastlog
records are read through stored extents rather than expanded zero holes.

See the [release qualification](https://github.com/23R0534ZXT/kogarasu/blob/v0.18.2/docs/validation/reports/0.18.2-ci.md)
for the Windows, kernel, clean-image and offline-installation results.

# Kogarasu 0.18.1 — Case continuity and analyst workflow corrections

This maintenance release follows an independent campaign of new failure and
cross-feature scenarios, rather than relying only on the existing regression suite.
See the [qualification record](https://github.com/23R0534ZXT/kogarasu/blob/v0.18.1/docs/validation/reports/0.18.1.md) for measured coverage
and platform limits. Successful tests do not certify the absence of all defects.

The [native CI qualification](https://github.com/23R0534ZXT/kogarasu/blob/v0.18.1/docs/validation/reports/0.18.1-ci.md) passed all
19 Windows checks, the kernel isolation check, clean Host and Driver builds,
and the standard offline installation at the same source revision.
The [final Feedback acceptance](https://github.com/23R0534ZXT/kogarasu/blob/v0.18.1/docs/validation/reports/0.18.1-feedback.md)
repeats these gates on the extended candidate and records the complete Host,
Chromium, real-image and actual Driver lifecycle results.

- **Archive and resume:** a local import whose files were parsed before its session
  commit failed now travels in the archive before local storage is released. Verified
  portable source directories also remain eligible for subsequent archival.
- **Feedback:** a raised gold button beside Checklist opens the project's GitHub
  Issues page. A startup invitation explains how to report bugs and suggest
  improvements; dismissal lasts for the browser session across tool tabs. Feedback is available
  before a case is opened and does not attach case contents automatically.
- **Files & recovery:** fully verified outputs survive a stop or scan deadline.
  Publication has a separate bounded 120-second verification budget. JPEG metadata
  thumbnails and PNG ancillary chunks no longer truncate the parent image. Switching
  from an empty carving selection to deleted-entry recovery works normally.
  A later output-copy failure also preserves completed verified copies when the
  receipt remains writable; a changed source still invalidates every output.
- **YARA library:** downloaded rule text preserves edits entered while loading.
  Saving waits for successful loading, freezes the editor during the write and keeps
  responses from a prior selection or case from changing the current editor.
- **Memory exploration:** record action buttons wrap within their column. Both
  Show on graph and Open source row remain reachable, including records beyond
  the initial graph preview and later record pages.
- **Desktop compatibility:** grids with pinned panels initialize under Qt 6.12
  without hanging. The panels retain synchronized scrolling and selection, and
  return keyboard focus to the main grid when clicked. Keyboard navigation from
  a pinned column selects and copies the new row rather than the previous one,
  while preserving Ctrl/Shift selection. Shift-click ranges also stay consistent
  across the central and pinned panels and after changing pinned columns.
- **Native Windows archives:** verified solid 7-Zip batch reading can use an
  explicitly configured LZMA-capable `bsdtar.exe`. Windows' system TAR may lack
  this codec. CAB keeps its system decoder, and individual-member fallback remains
  available. See the [native qualification recipe](https://github.com/23R0534ZXT/kogarasu/blob/v0.18.1/scripts/qualification/README.md).
- **Clean Host images:** the service user can read the bundled licence notices.
- **Search and Timeline:** Save case and Save session work while a temporary overview
  grid is open. The saved session retains the original analysis, view and display.
- **Grid and filters:** added provenance names use free suffixes when source fields
  have the same names. Legacy analyses gain stable, distinct display names on opening
  without rewriting source metadata or shifting column indices. Advanced filters
  accept signed minimum literals such as `-32768s` and `-9223372036854775808L`.
  Typed arguments retain their declared CLR type after positive, negative and
  nested signs, as checked against the real managed host.
- **Help and qualification tools:** memory and recovery features lead to their own
  workspaces. The visual tour traverses visible tabs by identity and ignores controls
  hidden inside closed disclosure widgets.

# Kogarasu 0.18.0 — Graphical file recovery and carving

Open **Files & recovery** in a case to recover deleted filesystem entries or find
file candidates in an acquired RAW, split RAW or EWF image. Select the image,
choose the method and start recovery. The workspace keeps Kogarasu's Qt-style
controls, with graphical partition choices, file-family filters and a tabbed
inspector. Advanced geometry and storage limits remain available.

File-type carving recognizes 17 structures: PNG, JPEG, GIF, BMP, PDF, RTF, ZIP,
RAR, 7-Zip, GZIP, Windows PE executables, ELF, SQLite, EVTX, registry hives,
uncompressed Prefetch and LNK. Deleted filesystem extraction uses Sleuth Kit and
is independent of file type. Office Open XML containers are recovered as ZIP.

Inspect bounded text/hex, sanitized image previews and full source details.
Verified downloads, source fingerprints, logical offsets or deleted-entry
metadata, output hashes and warnings stay with the case through portable
handoffs. Sources remain read-only and recovered content is not executed.

Carved files remain candidates. Unsupported structures, fragmentation and
overwritten data can prevent recovery; ambiguous or truncated outputs carry
partial status and warnings. Processing is bounded by the recorded time, scan
and retained-output limits. See the [recovery guide](https://github.com/23R0534ZXT/kogarasu/blob/v0.18.0/docs/host/RECOVERY.md)
and [qualification record](https://github.com/23R0534ZXT/kogarasu/blob/v0.18.0/docs/validation/reports/20261220-recovery-workbench.md)
for support, checks and limitations.

# Kogarasu 0.17.10 — Cross-case search and YARA library fixes

Cross-case search keeps the current case open while showing results from other
cases. Select a source or open its evidence row when you want to switch cases.

The YARA library loads saved rules before enabling the editor. This preserves
new rule text even when the initial load takes longer.

Kogarasu now ships under [GNU AGPL v3](https://github.com/23R0534ZXT/kogarasu/blob/v0.17.10/LICENSE).
The [source archive](https://github.com/23R0534ZXT/kogarasu/archive/refs/tags/v0.17.10.tar.gz)
matches this release's Docker images and offline package.

# Kogarasu 0.17.9 — 24-hour timestamps and filter history cleanup

AM/PM timestamps display in 24-hour format in the analysis grid. Click a
column header to sort chronologically in either direction. Hover over a
converted cell to see the original source value.

**Filter history** now lets you delete an entry or clear the current grid's
history. Applied filters stay active.

**Help → Keyboard shortcuts** lists recent grid actions and selection
gestures. Assign your own shortcuts to **Unpin left** and **Unpin right**.

# Kogarasu 0.17.8 — Row selection and filter exports

Choose **Select entire row** from a cell’s context menu. **Ctrl+click**
(**Command+click** on macOS) adds or removes the cell’s row from the current
selection. **Ctrl+Alt+click** (**Command+Option+click** on macOS) extends an
individual cell selection.

**Filter history** exports individual filters or the full history as JSON.
The file includes column names, filter conditions and active status.

# Kogarasu 0.17.7 — Filter history in the analysis grid

Applied column filters and advanced expressions are saved as you work.
Open **Filter history** in the grid toolbar to see which conditions are active,
reactivate an earlier filter or turn it off. Use **Edit** on an advanced
expression to reopen it in the filter builder.

The history is stored with the case and remains available after you reopen
the application. Applying an earlier column filter replaces the current
condition on that column.

# Kogarasu 0.17.6 — Native grids for search and timeline results

**All matches · overview** opens cross-source search results in the native
Analyses grid. Browse all matches by scrolling, apply column filters, sort
and group the rows, and jump straight to the original evidence.

Choose **Analyses grid** in **Timeline** to review the events in the current
scope with the same controls. The chart, lanes and source clock options
remain available in the Timeline workspace.

Timeline construction and search tasks leave published grids available
for browsing and filtering while they run.

# Kogarasu 0.17.5 — Searchable memory evidence in Explore

**All plugin records** searches and browses published memory grids in the
selected run or across runs for the same capture. Filter by plugin result,
look up a process ID, and open the exact row in its native analysis grid.
Records outside the initial graph preview can be brought onto the graph
without loading the entire result set.

**Explore** pages the graph and keeps the selected record, zoom and position
when you return from a source row. **Investigate** adds result filters and
groups secondary actions under **Image tools**. The Memory workspace uses
Kogarasu’s Qt-style controls and native grid.

# Kogarasu 0.17.4 — Clearer memory investigations

Choose an image and a run in **Memory**. Use **Investigate** to open plugin
results in the native analysis grid, **Explore** to follow process relationships
and linked artifacts, and **Extracted files** to review files from one run or
the whole image.

Memory collections in **Artifacts** use the image name and run number. Each
grid uses its plugin name. Expand a branch to see all entries and search
across the tree by image, plugin or source name.

# Kogarasu 0.17.3 — Forensic timestamps and source clocks

**Timeline** reads more forensic timestamps, including `Process Creation Time`,
English and French month names, and explicit UTC offsets. **Source clock** shows
the original text alongside its UTC conversion and the offset applied.

Set an IANA source zone or a fixed UTC offset for values without an offset.
Choose day/month/year or month/day/year when the export uses an ambiguous numeric
format. Repeated local hours are labelled and shown at their later occurrence.
Skipped local hours and offsets that conflict with a column's declared zone are
flagged and left unplaced. Timeline exports include the clock status and offset.

# Kogarasu 0.17.2 — Native search results and analysis timelines

**Search results** opens matching records in the **Analyses** grid with the
source's columns, grouping, filters, sorting and evidence actions. Switch
sources from the result toolbar or choose **All matches · overview** to review
hits across sources and cases.

**Timeline** above the grid shows the dates of the open analysis. Click an
interval to browse its events and select the original row. The panel follows
the active artifact and uses the case's timeline clocks.

# Kogarasu 0.17.1 — A more readable analysis grid

**Wrap text…** adds line breaks on screen for long values. Apply it to a column,
the current grid or the entire case. A right-click on a header or cell gives
direct access to its wrap setting. Preferences are saved in the browser by case.

The arrow on the left selects the entire row without adding a tag or bookmark.
Use Shift-click for a range or Ctrl-click to add or remove a row. Sideways
trackpad gestures and Shift-wheel move across wide grids.

`WindowStations`, `DeskScan`, `Desktops` and `Windows` now return the expected
results from the interactive Windows 10 test capture with matching kernel
symbols. The same Docker command runs Host with these updates.

# Kogarasu 0.17.0 — Memory forensics in Host

Open **Memory** in a case to investigate Windows and Linux memory images. Attach
or upload an image, or pick a member from a supported archive. Matching ISF files
and symbol packs can be imported from **Symbols…**.

Open plugin results in Kogarasu's native analysis grid for sorting, filtering,
grouping and CSV export. **Explore** links process, network and file observations
to their evidence rows. **Timeline** shows memory events alongside the other
events in the case.

Scan captures with case-local YARA rules. Track indicators and export STIX
bundles that reference the originating evidence. Source fingerprints, archive
member details and analysis provenance stay with the case through portable
handoffs.

## Container revision 0.17.0-r1

Host and Driver load matching browser styles and scripts after an update.
The Memory toolbar and Explore panel load with the active case.
Use **Select all** in **Run memory analysis** to select every available artifact
plugin in one action.

# Kogarasu 0.16.7 — Import destinations and faster collections

**Destination** is available next to the source picker in **Import a file**
and **Parse a folder**. Host checks free space on the selected volume and
writes the uploaded evidence, extracted files and analysis databases there.
Imports on different drives can belong to the same case.

Host marks a disconnected destination as unavailable. You can import to
another destination and work with the analyses on connected drives. Reconnect
the original drive under the same name to reopen its analyses or resume an
import from its recorded checkpoint. [Configure import destinations](https://github.com/23R0534ZXT/kogarasu/blob/v0.16.7/deploy/host/README.md#storage-for-imports)

Text detection reuses parsed samples. The indexing pipeline checkpoints small
analyses at commit, batches writes for combined grids and streams larger
bounded ranges when the memory budget allows. On paired synthetic tests with
four parsing workers, importing and combining 1,200 CSVs took 21.4 seconds
instead of 30.4. The 672,000-row collection took 17.6 seconds instead of
21.1. The checks matched rows, column values and source fingerprints.

## Container revision 0.16.7-r10

**Actions & tracking → Investigation log → Spreadsheet** opens an editable grid
over the existing observations. Edit cells directly, paste multiline ranges, fill
down, undo and redo changes, sort and filter columns. Add custom columns and save
their names, order, widths, visibility and frozen state in the case. Custom values
are included in the follow-up XLSX; the sheet also exports its visible CSV columns.
Source references stay read-only and open the original record. Conflicting or
invalid multi-cell edits are refused together; text and formula-like input remain
literal. The existing detailed **Log** view remains available.

Right-click a file in the artifact tree and choose **Delete imported file…**.
The confirmation names the case-owned copy, including copies on registered import
disks. Host checks its recorded hash before deletion. Its exclusive views close;
shared grids, parsed results and the recorded fingerprint remain. External original
files and copies changed since import are protected.

[Qualification scope](../validation/reports/0.16.7-r10.md)

## Container revision 0.16.7-r9

This maintenance revision keeps version **0.16.7** and the existing case format.

Erasure checks the planned file's identity and fingerprint again before writing.
Changed or replaced files are retained and the operation is reported as incomplete.

Case information and client reports include archive receipts and saved descriptions
from attached import destinations. These descriptions survive a portable handoff.
Observation graphs retain their time-based links when external imports are combined,
including compact grids. Wide CSV retries respect the container's available memory.

Invalid command values are refused with a client error. Text readers keep a recognized
table's fields when a later sampled row is malformed, alongside the original text and
the reading diagnostic. After destination discovery, keyboard focus returns to the
source chooser unless the analyst has already moved it elsewhere.

[Qualification scope](../validation/reports/0.16.7-r9.md)

## Container revision 0.16.7-r4

A split artifact family keeps a named group in the folder and flat trees. Its
grids can be opened from this group across source folder pages.

The Host updater can list mounted Linux data partitions and attach the chosen
one as a writable import destination. It retains the existing case and plug-in
mounts. [Storage setup guide](https://github.com/23R0534ZXT/kogarasu/blob/main/deploy/host/README.md#storage-for-imports)

## Container revision 0.16.7-r3

Refresh the import destination list after connecting a disk. Each mounted
partition can have its own destination. Dropping files into a pending import
keeps the selected destination.

Timeline builds defer the source clock controls and reduce the number of chart
elements. Hayabusa findings display 100 rows per page, with search and grouping
over the full result. The progress dialog keeps a stable size and splitting an
artifact family reveals its source folders.

The README's **Update** command checks the running Host's image against the
latest stable image and reuses its case, plug-in and import destination mounts.

## Container revision 0.16.7-r2

The Linux/amd64 build uses the reader bundle from the qualified 0.16.6-r5
image, pinned by digest. It compares the toolchain manifests before copying
the bundle. The upstream EvtxECmd download no longer matches the pinned
archive checksum.

Offline qualification verifies the selected bind mount and checks the imported
evidence with the same account that runs Host.

# Kogarasu 0.16.6 — Faster collection imports and wide grids

## Container revision 0.16.6-r5

In **Artifacts → Collection → source folders**, analyses follow the original
collection hierarchy, including paths inside archives. Files with the same
name stay in their respective folders. Selecting one source in a merged grid
filters the records to that file. Portable case export and import preserve
these paths.

The text preview and import detect delimited tables, aligned columns and
headers that follow a preamble. Tables without headers get numbered columns.
Quoted multiline fields stay together, with the original text and starting
line available in the analysis. The import report flags records that do not
fit the detected columns and partial reads of large text files.

## Container revision 0.16.6-r4

After **Import a file** or **Parse a folder**, Host opens a directory tree with
one branch per folder, including directories inside nested archives. Each
branch totals the files read, the entries to review and any known gaps in the
inventory. The tree can be reopened from **Imports → Directory tree**.

## Container revision 0.16.6-r3

Small native CSV files now go to the compact analysis writer that other small
files already used. That writer opens one database connection per file instead
of two, and its files are smaller. On a synthetic 1,000-file folder parsed with
one worker, the import went from 47.3 to 22.9 seconds. On a 5,000-file folder
with four workers, the files layout went from 78.3 to 48.0 seconds and the
combined layout from 97.4 to 63.7 seconds. Analysis storage for the 5,000-file
folder went from 2.8 GB to 0.58 GB. Both builds produced identical grids.

This revision also fixes these issues found in an application audit:

- A binary that started with a two-byte ARJ, binary CPIO or compress signature
  was treated as an archive and then failed to open. The archive is now
  recognized only when its header is consistent.
- A file name that was not valid UTF-8 stopped the artifacts and combined
  layouts from building their grids.
- An invalid regular expression or number in a grid filter caused a server
  error. Host now answers with a message for rows, exports and column tools.
- A malformed or removed case identifier caused a server error on grid,
  view, bookmark and rule routes. Host now answers "Case not found".

## Container revision 0.16.6-r2

This revision includes the folder import and grid changes below. Traditional
ZIP encryption now prompts again when a supplied password passes the initial
header check but fails full validation. Decoding completes before the member
is sent to an artifact reader, and a damaged member keeps its integrity error
if the same credential is re-entered.

## Container revision 0.16.6-r1

The folder preview now shares one signature read across reader and archive
detection. Fully read small binaries can reuse that snapshot for the inventory
after a file identity check. Qualified Prefetch folders can send up to 1,024
files to a single reader invocation. Each file is verified independently and
the individual reader handles any file the batch cannot qualify.

Grid titles use the available width. In narrow columns they can wrap, with the
values menu under the title. The header and filters stay together while the
analyst scrolls.

On the public 50,100-file Windows collection (2.27 GB), the import completed
in 320.4 seconds, down from 456.6 seconds in the initial 0.16.6 build. The
parsing phase went from 232.9 to 188.4 seconds. The browser displayed the first
family in 321.9 seconds. Both runs reported 14 families, 2,391,756 rows, eight
files in error and 146 warnings. The runs used fresh cases and isolated Edge
profiles on the same host. The original build ran first, with the Windows
filesystem cache retained between runs.

The [0.16.6 release](https://github.com/23R0534ZXT/kogarasu/releases/tag/v0.16.6)
lists the offline archive and checksum for this revision.

## Initial 0.16.6 release

New collections open with a grid for each artifact family. You can inspect the
first verified records during import. When you select the combined grid for the
first time, Host shows a read-only preview while it builds the full view. Once
the build completes, the normal grid supports filtering and navigation through
the last row.

## Import and analysis

- Folder inventory reuses identity-checked file probes. The browser groups small
  uploads, streams large files and can retry a partially received folder while
  preserving each relative path and its bytes.
- ZIP collection imports handle supported ZIP64 trailers, preserve member clocks
  and extract independent entries in bounded groups. Compatible native Windows
  readers can process verified extracted inputs in batches.
- Files with the Firefox JSON compression signature reach the JSON reader even
  when their suffix suggests a different format. Generated CSVs with oversized
  records get a bounded retry.
- The first combined grid can reuse verified row ranges from the artifact
  families. If the stored ranges or their inputs have changed, Host reads the
  original analyses. Small alternating family tables share database writes
  while preserving row order, provenance and missing fields.
- The browser reuses confirmed grid headers and renders the rows and columns
  needed for the viewport. In very wide combined grids dominated by a few large
  dense sources, Host stores their frequent fields column by column. Older case
  grids remain readable.

## Browser qualification

Each input was imported once per revision into a fresh case using a dedicated
headless Edge session on the same machine. The reference ran first. Windows
retained its filesystem cache between runs. The comparison covers the final
optimization pass from `3627316` to `052ac68` during development of 0.16.6.
The ZIP was selected through the file chooser. The extracted public Magnet
folder was selected by server path in the browser. Times are seconds.

| Input and operation | Reference | Final |
| --- | ---: | ---: |
| ZIP with 2,674 regular members · import completion | 134.769 | 112.884 |
| ZIP · first family cells visible | 135.357 | 113.308 |
| ZIP · first complete combined grid | 44.056 | 27.859 |
| Public folder with 50,100 files · import completion | 424.524 | 358.518 |
| Public folder · first family cells visible | 426.237 | 359.921 |
| Public folder · first complete combined grid | 51.872 | 50.085 |

Import and first-family times start at the import click. Combined-grid times
start at its first selection and end when the full grid shows its cells. The
read-only combined previews appeared earlier, at 1.619 seconds for the ZIP and
4.007 seconds for the public folder on the final revision.

The ZIP produced 17 families and 1,390,187 rows with 12,628 fields in the
combined grid. An independent check verified each member's size, SHA-256 and
CRC. Comparison of all 47,227,169 original logical cells found differences
only in generated working paths and independently confirmed run-dependent
timestamps.

The public folder produced 14 families, 2,391,756 rows and 146,003 combined
fields on both runs. Both recorded eight failed files, 146 warnings and zero
incomplete members. Only one original analysis qualified for columnar storage,
covering 26.33% of the rows. The required coverage is 50%, so this grid used
the existing compact map format. The final browser run reached row 2,391,756
in 0.380 seconds once the grid was available.

# Kogarasu 0.16.5 — Large collection performance

This release improves the behavior of large Windows and mixed-source collections:
the first import, creation of artifact-family and combined grids, and repeated
navigation across layouts. Original evidence integrity and provenance remain
distinct from materialized analysis data.

## Import and materialization

- Batch qualified Windows event log, Prefetch and LNK readers for compatible
  completely selected homogeneous directories, while checking original source
  paths, fingerprints and record counts. Ambiguous or unsupported batches
  retain the independent per-file reader path.
- Bound parallel parsing and memory admission, reduce redundant source fingerprint
  reads and checkpoint serialization, and avoid unnecessary per-grid publication
  work. Source hashes and terminal reader dispositions remain visible.
- Materialize grids through bounded native database transfer instead of a full
  merged CSV round trip. Use compact maps for heterogeneous wide schemas and for
  large sets of source references.
- Reuse verified unchanged layouts on later switches, preserving source-row
  ranges and canonical row/cell annotations. Changed sources invalidate reuse.

## Investigation

- Faster Host catalogue and natural-order data windows, bounded virtualized
  grid and artifact tree rendering, stale-result guards, and responsive progress
  during import and organization.
- Reduced Desktop header controls, paged display and selective receipt updates.

## Qualification and remaining limits

On the same genuine 497-file Windows 11 sample with pinned readers, the first
import took 165.3 seconds before and 70.0 seconds after the follow-up. An
independent full ordered comparison verified the same 482 raw grids, 67,701
rows and 1,751,181 original cell values with zero mismatches. Repeated layout
switches reuse already materialized data; they do not represent first-build
timings.

A physical 4.242 GB synthetic workload imported 7.2 million rows. After a
checkpoint sync failure during the first layout build, the retained raw case
was successfully used for two complete layout cycles, with exact row counts
and source hashes preserved. The cached family and combined switches took
1.10 and 0.50 seconds respectively under the measured conditions. The
release retains bounded durable checkpointing and explicitly reports
persistent storage failures.

The full 1.149 GB native Windows reference selection (2,285 original files)
also completed: 3,224 file grids, 16 families, one combined grid, and
843,494 rows unchanged in each layout, with source SHA-256 verified.
First-time builds remain expensive for thousands of small existing DBs.
A follow-up identified lingering committed analysis WALs as an obstacle
to caching; the bounded owned-analysis recovery preserves committed values
and does not delete WALs or modify acquired source evidence.

The [performance qualification](https://github.com/23R0534ZXT/kogarasu/blob/v0.16.5/docs/validation/reports/large-collection-performance.md)
records measured before/after operations, genuine Windows reader outcomes,
large synthetic stress tests, exact row counts, and source integrity controls.
The [benchmark guide](https://github.com/23R0534ZXT/kogarasu/blob/v0.16.5/docs/development/BENCHMARK-COLLECTION.md)
documents the repeatable external-volume test. A physical 100 GB folder
qualification requires storage that the 32 GiB development VM does not provide.
Do not infer an end-to-end 100 GB import duration from smaller tests.

The Linux/amd64 offline Host package is attached after its container
qualification. The native Windows Desktop binary remains frozen at 0.7.9;
shared-core and Desktop source improvements are retained in the repository.

# Kogarasu 0.16.4 — Reliability, evidence integrity and offline distribution

This maintenance release combines the corrective Host revisions since 0.16.3, the air-gapped distribution and a repository-wide reliability review. It focuses on making everyday forensic workflows more reliable and keeping the original evidence and its provenance distinct from derived results.

## Evidence import and case continuity

- More reliable archive, compressed file, text, spreadsheet, Linux log, disk and plugin ingestion, with explicit reading outcomes and preserved source references.
- Improved case persistence, portable transfers, import cancellation and recovery, annotation retention and diagnostics. Partial operations remain visible rather than being presented as complete.
- Corrected analysis filtering, grouping, sorting, timeline clock handling and navigation back to original records.

## Import audit refresh — 8 December 2026

The 0.16.4 refresh includes the complete independent import audit and its corrections across single files, folders, multiple sources, archives, spreadsheets, SQLite, native readers, Linux logs, disk images and the Host/Desktop interfaces. Source hashes, companion identity, exact records, partial reads and resume behavior are verified. All 621 new regression cases passed; the reconciled local campaign recorded 3,787 distinct successes, four environment-dependent skips and no unresolved failures. See the [detailed qualification record](https://github.com/23R0534ZXT/kogarasu/blob/v0.16.4/docs/validation/reports/20261208-import-audit/README.md) for scope and limitations.

## Import resilience refresh — second independent campaign

The same 0.16.4 release now incorporates 256 additional regression cases beyond the first audit. The new campaign exercised real 1.22 GiB and 2.05 GiB CSV inputs with exact values and source fingerprints (the larger source yielded 4.2 million rows and 33.6 million cells across 262 actual checkpoints), committed SQLite WAL transactions, additional archive codecs, 4Kn disk images, concurrent workers, transfer retries, storage interruptions, and portable case recovery.

Each upload acquisition keeps its own original filenames and companions; a retried browser batch keeps its identity even when the initial response was lost. Completed reader results are published only from committed receipts, verified partial disk results report warnings, and unfinished portable imports can be resumed without silently losing historical analyses. See the [second qualification record](https://github.com/23R0534ZXT/kogarasu/blob/v0.16.4/docs/validation/reports/20261208-import-resilience/README.md) for measurements, validation and remaining limitations.

## Timestamp integrity refresh

This 0.16.4 refresh adds 80 independent passing timestamp regression cases. It preserves signed epochs and nanosecond boundaries, corrects timezone and daylight-saving handling, retains acquired file/media timestamps and original clock text, and verifies timeline selection, ordering, filtering and export through actual Chromium and Qt. See the [timestamp qualification report](https://github.com/23R0534ZXT/kogarasu/blob/v0.16.4/docs/validation/reports/20261208-timestamps/README.md) for the precise coverage and limits.

## Investigation and delivery

- More consistent case-local bookmarks, evidence links, process and graph correlations, finding and checklist state, and investigation tracking.
- Improved Host and Driver operation lifecycles and stale-result handling, grid and dialog interactions, report preparation and revision handling, document exchange, masking and export.
- Corrections to shared-core and legacy Desktop source, reader installation, qualification scripts, documentation, and the product player and rendering tools. The existing product film remains the 0.16.3 walkthrough.

## Online and disconnected workstations

The Host and per-case Driver use the matching 0.16.4 images. The Linux/amd64 air-gapped Host package includes the application and readers, disables connected rewriting and release checks, and is installed locally on a workstation with a compatible Docker Engine. The release workflow attaches the archive and checksum after its qualification. See the [offline installation guide](https://github.com/23R0534ZXT/kogarasu/blob/v0.16.4/deploy/offline/README.md).

## Verification

The audit added hundreds of independent regression cases alongside the existing suite, with coverage across the core, API, Chromium interface, offscreen Desktop and qualification tools. The [qualification record](https://github.com/23R0534ZXT/kogarasu/blob/v0.16.4/docs/validation/reports/0.16.4.md) documents the local campaigns, remaining platform limits and the automated Host and container workflows. This is not a guarantee of zero defects. The separately distributed native Windows Desktop remains at 0.7.9.

# Kogarasu 0.16.3 — Client report studio, network diagrams and artifact reviews

## Docker revision 5 (application version 0.16.3)

### Recursive, password-aware evidence import

- The file and folder import paths discover archives by content and recurse through nested directories and mixed compression/encryption layers, including misleading extensions. ZIP AES/ZipCrypto, 7z and RAR3/RAR5 header/member encryption, TAR, GZIP, BZip2, XZ/LZMA, Zstandard, LZ4 and additional 7-Zip archive formats (CAB, CPIO, AR, XAR, ARJ, LZH, Unix Compress and RPM) are integrated. Pinned upstream readers and their notices ship in the Host image.
- OpenPGP and age password-encrypted envelopes and recipient-key envelopes continue through the same import pipeline. The private identity is supplied to the current import only; password and identity material never enters case reports. OpenSSL `enc` requires the selected acquisition cipher/KDF profile and is explicitly marked unauthenticated.
- A wrong password can be corrected; verified passwords are reused within one import. A protected archive can be skipped while its siblings are read, or the entire import cancelled. Decrypted output is published only after decoder integrity and size checks; resource limits and refused members remain visible.
- CatScale imports retain nested directory dispositions, handle valid POSIX timestamped names, decode systemd journals and login accounting, and read large sparse `lastlog` files from their bounded stored extents. The file-upload and reading progress is visible; **Imports → Archive members…** exposes paginated nested paths and reading outcomes.

The application and original `v0.16.3` release tag remain unchanged. The matching Host/Driver containers are published under `0.16.3-r5` using the revision workflow.

## Docker revision 4 (application version 0.16.3)

The Host adopts the compact Qt-inspired visual language of the original workspace, following the approved visual comparison. The investigation checklist uses dense lists for reviews, notes and related evidence. The graph title bars, My graphs component/template palette, correlation panels, process lineage and Help feature directory use the same understated panel and list style. Report studio uses compact step tabs, review properties and delivery-format rows, with the existing document content, editable ODT exchange and export flow preserved. These surfaces inherit the workspace palette, including dark and custom themes, and remain usable on narrow windows.

The README screenshots show the actual revised client on synthetic training cases, including current grid and import dialogs. Analyses, imports, timeline, case management, tracking and other existing grid workspaces keep their present layout. No case schema, evidence reader, analysis logic, API or document format has changed. The application and historical release tag remain `0.16.3`; matching Host/Driver containers for this revision use `0.16.3-r4`.

## Docker revision 3 (application version 0.16.3)

### A faster, more flexible investigation grid

- Navigate through Analyses while queries are running: the previous completed grid is explicitly labelled and read-only until the selected grid is ready. Late responses and stale analysis indexes cannot replace that grid with unrelated records.
- In **Grid preferences**, drag fields to reorder them, change visibility and width, and pin on either side. Right-click a header to move it near the row number or fit its content; the command palette also offers left/right pinning. Empty-column detection follows the selected group branch and restores on exit. The case-wide switch remembers the preference between grids and portable cases.
- Read important artifact fields with understated visual emphasis and context, not an automatic finding verdict. Delayed header tooltips report values, empties and distinct counts in the active view.
- Click a record number for row selection; click a data cell for cell selection. Ctrl toggles a selection and Shift extends it. Ctrl+C copies the selected cells (or rows in row mode). The Note column can be unpinned. The row detail panel offers full-cell content, including long, wrapped values, and the artifact tree can be dragged to any workspace edge.

### Find and follow evidence

- **In this case** and **Across cases** create a separate **Search results** grid, with pagination, source selection and recent searches. A bounded cache reuses an identical search while the case's evidence remains the same; changed imports and derived fields invalidate the result. Search hits refer to original records, not just transient analysis indexes.
- Tree searches show matching original files within split and reassembled layouts. **Change text encoding…** in Imports and the tree's file menu reads a recorded text source with the selected codec, creating a separate labelled analysis. This is a new interpretation of the same evidence, never a rewrite of the original.
- Process lineage compares the host, process identifiers, image paths and available capture/start clocks across creation events and process snapshots. Tabular and multi-line WMI text can supply a missing parent link. SRUM usage, services and scheduled tasks can supply related executable context, but they do not on their own establish a particular parent process. Contradictory identities remain ambiguous and the supporting records are cited.
- Native SRUM reads additional provider fields, resolves application and user mappings independently and reports partial database reads. Distinct empty Windows event-log channels are not interchangeable, even when their bytes are identical. Confirmed historical skips are called out for review; their original import receipts remain intact.

### Checklist, actions and diagrams

The Checklist lists imported artifact families alongside the investigation guide. Review notes keep their source references, and starting a review creates or resumes a single linked action. Open the family's analyses or tagged records directly. The chronology uses the six investigation fields: Date/Time, Interest level, Description, Information source, Impacted machine and Comments; tags and assessment remain available.

**My graphs** adds the descriptive Attacker component, alphabetical component types, box and modifier selection, multi-component movement and Delete/undo. Six new editable diagram templates cover custody, chronology, identity, process provenance, hypothesis review and asset inventory.

The application version and historical release tag remain `0.16.3`; the revision uses the matching Host/Driver container tag `0.16.3-r3`.

## Docker revision 2 (application version 0.16.3)

The Quick Start image `:latest` includes the corrective revisions. In Analyses, **Bookmarks** opens a review grid for either the current analysis or the whole case, with evidence, source and note filters and direct note editing. Open a row in its original grid for tagging, indicators and column operations.

The permanent **Checklist** button in the top-right header opens a floating, case-local review panel from every workspace. It covers 35 review tasks, including integrity, source clocks, logons, services, device and network evidence. The existing manual review states, follow-up flags and source-backed investigation areas are preserved.

Recursive ZIP/TAR imports recognize nested archives, reuse verified ZIP passwords within the current import, and show actual layout-conversion checkpoints. The original `v0.16.3` release tag remains unchanged; the revised container is available as `0.16.3-r2`.

## Prepare, edit, review and deliver a client report

In Host, open **Case → Client report drafts…**. Set the title, signing analyst, language and mission context. **Review case data** previews the client document and explains which records qualify. The chronology cites the original file and row for each confirmed observation. Raw Hayabusa alerts, unresolved observations and false positives stay in the technical case. Optional detection context gives only aggregate group and alert counts, labelled as unvalidated.

The draft uses the analyst’s recorded assessment and scope. It distinguishes confirmed observations, documented business impact, work completed, recommendations and limitations. A compact collection inventory records archive receipts. In Kogarasu’s integrated editor, write the assessment, format text and tables, move sections with their subsections, insert page breaks and read the complete document in sequence.

Check the saved revision in the client preview, mask values or replace them with aliases, then deliver PDF, HTML, DOCX or editable OpenDocument (ODT). For document exchange, import a returned ODT as a separate case draft. Its headings, text, lists, links and tables can be edited directly in Kogarasu. [Review the scope](https://github.com/23R0534ZXT/kogarasu/blob/v0.16.3/docs/assets/host/report-studio-scope.webp) · [See the editor](https://github.com/23R0534ZXT/kogarasu/blob/v0.16.3/docs/assets/host/report-studio.webp) · [View the masked delivery](https://github.com/23R0534ZXT/kogarasu/blob/v0.16.3/docs/assets/host/report-studio-delivery.webp)

The Desktop HTML/PDF export includes the case and engagement details, source fingerprints, confirmed indicators and recorded actions. Its optional detector summary counts imported rows per Hayabusa source and identifies those counts as unvalidated.

## Diagram a case network

Open **Findings → Attack graph**, set **Graph scope** to **My graphs**, and start with a blank canvas, **Network topology** or **Investigation flow**. The palette contains 37 built-in components. Place workstations, network equipment and storage inside movable zones. Drag between component ports to connect them, then set the label, route, direction and colour of the connection. Attach a selected analysis row to a component to keep the source available from the saved diagram.

Choose **Import component** to add a named icon to the case library. The editor accepts PNG, JPEG, WebP and simple SVG files up to 192 KiB. Each placement can have its own label, details, colour and source row. The library travels with a portable case. Replace or remove a symbol’s placements in the draft and saved diagrams before removing it from the library.

Use the overview to navigate a large drawing and **Fit diagram** to bring it back into view. Undo and redo layout edits, reopen a saved graph with the case, or export the diagram as SVG or PNG. Changing cases, archiving or erasing an open case gives you a chance to keep an unsaved graph. [View the editor](https://github.com/23R0534ZXT/kogarasu/blob/v0.16.3/docs/assets/host/my-graphs-network.webp) · [Open the exported diagram](https://github.com/23R0534ZXT/kogarasu/blob/v0.16.3/docs/assets/host/network-inventory-export.png)

## Adjust the analysis grid

Drag a data-column header to the strip at the top of the window. It shows the name of the column that will be hidden. Press Escape to cancel or drop the header to hide it. The column’s menu offers **Hide column** for keyboard use. **Hidden columns** restores it to the grid. [View the drop target](https://github.com/23R0534ZXT/kogarasu/blob/v0.16.3/docs/assets/host/grid-drag-to-hide.webp)

## Work through an artifact review queue

The checklist in **Actions & tracking → Actions** now covers 22 review tasks, including BAM/DAM, Shellbags, SRUM, PowerShell and Linux package and audit records. Search the tasks and notes, or filter by platform, status or follow-up. **Next review** starts with flagged work and then work in progress. **Save and next** records the current review and advances to the next matching task.

**Related evidence areas** opens the case records relevant to a task. Within an area, filter the loaded results by record type or search for a source, title or reason. Open the source line to check it, then record your conclusion in the checklist. Existing cases retain their review notes and statuses. [View the review queue](https://github.com/23R0534ZXT/kogarasu/blob/v0.16.3/docs/assets/host/checklist-review-queue.webp) · [Qualification](https://github.com/23R0534ZXT/kogarasu/blob/v0.16.3/docs/validation/reports/0.16.3.md)

# Kogarasu 0.16.2 — Case review and evidence handoff

Open **Help** to find a feature by its name, a synonym or a task in English or French. From the same menu, view available commands and assign your own keyboard shortcuts. The public catalog groups features by workspace or purpose. [Explore Kogarasu](https://23r0534zxt.github.io/kogarasu/) · [Watch the walkthrough](https://23r0534zxt.github.io/kogarasu/demo/)

## From a source to a finding

Review all bookmarked records from Analyses, add a note beside a row's tag and use a cell's contents as an indicator. A source reference travels with the indicator. Reorder columns with the visual controls, pin a column during horizontal scrolling, or hide columns empty in the current selection. Filters and groups recalculate empty columns. The import inventory also supports column resizing.

Choose an IANA time zone when creating a case. UTC is the default. The timeline preserves the original evidence time and the recorded UTC instant under the selected display zone. Use Source clocks to review how a time was interpreted. Double-click a timeline note to edit it. Splitting an artifact family retains its existing timeline index.

Open the graph canvas to create a named diagram, position nodes, connect them and reopen the saved layout. Evidence correlations explain what links two records and give access to both sources. **What launched this process?** follows recorded process identifiers and shows the evidence available for each relationship.

## Case information, actions and reports

Open **Cases → Case information** to record the analyst and describe the contents of each imported archive. The receipt includes the original name, measured size in bytes and SHA-256 when recorded. These fields survive a portable handoff. New reports include them. Previously saved drafts keep their recorded content.

Open the artifact checklist in **Actions & tracking** and choose an investigation area such as **Persistence**, **Execution** or **Impact**. Tactic-tagged findings and relevant source records each explain why they appear. Open a match to inspect its evidence in Analyses. Record your conclusions and review status when you finish checking an artifact.

Edit a client report by section, preview it and export the saved version as HTML, Word or PDF.

## Collection and detection

Supply a BitLocker recovery password to explore and collect supported encrypted volumes read-only. Structured plain-text imports retain their source lines. Add a validated custom Hayabusa rule through the rules window. Run Chainsaw's native rules on verified EVTX inputs as a separate case analysis.

## Verification

The qualification record lists the exercised platforms, test results and coverage limits. [Read the 0.16.2 qualification record](https://github.com/23R0534ZXT/kogarasu/blob/v0.16.2/docs/validation/reports/0.16.2.md)

# Kogarasu 0.16.1 — Evidence review and client reporting

The 11:45 walkthrough uses synthetic case evidence and templates, with English
on-screen captions. [Download the Kogarasu Host demo (MP4)](https://github.com/23R0534ZXT/kogarasu/releases/download/v0.16.1/kogarasu-demo.mp4)

## Arrange the workspace

Open **View → Workspace…** to move or hide the artifact tree and row details, dock
Timeline beside Analyses, and choose from 24 named light and dark themes. Resize
the panels to give the grid or timeline more space. Scroll large grids vertically
and horizontally, double-click a cell to read its full value, or right-click a
header for sorting, grouping and pinning. Scan the analysis for empty columns
and restore those columns from the Grid menu.

## Follow events to the source

Timeline picks an applicable timestamp for each record and shows the original time
and the field it used. It handles split date and time fields, explicit UTC times
and supported epoch formats. Choose the source time zone for timestamps that
lack an offset. Click a chart bar to inspect the events in that interval, then
open an event to select its source row in Analyses.

The Timeline separates source and clock settings from the chart and the event grid.
Scroll continuously through events, search their columns, sort the list, or group
records and inspect the underlying rows. Use **Record actions** to tag, bookmark,
take a note or copy a cell from Timeline. IOC hunting matches open directly in Analyses.

Hayabusa's linked evidence view puts a detection and the original parsed EVTX event
side by side. Matching fields are called out and the verified source row opens in
Analyses. The separate EVTX context view shows neighboring events.

**What launched this process?** follows recorded process identifiers across the case.
It shows the established parent when the data identifies one, and exposes the
source data when the parent could not be established. Browse ancestors, children
and linked activity while retaining the source for every established relationship.

In **Attack graph → Evidence correlations**, pivot by host, account, address, hash or
observation. Inspect the records behind observed relationships and use the time
window to review explicitly marked candidates on the same host.

Use the quick-mark column or **Tag this row…** to add observations automatically
to **Actions & tracking → Investigation log**. Enable **False positives** to review
FP tags. Customize mark colours and row highlighting, group by **Row tags** to see counts, and open
tagged observations in the attack graph. Use **Source** beside a suggested field
to inspect the supporting record. Original record references and source SHA-256
fingerprints follow the evidence through grid layout changes and portable case
transfers and appear in reports where available.

Bookmarks save rows for review. Row and cell notes record commentary. Adding a
bookmark preserves an existing note.

## Import and organize collections

In a family layout, use **Split** to open one family's contributing grids and
**Reassemble** to bring them back together. The other artifact families keep
their layout. Merged grids show original sources and record ranges.

Import ZIP files directly, including nested archives protected with traditional
ZIP encryption or AES. **Imports → Unlock archive** reopens the password prompt
for a waiting job. The Imports view shows progress through collection, parsing
and artifact-family merging. Workbook imports show how many worksheet rows have
been read before indexing and publication.

## Review reports and erasure certificates

**Case → Reports → Client report drafts** opens an editor inside Kogarasu. Create a
draft from the case findings, timeline, actions and evidence references. Edit the report
text and tables, save it to the case, and reopen it later to continue. Export a saved
draft in HTML, Word or PDF when it is ready to share.

In **Case → Reports → Client report**, choose English or French, preview the
report, and export HTML, Word or PDF. The report draws on the case intake,
findings, tagged observations and their sources, declared scope and recorded
actions. The Word export in **Investigation log** follows the active tag and
false-positive filters.

Exports use a built-in generic layout when no local template is selected. Upload
a DOCX template for the investigation report, incident intake form or destruction
certificate, or an XLSX template for the follow-up workbook. Host reads the
template's styling, layout and field anchors, then fills the supported fields
with evidence and recorded details from the open case. Sample case data from the
template is excluded from the generated export.

Word and PDF share the reviewed report content, and the Host image includes
LibreOffice Writer for PDF rendering. Masked Word and PDF exports keep neutral
headers and footers. Case erasure shows
progress through file removal and certificate generation, with the file journal,
available hashes and supplied photos in the certificate annexes.

# Kogarasu 0.15.6 — Disk explorer and CatScale imports

## Explore disk images

Open **Disk explorer** in a case to browse E01 and other supported disk images.
Choose a file system, navigate with the folder tree or breadcrumb, and filter
and sort the file grid. Inspect a file in text or hexadecimal and collect it
with its image, original path and SHA-256. Disk analyses open their artifact
grids in the same case.

## Read nested CatScale collections

Import nested TAR and ZIP archives and compressed logs, including XZ. Kogarasu
keeps the original artifact families and archive paths. Matching file contents
at distinct paths in a CatScale folder retain their own provenance.

The CatScale file inventory shows archived links and binary fingerprints.
Text without a structured format stays visible in the grid. Imports with
unreadable archive members report warnings and keep the analyses already
produced.

# Kogarasu 0.15.5 — Workspace and command menus

- Use the **Case** menu to save, resume, refresh or close a case. The compact
  toolbar keeps **Back**, the case picker and **Import evidence** within reach.
- Open **Cases** and **Imports** together, move between **Analyses** and **Timeline**,
  and use **Findings** to switch between IOC hunting, Hayabusa and the attack graph.
- Set the analysis layout, group records, hide empty columns or jump to a
  result from the controls beside the open analysis. The command palette can
  still find the grid commands.

# Kogarasu 0.15.4 — Tagged evidence graph

Right-click an analysis row and choose **Tag this row…** to enter your own tags or
reuse a tag from the case. In **Attack graph → Graph scope**, choose **Tagged rows**
to filter the graph by tag, open original source rows and export the displayed page
as PNG. Links show the order of successive tagged events on the same machine within
30 minutes.

Portable cases preserve observation tags and source references across exports and
imports. When an older import leaves the original analysis ambiguous, the graph
shows the observation with a source warning.

Host and the Driver portal use a circular slate-blue mark with an ivory
Kogarasu-maru blade.

# Kogarasu 0.15.3 — Nested groups and investigation workflow fixes

## Review grouped evidence

Drag column headers into the grouping bar and open several branches in the same
analysis grid, as in Timeline Explorer. Use **Ctrl+M** and **Ctrl+K** in the focused
grouped grid to expand or collapse groups. Collapsing an individual branch leaves
its neighbours open. Switching analysis layouts preserves calculated columns, and
**Go to…** selects the requested position when the grid contains ISO timestamps.

## Manage cases and imports

Create a separate Driver case from an open workspace. The Driver refuses to open or
erase a volume that contains another case, and the erasure receipt stays visible
after the catalogue refreshes. Standalone Host handles portable imports and storage
archives. Collected-file previews are read-only. Coverage reports now include disk
inventories and keep their source references when reopened. Older cases with Excel
sources can still be exported and restored from portable files.

## Investigate and report

Timeline distinguishes sources that share a file name, and grouped IOC results
stop at the last page. Cross-case action commands target the selected case and
action, even when a portable import reuses action identifiers. CSV exports follow
the active scope and filters and report incomplete cross-case reads.

Hayabusa findings, the attack graph and client reports use the last completed
result for each collection. Stopping or failing a new run preserves the previous
result and shows the job outcome. Graph badges open their own evidence links, and
the case library, name validation, palettes and clipboard controls reflect their
current state.

The desktop browser recipe includes import, evidence integrity, Driver and
multi-level grouping checks. [Qualification report and screenshots](https://github.com/23R0534ZXT/kogarasu/blob/v0.15.3/docs/validation/reports/20261130-release-audit/README.md)

# Kogarasu 0.15.2 — Evidence review and investigation follow-up

- Use **Go to…** in Analyses to jump to a result in the current sort and filters, or
  find an exact event identifier. Copy a link to a source record from the grid,
  timeline or search results. The link follows the record through layout changes.
- Open **Hypotheses…** in the investigation log to link observations that support
  or contradict a question, track remaining checks and record the verdict.
- Preview a client report with selected values masked or pseudonymized. Export the
  reviewed HTML or PDF while retaining original values in the case.
- Stop an Excel import before it joins the case. Resume a file or folder collection
  from Imports after restarting Host, with the original source still accessible.
- Choose a time zone for dates without an explicit offset. The timeline shows the
  original time and its interpreted UTC value.
- Use **Resume investigation** to open the last analysis, review open observations
  and inspect import diagnostics. Page through search matches for each analysis.

# Kogarasu 0.15.1 — Corrected project name

Kogarasu Host is the new spelling throughout the application, documentation and
GitHub repository. The Host and case-driver images use the same spelling.

Existing case folders, plug-in volumes and saved sessions remain compatible.
Use the same mounts when recreating an existing deployment. The previous image
names remain available for older tags and update commands.
[Upgrade guide](https://github.com/23R0534ZXT/kogarasu/blob/v0.15.1/deploy/host/README.md#upgrading-from-kagarasu)

# Kagarasu 0.15.0 — Investigation workspace and evidence handling

## Work in the case library

Open or create a case directly from the start screen. The tab strip now follows the investigation
from Cases and Imports through analysis, detection and follow-up. Import and refresh commands
keep a single place in the toolbar. The library supports keyboard
navigation between cases. History, portable export and case management actions use
the selected case. Filtering a selection out of the list clears its actions.

## Review the evidence

The workspace retains the compact Fusion grid and adds a branded menu bar, a quieter
start screen and clearer control states in the light and dark palettes. The command
palette groups duplicate entry points under a single result. Search by action or
shortcut, choose with the arrow keys and press Enter to run it.

Row marks and bookmarks stay distinguishable. Sort controls expose their direction to
keyboard and screen-reader users. Source filters in the UTC timeline can be reset
without losing the confirmation message.

## Resume and report

Saving a session captures the active analysis, filters and column layout. Reopening
it restores registered analyses, including closed tabs, and identifies missing ones.
Bookmarks written while switching analyses stay attached to their original case.

Investigation and client PDFs now download with their correct media type and report
title. The generated follow-up workbook prints one page wide per sheet and repeats
the heading row. User-provided Office templates retain their page setup.

## Import and deployment

Folder uploads preserve independent acquisitions, including repeat imports with
identical relative paths. Disk previews identify the selected file and show binary
samples with offsets and a printable character column. The release banner offers
the image pull command so operators can reuse their deployment settings when
recreating the service. The per-case driver checks container ownership against its
deployment and mounted case directory before reconciling containers.

The README includes a first investigation with a sample CSV and expected results.
See the [GUI qualification report](https://github.com/23R0534ZXT/kogarasu/blob/v0.15.0/docs/validation/reports/20261127-host-0150/README.md)
for tested workflows, screenshots and coverage limits.

# Kagarasu 0.14.0 — Source-aware artifact review

## Review artifact grids

- See the source file and reader for each row. Right-click a merged analysis in the artifact
  tree to list its collected files and focus the grid on one file.
- Open **RECmd…** to group registry findings by category, rule and hive, review one collected
  file, or filter results with checkboxes. Row details show the source hive and the batch
  name when it can be identified.
- Save column arrangements by artifact family. Hide empty fields, restore selected columns
  and use each header's value checklist to filter by exact values. Continuous scrolling keeps
  a bounded window of rows in the browser.

## Search, correlate and track

- Run searches from **Analyses** over the current grid or case. The single-container deployment
  also searches across cases. Results show the matching fields and open the source records.
- Use **Back** to restore the previous workspace view. Drill through nested groups and return
  to the parent in analysis grids, Timeline, Hayabusa findings and IOC matches.
- Read the timeline on a UTC axis with an interactive source legend. Shortcut details
  explain the dates of the LNK file and the target metadata it contains. Choose the date
  column for the timeline from the record.
- Cycle through customizable row marks and inspect marked records and saved observation tags
  in the Attack graph. Row marks follow their source records through layout changes and portable
  case export and import.

# Kagarasu 0.13.0 — Desktop appearance restored in Host

- Restored the Kagarasu Desktop Fusion palette, compact controls, classic tabs and
  neutral import button in Host.
- Kept keyboard navigation, dialog accessibility and wrapping status messages.
  The toolbar wraps on narrow windows to keep case commands visible.
- Merged the original README tables and deployment guide with the current
  import, E01 and Office export documentation.
- Updated the one-line Docker quick start to pull the current stable image from
  `ghcr.io/23r0534zxt/kagarasu:latest`.

# Kagarasu 0.10.2 — import controls, case storage and workspace navigation

## Import evidence

- Import files, parse folders and analyse a mounted volume or disk image from one entry point.
  The disk analysis dialog also opens the read-only image explorer.
- Choose the number of workers for a folder or disk analysis. Host recommends a setting and
  sets the upper limit using the CPU and memory available to the container. The setting applies
  to the current job.
- Check available case storage and recommended free space before importing a folder or disk.
  The browser folder estimate includes room for its staging copy. Disk image estimates use
  logical size when available. On VMware, check the guest volume and the physical host or
  datastore separately. See [storage planning](https://github.com/23R0534ZXT/kogarasu/blob/v0.10.2/deploy/host/README.md#storage-for-imports).

## Case erasure

**Quick erase** deletes the case files without overwriting them and writes deletion-only
records in HTML and Word outside the case. The existing overwrite modes still verify the last
pass before deletion. Guest filesystem space and physical VMDK size are managed separately.
See [erasure limits](https://github.com/23R0534ZXT/kogarasu/blob/v0.10.2/docs/host/STATUS.md).

## Workspace navigation

- Find **Import evidence** in the case toolbar and identify the active workspace view at a
  glance. Controls have stronger contrast, and long status messages and errors wrap.
- Use Tab to reach case commands. On the workspace tabs, use the arrow keys to move
  focus and Enter or Space to select a view.
- Screen readers announce workspace status changes and dialog titles. Opening a dialog
  moves focus into it. Closing it returns focus to the originating command.

# Kagarasu 0.10.1 — investigation workflow and disk explorer

- Accelerate large collections with automatic file workers and a single automatic-profile
  save. The import progress shows finalization until the case is ready.
- Build a case chronology from tags and bookmarks, record false positives and export a
  six-sheet tracking workbook or editable investigation report.
- Draft an incident intake form and produce an editable Word certificate alongside the
  verified HTML case-erasure record. Mount private Office templates to reuse their styles.
- Hunt or declare an IP from a source cell. Review its origin and correlate compatible
  process creation, network and file creation records with links to the source rows.
- Navigate split E01 or raw disk images read-only, preview files and collect SHA-256-verified
  copies. Browse and collect the accessible NTFS `$Extend/$UsnJrnl:$J` stream.
- Track actions across cases for the same client and optionally request draft rewriting
  from a privately configured inference service.

The correlation view uses explicit process identity on the same host and exposes a scan
limit. The NTFS qualification verifies extraction of a synthetic file-creation journal record and preserves the original image. See [the qualification report](../validation/reports/20261127-host-0101/README.md).

# Kagarasu 0.10.0 — reliable combined grids and a qualified Host workspace

This Host release brings together the continued GUI review and qualification against a real
forensic collection. It retains Kagarasu's dense desktop workspace while improving navigation,
wide-grid responsiveness and the reliability of investigation results.

## Analysis grids and navigation

- One combined grid now retains all original fields, including collections with thousands of
  distinct columns. Sparse storage and visible-column loading avoid materializing empty cells.
- Switch between file, artifact-family and combined layouts without reimporting the evidence.
  Row and cell notes follow their source records, including repeated layout changes.
- Supporting files are collapsed by default, source names are clearer and redundant tree
  levels are removed. The column manager supports search and navigation through wide schemas.
- Continuous horizontal scrolling and desktop resizing keep the viewport populated. Sorting,
  filters and asynchronous details cannot leave stale selections or duplicate requests behind.
- Fixed analysis-count ceilings are removed across import, case persistence and investigation
  tools. Resource budgets and atomic writes remain in place.

## Imports, timeline and investigation workflows

- SQLite readers use writable per-invocation work directories. Generic SQLite reads preserve
  committed WAL records through private working copies and correctly escape source paths.
- Windows registry companion files are recognized despite filename casing differences on Linux.
- Imports distinguish complete, partial, unread and companion outcomes. Readers producing no
  output terminate explicitly, and legacy diagnostics no longer remain falsely “running”.
- Timeline controls distinguish duration filters from interval selection, use less toolbar space
  and preserve zoom and source selections. Late responses cannot replace a newer selection.
- Combined timelines and IOC result dates default to the common source clock; explicit analyst
  choices take priority. A misleading Timestamp field from an unrelated file is not selected.
- Wide CSV/Excel exports, reports, empty-column scans and source-row details use bounded reads.
  Long export options use JSON requests instead of exceeding URL limits.
- Layout changes and case access are coordinated; cancelled jobs, failed exports and report
  options have clearer outcomes and regression coverage.

## Qualification

The real Docker GUI import produced **1,386,061 rows from 1,478 source analyses**:
1,478 file grids, 56 family grids, or **one combined grid with 12,559 data columns**.
All layouts retained the same row total. The review compared **66,308 original values**,
independently counted **118,636 active EVTX events**, checked filtered CSV/Excel outputs,
controlled IOC matches and **139,138 events dated by the common timeline clock**.
Notes and case data persisted after container recreation. Desktop captures include 1920×1080
and a resize to 2560×1440.

The broad engine/API run passed **1,342 tests with 23 skipped**. Subsequent focused runs cover
reader diagnostics, timeline/IOC dates and the final Docker viewport regressions. These runs
overlap and are not summed. The [qualification report](../validation/reports/20261127-host-gui/REAL_COLLECTION.md)
and preceding reports document the scope and remaining limits.

Layout rebuilding can take several minutes on large collections. A dated event count depends
on the chosen clock; undated records remain available. Private evidence, screenshots and exports
are excluded from this public release. The Windows Desktop remains frozen at 0.7.9.

# Kagarasu 0.9.4 — the import says which family it is merging

During the layout step of a big import, the bar stayed on "99 % · 1236/1236" while the record counters
started again for each family, which looked like a loop. The progress now names the family being merged
("[3/40] Registre — Disk import · 5,247 records written…") and counts families (3/40) instead of files read,
so a slow family is visible as such. Nothing else changes in how a collection is read.

---

# Kagarasu 0.9.3 — the SRUM tables read like SrumECmd's

On Linux, where SrumECmd cannot run, the native reader now writes the providers SrumECmd also writes
(network usage, network connections, push notifications, application resource use, energy usage) with
SrumECmd's columns, in its order and under its names — `Id`, `Timestamp`, `ExeInfo`, `Sid`,
`BytesReceived`… — so the same profiles, dates, colours and searches apply whichever reader produced the
table. What the database cannot say stays empty rather than guessed: the user name behind a SID (it is in
the SOFTWARE hive; the well-known SIDs are named), the description and timestamp of an executable, the
network profile name. The other tables keep the database's own columns.

A collection of more than 1000 files in "one grid per file" no longer stalls at 99 % in one huge merged
table: files with exactly the same columns are merged into one grid (1245 files of 300 shapes make 300
grids, no row lost, no wider table); only when there are still too many shapes does it group by artifact
family, then into one grid.

"One grid per artifact family" no longer stalls at 99 % either: a family whose merged table would pass
3000 columns is laid out as one grid per shape (files with exactly the same columns), and the import says so.

The layout step is faster: it no longer opens each analysis twice (1245 files: 121 s to 80 s).

The timeline no longer shows an older state when two reads overlap: only the latest read paints.

---

# Kagarasu 0.9.2 — a wide import no longer spins, and the disk is checked first

A collection organised by artifact (or combined) merges the analyses of a family into one table; with
a thousand files of different shapes that table has thousands of columns. The reader ran out of its
memory budget on it and fell back to inserting row by row, which took hours and showed "Disk import ·
N records written…" at 99 %, going nowhere. The wide file is now read natively with the room its
columns need (one thread, a budget that follows the width, never more than three times the configured
one), in seconds. The layout step also says how far it is, and a stop is honoured between analyses.

More than 1000 grids no longer end with an empty Analyses tab: "one grid per file" on 1400 files read
everything and then the case refused the 1000+ grids. The collection is now laid out by artifact family
from the grids it already wrote (nothing is read again), the import says so, and the layout selector in
the toolbar changes the layout of what is already imported — per file, per family, or one grid.

Two safeguards come with it. The disk is checked before an import starts — the source's size against
the free space where the case lives — and an import that cannot fit is refused with the figures instead
of dying at 80 %. And an import cut short (disk full, crash) keeps what it had written: those analyses
are in the case and the message says why the rest is not, or says that nothing was imported.

---

# Kagarasu 0.9.1 — the visible name is Kagarasu everywhere

The README, the Host's pages and its messages now say Kagarasu. The frozen Desktop edition, the
Python package and the technical column/header names keep the old name.

---

# Kagarasu 0.9.0 — renamed to Kagarasu, and the Host groups like the desktop

The repository and its container images are now Kagarasu: `23R0534ZXT/kagarasu`,
`ghcr.io/23r0534zxt/kagarasu`, `-host`, `-driver`. The product is still Fireblade; the install line
is `docker run -p 8080:8080 ghcr.io/23r0534zxt/kagarasu`, and the old image names are no longer
updated. Living docs and scripts point at the new name; historical reports keep their links, which
GitHub redirects.

The Host's grouping is rebuilt on the desktop's model: drag a header onto the bar to add a level,
each level is a numbered chip with its own ×, a separator inserts a level between two others, and
several levels nest and drill down. Double-click the grip between two columns to fit the column to
its content.

---

# Fireblade 0.8.8 — the Host replays the desktop, command by command

The same commands were run on the desktop window and on the Host, on the same tables, and what differed is
fixed: sorts compare as text, numbers or dates; the export is the desktop's export (visible columns, group counts,
bookmarks with their notes); group footers and totals; the IOC hunt is the core's own (normalised indicators,
counters, source dates, excerpts, pages, Interrupt, replay of saved hunts); the timeline's exact value, bookmarks
and presets; the report's options (filters, selection, chart, limit, coverage); client and mission; the
preferences (date format, details and tree position, copy on right-click, default pinning, resources); column
order and width; the rest of the colour rule; the Artifacts tree by collection and family. Filtering on a cell
appends, as the desktop does. All 126 commands of the desktop menus are mapped to the Host or to the reason a
browser has none.

---

# Fireblade 0.8.7 — the Host, walked end to end with its real readers

The Host was driven in a browser from case creation to erasure, on a Windows 11 collection (496 files,
482 analyses, 613 Hayabusa alerts) with the .NET readers and Hayabusa installed, and on Linux logs, the
raw reference pack and disk images. What that found is fixed.

- **The attack graph places techniques on the kill chain**: Hayabusa 4 writes tactics in short form and
  none was recognised.
- **A usable PDF**: bold headings, real table columns, repeated headers, page numbers; the client report
  names each analysis by its file, not by a path on the server.
- **A portable case keeps the names of its files** (they became `0000.pf`, `0003.db`…), and downloads
  under the case's name. A new case opens at once.
- **Large cases stay usable**: the timeline no longer lets hundreds of date selectors push the chart off
  screen, a global search is a job with progress and a Stop, and a folder import counts every file.
- **Honest results**: an IOC line the parser rejects is "not searched", with its reason; the hunt covers
  the whole case by default; coverage findings, history entries and analyses carry readable names.
- English throughout, including the disk walk; plus the smaller fixes listed in the changelog.

---

# Fireblade 0.8.6 — the attack graph proves what it shows

Every card and link of the attack graph opens its evidence: what it represents, how Fireblade got it,
and the exact lines of the alert analysis it rests on. The cell right-click menu now has the desktop's
notes, "search every analysis" and "correlate"; the text filter expression and Reset the view are
there; filtering on a cell appends as the desktop does (found by replaying commands on the desktop
window and on the Host, row for row). CatScale family names and engine reasons are English everywhere.

---

# Fireblade 0.8.5 — nothing a collection holds is left unread

A collection from an offline collector (2 600 files: process binaries, browser profiles, command
outputs) left 1 900 of them "not read". Every file no dedicated reader owns is now read as what it is
— SQLite tables, Firefox JSON, JSON, text lines — and the binaries are listed in one Files inventory
(size, dates, SHA-256, PE header). The desktop edition is unchanged.

---

# Fireblade 0.8.4 — every control judged by its effect

See the changelog for the list; the short version: colour rules paint every row with the core's own
comparisons, the findings table has Show and Mark again, a stopped import says so, SRUM and Shellbags
are read on Linux, the derived-column window reads its zone, and each column filter has a comparison
icon. The real image is now driven in a real browser in CI.

---

# Fireblade 0.8.3 — importing a file works in the container

Found by running the published 0.8.2 images with a real browser, on real Docker, with the recette's
own test pack. Two of the findings made the Host unusable for its main job.

## Fixed

- **A file chosen in the Import dialog could not be imported** (0.8.2 and earlier, in the image).
  The service runs as an unprivileged user but kept `HOME=/root`, so everything the core keeps in
  the user's profile pointed at `/root/AppData`, which that user cannot read: previewing any file
  answered `Permission denied`. The same cause made the Profiles and plugins window, the profile
  detection and the Preferences answer 500. The image now keeps that folder inside the plugins
  volume, a host that keeps its plugins elsewhere says so (`FIREBLADE_PLUGINS`) so the profiles it
  detects are the plugins it lists, and the core no longer fails on a profile folder it cannot enter.
- **Two dozen tabs called `WebCacheV01.dat`, fifteen called `SYSTEM`.** A reader that writes several
  tables from one file named each after the file. The tree now says which table is which, from the
  name the reader gave it (`SYSTEM — AppCompat`, `CarsDB.db — Cars_Companies`, `WebCacheV01.dat —
  History`), and numbers any twin that is left.
- **The tab the analyst chose could be taken back.** On a slow first start (a case container
  starting) the page switched to its first tab when the case list arrived, after the analyst had
  already clicked another.
- The browser asked for `/favicon.ico` and got a 404; it now has an icon.

## Recette

- A new scenario goes in through the analyst's own door: a file previewed and imported through the
  upload routes. It fails on the 0.8.2 image and passes on this one. The other scenarios import a
  folder by path, which is why nothing had caught this.
- Run against the published 0.8.2 images with real Docker: 13/13 EVTX events, 1612/1612 WebCache
  rows, the CatScale families, the volume and the exports, as in CI.

# Fireblade 0.8.2 — the Host, checked in a real browser

Each change below was found by driving the Host with a real mouse in a real browser, on a case
of Linux logs, or by running its images in CI, and comes with the test that would have caught it.

## The per-case driver image starts again

- **The published driver image could not start**, from 0.8.1 on: it copied one file of the web
  package, and 0.8.1 made that file import the update check, so it died with
  `No module named 'fireblade.web.updates'`. Nothing noticed, because the tests import the sources
  and not the image. The Dockerfile copies what the driver imports, a test builds the file tree its
  `COPY` lines build and starts the driver in it, and the CI starts the real image.

## Commands that did not work, and now do

- **No menu command ran when clicked.** The page closed every menu on mouse-down, so the item
  was gone before the click reached it; only a script calling `click()` worked. Presses inside a
  menu now reach their item, and the menu closes once the command is chosen.
- **Save case** answered "A name is required": it ran the handler of the new-case dialog, and
  the dialog rewrote the label of the menu entry it shared an action with. They are two commands
  now. Save case writes the session again, which leaves a recovery point in History, and says how
  many are kept.
- **Export the portable case** failed as soon as an analysis had been looked at, with
  "Can't open a connection to same database file with a different configuration". The grid's
  connection is released first. The case now makes the trip (export, download, import as a new
  case) with its analyses and its bookmarks.
- **Analysis > Detection rules…** opened the colour-rule editor; it opens the Hayabusa rules.
- **Choosing "third-party" as an action's owner** was refused by the core ("Action owner must be
  one of…"); the owner list now speaks the core's vocabulary, and vendor and unassigned are in it.
- **Group by this column** on the row menu answered with a 500 and a stack trace (a group key was
  sent where a row id belongs). A missing or null number is now a 400 with a sentence.
- **Reports** were opened with `window.open` after a long wait, which a browser takes for a
  pop-up, and which pointed outside the case's prefix behind the per-case driver. The dialog
  comes back with the result as links that carry the prefix, and says when nothing was selected.
- **An empty attack graph** was an HTTP 400 and a red status line; it is an empty graph with what
  to do next. Only exporting one is refused.

## Windows and panes

- Every dialog is moved by its title bar and resized from its corner, and always stays inside
  the page, including a dialog that fills in after it opens (the preferences used to push their
  Close button below the screen).
- The artifact tree and the row details are resized from splitters; a double click resets them.
  Geometry is kept across reloads.

## One command, one name

- Import evidence and Import a file opened the same dialog; Parse a folder was that dialog with a
  preset; Text expression and the AND / OR / NOT editor opened the same window; Save the view and
  Load a view the same list; Open an analysis sat in two menus. Each is one command under one name.
  The toolbar offers Analyze a disk, as the Desktop's does.
- The menus announced a dozen shortcuts and the page bound three, one of them to two commands.
  It binds the ones a page may own — Ctrl+O, Ctrl+Shift+I, Ctrl+S, Ctrl+F, Ctrl+K, Ctrl+Shift+E,
  Ctrl+C on a selection, F1 — and announces only those.
- The detection tab is no longer named after an assistant the Host does not have.

## English everywhere

- The client report, the investigation report and the destruction certificate were handed out
  with a French body under an English title. They are English, through one door
  (`web/english.py`): sentences are translated, values inside them are kept, and nothing inside
  `<pre>`, `<code>` or free text in a table is rewritten — that is where the evidence is.
- The coverage diagnostics and their exports, the progress of long commands and every HTTP
  refusal are English; 240 refusals of the core's parsers, importers and case files were
  translated, and a test fails on any new one that is not.
- The columns a Fireblade reader generates (the Linux logs) read in English on screen, in dialogs
  and in the CSV export. The headers of a file the analyst brought are never touched.
  Expressions and derived columns accept the names on screen.

## Linux logs

- nginx and Apache dates (`01/Nov/2026:10:00:00 +0200`) carry their offset and are normalised to
  UTC; a whole access log read "0 dated" on the timeline before. A date with no offset or no year
  is still never guessed.
- A case written on Windows records `C:\…` paths; read in the Linux container, they showed in full
  as labels and in the reports. They are read the same on both.

## Recette

- `scripts/recette/host_recette.py` puts a pack of known content through the real image, one source
  at a time, and compares: every file accounted for, nothing in error, and the counts the pack
  states. First measurements on the image with its .NET readers: **13 EVTX events read, 13
  expected; 1 612 WebCache rows read, 1 612 expected**; Shellbags are a documented limit of the
  Linux edition. `docs/host/RECETTE.md` says what each level of testing proves and what is missing.
- Its first run found that importing a CatScale folder and its archive together reads every row
  twice, and that the analyses organised into families were named in French; they read in English.

## Tests

- `tests/web/test_browser*.py` drive the client with a real mouse: every menu command and
  shortcut, every dialog's buttons kept on screen, the windows and splitters, the grid, views,
  colour rules, derived columns, search, the indicator hunt, the timeline, actions, reports,
  export, the portable round trip, a case from creation to erasure, and the page behind the
  per-case driver. They are skipped without Playwright and a Chromium.
- The suite no longer depends on a system `dotnet`.

## Updates

- The update band offers one line a shell can run — pull the new image, remove the old container,
  start it again with the README's options — instead of a bare `docker pull` and a sentence.
- `FIREBLADE_UPDATE_CHECK=off` switches the check for a newer release off: the container then
  makes no outbound request at all. The documentation no longer says the Host talks to no outside
  service, which the check made untrue.

## Repository

- The code base is formatted (`ruff format`, syntax tree verified identical) and `ruff check`
  enforces pycodestyle, pyflakes, import order, upgrades and the bugbear checks; the frozen
  Desktop's code is exempted where listed in `pyproject.toml`.
- A Linux workflow checks the Host on every pull request and push: formatting, lint, the suite with
  its real-browser tests, the case and driver images, and the recette. The Windows workflow, for
  the frozen Desktop, runs by hand only.
- `SECURITY.md`, `CODEOWNERS`, `CONTRIBUTING.md` in English, `CHANGELOG.md`, a pull request
  template, `.editorconfig`, a `pre-commit` configuration; Dependabot also watches the Docker bases.
- The `web` extra carries `httpx` and `python-multipart`; a `browser` extra names Playwright.

## Documentation

- A new README, with the Host started by one line; the "beta of a beta" wording is replaced by `docs/host/STATUS.md`, which says what
  is verified and how, and what cannot be relied on (no access control; software erasure is not a
  physical guarantee on SSDs).

# Fireblade 0.8.1 — an update that reaches the cases

## Upgrading is a pull and a restart

- The driver compares the image id of every case container with the image it is configured
  with. A container built from another image is stopped, removed and rebuilt on the next
  open, and the stale ones are swept when the driver starts — the volume keeps the case, and
  nothing is migrated.
- `--image` now defaults to the published case image, and the compose passes it: a driver
  deployment no longer needs a locally built `fireblade:host` under another name.
- `deploy/host/README.md` gains the upgrade recipe: pull both tags, recreate the driver with
  the same `--image` tag, open the cases.

## A collection can be sent as a folder

- **Import a folder…** (Case menu, `Ctrl+Shift+I`): the browser hands over a directory, every
  file keeps its relative path under the case's `evidence/`, and the folder is then previewed
  and imported exactly as a folder on the server. A collection is a tree — the readers look
  for what its subfolders hold — and until now only single files could cross the browser.

## The certificate goes where the analyst says

- The erase dialog asks for the folder the certificate is written to, outside the case, with
  the service's own default filled in. A document nobody can find was not written.
- Under the driver, the folder is the one mounted from the host: the dialog shows it and
  says it cannot be moved from there, since a path typed in a case would point inside the
  container.

## The client says when a newer release exists

- A band across the window, at most one per version: the release you run, the one available
  and the command to paste, with a Copy and the release notes. Dismissing it is remembered.
- The check is cached for six hours and a failed request is reported as a failure, never as
  "up to date"; `/api/version` carries the answer and `/health` repeats it.
- Nothing updates itself. Watchtower does, from the labels it already knows, and the driver
  rebuilds the case containers from the new image on the next open.

## Verified on this machine

- A driver started on a locally built case image, then restarted on the published one: at
  start-up the stale case container was removed, the case folder untouched, and opening the
  case rebuilt the container from the new image.

# Fireblade 0.8.0 — one container per case

## The Host gives each case its own container

- Opening a case creates a container that mounts that case's volume and nothing else: the
  case, its exports, its archives and its certificate annexes live in one folder, and the
  container sees no other case. A small driver — its own image, no Qt, no .NET, no readers —
  lists the cases, creates them, opens them and proxies `/case/<id>/` to the right container.
- The client knows the prefix: every path it asks for goes through one function, so a case
  served under `/case/<id>/` works exactly as before. With no prefix the single-container
  Host behaves unchanged.
- The number of running containers is capped (`--max-open`, three by default): the least
  recently used one is stopped, not destroyed, so reopening it is instant.
- A container whose case is gone is removed when the driver starts; a folder that is not a
  case is reported on the page and never deleted.

## Erasing a case erases everything it left behind

- Destroying a case now also destroys what it left outside its folder: the portable packages
  in `exports/`, the archives, and the annex holding the certificate's photos. The dialog says
  how many files that is before the analyst commits, and the result counts them.
- The certificate still carries its photos: they are read before the annex is destroyed, so
  the annex disappears and the document keeps its evidence.
- In the Host client, a case is **erased**, not archived: one button, one verb. The duplicate
  menu entries ("Destroy the evidence", "Delete the case") are one entry again.

## A fresh Host starts on a folder it can write

- Mounting a cases folder from the host hands the container a directory owned by whoever
  created it — usually root — while the service runs as uid 10001, so "New case" failed
  with `Permission denied`. The image now takes ownership of `/data/cases` and
  `/data/plugins` once at startup, then drops to 10001 before the service starts.

## Verified on this machine

- Two cases opened at once: two containers, each serving its own case only, no mixing.
- Erasing one of them, three DoD passes: its container, volume, folder, portable package and
  archive gone, the certificate written outside at `/srv/fbcertificates`, the other case still
  open in its container and still readable.
- The one-container Host, reinstalled from the same tree, still serves its nine cases.

# Fireblade 0.7.9 — deleting a case, and imports that say what they did

## Deleting a case destroys it, not just its tabs

- File menu, "Delete the case…": the analyst picks three or seven DoD 5220.22-M passes, names
  an operator and a witness, says where the certificate goes, and types the case name to arm
  the run. Fireblade then overwrites **every file the case holds** — copied evidence, analyses,
  tracking, sessions, register history — verifies the last pass, deletes the files, removes the
  folders and finally the case folder itself.
- The certificate cannot live inside the case, since that folder is what disappears: the dialog
  asks for a destination outside and refuses one inside, and the PDF/HTML is written before the
  folder is removed.
- A file that cannot be deleted keeps the case folder: nothing is left half-gone without a
  trace, and the dialog says how many files survived and why.
- The certificate stays readable when a case holds dozens of files: the summary table lists
  file, size and verdict on one line each, and the full path, the timing and both SHA-256
  values go to an appendix written as paragraphs, which no longer breaks a row across pages.

## An import that names what it did, per artefact

- A log with no event is no longer imported as an empty grid: EvtxECmd's header-only CSV is
  recognised, the entry says "Empty log: no entry", and the history shows it as not imported.
- A file carrying the `.evtx` extension without the format signature says "Unreadable EVTX: no
  signature" instead of passing for an empty log.
- A parser that dies after writing part of its CSV keeps what it wrote: the row is marked
  "complete with warnings" with the parser's own message, instead of losing the whole file.

## Verified on this machine

- Real logs: `Security.evtx` (30 749 events) and `Windows PowerShell.evtx` imported and
  readable; `HardwareEvents.evtx` named empty; a fake `.evtx` named unreadable.
- Three families in one import: two Prefetch, two shortcuts and one event log — 7 analyses,
  30 753 rows, no file left unsupported.
- The case destruction ran on a test case: every file overwritten and removed, the folder gone,
  the certificate written outside.

# Fireblade 0.7.8 — the import in full, and rules you can change

## An import history, file by file

- The Imports panel gains "History…": every file of the import with its state — imported,
  duplicate, not imported — its reader, and the reason when there is one. The list filters
  to imported, not imported or duplicates, and each row can be ticked.
- Ticked files can be retried with another reader, which is the answer to "these EVTX were
  not imported": the reason is written next to each one, and another attempt is one click.
- A row whose file resembles another (same name, same size, different content) says so: the
  two are distinct evidence, and both are imported.

## Duplicates are content, never resemblance

- Two files are a duplicate only when their SHA-256 matches: the same bytes, read once. A
  file that merely looks like another keeps its place in the case, and the history names the
  file it resembles instead of hiding it.

## Hayabusa rules you can read, adjust and switch off

- The Hayabusa panel gains "Detection rules…": the rules of the pack, searchable, with their
  title, level and state; the selected rule opens as text, and saving validates that it still
  carries what Hayabusa needs (title, logsource, detection).
- A saved rule is an override in your own rules folder — the delivered pack is never
  written. A rule can be switched off without deleting anything, and restored to the pack's
  version in one click.
- The next analysis runs on a merged folder: the pack's rules, minus the ones switched off,
  plus your overrides, linked so the cost is nil.

# Fireblade 0.7.7 — "what launched this?", a filter operator, and names that say something

(shipped inside 0.7.8; no 0.7.7 archive was published)

## From a row to what started the process

- Right-clicking a row that carries a process — a PowerShell script block, a Sysmon image, a
  4688 new process — offers "What launched powershell.exe?". The timeline opens with that
  process searched across **every analysis of the case**, narrowed to half an hour before the
  event and two minutes after it, and the line under the results says what was searched, on
  which host and around which instant.
- Nothing is concluded for the analyst: the rows the artefacts recorded come back, with the
  parent process columns they carry, and the reading stays theirs.
- The anchor is read the way a practitioner reads a row: by column name (Image, NewProcessName,
  ScriptBlockText, CommandLine…) and, when there is none, by what the value looks like.

## A filter operator under every column

- The box under a column header now starts with a glyph (∈, =, ≠, ^, $, .*, >, ≤…): clicking it
  offers the whole operator list — contains, does not contain, exact, starts, ends, regex,
  empty, numeric and date comparisons, named expression. The filter is applied with the operator
  chosen, without leaving the grid.

## Artefact names instead of parser file names

- A parser CSV is named by what it holds: `amcache.csv` reads "Amcache", an EvtxECmd export
  reads "Event logs", and a bare `export.csv` takes its family or its folder instead of its
  own meaningless name. The file stem stays when it adds something.

## Verified

- Real window, four analyses: the pivot from a 4104 row found two events across the case,
  including the Sysmon process-creation row that carried the same command line, and the
  window line named the host and the instant.
- The operator glyph applied an exact filter (`=`) instead of the implicit "contains".
- The tree showed "Amcache" and "PowerShell" where it used to show `amcache.csv` and a bare
  file name, and no longer showed `export.csv`.

# Fireblade 0.7.6 — a closed tab keeps its analysis, a column hides with a cross, and the graph leaves as an ATT&CK layer

## Closing a grid no longer loses the file

- Closing a tab used to remove the analysis from the navigation tree, so the only way back
  was to import the folder again. Closing now closes the tab and nothing else: the analysis
  stays in the case, listed in the tree, greyed out and marked "closed tab".
- Double-clicking it brings the tab back with its saved view, columns and filters. The
  Ctrl+Shift+T shortcut, which reopened the last closed tab, takes the same path.
- The case remembers what was closed: switching cases or restarting keeps the analysis in
  the tree. A case whose every tab is closed is still a case, not an empty window.

## A cross on every column header

- Each column header carries a small cross on its right: it hides that column, exactly as
  the column manager does. It is not drawn on a column too narrow to hold it.

## Verified

- Three files imported as three tabs; one closed by hand: two tabs left, the third listed in
  the tree with its "closed tab" mark; double-clicking it restored the third tab.
- The cross of the `EventId` header hid that column on the real window, and the other
  headers kept theirs.
- Sessions written before this version still open, and a session holding only closed
  analyses is accepted.

## The attack graph as a MITRE ATT&CK Navigator layer

- The graph tab now exports the case as a Navigator layer (`.json`), the format the official
  ATT&CK Navigator opens. Each technique the findings declare becomes an entry: its
  identifier, the tactic the rule named, the hosts an alert attributed it to, and a score
  equal to the number of those hosts — so the colour says how widely a technique spread.
- Nothing invented: a node without an ATT&CK identifier (`Txxxx` or `Txxxx.yyy`) is never
  written, and a graph without techniques says so instead of producing an empty file.
- The case name travels in the layer metadata, so two layers opened side by side stay
  distinguishable.

# Fireblade 0.7.4 — the import says where it stands

An import of a hundred and nineteen files gave nothing to watch for twenty minutes: rows
appeared one grid at a time, and with a merged layout nothing appeared at all until the
end. The window looked asleep while it was working.

## A percentage, and what it counts

- The Imports panel now carries a bar and one line: files done out of the total, the file
  being read, the rows a parser reported, the estimated time left, and the percentage.
- Files are weighted by their size, not their number: a 4 GB image counts far more than a
  2 KB text file, so the percentage follows the reading and not the file count.
- The file in progress adds a partial share, estimated from the speed of the files already
  finished, and is never counted as complete before it is. The bar stops at 99 % until the
  last analysis is published — it does not sit at 100 % while the merge is still running.
- During the family merge the line names the step ("Merging the artifact families") and the
  percentage stays where the reading left it instead of jumping to the end.
- A cancelled import stops where it really stopped, and the line disappears once the report
  is complete.

## Verified

- Forty files read on the real window: 0 % → 7,5 → 18 → … → 98 → 99 (merge) → 100, thirteen
  samples, the file being read named at every step, and the merged grid alone at the end.
- The line is shown while the import runs and hidden when it is over, including after a
  cancel; rows are only displayed when a parser actually counted them.

# Fireblade 0.7.3 — one grid per artifact family, and it is what you get

Choosing "by artifact" on a real collection left the per-file grids on screen: 128 EVTX
files were still 128 tabs, and the merged grid was nowhere. The folder had been read
progressively — every file published its own analysis as it finished — and the merged
results were added on top of them instead of replacing them. An analyst who asked for one
grid got a hundred and twenty-eight, which is the opposite of the point.

## Three layouts, named by what you get

- **One grid per file** — results appear as the folder is parsed. Each source keeps its own
  grid; the window stays usable during a long parse.
- **One grid per artifact family** — recommended, and the default. All EVTX in one grid, all
  MFT in another, all Amcache in another. The source file is kept as a column, so no
  provenance is lost, and the parse finishes before the grids open.
- **One grid for everything** — a single grid holding every artifact, grouped by family. The
  grouping is fixed: it cannot be removed, and the columns of all sources are merged.

The progressive checkbox is gone: it was a second decision hidden inside a layout. A layout
now says what happens, and the per-file behaviour belongs to the first one.

## What changed under it

- A merged layout now removes the per-file analyses it was built from, so the case holds the
  grids the analyst asked for and nothing else.
- A family that cannot be merged — out of memory on a very large merge — stays as its
  original analyses, and the reason is written in the Imports report instead of disappearing.

## Verified

- Three layouts on the real window, same folder of four sources: 4 grids, then 2 (all CSV in
  one), then 1 holding every row with its grouping.
- The 128-file case, at scale: 128 analyses of 20 000 rows merged into a single EVTX grid,
  2 560 000 rows, 353 MB, in 44 s, no memory failure.

# Fireblade 0.7.2 — the IOC hunt no longer freezes the window

- Starting a hunt built its reader — which opens every analysis of the case — on the
  interface thread. On a case with dozens of analyses the window stopped responding for
  minutes, before any progress could be shown, and the run looked like a hang. The reader
  is now built in the worker thread like the hunt itself; `launch()` returns at once, the
  button stays disabled while the hunt runs, and interrupting still reaches the reader.
- A test holds the rule: with a reader that takes 0.8 s to construct, `launch()` returns in
  under 0.4 s and the hunt still completes.

# Fireblade 0.7.1 — the assistant knows the whole case

0.7.0 gave the case a workspace, a graph, a report and a certificate. This patch fixes
what the first evening with a real multi-source case showed.

## The assistant no longer mistakes one analysis for the case

- When a case holds several analyses, the brief handed to the model names them — file and
  row count — and says that the rows it read come from the analysis open in the window. A
  question about `iis.log` while `hayabusa-alerts.csv` is on screen gets an answer that
  knows the other one exists, instead of a confident answer about the wrong source.

## A corrupt workspace is reported once, in the panel

- An unreadable `workspace.json` used to open an error dialog on every case switch. The
  tracking panel now keeps the message on its own status line, the rest of the window
  keeps working, and the file can be repaired or restored.

## The Linux stress benchmark checks what it reads again

- It hooked `csv.DictWriter` and looked for the old French row labels, while `linux_logs`
  writes through `csv.writer` with `Structured`/`Raw`. It validated nothing and its count
  stayed at zero, which turned the CI step red the first time the file was touched. It now
  validates every row: 1 GiB of records at 53 MiB/s, 1 024 records verified, 79 MB peak
  memory, and the persisted collection check passes.

## Release housekeeping

- An early archive published as "Fireblade 0.7.0 — archive (old numbering)" was renamed:
  its title blocked the real 0.7.0 through the release guard, which refuses a version whose
  name already exists.

# Fireblade 0.7.0 — the case becomes something you can hand over

The analysis was already readable. What an engagement needs next is the paperwork: who
owes which action, what the attack looked like, what the client receives, and what
happens to the evidence once the mission is over. This version adds those four surfaces
and stops treating every disk image as a raw file.

## Actions, indicators and machines, tracked in the case

- A new **Actions & suivi** tab holds the tracking table, with exactly the columns used on
  the client side: **Date · Priorité · État de l'action · Type d'action · Intervenant ·
  Détails**. A row is edited in place, closed with one click, reopened, or deleted.
- The table reads one case or **every case**, and the global view adds the Case and Client
  columns: one company with several machines, several companies in the same window, one
  list.
- The same tab records the **indicators** (normalised by the same code the IOC hunt uses)
  and the **machines and accounts** of the case. Indicators can be imported from a text,
  CSV or TSV list; duplicates are refused rather than silently merged.
- Everything is stored in `<case>/workspace.json` — atomic write, revision check, 8 MiB
  bound, strict validation. The portable-case archive already carries that file.
- **Exporter le suivi…** writes the visible table as a semicolon CSV with a BOM, which
  opens in Excel without an import step.

## The attack graph, tagged by the analyst

- A new **Attack graph** tab lays the case out along the kill chain: hosts on the left,
  techniques in the column of the tactic they declare, the indicator nodes beside them.
  It is built from the Hayabusa findings, the tracked indicators and the declared
  machines — nothing is inferred that the data does not say.
- A node is dragged, tagged with any label (the MITRE tactics are offered, a free label is
  accepted), and the tags are stored in the case. A rebuild keeps them, matched by node
  identifier, so a new Hayabusa run does not lose the work.
- The canvas is exported as PNG and embedded in the client report.

## A report for the client, not for the analyst

- **Fichier → Rapport client…** produces one document — HTML or PDF — with the cover and
  confidentiality line, the executive summary and severity counts, the scope and the
  machines, the evidence inventory with the SHA-256 taken at import, the timeline windows,
  the detailed findings, the attack graph, the tracked indicators, the action table, the
  destruction record, and the method and limits.
- A section with no data says so instead of disappearing: a report that omits the
  indicators looks like a report that found none.

## Destroying evidence, and proving it

- **Fichier → Détruire des preuves…** overwrites the selected files of the case with the
  **DoD 5220.22-M** scheme in **3 or 7 passes**, reads the file back to verify the last
  pass, then removes it. The scheme, the pass count, the operator, the witness and the
  reason are recorded.
- The **procès-verbal** (HTML and PDF) lists every file with its size, its SHA-256 before
  the first pass and the SHA-256 of the read-back, the state of each file, the signatures,
  and the photographic annex — the photos are copied into the case and fingerprinted, and
  a modified photo is left out of the document rather than silently included.
- The certificate states what such an overwrite can and cannot prove: logical blocks are
  rewritten, but flash wear levelling, copy-on-write filesystems and journals may keep
  physical copies. It is a record of the operation, not a NIST SP 800-88 certification.
- The case's own record — `case.json`, `workspace.json`, the session, the history — is
  never listed for destruction and is refused if a path points at it.

## Disk images: E01, and split sets

- An `.E01` segment is read through Dissect's EWF container; the fixture published by
  `dissect.evidence` is now part of the test data and is opened by the suite.
- A **split acquisition** (`E01`, `E02`, …) is collected in order and handed to Dissect as
  one disk. A missing segment is a refusal, not a shorter disk: reading only the first
  part would truncate the evidence silently.
- The "no filesystem" error now names the case it found — container recognised, no usable
  partition — instead of a generic failure.

## The assistant proposes the next question

- The assistant answers well when it is asked well, and a 2B model asked "what next"
  invents a priority. Three **guided questions** now sit under the question box, read from
  the case itself: the worst finding and its host, the benign explanation that would fit it,
  the busiest host, a lateral-movement question when more than one host is involved, the
  first tracked indicator, an open action's machine.
- A click only fills the box; nothing is sent until the analyst presses Ask. A case with no
  finding gets the three questions that make sense on an empty case.

## Log formats an incident actually hands over

- **IIS / W3C** logs are parsed with their `#Fields:` declaration: date, time, verb, URI,
  status, client address, user and agent become columns, and the four `#Software`/`#Version`
  comment lines are recorded as declarations instead of inflating the raw line count.
- **Windows Event Viewer CSV** keeps quoted commas, a BOM and CRLF; **AmcacheParser CSV**
  loses its BOM before the first header; **TSV** keeps its columns.
- **JSON Lines** (journald, Sysmon JSON) are recognised field by field, **PowerShell
  transcripts** in UTF-16 and **cp1252** logs keep their accents.
- An empty file is refused with a reason instead of becoming an empty analysis the case
  has to carry and every report has to skip.

## A portable case that carries what the case knows

- The portable archive now includes the workspace, the destruction records and the
  assistant conversations (`include_extra_files`). Before, a portable case reopened as an
  empty shell: the actions, the indicators and the conversations stayed on the machine.
- An imported case keeps those files under `case-extra/`, which is the archive's existing
  layout; the workspace and the destruction records are now read and written there, so the
  certificate's photographs still resolve after the move.
- Importing an indicator list writes the workspace once, not once per indicator: 3 000
  indicators in a single save.

## Measured strain

- A 512 MiB evidence file destroyed with the three-pass scheme: 13.2 s (three passes plus
  the read-back), certificate written.
- 800 findings over 120 hosts: 324 graph nodes, layout and SVG in 0.01 s.
- 300 findings in a client report: 0.1 MB of HTML, under a second.
- 2 000 actions and 5 000 indicators: a 2.85 MB workspace, saved in 0.31 s and loaded in
  0.08 s.

## What this version still does not claim

- The E01 fixture has no filesystem: the container is qualified, the reading of NTFS or
  FAT *inside* an E01 still needs an image acquired from a real medium.
- The 8B assistant model has still not been measured, for lack of a GPU here.
- On flash storage, overwriting is not physical sanitisation; the certificate says so.

# Fireblade 0.6.1 — the assistant works the case like an analyst

0.6.0 taught the assistant to read a case. This version teaches it a method: the same
first pass every time, then its own lookups, then an answer that separates what was seen
from what it deduces — and a conversation that belongs to the case instead of the window.

## A conversation the case keeps

- Every turn is written to `assistant/conversation-<date>.jsonl` **inside the case**, at
  the moment it happens. Close the window, reopen the case next week: the exchange is
  there, in the panel's conversation list, and the next question continues it.
- `New` starts a fresh thread without losing the previous one. A half-written answer
  costs one line, never the conversation.
- The list is read from the case folder, so a conversation can be replayed on another
  machine that has the case — nothing is stored in the application profile.

## A method, not a prompt

The assistant now follows a written method: turn the question into the decision it feeds;
keep observation and inference in different sentences; never read a timestamp alone; name
the benign explanation that fits the same rows; say what is missing and which artifact
would settle it. The answer starts with the verdict, then the evidence, then the
explanation it could not rule out, then one next check.

## It always looks first, then it digs

- **The first pass is not left to the model.** Every question reads the case the same way
  — what it contains, its detections, the minutes around the worst of them, and that same
  window in time order. A small model asked "what next" before it has seen the detections
  opens the wrong door.
- **Then it chooses up to two more lookups itself**, from a menu that now includes the
  moves an analyst actually makes: `around` (the minutes around a detection), `sequence`
  (the same window in order), `entity` (everything one host, account, path or binary
  touches), `rare` (the values that appear once, where hunting starts), `stats` (a column
  at a glance), `timeline` (where the activity sits).
- An empty lookup stops the digging instead of feeding the model a blank page.

## It analyses, it never acts

- Every lookup is a read. The lookup layer refuses any statement that is not a `SELECT`,
  a `PRAGMA` or a `DESCRIBE`, before it reaches DuckDB, and the method says it in the
  prompt: this assistant changes nothing in a case.
- Verified on the real window: the analysis file is byte-identical after a full
  question/answer/next-question cycle, SHA-256 compared before and after.

## What it still is

A local model, 2B or 4B by default. It reads, it correlates, it names its evidence and it
admits what it cannot settle — but a chain of five deductions is still an answer to check.
The method and the lookups are what make it useful; the model is the ceiling.
# Fireblade 0.6.0 — the assistant reads the case, and the dial answers the click

The local assistant was a single question about a single finding: forty rows in, a
JSON object out, no memory of what you asked before and no way to look anything up.
This version makes it a conversation, and it gives it the case.

## A conversation, not a form

- The question box is a **transcript**: your question, then the answer, then the next
  question with the previous exchange still in front of you.
- **Nothing needs to be selected.** Ask about the whole case — how many hosts, what
  happened around ten o'clock, which detections matter — and the assistant reads the
  case to answer.
- It answers **in the language you wrote in**. Ask in French and the answer is French;
  a file path, a rule name or a timestamp stays exactly as the case spells it.

## It looks before it speaks

- Four bounded lookups, and no SQL of its own: **overview** (hosts, sources, time span,
  counts), **search** (events matching a word, a host or an event id), **findings** (the
  detections, most severe first), **artifact** (one artifact kind at a time).
- The turn is two model calls: one that picks the lookup, one that writes the answer from
  what came back. The transcript says what was read — `Read: search (25 row(s))`.
- A lookup that finds nothing, or a case imported without the column the question needs,
  says so instead of inventing a host or a time.

## The dial answers the click

- A ray of the **Clock** view is four pixels wide and its tip was a sixteen-pixel square:
  clicking the line itself did nothing. The whole ray now answers, along its length and a
  little either side, and hovering it names the finding it stands for.
- A slice that holds several findings opens the **most severe** of them, not whichever
  was drawn first.

## One table per artifact family

- The layout choice was greyed out whenever the parse was set to publish files as they
  arrive, which left one usable choice on screen: a collection of a hundred EVTX files
  became a hundred tabs.
- **By artifact** is now reachable in that situation and picking it stops the streaming:
  the parse finishes, then Security logs land in one table, AppX in another, Amcache,
  Prefetch, MFT and the rest each in their own.

## What this is not

- The bundled model is a 2B model on CPU: it reads, it compares, it answers plainly, and
  it is slow. It is not a reasoning engine, and an answer that needs a chain of five
  deductions is still an answer to check.
- Nothing is downloaded unless you ask for it, and the assistant stays optional.
# Fireblade 0.5.2 — an archive Windows can open

0.5.1 shipped as a folder, and one file inside it carried a path long enough to stop
Windows Explorer at 260 characters: the download could not be extracted by
double-clicking it. This patch fixes the archive and nothing else.

## The rules tree is flattened

- The Sigma rule set was nested `sigma/sysmon/emerging-threats/2023/Exploits/CVE-.../`,
  which is twelve folders deep before the rule name starts. Hayabusa reads a rule by its
  content, never by its folder, so the tree is now two levels deep (`rules/hayabusa`,
  `rules/sigma`) and every rule keeps its bytes and its file name.
- Anything still above the limit — a plugin, a parser fixture — is renamed with a short
  stable suffix, and the build refuses to finish if a single entry is still too long.
- The rename map is written to `shortened-paths.json` beside the tools, so a rule named
  in a report can still be found.

## What did not change

- No behaviour, no interface, no import: 0.5.2 is 0.5.1 with a working archive.
- Every entry of the published archive is now under 160 characters, which leaves room
  for an extraction folder of about a hundred characters.

# Fireblade 0.5.1 — an import that never loses a file in silence

Every other screen in Fireblade is worth what the import put behind it, and one file
that vanished without a reason is enough to make a report indefensible. This version
rebuilds the import around one rule: whatever happens to a file, its row says what
happened, and the operation itself leaves a record that survives the window.

## One operation, several sources

- The Imports picker now takes **files and folders in one list** — a KAPE output, three
  EVTX copied to the desktop and a folder of Linux logs are one import, with one report,
  one journal and one working folder. Each item can be removed before starting; a path
  added twice is kept once.
- The sources are read in the order they were given, and every one of them gets a row.
  A folder inside another selected folder is not read twice.

## Resume where it stopped

- **`Resume an import…`** notices an operation that was stopped, or never finished, and
  offers to continue it instead of pretending the collection is done: `N file(s) never
  read. Continue it now?`
- What is already read is kept — its analyses stay on disk and are not imported again.
  Only the rows that are still pending, interrupted, or whose analysis file disappeared
  are read again.
- A **merged layout** (one tab per artifact, or one unified grid) is derived, not stored:
  a resume rebuilds it from the analyses it merged, instead of trusting a table that may
  be the file that went missing.

## Nothing counted twice

- Duplicate detection is done on the **SHA-256 of the source file**, the only identifier an
  examiner can defend. Inside one operation, two copies of the same export are read once:
  the second row is `Duplicate`, and its reason names the copy that was read.
- Across imports of the same case, an index beside the collections
  (`Collectes/import-index.json`) records what was already read, so re-selecting a folder
  by mistake produces a report instead of a second set of tabs: `Already imported from
  <path> (<collection>)`.
- A duplicate is neither a success nor a failure: it has its own filter in the table, its
  own count in the summary, and it never becomes a tab.
- **A disk collection is the exception, and on purpose**: two partitions holding the same
  bytes are two artefacts at two locations, and the report keeps both — deduplicating them
  would erase where one of them was found.

## A proof after the write

- Each analysis is **opened again read-only and counted**: the number of events actually on
  disk is compared with the number recorded at import. The verdict is stored per analysis
  and summarised in the report — `Verification: 214 checked · 0 failed` — and a mismatch is
  a line in the journal, with both numbers.
- A database that cannot be opened, or a file that is gone, is a result too (`unreadable`,
  `missing`), not an exception during the next click.

## A journal for every file

- Every operation writes **`journal.jsonl`** next to `collection.json`: one JSON object per
  event, with a UTC timestamp, the seconds since the operation started, and what happened.
  The operation's start and end, the inventory, one line per file (status, reason, seconds,
  analyses written), each duplicate, each memory-budget retry, the organisation step and the
  verification are all there.
- The file is written line by line and flushed as it goes, so an operation that dies still
  explains itself; and if the journal cannot be written at all, the report says
  `Journal incomplet : <reason>` instead of passing for a complete record.

## One bad file costs one row

- A reader that raises — a parser that crashes, a file locked by another program, a bug in
  a format nobody tested — now marks **that row** as `error` with its message. The
  operation carries on with the other files, and the report's status is not turned into a
  failure by one file.
- The same isolation applies to the workers: an exception that escapes a parsing worker is
  recorded on its own row instead of unwinding the merge loop and ending a collection that
  had already read two thousand files.

## The tree says what the evidence is

- A source saved under a long collection path used to appear as that path of which a narrow
  panel showed only the beginning. The tree and the collection list now show the **type of
  evidence**: `Event logs · Security`, `Amcache`, `Browser history`, `Browser cookies`,
  `Prefetch`, `MFT`, `NTUSER.DAT`, `Jump lists`, `Shellbags`, `SRUM`, `PowerShell history`.
- When Fireblade does not recognise a file, the label is **the folder it was found in**, with
  the plumbing (`Saved_Files`, `C:`, `Users`, `AppData`, a profile name) skipped. Two entries
  that would read the same are separated by the file name, then by a number. The full path is
  never lost: it is the tooltip, and the report keeps it.
- Existing collections are renamed the same way when they are displayed, so an older case
  reads like a new one.

## A launch that costs the ident and nothing else

- **The application is now a folder, zipped once**, instead of a single executable that
  unpacked itself at every launch. Measured on the same four-core VM, three runs each: the
  0.5.0 executable took **41 to 50 s** to answer `--help`, because a onefile build
  re-extracts ~280 MB into `%TEMP%` at every start while Defender scans each extracted DLL.
  The folder build answers the same command in **0.6 to 0.9 s**, and after the unzip there is
  nothing left to extract. The download is the same size as before (280 MB) and the folder
  takes 510 MB on disk once.
- **The 6.5 s ident is kept** — it is the product's signature — but it is now the *floor* of
  a launch, not an addition: its clock starts with the process, so the window's 0.32 s build
  happens inside it. A build slower than the ident is shown at once, never waited on twice.
- The verification still proves the promise: it copies the folder into an empty directory,
  strips `PATH`, `PYTHONPATH` and `QT_PLUGIN_PATH`, moves `TEMP` and `LOCALAPPDATA`, and runs
  the exe's own 47 checks there. A missing DLL fails the build, not a tester's machine.

## The assistant is optional, and says so

- Nothing is downloaded unless the analyst clicks **Set up the local model…**. The tab used
  to describe a missing install as a fault ("no model file yet, put the GGUF in…"); it now
  says the feature is optional, that a finding is explained from the data alone, where the
  model *would* live, and that nothing is fetched without a click.

## Counts that add up

- `report['summary']` is computed once, from the rows the table shows: one number per state,
  the number of files, and the number of analyses. The tab's summary line quotes it, counts
  duplicates separately, and adds the verification line, so the sentence at the top and the
  rows underneath can no longer disagree.

## What was tested

- Thirteen core tests on synthetic evidence: mixed sources, a file no reader knows, a
  duplicate inside one operation, a duplicate across two imports of one case, a reader that
  raises, a cancelled operation resumed, a resume whose analysis vanished, the journal's
  completeness, an analysis that lost a row, a journal that cannot be written, retries.
- The picker and the single-operation gesture in the interface suite: one report for a
  folder, a second folder and a loose file, and a cancel that leaves one collection and no
  queued work.
- The full gate, and the acceptance run on the Windows test VM.

## What this version does not do

- It does not merge two collections of one case into a single report; each import keeps its
  own folder, journal and report.
- The duplicate index is per case, by digest: the same evidence imported into two different
  cases is read twice, which is what those two cases asked for.

# Fireblade 0.5.0 — the Hayabusa findings map, and a local assistant that answers

An analyst should not read 35 000 alerts one by one, and a small local model should never
be the thing that decides what is true. This version does the first, and lets the second
help without being trusted.

## A new tab: Hayabusa + AI

- The alerts of a Hayabusa analysis are **grouped in DuckDB**: one rule on one host, one
  burst. Three identical alerts three minutes apart are one finding with a count, not
  three rows. Grouping runs as a window function over the events table, so a collection
  with millions of rows never has to fit in memory; a grouping that fails falls back to
  the in-memory path and says so in the header.
- Findings are gathered into **time windows**, ordered by the clock, so a chain reads as
  a chain.
- **Three painted views**, one selector. The day is a **polar histogram**: one ray per ten
  minutes, its length the number of alerts in that slice, its colour the worst severity in
  it, so a quiet morning is a row of short ticks and the incident is a spike. The heat map
  gives one row per rule over time; the chain shows the events of the selected finding and,
  once the assistant has answered, the links it asserted.
- The views follow the window's own theme, light or dark, and use the same severity
  colours as the rest of Fireblade.
- A finding whose timestamp cannot be read is **counted and reported**, never silently
  dropped.

## The local assistant

- **Optional, installed once.** `Set up the local model…` downloads the CPU build of
  llama.cpp (pinned tag) and the MiniCPM5-2B weights (Q4_K_M, 1.5 GB, digest checked),
  then writes `assistant.json` beside the user's cases. Fireblade works identically
  without it, and the tab still explains a finding from the data alone.
- **Before it speaks, it checks the machine**: weights present, engine present, memory
  available. A missing piece is a sentence, not a stack trace.
- **Explain this finding** sends a bounded evidence pack — the finding, its events
  numbered `[evt n]`, the other findings of the same window, and what could not be
  established — and asks for JSON: summary, facts with the events they rest on, links
  between events, and what is missing.
- **The answer is verified before display.** A fact that cites no event, or an event that
  is not in the pack, is dropped with its reason; a link is kept only when both ends
  exist. A well-formed answer is not a true one.
- **The prompt says which numbers exist.** Telling the model that the valid event numbers
  run from 1 to N raised the facts kept from 1.3 to 1.5 per finding and cut the dropped
  ones by about half; a worked example in the prompt made answers shorter and *worse*, so
  it is not used.
- **Links are drawn**, not described: the chain view shows the arrows the model asserted,
  labelled with the event numbers they join.
- **One question at a time**, with the elapsed seconds on screen; asking twice says so
  instead of queueing a second call against the same engine. An answer belongs to its
  finding and comes back when you return to it.
- **An engine that dies is restarted once.** On a machine of eight gigabytes the server did
  exit mid-answer; the socket is then refused, and the call is retried on a fresh engine
  instead of leaving a dead feature behind.
- Measured on the four-core, eight-gigabyte test VM, no GPU: **25 to 45 s** for one
  explanation (six findings, mean 28 s), **29 s** for a follow-up question, and the engine
  stays loaded between questions. An answer that is cut off at the token budget is reported
  as cut off, not as malformed.

## What this version does not do

- No fine-tuning; the model is used as shipped, with the prompt this version ships.
- No multi-hop investigation: the assistant explains one finding and answers questions
  about it, it does not drive the analysis.
- The evidence pack is bounded at 40 events; a finding with more occurrences says how many
  were not read.
- The .NET forensic pack is unchanged: this version adds no new artefact parser.

# Fireblade 0.4.2 — eight times less time on the same collection

The 0.4.1 acceptance run measured what a Linux collection costs: 50 min 49 s for
9.74 GiB. The same folder is now read in **6 min 0 s**, with the same 246 analyses
and the same status breakdown. Nothing was added "to go faster": the three causes
were first measured, then removed.

## The reader read on a single core, without saying so

- Eight import threads did not give eight cores: the log reader is pure Python, and
  the GIL serializes them. Measured on two 250 MB logs: **28.3 s for the first,
  50.8 s for both run in parallel, that is 1.11x**.
- Each file is now read **in its own process** (eight interpreters sharing the
  queue): four 250 MB files go from 11.7 to **34.7 MB/s**. In the frozen executable,
  the binary relaunches itself with `--parse-worker` before loading Qt, so the gain
  applies to the installed version too.
- If the pool does not start - machine out of memory, trimmed binary - the
  collection carries on in the current process and says so, instead of failing.

## Provenance no longer copies every CSV

- Each parser CSV was **copied line by line in Python** to add two provenance
  columns: the whole collection rewritten a second time, line by line.
- Those columns are now added **by the import itself**, while reading: same result,
  a single pass, no intermediate file.

## Nine regular expressions per line, for nothing

- The format does not change from one end of a log to the other, and yet every line
  tried nine formats before finding the right one. Substring tests now rule out the
  impossible branches, and the write goes through `csv.writer` instead of a
  `DictWriter` rebuilt on every line: **8.8 to 11.7 MB/s per core** on the same
  file, without changing a column or a value.

## What it gives

- Collection 9.74 GiB / 259 files: **50 min 49 s to 6 min 0 s**.
- Throughput: **3.3 to 27.6 MB/s**.
- Identical result: 246 analyses, 224 complete files, 31 to verify, 4 unsupported,
  no missing file.
- A 100 GB collection therefore goes from about eight hours to about one hour.
- And a **single very large file** no longer waits for its turn: it reads in ranges
  too (see the next section).

## A single huge file reads in ranges too

- A folder parses on every core, one process per file; one file larger than the rest
  stayed on a single core at 11.5 MB/s. It is now cut into line-aligned byte ranges,
  one per worker, and the CSVs are glued back in order: same rows, same line numbers,
  same offsets, **byte for byte**.
- Measured on a real 250 MB access.log (1 752 069 lines): **22.8 s read alone, 6.1 s
  in four ranges, 3.4 s in eight** - 11.5, 43.1 then 76.3 MB/s. The merged CSV is
  identical in all three cases (747 340 923 bytes).
- Six 250 MB logs read together, which is the folder case: **23.7 s to 18.3 s**
  (55.3 to 71.6 MB/s), same 4 721 861 rows. Splitting costs the folder nothing.
- Only plain text is split. A compressed file, an archive, a UTF-16 file, a systemd
  journal and a header-driven format (Zeek TSV, W3C) are refused: a range that starts
  in the middle of a file has no header to read, and a wrongly cut record is a wrong
  analysis, silently.
- The ranges are found by one pass over the file counting newlines (0.15 s for 250 MB)
  rather than guessed, so line numbers and offsets stay absolute.
- A batch takes the whole pool at once, one batch at a time: two big files each
  holding half the workers while waiting for the rest is a deadlock, and it was
  written out of the design rather than reproduced.

## Verification

- New tests: reading in a separate process, fallback to the current process when the
  pool does not start, provenance carried by the import, ranges that start on a line
  boundary with their line number, a sliced read that gives the rows of a whole read,
  a compressed or wide file that is refused, a batch in order.
- Full suite on the range reader: 1 452 passed, 28 skipped, ruff clean, real window.
- Full suite run on the tree that was tagged: 1 475 passed, 28 skipped, ruff clean.
- End-to-end measurement on the same collection as 0.4.1, same machine, same
  reference files.

## What the acceptance run found, and what is now fixed

The 0.4.1 acceptance run covered eight sections on a clean Windows 11 virtual
machine, 282 checked steps: 274 passed, 1 to review, 7 failed. The failures are
fixed here, each with a test.

- **The coverage audit went silent after a hunt.** Once an IOC hunt had run, the
  window still held a query, `can_open_file()` stayed false, and the audit's
  `launch()` returned without a word: the user clicked, and nothing happened, with
  no way to know why. It now says the check waits for the running query, starts by
  itself as soon as the query frees the window, and explains what to do if the
  query never ends.
- **The report's Reason column was empty** for every file that was not fully read,
  although the reason existed: it lives on the run, or on a member of an archive,
  never on the file itself. The file now carries its own sentence, taken from the
  reader error, the member or the warning, deduplicated; a file no reader claims
  says so instead of leaving a blank cell.
- **An annotation export could hand over an empty file.** The note was in the
  database - the export intersected it with the filter in force (52 581 rows out of
  420 487, the annotated row outside) and wrote a header-only CSV without a word.
  It now refuses, names the count held by the analysis, and writes nothing.

- **The Read type column said its values in French.** `Structurée` and `Brute` were
  written by the parsers as data, so no translation table could reach them: an English
  interface showed French in every log analysis. The parsers now write `Structured` and
  `Raw`; the code that counts them still reads the old French words, so an analysis
  produced by an earlier version keeps working and keeps its values.
- **The column filter fields said nothing about their column.** Every field carried the
  same French hint, and its accessible name announced a position - "Filter the column 3" -
  which is what a screen reader reads out. The hint is translated and the name carries the
  real header; the sort buttons announce ascending and descending in the chosen language.

- **A Zeek or W3C header counted as raw data.** `#separator`, `#fields`, `#close` and
  `#Software` were emitted with the raw state, so the report announced raw lines that were
  declarations and the data rows were mixed with them. They keep their line, their offset
  and their text - the evidence is unchanged - but carry their own state, counted apart.

- **The active-filter list and the report's own help text stayed French.** A filter was
  shown as `Statut  Égal à (exact)  404` - the column header and the operator were read raw,
  so translating the table could not help. Both go through the translation now, and the
  report's help line is translated too.
- **The scan that hunts leftover French cried 61 times for two real hits.** `Source`, `Date`,
  `Sans Serif` and ordinary English sentences matched its list. It now uses the curated
  vocabulary of the inventory, which leaves one real hit - the filter list above - and
  stops hiding the rest.

- **The status bar had no room left for its own message.** Five permanent widgets
  met the left side of the bar - the version, a copy of the case name already in the
  window title, the global-rules summary, the coverage badge, the save stamp - and a
  running collection added a label, a progress bar and Stop that then stayed for the
  rest of the session. On a 1024-pixel window the analyst read `2 ite`. The case name
  leaves the bar, the progress block disappears with the run, the save stamp steps
  aside while a collection runs, and the running label elides with its tooltip
  carrying the whole sentence.
- **The Imports table stayed empty while the collection advanced.** Counters moved,
  the table showed "0 files in this view", because the report was only published at
  the end. It now follows the run once a second: rows are appended, the cells of the
  rows already shown are repainted, and the model is reset only when a file leaves.
- **"Full report" printed the whole page in French.** The text is assembled after the
  language pass, so no widget pass could translate it. Every line is now translated
  where it is written, status words included, and the table headers that were still
  French (Readers, Reason) have their entries.
- **Three analyses of the same family gave three identical tabs.** The tab is named
  after the evidence file, so three `CarsDB.db` from different folders were
  indistinguishable. A shared label now gains the shortest run of trailing folders
  that separates it - `active.txt · System32/config` - and two analyses of the very
  same file fall back to ` (2)`.
- **Preferences answered "Automatic" to a question about quantities.** Memory per
  analysis and both thread fields showed `Current configuration` or `Automatic`
  instead of a number. The field now reads out what automatic resolves to on this
  machine, computed by the same helper the engine uses: `Automatic · 2048 MB`,
  `Automatic · 8 threads`. The stored value is still 0.
- **The IOC hunt summary stated its counts in French.** The line under the results
  table - status, rows read, matching fields, details kept, scope, rejected
  indicators - was composed in French after the language pass, so an English
  interface showed `Terminée · 2,499,027 lignes lues · ... 1 IOC rejetés` on the
  screen an analyst reads after every hunt. Each piece is translated where it is
  written, the counts go into a translated template, and the indicator types read
  IP, Domain, URL, MD5.
- **The coverage panel stated its findings in French.** Causes, impacts and proposed
  actions are written by the engine, land in a table model and a text pane, and
  neither goes through the language pass; the status line and the badge are written
  after it too. The panel translates every cell as it displays it, and 135 table
  entries cover the reasons the engine raises, the coverage explanations and the
  export receipts.

## Known limits of this version

- A Windows install without `LongPathsEnabled` cannot open paths beyond 260 characters: the
  product relies on the operating system for extended paths, and two tests fail on a fresh
  Windows until the key is set. Documented rather than worked around.
- The collection has no per-file analyses in its session: it publishes them merged by family
  (`Prefetch.csv`, `MFT et USN.csv`, `EVTX.csv`), and the per-file ones stay on disk in
  `Collectes/<stamp>/analyses/`. That is the chosen organization mode, not a loss.
- Messages raised by the engine for a technical failure are still written in French in the
  source (916 of 924 visible strings are translated; the residue is in the deepest error
  paths).

Full suite after these fixes: 1 459 passed, 28 skipped, ruff clean, real window.

# Fireblade 0.4.1 — a 10 GiB collection, and what it found

This version does not come from an idea: it comes from the final acceptance run of 0.4.0 on a real
Linux collection of **9.74 GiB / 259 files**, imported through the interface, plus a laboratory disk
with two partitions analyzed as a physical drive, as a mounted volume and as a RAW image.

## Notes: a report that no longer forgets the analysis

- A row carrying **both** a row note and a cell note was enough to make the report fail: the
  sub-query meant to read "the" note returned two rows, DuckDB refused, the whole analysis was set
  aside and the report announced **0 findings**. Fixed in the three places that queried bookmarks
  without telling the row note apart (`column_id = -1`): report, timeline and computed-note column.
- The report cites row notes again when a cell on the same row is annotated.

## Every analysis carries its file name

- A Linux collection imports one intermediate CSV per log: the 34 analyses were therefore all called
  "Linux — journaux-fireblade.csv", both in the tab bar and in the navigation tree. Each analysis now
  records **the evidence path** (relative to the collection): `var/log/nginx/access.log`,
  `var/log/auth.log`, `Windows/Prefetch/KAPE.pf`…
- The displayed provenance, the report's SHA-256 digest and the section titles follow the same path;
  the working CSV is kept beside it (`working_path`) for audit.

## Readable group rows

- A group row ("Remote address: 203.0.113.7 (12 345)") spans the full width of the grid instead of
  being truncated to the width of the identifier column.

## Import: a budget computed from the file, not discovered by failing

- A CSV insert in one transaction cannot spill to disk: with the default budget (128 MB), a 3 GB
  table failed, the retry loop quadrupled the budget, and **every attempt re-read the whole file** —
  four passes for a single import, with an unchanged message. The first attempt now starts from a
  budget derived from the file size (size + 25% + 64 MB), capped at half the physical memory.
- Measured on the delivered collection, 259 files / 9.74 GiB: report `complete`, **246 analyses**, no
  missing file, in **50 min 49 s** on this machine. The memory budget is no longer what stops the
  import; the text reader, one line at a time in Python, sets the pace. That is the subject of the
  next version, and it is measured before it is announced.

## An engine blocked by Windows stops and explains itself

- On a machine where **Smart App Control** is active, RECmd's plugin DLLs are refused (`0x800711C7`).
  The engine then stayed alive, the collection waited **an hour** and Windows put up about a hundred
  "Part of this application has been blocked" windows.
- Fireblade now reads the engine's journal while it runs: as soon as a library is refused by the
  policy, the process is stopped and the collection report says what to do (allow the engine in
  Windows Security, or turn Smart App Control off), instead of waiting.

## Physical disk: the guard no longer asks for administrator rights

- The "the case is not on the analyzed disk" check opened `\\.\C:` for reading, which requires
  elevation: every non-administrator analyst saw the analysis of a physical disk refused with "use an
  acquired image".
- The check now queries the volume extents **without requesting access**, which works without
  elevation. When Windows still refuses to open the source disk, the message says exactly why and
  how to continue (restart as administrator, or analyze a `.raw` / `.E01` image).

## Interface

- **34 labels** left in French in English mode are translated: `Width`, `None`, `Columns`, `Font`,
  `Light` / `Dark`, `Grid and copy`, `Resources`, `Appearance`, `Order`, `By artifact`,
  `Simple list`, `Source date`, `Rows`, `Outputs`, `Export`, `Filter a date`, `Today`,
  `This month`, `Apply the filters`, `Highlight occurrences…`, `Clear images`,
  `Thresholds in percent`, and the Linux headers `Folder`, `Process`, `Source address`,
  `Destination address`, `Source port`, `Destination port`, `Remote port`, `Target user`,
  `Command`, `Path`, `Status`, `Bytes`, `Event`, `Detail`, `Fields`, `Line`, `End of line`,
  `Plain text`, `Method`, `Remote address`, `Protocol`, `Read`, `Timestamp`, `Host`,
  `UTC timestamp`, `Correlation key`.
- The import report statuses (`Complete`, `To verify`…) go through the translation table.

## Verification

- New tests: row note and cell note in the same report, analysis label, import budget computed from
  the file size, journal of an engine blocked by Windows.
- The three disk paths are exercised on a laboratory disk (512 MB VHD, NTFS + FAT32): physical disk
  `\\.\PhysicalDriveN`, mounted volume, RAW image. Same result on all three: 14 entries, 40 analyses,
  16 extracted artifacts, `$MFT` and `$Boot` included, one access denied on
  `System Volume Information` explicitly listed.


# Fireblade 0.4.0 — reading what the collection had not recognized

## Import report: act in place

- An unrecognized, failed or set-aside file stays in the report with its row, its reason and its digest, and the analyst can act on it without leaving Fireblade.
- **View the file**: text preview, cp1252 fallback when the file is not UTF-8, hexadecimal display for a binary. An unreadable file shows a message, never an error.
- **Copy the unprocessed files…**: copies the files without analysis into a chosen folder, tree layout preserved, **copy and never move**; the evidence stays where it was seized.
- **Export the list…**: UTF-8 CSV of what the table shows, filters included.
- **Set aside from the report** / **Reinstate**: reversible decision, saved with the collection, and removed from the work counters.
- **Delete…**: refused when the SHA-256 digest no longer matches the one recorded during collection; the deletion is traced in the report.
- A plain-language **Reason** column, counters including the set-aside files, decisions recorded in `collection.json`.

## Re-running a file with the reader of your choice

- **Re-run with a reader…** analyzes the selected file with the chosen reader, imports it like any other source and opens the resulting analysis.
- Four readers: **text** (one line at a time), **saved HTML page** (visible text and links, no browser and no dependency), **PDF (text layer)**, **CSV/TSV table**.
- The file is only read, never modified. The digest taken at read time becomes the reference: a later read is refused if the file changed. A file absent from the collection adds its row to the report instead of being refused.
- A binary is never read as text, and a file with no readable line says why instead of producing an empty analysis.

## Collection window: two questions, not three

The screen that opens before a parse offered three mixed choices: "progressive results", "by
artifact" and "unified view". The first two did not answer the same question, and the recommended
choice was the least explicit.

It now asks the two questions separately, in English like the rest of the interface: a
**"Keep working while the folder is parsed"** checkbox — you keep working while the folder is read,
each analyzed file opening in its own grid — then the **result**, with
**"By artifact — recommended"** (one tab per artifact family, all listed in the navigation tree,
each grid keeping its columns) and **"Unified view"** (a single grid, grouped by artifact, fixed
grouping).

A merged view needs the whole folder, so the layout choice is greyed out while the box is ticked,
with the reason written underneath.

## Workspace: the same bars in every mode

- **Timeline only** now hides only the docks. The top bars and the tab strip (Analyses, Imports, Cases, Timeline, IOC, EVTX) stay in place: that was the way back, and it disappeared with the mode.
- Choosing another tab leaves the mode, instead of leaving the window half undressed.
- **Analysis** re-attaches a detached timeline created by "Analysis + timeline": the modes no longer mix.
- Leaving a mode no longer breaks when a panel was deleted in the meantime; "Restore the panels" puts the tab strip back too.
- The case badge, top right, breathes: 12 px on the left, 24 on the right, right-aligned, so a long name no longer touches the window edge.

## Splash screen: redrawn

- The old splash pasted a 320×426 video into the right half and hid its seams with gradients: soft, pixelated, heavier than the application it announces.
- The new one is entirely drawn: a word centred on an axis, a sheet of warm light, an amber rule, a signature, the version, a progress line and drifting dust — deterministic, identical on every launch.
- It lasts 6.5 s instead of 10: enough to breathe without holding up the launch.
- Four tests look at it the way an eye would: the frame lights up, the lit pixels are balanced around the centre, the last frame returns to black, and the duration stays bounded.

## PDF: the text layer, and nothing else

- Text extracted page by page through `pypdf`, in the same shape as the other sources: one line at a time, with the page number; the timestamp is kept only when it opens the line.
- **No OCR**, a deliberate decision: a PDF without a text layer is reported as "PDF without a text layer" and counted with the warnings, instead of producing empty lines that would look like an analysis of the page.
- A damaged page does not take its neighbours with it: the page number is noted and the reading continues.
- Without `pypdf`, Fireblade starts normally, the PDF reader is greyed out in the choice window with the reason. The extension is pinned in `requirements/runtime.txt`, so it is present in the published executable.

## Import: no amount of memory is a prerequisite

Fireblade is built to run on a modest VM and to stay usable where a conventional tool stutters. A
collection that fell over with "Out of Memory" broke exactly that promise.

- A collection gets **all** the configured memory budget (it was halved), and the shipping default goes from 128 MB to **1 GB**.
- An import short of memory **retries with a larger budget** (×4, at least +256 MB) and continues while there is room, up to **half the physical RAM**. The cap is what avoids swapping the analyst's whole desktop.
- The **line-by-line** path — the one that takes over when the native reader cannot hold the file — now has its own memory guard: it no longer dies on the same error it was meant to replace.
- Measured on the real readers: a log of **1.35 GB, 1.2 million lines, 30 columns** imports in **39 s with a 64 MB budget**, first and last row intact. The test suite holds that case, a file larger than the budget, line by line.
- When room really runs out (a file larger than half the RAM), the failure is explained in a window, with both remedies, instead of being retried forever.

## A file larger than memory: commit by chunk

A 100 GB export did not die from the reader but from the transaction: DuckDB keeps uncommitted rows
out of the checkpoint, so no budget could suffice for a file that had to enter in one go. Above a
threshold (2 GiB, and eight times the budget), the import **commits each written chunk** and gives
the memory back before reading the next. Below it, nothing changes: a small file still arrives in one
go, atomically.

Measured on the real readers:

- 1 GB, 21.3 million lines, 64 MB budget: **64 s**, and the process never exceeded **103 MB** of resident memory, sampled every 250 ms from outside;
- 4 GB, 30 columns, 128 MB budget: **223 s**, 2.6 million lines, last row intact.

## Import: a single pass over the file

A file larger than the read step was cut into temporary chunks of a few megabytes, each re-read then
inserted. It is now read **in a single pass** while it fits in one transaction, the columns being
named by position (`c0`, `c1`, …) as everywhere else in the application. Above the transaction
threshold, and when memory runs short, the chunked path takes over.

- Measured on the same 3.65 GB / 32 million row file, 1 GB budget: **69 s instead of 148 s**, and **59 s** replayed warm (62 MB/s against 24).
- The other sizes follow: 0.8 s instead of 1.2 s (28 MB), 2.4 instead of 5.1 (112 MB), 7.9 instead of 19.7 (453 MB), 33.4 instead of 74.3 (1.82 GB).
- Memory does not move: peak of **1077 MB** measured from outside, budget at 1 GB.
- Cancellation is still honoured during the read: DuckDB's interrupt is converted into a cancellation, and a test cuts in the middle of the pass to check it.

## Threads: automatic by default

Both thread settings in Preferences → Resources accept **Automatic**, and that is the shipped value.

- "Automatic" means the machine, capped at **eight files at a time** — the point where the shared disk stops paying (48 files: 3.4 s on one thread, 1.2 s on four, 1.0 s on eight).
- The value is resolved **before** reaching the engine: DuckDB refuses `SET threads=0`, and an import that received it failed with no visible message. One place decides, and every call that talks to the engine goes through it.
- Choosing an effort level always writes explicit values: the slider keeps describing what it does.
- When a folder is cancelled, what was already finished is published: the stop is seen by the thread that holds the report, not only by the workers — a file finished before the request never raises.

## Effort: a slider computed for the machine

The Imports tab carries a single control: four levels, a bar that grows with what the import takes
and goes from green to amber then red, and a readable sentence — "Fast · 15 threads · 4.0 GB of
31.8 GB".

- The values are not a fixed table: each level is a **fraction of the machine** read at startup (cores, then physical RAM through the kernel, with no dependency).
- Light takes a quarter of the cores and 512 MB; Maximum takes everything and caps at two thirds of the RAM, where red begins.
- A level never promises more than the machine has, and a thread count typed by hand is bounded and described the same way.
- Choosing a level writes the parsing threads, the query threads and the memory budget in one gesture: parse and analysis stop contradicting each other, and the choice survives a restart.

## Compared with Timeline Explorer, measured on the same machine

Timeline Explorer 2026.10.0 installed, both tools measured on the same files, from 28 MB to 3.65 GB
(32 million rows), on a Core i7-12700K with 31.8 GB of RAM.

| File | Fireblade | Timeline Explorer | Fireblade memory | TLE memory |
| --- | --- | --- | --- | --- |
| 28 MB | **1.2 s** | 10.9 s | ≤ 1.1 GB | 0.37 GB |
| 453 MB | 19.7 s | **17.1 s** | ≤ 1.1 GB | 2.2 GB |
| 1.82 GB | 74.3 s | **51.8 s** | ≤ 1.1 GB | 7.6 GB |
| 3.65 GB | 147.8 s | **108.3 s** | 1.1 GB | **15.3 GB** |

Timeline Explorer is 1.4× faster on the big files — that is true and it is not the axis that matters
here. It loads the whole file into memory, at **4.2 times its size**: 15.3 GB for a 3.65 GB file, and
its own window warns that the stated limit is 14 GB, that is close to 60 GB of RAM. On an 8 GB VM,
the practical ceiling is a file of a little under 2 GB, whatever time you give it.

Fireblade stays at **its budget** (1.1 GB measured, 2.2 GB when set to 8 GB) and imports without
changing behaviour, which is the subject of this version.

The detail, the method, the raw numbers and the limits of the comparison are in
`docs/development/BENCHMARK-0.4.0.md`; the historical results are in `docs/archive/measurements/benchmark-0.4.0/`. The old workstation-specific scripts remain in the source history.

## Verification gate

- The suite runs in **UTF-8**: fixtures wrote their CSV without `encoding=`, so in the local code page, while the code reads UTF-8 and CI is UTF-8. That was 25 failures out of 25 with nothing to do with the product.
- A `%TEMP%\pytest-of-…` folder left by an earlier run is purged: Windows reused the old folder without correcting its spelling, `resolve()` returned the case stored on disk and the paths differed by one capital. Those were the 7 remaining failures.
- The test that verifies the core does not load Qt now keeps the interpreter's packages instead of losing them by replacing `PYTHONPATH`: it failed on an environment detail, not on a Qt leak.

## What the reading must accept

A text file does not always arrive in clean UTF-8. Three families were found by probing real files,
and each was read wrongly:

- **UTF-16 with a BOM** — a redirected PowerShell output, a file saved as "Unicode" by Notepad: the file was refused as binary, or displayed with a NUL character between every letter.
- **UTF-8 BOM** — the invisible character stayed at the head of the first line and stopped the date being read when it opened the file.
- **HTML page in cp1252** — saved on a French machine, it lost its accents.

The reader now follows the order: requested encoding, BOM, charset declared by the page, UTF-8,
cp1252. And a file larger than the read limit says so (line and byte counts) instead of producing an
analysis that looks complete.

## Verification

- Full suite: **1406 passed, 28 skipped**, Qt Windows platform, real window built, ruff clean.
- Probes on real files: 46 checks on text, HTML page, PDF (including one of three pages and one encrypted) and a collection tree — 46 out of 46; a 100,000-line log imported in 1.5 s.
- No failure left. The failure families encountered came from the gate and its modal-window watchdog, never from the product.


# Fireblade 0.3.1 — the whole interface in English and in French

## Language

- The interface is translated **in full**, and no longer only the menus and toolbars: dialogs, column manager, preferences, IOC hunt, coverage, timeline, table headers, drop-down lists, tooltips, input texts and status messages.
- **Model headers** (coverage, rules, IOC hunt, results), the navigation **tree nodes**, **table cells** and **theme names** are translated too: they are not widgets, they have their own pass.
- The **built-in guides** (full tutorial, user guide, timeline and backups, IOC hunt, coverage) exist in English and open according to the chosen language, as do the help window titles.
- **Condition cards and the AND / OR / NOT filter**: operators ("Contains", "Starts with", "Number ≥", "Date equals"…), connectors, buttons ("All conditions", "At least one", "+ Condition", "Collapse/Expand") and the sentence that reads the filter are translated.
- **Selection notes**: on a selection of rows, the menu offers "Add a note to the selection…" as long as none carries one, then "Edit the selection note…". The window opens pre-filled when all rows share the same note, and the replacement is explicit.
- **Cell notes**: a right click on a value offers "Add a note to the cell…", then "Edit the cell note…" once the note is written. The cell takes a green background, the note can be read in the window and in the tooltip. A row note (bookmark) and cell notes coexist; removing the bookmark does not delete the cell notes. Analyses opened before this version are migrated on opening, without loss.
- **Double click on a cell**: it shows the value as text, JSON or XML (choice in the window), instead of opening the note editor. The bookmark and its note stay reachable through the Edit menu and a click in the first column. The buttons of the colouring and sort rule windows ("Add", "Delete", "Move up", "Move down") are translated.
- A **menu opened as a popup** is now translated: its tree was never walked.
- Messages **assembled by concatenation** (`"Filter reading: " + value`) are handled as templates: the fixed text and the value are translated separately, then recomposed.
- **Texts computed at display time** go through the same table: counters ("2 case(s) shown"), task endings, displayed errors, verified archive message. The table accepts templates (`Analysis missing: {}`) whose values are reinserted at display time, and the most specific entry always wins.
- Translation applies **when each window opens** and **when the code writes the text**: a list filled afterwards, a refreshed counter or a late error are covered, without touching each window's code.
- **French stays complete**: the original labels are remembered by the language layer, and switching back to French loses nothing, including when a text had been replaced in the meantime.
- **From 0.3.2, only English is worked on**: new labels are written directly in English and the French already translated is no longer maintained (it stays displayable, with no guarantee of follow-up).
- Six strings deliberately stay as they are: sample file names (`évidence.csv`, `résumés.csv`, `fonctions étendues.csv`) and two synthetic TLE expressions. They are data, not interface.

## Fixes

- A tab title no longer accumulates escape ampersands from one language change to the next: `Chronologie & corrélations` ended up displayed as `Timeline &&&& correlations`.
- A language switch no longer rewrites tab titles when the text has not changed, which caused a clear slowdown on a loaded workspace.

## Verification

- Measured coverage: `scripts/i18n_inventory.py` lists every French string able to reach a screen. **946 of 954 are translated**, the eight remaining are data.
- Two guard tests: a new untranslated string fails the suite, and the list of leftovers can only shrink.
- A test builds the real window in English and checks no French word remains visible.
- A sweep of the real window and eleven dialog windows in English finds **no French text left**.
- Full suite: **1327 tests passed**, 31 skipped, no error, Qt Windows platform.

# Fireblade 0.3.0 — English interface, grouping and a readable timeline

## Language

- The interface opens **in English**; **French** stays available in **Preferences → Language**. The choice is saved.
- The translation covers menus, toolbars, tabs, buttons, headers, filters and input texts. Texts computed at display time (counters, "no active case") stay in French for now.
- An untranslated label displays as is, never empty and never replaced by a technical key.

## Organizing the analysis

- **Grouping bar** redesigned: numbered levels, a header dropped at the exact position, one `×` per level, and a **Clear all** button.
- **Column manager** in two panes: hidden columns on the left, order on the right, plus the width and pinning of the chosen column. The whole is remembered per artifact format.
- **Command palette** (`Ctrl+Shift+K`): every menu entry behind one field, including those without a button.

## Search

- The cross-artifact search now shows **the events found** — four real rows under the table — and the rest of the volume, instead of a simple counter per file.

## Timeline

- The bars carry **volume**: their height reflects the number of events in the time slice.
- The **tracks fill** the available height instead of floating in a band, and the source label is centred.
- The action bar stays visible in **Timeline only** mode.

## Fixes

- **Empty window at launch**: the saved layout replayed the timeline mode before a case existed, hiding tabs and bars. That mode is no longer replayed at startup.
- **"Parse a folder" bar**: it stayed hidden until a visit to Workspace → Analysis; it is visible and usable from the launch screen.
- **Ghost after a drag**: grouping applies after the drag ends, and the header receives the button release; no more greyed column left on screen.
- **Open button**: a refused case change now shows its reason instead of doing nothing.
- **Tabs**: an `&` in a title no longer displays as an underline.
- The version is displayed at the bottom right of the status bar and of the launch screen.

## Verification

- Full suite: **1287 tests passed**, 31 skipped, no error, Qt Windows platform.
- The suite can no longer freeze on a modal window: a watchdog rejects any box left open and names it.

# Fireblade 0.2.3 — a reliable timeline and recovery

- **Date column**: an explicit UTC column (`UTC timestamp`, `TimestampUtc`) now wins over the raw column it comes from. Linux logs, whose syslog timestamp has neither a year nor a zone, are no longer indexed on the wrong column.
- **Index time zone**: dates without a zone are read as **UTC** in the timeline, as at import. The same folder therefore produces the same chronological order from one machine to another; only test models or clock settings can move it.
- **Computed columns**: the proposed date is resolved against the analysis's real schema, derived columns included. A computed UTC column is therefore usable automatically, and a guessed index is no longer saved as a choice: the timeline settings saved by 0.2.2 are reset once.
- **Profile dates**: a `VisitTime` declaration recognizes a `Visit Time` export. The analyses concerned no longer open without a time column.
- **Separate date and time**: an export that writes `date` and `time` in two columns (IIS, W3C, some timelines) is now indexed on the two columns combined, not on the date alone at midnight. The choice stays editable in **Sources and dates…**.
- **Artifact detection**: the most specific profile wins over a narrower profile it encompasses. 18 catalogue entries — including `HayabusaVerbose`, `HayabusaSuperVerbose`, `ChainsawPersistence` and nine RECmd profiles — were never selected and now are. A declaration saved on a single tab-separated line (`MsftMft`) is split into columns.
- **Profile rules**: category colours no longer replace the profile rules. Hayabusa severity thresholds get their colours back.
- **Interrupted export**: an interruption during verification removes the temporary file. A new export to the same target is no longer refused for good.
- **Robustness**: a group path deeper than the view's groupings produces an explicit message, and a trailing empty row in a parser CSV no longer cancels the whole file.

# Fireblade 0.2.2 — a modular analysis workspace

- Artifact tree: direct family / folder / list choice, recognized families and analysis count.
- Global search by default in the open artifacts; results panel, hiding of empty results and jump to the source.
- Panels that can be detached, docked and resized; Analysis, Timeline only and side-by-side layouts; local saving of the layout.
- Column order and width saved automatically per format after moving headers.
- Highlighting of occurrences only; support for Unicode characters outside the BMP.
- Enlarged timeline, compact controls, quick periods and detection of Time / Timestamp columns; built on opening.
- Persistent resources: memory, query threads and import/parsing threads. Collections stay sequential; external engines keep their own options.
- Rule creation targeting a cell from the right click. Rules reachable from the workspace bar; creation of custom JSON profiles from the current artifact; access to the .NET readers.

# Fireblade 0.2.1 — progressive imports, menus and integrity

## Adding data from Analysis

The case home page and the grid offer the three entries directly: data file, folder to parse and
disk. The **Case** menu manages investigations and their backups; **Analysis** gathers the data and
the investigation tools; **Detection** gives access to Hayabusa and to IOCs; **Export** gathers the
outputs. Display options are grouped by columns, groups, views, colours and navigation.

The parsing report stays in **Imports**. The Hayabusa threshold and launch have a separate
**EVTX detection** screen; the IOC hunt keeps its own space. Diagnostics are consulted on demand in
**Help → Check imports and diagnostics…**, without a permanent main tab.

## Folders processed in the background

- Selection of several folders with **Ctrl/Shift** in the picker. They are processed one after another in the same case; Stop also cancels the folders still waiting.

- Folders use the same background processing as disks. One import runs at a time; the grid stays usable and the Stop button keeps the finished results.
- By default, each closed and verified result appears progressively, without changing the analysis already being consulted.
- Grouping by artifact or into a single grid stays available; their results appear once the grouping is finished.
- The added analyses are attached to the case and find their place again when it is reopened.

## Small machines and startup

- Default setting: **one thread and 128 MiB per DuckDB database**. Background parsing gets half the configured budget, with a minimum of 64 MiB, and one thread.
- Results are merged in batches of sixteen; intermediate backups are spaced out and the receiving timer stops when idle.
- These budgets do not cap all the RAM of Python, Qt or the external engines. The user configuration keeps priority.
- **10-second** startup animation: real fire on a dark background, progressive lighting and appearance of the logo, which can be disabled in the organization preferences. Playback stays local and silent, without caching every image.

## Eight audit findings fixed

- Walking real NTFS images without the Dissect adapter's `is_junction` error.
- Copying the SQLite WAL/SHM/journal companions; rejecting a group of files changing during its copy.
- DuckDB analyses received opened without SQL access to external files; validation of stored objects and refusal of hostile views/metadata.
- Results from a source whose integrity failed removed from published collection sessions.
- IDNA updated to **3.15** and early length check of domains.
- Common export protection: raw evidence, companions, analyses, internal case files and aliases by file identity.
- Export of Hayabusa sources protected and atomic, keeping the previous destination if it fails.
- Fireblade/TLE sessions and global rules can no longer overwrite the case metadata.

## Validation and limits

The EXE publication is conditional on the Windows Python 3.11/3.12/3.13 tests, the build and the
standalone run, the native readers, UNC/long paths, the visual checks, the scenario above 3 GiB and
the 320 analyses. The digest of the published executable and its commit appear at the end of these
notes.

The Linux tests include the audit regressions, the three folder import organizations, queries during
parsing, reopening the case and the menu walks. A 250,000-line folder trial also kept the source and
the processing of Qt events, with the 128/64 MiB DuckDB budgets; its measurements do not qualify
every virtual machine.

Fireblade remains an unsigned prototype. Disks are read to extract the supported artifacts: no full
acquisition, decryption, carving or recovery of deleted files. Formats and devices not exercised are
not qualified by these results.

## Memory and storage

- If the native CSV reader reaches its budget, the import resumes in a fresh transaction with row batches bound by parameters. Wide pages are read in batches of columns. The memory budget is not raised automatically.
- **Cases → Archive and free the space** creates a verified portable archive, keeps a reference in the catalogue, then removes the local files. External evidence stays intact. Restoration starts from the catalogue.
- Closed databases are archived directly after checkpoint, without a second full copy on disk. The case's companion files are kept in the archive.
- The README is now in English and presents the capabilities, the limits and the procedures in a structured way.
