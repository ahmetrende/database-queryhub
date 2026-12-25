// QueryHub Admin — panel shell (nav) + Approvals + Kill switch.
// The separate DDL escalations screen was removed 2026-09-22 (§8): DDL requests
// sit in the approval queue, flagged, carrying everything that screen carried.
const { useState: useAdm } = React;

const AdminIcons = {
  approvals: () => <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><path d="M9 11l3 3L22 4"/><path d="M21 12v7a2 2 0 01-2 2H5a2 2 0 01-2-2V5a2 2 0 012-2h11"/></svg>,
  ddl: () => <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><path d="M12 2l9 4.5v5c0 5-3.8 8.5-9 10-5.2-1.5-9-5-9-10v-5L12 2z"/><path d="M12 8v4M12 16h.01"/></svg>,
  grants: () => <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><path d="M16 21v-2a4 4 0 00-4-4H6a4 4 0 00-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 11l-3 3-2-2"/></svg>,
  auto: () => <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><path d="M13 2L3 14h7l-1 8 10-12h-7z"/></svg>,
  scopes: () => <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/></svg>,
  teams: () => <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><path d="M17 21v-2a4 4 0 00-4-4H5a4 4 0 00-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M23 21v-2a4 4 0 00-3-3.87M16 3.13a4 4 0 010 7.75"/></svg>,
  conns: () =><svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7"><ellipse cx="12" cy="6" rx="7" ry="3"/><path d="M5 6v12c0 1.7 3.1 3 7 3s7-1.3 7-3V6"/></svg>,
  roles: () => <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><circle cx="9" cy="8" r="3.4"/><path d="M3 20v-1.5A4.5 4.5 0 017.5 14h3"/><path d="M17.5 12.5l1.4 2.9 3.1.4-2.3 2.2.6 3.1-2.8-1.5-2.8 1.5.6-3.1-2.3-2.2 3.1-.4z"/></svg>,
  mask: () => <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><path d="M1.5 12S5 5.5 12 5.5c2 0 3.7.5 5.1 1.3M22.5 12S19 18.5 12 18.5c-2 0-3.7-.5-5.1-1.3"/><path d="M9.9 9.9a3 3 0 104.2 4.2"/><path d="M3 3l18 18"/></svg>,
  audit: () => <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><path d="M14 2H6a2 2 0 00-2 2v16a2 2 0 002 2h12a2 2 0 002-2V8z"/><path d="M14 2v6h6M8 13h8M8 17h5"/></svg>,
  metrics: () => <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><path d="M3 3v18h18"/><path d="M7 14l3-3 3 3 5-6"/></svg>,
  feedback: () => <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><path d="M21 15a2 2 0 01-2 2H7l-4 4V5a2 2 0 012-2h14a2 2 0 012 2z"/></svg>,
  kill: () => <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><path d="M18.4 6.6a9 9 0 11-12.8 0M12 2v10"/></svg>,
  effective: () => <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><circle cx="11" cy="11" r="7"/><path d="M21 21l-4.3-4.3"/><path d="M8.5 11l1.8 1.8L14 9"/></svg>,
  ai: () => <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><path d="M12 3l1.8 4.7L18.5 9.5l-4.7 1.8L12 16l-1.8-4.7L5.5 9.5l4.7-1.8z"/><path d="M19 15l.8 2.2L22 18l-2.2.8L19 21l-.8-2.2L16 18l2.2-.8z"/></svg>,
  config: () => <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><path d="M4 6h10M18 6h2M4 12h2M10 12h10M4 18h7M15 18h5"/><circle cx="16" cy="6" r="2"/><circle cx="8" cy="12" r="2"/><circle cx="13" cy="18" r="2"/></svg>,
  peoplesync: () => <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><circle cx="9" cy="8" r="3.2"/><path d="M3 19c.8-3.2 3.1-5 6-5s5.2 1.8 6 5"/><path d="M16 4.5a6 6 0 015 4.5M21 13.5a6 6 0 01-3.5 3.8"/><path d="M21 6.5V9h-2.5"/></svg>,
  sessions: () => <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><path d="M22 12h-4l-3 8-6-16-3 8H2"/></svg>,
};

const QH_ADMIN_SECTIONS = ['inbox', 'kill', 'effective', 'grants', 'auto', 'scopes', 'teams', 'roles', 'mask', 'conns', 'audit', 'metrics', 'feedback', 'config', 'ai', 'sessions', 'peoplesync'];
// Deep-link support: the admin section lives in the URL as #admin/<section>.
// Which door a request came through. Two values existed when this was written
// and the chip coerced everything to them — `web`, or else Slack — so a third
// surface would have been labelled Slack on the one field whose whole job is to
// say where the request came from. The value is rendered as itself now; an
// unstyled chip for an unfamiliar origin is the honest answer, and the base
// `.qh-origin-chip` rule already covers it.
const QH_ORIGIN_WHERE = { web: 'the web app', slack: 'Slack', idp: 'the IdP portal', cli: 'the qh command' };
function qhOriginKey(o) { return String(o || 'slack').toLowerCase(); }
function qhOriginWhere(o) {
  const k = qhOriginKey(o);
  return QH_ORIGIN_WHERE[k] || k;
}

// The admin level a section needs (2026-10-23, PLA-1592 U4a and U13). 'dba' is
// the DBA level of GET /me `admin.isDba`: a super-admin, or an admin role with
// no end date on every connection. 'super' is a super-admin only. A section not
// listed opens for every admin. The server enforces the same levels. The nav
// only stops a click that the server would refuse.
const QH_ADMIN_NEED = { effective: 'dba', conns: 'dba', grants: 'super', auto: 'super', scopes: 'super', teams: 'super', mask: 'super', config: 'super', ai: 'super', sessions: 'super', peoplesync: 'super' };
// 'super' | 'dba' | 'admin'. `isDba` is false when /me does not send it, so an
// older server gives a DBA the same nav as before, never a wider one.
function qhAdminLevel(user) {
  if (user && user.role === 'super') return 'super';
  return user && user.isDba === true ? 'dba' : 'admin';
}
// The pages where a Jr DBA asks and a super-admin approves. The same list as
// the pages of admin_changes.ROUTES on the server.
const QH_ADMIN_ASK = ['grants', 'auto', 'scopes', 'teams', 'roles', 'config'];
function qhAsksForChange(id, user) {
  return !!(user && user.level === 'jr_dba') && QH_ADMIN_ASK.indexOf(id) >= 0;
}
function qhAdminCanOpen(id, user) {
  // An admin with a DDL ceiling does not open the Roles page (capped_admin.py).
  if (id === 'roles' && user && user.level === 'capped') return false;
  // A Jr DBA opens these pages and asks for a change (qh-admin-changes.jsx).
  if (qhAsksForChange(id, user)) return true;
  const need = QH_ADMIN_NEED[id], lv = qhAdminLevel(user);
  if (!need) return true;
  return need === 'super' ? lv === 'super' : lv === 'super' || lv === 'dba';
}
function qhFailingConnCount(rows) {
  return (rows || []).filter(c => !c.deleted && !!c.health && !c.health.ok).length;
}
function qhAdminLockReason(id) {
  if (id === 'roles') return 'Your admin role does not open this page';
  return QH_ADMIN_NEED[id] === 'dba' ? 'DBA or super-admin only' : 'Super-admin only';
}
const QH_LOCK_ICON = <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round"><rect x="5" y="11" width="14" height="9" rx="2"/><path d="M8 11V8a4 4 0 018 0v3"/></svg>;

