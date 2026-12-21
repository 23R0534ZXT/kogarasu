import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import { test } from "node:test";

const origin = "https://feedback.example.test";
const owner = {
  "oai-authenticated-user-id": "site-owner",
  "oai-authenticated-user-email": "maintainer@example.test",
};

// Exercise actual SQLite statements through D1's small prepared-statement interface.
class Statement {
  constructor(db, sql, args = []) { this.db = db; this.sql = sql; this.args = args; }
  bind(...args) { return new Statement(this.db, this.sql, args); }
  async first(column) {
    const row = this.db.prepare(this.sql).get(...this.args);
    return row ? (column ? row[column] : { ...row }) : null;
  }
  async all() {
    return { results: this.db.prepare(this.sql).all(...this.args).map(row => ({ ...row })), success: true };
  }
  async run() {
    const result = this.db.prepare(this.sql).run(...this.args);
    return { success: true, meta: { changes: Number(result.changes) } };
  }
}

async function fixture() {
  const file = new URL("../worker/index.js", import.meta.url);
  assert.ok(existsSync(file), "The anonymous collector has not been implemented yet");
  const { default: worker } = await import(file.href);
  const db = new DatabaseSync(":memory:");
  db.exec(readFileSync(new URL("../drizzle/0000_feedback.sql", import.meta.url), "utf8"));
  const env = {
    DB: {
      prepare: sql => new Statement(db, sql),
      async batch(statements) {
        db.exec("BEGIN IMMEDIATE");
        try {
          const results = [];
          for (const statement of statements) {
            const result = db.prepare(statement.sql).run(...statement.args);
            results.push({ success: true, meta: { changes: Number(result.changes) } });
          }
          db.exec("COMMIT");
          return results;
        } catch (error) { db.exec("ROLLBACK"); throw error; }
      },
    },
    FEEDBACK_OWNER_EMAIL: "maintainer@example.test",
  };
  async function request(path, { method = "GET", body, headers = {} } = {}) {
    return worker.fetch(new Request(origin + path, {
      method,
      headers: { "cf-connecting-ip": "203.0.113.42", ...(body === undefined ? {} : { "Content-Type": "application/json" }), ...headers },
      body: body === undefined ? undefined : JSON.stringify(body),
    }), env);
  }
  async function challenge() {
    const response = await request("/api/feedback/challenge");
    assert.equal(response.status, 200);
    return (await response.json()).challenge;
  }
  function submission(extra = {}) {
    return { submission_id: crypto.randomUUID().replaceAll("-", ""), kind: "bug", message: "La recherche ne retrouve pas ma ligne.", contact: "", version: "0.18.1", ...extra };
  }
  async function send(payload = submission()) {
    return request("/api/feedback", { method: "POST", body: { ...payload, challenge: await challenge() } });
  }
  return { worker, db, env, request, challenge, submission, send };
}

test("an anonymous message is durably stored and only a receipt is public", async () => {
  const f = await fixture();
  const payload = f.submission({ kind: "suggestion", message: "Ajouter un filtre éphémère 🐦", contact: "reader@example.test" });
  const response = await f.send(payload);
  assert.equal(response.status, 201);
  const receipt = await response.json();
  assert.deepEqual(Object.keys(receipt).sort(), ["id", "received"]);
  assert.equal(receipt.received, true);
  const row = f.db.prepare("SELECT * FROM feedback").get();
  assert.equal(row.message, payload.message);
  assert.equal(row.contact, payload.contact);
  assert.equal(row.kind, "suggestion");
  assert.equal(row.id, receipt.id);
  assert.equal(row.status, "new");
});

test("a lost-response retry returns the same receipt without a duplicate", async () => {
  const f = await fixture(), payload = f.submission();
  const one = await f.send(payload), two = await f.send(payload);
  assert.equal(one.status, 201);
  assert.equal(two.status, 200);
  assert.deepEqual(await one.json(), await two.json());
  assert.equal(f.db.prepare("SELECT count(*) AS n FROM feedback").get().n, 1);
  const conflict = await f.send({ ...payload, message: "Un autre message" });
  assert.equal(conflict.status, 409);
});

