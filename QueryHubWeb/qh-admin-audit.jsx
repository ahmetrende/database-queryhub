// QueryHub Admin — Audit log (design brief 2026-09-09 (c); renamed from "Audit
// trail" 2026-09-22 §7 — the operator calls it the audit log).
//
// Why this screen was rebuilt: it filtered `audit_log` through a hand-written
// list of 37 action names while the table held 132. 110 action types were
// invisible — a requester withdrawing a request, a super-admin viewing unmasked
// personal data, masking being switched off for a column, every auto-approve
// grant — and NOTHING ON THE SCREEN SAID ANYTHING WAS MISSING. The inverted
// filter (shipped) took visible types from 37 to 123 and exposed the design
// problem: seven chips, one of which had become a bucket of six unrelated
// questions.
//
// Three commitments follow from that, and they are the whole design:
//
//   1. CLASSIFICATION IS DERIVED, NEVER LISTED. Kind and effect are computed
//      server-side by an ordered pattern table read by one function, first match
//      wins — 47 patterns cover 121 of 132 real action types, and the rest land
//      in `unclassified` by construction. Adding one chip per new action is what
//      already failed, so this file contains no list of action names: seven
//      kinds, six effects and three actor kinds, all of which any name lands in.
//   2. A SLICE IS ALWAYS VISIBLE AS A SLICE. Every count carries its
//      denominator, unclassified actions are counted rather than absorbed, and
//      the deliberate exclusions are listed on screen with their size and a
//      control to include each. The failure was silence.
//   3. THE PAYLOAD HAS A PLACE THAT DOES NOT MOVE THE LIST. A detail rail, not
//      an expanding row: some payloads are one field and some are ten kilobytes,
//      and a list that reflows under the cursor is unusable for the thing this
//      screen is for — finding one specific event under time pressure.
const { useState: useAud, useEffect: useAudEf, useRef: useAudRef } = React;

// SEVEN kinds. Object-based, not verb-based: an auditor always arrives asking
// about a KIND OF THING — "who turned masking off on that column", "who enabled
// that server". The old set mixed verb-outcomes (Approvals) with objects
// (Grants), and that mix is why an unclassifiable action had nowhere to go.
//
// Two changed in round (c), both on measured data:
//   `usage` is new and is the trail's second-largest thing — 1,178 rows of
//   somebody opening the /sql modal, which was 73% of the old Access bucket and
//   is not an access event at all. It is EXCLUDED by default (below) because no
//   auditor arrives asking about it, but it is a real kind rather than a
//   permanent hide: "what was this person doing around the incident" is a real
//   question and a kind you cannot switch on cannot answer it.
//   `protection` is ordered second, ahead of `access`: once usage is removed it
//   is the LARGER of the two (444 vs 373) as well as the more sensitive.
const QH_AUD_CATS = {
  requests:    { label: 'Requests', hint: 'Approvals, rejections, change requests, withdrawals, runaway stops' },
  protection:  { label: 'Data protection', hint: 'Masking exemptions, unmasked views, exports' },
  access:      { label: 'Access', hint: 'Grants, auto-approve, roles, admins, teams, accounts' },
  connections: { label: 'Connections', hint: 'Targets, credentials, schema snapshots, migrations' },
  config:      { label: 'Configuration', hint: 'Fleet-wide settings and the kill switch' },
  usage:       { label: 'Usage', hint: 'Somebody opened a screen — no authority changed' },
  unclassified:{ label: 'Unclassified', hint: 'Action names no pattern claims yet' },
};
const QH_AUD_CAT_ORDER = ['requests', 'protection', 'access', 'connections', 'config', 'usage', 'unclassified'];
// Six effects — the second dimension, and the reason seven kinds is enough.
// *Data protection × Read* is every time somebody looked at unmasked personal
// data: two rows on the whole trail, and it is that small only because nobody
// could ask before. *Data protection × Removed* is every time masking was
// reduced — the question the five-names-for-one-event problem was hiding.
//
// `ran` is new in (c): `execution_runaway_stopped` and `execution_orphaned` are
// neither configuration nor structure, and nothing in the old set was about
// something happening during a run. It also gives the hidden lifecycle slice a
// name in the vocabulary, so including it fills an effect that already exists
// instead of distorting the other five.
const QH_AUD_EFFECTS = {
  added: 'Added', changed: 'Changed', removed: 'Removed', read: 'Read', decided: 'Decided', ran: 'Ran', other: 'Other',
};
const QH_AUD_EFFECT_ORDER = ['added', 'changed', 'removed', 'read', 'decided', 'ran', 'other'];
// THE THIRD DIMENSION, and the one that makes the biggest kind usable. 61% of
// the trail is machine activity and it is concentrated in one place: Requests is
// 6,044 rows and 78% of it is the auto-approver. A Requests filter that mixes
// 4,643 machine approvals with ~1,400 human ones answers a different question
// from the one asked — *who approved this* and *what was approved without
// anybody looking* are the two questions people actually arrive with.
//
// It is an ACTOR filter and not a split of Requests, because the human/machine
// distinction applies to every kind: the 379 job rows are mostly masking
// changes applied by a migration and security-config writes. Splitting one kind
// would not generalise; a dimension does.
const QH_AUD_ACTORS = {
  person: { label: 'People', hint: 'Somebody signed in did this' },
  auto:   { label: 'Auto-approver', hint: 'Approved without anybody looking' },
  job:    { label: 'Background job', hint: 'A background job or a migration' },
};
const QH_AUD_ACTOR_ORDER = ['person', 'auto', 'job'];
// THE FOURTH DIMENSION: how a request ended. A request that stopped with an
// error used to be hidden with the rest of the per-request lifecycle, so a person
// who got `Permission denied` could not find it on the screen that exists to find
// things. The server sends `outcome` on the row and counts it in `facets.outcomes`.
const QH_AUD_OUTCOMES = {
  failed: { label: 'Failed requests', hint: 'A request that stopped with an error or did not finish' },
};
const QH_AUD_OUTCOME_ORDER = ['failed'];

