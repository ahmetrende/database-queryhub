// QueryHub Admin — insights views: Metrics, Feedback.
// The audit screen moved to its own file in the 2026-09-09 (b) round; it grew a
// detail rail, server-side paging and a derived category vocabulary, and none of
// that belongs in a file whose other two views are charts.
const { useState: useIns } = React;

// Human-readable execution duration from milliseconds.
function qhDurMs(ms) {
  if (ms == null) return '—';
  if (ms < 1000) return ms + 'ms';
  const s = ms / 1000;
  if (s < 60) return (s < 10 ? s.toFixed(1) : Math.round(s)) + 's';
  const m = Math.floor(s / 60), rs = Math.round(s % 60);
  return m + 'm' + (rs ? ' ' + rs + 's' : '');
}

// ---------- Metrics ----------
function Stat({ k, v, sub }) {
  return <div className="qh-metric"><div className="qh-metric-v">{v}</div><div className="qh-metric-k">{k}</div>{sub && <div className="qh-metric-sub">{sub}</div>}</div>;
}

const _DOW = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
function _fmtSec(s) {
  if (s == null) return '—';
  if (s < 1) return '0s';
  if (s < 120) return Math.round(s) + 's';
  if (s < 36000) return (s / 60).toFixed(1) + 'm';
  return (s / 3600).toFixed(1) + 'h';
}
function _fmtBytes(b) {
  if (b == null) return '—';
  const u = ['B', 'KB', 'MB', 'GB']; let n = b, i = 0;
  while (n >= 1024 && i < 3) { n /= 1024; i++; }
  return (i && n < 10 ? n.toFixed(1) : Math.round(n)) + u[i];
}
function _fmtNum(n) { return n == null ? '—' : Number(n).toLocaleString(); }
function _pctStr(v) { return v == null ? '—' : Math.round(v * 100) + '%'; }

// Horizontal labelled bar list — reuses the existing toplist styles.
function BarList({ items, fmt }) {
  const mx = Math.max(1, ...items.map(it => it.value || 0));
  if (!items.length) return <div className="qh-metric-sub">No data yet.</div>;
  return (
    <div className="qh-toplist">
      {items.map((it, i) => (
        <div key={it.label + i} className="qh-toprow">
          <span className="qh-topuser" title={it.label}>{it.label}</span>
          <div className="qh-toptrack"><div className="qh-topfill" style={{ width: ((it.value || 0) / mx * 100) + '%' }} /></div>
          <span className="qh-topn">{fmt ? fmt(it.value) : _fmtNum(it.value)}</span>
        </div>
      ))}
    </div>
  );
}

// Compact weekly % trend bars — reuses qh-bars.
function TrendBars({ data, valKey, fmtTitle }) {
  if (!data.length) return <div className="qh-metric-sub">No data yet.</div>;
  const mx = Math.max(1, ...data.map(d => d[valKey] || 0));
  return (
    <div className="qh-bars">
      {data.map(d => <div key={d.period} className="qh-bar-wrap"><div className="qh-bar" style={{ height: ((d[valKey] || 0) / mx * 100) + '%' }} title={fmtTitle(d)} /></div>)}
    </div>
  );
}

// "6 min" style time for the decision-time panel. '—' for a missing value.
function qhDecisionSec(s) {
  if (s == null || isNaN(s)) return '—';
  if (s < 60) return Math.round(s) + ' s';
  if (s < 3600) return Math.max(1, Math.round(s / 60)) + ' min';
  const h = s / 3600;
  return (h < 10 ? Math.round(h * 10) / 10 : Math.round(h)) + ' h';
}
function qhBandLabel(b) {
  if (b.toSec == null) return 'Over ' + qhDecisionSec(b.fromSec);
  return qhDecisionSec(b.fromSec) + ' to ' + qhDecisionSec(b.toSec);
}
const QH_METRIC_WINDOWS = [['7d', 'Last 7 days'], ['30d', 'Last 30 days']];

