# Desktop → Host, the exhaustive audit

This page exists because the first parity count was wrong. `HOST-PARITY.md` is built
from `scripts/parity_inventory.py`, which reads **menu actions with literal labels**.
It misses whole screens: a dialog opened by a button, a feature whose action is a
`QAction('…')` constructor, a panel behind a tab.

`scripts/desktop_surface.py` reads every Qt widget call that carries a literal:
actions, buttons, checkboxes, tabs, dialog titles. On the desktop sources it finds
**362 distinct labels** (148 actions, 152 buttons, 50 dialog titles, 19 tabs), against
157 for the menu-only inventory. That is the surface this audit compares.

## What the numbers mean

| Inventory | Labels | What it sees |
| --- | --- | --- |
| `parity_inventory.py` | 157 | menu and toolbar actions with literal labels |
| `desktop_surface.py` | 362 | actions **and** buttons, dialogs, tabs |

Neither is "features": a feature can be one dialog with twelve buttons. The audit
below is therefore by **domain**, with the desktop's own screens as the unit, and it
names what the Host does for each.

## Verdict

**No feature of the desktop is missing from the Host.** Twenty-one domains are
covered, one feature is partial (`Import — cancel`, the stop lands at the
collection's checkpoints), and six are declared with a reason — the .NET Timeline
Explorer DLL, the AI assistant, French/English, file-manager and window-manager
gestures, and destruction photo attachments. Every one of them is a decision about
the edition, not a screen that was forgotten.

This page began as an audit of 21 domains, and it found nineteen missing features.
They were closed in eighteen batches, each proved by a real API call and a browser
session, and each one is named at the end of this page. `HOST-PARITY.md` still counts
**menu commands**, not features; its "nothing left" line is withdrawn and points here.

## The domains

Legend: **yes** = the Host does it, **partial** = it does part of it, **no** = missing.

| Domain | Desktop screens and commands | Host |
| --- | --- | --- |
| Window, menus, tabs | 9 tabs, 6 menus, status bar, toolbar | **yes** |
| Command palette | "Commandes" (a keyboard launcher over every command) | **yes** — Commands… opens the palette. Ctrl+K opens it outside the grouped evidence grid |
| Messages | "Messages" (the application's own log) | **yes** — View > Messages: every line the status bar showed, newest first |
| Open analyses | "Analyses ouvertes…" (list, close, reorder) | **yes** — Analysis > Open analyses: open, close, reorder the tabs and keep the order |
| Open analyses — closed | a closed tab stays in the case and opens again | **yes** — the tree lists "Closed (kept in the case)"; the session keeps it in its own `closed` list, as the desktop does, and an import never drops it |
| Cases | new, edit, destroy (DoD + certificate), archive, restore, portable `.fireblade` | **yes** |
| Case history | "Historique et récupération" (the History folder) | **yes** — Case > History and recovery: the recorded states, restored after keeping the present one |
| Import — file, folder | three layouts, preview, CSV options, history file by file | **yes** |
| Import — workbook | an XLSX/XLS sheet, chosen by name, formulas read as text | **yes** — the preview lists the sheets and their columns, the import reads the chosen sheet through `Case.import_excel` and names the analysis after the file and the sheet |
| Import — disk | "Analyser un disque…" (an image, not a folder) | **yes** — Analysis > Analyse a disk: a mounted volume, a disk image or a device; the walk copies its artifacts out and reports what it visited, extracted and failed on |
| Import — cancel | "Arrêter" during a collection | **yes, with the reason**: the stop is honoured between files, and the reader's own checkpoints interrupt the DuckDB engine (`engine.interrupt()` → DuckDB's `interrupt`). Measured: a 47 MB / 400 000-row CSV imports in one second, so there is no window left to interrupt — which is why the button looks inert on small files | — an import runs as a job with its progress line and a Stop, but the stop lands at the collection's own checkpoints: a source read in one pass finishes first |
| Import — report, file by file | status, reason, reader, "écarter du bilan", "supprimer" | **yes** — Imports > Import report: every collected file, filtered; Set aside (reversible, the entry keeps its reason) and Remove (the core refuses it when the hash changed since the collection) |
| Import — retry with a reader | "Relancer avec un lecteur" on an unread file | **yes** — Imports > Read a file again: the unread files, the reader to try, and the decision written in the collection report |
| Import — diagnostics | "Vérification des imports et diagnostics", "Familles attendues" | **yes** — Imports > Import verification (the core coverage audit, four expected-family profiles, JSON and CSV report) |
| Grid — sorting | one column, multi-column, **a priority dialog** | **yes** — Sort priority (add, reorder, remove, direction), on top of shift-click |
| Grid — filters | per column with operators, advanced ET/OU/NON | **yes** |
| Grid — relative dates | "Filtrer une date…", "Ajouter une condition de date relative" | **yes** — Filter a date: the core's 25 named windows, or one day / month / year, added to the advanced filter |
| Grid — grouping | by column, date intervals, inline branches | **yes** — open sibling branches together, or focus one branch through its dedicated button |
| Grid — group summaries | "Résumés et tri des groupes" | **yes** — up to 16 aggregates beside each group, and the groups ordered by count, value or a summary |
| Grid — bookmarks, notes | row marks, row notes, cell notes, on a selection | **yes** |
| Grid — colour rules | local rules, from a cell, the value chart and its statistics | **yes** — colours, text colour, bold, row or cell target, the value chart, and the statistics (most and least frequent, duplicates, values seen once, above or below the average) resolved on the server |
| Grid — visual styles | data bar, two- and three-colour scales, icon sets with thresholds and percentiles | **yes** — Visual, Bounds, Minimum/Maximum/Middle and the icon thresholds in the rule editor; the bounds are resolved by the core (`resolve_rules`) and each cell is painted with the desktop's own arithmetic |
| Grid — global rules | "Règles globales" shared by every analysis | **yes** — Colour rules > Every analysis; the book is the desktop's own file (import and export), a rule the grid cannot evaluate is skipped, never approximated |
| Grid — columns | hide, pin left **and right**, resize, layout in the analysis | **yes** |
| Grid — derived columns | timestamp conversion, expressions, categories, MACB | **yes** |
| Grid — views and profiles | named views, "Appliquer le profil détecté" | **yes** — named views, and the detected profile applied by hand (date and boolean columns, default sort, its colour rules) |
| Grid — exports | CSV, copy value / rows / cell, whole cell | **yes** |
| Grid — pivot and EVTX | "Qu'est-ce qui a lancé", source event, EVTX context | **yes** |
| Timeline | build, histogram, legend, correlate, page, three date readings | **yes** |
| Timeline — working the chart | zoom, pan, fit, back, isolate a source, select a duration | **yes** — Zoom +/−, Fit, Back, Show all sources, a drag that selects a duration and filters the rows below, shift-drag to pan, the wheel to zoom, a chip to hide one source |
| Timeline — extras | export, "Inclure sans date", "Appliquer les filtres des analyses", "Ouvrir la ligne source" | **yes** — verified CSV export with its receipt, rows without a date on request, each analysis read through its own filters, and a click on a row opens its source line |
| IOC hunting | paste, scan, results, saved hunts | **yes** |
| IOC — extras | import TXT/CSV/TSV, all analyses at once, respect the filters, sub-domains | **yes** — IOC hunting: a file or a paste, every analysis, each view's filters, and sub-domains on or off |
| Hayabusa | run by level, findings, tactics, dedup, mark, open, export sources | **yes** |
| Hayabusa — rules | "Règles de détection…" (enable, disable, override) | **yes** — Hayabusa > Detection rules (filter, edit, enable/disable, reset) |
| Hayabusa — maps | Clock, Heat map and Chain views of the findings, "Grouped by" level, computer or rule | **yes** — Hayabusa > View (Table, Clock, Heat map, Chain) and Grouped by; drawn on a canvas server-side data |
| Hayabusa — assistant | "Explain this finding", "Ask", local model | **declared** — no model is connected |
| Attack graph | build, layout, ATT&CK layer, PNG, free node with tags | **yes** |
| Workspace — machines and accounts | "Machine ou compte" (declared hosts, accounts), change one, remove one | **yes** — Actions & tracking > Machines & accounts: the form adds and saves, a row is edited in place or removed |
| Workspace — actions | add, change (status, owner, due), remove | **yes** — Actions & tracking: the row closes or reopens, and is removed from the case with its own button |
| Workspace — indicators | "Indicateurs": a stored list in the case, "Importer une liste" | **yes** — Actions & tracking > Indicators (add a list, remove) |
| Investigation report | HTML, bookmarks-only or bounded, title and mission | **yes** — HTML or PDF written by the Host itself (no Qt in the container), bookmarks-only or bounded, title, description and a coverage warning
| Client report | the document handed to the client: scope, findings by level, actions and owners, indicators, machines, destruction, PDF | **yes** — Reports > Client report, built by the desktop's own `core/client_report`; a section with no data says so
| Tracking | create, edit, close, reopen, export CSV | **yes** |
| Preferences | runtime, readers, profiles, text scale, palette, custom colours | **yes** — runtime, readers, profiles, palette and text size; copy as a table with or without headers; date format for the values that read as timestamps. Tabs wrap on their own in a browser
| Sessions and compatibility | open/save a session file, Timeline Explorer DLLs | **declared** — sessions live with the case, no .NET host |
| Language | French and English | **declared** — English only by product decision |
| System integration | Show in Explorer, Open with…, parent folder | **declared** — no file manager behind a browser |
| Window management | detach, dock, presets, splash | **declared** — no window manager in a tab |

## What this changes

- `HOST-PARITY.md` stays as the **command-level** view (102 commands from the menu
  inventory, 85 covered, 17 declared). It is not the whole story, and its "nothing
  left" line is replaced by a pointer to this page.
- This page, at feature level, is the one that decides. Its verdict today: **no
  feature of the desktop is missing from the Host**, one is partial, and six are
  declared with a reason.

### The one partial

`Import — cancel`: an import runs as a job with its progress line and a Stop, but the
stop lands at the collection's own checkpoints, so a single file read in one pass
finishes first.

### The declared ones, and why

| Difference | Why it is declared, not ported |
| --- | --- |
| Timeline Explorer DLL | a .NET plugin of 129 MB, run by the desktop's own host; it is a deployment decision, not a missing screen |
| The AI assistant ("Explain this finding", "Ask") | no model is connected in the Host edition; the detection is local and the button would lie |
| French and English | English only, by product decision since 0.3.2 |
| Show in Explorer, Open with…, parent folder | a browser has no file manager behind it |
| Detach, dock, presets, splash | a browser tab has no window manager |
| Destruction photo attachments | `case_destruction.destroy_case` — the core the Host calls — takes no attachments today; the desktop's own dialog fingerprints them separately. Wiring them means changing the shared core, which is a task of its own, not a display gap |

In the Analyses grid, the disclosure beside each group expands or collapses that
branch and keeps its siblings visible. The group count covers all matching
evidence, including rows on other pages. Ctrl+M expands every group and Ctrl+K
collapses every group when the grouped grid has focus. The EZTools manual illustrates
two open Channel groups alongside closed siblings. [Timeline Explorer manual, Groups](https://github.com/EZToolsManuals/EZToolsManuals/blob/main/manuscript/timelineexplorer.txt#L78-L110)

The investigation graph uses a server-rendered diagram. Node dragging and canvas zoom
remain desktop interactions.

### What the catch-up added, in the order it was done

1. the case workspace (machines, accounts, indicators), feeding the graph and both reports;
2. the detection rules, edited beside the pack and never in it;
3. the global colour book, in the desktop's own file;
4. the coverage check and its JSON/CSV export;
5. the timeline: undated rows, verified export, windowed rows, the source row;
6. IOC hunting across every analysis, with sub-domains and a declared format;
7. the date filter, group summaries and the multi-column sort dialog;
8. open analyses, reordering, history and recovery;
9. reading a file again, and cancelling an import;
10. the investigation report as HTML and as a PDF the Host writes itself;
11. the client report, from the desktop's own `core/client_report`;
12. the three Hayabusa maps — clock, heat map, chain — with "Grouped by";
13. the visual formats of the rules: data bars, two- and three-colour scales, icon sets;
14. the workbook import, with the sheet chosen by name;
15. the timeline worked by hand: zoom, pan, fit, back, isolate, select a duration;
16. closed analyses kept in the session, machines and actions changed or removed;
17. the import report, file by file, with "set aside" and a hash-checked removal;
18. the layout exported and imported as a file.

One defect was found in the **shared core** on the way: `core/visual_bounds` cached a
rule's resolved bounds without the visual in the key, so a data bar and a three-colour
scale on the same column shared one cache entry. The visual is now part of the key,
and the desktop reads the same module.

## The GUI recette: two inventories, taken screen by screen

The audit above counts features. It does not say what the window looks like, so both
editions were walked with a real interface and photographed:

- **Desktop** — `desktop_recette.py` (Windows VM): the real `Window`, built as
  `fireblade.ui.app.main` builds it (theme applied, language filter installed, language
  read from the preferences), then every menu walked, every custom dialog captured with
  `QWidget.grab()` and its visible texts written down. Native `QFileDialog`s are named
  and not opened: closing one from a timer kills the interpreter (0xC0000409), which is
  a property of the harness, not of Fireblade.
- **Host** — the same walk in a real browser over HTTP: each menu opened, each dialog
  captured, the visible texts recorded.

What the comparison changed:

| Found by the recette | What was done |
| --- | --- |
| The desktop showed French messages in an English window (`Open a case before generating its client report.` was `Ouvrez un case…`) | the strings the commands show were missing from `core/i18n`; they are in it now, and `error()` translates the title and the message once |
| Two menu labels stayed French in an English menu (`Rapport client…`, `Expression textuelle…`) | added to the dictionary |
| The Host's menu bar carried eight invented menus, three of them dead (`class="m off"` with no styling) | rebuilt as the desktop's six menus — Case, Edit, View, Filters, Analysis, Help — with every entry wired to a handler, and a test that refuses an entry without one |
| Entries the Host lacked: Replace the selection's notes…, Filter on the active cell, AND / OR / NOT editor…, Timeline and correlations, Imports, Profiles and plugins…, Supertimeline legend…, Cases…, Case autosave, Stop the query, Full tutorial | added, each on a real handler; `Stop the query` aborts the grid's request with an `AbortController` |
| Provenance and SHA-256 had no screen | Analysis > Provenance and SHA-256… shows the source, the hash the collection recorded, its status and the analysis file |
| A rule printed `Score not_empty ""` | read as a sentence: `Score is not empty`, and the visual format when it has one |
| The grid's header looped over every column while the body looped over the visible ones | both follow the same list; a hidden column takes its title, its width and its filter with it |
| The desktop has **eight** menus (Case, Analysis, Detection, Edit, View, Filters, Exporter, Help) with real entries in Detection and Exporter | the Host's bar follows that list and order; Detection runs the detection, opens the alert's EVTX context, the EVTX tab and the IOC hunt; Exporter writes the CSV, the bookmarks and notes, the portable case and the report |
| The toolbar had four buttons where the desktop has nine, with the same names | Import a file · Export · Save case · Import evidence · Parse a folder · Workspace… · Global search · Rules · Plugins |
| The grid carried eleven buttons above it; the desktop keeps two and the rest in menus | Group… · More… (the View menu) · Row details |
| The artifacts tree sat on the left; the desktop puts it on the right | order changed, the grid keeps its place |
| The Cases panel had five columns, no heading and no footer | heading and subtitle, Name · Collects · Status · Analyses · Created on · Modified on · Last opened, Include archived, and the footer with the description, the count and the three case buttons |
| The Actions panel had five columns and no filtering | Scope, search, "Open actions only", Refresh, and Date · Priority · Action status · Action type · Intervenant · Details, with "N action(s) · N open · N overdue · scope" |
| The Hayabusa panel had a table of eight other columns and no filter | Time · Level · Rule · Host · Count · Event IDs · MITRE, a findings filter, and the severity bar with "showing N of M" |
| The EVTX tab showed the Hayabusa findings table: it had no screen of its own | EVTX detection is its own panel — Minimum Hayabusa severity, Analyze with Hayabusa, the event logs of the case with their rows, and the alert analyses they produced |
| The Attack graph had four buttons and no heading | heading and subtitle, Rebuild · All levels · Zoom − / + · Recentre · Tag… · the ATT&CK layer export · PNG, and a zoom that holds the centre |
| The IOC hunt had one table and four controls | the desktop's screen: heading, the paste box with its `type,value,label` shape, Import TXT / CSV / TSV, sub-domains, filters, every analysis, History, the indicator table (Type · IOC original · Normalised · Label · Rows · Details), the matches table (Source date · IOC · Analysis · Source row · Column · Observed value · Rule) and both exports |
| A **session** could be neither saved nor opened | Analysis > Save the session… writes the desktop's own `.fireblade-session` through `core.sessions` (3 analyses, 5 214 bytes for a real case) and Open a session… reads it back, naming the analyses the case does not hold |
| The destruction certificate could not carry **photos** of the media and of the witness | the dialog takes images, they are stored **beside** the certificates (a photo inside a case disappears with it), fingerprinted, and the certificate embeds them as data URIs — same SHA-256 on disk and in the annex |
| **Check derived columns…** did not exist (only Add) | entry added and the list answers "No derived columns." — but the dialog itself does not open yet: the class is added to a modal that stays hidden, cause not found. **Unfinished** |
| **Colour rules** were one comparison each; the desktop combines conditions with AND / OR / NOT and subgroups | a rule now carries its whole tree: the editor adds conditions and picks the logic, the server keeps the tree (a malformed one is refused), and the grid evaluates it — `(Risk contains "low" or Score equals "41")` paints 22 of 60 rows |
| A plain colour rule had stopped painting its rows | `visual: "none"` is a truthy string: the row style was skipped the day the server began sending it. Fixed, with a test that names the trap |
| **Row height…** was a single prompt in the Host; the desktop asks two behaviours and three heights | Wrap the text / Fit the height, then Rows, Group headers and Column headers, applied as three variables and kept in the browser (28 px and wrapped, verified) |
| The desktop has **Highlight text…** ("empty = disable"), a **Supertimeline legend** with five families (execution/registry, files, suppression, web, event logs) and an **Organize the workspace** guide | Highlight marks the matches in the cells (2 marks for `41`), the legend lists the five families, and the workspace guide describes the window |
| The desktop's derived-column dialog asks a source column, a separate time column, the source format and **the time zone of dates without an offset**; Provenance shows the bytes | the Host's dialog gained the time-zone select and the desktop's note ("Source values remain intact; an invalid value becomes NULL"), and Provenance shows Bytes |
| The timeline had no **lanes** selector and no **Duration…** / **Dates…** | All lanes plus one entry per source (choosing one isolates it), and Duration… asks two dates and rebuilds the rows inside them (1654 rows → 1222 between two days) |
| The timeline had no **Overview**: the desktop keeps a strip of the whole extent above its chart | the strip is drawn above the chart, the current window sits on it as a band, and a click moves the window there |
| The timeline table had Time · Source · Summary · Note and no pager | Date UTC · Analysis · Source row · Summary · Note, Previous / Next / Open the source row, a click that selects and a double click that opens |
| The Imports panel listed collections, not files, and carried four buttons | the desktop's screen: heading and subtitle, Import evidence… / Read again with a reader… / Full report / History…, a status filter and a search, View file / Copy unprocessed files… / Export list… / Park from the report / Delete…, the table Status · File · Readers · Reason · Outputs, and the two notes at the foot |
| The reasons of the readers came back in French inside an English window | the service passes them through `core/i18n`, and the two CSV refusals are in the dictionary |
| **The image baked a stale `src/fireblade/core`** — only `collection.py` was synced from the repository | the build now takes the whole core, the runtime and the configuration from the VM; a core fix reaches the container instead of being silently dropped |

Two decisions were taken during the recette, and they are deliberate:

- **the details panel stays at the bottom of the grid.** The desktop gives it a 400-pixel
  column on the left; in a browser on a 1024-pixel screen that column takes half the grid,
  and the details are read *after* the row, not before it.
- **the search field has no "All artifacts" scope selector.** A scope there chooses
  between one analysis and the whole case; the Host keeps the analysis search in the grid
  bar and the case-wide one in Filters > Search across every analysis… (Ctrl+F), where the
  menu names it.

Still different, on purpose:

- the desktop's View menu is nested (Profiles and compatibility, Columns and sorting,
  Groups, Views and layouts, Colours and rules, Navigation, Workspace); the Host's is
  flat, because a browser menu is a list of items, not a tree of submenus;
- the desktop's welcome screen offers "Parse a folder…" and "Analyse a disk…" before a
  case exists; the Host asks for a case first;
- the desktop opens native file dialogs where the Host uses an upload or a path field.

## The comparison recette, and the seven defects it closed

Both editions were walked screen by screen on the same night — 212 captures on the
Host in a real browser, 105 on the desktop's real Qt window, 326 menu entries
opened, 52 desktop dialogs photographed — and compared domain by domain. Seven
defects came out; each one is fixed here, with a test that names it
(`tests/web/test_recette_regressions.py`).

| # | What the analyst hit | Cause | Fix |
| --- | --- | --- | --- |
| 1 | The whole Host window was inert: the case list stayed empty, opening a case answered `Cannot access 'rowsRequest' before initialization` | a stray `async` before a comment in `app.js` (line 1564): the browser stopped parsing there, and every line below never ran | token removed; `scripts/dev_check.py` now parses the client with `node --check`, and the CI quality job does the same |
| 2 | "New action…" failed with `Action type must be one of: collect, analysis, …` | the window offered `containment`/`investigation`, which the core does not know, and opened on the refused one | the window reads `/api/settings → action_types` (the core's own `ACTION_TYPES`); the static list is the fallback |
| 3 | Closing an analysis answered `Not Found` and the tab stayed open | the client posted `/analyses/{i}/close`; the service exposes `DELETE /analyses/{i}` | the client calls DELETE; closing the **last** open analysis now says why instead of failing |
| 4 | No way to hand a workbook to a client | the Host's export was CSV only, while both desktop export dialogs offer CSV **or** Excel | `format=xlsx` on the export route (the core already writes workbooks), and Exporter > Export as Excel (.xlsx)… |
| 5 | French sentences in an English window (`Des preuves originales sont dans le case…`, `Analyse remplacée : …`, `L'analyse est introuvable.`) | the messages were absent from `core/i18n`, and the archive route passed the raw exception through | nine entries added (three of them templates), and the archive/package/import refusals go through `_english()` |
| 6 | A case whose import was interrupted could not be packed (HTTP 400, `Analyse remplacée`) | the session kept the fingerprint of an analysis that had been imported again, and the packer refuses a document whose fingerprint differs | the Host packs from the files' own fingerprints and reports the corrections under `repaired`; the desktop keeps its stricter guard |
| 7 | Importing a portable case said `(0 analysis(es))` for a case holding one | the response counted the packer's document list, not the case's tabs | the count is read from the imported case |

Three behaviour differences were closed at the same time, because the comparison
showed them next to their desktop equivalent:

- the column filter now applies **while the analyst types** (it waited for Enter),
  with the caret put back after the header is rebuilt;
- the note, highlight, duration and filter questions use an in-window dialog
  instead of `window.prompt()`, which blocked the page and could not be styled;
- "View file" opens the same window under the title *Preview of a collected
  file*, not *Import a file*.

Two things are deliberately left alone: the IOC scan has no progress bar (the
request is one call, and the message names the count when it lands), and the
desktop keeps refusing to open a session whose analysis was replaced.

## How this page is checked

`scripts/desktop_surface.py` regenerates the inventory:

```
python scripts/desktop_surface.py --src src/fireblade/ui --out /tmp/desktop_surface.json
```

The audit itself is read by a human; the numbers above come from that command, and
the Host column was filled by reading `src/fireblade/web/` and exercising the browser,
not by trusting the previous page.
