// QueryHub Admin — Sessions: the sessions and locks on one connection
// (2026-11-20, DBeaver item P2.6). Super-admin only and read only.
//
// The server reads pg_stat_activity / pg_locks on PostgreSQL and the dm_exec_*
// views on SQL Server. This screen kills nothing. On PostgreSQL a row has two
// actions, "Cancel query" (pg_cancel_backend) and "End session"
// (pg_terminate_backend). On SQL Server a row has "End session" (KILL <id>).
// SQL Server has no cancel that leaves the session connected. Each action
// shows a confirmation, then opens a new editor tab with the statement
// (2026-12-10). The normal Run path then asks for confirmation and runs it at
// the ddl tier. Only a super-admin may run KILL. The viewer's own connection
// gets no action.
const { useState: useSess } = React;

// The engines that have a session view on the server.
const QH_SESS_ENGINES = ['postgres', 'mssql'];

// The engine id of an admin connection row: `engineId` from the server, or the
// display label read by qhEngineId.
function qhSessEngine(c) {
  if (!c) return '';
  if (c.engineId) return String(c.engineId).toLowerCase();
  return typeof qhEngineId === 'function' ? qhEngineId(c.engine) : String(c.engine || '').toLowerCase();
}

// The connections the picker lists: primaries on an engine with sessions. A
// deleted or disabled row and a read replica are left out.
function qhSessConns(rows) {
  return (rows || []).filter(c => c && !c.deleted && c.enabled !== false && !c.replicaOf
    && QH_SESS_ENGINES.indexOf(qhSessEngine(c)) !== -1);
}

// The database the picker starts on: the connection's default, else the first.
function qhSessDefaultDb(c) {
  const dbs = (c && c.databases) || [];
  const ids = dbs.map(d => d.id || d.name);
  if (c && c.defaultDatabase && ids.indexOf(c.defaultDatabase) !== -1) return c.defaultDatabase;
  return ids[0] || (c && c.defaultDatabase) || '';
}

// How long the current statement ran, at the time of the read. '' when unknown.
function qhSessRunning(queryStarted, at) {
  const from = Date.parse(queryStarted || '');
  const to = typeof at === 'number' ? at : Date.parse(at || '');
  if (!isFinite(from) || !isFinite(to)) return '';
  const s = Math.max(0, Math.floor((to - from) / 1000));
  if (s < 1) return '< 1 s';
  if (s < 60) return s + ' s';
  if (s < 3600) return Math.floor(s / 60) + ' min ' + (s % 60) + ' s';
  return Math.floor(s / 3600) + ' h ' + Math.floor((s % 3600) / 60) + ' min';
}

// The sessions whose user, app or query holds the text (case-insensitive).
function qhSessFilter(sessions, text) {
  const q = String(text || '').trim().toLowerCase();
  if (!q) return (sessions || []).slice();
  return (sessions || []).filter(s => [s.user, s.app, s.queryHidden ? '' : s.query]
    .some(v => String(v || '').toLowerCase().indexOf(q) !== -1));
}

// Locks that wait come first. The server order stays inside each group.
function qhSessLocksSorted(locks) {
  const all = (locks || []).slice();
  return all.filter(l => !l.granted).concat(all.filter(l => l.granted));
}

// The statement that ends one PostgreSQL session. Null for an id that is not a
// whole number, so nothing but a number goes into the SQL.
function qhSessTerminateSql(id) {
  const n = Number(id);
  if (!Number.isSafeInteger(n) || n <= 0) return null;
  return 'SELECT pg_terminate_backend(' + n + ');';
}

// The statement that cancels the running query of one PostgreSQL session. The
// session stays connected. Null for an id that is not a whole number.
function qhSessCancelSql(id) {
  const n = Number(id);
  if (!Number.isSafeInteger(n) || n <= 0) return null;
  return 'SELECT pg_cancel_backend(' + n + ');';
}

// The statement that ends one SQL Server session. The server accepts only this
// form from a super-admin. Null for an id that is not a whole number from 1 to
// 32767 (a SQL Server session id is a smallint).
function qhSessKillSql(id) {
  const n = Number(id);
  if (!Number.isSafeInteger(n) || n <= 0 || n > 32767) return null;
  return 'KILL ' + n + ';';
}

