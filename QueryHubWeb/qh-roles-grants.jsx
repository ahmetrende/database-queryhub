// QueryHub — Roles and grants of one target database (2026-12-10, row 9.8).
// Super-admin only and read only.
//
// The page opens as its own editor tab (kind 'roles') from the tree: the menu of
// the Roles folder and the menu of a database. It reads
// GET /connections/{conn}/roles?detail=1&database=… (role_viewer.py) and shows
// three standard tables: Principals, Memberships and Privileges.
//
// The GRANT builder writes one GRANT or REVOKE statement. "Open in editor"
// opens a new query tab on the same connection and database with that SQL.
// Nothing runs here. The statement is DDL, so the normal approval applies
// when the person runs it.
const { useState: useRg, useEffect: useRgEf } = React;

// The privileges the builder offers, per engine and object kind. The builder
// takes only these words, so no free text goes into the SQL.
const QH_RG_PRIVS = {
  postgres: {
    table: ['SELECT', 'INSERT', 'UPDATE', 'DELETE', 'TRUNCATE', 'REFERENCES', 'TRIGGER'],
    allTables: ['SELECT', 'INSERT', 'UPDATE', 'DELETE', 'TRUNCATE', 'REFERENCES', 'TRIGGER'],
    schema: ['USAGE', 'CREATE'],
  },
  mssql: {
    table: ['SELECT', 'INSERT', 'UPDATE', 'DELETE', 'REFERENCES', 'ALTER', 'CONTROL', 'VIEW DEFINITION'],
    schema: ['SELECT', 'INSERT', 'UPDATE', 'DELETE', 'EXECUTE', 'REFERENCES', 'ALTER', 'CONTROL', 'VIEW DEFINITION'],
  },
};
const QH_RG_KIND_LABEL = { table: 'Table or view', allTables: 'All tables in a schema', schema: 'Schema' };

// The engine id of the page: the server's answer first, else the connection.
function qhRgEngine(data, conn) {
  const e = data && data.engine ? String(data.engine).toLowerCase() : '';
  if (e) return e;
  return typeof qhEngineId === 'function' ? qhEngineId(conn && conn.engine) : 'postgres';
}

// Always quote. A name from the catalog keeps its exact case and can hold a
// dot, a space or a reserved word.
function qhRgQuote(name, engine) {
  const s = String(name == null ? '' : name);
  if (engine === 'mssql') return '[' + s.split(']').join(']]') + ']';
  return '"' + s.split('"').join('""') + '"';
}

// The object kinds the builder offers on an engine.
function qhRgKinds(engine) {
  return Object.keys(QH_RG_PRIVS[engine] || {});
}

// One GRANT or REVOKE statement, or null while a part is missing.
//   b = { action, principal, privs, kind, schema, table, grantOption }
function qhRgBuildSql(engine, b) {
  const set = QH_RG_PRIVS[engine] && QH_RG_PRIVS[engine][b && b.kind];
  if (!set || !b.principal || !b.schema) return null;
  if (b.kind === 'table' && !b.table) return null;
  const privs = set.filter(p => (b.privs || []).indexOf(p) !== -1);
  if (!privs.length) return null;
  const grant = b.action !== 'REVOKE';
  const q = (n) => qhRgQuote(n, engine);
  let target;
  if (engine === 'mssql') {
    target = b.kind === 'schema' ? 'SCHEMA::' + q(b.schema) : 'OBJECT::' + q(b.schema) + '.' + q(b.table);
  } else if (b.kind === 'schema') {
    target = 'SCHEMA ' + q(b.schema);
  } else if (b.kind === 'allTables') {
    target = 'ALL TABLES IN SCHEMA ' + q(b.schema);
  } else {
    target = 'TABLE ' + q(b.schema) + '.' + q(b.table);
  }
  return (grant ? 'GRANT ' : 'REVOKE ') + privs.join(', ') + ' ON ' + target
    + (grant ? ' TO ' : ' FROM ') + q(b.principal)
    + (grant && b.grantOption ? ' WITH GRANT OPTION' : '') + ';';
}