test("concurrent identical submissions store exactly one message", async () => {
  const f = await fixture(), payload = f.submission();
  const challenges = [await f.challenge(), await f.challenge()];
  const results = await Promise.all(challenges.map(challenge => f.request("/api/feedback", { method: "POST", body: { ...payload, challenge } })));
  assert.deepEqual(results.map(r => r.status).sort(), [200, 201]);
  assert.deepEqual(await results[0].json(), await results[1].json());
  assert.equal(f.db.prepare("SELECT count(*) AS n FROM feedback").get().n, 1);
});

test("anonymous and other-account visitors cannot read the inbox", async () => {
  const f = await fixture();
  await f.send();
  assert.equal((await f.request("/api/inbox")).status, 401);
  assert.equal((await f.request("/api/inbox", { headers: { ...owner, "oai-authenticated-user-email": "other@example.test" } })).status, 403);
  const page = await f.request("/inbox");
  assert.equal(page.status, 302);
  assert.equal(page.headers.get("Location"), "/signin-with-chatgpt?return_to=%2Finbox");
});

test("owner email bootstraps exactly one stable Site identity", async () => {
  const f = await fixture();
  assert.equal((await f.request("/api/inbox", { headers: owner })).status, 200);
  const sameEmailOtherId = { ...owner, "oai-authenticated-user-id": "different-site-identity" };
  assert.equal((await f.request("/api/inbox", { headers: sameEmailOtherId })).status, 403);
  f.env.FEEDBACK_OWNER_EMAIL = "new-address@example.test";
  assert.equal((await f.request("/api/inbox", { headers: owner })).status, 200);
});

test("concurrent owner bootstrap binds only one stable identity", async () => {
  const f = await fixture();
  const identities = ["first-owner", "second-owner"];
  const results = await Promise.all(identities.map(id => f.request("/api/inbox", { headers: { ...owner, "oai-authenticated-user-id": id } })));
  assert.deepEqual(results.map(r => r.status).sort(), [200, 403]);
  const row = f.db.prepare("SELECT value FROM settings WHERE key='owner_id'").get();
  assert.ok(identities.includes(row.value));
});

test("concurrent reuse of one challenge publishes only one distinct message", async () => {
  const f = await fixture(), challenge = await f.challenge();
  const results = await Promise.all([f.submission(), f.submission()].map(value => f.request("/api/feedback", { method: "POST", body: { ...value, challenge } })));
  assert.deepEqual(results.map(r => r.status).sort(), [201, 400]);
  assert.equal(f.db.prepare("SELECT count(*) AS n FROM feedback").get().n, 1);
});

test("missing admin configuration fails closed", async () => {
  const f = await fixture();
  delete f.env.FEEDBACK_OWNER_EMAIL;
  assert.equal((await f.request("/api/inbox", { headers: owner })).status, 503);
  assert.equal(f.db.prepare("SELECT value FROM settings WHERE key='owner_id'").get(), undefined);
});

test("only same-origin owner POSTs can change a message status", async () => {
  const f = await fixture();
  const { id } = await (await f.send()).json();
  const path = "/api/inbox/" + id;
  assert.equal((await f.request(path, { method: "POST", body: { status: "read" } })).status, 401);
  assert.equal((await f.request(path, { method: "POST", body: { status: "read" }, headers: owner })).status, 403);
  assert.equal((await f.request(path, { method: "POST", body: { status: "read" }, headers: { ...owner, Origin: "https://other.example.test" } })).status, 403);
  const response = await f.request(path, { method: "POST", body: { status: "read" }, headers: { ...owner, Origin: origin } });
  assert.equal(response.status, 200);
  assert.equal(f.db.prepare("SELECT status FROM feedback WHERE id=?").get(id).status, "read");
});