function navFromAdminHash() {
  const m = (typeof location !== 'undefined' ? (location.hash || '') : '').match(/^#admin\/([a-z]+)/i);
  // A bookmark to the retired DDL screen or to the old approval queue lands on
  // Requests and approvals (2026-12-07), where both are now.
  if (m && (m[1].toLowerCase() === 'ddl' || m[1].toLowerCase() === 'approvals')) return 'inbox';
  return m && QH_ADMIN_SECTIONS.indexOf(m[1].toLowerCase()) !== -1 ? m[1].toLowerCase() : null;
}

// Opens in the caller's REAL role (CODE 2026-09-23 (j) §1): the "Viewing as"
// DBA / Super-admin switch was never used, and the server enforces the scope
// whatever it said. `user.role` from GET /me is 'super' or 'dba' here.
// `onOpenSql({ conn, db, sql })` opens a new editor tab. Only Sessions uses it.
// Without it, Sessions copies the statement instead.
function AdminPanel({ st, user, modeEntry, onOpenSql }) {
  const [nav, setNav] = useAdm(() => navFromAdminHash() || 'inbox');
  // One badge for every request that waits for this admin (2026-12-07): queries,
  // DDL to run by hand, access requests and auto-approve window requests. The
  // Connections and Auto-approve rows carry no request badge any more.
  const pendCount = qhInboxCount(st);
  // Failing connections, from the health the state hook already loads. A
  // deleted one does not count. Replica rows count too (`connectionRows`).
  const failingConns = qhFailingConnCount(st.connectionRows || st.connections);

  const groups = [
    { label: 'Review', items: [
      ['inbox', 'Requests and approvals', AdminIcons.approvals, pendCount],
      ['kill', 'Kill switch', AdminIcons.kill, null],
    ]},
    { label: 'Access', items: [
      // First in the group: "what can this person reach" is the question the
      // other Access screens are each a third of the answer to.
      ['effective', 'Effective access', AdminIcons.effective, null],
      ['grants', 'Grants', AdminIcons.grants, null],
      ['auto', 'Auto-approve', AdminIcons.auto, null],
      ['scopes', 'Admin scopes', AdminIcons.scopes, null],
      ['teams', 'Teams', AdminIcons.teams, null],
      // Any admin may READ Roles: GET /admin/roles needs any admin, the writes
      // need a super-admin. An admin who cannot find out who approves their
      // team's requests asks in Slack instead.
      ['roles', 'Roles', AdminIcons.roles, null],
      // Super-admin only: this is the one screen whose whole purpose is to
      // reduce protection.
      ['mask', 'Masking exemptions', AdminIcons.mask, null],
      ['conns', 'Connections', AdminIcons.conns, null],
    ]},
    { label: 'Insights', items: [
      ['audit', 'Audit log', AdminIcons.audit, null],
      ['metrics', 'Metrics', AdminIcons.metrics, null],
      ['feedback', 'Feedback', AdminIcons.feedback, null],
      // Super-admin only: the screen shows the query text of every session.
      ['sessions', 'Sessions', AdminIcons.sessions, null],
    ]},
    { label: 'System', items: [
      ['config', 'System configuration', AdminIcons.config, null],
      // Super-admin only: the screen holds the API keys of the AI assistant.
      ['ai', 'AI assistant', AdminIcons.ai, null],
      // Super-admin only: the screen decides team removals. The badge is the
      // removal list that waits for a super-admin.
      ['peoplesync', 'People sync', AdminIcons.peoplesync, (st.peopleSync && st.peopleSync.hold) ? 1 : null],
    ]},
  ];

  const isSuper = qhAdminLevel(user) === 'super';
  // A DBA opens the kill switch, Effective access and Connections (read-only).
  // A section this admin cannot open is a LOCKED row, not a missing one
  // (2026-10-23, design takeaway 3), so they know it exists and who opens it.
  const visibleNav = (id) => qhAdminCanOpen(id, user);
  const curNav = visibleNav(nav) ? nav : 'inbox';

  // Keep the URL in sync so an admin section is linkable/bookmarkable
  // (e.g. #admin/audit). Client-only — no backend involved.
  //
  // PUSH on a move, REPLACE only on the first pass. This used replaceState
  // unconditionally, which meant walking the admin panel created no history
  // at all: Back skipped every section and left QueryHub entirely, landing
  // on the sign-in page. The first pass is different — it is a NORMALISATION
  // (arriving with no hash, or asking for a section this admin may not open),
  // and an entry there would make Back a no-op that looks broken.
  //
  // Back itself is safe from re-pushing: it changes the hash, `onHash` below
  // sets the state, and this effect then finds the hash already correct.
  const navFirst = React.useRef(true);
  React.useEffect(() => {
    const want = '#admin/' + curNav;
    // `#admin/effective?person=<id>` is the same section with a person named.
    if ((location.hash || '').split('?')[0] !== want) {
      // A child's effects run BEFORE its parent's, so on the crossing from the
      // editor this runs ahead of App's '#admin' push and the hash is still the
      // editor's. Replacing it then overwrote the editor's entry, and Back
      // stayed in the panel. First pass replaces only an '#admin…' hash (a deep
      // link, or App's push already made); from anywhere else it pushes.
      if (navFirst.current && (location.hash || '').indexOf('#admin') === 0) history.replaceState(null, '', want);
      else history.pushState(null, '', want);
    }
    navFirst.current = false;
  }, [curNav]);
  React.useEffect(() => {
    const onHash = () => { const n = navFromAdminHash(); if (n) setNav(n); };
    window.addEventListener('hashchange', onHash);
    return () => window.removeEventListener('hashchange', onHash);
  }, []);

  return (
    <div className="qh-admin">
      <nav className="qh-anav">
        {modeEntry}
        {groups.map(g => {
          const navBtn = ([id, label, Icon, count]) => {
            if (!visibleNav(id)) {
              // aria-disabled, not disabled: the row stays in the tab order and
              // keeps its title, so a keyboard or screen-reader user learns the
              // reason too. The click does nothing.
              const why = qhAdminLockReason(id);
              return (
                <button key={id} type="button" className="qh-anav-item is-locked" aria-disabled="true" title={why}
                        aria-label={label + '. ' + why + '.'} onClick={(e) => e.preventDefault()}>
                  <Icon /><span className="qh-anav-text">{label}<span className="qh-anav-ask">Ask a super-admin</span></span>
                  <span className="qh-lock" aria-hidden="true">{QH_LOCK_ICON}</span>
                </button>
              );
            }
            return (
              <button key={id} className={'qh-anav-item' + (curNav === id ? ' is-active' : '')} onClick={() => setNav(id)}>
                <Icon /><span className="qh-anav-text">{label}</span>
                {id === 'conns' && failingConns > 0 && <span className="qh-anav-badge is-fail" title={failingConns + (failingConns === 1 ? ' connection is failing' : ' connections are failing')} aria-label={failingConns + ' failing'}>{failingConns}</span>}
                {count != null && count > 0 && <span className="qh-anav-badge">{count}</span>}
              </button>
            );
          };
          return (
            <div key={g.label} className="qh-anav-group">
              <div className="qh-anav-glabel">{g.label}</div>
              {g.items.map(navBtn)}
            </div>
          );
        })}
      </nav>

      <div className="qh-aview">
        {st.loadError && (
          <div className="qh-load-error" role="alert">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M10.3 3.9 1.8 18a2 2 0 001.7 3h17a2 2 0 001.7-3L14.7 3.9a2 2 0 00-3.4 0z"/><path d="M12 9v4M12 17h.01"/></svg>
            <span>Couldn't load admin data. Check your connection and try again.</span>
            <button className="qh-btn qh-btn-primary qh-btn-sm" disabled={st.loading} onClick={() => st.reload && st.reload()}>{st.loading ? 'Retrying…' : 'Retry'}</button>
          </div>
        )}
        {qhAsksForChange(curNav, user) && <div className="qh-askbar" role="note">{curNav === 'grants'
          ? 'You give read access (RO) to a person at once. A super-admin approves every other change here. Then Save asks you for a reason and sends the request.'
          : 'A super-admin approves each change that you make here. Save asks you for a reason and sends the request.'}</div>}
        {curNav === 'inbox' && <InboxView st={st} user={user} role={isSuper ? 'super' : 'dba'} />}
        {curNav === 'kill' && <KillView st={st} user={user} canWrite={qhAdminLevel(user) !== 'admin'} />}
        {curNav === 'effective' && <EffectiveAccessView st={st} user={user} />}
        {curNav === 'grants' && <GrantsView st={st} user={user} />}
        {curNav === 'auto' && <AutoView st={st} user={user} />}
        {curNav === 'scopes' && <ScopesView st={st} user={user} />}
        {curNav === 'teams' && <TeamsView st={st} user={user} />}
        {curNav === 'roles' && <RolesView st={st} user={user} canWrite={isSuper || qhAsksForChange('roles', user)} />}
        {curNav === 'mask' && <MaskingView st={st} user={user} />}
        {curNav === 'conns' && <ConnectionsView st={st} user={user} readOnly={!isSuper} />}
        {curNav === 'audit' && <AuditView st={st} />}
        {curNav === 'metrics' && <MetricsView st={st} />}
        {curNav === 'feedback' && <FeedbackView st={st} />}
        {curNav === 'config' && <SystemConfigView st={st} user={user} />}
        {curNav === 'ai' && <AiAdminView st={st} />}
        {curNav === 'sessions' && <AdminSessions st={st} onOpenSql={onOpenSql} />}
        {curNav === 'peoplesync' && <AdminPeopleSync st={st} />}
        {/* Last on purpose: overlays share one z-index, so the later one is on top.
            A form can be a dialog itself (Add person), and this one must cover it. */}
        <QhAskChangeHost onSent={st.loadChanges} />
      </div>
    </div>
  );
}

// ---------- Approvals ----------
// The checkbox is a SIBLING of the select control, not a child of it: a
// <label>/<input> nested inside a <button> is invalid HTML with undefined
// assistive-tech behaviour, and it made the card's accessible name the entire
// concatenated submitter + tier + SQL body. Now the control announces who
// submitted what, at which tier, against which target, and the SQL is read as
// content instead of as part of the name.
const QCHK = <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="3.2" strokeLinecap="round" strokeLinejoin="round"><path d="M20 6L9 17l-5-5"/></svg>;
// Batch approve takes only what is on screen, and never a schema change
// (operator decision, 2026-11-18). Before this, "Select all" took every queue
// item, also the items that the DDL filter hid, and "Approve N" approved them
// unseen. A DDL request is approved one by one, as in the IdP.
function qhQueueIsDdl(it) { return !!(it && (it.escalate || it.tier === 'DDL')); }
// The ids that "Select all" may take: the cards on screen, without DDL.
function qhQueueBatchIds(shown) {
  return (shown || []).filter(x => !qhQueueIsDdl(x)).map(x => x.id);
}
// Keep only the selected ids that are still allowed. The same array comes
// back when nothing drops, so a state update does not render again.
function qhQueuePrune(checked, allowed) {
  const keep = (checked || []).filter(id => (allowed || []).indexOf(id) >= 0);
  return keep.length === (checked || []).length ? checked : keep;
}
// The line under the batch bar. It names the DDL cards that stay out.
function qhQueueBatchNote(ddlLeftOut) {
  const base = 'Selects only the requests shown. Schema changes (DDL) are approved one by one.';
  if (!ddlLeftOut) return base;
  return base + ' ' + ddlLeftOut + (ddlLeftOut === 1 ? ' DDL request is' : ' DDL requests are') + ' not in the selection.';
}

// The chips of one query request: where it came from, the AI mark, the default
// schema, its place in a batch and PII. The inbox shows them in the detail
// head (2026-12-07). They were on the queue card before.
function QhQueryChips({ it }) {
  return (
    <div className="qh-inbox-chips">
      <span className={'qh-origin-chip o-' + qhOriginKey(it.origin)} title={'Submitted via ' + qhOriginWhere(it.origin)}>{qhOriginKey(it.origin)}</span>
      {/* The requester wrote this SQL with the AI assistant. A mark only:
          the approval rule is the same. */}
      {it.aiAssisted && <span className="qh-ai-chip" title="The requester wrote this SQL with the AI assistant">AI</span>}
      {/* Unqualified names in this SQL resolve to this schema first, so
          the approver reads the SQL with it. */}
      {it.defaultSchema && <span className="qh-dschema-chip" title="Default schema for unqualified names">schema {it.defaultSchema}</span>}
      {/* Inside a batch the chip says WHICH one: `bundlePosition` /
          `bundleSize` (GET /admin/queue, 2026-08-20). For a migration the
          place in the batch is the only thing that matters. */}
      {it.bundleId && <span className="qh-bundle-chip" title={'Bundle ' + it.bundleId}>{it.bundlePosition ? it.bundlePosition + ' of ' + (it.bundleSize || '?') : 'bundle'}</span>}
      {(it.piiCols || []).length > 0 && <span className="qh-qpii" title={it.piiCols.join(', ')}>PII</span>}
    </div>
  );
}

// The keys of the review screens act only when focus is not in a field, no
// dialog is open, no modifier is down and the key is not held (OS key repeat).
// Returns the key in lower case, or null when the key must do nothing.
function qhAdminKeyOf(e) {
  if (!e || e.ctrlKey || e.metaKey || e.altKey || e.defaultPrevented || e.repeat) return null;
  const t = e.target || {};
  const tag = String(t.tagName || '').toUpperCase();
  if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || t.isContentEditable) return null;
  if (typeof document !== 'undefined' && document.querySelector('[role="dialog"], [aria-modal="true"], .qh-modal-back')) return null;
  return String(e.key || '').toLowerCase();
}