const AudIcon = {
  search: () => <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round"><circle cx="11" cy="11" r="7" /><path d="M21 21l-4.3-4.3" /></svg>,
  x: () => <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round"><path d="M6 6l12 12M18 6L6 18" /></svg>,
  copy: () => <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><rect x="9" y="9" width="13" height="13" rx="2" /><path d="M5 15H4a2 2 0 01-2-2V4a2 2 0 012-2h9a2 2 0 012 2v1" /></svg>,
  info: () => <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round"><circle cx="12" cy="12" r="9" /><path d="M12 11v5M12 8h.01" /></svg>,
};

function audNum(n) { return n == null ? '—' : Number(n).toLocaleString(); }
function audDayKey(iso) { return new Date(iso).toDateString(); }
function audDayLabel(iso) {
  const d = new Date(iso), t = new Date(), y = new Date(Date.now() - 86400000);
  if (d.toDateString() === t.toDateString()) return 'Today';
  if (d.toDateString() === y.toDateString()) return 'Yesterday';
  return d.toLocaleDateString('en-GB', { day: 'numeric', month: 'long', year: d.getFullYear() === t.getFullYear() ? undefined : 'numeric' });
}
// Keys that describe the browser or the plumbing, not the event. Skipped when a
// row has no better summary, so the middle of the list says what happened.
const AUD_NOISE_KEYS = new Set(['user_agent', 'client_ip', 'session_id', 'grant_id', 'scheduled_for', 'origin', 'stage']);
const audOneLine = (t, n) => { const x = String(t == null ? '' : t).replace(/\s+/g, ' ').trim(); return x.length > n ? x.slice(0, n) + '…' : x; };
// One line that says what the row is about, read from the row and nothing else:
// the error for a failure, the SQL for a request, the payload facts otherwise.
// Truncated by CSS to the width the list has, so a wide screen shows more.
function audSummary(r) {
  const rq = r.request;
  if (r.outcome === 'failed') {
    const e = (rq && rq.error) || (r.detail && r.detail.error);
    if (e) return { kind: 'error', text: audOneLine(e, 400) };
  }
  if (rq && rq.sql) return { kind: 'sql', text: audOneLine(rq.sql, 400) };
  const d = r.detail || {};
  const parts = [];
  Object.keys(d).forEach(k => {
    const v = d[k];
    if (AUD_NOISE_KEYS.has(k) || v === null || v === undefined || v === '') return;
    if (typeof v === 'object') return;
    parts.push(k.replace(/_/g, ' ') + ' ' + audOneLine(v, 60));
  });
  return parts.length ? { kind: 'facts', text: parts.slice(0, 4).join(' · ') } : null;
}
// ---------- CSV download (the rows on screen) ----------
// Reuses qhCsvCell (qh-data.jsx): RFC 4180 quoting plus the formula guard.
const QH_AUDIT_CSV_COLS = ['time', 'actor', 'action', 'target', 'details'];
function qhAuditCsvActor(a) {
  if (!a) return '';
  if (a.kind === 'auto') return 'Auto-approver';
  return a.name || a.handle || '';
}
function qhAuditCsvTarget(r) {
  const q = r.request;
  if (q && q.connection && q.connection !== '—') return q.connection + (q.database && q.database !== '—' ? '/' + q.database : '');
  return r.target || '';
}
// The details as one text field: the error, the SQL, or the payload as JSON.
function qhAuditCsvDetails(r) {
  const q = r.request, d = r.detail || {};
  if (r.outcome === 'failed') {
    const e = (q && q.error) || d.error;
    if (e) return String(e);
  }
  if (q && q.sql) return String(q.sql);
  return Object.keys(d).length ? JSON.stringify(d) : '';
}
// BOM + header + one line per row. The BOM makes a spreadsheet read UTF-8.
function qhAuditCsv(rows) {
  const lines = [QH_AUDIT_CSV_COLS.join(',')];
  (rows || []).forEach(r => {
    if (!r) return;
    lines.push([r.time ? new Date(r.time).toISOString() : '', qhAuditCsvActor(r.actor),
      r.actionLabel || r.action, qhAuditCsvTarget(r), qhAuditCsvDetails(r)].map(qhCsvCell).join(','));
  });
  return '﻿' + lines.join('\r\n') + '\r\n';
}
// queryhub-audit-YYYY-MM-DD.csv (local date).
function qhAuditCsvName(date) {
  const d = date instanceof Date ? date : new Date();
  const two = n => String(n).padStart(2, '0');
  return 'queryhub-audit-' + d.getFullYear() + '-' + two(d.getMonth() + 1) + '-' + two(d.getDate()) + '.csv';
}
function qhAuditDownload(rows) {
  const url = URL.createObjectURL(new Blob([qhAuditCsv(rows)], { type: 'text/csv;charset=utf-8' }));
  const a = document.createElement('a');
  a.href = url; a.download = qhAuditCsvName();
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function audTime(iso) { return new Date(iso).toLocaleTimeString('en-GB', { hour12: false, hour: '2-digit', minute: '2-digit', second: '2-digit' }); }
// The day of a row, for a list sorted by another column: it has no day headers.
function audDate(iso) {
  const d = new Date(iso), t = new Date();
  return d.toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: d.getFullYear() === t.getFullYear() ? undefined : '2-digit' });
}

