// QueryHub — DESIGN MOCK of the API client. NOT part of the product.
//
// ── FOR THE BACKEND / CODE SIDE ──────────────────────────────────────────────
// The shipped app talks to the real server through `qh-api.jsx` (CODE-owned:
// same-origin cookie session, single-flight /auth/refresh, API_BASE = '/api').
// This file is its stand-in for the DESIGN prototype, which runs with no
// backend at all: it implements the SAME `window.qhApi` surface, method for
// method, against in-memory mock data. Every UI file in this project is a
// verbatim copy of the repo's, so a design change here ports back as a plain
// file copy — the mock boundary is this file and nothing else.
//   * It travels to the repo WHOLE, with its hash, as a PROTOTYPE-ONLY file
//     (SYNC.md §2, from 2026-09-24 (f)): the raw prototype and the public
//     README images run over it, so a stale copy breaks them. The Vite build
//     never loads it, and nothing is implemented against it — `qh-api.jsx` +
//     the real endpoints stay the contract.
//   * Invented data only: personas that match nobody, `U0EXAMPLE###` ids,
//     `example.com` / `example.internal` — the commit gate refuses the rest.
//   * When an endpoint's SHAPE changes on the server, change it here too and
//     the prototype keeps telling the truth about what the UI receives.
// Anything faked (latency, approval timing, connection probes, CSV export) is
// marked MOCK below.
// ────────────────────────────────────────────────────────────────────────────

const API_BASE = '/api';
window.QH_MOCK = true;            // read by qh-app to skip the result WebSocket

// MOCK: one Athena target (an S3 archive, read-only), so the engine's logo,
// its quoting and its read-only credential form are on screen somewhere.
if (window.QH_CONNECTIONS && !window.QH_CONNECTIONS.some(c => c.id === 'archive-athena')) {
  window.QH_CONNECTIONS.push({ id: 'archive-athena', name: 'archive-athena', engine: 'Amazon Athena (engine v3)', env: 'production',
    tags: { provider: 'aws', service: 'Athena', account: '4417-0219-0871' },
    databases: [{ id: 'events_archive', name: 'events_archive', tier: 'RO', tables: ['trades_2024', 'logins_2024', 'ledger_snapshots'] }] });
}

// Build stamp: in production `qh-version.js` injects window.QH_BUILD from git
// HEAD (see the FastAPI `/` route). Here we set a plausible one so the profile
// menu / What's-new header / commit links render.
window.QH_BUILD = { version: 'v0.1.0', date: '2026-07-28 19:40', sha: 'bd9dc57', branch: 'main', repo: 'ahmetrende/queryhub' };

const MOCK_LATENCY = 140;         // MOCK: pretend the network exists
const mockDelay = (v, ms) => new Promise(res => setTimeout(() => res(typeof v === 'function' ? v() : v), ms == null ? MOCK_LATENCY : ms));
// `extra` carries the structured fields an error can hold beside its sentence —
// e.g. `expiredOn` on `access_expired`. The real envelope forwards a `detail`
// dict the same way, and the point is that a client reads a FIELD instead of
// parsing the message: matching on wording is how a duplicate once got mistaken
// for the confirm prompt and re-sent with confirmed:true.
const mockFail = (message, status, code, extra) => { const e = new Error(message); e.status = status || 400; e.code = code || 'bad_request'; if (extra) Object.assign(e, extra); return Promise.reject(e); };
const MOCK_KILL_APPROVE_SAY = 'Kill switch is on. Resume queries first.';

// Roles and grants of one database (2026-12-10). Invented names only. The
// sets cover each branch the page draws: a superuser or owner, a role with no
// login, an admin option, a DENY, a grant option and a column grant.
function mockRolesDetail(engine, database) {
  const at = new Date().toISOString();
  const pg = engine === 'postgres';
  const p = (name, kind, login, sup, note, type, attributes) => ({ name, kind, login, sup, note, type, attributes });
  const principals = pg ? [
    p('app_rw', 'user', true, false, 'login', 'login role', ['login', 'connection limit 50']),
    p('app_ro', 'user', true, false, 'login', 'login role', ['login']),
    p('dba_admin', 'user', true, true, 'superuser', 'login role', ['superuser', 'login', 'create role', 'create database']),
    p('readers', 'role', false, false, 'group', 'group role', []),
    p('writers', 'role', false, false, 'group', 'group role', ['no inherit']),
    p('repl_user', 'user', true, false, 'replication', 'login role', ['login', 'replication']),
  ] : [
    p('app_user', 'user', true, false, 'sql user', 'sql user', ['default schema dbo']),
    p('db_datareader', 'role', false, false, 'role', 'database role', ['fixed role']),
    p('db_owner', 'role', false, false, 'role', 'database role', ['fixed role']),
    p('dbo', 'user', true, true, 'owner', 'sql user', ['default schema dbo']),
    p('ops_user', 'user', true, true, 'owner', 'windows user', ['default schema dbo', 'db_owner member']),
    p('reporting', 'role', false, false, 'role', 'database role', []),
  ];
  const memberships = pg ? [
    { role: 'readers', member: 'app_ro', grantor: 'dba_admin', admin: false },
    { role: 'readers', member: 'app_rw', grantor: 'dba_admin', admin: false },
    { role: 'writers', member: 'app_rw', grantor: 'dba_admin', admin: true },
  ] : [
    { role: 'db_datareader', member: 'reporting', grantor: null, admin: false },
    { role: 'db_owner', member: 'ops_user', grantor: null, admin: false },
    { role: 'reporting', member: 'app_user', grantor: null, admin: false },
  ];
  const v = (grantee, objectType, schema, object, column, privilege, state, grantable, grantor) =>
    ({ grantee, objectType, schema, object, column, privilege, state, grantable, grantor });
  const privileges = pg ? [
    v('PUBLIC', 'schema', 'sales', null, null, 'USAGE', 'GRANT', false, 'dba_admin'),
    v('readers', 'table', 'sales', 'orders', null, 'SELECT', 'GRANT', false, 'dba_admin'),
    v('readers', 'view', 'sales', 'order_totals', null, 'SELECT', 'GRANT', false, 'dba_admin'),
    v('writers', 'table', 'sales', 'orders', null, 'INSERT', 'GRANT', true, 'dba_admin'),
    v('writers', 'table', 'sales', 'orders', null, 'UPDATE', 'GRANT', false, 'dba_admin'),
    v('writers', 'sequence', 'sales', 'orders_id_seq', null, 'USAGE', 'GRANT', false, 'dba_admin'),
  ] : [
    v('app_user', 'database', null, null, null, 'CONNECT', 'GRANT', false, 'dbo'),
    v('app_user', 'schema', 'Sales', null, null, 'UPDATE', 'DENY', false, 'dbo'),
    v('reporting', 'user table', 'Sales', 'Order Lines', null, 'SELECT', 'GRANT', true, 'dbo'),
    v('reporting', 'user table', 'Sales', 'Customers', 'Email', 'SELECT', 'DENY', false, 'dbo'),
    v('reporting', 'view', 'Sales', 'vOrderTotals', null, 'SELECT', 'GRANT', false, 'dbo'),
  ];
  const notes = pg ? ['An object with default privileges is not in the list. Its owner holds every privilege on it.'] : [];
  return {
    engine, database, fetchedAt: at, principals, memberships, privileges, notes,
    truncated: { principals: false, memberships: false, privileges: false },
    roles: principals.map(x => ({ name: x.name, kind: x.login ? 'user' : 'group', login: x.login, sup: x.sup, note: x.note })),
  };
}
const isoNow = () => new Date().toISOString();
const isoAgo = (ms) => new Date(Date.now() - ms).toISOString();
const isoIn = (ms) => new Date(Date.now() + ms).toISOString();
// MOCK: when the access to a database ends, in the four states the UI draws.
// soon = 2 days, live = 45 days, past = 3 days ago. Every other database has none.
function mockGrantEnd(key) {
  const day = 86400000;
  if (key === 'prod-replica/users_ro') return isoIn(2 * day);
  if (key === 'prod-replica/analytics_ro') return isoIn(45 * day);
  if (key === 'prod-main/users') return new Date(Date.now() - 3 * day).toISOString();
  return null;
}
const clock = () => new Date().toLocaleTimeString('en-GB', { hour12: false });
let MOCK_SEQ = 900;
const mockId = (p) => p + '_' + (++MOCK_SEQ);
// MOCK of the server's request ids: bare-numeric, so a number reserved for a tab
// reads the same in the tab chip, the results header and the audit log.
let MOCK_QID = 1993;
const nextQid = () => String(++MOCK_QID);

// ---------- Session (MOCK: a localStorage flag stands in for the cookie) ----------
const MOCK_SESSION_KEY = 'qh.mock.session.v1';
const MOCK_USERS = {
  'dana.kaur':  { slackId: 'U04AB12CD', name: 'Dana Kaur', initials: 'DK', role: 'super' },
  'ben.donnelly': { slackId: 'U07BD', name: 'Ben Donnelly', initials: 'BD', role: 'developer' },
  'amara.osei': { slackId: 'U07AZ', name: 'Amara Osei', initials: 'AO', role: 'dba' },
  'selin.arda': { slackId: 'U09SA', name: 'Selin Arda', initials: 'SA', role: 'dba', level: 'jr_dba' },
};
function mockSession() {
  try { const s = JSON.parse(localStorage.getItem(MOCK_SESSION_KEY) || 'null'); if (s && s.handle) return s; } catch (e) {}
  return null;
}
function mockSignIn(handle, role) {
  const h = MOCK_USERS[handle] ? handle : 'dana.kaur';
  try { localStorage.setItem(MOCK_SESSION_KEY, JSON.stringify({ handle: h, role: role || MOCK_USERS[h].role, at: Date.now() })); } catch (e) {}
}
function mockSignOut() { try { localStorage.removeItem(MOCK_SESSION_KEY); } catch (e) {} }
function mockUser() {
  const s = mockSession();
  if (!s) return null;
  const base = MOCK_USERS[s.handle] || MOCK_USERS['dana.kaur'];
  const brand = window.qhBrand ? window.qhBrand() : { org: 'Example' };
  return {
    id: base.slackId, slackId: base.slackId, handle: s.handle, name: base.name,
    initials: base.initials, role: s.role || base.role, ...(base.level ? { level: base.level } : null), team: brand.org,
    avatar: window.qhMockAvatar ? window.qhMockAvatar(base.initials) : null,
    mustChangePassword: false,
    // Data import (2026-12-10). The server sends true only when import is on,
    // Slack is on and the person may import. The mock lets everyone import.
    canImport: true,
  };
}

// MOCK of the data import routes (POST /imports/upload, GET .../preview,
// POST /imports). The real server parses CSV and XLSX. The mock reads a CSV
// text file with a plain split, and shows a fixed sheet for an .xlsx file.
const MOCK_IMPORTS = { uploads: {}, seq: 300 };
const MOCK_IMPORT_DELIMS = { comma: ',', semicolon: ';', tab: '\t' };
function mockImportPreview(id) {
  const u = MOCK_IMPORTS.uploads[id];
  if (!u) return mockFail('The upload is gone. It expires after one hour. Upload the file again.', 404, 'not_found');
  const sep = u.kind === 'xlsx' ? ',' : (MOCK_IMPORT_DELIMS[u.delimiter] || ',');
  const lines = String(u.text).split(/\r?\n/).filter(l => l.trim());
  if (lines.length < 2) return mockFail('CSV has a header but no data rows.', 422, 'import_invalid');
  const seen = {};
  const header = lines[0].split(sep);
  const columns = header.map((h, i) => {
    let n = h.trim().toLowerCase().replace(/[^a-z0-9_]+/g, '_').replace(/^_+|_+$/g, '') || ('col_' + (i + 1));
    if (/^\d/.test(n)) n = 'c_' + n;
    while (seen[n]) n = n + '_1';
    seen[n] = 1;
    return { name: n, header: h };
  });
  return { uploadId: id, kind: u.kind, filename: u.filename, sheets: u.kind === 'xlsx' ? ['Sheet1', 'Sheet2'] : [],
    sheet: u.kind === 'xlsx' ? (u.sheet || 'Sheet1') : null, delimiter: u.kind === 'xlsx' ? 'comma' : u.delimiter,
    columns, rowCount: lines.length - 1, byteSize: String(u.text).length,
    rows: lines.slice(1, 51).map(l => l.split(sep)) };
}

// ---------- Developer-side mock state ----------
const MOCK = {
  // Seeded so each `connectionState` has a row that reaches the UI — a state no
  // seed exercises is a state the UI is never seen in: a retired target, an
  // alias that no longer exists, and one the caller holds no grant on. Real
  // installs get these from POST /saved.
  savedSrv: [
    { id: 'srv_seed1', name: 'Pricing rollback check', connectionId: 'svc-prod-pricing', databaseId: 'pricing_service',
      sql: 'SELECT * FROM price_changes\nORDER BY id DESC\nLIMIT 50;' },
    { id: 'srv_seed2', name: 'Registry reconciliation', connectionId: 'svc-prod-registry', databaseId: 'registry_service',
      sql: "SELECT COUNT(*) FROM reconciliations\nWHERE status <> 'done';" },
    { id: 'srv_seed3', name: 'Legacy ledger export', connectionId: 'svc-prod-ledger-old', databaseId: 'ledger',
      sql: "SELECT * FROM ledger_entries\nWHERE created_at > now() - interval '1 day';" },
    // MOCK: a three-statement script, so the statement switcher on the Results
    // tab is reachable without anyone typing one — the state it exists for was
    // otherwise only ever seen by whoever thought to write two semicolons.
    { id: 'srv_seed4', name: 'KYC sweep (3 steps)', connectionId: 'prod-replica', databaseId: 'users_ro',
      sql: "SELECT count(*) AS pending\nFROM user_kyc\nWHERE verified = false;\n\nSELECT id, email, created_at\nFROM user_kyc\nWHERE verified = false\nORDER BY created_at\nLIMIT 100;\n\nSELECT date_trunc('day', created_at) AS day, count(*) AS seen\nFROM user_kyc\nWHERE created_at > now() - interval '7 days'\nGROUP BY 1\nORDER BY 1;" },
  ],
  sessionsSrv: [],                // server-synced named workspaces
  // Editor snippets (GET /snippets). One shared snippet of another person, so
  // the read-only row and its Copy button are reachable in the prototype.
  editorSnippets: [
    { id: 'snp_seed1', key: 'lastday', description: 'Rows of the last day', engine: 'postgres', folder: null,
      body: "SELECT * FROM $table$\nWHERE created_at > now() - interval '1 day'", shared: true, mine: false,
      owner: 'Dana Kaur', updatedAt: '2026-11-11T09:00:00Z' },
  ],
  scheduled: [],                  // real scheduled queries
  requests: {},                   // qid -> lifecycle record
  drafts: {},                     // reserved-but-unsubmitted ids (POST /queries/draft)
  notifRead: [],
};

// MOCK: notification feed. Prod = GET /notifications (+ realtime push).
// 2026-10-24: ids follow the server's rule (q<request id>-dec, q<request id>-sched,
// er<access request id>, kill<audit id>), so a click can open its subject. `qh2`
// and `qh1` are history rows of the mock, `qq_e01` is a seeded denied request
// (MOCK_LIFECYCLE), `er41` and `kill77` open an admin screen for an admin only.
const MOCK_NOTIFICATIONS = [
  { id: 'qh2-dec', kind: 'approved', title: 'Query approved', body: 'dba.amara approved your RW query on prod-main/payments — 42 rows updated.', createdAt: isoAgo(1000 * 60 * 4) },
  { id: 'er41', kind: 'endpoint', title: 'Access granted', body: 'RO access to prod-replica/analytics is live. You can query it now.', createdAt: isoAgo(1000 * 60 * 52) },
  { id: 'qh1-sched', kind: 'scheduled', title: 'Scheduled query ran', body: '“Daily signup funnel” completed at 02:00 — 1,284 rows ready.', createdAt: isoAgo(1000 * 60 * 60 * 9) },
  { id: 'qq_e01-dec', kind: 'rejected', title: 'Query rejected', body: 'dba.marco asked for a WHERE clause before running the invoices cleanup.', createdAt: isoAgo(1000 * 60 * 60 * 26) },
  { id: 'kill77', kind: 'kill', title: 'Kill switch released', body: 'Fleet-wide pause lifted — query traffic resumed.', createdAt: isoAgo(1000 * 60 * 60 * 30) },
];

// MOCK: the curated What's-new feed, version 2. Prod = GET /changelog?lang=xx.
// Dates are relative to today, so every branch of the page shows: today and
// yesterday labels, the last-7-days box and the period filter. The entries
// cover a breaking change with before and after shots, a new screen with an
// after shot only, two admin entries, cards with and without details and
// five categories. The screenshot files are not in docs/whatsnew, so the
// prototype also shows how a broken image hides.
const mockChangelogDay = (n) => {
  const d = new Date();
  d.setDate(d.getDate() - n);
  return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0');
};
const mockChangelogEntry = (e) => ({
  breaking: false, action: '', shots: null, version: '', sha: '', commits: [], ...e,
});
const MOCK_CHANGELOG = [
  mockChangelogEntry({ id: 'wn-layout', date: mockChangelogDay(0), category: 'web', area: 'Web UI', audience: 'user',
    breaking: true, action: 'Update your bookmark. The page has a new address.',
    headline: "The What's new page has a new layout",
    summary: 'Updates are in date groups. You can search them and filter them by period and category.',
    shots: { before: 'whats-new-before.png', beforeAlt: 'The old page with one long list of updates.',
             after: 'whats-new-after.png', afterAlt: 'The new page with filters and date groups.' },
    changes: [
      { type: 'new', text: 'Filters for period and category', detail: 'The filters work together with the search box.' },
      { type: 'improved', text: 'Search finds text in all updates', detail: 'The search reads the title, the summary and each change.' },
    ] }),
  mockChangelogEntry({ id: 'all-rows', date: mockChangelogDay(1), category: 'query', area: 'Query and results', audience: 'user',
    headline: 'Every stored result row opens',
    summary: 'You can see all rows of a result that has more than one table.',
    changes: [
      { type: 'fixed', text: 'Each stored row opens', detail: 'A result with more than one table no longer stops at 1,000 rows.' },
      { type: 'fixed', text: 'Excel results open in the browser', detail: 'Sort and filter stay available after all rows load.' },
      { type: 'new', text: 'SQL NULL and empty text stay different in exports', detail: 'This applies to SQL and JSON exports of new results.' },
    ] }),
  mockChangelogEntry({ id: 'grant-end', date: mockChangelogDay(3), category: 'access', area: 'Access and approvals', audience: 'admin',
    headline: 'A grant can end on a date',
    summary: 'The grant form has an end date. The access and the auto-approve end on the same day.',
    changes: [
      { type: 'new', text: 'End date on the grant form', detail: '' },
      { type: 'changed', text: 'Auto-approve ends with the access', detail: 'Before, the auto-approve stayed after the access ended.' },
    ] }),
  mockChangelogEntry({ id: 'column-panel', date: mockChangelogDay(5), category: 'schema', area: 'Schema and discovery', audience: 'user',
    headline: 'A new panel shows the columns of a table',
    summary: 'Click a table in the tree to see its columns and their types.',
    shots: { after: 'column-panel-after.png', afterAlt: 'The column panel with three columns of the orders table.' },
    changes: [
      { type: 'new', text: 'Column panel in the schema tree', detail: 'The panel shows the type and the default value of each column.' },
    ] }),
  mockChangelogEntry({ id: 'mssql-stop', date: mockChangelogDay(12), category: 'query', area: 'Query and results', audience: 'user',
    headline: 'Stop works on SQL Server queries',
    summary: 'The Stop button ends a running SQL Server query. Before, it worked on PostgreSQL only.',
    changes: [
      { type: 'fixed', text: 'Stop ends a running SQL Server query', detail: '' },
    ] }),
  mockChangelogEntry({ id: 'dm-db-name', date: mockChangelogDay(25), category: 'notif', area: 'Notifications', audience: 'user',
    headline: 'Approval messages show the database name',
    summary: 'A message about your request now names the server and the database.',
    changes: [
      { type: 'improved', text: 'The database name is in each approval message', detail: '' },
      { type: 'changed', text: 'Messages for a batch arrive as one message', detail: 'You get one message for all queries of a batch.' },
    ] }),
  mockChangelogEntry({ id: 'queue-order', date: mockChangelogDay(60), category: 'access', area: 'Access and approvals', audience: 'admin',
    headline: 'The approval queue shows the oldest request first',
    summary: 'A request that waits a long time stays at the top of the queue.',
    changes: [
      { type: 'changed', text: 'Oldest request at the top', detail: '' },
    ] }),
  mockChangelogEntry({ id: 'dark-mode', date: mockChangelogDay(200), category: 'web', area: 'Web UI', audience: 'user',
    headline: 'Dark mode follows your system setting',
    summary: 'The page uses the light or dark theme of your computer. You can still choose one in the profile menu.',
    changes: [
      { type: 'improved', text: 'The theme follows the system setting', detail: '' },
      { type: 'fixed', text: 'Logos change colour with the theme', detail: 'A dark logo now has a light version on a dark page.' },
    ] }),
];

// ---------- Admin-side mock state (seeds moved here from the old mock hook) ----------
const MOCK_QUEUE = [
  // A Jr DBA asks for a result without masking (migration 240).
  { id: 'q_9a10', submitter: { name: 'Selin Arda', initials: 'SA', slackId: 'U09SA' },
    connectionId: 'prod-main', databaseId: 'payments', env: 'production', tier: 'RO', unmaskAsked: true,
    sql: 'SELECT id, email\nFROM customers\nWHERE id = 4711;', statements: 1, piiCols: ['email'], estRows: 1, estTables: ['customers'],
    reason: 'Compare the stored address with the one in the ticket.', submittedAt: isoAgo(1000 * 60 * 2) },
  { id: 'q_8f21', submitter: { name: 'Elena Silva', initials: 'ES', slackId: 'U07EF', trust: 92 },
    connectionId: 'prod-main', databaseId: 'payments', env: 'production', tier: 'RW',
    sql: "UPDATE payouts\nSET status = 'retry'\nWHERE status = 'failed'\n  AND created_at::date = current_date;",
    statements: 1, piiCols: [], estRows: 42, estTables: ['payouts'], reason: 'Retrying today\'s failed payouts after the gateway fix.',
    // A default schema, so the queue shows its chip (2026-11-20).
    defaultSchema: 'app', submittedAt: isoAgo(1000 * 60 * 3) },
  { id: 'q_8f0e', submitter: { name: 'Ben Donnelly', initials: 'BD', slackId: 'U07BD', trust: 74 },
    connectionId: 'prod-main', databaseId: 'users', env: 'production', tier: 'RO',
    sql: "SELECT id, email, full_name, tckn, last_seen_at\nFROM users\nWHERE kyc_status = 'pending'\nORDER BY created_at DESC\nLIMIT 200;",
    statements: 1, piiCols: ['email', 'full_name', 'tckn'], estRows: 200, estTables: ['users'],
    reason: 'Compliance needs the pending-KYC list for the weekly review.', submittedAt: isoAgo(1000 * 60 * 11) },
  { id: 'q_8ef2', submitter: { name: 'Chen Yu', initials: 'CY', slackId: 'U07CY', trust: null },
    connectionId: 'prod-main', databaseId: 'analytics', env: 'production', tier: 'DDL',
    sql: "ALTER TABLE events\n  ADD COLUMN device_fingerprint text;",
    statements: 1, piiCols: [], estRows: null, estTables: ['events'], reason: 'Need a column for the new anti-fraud signal.',
    submittedAt: isoAgo(1000 * 60 * 24), escalate: true,
    // MOCK (design 2026-09-22 §8): what the DDL escalations screen used to carry
    // on its own, now on the queue row itself. `elevation` is the DDL standing
    // this request runs under — why it was given, when it ends, who gave it.
    // Field names are a proposal; CODE confirms them (DESIGN_TO_CODE_BRIEF).
    elevation: { source: 'user', reason: 'Owns the anti-fraud schema for the 4.12 release.', grantedBy: 'dba.marco', grantedByName: 'Marco Young', grantedAt: isoAgo(1000 * 86400 * 5), expiresAt: isoIn(1000 * 60 * 60 * 30) },
    // What uses `events`, read at submit (ddl_dependents.read). Null on a
    // request means "not checked".
    ddlDependents: { engine: 'postgres', bodiesChecked: false, objects: [
      { name: 'events', kind: 'table', found: true, cascade: false, more: 0, dependents: [
        { kind: 'view', name: 'analytics.v_daily_events' },
        { kind: 'materialized view', name: 'analytics.mv_event_funnel' },
        { kind: 'foreign key', name: 'analytics.event_tags', detail: 'fk_event_tags_event' },
      ] },
    ] } },
  // The second DDL shape: the standing comes from a TEAM grant with no end date,
  // and nobody recorded who gave it. Both gaps have to render as gaps.
  { id: 'q_8eb1', submitter: { name: 'Kai Yamada', initials: 'KY', slackId: 'U0EXAMPLE008', trust: 74 },
    connectionId: 'staging', databaseId: 'app_stg', env: 'staging', tier: 'DDL',
    sql: "CREATE INDEX CONCURRENTLY idx_sessions_user\n  ON sessions (user_id, created_at);",
    statements: 1, piiCols: [], estRows: null, estTables: ['sessions'], reason: 'Session lookups time out in the load test.',
    submittedAt: isoAgo(1000 * 60 * 31), escalate: true,
    elevation: { source: 'team', team: 'backend', reason: null, grantedBy: null, grantedByName: null, grantedAt: isoAgo(1000 * 86400 * 90), expiresAt: null } },
  // The third DDL shape (CODE 2026-09-23 §4): `source: 'admin'` — a fleet
  // admin's own standing. No grant sits behind it, so what it lasts is the role.
  { id: 'q_8ea4', submitter: { name: 'Eli Kovac', initials: 'EK', slackId: 'U0EXAMPLE010', trust: 90 },
    connectionId: 'reporting-mssql', databaseId: 'ReportingDW', env: 'production', tier: 'DDL',
    sql: "CREATE NONCLUSTERED INDEX IX_FactTrades_TradeDate\n  ON FactTrades (TradeDate) INCLUDE (UserId, Amount);",
    statements: 1, piiCols: [], estRows: null, estTables: ['FactTrades'], reason: 'The month-end report scans FactTrades by date.',
    submittedAt: isoAgo(1000 * 60 * 47), escalate: true,
    elevation: { source: 'admin', team: null, reason: 'Fleet admin since the reporting migration.', grantedBy: 'dba.amara', grantedByName: 'Amara Osei', grantedAt: isoAgo(1000 * 86400 * 120), expiresAt: null } },
  { id: 'q_8ec7', submitter: { name: 'Dana Kaur', initials: 'DK', slackId: 'U04AB12CD', trust: 88 },
    connectionId: 'prod-main', databaseId: 'payments', env: 'production', tier: 'RW', bundleId: 'bnd_2041', bundleSize: 2,
    sql: "DELETE FROM invoices\nWHERE status = 'draft'\n  AND created_at < now() - interval '90 days';",
    statements: 1, piiCols: [], estRows: 1180, estTables: ['invoices'], reason: 'Cleaning up stale draft invoices per finance request.',
    submittedAt: isoAgo(1000 * 60 * 38) },
  { id: 'q_8e90', submitter: { name: 'Dana Kaur', initials: 'DK', slackId: 'U04AB12CD', trust: 88 },
    connectionId: 'prod-main', databaseId: 'users', env: 'production', tier: 'RW', bundleId: 'bnd_2041', bundleSize: 2,
    sql: "UPDATE users SET status = 'active'\nWHERE id IN (84213, 84500, 84611);",
    statements: 1, piiCols: [], estRows: 3, estTables: ['users'], reason: 'Reactivating 3 accounts after manual verification.',
    submittedAt: isoAgo(1000 * 60 * 39) },
  // MOCK: one submitter whose identity source held no display name, so `name`
  // arrives as the bare handle — the case `qhPersonName` exists for. Without a
  // seed like this the queue only ever shows already-formatted names and the
  // derivation is never seen on screen. Deliberately NOT in a bundle: a batch is
  // one person's queries in one approval round, so two submitters under one
  // `bundleId` is data the real API cannot produce.
  { id: 'q_8e42', submitter: { name: 'omar.kane', initials: 'OK', slackId: 'U07OK', trust: 61 },
    connectionId: 'prod-replica', databaseId: 'analytics', env: 'production', tier: 'RO',
    sql: "SELECT day, signups, activations\nFROM funnel_daily\nWHERE day > current_date - 30\nORDER BY day;",
    statements: 1, piiCols: [], estRows: 30, estTables: ['funnel_daily'], reason: 'Monthly funnel numbers for the growth review.',
    submittedAt: isoAgo(1000 * 60 * 47) },
];

// Standing grants: one row per (subject, connection) with a database LIST
// (['*'] = all) and ONE tier. They CAN expire as of migration 096 (CODE brief
// 2026-08-15 (c)) — null is still the common case, so most rows carry none; two
// have a date so the column and its amber "soon" state are visible here.
// `grantedByName` (2026-08-21 (b)) with its three real gaps represented, because
// a shape the mock never sends is a shape the UI is never tested against:
// null on every TEAM grant (that table has no `granted_by` column at all),
// null on a row where nothing was recorded (g_7), and a free-text NOTE instead
// of a principal id (g_8) — someone used the column as a comment field.
const MOCK_GRANTS = [
  { id: 'g_1', subjectType: 'team', subject: 'data-eng', subjectName: 'data-eng', connectionId: 'prod-replica', databases: ['users_ro', 'analytics_ro'], tier: 'RO', expiresAt: null, grantedBy: 'dba.amara', grantedByName: null, grantedAt: isoAgo(1000 * 86400 * 40) },
  { id: 'g_2', subjectType: 'team', subject: 'backend', subjectName: 'backend', connectionId: 'staging', databases: ['app_stg'], tier: 'DDL', expiresAt: null, grantedBy: 'dba.amara', grantedByName: null, grantedAt: isoAgo(1000 * 86400 * 90) },
  { id: 'g_3', subjectType: 'team', subject: 'backend', subjectName: 'backend', connectionId: 'prod-replica', databases: ['users_ro'], tier: 'RO', expiresAt: null, grantedBy: 'dba.amara', grantedByName: null, grantedAt: isoAgo(1000 * 86400 * 15) },
  { id: 'g_4', subjectType: 'user', subject: 'elena.silva', subjectName: 'Elena Silva', connectionId: 'prod-main', databases: ['payments'], tier: 'RW', expiresAt: isoIn(1000 * 86400 * 2), grantedBy: 'dba.marco', grantedByName: 'Marco Young', grantedAt: isoAgo(1000 * 86400 * 3) },
  { id: 'g_5', subjectType: 'user', subject: 'chen.yu', subjectName: 'Chen Yu', connectionId: 'prod-main', databases: ['analytics'], tier: 'DDL', expiresAt: null, grantedBy: 'dba.marco', grantedByName: 'Marco Young', grantedAt: isoAgo(1000 * 86400 * 5) },
  { id: 'g_6', subjectType: 'user', subject: 'ben.donnelly', subjectName: 'Ben Donnelly', connectionId: 'prod-main', databases: ['users'], tier: 'RO', expiresAt: null, grantedBy: 'dba.amara', grantedByName: 'Amara Osei', grantedAt: isoAgo(1000 * 86400 * 20) },
  { id: 'g_7', subjectType: 'user', subject: 'maya.andersen', subjectName: 'Maya Andersen', connectionId: 'prod-replica', databases: ['*'], tier: 'RO', expiresAt: isoIn(1000 * 86400 * 45), grantedBy: null, grantedByName: null, grantedAt: isoAgo(1000 * 86400 * 8) },
  // The case CODE found under question 1 (brief 2026-08-21): an ADMIN-ONLY
  // principal. `dba.amara` holds a grant but has no requesters row, so she is
  // absent from `GET /admin/people` and the client-side lookup can only print
  // the handle. `subjectName` is the whole reason this row reads as a person.
  { id: 'g_8', subjectType: 'user', subject: 'dba.amara', subjectName: 'Amara Osei', connectionId: 'reporting-mssql', databases: ['ReportingDW'], tier: 'RO', expiresAt: null, grantedBy: 'pod import: copied from the access sheet (row 47)', grantedByName: 'pod import: copied from the access sheet (row 47)', grantedAt: isoAgo(1000 * 86400 * 60) },
  // The signed-in mock developer holds ONE database on a three-database server,
  // which is what makes `partial: true` visible in the request-access picker
  // (CODE brief 2026-08-22 §2). Without a row in this state the screen can only
  // be seen implying no access to a server the person queries daily.
  // The leaver the disabled-person case exists for: two production grants still
   // standing behind an account nobody can sign into (CODE brief 2026-09-01 §4).
  { id: 'g_10', subjectType: 'user', subject: 'theo.evans', subjectName: 'Theo Evans', connectionId: 'prod-main', databases: ['payments'], tier: 'RW', expiresAt: null, grantedBy: 'dba.amara', grantedByName: 'Amara Osei', grantedAt: isoAgo(1000 * 60 * 60 * 24 * 210) },
  { id: 'g_9', subjectType: 'user', subject: 'dana.kaur', subjectName: 'Dana Kaur', connectionId: 'prod-main', databases: ['users'], tier: 'RO', expiresAt: null, grantedBy: 'dba.marco', grantedByName: 'Marco Young', grantedAt: isoAgo(1000 * 86400 * 12) },
  // The resolver's rule 2 (CODE 2026-09-23 §3), seeded: an ENDED personal grant
  // still decides. Can's own RW on prod-replica/users ended six days ago, so he
  // has NO access to that database even though data-eng grants it.
  { id: 'g_11', subjectType: 'user', subject: 'chen.yu', subjectName: 'Chen Yu', connectionId: 'prod-replica', databases: ['users_ro'], tier: 'RW', expiresAt: isoAgo(1000 * 86400 * 6), grantedBy: 'dba.marco', grantedByName: 'Marco Young', grantedAt: isoAgo(1000 * 86400 * 36) },
  // A team at two tiers on one connection: `tier` alone would overstate `users`
  // (`mixedTiers` + `perDatabase`, CODE 2026-09-23 §4). Can's own DDL grant on
  // `analytics` makes his prod-main arrive as TWO rows — `key`, not connectionId.
  { id: 'g_13', subjectType: 'team', subject: 'data-eng', subjectName: 'data-eng', connectionId: 'prod-main', databases: ['analytics'], tier: 'RW', expiresAt: null, grantedBy: 'dba.amara', grantedByName: 'Amara Osei', grantedAt: isoAgo(1000 * 86400 * 30) },
  { id: 'g_14', subjectType: 'team', subject: 'data-eng', subjectName: 'data-eng', connectionId: 'prod-main', databases: ['users'], tier: 'RO', expiresAt: null, grantedBy: 'dba.amara', grantedByName: 'Amara Osei', grantedAt: isoAgo(1000 * 86400 * 30) },
];

// MOCK of the Slack directory `GET /admin/people/resolve` looks a principal up
// in (CODE brief 2026-08-22 §3). Two ids it knows and everything else it does
// not, because `known: false` with a name and `known: false` with NO name are
// different answers and the combo says a different sentence for each.
const MOCK_SLACK_DIR = {
  'U08NEW01': { name: 'Ada Dunn', email: 'ada.dunn@example.com' },
  'emma.tate': { name: 'Emma Tate', email: 'emma.tate@example.com' },
};
// Add person v2 (2026-11-13): job titles, and one person with an address outside
// the mock company domain (the mock directory hides such people, as the server
// does by default, unless the search is their exact id or email).
Object.assign(MOCK_SLACK_DIR['U08NEW01'], { title: 'Platform' });
Object.assign(MOCK_SLACK_DIR['emma.tate'], { title: 'Data' });
MOCK_SLACK_DIR['U08OUT01'] = { name: 'Riley Stone', email: 'riley.stone@other-example.org', title: 'Contractor' };
const MOCK_COMPANY_DOMAIN = 'example.com';
function mockOutsideDomain(email) {
  const at = String(email || '').lastIndexOf('@');
  return at >= 0 && String(email).slice(at + 1).toLowerCase() !== MOCK_COMPANY_DOMAIN;
}
// Neutral on purpose (CODE 2026-09-24 (e)): an invented address, never the
// brand's domain, so the public export has nothing to rewrite here.
function mockEmail(handle) {
  return String(handle).replace(/[^A-Za-z0-9._-]/g, '') + '@example.com';
}
function mockInitials(name) {
  const parts = String(name).trim().split(/[\s._-]+/).filter(Boolean);
  return ((parts[0] || '?')[0] + (parts[1] ? parts[1][0] : '')).toUpperCase();
}
function mockDirectory(principal) { return MOCK_SLACK_DIR[principal] || MOCK_SLACK_DIR[String(principal).toUpperCase()] || null; }

// Nullable-by-contract fields are REPRESENTED here, not smoothed over: a mock
// that only ever sends the happy shape cannot surface the unhappy one, and that
// has already cost two live crashes (CODE_TO_DESIGN_BRIEF 2026-07-31). So one
// auto-grant never expires, one queue item has no row estimate and one
// submitter has no trust score. `maxRows` is gone entirely — there is no
// per-grant row cap in the model (CODE brief 2026-08-15 (c)).
// `userName` / `createdByName` are the resolved display names GET
// /admin/auto-grants returns beside the ids (CODE brief 2026-08-20 §2). NULL on
// the two team rows is the real fallback case, not laziness: a team is in
// neither people table, so the column has to fall back to the id.
// `databaseId: null` is "every database on the connection" — '*' normalises to
// NULL server-side now (§3).
// `enabled` and `runCount` (2026-10-23): a paused rule stays listed, and the
// run count is the queries the rule approved. One row of each kind the screen
// draws: on and running (a_1), paused (a_2), on but never ran and ending soon
// (a_3), and ended (a_4). The server leaves ended rules out of its list, so
// a_4 stands for a rule that ended while the page was open. Its PATCH is 409.
const MOCK_AUTO = [
  { id: 'a_1', user: 'data-eng (team)', userName: null, tier: 'RO', connectionId: 'prod-replica', databaseId: null, expiresAt: isoIn(1000 * 86400 * 30), createdBy: 'dba.amara', createdByName: 'Amara Osei', enabled: true, runCount: 214 },
  { id: 'a_2', user: 'amara.osei', userName: 'Amara Osei', tier: 'RO', connectionId: 'prod-main', databaseId: 'users', expiresAt: null, createdBy: 'dba.marco', createdByName: 'Marco Young', enabled: false, runCount: 37 },
  { id: 'a_3', user: 'backend (team)', userName: null, tier: 'RW', connectionId: 'staging', databaseId: 'app_stg', expiresAt: isoIn(1000 * 86400 * 5), createdBy: 'dba.amara', createdByName: 'Amara Osei', enabled: true, runCount: 0 },
  { id: 'a_4', user: 'ben.donnelly', userName: 'Ben Donnelly', tier: 'RO', connectionId: 'prod-main', databaseId: 'users', expiresAt: isoAgo(1000 * 60 * 60 * 3), createdBy: 'dba.marco', createdByName: 'Marco Young', enabled: true, runCount: 9 },
];

const MOCK_SCOPES = [
  { id: 's_1', admin: 'dba.amara', role: 'super', canApprove: ['RO', 'RW', 'DDL'], connections: ['*'], expiresAt: null },
  { id: 's_2', admin: 'dba.marco', role: 'super', canApprove: ['RO', 'RW', 'DDL'], connections: ['*'], expiresAt: null },
  // `clara.alvarez` is deliberately a handle from the PEOPLE directory: a team
  // lead who is also a requester is the common case, and it is the only way the
  // approver-standing block on a person's access page has anything to show.
  // `dba.*` stay admin-only principals (no requesters row) — g_8 depends on it.
  { id: 's_3', admin: 'clara.alvarez', role: 'dba', canApprove: ['RO', 'RW'], connections: ['prod-main', 'prod-replica'], teams: ['payments'], expiresAt: null },
  // An end date (migration 147, 2026-10-23): this cover ends within the week.
  { id: 's_4', admin: 'oncall.eli', role: 'dba', canApprove: ['RO'], connections: ['prod-replica'], source: 'temp', editable: true, expiresAt: isoIn(1000 * 60 * 60 * 52) },
];

// `enabled` is the server's field (CODE brief 2026-09-01 §4) — a disabled person
// stays in the roster, marked and last, because being absent is what makes an
// admin retype an id from memory and create a second principal for one human.
const MOCK_PEOPLE = [
  { id: 'u_elif', handle: 'elena.silva', name: 'Elena Silva', initials: 'ES' },
  { id: 'u_aylin', handle: 'amara.osei', name: 'Amara Osei', initials: 'AO' },
  { id: 'u_burak', handle: 'ben.donnelly', name: 'Ben Donnelly', initials: 'BD' },
  { id: 'u_can', handle: 'chen.yu', name: 'Chen Yu', initials: 'CY' },
  { id: 'u_deniz', handle: 'dana.kaur', name: 'Dana Kaur', initials: 'DK' },
  { id: 'u_okan', handle: 'omar.kane', name: 'Omar Kane', initials: 'OK' },
  { id: 'u_merve', handle: 'maya.andersen', name: 'Maya Andersen', initials: 'MA' },
  { id: 'u_kaan', handle: 'kai.yamada', name: 'Kai Yamada', initials: 'KY' },
  { id: 'u_ceyda', handle: 'clara.alvarez', name: 'Clara Alvarez', initials: 'CA' },
  { id: 'u_emre', handle: 'eli.kovac', name: 'Eli Kovac', initials: 'EK' },
  { id: 'u_mert', handle: 'marco.young', name: 'Marco Young', initials: 'MY' },
  { id: 'u_selin', handle: 'sofia.ahmed', name: 'Sofia Ahmed', initials: 'SA' },
  { id: 'u_tolga', handle: 'theo.evans', name: 'Theo Evans', initials: 'TE', enabled: false },
// `slackId` so the member picker's type-ahead (design 2026-09-22 §5) has a
// Slack id to match on. Invented, in the U0EXAMPLE### shape — never a real one.
].map((p, i) => ({ enabled: true, slackId: 'U0EXAMPLE' + String(i + 1).padStart(3, '0'), ...p }));

// MOCK: auto-approve requests asked for from the web (design 2026-09-22 §3).
// One waiting, so the admin side of the flow is on screen without first
// filing one from the developer view.
// The windows an ask can name (GET /auto-approve-requests `windowOptions`, CODE
// 2026-09-23 §4): the web's day windows carry `days`, Slack's hour windows do
// not. An ask sends `days` OR `windowMinutes`, never both.
const MOCK_AUTO_WINDOWS = [
  { minutes: 60, label: '1h' }, { minutes: 180, label: '3h' }, { minutes: 480, label: '8h' },
  { minutes: 1440, label: '1 day', days: 1 }, { minutes: 10080, label: '7 days', days: 7 },
  { minutes: 20160, label: '14 days', days: 14 }, { minutes: 43200, label: '30 days', days: 30 },
];
// `days` is NULL on an ask made in Slack, so both places the admin card prints
// the window read `windowLabel` — the second seed is that case, or "for null
// days" is back on screen.
// GET /auto-approve-requests answers the caller's OWN asks in a different shape
// from the admin list above (routes_requests.my_window_requests): `status` is
// 'pending' (not 'submitted'), the time is `createdAt` (not `requestedAt`), the
// window is `windowMinutes` and `days`, and there is NO `windowLabel`. The mock
// maps an admin row to that shape so the dialog is tested against what the server
// really sends. 2026-10-24: the dialog read the admin names and never showed the
// "already waiting" line.
const mockOwnAsk = (r) => ({
  id: r.id, connectionId: r.connectionId, databaseId: r.databaseId, tier: r.tier,
  windowMinutes: r.windowMinutes != null ? r.windowMinutes : (r.days ? r.days * 1440 : null),
  days: r.days || null, reason: r.reason,
  status: r.status === 'submitted' ? 'pending' : r.status,
  decidedByName: null, decidedAt: null, createdAt: r.requestedAt,
});
// Narrowed tags, the way GET /connections and GET /requestable send them to
// everyone: provider and service only, never the account.
const mockNarrowTags = (t) => {
  const o = {};
  if (t && t.provider) o.provider = t.provider;
  if (t && t.service) o.service = t.service;
  return o;
};
const MOCK_AUTO_REQS = [
  { id: 'ar_12', requester: 'omar.kane', requesterName: 'Omar Kane', connectionId: 'prod-replica', databaseId: 'analytics_ro', tier: 'RO', days: 14, windowMinutes: null, windowLabel: '14 days',
    reason: 'Funnel refresh for Q4 planning — the same read, twenty times a day, for two weeks.', requestedAt: isoAgo(1000 * 60 * 55), status: 'submitted' },
  { id: 'ar_11', requester: 'sofia.ahmed', requesterName: 'Sofia Ahmed', connectionId: 'prod-replica', databaseId: 'users_ro', tier: 'RO', days: null, windowMinutes: 480, windowLabel: '8h',
    reason: 'KYC backlog review this afternoon — the same lookup for every pending case.', requestedAt: isoAgo(1000 * 60 * 18), status: 'submitted' },
  // One ask by the mock developer (ben.donnelly) on a database he already holds,
  // so the "already waiting" line is on screen when he opens the dialog.
  { id: 'ar_10', requester: 'ben.donnelly', requesterName: 'Ben Donnelly', connectionId: 'prod-main', databaseId: 'users', tier: 'RO', days: 7, windowMinutes: null, windowLabel: '7 days',
    reason: 'Weekly KYC lookups for the compliance review.', requestedAt: isoAgo(1000 * 60 * 95), status: 'submitted' },
];

// MOCK of GET /admin/manual-runs (CODE 2026-09-23 §5): DDL the bot handed to a
// DBA because it may not run it itself — a role without the attribute, or
// "must be owner". `refusal` (the database's own words) is a field we ask CODE
// for; the rest is their shape. The role script's password is already hidden,
// as it is everywhere QueryHub stores one.
const MOCK_MANUAL_RUNS = [
  { id: 'q_8d71', requester: { slackId: 'U0EXAMPLE008', name: 'Kai Yamada' }, connectionId: 'staging', databaseId: 'app_stg', tier: 'DDL',
    sql: 'ALTER TABLE orders OWNER TO app_migrator;', reason: 'Hand the orders table to the migration role before the 4.12 cut.',
    createdAt: isoAgo(1000 * 60 * 190), escalatedAt: isoAgo(1000 * 60 * 150), bundleId: null, refusal: 'must be owner of table orders' },
  { id: 'q_8d9c', requester: { slackId: 'U0EXAMPLE004', name: 'Chen Yu' }, connectionId: 'prod-main', databaseId: 'analytics', tier: 'DDL',
    sql: "CREATE ROLE report_reader LOGIN PASSWORD '***REDACTED***';\nGRANT CONNECT ON DATABASE analytics TO report_reader;", reason: 'Read-only login for the BI tool.',
    createdAt: isoAgo(1000 * 60 * 64), escalatedAt: isoAgo(1000 * 60 * 40), bundleId: null, refusal: 'permission denied to create role' },
];
// The same hand-off as the developer sees it in History.
const MOCK_HIST_HANDOFF = { id: 'q_8d9c', sql: MOCK_MANUAL_RUNS[1].sql, connectionId: 'prod-main', databaseId: 'analytics', tier: 'DDL',
  rowCount: null, approver: 'dba.marco', createdAt: isoAgo(1000 * 60 * 20) };

// Teams do NOT nest — grants resolve through flat membership only.
const MOCK_TEAMS = [
  { id: 't_dataeng', name: 'data-eng', desc: 'Data engineering & analytics platform', members: ['amara.osei', 'chen.yu', 'omar.kane', 'maya.andersen'] },
  // `syncedFrom` (CODE 2026-09-23 §4): the pod sync owns this team's membership.
  { id: 't_backend', name: 'backend', desc: 'Core backend services', members: ['ben.donnelly', 'kai.yamada', 'marco.young'], syncedFrom: 'pods/core-backend' },
  { id: 't_payments', name: 'payments', desc: 'Payments & payouts', members: ['elena.silva', 'dana.kaur'] },
  { id: 't_compliance', name: 'compliance', desc: 'KYC, audit & regulatory', members: ['sofia.ahmed'] },
  { id: 't_growth', name: 'growth', desc: 'Growth & marketing analytics', members: [] },
  { id: 't_platform', name: 'platform', desc: 'Infra & DBA (super-admins)', members: ['amara.osei', 'marco.young'] },
];

const MOCK_ENDPOINT_REQS = [
  { id: 'er_31', server: 'prod-reporting-01', database: 'ledger', tier: 'RO', reason: 'Weekly revenue report needs read access to the ledger.', requester: 'ben.donnelly', requestedAt: isoAgo(1000 * 60 * 90), status: 'submitted' },
  { id: 'er_30', server: 'prod-main', database: 'referrals', tier: 'RW', reason: 'Fixing duplicated referral bonuses flagged by finance.', requester: 'elena.silva', requestedAt: isoAgo(1000 * 60 * 200), status: 'submitted' },
  // Typed server names (2026-12-06): one exact match, one with similar names,
  // one that matches nothing. Mock data, for the card and the screenshots.
  { id: 'er_29', server: null, database: 'orders', tier: 'RO', reason: '[server: orders-service] [requested tier: RO] Checking a refund that did not post.', requester: 'chen.yu', requestedAt: isoAgo(1000 * 60 * 30), status: 'submitted',
    match: { typed: 'orders-service', saved: null, candidates: [],
      exact: { id: 7, alias: 'orders-service', host: 'orders-service.demo-aws.example', provider: 'AWS', enabled: true, score: 1, hasDatabase: true } } },
  { id: 'er_28', server: null, database: 'ledger', tier: 'RO', reason: '[server: ledgr] [requested tier: RO] Month-end reconciliation.', requester: 'amara.osei', requestedAt: isoAgo(1000 * 60 * 45), status: 'submitted',
    match: { typed: 'ledgr', saved: null, exact: null, candidates: [
      { id: 8, alias: 'ledger', host: 'ledger.demo-aws.example', provider: 'AWS', enabled: true, score: 0.62, hasDatabase: true },
      { id: 9, alias: 'ledger-archive', host: 'ledger-archive.demo-hw.example', provider: 'Huawei', enabled: false, score: 0.41, hasDatabase: null }] } },
  // `askedAt`: the admin asked the requester already, so Requests and
  // approvals shows the "Asked the requester" status (2026-12-07).
  { id: 'er_27', server: null, database: null, tier: 'RO', reason: '[server: payments-new] [requested tier: RO] New service, first look.', requester: 'ben.donnelly', requestedAt: isoAgo(1000 * 60 * 60), status: 'submitted', askedAt: isoAgo(1000 * 60 * 20),
    match: { typed: 'payments-new', saved: null, exact: null, candidates: [] } },
];

const MOCK_FEEDBACK = [
  { id: 'f_1', user: 'elena.silva', score: 5, comment: 'Approval came through in under a minute. Great.', queryId: 'q_7a10', when: isoAgo(1000 * 60 * 60 * 5) },
  { id: 'f_2', user: 'chen.yu', score: 2, comment: 'DDL escalation took too long, blocked a deploy.', queryId: 'q_79c2', when: isoAgo(1000 * 60 * 60 * 20) },
  { id: 'f_3', user: 'amara.osei', score: 4, comment: 'CSV export is handy. Would love saved query folders.', queryId: 'q_78ff', when: isoAgo(1000 * 60 * 60 * 30) },
  { id: 'f_4', user: 'ben.donnelly', score: 5, comment: 'PII masking just works, no more redaction by hand.', queryId: 'q_78a1', when: isoAgo(1000 * 60 * 60 * 46) },
];

const MOCK_AUDIT = [
  { id: 'aa_1', time: isoAgo(1000 * 60 * 4), actor: 'dba.amara', event: 'Approved query', target: 'elena.silva · prod-main/payments', kind: 'approve', requestId: '1987', tier: 'RW', rows: 42, durationMs: 1840, query: "UPDATE payouts SET status = 'retry' WHERE status = 'failed' AND created_at::date = current_date;" },
  { id: 'aa_2', time: isoAgo(1000 * 60 * 18), actor: 'dba.marco', event: 'Granted DDL', target: 'chen.yu → prod-main / analytics', kind: 'grant' },
  { id: 'aa_3', time: isoAgo(1000 * 60 * 42), actor: 'dba.marco', event: 'Rejected query', target: 'chen.yu · prod-main/analytics', kind: 'reject', requestId: '1981', tier: 'DDL', query: 'ALTER TABLE events ADD COLUMN device_fingerprint text;' },
  { id: 'aa_4', time: isoAgo(1000 * 60 * 66), actor: 'dba.amara', event: 'Created auto-approve grant', target: 'data-eng → prod-replica · RO', kind: 'auto' },
  { id: 'aa_5', time: isoAgo(1000 * 60 * 120), actor: 'system', event: 'Auto-approved', target: 'omar.kane · svc-prod-billing/billing_service', kind: 'auto', requestId: '1974', tier: 'RO', rows: 1, durationMs: 4100, query: 'SELECT * FROM billing_ledger WHERE user_id = $1 ORDER BY created_at DESC LIMIT 1;' },
  { id: 'aa_6', time: isoAgo(1000 * 60 * 168), actor: 'system', event: 'Auto-approved', target: 'ben.donnelly · prod-replica/users_ro', kind: 'auto', requestId: '1968', tier: 'RO', rows: 200, durationMs: 320, query: 'SELECT id, email, kyc_status FROM users WHERE kyc_status = $1 LIMIT 200;' },
  { id: 'aa_7', time: isoAgo(1000 * 60 * 60 * 4), actor: 'dba.amara', event: 'Requested changes', target: 'dana.kaur · prod-main/invoices', kind: 'changes', requestId: '1952', tier: 'RW', query: "DELETE FROM invoices WHERE status = 'draft' AND created_at < now() - interval '90 days';" },
];

// Full /admin/metrics shape (from the p_metrics_* views).
const MOCK_METRICS = (function () {
  const WK = ['05-26', '06-02', '06-09', '06-16', '06-23', '06-30', '07-07', '07-14'];
  const vol = [
    { total: 386, completed: 331, failed: 18, rejected: 27, cancelled: 10, activeUsers: 41 },
    { total: 402, completed: 349, failed: 15, rejected: 29, cancelled: 9, activeUsers: 44 },
    { total: 371, completed: 322, failed: 12, rejected: 26, cancelled: 11, activeUsers: 43 },
    { total: 448, completed: 397, failed: 17, rejected: 24, cancelled: 10, activeUsers: 47 },
    { total: 421, completed: 372, failed: 14, rejected: 25, cancelled: 10, activeUsers: 46 },
    { total: 489, completed: 436, failed: 19, rejected: 23, cancelled: 11, activeUsers: 51 },
    { total: 512, completed: 461, failed: 16, rejected: 24, cancelled: 11, activeUsers: 53 },
    { total: 534, completed: 483, failed: 18, rejected: 21, cancelled: 12, activeUsers: 55 },
  ].map((w, i) => ({ period: WK[i], ...w }));
  const sched = [22, 26, 24, 31, 29, 38, 44, 49];
  const ratedN = [58, 64, 61, 73, 69, 81, 88, 96];
  const ratingAvg = [4.2, 4.3, 4.2, 4.4, 4.4, 4.5, 4.5, 4.6];
  const peakHours = Array.from({ length: 7 }, (_, d) => Array.from({ length: 24 }, (_, h) => {
    const weekend = d === 0 || d === 6;
    let base = (h >= 9 && h <= 18) ? (weekend ? 3 : 14) : (h >= 7 && h <= 21) ? (weekend ? 2 : 6) : (weekend ? 0 : 1);
    if (!weekend && (h === 10 || h === 15)) base += 6;
    if (!weekend && h === 13) base -= 3;
    return Math.max(0, base + ((d * 7 + h * 3) % 5) - 2);
  }));
  return {
    reportStart: '2026-05-26', timezone: 'Europe/Istanbul',
    headline: { total: 3563, completed: 3151, failed: 129, rejected: 199, cancelled: 84,
      successRate: 0.884, autoApproveRate: 0.66, uniqueUsers: 74, targetsTouched: 38,
      p50ApprovalSec: 41, p95ApprovalSec: 512, avgRating: 4.4, ratingCount: 612 },
    costSavings: { completed: 3151, dbaMinutesPerRequest: 12, dbaHourlyUsd: 65,
      dbaHoursSaved: 630, dbaSavingUsd: 40950, avoidedReplicas: 4, infraUsdPerMonth: 5200 },
    volumeWeekly: vol,
    approvalSla: { overall: { p50: 41, p75: 128, p90: 300, p95: 512, p99: 1180 } },
    tierTotals: { RO: 2317, RW: 1004, DDL: 242 },
    peakHours,
    topUsers: [
      { name: 'elena.silva', count: 421 }, { name: 'amara.osei', count: 366 },
      { name: 'ben.donnelly', count: 318 }, { name: 'chen.yu', count: 274 },
      { name: 'dana.kaur', count: 241 }, { name: 'omar.kane', count: 205 },
      { name: 'maya.andersen', count: 188 }, { name: 'kai.yamada', count: 152 },
    ],
    teamUsage: [
      { name: 'data-eng', count: 1284 }, { name: 'backend', count: 968 },
      { name: 'payments', count: 612 }, { name: 'compliance', count: 341 },
      { name: 'growth', count: 218 }, { name: 'platform', count: 140 },
    ],
    adminWorkload: [
      { name: 'dba.amara', count: 486 }, { name: 'dba.marco', count: 442 },
      { name: 'clara.alvarez', count: 173 }, { name: 'oncall.eli', count: 88 },
    ],
    targetUsage: [
      { name: 'prod-main/payments', count: 742 }, { name: 'prod-replica/users_ro', count: 688 },
      { name: 'prod-main/users', count: 531 }, { name: 'prod-replica/analytics_ro', count: 474 },
      { name: 'svc-prod-billing/billing_service', count: 402 }, { name: 'prod-main/analytics', count: 356 },
      { name: 'staging/app_stg', count: 214 }, { name: 'prod-main/invoices', count: 156 },
    ],
    scheduledUsage: WK.map((p, i) => ({ period: p, scheduled: sched[i], total: vol[i].total, pct: Math.round(sched[i] / vol[i].total * 100) })),
    // Channel mix, shaped like metrics_defs.channel_mix. The weekly split derives
    // from the weekly totals, so no new random call can move the seeded rows.
    channelMix: {
      totalRequests: 3563, totalUsers: 74,
      channels: [
        { key: 'slack', label: 'Slack', requests: 1130, requestShare: 31.7, users: 61, userShare: 82.4 },
        { key: 'web', label: 'Web', requests: 2412, requestShare: 67.7, users: 48, userShare: 64.9 },
        { key: 'idp', label: 'IdP', requests: 21, requestShare: 0.6, users: 9, userShare: 12.2 },
      ],
      segments: [{ label: 'Slack', users: 21 }, { label: 'Slack + Web', users: 38 }, { label: 'Web', users: 6 },
                 { label: 'Slack + Web + IdP', users: 9 }],
    },
    channelWeekly: vol.map((w, i) => {
      const idp = i >= 6 ? (i - 5) * 4 : 0, slack = Math.round(w.total * 0.32), web = w.total - slack - idp;
      return { period: WK[i], byChannel: {
        slack: { requests: slack, users: Math.round(w.activeUsers * 0.8) },
        web: { requests: web, users: Math.round(w.activeUsers * 0.65) },
        ...(idp ? { idp: { requests: idp, users: Math.min(idp, 4) } } : {}) } };
    }),
    ratingWeekly: WK.map((p, i) => ({ period: p, avg: ratingAvg[i], count: ratedN[i] })),
    ratingResponse: WK.map((p, i) => ({ period: p, rated: ratedN[i], completed: vol[i].completed, pct: Math.round(ratedN[i] / vol[i].completed * 100) })),
    ratingLow: [
      { user: 'chen.yu', rating: 2, feedback: 'DDL escalation took too long, blocked a deploy.', when: isoAgo(1000 * 60 * 60 * 20) },
      { user: 'kai.yamada', rating: 1, feedback: 'Query timed out at 30s with no clear way to raise the limit.', when: isoAgo(1000 * 60 * 60 * 52) },
      { user: 'maya.andersen', rating: 2, feedback: 'Masking hid a column I actually needed for the report.', when: isoAgo(1000 * 60 * 60 * 73) },
    ],
    csvSummary: { imports: 63, completed: 58, failed: 5, rowsLoaded: 2847213, successRate: 92 },
    csvImports: [
      { id: 'imp_501', when: isoAgo(1000 * 60 * 90), user: 'amara.osei', target: 'prod-main', db: 'analytics', table: 'campaign_costs', isNew: true, status: 'completed', rows: 12840, bytes: 2310000 },
      { id: 'imp_500', when: isoAgo(1000 * 60 * 60 * 5), user: 'dana.kaur', target: 'prod-main', db: 'payments', table: 'fx_rates', isNew: false, status: 'completed', rows: 384, bytes: 41000 },
      { id: 'imp_499', when: isoAgo(1000 * 60 * 60 * 9), user: 'ben.donnelly', target: 'staging', db: 'app_stg', table: 'test_users', isNew: true, status: 'failed', rows: 0, bytes: 0 },
      { id: 'imp_498', when: isoAgo(1000 * 60 * 60 * 26), user: 'elena.silva', target: 'prod-main', db: 'analytics', table: 'partner_dim', isNew: false, status: 'completed', rows: 5120, bytes: 890000 },
    ],
    whoCanWhat: [
      { Team: 'data-eng', RO: 24, RW: 6, DDL: 0 },
      { Team: 'backend', RO: 18, RW: 11, DDL: 3 },
      { Team: 'payments', RO: 9, RW: 7, DDL: 1 },
      { Team: 'compliance', RO: 7, RW: 0, DDL: 0 },
      { Team: 'platform (super)', RO: 5, RW: 5, DDL: 5 },
    ],
  };
})();

// Typed + grouped bot_config (GET /admin/config → PUT /admin/config).
const MOCK_CONFIG = {
  groups: [
    { id: 'approval', title: 'Approval & review', items: [
      { key: 'approval_ro_default', label: 'Read-only default', type: 'str', description: 'What happens to an RO query with no matching grant: auto | review.' },
      { key: 'approval_rw_default', label: 'Read-write default', type: 'str', description: 'RW carries a review unless a bounded auto-approve grant matches: auto | review.' },
      { key: 'ddl_always_review', label: 'DDL always reviewed', type: 'bool', description: 'Schema changes can never be auto-approved — enforced server-side.' },
      { key: 'approval_timeout_min', label: 'Approval timeout (min)', type: 'int', description: 'Pending queries auto-expire this long after submission with no decision.' },
      { key: 'auto_approve_max_rows', label: 'Auto-approve row ceiling', type: 'int', description: 'Hard cap on rows any auto-approve grant may return, regardless of the grant.' },
    ] },
    { id: 'execution', title: 'Query execution', items: [
      { key: 'statement_timeout_sec', label: 'Statement timeout (sec)', type: 'int', description: 'Cancel any statement still running after this long.' },
      { key: 'max_rows_returned', label: 'Max rows returned', type: 'int', description: 'Upper bound on a result set before the grid truncates it.' },
      { key: 'default_page_size', label: 'Default page size', type: 'int', description: 'Rows fetched per page in the results grid.' },
      { key: 'export_row_cap', label: 'Export & copy cap', type: 'int', description: 'Ceiling on CSV / XLSX export and clipboard copy.' },
    ] },
    { id: 'pii', title: 'Data protection (PII)', items: [
      { key: 'pii_mask_on_return', label: 'Mask PII on return', type: 'bool', description: 'Detected PII columns are masked in results and exports.' },
      { key: 'pii_strip_from_export', label: 'Strip PII from exports', type: 'bool', description: 'Remove PII columns entirely from CSV / XLSX rather than masking them.' },
      { key: 'pii_detection', label: 'Detection sensitivity', type: 'str', description: 'How aggressively the classifier flags columns as PII: strict | balanced | relaxed.' },
    ] },
    { id: 'slack', title: 'Slack & notifications', items: [
      { key: 'slack_workspace', label: 'Workspace', type: 'str', description: 'Connected Slack workspace. Blank disables Slack entirely (web-only approvals).' },
      { key: 'slack_approval_channel', label: 'Approval channel', type: 'str', description: 'Channel where new requests are posted for DBA review.' },
      { key: 'slack_slash_command', label: 'Slash command', type: 'str', description: 'Command developers type to submit a query from Slack.' },
    ] },
    { id: 'security', title: 'Security & sessions', items: [
      { key: 'session_ttl_hours', label: 'Session lifetime (hours)', type: 'int', description: 'How long a signed-in session stays valid before re-auth.' },
      { key: 'require_sso', label: 'Require SSO', type: 'bool', description: 'Only allow sign-in through the corporate identity provider.' },
      { key: 'ip_allowlist', label: 'IP allowlist', type: 'str', description: 'Restrict access to these CIDRs / addresses. Blank allows any.' },
    ] },
    { id: 'retention', title: 'Retention', items: [
      { key: 'audit_retention_days', label: 'Audit log retention (days)', type: 'int', description: 'Admin audit trail is kept at least this long (immutable).' },
      { key: 'history_retention_days', label: 'Query history retention (days)', type: 'int', description: 'Per-developer run history older than this is purged.' },
      { key: 'results_ttl_hours', label: 'Result retention (hours)', type: 'int', description: 'How long a delivered result is kept before purge.' },
    ] },
    { id: 'web', title: 'Web app', items: [
      { key: 'web_auth_slack_enabled', label: 'Sign in with Slack', type: 'bool', description: 'Allow signing in to the web via Slack OIDC.' },
      { key: 'web_auth_local_enabled', label: 'Local accounts enabled', type: 'bool', description: 'Allow built-in username / password accounts (vanilla profile).' },
      { key: 'web_base_url', label: 'Web base URL', type: 'str', description: 'Public base URL of the web app.' },
      { key: 'web_cookie_secure', label: 'Secure cookies', type: 'bool', description: 'Set the Secure flag on session cookies.' },
      { key: 'web_display_timezone', label: 'Display timezone', type: 'tz', description: 'Timezone the admin UI formats timestamps in.' },
    ] },
  ],
  values: {
    approval_ro_default: 'auto', approval_rw_default: 'review', ddl_always_review: 'on',
    approval_timeout_min: '120', auto_approve_max_rows: '5000',
    statement_timeout_sec: '30', max_rows_returned: '100000', default_page_size: '500', export_row_cap: '5000',
    pii_mask_on_return: 'on', pii_strip_from_export: 'on', pii_detection: 'balanced',
    slack_workspace: 'example.slack.com', slack_approval_channel: '#dba-approvals', slack_slash_command: '/sql',
    session_ttl_hours: '12', require_sso: 'on', ip_allowlist: '',
    audit_retention_days: '365', history_retention_days: '90', results_ttl_hours: '72',
    web_auth_slack_enabled: 'on', web_auth_local_enabled: 'on', web_base_url: 'https://queryhub.internal',
    web_cookie_secure: 'on', web_display_timezone: 'Europe/Istanbul',
  },
};

// People sync (2026-12-01). A run this morning, one removal list that waits
// for a super-admin, and a short history. The switch and the decision change
// it in memory. The dry run adds one member and finds one deleted Slack account.
const MOCK_PSYNC = {
  enabled: true, switchedBy: null, switchedAt: null, configured: true, maxDisable: 3,
  lastRun: { at: isoAgo(1000 * 60 * 60 * 5), origin: 'people-api', pods: 12, people: 41, teamsAdded: 0,
    membersAdded: 1, leadChanges: 0, adopted: 0, removalsWaiting: 2, unresolved: 6,
    notes: ["team 'legacy-ops' has no pod in People. 1 of its 3 member(s) came from People and wait for approval to go."] },
  hold: { id: 4, firstHeldAt: isoAgo(1000 * 60 * 60 * 5), lastHeldAt: isoAgo(1000 * 60 * 60 * 5), cards: 1,
    removals: [
      { teamId: 31, team: 'payments', personId: 8, person: 'Kaan Yildirim', slackId: 'U0EXAMPLE008', wasLead: false, moveTo: ['backend'] },
      { teamId: 44, team: 'legacy-ops', personId: 6, person: 'Omar Kane', slackId: 'U0EXAMPLE006', wasLead: true, moveTo: [] },
    ] },
  history: [
    { id: 905, at: isoAgo(1000 * 60 * 60 * 5), action: 'people_sync_removals_held', actor: 'people_sync', details: { hold_id: 4, removals: 2 } },
    { id: 904, at: isoAgo(1000 * 60 * 60 * 5), action: 'people_sync_run', actor: 'people_sync', details: { members_added: 1, lead_changes: 0, removals_waiting: 2 } },
    { id: 870, at: isoAgo(1000 * 60 * 60 * 29), action: 'people_sync_run', actor: 'people_sync', details: { members_added: 0, lead_changes: 0, removals_waiting: 0 } },
    { id: 812, at: isoAgo(1000 * 60 * 60 * 30), action: 'people_sync_user_disabled', actor: 'people_sync', details: { person: 'Maya Andersen' } },
  ],
};

const ADMIN = {
  queue: MOCK_QUEUE.slice(), grants: MOCK_GRANTS.slice(), auto: MOCK_AUTO.slice(),
  scopes: MOCK_SCOPES.slice(), people: MOCK_PEOPLE.slice(), teams: MOCK_TEAMS.slice(),
  // Roles created on the Roles screen. Seeded EMPTY deliberately: the operator's
  // fleet has none either, so the first thing anyone opening the tab sees is the
  // empty state plus the mirrored admin rows — the state the screen was designed
  // for. Seeding a tidy scoped approver here would hide it.
  // One direct row since 2026-09-22: the round adds EDITING, and a screen whose
  // only direct rows are the empty state cannot show an edit. The empty state is
  // still reachable by revoking it.
  roles: [{ id: 'r_seed1', subject: 'clara.alvarez', name: 'Clara Alvarez', role: 'approver', scopeTeamId: 't_payments', scopeTeamName: 'payments',
    scopeTargetId: 'prod-main', scopeTargetName: 'prod-main', maxTier: 'RW', validUntil: null, reason: 'Payments team lead', source: 'direct' },
  { id: 'r_seed2', subject: 'selin.arda', name: 'Selin Arda', role: 'admin', level: 'jr_dba', powerUntil: isoIn(1000 * 86400 * 60),
    scopeTeamId: null, scopeTeamName: null, scopeTargetId: null, scopeTargetName: null, maxTier: 'DDL', validUntil: null, reason: null, source: 'direct' }],
  autoReqs: MOCK_AUTO_REQS.slice(), manualRuns: MOCK_MANUAL_RUNS.slice(), manualClosed: {},
  endpointReqs: MOCK_ENDPOINT_REQS.slice(), feedback: MOCK_FEEDBACK.slice(),
  audit: MOCK_AUDIT.slice(), config: JSON.parse(JSON.stringify(MOCK_CONFIG)),
  kill: { enabled: false, message: '', by: null, at: null },
  killHistory: [
    { startedAt: isoAgo(1000 * 86400 * 2), by: 'dana.kaur', message: 'Replica lag on prod-main. Incident INC-0042.',
      endedAt: isoAgo(1000 * 86400 * 2 - 1000 * 60 * 47), endedBy: 'dana.kaur', cancelledCount: 3 },
    { startedAt: isoAgo(1000 * 86400 * 9), by: 'U0EXAMPLE002', message: null,
      endedAt: isoAgo(1000 * 86400 * 9 - 1000 * 60 * 6), endedBy: 'dana.kaur', cancelledCount: 0 },
    { startedAt: isoAgo(1000 * 86400 * 40), by: 'dana.kaur', message: 'Credential rotation on reporting-mssql.',
      endedAt: isoAgo(1000 * 86400 * 40 - 1000 * 60 * 60 * 3), endedBy: null, cancelledCount: null },
  ],
  connections: null,   // built lazily from QH_CONNECTIONS (registry shape)
  mask: null,          // masking exemptions, built lazily by maskSeed()
};
// The fleet-wide masking switch (`pii_mask_on_return` in system config). When it
// is off every exemption on the screen is moot, and the screen has to say so
// rather than implying it is doing something. Read from config so flipping the
// setting in System configuration is visible here.
function maskingOn() { return (ADMIN.config.values || {}).pii_mask_on_return !== 'off'; }

// `enforced` is the fleet's `access_model_v2` switch (CODE brief 2026-09-07 §2).
// FALSE is today's truth: direct rows are recorded and reviewed but the old code
// path still reads the legacy admins table, so only the MIRRORED rows decide
// anything. Flip it to see the screen without the staging banner.
const MOCK_ROLES_ENFORCED = false;
const QH_ROLE_KEYS = ['approver', 'granter', 'importer', 'admin'];
// Display name for a principal that may be a requester, an admin-only id, or
// neither. Same three-source order the server resolves in, so a mirrored admin
// (`dba.*`, no requesters row) still reads as a person.
const MOCK_ADMIN_NAMES = { 'dba.amara': 'Amara Osei', 'dba.marco': 'Marco Young', 'oncall.eli': 'Eli Kovac' };
function mockRoleName(id) {
  const p = ADMIN.people.find(x => x.handle === id || x.id === id);
  if (p) return p.name;
  if (MOCK_ADMIN_NAMES[id]) return MOCK_ADMIN_NAMES[id];
  const dir = mockDirectory(id);
  return dir ? dir.name : id;
}
// Every super-admin in the admins table is a fleet-wide role the new model
// mirrors read-only. Derived on read rather than copied into ADMIN.roles: a
// stored copy could disagree with the table it claims to mirror.
function roleRegistry() {
  // Scope arrives as a nullable id PLUS an explicit boolean, and the screen reads
  // the boolean (CODE brief 2026-09-07 §3): a null id alone cannot be told apart
  // from a field the server forgot to fill, and on an authorization screen that
  // difference is the entire scope. `maxTier` is uppercase on the wire.
  const shape = (r) => {
    const p = ADMIN.people.find(x => x.handle === r.subject || x.id === r.subject);
    return { ...r,
      enabled: p ? p.enabled !== false : true,
      allTeams: !r.scopeTeamId, allTargets: !r.scopeTargetId, anyTier: !r.maxTier,
      maxTier: r.maxTier ? String(r.maxTier).toUpperCase() : null };
  };
  const mirrored = ADMIN.scopes.filter(s => s.role === 'super').map(s => ({
    id: 'mirror:' + s.id, subject: s.admin, name: mockRoleName(s.admin), role: 'admin',
    scopeTeamId: null, scopeTeamName: null, scopeTargetId: null, scopeTargetName: null,
    maxTier: null, validUntil: null, reason: 'super-admin in the admins table', source: 'mirrored',
  }));
  // Ordered `enabled DESC` server-side so a leaver falls to the bottom. Sorted
  // HERE and never in the view: a client-side re-sort is how the server's
  // ordering intent gets overwritten (2026-08-21 §5).
  return [...ADMIN.roles, ...mirrored].map(shape)
    .sort((a, b) => (a.enabled === b.enabled ? 0 : a.enabled ? -1 : 1));
}

// `requestId` is the REQUEST behind the entry (null for grants, scopes,
// auto-approve windows and the kill switch — they belong to no request); `id`
// stays the audit row's own id, which nobody outside the table sees.
const mockAudit = (event, target, kind, extra) => {
  ADMIN.audit = [{ id: mockId('aa'), time: isoNow(), actor: 'dba.amara', event, target: target || '', kind: kind || 'scope', requestId: null, ...(extra || {}) }, ...ADMIN.audit];
};

// The registry rows the admin Connections screen edits. Passwords are never
// returned by the real API — only {username, configured, placeholder} per tier.
const DEFAULT_PORT = { postgres: 5432, mssql: 1433, oracle: 1521, mysql: 3306, clickhouse: 9440, athena: 443 };
const mockEngineName = (e) => e === 'mssql' ? 'SQL Server 2022' : e === 'clickhouse' ? 'ClickHouse 24.8' : 'PostgreSQL 15';
const mockEngineVer = (e) => e === 'mssql' ? '16.0.4125' : e === 'clickhouse' ? '24.8.4.13' : '15.6';
// The lead of a mock team, by name: the first member, as the approvers below do.
function mockLeadsOf(teamId) {
  const team = ADMIN.teams.find(t => t.id === teamId);
  const person = team && team.members && ADMIN.people.find(p => p.handle === team.members[0]);
  return person ? [person.name] : [];
}
// A team as the owner endpoints send it. `syncedFrom` is there only when the
// caller passes it: an owner row has it, the `team` of an override does not.
function mockTeamRef(teamId, syncedFrom) {
  const t = ADMIN.teams.find(x => x.id === teamId) || { id: teamId, name: String(teamId) };
  const ref = { id: t.id, name: t.name, displayName: t.name, leads: mockLeadsOf(t.id) };
  return syncedFrom === undefined ? ref : { ...ref, syncedFrom };
}
// Owner teams and database overrides of one mock connection (2026-12-04), and
// the approver lines they give. The lead of a connection owner approves every
// database except the overrides. The lead of an override team approves only
// that database. A team with no lead gives no line.
function mockOwnerState(row) {
  const owners = row.owners || [];
  const databaseOwners = (row.databaseOwners || []).slice().sort((a, b) => a.database.localeCompare(b.database));
  const except = databaseOwners.map(o => o.database);
  const seen = {};
  const approvers = [];
  const add = (teamId, database, exceptDatabases) => {
    const name = mockLeadsOf(teamId)[0];
    const key = name + '|' + (database || '');
    if (!name || seen[key]) return;
    seen[key] = 1;
    approvers.push({ name, maxTier: 'RO', database: database || null, exceptDatabases });
  };
  if (row.enabled) {
    owners.forEach(o => add(o.id, null, except.slice()));
    databaseOwners.forEach(o => add(o.team.id, o.database, []));
  }
  return { owners, databaseOwners, approvers };
}
// The answer of an owner write: the new state and what changed. `before` is
// the approver list of mockOwnerState before the change.
function mockOwnerResult(row, before, extra) {
  const st = mockOwnerState(row);
  const sig = (list, n) => list.filter(a => a.name === n).map(a => (a.database || '*') + ':' + (a.exceptDatabases || []).join(',')).sort().join(' ');
  const was = [...new Set(before.map(a => a.name))];
  const now = [...new Set(st.approvers.map(a => a.name))];
  const noLead = (id) => !mockLeadsOf(id).length;
  const notes = st.owners.filter(o => noLead(o.id)).map(o => "'" + o.name + "' owns targets but has no lead in QueryHub. QueryHub skipped it.");
  const x = extra || {};
  return { ...st, changed: {
    approversAdded: now.filter(n => was.indexOf(n) < 0),
    approversRevoked: was.filter(n => now.indexOf(n) < 0),
    approversChanged: now.filter(n => was.indexOf(n) >= 0 && sig(before, n) !== sig(st.approvers, n)),
    maxTier: 'RO', notes, warnings: x.warnings || [], overridesRemoved: x.overridesRemoved || [] } };
}
function mockFleet() {
  if (ADMIN.fleet) return ADMIN.fleet;
  const D = (n) => new Date(Date.now() + n * 86400000).toISOString();
  const p = ADMIN.people[1] || ADMIN.people[0] || { handle: 'amara.osei', name: 'Amara Osei' };
  const t = ADMIN.teams[0] || { name: 'data-eng' };
  // One mirrored row (no Remove), and one grant with its auto-approve. The
  // server keeps those as two rows: the grant and the waiver.
  const oncall = { subjectType: 'team', subject: t.name, subjectName: t.name, tier: 'RO',
    reason: 'Fleet-wide read access for on-call analysis.', expiresAt: D(45), createdAt: D(-20), syncedFrom: null, enabled: true };
  ADMIN.fleet = [
    { id: 'fg_1', ...oncall, autoApprove: false },
    { id: 'fw_1', ...oncall, autoApprove: true },
    { id: 'fg_2', subjectType: 'user', subject: p.handle, subjectName: p.name, tier: 'RO', autoApprove: false,
      reason: 'Migrated from the old fleet-reader list.', expiresAt: null, createdAt: D(-90), syncedFrom: 'fleet_readers', enabled: true },
  ];
  return ADMIN.fleet;
}
function connRegistry() {
  if (ADMIN.connections) return ADMIN.connections;
  const engineOf = (c) => (window.qhEngineId ? window.qhEngineId(c.engine) : 'postgres');
  const built = (window.QH_CONNECTIONS || []).map(c => {
    const eid = engineOf(c);
    return {
      // MOCK: one retired target, kept in the fleet on purpose — its alias still
      // resolves for old saved queries and history, and the UI has to say it is
      // disabled rather than hide it.
      id: c.id, name: c.name, engine: c.engine, engineId: eid, env: c.env, enabled: c.id !== 'svc-prod-pricing',
      // Where the machine lives. One bag per connection; databases inherit it.
      tags: { ...(c.tags || {}) },
      host: c.id.replace(/[^a-z0-9-]/g, '-') + '.db.internal', port: DEFAULT_PORT[eid] || 5432,
      defaultDatabase: (c.databases[0] || {}).name || 'postgres', notes: '',
      // `grantEndsAt` is seeded for four states: soon, far, none and past.
      // Catalog totals per database (2026-11-25): the Databases grid under a row.
      // One database stays unsynced, so the grid shows that state too.
      databases: c.databases.map((d, i) => ({ id: d.id, name: d.name, tier: d.tier, grantEndsAt: mockGrantEnd(c.id + '/' + d.id),
        ...(i === 3 ? {} : { tables: 4 + (d.name.length * 7) % 41, rows: (d.name.length * 152731) % 9800000, bytes: (d.name.length * 48271903) % 6400000000, syncedAt: isoAgo(1000 * 60 * (40 + i * 7)) }) })),
      autoApproveRO: !!c.autoApproveRO,
      // Super-admin-only (CODE 2026-10-06 (c), migration 141): one connection on,
      // so the chip and the switch render in both states.
      superAdminOnly: c.id === 'svc-prod-billing',
      // AI assistant and MCP clients per connection (2026-11-20). One of each is
      // off, so the list tags and both switch states render.
      aiAllowed: c.id !== 'prod-replica',
      mcpAllowed: c.id !== 'reporting-mssql',
      // Owner teams (2026-12-04): no owner or one owner, and database overrides.
      // prod-main: an owner set by hand, two overrides, one of them to a team
      // with no lead. svc-prod-orders: a synced owner and a synced override on
      // a database that the catalog does not list. svc-prod-billing: a legacy
      // connection with two owner teams. Every other connection has no owner.
      owners: c.id === 'prod-main' ? [mockTeamRef('t_payments', null)]
        : c.id === 'svc-prod-orders' ? [mockTeamRef('t_backend', 'pod-sync')]
        : c.id === 'svc-prod-billing' ? [mockTeamRef('t_payments', null), mockTeamRef('t_compliance', null)]
        : [],
      databaseOwners: c.id === 'prod-main'
        ? [{ database: 'analytics', team: mockTeamRef('t_dataeng'), syncedFrom: null }, { database: 'users', team: mockTeamRef('t_growth'), syncedFrom: null }]
        : c.id === 'svc-prod-orders' ? [{ database: 'orders_archive', team: mockTeamRef('t_compliance'), syncedFrom: 'pod-sync' }]
        : [],
      credentials: {
        ro: { username: 'qh_ro', configured: true, placeholder: false },
        rw: { username: 'qh_rw', configured: c.env !== 'production' || c.id === 'prod-main', placeholder: false },
        ddl: { username: 'qh_ddl', configured: c.id === 'staging' || c.id === 'prod-main', placeholder: c.id === 'prod-main' },
      },
    };
  });
  // Disabled targets arrive LAST, as the server sends them (`enabled DESC,
  // alias` — CODE brief 2026-08-20 §5). Mocking the tidy alphabetical order is
  // exactly what would let a client-side re-sort look right here and undo the
  // server's ordering in production, so the retired target sits at the end.
  // Read replicas (CODE 2026-09-23 (e)): rows of the registry with `replicaOf`
  // = the primary's name. No credential of their own — they run on the
  // primary's login — and `enabled` means "in rotation". One in, one out, so
  // both states render.
  const rep = (p, suffix, on) => { const b = built.find(x => x.id === p); if (!b) return null;
    return { ...b, id: p + '-' + suffix, name: p + '-' + suffix, replicaOf: b.name, enabled: on,
      host: p + '-' + suffix + '.db.internal', notes: '', databases: b.databases.map(x => ({ ...x })),
      credentials: { ro: { username: '', configured: false, placeholder: false }, rw: { username: '', configured: false, placeholder: false }, ddl: { username: '', configured: false, placeholder: false } } }; };
  // Runs on (CODE 2026-09-28): prod-main has ONE replica in rotation and
  // svc-prod-billing has TWO — one caught up, one past the lag limit — so the
  // menu renders the single-replica case, the pick-which case and a sick row.
  const all = built.map(c => ({ ...c, replicaOf: null })).concat([rep('prod-main', 'r1', true), rep('reporting-mssql', 'r1', false),
    rep('svc-prod-billing', 'r1', true), rep('svc-prod-billing', 'r2', true)].filter(Boolean));
  ADMIN.connections = all.filter(c => c.enabled !== false).concat(all.filter(c => c.enabled === false));
  return ADMIN.connections;
}

// Replicas a query can be sent to: in rotation, and only on Postgres — the
// same filter GET /connections applies before it lists `replicas`.
function mockReplicasOf(connId) {
  const reg = connRegistry();
  const p = reg.find(c => c.id === connId && !c.replicaOf);
  if (!p || p.engineId !== 'postgres') return [];
  return reg.filter(c => c.replicaOf === p.name && c.enabled !== false);
}
// GET /connections/{id}/replicas health, as the server caches it (~15 s).
const MOCK_REPLICA_HEALTH = {
  'prod-main-r1': { healthy: true, lagSeconds: 0.4, reason: null },
  'svc-prod-billing-r1': { healthy: true, lagSeconds: 0, reason: null },
  'svc-prod-billing-r2': { healthy: false, lagSeconds: 12.0, reason: '12s behind (limit 10s)' },
};
const mockReplicaHealth = (id) => MOCK_REPLICA_HEALTH[id] || { healthy: true, lagSeconds: null, reason: null };

// ---------- MOCK: the audit trail (design 2026-09-09 (c)) ----------
// Round (b) assumed action names were namespaced (`<area>.<object>.<verb>`) and
// derived both dimensions by splitting on the dot. CODE measured it: THEY ARE
// NOT. Every name below is a real one from the live trail, and classification
// works the way CODE's answer to Q2 describes — an ordered pattern table read by
// one function, first match wins, unmapped names falling through to
// `unclassified` by construction.
//
// The demonstration the round needs is not a big number of action types: it is
// that NINE patterns classify all 57 real names, so the next hundred need no new
// pattern. A per-action list is what failed; this is what replaces it.
const QH_AUD_PATTERNS = [
  // Most specific first. Protection before usage before access, because
  // `result_unmasked` and `effective_access_viewed` both contain words the
  // later patterns would claim.
  [/^pii_|^result_unmasked$|^result_(export|download)/, 'protection'],
  [/^slack_sql_opened$|_viewed$/, 'usage'],
  // `query_run_on_forced` (CODE 2026-09-28 §5) is an execution fact, not data
  // protection — named here because no suffix rule below would claim it.
  [/^execution_|^query_run_on_forced$|^(submitted|started|completed|failed)$|_(submitted|started|completed|failed)$/, 'requests'],
  [/^(approved|rejected|auto_approved|changes_requested|escalated|withdrawn|bundle_approved)/, 'requests'],
  [/^(grant|role|admin|team|user|whitelist|auto_approve)/, 'access'],
  [/^(target|connection|schema|migration|credential|database_owner)/, 'connections'],
  [/^(security_)?config|^row_limit|^kill_switch/, 'config'],
];
const QH_AUD_VERBS = [
  [/_(added|granted|registered|enabled|whitelisted|onboarded)$|_add$/, 'added'],
  [/_(revoked|removed|deleted|disabled|offboarded|exempted)$|^withdrawn$/, 'removed'],
  [/_(updated|changed|synced|set|rotated|refreshed|resealed|migrated_cloud)$|^config_change$/, 'changed'],
  [/^result_unmasked$|^result_(export|download)|_viewed$/, 'read'],
  [/^(approved|rejected|auto_approved|changes_requested|escalated|bundle_approved)/, 'decided'],
  // NEW in (c). `execution_runaway_stopped` and `execution_orphaned` were
  // neither configuration nor structure — nothing in the (b) set was about
  // *something happened during a run*. It also gives the hidden lifecycle slice
  // a name in the vocabulary: including it fills an effect that already exists
  // rather than distorting the other five.
  [/^execution_|^(submitted|started|completed|failed)$|_(submitted|started|completed|failed)$/, 'ran'],
];
function audClassify(action) {
  const n = String(action);
  const cat = QH_AUD_PATTERNS.find(p => p[0].test(n));
  const vb = QH_AUD_VERBS.find(p => p[0].test(n));
  return { category: cat ? cat[1] : 'unclassified', effect: vb ? vb[1] : 'other', classified: !!cat };
}
// Weights are CODE's measured per-kind totals (round (c) §1.1–1.3), exactly:
// requests 6,044 · usage 1,224 · protection 444 · access 373 · connections 94 ·
// config 93 · unclassified 15 = 8,287 visible.
const QH_AUD_TYPES = (() => {
  const t = (action, label, weight, actorKind) => ({ action, label, weight, actorKind, ...audClassify(action) });
  return [
    // Requests — 78% of it is the auto-approver, which is the round's biggest finding.
    t('auto_approved', 'Auto-approved query', 4468, 'auto'),
    t('auto_approved_fingerprint', 'Auto-approved · query fingerprint match', 175, 'auto'),
    t('approved', 'Approved query', 1180, 'person'),
    t('changes_requested', 'Requested changes', 88, 'person'),
    t('rejected', 'Rejected query', 53, 'person'),
    t('withdrawn', 'Withdrew own request', 34, 'person'),
    t('escalated', 'Escalated to DDL review', 32, 'person'),
    t('bundle_approved', 'Approved bundle', 5, 'person'),
    t('execution_runaway_stopped', 'Stopped a runaway query', 5, 'job'),
    t('execution_orphaned', 'Execution orphaned', 4, 'job'),
    // Usage — 1,178 of these are one action: somebody opened the /sql modal.
    t('slack_sql_opened', 'Opened the /sql modal', 1178, 'person'),
    t('effective_access_viewed', 'Viewed someone’s effective access', 46, 'person'),
    // Data protection — the larger half of the old Access bucket. One event
    // under five names is deliberately kept as five names: collapsing them in
    // the mock would hide the exact problem the screen has to survive.
    t('pii_masking_exempted', 'Masking switched off', 276, 'job'),
    t('result_exported', 'Exported result set', 145, 'person'),
    t('pii_exemption_added', 'Added masking exemption', 13, 'person'),
    t('pii_rule_updated', 'Changed a PII name rule', 4, 'person'),
    t('pii_masking_exemption_added', 'Added masking exemption', 2, 'person'),
    // Two rows on the whole trail — and that is the argument FOR the effect
    // dimension, not against it: nobody could ask this question before.
    t('result_unmasked', 'Viewed unmasked personal data', 2, 'person'),
    t('pii_exemption_changed', 'Changed masking exemption', 1, 'person'),
    t('pii_pattern_add', 'Added a PII pattern', 1, 'person'),
    // Access — what is left once usage is removed is small and all authority.
    t('grant_added', 'Granted access', 120, 'person'),
    t('whitelisted', 'Whitelisted person', 61, 'person'),
    t('grant_revoked', 'Revoked grant', 58, 'person'),
    t('admin_scope_updated', 'Updated admin scope', 44, 'person'),
    t('auto_approve_granted', 'Created auto-approve grant', 24, 'person'),
    t('role_added', 'Added role', 18, 'person'),
    t('team_updated', 'Updated team', 16, 'person'),
    t('admin_added', 'Added admin', 12, 'person'),
    t('role_revoked', 'Revoked role', 7, 'person'),
    t('team_approvers_synced', 'Synced team approvers', 5, 'job'),
    // One owner team per connection and database overrides (2026-12-04).
    t('target_owner_set', 'Set connection owner', 3, 'person'),
    t('database_owner_set', 'Set database owner', 2, 'person'),
    t('database_owner_removed', 'Removed database owner', 1, 'person'),
    t('user_onboarded', 'Onboarded user', 4, 'person'),
    t('user_offboarded', 'Offboarded user', 4, 'person'),
    // Connections.
    t('target_disabled', 'Disabled connection', 38, 'person'),
    t('credential_rotated', 'Rotated credentials', 11, 'person'),
    t('schema_refreshed', 'Refreshed schema snapshot', 11, 'job'),
    t('target_enabled', 'Enabled connection', 7, 'person'),
    t('target_registered', 'Registered connection', 7, 'person'),
    t('target_migrated_cloud', 'Migrated target to cloud', 5, 'job'),
    t('target_credential_set', 'Set target credential', 4, 'person'),
    t('connection_updated', 'Updated connection', 3, 'person'),
    t('migration_resealed', 'Resealed migration', 3, 'job'),
    t('target_deleted', 'Deleted connection', 3, 'person'),
    t('target_test', 'Tested connection', 2, 'person'),
    // Configuration. `config_changed` and `config_change` are the same event
    // under two names — kept as two, because it is the clearest illustration of
    // why a per-action chip list cannot hold.
    t('security_config_changed', 'Changed a security setting', 68, 'job'),
    t('config_changed', 'Changed a setting', 8, 'person'),
    t('config_change', 'Changed a setting', 6, 'person'),
    t('kill_switch_engaged', 'Engaged kill switch', 4, 'person'),
    t('kill_switch_released', 'Released kill switch', 4, 'person'),
    t('row_limit_override_set', 'Set a row-limit override', 3, 'person'),
    // Unclassified — 15 rows the pattern table deliberately does not claim.
    // Its job is to be visible and embarrassing, not to be absorbed.
    t('pod_rebalance_executed', null, 4, 'job'),
    t('digest_sent', null, 3, 'job'),
    t('quota_recalculated', null, 3, 'job'),
    t('legacy_import_finished', null, 2, 'job'),
    t('slackapp_token_refreshed', null, 2, 'job'),
    t('index_advisor_ran', null, 1, 'job'),
  ];
})();
// Deterministic, so the trail does not reshuffle under the operator between
// reloads — an audit screen whose rows move is one nobody trusts.
function audRand(seed) { let s = seed >>> 0; return () => ((s = (s * 1664525 + 1013904223) >>> 0) / 4294967296); }
// THREE actor kinds, because 61% of the trail is machine activity and rendering
// a person for a machine action states something untrue. `via` names the
// authority a machine acted under — the honest answer to "who approved this"
// when the answer is "nobody looked".
const QH_AUD_PEOPLE = [
  { handle: 'dba.amara', name: 'Amara Osei' }, { handle: 'dba.marco', name: 'Marco Young' },
  { handle: 'dana.kaur', name: 'Dana Kaur' }, { handle: 'clara.alvarez', name: 'Clara Alvarez' },
  { handle: 'elena.silva', name: 'Elena Silva' }, { handle: 'ben.donnelly', name: 'Ben Donnelly' },
  // Bare ids are resolved to names where a name exists, so what is left is a
  // principal nobody ever named. Rare, and it must never render blank.
  { handle: 'U07QK4T2X', name: null },
];
const QH_AUD_JOBS = ['svc-migrator', 'pii-backfill', 'schema-crawler', 'security-baseline'];
// A requester is a principal id and, usually, a name. `request.requester` is
// the NAME and is null when none was recorded — never the string "—", which is
// what it used to be and what made this column impossible to fall back from;
// `request.requesterId` carries the raw principal id beside it. One seed has no
// name, because the fallback only exists on screen if a row exercises it.
const QH_AUD_REQUESTERS = [
  { handle: 'elena.silva', name: 'Elena Silva' },
  { handle: 'chen.yu', name: 'Chen Yu' },
  { handle: 'ben.donnelly', name: 'Ben Donnelly' },
  { handle: 'sam.archer', name: 'Sam Archer' },
  { handle: 'omar.kane', name: 'Omar Kane' },
  { handle: 'maya.andersen', name: 'Maya Andersen' },
  { handle: 'U08RQ2M4V', name: null },
];
// Payload sizes, measured (§1.6): average 60 characters, 25 rows over 400, the
// longest visible 1,086 — and 9,882 in the hidden slice. All four are seeded,
// because the rail has to be judged against the extremes, not the average.
const AUD_LONG = 'Raised after the weekly reconciliation job timed out four times in a row. On that connection, p95 of successful runs is 41s and p99 is 96s. So 120s clears both with headroom. The previous 30s dates from 2024, when nothing on this fleet ran longer than a lookup. A revert is safe. Only that job depends on the higher limit, and the job is idempotent. The payments team checked it before the change. No downstream consumer reads the intermediate table while the job holds it. The change went to prod-main first. We watched it for an hour before the rest of the fleet got it. The statement timeout on every replica stays at 30s on purpose. A runaway analytical query must not hold a replica for two minutes. The reconciliation job is the only consumer that ever needed more than thirty seconds. It runs once a week at 03:00, on a connection that nothing else reads at that hour. So interactive traffic never meets the wider limit. The DBA on call reviewed this. The record is here and not in the ticket, because the ticket closes long before anybody asks about this number.';
function audDetail(ty, rnd, ctx) {
  const a = ty.action;
  if (/^(security_)?config|^row_limit/.test(a)) {
    const k = ['statement_timeout_ms', 'max_rows_returned', 'pii_mask_on_return', 'approval_reminder_minutes', 'export_row_cap'][Math.floor(rnd() * 5)];
    const o = { setting: k, from: String(Math.floor(rnd() * 30000)), to: String(Math.floor(rnd() * 30000)), scope: 'fleet-wide' };
    // ~25 of the 93 config rows carry the paragraph, which is CODE's measured
    // count of payloads over 400 characters.
    if (rnd() > 0.73) o.note = AUD_LONG;
    return o;
  }
  if (/^pii_/.test(a)) return { scope: 'column', strength: rnd() > 0.7 ? 'full' : 'soft', survivesJoin: rnd() > 0.6,
    column: ctx.conn + '/' + ctx.db + '.users.address',
    reason: 'Holds the counterparty wallet address, not a postal one. 42 of 51 queries in March joined customers, so it survives joins.' };
  if (a === 'result_unmasked') return { requestId: ctx.reqId, columns: ['email', 'tckn'], rowsRevealed: Math.floor(rnd() * 200) + 1, justification: 'Compliance case #4471' };
  if (/^result_export/.test(a)) return { format: rnd() > 0.5 ? 'xlsx' : 'csv', rows: Math.floor(rnd() * 5000), maskedColumns: Math.floor(rnd() * 4) };
  if (a === 'slack_sql_opened') return { channel: ['#data-requests', '#backend', '#compliance'][Math.floor(rnd() * 3)] };
  if (a === 'effective_access_viewed') return { subject: ctx.requester };
  // Approvals are tested BEFORE the access branch: `auto_approved` starts with
  // "auto_" and the access pattern would claim it, giving 4,643 approval rows a
  // GRANT payload — an `expiresAt` on an approval, and a `databases` naming a
  // different target from the request block in the same panel. Two thirds of the
  // default view, on the one panel this round exists to get right.
  if (/^(approved|rejected|auto_approved|changes_requested|escalated|withdrawn|bundle)/.test(a)) return { tier: ctx.tier, statements: 1 + Math.floor(rnd() * 3), piiColumns: rnd() > 0.7 ? ['email'] : [] };
  if (/^(grant|role|admin|auto_approve_granted|whitelist)/.test(a)) return { subject: ctx.requester, tier: ctx.tier, databases: [ctx.db], expiresAt: rnd() > 0.7 ? isoIn(1000 * 86400 * 30) : null };
  if (/^(target|connection|credential)/.test(a)) return { connection: ctx.conn, host: ctx.conn + '.db.example.internal:5432' };
  if (/^(schema|migration)/.test(a)) return { connection: ctx.conn, tables: Math.floor(rnd() * 400), durationMs: Math.floor(rnd() * 90000) };
  if (/^kill_switch/.test(a)) return { scope: 'fleet-wide', message: 'Payments incident — holding all writes until the gateway is confirmed healthy.' };
  if (/^execution_/.test(a)) return { requestId: ctx.reqId, stoppedAfterMs: Math.floor(rnd() * 600000) + 60000, reason: 'Exceeded the statement timeout and held a lock on payouts.' };
  if (/^team_/.test(a)) return { team: ['data-eng', 'backend', 'compliance'][Math.floor(rnd() * 3)], members: Math.floor(rnd() * 12) + 1 };
  // 60 visible rows carry no payload at all.
  return rnd() > 0.5 ? {} : { note: 'No structured payload was recorded for this action type.' };
}
// Actions that say a request did not finish. The server derives `outcome` from
// the same list (mapping.AUDIT_FAILED); the mock has to agree or the Failed chip
// would count something the real screen never shows.
const AUD_FAILED_ACTIONS = ['failed', 'failed_manually', 'execution_orphaned', 'execution_runaway_stopped'];
const AUD_ERRORS = ['Permission denied for sequence orders_id_seq',
  'Permission denied for table payouts',
  'canceling statement due to statement timeout',
  'column "kyc_state" does not exist',
  'Could not connect to the target: the host did not answer in 10 seconds'];
const MOCK_AUDIT_TRAIL = (() => {
  const rnd = audRand(20260909);
  const conns = ['prod-main', 'prod-replica', 'reporting-mssql', 'svc-prod-billing', 'staging', 'svc-prod-orders'];
  const dbs = ['payments', 'users', 'analytics', 'billing_service', 'app_stg', 'orders_service'];
  const tiers = ['RO', 'RO', 'RO', 'RW', 'RW', 'DDL'];
  const sqls = ["SELECT id, email, kyc_status FROM users WHERE kyc_status = $1 LIMIT 200;",
    "UPDATE payouts SET status = 'retry' WHERE status = 'failed' AND created_at::date = current_date;",
    "ALTER TABLE events ADD COLUMN device_fingerprint text;",
    "DELETE FROM invoices WHERE status = 'draft' AND created_at < now() - interval '90 days';"];
  const pool = [];
  QH_AUD_TYPES.forEach(ty => { for (let i = 0; i < ty.weight; i++) pool.push(ty); });
  const rows = pool.map((ty, i) => {
    // Actor kind is a property of the action type, not a coin flip: an approval
    // is either the auto-approver's or a person's, and 78% of Requests is the
    // auto-approver. A few job rows land on person-typed admin actions.
    let kind = ty.actorKind;
    if (kind === 'person' && /^(pii_|security_)/.test(ty.action) && rnd() > 0.7) kind = 'job';
    const p = QH_AUD_PEOPLE[Math.floor(rnd() * QH_AUD_PEOPLE.length)];
    const conn = conns[Math.floor(rnd() * conns.length)], db = dbs[Math.floor(rnd() * dbs.length)];
    const tier = tiers[Math.floor(rnd() * tiers.length)];
    const rq = QH_AUD_REQUESTERS[Math.floor(rnd() * QH_AUD_REQUESTERS.length)];
    const requester = rq.handle;
    const reqId = String(1200 + Math.floor(rnd() * 800));
    const actor = kind === 'auto'
      ? { kind: 'auto', handle: 'auto-approver', name: null,
          via: ty.action === 'auto_approved_fingerprint'
            ? 'query fingerprint matched an earlier approval'
            : 'auto-approve window · ' + requester + ' → ' + conn + ' ' + tier }
      : kind === 'job'
        ? { kind: 'job', handle: QH_AUD_JOBS[Math.floor(rnd() * QH_AUD_JOBS.length)], name: null, via: null }
        : { kind: 'person', handle: p.handle, name: p.name, via: null };
    // 77% of rows attach to a request (§1.5 — the (b) brief had this the wrong
    // way round). Usage, connections and config rows are the 23% that do not.
    const bound = ty.category === 'requests' || ty.category === 'protection'
      || (ty.category === 'access' && rnd() > 0.72);
    const ctx = { conn, db, tier, requester, reqId };
    const failed = AUD_FAILED_ACTIONS.includes(ty.action);
    const err = failed ? AUD_ERRORS[Math.floor(rnd() * AUD_ERRORS.length)] : null;
    return { id: 'aa_' + (i + 1),
      time: isoAgo(Math.floor(rnd() * 1000 * 86400 * 92) + 1000 * 60 * 3),
      actor, action: ty.action, actionLabel: ty.label, category: ty.category, effect: ty.effect,
      classified: ty.classified,
      target: ty.category === 'requests' ? requester + ' · ' + conn + '/' + db
        : ty.category === 'config' ? 'fleet-wide'
          : ty.category === 'connections' ? conn
            : ty.category === 'protection' ? conn + '/' + db + '.users.address'
              : ty.category === 'usage' ? (actor.name || actor.handle)
                : requester + ' → ' + conn,
      detail: failed ? { ...audDetail(ty, rnd, ctx), error: err } : audDetail(ty, rnd, ctx),
      outcome: failed ? 'failed' : null,
      request: bound ? { id: reqId, requester: rq.name, requesterId: rq.handle, connection: conn, database: db, tier,
        status: failed ? 'failed' : 'completed', error: err,
        rows: Math.floor(rnd() * 4000), durationMs: Math.floor(rnd() * 12000) + 60,
        ...audChan(reqId), ...audDecision(reqId),
        sql: sqls[Math.floor(rnd() * sqls.length)] } : null,
      slice: null };
  });
  // The hidden slice: 17,773 rows, 9 action types, 2.1x the visible trail. Kept
  // lean because "include them" triples the list and the screen has to render
  // that without the mock becoming the bottleneck.
  // The door a request came through, and its decision facts, as the endpoint
  // sends them (`origin`, `channel`, `submittedAt`, `decidedAt`, `decidedBy`,
  // `decidedById`, `decisionNote`). Derived from the request id, so the seeded
  // random sequence of the rows around it does not move.
  function audChan(id) {
    const o = ['slack', 'web', 'web', 'idp', 'mcp'][Number(id) % 5];
    return { origin: o, channel: { slack: 'Slack', web: 'Web', idp: 'IdP', mcp: 'MCP' }[o] };
  }
  function audDecision(id) {
    const n = Number(id);
    const decided = n % 3 !== 0;
    return { submittedAt: null, decidedAt: null,
      decidedBy: decided ? 'Aylin Ozturk' : null, decidedById: decided ? 'dba.amara' : null,
      decisionNote: decided && n % 7 === 0 ? 'Checked the plan, fine to run.' : null };
  }
  const life = [];
  const LIFE = [['submitted', 4600], ['started', 4600], ['completed', 4290], ['failed', 396],
    ['import_submitted', 1300], ['import_completed', 1240], ['schedule_started', 700],
    ['schedule_completed', 640], ['schedule_failed', 7]];
  LIFE.forEach(([a, n]) => {
    for (let i = 0; i < n; i++) {
      const conn = conns[Math.floor(rnd() * conns.length)], db = dbs[Math.floor(rnd() * dbs.length)];
      const rq = QH_AUD_REQUESTERS[Math.floor(rnd() * QH_AUD_REQUESTERS.length)];
      const requester = rq.handle;
      const cl = audClassify(a);
      life.push({ id: 'al_' + a + '_' + i, time: isoAgo(Math.floor(rnd() * 1000 * 86400 * 92) + 1000 * 60 * 3),
        actor: { kind: 'person', handle: requester, name: null, via: null }, action: a,
        actionLabel: 'Request ' + a.replace(/_/g, ' '), category: cl.category, effect: cl.effect,
        classified: cl.classified, target: requester + ' · ' + conn + '/' + db,
        outcome: a === 'failed' ? 'failed' : null,
        // The 9,882-character payload lives here, on exactly one row: if the
        // include control ever exposes this slice the rail has to survive it.
        detail: (a === 'failed' && i === 0)
          ? { stage: a, requestId: '1741', error: AUD_LONG.repeat(14).slice(0, 9882) }
          : { stage: a },
        request: (() => {
          const id = String(1200 + Math.floor(rnd() * 800));
          return { id, requester: rq.name, requesterId: rq.handle, connection: conn, database: db,
            tier: tiers[Math.floor(rnd() * tiers.length)], rows: null, durationMs: null, sql: sqls[0],
            status: a === 'failed' ? 'failed' : null,
            error: a === 'failed' ? AUD_ERRORS[Math.floor(rnd() * AUD_ERRORS.length)] : null,
            ...audChan(id), ...audDecision(id) };
        })(),
        // `failed` is shown by default now; the rest of the lifecycle stays hidden.
        slice: a === 'failed' ? null : 'lifecycle' });
    }
  });
  return rows.concat(life).sort((a, b) => (a.time < b.time ? 1 : -1));
})();
// The two declared exclusions. A LIST, not two sentences: a third one will
// arrive, and the scope line has to stay honest without growing a paragraph.
// `usage` is a real kind when included — an auditor never arrives asking about
// it, but "what was this person doing around the incident" is a real question
// and a kind that cannot be switched on cannot answer it.
const QH_AUD_SLICES = [
  { id: 'lifecycle', label: 'per-request lifecycle', sub: 'the queue and history screens show these request by request',
    match: (r) => r.slice === 'lifecycle' },
  { id: 'usage', label: 'product usage', sub: 'somebody opened a screen — no authority changed',
    category: 'usage', match: (r) => r.category === 'usage' },
];
function audSearch(p) {
  const o = p || {};
  const term = String(o.q || '').trim().toLowerCase();
  const cats = o.categories && o.categories.length ? o.categories : null;
  const effs = o.effects && o.effects.length ? o.effects : null;
  const actors = o.actorKinds && o.actorKinds.length ? o.actorKinds : null;
  const outs = o.outcomes && o.outcomes.length ? o.outcomes : null;
  const include = o.include || [];
  const from = o.from ? Date.parse(o.from) : null;
  const to = o.to ? Date.parse(o.to) : null;
  const hidden = QH_AUD_SLICES.filter(s => !include.includes(s.id));
  const base = MOCK_AUDIT_TRAIL.filter(r => !hidden.some(s => s.match(r)));
  const hay = (r) => [r.actor.handle, r.actor.name, r.actor.via, r.action, r.actionLabel, r.target,
    r.request && r.request.requester, r.request && r.request.requesterId,
    r.request && r.request.database, r.request && r.request.connection,
    r.request && r.request.sql, r.request && r.request.id, JSON.stringify(r.detail)]
    .filter(Boolean).join(' ').toLowerCase();
  const searched = term ? base.filter(r => hay(r).includes(term)) : base;
  // The column filters of the standard table (2026-12-02). Each one reads what
  // its column shows, as the server's _AUDIT_COL_SQL does.
  const cols = o.cols || {};
  const has = (v, t) => String(v == null ? '' : v).toLowerCase().includes(t);
  const colTest = {
    action: (r, t) => has(r.action, t) || has(r.action.replace(/_/g, ' '), t),
    target: (r, t) => !!r.request && has(r.request.connection + '/' + r.request.database, t),
    details: (r, t) => has(JSON.stringify(r.detail), t) || (!!r.request && (has(r.request.sql, t) || has(r.request.error, t))),
    who: (r, t) => (r.request
      ? has(r.request.requester, t) || has(r.request.requesterId, t)
      : has(r.actor.name, t) || has(r.actor.handle, t) || (r.actor.kind === 'auto' && has('auto-approver', t))),
    request: (r, t) => !!r.request && has(r.request.id, t),
  };
  const colOn = Object.keys(colTest).filter(k => String(cols[k] || '').trim());
  const timed = searched.filter(r => {
    const t = Date.parse(r.time);
    return (from == null || t >= from) && (to == null || t <= to)
      && colOn.every(k => colTest[k](r, String(cols[k]).trim().replace(k === 'request' ? /^#/ : /^$/, '').toLowerCase()));
  });
  // Facets are counted BEFORE the kind/effect/actor filter, so every chip can
  // state the count it would produce.
  const facets = { categories: {}, effects: {}, actorKinds: {}, outcomes: { failed: 0 } };
  timed.forEach(r => {
    if (r.outcome === 'failed') facets.outcomes.failed += 1;
    facets.categories[r.category] = (facets.categories[r.category] || 0) + 1;
    facets.effects[r.effect] = (facets.effects[r.effect] || 0) + 1;
    facets.actorKinds[r.actor.kind] = (facets.actorKinds[r.actor.kind] || 0) + 1;
  });
  const acts = o.actions && o.actions.length ? o.actions : null;
  const chips = timed.filter(r => (!cats || cats.includes(r.category))
    && (!effs || effs.includes(r.effect)) && (!actors || actors.includes(r.actor.kind))
    && (!outs || (outs.includes('failed') && r.outcome === 'failed')));
  // The Action column's value list: the other chips apply, the picked actions do not.
  const actN = {};
  chips.forEach(r => { actN[r.action] = (actN[r.action] || 0) + 1; });
  facets.actions = Object.keys(actN).map(a => ({ action: a, label: (MOCK_AUDIT_TRAIL.find(r => r.action === a) || {}).actionLabel || a, n: actN[a] }))
    .sort((a, b) => a.label.toLowerCase() < b.label.toLowerCase() ? -1 : 1);
  const picked = acts ? chips.filter(r => acts.includes(r.action)) : chips;
  // The sort. Time pages by cursor, any other column by offset, as the server does.
  const sortKey = o.sort || 'time', dir = o.dir === 'asc' ? 1 : -1;
  const KIND_ORDER = ['requests', 'protection', 'access', 'connections', 'config', 'usage', 'unclassified'];
  const keyOf = {
    time: r => Date.parse(r.time), kind: r => KIND_ORDER.indexOf(r.category), action: r => r.action,
    target: r => (r.request ? (r.request.connection + '/' + r.request.database).toLowerCase() : null),
    who: r => String(r.request ? (r.request.requester || r.request.requesterId || '') : (r.actor.kind === 'auto' ? 'auto-approver' : (r.actor.name || r.actor.handle || ''))).toLowerCase() || null,
    request: r => (r.request ? Number(r.request.id) : null),
  }[sortKey] || (r => Date.parse(r.time));
  const rows = picked.slice().sort((a, b) => {
    const x = keyOf(a), y = keyOf(b);
    if (x == null || y == null) return x == null && y == null ? 0 : (x == null ? 1 : -1);
    return (x < y ? -1 : x > y ? 1 : 0) * dir || (a.time < b.time ? 1 : -1);
  });
  const keyset = sortKey === 'time';
  const off = keyset ? (o.cursor ? Number(o.cursor) : 0) : (Number(o.offset) || 0);
  const limit = Math.min(Number(o.limit) || 60, 300);
  const seen = {};
  base.forEach(r => { seen[r.action] = r.classified; });
  const names = Object.keys(seen);
  return {
    rows: rows.slice(off, off + limit),
    cursor: keyset && off + limit < rows.length ? String(off + limit) : null,
    nextOffset: !keyset && off + limit < rows.length ? off + limit : null,
    sort: { key: sortKey, dir: dir === 1 ? 'asc' : 'desc' },
    matched: rows.length,
    searchTotal: timed.length,
    total: base.length,                       // what the screen can see right now
    grandTotal: MOCK_AUDIT_TRAIL.length,      // what the table holds
    facets,
    actionTypes: { total: names.length, unclassified: names.filter(n => !seen[n]).length },
    // Each exclusion states what INCLUDING it would add, so "show everything"
    // cannot be mistaken for a few more rows when it triples the list.
    exclusions: QH_AUD_SLICES.map(s => ({ id: s.id, label: s.label, sub: s.sub,
      // The kind this slice IS, when it is one. Lets the screen connect the two
      // controls instead of showing a kind chip reading 0 next to an exclusion
      // saying +1,224 — two true numbers that read as a contradiction.
      category: s.category || null,
      included: include.includes(s.id),
      rows: MOCK_AUDIT_TRAIL.filter(r => s.match(r)).length })),
  };
}

// ---------- MOCK: masking exemptions (design 2026-09-09) ----------
// Masking decides two ways and both over-reach: NAME rules ("a column called
// `address` holds a postal address") and six VALUE detectors reading the cell
// content. An exemption is the operator's correction. All 30 that exist today
// were typed into psql by hand, which is what the screen replaces.
//
// Field names are the ones asked of CODE (DESIGN_TO_CODE_BRIEF § 2026-09-09) —
// invented here so the prototype has something to render, and named for what
// they mean rather than for how the resolver stores them:
//   scope        'column' | 'schema' | 'database' | 'server' — a ladder
//   strength     'soft' (stop matching the NAME, keep reading values) | 'full'
//   survivesJoin does it hold when the query joins a still-masked table
//   audience     'everyone' | 'super'
// `scope` is sent EXPLICITLY rather than inferred from which of table/column is
// null: the difference between "one column" and "this whole server" must not be
// a blank field, on the read side either (2026-09-07 §3, same lesson).
const MASK_DETECTORS = ['email', 'IBAN', 'card number', 'TCKN', 'VKN', 'passport'];
// Tables the story needs that the sample fleet does not have. They are folded
// into the catalog so the picker can reach them — an exemption pointing at a
// table the catalog does not know is the `missing` state, and it must be a
// state we CHOSE, not an accident of the seed data.
const MASK_STORY_TABLES = {
  'prod-main/payments': { wallet_screening: ['address', 'chain', 'risk_score'], merchant_venues: ['name', 'city', 'mcc'] },
  'prod-main/users': { crm_notes: ['full_name', 'note', 'author'] },
  'reporting-mssql/ReportingDW': { MetaColumns: ['table_name', 'column_name', 'data_type'] },
};
function maskSchemas(connId, dbId) {
  const s = ['public'];
  if (connId === 'reporting-mssql') return ['dbo'];
  if (/user/.test(dbId)) s.push('kyc');
  if (/payment|billing/.test(dbId)) s.push('finance');
  return s;
}
function maskHash(s) { let h = 0; for (let i = 0; i < String(s).length; i++) h = (h * 31 + String(s).charCodeAt(i)) >>> 0; return h; }
// The database's NAME, which is what makes two connections hold "the same"
// database — the ids differ (`users` vs `users_ro`).
function maskDbName(connId, dbId) {
  const c = (window.QH_CONNECTIONS || []).find(x => x.id === connId);
  const d = c && (c.databases || []).find(x => x.id === dbId);
  return d ? d.name : null;
}
// The catalog the picker reads. Columns carry the rule that currently catches
// them, because half the exemptions written are for a column somebody was
// surprised to see masked and the surprise comes from not knowing which rule
// fired (brief § "Show what a column is currently masked as and why").
function maskCatalogFor(connId, dbId) {
  if (!ADMIN.mask) ADMIN.mask = maskSeed();
  const raw = (window.QH_CONNECTIONS || []).find(c => c.id === connId);
  if (!raw) return null;
  const db = (raw.databases || []).find(d => d.id === dbId || d.name === dbId);
  if (!db) return null;
  const cat = window.QH_PII_CATALOG || {};
  const story = MASK_STORY_TABLES[connId + '/' + db.id] || {};
  // Columns named by an exemption exist by definition — the row is enforced
  // against them today. Matched on the database NAME rather than its id, so the
  // same logical database on a sibling connection (a primary and its migrated
  // copy) yields the same catalog: `alsoOn` asserts a column is on the sibling,
  // and the picker there has to be able to offer it. Two sources of truth
  // disagreeing is how *Add it there* prefilled a column the picker never had.
  const extra = (ADMIN.mask || []).filter(e => e.scope === 'column' && !e._missing && e.table
    && (e.connectionId === connId ? e.databaseId === db.id : maskDbName(e.connectionId, e.databaseId) === db.name));
  const schemas = maskSchemas(connId, db.id);
  const colObj = (name) => {
    const g = (window.qhColumnsFor ? window.qhColumnsFor('x') : []).find(c => c.name === name);
    const r = cat[name];
    return { name, type: (g && g.type) || (/_at$/.test(name) ? 'timestamptz' : 'text'),
      rule: r ? { key: name, label: r.label, mask: r.mask } : null };
  };
  return {
    schemas: schemas.map((sc, i) => {
      const tables = (i === 0 ? (db.tables || []) : (db.tables || []).slice(0, 2).map(t => t + '_history')).slice();
      if (i === 0) Object.keys(story).forEach(t => { if (tables.indexOf(t) < 0) tables.push(t); });
      return { name: sc, tables: tables.map(t => {
        const base = (window.qhColumnsFor ? window.qhColumnsFor(t) : []).map(c => ({ name: c.name, type: c.type,
          rule: cat[c.name] ? { key: c.name, label: cat[c.name].label, mask: cat[c.name].mask } : null }));
        const names = base.map(c => c.name);
        (story[t] || []).forEach(n => { if (names.indexOf(n) < 0) { base.push(colObj(n)); names.push(n); } });
        // Anything an exemption already points at exists by definition — the
        // row is enforced against it today.
        extra.filter(e => e.table === t && e.schema === sc).forEach(e => {
          if (names.indexOf(e.column) < 0) { base.push(colObj(e.column)); names.push(e.column); }
        });
        return { name: t, columns: base };
      }) };
    }),
  };
}
// 30 rows across 7 servers, because that is the operator's fleet today. Ten are
// written out — every state the screen has to draw has a seed, or the state only
// exists in the code that renders it. The rest are filler so the list is the
// length the real one is: a design that reads well at 4 rows and not at 30 has
// not been tested against the thing it replaces.
function maskSeed() {
  const D = (n) => new Date(Date.now() - n * 86400000).toISOString();
  const rows = [
    { connectionId: 'prod-main', databaseId: 'payments', schema: 'public', table: 'wallet_screening', column: 'address',
      scope: 'column', strength: 'soft', survivesJoin: true, audience: 'everyone', enabled: true, createdBy: 'dba.amara', createdAt: D(94),
      reason: 'Holds the counterparty wallet address, not a postal one. Survives joins because 42 of the 51 queries written against this table in March joined customers — re-masking made the exemption useless in practice.' },
    { connectionId: 'prod-main', databaseId: 'payments', schema: 'public', table: 'merchant_venues', column: 'name',
      scope: 'column', strength: 'soft', survivesJoin: false, audience: 'everyone', enabled: true, createdBy: 'dba.amara', createdAt: D(71),
      reason: 'Venue label (“Harbour Branch”), not a person’s name.' },
    { connectionId: 'reporting-mssql', databaseId: 'ReportingDW', schema: 'dbo', table: 'MetaColumns', column: 'table_name',
      scope: 'column', strength: 'full', survivesJoin: true, audience: 'everyone', enabled: true, createdBy: 'dba.marco', createdAt: D(120),
      reason: 'Database metadata. `table_name` is a catalog column — it has never held a person and the value detectors have nothing to find in it.' },
    { connectionId: 'prod-main', databaseId: 'users', schema: 'kyc', table: 'crm_notes', column: 'full_name',
      scope: 'column', strength: 'full', survivesJoin: false, audience: 'super', enabled: true, createdBy: 'dba.amara', createdAt: D(38),
      reason: 'Case handlers cannot work the queue without the name. Restricted to super-admins until the CRM migration lands.' },
    { connectionId: 'prod-main', databaseId: 'users', schema: 'public', table: 'users', column: 'address',
      scope: 'column', strength: 'soft', survivesJoin: false, audience: 'everyone', enabled: true, createdBy: 'dba.marco', createdAt: D(52),
      reason: 'Delivery city only. The street line moved to a separate table in 2024.' },
    { connectionId: 'svc-prod-reporting', databaseId: 'reporting_service', schema: 'public', table: null, column: null,
      scope: 'schema', strength: 'soft', survivesJoin: false, audience: 'everyone', enabled: true, createdBy: 'dba.marco', createdAt: D(61),
      reason: 'Every column in this schema is a lookup code. Kept soft so a stray email in a free-text field is still caught.' },
    { connectionId: 'prod-replica', databaseId: 'analytics_ro', schema: null, table: null, column: null,
      scope: 'database', strength: 'full', survivesJoin: true, audience: 'everyone', enabled: true, createdBy: 'dba.amara', createdAt: D(150),
      reason: 'Rollups only — every table here is aggregated, with no row-level person data. Masking here only ever produced [REDACTED] inside metric labels.' },
    { connectionId: 'staging', databaseId: 'app_stg', schema: null, table: null, column: null,
      scope: 'database', strength: 'full', survivesJoin: true, audience: 'everyone', enabled: true, createdBy: 'dba.marco', createdAt: D(210),
      reason: 'Staging is seeded by the fixtures job — synthetic data only, no production copy has ever been loaded into it.' },
    { connectionId: 'svc-prod-registry', databaseId: null, schema: null, table: null, column: null,
      scope: 'server', strength: 'full', survivesJoin: true, audience: 'everyone', enabled: true, createdBy: 'dba.amara', createdAt: D(180),
      reason: 'Public reference registry, mirrored from the open dataset. Legal reviewed it on 2026-03-11. Nothing in it is personal.' },
    // The widest row on the fleet, and the reason the ladder grew a rung it did
    // not have (CODE round (c) item 2): target NULL means every server.
    { connectionId: null, databaseId: null, schema: 'dba', table: null, column: null,
      scope: 'fleet', strength: 'full', survivesJoin: true, audience: 'super', enabled: true, createdBy: 'dba.amara', createdAt: D(300),
      reason: 'The `dba` schema is our own operational metadata on every server — job state, lock snapshots, catalog dumps. Masking it produced [REDACTED] inside the tooling that diagnoses the fleet. Restricted to super-admins and reviewed each quarter.' },
    { connectionId: 'prod-replica', databaseId: 'users_ro', schema: 'public', table: 'user_kyc', column: 'passport_no',
      scope: 'column', strength: 'full', survivesJoin: false, audience: 'everyone', enabled: true, createdBy: 'dba.marco', createdAt: D(240), _missing: true,
      reason: 'Passport capture was dropped from KYC in January.' },
    { connectionId: 'svc-prod-orders', databaseId: 'orders_service', schema: 'public', table: 'shipments', column: 'recipient_name',
      scope: 'column', strength: 'soft', survivesJoin: false, audience: 'everyone', enabled: true, createdBy: 'dba.amara', createdAt: D(160), _missing: true,
      reason: 'Renamed to `consignee` in the 2026-05 migration.' },
    { connectionId: 'prod-main', databaseId: 'analytics', schema: 'public', table: 'cohorts', column: 'email',
      scope: 'column', strength: 'full', survivesJoin: false, audience: 'everyone', enabled: false, createdBy: 'dba.amara', createdAt: D(88),
      reason: 'Opened for the churn model. The model reads a hash now. Disabled, not deleted, so the decision stays on the record.' },
  ];
  // Filler: real targets on the service fleet, so the list is 30 rows long and
  // the grouping has something to group.
  const fleet = (window.QH_CONNECTIONS || []).filter(c => /^svc-prod-/.test(c.id) && c.id !== 'svc-prod-registry');
  const cols = ['email', 'full_name', 'address', 'iban', 'phone', 'card_no', 'tckn'];
  fleet.forEach((c, i) => {
    const db = c.databases[0];
    const n = i < 5 ? 2 : 1;   // 30 rows in total, which is the number that exists today
    for (let k = 0; k < n; k++) {
      rows.push({ connectionId: c.id, databaseId: db.id, schema: 'public', table: db.tables[(i + k) % db.tables.length], column: cols[(i + k * 3) % cols.length],
        scope: 'column', strength: (i + k) % 4 === 0 ? 'full' : 'soft', survivesJoin: (i + k) % 3 === 0, audience: 'everyone',
        enabled: true, createdBy: (i + k) % 2 ? 'dba.amara' : 'dba.marco', createdAt: D(20 + i * 7 + k),
        reason: 'Service-owned lookup column. The name rule catches it, but the values are internal identifiers.' });
    }
  });
  return rows.map((r, i) => ({ id: 'mx_' + (i + 1), ...r })).slice(0, 30);
}
// The same database usually lives on more than one server (a primary and a
// migrated copy) and an exemption on one is routinely missing on the other.
// Surfaced as a SUGGESTION on the row rather than an error: the operator may
// have meant exactly one of them, and a screen that calls a deliberate choice a
// mistake gets its warnings ignored.
function maskAlsoOn(e, all) {
  if (e.scope !== 'column') return [];
  const raw = window.QH_CONNECTIONS || [];
  const mine = raw.find(c => c.id === e.connectionId);
  const dbName = ((mine && (mine.databases || []).find(d => d.id === e.databaseId)) || {}).name;
  if (!dbName) return [];
  return raw.filter(c => c.id !== e.connectionId)
    .map(c => ({ c, d: (c.databases || []).find(d => d.name === dbName && (d.tables || []).indexOf(e.table) >= 0) }))
    .filter(x => x.d)
    .filter(x => !all.some(o => o.connectionId === x.c.id && o.databaseId === x.d.id && o.table === e.table && o.column === e.column))
    .map(x => ({ connectionId: x.c.id, connectionName: x.c.name, databaseId: x.d.id }));
}
// The audit line names the target at its rung, so a server-wide row and a
// column row cannot read alike in the log either.
function maskAuditTarget(e) {
  if (e.scope === 'fleet') return 'every server' + (e.schema ? ' · schema ' + e.schema : '') + ' (fleet-wide)';
  if (e.scope === 'server') return e.connectionId + ' (whole server)';
  if (e.scope === 'database') return e.connectionId + '/' + e.databaseId + ' (whole database)';
  if (e.scope === 'schema') return e.connectionId + '/' + e.databaseId + '.' + e.schema + ' (whole schema)';
  if (e.scope === 'table') return e.connectionId + '/' + e.databaseId + ' ' + e.schema + '.' + e.table + ' (whole table)';
  return e.connectionId + '/' + e.databaseId + ' ' + e.schema + '.' + e.table + '.' + e.column;
}
function maskRegistry() {  if (!ADMIN.mask) ADMIN.mask = maskSeed();
  const cat = window.QH_PII_CATALOG || {};
  const reg = connRegistry();
  return ADMIN.mask.map(e => {
    const c = reg.find(x => x.id === e.connectionId) || {};
    const db = (c.databases || []).find(d => d.id === e.databaseId);
    const r = e.column ? cat[e.column] : null;
    return { ...e,
      // The wildcards are NAMED on the wire rather than served as blanks: a
      // fleet-wide row whose connection is null must not render the same as a
      // row whose connection the server failed to fill (2026-09-07 §3).
      connectionName: e.scope === 'fleet' ? 'every server' : (c.name || e.connectionId),
      env: c.env || null,
      databaseName: e.scope === 'fleet' || e.scope === 'server' ? 'every database' : (db ? db.name : e.databaseId),
      // Which named rule catches this column today. Null on a wider rung — a
      // schema exemption is not answering a question about one rule.
      maskedBy: r ? { key: e.column, label: r.label, mask: r.mask } : null,
      missing: !!e._missing,
      alsoOn: maskAlsoOn(e, ADMIN.mask),
    };
  });
}
// The preview. The honest question is "what will people see that they cannot see
// now?", and answering it today means a psql session plus knowing which of two
// internal resolvers applies. So: a REAL recent query against that table, one
// sample row masked both ways. When nothing has queried the table, say so —
// an empty box reads as a broken preview, not as an absence of evidence.
function maskSample(col, h) {
  const s = {
    email: ['ada.dunn@example.com', 'm.kent@example.com'], full_name: ['Ada Dunn', 'Milo Kent'],
    address: ['bc1qar0srrr7xfkvy5l643lydnw9re59gtzz', '0x71C7656EC7ab88b098defB751B7401B5f6d8976F'],
    iban: ['TR33 0006 1005 1978 6457 8413 26', 'TR64 0001 0021 8712 3456 7890 12'],
    card_no: ['5218 7612 3456 7890', '4506 3477 1234 5678'], tckn: ['12345678901', '98765432109'],
    phone: ['+90 532 111 22 33', '+90 555 444 33 22'], name: ['Harbour Branch', 'Hillside Office'],
    table_name: ['pg_class', 'transactions'],
  }[col];
  if (s) return s[h % s.length];
  if (/hash|tx/.test(col)) return '0x' + (h.toString(16) + 'a3f19c4b2e').slice(0, 12);
  if (/height|qty|count|score|amount|price/.test(col)) return String(1000 + (h % 90000));
  if (/_at$|date/.test(col)) return new Date(Date.now() - (h % 30) * 86400000).toISOString().slice(0, 10);
  if (/status|state|side|type|chain/.test(col)) return ['active', 'pending', 'settled'][h % 3];
  return 'tr-0' + (100 + (h % 800));
}
function maskMaskedForm(col, val) {
  const c = (window.QH_PII_CATALOG || {})[col];
  if (!c) return val;
  if (c.mask === 'full') return '••••••••';
  const s = String(val);
  return s.slice(0, 2) + '•'.repeat(Math.max(3, s.length - 4)) + s.slice(-2);
}

// Resolve one person's REAL reach. Field names are the server's (CODE brief
// 2026-08-21 (c)+(d)): `access` / `autoApprove` / `admin` / `rowLimitOverride`,
// and `teams` is objects rather than strings.
// **Their own grant displaces the team's on the whole SERVER** (rule 4, CODE
// 2026-09-24 (b)): an own grant on any database of a connection means the
// team's grants reach them on no database of it — unless that own grant is set
// to merge with the team (`mergeWithTeam`), when the two add up per database.
// That is the picker's and submit's rule, so the screen now agrees with what
// they can select. An ENDED own grant still decides (rule 2): no access, not a
// fall-through — but only when nothing of theirs is live on that connection.
// The team view reads the same helper, or the two halves would disagree.
const EFF_RANK = { RO: 0, RW: 1, DDL: 2 };
const effLive = (g) => !g.expiresAt || new Date(g.expiresAt).getTime() > Date.now();
const effDbs = (g) => (!g.databases || !g.databases.length || g.databases.indexOf('*') >= 0) ? ['*'] : g.databases.slice();
const effCovers = (g, db) => { const d = effDbs(g); return d[0] === '*' || d.indexOf(db) >= 0; };
// One connection. `own` = this person's rows there, live AND ended; `team` =
// live team rows. Returns database ('*' = every one) → decision.
function effDecide(own, team) {
  const out = {};
  const best = (gs, db) => gs.filter(g => effCovers(g, db)).sort((a, b) => (EFF_RANK[b.tier] - EFF_RANK[a.tier]) || (a.subject < b.subject ? -1 : 1))[0];
  const keysOf = (gs) => { const k = new Set(); gs.forEach(g => effDbs(g).forEach(d => k.add(d))); return [...k]; };
  const displacing = own.filter(g => !g.mergeWithTeam);
  const liveOwn = own.filter(effLive);
  if (displacing.length) {
    if (liveOwn.length) {
      // Theirs decides every database; the team's reach nothing here.
      keysOf(liveOwn).forEach(db => { const g = best(liveOwn, db); out[db] = { source: 'user', tier: g.tier, team: null, expiresAt: g.expiresAt || null }; });
    } else {
      // Nothing of theirs is live: the ended grant is the answer on every
      // database the team would have given them, and on its own.
      const ended = displacing.slice().sort((a, b) => (a.expiresAt < b.expiresAt ? 1 : -1))[0];
      keysOf(team.concat(displacing)).forEach(db => { out[db] = { blocked: true, tier: ended.tier, expiresAt: ended.expiresAt }; });
    }
    return out;
  }
  // Merging own grants (or none): per database, the higher of theirs and the
  // teams'. Several teams merge into one decision, so ONE team is reported —
  // the highest tier, then by name.
  keysOf(liveOwn.concat(team)).forEach(db => {
    const o = best(liveOwn, db), t = best(team, db);
    if (o && (!t || EFF_RANK[o.tier] >= EFF_RANK[t.tier])) out[db] = { source: 'user', tier: o.tier, team: null, expiresAt: o.expiresAt || null };
    else if (t) out[db] = { source: 'team', tier: t.tier, team: t.subject, expiresAt: t.expiresAt || null };
  });
  return out;
}
// Decisions → rows: one per (source, tier, team) on a connection, each with a
// `key`, because `connectionId` repeats when the tiers differ (CODE §4).
function effRows(cid, dec) {
  const m = {};
  Object.keys(dec).forEach(db => {
    const d = dec[db];
    if (d.blocked) return;
    const k = cid + ':' + d.source + ':' + d.tier + (d.team ? ':' + d.team : '');
    const r = m[k] || (m[k] = { key: k, tier: d.tier, dbs: [], source: d.source, sourceTeam: d.team || null, expiresAt: d.expiresAt });
    r.dbs.push(db);
    if (d.expiresAt && (!r.expiresAt || d.expiresAt < r.expiresAt)) r.expiresAt = d.expiresAt;
  });
  return Object.keys(m).map(k => { const r = m[k], all = r.dbs.indexOf('*') >= 0;
    return { key: r.key, connectionId: cid, tier: r.tier, databases: all ? null : r.dbs, allDatabases: all,
      source: r.source, sourceTeam: r.sourceTeam, expiresAt: r.expiresAt || null }; });
}
// Reach (CODE 2026-09-30 §3): an auto-approve row skips review. It gives no
// access. So the server refuses one where the subject cannot query, and the
// mock does the same. A person's reach is what effectiveFor resolves (an admin
// included). A team's reach is its own live grants. `db` null = some database
// on that connection. `cid` null = fleet-wide, which needs reach somewhere.
function mockReachOf(subjectType, subject) {
  let rows;
  if (subjectType === 'team') {
    rows = ADMIN.grants.filter(g => g.subjectType === 'team' && g.subject === subject && effLive(g))
      .map(g => ({ connectionId: g.connectionId, databases: effDbs(g)[0] === '*' ? null : effDbs(g) }));
  } else {
    const p = ADMIN.people.find(x => x.handle === subject || x.id === subject) || { id: subject, handle: subject, name: subject };
    rows = effectiveFor(p).access.map(a => ({ connectionId: a.connectionId, databases: a.allDatabases ? null : (a.databases || []) }));
  }
  return (cid, db) => {
    if (!cid) return rows.length > 0;
    const on = rows.filter(r => r.connectionId === cid);
    if (!db) return on.length > 0;
    return on.some(r => !r.databases || r.databases.indexOf(db) >= 0);
  };
}
// One refusal, in the server's shape: a label plus the ids it came from.
function mockAutoRefusal(cid, db, reason) {
  return { target: cid ? cid + (db ? '/' + db : ' · all databases') : 'every server', connectionId: cid || null, databaseId: db || null, reason };
}
// The subject's name for a refusal sentence.
function mockSubjectName(subjectType, subject) {
  if (subjectType === 'team') return 'Team ' + subject;
  const p = ADMIN.people.find(x => x.handle === subject || x.id === subject);
  return (p && p.name) || subject;
}
const mockNoReach = (who, cid, db) => who + ' cannot query ' + (cid ? cid + (db ? '/' + db : '') : 'any server') + '. Grant access first.';
function effectiveFor(p) {
  const teamRows = ADMIN.teams.filter(t => (t.members || []).indexOf(p.handle) >= 0);
  const teams = teamRows.map(t => t.name);
  const own = ADMIN.grants.filter(g => g.subjectType === 'user' && g.subject === p.handle);
  const team = ADMIN.grants.filter(g => g.subjectType === 'team' && teams.indexOf(g.subject) >= 0 && effLive(g));
  let access = [];
  // `blocked` (CODE 2026-09-23 (b) §2): where their own ENDED grant is why a
  // team's does not reach them — the same decision the team view's
  // `overriddenFor` with `expired: true` is read from. Only where a team
  // grants the database; an ended grant with no team behind it is just ended.
  const blockedBy = {};
  [...new Set(own.concat(team).map(g => g.connectionId))].forEach(cid => {
    const tg = team.filter(g => g.connectionId === cid);
    const dec = effDecide(own.filter(g => g.connectionId === cid), tg);
    access = access.concat(effRows(cid, dec));
    Object.keys(dec).forEach(db => {
      const d = dec[db];
      if (!d.blocked) return;
      const t = tg.find(g => db === '*' ? true : effCovers(g, db));
      if (!t) return;
      const k = cid + ':' + d.expiresAt + ':' + t.subject;
      (blockedBy[k] = blockedBy[k] || { connectionId: cid, databases: [], endedAt: d.expiresAt, team: t.subject }).databases.push(db);
    });
  });
  const sc = ADMIN.scopes.find(s => s.admin === p.handle) || null;
  const ceiling = (sc ? (sc.canApprove || []) : []).slice().sort((a, b) => EFF_RANK[b] - EFF_RANK[a])[0] || null;
  const scopeTargets = sc ? ((sc.connections || []).indexOf('*') >= 0 ? [] : (sc.connections || [])) : [];
  // An admin reaches a target without a row anywhere. `admin_or_bypass` is that
  // third source — rendering it as "direct" would be true and not the truth.
  if (sc) {
    (scopeTargets.length ? scopeTargets : connRegistry().filter(c => !c.replicaOf).map(c => c.id)).forEach(cid => {
      if (!access.some(t => t.connectionId === cid)) access.push({ key: cid + ':admin', connectionId: cid, tier: ceiling || 'RO', databases: null,
        allDatabases: true, source: 'admin_or_bypass', sourceTeam: null, expiresAt: null });
    });
  }
  return {
    person: { id: p.id, handle: p.handle, name: p.name },
    teams: teamRows.map(t => ({ id: t.id, name: t.name })),
    access,
    // An admin gets [] — no grant is consulted for them.
    blocked: sc && sc.role === 'super' ? [] : Object.keys(blockedBy).map(k => blockedBy[k]),
    // An auto-approve window with no connection is fleet-wide: `allTargets`.
    autoApprove: ADMIN.auto.filter(a => a.user === p.handle || teams.some(t => a.user === t + ' (team)'))
      .map(a => ({ connectionId: a.connectionId || null, databaseId: a.databaseId || null,
        allTargets: !a.connectionId, tier: a.tier, expiresAt: a.expiresAt || null,
        via: a.user === p.handle ? null : a.user })),
    admin: sc ? { admin: true, superAdmin: sc.role === 'super', maxTier: ceiling, scopeTargets,
      // "Every target" and "no targets" are two different sentences and used to
      // arrive as the same empty array (CODE brief 2026-09-01 §5). They are read
      // from these flags now, never inferred from a length.
      scopeTargetsAll: (sc.connections || []).indexOf('*') >= 0,
      scopeTeams: sc.teams || [], scopeTeamsAll: !sc.teams,
      canGrant: sc.role === 'super' || ADMIN.roles.some(r => r.subject === p.handle && r.role === 'granter') } : null,
    // Nullable by contract, so exactly one person carries one: a cap lives in
    // user_row_limit_overrides, keyed to a PERSON rather than to a grant.
    rowLimitOverride: MOCK_ROW_LIMITS[p.handle] || null,
    rowLimitDefault: MOCK_ROW_DEFAULT,
    rowLimitMax: MOCK_ROW_MAX,
  };
}

// MOCK of the per-person row limit (2026-12-07). One person holds one, so the
// person page shows both states. PUT and DELETE below change this map.
const MOCK_ROW_DEFAULT = 5000;
const MOCK_ROW_MAX = 1000000;
const MOCK_ROW_LIMITS = {
  'chen.yu': { maxRows: 250000, expiresAt: new Date(Date.now() + 1000 * 86400 * 40).toISOString(), reason: 'Quarterly export' },
};
function mockRowLimitOut(handle) {
  return { rowLimitOverride: MOCK_ROW_LIMITS[handle] || null, rowLimitDefault: MOCK_ROW_DEFAULT, rowLimitMax: MOCK_ROW_MAX };
}

// MOCK of `connectionState` on GET /saved and /history (CODE brief 2026-08-21
// (b)): ok | no_access | retired | gone | none. The three failure reasons used
// to be indistinguishable in the payload — two produced the same
// confident-looking alias and the third a bare row id — which is why a tab could
// only ever say '—'.
// Two designated targets, because a state no seed row exercises is a state the
// UI is never seen in: one alias the caller holds no grant on, and one whose
// grant has lapsed (that second one answers 403 access_expired on submit).
const MOCK_NO_ACCESS = ['svc-prod-registry'];
const MOCK_EXPIRED_GRANT = { 'svc-prod-scoring': '2026-08-14' };
function connStateFor(connId) {
  if (!connId) return 'none';
  const row = connRegistry().find(c => c.id === connId);
  if (!row) return 'gone';
  if (row.enabled === false) return 'retired';
  if (MOCK_NO_ACCESS.indexOf(connId) >= 0) return 'no_access';
  return 'ok';
}

// What `GET /requestable` answers: the enabled targets the caller CANNOT reach,
// carrying only the databases they lack (CODE brief 2026-08-22 §2). Their own
// `GET /connections` cannot answer this — it holds what they already have, which
// is exactly why the old request form asked them to type the name of a server
// they had never been shown.
// Held scope is read from GRANT rows only, deliberately: an admin's bypass is not
// a grant, and resolving it as one would empty this list for every admin — the
// screen would be unreachable for the people most likely to look at it.
const MOCK_MAINT_DBS = ['postgres', 'rdsadmin', 'master', 'msdb', 'tempdb'];
// MOCK: one designated server with no catalogue snapshot yet, which is the
// `databases: []` case — still requestable, and the one row that exercises the
// typeable database field. Server-side this comes from the snapshot table.
const MOCK_NO_SNAPSHOT = ['svc-prod-inventory'];
function heldScopeFor(handle) {
  const teams = ADMIN.teams.filter(t => (t.members || []).indexOf(handle) >= 0).map(t => t.name);
  const held = {};
  ADMIN.grants
    .filter(g => (g.subjectType === 'user' && g.subject === handle) || (g.subjectType === 'team' && teams.indexOf(g.subject) >= 0))
    .forEach(g => {
      const all = !g.databases || !g.databases.length || g.databases.indexOf('*') >= 0;
      if (all || held[g.connectionId] === true) { held[g.connectionId] = true; return; }
      const set = held[g.connectionId] || new Set();
      // A grant stores either the database id or its name; both have to count as
      // held, or a granted pair comes back as requestable.
      g.databases.forEach(d => set.add(String(d)));
      held[g.connectionId] = set;
    });
  return held;
}

// ---------- MOCK: the end and the tier of an auto-approve rule (2026-10-24) ----------
// The server (auto_approve_limits.py) refuses a rule made in the app with no end,
// an end past `auto_approve_max_days` (default 90) and a tier of DDL. A row with
// no end that was made with SQL still exists in the seeds below, and the readers
// treat it as permanent. These two answer in the server's words and codes.
const MOCK_AUTO_MAX_DAYS = 90;
// How long a grant lasts when an access-request approval picks no end
// (`access_grant_default_days`, 2026-10-24).
const MOCK_ACCESS_DEFAULT_DAYS = 90;
const MOCK_AUTO_TIER_SAY = 'An auto-approve rule can be RO or RW. Schema changes always need a DBA.';
// The same rule for an approver (2026-10-24): RO or RW, never DDL, as the server says it.
const MOCK_APPROVER_SCOPE_SAY = 'An admin scope can approve RO or RW. Schema changes need a super-admin.';
const MOCK_APPROVER_ROLE_SAY = 'An approver needs a tier ceiling of RO or RW. Schema changes need a super-admin.';
function mockAutoEndRefusal(expiresAt, minutes) {
  const days = MOCK_AUTO_MAX_DAYS, now = Date.now();
  if (minutes) {
    if (minutes < 0) return mockFail('The end date is in the past. Pick a later date.', 400, 'end_in_past');
    if (minutes > days * 1440) return mockFail('The end date is too far away. An auto-approve rule can last at most ' + days + ' days from now.', 400, 'end_too_far');
    return null;
  }
  if (!expiresAt) return mockFail('An auto-approve rule needs an end date, at most ' + days + ' days from now.', 400, 'end_required');
  const end = Date.parse(expiresAt);
  if (isNaN(end)) return mockFail('expiresAt must be an ISO-8601 timestamp.', 400, 'bad_request');
  if (end <= now) return mockFail('The end date is in the past. Pick a later date.', 400, 'end_in_past');
  if (end > now + days * 86400000 + 300000) return mockFail('The end date is too far away. An auto-approve rule can last at most ' + days + ' days from now.', 400, 'end_too_far');
  return null;
}
function mockAutoTierRefusal(tier) {
  return ['RO', 'RW'].indexOf(String(tier || '').toUpperCase()) < 0 ? mockFail(MOCK_AUTO_TIER_SAY, 400, 'tier_not_allowed') : null;
}
// A COPY of a rule keeps its end, never later than the limit; no end gets the limit.
function mockCopiedEnd(iso) {
  const cap = new Date(Date.now() + MOCK_AUTO_MAX_DAYS * 86400000).toISOString();
  return !iso || iso > cap ? cap : iso;
}

// ---------- Query lifecycle (MOCK: a clock-driven state machine) ----------
const APPROVAL_MS = 4000;   // MOCK: how long a review "takes"
const RUN_MS = 1400;        // MOCK: execution time
const TIER_RANK = { RO: 0, RW: 1, DDL: 2 };
// A stored password is gone for good (CODE 2026-09-23 §5): a role script keeps
// this literal in its place, and sending it back is a 422 rather than a role
// whose password is literally the placeholder.
const QH_MOCK_REDACTED = /'\*\*\*REDACTED\*\*\*'/;
const QH_MOCK_REDACTED_MSG = "This statement's password was hidden when QueryHub stored it. Type the password in again, then submit.";
// MOCK: which DDL the bot may not run itself and hands to a DBA (§5) — a role
// statement needs an attribute the bot's role lacks; an ownership change says
// "must be owner". Anything else runs as before.
const QH_MOCK_HANDOFF = [[/\b(create|alter|drop)\s+(role|user)\b/i, 'permission denied to create role'], [/\bowner\s+to\b/i, 'must be owner of the table']];
function mockHandoffWhy(sql) { const h = QH_MOCK_HANDOFF.find(x => x[0].test(sql || '')); return h ? h[1] : null; }

function targetOf(connId, dbId) {
  const conn = (window.QH_CONNECTIONS || []).find(c => c.id === connId) || null;
  const db = conn ? (conn.databases.find(d => d.id === dbId) || null) : null;
  return { conn, db };
}
function verdictFor(sql, connId, dbId) {
  const cl = window.qhClassify ? window.qhClassify(sql) : { tier: 'RO', statements: [] };
  const { conn, db } = targetOf(connId, dbId);
  const granted = (db && db.tier) || 'RO';
  const isSuper = !!(mockUser() && mockUser().role === 'super');
  const exceeds = !isSuper && (TIER_RANK[cl.tier] || 0) > (TIER_RANK[granted] || 0);
  const autoRO = window.qhAutoApproveRO ? window.qhAutoApproveRO(conn, db) : false;
  const auto = isSuper || (cl.tier === 'RO' && autoRO);
  return {
    tier: cl.tier, statements: (cl.statements || []).length || 1,
    blocked: false, blockers: [], warnings: (window.qhRiskHints ? window.qhRiskHints(sql, cl) : []).filter(h => h.level !== 'low').map(h => h.text),
    grantedTier: granted, tierExceedsGrant: exceeds,
    willAutoApprove: auto,
    // The reader of this field is the approver, so the rule is "will a human
    // be asked?" — not "is it dangerous?". An auto-approved request has no
    // approver and is not asked for one (the audit trail still answers why it
    // ran: it records the grant, and the grant carries its own reason).
    // A SCHEDULED request always is: the grant can expire before the run time
    // and the request then falls back to human approval — and so does a BUNDLE,
    // which always goes to one human approval round. That is one question, so
    // since 2026-08-01 it has one name: requiresJustificationWhenReviewed.
    // requiresJustificationWhenScheduled is kept as an alias for one release.
    // Both are decided here, server-side — the client must not re-derive them.
    requiresJustification: cl.tier !== 'RO' && !auto,
    requiresJustificationWhenReviewed: cl.tier !== 'RO',
    requiresJustificationWhenScheduled: cl.tier !== 'RO',
  };
}

// MOCK of the server's destructive-statement gate. The real rules — and the real
// sentences — live server-side: a super-admin is asked, never refused. This
// mirrors them so the prototype exercises the 409 → confirm → re-send path.
// The wording matters more than the detection here: each reason names the
// specific consequence, because it is written to be read at the deciding moment.
function mockDestructiveReasons(sql) {
  const strip = window.qhStripComments || ((s) => s);
  const out = [];
  String(sql || '').split(';').forEach(part => {
    const s = strip(part).replace(/\s+/g, ' ').trim();
    if (!s) return;
    const low = s.toLowerCase();
    const kind = /^update\b/.test(low) ? 'UPDATE' : /^delete\b/.test(low) ? 'DELETE' : null;
    if (/^drop\b/.test(low)) out.push('DROP cannot be undone — the objects and every row in them are gone once this runs.');
    else if (/^truncate\b/.test(low)) out.push('TRUNCATE empties the table completely and does not log the rows it removes, so there is nothing to recover them from.');
    else if (/^alter\s+table\b/.test(low) && /\bdrop\s+(column|constraint)\b/.test(low)) out.push('Dropping a column or a constraint destroys the data in it, and anything that reads it starts failing immediately.');
    else if (kind && !/\bwhere\b/.test(low)) out.push('This ' + kind + ' has no WHERE clause, so it ' + (kind === 'UPDATE' ? 'rewrites' : 'removes') + ' every row in the table.');
    else if (kind && /\bwhere\s+(1\s*=\s*1|true)\b/.test(low)) out.push('The WHERE clause on this ' + kind + ' is always true, so it matches every row in the table.');
  });
  return out.filter((r, i) => out.indexOf(r) === i);
}

function newRequest(body, bundleId) {
  const v = verdictFor(body.sql, body.connectionId, body.databaseId);
  const runAt = body.schedule && body.schedule.runAt ? new Date(body.schedule.runAt).getTime() : null;
  // A tab reserves its id when it opens; submitting claims that same number when
  // it is still the caller's to claim, and otherwise silently gets a fresh one —
  // which is why the client must read the id from the RESPONSE.
  const claimed = body.draftId && MOCK.drafts[body.draftId] ? String(body.draftId) : null;
  if (claimed) delete MOCK.drafts[claimed];
  const rec = {
    id: claimed || nextQid(), sql: body.sql, conn: body.connectionId, db: body.databaseId,
    tier: v.tier, auto: v.willAutoApprove, bundleId: bundleId || null,
    justification: (body.justification && String(body.justification).trim()) || null,
    // Per request, never per session — and it rides back out on the result, so
    // the grid can state which it is instead of the client remembering.
    unmasked: !!body.unmasked,
    // The default schema of the tab, or null. The server keeps it as sent.
    defaultSchema: body.defaultSchema || null,
    // Runs on (CODE 2026-09-28 §3). Auto is stored as null; a lone replica may
    // arrive without its id, and is resolved here.
    runOn: body.runOn === 'primary' || body.runOn === 'replica' ? body.runOn : null,
    replicaId: body.runOn === 'replica' ? String(body.replicaId || (mockReplicasOf(body.connectionId)[0] || {}).id || '') : null,
    t0: Date.now(), scheduledFor: runAt ? new Date(runAt).toISOString() : null,
    // MOCK: the DBA rejects an ad-hoc DROP from a requester who needs approval.
    // A super-admin's DROP is confirmed instead (the 409 in submit) and then
    // runs — destructive SQL is never refused for them, which is the point.
    rejected: !v.willAutoApprove && /\bdrop\s+(table|database|schema)\b/i.test(body.sql),
    handToDba: v.tier === 'DDL' ? mockHandoffWhy(body.sql) : null,
  };
  MOCK.requests[rec.id] = rec;
  return rec;
}

// Derive the current status from the clock, so a tab that polls sees the
// request move pending → approved → running → done like the real one.
// MOCK (2026-10-24, batch 2): requests that wait for a DBA with no clock to end
// them, and requests that ended without running, one for each `outcome` the server
// sends (denied, withdrawn, expired, changes_requested). They give the sidebar's
// Waiting group, the amber card, the history filter and the outcome pills something
// to show. Texts follow the server: a withdrawal and an expiry both say
// "Cancelled.", and `outcome` is what tells them apart. Invented SQL.
const MOCK_LIFECYCLE = [
  { id: 'q_w01', end: 'pending', ageMin: 7, tier: 'RW', conn: 'prod-main', db: 'payments',
    sql: "UPDATE accounts SET tier = 'gold' WHERE id = 4121;" },
  // `expiresInMin` stands for a server with the expiry on: the status then carries
  // `expiresAt`, and the card names the date. q_w01 has none, like the dev routes today.
  { id: 'q_w02', end: 'pending', ageMin: 41, tier: 'DDL', conn: 'staging', db: 'app_stg', expiresInMin: 180,
    sql: 'ALTER TABLE ledger_entries ADD COLUMN memo text;' },
  { id: 'q_e01', end: 'denied', ageMin: 130, tier: 'RW', conn: 'prod-main', db: 'users', by: 'dba.amara',
    note: 'Run this on staging first.', sql: 'DELETE FROM sessions WHERE expired = true;' },
  { id: 'q_e02', end: 'withdrawn', ageMin: 200, tier: 'RW', conn: 'staging', db: 'app_stg',
    sql: "UPDATE feature_flags SET enabled = true WHERE key = 'beta_checkout';" },
  { id: 'q_e03', end: 'expired', ageMin: 1500, tier: 'DDL', conn: 'prod-main', db: 'payments',
    sql: 'CREATE INDEX idx_tx_created ON transactions (created_at);' },
  { id: 'q_e04', end: 'changes_requested', ageMin: 300, tier: 'RW', conn: 'prod-main', db: 'users', by: 'dba.marco',
    note: 'Add a WHERE clause on the batch id.', sql: "UPDATE users SET status = 'active' WHERE signup_batch IS NOT NULL;" },
];
// MOCK (2026-11-20): one History row ran with a default schema, so the chip
// is on screen. h2 is on a PostgreSQL connection.
function mockHistSchema(h) { return h && h.id === 'h2' ? 'app' : null; }
function mockSeedLifecycle() {
  if (MOCK.lifecycleSeeded) return;
  MOCK.lifecycleSeeded = true;
  MOCK_LIFECYCLE.forEach(sd => {
    MOCK.requests[sd.id] = { id: sd.id, sql: sd.sql, conn: sd.conn, db: sd.db, tier: sd.tier, auto: false, bundleId: null,
      justification: null, unmasked: false, runOn: null, replicaId: null, scheduledFor: null, rejected: false, handToDba: null,
      defaultSchema: null, t0: Date.now() - sd.ageMin * 60000, seed: sd };
  });
  // The rows of the mock History are requests too, as on a server: GET
  // /queries/{id} knows them, so a click on a row opens the run with its result.
  // Only the ends that the plain path can give: done, and refused.
  (window.QH_HISTORY || []).forEach(h => {
    if (MOCK.requests[h.id] || (h.status !== 'done' && h.status !== 'rejected')) return;
    MOCK.requests[h.id] = { id: h.id, sql: h.sql, conn: h.conn, db: h.db, tier: h.tier, auto: true, bundleId: null,
      justification: null, unmasked: false, runOn: null, replicaId: null, scheduledFor: null,
      rejected: h.status === 'rejected', handToDba: null, defaultSchema: mockHistSchema(h), t0: Date.now() - 3600 * 1000 };
  });
}
// The status of a seeded request. A pending one stays pending until it is withdrawn.
function seededStatus(rec) {
  const sd = rec.seed, time = clock();
  const first = { kind: 'info', time, text: 'Submitted ' + rec.tier + ' query as request #' + rec.id + ' for DBA approval.' };
  const audit = [{ actor: 'you', event: 'Submitted ' + rec.tier + ' query', time }];
  const end = rec.stopped === 'withdrawn' ? 'withdrawn' : sd.end;
  if (end === 'pending') return { status: 'pending', runMs: null, messages: [first], audit, outcome: null,
    expiresAt: sd.expiresInMin ? new Date(Date.now() + sd.expiresInMin * 60000).toISOString() : null };
  if (end === 'withdrawn' || end === 'expired') {
    audit.push({ actor: end === 'withdrawn' ? 'you' : 'system', event: end === 'withdrawn' ? 'Withdrew request' : 'Request expired', time });
    return { status: 'rejected', runMs: null, messages: [first, { kind: 'err', time, text: 'Cancelled.' }], audit, outcome: end, expiresAt: null };
  }
  audit.push({ actor: sd.by, event: end === 'denied' ? 'Rejected request' : 'Requested changes', time });
  return { status: 'rejected', runMs: null, audit, outcome: end, expiresAt: null,
    messages: [first, { kind: 'err', time, text: 'Rejected by ' + sd.by + ': ' + sd.note }] };
}

// MOCK of the server's `timeline` (GET /queries/{id}): only the steps that
// happened, in order. Each mock status maps to the steps it implies. The server
// adds `time` to each step: the instant as yyyy-MM-dd HH:mm:ss.fff, as the
// Messages lines print it. The mock uses the browser's timezone for it.
function mockStepTime(iso) {
  const d = new Date(iso), p = (n, w) => String(n).padStart(w || 2, '0');
  return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate()) + ' ' + p(d.getHours()) + ':' +
    p(d.getMinutes()) + ':' + p(d.getSeconds()) + '.' + p(d.getMilliseconds(), 3);
}
function mockTimeline(rec, s) {
  return mockTimelineSteps(rec, s).map(x => ({ ...x, time: mockStepTime(x.at) }));
}
function mockTimelineSteps(rec, s) {
  const at = (ms) => new Date(rec.t0 + ms).toISOString();
  const gap = rec.auto ? 0 : (rec.seed ? 120000 : APPROVAL_MS);
  const out = [{ step: 'sent', at: at(0) }];
  if (s.status === 'pending' || s.status === 'scheduled') return out;
  if (s.status === 'rejected') {
    const by = rec.seed ? rec.seed.by : (rec.rejected ? 'dba.amara' : null);
    const d = { step: 'decided', at: at(gap), outcome: s.outcome || 'denied' };
    if (by && s.outcome !== 'withdrawn' && s.outcome !== 'expired') d.by = by;
    out.push(d);
    return out;
  }
  out.push({ step: 'decided', at: at(gap), outcome: 'approved', ...(rec.auto ? {} : { by: 'dba.amara', role: 'dba' }) });
  out.push({ step: 'started', at: at(gap + 600) });
  if (s.status === 'done' || (s.status === 'failed' && !s.awaitingDba)) {
    out.push({ step: 'finished', at: at(gap + 600 + (s.runMs || 800)), outcome: s.status === 'done' ? 'completed' : 'failed',
      ms: s.runMs || 800 });
  }
  return out;
}
// MOCK of the server's `step` tags (mapping.status_messages): a line that the
// timeline shows says which step it belongs to.
const MOCK_STEP_TAGS = [[/^Submitted /, 'sent'], [/^(Auto-approved by|Approved by) /, 'decided'],
  [/^(Execution started|Running on )/, 'started'], [/^Ran on a read replica/, 'started', true],
  [/^(\d[\d,]* rows? in |Done |Completed in |\d+ statements? executed)/, 'finished']];
function mockTagSteps(messages) {
  return (messages || []).map(m => {
    const hit = MOCK_STEP_TAGS.find(([re]) => re.test(String(m && m.text || '')));
    return hit ? { ...m, step: hit[1], ...(hit[2] ? { detail: true } : {}) } : m;
  });
}
function statusOf(rec) {
  const s = statusOfBase(rec);
  return { ...s, messages: mockTagSteps(s.messages), timeline: mockTimeline(rec, s) };
}
function statusOfBase(rec) {
  if (rec.seed) return seededStatus(rec);
  const el = Date.now() - rec.t0;
  const msg = [];
  const push = (kind, text) => msg.push({ kind, text, time: clock() });
  const audit = [];
  const aud = (actor, event) => audit.push({ actor, event, time: clock() });

  // Taken back by the requester. Withdrawn (never executed) and stopped
  // (statement killed mid-flight) are different facts, so the message says
  // which one happened; the status enum has no separate value for either.
  if (rec.stopped) {
    // A withdrawal is `rejected` with outcome `withdrawn`, and the server's own
    // line is the generic "Cancelled." (the UI words it from `outcome`).
    if (rec.stopped === 'withdrawn') {
      push('info', 'Submitted ' + rec.tier + ' query as request #' + rec.id + ' for DBA approval.');
      push('err', 'Cancelled.');
      aud('you', 'Withdrew request');
      return { status: 'rejected', runMs: null, messages: msg, audit, outcome: 'withdrawn' };
    }
    push('err', 'Stopped on the database. The database cancelled the statement during the run.');
    aud('you', 'Stopped running query');
    return { status: 'failed', runMs: null, messages: msg, audit };
  }
  if (rec.scheduledFor && new Date(rec.scheduledFor).getTime() > Date.now()) {
    push('info', 'Scheduled for ' + new Date(rec.scheduledFor).toLocaleString() + ' — it will run without you.');
    aud('you', 'Scheduled ' + rec.tier + ' query');
    return { status: 'scheduled', runMs: null, messages: msg, audit, scheduledFor: rec.scheduledFor };
  }
  const approvedAt = rec.auto ? 0 : APPROVAL_MS;
  if (rec.rejected && el >= approvedAt) {
    push('err', 'Rejected by dba.amara — a DROP needs a migration, not an ad-hoc query.');
    aud('dba.amara', 'Rejected request');
    return { status: 'rejected', runMs: null, messages: msg, audit, outcome: 'denied' };
  }
  if (el < approvedAt) {
    push('info', 'Submitted ' + rec.tier + ' query as request #' + rec.id + ' for DBA approval' + (rec.bundleId ? ' (batch ' + rec.bundleId + ')' : '') + '.');
    aud('you', 'Submitted ' + rec.tier + ' query');
    return { status: 'pending', runMs: null, messages: msg, audit };
  }
  aud('you', 'Submitted ' + rec.tier + ' query');
  // MOCK of the server's first line (mapping.status_messages): it names the request.
  push('info', 'Submitted ' + rec.tier + ' query as request #' + rec.id + (rec.auto ? '.' : ' for DBA approval.'));
  if (rec.auto) {
    // MOCK of the server's wording: QueryHub approved it, so the feed never says
    // a DBA reviewed it and never names the requester.
    push('ok', 'Auto-approved by QueryHub: ' + (rec.tier === 'RO' ? 'auto-approve grant #12' : 'super-admin access') + '.');
    aud('auto-approve', 'Auto approved');
  } else { push('ok', 'Approved by dba.amara.'); aud('dba.amara', 'Approved request'); }
  // Handed to a DBA (CODE 2026-09-23 §5): the database refused the bot, so this
  // is `failed` + `awaitingDba` — no spinner and no Stop, because nothing is
  // running and nothing will until a DBA runs it by hand and closes it.
  if (rec.handToDba && el >= approvedAt + 600) {
    push('info', 'Running on ' + rec.conn + '/' + rec.db + '…');
    push('err', 'The database refused the bot: ' + rec.handToDba + '.');
    const closed = ADMIN.manualClosed[rec.id];
    if (!closed) {
      mockHandOff(rec);
      push('info', 'Handed to a DBA — the bot may not run this itself. A DBA runs it manually, and you get a DM when they have.');
      aud('executor', 'Handed to a DBA to run manually');
      return { status: 'failed', awaitingDba: true, runMs: null, messages: msg, audit };
    }
    aud(closed.by, closed.completed ? 'Ran it manually' : 'Marked the hand-run failed');
    push(closed.completed ? 'ok' : 'err', closed.completed ? 'Run manually by ' + closed.by + '.' : 'A DBA could not run it: ' + closed.reason);
    return { status: closed.completed ? 'done' : 'failed', awaitingDba: false, runMs: null, messages: msg, audit };
  }
  // MOCK (M12c, 2026-11-13): a fleet run of two or more items fails its second
  // item, and a run that stops at the first failure skips the items after it.
  // The fleet run page then has a failure and a skip to show. Invented error.
  if (rec.mockSkip && el >= approvedAt + RUN_MS) {
    push('err', rec.mockSkip);
    return { status: 'rejected', runMs: null, messages: msg, audit, outcome: 'skipped' };
  }
  if (rec.mockFail && el >= approvedAt + RUN_MS) {
    push('info', 'Running on ' + rec.conn + '/' + rec.db + '…');
    push('err', rec.mockFail);
    return { status: 'failed', runMs: null, messages: msg, audit };
  }
  if (el < approvedAt + RUN_MS) {
    push('info', 'Running on ' + rec.conn + '/' + rec.db + '…');
    return { status: 'running', runMs: null, messages: msg, audit };
  }
  const runMs = RUN_MS + (rec.id.length * 7 % 300);
  // Where it ran (`ranOn`, CODE 2026-09-28 §4). A chosen node gets NO text line
  // from the server — the client prints it from `ranOn`; Auto keeps the
  // (2026-09-23 (e)) line: a read-only query with a healthy replica ran there.
  const reps = mockReplicasOf(rec.conn);
  const primaryName = (connRegistry().find(c => c.id === rec.conn) || {}).name || rec.conn;
  let ranOn;
  // CODE 2026-10-05 (e) §5.4: the stored choice is applied at RUN time, and only
  // while the requester is still a super-admin. Otherwise the run takes the
  // automatic route and the server logs a warning (no Messages line).
  const chosen = rec.runOn && mockUser() && mockUser().role === 'super' ? rec.runOn : null;
  const forcedRep = chosen === 'replica' ? (reps.find(x => x.id === rec.replicaId) || null) : null;
  if (chosen === 'replica' && !forcedRep) {
    push('err', 'That replica left rotation before the run — nothing ran.');
    return { status: 'failed', runMs: null, messages: msg, audit, ranOn: null };
  }
  if (forcedRep) {
    const r = forcedRep;
    const h = mockReplicaHealth(r.id);
    // Forced means no fallback: an unreachable replica fails the run.
    if (h.reason === 'unreachable') {
      push('err', r.name + ' is unreachable — nothing ran. Pick Auto or Primary to run it elsewhere.');
      return { status: 'failed', runMs: null, messages: msg, audit, ranOn: null };
    }
    ranOn = { kind: 'replica', name: r.name, forced: true, lagSeconds: h.lagSeconds };
  } else if (chosen === 'primary') {
    ranOn = { kind: 'primary', name: primaryName, forced: true, lagSeconds: null };
  } else {
    const hr = rec.tier === 'RO' ? reps.find(r => mockReplicaHealth(r.id).healthy) : null;
    if (hr) {
      const lag = mockReplicaHealth(hr.id).lagSeconds;
      push('info', 'Ran on a read replica, about ' + (lag == null || lag < 0.1 ? '0.1' : lag) + ' s behind the primary.');
      ranOn = { kind: 'replica', name: hr.name, forced: false, lagSeconds: lag };
    } else ranOn = { kind: 'primary', name: primaryName, forced: false, lagSeconds: null };
  }
  if (ranOn.forced) aud('you', 'Chose where it runs: ' + (ranOn.kind === 'primary' ? 'the primary' : ranOn.name));
  push('ok', 'Completed in ' + runMs + ' ms.');
  aud('executor', 'Ran with the ' + rec.tier + ' credential');
  return { status: 'done', runMs, messages: msg, audit, ranOn };
}
// Registers a hand-off in GET /admin/manual-runs the first time the request is
// seen in that state — the server writes it when the bot gives up.
function mockHandOff(rec) {
  if (ADMIN.manualRuns.some(x => x.id === rec.id)) return;
  const me = mockUser() || {};
  ADMIN.manualRuns = ADMIN.manualRuns.concat([{ id: rec.id, requester: { slackId: me.slackId || null, name: me.name || null },
    connectionId: rec.conn, databaseId: rec.db, tier: rec.tier, sql: rec.sql, reason: rec.justification,
    createdAt: new Date(rec.t0).toISOString(), escalatedAt: isoNow(), bundleId: rec.bundleId, refusal: rec.handToDba }]);
}

// MOCK of the driver-reported column types (real API: the cursor description,
// so aliases, expressions and modifiers come out right). Name-based here, which
// is all the deterministic mock generator can honestly claim to know.
function mockColTypes(cols) {
  const t = {};
  cols.forEach(c => {
    const n = String(c).toLowerCase();
    if (/^count|_count$|^n_|^total$/.test(n)) t[c] = 'int8';
    else if (/(^|_)id$/.test(n)) t[c] = 'int8';
    else if (/_at$|^when$|_date$/.test(n)) t[c] = 'timestamptz';
    else if (/amount|balance|price|fee|rate|volume/.test(n)) t[c] = 'numeric(18,8)';
    else if (/email/.test(n)) t[c] = 'varchar(120)';
    else if (/phone|msisdn/.test(n)) t[c] = 'varchar(20)';
    else if (/^is_|^has_|enabled|active$/.test(n)) t[c] = 'bool';
    else if (/status|tier|kind|type$/.test(n)) t[c] = 'varchar(24)';
    else if (/uuid|token|hash/.test(n)) t[c] = 'uuid';
    else t[c] = 'text';
  });
  return t;
}

// MOCK of multi-statement storage. The server stores ONE TABLE PER STATEMENT and
// `?statement=N` (1-based, default 1) picks one, answering with `statement` +
// `statementCount` (CODE brief 2026-08-20 §12–15). Before that a multi-statement
// run answered 409 and rendered nothing at all.
// The split has to be the real one (`qhSplitStatements`): a semicolon inside a
// string literal is not a statement boundary, and splitting on `;` would hand
// statement 2 a fragment of statement 1.
function mockStatements(sql) {
  const strip = window.qhStripComments || ((s) => s);
  const split = window.qhSplitStatements || ((s) => [s]);
  const parts = split(strip(String(sql || ''))).filter(s => String(s).trim());
  return parts.length ? parts : [String(sql || '')];
}
// MOCK of `statements[]` (CODE brief 2026-08-24): the array rides on EVERY
// result response and describes all N, because the open menu names the ones that
// are not on screen. Captured from the split that RAN, comments stripped and
// string literals KEPT — blanking them is the bug CODE caught on the live check
// (`SELECT 2 AS two, 'x' AS label` had come out as `SELECT 2 AS two, AS label`).
// `n` is authoritative: the client must read the field, not the array position.
// The whitespace collapse MIRRORS the server, which stores the snippet already
// single-line (no newline, tab or double space survives — their test asserts it,
// 2026-08-24 (b)). Do not add a second collapse on the render side.
function stmtLabels(texts) {
  return texts.map((t, i) => {
    const one = String(t).replace(/\s+/g, ' ').trim();
    const kw = (one.match(/^[a-z_]+/i) || [''])[0].toUpperCase();
    return { n: i + 1, kind: kw || 'SQL', snippet: one.length > 80 ? one.slice(0, 80) + '…' : one };
  });
}
function resultFor(rec, n) {
  const texts = mockStatements(rec.sql);
  const count = texts.length;
  const idx = Math.min(Math.max(parseInt(n || 1, 10) || 1, 1), count);
  // One cache entry per statement. A single-statement request keeps exactly the
  // shape it always had (`rec.result`), so nothing that reads it changes.
  if (count === 1) {
    if (!rec.result) {
      const cl = window.qhClassify ? window.qhClassify(rec.sql) : { tier: rec.tier };
      rec.result = window.qhMockResult(rec.sql, cl);
    }
  } else {
    if (!rec.results) rec.results = {};
    if (!rec.results[idx]) {
      const one = texts[idx - 1];
      const cl = window.qhClassify ? window.qhClassify(one) : { tier: rec.tier };
      rec.results[idx] = window.qhMockResult(one, cl);
    }
  }
  const r = count === 1 ? rec.result : rec.results[idx];
  if (r.kind !== 'table') return { kind: 'affected', affected: r.affected || 0, tier: r.tier, message: r.message || '', statement: idx, statementCount: count, statements: stmtLabels(texts) };
  // MOCK of the server's PII masking. Real API: rows are masked in the executor
  // before they are ever stored, and `unmasked: true` on POST /queries — a
  // super-admin capability — is what skips it. The flag belongs to the REQUEST,
  // so it comes back on the result and the UI states the truth about the rows it
  // is holding rather than the truth about what it asked for.
  const piiCols = (r.cols || []).filter(c => (window.QH_PII_CATALOG || {})[c]);
  const maskRow = (row) => {
    const o = { ...row };
    piiCols.forEach(c => { if (o[c] != null) o[c] = window.qhMaskValue(c, o[c]); });
    return o;
  };
  const page = (offset, count) => {
    const rows = r.slice(offset, count);
    return rec.unmasked ? rows : rows.map(maskRow);
  };
  return {
    kind: 'table', cols: r.cols || [], piiCols: r.piiCols || piiCols,
    // Null once there is more than one statement, as the server sends it — the
    // driver reports types for the statement it is executing, not for a set.
    // Column tooltips fall back to the schema cache, which is per database.
    colTypes: count > 1 ? null : (r.colTypes || mockColTypes(r.cols || [])),
    // This statement's OWN row count. The request's row_count is the sum across
    // statements and would page the grid past the end of this table.
    total: r.total || 0, truncated: !!r.truncated, unmasked: !!rec.unmasked,
    statement: idx, statementCount: count,
    statements: stmtLabels(texts),
    slice: page,
    // Real API pulls windows beyond the first page from /queries/:id/rows,
    // carrying the same ?statement=N.
    fetchPage: (offset, cnt) => mockDelay(() => page(offset, cnt), 220),
  };
}

// MOCK: CSV/XLSX download. The real endpoints stream a server-built file; here
// we hand the browser a data: URL built from the mock rows (both as CSV).
function resultDataUrl(id, statement) {
  const rec = MOCK.requests[id];
  if (!rec) return 'data:text/csv,';
  const r = resultFor(rec, statement);
  if (r.kind !== 'table') return 'data:text/csv;charset=utf-8,' + encodeURIComponent('affected\n' + (r.affected || 0));
  const cap = Math.min(r.total, 5000);
  const esc = (v) => { const s = String(v == null ? '' : v); return /[",\n]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s; };
  const lines = [r.cols.join(',')].concat(r.slice(0, cap).map(row => (Array.isArray(row) ? row : r.cols.map(c => row[c])).map(esc).join(',')));
  return 'data:text/csv;charset=utf-8,' + encodeURIComponent(lines.join('\n'));
}

// ---------- Schema (built from the deterministic mock generators) ----------
function schemaPayload(connId, dbId) {
  const { conn, db } = targetOf(connId, dbId);
  if (!conn || !db) return { tables: [], views: [] };
  const schema = window.qhSchemaFor ? window.qhSchemaFor(conn, db) : 'public';
  const tbl = (name) => ({ name, schema, columns: window.qhColumnsFor(name), indexes: window.qhIndexesFor(name), approxRows: window.qhApproxRows(name) });
  // MOCK: the first table of each database carries a table comment and a
  // comment on its first column (P2.4), so the hover, the tree tip and the
  // grid header show one. The real route sends `comment` only when it is set.
  const withComment = (t, i) => {
    if (i !== 0) return t;
    const columns = (t.columns || []).map((c, j) => (j === 0 ? { ...c, comment: 'Mock column comment: the row id.' } : c));
    return { ...t, columns, comment: 'Mock table comment: one row per record.' };
  };
  // MOCK: a table with partitions in MOCK_OBJECTS carries the count and the
  // key, as the real route sends them for a partitioned table only.
  const objs = MOCK_OBJECTS[connId + '/' + dbId];
  const withParts = (t) => {
    const info = objs && objs.parents && objs.parents[t.name];
    return info ? { ...t, partitionCount: info.count, partitionKey: info.key } : t;
  };
  return {
    tables: (db.tables || []).map(tbl).map(withComment).map(withParts),
    views: (window.qhViewsFor ? window.qhViewsFor(db.id) : []).map(v => ({ name: v, schema, columns: window.qhColumnsFor(v), indexes: [], approxRows: window.qhApproxRows(v) })),
    ...mockSchemaStamp(db),
  };
}

// MOCK: GET .../objects (2026-12-10). Sequences, triggers, types and
// partitions for three databases, so every folder state renders: payments has
// all three folders, analytics has partitions (one nested level) and a type,
// ReportingDW has SQL Server partitions, a table trigger and a database
// trigger. Every other database answers empty lists, so its folders hide.
const MOCK_OBJECTS = {
  'prod-main/payments': {
    sequences: [
      { s: 'public', n: 'transactions_id_seq', type: 'bigint', start: '1', inc: '1', min: '1', max: '9223372036854775807', cycle: false },
      { s: 'billing', n: 'invoice_no_seq', type: 'integer', start: '1000', inc: '1', min: '1000', max: '2147483647', cycle: false },
    ],
    triggers: [
      { s: 'public', n: 'trg_transactions_audit', table: 'transactions', timing: 'AFTER', events: 'INSERT OR UPDATE OR DELETE', enabled: true, level: 'row', fn: 'audit.log_change' },
      { s: 'billing', n: 'trg_invoices_touch', table: 'invoices', timing: 'BEFORE', events: 'UPDATE', enabled: false, level: 'row', fn: 'billing.touch_updated_at' },
    ],
    types: [
      { s: 'public', n: 'payment_status', kind: 'enum', summary: "'pending', 'settled', 'failed', 'refunded'" },
      { s: 'billing', n: 'money_amount', kind: 'domain', summary: 'numeric(18,2) NOT NULL' },
    ],
    partitions: [],
  },
  'prod-main/analytics': {
    parents: { events: { count: 2, key: 'RANGE (created_at)' } },
    sequences: [],
    triggers: [],
    types: [{ s: 'public', n: 'event_window', kind: 'range', summary: 'timestamp with time zone' }],
    partitions: [
      { ps: 'public', pt: 'events', s: 'public', n: 'events_2026', num: null, bound: "FOR VALUES FROM ('2026-01-01') TO ('2027-01-01')", rows: 1840000, bytes: 412000000, sub: true },
      { ps: 'public', pt: 'events', s: 'public', n: 'events_default', num: null, bound: 'DEFAULT', rows: 120, bytes: 65536, sub: false },
      { ps: 'public', pt: 'events_2026', s: 'public', n: 'events_2026_h1', num: null, bound: "FOR VALUES FROM ('2026-01-01') TO ('2026-07-01')", rows: 910000, bytes: 205000000, sub: false },
      { ps: 'public', pt: 'events_2026', s: 'public', n: 'events_2026_h2', num: null, bound: "FOR VALUES FROM ('2026-07-01') TO ('2027-01-01')", rows: 930000, bytes: 207000000, sub: false },
    ],
  },
  'reporting-mssql/ReportingDW': {
    parents: { FactTrades: { count: 3, key: null } },
    sequences: [{ s: 'dbo', n: 'TradeNo', type: 'bigint', start: '1', inc: '1', min: '1', max: '9223372036854775807', cycle: false }],
    triggers: [
      { s: 'dbo', n: 'trg_AuditLog_NoDelete', table: 'AuditLog', timing: 'INSTEAD OF', events: 'DELETE', enabled: true, level: 'statement', fn: null },
      { s: '', n: 'ddl_BlockDrop', table: null, timing: 'AFTER', events: 'DROP_TABLE', enabled: true, level: 'database', fn: null },
    ],
    types: [{ s: 'dbo', n: 'TradeList', kind: 'table', summary: 'TradeId bigint, Qty decimal' }],
    partitions: [
      { ps: 'dbo', pt: 'FactTrades', s: 'dbo', n: '1', num: 1, bound: "<= 2025-12-31", rows: 5200000, bytes: 880000000, sub: false },
      { ps: 'dbo', pt: 'FactTrades', s: 'dbo', n: '2', num: 2, bound: "<= 2026-06-30", rows: 2600000, bytes: 440000000, sub: false },
      { ps: 'dbo', pt: 'FactTrades', s: 'dbo', n: '3', num: 3, bound: null, rows: 2400000, bytes: 410000000, sub: false },
    ],
  },
};
function mockObjectsPayload(connId, dbId) {
  const o = MOCK_OBJECTS[connId + '/' + dbId] || {};
  const copy = (k) => (o[k] || []).map(x => ({ ...x }));
  return { sequences: copy('sequences'), triggers: copy('triggers'), types: copy('types'), partitions: copy('partitions'),
    truncated: {}, supported: { partitions: true, sequences: true, triggers: true, types: true } };
}

// MOCK: the seed never changes, so the signature is the table count and the
// snapshot time is the top of the current hour, as the hourly sync stamps it.
function mockSchemaStamp(db) {
  const at = new Date(); at.setMinutes(0, 0, 0);
  return { snapshotAt: at.toISOString(), sig: String((db && db.tables || []).length) };
}

// MOCK: the standard reports (row 9.6), built from the same seed as /schema.
// The size of a table is its row estimate times a fixed row width, so the
// order is stable. The shapes and the notes follow web/catalog_reports.py.
const MOCK_REPORT_TITLES = { 'largest-tables': 'Largest tables', 'largest-indexes': 'Indexes by table size', 'schema-summary': 'Schema summary' };
function mockCatalogReport(connId, dbId, name) {
  const { conn, db } = targetOf(connId, dbId);
  if (!db) return mockFail('Refused: the database is unknown, or you have no grant for it.', 404, 'not_found');
  if (!MOCK_REPORT_TITLES[name]) return mockFail('No such report. Use largest-tables, largest-indexes, schema-summary.', 404, 'not_found');
  const p = schemaPayload(connId, dbId);
  const bytesOf = (rows) => (rows == null ? null : rows * 180 + 16384);
  const desc = (a, b) => (a == null) - (b == null) || (b || 0) - (a || 0);
  const tables = (p.tables || []).map(t => ({ schema: t.schema, name: t.name, kind: 'table', rows: t.approxRows,
    bytes: bytesOf(t.approxRows), indexes: (t.indexes || []).length, partitions: null, ix: t.indexes || [] }));
  let rows;
  if (name === 'largest-tables') {
    rows = tables.map(({ ix, ...t }) => t).sort((a, b) => desc(a.bytes, b.bytes) || a.name.localeCompare(b.name));
  } else if (name === 'largest-indexes') {
    rows = [];
    tables.forEach(t => t.ix.forEach(i => rows.push({ schema: t.schema, table: t.name, name: i.name,
      definition: 'CREATE ' + (i.unique ? 'UNIQUE ' : '') + 'INDEX ' + i.name + ' ON ' + t.schema + '.' + t.name + ' USING btree (' + (i.cols || []).join(', ') + ')',
      unique: !!i.unique, primary: !!i.pk, columns: i.cols || [], tableBytes: t.bytes })));
    rows.sort((a, b) => desc(a.tableBytes, b.tableBytes) || a.table.localeCompare(b.table) || a.name.localeCompare(b.name));
  } else {
    const by = {};
    const row = (s) => (by[s] = by[s] || { schema: s, tables: 0, views: 0, functions: 0, bytes: null, rows: null });
    tables.forEach(t => { const s = row(t.schema); s.tables++; s.bytes = (s.bytes || 0) + t.bytes; s.rows = (s.rows || 0) + t.rows; });
    (p.views || []).forEach(v => { row(v.schema).views++; });
    (db.functions || []).forEach(f => { row(f.s || (p.tables[0] || {}).schema || 'public').functions++; });
    rows = Object.values(by).sort((a, b) => desc(a.bytes, b.bytes) || a.schema.localeCompare(b.schema));
  }
  return { report: name, title: MOCK_REPORT_TITLES[name], engine: (conn && conn.engineId) || 'postgres',
    snapshotAt: p.snapshotAt || null, sizes: tables.length > 0, total: rows.length, truncated: rows.length > 500,
    rows: rows.slice(0, 500),
    notes: name === 'largest-indexes' ? ['The snapshot does not hold the size of an index. The list shows each index with the size of its table, largest table first.'] : [] };
}

// The approver has to see WHERE the statement will run, not only against which
// alias — so the queue payload carries the target's registry tags, resolved
// server-side (a client cannot be trusted to join them, and a stale join here
// would put the wrong cloud next to a DROP).
// Registry-tag rules, mirrored from the server: lower-case keys matching
// ^[a-z][a-z0-9_-]{0,31}$ (they become search tokens, so a key with a space
// could not be typed back), at most 24 keys, 120 characters per value, and an
// empty value drops its key rather than storing a blank.
function mockNormTags(bag) {
  const out = {};
  const keys = Object.keys(bag || {});
  if (keys.length > 24) return { error: 'At most 24 tags per connection.' };
  for (const raw of keys) {
    const k = String(raw).toLowerCase();
    const v = bag[raw] == null ? '' : String(bag[raw]).trim();
    if (!v) continue;
    if (!/^[a-z][a-z0-9_-]{0,31}$/.test(k)) return { error: 'Invalid tag key “' + raw + '” — letters, digits, - and _ only, starting with a letter.' };
    if (v.length > 120) return { error: 'Tag “' + k + '” is longer than 120 characters.' };
    out[k] = v;
  }
  return { tags: out };
}

function connTagsOf(id) {
  const c = connRegistry().find(x => x.id === id);
  return c ? { ...(c.tags || {}) } : {};
}

// ---------- The mock client ----------
// The AI assistant of the prototype: on, with one invented provider that has a
// key. Nothing here is a real key.
// Team id -> [{ provider, group, createdAt, createdBy }] (adminTeamIdpGroups).
const MOCK_TEAM_IDP_GROUPS = {};
const MOCK_AI = {
  settings: { enabled: true, defaultProvider: 1, defaultModel: '', userModelChoice: false, effort: '',
    instructions: '', maxCallsPerHour: 30, timeoutSec: 180, schemaMaxTables: 200 },
  providers: [{ id: 1, name: 'Anthropic', kind: 'anthropic', baseUrl: null, models: ['claude-opus-5-5', 'claude-haiku-5-5'],
    supportsTools: true, enabled: true, keySet: true, keySetBy: 'U0EXAMPLE001', keySetAt: '2026-11-14T09:00:00+00:00' }],
  audience: [{ id: 1, kind: 'role', value: 'super_admin', createdBy: 'migration 211' }],
};
function mockAiView() {
  const s = MOCK_AI.settings;
  const def = MOCK_AI.providers.find(p => p.id === s.defaultProvider);
  const ready = !!(s.enabled && def && def.enabled && def.keySet && def.models.length);
  return {
    settings: { ...s }, providers: MOCK_AI.providers.map(p => ({ ...p, models: p.models.slice() })),
    presets: [{ name: 'Anthropic', kind: 'anthropic', baseUrl: null, models: ['claude-opus-5-5', 'claude-sonnet-5-5', 'claude-haiku-5-5'] },
      { name: 'OpenAI', kind: 'openai', baseUrl: 'https://api.openai.com/v1', models: [] },
      { name: 'Other', kind: 'openai', baseUrl: '', models: [] }],
    efforts: ['', 'low', 'medium', 'high', 'xhigh', 'max'],
    ready, notReady: ready ? null : 'The assistant is off.', anthropicSdk: true,
    audience: { rules: MOCK_AI.audience.map(r => ({ ...r })), count: MOCK_AI.audience.length ? 2 : 0,
      roles: { super_admin: 'Super-admins', dba: 'DBAs', admin: 'Admins', approver: 'Approvers' } },
  };
}

// MOCK: the server copy of the open tabs and the preferences, per kind, for this
// page only. Same contract as GET/PUT/DELETE /api/me/workspace/{kind}.
const MOCK_WS_STORE = { workspace: null, prefs: null };
const MOCK_WS_KINDS = ['workspace', 'prefs'];
function mockWsGet(kind) {
  if (MOCK_WS_KINDS.indexOf(kind) === -1) return mockFail('Unknown kind.', 400, 'bad_request');
  const row = MOCK_WS_STORE[kind];
  return mockDelay(() => row
    ? { enabled: true, data: JSON.parse(JSON.stringify(row.data)), version: row.version, updatedAt: row.updatedAt }
    : { enabled: true, data: null, version: 0 }, 80);
}
function mockWsPut(kind, data, baseVersion) {
  if (MOCK_WS_KINDS.indexOf(kind) === -1) return mockFail('Unknown kind.', 400, 'bad_request');
  const row = MOCK_WS_STORE[kind];
  const now = row ? row.version : 0;
  if ((Number(baseVersion) || 0) !== now) {
    return mockFail('The server copy changed.', 409, 'version_conflict',
      { body: { version: now, data: row ? JSON.parse(JSON.stringify(row.data)) : null, updatedAt: row ? row.updatedAt : null } });
  }
  if (JSON.stringify(data).length > 256 * 1024) return mockFail('Too large.', 413, 'too_large');
  const next = { data: JSON.parse(JSON.stringify(data)), version: now + 1, updatedAt: isoNow() };
  MOCK_WS_STORE[kind] = next;
  return mockDelay({ version: next.version, updatedAt: next.updatedAt }, 80);
}
function mockWsDelete(kind) {
  if (MOCK_WS_KINDS.indexOf(kind) === -1) return mockFail('Unknown kind.', 400, 'bad_request');
  MOCK_WS_STORE[kind] = null;
  return mockDelay(null, 60);
}

const qhApi = {
  // ---- auth / identity ----
  me: () => mockDelay(null, 90).then(() => {
    const u = mockUser();
    if (!u) return mockFail('Not signed in.', 401, 'unauthenticated');
    return { user: u, displayTz: 'Europe/Istanbul',
      // Whether this deployment has Slack at all — the same value the backend
      // gates every Slack path on. The default install profile has none, and
      // three strings in the UI used to claim approvals run there regardless.
      // Flip it (or Tweaks → Access → "No Slack") to see the other copy.
      slackEnabled: true,
      // `isDba` (PR 260): true for a super-admin and for a DBA. A session saved
      // with `isDba: false` stands for a scoped or temporary admin.
      admin: { canApprove: u.role !== 'developer', role: u.role, connections: ['*'],
        ...(u.level ? { level: u.level } : null),
        isDba: u.role === 'super' || (u.role === 'dba' && (mockSession() || {}).isDba !== false) } };
  }),
  providers: () => mockDelay({
    // Three kinds, on purpose: Slack, a company IdP (`kind:'oauth'`, its own
    // button and its own /start since 2026-08-14) and local accounts. A mock with
    // Slack alone cannot show the defect that round fixed — every oauth provider
    // rendering as one Slack button.
    providers: [
      { id: 'slack', kind: 'oauth', label: 'Sign in with Slack' },
      { id: 'entra', kind: 'oauth', label: 'Sign in with company SSO' },
      { id: 'local', kind: 'password', label: 'Local account' },
    ],
    orgLabel: (window.qhBrand ? window.qhBrand().org : null),
  }, 120),
  // MOCK: any non-empty password is accepted. A username matching a mock
  // person signs in as them (so the developer / DBA / super views are reachable).
  localLogin: (username, password) => mockDelay(null, 420).then(() => {
    if (!password) return mockFail('Enter your password.', 401, 'invalid_credentials');
    const key = String(username).toLowerCase().replace(/\s+/g, '.');
    if (password === 'wrong') return mockFail('Wrong username or password.', 401, 'invalid_credentials');
    mockSignIn(MOCK_USERS[key] ? key : 'dana.kaur');
    return { ok: true };
  }),
  localChangePassword: (cur, next) => mockDelay(null, 380).then(() => {
    if (!cur) return mockFail('Enter your current password.', 400, 'bad_request');
    if (String(next).length < 8) return mockFail('New password must be at least 8 characters.', 400, 'bad_request');
    mockSignOut();   // real server revokes every session → back to login
    return { ok: true };
  }),
  signout: () => { mockSignOut(); return mockDelay({ ok: true }, 60); },
  workspaceGet: (kind) => mockWsGet(kind),
  workspacePut: (kind, data, baseVersion) => mockWsPut(kind, data, baseVersion),
  workspaceDelete: (kind) => mockWsDelete(kind),
  // The full feed shape of GET /changelog. English only, as an admin.
  changelog: (lang) => mockDelay({ lang: 'en', languages: ['en'], ui: {}, isAdmin: true, releases: MOCK_CHANGELOG }, 200),
  // The prototype has no media route. The repo folder of the screenshots stands in.
  changelogMediaUrl: (name) => '../docs/whatsnew/' + encodeURIComponent(name || ''),

  // ---- targets / schema ----
  // WHO asks decides what ships (CODE brief 2026-08-21 §3): the route branches
  // `list_all()` for an admin and `list_enabled()` for everyone else, so a
  // developer never receives a disabled target at all — the `.qh-conn-off`
  // marker in the tree is a thing only an admin can ever see. An admin gets the
  // retired aliases, flagged and last, because saved queries and history still
  // reference them. `host` is display-only — the endpoint the sidebar shows on
  // hover when it lists databases instead of servers.
  connections: () => mockDelay(() => {
    // `host` / `port` ship to EVERY caller (CODE_TO_DESIGN_BRIEF 2026-08-15 (b)):
    // the loop that builds this payload is grant-filtered, so it can only carry
    // the address of a machine the caller already reads and writes through us,
    // and the credentials are per-target and held by the bot. The account-class
    // tags stay admin-only — an account id is not an address anyone pastes into a
    // ticket or a psql line, so that argument does not carry them.
    const adminView = !!(mockUser() && mockUser().role !== 'developer');
    const superView = !!(mockUser() && mockUser().role === 'super');
    const narrowTags = (t) => {
      const o = {};
      if (t.provider) o.provider = t.provider;
      if (t.service) o.service = t.service;
      return o;
    };
    // A replica is never a target anyone picks: every list shows the primary.
    return { connections: connRegistry().filter(c => !c.replicaOf && (adminView || c.enabled !== false)).map(c => ({
    id: c.id, name: c.name, engine: c.engine, env: c.env, autoApproveRO: c.autoApproveRO,
    disabled: c.enabled === false,
    // AI per connection (2026-11-20): false hides the AI button for this connection.
    aiAllowed: c.aiAllowed !== false,
    host: c.host, port: c.port,
    // Registry tags, read-only: which cloud runs this machine, which service of
    // theirs, and — for an admin — the account it is billed to. Display-only, and
    // it ships on this payload because the sidebar and the results header both
    // have to say where a query ran without a second round trip.
    tags: adminView ? { ...(c.tags || {}) } : narrowTags(c.tags || {}),
    // The tree, the autocomplete and drag-insert all read the table list off
    // THIS payload (`tableRefs`, falling back to bare `tables`) — the schema
    // endpoint only fills in columns/indexes when a node is opened. The real
    // GET /connections must carry it too, or the tree renders empty databases.
    // `functions` + `functionRefs` as the server sends them: the bare names for
    // autocomplete, and schema, kind, arguments and return type for the tree.
    databases: c.databases.map(d => {
      const seed = targetOf(c.id, d.id).db || {};
      const fns = seed.functionRefs || [];
      return { ...d, tables: seed.tables || [], functions: fns.map(f => f.n), functionRefs: fns.map(f => ({ ...f })),
        autoApproveRO: d.tier === 'RO' && c.env !== 'production' ? true : undefined };
    }),
    // Runs on (CODE 2026-09-28 §1): super-admins only, Postgres only, only
    // replicas in rotation — absent for everyone and everything else.
    ...(() => { const reps = superView ? mockReplicasOf(c.id) : [];
      return reps.length ? { replicas: reps.map(r => ({ id: r.id, name: r.name })) } : null; })(),
  })) };
  }),
  // GET /connections/{id}/replicas — health for the Runs on menu, read when it
  // opens. Super-admin only; the lag and the reason are the server's words.
  connectionReplicas: (connId) => mockDelay(() => {
    if (!(mockUser() && mockUser().role === 'super')) return mockFail('Only a super-admin can choose where a query runs.', 403, 'forbidden');
    return { replicas: mockReplicasOf(connId).map(r => ({ id: r.id, name: r.name, ...mockReplicaHealth(r.id) })) };
  }, 420),
  schema: (conn, dbn) => mockDelay(() => schemaPayload(conn, dbn), 260),
  objects: (conn, dbn) => mockDelay(() => {
    const { db } = targetOf(conn, dbn);
    return db ? mockObjectsPayload(conn, dbn) : mockFail('Refused: the database is unknown, or you have no grant for it.', 404, 'not_found');
  }, 200),
  schemaStamp: (conn, dbn) => mockDelay(() => {
    const { db } = targetOf(conn, dbn);
    return db ? mockSchemaStamp(db) : mockFail('Refused: the database is unknown, or you have no grant for it.', 404, 'not_found');
  }, 80),
  // GET .../columns?table= — MOCK: answers from the same seed as schema(), by
  // bare or schema-qualified name; 404 for anything else, as the server does.
  tableColumns: (conn, dbn, table) => mockDelay(() => {
    const want = String(table || '').toLowerCase();
    const p = schemaPayload(conn, dbn);
    const hit = [...(p.tables || []), ...(p.views || [])]
      .find(t => t.name.toLowerCase() === want || (t.schema + '.' + t.name).toLowerCase() === want);
    if (!hit) return mockFail('No such table.', 404, 'not_found');
    return { table, columns: (hit.columns || []).map(c => ({ name: c.name, type: c.type })) };
  }, 180),
  roles: (conn) => mockDelay(() => {
    if (!mockUser() || mockUser().role !== 'super') return mockFail('Super-admin only.', 403, 'forbidden');
    return { roles: window.qhServerRoles ? window.qhServerRoles(conn) : [] };
  }, 240),
  // Roles and grants page (2026-12-10). A ClickHouse or Athena connection gets
  // the 501 of the server. Every other connection reads one fixed set per engine.
  rolesDetail: (conn, db) => mockDelay(() => {
    if (!mockUser() || mockUser().role !== 'super') return mockFail('Super-admin only.', 403, 'forbidden');
    const c = connRegistry().find(x => x.id === conn);
    if (!c) return mockFail('Unknown connection.', 404, 'not_found');
    if (c.engineId !== 'postgres' && c.engineId !== 'mssql') {
      return mockFail('Roles and grants are not available for this engine.', 501, 'unsupported');
    }
    return mockRolesDetail(c.engineId, db || c.defaultDatabase || 'app');
  }, 260),

  // POST /queries/draft — reserves the id a new tab will submit under, so the
  // number is quotable before there is anything to submit. Same auth gates as
  // submitting; an unclaimed draft is reaped server-side.
  importUpload: (file, o) => {
    if (!mockUser()) return mockFail('Not signed in.', 401, 'unauthenticated');
    const name = (file && file.name) || 'data.csv';
    const xlsx = /\.xlsx$/i.test(name);
    const read = xlsx ? Promise.resolve('id,name,joined\n1,Ann Example,2025-01-02\n2,Bob Example,2025-02-03\n')
      : (file && file.text ? file.text() : Promise.resolve(String(file || '')));
    return read.then(text => mockDelay(() => {
      const id = 'upl_mock_' + (++MOCK_IMPORTS.seq) + '_abcdefgh';
      MOCK_IMPORTS.uploads[id] = { text, filename: name, kind: xlsx ? 'xlsx' : 'csv',
        delimiter: (o && o.delimiter) || 'comma', sheet: o && o.sheet };
      return mockImportPreview(id);
    }));
  },
  importPreview: (uploadId, delimiter) => mockDelay(() => {
    const u = MOCK_IMPORTS.uploads[uploadId];
    if (u) u.delimiter = delimiter || 'comma';
    return mockImportPreview(uploadId);
  }),
  importDrop: (uploadId) => mockDelay(() => { delete MOCK_IMPORTS.uploads[uploadId]; return null; }),
  importSubmit: (body) => mockDelay(() => {
    if (!MOCK_IMPORTS.uploads[body.uploadId]) return mockFail('The upload is gone. It expires after one hour. Upload the file again.', 404, 'not_found');
    if (/\./.test(body.table || '')) return mockFail('Refused: give one table name with letters, digits and underscores. The schema is always dba.', 422, 'import_invalid');
    const p = mockImportPreview(body.uploadId);
    delete MOCK_IMPORTS.uploads[body.uploadId];
    return { id: ++MOCK_IMPORTS.seq, status: 'pending', table: 'dba.' + body.table, rowCount: p.rowCount, adminsNotified: true };
  }),
  importStatus: (id) => mockDelay({ id: Number(id), status: 'pending', table: 'dba.imported', database: 'app', rowCount: 0, insertedRows: null, error: null }),
  reserveDraft: () => mockDelay(() => {
    if (!mockUser()) return mockFail('Not signed in.', 401, 'unauthenticated');
    const id = nextQid();
    MOCK.drafts[id] = Date.now();
    return { id };
  }, 140),

  // ---- saved / history / sessions / scheduled ----
  saved: () => mockDelay(() => ({ saved: MOCK.savedSrv.map(s => ({ ...s, connectionState: connStateFor(s.connectionId) })) })),
  // Same search as the server: `f` = { q, since, until }, dates as local days.
  history: (n, f) => mockDelay(() => {
    mockSeedLifecycle();
    const rows = (window.QH_HISTORY || []).map((h, i) => ({
      id: h.id, sql: h.sql, connectionId: h.conn, databaseId: h.db, tier: h.tier, status: h.status,
      rowCount: h.rows, approver: h.approver, createdAt: isoAgo(1000 * 60 * (2 + i * 37)),
      // Some runs have a duration, so the row meta shows one.
      durationMs: h.status === 'done' ? [850, 1240, 65000, 4300][i % 4] : null,
      // The server sends `outcome` on every row: a refusal is `denied`.
      outcome: h.status === 'rejected' ? 'denied' : null,
      connectionState: connStateFor(h.conn), awaitingDba: false,
      defaultSchema: mockHistSchema(h),
      // One forced run in a super-admin's history, so the badge is on screen.
      ranOn: h.id === 'h1' && mockUser() && mockUser().role === 'super'
        ? { kind: 'primary', name: h.conn, forced: true, lagSeconds: null } : null,
    }));
    // MOCK (CODE 2026-09-23 §5): a hand-off stays `failed` + `awaitingDba`
    // until a DBA closes it — and its stored text has the password hidden.
    const mr = MOCK_HIST_HANDOFF, closed = ADMIN.manualClosed[mr.id];
    rows.splice(1, 0, { ...mr, status: closed ? (closed.completed ? 'done' : 'failed') : 'failed', awaitingDba: !closed,
      outcome: null, connectionState: connStateFor(mr.connectionId) });
    // The requests of the lifecycle seed and every request this session submitted
    // (newest first), with the status and outcome the status call would give now.
    const live = Object.keys(MOCK.requests).map(k => MOCK.requests[k])
      .filter(r => !rows.some(x => x.id === r.id))
      .sort((a, b) => b.t0 - a.t0)
      .map(r => {
        const st = statusOf(r);
        return { id: r.id, sql: r.sql, connectionId: r.conn, databaseId: r.db, tier: r.tier, status: st.status,
          rowCount: null, approver: st.status === 'pending' || st.status === 'rejected' ? null : 'dba.amara',
          createdAt: new Date(r.t0).toISOString(), outcome: st.outcome || null, awaitingDba: !!st.awaitingDba,
          connectionState: connStateFor(r.conn), ranOn: null, durationMs: null, defaultSchema: r.defaultSchema || null };
      });
    let all = [...rows, ...live].sort((a, b) => (a.createdAt < b.createdAt ? 1 : a.createdAt > b.createdAt ? -1 : 0));
    const q = f && f.q != null ? String(f.q).trim().toLowerCase() : '';
    if (q) {
      const idm = /^#?([0-9]{1,18})$/.exec(q);
      all = all.filter(h => String(h.sql || '').toLowerCase().includes(q) ||
        String(h.databaseId || '').toLowerCase().includes(q) ||
        (idm && String(h.id) === idm[1]));
    }
    const day = h => { const d = new Date(h.createdAt || 0); return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0'); };
    if (f && f.since) all = all.filter(h => day(h) >= f.since);
    if (f && f.until) all = all.filter(h => day(h) <= f.until);
    if (f && f.since && f.until && f.until < f.since) return mockFail('The end date is before the start date.', 400, 'bad_request');
    return { history: typeof n === 'number' ? all.slice(0, Math.max(1, Math.min(n, 200))) : all };
  }),
  saveSnippet: (b) => mockDelay(() => {
    // No name: the server names it after the start of the SQL (mapping.saved_entry).
    // The server keeps one row per SQL, connection and database, and a repeat
    // with no name keeps the old name (favorites.add).
    const sql = String(b.sql || '').trim();
    const same = MOCK.savedSrv.find(s => s.sql === sql && s.connectionId === b.connectionId && s.databaseId === b.databaseId);
    const name = (b.name || '').trim() || (same && same.name) || (sql.slice(0, 40) + (sql.length > 40 ? '…' : ''));
    const row = { id: same ? same.id : mockId('srv'), name, connectionId: b.connectionId, databaseId: b.databaseId, defaultSchema: b.defaultSchema || null, sql };
    if (!same && MOCK.savedSrv.length >= 50) return mockFail('You have 50 saved queries, which is the limit. Delete one, then save again.', 409, 'saved_full');
    MOCK.savedSrv = [row, ...MOCK.savedSrv.filter(s => s.id !== row.id && !(s.name === row.name && s.connectionId === row.connectionId && s.databaseId === row.databaseId))];
    return row;
  }),
  deleteSnippet: (id) => mockDelay(() => { MOCK.savedSrv = MOCK.savedSrv.filter(s => s.id !== id); return null; }),
  editorSnippets: () => mockDelay(() => ({ snippets: MOCK.editorSnippets.slice(), canDeleteShared: false })),
  objectDdl: (conn, dbn, name) => mockDelay(() => (String(name || '').trim()
    ? { name, kind: 'table', built: true, ddl: 'CREATE TABLE ' + name + ' (\n    id bigint NOT NULL,\n    CONSTRAINT pk PRIMARY KEY (id)\n);' }
    : mockFail('Enter an object name.', 422, 'invalid'))),
  catalogReport: (conn, dbn, name) => mockDelay(() => mockCatalogReport(conn, dbn, name), 220),
  createEditorSnippet: (b) => mockDelay(() => {
    if (MOCK.editorSnippets.some(x => x.mine && x.key === b.key)) return mockFail('You have a snippet with the key ' + b.key + '. Use a different key.', 409, 'duplicate_key');
    const row = { id: mockId('snp'), key: b.key, description: b.description || null, body: b.body, engine: b.engine || null,
      folder: b.folder || null, shared: !!b.shared, mine: true, owner: null, updatedAt: new Date().toISOString() };
    MOCK.editorSnippets = [...MOCK.editorSnippets, row];
    return row;
  }),
  updateEditorSnippet: (id, b) => mockDelay(() => {
    const old = MOCK.editorSnippets.find(x => x.id === id && x.mine);
    if (!old) return mockFail('No such snippet of yours.', 404, 'not_found');
    if (MOCK.editorSnippets.some(x => x.mine && x.id !== id && x.key === b.key)) return mockFail('You have a snippet with the key ' + b.key + '. Use a different key.', 409, 'duplicate_key');
    const row = { ...old, key: b.key, description: b.description || null, body: b.body, engine: b.engine || null,
      folder: b.folder || null, shared: !!b.shared, updatedAt: new Date().toISOString() };
    MOCK.editorSnippets = MOCK.editorSnippets.map(x => (x.id === id ? row : x));
    return row;
  }),
  deleteEditorSnippet: (id) => mockDelay(() => {
    if (!MOCK.editorSnippets.some(x => x.id === id && x.mine)) return mockFail('No such snippet of yours.', 404, 'not_found');
    MOCK.editorSnippets = MOCK.editorSnippets.filter(x => x.id !== id);
    return null;
  }),
  sessions: () => mockDelay(() => ({ sessions: MOCK.sessionsSrv.slice() })),
  saveSessionSrv: (b) => mockDelay(() => {
    const row = { id: mockId('ses'), name: b.name, dest: 'server', savedAt: Date.now(),
      tabs: (b.tabs || []).map(t => ({ name: t.name, sql: t.sql, conn: t.connectionId, db: t.databaseId })) };
    MOCK.sessionsSrv = [row, ...MOCK.sessionsSrv.filter(s => s.name !== row.name)];
    return row;
  }),
  deleteSessionSrv: (id) => mockDelay(() => { MOCK.sessionsSrv = MOCK.sessionsSrv.filter(s => s.id !== id); return null; }),
  scheduled: () => mockDelay(() => ({ scheduled: MOCK.scheduled.slice() })),
  cancelScheduledSrv: (id) => mockDelay(() => { MOCK.scheduled = MOCK.scheduled.filter(s => s.id !== id); return null; }),

  // ---- submit / track / results ----
  submit: (body) => mockDelay(() => {
    if (ADMIN.kill.enabled) return mockFail('The kill switch is on. No query can run.', 503, 'kill_switch');
    if (QH_MOCK_REDACTED.test(body.sql || '')) return mockFail(QH_MOCK_REDACTED_MSG, 422, 'validation');
    // A lapsed grant is its OWN code with the date as a field — not the same 403
    // as "you were never allowed here" (CODE brief 2026-08-21 (b)). The prose
    // stays in `message` for anywhere that only prints it.
    const exp = MOCK_EXPIRED_GRANT[body.connectionId];
    if (exp) {
      const nice = new Date(exp + 'T00:00:00').toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric' });
      return mockFail('Your access to ' + body.connectionId + ' expired on ' + nice + '. Ask an admin to extend it.',
        403, 'access_expired', { expiredOn: exp });
    }
    // Unmasked results are a super-admin capability and THIS is the gate; the UI
    // showing the switch to no one else is a courtesy, not the protection.
    if (body.unmasked && !(mockUser() && mockUser().role === 'super')) {
      return mockFail('Unmasked results are available to super-admins only.', 403, 'forbidden');
    }
    // Runs on (CODE 2026-09-28 §3) — the server is the gate here too.
    if (body.runOn && body.runOn !== 'auto') {
      if (!(mockUser() && mockUser().role === 'super')) return mockFail('Only a super-admin can choose where a query runs.', 403, 'forbidden');
      if (body.runOn === 'replica') {
        const reps = mockReplicasOf(body.connectionId);
        const hit = body.replicaId ? reps.find(r => r.id === String(body.replicaId)) : (reps.length === 1 ? reps[0] : null);
        if (!hit) return mockFail('That replica does not belong to this connection.', 400, 'bad_request');
        if (window.qhClassify(body.sql || '').tier !== 'RO') return mockFail('A replica runs read-only statements only.', 400, 'bad_request');
      } else if (body.runOn !== 'primary') {
        return mockFail('runOn must be auto, primary or replica.', 400, 'bad_request');
      }
    }
    // Destructive SQL is not refused — it is asked about once, and the identical
    // request with confirmed:true runs. Since 2026-08-15 the server sends the
    // distinct code AND the reasons as an array (`message` keeps them
    // newline-joined for an older client), so this sends all three — otherwise the
    // prototype exercises the no-code fallback the real API no longer uses.
    const confirmReasons = mockDestructiveReasons(body.sql);
    if (confirmReasons.length && !body.confirmed) {
      const err = new Error(confirmReasons.join('\n'));
      err.status = 409; err.code = 'confirmation_required'; err.reasons = confirmReasons;
      return Promise.reject(err);
    }
    // The OTHER 409, and the reason qhConfirmReasons needs a ladder at all: an
    // identical request already in flight. Wording copied from the live backend
    // (CODE_TO_DESIGN_BRIEF 2026-08-15 §2) — it matches none of QH_DUP_409's
    // alternations on purpose, so sending it proves the CODE decides, not the text.
    const dup = Object.keys(MOCK.requests).map(k => MOCK.requests[k]).find(r => (
      r.sql === body.sql && r.conn === body.connectionId && r.db === body.databaseId
      && ['pending', 'approved', 'running'].indexOf(statusOf(r).status) >= 0
    ));
    if (dup) {
      const err = new Error('You already have an active request (#' + dup.id + ', status=' + statusOf(dup).status + ') with the same query on this target+database.');
      err.status = 409; err.code = 'conflict';
      return Promise.reject(err);
    }
    // The server is the one that enforces this; the client asks /classify for
    // the same two flags so the field appears before Run, not after a 400.
    const v = verdictFor(body.sql, body.connectionId, body.databaseId);
    if ((body.schedule ? v.requiresJustificationWhenReviewed : v.requiresJustification)
        && !String(body.justification || '').trim()) {
      return mockFail('Write a justification for ' + v.tier + ' queries.', 400, 'justification_required');
    }
    const rec = newRequest(body);
    if (rec.scheduledFor) {
      MOCK.scheduled = [{ id: rec.id, name: body.name || 'Scheduled query', sql: body.sql, conn: rec.conn, db: rec.db,
        tier: rec.tier, when: rec.scheduledFor, status: 'scheduled',
        // Where it will run (CODE 2026-10-05 (e) §5.4), as stored on the request.
        runOn: rec.runOn, replicaName: rec.runOn === 'replica' ? ((mockReplicasOf(rec.conn).find(x => x.id === rec.replicaId) || {}).name || null) : null }, ...MOCK.scheduled];
    }
    return { id: rec.id, status: statusOf(rec).status };
  }, 300),
  submitBatch: (body) => mockDelay(() => {
    // A bundle answers the confirmation question the same way, with `Item N:` in
    // front of each reason and ONE confirmed flag for the whole round.
    const bItems = body.items || [];
    if (bItems.some(it => QH_MOCK_REDACTED.test(it.sql || ''))) return mockFail(QH_MOCK_REDACTED_MSG, 422, 'validation');
    const bReasons = [];
    bItems.forEach((it, i) => mockDestructiveReasons(it.sql).forEach(r => bReasons.push('Item ' + (i + 1) + ': ' + r)));
    if (bReasons.length && !body.confirmed) {
      const err = new Error(bReasons.join('\n'));
      err.status = 409; err.code = 'confirmation_required'; err.reasons = bReasons;
      return Promise.reject(err);
    }
    // One justification for the whole bundle, matching the API and Slack: a
    // bundle always meets a human approver, so the rule is the same one that
    // makes a scheduled request need a reason.
    const needs = (body.items || []).some(it => verdictFor(it.sql, it.connectionId, it.databaseId).requiresJustificationWhenReviewed);
    if (needs && !String(body.justification || '').trim()) {
      return mockFail('Write a justification for this bundle.', 400, 'justification_required');
    }
    // Fleet run: one SQL text, each (connection, database) pair once.
    if (body.fleet) {
      const texts = new Set(bItems.map(it => String(it.sql || '').trim()));
      if (texts.size > 1) return mockFail('A fleet run sends one SQL text to every item.', 422, 'validation');
      const pairSeen = new Set();
      for (const it of bItems) {
        const k = it.connectionId + '/' + it.databaseId;
        if (pairSeen.has(k)) return mockFail('A fleet run lists each connection and database once.', 422, 'validation');
        pairSeen.add(k);
      }
    }
    const bundleId = mockId('bnd');
    const allRO = bItems.length > 0 && bItems.every(it => window.qhClassify(it.sql || '').tier === 'RO');
    const onFailure = body.fleet ? (body.onFailure || (allRO ? 'continue' : 'stop')) : null;
    const recs = [];
    // `queryId`, as the server sends it (routes_queries.submit_batch).
    const out = { bundleId, items: (body.items || []).map((it, i) => {
      const rec = newRequest(it, bundleId);
      rec.pos = i + 1;
      // A fleet run never auto-approves, RO included (the server rule).
      if (body.fleet) rec.auto = false;
      recs.push(rec);
      return { id: rec.id, queryId: rec.id, status: statusOf(rec).status };
    }) };
    MOCK.bundles = MOCK.bundles || {};
    MOCK.bundles[bundleId] = { kind: body.fleet ? 'fleet' : 'batch', onFailure,
      justification: (body.justification && String(body.justification).trim()) || null,
      submittedAt: new Date().toISOString() };
    if (body.fleet) {
      if (recs.length >= 2) {
        recs[1].mockFail = 'permission denied for table ledgers';
        if (onFailure === 'stop') recs.slice(2).forEach(r => { r.mockSkip = 'Not run: ' + recs[1].conn + ' failed first. The fleet run stops at the first failure.'; });
      }
      out.fleet = true;
      out.onFailure = onFailure;
    }
    return out;
  }, 340),
  // One batch or fleet run, as GET /bundles/{id} sends it (M12c).
  bundle: (id) => mockDelay(() => {
    const b = (MOCK.bundles || {})[String(id)];
    const recs = Object.values(MOCK.requests).filter(r => r.bundleId === String(id))
      .sort((x, y) => (x.pos || 0) - (y.pos || 0));
    if (!b && !recs.length) return mockFail('No such bundle.', 404, 'not_found');
    const stateOf = { done: 'ok', failed: 'failed', running: 'running', pending: 'waiting', approved: 'waiting', scheduled: 'waiting', rejected: 'not_run' };
    const items = recs.map((rec, i) => {
      const st = statusOf(rec);
      const state = stateOf[st.status] || 'waiting';
      const errLine = (st.messages || []).filter(m => m && m.kind === 'err').pop();
      return { queryId: rec.id, position: rec.pos || i + 1, connectionId: rec.conn, databaseId: rec.db,
        state, status: st.status, awaitingDba: !!st.awaitingDba, outcome: st.outcome || null,
        rowCount: state === 'ok' ? (st.rowCount != null ? st.rowCount : 1) : null, runMs: st.runMs || null,
        detail: (state === 'failed' || state === 'not_run') ? (errLine ? errLine.text : 'Not run.') : null };
    });
    const counts = { ok: 0, failed: 0, not_run: 0, running: 0, waiting: 0 };
    items.forEach(it => { counts[it.state] += 1; });
    const texts = new Set(recs.map(r => r.sql));
    return { bundleId: String(id), kind: (b && b.kind) || 'batch', onFailure: (b && b.onFailure) || null,
      submittedAt: (b && b.submittedAt) || null, scheduledFor: null, justification: (b && b.justification) || null,
      sql: recs.length && texts.size === 1 ? recs[0].sql : null, counts,
      done: counts.running === 0 && counts.waiting === 0, items };
  }, 120),
  // The combined table of a fleet run, as GET /bundles/{id}/results sends it.
  bundleResults: (id, o) => mockDelay(() => {
    const recs = Object.values(MOCK.requests).filter(r => r.bundleId === String(id))
      .sort((x, y) => (x.pos || 0) - (y.pos || 0));
    if (!recs.length) return mockFail('No such bundle.', 404, 'not_found');
    const parts = [], leftOut = [];
    recs.forEach(rec => {
      if (statusOf(rec).status !== 'done') return;
      const r = resultFor(rec, 1);
      const base = { queryId: rec.id, server: rec.conn, database: rec.db };
      if (r.kind !== 'table') { leftOut.push({ ...base, reason: 'no_table' }); return; }
      parts.push({ base, r });
    });
    const union = [];
    parts.forEach(p => p.r.cols.forEach(c => { if (union.indexOf(c) < 0) union.push(c); }));
    const differ = parts.filter(p => p.r.cols.length !== union.length).length;
    const all = [];
    parts.forEach(p => p.r.slice(0, p.r.total).forEach(row => {
      const get = (c) => Array.isArray(row) ? row[p.r.cols.indexOf(c)] : row[c];
      const out = { server: p.base.server, database: p.base.database };
      union.forEach(c => { out[c] = p.r.cols.indexOf(c) < 0 ? null : get(c); });
      all.push(out);
    }));
    const offset = (o && o.offset) || 0, limit = (o && o.limit) || 500;
    return { bundleId: String(id), statement: 1, cols: ['server', 'database'].concat(union),
      rows: all.slice(offset, offset + limit), offset, limit, total: all.length, differentColumns: differ,
      items: parts.map(p => ({ ...p.base, rows: p.r.total })), leftOut };
  }, 160),
  bundleResultsUrl: () => 'data:text/csv;charset=utf-8,' + encodeURIComponent('server,database\n'),
  status: (id) => mockDelay(() => {
    mockSeedLifecycle();
    const rec = MOCK.requests[id];
    if (!rec) return mockFail('Unknown request.', 404, 'not_found');
    // The server always sends both: `outcome` null and `expiresAt` null unless set
    // (the dev routes send no `expiresAt` today, so the card shows no countdown).
    // MOCK of mapping.classification_of: the server classifies the stored SQL.
    const cls = window.qhClassify ? window.qhClassify(rec.sql || '') : { statements: [], multi: false };
    return { outcome: null, expiresAt: null, classification: { tier: rec.tier || cls.tier, statements: cls.statements, multi: cls.multi }, ...statusOf(rec) };
  }, 110),
  result: (id, statement) => mockDelay(() => {
    const rec = MOCK.requests[id];
    if (!rec) return mockFail('Unknown request.', 404, 'not_found');
    // MOCK of the result time to live (results_ttl_hours): a purged result
    // answers 404, as the server does. A pin to it shows "no longer on the server".
    if (rec.resultPurged) return mockFail('The result of this request is no longer stored.', 404, 'not_found');
    return resultFor(rec, statement);
  }, 180),
  rows: (id, o, l, statement) => mockDelay(() => {
    const rec = MOCK.requests[id];
    const r = rec ? resultFor(rec, statement) : null;
    return { rows: r && r.kind === 'table' ? r.slice(o, l) : [] };
  }, 200),
  // Export follows the switcher: `?statement=N` gives THAT table. Omitted, it is
  // the whole artefact — which is what Export on Result 2 used to send, under the
  // XLSX media type (CODE brief 2026-08-21 (d)).
  resultCsvUrl: (id, statement) => resultDataUrl(id, statement),
  resultXlsxUrl: (id, statement) => resultDataUrl(id, statement),
  resultFormatUrl: (id, format, statement) => resultDataUrl(id, statement),
  // POST /queries/{id}/cancel — one endpoint, three outcomes. The pre-execution
  // states withdraw the request (it never touches the database); running kills
  // the statement; anything terminal is a no-op. Callers must not collapse
  // `outcome` into success/error: which act happened is the point.
  cancelRun: (id) => mockDelay(() => {
    mockSeedLifecycle();
    const rec = MOCK.requests[id];
    if (!rec) return mockFail('Unknown request.', 404, 'not_found');
    const st = statusOf(rec).status;
    if (st === 'pending' || st === 'approved' || st === 'scheduled') {
      rec.stopped = 'withdrawn';
      ADMIN.queue = ADMIN.queue.filter(x => x.id !== id);
      return { outcome: 'withdrawn', message: 'Request withdrawn — it is off the DBA queue.' };
    }
    if (st === 'running') {
      rec.stopped = 'terminated';
      return { outcome: 'terminated', message: 'QueryHub sent a cancel to the database. The database stopped the statement.' };
    }
    return { outcome: 'not_running', message: 'Nothing to stop — this request already finished.' };
  }, 260),
  explain: (b) => mockDelay(() => {
    const cl = window.qhClassify(b.sql);
    return { plan: window.qhExplainPlan(b.sql, cl), hints: window.qhRiskHints(b.sql, cl) };
  }, 320),
  classify: (b) => mockDelay(() => verdictFor(b.sql, b.connectionId, b.databaseId), 150),

  // ---- misc developer actions ----
  // GET /requestable — what is MISSING. Excluded server-side: the control plane,
  // the maintenance databases, disabled targets and any pair already granted.
  requestable: () => mockDelay(() => {
    const me = mockUser();
    if (!me) return mockFail('Not signed in.', 401, 'unauthenticated');
    // The server default since 2026-10-19: the list is off (`request_access_list_enabled`)
    // and the answer is empty with `listed: false`. Open the prototype with `?hideList=1`
    // to see that form; without it the mock keeps the list.
    if (/[?&]hideList=1/.test(String(window.location.search || ''))) return { connections: [], listed: false };
    const held = heldScopeFor(me.handle);
    const out = [];
    connRegistry().forEach(c => {
      if (c.enabled === false || c.replicaOf) return;  // a retired target, or a replica, is not a thing to ask for
      if (held[c.id] === true) return;                 // whole server already held
      const mine = held[c.id] || null;
      const snap = MOCK_NO_SNAPSHOT.indexOf(c.id) >= 0 ? [] : (c.databases || []);
      const dbs = snap
        .filter(d => MOCK_MAINT_DBS.indexOf(String(d.name).toLowerCase()) < 0)
        .filter(d => !(mine && (mine.has(d.name) || mine.has(d.id))))
        .map(d => d.name);
      // Nothing left to ask for on a catalogued server means the row itself has
      // no reason to be in the list. A server with NO snapshot keeps its row.
      if (snap.length && !dbs.length) return;
      out.push({ connectionId: c.id, name: c.name, engine: c.engine, env: c.env, databases: dbs, partial: !!mine,
        tags: mockNarrowTags(c.tags) });
    });
    return { connections: out, listed: true };
  }, 320),
  // POST /auto-approve-requests (design 2026-09-22 §3, NEW — CODE builds it).
  // A developer ASKS; granting stays an admin action. Refusals mirror what the
  // grant path would refuse, so a request that can never be granted is stopped
  // here rather than landing in a DBA's list: DDL is never auto-approvable, the
  // window is bounded, and the reason is required.
  requestAutoApprove: (b) => mockDelay(() => {
    const me = mockUser();
    if (!me) return mockFail('Not signed in.', 401, 'unauthenticated');
    if (String(b.tier).toUpperCase() === 'DDL') return mockFail('Schema changes are always reviewed — DDL cannot be auto-approved.', 400, 'ddl_never_auto');
    // `days` (1, 7, 14, 30) OR `windowMinutes` (60, 180, 480) — one of the
    // offered windows, never a free number (CODE 2026-09-23 §4).
    const days = b.days != null ? parseInt(b.days, 10) : null;
    const mins = b.windowMinutes != null ? parseInt(b.windowMinutes, 10) : null;
    const opt = MOCK_AUTO_WINDOWS.find(o => days != null ? o.days === days : (mins != null && !o.days && o.minutes === mins));
    if (!opt) return mockFail('Pick one of the offered windows.', 400, 'bad_window');
    const cn = connRegistry().find(c => c.id === b.connectionId);
    const held = cn ? (cn.databases || []).find(d => d.id === b.databaseId || d.name === b.databaseId) : null;
    if (String(b.tier).toUpperCase() === 'RW' && held && String(held.tier).toUpperCase() === 'RO') return mockFail('You hold read-only access there, so only reads can skip review.', 403, 'tier_exceeds_grant');
    if (!String(b.reason || '').trim()) return mockFail('Say why — it is what the DBA decides on.', 400, 'reason_required');
    const dupe = ADMIN.autoReqs.find(r => r.status === 'submitted' && r.requester === me.handle && r.connectionId === b.connectionId && (r.databaseId || null) === (b.databaseId || null));
    if (dupe) return mockFail('You already have a request waiting for this database.', 409, 'duplicate');
    const row = { id: mockId('ar'), requester: me.handle, requesterName: me.name, connectionId: b.connectionId, databaseId: b.databaseId || null,
      tier: String(b.tier).toUpperCase(), days: opt.days || null, windowMinutes: opt.days ? null : opt.minutes, windowLabel: opt.label,
      reason: String(b.reason).trim(), requestedAt: new Date().toISOString(), status: 'submitted' };
    ADMIN.autoReqs = [row, ...ADMIN.autoReqs];
    mockAudit('Requested auto-approve', me.handle + ' → ' + b.connectionId + '/' + (b.databaseId || 'all databases') + ' · ' + row.tier + ' · ' + opt.label, 'auto');
    return row;
  }, 260),
  // GET /auto-approve-requests — the offered windows, and the caller's OWN asks,
  // so the modal can say "you asked, waiting" instead of meeting a 409.
  autoApproveRequests: () => mockDelay(() => {
    const me = mockUser();
    if (!me) return mockFail('Not signed in.', 401, 'unauthenticated');
    return { windowOptions: MOCK_AUTO_WINDOWS.map(o => ({ ...o })), tiers: ['RO', 'RW'], requests: ADMIN.autoReqs.filter(r => r.requester === me.handle).map(mockOwnAsk) };
  }, 160),
  // POST /auto-approve-requests/{id}/withdraw: the caller's own pending ask becomes
  // withdrawn. A decided one answers 409 already_decided, an unknown id 404.
  autoApproveRequestWithdraw: (id) => mockDelay(() => {
    const me = mockUser();
    if (!me) return mockFail('Not signed in.', 401, 'unauthenticated');
    const r = ADMIN.autoReqs.find(x => String(x.id) === String(id) && x.requester === me.handle);
    if (!r) return mockFail('No such request.', 404, 'not_found');
    if (r.status !== 'submitted') return mockFail('A DBA already decided this request.', 409, 'already_decided');
    r.status = 'withdrawn';
    mockAudit('Withdrew auto-approve request', me.handle + ' → ' + r.connectionId + '/' + (r.databaseId || 'all databases'), 'auto');
    // The server answers an INTEGER id. The mock row ids are strings, so keep the digits.
    return { id: Number(String(r.id).replace(/\D/g, '')), status: 'withdrawn' };
  }, 200),
  requestEndpoint: (b) => mockDelay(() => {
    // A picked row is AUTHORITATIVE and there is NO fallback to the free text
    // (§2): falling back is what produced requests nobody could resolve. Unknown
    // or disabled → 404, a database not on that connection → 400.
    if (b.connectionId) {
      const c = connRegistry().find(x => x.id === b.connectionId);
      if (!c || c.enabled === false) return mockFail('That target is not available to request.', 404, 'not_found');
      const dbs = c.databases || [];
      // Skipped for a server with no catalogued databases, same as the
      // auto-approve check: refusing every name on a freshly onboarded server
      // would block onboarding in order to catch a typo.
      if (b.database && dbs.length && !dbs.some(d => d.id === b.database || d.name === b.database)) {
        return mockFail('There is no database “' + b.database + '” on ' + c.name + '.', 400, 'unknown_database');
      }
    }
    const id = mockId('er');
    ADMIN.endpointReqs = [{ id, connectionId: b.connectionId || null, server: b.server, database: b.database, tier: b.tier,
      reason: b.reason, requester: (mockUser() || {}).handle || 'you', requestedAt: isoNow(), status: 'submitted' }, ...ADMIN.endpointReqs];
    // Same shape as the server: POST /endpoint-requests answers 201 { id, status }.
    return { id, status: 'submitted' };
  }, 300),
  feedback: (b) => mockDelay(() => {
    ADMIN.feedback = [{ id: mockId('f'), user: (mockUser() || {}).handle || 'you', score: null,
      comment: b.subject + ' — ' + b.details, queryId: null, when: isoNow(), type: b.type, severity: b.severity }, ...ADMIN.feedback];
    return { ok: true };
  }, 280),
  notifications: () => mockDelay(() => ({ notifications: MOCK_NOTIFICATIONS.map(n => ({ ...n, read: MOCK.notifRead.includes(n.id) })) }), 220),
  notificationsRead: (b) => mockDelay(() => {
    if (b && b.all) MOCK.notifRead = MOCK_NOTIFICATIONS.map(n => n.id);
    else if (b && b.ids) MOCK.notifRead = [...new Set([...MOCK.notifRead, ...b.ids])];
    return { ok: true };
  }, 80),

  // ---- admin: queue & kill switch ----
  // The queue carries `justification` as canonical (the real backend has always
  // had it on the requests row) with `reason` kept as the legacy alias for one
  // release — same as GET /admin/queue since 2026-07-31.
  // `bundlePosition` / `bundleSize` ride along beside `bundleId` (2026-08-20),
  // null on a standalone request — enough for the queue to collapse a batch into
  // one group and order it as written. Computed here from the rows that share a
  // bundle, which is what the server does with a window function.
  adminQueue: () => mockDelay(() => {
    const size = {}, seen = {};
    ADMIN.queue.forEach(it => { if (it.bundleId) size[it.bundleId] = (size[it.bundleId] || 0) + 1; });
    return { queue: ADMIN.queue.map(it => {
      let position = null;
      if (it.bundleId) { seen[it.bundleId] = (seen[it.bundleId] || 0) + 1; position = seen[it.bundleId]; }
      return { ...it, justification: it.justification || it.reason || null, tags: connTagsOf(it.connectionId),
        defaultSchema: it.defaultSchema || null,
        bundlePosition: position, bundleSize: it.bundleId ? size[it.bundleId] : null };
    }) };
  }, 200),
  // While the kill switch is on, an approve is refused (409 kill_switch_on), as
  // POST /admin/queue/{id}/decision and /queue/batch-approve do. Deny and
  // Request changes stay open.
  // Emergency mode. The Jr DBA is the mock identity with `level: 'jr_dba'`.
  emergency: () => mockDelay(() => {
    const me = mockUser() || {};
    return me.level === 'jr_dba' ? { available: true, canOpen: true, session: ADMIN.emergency || null }
      : { available: false, canOpen: false, session: null };
  }, 120),
  emergencyOpen: (reason) => mockDelay(() => {
    if (String(reason || '').trim().length < 20) return mockFail('Write a reason of at least 20 characters.', 400, 'reason_too_short');
    const me = mockUser() || {};
    ADMIN.emergency = { id: '1', person: { slackId: me.slackId, name: me.name }, reason, openedAt: isoIn(0), endsAt: isoIn(1000 * 60 * 60), extendedAt: null };
    return { session: ADMIN.emergency };
  }, 200),
  emergencyExtend: (reason) => mockDelay(() => {
    if (String(reason || '').trim().length < 20) return mockFail('Write a reason of at least 20 characters.', 400, 'reason_too_short');
    ADMIN.emergency = { ...ADMIN.emergency, extendedAt: isoIn(0), endsAt: isoIn(1000 * 60 * 120) };
    return { session: ADMIN.emergency };
  }, 200),
  emergencyClose: () => mockDelay(() => { ADMIN.emergency = null; return { session: null }; }, 160),
  adminEmergency: () => mockDelay(() => ({ enabled: true,
    sessions: ADMIN.emergency ? [{ ...ADMIN.emergency, open: true, requests: 2 }] : [] }), 120),
  adminEmergencyClose: () => mockDelay(() => { ADMIN.emergency = null; return { closed: true }; }, 160),
  adminDecision: (id, b) => mockDelay(() => {
    if (b.decision === 'approve' && ADMIN.kill.enabled) return mockFail(MOCK_KILL_APPROVE_SAY, 409, 'kill_switch_on');
    const it = ADMIN.queue.find(x => x.id === id);
    ADMIN.queue = ADMIN.queue.filter(x => x.id !== id);
    if (it) {
      const label = b.decision === 'approve' ? 'Approved query' : b.decision === 'reject' ? 'Rejected query' : 'Requested changes';
      mockAudit(label + (b.note ? ' · ' + b.note : ''), it.submitter.name + ' · ' + it.connectionId + '/' + it.databaseId,
        b.decision === 'approve' ? 'approve' : b.decision === 'reject' ? 'reject' : 'changes', { tier: it.tier, query: it.sql, requestId: it.requestId || it.id });
    }
    return { ok: true };
  }, 260),
  adminBatchApprove: (ids) => mockDelay(() => {
    if (ADMIN.kill.enabled) return mockFail(MOCK_KILL_APPROVE_SAY, 409, 'kill_switch_on');
    const items = ADMIN.queue.filter(x => ids.includes(x.id));
    ADMIN.queue = ADMIN.queue.filter(x => !ids.includes(x.id));
    items.forEach(it => mockAudit('Approved query (batch)', it.submitter.name + ' · ' + it.connectionId + '/' + it.databaseId, 'approve', { tier: it.tier, query: it.sql, requestId: it.requestId || it.id }));
    return { approved: items.length };
  }, 320),
  adminBundleDecision: (bundleId, b) => mockDelay(() => {
    if (b.decision === 'approve' && ADMIN.kill.enabled) return mockFail(MOCK_KILL_APPROVE_SAY, 409, 'kill_switch_on');
    const items = ADMIN.queue.filter(x => x.bundleId != null && String(x.bundleId) === String(bundleId));
    if (!items.length) return mockFail('No such batch.', 404, 'not_found');
    ADMIN.queue = ADMIN.queue.filter(x => !items.includes(x));
    const label = b.decision === 'approve' ? 'Approved query (batch)' : b.decision === 'reject' ? 'Rejected query (batch)' : 'Requested changes (batch)';
    items.forEach(it => mockAudit(label + (b.note ? ' · ' + b.note : ''), it.submitter.name + ' · ' + it.connectionId + '/' + it.databaseId,
      b.decision === 'approve' ? 'approve' : b.decision === 'reject' ? 'reject' : 'changes', { tier: it.tier, query: it.sql, requestId: it.requestId || it.id }));
    return { bundleId: String(bundleId), decision: b.decision,
      items: items.map(it => ({ id: it.id, status: b.decision === 'approve' ? 'running' : b.decision === 'reject' ? 'rejected' : 'changes_requested' })) };
  }, 320),
  adminKillGet: () => mockDelay(() => ({ ...ADMIN.kill }), 140),
  // POST /admin/kill needs the DBA level (PLA-1592 U4a) and answers
  // `cancelledCount`. The mock cancels 2 reads, so the sentence after the
  // switch has a number to say. Each switch also writes the history below.
  adminKillSet: (b) => mockDelay(() => {
    const me = mockUser(), s = mockSession() || {};
    if (!me || !(me.role === 'super' || (me.role === 'dba' && s.isDba !== false))) return mockFail('Refused: you need DBA access.', 403, 'forbidden');
    const who = me.handle || me.name;
    // The reason is sticky, as on the server: an empty or blank reason keeps
    // the stored one, and a resume keeps it too.
    const reason = String(b.message || '').trim() || ADMIN.kill.message || '';
    if (b.enabled) {
      ADMIN.killHistory.unshift({ startedAt: isoNow(), by: who, message: reason || 'Paused from the web app.', endedAt: null, endedBy: null, cancelledCount: 2 });
    } else {
      ADMIN.killHistory.forEach(p => { if (!p.endedAt) { p.endedAt = isoNow(); p.endedBy = who; } });
    }
    ADMIN.kill = { enabled: !!b.enabled, message: reason, by: b.enabled ? who : null, at: b.enabled ? isoNow() : null };
    mockAudit(b.enabled ? 'Engaged kill switch — all execution paused' : 'Released kill switch', 'global · fleet-wide', b.enabled ? 'reject' : 'approve');
    return { enabled: !!b.enabled, message: ADMIN.kill.message, cancelledCount: b.enabled ? 2 : 0 };
  }, 220),
  // GET /admin/kill/history: a bare list, newest first. Seeded with one pause
  // that cancelled reads, one that cancelled none, and one from before the
  // count (null). A switch to ON adds the open pause at the top.
  adminKillHistory: () => mockDelay(() => ADMIN.killHistory.map(p => ({ ...p })), 160),

  // ---- admin: access (grants / auto-approve / scopes) ----
  adminGrants: () => mockDelay(() => ({ grants: ADMIN.grants.slice() }), 200),
  adminAddGrant: (b) => mockDelay(() => {
    // `subjects: []` beside `subject` — exactly one is used, `subjects` when it is
    // non-empty (CODE brief 2026-09-01 §1). All-or-nothing by construction: every
    // id is checked BEFORE a row is written, and a bad one refuses the whole call
    // naming which. A team subject refuses a list — a team is already a set of
    // people, and a list there would silently grant to the first one.
    const many = (b.subjects || []).filter(Boolean);
    if (many.length) {
      if (b.subjectType === 'team') return mockFail('A team grant takes one subject — a team is already a set of people. QueryHub wrote nothing.', 400, 'bad_request');
      const bad = many.find(s => !/^[A-Za-z0-9._@-]{3,}$/.test(String(s)));
      if (bad) return mockFail(bad + ' is not a principal id (expected a Slack user id or local:<username>). QueryHub wrote nothing.', 400, 'bad_request');
    }
    // The server refuses a grant to a disabled person: 409 `person_disabled`
    // with `disabled: [{principal, name}]`. Nothing is written.
    if (b.subjectType === 'user') {
      const offs = (many.length ? many : [b.subject]).map(s => ADMIN.people.find(p => (p.handle === s || p.id === s) && p.enabled === false)).filter(Boolean);
      if (offs.length) {
        const names = offs.map(p => p.name);
        return mockFail(offs.length === 1
          ? 'This person is disabled. Enable the person first, then grant access.'
          : 'These people are disabled: ' + names.join(', ') + '. Enable them first, then grant access.',
          409, 'person_disabled', { disabled: offs.map(p => ({ principal: p.handle, name: p.name })) });
      }
    }
    const dbs = (b.databases && b.databases.length) ? b.databases : (b.databaseId ? [b.databaseId] : ['*']);
    // Auto-approve with the grant (CODE 2026-09-30 §3). Checked before any
    // write, so a refusal writes nothing. Never DDL, and never above the grant.
    const wantAuto = !!b.autoApprove;
    const autoTier = String(b.autoApproveTier || 'RO').toUpperCase();
    if (wantAuto && autoTier === 'DDL') return mockFail(MOCK_AUTO_TIER_SAY, 400, 'tier_not_allowed');
    if (wantAuto && ['RO', 'RW'].indexOf(autoTier) < 0) return mockFail('autoApproveTier must be RO or RW.', 400, 'bad_tier');
    if (wantAuto && EFF_RANK[autoTier] > EFF_RANK[b.tier]) return mockFail('Auto-approve cannot go above the grant. This grant is ' + b.tier + '.', 400, 'bad_tier');
    // A date already past is refused rather than stored inert: the row would
    // read to the admin as access given and grant nothing (server: 400).
    if (b.expiresAt && new Date(b.expiresAt) <= new Date()) return mockFail('That expiry is already in the past — the grant would be dead on arrival.', 400, 'invalid_expiry');
    // A grant may have no end. A waiver written with it may not (server: 400).
    if (wantAuto) { const bad = mockAutoEndRefusal(b.expiresAt); if (bad) return bad; }
    const exp = b.expiresAt || null;
    const expNote = exp ? ' · expires ' + exp.slice(0, 10) : '';
    // The three statements a grant is made of, split into one helper both entry
    // points call (the server did the same to `grants.grant`): whitelist the
    // principal if it is new, replace an existing row for the pair, or insert.
    const writeOne = (subject) => {
      // `grants.grant` whitelists an unknown principal in the SAME transaction —
      // name / email / tz from Slack — so granting IS the create and there is no
      // POST /admin/people (CODE brief 2026-08-22 §3). Mirrored here, with one
      // deliberate exception: an ADMIN-ONLY principal (a scopes row and no
      // requesters row) is left alone, or editing g_8 in a demo would quietly
      // erase the case that `subjectName` exists for.
      if (b.subjectType === 'user' && subject && !ADMIN.people.some(p => p.handle === subject || p.id === subject)
          && !ADMIN.scopes.some(s => s.admin === subject)) {
        const dir = mockDirectory(subject);
        const name = (dir && dir.name) || subject;
        ADMIN.people = ADMIN.people.concat([{ id: 'u_' + String(subject).replace(/[^A-Za-z0-9]/g, '').toLowerCase(),
          handle: subject, name, initials: mockInitials(name), email: mockEmail(subject), enabled: true }]);
        mockAudit('Whitelisted person', subject + (dir && dir.name ? ' · ' + dir.name : ''), 'grant');
      }
      const ex = ADMIN.grants.find(g => g.subjectType === b.subjectType && g.subject === subject && g.connectionId === b.connectionId);
      // Re-granting REPLACES the expiry, including clearing it: an admin
      // re-issuing a grant with no date means no date.
      if (ex) { ex.databases = dbs; ex.tier = b.tier; ex.expiresAt = exp; return { id: ex.id, updated: true }; }
      const row = { id: mockId('g'), subjectType: b.subjectType, subject,
        // The server resolves the display name against both people tables; for a
        // team it IS the team name (CODE brief 2026-08-21 §1).
        subjectName: b.subjectType === 'team' ? subject : ((ADMIN.people.find(p => p.handle === subject) || {}).name || null),
        connectionId: b.connectionId, databases: dbs, tier: b.tier, expiresAt: exp, grantedBy: 'dba.amara', grantedAt: isoNow() };
      ADMIN.grants = [row, ...ADMIN.grants];
      return { id: row.id, updated: false };
    };
    // One waiver per (subject, database), with the grant's end date. Skipped
    // where the subject already holds one that covers it: same connection, that
    // database or all of them, at least this tier, and lasting at least as long.
    const writeAuto = (subjects) => {
      if (!wantAuto) return null;
      const out = { tier: autoTier, written: 0, ids: [], skipped: [] };
      subjects.forEach(subject => {
        const user = b.subjectType === 'team' ? subject + ' (team)' : subject;
        const person = b.subjectType === 'team' ? null : ADMIN.people.find(p => p.handle === subject);
        dbs.forEach(d => {
          const db = d === '*' ? null : d;
          const cover = ADMIN.auto.find(a => a.user === user && a.connectionId === b.connectionId
            && (!a.databaseId || a.databaseId === db) && EFF_RANK[a.tier] >= EFF_RANK[autoTier]
            && (!a.expiresAt || (exp && a.expiresAt >= exp)));
          if (cover) {
            out.skipped.push({ subject, database: db, coveredBy: cover.id,
              reason: 'already auto-approved up to ' + cover.tier + ' on ' + (cover.databaseId || 'all databases') });
            return;
          }
          const row = { id: mockId('a'), user, userName: person ? person.name : null, tier: autoTier, connectionId: b.connectionId,
            databaseId: db, expiresAt: exp, reason: b.reason || null, createdBy: 'dba.amara', createdByName: 'Amara Osei' };
          ADMIN.auto = [row, ...ADMIN.auto];
          out.written++; out.ids.push(row.id);
        });
      });
      if (out.written) mockAudit('Created auto-approve grants with the grant', subjects.join(', ') + ' → ' + b.connectionId + ' · ' + autoTier + ' · ' + out.written, 'auto');
      return out;
    };
    if (many.length) {
      // Duplicates are collapsed in the order they were sent.
      const subs = many.filter((s, i) => many.indexOf(s) === i);
      const res = subs.map(writeOne);
      mockAudit('Granted ' + b.tier + expNote + ' · ' + subs.length + ' people', subs.join(', ') + ' → ' + b.connectionId, 'grant');
      return { id: res[0].id, subjects: subs, autoApprove: writeAuto(subs) };
    }
    const one = writeOne(b.subject);
    mockAudit((one.updated ? 'Updated grant · ' : 'Granted ') + b.tier + expNote, b.subject + ' → ' + b.connectionId, 'grant');
    return { id: one.id, autoApprove: writeAuto([b.subject]) };
  }, 240),
  adminDelGrant: (id, o) => mockDelay(() => {
    const g = ADMIN.grants.find(x => x.id === id);
    ADMIN.grants = ADMIN.grants.filter(x => x.id !== id);
    const why = o && typeof o.reason === 'string' ? o.reason.trim() : '';
    if (g) mockAudit('Revoked grant', g.subject + ' → ' + g.connectionId + (why ? ' · reason: ' + why : ''), 'reject');
    return null;
  }, 200),
  adminAutoGrants: () => mockDelay(() => ({ autoGrants: ADMIN.auto.slice(), maxDays: MOCK_AUTO_MAX_DAYS }), 180),
  adminAddAutoGrant: (b) => mockDelay(() => {
    // Never DDL, and an end within the limit (the server checks both, and the
    // end after the reach; here first, so the refusals do not depend on seeds).
    const badTier = mockAutoTierRefusal(b.tier || 'RO'); if (badTier) return badTier;
    const badEnd = mockAutoEndRefusal(b.expiresAt, b.expiresInMinutes); if (badEnd) return badEnd;
    // What the server does with the scope, mirrored so the form cannot drift
    // back to sending a magic string: '*' / '' / all / any mean every database
    // and normalise to NULL, and a database that is not on the connection is a
    // 400 rather than a grant that quietly matches nothing (§3).
    const raw = b.databaseId == null ? '' : String(b.databaseId);
    const dbId = ['', '*', 'all', 'any'].indexOf(raw.toLowerCase()) >= 0 ? null : raw;
    const conn = connRegistry().find(c => c.id === b.connectionId);
    // The check is SKIPPED for a connection with no catalogued databases: a
    // freshly onboarded server has no schema snapshot yet, and refusing every
    // name on it would block onboarding in order to catch a typo (CODE 2026-08-21).
    if (dbId && conn && (conn.databases || []).length && !(conn.databases || []).some(d => d.id === dbId || d.name === dbId)) {
      return mockFail('There is no database "' + dbId + '" on ' + b.connectionId + '.', 400, 'unknown_database');
    }
    // Reach (CODE 2026-09-30 §3): 409, in the bulk endpoint's refusal shape.
    const isTeam = / \(team\)$/.test(b.user || '');
    const subj = isTeam ? b.user.replace(/ \(team\)$/, '') : b.user;
    if (!mockReachOf(isTeam ? 'team' : 'user', subj)(b.connectionId || null, dbId)) {
      const why = mockNoReach(mockSubjectName(isTeam ? 'team' : 'user', subj), b.connectionId, dbId);
      return mockFail(why, 409, 'refused', { refused: [mockAutoRefusal(b.connectionId, dbId, why)] });
    }
    const person = ADMIN.people.find(p => p.handle === b.user);
    const row = { ...b, databaseId: dbId, id: mockId('a'), userName: person ? person.name : null, createdBy: 'dba.amara', createdByName: 'Amara Osei' };
    ADMIN.auto = [row, ...ADMIN.auto];
    mockAudit('Created auto-approve grant', b.user + ' → ' + b.connectionId + '/' + (dbId || 'all databases') + ' · ' + b.tier, 'auto');
    return row;
  }, 220),
  adminDelAutoGrant: (id) => mockDelay(() => { ADMIN.auto = ADMIN.auto.filter(x => x.id !== id); mockAudit('Revoked auto-approve grant', '', 'reject'); return null; }, 180),
  // ---- 2026-10-23: extend a grant, pause or resume a rule ----
  // PATCH /admin/grants/{id}: `expiresAt` is required (null = no end), a past
  // time is a 400, and an ENDED grant is a 409 `grant_ended`: moving its end
  // would give access again, and that is a new grant. Earlier is accepted too.
  adminExtendGrant: (id, b) => mockDelay(() => {
    const g = ADMIN.grants.find(x => x.id === id);
    if (!g) return mockFail('No active grant to extend.', 404, 'not_found');
    if (!b || !('expiresAt' in b)) return mockFail('Send expiresAt: an ISO-8601 time, or null for no end.', 400, 'bad_request');
    if (g.expiresAt && new Date(g.expiresAt) <= new Date()) return mockFail('This grant ended on ' + g.expiresAt.slice(0, 16).replace('T', ' ') + ' UTC. Readers already treat it as no access, so it cannot be extended. Grant the access again with POST /admin/grants.', 409, 'grant_ended');
    if (b.expiresAt && new Date(b.expiresAt) <= new Date()) return mockFail('expiresAt is in the past. Send a later time, or null for no end.', 400, 'bad_request');
    const longer = !b.expiresAt || (g.expiresAt && b.expiresAt > g.expiresAt);
    g.expiresAt = b.expiresAt || null;
    mockAudit((longer ? 'Extended' : 'Shortened') + ' grant to ' + (g.expiresAt ? g.expiresAt.slice(0, 10) : 'no end'), g.subject + ' → ' + g.connectionId + (b.reason ? ' · ' + b.reason : ''), 'grant');
    return { ...g };
  }, 220),
  // PATCH /admin/auto-grants/{id}: `{enabled}` only. An ended rule is a 409
  // `rule_ended`. A no-op answers `changed: false` and writes no audit row.
  adminSetAutoGrant: (id, enabled) => mockDelay(() => {
    const a = ADMIN.auto.find(x => x.id === id);
    if (!a) return mockFail('No such auto-grant.', 404, 'not_found');
    if (a.expiresAt && new Date(a.expiresAt) <= new Date()) return mockFail('This auto-approve rule ended. Switching it on or off changes nothing. Create a new rule instead.', 409, 'rule_ended');
    const changed = (a.enabled !== false) !== !!enabled;
    if (changed) { a.enabled = !!enabled; mockAudit((enabled ? 'Resumed' : 'Paused') + ' auto-approve rule', a.user + ' → ' + (a.connectionId || 'every server'), enabled ? 'auto' : 'reject'); }
    return { ...a, changed };
  }, 200),
  // POST /admin/auto-grants/bulk (CODE 2026-09-23 §4): one subject — a person OR
  // a team — many targets, ONE tier, ONE window, ALL OR NOTHING. Any refusal is
  // a 409 listing every refused target, and nothing is written.
  adminAddAutoGrantsBulk: (b) => mockDelay(() => {
    const type = b.subjectType === 'team' ? 'team' : 'user';
    const tier = String(b.tier || '').toUpperCase();
    if (tier === 'DDL') return mockFail(MOCK_AUTO_TIER_SAY, 400, 'tier_not_allowed');
    if (['RO', 'RW'].indexOf(tier) < 0) return mockFail('tier must be RO or RW.', 400, 'bad_tier');
    const team = type === 'team' ? ADMIN.teams.find(t => t.name === b.subject || t.id === b.subject) : null;
    if (type === 'team' && !team) return mockFail('No such team.', 404, 'no_team');
    const user = type === 'team' ? team.name + ' (team)' : String(b.subject || '').trim();
    if (!user) return mockFail('Pick who this is for.', 400, 'bad_subject');
    const targets = (b.targets || []).map(t => ({ connectionId: t.connectionId,
      databaseId: t.databaseId == null || ['', '*', 'all', 'any'].indexOf(String(t.databaseId).toLowerCase()) >= 0 ? null : String(t.databaseId) }));
    if (!targets.length) return mockFail('Add at least one target.', 400, 'no_targets');
    // The end is checked before the dry run, so a preview refuses what a save
    // would refuse (the server does it after the per-target refusals).
    const badEnd = mockAutoEndRefusal(b.expiresAt, b.expiresInMinutes); if (badEnd) return badEnd;
    const refused = [], seen = {};
    const reach = mockReachOf(type, type === 'team' ? team.name : user);
    const whoSay = mockSubjectName(type, type === 'team' ? team.name : user);
    const no = (t, reason) => refused.push(mockAutoRefusal(t.connectionId, t.databaseId, reason));
    targets.forEach(t => {
      const k = t.connectionId + '/' + (t.databaseId || '*');
      const c = t.connectionId ? connRegistry().find(x => x.id === t.connectionId) : null;
      if (seen[k]) no(t, 'Listed twice.');
      else if (t.connectionId && !c) no(t, 'No such connection.');
      else if (c && c.enabled === false) no(t, c.name + ' is disabled.');
      else if (c && t.databaseId && (c.databases || []).length && !c.databases.some(d => d.id === t.databaseId || d.name === t.databaseId)) no(t, 'There is no database “' + t.databaseId + '” on ' + c.name + '.');
      else if (!reach(t.connectionId || null, t.databaseId)) no(t, mockNoReach(whoSay, t.connectionId, t.databaseId));
      else if (ADMIN.auto.some(a => a.user === user && (a.connectionId || null) === (t.connectionId || null) && (a.databaseId || null) === t.databaseId)) no(t, 'Already exempt here.');
      seen[k] = 1;
    });
    if (refused.length) return mockFail(refused.length + ' of ' + targets.length + ' refused. QueryHub wrote nothing.', 409, 'refused', { refused });
    if (b.dryRun) return { dryRun: true, applied: 0, ids: [], targets };
    const exp = b.expiresAt || (b.expiresInMinutes ? isoIn(60000 * b.expiresInMinutes) : null);
    const person = type === 'user' ? ADMIN.people.find(p => p.handle === user || p.id === user) : null;
    const rows = targets.map(t => ({ id: mockId('a'), user, userName: person ? person.name : null, tier, connectionId: t.connectionId,
      databaseId: t.databaseId, expiresAt: exp, reason: b.reason || null, createdBy: 'dba.amara', createdByName: 'Amara Osei' }));
    ADMIN.auto = rows.concat(ADMIN.auto);
    mockAudit('Created auto-approve grants', user + ' → ' + targets.length + ' target' + (targets.length === 1 ? '' : 's') + ' · ' + tier, 'auto');
    return { applied: rows.length, ids: rows.map(r => r.id), targets };
  }, 260),
  // GET /admin/auto-approve-requests + POST /admin/auto-approve-requests/{id}/decision
  // (design 2026-09-22 §3, NEW). Approve WRITES the auto-approve row — the
  // window starts at the decision, not at the ask, so a request that sat for two
  // days still gets the length that was asked for.
  adminAutoRequests: () => mockDelay(() => ({ requests: ADMIN.autoReqs.filter(r => r.status === 'submitted') }), 160),
  adminDecideAutoRequest: (id, b) => mockDelay(() => {
    const r = ADMIN.autoReqs.find(x => x.id === id);
    if (!r || r.status !== 'submitted') return mockFail('That request was already decided.', 409, 'decided');
    r.status = b && b.approve ? 'approved' : 'rejected';
    let grantId = null;
    if (b && b.approve) {
      grantId = mockId('a');
      const ms = r.days ? 86400000 * r.days : 60000 * (r.windowMinutes || 60);
      ADMIN.auto = [{ id: grantId, user: r.requester, userName: r.requesterName, tier: r.tier, connectionId: r.connectionId, databaseId: r.databaseId,
        expiresAt: isoIn(ms), createdBy: 'dba.amara', createdByName: 'Amara Osei', reason: r.reason }, ...ADMIN.auto];
    }
    mockAudit(b && b.approve ? 'Granted requested auto-approve' : 'Declined auto-approve request', r.requester + ' → ' + r.connectionId + ' · ' + (r.windowLabel || ''), b && b.approve ? 'auto' : 'reject');
    return { id, status: r.status, grantId };
  }, 220),
  adminScopes: () => mockDelay(() => ({ scopes: ADMIN.scopes.slice() }), 180),
  adminSaveScope: (b) => mockDelay(() => {
    // `expiresAt` (migration 147, 2026-10-23), as the server reads it: sent,
    // it is the new end (null = none). Left out, a stored end that is still
    // ahead is kept. A past date is a 400, and so is a super-admin with an end.
    const sent = 'expiresAt' in b;
    if (sent && b.expiresAt && new Date(b.expiresAt) <= new Date()) return mockFail('expiresAt is in the past. Send a later time, or null for no end.', 400, 'bad_request');
    const ex = ADMIN.scopes.find(s => s.id === b.admin || s.admin === b.admin);
    const kept = ex && ex.expiresAt && new Date(ex.expiresAt) > new Date() ? ex.expiresAt : null;
    const end = sent ? (b.expiresAt || null) : kept;
    if (b.role !== 'super' && (b.canApprove || []).some(t => String(t).toUpperCase() === 'DDL')) return mockFail(MOCK_APPROVER_SCOPE_SAY, 400, 'tier_not_allowed');
    if (b.role === 'super' && end) return mockFail('A super-admin has no end date. Send expiresAt: null to make this role permanent, or keep role dba with the end date.', 400, 'bad_request');
    if (ex) { Object.assign(ex, { role: b.role, canApprove: b.canApprove, connections: b.connections, expiresAt: end }); mockAudit('Updated admin scope', ex.admin, 'scope'); return ex; }
    const row = { id: mockId('s'), admin: b.admin, role: b.role, canApprove: b.canApprove, connections: b.connections, expiresAt: end };
    ADMIN.scopes = [row, ...ADMIN.scopes];
    mockAudit('Added admin', b.admin + ' · ' + b.role, 'scope');
    return row;
  }, 240),
  // ---- admin: roles (scoped approver / granter / importer / admin) ----
  // The new authorization model can express a SCOPED approver — "approves this
  // team's requests, up to RW, on this server" — which the admins table never
  // could. `GET` returns direct rows (created here, editable) followed by rows
  // MIRRORED from the admins table: read-only, and shown rather than filtered
  // out because they are what the system actually enforces. A list that omitted
  // them would disagree with the answers people get.
  adminRoles: () => mockDelay(() => ({ roles: roleRegistry(), enforced: MOCK_ROLES_ENFORCED }), 200),
  // PATCH /admin/roles/{id} (design 2026-09-22 §6, NEW). The subject is the one
  // field that cannot change — a role moved to somebody else is a revoke and a
  // grant, and has to read that way in the audit log. Everything else runs the
  // SAME checks as create, and the reply carries `before` so the audit row (and
  // the toast) can say what the row was.
  adminUpdateRole: (id, b) => mockDelay(() => {
    if (String(id).indexOf('mirror:') === 0) return mockFail('This role mirrors the admins table — change it in Admin scopes.', 409, 'mirrored');
    const r = ADMIN.roles.find(x => x.id === id);
    if (!r) return mockFail('No such active role.', 404, 'not_found');
    if (r.level) return mockFail('This person is a Jr DBA. You cannot edit this role here.', 409, 'jr_level');
    if (r.source === 'synced') return mockFail('A sync controls this role. Change it at its source.', 409, 'synced');
    if (b.subject && b.subject !== r.subject) return mockFail('A role cannot move to another person — revoke it and create one for them.', 400, 'subject_immutable');
    // A field that is SENT is set; a field left out is kept (CODE 2026-09-23 §4).
    // A bare null cannot say both "not editing" and "widen", so widening and
    // removing are flags of their own: scopeTeamAll / scopeTargetAll widen a
    // scope to everything, clearMaxTier / clearValidUntil drop the ceiling / end.
    const has = (k) => Object.prototype.hasOwnProperty.call(b, k) && b[k] != null;
    const role = has('role') ? b.role : r.role;
    if (QH_ROLE_KEYS.indexOf(role) < 0) return mockFail('Unknown role.', 400, 'bad_role');
    const teamId = b.scopeTeamAll ? null : has('scopeTeamId') ? b.scopeTeamId : r.scopeTeamId;
    const targetId = b.scopeTargetAll ? null : has('scopeTargetId') ? b.scopeTargetId : r.scopeTargetId;
    const tier = b.clearMaxTier ? null : has('maxTier') ? String(b.maxTier).toUpperCase() : r.maxTier;
    const until = b.clearValidUntil ? null : has('validUntil') ? b.validUntil : r.validUntil;
    if (role === 'admin' && (teamId || targetId || tier)) return mockFail('An admin is fleet-wide. Use approver for a scoped role.', 400, 'admin_scope');
    if (tier && role !== 'admin' && role !== 'approver') return mockFail('A tier ceiling only applies to admin and approver.', 400, 'tier_scope');
    if (role === 'approver' && ['RO', 'RW'].indexOf(tier) < 0) return mockFail(MOCK_APPROVER_ROLE_SAY, 400, 'tier_not_allowed');
    const team = teamId ? (ADMIN.teams || []).find(t => t.id === teamId) : null;
    if (teamId && !team) return mockFail('No such team.', 404, 'no_team');
    // The alias — what the form holds — is accepted as well as the id.
    const conn = targetId ? connRegistry().find(c => c.id === targetId || c.name === targetId) : null;
    if (targetId && !conn) return mockFail('No such connection.', 404, 'no_target');
    const before = { ...r };
    const next = { role, scopeTeamId: team ? team.id : null, scopeTeamName: team ? team.name : null,
      scopeTargetId: conn ? conn.id : null, scopeTargetName: conn ? conn.name : null,
      maxTier: tier || null, validUntil: until || null, reason: has('reason') ? (b.reason || null) : r.reason };
    const same = Object.keys(next).every(k => (next[k] || null) === (r[k] || null));
    if (same) return { id: r.id, replaced: false, before, changed: false, name: r.name };
    Object.assign(r, next);
    mockAudit('Changed role', r.name + ' · ' + before.role + (before.scopeTeamName ? ' · ' + before.scopeTeamName : '') + ' → ' + r.role + (r.scopeTeamName ? ' · ' + r.scopeTeamName : ''), 'scope');
    return { id: r.id, replaced: false, before, changed: true, name: r.name };
  }, 260),
  adminAddRole: (b) => mockDelay(() => {
    if (QH_ROLE_KEYS.indexOf(b.role) < 0) return mockFail('Unknown role. One of: ' + QH_ROLE_KEYS.join(', ') + '.', 400, 'bad_role');
    // Admin is fleet-wide by definition, so a scope on it is a 400 and not a
    // silently-dropped field. The form retires the scope controls when admin is
    // picked; this is the backstop, mirroring the server.
    if (b.role === 'admin' && (b.scopeTeamId || b.scopeTargetId || b.maxTier)) {
      return mockFail('An admin is fleet-wide. Use approver for a scoped role.', 400, 'admin_scope');
    }
    const tier = b.maxTier ? String(b.maxTier).toUpperCase() : null;
    if (tier && ['RO', 'RW', 'DDL'].indexOf(tier) < 0) return mockFail('maxTier must be RO, RW or DDL.', 400, 'bad_tier');
    // Nothing reads a ceiling on a granter or an importer, so it is refused
    // rather than stored (CODE brief 2026-09-07 §1) — a stored value nothing
    // reads is the `databaseId: '*'` bug in another field.
    if (tier && b.role !== 'admin' && b.role !== 'approver') {
      return mockFail('A tier ceiling only applies to admin and approver — nothing reads it on a ' + b.role + '. Leave it empty.', 400, 'tier_scope');
    }
    if (b.role === 'approver' && ['RO', 'RW'].indexOf(tier) < 0) return mockFail(MOCK_APPROVER_ROLE_SAY, 400, 'tier_not_allowed');
    const known = ADMIN.people.find(p => p.handle === b.subject || p.id === b.subject)
      || ADMIN.scopes.find(s => s.admin === b.subject || s.id === b.subject);
    if (!known) {
      // A directory hit with no QueryHub account is still a 404: the role is
      // keyed to a principal the app has never seen sign in. The message names
      // the person when the directory knows them, because "unknown id" for
      // somebody who obviously exists reads as a bug in the picker.
      const dir = mockDirectory(b.subject);
      return mockFail((dir ? dir.name : b.subject) + ' has no QueryHub account yet — they need to sign in once before a role can be given.', 404, 'no_account');
    }
    const team = (ADMIN.teams || []).find(t => t.id === b.scopeTeamId || t.name === b.scopeTeamId);
    if (b.scopeTeamId && !team) return mockFail('No such team.', 404, 'no_team');
    const conn = connRegistry().find(c => c.id === b.scopeTargetId || c.name === b.scopeTargetId);
    // Migration 110's partial unique index: a role is immutable, so a second post
    // over the same scope is a 409 naming the row rather than a second live row
    // that resolves to the wider of the two while the narrower keeps rendering
    // like a restriction in force (CODE brief 2026-09-07 §6).
    const dupe = ADMIN.roles.find(r => r.subject === (known.handle || known.admin || b.subject) && r.role === b.role
      && (r.scopeTeamId || null) === (team ? team.id : null) && (r.scopeTargetId || null) === (conn ? conn.id : null));
    if (dupe) {
      return mockFail('This person already holds ' + b.role + ' over that scope (role ' + dupe.id + '). QueryHub did not change it. To change its ceiling or expiry, revoke it first.', 409, 'duplicate', { roleId: dupe.id });
    }
    const row = {
      id: mockId('r'), subject: known.handle || known.admin || b.subject, name: mockRoleName(b.subject),
      role: b.role,
      scopeTeamId: team ? team.id : null, scopeTeamName: team ? team.name : null,
      scopeTargetId: conn ? conn.id : null, scopeTargetName: conn ? conn.name : null,
      maxTier: tier, validUntil: b.validUntil || null,
      reason: b.reason || null, source: 'direct',
    };
    ADMIN.roles = [row, ...ADMIN.roles];
    mockAudit('Added role', row.name + ' · ' + row.role + (row.scopeTeamName ? ' · ' + row.scopeTeamName : '') + (row.maxTier ? ' · up to ' + row.maxTier : ''), 'scope');
    return row;
  }, 260),
  adminDelRole: (id) => mockDelay(() => {
    // A mirrored row is refused with the source named, because "revoke failed"
    // leaves the admin with nowhere to go.
    if (String(id).indexOf('mirror:') === 0) {
      return mockFail('This role mirrors the admins table — remove it there instead.', 409, 'mirrored');
    }
    const r = ADMIN.roles.find(x => x.id === id);
    if (!r) return mockFail('No such active role.', 404, 'not_found');
    ADMIN.roles = ADMIN.roles.filter(x => x.id !== id);
    if (r) mockAudit('Removed role', r.name + ' · ' + r.role, 'reject');
    return null;
  }, 200),
  adminDelScope: (id) => mockDelay(() => {
    const s = ADMIN.scopes.find(x => x.id === id);
    if (s && s.role === 'super' && ADMIN.scopes.filter(x => x.role === 'super').length < 2) return mockFail('Refusing to remove the last super-admin.', 409, 'conflict');
    ADMIN.scopes = ADMIN.scopes.filter(x => x.id !== id);
    if (s) mockAudit('Removed admin', s.admin, 'reject');
    return null;
  }, 200),

  // ---- admin: connections registry ----
  adminConnections: () => mockDelay(() => ({ connections: connRegistry().slice() }), 220),
  // The tag vocabulary, DERIVED from the fleet rather than stored beside it: a
  // key exists because some connection carries it, so a key nobody uses cannot
  // linger in the picker after its last target is gone. Reserved keys are always
  // present, at zero usage if need be. Values come with counts, so the form can
  // offer what the fleet already says instead of inviting a fourth spelling of
  // the same account id.
  adminTagKeys: () => mockDelay(() => {
    const keys = {};
    (window.QH_TAG_KEYS || []).forEach(t => { keys[t.key] = { key: t.key, label: t.label, reserved: true, count: 0, values: {} }; });
    connRegistry().forEach(c => Object.keys(c.tags || {}).forEach(k => {
      const v = c.tags[k];
      if (v == null || v === '') return;
      if (!keys[k]) keys[k] = { key: k, label: k, reserved: false, count: 0, values: {} };
      keys[k].count++;
      keys[k].values[v] = (keys[k].values[v] || 0) + 1;
    }));
    return { keys: Object.keys(keys).map(k => ({ ...keys[k], values: Object.keys(keys[k].values).sort().map(v => ({ value: v, count: keys[k].values[v] })) })) };
  }, 180),
  adminCreateConnection: (b) => mockDelay(() => {
    const reg = connRegistry();
    if (reg.some(c => c.name === b.alias)) return mockFail('A connection named “' + b.alias + '” already exists.', 409, 'conflict');
    const eid = b.engine || 'postgres';
    const creds = { ro: { username: '', configured: false, placeholder: false }, rw: { username: '', configured: false, placeholder: false }, ddl: { username: '', configured: false, placeholder: false } };
    Object.keys(b.credentials || {}).forEach(t => { if (creds[t]) creds[t] = { username: (b.credentials[t] || {}).username || '', configured: !!(b.credentials[t] || {}).password, placeholder: false }; });
    const row = { id: b.alias, name: b.alias, engineId: eid, engine: mockEngineName(eid),
      env: 'production', enabled: false, host: b.host, port: b.port || DEFAULT_PORT[eid], defaultDatabase: b.defaultDatabase,
      notes: b.notes || '', databases: [{ id: b.defaultDatabase, name: b.defaultDatabase, tier: 'RO' }], credentials: creds,
      tags: mockNormTags(b.tags || {}).tags || {} };
    ADMIN.connections = [...reg, row];
    mockAudit('Registered connection', row.name + ' · ' + row.host, 'scope');
    return row;
  }, 420),
  adminUpdateConnection: (conn, b) => mockDelay(() => {
    const row = connRegistry().find(c => c.id === conn);
    if (!row) return mockFail('Unknown connection.', 404, 'not_found');
    // A host or port change keeps the stored logins only on confirmation
    // (2026-11-20): the server answers 409 confirmation_required with reasons
    // when stored credentials exist, the body sends no password and no
    // `confirmCredentials: true`. Checked first, so nothing changes on a 409.
    const hostMoves = (b.host != null && b.host !== row.host) || (b.port != null && Number(b.port) !== Number(row.port));
    const stored = Object.keys(row.credentials || {}).filter(t => (row.credentials[t] || {}).configured);
    const sent = Object.keys(b.credentials || {}).some(t => (b.credentials[t] || {}).password);
    if (hostMoves && stored.length && !sent && b.confirmCredentials !== true) {
      const reasons = ['The address changes from ' + row.host + ':' + row.port + ' to ' + (b.host != null ? b.host : row.host) + ':' + (b.port != null ? b.port : row.port) + '.',
        'The stored ' + stored.map(t => t.toUpperCase()).join(', ') + ' login' + (stored.length === 1 ? '' : 's') + ' will connect to the new address.'];
      return mockFail('Confirm that the stored logins stay for the new address.', 409, 'confirmation_required', { reasons });
    }
    if (b.alias) { row.name = b.alias; }
    ['host', 'port', 'defaultDatabase', 'notes'].forEach(k => { if (b[k] != null) row[k] = b[k]; });
    if (b.engine) { row.engineId = b.engine; row.engine = mockEngineName(b.engine); }
    if (b.enabled != null) row.enabled = !!b.enabled;
    // Tags arrive as the WHOLE bag and replace it. A merge patch cannot express
    // “this key is gone”, and a tag that survives its own deletion is worse than
    // no tag at all: it keeps answering for a machine that has moved.
    // `null`/absent = not editing tags; `{}` clears them. Server-side limits
    // (CODE_TO_DESIGN_BRIEF 2026-08-15 §1.2) are enforced here too, so the form
    // meets them in the prototype rather than in production.
    if (b.tags) {
      const t = mockNormTags(b.tags);
      if (t.error) return mockFail(t.error, 400, 'invalid_tags');
      row.tags = t.tags;
    } else if (b.tags !== undefined && b.tags !== null) {
      row.tags = {};
    }
    Object.keys(b.credentials || {}).forEach(t => {
      const inc = b.credentials[t] || {};
      row.credentials[t] = { username: inc.username || (row.credentials[t] || {}).username || '', configured: inc.password ? true : !!(row.credentials[t] || {}).configured, placeholder: false };
    });
    mockAudit('Updated connection', row.name + (b.tags ? ' · ' + ((window.qhHosting && window.qhHosting(row)) || 'untagged') : ''), 'scope');
    return row;
  }, 380),
  adminDeleteConnection: (conn) => mockDelay(() => {
    const row = connRegistry().find(c => c.id === conn);
    if (!row) return mockFail('Unknown connection.', 404, 'not_found');
    const inUse = ADMIN.grants.some(g => g.connectionId === conn);
    if (inUse) { row.enabled = false; mockAudit('Disabled connection (in use)', row.name, 'reject'); return { deleted: false, disabled: true, reason: 'Connection “' + row.name + '” still has live grants — disabled instead of deleted.' }; }
    ADMIN.connections = connRegistry().filter(c => c.id !== conn);
    mockAudit('Deleted connection', row.name, 'reject');
    return { deleted: true, disabled: false, reason: null };
  }, 360),
  // Owner teams (CODE 2026-10-05 (g)). The owning team's lead approves the
  // requests sent to the connection, from anyone, up to the fleet's ceiling.
  // MOCK: a team's first member stands in for its lead, because the mock teams
  // carry no lead. The ceiling is RO, as on the live fleet.
  // ---- admin: grants on every server (CODE 2026-10-06 (c)) ----
  // RO only. A row with `autoApprove` is a waiver: it gives no access. A mirrored row
  // (`syncedFrom`) cannot be revoked here. Writes are super-admin only.
  adminFleetGrants: () => mockDelay(() => ({ grants: mockFleet().slice() }), 200),
  adminAddFleetGrant: (b) => mockDelay(() => {
    if (!mockUser() || mockUser().role !== 'super') return mockFail('Super-admin access required.', 403, 'forbidden');
    const p = b || {};
    if (p.autoApprove) { const badTier = mockAutoTierRefusal(p.tier || 'RO'); if (badTier) return badTier; }
    if (String(p.tier || 'ro').toLowerCase() !== 'ro') return mockFail('A grant on every server is read-only. Use tier ro.', 400, 'bad_request');
    if (p.autoApprove) { const badEnd = mockAutoEndRefusal(p.expiresAt); if (badEnd) return badEnd; }
    if (p.subjectType !== 'user' && p.subjectType !== 'team') return mockFail('subjectType must be user or team.', 400, 'bad_request');
    const subject = String(p.subject || '').trim();
    const person = p.subjectType === 'user' ? ADMIN.people.find(x => x.handle === subject || x.slackId === subject) : null;
    const team = p.subjectType === 'team' ? ADMIN.teams.find(t => t.name === subject || t.id === subject) : null;
    if (!person && !team) return mockFail('Unknown ' + (p.subjectType === 'team' ? 'team' : 'person') + ': ' + subject + '.', 404, 'not_found');
    const key = person ? person.handle : team.name;
    const has = (auto) => mockFleet().some(g => g.subjectType === p.subjectType && g.subject === key && !!g.autoApprove === auto);
    const kinds = [false, true].filter(auto => (!auto || p.autoApprove) && !has(auto));
    if (!kinds.length)
      return mockFail(key + ' already has read-only access to every server.', 409, 'conflict');
    if (!String(p.reason || '').trim()) return mockFail('Write a reason.', 400, 'reason_required');
    const made = kinds.map(auto => ({ id: mockId(auto ? 'fw' : 'fg'), subjectType: p.subjectType, subject: key, subjectName: person ? person.name : team.name, tier: 'RO',
      autoApprove: auto, reason: String(p.reason).trim(), expiresAt: p.expiresAt || null, createdAt: isoNow(), syncedFrom: null }));
    ADMIN.fleet = [...made, ...ADMIN.fleet];
    const grant = made.find(r => !r.autoApprove), waiver = made.find(r => r.autoApprove);
    mockAudit('Granted RO on every server', made[0].subjectName + (waiver ? ' · reads auto-approved' : ''), 'grant');
    return { id: grant ? grant.id : null, waiverId: waiver ? waiver.id : null, subjectName: made[0].subjectName, tier: 'RO', autoApprove: !!waiver };
  }, 260),
  adminRevokeFleetGrant: (id, o) => mockDelay(() => {
    if (!mockUser() || mockUser().role !== 'super') return mockFail('Super-admin access required.', 403, 'forbidden');
    const r = mockFleet().find(g => g.id === id);
    if (!r) return mockFail('No such grant.', 404, 'not_found');
    if (r.syncedFrom) return mockFail('This grant comes from ' + r.syncedFrom + '. Change it there.', 409, 'mirrored');
    // The waiver of the same subject goes with its grant, as on the server.
    const waiverToo = !r.autoApprove && ADMIN.fleet.some(g => g.autoApprove && !g.syncedFrom && g.subjectType === r.subjectType && g.subject === r.subject);
    ADMIN.fleet = ADMIN.fleet.filter(g => g.id !== id && !(waiverToo && g.autoApprove && !g.syncedFrom && g.subjectType === r.subjectType && g.subject === r.subject));
    const why = o && typeof o.reason === 'string' ? o.reason.trim() : '';
    mockAudit('Revoked RO on every server', r.subjectName + (waiverToo ? ' · and its waiver' : '') + (why ? ' · reason: ' + why : ''), 'reject');
    return null;
  }, 220),
  adminSetSuperAdminOnly: (conn, on) => mockDelay(() => {
    if (!mockUser() || mockUser().role !== 'super') return mockFail('Super-admin access required.', 403, 'forbidden');
    const row = connRegistry().find(c => c.id === conn || c.name === conn);
    if (!row) return mockFail('Unknown connection.', 404, 'not_found');
    const changed = !!row.superAdminOnly !== !!on;
    row.superAdminOnly = !!on;
    if (changed) mockAudit(on ? 'Made connection super-admin only' : 'Opened connection to fleet grants', row.name, on ? 'reject' : 'grant');
    return { connectionId: row.id, superAdminOnly: row.superAdminOnly, changed };
  }, 220),
  // AI assistant and MCP clients per connection (2026-11-20). Same shape and
  // permission as super-admin-only.
  adminSetAiAllowed: (conn, allowed) => mockDelay(() => {
    if (!mockUser() || mockUser().role !== 'super') return mockFail('Super-admin access required.', 403, 'forbidden');
    const row = connRegistry().find(c => c.id === conn || c.name === conn);
    if (!row) return mockFail('Unknown connection.', 404, 'not_found');
    const changed = (row.aiAllowed !== false) !== !!allowed;
    row.aiAllowed = !!allowed;
    if (changed) mockAudit(allowed ? 'Opened connection to the AI assistant' : 'Closed connection to the AI assistant', row.name, allowed ? 'grant' : 'reject');
    return { connectionId: row.id, aiAllowed: row.aiAllowed, changed };
  }, 220),
  adminSetMcpAllowed: (conn, allowed) => mockDelay(() => {
    if (!mockUser() || mockUser().role !== 'super') return mockFail('Super-admin access required.', 403, 'forbidden');
    const row = connRegistry().find(c => c.id === conn || c.name === conn);
    if (!row) return mockFail('Unknown connection.', 404, 'not_found');
    const changed = (row.mcpAllowed !== false) !== !!allowed;
    row.mcpAllowed = !!allowed;
    if (changed) mockAudit(allowed ? 'Opened connection to MCP clients' : 'Closed connection to MCP clients', row.name, allowed ? 'grant' : 'reject');
    return { connectionId: row.id, mcpAllowed: row.mcpAllowed, changed };
  }, 220),
  adminConnectionOwners: (conn) => mockDelay(() => {
    const row = connRegistry().find(c => c.id === conn);
    if (!row) return mockFail('Unknown connection.', 404, 'not_found');
    const st = mockOwnerState(row);
    const names = (row.databases || []).map(d => d.name);
    return { ...st, maxTier: 'RO', databases: names,
      databaseOwners: st.databaseOwners.map(o => ({ ...o, inCatalog: names.indexOf(o.database) >= 0 })),
      teams: ADMIN.teams.map(t => mockTeamRef(t.id)) };
  }, 200),
  // The legacy calls. A connection that has an owner refuses a second one.
  adminAddConnectionOwner: (conn, teamId) => mockDelay(() => {
    const row = connRegistry().find(c => c.id === conn);
    if (!row) return mockFail('Unknown connection.', 404, 'not_found');
    const team = ADMIN.teams.find(t => t.id === teamId);
    if (!team) return mockFail('That team does not exist.', 404, 'not_found');
    row.owners = row.owners || [];
    if (row.owners.some(o => o.id === teamId)) return mockFail(team.name + ' already owns ' + row.name + '.', 409, 'conflict');
    if (row.owners.length) return mockFail(row.name + ' has an owner team. A connection has one owner team. Change the owner instead.', 409, 'conflict');
    const before = mockOwnerState(row).approvers;
    row.owners = [mockTeamRef(team.id, null)];
    mockAudit('Added owner', team.name + ' · ' + row.name, 'grant');
    return mockOwnerResult(row, before);
  }, 260),
  adminRemoveConnectionOwner: (conn, teamId) => mockDelay(() => {
    const row = connRegistry().find(c => c.id === conn);
    if (!row) return mockFail('Unknown connection.', 404, 'not_found');
    const own = (row.owners || []).find(o => o.id === teamId);
    if (!own) return mockFail('That team does not own ' + row.name + '.', 404, 'not_found');
    if (own.syncedFrom) return mockFail("The '" + own.syncedFrom + "' sync maintains this owner. Its next run would add the owner again. Change the list of that sync.", 409, 'conflict');
    const before = mockOwnerState(row).approvers;
    row.owners = row.owners.filter(o => o.id !== teamId);
    mockAudit('Removed owner', own.name + ' · ' + row.name, 'reject');
    return mockOwnerResult(row, before);
  }, 260),
  // PUT .../owner (2026-12-04). One owner team or none. A new owner removes
  // its own override, if it had one. A synced owner refuses with 409. The
  // other overrides stay.
  adminSetConnectionOwner: (conn, teamId) => mockDelay(() => {
    const row = connRegistry().find(c => c.id === conn);
    if (!row) return mockFail('Unknown connection.', 404, 'not_found');
    const synced = (row.owners || []).find(o => o.syncedFrom);
    if (synced) return mockFail("The '" + synced.syncedFrom + "' sync maintains the owner of " + row.name + '. Change it in that sync.', 409, 'conflict');
    const before = mockOwnerState(row).approvers;
    if (teamId == null || teamId === '') {
      if (!(row.owners || []).length) return mockOwnerResult(row, before);
      const gone = row.owners.map(o => o.name).join(', ');
      row.owners = [];
      mockAudit('Removed connection owner', gone + ' · ' + row.name, 'reject');
      return mockOwnerResult(row, before);
    }
    const team = ADMIN.teams.find(t => t.id === teamId);
    if (!team) return mockFail('That team does not exist.', 404, 'not_found');
    if ((row.owners || []).length === 1 && row.owners[0].id === team.id) return mockOwnerResult(row, before);
    const removed = (row.databaseOwners || []).filter(o => o.team && o.team.id === team.id).map(o => o.database);
    row.databaseOwners = (row.databaseOwners || []).filter(o => !(o.team && o.team.id === team.id));
    row.owners = [mockTeamRef(team.id, null)];
    mockAudit('Set connection owner', team.name + ' · ' + row.name, 'grant');
    const warnings = mockLeadsOf(team.id).length ? [] : [team.name + ' has no lead in QueryHub. Only admins approve requests to ' + row.name + '.'];
    return mockOwnerResult(row, before, { overridesRemoved: removed, warnings });
  }, 260),
  // PUT .../databases/{db}/owner: an override. The connection owner's team is
  // refused, and so is a synced override.
  adminSetDatabaseOwner: (conn, db, teamId) => mockDelay(() => {
    const row = connRegistry().find(c => c.id === conn);
    if (!row) return mockFail('Unknown connection.', 404, 'not_found');
    const team = ADMIN.teams.find(t => t.id === teamId);
    if (!team) return mockFail('That team does not exist.', 404, 'not_found');
    if ((row.owners || []).some(o => o.id === team.id)) return mockFail(team.name + ' owns ' + row.name + ' already. It owns ' + db + ' through the connection.', 409, 'conflict');
    const cur = (row.databaseOwners || []).find(o => o.database === db);
    if (cur && cur.syncedFrom) return mockFail("The '" + cur.syncedFrom + "' sync maintains the owner of " + db + '. Change it in that sync.', 409, 'conflict');
    const before = mockOwnerState(row).approvers;
    if (cur && cur.team && cur.team.id === team.id) return mockOwnerResult(row, before);
    row.databaseOwners = (row.databaseOwners || []).filter(o => o.database !== db).concat([{ database: db, team: mockTeamRef(team.id), syncedFrom: null }]);
    mockAudit('Set database owner', team.name + ' · ' + row.name + '/' + db, 'grant');
    const warnings = mockLeadsOf(team.id).length ? [] : [team.name + ' has no lead in QueryHub. Only admins approve requests to ' + db + '.'];
    return mockOwnerResult(row, before, { warnings });
  }, 260),
  // DELETE .../databases/{db}/owner: the database follows the connection owner again.
  adminRemoveDatabaseOwner: (conn, db) => mockDelay(() => {
    const row = connRegistry().find(c => c.id === conn);
    if (!row) return mockFail('Unknown connection.', 404, 'not_found');
    const cur = (row.databaseOwners || []).find(o => o.database === db);
    if (!cur) return mockFail(db + ' has no override on ' + row.name + '.', 404, 'not_found');
    if (cur.syncedFrom) return mockFail("The '" + cur.syncedFrom + "' sync maintains the owner of " + db + '. Change it in that sync.', 409, 'conflict');
    const before = mockOwnerState(row).approvers;
    row.databaseOwners = row.databaseOwners.filter(o => o.database !== db);
    mockAudit('Removed database owner', cur.team.name + ' · ' + row.name + '/' + db, 'reject');
    return mockOwnerResult(row, before);
  }, 260),
  // MOCK reachability probes: a host with "bad"/"unknown" in it fails, the rest
  // answer ok. Real ones open a connection with the tier's stored credential.
  adminTestNewConnection: (b) => mockDelay(() => {
    const bad = /bad|unknown|invalid/i.test(b.host || '');
    return bad ? { ok: false, error: 'could not translate host name to an address', latencyMs: null, serverVersion: null }
      : { ok: true, error: null, latencyMs: 18 + ((b.host || '').length * 3 % 40), serverVersion: mockEngineVer(b.engine) };
  }, 700),
  adminTestConnection: (conn) => mockDelay(() => {
    const row = connRegistry().find(c => c.id === conn);
    if (!row) return mockFail('Unknown connection.', 404, 'not_found');
    const login = row.replicaOf ? (connRegistry().find(c => c.name === row.replicaOf) || row) : row;
    if (!login.credentials.ro.configured) return { ok: false, error: 'no read-only credentials stored', latencyMs: null, serverVersion: null };
    return { ok: true, error: null, latencyMs: 16 + (row.id.length * 5 % 40), serverVersion: mockEngineVer(row.engineId) };
  }, 620),
  // POST /connections/{conn}/schema-refresh, with `?database=<name>` for ONE
  // database instead of every database on the connection (2026-08-20). Requires
  // the `review` capability, so the sidebar hides the item for a developer.
  adminSchemaRefresh: (conn, database) => mockDelay(() => {
    const row = connRegistry().find(c => c.id === conn);
    if (!row) return mockFail('Unknown connection.', 404, 'not_found');
    const dbs = database ? row.databases.filter(d => d.name === database || d.id === database) : row.databases;
    if (database && !dbs.length) return mockFail('There is no database "' + database + '" on ' + conn + '.', 400, 'unknown_database');
    const n = dbs.reduce((a, d) => a + ((targetOf(row.id, d.id).db || {}).tables || []).length, 0);
    mockAudit('Refreshed schema snapshot', conn + (database ? '/' + database : ''), 'scope');
    return { tables: n, databases: dbs.length };
  }, 900),
  // POST /admin/connections/bulk (CODE 2026-09-23 §6b): several connections,
  // enable / disable and/or ONE credential set on all of them. All or nothing —
  // any refusal is a 409 naming every refused connection, and nothing is
  // written. Enabling still needs a real read-only credential, which may arrive
  // in the same call, so it is checked against what the row WOULD hold.
  adminBulkConnections: (b) => mockDelay(() => {
    const names = (b && b.connections) || [];
    if (!names.length) return mockFail('Pick at least one connection.', 400, 'no_connections');
    const creds = (b && b.credentials) || {};
    if (Object.keys(creds).some(t => ['ro', 'rw', 'ddl'].indexOf(t) < 0 || !String((creds[t] || {}).username || '').trim() || !(creds[t] || {}).password)) {
      return mockFail('A credential needs a username and a password.', 400, 'bad_credentials');
    }
    const refused = [], rows = [];
    names.forEach(n => {
      const c = connRegistry().find(x => x.id === n || x.name === n);
      if (!c) { refused.push({ connection: n, status: 404, reason: 'No such connection.' }); return; }
      const ro = creds.ro ? { configured: true, placeholder: false } : ((c.credentials || {}).ro || {});
      // A replica runs on its primary's login: the credential rule is not its.
      if (b.enabled === true && !c.replicaOf && !(ro.configured && !ro.placeholder)) {
        refused.push({ connection: c.name, status: 409, reason: ro.placeholder ? 'its read-only credential is still the import placeholder' : 'it has no read-only credential' });
      } else rows.push(c);
    });
    if (refused.length) return mockFail(refused.length + ' of ' + names.length + ' refused. QueryHub changed nothing.', 409, 'refused', { refused });
    const results = rows.map(c => ({ connection: c.name, enabled: b.enabled != null ? !!b.enabled : c.enabled !== false, credentials: Object.keys(creds) }));
    if (b.dryRun) return { dryRun: true, applied: 0, results };
    rows.forEach(c => {
      if (b.enabled != null) c.enabled = !!b.enabled;
      Object.keys(creds).forEach(t => { c.credentials[t] = { username: String(creds[t].username).trim(), configured: true, placeholder: false }; });
    });
    mockAudit('Changed connections in bulk', rows.map(c => c.name).join(', ') + (b.enabled != null ? ' · ' + (b.enabled ? 'enabled' : 'disabled') : '')
      + (Object.keys(creds).length ? ' · ' + Object.keys(creds).join('/') + ' credential' : ''), 'scope');
    return { applied: rows.length, results };
  }, 420),
  // GET /admin/manual-runs + POST /admin/manual-runs/{id}/close (CODE 2026-09-23
  // §5): what the bot handed to a DBA, oldest first. Marking one failed needs a
  // reason (400), and it is 409 once it is not waiting any more.
  adminManualRuns: () => mockDelay(() => ({ items: ADMIN.manualRuns.slice().sort((a, b) => (a.escalatedAt < b.escalatedAt ? -1 : 1)) }), 180),
  adminCloseManualRun: (id, b) => mockDelay(() => {
    const it = ADMIN.manualRuns.find(x => x.id === id);
    if (!it) return mockFail('This is not waiting for a DBA any more.', 409, 'not_waiting');
    const completed = !!(b && b.completed);
    if (!completed && !String((b && b.reason) || '').trim()) return mockFail('Say why it failed — the requester reads it.', 400, 'reason_required');
    ADMIN.manualRuns = ADMIN.manualRuns.filter(x => x.id !== id);
    ADMIN.manualClosed[id] = { completed, reason: (b && b.reason) || null, by: 'dba.amara' };
    mockAudit(completed ? 'Ran a handed-off query manually' : 'Marked a handed-off query failed', it.connectionId + '/' + it.databaseId + ' · #' + id, completed ? 'scope' : 'reject');
    return { id, status: completed ? 'done' : 'failed' };
  }, 240),

  // ---- admin: endpoint requests, teams & people ----
  // `accessDefaultDays` is `access_grant_default_days`: what the Provision form
  // opens on. The server answers it with the list.
  adminEndpointReqs: () => mockDelay(() => ({ requests: ADMIN.endpointReqs.slice(), accessDefaultDays: MOCK_ACCESS_DEFAULT_DAYS }), 180),
  // `end` is { expiresAt } or { noEnd: true } (approve only). Neither: the grant
  // ends in the default days. Both, or a past end: refused in the server's words.
  adminMatchEndpoint: (id, targetId) => mockDelay(() => {
    const er = ADMIN.endpointReqs.find(x => String(x.id).replace(/^er_/, '') === String(id).replace(/^er_/, ''));
    if (!er) return mockFail('No such request.', 404, 'not_found');
    if (!er.match) return mockFail('This request already names a connection.', 409, 'conflict');
    const m = er.match;
    const pool = [m.exact].concat(m.candidates || []).filter(Boolean);
    const hit = targetId == null ? null : (pool.find(c => String(c.id) === String(targetId))
      || (connRegistry().filter(c => c.name === targetId).map(c => ({ id: c.name, alias: c.name, host: c.host || null, provider: null, enabled: c.enabled !== false }))[0]));
    if (targetId != null && !hit) return mockFail('No such connection.', 404, 'not_found');
    er.match = { ...m, saved: hit ? { id: hit.id, alias: hit.alias, host: hit.host, provider: hit.provider, enabled: hit.enabled } : null };
    er.server = hit ? hit.alias : null;
    return { ...er };
  }, 200),
  adminAskEndpoint: (id, message) => mockDelay(() => {
    const er = ADMIN.endpointReqs.find(x => String(x.id).replace(/^er_/, '') === String(id).replace(/^er_/, ''));
    if (!er) return mockFail('No such request.', 404, 'not_found');
    er.askedAt = isoNow();
    mockAudit('Asked the requester', (er.match && er.match.typed) + (message ? ' · ' + message : ''), 'access');
    return { ...er };
  }, 200),
  adminDecideEndpoint: (id, approve, note, end, targetId) => mockDelay(() => {
    const er = ADMIN.endpointReqs.find(x => String(x.id).replace(/^er_/, '') === String(id).replace(/^er_/, ''));
    if (!er) return mockFail('Unknown request.', 404, 'not_found');
    let ends = null;
    const held = er.match && er.match.saved ? er.match.saved.id : null;
    if (approve && targetId != null && held != null && Number(held) !== Number(targetId)) return mockFail('Another admin changed the connection of this request. Check the new connection, then approve.', 409, 'match_changed');
    if (approve) {
      const e = end || {};
      if (e.noEnd && e.expiresAt) return mockFail('Send an end date or noEnd, not both.', 400, 'bad_request');
      if (e.noEnd) ends = null;
      else if (e.expiresAt) {
        const at = new Date(e.expiresAt).getTime();
        if (isNaN(at)) return mockFail('expiresAt must be an ISO-8601 timestamp.', 400, 'bad_request');
        if (at <= Date.now()) return mockFail('The end date is in the past. Pick a later date.', 400, 'end_in_past');
        ends = new Date(at).toISOString();
      } else ends = new Date(Date.now() + MOCK_ACCESS_DEFAULT_DAYS * 86400000).toISOString();
    }
    er.status = approve ? 'provisioned' : 'rejected';
    if (approve) {
      // Approval auto-creates the grant it asked for (0.1.0 behaviour).
      ADMIN.grants = [{ id: mockId('g'), subjectType: 'user', subject: er.requester, connectionId: er.server,
        databases: [er.database], tier: er.tier, grantedBy: 'dba.amara', grantedAt: isoNow(), expiresAt: ends }, ...ADMIN.grants];
    }
    mockAudit(approve ? 'Provisioned endpoint' : 'Rejected endpoint request', er.server + '/' + er.database + ' · ' + er.tier, approve ? 'grant' : 'reject');
    return approve ? { ok: true, expiresAt: ends } : { ok: true };
  }, 300),
  // GET /admin/people is EVERY principal an admin can name (CODE brief 2026-09-01
  // §4): requesters, admins with no requesters row, and identities that exist only
  // as the subject of a grant or an auto-approve row. Enabled first — the order is
  // the server's, but the marking is read from `enabled`, so the client never has
  // to infer a state from a position. Not paginated: a page boundary in a picker
  // is a person you cannot find.
  adminPeople: () => mockDelay(() => {
    const rows = ADMIN.people.map(p => ({ ...p, enabled: p.enabled !== false, kind: 'requester' }));
    const seen = new Set(rows.map(r => r.handle));
    const extra = (handle, kind) => {
      if (!handle || seen.has(handle)) return;
      seen.add(handle);
      const g = ADMIN.grants.find(x => x.subject === handle && x.subjectName);
      const name = (g && g.subjectName) || handle;
      rows.push({ id: 'p_' + handle.replace(/[^A-Za-z0-9]/g, ''), handle, name, initials: mockInitials(name),
        email: mockEmail(handle), enabled: true, kind });
    };
    ADMIN.scopes.forEach(s => extra(s.admin, 'admin'));
    ADMIN.grants.filter(g => g.subjectType === 'user').forEach(g => extra(g.subject, 'grant_only'));
    ADMIN.auto.forEach(a => extra(String(a.user || '').indexOf(' (team)') >= 0 ? null : a.user, 'grant_only'));
    return { people: rows.sort((a, b) => (a.enabled === b.enabled ? 0 : a.enabled ? -1 : 1)) };
  }, 160),
  // GET /admin/people/duplicate-addresses: addresses that two or more people
  // share. Super-admin only, as on the server. The mock returns one pair from
  // the mock people, so the prototype shows the warning panel.
  adminDuplicateAddresses: () => mockDelay(() => {
    const me = mockUser();
    if (!me || me.role !== 'super') return mockFail('Super-admin only.', 403, 'forbidden');
    const pair = ADMIN.people.slice(0, 2);
    if (pair.length < 2) return { duplicates: [], total: 0 };
    const email = mockEmail(pair[0].handle);
    return { duplicates: [{ email, accounts: [
      { table: 'requesters', principal: pair[0].handle, name: pair[0].name || '', enabled: pair[0].enabled !== false },
      { table: 'admins', principal: pair[1].handle, name: pair[1].name || '', enabled: false },
    ] }], total: 1 };
  }, 160),

  // GET /admin/people/resolve?principal=… (CODE brief 2026-08-22 §3). Three
  // answers, and the combo says a different sentence for each: a person QueryHub
  // already has; `known: false` WITH a name — not here yet, but the directory
  // says who it is; and `known: false` with no name, which is the mistype, caught
  // before the grant exists rather than after someone cannot sign in.
  // GET /admin/people/directory?q=… (2026-11-13): QueryHub people first, then
  // the mock Slack directory. A Slack id or a local id answers like resolve.
  adminPeopleDirectory: (q) => mockDelay(() => {
    const me = mockUser();
    if (!me || me.role === 'developer') return mockFail('Admin only.', 403, 'forbidden');
    const text = String(q || '').trim();
    if (text.length < 2) return mockFail('Type at least two characters.', 400, 'bad_request');
    const fold = (x) => String(x || '').replace(/\u0131/g, 'i').replace(/\u0130/g, 'i').normalize('NFKD').replace(/[̀-ͯ]/g, '').toLowerCase();
    const isEmail = text.indexOf('@') >= 0;
    const hit = (name, email) => isEmail ? fold(email) === fold(text)
      : fold(text).split(/\s+/).filter(Boolean).every(w => (fold(name) + ' ' + fold(email)).indexOf(w) >= 0);
    const out = [];
    let hiddenOutside = 0;
    ADMIN.people.forEach(p => { const em = p.email || mockEmail(p.handle);
      if (hit(p.name, em) || (!isEmail && hit(p.handle, ''))) out.push({ principal: p.handle, known: true, name: p.name, email: em, title: null, outsideDomain: mockOutsideDomain(em), enabled: true, admin: ADMIN.scopes.some(s => s.admin === p.handle) }); });
    Object.keys(MOCK_SLACK_DIR).forEach(id => { const d = MOCK_SLACK_DIR[id];
      if (out.some(x => x.principal === id) || !(hit(d.name, d.email) || id === text)) return;
      const outside = mockOutsideDomain(d.email);
      if (outside && id !== text && fold(d.email) !== fold(text)) { hiddenOutside += 1; return; }
      out.push({ principal: id, known: false, name: d.name, email: d.email || null, title: d.title || null, outsideDomain: outside, enabled: false, admin: false }); });
    return { people: out.slice(0, 20), directory: 'ok', more: out.length > 20, hiddenOutside };
  }, 160),
  // POST /admin/people (2026-11-13). `dryRun: true` answers the preview and
  // writes nothing. A known person answers `known: true` on a dry run and 409 on apply.
  adminAddPerson: (b) => mockDelay(() => {
    const me = mockUser();
    if (!me || me.role === 'developer') return mockFail('Admin only.', 403, 'forbidden');
    const principal = String((b && b.principal) || '').trim();
    if (!/^[UW][A-Za-z0-9]{6,}$/.test(principal) && !/^local:[A-Za-z0-9._-]+$/.test(principal) && !mockDirectory(principal))
      return mockFail('principal must be a Slack user id or local:<username>.', 400, 'bad_request');
    const existing = ADMIN.people.find(x => x.handle === principal);
    const dir = mockDirectory(principal);
    if (!existing && !dir && !/^local:/.test(principal)) return mockFail('Nobody in the Slack directory has this id.', 400, 'bad_request');
    const name = existing ? existing.name : dir ? dir.name : principal.replace(/^local:/, '');
    const email = existing ? (existing.email || mockEmail(principal)) : dir ? (dir.email || null) : null;
    if (b.copyFrom === principal) return mockFail('Pick someone other than the new person.', 400, 'bad_request');
    const conns = (typeof window !== 'undefined' && window.QH_CONNECTIONS) || [];
    const envOf = (id) => ((conns.find(c => c.id === id) || {}).env) || 'production';
    const teamRows = [];
    for (const tid of (b.teamIds || [])) {
      const t = ADMIN.teams.find(x => x.id === tid);
      if (!t) return mockFail('Unknown team: ' + tid + '.', 400, 'bad_request');
      const gs = ADMIN.grants.filter(g => g.subjectType === 'team' && g.subject === t.name);
      teamRows.push({ id: t.id, name: t.name, allTargets: gs.some(g => g.connectionId === '*'),
        targets: gs.filter(g => g.connectionId !== '*').map(g => ({ connectionId: g.connectionId, tier: g.tier, env: envOf(g.connectionId) })) });
    }
    let copy = null;
    if (b.copyFrom) {
      const ref = ADMIN.people.find(x => x.handle === b.copyFrom);
      if (!ref) return mockFail('The reference person is not in QueryHub.', 400, 'bad_request');
      const direct = ADMIN.grants.filter(g => g.subjectType === 'user' && g.subject === ref.handle);
      const refTeams = ADMIN.teams.filter(t => (t.members || []).indexOf(ref.handle) >= 0);
      copy = { from: ref.handle, fromName: ref.name,
        targets: direct.map(g => ({ connectionId: g.connectionId, tier: g.tier, env: envOf(g.connectionId) })),
        teams: refTeams.map(t => t.name),
        autoApprove: ADMIN.auto.filter(a => a.user === ref.handle).length };
    }
    const warnings = [];
    teamRows.forEach(t => t.targets.forEach(x => { if (x.env === 'production' && (x.tier === 'RW' || x.tier === 'DDL')) warnings.push({ connectionId: x.connectionId, tier: x.tier, source: t.name }); }));
    if (copy) copy.targets.forEach(x => { if (x.env === 'production' && (x.tier === 'RW' || x.tier === 'DDL')) warnings.push({ connectionId: x.connectionId, tier: x.tier, source: copy.fromName }); });
    // v2 fields: new teams, direct server grants and one role.
    const newTeams = (b.newTeams || []).map(t => ({ name: String(t.name || '').trim(), lead: !!t.lead }));
    for (const t of newTeams) {
      if (!t.name) return mockFail('Name the new team.', 400, 'bad_request');
      if (ADMIN.teams.some(x => x.name.toLowerCase() === t.name.toLowerCase())) return mockFail('A team named ' + t.name + ' already exists.', 400, 'bad_request');
    }
    const grants = (b.grants || []).map(g => ({ connectionId: g.connectionId, databases: g.databases && g.databases.length ? g.databases : null,
      tier: g.tier, env: envOf(g.connectionId), expiresAt: g.expiresAt || null }));
    const role = b.role ? { role: b.role.role, scopeTeamId: b.role.scopeTeamId == null ? null : b.role.scopeTeamId,
      scopeTargetId: b.role.scopeTargetId == null ? null : b.role.scopeTargetId, maxTier: b.role.maxTier || null } : null;
    if (role && role.role === 'approver' && role.maxTier === 'DDL') return mockFail('An approver can approve RO or RW only.', 400, 'bad_request');
    grants.forEach(g => { if (g.env === 'production' && (g.tier === 'RW' || g.tier === 'DDL')) warnings.push({ connectionId: g.connectionId, tier: g.tier, source: 'this form' }); });
    if (role && role.role === 'admin') warnings.push({ kind: 'role', text: 'Admin can grant access and change settings for everyone.' });
    const outsideDomain = mockOutsideDomain(email);
    if (outsideDomain) warnings.push({ kind: 'outside_domain', email });
    const notify = b.notify !== false;
    if (b.dryRun) return { dryRun: true, principal, name, email, title: (dir && dir.title) || null, outsideDomain, known: !!existing, teams: teamRows, newTeams, grants, role, copy, warnings,
      empty: !teamRows.length && !copy && !newTeams.length && !grants.length && !role, notify };
    if (existing) return mockFail('This person is already in QueryHub.', 409, 'conflict');
    newTeams.forEach(t => ADMIN.teams.push({ id: mockId('t'), name: t.name, desc: '', members: [principal], subteams: [] }));
    grants.forEach(g => ADMIN.grants.push({ id: mockId('g'), subjectType: 'user', subject: principal, subjectName: name, connectionId: g.connectionId,
      databases: g.databases || ['*'], tier: g.tier, expiresAt: g.expiresAt }));
    ADMIN.people = [{ id: mockId('p'), handle: principal, name, initials: mockInitials(name), email: email || mockEmail(principal), enabled: true }, ...ADMIN.people];
    teamRows.forEach(tr => { const t = ADMIN.teams.find(x => x.id === tr.id); if (t) t.members = [...(t.members || []), principal]; });
    mockAudit('Added person', name + ' · ' + principal, 'scope');
    return { principal, name, teamsJoined: teamRows.map(t => t.name),
      copied: copy ? { targets: copy.targets.map(t => t.connectionId), teams: copy.teams, autoApproveCopied: b.includeAutoApprove ? copy.autoApprove : 0 } : null,
      notified: notify };
  }, 300),
  adminResolvePerson: (principal) => mockDelay(() => {
    const me = mockUser();
    if (!me || me.role === 'developer') return mockFail('Admin only.', 403, 'forbidden');
    const raw = String(principal || '').trim();
    if (!raw) return mockFail('No principal given.', 400, 'bad_request');
    const p = ADMIN.people.find(x => x.handle === raw || x.id === raw);
    if (p) return { principal: p.handle, known: true, name: p.name, email: p.email || mockEmail(p.handle),
      enabled: true, admin: ADMIN.scopes.some(s => s.admin === p.handle) };
    // An admin-only principal IS known — it has an admins row — and is exactly
    // the case the people list cannot see.
    const sc = ADMIN.scopes.find(s => s.admin === raw);
    if (sc) {
      const g = ADMIN.grants.find(x => x.subject === raw && x.subjectName);
      return { principal: raw, known: true, name: (g && g.subjectName) || raw, email: mockEmail(raw), enabled: true, admin: true };
    }
    const dir = mockDirectory(raw);
    if (dir) return { principal: raw, known: false, name: dir.name, email: dir.email || null, enabled: true, admin: false };
    return { principal: raw, known: false, name: null, email: null, enabled: false, admin: false };
  }, 240),

  // ---- admin: one person's resolved access (CODE brief 2026-08-20 §6) ----
  // The SAME resolution a submission performs — own grants plus every grant of
  // every team they are in, more permissive winning per connection — so this
  // panel cannot disagree with what happens when they press Run. That is the
  // whole point of it existing rather than the admin reading two tables.
  adminEffectiveAccess: (id) => mockDelay(() => {
    // The roster is wider than the requesters table (§4), so an admin-only or
    // grant-only principal has to resolve too — it is exactly the identity whose
    // reach nobody can otherwise see.
    // A DBA opens a person by the Slack id of a queue card (2026-10-23), so the
    // id of a submitter resolves to the person of the same name.
    const sub = ADMIN.queue.map(q => q.submitter).find(x => x && x.slackId === id);
    const p = ADMIN.people.find(x => x.id === id || x.handle === id || x.slackId === id || (sub && x.name === sub.name))
      || (ADMIN.scopes.some(s => s.admin === id) || ADMIN.grants.some(g => g.subject === id)
        ? { id, handle: id, name: (ADMIN.grants.find(g => g.subject === id && g.subjectName) || {}).subjectName || id }
        : null);
    if (!p) return mockFail('Unknown person.', 404, 'not_found');
    return effectiveFor(p);
  }, 260),
  // GET /admin/teams/{id}/effective-access (design 2026-09-22 §1, NEW — the
  // brief says it will be added to match the person endpoint). A team resolves
  // to its OWN live grants; what it cannot say alone is where a member's
  // personal grant takes precedence, so each row carries `overriddenFor` — the
  // members for whom this row is NOT the answer. Plus the people who approve
  // the team's requests, because approval scope is team × connection × tier.
  adminTeamEffectiveAccess: (id) => mockDelay(() => {
    const t = ADMIN.teams.find(x => x.id === id || x.name === id);
    if (!t) return mockFail('Unknown team.', 404, 'not_found');
    const person = (h) => ADMIN.people.find(p => p.handle === h) || { handle: h, name: h, enabled: true };
    const mine = ADMIN.grants.filter(g => g.subjectType === 'team' && g.subject === t.name && effLive(g));
    // One row per CONNECTION with `perDatabase` under it (CODE 2026-09-23 §4):
    // `tier` is the highest, so where `mixedTiers` is true a single tier would
    // overstate the rest. `enabled` is the connection's own switch.
    const access = [...new Set(mine.map(g => g.connectionId))].map(cid => {
      const gs = mine.filter(g => g.connectionId === cid);
      const per = {};
      gs.forEach(g => effDbs(g).forEach(db => { const cur = per[db];
        if (!cur || EFF_RANK[g.tier] > EFF_RANK[cur.tier]) per[db] = { database: db === '*' ? null : db, tier: g.tier, expiresAt: g.expiresAt || null }; }));
      const perDatabase = Object.keys(per).map(k => per[k]);
      const tiers = [...new Set(perDatabase.map(x => x.tier))].sort((a, b) => EFF_RANK[b] - EFF_RANK[a]);
      const all = !!per['*'];
      const ends = perDatabase.map(x => x.expiresAt).filter(Boolean).sort();
      // `overriddenFor` is decided PER SERVER (rule 4, CODE 2026-09-24 (b)): a
      // member with their own (non-merging) grant anywhere on this connection
      // is listed, even when it names another database. Each entry says what
      // they get instead — THEIR databases, grouped by tier and end. An ended
      // entry appears only when nothing of theirs is live here.
      const over = {};
      (t.members || []).forEach(h => {
        const own = ADMIN.grants.filter(x => x.subjectType === 'user' && x.subject === h && x.connectionId === cid);
        if (!own.some(x => !x.mergeWithTeam)) return;
        const dec = effDecide(own, gs);
        const ended = own.filter(x => !effLive(x) && !x.mergeWithTeam).sort((a, b) => (a.expiresAt < b.expiresAt ? 1 : -1))[0];
        if (Object.keys(dec).some(db => dec[db].blocked)) {
          over[h + ':ended'] = { handle: h, name: person(h).name, tier: ended.tier, databases: effDbs(ended), expired: true, expiresAt: ended.expiresAt };
          return;
        }
        Object.keys(dec).forEach(db => {
          const d = dec[db];
          if (d.source !== 'user') return;
          const k = h + ':' + d.tier + ':' + (d.expiresAt || '');
          (over[k] = over[k] || { handle: h, name: person(h).name, tier: d.tier, databases: [], expired: false, expiresAt: d.expiresAt || null }).databases.push(db);
        });
      });
      Object.keys(over).forEach(k => { const d = over[k].databases; if (d.indexOf('*') >= 0) over[k].databases = ['*']; });
      return { connectionId: cid, tier: tiers[0], databases: all ? null : Object.keys(per), allDatabases: all,
        perDatabase, mixedTiers: tiers.length > 1, enabled: (connRegistry().find(c => c.id === cid) || {}).enabled !== false,
        source: 'team', sourceTeam: t.name, expiresAt: ends[0] || null, overriddenFor: Object.keys(over).map(k => over[k]) };
    });
    const approvers = ADMIN.scopes.filter(s => s.role !== 'super' && (s.teams || []).indexOf(t.name) >= 0).map(s => ({
      handle: s.admin, name: mockRoleName(s.admin),
      maxTier: (s.canApprove || []).slice().sort((a, b) => EFF_RANK[b] - EFF_RANK[a])[0] || null,
      scopeTargetsAll: (s.connections || []).indexOf('*') >= 0, scopeTargets: (s.connections || []).filter(c => c !== '*') }))
      .concat(ADMIN.roles.filter(r => r.role === 'approver' && r.scopeTeamId === t.id && !ADMIN.scopes.some(s => s.admin === r.subject)).map(r => ({
        handle: r.subject, name: r.name, maxTier: r.maxTier, scopeTargetsAll: !r.scopeTargetId, scopeTargets: r.scopeTargetId ? [r.scopeTargetId] : [], via: 'role' })));
    return {
      kind: 'team', team: { id: t.id, name: t.name, desc: t.desc || '', syncedFrom: t.syncedFrom || null },
      members: (t.members || []).map(h => { const p = person(h); return { handle: h, name: p.name, enabled: p.enabled !== false, slackId: p.slackId || null }; }),
      access,
      autoApprove: ADMIN.auto.filter(a => a.user === t.name + ' (team)').map(a => ({ connectionId: a.connectionId || null, databaseId: a.databaseId || null,
        allTargets: !a.connectionId, tier: a.tier, expiresAt: a.expiresAt || null, via: null })),
      approvers,
      // Fleet-wide approvers are counted, not listed: every team has them, and
      // a list of the same names under every team says nothing about THIS one.
      superApprovers: ADMIN.scopes.filter(s => s.role === 'super').length,
    };
  }, 260),

  // POST /admin/people/{id}/copy-access — { source, includeTeams, includeAutoApprove,
  // tier, mode, dryRun } (CODE brief 2026-09-01 §2).
  // includeTeams FALSE (the UI default) flattens: the whole union written as
  // explicit per-user grants — what hand-copying loses, and what survives teams
  // becoming pods. TRUE joins the same teams and copies only the source's OWN
  // grants; the team access then arrives through membership, and so does whatever
  // those teams are granted later.
  // `mode: 'replace'` also REVOKES what the source does not have, so the person
  // ends up matching the source exactly; `dryRun` resolves the whole thing and
  // writes nothing, which is what the confirm step is drawn from.
  // PUT / DELETE /admin/people/{id}/row-limit (2026-12-07). The same refusals
  // as the server: above the default, at most the ceiling, an end ahead.
  adminSetRowLimit: (id, b) => mockDelay(() => {
    const p = ADMIN.people.find(x => x.id === id || x.handle === id);
    if (!p) return mockFail('QueryHub does not know this person. Add the person first.', 404, 'not_found');
    const n = Number(b && b.maxRows);
    if (!Number.isInteger(n) || n < 1) return mockFail('maxRows must be a whole number above 0.');
    if (n > MOCK_ROW_MAX) return mockFail('maxRows can be at most ' + MOCK_ROW_MAX.toLocaleString('en-US') + '.');
    if (n <= MOCK_ROW_DEFAULT) return mockFail('maxRows must be more than the default row limit (' + MOCK_ROW_DEFAULT.toLocaleString('en-US') + '). A lower value changes nothing.');
    if (b.expiresAt && new Date(b.expiresAt).getTime() <= Date.now()) return mockFail('expiresAt is in the past. Send a later time, or null for no end.');
    MOCK_ROW_LIMITS[p.handle] = { maxRows: n, expiresAt: b.expiresAt || null, reason: (b.reason || '').trim() || null };
    return mockRowLimitOut(p.handle);
  }, 220),
  adminClearRowLimit: (id) => mockDelay(() => {
    const p = ADMIN.people.find(x => x.id === id || x.handle === id);
    if (!p || !MOCK_ROW_LIMITS[p.handle]) return mockFail('This person has no row limit of their own.', 404, 'not_found');
    delete MOCK_ROW_LIMITS[p.handle];
    return mockRowLimitOut(p.handle);
  }, 220),
  adminCopyAccess: (id, b) => mockDelay(() => {
    const p = ADMIN.people.find(x => x.id === id || x.handle === id);
    const src = ADMIN.people.find(x => x.id === (b || {}).source || x.handle === (b || {}).source);
    if (!p || !src) return mockFail('Unknown person.', 404, 'not_found');
    if (p.handle === src.handle) return mockFail('That is the same person.', 400, 'bad_request');
    const mode = (b && b.mode) === 'replace' ? 'replace' : 'merge';
    const dry = !!(b && b.dryRun);
    const eff = effectiveFor(src);
    const rows = (b && b.includeTeams)
      ? eff.access.filter(t => t.source === 'user')
      : eff.access.filter(t => t.source !== 'admin_or_bypass');
    const keep = new Set(rows.map(t => t.connectionId));
    // Replace only ever touches rows written against THIS person. What a team
    // gives them is changed on the team, and the control plane is in neither half.
    const doomed = mode === 'replace'
      ? ADMIN.grants.filter(g => g.subjectType === 'user' && g.subject === p.handle && !keep.has(g.connectionId))
      : [];
    // A DDL rule is not copied, and the answer counts it. The rest keep their end,
    // never later than the limit; a rule with no end gets the limit.
    const srcAuto = (b && b.includeAutoApprove) ? ADMIN.auto.filter(a => a.user === src.handle) : [];
    const autoRows = srcAuto.filter(a => String(a.tier).toUpperCase() !== 'DDL');
    const skippedDdl = srcAuto.length - autoRows.length;
    const teamNames = (b && b.includeTeams)
      ? eff.teams.map(t => t.name).filter(name => {
        const t = ADMIN.teams.find(x => x.name === name);
        return t && (t.members || []).indexOf(p.handle) < 0;
      }) : [];
    if (dry) {
      // By server ALIAS, not by id: the sentence an admin confirms has to name
      // the things they recognise.
      return { dryRun: true, mode, wouldWrite: [...new Set(rows.map(t => t.connectionId))],
        wouldRevoke: doomed.map(g => ({ targetId: g.id, connectionId: g.connectionId, tier: g.tier })),
        wouldCopyAutoApprove: autoRows.length, wouldSkipAutoApprove: skippedDdl, wouldJoinTeams: teamNames };
    }
    let written = 0;
    rows.forEach(t => {
      const dbs = t.allDatabases ? ['*'] : (t.databases || ['*']);
      const tier = (b && b.tier) || t.tier;
      const ex = ADMIN.grants.find(g => g.subjectType === 'user' && g.subject === p.handle && g.connectionId === t.connectionId && g.tier === tier);
      if (ex) { ex.databases = dbs; ex.tier = tier; }
      else ADMIN.grants = [{ id: mockId('g'), subjectType: 'user', subject: p.handle, subjectName: p.name,
        connectionId: t.connectionId, databases: dbs, tier, expiresAt: null,
        grantedBy: 'dba.amara', grantedByName: 'Amara Osei', grantedAt: isoNow() }, ...ADMIN.grants];
      written++;
    });
    const revoked = doomed.map(g => ({ targetId: g.id, connectionId: g.connectionId, tier: g.tier }));
    if (revoked.length) ADMIN.grants = ADMIN.grants.filter(g => !doomed.some(d => d.id === g.id));
    let autoApproveCopied = 0;
    autoRows.forEach(a => {
      const ex = ADMIN.auto.find(x => x.user === p.handle && x.connectionId === a.connectionId && x.databaseId === a.databaseId);
      if (ex) { ex.tier = a.tier; ex.expiresAt = mockCopiedEnd(a.expiresAt); }
      else ADMIN.auto = [{ ...a, expiresAt: mockCopiedEnd(a.expiresAt), id: mockId('a'), user: p.handle, userName: p.name, createdByName: 'Amara Osei' }, ...ADMIN.auto];
      autoApproveCopied++;
    });
    const teams = teamNames.filter(name => {
      const t = ADMIN.teams.find(x => x.name === name);
      if (!t) return false;
      t.members = (t.members || []).concat([p.handle]);
      return true;
    });
    mockAudit('Copied access from ' + src.handle + (mode === 'replace' ? ' (replace)' : ''),
      p.handle + ' · ' + written + ' connection' + (written === 1 ? '' : 's')
      + (revoked.length ? ' · revoked ' + revoked.length : '')
      + (autoApproveCopied ? ' · ' + autoApproveCopied + ' auto-approve' : '')
      + (teams.length ? ' · joined ' + teams.join(', ') : ''), 'grant');
    // `written` is a COUNT and always was; `writtenTargets` is the names, which is
    // what a sentence needs (CODE brief 2026-09-01 §2).
    return { written, writtenTargets: rows.map(t => t.connectionId), revoked, autoApproveCopied, autoApproveSkippedDdl: skippedDdl, teams, mode };
  }, 340),
  adminTeams: () => mockDelay(() => ({ teams: ADMIN.teams.map(t => {
    // The first member of a team is its mock lead (add person v2: "Team (Lead)").
    const lead = t.members && t.members[0] && ADMIN.people.find(p => p.handle === t.members[0]);
    return { ...t, subteams: [], leads: lead ? [{ id: lead.handle, name: lead.name }] : [] };
  }) }), 160),
  adminSaveTeam: (t) => mockDelay(() => {
    if (t.id) {
      const ex = ADMIN.teams.find(x => x.id === t.id);
      if (ex) Object.assign(ex, { name: t.name, desc: t.desc, members: t.members || [] });
      mockAudit('Updated team', t.name + ' · ' + (t.members || []).length + ' members', 'scope');
      return ex;
    }
    const row = { id: mockId('t'), name: t.name, desc: t.desc || '', members: t.members || [] };
    ADMIN.teams = [row, ...ADMIN.teams];
    mockAudit('Created team', row.name, 'scope');
    return row;
  }, 260),
  adminDelTeam: (id) => mockDelay(() => {
    const t = ADMIN.teams.find(x => x.id === id);
    ADMIN.teams = ADMIN.teams.filter(x => x.id !== id);
    if (t) { ADMIN.grants = ADMIN.grants.filter(g => !(g.subjectType === 'team' && g.subject === t.name)); mockAudit('Deleted team', t.name, 'reject'); }
    return null;
  }, 240),
  // Company-SSO groups per team, in memory. The sync is off in the mock, as it
  // is by default on the server.
  adminTeamIdpGroups: (teamId) => mockDelay(() => ({ enabled: false, groups: (MOCK_TEAM_IDP_GROUPS[teamId] || []).slice() }), 160),
  adminSetTeamIdpGroups: (teamId, groups) => mockDelay(() => {
    const out = [];
    for (const g of groups || []) {
      const provider = String((g && g.provider) || '').trim(), group = String((g && g.group) || '');
      if (!/^[a-z0-9_]+$/.test(provider) || provider === 'slack' || provider === 'local') return mockFail("'" + provider + "' is not a configured SSO provider.", 400, 'bad_request');
      if (!group.trim() || group.length > 200) return mockFail('Enter a group name of 1 to 200 characters.', 400, 'bad_request');
      if (!out.some(x => x.provider === provider && x.group === group)) out.push({ provider, group, createdAt: new Date().toISOString(), createdBy: (mockUser() || {}).handle || null });
    }
    if (out.length > 50) return mockFail('A team can have at most 50 SSO groups.', 400, 'bad_request');
    MOCK_TEAM_IDP_GROUPS[teamId] = out;
    mockAudit('Updated team SSO groups', String(teamId) + ' · ' + out.length + ' groups', 'scope');
    return { enabled: false, groups: out.slice() };
  }, 240),
  adminSetPersonTeams: (handle, teamIds) => mockDelay(() => {
    ADMIN.teams = ADMIN.teams.map(t => {
      const has = t.members.includes(handle), should = (teamIds || []).includes(t.id);
      if (has === should) return t;
      return { ...t, members: should ? [...t.members, handle] : t.members.filter(m => m !== handle) };
    });
    mockAudit('Updated team membership', handle + ' · ' + (teamIds || []).length + ' teams', 'scope');
    return { ok: true };
  }, 240),

  // ---- admin: masking exemptions ----
  // Super-admin only — this is the one screen whose whole purpose is to reduce
  // protection, so the 403 is enforced at the endpoint and not only in the nav.
  adminMaskExemptions: () => mockDelay(() => {
    if (!mockUser() || mockUser().role !== 'super') return mockFail('Super-admin only.', 403, 'forbidden');
    return { exemptions: maskRegistry(), maskingEnabled: maskingOn(),
      nameRules: Object.keys(window.QH_PII_CATALOG || {}).length, valueDetectors: MASK_DETECTORS };
  }, 220),
  adminMaskCatalog: (connectionId, databaseId) => mockDelay(() => {
    const cat = maskCatalogFor(connectionId, databaseId);
    if (!cat) return mockFail('No catalog snapshot for that database.', 404, 'no_snapshot');
    return cat;
  }, 240),
  adminMaskPreview: (b) => mockDelay(() => {
    if (b.scope !== 'column') {
      // A schema/database/server exemption has no single table to sample, so
      // the preview says what it covers instead of inventing a row. Better an
      // honest count than a sample that implies the change is one column wide.
      const cat = maskCatalogFor(b.connectionId, b.databaseId);
      const tables = cat ? cat.schemas.reduce((n, s) => n + (b.scope === 'schema' && s.name !== b.schema ? 0 : s.tables.length), 0) : 0;
      const cols = cat ? cat.schemas.reduce((n, s) => n + (b.scope === 'schema' && s.name !== b.schema ? 0 : s.tables.reduce((m, t) => m + t.columns.filter(c => c.rule).length, 0)), 0) : 0;
      return { seen: false, wide: true, tables, maskedColumns: cols };
    }
    const h = maskHash(b.connectionId + b.table + b.column);
    // ~1 in 6 tables has not been queried in the window. That state is on the
    // screen because it is the one where the operator has no evidence and has
    // to decide anyway.
    if (h % 6 === 0) return { seen: false, wide: false, days: 30 };
    const others = (window.qhColumnsFor ? window.qhColumnsFor(b.table) : []).map(c => c.name)
      .filter(n => n !== b.column).slice(0, 3);
    const cols = ['id'].concat(others.filter(n => n !== 'id')).concat([b.column]);
    const row = {};
    cols.forEach((c, i) => { row[c] = c === 'id' ? String(100340 + (h % 900)) : maskSample(c, h + i); });
    const before = {}, after = {};
    cols.forEach(c => { before[c] = maskMaskedForm(c, row[c]); after[c] = c === b.column ? row[c] : maskMaskedForm(c, row[c]); });
    const total = 6 + (h % 40);
    return { seen: true, wide: false, days: 30,
      sql: 'SELECT ' + cols.join(', ') + '\nFROM ' + b.schema + '.' + b.table + '\nWHERE created_at > now() - interval \'7 days\'\nLIMIT 50;',
      by: h % 2 ? 'ben.donnelly' : 'sam.archer', at: new Date(Date.now() - (1 + h % 9) * 86400000).toISOString(),
      columns: cols, before, after,
      // The evidence the join decision needs. The screen cannot count this for
      // the person; the server can.
      joinStats: { total, joined: Math.round(total * ((h % 5) / 5)) } };
  }, 320),
  adminAddMaskExemption: (b) => mockDelay(() => {
    if (!mockUser() || mockUser().role !== 'super') return mockFail('Super-admin only.', 403, 'forbidden');
    if (!ADMIN.mask) ADMIN.mask = maskSeed();
    if (['column', 'table', 'schema', 'database', 'server', 'fleet'].indexOf(b.scope) < 0) return mockFail('Unknown scope.', 400, 'bad_scope');
    // The reason is not a note field — it is what an auditor reads when asking
    // why a column stopped being protected, so the server requires it too.
    if (!b.reason || !String(b.reason).trim()) return mockFail('Write a reason. It is the only record of why QueryHub stopped masking this data.', 400, 'reason_required');
    const reg = connRegistry();
    // Fleet-wide carries no connection — that IS its reach. Checked against the
    // SCOPE so a missing connectionId on any other rung is still a 404 rather
    // than silently becoming the widest row in the model.
    const c = b.scope === 'fleet' ? null : reg.find(x => x.id === b.connectionId);
    if (b.scope !== 'fleet' && !c) return mockFail('No such connection.', 404, 'unknown_target');
    if (b.scope !== 'server' && b.scope !== 'fleet') {
      const db = (c.databases || []).find(d => d.id === b.databaseId);
      if (!db) return mockFail('No such database on ' + c.name + '.', 404, 'unknown_target');
    }
    const same = (x) => x.connectionId === b.connectionId && (x.databaseId || null) === (b.databaseId || null)
      && (x.schema || null) === (b.schema || null) && (x.table || null) === (b.table || null) && (x.column || null) === (b.column || null);
    const dupe = ADMIN.mask.find(same);
    if (dupe) return mockFail('Exemption ' + dupe.id + ' already covers exactly this' + (dupe.enabled ? '' : ' (disabled)') + '. To change its settings, open ' + dupe.id + ' and select Edit. A new exemption is only for a different reach.', 409, 'duplicate', { exemptionId: dupe.id });
    const row = { id: mockId('mx'), connectionId: b.scope === 'fleet' ? null : b.connectionId, databaseId: b.databaseId || null,
      schema: b.schema || null, table: b.table || null, column: b.column || null,
      scope: b.scope, strength: b.strength === 'full' ? 'full' : 'soft', survivesJoin: !!b.survivesJoin,
      audience: b.audience === 'super' ? 'super' : 'everyone', reason: String(b.reason).trim(),
      enabled: true, createdBy: (mockUser() && mockUser().handle) || 'admin', createdAt: isoNow() };
    ADMIN.mask = [row, ...ADMIN.mask];
    mockAudit('Added masking exemption', maskAuditTarget(row), 'scope');
    return row;
  }, 300),
  adminSetMaskExemption: (id, enabled) => mockDelay(() => {
    if (!ADMIN.mask) ADMIN.mask = maskSeed();
    const r = ADMIN.mask.find(x => x.id === id);
    if (!r) return mockFail('No such exemption.', 404, 'not_found');
    r.enabled = !!enabled;
    mockAudit(enabled ? 'Enabled masking exemption' : 'Disabled masking exemption', maskAuditTarget(r), enabled ? 'scope' : 'reject');
    return r;
  }, 200),
  // PATCH /admin/mask-exemptions/{id} — the CONSEQUENCES and the reason, never
  // the reach. Soft-vs-full, the join answer, the audience and the reason are
  // all corrections to a decision about a target that has not changed, and
  // making them re-typeable is what turned this screen from a wizard into a
  // settings screen. Where it reaches stays immutable: an exemption whose
  // reason still describes the old scope is worse than two rows, so narrowing
  // is still turn-off-and-create.
  //
  // Built to CODE's shipped contract (2026-09-15 (b)): any subset of the four
  // consequence fields plus `enabled`; a reach field is REFUSED and the message
  // NAMES it; an unknown field is refused too (`extra: forbid`, so a field
  // neither side has thought of errors instead of being silently dropped); an
  // edit that changes nothing writes nothing and says `changed: false` —
  // otherwise every visit to the form would stamp an edit nobody made. The
  // reply is the STORED row, from the same builder the list reads, so a screen
  // rendering the response cannot show an edit the database refused.
  adminUpdateMaskExemption: (id, patch) => mockDelay(() => {
    if (!mockUser() || mockUser().role !== 'super') return mockFail('Super-admin only.', 403, 'forbidden');
    if (!ADMIN.mask) ADMIN.mask = maskSeed();
    const r = ADMIN.mask.find(x => x.id === id);
    if (!r) return mockFail('No such exemption.', 404, 'not_found');
    const p = patch || {};
    const reach = ['scope', 'connectionId', 'databaseId', 'schema', 'table', 'column'].filter(k => p[k] !== undefined);
    if (reach.length)
      return mockFail('You cannot edit where an exemption reaches. Use Replace: it writes a new exemption and disables this one. Sent: ' + reach.join(', ') + '.', 400, 'reach_immutable');
    const allowed = ['strength', 'survivesJoin', 'audience', 'reason', 'enabled'];
    const extra = Object.keys(p).filter(k => allowed.indexOf(k) < 0);
    if (extra.length) return mockFail('Unknown field' + (extra.length > 1 ? 's' : '') + ': ' + extra.join(', ') + '.', 400, 'forbid');
    if (p.reason !== undefined && !String(p.reason).trim())
      return mockFail('Write a reason. It is the only record of why QueryHub stopped masking this data.', 400, 'reason_required');
    const next = {
      strength: p.strength !== undefined ? (p.strength === 'full' ? 'full' : 'soft') : r.strength,
      survivesJoin: p.survivesJoin !== undefined ? !!p.survivesJoin : r.survivesJoin,
      audience: p.audience !== undefined ? (p.audience === 'super' ? 'super' : 'everyone') : r.audience,
      reason: p.reason !== undefined ? String(p.reason).trim() : r.reason,
      enabled: p.enabled !== undefined ? !!p.enabled : r.enabled,
    };
    if (allowed.every(k => next[k] === r[k])) return { ...r, changed: false };
    Object.assign(r, next);
    r.updatedBy = (mockUser() || {}).handle || 'you';
    r.updatedAt = isoNow();
    mockAudit('Changed masking exemption', maskAuditTarget(r), 'scope');
    return r;
  }, 260),
  adminDelMaskExemption: (id) => mockDelay(() => {
    if (!ADMIN.mask) ADMIN.mask = maskSeed();
    const r = ADMIN.mask.find(x => x.id === id);
    if (!r) return mockFail('No such exemption.', 404, 'not_found');
    ADMIN.mask = ADMIN.mask.filter(x => x.id !== id);
    mockAudit('Removed masking exemption', maskAuditTarget(r), 'reject');
    return null;
  }, 200),

  // ---- admin: insights & config ----
  // ---- admin: audit ----
  // `adminAudit()` (no args) stays the recent-window read the rest of the panel
  // refreshes after a write. The audit SCREEN uses adminAuditSearch, which is
  // paged, faceted and searches the whole table server-side.
  adminAuditSearch: (params) => mockDelay(() => audSearch(params), 280),
  adminAudit: () => mockDelay(() => ({ audit: ADMIN.audit.slice() }), 220),
  // The audit insight. Set `window.QH_MOCK_INSIGHT_EMPTY = true` for the branch
  // with nothing to say. A test flips the flag, nothing in the UI reads it.
  adminAuditInsight: () => mockDelay(() => (window.QH_MOCK_INSIGHT_EMPTY
    ? { windowDays: 30, insights: [] }
    : { windowDays: 30, insights: [{ tier: 'RO', total: 500, ruleId: 'ag:101', ruleLabel: 'Jordan Ray on prod-main (RO)', count: 310, percent: 62 }] }), 180),
  // `window` '7d' | '30d' adds the window label and the decision time. The
  // seven-day answer is the smaller one. No window keeps the old shape.
  adminMetrics: (window) => mockDelay(() => {
    if (!window) return MOCK_METRICS;
    const w7 = window === '7d';
    const days = w7 ? 7 : 30;
    const chanDays = w7 ? { ...MOCK_METRICS.channelMix, totalRequests: 760, totalUsers: 44,
      channels: [{ key: 'slack', label: 'Slack', requests: 240, requestShare: 31.6, users: 30, userShare: 68.2 },
                 { key: 'web', label: 'Web', requests: 500, requestShare: 65.8, users: 28, userShare: 63.6 },
                 { key: 'idp', label: 'IdP', requests: 20, requestShare: 2.6, users: 8, userShare: 18.2 }],
      segments: [{ label: 'Slack + Web', users: 20 }, { label: 'Slack', users: 12 }, { label: 'Web', users: 4 },
                 { label: 'Slack + Web + IdP', users: 8 }] } : MOCK_METRICS.channelMix;
    return { ...MOCK_METRICS, window, channelMix: chanDays, channelWeekly: w7 ? MOCK_METRICS.channelWeekly.slice(-2) : MOCK_METRICS.channelWeekly,
      windowStart: new Date(Date.now() - days * 86400000).toISOString(),
      decisionTime: {
        requests: w7 ? 212 : 884, p50Sec: w7 ? 41.0 : 55.5, p90Sec: w7 ? 420.0 : 780.0,
        bands: [{ fromSec: 0, toSec: 300, count: w7 ? 160 : 640 }, { fromSec: 300, toSec: 900, count: w7 ? 36 : 170 },
                { fromSec: 900, toSec: 3600, count: w7 ? 12 : 58 }, { fromSec: 3600, toSec: null, count: w7 ? 4 : 16 }],
        byServer: [{ name: 'prod-main', requests: w7 ? 120 : 480, p50Sec: 38.0, p90Sec: 300.0 },
                   { name: 'prod-replica', requests: w7 ? 60 : 250, p50Sec: 45.0, p90Sec: 500.0 },
                   { name: 'billing-db', requests: 20, p50Sec: 90.0, p90Sec: 1800.0 }],
        byTeam: [{ name: 'backend', requests: w7 ? 100 : 400, p50Sec: 40.0, p90Sec: 380.0 },
                 { name: 'data', requests: w7 ? 50 : 210, p50Sec: 70.0, p90Sec: 900.0 }],
      } };
  }, 380),
  // Sessions and locks (2026-11-20). Four sessions: 4211 waits on 4187, and the
  // query of 4350 is hidden from the monitoring role. PostgreSQL adds a fifth,
  // another session view (4399). Three locks, one not granted.
  // An engine other than Postgres or SQL Server gets the server's 400.
  adminSessions: (conn, db) => {
    const c = connRegistry().find(x => x.id === conn);
    if (!c) return mockFail('Unknown connection.', 404, 'not_found');
    if (c.engineId !== 'postgres' && c.engineId !== 'mssql') return mockFail('This engine has no session view.', 400, 'bad_request');
    const pg = c.engineId === 'postgres';
    const d = db || c.defaultDatabase;
    return mockDelay(() => ({
      engine: c.engineId, database: d, fetchedAt: isoNow(),
      sessions: [
        { id: pg ? 4211 : 61, user: 'app_rw', app: 'orders-api', client: '192.0.2.21', state: 'active',
          wait: pg ? 'Lock: transactionid' : 'LCK_M_U', started: isoAgo(3600000), queryStarted: isoAgo(125000),
          blockedBy: [pg ? 4187 : 58], blocking: [], database: d, query: "UPDATE orders SET status = 'paid' WHERE id = 81723;", queryHidden: false },
        { id: pg ? 4187 : 58, user: 'etl', app: 'nightly-load', client: '192.0.2.3', state: pg ? 'idle in transaction' : 'sleeping',
          wait: null, started: isoAgo(7200000), queryStarted: isoAgo(640000),
          blockedBy: [], blocking: [pg ? 4211 : 61], database: d, query: "UPDATE orders SET region = 'eu' WHERE created_at < now() - interval '1 day';", queryHidden: false },
        { id: pg ? 4302 : 72, user: 'reporting', app: 'metabase', client: '192.0.2.14', state: 'active',
          wait: pg ? 'IO: DataFileRead' : 'PAGEIOLATCH_SH', started: isoAgo(900000), queryStarted: isoAgo(8000),
          blockedBy: [], blocking: [], database: d, query: 'SELECT region, count(*) FROM orders GROUP BY region;', queryHidden: false },
        { id: pg ? 4350 : 80, user: 'rds_monitor', app: '', client: null, state: 'idle',
          wait: null, started: isoAgo(86400000), queryStarted: null,
          blockedBy: [], blocking: [], database: d, query: null, queryHidden: true },
        // A second open session view (2026-12-10). It gets no Cancel or End action.
        ...(pg ? [{ id: 4399, user: 'queryhub_ro', app: 'queryhub-session-viewer', client: '192.0.2.5', state: 'idle',
          wait: null, started: isoAgo(4000), queryStarted: isoAgo(4000), blockedBy: [], blocking: [], database: d,
          query: 'SELECT pid, usename, application_name FROM pg_stat_activity', queryHidden: false }] : []),
      ],
      locks: [
        { id: pg ? 4187 : 58, type: 'relation', mode: pg ? 'RowExclusiveLock' : 'IX', granted: true, relation: 'public.orders' },
        { id: pg ? 4211 : 61, type: pg ? 'transactionid' : 'KEY', mode: pg ? 'ShareLock' : 'U', granted: false, relation: pg ? null : 'dbo.orders' },
        { id: pg ? 4187 : 58, type: pg ? 'transactionid' : 'KEY', mode: pg ? 'ExclusiveLock' : 'X', granted: true, relation: pg ? null : 'dbo.orders' },
      ],
      notes: ['The query text of another role is hidden. The monitoring role cannot read it.'],
    }), 260);
  },
  // Top queries (2026-12-10). PostgreSQL only: another engine gets the
  // server's 501. Set `window.QH_MOCK_TOPQ_MISSING = true` for a database
  // without pg_stat_statements. Mock statements only, no real names.
  adminTopQueries: (conn, db, order, limit) => {
    const c = connRegistry().find(x => x.id === conn);
    if (!c) return mockFail('Unknown connection.', 404, 'not_found');
    if (c.engineId !== 'postgres') return mockFail('Top queries work on PostgreSQL only. SQL Server is not supported yet.', 501, 'not_supported');
    const d = db || c.defaultDatabase;
    const o = order || 'total', n = Math.max(1, Math.min(200, Number(limit) || 50));
    const base = { engine: 'postgres', database: d, fetchedAt: isoNow(), orderBy: o, limit: n,
      serverVersionNum: 160004, extensionVersion: '1.10' };
    if (window.QH_MOCK_TOPQ_MISSING) {
      return mockDelay(() => ({ ...base, extensionVersion: null, installed: false, statsReset: null, rows: [],
        notes: ['pg_stat_statements is not installed in ' + d + '.'] }), 220);
    }
    const st = (queryid, calls, totalMs, maxMs, rows, hit, read, temp, query) => ({
      queryid, calls, totalMs, meanMs: Math.round((totalMs / calls) * 1000) / 1000, maxMs, rows,
      sharedBlksHit: hit, sharedBlksRead: read, tempBlksWritten: temp,
      hitPct: hit + read ? Math.round((1000 * hit) / (hit + read)) / 10 : null,
      query, queryHidden: false, queryTruncated: false });
    const all = [
      st('-6158342275816190721', 182400, 912345.6, 2210.4, 182400, 9120000, 48000, 0,
        'SELECT o.id, o.status, o.total FROM orders o WHERE o.customer_id = $1 ORDER BY o.created_at DESC LIMIT $2'),
      st('4404529081129003212', 96, 403120.8, 18840.2, 1440000, 210000, 3900000, 81200,
        'SELECT region, date_trunc($1, created_at) AS day, sum(total) FROM orders GROUP BY region, day ORDER BY day'),
      st('8812001922410457733', 4120, 88410.2, 950.1, 4120, 820000, 1200, 0,
        "UPDATE orders SET status = $1, updated_at = now() WHERE id = $2"),
      st('1250048816102939977', 2, 61200.0, 31800.5, 2400000, 40000, 2600000, 240000,
        'CREATE INDEX CONCURRENTLY orders_created_at_idx ON orders (created_at)'),
      st('-912004781230456789', 1480000, 22100.3, 41.2, 1480000, 4440000, 0, 0,
        'SELECT 1'),
      st('7300112908812345001', 3600, 15020.9, 220.7, 3600, 120000, 9000, 0,
        "INSERT INTO audit_events (kind, payload, created_at) VALUES ($1, $2, now())"),
    ];
    const key = { total: 'totalMs', mean: 'meanMs', calls: 'calls', rows: 'rows', read: 'sharedBlksRead' }[o] || 'totalMs';
    const rows = all.sort((a, b) => b[key] - a[key]).slice(0, n);
    return mockDelay(() => ({ ...base, installed: true, statsReset: isoAgo(14 * 86400000), rows, notes: [] }), 300);
  },
  adminPeopleSync: () => mockDelay(() => JSON.parse(JSON.stringify(MOCK_PSYNC)), 160),
  adminPeopleSyncSetEnabled: (enabled) => mockDelay(() => {
    const want = !!enabled, changed = MOCK_PSYNC.enabled !== want;
    if (changed) {
      MOCK_PSYNC.enabled = want; MOCK_PSYNC.switchedBy = 'dana.kaur'; MOCK_PSYNC.switchedAt = isoNow();
      MOCK_PSYNC.history.unshift({ id: Date.now(), at: isoNow(), action: 'people_sync_enabled_set', actor: 'dana.kaur',
        details: { from: want ? 'off' : 'on', to: want ? 'on' : 'off', via: 'web' } });
    }
    return { enabled: want, changed };
  }, 200),
  adminPeopleSyncDryRun: () => mockDelay(() => ({
    at: isoNow(), enabled: MOCK_PSYNC.enabled, pods: 12, people: 42, teams: 11, refused: [],
    newTeams: [], renames: [], adds: [{ person: 'Can Yildiz', team: 'data-eng', lead: false }], leads: [],
    removals: MOCK_PSYNC.hold ? MOCK_PSYNC.hold.removals.map(r => ({ person: r.person, team: r.team, wasLead: r.wasLead, moveTo: r.moveTo })) : [],
    adopted: 0, podIds: 0, notes: [],
    unresolved: [{ pod: 'backend', name: 'Mert Yilmaz', email: 'marco.young@example.com', why: 'no QueryHub account' }],
    slack: { checked: true, asked: 18, deleted: ['Aylin Ozturk'], unknown: 0 }, maxDisable: 3, disableRefused: false,
  }), 900),
  adminPeopleSyncDecide: (holdId, approve) => {
    const h = MOCK_PSYNC.hold;
    if (!h || h.id !== Number(holdId)) return mockFail('Already decided.', 409, 'conflict');
    return mockDelay(() => {
      const n = h.removals.length;
      MOCK_PSYNC.hold = null;
      MOCK_PSYNC.history.unshift({ id: Date.now(), at: isoNow(), action: approve ? 'people_sync_hold_approved' : 'people_sync_hold_rejected',
        actor: 'dana.kaur', details: { hold_id: h.id, removals: n, applied: approve ? n : 0 } });
      return { id: h.id, status: approve ? 'approved' : 'rejected', applied: approve ? n : 0, removals: n };
    }, 220);
  },
  adminFeedback: () => mockDelay(() => ({ feedback: ADMIN.feedback.slice() }), 180),
  // The AI assistant. Invented providers, and a canned answer with one SQL
  // block so the panel shows Insert.
  aiStatus: () => mockDelay(() => (MOCK_AI.settings.enabled
    ? { enabled: true, default: '1:claude-opus-5-5', userModelChoice: false, callsPerHour: 30,
        modes: ['generate', 'explain', 'optimize', 'fix', 'chat'], sends: ['prompt', 'sql', 'tableNames', 'tableDetail'],
        models: [{ id: '1:claude-opus-5-5', provider: 'Anthropic', model: 'claude-opus-5-5' }] }
    : { enabled: false }), 120),
  aiComplete: (body) => mockDelay(() => ({
    text: 'This lists the newest orders.\n\n```sql\nSELECT id, status, created_at\nFROM orders\nORDER BY created_at DESC\nLIMIT 100;\n```',
    model: '1:claude-opus-5-5', provider: 'Anthropic', modelName: 'claude-opus-5-5', stop: 'end', refused: false,
    sent: { promptChars: String(body && body.prompt || '').length, sqlChars: String(body && body.sql || '').length, tableNames: 12, tablesRead: ['public.orders'] },
    ms: 900 }), 700),
  adminAi: () => mockDelay(() => mockAiView(), 200),
  adminAiSave: (settings) => mockDelay(() => { MOCK_AI.settings = { ...MOCK_AI.settings, ...(settings || {}) }; return { ...mockAiView(), applied: Object.keys(settings || {}).length }; }, 260),
  adminAiProviderAdd: (body) => mockDelay(() => {
    const id = MOCK_AI.providers.reduce((n, p) => Math.max(n, p.id), 0) + 1;
    const models = String(body.models || '').split(',').map(x => x.trim()).filter(Boolean);
    MOCK_AI.providers.push({ id, name: body.name, kind: body.kind, baseUrl: body.baseUrl || null, models, supportsTools: true,
      enabled: true, keySet: !!body.apiKey, keySetBy: body.apiKey ? 'U0EXAMPLE001' : null, keySetAt: body.apiKey ? new Date().toISOString() : null });
    return { ...mockAiView(), id };
  }, 260),
  adminAiProviderSave: (id, body) => mockDelay(() => {
    const p = MOCK_AI.providers.find(x => x.id === Number(id));
    if (!p) throw Object.assign(new Error('Unknown provider.'), { code: 'not_found', status: 404 });
    if (body.name != null) p.name = body.name;
    if (body.baseUrl != null) p.baseUrl = body.baseUrl || null;
    if (body.models != null) p.models = String(body.models).split(',').map(x => x.trim()).filter(Boolean);
    if (body.enabled != null) p.enabled = !!body.enabled;
    if (body.supportsTools != null) p.supportsTools = !!body.supportsTools;
    if (body.apiKey) { p.keySet = true; p.keySetBy = 'U0EXAMPLE001'; p.keySetAt = new Date().toISOString(); }
    if (body.clearKey) { p.keySet = false; p.keySetBy = null; p.keySetAt = null; }
    return mockAiView();
  }, 260),
  adminAiProviderDelete: (id) => mockDelay(() => { MOCK_AI.providers = MOCK_AI.providers.filter(x => x.id !== Number(id)); return mockAiView(); }, 220),
  adminAiAudienceAdd: (body) => mockDelay(() => {
    const values = body.kind === 'everyone' ? [''] : (body.values || []).map(String);
    let added = 0;
    values.forEach(v => {
      if (MOCK_AI.audience.some(r => r.kind === body.kind && r.value === v)) return;
      const id = MOCK_AI.audience.reduce((n, r) => Math.max(n, r.id), 0) + 1;
      MOCK_AI.audience.push({ id, kind: body.kind, value: v, createdBy: 'U0EXAMPLE001' });
      added += 1;
    });
    return { ...mockAiView(), added };
  }, 220),
  adminAiAudienceRemove: (id) => mockDelay(() => { MOCK_AI.audience = MOCK_AI.audience.filter(r => r.id !== Number(id)); return mockAiView(); }, 200),
  adminAiTest: (providerId) => mockDelay(() => ({ ok: true, model: 'claude-opus-5-5', text: 'OK', ms: 840 }), 600),
  adminConfig: () => mockDelay(() => ({ config: JSON.parse(JSON.stringify(ADMIN.config)) }), 220),
  adminConfigSave: (changes) => mockDelay(() => {
    ADMIN.config.values = { ...ADMIN.config.values, ...(changes || {}) };
    const n = Object.keys(changes || {}).length;
    mockAudit('Updated system configuration', n + ' setting' + (n === 1 ? '' : 's') + ' · fleet-wide', 'scope');
    return { config: JSON.parse(JSON.stringify(ADMIN.config)), applied: n };
  }, 320),
};

// Slack SSO is a full-page redirect in production. MOCK: sign in as the demo
// super-admin and reload, which is the same observable outcome.
function qhSignInWithSlack() { mockSignIn('dana.kaur'); setTimeout(() => window.location.reload(), 420); }

function qhTimeAgo(iso) {
  if (!iso) return '';
  const s = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
  if (s < 60) return 'just now';
  if (s < 3600) return Math.floor(s / 60) + ' min ago';
  if (s < 86400) return Math.floor(s / 3600) + ' h ago';
  if (s < 172800) return 'Yesterday';
  return Math.floor(s / 86400) + ' d ago';
}

// Same rule as qh-api.jsx: a preset, or a local "YYYY-MM-DD HH:MM" in the future.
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
  if (t.getFullYear() !== y || t.getMonth() !== mo - 1 || t.getDate() !== da
      || t.getHours() !== h || t.getMinutes() !== mi) return null;
  if (t.getTime() <= d.getTime()) return null;
  return t.toISOString();
}

// MOCK of qh-api.jsx's `qh:connections-changed` (CODE 2026-09-23 §2): fired after
// a SUCCESSFUL create, update, delete, schema refresh or bulk change, so the
// shell re-reads /connections instead of keeping the list it read at sign-in.
// A dry run changes nothing and fires nothing.
['adminCreateConnection', 'adminUpdateConnection', 'adminDeleteConnection', 'adminSchemaRefresh', 'adminBulkConnections'].forEach(k => {
  const f = qhApi[k];
  qhApi[k] = (...a) => f(...a).then(r => {
    if (!(a[0] && a[0].dryRun)) { try { window.dispatchEvent(new Event('qh:connections-changed')); } catch (e) { /* no window */ } }
    return r;
  });
});

// ---------- 2026-10-23 Live APIs, round C: one block on purpose ----------
// The fields the server sends since 2026-10-22, added to the answers above:
//   GET /admin/connections  `health` and `inRotation`. A DBA who is not a
//                           super-admin gets no `credentials`,
//                           `secretsProvider` or `notes`.
//   GET /admin/people       `lastQueryAt` (null: never sent a query).
//   mask exemptions         `audience` (everyone, super, dba, team, people),
//                           `audienceTeamId`, `audienceTeamName`,
//                           `audienceUserIds`, `audienceUserNames` (parallel,
//                           null = unknown person), `expiresAt`, `expired`.
//                           POST and PATCH take `expiresAt` and `audience` as
//                           a string, {kind, teamId} or {kind, userIds}.
// Each branch a screen draws has a row: healthy, failing with an error, not
// checked, a replica in and out of rotation, each audience, an exemption that
// ended, one that ends soon, one with no end, a person with and without a query.
(() => {
  const ago = (min) => new Date(Date.now() - min * 60000).toISOString();
  const ahead = (days) => new Date(Date.now() + days * 86400000).toISOString();
  const isSuper = () => !!(mockUser() && mockUser().role === 'super');
  // routes_admin.DBA_CONNECTION_FIELDS: what a DBA who is not a super-admin reads.
  const DBA_FIELDS = ['id', 'name', 'engine', 'engineId', 'env', 'enabled', 'host', 'port', 'defaultDatabase', 'tags', 'replicaOf',
    'deleted', 'deletedAt', 'deletedReason', 'superAdminOnly', 'aiAllowed', 'mcpAllowed', 'databases', 'owners', 'health', 'inRotation'];
  const HEALTH = {
    'svc-prod-billing': { ok: false, checkedAt: ago(3), failingSince: ago(95), error: 'connection to server failed: timeout expired after 5 s <no answer>' },
    'reporting-mssql': { ok: false, checkedAt: ago(6), failingSince: ago(60 * 26), error: null },
    'svc-prod-billing-r2': { ok: false, checkedAt: ago(3), failingSince: ago(12), error: 'the database system is starting up' },
    // Enabled, and the job has not reached it yet.
    'staging': null,
  };
  const healthOf = (c) => {
    if (c.id in HEALTH) return HEALTH[c.id];
    // Not checked: the job skips ClickHouse here (connection_health_exclude_engines),
    // and it has not reached a retired target.
    if (c.engineId === 'clickhouse' || c.enabled === false) return null;
    return { ok: true, checkedAt: ago(2 + maskHash(c.id) % 9), failingSince: null, error: null };
  };
  // replicas.in_rotation: a replica of a PostgreSQL primary that is enabled.
  const rotationOf = (c, all) => {
    if (!c.replicaOf) return null;
    const p = all.find(x => x.name === c.replicaOf);
    return c.enabled !== false && !!p && p.engineId === 'postgres';
  };
  const conns0 = qhApi.adminConnections;
  qhApi.adminConnections = () => conns0().then(r => {
    const all = r.connections || [];
    const rows = all.map(c => ({ ...c, health: healthOf(c), inRotation: rotationOf(c, all) }));
    if (isSuper()) return { connections: rows };
    return { connections: rows.map(c => { const o = {}; DBA_FIELDS.forEach(k => { if (k in c) o[k] = c[k]; }); return o; }) };
  });

  const people0 = qhApi.adminPeople;
  qhApi.adminPeople = () => people0().then(r => ({ people: (r.people || []).map(p => {
    const h = maskHash(p.handle || p.id);
    return { ...p, lastQueryAt: h % 4 === 0 ? null : ago(5 + h % (60 * 24 * 20)) };
  }) }));

  // The seed rows of maskSeed() that carry the new fields. Set once, on the
  // stored rows, so an edit reads and writes the same state.
  const decorate = () => {
    if (!ADMIN.mask) ADMIN.mask = maskSeed();
    if (ADMIN.maskRoundC) return;
    ADMIN.maskRoundC = true;
    const team = (ADMIN.teams || [])[0];
    const set = (id, v) => { const r = ADMIN.mask.find(x => x.id === id); if (r) Object.assign(r, v); };
    set('mx_2', { audience: 'dba' });
    if (team) set('mx_5', { audience: 'team', audienceTeamId: String(team.id) });
    // Two invented people from the mock People list.
    const ppl = (ADMIN.people || []).slice(0, 2).map(personSlackId);
    if (ppl.length) set('mx_4', { audience: 'people', audienceUserIds: ppl });
    set('mx_6', { expiresAt: ahead(6) });
    set('mx_7', { expiresAt: ahead(40) });
    set('mx_8', { expiresAt: ago(60 * 24 * 3) });
  };
  const personSlackId = (p) => String(p.slackId || p.id);
  const personName = (id) => { const p = (ADMIN.people || []).find(x => personSlackId(x) === String(id)); return p ? p.name : null; };
  const teamName = (id) => { const t = (ADMIN.teams || []).find(x => String(x.id) === String(id)); return t ? t.name : null; };
  const wire = (r) => ({ ...r, audience: r.audience || 'everyone',
    audienceTeamId: r.audience === 'team' && r.audienceTeamId != null ? String(r.audienceTeamId) : null,
    audienceTeamName: r.audience === 'team' ? teamName(r.audienceTeamId) : null,
    audienceUserIds: r.audience === 'people' ? (r.audienceUserIds || []).slice() : null,
    audienceUserNames: r.audience === 'people' ? (r.audienceUserIds || []).map(personName) : null,
    expiresAt: r.expiresAt || null, expired: !!r.expiresAt && Date.parse(r.expiresAt) <= Date.now() });
  const list0 = qhApi.adminMaskExemptions;
  qhApi.adminMaskExemptions = () => { decorate(); return list0().then(r => ({ ...r, exemptions: (r.exemptions || []).map(wire) })); };

  // _mask_audience: either wire form, or a 400.
  const audienceOf = (v) => {
    const kind = String((v && typeof v === 'object' ? v.kind : v) || '').trim().toLowerCase();
    const teamId = v && typeof v === 'object' && v.teamId != null && v.teamId !== '' ? String(v.teamId) : null;
    if (['everyone', 'super', 'dba', 'team', 'people'].indexOf(kind) < 0) return { err: 'audience must be everyone, super, dba, team or people.' };
    if (kind !== 'team' && teamId) return { err: 'teamId is only for the team audience.' };
    if (teamId && !teamName(teamId)) return { err: 'No team with id ' + teamId + '.', status: 404 };
    const rawIds = v && typeof v === 'object' ? v.userIds : undefined;
    if (kind !== 'people' && rawIds !== undefined) return { err: 'userIds is only for the people audience.' };
    // On a PATCH, people with no userIds keeps the row's people (null here).
    let userIds = null;
    if (kind === 'people' && rawIds !== undefined) {
      if (!Array.isArray(rawIds) || !rawIds.length) return { err: 'A people audience needs at least one user id.' };
      userIds = [...new Set(rawIds.map(String))];
      const unknown = userIds.find(id => !personName(id));
      if (unknown) return { err: 'No person with user id ' + unknown + '.', status: 404 };
    }
    return { kind, teamId, userIds };
  };
  const pastEnd = (v) => !!v && !(Date.parse(v) > Date.now());
  const bad = (msg, status) => mockDelay(() => mockFail(msg, status || 400, status === 404 ? 'not_found' : 'bad_request'), 120);

  const add0 = qhApi.adminAddMaskExemption;
  qhApi.adminAddMaskExemption = (b) => {
    decorate();
    const aud = audienceOf((b && b.audience) || 'everyone');
    if (aud.err) return bad(aud.err, aud.status);
    if (aud.kind === 'team' && !aud.teamId) return bad('A team audience needs teamId: {"kind": "team", "teamId": ...}.');
    if (aud.kind === 'people' && !aud.userIds) return bad('A people audience needs userIds: {"kind": "people", "userIds": [...]}.');
    if (pastEnd(b.expiresAt)) return bad('expiresAt is in the past. Send a later time, or null for no end.');
    const { expiresAt, ...rest } = b;
    return add0({ ...rest, audience: aud.kind === 'super' ? 'super' : 'everyone' }).then(row => {
      const r = ADMIN.mask.find(x => x.id === row.id) || row;
      Object.assign(r, { audience: aud.kind, audienceTeamId: aud.teamId, audienceUserIds: aud.userIds, expiresAt: expiresAt || null });
      return wire(r);
    });
  };

  const upd0 = qhApi.adminUpdateMaskExemption;
  qhApi.adminUpdateMaskExemption = (id, patch) => {
    decorate();
    const p = { ...(patch || {}) };
    const hasExp = Object.prototype.hasOwnProperty.call(p, 'expiresAt');
    const exp = p.expiresAt || null;
    delete p.expiresAt;
    const aud = p.audience !== undefined ? audienceOf(p.audience) : null;
    delete p.audience;
    if (aud && aud.err) return bad(aud.err, aud.status);
    if (hasExp && pastEnd(exp)) return bad('expiresAt is in the past. Send a later time, or null for no end.');
    return upd0(id, p).then(res => {
      const r = ADMIN.mask.find(x => x.id === id);
      if (!r) return res;
      let moved = false;
      if (aud) {
        // A team sent without its id keeps the team the row names.
        const teamId = aud.kind === 'team' ? (aud.teamId || (r.audience === 'team' ? r.audienceTeamId : null)) : null;
        if (aud.kind === 'team' && !teamId) return mockFail('A team audience needs teamId: {"kind": "team", "teamId": ...}.', 400, 'bad_request');
        // People sent without userIds keep the people the row names.
        const userIds = aud.kind === 'people' ? (aud.userIds || (r.audience === 'people' ? r.audienceUserIds : null)) : null;
        if (aud.kind === 'people' && !userIds) return mockFail('A people audience needs userIds: {"kind": "people", "userIds": [...]}.', 400, 'bad_request');
        const sameIds = (userIds || []).slice().sort().join(',') === ((r.audience === 'people' ? r.audienceUserIds : null) || []).slice().sort().join(',');
        if (aud.kind !== (r.audience || 'everyone') || String(teamId || '') !== String(r.audienceTeamId || '') || !sameIds) {
          Object.assign(r, { audience: aud.kind, audienceTeamId: teamId, audienceUserIds: userIds }); moved = true;
        }
      }
      if (hasExp && (r.expiresAt || null) !== exp) { r.expiresAt = exp; moved = true; }
      if (!moved) return res && res.changed === false ? { ...wire(r), changed: false } : wire(r);
      if (res && res.changed === false) {
        r.updatedBy = (mockUser() || {}).handle || 'you';
        r.updatedAt = isoNow();
        mockAudit('Changed masking exemption', maskAuditTarget(r), 'scope');
      }
      return wire(r);
    });
  };
})();

// Change requests of a Jr DBA (2026-12-25), as admin_changes.py: the write is
// refused, the page asks for a reason, and a super-admin decides. The mock
// keeps the refused call and runs it on an approval.
(() => {
  const isJr = () => (mockUser() || {}).level === 'jr_dba';
  const line = (label, value) => ({ label, value: Array.isArray(value) ? value.join(', ') : String(value) });
  const bodyLines = (b) => Object.keys(b || {}).filter(k => b[k] != null && ['subject', 'subjects', 'subjectType', 'user', 'dryRun', 'changes'].indexOf(k) < 0)
    .map(k => line(k, b[k]));
  const grantLines = (b) => [line('Who', (b.subjects && b.subjects.length ? b.subjects : [b.subject]).join(', '))].concat(bodyLines(b));
  const LISTED = {
    adminConfigSave: ['Change settings', (c) => Object.keys(c || {}).map(k => line(k, '→ ' + c[k]))],
    adminAddGrant: ['Give access', grantLines],
    adminExtendGrant: ['Change the end of access', (id, b) => bodyLines(b)],
    adminDelGrant: ['Remove access', (id) => [line('Grant', id)]],
    adminAddAutoGrantsBulk: ['Create auto-approve rules', grantLines],
    adminSetAutoGrant: ['Switch an auto-approve rule on or off', (id, on) => [line('On', on ? 'yes' : 'no')]],
    adminDelAutoGrant: ['Remove an auto-approve rule', (id) => [line('Rule', id)]],
    adminAddRole: ['Give a role', grantLines],
    adminUpdateRole: ['Change a role', (id, b) => bodyLines(b)],
    adminDelRole: ['Remove a role', (id) => [line('Role', id)]],
    adminSaveTeam: ['Change a team', (b) => bodyLines(b)],
    adminDelTeam: ['Delete a team', (id) => [line('Team', id)]],
  };
  // A Jr DBA gives RO to a person, and makes it longer, with no approval.
  const readAtOnce = (name, [a, b]) => {
    if (name === 'adminAddGrant') return (a.subjectType || 'user') === 'user' && (a.tier || 'RO').toUpperCase() === 'RO' && !a.autoApprove;
    const g = name === 'adminExtendGrant' && ADMIN.grants.find(x => x.id === a);
    return !!g && g.subjectType === 'user' && g.tier === 'RO' && !!g.expiresAt && (!b.expiresAt || new Date(b.expiresAt) > new Date(g.expiresAt));
  };
  const ago = (min) => new Date(Date.now() - min * 60000).toISOString();
  const jr = { slackId: 'U09SA', name: 'Selin Arda' };
  ADMIN.changeRequests = [
    { id: '12', title: 'Give access', reason: 'The payments team moved the report to the replica today.', requester: jr, status: 'pending', createdAt: ago(18),
      lines: [line('Who', 'Deniz Aslan (U07DA)'), line('connectionId', 'svc-prod-billing'), line('databases', 'billing'), line('tier', 'RW'), line('expiresAt', new Date(Date.now() + 14 * 86400000).toISOString())] },
    { id: '11', title: 'Change settings', reason: 'Long reports stop at the limit every morning.', requester: jr, status: 'applied', createdAt: ago(60 * 26), decidedAt: ago(60 * 25), note: 'Fine until the archive is ready.', lines: [] },
  ];
  const view = (r) => { const { run, ...x } = r; return { ...x, mine: r.requester.slackId === (mockUser() || {}).slackId }; };
  Object.keys(LISTED).forEach(name => {
    const real = qhApi[name];
    if (!real) return;
    qhApi[name] = (...args) => {
      if (!isJr() || readAtOnce(name, args)) return real(...args);
      return Promise.resolve(window.qhAskChange ? window.qhAskChange({ mock: { name, args } }) : null).then(said =>
        mockFail(said ? said.message : 'Refused: you need super-admin access.', 403, said ? said.code : 'forbidden', { asked: !!said && said.code === 'change_asked' }));
    };
    LISTED[name].push(real);
  });
  qhApi.adminChangeRequests = () => mockDelay(() => {
    const me = mockUser() || {};
    if (me.role !== 'super' && !isJr()) return mockFail('Refused: you need super-admin access.', 403, 'forbidden');
    return { requests: ADMIN.changeRequests.map(view).filter(r => me.role === 'super' || r.mine), validDays: 7 };
  }, 120);
  qhApi.adminAskChange = (b) => mockDelay(() => {
    const [title, lines, real] = LISTED[b.mock.name], me = mockUser() || {};
    const r = { id: String(20 + ADMIN.changeRequests.length), title, reason: b.reason, requester: { slackId: me.slackId, name: me.name },
      status: 'pending', createdAt: isoNow(), lines: lines(...b.mock.args), run: () => real(...b.mock.args) };
    ADMIN.changeRequests.unshift(r);
    return { request: view(r) };
  }, 200);
  qhApi.adminDecideChange = (id, approve, note) => mockDelay(() => {
    const r = ADMIN.changeRequests.find(x => x.id === id);
    if (!r || r.status !== 'pending') return mockFail('This request does not wait any more.', 409, 'already_decided');
    Object.assign(r, { status: approve ? 'applied' : 'denied', decidedAt: isoNow(), decidedBy: (mockUser() || {}).name, note: note || null });
    mockAudit(approve ? 'Change request approved' : 'Change request denied', r.title, 'scope');
    return Promise.resolve(approve && r.run ? r.run() : null).then(() => ({ request: view(r) }));
  }, 240);
  qhApi.adminWithdrawChange = (id) => mockDelay(() => {
    const r = ADMIN.changeRequests.find(x => x.id === id);
    if (r) r.status = 'withdrawn';
    return { request: view(r) };
  }, 160);
})();

Object.assign(window, { qhApi, qhSignInWithSlack, qhTimeAgo, qhScheduleToISO, API_BASE });
