# [![Kogarasu Host 0.16.3 · Every trace. One coherent case. · Watch the product film](docs/assets/host/kogarasu-product-cover.webp)](https://23r0534zxt.github.io/kogarasu/demo/)

**[Join the Discord](https://discord.gg/fgya5rSsnU)** · [Run Kogarasu](#quick-start) · [Feature catalog](https://23r0534zxt.github.io/kogarasu/) · [What's new in 0.16.3](https://github.com/23R0534ZXT/kogarasu/releases/tag/v0.16.3)

[![Release](https://img.shields.io/github/v/release/23R0534ZXT/kogarasu)](https://github.com/23R0534ZXT/kogarasu/releases/latest)
[![Host validation](https://github.com/23R0534ZXT/kogarasu/actions/workflows/host.yml/badge.svg?branch=main)](https://github.com/23R0534ZXT/kogarasu/actions/workflows/host.yml)
[![Container build](https://github.com/23R0534ZXT/kogarasu/actions/workflows/containers.yml/badge.svg?branch=main)](https://github.com/23R0534ZXT/kogarasu/actions/workflows/containers.yml)

Kogarasu Host is an open-source digital forensics workspace for incident responders.
It takes its name from the Japanese sword **Kogarasu Maru (小烏丸)**.

- **Work locally.** Open Windows artifacts, Linux logs, disk images and tabular exports in one case.
- **Trace findings to their source.** Jump from a timeline event or tagged observation to the exact record. Keep tags, notes and bookmarks through layout changes and case handoffs.
- **Share evidence with context.** Review findings, mask sensitive values and export a client report in English or French.

[Quick start](#quick-start) · [Investigation workflow](#investigation-workflow) · [Deployment](deploy/host/README.md) · [Reader coverage](docs/host/LINUX-READERS.md) · [Qualification](#qualification-and-scope) · [Release notes](docs/development/RELEASE-NOTES.md)

## Network diagrams and artifact reviews in 0.16.3

In **Findings → Attack graph**, choose **My graphs** from **Graph scope**. Start with **Network topology** or a blank canvas. Place components inside network zones, label the connections and attach an analysis row to the component it documents. Use **Import component** to name your own icon and reuse it across diagrams in the same case. Save the diagram with the case or export an SVG or PNG for a report.

[![A segmented training network in My graphs, with a custom Team appliance symbol connected to its gateway](docs/assets/host/my-graphs-network.webp)](docs/assets/host/my-graphs-network.webp)

The training diagram links a gateway to a custom appliance and a core switch to a laptop, workstation, application server and data store. [Open the exported network diagram (PNG)](docs/assets/host/network-inventory-export.png)

<details>
<summary>View the same saved diagram in the dark theme</summary>

[![The segmented network in the dark theme, with the selected Team appliance and its component properties](docs/assets/host/my-graphs-network-dark.webp)](docs/assets/host/my-graphs-network-dark.webp)

</details>

| Hide a grid column | Resume an artifact review |
| --- | --- |
| Drag a data-column header to the strip at the top of **Analyses**. The strip names the column before you release it. Use **Hidden columns** to restore it. | Open **Actions & tracking → Actions → Artifact investigation checklist**. Filter the 22 reviews by platform, status or follow-up, then use **Next review** and **Save and next** to record progress. |
| [![Dragging the Collector column to the hide target above a synthetic process inventory](docs/assets/host/grid-drag-to-hide.webp)](docs/assets/host/grid-drag-to-hide.webp) | [![Synthetic case checklist showing flagged artifact reviews, status counts and related evidence areas](docs/assets/host/checklist-review-queue.webp)](docs/assets/host/checklist-review-queue.webp) |

## Client report studio

In **Actions & tracking → Investigation log**, review an observation against its original source row and set its **Verdict** to **Confirmed**. Open **Case → Client report drafts…** to write the client's account of what happened, what it affected and what still needs attention. Kogarasu's built-in report editor lets you prepare, revise and deliver the document in the case.

[![Editing two confirmed observations in Kogarasu, with the source file and row beside each observation, section controls above and saved revision at right](docs/assets/host/report-studio.webp)](docs/assets/host/report-studio.webp)

1. **Prepare the evidence.** Select **Prepare a report** or **New draft…**. Set the title, signing analyst, language and mission context. Enable **Detection context (optional)** for a count of unvalidated detector groups and alerts, or **Coverage check** for a collection summary. **Review case data** previews the report and explains the selection. Each confirmed observation in the chronology cites its source file and row. Open observations, false positives and individual Hayabusa alerts stay in the technical case. Select **Create draft** to keep the reviewed snapshot.
2. **Write the assessment in Kogarasu.** Select **Confirmed observations** in the outline to inspect the chronology and its citations. Explain the business impact and limitations, then distinguish completed actions from recommendations. Format headings and tables in the editor. **Earlier** and **Later** move a whole section with its subsections. Insert a **Page break** at the cursor when a new page should start. **Full document** lets you read the report in sequence.
3. **Review the client's copy.** Open **Review**. To mask a value, enter it on its own line under **Text to mask**. To substitute a readable alias, enter a pair such as `LAB-07 => Workstation A`. Select **Refresh preview** and check the result against the saved revision.
4. **Deliver the reviewed revision.** Export as PDF for a fixed page layout, HTML for a browser or DOCX for an editable copy. For optional document exchange, use **Export editable copy** to download an OpenDocument (ODT). Choose **Import revised ODT** to bring a returned document into a separate draft. Continue editing its text, headings, lists, links and tables in Kogarasu. The case retains the original draft.

| Review the scope before creating a draft | Check the masked copy before delivery |
| --- | --- |
| [![A synthetic case review counts two cited observations and shows why other records stay in the investigation](docs/assets/host/report-studio-scope.webp)](docs/assets/host/report-studio-scope.webp) | [![Client preview with a synthetic client alias, the review acknowledgement and four export formats](docs/assets/host/report-studio-delivery.webp)](docs/assets/host/report-studio-delivery.webp) |

## Explore Kogarasu — the product film

[**Watch the new 4:20 product film**](https://23r0534zxt.github.io/kogarasu/demo/) · [Download the Full HD MP4](https://23r0534zxt.github.io/kogarasu/demo/kogarasu-0.16.3-product-film.mp4)

Seven chapters explore the real Host 0.16.3 interface: evidence collection and disk inventory, record-level analysis and clocks, source-backed reviews, network diagrams, tracking, and the integrated client report studio. The film uses synthetic evidence, English and French subtitles and an original instrumental score.

**Video archive — the earlier films remain available:** [Original README guide (0.16.1, 11:45)](https://github.com/23R0534ZXT/kogarasu/releases/download/v0.16.1/kogarasu-demo.mp4) · [Original website walkthrough (0.16.1, 11:45)](https://github.com/23R0534ZXT/kogarasu/releases/download/v0.16.1/kogarasu-walkthrough.mp4) · [The morning inventory run (0.16.2, 1:33)](https://github.com/23R0534ZXT/kogarasu/releases/download/v0.16.2/kogarasu-0.16.2-walkthrough.mp4).

## Discord community

**Build Kogarasu together.** Bring a bug you’ve hit, a DFIR workflow you want to improve, or a change you’d like to build. Team up with other contributors to reproduce issues, test fixes on sample data, and review pull requests. Early feedback helps us turn ideas into improvements faster.

New to the project? You can start by trying a sample case and sharing what worked or where you got stuck.

**[Join the Kogarasu Discord](https://discord.gg/fgya5rSsnU)**

## Quick start

Kogarasu Host runs in Docker on **Windows, Linux and macOS**, with the interface in your browser.
Use Docker Engine on Linux or Docker Desktop with Linux containers on Windows and macOS.
The published image is `linux/amd64`. On Apple Silicon, add `--platform linux/amd64` to
`docker run` to run it under emulation.

Host serves one local analyst. The loopback binding keeps the interface on that workstation.

```bash
docker run --pull always -d --name kogarasu --restart unless-stopped -p 127.0.0.1:8080:8080 -v "$HOME/kogarasu-cases:/data/cases" -v kogarasu-plugins:/data/plugins ghcr.io/23r0534zxt/kogarasu:latest
```

Open <http://localhost:8080>. Case folders are under `$HOME/kogarasu-cases`. Docker keeps
presentation plug-ins in the named volume `kogarasu-plugins`. On Linux, use `sudo docker`
if your account requires it. On Windows PowerShell, use `"${HOME}/kogarasu-cases:/data/cases"`
for the case mount. Check the running version and status at <http://localhost:8080/health>.

### Try a first case

1. Save [demo.csv](examples/demo.csv) with GitHub’s **Download raw file** control. On the
   Host start screen, select **New case…**, enter a name and choose **Create**.
2. Select **Import evidence → Import a file… → Choose a file…**. Open the CSV, inspect the
   preview and select **Import**. The **Analyses** grid contains 80 records from `WS-LAB-01`.
3. In **Analyses**, leave the search scope on **This grid**, enter `Interactive logon` and
   press Enter. The grid shows 20 matching events. Open **Row details** to inspect the
   fields of a selected record.

For a larger exercise, the [Windows 11 sample collection](https://github.com/23R0534ZXT/kogarasu/releases/download/test-pack-v2/Fireblade-Sample-Collection-2026-11-18.zip)
contains 183 event logs, Amcache, 60 Prefetch entries and 251 scheduled tasks.
Additional fixtures are available in the [discovery pack](https://github.com/23R0534ZXT/kogarasu/releases/download/test-pack-v1/Fireblade-Test-Pack-v1.zip)
and [raw artifact pack](https://github.com/23R0534ZXT/kogarasu/releases/download/raw-artifacts-v1/Fireblade-Raw-Artifacts-v1.zip).

### Operate the container

| Task | Action |
| --- | --- |
| Check startup | Run `docker logs kogarasu` and check the version reported by `/health`. |
| Stop or resume | Run `docker stop kogarasu` or `docker start kogarasu`. |
| Upgrade | Pull the new image, stop and remove your existing container, then repeat the quick start using its case directory and plug-in volume. See the [rename migration](deploy/host/README.md#upgrading-from-kagarasu) for deployments created before 0.15.1. |
| Select a version | The `:latest` tag follows stable releases. Use a published version tag for a repeatable deployment or `:edge` to follow `main`. |
| Work offline | Pull the image while connected. Then replace `--pull always` with `--pull never` and add `-e FIREBLADE_UPDATE_CHECK=off` before the image name. The image includes the readers and .NET 10 runtime. |

The optional update notice checks GitHub's public releases API and caches the result for
six hours. The release notes identify the changes to review before an upgrade. [Published releases](https://github.com/23R0534ZXT/kogarasu/releases)

## One container per case

The quick start keeps the analyst's cases in one library and supports searches across cases.
For isolated storage, the optional driver opens each case in its own container and mounts
only that case's volume there. The driver manages the Docker socket and stores destruction
certificates outside the case volumes. Use the [driver deployment and upgrade guide](deploy/host/README.md#one-container-per-case)
for the Compose configuration, mounts and release tags.

## Investigation workflow

1. **Open a case and import evidence.** Choose **Import evidence** to import a file,
   parse a folder, or analyze a mounted volume or disk image. **Imports** shows the files
   accounted for, their readers and any partial or unread results. Host reads independent
   files in parallel within the configured resources and applies detected profiles in one
   session save. Choose a grid per file, per artifact family or one combined grid. Changing
   layouts retains the source records and their annotations.
2. **Investigate and tag records.** Filter and group the grid, bookmark rows or add notes.
   Click the leftmost row control to cycle through High, Medium, Low and False positive.
   Group by **Row tags** to see counts, or open **Tagged rows** in the graph. The star in
   the column header lets you customize the cycle, letter colours and row highlights. Shift-click toggles the
   row bookmark. Right-click a row and choose **Tag this row…** to record an
   observation. Quick and custom tags automatically add observations to **Actions & tracking →
   Investigation log**. Enable **False positives** there to review FP tags. Open **Source** beside
   a suggested field to inspect the supporting record. Enter tags separated by commas or reuse a case tag.
   From an IP cell, hunt across the case or declare an indicator with its source record.
   In **Actions & tracking**, open the artifact checklist and choose **Persistence**,
   **Execution** or **Impact**. Each result explains why it appears and opens the
   corresponding source row. Update the artifact's review status when you finish checking it.
   Save a session to reopen its analysis tabs, active grid, filters and column display.
3. **Reconstruct the sequence.** Use the **Timeline** for cross-analysis chronology,
   **IOC hunting** for indicator matches, and the **Attack graph** for Hayabusa findings,
   ATT&CK mappings, saved tags and row marks. Select **Tagged rows** in **Graph scope**
   to show only rows bearing observation tags. Filter by tag, open the original row
   from a card, or export the displayed page as PNG. Links join successive tagged
   rows on the same machine within 30 minutes. In **Actions & tracking → Investigation log**,
   filter tags, inspect timed connections, and correlate process creation, file creation and
   network records with an explicit process identity on the same host. The correlation
   view opens the exact source rows and reports its scan cap when reached. Tagged temporal
   associations are leads for review.
   In Hayabusa, compare an alert with the original EVTX record before citing it.
   From a process row, use **What launched this process?** to follow recorded lineage
   and open the rows supporting each established relationship.
4. **Track and report.** Record actions, owners, machines and accounts. View actions in
   the current case, across the same client or across the library. Export the incident
   intake form (DOCX), six-sheet follow-up workbook (XLSX), or editable investigation
   report (DOCX). Open the **Client report studio** from the Case menu to review a
   case snapshot, edit the report in Kogarasu and deliver a PDF, HTML, DOCX or ODT copy.
   In **Investigation log → Hypotheses…**, link observations
   for and against a question and track pending checks.
5. **Close or hand off the case.** **Close case** leaves the case available in the library.
   For handoff, export a portable case with verified hashes. To remove a case,
   **Quick erase** deletes its files. The DoD modes overwrite
   the files and verify the last pass before deletion. Both produce HTML and editable Word
   records outside the case. Deletion frees space in the case filesystem once the files
   are closed and have no remaining links. A VMware snapshot or growing virtual disk can
   retain its size on the physical host. See [erasure limits](docs/host/STATUS.md).

## Investigation layouts

Choose **one grid per file**, **one grid per artifact family**, or **one combined grid**
from the collection settings. A combined grid retains the original fields, source provenance
and a common event clock. **Row details** shows the source file and reader. Right-click a merged
analysis in **Artifacts** to list its source files and select one to narrow the grid.
In a family layout, **Split** opens the contributing grids for that family. **Reassemble**
returns them to one grid. Row marks and notes follow their source records across layouts.
A family split reuses the existing timeline index. Choose the display time zone when
creating a case. In Timeline, **Source clocks** shows the recorded value and how
Kogarasu interprets it.

- **Columns and scrolling.** Open **Grid preferences** to reorder, pin or hide columns and
  save the layout for the artifact family. **Grid → Hide empty columns** checks the current
  filtered group. Clearing the filter restores fields that contain values again.
  **Show empty columns** turns the automatic hiding off. Use **Hidden columns**
  to restore individual fields. Scroll vertically through results or horizontally with a
  trackpad to see more columns. **Go to…** locates a result by position or event identifier.
  Double-click a cell to read its full value. Right-click a column header for sort, group
  and pin commands, or a cell to save its value as an indicator with a source reference.
  **Case bookmarks** lists marked rows across all analyses. Double-click the note
  beside a row's tag in Analyses or double-click the Note cell in Timeline to edit it.
- **Grouping.** Drag column headers to the grouping bar or use **Group…** to set the
  levels. Each collapsed group displays its row count. The arrow beside a group
  focuses that branch, and **Parent group** returns to its parent. With a grouped
  grid focused, **Ctrl+M** expands all groups and **Ctrl+K** collapses them.
- **RECmd.** Use **RECmd…** next to **Group…** to sort by category, group by category,
  rule and hive, or review results by collected file. Row details distinguish the hive
  read by RECmd from the imported export and show the batch name when identifiable.
- **Search and navigation.** In **Analyses**, choose **This grid**, **In this case** or
  **Across cases** before searching. Case results show matching fields and link to the
  source row. Page through an analysis's matches with **Previous** and **Next**.
  **Copy evidence link** opens the original record even after a layout change.
  **Across cases** is available in the single-container deployment.
  **Back** restores the previous workspace view. Open **View → Commands…** to find a
  command by name or shortcut. Use the arrow keys to select a result and press
  **Enter** to run it. **Ctrl+K** opens Commands outside the focused grouped grid.
- **Workspace.** Open **View → Workspace…** to move or hide the artifact tree and row
  details, display the timeline beside Analyses, or choose a theme.
- **Timeline.** Click a bar to see its time range and events. Open an event to select its
  source row in Analyses. The event grid scrolls continuously and supports column searches,
  sorting and grouping. **Record actions** lets you tag a source row, toggle its bookmark,
  write a row note or copy the selected cell. The UTC chart legend lets you toggle sources. Shortcut (LNK)
  details distinguish the timestamps of the shortcut file from target metadata embedded in
  it. Choose **Use in timeline** next to the timestamp that fits the question you are investigating.
  For timestamps without an offset, choose the source's time zone, such as `Europe/Paris`.
  The timeline shows the original timestamp and the assumed zone beside its UTC value.
  The browser remembers the time zone for that analysis in the open case.

Background jobs expose progress, parser messages and a Stop control where cancellation is
supported. After a restart, open **Imports** and select **Resume import** to continue an
interrupted file or folder collection. Keep its original source accessible to Host. For an
open case, **Resume investigation** brings together the last analysis opened in this browser,
open observations and import diagnostics. See [Host status and verified coverage](docs/host/STATUS.md).

## Import source and resources

**Import evidence** opens a source chooser for files, folders and disks. Choose a ZIP
file directly to parse its contents. When Host encounters a password-protected archive,
including one inside another archive, it asks for the password. Open **Imports → Unlock archive**
to return to an import waiting for a password. **Parse a folder**
and **Analyse a disk or image** offer a slider for the number of workers. The recommendation
and upper limit use the resources available to Host, including Docker CPU and memory limits.
Green shows lighter resource use and red shows the upper range. The choice applies to
that job. Preferences set the default for other imports. Workbook imports show how many
rows have been read, then show indexing and publication progress.

<details>
<summary>Import workflow screenshots</summary>

![Import evidence chooser with file, folder and disk options](docs/assets/host/host-import-source.png)

![Folder import with the recommended three workers selected](docs/assets/host/host-import-folder-workers.png)

![Disk analysis with the maximum four workers selected](docs/assets/host/host-import-disk-workers.png)

</details>

Folder and disk dialogs show the space available in the case filesystem and the
recommended free space before analysis. For a folder selected in the browser,
the first estimate includes room for the uploaded copy. Host refreshes the
estimate once the folder is staged. For disk images, the estimate uses the
logical image size when available. Actual storage use depends on the readers
and analysis layouts.

In VMware, check the physical host's volume or datastore as well. The free
space displayed by Host comes from inside the guest. VMware must also have
room to grow the VMDK and any snapshots. See [storage planning](deploy/host/README.md#storage-for-imports).

## Explore an E01 image

Mount the directory containing the image and all its segments read-only by adding
`-v /path/to/images:/evidence:ro` to the Docker command. Open a case and select
**Disk explorer**. Enter the container path, such as `/evidence/disk.E01`, then
select **Open image** and choose a file system. For a split image, open the
first `.E01` segment and leave the other segments beside it. Use the folder tree, breadcrumb
or Back, Forward and Up to navigate. Filter a folder by file name or entry type,
or sort its grid by clicking a column heading.

For a BitLocker image, enter its 48-digit recovery key beside the image path. In
**Analyse a disk or image…**, the same field is available for disk images and raw
device paths. A mounted directory uses the filesystem already exposed by the OS.
Kogarasu reads the source in place and hashes each file it copies into the case.
The key is held in memory for the operation or the open explorer and must be
entered again when the case is reopened.

Select a file to see its path, size and available timestamps. **Preview** reads
the first 4 KiB as text or hexadecimal. **Collect** copies a file of up to 2 GiB
into the case and records the image, file system, original path and SHA-256.

Select **Analyse image…** to run the artifact readers and add their grids to
**Analyses**. Images analysed through **Import evidence → Analyse a disk or image…**
also appear in Disk explorer after the scan completes. For NTFS, the explorer
can browse accessible `$Extend` entries and preview or collect `$UsnJrnl:$J`.

## Document templates and local inference

In **Cases → Case information**, record the analyst and describe what each archive contains.
The receipt shows its original name, byte count and SHA-256 when recorded. New client
reports include these details, which also travel with a portable case.

The client draft records the investigation scope, source-cited observations, the
analyst's assessment and any recorded next steps. Reopen saved drafts from **Case →
Client report drafts…**. Choose an export format and template at delivery.

Kogarasu has built-in generic layouts for reports, incident intake, tracking and
destruction certificates. Use **Import a template** in the export screen to apply
a local Office template to that export.

| Export | Template |
| --- | --- |
| Client draft in ODT, DOCX or PDF | DOCX |
| Investigation report in Word or PDF | DOCX |
| Incident intake form | DOCX |
| Follow-up workbook | XLSX |
| Destruction certificate | DOCX |

The scanner reads layout and recognizable fields from blank or previously filled
templates. Kogarasu writes the current case data and leaves unknown case facts
marked for verification. HTML reports use a browser layout. The selected Word
template applies to the client draft’s ODT, DOCX and PDF exports.

Imported templates are stored inside the local case and excluded from portable
case archives. Choose **Use generic** to export with the built-in layout. Masked
reports protect the reviewed values and use neutral headers and footers.
The Host Docker image includes the document renderer. Direct Linux installations
can use the same system package. [Container dependencies](Dockerfile)

The optional **Suggest rewrite** command sends the selected draft to an explicitly
configured private OpenAI-compatible inference service. Set `FIREBLADE_REWRITE_URL`
to its chat-completions URL and `FIREBLADE_REWRITE_MODEL` to the model name. The analyst
reviews the suggestion before saving. Host rejects changes to recognized identifiers and
time literals. By default only the optional GitHub release
check makes an outbound request. Disable it with `FIREBLADE_UPDATE_CHECK=off`.

## Qualification and scope

The 0.16.3 qualification covers the report studio, the rules for including evidence in client reports, the diagram editor, the grid and the artifact review queue. The previous record documents 0.16.2 and its defensive review. [0.16.3 qualification](docs/validation/reports/0.16.3.md) · [0.16.2 qualification](docs/validation/reports/0.16.2.md)

The [0.15.0 GUI qualification report](docs/validation/reports/20261127-host-0150/README.md) records the browser workflows exercised before the 0.15.1 rename.

The 0.10.0 Docker GUI qualification imported **2,674 source files** into **1,386,061 rows**
and **1,478 source analyses**. The three layouts retained the same row total.

| Layout | Result |
| --- | --- |
| One grid per file | 1,478 grids |
| One grid per artifact family | 56 grids |
| One combined grid | 1 grid with 12,559 data columns |

The review checked source counts, 66,308 original values, independent EVTX counts, filtered
CSV and Excel exports, IOC matches, timeline behavior, notes across layouts and persistence
after container recreation. Layout rebuilding took several minutes on the qualified case.
The evidence and customer Office templates remain private. See the [0.10.0 qualification report](docs/validation/reports/20261127-host-gui/REAL_COLLECTION.md).

The 0.10.1 qualification covers the new investigation workflows and synthetic FAT and NTFS
E01 fixtures. Its 320-file synthetic import comparison measured 34.8 s to 12.4 s in the
per-file layout and 28.3 s to 24.6 s in the combined layout. Timings depend on the evidence,
layout, hardware and available resources. See the [0.10.1 qualification](docs/validation/reports/20261127-host-0101/README.md).

## Host limits

| Area | Scope |
| --- | --- |
| `SRUDB.dat` (SRUM) | The native reader exposes the database's columns. Import a Desktop-produced CSV for the exact `SrumECmd` output. |
| Analyst assistance | Desktop contains its historical analyst assistant. Host offers the explicitly configured draft rewrite command documented above. |
| Interface language | English. |
| Erasure | Quick erase performs filesystem deletion. DoD modes verify the final overwrite. SSDs, journaling filesystems and snapshots can retain copies. |
| Access control | Local, single-analyst operation. Bind the Docker port to loopback. |
| Acquisition | Host reads supported images and artifacts. Use dedicated tools for disk imaging, carving, decryption and OCR. |
| Detections | Treat alerts and inferred links as leads and verify them against the original records. |
| Plug-ins and paths | .NET plug-ins run with the user's rights. Windows paths beyond 260 characters may require `LongPathsEnabled=1`. |

[Host status](docs/host/STATUS.md) · [Reader coverage](docs/host/LINUX-READERS.md)

## Editions

| | **Host** | **Desktop** | **Server** |
| --- | --- | --- | --- |
| Status | **maintained** | maintenance ended at 0.7.9, source available to fork | planned |
| Runs on | a Linux container, in a browser | Windows x64 | planned Linux Docker deployment |
| Users | one analyst, on their own machine | one analyst | several analysts at once, on the same case or on different ones |
| Cases | persistent case folders; optional container per case | files on disk | one container per case |
| Access control | none — local use only | none | accounts, roles, audit log |

Host and Desktop share the analysis engine and reader toolchain. Host opens Desktop case
folders. Open newer Host workspaces, including sparse combined analyses, with a current
Host release. The Server edition is a planned collaboration deployment. See the
[Server roadmap](#roadmap).

## Desktop

Maintenance of the Windows Desktop edition ended with Fireblade 0.7.9. Its source
remains in this repository for anyone who wants to fork it and continue developing
a Desktop edition under the project license.

**[Download Fireblade 0.7.9 — Windows x64](https://github.com/23R0534ZXT/kogarasu/releases/download/v0.7.9/Fireblade-0.7.9-win64.zip)** · [Release notes and SHA-256](https://github.com/23R0534ZXT/kogarasu/releases/tag/v0.7.9)

Unzip and run `Fireblade.exe`; Python, Qt, the parsers and the .NET readers are inside the
folder. Windows SmartScreen or Smart App Control may block the unsigned executable. Verify
the download against the SHA-256 in the release notes. See the [Desktop documentation](docs/desktop).

![The Desktop workspace](docs/assets/fireblade-workspace.png)

## Roadmap

[![Kogarasu roadmap. Stabilize Kogarasu Host, deploy collaborative Kogarasu Server, integrate VolWeb for memory analysis, then add the AI analyst assistant.](docs/assets/host/kogarasu-roadmap.webp)](CONTRIBUTING.md)

1. Stabilize and validate Kogarasu Host.
2. Deploy collaborative Kogarasu Server.
3. Integrate **VolWeb** for memory forensics and analysis.
4. Add the AI analyst assistant.

These are planned milestones, not shipped features.

**Help build Kogarasu.** Test the Host on a sample collection, report a reproducible
bug, or contribute a reader improvement, test or documentation change.
[Contributing guide](CONTRIBUTING.md) · [Open issues](https://github.com/23R0534ZXT/kogarasu/issues)


## Repository

The Python package retains its historical name, `fireblade`.

```text
src/fireblade/
  core/        the engine every edition runs: cases, readers, grid, timeline, reports
  web/         the Host: FastAPI service, per-case driver, browser client in static/
  ui/          the Desktop (Qt); frozen, not imported by the Host
  runtime/     bootstrap and resources
  validation/  the Windows qualification harness
config/        the pinned readers and profiles
deploy/host/   building and running the Host
docs/          desktop, host, user guides, development notes
tests/         core, web (including real-browser tests), runtime, ui, fixtures
```

## Develop

For Host development on Linux, use Python 3.12, Node.js for the JavaScript syntax check,
and Chromium for browser tests. From the repository root, install the development dependencies
and run the same format, lint and test checks as the Host workflow.

```bash
python -m venv .venv
. .venv/bin/activate
python -m pip install -e '.[dev,web,browser,pdf]'
python -m playwright install --with-deps chromium
python -m ruff format --check src scripts tests
python -m ruff check src scripts tests
for file in src/fireblade/web/static/*.js; do node --check "$file" || exit 1; done
QT_QPA_PLATFORM=offscreen python -m pytest tests -q --ignore=tests/windows --ignore=tests/ui
```

For a targeted run, `tests/web/test_browser_lifecycle.py` exercises case creation,
import, save and erasure on temporary data. Set `FIREBLADE_CHROMIUM` to use a locally
installed browser. Image-specific checks use the Docker image and reference pack described in
the [Host workflow](.github/workflows/host.yml). [Contribution guide](CONTRIBUTING.md)

## Documentation

- [Host status and verified coverage](docs/host/STATUS.md) · [Host audit against Desktop](docs/host/HOST-AUDIT.md)
- [Host deployment](deploy/host/README.md) · [Linux reader coverage](docs/host/LINUX-READERS.md)
- [Desktop documentation](docs/desktop) · [User guides](docs/guides)
- [Architecture](docs/development/ARCHITECTURE.md) · [Timeline Explorer comparison](docs/development/BENCHMARK-0.4.0.md)
- [Release notes](docs/development/RELEASE-NOTES.md) · [Changelog](CHANGELOG.md)

## License

Kogarasu is distributed under the [MIT license](LICENSE). Bundled readers and third-party
dependencies retain their [respective licenses](licenses/THIRD_PARTY.md).