// Schemas and tables of the database, from the connection list (tableRefs) or
// else from the schema cache ("schema.table" keys).
function qhRgObjects(db, schemaEntry) {
  const seen = {}, tables = [];
  const add = (s, n) => {
    if (!s || !n || seen[s + '\u0000' + n]) return;
    seen[s + '\u0000' + n] = true;
    tables.push({ schema: s, name: n });
  };
  ((db && db.tableRefs) || []).forEach(r => add(r.s, r.n));
  if (!tables.length && schemaEntry && schemaEntry.tables) {
    Object.keys(schemaEntry.tables).forEach(k => {
      const t = schemaEntry.tables[k];
      const i = k.indexOf('.');
      if (t && t.schema && i > 0) add(t.schema, k.slice(i + 1));
    });
  }
  tables.sort((a, b) => a.schema.localeCompare(b.schema) || a.name.localeCompare(b.name));
  const schemas = [];
  tables.forEach(t => { if (schemas.indexOf(t.schema) === -1) schemas.push(t.schema); });
  return { schemas, tables };
}

// The rows as tab-separated text, in the shown order, for Copy.
function qhRgTsv(cols, rows) {
  const shown = (cols || []).filter(c => c.label);
  const cell = (c, r) => {
    const v = c.text ? c.text(r) : c.value(r);
    const s = Array.isArray(v) ? v.join(', ') : (v == null ? '' : String(v));
    return s.replace(/[\t\r\n]+/g, ' ');
  };
  return [shown.map(c => c.label).join('\t')]
    .concat((rows || []).map(r => shown.map(c => cell(c, r)).join('\t'))).join('\n');
}

function qhRgErrorText(e) {
  if (e && e.status === 501) return (e.message || 'Roles and grants are not available for this engine.');
  if (e && e.status === 403) return 'Only a super-admin can see roles and grants.';
  return 'Could not load roles and grants. ' + ((e && e.message) || 'Try again.');
}

function qhRgYesNo(v) { return v ? 'Yes' : 'No'; }
const QH_RG_PRINCIPAL_COLS = [
  { key: 'name', label: 'Name', filter: 'text', sort: 'text', value: p => p.name },
  { key: 'kind', label: 'Kind', filter: 'values', sort: 'text', value: p => p.kind },
  { key: 'type', label: 'Type', filter: 'values', sort: 'text', value: p => p.type || p.note },
  { key: 'login', label: 'Can log in', filter: 'values', sort: 'text', value: p => qhRgYesNo(p.login) },
  { key: 'sup', label: 'Owner or superuser', filter: 'values', sort: 'text', value: p => qhRgYesNo(p.sup) },
  { key: 'attributes', label: 'Attributes', filter: 'text', text: p => p.attributes || [] },
  { key: 'actions', label: '' },
];
const QH_RG_MEMBER_COLS = [
  { key: 'role', label: 'Role', filter: 'values', sort: 'text', value: m => m.role },
  { key: 'member', label: 'Member', filter: 'text', sort: 'text', value: m => m.member },
  { key: 'grantor', label: 'Granted by', filter: 'values', sort: 'text', value: m => m.grantor },
  { key: 'admin', label: 'Admin option', filter: 'values', sort: 'text', value: m => qhRgYesNo(m.admin) },
];
const QH_RG_PRIV_COLS = [
  { key: 'grantee', label: 'Grantee', filter: 'values', sort: 'text', value: v => v.grantee },
  { key: 'objectType', label: 'Object type', filter: 'values', sort: 'text', value: v => v.objectType },
  { key: 'schema', label: 'Schema', filter: 'values', sort: 'text', value: v => v.schema },
  { key: 'object', label: 'Object', filter: 'text', sort: 'text', value: v => v.object },
  { key: 'column', label: 'Column', filter: 'text', sort: 'text', value: v => v.column },
  { key: 'privilege', label: 'Privilege', filter: 'values', sort: 'text', value: v => v.privilege },
  { key: 'state', label: 'State', filter: 'values', sort: 'text', value: v => v.state },
  { key: 'grantable', label: 'Grant option', filter: 'values', sort: 'text', value: v => qhRgYesNo(v.grantable) },
  { key: 'grantor', label: 'Granted by', filter: 'values', sort: 'text', value: v => v.grantor },
];

