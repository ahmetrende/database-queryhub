// QueryHub Admin: change requests of a Jr DBA (2026-12-25).
// A Jr DBA cannot change settings, access, people or roles. The pages stay as
// they are: Save sends the same call. The server refuses it with 403 and
// `askable: true`, and qhFetch (qh-api.jsx) hands the call to `qhAskChange`.
// QhAskChangeHost then asks for a reason and sends the call as a request. A
// super-admin decides on Requests and approvals (qh-admin-inbox.jsx).
const { useState: useChg, useEffect: useChgEf } = React;

// The calls that wait for one reason. A page can send several calls at once
// (one for each server), and one dialog takes them all.
const QH_ASK = { items: [], tell: null };

// Called by qhFetch. Resolves to { code, message } for the error that the page
// shows, or to null when no dialog can open here.
function qhAskChange(change) {
  if (!QH_ASK.tell) return Promise.resolve(null);
  return new Promise(resolve => {
    QH_ASK.items = QH_ASK.items.concat([{ change, resolve }]);
    QH_ASK.tell(QH_ASK.items);
  });
}
const QH_ASK_SENT = 'Not changed yet. Your request waits for a super-admin.';
const QH_ASK_REASON_MIN = 10;

const QH_CHANGE_STATUS = {
  pending: ['Waits for a super-admin', 'wait'], applying: ['Runs now', 'wait'], applied: ['Approved and done', 'ok'],
  failed: ['Approved, but it failed', 'bad'], denied: ['Denied', 'bad'], withdrawn: ['Withdrawn', 'off'], expired: ['Too old. Ask again', 'off'],
};
function qhChangeStatus(s) { return QH_CHANGE_STATUS[s] || [String(s || ''), 'off']; }

// The field names of the API, in words. A name that is not here is shown as it
// is, so a new field is never hidden from the person who decides.
const QH_CHANGE_FIELD = {
  connectionId: 'Connection', databaseId: 'Database', databases: 'Databases', tier: 'Tier', maxTier: 'Tier', expiresAt: 'Ends',
  validUntil: 'Ends', reason: 'Note', name: 'Name', desc: 'Description', autoApprove: 'Auto-approve too', autoApproveTier: 'Auto-approve tier',
  includeTeams: 'Teams too', includeAutoApprove: 'Auto-approve rules too', source: 'Copy from', copyFrom: 'Copy from', maxRows: 'Rows',
  subjectType: 'For', targets: 'Servers', role: 'Role', enabled: 'On', grants: 'Access', newTeams: 'New teams', teamIds: 'Team ids', teams: 'Team ids',
  notify: 'Tell the person in Slack', scopeTeamId: 'For team id', scopeTargetId: 'For connection', scopeTeamAll: 'Every team', scopeTargetAll: 'Every connection',
  clearMaxTier: 'No tier limit', clearValidUntil: 'No end', canApprove: 'Approves', connections: 'Connections', mode: 'Mode',
};
function QhChangeLines({ lines }) {
  return (
    <dl className="qh-chg-lines">
      {(lines || []).map((l, i) => (
        <React.Fragment key={i}><dt>{QH_CHANGE_FIELD[l.label] || l.label}</dt><dd>{/^\d{4}-\d\d-\d\dT/.test(l.value) ? qhFmt(l.value) : l.value}</dd></React.Fragment>
      ))}
    </dl>
  );
}

// The dialog. One instance, in AdminPanel.
function QhAskChangeHost({ onSent }) {
  const [items, setItems] = useChg([]);
  const [why, setWhy] = useChg('');
  const [busy, setBusy] = useChg(false);
  const [err, setErr] = useChg(null);
  useChgEf(() => {
    QH_ASK.tell = setItems;
    return () => {
      QH_ASK.tell = null;
      QH_ASK.items.forEach(x => x.resolve(null));
      QH_ASK.items = [];
    };
  }, []);
  if (!items.length) return null;
  const finish = (list, answer) => {
    list.forEach(x => x.resolve(answer));
    QH_ASK.items = QH_ASK.items.filter(x => list.indexOf(x) < 0);
    setItems(QH_ASK.items);
  };
  const cancel = () => { if (busy) return; finish(items, { code: 'change_cancelled', message: 'Nothing changed. You did not send a request.' }); setErr(null); };
  const short = why.trim().length < QH_ASK_REASON_MIN;
  const send = () => {
    if (busy || short) return;
    setBusy(true); setErr(null);
    const batch = items;
    Promise.allSettled(batch.map(x => qhApi.adminAskChange({ ...x.change, reason: why.trim() }))).then(rs => {
      setBusy(false);
      finish(batch.filter((x, i) => rs[i].status === 'fulfilled'), { code: 'change_asked', message: QH_ASK_SENT });
      const bad = rs.find(r => r.status === 'rejected');
      if (bad) setErr((bad.reason && bad.reason.message) || 'QueryHub did not get the request.');
      else setWhy('');
      onSent && onSent();
    });
  };
  const n = items.length;
  return (
    <QhModal onClose={cancel}>
      <div className="qh-modal-head">
        <div>
          <div className="qh-modal-title">Ask for {n === 1 ? 'this change' : 'these ' + n + ' changes'}</div>
          <div className="qh-modal-sub">A super-admin must approve it. Nothing changes before that.</div>
        </div>
      </div>
      <div className="qh-modal-body">
        <label className="qh-field">
          <span className="qh-field-lbl">Reason</span>
          <textarea className="qh-input qh-chg-why" rows={3} maxLength={1000} value={why} placeholder="Why is this change needed?"
                    onChange={e => setWhy(e.target.value)}
                    onKeyDown={e => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) send(); }} />
        </label>
        <div className="qh-chg-hint">{short ? 'Write at least ' + QH_ASK_REASON_MIN + ' characters.' : 'The super-admin sees this reason and the change.'}</div>
        {err && <div className="qh-expiry is-exp" role="alert">{err}</div>}
      </div>
      <div className="qh-modal-foot">
        <button type="button" className="qh-btn qh-btn-ghost" disabled={busy} onClick={cancel}>Cancel</button>
        <button type="button" className="qh-btn qh-btn-primary" disabled={busy || short} onClick={send}>{busy ? 'Sending…' : 'Send for approval'}</button>
      </div>
    </QhModal>
  );
}

