# Files & recovery

Open a case and select **Files & recovery** to recover deleted filesystem entries
or carve file candidates from an acquired disk image. Mount the directory containing
the image read-only, including every segment, for example
`-v /path/to/images:/evidence:ro`. Enter the container-visible path in **Image on Host**.
Recovery reads the image and writes its receipts and outputs inside the case.

## Graphical workflow

The workspace keeps Kogarasu's Qt-style toolbar, group boxes and split panes.

1. In **Source image**, select an image already attached to this case, or expand
   **Use another image…** and enter its mounted path.
2. Select **Recover deleted files** or **Find by file type**. Deleted-file recovery
   checks partitions when needed; one partition is selected automatically, while
   multiple partitions require an explicit choice in the graphical partition list.
   For file-type recovery, select whole families or expand a family to choose formats.
3. Select **Start recovery**. Use **Jobs** for progress and Stop. **Advanced options**
   retains manual partition geometry and all file/count/storage limits.
4. Filter the result list with **Images**, **Documents**, **Archives**, **Executables**
   or **Artifacts**. Select a row to inspect **Preview**, **Text**, **Hex** or **Details**.
   Original paths, inodes, byte offsets and SHA-256 remain available in Details.

**New recovery** reopens the setup pane. On narrow screens the setup folds away after
an operation so results and the inspector have room. The run selector, refresh,
verified downloads and JSON manifests remain available.

## Sources and methods

| Method | Scope and support |
| --- | --- |
| **Deleted filesystem entries** | Sleuth Kit lists deleted file entries and extracts their accessible content from the selected filesystem. Set **Partition sector offset** and **Sector size**, or use **Find partitions** and select a detected partition. The offset is measured in sectors, not bytes. |
| **Whole-image file carving** | Scans the logical image from byte zero for the recognized file structures below, including allocated data. Select the candidate formats to retain. This mode does not restrict its scan to filesystem-unallocated space. |

### Recognized carving formats

| Family | Structures |
| --- | --- |
| Images | PNG, JPEG, GIF, BMP |
| Documents | PDF, RTF |
| Archives and document containers | ZIP (including Office Open XML containers), RAR 4/5, 7-Zip, GZIP |
| Executables | PE (Windows EXE/DLL/SYS), ELF32/64 executable/shared object |
| Forensic artifacts | SQLite databases, Windows EVTX, REGF registry hives, uncompressed Prefetch, LNK shortcuts |

All 17 formats are selected initially; family checkboxes and individual format
checkboxes share the same selection. Deleted filesystem extraction is independent
of file type and can recover other types when their entries and bytes survive.
Signature carving needs recognizable structure: it cannot infer a reliable end for
every arbitrary file or reconstruct overwritten data.

Framing uses signatures, container records or declared extents. It does not execute
an executable, follow a shortcut, extract archive members or validate a finding.
PNG framing follows chunk lengths through a zero-length IEND chunk, so IEND-like
bytes inside IDAT or ancillary metadata do not terminate the file. A truncated
chunk or checksum remains partial; the framing does not validate chunk checksums
or decoded pixels. JPEG framing follows segment lengths and entropy-coded scans,
keeping EXIF thumbnails, comments and other metadata within the outer image.
An embedded thumbnail's EOI marker does not terminate the outer JPEG. These
structural boundaries do not establish content integrity or authenticity.
PE DOS-to-PE header offsets must fit the 8 MiB metadata budget. ELF extended
numbering remains partial. PE/ELF overlays may be absent. PDF framing stops at the
first EOF marker, so later incremental revisions may be absent. Office Open XML is recovered as a ZIP container;
the original DOCX/XLSX/PPTX name is not inferred. ZIP64, split ZIP and
data-descriptor streams remain partial candidates;
embedded coherent directory records can make their retained end ambiguous. RAR
with encrypted headers remains partial; encrypted payloads are copied as opaque
bytes when clear header sizes allow framing, without decryption. GZIP carving retains
one member with a 128 MiB discarded-expansion budget. Compressed MAM Prefetch, registry
transaction logs, SQLite WAL/journal files and other unlisted formats are not framed
by this catalog; their bytes may still be recoverable through deleted file entries.

Both methods accept RAW images (`.raw`, `.dd`, `.img`), consecutive numbered RAW
sets beginning with `.000` or `.001`, and EWF images beginning with `.E01`.
Keep all segments beside the first segment. Detected gaps are refused; filenames
alone cannot prove that the final RAW segment is present. Retain the acquisition
manifest when completeness matters. Other disk containers supported by **Disk
explorer**, such as VHD, VHDX, VDI, QCOW2 and VMDK, must first be acquired or exported
as a supported complete image. Recovery does not accept physical device paths.

Sleuth Kit determines filesystem support. Its installed build can recognize formats
such as NTFS, FAT12/16/32, exFAT, ext2/3/4, HFS and UFS; recognition does not promise
that deleted entries or their bytes remain recoverable. Unsupported or unreadable
filesystems report an error. Sleuth Kit's recursive listing does not descend into
deleted directories, so a deleted directory tree may be absent from the results.

