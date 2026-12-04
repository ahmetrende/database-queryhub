// QueryHub Admin — People sync (2026-12-01). Super-admin only.
//
// A daily job keeps the pod teams in step with the People directory
// (people_sync.py on the server). This screen shows the state of the job,
// pauses or resumes it, runs a dry run against the live People API, and
// decides the removal list that waits for a super-admin. It never applies a
// plan. Only the daily job writes team changes.
const { useState: usePsync } = React;

// A daily job that has not run for this many hours is late.
const QH_PSYNC_STALE_H = 26;

// True when the job has no run on record, or the last run is older than the limit.
function qhPsyncStale(lastRun, now) {
  const at = Date.parse((lastRun && lastRun.at) || '');
  if (!isFinite(at)) return true;
  const t = typeof now === 'number' ? now : Date.now();
  return t - at > QH_PSYNC_STALE_H * 3600000;
}

function qhPsyncN(n, one, many) {
  const v = Number(n) || 0;
  return v + ' ' + (v === 1 ? one : (many || one + 's'));
}

// One line for the last run: what it found and what it changed.
function qhPsyncRunLine(run) {
  if (!run) return 'No run on record.';
  const changed = [];
  if (run.teamsAdded) changed.push(qhPsyncN(run.teamsAdded, 'new team'));
  if (run.membersAdded) changed.push(qhPsyncN(run.membersAdded, 'member') + ' added');
  if (run.leadChanges) changed.push(qhPsyncN(run.leadChanges, 'lead change'));
  if (run.removalsWaiting) changed.push(qhPsyncN(run.removalsWaiting, 'removal') + ' held');
  const found = (run.pods != null ? qhPsyncN(run.pods, 'pod') + ', ' : '')
    + (run.people != null ? qhPsyncN(run.people, 'person', 'people') + ' in People. ' : '');
  return found + (changed.length ? changed.join(', ') + '.' : 'No change.');
}

// One sentence for a dry run.
function qhPsyncDrySummary(d) {
  if (!d) return '';
  if ((d.refused || []).length) return 'The run would stop. It does not trust this pull and writes nothing.';
  const parts = [];
  if ((d.newTeams || []).length) parts.push('create ' + qhPsyncN(d.newTeams.length, 'team'));
  if ((d.adds || []).length) parts.push('add ' + qhPsyncN(d.adds.length, 'member'));
  if ((d.leads || []).length) parts.push('change ' + qhPsyncN(d.leads.length, 'lead flag'));
  if ((d.removals || []).length) parts.push('hold ' + qhPsyncN(d.removals.length, 'removal') + ' for approval');
  const leavers = ((d.slack && d.slack.deleted) || []).length;
  if (leavers && !d.disableRefused) parts.push('disable ' + qhPsyncN(leavers, 'person', 'people'));
  if (!parts.length) return 'The daily run would change nothing.';
  return 'The daily run would ' + parts.join(', ') + '.';
}

// The sentence of a history row. The details are the audit row's details.
function qhPsyncEventText(row) {
  const d = (row && row.details) || {};
  switch (row && row.action) {
    case 'people_sync_run': {
      const parts = [];
      if (d.teams_added) parts.push(qhPsyncN(d.teams_added, 'new team'));
      if (d.members_added) parts.push(qhPsyncN(d.members_added, 'member') + ' added');
      if (d.lead_changes) parts.push(qhPsyncN(d.lead_changes, 'lead change'));
      if (d.removals_waiting) parts.push(qhPsyncN(d.removals_waiting, 'removal') + ' held');
      return 'Daily run: ' + (parts.length ? parts.join(', ') + '.' : 'no change.');
    }
    case 'people_sync_skipped': return 'Daily run skipped. The sync is paused.';
    case 'people_sync_enabled_set': return d.to === 'off' ? 'Paused the daily sync.' : 'Resumed the daily sync.';
    case 'people_sync_dry_run':
      return d.refused ? 'Dry run: the pull was refused.'
        : 'Dry run: ' + qhPsyncN(d.adds, 'add') + ', ' + qhPsyncN(d.removals, 'removal') + ', ' + qhPsyncN(d.leavers, 'leaver') + '.';
    case 'people_sync_user_disabled': return 'Disabled ' + (d.person || 'a person') + '. The Slack account is deleted.';
    case 'people_sync_leavers_disabled': return 'Disabled people whose Slack account is deleted.';
    case 'people_sync_removals_held': return qhPsyncN(d.removals, 'removal') + ' held for approval.';
    case 'people_sync_hold_approved': return 'Approved the removals: ' + (d.applied != null ? d.applied : 0) + ' of ' + (d.removals || 0) + ' removed.';
    case 'people_sync_hold_rejected': return 'Rejected ' + qhPsyncN(d.removals, 'removal') + '.';
    default: return (row && row.action) || '';
  }
}