// A function, not a constant: the pure tests load this file without React DOM.
function qhRgDash() { return <span className="qh-asess-muted">{'—'}</span>; }

// One card: a title with the count, Copy, and the standard table.
function QhRgCard({ title, noun, t, all, rows, cls, empty, row, onToast }) {
  const copy = () => {
    qhCopyText(qhRgTsv(t.cols, rows)).then(ok => {
      if (onToast) onToast(ok ? qhCount(rows.length, 'row') + ' copied.' : 'Could not copy. The browser blocked clipboard access.');
    });
  };
  return (
    <div className="qh-mcard qh-asess-card qh-rg-card">
      <div className="qh-rg-cardhead">
        <div className="qh-mcard-title">{title} <span className="qh-rg-count">{all.length}</span></div>
        <button type="button" className="qh-btn qh-btn-ghost qh-btn-sm qh-rg-copy" disabled={!rows.length}
                title={rows.length ? 'Copy the shown rows as tab-separated text' : 'No row to copy'} onClick={copy}>Copy</button>
      </div>
      {all.length === 0 ? <div className="qh-asess-state">{empty}</div> : (
        <><QhTableNote t={t} shown={rows.length} total={all.length} noun={noun} />
        <div className="qh-tablewrap"><table className={'qh-atable ' + cls}>
          <QhTableHead t={t} rows={all} />
          <tbody>
            {rows.length === 0 && <QhTableNoMatch t={t} colSpan={t.cols.length} />}
            {rows.map(row)}
          </tbody>
        </table></div></>
      )}
    </div>
  );
}

function QhRgBuilder({ engine, principals, objects, b, setB, onOpen }) {
  const kinds = qhRgKinds(engine);
  const privs = (QH_RG_PRIVS[engine] || {})[b.kind] || [];
  const tables = objects.tables.filter(x => x.schema === b.schema);
  const sql = qhRgBuildSql(engine, b);
  const set = (p) => setB(o => ({ ...o, ...p }));
  const togglePriv = (p) => setB(o => ({ ...o, privs: (o.privs || []).indexOf(p) !== -1
    ? o.privs.filter(x => x !== p) : [...(o.privs || []), p] }));
  return (
    <div className="qh-mcard qh-asess-card qh-rg-builder">
      <div className="qh-mcard-title">Build a GRANT or REVOKE</div>
      <div className="qh-rg-form">
        <label className="qh-rg-field"><span>Action</span>
          <select className="qh-select" aria-label="Action" value={b.action} onChange={(e) => set({ action: e.target.value })}>
            <option value="GRANT">GRANT</option><option value="REVOKE">REVOKE</option>
          </select></label>
        <label className="qh-rg-field"><span>Principal</span>
          <select className="qh-select" aria-label="Principal" value={b.principal} onChange={(e) => set({ principal: e.target.value })}>
            <option value="">Pick a principal…</option>
            {principals.map(p => <option key={p.name} value={p.name}>{p.name}</option>)}
          </select></label>
        <label className="qh-rg-field"><span>Object kind</span>
          <select className="qh-select" aria-label="Object kind" value={b.kind}
                  onChange={(e) => set({ kind: e.target.value, privs: [], table: '' })}>
            {kinds.map(k => <option key={k} value={k}>{QH_RG_KIND_LABEL[k]}</option>)}
          </select></label>
        <label className="qh-rg-field"><span>Schema</span>
          <select className="qh-select" aria-label="Schema" value={b.schema} onChange={(e) => set({ schema: e.target.value, table: '' })}>
            <option value="">Pick a schema…</option>
            {objects.schemas.map(s => <option key={s} value={s}>{s}</option>)}
          </select></label>
        {b.kind === 'table' && <label className="qh-rg-field"><span>Table</span>
          <select className="qh-select" aria-label="Table" value={b.table} disabled={!b.schema} onChange={(e) => set({ table: e.target.value })}>
            <option value="">{b.schema ? 'Pick a table…' : 'Pick a schema first'}</option>
            {tables.map(x => <option key={x.name} value={x.name}>{x.name}</option>)}
          </select></label>}
      </div>
      <div className="qh-rg-privs" role="group" aria-label="Privileges">
        {privs.map(p => (
          <label key={p} className="qh-rg-priv">
            <input type="checkbox" checked={(b.privs || []).indexOf(p) !== -1} onChange={() => togglePriv(p)} />{p}
          </label>
        ))}
        <label className="qh-rg-priv qh-rg-go" title={b.action === 'GRANT' ? 'The grantee can grant the same privileges to others' : 'Applies to GRANT only'}>
          <input type="checkbox" aria-label="WITH GRANT OPTION" disabled={b.action !== 'GRANT'}
                 checked={b.action === 'GRANT' && !!b.grantOption} onChange={(e) => set({ grantOption: e.target.checked })} />WITH GRANT OPTION
        </label>
      </div>
      <pre className="qh-rg-sql" aria-label="Statement">{sql || '-- Pick a principal, a privilege and an object.'}</pre>
      <div className="qh-rg-acts">
        <button type="button" className="qh-btn qh-btn-primary qh-btn-sm qh-rg-open" disabled={!sql || !onOpen}
                title={sql ? 'Opens a new query tab with this statement. Nothing runs.' : 'Pick a principal, a privilege and an object'}
                onClick={() => sql && onOpen(sql)}>Open in editor</button>
        <span className="qh-rg-hint">Nothing runs here. When you run the statement, it goes to DDL approval.</span>
      </div>
    </div>
  );
}

