# Kogarasu feedback receiver

This separate Worker stores explicit user feedback in D1 and provides a private
maintainer inbox. Senders need no GitHub or ChatGPT account. The submission API
is public; reading or changing feedback requires the owner's verified ChatGPT
identity. The published v0.18.1 source/tag is not replaced by this feature.

## Development and publication

Node 24 runs the tests with its actual SQLite implementation; there are no npm
dependencies to install. Run `npm test`, `npm run build`, then `npm run validate`.
The D1 migrations are schema-only. Never alter an applied migration; append a
new numbered file. Sites applies migrations when deploying.

Canonical source is this directory. Copy it identically to the Site source
checkout before pushing, building and packaging. The archive includes the hosting
manifest, Worker build and migrations from that exact source commit. The maintained
minimal Worker artifact format is used because the advertised framework/lifecycle
helper files are unavailable in this Cloud executor.

Set `FEEDBACK_OWNER_EMAIL` as a hosted secret before deploying. It is not a sender
address, an email delivery service or a public contact field. The first matching
verified ChatGPT account atomically binds its stable per-Site user ID in D1.
After binding, another account with the same email is still denied. Removing the
owner setting fails closed. An owner transfer needs an explicit administrative
procedure; it is not inferred from a new email address.

The hosting audience must allow anonymous access to the submission API. `/inbox`
and every `/api/inbox` operation enforce owner authorization independently; do not
remove these checks when changing platform sharing. Sites dispatch owns the
`oai-authenticated-user-id` and `oai-authenticated-user-email` headers, sign-in,
sign-out and callbacks. Do not expose this Worker directly through a proxy that
lets callers forge trusted identity headers.

## Wire contract

`GET /api/feedback/challenge` returns `{challenge: <32 lowercase hex>, expires_in:
600}`. `POST /api/feedback` accepts JSON only, at most 48 KiB, with exactly:

- `submission_id`: 32 lowercase hexadecimal characters, retained on explicit retry;
- `challenge`: a fresh one-use challenge for each delivery attempt;
- `kind`: `bug` or `suggestion`;
- `message`: nonblank, at most 10,000 Unicode code points;
- `contact`: empty or an email up to 254 characters;
- `version`: 1–50 ASCII letters, numbers, `.` / `+` / `-`.

A stored delivery returns HTTP 201 and `{id: <32 lowercase hex>, received: true}`.
An identical retry returns HTTP 200 and the original receipt. Changing a payload
under an existing submission ID returns 409. Challenge consumption and insertion
are one D1 batch transaction; concurrent duplicates create one record. Missing or
expired challenges return 400, invalid content types 415, excess bytes 413, quota
exhaustion 429 with Retry-After, and unavailable storage 503. No automatic replay
is performed by the receiver or sender transport.

Challenge issuance is bounded to 20/hour per egress address and 5,000/hour globally.
This permits shared egress but is not a guarantee against deliberate denial of
service. Challenges expire after ten minutes; old challenge/quota rows are removed
in bounded 1,000-row batches. A secure random salt is generated and stored as
private runtime data in D1, so raw network addresses are not retained by this
application. Ordinary hosting/network metadata is still handled by the provider.
The application does not log request bodies, contact details or message text.

## Inbox

`/inbox` redirects unsigned visitors through Sites ChatGPT sign-in. The configured
owner can list at most 50 records per page through `/api/inbox`; pagination uses
the last `[created_at,id]` pair. Optional `status` is `new`, `read`, or `archived`.
`POST /api/inbox/:id` with `{status: ...}` requires owner identity and same-origin
browser headers. GETs do not change read status. Responses are private/no-store;
messages and contacts are rendered as text, never HTML.