// ---------- Waiting for a DBA to run by hand (CODE 2026-09-23 §5) ----------
// DDL the bot handed over because it may not run it itself: a role without
// the attribute, "must be owner". It is past deciding (it was approved). What
// is missing is a person with the right role at a prompt. The card is the next
// step: copy it, run it, say how it went. Marking it failed needs a reason.
// The server refuses one without. One card per row of Requests and approvals.
function QhManualRunCard({ st, it, onClosed }) {
  const [failing, setFailing] = useAdm(false);   // the failure reason is being typed
  const [why, setWhy] = useAdm('');
  const [busy, setBusy] = useAdm(false);
  const [err, setErr] = useAdm(null);
  const close = (completed) => {
    if (busy) return;
    setBusy(true); setErr(null);
    st.closeManualRun(it.id, completed, completed ? null : why.trim())
      .then(() => { setBusy(false); setFailing(false); setWhy(''); onClosed && onClosed(it.id); })
      .catch(e => { setBusy(false); setErr((e && e.message) || 'Not saved.'); });
  };
  const copy = () => {
    const said = (ok) => st.pushToast && st.pushToast(ok ? 'SQL copied.' : 'Could not copy — select the SQL and copy it by hand.');
    try { navigator.clipboard.writeText(it.sql || '').then(() => said(true), () => said(false)); } catch (e) { said(false); }
  };
  const who = qhPersonName((it.requester || {}).name) || (it.requester || {}).slackId || 'The requester';
  // The stored text has no password in it (§5). Say so before the DBA
  // pastes a placeholder into a prompt as if it were one.
  const hidden = qhRedactedAt(it.sql || '').length > 0;
  return (
    <div className="qh-mrun">
      <div className="qh-mrun-top">
        <span className="qh-mrun-who">{who}</span>
        <TierBadge tier={it.tier} sm />
        <span className="qh-mrun-target">{it.connectionId}/{it.databaseId}</span>
        <span className="qh-mrun-when" title={it.escalatedAt || ''}>{qhAgo(it.escalatedAt || it.createdAt)}</span>
      </div>
      <div className="qh-mrun-line">Approved. The bot could not run it. A DBA runs it manually, then marks it done or failed.</div>
      <pre className="qh-mrun-sql" dangerouslySetInnerHTML={{ __html: qhHighlight(it.sql || '') }} />
      {it.refusal && <div className="qh-mrun-line">The database refused the bot: <span className="qh-mono">{it.refusal}</span></div>}
      {hidden && <div className="qh-mrun-line is-warn">QueryHub hid the password when it stored this. Agree it with {who.split(' ')[0]} before you run it.</div>}
      {it.reason && <div className="qh-mrun-reason">“{it.reason}”</div>}
      {failing && <input className="qh-input qh-input-sm qh-mrun-why" autoFocus placeholder="Why it could not be run (required)" value={why}
        onChange={e => { setWhy(e.target.value); setErr(null); }}
        onKeyDown={e => { if (e.key === 'Enter' && why.trim()) close(false); if (e.key === 'Escape') setFailing(false); }} />}
      {err && <div className="qh-roleform-err">{err}</div>}
      <div className="qh-mrun-acts">
        <button className="qh-btn qh-btn-ghost qh-btn-sm" onClick={copy}>Copy SQL</button>
        <div className="qh-flex1" />
        {failing
          ? <><button className="qh-btn qh-btn-ghost qh-btn-sm" onClick={() => setFailing(false)}>Cancel</button>
              <button className="qh-btn qh-btn-danger qh-btn-sm" disabled={!why.trim() || busy} onClick={() => close(false)}>Mark failed</button></>
          : <><button className="qh-btn qh-btn-ghost qh-btn-sm" disabled={busy} onClick={() => { setFailing(true); setWhy(''); setErr(null); }}>Mark failed</button>
              <button className="qh-btn qh-btn-primary qh-btn-sm" disabled={busy} onClick={() => close(true)}>Mark done</button></>}
      </div>
    </div>
  );
}