test("inbox pagination is bounded and keeps equal-time records distinct", async () => {
  const f = await fixture();
  for (let i = 0; i < 5; i++) await f.send(f.submission({ message: "Message " + i }));
  f.db.exec("UPDATE feedback SET created_at=1000");
  const one = await (await f.request("/api/inbox?limit=2", { headers: owner })).json();
  const two = await (await f.request("/api/inbox?limit=2&before=" + encodeURIComponent(one.next), { headers: owner })).json();
  assert.equal(one.items.length, 2);
  assert.equal(two.items.length, 2);
  assert.equal(new Set([...one.items, ...two.items].map(row => row.id)).size, 4);
  assert.equal((await f.request("/api/inbox?limit=500", { headers: owner })).status, 400);
});

test("message text is not interpolated into the inbox document", async () => {
  const f = await fixture();
  const text = '<img src=x onerror="alert(1)">';
  await f.send(f.submission({ message: text }));
  const response = await f.request("/inbox", { headers: owner });
  assert.equal(response.status, 200);
  const html = await response.text();
  assert.ok(!html.includes(text));
  assert.equal(response.headers.get("Cache-Control"), "private, no-store");
  assert.ok(!html.includes("maintainer@example.test"));
  const result = await (await f.request("/api/inbox", { headers: owner })).json();
  assert.equal(result.items[0].message, text);
});

test("validation rejects empty, extra-field, bad-type and excessive messages", async () => {
  for (const extra of [{ message: " \n " }, { message: "x".repeat(10001) }, { message: 9 }, { message: "\ud800" }, { contact: "a\nb@example.test" }, { kind: "unknown" }, { evidence_path: "private.csv" }]) {
    const f = await fixture();
    const response = await f.send(f.submission(extra));
    assert.equal(response.status, 400, JSON.stringify(extra).slice(0, 100));
    assert.equal(f.db.prepare("SELECT count(*) AS n FROM feedback").get().n, 0);
  }
});

test("10,000 multibyte characters fit and streamed oversized JSON is rejected", async () => {
  const f = await fixture();
  assert.equal((await f.send(f.submission({ message: "🐦".repeat(10000) }))).status, 201);
  const response = await f.worker.fetch(new Request(origin + "/api/feedback", { method: "POST", body: "x".repeat(49153), headers: { "Content-Type": "application/json" } }), f.env);
  assert.equal(response.status, 413);
});

test("only the exact JSON media type is accepted, with optional parameters", async () => {
  const f = await fixture();
  for (const media of ["application/jsonp", "application/json-seq", "application/json-invalid"]) {
    const response = await f.request("/api/feedback", { method: "POST", body: { ...f.submission(), challenge: await f.challenge() }, headers: { "Content-Type": media } });
    assert.equal(response.status, 415, media);
  }
  const response = await f.request("/api/feedback", { method: "POST", body: { ...f.submission(), challenge: await f.challenge() }, headers: { "Content-Type": "Application/JSON; charset=utf-8" } });
  assert.equal(response.status, 201);
});

test("a challenge is required, expires and cannot be consumed twice", async () => {
  const f = await fixture(), payload = f.submission();
  assert.equal((await f.request("/api/feedback", { method: "POST", body: payload })).status, 400);
  const challenge = await f.challenge();
  f.db.prepare("UPDATE challenges SET expires_at=0 WHERE token=?").run(challenge);
  assert.equal((await f.request("/api/feedback", { method: "POST", body: { ...payload, challenge } })).status, 400);
  const fresh = await f.challenge();
  assert.equal((await f.request("/api/feedback", { method: "POST", body: { ...payload, challenge: fresh } })).status, 201);
  assert.equal((await f.request("/api/feedback", { method: "POST", body: { ...f.submission(), challenge: fresh } })).status, 400);
});

test("anonymous quotas are bounded without retaining raw IP addresses", async () => {
  const f = await fixture();
  for (let i = 0; i < 20; i++) assert.equal((await f.request("/api/feedback/challenge")).status, 200);
  const response = await f.request("/api/feedback/challenge");
  assert.equal(response.status, 429);
  assert.ok(Number(response.headers.get("Retry-After")) > 0);
  const all = ["settings", "limits", "challenges"].map(name => f.db.prepare("SELECT * FROM " + name).all());
  assert.ok(!JSON.stringify(all).includes("203.0.113.42"));
});
