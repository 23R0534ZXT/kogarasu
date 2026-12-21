// Public anonymous submission; every inbox operation is owner-authorized server-side.
const MAX_BYTES = 48 * 1024;
const ID = /^[0-9a-f]{32}$/;
const ownHeaders = {
  "Cache-Control": "private, no-store",
  "X-Content-Type-Options": "nosniff",
  "Referrer-Policy": "no-referrer",
  "Content-Security-Policy": "default-src 'self'; connect-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
};

class Refusal extends Error {
  constructor(status, message, headers = {}) { super(message); this.status = status; this.headers = headers; }
}
function json(value, status = 200, headers = {}) {
  return new Response(JSON.stringify(value), { status, headers: { ...ownHeaders, "Content-Type": "application/json; charset=utf-8", ...headers } });
}
function uuid() { return crypto.randomUUID().replaceAll("-", ""); }
function need(value, message = "Le message est invalide.") { if (!value) throw new Refusal(400, message); }
function exactFields(value, fields) {
  need(value && typeof value === "object" && !Array.isArray(value));
  need(Object.keys(value).every(key => fields.includes(key)));
}
async function body(request) {
  if (request.headers.get("Content-Type")?.split(";", 1)[0].trim().toLowerCase() !== "application/json") throw new Refusal(415, "Un message JSON est requis.");
  const declared = request.headers.get("Content-Length");
  if (declared !== null && (!/^\d+$/.test(declared) || Number(declared) > MAX_BYTES)) throw new Refusal(413, "Le message est trop volumineux.");
  const reader = request.body?.getReader();
  if (!reader) throw new Refusal(400, "Le message est vide.");
  const chunks = []; let size = 0;
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      size += value.byteLength;
      if (size > MAX_BYTES) { await reader.cancel(); throw new Refusal(413, "Le message est trop volumineux."); }
      chunks.push(value);
    }
  } finally { reader.releaseLock(); }
  const bytes = new Uint8Array(size); let offset = 0;
  for (const chunk of chunks) { bytes.set(chunk, offset); offset += chunk.byteLength; }
  try { return JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(bytes)); }
  catch { throw new Refusal(400, "Le message JSON est invalide."); }
}
function submission(value) {
  exactFields(value, ["submission_id", "challenge", "kind", "message", "contact", "version"]);
  need(typeof value.submission_id === "string" && ID.test(value.submission_id));
  need(value.kind === "bug" || value.kind === "suggestion");
  need(typeof value.message === "string" && value.message.isWellFormed() && value.message.trim().length > 0 && Array.from(value.message).length <= 10000);
  need(typeof value.contact === "string" && value.contact.isWellFormed() && value.contact.length <= 254 && (!value.contact || /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(value.contact)));
  need(typeof value.version === "string" && /^[A-Za-z0-9.+-]{1,50}$/.test(value.version));
  need(typeof value.challenge === "string" && ID.test(value.challenge));
  return value;
}
async function addressKey(request, env) {
  let salt = await env.DB.prepare("SELECT value FROM settings WHERE key='rate_salt'").first("value");
  if (!salt) {
    await env.DB.prepare("INSERT OR IGNORE INTO settings (key,value) VALUES ('rate_salt',?)").bind(uuid() + uuid()).run();
    salt = await env.DB.prepare("SELECT value FROM settings WHERE key='rate_salt'").first("value");
  }
  const ip = request.headers.get("cf-connecting-ip") || "unknown";
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(salt + "|" + ip));
  return Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, "0")).join("");
}
async function quota(env, bucket, limit, now) {
  const expires = (Math.floor(now / 3600000) + 1) * 3600000;
  const row = await env.DB.prepare("INSERT INTO limits (bucket,attempts,expires_at) VALUES (?,1,?) ON CONFLICT(bucket) DO UPDATE SET attempts=attempts+1 WHERE attempts < ? RETURNING attempts")
    .bind(bucket, expires, limit).first();
  if (!row) throw new Refusal(429, "Trop de tentatives. Réessayez plus tard.", { "Retry-After": String(Math.max(1, Math.ceil((expires - now) / 1000))) });
}
async function issueChallenge(request, env) {
  const now = Date.now(), hour = Math.floor(now / 3600000);
  await env.DB.prepare("DELETE FROM challenges WHERE token IN (SELECT token FROM challenges WHERE expires_at < ? LIMIT 1000)").bind(now).run();
  await env.DB.prepare("DELETE FROM limits WHERE bucket IN (SELECT bucket FROM limits WHERE expires_at < ? LIMIT 1000)").bind(now).run();
  await quota(env, "global:" + hour, 5000, now);
  const address = await addressKey(request, env);
  await quota(env, address + ":" + hour, 20, now);
  const token = uuid();
  await env.DB.prepare("INSERT INTO challenges (token,address_key,expires_at) VALUES (?,?,?)").bind(token, address, now + 600000).run();
  return json({ challenge: token, expires_in: 600 });
}
function sameSubmission(row, value) {
  return ["kind", "message", "contact", "version"].every(key => row[key] === value[key]);
}
async function receive(request, env) {
  const value = submission(await body(request));
  let row = await env.DB.prepare("SELECT * FROM feedback WHERE submission_id=?").bind(value.submission_id).first();
  if (row) {
    if (!sameSubmission(row, value)) throw new Refusal(409, "Ce numéro d’envoi correspond déjà à un autre message.");
    return json({ id: row.id, received: true });
  }
  const address = await addressKey(request, env), now = Date.now(), id = uuid();
  const results = await env.DB.batch([
    env.DB.prepare("INSERT OR IGNORE INTO feedback (id,submission_id,kind,message,contact,version,created_at) SELECT ?,?,?,?,?,?,? WHERE EXISTS (SELECT 1 FROM challenges WHERE token=? AND address_key=? AND expires_at>=? AND used=0)")
      .bind(id, value.submission_id, value.kind, value.message, value.contact, value.version, now, value.challenge, address, now),
    env.DB.prepare("UPDATE challenges SET used=1 WHERE token=? AND address_key=? AND expires_at>=? AND used=0")
      .bind(value.challenge, address, now),
  ]);
  row = await env.DB.prepare("SELECT * FROM feedback WHERE submission_id=?").bind(value.submission_id).first();
  if (!row) throw new Refusal(400, "L’autorisation d’envoi a expiré. Réessayez.");
  if (!sameSubmission(row, value)) throw new Refusal(409, "Ce numéro d’envoi correspond déjà à un autre message.");
  return json({ id: row.id, received: true }, results[0].meta.changes ? 201 : 200);
}
async function ownerAccess(request, env) {
  const configured = env.FEEDBACK_OWNER_EMAIL?.trim().toLowerCase();
  if (!configured) throw new Refusal(503, "La boîte privée n’est pas encore configurée.");
  // These identity headers belong to Sites dispatch, not to client form fields.
  const id = request.headers.get("oai-authenticated-user-id");
  const email = request.headers.get("oai-authenticated-user-email");
  if (!id || !email || id.length > 200) throw new Refusal(401, "Connectez-vous pour ouvrir la boîte privée.");
  let bound = await env.DB.prepare("SELECT value FROM settings WHERE key='owner_id'").first("value");
  if (!bound) {
    if (email.trim().toLowerCase() !== configured) throw new Refusal(403, "Ce compte n’a pas accès à la boîte privée.");
    await env.DB.prepare("INSERT OR IGNORE INTO settings (key,value) VALUES ('owner_id',?)").bind(id).run();
    bound = await env.DB.prepare("SELECT value FROM settings WHERE key='owner_id'").first("value");
  }
  if (id !== bound) throw new Refusal(403, "Ce compte n’a pas accès à la boîte privée.");
}
function sameOrigin(request) {
  if (request.headers.get("Origin") !== new URL(request.url).origin || request.headers.get("Sec-Fetch-Site") === "cross-site") throw new Refusal(403, "Ouvrez cette action dans la boîte privée.");
}
async function inbox(request, env, url) {
  await ownerAccess(request, env);
  const limit = Number(url.searchParams.get("limit") || 50);
  need(Number.isInteger(limit) && limit >= 1 && limit <= 50);
  const status = url.searchParams.get("status") || "";
  need(!status || ["new", "read", "archived"].includes(status));
  let before = null;
  if (url.searchParams.has("before")) {
    try { before = JSON.parse(url.searchParams.get("before")); } catch { throw new Refusal(400, "La page demandée est invalide."); }
    need(Array.isArray(before) && before.length === 2 && Number.isSafeInteger(before[0]) && typeof before[1] === "string" && ID.test(before[1]));
  }
  const conditions = [], args = [];
  if (status) { conditions.push("status=?"); args.push(status); }
  if (before) { conditions.push("(created_at < ? OR (created_at=? AND id < ?))"); args.push(before[0], before[0], before[1]); }
  const rows = await env.DB.prepare("SELECT id,kind,message,contact,version,created_at,status FROM feedback" + (conditions.length ? " WHERE " + conditions.join(" AND ") : "") + " ORDER BY created_at DESC,id DESC LIMIT ?").bind(...args, limit + 1).all();
  const items = rows.results.slice(0, limit), last = items.at(-1);
  return json({ items, next: rows.results.length > limit ? JSON.stringify([last.created_at, last.id]) : null });
}

