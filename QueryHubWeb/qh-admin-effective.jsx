// QueryHub Admin — Effective access (design round 2026-09-22 §1).
//
// The question this screen answers: "what can this person — or this team —
// actually reach, and WHY?" Before it, an admin answered that by reading the
// grants, auto-approve and scopes tables and applying the precedence rules by
// hand. So the precedence is the screen, not a footnote:
//   personal grant  >  team grant  >  nothing, decided PER SERVER — their own
//   grant on any database of a server displaces the team's grants on every
//   database of it, unless it merges with the team (rule 4, CODE 2026-09-24 (b))
//   — and an ENDED personal grant still decides: it is no access, not a
//   fall-through to the team (CODE 2026-09-23 §3, rule 2). An admin bypasses
//   the question entirely.
// Every row says which of those it came from, and where a lower rung was
// overruled the row says that too.
//
// The resolution is the SERVER's (GET /admin/people/{id}/effective-access and
// the team twin), the same resolver the executor uses. The one thing read from
// the grants table here is the "overruled" note — which grant did NOT win — and
// it is worded as a note, never as access.
//
// Three states that must not look alike: resolving, "could not resolve" (says
// nothing about their access), and "resolved: no access" (a fact).
const { useState: useEff } = React;

const EffIcon = {
  search: () => <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round"><circle cx="11" cy="11" r="7" /><path d="M21 21l-4.3-4.3" /></svg>,
  warn: () => <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M10.3 3.9 1.8 18a2 2 0 001.7 3h17a2 2 0 001.7-3L14.7 3.9a2 2 0 00-3.4 0z" /><path d="M12 9v4M12 17h.01" /></svg>,
  none: () => <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round"><circle cx="12" cy="12" r="9" /><path d="M5.6 5.6l12.8 12.8" /></svg>,
  bolt: () => <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M13 2L3 14h7l-1 8 10-12h-7z" /></svg>,
  shield: () => <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z" /></svg>,
  arrow: () => <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round"><path d="M5 12h14M13 6l6 6-6 6" /></svg>,
};

function effDate(iso) {
  const d = new Date(iso);
  if (isNaN(d.getTime())) return '';
  const o = { day: 'numeric', month: 'short' };
  if (d.getFullYear() !== new Date().getFullYear()) o.year = 'numeric';
  return d.toLocaleDateString('en-GB', o);
}
// Fourteen days is where "ends" becomes something to act on: long enough to
// renew before it lapses, short enough that it is not every row.
function EffEnds({ iso }) {
  if (!iso) return <span className="qh-eff-ends is-open">No end date</span>;
  const days = Math.ceil((new Date(iso) - Date.now()) / 86400000);
  if (days < 0) return <span className="qh-eff-ends is-exp">Ended {effDate(iso)}</span>;
  const cls = days <= 14 ? ' is-soon' : '';
  return <span className={'qh-eff-ends' + cls} title={iso}>Ends {effDate(iso)}<span className="qh-eff-ends-n">{days === 0 ? 'today' : days === 1 ? 'tomorrow' : 'in ' + days + ' days'}</span></span>;
}

// Where a row came from, in the words the precedence rule uses.
function EffSource({ t }) {
  if (t.source === 'admin_or_bypass') return <span className="qh-eff-src is-admin">Admin bypass</span>;
  if (t.source === 'team') return <span className="qh-eff-src is-team">Team · {t.sourceTeam || 'unnamed'}</span>;
  return <span className="qh-eff-src">Own grant</span>;
}

// Names, not counts. "All databases" is its own chip rather than a missing list,
// because on a shared server "which databases" is the whole question.
function EffDbs({ all, dbs }) {
  if (all || !dbs || !dbs.length) return <span className="qh-eff-db is-all">All databases</span>;
  return <>{dbs.map(d => <span key={d} className="qh-eff-db">{d}</span>)}</>;
}

