# Kogarasu 0.18.2 private-feedback acceptance

## Scope

The requested change replaces the GitHub new-issue link with an in-app sender
that needs no account, delivering to a durable private maintainer inbox. The
user chose the private inbox after briefly considering a GitHub relay. Their
latest correction requires an English startup invitation; the public form and
its delivery errors are English too. The separate maintainer inbox is French.

The published v0.18.1 tag and assets are historical and remain distinct from
this 0.18.2 candidate. This report is being finalized against the candidate CI.

## Behavior and boundaries

- The existing prominent gold Feedback button remains beside Checklist. Welcome
  Feedback opens the same form, retaining typed text through initial loading.
- Send explicitly transmits type, message, optional reply email, application
  version and a random submission identifier. No case content, paths, logs or
  screenshots are attached. Public responses contain only delivery receipts.
- A failed delivery retains the draft. An unchanged explicit retry keeps its ID
  and obtains a fresh one-use challenge; changed text starts a new submission.
  A late response cannot clear a replacement draft. No automatic replay occurs.
- Both boundaries limit JSON to 48 KiB and messages to 10,000 Unicode code
  points. Ill-formed Unicode is rejected. Receiver responses are bounded to
  4 KiB, idle timeouts apply, and the complete delivery has a 20-second deadline.
- Only an operator-configured HTTPS origin is accepted; redirects are refused.
  Explicit online delivery honors configured proxy/CA settings. Offline mode
  refuses delivery before transport creation and keeps text available to copy.
- The Driver forwards explicit receiver/offline settings at case creation.
  Existing case containers require recreation after environment changes. The
  real Docker lifecycle checks both environment values and the case API status.
- The submission API is public; every inbox operation separately checks Sites
  ChatGPT identity. A configured email bootstraps one stable per-Site owner ID.
  Missing configuration, anonymous requests and other accounts fail closed.
  The supplied owner email stays in hosted secret configuration, not source or
  the new feature commit metadata.
- D1 provides durable storage, transactional insertion/challenge consumption,
  atomic owner binding, bounded quotas and cleanup. Application logs contain
  no feedback bodies or contacts. Ordinary hosting/network metadata still
  reaches the hosting provider; the application does not retain raw IPs.

The [receiver source and full wire contract](../../../deploy/feedback/README.md)
record limits, migration and administration details. The advertised framework
and lifecycle helper files were unavailable in this executor, so the supported
minimal Worker ES-module deployment format was used. No replacement OAuth or
session system was introduced.

## Measured evidence

- Collector: 15 contracts passed against actual Node SQLite, covering durable
  storage, concurrent duplicates, one-use challenges, concurrent owner binding,
  unauthorized access, pagination, status changes, Unicode and quotas.
- Host transport and Driver command boundary: 28 passed with no skips; 55
  existing dependency warnings. The new global-deadline contract was observed
  failing (201 instead of 504) before the correction, then passed. Proxy and
  Driver propagation contracts were likewise observed failing before fixes.
- Broader existing/new neighbor campaign: 106 passed, no skips/failures; 93
  existing warnings, 215.55 s. This predates the last deadline/disclosure change;
  subsequent targeted API and four mobile/palette layout checks passed again.
- English invitation and in-app form contracts both failed against the earlier
  French/GitHub behavior before their implementation. Existing welcome/layout
  contracts were updated to the explicitly changed behavior, not removed.
- Fresh-browser real delivery: actual Uvicorn Host, Chromium and the deployed
  HTTPS collector, without mocked routes/transports or any sender account.
  The first stored receipt and exact fields were independently matched through an
  owner-authorized native D1 read. One browser tab and zero page errors.
- Hosted collector: Sites project `appgprj_6b28f825eca08191a0077cfeb556aaef`;
  deployed Worker source revision `88a9bda4085a378bc4862d2434faa173ac97e373`,
  deployment `appgdep_6b28fe321a20819191733ab3c8b5977b`, succeeded. The receiver
  was updated without changing its already applied schema migration.
- Anonymous inbox API requests returned 401; the page redirected to sign-in.
  Requests carrying fake identity headers also returned 401, verifying the
  hosted dispatch rejects untrusted identity claims. Real owner browser sign-in
  remains a separate verification item until observed.

Private inbox: https://kogarasu-feedback-23r.tuftedmill16.chatgpt.site/inbox

Complete working proofs, JUnit, source checks, screenshots and browser traces
are retained under `artifacts/private-feedback/`. Earlier red/intermediate
failures are labeled and are not passing qualification. Final whole-Host CI
and the independent branch review are pending in this draft.

The same full live-browser journey was then repeated at actual application
version 0.18.2: receipt `58ea1f23949d47b3a95c8a54a262deb0`, one tab, no account,
zero page errors, own Uvicorn server stopped. Its independent D1 readback is
recorded with the final candidate evidence.