// The application_name of the session viewer's own connection
// (session_viewer.APP_NAME). The server leaves out the connection that reads,
// but a second open view of another super-admin can show here. On SQL Server
// the viewer uses the same name as program_name.
const QH_SESS_OWN_APP = 'queryhub-session-viewer';
function qhSessIsOwn(s) {
  return !!s && String(s.app || '').trim().toLowerCase() === QH_SESS_OWN_APP;
}

// The actions of a row. Each one only puts a statement in a new editor tab.
// The normal Run path then asks for confirmation and runs it at the ddl tier.
const QH_SESS_ACTIONS = {
  cancel: { label: 'Cancel query', title: 'Cancel the query of session', sql: qhSessCancelSql,
            say: 'The query stops. The session stays connected.' },
  end: { label: 'End session', title: 'End session', sql: qhSessTerminateSql,
         say: 'The session disconnects. Its open transaction rolls back.' },
  kill: { label: 'End session', title: 'End session', sql: qhSessKillSql,
          say: 'SQL Server ends the session. Its open transaction rolls back.' },
};

// The actions of each engine.
const QH_SESS_ENGINE_ACTIONS = { postgres: ['cancel', 'end'], mssql: ['kill'] };

// The engine id for qhSessActionsFor: an engine id, or true for PostgreSQL and
// false for none (the older call form).
function qhSessActionEngine(engine) {
  if (engine === true) return 'postgres';
  if (!engine) return '';
  return String(engine).toLowerCase();
}

// The actions that a row gets: none on the viewer's own connection, and none
// for an id that is not a whole number.
function qhSessActionsFor(s, engine) {
  const kinds = QH_SESS_ENGINE_ACTIONS[qhSessActionEngine(engine)] || [];
  if (!kinds.length || !s || qhSessIsOwn(s)) return [];
  return kinds.filter(k => QH_SESS_ACTIONS[k].sql(s.id));
}

// The start of the query as the list shows it: masked by the server, cut to
// 300 characters. '' for no query or a hidden query.
function qhSessQueryHead(s) {
  if (!s || s.queryHidden || !s.query) return '';
  const q = String(s.query);
  return q.length > 300 ? q.slice(0, 300) + '…' : q;
}

// The confirmation for one action. Confirm opens the editor tab. Nothing runs.
function QhSessConfirm({ ask, conn, db, onCancel, onConfirm }) {
  const a = QH_SESS_ACTIONS[ask.kind];
  const s = ask.s;
  const sql = a.sql(s.id);
  const idLabel = ask.kind === 'kill' ? 'Session ID' : 'PID';
  const head = qhSessQueryHead(s);
  const fact = (k, label, v) => (
    <div className="qh-owner-row" data-fact={k}><span className="qh-muted">{label}</span>{' '}
      <span className="qh-mono qh-asess-fact">{v || '—'}</span></div>
  );
  return (
    <QhModal onClose={onCancel} panelClass="qh-asess-confirm">
      <div className="qh-modal-head"><div>
        <div className="qh-modal-title">{a.title} {s.id}?</div>
        <div className="qh-modal-sub">{a.say} Confirm opens a new editor tab with this SQL. Nothing runs until you run it.</div>
      </div></div>
      <div className="qh-modal-body">
        {fact('pid', idLabel, String(s.id))}
        {fact('user', 'User', s.user)}
        {fact('database', 'Database', s.database || db)}
        {fact('state', 'State', s.state)}
        {fact('query', 'Query', s.queryHidden ? 'hidden' : head)}
        <span className="qh-adetail-sqllabel">SQL for {conn}{db ? ' / ' + db : ''}</span>
        <pre className="qh-adetail-sql sm qh-asess-sql">{sql}</pre>
      </div>
      <div className="qh-modal-foot">
        <button type="button" className="qh-btn qh-btn-ghost" onClick={onCancel}>Keep session</button>
        <button type="button" className="qh-btn qh-btn-danger qh-asess-go" onClick={() => onConfirm(sql)}>Open in editor</button>
      </div>
    </QhModal>
  );
}