// The rungs that did NOT win, for one row. Read from the grants table and said
// as a note: the row above it is the answer, this is why it is the answer.
// Per server for their own grant (rule 4, CODE 2026-09-24 (b)): every team
// grant on the connection lost to it, whichever database it names. Between
// teams nothing is displaced — they merge — so only overlapping ones are named.
const effLiveG = (g) => !g.expiresAt || new Date(g.expiresAt).getTime() > Date.now();
const effDbsOf = (g) => (!g.databases || !g.databases.length || g.databases.indexOf('*') >= 0) ? null : g.databases;   // null = every database
const effMeets = (a, b) => !a || !b || a.some(d => b.indexOf(d) >= 0);
// Why a row reads differently from its neighbours. On a super-admin-only
// connection, admin and fleet-wide rights stop: only a grant that names it
// counts (migration 141). Said once, on that row.
function effRowNotes(st, eff, t) {
  const out = effOverruled(st, eff, t);
  if (t.superAdminOnly && !(eff.admin && eff.admin.superAdmin))
    out.unshift(<>Super-admin only connection: admin and fleet-wide rights stop here. Only a grant that names this connection counts.</>);
  return out;
}
function effOverruled(st, eff, t) {
  const teams = (eff.teams || []).map(x => x.name);
  const rowDbs = t.allDatabases ? null : (t.databases || null);
  const onConn = (st.grants || []).filter(g => g.connectionId === t.connectionId && g.subjectType === 'team'
    && teams.indexOf(g.subject) >= 0 && effLiveG(g));
  const out = [];
  if (t.source === 'user') onConn.forEach(g =>
    out.push(<>Team <b>{g.subject}</b> also grants {g.tier} here — not used, their own grant takes precedence.</>));
  if (t.source === 'team') onConn.filter(g => g.subject !== t.sourceTeam && effMeets(effDbsOf(g), rowDbs)).forEach(g =>
    out.push(<>Team <b>{g.subject}</b> grants {g.tier} here too; the resolver merged the two.</>));
  return out;
}
// Where an ENDED own grant is the answer: the resolver's `blocked` (CODE
// 2026-09-23 (b) §2) — decided by the same code as the team view's
// `overriddenFor` with `expired: true`, so the two screens cannot disagree.
// Without this row the screen would show the team granting a database and the
// person not reaching it, with no reason in between. Read, never derived: the
// grants list does not apply the per-server rule (rule 4); the resolver does.
function EffBlockedRow({ b }) {
  const dbs = b.databases && b.databases.length && b.databases.indexOf('*') < 0 ? b.databases : null;
  return (
    <div className="qh-eff-row is-blocked">
      <div className="qh-eff-row-main">
        <span className="qh-eff-conn">{b.connectionId}</span>
        <span className="qh-eff-dbs"><EffDbs all={!dbs} dbs={dbs} /></span>
        <span className="qh-eff-noacc">No access</span>
        <span className="qh-eff-src">Own grant ended</span>
        <EffEnds iso={b.endedAt} />
      </div>
      <div className="qh-eff-notes"><div className="qh-eff-note">Their own grant ended on {effDate(b.endedAt)}{b.team ? <>; team <b>{b.team}</b>'s does not apply to them</> : ''}. Deleting the ended grant lets the team's apply; renewing it restores their own.</div></div>
    </div>
  );
}

// The tiers of this row that QueryHub holds no login for (`credentialTiers`,
// 2026-11-12): "no RW/DDL login". Null when the row's tier has one, or when
// the server did not say.
const EFF_RANK = { RO: 1, RW: 2, DDL: 3 };
function effNoLogin(t) {
  if (!Array.isArray(t.credentialTiers)) return null;
  const have = t.credentialTiers.map(x => String(x).toUpperCase());
  const miss = ['RW', 'DDL'].filter(x => EFF_RANK[x] <= (EFF_RANK[t.tier] || 0) && have.indexOf(x) < 0);
  return miss.length ? 'no ' + miss.join('/') + ' login' : null;
}

// `mixedTiers` (team rows): `tier` is the highest, so one badge would overstate
// the rest — the databases are listed one per line, each with its own tier and
// end, instead. `enabled: false` is the CONNECTION being off, which no grant
// changes, so it is said on the row rather than left for the admin to find.
// True when the databases of one row end at different times (one of them
// maybe never). The row's own `expiresAt` is only the earliest of them.
function effEndsDiffer(t) {
  const per = t.perDatabase || [];
  return per.length > 1 && per.some(d => (d.expiresAt || '') !== (per[0].expiresAt || ''));
}
function EffAccessRow({ t, notes }) {
  const endsDiffer = effEndsDiffer(t);
  const split = (!!t.mixedTiers || endsDiffer) && (t.perDatabase || []).length > 1;
  return (
    <div className={'qh-eff-row' + (t.enabled === false ? ' is-off' : '')}>
      <div className="qh-eff-row-main">
        <span className="qh-eff-conn">{t.connectionId}</span>
        <span className="qh-eff-dbs">{split ? <span className="qh-eff-mixed">{t.mixedTiers ? 'Tier differs by database' : 'End differs by database'}</span> : <EffDbs all={t.allDatabases} dbs={t.databases} />}</span>
        {!split && <TierBadge tier={t.tier} sm />}
        {t.enabled === false && <span className="qh-eff-off" title="Nobody reaches a disabled connection, whatever they are granted, until it is enabled again.">connection disabled</span>}
        {t.readOnlyEngine && <span className="qh-eff-src" title="This engine refuses every write, except from a super-admin. So the row shows RO, whatever the grant says.">read-only engine</span>}
        {t.enabled !== false && !t.readOnlyEngine && effNoLogin(t) && <span className="qh-eff-off" title="QueryHub holds no login for these tiers on this connection. Submit refuses such a query before anybody reviews it.">{effNoLogin(t)}</span>}
        <EffSource t={t} />
        {t.source === 'admin_or_bypass' ? <span className="qh-eff-ends is-open">While admin</span> : !split && <EffEnds iso={t.expiresAt} />}
      </div>
      {split && <div className="qh-eff-per">{t.perDatabase.map(d => (
        <div key={d.database || '*'} className="qh-eff-per-row">
          <span className="qh-eff-dbs"><EffDbs all={!d.database} dbs={d.database ? [d.database] : null} /></span>
          <TierBadge tier={d.tier} sm />
          <EffEnds iso={d.expiresAt} />
        </div>))}</div>}
      {notes && notes.length > 0 && <div className="qh-eff-notes">{notes.map((n, i) => <div key={i} className="qh-eff-note">{n}</div>)}</div>}
    </div>
  );
}

// Auto-approve reads as a hole in the review, not as another grant: the sentence
// is about what happens WITHOUT a human, and the styling is the warning ramp.
function EffAutoRow({ a, own }) {
  return (
    <div className="qh-eff-row is-auto">
      <div className="qh-eff-row-main">
        <span className="qh-eff-auto-ic"><EffIcon.bolt /></span>
        <span className="qh-eff-auto-say">{a.tier === 'RO' ? 'Reads' : 'Queries up to ' + a.tier} on <b className="qh-mono">{a.allTargets ? 'every connection' : a.connectionId}</b>
          {!a.allTargets && <> · <span className="qh-mono">{a.databaseId || 'all databases'}</span></>} run without a DBA</span>
        {a.via && <span className="qh-eff-src is-team">Team · {String(a.via).replace(/ \(team\)$/, '')}</span>}
        {!a.via && own && <span className="qh-eff-src">{own}</span>}
        <EffEnds iso={a.expiresAt} />
      </div>
    </div>
  );
}

function EffSection({ title, sub, children, tone }) {
  return (
    <section className={'qh-eff-sec' + (tone ? ' is-' + tone : '')}>
      <div className="qh-eff-sec-h"><div className="qh-eff-sec-t">{title}</div>{sub && <div className="qh-eff-sec-sub">{sub}</div>}</div>
      {children}
    </section>
  );
}

function EffSkeleton() {
  return <div className="qh-eff-skel" aria-busy="true" aria-label="Resolving access">{[0, 1, 2].map(i => <div key={i} className="qh-eff-skel-row" />)}</div>;
}

// "Could not resolve" — worded so it cannot be mistaken for an answer.
function EffFailed({ who, onRetry }) {
  return (
    <div className="qh-eff-state is-failed" role="alert">
      <EffIcon.warn />
      <div><div className="qh-eff-state-t">Couldn't resolve {who}'s access</div>
        <div className="qh-eff-state-p">This says nothing about what they can reach. Try again before acting on it — neither granting nor dismissing is safe from here.</div></div>
      <button className="qh-btn qh-btn-sm" onClick={onRetry}>Try again</button>
    </div>
  );
}

// "Resolved: nothing" — a fact, stated with its three reasons.
function EffNone({ team }) {
  return (
    <div className="qh-eff-state is-none">
      <EffIcon.none />
      <div><div className="qh-eff-state-t">{team ? 'This team grants no access' : 'No access anywhere'}</div>
        <div className="qh-eff-state-p">{team
          ? 'No live team grant on any connection. Members reach only what they hold personally.'
          : 'No own grant, no team grant, no admin role. Every query they submit would be refused.'}</div></div>
    </div>
  );
}

function effApproverSentence(ap) {
  if (ap.superAdmin) return <>Super-admin — approves <b>anything, anywhere</b>, and their own queries are auto-approved.</>;
  const teams = ap.scopeTeamsAll ? <b>everyone</b> : (ap.scopeTeams && ap.scopeTeams.length ? <b>{ap.scopeTeams.join(', ')}</b> : null);
  // A super-admin returned above. Anyone else approves nothing on a
  // super-admin-only connection (`admins.flagged_target_needs_super_admin`).
  const targets = ap.scopeTargetsAll ? <b>every connection except the super-admin-only ones</b> : (ap.scopeTargets && ap.scopeTargets.length ? <b>{ap.scopeTargets.join(', ')}</b> : null);
  if (!teams || !targets) return <>Holds an approver scope that <b>approves nothing</b> — {!teams ? 'no team' : 'no connection'} is in it.</>;
  return <>Approves requests from {teams} on {targets}, up to <b>{ap.maxTier || 'any tier'}</b>.</>;
}

// Their OWN requests, which the scope sentence above does not cover. An admin
// below super-admin submits up to DDL on every connection, but only a
// super-admin approves their own write (`admins.own_write_needs_another`,
// 2026-11-12). Without this line the rows said DDL and this card said "up to
// RW", with nothing in between.
function effSelfSentence(ap) {
  if (ap.selfApproves === 'ro') return <>Their own RO requests they may approve themselves. Their own RW and DDL requests go to another admin.</>;
  if (ap.selfApproves === 'none') return <>They never approve their own requests.</>;
  return null;
}

// ---------- A person ----------
// The chips above "Can query": every row, or the rows of one tier. A DDL row
// shows under All only, as in the IdP view.
const EFF_TIER_FILTERS = [['all', 'All'], ['RW', 'Read/write'], ['RO', 'Read-only']];

// "How access adds up" (ADM-061). The day counts are the server's settings:
// `access_grant_default_days` and `auto_approve_max_days` (90 until they load).
function effHowText(st) {
  const grantDays = (st && st.accessDefaultDays) || 90;
  const autoDays = (st && st.autoMaxDays) || 90;
  return 'Access comes from team grants and from an own grant. An access-request approval ends after ' + grantDays
    + ' days, unless the approver picks another end or no end. An auto-approve rule lets read-only or read/write queries skip the DBA for '
    + autoDays + ' days or less. It never covers schema changes.';
}

function EffPerson({ st, subject, onOpenTeam }) {
  const [eff, setEff] = useEff(null);
  const [failed, setFailed] = useEff(false);
  // The tier chips above "Can query" (ADM-061, IdP parity): all, RW or RO
  // rows. A new person starts at all. `asOf` is when the answer arrived.
  const [tierF, setTierF] = useEff('all');
  const [asOf, setAsOf] = useEff('');
  const load = React.useCallback(() => {
    setFailed(false); setEff(null); setTierF('all');
    st.effectiveAccess(subject.id).then((d) => {
      setEff(d);
      setAsOf(new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }));
    }).catch(() => setFailed(true));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [subject.id]);
  React.useEffect(() => { load(); }, [load]);

  // A person a DBA opened by id has no name until the answer brings one.
  const name = qhPersonName(subject.name || (eff && eff.name) || subject.handle);
  const access = (eff && eff.access) || [];
  const autos = (eff && eff.autoApprove) || [];
  const ap = eff && eff.admin;
  const cap = eff && eff.rowLimitOverride && eff.rowLimitOverride.maxRows;
  const bypassAll = ap && ap.superAdmin && access.length > 0 && access.every(t => t.source === 'admin_or_bypass');
  const order = { user: 0, team: 1, admin_or_bypass: 2 };
  // Usable connections first: a disabled one sorted in among them buried the
  // rows that answer the question (2026-11-12: 69 of 131 rows were disabled).
  const off = (t) => (t.enabled === false ? 1 : 0);
  const rows = access.slice().sort((a, b) => (off(a) - off(b)) || (a.connectionId < b.connectionId ? -1 : a.connectionId > b.connectionId ? 1 : 0) || (order[a.source] - order[b.source]));
  // A connection held at two tiers arrives as two rows (CODE 2026-09-23 §4),
  // so the count is of CONNECTIONS, not rows. A disabled connection is not
  // one they can query, so it has its own count.
  const nConn = new Set(access.filter(t => t.enabled !== false).map(t => t.connectionId)).size;
  const nOff = new Set(access.filter(t => t.enabled === false).map(t => t.connectionId)).size;
  const blocked = (eff && eff.blocked) || [];
  const soon = rows.concat(autos).filter(t => t.expiresAt && (new Date(t.expiresAt) - Date.now()) / 86400000 <= 14 && new Date(t.expiresAt) > Date.now()).length;
  const tierCount = (f) => rows.filter(t => f === 'all' || t.tier === f).length;
  const shownRows = rows.filter(t => tierF === 'all' || t.tier === tierF);

  return (
    <div className="qh-eff-body">
      <div className="qh-eff-head">
        <span className="qh-peravatar lg">{subject.initials || (eff && eff.name ? eff.name.split(/\s+/).slice(0, 2).map(w => w.charAt(0).toUpperCase()).join('') : '?')}</span>
        <div className="qh-eff-head-main">
          <div className="qh-eff-head-name">{name}
            {subject.enabled === false && <span className="qh-perkind is-off">disabled — nothing below was revoked</span>}
            {eff && eff.known === false && <span className="qh-perkind">no QueryHub account</span>}</div>
          <div className="qh-eff-head-id">{subject.handle}{subject.slackId && subject.slackId !== subject.handle ? ' · ' + subject.slackId : ''}</div>
        </div>
        {eff && (eff.teams || []).length > 0 && (
          <div className="qh-eff-head-teams"><span className="qh-eff-head-k">In</span>
            {/* The team view needs a super-admin. For a DBA a team is a name, not a link that would fail. */}
            {eff.teams.map(t => onOpenTeam
              ? <button key={t.id || t.name} className="qh-eff-teamlink" onClick={() => onOpenTeam(t)}>{t.name}</button>
              : <span key={t.id || t.name} className="qh-eff-teamlink is-plain">{t.name}</span>)}</div>
        )}
      </div>

      {!eff && !failed && <EffSkeleton />}
      {failed && <EffFailed who={name} onRetry={load} />}
      {eff && (
        <>
          <div className="qh-eff-how" role="note">
            <b>How access adds up.</b> {effHowText(st)}
          </div>
          {/* One line a reader can stop at. Counts only — the names are below. */}
          <div className="qh-eff-sum">
            {bypassAll ? 'Reaches every connection as an admin' : nConn ? 'Can query ' + nConn + ' connection' + (nConn === 1 ? '' : 's') : 'Can query nothing'}
            {!bypassAll && nOff > 0 && <> · {nOff} disabled</>}
            {autos.length > 0 && <> · <b className="qh-eff-sum-warn">{autos.length} auto-approved</b></>}
            {soon > 0 && <> · <b className="qh-eff-sum-soon">{soon} end{soon === 1 ? 's' : ''} within 14 days</b></>}
            {ap && <> · {ap.superAdmin ? 'super-admin' : ap.role === 'admin' ? 'admin' : 'approver'}</>}
          </div>

          <EffSection title="Can query" sub="Their own grant on a server wins over every team grant on that server. When it ends, it still wins, as no access. An admin needs neither.">
            {!bypassAll && access.length > 0 && (
              <div className="qh-eff-tiers">
                <div className="qh-chips" role="group" aria-label="Show rows of one tier">
                  {EFF_TIER_FILTERS.map(([f, label]) => (
                    <button key={f} type="button" className={'qh-chip' + (tierF === f ? ' is-active' : '')}
                      aria-pressed={tierF === f ? 'true' : 'false'} onClick={() => setTierF(f)}>
                      {label}<span className="qh-chipn">{tierCount(f)}</span>
                    </button>
                  ))}
                </div>
                {asOf && <span className="qh-eff-asof">As of {asOf} today</span>}
              </div>
            )}
            {access.length === 0 && autos.length === 0 && !ap && !blocked.length && <EffNone />}
            {access.length === 0 && (autos.length > 0 || ap || blocked.length > 0) && <div className="qh-eff-empty">No grant on any connection.</div>}
            {bypassAll
              ? <div className="qh-eff-row"><div className="qh-eff-row-main"><span className="qh-eff-conn">Every connection</span><span className="qh-eff-dbs"><EffDbs all /></span><TierBadge tier="DDL" sm /><span className="qh-eff-src is-admin">Admin bypass</span><span className="qh-eff-ends is-open">While admin</span></div>
                  <div className="qh-eff-notes"><div className="qh-eff-note">No grant is consulted for a super-admin, so none is listed. Their own grants, if any, change nothing.</div></div></div>
              : <div className="qh-eff-list">
                  {shownRows.map(t => <EffAccessRow key={t.key || t.connectionId + ':' + t.source + ':' + t.tier} t={t} notes={effRowNotes(st, eff, t)} />)}
                  {tierF !== 'all' && shownRows.length === 0 && <div className="qh-eff-empty">No row at this tier.</div>}
                  {tierF === 'all' && blocked.map(b => <EffBlockedRow key={b.connectionId + ':' + (b.databases || ['*']).join(',')} b={b} />)}
                </div>}
          </EffSection>

          <EffSection title="Auto-approved" tone="warn" sub="Queries matching these run without anyone looking. Every run is still in the audit log.">
            {autos.length
              ? <div className="qh-eff-list">{autos.map((a, i) => <EffAutoRow key={i} a={a} own="Own exemption" />)}</div>
              : <div className="qh-eff-empty">Nothing — every query they submit is reviewed.</div>}
          </EffSection>

          <EffSection title="As an approver" sub="Approval is team × connection × tier. It has no database dimension.">
            {ap ? (
              <div className="qh-eff-appr">
                <div className="qh-eff-appr-say"><EffIcon.shield />{effApproverSentence(ap)}</div>
                {effSelfSentence(ap) && <div className="qh-eff-note">{effSelfSentence(ap)}</div>}
                <div className="qh-eff-appr-facts">
                  <span className={'qh-eff-fact' + (ap.canGrant ? ' is-on' : '')}>{ap.canGrant ? 'Can grant access to others' : 'Cannot grant access'}</span>
                  {cap != null && <span className="qh-eff-fact">Result cap {cap.toLocaleString('en-GB')} rows</span>}
                </div>
              </div>
            ) : <div className="qh-eff-empty">Not an approver.{cap != null ? ' Result cap ' + cap.toLocaleString('en-GB') + ' rows (personal override).' : ''}</div>}
          </EffSection>
        </>
      )}
    </div>
  );
}