// The daily job writes its rows as `people_sync`. A person keeps their name.
function qhPsyncActor(actor) {
  if (!actor || actor === 'people_sync') return 'Daily job';
  return typeof qhPersonName === 'function' ? qhPersonName(actor) : actor;
}

function qhPsyncWhen(iso) {
  const t = Date.parse(iso || '');
  if (!isFinite(t)) return '';
  return new Date(t).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
}

function qhPsyncErrorText(e, fallback) {
  if (e && e.status === 403) return 'Only a super-admin can use the People sync.';
  return (e && e.message) || fallback;
}

function QhPsyncList({ title, items, render }) {
  if (!items || !items.length) return null;
  return (
    <div className="qh-psync-list">
      <div className="qh-psync-list-h">{title} <span className="qh-psync-n">{items.length}</span></div>
      <ul>{items.map((x, i) => <li key={i}>{render(x)}</li>)}</ul>
    </div>
  );
}

function QhPsyncLead() {
  return <span className="qh-psync-chip">Lead</span>;
}

// The columns of the three lists (the standard table, 2026-12-02).
function qhPsyncUnresCols() {
  return [
    { key: 'pod', label: 'Pod', filter: 'values', sort: 'text', value: u => u.pod },
    { key: 'name', label: 'Name', filter: 'text', sort: 'text', value: u => u.name },
    { key: 'email', label: 'Email', filter: 'text', sort: 'text', value: u => u.email },
    { key: 'why', label: 'Why', filter: 'text', sort: 'text', value: u => u.why },
  ];
}
function qhPsyncHoldCols() {
  return [
    { key: 'person', label: 'Person', filter: 'text', sort: 'text', value: r => qhPersonName(r.person) },
    { key: 'team', label: 'Leaves', filter: 'values', sort: 'text', value: r => r.team },
    { key: 'moveTo', label: 'Now in', filter: 'values', sort: 'text',
      value: r => (r.moveTo || []).join(', '), text: r => r.moveTo || [] },
  ];
}
function qhPsyncHistCols() {
  return [
    { key: 'when', label: 'When', sort: 'date', value: h => h.at || null },
    { key: 'event', label: 'Event', filter: 'text', sort: 'text', value: h => qhPsyncEventText(h) },
    { key: 'by', label: 'By', filter: 'values', sort: 'text', value: h => qhPsyncActor(h.actor) },
  ];
}

// Each table is its own component, so its hook runs on every render and never
// sits behind a condition or an early return.
function QhPsyncUnresTable({ rows }) {
  const t = useQhTable(qhPsyncUnresCols());
  const view = t.apply(rows);
  return (
    <>
      <QhTableNote t={t} shown={view.length} total={rows.length} noun="people" />
      <div className="qh-tablewrap"><table className="qh-atable">
        <QhTableHead t={t} rows={rows} />
        <tbody>{view.length === 0 && <QhTableNoMatch t={t} colSpan={t.cols.length} />}{view.map((u, i) => (
          <tr key={i}><td>{u.pod}</td><td>{u.name}</td><td className="qh-mono">{u.email || '—'}</td><td>{u.why}</td></tr>
        ))}</tbody>
      </table></div>
    </>
  );
}

function QhPsyncHoldTable({ removals }) {
  const t = useQhTable(qhPsyncHoldCols());
  const view = t.apply(removals);
  return (
    <>
      <QhTableNote t={t} shown={view.length} total={removals.length} noun="removals" />
      <div className="qh-tablewrap"><table className="qh-atable qh-psync-holdt">
        <QhTableHead t={t} rows={removals} />
        <tbody>{view.length === 0 && <QhTableNoMatch t={t} colSpan={t.cols.length} />}{view.map((r, i) => (
          <tr key={i} data-removal={r.teamId + ':' + r.personId}>
            <td>{qhPersonName(r.person)}{r.wasLead && <QhPsyncLead />}</td>
            <td>{r.team}</td>
            <td>{(r.moveTo || []).length ? r.moveTo.join(', ') : <span className="qh-psync-muted">No other pod</span>}</td>
          </tr>
        ))}</tbody>
      </table></div>
    </>
  );
}

