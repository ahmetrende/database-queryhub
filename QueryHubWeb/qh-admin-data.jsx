// QueryHub Admin — real data via qhApi (no mock).
// useAdminState fetches from /api/admin/* when the admin panel is open and
// maps each response to the shape the admin views render. Actions call the
// real endpoints and refetch. Actions with no web backend yet (scope
// add/edit/remove, endpoint-request decision) surface an honest "managed in
// Slack" toast instead of faking a local mutation.
//
// DESIGN NOTE (this project only): the file is the product's real hook, byte for
// byte — in this prototype the qhApi it calls is the MOCK client in
// qh-api-mock.jsx, so the same code drives mock data. Do not fork it to add mock
// behaviour; change the mock API instead.

const { useState: useAdminStateHook, useEffect: useAdminEffect, useCallback: useAdminCb } = React;

// How often the approval queue refreshes for an admin. Matches the
// notification bell's cadence (60s) so the badge and the bell can't
// disagree about whether something is waiting.
const QH_QUEUE_POLL_MS = 60000;

function qhIso(d) { return d.toISOString(); }
// `qhAgo` moved to qh-data.jsx (loads first, one signature, takes an ISO string
// or an epoch number). This copy and the one in qh-panels.jsx were the same
// name for two different functions.
// Format a UTC ISO timestamp in the fleet's display timezone (window.QH_TZ,
// set from GET /me; default Europe/Istanbul). DB stores UTC everywhere; every
// shown time is converted here. Falls back to UTC if the zone is unusable.
function qhFmt(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  if (isNaN(d.getTime())) return '';
  const tz = (typeof window !== 'undefined' && window.QH_TZ) || 'Europe/Istanbul';
  try {
    const p = new Intl.DateTimeFormat('en-CA', { timeZone: tz, hourCycle: 'h23',
      year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' }).formatToParts(d);
    const g = t => (p.find(x => x.type === t) || {}).value || '';
    return g('year') + '-' + g('month') + '-' + g('day') + ' ' + g('hour') + ':' + g('minute');
  } catch (e) {
    return d.toISOString().slice(0, 16).replace('T', ' ');
  }
}

// Tier precedence — most permissive wins when a connection collapses (RO < RW < DDL).
const QH_TIER_RANK = { RO: 0, RW: 1, DDL: 2, ro: 0, rw: 1, ddl: 2 };
function qhMaxTier(a, b) { return (QH_TIER_RANK[b] || 0) > (QH_TIER_RANK[a] || 0) ? b : a; }
// Standing grants are PER-CONNECTION with a database LIST (['*'] = all databases).
// Real db ids equal their names, so no lookup is needed to render them.
function qhGrantDbNames(g) {
  const dbs = (g.databases && g.databases.length) ? g.databases : ['*'];
  return dbs.includes('*') ? 'all databases' : dbs.join(', ');
}
// True when every item of one batch is in this queue: the server's count of
// the batch (`bundleSize`) equals the rows here. Only then one decision for
// the batch covers what the approver sees.
function qhQueueBundleComplete(rows) {
  const first = rows && rows[0];
  return !!(first && first.bundleId && first.bundleSize != null && Number(first.bundleSize) === rows.length);
}
function qhGrantTarget(g) { return g.connectionId + ' / ' + qhGrantDbNames(g); }
// What a grant that asked for auto-approve says after "Grant added" (PLA-1182).
// A skipped waiver is named, because "asked for auto-approve, got none" reads
// as a failure when the truth is that one they already hold covers it.
function qhGrantAutoSay(r) {
  const a = r && r.autoApprove;
  if (!a) return '';
  const skipped = a.skipped || [], n = a.written || 0;
  if (!skipped.length) return n ? ' Auto-approve up to ' + a.tier + ' is on.' : '';
  const why = skipped[0].reason;
  return n ? ' Auto-approve up to ' + a.tier + ': ' + n + ' added, ' + skipped.length + ' skipped (' + why + ').'
    : ' Auto-approve skipped: ' + why + '.';
}

// When the grant that an approval wrote ends. The answer of POST
// /admin/endpoint-requests/{id}/decision has `expiresAt` only when a grant was
// written, and null in it means no end. Nothing to say when there is no grant.
function qhEndSay(r) {
  if (!r || !('expiresAt' in r)) return '';
  return r.expiresAt ? ' Access ends ' + qhFmt(r.expiresAt) + '.' : ' The grant has no end date.';
}

// Empty metrics shell (same keys the Insights view reads) until /admin/metrics loads.
const QH_METRICS = {
  totalQueries: 0, autoApproveRate: 0, avgLatencyMin: 0, rejectRate: 0,
  perDay: [], tierBreakdown: { RO: 0, RW: 0, DDL: 0 },
  topSubmitters: [], latencyByTier: { RO: 0, RW: 0, DDL: 0 },
};

// System configuration is the REAL bot_config, fetched from GET /admin/config
// (typed + grouped) and written back via PUT — no mock. Shape:
// { groups:[{id,title,items:[{key,label,value,type,description,updatedAt}]}], values:{key:value} }.

// ---------- The state hook ----------
// `active` = the admin panel is the current view (drives the full reload of all
// thirteen sections). A developer-only session never fires admin fetches.
// `isAdminViewer` = this user can review at all, panel open or not — that is
// what the queue poll keys off, so the sidebar badge is right before the
// first visit to the panel.
function useAdminState(pushToast, active, isAdminViewer) {
  const [queue, setQueue] = useAdminStateHook([]);
  const [grants, setGrants] = useAdminStateHook([]);
  // 'loading' | 'ok' | 'error' (design 2026-09-22 §2). An empty `grants` array
  // meant both "nobody holds anything" and "the read failed", and the Teams
  // screen printed the same "No targets" for both — the second one live for
  // weeks. A team card reads this to say which of the two it is looking at.
  const [grantsState, setGrantsState] = useAdminStateHook('loading');
  const [autoRequests, setAutoRequests] = useAdminStateHook([]);
  const [autoGrants, setAutoGrants] = useAdminStateHook([]);
  // Changes that a Jr DBA asked for. A super-admin gets all, a Jr DBA their own.
  const [changeRequests, setChangeRequests] = useAdminStateHook([]);
  // The most days a rule made in the app may last (`maxDays` on GET
  // /admin/auto-grants, from `auto_approve_max_days`). Every auto-approve form
  // needs an end date and caps its picker at this. 90 until the list loads.
  const [autoMaxDays, setAutoMaxDays] = useAdminStateHook(90);
  const [scopes, setScopes] = useAdminStateHook([]);
  const [roles, setRoles] = useAdminStateHook([]);
  // 'loading' | 'ok' | 'error'. The People tab derives each role from `roles`,
  // and an empty list before the load (or after a 403) is not "nobody has a role".
  const [rolesState, setRolesState] = useAdminStateHook('loading');
  // `enforced` = the fleet's access_model_v2 switch. While it is false the DIRECT
  // rows in /admin/roles are recorded but not consulted (the old path reads the
  // legacy admins table), so the screen has to say so — a dormant approver row
  // otherwise tells its reader something untrue about who can approve.
  const [rolesEnforced, setRolesEnforced] = useAdminStateHook(true);
  // Masking exemptions (design 2026-09-09). `maskingEnabled` is the fleet-wide
  // pii_mask_on_return switch: with it off every row on the screen is moot, and
  // the screen has to say so rather than implying it is doing something.
  const [maskExemptions, setMaskExemptions] = useAdminStateHook([]);
  const [maskMeta, setMaskMeta] = useAdminStateHook({ maskingEnabled: true, nameRules: 0, valueDetectors: [] });
  const [people, setPeople] = useAdminStateHook([]);
  const [teams, setTeams] = useAdminStateHook([]);
  const [endpointReqs, setEndpointReqs] = useAdminStateHook([]);
  // How many days a grant lasts when an approval picks no other end
  // (GET /admin/endpoint-requests `accessDefaultDays`, `access_grant_default_days`).
  const [accessDefaultDays, setAccessDefaultDays] = useAdminStateHook(90);
  // What the bot handed to a DBA to run by hand (CODE 2026-09-23 §5).
  const [manualRuns, setManualRuns] = useAdminStateHook([]);
  const [feedback, setFeedback] = useAdminStateHook([]);
  const [audit, setAudit] = useAdminStateHook([]);
  const [metrics, setMetrics] = useAdminStateHook({});
  const [connections, setConnections] = useAdminStateHook([]);
  const [killSwitch, setKillSwitch] = useAdminStateHook({ enabled: false, message: '', by: null, at: null });
  const [config, setConfig] = useAdminStateHook({ groups: [], values: {} });
  // People sync (2026-12-01). The GET answer, or null before the first load.
  // A 403 for an admin who is not a super-admin leaves it null.
  const [peopleSync, setPeopleSync] = useAdminStateHook(null);
  const [peopleSyncState, setPeopleSyncState] = useAdminStateHook('loading');
  const [loadError, setLoadError] = useAdminStateHook(false);
  const [loading, setLoading] = useAdminStateHook(false);

  // API → view shapes.
  const mapQueue = (items) => (items || []).map(it => ({
    ...it,
    piiCols: (it.piiCols || []).map(c => (typeof c === 'string' ? c : c.col)),
  }));
  // Keep g.subject as the IDENTITY the access editor matches on: a user's
  // slack_user_id (so subjLabel resolves it against the people directory) and a
  // team's NAME (team grant writes resolve by name). databases stays a LIST —
  // ['*'] = every database on the connection (grants are per-connection).
  const mapGrants = (gs) => (gs || []).map(g => ({
    ...g,
    subject: g.subjectType === 'team' ? (g.subjectName || g.subject) : g.subject,
    databases: (Array.isArray(g.databases) && g.databases.length) ? g.databases : ['*'],
  }));

  const loadQueue = useAdminCb(() => qhApi.adminQueue().then(r => setQueue(mapQueue(r.queue))).catch(() => {}), []);
  const loadGrants = useAdminCb(() => qhApi.adminGrants().then(r => { setGrants(mapGrants(r.grants)); setGrantsState('ok'); }).catch(() => setGrantsState('error')), []);
  const loadAutoReqs = useAdminCb(() => qhApi.adminAutoRequests().then(r => setAutoRequests(r.requests || [])).catch(() => {}), []);
  const loadManualRuns = useAdminCb(() => qhApi.adminManualRuns().then(r => setManualRuns(r.items || [])).catch(() => {}), []);
  const readAuto = (r) => { setAutoGrants(r.autoGrants || []); if (r.maxDays >= 1) setAutoMaxDays(r.maxDays); };
  const loadAuto = useAdminCb(() => qhApi.adminAutoGrants().then(readAuto).catch(() => {}), []);
  const loadAudit = useAdminCb(() => qhApi.adminAudit().then(r => setAudit(r.audit || [])).catch(() => {}), []);
  const loadKill = useAdminCb(() => qhApi.adminKillGet().then(r => setKillSwitch({ enabled: !!r.enabled, message: r.message || '', by: r.by || null, at: r.at || null })).catch(() => {}), []);
  const loadScopes = useAdminCb(() => qhApi.adminScopes().then(r => setScopes(r.scopes || [])).catch(() => {}), []);
  const loadRoles = useAdminCb(() => qhApi.adminRoles().then(r => { setRoles(r.roles || []); setRolesEnforced(r.enforced !== false); setRolesState('ok'); }).catch(() => setRolesState('error')), []);
  const loadMask = useAdminCb(() => qhApi.adminMaskExemptions().then(r => { setMaskExemptions(r.exemptions || []); setMaskMeta({ maskingEnabled: r.maskingEnabled !== false, nameRules: r.nameRules || 0, valueDetectors: r.valueDetectors || [] }); }).catch(() => {}), []);
  const readEndpointReqs = (r) => { setEndpointReqs((r.requests || []).map(x => ({ ...x, tier: x.tier || null }))); if (r.accessDefaultDays >= 1) setAccessDefaultDays(r.accessDefaultDays); };
  // A super-admin and a Jr DBA read the access requests. The first 403 stops the poll from
  // asking again, so a scoped DBA does not send a refused call every minute.
  const endpointDenied = React.useRef(false);
  const loadEndpointReqs = useAdminCb(() => (endpointDenied.current ? Promise.resolve()
    : qhApi.adminEndpointReqs().then(readEndpointReqs).catch((e) => { if (e && e.status === 403) endpointDenied.current = true; })), []);
  // Only a super-admin and a Jr DBA read this list. The first 403 stops the poll.
  const changesDenied = React.useRef(false);
  const loadChanges = useAdminCb(() => (changesDenied.current || !qhApi.adminChangeRequests ? Promise.resolve()
    : qhApi.adminChangeRequests().then(r => setChangeRequests(r.requests || [])).catch((e) => { if (e && e.status === 403) changesDenied.current = true; })), []);
  const loadPeople = useAdminCb(() => qhApi.adminPeople().then(r => setPeople(r.people || [])).catch(() => {}), []);
  const loadTeams = useAdminCb(() => qhApi.adminTeams().then(r => setTeams(r.teams || [])).catch(() => {}), []);
  const loadPeopleSync = useAdminCb(() => qhApi.adminPeopleSync().then(r => { setPeopleSync(r || null); setPeopleSyncState('ok'); }).catch(() => setPeopleSyncState('error')), []);
  const loadConnections = useAdminCb(() => qhApi.adminConnections().then(r => setConnections(r.connections || [])).catch(() => {}), []);

  // Full initial load. Unlike the per-section loaders above (which swallow
  // errors on post-mutation refreshes), this tracks failure so the panel can
  // show an error + Retry instead of a silently-empty view. Promise.allSettled
  // so one failing section doesn't abort the rest.
  const reloadAll = useAdminCb(() => {
    setLoadError(false); setLoading(true);
    const jobs = [
      qhApi.adminQueue().then(r => setQueue(mapQueue(r.queue))),
      qhApi.adminGrants().then(r => { setGrants(mapGrants(r.grants)); setGrantsState('ok'); }, e => { setGrantsState(e && e.status === 403 ? 'ok' : 'error'); throw e; }),
      qhApi.adminAutoGrants().then(readAuto),
      qhApi.adminAutoRequests().then(r => setAutoRequests(r.requests || [])),
      qhApi.adminManualRuns().then(r => setManualRuns(r.items || [])),
      qhApi.adminAudit().then(r => setAudit(r.audit || [])),
      qhApi.adminKillGet().then(r => setKillSwitch({ enabled: !!r.enabled, message: r.message || '', by: r.by || null, at: r.at || null })),
      qhApi.adminScopes().then(r => setScopes(r.scopes || [])),
      qhApi.adminRoles().then(r => { setRoles(r.roles || []); setRolesEnforced(r.enforced !== false); setRolesState('ok'); }, e => { setRolesState('error'); throw e; }),
      qhApi.adminMaskExemptions().then(r => { setMaskExemptions(r.exemptions || []); setMaskMeta({ maskingEnabled: r.maskingEnabled !== false, nameRules: r.nameRules || 0, valueDetectors: r.valueDetectors || [] }); }),
      qhApi.adminEndpointReqs().then(readEndpointReqs),
      qhApi.adminFeedback().then(r => setFeedback(r.feedback || [])),
      qhApi.adminMetrics('30d').then(r => setMetrics(r || {})),
      qhApi.adminConnections().then(r => setConnections(r.connections || [])),
      qhApi.adminConfig().then(r => setConfig(r.config || { groups: [], values: {} })),
      qhApi.adminPeople().then(r => setPeople(r.people || [])),
      qhApi.adminTeams().then(r => setTeams(r.teams || [])),
      qhApi.adminPeopleSync().then(r => { setPeopleSync(r || null); setPeopleSyncState('ok'); }, e => { setPeopleSyncState(e && e.status === 403 ? 'ok' : 'error'); throw e; }),
    ];
    return Promise.allSettled(jobs).then(results => {
      setLoading(false);
      // A 403 just means this admin's scope can't reach that section (a scoped
      // "dba" admin can't see the super-only Access/System endpoints — the nav
      // hides them too). That is expected, not a load failure. Only real errors
      // (network / 5xx / auth loss) should surface the error + Retry banner.
      if (results.some(x => x.status === 'rejected' && (!x.reason || x.reason.status !== 403))) setLoadError(true);
    });
  }, []);

  useAdminEffect(() => {
    if (!active) return;
    reloadAll(); loadChanges();
  }, [active, reloadAll, loadChanges]);

  // Keep the approval queue live.
  //
  // Two problems this fixes. (1) The full reloadAll only ran when the panel
  // opened, so the pending-count badge in the sidebar was always 0 until you
  // had already navigated into Admin — where the badge is redundant. (2) Once
  // inside, nothing re-fetched: a DBA could sit on the queue for an hour and
  // never see a request that arrived a minute after they opened it, or one a
  // colleague had already decided.
  //
  // The four lists of Requests and approvals are polled (2026-12-07): the
  // queue, the manual runs, the window requests and the access requests, so
  // the one badge counts all of them. Not all thirteen sections. A 403 leaves
  // that list empty (its loader swallows the error), which is the right count
  // for an admin who may not decide that kind.
  // Skipped while the tab is hidden so a parked window isn't polling forever;
  // a visibilitychange refetch covers coming back.
  useAdminEffect(() => {
    if (!isAdminViewer) return undefined;
    const pull = () => {
      loadQueue(); loadManualRuns(); loadAutoReqs(); loadEndpointReqs(); loadChanges();
      loadKill();   // the approve buttons follow the kill switch
    };
    const tick = () => {
      if (typeof document !== 'undefined' && document.hidden) return;
      pull();
    };
    tick();
    const iv = setInterval(tick, QH_QUEUE_POLL_MS);
    const onVis = () => { if (!document.hidden) pull(); };
    document.addEventListener('visibilitychange', onVis);
    return () => { clearInterval(iv); document.removeEventListener('visibilitychange', onVis); };
  }, [isAdminViewer, loadQueue, loadManualRuns, loadAutoReqs, loadEndpointReqs, loadChanges, loadKill]);

  const fail = (e, fallback) => {
    pushToast && pushToast((e && e.message) || fallback);
    // The server refused an approval because the kill switch is on. Show the
    // switch as on, so the approve buttons turn off.
    if (e && e.code === 'kill_switch_on') loadKill();
  };

  // An approval runs the change at once, so every list can be old after it.
  const decideChange = (id, approve, note) => qhApi.adminDecideChange(id, approve, note)
    .then(r => { const q = (r && r.request) || {};
      loadChanges(); if (approve) reloadAll(); else loadAudit();
      pushToast && pushToast(q.status === 'failed' ? 'Approved, but the change failed: ' + q.error
        : approve ? 'Approved. The change is done.' : 'Denied. Nothing changed.');
      return r; })
    .catch(e => { if (e && e.status === 409) loadChanges(); throw e; });
  const withdrawChange = (id) => qhApi.adminWithdrawChange(id)
    .then(r => { loadChanges(); pushToast && pushToast('Request withdrawn.'); return r; })
    .catch(e => { loadChanges(); fail(e, 'Withdraw failed.'); throw e; });

  // One decision for every open item of one batch (POST /queue/bundles/:id/
  // decision). All or nothing: a refusal changes no item.
  const decideBundle = (bundleId, decision, note) =>
    qhApi.adminBundleDecision(bundleId, { decision, note: note || null })
      .then(r => { loadQueue(); loadAudit();
        const n = r && Array.isArray(r.items) ? r.items.length : null;
        pushToast && pushToast(decision === 'approve' ? 'Approved ' + (n == null ? 'the batch' : n + (n === 1 ? ' query' : ' queries')) + '.'
          : decision === 'reject' ? 'Denied the whole batch. Submitter notified in Slack.'
          : 'Change request for the whole batch sent to the submitter in Slack.'); })
      .catch(e => fail(e, 'Decision failed.'));
  const decide = (id, decision, actor, note, unmasked) => {
    qhApi.adminDecision(id, { decision, note: note || null, ...(unmasked ? { unmasked: true } : null) })
      .then(() => { loadQueue(); loadAudit();
        pushToast && pushToast(decision === 'approve' ? 'Approved — running now. Submitter notified in Slack.'
          : decision === 'reject' ? 'Denied. Submitter notified in Slack.'
          : 'Change request sent to the submitter in Slack.'); })
      .catch(e => {
        // A fleet run takes one decision for all its items. A deny or a change
        // request on one item goes to the whole run: nothing of it runs. An
        // approve stays refused, because it would run more than was clicked.
        const row = queue.find(x => x.id === id);
        if (e && e.code === 'fleet_single_item' && decision !== 'approve' && row && row.bundleId) {
          decideBundle(row.bundleId, decision, note);
          return;
        }
        fail(e, 'Decision failed.');
      });
  };
  const batchApprove = (ids) => {
    qhApi.adminBatchApprove(ids).then(r => { loadQueue(); loadAudit();
      pushToast && pushToast('Approved ' + (r && r.approved != null ? r.approved : ids.length) + ' queries.'); })
      .catch(e => fail(e, 'Batch approve failed.'));
  };
  // A whole batch in the queue takes the batch route, so a fleet run is
  // approved too: batch-approve skips fleet items and answered "Approved 0".
  // A batch with items outside this queue keeps batch-approve for the items
  // that are here.
  const approveBundle = (bundleId) => {
    const rows = queue.filter(x => x.bundleId === bundleId);
    if (!rows.length) return;
    if (qhQueueBundleComplete(rows)) decideBundle(bundleId, 'approve');
    else batchApprove(rows.map(x => x.id));
  };
  // RETURNS the answer (with `cancelledCount`, PLA-1592 U4b), or null after a
  // refusal that is already toasted. The screen says the count beside the
  // switch and reads the history again.
  const toggleKill = (on, actor, message) =>
    qhApi.adminKillSet({ enabled: !!on, message: message || undefined }).then(r => { loadKill(); loadAudit();
      pushToast && pushToast(on ? 'Kill switch ON — new query traffic paused fleet-wide.' : 'Kill switch released — traffic resumed.');
      return r || {}; })
      .catch(e => { fail(e, 'Kill switch change failed.'); return null; });
  // The pauses, newest first (GET /admin/kill/history). A pass-through like
  // effectiveAccess: only the kill switch screen reads it, so it holds no slot.
  const killHistory = () => qhApi.adminKillHistory();
  // `subjects` (a list) and `subject` (one) are both accepted and exactly one is
  // used, server-side: with a list the ids are all validated before a row is
  // written and the writes share one transaction, so a refusal leaves nothing
  // behind (CODE brief 2026-09-01 §1). The promise is RETURNED here — the
  // multi-person form keeps the picker open on a refusal and needs to know.
  // The payload is spread FIRST and the named fields are defaults on top: a
  // field the form sends that this list does not name — `autoApprove` and
  // `autoApproveTier` (PLA-1182) — still reaches the server. Rebuilding it key
  // by key is how the result payload lost two fields in a row.
  const addGrant = (g) => {
    const many = (g.subjects || []).filter(Boolean);
    const who = many.length ? many.length + ' people' : g.subject;
    return qhApi.adminAddGrant({ ...g, subjects: many.length ? many : null, databases: g.databases || null, reason: g.reason || null, expiresAt: g.expiresAt || null })
      .then(r => { loadGrants(); if (r && r.autoApprove) loadAuto(); loadAudit(); pushToast && pushToast('Grant added: ' + who + ' → ' + g.connectionId + ' (' + g.tier + ').' + qhGrantAutoSay(r)); return r; })
      .catch(e => { fail(e, 'Add grant failed.'); throw e; });
  };
  const revokeGrant = (id, actor, o) => {
    qhApi.adminDelGrant(id, o).then(() => { loadGrants(); loadAudit(); pushToast && pushToast('Grant revoked.'); })
      .catch(e => fail(e, 'Revoke failed.'));
  };
  const addAutoGrant = (g) => {
    qhApi.adminAddAutoGrant({ user: g.user, connectionId: g.connectionId, databaseId: g.databaseId, tier: g.tier, reason: g.reason || null, expiresAt: g.expiresAt || null })
      .then(() => { loadAuto(); loadAudit(); pushToast && pushToast('Auto-approve grant created.'); })
      .catch(e => fail(e, 'Create failed.'));
  };
  // One person's resolved reach, and "give them what that person has"
  // (CODE brief 2026-08-20 §6). effectiveAccess returns the promise rather than
  // holding state: it is per-person and only its caller wants it, so a shared
  // slot would go stale behind whoever looked last.
  const effectiveAccess = (id) => qhApi.adminEffectiveAccess(id);
  // The team half of the Effective access screen (design 2026-09-22 §1). Same
  // contract: a promise, no shared slot.
  const teamEffectiveAccess = (id) => qhApi.adminTeamEffectiveAccess(id);
  // One subject — a person OR a team — many targets, one Save (design
  // 2026-09-22 §4b), now ONE call (CODE 2026-09-23 §4). The bulk endpoint is
  // all or nothing: a refusal writes nothing and names EVERY refused target
  // (`e.refused`), where the sequential POSTs it replaces stopped midway and
  // left half a Save behind. RETURNS its promise; the form stays open on a
  // refusal with the refused rows marked.
  const addAutoGrants = (body) =>
    qhApi.adminAddAutoGrantsBulk({ subjectType: body.subjectType === 'team' ? 'team' : 'user', subject: body.subject,
      targets: body.targets.map(t => ({ connectionId: t.connectionId, databaseId: t.databaseId || null })),
      tier: body.tier, reason: body.reason || null, expiresAt: body.expiresAt || null, dryRun: false })
      .then(r => { loadAuto(); loadAudit();
        const n = (r && r.applied) || body.targets.length;
        pushToast && pushToast('Auto-approve created on ' + n + ' target' + (n === 1 ? '' : 's') + '.');
        return r; });
  // 409 = somebody else decided it first: re-read the list so the card goes.
  const decideAutoRequest = (id, approve) => qhApi.adminDecideAutoRequest(id, { approve: !!approve })
    .then(() => { loadAutoReqs(); loadAuto(); loadAudit();
      pushToast && pushToast(approve ? 'Auto-approve granted. QueryHub told the requester in Slack.' : 'Request declined. QueryHub told the requester in Slack.'); })
    .catch(e => { if (e && e.status === 409) loadAutoReqs(); fail(e, 'Decision failed.'); });
  // A DDL the bot handed to a DBA (CODE 2026-09-23 §5). Marking one failed
  // needs a reason, so — like addRole — a refusal is RETURNED for the form to
  // show beside the field, not toasted. A 409 means it is not waiting any more.
  const closeManualRun = (id, completed, reason) =>
    qhApi.adminCloseManualRun(id, { completed: !!completed, reason: reason || null })
      .then(r => { loadManualRuns(); loadAudit();
        pushToast && pushToast(completed ? 'Marked as run manually.' : 'Marked as failed.'); return r; })
      .catch(e => { if (e && e.status === 409) loadManualRuns(); throw e; });
  // Is this id someone? (CODE brief 2026-08-22 §3.) Also a promise, and the
  // errors are the CALLER's to render: the subject combo turns a failed lookup
  // into a note, because the grant is still writable — the server resolves the
  // principal again when it writes it.
  const resolvePerson = (principal) => qhApi.adminResolvePerson(principal);
  // Add a person (2026-11-13). A dry run writes nothing, so it does not reload.
  // The promise is RETURNED: the dialog shows a refusal inline.
  const addPerson = (body) =>
    qhApi.adminAddPerson(body).then(r => {
      if (!body.dryRun) { loadPeople(); loadTeams(); loadGrants(); loadAudit(); }
      return r;
    });
  // `mode` ('merge' | 'replace'), `includeAutoApprove` and `dryRun` (CODE brief
  // 2026-09-01 §2). A dry run writes nothing, so it must not reload or toast — it
  // is the preview the confirm step is drawn from, and a toast saying "copied"
  // for a preview would be a lie the admin acts on.
  const copyAccess = (id, body) =>
    qhApi.adminCopyAccess(id, { source: body.source, includeTeams: !!body.includeTeams,
      includeAutoApprove: !!body.includeAutoApprove, tier: body.tier || null,
      mode: body.mode === 'replace' ? 'replace' : 'merge', dryRun: !!body.dryRun })
      .then(r => {
        if (body.dryRun) return r;
        loadGrants(); loadAuto(); loadAudit();
        const n = r && r.written, rev = (r && r.revoked && r.revoked.length) || 0;
        pushToast && pushToast('Access copied' + (n ? ' · ' + n + ' connection' + (n === 1 ? '' : 's') : '')
          + (rev ? ' · ' + rev + ' revoked' : '')
          + (r && r.autoApproveCopied ? ' · ' + r.autoApproveCopied + ' auto-approve' : '')
          + (r && r.teams && r.teams.length ? ' · joined ' + r.teams.join(', ') : '') + '.');
        return r;
      })
      .catch(e => { fail(e, 'Copy failed.'); throw e; });

  // One person's row limit (2026-12-07). Super-admin only. Both RETURN the
  // answer ({ rowLimitOverride, rowLimitDefault, rowLimitMax }), so the person
  // page shows the new limit without a second read. A refusal is THROWN and not
  // toasted: the form shows the server's sentence beside the field.
  const setRowLimit = (id, body) => qhApi.adminSetRowLimit(id, body)
    .then(r => { loadAudit();
      pushToast && pushToast('Row limit set: ' + Number(body.maxRows).toLocaleString('en-US') + ' rows'
        + (body.expiresAt ? ' until ' + qhFmt(body.expiresAt) : ', no end date') + '.');
      return r; });
  const clearRowLimit = (id) => qhApi.adminClearRowLimit(id)
    .then(r => { loadAudit();
      pushToast && pushToast('Row limit removed. The default applies again.');
      return r; });

  const revokeAutoGrant = (id) => {
    qhApi.adminDelAutoGrant(id).then(() => { loadAuto(); loadAudit(); pushToast && pushToast('Auto-approve grant revoked.'); })
      .catch(e => fail(e, 'Revoke failed.'));
  };

  // Roles — POST /admin/roles, DELETE /admin/roles/{id}. Both need a super-admin;
  // reading needs any admin, so the view hides the controls rather than letting
  // them fail. The promise is RETURNED and NOT toasted on failure: every refusal
  // this endpoint has (400 admin-with-scope, 404 no account) names a field, and
  // the form renders it beside that field with the input still filled in — a
  // toast would send the admin back to a form that no longer says what went
  // wrong. Revoke has no form, so its refusal (409 on a mirrored row) is a toast.
  const addRole = (r) =>
    qhApi.adminAddRole({ subject: r.subject, role: r.role, scopeTeamId: r.scopeTeamId || null,
      scopeTargetId: r.scopeTargetId || null, maxTier: r.maxTier || null,
      validUntil: r.validUntil || null, reason: r.reason || null })
      .then(res => { loadRoles(); loadAudit();
        pushToast && pushToast('Role added: ' + ((res && res.name) || r.subject) + ' · ' + r.role + '.');
        return res; })
      .catch(e => { throw e; });
  // PATCH (design 2026-09-22 §6). Same error contract as addRole: returned, not
  // toasted, so the refusal lands beside the field the open form still shows.
  // CODE's semantics (2026-09-23 §4): a field that is SENT is set, a field left
  // out is kept. So only what moved is sent, and a scope or limit that was
  // REMOVED goes as its flag — a bare null would read as "not editing" and keep
  // it, which on a widening is the dangerous direction to be wrong in.
  const updateRole = (id, r, was) => {
    const w = was || {}, body = {};
    const moved = (k) => (r[k] || null) !== (w[k] || null);
    if (moved('role')) body.role = r.role;
    if (moved('scopeTeamId')) { if (r.scopeTeamId) body.scopeTeamId = r.scopeTeamId; else body.scopeTeamAll = true; }
    if (moved('scopeTargetId')) { if (r.scopeTargetId) body.scopeTargetId = r.scopeTargetId; else body.scopeTargetAll = true; }
    if (moved('maxTier')) { if (r.maxTier) body.maxTier = r.maxTier; else body.clearMaxTier = true; }
    if ((r.validUntil || '').slice(0, 10) !== (w.validUntil || '').slice(0, 10)) { if (r.validUntil) body.validUntil = r.validUntil; else body.clearValidUntil = true; }
    if (moved('reason')) body.reason = r.reason || '';
    return qhApi.adminUpdateRole(id, body)
      .then(res => { loadRoles(); loadAudit();
        pushToast && pushToast(res && res.changed === false ? 'Nothing to change.' : 'Role changed: ' + ((res && res.name) || '') + '.');
        return res; });
  };
  const removeRole = (id) => {
    return qhApi.adminDelRole(id).then(() => { loadRoles(); loadAudit(); pushToast && pushToast('Role revoked.'); })
      .catch(e => { fail(e, 'Revoke failed.'); throw e; });
  };

  // Masking exemptions. Add RETURNS its promise and does not toast on failure,
  // for the same reason roles do not: every refusal names a field the open form
  // is still showing. Turn-off and remove have no form, so theirs are toasts.
  // The catalog and the preview are pass-throughs — they are reads the FORM
  // makes as it is filled in, not screen state, and caching them in the hook
  // would hand the form a snapshot of a different database than the one picked.
  const addMaskExemption = (b) => qhApi.adminAddMaskExemption(b)
    .then(res => { loadMask(); loadAudit(); pushToast && pushToast('Exemption added.'); return res; });
  const setMaskExemptionEnabled = (id, enabled) => qhApi.adminSetMaskExemption(id, enabled)
    .then(() => { loadMask(); loadAudit(); pushToast && pushToast(enabled ? 'Exemption enabled again.' : 'Exemption disabled. QueryHub masks that column again.'); })
    .catch(e => fail(e, 'Could not change the exemption.'));
  const removeMaskExemption = (id) => qhApi.adminDelMaskExemption(id)
    .then(() => { loadMask(); loadAudit(); pushToast && pushToast('Exemption removed.'); })
    .catch(e => fail(e, 'Remove failed.'));
  // `changed: false` is the server saying the edit was a no-op (CODE, 2026-09-15
  // (b)) — nothing was written, so saying "updated" would announce an edit that
  // did not happen. The form already disables Save when nothing is dirty; this
  // is the backstop for the same fact arriving from the other side.
  const updateMaskExemption = (id, patch) => qhApi.adminUpdateMaskExemption(id, patch)
    .then(res => {
      loadMask(); loadAudit();
      pushToast && pushToast(res && res.changed === false ? 'Nothing to change.' : 'Exemption updated.');
      return res;
    });
  // The second half of a real Replace (CODE 2026-10-06): the new row is written,
  // so the original goes off. PATCH enabled=false, not DELETE — the record stays.
  // Rejects to the caller, which names the row that is still on.
  const retireMaskExemption = (id) => qhApi.adminUpdateMaskExemption(id, { enabled: false })
    .then(res => { loadMask(); loadAudit(); pushToast && pushToast('Exemption replaced. QueryHub disabled the old row.'); return res; });
  const maskCatalog = (connectionId, databaseId) => qhApi.adminMaskCatalog(connectionId, databaseId);
  const maskPreview = (b) => qhApi.adminMaskPreview(b);

  // Admin scopes — real writes (POST /admin/scopes upserts a scoped/super
  // admin; DELETE disables one). The backend guards the last super-admin and
  // the auth-event trigger DMs the affected user.
  const saveScope = (scope) => {
    // On edit the row's `admin` is a display name; `id` carries the slack id
    // the backend upserts on. On create, `admin` is the typed slack id.
    const adminId = scope.id || scope.admin;
    // `expiresAt` only when the form chose one (2026-10-23): left out, the
    // server keeps a stored end that is still ahead.
    qhApi.adminSaveScope({ admin: adminId, role: scope.role,
      canApprove: scope.canApprove, connections: scope.connections,
      ...('expiresAt' in scope ? { expiresAt: scope.expiresAt } : {}) })
      .then(() => { loadScopes(); loadAudit();
        pushToast && pushToast('Admin scope saved: ' + (scope.admin || adminId) + '.'); })
      .catch(e => fail(e, 'Save scope failed.'));
  };
  const removeScope = (id) => {
    qhApi.adminDelScope(id).then(() => { loadScopes(); loadAudit();
      pushToast && pushToast('Admin removed.'); })
      .catch(e => fail(e, 'Remove failed.'));
  };
  // Endpoint requests — approve provisions a real RO grant (+ DMs the
  // requester), reject just records the decision. Both audited server-side.
  // `end` is { expiresAt } or { noEnd: true }, or null to take the default
  // (`access_grant_default_days`). It only counts on an approval.
  // `targetId` is the connection on the card. When another admin changed it, the
  // server refuses and the list loads again. Resolves to true when it is decided.
  const decideEndpoint = (id, ok, actor, end, targetId) => {
    return qhApi.adminDecideEndpoint(id, !!ok, null, ok ? end : null, ok ? targetId : null)
      .then((r) => { loadEndpointReqs(); loadGrants(); loadAudit();
        pushToast && pushToast(ok
          ? 'Provisioned. QueryHub created the grant and told the requester in Slack.' + qhEndSay(r)
          : 'Request denied. QueryHub told the requester in Slack.'); return true; })
      .catch(e => { fail(e, 'Decision failed.'); loadEndpointReqs(); return false; });
  };

  // Match a typed server name to a connection (2026-12-06). The pick saves at
  // once, and the answer is the card with its new match. A refusal re-throws so
  // the card keeps its old pick.
  const matchEndpoint = (id, targetId) => qhApi.adminMatchEndpoint(id, targetId)
    .then((r) => { setEndpointReqs(xs => xs.map(x => (x.id === r.id ? { ...x, ...r } : x))); return r; })
    .catch((e) => { fail(e, "Couldn't save the connection."); throw e; });
  // "Ask the requester": a Slack DM, the request stays open.
  const askEndpoint = (id, message) => qhApi.adminAskEndpoint(id, message)
    .then((r) => { setEndpointReqs(xs => xs.map(x => (x.id === r.id ? { ...x, askedAt: r.askedAt } : x))); loadAudit();
      pushToast && pushToast('QueryHub sent the requester a DM. The request stays open.'); return r; })
    .catch((e) => { fail(e, 'QueryHub did not send the DM.'); throw e; });

  // Subject-centric access: replace ALL grants for one subject with a new
  // target set. Each editor row is per-connection ({connectionId,
  // databases:[..]|['*'], tier}). POST writes ONE tier per (subject,
  // connection) and replaces what was there (CODE 2026-09-23 (b) §3), so two
  // rows on one connection at DIFFERENT tiers are refused, never merged:
  // merging took the higher tier for every database and WIDENED the lower
  // ones — the one direction an access screen must never be wrong in.
  // `opts.untouched` = connections that are neither written nor deleted here:
  // the ones whose rows differ in tier by database (the editor shows them
  // read-only), and since 2026-12-22 the ones the admin did not change.
  const setSubjectGrants = (subjectType, subject, targets, opts) => {
    const untouched = new Set((opts && opts.untouched) || []);
    const tierOf = {};
    const clash = (targets || []).find(t => { const k = t.connectionId; if (tierOf[k] && tierOf[k] !== t.tier) return true; tierOf[k] = t.tier; return false; });
    if (clash) { pushToast && pushToast('Nothing saved: ' + clash.connectionId + ' has two tiers in the list. Use one tier for each connection.'); return; }
    const byConn = new Map();
    (targets || []).filter(t => !untouched.has(t.connectionId)).forEach(t => {
      const dbs = (t.databases && t.databases.length) ? t.databases : ['*'];
      const ex = byConn.get(t.connectionId);
      if (!ex) byConn.set(t.connectionId, { connectionId: t.connectionId, databases: dbs.includes('*') ? ['*'] : [...dbs], tier: t.tier, expiresAt: t.expiresAt || null });
      else {
        ex.tier = qhMaxTier(ex.tier, t.tier);
        ex.databases = (ex.databases.includes('*') || dbs.includes('*')) ? ['*'] : [...new Set([...ex.databases, ...dbs])];
        // An expiry is a limit like the other two, so it collapses the same way:
        // the more permissive of the pair wins, and no date outlives any date.
        ex.expiresAt = (!ex.expiresAt || !t.expiresAt) ? null : (new Date(t.expiresAt) > new Date(ex.expiresAt) ? t.expiresAt : ex.expiresAt);
      }
    });
    const desired = [...byConn.values()];
    const keep = new Set(desired.map(d => d.connectionId));
    const mine = grants.filter(g => g.subjectType === subjectType && g.subject === subject);
    const gone = mine.filter(g => !keep.has(g.connectionId) && !untouched.has(g.connectionId));
    const jobs = desired.map(d => qhApi.adminAddGrant({ subjectType, subject, connectionId: d.connectionId, databases: d.databases.includes('*') ? null : d.databases, tier: d.tier, expiresAt: d.expiresAt || null }))
      .concat(gone.map(g => qhApi.adminDelGrant(g.id)));
    Promise.allSettled(jobs).then(rs => {
      loadGrants(); loadAudit();
      const asked = rs.filter(x => x.status === 'rejected' && x.reason && x.reason.asked).length;
      const bad = rs.filter(x => x.status === 'rejected').length - asked;
      if (asked && !bad) { pushToast && pushToast(asked < rs.length ? (rs.length - asked) + ' done. ' + asked + (asked === 1 ? ' waits' : ' wait') + ' for a super-admin.' : QH_ASK_SENT); return; }
      pushToast && pushToast(bad ? ('Saved with ' + bad + ' error' + (bad === 1 ? '' : 's') + '.')
        : desired.length ? ('Access saved · ' + desired.length + ' connection' + (desired.length === 1 ? '' : 's') + '.')
        : untouched.size ? 'Access removed.' : 'All access removed.');
    });
  };
  // Edit a single grant = upsert the new one, then drop the old row if the
  // connection changed (add first, so a failure never leaves the subject with none).
  const updateGrant = (g) => {
    const dbs = (g.databases && g.databases.length && !g.databases.includes('*')) ? g.databases : null;
    qhApi.adminAddGrant({ subjectType: g.subjectType, subject: g.subject, connectionId: g.connectionId, databases: dbs, tier: g.tier, expiresAt: g.expiresAt || null })
      .then(res => (res && res.id && res.id !== g.id) ? qhApi.adminDelGrant(g.id) : null)
      .then(() => { loadGrants(); loadAudit(); pushToast && pushToast('Grant updated.'); })
      .catch(e => fail(e, 'Update failed.'));
  };
  // Move a grant's end in place, and pause or resume an auto-approve rule
  // (PATCH /admin/grants/{id}, PATCH /admin/auto-grants/{id}, 2026-10-23).
  // Both RETURN their promise and toast only on success: the caller prints a
  // refusal beside the row. A 409 means the grant or the rule ended while the
  // page was open, so the list is read again and shows it as ended.
  // `quiet` (2026-12-22): a bulk change on the Grants table writes one grant at
  // a time and says the result once, so it asks for no toast per grant.
  const extendGrant = (id, b) => qhApi.adminExtendGrant(id, { expiresAt: b.expiresAt || null, reason: b.reason || null })
    .then(r => { loadGrants(); loadAudit();
      if (!b.quiet) pushToast && pushToast(b.expiresAt ? 'Grant end date changed. It now ends ' + qhFmt(b.expiresAt) + '.' : 'Grant end date removed. It stays until someone revokes it.');
      return r; })
    .catch(e => { if (e && e.status === 409) loadGrants(); throw e; });
  // Change one grant in place from the Grants table (2026-12-22): its level,
  // its databases, or its end when it has ended. POST /admin/grants writes over
  // the grant of the same subject on the same connection. A person's grant is
  // one row. A team's grant rows are revoked and written again. `p` names only
  // what changes. The rest comes from the grant as listed. RETURNS the promise
  // and throws a refusal: the caller shows it beside the row.
  const changeGrant = (g, p) => {
    const dbs0 = p.databases !== undefined ? p.databases : g.databases;
    const dbs = (dbs0 && dbs0.length && !dbs0.includes('*')) ? dbs0 : null;
    return qhApi.adminAddGrant({ subjectType: g.subjectType, subject: g.subject, connectionId: g.connectionId, databases: dbs,
      tier: p.tier || g.tier, expiresAt: p.expiresAt !== undefined ? p.expiresAt : (g.expiresAt || null) })
      .then(r => { loadGrants(); loadAudit(); if (!p.quiet) pushToast && pushToast(p.say || 'Grant changed.'); return r; });
  };
  // Revoke and RETURN the promise, for the bulk Remove: it stops at the first
  // refusal and names the grant. `revokeGrant` above toasts a refusal itself.
  const removeGrant = (id) => qhApi.adminDelGrant(id).then(r => { loadGrants(); loadAudit(); return r; });
  const setAutoGrantEnabled = (id, enabled) => qhApi.adminSetAutoGrant(id, !!enabled)
    .then(r => { loadAuto(); loadAudit();
      if (!r || r.changed !== false) pushToast && pushToast(enabled ? 'Auto-approve rule resumed.' : 'Auto-approve rule paused. QueryHub kept the rule.');
      return r; })
    .catch(e => { if (e && e.status === 409) loadAuto(); throw e; });
  const updateAutoGrant = (g) => {
    qhApi.adminAddAutoGrant({ user: g.user, connectionId: g.connectionId, databaseId: g.databaseId, tier: g.tier, expiresAt: g.expiresAt || null })
      .then(() => qhApi.adminDelAutoGrant(g.id))
      .then(() => { loadAuto(); loadAudit(); pushToast && pushToast('Auto-approve grant updated.'); })
      .catch(e => fail(e, 'Update failed.'));
  };

  // Teams — create / edit / delete + membership. All audited server-side; the
  // team_members trigger DMs every added/removed member automatically.
  const addTeam = (t) => {
    qhApi.adminSaveTeam({ name: t.name, desc: t.desc, members: t.members || [] })
      .then(() => { loadTeams(); loadAudit(); pushToast && pushToast('Team created: ' + t.name + '.'); })
      .catch(e => fail(e, 'Create team failed.'));
  };
  const updateTeam = (t) => {
    qhApi.adminSaveTeam({ id: t.id, name: t.name, desc: t.desc, members: t.members || [] })
      .then(() => { loadTeams(); loadGrants(); loadAudit(); pushToast && pushToast('Team updated: ' + t.name + '.'); })
      .catch(e => fail(e, 'Update team failed.'));
  };
  const removeTeam = (id) => {
    qhApi.adminDelTeam(id).then(() => { loadTeams(); loadGrants(); loadAudit(); pushToast && pushToast('Team deleted.'); })
      .catch(e => fail(e, 'Delete team failed.'));
  };
  const setPersonTeams = (handle, teamIds) => {
    qhApi.adminSetPersonTeams(handle, teamIds || []).then(() => { loadTeams(); loadAudit(); pushToast && pushToast('Team membership updated.'); })
      .catch(e => fail(e, 'Update failed.'));
  };

  // Connections — the target-server registry. These three resolve to true or
  // false instead of rejecting, because the caller is a modal that has to
  // decide whether to close: chaining off a promise that was already handled
  // by `fail` would close the form on an error too.
  const addConnection = (payload) =>
    qhApi.adminCreateConnection(payload)
      .then(c => { loadConnections(); loadAudit();
        pushToast && pushToast('Connection "' + (c && c.name) + '" registered — disabled until you set credentials and enable it.');
        return true; })
      .catch(e => { fail(e, 'Create connection failed.'); return false; });
  // A host or port change keeps the stored logins only when the admin says so
  // (2026-11-20). The server asks with a 409 `confirmation_required`. That one
  // answer is not an error here: it resolves to { confirm: reasons } so the form
  // can ask, then send the patch again with `confirmCredentials: true`. Every
  // other error still goes to `fail` and resolves to false, as before.
  const updateConnection = (conn, patch) =>
    qhApi.adminUpdateConnection(conn, patch)
      .then(() => { loadConnections(); loadAudit(); pushToast && pushToast('Connection "' + conn + '" updated.'); return true; })
      .catch(e => {
        if (e && e.status === 409 && e.code === 'confirmation_required') {
          const list = (Array.isArray(e.reasons) ? e.reasons : String(e.message || '').split(/\r?\n+/))
            .map(x => String(x == null ? '' : x).trim()).filter(Boolean);
          return { confirm: list.length ? list : ['The host or port changes. The stored logins stay.'] };
        }
        fail(e, 'Update connection failed.'); return false;
      });
  // Delete has two success outcomes: gone, or kept-but-disabled because
  // history or live grants still point at it. The server decides which and
  // explains itself in `reason`; show that rather than a generic "deleted".
  const removeConnection = (conn) =>
    qhApi.adminDeleteConnection(conn)
      .then(r => { loadConnections(); loadGrants(); loadAudit();
        pushToast && pushToast(r && r.deleted ? ('Connection "' + conn + '" deleted.') : ((r && r.reason) || ('Connection "' + conn + '" disabled.')));
        return true; })
      .catch(e => { fail(e, 'Delete connection failed.'); return false; });
  // Several connections at once (CODE 2026-09-23 §6b), all or nothing. A dry
  // run writes nothing, so it neither reloads nor toasts — it is the check the
  // bulk bar makes before it writes. A refusal (409) carries `e.refused`.
  const bulkConnections = (body) =>
    qhApi.adminBulkConnections(body).then(r => {
      if (body.dryRun) return r;
      loadConnections(); loadAudit();
      const n = (r && r.applied) || 0, cr = Object.keys(body.credentials || {});
      pushToast && pushToast(n + ' connection' + (n === 1 ? '' : 's') + ' '
        + (body.enabled === true ? 'enabled' : body.enabled === false ? 'disabled' : 'updated')
        + (cr.length ? ' · ' + cr.map(t => t.toUpperCase()).join('/') + ' credential set' : '') + '.');
      return r;
    });
  // A replica is nobody's target (CODE 2026-09-23 (e)): enabling it puts it back
  // in rotation for its primary's reads, and the toast says that, not "query it".
  // Grants on every server, and the super-admin-only switch (CODE 2026-10-06 (c)).
  // The block reads its own list (adminFleetGrants); these reject to the caller,
  // which prints the server's words beside the control.
  const addFleetGrant = (b) => qhApi.adminAddFleetGrant(b)
    .then(r => { loadAudit(); pushToast && pushToast('Read-only access to every server granted to ' + ((r && r.subjectName) || b.subject) + '.'); return r; });
  const revokeFleetGrant = (id, name, o) => qhApi.adminRevokeFleetGrant(id, o)
    .then(r => { loadAudit(); pushToast && pushToast('Access to every server revoked' + (name ? ' for ' + name : '') + '.'); return r; });
  const setSuperAdminOnly = (conn, on) => qhApi.adminSetSuperAdminOnly(conn, on)
    .then(r => { loadConnections(); loadAudit();
      if (r && r.changed !== false) pushToast && pushToast(on ? 'Only super-admins and grants that name it reach this connection now.' : 'Grants on every server reach this connection again.');
      return r; });
  // AI assistant and MCP clients per connection (2026-11-20). These reject to
  // the caller, like setSuperAdminOnly, so the form prints the server's words.
  const setAiAllowed = (conn, allowed) => qhApi.adminSetAiAllowed(conn, allowed)
    .then(r => { loadConnections(); loadAudit();
      if (!r || r.changed !== false) pushToast && pushToast(allowed ? 'The AI assistant can read this connection again.' : 'The AI assistant cannot read this connection now.');
      return r; });
  const setMcpAllowed = (conn, allowed) => qhApi.adminSetMcpAllowed(conn, allowed)
    .then(r => { loadConnections(); loadAudit();
      if (!r || r.changed !== false) pushToast && pushToast(allowed ? 'MCP clients can see and query this connection again.' : 'MCP clients cannot see or query this connection now.');
      return r; });
  const setConnectionEnabled = (conn, on) =>
    qhApi.adminUpdateConnection(conn, { enabled: !!on })
      .then(() => { loadConnections(); loadAudit();
        const row = (connections || []).find(c => c.id === conn || c.name === conn);
        pushToast && pushToast(row && row.replicaOf
          ? (on ? conn + ' is back in rotation — read-only queries on ' + row.replicaOf + ' can run there.'
                : conn + ' is out of rotation — read-only queries on ' + row.replicaOf + ' run on the primary.')
          : 'Connection "' + conn + '" ' + (on ? 'enabled — developers with a grant can query it now.' : 'disabled.'));
        return true; })
      .catch(e => { fail(e, (on ? 'Enable' : 'Disable') + ' failed.'); return false; });

  // System configuration: write the changed bot_config keys for real (PUT
  // /admin/config), then refresh from the server + re-pull the audit log.
  // `changes` is a flat { key: value } of only what the user edited.
  const saveConfig = (changes) => {
    qhApi.adminConfigSave(changes)
      .then(r => { setConfig(r.config || { groups: [], values: {} }); loadAudit();
        const n = r && r.applied != null ? r.applied : Object.keys(changes || {}).length;
        pushToast && pushToast(n ? ('Configuration saved · ' + n + ' change' + (n === 1 ? '' : 's') + ' applied fleet-wide.')
          : 'No changes to save.'); })
      .catch(e => fail(e, 'Save failed.'));
  };

  // A read replica is a row of the registry, not a target anyone picks (CODE
  // 2026-09-23 (e)): a read-only query on a primary with a healthy replica runs
  // there by itself. So `connections` — what every picker, form and grant list
  // reads — is primaries only, and `connectionRows` is the whole registry for
  // the one screen that manages it.
  const primaries = (connections || []).filter(c => !c.replicaOf);
  return {
    queue, manualRuns, changeRequests, loadChanges, decideChange, withdrawChange, grants, grantsState, autoGrants, autoMaxDays, autoRequests, scopes, roles, rolesState, rolesEnforced, maskExemptions, maskMeta, people, teams, endpointReqs, accessDefaultDays, feedback, audit, metrics, connections: primaries, connectionRows: connections, killSwitch, config, peopleSync, peopleSyncState, loadPeopleSync, pushToast,
    loadError, loading, reload: reloadAll,
    decide, decideBundle, batchApprove, approveBundle, toggleKill, killHistory,
    addGrant, updateGrant, revokeGrant, setSubjectGrants, extendGrant, changeGrant, removeGrant, setAutoGrantEnabled,
    effectiveAccess, teamEffectiveAccess, copyAccess, resolvePerson, addPerson, setRowLimit, clearRowLimit,
    addAutoGrant, addAutoGrants, updateAutoGrant, revokeAutoGrant, decideAutoRequest, closeManualRun,
    reloadGrants: loadGrants,
    saveScope, removeScope, decideEndpoint, matchEndpoint, askEndpoint, saveConfig,
    addRole, updateRole, removeRole,
    addMaskExemption, setMaskExemptionEnabled, removeMaskExemption, updateMaskExemption, retireMaskExemption, maskCatalog, maskPreview,
    addTeam, updateTeam, removeTeam, setPersonTeams,
    addConnection, updateConnection, removeConnection, setConnectionEnabled, bulkConnections,
    reloadConnections: loadConnections,
    addFleetGrant, revokeFleetGrant, setSuperAdminOnly, setAiAllowed, setMcpAllowed,
  };
}

// The target of an approver role row with its database scope (2026-12-04).
// The server sends `scopeDatabase` (a name or null) and `exceptDatabases` (a
// list). "main-db / kyc" is one database. "main-db, except kyc" is every
// database but those. A row without them reads as the whole connection.
function qhRoleTargetText(target, r) {
  const t = String(target == null ? '' : target);
  const db = r && r.scopeDatabase;
  if (db) return t + ' / ' + db;
  const ex = (r && r.exceptDatabases) || [];
  return ex.length ? t + ', except ' + ex.join(', ') : t;
}

Object.assign(window, { useAdminState, qhQueueBundleComplete, qhAgo, qhFmt, qhIso, qhGrantTarget, qhGrantDbNames, qhGrantAutoSay, qhMaxTier, qhRoleTargetText, QH_METRICS });