// The sentence for a failed read.
function qhSessErrorText(e) {
  if (e && e.status === 400) return 'This connection has no session view.';
  if (e && e.status === 403) return 'Only a super-admin can see sessions.';
  return 'Could not load sessions. ' + ((e && e.message) || 'Try again.');
}

function QhSessQuery({ s, notes, open, onToggle }) {
  if (s.queryHidden) {
    const why = (notes || []).join(' ') || 'The server does not show this query.';
    return <span className="qh-asess-hidden" title={why}>hidden</span>;
  }
  if (!s.query) return <span className="qh-asess-muted">—</span>;
  return (
    <button type="button" className={'qh-asess-query' + (open ? ' is-open' : '')} aria-expanded={open}
            title={open ? 'Show one line' : 'Show the full query'} onClick={onToggle}>{s.query}</button>
  );
}

// The columns of the two lists (the standard table, 2026-12-02). Running for
// sorts by its length, Blocked by by how many sessions block the row. Query
// filters but does not sort: it is a long text.
// `withActions` adds the column of the row actions.
function qhSessCols(at, withActions) {
  const ms = (s) => { const f = Date.parse(s.queryStarted || ''); return isFinite(f) ? Math.max(0, at - f) : null; };
  const cols = [
    { key: 'id', label: 'ID', filter: 'text', sort: 'number', value: s => s.id },
    { key: 'user', label: 'User', filter: 'values', sort: 'text', value: s => s.user },
    { key: 'app', label: 'App', filter: 'values', sort: 'text', value: s => s.app },
    { key: 'state', label: 'State', filter: 'values', sort: 'text', value: s => s.state },
    { key: 'wait', label: 'Wait', filter: 'values', sort: 'text', value: s => s.wait },
    { key: 'running', label: 'Running for', sort: 'number', value: ms },
    { key: 'blockedBy', label: 'Blocked by', filter: 'text', sort: 'number',
      value: s => (s.blockedBy || []).length || null, text: s => (s.blockedBy || []).map(String) },
    { key: 'query', label: 'Query', filter: 'text', text: s => (s.queryHidden ? '' : s.query) },
  ];
  if (withActions) cols.push({ key: 'actions', label: '' });
  return cols;
}

const QH_SESS_LOCK_COLS = [
  { key: 'id', label: 'Session', filter: 'text', sort: 'number', value: l => l.id },
  { key: 'type', label: 'Type', filter: 'values', sort: 'text', value: l => l.type },
  { key: 'mode', label: 'Mode', filter: 'values', sort: 'text', value: l => l.mode },
  { key: 'granted', label: 'Granted', filter: 'values', sort: 'text', value: l => (l.granted ? 'Yes' : 'No') },
  { key: 'relation', label: 'Relation', filter: 'text', sort: 'text', value: l => l.relation },
];

