# Direct feedback and a private maintainer inbox

## Agreed intent

The user wants visitors to send feedback from Kogarasu without a GitHub account.
They chose a private inbox after considering automatic public GitHub Issues.
The existing prominent gold Feedback button and classic Qt appearance stay.
The maintainer supplied their ChatGPT account email privately for access control;
that address belongs in hosted server configuration, never the public repository.

## Experience

Feedback opens an in-app English dialog: Bug / Suggestion, a message (1–10,000
characters), an optional reply email, and Send / Close. Nothing is sent until
Envoyer is clicked. Only these fields, the application version and a random
submission identifier leave the machine. Ordinary network metadata still reaches the hosting provider. No case names, paths, evidence, logs,
screenshots or attachments are collected. A receipt confirms stored delivery.
Failures retain the draft and permit an explicit retry. The same submission ID
prevents duplicate records after an uncertain network response. Offline mode
refuses all outbound calls and leaves the message available to copy.

The welcome's Feedback action opens the same form without losing it when startup
finishes. Existing header layout, keyboard focus, escape and session dismissal
contracts continue to apply.

The maintainer gets a durable web inbox, with newest-first pagination and
New / Read / Archived states. Reading or changing a record requires ChatGPT
sign-in and server-side owner authorization. Submitted text is rendered as text.
Anonymous and other signed-in visitors cannot list, read or change feedback.

## Approaches

- Public GitHub Issues need an additional privileged relay and expose messages.
  The user explicitly replaced that choice with a private inbox.
- Email delivery needs a separate mail provider and its operational credentials.
- A hosted collector with durable D1 storage and a protected inbox supplies the
  chosen private channel without any account for senders. Use Sites hosting so it
  outlasts this Cloud task; this is the selected approach.

## Architecture and builder decisions

Kogarasu posts to its own `/api/feedback` route. That route validates a bounded
payload and forwards only the explicit fields to a fixed HTTPS collector. The
destination may be overridden only through server configuration. It never follows
redirects. Offline refusal happens before transport creation. Driver case prefixes
continue to use the ordinary relative API helper.

The collector is a small Worker ES module with D1. A short-lived, one-use challenge
and bounded per-address submissions limit anonymous writes; address-derived keys
are salted and raw IP addresses are not retained. Strict size/type validation,
prepared SQL, idempotency and no automatic transport retries apply independently
at the public boundary. Public responses contain receipts, never message text.

The public submission API and private inbox are separate authorization scopes.
Hosted ChatGPT identity headers are dispatch-owned. The configured owner email
can bootstrap one stable per-Site user ID; subsequent access uses that ID. A
missing owner setting fails closed. All inbox data and authenticated responses
are private/no-store. Status changes require same-origin POSTs.

Canonical receiver source lives in `deploy/feedback/` and is copied identically
to the Site's source repository for deployment. Migrations are schema-only and
run during deployment. Runtime secrets stay in Sites environment configuration.
Use the supported minimal Worker deployment format; the advertised Vinext/helper
files are absent from this executor and several referenced TS resources cannot
be read. No substitute authentication provider or session system is introduced.

The already published v0.18.1 tag and assets remain immutable. This work uses a
new feature branch and does not silently replace that release.

## Acceptance

1. A real Chromium user sends a message from Kogarasu without leaving the app or
   signing in; a live collector stores exactly that message and returns a receipt.
2. Empty/oversized/malformed submissions, failures, explicit retries, duplicates,
   startup timing, keyboard navigation and offline refusal have regression tests.
3. Anonymous/non-owner inbox access is denied; owner operations are checked with
   actual SQLite queries and the trusted identity interface. Live owner sign-in
   is verified when the available browser session permits it; otherwise state
   that verification limit explicitly rather than claiming it passed.
4. Hosted deployment, persistence, no public read path and configured owner access
   are checked. No credentials or owner email enter source or client assets.
5. Relevant existing browser, origin, Driver and offline regressions stay green;
   run the established complete Host workflow before calling the branch ready.

## Resolved builder contracts

- Submission IDs are 32 lowercase hex; kinds are bug/suggestion; versions are
  1–50 ASCII alphanumeric or .+-; all strings/bytes and statuses follow
  deploy/feedback/README.md. Message counts use Unicode code points at both ends.
- Every explicit retry gets a fresh 600-second challenge and preserves the
  immutable submitted snapshot/ID; edits after failure start a new submission.
  Insertion and challenge consumption are a D1 batch transaction.
- Owner bootstrap requires both dispatch identity headers, a matching configured
  email, and an atomic one-time binding to one stable Site ID.
- Issuance limits are 20/hour per address and 5,000/hour globally; cleanup removes
  up to 1,000 expired rows per table per challenge request. No message bodies or
  contacts enter application logs; runtime salt is generated in private D1 data.
- The local /status route never contacts the collector. The Driver propagates
  FIREBLADE_FEEDBACK_URL and FIREBLADE_OFFLINE to case Hosts; regression evidence
  must include the actual Docker argument/environment boundary.

Latest user correction: the startup invitation must be English. Use English for the public Kogarasu feedback form too; the maintainer’s separate private inbox may remain French.