// How long a person took to decide, for the chosen window. `state` is
// 'loading', 'error' or a decisionTime object. At most five rows per list.
function DecisionTime({ win, state }) {
  const label = (QH_METRIC_WINDOWS.find(w => w[0] === win) || [0, win])[1];
  if (state === 'loading') return <div className="qh-mcard qh-dec" aria-busy="true"><div className="qh-mcard-title">Decision time · {label}</div><div className="qh-metric-sub">Loading…</div></div>;
  if (state === 'error' || !state) return <div className="qh-mcard qh-dec" role="alert"><div className="qh-mcard-title">Decision time · {label}</div><div className="qh-metric-sub">Could not load the decision time for this window.</div></div>;
  if (!state.requests) return <div className="qh-mcard qh-dec"><div className="qh-mcard-title">Decision time · {label}</div><div className="qh-metric-sub">No request was decided in this window.</div></div>;
  const bands = state.bands || [];
  const bMax = Math.max(1, ...bands.map(b => b.count || 0));
  const list = (rows) => (rows || []).slice(0, 5);
  const rowsOf = (rows) => list(rows).length === 0
    ? <div className="qh-metric-sub">No data yet.</div>
    : <div className="qh-dec-rows">{list(rows).map(r => (
        <div key={r.name} className="qh-dec-row"><span className="qh-dec-name" title={r.name}>{r.name}</span>
          <span className="qh-dec-n">{r.requests} requests</span>
          <span className="qh-dec-v">{qhDecisionSec(r.p50Sec)} median · {qhDecisionSec(r.p90Sec)} p90</span></div>))}</div>;
  return (
    <div className="qh-mcard qh-dec">
      <div className="qh-mcard-title">Decision time · {label}</div>
      <div className="qh-kpi-grid qh-kpi-flush">
        <Stat k="Median" v={qhDecisionSec(state.p50Sec)} />
        <Stat k="Slowest 10% take over" v={qhDecisionSec(state.p90Sec)} sub={_fmtNum(state.requests) + ' decided'} />
      </div>
      <div className="qh-dec-bands">{bands.map(b => (
        <div key={b.fromSec} className="qh-dec-band"><span className="qh-dec-bl">{qhBandLabel(b)}</span>
          <div className="qh-toptrack"><div className="qh-topfill" style={{ width: ((b.count || 0) / bMax * 100) + '%' }} /></div>
          <span className="qh-topn">{_fmtNum(b.count)}</span></div>))}</div>
      <div className="qh-mcards">
        <div><div className="qh-dec-h">By server</div>{rowsOf(state.byServer)}</div>
        <div><div className="qh-dec-h">By team</div>{rowsOf(state.byTeam)}</div>
      </div>
    </div>
  );
}

// Channel mix: the door the requests of the window came through, and how many
// different people used each door. The rule (a blank origin reads as slack, a
// person who used two doors counts once in each row and once in the total) is
// metrics_defs.channel_mix on the server. The static dashboard repeats it in
// JavaScript, and tests/test_metrics_channel_mix.py runs both. This view only
// draws the answer. `state` is 'loading', 'error' or { mix, weekly }.
const QH_CHAN_KNOWN = ['slack', 'web', 'idp', 'mcp'];
function qhChanClass(key) { return 'seg-chan-' + (QH_CHAN_KNOWN.includes(key) ? key : 'other'); }
function qhChanCell(week, key) { return ((week.byChannel || {})[key]) || { requests: 0, users: 0 }; }
function qhShareStr(v) { return v == null ? '—' : v + '%'; }

