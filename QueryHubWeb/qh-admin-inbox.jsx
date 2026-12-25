// QueryHub Admin: Requests and approvals (2026-12-07).
// One screen for every request that waits for this admin: queries (and their
// batches), DDL to run by hand, access requests and auto-approve window
// requests. It replaces the approval queue and the request blocks on the
// Connections and Auto-approve screens. Decisions happen here only.
//
// The list is the standard table (qh-table.jsx). The rows come from
// `qhInboxRows` (qh-data.jsx), which merges the four lists that the admin
// state already loads. The server filters each list to what this admin may
// decide, so the screen adds no permission rule. Each kind keeps its own
// detail and its own decision calls, unchanged:
//   query   QhQueryDetail (qh-admin.jsx)
//   manual  QhManualRunCard (qh-admin.jsx)
//   access  QhAccessRequestCard + EndpointMatch (qh-admin-access.jsx)
//   window  QhWindowRequestCard (qh-admin-access.jsx)
//   change  QhChangeCard (qh-admin-changes.jsx)
const { useState: useInb, useEffect: useInbEf, useRef: useInbRef } = React;

// The Kind chips. They and the Kind column filter are one state.
const QH_INBOX_CHIPS = [['all', 'All'], ['query', 'Queries'], ['access', 'Access'], ['window', 'Auto-approve'], ['manual', 'Run manually'], ['change', 'Changes']];
const QH_INBOX_DETAIL_TITLE = { manual: 'Run manually', access: 'Access request', window: 'Auto-approve request', change: 'Change request' };

// Who decides an access request: a super-admin, and a Jr DBA for RO only. The
// server has the same rule (`_check_access_decider`).
function qhDecidesAccess(user, er) {
  if (qhAdminLevel(user) === 'super') return true;
  return !!(user && user.level === 'jr_dba') && !!er && er.tier === 'RO';
}

