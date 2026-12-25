// QueryHub — API client (integration plumbing only; no UI here).
// Same-origin cookies carry the session; on 401 we try one silent
// refresh, then broadcast qh:signed-out so the app shows the login.
// CODE owns this file (it is not part of the design mock); main.jsx
// loads it before qh-login/qh-app so window.qhApi + API_BASE exist.

const API_BASE = '/api';

// Refresh is single-flight: the access JWT is short (~20 min) and the
// refresh token is single-use (rotated server-side), so if several calls
// 401 at once — the per-tab pollers and the post-login fan-out routinely
// do — each must NOT fire its own /auth/refresh. The losers would present
// the already-rotated (now stale) refresh cookie, get 401, and bounce the
// user to login mid-session. Instead all concurrent 401s await one shared
// refresh; the winner rotates the cookie and everyone retries with it.
let _refreshInFlight = null;

// A person the own UI refuses (the server answers 403 `ui_super_admin_only`)
// goes to the notice page. It says that QueryHub opens through the portal and
// sends them there. Every API call and every poller passes through qhFetch, so
// a person who skips the page meets this again on the next request.
const PORTAL_NOTICE_PATH = '/portal-redirect';
function qhGoToPortalNotice() { window.location.replace(PORTAL_NOTICE_PATH); }

async function qhFetch(path, opts = {}, _retried = false) {
  const res = await fetch(API_BASE + path, {
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json', ...(opts.headers || {}) },
    ...opts,
  });
  // A 401 from the login endpoints is an expected outcome (wrong password /
  // not enabled), NOT an expired session — don't try to refresh or bounce
  // the user to signed-out; let the caller show the error.
  if (res.status === 401 && !_retried
      && path !== '/auth/refresh' && path !== '/auth/local/login') {
    if (!_refreshInFlight) {
      _refreshInFlight = fetch(API_BASE + '/auth/refresh',
                               { method: 'POST', credentials: 'same-origin' })
        .finally(() => { _refreshInFlight = null; });
    }
    const r = await _refreshInFlight;
    if (r.ok) return qhFetch(path, opts, true);
    if (r.status === 403) {
      let refused = null;
      try { refused = await r.clone().json(); } catch (err) { /* non-JSON */ }
      if (refused && refused.error && refused.error.code === 'ui_super_admin_only') qhGoToPortalNotice();
    }
    window.dispatchEvent(new Event('qh:signed-out'));
    const e = new Error('Signed out.'); e.code = 'unauthenticated'; e.status = 401; throw e;
  }
  if (res.status === 204) return null;
  let body = null;
  try { body = await res.json(); } catch (err) { /* non-JSON */ }
  if (!res.ok) {
    const err = (body && body.error) || { code: 'server_error', message: 'Request failed (' + res.status + ')' };
    // Spread the envelope FIRST, then the named fields — the same rule PR #31
    // put on the result payload, now on the error path. This listed `message`
    // and `code` by hand, so every structured field the server sends beside
    // them was dropped in transit: `expiredOn` on `access_expired`, `reasons`
    // on `confirmation_required`, and `roleId` on the roles 409. Each one has
    // a reader that silently falls back, which is why none of them ever
    // surfaced as a bug — `qhConfirmReasons` re-splits the message text and
    // the lapsed-grant panel uses the server's sentence, so the loss looked
    // like the feature working.
    const e = new Error(err.message);
    Object.assign(e, err);
    e.code = err.code; e.status = res.status;
    // The whole parsed body too. A 409 on the workspace PUT carries the server
    // copy at the top level, outside the `error` envelope (qhWsConflictOf).
    e.body = body;
    if (res.status === 403 && err.code === 'ui_super_admin_only') qhGoToPortalNotice();
    // A change that a Jr DBA can ask for (qh-admin-changes.jsx). The page still
    // gets an error, because nothing changed: it says that a request waits.
    if (res.status === 403 && err.askable && window.qhAskChange) {
      const said = await window.qhAskChange({ method: opts.method || 'GET', path, body: opts.body ? JSON.parse(opts.body) : null });
      if (said) { e.message = said.message; e.code = said.code; e.asked = said.code === 'change_asked'; }
    }
    throw e;
  }
  return body;
}

// A revoke may carry an optional reason (2026-10-24). The JSON body goes out only
// for a non-empty reason, so a revoke with no reason stays the no-body call.
function qhRevokeBody(o) {
  const reason = o && typeof o.reason === 'string' ? o.reason.trim() : '';
  return reason ? { body: JSON.stringify({ reason: reason.slice(0, 500) }) } : {};
}
// A team id on the wire is an integer. The UI keeps ids as strings, so a
// string of digits goes out as a number. Null stays null ("no owner").
function qhTeamIdWire(id) {
  if (id == null || id === '') return null;
  return /^\d+$/.test(String(id)) ? Number(id) : id;
}

// The query string of an import upload: the file name, and the sheet (XLSX)
// or the delimiter (CSV) when the person picked one.
function qhImportQuery(file, o) {
  const q = ['filename=' + encodeURIComponent((file && file.name) || '')];
  if (o && o.sheet) q.push('sheet=' + encodeURIComponent(o.sheet));
  if (o && o.delimiter) q.push('delimiter=' + encodeURIComponent(o.delimiter));
  return q.join('&');
}

// The Slack SSO entry point — a full-page navigation (server builds the
// authorize URL with state + openid/email/profile scopes, sets the cookie
// on callback, then redirects back here).
function qhSignInWithSlack() {
  window.location.href = API_BASE + '/auth/slack/start';
}

// The sidebar and the query tab's connection picker read /connections once, at
// sign-in, so a connection enabled in Admin stayed out of them until a full
// reload. Every call that can change what /connections answers says so on
// success; qh-app.jsx listens and reads it again. A window event, because the
// admin panel and the app shell share nothing else to call through.
function qhConnectionsChanged(p) {
  return p.then(r => {
    try { window.dispatchEvent(new Event('qh:connections-changed')); } catch (e) {}
    return r;
  });
}