function ChannelMix({ label, state }) {
  const title = 'Channel mix · ' + label;
  if (state === 'loading') return <div className="qh-mcard qh-chan" aria-busy="true"><div className="qh-mcard-title">{title}</div><div className="qh-metric-sub">Loading…</div></div>;
  if (state === 'error' || !state || !state.mix) return <div className="qh-mcard qh-chan" role="alert"><div className="qh-mcard-title">{title}</div><div className="qh-metric-sub">Could not load the channel mix for this window.</div></div>;
  const mix = state.mix, chans = mix.channels || [];
  if (!chans.length) return <div className="qh-mcard qh-chan"><div className="qh-mcard-title">{title}</div><div className="qh-metric-sub">No request came in during this window.</div></div>;
  const weeks = state.weekly || [];
  const total = (w) => chans.reduce((n, c) => n + qhChanCell(w, c.key).requests, 0);
  const wMax = Math.max(1, ...weeks.map(total));
  return (
    <div className="qh-mcards">
      <div className="qh-mcard qh-chan">
        <div className="qh-mcard-title">{title}</div>
        {/* Left out of the standard table on purpose (2026-12-02): five fixed rows
            and a total row, so a filter or a sort has nothing to work on. */}
        <div className="qh-tablewrap"><table className="qh-atable">
          <thead><tr><th>Channel</th><th>Requests</th><th>Share of requests</th><th>People</th><th>Share of people</th></tr></thead>
          <tbody>
            {chans.map(c => (
              <tr key={c.key} data-channel={c.key}>
                <td><span className={'qh-channame ' + qhChanClass(c.key)}>{c.label}</span></td>
                <td className="qh-mono">{_fmtNum(c.requests)}</td>
                <td><div className="qh-toprow"><div className="qh-toptrack"><div className={'qh-topfill qh-chanfill ' + qhChanClass(c.key)} style={{ width: c.requestShare + '%' }} /></div><span className="qh-topn">{qhShareStr(c.requestShare)}</span></div></td>
                <td className="qh-mono">{_fmtNum(c.users)}</td>
                <td className="qh-mono">{qhShareStr(c.userShare)}</td>
              </tr>
            ))}
            <tr className="qh-chantotal"><td><b>All channels</b></td><td className="qh-mono"><b>{_fmtNum(mix.totalRequests)}</b></td><td /><td className="qh-mono"><b>{_fmtNum(mix.totalUsers)}</b></td><td /></tr>
          </tbody>
        </table></div>
        <div className="qh-dec-h">People by the channels they used</div>
        <div className="qh-dec-rows">
          {(mix.segments || []).map(g => (
            <div key={g.label} className="qh-dec-row"><span className="qh-dec-name" title={g.label}>{g.label}</span><span className="qh-dec-n">{_fmtNum(g.users)} {g.users === 1 ? 'person' : 'people'}</span></div>
          ))}
        </div>
        <div className="qh-metric-sub">A person who used two channels counts once in each channel row and once in the total.</div>
      </div>
      <div className="qh-mcard qh-chan">
        <div className="qh-mcard-title">Requests per week by channel</div>
        {!weeks.length ? <div className="qh-metric-sub">No data yet.</div> : (
          <div className="qh-stackbars">
            {weeks.map(w => (
              <div key={w.period} className="qh-stackcol" title={w.period + ' · ' + _fmtNum(total(w)) + ' requests · ' + chans.map(c => { const x = qhChanCell(w, c.key); return c.label + ' ' + x.requests + ' (' + x.users + (x.users === 1 ? ' person' : ' people') + ')'; }).join(' · ')}>
                <div className="qh-stack" style={{ height: (total(w) / wMax * 100) + '%' }}>
                  {chans.map(c => <div key={c.key} className={'qh-stackseg ' + qhChanClass(c.key)} style={{ flexGrow: qhChanCell(w, c.key).requests }} />)}
                </div>
              </div>
            ))}
          </div>
        )}
        <div className="qh-legend">{chans.map(c => <span key={c.key} className={'lg ' + qhChanClass(c.key)}>{c.label}</span>)}</div>
      </div>
    </div>
  );
}

// The columns of the three Metrics lists (the standard table, 2026-12-02).
function qhInsLowCols() {
  return [
    { key: 'user', label: 'User', filter: 'text', sort: 'text', value: r => qhPersonName(r.user) },
    { key: 'rating', label: 'Rating', filter: 'values', sort: 'number', value: r => r.rating, text: r => (r.rating == null ? '' : r.rating + '★') },
    { key: 'feedback', label: 'Feedback', filter: 'text', sort: 'text', value: r => r.feedback || '' },
    { key: 'when', label: 'When', sort: 'date', value: r => r.when || null },
  ];
}
function qhInsImportCols() {
  return [
    { key: 'when', label: 'When', sort: 'date', value: r => r.when || null },
    { key: 'user', label: 'User', filter: 'text', sort: 'text', value: r => qhPersonName(r.user) },
    { key: 'target', label: 'Target / DB', filter: 'text', sort: 'text', value: r => (r.target || '?') + ' / ' + (r.db || '') },
    { key: 'table', label: 'Table', filter: 'text', sort: 'text', value: r => (r.table || '') + (r.isNew ? ' (new)' : '') },
    { key: 'status', label: 'Status', filter: 'values', sort: 'text', value: r => r.status || '' },
    { key: 'rows', label: 'Rows', sort: 'number', value: r => r.rows },
    { key: 'bytes', label: 'Size', sort: 'number', value: r => r.bytes },
  ];
}
// One column per key of the first row. A column sorts as numbers when every
// non-empty value in it is a number.
function qhInsWhoCols(rows) {
  const list = rows || [];
  return Object.keys(list[0] || {}).map(k => {
    const vals = list.map(r => r[k]).filter(v => v !== null && v !== undefined && v !== '');
    const num = vals.length > 0 && vals.every(v => typeof v === 'number');
    return { key: k, label: k, filter: 'text', sort: num ? 'number' : 'text', value: r => (r[k] == null ? '' : (num ? r[k] : String(r[k]))) };
  });
}