// `onOpenSql({ conn, db, sql })` opens a new editor tab. Without it the button
// copies the statement instead. `tabs` is the Sessions / Top queries switch.
function AdminSessionsList({ st, onOpenSql, onToast, tabs }) {
  const conns = qhSessConns((st && (st.connectionRows || st.connections)) || []);
  const [conn, setConn] = useSess('');
  const [db, setDb] = useSess('');
  const [tick, setTick] = useSess(0);
  // { key, data } after an answer, { key, error } after a failure.
  const [res, setRes] = useSess(null);
  const [filter, setFilter] = useSess('');
  const [open, setOpen] = useSess({});
  const [copied, setCopied] = useSess(null);
  const key = conn ? conn + '\u0000' + db + '\u0000' + tick : '';

  React.useEffect(() => {
    if (!conn) return undefined;
    let live = true;
    qhApi.adminSessions(conn, db || null)
      .then(r => { if (live) setRes({ key, data: r || {} }); })
      .catch(e => { if (live) setRes({ key, error: e || {} }); });
    return () => { live = false; };
  }, [key]);

  const cur = conns.find(c => c.id === conn) || null;
  const pickConn = (id) => {
    const c = conns.find(x => x.id === id) || null;
    setConn(id); setDb(qhSessDefaultDb(c)); setOpen({});
  };
  const fresh = res && res.key === key ? res : null;
  const loading = !!conn && !fresh;
  const data = fresh && fresh.data;
  const sessions = (data && data.sessions) || [];
  const shown = qhSessFilter(sessions, filter);
  const locks = qhSessLocksSorted((data && data.locks) || []);
  const notes = (data && data.notes) || [];
  // The engine of the answer decides the actions: PostgreSQL gets Cancel and
  // End, SQL Server gets End (KILL).
  const engine = data ? String(data.engine || '').toLowerCase() : '';
  const hasActs = !!QH_SESS_ENGINE_ACTIONS[engine];
  const at = data ? (Date.parse(data.fetchedAt || '') || Date.now()) : Date.now();
  const blocked = sessions.filter(s => (s.blockedBy || []).length).length;
  const waiting = locks.filter(l => !l.granted).length;
  // The standard table (2026-12-02): column filters and sort on both lists.
  // The search box above stays. The column filters narrow what it keeps.
  const sesT = useQhTable(qhSessCols(at, hasActs));
  const lockT = useQhTable(QH_SESS_LOCK_COLS);
  const rows = sesT.apply(shown);
  const lockRows = lockT.apply(locks);

  // { kind: 'cancel' | 'end', s } while the confirmation is open.
  const [ask, setAsk] = useSess(null);
  const readDb = (data && data.database) || db;
  // Confirm: a new editor tab on this connection and database with the SQL.
  // Nothing runs here. Without an editor hook the SQL goes to the clipboard.
  const confirmAsk = (sql) => {
    const s = ask && ask.s;
    setAsk(null);
    if (!sql || !s) return;
    if (onOpenSql) { onOpenSql({ conn, db: readDb, sql }); return; }
    qhCopyText(sql).then(ok => {
      setCopied(ok ? s.id : null);
      if (onToast) onToast(ok ? 'Statement copied. Paste it in the editor to run it.' : 'Could not copy. The browser blocked clipboard access.');
    });
  };

  const head = (
    <div className="qh-aview-head"><div>
      <div className="qh-aview-title">Sessions</div>
      <div className="qh-aview-sub">Who is connected, what runs, and which locks wait. Read only. Super-admin only.</div>
    </div>{tabs}</div>
  );

  const pickers = (
    <div className="qh-asess-bar">
      <select className="qh-select" aria-label="Connection" value={conn} onChange={(e) => pickConn(e.target.value)}>
        <option value="">Pick a connection…</option>
        {conns.map(c => <option key={c.id} value={c.id}>{c.name || c.id}</option>)}
      </select>
      {cur && (
        <select className="qh-select" aria-label="Database" value={db} onChange={(e) => { setDb(e.target.value); setOpen({}); }}>
          {(cur.databases || []).map(d => <option key={d.id || d.name} value={d.id || d.name}>{d.name || d.id}</option>)}
        </select>
      )}
      <button type="button" className="qh-btn qh-btn-ghost qh-btn-sm" disabled={!conn || loading} onClick={() => setTick(tick + 1)}>
        {loading ? 'Loading…' : 'Refresh'}</button>
      {data && data.fetchedAt && <span className="qh-asess-at">Read at {new Date(at).toLocaleTimeString()}</span>}
      <div className="qh-flex1" />
      {data && <input className="qh-input qh-input-sm qh-asess-filter" type="search" placeholder="Filter user, app, query"
                      aria-label="Filter sessions" value={filter} onChange={(e) => setFilter(e.target.value)} />}
    </div>
  );

  let body = null;
  if (!conns.length) body = <div className="qh-asess-state">No connection on PostgreSQL or SQL Server.</div>;
  else if (!conn) body = <div className="qh-asess-state">Pick a connection to see its sessions and locks.</div>;
  else if (loading) body = <div className="qh-asess-state" aria-busy="true">Loading…</div>;
  else if (fresh.error) body = (
    <div className="qh-asess-state is-error" role="alert">{qhSessErrorText(fresh.error)}
      {' '}<button type="button" className="qh-btn qh-btn-ghost qh-btn-sm" onClick={() => setTick(tick + 1)}>Try again</button></div>
  );
  else body = (
    <>
      {notes.length > 0 && <div className="qh-asess-notes">{notes.map((n, i) => <div key={i}>{n}</div>)}</div>}
      <div className="qh-asess-sum">{sessions.length} session{sessions.length === 1 ? '' : 's'} · {blocked} blocked · {waiting} lock{waiting === 1 ? '' : 's'} waiting</div>

      <div className="qh-mcard qh-asess-card">
        <div className="qh-mcard-title">Sessions</div>
        {shown.length === 0 ? (
          <div className="qh-asess-state">{sessions.length ? 'No session matches the filter.' : 'No session on this database.'}</div>
        ) : (
          <><QhTableNote t={sesT} shown={rows.length} total={shown.length} noun="sessions" />
          <div className="qh-tablewrap"><table className="qh-atable qh-asess-table">
            <QhTableHead t={sesT} rows={shown} />
            <tbody>
              {rows.length === 0 && <QhTableNoMatch t={sesT} colSpan={sesT.cols.length} />}
              {rows.map(s => {
                const by = s.blockedBy || [], blk = s.blocking || [];
                return (
                  <tr key={s.id} data-session={s.id} className={'qh-asess-row' + (by.length ? ' is-blocked' : '')}>
                    <td className="qh-mono">{s.id}{blk.length > 0 && <span className="qh-asess-chip" title={'Blocks ' + blk.join(', ')}>Blocking {blk.length}</span>}</td>
                    <td>{s.user || <span className="qh-asess-muted">—</span>}</td>
                    <td>{s.app || <span className="qh-asess-muted">—</span>}</td>
                    <td>{s.state || <span className="qh-asess-muted">—</span>}</td>
                    <td>{s.wait || <span className="qh-asess-muted">—</span>}</td>
                    <td className="qh-mono">{qhSessRunning(s.queryStarted, at) || <span className="qh-asess-muted">—</span>}</td>
                    <td className="qh-mono">{by.length ? by.join(', ') : <span className="qh-asess-muted">—</span>}</td>
                    <td className="qh-asess-qcell"><QhSessQuery s={s} notes={notes} open={!!open[s.id]}
                      onToggle={() => setOpen(o => ({ ...o, [s.id]: !o[s.id] }))} /></td>
                    {hasActs && <td className="qh-asess-acts">{qhSessActionsFor(s, engine).map(k => (
                      <button key={k} type="button" data-action={k} className="qh-btn qh-btn-ghost qh-btn-sm qh-asess-term"
                              onClick={() => setAsk({ kind: k, s })}
                              title={'Shows ' + QH_SESS_ACTIONS[k].sql(s.id) + ' first. Nothing runs until you run it in the editor.'}>
                        {copied === s.id && !onOpenSql ? 'Copied' : QH_SESS_ACTIONS[k].label}</button>))}</td>}
                  </tr>
                );
              })}
            </tbody>
          </table></div></>
        )}
      </div>

      <div className="qh-mcard qh-asess-card">
        <div className="qh-mcard-title">Locks</div>
        {locks.length === 0 ? <div className="qh-asess-state">No lock on this database.</div> : (
          <><QhTableNote t={lockT} shown={lockRows.length} total={locks.length} noun="locks" />
          <div className="qh-tablewrap"><table className="qh-atable qh-asess-locks">
            <QhTableHead t={lockT} rows={locks} />
            <tbody>
              {lockRows.length === 0 && <QhTableNoMatch t={lockT} colSpan={lockT.cols.length} />}
              {lockRows.map((l, i) => (
                <tr key={i} data-lock-session={l.id}>
                  <td className="qh-mono">{l.id}</td>
                  <td>{l.type || '—'}</td>
                  <td className="qh-mono">{l.mode || '—'}</td>
                  <td>{l.granted ? 'Yes' : <span className="qh-asess-no">No</span>}</td>
                  <td className="qh-mono">{l.relation || <span className="qh-asess-muted">—</span>}</td>
                </tr>
              ))}
            </tbody>
          </table></div></>
        )}
      </div>
    </>
  );

  return (
    <div className="qh-apad qh-asess">{head}{pickers}{body}
      {ask && hasActs && <QhSessConfirm ask={ask} conn={conn} db={readDb} onCancel={() => setAsk(null)} onConfirm={confirmAsk} />}
    </div>
  );
}

