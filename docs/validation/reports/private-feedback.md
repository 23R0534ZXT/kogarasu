# Kogarasu 0.18.2 private-feedback acceptance

The candidate on `feature/private-feedback` adds account-free, in-app feedback
and a durable private maintainer inbox. The startup invitation and public form
are English, following the user's correction. The private inbox is French.
The published v0.18.1 tag and assets remain separate.

Application code: `b9e81832a13962676e7b6036e1a6c367f4bf8f83`.
Qualification head: `37901e1dac043a760fbdaed1ccd752b63422298b` adds only
test-harness and CI proof-collection corrections; application/deployment bytes
are unchanged.
[Machine-readable evidence](private-feedback-evidence.json).

## User behavior

The prominent gold Feedback button remains beside Checklist. Welcome Feedback
opens the same form and retains keyboard focus while startup or a linked source
finishes loading. The linked source opens after the form closes, provided the
fragment still requests it. The English invitation begins:

> Kogarasu is still young and evolving quickly. It needs your help to improve!
> Use the Feedback button to report a bug or suggest an improvement.

Send transmits only type, entered message, optional reply email, application
version and a random submission identifier. No case content, paths, logs or
screenshots are attached. A receipt means the receiver stored the message.
Senders need neither a GitHub nor ChatGPT account. No public Issue is created.

A failed delivery retains the draft. An identical explicit retry retains its
identifier, even after an edit is undone. A different submitted draft gets a
new identifier. A late receipt cannot erase replacement text. There is no
automatic replay or persistent on-disk feedback draft.

Offline mode refuses delivery before transport creation and keeps text available
to copy. Both Compose deployments preserve unset, explicitly empty and overridden
receiver settings. Driver settings apply when case containers are created;
existing case containers require recreation after environment changes.

## Delivery and private access

Both servers bound JSON to 48 KiB and messages to 10,000 Unicode code points,
rejecting ill-formed Unicode. Host bounds receiver responses to 4 KiB, applies
idle timeouts and a 20-second overall deadline. Browser and Host refuse feedback
redirects. Online delivery honors configured HTTPS proxy/CA settings.

The receiver uses D1 prepared queries, atomic insertion/challenge consumption,
unique submission IDs, bounded challenge quotas and expired-row cleanup. It does
not log bodies/contacts or retain raw IP addresses. Ordinary hosting/network
metadata still reaches the hosting provider.

Private inbox: https://kogarasu-feedback-23r.tuftedmill16.chatgpt.site/inbox

The public submission API and private inbox have separate authorization scopes.
Every inbox read and update checks dispatch-owned ChatGPT identity. A configured
email atomically bootstraps one stable per-Site owner ID; later authorization uses
that ID. Missing configuration, anonymous visitors and other accounts fail closed.
Status changes require same-origin POSTs. Text is rendered as text, with bounded
pagination. The owner's email stays in hosted secret configuration and is absent
from the feature source, client assets and new Git commit metadata.