function QhInsLowTable({ rows }) {
  const t = useQhTable(qhInsLowCols());
  const view = t.apply(rows);
  return (
    <>
      <QhTableNote t={t} shown={view.length} total={rows.length} noun="ratings" />
      <div className="qh-tablewrap"><table className="qh-atable">
        <QhTableHead t={t} rows={rows} />
        <tbody>{view.length === 0 && <QhTableNoMatch t={t} colSpan={t.cols.length} />}{view.map((r, i) => <tr key={i}><td><b title={qhIsHandleName(r.user) ? r.user : null}>{qhPersonName(r.user)}</b></td><td>{r.rating}★</td><td>{r.feedback || '—'}</td><td className="qh-muted">{r.when ? qhFmt(r.when) : '—'}</td></tr>)}</tbody></table></div>
    </>
  );
}

// The column filters and the sort run on the whole list. Then the first 20
// rows show, and a line says how many more exist.
function QhInsImportsTable({ rows }) {
  const t = useQhTable(qhInsImportCols());
  const view = t.apply(rows);
  const cut = view.slice(0, 20);
  return (
    <>
      <QhTableNote t={t} shown={view.length} total={rows.length} noun="imports" />
      <div className="qh-tablewrap"><table className="qh-atable">
        <QhTableHead t={t} rows={rows} />
        <tbody>{view.length === 0 && <QhTableNoMatch t={t} colSpan={t.cols.length} />}{cut.map(r => <tr key={r.id}><td className="qh-muted">{r.when ? qhFmt(r.when) : '—'}</td><td title={qhIsHandleName(r.user) ? r.user : null}>{qhPersonName(r.user)}</td><td className="qh-mono">{(r.target || '?') + ' / ' + (r.db || '')}</td><td className="qh-mono">{r.table}{r.isNew ? ' (new)' : ''}</td><td className={'qh-csv-st is-' + (r.status || '')}>{r.status}</td><td className="qh-mono">{_fmtNum(r.rows)}</td><td className="qh-mono">{_fmtBytes(r.bytes)}</td></tr>)}</tbody></table></div>
      {view.length > 20 && <div className="qh-metric-sub" data-imports-cut="1">Showing the first 20 of {view.length} imports.</div>}
    </>
  );
}

function QhInsWhoTable({ rows }) {
  const cols = qhInsWhoCols(rows);
  const t = useQhTable(cols);
  const view = t.apply(rows);
  return (
    <>
      <QhTableNote t={t} shown={view.length} total={rows.length} noun="rows" />
      <div className="qh-tablewrap"><table className="qh-atable">
        <QhTableHead t={t} rows={rows} />
        <tbody>{view.length === 0 && <QhTableNoMatch t={t} colSpan={cols.length} />}{view.map((r, i) => <tr key={i}>{cols.map(c => <td key={c.key} className="qh-mono">{r[c.key] == null ? '' : String(r[c.key])}</td>)}</tr>)}</tbody></table></div>
    </>
  );
}