// ---------- Top queries (2026-12-10, gap C1, PostgreSQL only) ----------
//
// The server reads pg_stat_statements of one database with the RO login. It
// never creates the extension: a database without it gets a note. SQL Server
// (Query Store) is not supported yet, so the picker lists PostgreSQL only.
// Query text is masked by the server. Nothing here runs a statement: "Open in
// editor" puts the text in a new tab.

const QH_TOPQ_ORDERS = [['total', 'Total time'], ['mean', 'Mean time'], ['calls', 'Calls'],
  ['rows', 'Rows'], ['read', 'Shared blocks read']];
const QH_TOPQ_LIMITS = [25, 50, 100, 200];

// The connections the Top queries picker lists: the Sessions list, PostgreSQL only.
function qhTopqConns(rows) {
  return qhSessConns(rows).filter(c => qhSessEngine(c) === 'postgres');
}

// A number with a comma every three digits. '—' when there is no value.
function qhTopqFmt(n, digits) {
  if (n === null || n === undefined || n === '' || !isFinite(Number(n))) return '—';
  const s = Number(n).toFixed(digits || 0);
  const [whole, frac] = s.split('.');
  const sign = whole[0] === '-' ? '-' : '';
  const body = (sign ? whole.slice(1) : whole).replace(/\B(?=(\d{3})+(?!\d))/g, ',');
  return sign + body + (frac ? '.' + frac : '');
}