// "Expires in 12 min" for a request that carries `expiresAt`. '' for null or
// an unreadable time, so nothing shows when there is nothing to say.
function qhExpiresIn(iso, now) {
  if (!iso) return '';
  const t = new Date(iso).getTime();
  if (isNaN(t)) return '';
  const s = Math.floor((t - (now == null ? Date.now() : now)) / 1000);
  if (s <= 0) return 'Expired';
  const m = Math.max(1, Math.round(s / 60));
  if (m < 60) return 'Expires in ' + m + ' min';
  const h = Math.floor(m / 60);
  if (h < 48) return 'Expires in ' + h + ' h';
  return 'Expires in ' + Math.floor(h / 24) + ' d';
}
const QH_HOLD_RANK = { RO: 1, RW: 2, DDL: 3 };
// The highest live personal grant the requester holds on the request's
// connection, as "RW on orders". null when the grants list shows none.
function qhRequesterHolds(it, grants, now) {
  const sub = it.submitter || {};
  const ids = [sub.slackId, sub.name].filter(Boolean);
  const t = now == null ? Date.now() : now;
  let best = null;
  (grants || []).forEach(g => {
    if (g.subjectType !== 'user' || ids.indexOf(g.subject) < 0) return;
    if (g.connectionId !== it.connectionId) return;
    if (g.expiresAt && new Date(g.expiresAt).getTime() <= t) return;
    const dbs = Array.isArray(g.databases) ? g.databases : ['*'];
    if (dbs.indexOf('*') < 0 && dbs.indexOf(it.databaseId) < 0) return;
    if (!best || (QH_HOLD_RANK[g.tier] || 0) > (QH_HOLD_RANK[best.tier] || 0)) best = g;
  });
  if (!best) return null;
  return best.tier + ' on ' + (best.databases && best.databases.indexOf('*') < 0 ? it.databaseId : 'every database on ' + it.connectionId);
}

// The History tab: the 50 newest decisions on requests. QueryHub keeps no
// separate decision list, so it reads the audit trail (requests, decided).
// An existing call only: qhApi.adminAuditSearch. No server change.
const QH_APPROVALS_HISTORY_LIMIT = 50;
function qhApprovalsHistoryRows(rows) {
  return (rows || []).slice()
    .sort((a, b) => Date.parse(b.time) - Date.parse(a.time))
    .slice(0, QH_APPROVALS_HISTORY_LIMIT);
}
function qhApprovalsDecider(a) {
  if (!a) return '';
  if (a.kind === 'auto') return 'Auto-approver';
  return a.name ? qhPersonName(a.name) : (a.handle || '');
}
function QhApprovalsHistory() {
  const [rows, setRows] = useAdm(null);
  const [failed, setFailed] = useAdm(false);
  React.useEffect(() => {
    let live = true;
    window.qhApi.adminAuditSearch({ categories: ['requests'], effects: ['decided'], limit: QH_APPROVALS_HISTORY_LIMIT })
      .then(r => { if (live) setRows(qhApprovalsHistoryRows(r && r.rows)); })
      .catch(() => { if (live) { setFailed(true); setRows([]); } });
    return () => { live = false; };
  }, []);
  if (rows === null) return <div className="qh-aempty"><div>Loading…</div></div>;
  if (failed) return <div className="qh-aempty"><div>Could not load the decisions.</div></div>;
  if (!rows.length) return <div className="qh-aempty"><div>No decisions yet.</div></div>;
  return (
    <div className="qh-qhistory">
      {rows.map(r => {
        const q = r.request || {};
        const note = q.decisionNote;
        return (
          <div key={r.id} className="qh-qcard qh-qhistory-row">
            <div className="qh-qcard-main">
              <div className="qh-qcard-top">
                <span className="qh-qname">{r.actionLabel || r.action}</span>
                {q.tier && <TierBadge tier={q.tier} sm />}
                <span className="qh-aview-sub">{qhAgo(r.time)}</span>
              </div>
              <div className="qh-aview-sub">
                By {qhApprovalsDecider(r.actor)}
                {q.requester ? ' · Requester ' + qhPersonName(q.requester) : ''}
                {q.connection ? ' · ' + q.connection + (q.database ? '/' + q.database : '') : (r.target ? ' · ' + r.target : '')}
              </div>
              {note && <div className="qh-aview-sub">Note: {note}</div>}
            </div>
          </div>
        );
      })}
    </div>
  );
}

// The "Used by" value of the DDL box: what uses each object that the request
// drops or alters, read at submit (`ddlDependents`). Null means QueryHub did
// not check, and the box SAYS so. An empty box would read as "nothing uses it".
function QhDdlUsedBy({ deps }) {
  if (!deps || !Array.isArray(deps.objects)) {
    return <span className="qh-ddlbox-miss">not checked</span>;
  }
  return (
    <div className="qh-ddlbox-used">
      {deps.objects.map((o, i) => {
        const list = o.dependents || [];
        return (
          <div key={o.name + ':' + i} className="qh-ddlbox-obj">
            <b>{o.name}</b>
            {!o.found ? <span className="qh-ddlbox-miss">: object not found</span>
              : (list.length === 0 && !o.more) ? <span className="qh-ddlbox-miss">: nothing found that uses it</span>
              : (
                <>
                  {o.cascade && <span className="qh-ddlbox-warn">: CASCADE drops these too</span>}
                  <ul className="qh-ddlbox-deps">
                    {list.map((d, j) => (
                      <li key={j}>{d.kind} <b>{d.name}</b>{d.detail ? <span className="qh-ddlbox-detail"> {d.detail}</span> : null}</li>
                    ))}
                    {o.more > 0 && <li className="qh-ddlbox-detail">and {o.more} more</li>}
                  </ul>
                </>
              )}
          </div>
        );
      })}
      {!deps.bodiesChecked && <div className="qh-ddlbox-note">Code inside function bodies is not checked.</div>}
    </div>
  );
}

