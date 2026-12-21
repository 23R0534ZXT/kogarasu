# Feedback before the 0.18.1 publication

The user requests a highly visible **Feedback** button beside **Checklist**, at
the top right, using Kogarasu's compact classic Qt appearance. A small startup
window explains that the young project is evolving quickly and invites bug
reports and suggestions. This extends the already authorized 0.18.1 publication.

Use the existing menu bar, button styling and accessible modal manager. A raised,
rectangular gold button keeps the label legible in both palettes. Keep Checklist
and Feedback together when the compact menu wraps. Feedback opens the project's
existing public GitHub Issues page for a new report in a separate tab, only after
an explicit click; no case content is attached automatically.

The French welcome explains the requested message, with **Feedback** and
**J'ai compris** actions. Show it before the workspace becomes interactive, once
per browser session after dismissal, including new tool tabs. Use a first-party
session cookie containing only the dismissal flag, with tab session storage as
a fallback. Escape dismisses it too; keyboard focus
stays in the dialog and returns to the header button. Blocked session storage
must still allow the analyst to close the window and use the app.

Alternatives considered: a permanent banner would not supply the requested small
window; a new in-app reporting service would add an unrequested backend. The
existing GitHub Issues destination is already linked in README.md.

Qualify genuine browser interactions, then rerun the native/clean-image gates and
the complete Host workflow on the new candidate before publishing. The earlier
accepted CI remains historical evidence for its own revision.