// The sentence for a failed read.
function qhTopqErrorText(e) {
  if (e && e.status === 501) return 'Top queries work on PostgreSQL only.';
  if (e && e.status === 403) return 'Only a super-admin can see top queries.';
  if (e && e.status === 400) return 'Could not read top queries. ' + ((e && e.message) || '');
  return 'Could not load top queries. ' + ((e && e.message) || 'Try again.');
}

// The hover text of a query cell: the full masked text, and a line when the
// server cut it.
function qhTopqHover(r) {
  if (!r || !r.query) return '';
  return r.queryTruncated ? r.query + '\n\n(The text is cut at 2,000 characters.)' : r.query;
}

// The standard table (2026-12-02): column filters and sort. The server order
// stays until a header is clicked. Query filters but does not sort.
function qhTopqCols(withActions) {
  const n = (key, label) => ({ key, label, sort: 'number', value: r => r[key] });
  const cols = [
    { key: 'queryid', label: 'Query ID', filter: 'text', sort: 'text', value: r => r.queryid },
    n('calls', 'Calls'), n('totalMs', 'Total ms'), n('meanMs', 'Mean ms'), n('maxMs', 'Max ms'),
    n('rows', 'Rows'), n('sharedBlksHit', 'Blocks hit'), n('sharedBlksRead', 'Blocks read'),
    n('tempBlksWritten', 'Temp written'), n('hitPct', 'Hit %'),
    { key: 'query', label: 'Query', filter: 'text', text: r => (r.queryHidden ? '' : r.query) },
  ];
  if (withActions) cols.push({ key: 'actions', label: '' });
  return cols;
}