// ---------- A team ----------
function EffTeam({ st, subject, onOpenPerson }) {
  const [eff, setEff] = useEff(null);
  const [failed, setFailed] = useEff(false);
  const load = React.useCallback(() => {
    setFailed(false); setEff(null);
    st.teamEffectiveAccess(subject.id).then(setEff).catch(() => setFailed(true));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [subject.id]);
  React.useEffect(() => { load(); }, [load]);
  const access = (eff && eff.access) || [];
  const autos = (eff && eff.autoApprove) || [];
  const members = (eff && eff.members) || [];
  const approvers = (eff && eff.approvers) || [];
  const synced = eff && eff.team && eff.team.syncedFrom;
  // One row per connection here, but count distinct anyway: the person payload
  // already repeats `connectionId`, and a count that depends on which does is
  // a count that will be wrong the day this one does too.
  const nConn = new Set(access.map(t => t.connectionId)).size;

  return (
    <div className="qh-eff-body">
      <div className="qh-eff-head">
        <span className="qh-peravatar lg is-team">{subject.name.slice(0, 2).toUpperCase()}</span>
        <div className="qh-eff-head-main">
          <div className="qh-eff-head-name">{subject.name}{synced && <span className="qh-perkind" title={'The pod sync owns this team’s membership: ' + synced}>synced</span>}</div>
          <div className="qh-eff-head-id">{subject.desc || 'Team'} · {subject.members.length} member{subject.members.length === 1 ? '' : 's'}</div>
        </div>
      </div>

      {!eff && !failed && <EffSkeleton />}
      {failed && <EffFailed who={subject.name} onRetry={load} />}
      {eff && (
        <>
          <div className="qh-eff-sum">
            {nConn ? 'Members can query ' + nConn + ' connection' + (nConn === 1 ? '' : 's') + ' through this team' : 'Grants nothing'}
            {autos.length > 0 && <> · <b className="qh-eff-sum-warn">{autos.length} auto-approved</b></>}
          </div>

          <EffSection title="Members can query" sub="What this team gives every member. A member with their own grant on the same server is the exception: that grant decides for them, also after it ends.">
            {access.length === 0
              ? <EffNone team />
              : <div className="qh-eff-list">{access.map(t => (
                <EffAccessRow key={t.key || t.connectionId} t={t} notes={(t.overriddenFor || []).map(o => {
                  const on = o.databases && o.databases.indexOf('*') < 0 ? ' on ' + o.databases.join(', ') : '';
                  const who = <button className="qh-eff-inlink" onClick={() => onOpenPerson(o.handle)}>{qhPersonName(o.name)}</button>;
                  // CODE's rule 2, in the words CODE asked for: an ended own grant
                  // is NOT dropped from this list — it is the reason they have nothing.
                  return o.expired
                    ? <span className="qh-eff-note-warn">For {who}, their own grant{on} ended on {effDate(o.expiresAt)}; the team's does not apply to them.</span>
                    : <>For {who} their own {o.tier} grant{on} applies instead; the team's does not reach them on this server.</>;
                })} />))}</div>}
          </EffSection>

          <EffSection title="Auto-approved" tone="warn" sub="Every member's matching queries run without anyone looking.">
            {autos.length
              ? <div className="qh-eff-list">{autos.map((a, i) => <EffAutoRow key={i} a={a} own="Team exemption" />)}</div>
              : <div className="qh-eff-empty">Nothing — every member's query is reviewed.</div>}
          </EffSection>

          <EffSection title="Who approves their requests" sub="Approvers scoped to this team, plus every super-admin.">
            <div className="qh-eff-list">
              {approvers.map(a => (
                <div key={a.handle} className="qh-eff-row"><div className="qh-eff-row-main">
                  <button className="qh-eff-inlink is-strong" onClick={() => onOpenPerson(a.handle)}>{qhPersonName(a.name)}</button>
                  <span className="qh-eff-dbs">on {a.scopeTargetsAll ? 'every connection' : a.scopeTargets.join(', ')}</span>
                  <span className="qh-eff-appr-tier">up to {a.maxTier || 'any tier'}</span>
                </div></div>))}
              <div className="qh-eff-empty">{approvers.length ? 'And' : 'No approver is scoped to this team — only'} {eff.superApprovers} super-admin{eff.superApprovers === 1 ? '' : 's'}.</div>
            </div>
          </EffSection>

          <EffSection title={'Members · ' + members.length} sub={synced ? 'Membership comes from ' + synced + '.' : null}>
            {members.length === 0 ? <div className="qh-eff-empty">Nobody is in this team, so what it grants reaches nobody.</div> : (
              <div className="qh-eff-members">{members.map(m => (
                <button key={m.handle} className={'qh-eff-member' + (m.enabled ? '' : ' is-off')} onClick={() => onOpenPerson(m.handle)}>
                  <span className="qh-eff-member-n">{qhPersonName(m.name)}</span><span className="qh-eff-member-h">{m.handle}</span><EffIcon.arrow />
                </button>))}</div>
            )}
          </EffSection>
        </>
      )}
    </div>
  );
}

// ---------- The screen ----------
// A DBA (2026-10-23, PLA-1592 U13) reads one person's access, and nothing else
// here: GET /admin/people, /admin/teams and the team view need a super-admin.
// So for a DBA the list is the people of the approval queue, and a Slack id or
// local:<name> typed in the search opens that person directly.
const EFF_PRINCIPAL_RE = /^(?:[UW][A-Z0-9]{8,}|local:[A-Za-z0-9._-]{1,64})$/;
function effQueuePeople(st) {
  const out = [], seen = {};
  const add = (id, name, initials) => {
    if (!id || seen[id]) return;
    seen[id] = 1;
    const ini = initials || (name ? qhPersonName(name).split(/\s+/).slice(0, 2).map(w => w.charAt(0).toUpperCase()).join('') : null);
    out.push({ id, handle: id, slackId: id, name: name || null, initials: ini || null });
  };
  (st.queue || []).forEach(it => it.submitter && add(it.submitter.slackId, it.submitter.name, it.submitter.initials));
  (st.manualRuns || []).forEach(it => it.requester && add(it.requester.slackId, it.requester.name, null));
  return out;
}
// The person named in `#admin/effective?person=<id>` (the queue's "View
// access" button). '' when the hash names nobody.
function effHashPerson() {
  const h = typeof location !== 'undefined' ? (location.hash || '') : '';
  const m = h.match(/^#admin\/effective\?(?:.*&)?person=([^&]+)/i);
  if (!m) return '';
  try { return decodeURIComponent(m[1]); } catch (e) { return ''; }
}
Object.assign(window, { effHashPerson, effHowText, effEndsDiffer });
function EffectiveAccessView({ st, user }) {
  const full = !!(user && user.role === 'super');
  const [kind, setKind] = useEff('person');
  const [q, setQ] = useEff('');
  const [pick, setPick] = useEff(() => { const id = effHashPerson(); return id ? { kind: 'person', key: id } : null; });   // { kind, key }
  const [typed, setTyped] = useEff(() => { const id = effHashPerson(); return id && !(user && user.role === 'super') ? { id, handle: id, slackId: id, name: null, initials: null } : null; }); // a person a DBA opened by id
  const people = full ? (st.people || []) : effQueuePeople(st).concat(typed && !effQueuePeople(st).some(p => p.id === typed.id) ? [typed] : []);
  const teams = full ? (st.teams || []) : [];
  const t = q.trim().toLowerCase();
  const pList = people.filter(p => !t || [p.name, p.handle, p.slackId, p.id].filter(Boolean).join(' ').toLowerCase().includes(t));
  const tList = teams.filter(x => !t || (x.name + ' ' + (x.desc || '')).toLowerCase().includes(t));
  const asId = q.trim();
  const canLookUp = !full && EFF_PRINCIPAL_RE.test(asId) && !people.some(p => p.id === asId);
  const lookUp = () => { setTyped({ id: asId, handle: asId, slackId: asId, name: null, initials: null }); setKind('person'); setPick({ kind: 'person', key: asId }); setQ(''); };
  const openPerson = (h) => { setKind('person'); setPick({ kind: 'person', key: h }); };
  const openTeam = full ? (tm) => { setKind('team'); setPick({ kind: 'team', key: tm.id || tm.name }); } : null;
  const person = pick && pick.kind === 'person' ? people.find(p => p.handle === pick.key || p.id === pick.key) : null;
  const team = pick && pick.kind === 'team' ? teams.find(x => x.id === pick.key || x.name === pick.key) : null;

  return (
    <div className="qh-eff">
      <aside className="qh-eff-pick">
        <div className="qh-eff-pick-top">
          <div className="qh-aview-title">Effective access</div>
          <div className="qh-aview-sub">{full ? 'What a person or a team can actually reach, and why.' : 'What a person can actually reach, and why. Pick someone from the queue, or enter a Slack id.'}</div>
          {full && <div className="qh-seg qh-seg-sm qh-eff-kind">
            <button className={'qh-seg-opt' + (kind === 'person' ? ' is-active' : '')} onClick={() => setKind('person')}>People · {people.length}</button>
            <button className={'qh-seg-opt' + (kind === 'team' ? ' is-active' : '')} onClick={() => setKind('team')}>Teams · {teams.length}</button>
          </div>}
          <div className="qh-search sm">
            <span className="qh-search-ic"><EffIcon.search /></span>
            <input className="qh-search-in" placeholder={kind === 'person' ? (full ? 'Name, handle or Slack id' : 'Name, or a Slack id to look up') : 'Team name'} value={q} onChange={e => setQ(e.target.value)}
                   onKeyDown={e => { if (e.key === 'Enter' && canLookUp) lookUp(); }} />
          </div>
          {!full && <div className="qh-eff-pick-k">People in the queue · {effQueuePeople(st).length}</div>}
        </div>
        <div className="qh-eff-pick-list">
          {canLookUp && <button className="qh-eff-pick-row" onClick={lookUp}>
            <span className="qh-peravatar sm"><EffIcon.search /></span>
            <span className="qh-eff-pick-main"><span className="qh-eff-pick-n">Look up {asId}</span><span className="qh-eff-pick-h">Not in the queue</span></span>
          </button>}
          {kind === 'person' ? pList.map(p => (
            <button key={p.handle} className={'qh-eff-pick-row' + (person && person.handle === p.handle ? ' is-on' : '') + (p.enabled === false ? ' is-off' : '')} onClick={() => openPerson(p.handle)}>
              <span className="qh-peravatar sm">{p.initials || '?'}</span>
              <span className="qh-eff-pick-main"><span className="qh-eff-pick-n">{p.name ? qhPersonName(p.name) : p.handle}</span><span className="qh-eff-pick-h">{p.handle}</span></span>
              {p.enabled === false && <span className="qh-perkind is-off">disabled</span>}
            </button>
          )) : tList.map(x => (
            <button key={x.id} className={'qh-eff-pick-row' + (team && team.id === x.id ? ' is-on' : '')} onClick={() => openTeam(x)}>
              <span className="qh-peravatar sm is-team">{x.name.slice(0, 2).toUpperCase()}</span>
              <span className="qh-eff-pick-main"><span className="qh-eff-pick-n">{x.name}</span><span className="qh-eff-pick-h">{x.members.length} member{x.members.length === 1 ? '' : 's'}</span></span>
            </button>
          ))}
          {(kind === 'person' ? pList : tList).length === 0 && !canLookUp && <div className="qh-eff-empty">{q.trim() ? <>Nobody matches “{q.trim()}”.</> : full ? 'Nobody to show.' : 'Nobody waits in the queue. Enter a Slack id to look someone up.'}</div>}
        </div>
      </aside>
      <div className="qh-eff-main">
        {person ? <EffPerson key={'p' + person.handle} st={st} subject={person} onOpenTeam={openTeam} />
          : !full && !person ? <div className="qh-eff-intro"><div className="qh-eff-intro-t">Pick someone on the left</div>
              <div className="qh-eff-intro-p">Shows every connection and database they can query, its source and its end date. Also shows what is auto-approved and what they approve. Only a super-admin can change access.</div></div>
          : team ? <EffTeam key={'t' + team.id} st={st} subject={team} onOpenPerson={openPerson} />
          : <div className="qh-eff-intro"><div className="qh-eff-intro-t">Pick someone on the left</div>
              <div className="qh-eff-intro-p">Shows every connection and database they can query, its source and its end date. Also shows what is auto-approved and what they approve. A submission resolves access the same way.</div></div>}
      </div>
    </div>
  );
}

Object.assign(window, { EffectiveAccessView });
