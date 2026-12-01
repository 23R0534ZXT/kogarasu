export type GuideCard = {
  section: string;
  title: string;
  path: string;
  shots: [string, string?];
  steps: [string, string];
  focus?: [number, number];
};

const card = (
  section: string, title: string, path: string,
  shots: GuideCard['shots'], steps: GuideCard['steps'], focus?: GuideCard['focus'],
): GuideCard => ({section, title, path, shots, steps, focus});

export const guide = [
  card('Get started', 'Run on your machine', 'README / Quick start', ['guide-import-chooser.png'], [
    'Run the Host image with Docker and open localhost:8080. The case folder stays on your workstation.',
    'Use the health endpoint to confirm your running version. Download the example CSV to try your first case.',
  ]),
  card('Get started', 'Host releases and legacy Desktop', 'README / Editions', ['guide-case-history.png'], [
    'Pin the Host version and keep case volumes when upgrading. Pull the image first when running offline.',
    'Windows Desktop maintenance ended with 0.7.9. Its source is still available to fork and develop.',
  ]),
  card('Get started', 'Choose how cases are stored', 'Deployment / One container per case', ['handoff.png', 'guide-roadmap.webp'], [
    'Use the local case library or the optional driver. The driver runs one container per case and retains certificates outside it.',
    'The roadmap moves from Host reliability through a collaborative Server to an AI analyst assistant. Contributors are welcome.',
  ]),
  card('Get started', 'Open a case', 'Case / New case or Cases', ['handoff.png', 'grid.png'], [
    'Create a named case and select its environment. Browse, edit, open, close or archive cases in the library.',
    'Open a case to return to its analyses and the working context saved with it.',
  ]),
  card('Get started', 'Resume and recover', 'Case / History and recovery', ['guide-case-history.png', 'grid.png'], [
    'Save a checkpoint. Review prior states and resume the last analysis, observations and import diagnostics.',
    'Save or open a session when you need its analysis tabs, filters and display preferences again.',
  ]),
  card('Evidence intake', 'Preview a file before import', 'Import evidence / Import a file', ['guide-import-chooser.png', 'import-preview.png'], [
    'Choose a local file or a path visible to Host. Inspect the preview and verify its columns before importing.',
    'For tabular evidence, choose the encoding and delimiter or the workbook sheet as appropriate.',
  ]),
  card('Evidence intake', 'Open folders and protected ZIPs', 'Import evidence / Parse a folder', ['guide-import-chooser.png', 'import.png'], [
    'Import a collection folder or a ZIP directly. Nested archive members retain their original paths.',
    'Enter an archive password when prompted. Open Unlock archive in Imports to return to a waiting job.',
  ]),
  card('Evidence intake', 'Budget and track the job', 'Imports / Running jobs', ['guide-tasks.png', 'guide-tasks-done.png'], [
    'Check estimated storage and suggested workers. See collection, parsing and layout progress as the work advances.',
    'Stop interruptible jobs at a checkpoint. Resume a file or folder import from Imports when its source is available.',
  ]),
  card('Evidence intake', 'Read native Windows artifacts', 'Imports / Reader results', ['guide-imports.png', 'guide-detection-source.png'], [
    'Import Windows event logs, registry hives, Amcache, Prefetch, shortcut and Jump List evidence through their available readers.',
    'Inspect how each file was read. The parsed grid links back to the reader output and available source reference.',
  ]),
  card('Evidence intake', 'Parse Linux and CatScale logs', 'Imports / Inventory', ['guide-imports.png', 'guide-coverage-reader.png'], [
    'Read supported syslog, authentication, journal, audit and web logs, including archived or rotated records.',
    'CatScale accounts for nested archives and opaque files in its inventory, with an outcome for each input.',
  ]),
  card('Evidence intake', 'Verify coverage and fingerprints', 'Imports / Full report', ['guide-coverage.png', 'guide-coverage-reader.png'], [
    'Review files, reader outcomes and hashes. Use a coverage check to see confirmed coverage and remaining questions.',
    'Inspect unread files, export the inventory, or run the available reader again after reviewing the recorded reason.',
  ]),
  card('Disk explorer', 'Browse a disk read-only', 'Disk explorer / Open image', ['guide-disk-root.png', 'guide-disk-navigation.png'], [
    'Open a supported E01 or raw image. Supply the related parts of a split image, then select the file system to browse.',
    'Follow the folder tree or breadcrumb and sort or filter the available files by name or type.',
  ]),
  card('Disk explorer', 'Inspect and collect a file', 'Disk explorer / Preview or Collect', ['guide-disk.png', 'guide-disk-collect.png'], [
    'Switch between text and hexadecimal preview before collecting a file into the case.',
    'The collection records the image, its original file path and the SHA-256 fingerprint.',
  ]),
  card('Disk explorer', 'Analyze the whole image', 'Disk explorer / Analyse image', ['guide-disk-analysis-start.png', 'guide-disk-analysis.png'], [
    'Launch the available readers against a mounted volume or disk image and review estimated work and storage.',
    'Open the produced artifact grids inside the case, alongside files collected manually in Disk explorer.',
  ]),
  card('Analyses', 'Choose a grid layout', 'Analysis / Analysis layout', ['layout.png', 'layout-split.png'], [
    'Pick one grid per file, per artifact family, or a combined grid. Open the merged source list to see its contributing files.',
    'Split just one family and reassemble it after review. The evidence, tags, notes and bookmarks remain associated with the source.',
  ]),
  card('Analyses', 'Navigate large grids', 'Grid / Go to', ['grid.png', 'guide-ioc-analyses.png'], [
    'Scroll continuously down records or horizontally across columns. Go to a result position or event identifier.',
    'Double-click to read the full cell. Use Row details and the contextual menu for the selected evidence.',
  ]),
  card('Analyses', 'Filter the actual fields', 'Filters / Advanced filter', ['guide-filter.png', 'guide-values.png'], [
    'Build AND, OR and NOT conditions, search a column, or pick accepted values from its checklist.',
    'Include or exclude the active value. Add a date window to isolate records and clear filters to return to the whole analysis.',
  ]),
  card('Analyses', 'Group and compare', 'Analysis / Group by', ['guide-grouping.png', 'guide-grouping-applied.png'], [
    'Drag fields into Group by and open nested levels using the visible row counts. Use Parent group to return.',
    'Add summaries and sort groups by their results. RECmd offers category, rule and hive shortcuts for registry output.',
  ]),
  card('Analyses', 'Shape and save your view', 'Grid / Grid preferences', ['guide-columns.png', 'grid.png'], [
    'Pin, reorder and hide columns. Hide empty columns for review and restore them with the same control.',
    'Use multi-column sort, saved views and layout files. Export grid results, groups or annotations as needed.',
  ]),
  card('Analyses', 'Explain a derived value', 'Analysis / Date conversions and colour rules', ['guide-color-rules.png', 'guide-color-rules-applied.png'], [
    'Apply the detected profile or define conversions and computed columns. Check the original field and calculation.',
    'Preview colour rules so each highlight has a clear condition. Reload the current view or stop an active query.',
  ]),
  card('Analyses', 'Search beyond one grid', 'Analyses / Search scope', ['guide-search.png', 'guide-search-hit.png'], [
    'Search this grid, all analyses in the case or your local case library. Inspect the matching field before opening it.',
    'Move between hits and use Back to resume the previous view. Open Commands with Ctrl+K to find a shortcut.',
  ]),
  card('Evidence annotation', 'Bookmark and take notes', 'Analyses / Row details', ['guide-bookmarks.png'], [
    'A bookmark saves a row for return and filtering. A note records your reasoning on a row or on a specific cell.',
    'Write or edit the note independently. Use the bookmarks view to revisit saved rows and export their annotations.',
  ]),
  card('Evidence annotation', 'Tag what needs attention', 'Analyses / Tag this row', ['guide-tag-prefill.png', 'guide-tag-proof.png'], [
    'Use quick tags or add your own to classify observations. Group on tags and review the same class in the tagged graph.',
    'The observation appears in the Investigation log automatically. Select Source to inspect the record behind a suggested field.',
  ]),
  card('Evidence annotation', 'Trace what launched a process', 'Analyses / What launched this process?', ['guide-process-lineage.png', 'guide-process-evidence.png'], [
    'Start from a process record. Follow the recorded parent, ancestors, children and related activity as the search progresses.',
    'Verify the one established parent and open its exact evidence. When the parent cannot be established, inspect the available fields.',
  ]),
  card('Workspace', 'Set up the analyst desk', 'View / Workspace', ['themes.png', 'timeline-docked.png'], [
    'Move or hide the artifact tree and row details, change theme and density, and dock the timeline beside Analyses.',
    'Set default date display, resources and presentation profiles in Preferences. Reorder your open analyses as the review evolves.',
  ]),
  card('Timeline', 'Understand the clock', 'Timeline / Date columns and timezone', ['guide-timeline.png', 'timeline-source.png'], [
    'Build the chronology and inspect which original field supplied each date. Compare the raw timestamp and UTC.',
    'Select a source timezone for dates without one. A record with no trustworthy date can stay undated.',
  ]),
  card('Timeline', 'Filter, group and scroll the events', 'Timeline / Event grid', ['guide-timeline-grid.png', 'guide-timeline-group.png'], [
    'Search and sort the columns as you scroll. Select a row to tag it, toggle its bookmark, edit its note or copy a cell.',
    'Drag a column into Group by and open a counted group. Select a chart bar or record to inspect the exact evidence.',
  ]),
  card('Timeline', 'Correlate and export the timeline', 'Timeline / Correlate', ['guide-timeline.png', 'timeline-docked.png'], [
    'Find related values by user, address, path, hash or text. Combine source and time windows to compare matching events.',
    'Zoom or pan the chart independently from the time filter. Export the selected timeline as verified CSV.',
  ]),
  card('Findings', 'Hunt indicators across the case', 'Findings / IOC hunting', ['guide-ioc.png', 'guide-ioc-analyses.png'], [
    'Paste indicators or import a list, set the scope and choose how to match domains. Review both matches and unmatched inputs.',
    'Select Open in Analyses on a match to inspect its exact record. Export matches or the hunt summary, or reopen a saved hunt.',
  ]),
  card('Findings', 'Run Hayabusa', 'Findings / Hayabusa findings', ['hayabusa.png', 'guide-detection-rules.png'], [
    'Choose a minimum severity and scan collected EVTX files with the available Hayabusa rules.',
    'Review grouped findings in the table, clock, heat map or attack chain. Open rules to inspect an alert’s metadata.',
  ]),
  card('Findings', 'Compare an alert with its source', 'Hayabusa / Linked evidence', ['guide-hayabusa-source.png', 'guide-hayabusa-grid.png'], [
    'Compare the detection with its original event side by side. Check the matching record number and other verified fields.',
    'Open in Analyses to follow the exact source row or build an EVTX context view to examine neighboring events.',
  ]),
  card('Findings', 'Trace the attack graph', 'Findings / Attack graph', ['graph.png', 'guide-correlations.png'], [
    'Inspect hosts, ATT&CK tactics and techniques, or switch to Tagged rows to follow observations and saved tags.',
    'Open the evidence behind the cards, add an analyst node, and export a PNG or ATT&CK Navigator layer where appropriate.',
  ]),
  card('Findings', 'Investigate evidence correlations', 'Attack graph / Evidence correlations', ['guide-correlations.png', 'guide-correlations-evidence.png'], [
    'Pivot on hosts, accounts, addresses, hashes and related observations. Search and focus neighboring nodes to simplify large graphs.',
    'Observed links carry their source records. Same-host sequences are marked as candidates and can be filtered by time window.',
  ]),
  card('Actions and tracking', 'Track decisions and owners', 'Actions & tracking / Actions', ['guide-tracking.png', 'guide-entities.png'], [
    'Track status, priority, owner and due date across the case, client or library. Save client and mission details.',
    'Maintain indicators, machines and accounts, including compromise status and linked observations.',
  ]),
  card('Actions and tracking', 'Test a hypothesis', 'Investigation log / Hypotheses', ['guide-hypothesis.png', 'guide-tracking.png'], [
    'Filter tagged observations or review the connections and observed sequence. Correlate explicit process identity with recorded activity.',
    'Link facts for and against a hypothesis. Record pending checks and the verdict without removing the original observations.',
  ]),
  card('Report and handoff', 'Generate the right report', 'Case / Reports', ['report.png', 'template-import.png'], [
    'Build a technical report around bookmarked, filtered or selected evidence. Include the timeline chart and recorded coverage when useful.',
    'Use the client report for scope, findings, actions and indicators. Choose English or French, review and export.',
  ]),
  card('Report and handoff', 'Edit and save the draft in Host', 'Case / Client report drafts', ['report-draft.png', 'report-draft-saved.png'], [
    'Start from the case facts. Use the outline, find, formatting toolbar and tables to work directly in the document.',
    'Save or enable autosave, then reopen the same draft later. Preview the saved revision before generating HTML, Word or PDF.',
  ]),
  card('Report and handoff', 'Choose an Office template', 'Export / Import a template', ['template-import.png', 'guide-template-export.png'], [
    'Use the built-in layout or import a local DOCX for reports, intake and destruction. Follow-up workbooks accept XLSX.',
    'The scanner uses supported layout and field cues and fills them with the current case. Review masking before sharing.',
  ]),
  card('Report and handoff', 'Pack and restore the case', 'Cases / Portable case', ['handoff.png', 'guide-case-history.png'], [
    'Export the case as a portable archive with checked fingerprints, annotations and saved drafts. Leave private input templates local.',
    'Import it as a new working case. Use the case library to archive, reactivate or restore as your retention process requires.',
  ]),
  card('Report and handoff', 'Finish and retain an audit record', 'Case / Erase the case', ['guide-erasure.png', 'guide-certificate.png'], [
    'Select a deletion method, verify the case name, and follow the progress. Record the operator and supporting photos when required.',
    'Keep the HTML and Word certificate outside the erased case. Find the user guide and example collection in the repository.',
  ]),
] as const;

export const guideSeconds = 14;