function QhPsyncHistTable({ rows }) {
  const t = useQhTable(qhPsyncHistCols());
  const view = t.apply(rows);
  return (
    <>
      <QhTableNote t={t} shown={view.length} total={rows.length} noun="events" />
      <div className="qh-tablewrap"><table className="qh-atable qh-psync-hist">
        <QhTableHead t={t} rows={rows} />
        <tbody>{view.length === 0 && <QhTableNoMatch t={t} colSpan={t.cols.length} />}{view.map(h => (
          <tr key={h.id} data-action={h.action}>
            <td className="qh-psync-when" title={h.at}>{qhPsyncWhen(h.at)}</td>
            <td>{qhPsyncEventText(h)}</td>
            <td className="qh-psync-by">{qhPsyncActor(h.actor)}</td>
          </tr>
        ))}</tbody>
      </table></div>
    </>
  );
}

function QhPsyncDry({ d }) {
  const slack = d.slack || {};
  const deleted = slack.deleted || [];
  return (
    <div className="qh-psync-dry" data-dry-at={d.at || ''}>
      {(d.refused || []).length > 0 && (
        <div className="qh-psync-warn" role="alert">{d.refused.map((x, i) => <div key={i}>{x}</div>)}</div>
      )}
      <div className="qh-psync-sum">{qhPsyncDrySummary(d)}</div>
      <div className="qh-psync-at">
        {qhPsyncN(d.pods, 'pod') + ', ' + qhPsyncN(d.people, 'person', 'people') + ' in People'}
        {d.at ? ' · read at ' + new Date(Date.parse(d.at)).toLocaleTimeString() : ''}
        {d.enabled === false ? ' · the daily sync is paused, so the next run applies none of this' : ''}
      </div>
      <QhPsyncList title="New teams" items={d.newTeams} render={t => t.name} />
      <QhPsyncList title="Renamed teams" items={d.renames} render={r => r.old + ' is now ' + r.new} />
      <QhPsyncList title="Members added" items={d.adds} render={a => <>{a.person} to {a.team}{a.lead && <QhPsyncLead />}</>} />
      <QhPsyncList title="Lead changes" items={d.leads} render={a => a.person + (a.lead ? ' becomes lead of ' : ' is no longer lead of ') + a.team} />
      <QhPsyncList title="Removals that wait for approval" items={d.removals}
        render={r => <>{r.person} leaves {r.team}{r.wasLead && <QhPsyncLead />}{(r.moveTo || []).length > 0 && <span className="qh-psync-muted"> · now in {r.moveTo.join(', ')}</span>}</>} />
      {slack.checked ? (
        <div className={'qh-psync-slack' + (d.disableRefused ? ' is-warn' : '')}>
          {'Slack: ' + qhPsyncN(slack.asked, 'enabled person', 'enabled people') + ' checked. '}
          {deleted.length ? qhPsyncN(deleted.length, 'deleted account') + ': ' + deleted.join(', ') + '. ' : 'No deleted account. '}
          {slack.unknown ? qhPsyncN(slack.unknown, 'person', 'people') + ' got no answer and stay as they are. ' : ''}
          {d.disableRefused ? 'That is more than the limit of ' + d.maxDisable + ', so the run disables nobody and names them in the report.' : ''}
        </div>
      ) : (
        <div className="qh-psync-slack qh-psync-muted">Slack is not set for the web service. The leaver check did not run.</div>
      )}
      {(d.notes || []).length > 0 && <div className="qh-psync-notes">{d.notes.map((n, i) => <div key={i}>{n}</div>)}</div>}
      {(d.unresolved || []).length > 0 && (
        <details className="qh-psync-unres">
          <summary>{qhPsyncN(d.unresolved.length, 'People member') + ' with no QueryHub account. QueryHub creates no account for them.'}</summary>
          <QhPsyncUnresTable rows={d.unresolved} />
        </details>
      )}
    </div>
  );
}