// The detail of one request on Requests and approvals. Super-admin only.
function QhChangeCard({ r, st, onDecided }) {
  const [note, setNote] = useChg('');
  const [busy, setBusy] = useChg(false);
  const [err, setErr] = useChg(null);
  const who = (r.requester || {}).name || (r.requester || {}).slackId;
  const decide = (approve) => {
    if (busy) return;
    setBusy(true); setErr(null);
    st.decideChange(r.id, approve, note.trim() || null)
      .then(() => { onDecided && onDecided(r.id); })
      .catch(e => { setBusy(false); setErr((e && e.message) || 'Not saved.'); });
  };
  return (
    <div className="qh-chg">
      <div className="qh-chg-title">{r.title}</div>
      <QhChangeLines lines={r.lines} />
      <div className="qh-ercard-reason">“{r.reason}”</div>
      <div className="qh-ercard-by">{qhPersonName(who) || who} · asked {qhAgo(r.createdAt)}</div>
      <label className="qh-field qh-chg-note">
        <span className="qh-field-lbl">Note to the requester (optional)</span>
        <input className="qh-input" value={note} maxLength={1000} onChange={e => setNote(e.target.value)} />
      </label>
      {err && <div className="qh-expiry is-exp" role="alert">{err}</div>}
      <div className="qh-chg-acts">
        <button type="button" className="qh-btn qh-btn-primary qh-btn-sm" disabled={busy} onClick={() => decide(true)}>Approve and apply</button>
        <button type="button" className="qh-btn qh-btn-ghost qh-btn-sm" disabled={busy} onClick={() => decide(false)}>Deny</button>
      </div>
      <div className="qh-ercard-by">Approve makes the change at once, in your name.</div>
    </div>
  );
}

// The requests of the person who looks at the page, above the inbox table.
const QH_MY_CHANGES_MAX = 5;
function QhMyChanges({ st }) {
  const [busyId, setBusyId] = useChg(null);
  const mine = (st.changeRequests || []).filter(r => r.mine);
  if (!mine.length) return null;
  const take = (r) => { setBusyId(r.id); st.withdrawChange(r.id).then(() => setBusyId(null), () => setBusyId(null)); };
  return (
    <section className="qh-chg-mine" aria-label="Changes you asked for">
      <div className="qh-chg-minehead">Changes you asked for</div>
      {mine.slice(0, QH_MY_CHANGES_MAX).map(r => {
        const [say, tone] = qhChangeStatus(r.status);
        const what = (r.lines || []).slice(0, 2).map(l => (l.label === 'Who' || QH_CHANGE_FIELD[l.label] ? l.value : l.label + ' ' + l.value)).join(' · ');
        return (
          <div key={r.id} className="qh-chg-minerow">
            <div className="qh-chg-minemain">
              <div><b>{r.title}</b>{what && <span className="qh-chg-minewhat"> · {what}</span>}</div>
              <div className="qh-ercard-by"><span className={'qh-chg-st is-' + tone}>{say}</span> · {qhAgo(r.decidedAt || r.createdAt)}{r.error ? ' · ' + r.error : ''}{r.note ? ' · “' + r.note + '”' : ''}</div>
            </div>
            {r.status === 'pending' && <button type="button" className="qh-btn qh-btn-ghost qh-btn-sm" disabled={busyId === r.id} onClick={() => take(r)}>Withdraw</button>}
          </div>
        );
      })}
    </section>
  );
}

Object.assign(window, { qhAskChange, QhAskChangeHost, QhChangeCard, QhMyChanges, QhChangeLines, qhChangeStatus, QH_ASK_SENT, QH_CHANGE_FIELD });