const qhApi = {
  me:          ()      => qhFetch('/me'),
  // Enabled login methods for the sign-in screen: [{id,label,kind}] where
  // kind is "oauth" (redirect button) or "password" (username/password form).
  providers:   ()      => qhFetch('/auth/providers'),
  // Vanilla-profile login: verify a built-in local account; on success the
  // server sets the session cookie and the caller reloads to boot /api/me.
  localLogin:  (username, password) =>
               qhFetch('/auth/local/login',
                       { method: 'POST', body: JSON.stringify({ username, password }) }),
  // Change one's own local password. On success the server revokes all
  // sessions (reauth), so the caller sends the user back to the login screen.
  localChangePassword: (currentPassword, newPassword) =>
               qhFetch('/auth/local/change-password',
                       { method: 'POST',
                         body: JSON.stringify({ currentPassword, newPassword }) }),
  // The curated What's-new feed. `lang` is optional ("en", "tr"). The server
  // falls back to English for a language that the file does not have.
  changelog:   (lang)  => qhFetch('/changelog' + (lang ? '?lang=' + encodeURIComponent(lang) : '')),
  // The URL of one What's-new screenshot. Same origin, so the session cookie goes with it.
  changelogMediaUrl: (name) => API_BASE + '/changelog/media/' + encodeURIComponent(name || ''),
  signout:     ()      => qhFetch('/auth/signout', { method: 'POST' }),
  // Open tabs and preferences on the server (2026-11-20). kind is 'workspace'
  // or 'prefs'. GET answers { enabled, data, version, updatedAt }. A PUT sends
  // the version it read. A 409 carries the server copy, a 404 means sync is off.
  // `opts.keepalive` lets the last PUT finish while the page closes (pagehide).
  // `qhMaskPasswordsIn` (qh-data.jsx) hides password literals before the PUT.
  workspaceGet:    (kind) => qhFetch('/me/workspace/' + encodeURIComponent(kind)),
  workspacePut:    (kind, data, baseVersion, opts) => qhFetch('/me/workspace/' + encodeURIComponent(kind),
                     { method: 'PUT', body: JSON.stringify({ data: qhMaskPasswordsIn(data), baseVersion: Number(baseVersion) || 0 }),
                       ...(opts && opts.keepalive ? { keepalive: true } : {}) }),
  workspaceDelete: (kind) => qhFetch('/me/workspace/' + encodeURIComponent(kind), { method: 'DELETE' }),
  connections: ()      => qhFetch('/connections'),
  schema:      (conn, dbn) => qhFetch('/connections/' + encodeURIComponent(conn) +
                                      '/databases/' + encodeURIComponent(dbn) + '/schema'),
  // {snapshotAt, sig} of one database's catalog, the same values /schema
  // gives. The page asks every five minutes and reloads /schema when `sig`
  // changed. It reads QueryHub's copy and never asks the target.
  // Partitions, sequences, triggers and types of one database, for the tree
  // (2026-12-10). {sequences, triggers, types, partitions, truncated, supported}.
  // It reads QueryHub's copy and never asks the target.
  objects:     (conn, dbn) => qhFetch('/connections/' + encodeURIComponent(conn) +
                                      '/databases/' + encodeURIComponent(dbn) + '/objects'),
  schemaStamp: (conn, dbn) => qhFetch('/connections/' + encodeURIComponent(conn) +
                                      '/databases/' + encodeURIComponent(dbn) + '/schema/stamp'),
  // Columns of ONE relation, read live from the target (every engine) — for
  // the `SELECT *` expansion when the catalog does not list it. 404 when
  // there is no such relation or the name names another database.
  // {table, columns:[{name,type}]}.
  tableColumns: (conn, dbn, table) => qhFetch('/connections/' + encodeURIComponent(conn) +
                                      '/databases/' + encodeURIComponent(dbn) +
                                      '/columns?table=' + encodeURIComponent(table)),
  // Server DB roles (super-only, enforced server-side). {roles:[{name,kind,login,sup,note}]}.
  roles:       (conn)  => qhFetch('/connections/' + encodeURIComponent(conn) + '/roles'),
  // Roles and grants page (2026-12-10, super-only, audited, role_viewer.py):
  // {engine, database, fetchedAt, principals, memberships, privileges, notes,
  // truncated, roles}. 501 on an engine without the view.
  rolesDetail: (conn, db) => qhFetch('/connections/' + encodeURIComponent(conn) + '/roles?detail=1'
                                     + (db ? '&database=' + encodeURIComponent(db) : '')),
  // The read replicas a super-admin can send one query to, with the health the
  // automatic routing sees (super-only, enforced server-side):
  // {replicas:[{id,name,healthy,lagSeconds,reason}]}. Submit with
  // {runOn:'replica', replicaId: id} (or runOn:'primary') on the body of
  // submit(); status() and each history() row answer with ranOn, from which
  // the UI builds the "ran on" sentence (the server sends none for a forced run).
  connectionReplicas: (conn) => qhFetch('/connections/' + encodeURIComponent(conn) + '/replicas'),
  // The CREATE script of one object, read live (2026-11-12, Devart B5):
  // {name, kind, ddl, built}. `built` is true when the server built it from
  // the catalog (a table). The server writes an audit row for each read.
  objectDdl: (conn, dbn, name) => qhFetch('/connections/' + encodeURIComponent(conn) +
                                      '/databases/' + encodeURIComponent(dbn) +
                                      '/ddl?name=' + encodeURIComponent(name)),
  // A standard report of one database, built from the catalog snapshot
  // (largest-tables, largest-indexes, schema-summary). It never reaches the target.
  catalogReport: (conn, dbn, name) => qhFetch('/connections/' + encodeURIComponent(conn) +
                                      '/databases/' + encodeURIComponent(dbn) +
                                      '/reports/' + encodeURIComponent(name)),
  saved:       ()      => qhFetch('/saved'),
  // `f` is an optional search: { q, since, until }. `since` and `until` are
  // 'YYYY-MM-DD' days on this browser's clock: `tz` sends the offset east of
  // UTC in minutes. The server includes the whole `until` day. Rows carry
  // durationMs (null until the run ends).
  history:     (n=50, f) => {
    const p = new URLSearchParams({ limit: String(n) });
    const q = f && f.q != null ? String(f.q).trim() : '';
    if (q) p.set('q', q);
    if (f && f.since) p.set('since', f.since);
    if (f && f.until) p.set('until', f.until);
    if (f && (f.since || f.until)) p.set('tz', String(-new Date().getTimezoneOffset()));
    return qhFetch('/history?' + p.toString());
  },
  // Reserve the id a new tab will submit under, so the number on screen is the
  // real request id from the first keystroke rather than appearing after submit.
  reserveDraft: ()      => qhFetch('/queries/draft', { method: 'POST' }),
  // Data import into the dba schema (2026-12-10, gap D1). The upload body is
  // the raw file, not multipart. The server answers with a preview.
  importUpload: (file, o) => qhFetch('/imports/upload?' + qhImportQuery(file, o),
                  { method: 'POST', body: file, headers: { 'Content-Type': 'application/octet-stream' } }),
  importPreview: (uploadId, delimiter) => qhFetch('/imports/uploads/' + encodeURIComponent(uploadId)
                  + '/preview?delimiter=' + encodeURIComponent(delimiter || 'comma')),
  importDrop:   (uploadId) => qhFetch('/imports/uploads/' + encodeURIComponent(uploadId), { method: 'DELETE' }),
  importSubmit: (body)  => qhFetch('/imports', { method: 'POST', body: JSON.stringify(body) }),
  importStatus: (id)    => qhFetch('/imports/' + encodeURIComponent(id)),
  submit:      (body)  => qhFetch('/queries', { method: 'POST', body: JSON.stringify(body) }),
  // Batch: submit several queries as one bundle (one Slack approval round).
  submitBatch: (body)  => qhFetch('/queries/batch', { method: 'POST', body: JSON.stringify(body) }),
  status:      (id)    => qhFetch('/queries/' + id),
  // One batch or fleet run: the state of each item, for the fleet run page.
  bundle:      (id)    => qhFetch('/bundles/' + encodeURIComponent(id)),
  // The combined table of a fleet run ("All results"): server, database, then
  // the union of the result columns. One page per call, like rows().
  bundleResults: (id, o) => qhFetch('/bundles/' + encodeURIComponent(id) + '/results?offset='
                 + ((o && o.offset) || 0) + '&limit=' + ((o && o.limit) || 500)),
  // The same table as one file (`shape` 'combined'), or a ZIP with one file per
  // database (`shape` 'zip'). `format`: csv, csv-bom, tsv, xlsx, json, md, sql.
  bundleResultsUrl: (id, shape, format) => API_BASE + '/bundles/' + encodeURIComponent(id) + '/results.'
                 + (shape === 'zip' ? 'zip' : (format === 'csv-bom' ? 'csv' : format))
                 + '?format=' + encodeURIComponent(format),
  // The v3 results grid is paged: it reads result.total + result.cols +
  // result.piiCols and pulls each page via result.slice(offset, count).
  // Server rows are already PII-masked, so the grid never re-masks. Until
  // server-side paging lands we slice the (capped) in-memory rows; the
  // `truncated` flag still signals when the server capped the set.
  // `statement` is 1-based and defaults server-side, so omitting it is the old
  // behaviour exactly. Named in the design brief because it is an ADDED
  // PARAMETER: dropping it still returns 200, and the switcher would page
  // statement 1 forever with nothing to show that it had.
  result:      (id, statement) => qhFetch('/queries/' + id + '/result'
                 + (statement ? '?statement=' + statement : '')).then(r => {
    if (!r || r.kind === 'affected') return r || { kind: 'affected', affected: 0, message: '' };
    const rows = r.rows || [];
    // THE PAYLOAD COMES FIRST, and every field named below is a DEFAULT applied
    // on top of it — never the whole list of what survives.
    //
    // This object used to be assembled key by key, and the comment here said so:
    // it named `colTypes` as the field that had already been lost that way once,
    // sent by the API and never received by the grid. The comment described the
    // trap; the code kept it. `statements[]` fell into the same hole the week it
    // was added — `statementCount` arrived because it was listed one line below,
    // and `statements` did not because it was not.
    //
    // A client that rebuilds a payload owns every field of that payload, which
    // is a promise no list can keep. Spreading keeps it by construction: the
    // next field the server adds reaches the caller with no change here.
    return {
      ...r,
      kind: 'table', cols: r.cols || [], piiCols: r.piiCols || [], rows,
      colTypes: r.colTypes || null,
      total: (r.total != null ? r.total : rows.length), truncated: !!r.truncated,
      // Which of the request's tables this is, and how many there are, so the
      // caller can offer a switcher without a second round trip.
      statement: r.statement || 1, statementCount: r.statementCount || 1,
      // Client-side helpers, last: they are the reason this function cannot
      // return the payload untouched, and they must not be shadowed by a
      // server field that happens to share a name.
      slice: (offset, count) => rows.slice(offset, offset + count),
      // Server-paged: fetch a window BEYOND the inline first page from /rows.
      fetchPage: (offset, count) => qhApi.rows(id, offset, count, statement).then(rr => rr.rows || []),
    };
  }),
  // Stop a running query. The server signals the target backend and escalates
  // a cancel to closing the connection when the cancel does not land.
  cancelRun:   (id)    => qhFetch('/queries/' + id + '/cancel', { method: 'POST' }),
  rows:        (id, o, l, statement) => qhFetch('/queries/' + id + '/rows?offset=' + o + '&limit=' + l
                 + (statement ? '&statement=' + statement : '')),
  // `statement` makes Export follow the statement switcher. The design side
  // already passes it (qh-app.jsx), and these two ignored it — so Export beside
  // "Result 2 of 3" was still downloading the whole archive. Exactly the hazard
  // the (c) brief named: an added parameter on an existing method fails by
  // returning 200 with the wrong thing. Omitted for a single-statement result,
  // which keeps the whole-artefact behaviour.
  resultCsvUrl:(id, statement) => API_BASE + '/queries/' + id + '/result.csv'
                 + (statement ? '?statement=' + statement : ''),
  resultXlsxUrl:(id, statement) => API_BASE + '/queries/' + id + '/result.xlsx'
                 + (statement ? '?statement=' + statement : ''),
  // The other shapes of a result: 'csv-bom' (CSV with a byte order mark, for Excel),
  // 'json', 'md' and 'sql'. `statement` works as it does for the two above.
  resultFormatUrl:(id, format, statement) => {
    const q = [];
    if (format === 'csv-bom') q.push('bom=1');
    if (statement) q.push('statement=' + statement);
    return API_BASE + '/queries/' + id + '/result.' + (format === 'csv-bom' ? 'csv' : format)
           + (q.length ? '?' + q.join('&') : '');
  },
  saveSnippet: (body)  => qhFetch('/saved', { method: 'POST', body: JSON.stringify(body) }),
  deleteSnippet:(id)   => qhFetch('/saved/' + id, { method: 'DELETE' }),
  // Editor snippets (2026-11-11, Devart D3 and D4): the caller's own and every
  // shared one. {snippets:[{id,key,description,body,engine,folder,shared,mine,
  // owner,updatedAt}], canDeleteShared}. Body of a write: {key, description,
  // body, engine, folder, shared}. Only the owner changes a snippet.
  editorSnippets:      ()         => qhFetch('/snippets'),
  createEditorSnippet: (body)     => qhFetch('/snippets', { method: 'POST', body: JSON.stringify(body) }),
  updateEditorSnippet: (id, body) => qhFetch('/snippets/' + encodeURIComponent(id), { method: 'PUT', body: JSON.stringify(body) }),
  deleteEditorSnippet: (id)       => qhFetch('/snippets/' + encodeURIComponent(id), { method: 'DELETE' }),
  // What this person could ask for: enabled connections they cannot reach, with
  // only the databases they do not hold (the control plane, the maintenance
  // databases and disabled targets are filtered server-side). Drives the picker
  // in the request modal — before it, the form asked people to type the name of
  // a server their own connection list never shows them.
  requestable:()       => qhFetch('/requestable'),
  // `connectionId` on the body is the picked row and the server treats it as
  // authoritative. Nothing to add here for it: the body is posted through
  // unfiltered, so a new field reaches the server the moment a caller sends it.
  requestEndpoint:(b)  => qhFetch('/endpoint-requests', { method: 'POST', body: JSON.stringify(b) }),
  // Ask a DBA to let some queries skip review for a while (design 2026-09-22 §3).
  // Body {connectionId, databaseId, tier, days, reason}; a refusal names its field.
  requestAutoApprove:(b) => qhFetch('/auto-approve-requests', { method: 'POST', body: JSON.stringify(b) }),
  // {windowOptions:[{minutes,label,days?}], requests:[...]} -- the window
  // choices and the caller's own asks, so the modal can mark a database that
  // already has one waiting (design 2026-09-23).
  autoApproveRequests:() => qhFetch('/auto-approve-requests'),
  // Withdraw the caller's own pending ask (2026-10-24). 200 {id, status:'withdrawn'},
  // 404 not_found, 409 already_decided.
  autoApproveRequestWithdraw:(id) => qhFetch('/auto-approve-requests/' + encodeURIComponent(id) + '/withdraw', { method: 'POST' }),
  feedback:    (b)     => qhFetch('/feedback', { method: 'POST', body: JSON.stringify(b) }),
  // Developer notifications (approval decisions, scheduled runs, endpoint
  // grants, kill switch). Read state mirrors server-side.
  notifications:     ()  => qhFetch('/notifications'),
  notificationsRead: (b) => qhFetch('/notifications/read', { method: 'POST', body: JSON.stringify(b) }),
  // Read-only plan preview (EXPLAIN, no execution). Returns
  // {plan:{planningMs,rows,scan,nodes}, hints:[{level,text}]}.
  // A plan for a tab that has a default schema goes to /explain/with-schema.
  // The plain route ignores the schema. An older server answers 404 there, and
  // the error reaches the caller: a plan for the wrong schema is never shown.
  explain:     (b)    => qhFetch(b && b.defaultSchema ? '/explain/with-schema' : '/explain',
    { method: 'POST', body: JSON.stringify(b) }),
  // Authoritative tier verdict — the server runs the same query_safety
  // analysis, grant resolution and auto-approve lookup the submit path
  // uses. Returns {tier, statements, blocked, blockers, warnings,
  // grantedTier, tierExceedsGrant, willAutoApprove, requiresJustification}.
  classify:    (b)    => qhFetch('/classify', { method: 'POST', body: JSON.stringify(b) }),
  // Server-synced named workspaces (dest='server' only) + real scheduled queries.
  sessions:        ()   => qhFetch('/sessions'),
  // A workspace with a tab default schema goes to /sessions/with-schema, the
  // only route that stores it. The plain route drops it without a word.
  saveSessionSrv:  (b)  => qhFetch(b && (b.tabs || []).some(t => t && t.defaultSchema) ? '/sessions/with-schema' : '/sessions',
    { method: 'PUT', body: JSON.stringify(b) }),
  deleteSessionSrv:(id) => qhFetch('/sessions/' + encodeURIComponent(id), { method: 'DELETE' }),
  scheduled:       ()   => qhFetch('/scheduled'),
  cancelScheduledSrv:(id)=> qhFetch('/scheduled/' + encodeURIComponent(id), { method: 'DELETE' }),

  // ---- emergency mode of a Jr DBA (migration 240) ----
  emergency:       ()     => qhFetch('/emergency'),
  emergencyOpen:   (reason) => qhFetch('/emergency', { method: 'POST', body: JSON.stringify({ reason }) }),
  emergencyExtend: (reason) => qhFetch('/emergency/extend', { method: 'POST', body: JSON.stringify({ reason }) }),
  emergencyClose:  ()     => qhFetch('/emergency/close', { method: 'POST' }),
  adminEmergency:  ()     => qhFetch('/admin/emergency'),
  adminEmergencyClose:(id) => qhFetch('/admin/emergency/' + encodeURIComponent(id) + '/close', { method: 'POST' }),

  // ---- admin panel ----
  adminQueue:      ()     => qhFetch('/admin/queue'),
  adminDecision:   (id, b)=> qhFetch('/admin/queue/' + id + '/decision', { method: 'POST', body: JSON.stringify(b) }),
  adminBatchApprove:(ids) => qhFetch('/admin/queue/batch-approve', { method: 'POST', body: JSON.stringify({ ids }) }),
  // One decision for every open item of one batch, all or nothing. A fleet
  // run takes only this route: a single-item decision on it gets 409
  // fleet_single_item, and batch-approve skips its items.
  adminBundleDecision:(bundleId, b) => qhFetch('/admin/queue/bundles/' + encodeURIComponent(bundleId) + '/decision',
    { method: 'POST', body: JSON.stringify(b) }),
  adminKillGet:    ()     => qhFetch('/admin/kill'),
  adminKillSet:    (b)    => qhFetch('/admin/kill', { method: 'POST', body: JSON.stringify(b) }),
  // The pauses, newest first: a bare list of {startedAt, by, message, endedAt,
  // endedBy, cancelledCount}. endedAt is null while the switch is on, and
  // cancelledCount is null when nobody counted (PLA-1592 U4c).
  adminKillHistory:()     => qhFetch('/admin/kill/history'),
  adminGrants:     ()     => qhFetch('/admin/grants'),
  adminAddGrant:   (b)    => qhFetch('/admin/grants', { method: 'POST', body: JSON.stringify(b) }),
  // The second argument {reason} is optional. The body goes out only for a non-empty reason.
  adminDelGrant:   (id, o) => qhFetch('/admin/grants/' + encodeURIComponent(id), { method: 'DELETE', ...qhRevokeBody(o) }),
  adminAutoGrants: ()     => qhFetch('/admin/auto-grants'),
  adminAddAutoGrant:(b)   => qhFetch('/admin/auto-grants', { method: 'POST', body: JSON.stringify(b) }),
  // One subject -- a person or a team -- on many targets, all or nothing: a 409
  // writes nothing and carries `refused` (design 2026-09-23).
  adminAddAutoGrantsBulk:(b) => qhFetch('/admin/auto-grants/bulk', { method: 'POST', body: JSON.stringify(b) }),
  adminDelAutoGrant:(id)  => qhFetch('/admin/auto-grants/' + encodeURIComponent(id), { method: 'DELETE' }),
  // 2026-10-23: move a grant's end in place, and pause or resume a rule.
  // `expiresAt` is always sent, null for no end: the server refuses a body
  // without it. An ended grant or rule answers 409 (`grant_ended`,
  // `rule_ended`). A grant on every server has no PATCH.
  adminExtendGrant:(id, b) => qhFetch('/admin/grants/' + encodeURIComponent(id), { method: 'PATCH', body: JSON.stringify({ expiresAt: (b && b.expiresAt) || null, reason: (b && b.reason) || null }) }),
  adminSetAutoGrant:(id, enabled) => qhFetch('/admin/auto-grants/' + encodeURIComponent(id), { method: 'PATCH', body: JSON.stringify({ enabled: !!enabled }) }),
  // One person's resolved reach, and "give them what that person has".
  adminEffectiveAccess:(id) => qhFetch('/admin/people/' + encodeURIComponent(id) + '/effective-access'),
  // The team half of Effective access (design 2026-09-22 §1).
  adminTeamEffectiveAccess:(id) => qhFetch('/admin/teams/' + encodeURIComponent(id) + '/effective-access'),
  // Auto-approve window requests, admin side (§3). The decision writes the
  // waiver with its window starting at the decision.
  adminAutoRequests: ()   => qhFetch('/admin/auto-approve-requests'),
  // What the bot handed to a DBA to run by hand, and closing one out.
  adminManualRuns: ()     => qhFetch('/admin/manual-runs'),
  adminCloseManualRun:(id, b) => qhFetch('/admin/manual-runs/' + encodeURIComponent(id) + '/close', { method: 'POST', body: JSON.stringify(b) }),
  adminDecideAutoRequest:(id, b) => qhFetch('/admin/auto-approve-requests/' + encodeURIComponent(id) + '/decision', { method: 'POST', body: JSON.stringify(b) }),
  // Who is this principal id, before anything is written. Granting access is
  // what creates a person, so this is how the subject combo can show a name for
  // an id QueryHub has never seen — and catch a typo while it is still a typo.
  adminResolvePerson:(principal) => qhFetch('/admin/people/resolve?principal=' + encodeURIComponent(principal)),
  // Add a person with teams and a copy of another person's access. `dryRun: true` previews (2026-11-13).
  adminAddPerson: (body) => qhFetch('/admin/people', { method: 'POST', body: JSON.stringify(body) }),
  // Find people by Slack id, email or name, in QueryHub and the Slack directory (2026-11-13).
  adminPeopleDirectory:(q)     => qhFetch('/admin/people/directory?q=' + encodeURIComponent(q)),
  adminCopyAccess:(id, body) => qhFetch('/admin/people/' + encodeURIComponent(id) + '/copy-access',
                 { method: 'POST', body: JSON.stringify(body) }),
  // One person's row limit (2026-12-07). Super-admin only. Both answer
  // { rowLimitOverride, rowLimitDefault, rowLimitMax }.
  adminSetRowLimit:(id, b) => qhFetch('/admin/people/' + encodeURIComponent(id) + '/row-limit',
                 { method: 'PUT', body: JSON.stringify({ maxRows: b.maxRows, expiresAt: b.expiresAt || null, reason: b.reason || null }) }),
  adminClearRowLimit:(id) => qhFetch('/admin/people/' + encodeURIComponent(id) + '/row-limit', { method: 'DELETE' }),
  adminScopes:     ()     => qhFetch('/admin/scopes'),
  adminSaveScope:  (b)    => qhFetch('/admin/scopes', { method: 'POST', body: JSON.stringify(b) }),
  adminDelScope:   (id)   => qhFetch('/admin/scopes/' + encodeURIComponent(id), { method: 'DELETE' }),
  // Roles — who may approve, grant or import, and over what. Reading needs any
  // admin; both writes need a super-admin, so the view hides its controls
  // rather than offering a button that 403s.
  //
  // The body goes through WHOLE and is never rebuilt field by field here. Twice
  // now a client that re-listed the keys it knew about silently dropped the
  // ones it did not (colTypes, then statements[] — PR #31), and a role's body
  // is exactly the shape that invites it: seven optional fields where a missing
  // `maxTier` is not an error, just a ceiling that quietly stops applying.
  adminRoles:      ()     => qhFetch('/admin/roles'),
  // Masking exemptions. The GET is live; the four writers below are the P3
  // roadmap item and will 404 until the routes exist — which is why the screen
  // that calls them is super-admin only and read-only in practice today.
  adminMaskExemptions:()  => qhFetch('/admin/mask-exemptions'),
  adminAddMaskExemption:(b) => qhFetch('/admin/mask-exemptions', { method: 'POST', body: JSON.stringify(b) }),
  adminSetMaskExemption:(id, enabled) => qhFetch('/admin/mask-exemptions/' + encodeURIComponent(id), { method: 'PATCH', body: JSON.stringify({ enabled: !!enabled }) }),
  // Edit one in place: { strength, survivesJoin, audience, reason }, any subset.
  // Same endpoint as the switch above and deliberately a separate method — the
  // server REFUSES anything that would move what the row reaches
  // (`400 reach_immutable`) rather than ignoring it, so these are two different
  // questions and only one of them is "turn this off".
  adminUpdateMaskExemption:(id, patch) => qhFetch('/admin/mask-exemptions/' + encodeURIComponent(id), { method: 'PATCH', body: JSON.stringify(patch || {}) }),
  adminDelMaskExemption:(id) => qhFetch('/admin/mask-exemptions/' + encodeURIComponent(id), { method: 'DELETE' }),
  adminMaskCatalog:(connectionId, databaseId) => qhFetch('/admin/mask-exemptions/catalog?connection=' + encodeURIComponent(connectionId) + (databaseId ? '&database=' + encodeURIComponent(databaseId) : '')),
  adminMaskPreview:(b) => qhFetch('/admin/mask-exemptions/preview', { method: 'POST', body: JSON.stringify(b) }),
  adminAddRole:    (b)    => qhFetch('/admin/roles', { method: 'POST', body: JSON.stringify(b) }),
  adminDelRole:    (id)   => qhFetch('/admin/roles/' + encodeURIComponent(id), { method: 'DELETE' }),
  // A role edit is a revoke and its replacement, in one server transaction (§6).
  adminUpdateRole: (id, b) => qhFetch('/admin/roles/' + encodeURIComponent(id), { method: 'PATCH', body: JSON.stringify(b) }),
  adminConnections:()     => qhFetch('/admin/connections'),
  // Target-server registry CRUD (super-admin). Passwords travel in the
  // credentials block on create/update and are never returned: a response
  // carries {username, configured, placeholder} per tier and nothing else.
  // The tag vocabulary, derived from the fleet — keys, their counts, and the
  // values already in use. The connection form calls this for suggestions and
  // to warn when a new key is about to become a fleet-wide filter dimension.
  //
  // It was missing when the 2026-08-15 design round landed: the ported form
  // already called it and swallowed the failure in a `.catch`, so the feature
  // degraded to an empty picker instead of an error. `qh-api.jsx` is
  // code-owned, so a design round can add a call site here and nothing tells
  // us — worth checking the client whenever a ported file gains a `qhApi.`
  // method name we do not recognise.
  adminTagKeys:()         => qhFetch('/admin/tag-keys'),
  adminCreateConnection:(b)     => qhConnectionsChanged(qhFetch('/admin/connections', { method: 'POST', body: JSON.stringify(b) })),
  adminUpdateConnection:(conn, b)=> qhConnectionsChanged(qhFetch('/admin/connections/' + encodeURIComponent(conn), { method: 'PATCH', body: JSON.stringify(b) })),
  // Answers {deleted, disabled, reason} — a connection with history or live
  // grants is disabled instead of removed, and that counts as success.
  adminDeleteConnection:(conn)  => qhConnectionsChanged(qhFetch('/admin/connections/' + encodeURIComponent(conn), { method: 'DELETE' })),
  // Owner teams (CODE 2026-10-05 (g)). The owning team's lead approves the
  // requests sent to the connection, so a change here also changes who approves.
  adminConnectionOwners:(conn)  => qhFetch('/admin/connections/' + encodeURIComponent(conn) + '/owners'),
  // Grants on every server, and the super-admin-only switch (CODE 2026-10-06 (c)).
  adminFleetGrants:()           => qhFetch('/admin/grants/fleet'),
  adminAddFleetGrant:(b)        => qhFetch('/admin/grants/fleet', { method: 'POST', body: JSON.stringify(b) }),
  adminRevokeFleetGrant:(id, o) => qhFetch('/admin/grants/fleet/' + encodeURIComponent(id), { method: 'DELETE', ...qhRevokeBody(o) }),
  adminSetSuperAdminOnly:(conn, on) => qhFetch('/admin/connections/' + encodeURIComponent(conn) + '/super-admin-only', { method: 'PUT', body: JSON.stringify({ on: !!on }) }),
  // AI assistant and MCP clients per connection (2026-11-20). Super-admin only,
  // like the switch above. Body: { allowed: bool }.
  adminSetAiAllowed:(conn, allowed) => qhFetch('/admin/connections/' + encodeURIComponent(conn) + '/ai-allowed', { method: 'PUT', body: JSON.stringify({ allowed: !!allowed }) }),
  adminSetMcpAllowed:(conn, allowed) => qhFetch('/admin/connections/' + encodeURIComponent(conn) + '/mcp-allowed', { method: 'PUT', body: JSON.stringify({ allowed: !!allowed }) }),
  adminAddConnectionOwner:(conn, teamId) => qhFetch('/admin/connections/' + encodeURIComponent(conn) + '/owners', { method: 'POST', body: JSON.stringify({ teamId }) }),
  adminRemoveConnectionOwner:(conn, teamId) => qhFetch('/admin/connections/' + encodeURIComponent(conn) + '/owners/' + encodeURIComponent(teamId), { method: 'DELETE' }),
  // One owner team per connection, and database overrides (2026-12-04). The
  // owner team owns every database on the connection. A database set to
  // another team is an override. `teamId` null removes the connection owner.
  adminSetConnectionOwner:(conn, teamId) => qhFetch('/admin/connections/' + encodeURIComponent(conn) + '/owner', { method: 'PUT', body: JSON.stringify({ teamId: qhTeamIdWire(teamId) }) }),
  adminSetDatabaseOwner:(conn, db, teamId) => qhFetch('/admin/connections/' + encodeURIComponent(conn) + '/databases/' + encodeURIComponent(db) + '/owner', { method: 'PUT', body: JSON.stringify({ teamId: qhTeamIdWire(teamId) }) }),
  adminRemoveDatabaseOwner:(conn, db) => qhFetch('/admin/connections/' + encodeURIComponent(conn) + '/databases/' + encodeURIComponent(db) + '/owner', { method: 'DELETE' }),
  // Several connections, all or nothing (design 2026-09-23). A dry run writes
  // nothing, so only a real one announces a change to the connection list.
  adminBulkConnections:(b) => {
    const p = qhFetch('/admin/connections/bulk', { method: 'POST', body: JSON.stringify(b) });
    return (b && b.dryRun) ? p : qhConnectionsChanged(p);
  },
  // Reachability probes. Both answer {ok, latencyMs, serverVersion, error}
  // with ok:false for a refused connection — an unreachable target is an
  // answer, not a failed request, so neither rejects.
  adminTestNewConnection:(b)    => qhFetch('/admin/connections/test', { method: 'POST', body: JSON.stringify(b) }),
  adminTestConnection:(conn)    => qhFetch('/admin/connections/' + encodeURIComponent(conn) + '/test', { method: 'POST' }),
  // `database` narrows the refresh to one instead of re-reading every database
  // on the connection. Also an added parameter, same hazard as `statement`.
  // A refresh can add or drop databases, which the picker lists.
  adminSchemaRefresh:(conn, database) => qhConnectionsChanged(qhFetch('/admin/connections/' + encodeURIComponent(conn)
                 + '/schema-refresh' + (database ? '?database=' + encodeURIComponent(database) : ''),
                 { method: 'POST' })),
  adminEndpointReqs:()    => qhFetch('/admin/endpoint-requests'),
  adminMatchEndpoint:(id, targetId) => qhFetch('/admin/endpoint-requests/' + encodeURIComponent(String(id).replace(/^er_/, '')) + '/match', { method: 'POST', body: JSON.stringify(typeof targetId === 'string' && !/^\d+$/.test(targetId) ? { connection: targetId } : { targetId: targetId == null ? null : Number(targetId) }) }),
  adminAskEndpoint:(id, message) => qhFetch('/admin/endpoint-requests/' + encodeURIComponent(String(id).replace(/^er_/, '')) + '/ask', { method: 'POST', body: JSON.stringify({ message: message || null }) }),
  // `end` (approve only) is { expiresAt } or { noEnd: true }. Without it the
  // server ends the grant in `access_grant_default_days` days. Only these two
  // keys go out, so a stray field cannot reach the body.
  adminDecideEndpoint:(id, approve, note, end, targetId) => qhFetch('/admin/endpoint-requests/' + encodeURIComponent(String(id).replace(/^er_/, '')) + '/decision', { method: 'POST', body: JSON.stringify({ approve: !!approve, note: note || null, ...(end && end.noEnd ? { noEnd: true } : {}), ...(end && end.expiresAt ? { expiresAt: end.expiresAt } : {}), ...(approve && targetId != null ? { targetId: Number(targetId) } : {}) }) }),
  // Teams + people directory (super-admin).
  adminPeople:     ()     => qhFetch('/admin/people'),
  // Addresses that two or more people share. QueryHub refuses a sign-in with one.
  // Super-admin only: any other admin gets a 403.
  adminDuplicateAddresses: () => qhFetch('/admin/people/duplicate-addresses'),
  adminTeams:      ()     => qhFetch('/admin/teams'),
  adminSaveTeam:   (t)    => t.id
    ? qhFetch('/admin/teams/' + encodeURIComponent(t.id), { method: 'PUT', body: JSON.stringify(t) })
    : qhFetch('/admin/teams', { method: 'POST', body: JSON.stringify(t) }),
  adminDelTeam:    (id)   => qhFetch('/admin/teams/' + encodeURIComponent(id), { method: 'DELETE' }),
  // Company-SSO groups of one team (2026-11-20). Both answer
  // { enabled, groups: [{ provider, group, createdAt, createdBy }] }. The PUT
  // replaces the whole list. `enabled` is bot_config idp_group_sync_enabled.
  adminTeamIdpGroups:(teamId) => qhFetch('/admin/teams/' + encodeURIComponent(teamId) + '/idp-groups'),
  adminSetTeamIdpGroups:(teamId, groups) => qhFetch('/admin/teams/' + encodeURIComponent(teamId) + '/idp-groups', { method: 'PUT', body: JSON.stringify({ groups: (groups || []).map(g => ({ provider: g.provider, group: g.group })) }) }),
  adminSetPersonTeams:(slackId, teamIds) => qhFetch('/admin/people/' + encodeURIComponent(slackId) + '/teams', { method: 'PUT', body: JSON.stringify({ teams: teamIds }) }),
  adminAudit:      (qs)   => qhFetch('/admin/audit' + (qs || '')),
  // The rebuilt Audit trail (design 2026-09-09 (b)) reads ONE search endpoint
  // that also carries the facet counts and the derived category/effect. The
  // route is not built yet — the category cut and the actor field both move in
  // round (c), and building it against the (b) shape would be building the
  // wrong derivation twice. The method exists so a missing name cannot throw
  // synchronously inside the view's effect: a 404 lands in its own .catch and
  // the screen says "Could not load the trail" instead of unmounting the panel.
  adminAuditSearch:(body) => qhFetch('/admin/audit/search', { method: 'POST', body: JSON.stringify(body || {}) }),
  // The audit insight (2026-10-24): which one rule produced most of the auto-approved
  // queries in the window. `insights` is empty when there is nothing to say.
  adminAuditInsight: () => qhFetch('/admin/audit/insight'),
  // `window` is '7d' or '30d' (PLA-1592 U8). Without it, every request counts.
  adminMetrics:    (window) => qhFetch('/admin/metrics' + (window ? '?window=' + encodeURIComponent(window) : '')),
  // Sessions and locks on one connection (2026-11-20). Super-admin only and read
  // only. The server answers 400 for an engine that has no session view.
  adminSessions:   (conn, db) => qhFetch('/admin/connections/' + encodeURIComponent(conn) + '/sessions' + (db ? '?database=' + encodeURIComponent(db) : '')),
  // Top queries from pg_stat_statements (2026-12-10). Super-admin only, read
  // only, PostgreSQL only: another engine gets 501. `order` is total, mean,
  // calls, rows or read. The server caps `limit` at 200.
  adminTopQueries: (conn, db, order, limit) => {
    const q = [];
    if (db) q.push('database=' + encodeURIComponent(db));
    if (order) q.push('order=' + encodeURIComponent(order));
    if (limit) q.push('limit=' + encodeURIComponent(limit));
    return qhFetch('/admin/connections/' + encodeURIComponent(conn) + '/top-queries' + (q.length ? '?' + q.join('&') : ''));
  },
  // People sync (2026-12-01): the daily job's state, its switch, a dry run and
  // the held removal list. Super-admin only.
  adminPeopleSync:          ()               => qhFetch('/admin/people-sync'),
  adminPeopleSyncSetEnabled:(enabled)        => qhFetch('/admin/people-sync/enabled', { method: 'PUT', body: JSON.stringify({ enabled: !!enabled }) }),
  adminPeopleSyncDryRun:    ()               => qhFetch('/admin/people-sync/dry-run', { method: 'POST' }),
  adminPeopleSyncDecide:    (holdId, approve) => qhFetch('/admin/people-sync/holds/' + encodeURIComponent(holdId) + '/decision', { method: 'POST', body: JSON.stringify({ approve: !!approve }) }),
  adminFeedback:   ()     => qhFetch('/admin/feedback'),
  // Change requests of a Jr DBA (2026-12-25). `method`, `path` and `body` are
  // the call that the server refused.
  adminChangeRequests:   ()  => qhFetch('/admin/change-requests'),
  adminAskChange:        (b) => qhFetch('/admin/change-requests', { method: 'POST', body: JSON.stringify(b) }),
  adminDecideChange:     (id, approve, note) => qhFetch('/admin/change-requests/' + encodeURIComponent(id) + '/decision', { method: 'POST', body: JSON.stringify({ approve: !!approve, note: note || null }) }),
  adminWithdrawChange:   (id) => qhFetch('/admin/change-requests/' + encodeURIComponent(id) + '/withdraw', { method: 'POST' }),
  adminConfig:     ()      => qhFetch('/admin/config'),
  adminConfigSave: (changes) => qhFetch('/admin/config', { method: 'PUT', body: JSON.stringify({ changes }) }),
  // The AI assistant (M13). `aiStatus` says `enabled: false` when it is off.
  // The admin calls need a super-admin. A key goes in through `apiKey` and the
  // server never sends it back.
  aiStatus:              ()         => qhFetch('/ai/status'),
  aiComplete:            (body)     => qhFetch('/ai/complete', { method: 'POST', body: JSON.stringify(body) }),
  adminAi:               ()         => qhFetch('/admin/ai'),
  adminAiSave:           (settings) => qhFetch('/admin/ai', { method: 'PUT', body: JSON.stringify({ settings }) }),
  adminAiProviderAdd:    (body)     => qhFetch('/admin/ai/providers', { method: 'POST', body: JSON.stringify(body) }),
  adminAiProviderSave:   (id, body) => qhFetch('/admin/ai/providers/' + encodeURIComponent(id), { method: 'PUT', body: JSON.stringify(body) }),
  adminAiProviderDelete: (id)       => qhFetch('/admin/ai/providers/' + encodeURIComponent(id), { method: 'DELETE' }),
  adminAiAudienceAdd:    (body)     => qhFetch('/admin/ai/audience', { method: 'POST', body: JSON.stringify(body) }),
  adminAiAudienceRemove: (id)       => qhFetch('/admin/ai/audience/' + encodeURIComponent(id), { method: 'DELETE' }),
  adminAiTest:           (providerId, model) => qhFetch('/admin/ai/test', { method: 'POST', body: JSON.stringify({ providerId, ...(model ? { model } : null) }) }),
};