function InboxView({ st, user, role }) {
  // Decisions are optimistic: each decision reloads its list, but that round
  // trip lands AFTER this render. A decided row is hidden at once, so the
  // detail never shows it with live buttons. A reload of a list clears the
  // hidden rows of that kind: the server has the last word.
  const [hidden, setHidden] = useInb({ query: [], manual: [], access: [], window: [], change: [] });
  const clearKind = (k) => setHidden(h => (h[k].length ? { ...h, [k]: [] } : h));
  useInbEf(() => clearKind('query'), [st.queue]);
  useInbEf(() => clearKind('manual'), [st.manualRuns]);
  useInbEf(() => clearKind('access'), [st.endpointReqs]);
  useInbEf(() => clearKind('window'), [st.autoRequests]);
  useInbEf(() => clearKind('change'), [st.changeRequests]);
  const rows = qhInboxRows(st).filter(r => hidden[r.kind].indexOf(r.id) < 0);
  const queueItems = (st.queue || []).filter(x => hidden.query.indexOf(x.id) < 0);

  const isSuper = qhAdminLevel(user) === 'super';
  const actor = user ? ('dba.' + user.name.split(' ')[0].toLowerCase()) : 'dba';
  const killOn = !!(st.killSwitch && st.killSwitch.enabled);
  const killSay = killOn ? 'Kill switch is on. Resume queries first.' : null;

  const [showHist, setShowHist] = useInb(false);
  const cols = qhInboxCols(true);
  const t = useQhTable(cols, { defaultSort: QH_INBOX_DEFAULT_SORT });
  // `#admin/inbox?kind=access` opens with the Kind filter set (the links on
  // the Connections and Auto-approve screens).
  useInbEf(() => {
    const k = qhInboxKindFromHash(typeof location !== 'undefined' ? location.hash : '');
    if (k) t.setPicked('kind', [k]);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  const shown = showHist ? [] : t.apply(rows);
  const counts = qhInboxKindCounts(rows);
  const kindPicked = (t.filters.kind && t.filters.kind.picked) || [];
  const chipOn = (k) => (k === 'all' ? kindPicked.length === 0 : kindPicked.length === 1 && kindPicked[0] === QH_INBOX_KIND_LABEL[k]);
  const pickChip = (k) => t.setPicked('kind', k === 'all' ? [] : [QH_INBOX_KIND_LABEL[k]]);

  // The open row. Nothing picked opens the first row on screen, so the first
  // request opens at once when the lists load (2026-10-24 rule of the queue).
  const [sel, setSel] = useInb(null);
  const cur = showHist ? null : (rows.find(r => r.key === sel) || shown[0] || null);
  const decidedFn = (kind) => (id) => {
    const key = kind + ':' + id;
    setSel(qhInboxNextKey(shown.map(r => r.key), key));
    setHidden(h => ({ ...h, [kind]: h[kind].concat([id]) }));
  };

  // Batch approve: queries only, never a schema change, only the rows on
  // screen (qhQueueBatchIds). `live` is the selection cut to that list in THIS
  // render, so "Approve N" can never send an id that left the screen. The
  // effect then clears it from the state too.
  const [checked, setChecked] = useInb([]);
  const queryShown = shown.filter(r => r.kind === 'query').map(r => r.src);
  const allIds = qhQueueBatchIds(queryShown);
  const allKey = allIds.join('\u0001');
  useInbEf(() => { setChecked(c => qhQueuePrune(c, allIds)); }, [allKey]);
  const live = qhQueuePrune(checked, allIds);
  const ddlLeftOut = queryShown.length - allIds.length;
  const allChecked = allIds.length > 0 && live.length >= allIds.length;
  const someChecked = live.length > 0 && !allChecked;
  const toggleCheck = (id) => setChecked(c => (c.includes(id) ? c.filter(x => x !== id) : [...c, id]));

  // Keyboard: J next and K previous over the rows on screen. A, D and C
  // belong to the query detail. History lists decided requests: no key moves.
  const keyRef = useInbRef(null);
  keyRef.current = (e) => {
    if (showHist) return;
    const k = qhAdminKeyOf(e);
    if (k !== 'j' && k !== 'k') return;
    if (!shown.length) return;
    const i = shown.findIndex(r => cur && r.key === cur.key);
    const next = k === 'j' ? Math.min(shown.length - 1, i + 1) : Math.max(0, i < 0 ? 0 : i - 1);
    setSel(shown[next].key);
    e.preventDefault();
  };
  useInbEf(() => {
    const on = (e) => keyRef.current && keyRef.current(e);
    document.addEventListener('keydown', on);
    return () => document.removeEventListener('keydown', on);
  }, []);

  const cell = (c, r) => {
    switch (c.key) {
      case 'sel': {
        // Only a query that is not DDL goes in a batch (2026-12-07). Any other
        // row has no box: a box that looked clickable and was not confused
        // people. The cell keeps its width, so the columns stay in line.
        if (r.kind !== 'query' || r.ddl) return null;
        return (
          <label className="qh-qcheck">
            <input type="checkbox" checked={live.includes(r.id)}
                   onChange={() => toggleCheck(r.id)}
                   aria-label={'Select request from ' + r.who} />
            <span className="qh-qcheck-box">{QCHK}</span>
          </label>
        );
      }
      case 'kind':
        return (
          <button type="button" className="qh-inbox-open" onClick={() => setSel(r.key)}
                  aria-label={'Review ' + r.kindLabel.toLowerCase() + ' from ' + r.who} aria-pressed={!!(cur && cur.key === r.key)}>
            <span className="qh-inbox-kind">{r.kindLabel}</span>
            {r.ddl && r.kind === 'query' && <span className="qh-inbox-ddl">DDL</span>}
            {r.bundle && <span className="qh-bundle-chip">{r.bundle}</span>}
          </button>
        );
      case 'who':
        return (
          <>
            <div className="qh-inbox-who" title={r.whoHandle && r.whoHandle !== r.who ? r.whoHandle : undefined}>{r.who}</div>
            {r.summary && <div className={'qh-inbox-sum' + (r.kind === 'query' || r.kind === 'manual' ? ' is-sql' : '')} title={r.summary}>{r.summary}</div>}
          </>
        );
      case 'target': return <span className="qh-mono">{r.target}</span>;
      case 'tier': return r.tier ? <span className="qh-inbox-tier"><TierBadge tier={r.tier} sm />{r.tierLabel !== r.tier ? <span className="qh-muted">{r.tierLabel.slice(r.tier.length + 3)}</span> : null}</span> : null;
      case 'waiting': return <span title={qhFmt(r.at)}>{qhAgo(r.at)}</span>;
      case 'status': return <span className="qh-inbox-status">{r.status}</span>;
      default: return null;
    }
  };

  const n = rows.length;
  return (
    <>
    <QhQueueKillBar st={st} user={user} canWrite={qhAdminLevel(user) !== 'admin'} />
    <div className="qh-aqueue qh-inbox">
      <div className="qh-aqueue-list qh-inbox-list">
        <div className="qh-aview-head">
          <div>
            <div className="qh-aview-title">Requests and approvals</div>
            <div className="qh-aview-sub">{qhCount(n, 'request')} {n === 1 ? 'waits' : 'wait'} for your decision · you approve as {role === 'super' ? 'super-admin' : 'DBA'}</div>
          </div>
        </div>
        {!isSuper && <QhMyChanges st={st} />}
        <div className="qh-qfilter qh-inbox-filter">
          <div className="qh-seg qh-seg-sm">
            <button className={'qh-seg-opt' + (!showHist ? ' is-active' : '')} onClick={() => setShowHist(false)}>Pending · {n}</button>
            <button className={'qh-seg-opt' + (showHist ? ' is-active' : '')} onClick={() => setShowHist(true)}>History</button>
          </div>
          {!showHist && (
            <div className="qh-inbox-chips" role="group" aria-label="Kind">
              {QH_INBOX_CHIPS.filter(([k]) => k !== 'change' || isSuper).map(([k, label]) => (
                <button key={k} type="button" className={'qh-chip' + (chipOn(k) ? ' is-active' : '')} aria-pressed={chipOn(k)} onClick={() => pickChip(k)}>
                  {label}<span className="qh-chipn">{counts[k]}</span>
                </button>
              ))}
            </div>
          )}
        </div>
        {queryShown.length > 0 && (
          <>
            <div className={'qh-batchbar' + (live.length ? ' is-armed' : '')}>
              <label className="qh-qcheck qh-batchbar-all">
                <input type="checkbox" checked={allChecked} disabled={!allIds.length}
                       onChange={() => setChecked(allChecked ? [] : allIds)}
                       aria-label={allChecked ? 'Deselect all requests' : 'Select all ' + qhCount(allIds.length, 'request') + ' shown'} />
                <span className={'qh-qcheck-box' + (someChecked ? ' is-some' : '')}>{QCHK}</span>
              </label>
              <span>{live.length ? live.length + ' selected' : 'Select all ' + allIds.length}</span>
              <div className="qh-flex1" />
              {live.length > 0 && (
                <div className="qh-batchbar-actions">
                  <button className="qh-btn qh-btn-primary qh-btn-sm" disabled={killOn} title={killSay} onClick={() => { st.batchApprove(live, actor); setChecked([]); }}>Approve {live.length}</button>
                  <button className="qh-btn qh-btn-ghost qh-btn-sm" onClick={() => setChecked([])}>Clear</button>
                </div>
              )}
            </div>
            <div className="qh-batchbar-note">{qhQueueBatchNote(ddlLeftOut)} Other kinds are decided one by one.</div>
          </>
        )}
        <div className="qh-inbox-body">
          {showHist && <QhApprovalsHistory />}
          {!showHist && n === 0 && (
            <div className="qh-aempty"><AdminIcons.approvals /><div>Nothing waits for your decision.</div>
              {/* The sentence naming where a decided request went is also the
                  way there. `#admin/audit` is picked up by the hashchange
                  listener in AdminPanel. */}
              <div className="qh-aempty-hint">Approved and denied requests move to the <a className="qh-aempty-link" href="#admin/audit">audit log</a>.</div></div>
          )}
          {!showHist && n > 0 && (
            <>
              <QhTableNote t={t} shown={shown.length} total={n} noun="requests" />
              <div className="qh-tablewrap">
                <table className="qh-atable qh-inbox-table">
                  <QhTableHead t={t} rows={rows} />
                  <tbody>
                    {shown.length === 0 && <QhTableNoMatch t={t} colSpan={cols.length} />}
                    {shown.map(r => (
                      <tr key={r.key} className={'qh-inbox-row' + (cur && cur.key === r.key ? ' is-active' : '') + (r.ddl ? ' is-ddl' : '')}
                          onClick={(e) => { if (!e.target.closest('label')) setSel(r.key); }}>
                        {cols.map(c => <td key={c.key} className={c.thClass || undefined}>{cell(c, r)}</td>)}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          )}
        </div>
      </div>

      <div className="qh-adetail qh-inbox-detail">
        {showHist ? <div className="qh-aempty big"><AdminIcons.approvals /><div>History shows decided queries. Open Pending to decide.</div></div>
        : !cur ? <div className="qh-aempty big"><AdminIcons.approvals /><div>Nothing to review.</div></div>
        : cur.kind === 'query' ? <QhQueryDetail st={st} user={user} cur={cur.src} items={queueItems} onDecided={decidedFn('query')} />
        : (
          <>
            <div className="qh-inbox-dtitle">{QH_INBOX_DETAIL_TITLE[cur.kind]}</div>
            {cur.kind === 'manual' && <QhManualRunCard key={cur.key} st={st} it={cur.src} onClosed={decidedFn('manual')} />}
            {cur.kind === 'access' && <QhAccessRequestCard key={cur.key} er={cur.src} st={st} user={user} readOnly={!qhDecidesAccess(user, cur.src)} onDecided={decidedFn('access')} />}
            {cur.kind === 'access' && !qhDecidesAccess(user, cur.src) && <div className="qh-ercard-by">This request asks for more than RO. A super-admin decides it.</div>}
            {cur.kind === 'window' && <QhWindowRequestCard key={cur.key} r={cur.src} st={st} onDecided={decidedFn('window')} />}
            {cur.kind === 'change' && <QhChangeCard key={cur.key} r={cur.src} st={st} onDecided={decidedFn('change')} />}
            <div className="qh-adetail-keys" aria-hidden="true">Keys: <kbd>J</kbd> next · <kbd>K</kbd> previous</div>
          </>
        )}
      </div>
    </div>
    </>
  );
}

Object.assign(window, { InboxView, qhDecidesAccess, QH_INBOX_CHIPS, QH_INBOX_DETAIL_TITLE });