const STYLE = `:root{color-scheme:light;--bg:#e6e4df;--panel:#f8f7f3;--line:#797b7d;--ink:#202326;--muted:#555c61}*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:16px Arial,sans-serif}header{background:#374957;color:#fff;padding:12px 18px;font-weight:bold;border-bottom:2px solid #162733}main{max-width:1180px;margin:20px auto;padding:0 12px}button,select,a.button{font:inherit;padding:5px 12px;border:1px solid #666b70;border-radius:2px;background:linear-gradient(#fff,#dddcd5);box-shadow:inset 1px 1px #fff;color:#202326;cursor:pointer}button:focus-visible,select:focus-visible,a:focus-visible{outline:3px solid #886100;outline-offset:2px}button:disabled{opacity:.55;cursor:wait}.toolbar{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:12px}.workspace{display:grid;grid-template-columns:360px minmax(0,1fr);gap:12px}.panel{min-width:0;overflow-wrap:anywhere;background:var(--panel);border:1px solid var(--line);padding:16px;box-shadow:inset 1px 1px #fff}.list{padding:0;min-height:320px}.item{display:block;width:100%;text-align:left;border:0;border-bottom:1px solid #b9b9b1;border-radius:0;padding:12px;background:transparent;box-shadow:none}.item[aria-current=true]{background:#d7e3ed}.meta{display:block;color:var(--muted);font-size:.875rem;margin:5px 0}.new{font-weight:bold}pre{white-space:pre-wrap;overflow-wrap:anywhere;font:inherit;line-height:1.55}.error{color:#8f180e;font-weight:bold}.button{display:inline-block;text-decoration:none}.empty{color:var(--muted);padding:16px}.actions{display:flex;gap:8px;flex-wrap:wrap}h1{font-size:1.35rem;margin-top:0}h2{font-size:1.1rem}@media(max-width:740px){.workspace{grid-template-columns:minmax(0,1fr)}.list{min-height:0}}`;
const INBOX_SCRIPT = `const list=document.querySelector('#list'),detail=document.querySelector('#detail'),notice=document.querySelector('#notice'),filter=document.querySelector('#filter');let rows=[],next=null,before=null,busy=false;
function el(tag,text,cls){const node=document.createElement(tag);if(text!==undefined)node.textContent=text;if(cls)node.className=cls;return node}
function message(text,error=false){notice.textContent=text;notice.className=error?'error':''}
async function api(path,options){const response=await fetch(path,{credentials:'same-origin',...options});const data=await response.json();if(!response.ok)throw Error(data.error||'Le service ne répond pas.');return data}
function controls(value){busy=value;document.querySelectorAll('button,select').forEach(node=>node.disabled=value);document.querySelector('#next').disabled=value||!next}
function show(row){detail.replaceChildren();detail.append(el('h2',row.kind==='bug'?'Signalement de bug':'Suggestion'),el('p',new Date(row.created_at).toLocaleString('fr-FR')+' · Kogarasu '+row.version,'meta'),el('pre',row.message));if(row.contact)detail.append(el('p','Contact : '+row.contact));const actions=el('div',undefined,'actions');for(const [state,label] of [['read','Marquer comme lu'],['archived','Archiver'],['new','Rouvrir']]){if(state===row.status)continue;const button=el('button',label);button.onclick=async()=>{if(busy)return;controls(true);try{await api('/api/inbox/'+row.id,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({status:state})});await load()}catch(error){message(error.message,true)}finally{controls(false)}};actions.append(button)}detail.append(actions)}
async function load(){controls(true);message('Chargement…');try{const query=new URLSearchParams({limit:'30'});if(filter.value)query.set('status',filter.value);if(before)query.set('before',before);const data=await api('/api/inbox?'+query);rows=data.items;next=data.next;list.replaceChildren();detail.replaceChildren(el('p','Sélectionnez un retour.','empty'));for(const row of rows){const button=el('button',undefined,'item'+(row.status==='new'?' new':''));button.append(el('span',(row.kind==='bug'?'Bug':'Suggestion')+' · '+row.message.slice(0,80)),el('span',new Date(row.created_at).toLocaleString('fr-FR')+' · '+({new:'Nouveau',read:'Lu',archived:'Archivé'}[row.status]),'meta'));button.onclick=()=>{list.querySelectorAll('button').forEach(node=>node.removeAttribute('aria-current'));button.setAttribute('aria-current','true');show(row)};list.append(button)}if(!rows.length)list.append(el('p','Aucun retour dans cette vue.','empty'));message(rows.length+' retour(s) affiché(s).')}catch(error){message(error.message,true)}finally{controls(false)}}
document.querySelector('#refresh').onclick=()=>load();filter.onchange=()=>{before=null;load()};document.querySelector('#first').onclick=()=>{before=null;load()};document.querySelector('#next').onclick=()=>{before=next;load()};load();`;
function page(inboxPage = false) {
  const content = inboxPage
    ? `<div class="toolbar"><h1>Boîte privée Feedback</h1><button id="refresh">Actualiser</button><label>Afficher <select id="filter"><option value="">Tous</option><option value="new">Nouveaux</option><option value="read">Lus</option><option value="archived">Archivés</option></select></label><a href="/signout-with-chatgpt?return_to=%2F" target="_top">Déconnexion</a></div><p id="notice" role="status" aria-live="polite"></p><div class="workspace"><div class="panel list" id="list"></div><section class="panel" id="detail" aria-label="Contenu du retour"></section></div><div class="toolbar" style="margin-top:12px"><button id="first">Plus récents</button><button id="next" disabled>Page suivante</button></div><script>${INBOX_SCRIPT}</script>`
    : `<section class="panel"><h1>Boîte privée Feedback</h1><p>Les utilisateurs envoient leurs signalements et suggestions directement depuis Kogarasu, sans compte.</p><p>La consultation des retours est réservée au compte du mainteneur.</p><a class="button" href="/signin-with-chatgpt?return_to=%2Finbox" target="_top">Ouvrir ma boîte privée</a></section>`;
  return new Response(`<!doctype html><html lang="fr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Kogarasu — Feedback</title><style>${STYLE}</style></head><body><header>Kogarasu · Feedback</header><main>${content}</main></body></html>`, { headers: { ...ownHeaders, "Content-Type": "text/html; charset=utf-8" } });
}