// "2 min ago" style labels for history rows (server sends ISO timestamps).
function qhTimeAgo(iso) {
  if (!iso) return '';
  const s = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
  if (s < 60) return 'just now';
  if (s < 3600) return Math.floor(s / 60) + ' min ago';
  if (s < 86400) return Math.floor(s / 3600) + ' h ago';
  if (s < 172800) return 'Yesterday';
  return Math.floor(s / 86400) + ' d ago';
}

// Schedule choice → ISO run-at (UTC), the `schedule.runAt` of POST /queries.
// A preset name, or the custom field's local "YYYY-MM-DD HH:MM" (the
// datetime-local value; a 'T' between date and time is accepted too). The
// custom time is the person's own time zone. Before 2026-11-18 only the presets
// were known, so "Custom date & time" always failed. null for a value that is
// not a real time or is not in the future. `now` is for tests.
function qhScheduleToISO(when, now) {
  const d = now == null ? new Date() : new Date(now);
  // One real hour (3,600,000 ms), not one wall-clock hour: on a daylight-saving
  // change the wall clock repeats or skips an hour.
  if (when === 'In 1 hour') return new Date(d.getTime() + 3600 * 1000).toISOString();
  if (when === 'Tonight 02:00') { d.setDate(d.getDate() + 1); d.setHours(2, 0, 0, 0); return d.toISOString(); }
  if (when === 'Tomorrow 09:00') { d.setDate(d.getDate() + 1); d.setHours(9, 0, 0, 0); return d.toISOString(); }
  const m = /^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})$/.exec(String(when == null ? '' : when).trim());
  if (!m) return null;
  const [y, mo, da, h, mi] = m.slice(1).map(Number);
  const t = new Date(y, mo - 1, da, h, mi, 0, 0);
  // new Date() rolls an impossible value over (Feb 30 → Mar 2). Refuse it.
  if (t.getFullYear() !== y || t.getMonth() !== mo - 1 || t.getDate() !== da
      || t.getHours() !== h || t.getMinutes() !== mi) return null;
  if (t.getTime() <= d.getTime()) return null;
  return t.toISOString();
}

Object.assign(window, { qhApi, qhRevokeBody, qhTeamIdWire,qhSignInWithSlack, qhTimeAgo, qhScheduleToISO, API_BASE });