See the [receiver contract](../../../deploy/feedback/README.md) and
[Host configuration](../../../deploy/host/README.md#direct-feedback).

## Measured evidence

| Check | Observed result |
| --- | --- |
| Final affected API, Chromium, Driver-command and rendered-Compose campaign | 104 passed, zero skips/failures/errors; 61 existing dependency warnings; 136.03 s. |
| Collector contracts using actual Node SQLite | 16 passed, zero skips/failures; build and artifact validation passed. Includes concurrent duplicate delivery, challenge consumption, owner binding, private operations, pagination, Unicode and exact JSON media type. |
| Private inbox rendering | Three real Chromium widths (390, 760, 1400), actual Worker-rendered HTML with synthetic trusted-identity/API fixtures; long report/contact wrapping, text rendering and archive interaction passed. This is not a live-login proof. |
| Final real anonymous journey | Fresh Chromium, actual Uvicorn Host 0.18.2 and deployed HTTPS collector, no mocked routes/transports or sender account. One tab, zero page errors, owned server stopped. Receipt `f704f6c59ce64482b76b98ad09d0e36f` and every explicit field independently matched through owner-authorized native D1 readback. |
| Live hosted read boundary | Anonymous API 401, anonymous inbox page 302 to sign-in; fake identity headers still 401, confirming dispatch rejects untrusted claims. Lookalike JSON media type 415. |
| Live owner access | The user opened the live inbox and confirmed all four validation messages visible. A native D1 read then confirmed persistent owner binding exists; its value was not recorded. |
| Actual Writer round trip | One passing execution, zero skips, with current-source Host and installed LibreOfficeDev 26.8.0.0.alpha0: masked ODT export, cancel/reimport, revised copy and delivered PDF. No application request intercepted. This does not claim converter equivalence with the production image. |
| Complete Host CI | [Run 50797397956](https://github.com/23R0534ZXT/kogarasu/actions/runs/50797397956) succeeded on the qualification head; all seven jobs passed. |
| Complete core/API | 4,561 passed, 146 conditional skips, no failures/errors; 1,185 warnings; 1,078.88 s. Extended archive qualification separately passed 33 checks. |
| Complete Chromium matrix | 933 passed, one conditional Writer skip; all 934 collected identities reconciled, no missing/duplicate identities. The exact skipped class/name passed in the separate actual Writer replay above. This is not a single 934-pass CI invocation. |
| Production images and offline package | Host and Driver built; Driver startup passed. The standard offline installer passed checksum, isolated-network, readers, investigation, export and persistence checks. |
| Real-image GUI | 22 passed, zero skips/failures; 42.69 s. |
| Actual Docker Driver lifecycle | One executed test passed, zero skips; 34.06 s, all five phases. Four case-container generations carried the exact feedback/offline environment. Offline status and POST refusal, case isolation, persisted notes, source bytes/hashes, prefixed export and owned cleanup passed. The uploaded proof archive was independently checked. |

Earlier qualification includes 106 passing neighbor cases and 25 passing
gallery/publication-workflow cases. These overlap other campaigns and are not
summed into an inflated unique-test total. Earlier expected RED runs and test
harness setup errors are preserved separately and do not count as passing proof.

## Independent review and corrections

One fresh whole-branch review covered `82e6d35d..c08eae45`. Four Important and
three Minor demonstrated findings were accepted and corrected in one pass:

- Identical retries after an undone edit now keep their original ID.
- Evidence-link startup waits for Feedback instead of opening a competing dialog.
- Both Compose deployments forward receiver/offline controls, preserving unset
  versus explicitly empty values.
- Browser feedback requests refuse 307/308 redirects before another target is
  requested; failed text and retry identity remain intact.
- Long private reports and contacts wrap at compact and desktop widths.
- Receiver JSON media types match exactly, with optional parameters accepted.
- Recovered availability checks clear their stale notice while preserving a
  delivery failure or receipt.

Every correction has an observed RED followed by GREEN regression. Final targeted
qualification passed 104/104, collector qualification 16/16. Additional Host
streaming coverage verifies that a 50,000-byte body arriving in multiple chunks
without Content-Length is rejected before collector access. No review finding is
deferred. The final complete Host workflow passed on the qualification head.

An earlier complete CI run found two failures in an old upload-test helper under
FastAPI 0.168.3: lazy router entries do not all have a path. The helper now skips
non-path entries while preserving its bounded-read and interrupted-transfer
cleanup assertions. All 30 local API/upload cases passed on FastAPI 0.165.0;
the corrected full CI supplies the observed 0.168.3 compatibility proof. The
failed run (4,559 passed, two failed, 146 conditional skips) remains rejected.

The next run passed the complete core/API and Chromium suites, offline package
and all 22 real-image GUI cases. Its actual offline Driver exercise exposed a
harness limitation: JavaScript expression polling is refused by the unchanged
offline CSP. The harness now waits for visible controls and row counts. Partial
failure capture reads back only imports whose source hashes were already
verified; a successful five-phase run still requires both A/B imports. CI uploads
explicit report/proof files rather than root-owned live runtime volumes. The
32 local workflow/offline contracts passed; the actual corrected Docker Driver
and proof upload both passed in the final CI. The downloaded archive independently
matched both acquired CSV files to the deterministic original fixture bytes and
recorded hashes. It contained all five passing phases, no page/API or cleanup
errors, and no raw live runtime-volume directory.

## Hosted source and limits

The collector's current source is `b8011ae378718331f38f4e4b4a7210c1e082a509`,
saved Site version 3, deployment `appgdep_6b290b7022a08191a17a7ace19175a34`:
succeeded, environment revision 1. Canonical receiver files match the Site source
checkout; the machine-readable receipt records the Worker hash. The existing
applied migration was not rewritten. Four clearly labeled synthetic validation
messages remain in the private inbox; no investigation data was submitted.

The shared browser failed to initialize with a sandbox error. The user then
opened the live inbox and confirmed seeing all four validation messages after
sign-in. A subsequent native D1 read confirmed the persistent owner binding
exists, without recording its value. This is user-attested live access plus
independent persistence evidence, not an automated owner-browser execution. Production archive/status clicks were
not observed; status writes are covered by actual SQLite contracts and the local
real-browser inbox fixture.

The 146 conditional core identities match recorded passing identities from the
0.18.1 campaigns. This is historical identity reconciliation, not a fresh native
execution; image and Driver executions on this candidate are recorded separately.
The real-artifact pack has one documented input limit: its pinned dirty
UsrClass.dat lacks transaction logs, so RECmd refuses that file and Shellbags
retains 523 rows with an explicit readable-base warning. It is not counted as an
unqualified all-pass import.

This feature qualification does not replace the historical 0.18.1 Windows/kernel
records or assert that those native gates ran again for 0.18.2. No 0.18.2 tag,
release assets or registry image was published by this feature work.

## Recorded decisions

- Use the dedicated Cloud checkout and feature branch instead of another manual
  worktree, preserving the existing environment/artifacts. Concurrent authors
  would need ordinary branch coordination.
- Use the supported minimal Worker ES-module deployment because the advertised
  framework/lifecycle helper files were unavailable. This costs framework
  conveniences and leaves a small explicit deployment implementation to maintain.
- Honor configured HTTPS proxy/CA settings for explicit online delivery. The
  configured proxy receives normal network metadata.
- Use English for the public form and errors, French for the separate private
  inbox. French-speaking senders therefore receive an English public interface.
- Correct all three demonstrated minor defects too, following the user's request
  to fix known bugs over the skill's default of deferring minor findings. This
  added regression work and one collector redeployment.
- Initially keep owner sign-in unverified after the browser startup error; later
  record the user's explicit four-message confirmation and persisted binding.
  Automated owner-browser clicks remain outside the observed evidence.
- Treat final CI/images/offline/Driver results as execution gates, rather than
  inferring them from the review. Obsolete-source CI alone would be insufficient.
- Keep 0.18.2 publication distinct from the already published 0.18.1. Installed
  0.18.1 users do not receive the new sender or English invitation until updating.

Working JUnit, logs, screenshots, traces, live receipts and review are retained
under `artifacts/private-feedback/`. This task's ledger and decisions are archived
there without deleting their contents. The feature branch is preserved for review;
no merge, version tag, release asset or registry publication is part of this finish.
