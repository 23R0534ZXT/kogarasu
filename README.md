[![Watch From logon to evidence · Kogarasu Host 0.19 · 60 seconds](docs/assets/host/kogarasu-product-cover.webp)](https://23r0534zxt.github.io/kogarasu/demo/)

# Kogarasu Host 0.19

Kogarasu is an open-source digital forensics workspace for incident responders.
Investigate Windows artifacts, Linux logs, disk images and memory captures in one case.
Trace findings back to the original evidence and export client reports in English or French.

[Quick start](#quick-start) · [Watch the demo](https://23r0534zxt.github.io/kogarasu/demo/) · [Feature catalog](https://23r0534zxt.github.io/kogarasu/) · [Discord](https://discord.gg/fgya5rSsnU)

[![Latest release](https://img.shields.io/github/v/release/23R0534ZXT/kogarasu)](https://github.com/23R0534ZXT/kogarasu/releases/latest) [![Host validation](https://github.com/23R0534ZXT/kogarasu/actions/workflows/host.yml/badge.svg?branch=main)](https://github.com/23R0534ZXT/kogarasu/actions/workflows/host.yml) · [AGPL v3](#license)

## Kogarasu Host 0.19.1

[Get the release](https://github.com/23R0534ZXT/kogarasu/releases/tag/v0.19.1) · [Release notes](docs/development/RELEASE-NOTES.md) · [Validation](docs/validation/reports/0.19.1.md)

**Who signed in to WS-LAB-01 at 09:00?** [Watch the one-minute investigation](https://23r0534zxt.github.io/kogarasu/demo/)
with English or French subtitles, then [try the same 80 records](#try-a-first-case).
Follow one row from a CSV through the timeline and into a report.

Host 0.19 protects the current session
when it cannot read the full recovery history and checks the analysis count before saving or
archiving a case. If the inventory is incomplete, investigate the missing files before retrying.

In 0.19.1, the Host update banner displays and copies the command in the [update instructions](#operate-the-container).

**Upgrading from 0.18.x?** Back up the case library and any external evidence first.
Use the [update instructions](#operate-the-container) and verify your cases after reopening.
For a reproducible installation, replace the `:latest` suffix with `:0.19.1`
in the command below. Host and Driver ship together. The legacy Windows Desktop stays at 0.7.9.

## Quick start

Kogarasu Host runs in Docker on **Windows, Linux and macOS**, with the interface in your browser.
Use Docker Engine on Linux or Docker Desktop with Linux containers on Windows and macOS.
The published image is `linux/amd64`. On Apple Silicon, add `--platform linux/amd64` to
`docker run` to run it under emulation.

Host serves one local analyst. The loopback binding keeps the interface on that workstation.

### Ubuntu / Debian (including a fresh VM)

Paste the following block into a Bash terminal. If Docker is missing, it installs the
distribution's `docker.io` package using APT and enables the Docker service. If Docker
is already installed, it skips installation and starts the system Docker service only
if the daemon is not running. You may be asked for your sudo password.

```bash
(command -v docker >/dev/null 2>&1 || (
  sudo apt-get update &&
  sudo apt-get install -y docker.io &&
  sudo systemctl enable --now docker
)) &&
(sudo docker info >/dev/null 2>&1 || sudo systemctl start docker) &&
sudo docker run --pull always -d --name kogarasu --restart unless-stopped \
  -p 127.0.0.1:8080:8080 \
  -v "$HOME/kogarasu-cases:/data/cases" \
  -v kogarasu-plugins:/data/plugins \
  ghcr.io/23r0534zxt/kogarasu:latest &&
echo "Kogarasu is starting at http://localhost:8080"
```

This command is for Ubuntu/Debian with APT, sudo and systemd. It does not remove an
existing Kogarasu container. To update it, use the instructions in
[Operate the container](#operate-the-container).

### Other platforms / Docker already configured

If you use Docker Desktop on Windows, macOS, or an existing Docker configuration
(including rootless Docker), start Docker and use:

```bash
docker run --pull always -d --name kogarasu --restart unless-stopped -p 127.0.0.1:8080:8080 -v "$HOME/kogarasu-cases:/data/cases" -v kogarasu-plugins:/data/plugins ghcr.io/23r0534zxt/kogarasu:latest && echo "Kogarasu is starting at http://localhost:8080"
```

Open <http://localhost:8080>. Case folders are under `$HOME/kogarasu-cases`. Docker keeps
presentation plug-ins in the named volume `kogarasu-plugins`. On Linux, use `sudo docker`
if your account requires it. On Windows PowerShell, use `"${HOME}/kogarasu-cases:/data/cases"`
for the case mount. On Windows PowerShell 5.1, omit the trailing `&& echo ...`
(PowerShell 7 supports it). The startup message confirms the container was launched;
check readiness and the running version at <http://localhost:8080/health>.

### Air-gapped forensic workstations

For an isolated Linux x86-64 workstation, use the offline package links in the
[release notes](https://github.com/23R0534ZXT/kogarasu/releases/latest).
Download the archive and its matching `.sha256`. A correction to an existing
release includes a revision in the package name, for example
`kogarasu-offline-v0.16.6-r3-linux-amd64.tar.gz`. Transfer both files,
verify the SHA-256, extract and run `bash install.sh` with a preinstalled local
Docker Engine. No registry, package manager or model download is used.
See the [offline installation, prerequisites and update guide](deploy/offline/README.md).

### Try a first case

1. Save [demo.csv](examples/demo.csv) with GitHub’s **Download raw file** control. On the
   Host start screen, select **New case…**, enter a name and choose **Create**.
2. Select **Import evidence → Import a file… → Choose a file…**. Open the CSV, inspect the
   preview and select **Import**. The **Analyses** grid contains 80 records from `WS-LAB-01`.
3. In **Analyses**, leave the search scope on **This grid**, enter `Interactive logon` and
   press Enter. The grid shows 20 matching events. Open **Row details** to inspect the
   fields of a selected record.
4. Select the **09:00:00** row. Check `alice`, event `4624` and `WS-LAB-01` against
   the source. Add a bookmark note and reopen the row from **Bookmarks**.
   The record identifies the account. Establishing who used it requires more evidence.

For a larger exercise, the [Windows 11 sample collection](https://github.com/23R0534ZXT/kogarasu/releases/download/test-pack-v2/Fireblade-Sample-Collection-2026-11-18.zip)
contains 183 event logs, Amcache, 60 Prefetch entries and 251 scheduled tasks.
Additional fixtures are available in the [discovery pack](https://github.com/23R0534ZXT/kogarasu/releases/download/test-pack-v1/Fireblade-Test-Pack-v1.zip)
and [raw artifact pack](https://github.com/23R0534ZXT/kogarasu/releases/download/raw-artifacts-v1/Fireblade-Raw-Artifacts-v1.zip).

### Operate the container

| Task | Action |
| --- | --- |
| Check startup | Run `docker logs kogarasu` and check the version reported by `/health`. |
| Stop or resume | Run `docker stop kogarasu` or `docker start kogarasu`. |
| Update Host | Run the command below. Press Enter to skip adding disks. |
| Add an import disk | Mount the disk in Linux, then run the same command below and select its number. This also works when Host is already up to date. [Storage setup guide](deploy/host/README.md#add-a-mounted-partition-on-linux) |
| Reconnect an import disk | Remount the original disk at the same path, then use the reconnection command below with its existing destination name. |
| Select a version | The `:latest` tag follows stable releases and their qualified corrections. For a repeatable deployment, use the pinned image tag in the release notes. The `:edge` tag follows `main`. |
| Work offline | Use the [air-gapped release package](deploy/offline/README.md): transfer, verify, extract and install without a pull. |

**Use the same command to update Host or add a disk for imports.** For the online
Host installed with **Quick start**, run it in Bash on the machine that runs Docker.
When adding a disk, mount it in Linux first (for example through the file manager).

```bash
curl -fsSLo kogarasu-update.sh https://raw.githubusercontent.com/23R0534ZXT/kogarasu/main/deploy/host/update.sh && bash kogarasu-update.sh
```

Use `sudo bash kogarasu-update.sh` in place of `bash kogarasu-update.sh` if your Docker commands require `sudo`.
From a repository checkout, the same command is `bash deploy/host/update.sh`.
Choose what to do when the script lists mounted partitions:

- **Update only:** press Enter without selecting a disk.
- **Add one or more disks:** enter their numbers, separated by spaces. The script
  connects the selected partitions to Host, even if it reports that the image is
  already up to date. Then click **Refresh destinations** in the import dialog.

The script compares Docker image IDs, so it detects corrections published under
the same version number. It keeps existing case, plug-in and import destination mounts.

**Reconnect a disk after a disconnection:** remount the original disk at the same
Linux path. After downloading the current script with the command above, run it
with the destination's **existing name** and mount point. For example:

```bash
bash kogarasu-update.sh --add-destination Data /mnt/data
```

Replace `Data` and `/mnt/data` with your configured name and Linux mount point.
This reconnects the existing destination even when the image is already up to date,
keeping its imported files and case references. Click **Refresh destinations** afterwards.

An already stopped Host stays stopped. For the Driver, offline installations and custom `docker run` options, see the [deployment guide](deploy/host/README.md#upgrade-to-a-new-release).

The optional update notice checks GitHub's public releases API and caches the result for
six hours. Review changes in the [published release notes](https://github.com/23R0534ZXT/kogarasu/releases).

## Workspace preview

Kogarasu takes its name from the Japanese sword **Kogarasu Maru (小烏丸)**.

### Network diagrams and artifact reviews

Lists, toolbars and property panes follow the active palette without changing saved cases, diagrams or reports.

**Findings → Attack graph → My graphs**: draw a network from a template or a blank canvas, import custom components, link nodes to evidence, and save or export in SVG/PNG.

[![A segmented training network in My graphs, with a custom Team appliance symbol connected to its gateway](docs/assets/host/my-graphs-network.webp)](docs/assets/host/my-graphs-network.webp)

[Open the exported network diagram (PNG)](docs/assets/host/network-inventory-export.png)

<details>
<summary>View the same saved diagram in the dark theme</summary>

[![The segmented network in the dark theme, with the selected Team appliance and its component properties](docs/assets/host/my-graphs-network-dark.webp)](docs/assets/host/my-graphs-network-dark.webp)

</details>

| Hide a grid column | Resume an artifact review |
| --- | --- |
| Drag a data-column header to the strip at the top of **Analyses**. The strip names the column before you release it. Use **Hidden columns** to restore it. | Open the floating **Checklist** in the top-right corner of any workspace. Review the artifact families present in the case alongside the 35 guide checks by platform, status or follow-up; jump to related evidence and use **Save and next**. |
| [![Dragging the Collector column to the hide target above a synthetic process inventory](docs/assets/host/grid-drag-to-hide.webp)](docs/assets/host/grid-drag-to-hide.webp) | [![Synthetic case checklist showing flagged artifact reviews, status counts and related evidence areas](docs/assets/host/checklist-review-queue.webp)](docs/assets/host/checklist-review-queue.webp) |

### Client report studio

Confirm observations in **Actions & tracking → Investigation log**, then open **Case → Client report drafts…**. Prepare, edit, review and deliver client reports without leaving Kogarasu.

[![Editing two confirmed observations in Kogarasu, with the source file and row beside each observation, section controls above and saved revision at right](docs/assets/host/report-studio.webp)](docs/assets/host/report-studio.webp)

| Prepare | Edit | Review | Deliver |
| --- | --- | --- | --- |
| Set scope, analyst and language; preview confirmed observations with source citations. | Format text and tables, reorder sections and insert page breaks. | Mask sensitive values or replace them with aliases; refresh the saved preview. | Export PDF, HTML, DOCX or editable ODT. Import a revised ODT as a separate draft. |

Only confirmed observations enter the chronology. Raw alerts, false positives and unresolved records remain in the technical case. Optional detection summaries are labelled unvalidated.

| Review the scope before creating a draft | Check the masked copy before delivery |
| --- | --- |
| [![A synthetic case review counts two cited observations and shows why other records stay in the investigation](docs/assets/host/report-studio-scope.webp)](docs/assets/host/report-studio-scope.webp) | [![Client preview with a synthetic client alias, the review acknowledgement and four export formats](docs/assets/host/report-studio-delivery.webp)](docs/assets/host/report-studio-delivery.webp) |

## One container per case

Two **local, single-analyst** deployment modes: the quick start uses one Host container; the optional Driver creates individual case containers on demand.

```mermaid
flowchart TB
    Analyst["Analyst · browser"]
    subgraph Single["Standalone Host · quick start"]
        H["Host container<br/>UI · API · engine · readers"]
        H --> L[("Case library<br/>Cases A, B, C")]
        H --> P[("Plug-in volume")]
    end
    subgraph Multi["Driver · one container per case"]
        D["Driver container<br/>Case library · reverse proxy"]
        Docker["Docker engine"]
        D -.->|Docker socket| Docker
        subgraph Network["Case network · no published case ports"]
            CA["Case A container"]
            CB["Case B container"]
            CC["Case C container"]
        end
        D -->|/case/id-a/| CA
        D -->|/case/id-b/| CB
        D -->|/case/id-c/| CC
        Docker -.->|Lifecycle| CA
        Docker -.->|Lifecycle| CB
        Docker -.->|Lifecycle| CC
        CA --> VA[("Volume A")]
        CB --> VB[("Volume B")]
        CC --> VC[("Volume C")]
        D --> Cert[("Certificates<br/>outside case volumes")]
    end
    Analyst -->|127.0.0.1:8080| H
    Analyst -->|127.0.0.1:8080| D
```

| Standalone Host | Driver |
| --- | --- |
| One container, persistent case folders, searches across cases. | Each case has its own application container and dedicated volume. Only the Driver uses the Docker socket (privileged host access). |

[Driver deployment and upgrade guide](deploy/host/README.md#one-container-per-case) · Case storage survives container recreation. Collaborative Server is planned, not yet shipped.

## Investigation workflow

```mermaid
flowchart LR
    A["1 · Collect<br/>Files · folders · disk images"] --> B["2 · Parse<br/>Readers · provenance · hashes"]
    B --> C["3 · Analyse<br/>Filter · group · bookmarks"]
    C --> D["4 · Correlate<br/>Timeline · findings · graphs"]
    D --> E["5 · Document<br/>Actions · observations · report"]
    E --> F["6 · Hand off<br/>Portable case · export"]
    D -->|Verify source| C
```

| Workspace | What you can do |
| --- | --- |
| **Imports** | Inventory evidence, parse recursively nested ZIP/TAR archives, reuse verified passwords during the active import, monitor progress and partial results. |
| **Analyses** | Filter, group, tag, edit notes, pin or hide columns, review bookmarks from this grid or the whole case, and add indicators from cells. |
| **Timeline & Findings** | Reconstruct events, hunt IOCs, compare Hayabusa alerts with original EVTX, inspect process lineage and evidence-backed correlations. |
| **Checklist** | Review 35 artifact and investigation checks from every workspace; drill into persistence, execution, impact and related evidence. |
| **Actions & tracking** | Manage observations, hypotheses, actions, owners, machines, accounts and client-level follow-up. |
| **Reports & handoff** | Deliver cited client reports, incident forms, workbooks or portable cases with verified hashes. |

<details>
<summary>Investigation controls and evidence handling</summary>

- Right-click a file in the artifact tree and choose **Delete imported file…** to
  remove its case-owned copy, including copies on attached import disks. Confirm
  the filename first. Views that only use this file close; shared grids stay open.
  Parsed analyses and the recorded hash stay in the case;
  originals outside case storage and files changed since import are protected.
- Click a square to the left of **Note** to cycle High, Medium, Low and False positive. Ctrl-click squares to select individual rows, or Shift-click another square to select a range. Click one selected square to apply or clear a quick tag for the whole selection. Alt-click toggles a bookmark. Customize quick tags with the star in the grid header.
- **Tagged rows** in Graph scope filters observations and links successive tagged rows on the same machine within 30 minutes. These associations are leads, not conclusions. Export the displayed page as PNG. Process, file and network correlations use recorded process identity on the same host and disclose scan limits.
- Save sessions to retain tabs, filters and column display. **What launched this process?** opens recorded lineage and supporting rows. Under **Hypotheses…**, link observations for and against a question and track pending checks.
- **Close case** preserves the library entry. **Quick erase** removes files; DoD modes overwrite and verify the last pass. Certificates (HTML and Word) remain outside the case. Snapshots, SSDs and growing virtual disks may retain copies; see [erasure limits](docs/host/STATUS.md).

</details>

### Actions & tracking

| Tab | Workflow |
| --- | --- |
| **Actions** | Use **Add action** to capture the next task, or **New action with details…** to set the assignee, due date, machine and ticket immediately. Use **Open only** or **Overdue** to review the queue. Choose **Same client** to include cases with the same recorded client name. |
| **Indicators** | Paste one IP, domain, URL or hash per line. To keep evidence provenance, right-click the original grid cell and choose **Add as indicator**. Select an IOC to update its status or use **Hunt selected** to scan the open case. Use the source links to review where the value was observed. |
| **Machines & accounts** | Record the hostname as it appears in the evidence and add the IP, OS and supporting notes. Use **Compromised** for reviewed findings and **Observations** to open the log filtered to the recorded hostname. |
| **Investigation log** | Quick tags, tagged rows and imported bookmarks create observations. Review the suggested description, original record and correlation links before setting the confidence and verdict. **Create follow-up action…** links a new task back to that observation. The search, machine, tag and false-positive filters also apply to Word and XLSX exports. |

Choose **Spreadsheet** in **Investigation log** to edit the same observations in a
grid; **Log** keeps the detailed journal available. Double-click a cell or press
**F2**, then **Enter** to save, **Shift+Enter** for a new line or **Escape** to cancel.
Use the value bar to edit a selected cell and press **Enter** to save it.
**Wrap text** is on by default: long text wraps and rows grow to fit. Turn it off
for single-line cells with an ellipsis, or drag a column's right edge to widen it.

- **Shift-click** selects a rectangular range; **Ctrl-click** (**Cmd-click** on macOS)
  adds cells. Row numbers and column letters select whole rows or columns across
  the current filters. Arrow keys navigate; **Tab** continues on the next row.
- **Ctrl+C / Ctrl+X / Ctrl+V** copy, cut and paste tab-separated data, including
  quoted multiline cells. Pasting one value into a selection fills its editable
  cells. **Delete** clears cells and **Ctrl+D** fills down from the top row.
  **Ctrl+Z / Ctrl+Shift+Z** undo and redo sheet edits in the current browser/Host session.
  On macOS, use **Cmd** instead of **Ctrl**. A rejected paste saves no cells.
- Click a column name to sort; **Shift-click** adds another sort. The boxes below
  the headers filter individual columns. **Columns…** renames, reorders, hides,
  freezes and resizes columns; drag headers or their right edges for quick changes.
  **Add column…** creates a saved custom text column, up to 32 per case.
- Cell values and column settings save in the case. **Saved** confirms a write;
  concurrent changes are refused with a message. **Observation details…** opens
  the existing full editor. Source links are read-only and open the original record.
  Custom values are included in **Follow-up XLSX**; **Export sheet CSV** exports
  the visible columns and filtered, sorted rows. Text remains literal; the sheet
  does not evaluate formulas or connect to Google.

Description suggestions use local event fields and exact case-wide matches, including available closed analyses. PowerShell, Sysmon, Windows authentication and persistence, network, DNS, HTTP, endpoint and Linux activity have rules that explain the evidence in a short sentence. Process, parent, script-block and logon references require a matching recorded host. Repeated IPs, domains, URLs and hashes identify shared values. A detection with a command-and-control label remains a lead to verify. Use **Refresh case correlations** after importing additional evidence to update the context alongside the saved description. **Use case summary as description** copies the suggestion into the editor for review before saving.

## Investigation layouts

```mermaid
flowchart LR
    S["Parsed source records"] --> A["One grid per file"]
    S --> B["One grid per artifact family"]
    S --> C["One combined grid"]
    B <-->|Split / reassemble| A
    A --> T["Shared timeline"]
    B --> T
    C --> T
```

All layouts preserve original fields, source provenance, notes and row marks. Change layouts without re-importing; a family split reuses the timeline index. Progress reflects completed work; large cases may take minutes or longer.

| Tool | Controls |
| --- | --- |
| **Grid & grouping** | Drag headers to reorder, group or hide. Pin columns; automatically hide empty fields for the current filter. Group counts, parent navigation, Ctrl+M / Ctrl+K to expand/collapse. |
| **Bookmarks** | One entry point for the current grid or entire case. Filter by evidence, source and note status; edit notes directly or jump to the source row. |
| **Search & navigation** | This grid / In this case / Across cases (standalone). Previous / Next matches, Go to…, Copy evidence link and Back. Find commands and customize shortcuts through Help. |
| **Source clocks** | Choose a display zone at case creation; retain source timestamps, assumed offsets and UTC instants. |
| **Timeline** | Click bars or events to inspect source rows; search, sort, group, tag or edit notes directly. Toggle source visibility in the UTC legend. |
| **Workspace** | Move or hide the artifact tree and row details, dock the timeline beside Analyses, choose a theme. |
| **RECmd** | Group by category, rule, hive or collected file; inspect batch and hive provenance in Row details. |

Background jobs show progress and parser messages, with Stop when supported. Resume interrupted imports from **Imports → Resume import** (keep original evidence accessible); **Resume investigation** restores the last analysis opened in this browser, open observations and diagnostics. [Host status and verified coverage](docs/host/STATUS.md).

## Import source and resources

| Source | Handling |
| --- | --- |
| File or archive | Upload progress, content-based archive and encryption detection, recursive reading, password prompts and in-job reuse. Resume a waiting unlock in **Imports → Unlock archive**. Select a CatScale or Linux log archive in **Imports → Archive members…** to inspect nested paths and individual reading outcomes. |
| Folder or disk | Choose workers based on Docker CPU/memory limits; see storage estimates before parsing. |
| Workbook (XLS, XLSX, XLSM) | Choose a worksheet, read rows, index and publish with progress updates. |

Evidence is inventoried with reader results, including partial or unreadable files. Independent files are parsed in parallel within resource limits.

Selecting several local files or folders keeps their original locations. Overlapping selections do not inventory the same path twice; browser-uploaded selections retain their relative folders and reader-sensitive names. **Files inventory** means metadata and a source fingerprint, not an interpretation of every binary structure. Workbooks found inside a mixed folder are inventoried; open the workbook separately to choose its worksheet. CSV options apply to source data, not to the UTF-8 tables generated by other readers.

Mapped SQLite readers (SQLECmd and WxTCmd) export their configured records. In **Imports → Read again**, choose **SQLite (raw tables)** to examine the ordinary database tables independently without replacing the specialized analyses. Table labels, source hashes and adjacent transaction companions are retained. Incomplete or unreplayed transaction data is reported; this does not promise deleted-row recovery. Explicit text, HTML and PDF readers are also available; PDF reading requires an existing text layer, not OCR.

Leave a collection compressed or encrypted: **Import a file** and **Parse a folder** both recurse through mixed and nested containers. Format signatures take priority over misleading file extensions. The Host includes ZIP (AES and traditional encryption), 7z and RAR3/RAR5 (including encrypted headers), TAR, standalone GZIP/BZip2/XZ/LZMA/Zstandard/LZ4, CAB, CPIO, AR, XAR, ARJ, LZH, Unix Compress and RPM readers. OpenPGP and age password or recipient-key envelopes are decoded before the next reader runs. The OpenSSL `enc` dialog asks for the acquisition cipher/KDF profile; its CBC output is explicitly marked unauthenticated and should be checked against acquisition hashes.

For split 7z/ZIP or multi-volume RAR, keep the adjacent volumes together in the selected files or folder; the reader associates them and records their hashes. Passwords are requested only when necessary and successfully verified passwords are reused for the current import. For recipient encryption, supply the corresponding private identity file locally and its passphrase if needed; identities are not recorded in cases. **Skip protected archive** retains its evidence and continues other inputs, while **Cancel** stops the import. CatScale imports preserve directory/link dispositions and decode journals and sparse `lastlog` records without expanding zero-filled holes. Corruption, missing volumes, unavailable keys, unsupported format variants and resource limits are reported without silently treating incomplete evidence as fully read.

<details>
<summary>Import workflow screenshots</summary>

![Import evidence chooser with file, folder and disk options](docs/assets/host/host-import-source.png)

![Folder import with the recommended three workers selected](docs/assets/host/host-import-folder-workers.png)

![Disk analysis with the maximum four workers selected](docs/assets/host/host-import-disk-workers.png)

</details>

Storage estimates account for browser staging and the logical image size when available. In VMware, also check the physical host or datastore: guest free space does not guarantee room for VMDK growth and snapshots. See [storage planning](deploy/host/README.md#storage-for-imports).

## Explore a disk image

Mount the directory containing the image and all its segments read-only by adding
`-v /path/to/images:/evidence:ro` to the Docker command. Open a case and select
**Disk explorer**. Enter the container path, such as `/evidence/disk.E01`, then
select **Open image** and choose a file system. Supported sources include E01 and raw
(`.raw`, `.dd`, `.img`) images, numbered RAW sets starting with `.000` or `.001`,
and self-contained VHD, VHDX, VDI, QCOW2 and VMDK images. Virtual disk chains, snapshots
requiring a parent or external extents must first be exported as a complete image.
For a split EWF image, open the first `.E01` segment and leave the other segments beside it.
For numbered RAW, keep every consecutive segment together; a missing final segment cannot
be inferred from names alone. Use the folder tree, breadcrumb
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

## Recover deleted files and carve candidates

Open **Files & recovery** to extract deleted filesystem entries through Sleuth Kit
or carve 17 recognized image, document, archive, executable and forensic-artifact structures from the whole logical image. Recovery accepts
RAW and EWF images, including their numbered segments, and retains source fingerprints,
original paths/inodes or byte offsets, output SHA-256 hashes and per-file warnings.
Choose file and byte limits before starting; cancellation and limited runs retain
their completed outputs and honest status in the case and portable handoffs.

Carved candidates are not validated documents, and deleted bytes may have been
overwritten, fragmented or discarded by TRIM. Filter files by family, inspect the graphical or text/hex preview and use
verified attachment downloads for further analysis. See the [recovery guide](docs/host/RECOVERY.md)
for source support, filesystem and EWF limits, storage budgets and result meanings.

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

The [0.19.0 audit](docs/validation/reports/0.19.0.md) covers the upgrade from 0.18.4,
case integrity checks and browser workflows. For the exact container pair and offline
package, see the [Host containers runs](https://github.com/23R0534ZXT/kogarasu/actions/workflows/containers.yml).
The reports below describe earlier releases and their own data sets.

The 0.16.4 qualification documents the repository-wide review, independent regression cases and the local and CI qualification scope. The 0.16.3 qualification covers the report studio, the rules for including evidence in client reports, the diagram editor, the grid and the artifact review queue. [0.16.4 qualification](docs/validation/reports/0.16.4.md) · [0.16.3 qualification](docs/validation/reports/0.16.3.md) · [0.16.2 qualification](docs/validation/reports/0.16.2.md)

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
| Acquisition | Host reads supported images and artifacts and offers bounded file-type candidate carving. Use dedicated tools for disk imaging, broader recovery, decryption and OCR. |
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

## Previous releases

See the [changelog](CHANGELOG.md) and [full release notes](docs/development/RELEASE-NOTES.md) for version history.

<details>
<summary>Highlights from 0.16.4 to 0.17.9</summary>

### 24-hour timestamps and filter history cleanup in 0.17.9

The analysis grid displays AM/PM timestamps in 24-hour format and sorts
them chronologically in both directions. Hover over a converted cell to
see the original value.

In **Filter history**, use **Delete** to remove one entry or **Clear history**
to empty the current grid’s history. Applied filters stay active.

Open **Help → Keyboard shortcuts** to assign **Unpin left** and **Unpin right**
or find shortcuts for row selection, text wrapping and the grid timeline.

### Row selection and filter exports in 0.17.8

Right-click a cell and choose **Select entire row** to select its row. Use
**Ctrl+click** (**Command+click** on macOS) to add or remove a row from the
selection. Use **Ctrl+Alt+click** (**Command+Option+click** on macOS) to add
individual cells to a selection.

In **Filter history**, use **Export** for a single filter or **Export history**
for all saved filters in the grid. The JSON includes each filter’s conditions,
column names and active status.

### Filter history in 0.17.7

Kogarasu saves applied column filters and advanced expressions for each grid.
Open **Filter history** to see what is active, reuse a previous filter, or edit
an advanced expression in the filter builder. The history stays with the case
when you close the browser or reopen an analysis.

### Search results and Timeline grids in 0.17.6

**All matches · overview** uses the Analyses grid across sources and cases.
Scroll through the matches, sort and group them, filter each column and open
the original evidence row directly.

Choose **Analyses grid** in **Timeline** to use the same controls for events
in the current scope. The chart, lanes and source clocks stay available.
When a timeline builds in the background, you can continue browsing and
filtering open analyses.

### Explore memory evidence in 0.17.5

Open **All plugin records** in **Explore** to search and browse published plugin
grids from the selected run or all runs for the same capture. Filter by plugin
result, search across fields or find records sharing a process ID. Open any
available match at its source row or bring it onto the graph. The graph and
record browser load results page by page.

**Investigate** groups secondary image actions in **Image tools** and makes
plugin results easier to scan and filter. Return from a result grid to its
plugin, or jump back to the same selection in **Explore** after opening evidence.

### Memory investigation in 0.17.4

**Investigate** opens plugin results in the native analysis grid. **Explore**
maps process relationships and linked artifacts. **Extracted files** lists
files from the selected run or all runs for the image.

The **Artifacts** tree names memory collections after the image and labels
each result with its plugin name. Expand a branch to see all its artifacts.

### Forensic timestamps in 0.17.3

**Timeline** recognizes more timestamp columns and export formats, including
`Process Creation Time` and dates such as `December 11, 2026 at 01:18:58`.
Open **Source clock** to inspect the original value, its UTC conversion and
the offset applied. You can set the source time zone for values without an
offset and choose the order for ambiguous numeric dates.

### Search results and analysis timelines in 0.17.2

**Search results** opens the matching records in the same grid as **Analyses**.
Choose a source to work with its own columns, group rows, sort, filter or export.
**All matches · overview** shows hits across sources in one place.

Use **Timeline** above an analysis grid to see the dates of the open source.
Click a bar to browse records in that interval and select a row in the grid.
The panel follows the analysis when you open another artifact.

### Analysis grid in 0.17.1

Use **Wrap text…** next to **Source details** to show long values on multiple
lines for a column, the current grid or the entire case. Right-click a column
header or a cell to wrap it directly. The browser remembers these choices for
each case.

Click the arrow at the left of a record to select the whole row. Shift-click
selects a range, and Ctrl-click adds or removes an individual row. Scroll wide
grids sideways with your trackpad or with Shift and the scroll wheel.

The release also fixes `WindowStations`, `DeskScan`, `Desktops` and `Windows`
when analysing interactive Windows 10 sessions. [Windows memory qualification](https://github.com/23R0534ZXT/kogarasu/actions/runs/49916446052)

### Memory forensics in 0.17.0

Open a case and select **Memory → Add image…**, or use **Analyse as memory
image…** on an imported file. Attach or upload a Windows or Linux memory image,
including images stored in supported archives. Select **Symbols…** to import
matching ISF files or symbol packs, then choose plugins in **Run analysis…**.
Use **Select all** to choose every available artifact plugin in one action.

- Sort, filter and group plugin results in the native analysis grid, or export them as CSV.
- Follow process, network and file relationships in **Explore** and jump to their evidence rows.
- Review memory events in **Timeline**, scan with case-local YARA rules and export indicators as STIX.
- Retain the source fingerprint, archive member and analysis provenance in the case and portable handoffs.

The **Memory** workspace is included in the Host image run by the existing [Quick start](#quick-start).

### Import destinations and faster collections in 0.16.7

Choose a mounted partition or external drive in **Destination** when importing a
file or folder. A case can contain imports stored on several drives. Reconnect
a drive under its registered name to reopen its analyses or resume an import.
Text parsing and collection indexing do less repeated work. [Mounting a destination](deploy/host/README.md#storage-for-imports)

### Collection imports and wide grids in 0.16.6

New imports open by artifact family. You can inspect verified records while the
import runs and see a read-only preview when you first build the combined grid.
On the same public 50,100-file folder, import time fell from 424.52 to
358.52 seconds in paired browser runs. The first combined grid took 50.085 seconds
for 2,391,756 rows and 146,003 fields. [Release notes and comparison conditions](docs/development/RELEASE-NOTES.md)

### Large collection performance in 0.16.5

Large folders are imported with bounded parallel work and cheaper provenance-preserving
checkpoints. The artifact-family and combined layouts use native, compact materialization
and reuse verified grids on subsequent switches, rather than rebuilding the entire
collection. The browser and Desktop source now render bounded grid/tree windows.

See the [performance qualification](docs/validation/reports/large-collection-performance.md)
and [reproducible collection benchmark](docs/development/BENCHMARK-COLLECTION.md). The
qualification includes genuine Windows artifacts and large synthetic scale tests, but
does not claim an end-to-end physical 100 GB folder test on the 32 GiB development VM.

### Reliability and offline operation in 0.16.4

The maintenance release incorporates the earlier Host corrections, a repository-wide reliability review and the air-gapped Host distribution. It improves evidence import and provenance, case continuity, investigation and report workflows, and reader and qualification tooling. See the [release notes](docs/development/RELEASE-NOTES.md), [qualification record](docs/validation/reports/0.16.4.md) and [offline installation guide](deploy/offline/README.md).

</details>

## Discord community

**[Join the Kogarasu Discord](https://discord.gg/fgya5rSsnU)** — try a sample case, report issues, share DFIR workflows and collaborate on improvements.

## Documentation

- [Host status and verified coverage](docs/host/STATUS.md) · [Host audit against Desktop](docs/host/HOST-AUDIT.md)
- [Host deployment](deploy/host/README.md) · [Linux reader coverage](docs/host/LINUX-READERS.md)
- [Desktop documentation](docs/desktop) · [User guides](docs/guides)
- [Architecture](docs/development/ARCHITECTURE.md) · [Timeline Explorer comparison](docs/development/BENCHMARK-0.4.0.md)
- [Release notes](docs/development/RELEASE-NOTES.md) · [Changelog](CHANGELOG.md)

## License

Starting with 0.17.10, Kogarasu is distributed under the
[GNU Affero General Public License, version 3](LICENSE) (AGPL-3.0-only).
Copyright © 2026 Maxime Maurin. Earlier releases carry their
[original MIT license](licenses/Kogarasu-MIT.txt). Bundled readers and
dependencies retain their [respective licenses](licenses/THIRD_PARTY.md).

Each [release](https://github.com/23R0534ZXT/kogarasu/releases) provides the
corresponding source archive for its Docker images and offline package.