// `st` from useAdminState: peopleSync (the GET answer or null), peopleSyncState
// ('loading' | 'ok' | 'error'), loadPeopleSync() and pushToast().
function AdminPeopleSync({ st }) {
  const s = st && st.peopleSync;
  const state = (st && st.peopleSyncState) || (s ? 'ok' : 'loading');
  const reload = () => (st && st.loadPeopleSync ? st.loadPeopleSync() : Promise.resolve());
  const toast = (m) => st && st.pushToast && st.pushToast(m);
  const [ask, setAsk] = usePsync(null);          // 'switch' | 'approve' | null
  const [busy, setBusy] = usePsync(null);        // 'switch' | 'decide' | 'dry' | null
  const [dry, setDry] = usePsync(null);          // { data } or { error }

  const head = (
    <div className="qh-aview-head"><div>
      <div className="qh-aview-title">People sync</div>
      <div className="qh-aview-sub">A daily job keeps the pod teams in step with the People directory. Super-admin only.</div>
    </div></div>
  );
  if (!s) {
    return (
      <div className="qh-apad qh-psync">{head}
        {state === 'error'
          ? <div className="qh-psync-state is-error" role="alert">Could not load the People sync. <button type="button" className="qh-btn qh-btn-ghost qh-btn-sm" onClick={reload}>Try again</button></div>
          : <div className="qh-psync-state" aria-busy="true">Loading…</div>}
      </div>
    );
  }

  const on = s.enabled !== false;
  const stale = on && qhPsyncStale(s.lastRun);
  const run = s.lastRun;
  const hold = s.hold;

  const flip = () => {
    setBusy('switch');
    qhApi.adminPeopleSyncSetEnabled(!on)
      .then(r => { setAsk(null); toast(r && r.changed === false ? 'Nothing to change.' : (on ? 'Daily sync paused.' : 'Daily sync resumed.')); return reload(); })
      .catch(e => toast(qhPsyncErrorText(e, 'Could not change the switch.')))
      .then(() => setBusy(null));
  };
  const decide = (approve) => {
    setBusy('decide');
    qhApi.adminPeopleSyncDecide(hold.id, approve)
      .then(r => { setAsk(null); toast(approve ? 'Approved. ' + r.applied + ' of ' + r.removals + ' memberships removed.' : 'Rejected. The memberships stay.'); return reload(); })
      .catch(e => { toast(qhPsyncErrorText(e, 'Could not record the decision.')); return reload(); })
      .then(() => setBusy(null));
  };
  const runDry = () => {
    setBusy('dry'); setDry(null);
    qhApi.adminPeopleSyncDryRun()
      .then(r => { setDry({ data: r || {} }); return reload(); })
      .catch(e => setDry({ error: e || {} }))
      .then(() => setBusy(null));
  };

  const by = s.switchedBy ? qhPsyncActor(s.switchedBy) : null;
  const bannerDetail = !on
    ? 'Paused' + (by ? ' by ' + by : '') + (s.switchedAt ? ' · ' + qhAgo(s.switchedAt) : '') + '. The daily run changes nothing.'
    : stale
      ? (run ? 'No run since ' + qhPsyncWhen(run.at) + '. Check the scheduled job on the host.' : 'No run on record. Check the scheduled job on the host.')
      : 'Last run ' + qhPsyncWhen(run.at) + ' · ' + qhAgo(run.at) + '. ' + qhPsyncRunLine(run);

  return (
    <div className="qh-apad qh-psync">
      {head}
      <div className={'qh-psync-banner ' + (!on ? 'is-off' : stale ? 'is-stale' : 'is-on')} role="status">
        <span className="qh-psync-dot" aria-hidden="true" />
        <span className="qh-psync-banner-t">{on ? 'Daily sync is on' : 'Daily sync is paused'}</span>
        <span className="qh-psync-banner-d">{bannerDetail}</span>
        <span className="qh-flex1" />
        <button type="button" className={'qh-btn qh-btn-sm ' + (on ? 'qh-btn-ghost' : 'qh-btn-primary')}
                disabled={!!busy} onClick={() => setAsk('switch')}>{on ? 'Pause daily sync' : 'Resume daily sync'}</button>
      </div>
      {ask === 'switch' && (
        <InlineConfirm
          say={on ? 'Pause the daily sync? The next run adds nobody, disables nobody and sends no card.'
                  : 'Resume the daily sync? The next run applies the changes from People. Removals still wait for approval.'}
          confirmLabel={on ? 'Pause' : 'Resume'} cancelLabel="Keep" busy={busy === 'switch'}
          onConfirm={flip} onCancel={() => setAsk(null)} />
      )}

      {hold && (
        <div className="qh-mcard qh-psync-card qh-psync-hold">
          <div className="qh-mcard-title">Removals that wait for approval <span className="qh-psync-n">{hold.removals.length}</span></div>
          <div className="qh-psync-text">People no longer lists these people in these pods. A person who leaves a team loses the grants of that team. QueryHub changed nothing yet.</div>
          <QhPsyncHoldTable removals={hold.removals} />
          {ask === 'approve' ? (
            <InlineConfirm danger busy={busy === 'decide'}
              say={'Remove ' + qhPsyncN(hold.removals.length, 'membership') + ' now? These people lose the grants of these teams.'}
              confirmLabel="Remove" cancelLabel="Keep" onConfirm={() => decide(true)} onCancel={() => setAsk(null)} />
          ) : ask === 'reject' ? (
            <InlineConfirm busy={busy === 'decide'}
              say={'Reject the removal of ' + qhPsyncN(hold.removals.length, 'membership') + '? The memberships stay until the list changes.'}
              confirmLabel="Reject" cancelLabel="Cancel" onConfirm={() => decide(false)} onCancel={() => setAsk(null)} />
          ) : (
            <div className="qh-psync-actions">
              <button type="button" className="qh-btn qh-btn-primary qh-btn-sm" disabled={!!busy} onClick={() => setAsk('approve')}>Approve removals</button>
              <button type="button" className="qh-btn qh-btn-ghost qh-btn-sm" disabled={!!busy} onClick={() => setAsk('reject')}>Reject</button>
            </div>
          )}
          <div className="qh-psync-foot">
            {'Held since ' + qhPsyncWhen(hold.firstHeldAt) + '. '}
            {hold.cards ? 'The same request is in the Slack DM of ' + qhPsyncN(hold.cards, 'super-admin') + '. A decision here closes it there. ' : ''}
            Reject keeps these memberships until the list changes.
          </div>
        </div>
      )}

      <div className="qh-mcard qh-psync-card">
        <div className="qh-mcard-title">Last run</div>
        {!run ? <div className="qh-psync-state">No run on record.</div> : (
          <>
            <div className="qh-kpi-grid qh-kpi-flush">
              {[['Pods', run.pods], ['People in People', run.people], ['Members added', run.membersAdded],
                ['Lead changes', run.leadChanges], ['Removals held', run.removalsWaiting],
                ['No QueryHub account', run.unresolved]].map(([k, v]) => (
                <div key={k} className="qh-metric"><div className="qh-metric-v">{v != null ? v : '—'}</div><div className="qh-metric-k">{k}</div></div>
              ))}
            </div>
            <div className="qh-psync-at">{qhPsyncWhen(run.at) + ' · ' + qhAgo(run.at) + (run.origin ? ' · source ' + run.origin : '')}</div>
            {(run.notes || []).length > 0 && <div className="qh-psync-notes">{run.notes.map((n, i) => <div key={i}>{n}</div>)}</div>}
          </>
        )}
      </div>

      <div className="qh-mcard qh-psync-card">
        <div className="qh-mcard-title">Dry run</div>
        <div className="qh-psync-text">Reads People and Slack now and shows what the daily run would do. It changes nothing.</div>
        <div className="qh-psync-actions">
          <button type="button" className="qh-btn qh-btn-ghost qh-btn-sm" disabled={!!busy || !s.configured}
                  title={s.configured ? 'Reads People and Slack. It can take some seconds.' : 'The People API is not set for the web service.'}
                  onClick={runDry}>{busy === 'dry' ? 'Running…' : 'Run a dry run'}</button>
        </div>
        {!s.configured && <div className="qh-psync-muted qh-psync-text">The People API is not set for the web service. The operator sets PEOPLE_APP_BASE_URL and PEOPLE_APP_API_KEY.</div>}
        {dry && dry.error && <div className="qh-psync-state is-error" role="alert">{qhPsyncErrorText(dry.error, 'The dry run failed.')}</div>}
        {dry && dry.data && <QhPsyncDry d={dry.data} />}
      </div>

      <div className="qh-mcard qh-psync-card">
        <div className="qh-mcard-title">History</div>
        {!(s.history || []).length ? <div className="qh-psync-state">No sync activity on record.</div> : (
          <QhPsyncHistTable rows={s.history} />
        )}
      </div>
    </div>
  );
}

Object.assign(window, { QH_PSYNC_STALE_H, qhPsyncStale, qhPsyncN, qhPsyncRunLine, qhPsyncDrySummary,
  qhPsyncEventText, qhPsyncActor, qhPsyncWhen, qhPsyncErrorText, qhPsyncUnresCols, qhPsyncHoldCols, qhPsyncHistCols,
  QhPsyncUnresTable, QhPsyncHoldTable, QhPsyncHistTable, QhPsyncList, QhPsyncLead, QhPsyncDry, AdminPeopleSync });
