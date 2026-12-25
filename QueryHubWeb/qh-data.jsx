// QueryHub — mock data + SQL classification + PII detection
// All exported to window for cross-script (Babel) sharing.

// ---------- Brand resolver ----------
// Single place for brand-dependent copy + colors. Reads <html data-brand>.
function qhBrand() {
  const MAP = {
    warm: { org: 'Acme', slack: 'acme.slack.com', mark: '#C4603F', avatarFrom: '#B85A38', avatarTo: '#E0906E' },
  };
  return MAP.warm;
}
window.qhBrand = qhBrand;

// ---------- Connections / databases (mock) ----------
// tier: highest privilege the developer holds on that database
const QH_CONNECTIONS = [
  {
    id: 'prod-main', name: 'prod-main', engine: 'PostgreSQL 15', env: 'production',
    tags: { provider: 'aws', service: 'RDS', account: '4417-0219-0871' },
    databases: [
      { id: 'users',     name: 'users',     tier: 'RO',  tables: ['users', 'user_kyc', 'sessions', 'login_history', 'CustomerNotes'] },
      // `functionRefs` is the routine list of GET /connections. The tree draws
      // Functions and Procedures from it: payments has both, analytics has
      // functions only and users has none, so every folder state renders.
      // `tableRefs` puts payments in two schemas, so "Group by schema" has
      // two groups to show. The pg_catalog view shows only with "Show system
      // objects" on.
      { id: 'payments',  name: 'payments',  tier: 'RW',  tables: ['transactions', 'payouts', 'cards', 'invoices'],
        tableRefs: [
          { s: 'public', n: 'transactions', k: 'table' },
          { s: 'public', n: 'payouts', k: 'table' },
          { s: 'public', n: 'cards', k: 'table' },
          { s: 'billing', n: 'invoices', k: 'table' },
          { s: 'pg_catalog', n: 'pg_stat_activity', k: 'view' },
        ],
        functionRefs: [
          { s: 'public', n: 'invoice_total', k: 'function', args: 'p_invoice_id bigint', ret: 'numeric' },
          { s: 'public', n: 'fx_convert', k: 'function', args: 'amount numeric, from_ccy text, to_ccy text', ret: 'numeric' },
          { s: 'public', n: 'sum_settled', k: 'aggregate', args: 'numeric', ret: 'numeric' },
          { s: 'ops', n: 'close_payout_batch', k: 'procedure', args: 'IN p_batch_id bigint', ret: null },
        ] },
      { id: 'analytics', name: 'analytics', tier: 'DDL', tables: ['events', 'daily_metrics', 'p_metrics_funnel', 'cohorts'],
        functionRefs: [
          { s: 'public', n: 'week_start', k: 'function', args: 'ts timestamp with time zone', ret: 'date' },
        ] },
    ],
  },
  {
    id: 'prod-replica', name: 'prod-replica', engine: 'PostgreSQL 15 (read replica)', env: 'production',
    tags: { provider: 'aws', service: 'RDS', account: '4417-0219-0871' },
    databases: [
      { id: 'users_ro',     name: 'users',     tier: 'RO', tables: ['users', 'user_kyc', 'sessions'] },
      { id: 'analytics_ro', name: 'analytics', tier: 'RO', tables: ['events', 'daily_metrics', 'cohorts'] },
    ],
  },
  {
    id: 'staging', name: 'staging', engine: 'PostgreSQL 15', env: 'staging',
    tags: { provider: 'aws', service: 'RDS', account: '9930-4471-2205' },
    databases: [
      { id: 'app_stg', name: 'app', tier: 'DDL', tables: ['users', 'orders', 'feature_flags'] },
    ],
  },
  {
    id: 'reporting-mssql', name: 'reporting-mssql', engine: 'SQL Server 2022', env: 'production',
    tags: { provider: 'huawei', service: 'ECS', account: 'hw-proj-tr-01' },
    databases: [
      { id: 'ReportingDW', name: 'ReportingDW', tier: 'RO', tables: ['FactTrades', 'DimUser', 'DimAsset', 'AuditLog'],
        functionRefs: [
          { s: 'dbo', n: 'fnTradeValue', k: 'function', args: '@Qty decimal, @Price decimal', ret: 'decimal' },
          { s: 'dbo', n: 'usp_RefreshDaily', k: 'procedure', args: '@AsOf date', ret: null },
        ] },
    ],
  },
];
// Only engines the product can actually EXECUTE against appear here
// (engines.WIRED_ENGINES = postgres, mssql). The sample fleet used to include
// an Oracle connection — and the screenshots taken from it advertised Oracle,
// ClickHouse, Couchbase and MySQL on the landing page of a tool that runs
// neither. Engine specs exist for more dialects (they gate safety analysis the
// moment a target is tagged), but a connection in this list reads as "you can
// query this", so the list stays honest.


// ---------- Extra fleet for the schema browser (sample data) ----------
// Deliberately generic service names. This is prototype/design-canvas sample
// data, so it must never mirror a real production inventory — a service list
// on its own can identify an organization.
const QH_EXC_SERVICES = [
  ['orders', 'RO'], ['billing', 'RW'], ['conditional-order', 'RO'], ['config', 'DDL'],
  ['pricing', 'RO'], ['payments-gateway', 'RW'], ['events', 'RO'],
  ['statements', 'RO'], ['admin-panel', 'RW'], ['reporting', 'RO'], ['registry', 'RO'],
  ['scoring', 'RW'], ['notification', 'RO'], ['inventory', 'RO'],
];
function qhSvcTables(s) {
  const per = {
    orders: ['orders', 'order_items', 'shipments', 'audit_log'],
    billing: ['invoices', 'billing_ledger', 'payouts', 'audit_log'],
    'conditional-order': ['stop_orders', 'triggers', 'executions', 'audit_log'],
    config: ['config_entries', 'feature_flags', 'service_registry', 'audit_log'],
    pricing: ['price_lists', 'price_changes', 'discounts', 'audit_log'],
    'payments-gateway': ['payments', 'transfers', 'providers', 'audit_log'],
    events: ['events', 'subscriptions', 'dead_letters', 'audit_log'],
    statements: ['statements', 'ledger_entries', 'balances', 'audit_log'],
    'admin-panel': ['operators', 'panel_actions', 'sessions', 'audit_log'],
    reporting: ['reports', 'report_runs', 'schedules', 'audit_log'],
    registry: ['entities', 'positions', 'reconciliations', 'audit_log'],
    scoring: ['signals', 'scores', 'backfills', 'audit_log'],
    notification: ['notifications', 'templates', 'delivery_log', 'audit_log'],
    inventory: ['stock_items', 'movements', 'locations', 'audit_log'],
  };
  return per[s] || [s.replace(/-/g, '_') + '_records', 'events', 'settings', 'audit_log'];
}
// The sample fleet sits in two clouds on purpose: a half-migrated estate is the
// normal case, and it is the case the provider tag exists for.
QH_EXC_SERVICES.forEach(([s, tier], i) => {
  const dbid = s.replace(/-/g, '_') + '_service';
  const hw = i % 3 === 1;
  QH_CONNECTIONS.push({ id: 'svc-prod-' + s, name: 'svc-prod-' + s, engine: 'PostgreSQL 15', env: 'production',
    tags: hw ? { provider: 'huawei', service: 'RDS', account: 'hw-proj-tr-01' }
             : { provider: 'aws', service: 'RDS', account: '4417-0219-0871' },
    databases: [{ id: dbid, name: dbid, tier, tables: qhSvcTables(s) }] });
});

// ---------- Schema generator: columns / indexes / views (deterministic mock) ----------
function qhColumnsFor(table) {
  const t = String(table).toLowerCase();
  const cols = [{ name: 'id', type: 'bigint', pk: true, nullable: false }];
  const add = (name, type, o = {}) => cols.push({ name, type, nullable: !o.nn, fk: o.fk });
  if (/user|kyc|customer|participant|operator|address/.test(t)) { add('email', 'text'); add('full_name', 'text'); add('tckn', 'varchar(11)'); }
  if (/payout|payment|invoice|commission|ledger|balance|pnl|realized|statement/.test(t)) { add('user_id', 'bigint', { fk: 'users.id' }); add('amount', 'numeric(18,2)'); add('currency', 'varchar(8)'); }
  if (/order|trade|execution|signal|position|security|reconciliation/.test(t)) { add('user_id', 'bigint', { fk: 'users.id' }); add('symbol', 'varchar(16)'); add('side', 'varchar(4)'); add('price', 'numeric(18,8)'); add('qty', 'numeric(28,8)'); }
  if (/event|log|delivery|notification|action|transfer|subscription|reward/.test(t)) { add('user_id', 'bigint', { fk: 'users.id' }); add('type', 'text'); add('payload', 'jsonb'); }
  if (/session|login/.test(t)) { add('user_id', 'bigint', { fk: 'users.id' }); add('ip', 'inet'); add('user_agent', 'text'); }
  if (/card/.test(t)) { add('user_id', 'bigint', { fk: 'users.id' }); add('card_no', 'varchar(19)'); add('brand', 'text'); }
  if (/config|flag|setting|registry|template|rule|schedule|provider/.test(t)) { add('key', 'text', { nn: true }); add('value', 'jsonb'); add('enabled', 'boolean', { nn: true }); }
  if (/block|transaction|onchain|wallet|custody/.test(t)) { add('hash', 'varchar(66)', { nn: true }); add('height', 'bigint'); add('confirmations', 'integer'); }
  add('status', 'text'); add('created_at', 'timestamptz', { nn: true }); add('updated_at', 'timestamptz');
  const seen = new Set();
  return cols.filter(c => !seen.has(c.name) && seen.add(c.name));
}
function qhIndexesFor(table) {
  const names = qhColumnsFor(table).map(c => c.name);
  const idx = [{ name: 'pk_' + table, cols: ['id'], unique: true, pk: true }];
  if (names.includes('email')) idx.push({ name: 'uq_' + table + '_email', cols: ['email'], unique: true });
  if (names.includes('hash')) idx.push({ name: 'uq_' + table + '_hash', cols: ['hash'], unique: true });
  if (names.includes('user_id')) idx.push({ name: 'idx_' + table + '_user_id', cols: ['user_id'], unique: false });
  if (names.includes('symbol')) idx.push({ name: 'idx_' + table + '_symbol', cols: ['symbol'], unique: false });
  idx.push({ name: 'idx_' + table + '_created_at', cols: ['created_at'], unique: false });
  return idx;
}
function qhViewsFor(dbId) {
  if (/analytics/.test(dbId)) return ['p_metrics_funnel', 'p_metrics_retention', 'daily_active_users'];
  if (dbId === 'payments') return ['v_failed_payouts', 'v_daily_revenue'];
  return [];
}

// ---------- Saved queries / snippets ----------
const QH_SAVED = [
  { id: 's1', name: 'Active users last 24h', conn: 'prod-replica', db: 'users_ro',
    sql: "SELECT id, email, last_seen_at\nFROM users\nWHERE last_seen_at > now() - interval '24 hours'\nORDER BY last_seen_at DESC\nLIMIT 100;" },
  { id: 's2', name: 'Failed payouts today', conn: 'prod-main', db: 'payments',
    sql: "SELECT id, user_id, amount, status, created_at\nFROM payouts\nWHERE status = 'failed'\n  AND created_at::date = current_date;" },
  { id: 's3', name: 'Daily signup funnel', conn: 'prod-replica', db: 'analytics_ro',
    sql: "SELECT day, signups, verified, first_trade\nFROM p_metrics_funnel\nWHERE day > current_date - 14\nORDER BY day;" },
  { id: 's4', name: 'Reset feature flag (staging)', conn: 'staging', db: 'app_stg',
    sql: "UPDATE feature_flags\nSET enabled = false\nWHERE key = 'new_wallet_ui';" },
];

// ---------- Query history (mock) ----------
const QH_HISTORY = [
  { id: 'h1', sql: 'SELECT count(*) FROM transactions WHERE created_at::date = current_date;', conn: 'prod-main', db: 'payments', tier: 'RO', status: 'done', rows: 1, when: '2 min ago', approver: 'auto-approve' },
  { id: 'h2', sql: "UPDATE users SET status = 'active' WHERE id = 84213;", conn: 'prod-main', db: 'users', tier: 'RW', status: 'done', rows: 1, when: '34 min ago', approver: 'dba.admin' },
  { id: 'h3', sql: 'SELECT * FROM user_kyc WHERE verified = false LIMIT 50;', conn: 'prod-replica', db: 'users_ro', tier: 'RO', status: 'done', rows: 50, when: '1 h ago', approver: 'auto-approve' },
  { id: 'h4', sql: 'ALTER TABLE events ADD COLUMN device_id text;', conn: 'prod-main', db: 'analytics', tier: 'DDL', status: 'rejected', rows: 0, when: 'Yesterday', approver: 'dba.ops', note: 'Use migration pipeline for schema changes.' },
];

// ---------- SQL classifier: RO / RW / DDL ----------
//
// PROVISIONAL, and deliberately pessimistic. The server's query_safety.analyze()
// is the only authority: it decides the credential tier, and the app replaces
// this verdict with the server's as soon as POST /api/classify answers (see
// useServerClassify in qh-app.jsx). This exists so the tier chip and the
// Run-vs-Submit label are not blank while you type.
//
// Two rules follow from being a *hint* in a security UI:
//   1. Unknown leading keyword -> DDL, never RO. Guessing "read-only" for
//      something we don't recognise is how `REFRESH MATERIALIZED VIEW` ends up
//      behind a green Run button.
//   2. Keyword lists mirror query_safety.py. If you add a keyword there, add it
//      here — but rule 1 means a missed keyword degrades to "needs approval"
//      rather than to "runs instantly".
const QH_DDL_KW = ['CREATE','ALTER','DROP','TRUNCATE','RENAME','COMMENT','GRANT','REVOKE',
                   'VACUUM','ANALYZE','REINDEX','CLUSTER','REFRESH','REASSIGN'];
const QH_RW_KW  = ['INSERT','UPDATE','DELETE','MERGE','UPSERT','REPLACE','CALL'];
// Leading keywords that are genuinely reads. Everything not in one of the three
// lists is treated as DDL by rule 1 above.
const QH_RO_KW  = ['SELECT','WITH','TABLE','VALUES','SHOW','EXPLAIN','DESCRIBE','DESC','SET','FETCH'];

function qhStripComments(sql) {
  return sql.replace(/--[^\n]*/g, ' ').replace(/\/\*[\s\S]*?\*\//g, ' ');
}

// Split on `;` but only at top level: a semicolon inside a string literal,
// a quoted identifier or a dollar-quoted body is data, not a separator.
// Without this, `SELECT ';DROP TABLE x'` counted as two statements and got
// classified DDL — which then *blocked* a legal read for an RO-grant user.
function qhSplitStatements(sql) {
  const out = [];
  let buf = '', i = 0;
  while (i < sql.length) {
    const ch = sql[i];
    if (ch === "'" || ch === '"') {
      const q = ch;
      buf += ch; i++;
      while (i < sql.length) {
        if (sql[i] === q) {
          // '' / "" is an embedded quote, not the end of the literal.
          if (sql[i + 1] === q) { buf += q + q; i += 2; continue; }
          buf += q; i++; break;
        }
        buf += sql[i]; i++;
      }
      continue;
    }
    // Postgres dollar quoting: $$ … $$ or $tag$ … $tag$.
    if (ch === '$') {
      const m = /^\$[A-Za-z_]*\$/.exec(sql.slice(i));
      if (m) {
        const tag = m[0];
        const end = sql.indexOf(tag, i + tag.length);
        const stop = end === -1 ? sql.length : end + tag.length;
        buf += sql.slice(i, stop); i = stop;
        continue;
      }
    }
    if (ch === ';') { out.push(buf); buf = ''; i++; continue; }
    buf += ch; i++;
  }
  out.push(buf);
  return out.map(s => s.trim()).filter(Boolean);
}

// Returns { tier, statements:[{kw,tier}], multi:bool }
function qhClassify(sql) {
  const clean = qhStripComments(sql);
  const stmts = qhSplitStatements(clean);
  let tier = 'RO';
  const detail = [];
  for (const s of stmts) {
    const m = s.match(/[A-Za-z]+/);
    const kw = m ? m[0].toUpperCase() : '';
    let t;
    if (QH_DDL_KW.includes(kw)) t = 'DDL';
    else if (QH_RW_KW.includes(kw)) t = 'RW';
    else if (QH_RO_KW.includes(kw)) t = 'RO';
    else t = 'DDL';               // rule 1: unrecognised is not read-only
    detail.push({ kw, tier: t });
    if (t === 'DDL') tier = 'DDL';
    else if (t === 'RW' && tier !== 'DDL') tier = 'RW';
  }
  return { tier, statements: detail, multi: stmts.length > 1, empty: stmts.length === 0,
           provisional: true };
}

// ---------- Query parameters (2026-11-20, W8) ----------
// A tab can hold `:name`, `${name}` or `{{name}}` placeholders. Run asks for
// their values and sends the final SQL, so the server never sees a
// placeholder. These helpers are pure.
//
// qhFindParams skips strings, quoted names (`"x"`, and `[x]` on SQL Server),
// `--` and `/* */` comments, and every `$tag$` body (not on SQL Server). A
// `:name` counts only when the `:` does not follow a name character, `:`, `]`
// or `)`, and the next character is not `:` or `=`. So `x::int`, `v := 1`,
// `arr[1:n]`, ClickHouse `{x:UInt8}`, `a:b` and `t.col:x` stay as they are.
// The answer holds at most QH_PARAM_MAX hits, in text order.
const QH_PARAM_MAX = 200;
const QH_PARAM_NAME_RE = /[A-Za-z_][A-Za-z0-9_]*/y;
const QH_PARAM_BRACE_RE = /\{\{[ \t]*([A-Za-z_][A-Za-z0-9_]*)[ \t]*\}\}/y;
const QH_PARAM_DOLLAR_TAG_RE = /\$(?:[A-Za-z_][A-Za-z0-9_]*)?\$/y;

function qhFindParams(sql, engineId) {
  const t = String(sql == null ? '' : sql);
  const n = t.length;
  const out = [];
  const mssql = engineId === 'mssql';
  // ClickHouse strings and quoted names use backslash escapes too.
  const backslash = engineId === 'clickhouse';
  let i = 0;
  while (i < n && out.length < QH_PARAM_MAX) {
    const c = t[i];
    if (c === '-' && t[i + 1] === '-') {
      const e = t.indexOf('\n', i + 2);
      if (e < 0) break;
      i = e + 1; continue;
    }
    if (c === '/' && t[i + 1] === '*') {
      const e = t.indexOf('*/', i + 2);
      if (e < 0) break;
      i = e + 2; continue;
    }
    const close = (c === "'" || c === '"' || c === '`') ? c : (c === '[' && mssql) ? ']' : null;
    if (close) {
      let j = i + 1, end = -1;
      while (j < n) {
        const d = t[j];
        if (backslash && d === '\\') { j += 2; continue; }
        if (d === close) {
          // '' "" `` ]] inside are escapes, not the end.
          if (t[j + 1] === close) { j += 2; continue; }
          end = j; break;
        }
        j++;
      }
      if (end < 0) break;
      i = end + 1; continue;
    }
    if (c === '$' && t[i + 1] === '{') {
      QH_PARAM_NAME_RE.lastIndex = i + 2;
      const m = QH_PARAM_NAME_RE.exec(t);
      if (m && t[i + 2 + m[0].length] === '}') {
        const end = i + 3 + m[0].length;
        out.push({ name: m[0], form: '${', start: i, end });
        i = end; continue;
      }
    }
    if (c === '$' && !mssql && !(i > 0 && /[A-Za-z0-9_]/.test(t[i - 1]))) {
      QH_PARAM_DOLLAR_TAG_RE.lastIndex = i;
      const m = QH_PARAM_DOLLAR_TAG_RE.exec(t);
      if (m) {
        const e = t.indexOf(m[0], i + m[0].length);
        if (e < 0) break;
        i = e + m[0].length; continue;
      }
    }
    if (c === '{' && t[i + 1] === '{') {
      QH_PARAM_BRACE_RE.lastIndex = i;
      const m = QH_PARAM_BRACE_RE.exec(t);
      if (m) {
        const end = i + m[0].length;
        out.push({ name: m[1], form: '{{', start: i, end });
        i = end; continue;
      }
    }
    if (c === ':' && t[i + 1] !== ':' && t[i + 1] !== '='
        && !(i > 0 && /[A-Za-z0-9_:\])]/.test(t[i - 1]))) {
      QH_PARAM_NAME_RE.lastIndex = i + 1;
      const m = QH_PARAM_NAME_RE.exec(t);
      if (m) {
        const end = i + 1 + m[0].length;
        out.push({ name: m[0], form: ':', start: i, end });
        i = end; continue;
      }
    }
    i++;
  }
  return out;
}

// The names of the hits, each one once, in first-seen order.
function qhParamNames(found) {
  const seen = new Set();
  const out = [];
  for (const p of found || []) {
    if (p && !seen.has(p.name)) { seen.add(p.name); out.push(p.name); }
  }
  return out;
}

// 'sql' for a number, NULL, TRUE or FALSE (any case). 'text' for all else.
function qhParamGuessMode(value) {
  const v = String(value == null ? '' : value).trim();
  return /^-?\d+(\.\d+)?$/.test(v) || /^(null|true|false)$/i.test(v) ? 'sql' : 'text';
}