function MetricsView({ st }) {
  const [win, setWin] = useIns('30d');
  // { win, data } once a window answered, { win, error } when it failed.
  const [res, setRes] = useIns(null);
  const [tick, setTick] = useIns(0);
  React.useEffect(() => {
    let live = true;
    qhApi.adminMetrics(win)
      .then(r => { if (live) setRes({ win, data: r || {} }); })
      .catch(() => { if (live) setRes({ win, error: true }); });
    return () => { live = false; };
  }, [win, tick]);
  const fresh = res && res.win === win ? res : null;
  const decState = !fresh ? 'loading' : fresh.error ? 'error' : (fresh.data.decisionTime || 'error');
  const winLabel = (QH_METRIC_WINDOWS.find(w => w[0] === win) || [0, win])[1];
  const chanState = !fresh ? 'loading' : fresh.error ? 'error'
    : (fresh.data.channelMix ? { mix: fresh.data.channelMix, weekly: fresh.data.channelWeekly || [] } : 'error');
  const m = (fresh && fresh.data) || st.metrics || {};
  const tabs = (
    <div className="qh-seg qh-seg-sm qh-mwin" role="tablist" aria-label="Metrics window">
      {QH_METRIC_WINDOWS.map(([v, l]) => (
        <button key={v} type="button" role="tab" aria-selected={win === v} className={'qh-seg-opt' + (win === v ? ' is-active' : '')} onClick={() => setWin(v)}>{l}</button>))}
      {fresh && fresh.error && <button type="button" className="qh-btn qh-btn-ghost qh-btn-sm" onClick={() => setTick(tick + 1)}>Try again</button>}
    </div>
  );
  if (!m.headline) return (
    <div className="qh-apad"><div className="qh-aview-head"><div>
      <div className="qh-aview-title">Metrics</div><div className="qh-aview-sub">Loading…</div>
    </div>{tabs}</div>
    <DecisionTime win={win} state={decState} />
    <ChannelMix label={winLabel} state={chanState} /></div>
  );
  const h = m.headline, cost = m.costSavings || {};
  const vol = m.volumeWeekly || [];
  const volMax = Math.max(1, ...vol.map(v => v.total));
  const sla = (m.approvalSla && m.approvalSla.overall) || {};
  const tierT = m.tierTotals || { RO: 0, RW: 0, DDL: 0 };
  const tierSum = (tierT.RO || 0) + (tierT.RW || 0) + (tierT.DDL || 0);
  const peak = m.peakHours || [];
  const peakMax = Math.max(1, ...peak.flat());
  const low = m.ratingLow || [], imports = m.csvImports || [], csv = m.csvSummary || {}, who = m.whoCanWhat || [];

  return (
    <div className="qh-apad">
      <div className="qh-aview-head"><div>
        <div className="qh-aview-title">Metrics</div>
        <div className="qh-aview-sub">From p_metrics_* (self-test excluded){m.reportStart ? ' · since ' + m.reportStart : ''} · {m.timezone || 'UTC'}{fresh && fresh.data.windowStart ? ' · window starts ' + qhFmt(fresh.data.windowStart) : ''}</div>
      </div>{tabs}</div>

      <DecisionTime win={win} state={decState} />

      <div className="qh-kpi-grid">
        <Stat k="Total requests" v={_fmtNum(h.total)} />
        <Stat k="Completed" v={_fmtNum(h.completed)} sub={_pctStr(h.successRate) + ' success'} />
        <Stat k="Failed" v={_fmtNum(h.failed)} />
        <Stat k="Denied" v={_fmtNum(h.rejected)} />
        <Stat k="Cancelled" v={_fmtNum(h.cancelled)} />
        <Stat k="Auto-approved" v={_pctStr(h.autoApproveRate)} sub="less DBA load" />
        <Stat k="Unique users" v={_fmtNum(h.uniqueUsers)} />
        <Stat k="Targets touched" v={_fmtNum(h.targetsTouched)} />
        <Stat k="p50 approval" v={_fmtSec(h.p50ApprovalSec)} />
        <Stat k="p95 approval" v={_fmtSec(h.p95ApprovalSec)} />
        <Stat k="Avg rating" v={h.avgRating != null ? h.avgRating : '—'} sub={(h.ratingCount || 0) + ' ratings'} />
      </div>

      <div className="qh-mcard">
        <div className="qh-mcard-title">Cost savings snapshot</div>
        <div className="qh-kpi-grid qh-kpi-flush">
          <Stat k="Completed" v={_fmtNum(cost.completed)} />
          <Stat k="DBA hours saved" v={cost.dbaHoursSaved != null ? cost.dbaHoursSaved : '—'} sub={(cost.dbaMinutesPerRequest || 0) + 'm × $' + (cost.dbaHourlyUsd || 0) + '/hr'} />
          <Stat k="DBA $ saved" v={'$' + _fmtNum(cost.dbaSavingUsd)} />
          <Stat k="Avoided replicas" v={_fmtNum(cost.avoidedReplicas)} />
          <Stat k="Infra $ / mo" v={'$' + _fmtNum(cost.infraUsdPerMonth)} sub="replicas + other" />
        </div>
      </div>

      <div className="qh-msection">Channels</div>
      <ChannelMix label={winLabel} state={chanState} />

      <div className="qh-msection">Volume, tiers & usage</div>
      <div className="qh-mcards">
        <div className="qh-mcard">
          <div className="qh-mcard-title">Weekly volume — status mix</div>
          <div className="qh-stackbars">
            {vol.map(w => (
              <div key={w.period} className="qh-stackcol" title={w.period + ' · ' + w.total + ' total · ' + w.activeUsers + ' users'}>
                <div className="qh-stack" style={{ height: (w.total / volMax * 100) + '%' }}>
                  <div className="qh-stackseg seg-completed" style={{ flexGrow: w.completed }} />
                  <div className="qh-stackseg seg-failed" style={{ flexGrow: w.failed }} />
                  <div className="qh-stackseg seg-rejected" style={{ flexGrow: w.rejected }} />
                  <div className="qh-stackseg seg-cancelled" style={{ flexGrow: w.cancelled }} />
                </div>
              </div>
            ))}
          </div>
          <div className="qh-legend"><span className="lg seg-completed">completed</span><span className="lg seg-failed">failed</span><span className="lg seg-rejected">rejected</span><span className="lg seg-cancelled">cancelled</span></div>
        </div>
        <div className="qh-mcard">
          <div className="qh-mcard-title">Tier mix</div>
          <div className="qh-tierbars">
            {['RO', 'RW', 'DDL'].map(t => (
              <div key={t} className="qh-tierbar-row">
                <TierBadge tier={t} sm />
                <div className="qh-tierbar-track"><div className={'qh-tierbar-fill tier-fill-' + t.toLowerCase()} style={{ width: (tierSum ? (tierT[t] || 0) / tierSum * 100 : 0) + '%' }} /></div>
                <span className="qh-tierbar-n">{_fmtNum(tierT[t])}</span>
              </div>
            ))}
          </div>
        </div>
      </div>

      <div className="qh-mcards">
        <div className="qh-mcard"><div className="qh-mcard-title">Approval latency percentiles</div>
          <BarList items={['p50', 'p75', 'p90', 'p95', 'p99'].map(p => ({ label: p, value: sla[p] || 0 }))} fmt={_fmtSec} /></div>
        <div className="qh-mcard"><div className="qh-mcard-title">Top users</div>
          <BarList items={(m.topUsers || []).map(u => ({ label: qhPersonName(u.name), value: u.count }))} /></div>
      </div>

      <div className="qh-mcards">
        <div className="qh-mcard"><div className="qh-mcard-title">Per-team usage</div>
          <BarList items={(m.teamUsage || []).slice(0, 10).map(u => ({ label: u.name, value: u.count }))} /></div>
        {/* Per-team and per-target rows are NOT people, so they are left alone
            — a database called `core.events` is not a name to title-case. */}
        <div className="qh-mcard"><div className="qh-mcard-title">Admin workload (decisions)</div>
          <BarList items={(m.adminWorkload || []).map(u => ({ label: qhPersonName(u.name), value: u.count }))} /></div>
      </div>

      <div className="qh-mcards">
        <div className="qh-mcard"><div className="qh-mcard-title">Target usage</div>
          <BarList items={(m.targetUsage || []).slice(0, 12).map(u => ({ label: u.name, value: u.count }))} /></div>
        <div className="qh-mcard"><div className="qh-mcard-title">Scheduled adoption (weekly %)</div>
          <TrendBars data={m.scheduledUsage || []} valKey="pct" fmtTitle={d => d.period + ' · ' + d.pct + '% (' + d.scheduled + '/' + d.total + ')'} /></div>
      </div>

      <div className="qh-mcard">
        <div className="qh-mcard-title">Peak hours — day × hour (local)</div>
        <div className="qh-heat">
          <div className="qh-heatrow"><span className="qh-heat-lbl" />{Array.from({ length: 24 }, (_, hh) => <span key={hh} className="qh-heat-h">{hh % 6 === 0 ? hh : ''}</span>)}</div>
          {peak.map((row, d) => (
            <div key={d} className="qh-heatrow">
              <span className="qh-heat-lbl">{_DOW[d]}</span>
              {row.map((c, hh) => <span key={hh} className="qh-heatcell" style={{ opacity: c ? (0.14 + 0.86 * c / peakMax) : 0.05 }} title={_DOW[d] + ' ' + hh + ':00 · ' + c + ' req'} />)}
            </div>
          ))}
        </div>
      </div>

      <div className="qh-msection">Quality & data</div>
      <div className="qh-mcards">
        <div className="qh-mcard"><div className="qh-mcard-title">Weekly avg rating (of 5)</div>
          <TrendBars data={m.ratingWeekly || []} valKey="avg" fmtTitle={d => d.period + ' · ' + d.avg + ' (' + d.count + ')'} /></div>
        <div className="qh-mcard"><div className="qh-mcard-title">Rating response rate (weekly %)</div>
          <TrendBars data={m.ratingResponse || []} valKey="pct" fmtTitle={d => d.period + ' · ' + d.pct + '% (' + d.rated + '/' + d.completed + ')'} /></div>
      </div>

      {low.length > 0 && (
        <div className="qh-mcard"><div className="qh-mcard-title">Low ratings (≤2) with feedback</div>
          <QhInsLowTable rows={low} />
        </div>
      )}

      <div className="qh-mcard">
        <div className="qh-mcard-title">CSV bulk imports</div>
        <div className="qh-kpi-grid">
          <Stat k="Imports" v={_fmtNum(csv.imports)} />
          <Stat k="Completed" v={_fmtNum(csv.completed)} />
          <Stat k="Failed" v={_fmtNum(csv.failed)} />
          <Stat k="Rows loaded" v={_fmtNum(csv.rowsLoaded)} />
          <Stat k="Success rate" v={csv.successRate != null ? csv.successRate + '%' : '—'} />
        </div>
        {imports.length > 0 && (
          <QhInsImportsTable rows={imports} />
        )}
      </div>

      {who.length > 0 && (
        <div className="qh-mcard"><div className="qh-mcard-title">Who can do what</div>
          <QhInsWhoTable rows={who} />
        </div>
      )}
    </div>
  );
}