// ---------- The columns (the standard table, 2026-12-02) ----------
// Every filter and every sort runs on the server: the list is paged, so a
// filter over the loaded rows would hide rows that were never loaded. Kind
// shares its state with the Kind chips. Time has no column filter: the range
// buttons are the time filter. Details does not sort: it is a summary.
function qhAuditCols(facetsC, actionFacets) {
  return [
    { key: 'time', label: 'Time', sort: 'date' },
    { key: 'kind', label: 'Kind', filter: 'values', sort: 'text',
      options: QH_AUD_CAT_ORDER.filter(k => (facetsC[k] || 0) > 0).map(k => ({ value: k, label: QH_AUD_CATS[k].label, n: facetsC[k] })) },
    { key: 'action', label: 'Action', filter: 'values', sort: 'text',
      options: (actionFacets || []).map(a => ({ value: a.action, label: a.label, n: a.n })) },
    { key: 'target', label: 'Target', filter: 'text', sort: 'text' },
    { key: 'details', label: 'Details', filter: 'text' },
    { key: 'who', label: 'Who', filter: 'text', sort: 'text' },
    { key: 'request', label: 'Request', filter: 'text', sort: 'number', thClass: 'qh-audreq' },
  ];
}
// The kinds the Kind filter keeps: the typed text matches the kind's name, and
// a picked kind is one of them. Null when the filter is off.
function qhAuditKinds(f) {
  if (!qhTableFilterOn(f)) return null;
  const term = qhFoldText(String(f.text || '').trim());
  const picked = f.picked || [];
  return QH_AUD_CAT_ORDER.filter(k => (!term || qhFoldText(QH_AUD_CATS[k].label).indexOf(term) >= 0)
    && (!picked.length || picked.indexOf(k) >= 0));
}
// The text filters as the API takes them. Empty boxes are left out.
function qhAuditColText(filters) {
  const out = {};
  ['action', 'target', 'details', 'who', 'request'].forEach(k => {
    const v = String((filters[k] && filters[k].text) || '').trim();
    if (v) out[k] = v;
  });
  return out;
}

// The actor, in three shapes. Rendering a person for a machine action states
// something untrue, so the machine kinds are named as what they are rather than
// dressed as a user. The person/system distinction is information here, not
// decoration.
function AudActor({ actor, sm }) {
  if (!actor) return <span className="qh-audunknown">unknown</span>;
  if (actor.kind === 'auto') {
    return <span className="qh-audactor is-auto" title={actor.via ? 'Authorised by: ' + actor.via : 'Approved without anybody looking'}>Auto-approver</span>;
  }
  if (actor.kind === 'job') {
    return <span className="qh-audactor is-job" title="A background job or migration, not a person">{actor.handle}</span>;
  }
  // A person's name, read as a name (`qhPersonName`, qh-data.jsx 2026-09-17).
  // Only this branch: the job branch above is a machine (`dba.marco` is a service
  // handle, not Mert), and the id branch below is an id.
  if (actor.name) return <span className="qh-audactor" title={qhIsHandleName(actor.name) ? actor.name : null}>{qhPersonName(actor.name)}</span>;
  // Bare ids are resolved to names where a name exists, so what is left is a
  // principal nobody ever named. Never blank, never a fabricated name.
  return <span className={'qh-audactor is-id' + (sm ? ' sm' : '')} title="No named account — only a principal id was recorded">{actor.handle}</span>;
}

// ---------- Who the row is about ----------
// The row has room for ONE name, and it used to hold the ACTOR — the admin who
// pressed Approve. Down a run of auto-approvals that is the same three words
// over and over, while the person actually being looked for is the one who
// ASKED: 76% of the rows the default screen shows are bound to a request. So
// the requester is what the row says, falling back to the actor on the rows
// that have no request. Nothing is lost — the actor stays in the rail, and the
// row's own label already separates "Approved" from "Auto approved".
function AudWho({ row, sm }) {
  const rq = row && row.request;
  if (rq) {
    if (rq.requester) return <span className="qh-audactor" title={qhIsHandleName(rq.requester) ? rq.requester : null}>{qhPersonName(rq.requester)}</span>;
    // `requester` is null when no name was recorded (it used to arrive as "—",
    // a string this column could not have fallen back from). The raw principal
    // id is the honest substitute; the dash belongs to the rail, not here.
    if (rq.requesterId) return <span className={'qh-audactor is-id' + (sm ? ' sm' : '')} title="No named account — only a principal id was recorded">{rq.requesterId}</span>;
  }
  return <AudActor actor={row && row.actor} sm={sm} />;
}