// The SQL text for one value. 'sql' puts the value in as typed. 'text' makes
// a string literal with the quoting rules of the engine.
function qhParamLiteral(value, mode, engineId) {
  const v = String(value == null ? '' : value);
  if (mode === 'sql') return v;
  if (engineId === 'mssql') return "N'" + v.replace(/'/g, "''") + "'";
  if (engineId === 'clickhouse') return "'" + v.replace(/\\/g, '\\\\').replace(/'/g, "\\'") + "'";
  return "'" + v.replace(/'/g, "''") + "'";
}

// The entry for `name` in `values`, or null. Own keys only, so a parameter
// called `:constructor` does not find Object.prototype.constructor.
function qhParamEntry(values, name) {
  if (!values || !Object.prototype.hasOwnProperty.call(values, name)) return null;
  const e = values[name];
  return e && e.v != null ? e : null;
}

// Replace each hit with pick(hit). A null pick keeps the original text.
// The ranges are replaced from the end, so earlier offsets stay right.
function qhParamReplace(sql, found, pick) {
  let out = String(sql == null ? '' : sql);
  const list = (found || []).slice().sort((a, b) => b.start - a.start);
  for (const p of list) {
    const rep = pick(p);
    if (rep == null) continue;
    out = out.slice(0, p.start) + rep + out.slice(p.end);
  }
  return out;
}

// The final SQL. `values` is { [name]: { v, mode } }. A missing mode uses
// qhParamGuessMode. A name with no value keeps its original text. `found`
// comes from qhFindParams on the same `sql`; null finds them again.
function qhApplyParams(sql, found, values, engineId) {
  const f = found || qhFindParams(sql, engineId);
  return qhParamReplace(sql, f, p => {
    const e = qhParamEntry(values, p.name);
    return e ? qhParamLiteral(e.v, e.mode || qhParamGuessMode(e.v), engineId) : null;
  });
}

// The text for the live verdict: each parameter becomes its literal when
// `values` has it, else NULL. With no parameter, `sql` comes back unchanged.
function qhParamPreviewText(sql, values, engineId) {
  const f = qhFindParams(sql, engineId);
  if (!f.length) return sql;
  return qhParamReplace(sql, f, p => {
    const e = qhParamEntry(values, p.name);
    return e ? qhParamLiteral(e.v, e.mode || qhParamGuessMode(e.v), engineId) : 'NULL';
  });
}

// ---------- PII column catalog ----------
// name -> human label + masking strategy
const QH_PII_CATALOG = {
  email:        { label: 'Email address',   mask: 'partial' },
  phone:        { label: 'Phone number',    mask: 'partial' },
  phone_number: { label: 'Phone number',    mask: 'partial' },
  tckn:         { label: 'TR ID (TCKN)',    mask: 'full' },
  national_id:  { label: 'National ID',     mask: 'full' },
  vkn:          { label: 'Tax no (VKN)',    mask: 'full' },
  iban:         { label: 'IBAN',            mask: 'partial' },
  card_no:      { label: 'Card number',     mask: 'partial' },
  card_number:  { label: 'Card number',     mask: 'partial' },
  pan:          { label: 'Card PAN',        mask: 'partial' },
  password:     { label: 'Password hash',   mask: 'full' },
  password_hash:{ label: 'Password hash',   mask: 'full' },
  full_name:    { label: 'Full name',       mask: 'partial' },
  birth_date:   { label: 'Date of birth',   mask: 'full' },
  address:      { label: 'Postal address',  mask: 'partial' },
};

// Scan SQL for catalog columns. Returns array of {col,label,mask}.
function qhDetectPII(sql) {
  const clean = qhStripComments(sql).toLowerCase();
  const found = [];
  const seen = new Set();
  for (const col of Object.keys(QH_PII_CATALOG)) {
    const re = new RegExp('(^|[^a-z0-9_])' + col + '([^a-z0-9_]|$)');
    if (re.test(clean) && !seen.has(col)) {
      seen.add(col);
      found.push({ col, ...QH_PII_CATALOG[col] });
    }
  }
  // SELECT * implies all columns -> warn that PII may be present
  const star = /select\s+\*/.test(clean);
  return { columns: found, star };
}

// ---------- Postgres identifier quoting ----------
// Words an engine will not take as a bare identifier. A column or table that
// happens to be called `user`, `order` or `group` has to be quoted like any odd
// name. Unquoted, `order` is a syntax error, and `user` is worse: PostgreSQL and
// SQL Server both read it as the current login, so `SELECT user FROM t` returns
// the login's name on every row instead of the column.
// Sources: PostgreSQL's key-word table (both "reserved" kinds), Trino's reserved
// words (Athena's SQL engine), and Transact-SQL's reserved keywords. ClickHouse
// and MySQL reserve less, but quoting there is exact and harmless, so they take
// the PostgreSQL list plus their own clause words. Oracle has no list on purpose:
// it folds to UPPER case, so quoting a lower-case word would change which column
// it names.
const QH_RESERVED_PG = ('ALL ANALYSE ANALYZE AND ANY ARRAY AS ASC ASYMMETRIC AUTHORIZATION BINARY BOTH CASE CAST ' +
  'CHECK COLLATE COLLATION COLUMN CONCURRENTLY CONSTRAINT CREATE CROSS CURRENT_CATALOG CURRENT_DATE ' +
  'CURRENT_ROLE CURRENT_SCHEMA CURRENT_TIME CURRENT_TIMESTAMP CURRENT_USER DEFAULT DEFERRABLE DESC DISTINCT ' +
  'DO ELSE END EXCEPT FALSE FETCH FOR FOREIGN FREEZE FROM FULL GRANT GROUP HAVING ILIKE IN INITIALLY INNER ' +
  'INTERSECT INTO IS ISNULL JOIN LATERAL LEADING LEFT LIKE LIMIT LOCALTIME LOCALTIMESTAMP NATURAL NOT ' +
  'NOTNULL NULL OFFSET ON ONLY OR ORDER OUTER OVERLAPS PLACING PRIMARY REFERENCES RETURNING RIGHT SELECT ' +
  'SESSION_USER SIMILAR SOME SYMMETRIC SYSTEM_USER TABLE TABLESAMPLE THEN TO TRAILING TRUE UNION UNIQUE ' +
  'USER USING VARIADIC VERBOSE WHEN WHERE WINDOW WITH').split(' ');
const QH_RESERVED_TRINO = ('ALTER AND AS BETWEEN BY CASE CAST CONSTRAINT CREATE CROSS CUBE CURRENT_CATALOG ' +
  'CURRENT_DATE CURRENT_PATH CURRENT_ROLE CURRENT_SCHEMA CURRENT_TIME CURRENT_TIMESTAMP CURRENT_USER ' +
  'DEALLOCATE DELETE DESCRIBE DISTINCT DROP ELSE END ESCAPE EXCEPT EXECUTE EXISTS EXTRACT FALSE FOR FROM FULL ' +
  'GROUP GROUPING HAVING IN INNER INSERT INTERSECT INTO IS JOIN JSON_ARRAY JSON_EXISTS JSON_OBJECT JSON_QUERY ' +
  'JSON_TABLE JSON_VALUE LEFT LIKE LISTAGG LOCALTIME LOCALTIMESTAMP NATURAL NORMALIZE NOT NULL ON OR ORDER ' +
  'OUTER PREPARE RECURSIVE RIGHT ROLLUP SELECT SKIP TABLE THEN TRIM TRUE UESCAPE UNION UNNEST USING VALUES ' +
  'WHEN WHERE WITH').split(' ');
const QH_RESERVED_TSQL = ('ADD ALL ALTER AND ANY AS ASC AUTHORIZATION BACKUP BEGIN BETWEEN BREAK BROWSE BULK BY ' +
  'CASCADE CASE CHECK CHECKPOINT CLOSE CLUSTERED COALESCE COLLATE COLUMN COMMIT COMPUTE CONSTRAINT CONTAINS ' +
  'CONTAINSTABLE CONTINUE CONVERT CREATE CROSS CURRENT CURRENT_DATE CURRENT_TIME CURRENT_TIMESTAMP CURRENT_USER ' +
  'CURSOR DATABASE DBCC DEALLOCATE DECLARE DEFAULT DELETE DENY DESC DISK DISTINCT DISTRIBUTED DOUBLE DROP DUMP ' +
  'ELSE END ERRLVL ESCAPE EXCEPT EXEC EXECUTE EXISTS EXIT EXTERNAL FETCH FILE FILLFACTOR FOR FOREIGN FREETEXT ' +
  'FREETEXTTABLE FROM FULL FUNCTION GOTO GRANT GROUP HAVING HOLDLOCK IDENTITY IDENTITY_INSERT IDENTITYCOL IF IN ' +
  'INDEX INNER INSERT INTERSECT INTO IS JOIN KEY KILL LEFT LIKE LINENO LOAD MERGE NATIONAL NOCHECK NONCLUSTERED ' +
  'NOT NULL NULLIF OF OFF OFFSETS ON OPEN OPENDATASOURCE OPENQUERY OPENROWSET OPENXML OPTION OR ORDER OUTER ' +
  'OVER PERCENT PIVOT PLAN PRECISION PRIMARY PRINT PROC PROCEDURE PUBLIC RAISERROR READ READTEXT RECONFIGURE ' +
  'REFERENCES REPLICATION RESTORE RESTRICT RETURN REVERT REVOKE RIGHT ROLLBACK ROWCOUNT ROWGUIDCOL RULE SAVE ' +
  'SCHEMA SECURITYAUDIT SELECT SEMANTICKEYPHRASETABLE SEMANTICSIMILARITYDETAILSTABLE SEMANTICSIMILARITYTABLE ' +
  'SESSION_USER SET SETUSER SHUTDOWN SOME STATISTICS SYSTEM_USER TABLE TABLESAMPLE TEXTSIZE THEN TO TOP TRAN ' +
  'TRANSACTION TRIGGER TRUNCATE TRY_CONVERT TSEQUAL UNION UNIQUE UNPIVOT UPDATE UPDATETEXT USE USER VALUES ' +
  'VARYING VIEW WAITFOR WHEN WHERE WHILE WITH WITHIN WRITETEXT').split(' ');
const QH_RESERVED_CLAUSES = ('ARRAY ASOF BETWEEN BY DATABASE DELETE DESCRIBE DROP EXISTS FINAL FORMAT GLOBAL ' +
  'INDEX INSERT INTERVAL KEY PREWHERE SAMPLE SET SETTINGS SHOW TOP UPDATE VALUES').split(' ');
const QH_RESERVED = {
  postgres: new Set(QH_RESERVED_PG),
  athena: new Set(QH_RESERVED_TRINO),
  mssql: new Set(QH_RESERVED_TSQL),
  clickhouse: new Set([...QH_RESERVED_PG, ...QH_RESERVED_CLAUSES]),
  mysql: new Set([...QH_RESERVED_PG, ...QH_RESERVED_CLAUSES]),
};
// An engine this file does not know is treated as PostgreSQL, as
// qhQuoteIdentFor already does.
function qhIsReservedWord(name, engineId) {
  const set = QH_RESERVED[engineId] || (QH_ENGINES[engineId] ? null : QH_RESERVED.postgres);
  return !!set && set.has(String(name).toUpperCase());
}

// Unquoted identifiers fold to lower-case in PG; anything with an uppercase
// letter, special char, leading digit, or that isn't a plain [a-z_][a-z0-9_]*
// must be double-quoted to round-trip, and so must a reserved word.
// Applied on autocomplete + drag insert.
function qhQuoteIdent(name) {
  const s = String(name);
  if (/^[a-z_][a-z0-9_]*$/.test(s) && !qhIsReservedWord(s, 'postgres')) return s;
  return '"' + s.replace(/"/g, '""') + '"';
}
function qhQuoteList(arr) { return (arr || []).map(qhQuoteIdent).join(', '); }

// ---------- Engine abstraction (Postgres today; MSSQL / Oracle / MySQL ready) ----------
// UI reads everything engine-specific from here so adding an engine is data-only:
// identifier quoting, the version badge, and the system-catalog / roles trees.
// `routines: true` marks an engine whose catalog scan lists functions and
// procedures (engines.py `routines_sql`). Only PostgreSQL and SQL Server have
// one. The tree draws no routine folders for any other engine.
//
// `system` (group label -> names) feeds the System catalog node of the tree
// and the typing list (qhSystemObjectNames). These are the system views that
// a DBA queries most (Devart A8, 2026-12-11). A name with a qualifier is
// written in full (`sys.objects`, `information_schema.tables`). A PostgreSQL
// pg_* name is written bare: pg_catalog is always on the search_path.
// `systemFunctions` names the entries that need `()`: the typing list offers
// them as functions and inserts `name(`.
const QH_ENGINES = {
  postgres: { label: 'PostgreSQL', badge: 'PG', q: ['"', '"'], foldsLower: true, routines: true, rolesLabel: 'Roles & users', catalogLabel: 'System catalog',
    system: {
      // pg_stat_io needs PostgreSQL 16 or later.
      'Statistics views': ['pg_stat_activity', 'pg_stat_database', 'pg_stat_user_tables', 'pg_stat_user_indexes', 'pg_statio_user_tables',
        'pg_stat_replication', 'pg_stat_wal_receiver', 'pg_stat_bgwriter', 'pg_stat_io', 'pg_stat_progress_vacuum', 'pg_stat_progress_create_index'],
      'System views': ['pg_locks', 'pg_settings', 'pg_roles', 'pg_tables', 'pg_views', 'pg_matviews', 'pg_indexes', 'pg_sequences',
        'pg_available_extensions', 'pg_prepared_xacts', 'pg_replication_slots'],
      'Catalogs': ['pg_class', 'pg_namespace', 'pg_database', 'pg_index', 'pg_attribute', 'pg_constraint', 'pg_proc', 'pg_extension',
        'pg_publication', 'pg_subscription'],
      // An extension view: it exists only when the pg_stat_statements extension
      // is installed, and it lives in the schema of the extension, not in
      // pg_catalog. QH_PG_EXTENSION_GROUP keeps the pg_catalog qualifier off it.
      'Extension views': ['pg_stat_statements'],
      'information_schema': ['information_schema.tables', 'information_schema.columns', 'information_schema.views', 'information_schema.routines',
        'information_schema.schemata', 'information_schema.table_constraints', 'information_schema.key_column_usage',
        'information_schema.referential_constraints', 'information_schema.table_privileges', 'information_schema.role_table_grants'] } },
  mssql: { label: 'SQL Server', badge: 'MSSQL', q: ['[', ']'], foldsLower: false, routines: true, rolesLabel:'Logins & users', catalogLabel: 'System catalog',
    system: {
      'Dynamic mgmt views': ['sys.dm_exec_sessions', 'sys.dm_exec_requests', 'sys.dm_exec_connections', 'sys.dm_exec_query_stats',
        'sys.dm_tran_locks', 'sys.dm_os_wait_stats', 'sys.dm_db_index_usage_stats', 'sys.dm_db_partition_stats'],
      'Dynamic mgmt functions': ['sys.dm_exec_sql_text', 'sys.dm_db_index_physical_stats'],
      'Catalog views': ['sys.objects', 'sys.tables', 'sys.views', 'sys.columns', 'sys.indexes', 'sys.index_columns', 'sys.schemas', 'sys.types',
        'sys.procedures', 'sys.sql_modules', 'sys.foreign_keys', 'sys.foreign_key_columns', 'sys.partitions', 'sys.allocation_units',
        'sys.databases', 'sys.master_files', 'sys.configurations'],
      'Security views': ['sys.database_principals', 'sys.server_principals', 'sys.database_permissions'],
      'INFORMATION_SCHEMA': ['INFORMATION_SCHEMA.TABLES', 'INFORMATION_SCHEMA.COLUMNS', 'INFORMATION_SCHEMA.VIEWS', 'INFORMATION_SCHEMA.ROUTINES',
        'INFORMATION_SCHEMA.TABLE_CONSTRAINTS', 'INFORMATION_SCHEMA.KEY_COLUMN_USAGE', 'INFORMATION_SCHEMA.TABLE_PRIVILEGES'] },
    systemFunctions: ['sys.dm_exec_sql_text', 'sys.dm_db_index_physical_stats'] },
  oracle: { label: 'Oracle', badge: 'ORA', q: ['"', '"'], foldsLower: false, rolesLabel: 'Users & roles', catalogLabel: 'Data dictionary',
    system: { 'Dynamic views': ['V$SESSION', 'V$SQL', 'V$LOCK'], 'Dictionary': ['ALL_TABLES', 'ALL_TAB_COLUMNS', 'DBA_USERS', 'DBA_ROLES'] } },
  mysql: { label: 'MySQL', badge: 'MYSQL', q: ['`', '`'], foldsLower: false, rolesLabel: 'Users & grants', catalogLabel: 'System schema',
    system: { 'performance_schema': ['threads', 'events_statements_current'], 'information_schema': ['TABLES', 'COLUMNS', 'USER_PRIVILEGES'], 'mysql': ['user', 'db', 'tables_priv'] } },
  // The server allows `system.*` and `information_schema` on ClickHouse: the
  // ClickHouse engine in engines.py has an empty `blocked_schemas` (operator
  // decision 2026-09-26). So the tree and the typing list offer them. Note:
  // system.query_log and system.processes show the SQL of other sessions.
  clickhouse: { label: 'ClickHouse', badge: 'CH', q: ['`', '`'], foldsLower: false, rolesLabel: 'Users & roles', catalogLabel: 'System tables', readOnly: true,
    // A super-admin may write here (PR 546), so the write lint rules run.
    superWrites: true,
    system: {
      'Tables and parts': ['system.databases', 'system.tables', 'system.columns', 'system.parts', 'system.parts_columns', 'system.detached_parts',
        'system.data_skipping_indices', 'system.dictionaries', 'system.disks'],
      'Activity': ['system.processes', 'system.query_log', 'system.merges', 'system.mutations', 'system.replicas', 'system.clusters'],
      'Server state': ['system.settings', 'system.metrics', 'system.events', 'system.asynchronous_metrics', 'system.functions',
        'system.users', 'system.grants'],
      'information_schema': ['information_schema.tables', 'information_schema.columns', 'information_schema.schemata'] } },
  // An S3 archive read through Athena (Trino SQL: double quotes, unquoted names
  // fold to lower case). No system node for the same reason as ClickHouse:
  // `information_schema` is refused on this engine. Access is the IAM role the
  // gateway assumes; there are no database users.
  athena: { label: 'Amazon Athena', badge: 'ATHENA', q: ['"', '"'], foldsLower: true, rolesLabel: 'IAM roles', catalogLabel: null, readOnly: true,
    system: {} },
  couchbase: { label: 'Couchbase', badge: 'CB', q: ['`', '`'], foldsLower: false, rolesLabel: 'Users & roles', catalogLabel: 'System keyspaces',
    system: { 'system': ['system:keyspaces', 'system:indexes', 'system:datastores', 'system:dual'] } },
};
// Environment tags (PROD / STG / TEST) in the connection LIST, the omnibox
// suggestions and the request-access picker.
//
// 2026-10-24: ON again. The operator asked for an env chip on every connection,
// the way the portal design draws it: the chip and the cloud logo are how a
// person tells two servers apart before they open one. It was OFF before this,
// because the fleet is prod-first and the badge sat on almost every row. Every
// list chip is still gated by this flag, so the old behaviour is one edit away
// (set it to false).
//
// A flag rather than deleted code: "keep it hidden in case we need it later"
// was the explicit ask, and a flag is the version of that which cannot rot.
const QH_SHOW_ENV_TAGS = true;

// The short word on an env chip. One rule, read by every chip (tree, strip,
// picker, dialog), so two places never print the same environment two ways.
// PROD, STG and TEST are the only upper-case chip words. An environment this
// does not know keeps its own word, and the chip CSS sets it in sentence case.
function qhEnvChipWord(env) {
  const e = String(env == null ? '' : env).trim().toLowerCase();
  if (e === 'production' || e === 'prod') return 'PROD';
  if (e === 'staging' || e === 'stage' || e === 'stg') return 'STG';
  if (e === 'test' || e === 'testing') return 'TEST';
  return e ? String(env).trim() : '';
}

// Only engines the product can execute or hold a spec for. `oracle`, `mysql` and
// `couchbase` were dropped 2026-08-15: no engine spec exists for them, so no
// connection could ever render one — they were vendor trademarks shipped to
// advertise capability the product does not have (CODE_TO_DESIGN_BRIEF
// 2026-07-30). `clickhouse` stays: it executes, read-only (2026-09-23 (d)).
const QH_ENGINE_LOGO = { postgres: '/brand/engines/postgres.svg', mssql: '/brand/engines/mssql.svg', clickhouse: '/brand/engines/clickhouse.svg', athena: '/brand/engines/athena.svg' };
// An engine with no logo file gets a plain grey cylinder, inline so it needs no asset. Not the Postgres logo: in the tree
// the logo is the only thing that says what engine a connection is, and an
// archive drawn as Postgres invites Postgres SQL.
const QH_ENGINE_LOGO_GENERIC = 'data:image/svg+xml,' + encodeURIComponent(
  '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="#8b93a1" stroke-width="1.8" stroke-linecap="round">' +
  '<ellipse cx="12" cy="5.5" rx="7.5" ry="3"/><path d="M4.5 5.5v13c0 1.66 3.36 3 7.5 3s7.5-1.34 7.5-3v-13"/>' +
  '<path d="M4.5 12c0 1.66 3.36 3 7.5 3s7.5-1.34 7.5-3"/></svg>');
// `window.__resources` only exists in the standalone/offline export, where the
// bundler has inlined each logo and swapped the path for a blob URL (see the
// ext-resource-dependency metas in QueryHub.html).
// The paths above are root-absolute because the served app mounts its assets at
// the site root. The design prototype is opened from a subpath, so there the
// leading slash is dropped and the file resolves relative to the page.
function qhEngineLogo(conn) {
  const id = qhEngineId(conn && conn.engine);
  if (!QH_ENGINE_LOGO[id]) return QH_ENGINE_LOGO_GENERIC;
  const r = window.__resources;
  if (r && r['engine_' + id]) return r['engine_' + id];
  const p = QH_ENGINE_LOGO[id];
  return (window.QH_MOCK && p.charAt(0) === '/') ? p.slice(1) : p;
}
function qhEngineId(engineStr) {
  const s = String(engineStr || '').toLowerCase();
  if (s.includes('sql server') || s.includes('mssql')) return 'mssql';
  if (s.includes('oracle')) return 'oracle';
  if (s.includes('mysql') || s.includes('maria')) return 'mysql';
  if (s.includes('clickhouse')) return 'clickhouse';
  if (s.includes('athena')) return 'athena';
  if (s.includes('couchbase')) return 'couchbase';
  return 'postgres';
}
function qhEngine(conn) { return QH_ENGINES[qhEngineId(conn && conn.engine)] || QH_ENGINES.postgres; }
// The PostgreSQL group whose views live in the schema of their extension.
const QH_PG_EXTENSION_GROUP = 'Extension views';
// The system objects of an engine for the typing list (editorSchema
// `systemTables`), with their qualifier. A bare PostgreSQL pg_* name gets
// `pg_catalog.`, so `pg_catalog.` lists it. The editor still inserts it bare.
// A name with a qualifier keeps it. An unknown engine gives an empty list.
function qhSystemObjectNames(engineId) {
  const e = QH_ENGINES[engineId];
  if (!e || !e.system) return [];
  const out = [];
  Object.entries(e.system).forEach(([grp, list]) => (list || []).forEach((n) => {
    const s = String(n);
    const pgCatalog = engineId === 'postgres' && grp !== QH_PG_EXTENSION_GROUP && s.indexOf('.') < 0;
    out.push(pgCatalog ? 'pg_catalog.' + s : s);
  }));
  return [...new Set(out)];
}
// 2026-11-20 · Default schema of a tab. The server takes it for PostgreSQL
// only, and only as one plain identifier. The test reads the engine string
// itself: qhEngineId falls back to postgres for an engine it does not know.
const QH_SCHEMA_NAME_RE = /^[A-Za-z_][A-Za-z0-9_$]*$/;
function qhIsPostgresConn(conn) { return !!conn && /postgres/i.test(String(conn.engine || '')); }
function qhIsSchemaName(s) { return typeof s === 'string' && s.length <= 63 && QH_SCHEMA_NAME_RE.test(s); }
// The schemas the menu offers: the plain names only, because the server
// refuses any other name.
function qhSchemaChoices(schemas) { return (schemas || []).filter(qhIsSchemaName); }
// The default schema that a submit sends for this tab, or null.
function qhTabDefaultSchema(conn, schema) {
  return qhIsPostgresConn(conn) && qhIsSchemaName(schema) ? schema : null;
}
// A read-only engine has no read/write or schema credential at all (engines.py
// `read_only`: ClickHouse and Athena accept SELECT and WITH only). Asking for a
// higher tier there asks for a thing that does not exist.
function qhEngineReadOnly(conn) { return !!qhEngine(conn).readOnly; }
function qhEngineBadge(conn) { const v = (String(conn && conn.engine || '').match(/\d+/) || [''])[0]; return qhEngine(conn).badge + v; }
// ---------- Where a target lives: connection tags ----------
// One tag bag per CONNECTION — a server, or a managed instance. Its databases
// INHERIT it: a database has no location of its own, and a second copy of the
// value on every database is only a way for the two to disagree later.
// Three keys are reserved (`provider`, `service`, `account`); everything else is
// a free key:value pair a DBA-admin invents on the connection form. This map is
// what the UI can DRAW, not what may exist — the server owns the vocabulary, and
// an unknown provider degrades to plain text rather than to nothing.
const QH_PROVIDERS = {
  aws:    { label: 'AWS',          logo: '/brand/providers/aws.svg',    logoDark: '/brand/providers/aws-dark.svg', services: ['RDS', 'Aurora', 'EC2'] },
  huawei: { label: 'Huawei Cloud', logo: '/brand/providers/huawei.svg', services: ['RDS', 'ECS', 'GaussDB'] },
  onprem: { label: 'On-prem',      logo: '/brand/providers/onprem.svg', services: ['Bare metal', 'VM'] },
};
const QH_TAG_KEYS = [
  { key: 'provider', label: 'Cloud provider',    hint: 'Who runs the machine' },
  { key: 'service',  label: 'Service',           hint: 'A managed instance, or a VM someone patches' },
  { key: 'account',  label: 'Account / project', hint: 'Which cloud account it is billed to' },
];
const QH_TAG_RESERVED = QH_TAG_KEYS.map(t => t.key);
// Same blob-URL indirection as the engine logos — see qhEngineLogo. A provider
// whose mark is dark ink (the AWS wordmark is navy) ships a dark-theme variant:
// read live off <html data-theme> like qhBrand does, so a theme switch repaints
// it on the next render instead of leaving an invisible logo behind.
function qhProviderLogo(id) {
  const p = QH_PROVIDERS[id];
  if (!p) return '';
  const dark = typeof document !== 'undefined' && document.documentElement.getAttribute('data-theme') === 'dark';
  const key = dark && p.logoDark ? id + '_dark' : id;
  const path = dark && p.logoDark ? p.logoDark : p.logo;
  const r = window.__resources;
  if (r && r['prov_' + key]) return r['prov_' + key];
  return (window.QH_MOCK && path.charAt(0) === '/') ? path.slice(1) : path;
}
function qhTags(conn) { return (conn && conn.tags) || {}; }
function qhProvider(conn) { return QH_PROVIDERS[qhTags(conn).provider] || null; }
// 'AWS · RDS' — the short form that fits a table cell or a group header.
function qhHosting(conn) {
  const t = qhTags(conn), p = QH_PROVIDERS[t.provider];
  if (!p) return '';
  return p.label + (t.service ? ' · ' + t.service : '');
}
// The endpoint hover on a connection name, plus the account it lives in when
// the registry knows. One line, not a column: an account id is looked up when
// somebody is already asking "which one of these is this", and a fleet-wide
// column of twelve-digit numbers is twelve digits of noise on every other row.
//
// `account` only reaches an admin (the developer payload withholds it), so for
// everyone else this is the endpoint line it always was.
function qhEndpointHover(conn) {
  if (!conn || !conn.host) return undefined;
  const lines = [conn.host + (conn.port ? ':' + conn.port : '')
    + (conn.defaultDatabase ? '/' + conn.defaultDatabase : '')];
  const acct = qhTags(conn).account;
  if (acct) lines.push('account ' + acct);
  return lines.join('\n');
}
// Everything the tags say, in one string. The developer-side placement is the
// hover, so this has to be complete on its own — nothing else carries it.
function qhHostingFull(conn) {
  const t = qhTags(conn), parts = [];
  const h = qhHosting(conn);
  if (h) parts.push(h);
  if (t.account) parts.push('account ' + t.account);
  qhCustomTags(conn).forEach(([k, v]) => parts.push(k + ' ' + v));
  return parts.join(' · ');
}
function qhCustomTags(conn) {
  const t = qhTags(conn);
  return Object.keys(t).filter(k => QH_TAG_RESERVED.indexOf(k) < 0 && t[k] != null && t[k] !== '')
    .sort().map(k => [k, String(t[k])]);
}
// `provider:aws service:rds` in the sidebar search. Bare words stay a name
// search, so a token can only ever NARROW what the tree already shows.
function qhParseTagQuery(q) {
  const filters = [], words = [];
  String(q || '').trim().split(/\s+/).forEach(w => {
    const m = w.match(/^([a-z][a-z0-9_.-]*):(.*)$/i);
    if (m) filters.push({ k: m[1].toLowerCase(), v: m[2].toLowerCase() });
    else if (w) words.push(w);
  });
  return { text: words.join(' '), filters };
}
// A filter with no value (`provider:`) asks whether the key is set at all.
// Unknown keys fall back to the connection's own fields, so `env:staging` and
// `engine:sql` work without anyone having to tag them.
const QH_TAG_CONN_FIELDS = ['env', 'engine', 'host', 'name'];
function qhTagMatch(conn, filters) {
  if (!filters || !filters.length) return true;
  const t = qhTags(conn);
  return filters.every(f => {
    let val = t[f.k];
    if (f.k === 'provider') { const p = QH_PROVIDERS[t.provider]; val = p ? t.provider + ' ' + p.label : t.provider; }
    if ((val == null || val === '') && QH_TAG_CONN_FIELDS.indexOf(f.k) >= 0) val = conn && conn[f.k];
    if (val == null || val === '') return false;
    return f.v === '' || String(val).toLowerCase().includes(f.v);
  });
}
// The tag vocabulary the fleet actually carries — what the search box can
// complete. Derived from the connections in hand, so a key or value appears in
// the picker only while some target still has it.
function qhTagVocab(conns) {
  const values = {};
  const add = (k, v) => { if (v == null || v === '') return; (values[k] = values[k] || {})[String(v)] = 1; };
  (conns || []).forEach(c => {
    const t = qhTags(c);
    Object.keys(t).forEach(k => add(k, t[k]));
    QH_TAG_CONN_FIELDS.forEach(f => { if (f !== 'name') add(f, c[f]); });
  });
  const keys = QH_TAG_KEYS.map(t => t.key);
  Object.keys(values).sort().forEach(k => { if (keys.indexOf(k) < 0) keys.push(k); });
  const out = {};
  Object.keys(values).forEach(k => { out[k] = Object.keys(values[k]).sort(); });
  return { keys, values: out };
}
// Completions for the word being typed: keys while there is no colon, values
// after it. A filter syntax nobody can discover is a filter syntax nobody uses,
// and the place to say it is the moment someone types the first three letters.
function qhTokenSuggest(q, vocab) {
  const s = String(q || '');
  const cur = s.split(/\s+/).pop() || '';
  if (!cur) return [];
  const ci = cur.indexOf(':');
  const out = [];
  if (ci < 0) {
    const lc = cur.toLowerCase();
    (vocab.keys || []).forEach(k => {
      if (k.indexOf(lc) === 0 && k !== lc) out.push({ key: k, value: null, insert: k + ':', label: k + ':' });
    });
  } else {
    const k = cur.slice(0, ci).toLowerCase(), frag = cur.slice(ci + 1).toLowerCase();
    ((vocab.values || {})[k] || []).forEach(v => {
      if (v.toLowerCase().indexOf(frag) >= 0 && v.toLowerCase() !== frag) out.push({ key: k, value: v, insert: k + ':' + v + ' ', label: k + ':' + v });
    });
  }
  return out.slice(0, 6);
}
// Replace the word being typed with the completion, leaving the rest alone —
// `provider:aws use|` must not lose the token that is already there.
function qhApplyToken(q, insert) {
  const s = String(q || '');
  const m = s.match(/[^\s]*$/);
  return s.slice(0, s.length - (m ? m[0].length : 0)) + insert;
}

// One group per provider+service actually present in the fleet. Untagged
// targets get their own group rather than disappearing: an unlabelled server is
// a gap in the registry, and hiding it is how it stays one.
function qhProviderGroups(conns) {
  const map = new Map();
  (conns || []).forEach(c => {
    const t = qhTags(c);
    const pid = QH_PROVIDERS[t.provider] ? t.provider : '';
    const svc = pid ? (t.service || '') : '';
    const key = pid + '|' + svc;
    if (!map.has(key)) map.set(key, { key, providerId: pid, service: svc, label: pid ? qhHosting(c) : 'Untagged', conns: [] });
    map.get(key).conns.push(c);
  });
  return Array.from(map.values()).sort((a, b) => (a.providerId ? 0 : 1) - (b.providerId ? 0 : 1) || a.label.localeCompare(b.label));
}

function qhQuoteIdentFor(name, engineId) {
  const e = QH_ENGINES[engineId] || QH_ENGINES.postgres;
  const s = String(name);
  const plain = e.foldsLower ? /^[a-z_][a-z0-9_]*$/ : /^[A-Za-z_][A-Za-z0-9_]*$/;
  if (plain.test(s) && !qhIsReservedWord(s, engineId)) return s;
  const [o, c] = e.q;
  return o + s.split(c).join(c + c) + c;
}
// Server-level login roles / users — super-admin only. Real rows come from the
// engine catalog (pg_roles / sys.server_principals / DBA_USERS).
function qhServerRoles(connId) {
  return [
    { name: 'app_service', kind: 'role', login: true, sup: false, note: 'application' },
    { name: 'readonly', kind: 'group', login: false, sup: false, note: 'group' },
    { name: 'analyst_ro', kind: 'group', login: false, sup: false, note: 'group' },
    { name: 'dba.admin', kind: 'user', login: true, sup: true, note: 'DBA' },
    { name: 'dba.ops', kind: 'user', login: true, sup: true, note: 'DBA' },
    { name: 'dev.sample', kind: 'user', login: true, sup: false, note: 'developer' },
    { name: 'replication', kind: 'role', login: true, sup: false, note: 'system' },
  ];
}

// Deterministic approximate row count per table (mock — real value comes from
// the schema-catalog snapshot / pg_class.reltuples on the backend).
function qhApproxRows(name) {
  let h = 0; const s = String(name);
  for (let i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) >>> 0;
  if (/audit_log|log|event|delivery|transaction|block/.test(s)) return 200000 + (h % 4200000);
  const buckets = [8, 42, 320, 2600, 18000, 140000, 920000];
  const base = buckets[h % buckets.length];
  return base + (h % Math.max(1, Math.floor(base * 0.5)));
}
function qhFmtRows(n) { return n >= 1e6 ? (n / 1e6).toFixed(1).replace(/\.0$/, '') + 'M' : n >= 1e3 ? (n / 1e3).toFixed(n >= 1e4 ? 0 : 1).replace(/\.0$/, '') + 'k' : String(n); }

// ---------- Risk hints (static safety analysis for pre-flight) ----------
// True when one statement has UPDATE or DELETE and no WHERE of its own. Each
// statement is read alone (qhSplitStatements), and only a WHERE outside
// parentheses counts. So the WHERE of a subquery or of another statement does
// not hide the hint. Strings and quoted names are data: their words never count.
function qhWriteWithoutWhere(sql) {
  return qhSplitStatements(qhStripComments(String(sql || ''))).some((st) => {
    const text = st
      .replace(/'(?:[^']|'')*'?|"(?:[^"]|"")*"?|\[[^\]]*\]?|\$([A-Za-z_]*)\$[\s\S]*?(?:\$\1\$|$)/g, ' ')
      .toLowerCase();
    let depth = 0, write = false, where = false;
    const re = /[()]|[a-z_][a-z0-9_$]*/g;
    let m;
    while ((m = re.exec(text)) !== null) {
      const w = m[0];
      if (w === '(') depth += 1;
      else if (w === ')') depth = Math.max(0, depth - 1);
      else if (w === 'update' || w === 'delete') write = true;
      else if (w === 'where' && depth === 0) where = true;
    }
    return write && !where;
  });
}

function qhRiskHints(sql, cl) {
  const t = qhStripComments(sql || '').toLowerCase();
  const hints = [];
  if (!t.trim()) return hints;
  if (cl && cl.multi) hints.push({ level: 'high', text: cl.statements.length + ' statements in one request. Split them.' });
  if (qhWriteWithoutWhere(sql)) hints.push({ level: 'high', text: 'UPDATE or DELETE without WHERE changes every row.' });
  if (/where\s+1\s*=\s*1|\bor\s+1\s*=\s*1|\bor\s+true\b/.test(t)) hints.push({ level: 'high', text: 'The WHERE is always true (1=1 or OR TRUE).' });
  if (/\b(drop|truncate)\b/.test(t)) hints.push({ level: 'high', text: 'Destructive statement (DROP or TRUNCATE).' });
  if (/select\s+\*/.test(t)) hints.push({ level: 'med', text: 'SELECT * returns every column. It can include PII.' });
  if (/\bselect\b/.test(t) && !/\blimit\b/.test(t) && (!cl || cl.tier === 'RO')) hints.push({ level: 'med', text: 'No LIMIT. The result can be large.' });
  if (/\blike\s+'%/.test(t)) hints.push({ level: 'low', text: 'Leading-wildcard LIKE — cannot use an index' });
  if (!hints.length) hints.push({ level: 'low', text: 'No obvious risks detected' });
  return hints;
}

// ---------- Mock EXPLAIN plan ----------
function qhExplainPlan(sql, cl) {
  const t = qhStripComments(sql || '').toLowerCase();
  const table = (t.match(/from\s+([a-z0-9_.]+)/) || [])[1] || (t.match(/(?:update|into|table)\s+([a-z0-9_.]+)/) || [])[1] || 'table';
  const indexed = /\bwhere\b/.test(t);
  const scan = indexed ? 'Index Scan' : 'Seq Scan';
  const rows = indexed ? (1 + Math.floor(Math.random() * 400)) : (5000 + Math.floor(Math.random() * 90000));
  const cost = (rows * 0.011).toFixed(2);
  const nodes = [];
  // `n` adds the numbers of the graphic plan, in the server's names. The
  // costs of a parent include its children, as in a real plan.
  const scanCost = Number(cost);
  const n = (d, op, detail, extra) => nodes.push(Object.assign({ d, op, detail, startupCost: 0, planWidth: 64 }, extra));
  const scanNode = (d) => n(d, scan, 'on ' + table + ' (cost=0.00..' + cost + ' rows=' + rows + ')',
    { warn: scan === 'Seq Scan', relation: table, index: indexed ? table.replace(/.*\./, '') + '_pkey' : null, planRows: rows, totalCost: scanCost });
  const join = /\bjoin\b/.test(t);
  const sort = !join && /order\s+by/.test(t);
  const top = join ? scanCost + 12.5 + rows * 0.006 : sort ? scanCost * 1.4 + 3 : scanCost;
  if (/\blimit\b/.test(t)) n(0, 'Limit', '(cost=0.00..' + (top / 4).toFixed(2) + ')', { planRows: 100, totalCost: +(top / 4).toFixed(2) });
  const base = nodes.length;
  if (join) {
    n(base, 'Hash Join', '(cost=0.00..' + top.toFixed(2) + ' rows=' + rows + ')', { joinType: 'Inner', planRows: rows, totalCost: +top.toFixed(2) });
    scanNode(base + 1);
    n(base + 1, 'Hash', 'buckets=1024 batches=1', { planRows: 400, totalCost: 12.5, planWidth: 32 });
    n(base + 2, 'Seq Scan', 'on joined relation', { relation: 'joined_relation', planRows: 400, totalCost: 12.5, planWidth: 32 });
  } else {
    if (sort) n(base, 'Sort', 'sort method: quicksort', { planRows: rows, totalCost: +top.toFixed(2), startupCost: +top.toFixed(2) });
    scanNode(base + (sort ? 1 : 0));
  }
  qhPlanMockNumbers(nodes);
  return { nodes, planningMs: (Math.random() * 2 + 0.1).toFixed(2), rows, scan, table, totalCost: nodes.length ? nodes[0].totalCost : 0, truncated: false };
}

// The mock fills id, parent and costPct the way the server does: the own cost
// is the total cost minus the children's total cost, never below 0, as a
// percent of the root total cost.
function qhPlanMockNumbers(nodes) {
  const lastAt = [];
  nodes.forEach((node, i) => {
    node.id = i;
    node.parent = node.d > 0 && lastAt[node.d - 1] ? lastAt[node.d - 1].id : null;
    lastAt.length = node.d;
    lastAt[node.d] = node;
  });
  const rootTotal = nodes.length ? Number(nodes[0].totalCost) || 0 : 0;
  nodes.forEach(node => {
    const kids = nodes.filter(k => k.parent === node.id).reduce((s, k) => s + (Number(k.totalCost) || 0), 0);
    const own = Math.max(0, (Number(node.totalCost) || 0) - kids);
    node.costPct = rootTotal > 0 ? Math.round(Math.min(100, own * 100 / rootTotal) * 10) / 10 : 0;
  });
  return nodes;
}

// ---------- Graphic plan (2026-12-10) ----------
// The Plan tab shows the plan as a tree of boxes or as the old indented list.
// The choice stays in this browser, and syncs with the other UI preferences.
const QH_PLANVIEW_KEY = 'qh.planview.v1';
function qhPlanViewLoad() {
  try { return localStorage.getItem(QH_PLANVIEW_KEY) === 'list' ? 'list' : 'tree'; } catch (e) { return 'tree'; }
}

// The server sends the plan as a flat list in pre-order. Each node has `id` and
// `parent`. An older server sends only the depth `d`, so the parent is then the
// last earlier node one level up. A parent must come earlier in the list, so a
// bad id can never make a loop. Returns the roots as { node, kids }.
function qhPlanTree(nodes) {
  const roots = [];
  const byId = new Map();
  const lastAt = [];
  (Array.isArray(nodes) ? nodes : []).forEach(node => {
    if (!node || typeof node !== 'object') return;
    const item = { node, kids: [] };
    const d = Math.max(0, Math.floor(Number(node.d)) || 0);
    let parent = null;
    if (node.id != null) parent = node.parent != null ? (byId.get(node.parent) || null) : null;
    else if (d > 0) parent = lastAt[d - 1] || null;
    if (node.id != null && !byId.has(node.id)) byId.set(node.id, item);
    lastAt.length = d;
    lastAt[d] = item;
    (parent ? parent.kids : roots).push(item);
  });
  return roots;
}

// The own-cost share of a node, 0 to 100, or null when the server sent none.
function qhPlanCostPct(node) {
  if (!node || node.costPct == null || node.costPct === '') return null;
  const v = Number(node.costPct);
  return Number.isFinite(v) ? Math.min(100, Math.max(0, v)) : null;
}

// The colour step of the cost bar: high from 50 %, med from 20 %.
function qhPlanCostLevel(pct) {
  if (pct == null) return 'none';
  return pct >= 50 ? 'high' : pct >= 20 ? 'med' : 'low';
}

// The hover text of a plan box: every number the box has, one per line.
function qhPlanNodeTip(node) {
  if (!node) return '';
  const lines = [node.op || 'Plan step'];
  if (node.relation) lines.push('Table: ' + node.relation);
  if (node.index) lines.push('Index: ' + node.index);
  if (node.joinType) lines.push('Join type: ' + node.joinType);
  if (node.planRows != null) lines.push('Estimated rows: ' + Number(node.planRows).toLocaleString());
  if (node.planWidth != null) lines.push('Row width: ' + node.planWidth + ' bytes');
  if (node.startupCost != null && node.totalCost != null) lines.push('Cost: ' + node.startupCost + ' to ' + node.totalCost);
  const pct = qhPlanCostPct(node);
  if (pct != null) lines.push('Own cost: ' + pct + '% of the plan');
  if (node.warn) lines.push('A sequential scan over many rows.');
  if (node.planRows == null && node.detail) lines.push(node.detail);
  return lines.join('\n');
}

// ---------- Mock result builder ----------
function qhMaskValue(col, raw) {
  const c = QH_PII_CATALOG[col];
  if (!c) return raw;
  if (c.mask === 'full') return '••••••••';
  const s = String(raw);
  if (col === 'email') { const [a,b] = s.split('@'); return (a||'').slice(0,2) + '•••@' + (b||''); }
  return s.slice(0, 2) + '••••' + s.slice(-2);
}

// ---------- Result generation (paged, DataGrip-style) ----------
// Results can be huge (millions of rows). We never materialize the whole set:
// the result exposes total + a deterministic slice(offset, limit) so the UI
// pages through on demand. A real backend would stream/cursor these pages.
function qhLcg(seed) {
  let s = (seed * 2654435761) % 2147483647;
  if (s <= 0) s += 2147483646;
  return () => { s = (s * 16807) % 2147483647; return (s - 1) / 2147483646; };
}
const QH_COLGEN = {
  id: (r) => 80000 + Math.floor(r() * 900000),
  user_id: (r) => 80000 + Math.floor(r() * 900000),
  order_id: (r) => 500000 + Math.floor(r() * 900000),
  email: (r) => ['ayse','mehmet','can','elif','deniz','burak','zeynep','emre','sena','kaan'][Math.floor(r()*10)] + Math.floor(r()*9999) + '@example.com',
  amount: (r) => (r() * 5000).toFixed(2),
  balance: (r) => (r() * 250000).toFixed(2),
  status: (r) => ['active','pending','failed','done','cancelled'][Math.floor(r()*5)],
  created_at: (r) => '2026-0' + (1+Math.floor(r()*6)) + '-' + String(1+Math.floor(r()*28)).padStart(2,'0') + ' ' + String(Math.floor(r()*24)).padStart(2,'0') + ':' + String(Math.floor(r()*60)).padStart(2,'0'),
  last_seen_at: (r) => '2026-06-' + String(1+Math.floor(r()*28)).padStart(2,'0') + ' ' + String(Math.floor(r()*24)).padStart(2,'0') + ':' + String(Math.floor(r()*60)).padStart(2,'0'),
  day: (r, i) => '2026-05-' + String(1 + (i % 28)).padStart(2,'0'),
  signups: (r) => 200 + Math.floor(r()*400),
  verified: (r) => 100 + Math.floor(r()*300),
  first_trade: (r) => 40 + Math.floor(r()*120),
  tckn: () => '12345678901',
  iban: () => 'TR330006100519786457841326',
  phone: () => '+90 532 000 00 00',
  full_name: (r) => ['Jamie Lee','Chris Park','Alex Kim','Jordan Ray','Robin Fox','Sam Carter'][Math.floor(r()*6)],
  count: (r, i, tot) => tot || 0,
};
function qhColsFromSql(clean) {
  let cols = [];
  const sel = clean.match(/select\s+([\s\S]*?)\s+from/);
  if (sel && !sel[1].includes('*')) {
    cols = sel[1].split(',').map(c => c.trim().split(/\s+as\s+|\s+/).pop().split('.').pop().replace(/[()*]/g, '')).filter(Boolean).slice(0, 12);
  }
  if (cols.length === 0) cols = ['id', 'user_id', 'email', 'full_name', 'amount', 'status', 'created_at', 'last_seen_at'];
  return cols;
}
function qhResultTotal(clean) {
  const agg = /\b(count|sum|avg|min|max)\s*\(/.test(clean);
  const grouped = /group\s+by/.test(clean);
  if (agg && !grouped) return 1;
  const lim = clean.match(/\blimit\s+(\d+)/);
  if (lim) return parseInt(lim[1], 10);
  if (grouped) return 8 + Math.floor(Math.random() * 40);
  // unbounded scan → large, realistic row count
  return 120000 + Math.floor(Math.random() * 4800000);
}
function qhSliceRows(cols, offset, limit, total) {
  const rows = [];
  const end = Math.min(offset + limit, total);
  for (let i = offset; i < end; i++) {
    const row = {};
    cols.forEach((c, ci) => {
      const gen = QH_COLGEN[c] || (() => '—');
      row[c] = gen(qhLcg((i + 1) * 131 + ci * 7 + 1), i, total);
    });
    rows.push(row);
  }
  return rows;
}
// ---- a saved query or history row whose target is out of reach ------------
// `connectionState` on GET /saved and /history (CODE brief 2026-08-21 (b)):
// ok | no_access | retired | gone | none. Three of these used to be
// indistinguishable — two produced the same confident-looking alias and the
// third a bare row id that READ like one — so the tab resolved to nothing and
// said '—'. One rule here, read by the list row AND the tab, so the two cannot
// describe the same row differently.
// `can` is what the person can actually DO about it: ask for the grant back, or
// point the query somewhere else. In every case the SQL is kept — losing the
// query because its target went away would be the worse half of this bug.
const QH_CONN_STATE = {
  no_access: { word: 'no access', why: 'Your grant on this target is gone.', can: 'request' },
  retired: { word: 'retired', why: 'This target is retired.', can: 'repoint' },
  gone: { word: 'deleted', why: 'This target no longer exists.', can: 'repoint' },
  none: { word: 'no target', why: 'This query has no target.', can: 'repoint' },
  // Not one of the server's values: the fallback for a tab whose alias is simply
  // absent from the payload. It states the fact and does not invent the reason.
  unknown: { word: 'unavailable', why: 'This target is not in your list of targets.', can: 'request' },
};
function qhConnState(state) { return (state && state !== 'ok' && QH_CONN_STATE[state]) || null; }

function qhMockResult(sql, classify) {
  const clean = qhStripComments(sql).toLowerCase();
  if (classify.tier !== 'RO') {
    const n = (clean.includes('where')) ? (3 + Math.floor(Math.random()*40)) : 0;
    return { kind: 'affected', affected: n, tier: classify.tier,
      message: classify.tier === 'DDL' ? 'Statement executed.' : `${n} row(s) affected.` };
  }
  const cols = qhColsFromSql(clean);
  const total = qhResultTotal(clean);
  const res = { kind: 'table', cols, total };
  res.slice = (offset, limit) => qhSliceRows(cols, offset, limit, total);
  return res;
}

// What a result with no grid says (2026-10-21). The statement ran and sent back
// no result set, so the panel states that at its top left, where a grid would
// start. A big "0 row(s) affected." in the middle read as a result, and for a
// read it was the wrong verb: a SELECT affects nothing. The wording lives here,
// once. The server sends the count and the tier, and the old `message` is only
// a fallback for other clients.
function qhAffectedInfo(result) {
  const n = Number.isFinite(result && result.affected) ? result.affected : null;
  const tier = String((result && result.tier) || '').toUpperCase();
  if (n > 0) return { title: n + (n === 1 ? ' row' : ' rows') + ' affected', detail: 'The statement returned no result set.' };
  if (tier === 'DDL') return { title: 'Statement executed', detail: 'The statement returned no result set.' };
  if (tier === 'RW') return { title: 'No result', detail: n === 0 ? 'The statement ran. It affected 0 rows.' : 'The statement ran. The server reported no row count.' };
  return { title: 'No result', detail: 'The statement ran. It returned no rows.' };
}
// Which tab shows when a run finishes. A result with no grid has nothing to look
// at in Results, so Messages opens: it holds what the run said.
function qhTabAfterResult(res) { return res && res.kind === 'affected' ? 'messages' : 'results'; }

// Request status poll (ported from the IdP app). The delay before the next
// poll of one request:
//   - after a failed poll, 1.5 s doubled per failure in a row, at most 30 s;
//   - a request that waits for a DBA polls every 10 s after the first 15 s of
//     polling, or at once when the request is older than 60 s;
//   - otherwise 1.5 s.
// A hidden tab does not poll at all: the caller checks document.visibilityState.
const QH_POLL_FAST_MS = 1500;
const QH_POLL_SLOW_MS = 10000;
const QH_POLL_FAST_WINDOW_MS = 15000;
const QH_POLL_REQUEST_FAST_WINDOW_MS = 60000;
const QH_POLL_MAX_BACKOFF_MS = 30000;
function qhPollDelay(st, now) {
  const s = st || {};
  const t = now == null ? Date.now() : now;
  if (s.failures > 0) return Math.min(QH_POLL_FAST_MS * Math.pow(2, s.failures - 1), QH_POLL_MAX_BACKOFF_MS);
  if (s.status === 'pending') {
    const age = t - Date.parse(s.createdAt || '');
    if (t - (s.startedAt || t) >= QH_POLL_FAST_WINDOW_MS || age >= QH_POLL_REQUEST_FAST_WINDOW_MS) return QH_POLL_SLOW_MS;
  }
  return QH_POLL_FAST_MS;
}

// Whether the auto-approve form can offer "Reads and writes", and the reason when
// it cannot. `tiers` is the answer of GET /auto-approve-requests: ["RO"], or
// ["RO", "RW"] while the server switch `auto_approve_rw_requests` is on. A server
// that sends no list keeps the old behaviour: the choice is on offer. `held` is
// the tier the person holds on the database (RO, RW, DDL, or null when none is
// picked yet).
function qhAutoTierState(tiers, held) {
  const offered = !Array.isArray(tiers) || tiers.includes('RW');
  if (!offered) return { rwOk: false, reason: 'Auto-approve for writes is not available. You can ask for reads only.' };
  if (held && held !== 'RW' && held !== 'DDL') return { rwOk: false, reason: 'You hold read-only here, so only reads can be auto-approved.' };
  return { rwOk: true, reason: null };
}

// ---------- Theme (2026-10-24) ----------
// The theme lives on <html data-theme>, and qhProviderLogo reads it while a
// component renders. App used to set the attribute in an effect, which runs
// AFTER its children render, so the first paint after a switch (and the first
// paint of a dark session) still read the old value: the AWS mark, which is dark
// ink on a dark surface, stayed invisible until something else re-rendered.
// qhApplyTheme is the one writer, and App calls it in its render body, before
// any child reads the attribute. It only writes when the value changes.
function qhThemeFor(theme, osDark) {
  if (theme === 'dark') return 'dark';
  if (theme === 'light') return 'light';
  return osDark ? 'dark' : 'light';
}
function qhApplyTheme(theme) {
  if (typeof document === 'undefined' || !document.documentElement || !document.documentElement.setAttribute) return 'light';
  let osDark = false;
  try { osDark = !!(window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches); } catch (e) { osDark = false; }
  const th = qhThemeFor(theme, osDark);
  if (document.documentElement.getAttribute('data-theme') !== th) document.documentElement.setAttribute('data-theme', th);
  return th;
}

// ---------- Tier words in prose (2026-10-24) ----------
// The badge says RO, RW or DDL. A sentence says the word. The words match the
// portal: "Read/write" and "Schema change". `QH_TIER_BLURB` is the one short line
// under each tier choice in the request-access dialog.
const QH_TIER_PROSE = { RO: 'Read-only', RW: 'Read/write', DDL: 'Schema change' };
function qhTierProse(tier) {
  const t = String(tier == null ? '' : tier).toUpperCase();
  return QH_TIER_PROSE[t] || String(tier == null ? '' : tier);
}
// The one "can I run this?" chip of the action bar (2026-12-05). The query's
// tier and the person's grant used to be two badges, and nobody knew which was
// which. The chip says the query's tier in a word and whether the grant covers
// it. `exceeds` is the server's answer (tierExceedsGrant), never re-derived.
const QH_TIER_RUN_WORD = { RO: 'Read', RW: 'Write', DDL: 'Schema change' };
const QH_TIER_DOES = { RO: 'This query only reads data.', RW: 'This query changes data.', DDL: 'This query changes the schema.' };
function qhTierVerdict(queryTier, myTier, exceeds, where) {
  const q = String(queryTier == null ? '' : queryTier).toUpperCase();
  const m = String(myTier == null ? '' : myTier).toUpperCase();
  const word = QH_TIER_RUN_WORD[q] || q;
  const title = (QH_TIER_DOES[q] || '') + (m ? ' You have ' + qhTierProse(m) + (where ? ' on ' + where : '') + '.' : '');
  if (exceeds) {
    return { ok: false, text: word + ' · needs ' + q + ', you have ' + qhTierProse(m), short: 'Needs ' + q, title: title.trim() };
  }
  return { ok: true, text: word + ' · allowed', short: word, title: title.trim() };
}
const QH_TIER_BLURB = {
  RO: 'Runs SELECT statements. Nothing can change.',
  RW: 'Also changes rows with INSERT, UPDATE and DELETE.',
  DDL: 'Also changes the schema with CREATE, ALTER and DROP.',
};
// Why a tier choice is not on offer for this connection, or '' when it is. A
// read-only engine has one credential, so RW and DDL are locked there and the
// title says why. The server refuses the same ask; this only says it first.
function qhTierLockWhy(conn, tier) {
  const t = String(tier == null ? '' : tier).toUpperCase();
  if (!t || t === 'RO') return '';
  if (!conn || !qhEngineReadOnly(conn)) return '';
  return qhEngine(conn).label + ' is read-only in QueryHub. Only read-only access exists on it.';
}

// ---------- Auto-approve asks: one reading of both API shapes (2026-10-24) ----------
// GET /auto-approve-requests sends the caller's own asks as `status: 'pending'`
// with `createdAt`, `windowMinutes` and `days`, and no `windowLabel`. The admin
// list sends `status: 'submitted'` with `requestedAt` and `windowLabel`. The
// dialog read the admin names, so an ask already waiting never showed. These
// helpers read either shape, so the two cannot drift apart again.
function qhAskWaiting(r) {
  const s = String((r && r.status) || '').toLowerCase();
  return s === 'pending' || s === 'submitted';
}
function qhAskAt(r) { return (r && (r.createdAt || r.requestedAt)) || null; }
function qhAskWindowLabel(r) {
  if (!r) return '';
  if (r.windowLabel) return String(r.windowLabel);
  const days = Number(r.days);
  if (Number.isFinite(days) && days > 0) return days + (days === 1 ? ' day' : ' days');
  const m = Number(r.windowMinutes != null ? r.windowMinutes : r.minutes);
  if (!Number.isFinite(m) || m <= 0) return '';
  if (m % 1440 === 0) return (m / 1440) + (m === 1440 ? ' day' : ' days');
  if (m % 60 === 0) return (m / 60) + 'h';
  return m + ' min';
}
function qhAskFor(list, connId, dbId) {
  return (list || []).find(r => qhAskWaiting(r) && r.connectionId === connId
    && (r.databaseId || null) === (dbId || null)) || null;
}
// "Ends on 31 Oct 2026" for a window of `minutes` that starts now, in the
// browser's own calendar. It states no time zone, because it claims none. A
// window shorter than a day also says the clock time. The window really starts
// when a DBA grants it, so the dialog words this as "if a DBA grants it now".
const QH_END_MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
function qhAskWindowEnds(minutes, now) {
  const m = Number(minutes);
  if (!Number.isFinite(m) || m <= 0) return '';
  const start = now == null ? Date.now() : new Date(now).getTime();
  if (isNaN(start)) return '';
  const end = new Date(start + m * 60000);
  const day = end.getDate() + ' ' + QH_END_MONTHS[end.getMonth()] + ' ' + end.getFullYear();
  if (m >= 1440) return 'Ends on ' + day;
  const p = (n) => String(n).padStart(2, '0');
  return 'Ends on ' + day + ' at ' + p(end.getHours()) + ':' + p(end.getMinutes());
}

// ---------- Engine-aware helpers (multi-engine; added v4) ----------
// Whether RO queries auto-approve on this target. Server sends `autoApproveRO`
// per connection AND per database (db overrides conn); read it, never hardcode.
function qhAutoApproveRO(conn, db) {
  if (db && db.autoApproveRO != null) return !!db.autoApproveRO;
  return !!(conn && conn.autoApproveRO);
}
// Default schema/namespace per engine (SSMS dbo.Table, Postgres public.table, …).
function qhSchemaFor(conn, db) {
  if (db && db.schema) return db.schema;
  const eng = qhEngineId(conn && conn.engine);
  if (eng === 'mssql') return 'dbo';
  if (eng === 'oracle') return (db && db.name) || 'APP';
  // Athena has no schema level; the Glue database fills both (athena_exec.py).
  if (eng === 'mysql' || eng === 'clickhouse' || eng === 'athena') return (db && db.name) || 'default';
  if (eng === 'couchbase') return '_default';
  return 'public';
}
// The REAL schema of one table, from the catalog (`tableRefs`). qhSchemaFor
// above is only a per-engine guess; on this fleet it is wrong more often than
// right (most tables are not in public/dbo), which meant generated SQL pointed
// at a schema the table isn't in. Fall back to the guess only when the catalog
// has nothing to say — an unknown table, or an older payload.
function qhSchemaOf(conn, db, name) {
  const refs = db && db.tableRefs;
  if (refs) { for (let i = 0; i < refs.length; i++) if (refs[i].n === name) return refs[i].s; }
  return qhSchemaFor(conn, db);
}
// The ONE rule for "is this relation a table or a view", read by the tree and by
// fleet search so the two can never disagree about which branch a name sits on.
// Catalog refs now carry `k` (table | partitioned | view | matview). A payload
// without it — an older server, or this prototype's mock — falls back to the
// names `/schema` called views, which is why the prototype keeps working
// unchanged. Views STAY in the relation list: a view is queryable and
// autocomplete wants it; `k` only decides which branch it is drawn under.
// The tree node of a table or view name typed in the editor (2026-11-12,
// Devart G1): { schema, table, view }, or null when the database has no
// such relation or has two. `name` is `t`, `s.t`, or `db.s.t` of this db.
function qhTreeObject(c, db, sch, name) {
  if (!c || !db) return null;
  let parts = String(name || '').split('.').map(p => p.trim().replace(/^["`[]|["`\]]$/g, ''));
  if (parts.length === 3 && parts[0].toLowerCase() === String(db.name || db.id || '').toLowerCase()) parts = parts.slice(1);
  if (!parts.length || parts.length > 2 || parts.some(p => !p)) return null;
  const want = parts[parts.length - 1].toLowerCase(), wantS = parts.length === 2 ? parts[0].toLowerCase() : null;
  const refs = db.tableRefs || (db.tables || []).map(n => ({ s: qhSchemaFor(c, db), n }));
  const rel = qhSplitRelations(refs, sch ? sch.views : []);
  const schemaOf = (r) => r.s || (sch && sch.tables && sch.tables[r.n] && sch.tables[r.n].schema) || qhSchemaFor(c, db);
  const hits = [];
  [[rel.tables, false], [rel.views, true]].forEach(([list, view]) => list.forEach(r => {
    if (r.n.toLowerCase() === want && (!wantS || String(schemaOf(r)).toLowerCase() === wantS)) hits.push({ schema: schemaOf(r), table: r.n, view });
  }));
  return hits.length === 1 ? hits[0] : null;
}

function qhSplitRelations(refs, viewNames) {
  const vn = viewNames && viewNames.length ? new Set(viewNames) : null;
  const tables = [], views = [], seen = new Set();
  (refs || []).forEach(r => {
    const k = r.k || (vn && vn.has(r.n) ? 'view' : 'table');
    seen.add(r.n);
    // Only `view` and `matview` leave the Tables branch. Everything else — an
    // unknown kind, a kind added next quarter — is a table, which is the safe
    // default for a query tool: a relation drawn in the wrong branch is a
    // cosmetic bug, and a relation the tree cannot draw at all is invisible to
    // the tree, autocomplete and fleet search alike. CODE measured the same
    // thing from the other side (2026-09-15: `foreign` was dropped by the
    // catalog query, not by a branch rule).
    (k === 'view' || k === 'matview' ? views : tables).push({ ...r, k });
  });
  // Views the connections payload never listed still belong on the tree: this
  // prototype's mock keeps views out of `tables` entirely, so they arrive only
  // from `/schema`. `s: null` means "ask the loaded schema", not "no schema".
  if (vn) vn.forEach(n => { if (!seen.has(n)) views.push({ s: null, n, k: 'view' }); });
  return { tables, views };
}
// The routines of one database for the tree (2026-12-10, gap A2). The source
// is `functionRefs` of GET /connections: { s, n, k, args, ret }. A procedure
// goes under Procedures. Every other kind (function, aggregate, window, a kind
// added later) goes under Functions, because it is called inside an
// expression. An engine without a routine scan gets two empty lists, and the
// tree then draws no folder.
function qhSplitRoutines(conn, db) {
  const functions = [], procedures = [];
  if (!qhEngine(conn).routines) return { functions, procedures };
  ((db && db.functionRefs) || []).forEach(r => {
    if (!r || !r.n) return;
    (r.k === 'procedure' ? procedures : functions).push(r);
  });
  return { functions, procedures };
}
// The tree label of a routine: `schema.name(args)`, like `schema.table`.
function qhRoutineLabel(r) {
  return (r.s ? r.s + '.' : '') + r.n + '(' + (r.args == null ? '' : String(r.args)) + ')';
}
const QH_ROUTINE_KIND_WORD = { function: 'Function', procedure: 'Procedure', aggregate: 'Aggregate function', window: 'Window function' };
// The hover text of a routine row: the label, the kind and the return type.
// The catalog has no return type for a procedure or for a SQL Server
// table-valued function, so that line is left out there.
function qhRoutineTitle(r) {
  const lines = [qhRoutineLabel(r), QH_ROUTINE_KIND_WORD[r.k] || 'Function'];
  if (r.ret) lines.push('Returns ' + String(r.ret));
  return lines.join('\n');
}

// ----- Sequences, triggers, types and partitions (2026-12-10, row 2.10) -----
// The source is GET .../objects of one database. App loads it beside /schema
// and keeps it as `objects` on the schema cache entry. A database that is not
// loaded yet, an older server and an engine without the scans all give empty
// lists, and the tree then draws no folder.
// The three folders after Procedures: [payload key, branch, label].
const QH_TREE_OBJECT_FOLDERS = [['sequences', '/sq', 'Sequences'], ['triggers', '/tg', 'Triggers'], ['types', '/ty', 'Types']];
// { sequences, triggers, types } for the tree. Without `showSys`, rows in a
// system schema are left out, as for tables.
function qhTreeObjects(conn, sch, showSys) {
  const o = sch && sch.objects;
  const list = (k) => (o && Array.isArray(o[k]) ? o[k] : [])
    .filter(r => r && r.n && (showSys || !qhIsSystemSchema(conn, r.s)));
  return { sequences: list('sequences'), triggers: list('triggers'), types: list('types') };
}
// The node id of a sequence, trigger or type row. A trigger name is unique
// per table, so its id carries the table.
function qhTreeObjectId(did, branch, r) {
  return did + branch + '/' + (r.s || '') + '.' + (r.table ? r.table + '.' : '') + r.n;
}
// The tree label. `bare` drops the schema (under a schema group row). A
// trigger says its table. A SQL Server database trigger has none.
function qhObjectLabel(key, r, bare) {
  const s = !bare && r.s ? r.s + '.' : '';
  if (key === 'triggers') return r.n + (r.table ? ' on ' + s + r.table : ' (database)');
  return s + r.n;
}
const QH_TYPE_KIND_WORD = { enum: 'Enum type', domain: 'Domain', composite: 'Composite type', range: 'Range type', alias: 'Alias type', table: 'Table type', clr: 'CLR type' };
// The hover text: the name, the kind and a short definition.
function qhObjectTitle(key, r) {
  const lines = [qhObjectLabel(key, r)];
  if (key === 'sequences') {
    lines.push('Sequence' + (r.type ? ' · ' + r.type : ''));
    if (r.start != null || r.inc != null) lines.push('Start ' + (r.start == null ? '?' : r.start) + ', increment ' + (r.inc == null ? '?' : r.inc));
    if (r.min != null || r.max != null) lines.push('Min ' + (r.min == null ? '?' : r.min) + ', max ' + (r.max == null ? '?' : r.max) + (r.cycle ? ', cycles' : ''));
  } else if (key === 'triggers') {
    const when = [r.timing, r.events].filter(Boolean).join(' ');
    lines.push('Trigger' + (when ? ' · ' + when : '') + (r.level === 'row' ? ', for each row' : r.level === 'database' ? ', on the database' : ''));
    if (r.fn) lines.push('Runs ' + r.fn + '()');
    if (r.enabled === false) lines.push('Disabled');
  } else {
    lines.push(QH_TYPE_KIND_WORD[r.kind] || 'Type');
    if (r.summary) lines.push(String(r.summary));
  }
  return lines.join('\n');
}
// The name that Insert, Copy and drag use. A PostgreSQL trigger name is not
// schema-qualified in SQL (DROP TRIGGER name ON table), so it stays bare.
function qhObjectName(conn, db, key, r) {
  if (key === 'triggers' && (qhEngineId(conn && conn.engine) !== 'mssql' || !r.s)) return qhQuoteIdentFor(r.n, qhEngineId(conn && conn.engine));
  return qhQualify(conn, db, r.n, r.s);
}
// True when GET .../ddl can script the row: only a SQL Server trigger on a
// table (pg_ddl.py scripts relations and routines, mssql_exec.py scripts TR
// objects). Sequences and types have no script there.
function qhObjectScriptable(conn, key, r) {
  return key === 'triggers' && qhEngineId(conn && conn.engine) === 'mssql' && !!r.table;
}
// The direct partitions of one table, in the order the server sent them.
function qhPartitionsOf(sch, schema, name) {
  const o = sch && sch.objects;
  if (!o || !Array.isArray(o.partitions)) return [];
  return o.partitions.filter(p => p && p.pt === name && (p.ps || '') === (schema || ''));
}
// "Partition 3" on SQL Server (no name of its own), else the child table, with
// its schema when it differs from the parent's.
function qhPartitionLabel(p) {
  if (p.num != null) return 'Partition ' + p.num;
  return (p.s && p.s !== p.ps ? p.s + '.' : '') + p.n;
}
// 1.5 GB, 820 MB, 12 kB. Null for an unknown size.
function qhFmtBytesShort(n) {
  if (n == null || !isFinite(Number(n))) return null;
  const v = Number(n);
  const u = ['B', 'kB', 'MB', 'GB', 'TB'];
  let i = 0, x = v;
  while (x >= 1024 && i < u.length - 1) { x /= 1024; i++; }
  return (i === 0 ? String(Math.round(x)) : x.toFixed(x >= 10 ? 0 : 1).replace(/\.0$/, '')) + ' ' + u[i];
}
function qhPartitionTitle(p) {
  const lines = [qhPartitionLabel(p), 'Partition of ' + (p.ps ? p.ps + '.' : '') + p.pt + (p.sub ? ', partitioned itself' : '')];
  if (p.bound) lines.push(String(p.bound));
  const size = qhFmtBytesShort(p.bytes);
  const facts = [p.rows != null ? '~' + qhFmtRows(p.rows) + ' rows' : null, size].filter(Boolean);
  if (facts.length) lines.push(facts.join(' · '));
  return lines.join('\n');
}

// ----- Tree filter, schema groups and system objects (2026-12-10) -----
// The schemas that hold the engine's own catalog. The tree hides their tables
// and views until "Show system objects" is on. The super-admin "System
// catalog" folder is a different thing and does not change.
const QH_SYSTEM_SCHEMAS = {
  postgres: ['pg_catalog', 'information_schema', 'pg_toast'],
  mssql: ['sys', 'information_schema'],
  clickhouse: ['system', 'INFORMATION_SCHEMA', 'information_schema'],
};
// True when `schema` is a system schema of the engine of `conn`. SQL Server
// compares without case, because its collation usually ignores case.
// PostgreSQL also has pg_temp_N and pg_toast_temp_N per session.
function qhIsSystemSchema(conn, schema) {
  if (schema == null || schema === '') return false;
  const eng = qhEngineId(conn && conn.engine);
  const list = QH_SYSTEM_SCHEMAS[eng];
  if (!list) return false;
  const s = String(schema);
  if (eng === 'mssql') return list.includes(s.toLowerCase());
  if (list.includes(s)) return true;
  return eng === 'postgres' && /^pg_(toast_)?temp_\d+$/.test(s);
}
// The schema of one table or view ref, as the tree draws it.
function qhRelSchema(c, db, sch, r) {
  return r.s || (sch && sch.tables && sch.tables[r.n] && sch.tables[r.n].schema) || qhSchemaFor(c, db);
}
// The tables and views that the tree draws for one database. Without
// `showSys`, the refs in a system schema are left out.
function qhTreeRelations(c, db, sch, showSys) {
  const refs = db.tableRefs || (db.tables || []).map(n => ({ s: qhSchemaFor(c, db), n }));
  const rel = qhSplitRelations(refs, sch ? sch.views : []);
  if (showSys) return rel;
  const keep = (r) => !qhIsSystemSchema(c, qhRelSchema(c, db, sch, r));
  return { tables: rel.tables.filter(keep), views: rel.views.filter(keep) };
}
// The node id of a function or procedure row, and of a schema group row.
// `did` is `connId/dbId` and `branch` is `/t`, `/v`, `/fn` or `/pr`.
function qhTreeRoutineId(did, branch, r) {
  return did + branch + '/' + (r.s || '') + '.' + r.n + '(' + (r.args || '') + ')';
}
function qhTreeSchemaId(did, branch, schema) {
  return did + branch + '/schema:' + (schema || '');
}
// The items of one folder in schema groups, sorted by schema name. The items
// keep their order inside a group. `schemaOf` gives the schema of one item.
function qhGroupBySchema(list, schemaOf) {
  const groups = new Map();
  (list || []).forEach(x => {
    const s = String(schemaOf(x) || '');
    if (!groups.has(s)) groups.set(s, []);
    groups.get(s).push(x);
  });
  return Array.from(groups.keys()).sort((a, b) => a.localeCompare(b)).map(s => ({ schema: s, items: groups.get(s) }));
}
// The tree filter. The name part of the sidebar search narrows the tree with
// the rules of the search dropdown:
//   * A server matches on its name or its engine. Its whole subtree shows.
//   * A database matches on its name, or on a tier word (ro, rw, ddl). Its
//     whole subtree shows.
//   * A table, view, function or procedure matches on its name, from two
//     characters, and never on a tier word.
// It reads the GET /connections payload and the schemas that are already in
// the cache. It never loads a schema. Returns null for an empty term, else:
//   show: the server, database and item node ids to draw
//   whole: the server and database ids whose whole subtree shows
//   open: { nodeId: true } for each node on the path to an item match
//   n: the number of matches
function qhTreeFilter(conns, term, opts) {
  const t = String(term || '').trim().toLowerCase();
  if (!t) return null;
  const o = opts || {};
  const isTier = t === 'ro' || t === 'rw' || t === 'ddl';
  const items = t.length >= 2 && !isTier;
  const show = new Set(), whole = new Set(), open = {};
  let n = 0;
  const low = (x) => String(x == null ? '' : x).toLowerCase();
  (conns || []).forEach(c => {
    const sid = c.id;
    if (low(c.name).includes(t) || low(c.engine).includes(t)) { show.add(sid); whole.add(sid); n++; return; }
    (c.databases || []).forEach(db => {
      const did = sid + '/' + db.id;
      if (low(db.name).includes(t) || (isTier && low(db.tier) === t)) {
        show.add(sid); show.add(did); whole.add(did); open[sid] = true; n++;
        return;
      }
      if (!items) return;
      const sch = o.schemaCache ? o.schemaCache[did] : null;
      const hit = (branch, schema, id) => {
        show.add(sid); show.add(did); show.add(id);
        open[sid] = true; open[did] = true; open[did + branch] = true;
        open[qhTreeSchemaId(did, branch, schema)] = true;
        n++;
      };
      const rel = qhTreeRelations(c, db, sch, !!o.showSys);
      [['/t', rel.tables], ['/v', rel.views]].forEach(([branch, list]) => list.forEach(r => {
        if (!low(r.n).includes(t)) return;
        const s = qhRelSchema(c, db, sch, r);
        hit(branch, s, did + branch + '/' + s + '.' + r.n);
      }));
      const rt = qhSplitRoutines(c, db);
      [['/fn', rt.functions], ['/pr', rt.procedures]].forEach(([branch, list]) => list.forEach(r => {
        if (low(r.n).includes(t)) hit(branch, r.s || '', qhTreeRoutineId(did, branch, r));
      }));
      // Sequences, triggers and types match on their name too, once the
      // database's objects are loaded.
      const ob = qhTreeObjects(c, sch, !!o.showSys);
      QH_TREE_OBJECT_FOLDERS.forEach(([key, branch]) => ob[key].forEach(r => {
        if (low(r.n).includes(t)) hit(branch, r.s || '', qhTreeObjectId(did, branch, r));
      }));
    });
  });
  return { show, whole, open, n };
}
// The two tree options, kept like the other small UI preferences.
const QH_TREE_GROUP_KEY = 'qh.treegroup.v1';
const QH_TREE_SYS_KEY = 'qh.treesys.v1';
function qhReadFlag(key) {
  try { return localStorage.getItem(key) === '1'; } catch (e) { return false; }
}
function qhWriteFlag(key, on) {
  try { localStorage.setItem(key, on ? '1' : '0'); } catch (e) { /* storage off */ }
}
// "3m ago", from either an epoch number or an ISO string. ONE definition, here,
// because this file loads first and every later file's top-level name is a
// global: there used to be two — `qh-panels.jsx` took a number and said
// `'just now'`, `qh-admin-data.jsx` took an ISO string and said `''` — and the
// later load silently won for BOTH. Nothing crashed (`new Date(number)` is
// valid), which is why it survived: the sidebar just quietly stopped saying
// "just now".
//
// Where they disagreed, the ISO one was right on the point that matters: a
// missing timestamp renders as NOTHING, not as "just now". An absent fact
// printed as a friendly one is the same failure as the audit row inventing a
// name. Sub-minute stays `Ns ago` — it is what everything on screen already
// shows, and 59 seconds reading "just now" is a rounding an audit trail should
// not do.
function qhAgo(t) {
  if (!t) return '';
  const s = Math.max(1, Math.floor((Date.now() - new Date(t)) / 1000));
  if (s < 60) return s + 's ago';
  const m = Math.floor(s / 60); if (m < 60) return m + 'm ago';
  const h = Math.floor(m / 60); if (h < 24) return h + 'h ago';
  return Math.floor(h / 24) + 'd ago';
}
// When a grant, an auto-approve rule, an admin scope or an exemption ends
// (2026-10-23). ONE rule for every screen that shows an end date, so "ends
// soon" means the same seven days everywhere. `now` is for tests. It defaults
// to the clock. Returns `{ state, label }`:
//   none  -- no end date. The caller picks the word ("No end date", "Permanent").
//   live  -- ends later than seven days from now: "45d left".
//   soon  -- ends within seven days: "Ends soon · 2d left".
//   ended -- the end has passed: "Ended 6d ago". Readers treat it as gone.
// Under 48 hours the time left is in hours, so 47 hours never reads "1d left".
// A date that does not parse is not a missing date: it shows as it came.
const QH_END_SOON_MS = 7 * 86400000;
function qhEndSpan(ms) {
  const m = Math.floor(ms / 60000);
  if (m < 60) return Math.max(1, m) + 'm';
  const h = Math.floor(m / 60);
  return h < 48 ? h + 'h' : Math.floor(h / 24) + 'd';
}
function qhEndState(expiresAt, now) {
  if (!expiresAt) return { state: 'none', label: '' };
  const end = new Date(expiresAt).getTime();
  if (isNaN(end)) return { state: 'live', label: 'Ends ' + String(expiresAt) };
  const t = now == null ? Date.now() : new Date(now).getTime();
  const left = end - t;
  if (left <= 0) return { state: 'ended', label: 'Ended ' + qhEndSpan(-left) + ' ago' };
  if (left <= QH_END_SOON_MS) return { state: 'soon', label: 'Ends soon · ' + qhEndSpan(left) + ' left' };
  return { state: 'live', label: qhEndSpan(left) + ' left' };
}
// A person is printed as a NAME. `submitter.name` (and every other person
// field) is whatever the identity source held: Slack's display name for most
// people, but the bare `ad.soyad` handle wherever the profile carried no real
// name — so the approval queue reads as a person on one row and as a login on
// the next. `qhPersonName` title-cases a HANDLE-SHAPED string only
// (`ad.soyad` / `ad_soyad`: no spaces, ascii, at least one separator) and
// returns everything else untouched, so a real name is never rewritten and a
// raw Slack id (`U0EXAMPLE001`, no dot) stays an id. That id is invented:
// an example in a comment is file content like any other, and a real one
// names a colleague in every copy of this file.
// Diacritics cannot be recovered from an ascii handle — `sahin` becomes
// `Sahin`, never `\u015eahin`; inventing the missing letter would be the same
// failure as inventing the name. Capitalisation is Turkish-locale, so `ilker`
// reads `\u0130lker`. The raw handle stays on `title` / beside the Slack id, so the
// string people actually search Slack by is never lost.
// NOT for actor fields: a service handle is handle-shaped too, so this would
// print a machine as a person — the exact failure the audit screen's three
// actor renderings exist to prevent. Person fields only.
// A ROLE-PREFIXED handle is refused for the same reason: `dba.amara` names a
// person but its first segment is a role, and `Dba Aylin` is a surname nobody
// has. Those handles are resolved to a real name server-side (both people
// tables) or left as the handle they are — either is honest, and inventing a
// surname out of a prefix is not. The list is short and deliberate: extending
// it is cheap, and guessing a name is not.
const QH_ROLE_PREFIXES = ['dba', 'oncall', 'svc', 'service', 'bot', 'job', 'auto', 'admin', 'sys', 'ops', 'root'];
// Lower case with no accents, for the picker filters (2026-11-13) and the
// standard table filters (qh-table.jsx, 2026-12-02). The dotless
// and the dotted capital i fold to a plain i first, as the server's _fold does.
function qhFoldText(text) {
  return String(text == null ? '' : text).replace(/\u0131/g, 'i').replace(/\u0130/g, 'i')
    .normalize('NFKD').replace(/[\u0300-\u036f]/g, '').toLowerCase();
}

function qhPersonName(n) {
  if (typeof n !== 'string') return n;
  const s = n.trim();
  if (!s || /\s/.test(s) || !/[._]/.test(s) || !/^[a-z0-9._-]+$/i.test(s)) return n;
  const parts = s.split(/[._]+/).filter(Boolean);
  if (!parts.length || QH_ROLE_PREFIXES.indexOf(parts[0].toLowerCase()) !== -1) return n;
  return parts.map(p => p.charAt(0).toLocaleUpperCase('tr') + p.slice(1)).join(' ');
}
// True when the display name above was DERIVED — i.e. the handle is still worth
// showing somewhere, because it is not visible in the name any more.
function qhIsHandleName(n) { return typeof n === 'string' && qhPersonName(n) !== n; }
function qhQualify(conn, db, name, schema) {
  const eng = qhEngineId(conn && conn.engine);
  const s = schema || qhSchemaOf(conn, db, name);
  return qhQuoteIdentFor(s, eng) + '.' + qhQuoteIdentFor(name, eng);
}
// Engine-aware SELECT builder for the tree context menu ("Select top N rows").
function qhSelectSql(conn, db, name, opts) {
  const o = opts || {};
  const ref = qhQualify(conn, db, name);
  if (o.mode === 'count') return 'SELECT COUNT(*)\nFROM ' + ref + ';';
  if (o.mode === 'all') return 'SELECT *\nFROM ' + ref + ';';
  const n = o.limit || 100;
  const eng = qhEngineId(conn && conn.engine);
  if (eng === 'mssql') return 'SELECT TOP ' + n + ' *\nFROM ' + ref + ';';
  if (eng === 'oracle') return 'SELECT *\nFROM ' + ref + '\nFETCH FIRST ' + n + ' ROWS ONLY;';
  return 'SELECT *\nFROM ' + ref + '\nLIMIT ' + n + ';';
}

// Build stamp — TR time (UTC+3), yyyy-MM-dd HH:mm.
// PROTOTYPE ONLY: hardcoded, so it never changes on its own. In production this
// must come from the server/build (see DESIGN_TO_CODE_BRIEF §6) — inject at
// build time or return it on GET /api/me — not a client constant.
const QH_VERSION = '2026-07-18 19:40';
// Build metadata — overridden at runtime from window.__QH_BUILD__ (injected by
// the FastAPI `/` route from git HEAD; see qh-version.js). This constant is the
// fallback for the raw prototype served without the backend.
const QH_BUILD = { version: QH_VERSION, date: QH_VERSION, sha: '', branch: '', repo: '' };
// GitHub commit URL for a short SHA — null when no repo slug is configured
// (web_repo_slug), in which case the What's-new page shows the SHA un-linked.
function qhCommitUrl(sha) {
  const b = (typeof window !== 'undefined' && window.QH_BUILD) || QH_BUILD;
  return (b && b.repo && sha) ? ('https://github.com/' + b.repo + '/commit/' + sha) : null;
}

// ---------- Notifications (fallback seed; prod = GET /notifications + POST /notifications/read) ----------
// Developer-facing feed: approval decisions, scheduled runs, endpoint grants, fleet events.
// The real bell replaces this list from the API; this seed only renders in the
// raw prototype served without the backend.
const QH_NOTIFICATIONS = [];

// ---------- Clipboard ----------
// One place that actually knows whether the copy worked.
//
// `navigator.clipboard.writeText` returns a PROMISE: wrapping it in a
// synchronous try/catch (as every call site used to) catches nothing, so a
// rejected write — document not focused, non-secure context, permission
// denied, Safari's user-gesture rule — surfaced as a cheerful "Copied!" toast
// while the clipboard still held the previous value. That is the "sometimes it
// doesn't copy" report.
//
// Awaits the real result, and falls back to the legacy execCommand path (which
// works in contexts where the async API refuses) before admitting failure.
// Resolves true only when something actually reached the clipboard.
function qhCopyText(text) {
  const s = String(text == null ? '' : text);
  const legacy = () => {
    try {
      const ta = document.createElement('textarea');
      ta.value = s;
      // Keep it off-screen but focusable; readOnly stops mobile keyboards.
      ta.setAttribute('readonly', '');
      ta.style.cssText = 'position:fixed;top:0;left:-9999px;opacity:0';
      document.body.appendChild(ta);
      const sel = document.getSelection();
      const prev = sel && sel.rangeCount ? sel.getRangeAt(0) : null;
      // Selecting the scratch textarea also FOCUSES it, so the element the
      // user was working in loses focus and its caret — copying a line in the
      // SQL editor made the caret vanish and dropped you out of the field.
      // Remember where focus was, and where the caret sat inside it.
      const from = document.activeElement;
      const fromField = from && typeof from.selectionStart === 'number';
      const at = fromField ? [from.selectionStart, from.selectionEnd] : null;
      ta.select();
      const ok = document.execCommand('copy');
      document.body.removeChild(ta);
      // ALWAYS clear first. Selecting the scratch textarea leaves a document
      // selection behind; if there was nothing to restore we used to leave it
      // in place, and the grid's copy handlers bail when
      // `window.getSelection()` is non-empty (a real text selection must win).
      // So the first copy poisoned every copy after it — copy once, then
      // nothing.
      if (sel) { sel.removeAllRanges(); if (prev) sel.addRange(prev); }
      if (from && from.isConnected && from.focus) {
        from.focus({ preventScroll: true });
        if (at && from.setSelectionRange) from.setSelectionRange(at[0], at[1]);
      }
      return ok;
    } catch (e) { return false; }
  };
  // Order matters. The SYNCHRONOUS execCommand path runs first because it is
  // bound to the user gesture that is still on the stack (the keydown / click
  // that asked for the copy). The async clipboard API is rejected precisely in
  // those cases — unfocused document, no user activation, insecure origin —
  // and awaiting it also means the caller has already left the gesture, so a
  // retry there is refused too. Async stays as the fallback for callers that
  // legitimately copy outside a gesture.
  if (legacy()) return Promise.resolve(true);
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      return navigator.clipboard.writeText(s).then(() => true, () => false);
    }
  } catch (e) { /* fall through */ }
  return Promise.resolve(false);
}

// ---- what Run should execute ------------------------------------------
// One rule, shared by the toolbar button, F5, ⌘↵ and F8, so "what will Run
// do?" has a single answer no matter how it is pressed.
//
//   selection with SQL in it -> that selection, nothing else
//   selection that is ONLY comments -> nothing, and say so
//   no selection -> the whole tab
//
// The middle case is the reason this is a function rather than an `if`. Falling
// back to the whole tab when a selection has no statement in it is the
// dangerous answer: someone highlights one commented-out line of a long script
// and the entire script runs. "Nothing selected" and "a selection that means
// nothing" are different intents and must not collapse into each other.
function qhRunTarget(selText, allText) {
  const sel = String(selText == null ? '' : selText).trim();
  if (sel) {
    return qhStripComments(sel).trim() ? { kind: 'selection', sql: sel }
                                       : { kind: 'comments' };
  }
  const all = String(allText == null ? '' : allText).trim();
  return all ? { kind: 'all', sql: all } : { kind: 'empty' };
}

// How many lines the editor's selection holds, for the Run button's label
// (2026-11-10). 0 means the button runs the whole tab: nothing is selected,
// the selection is only blanks, or it is the whole text (Ctrl+A).
function qhSelectionLines(value, start, end) {
  const v = String(value == null ? '' : value);
  if (start == null || end == null || start === end) return 0;
  const sel = v.slice(Math.min(start, end), Math.max(start, end));
  if (!sel.trim() || sel.trim() === v.trim()) return 0;
  return sel.replace(/\n+$/, '').split('\n').length;
}

// The text the editor's verdicts judge (2026-11-10): the selection when Run
// would send only the selection, else the whole tab. `offset` is where that
// text starts in the tab, so a range found in it can be drawn in the tab.
// `sel` is what the editor reports: { lines, start, text } or null.
function qhJudgedText(sel, sql) {
  if (sel && sel.lines > 0 && typeof sel.text === 'string' && sel.text.trim()) {
    return { text: sel.text, offset: sel.start || 0, selection: true };
  }
  return { text: String(sql == null ? '' : sql), offset: 0, selection: false };
}

// Moves ranges found in the judged text to their place in the tab.
function qhShiftRanges(ranges, offset) {
  if (!offset) return ranges || [];
  return (ranges || []).map(r => ({ ...r, start: r.start + offset, end: r.end + offset }));
}

// The Run button's label. A super-admin never waits for a DBA, so the button
// says Execute, also for a statement that the pre-flight blocks. A selection
// runs alone, and the label says so.
function qhPrimaryLabel(isSuper, autoApprove, selection) {
  if (isSuper) return selection ? 'Execute selection' : 'Execute';
  if (autoApprove) return selection ? 'Run selection' : 'Run';
  return selection ? 'Submit selection for DBA approval' : 'Submit for DBA approval';
}

// ---- long target names ------------------------------------------------
// Real fleets give every host the same head: `svc-prod-orders`,
// `svc-prod-billing`, `svc-prod-catalog`. In a list where every row carries it,
// that head is the part of the name that says nothing — and it costs 9 of the
// ~25 characters a 264px sidebar can hold, which is how a database row ended
// up showing its server and losing its own name.
// qhFleetPrefixes returns the heads worth folding (delimiter-aligned, carried
// by at least three targets), longest first; qhSplitName cuts a name into
// [head, tail] so the UI can dim the head and drop it first. Nothing is lost:
// the full name stays in the row's hover title and comes back when the
// sidebar is wide enough to hold it.
const QH_FOLD_MIN = 3;
function qhSplitName(name, prefixes) {
  const n = String(name || '');
  const p = (prefixes || []).find(x => n.length > x.length && n.slice(0, x.length) === x);
  return p ? [p, n.slice(p.length)] : ['', n];
}
function qhFleetPrefixes(conns) {
  const list = (conns || []).map(c => String(c.name || ''));
  const count = {};
  list.forEach(n => { for (let i = 0; i < n.length - 1; i++) { if (n[i] === '-' || n[i] === '_' || n[i] === '.') { const p = n.slice(0, i + 1); count[p] = (count[p] || 0) + 1; } } });
  let pres = Object.keys(count).filter(p => count[p] >= QH_FOLD_MIN && p.length >= 4).sort((a, b) => b.length - a.length);
  // Folding must never make two targets read alike: `svc-prod-orders` and
  // `svc-stg-orders` would both come out as `orders`. A head whose tail another
  // target already owns is not foldable.
  for (let pass = 0; pass < 3 && pres.length; pass++) {
    const tails = {}, bad = {};
    list.forEach(n => { const sp = qhSplitName(n, pres); (tails[sp[1]] = tails[sp[1]] || []).push(sp[0]); });
    Object.keys(tails).forEach(t => { if (tails[t].length > 1) tails[t].forEach(p => { if (p) bad[p] = 1; }); });
    if (!Object.keys(bad).length) break;
    pres = pres.filter(p => !bad[p]);
  }
  return pres;
}

// ---------- POST /queries 409 — a question, or a duplicate? ----------
// Destructive SQL (DROP, TRUNCATE, ALTER … DROP COLUMN/CONSTRAINT, an UPDATE or
// DELETE with no WHERE) is not refused for a super-admin: it comes back as 409
// carrying one or more human-readable reasons, and the SAME request re-sent with
// `confirmed: true` runs. The trouble is that 409 also means "duplicate request"
// on this API, and the two must never be confused — answering a duplicate with a
// confirm dialog re-sends it and duplicates it again.
//
// So the test is POSITIVE, in this order:
//   1. `code: 'confirmation_required'` — the distinct code asked for in the brief.
//      The day it exists, the text matching below is dead and can be deleted.
//   2. a `reasons` array on the error — only the confirmation carries one.
//   3. code `conflict` (or none) with a message that does not read as a
//      duplicate. Fragile, which is why it is last and why it is one regex.
// Returns the reasons to SHOW, or null when this 409 is not the question. The
// reasons are never shortened or reworded: they name the specific consequence,
// and that sentence is the whole point of asking.
const QH_DUP_409 = /\b(duplicate|already (submitted|queued|pending|running|in flight))\b/i;
function qhSplitReasons(text) {
  return String(text == null ? '' : text).split(/\r?\n+/).map(s => s.trim()).filter(Boolean);
}
function qhConfirmReasons(err) {
  if (!err || err.status !== 409) return null;
  const code = err.code || '';
  const list = Array.isArray(err.reasons)
    ? err.reasons.map(r => String(r == null ? '' : r).trim()).filter(Boolean) : null;
  if (code === 'confirmation_required') return (list && list.length) ? list : qhSplitReasons(err.message);
  // The server sends the distinct code now, so `conflict` is DEFINITIVELY not
  // the question — it is duplicate or rate-limit. Step 3 of the ladder above
  // used to fall through to text matching here, and that was not merely
  // fragile: the real duplicate wording ("You already have an active request
  // (#5, status=pending)") matches none of QH_DUP_409's alternations, so a
  // duplicate WAS being shown as a confirm dialog whose confirmation the
  // server then refused again. Measured 2026-08-14 against the live backend.
  if (code) return (code === 'conflict') ? null : ((list && list.length) ? list : null);
  // No code at all: an older server, or a transport that lost it. Keep the
  // last-resort text read for that case only, still guarded by the regex.
  if (list && list.length) return list;
  const msg = String(err.message == null ? '' : err.message).trim();
  if (!msg || QH_DUP_409.test(msg)) return null;
  return qhSplitReasons(msg);
}

// A query tab that has had no explicit target yet: the first tab, and a blank
// one from "New query". It starts on a default target, so a single click on a
// database in the tree uses that database in the tab ONCE (2026-10-23). After
// that the tab is picked: a single click only opens or closes the row, so
// browsing the tree never changes a tab's connection. Double-click opens a new
// query on the database. Right-click shows "Use in this tab". A tab with SQL in
// it is never rebound by a single click.
const QH_PICK_HINT = 'Click a database in the tree to use it here. To change it later, double-click or right-click.';
function qhTabBindsOnClick(tab) {
  return !!tab && !tab.kind && tab.unpicked === true && !String(tab.sql || '').trim();
}

// ---------- Tab names (2026-11-09) ----------
// A query tab that a person did not rename is auto-named (`autoName: true`).
// Its name is `DB_NAME (SERVER_NAME)` with the full connection alias, for
// example `shop (srv-alpha)`. A tab with no picked database is
// `New query`. A repeat of an open auto name gets the smallest free number:
// `shop (srv-alpha) 2`. A tab keeps its number when another tab closes.
// A renamed tab keeps its name. Welcome, What's new and table tabs keep theirs.
const QH_NEW_QUERY = 'New query';
const QH_LEGACY_AUTO = /^(Untitled query|Query \d+|New query)$/;
// No target yet: the tab is unpicked, or it has no connection or database.
function qhTabNoTarget(tab) {
  return !!tab && !tab.kind && (tab.unpicked === true || !tab.conn || !tab.db);
}
// The name before a number. Null when the connection is not known yet.
function qhTabBaseName(tab, conns) {
  if (!tab || tab.kind) return null;
  if (qhTabNoTarget(tab)) return QH_NEW_QUERY;
  const c = (conns || []).find(x => x && x.id === tab.conn);
  if (!c) return null;
  const d = (c.databases || []).find(x => x && x.id === tab.db);
  return ((d && d.name) || String(tab.db)) + ' (' + (c.name || c.id) + ')';
}
// 1 for the bare base name, N for `base N` (N >= 2), 0 for any other name.
function qhTabNameNumber(name, base) {
  const n = String(name == null ? '' : name);
  if (!base) return 0;
  if (n === base) return 1;
  if (n.slice(0, base.length + 1) !== base + ' ') return 0;
  const rest = n.slice(base.length + 1);
  return /^[1-9]\d*$/.test(rest) && Number(rest) >= 2 ? Number(rest) : 0;
}
// Is this tab auto-named? A tab loaded without the flag counts as auto-named
// when its name is its connection's alias, an old default name, or the new
// format for its own target. Null when that needs connections we do not have yet.
function qhTabIsAuto(tab, conns) {
  if (!tab || tab.kind) return false;
  if (tab.autoName === true || tab.autoName === false) return tab.autoName;
  const nm = String(tab.name == null ? '' : tab.name).trim();
  if (!nm || QH_LEGACY_AUTO.test(nm)) return true;
  const c = (conns || []).find(x => x && x.id === tab.conn);
  if (!c) return null;
  if (nm === (c.name || c.id)) return true;
  return qhTabNameNumber(nm, qhTabBaseName(tab, conns)) > 0;
}
// The name an auto-named tab shows, given the other open tabs. The current
// name stays when it fits the target and no other auto-named tab holds its
// number. `New query` gets no number.
function qhAutoTabName(tab, conns, openTabs) {
  const base = qhTabBaseName(tab, conns);
  if (!base) return tab ? tab.name : '';
  if (base === QH_NEW_QUERY) return base;
  const used = {};
  (openTabs || []).forEach(o => {
    if (!o || o === tab || o.id === tab.id || o.kind || o.autoName !== true) return;
    const k = qhTabNameNumber(o.name, base);
    if (k) used[k] = true;
  });
  const own = qhTabNameNumber(tab.name, base);
  if (own && !used[own]) return tab.name;
  let k = 1;
  while (used[k]) k += 1;
  return k === 1 ? base : base + ' ' + k;
}
// Name every auto-named tab. Returns the same array when nothing changes, so a
// state update with it does nothing. A tab whose name already fits keeps it.
// When two tabs hold the same number, the first one keeps it.
function qhNameTabs(tabs, conns) {
  if (!Array.isArray(tabs)) return tabs;
  let changed = false;
  const out = tabs.map(t => {
    if (!t || t.kind || t.autoName === true || t.autoName === false) return t;
    const a = qhTabIsAuto(t, conns);
    if (a === null) return t;
    changed = true;
    return { ...t, autoName: a };
  });
  const kept = [], redo = [];
  out.forEach((t, i) => {
    if (!t || t.kind || t.autoName !== true) return;
    const base = qhTabBaseName(t, conns);
    if (!base) { kept.push(t); return; }
    const k = qhTabNameNumber(t.name, base);
    const clash = k > 0 && base !== QH_NEW_QUERY && kept.some(o => qhTabNameNumber(o.name, base) === k);
    if (k > 0 && !clash) kept.push(t); else redo.push(i);
  });
  redo.forEach(i => {
    const t = out[i];
    const name = qhAutoTabName(t, conns, kept);
    if (name !== t.name) { out[i] = { ...t, name }; changed = true; }
    kept.push(out[i]);
  });
  return changed ? out : tabs;
}

// ---------- How a request ended, who waits, and where a bell item leads (2026-10-24, batch 2) ----------
// The server sends `outcome` on GET /history, GET /queries/{id} and the queue:
// withdrawn, expired, denied, changes_requested, or null. Its `status` shows the
// first four as `rejected`, so the status alone cannot tell a refusal from a
// withdrawal. Each outcome has its own word and its own tone here. A `rejected`
// status with no outcome (an older server) reads as Denied, as it did before.
const QH_OUTCOMES = {
  denied:            { label: 'Denied',            cls: 'st-rejected',  title: 'A DBA denied this request.' },
  withdrawn:         { label: 'Withdrawn',         cls: 'st-withdrawn', title: 'Withdrawn before it ran.' },
  expired:           { label: 'Expired',           cls: 'st-expired',   title: 'Nobody decided in time, so the request closed.' },
  changes_requested: { label: 'Changes requested', cls: 'st-changes',   title: 'A DBA asked for changes. Edit the SQL and submit it again.' },
  // A fleet run that stops at the first failure skips the items after it (M12c).
  skipped:           { label: 'Skipped',           cls: 'st-withdrawn', title: 'Not run: an earlier item of this run failed.' },
};
function qhOutcomeInfo(outcome) { return QH_OUTCOMES[outcome] || null; }

// A count with its noun: "1 cell", "2 cells", "1,204 cells" (2026-12-04,
// G-11). `many` defaults to `one` + "s".
function qhCount(n, one, many) {
  const v = Number(n) || 0;
  return v.toLocaleString() + ' ' + (v === 1 ? one : (many || one + 's'));
}

// The first line of Messages (2026-12-04, G-07): how the server classified the
// request. The status payload carries `classification`, never this line, so
// the UI writes it. Null when the payload has no known tier (an older server).
const QH_TIER_WORDS = { RO: 'read-only', RW: 'read/write', DDL: 'schema change' };
function qhClassifiedLine(cls) {
  const tier = cls && cls.tier ? String(cls.tier).toUpperCase() : '';
  if (!QH_TIER_WORDS[tier]) return null;
  const n = Array.isArray(cls.statements) ? cls.statements.length : 0;
  return 'Classified as ' + tier + ' (' + QH_TIER_WORDS[tier] + ').' + (n > 1 ? ' ' + n + ' statements.' : '');
}

// The generic server line for a request that was cancelled before it ran. The
// server writes it for a withdrawal AND for an expiry, so the UI words each one
// from `outcome`. Any other line is left as it came.
const QH_GENERIC_CANCELLED = /^Cancelled\.?$/i;
function qhOutcomeMessages(messages, outcome) {
  if (!Array.isArray(messages) || (outcome !== 'withdrawn' && outcome !== 'expired')) return messages;
  const text = outcome === 'withdrawn' ? 'Withdrawn by you.' : 'Expired: nobody decided in time.';
  return messages.map(m => (m && QH_GENERIC_CANCELLED.test(String(m.text == null ? '' : m.text).trim())) ? { ...m, text } : m);
}

// The DBA's own line for a denial or a request for changes, from the Messages of
// the tab ("Rejected by <name>: <note>"). A withdrawal and an expiry have no DBA
// note, and an older server may send no line: the answer is then null.
function qhEndNote(messages, outcome) {
  if (outcome !== 'denied' && outcome !== 'changes_requested') return null;
  const hit = (Array.isArray(messages) ? messages : []).filter(m => m && m.kind === 'err' && /^Rejected by /.test(String(m.text || ''))).pop();
  return hit ? String(hit.text) : null;
}

// One history row, as the sidebar and the Welcome page hold it. ONE mapper: the
// first load and the refresh each carried a copy, and a field added to one was
// missing from the other.
function qhHistoryRow(h) {
  const ago = (typeof window !== 'undefined' && typeof window.qhTimeAgo === 'function') ? window.qhTimeAgo(h.createdAt) : '';
  return {
    id: h.id, sql: h.sql, conn: h.connectionId, db: h.databaseId, tier: h.tier,
    status: h.status, rows: h.rowCount, when: ago, approver: h.approver,
    awaitingDba: !!h.awaitingDba, ranOn: h.ranOn || null,
    state: h.connectionState || null,
    outcome: h.outcome || null, createdAt: h.createdAt || null,
    durationMs: typeof h.durationMs === 'number' ? h.durationMs : null,
    // The batch or fleet run of the request, so History can open all its items.
    bundleId: h.bundleId ? String(h.bundleId) : null,
    // The SQL came from the AI assistant. A mark only.
    aiAssisted: !!h.aiAssisted,
    // The schema that unqualified names resolve to first. Null when not set.
    defaultSchema: h.defaultSchema || null,
  };
}

// The tab that a History row opens: the request itself, with its status, so
// the tab tracks it and shows its result (pure). `s` is the status read and
// wins over the row. The row fills what the read lacks.
// The tab is auto-named like every other tab: `DB_NAME (SERVER_NAME)`, set by
// qhNameTabs once the connections are known. `Request N` shows until then. The
// request number is in the tab's hover text. It used the first 24 characters
// of the SQL before, so a script that starts with a comment got a comment as
// its name (2026-12-08).
function qhHistoryRunTab(h, s) {
  const r = h || {}, st = s || {};
  const qid = String(r.id);
  const sql = st.sql || r.sql || '';
  const conn = st.connectionId || r.conn || null;
  const db = st.databaseId || r.db || null;
  return { name: 'Request ' + qid, autoName: true, sql, conn, db, connState: r.state || null,
    qid, reqId: qid, status: st.status || r.status || null, submittedAt: st.submittedAt || st.createdAt || r.createdAt || null,
    ranSql: sql || null, ranDb: db, ranConn: conn,
    // The schema the run used. The tab keeps it so a resubmit and a related-rows tab carry it.
    schema: st.defaultSchema || r.defaultSchema || null, ranSchema: st.defaultSchema || r.defaultSchema || null };
}

// How long a run took, short: '850 ms', '1.2 s', '2 min 5 s'. Null gives ''.
function qhDurationLabel(ms) {
  if (typeof ms !== 'number' || !isFinite(ms) || ms < 0) return '';
  if (ms < 1000) return Math.round(ms) + ' ms';
  if (ms < 60000) return (Math.floor(ms / 100) / 10).toFixed(1) + ' s';
  const s = Math.floor(ms / 1000);
  return Math.floor(s / 60) + ' min ' + (s % 60) + ' s';
}

// One CSV cell (RFC 4180). A cell that a spreadsheet would read as a formula
// gets a leading quote mark, so opening the file runs nothing.
function qhCsvCell(v) {
  let s = v == null ? '' : String(v);
  if (/^[=+\-@\t\r]/.test(s)) s = "'" + s;
  return /[",\r\n]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s;
}

// The history rows on screen as CSV text, one line per request.
const QH_HIST_CSV_COLS = ['id', 'created_at', 'status', 'outcome', 'tier', 'connection', 'database', 'rows', 'duration_ms', 'approver', 'sql'];
function qhHistoryCsv(rows) {
  const lines = [QH_HIST_CSV_COLS.join(',')];
  (rows || []).forEach(h => {
    if (!h) return;
    // The approver as the row shows it: a name, not a login.
    const who = h.approver ? (typeof qhPersonName === 'function' ? qhPersonName(h.approver) : h.approver) : '';
    lines.push([h.id, h.createdAt, h.status, h.outcome, h.tier, h.conn, h.db, h.rows,
      h.durationMs, who, h.sql].map(qhCsvCell).join(','));
  });
  return lines.join('\r\n') + '\r\n';
}

// The file name of a history export: queryhub-history-YYYY-MM-DD.csv (local date).
function qhHistoryCsvName(date) {
  const d = date instanceof Date ? date : new Date();
  const two = n => String(n).padStart(2, '0');
  return 'queryhub-history-' + d.getFullYear() + '-' + two(d.getMonth() + 1) + '-' + two(d.getDate()) + '.csv';
}

// Which group a history row belongs to, for the filter chips. Pending requests
// have no chip of their own: they sit in the Waiting group above the list.
function qhHistoryKind(h) {
  if (!h) return 'other';
  if (QH_OUTCOMES[h.outcome]) return h.outcome;
  if (h.status === 'rejected') return 'denied';
  if (h.status === 'pending') return 'pending';
  return 'approved';
}
const QH_HIST_FILTERS = [['all', 'All'], ['approved', 'Approved'], ['denied', 'Denied'], ['expired', 'Expired'], ['withdrawn', 'Withdrawn']];
function qhHistoryFilter(rows, key) {
  const list = rows || [];
  if (!key || key === 'all') return list;
  return list.filter(h => qhHistoryKind(h) === key);
}

// The start of a statement on one line, for a row title.
function qhSqlStart(sql, n) {
  const one = String(sql == null ? '' : sql).replace(/\s+/g, ' ').trim();
  const max = n || 40;
  return one.length > max ? one.slice(0, max - 1).trimEnd() + '…' : one;
}

// The requests of this person that wait for a DBA. Open tabs come first, because
// a tab knows the moment of the submit before the history list is read again.
// A pending history row that no tab holds comes next (a reload, another browser).
// Longest wait first. A request with no known time goes last.
function qhPendingRequests(tabs, history) {
  const out = [], seen = new Set();
  (tabs || []).forEach(t => {
    if (!t || t.kind || t.status !== 'pending' || !t.qid) return;
    const id = String(t.qid);
    if (seen.has(id)) return;
    seen.add(id);
    // A tab edited after the submit still lists what was submitted.
    const sub = qhSubmittedOf(t);
    out.push({ id, tabId: t.id, title: t.name || qhSqlStart(sub.sql), sql: sub.sql, conn: sub.conn, db: sub.db, schema: sub.schema, since: t.submittedAt || null });
  });
  (history || []).forEach(h => {
    if (!h || h.status !== 'pending') return;
    const id = String(h.id);
    if (seen.has(id)) return;
    seen.add(id);
    out.push({ id, tabId: null, title: qhSqlStart(h.sql), sql: h.sql || '', conn: h.conn, db: h.db, schema: h.defaultSchema || null, since: h.createdAt || null });
  });
  const when = (p) => { const n = p.since ? new Date(p.since).getTime() : NaN; return isNaN(n) ? Infinity : n; };
  return out.sort((a, b) => when(a) - when(b));
}

// The SQL, target and schema that were SUBMITTED, not what the editor holds now.
// A tab that ran something keeps them in ranSql, ranConn, ranDb and ranSchema.
// The target is taken as one set: a ran connection never mixes with the
// editor's database. A history row has no ran fields and uses its own.
function qhSubmittedOf(src) {
  const s = src || {};
  if (s.ranSql != null && s.ranSql !== '' && s.ranConn) {
    return { sql: s.ranSql, conn: s.ranConn, db: s.ranDb || null, schema: s.ranSchema || null };
  }
  return { sql: s.sql || '', conn: s.conn || null, db: s.db || null, schema: s.ranSchema || s.defaultSchema || s.schema || null };
}
// A new tab with the SAME SQL and target as a request that a DBA sent back. Only
// client state: nothing is sent. The tab is picked (not `unpicked`), so a click in
// the tree never rebinds it.
function qhResubmitOver(src) {
  // No `autoName` here on purpose: qhNameTabs decides it from the name, so a
  // name a person gave survives and an automatic one follows the target.
  const sub = qhSubmittedOf(src);
  return { name: (src && src.name) || qhSqlStart(sub.sql, 24), sql: sub.sql, conn: sub.conn, db: sub.db, schema: sub.schema, unpicked: false };
}

// The target a result belongs to: where it ran, else the tab's own target. A
// new tab that continues from a result (related rows) must use this one.
function qhResultTarget(tab) {
  const t = tab || {};
  if (t.ranConn) return { conn: t.ranConn, db: t.ranDb || null, schema: t.ranSchema || null };
  return { conn: t.conn || null, db: t.db || null, schema: t.schema || null };
}

// The target of a tab as one comparable value (connection, database, schema).
function qhTargetKey(t) {
  const x = t || {};
  return JSON.stringify([x.conn || null, x.db || null, x.schema || null]);
}
// What the fleet window shows: the tab, its target, its schema and its SQL.
function qhFleetTabKey(t) {
  const x = t || {};
  return JSON.stringify([x.id || null, qhTargetKey(x), x.sql || '']);
}

// What a bell item opens. The server builds the notification id from the subject
// (q<request id>-dec, q<request id>-sched, er<access request id>, kill<audit id>),
// and the payload has no other field for it, so the id is the only source. Nothing
// to open gives null, and the click then only marks the item read. The admin
// screens open for an admin only: a developer cannot open them.
function qhNotifSubject(n, opts) {
  const id = String((n && n.id) == null ? '' : n.id);
  const o = opts || {};
  const m = /^q(.+)-(dec|sched)$/.exec(id);
  if (m) return { kind: 'request', id: m[1] };
  if (/^kill\d+$/.test(id)) return o.isAdmin ? { kind: 'admin', section: 'kill' } : null;
  // An access request opens Requests and approvals (2026-12-07), where it is decided.
  if (/^er\d+$/.test(id)) return o.isAdmin ? { kind: 'admin', section: 'inbox' } : null;
  return null;
}

// Browser notifications (the bell menu switch). Off until the person turns it on.
// The permission prompt belongs to that one click and never to page load.
const QH_BROWSER_NOTIF_KEY = 'qh.notif.browser.v1';
const QH_RAISED_KEY = 'qh.notif.raised.v1';
function qhBrowserNotifStored() { try { return localStorage.getItem(QH_BROWSER_NOTIF_KEY) === '1'; } catch (e) { return false; } }
function qhBrowserNotifStore(on) { try { localStorage.setItem(QH_BROWSER_NOTIF_KEY, on ? '1' : '0'); } catch (e) {} }
function qhRaisedLoad() {
  try { const r = JSON.parse(localStorage.getItem(QH_RAISED_KEY)); if (Array.isArray(r)) return new Set(r.map(String)); } catch (e) {}
  return new Set();
}
function qhRaisedSave(set) {
  try { localStorage.setItem(QH_RAISED_KEY, JSON.stringify([...set].slice(-200))); } catch (e) {}
}
// 'unsupported' | 'granted' | 'denied' | 'default'.
function qhBrowserNotifPermission(Ctor) {
  if (!Ctor) return 'unsupported';
  return Ctor.permission || 'default';
}
// The answer of the switch's click: a Promise of { on, why }. `why` is a sentence
// for the person when the answer is off. It asks the browser only while the
// permission is undecided, and only because the caller is a click.
function qhBrowserNotifEnable(Ctor) {
  const perm = qhBrowserNotifPermission(Ctor);
  if (perm === 'unsupported') return Promise.resolve({ on: false, why: 'This browser has no notifications.' });
  if (perm === 'denied') return Promise.resolve({ on: false, why: 'The browser blocks notifications for this site. Change it in the site settings.' });
  if (perm === 'granted') return Promise.resolve({ on: true, why: '' });
  return Promise.resolve(Ctor.requestPermission()).then(
    r => (r === 'granted' ? { on: true, why: '' } : { on: false, why: 'The browser did not give permission.' }),
    () => ({ on: false, why: 'The browser did not give permission.' }));
}
// Raise a notification for each NEW unread item, once. `raised` is a Set of item
// ids and it is changed in place: an item is added whether or not it is shown, so
// an old item never fires later. Only an item from the last ten minutes is shown,
// and at most three per call, so a reload cannot flood the desktop. Returns the
// items that were shown.
function qhRaiseBrowserNotifs(items, ctx) {
  const c = ctx || {};
  const Ctor = c.Ctor, raised = c.raised || new Set();
  const granted = !!Ctor && qhBrowserNotifPermission(Ctor) === 'granted';
  const now = c.now == null ? Date.now() : c.now;
  const shown = [];
  (items || []).forEach(n => {
    if (!n || n.id == null) return;
    const id = String(n.id);
    if (raised.has(id) || (c.isUnread && !c.isUnread(n))) return;
    raised.add(id);
    if (!granted || shown.length >= 3) return;
    const at = n.createdAt ? new Date(n.createdAt).getTime() : NaN;
    if (isNaN(at) || now - at > 10 * 60000) return;
    try {
      const note = new Ctor(n.title || 'QueryHub', { body: n.body || '', tag: id });
      if (note) note.onclick = () => { try { window.focus(); } catch (e) {} };
      shown.push(n);
    } catch (e) {}
  });
  return shown;
}

// Long-run notice (2026-11-11, Devart I7). A run that took at least the chosen
// number of seconds on the database shows a notice when it ends. The time is
// `runMs` of the status (execution start to end), so the wait for a DBA does
// not count. The choice stays in this browser. 0 is off. 10 s is the default.
const QH_LONGRUN_KEY = 'qh.longrun.v1';
const QH_LONGRUN_CHOICES = [[0, 'Off'], [5, '5 s'], [10, '10 s'], [30, '30 s'], [60, '1 min'], [300, '5 min']];
const QH_LONGRUN_DEFAULT = 10;
function qhLongRunLoad() {
  try {
    const raw = localStorage.getItem(QH_LONGRUN_KEY);
    if (raw == null) return QH_LONGRUN_DEFAULT;
    const n = Number(raw);
    return QH_LONGRUN_CHOICES.some(([v]) => v === n) ? n : QH_LONGRUN_DEFAULT;
  } catch (e) { return QH_LONGRUN_DEFAULT; }
}
function qhLongRunStore(sec) {
  try { localStorage.setItem(QH_LONGRUN_KEY, String(sec)); } catch (e) {}
}
// The notice for one ended run, or null. `run` = { status, runMs, rowCount,
// name, awaitingDba }. Only 'done' and 'failed' get one: a refusal is a DBA
// decision, and the bell already tells it. A request that a DBA must run by
// hand (`awaitingDba`) has not ended. Returns { title, text }.
function qhLongRunNotice(run, sec) {
  const r = run || {};
  const limit = Number(sec) || 0;
  if (limit <= 0 || r.awaitingDba || typeof r.runMs !== 'number' || !isFinite(r.runMs) || r.runMs < limit * 1000) return null;
  const name = '“' + (r.name || 'Query') + '”';
  const dur = qhDurationLabel(r.runMs);
  if (r.status === 'failed') return { title: 'Query failed', text: name + ' failed after ' + dur + '.' };
  if (r.status !== 'done') return null;
  const n = r.rowCount;
  const rows = typeof n === 'number' && isFinite(n) && n >= 0 ? ' ' + n.toLocaleString('en-US') + (n === 1 ? ' row.' : ' rows.') : '';
  return { title: 'Query finished', text: name + ' finished in ' + dur + '.' + rows };
}
// Raise the browser notification of a long run. Only when the page is hidden,
// the bell switch is on and the browser gave permission. It never asks for
// permission. Returns the Notification, or null.
function qhRaiseRunNotif(note, ctx) {
  const c = ctx || {};
  if (!note || !c.hidden || !c.on || qhBrowserNotifPermission(c.Ctor) !== 'granted') return null;
  try {
    const n = new c.Ctor(note.title, { body: note.text, tag: c.tag || undefined });
    if (n) n.onclick = () => { try { window.focus(); } catch (e) {} if (c.onClick) c.onClick(); try { n.close(); } catch (e) {} };
    return n || null;
  } catch (e) { return null; }
}

// What a person's connections do to a statement: which databases run at once and
// which go to a DBA first (2026-10-24). The rule is the one the submit uses:
// read-only on a database that auto-approves runs at once. Read/write, schema
// changes, and read-only without auto-approve wait for a DBA. A super-admin runs
// everything at once, so the page says that in one line. A disabled connection is
// left out. The API sends no grant end date, so none is shown.
function qhAccessSummary(conns, isSuper) {
  if (isSuper) return { everything: true, once: [], dba: [] };
  const once = [], dba = [];
  (conns || []).forEach(c => {
    if (!c || c.disabled) return;
    (c.databases || []).forEach(d => {
      const row = { key: c.id + '/' + d.id, server: c.name || c.id, db: d.name || d.id, tier: d.tier || 'RO', grantEndsAt: d.grantEndsAt || null };
      (row.tier === 'RO' && qhAutoApproveRO(c, d) ? once : dba).push(row);
    });
  });
  return { everything: false, once, dba };
}

// When the access to one database ends (2026-10-24). `grantEndsAt` is an ISO
// string or null. Null means no end (or no grant) and gives null, so a row with
// no end prints nothing. Uses `qhEndState`, so "soon" is the same seven days as
// everywhere. Returns { state, text, short, tone, title }. Tone is calm for live,
// amber for soon, muted for ended. `short` is the tree chip text. `now` is for tests.
function qhGrantEnd(grantEndsAt, now) {
  const e = qhEndState(grantEndsAt, now);
  if (e.state === 'none') return null;
  const d = new Date(grantEndsAt);
  const full = isNaN(d.getTime()) ? String(grantEndsAt)
    : (typeof qhFmt === 'function' ? qhFmt(grantEndsAt) : d.toLocaleString());
  const span = e.label.indexOf('· ') >= 0 ? e.label.split('· ')[1].replace(/ left$/, '') : '';
  if (e.state === 'ended') return { state: 'ended', text: 'Ended', short: 'Ended', tone: 'muted', title: 'Ended ' + full };
  if (e.state === 'soon') return { state: 'soon', text: e.label, short: 'Ends in ' + span, tone: 'amber', title: 'Ends ' + full };
  return { state: 'live', text: e.label, short: '', tone: 'calm', title: 'Ends ' + full };
}

// The step list of one request (2026-10-24, rows rebuilt 2026-10-31). `timeline`
// is the server's list of { step, at, time?, outcome?, by? }. `time` is the
// instant in the display timezone, in the format of the Messages lines. Steps
// that the UI does not know are dropped. No list, or an empty one, gives [].
// The last row is the strong one. A row after the first also carries the wait
// since the step before it (`gap`). The card does not show the wait since
// 2026-12-18: the execution time row replaced it.
// `started` and `finished` are the run on the database when the server has it.
const QH_STEP_WORDS = { sent: 'Requested', decided: 'Decided', started: 'Query started', finished: 'Query finished' };
const QH_STEP_OUTCOMES = { approved: 'Approved', denied: 'Denied', changes_requested: 'Changes requested',
  withdrawn: 'Withdrawn', expired: 'Expired', completed: 'Succeeded', failed: 'Failed' };
// The word and the colour of an outcome always go together: a chip never
// shows state by colour alone. A person's approval is neutral, so that only
// the end of the run is green (2026-12-18). An approval by QueryHub has a
// colour of its own (`auto`), so it never reads as the end of the run.
const QH_STEP_TONES = { approved: 'neutral', completed: 'ok', denied: 'bad', failed: 'bad',
  changes_requested: 'warn', withdrawn: 'warn', expired: 'warn' };

// The execution time on the database as HH:mm:ss.fff: 359 -> "00:00:00.359".
// '' for a value that is missing or negative.
function qhExecTime(ms) {
  if (typeof ms !== 'number' || !(ms >= 0) || !isFinite(ms)) return '';
  const t = Math.round(ms);
  const p = (n, w) => String(n).padStart(w || 2, '0');
  return p(Math.floor(t / 3600000)) + ':' + p(Math.floor(t / 60000) % 60) + ':' + p(Math.floor(t / 1000) % 60) + '.' + p(t % 1000, 3);
}

// A wait as short text: "52 ms", "1.4 s", "42 s", "2 min 14 s", "1 h 5 min",
// "2 d 3 h". Milliseconds in. A negative or missing value gives ''.
function qhSpanText(ms) {
  if (typeof ms !== 'number' || !(ms >= 0)) return '';
  if (ms < 1000) return Math.round(ms) + ' ms';
  if (ms < 10000) return (Math.round(ms / 100) / 10) + ' s';
  const t = Math.round(ms / 1000);
  if (t < 60) return t + ' s';
  const part = (big, bigUnit, rest, restUnit) => big + ' ' + bigUnit + (rest ? ' ' + rest + ' ' + restUnit : '');
  if (t < 3600) return part(Math.floor(t / 60), 'min', t % 60, 's');
  if (t < 86400) return part(Math.floor(t / 3600), 'h', Math.floor((t % 3600) / 60), 'min');
  return part(Math.floor(t / 86400), 'd', Math.floor((t % 86400) / 3600), 'h');
}

// The run clock on the Run button (USR-035): the time since the 'started' step
// as m:ss ("0:07", "2:14", "75:03"). null when there is no 'started' step or
// its time does not parse.
function qhRunStartedAt(timeline) {
  if (!Array.isArray(timeline)) return null;
  const s = timeline.find(x => x && x.step === 'started');
  return s && s.at && !isNaN(new Date(s.at).getTime()) ? s.at : null;
}
function qhRunClock(startedAt, now) {
  const from = startedAt ? new Date(startedAt).getTime() : NaN;
  if (isNaN(from) || typeof now !== 'number') return null;
  const sec = Math.max(0, Math.floor((now - from) / 1000));
  return Math.floor(sec / 60) + ':' + String(sec % 60).padStart(2, '0');
}

// The clock of one step: the server's `time`, or, for a server that does not
// send it, the same layout from `at` in the browser's timezone.
function qhStepClock(s) {
  if (typeof s.time === 'string' && s.time) return s.time;
  const d = s.at ? new Date(s.at) : null;
  if (!d || isNaN(d.getTime())) return '';
  const p = (n, w) => String(n).padStart(w || 2, '0');
  return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate()) + ' ' + p(d.getHours()) + ':' +
    p(d.getMinutes()) + ':' + p(d.getSeconds()) + '.' + p(d.getMilliseconds(), 3);
}

function qhTimelineRows(timeline) {
  if (!Array.isArray(timeline)) return [];
  const rows = timeline.filter(s => s && QH_STEP_WORDS[s.step]).map((s, i) => {
    const o = (s.step === 'decided' || s.step === 'finished') && s.outcome ? String(s.outcome) : '';
    const by = s.by ? qhPersonName(String(s.by)) : '';
    // QueryHub approved it by itself: the same words as the Messages line.
    const auto = s.step === 'decided' && o === 'approved' && by === 'QueryHub';
    const word = auto ? 'Auto-approved'
      : (QH_STEP_OUTCOMES[o] || (o ? o.charAt(0).toUpperCase() + o.slice(1).replace(/_/g, ' ').toLowerCase() : ''));
    const ms = s.at ? new Date(s.at).getTime() : NaN;
    // "by a DBA (Jordan Ray)" when the server says that the approver is a DBA.
    // An automatic approval names nobody: the violet "Auto-approved" chip
    // already says that QueryHub decided (2026-12-19, as in the IdP app).
    const byText = auto ? '' : (by && s.step === 'decided' && s.role === 'dba' ? 'a DBA (' + by + ')' : by);
    return { key: s.step + i, step: s.step, label: QH_STEP_WORDS[s.step], outcome: word,
      tone: auto ? 'auto' : (QH_STEP_TONES[o] || ''), auto,
      by: byText, detail: s.detail ? String(s.detail) : '',
      execMs: s.step === 'finished' && typeof s.ms === 'number' && s.ms >= 0 ? s.ms : null,
      at: s.at || '', time: qhStepClock(s), ago: isNaN(ms) ? '' : qhAgo(s.at), ms, gap: '', gapTitle: '', strong: false };
  });
  rows.forEach((r, i) => {
    if (i === 0) return;
    r.gap = qhSpanText(r.ms - rows[i - 1].ms);
    if (r.gap) r.gapTitle = 'Time since ' + rows[i - 1].label;
  });
  if (rows.length) rows[rows.length - 1].strong = true;
  return rows;
}

// The Messages tab as one list (2026-12-07). The server tags each line that the
// timeline already shows with `step`; `detail: true` moves its text onto that
// step's row. The rest are the lines only Messages has: server notices,
// warnings, errors, masking, a hand-off to a DBA. An older server tags
// nothing, and the tab keeps its old layout (`tagged` is false).
// A line with `db: true` is the database's own output (PostgreSQL NOTICE,
// SQL Server PRINT). It goes to `db`, which the card shows as one block
// (2026-12-18).
function qhMessagesSplit(messages) {
  const list = Array.isArray(messages) ? messages : [];
  const details = {};
  const rest = [];
  const dbLines = [];
  let tagged = false;
  list.forEach(m => {
    if (!m) return;
    if (m.step) {
      tagged = true;
      if (m.detail) (details[m.step] = details[m.step] || []).push(String(m.text == null ? '' : m.text));
      return;
    }
    if (m.db) { dbLines.push(String(m.text == null ? '' : m.text)); return; }
    rest.push(m);
  });
  return { tagged, details, rest, db: dbLines };
}

// The number on the Messages tab. With the one list it counts only the lines
// under the steps, so a badge means "there is something to read".
function qhMessagesCount(messages, timeline) {
  const list = Array.isArray(messages) ? messages : [];
  const split = qhMessagesSplit(list);
  return split.tagged && qhTimelineRows(timeline).length ? split.rest.length + split.db.length : list.length;
}

// "2026-12-07" -> "7 Dec 2026". Anything else gives ''.
const QH_MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
function qhDateWords(ymd) {
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(ymd || ''));
  if (!m || !QH_MONTHS[Number(m[2]) - 1]) return '';
  return Number(m[3]) + ' ' + QH_MONTHS[Number(m[2]) - 1] + ' ' + m[1];
}

// The rows of the one-list Messages tab. The date is written once, in the
// head, so a row shows only its clock; a row on another day keeps its date.
// The extra details of a step (qhMessagesSplit) and, for a completed run, the
// row count join the row's own detail.
function qhStepRows(timeline, details, rowCount) {
  const rows = qhTimelineRows(timeline);
  const day = rows.length ? String(rows[0].time || '').slice(0, 10) : '';
  return rows.map(r => {
    const bits = [r.detail].concat((details && details[r.step]) || []);
    if (r.step === 'finished' && r.outcome === QH_STEP_OUTCOMES.completed && typeof rowCount === 'number') bits.push(qhCount(rowCount, 'row'));
    const t = String(r.time || '');
    const clock = day && t.slice(0, 10) === day && t.length > 11 ? t.slice(11) : t;
    return { ...r, detail: bits.filter(Boolean).join(' · '), clock };
  });
}

// The head of the one-list Messages tab: "7 Dec 2026 · Request #20208 · DDL ·
// 7 statements". Parts that are not known are left out.
function qhStepsHead(rows, reqId, classification) {
  const first = rows && rows[0];
  const date = first ? qhDateWords(first.time) : '';
  const tier = classification && classification.tier ? String(classification.tier).toUpperCase() : '';
  const n = classification && Array.isArray(classification.statements) ? classification.statements.length : 0;
  return [date, reqId != null && reqId !== '' ? 'Request #' + reqId : '', QH_TIER_WORDS[tier] ? tier : '',
    n ? qhCount(n, 'statement') : ''].filter(Boolean).join(' · ');
}

// "2 min 14 s from Sent to Decided": the whole run of the list, in words.
// Nothing for one step or for times that do not parse.
function qhTimelineTotal(rows) {
  if (!Array.isArray(rows) || rows.length < 2) return '';
  const first = rows[0], last = rows[rows.length - 1];
  const span = qhSpanText(last.ms - first.ms);
  return span ? span + ' from ' + first.label + ' to ' + last.label : '';
}

// Fleet run: one SQL text sent to many (connection, database) pairs as ONE
// bundle with ONE approval (admin only). The pair list is chosen here and is
// frozen at submit time: the server receives the explicit pairs, never a
// pattern, so what the admin saw is exactly what runs.

// Comma-separated list of globs, OR-ed. `*` = any run, `?` = one character,
// everything else is literal. Case-insensitive. A blank pattern matches all.
function qhFleetGlob(pattern, text) {
  const parts = String(pattern == null ? '' : pattern).split(',').map(p => p.trim()).filter(Boolean);
  if (!parts.length) return true;
  const t = String(text == null ? '' : text);
  return parts.some(p => {
    const src = p.split('').map(ch => (
      ch === '*' ? '.*' : ch === '?' ? '.' : ch.replace(/[.+^${}()|[\]\\\-\/]/g, '\\$&')
    )).join('');
    return new RegExp('^' + src + '$', 'is').test(t);
  });
}

// Every usable (connection, database) pair of the caller, sorted by alias then
// database. `meta` is keyed by connection id: { tags, owners }. May be missing.
function qhFleetPairs(connections, meta) {
  const out = [];
  (connections || []).forEach(conn => {
    if (!conn || conn.disabled || !Array.isArray(conn.databases)) return;
    const m = (meta && meta[conn.id]) || {};
    conn.databases.forEach(db => {
      if (!db || !db.tier) return;
      out.push({
        key: conn.id + '/' + db.id,
        connectionId: conn.id,
        databaseId: db.id,
        alias: conn.name || conn.id,
        engine: conn.engine || '',
        env: conn.env || '',
        tier: db.tier,
        tags: m.tags || {},
        owners: (m.owners || []).map(o => (o && (o.displayName || o.name)) || '').filter(Boolean),
      });
    });
  });
  const cmp = (a, b) => (a < b ? -1 : a > b ? 1 : 0);
  return out.sort((a, b) => cmp(String(a.alias).toLowerCase(), String(b.alias).toLowerCase())
    || cmp(String(a.databaseId).toLowerCase(), String(b.databaseId).toLowerCase()));
}

// Keep the pairs that pass every set field of f = { glob, engine, env, tag, owner }.
function qhFleetFilter(pairs, f) {
  const o = f || {};
  const lc = (s) => String(s == null ? '' : s).toLowerCase();
  const tagWant = String(o.tag || '').trim();
  const ownerWant = lc(String(o.owner || '').trim());
  return (pairs || []).filter(p => {
    if (String(o.glob || '').trim()
        && !(qhFleetGlob(o.glob, p.alias) || qhFleetGlob(o.glob, p.alias + '/' + p.databaseId))) return false;
    if (o.engine && p.engine !== o.engine) return false;
    if (o.env && p.env !== o.env) return false;
    if (tagWant) {
      const tags = p.tags || {};
      const eq = tagWant.indexOf('=');
      if (eq > 0) {
        const k = tagWant.slice(0, eq).trim(), v = lc(tagWant.slice(eq + 1).trim());
        if (lc(tags[k]) !== v || tags[k] == null) return false;
      } else if (!Object.keys(tags).some(k => lc(tags[k]) === lc(tagWant))) return false;
    }
    if (ownerWant && !(p.owners || []).some(n => lc(n) === ownerWant)) return false;
    return true;
  });
}

function qhFleetTierRank(tier) {
  const i = ['RO', 'RW', 'DDL'].indexOf(String(tier == null ? '' : tier).toUpperCase());
  return i;
}
function qhFleetCovers(pair, needTier) {
  const have = qhFleetTierRank(pair && pair.tier), need = qhFleetTierRank(needTier);
  return have >= 0 && need >= 0 && have >= need;
}
// A read-only fleet run keeps going past a failed item. Anything that writes stops.
function qhFleetDefaultOnFailure(tier) {
  return qhFleetTierRank(tier) === 0 ? 'continue' : 'stop';
}

// ---------- Fleet run results (M12c, 2026-11-13) ----------
// GET /bundles/{id} gives each item one state. The page counts the states and
// names every failure. `not_run` covers a denial, a withdrawal, an expiry and
// an item that a stop-at-first-failure run skipped.
const QH_FLEET_STATES = ['ok', 'failed', 'not_run', 'running', 'waiting'];
const QH_FLEET_STATE_INFO = {
  ok:      { label: 'OK',      word: 'ok',      cls: 'is-ok' },
  failed:  { label: 'Failed',  word: 'failed',  cls: 'is-bad' },
  not_run: { label: 'Not run', word: 'not run', cls: 'is-skip' },
  running: { label: 'Running', word: 'running', cls: 'is-run' },
  waiting: { label: 'Waiting', word: 'waiting', cls: 'is-wait' },
};
// An unknown state from a newer server reads as waiting, so the page polls on.
function qhFleetStateOf(item) {
  const s = item && item.state;
  return QH_FLEET_STATE_INFO[s] ? s : 'waiting';
}
function qhFleetStateInfo(state) { return QH_FLEET_STATE_INFO[state] || QH_FLEET_STATE_INFO.waiting; }

// { counts, total, done, line }. `line` names the states that have items, in a
// fixed order: '38 ok · 3 failed · 2 not run'. `done` is true when no item
// waits or runs, so the page stops polling. A bundle with no items is done.
function qhFleetSummary(items) {
  const list = Array.isArray(items) ? items : [];
  const counts = {};
  QH_FLEET_STATES.forEach(k => { counts[k] = 0; });
  list.forEach(i => { counts[qhFleetStateOf(i)] += 1; });
  const line = QH_FLEET_STATES.filter(k => counts[k] > 0)
    .map(k => counts[k] + ' ' + QH_FLEET_STATE_INFO[k].word).join(' · ');
  return { counts, total: list.length, done: counts.running === 0 && counts.waiting === 0, line };
}

// The page title. A batch and a fleet run both have a bundle id.
function qhBundleTitle(kind, id) {
  return (kind === 'fleet' ? 'Several databases' : kind === 'batch' ? 'Batch' : 'Bundle') + ' B#' + id;
}

// ----- Open tabs shared by two browser tabs (qh.workspace.v1) -----
// Each browser tab writes its open tabs to the same localStorage key. Without a
// merge the last writer wins, and the other browser tab loses its unsaved SQL
// on the next reload. The rules follow the IdP workspace autosave.

// The record as it is stored. An older page reads this shape, so keep it.
function qhWorkspaceSlim(tabs, activeId, now) {
  const at = now || Date.now();
  return { activeId, savedAt: at, tabs: (tabs || []).map(t => ({ id: t.id, kind: t.kind, bundleId: t.bundleId || undefined, name: t.name, sql: t.sql, conn: t.conn, db: t.db,
    // reqId is persisted so a reload does not change the number a tab has been showing.
    reqId: t.reqId, qid: t.qid, touchedAt: t.touchedAt || at,
    // An auto-named tab and a tab with no target yet stay so after a reload.
    autoName: t.autoName, unpicked: t.unpicked === true ? true : undefined,
    // The default schema. Written only when set, so a tab without one keeps
    // the record shape that an older page reads.
    ...(t.schema ? { schema: t.schema } : null),
    // Pinned results: the request id, statement and label only, never rows.
    // Written only when the tab has a pin, for the same reason as schema.
    ...(Array.isArray(t.pins) && t.pins.length ? { pins: qhPinsClean(t.pins) } : null),
    // Colour rules of the result grid (2026-12-10). Only the rule definitions
    // are stored, never a result value. Written only when the tab has rules.
    ...(Array.isArray(t.colorRules) && t.colorRules.length ? { colorRules: qhCrNormalize(t.colorRules) } : null) })) };
}

// ----- Pinned results (2026-12-10) -----
// A pin keeps a finished result of an editor tab reachable after the next run.
// The rows stay on the server. A pin holds only the request id, the statement
// number and a label. The grid reads the rows through qhApi.result, the same
// path and the same PII masking as the live result. The workspace stores the
// pins, so they survive a reload. The server deletes old results
// (results_ttl_hours), so a pin can point at a result that is gone.
const QH_PIN_MAX = 5;
const QH_PIN_HEAD_MAX = 80;
const QH_PIN_LABEL_HEAD = 22;
function qhPinKey(p) { return p && p.reqId != null ? String(p.reqId) + ':' + (p.statement || 1) : ''; }
// The SQL on one line, password literals masked, cut to `max` characters.
function qhPinSqlHead(sql, max) {
  const flat = String(qhMaskPasswordLiterals(String(sql || ''))).replace(/\s+/g, ' ').trim();
  const lim = max || QH_PIN_HEAD_MAX;
  return flat.length > lim ? flat.slice(0, lim - 1) + '…' : flat;
}
// One stored pin with only the known fields, or null when it has no request id.
function qhPinClean(p) {
  if (!p || typeof p !== 'object') return null;
  const okId = (typeof p.reqId === 'number' && Number.isFinite(p.reqId)) || (typeof p.reqId === 'string' && p.reqId !== '');
  if (!okId) return null;
  const out = { reqId: p.reqId, statement: Number.isInteger(p.statement) && p.statement >= 1 ? p.statement : 1,
    head: typeof p.head === 'string' ? qhPinSqlHead(p.head) : '', at: typeof p.at === 'string' ? p.at : null };
  if (typeof p.conn === 'string' && p.conn) out.conn = p.conn;
  if (typeof p.db === 'string' && p.db) out.db = p.db;
  if (p.unmasked === true) out.unmasked = true;
  return out;
}
// A clean list: no duplicates, at most QH_PIN_MAX, the newest kept.
function qhPinsClean(list) {
  if (!Array.isArray(list)) return [];
  const seen = new Set();
  const out = [];
  for (const raw of list) {
    const p = qhPinClean(raw);
    if (!p || seen.has(qhPinKey(p))) continue;
    seen.add(qhPinKey(p));
    out.push(p);
  }
  return out.slice(-QH_PIN_MAX);
}
// A pin for the result on screen. `o`: { reqId, result, sql, conn, db, unmasked, at }.
// The label uses the server's snippet of the statement when it has one. That
// text describes what ran. The editor text can change after the run.
function qhPinFrom(o) {
  const res = (o && o.result) || {};
  const n = res.statement || 1;
  const lab = Array.isArray(res.statements) ? res.statements.find(s => s && s.n === n) : null;
  return qhPinClean({ reqId: o && o.reqId, statement: n, head: (lab && lab.snippet) || (o && o.sql) || '',
    at: o && o.at ? new Date(o.at).toISOString() : new Date().toISOString(),
    conn: o && o.conn, db: o && o.db, unmasked: !!(o && o.unmasked) });
}
// Add a pin. The sixth pin removes the oldest one. Returns { pins, added, dropped }.
// `added` is false when the same request and statement is already pinned.
function qhPinsAdd(list, pin) {
  const cur = qhPinsClean(list);
  const p = qhPinClean(pin);
  if (!p || cur.some(x => qhPinKey(x) === qhPinKey(p))) return { pins: cur, added: false, dropped: null };
  const next = [...cur, p];
  const dropped = next.length > QH_PIN_MAX ? next.shift() : null;
  return { pins: next, added: true, dropped };
}
function qhPinsRemove(list, key) { return qhPinsClean(list).filter(p => qhPinKey(p) !== key); }
// The local time of a pin as HH:MM, or '' when it has none.
function qhPinTime(p) {
  const d = p && p.at ? new Date(p.at) : null;
  if (!d || isNaN(d.getTime())) return '';
  return String(d.getHours()).padStart(2, '0') + ':' + String(d.getMinutes()).padStart(2, '0');
}
// The chip text: statement number, a short SQL head and the time.
function qhPinLabel(p) {
  if (!p) return '';
  const head = (p.head || '').length > QH_PIN_LABEL_HEAD ? p.head.slice(0, QH_PIN_LABEL_HEAD - 1) + '…' : (p.head || 'Result');
  const tm = qhPinTime(p);
  return '#' + (p.statement || 1) + ' ' + head + (tm ? ' · ' + tm : '');
}
// The hover text: the whole stored SQL head and the request id.
function qhPinTitle(p) {
  if (!p) return '';
  const tm = qhPinTime(p);
  return (p.head || 'Result') + '\nRequest #' + p.reqId + ' · result ' + (p.statement || 1) + (tm ? ' · ' + tm : '');
}

// Colour rules of the result grid (2026-12-10). The colours are theme tokens,
// so each one reads well in both brands, light and dark. The key is what a
// tab stores. The label names the token, not a hue: the accent colour
// differs per brand.
const QH_CR_COLORS = [
  ['accent', 'Accent', 'var(--brand-adaptive-medium)'],
  ['accent2', 'Accent, strong', 'var(--brand-adaptive-strong)'],
  ['amber', 'Amber', 'var(--warning-adaptive-medium)'],
  ['red', 'Red', 'var(--danger-adaptive-medium)'],
  ['red2', 'Red, strong', 'var(--danger-adaptive-strong)'],
  ['grey', 'Grey', 'var(--adaptive-bold)'],
];
const QH_CR_OPS = [
  ['eq', '='], ['ne', '≠'], ['gt', '>'], ['ge', '≥'], ['lt', '<'], ['le', '≤'],
  ['contains', 'contains'], ['starts', 'starts with'],
  ['null', 'is null'], ['notnull', 'is not null'], ['regex', 'matches regex'],
];
const QH_CR_MAX = 20;
const QH_CR_VALUE_MAX = 500;
// The stored shape of a rule list: at most QH_CR_MAX rules, each exactly
// { col, op, value, color, scope }. `col` '' means any column. A rule with an
// unknown operator is dropped. An unknown colour or scope takes the first one.
function qhCrNormalize(list) {
  if (!Array.isArray(list)) return [];
  const ops = new Set(QH_CR_OPS.map(o => o[0]));
  const colors = new Set(QH_CR_COLORS.map(c => c[0]));
  const out = [];
  for (const r of list) {
    if (out.length >= QH_CR_MAX) break;
    if (!r || typeof r !== 'object' || !ops.has(r.op)) continue;
    out.push({
      col: typeof r.col === 'string' ? r.col : '',
      op: r.op,
      value: r.value == null ? '' : String(r.value).slice(0, QH_CR_VALUE_MAX),
      color: colors.has(r.color) ? r.color : QH_CR_COLORS[0][0],
      scope: r.scope === 'row' ? 'row' : 'cell',
    });
  }
  return out;
}
// True when the server says the result is gone (deleted after its time to live).
function qhPinGone(e) { return !!e && (e.status === 404 || e.status === 410); }

// A parsed record, or null when the text is not a workspace.
function qhParseWorkspace(raw) {
  try {
    const w = typeof raw === 'string' ? JSON.parse(raw) : raw;
    if (!w || !Array.isArray(w.tabs)) return null;
    return { activeId: w.activeId, tabs: w.tabs.filter(t => t && t.id != null) };
  } catch (e) { return null; }
}

// The stored fields that the merge compares. touchedAt is left out: it is a
// clock, not content, and a tab without one gets a new value on every write.
const QH_WS_FIELDS = ['kind', 'bundleId', 'name', 'sql', 'conn', 'db', 'reqId', 'qid', 'autoName', 'unpicked', 'pins', 'colorRules', 'schema'];
function qhWsTabRow(t) {
  const row = {};
  QH_WS_FIELDS.forEach(k => {
    let v = t[k];
    // No pins and an empty list are the same record.
    if (k === 'pins') { const c = qhPinsClean(v); v = c.length ? c : undefined; }
    else if (k === 'unpicked') v = v === true ? true : undefined;
    else if (k === 'colorRules') v = Array.isArray(v) && v.length ? qhCrNormalize(v) : undefined;
    else if (k === 'autoName') v = (v === true || v === false) ? v : undefined;
    else if (v == null || v === '') v = (k === 'sql' || k === 'name') ? (v || '') : undefined;
    row[k] = v;
  });
  return JSON.stringify(row);
}

// A stored tab as a live tab. A reload (qhLoadWorkspace) and the merge both use it.
// The number in a tab id of this app's own form ('t12' -> 12), else 0.
// Another client can save ids such as 'tab-1796249810338-1-ba17e409d7cb2b44'.
// Taking all the digits of that id gave a number past 2^53. The tab counter
// then stopped counting, every new tab got the same id, and a click on a new
// tab opened the old one (2026-12-03). So only the 't<n>' form counts, and
// only while n is a safe integer.
function qhTabSeqOf(id) {
  const m = /^t(\d+)$/.exec(String(id));
  if (!m) return 0;
  const n = Number(m[1]);
  return Number.isSafeInteger(n) ? n : 0;
}

// A tab saved without the autoName flag gets it from qhNameTabs (legacy rule).
function qhWsHydrate(t, now) {
  return { id: t.id, kind: t.kind, bundleId: t.bundleId || undefined, name: t.name, sql: t.sql, conn: t.conn, db: t.db, reqId: t.reqId, qid: t.qid,
    touchedAt: t.touchedAt || now || Date.now(), dirty: false, result: null, status: null, runMs: null, messages: [], audit: [],
    autoName: (t.autoName === true || t.autoName === false) ? t.autoName : undefined,
    unpicked: t.unpicked === true ? true : undefined,
    schema: typeof t.schema === 'string' && t.schema ? t.schema : null,
    ...(Array.isArray(t.pins) && t.pins.length ? { pins: qhPinsClean(t.pins) } : null),
    // Only a tab with rules gets the key, so other tabs keep their shape.
    ...(Array.isArray(t.colorRules) && t.colorRules.length ? { colorRules: qhCrNormalize(t.colorRules) } : null) };
}

const QH_WS_COPY_SUFFIX = ' (other browser tab)';

// Three-way merge of the open tabs. base = the record this browser tab last
// wrote or read. mine = this browser tab's live tabs. theirs = the record in
// storage now. Each is { tabs, activeId }. newId() gives a free tab id for a
// conflict copy. Returns { tabs, activeId, changed }. When nothing changes,
// tabs is mine.tabs itself.
function qhMergeWorkspace(base, mine, theirs, newId) {
  const b = (base && base.tabs) || [];
  const m = (mine && mine.tabs) || [];
  const th = (theirs && theirs.tabs) || [];
  const baseById = new Map(b.map(t => [t.id, t]));
  const mineById = new Map(m.map(t => [t.id, t]));
  const theirById = new Map(th.map(t => [t.id, t]));
  const ids = new Set([...mineById.keys(), ...theirById.keys()]);
  let seq = 0;
  ids.forEach(id => { const n = qhTabSeqOf(id); if (n > seq) seq = n; });
  const nextId = () => {
    let id = typeof newId === 'function' ? newId() : 't' + (++seq);
    while (ids.has(id)) id = typeof newId === 'function' ? newId() : 't' + (++seq);
    ids.add(id);
    return id;
  };
  const out = [];
  let touched = false;
  for (const mt of m) {
    const tt = theirById.get(mt.id);
    const bt = baseById.get(mt.id);
    const mineRow = qhWsTabRow(mt);
    const baseRow = bt ? qhWsTabRow(bt) : null;
    if (!tt) {
      // Closed there: it goes when it is unchanged here, it stays when it was edited or added here.
      if (mineRow !== baseRow) out.push(mt); else touched = true;
      continue;
    }
    const theirRow = qhWsTabRow(tt);
    if (mineRow === theirRow) out.push(mt);
    else if (mineRow === baseRow) {
      // Changed only there: take their stored fields, keep the live ones (result, dirty) here.
      const h = qhWsHydrate(tt);
      out.push({ ...mt, kind: h.kind, bundleId: h.bundleId, name: h.name, sql: h.sql, conn: h.conn, db: h.db,
        reqId: h.reqId, qid: h.qid, autoName: h.autoName, unpicked: h.unpicked, schema: h.schema, pins: h.pins, touchedAt: h.touchedAt });
      touched = true;
    } else if (theirRow === baseRow || mt.sql === tt.sql) out.push(mt);
    else {
      // Changed on both sides with different SQL: keep mine, add theirs as a copy right after it.
      // The copy is a new draft, so it takes no reserved number from the original.
      const copy = { ...qhWsHydrate(tt), id: nextId(), name: (tt.name || 'Untitled query') + QH_WS_COPY_SUFFIX,
        autoName: false, dirty: true, reqId: undefined, qid: undefined };
      out.push(mt, copy);
      touched = true;
    }
  }
  for (const tt of th) {
    if (mineById.has(tt.id)) continue;
    const bt = baseById.get(tt.id);
    // Added there, or edited there after it was closed here: keep it. Closed here and unchanged there: it goes.
    if (!bt || qhWsTabRow(tt) !== qhWsTabRow(bt)) { out.push(qhWsHydrate(tt)); touched = true; }
  }
  const mineActive = mine && mine.activeId;
  const at = m.findIndex(t => t.id === mineActive);
  const surviving = new Set(out.map(t => t.id));
  const neighbour = m.slice(at + 1).find(t => surviving.has(t.id))
    || m.slice(0, Math.max(at, 0)).reverse().find(t => surviving.has(t.id));
  const activeId = surviving.has(mineActive) ? mineActive : ((neighbour || out[0] || {}).id || '');
  const changed = touched || activeId !== mineActive;
  return { tabs: touched ? out : m, activeId, changed };
}

// A port of query_safety.mask_password_literals (same pattern, same mask).
// It lives here, not in qh-api.jsx, because every page and test loads this
// file. The prototype page loads qh-api-mock.jsx instead of qh-api.jsx.
// Python re.I | re.S is the JS flags `gis`. Group 2 is the dollar-quote tag.
// The server never stores a password literal in plain text, so the workspace
// PUT masks them here too. The server masks again as a backstop.
const QH_PASSWORD_MASK = "'***REDACTED***'";
const QH_PASSWORD_LITERAL = new RegExp(
  "(\\b(?:ENCRYPTED\\s+)?PASSWORD\\s*=?\\s*)"
  + "(?:E'(?:[^'\\\\]|\\\\.|'')*'"
  + "|N?'(?:[^']|'')*'"
  + "|(\\$[A-Za-z_0-9]*\\$).*?\\2)", 'gis');
function qhMaskPasswordLiterals(text) {
  if (typeof text !== 'string' || !text) return text;
  return text.replace(QH_PASSWORD_LITERAL, (m, head) => head + QH_PASSWORD_MASK);
}
// A copy of `obj` with every string VALUE masked. Keys and non-strings stay.
function qhMaskPasswordsIn(obj) {
  if (typeof obj === 'string') return qhMaskPasswordLiterals(obj);
  if (Array.isArray(obj)) return obj.map(qhMaskPasswordsIn);
  if (obj && typeof obj === 'object') {
    const out = {};
    Object.keys(obj).forEach(k => { out[k] = qhMaskPasswordsIn(obj[k]); });
    return out;
  }
  return obj;
}

// ----- Open tabs and preferences on the server (2026-11-20) -----
// The server keeps one copy of the open tabs and one copy of the UI preferences
// per person (GET/PUT/DELETE /api/me/workspace/{kind}). Server data enters the
// tabs only at page start and after a 409. It never enters on a timer or while
// the person types: PR 389 showed that an echo of a write drops keystrokes.
const QH_WS_SYNC_DEBOUNCE_MS = 3000;
const QH_PREFS_POLL_MS = 5000;
// The last server copy that this browser read or wrote: { version, data }. It is
// the merge base at the next page start, so a tab that changed only on another
// device is taken, not copied. It holds SQL, so sign-out clears it.
const QH_WS_SERVER_KEY = 'qh.workspace.server.v1';
// UI preferences only. Never the workspace, saved queries, sessions, history,
// drafts, tokens, hidden databases or favorites. Sizes that depend on the screen
// (qh.sidewidth.v1, qh.resheight.v1) and per-browser switches (browser
// notifications, results to Slack) stay out too.
const QH_PREFS_SYNC_KEYS = ['qh.prefs.v1', 'qh.wrap.v1', 'qh.f8blank.v1', 'qh.params.v1', 'qh.lint.v1',
  'qh.alias.v1', 'qh.fmt.v1', 'qh.ac.size.v1', 'qh.treeview.v1', 'qh.snipsort.v1', 'qh.longrun.v1', 'qh.planview.v1',
  'qh.treegroup.v1', 'qh.treesys.v1'];
const QH_PREFS_MAX_CHARS = 4000;

// The whitelisted preference keys that this browser has, as { key: text }.
function qhPrefsSnapshot(storage) {
  const out = {};
  if (!storage) return out;
  QH_PREFS_SYNC_KEYS.forEach(k => {
    try {
      const v = storage.getItem(k);
      if (typeof v === 'string' && v.length <= QH_PREFS_MAX_CHARS) out[k] = v;
    } catch (e) { /* storage off */ }
  });
  return out;
}

// Write the whitelisted keys of `data` to storage. Every other key is ignored.
// With onlyMissing, a key that this browser has already keeps its value.
// Returns the keys that it wrote.
function qhPrefsApply(storage, data, onlyMissing) {
  const written = [];
  if (!storage || !data || typeof data !== 'object' || Array.isArray(data)) return written;
  QH_PREFS_SYNC_KEYS.forEach(k => {
    const v = data[k];
    if (typeof v !== 'string' || v.length > QH_PREFS_MAX_CHARS) return;
    try {
      const cur = storage.getItem(k);
      if (cur === v || (onlyMissing && cur != null)) return;
      storage.setItem(k, v);
      written.push(k);
    } catch (e) { /* storage off */ }
  });
  return written;
}

// The tweaks (theme, density, font size) in a stored qh.prefs.v1 text. Only
// known keys with the type of the default. `brand` stays per session.
function qhPrefsTweaks(raw, defaults) {
  const out = {};
  try {
    const saved = typeof raw === 'string' ? JSON.parse(raw) : null;
    if (!saved || typeof saved !== 'object') return out;
    Object.keys(defaults || {}).forEach(k => {
      if (k === 'brand') return;
      if (k in saved && typeof saved[k] === typeof defaults[k]) out[k] = saved[k];
    });
  } catch (e) { /* not JSON */ }
  return out;
}

// The content of the open tabs without the clocks (savedAt, touchedAt). Two
// equal keys need no PUT.
function qhWsSyncKey(tabs, activeId) {
  return String(activeId || '') + '\u0002' + (tabs || []).map(t => t.id + '\u0000' + qhWsTabRow(t)).join('\u0001');
}

// True when the tabs hold nothing that a person made: only the welcome and
// What's new pages and query tabs with no SQL and no target.
function qhWsIsBlank(tabs) {
  return (tabs || []).every(t => t.kind === 'welcome' || t.kind === 'whatsnew'
    || (!t.kind && !String(t.sql || '').trim() && !t.conn));
}

// The stored last server copy (QH_WS_SERVER_KEY text) as { version, rec }, or null.
function qhWsServerBase(raw) {
  try {
    const w = typeof raw === 'string' ? JSON.parse(raw) : raw;
    if (!w || typeof w !== 'object') return null;
    const rec = qhParseWorkspace(w.data);
    return rec ? { version: Number(w.version) || 0, rec } : null;
  } catch (e) { return null; }
}

// The person who owns the local copy of the open tabs (qh.workspace.v1). A
// session that expires does not clear storage. Without an owner, the next person
// on a shared browser would see the open tabs and SQL of the last person.
const QH_WS_OWNER_KEY = 'qh.workspace.owner.v1';

// The owner id of a signed-in user, or '' when there is no user. The server
// sync keys on the same id.
function qhWsOwnerOf(user) {
  return user ? String(user.slackId || user.id || user.email || 'me') : '';
}

// What a sign-in by `userKey` does to the local workspace. storedOwner is the
// text in QH_WS_OWNER_KEY.
//   none   no user: change nothing.
//   stamp  the stored copy has no owner (saved before this check): keep it and write the owner.
//   keep   the same person: keep it, so a session expiry loses no draft.
//   drop   another person: clear it and the other per-user keys.
function qhWsOwnerPlan(storedOwner, userKey) {
  if (!userKey) return 'none';
  if (typeof storedOwner !== 'string' || !storedOwner) return 'stamp';
  return storedOwner === userKey ? 'keep' : 'drop';
}

// Apply qhWsOwnerPlan to storage and return the plan. On drop, remove userKeys
// (the list that sign-out clears) and the last server copy, which holds SQL too.
// On stamp and on drop, write the new owner. On keep, change nothing.
function qhWsClaimStorage(storage, userKey, userKeys) {
  let owner = null;
  try { owner = storage.getItem(QH_WS_OWNER_KEY); } catch (e) { return 'none'; }
  const plan = qhWsOwnerPlan(owner, userKey);
  if (plan === 'none' || plan === 'keep') return plan;
  if (plan === 'drop') {
    (userKeys || []).concat([QH_WS_SERVER_KEY]).forEach((k) => {
      try { storage.removeItem(k); } catch (e) { /* storage off */ }
    });
  }
  try { storage.setItem(QH_WS_OWNER_KEY, userKey); } catch (e) { /* storage off */ }
  return plan;
}

// What the first GET means for the open tabs. local = { tabs, activeId } live.
// server = the GET answer. base = the last server copy that this browser kept
// ({ tabs, activeId } or null). newId gives a free tab id for a conflict copy.
//   off   sync is off or the answer is not a workspace answer.
//   push  the server has no tabs: keep the local tabs and send them.
//   take  this browser has no tabs of its own: take the server copy as it is.
//   merge three-way merge (qhMergeWorkspace) of base, local and server.
function qhWsSyncStart(local, server, base, newId) {
  if (!server || server.enabled !== true) return { action: 'off' };
  const version = Number(server.version) || 0;
  const rec = server.data == null ? null : qhParseWorkspace(server.data);
  if (!rec || !rec.tabs.length) return { action: 'push', version, rec: null };
  if (qhWsIsBlank(local && local.tabs)) return { action: 'take', version, rec };
  const merged = qhMergeWorkspace(base || null, local, rec, newId);
  return { action: 'merge', version, rec, merged };
}

// The server copy that a 409 carries, as { version, data }, or null. The body
// can sit at the top level, under `detail` or under `error`.
function qhWsConflictOf(e) {
  if (!e || e.status !== 409) return null;
  const b = e.body;
  const places = [b, b && b.detail, b && b.error, e];
  for (const p of places) {
    if (p && typeof p === 'object' && p.version != null && 'data' in p) return { version: Number(p.version) || 0, data: p.data };
  }
  return null;
}

// A 404 (sync is off) or a 413 (too large) stops the sync for this page load.
function qhWsSyncStops(e) {
  return !!(e && (e.status === 404 || e.status === 413));
}

// The content of the open tabs without the order, the active tab and the clocks.
// Two browser tabs of one browser hold the same tabs in their own order and with
// their own active tab, so a PUT from each carries an equal content key.
function qhWsContentKey(tabs) {
  return (tabs || []).map(t => t.id + '\u0000' + qhWsTabRow(t)).sort().join('\u0001');
}

// A merge base from the tabs of `theirs` that one of the other records holds with
// the same content. Tab ids are not unique across devices, so a local record is
// not a server copy: a tab counts as unchanged only where both sides hold the
// same content. Returns null when there is no other record.
function qhWsAgreedBase(theirs, ...others) {
  const recs = others.filter(r => r && Array.isArray(r.tabs));
  if (!theirs || !Array.isArray(theirs.tabs) || !recs.length) return null;
  const rows = recs.map(r => new Map(r.tabs.map(t => [t.id, qhWsTabRow(t)])));
  return { activeId: theirs.activeId, tabs: theirs.tabs.filter(t => {
    const row = qhWsTabRow(t);
    return rows.some(m => m.get(t.id) === row);
  }) };
}

// What a 409 on the open-tabs PUT means. Each record is { tabs, activeId } or null.
//   sent    the record that the failed PUT carried.
//   live    the live tabs of this page now.
//   theirs  the server copy that the 409 carries.
//   base    the last server copy that this page read or wrote.
//   local   the record of this browser's local storage that this page last read or wrote.
// Returns one of:
//   { kind: 'adopt' }        the server holds these tabs already (another browser
//                            tab of this browser sent them first): take the version, merge nothing.
//   { kind: 'merge', base }  a three-way merge of the live tabs and theirs on `base`.
//   { kind: 'retry' }        no base at all: take the version and send the live tabs again.
function qhWs409Plan({ sent, live, theirs, base, local }) {
  const th = theirs || { activeId: '', tabs: [] };
  const key = qhWsContentKey(th.tabs);
  if ((sent && key === qhWsContentKey(sent.tabs)) || (live && key === qhWsContentKey(live.tabs))) return { kind: 'adopt' };
  if (base) return { kind: 'merge', base };
  const agreed = qhWsAgreedBase(th, local, sent);
  return agreed ? { kind: 'merge', base: agreed } : { kind: 'retry' };
}

// The merged tabs, with the live tab object kept where the merge changed nothing
// that the stored fields hold. The active tab also keeps its object when its SQL
// is the same, so the editor keeps the caret. Returns prev itself when every tab
// is the live one in the same order.
function qhWsKeepLive(prev, next, activeId) {
  const live = prev || [];
  const byId = new Map(live.map(t => [t.id, t]));
  const out = (next || []).map(t => {
    const p = byId.get(t.id);
    if (!p || p === t) return t;
    if (qhWsTabRow(p) === qhWsTabRow(t)) return p;
    if (t.id === activeId && p.sql === t.sql) return p;
    return t;
  });
  return (out.length === live.length && out.every((t, i) => t === live[i])) ? live : out;
}

// ---------- Requests and approvals: one row model (2026-12-07) ----------
// The admin inbox lists five kinds of pending work in one standard table:
//   query   a query that waits for approval (GET /admin/queue)
//   manual  approved DDL that a DBA must run by hand (GET /admin/manual-runs)
//   access  an access request for a connection (GET /admin/endpoint-requests)
//   window  an auto-approve window request (GET /admin/auto-approve-requests)
//   change  a change that a Jr DBA asked for (GET /admin/change-requests)
// Each list already holds only the rows that this admin may decide. The server
// filters them, so the inbox merges them on the client and adds no rule.
const QH_INBOX_KINDS = ['query', 'manual', 'access', 'window', 'change'];
const QH_INBOX_KIND_LABEL = { query: 'Query', manual: 'Run manually', access: 'Access', window: 'Auto-approve', change: 'Change' };
const QH_INBOX_WAITING = 'Waiting for a decision';

// The server and the tier ride in front of the stored reason of an access
// request ("[server: x] [requested tier: RO] ..."). The card shows both above
// it, so it shows the reason the requester wrote, without them.
function qhErReason(r) {
  return String(r || '').replace(/^\s*\[server: [^\]]*\]\s*/, '').replace(/^\s*\[requested tier: [^\]]*\]\s*/, '');
}

// The window of an auto-approve request: `windowLabel` ("8h", "7 days"). The
// days fallback is for a payload without a label. Null when neither is there.
function qhInboxWindowLabel(r) {
  if (!r) return null;
  if (r.windowLabel) return r.windowLabel;
  return r.days ? r.days + (r.days === 1 ? ' day' : ' days') : null;
}

function qhInboxRow(kind, src, p) {
  return {
    key: kind + ':' + src.id, kind, kindLabel: QH_INBOX_KIND_LABEL[kind], id: src.id, src,
    who: p.who || '', whoHandle: p.whoHandle || '', conn: p.conn || '', db: p.db || '',
    target: p.target || (p.conn || '?') + ' / ' + (p.db || 'all databases'),
    tier: p.tier || '', tierLabel: p.tierLabel || p.tier || '', at: p.at || null,
    status: p.status || QH_INBOX_WAITING, reason: p.reason || '', summary: p.summary || '',
    ddl: !!p.ddl, bundle: p.bundle || null,
  };
}

// The lists as one list of rows. `st` is the admin state hook (or any object
// with the same arrays).
function qhInboxRows(st) {
  const s = st || {};
  const out = [];
  (s.queue || []).forEach(it => {
    const sub = it.submitter || {};
    const reason = it.justification || it.reason || '';
    out.push(qhInboxRow('query', it, {
      who: qhPersonName(sub.name) || sub.slackId, whoHandle: sub.name || sub.slackId,
      conn: it.connectionId, db: it.databaseId, tier: it.tier, at: it.submittedAt,
      reason, summary: qhSqlStart(it.sql, 120), ddl: !!(it.escalate || it.tier === 'DDL'),
      bundle: it.bundleId ? (it.bundlePosition ? it.bundlePosition + ' of ' + (it.bundleSize || '?') : 'Batch') : null,
    }));
  });
  (s.manualRuns || []).forEach(it => {
    const rq = it.requester || {};
    out.push(qhInboxRow('manual', it, {
      who: qhPersonName(rq.name) || rq.slackId, whoHandle: rq.name || rq.slackId,
      conn: it.connectionId, db: it.databaseId, tier: it.tier, at: it.escalatedAt || it.createdAt,
      status: 'Waiting for a DBA to run it', reason: it.reason, summary: qhSqlStart(it.sql, 120), ddl: true,
    }));
  });
  (s.endpointReqs || []).filter(e => e.status === 'submitted').forEach(er => {
    const reason = qhErReason(er.reason);
    out.push(qhInboxRow('access', er, {
      who: qhPersonName(er.requester), whoHandle: er.requester,
      conn: (er.match && er.match.typed) || er.server, db: er.database, tier: er.tier, at: er.requestedAt,
      status: er.askedAt ? 'Asked the requester' : QH_INBOX_WAITING, reason, summary: reason,
    }));
  });
  (s.autoRequests || []).forEach(r => {
    const win = qhInboxWindowLabel(r);
    out.push(qhInboxRow('window', r, {
      who: qhPersonName(r.requesterName || r.requester), whoHandle: r.requester,
      conn: r.connectionId, db: r.databaseId, tier: r.tier, tierLabel: win ? r.tier + ' · ' + win : r.tier,
      at: r.requestedAt, reason: r.reason, summary: r.reason,
    }));
  });
  // The person's own requests are not theirs to decide (QhMyChanges shows them).
  (s.changeRequests || []).filter(r => r.status === 'pending' && !r.mine).forEach(r => {
    const rq = r.requester || {};
    out.push(qhInboxRow('change', r, {
      who: qhPersonName(rq.name) || rq.slackId, whoHandle: rq.name || rq.slackId,
      target: r.title, at: r.createdAt, reason: r.reason, summary: r.reason,
    }));
  });
  return out;
}

// The badge number: every row that waits for this admin.
function qhInboxCount(st) { return qhInboxRows(st).length; }

// The count of each kind, and `all`, for the Kind chips.
function qhInboxKindCounts(rows) {
  const n = { all: 0, query: 0, manual: 0, access: 0, window: 0, change: 0 };
  (rows || []).forEach(r => { n.all++; if (r.kind in n) n[r.kind]++; });
  return n;
}

// The columns of the inbox table (qh-table.jsx). The screen draws the cells.
// Waiting sorts by the time the row started to wait: ascending = longest first.
function qhInboxCols(sel) {
  const cols = [
    { key: 'kind', label: 'Kind', filter: 'values', sort: 'text', text: r => r.kindLabel },
    { key: 'who', label: 'Who', filter: 'text', sort: 'text', text: r => [r.who, r.whoHandle], value: r => r.who },
    { key: 'target', label: 'Connection / DB', filter: 'text', sort: 'text', text: r => r.target },
    { key: 'tier', label: 'Tier', filter: 'values', sort: 'text', text: r => r.tier },
    { key: 'waiting', label: 'Waiting', filter: null, sort: 'date', value: r => r.at },
    { key: 'status', label: 'Status', filter: 'values', sort: 'text', text: r => r.status },
  ];
  return sel ? [{ key: 'sel', label: '', filter: null, sort: null, thClass: 'qh-inbox-selcol' }].concat(cols) : cols;
}
const QH_INBOX_DEFAULT_SORT = { key: 'waiting', dir: 'asc' };

// The row to open after a decision: the next row on screen, else the one before.
// Null when the decided row was the last one.
function qhInboxNextKey(keys, cur) {
  const list = keys || [];
  const i = list.indexOf(cur);
  if (i < 0) return list.length ? list[0] : null;
  if (i + 1 < list.length) return list[i + 1];
  return i > 0 ? list[i - 1] : null;
}

// The Kind filter that `#admin/inbox?kind=access` asks for, as a Kind label.
// Null for no kind or a kind that does not exist.
function qhInboxKindFromHash(hash) {
  const m = /[?&]kind=([a-z]+)/i.exec(String(hash || ''));
  const k = m ? m[1].toLowerCase() : null;
  return k && QH_INBOX_KIND_LABEL[k] ? QH_INBOX_KIND_LABEL[k] : null;
}

// The line that the Connections and Auto-approve screens show in place of the
// old request block. '' when nothing of that kind waits.
function qhInboxLinkSay(n, one, many) {
  if (!n) return '';
  return qhCount(n, one, many) + (n === 1 ? ' waits' : ' wait') + ' in Requests and approvals.';
}

Object.assign(window, { QH_INBOX_KINDS, QH_INBOX_KIND_LABEL, QH_INBOX_WAITING, qhErReason, qhInboxWindowLabel,
  qhInboxRows, qhInboxCount, qhInboxKindCounts, qhInboxCols, QH_INBOX_DEFAULT_SORT, qhInboxNextKey,
  qhInboxKindFromHash, qhInboxLinkSay });

Object.assign(window, { qhFoldText, qhHistoryRunTab, qhPollDelay, QH_POLL_FAST_MS, QH_POLL_SLOW_MS, QH_POLL_MAX_BACKOFF_MS, qhTreeObject,
  qhFleetGlob, qhFleetPairs, qhFleetFilter, qhFleetTierRank, qhFleetCovers, qhFleetDefaultOnFailure,
  QH_FLEET_STATES, QH_FLEET_STATE_INFO, qhFleetStateOf, qhFleetStateInfo, qhFleetSummary, qhBundleTitle,
  qhMaskPasswordLiterals, qhMaskPasswordsIn, QH_PASSWORD_MASK,
  qhWorkspaceSlim, qhParseWorkspace, qhWsTabRow, qhWsHydrate, qhTabSeqOf, qhMergeWorkspace, QH_WS_COPY_SUFFIX,
  QH_PIN_MAX, qhPinKey, qhPinSqlHead, qhPinClean, qhPinsClean, qhPinFrom, qhPinsAdd, qhPinsRemove,
  qhPinTime, qhPinLabel, qhPinTitle, qhPinGone,
  QH_CR_COLORS, QH_CR_OPS, QH_CR_MAX, qhCrNormalize,
  QH_WS_SYNC_DEBOUNCE_MS, QH_PREFS_POLL_MS, QH_WS_SERVER_KEY, QH_PREFS_SYNC_KEYS, QH_PREFS_MAX_CHARS,
  qhPrefsSnapshot, qhPrefsApply, qhPrefsTweaks, qhWsSyncKey, qhWsIsBlank, qhWsServerBase, qhWsSyncStart, qhWsConflictOf, qhWsSyncStops,
  qhWsContentKey, qhWsAgreedBase, qhWs409Plan, qhWsKeepLive, QH_WS_OWNER_KEY, qhWsOwnerOf, qhWsOwnerPlan, qhWsClaimStorage,
  qhCopyText, qhFleetPrefixes, qhSplitName, qhRunTarget, qhSelectionLines, qhPrimaryLabel, qhJudgedText, qhShiftRanges, qhConfirmReasons, qhSplitReasons,
  QH_VERSION, QH_BUILD, qhCommitUrl, QH_NOTIFICATIONS,
  QH_CONNECTIONS, QH_SAVED, QH_HISTORY, QH_PII_CATALOG,
  qhFindParams, qhParamNames, qhParamGuessMode, qhParamLiteral, qhApplyParams, qhParamPreviewText, QH_PARAM_MAX,
  qhClassify, qhDetectPII, qhMockResult, qhAffectedInfo, qhTabAfterResult, qhAutoTierState, qhMaskValue, qhStripComments, qhSplitStatements,
  qhConnState, QH_CONN_STATE,
  qhColumnsFor, qhIndexesFor, qhViewsFor, qhSplitRelations, qhSplitRoutines, qhRoutineLabel, qhRoutineTitle,
  QH_TREE_OBJECT_FOLDERS, qhTreeObjects, qhTreeObjectId, qhObjectLabel, qhObjectTitle, qhObjectName, qhObjectScriptable,
  qhPartitionsOf, qhPartitionLabel, qhPartitionTitle, qhFmtBytesShort,
  QH_SYSTEM_SCHEMAS, qhIsSystemSchema, qhRelSchema, qhTreeRelations, qhTreeRoutineId, qhTreeSchemaId, qhGroupBySchema, qhTreeFilter,
  QH_TREE_GROUP_KEY, QH_TREE_SYS_KEY, qhReadFlag, qhWriteFlag, qhAgo, qhEndState, qhPersonName, qhIsHandleName, QH_ROLE_PREFIXES,
  qhRiskHints, qhWriteWithoutWhere, qhExplainPlan, qhPlanMockNumbers, QH_PLANVIEW_KEY, qhPlanViewLoad, qhPlanTree, qhPlanCostPct, qhPlanCostLevel, qhPlanNodeTip, qhQuoteIdent, qhQuoteList, qhApproxRows, qhFmtRows,
  QH_SHOW_ENV_TAGS, qhEnvChipWord,
  qhThemeFor, qhApplyTheme, QH_TIER_PROSE, qhTierProse, QH_TIER_RUN_WORD, qhTierVerdict, QH_TIER_BLURB, qhTierLockWhy,
  qhAskWaiting, qhAskAt, qhAskWindowLabel, qhAskFor, qhAskWindowEnds,
  QH_ENGINES, qhEngineId, qhEngine, qhSystemObjectNames, QH_SCHEMA_NAME_RE, qhIsPostgresConn, qhIsSchemaName, qhSchemaChoices, qhTabDefaultSchema, qhIsReservedWord, qhEngineReadOnly, qhEngineBadge, qhEngineLogo, qhQuoteIdentFor, qhServerRoles,
  QH_PROVIDERS, QH_TAG_KEYS, QH_TAG_RESERVED, qhProviderLogo, qhProvider, qhTags, qhHosting, qhHostingFull, qhEndpointHover,
  qhCustomTags, qhParseTagQuery, qhTagMatch, qhProviderGroups, qhTagVocab, qhTokenSuggest, qhApplyToken,
  qhAutoApproveRO, qhSchemaFor, qhSchemaOf, qhQualify, qhSelectSql,
  QH_PICK_HINT, qhTabBindsOnClick,
  QH_NEW_QUERY, qhTabNoTarget, qhTabBaseName, qhTabNameNumber, qhTabIsAuto, qhAutoTabName, qhNameTabs,
  QH_OUTCOMES, qhOutcomeInfo, qhOutcomeMessages, QH_TIER_WORDS, qhClassifiedLine, qhCount, qhHistoryRow, qhHistoryKind, QH_HIST_FILTERS, qhHistoryFilter, qhSqlStart,
  qhDurationLabel, qhCsvCell, QH_HIST_CSV_COLS, qhHistoryCsv, qhHistoryCsvName,
  qhPendingRequests, qhResubmitOver, qhSubmittedOf, qhResultTarget, qhTargetKey, qhFleetTabKey, qhNotifSubject, qhEndNote,
  qhBrowserNotifStored, qhBrowserNotifStore, qhRaisedLoad, qhRaisedSave, qhBrowserNotifPermission, qhBrowserNotifEnable, qhRaiseBrowserNotifs,
  QH_LONGRUN_KEY, QH_LONGRUN_CHOICES, QH_LONGRUN_DEFAULT, qhLongRunLoad, qhLongRunStore, qhLongRunNotice, qhRaiseRunNotif,
  qhAccessSummary, qhGrantEnd, qhTimelineRows, qhTimelineTotal, qhMessagesSplit, qhMessagesCount, qhDateWords, qhStepRows, qhStepsHead, qhSpanText, qhExecTime, qhStepClock, qhRunStartedAt, qhRunClock, QH_STEP_WORDS, QH_STEP_OUTCOMES, QH_STEP_TONES,
});