export async function route(request, env) {
  const url = new URL(request.url), path = url.pathname;
  if (path === "/" && request.method === "GET") return page();
  if (path === "/health" && request.method === "GET") return json({ status: "ok", service: "kogarasu-feedback" });
  if (path === "/api/feedback/challenge" && request.method === "GET") return issueChallenge(request, env);
  if (path === "/api/feedback" && request.method === "POST") return receive(request, env);
  if (path === "/inbox" && request.method === "GET") {
    try { await ownerAccess(request, env); }
    catch (error) {
      if (error instanceof Refusal && error.status === 401) return new Response(null, { status: 302, headers: { ...ownHeaders, Location: "/signin-with-chatgpt?return_to=%2Finbox" } });
      throw error;
    }
    return page(true);
  }
  if (path === "/api/inbox" && request.method === "GET") return inbox(request, env, url);
  const match = /^\/api\/inbox\/([0-9a-f]{32})$/.exec(path);
  if (match && request.method === "POST") {
    await ownerAccess(request, env); sameOrigin(request);
    const value = await body(request); exactFields(value, ["status"]); need(["new", "read", "archived"].includes(value.status));
    const result = await env.DB.prepare("UPDATE feedback SET status=? WHERE id=?").bind(value.status, match[1]).run();
    if (!result.meta.changes) throw new Refusal(404, "Ce retour est introuvable.");
    return json({ updated: true });
  }
  return json({ error: "Cette ressource est introuvable." }, 404);
}
export default {
  async fetch(request, env) {
    try { return await route(request, env); }
    catch (error) {
      if (error instanceof Refusal) return json({ error: error.message }, error.status, error.headers);
      console.error("Feedback storage unavailable:", error.name);
      return json({ error: "Le service est temporairement indisponible. Votre message n’est pas confirmé." }, 503);
    }
  },
};