function AdminTopQueries({ st, onOpenSql, onToast, tabs }) {
  const conns = qhTopqConns((st && (st.connectionRows || st.connections)) || []);
  const [conn, setConn] = useSess('');
  const [db, setDb] = useSess('');
  const [order, setOrder] = useSess('total');
  const [limit, setLimit] = useSess(50);
  const [tick, setTick] = useSess(0);
  const [res, setRes] = useSess(null);
  const [open, setOpen] = useSess({});
  const [copied, setCopied] = useSess(null);
  const key = conn ? [conn, db, order, limit, tick].join('\u0000') : '';

  React.useEffect(() => {
    if (!conn) return undefined;
    let live = true;
    qhApi.adminTopQueries(conn, db || null, order, limit)
      .then(r => { if (live) setRes({ key, data: r || {} }); })
      .catch(e => { if (live) setRes({ key, error: e || {} }); });
    return () => { live = false; };
  }, [key]);

  const cur = conns.find(c => c.id === conn) || null;
  const fresh = res && res.key === key ? res : null;
  const loading = !!conn && !fresh;
  const data = fresh && fresh.data;
  const list = (data && data.rows) || [];
  const notes = (data && data.notes) || [];
  const t = useQhTable(qhTopqCols(true));
  const rows = t.apply(list);
  const orderLabel = (QH_TOPQ_ORDERS.find(o => o[0] === ((data && data.orderBy) || order)) || ['', ''])[1];

  const copy = (r, id) => {
    qhCopyText(r.query).then(ok => {
      setCopied(ok ? id : null);
      if (onToast) onToast(ok ? 'Query text copied.' : 'Could not copy. The browser blocked clipboard access.');
    });
  };
  const openSql = (r) => onOpenSql({ conn, db: (data && data.database) || db, sql: r.query });

  const head = (
    <div className="qh-aview-head"><div>
      <div className="qh-aview-title">Top queries</div>
      <div className="qh-aview-sub">The statements that cost the most, from pg_stat_statements. PostgreSQL only. Read only. Super-admin only.</div>
    </div>{tabs}</div>
  );

  const pickers = (
    <div className="qh-asess-bar">
      <select className="qh-select" aria-label="Connection" value={conn}
              onChange={(e) => { const c = conns.find(x => x.id === e.target.value) || null; setConn(e.target.value); setDb(qhSessDefaultDb(c)); setOpen({}); }}>
        <option value="">Pick a connection…</option>
        {conns.map(c => <option key={c.id} value={c.id}>{c.name || c.id}</option>)}
      </select>
      {cur && (
        <select className="qh-select" aria-label="Database" value={db} onChange={(e) => { setDb(e.target.value); setOpen({}); }}>
          {(cur.databases || []).map(d => <option key={d.id || d.name} value={d.id || d.name}>{d.name || d.id}</option>)}
        </select>
      )}
      <select className="qh-select" aria-label="Order by" value={order} onChange={(e) => setOrder(e.target.value)}>
        {QH_TOPQ_ORDERS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
      </select>
      <select className="qh-select" aria-label="Number of queries" value={String(limit)} onChange={(e) => setLimit(Number(e.target.value))}>
        {QH_TOPQ_LIMITS.map(n => <option key={n} value={String(n)}>Top {n}</option>)}
      </select>
      <button type="button" className="qh-btn qh-btn-ghost qh-btn-sm" disabled={!conn || loading} onClick={() => setTick(tick + 1)}>
        {loading ? 'Loading…' : 'Refresh'}</button>
      {data && data.fetchedAt && <span className="qh-asess-at">Read at {new Date(data.fetchedAt).toLocaleTimeString()}</span>}
    </div>
  );

  let body = null;
  if (!conns.length) body = <div className="qh-asess-state">No PostgreSQL connection.</div>;
  else if (!conn) body = <div className="qh-asess-state">Pick a connection to see its top queries.</div>;
  else if (loading) body = <div className="qh-asess-state" aria-busy="true">Loading…</div>;
  else if (fresh.error) body = (
    <div className="qh-asess-state is-error" role="alert">{qhTopqErrorText(fresh.error)}
      {' '}<button type="button" className="qh-btn qh-btn-ghost qh-btn-sm" onClick={() => setTick(tick + 1)}>Try again</button></div>
  );
  else if (data.installed === false) body = (
    <div className="qh-asess-state qh-topq-missing" role="status">{notes.join(' ') || 'pg_stat_statements is not installed in this database.'}</div>
  );
  else body = (
    <>
      {notes.length > 0 && <div className="qh-asess-notes">{notes.map((x, i) => <div key={i}>{x}</div>)}</div>}
      <div className="qh-asess-sum">{list.length} statement{list.length === 1 ? '' : 's'} · by {orderLabel.toLowerCase()}
        {data.statsReset ? ' · counted since ' + new Date(data.statsReset).toLocaleString() : ''}</div>
      <div className="qh-mcard qh-asess-card">
        {list.length === 0 ? <div className="qh-asess-state">No statement is recorded for this database.</div> : (
          <><QhTableNote t={t} shown={rows.length} total={list.length} noun="statements" />
          <div className="qh-tablewrap"><table className="qh-atable qh-topq-table">
            <QhTableHead t={t} rows={list} />
            <tbody>
              {rows.length === 0 && <QhTableNoMatch t={t} colSpan={t.cols.length} />}
              {rows.map((r, i) => {
                const id = r.queryid || 'row-' + i;
                return (
                  <tr key={id} data-queryid={r.queryid || ''} className="qh-topq-row">
                    <td className="qh-mono">{r.queryid || <span className="qh-asess-muted">—</span>}</td>
                    <td className="qh-mono">{qhTopqFmt(r.calls)}</td>
                    <td className="qh-mono">{qhTopqFmt(r.totalMs, 1)}</td>
                    <td className="qh-mono">{qhTopqFmt(r.meanMs, 2)}</td>
                    <td className="qh-mono">{qhTopqFmt(r.maxMs, 1)}</td>
                    <td className="qh-mono">{qhTopqFmt(r.rows)}</td>
                    <td className="qh-mono">{qhTopqFmt(r.sharedBlksHit)}</td>
                    <td className="qh-mono">{qhTopqFmt(r.sharedBlksRead)}</td>
                    <td className="qh-mono">{qhTopqFmt(r.tempBlksWritten)}</td>
                    <td className="qh-mono">{r.hitPct === null || r.hitPct === undefined ? '—' : qhTopqFmt(r.hitPct, 1) + '%'}</td>
                    <td className="qh-asess-qcell">
                      {r.queryHidden ? <span className="qh-asess-hidden" title={notes.join(' ') || 'The server does not show this query.'}>hidden</span>
                        : !r.query ? <span className="qh-asess-muted">—</span>
                        : <button type="button" className={'qh-asess-query qh-topq-query' + (open[id] ? ' is-open' : '')} aria-expanded={!!open[id]}
                                  title={qhTopqHover(r)} onClick={() => setOpen(o => ({ ...o, [id]: !o[id] }))}>{r.query}</button>}
                    </td>
                    <td>{r.query && !r.queryHidden && (
                      <span className="qh-asess-term">
                        <button type="button" className="qh-btn qh-btn-ghost qh-btn-sm qh-topq-copy" onClick={() => copy(r, id)}
                                title="Copies the masked text.">{copied === id ? 'Copied' : 'Copy text'}</button>
                        {onOpenSql && <button type="button" className="qh-btn qh-btn-ghost qh-btn-sm qh-topq-open" onClick={() => openSql(r)}
                                title="Opens the masked text in a new editor tab. Nothing runs.">Open in editor</button>}
                      </span>)}</td>
                  </tr>
                );
              })}
            </tbody>
          </table></div></>
        )}
      </div>
    </>
  );

  return <div className="qh-apad qh-asess qh-topq">{head}{pickers}{body}</div>;
}

// Admin > Sessions: two views of one connection, the live sessions and the top
// queries. A tab, not a new admin section: both read the same RO login, have
// the same super-admin gate and are reached from the same place.
function AdminSessions(props) {
  const [view, setView] = useSess('sessions');
  const tabs = (
    <div className="qh-seg qh-seg-sm" role="group" aria-label="Sessions view">
      {[['sessions', 'Sessions'], ['top', 'Top queries']].map(([v, l]) => (
        <button key={v} type="button" aria-pressed={view === v} className={'qh-seg-opt' + (view === v ? ' is-active' : '')}
                onClick={() => setView(v)}>{l}</button>))}
    </div>
  );
  return view === 'top' ? <AdminTopQueries {...props} tabs={tabs} /> : <AdminSessionsList {...props} tabs={tabs} />;
}

Object.assign(window, { QH_SESS_ENGINES, QH_SESS_LOCK_COLS, QH_SESS_OWN_APP, QH_SESS_ACTIONS, qhSessCols, qhSessEngine, qhSessConns, qhSessDefaultDb, qhSessRunning, qhSessFilter,
  qhSessLocksSorted, qhSessTerminateSql, qhSessCancelSql, qhSessKillSql, QH_SESS_ENGINE_ACTIONS, qhSessIsOwn, qhSessActionsFor, qhSessQueryHead, QhSessConfirm, qhSessErrorText, QhSessQuery, AdminSessionsList, AdminSessions,
  QH_TOPQ_ORDERS, QH_TOPQ_LIMITS, qhTopqConns, qhTopqFmt, qhTopqErrorText, qhTopqHover, qhTopqCols, AdminTopQueries });