// The detail of one query request in Requests and approvals (2026-12-07). It
// was the right half of the old approval queue, with the same rules: the
// note, the approve step of a schema change, the bundle approve, the kill
// switch and the keys A, D and C. `items` is the pending queue without the
// rows that were just decided. `onDecided(id)` tells the inbox to hide the
// row now, because the reload of the queue lands after this render.
function QhQueryDetail({ st, user, cur, items, onDecided }) {
  const [note, setNote] = useAdm('');
  const [noteMode, setNoteMode] = useAdm(null); // 'reject' | 'changes'
  const actor = user ? ('dba.' + user.name.split(' ')[0].toLowerCase()) : 'dba';

  // While the kill switch is on, every action that approves and runs is off.
  // The server refuses it too (409 kill_switch_on). Deny and Request changes
  // stay open. The state is `st.killSwitch.enabled`; a state that is missing
  // counts as off, and the server then has the last word.
  const killOn = !!(st.killSwitch && st.killSwitch.enabled);
  const killSay = killOn ? 'Kill switch is on. Resume queries first.' : null;

  // Deny and Request changes need a note of QH_NOTE_MIN characters. The first
  // click opens the note. The second click sends it. Until the note is long
  // enough, that button is disabled and its title says why.
  const noteChk = qhNoteCheck(note);
  // A note belongs to one request. A different card closes it, so a note
  // written for one submitter never goes to the next.
  const curId = cur ? cur.id : null;
  // The approve step of a schema change: { for, bundleId, targets, typed, note }.
  // `for` is the card it belongs to. A different card drops it, so typed
  // values never carry over. A step opened for the new card stays.
  const [aStep, setAStep] = useAdm(null);
  React.useEffect(() => {
    setNoteMode(null); setNote('');
    setAStep(s => (s && s.for === curId ? s : null));
  }, [curId]);
  const isSchema = qhQueueIsDdl(cur);
  const openStep = (rows, bundleId, forId) => {
    const targets = qhDdlTargets(rows);
    setNoteMode(null); setNote('');
    setAStep({ for: forId, bundleId: bundleId || null, targets, typed: targets.map(() => ''), note: '' });
  };
  const stepOk = !!(aStep && qhDdlTargetsTyped(aStep.targets, aStep.typed));
  const stepWhy = aStep ? qhDdlTypeWhy(aStep.targets, aStep.typed) : null;
  const stepOne = !!(aStep && aStep.for === curId && !aStep.bundleId);

  // The requester asks for a result without masking (a Jr DBA). Approve masks
  // it. The second button is a separate decision of a super-admin.
  const unmaskAsked = !!(cur && cur.unmaskAsked);
  const canUnmask = unmaskAsked && qhAdminLevel(user) === 'super';
  const act = (decision, unmasked) => {
    if (decision === 'approve' && killOn) return;
    // A schema change is never one click: the first Approve opens the step,
    // and the approve goes out only when every target is typed.
    if (decision === 'approve' && isSchema && !stepOne) { openStep([cur], null, cur.id); return; }
    if (decision === 'approve' && isSchema && !stepOk) return;
    if ((decision === 'reject' || decision === 'changes') && noteMode !== decision) { setAStep(null); setNoteMode(decision); return; }
    const sendNote = decision === 'approve' ? (stepOne ? aStep.note : '') : note;
    st.decide(cur.id, decision, actor, String(sendNote || '').trim() || undefined, ...(unmasked ? [true] : []));
    setNote(''); setNoteMode(null); setAStep(null);
    onDecided && onDecided(cur.id);   // hide it now, not when the reload lands
  };

  // A bundle with a schema change in it gets the same step, one input per
  // distinct DDL target. A bundle with no schema change approves in one
  // click, as before. This path sends no note: the batch approve carries none.
  const approveBundleStep = (bundleId) => {
    if (killOn) return;
    const rows = items.filter(x => x.bundleId === bundleId);
    if (!rows.some(qhQueueIsDdl)) { st.approveBundle(bundleId, actor); return; }
    if (aStep && aStep.bundleId === bundleId && aStep.for === curId) {
      if (stepOk) { st.approveBundle(bundleId, actor); setAStep(null); }
      return;
    }
    openStep(rows, bundleId, curId);
  };
  const stepBundle = !!(aStep && aStep.bundleId && cur && aStep.for === curId && aStep.bundleId === cur.bundleId);

  // Keyboard: A approve and run, D deny, C request changes. J and K belong to
  // the inbox list. Ignored while focus is in a field or a dialog is open
  // (`qhAdminKeyOf`). The handler is kept in a ref so the listener binds once
  // and always sees the current request. A held key is ignored too: after a
  // decision the next request takes the same key, so a repeat would decide
  // requests nobody looked at.
  const keyRef = React.useRef(null);
  keyRef.current = (e) => {
    const k = qhAdminKeyOf(e);
    if (cur && (k === 'a' || k === 'd' || k === 'c')) {
      act(k === 'a' ? 'approve' : k === 'd' ? 'reject' : 'changes');
      e.preventDefault();
    }
  };
  React.useEffect(() => {
    const on = (e) => keyRef.current && keyRef.current(e);
    document.addEventListener('keydown', on);
    return () => document.removeEventListener('keydown', on);
  }, []);
  const holds = cur ? qhRequesterHolds(cur, st.grants) : null;
  const expiresIn = cur ? qhExpiresIn(cur.expiresAt) : '';
  const viewAccess = () => {
    const id = (cur.submitter && cur.submitter.slackId) || '';
    if (id) location.hash = '#admin/effective?person=' + encodeURIComponent(id);
  };

  if (!cur) return null;
  return (
          <>
            <div className="qh-adetail-head">
              <div className="qh-adetail-who">
                <span className="qh-qavatar lg">{cur.submitter.initials}</span>
                <div>
                  <div className="qh-adetail-name">{qhPersonName(cur.submitter.name)}</div>
                  {/* The handle is appended only when the name above was derived from it — it is what an approver types into Slack, so it must stay readable somewhere. */}
                  <div className="qh-adetail-slack"><SlackMark size={12} />{qhIsHandleName(cur.submitter.name) ? cur.submitter.name + ' · ' : ''}{cur.submitter.slackId}{cur.submitter.trust != null ? ' · trust ' + cur.submitter.trust : ''}</div>
                  {holds && <div className="qh-adetail-holds">Requester holds: {holds}</div>}
                  {expiresIn && <div className="qh-adetail-expires">{expiresIn}</div>}
                  <QhQueryChips it={cur} />
                </div>
                <button type="button" className="qh-btn qh-btn-ghost qh-btn-sm qh-adetail-viewacc" onClick={viewAccess}>View access</button>
              </div>
              <div className="qh-adetail-target">
                <span className={'qh-env-dot env-' + cur.env} />
                <span className="qh-adetail-conn">{cur.connectionId}</span><span className="qh-target-slash">/</span><span>{cur.databaseId}</span>
                <TierBadge tier={cur.tier} />
                {/* Where it would run. An approver saying yes to a DDL on the
                    Huawei box is not saying yes to the same thing as on AWS. */}
                {qhHosting(cur) && (
                  <span className="qh-adetail-host" title={qhHostingFull(cur)}>
                    <img className="qh-prov-logo" src={qhProviderLogo(qhTags(cur).provider)} alt="" draggable={false} />
                    {qhHosting(cur)}
                  </span>
                )}
              </div>
            </div>

            <div className="qh-adetail-analysis">
              <div className="qh-astat"><div className="qh-astat-k">Classification</div><div className="qh-astat-v"><span className={'qh-sec-badge tier-' + cur.tier.toLowerCase()}><span className="qh-sec-dot" />{cur.tier}</span></div></div>
              <div className="qh-astat"><div className="qh-astat-k">Statements</div><div className="qh-astat-v">{cur.statements}</div></div>
              <div className="qh-astat"><div className="qh-astat-k">Est. impact</div><div className="qh-astat-v">{cur.tier === 'DDL' ? 'schema' : (cur.estRows != null ? '~' + cur.estRows + ' rows' : (cur.riskSummary || '—'))}</div></div>
              <div className="qh-astat"><div className="qh-astat-k">Tables</div><div className="qh-astat-v">{(cur.estTables || []).join(', ') || '—'}</div></div>
              <div className="qh-astat"><div className="qh-astat-k">Submitted</div><div className="qh-astat-v" title={cur.submittedAt || ''}>{cur.submittedAt ? qhFmt(cur.submittedAt) + ' · ' + qhAgo(cur.submittedAt) : '—'}</div></div>
            </div>

            {/* Everything the DDL escalations screen carried, on the request
                itself: why they hold schema rights, how long for, who gave
                them. A missing field is SAID missing — a blank here would read
                as "nothing to worry about" on the tier where that is least true. */}
            {(cur.escalate || cur.tier === 'DDL') && (() => {
              const el = cur.elevation || null;
              return (
                <div className="qh-ddlbox">
                  <div className="qh-ddlbox-h"><AdminIcons.ddl />Schema change — always reviewed by a person, never auto-approved</div>
                  <div className="qh-ddlbox-grid">
                    <div className="qh-ddlbox-k">DDL rights from</div>
                    <div className="qh-ddlbox-v">{!el ? <span className="qh-ddlbox-miss">not reported</span> : el.source === 'team' ? <>team <b>{el.team}</b></> : el.source === 'admin' ? <>their <b>admin role</b> — a fleet admin's own standing</> : 'their own grant'}</div>
                    <div className="qh-ddlbox-k">Why they hold it</div>
                    <div className="qh-ddlbox-v">{el && el.reason ? el.reason : <span className="qh-ddlbox-miss">no reason recorded</span>}</div>
                    <div className="qh-ddlbox-k">Lasts</div>
                    <div className="qh-ddlbox-v">{!el ? <span className="qh-ddlbox-miss">not reported</span> : el.expiresAt ? <>until <b>{qhFmt(el.expiresAt)}</b></> : el.source === 'admin' ? 'as long as they are an admin' : <span className="qh-ddlbox-warn">no end date — standing schema rights</span>}</div>
                    <div className="qh-ddlbox-k">Given by</div>
                    <div className="qh-ddlbox-v">{el && (el.grantedByName || el.grantedBy) ? <>{qhPersonName(el.grantedByName || el.grantedBy)}{el.grantedAt ? ' · ' + qhAgo(el.grantedAt) : ''}</> : <span className="qh-ddlbox-miss">not recorded</span>}</div>
                    {/* Only a DROP or ALTER has objects to check. A CREATE gets
                        no row, so "not checked" is not shown where nothing
                        could be checked. */}
                    {(cur.ddlDependents != null || /\b(DROP|ALTER)\b/i.test(cur.sql || '')) && (
                      <>
                        <div className="qh-ddlbox-k">Used by</div>
                        <div className="qh-ddlbox-v"><QhDdlUsedBy deps={cur.ddlDependents} /></div>
                      </>
                    )}
                  </div>
                </div>
              );
            })()}

            {cur.piiCols.length > 0 && (
              <div className="qh-adetail-pii">
                <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><rect x="4" y="10" width="16" height="10" rx="2"/><path d="M8 10V7a4 4 0 018 0v3"/></svg>
                Touches PII — masked on return: <b>{cur.piiCols.join(', ')}</b>
              </div>
            )}

            {unmaskAsked && (
              <div className="qh-adetail-pii qh-adetail-unmask" role="note">
                <span><b>The requester asks for unmasked data.</b> The normal approve button masks it.{canUnmask ? '' : ' Only a super-admin can approve unmasked data.'}</span>
              </div>
            )}

            <div className="qh-adetail-sqlwrap">
              <div className="qh-adetail-sqllabel">SQL</div>
              <pre className="qh-adetail-sql"><code dangerouslySetInnerHTML={{ __html: qhHighlight(cur.sql) }} /></pre>
            </div>

            {/* `justification` is the canonical field; `reason` is the legacy
                alias the queue still emits for one release. */}
            <div className="qh-adetail-reason"><span className="qh-reason-k">Reason</span>{cur.justification || cur.reason}</div>

            {cur.bundleId && (
              <div className="qh-bundle-note">
                <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/></svg>
                Part of bundle <b>{cur.bundleId}</b> ({cur.bundleSize || items.filter(x => x.bundleId === cur.bundleId).length} queries) — one approval round.
                <button className="qh-btn qh-btn-primary qh-btn-sm" disabled={killOn || (stepBundle && !stepOk)}
                        title={killOn ? killSay : stepBundle ? stepWhy : null}
                        onClick={() => approveBundleStep(cur.bundleId)}>{stepBundle ? 'Confirm whole bundle' : 'Approve whole bundle'}</button>
              </div>
            )}

            {noteMode && <NoteBox mode={noteMode} value={note} onChange={setNote} onCancel={() => setNoteMode(null)} />}
            {aStep && aStep.for === curId && (
              <ApproveStep step={aStep} bundle={!!aStep.bundleId}
                           onChange={(p) => setAStep(s => (s ? { ...s, ...p } : s))}
                           onCancel={() => setAStep(null)} />
            )}

            {/* Approve leads, in its own colour — it is the action taken on
                the overwhelming majority of requests, so it sits where the
                eye lands first. Deny / Request changes follow beside it;
                the escalation tag stays right-aligned. */}
            <div className="qh-adetail-actions">
              <button className="qh-btn qh-btn-primary" disabled={killOn || (stepOne && !stepOk)}
                      title={killOn ? killSay : stepOne ? stepWhy : null} onClick={() => act('approve')}>
                <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round"><path d="M20 6L9 17l-5-5"/></svg>
                {stepOne ? 'Confirm schema change' : isSchema ? 'Approve schema change' : unmaskAsked ? 'Approve with masking' : 'Approve and run'}
              </button>
              {canUnmask && (
                <button className="qh-btn qh-btn-ghost qh-approve-unmasked" disabled={killOn || (isSchema && !stepOk)}
                        title={killOn ? killSay : isSchema && !stepOk ? 'Open the schema change step first.' : 'The requester gets unmasked data.'}
                        onClick={() => act('approve', true)}>Approve unmasked data</button>
              )}
              <button className="qh-btn qh-btn-danger" disabled={noteMode === 'reject' && !noteChk.ok}
                      title={noteMode === 'reject' ? noteChk.why : null} onClick={() => act('reject')}>{noteMode === 'reject' ? 'Confirm deny' : 'Deny'}</button>
              <button className="qh-btn qh-btn-ghost" disabled={noteMode === 'changes' && !noteChk.ok}
                      title={noteMode === 'changes' ? noteChk.why : null} onClick={() => act('changes')}>{noteMode === 'changes' ? 'Send request' : 'Request changes'}</button>
              <div className="qh-flex1" />
              {cur.escalate && <span className="qh-escalate-tag"><AdminIcons.ddl />Escalated · DDL</span>}
            </div>
            {/* The row lists only the keys that work now. While the kill
                switch is on, A does nothing (see `act`), so A is not listed. */}
            <div className="qh-adetail-keys" aria-hidden="true">Keys: <kbd>J</kbd> next · <kbd>K</kbd> previous · {!killOn && <><kbd>A</kbd> approve and run · </>}<kbd>D</kbd> deny · <kbd>C</kbd> request changes</div>
          </>
  );
}

// ---------- Kill switch ----------
// The DBA level, on screen as on the server (PLA-1592 U4a): POST /admin/kill
// needs a DBA or a super-admin, and so does /sql kill in Slack. Every admin
// still READS it — the state, who, why, and the past pauses — because "is
// execution paused, and by whom" is what a DBA is asked first in an incident.
// What an admin below the DBA level does not get is a button the server would
// refuse.

// How long a pause lasted, from two ISO times. '' when a time is missing or the
// order is wrong: an absent fact shows as absent, never as "0s".
function qhKillLasted(fromIso, toIso) {
  const a = new Date(fromIso || '').getTime(), b = new Date(toIso || '').getTime();
  if (isNaN(a) || isNaN(b) || b < a) return '';
  const s = Math.floor((b - a) / 1000);
  if (s < 60) return s + 's';
  const m = Math.floor(s / 60);
  if (m < 60) return m + 'm';
  const h = Math.floor(m / 60);
  if (h < 24) return h + 'h' + (m % 60 ? ' ' + (m % 60) + 'm' : '');
  const d = Math.floor(h / 24);
  return d + 'd' + (h % 24 ? ' ' + (h % 24) + 'h' : '');
}
// The sentence after a switch to ON. `cancelledCount` from POST /admin/kill is
// a number, or null when the server could not count. Null is said as unknown,
// never as zero. Writes keep running on purpose, so every case says why.
const QH_KILL_WRITES = 'Writes and schema changes continue, because a cancel can leave a change half done.';
function qhKillCancelSay(n) {
  if (typeof n !== 'number') return 'QueryHub could not count the cancelled reads. ' + QH_KILL_WRITES;
  if (n === 0) return 'No read was running, so QueryHub cancelled nothing. ' + QH_KILL_WRITES;
  return 'QueryHub cancelled ' + n + ' running read' + (n === 1 ? '' : 's') + '. ' + QH_KILL_WRITES;
}
function qhKillCountCell(n) {
  if (typeof n !== 'number') return { text: 'Not counted', title: 'This pause is older than the count, or QueryHub could not count.', muted: true };
  if (n === 0) return { text: 'None', title: 'No read was running.', muted: true };
  return { text: n + ' read' + (n === 1 ? '' : 's'), title: null, muted: false };
}

// A name for an id: look it up by id or handle in the people list the admin state holds.
// The raw value stays when nobody matches. A value that already is a name stays as well.
function qhKillWho(v, people) {
  if (!v) return v;
  const s = String(v);
  const p = (people || []).find(x => x && (x.id === s || x.handle === s));
  return qhPersonName((p && p.name) || s);
}

// The columns of the pause history (the standard table, 2026-12-02). Lasted
// sorts by its length in ms. A pause that is still on has no length.
function qhKillCols(people) {
  const ms = (p) => {
    if (!p.endedAt) return null;
    const a = new Date(p.startedAt || '').getTime(), b = new Date(p.endedAt).getTime();
    return isNaN(a) || isNaN(b) || b < a ? null : b - a;
  };
  return [
    { key: 'when', label: 'When', sort: 'date', value: p => p.startedAt || null },
    { key: 'by', label: 'By', filter: 'text', sort: 'text', value: p => (p.by ? qhKillWho(p.by, people) : '') },
    { key: 'why', label: 'Why', filter: 'text', sort: 'text', value: p => p.message || '' },
    { key: 'lasted', label: 'Lasted', sort: 'number', value: ms },
    { key: 'cancelled', label: 'Cancelled', sort: 'number', value: p => (typeof p.cancelledCount === 'number' ? p.cancelledCount : null) },
  ];
}

// The table is its own component so that the hook runs on every render, before
// KillHistory returns early.
function QhKillTable({ rows, people }) {
  const t = useQhTable(qhKillCols(people));
  const view = t.apply(rows);
  return (
    <>
      <QhTableNote t={t} shown={view.length} total={rows.length} noun="pauses" />
      <div className="qh-tablewrap">
      <table className="qh-atable qh-kill-hist">
        <QhTableHead t={t} rows={rows} />
        <tbody>{view.length === 0 && <QhTableNoMatch t={t} colSpan={t.cols.length} />}{view.map((p, i) => {
          const c = qhKillCountCell(p.cancelledCount);
          const lasted = p.endedAt ? qhKillLasted(p.startedAt, p.endedAt) : null;
          return (
            <tr key={(p.startedAt || '') + ':' + i}>
              <td title={p.startedAt || ''}>{p.startedAt ? qhFmt(p.startedAt) : '—'}<div className="qh-muted qh-kill-hist-sub">{qhAgo(p.startedAt)}</div></td>
              <td title={qhIsHandleName(p.by) ? p.by : null}>{p.by ? qhKillWho(p.by, people) : <span className="qh-muted">Not recorded</span>}</td>
              <td className="qh-kill-hist-why">{p.message ? p.message : <span className="qh-muted">No reason given</span>}</td>
              <td>{p.endedAt
                ? <>{lasted || '—'}<div className="qh-muted qh-kill-hist-sub" title={p.endedAt}>released{p.endedBy ? ' by ' + qhKillWho(p.endedBy, people) : ''}</div></>
                : <span className="qh-kill-hist-open">Still on</span>}</td>
              <td title={c.title}>{c.muted ? <span className="qh-muted">{c.text}</span> : c.text}</td>
            </tr>
          );
        })}</tbody>
      </table>
      </div>
    </>
  );
}

function KillHistory({ rows, onRetry, people }) {
  if (rows === null) return <div className="qh-kill-hist-state" aria-busy="true">Loading the pauses…</div>;
  if (rows === 'error') return (
    <div className="qh-kill-hist-state" role="alert">Could not load the pauses.
      <button className="qh-btn qh-btn-ghost qh-btn-sm" onClick={onRetry}>Try again</button></div>);
  if (!rows.length) return <div className="qh-kill-hist-state">No pauses on record.</div>;
  return <QhKillTable rows={rows} people={people} />;
}

function KillView({ st, user, canWrite }) {
  const k = st.killSwitch;
  const actor = 'dba.' + user.name.split(' ')[0].toLowerCase();
  const [msg, setMsg] = React.useState('');
  // The reason is sticky on the server: POST /admin/kill with an empty reason
  // keeps the stored one, and developers then see an old reason for a new
  // pause. So the box starts with the stored reason, and an edit replaces it.
  React.useEffect(() => { if (!k.enabled) setMsg(k.message || ''); }, [k.enabled, k.message]);
  const [busy, setBusy] = React.useState(false);
  const [said, setSaid] = React.useState(null);     // the sentence after a switch to ON
  // null = loading, 'error' = the read failed, [] = no pause on record.
  const [hist, setHist] = React.useState(null);
  const loadHist = React.useCallback(() => {
    setHist(null);
    st.killHistory().then(r => setHist(Array.isArray(r) ? r : [])).catch(() => setHist('error'));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  React.useEffect(() => { loadHist(); }, [loadHist]);
  const flip = () => {
    if (busy) return;
    const on = !k.enabled;
    setBusy(true); setSaid(null);
    st.toggleKill(on, actor, msg).then(r => {
      setBusy(false);
      if (r) { setMsg(''); if (on) setSaid(qhKillCancelSay(r.cancelledCount)); }
      loadHist();
    });
  };
  const by = k.by ? qhPersonName(k.by) : null;
  return (
    <div className="qh-apad">
      <div className="qh-aview-head"><div><div className="qh-aview-title">Kill switch</div><div className="qh-aview-sub">Pauses all queries on every server until someone resumes. Running reads stop. Running writes finish.</div></div></div>
      <div className={'qh-kill-banner ' + (k.enabled ? 'is-paused' : 'is-running')} role="status">
        <span className="qh-kill-banner-dot" aria-hidden="true" />
        <span className="qh-kill-banner-t">{k.enabled ? 'Queries are paused' : 'Queries are running'}</span>
        {k.enabled && <span className="qh-kill-banner-d">{(by ? 'Paused by ' + by : 'Paused') + (k.at ? ' · ' + qhAgo(k.at) : '') + (k.message ? ' · Reason: ' + k.message : ' · No reason given')}</span>}
      </div>
      <div className={'qh-kill-card' + (k.enabled ? ' is-on' : '')}>
        <div className="qh-kill-ic">
          <svg width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round"><path d="M18.4 6.6a9 9 0 11-12.8 0M12 2v10"/></svg>
        </div>
        <div className="qh-kill-body">
          <div className="qh-kill-status">{k.enabled ? 'Execution PAUSED' : 'Execution normal'}</div>
          <div className="qh-kill-note">{k.enabled
            ? ('Paused' + (by ? ' by ' + by : '') + (k.at ? ' · ' + qhAgo(k.at) : '') + (k.message ? ' · “' + k.message + '”' : '') + '. QueryHub blocks new submissions. Running reads stop. Running writes and schema changes continue.')
            : 'All targets accept queries. A pause stops new submissions and approvals. Deny and Request changes still work.'}</div>
          {!k.enabled && canWrite && <input className="qh-input qh-kill-msg" value={msg} onChange={(e) => setMsg(e.target.value)} placeholder="Optional reason for developers, for example an incident number" />}
          {said && <div className="qh-kill-said" role="status">{said}</div>}
        </div>
        {canWrite
          ? <button className={'qh-btn qh-btn-lg ' + (k.enabled ? 'qh-btn-ghost qh-kill-resume' : 'qh-btn-danger qh-kill-pause')} disabled={busy} onClick={flip}>
              {k.enabled ? 'Resume queries' : 'Pause all queries'}
            </button>
          : <span className="qh-kill-ro">Only a DBA or a super-admin can {k.enabled ? 'release' : 'engage'} it</span>}
      </div>
      <div className="qh-kill-hint">While engaged: developers see a banner and a disabled Submit, auto-approve is suspended, and scheduled runs hold. Engaging it cancels the running reads. Use it for incidents: a runaway query, a credential leak, a target under load. <code>/sql kill</code> in Slack is the same switch. QueryHub audits every change.</div>
      <div className="qh-kill-hist-h">Past pauses</div>
      <KillHistory rows={hist} onRetry={loadHist} people={st.people} />
    </div>
  );
}

// ---------- Kill switch on the approval queue (2026-12-04) ----------
// The person who most needs to know that execution is paused is the person who
// is about to approve. So the queue shows the switch at its top, as the IdP
// panel does.
//   * On: the red banner with who, when and why. A DBA or a super-admin gets
//     "Resume queries". Resume asks once more in a row: the button is near the
//     approve buttons, and a stray click starts the whole fleet again.
//   * Off: one quiet line with "Pause all queries…" for a DBA or a super-admin.
//     An admin below that level cannot pause, so the line is not shown.
//   * The pause dialog starts with the stored reason, because the server keeps
//     it when the reason is empty (see KillView).
// The Kill switch screen keeps the full view: the hint and the past pauses.
function QhQueueKillBar({ st, user, canWrite }) {
  const k = st.killSwitch;
  const [ask, setAsk] = React.useState(null);       // null | 'pause' | 'resume'
  const [msg, setMsg] = React.useState('');
  const [busy, setBusy] = React.useState(false);
  const [said, setSaid] = React.useState(null);     // the sentence after a switch to ON
  const lock = React.useRef(false);                 // two clicks in one tick send one request
  if (!k) return null;
  const actor = user && user.name ? 'dba.' + user.name.split(' ')[0].toLowerCase() : 'dba';
  const flip = (on, reason) => {
    if (lock.current) return;
    lock.current = true;
    setBusy(true); setSaid(null);
    const done = (r) => {
      lock.current = false;
      setBusy(false);
      if (!r) return;                               // refused: toggleKill toasted why, the dialog stays
      setAsk(null);
      if (on) setSaid(qhKillCancelSay(r.cancelledCount));
    };
    Promise.resolve().then(() => st.toggleKill(on, actor, reason)).then(done, () => done(null));
  };
  const openPause = () => { setMsg(k.message || ''); setAsk('pause'); };
  const closePause = () => { if (!busy) setAsk(null); };
  const by = k.by ? qhPersonName(k.by) : null;
  return (
    <>
      {k.enabled ? (
        <div className="qh-kill-banner is-paused qh-kill-qbar" role="status">
          <span className="qh-kill-banner-dot" aria-hidden="true" />
          <span className="qh-kill-banner-t">Queries are paused</span>
          <span className="qh-kill-banner-d">{(by ? 'Paused by ' + by : 'Paused') + (k.at ? ' · ' + qhAgo(k.at) : '') + (k.message ? ' · Reason: ' + k.message : ' · No reason given')}</span>
          <span className="qh-flex1" />
          {canWrite
            ? (ask !== 'resume' && <button className="qh-btn qh-btn-ghost qh-btn-sm qh-kill-qresume" disabled={busy} onClick={() => setAsk('resume')}>Resume queries</button>)
            : <span className="qh-kill-ro">Only a DBA or a super-admin can resume it</span>}
        </div>
      ) : canWrite ? (
        <div className="qh-kill-qline">
          <span>Kill switch is off. Queries and approvals run normally.</span>
          <button className="qh-btn qh-btn-danger qh-btn-sm qh-kill-qpause" onClick={openPause}>Pause all queries…</button>
        </div>
      ) : null}
      {k.enabled && ask === 'resume' && (
        <div className="qh-kill-qconfirm">
          <InlineConfirm say="Resume queries? People can submit and approve queries again on every server."
            cancelLabel="Keep paused" confirmLabel="Resume queries" busy={busy}
            onCancel={() => setAsk(null)} onConfirm={() => flip(false)} />
        </div>
      )}
      {k.enabled && said && <div className="qh-kill-said qh-kill-qsaid" role="status">{said}</div>}
      {!k.enabled && ask === 'pause' && (
        <QhModal onClose={closePause}>
          <div className="qh-modal-head">
            <div>
              <div className="qh-modal-title">Pause all queries</div>
              <div className="qh-modal-sub">QueryHub stops new queries on every server and cancels the running reads. Writes and schema changes continue. You can still deny a request or ask for changes.</div>
            </div>
            <button className="qh-icon-btn" onClick={closePause} disabled={busy} aria-label="Close">
              <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round"><path d="M18 6L6 18M6 6l12 12"/></svg>
            </button>
          </div>
          <div className="qh-modal-body">
            <label className="qh-field">
              <span className="qh-field-lbl">Reason for developers (optional)</span>
              <textarea className="qh-input qh-kill-qreason" rows={3} value={msg} disabled={busy}
                        onChange={(e) => setMsg(e.target.value)} placeholder="For example, an incident number" />
            </label>
            <div className="qh-kill-qsticky">If you leave this box empty, QueryHub keeps the reason that it has now.</div>
          </div>
          <div className="qh-modal-foot">
            <button className="qh-btn qh-btn-ghost" onClick={closePause} disabled={busy}>Cancel</button>
            <button className="qh-btn qh-btn-danger" onClick={() => flip(true, msg)} disabled={busy}>{busy ? <span className="qh-spin" /> : 'Pause all queries'}</button>
          </div>
        </QhModal>
      )}
    </>
  );
}

// ---------- The note on Deny and Request changes (2026-10-23) ----------
// Design takeaway 2: a note shorter than this does not tell the submitter what
// to change. Web only. The server and Slack keep their own rule (not empty), so
// nothing that Slack accepts is refused there.
const QH_NOTE_MIN = 15;
// Sentence-case chips. Each one adds a full sentence that alone meets the
// minimum, so one click is enough, and a second chip adds to the first.
const QH_NOTE_CHIPS = [
  { label: 'Try on test first', text: 'Run this on a test database first.' },
  { label: 'Add a WHERE clause', text: 'Add a WHERE clause to limit the rows.' },
  { label: 'Link an incident', text: 'Add the incident number to the reason.' },
  { label: 'Inside change freeze', text: 'A change freeze is active. Submit this again after the freeze.' },
];
// Counts trimmed characters (code points, so "\u015f" is one). `why` is the title
// of the disabled send button, and null once the note is long enough.
function qhNoteCheck(text) {
  const n = Array.from(String(text == null ? '' : text).trim()).length;
  const ok = n >= QH_NOTE_MIN;
  return { n, ok, count: ok ? n + ' characters' : n + ' of ' + QH_NOTE_MIN,
    why: ok ? null : 'Write at least ' + QH_NOTE_MIN + ' characters. The submitter reads this note.' };
}
// A chip adds its sentence. It never adds the same sentence twice.
function qhNoteAdd(text, add) {
  const t = String(text == null ? '' : text).trim();
  if (!t) return add;
  if (t.indexOf(add) >= 0) return t;
  return t + (/[.!?]$/.test(t) ? ' ' : '. ') + add;
}
function NoteBox({ mode, value, onChange, onCancel }) {
  const chk = qhNoteCheck(value);
  const id = 'qh-note-' + mode;
  return (
    <div className="qh-notebox">
      <label className="qh-notebox-l" htmlFor={id}>{mode === 'reject' ? 'Why do you deny it? The submitter reads this note.' : 'What must they change? The submitter reads this note.'}</label>
      <textarea id={id} className="qh-input qh-notebox-in" autoFocus rows={3} value={value}
                aria-describedby={id + '-n'} onChange={(e) => onChange(e.target.value)}
                onKeyDown={(e) => { if (e.key === 'Escape') onCancel(); }} />
      <div className="qh-notebox-foot">
        <div className="qh-notebox-chips">{QH_NOTE_CHIPS.map(c => (
          <button key={c.label} type="button" className="qh-notechip" title={c.text}
                  onClick={() => onChange(qhNoteAdd(value, c.text))}>{c.label}</button>))}</div>
        <span id={id + '-n'} className={'qh-notebox-n' + (chk.ok ? ' is-ok' : '')}>{chk.count}</span>
        <button type="button" className="qh-btn qh-btn-ghost qh-btn-sm" onClick={onCancel}>Cancel</button>
      </div>
    </div>
  );
}

// ---------- The retype step on a schema-change approve ----------
// The targets an approver types: one per distinct connection among the
// schema-change rows, in the order given.
function qhDdlTargets(rows) {
  const out = [];
  (rows || []).forEach(r => {
    if (!qhQueueIsDdl(r)) return;
    const t = String(r.connectionId || r.databaseId || r.id || '').trim();
    if (t && out.indexOf(t) < 0) out.push(t);
  });
  return out;
}
// True when every target is typed. `typed[i]` belongs to `targets[i]`. The
// match ignores case and outer spaces. No target means nothing to confirm,
// and that is never a match.
function qhDdlTargetsTyped(targets, typed) {
  const t = targets || [], v = typed || [];
  if (!t.length) return false;
  return t.every((x, i) => String(v[i] == null ? '' : v[i]).trim().toLowerCase() === String(x).trim().toLowerCase());
}
// The title of the disabled confirm button: the targets still to type.
function qhDdlTypeWhy(targets, typed) {
  const v = typed || [];
  const miss = (targets || []).filter((x, i) => !qhDdlTargetsTyped([x], [v[i]]));
  if (!miss.length) return null;
  return 'Type ' + miss.map(x => '"' + x + '"').join(', ') + ' to confirm.';
}
function ApproveStep({ step, bundle, onChange, onCancel }) {
  const esc = (e) => { if (e.key === 'Escape') onCancel(); };
  return (
    <div className="qh-notebox qh-approvestep" role="group" aria-label="Confirm schema change">
      <div className="qh-notebox-l qh-approvestep-warn" role="note">This approves schema-changing statements. Read them, then retype each target to confirm.</div>
      {step.targets.map((t, i) => {
        const id = 'qh-retype-' + i;
        return (
          <div key={t} className="qh-approvestep-row">
            <label className="qh-notebox-l" htmlFor={id}>Type "{t}" to confirm</label>
            <input id={id} className="qh-input qh-approvestep-in" autoFocus={i === 0} autoComplete="off" spellCheck={false}
                   placeholder={t} value={step.typed[i] || ''} onKeyDown={esc}
                   onChange={(e) => { const v = e.target.value; onChange({ typed: step.typed.map((x, j) => (j === i ? v : x)) }); }} />
          </div>
        );
      })}
      {!bundle && (
        <>
          <label className="qh-notebox-l" htmlFor="qh-approve-note">Note for the record (optional)</label>
          <textarea id="qh-approve-note" className="qh-input qh-notebox-in" rows={2} value={step.note || ''}
                    placeholder="For example: Checked the WHERE clause against INC-2291."
                    onKeyDown={esc} onChange={(e) => onChange({ note: e.target.value })} />
        </>
      )}
      <div className="qh-notebox-foot">
        <div className="qh-flex1" />
        <button type="button" className="qh-btn qh-btn-ghost qh-btn-sm" onClick={onCancel}>Cancel</button>
      </div>
    </div>
  );
}

Object.assign(window, { QhQueryDetail, QhQueryChips, QhManualRunCard, qhAdminKeyOf, QCHK, navFromAdminHash, QH_ADMIN_SECTIONS,
  qhDdlTargets, qhDdlTargetsTyped, qhDdlTypeWhy, ApproveStep, AdminPanel, qhAsksForChange, AdminIcons, qhApprovalsHistoryRows, QhApprovalsHistory, qhQueueIsDdl, qhQueueBatchIds, qhQueuePrune, qhQueueBatchNote, qhExpiresIn, qhRequesterHolds, qhFailingConnCount, qhAdminLevel, qhAdminCanOpen, qhAdminLockReason, qhKillLasted, qhKillCancelSay, qhKillWho, qhKillCols, QhKillTable, KillHistory, QhQueueKillBar, qhNoteCheck, qhNoteAdd, QH_NOTE_MIN });