// ---------- The detail rail ----------
// Fixed width, sticky, its own scroll. The list never moves when this changes,
// which is the requirement a row that expands in place cannot meet once a
// payload is a paragraph.
function AudDetail({ row, onClose, pushToast }) {
  const [expanded, setExpanded] = useAud({});
  useAudEf(() => { setExpanded({}); }, [row && row.id]);
  if (!row) {
    return (
      <aside className="qh-auddetail is-idle">
        <div className="qh-auddetail-idle">
          <AudIcon.info />
          <div>Pick a row to see its payload — what changed, from what, to what.</div>
        </div>
      </aside>
    );
  }
  const d = row.detail || {};
  const keys = Object.keys(d).filter(k => d[k] !== undefined);
  const copy = (txt, what) => qhCopyText(txt).then(ok => pushToast && pushToast(ok ? what + ' copied.' : 'Could not copy — the browser blocked clipboard access.'));
  return (
    <aside className="qh-auddetail">
      <div className="qh-auddetail-head">
        <div className="qh-auddetail-t">{row.actionLabel || row.action}</div>
        <button className="qh-iconbtn" onClick={onClose} aria-label="Close detail"><AudIcon.x /></button>
      </div>
      <div className="qh-auddetail-body">
        {/* A failure is the first thing the rail says. The error is the text the
            requester saw, so what an auditor reads here is what they were told. */}
        {(row.outcome === 'failed' || (row.request && row.request.status === 'failed')) && (
          <div className="qh-audfail">
            <div className="qh-audfail-h"><span className="qh-audpill is-failed">Failed</span>
              <span>The request stopped with an error.</span></div>
            {((row.request && row.request.error) || d.error)
              ? <pre className="qh-audfail-e">{(row.request && row.request.error) || d.error}</pre>
              : <div className="qh-audhint">No error text was recorded.</div>}
            {((row.request && row.request.error) || d.error) &&
              <button className="qh-linkbtn" onClick={() => copy((row.request && row.request.error) || d.error, 'Error')}>Copy error</button>}
          </div>
        )}
        <div className="qh-audkv">
          <div><dt>When</dt><dd>{new Date(row.time).toLocaleString('en-GB', { hour12: false })}</dd></div>
          <div><dt>Actor</dt><dd><AudActor actor={row.actor} /></dd></div>
          {/* The raw action name is shown deliberately: it is what the category
              is derived FROM, so an auditor questioning a classification can see
              the evidence rather than being told the answer. */}
          <div><dt>Action</dt><dd><code className="qh-audcode">{row.action}</code></dd></div>
          <div><dt>Classified as</dt><dd>{QH_AUD_CATS[row.category].label} · {QH_AUD_EFFECTS[row.effect]}
            {/* Round (b) split the action name on a dot to name the unmapped
                prefix. The names are NOT namespaced — there is no dot — so that
                rendered the whole name as though it were a prefix. It says
                "this action" now, because that is all the trail knows. */}
            {!row.classified && <div className="qh-audhint">Derived from the action name. No pattern claims <code>{row.action}</code> yet, so this row is counted as unclassified rather than filed under something it is not.</div>}</dd></div>
          {/* A machine acted under some authority, and naming it is the honest
              answer to "who approved this" when the answer is "nobody looked". */}
          {row.actor && row.actor.via && <div><dt>Authorised by</dt><dd>{row.actor.via}</dd></div>}
          {row.target && !row.request && <div><dt>Target</dt><dd>{row.target}</dd></div>}
        </div>

        {/* 77% of rows attach to a request — measured, and the reverse of what
            the first brief said. The request block is the COMMON case, so it
            comes before the payload and gets the room; the 23% without one now
            get a sentence, because at this ratio the absence is the surprise and
            an auditor should know it is expected rather than missing data. */}
        {row.request ? (
          <>
            <div className="qh-auddetail-sec">Request #{row.request.id}</div>
            <div className="qh-audkv">
              <div><dt>Requester</dt><dd>{(row.request.requester ? qhPersonName(row.request.requester) : null)
                || (row.request.requesterId
                  ? <code className="qh-audcode">{row.request.requesterId}</code>
                  : <span className="qh-audnull">—</span>)}</dd></div>
              {/* The door the request came through: Slack, Web, IdP or MCP. */}
              {row.request.channel && <div><dt>Channel</dt><dd data-channel={row.request.origin}>{row.request.channel}</dd></div>}
              {row.request.submittedAt && <div><dt>Submitted</dt><dd>{new Date(row.request.submittedAt).toLocaleString('en-GB', { hour12: false })}</dd></div>}
              <div><dt>Target</dt><dd>{row.request.connection}/{row.request.database}</dd></div>
              {row.request.tier && <div><dt>Tier</dt><dd><TierBadge tier={row.request.tier} sm /></dd></div>}
              {row.request.decidedBy && <div><dt>Decided by</dt><dd>{qhPersonName(row.request.decidedBy)}{row.request.decidedAt ? ' · ' + new Date(row.request.decidedAt).toLocaleString('en-GB', { hour12: false }) : ''}</dd></div>}
              {row.request.decisionNote && <div className="is-long"><dt>Decision note</dt><dd>{row.request.decisionNote}</dd></div>}
              {row.request.status && <div><dt>Status</dt><dd>{row.request.status}</dd></div>}
              {row.request.rows != null && <div><dt>Rows</dt><dd>{audNum(row.request.rows)}</dd></div>}
              {row.request.durationMs != null && <div><dt>Duration</dt><dd>{qhDurMs(row.request.durationMs)}</dd></div>}
            </div>
            {row.request.sql && (
              <div className="qh-audsql">
                <div className="qh-audsql-h">SQL<button className="qh-linkbtn" onClick={() => copy(row.request.sql, 'Query')}>Copy</button></div>
                <pre>{row.request.sql}</pre>
              </div>
            )}
          </>
        ) : <div className="qh-audnoreq">No request behind this one — an administrative action.</div>}

        <div className="qh-auddetail-sec">Payload
          <button className="qh-linkbtn" onClick={() => copy(JSON.stringify(d, null, 2), 'Payload')}>Copy JSON</button></div>
        {keys.length === 0
          ? <div className="qh-audhint">No payload was recorded for this row.</div>
          : <div className="qh-audkv is-payload">
            {keys.map(k => {
              const v = d[k];
              const str = typeof v === 'string';
              const long = str && v.length > 90;
              // Measured: the average payload is 60 characters, 25 rows exceed
              // 400, and the longest in the table is 9,882 — in the slice the
              // include control can expose. So a long value is clamped with its
              // own size stated: ten kilobytes of JSON must not become ten
              // kilobytes of scrolling before the next field.
              const huge = str && v.length > 600;
              const open = expanded[k];
              return <div key={k} className={long ? 'is-long' : ''}>
                <dt>{k}</dt>
                <dd>{v === null ? <span className="qh-audnull">null</span>
                  : typeof v === 'boolean' ? String(v)
                    : Array.isArray(v) ? (v.length ? v.join(', ') : <span className="qh-audnull">none</span>)
                      : typeof v === 'object' ? <code className="qh-audcode">{JSON.stringify(v)}</code>
                        : huge && !open
                          ? <>{v.slice(0, 600)}…<button className="qh-linkbtn qh-audexp" onClick={() => setExpanded(x => ({ ...x, [k]: true }))}>Show all {audNum(v.length)} characters</button></>
                          : String(v)}</dd>
              </div>;
            })}
          </div>}
        {/* Nothing in the product removes an audit row, so the screen says so
            rather than offering an action that does not exist. */}
        <div className="qh-audimmutable">Audit rows are never edited or deleted.</div>
      </div>
    </aside>
  );
}