// ---------- Feedback ----------
function Stars({ n }) {
  return <span className="qh-stars">{[1, 2, 3, 4, 5].map(i => <svg key={i} width="13" height="13" viewBox="0 0 24 24" fill={i <= n ? 'currentColor' : 'none'} stroke="currentColor" strokeWidth="1.6" strokeLinejoin="round"><path d="M12 3l2.6 5.3 5.9.9-4.3 4.1 1 5.8L12 16.9 6.8 19.2l1-5.8L3.5 9.2l5.9-.9z"/></svg>)}</span>;
}

function FeedbackView({ st }) {
  const fb = st.feedback;
  const avg = (fb.reduce((s, f) => s + f.score, 0) / fb.length).toFixed(1);
  return (
    <div className="qh-apad">
      <div className="qh-aview-head"><div><div className="qh-aview-title">Feedback</div><div className="qh-aview-sub">Developer ratings on their query experience · avg {avg} ★</div></div></div>
      <div className="qh-fblist">
        {fb.map(f => (
          <div key={f.id} className={'qh-fbcard' + (f.score <= 2 ? ' is-low' : '')}>
            <div className="qh-fbtop">
              {/* `user` is a display name from the identity source, so it is a
                  handle wherever no profile name existed — printed as a name,
                  with the raw handle on `title` (qh-data.jsx, 2026-09-17). */}
              <span className="qh-fbuser" title={qhIsHandleName(f.user) ? f.user : null}>{qhPersonName(f.user)}</span>
              <Stars n={f.score} />
              <span className="qh-qcard-when">{qhAgo(f.when)}</span>
            </div>
            <div className="qh-fbcomment">“{f.comment}”</div>
            <div className="qh-fbmeta">on query {f.queryId}</div>
          </div>
        ))}
      </div>
    </div>
  );
}

// qhDurMs is exported because the audit screen (qh-admin-audit.jsx) formats the
// same durations and a second copy of the rounding rules would drift.
Object.assign(window, { MetricsView, FeedbackView, qhDurMs, qhDecisionSec, qhBandLabel, DecisionTime, ChannelMix, qhChanClass,
  qhInsLowCols, qhInsImportCols, qhInsWhoCols, QhInsLowTable, QhInsImportsTable, QhInsWhoTable });
