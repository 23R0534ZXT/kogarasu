# Investigation workspace additions

The requested additions preserve all existing investigation functions.

## Tree deletion

A file's context menu offers **Delete imported file…**, including source-file leaves.
The confirmation identifies the file and explains that parsed results and the audit
receipt remain. Only a case-owned copy, including one on an attached registered
import destination, may be removed. Originals outside case storage remain protected.
Changed files are refused; cancellation and errors leave the workspace intact.
Deleting one file must not delete its siblings or an entire artifact family.
Exclusive active views move to the session's closed analyses; shared grids remain
open and hide the deleted source leaf. Parsed files remain available for provenance.

## Investigation spreadsheet

Keep the current log and add a spreadsheet view over the same observations. Support
inline editing, keyboard navigation, rectangular and row/column selections, TSV
copy/paste, clear/fill-down, undo/redo, sorting, column filters, and CSV export.
Columns can be added, renamed, resized, reordered, hidden and frozen. Custom column
values persist in the case and are included in XLSX exports. Source references are
read-only and still open the existing source/details interfaces.

Mutations are atomic, validate values using existing observation rules, preserve
unmodified provenance, and reject concurrent cell or column changes. No formula or
HTML execution is introduced. Existing observations, tags, actions, correlations,
filters, report exports and the detailed observation editor remain available.

## Constraints

- Package version remains `0.16.7`.
- Preserve existing case and provenance formats; new sheet metadata is optional.
- Use existing Python/FastAPI and browser JavaScript; no external spreadsheet service.
- Test with synthetic temporary evidence, including registered external storage.
- Validate edits and deletion before stable publication.