// ---------- The insight callout (2026-10-24) ----------
// One calm line per insight, above the filters. It is a bonus: while it loads, when
// the call fails and when the list is empty it renders null, so it never pushes the
// list down and never shows an error.
function audInsightLine(i, days) {
  const what = i.tier === 'RW' ? 'write queries' : (i.tier || 'RO') + ' queries';
  return 'One rule produced ' + i.percent + '% of the ' + what + ' that QueryHub approved by itself in the last '
    + days + ' days: ' + i.ruleLabel + ', ' + i.count + ' of ' + i.total + '.';
}
function AuditInsight() {
  const [data, setData] = useAud(null);
  useAudEf(() => {
    let live = true;
    try {
      Promise.resolve(window.qhApi.adminAuditInsight())
        .then(r => { if (live) setData(r); })
        .catch(() => {});
    } catch (e) { /* a bonus, never an error */ }
    return () => { live = false; };
  }, []);
  const list = data && Array.isArray(data.insights) ? data.insights : [];
  if (!list.length) return null;
  const days = data.windowDays || 30;
  return (
    <div className="qh-audinsight" role="note">
      <div className="qh-audinsight-lines">
        {list.map((i, n) => <div key={(i.ruleId || '') + ':' + n} className="qh-audinsight-line">{audInsightLine(i, days)}</div>)}
      </div>
      <button className="qh-btn qh-btn-ghost qh-btn-sm" onClick={() => { window.location.hash = '#admin/auto'; }}>Review rule</button>
    </div>
  );
}