EWF decoding uses Dissect. Carving reads its logical byte stream directly. Deleted
entry recovery first decodes at most 8 GiB into a temporary RAW file inside the case,
then invokes Sleuth Kit with an explicit RAW image type. The temporary file is
removed afterwards and does not travel in a portable case. Larger decoded EWF images
must be exported as RAW before using deleted entry recovery.

The Docker image includes Debian's `sleuthkit` package. A source installation needs
`fls` and `icat` on `PATH` for deleted entry recovery, plus `mmls` for partition
discovery. On Debian or Ubuntu, install them with `sudo apt-get install sleuthkit`.
The workspace reports missing tools; file-type carving remains available without
Sleuth Kit. The receipt records the engine version used for each run.

## Limits, cancellation and result meaning

Expand **Recovery limits** before selecting **Start recovery**. Plan free case storage
for the retained outputs and, for EWF deleted entry recovery, the temporary decoded
image as well.

| Limit | Default | Maximum |
| --- | --- | --- |
| Recovered files | 1,000 | 10,000 |
| One output file | 64 MiB | 1 GiB |
| Total retained output | 512 MiB | 8 GiB |

Recovery shares a 600-second acquisition budget across source fingerprinting and
analysis. Fingerprinting a large source can consume this budget before extraction
begins. Completed outputs then have a separate, bounded 120-second finalization
budget for full fingerprint verification, copying and verification of the case
copy. Both limits are recorded in the receipt. Finalization does not extend the
image scan or its acquisition budgets. The engine also limits scanning to 16 GiB, each
Sleuth Kit process to 120 seconds, captured filesystem metadata to 8 MiB and parsed
metadata entries to 20,000. A large image can therefore yield a bounded subset even
when the case has ample free space. Later download verification performs an
additional read outside the recovery run's budget.

Use the running job's **Stop** control to cancel. Completed outputs remain available;
an unfinished extraction or an incompletely verified copy can be discarded. If
finalization stops, outputs already fully verified remain available. A final source
identity check still runs after cancellation or a time limit; a changed source
invalidates every output from that run. If a later copy fails with an I/O error
and the receipt can still be persisted, completed verified files remain listed
in the failed run. Persistent storage exhaustion that also prevents receipt
writes is outside this guarantee. A run that hits a limit is labelled
`limited`; cancellation is labelled `cancelled`. Retained partial files carry their
own warnings. These states remain visible in run history and the JSON manifest.
An interrupted Host session remains identifiable after reopening the case.

Treat the result statuses as evidence about the extraction, not a content verdict:

- `unverified`: bytes extracted for a deleted filesystem entry. Metadata and a
  matching byte count do not prove that the original file survived.
- `candidate`: a recognized signature and a framed extent were found, using
  a closing marker, container records or declared size. Content and meaning have
  not been independently validated.
- `partial`: a terminator was absent, a limit was reached, or extraction reported
  an error. Inspect its warnings before using it.

A `complete` run describes the processing status; it does not certify intact files
or exhaustive recovery. Overwritten data, fragmented files, missing metadata,
TRIM/discard and reuse of filesystem entries can prevent recovery or produce unrelated
bytes. Signature markers can occur inside other files. Confirm relevant results
with an appropriate independent format reader and the acquisition context.

## Inspect, download and transfer

Select a run in history, filter its paged files and select a row for its graphical
preview or bounded text/hex view. **Details** keeps the full provenance.
**Download selected file** verifies its byte count and SHA-256 against the saved manifest before serving
an attachment. **Download JSON manifest** retains the source segment paths, sizes and
SHA-256 fingerprints, engine, scope, limits, original paths/inodes or logical byte
offsets, output hashes and warnings. Original recovered filenames are descriptive
metadata; they are never used as output destinations. Recovery does not execute
recovered content, render HTML/SVG inline or perform OCR.

Durable results live under `recovery/<run-id>/manifest.json` and the manifest's
relative output paths within that run. Worker staging under `recovery/.<run-id>.tmp`
is excluded from portable export. Finish or cancel an active recovery before
exporting the case. Portable export and import verify output references and
fingerprints and preserve complete, limited, partial and cancelled receipts without
rewriting their historical source provenance.

A receipt left `running` by a stopped Host travels unchanged as historical evidence.
When no matching job exists, Host displays it as `interrupted`. Unpublished staging
bytes are excluded; only outputs already declared in the durable receipt travel.

External images are not implicitly copied by recovery handoff. Images already
transported through the case's existing evidence upload/export process retain that
process's rules. After transfer, the historical source path may be unavailable;
retained outputs remain inspectable and downloadable. Mount the original evidence
again under an explicitly chosen path for a new run rather than treating a matching
filename as the original source.

The [graphical recovery qualification](../validation/reports/20261220-recovery-workbench.md)
records the 17-format, synthetic-image, browser and regression checks. The
[initial qualification](../validation/reports/20261220-files-recovery.md) retains
the earlier recovery implementation's results.

## Graphical image previews

PNG, JPEG, GIF and BMP files can have a graphical preview. Host verifies the stored
fingerprint, rejects inputs above 16 MiB or 16 million pixels, and emits a fresh PNG
at most 640×480 with metadata removed. GIF previews use only the first frame.
Original case bytes remain unchanged. Other file types retain their type icon,
plain text/hex views, source properties and verified download; HTML, SVG, PDF and
executables are never opened as active inline content.