// `conn` and `db` are the ids of the tab. `connObj` is the connection row from
// the connection list. `onOpenSql({ conn, db, sql })` opens a new query tab.
function RolesGrantsPage({ conn, db, connObj, schemaEntry, onOpenSql, onToast }) {
  const [tick, setTick] = useRg(0);
  const [res, setRes] = useRg(null);
  const [b, setB] = useRg({ action: 'GRANT', principal: '', kind: 'table', schema: '', table: '', privs: [], grantOption: false });
  const key = (conn || '') + '\u0000' + (db || '') + '\u0000' + tick;

  useRgEf(() => {
    if (!conn) return undefined;
    let live = true;
    qhApi.rolesDetail(conn, db || null)
      .then(r => { if (live) setRes({ key, data: r || {} }); })
      .catch(e => { if (live) setRes({ key, error: e || {} }); });
    return () => { live = false; };
  }, [key]);

  const fresh = res && res.key === key ? res : null;
  const data = fresh && fresh.data;
  const engine = qhRgEngine(data, connObj);
  const principals = (data && data.principals) || [];
  const memberships = (data && data.memberships) || [];
  const privileges = (data && data.privileges) || [];
  const notes = (data && data.notes) || [];
  const dbRow = ((connObj && connObj.databases) || []).find(d => d.id === db || d.name === db) || null;
  const objects = qhRgObjects(dbRow, schemaEntry);
  const pT = useQhTable(QH_RG_PRINCIPAL_COLS);
  const mT = useQhTable(QH_RG_MEMBER_COLS);
  const vT = useQhTable(QH_RG_PRIV_COLS);
  const pRows = pT.apply(principals), mRows = mT.apply(memberships), vRows = vT.apply(privileges);
  const openSql = (sql) => onOpenSql && onOpenSql({ conn, db: (data && data.database) || db, sql });

  const head = (
    <div className="qh-aview-head"><div>
      <div className="qh-aview-title">Roles and grants</div>
      <div className="qh-aview-sub"><span className="qh-mono">{conn}{db ? ' / ' + db : ''}</span> · Read only. Super-admin only.</div>
    </div></div>
  );
  const bar = (
    <div className="qh-asess-bar">
      <button type="button" className="qh-btn qh-btn-ghost qh-btn-sm" disabled={!fresh} onClick={() => setTick(tick + 1)}>
        {fresh ? 'Refresh' : 'Loading…'}</button>
      {data && data.fetchedAt && <span className="qh-asess-at">Read at {new Date(Date.parse(data.fetchedAt) || Date.now()).toLocaleTimeString()}</span>}
    </div>
  );

  let body;
  if (!conn) body = <div className="qh-asess-state">This tab has no connection.</div>;
  else if (!fresh) body = <div className="qh-asess-state" aria-busy="true">Loading…</div>;
  else if (fresh.error) body = (
    <div className="qh-asess-state is-error" role="alert">{qhRgErrorText(fresh.error)}
      {' '}<button type="button" className="qh-btn qh-btn-ghost qh-btn-sm" onClick={() => setTick(tick + 1)}>Try again</button></div>
  );
  else body = (
    <>
      {notes.length > 0 && <div className="qh-asess-notes">{notes.map((n, i) => <div key={i}>{n}</div>)}</div>}
      <QhRgBuilder engine={engine} principals={principals} objects={objects} b={b} setB={setB} onOpen={onOpenSql ? openSql : null} />
      <QhRgCard title="Principals" noun="principals" t={pT} all={principals} rows={pRows} cls="qh-rg-principals" onToast={onToast}
        empty="No principal on this database."
        row={(p) => (
          <tr key={p.name} data-principal={p.name}>
            <td className="qh-mono">{p.name}</td>
            <td>{p.kind}</td>
            <td>{p.type || p.note || qhRgDash()}</td>
            <td>{qhRgYesNo(p.login)}</td>
            <td>{p.sup ? <span className="qh-rg-sup">Yes</span> : 'No'}</td>
            <td>{(p.attributes || []).length ? p.attributes.join(', ') : qhRgDash()}</td>
            <td><button type="button" className="qh-btn qh-btn-ghost qh-btn-sm qh-rg-use" title="Put this principal in the builder"
                        onClick={() => setB(o => ({ ...o, principal: p.name }))}>Use</button></td>
          </tr>
        )} />
      <QhRgCard title="Memberships" noun="memberships" t={mT} all={memberships} rows={mRows} cls="qh-rg-members" onToast={onToast}
        empty="No role has a member."
        row={(m, i) => (
          <tr key={m.role + '\u0000' + m.member + '\u0000' + i}>
            <td className="qh-mono">{m.role}</td>
            <td className="qh-mono">{m.member}</td>
            <td className="qh-mono">{m.grantor || qhRgDash()}</td>
            <td>{qhRgYesNo(m.admin)}</td>
          </tr>
        )} />
      <QhRgCard title="Privileges" noun="privileges" t={vT} all={privileges} rows={vRows} cls="qh-rg-privileges" onToast={onToast}
        empty="No explicit privilege in this database."
        row={(v, i) => (
          <tr key={i} data-grantee={v.grantee}>
            <td className="qh-mono">{v.grantee}</td>
            <td>{v.objectType || qhRgDash()}</td>
            <td className="qh-mono">{v.schema || qhRgDash()}</td>
            <td className="qh-mono">{v.object || qhRgDash()}</td>
            <td className="qh-mono">{v.column || qhRgDash()}</td>
            <td className="qh-mono">{v.privilege}</td>
            <td>{v.state === 'DENY' ? <span className="qh-rg-deny">DENY</span> : v.state}</td>
            <td>{qhRgYesNo(v.grantable)}</td>
            <td className="qh-mono">{v.grantor || qhRgDash()}</td>
          </tr>
        )} />
    </>
  );

  return <div className="qh-apad qh-asess qh-rg">{head}{bar}{body}</div>;
}

Object.assign(window, { QH_RG_PRIVS, QH_RG_KIND_LABEL, QH_RG_PRINCIPAL_COLS, QH_RG_MEMBER_COLS, QH_RG_PRIV_COLS,
  qhRgYesNo, qhRgDash, qhRgEngine, qhRgQuote, qhRgKinds, qhRgBuildSql, qhRgObjects, qhRgTsv, qhRgErrorText, QhRgCard, QhRgBuilder, RolesGrantsPage });