// ---------- The view ----------
function AuditView({ st }) {
  const [q, setQ] = useAud('');
  const [term, setTerm] = useAud('');
  const [effs, setEffs] = useAud([]);
  const [acts, setActs] = useAud([]);
  const [outs, setOuts] = useAud([]);
  const [include, setInclude] = useAud([]);
  const [days, setDays] = useAud(0);              // 0 = everything on the trail
  const [res, setRes] = useAud(null);
  const [rows, setRows] = useAud([]);
  const [busy, setBusy] = useAud(true);
  const [sel, setSel] = useAud(null);
  const [err, setErr] = useAud(false);
  const reqRef = useAudRef(0);
  // The table. The column list needs the counts of the last answer, so the
  // hook is built first and gets the columns again on every render.
  const facetsC0 = (res && res.facets.categories) || {};
  const t = useQhTable(qhAuditCols(facetsC0, res && res.facets.actions), { server: true, defaultSort: { key: 'time', dir: 'desc' } });
  const kindF = t.filters.kind;
  const cats = (kindF && kindF.picked) || [];
  const setCats = (v) => t.setPicked('kind', v);
  const kinds = qhAuditKinds(kindF);
  const kindNone = !!kinds && kinds.length === 0;
  const actsPicked = (t.filters.action && t.filters.action.picked) || [];
  // The text boxes wait for typing to stop, as the search does. A pick or a
  // sort applies at once.
  const colNow = JSON.stringify(qhAuditColText(t.filters));
  const [colText, setColText] = useAud('{}');
  useAudEf(() => { const h = setTimeout(() => setColText(colNow), 260); return () => clearTimeout(h); }, [colNow]);
  const colOn = colText !== '{}';
  const sortKey = (t.sort && t.sort.key) || 'time';
  const sortDir = (t.sort && t.sort.dir) || 'desc';

  // The search is server-side over the whole table (actor, requester, target,
  // database, action, SQL and payload), so it is debounced and it OWNS the
  // result set — the chips filter what the server returned, they do not run a
  // second, different search on a page.
  useAudEf(() => { const h = setTimeout(() => setTerm(q.trim()), 260); return () => clearTimeout(h); }, [q]);

  const params = () => ({
    q: term || undefined,
    categories: kinds && kinds.length ? kinds : undefined,
    cols: colOn ? JSON.parse(colText) : undefined,
    actions: actsPicked.length ? actsPicked : undefined,
    sort: sortKey === 'time' && sortDir === 'desc' ? undefined : sortKey,
    dir: sortKey === 'time' && sortDir === 'desc' ? undefined : sortDir,
    effects: effs.length ? effs : undefined,
    actorKinds: acts.length ? acts : undefined,
    outcomes: outs.length ? outs : undefined,
    from: days ? new Date(Date.now() - days * 86400000).toISOString() : undefined,
    include: include.length ? include : undefined,
    limit: 60,
  });

  useAudEf(() => {
    const id = ++reqRef.current;
    // A Kind text that names no kind keeps no row. The server has no word for
    // "no kind", so the screen says it without a call.
    if (kindNone) { setRows([]); setBusy(false); setErr(false); return; }
    setBusy(true); setErr(false);
    window.qhApi.adminAuditSearch(params())
      .then(r => { if (id !== reqRef.current) return; setRes(r); setRows(r.rows || []); setBusy(false); })
      .catch(() => { if (id !== reqRef.current) return; setErr(true); setBusy(false); });
  }, [term, (kinds || []).join(','), kindNone, effs.join(','), acts.join(','), outs.join(','), days, include.join(','),
      colText, actsPicked.join(','), sortKey, sortDir]);

  const hasMore = !!res && !kindNone && (res.cursor != null || res.nextOffset != null);
  const more = () => {
    if (!hasMore || busy) return;
    const id = reqRef.current;
    setBusy(true);
    window.qhApi.adminAuditSearch({ ...params(), ...(res.nextOffset != null ? { offset: res.nextOffset } : { cursor: res.cursor }) })
      .then(r => { if (id !== reqRef.current) return; setRes(r); setRows(x => x.concat(r.rows || [])); setBusy(false); })
      .catch(() => setBusy(false));
  };

  // Up and Down walk the list and open each row in the rail, Escape closes it.
  // Reading an audit trail is mostly "next, next, next" and a mouse is slow at it.
  const listRef = useAudRef(null);
  // The day headers stick under the header block, at --aud-head-h. The height
  // of the block changes with the theme (58px or 64px). So the
  // list measures it, and the CSS value is only the start value.
  const headRef = useAudRef(null);
  useAudEf(() => {
    const head = headRef.current, list = listRef.current;
    if (!head || !list) return undefined;
    const put = () => {
      const h = Math.round(head.getBoundingClientRect().height);
      if (h > 0) list.style.setProperty('--aud-head-h', h + 'px');   // 0 = not laid out yet
    };
    put();
    if (typeof ResizeObserver === 'undefined') return undefined;
    const ro = new ResizeObserver(put);
    ro.observe(head);
    return () => ro.disconnect();
  }, []);
  const onListKey = (e) => {
    if (e.key === 'Escape' && sel) { setSel(null); return; }
    if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return;
    const nodes = listRef.current ? Array.from(listRef.current.querySelectorAll('.qh-audrow')) : [];
    const at = nodes.indexOf(document.activeElement);
    if (at < 0) return;
    const next = nodes[at + (e.key === 'ArrowDown' ? 1 : -1)];
    if (!next) return;
    e.preventDefault();
    next.focus();
    const hit = rows.find(r => String(r.id) === next.dataset.id);
    if (hit) setSel(hit);
  };
  const toggle = (arr, set, v) => set(arr.includes(v) ? arr.filter(x => x !== v) : arr.concat([v]));
  const filtered = !!kinds || effs.length > 0 || acts.length > 0 || outs.length > 0 || actsPicked.length > 0;
  const facetsC = (res && res.facets.categories) || {};
  const facetsE = (res && res.facets.effects) || {};
  const facetsA = (res && res.facets.actorKinds) || {};
  const facetsO = (res && res.facets.outcomes) || {};
  const excl = (res && res.exclusions) || [];
  const hiddenNow = excl.filter(x => !x.included);
  const clearAll = () => { t.clear(); setColText('{}'); setEffs([]); setActs([]); setOuts([]); setQ(''); setTerm(''); setDays(0); };
  // Computed from the facets rather than hardcoded to the auto-approver: if the
  // shape of the fleet changes and jobs become the majority, the sentence
  // follows the data instead of asserting last quarter's fact.
  const machineShare = (() => {
    if (!res || !res.matched) return null;
    const top = ['auto', 'job'].map(k => ({ kind: k, rows: facetsA[k] || 0 })).sort((a, b) => b.rows - a.rows)[0];
    if (!top || top.rows / res.matched < 0.5) return null;
    return { ...top, pct: Math.round(top.rows / res.matched * 100) };
  })();

  // Day headers give the list a spine. Most sessions are somebody looking for
  // one event, and "which day am I in" is the orientation a flat 8,000-row list
  // never provides.
  const byTime = sortKey === 'time';
  const grouped = [];
  // Deliberately NOT counted per day: the number would be "how many of this day
  // I have loaded so far", which is not a fact about the day. The scope line
  // owns the counting, and a half-true number is what this round removes.
  rows.forEach(r => {
    const k = byTime ? audDayKey(r.time) : 'all';
    if (!grouped.length || grouped[grouped.length - 1].k !== k) grouped.push({ k, label: byTime ? audDayLabel(r.time) : null, rows: [] });
    grouped[grouped.length - 1].rows.push(r);
  });

  return (
    <div className="qh-apad qh-audwrap">
      <div className="qh-aview-head">
        <div><div className="qh-aview-title">Audit log</div>
          <div className="qh-aview-sub">Every run, request, decision, grant and setting change. Kept for at least two years. Nobody can edit it.</div></div>
        <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
          <button className="qh-btn qh-btn-ghost qh-btn-sm qh-audcsv" disabled={!rows.length}
                  title="Downloads the rows on screen, with your filters."
                  onClick={() => qhAuditDownload(rows)}>Export CSV</button>
          <div className="qh-seg qh-seg-sm qh-audrange" role="group" aria-label="Time range">
            {[[0, 'All time'], [7, '7 days'], [30, '30 days'], [90, '90 days']].map(([v, l]) => (
              <button key={v} className={'qh-seg-opt' + (days === v ? ' is-active' : '')} onClick={() => setDays(v)}>{l}</button>
            ))}
          </div>
        </div>
      </div>

      <AuditInsight />

      {/* Search first and full width. It reaches the whole table server-side and
          is the main way people find things, so it is sized like the primary
          control rather than tucked beside the chips. */}
      <div className="qh-audsearch">
        <AudIcon.search />
        <input className="qh-audsearch-in" value={q} onChange={e => setQ(e.target.value)}
               placeholder="Search by person, server, database, action or SQL" />
        {q && <button className="qh-iconbtn" onMouseDown={e => { e.preventDefault(); setQ(''); }} aria-label="Clear search"><AudIcon.x /></button>}
      </div>

      <div className="qh-audfilters">
        <div className="qh-audfrow">
          <span className="qh-audfl">Kind</span>
          <div className="qh-chips">
            {QH_AUD_CAT_ORDER.map(k => {
              // A kind that IS an excluded slice reads "excluded" and clicking
              // it includes the slice. Showing "Usage 0" beside an exclusion
              // saying "+1,224" is two true numbers that read as a
              // contradiction, and it leaves the chip doing nothing.
              const slice = excl.find(x => x.category === k && !x.included);
              if (slice) return (
                <button key={k} title={slice.sub + ' — excluded by default'} className="qh-chip is-excluded"
                        onClick={() => { setInclude(v => v.concat([slice.id])); setSel(null); }}>
                  {QH_AUD_CATS[k].label}<span className="qh-chipn">excluded</span>
                </button>
              );
              return (
                <button key={k} title={QH_AUD_CATS[k].hint}
                        className={'qh-chip' + (cats.includes(k) ? ' is-active' : '') + (k === 'unclassified' ? ' is-unclassified' : '')}
                        onClick={() => toggle(cats, setCats, k)}>
                  {QH_AUD_CATS[k].label}
                  {/* Every chip carries the count it would show. A filter whose
                      size you can only learn by clicking it is how the old Scopes
                      bucket stayed unexamined for months. */}
                  <span className="qh-chipn">{audNum(facetsC[k] || 0)}</span>
                </button>
              );
            })}
          </div>
        </div>
        {/* One row for the three small dimensions instead of one row each: they
            wrap as groups, so a narrow screen never splits a label from its chips.
            Result comes first because "what went wrong" is the question people
            arrive with after the search box. */}
        <div className="qh-audfrow is-groups">
          <div className="qh-audfgroup">
            <span className="qh-audfl">Result</span>
            <div className="qh-chips">
              {QH_AUD_OUTCOME_ORDER.map(k => (
                <button key={k} title={QH_AUD_OUTCOMES[k].hint}
                        className={'qh-chip is-fail' + (outs.includes(k) ? ' is-active' : '')}
                        aria-pressed={outs.includes(k)}
                        onClick={() => toggle(outs, setOuts, k)}>
                  {QH_AUD_OUTCOMES[k].label}<span className="qh-chipn">{audNum(facetsO[k] || 0)}</span>
                </button>
              ))}
            </div>
          </div>
          {/* Actor is the third dimension, and on this trail it is the one that
              turns the biggest kind into the two questions people actually ask. */}
          <div className="qh-audfgroup">
            <span className="qh-audfl">Who</span>
            <div className="qh-chips">
              {QH_AUD_ACTOR_ORDER.filter(k => (facetsA[k] || 0) > 0 || acts.includes(k)).map(k => (
                <button key={k} title={QH_AUD_ACTORS[k].hint}
                        className={'qh-chip' + (acts.includes(k) ? ' is-active' : '') + (k !== 'person' ? ' is-machine' : '')}
                        onClick={() => toggle(acts, setActs, k)}>
                  {QH_AUD_ACTORS[k].label}<span className="qh-chipn">{audNum(facetsA[k] || 0)}</span>
                </button>
              ))}
            </div>
          </div>
          {/* The label is dropped with the chips: an "Effect" heading over nothing
              reads as a control that failed to load. */}
          {QH_AUD_EFFECT_ORDER.some(k => (facetsE[k] || 0) > 0 || effs.includes(k)) && (
            <div className="qh-audfgroup">
              <span className="qh-audfl">Effect</span>
              <div className="qh-chips">
                {QH_AUD_EFFECT_ORDER.filter(k => (facetsE[k] || 0) > 0 || effs.includes(k)).map(k => (
                  <button key={k} className={'qh-chip' + (effs.includes(k) ? ' is-active' : '')} onClick={() => toggle(effs, setEffs, k)}>
                    {QH_AUD_EFFECTS[k]}<span className="qh-chipn">{audNum(facetsE[k] || 0)}</span>
                  </button>
                ))}
              </div>
            </div>
          )}
        </div>
      </div>

      {/* THE SCOPE LINE. Every number carries its denominator, so "this is
          everything" and "this is a slice" can be told apart at a glance —
          which is exactly what the screen could not do before. */}
      {res && (
        <div className="qh-audscope">
          <div className="qh-audscope-l">
            <span className="qh-audscope-n">{audNum(kindNone ? 0 : res.matched)}</span>
            <span>
              {filtered || term || colOn
                ? <>of <b>{audNum(res.total)}</b> rows{term && <> matching “{term}”</>}{colOn && <> that pass the column filters</>}{filtered && <> in the selected slice</>}</>
                : hiddenNow.length
                  ? <>of <b>{audNum(res.grandTotal)}</b> rows</>
                  : <>rows — everything the trail holds</>}
              {' · '}{res.actionTypes.total} action types
              {res.actionTypes.unclassified > 0 && <>, <b>{res.actionTypes.unclassified}</b> of them with no category yet</>}
            </span>
            {(filtered || term || days || colOn) ? <button className="qh-linkbtn" onClick={clearAll}>Clear</button> : null}
          </div>
          {/* The declared exclusions, as a LIST rather than a sentence each: a
              third one will arrive, and the line has to stay honest without
              growing a paragraph. Each states what INCLUDING it would add —
              lifecycle is 2.1× the visible trail, so "show everything" triples
              the list and must not read as a few more rows. */}
          {excl.length > 0 && (
            <div className="qh-audexcl">
              <span className="qh-audexcl-l">{hiddenNow.length ? 'Excluded' : 'Nothing excluded'}</span>
              {excl.map(x => (
                <button key={x.id} title={x.sub}
                        className={'qh-audexcl-b' + (x.included ? ' is-on' : '')}
                        onClick={() => { setInclude(v => v.includes(x.id) ? v.filter(y => y !== x.id) : v.concat([x.id])); setSel(null); }}>
                  {x.label}<span className="qh-audexcl-n">{x.included ? 'shown' : '+' + audNum(x.rows)}</span>
                </button>
              ))}
            </div>
          )}
        </div>
      )}

      {/* THE DEFAULT STATE'S OWN BIGGEST FACT, said rather than hidden.
          The auto-approver is 66% of what an auditor sees on opening — not 66%
          of Requests, 66% of everything. CODE asked whether it should become a
          third declared exclusion; it should not. The two existing exclusions
          share a property this does not: NEITHER IS AN EXERCISE OF AUTHORITY.
          Lifecycle is the same event shown request by request elsewhere, and
          usage changed nobody's access. An auto-approval granted somebody
          production data because a rule said yes, and hiding authorisation by
          default is the exact silence this rebuild was about. If the criterion
          became "high-volume and boring", next quarter one DBA's approvals
          qualify too.
          Volume is not a reason to hide an authorisation event. It is a reason
          to state it and make the split one click — which also turns the
          monotonous default list into the most useful sentence on the screen. */}
      {res && !filtered && !term && !colOn && machineShare && (
        <div className="qh-audfinding">
          <span><b>{machineShare.pct}%</b> of this — {audNum(machineShare.rows)} rows — {machineShare.kind === 'auto'
            ? <>was approved by the <b>auto-approver</b>, with nobody looking.</>
            : <>was written by a <b>background job</b>, not a person.</>}</span>
          <button className="qh-linkbtn" onClick={() => setActs([machineShare.kind])}>See just those</button>
          <button className="qh-linkbtn" onClick={() => setActs(['person'])}>See what a person did</button>
        </div>
      )}

      <div className="qh-audsplit">
        <div className="qh-audlist" ref={listRef} onKeyDown={onListKey}>
          {/* The standard table header (2026-12-02): labels that sort, then the
              column filters. One sticky block, so the day headers stick under it. */}
          <div className="qh-audthead" ref={headRef}>
            <QhTableHead t={t} rows={rows} grid headClass="qh-audhead" filterClass="qh-audfilt" />
          </div>
          {err && <div className="qh-aempty"><div>Could not load the trail.</div><button className="qh-btn qh-btn-sm" onClick={() => setDays(d => d)}>Retry</button></div>}
          {/* A search that matches nothing and a filter that matches nothing are
              different situations with different fixes, so they are different
              messages with different buttons. The old screen said "No matching
              entries" to both. */}
          {!err && !busy && rows.length === 0 && term && (
            <div className="qh-aempty">
              <div>Nothing in the trail matches “{term}”.</div>
              <div className="qh-audhint">Searched actor, requester, target, database, action name, SQL and payload across all {audNum(res ? res.total : 0)} rows{days ? ' in the selected range' : ''}.</div>
              <button className="qh-btn qh-btn-sm" onClick={() => { setQ(''); setTerm(''); }}>Clear the search</button>
            </div>
          )}
          {!err && !busy && rows.length === 0 && !term && (colOn || kindNone || actsPicked.length > 0) && (
            <div className="qh-aempty">
              <div>No rows pass the column filters{days ? ' in the last ' + days + ' days' : ''}.</div>
              <div className="qh-audhint">The filters read every row on the server, not only the rows on the screen.</div>
              <button className="qh-btn qh-btn-sm" onClick={() => { t.clear(); setColText('{}'); }}>Clear the column filters</button>
            </div>
          )}
          {!err && !busy && rows.length === 0 && !term && !(colOn || kindNone || actsPicked.length > 0) && (
            <div className="qh-aempty">
              {/* For failures, zero is the good answer, so it is said that way. */}
              <div>{outs.includes('failed') ? 'No failed requests' : 'No rows of this kind'}{days ? ' in the last ' + days + ' days' : ''}.</div>
              <div className="qh-audhint">The trail holds {audNum(res ? res.total : 0)} rows in total — the filter, not the data, is what is empty here.</div>
              <button className="qh-btn qh-btn-sm" onClick={clearAll}>Clear the filter</button>
            </div>
          )}
          {grouped.map(g => (
            <div key={g.k} className="qh-audday">
              {g.label && <div className="qh-audday-h">{g.label}</div>}
              {g.rows.map(r => (
                <button key={r.id} data-id={r.id}
                        aria-current={sel && sel.id === r.id ? 'true' : undefined}
                        className={'qh-audrow' + (sel && sel.id === r.id ? ' is-sel' : '') + (r.outcome === 'failed' ? ' is-failed' : '')}
                        onClick={() => setSel(r)}>
                  <span className="qh-audtime">{audTime(r.time)}{!byTime && <span className="qh-auddate">{audDate(r.time)}</span>}</span>
                  <span className={'qh-audcat is-' + r.category} title={QH_AUD_CATS[r.category].hint}>{QH_AUD_CATS[r.category].label}</span>
                  <span className="qh-audlabel">
                    {r.actionLabel || r.action}
                    {/* Text, never colour alone: the pill says Failed. */}
                    {r.outcome === 'failed' && !/fail/i.test(r.actionLabel || r.action) && <span className="qh-audpill is-failed">Failed</span>}
                    {/* Text, never colour alone: the pill names the door (Slack, Web, IdP, MCP). */}
                    {r.request && r.request.channel && <span className="qh-audpill is-chan" title={'This request came in through ' + r.request.channel}>{r.request.channel}</span>}
                  </span>
                  {/* A request row names where it ran, as the rail does. The
                      requester is already in Who, so repeating it here only
                      pushed the part that matters off the edge. */}
                  <span className="qh-audtgt" title={r.target || null}>{r.request && r.request.connection && r.request.connection !== '—'
                    ? r.request.connection + (r.request.database && r.request.database !== '—' ? '/' + r.request.database : '')
                    : (r.target || '')}</span>
                  {(() => {
                    const sm = audSummary(r);
                    return <span className={'qh-audsum' + (sm ? ' is-' + sm.kind : '')} title={sm ? sm.text : null}>{sm ? sm.text : ''}</span>;
                  })()}
                  <span className="qh-audby"><AudWho row={r} sm /></span>
                  {/* Request-bound fields appear only on rows that have them —
                      77% do. No dashes on the other 23%: an administrative row
                      has no request, and printing "—" says nothing. */}
                  <span className="qh-audreq">{r.request ? '#' + r.request.id : ''}</span>
                </button>
              ))}
            </div>
          ))}
          {busy && <div className="qh-audbusy">Loading…</div>}
          {!busy && hasMore && (
            <button className="qh-btn qh-btn-sm qh-audmore" onClick={more}>Load more · {audNum(res.matched - rows.length)} left</button>
          )}
          {!busy && res && !hasMore && rows.length > 0 && (
            <div className="qh-audend">End of the trail for this filter — all {audNum(rows.length)} rows shown.</div>
          )}
        </div>
        <AudDetail row={sel} onClose={() => setSel(null)} pushToast={st.pushToast} />
      </div>
    </div>
  );
}

Object.assign(window, { qhAuditCsv, qhAuditCsvName, qhAuditDownload, AuditView, AudDetail, AuditInsight, audInsightLine, qhAuditCols, qhAuditKinds, qhAuditColText, QH_AUD_CATS, QH_AUD_EFFECTS, QH_AUD_ACTORS, QH_AUD_OUTCOMES });
