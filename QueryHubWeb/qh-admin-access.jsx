// QueryHub Admin — access-control views (super-admin): Grants, Auto-approve, Admin scopes, Teams, Connections.
const { useState: useAcc } = React;

const QH_TIERS = ['RO', 'RW', 'DDL'];
// A tier travels as the wire value and shows as a word. RO, RW and DDL are the
// query vocabulary, but a ceiling is a sentence about permission. The lookup
// ignores case. The field was lowercase on the wire until 2026-09-07, and a
// lookup that missed showed a ceiling in force as no ceiling at all.
// Moved here from qh-admin-roles.jsx on 2026-10-21: the access editor names its
// levels with the same words. This file loads first, so the Roles screen reads
// both names off window.
const QH_TIER_WORD = { RO: 'Read', RW: 'Write', DDL: 'Schema' };
function qhTierWord(t) { return t ? (QH_TIER_WORD[String(t).toUpperCase()] || t) : null; }

// Small reusable icons for this file (distinct from qh-admin.jsx AdminIcons).
const AIcon = {
  search: () => <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round"><circle cx="11" cy="11" r="7" /><path d="M21 21l-4.3-4.3" /></svg>,
  plus: () => <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round"><path d="M12 5v14M5 12h14" /></svg>,
  x: () => <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round"><path d="M6 6l12 12M18 6L6 18" /></svg>,
  check: () => <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="3" strokeLinecap="round" strokeLinejoin="round"><path d="M20 6L9 17l-5-5" /></svg>,
  edit: () => <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M12 20h9" /><path d="M16.5 3.5a2.1 2.1 0 013 3L7 19l-4 1 1-4z" /></svg>,
  lock: () => <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><rect x="4" y="11" width="16" height="10" rx="2" /><path d="M8 11V8a4 4 0 018 0v3" /></svg>,
  alert: () => <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9" /><path d="M12 7.5v5.5M12 16.5v.01" /></svg>,
};

// An inline "are you sure" row (2026-10-24). DESIGN.md section 3: a destructive
// admin action asks in a row, never in a browser confirm(). The caller keeps
// its own open state, so one row is open per list. Cancel only closes.
function InlineConfirm({ say, confirmLabel, cancelLabel, danger, busy, onConfirm, onCancel }) {
  return (
    <div className="qh-revokeconfirm" role="alert">
      <span className="qh-revokeconfirm-say">{say}</span>
      <button type="button" className="qh-btn qh-btn-ghost qh-btn-sm" disabled={!!busy} onClick={onCancel}>{cancelLabel || 'Keep'}</button>
      <button type="button" className={'qh-btn qh-btn-sm ' + (danger ? 'qh-btn-danger' : 'qh-btn-primary')} disabled={!!busy} onClick={onConfirm}>{confirmLabel || 'Confirm'}</button>
    </div>
  );
}

function TierSelect({ value, onChange, tiers }) {
  return (
    <div className="qh-seg qh-seg-sm">
      {(tiers || QH_TIERS).map(v => <button key={v} className={'qh-seg-opt' + (value === v ? ' is-active' : '')} onClick={() => onChange(v)}><TierBadge tier={v} sm /></button>)}
    </div>
  );
}

// The words and the class come from `qhEndState` (qh-data.jsx, 2026-10-23), the
// one rule for "ends soon" on every screen. This used to count days on its own
// with a three-day "soon", and the Grants, Auto-approve and Admin scopes
// screens now need the same seven days. `none` is the caller's word.
function expiryLabel(iso, none) {
  const e = qhEndState(iso);
  if (e.state === 'none') return { text: none || 'No end date', cls: '', state: 'none' };
  return { text: e.label, cls: e.state === 'ended' ? 'is-exp' : e.state === 'soon' ? 'is-soon' : '', state: e.state };
}
// Standing grants can expire as of migration 096 (CODE brief 2026-08-15 (c)) —
// until then only auto-approve was time-bounded and this control was removed
// from here on that word. NULL stays the common case (every live grant has it),
// so "No end date" is the default and the date field only appears when an end is
// actually wanted. A picked day is read as THROUGH that day (23:59 local):
// "until Friday" includes Friday, and expiring at 00:00 would cut a day short.
const expDay = (d) => new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 10);
const expToday = () => expDay(new Date());
function expForm(iso) { return iso ? { ttl: 'date', expDate: expDay(new Date(iso)) } : { ttl: 'none', expDate: '' }; }
// `base` (2026-10-23): the moment a quick pick counts from. Extend counts from
// the grant's current end, so "+7 days" never moves an end that is three
// weeks away to one that is one week away. It is never earlier than now.
// `maxDays` (2026-10-24): the limit of an auto-approve rule. A picked day ends
// at 23:59:59, and a quick pick counts from now, so either can land after the
// limit by hours. The end is clamped to the limit minus one minute, which the
// server (it takes five minutes of clock room) then accepts.
function expIso(f, base, maxDays) {
  if (!f.ttl || f.ttl === 'none') return null;
  let at;
  if (f.ttl === 'date') at = f.expDate ? new Date(f.expDate + 'T23:59:59').getTime() : null;
  else at = Math.max(Date.now(), base ? new Date(base).getTime() || 0 : 0) + 1000 * 86400 * parseInt(f.ttl);
  if (at === null) return null;
  if (maxDays) at = Math.min(at, endCeiling(maxDays));
  return qhIso(new Date(at));
}
// The server refuses a past date with 400 rather than accepting it inert — a
// grant that is dead on arrival still reads to the admin as "access given". The
// input carries `min` and Save refuses, so that 400 is a backstop, not the UI.
function expBad(f) { return f.ttl === 'date' && (!f.expDate || f.expDate < expToday()); }

// ---- An auto-approve rule needs an end (2026-10-24) ----
// The server refuses a rule with no end and one that ends later than
// `auto_approve_max_days` from now (HTTP 400 `end_required`, `end_too_far`). So
// every form that makes a rule picks an end, hides "No end date", and stops at
// that limit. `maxDays` is `st.autoMaxDays` (GET /admin/auto-grants `maxDays`).
const AUTO_MAX_DEFAULT = 90;
// A rule is RO or RW. The server refuses DDL with `tier_not_allowed`.
const AUTO_TIER_SAY = 'An auto-approve rule can be RO or RW. Schema changes always need a DBA.';
function autoMaxOf(st) { const n = Math.floor(Number(st && st.autoMaxDays)); return n >= 1 ? n : AUTO_MAX_DEFAULT; }
// +7, +30 and +90 days where they fit, and the limit itself.
function endPicks(maxDays) { return [7, 30, 90].filter(d => d < maxDays).concat([maxDays]); }
// The form starts on 30 days, or on the limit when that is shorter.
function endDefault(maxDays) { return String(Math.min(30, maxDays)); }
function endCeiling(maxDays) { return Date.now() + maxDays * 86400000 - 60000; }
// The last day the date field offers.
function expMaxDay(maxDays) { return expDay(new Date(Date.now() + maxDays * 86400000)); }
// A rule's current end can be kept only while it is within the limit.
function endKeepable(iso, maxDays) { return !!iso && new Date(iso).getTime() <= Date.now() + maxDays * 86400000; }
// Why this end cannot be saved as a rule, or null. The reason goes on the Save
// button's title.
function autoEndWhy(f, maxDays) {
  const tooFar = 'The end can be at most ' + maxDays + ' days from now.';
  if (!f.ttl || f.ttl === 'none') return 'Pick an end date. An auto-approve rule cannot be open-ended.';
  if (f.ttl === 'keep') return endKeepable(f.expiresAt, maxDays) ? null : 'Pick a new end date. ' + tooFar;
  if (f.ttl === 'date') {
    if (!f.expDate) return 'Pick an end date.';
    if (f.expDate < expToday()) return 'Pick a date from today on.';
    return f.expDate > expMaxDay(maxDays) ? tooFar : null;
  }
  const d = parseInt(f.ttl, 10);
  return d >= 1 && d <= maxDays ? null : tooFar;
}
// The state of an end picker as a form opens on a rule: keep a good end, else
// start on the default.
function autoEndInit(iso, maxDays) {
  return { ttl: endKeepable(iso, maxDays) ? 'keep' : endDefault(maxDays), expDate: '' };
}
// Expiry only ever REMOVES: an expired user grant does not fall back to the
// team's, because a user row is usually written to NARROW what a team allows
// and falling through would widen access on the day it was meant to end.
function ExpiryNote({ f, subjectType }) {
  if (!f.ttl || f.ttl === 'none') return null;
  return <div className="qh-exp-note">Access stops on this date{subjectType === 'user' ? ' — it does not use a team grant instead' : ''}. Re-granting later replaces the date, or clears it.</div>;
}
// `required` (2026-10-24): the end cannot be empty, so there is no "No end date",
// the picks stop at `maxDays` and the date field has a `max`. `keepLabel` adds
// "Keep the current end" for an edit. Without `required` nothing changes.
// `defaultDays` (2026-10-24) adds that many days to the quick picks when they
// are not there yet, so a form can open on the server's default (an
// access-request approval: `access_grant_default_days`).
function qhPicksWith(picks, extra) {
  const n = Math.floor(Number(extra));
  return n >= 1 && picks.indexOf(n) < 0 ? picks.concat([n]).sort((a, b) => a - b) : picks;
}
function ExpiryPick({ f, onChange, required, maxDays, keepLabel, defaultDays }) {
  const ttl = f.ttl || 'none';
  const picks = required ? endPicks(maxDays) : qhPicksWith([7, 30, 90], defaultDays);
  const bad = required ? !!autoEndWhy(f, maxDays) : expBad(f);
  return (
    <div className="qh-exppick">
      <select className="qh-select" aria-label={required ? 'End date, required' : undefined} value={ttl} onChange={e => onChange({ ttl: e.target.value, expDate: e.target.value === 'date' ? (f.expDate || expToday()) : f.expDate })}>
        {keepLabel && <option value="keep">{keepLabel}</option>}
        {!required && <option value="none">No end date</option>}
        {required && ttl === 'none' && <option value="none" disabled>Pick an end…</option>}
        {picks.map(d => <option key={d} value={String(d)}>{d} days</option>)}
        <option value="date">Until a date…</option>
      </select>
      {ttl === 'date' && <input type="date" className={'qh-input qh-input-sm qh-input-date' + (bad ? ' is-err' : '')} min={expToday()} max={required ? expMaxDay(maxDays) : undefined} value={f.expDate} onChange={e => onChange({ ttl: 'date', expDate: e.target.value })} />}
    </div>
  );
}
function ExpiryChip({ iso }) { return iso ? <EndChip iso={iso} /> : null; }
// The end of a grant, a rule or a scope as one chip (2026-10-23). Text, never
// colour alone: "Ends soon · 2d left", "Ended 6d ago", "45d left", or the
// caller's word for no end ("No end date", "Permanent"). The exact moment is on
// hover, in the fleet's time zone.
function EndChip({ iso, none }) {
  const ex = expiryLabel(iso, none);
  return <span className={'qh-expiry qh-endchip ' + ex.cls} data-end={ex.state} title={iso ? (ex.state === 'ended' ? 'Ended ' : 'Ends ') + qhFmt(iso) : undefined}>{ex.text}</span>;
}
// Quick picks for an end date (2026-10-23): +7, +30 and +90 days, a date
// field, and "No end date" where the caller allows one. Pills, not a select,
// so every choice is in view. The state is ExpiryPick's ({ ttl, expDate }), so
// `expIso` and `expBad` read both. `keep` adds "Keep the current end" for an
// edit that should not move the end at all. `base` is what the picks count
// from, and each pick shows the day it lands on.
function EndPick({ f, onChange, base, none, keep, label }) {
  const opts = [['7', '+7 days'], ['30', '+30 days'], ['90', '+90 days'], ['date', 'Pick a date']];
  if (none) opts.push(['none', 'No end date']);
  if (keep) opts.unshift(['keep', 'Keep the current end']);
  const lands = (v) => (v === 'date' || v === 'none' || v === 'keep') ? undefined : 'Ends ' + qhFmt(expIso({ ttl: v }, base));
  return (
    <div className="qh-endpick" role="group" aria-label={label || 'End date'}>
      <div className="qh-seg qh-seg-sm">
        {opts.map(([v, l]) => <button key={v} type="button" aria-pressed={f.ttl === v} title={lands(v)} className={'qh-seg-opt' + (f.ttl === v ? ' is-active' : '')}
          onClick={() => onChange({ ttl: v, expDate: v === 'date' ? (f.expDate || expToday()) : f.expDate })}>{l}</button>)}
      </div>
      {f.ttl === 'date' && <input type="date" aria-label="End date" className={'qh-input qh-input-sm qh-input-date' + (expBad(f) ? ' is-err' : '')} min={expToday()} value={f.expDate} onChange={e => onChange({ ttl: 'date', expDate: e.target.value })} />}
    </div>
  );
}
// Database multi-pick for a per-connection grant: "All databases" (['*']) or a
// specific set. Picking a specific db drops '*'; clearing all falls back to '*'.
// `bare` drops the inline "Databases" label, for a form that puts its labels in
// a column of their own (the access editor, 2026-10-21). `aria-pressed` says
// which chips are on without the colour.
function DbMultiPick({ conns, connectionId, databases, onChange, bare }) {
  const conn = (conns || []).find(c => c.id === connectionId) || { databases: [] };
  const all = !databases || databases.length === 0 || databases.includes('*');
  const toggleDb = (id) => {
    const base = all ? [] : databases.filter(x => x !== '*');
    const next = base.includes(id) ? base.filter(x => x !== id) : [...base, id];
    onChange(next.length === 0 ? ['*'] : next);
  };
  return (
    <div className="qh-dbpick">
      {!bare && <span className="qh-dbpick-lbl">Databases</span>}
      <button type="button" aria-pressed={all} className={'qh-dbpick-all' + (all ? ' is-on' : '')} onClick={() => onChange(['*'])}>All databases</button>
      {conn.databases.map(d => {
        const on = !all && databases.includes(d.id);
        return <button key={d.id} type="button" aria-pressed={on} className={'qh-dbpick-db' + (on ? ' is-on' : '')} onClick={() => toggleDb(d.id)}>{d.name}</button>;
      })}
    </div>
  );
}
// Connection pickers list disabled targets too — a grant can legitimately be
// written before a target is enabled — so the label has to say which is which,
// or a grant that silently does nothing looks like a grant that works.
// `accConnState` is that rule as a word, for a picker that shows it as a chip.
function accConnState(c) { return c.deleted ? 'deleted' : c.enabled === false ? 'disabled' : null; }
function connLabel(c) { const s = accConnState(c); return s ? c.name + ' (' + s + ')' : c.name; }
// A PERSON is printed as a name (`qhPersonName`, qh-data.jsx 2026-09-17): the
// directory's `name` is a handle wherever the profile carried none, and the
// fallback here is the handle itself. A TEAM goes through untouched — a team id
// is not a person's name, and rewriting it would invent words.
function subjLabel(people, subjectType, subject) {
  if (subjectType === 'user') { const p = (people || []).find(x => x.handle === subject); return qhPersonName(p ? p.name : subject); }
  return subject;
}
// GET /admin/grants resolves the display name server-side as `subjectName`,
// against BOTH people tables (CODE brief 2026-08-21 §1). The client-side lookup
// above can only see the requester roster, so an **admin-only principal** — an
// admins row with no requesters row — rendered as a raw handle beside rows that
// rendered as names. `subjLabel` stays as the fallback for a row this client
// built locally and has not reloaded yet.
// For a team `subjectName` is the TEAM NAME rather than null, so the handle line
// below is suppressed by `subjectType`, never by a missing name.
function grantName(g, people) {
  if (g.subjectName) return g.subjectType === 'user' ? qhPersonName(g.subjectName) : g.subjectName;
  return subjLabel(people, g.subjectType, g.subject);
}

// Shared controls: search box + group-by segmented.
function AccSearch({ q, setQ, placeholder }) {
  return (
    <div className="qh-search sm">
      <span className="qh-search-ic"><AIcon.search /></span>
      <input className="qh-search-in" placeholder={placeholder} value={q} onChange={e => setQ(e.target.value)} />
      {q && <button className="qh-search-x" onMouseDown={e => { e.preventDefault(); setQ(''); }} aria-label="Clear"><AIcon.x /></button>}
    </div>
  );
}
function AccGroupBy({ group, setGroup, options, label }) {
  return (
    <div className="qh-groupby">
      <span className="qh-groupby-label">{label || 'Group by'}</span>
      <div className="qh-seg qh-seg-sm">{options.map(([v, l]) => <button key={v} className={'qh-seg-opt' + (group === v ? ' is-active' : '')} onClick={() => setGroup(v)}>{l}</button>)}</div>
    </div>
  );
}
function accGroup(rows, keyFn) {
  const m = new Map();
  rows.forEach(r => { const k = keyFn(r); if (!m.has(k)) m.set(k, []); m.get(k).push(r); });
  return [...m.entries()].sort((a, b) => a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : 0);
}

// ---------- Subject combo: pick a person, or type a principal id ----------
// A <select> over the existing people list was the ONLY thing blocking "add a
// person" (CODE brief 2026-08-22 §3). `POST /admin/grants` has always accepted
// any principal id, including a Slack id QueryHub has never seen: `grants.grant`
// whitelists them, fills name / email / tz from Slack and writes the grant in one
// transaction. **Granting access IS the create** — there is no POST
// /admin/people and there should not be, since a person with no grants is a row
// that does nothing. What was missing was a control that accepts an id.
// `GET /admin/people/resolve` is what makes a mistyped id catchable BEFORE the
// grant exists: `known: false` with a name filled in means "not in QueryHub yet,
// but the directory says this is who it is"; a null name means nobody has that id.
//
// A disabled person shows a "Disabled" tag (2026-12-04). With `refuseDisabled`
// the option cannot be picked: the server refuses a grant to a disabled person
// (409 `person_disabled`), so the picker says so before the click. Set it where
// the save writes a per-person grant, and nowhere else.
const QH_PERSON_OFF_SAY = 'This person is disabled. Enable the person first, then grant access.';
function PersonPick({ people, value, onChange, resolve, search, autoFocus, refuseDisabled }) {
  const [q, setQ] = useAcc(null);      // null = not editing; the box shows `value`
  const [hi, setHi] = useAcc(0);
  const [res, setRes] = useAcc(null);
  // A directory lookup (2026-11-13): { q, pending } then { q, people, status, more } or { q, error }.
  const [found, setFound] = useAcc(null);
  // The text being typed survives a close and a refocus (2026-11-13): a switch
  // to another window and back focused the box again, and focus reset it to ''.
  const draftRef = React.useRef('');
  const open = q !== null;
  const wrapRef = qhUseDismiss(open, () => setQ(null));
  const known = (people || []).find(p => p.handle === value || p.id === value) || null;
  // Accents and case do not matter, as in the server directory: "dogukan" finds "Do\u011fukan".
  const term = qhFoldText((q || '').trim());
  const list = (people || []).filter(p => !term || qhFoldText(p.name + ' ' + p.handle).includes(term)).slice(0, 8);
  const raw = (q || '').trim();
  // GET /admin/people/directory finds a person by Slack id, email or name, in
  // QueryHub and in the Slack directory. Without it, the typed text can only be
  // used as an id, as before.
  const doSearch = search || (typeof qhApi !== 'undefined' && qhApi && qhApi.adminPeopleDirectory) || null;
  const looksId = qhPrincipalIdLike(raw);
  const notListed = !!raw && !(people || []).some(p => p.handle === raw);
  // The typed text is offered as an id only when it is not already someone in
  // the list — "use Elena Silva" as a principal id is not a thing anyone wants.
  const asId = notListed && (looksId || (!doSearch && /^[A-Za-z0-9._@-]{3,}$/.test(raw))) ? raw : null;
  const done = found && found.q === raw && !found.pending;
  const asFind = notListed && !looksId && doSearch && raw.length >= 2 && !done ? raw : null;
  const hits = done && found.people
    ? found.people.filter(h => h && h.principal && !list.some(p => p.handle === h.principal || p.id === h.principal)) : [];
  const opts = [
    ...list.map(p => ({ kind: 'person', p })),
    ...(asId ? [{ kind: 'id' }] : []),
    ...(asFind ? [{ kind: 'find' }] : []),
    ...hits.map(h => ({ kind: 'hit', h })),
  ];
  const n = opts.length;
  // The server's rule: a person is disabled when a requester row says so and
  // the person is not an admin. `GET /admin/people` also lists admin-only and
  // grant-only rows with `enabled: false`. A grant to them is allowed, so the
  // picker marks only `kind: 'requester'` rows. A directory hit is disabled
  // only when QueryHub knows the person and the person is not an admin. For a
  // person who is not in QueryHub yet, `enabled: false` means "not added".
  const personOff = (p) => !!p && p.enabled === false && (p.kind == null || p.kind === 'requester');
  const hitOff = (h) => !!(h && h.known && h.enabled === false && !h.admin);
  const offId = (id) => !!id && (people || []).some(p => personOff(p) && (p.handle === id || p.id === id));
  const isOff = (o) => o.kind === 'person' ? personOff(o.p)
    : o.kind === 'hit' ? hitOff(o.h)
    : o.kind === 'id' ? offId(raw) : false;
  const refused = (o) => !!refuseDisabled && isOff(o);
  const pickPerson = (h) => { draftRef.current = ''; onChange(h); setRes(null); setQ(null); };
  const useId = (id) => {
    draftRef.current = '';
    onChange(id); setQ(null); setRes({ principal: id, pending: true });
    Promise.resolve(resolve ? resolve(id) : null)
      .then(r => setRes(r ? { ...r, principal: r.principal || id } : null))
      // The server resolves the principal again when it writes the grant, so a
      // failed lookup is a note, not a block.
      .catch(() => setRes({ principal: id, failed: true }));
  };
  const runFind = (text) => {
    setFound({ q: text, pending: true });
    Promise.resolve().then(() => doSearch(text))
      .then(r => setFound({ q: text, people: (r && r.people) || [], status: (r && r.directory) || 'ok', more: !!(r && r.more), hiddenOutside: Number((r && r.hiddenOutside) || 0) }),
        e => setFound({ q: text, error: (e && e.message) || 'The directory could not be read.' }));
  };
  // A directory hit carries the `resolve` shape, so the note below words it.
  const pickHit = (h) => { draftRef.current = ''; onChange(h.principal); setRes({ ...h }); setQ(null); setFound(null); };
  const act = (o) => {
    if (!o || refused(o)) return;
    if (o.kind === 'person') pickPerson(o.p.handle);
    else if (o.kind === 'id') useId(raw);
    else if (o.kind === 'find') runFind(raw);
    else if (o.kind === 'hit') pickHit(o.h);
  };
  const commit = () => act(opts[hi]);
  const note = () => {
    if (refuseDisabled && value && (personOff(known)
        || (res && res.principal === value && hitOff(res)))) {
      return <span className="qh-pcombo-note is-bad">{QH_PERSON_OFF_SAY}</span>;
    }
    if (!value || known || !res || res.principal !== value) return null;
    if (res.pending) return <span className="qh-pcombo-note">Checking <b>{value}</b>…</span>;
    if (res.failed) return <span className="qh-pcombo-note">Couldn’t check <b>{value}</b> just now — it is resolved again when the grant is written.</span>;
    if (res.known) return <span className="qh-pcombo-note">{res.name || value} is already in QueryHub{res.admin ? ', as an admin' : ''}.</span>;
    if (res.name) return <span className="qh-pcombo-note is-new">Not in QueryHub yet — the directory says this is <b>{res.name}</b>{res.email ? ' · ' + res.email : ''}. Saving access adds them.</span>;
    return <span className="qh-pcombo-note is-bad">Nobody in the directory has the id <b>{value}</b>. Check it before saving — the grant would be written against a principal that cannot sign in.</span>;
  };
  const optCls = (i) => 'qh-pcombo-opt' + (i === hi ? ' is-hi' : '');
  // Props for an option: a refused one is aria-disabled and says why on hover.
  const optOff = (o) => refused(o) ? { 'aria-disabled': 'true', title: QH_PERSON_OFF_SAY } : {};
  const offTag = (o) => isOff(o) ? <span className="qh-pcombo-off">Disabled</span> : null;
  return (
    <div className={'qh-pcombo' + (open ? ' is-open' : '')} ref={wrapRef}>
      <input className="qh-input qh-pcombo-in" autoFocus={autoFocus}
        placeholder={doSearch ? 'Search people: a Slack id, an email or a name…' : 'Search people, or paste a principal id…'}
        value={open ? q : (known ? qhPersonName(known.name) + ' · ' + known.handle : (value || ''))}
        onFocus={() => { setQ(draftRef.current); setHi(0); }}
        onChange={e => { draftRef.current = e.target.value; setQ(e.target.value); setHi(0); }}
        onKeyDown={e => {
          if (e.key === 'ArrowDown') { e.preventDefault(); setHi(h => (n ? (h + 1) % n : 0)); }
          else if (e.key === 'ArrowUp') { e.preventDefault(); setHi(h => (n ? (h + n - 1) % n : 0)); }
          else if (e.key === 'Enter') { e.preventDefault(); commit(); }
          else if (e.key === 'Escape') { setQ(null); }
        }} />
      {open && (
        <div className="qh-pcombo-pop">
          {opts.map((o, i) => o.kind === 'person' ? (
            <button key={'p' + o.p.handle} className={optCls(i)} onMouseEnter={() => setHi(i)}
              {...optOff(o)}
              onMouseDown={e => { e.preventDefault(); act(o); }}>
              <span className="qh-peravatar sm">{o.p.initials}</span>
              <span className="qh-pcombo-name">{qhPersonName(o.p.name)}</span>{offTag(o)}
              <span className="qh-pcombo-h">{o.p.handle}</span>
            </button>
          ) : o.kind === 'id' ? (
            <button key="id" className={optCls(i) + ' is-id'} onMouseEnter={() => setHi(i)}
              {...optOff(o)}
              onMouseDown={e => { e.preventDefault(); act(o); }}>
              <span className="qh-pcombo-idic"><AIcon.plus /></span>
              <span className="qh-pcombo-name">Use “{asId}”</span>
              <span className="qh-pcombo-h">principal id — granting adds them</span>
            </button>
          ) : o.kind === 'find' ? (
            <button key="find" className={optCls(i) + ' is-id qh-pcombo-find'} onMouseEnter={() => setHi(i)}
              onMouseDown={e => { e.preventDefault(); act(o); }}>
              <span className="qh-pcombo-idic"><AIcon.search /></span>
              <span className="qh-pcombo-name">Find “{asFind}”</span>
              <span className="qh-pcombo-h">by name or email, in QueryHub and Slack</span>
            </button>
          ) : (
            <button key={'h' + o.h.principal} className={optCls(i) + ' qh-pcombo-hit'} onMouseEnter={() => setHi(i)}
              {...optOff(o)}
              onMouseDown={e => { e.preventDefault(); act(o); }}>
              <span className="qh-peravatar sm">{qhInitialsOf(o.h.name || o.h.principal)}</span>
              <span className="qh-pcombo-name">{o.h.name ? qhPersonName(o.h.name) : o.h.principal}{o.h.title ? <span className="qh-pcombo-title">{' · ' + o.h.title}</span> : null}{o.h.known ? <span className="qh-pcombo-here"> · in QueryHub</span> : null}{o.h.outsideDomain ? <span className="qh-addp-outside">{'Outside ' + qhMailDomain(o.h.email)}</span> : null}</span>{offTag(o)}
              <span className="qh-pcombo-h">{[o.h.email, o.h.principal].filter(Boolean).join(' · ')}</span>
            </button>
          ))}
          {found && found.q === raw && found.pending && <div className="qh-pcombo-none" role="status">Looking up “{raw}”…</div>}
          {found && found.q === raw && found.error && <div className="qh-pcombo-none is-bad" role="alert">{found.error}</div>}
          {done && !found.error && !hits.length && !list.length && <div className="qh-pcombo-none">Nobody in QueryHub or the Slack directory matches “{raw}”.</div>}
          {done && found.status === 'unavailable' && <div className="qh-pcombo-none">Slack could not be read, so only QueryHub people are listed.</div>}
          {done && found.more && <div className="qh-pcombo-none">More people match. Type more of the name.</div>}
          {done && found.hiddenOutside > 0 && <div className="qh-pcombo-none qh-addp-hidden">{found.hiddenOutside + (found.hiddenOutside === 1 ? ' person outside the company domain is hidden.' : ' people outside the company domain are hidden.')}</div>}
          {!n && !(found && found.q === raw) && <div className="qh-pcombo-none">{doSearch ? 'Nobody matches. Type a Slack id (U…), an email or a name.' : 'Nobody matches. A Slack id (U…) or a handle can be typed here.'}</div>}
        </div>
      )}
      {note()}
    </div>
  );
}

// `qhFoldText` (lower case, no accents) moved to qh-data.jsx on 2026-12-02: the
// standard table (qh-table.jsx) filters with it too.

// The domain of an email address, for "Outside <domain>".
function qhMailDomain(email) {
  const at = String(email || '').lastIndexOf('@');
  return at >= 0 ? String(email).slice(at + 1) : 'the company domain';
}

// A Slack user id or a local account id: used as typed, never looked up by name.
function qhPrincipalIdLike(text) {
  const t = String(text || '').trim();
  return /^[UW][A-Z0-9]{8,}$/.test(t) || /^local:[A-Za-z0-9._-]{1,64}$/.test(t);
}
// Two letters for an avatar from a name or an id.
function qhInitialsOf(name) {
  const parts = String(name || '').trim().split(/[\s._@-]+/).filter(Boolean);
  return ((parts[0] || '?')[0] + (parts[1] ? parts[1][0] : '')).toUpperCase();
}

// ---------- Subject-centric access editor: one subject → many connections ----------
// Redesigned 2026-10-21. The editor shows what the subject HAS, and nothing it
// does not. It used to open a subject with no grants on a pre-filled row: the
// first connection of the list, RO, all databases. That row read as access the
// team had, and Save wrote it. Now an empty subject opens empty, and a new row
// starts with no connection at all.

// What each access level allows, in the statement classes `qhClassify` sorts a
// submission into. Nothing about approval: other screens set auto-approve and
// the approvers, and a line here cannot know them.
const ACC_LEVEL_SAYS = {
  RO: 'Allows reads, for example SELECT.',
  RW: 'Allows reads and data changes, for example INSERT and UPDATE.',
  DDL: 'Allows reads, data changes and schema changes, for example CREATE and DROP.',
};
// The same three levels as the start of the sentence about one row.
const ACC_LEVEL_CAN = {
  RO: 'Can read',
  RW: 'Can read and change data in',
  DDL: 'Can read, change data and change the schema in',
};
// "a", "a and b", "a, b and c", "a, b, c and 2 more".
function accList(names) {
  const n = names.length;
  if (n > 3) return names.slice(0, 3).join(', ') + ' and ' + (n - 3) + ' more';
  return n < 2 ? (names[0] || '') : names.slice(0, -1).join(', ') + ' and ' + names[n - 1];
}
// A picked day as words: "23 October", with the year when it is not this one.
function accDayWord(ymd) {
  const d = new Date(ymd + 'T12:00:00');
  if (!ymd || isNaN(d.getTime())) return ymd || '';
  const o = { day: 'numeric', month: 'long' };
  if (d.getFullYear() !== new Date().getFullYear()) o.year = 'numeric';
  return d.toLocaleDateString('en-GB', o);
}
// One row as a sentence: what, where, and until when. "All databases" also
// reaches a database that is created later, so the sentence says so while it
// is on. A picked day runs THROUGH that day (see `expIso`).
function accRowSay(r, conn) {
  const all = !r.databases || !r.databases.length || r.databases.includes('*');
  const dbName = (id) => (((conn && conn.databases) || []).find(d => d.id === id) || { name: id }).name;
  const ends = !r.ttl || r.ttl === 'none' ? 'Access has no end date.'
    : r.ttl === 'date' ? (r.expDate ? 'Access stays until the end of ' + accDayWord(r.expDate) + '.' : 'Pick the last day of access.')
    : 'Access ends in ' + r.ttl + ' days.';
  return (ACC_LEVEL_CAN[r.tier] || 'Can use') + ' ' + (all ? 'all databases' : accList(r.databases.map(dbName)))
    + ' on ' + ((conn && conn.name) || r.connectionId) + '.' + (all ? ' Includes databases created later.' : '') + ' ' + ends;
}
// The editable rows per connection, merged the way `setSubjectGrants` merges
// them: the highest level, the union of databases, the latest end. `sigs` is
// what the rows say, compared as written, so an untouched date never reads as
// a change.
function accEnd(r) {
  if (!r.ttl || r.ttl === 'none') return Infinity;
  if (r.ttl === 'date') return r.expDate ? new Date(r.expDate + 'T23:59:59').getTime() : 0;
  return Date.now() + 1000 * 86400 * parseInt(r.ttl, 10);
}
function accMerge(rows) {
  const m = {};
  (rows || []).filter(r => !r.locked && !r.removed && r.connectionId).forEach(r => {
    const dbs = (r.databases && r.databases.length) ? r.databases : ['*'];
    const x = m[r.connectionId] || (m[r.connectionId] = { tier: r.tier, all: false, dbs: new Set(), end: -Infinity, sigs: [] });
    x.tier = qhMaxTier(x.tier, r.tier);
    if (dbs.includes('*')) x.all = true;
    dbs.forEach(d => x.dbs.add(d));
    x.end = Math.max(x.end, accEnd(r));
    x.sigs.push([r.tier, dbs.slice().sort().join(','), r.ttl || 'none', r.ttl === 'date' ? r.expDate : ''].join('|'));
  });
  return m;
}
// What Save would change, against the rows the editor opened with. A change
// WIDENS when it adds a connection, raises a level or adds a database. Picking
// all databases widens, and so does a later end date or none. Anything else
// narrows.
function accDiff(initial, rows) {
  const a = accMerge(initial), b = accMerge(rows);
  const added = Object.keys(b).filter(k => !a[k]);
  const removed = Object.keys(a).filter(k => !b[k]);
  const changed = Object.keys(b).filter(k => a[k] && a[k].sigs.slice().sort().join(';') !== b[k].sigs.slice().sort().join(';'));
  const wider = (x, y) => qhMaxTier(x.tier, y.tier) !== x.tier
    || (!x.all && (y.all || [...y.dbs].some(d => !x.dbs.has(d))))
    || y.end > x.end;
  return { added, changed, removed, any: !!(added.length || changed.length || removed.length),
           widens: added.length > 0 || changed.some(k => wider(a[k], b[k])) };
}
// The change as one line next to Save. Additions and changes are counted.
// Removals are NAMED, because each one takes access away from somebody.
function accSummary(d, nameOf) {
  const parts = [], s = (n) => (n === 1 ? '' : 's');
  if (d.added.length) parts.push('adds ' + d.added.length + ' connection' + s(d.added.length));
  if (d.changed.length) parts.push('changes ' + d.changed.length + (parts.length ? '' : ' connection' + s(d.changed.length)));
  if (d.removed.length) parts.push('removes access to ' + accList(d.removed.map(nameOf)));
  const line = parts.join(' · ');
  return line ? line.charAt(0).toUpperCase() + line.slice(1) + '.' : '';
}

// The access level as three choices, each a badge AND a word, with what the
// chosen one allows written under it. `aria-pressed` carries the choice for a
// screen reader, the border and the weight carry it for the eye.
function AccessLevelPick({ value, onChange, labelledBy }) {
  return (
    <>
      <div className="qh-seg qh-seg-sm qh-acced-levels" role="group" aria-labelledby={labelledBy}>
        {QH_TIERS.map(t => (
          <button key={t} type="button" aria-pressed={value === t} className={'qh-seg-opt' + (value === t ? ' is-active' : '')} onClick={() => onChange(t)}>
            <TierBadge tier={t} sm /><span className="qh-acced-levelw">{qhTierWord(t)}</span>
          </button>
        ))}
      </div>
      <div className="qh-acced-hint">{ACC_LEVEL_SAYS[value]}</div>
    </>
  );
}

// A connection picker that searches, built like `PersonPick`. Type to filter.
// ArrowUp and ArrowDown move the highlight. Enter picks the highlighted match,
// which is the first one until an arrow moves it. Escape closes the list, and
// the mouse works too. The old control was a native select, and nobody scrolls
// a list of 60 connections. A connection that another row holds stays in the
// list, refused, with the reason. A picker that hid it would say the connection
// does not exist.
function ConnPick({ conns, taken, onPick, inputId, autoFocus }) {
  const [q, setQ] = useAcc('');
  const [open, setOpen] = useAcc(!!autoFocus);
  const [hi, setHi] = useAcc(0);
  const [up, setUp] = useAcc(false);
  const wrapRef = qhUseDismiss(open, () => setOpen(false));
  const inRef = React.useRef(null);
  const term = q.trim().toLowerCase();
  // A database name finds its connection too: `heimdall` lists the server that
  // holds a heimdall database. The option names the matching databases.
  const dbHits = (c) => (term ? (c.databases || []).filter(d => String(d.name || d.id || '').toLowerCase().includes(term)) : []);
  const list = (conns || []).filter(c => !term || (c.name + ' ' + (c.engine || '')).toLowerCase().includes(term) || dbHits(c).length > 0);
  const free = list.filter(c => !taken[c.id]);
  const cur = free.length ? free[Math.min(hi, free.length - 1)] : null;
  const optId = (c) => inputId + '-opt-' + c.id;
  // The list opens upward when the space below the box cannot hold it and the
  // space above is larger. A new row is often the last thing on the screen.
  // Each focus measures the space again, because the page may have scrolled.
  const place = () => {
    if (!inRef.current) return;
    const r = inRef.current.getBoundingClientRect();
    const below = window.innerHeight - r.bottom;
    setUp(below < 320 && r.top > below);
  };
  React.useLayoutEffect(() => { if (open) place(); }, [open]);
  // The second argument is the one database the search names, when the
  // connection was found by a database name and not by its own name.
  const pick = (c) => {
    if (!c || taken[c.id]) return;
    const byName = (c.name + ' ' + (c.engine || '')).toLowerCase().includes(term);
    const hits = byName ? [] : dbHits(c);
    setOpen(false); setQ(''); onPick(c.id, hits.length === 1 ? hits[0].id : undefined);
  };
  const move = (step) => setHi(h => (free.length ? (Math.min(h, free.length - 1) + step + free.length) % free.length : 0));
  return (
    <div className="qh-connpick" ref={wrapRef}>
      <span className="qh-connpick-ic"><AIcon.search /></span>
      <input id={inputId} ref={inRef} className="qh-input qh-connpick-in" autoFocus={autoFocus} autoComplete="off" spellCheck={false}
        role="combobox" aria-expanded={open} aria-controls={inputId + '-list'} aria-autocomplete="list"
        aria-activedescendant={open && cur ? optId(cur) : undefined}
        placeholder="Search connections…" value={q}
        // Leaving the box with Tab closes the list. A click on an option is not
        // a blur: the option prevents mousedown, so the focus stays here.
        onFocus={() => { place(); setOpen(true); }} onBlur={() => setOpen(false)}
        onChange={e => { setQ(e.target.value); setHi(0); setOpen(true); }}
        onKeyDown={e => {
          if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { e.preventDefault(); if (open) move(e.key === 'ArrowDown' ? 1 : -1); else setOpen(true); }
          else if (e.key === 'Enter') { e.preventDefault(); if (open) pick(cur); else setOpen(true); }
          else if (e.key === 'Escape') setOpen(false);
        }} />
      {open && (
        <div className={'qh-connpick-pop' + (up ? ' is-up' : '')} id={inputId + '-list'} role="listbox" aria-label="Connections">
          {list.map(c => {
            const why = taken[c.id], state = accConnState(c);
            return (
              <button key={c.id} id={optId(c)} type="button" role="option" tabIndex={-1}
                aria-selected={c === cur} aria-disabled={why ? true : undefined}
                className={'qh-connpick-opt' + (c === cur ? ' is-hi' : '') + (why ? ' is-taken' : '')}
                onMouseEnter={() => { if (!why) setHi(free.indexOf(c)); }}
                onMouseDown={e => { e.preventDefault(); pick(c); }}>
                <img className="qh-engine-logo" src={qhEngineLogo(c)} alt="" draggable={false} />
                <span className="qh-connpick-name">{c.name}</span>
                {dbHits(c).length > 0 && <span className="qh-connpick-db">{'DB: ' + dbHits(c).slice(0, 3).map(d => d.name || d.id).join(', ') + (dbHits(c).length > 3 ? ' +' + (dbHits(c).length - 3) : '')}</span>}
                {state && <span className="qh-conn-off">{state}</span>}
                {QH_SHOW_ENV_TAGS && c.env && <span className={'qh-envtag-sm env-' + c.env}>{c.env === 'production' ? 'PROD' : c.env === 'staging' ? 'STG' : c.env}</span>}
                <span className="qh-connpick-meta">{why || c.engine || ''}</span>
              </button>
            );
          })}
          {!list.length && <div className="qh-connpick-none">No connection matches “{q.trim()}”.</div>}
        </div>
      )}
    </div>
  );
}

function SubjectAccessEditor({ st, actor, subjectType0, subject0, name0, lockSubject, onDone }) {
  const people = st.people, teams = st.teams;
  const conns = st.connections || [];
  const uid = React.useId();
  const rootRef = React.useRef(null);
  const seq = React.useRef(0);
  const nextKey = () => 'r' + (++seq.current);
  const [subjectType, setSubjectType] = useAcc(subjectType0 || 'user');
  const [subject, setSubject] = useAcc(subject0 || '');
  // A connection whose rows differ in tier by database (pod imports, rows
  // written by hand) opens READ-ONLY: POST /admin/grants writes one tier per
  // connection, so saving it here would raise the lower databases to the higher
  // tier (CODE 2026-09-23 (b) §3). It is shown, kept, and left out of the save.
  // A subject with no grants gets NO rows: the list says what exists.
  const rowsForSubject = (stype, subj) => {
    const ex = st.grants.filter(g => g.subjectType === stype && g.subject === subj);
    const out = [], seen = {};
    ex.forEach(g => {
      const on = ex.filter(x => x.connectionId === g.connectionId);
      if (new Set(on.map(x => x.tier)).size > 1) {
        if (seen[g.connectionId]) return;
        seen[g.connectionId] = 1;
        out.push({ k: nextKey(), locked: true, connectionId: g.connectionId, parts: on.map(x => ({ databases: (x.databases && x.databases.length) ? x.databases : ['*'], tier: x.tier, expiresAt: x.expiresAt || null })) });
        return;
      }
      out.push({ k: nextKey(), connectionId: g.connectionId, databases: (g.databases && g.databases.length) ? g.databases : ['*'], tier: g.tier, ...expForm(g.expiresAt),
                 endedAt: qhEndState(g.expiresAt).state === 'ended' ? g.expiresAt : null });
    });
    // An ended grant is listed after the live ones. It gives no access.
    return out.filter(r => !r.endedAt).concat(out.filter(r => r.endedAt));
  };
  // `initial` is what the subject holds as the editor opens. The change line,
  // the button's name and "Nothing to change." are all read against it.
  const [initial, setInitial] = useAcc(() => subject0 ? rowsForSubject(subjectType0, subject0) : []);
  const [rows, setRows] = useAcc(initial);

  const pickType = (v) => { setSubjectType(v); setSubject(''); setRows([]); setInitial([]); };
  const pickSubject = (val) => { const r = val ? rowsForSubject(subjectType, val) : []; setSubject(val); setRows(r); setInitial(r); };
  const setRow = (k, patch) => setRows(rs => rs.map(r => (r.k === k ? { ...r, ...patch } : r)));
  const held = new Set(initial.map(r => r.k));
  // Where the keyboard goes when its control leaves the screen. A picked
  // connection hands the focus to its access level. A removed row hands it to
  // its Undo, and Undo hands it back to Remove.
  const [focusSel, setFocusSel] = useAcc(null);
  React.useEffect(() => {
    if (!focusSel) return;
    const el = rootRef.current && rootRef.current.querySelector(focusSel);
    if (el) el.focus();
    setFocusSel(null);
  }, [focusSel]);
  const inRow = (k, sel) => '[data-k="' + k + '"] ' + sel;
  // A row the subject holds is MARKED, not dropped. It stays in its place, says
  // that Save takes the access away, and comes back with Undo. A new row has
  // nothing to take away, so it goes.
  const removeRow = (r) => {
    setRows(rs => (held.has(r.k) ? rs.map(x => (x.k === r.k ? { ...x, removed: true } : x)) : rs.filter(x => x.k !== r.k)));
    setFocusSel(held.has(r.k) ? inRow(r.k, '.qh-acced-undo') : '.qh-acced-add, .qh-acced-empty .qh-btn');
  };
  // One empty row at a time: "Add a connection" while one waits goes to it.
  // The button above the list puts the new row first, so a long list does not
  // hide it. The button below puts it last.
  const addRow = (atTop) => {
    if (rows.some(r => !r.locked && !r.removed && !r.connectionId)) {
      const box = rootRef.current && rootRef.current.querySelector('.qh-connpick-in');
      if (box) box.focus();
      return;
    }
    const row = { k: nextKey(), connectionId: '', databases: ['*'], tier: 'RO', ttl: 'none', expDate: '' };
    setRows(rs => (atTop === true ? [row, ...rs] : [...rs, row]));
  };
  const live = rows.filter(r => !r.locked && !r.removed);
  const lockedConns = rows.filter(r => r.locked).map(r => r.connectionId);
  // An editable row may not name a read-only connection, nor one another row
  // already has: either would be a second tier on one connection. The picker
  // refuses both now, so these come only from rows the server sent.
  const rowFlag = (r) => (r.locked || r.removed || !r.connectionId) ? null
    : lockedConns.indexOf(r.connectionId) >= 0 ? 'The access level on ' + r.connectionId + ' differs by database. You cannot change it here. Remove this row.'
    : live.findIndex(x => x.connectionId === r.connectionId) !== live.indexOf(r) ? 'This connection is in the list twice. Keep one row for each connection.' : null;
  const diff = accDiff(initial, rows);
  // A held connection that nobody changed. Save does not write it (2026-12-22).
  // Before, Save wrote every row again. An ended grant then blocked Save on
  // all the other rows, because its date is in the past.
  const isUntouched = (r) => held.has(r.k) && diff.changed.indexOf(r.connectionId) < 0;
  const toWrite = live.filter(r => !isUntouched(r));
  const badEnd = toWrite.find(r => expBad(r));
  // ONE reason, read by the button, its tooltip, the line beside it and
  // `save` itself, so the four cannot disagree. The first three are the old
  // `blocked` rule. Two more rules block it now. A new row without a
  // connection would write nothing the admin chose. An edit that changes
  // nothing would write the same rows again.
  const NOTHING = 'Nothing to change.';
  const why = !subject.trim() ? (subjectType === 'team' ? 'Pick a team.' : 'Pick a person.')
    : live.some(r => !r.connectionId) ? 'Pick a connection for the new row, or remove the row.'
    : rows.map(rowFlag).find(Boolean)
      || (badEnd ? (badEnd.endedAt ? 'Pick a new end date for ' + badEnd.connectionId + '.' : 'Pick an end date from today on.') : null)
      || (diff.any ? null : NOTHING);
  const blocked = !!why;
  const save = () => {
    if (blocked) return;
    const targets = toWrite.map(r => ({ connectionId: r.connectionId, databases: r.databases, tier: r.tier, expiresAt: expIso(r) }));
    const untouched = lockedConns.concat(live.filter(isUntouched).map(r => r.connectionId));
    st.setSubjectGrants(subjectType, subject.trim(), targets, { untouched });
    onDone();
  };
  // With nothing held before, a widening save is a grant. A widening edit of
  // held access says "Save changes" in plain words (PLA-2103). The line beside
  // the button says what changes, and the button turns red when the save
  // widens or removes access, as in the portal tab.
  const verb = !diff.widens ? 'Save access' : initial.length ? 'Save changes' : 'Grant access';
  const saveCls = 'qh-btn qh-btn-sm ' + (diff.widens || diff.removed.length ? 'qh-btn-danger' : 'qh-btn-primary');
  const connOf = (id) => conns.find(c => c.id === id) || { id, name: id, databases: [] };
  const summary = accSummary(diff, id => connOf(id).name);
  const taken = {};
  rows.forEach(r => { if (r.connectionId) taken[r.connectionId] = 'already in the list'; });
  const name = (subjectType === 'user' ? qhPersonName(name0) : name0) || subjLabel(people, subjectType, subject);

  const head = (c, extra) => (
    <div className="qh-acced-titlewrap">
      <span className="qh-acced-title">{c.name}</span>
      {c.engine && <span className="qh-acced-eng">{c.engine}</span>}
      {accConnState(c) && <span className="qh-conn-off">{accConnState(c)}</span>}
      {extra}
    </div>
  );
  const removeBtn = (r, label) => (
    <button type="button" className="qh-acced-x" onClick={() => removeRow(r)} aria-label={label} title={label}><AIcon.x /></button>
  );
  const renderRow = (r) => {
    const id = uid + r.k;
    if (r.locked) {
      const c = connOf(r.connectionId);
      return (
        <div key={r.k} data-k={r.k} className="qh-acced-row is-locked">
          <div className="qh-acced-rowhead">{head(c, <span className="qh-acced-chip"><AIcon.lock />read-only here</span>)}</div>
          <div className="qh-acced-say">The access level on this connection differs by database.</div>
          <div className="qh-acced-parts">{r.parts.map((p, j) => (
            <div key={j} className="qh-acced-part">
              <span className="qh-acced-dbs">{p.databases.includes('*') ? 'All databases' : p.databases.join(', ')}</span>
              <TierBadge tier={p.tier} sm /><span className="qh-acced-levelw">{qhTierWord(p.tier)}</span>
              <ExpiryChip iso={p.expiresAt} />
            </div>))}</div>
          <div className="qh-acced-note">Saving here writes one access level for the whole connection, and that would raise the lower databases. QueryHub does not change this connection here. Change it in Grants, one row at a time.</div>
        </div>
      );
    }
    if (r.removed) {
      const c = connOf(r.connectionId);
      return (
        <div key={r.k} data-k={r.k} className="qh-acced-row is-removed">
          <span className="qh-acced-title">{c.name}</span>
          <span className="qh-acced-say">Saving removes this access.</span>
          <button type="button" className="qh-btn qh-btn-ghost qh-btn-sm qh-acced-undo" onClick={() => { setRow(r.k, { removed: false }); setFocusSel(inRow(r.k, '.qh-acced-x')); }}>Undo</button>
        </div>
      );
    }
    if (!r.connectionId) {
      return (
        <div key={r.k} data-k={r.k} className="qh-acced-row is-pending">
          <div className="qh-acced-rowhead">
            <label className="qh-acced-k" htmlFor={id + 'conn'}>Connection</label>
            {removeBtn(r, 'Remove the new row')}
          </div>
          <ConnPick conns={conns} taken={taken} inputId={id + 'conn'} autoFocus
            onPick={(cid, db) => { setRow(r.k, { connectionId: cid, databases: db ? [db] : ['*'] }); setFocusSel(inRow(r.k, '.qh-acced-levels .is-active')); }} />
          <div className="qh-acced-hint">Pick a connection. Its access level, databases and end date open after that.</div>
        </div>
      );
    }
    const c = connOf(r.connectionId), flag = rowFlag(r), isNew = !held.has(r.k);
    const ended = !!r.endedAt && isUntouched(r);
    const chip = isNew ? <span className="qh-acced-chip">new</span>
      : diff.changed.indexOf(r.connectionId) >= 0 ? <span className="qh-acced-chip">changed</span>
      : ended ? <EndChip iso={r.endedAt} /> : null;
    return (
      <div key={r.k} data-k={r.k} className={'qh-acced-row' + (flag ? ' is-bad' : '')}>
        <div className="qh-acced-rowhead">
          {head(c, chip)}
          {/* A new row may still change its mind. A held row may not: changing
              its connection turned one grant into another without a word. */}
          {isNew && <button type="button" className="qh-btn qh-btn-ghost qh-btn-sm qh-acced-change" onClick={() => setRow(r.k, { connectionId: '', databases: ['*'] })}>Change</button>}
          {removeBtn(r, 'Remove access to ' + c.name)}
        </div>
        <div className="qh-acced-say">{ended ? 'This access has ended. To give it again, pick a new end date.' : accRowSay(r, c)}</div>
        <div className="qh-acced-fields">
          <span className="qh-acced-k" id={id + 'lvl'}>Access level</span>
          <div className="qh-acced-v"><AccessLevelPick value={r.tier} labelledBy={id + 'lvl'} onChange={v => setRow(r.k, { tier: v })} /></div>
          <span className="qh-acced-k" id={id + 'dbs'}>Databases</span>
          <div className="qh-acced-v" role="group" aria-labelledby={id + 'dbs'}><DbMultiPick bare conns={conns} connectionId={r.connectionId} databases={r.databases} onChange={dbs => setRow(r.k, { databases: dbs })} /></div>
          <span className="qh-acced-k" id={id + 'end'}>Access ends</span>
          <div className="qh-acced-v" role="group" aria-labelledby={id + 'end'}><ExpiryPick f={r} onChange={p => setRow(r.k, p)} /><ExpiryNote f={r} subjectType={subjectType} /></div>
        </div>
        {flag && <div className="qh-acced-flag"><AIcon.alert />{flag}</div>}
      </div>
    );
  };

  // The same two buttons sit above the list and in the bar below it. One
  // element, so the two sets cannot disagree on label, state or tooltip.
  const acts = (
    <div className="qh-acced-bar-acts">
      <button type="button" className="qh-btn qh-btn-ghost qh-btn-sm" onClick={onDone}>Cancel</button>
      <span title={why || undefined}><button type="button" className={saveCls} onClick={save} disabled={blocked}>{verb}</button></span>
    </div>
  );

  return (
    <div className="qh-acced" ref={rootRef}>
      <div className="qh-acced-head">
        {/* A locked subject is named once, as a sentence. The user/team switch
            is for picking a subject, so it shows only where one is picked. */}
        {lockSubject
          ? <div className="qh-acced-h">Access for {subjectType === 'team' ? 'team ' : ''}<b>{name}</b></div>
          : <>
            <div className="qh-seg qh-seg-sm">
              {['user', 'team'].map(v => <button key={v} className={'qh-seg-opt' + (subjectType === v ? ' is-active' : '')} onClick={() => pickType(v)}>{v}</button>)}
            </div>
            {subjectType === 'user'
              ? <PersonPick people={people} value={subject} onChange={pickSubject} resolve={st.resolvePerson} autoFocus refuseDisabled />
              : <select className="qh-select" value={subject} onChange={e => pickSubject(e.target.value)}><option value="">Select team…</option>{teams.map(t => <option key={t.id} value={t.name}>{t.name}</option>)}</select>}
          </>}
      </div>

      {!subject.trim() ? (
        <div className="qh-acced-empty is-quiet">{subjectType === 'team' ? 'Pick a team first. Its grants open here.' : 'Pick a person first. Their grants open here.'}</div>
      ) : rows.length === 0 ? (
        <div className="qh-acced-empty">
          <div className="qh-acced-empty-t">No access yet.</div>
          <div className="qh-acced-empty-s">{subjectType === 'team' ? 'Every member of this team gets the access that you add here.' : 'Only the grants for this person show here. Access through a team stays as it is.'}</div>
          <button type="button" className="qh-btn qh-btn-primary qh-btn-sm" onClick={() => addRow(false)}><AIcon.plus />Add a connection</button>
        </div>
      ) : (
        <>
          <div className="qh-acced-top">
            <button type="button" className="qh-btn qh-btn-ghost qh-btn-sm qh-acced-addtop" onClick={() => addRow(true)}><AIcon.plus />Add a connection</button>
            {acts}
          </div>
          <div className="qh-acced-list">{rows.map(renderRow)}</div>
          <button type="button" className="qh-btn qh-btn-ghost qh-btn-sm qh-acced-add" onClick={() => addRow(false)}><AIcon.plus />Add a connection</button>
        </>
      )}

      {/* This bar sticks to the bottom of the editor, next to the line that
          says what Save writes. Admins asked for the same buttons above the
          list too, so that a long list is no search for Save (PLA-2103). */}
      <div className="qh-acced-bar">
        <div className="qh-acced-bar-say">
          {summary && <span className="qh-acced-sum">{summary}</span>}
          {why && why !== NOTHING && <span className="qh-acced-why"><AIcon.alert />{why}</span>}
          {why === NOTHING && <span>{NOTHING}</span>}
        </div>
        {acts}
      </div>
    </div>
  );
}

// ---------- Grants (flat by-grant form, used in By-grant inline edit) ----------
// Tier order for the auto-approve controls below. Local: QH_TIER_RANK lives in
// qh-admin-data.jsx and is not on window.
const AUTO_TIER_RANK = { RO: 0, RW: 1, DDL: 2 };
// `lockName` (2026-12-22): the form adds a connection to one person or team,
// opened from that subject's lines. It shows the name and hides the person
// and team pickers. `taken` lists the connections the subject already holds
// directly: POST writes over such a grant, so they are not offered.
function GrantForm({ init, actor, st, people, teams, onDone, lockName, taken }) {
  const [f, setF] = useAcc(() => ({ ...init, ...expForm(init.expiresAt), autoApprove: false, autoTier: 'RO' }));
  const conns = (st.connections || []).filter(c => !taken || taken.indexOf(c.id) < 0 || c.id === init.connectionId);
  const editing = !!f.id;
  // Auto-approve with the grant (PLA-1182): the server writes it in the SAME
  // transaction, one waiver per database, with the grant's end date — and skips
  // it where the subject already holds one that covers it (the toast names it).
  // Offered when adding only: an edit re-posts the grant, and a waiver is not
  // part of what it edits. Capped at the grant's own tier and never DDL —
  // schema changes are always reviewed, and a tier the server refuses is a
  // control that lies.
  const autoTiers = ['RO', 'RW'].filter(t => AUTO_TIER_RANK[t] <= AUTO_TIER_RANK[f.tier]);
  const autoTier = autoTiers.indexOf(f.autoTier) >= 0 ? f.autoTier : autoTiers[autoTiers.length - 1];
  // A waiver takes the grant's end, and a rule needs one (2026-10-24): with the
  // box ticked the end is required and stops at the limit. A grant alone keeps
  // its optional end.
  const maxDays = autoMaxOf(st);
  const autoOn = !editing && !!f.autoApprove;
  const autoWhy = autoOn ? autoEndWhy(f, maxDays) : null;
  const save = () => {
    if (!f.subject.trim() || expBad(f) || autoWhy) return;
    const payload = { subjectType: f.subjectType, subject: f.subject.trim(), connectionId: f.connectionId, databases: f.databases, tier: f.tier, expiresAt: expIso(f, null, autoOn ? maxDays : undefined),
      ...(!editing && f.autoApprove ? { autoApprove: true, autoApproveTier: autoTier } : {}) };
    if (editing) st.updateGrant({ ...payload, id: f.id }, actor); else Promise.resolve(st.addGrant(payload, actor)).catch(() => {});
    onDone();
  };
  return (
    <div className="qh-addrow wrap">
      {lockName ? <span className="qh-gra-lock">{lockName}</span> : <>
      <div className="qh-seg qh-seg-sm">
        {['user', 'team'].map(v => <button key={v} className={'qh-seg-opt' + (f.subjectType === v ? ' is-active' : '')} onClick={() => setF({ ...f, subjectType: v, subject: '' })}>{v}</button>)}
      </div>
      {f.subjectType === 'user'
        ? <PersonPick people={people} value={f.subject} onChange={v => setF({ ...f, subject: v })} resolve={st.resolvePerson} refuseDisabled={!editing} />
        : <select className="qh-select" value={f.subject} onChange={e => setF({ ...f, subject: e.target.value })}><option value="">Select team…</option>{teams.map(t => <option key={t.id} value={t.name}>{t.name}</option>)}</select>}
      </>}
      <select className="qh-select" aria-label="Connection" value={f.connectionId} onChange={e => setF({ ...f, connectionId: e.target.value, databases: ['*'] })}>
        {conns.map(c => <option key={c.id} value={c.id}>{connLabel(c)}</option>)}
      </select>
      <TierSelect value={f.tier} onChange={v => setF({ ...f, tier: v })} />
      <DbMultiPick conns={conns} connectionId={f.connectionId} databases={f.databases} onChange={dbs => setF({ ...f, databases: dbs })} />
      <ExpiryPick f={f} onChange={p => setF({ ...f, ...p })} required={autoOn} maxDays={maxDays} />
      {!editing && (
        <>
          <label className="qh-percopy-tm">
            <input type="checkbox" checked={!!f.autoApprove} onChange={e => setF({ ...f, autoApprove: e.target.checked, ...(e.target.checked && (!f.ttl || f.ttl === 'none') ? { ttl: endDefault(maxDays), expDate: '' } : {}) })} />
            Auto-approve <span className="qh-percopy-warn">skips DBA review</span>
          </label>
          {f.autoApprove && (
            <div className="qh-seg qh-seg-sm" aria-label="Auto-approve up to">
              {autoTiers.map(t => <button key={t} type="button" className={'qh-seg-opt' + (autoTier === t ? ' is-active' : '')} onClick={() => setF({ ...f, autoTier: t })}>up to {t}</button>)}
            </div>
          )}
        </>
      )}
      <span title={autoWhy || undefined}><button className="qh-btn qh-btn-primary qh-btn-sm" onClick={save} disabled={!!autoWhy || !f.connectionId}>{editing ? 'Save' : 'Add'}</button></span>
      {(editing || lockName) && <button className="qh-btn qh-btn-ghost qh-btn-sm" onClick={onDone}>Cancel</button>}
      <ExpiryNote f={f} subjectType={f.subjectType} />
      {autoWhy && <div className="qh-exp-note">An auto-approve rule needs an end date, at most {maxDays} days from now. {autoWhy}</div>}
      {!editing && f.autoApprove && <div className="qh-exp-note">{f.subjectType === 'team' ? 'Every member’s' : 'Their'} {autoTier === 'RO' ? 'reads' : 'reads and writes'} on this grant run without a DBA{f.ttl && f.ttl !== 'none' ? ', until the grant ends' : ', with no end date'}. Where an auto-approve they already hold covers it, none is added.</div>}
    </div>
  );
}

// `grantedByName` resolves the granting principal against both people tables,
// the same way `createdByName` does on the auto-approve table (CODE brief
// 2026-08-21 (b)). Three honest gaps to render, not work around:
//   · null on EVERY team grant — `team_target_grants` has no `granted_by` column
//   · null on the 15 of 68 rows that recorded nothing
//   · four rows hold a free-text NOTE instead of a principal id, because someone
//     used the column as a comment field; for those it is the only record of why
//     the grant exists, so it is shown rather than blanked — clamped to one line
//     with the full text on hover, or a sentence would stretch the column.
function grantByLabel(g) { return qhPersonName(g.grantedByName || g.grantedBy) || '—'; }

// Extend a grant in place (PATCH /admin/grants/{id}, 2026-10-23). Only a grant
// that has an end and has not reached it gets this form. The picks count from
// the current end. The summary says what changes before Save, and a later end
// renames the button "Extend this grant" (DESIGN.md: a widening edit says so).
// An earlier end is accepted too, as the server accepts it, and says "Shorten".
// The server answers 409 `grant_ended` when the end passed while the page was
// open. Its message names an API path, so the form says it in plain words.
function grantEndedSay(g) {
  return 'This grant ended' + (g.expiresAt ? ' on ' + qhFmt(g.expiresAt) : '') + '. QueryHub cannot extend an ended grant. Use Edit to grant the access again.';
}
function ExtendForm({ g, st, people, onDone }) {
  const [f, setF] = useAcc({ ttl: '30', expDate: '' });
  const [reason, setReason] = useAcc('');
  const [busy, setBusy] = useAcc(false);
  const [err, setErr] = useAcc(null);
  const next = expIso(f, g.expiresAt);
  const oldMs = g.expiresAt ? new Date(g.expiresAt).getTime() : null;
  const nextMs = next ? new Date(next).getTime() : null;
  const wider = nextMs === null || (oldMs !== null && nextMs > oldMs);
  const same = nextMs !== null && oldMs !== null && Math.abs(nextMs - oldMs) < 60000;
  const why = expBad(f) ? 'Pick a date from today on.' : same ? 'Nothing to change.' : null;
  const who = grantName(g, people);
  const save = () => {
    if (why || busy) return;
    setBusy(true); setErr(null);
    st.extendGrant(g.id, { expiresAt: next, reason: reason.trim() || null })
      .then(() => { setBusy(false); onDone(); })
      .catch(e => { setBusy(false); setErr(e && e.code === 'grant_ended' ? grantEndedSay(g) : ((e && e.message) || 'QueryHub could not change the end date.')); });
  };
  return (
    <div className="qh-addrow wrap qh-extend">
      <span className="qh-rolefield-l">New end</span>
      <EndPick f={f} onChange={p => { setF(x => ({ ...x, ...p })); setErr(null); }} base={g.expiresAt} none label="New end date" />
      <input className="qh-input qh-input-sm qh-extend-why" aria-label="Reason" placeholder="Reason (optional, kept in the audit log)" value={reason} onChange={e => setReason(e.target.value)} />
      <div className="qh-exp-note qh-extend-say">
        {g.subjectType === 'team' ? <>Every member of <b>{who}</b> keeps</> : <><b>{who}</b> keeps</>} {g.tier} access to <span className="qh-mono">{qhGrantTarget(g)}</span>
        {next ? <> until <b>{qhFmt(next)}</b>.</> : <> with <b>no end date</b>, until someone revokes it.</>}
        {g.expiresAt && <> Now it ends {qhFmt(g.expiresAt)}.</>}
      </div>
      {err && <div className="qh-roleform-err">{err}</div>}
      <div className="qh-extend-acts">
        <button type="button" className="qh-btn qh-btn-ghost qh-btn-sm" onClick={onDone} disabled={busy}>Cancel</button>
        <span title={why || undefined}><button type="button" className="qh-btn qh-btn-primary qh-btn-sm" disabled={!!why || busy} onClick={save}>{busy ? <span className="qh-spin" /> : wider ? 'Extend this grant' : 'Shorten this grant'}</button></span>
      </div>
    </div>
  );
}

// "Every server" table (2026-12-14): the standard table on the grants that
// reach every server. Kind and Auto-approve are fixed values, so they get a
// value list. A synced row's reason is system text: the Reason column reads
// "synced" for it, the same word the row shows.
function qhFleetGrantCols(people) {
  const who = (g) => grantName(g, people || []);
  const auto = (g) => (!g.autoApprove ? null : g.enabled === false ? 'paused' : 'on');
  return [
    { key: 'subject', label: 'Person or team', filter: 'text', sort: 'text', value: who, text: g => [who(g), g.subject] },
    { key: 'kind', label: 'Kind', filter: 'values', sort: 'text', value: g => (g.subjectType === 'team' ? 'team' : 'person') },
    { key: 'tier', label: 'Tier', filter: 'values', sort: 'text', value: g => String(g.tier || 'RO').toUpperCase() },
    { key: 'auto', label: 'Auto-approve', filter: 'values', sort: 'text', value: auto },
    { key: 'ends', label: 'Ends', sort: 'date', value: g => g.expiresAt || null },
    { key: 'reason', label: 'Reason', filter: 'text', sort: 'text', value: g => (g.syncedFrom ? 'synced' : g.reason || null) },
    { key: 'actions', label: '' },
  ];
}

// Grants on every server (CODE 2026-10-06 (c)): RO only, a person or a team,
// optionally with reads auto-approved (the fleet waiver). Above the
// per-connection list, because it reaches every row of it. A super-admin-only
// connection stays outside these grants; the server decides that, so the
// block says it once and does not compute it. A mirrored row (`syncedFrom`)
// has no Remove: its source writes it again.
function FleetGrantsBlock({ st, canWrite, onRows }) {
  const people = st.people || [], teams = st.teams || [];
  const [rows, setRows] = useAcc(null);
  const [loadErr, setLoadErr] = useAcc(null);
  const [adding, setAdding] = useAcc(false);
  const [busyId, setBusyId] = useAcc(null);
  const [rowErr, setRowErr] = useAcc(null);
  const [askId, setAskId] = useAcc(null);   // the row whose inline confirm is open (2026-10-24)
  const [askWhy, setAskWhy] = useAcc('');    // the optional reason typed in that row
  const [open, setOpen] = useAcc(false);       // a long list shows every row (2026-10-26)
  const blankF = { subjectType: 'user', subject: '', autoApprove: false, reason: '', ttl: 'none', expDate: '' };
  // Reads that skip review are an auto-approve rule: they need an end, at most
  // `maxDays` from now (2026-10-24). The grant alone keeps its optional end.
  const maxDays = autoMaxOf(st);
  const [f, setF] = useAcc(blankF);
  const [formErr, setFormErr] = useAcc(null);
  const [saving, setSaving] = useAcc(false);
  const load = () => qhApi.adminFleetGrants()
    .then(r => { setRows(r.grants || []); setLoadErr(null); if (onRows) onRows(r.grants || []); })
    .catch(e => setLoadErr((e && e.message) || 'QueryHub could not read the grants on every server.'));
  React.useEffect(() => { load(); }, []);
  const set = (p) => { setF(x => ({ ...x, ...p })); setFormErr(null); };
  const why = !f.subject.trim() ? 'Pick a ' + (f.subjectType === 'team' ? 'team' : 'person') + '.'
    : !f.reason.trim() ? 'Write a reason.' : expBad(f) ? 'Pick a date from today on.'
    : f.autoApprove ? autoEndWhy(f, maxDays) : null;
  const save = () => {
    if (why || saving) return;
    setSaving(true);
    st.addFleetGrant({ subjectType: f.subjectType, subject: f.subject.trim(), tier: 'ro', autoApprove: !!f.autoApprove, reason: f.reason.trim(), expiresAt: expIso(f, null, f.autoApprove ? maxDays : undefined) })
      .then(() => { setSaving(false); setAdding(false); setF(blankF); load(); })
      .catch(e => { setSaving(false); setFormErr((e && e.message) || 'QueryHub could not add the grant.'); });
  };
  const remove = (g) => {
    const name = grantName(g, people);
    const reason = askWhy.trim();
    setAskId(null); setAskWhy('');
    setBusyId(g.id); setRowErr(null);
    st.revokeFleetGrant(g.id, name, reason ? { reason } : undefined)
      .then(() => { setBusyId(null); load(); })
      .catch(e => { setBusyId(null); setRowErr({ id: g.id, msg: (e && e.message) || 'QueryHub could not revoke the grant.' }); });
  };
  // A long list collapses (2026-10-26). 29 rows pushed the whole page below the
  // fold, and 27 of them were one sentence: a person whose reads skip review
  // through a copied rule. Those copies fold into one summary line. A short list
  // stays as it was. The list is a standard table (2026-12-14): a column filter
  // shows every row that passes it, so the fold applies only with no filter on.
  const COLLAPSE_AT = 6, SHOW_FIRST = 5;
  const all = rows || [];
  const fleetT = useQhTable(qhFleetGrantCols(people));
  const passing = fleetT.apply(all);
  const foldable = !fleetT.active && passing.length > COLLAPSE_AT;
  const collapsed = !open && foldable;
  const isCopy = (g) => !!g.syncedFrom && !!g.autoApprove && String(g.tier || 'RO').toUpperCase() === 'RO' && g.subjectType !== 'team';
  const copiesAll = collapsed ? passing.filter(isCopy) : [];
  const copies = copiesAll.length > 1 ? copiesAll : [];
  const rest = collapsed ? passing.filter(g => !copies.includes(g)) : passing;
  const shown = collapsed ? rest.slice(0, SHOW_FIRST) : passing;
  const NCOL = 7;
  return (
    <div className="qh-fleet">
      <div className="qh-fleet-h">
        <div><div className="qh-fleet-t">Every server{all.length > 0 && <span className="qh-fleet-count" title={all.length + ' grants on every server'}>{all.length}</span>}</div>
          <div className="qh-fleet-sub">Access to every server, now and later. Each row shows its tier. A super-admin-only server stays outside.</div></div>
        {canWrite && !adding && <button className="qh-btn qh-btn-sm" onClick={() => { setAdding(true); setFormErr(null); }}><AIcon.plus />Add</button>}
      </div>
      {adding && canWrite && (
        <div className="qh-fleet-form">
          <div className="qh-addrow wrap" style={{ marginBottom: 0 }}>
            <div className="qh-seg qh-seg-sm">
              {[['user', 'person'], ['team', 'team']].map(([v, l]) => <button key={v} className={'qh-seg-opt' + (f.subjectType === v ? ' is-active' : '')} onClick={() => set({ subjectType: v, subject: '' })}>{l}</button>)}
            </div>
            {f.subjectType === 'user'
              ? <PersonPick people={people} value={f.subject} onChange={v => set({ subject: v })} resolve={st.resolvePerson} autoFocus refuseDisabled />
              : <select className="qh-select" value={f.subject} onChange={e => set({ subject: e.target.value })}><option value="">Select team…</option>{teams.map(t => <option key={t.id} value={t.name}>{t.name}</option>)}</select>}
            <TierBadge tier="RO" sm />
            <ExpiryPick f={f} onChange={p => set(p)} required={!!f.autoApprove} maxDays={maxDays} />
            <label className="qh-percopy-tm">
              <input type="checkbox" checked={!!f.autoApprove} onChange={e => set({ autoApprove: e.target.checked, ...(e.target.checked && (!f.ttl || f.ttl === 'none') ? { ttl: endDefault(maxDays), expDate: '' } : {}) })} />
              Reads skip review
            </label>
          </div>
          <input className="qh-input qh-input-sm qh-fleet-reason" placeholder="Reason (required) — why this person or team reads every server" value={f.reason} onChange={e => set({ reason: e.target.value })} />
          <ExpiryNote f={f} subjectType={f.subjectType} />
          {f.autoApprove && <div className="qh-exp-note">{f.subjectType === 'team' ? 'Every member’s' : 'Their'} reads on every server run without a DBA{f.ttl && f.ttl !== 'none' ? ', until the grant ends' : ', with no end date'}.</div>}
          {formErr && <div className="qh-roleform-err">{formErr}</div>}
          <div className="qh-fleet-acts">
            <button className="qh-btn qh-btn-ghost qh-btn-sm" onClick={() => { setAdding(false); setF(blankF); setFormErr(null); }} disabled={saving}>Cancel</button>
            <span title={why || undefined}><button className="qh-btn qh-btn-primary qh-btn-sm" disabled={!!why || saving} onClick={save}>{saving ? <span className="qh-spin" /> : 'Grant RO on every server'}</button></span>
          </div>
        </div>
      )}
      {loadErr && <div className="qh-fleet-empty is-bad">{loadErr} <button className="qh-linkbtn" onClick={load}>Try again</button></div>}
      {!loadErr && rows === null && <div className="qh-fleet-empty">Loading…</div>}
      {!loadErr && rows && rows.length === 0 && <div className="qh-fleet-empty">Nobody has access to every server. Each grant below names its connection.</div>}
      {!loadErr && rows && rows.length > 0 && <QhTableNote t={fleetT} shown={passing.length} total={all.length} noun="grants" />}
      {!loadErr && rows && rows.length > 0 && (
        <div className="qh-tablewrap">
        <table className="qh-atable qh-acttable qh-fleet-table">
          <QhTableHead t={fleetT} rows={all} />
          <tbody>
          {shown.map(g => (
            <React.Fragment key={g.id}>
            <tr className="qh-fleet-row">
              <td>
                <span className="qh-fleet-who" title={g.subject}>{grantName(g, people)}</span>
                {g.syncedFrom && <span className="qh-fleet-kind qh-fleet-synced" title="QueryHub keeps this row in step with the rule it was copied from. Change it there.">synced</span>}
              </td>
              <td><span className="qh-fleet-kind">{g.subjectType === 'team' ? 'team' : 'person'}</span></td>
              <td><TierBadge tier={g.tier || 'RO'} sm /></td>
              <td>{g.autoApprove && (g.enabled === false
                ? <span className="qh-pausedchip" title="This auto-approve is off. A DBA reviews the reads.">auto-approve paused</span>
                : <span className="qh-fleet-auto" title="Reads on every server run without a DBA.">auto-approve</span>)}</td>
              {/* Read-only end (2026-10-23): the API has no PATCH for a grant on
                  every server. To move the end, remove the grant and add it again. */}
              <td><EndChip iso={g.expiresAt} none="No end date" /></td>
              {/* A copied row's reason is system text that names an internal table: the row says "synced" instead. */}
              <td className="qh-fleet-reason-cell">{g.reason && !g.syncedFrom ? <span className="qh-fleet-reason-t" title={g.reason}>{g.reason}</span> : <span className="qh-muted">—</span>}</td>
              <td className="qh-tright">
                {!g.syncedFrom && canWrite && <button className="qh-revoke" aria-expanded={askId === g.id} disabled={busyId === g.id} onClick={() => { setAskId(askId === g.id ? null : g.id); setAskWhy(''); }}>Remove</button>}
              </td>
            </tr>
            {askId === g.id && (
              <tr className="qh-editrow qh-revokerow"><td colSpan={NCOL}>
                <div className="qh-revokeconfirm qh-fleet-confirm" role="alert">
                  <span className="qh-revokeconfirm-say">{g.autoApprove
                    ? <>A DBA reviews the reads of {grantName(g, people)} again. Access does not change.</>
                    : <>{grantName(g, people)} loses read-only access to every server.{all.some(w => w.autoApprove && !w.syncedFrom && w.subjectType === g.subjectType && w.subject === g.subject) ? ' QueryHub also revokes the auto-approve on every server.' : ''} Grants that name a connection stay.</>} A query that is running finishes.</span>
                  <input className="qh-input qh-input-sm qh-revoke-why" type="text" maxLength={500} placeholder="Reason (optional)" aria-label="Reason for revoking (optional)" value={askWhy} onChange={e => setAskWhy(e.target.value)} />
                  <button className="qh-btn qh-btn-ghost qh-btn-sm" onClick={() => { setAskId(null); setAskWhy(''); }}>{g.autoApprove ? 'Keep auto-approve' : 'Keep access'}</button>
                  <button className="qh-btn qh-btn-danger qh-btn-sm" onClick={() => remove(g)}>{g.autoApprove ? 'Revoke auto-approve' : 'Revoke access'}</button>
                </div>
              </td></tr>
            )}
            {rowErr && rowErr.id === g.id && <tr className="qh-editrow"><td colSpan={NCOL}><div className="qh-roleform-err qh-fleet-rowerr">{rowErr.msg}</div></td></tr>}
            </React.Fragment>
          ))}
          {copies.length > 0 && (
            <tr className="qh-fleet-row qh-fleet-sum">
              <td>
                <span className="qh-fleet-who" title={copies.map(g => grantName(g, people)).join(', ')}>{copies.length} people</span>
                <span className="qh-fleet-kind qh-fleet-synced" title="QueryHub keeps these rows in step with the rules they were copied from. Change them there.">synced</span>
              </td>
              <td><span className="qh-fleet-kind">person</span></td>
              <td><TierBadge tier="RO" sm /></td>
              <td><span className="qh-fleet-auto" title="Reads on every server run without a DBA.">auto-approve</span></td>
              <td><span className="qh-fleet-kind">{copies.every(g => !g.expiresAt) ? 'No end date' : copies.filter(g => !g.expiresAt).length + ' with no end date'}</span></td>
              {/* The names are in the tooltip, which a keyboard or a touch screen cannot reach: the link opens the full list. */}
              <td><button className="qh-linkbtn" onClick={() => setOpen(true)}>Show them</button></td>
              <td className="qh-tright" />
            </tr>
          )}
          {passing.length === 0 && <QhTableNoMatch t={fleetT} colSpan={NCOL} />}
          </tbody>
        </table>
        </div>
      )}
      {!loadErr && rows && foldable && (
        <div className="qh-fleet-more">
          <button className="qh-linkbtn" aria-expanded={open} onClick={() => setOpen(!open)}>{open ? 'Show fewer' : 'Show all ' + all.length}</button>
        </div>
      )}
    </div>
  );
}

// ---------- Grants, layout A: person first (2026-11-13) ----------
// The operator could not read the old screen. It had an "Every server" block on
// top, a view switch and a card grid that counted direct grants only. Layout A
// shows one row per person (or per team). A row says how far the subject
// reaches, where the reach comes from, what is risky and when it ends. A click
// opens the per-server lines in place.
//
// The reach is computed here, from the lists that the screen already holds. It
// follows the precedence of the Effective access screen (qh-admin-effective.jsx):
// a live own grant on a server wins over the team grants there, an ended own
// grant leaves no access there, and team grants merge to the highest tier. A
// fleet-wide grant reaches every server that is not super-admin only, so the
// higher of it and the named grant counts. The Effective access screen stays
// the exact answer, because the server resolves it.
const GRA_RANK = { RO: 1, RW: 2, DDL: 3 };
const GRA_WEEK_MS = 7 * 86400000;
function graTier(t) { const u = String(t || 'RO').toUpperCase(); return GRA_RANK[u] ? u : 'RO'; }
function graMax(a, b) { return !a ? b : !b ? a : (GRA_RANK[b] > GRA_RANK[a] ? b : a); }
function graEnded(iso, now) { return !!iso && new Date(iso).getTime() <= now; }
function graIsProd(conn) { return !!conn && qhEnvChipWord(conn.env) === 'PROD'; }
// A fleet-wide team grant names the team by its key, and its display name is
// `subjectName`. The team list and the per-server grants use the display name.
function graFleetTeam(g) { return g.subjectName || g.subject; }
function graDays(ms) {
  const d = Math.ceil(ms / 86400000);
  return d <= 0 ? 'today' : d === 1 ? 'tomorrow' : 'in ' + d + ' days';
}
function graPlural(n, one, many) { return n + ' ' + (n === 1 ? one : (many || one + 's')); }

// The lines of one subject: its own per-server grants, the grants of its
// teams (a person only) and the fleet-wide grants that reach it.
function graLinesOf(st, fleet, s) {
  const out = [];
  (st.grants || []).forEach(g => {
    if (s.kind === 'user' && g.subjectType === 'user' && g.subject === s.id) out.push({ g, source: 'direct' });
    else if (g.subjectType === 'team' && s.kind === 'team' && g.subject === s.id) out.push({ g, source: 'direct' });
    else if (g.subjectType === 'team' && s.kind === 'user' && s.teams.indexOf(g.subject) >= 0) out.push({ g, source: 'team', team: g.subject });
  });
  (fleet || []).forEach(g => {
    const team = g.subjectType === 'team' ? graFleetTeam(g) : null;
    const hit = s.kind === 'user'
      ? (team ? s.teams.indexOf(team) >= 0 : g.subject === s.id)
      : (team === s.id);
    if (hit) out.push({ g, source: 'fleet', team: s.kind === 'user' ? team : null });
  });
  return out;
}

// Everything one row shows, from the lists alone.
function graSummary(st, fleet, s, now) {
  const conns = st.connections || [];
  const connOf = (id) => conns.find(c => c.id === id) || null;
  const lines = graLinesOf(st, fleet, s).map(l => ({ ...l, tier: graTier(l.g.tier), ended: graEnded(l.g.expiresAt, now) }));
  const live = lines.filter(l => !l.ended);
  // Per server: the own grant decides, an ended own grant blocks, teams merge.
  const per = new Map();
  lines.forEach(l => {
    if (l.source === 'fleet') return;
    const k = l.g.connectionId;
    if (!per.has(k)) per.set(k, { own: null, ownEnded: false, team: null });
    const p = per.get(k);
    if (l.source === 'direct') { if (l.ended) p.ownEnded = true; else p.own = graMax(p.own, l.tier); }
    else if (!l.ended) p.team = graMax(p.team, l.tier);
  });
  const eff = new Map();
  per.forEach((p, k) => { const t = p.own || (p.ownEnded ? null : p.team); if (t) eff.set(k, t); });
  const fleetLive = live.filter(l => l.source === 'fleet');
  // A fleet-wide auto-approve row (a waiver) skips the review. It gives no
  // access: the server writes the grant as a row of its own.
  const fleetReach = fleetLive.filter(l => !l.g.autoApprove && l.g.enabled !== false);
  const fleetTier = fleetReach.reduce((a, l) => graMax(a, l.tier), null);
  if (fleetTier) conns.forEach(c => { if (!c.deleted && !c.superAdminOnly && !c.replicaOf) eff.set(c.id, graMax(eff.get(c.id) || null, fleetTier)); });
  // A team line on a server where the own grant decides is not used.
  lines.forEach(l => { if (l.source === 'team') { const p = per.get(l.g.connectionId); l.overruled = !!(p && (p.own || p.ownEnded)); } });

  const tiers = { RO: 0, RW: 0, DDL: 0 };
  let prodTier = null, prod = false, write = false;
  eff.forEach((t, k) => {
    tiers[t] += 1;
    if (t !== 'RO') write = true;
    if (graIsProd(connOf(k))) { prod = true; if (t !== 'RO') prodTier = graMax(prodTier, t); }
  });

  // Auto-approve rules that reach this subject, live and switched on.
  const autos = (st.autoGrants || []).filter(a => a.enabled !== false && !graEnded(a.expiresAt, now) && (
    a.subjectType === 'team'
      ? (s.kind === 'team' ? a.user === s.id : s.teams.indexOf(a.user) >= 0)
      : (s.kind === 'user' && a.user === s.id)));
  const fleetAuto = fleetLive.some(l => l.g.autoApprove && l.g.enabled !== false);
  lines.forEach(l => {
    l.auto = l.source === 'fleet' ? !!(l.g.autoApprove && l.g.enabled !== false)
      : !l.ended && (fleetAuto || autos.some(a => !a.connectionId || a.connectionId === l.g.connectionId));
    l.prod = l.source !== 'fleet' && graIsProd(connOf(l.g.connectionId));
  });

  // Where the reach comes from, in one muted line.
  const teamsUsed = [];
  live.forEach(l => { if (l.source === 'team' && !l.overruled && teamsUsed.indexOf(l.team) < 0) teamsUsed.push(l.team); });
  const directN = live.filter(l => l.source === 'direct').length;
  const parts = [];
  if (fleetReach.length) parts.push('every server');
  if (teamsUsed.length) parts.push('via ' + teamsUsed.slice(0, 2).map(t => 'team ' + t).join(', ') + (teamsUsed.length > 2 ? ' and ' + (teamsUsed.length - 2) + ' more' : ''));
  const from = !live.length ? 'No live access'
    : !parts.length && !directN ? 'auto-approve only'
    : !parts.length ? (s.kind === 'team' ? 'granted to the team' : 'direct only')
    : parts.join(', ') + (directN ? ' + ' + directN + ' direct' : '');

  // Flags: exceptions only, each one a text chip.
  // "No end date" reads the subject's own RW and DDL grants only. A team grant
  // is standing on purpose: membership is what ends it. On 2026-11-13 none of
  // the 42 live team RW grants had an end, so the flag would mark every member.
  const flags = [];
  if (prodTier) flags.push({ kind: 'danger', text: prodTier + ' on PROD', say: 'Can write to a production server with ' + prodTier + '.' });
  if (s.kind === 'user' && live.some(l => l.source === 'direct' && l.tier !== 'RO' && !l.g.expiresAt))
    flags.push({ kind: 'warn', text: 'No end date', say: 'A direct RW or DDL grant has no end date.' });
  // Only an auto-approve rule that covers writes is a flag (2026-11-13). RO
  // auto-approve is the fleet default: on 2026-11-13 it marked 34 of 44 rows,
  // and one rule in the fleet covered RW. The Auto-approve chip still finds both.
  const autoWrite = autos.some(a => graTier(a.tier) !== 'RO')
    || fleetLive.some(l => l.g.autoApprove && l.g.enabled !== false && l.tier !== 'RO');
  if (autoWrite) flags.push({ kind: 'warn', text: 'RW auto-approve', say: 'Some of their write queries run without a DBA.' });
  if (s.enabled === false) flags.push({ kind: 'off', text: 'Account off', say: 'This account is disabled. Its grants are still standing.' });

  // The nearest end among the live grants.
  const ends = live.map(l => l.g.expiresAt).filter(Boolean).map(x => new Date(x).getTime()).filter(x => !isNaN(x));
  const nearest = ends.length ? Math.min(...ends) : null;
  return {
    lines, live, eff, tiers, from, flags, prod, write, nearest,
    soon: nearest !== null && nearest - now <= GRA_WEEK_MS,
    auto: autos.length > 0 || fleetAuto,
  };
}

// The subjects of a tab. People: the directory plus any grant subject that is
// not in it. Teams: the team list plus any team that a grant names.
function graSubjects(st, fleet, tab) {
  const teams = st.teams || [];
  if (tab === 'teams') {
    const out = teams.map(t => ({ kind: 'team', id: t.name, name: t.name, members: (t.members || []).length, teams: [] }));
    const seen = new Set(out.map(x => x.id));
    (st.grants || []).concat(fleet || []).forEach(g => {
      if (g.subjectType !== 'team') return;
      const id = g.connectionId ? g.subject : graFleetTeam(g);
      if (!seen.has(id)) { seen.add(id); out.push({ kind: 'team', id, name: id, members: null, teams: [] }); }
    });
    return out;
  }
  const people = st.people || [];
  const teamsOf = (h) => teams.filter(t => (t.members || []).indexOf(h) >= 0).map(t => t.name);
  const out = people.map(p => ({ kind: 'user', id: p.handle, name: qhPersonName(p.name || p.handle), handle: p.handle, enabled: p.enabled, person: p, teams: teamsOf(p.handle) }));
  const seen = new Set(out.map(x => x.id));
  (st.grants || []).concat(fleet || []).forEach(g => {
    if (g.subjectType !== 'user' || !g.subject || seen.has(g.subject)) return;
    seen.add(g.subject);
    out.push({ kind: 'user', id: g.subject, name: grantName(g, people), handle: g.subject, enabled: undefined, person: null, teams: teamsOf(g.subject) });
  });
  return out;
}

const GRA_CHIPS = [
  ['active', 'Active'], ['soon', 'Ends in 7 days'], ['write', 'Only write access'], ['prod', 'Only production'], ['auto', 'Auto-approve'],
];
const GRA_COUNTED = { active: true, soon: true, auto: true };
const GRA_DEFAULT = { active: true, soon: false, write: false, prod: false, auto: false };

// One subject's per-server lines, opened from its row (2026-12-22). The
// lines are a standard table: one search box, a column filter and a header
// sort. The operator asked to find a server among one person's grants, and to
// sort and filter by the end. The default order is the nearest end first, so
// ended grants lead and grants with no end come last. Ended grants always
// show: they are the ones that need a decision.
const GRA_MONTH_MS = 30 * 86400000;
const GRA_END_NONE = 'No end date';
function graEndBucket(iso, now) {
  if (!iso) return GRA_END_NONE;
  const ms = new Date(iso).getTime();
  if (isNaN(ms)) return 'Later';
  const left = ms - now;
  return left <= 0 ? 'Ended' : left <= GRA_WEEK_MS ? 'Ends in 7 days' : left <= GRA_MONTH_MS ? 'Ends in 30 days' : 'Later';
}
function graSrcSay(s, l) {
  return l.source === 'fleet' ? (l.team ? 'every server, team ' + l.team : 'every server')
    : l.source === 'team' ? 'team ' + l.team : (s.kind === 'team' ? 'team grant' : 'direct');
}
function graServerSay(l) { return l.source === 'fleet' ? 'Every server' : (l.g.connectionId || ''); }
function graDbsSay(l) {
  if (l.source === 'fleet') return 'all';
  const n = qhGrantDbNames(l.g);
  return n === 'all databases' ? 'all' : n;
}
// The columns of the lines of one subject. A line is a graSummary line. With
// `canWrite` the first column holds the box that picks a line for a bulk change.
function qhGraLineCols(s, now, canWrite) {
  return (canWrite ? [{ key: 'pick', label: '' }] : []).concat([
    { key: 'server', label: 'Server', filter: 'text', sort: 'text', value: graServerSay },
    { key: 'dbs', label: 'Databases', filter: 'text', sort: 'text', value: graDbsSay },
    { key: 'level', label: 'Level', filter: 'values', sort: 'number', value: l => GRA_RANK[l.tier], text: l => l.tier },
    { key: 'from', label: 'From', filter: 'values', sort: 'text', value: l => graSrcSay(s, l),
      text: l => [graSrcSay(s, l)].concat(l.auto ? ['auto-approve'] : [], l.overruled ? ['not used'] : [], l.g.syncedFrom ? ['synced'] : []) },
    { key: 'ends', label: 'Ends', filter: 'values', sort: 'date', value: l => l.g.expiresAt || null, text: l => graEndBucket(l.g.expiresAt, now) },
    { key: 'actions', label: '' },
  ]);
}
const GRA_LINE_SORT = { key: 'ends', dir: 'asc' };

// ---- Change a grant on its line (2026-12-22) ----
// The operator asked for a plain config table: a change is made on the line,
// with no separate editor and no Save. An end pick saves at once. A change that
// gives more access asks first in one line (InlineConfirm): a new level, "No
// end date", and giving an ended grant again. Remove asks too.
//
// A line can be changed when the subject holds it directly. Not a team's line
// on a person: a change there reaches every member, so it is made on the team.
// Not a mirrored team grant: the mirror writes it again (PATCH answers 409).
// Not a team grant with more than one level: one Level cell cannot show it, and
// a change would flatten it.
const GRA_PICKS = [7, 30, 90];
function graEditable(l, canWrite) {
  return !!canWrite && l.source === 'direct' && !l.g.syncedFrom && !l.g.mixedTier;
}
// Who the change reaches, as the subject of a sentence.
function graWho(s) { return s.kind === 'team' ? 'Every member of ' + s.name : s.name; }
// A person's own grant decides on its server (graSummary). When it goes, a
// team grant on the same server applies again. The Remove question says so.
function graTeamBack(sum, l) {
  const t = sum.lines.find(x => x.source === 'team' && !x.ended && x.g.connectionId === l.g.connectionId);
  return t ? ' Team ' + t.team + ' still gives ' + t.tier + ' there.' : '';
}
function graErrSay(e) {
  if (e && e.code === 'grant_ended') return 'This grant ended while the page was open. Pick an end again to give it again.';
  return (e && e.message) || 'QueryHub could not change this grant.';
}
// The new end of a line for a bulk pick: `days` from its own end (an ended
// line counts from today, as expIso does), or the end of `date`.
function graBulkEnd(l, b) {
  return b.date ? expIso({ ttl: 'date', expDate: b.date }) : expIso({ ttl: String(b.days) }, l.g.expiresAt);
}
// What a bulk change does, as one sentence, and the steps it runs. A line with
// no end is skipped by Extend: an end would shorten it.
function graBulkPlan(st, s, sum, lines, b) {
  if (b.kind === 'remove') {
    const back = lines.map(l => graTeamBack(sum, l)).filter(Boolean);
    return {
      steps: lines.map(l => ({ l, run: () => st.removeGrant(l.g.id) })),
      say: s.name + ' loses access on ' + graPlural(lines.length, 'server') + ': ' + lines.map(graServerSay).join(', ') + '.'
        + (s.kind === 'team' ? ' Every member loses it.' : '') + back.join('') + ' A query that is running finishes.',
      label: 'Revoke ' + graPlural(lines.length, 'grant'), done: 'Revoked ' + graPlural(lines.length, 'grant') + '.',
    };
  }
  const skip = lines.filter(l => !l.ended && !l.g.expiresAt);
  const go = lines.filter(l => l.ended || l.g.expiresAt);
  const again = go.filter(l => l.ended);
  const shorter = b.date ? go.filter(l => !l.ended && new Date(graBulkEnd(l, b)).getTime() < new Date(l.g.expiresAt).getTime()) : [];
  const say = (b.date ? 'Sets the end of ' + graPlural(go.length, 'grant') + ' to ' + qhFmt(graBulkEnd(go[0] || lines[0], b)) + '.'
    : 'Adds ' + b.days + ' days to ' + graPlural(go.length, 'grant') + '. Each one counts from its own end.')
    + (again.length ? ' Gives access again on ' + again.map(graServerSay).join(', ') + ', counted from today.' : '')
    + (shorter.length ? ' Shortens ' + shorter.map(graServerSay).join(', ') + '.' : '')
    + (skip.length ? ' Skips ' + graPlural(skip.length, 'grant') + ' with no end date: an end would shorten ' + (skip.length === 1 ? 'it' : 'them') + '.' : '');
  return {
    steps: go.map(l => ({ l, run: () => (l.ended
      ? st.changeGrant(l.g, { expiresAt: graBulkEnd(l, b), quiet: true })
      : st.extendGrant(l.g.id, { expiresAt: graBulkEnd(l, b), quiet: true })) })),
    say, label: 'Extend ' + graPlural(go.length, 'grant'), done: 'Extended ' + graPlural(go.length, 'grant') + '.',
  };
}
// Runs the steps one after another and stops at the first refusal. `went` has
// the ids of the grants that are done.
function graRunSteps(steps, i) {
  if (i >= steps.length) return Promise.resolve(i);
  return Promise.resolve().then(() => steps[i].run())
    .then(() => graRunSteps(steps, i + 1), e => { throw { at: i, went: steps.slice(0, i).map(x => x.l.g.id), e }; });
}
// The same steps side by side, for a Jr DBA. The server refuses each call and
// the call becomes a change request (qh-admin-changes.jsx), so one refusal
// must not stop the rest: one dialog takes them all with one reason. Resolves
// to the sentence of a sent request, or to null when each step ran. `went` has
// the ids of the grants that are done or that a request went out for.
function graAskSteps(steps) {
  return Promise.allSettled(steps.map(x => Promise.resolve().then(() => x.run()))).then(rs => {
    const asked = rs.filter(r => r.status === 'rejected' && r.reason && r.reason.asked);
    const bad = rs.map((r, i) => (r.status === 'rejected' && asked.indexOf(r) < 0 ? i : -1)).filter(i => i >= 0);
    if (bad.length) throw { at: bad[0], went: steps.filter((x, i) => bad.indexOf(i) < 0).map(x => x.l.g.id), e: rs[bad[0]].reason };
    // Read access runs at once and a request waits, so one run can do both.
    if (asked.length && asked.length < steps.length) return (steps.length - asked.length) + ' done. ' + asked.length + (asked.length === 1 ? ' waits' : ' wait') + ' for a super-admin.';
    return asked.length ? asked[0].reason.message : null;
  });
}

// The end of a direct line as a button, and the picks under it.
function GraEndMenu({ l, busy, onSet, onAsk, onClose }) {
  const [date, setDate] = useAcc('');
  const ended = l.ended;
  const lands = (d) => expIso({ ttl: String(d) }, l.g.expiresAt);
  const pick = (iso) => (ended ? onAsk({ kind: 'again', iso }) : onSet(iso));
  const dateBad = !date || date < expToday();
  return (
    <div className="qh-gra-endmenu" role="group" aria-label={'End date on ' + graServerSay(l)}>
      {GRA_PICKS.map(d => (
        <button key={d} type="button" className="qh-btn qh-btn-sm" disabled={busy} title={'Ends ' + qhFmt(lands(d))} onClick={() => pick(lands(d))}>
          {ended ? 'Grant again: +' + d + ' days' : (l.g.expiresAt ? '+' + d + ' days' : 'End in ' + d + ' days')}
        </button>
      ))}
      <input type="date" aria-label="End date" className="qh-input qh-input-sm qh-input-date" min={expToday()} value={date} onChange={e => setDate(e.target.value)} />
      <button type="button" className="qh-btn qh-btn-sm" disabled={busy || dateBad} onClick={() => pick(expIso({ ttl: 'date', expDate: date }))}>{ended ? 'Grant again until this date' : 'Set this date'}</button>
      {(ended || l.g.expiresAt) && <button type="button" className="qh-btn qh-btn-sm" disabled={busy} onClick={() => onAsk({ kind: ended ? 'again' : 'noend', iso: null })}>{ended ? 'Grant again with no end date' : 'No end date'}</button>}
      <button type="button" className="qh-btn qh-btn-ghost qh-btn-sm" disabled={busy} onClick={onClose}>Close</button>
    </div>
  );
}

// The databases of a direct line, picked in place.
function GraDbsEdit({ st, l, busy, onSave, onClose }) {
  const [dbs, setDbs] = useAcc(l.g.databases || ['*']);
  const norm = (x) => (!x || !x.length || x.includes('*') ? '*' : x.slice().sort().join(','));
  const same = norm(dbs) === norm(l.g.databases);
  return (
    <div className="qh-gra-dbsedit">
      <DbMultiPick conns={st.connections} connectionId={l.g.connectionId} databases={dbs} onChange={setDbs} />
      <div className="qh-gra-dbsacts">
        <button type="button" className="qh-btn qh-btn-ghost qh-btn-sm" disabled={busy} onClick={onClose}>Cancel</button>
        <span title={same ? 'Nothing to change.' : undefined}><button type="button" className="qh-btn qh-btn-primary qh-btn-sm" disabled={busy || same} onClick={() => onSave(dbs)}>Save databases</button></span>
      </div>
    </div>
  );
}

// `emptySay`: the words when the subject has no line (the person page says
// "No grants written directly against this person."). `onChanged`: called
// after a write, for a caller that holds its own copy (the person page).
// `asks`: a Jr DBA looks at it, and each write goes out as a request.
function GraDetail({ st, actor, s, sum, canWrite, asks, onPage, emptySay, onChanged }) {
  const [open, setOpen] = useAcc(null);       // { id, kind: 'end' | 'dbs' | 'tier' | 'remove' | 'again' | 'noend', tier, iso }
  const [busy, setBusy] = useAcc(null);
  const [err, setErr] = useAcc(null);         // { id, text }
  const [adding, setAdding] = useAcc(false);
  const [sel, setSel] = useAcc([]);
  const [bulk, setBulk] = useAcc(null);       // { kind: 'extend', days | date } | { kind: 'remove' }
  const [bulkDate, setBulkDate] = useAcc('');
  const [bulkMsg, setBulkMsg] = useAcc(null);
  const [q, setQ] = useAcc('');
  const now = Date.now();
  const t = useQhTable(qhGraLineCols(s, now, canWrite), { defaultSort: GRA_LINE_SORT });
  const term = qhFoldText(q.trim());
  const base = sum.lines.filter(l => !term || qhFoldText(graServerSay(l) + ' ' + graDbsSay(l)).indexOf(term) >= 0);
  const view = t.apply(base);
  const cols = t.cols.length;
  const pickable = view.filter(l => graEditable(l, canWrite));
  const picked = pickable.filter(l => sel.indexOf(l.g.id) >= 0);
  const allOn = pickable.length > 0 && picked.length === pickable.length;
  const toggle = (id) => { setSel(x => (x.indexOf(id) >= 0 ? x.filter(y => y !== id) : x.concat([id]))); setBulk(null); setBulkMsg(null); };
  const flip = (id, kind) => { setOpen(o => (o && o.id === id && o.kind === kind ? null : { id, kind })); setErr(null); };
  const run = (id, p) => {
    setBusy(id); setErr(null);
    return Promise.resolve(p).then(() => { setBusy(null); setOpen(null); onChanged && onChanged(); })
      .catch(e => { setBusy(null); setErr({ id, text: graErrSay(e) }); });
  };
  const target = (l) => qhGrantTarget(l.g);
  const plan = bulk ? graBulkPlan(st, s, sum, picked, bulk) : null;
  const runBulk = () => {
    if (!plan || !plan.steps.length) return;
    setBusy('bulk'); setBulkMsg(null);
    (asks ? graAskSteps(plan.steps) : graRunSteps(plan.steps, 0).then(() => null)).then(sent => {
      setBusy(null); setBulk(null); setSel([]); onChanged && onChanged();
      st.pushToast && st.pushToast(sent || plan.done);
    }, x => {
      setBusy(null); setBulk(null); onChanged && onChanged();
      // A second run must not add the days again to a grant that is done.
      setSel(v => v.filter(id => x.went.indexOf(id) < 0));
      setBulkMsg('Stopped at ' + graServerSay(plan.steps[x.at].l) + ': ' + graErrSay(x.e) + ' ' + x.went.length + ' of ' + plan.steps.length + ' done.');
    });
  };
  const taken = sum.lines.filter(l => l.source === 'direct').map(l => l.g.connectionId);
  const free = (st.connections || []).filter(c => taken.indexOf(c.id) < 0);
  return (
    <div className="qh-gra-detail">
      <div className="qh-gra-acts is-top">
        <AccSearch q={q} setQ={setQ} placeholder="Find a server or database" />
        {canWrite && <button type="button" className="qh-btn qh-btn-sm" aria-expanded={adding} disabled={!free.length && !adding}
          title={!free.length ? 'They already hold a grant on every connection.' : undefined}
          onClick={() => setAdding(a => !a)}>+ Add a connection</button>}
      </div>
      {adding && (
        <GrantForm st={st} actor={actor} people={st.people || []} teams={st.teams || []} lockName={s.name} taken={taken}
          init={{ subjectType: s.kind, subject: s.id, connectionId: free.length ? free[0].id : '', databases: ['*'], tier: 'RO', expiresAt: null }}
          onDone={() => { setAdding(false); onChanged && onChanged(); }} />
      )}
      {pickable.length > 0 && (
        <div className="qh-gra-bulk" role="group" aria-label="Change the picked grants">
          <label className="qh-gra-bulkall">
            <input type="checkbox" checked={allOn} disabled={busy === 'bulk'}
              ref={el => { if (el) el.indeterminate = picked.length > 0 && !allOn; }}
              onChange={() => { setSel(allOn ? [] : pickable.map(l => l.g.id)); setBulk(null); setBulkMsg(null); }} />
            {picked.length ? picked.length + ' selected' : 'Select all'}
          </label>
          {picked.length > 0 && <>
            <span className="qh-gra-bulkl">Extend:</span>
            {GRA_PICKS.map(d => <button key={d} type="button" className="qh-btn qh-btn-sm" disabled={busy === 'bulk'} onClick={() => setBulk({ kind: 'extend', days: d })}>+{d} days</button>)}
            <input type="date" aria-label="End date for the picked grants" className="qh-input qh-input-sm qh-input-date" min={expToday()} value={bulkDate} onChange={e => setBulkDate(e.target.value)} />
            <button type="button" className="qh-btn qh-btn-sm" disabled={busy === 'bulk' || !bulkDate || bulkDate < expToday()} onClick={() => setBulk({ kind: 'extend', date: bulkDate })}>Set this date</button>
            <button type="button" className="qh-revoke" disabled={busy === 'bulk'} onClick={() => setBulk({ kind: 'remove' })}>Remove</button>
          </>}
        </div>
      )}
      {plan && (
        plan.steps.length
          ? <InlineConfirm danger={bulk.kind === 'remove'} busy={busy === 'bulk'} say={plan.say} confirmLabel={plan.label} cancelLabel="Keep as is"
              onCancel={() => setBulk(null)} onConfirm={runBulk} />
          : <div className="qh-exp-note" role="status">{plan.say} <button type="button" className="qh-linkbtn" onClick={() => setBulk(null)}>Close</button></div>
      )}
      {bulkMsg && <div className="qh-roleform-err" role="alert">{bulkMsg}</div>}
      <QhTableNote t={t} shown={view.length} total={base.length} noun="grants" />
      <div className="qh-gra-linewrap"><div className="qh-tablewrap">
        <table className="qh-atable qh-acttable qh-gra-lines" aria-label={'Access of ' + s.name}>
          <QhTableHead t={t} rows={base} />
          <tbody>
            {view.map(l => {
              const id = l.g.id;
              const edit = graEditable(l, canWrite);
              const mine = open && open.id === id ? open : null;
              const isBusy = busy === id || busy === 'bulk';
              return (
                <React.Fragment key={l.source + ':' + id}>
                  <tr className={'qh-gra-line' + (l.ended ? ' is-ended' : '') + (edit && sel.indexOf(id) >= 0 ? ' is-picked' : '')}>
                    {canWrite && <td className="qh-gra-pick">{edit && <input type="checkbox" aria-label={'Pick ' + graServerSay(l)} checked={sel.indexOf(id) >= 0} disabled={busy === 'bulk'} onChange={() => toggle(id)} />}</td>}
                    <td><span className="qh-gra-srv">{graServerSay(l)}</span>{l.prod && <> <span className="qh-envtag-sm env-production">PROD</span></>}</td>
                    <td className="qh-gra-dbs">{edit && !l.ended
                      ? <button type="button" className="qh-gra-cellbtn" aria-expanded={!!(mine && mine.kind === 'dbs')} title="Change the databases" onClick={() => flip(id, 'dbs')}>{graDbsSay(l)}</button>
                      : graDbsSay(l)}</td>
                    <td>{edit && !l.ended
                      ? <select className="qh-select qh-gra-tiersel" aria-label={'Level on ' + graServerSay(l)} disabled={isBusy}
                          value={mine && mine.kind === 'tier' ? mine.tier : l.tier}
                          onChange={e => { const v = e.target.value; setErr(null); setOpen(v === l.tier ? null : { id, kind: 'tier', tier: v }); }}>
                          {QH_TIERS.map(x => <option key={x} value={x}>{x}</option>)}
                        </select>
                      : <TierBadge tier={l.tier} sm />}
                      {l.g.mixedTier && <> <span className="qh-gra-note" title="This team grant has more than one level. It cannot be changed here.">mixed</span></>}
                    </td>
                    <td>
                      <span className="qh-gra-src">{graSrcSay(s, l)}</span>
                      {l.overruled && <> <span className="qh-gra-note" title="Their own grant on this server wins over the team grant.">not used</span></>}
                      {l.g.syncedFrom && <> <span className="qh-gra-note" title={'This grant comes from ' + l.g.syncedFrom + '. Change it there.'}>synced</span></>}
                      {l.auto && <> <span className="qh-gra-flag is-warn" title="Queries here run without a DBA.">auto-approve</span></>}
                    </td>
                    <td>{edit
                      ? <button type="button" className="qh-gra-cellbtn qh-gra-endbtn" aria-expanded={!!(mine && mine.kind === 'end')} title="Change the end date" onClick={() => flip(id, 'end')}>
                          <EndChip iso={l.g.expiresAt} none={GRA_END_NONE} /><span className="qh-gra-caret" aria-hidden="true">▾</span>
                        </button>
                      : <EndChip iso={l.g.expiresAt} none={GRA_END_NONE} />}</td>
                    <td className="qh-tright"><div className="qh-rowacts">
                      {edit && <button type="button" className="qh-revoke qh-gra-remove" aria-expanded={!!(mine && mine.kind === 'remove')} onClick={() => flip(id, 'remove')}>Remove</button>}
                    </div></td>
                  </tr>
                  {mine && mine.kind === 'end' && (
                    <tr className="qh-editrow"><td colSpan={cols}>
                      <GraEndMenu l={l} busy={isBusy} onClose={() => setOpen(null)}
                        onSet={iso => run(id, st.extendGrant(id, { expiresAt: iso }))}
                        onAsk={a => setOpen({ id, ...a })} />
                    </td></tr>
                  )}
                  {mine && mine.kind === 'dbs' && (
                    <tr className="qh-editrow"><td colSpan={cols}>
                      <GraDbsEdit st={st} l={l} busy={isBusy} onClose={() => setOpen(null)}
                        onSave={dbs => run(id, st.changeGrant(l.g, { databases: dbs, say: 'Databases changed.' }))} />
                    </td></tr>
                  )}
                  {mine && mine.kind === 'tier' && (
                    <tr className="qh-editrow"><td colSpan={cols}>
                      <InlineConfirm busy={isBusy} danger={GRA_RANK[mine.tier] > GRA_RANK[l.tier]}
                        confirmLabel={'Change to ' + mine.tier} cancelLabel="Keep as is"
                        say={graWho(s) + ' gets ' + mine.tier + ' on ' + target(l) + ' instead of ' + l.tier + '.'}
                        onCancel={() => setOpen(null)}
                        onConfirm={() => run(id, st.changeGrant(l.g, { tier: mine.tier, say: 'Level changed to ' + mine.tier + '.' }))} />
                    </td></tr>
                  )}
                  {mine && (mine.kind === 'again' || mine.kind === 'noend') && (
                    <tr className="qh-editrow"><td colSpan={cols}>
                      <InlineConfirm busy={isBusy} cancelLabel="Keep as is"
                        confirmLabel={mine.kind === 'again' ? 'Grant again' : 'Remove the end date'}
                        say={mine.kind === 'again'
                          ? graWho(s) + ' gets ' + l.tier + ' on ' + target(l) + ' again' + (mine.iso ? ', until ' + qhFmt(mine.iso) : ', with no end date') + '.'
                          : graWho(s) + ' keeps ' + l.tier + ' on ' + target(l) + ' with no end date, until someone revokes it.'}
                        onCancel={() => setOpen(null)}
                        onConfirm={() => run(id, mine.kind === 'again'
                          ? st.changeGrant(l.g, { expiresAt: mine.iso, say: 'Access given again.' })
                          : st.extendGrant(id, { expiresAt: null }))} />
                    </td></tr>
                  )}
                  {mine && mine.kind === 'remove' && (
                    <tr className="qh-editrow qh-revokerow"><td colSpan={cols}>
                      <InlineConfirm danger confirmLabel="Revoke access" cancelLabel="Keep access"
                        say={s.name + ' loses ' + l.tier + ' on ' + target(l) + '.' + (s.kind === 'team' ? ' Every member loses it.' : '') + graTeamBack(sum, l) + ' A query that is running finishes.'}
                        onCancel={() => setOpen(null)}
                        onConfirm={() => { setOpen(null); st.revokeGrant(id, actor); onChanged && onChanged(); }} />
                    </td></tr>
                  )}
                  {err && err.id === id && (
                    <tr className="qh-editrow"><td colSpan={cols}><div className="qh-roleform-err" role="alert">{err.text}</div></td></tr>
                  )}
                </React.Fragment>
              );
            })}
            {sum.lines.length === 0 && <tr><td colSpan={cols} className="qh-gra-none">{emptySay || 'No access.'}</td></tr>}
            {sum.lines.length > 0 && base.length === 0 && (
              <tr><td colSpan={cols} className="qh-gra-none">No server or database matches this text. <button type="button" className="qh-linkbtn" onClick={() => setQ('')}>Clear the search</button></td></tr>
            )}
            {base.length > 0 && view.length === 0 && <QhTableNoMatch t={t} colSpan={cols} />}
          </tbody>
        </table>
      </div></div>
      {onPage && s.kind === 'user' && s.person && (
        <div className="qh-gra-acts">
          <button type="button" className="qh-btn qh-btn-ghost qh-btn-sm" onClick={onPage}>Open their page</button>
        </div>
      )}
    </div>
  );
}

// ---------- The columns of the five lists (the standard table, 2026-12-02) ----------
// One builder per list. A cell that shows a name and a handle filters on both.
// An end sorts as a date: an end that never comes is empty and sorts last.
const qhAccTiersSay = (tiers) => ['RO', 'RW', 'DDL'].filter(x => tiers[x]).map(x => x + ' ' + tiers[x]).join(' · ');

// Overview list (grid). A row is { s, sum }.
function qhAccListCols(tab) {
  return [
    { key: 'who', label: tab === 'teams' ? 'Team' : 'Person', filter: 'text', sort: 'text',
      value: r => r.s.name, text: r => [r.s.name, r.s.handle] },
    { key: 'reach', label: 'Reach', filter: 'text', sort: 'number',
      value: r => r.sum.eff.size, text: r => [qhAccTiersSay(r.sum.tiers), r.sum.from] },
    { key: 'flags', label: 'Flags', filter: 'values', sort: 'number',
      value: r => r.sum.flags.length || null, text: r => r.sum.flags.map(f => f.text) },
    { key: 'ends', label: 'Ends', sort: 'date',
      value: r => (r.sum.nearest !== null ? new Date(r.sum.nearest) : null) },
  ];
}

// Grants, By grant table.
function qhAccGrantCols(people) {
  const by = (g) => qhPersonName(g.grantedByName || g.grantedBy) || null;
  return [
    { key: 'subject', label: 'Subject', filter: 'text', sort: 'text',
      value: g => grantName(g, people), text: g => [grantName(g, people), g.subject] },
    { key: 'target', label: 'Target', filter: 'text', sort: 'text', value: g => qhGrantTarget(g) },
    { key: 'tier', label: 'Tier', filter: 'values', sort: 'text', value: g => g.tier },
    { key: 'ends', label: 'Ends', sort: 'date', value: g => g.expiresAt || null },
    { key: 'by', label: 'Granted by', filter: 'text', sort: 'text', value: by, text: g => [by(g), g.grantedBy] },
    { key: 'actions', label: '' },
  ];
}

// Auto-approve, All rows table.
function qhAccAutoCols() {
  const scope = (a) => (!a.connectionId ? AUTO_EVERYWHERE : a.connectionId + ' / ' + (autoAllDbs(a.databaseId) ? 'all databases' : a.databaseId));
  const by = (a) => qhPersonName(a.createdByName || a.createdBy) || null;
  return [
    { key: 'subject', label: 'Person or team', filter: 'text', sort: 'text',
      value: a => qhPersonName(a.userName || a.user), text: a => [qhPersonName(a.userName || a.user), a.user] },
    { key: 'scope', label: 'Scope', filter: 'text', sort: 'text', value: scope },
    { key: 'tier', label: 'Tier', filter: 'values', sort: 'text', value: a => a.tier },
    { key: 'ends', label: 'Ends', sort: 'date', value: a => a.expiresAt || null },
    { key: 'runs', label: 'Runs', sort: 'number', value: a => (typeof a.runCount === 'number' ? a.runCount : null), text: a => autoRunsSay(a) },
    { key: 'by', label: 'Granted by', filter: 'text', sort: 'text', value: by, text: a => [by(a), a.createdBy] },
    { key: 'actions', label: '' },
  ];
}

// Admin scopes table.
function qhAccScopeCols() {
  const roleSay = (s) => (s.role === 'super' ? 'super-admin' : 'DBA');
  return [
    { key: 'admin', label: 'Admin', filter: 'text', sort: 'text', value: s => s.admin },
    { key: 'role', label: 'Role', filter: 'values', sort: 'text', value: roleSay },
    { key: 'approve', label: 'Can approve', filter: 'values', sort: 'text',
      value: s => (s.canApprove || []).join(', '), text: s => s.canApprove || [] },
    { key: 'conns', label: 'Connections', filter: 'text', sort: 'text',
      value: s => (s.connections || []).join(', '), text: s => s.connections || [] },
    { key: 'ends', label: 'Ends', sort: 'date', value: s => s.expiresAt || null },
    { key: 'actions', label: '' },
  ];
}

// People table. `teamsOf(handle)` gives the teams of one person.
function qhAccPeopleCols(teamsOf, roles, rolesState) {
  return [
    { key: 'person', label: 'Person', filter: 'text', sort: 'text', value: p => qhPersonName(p.name) },
    { key: 'handle', label: 'Handle', filter: 'text', sort: 'text', value: p => p.handle },
    { key: 'role', label: 'Role', filter: 'values', sort: 'text', value: p => (rolesState === 'ok' ? qhPersonRoleCell(p, roles, rolesState) : null) },
    { key: 'status', label: 'Status', filter: 'values', sort: 'text', value: p => qhPersonStatus(p) },
    { key: 'teams', label: 'Teams', filter: 'values', sort: 'text',
      value: p => teamsOf(p.handle).map(t => t.name).join(', '), text: p => teamsOf(p.handle).map(t => t.name) },
    { key: 'actions', label: '' },
  ];
}

// The list itself: chips, search, People or Teams, one row per subject.
function GraList({ st, actor, canWrite, asks, fleet, fleetErr, onFleetRetry, onFleetRows, onPage }) {
  const [tab, setTab] = useAcc('people');
  const [on, setOn] = useAcc(GRA_DEFAULT);
  const [q, setQ] = useAcc('');
  const [showExpired, setShowExpired] = useAcc(false);
  const [open, setOpen] = useAcc(null);
  const [manage, setManage] = useAcc(false);
  const listT = useQhTable(qhAccListCols(tab));
  const now = Date.now();
  const rows = graSubjects(st, fleet, tab).map(s => ({ s, sum: graSummary(st, fleet, s, now) }))
    .filter(r => r.sum.lines.length > 0);
  const count = (k) => rows.filter(r => k === 'active' ? r.sum.live.length > 0 : r.sum[k]).length;
  const t = q.trim().toLowerCase();
  const shown = rows.filter(r => {
    // "Show" on the expired footnote also lists a subject whose grants all ended.
    if (on.active && !r.sum.live.length && !showExpired) return false;
    if (on.soon && !r.sum.soon) return false;
    if (on.write && !r.sum.write) return false;
    if (on.prod && !r.sum.prod) return false;
    if (on.auto && !r.sum.auto) return false;
    if (!t) return true;
    const hay = (r.s.name + ' ' + (r.s.handle || '') + ' ' + r.sum.lines.map(l => l.g.connectionId || '').join(' ')).toLowerCase();
    return hay.indexOf(t) >= 0;
  }).sort((a, b) => (b.sum.flags.length > 0) - (a.sum.flags.length > 0) || a.s.name.localeCompare(b.s.name));
  // A subject whose grants all ended is not active. The footnote counts the
  // subjects that Active hides for that reason. An open row shows its ended
  // grants anyway (GraDetail).
  const hidden = on.active && !showExpired ? rows.filter(r => !r.sum.live.length).length : 0;
  const clear = () => { setOn({ active: false, soon: false, write: false, prod: false, auto: false }); setQ(''); };
  const tiersSay = qhAccTiersSay;
  const view = listT.apply(shown);
  const loading = st.grantsState === 'loading';
  return (
    <div className="qh-gra">
      <div className="qh-gra-filters" role="group" aria-label="Filters">
        <AccSearch q={q} setQ={setQ} placeholder="Find a person, handle or server" />
        {GRA_CHIPS.map(([k, label]) => (
          <button key={k} type="button" aria-pressed={!!on[k]} className={'qh-gra-chip' + (on[k] ? ' is-on' : '')}
            onClick={() => setOn(o => ({ ...o, [k]: !o[k] }))}>
            {label}{GRA_COUNTED[k] && <span className="qh-gra-chip-n">{count(k)}</span>}
          </button>
        ))}
      </div>
      <div className="qh-gra-bar">
        <div className="qh-seg qh-seg-sm" role="group" aria-label="Show">
          {[['people', 'People'], ['teams', 'Teams']].map(([v, l]) => (
            <button key={v} type="button" aria-pressed={tab === v} className={'qh-seg-opt' + (tab === v ? ' is-active' : '')}
              onClick={() => { setTab(v); setOpen(null); listT.clear(); }}>{l}</button>
          ))}
        </div>
        <span className="qh-gra-shown">{graPlural(shown.length, tab === 'teams' ? 'team' : 'person', tab === 'teams' ? 'teams' : 'people')}</span>
      </div>

      <QhTableNote t={listT} shown={view.length} total={shown.length} noun={tab === 'teams' ? 'teams' : 'people'} />
      <div className="qh-gra-table">
        <QhTableHead t={listT} rows={shown} grid headClass="qh-gra-head" filterClass="qh-gra-colfilter" />
        {loading && (
          <div className="qh-gra-skel" role="status">
            <span className="qh-skel-sr">Loading grants</span>
            {[64, 48, 72, 56].map((w, i) => <div key={i} className="qh-gra-skelrow"><span className="qh-skel-bar" style={{ width: w + '%' }} /></div>)}
          </div>
        )}
        {!loading && st.grantsState === 'error' && (
          <div className="qh-gra-empty">QueryHub could not read the grants. {st.reloadGrants && <button type="button" className="qh-linkbtn" onClick={() => st.reloadGrants()}>Try again</button>}</div>
        )}
        {!loading && st.grantsState !== 'error' && view.map(({ s, sum }) => {
          const key = s.kind + ':' + s.id;
          const isOpen = open === key;
          return (
            <div key={key} className={'qh-gra-row' + (isOpen ? ' is-open' : '')}>
              <button type="button" className="qh-gra-rowbtn" aria-expanded={isOpen} onClick={() => setOpen(isOpen ? null : key)}>
                <span className="qh-gra-who">
                  <span className="qh-gra-name">{s.name}</span>
                  <span className="qh-gra-sub">{s.kind === 'team'
                    ? (s.members === null ? 'not in the team list' : graPlural(s.members, 'member'))
                    : <span className="qh-mono">{s.handle}</span>}</span>
                </span>
                <span className="qh-gra-reach">
                  <span className="qh-gra-reachtop">
                    {sum.eff.size > 0 && <span className="qh-gra-n">{graPlural(sum.eff.size, 'server')}</span>}
                    <span className="qh-gra-tiers">{tiersSay(sum.tiers) || 'No live access'}</span>
                  </span>
                  <span className="qh-gra-from">{sum.from}</span>
                </span>
                <span className="qh-gra-flags">
                  {sum.flags.map(f => <span key={f.text} className={'qh-gra-flag is-' + f.kind} title={f.say}>{f.text}</span>)}
                </span>
                <span className="qh-gra-ends" title={sum.nearest !== null ? qhFmt(new Date(sum.nearest).toISOString()) : undefined}>
                  {sum.nearest !== null ? graDays(sum.nearest - now) : sum.live.length ? 'No end' : '—'}
                </span>
              </button>
              {isOpen && <GraDetail st={st} actor={actor} s={s} sum={sum} canWrite={canWrite} asks={asks} onPage={() => onPage(s.handle)} />}
            </div>
          );
        })}
        {!loading && st.grantsState !== 'error' && shown.length > 0 && view.length === 0 && <QhTableNoMatch t={listT} grid />}
        {!loading && st.grantsState !== 'error' && shown.length === 0 && (
          <div className="qh-gra-empty">
            {rows.length ? <>No one matches these filters. <button type="button" className="qh-linkbtn" onClick={clear}>Clear filters</button></> : 'No one has access yet.'}
          </div>
        )}
      </div>

      {showExpired || hidden > 0 ? (
        <div className="qh-gra-foot">
          {showExpired
            ? <>People and teams with only ended grants are shown. <button type="button" className="qh-linkbtn" onClick={() => setShowExpired(false)}>Hide</button></>
            : <>{tab === 'teams' ? graPlural(hidden, 'team') : graPlural(hidden, 'person', 'people')} with only ended grants hidden {'·'} <button type="button" className="qh-linkbtn" onClick={() => setShowExpired(true)}>Show</button></>}
        </div>
      ) : null}
      <div className="qh-gra-foot qh-gra-fleetfoot">
        {fleetErr
          ? <>{fleetErr} <button type="button" className="qh-linkbtn" onClick={onFleetRetry}>Try again</button></>
          : fleet === null ? 'Reading fleet-wide grants' : graPlural(fleet.length, 'fleet-wide grant')}
        {' · '}
        <button type="button" className="qh-linkbtn" aria-expanded={manage} onClick={() => setManage(m => !m)}>{manage ? 'Hide' : 'Manage'}</button>
      </div>
      {manage && <FleetGrantsBlock st={st} canWrite={canWrite} onRows={onFleetRows} />}
    </div>
  );
}

function GrantsView({ st, user }) {
  const actor = 'dba.' + user.name.split(' ')[0].toLowerCase();
  const asks = !!(user && user.level === 'jr_dba');
  const canWrite = asks || !!(user && user.role === 'super');
  // Layout A is the DEFAULT (2026-11-13). By subject and By grant stay for the
  // bulk work they are good at.
  const [mode, setMode] = useAcc('list');
  const [q, setQ] = useAcc('');
  const [addingSubject, setAddingSubject] = useAcc(false);
  const [editKey, setEditKey] = useAcc(null);
  const [group, setGroup] = useAcc('none');
  const [adding, setAdding] = useAcc(false);
  const [editId, setEditId] = useAcc(null);
  const [extendId, setExtendId] = useAcc(null);
  const [revokeId, setRevokeId] = useAcc(null);   // the grant whose inline confirm is open
  const [revokeWhy, setRevokeWhy] = useAcc('');     // the optional reason typed in that row
  const grantT = useQhTable(qhAccGrantCols(st.people));   // the standard table (2026-12-02)
  const c0 = (st.connections || [])[0] || { id: '' };
  const blank = { subjectType: 'user', subject: '', connectionId: c0.id, databases: ['*'], tier: 'RO' };

  // The fleet-wide grants. The list reads them for its rows, and the Manage
  // block hands its own reads back, so an add or a remove there shows here.
  const [fleet, setFleet] = useAcc(null);
  const [fleetErr, setFleetErr] = useAcc(null);
  const loadFleet = () => {
    setFleetErr(null);
    return qhApi.adminFleetGrants()
      .then(r => setFleet(r.grants || []))
      .catch(e => setFleetErr((e && e.message) || 'QueryHub could not read the fleet-wide grants.'));
  };
  React.useEffect(() => { loadFleet(); }, []);

  // By-subject: fold the flat grants into one card per subject.
  const subjects = (() => {
    const m = new Map();
    st.grants.forEach(g => { const k = g.subjectType + '\u0000' + g.subject; if (!m.has(k)) m.set(k, { subjectType: g.subjectType, subject: g.subject, subjectName: g.subjectName, targets: [] }); m.get(k).targets.push(g); });
    let arr = [...m.values()];
    const t = q.trim().toLowerCase();
    if (t) arr = arr.filter(s => ((s.subjectName || subjLabel(st.people, s.subjectType, s.subject)) + ' ' + s.subject + ' ' + s.targets.map(g => g.connectionId + ' ' + qhGrantDbNames(g) + ' ' + g.tier).join(' ')).toLowerCase().includes(t));
    return arr.sort((a, b) => a.subjectType !== b.subjectType ? (a.subjectType === 'team' ? -1 : 1) : (a.subject < b.subject ? -1 : 1));
  })();

  // "Add person" opens the Add person dialog (2026-11-13). `onAdded` opens
  // that person's page, as soon as the people list holds them.
  const [addPersonOpen, setAddPersonOpen] = useAcc(false);
  const [bulk, setBulk] = useAcc(false);
  const [pageHandle, setPageHandle] = useAcc(null);
  const pagePerson = pageHandle ? ((st.people || []).find(p => p.handle === pageHandle) || null) : null;
  const newBtn = () => {
    if (mode === 'grant') { setAdding(a => !a); setEditId(null); }
    else if (mode === 'list') setAddPersonOpen(true);
    else { setAddingSubject(true); setEditKey(null); }
  };

  return (
    <div className="qh-apad">
      <div className="qh-aview-head">
        <div><div className="qh-aview-title">Grants</div><div className="qh-aview-sub">Who can reach which server, and how. Click a row to see each server.</div></div>
        <button className="qh-btn qh-btn-primary qh-btn-sm" onClick={newBtn}><AIcon.plus />{mode === 'grant' ? 'New grant' : mode === 'list' ? 'Add person' : 'Grant access'}</button>
      </div>

      <div className="qh-conn-controls">
        {mode !== 'list' && <AccSearch q={q} setQ={setQ} placeholder={mode === 'subject' ? 'Filter by subject or target…' : 'Filter by subject, server, database…'} />}
        <AccGroupBy label="View" group={mode} setGroup={(v) => { setMode(v); setPageHandle(null); }} options={[['list', 'Overview'], ['subject', 'By subject'], ['grant', 'By grant']]} />
        {mode === 'grant' && <AccGroupBy group={group} setGroup={setGroup} options={[['none', 'None'], ['subject', 'Subject'], ['server', 'Server'], ['database', 'Database']]} />}
        {mode === 'list' && !pagePerson && !bulk && canWrite && <button type="button" className="qh-btn qh-btn-ghost qh-btn-sm qh-gra-bulkbtn" onClick={() => setBulk(true)}>Grant to several people</button>}
      </div>

      {mode === 'list' ? (
        <>
          {bulk && !pagePerson && <BulkGrantPanel st={st} actor={actor} onDone={() => setBulk(false)} />}
          {pagePerson
            ? <PersonPage st={st} actor={actor} person={pagePerson} canWrite={canWrite} asks={asks} onBack={() => setPageHandle(null)} />
            : <GraList st={st} actor={actor} canWrite={canWrite} asks={asks} fleet={fleet} fleetErr={fleetErr} onFleetRetry={loadFleet}
                onFleetRows={(rows) => { setFleet(rows); setFleetErr(null); }} onPage={setPageHandle} />}
          {addPersonOpen && <AddPersonDialog st={st} onClose={() => setAddPersonOpen(false)} onAdded={(p) => setPageHandle(p)} />}
        </>
      ) : mode === 'subject' ? (
        <>
          {addingSubject && <div className="qh-subjcard is-editing"><SubjectAccessEditor st={st} actor={actor} onDone={() => setAddingSubject(false)} /></div>}
          <div className="qh-subjlist">
            {subjects.map(s => {
              const key = s.subjectType + '\u0000' + s.subject;
              if (editKey === key) return <div key={key} className="qh-subjcard is-editing"><SubjectAccessEditor st={st} actor={actor} subjectType0={s.subjectType} subject0={s.subject} name0={s.subjectName} lockSubject onDone={() => setEditKey(null)} /></div>;
              return (
                <div key={key} className="qh-subjcard">
                  <div className="qh-subjcard-main">
                    <div className="qh-subjcard-head"><span className={'qh-subj-type ' + s.subjectType}>{s.subjectType}</span><span className="qh-subjcard-name">{s.subjectName || subjLabel(st.people, s.subjectType, s.subject)}</span><span className="qh-subjcard-count">{s.targets.length} connection{s.targets.length === 1 ? '' : 's'}</span></div>
                    <div className="qh-subjcard-targets">
                      {s.targets.map(g => <span key={g.id} className="qh-acctarget"><span className="qh-acctarget-t">{qhGrantTarget(g)}</span><TierBadge tier={g.tier} sm /><ExpiryChip iso={g.expiresAt} /></span>)}
                    </div>
                  </div>
                  <div className="qh-subjcard-acts"><button className="qh-rowbtn" onClick={() => { setEditKey(key); setAddingSubject(false); }}><AIcon.edit />Edit access</button></div>
                </div>
              );
            })}
            {subjects.length === 0 && <div className="qh-conn-empty">No grants match your filter.</div>}
          </div>
        </>
      ) : (
        <>
          {adding && <GrantForm init={blank} actor={actor} st={st} people={st.people} teams={st.teams} onDone={() => setAdding(false)} />}
          {(() => {
            const base = st.grants.filter(g => { const t = q.trim().toLowerCase(); if (!t) return true; return (grantName(g, st.people) + ' ' + g.subject + ' ' + g.connectionId + ' ' + qhGrantDbNames(g) + ' ' + g.tier + ' ' + (g.grantedBy || '')).toLowerCase().includes(t); });
            // Column filters and sort run on the flat list. Then the groups form.
            const rows = grantT.apply(base);
            const keyFn = group === 'subject' ? (g => g.subjectType + ' · ' + g.subject) : group === 'server' ? (g => g.connectionId) : group === 'database' ? (g => qhGrantTarget(g)) : null;
            const grouped = keyFn ? accGroup(rows, keyFn) : [['', rows]];
            function renderRow(g) {
              if (editId === g.id) return <tr key={g.id} className="qh-editrow"><td colSpan={6}><GrantForm init={{ ...g }} actor={actor} st={st} people={st.people} teams={st.teams} onDone={() => setEditId(null)} /></td></tr>;
              // An ended grant still lists (the server keeps it until a revoke),
              // and readers treat it as no access: it says "Ended" and has no
              // Extend (2026-10-23). A grant with no end has nothing to extend.
              const end = qhEndState(g.expiresAt).state;
              const canExtend = end === 'live' || end === 'soon';
              return (
                <React.Fragment key={g.id}>
                <tr className={end === 'ended' ? 'is-ended' : undefined}>
                  <td><span className={'qh-subj-type ' + g.subjectType}>{g.subjectType}</span> <b>{grantName(g, st.people)}</b>{g.subjectType === 'user' && grantName(g, st.people) !== g.subject && <div className="qh-muted qh-mono" style={{ fontSize: 11.5 }}>{g.subject}</div>}</td>
                  <td className="qh-mono">{qhGrantTarget(g)}</td>
                  <td><TierBadge tier={g.tier} sm /></td>
                  <td><EndChip iso={g.expiresAt} /></td>
                  <td className="qh-muted"><span className="qh-grantby" title={grantByLabel(g)}>{grantByLabel(g)}</span>{g.grantedByName && g.grantedByName !== g.grantedBy && <div className="qh-muted qh-mono" style={{ fontSize: 11.5 }}>{g.grantedBy}</div>}</td>
                  <td className="qh-tright"><div className="qh-rowacts">
                    {canExtend && <button className="qh-rowbtn" aria-expanded={extendId === g.id} onClick={() => { setExtendId(x => x === g.id ? null : g.id); setEditId(null); setAdding(false); }}>Extend</button>}
                    <button className="qh-rowbtn" onClick={() => { setEditId(g.id); setExtendId(null); setAdding(false); }}><AIcon.edit />Edit</button><button className="qh-revoke" aria-expanded={revokeId === g.id} onClick={() => { setRevokeId(x => x === g.id ? null : g.id); setRevokeWhy(''); setExtendId(null); }}>Revoke</button></div></td>
                </tr>
                {revokeId === g.id && <tr className="qh-editrow qh-revokerow"><td colSpan={6}>
                  <div className="qh-revokeconfirm" role="alert">
                    <span className="qh-revokeconfirm-say">{grantName(g, st.people)} loses {g.tier} on {qhGrantTarget(g)}. A query that is running finishes.</span>
                    <input className="qh-input qh-input-sm qh-revoke-why" type="text" maxLength={500} placeholder="Reason (optional)" aria-label="Reason for revoking (optional)" value={revokeWhy} onChange={e => setRevokeWhy(e.target.value)} />
                    <button className="qh-btn qh-btn-ghost qh-btn-sm" onClick={() => { setRevokeId(null); setRevokeWhy(''); }}>Keep access</button>
                    <button className="qh-btn qh-btn-danger qh-btn-sm" onClick={() => { const reason = revokeWhy.trim(); setRevokeId(null); setRevokeWhy(''); st.revokeGrant(g.id, actor, reason ? { reason } : undefined); }}>Revoke access</button>
                  </div>
                </td></tr>}
                {extendId === g.id && canExtend && <tr className="qh-editrow"><td colSpan={6}><ExtendForm g={g} st={st} people={st.people} onDone={() => setExtendId(null)} /></td></tr>}
                </React.Fragment>
              );
            }
            return (
              <>
              <QhTableNote t={grantT} shown={rows.length} total={base.length} noun="grants" />
              <div className="qh-tablewrap">
              <table className="qh-atable qh-acttable">
                <QhTableHead t={grantT} rows={base} />
                <tbody>
                  {grouped.map(([k, list]) => <React.Fragment key={k || 'all'}>{k && <tr className="qh-grouphead"><td colSpan={6}>{k}<span className="qh-grouphead-n">{list.length}</span></td></tr>}{list.map(renderRow)}</React.Fragment>)}
                  {base.length === 0 && <tr><td colSpan={6} className="qh-conn-empty">No grants match your filter.</td></tr>}
                  {base.length > 0 && rows.length === 0 && <QhTableNoMatch t={grantT} colSpan={6} />}
                </tbody>
              </table>
              </div>
              </>
            );
          })()}
        </>
      )}
    </div>
  );
}

// ---------- Auto-approve ----------
// `databaseId` NULL means every database on the connection; the server
// normalises '*' / '' / 'all' / 'any' to NULL (CODE brief 2026-08-20 §3). One
// rule, read by both the form and the table, so a row cannot describe a scope
// the form would never produce.
const autoAllDbs = (id) => !id || ['*', 'all', 'any'].indexOf(String(id).toLowerCase()) >= 0;
// A row with no connection is FLEET-WIDE: it waives the wait wherever the
// subject can already query, now and later — never "all databases" of nothing.
const AUTO_EVERYWHERE = 'every server they can reach';
function autoScopeLabel(a) {
  if (!a.connectionId) return AUTO_EVERYWHERE;
  return a.connectionId + ' · ' + (autoAllDbs(a.databaseId) ? 'all databases' : a.databaseId);
}
// A rule is 'ended', 'paused' or 'on' (2026-10-23). Ended wins: the server
// filters ended rules out of its list, so this branch is a rule that ended
// while the page was open, and a switch on it changes nothing. `enabled`
// absent is on, which is what a server older than migration 146 means.
function autoRuleState(a) {
  if (qhEndState(a.expiresAt).state === 'ended') return 'ended';
  return a.enabled === false ? 'paused' : 'on';
}
// The run count as the API gives it (`runCount`: the queries the rule approved).
// No field, no words: an absent count is not zero.
function autoRunsSay(a) {
  const n = a.runCount;
  if (typeof n !== 'number' || !isFinite(n) || n < 0) return '';
  return n === 0 ? 'Never ran' : n === 1 ? 'Ran once' : 'Ran ' + n + ' times';
}
// What a pause or a resume changes, said before it runs.
function autoToggleSay(a, on) {
  const who = qhPersonName(a.userName || a.user);
  const where = autoScopeLabel(a);
  if (!on) return 'Pause this auto-approve rule? A DBA then reviews the queries of ' + who + ' on ' + where + '. QueryHub keeps the rule, its reason and its run count. QueryHub does not revoke the rule. You can resume it here.';
  return 'Resume this auto-approve rule? The queries of ' + who + ' on ' + where + ' then run without a DBA again, up to ' + a.tier + (a.expiresAt ? ', until ' + qhFmt(a.expiresAt) : ', with no end date') + '.';
}
function autoRevokeSay(a) {
  return 'Revoke this auto-approve rule? A DBA then reviews the ' + a.tier + ' queries of ' + qhPersonName(a.userName || a.user) + ' on ' + autoScopeLabel(a) + '. You cannot undo this. To stop the rule for a short time, use Pause.';
}
function AutoForm({ init, actor, st, onDone }) {
  // An edit writes a NEW rule, and a rule needs an end, at most `maxDays` from
  // now (2026-10-24). A good end can be kept. A rule with no end, or one past
  // the limit, starts on the default and must be given an end to be saved.
  const maxDays = autoMaxOf(st);
  const [f, setF] = useAcc(() => ({ ...init, ...autoEndInit(init.expiresAt, maxDays) }));
  const conns = st.connections || [];
  const editing = !!f.id;
  const conn = conns.find(c => c.id === f.connectionId);
  // '*' in a text field was never a wildcard to the matcher — it compares a
  // non-NULL scope for equality, so the grant matched nothing and the request
  // fell through to manual review with an active grant sitting in the table.
  // "All databases" is an option here now, and NULL is what it sends.
  const allDbs = autoAllDbs(f.databaseId);
  const endWhy = autoEndWhy(f, maxDays);
  const tierWhy = f.tier === 'DDL' ? AUTO_TIER_SAY : null;
  const why = !f.user.trim() ? 'Pick a person.' : tierWhy || endWhy;
  const keepable = endKeepable(f.expiresAt, maxDays);
  const save = () => {
    if (why) return;
    const expiresAt = f.ttl === 'keep' ? f.expiresAt : expIso(f, null, maxDays);
    // No per-grant row cap: caps live in the row-limit overrides, keyed to a
    // PERSON, because how much someone can pull is a property of them and their
    // machine rather than of one authorization row. `maxRows` came out of this
    // form and table on 2026-08-16 (CODE brief 2026-08-15 (c)) — the API had
    // returned a hardcoded null since it was written, so the field was a
    // control that looked available and was not.
    const payload = { user: f.user.trim(), tier: f.tier, connectionId: f.connectionId, databaseId: allDbs ? null : f.databaseId, expiresAt };
    if (editing) st.updateAutoGrant({ ...payload, id: f.id }, actor); else st.addAutoGrant(payload, actor);
    onDone();
  };
  return (
    <div className="qh-addrow">
      {/* The same picker the Grants form uses, and for the same reason: the
          field takes a PRINCIPAL, and typing one from memory is how a grant
          ends up written against an id that cannot sign in. Search by name or
          by Slack id; a pasted id still works and is checked against the
          directory before it is saved.
          It also stops the placeholder lying — auto-approve has no team
          column (`auto_approve_grants.slack_user_id`), so "user or team" named
          a subject the server would refuse. */}
      <PersonPick people={st.people} value={f.user}
                  onChange={v => setF({ ...f, user: v })}
                  resolve={st.resolvePerson} autoFocus={!editing} />
      <TierSelect value={f.tier} tiers={['RO', 'RW']} onChange={v => setF({ ...f, tier: v })} />
      <select className="qh-select" value={f.connectionId} onChange={e => setF({ ...f, connectionId: e.target.value, databaseId: null })}>{conns.map(c => <option key={c.id} value={c.id}>{connLabel(c)}</option>)}</select>
      <select className="qh-select" value={allDbs ? '' : f.databaseId} onChange={e => setF({ ...f, databaseId: e.target.value || null })}>
        <option value="">All databases</option>
        {(conn ? conn.databases : []).map(d => <option key={d.id} value={d.id}>{d.name}</option>)}
      </select>
      <ExpiryPick f={f} onChange={p => setF({ ...f, ...p })} required maxDays={maxDays}
                  keepLabel={editing && keepable ? 'Keep (' + expiryLabel(f.expiresAt).text + ')' : null} />
      <span title={why || undefined}><button className="qh-btn qh-btn-primary qh-btn-sm" onClick={save} disabled={!!why}>{editing ? 'Save' : 'Add'}</button></span>
      {editing && <button className="qh-btn qh-btn-ghost qh-btn-sm" onClick={onDone}>Cancel</button>}
      {editing && !init.expiresAt && <div className="qh-exp-note">This rule has no end. Pick one to save.</div>}
      {editing && init.expiresAt && !keepable && <div className="qh-exp-note">This rule ends later than the limit of {maxDays} days. Pick an end within it to save.</div>}
      {tierWhy && <div className="qh-exp-note">{tierWhy} Pick RO or RW to save.</div>}
    </div>
  );
}

// One auto-approve window request, with its decision (2026-12-07: the detail
// of an Auto-approve row in Requests and approvals; it was a card on
// Auto-approve before). The window label is `windowLabel` ("8h", "7 days"),
// never `days`: an ask made in Slack has `days: null`, and the card printed
// "for null days" (CODE 2026-09-23 §4). `onDecided(id)` hides the row now.
function QhWindowRequestCard({ r, st, onDecided }) {
  const win = qhInboxWindowLabel(r);
  const decide = (ok) => { st.decideAutoRequest(r.id, ok); onDecided && onDecided(r.id); };
  return (
    <div className="qh-autoreq">
      <div className="qh-autoreq-main">
        <div className="qh-autoreq-say"><b>{qhPersonName(r.requesterName || r.requester)}</b> requests auto-approve on <span className="qh-mono">{r.connectionId} · {r.databaseId || 'all databases'}</span> <TierBadge tier={r.tier} sm />{win && <> for <b>{win}</b></>}</div>
        <div className="qh-autoreq-why">“{r.reason}”</div>
        <div className="qh-autoreq-when">{r.requester} · asked {qhAgo(r.requestedAt)} · the window starts when you grant it</div>
      </div>
      <div className="qh-autoreq-acts">
        <button className="qh-btn qh-btn-primary qh-btn-sm" onClick={() => decide(true)}>{win ? 'Grant for ' + win : 'Grant'}</button>
        <button className="qh-btn qh-btn-ghost qh-btn-sm" onClick={() => decide(false)}>Decline</button>
      </div>
    </div>
  );
}

function AutoView({ st, user }) {
  const actor = 'dba.' + user.name.split(' ')[0].toLowerCase();
  const [adding, setAdding] = useAcc(null);   // null | '' (pick a subject) | a subject key (locked)
  const [editId, setEditId] = useAcc(null);
  const [q, setQ] = useAcc('');
  // By subject is the DEFAULT (design 2026-09-22 §4a): the subject is the unit
  // an operator thinks in, and a flat table made one person's exemptions read
  // as unrelated rows. The flat table stays one click away for scanning.
  const [view, setView] = useAcc('subject');
  const reqs = st.autoRequests || [];

  const rows = st.autoGrants.filter(a => {
    const t = q.trim().toLowerCase(); if (!t) return true;
    // The resolved name is searchable too — it is what the column shows, and a
    // filter reading only the handle finds nothing for a typed first name.
    return (a.user + ' ' + (a.userName || '') + ' ' + a.connectionId + ' ' + (a.databaseId || '') + ' ' + a.tier).toLowerCase().includes(t);
  });
  const subjects = autoSubjects(rows, st.people);
  const autoT = useQhTable(qhAccAutoCols());   // the standard table (2026-12-02)
  const flatRows = autoT.apply(rows);
  const [busyId, setBusyId] = useAcc(null);
  const [rowErr, setRowErr] = useAcc(null);
  const [askId, setAskId] = useAcc(null);   // the rule whose pause/resume confirm is open
  const [revokeId, setRevokeId] = useAcc(null);   // the rule whose revoke confirm is open

  // Pause and resume (PATCH /admin/auto-grants/{id}, 2026-10-23). A paused rule
  // approves nothing and stays on this list with its reason and run count. An
  // ended rule gets no switch: the server answers 409 for it. Edit is off on a
  // paused rule, because an edit writes a NEW rule, and a new rule is on.
  const toggle = (a) => { setAskId(x => (x === a.id ? null : a.id)); setRevokeId(null); setRowErr(null); };
  // Revoke asks first (2026-11-19), like every other destructive admin action.
  const askRevoke = (a) => { setRevokeId(x => (x === a.id ? null : a.id)); setAskId(null); setRowErr(null); };
  const doToggle = (a) => {
    const on = a.enabled === false;
    setAskId(null);
    setBusyId(a.id); setRowErr(null);
    st.setAutoGrantEnabled(a.id, on)
      .then(() => setBusyId(null))
      .catch(e => { setBusyId(null); setRowErr({ id: a.id, msg: e && e.code === 'rule_ended' ? 'This rule ended. QueryHub cannot pause or resume it. Create a new rule instead.' : ((e && e.message) || 'QueryHub could not change the rule.') }); });
  };
  const actions = (a) => {
    const st8 = autoRuleState(a);
    return (
      <div className="qh-rowacts">
        {st8 !== 'ended' && <button className="qh-rowbtn" disabled={busyId === a.id} onClick={() => toggle(a)}>{st8 === 'paused' ? 'Resume' : 'Pause'}</button>}
        <span title={st8 === 'paused' ? 'Resume the rule first. An edit writes a new rule, and a new rule is on.' : undefined}><button className="qh-rowbtn" disabled={st8 === 'paused'} onClick={() => { setEditId(a.id); setAdding(null); }}><AIcon.edit />Edit</button></span>
        <button className="qh-revoke" onClick={() => askRevoke(a)}>Revoke</button>
      </div>
    );
  };
  const errFor = (a) => (
    <>
      {askId === a.id && (() => { const resume = a.enabled === false; return (
        <InlineConfirm say={autoToggleSay(a, resume)} cancelLabel={resume ? 'Keep paused' : 'Keep running'} confirmLabel={resume ? 'Resume rule' : 'Pause rule'}
          busy={busyId === a.id} onCancel={() => setAskId(null)} onConfirm={() => doToggle(a)} />); })()}
      {revokeId === a.id && <InlineConfirm say={autoRevokeSay(a)} cancelLabel="Keep rule" confirmLabel="Revoke rule" danger
          onCancel={() => setRevokeId(null)} onConfirm={() => { setRevokeId(null); st.revokeAutoGrant(a.id, actor); }} />}
      {rowErr && rowErr.id === a.id ? <div className="qh-roleform-err qh-autosub-err">{rowErr.msg}</div> : null}
    </>
  );

  return (
    <div className="qh-apad">
      <div className="qh-aview-head">
        <div><div className="qh-aview-title">Auto-approve</div><div className="qh-aview-sub">A person's or a team's queries run without a DBA until the rule ends. A rule covers one database, up to one tier, and never schema changes.</div></div>
        <button className="qh-btn qh-btn-primary qh-btn-sm" onClick={() => { setAdding(a => a === '' ? null : ''); setEditId(null); }}><AIcon.plus />New exemption</button>
      </div>

      {/* Window requests are decided in Requests and approvals (2026-12-07). */}
      <QhInboxLink n={reqs.length} one="auto-approve request" kind="window" />

      {adding === '' && <AutoBulkForm st={st} actor={actor} onDone={() => setAdding(null)} />}
      <div className="qh-conn-controls">
        <AccSearch q={q} setQ={setQ} placeholder="Filter by person, team, server…" />
        <AccGroupBy label="Show" group={view} setGroup={setView} options={[['subject', 'By person or team'], ['flat', 'All rows']]} />
      </div>

      {view === 'subject' ? (
        <div className="qh-autosubs">
          {subjects.map(s => (
            <div key={s.key} className="qh-autosub">
              <div className="qh-autosub-head">
                <span className={'qh-peravatar' + (s.team ? ' is-team' : '')}>{s.initials}</span>
                <div className="qh-autosub-who"><div className="qh-autosub-name">{s.name}{s.team && <span className="qh-subj-type team">team</span>}</div>
                  {!s.team && s.key !== s.name && <div className="qh-autosub-h">{s.key}</div>}</div>
                <div className="qh-autosub-sum">Auto-approved on {s.rows.length} target{s.rows.length === 1 ? '' : 's'}{s.open ? <> · <span className="qh-expiry is-soon">{s.open} with no end date</span></> : null}{s.paused ? <> · {s.paused} paused</> : null}</div>
              </div>
              <div className="qh-autosub-rows">
                {s.rows.map(a => editId === a.id
                  ? <div key={a.id} className="qh-autosub-edit"><AutoForm init={{ ...a, ttl: 'keep' }} actor={actor} st={st} onDone={() => setEditId(null)} /></div>
                  : (
                    <div key={a.id} className={'qh-autosub-row is-' + autoRuleState(a)}>
                      <span className="qh-autosub-t">{a.connectionId
                        ? <>{a.connectionId}<span className="qh-autosub-db">{autoAllDbs(a.databaseId) ? 'all databases' : a.databaseId}</span></>
                        : <span className="qh-autosub-db">{AUTO_EVERYWHERE}</span>}
                        {autoRuleState(a) === 'paused' && <span className="qh-pausedchip">Paused</span>}</span>
                      <TierBadge tier={a.tier} sm />
                      <EndChip iso={a.expiresAt} />
                      <span className="qh-autosub-runs">{autoRunsSay(a)}</span>
                      <span className="qh-autosub-by">by {qhPersonName(a.createdByName || a.createdBy) || '—'}</span>
                      {actions(a)}
                      {errFor(a)}
                    </div>))}
              </div>
              {/* A team can hold auto-approve too (CODE 2026-09-23 §4), so its card gets the same Add. */}
              {adding === s.key
                ? <AutoBulkForm st={st} actor={actor} lockType={s.team ? 'team' : 'user'} lockUser={s.team ? s.name : s.key} lockName={s.name} existing={s.rows} onDone={() => setAdding(null)} />
                : <button className="qh-linkbtn qh-autosub-add" onClick={() => { setAdding(s.key); setEditId(null); }}><AIcon.plus />Add targets for {s.name}</button>}
            </div>
          ))}
          {subjects.length === 0 && <div className="qh-conn-empty">{q.trim() ? 'No exemption matches your filter.' : 'Nobody is auto-approved. A DBA reviews every query.'}</div>}
        </div>
      ) : (
      <>
      <QhTableNote t={autoT} shown={flatRows.length} total={rows.length} noun="exemptions" />
      <div className="qh-tablewrap">
      <table className="qh-atable qh-acttable">
        <QhTableHead t={autoT} rows={rows} />
        <tbody>
          {flatRows.map(a => {
            if (editId === a.id) return <tr key={a.id} className="qh-editrow"><td colSpan={7}><AutoForm init={{ ...a, ttl: 'keep' }} actor={actor} st={st} onDone={() => setEditId(null)} /></td></tr>;
            const rs = autoRuleState(a);
            return (
              <tr key={a.id} className={'is-' + rs}>
                <td><b>{qhPersonName(a.userName || a.user)}</b>{rs === 'paused' && <span className="qh-pausedchip">Paused</span>}{a.userName && a.userName !== a.user && <div className="qh-muted qh-mono" style={{ fontSize: 11.5 }}>{a.user}</div>}</td>
                <td className="qh-mono">{!a.connectionId ? <span className="qh-muted">{AUTO_EVERYWHERE}</span>
                  : <>{a.connectionId}{autoAllDbs(a.databaseId) ? <span className="qh-muted"> · all databases</span> : '/' + a.databaseId}</>}</td>
                <td><TierBadge tier={a.tier} sm /></td>
                <td><EndChip iso={a.expiresAt} /></td>
                <td className="qh-autosub-runs">{autoRunsSay(a)}</td>
                <td className="qh-muted">{qhPersonName(a.createdByName || a.createdBy) || '—'}</td>
                <td className="qh-tright">{actions(a)}{errFor(a)}</td>
              </tr>
            );
          })}
          {rows.length === 0 && <tr><td colSpan={7} className="qh-conn-empty">No auto-approve grants match your filter.</td></tr>}
          {rows.length > 0 && flatRows.length === 0 && <QhTableNoMatch t={autoT} colSpan={7} />}
        </tbody>
      </table>
      </div>
      </>
      )}
    </div>
  );
}

// One card per subject. A team row arrives as `<name> (team)` with no userName
// (a team is in neither people table), so the suffix is the only thing that
// says which kind of subject it is — read here, once, for the card.
function autoSubjects(rows, people) {
  const m = new Map();
  rows.forEach(a => {
    // The server says `subjectType: 'team'` and sends the team's plain name;
    // the prototype mock suffixes it instead. Either marks a team.
    const team = a.subjectType === 'team' || / \(team\)$/.test(a.user || '');
    if (!m.has(a.user)) {
      const p = (people || []).find(x => x.handle === a.user || x.id === a.user);
      const name = team ? a.user.replace(/ \(team\)$/, '') : qhPersonName(a.userName || (p && p.name) || a.user);
      m.set(a.user, { key: a.user, team, name, initials: team ? name.slice(0, 2).toUpperCase() : ((p && p.initials) || name.slice(0, 1).toUpperCase()), rows: [] });
    }
    m.get(a.user).rows.push(a);
  });
  return [...m.values()].map(s => ({ ...s, open: s.rows.filter(a => !a.expiresAt).length, paused: s.rows.filter(a => autoRuleState(a) === 'paused').length }))
    .sort((a, b) => (a.team === b.team ? (a.name < b.name ? -1 : 1) : a.team ? 1 : -1));
}

// ---------- One subject, many targets, one Save (§4b) ----------
// The subject is picked ONCE — a person or a team, since the write path takes
// both (CODE 2026-09-23 §4) — then as many targets as they need, with ONE tier
// and ONE window for all of them: POST /admin/auto-grants/bulk takes one of each
// and is all or nothing, so the form asks exactly the question the endpoint
// answers. DDL is not offered: schema changes are always reviewed, and a tier
// the server refuses is a control that lies. Duplicates, and targets the
// subject already holds, are marked before Save; whatever the server still
// refuses comes back on its own row, and nothing is written.
//
// The form offers only what the subject can already QUERY (PLA-1182). A waiver
// is not a grant — it skips review, it gives no access — so one written where
// they hold nothing decides nothing, and arrives pre-authorised the day they
// are granted that server. The connections, the databases and the tier ceiling
// all come from the subject's effective access, the answer the Effective access
// screen draws; the server refuses anything else, by name.
function autoHigher(a, b) { return !a ? b : !b ? a : (AUTO_TIER_RANK[b] > AUTO_TIER_RANK[a] ? b : a); }
function autoLower(a, b) { return !a ? b : !b ? a : (AUTO_TIER_RANK[b] < AUTO_TIER_RANK[a] ? b : a); }
// { [connectionId]: { top: 'RW', all: bool, dbs: { [database]: 'RO' } } }, from
// GET /admin/people/:id/effective-access or /admin/teams/:id/effective-access.
// A row with `perDatabase` is read from it — a team's names null for "every
// database"; a row without one gives its tier for `databases` / `allDatabases`.
// An admin reaches every connection as DDL, with no per-database rows.
function qhAutoReach(eff) {
  const out = {};
  ((eff && eff.access) || []).forEach(a => {
    if (!a || !a.connectionId) return;
    const tier = String(a.tier || '').toUpperCase() || null;
    const e = out[a.connectionId] || (out[a.connectionId] = { top: null, all: false, dbs: {} });
    e.top = autoHigher(e.top, tier);
    if (a.allDatabases) e.all = true;
    const per = a.perDatabase || [];
    if (per.length) per.forEach(p => {
      if (p.database == null) { e.all = true; return; }
      e.dbs[p.database] = autoHigher(e.dbs[p.database], String(p.tier || tier || '').toUpperCase() || null);
    });
    else (a.databases || []).forEach(d => { e.dbs[d] = autoHigher(e.dbs[d], tier); });
  });
  return out;
}
// The waiver the subject already holds on a form row: the same connection,
// the same database (or "All databases") AND the same tier. The server
// refuses only that: an RO waiver on a scope does not stop an RW waiver there.
function qhAutoHeldWaiver(held, r, tier) {
  return (held || []).find(a => a.connectionId === r.connectionId && (a.databaseId || '*') === (r.databaseId || '*')
    && String(a.tier || 'RO').toUpperCase() === String(tier || 'RO').toUpperCase()) || null;
}
function AutoBulkForm({ st, actor, lockType, lockUser, lockName, existing, onDone }) {
  const conns = (st.connections || []).filter(c => c.enabled !== false);
  const teams = st.teams || [];
  const blankRow = (c) => ({ k: Math.random().toString(36).slice(2), connectionId: (c || {}).id || '', databaseId: null });
  const [type, setType] = useAcc(lockType || 'user');
  const [who, setWho] = useAcc(lockUser || '');
  const [rows, setRows] = useAcc([]);
  const [tier, setTier] = useAcc('RO');
  // The end is required, and stops at the limit (2026-10-24). It starts on 30
  // days, or on the limit when that is shorter.
  const maxDays = autoMaxOf(st);
  const [end, setEnd] = useAcc(() => ({ ttl: endDefault(maxDays), expDate: '' }));
  const [reason, setReason] = useAcc('');
  const [busy, setBusy] = useAcc(false);
  const [err, setErr] = useAcc(null);
  const [refused, setRefused] = useAcc({});   // row key -> the server's reason
  const [reach, setReach] = useAcc(null);     // null until the subject's reach has loaded
  const [reachErr, setReachErr] = useAcc(null);
  const [reachTry, setReachTry] = useAcc(0);
  const subj = who.trim();
  const teamRow = type === 'team' ? teams.find(t => t.name === subj) : null;
  React.useEffect(() => {
    setReach(null); setReachErr(null); setRows([]); setRefused({});
    if (!subj) return undefined;
    if (type === 'team' && !teamRow) { setReachErr('There is no team named ' + subj + ' in the list.'); return undefined; }
    let live = true;
    Promise.resolve(type === 'team' ? st.teamEffectiveAccess(teamRow.id) : st.effectiveAccess(subj))
      .then(eff => {
        if (!live) return;
        const m = qhAutoReach(eff);
        const first = conns.find(c => m[c.id]);
        setReach(m); setRows(first ? [blankRow(first)] : []);
      })
      .catch(e => { if (live) setReachErr((e && e.message) || 'Could not load what they can reach.'); });
    return () => { live = false; };
  }, [type, subj, reachTry]);
  const reachable = reach ? conns.filter(c => reach[c.id]) : [];
  // The databases a row may name: every one when they reach the whole
  // connection, otherwise only the ones they hold.
  const dbsFor = (c) => {
    const e = c && reach && reach[c.id];
    if (!e) return [];
    if (e.all) return c.databases || [];
    return Object.keys(e.dbs).sort().map(n => (c.databases || []).find(d => d.id === n || d.name === n) || { id: n, name: n });
  };
  // The tier they hold where a row points — the database's own, or the
  // connection's highest for "All databases" (the server's rule too). ONE tier
  // is written for every row, so the offer is capped by the lowest of them.
  const capOf = (r) => {
    const e = reach && reach[r.connectionId];
    if (!e) return null;
    return r.databaseId ? (e.dbs[r.databaseId] || (e.all ? e.top : null)) : e.top;
  };
  const cap = rows.reduce((c, r) => autoLower(c, capOf(r) || 'RO'), null) || 'RO';
  const tiers = ['RO', 'RW'].filter(t => AUTO_TIER_RANK[t] <= AUTO_TIER_RANK[cap]);
  const useTier = tiers.indexOf(tier) >= 0 ? tier : tiers[tiers.length - 1];
  const set = (k, patch) => {
    setRows(rs => rs.map(r => r.k === k ? { ...r, ...patch } : r)); setErr(null);
    setRefused(x => { if (!x[k]) return x; const n = { ...x }; delete n[k]; return n; });
  };
  // The server sends a team's rows as its plain name with `subjectType:
  // 'team'`; the prototype mock stores `<name> (team)`. Either is this team.
  const held = existing || (st.autoGrants || []).filter(a => type === 'team'
    ? (a.user === subj + ' (team)' || (a.subjectType === 'team' && a.user === subj))
    : (a.user === subj && a.subjectType !== 'team'));
  const keyOf = (r) => r.connectionId + '/' + (r.databaseId || '*');
  const dupeIn = (r, i) => rows.findIndex(x => keyOf(x) === keyOf(r)) !== i;
  const heldBy = (r) => qhAutoHeldWaiver(held, r, useTier);
  const endWhy = autoEndWhy(end, maxDays);
  const bad = !subj || !reach || !rows.length || rows.some((r, i) => dupeIn(r, i) || heldBy(r)) || !!endWhy || busy;
  const endIso = endWhy ? null : expIso(end, null, maxDays);
  const whoName = lockName || (type === 'team' ? who : qhPersonName(((st.people || []).find(p => p.handle === who || p.id === who) || {}).name || who));
  const pickType = (v) => { setType(v); setWho(''); setErr(null); setRefused({}); };
  const save = () => {
    if (bad) return;
    setBusy(true); setErr(null); setRefused({});
    st.addAutoGrants({ subjectType: type, subject: subj, targets: rows, tier: useTier, reason: reason.trim() || null,
      expiresAt: expIso(end, null, maxDays) })
      .then(() => { setBusy(false); onDone(); })
      .catch(e => {
        const list = (e && e.refused) || [], m = {};
        // The server names a refused target by label and sends the connection
        // and database it came from beside it; the mock sends them as `target`.
        list.forEach(x => { const t = (x.target && typeof x.target === 'object') ? x.target : x;
          const r = rows.find(y => y.connectionId === t.connectionId && (y.databaseId || null) === (t.databaseId || null));
          if (r && !m[r.k]) m[r.k] = x.reason; });
        setRefused(m); setBusy(false);
        setErr(list.length
          ? 'QueryHub created nothing. The server refused ' + list.length + ' of ' + rows.length + ' target' + (rows.length === 1 ? '' : 's') + '. Correct or remove ' + (list.length === 1 ? 'it' : 'them') + ', then save again.'
          : ((e && e.message) || 'QueryHub created nothing.'));
      });
  };
  const does = useTier === 'RO' ? 'reads' : 'reads and writes';
  return (
    <div className="qh-autobulk">
      {!lockUser && (
        <div className="qh-autobulk-who">
          <span className="qh-rolefield-l">Who</span>
          <div className="qh-seg qh-seg-sm">
            <button className={'qh-seg-opt' + (type === 'user' ? ' is-active' : '')} onClick={() => pickType('user')}>Person</button>
            <button className={'qh-seg-opt' + (type === 'team' ? ' is-active' : '')} onClick={() => pickType('team')}>Team</button>
          </div>
          {type === 'user'
            ? <PersonPick people={st.people} value={who} onChange={v => { setWho(v); setErr(null); }} resolve={st.resolvePerson} autoFocus />
            : <select className="qh-select" value={who} onChange={e => { setWho(e.target.value); setErr(null); }}>
                <option value="">Pick a team…</option>
                {teams.map(t => <option key={t.id} value={t.name}>{t.name} · {t.members.length} member{t.members.length === 1 ? '' : 's'}</option>)}
              </select>}
        </div>
      )}
      {held.length > 0 && who && <div className="qh-autobulk-held">Already auto-approved on {held.map(autoScopeLabel).join(', ')}.</div>}
      <div className="qh-autobulk-rows">
        {!subj ? <div className="qh-autobulk-held">Pick the person or team first. The connections they can already query appear here.</div>
          : reachErr ? <div className="qh-roleform-err">{reachErr} <button className="qh-linkbtn" onClick={() => setReachTry(n => n + 1)}>Try again</button></div>
          : !reach ? <div className="qh-autobulk-held">Loading what {whoName} can query…</div>
          : !reachable.length ? <div className="qh-autobulk-held">{whoName} cannot query any connection yet. Auto-approve only skips review where access already exists, so grant access first.</div>
          : <>
            <div className="qh-autobulk-hd"><span>Connection</span><span>Database</span><span></span></div>
            {rows.map((r, i) => {
              const conn = reachable.find(c => c.id === r.connectionId);
              const flag = dupeIn(r, i) ? 'Listed twice' : heldBy(r) ? 'Already exempt here — edit that row instead' : (refused[r.k] || null);
              return (
                <div key={r.k} className={'qh-autobulk-row' + (flag ? ' is-bad' : '')}>
                  <select className="qh-select" value={r.connectionId} onChange={e => set(r.k, { connectionId: e.target.value, databaseId: null })}>{reachable.map(c => <option key={c.id} value={c.id}>{connLabel(c)}</option>)}</select>
                  <select className="qh-select" value={r.databaseId || ''} onChange={e => set(r.k, { databaseId: e.target.value || null })}>
                    <option value="">All databases</option>
                    {dbsFor(conn).map(d => <option key={d.id} value={d.id}>{d.name}</option>)}
                  </select>
                  <button className="qh-bulk-chipx" style={rows.length === 1 ? { visibility: 'hidden' } : undefined} disabled={rows.length === 1} onClick={() => setRows(rs => rs.filter(x => x.k !== r.k))} aria-label="Remove this target"><AIcon.x /></button>
                  {flag && <div className="qh-autobulk-flag">{flag}</div>}
                </div>
              );
            })}
            <button className="qh-linkbtn" onClick={() => setRows(rs => rs.concat([blankRow(reachable[0])]))}><AIcon.plus />Another target</button>
          </>}
      </div>
      <div className="qh-autobulk-opts">
        <div className="qh-autobulk-opt"><span className="qh-rolefield-l">Up to</span>
          <div className="qh-seg qh-seg-sm">{tiers.map(t => <button key={t} className={'qh-seg-opt' + (useTier === t ? ' is-active' : '')} onClick={() => { setTier(t); setErr(null); }}>{t}</button>)}</div></div>
        <div className="qh-autobulk-opt"><span className="qh-rolefield-l">For</span>
          <ExpiryPick f={end} required maxDays={maxDays} onChange={p => { setEnd(x => ({ ...x, ...p })); setErr(null); }} /></div>
        <span className="qh-autobulk-note">One tier and one window for every target here.{reach && rows.length && cap === 'RO' ? ' Only RO: on at least one of these they can only read.' : ''}</span>
      </div>
      <input className="qh-input qh-input-sm qh-autobulk-why" placeholder="Why (optional, kept on every row)" value={reason} onChange={e => setReason(e.target.value)} />
      {err && <div className="qh-roleform-err">{err}</div>}
      <div className="qh-autobulk-foot">
        <span className="qh-autobulk-say">{!who
          ? 'Pick the person or team first — then as many targets as they need.'
          : <>{type === 'team' ? <>Every member of <b>{whoName}</b>: their</> : <><b>{whoName}</b>'s</>} {does} on {rows.length} target{rows.length === 1 ? '' : 's'} will run without a DBA{endIso ? <> until <b>{qhFmt(endIso)}</b></> : null}.</>}</span>
        <button className="qh-btn qh-btn-ghost qh-btn-sm" onClick={onDone} disabled={busy}>Cancel</button>
        <span title={endWhy || undefined}><button className="qh-btn qh-btn-primary qh-btn-sm" disabled={bad} onClick={save}>{busy ? 'Creating…' : 'Create ' + rows.length + ' exemption' + (rows.length === 1 ? '' : 's')}</button></span>
      </div>
    </div>
  );
}

// ---------- Admin scopes ----------
// An admin scope can end on a date (migration 147, 2026-10-23). The body
// carries `expiresAt` only when the form chose one: "Keep the current end"
// leaves it out, and the server then keeps a stored end that is still ahead.
// A super-admin has no end date. The server refuses one, so the form sends
// null for a super-admin and does not offer the picks.
// What an end does is read from the code, not assumed: after it the scope row
// decides nothing (migration 147), and an admin with an end date never passes
// the DBA level (access.is_dba needs no end), so the kill switch and the
// connection list stay closed to them for the whole time.
function scopeEndSay(f) {
  if (f.role === 'super') return 'A super-admin has no end date.';
  if (f.ttl === 'none') return 'No end date. The scope stays until someone removes it.';
  if (f.ttl === 'keep') return null;
  return 'After this date the scope stops. The admin can no longer approve requests through it. An admin with an end date cannot use the kill switch or the connection list.';
}
// The connection names in a scope's comma string. '*' and blanks are no name.
function scopeConnList(s) {
  return String(s || '').split(',').map(x => x.trim()).filter(x => x && x !== '*');
}
function ScopeForm({ init, actor, st, onDone }) {
  const [f, setF] = useAcc(() => ({ ...init, ttl: init.expiresAt ? 'keep' : 'none', expDate: '' }));
  const editing = !!f.id;
  const toggleTier = (t) => setF(s => ({ ...s, canApprove: s.canApprove.includes(t) ? s.canApprove.filter(x => x !== t) : [...s.canApprove, t] }));
  // The connections are chips (2026-10-24). The state keeps the comma string
  // of before, so the payload is the same: names, or ['*'] for every one.
  const picked = scopeConnList(f.connections);
  const allConns = (st && (st.connectionRows || st.connections)) || [];
  const takenByName = {};
  allConns.forEach(c => { if (picked.indexOf(c.name) >= 0) takenByName[c.id] = 'Already added'; });
  const setPicked = (list) => setF(s => ({ ...s, connections: list.length ? list.join(', ') : '*' }));
  // A DBA scope approves RO or RW, never DDL (2026-10-24, K7). DDL shows only when a
  // stored scope still has it, so the box can be unticked. A super-admin approves all.
  const isDba = f.role !== 'super';
  const tierList = isDba ? QH_TIERS.filter(t => t !== 'DDL' || f.canApprove.includes('DDL')) : QH_TIERS;
  const why = !f.admin.trim() ? 'Pick the admin first.'
    : (isDba && f.canApprove.includes('DDL')) ? 'An admin scope can approve RO or RW. Untick DDL, or make this person a super-admin.'
    : (isDba && !f.canApprove.length) ? 'Pick RO or RW.'
    : (isDba && expBad(f)) ? 'Pick a date from today on.' : null;
  const save = () => {
    if (why) return;
    const connections = picked.length ? picked : ['*'];
    const end = f.role === 'super' ? { expiresAt: null } : f.ttl === 'keep' ? {} : { expiresAt: expIso(f) };
    st.saveScope({ ...(editing ? { id: f.id } : {}), admin: f.admin.trim(), role: f.role, canApprove: f.canApprove, connections, ...end }, actor);
    onDone();
  };
  const say = scopeEndSay(f);
  return (
    <div className="qh-addrow wrap">
      <div className="qh-scopeform-who"><PersonPick people={st && st.people} value={f.admin} onChange={v => setF(s => ({ ...s, admin: v }))} resolve={st && st.resolvePerson} /></div>
      <div className="qh-seg qh-seg-sm">{['dba', 'super'].map(v => <button key={v} className={'qh-seg-opt' + (f.role === v ? ' is-active' : '')} onClick={() => setF({ ...f, role: v })}>{v === 'super' ? 'super-admin' : 'DBA'}</button>)}</div>
      <div className="qh-tierchecks">{tierList.map(t => <button key={t} className={'qh-tierchk' + (f.canApprove.includes(t) ? ' is-on' : '')} onClick={() => toggleTier(t)}><TierBadge tier={t} sm />{f.canApprove.includes(t) ? '✓' : ''}</button>)}</div>
      <div className="qh-scopeform-conns">
        <div className="qh-scopeform-chips">
          {picked.length === 0 && <span className="qh-scopeform-all">Every connection</span>}
          {picked.map(n => <span key={n} className="qh-scopeform-chip">{n}<button type="button" className="qh-scopeform-x" aria-label={'Remove ' + n} onClick={() => setPicked(picked.filter(x => x !== n))}>×</button></span>)}
        </div>
        <ConnPick conns={allConns} taken={takenByName} inputId="scope-conn"
          onPick={cid => { const c = allConns.find(x => x.id === cid); if (c && picked.indexOf(c.name) < 0) setPicked(picked.concat([c.name])); }} />
      </div>
      {f.role !== 'super' && <><span className="qh-rolefield-l">Ends</span>
        <EndPick f={f} onChange={p => setF(x => ({ ...x, ...p }))} none keep={!!init.expiresAt} label="Scope end date" /></>}
      <span title={why || undefined}><button className="qh-btn qh-btn-primary qh-btn-sm" disabled={!!why} onClick={save}>{editing ? 'Save' : 'Add'}</button></span>
      <button className="qh-btn qh-btn-ghost qh-btn-sm" onClick={onDone}>Cancel</button>
      {say && <div className="qh-exp-note">{say}</div>}
      {f.role !== 'super' && f.ttl === 'keep' && init.expiresAt && <div className="qh-exp-note">The scope keeps its end: {qhFmt(init.expiresAt)}.</div>}
    </div>
  );
}

const QH_SCOPE_FORM_OPEN = 'Save or cancel the open form first.';

function ScopesView({ st, user }) {
  const actor = 'dba.' + user.name.split(' ')[0].toLowerCase();
  const [adding, setAdding] = useAcc(false);
  const [editId, setEditId] = useAcc(null);
  const [q, setQ] = useAcc('');
  const [group, setGroup] = useAcc('none');
  const [removeId, setRemoveId] = useAcc(null);   // the scope whose remove confirm is open
  const blank = { admin: '', role: 'dba', canApprove: ['RO'], connections: '*' };
  // One form at a time: while a form is open, Edit and Add admin wait. A second
  // form used to replace the open one and drop what the admin typed in it.
  const formOpen = adding || editId != null;

  const rows = st.scopes.filter(s => {
    const t = q.trim().toLowerCase(); if (!t) return true;
    return (s.admin + ' ' + s.role + ' ' + s.canApprove.join(' ') + ' ' + s.connections.join(' ')).toLowerCase().includes(t);
  });
  const keyFn = group === 'role' ? (s => s.role === 'super' ? 'super-admin' : 'DBA')
    : group === 'connection' ? (s => s.connections.join(', ')) : null;
  // The standard table (2026-12-02): filter and sort the flat list, then group it.
  const scopeT = useQhTable(qhAccScopeCols());
  const shownRows = scopeT.apply(rows);
  const grouped = keyFn ? accGroup(shownRows, keyFn) : [['', shownRows]];

  const renderRow = (s) => {
    if (editId === s.id) return (
      <tr key={s.id} className="qh-editrow"><td colSpan={6}><ScopeForm init={{ id: s.id, admin: s.admin, role: s.role, canApprove: s.canApprove, connections: s.connections.join(', '), expiresAt: s.expiresAt || null }} actor={actor} st={st} onDone={() => setEditId(null)} /></td></tr>
    );
    return (
      <React.Fragment key={s.id}>
      <tr className={qhEndState(s.expiresAt).state === 'ended' ? 'is-ended' : undefined}>
        <td><b>{s.admin}</b></td>
        <td><span className={'qh-rolechip ' + s.role}>{s.role === 'super' ? 'super-admin' : 'DBA'}</span></td>
        <td><div className="qh-tierrow">{s.canApprove.map(t => <TierBadge key={t} tier={t} sm />)}</div></td>
        <td className="qh-mono">{s.connections.join(', ')}</td>
        <td><EndChip iso={s.expiresAt} none="Permanent" /></td>
        {/* A short grant from Slack has no Edit and no Remove: an edit would write a
            permanent admin row with no end, and the server refuses the removal. A
            scope with an end is `temp` too, and it has both (`editable`). */}
        <td className="qh-tright"><div className="qh-rowacts">{s.source === 'temp' && s.editable !== true ? <span className="qh-muted">Temporary. It ends by itself.</span> : <>{formOpen
          ? <span title={QH_SCOPE_FORM_OPEN}><button className="qh-rowbtn" disabled><AIcon.edit />Edit</button></span>
          : <button className="qh-rowbtn" onClick={() => setEditId(s.id)}><AIcon.edit />Edit</button>}{st.scopes.length > 1 && <button className="qh-revoke" onClick={() => setRemoveId(x => (x === s.id ? null : s.id))}>Remove</button>}</>}</div></td>
      </tr>
      {removeId === s.id && <tr className="qh-editrow qh-revokerow"><td colSpan={6}>
        <InlineConfirm say={'Remove the admin scope of ' + s.admin + '? ' + s.admin + ' then cannot approve queries on ' + s.connections.join(', ') + '. You cannot undo this.'}
          cancelLabel="Keep scope" confirmLabel="Remove scope" danger
          onCancel={() => setRemoveId(null)} onConfirm={() => { setRemoveId(null); st.removeScope(s.id, actor); }} />
      </td></tr>}
      </React.Fragment>
    );
  };

  return (
    <div className="qh-apad">
      <div className="qh-aview-head">
        <div><div className="qh-aview-title">Admin scopes</div><div className="qh-aview-sub">Who can approve what: which tiers, on which servers and databases.</div></div>
        {editId != null
          ? <span title={QH_SCOPE_FORM_OPEN}><button className="qh-btn qh-btn-primary qh-btn-sm" disabled><AIcon.plus />Add admin</button></span>
          : <button className="qh-btn qh-btn-primary qh-btn-sm" onClick={() => setAdding(a => !a)}><AIcon.plus />Add admin</button>}
      </div>
      {adding && <ScopeForm init={blank} actor={actor} st={st} onDone={() => setAdding(false)} />}
      <div className="qh-conn-controls">
        <AccSearch q={q} setQ={setQ} placeholder="Filter by admin, role, connection…" />
        <AccGroupBy group={group} setGroup={setGroup} options={[['none', 'None'], ['role', 'Role'], ['connection', 'Connection']]} />
      </div>
      <QhTableNote t={scopeT} shown={shownRows.length} total={rows.length} noun="admins" />
      <div className="qh-tablewrap">
      <table className="qh-atable qh-acttable">
        <QhTableHead t={scopeT} rows={rows} />
        <tbody>
          {grouped.map(([k, list]) => (
            <React.Fragment key={k || 'all'}>
              {k && <tr className="qh-grouphead"><td colSpan={6}>{k}<span className="qh-grouphead-n">{list.length}</span></td></tr>}
              {list.map(renderRow)}
            </React.Fragment>
          ))}
          {rows.length === 0 && <tr><td colSpan={6} className="qh-conn-empty">No admins match your filter.</td></tr>}
          {rows.length > 0 && shownRows.length === 0 && <QhTableNoMatch t={scopeT} colSpan={6} />}
        </tbody>
      </table>
      </div>
    </div>
  );
}

// ---------- Teams ----------
// The member editor (design 2026-09-22 §5): one box that scrolls on its own,
// the team's members first and stacked, everyone else below, and a type-ahead
// that matches name, handle and Slack id — the operator knows people by both.
// Enter adds the first "everyone else" match, so a known id is two keystrokes.
function MemberEditor({ people, members, setMembers }) {
  const [q, setQ] = useAcc('');
  const t = q.trim().toLowerCase();
  const match = (p) => !t || [p.name, p.handle, p.slackId, p.id].filter(Boolean).join(' ').toLowerCase().includes(t);
  const byH = (h) => people.find(p => p.handle === h) || { handle: h, name: h, initials: '?' };
  const inRows = members.map(byH).filter(match);
  const outRows = people.filter(p => members.indexOf(p.handle) < 0).filter(match);
  const row = (p, on) => (
    <div key={p.handle} className={'qh-mem-row' + (p.enabled === false ? ' is-off' : '')}>
      <span className="qh-mini-avatar">{p.initials || '?'}</span>
      <span className="qh-mem-n">{qhPersonName(p.name)}{p.enabled === false && <span className="qh-perkind is-off">disabled</span>}</span>
      <span className="qh-mem-h">{p.handle}{p.slackId ? ' · ' + p.slackId : ''}</span>
      {on
        ? <button type="button" className="qh-rowbtn" onClick={() => setMembers(members.filter(x => x !== p.handle))}>Remove</button>
        : <button type="button" className="qh-rowbtn is-add" onClick={() => { setMembers(members.concat([p.handle])); }}><AIcon.plus />Add</button>}
    </div>
  );
  return (
    <div className="qh-mem">
      <div className="qh-mem-top">
        <span className="qh-teamform-label">Members · {members.length}</span>
        <div className="qh-search sm qh-mem-search">
          <span className="qh-search-ic"><AIcon.search /></span>
          <input className="qh-search-in" placeholder="Name, handle or Slack id" value={q} onChange={e => setQ(e.target.value)}
            onKeyDown={e => { if (e.key === 'Enter' && outRows.length) { e.preventDefault(); setMembers(members.concat([outRows[0].handle])); setQ(''); } }} />
        </div>
      </div>
      <div className="qh-mem-box">
        <div className="qh-mem-glabel">In this team · {inRows.length}{t && inRows.length !== members.length ? ' of ' + members.length : ''}</div>
        {inRows.length ? inRows.map(p => row(p, true)) : <div className="qh-mem-none">{t ? 'No member matches.' : 'Nobody yet — add people from the list below.'}</div>}
        <div className="qh-mem-glabel is-rest">Everyone else · {outRows.length}</div>
        {outRows.length ? outRows.map(p => row(p, false)) : <div className="qh-mem-none">{t ? 'Nobody else matches.' : 'Everyone is already in this team.'}</div>}
      </div>
    </div>
  );
}

function TeamForm({ people, init, onSave, onCancel }) {
  const [name, setName] = useAcc(init.name || '');
  const [desc, setDesc] = useAcc(init.desc || '');
  const [members, setMembers] = useAcc(init.members || []);
  const submit = () => { if (!name.trim()) return; onSave({ id: init.id, name: name.trim(), desc: desc.trim(), members }); };
  return (
    <div className="qh-teamform">
      <div className="qh-teamform-top">
        <input className="qh-input qh-input-sm" style={{ width: 200 }} placeholder="Team name (e.g. data-eng)" value={name} onChange={e => setName(e.target.value)} />
        <input className="qh-input qh-input-sm qh-flex1" placeholder="Description (optional)" value={desc} onChange={e => setDesc(e.target.value)} />
      </div>
      <MemberEditor people={people} members={members} setMembers={setMembers} />
      <div className="qh-teamform-acts">
        <button className="qh-btn qh-btn-ghost qh-btn-sm" onClick={onCancel}>Cancel</button>
        <button className="qh-btn qh-btn-primary qh-btn-sm" onClick={submit}>{init.id ? 'Save team' : 'Create team'}</button>
      </div>
    </div>
  );
}

// ---------- Team <-> company-SSO groups (2026-11-20) ----------
// A team can list groups of the company SSO. When bot_config
// idp_group_sync_enabled is on, a sign-in adds the person to every team whose
// group they are in, and removes the members that the sync added once they
// leave the group. Manual members never change. The switch is a server
// setting: this screen shows its state and never offers to change it.

// The sync detail of one member, or null for a manual member. `members` stays a
// list of handles. The detail comes from `memberRows` [{ handle, source,
// idpGroup }] or from a member sent as an object. No `source` means manual, so
// an older server shows no chip.
function qhTeamMemberIdp(team, handle) {
  if (!team || !handle) return null;
  const rows = [].concat(Array.isArray(team.memberRows) ? team.memberRows : [],
    (team.members || []).filter(m => m && typeof m === 'object'));
  const r = rows.find(m => m && (m.handle === handle || m.slackId === handle || m.id === handle));
  return r && r.source === 'idp' ? { group: r.idpGroup ? String(r.idpGroup) : '' } : null;
}

function qhIdpChipTitle(group) {
  return 'Added by the company SSO group ' + (group || '(unknown)') + '. The next sign-in removes it if the person leaves the group.';
}

// The SSO provider ids that a team group can name: every login provider except
// Slack and local accounts. GET /auth/providers sends { providers: [{ id, kind }] }.
function qhIdpProviderIds(body) {
  return ((body && body.providers) || [])
    .filter(p => p && p.id && p.id !== 'slack' && p.id !== 'local' && p.kind !== 'password')
    .map(p => String(p.id));
}

// The list after one add, or null when the pair is empty, a duplicate, or the
// list is full (the server takes at most 50).
function qhIdpGroupAdd(groups, provider, group) {
  const p = String(provider || '').trim(), g = String(group || '').trim();
  if (!p || !g || g.length > 200) return null;
  const list = groups || [];
  if (list.length >= 50 || list.some(x => x.provider === p && x.group === g)) return null;
  return [...list, { provider: p, group: g }];
}

function TeamIdpGroups({ teamId }) {
  const [state, setState] = useAcc('loading');   // loading | ok | error
  const [enabled, setEnabled] = useAcc(false);
  const [groups, setGroups] = useAcc([]);
  const [providers, setProviders] = useAcc([]);
  const [prov, setProv] = useAcc('');
  const [grp, setGrp] = useAcc('');
  const [dirty, setDirty] = useAcc(false);
  const [busy, setBusy] = useAcc(false);
  const [err, setErr] = useAcc('');
  const [saved, setSaved] = useAcc(false);

  const take = (b) => {
    setEnabled(!!(b && b.enabled));
    setGroups(((b && b.groups) || []).map(g => ({ provider: g.provider, group: g.group })));
  };
  React.useEffect(() => {
    let live = true;
    const api = window.qhApi || {};
    Promise.resolve().then(() => api.adminTeamIdpGroups(teamId))
      .then(b => { if (live) { take(b); setState('ok'); } }, () => { if (live) setState('error'); });
    if (api.providers) {
      Promise.resolve().then(() => api.providers()).then(b => {
        if (!live) return;
        const ids = qhIdpProviderIds(b);
        setProviders(ids);
        if (ids.length) setProv(p => p || ids[0]);
      }, () => {});
    }
    return () => { live = false; };
  }, [teamId]);

  const add = () => {
    const next = qhIdpGroupAdd(groups, prov, grp);
    if (!next) return;
    setGroups(next); setGrp(''); setDirty(true); setSaved(false); setErr('');
  };
  const remove = (i) => { setGroups(gs => gs.filter((_, k) => k !== i)); setDirty(true); setSaved(false); setErr(''); };
  const save = () => {
    setBusy(true); setErr('');
    Promise.resolve().then(() => window.qhApi.adminSetTeamIdpGroups(teamId, groups))
      .then(b => { take(b); setDirty(false); setSaved(true); },
            e => setErr((e && e.message) || 'Could not save the IdP groups.'))
      .then(() => setBusy(false));
  };

  return (
    <div className="qh-idpg">
      <div className="qh-idpg-title">IdP groups</div>
      {state === 'loading' && <span className="qh-team-none">Loading…</span>}
      {state === 'error' && <span className="qh-team-err">Couldn't load this team's IdP groups. Nothing changed.</span>}
      {state === 'ok' && <>
        {!enabled && <div className="qh-idpg-off" role="note">Sync is off (<code>idp_group_sync_enabled</code>). Mappings are kept and used when it is turned on.</div>}
        <div className="qh-idpg-list">
          {groups.length === 0
            ? <span className="qh-team-none">No groups. Only manual members.</span>
            : groups.map((g, i) => (
              <span key={g.provider + '/' + g.group} className="qh-idpg-chip">
                <span className="qh-mono">{g.provider} / {g.group}</span>
                <button type="button" aria-label={'Remove ' + g.provider + ' / ' + g.group} title="Remove this group" onClick={() => remove(i)}><AIcon.x /></button>
              </span>))}
        </div>
        <div className="qh-idpg-add">
          {providers.length > 0
            ? <select className="qh-input qh-input-sm" aria-label="SSO provider" value={prov} onChange={e => setProv(e.target.value)}>
                {providers.map(id => <option key={id} value={id}>{id}</option>)}
              </select>
            : <input className="qh-input qh-input-sm" style={{ width: 130 }} aria-label="SSO provider" placeholder="Provider id" value={prov} onChange={e => setProv(e.target.value)} />}
          <input className="qh-input qh-input-sm qh-flex1" aria-label="Group name" placeholder="Group name, as the SSO sends it" maxLength={200}
            value={grp} onChange={e => setGrp(e.target.value)} onKeyDown={e => { if (e.key === 'Enter') { e.preventDefault(); add(); } }} />
          <button type="button" className="qh-btn qh-btn-ghost qh-btn-sm" onClick={add} disabled={!qhIdpGroupAdd(groups, prov, grp)}>Add</button>
          <button type="button" className="qh-btn qh-btn-primary qh-btn-sm" onClick={save} disabled={!dirty || busy}>{busy ? 'Saving…' : 'Save groups'}</button>
        </div>
        {err && <div className="qh-idpg-err" role="alert">{err}</div>}
        {saved && !dirty && <span className="qh-team-none">Saved.</span>}
      </>}
    </div>
  );
}

// ---------- People tab: role, status, no-team filter, shared addresses ----------
// Ported from the IdP app (qhRoles.ts and DuplicateAddresses.tsx, 2026-11-19).

// Lowest to highest. A person shows the highest role of their enabled rows.
const QH_PEOPLE_ROLE_RANK = ['developer', 'granter', 'scoped', 'limited', 'jr', 'dba', 'super'];

// The role word of one GET /admin/roles row.
// super = enabled admin over every team and target, any tier, no end date.
// dba = the same with a tier ceiling. jr = a dba row with the Jr DBA level. limited = any other admin row.
// scoped = approver. granter = granter. Any other role (the removed importer
// role included) is no authority this screen knows, so it reads as developer.
// The server sends allTeams / allTargets / anyTier as booleans. An older row
// without them falls back to a null scope id, as RoleSentence does.
function qhRoleOfRow(r) {
  if (!r) return 'developer';
  if (r.role === 'admin') {
    if (r.level === 'jr_dba') return r.enabled !== false ? 'jr' : 'limited';
    const allTeams = r.allTeams != null ? !!r.allTeams : !r.scopeTeamId;
    const allTargets = r.allTargets != null ? !!r.allTargets : !r.scopeTargetId;
    const anyTier = r.anyTier != null ? !!r.anyTier : !r.maxTier;
    if (r.enabled !== false && allTeams && allTargets && !r.validUntil) return anyTier ? 'super' : 'dba';
    return 'limited';
  }
  if (r.role === 'approver') return 'scoped';
  if (r.role === 'granter') return 'granter';
  return 'developer';
}

// A person's highest role. `subject` on a role row is the Slack id, which is
// the person's `handle` (and `id`, the only key a DBA gets). A row with
// `enabled === false` is skipped. The server always sends `enabled`, so a
// missing value is not read as disabled.
function qhRoleOf(person, roles) {
  const keys = [person && person.handle, person && person.id, person && person.slackId].filter(Boolean);
  let best = 'developer';
  for (const r of roles || []) {
    if (!r || r.enabled === false || keys.indexOf(r.subject) < 0) continue;
    const mine = qhRoleOfRow(r);
    if (QH_PEOPLE_ROLE_RANK.indexOf(mine) > QH_PEOPLE_ROLE_RANK.indexOf(best)) best = mine;
  }
  return best;
}

// Labels: the classic words of QH_ROLE_DEFS (qh-admin-roles.jsx) where one
// exists. It has one word for every admin row, so super, dba and limited take
// the words of the scopes screen and the IdP app.
function qhRoleLabel(role) {
  const defs = window.QH_ROLE_DEFS || {};
  if (role === 'scoped') return (defs.approver && defs.approver.label) || 'Approver';
  if (role === 'granter') return (defs.granter && defs.granter.label) || 'Granter';
  return { super: 'Super-admin', dba: 'DBA', jr: 'Jr DBA', limited: 'Limited admin' }[role] || 'Developer';
}

// The Role cell text. '—' while the roles are not loaded (or the read failed),
// because an empty list then does not mean that nobody holds a role.
function qhPersonRoleCell(person, roles, rolesState) {
  return rolesState === 'ok' ? qhRoleLabel(qhRoleOf(person, roles)) : '—';
}

// The Status cell text. A DBA who is not a super-admin gets no `enabled`
// field, so the cell is empty rather than a guess.
function qhPersonStatus(person) {
  if (!person || typeof person.enabled !== 'boolean') return null;
  return person.enabled ? 'Active' : 'Disabled';
}

// True when no team lists the person as a member.
function qhHasNoTeam(handle, teams) {
  return !(teams || []).some(t => (t.members || []).indexOf(handle) >= 0);
}

// The People rows: the text filter (name, handle, team names), then the
// no-team toggle.
function qhPeopleRows(people, teams, q, noTeam) {
  const s = String(q || '').trim().toLowerCase();
  return (people || []).filter(p => {
    if (noTeam && !qhHasNoTeam(p.handle, teams)) return false;
    if (!s) return true;
    const names = (teams || []).filter(t => (t.members || []).indexOf(p.handle) >= 0).map(t => t.name).join(' ');
    return (p.name + ' ' + p.handle + ' ' + names).toLowerCase().includes(s);
  });
}

// The shared-address list to show. Only a body with total > 0 shows the panel.
// A failure (a 403 for an admin who is not a super-admin, or any other error)
// shows nothing: the list is a hint, and the screen does not depend on it.
function qhDupAddrList(body) {
  return body && body.total > 0 && Array.isArray(body.duplicates) ? body.duplicates : [];
}

function DupAddressPanel() {
  const [dups, setDups] = useAcc([]);
  React.useEffect(() => {
    let live = true;
    const call = window.qhApi && window.qhApi.adminDuplicateAddresses;
    if (!call) return undefined;
    Promise.resolve().then(() => call()).then(b => { if (live) setDups(qhDupAddrList(b)); }, () => { if (live) setDups([]); });
    return () => { live = false; };
  }, []);
  if (!dups.length) return null;
  return (
    <div className="qh-req-warn qh-dupaddr" role="status">
      <div className="qh-dupaddr-title">Shared sign-in addresses</div>
      <div>Two or more people use the same address. QueryHub refuses a sign-in with that address.</div>
      <ul className="qh-dupaddr-list">
        {dups.map(d => (
          <li key={d.email}>
            <span className="qh-mono">{d.email}</span>
            <ul>
              {(d.accounts || []).map(a => (
                <li key={a.table + ':' + a.principal}>
                  {a.table} · <span className="qh-mono">{a.principal}</span> · {a.name ? qhPersonName(a.name) : '—'} · {a.enabled ? 'Enabled' : 'Disabled'}
                </li>
              ))}
            </ul>
          </li>
        ))}
      </ul>
    </div>
  );
}

function TeamsView({ st, user }) {
  const actor = 'dba.' + user.name.split(' ')[0].toLowerCase();
  const [tab, setTab] = useAcc('teams');
  const [q, setQ] = useAcc('');
  const [adding, setAdding] = useAcc(false);
  const [editId, setEditId] = useAcc(null);
  const [accessId, setAccessId] = useAcc(null);
  const [delId, setDelId] = useAcc(null);   // the team whose inline delete confirm is open
  const [editPerson, setEditPerson] = useAcc(null);
  const [pdraft, setPdraft] = useAcc([]);
  const [noTeam, setNoTeam] = useAcc(false);   // People tab: only people with no team

  const teams = st.teams, people = st.people;
  const personBy = (h) => people.find(p => p.handle === h) || {};
  const teamById = (id) => teams.find(t => t.id === id);
  const teamsOf = (h) => teams.filter(t => t.members.includes(h));
  const memberOf = (id) => teams.filter(t => (t.subteams || []).includes(id));
  const grantsOf = (name) => st.grants.filter(g => g.subjectType === 'team' && g.subject === name);
  const unassigned = people.filter(p => qhHasNoTeam(p.handle, teams));

  const tRows = teams.filter(t => { const s = q.trim().toLowerCase(); if (!s) return true; return (t.name + ' ' + (t.desc || '') + ' ' + t.members.join(' ')).toLowerCase().includes(s); });
  // The toggle filters only while somebody has no team. Without that, a pressed
  // chip that has gone away could hide every row.
  const pRowsBase = qhPeopleRows(people, teams, q, noTeam && unassigned.length > 0);
  // The standard table (2026-12-02). Teams are many values in one cell.
  const peopleT = useQhTable(qhAccPeopleCols(teamsOf, st.roles, st.rolesState));
  const pRows = peopleT.apply(pRowsBase);

  const startEditPerson = (p) => { setEditPerson(p.handle); setPdraft(teamsOf(p.handle).map(t => t.id)); };
  const togglePdraft = (id) => setPdraft(d => d.includes(id) ? d.filter(x => x !== id) : [...d, id]);
  const savePerson = () => { st.setPersonTeams(editPerson, pdraft, actor); setEditPerson(null); };
  const clearEdits = () => { setEditId(null); setAccessId(null); setAdding(false); };

  return (
    <div className="qh-apad">
      <div className="qh-aview-head">
        <div><div className="qh-aview-title">Teams</div><div className="qh-aview-sub">Group people into teams. A team holds grants, and every member shares them.</div></div>
        {tab === 'teams' && <button className="qh-btn qh-btn-primary qh-btn-sm" onClick={() => { setAdding(a => !a); setEditId(null); setAccessId(null); }}><AIcon.plus />New team</button>}
      </div>

      <div className="qh-conn-controls">
        <div className="qh-seg qh-seg-sm">
          <button className={'qh-seg-opt' + (tab === 'teams' ? ' is-active' : '')} onClick={() => { setTab('teams'); setEditPerson(null); }}>Teams · {teams.length}</button>
          <button className={'qh-seg-opt' + (tab === 'people' ? ' is-active' : '')} onClick={() => { setTab('people'); clearEdits(); }}>People · {people.length}</button>
        </div>
        <AccSearch q={q} setQ={setQ} placeholder={tab === 'teams' ? 'Filter teams…' : 'Filter people…'} />
        {tab === 'people' && unassigned.length > 0 && <button type="button" className={'qh-hfilter' + (noTeam ? ' is-on' : '')} aria-pressed={noTeam}
          title={noTeam ? 'Show everyone' : 'Show only people with no team'} onClick={() => setNoTeam(v => !v)}>{unassigned.length} without a team</button>}
      </div>

      {tab === 'teams' ? (
        <>
          {adding && <TeamForm people={people} init={{ members: [] }} onSave={(t) => { st.addTeam(t, actor); setAdding(false); }} onCancel={() => setAdding(false)} />}
          <div className="qh-teamlist">
            {tRows.map(t => {
              // The SSO groups save on their own (a separate PUT), so Cancel on
              // the team form does not undo a saved group list.
              if (editId === t.id) return <div key={t.id} className="qh-teamcard is-editing"><TeamForm people={people} init={t} onSave={(x) => { st.updateTeam(x, actor); setEditId(null); }} onCancel={() => setEditId(null)} /><TeamIdpGroups teamId={t.id} /></div>;
              // The editor names the team itself ("Access for team X"), so the
              // card adds no label of its own: one subject, said once.
              if (accessId === t.id) return <div key={t.id} className="qh-teamcard is-editing"><SubjectAccessEditor st={st} actor={actor} subjectType0="team" subject0={t.name} lockSubject onDone={() => setAccessId(null)} /></div>;
              const parents = memberOf(t.id), subs = (t.subteams || []), tgts = grantsOf(t.name);
              return (
                <div key={t.id} className="qh-teamcard">
                  <div className="qh-teamcard-main">
                    <div className="qh-teamcard-head"><span className="qh-team-badge">team</span><span className="qh-teamcard-name">{t.name}</span><span className="qh-teamcard-count">{t.members.length} member{t.members.length === 1 ? '' : 's'}</span>{parents.length > 0 && <span className="qh-teamcard-parent">member of {parents.map(p => p.name).join(', ')}</span>}</div>
                    {t.desc && <div className="qh-teamcard-desc">{t.desc}</div>}
                    <div className="qh-teamcard-members">
                      {t.members.length === 0 && subs.length === 0 ? <span className="qh-team-empty">No members yet</span> : (<>
                        {t.members.map(h => { const idp = qhTeamMemberIdp(t, h); return <span key={h} className="qh-memberpill"><span className="qh-mini-avatar sm">{personBy(h).initials || '?'}</span>{personBy(h).name || h}{idp && <span className="qh-memberpill-idp" title={qhIdpChipTitle(idp.group)}>IdP</span>}</span>; })}
                        {subs.map(id => { const s = teamById(id); return s ? <span key={id} className="qh-subteampill"><span className="qh-team-badge">team</span>{s.name}</span> : null; })}
                      </>)}
                    </div>
                    <div className="qh-teamcard-access">
                      <span className="qh-teamcard-access-lbl">Access</span>
                      {/* Three different sentences, because they are three
                          different facts (design 2026-09-22 §2). "No targets"
                          printed for all of them, and a failed read looked
                          exactly like a team with nothing. `grantsOf` still
                          matches on the team's NAME — that is the contract. */}
                      {st.grantsState === 'error'
                        ? <span className="qh-team-err">Couldn't load this team's grants — its access is unknown, not empty.<button className="qh-linkbtn" onClick={() => st.reloadGrants && st.reloadGrants()}>Try again</button></span>
                        : st.grantsState === 'loading'
                          ? <span className="qh-team-none">Loading…</span>
                          : tgts.length === 0
                            ? <span className="qh-team-none">No grants.</span>
                            : tgts.map(g => <span key={g.id} className="qh-acctarget"><span className="qh-acctarget-t">{qhGrantTarget(g)}</span><TierBadge tier={g.tier} sm /></span>)}
                    </div>
                    {delId === t.id && <InlineConfirm say={'Delete team “' + t.name + '”? The members stay. QueryHub deletes only the team.'} cancelLabel="Keep" confirmLabel="Delete team" danger
                      onCancel={() => setDelId(null)} onConfirm={() => { setDelId(null); st.removeTeam(t.id, actor); }} />}
                  </div>
                  <div className="qh-teamcard-acts">
                    <button className="qh-rowbtn" onClick={() => { setAccessId(t.id); setEditId(null); setAdding(false); }}><AIcon.edit />Edit access</button>
                    <button className="qh-rowbtn" onClick={() => { setEditId(t.id); setAccessId(null); setAdding(false); }}><AIcon.edit />Edit team</button>
                    <button className="qh-revoke" aria-expanded={delId === t.id} onClick={() => setDelId(x => (x === t.id ? null : t.id))}>Delete</button>
                  </div>
                </div>
              );
            })}
            {tRows.length === 0 && <div className="qh-conn-empty">No teams match your filter.</div>}
          </div>
        </>
      ) : (
        <>
        <DupAddressPanel />
        <QhTableNote t={peopleT} shown={pRows.length} total={pRowsBase.length} noun="people" />
        <div className="qh-tablewrap">
        <table className="qh-atable qh-acttable qh-ppltable">
          <QhTableHead t={peopleT} rows={pRowsBase} />
          <tbody>
            {pRowsBase.length === 0 && <tr><td colSpan={6} className="qh-team-none">No people match your filter.</td></tr>}
            {pRowsBase.length > 0 && pRows.length === 0 && <QhTableNoMatch t={peopleT} colSpan={6} />}
            {pRows.map(p => editPerson === p.handle ? (
              <tr key={p.handle} className="qh-editrow"><td colSpan={6}>
                <div className="qh-personedit">
                  <div className="qh-personedit-top"><span className="qh-mini-avatar">{p.initials}</span><b>{qhPersonName(p.name)}</b><span className="qh-muted">— assign to teams (none, one, or several)</span></div>
                  <div className="qh-memberpick">
                    {teams.map(t => { const on = pdraft.includes(t.id); return <button key={t.id} type="button" className={'qh-memberchip' + (on ? ' is-on' : '')} onClick={() => togglePdraft(t.id)}><span className="qh-team-badge">team</span><span className="qh-memberchip-name">{t.name}</span>{on && <span className="qh-memberchip-ck"><AIcon.check /></span>}</button>; })}
                  </div>
                  <div className="qh-teamform-acts"><button className="qh-btn qh-btn-ghost qh-btn-sm" onClick={() => setEditPerson(null)}>Cancel</button><button className="qh-btn qh-btn-primary qh-btn-sm" onClick={savePerson}>Save membership</button></div>
                </div>
              </td></tr>
            ) : (
              <tr key={p.handle} className={'qh-ppl-row' + (p.enabled === false ? ' is-off' : '')}>
                <td><div className="qh-person-cell"><span className="qh-mini-avatar">{p.initials}</span><b>{qhPersonName(p.name)}</b></div></td>
                <td className="qh-mono">{p.handle}</td>
                <td className="qh-ppl-role">{qhPersonRoleCell(p, st.roles, st.rolesState)}</td>
                <td className="qh-ppl-status">{qhPersonStatus(p)}</td>
                <td><div className="qh-person-teams">{teamsOf(p.handle).length === 0 ? <span className="qh-team-none">No team</span> : teamsOf(p.handle).map(t => <span key={t.id} className="qh-teamtag">{t.name}</span>)}</div></td>
                <td className="qh-tright"><button className="qh-rowbtn" onClick={() => startEditPerson(p)}><AIcon.edit />Edit teams</button></td>
              </tr>
            ))}
          </tbody>
        </table>
        </div>
        </>
      )}
    </div>
  );
}

// ---------- Connections + endpoint requests ----------
// Engines the registry accepts. Kept in step with engines.WIRED_ENGINES on the
// server, which refuses anything else — an engine can carry a safety profile
// before it can execute, and offering one of those here would let an admin
// register a connection that fails closed at submit time for reasons this
// screen gives no hint of.
// ClickHouse executes since 2026-09-23 (d), read-only over the native protocol:
// 9440 is native over TLS. The 8443 from the cloud console is HTTPS, and wrong
// here — a read-only login cannot cancel a query over HTTP.
const QH_CONN_ENGINES = [
  ['postgres', 'PostgreSQL', 5432],
  ['mssql', 'SQL Server', 1433],
  ['clickhouse', 'ClickHouse', 9440],
];
// Engines where only SELECT / WITH ever run (anything else is refused at
// submit). The form asks for the read-only credential alone: an RW or DDL
// password there would be stored and never used. `athena` is listed before it
// is wired so the rule is already right the day it lands.
const QH_RO_ENGINES = ['clickhouse', 'athena'];
const QH_CRED_TIERS = [
  ['ro', 'Read-only', 'Used for every SELECT, the schema snapshot and the connection test.'],
  ['rw', 'Read/write', 'Optional. Without it, QueryHub refuses write queries on this target.'],
  ['ddl', 'Schema change', 'Optional. Without it, QueryHub refuses schema changes on this target.'],
];

// One tier's username + password. The password box is always empty on open,
// never prefilled with a placeholder: the server does not send passwords back,
// so a masked value in here would be a lie about what is stored — and leaving
// it blank is what tells the server "keep the current one".
// A connection test answers in colour (operator, CODE 2026-09-23 §6a): green
// for connected, red for refused — on the row's button and in the form alike.
const CONN_TEST_ICON = {
  ok: <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.6" strokeLinecap="round" strokeLinejoin="round"><path d="M20 6L9 17l-5-5" /></svg>,
  bad: <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.6" strokeLinecap="round"><path d="M6 6l12 12M18 6L6 18" /></svg>,
};
// A row's less-used actions, behind one button. The menu is PORTALLED to
// <body> and placed with position: fixed from the button's rect: inside the
// row it would sit in the pinned actions cell — a sticky box, so its own
// stacking context, painted over by the next rows' pinned cells — and inside
// .qh-tablewrap, whose overflow-x: auto clips it below the last row (CODE
// 2026-09-24). Same shape as the editor's autocomplete. It opens upward when
// there is no room below, and closes on pick, outside click, Escape, and any
// scroll or resize, because a fixed box would otherwise drift off its row.
function ConnRowMenu({ items, busy }) {
  const [pos, setPos] = React.useState(null);   // null = closed | { top, left, up }
  const btnRef = React.useRef(null), popRef = React.useRef(null);
  const place = () => {
    const r = btnRef.current.getBoundingClientRect();
    const h = 4 * 34 + 10, below = window.innerHeight - r.bottom;
    const up = below < h + 8 && r.top > below;
    setPos({ top: up ? r.top - 4 : r.bottom + 4, right: Math.max(8, window.innerWidth - r.right), up });
  };
  React.useEffect(() => {
    if (!pos) return undefined;
    const off = (e) => { if (!(btnRef.current && btnRef.current.contains(e.target)) && !(popRef.current && popRef.current.contains(e.target))) setPos(null); };
    const esc = (e) => { if (e.key === 'Escape') { setPos(null); btnRef.current && btnRef.current.focus(); } };
    const shut = (e) => { if (!(popRef.current && popRef.current.contains(e.target))) setPos(null); };
    const shutAll = () => setPos(null);
    document.addEventListener('mousedown', off); document.addEventListener('keydown', esc);
    window.addEventListener('scroll', shut, true); window.addEventListener('resize', shutAll);
    return () => { document.removeEventListener('mousedown', off); document.removeEventListener('keydown', esc);
      window.removeEventListener('scroll', shut, true); window.removeEventListener('resize', shutAll); };
  }, [pos]);
  const open = !!pos;
  return (
    <>
      <button ref={btnRef} className={'qh-rowbtn qh-rowmenu-btn' + (open ? ' is-open' : '')} onClick={() => (open ? setPos(null) : place())} aria-haspopup="menu" aria-expanded={open} aria-label="More actions" title="More actions">
        {busy ? <span className="qh-spin" /> : <svg width="15" height="15" viewBox="0 0 24 24" fill="currentColor"><circle cx="5" cy="12" r="1.8" /><circle cx="12" cy="12" r="1.8" /><circle cx="19" cy="12" r="1.8" /></svg>}
      </button>
      {open && ReactDOM.createPortal(
        <div ref={popRef} className={'qh-rowmenu-pop' + (pos.up ? ' is-up' : '')} role="menu" style={{ top: pos.top, right: pos.right }}>
          {items.map(it => (
            <button key={it.label} role="menuitem" className={'qh-rowmenu-item' + (it.danger ? ' is-danger' : '')} onClick={() => { setPos(null); it.on(); }}>
              <span>{it.label}</span>{it.hint && <span className="qh-rowmenu-hint">{it.hint}</span>}
            </button>
          ))}
        </div>, document.body)}
    </>
  );
}
// The queue's checkbox, for picking connections to change together (§6b).
function ConnCheck({ on, some, onChange, label }) {
  return (
    <label className="qh-qcheck qh-conncheck">
      <input type="checkbox" checked={!!on} onChange={onChange} aria-label={label} />
      <span className={'qh-qcheck-box' + (some ? ' is-some' : '')}>{CONN_TEST_ICON.ok}</span>
    </label>
  );
}
function ConnCredRow({ label, hint, stored, value, onChange }) {
  const state = stored
    ? (stored.placeholder ? 'not provisioned yet'
      : stored.configured ? ('stored · ' + (stored.username || '—')) : 'not set')
    : null;
  return (
    <div className="qh-field">
      <span className="qh-field-lbl">{label}{state && <span className="qh-muted"> — {state}</span>}</span>
      <div className="qh-addrow" style={{ marginBottom: 0 }}>
        <input className="qh-input qh-input-sm qh-flex1" placeholder="username"
               autoComplete="off"
               value={value.username} onChange={e => onChange({ ...value, username: e.target.value })} />
        <input className="qh-input qh-input-sm qh-flex1" type="password"
               placeholder={stored && stored.configured ? 'leave blank to keep' : 'password'}
               autoComplete="new-password"
               value={value.password} onChange={e => onChange({ ...value, password: e.target.value })} />
      </div>
      <span className="qh-muted" style={{ fontSize: 11.5 }}>{hint}</span>
    </div>
  );
}

const qhBlankCreds = () => ({ ro: { username: '', password: '' }, rw: { username: '', password: '' }, ddl: { username: '', password: '' } });

// Why a connection cannot be enabled yet, if that is the case. The server
// refuses to enable a target whose read-only password is missing or still the
// import placeholder, so say it here rather than let the admin discover it by
// pressing Enable and reading a 409.
function credNote(c) {
  const ro = (c.credentials || {}).ro;
  if (!ro) return '';
  if (!ro.configured) return 'no read-only credentials';
  if (ro.placeholder) return 'placeholder credentials';
  return '';
}

// ---------- Registry tags: where the machine runs ----------
// `provider` / `service` / `account` are reserved and get real controls; the rest
// is a free key:value list a DBA-admin invents here. The vocabulary is DERIVED
// from the fleet (GET /admin/tag-keys), so the form offers what other
// connections already say instead of admitting a fourth spelling of one account
// id. Tags describe the SERVER — its databases inherit them.
function HostingFields({ tags, onChange, vocab }) {
  const t = tags || {};
  const set = (k, v) => {
    const n = { ...t };
    if (v === '' || v == null) delete n[k]; else n[k] = v;
    // Services are per provider: keeping 'ECS' after a switch to AWS would name
    // a service that provider does not sell.
    if (k === 'provider') delete n.service;
    onChange(n);
  };
  const prov = QH_PROVIDERS[t.provider];
  const custom = Object.keys(t).filter(k => QH_TAG_RESERVED.indexOf(k) < 0).sort();
  const [nk, setNk] = useAcc('');
  const [nv, setNv] = useAcc('');
  const known = (vocab || []).filter(v => !v.reserved).map(v => v.key);
  const valuesFor = (k) => { const e = (vocab || []).find(v => v.key === k); return e ? e.values.map(x => x.value) : []; };
  const addCustom = () => {
    // The server's own rule: ^[a-z][a-z0-9_-]{0,31}$ (a key becomes a search
    // token, so a space could not be typed back). Sanitise here rather than let
    // the 400 be the first time anyone hears about it.
    const k = nk.trim().toLowerCase().replace(/[^a-z0-9_-]/g, '-').replace(/^[^a-z]+/, '').slice(0, 32);
    if (!k || !nv.trim() || QH_TAG_RESERVED.indexOf(k) >= 0) return;
    set(k, nv.trim().slice(0, 120)); setNk(''); setNv('');
  };
  return (
    <div className="qh-field">
      <span className="qh-field-lbl">Where it runs</span>
      <div className="qh-provseg">
        <button className={'qh-provopt' + (!t.provider ? ' is-active' : '')} onClick={() => set('provider', '')}>Untagged</button>
        {Object.keys(QH_PROVIDERS).map(id => (
          <button key={id} className={'qh-provopt' + (t.provider === id ? ' is-active' : '')} onClick={() => set('provider', id)}>
            <img className="qh-prov-logo" src={qhProviderLogo(id)} alt="" draggable={false} />{QH_PROVIDERS[id].label}
          </button>
        ))}
      </div>
      {prov && (
        <div className="qh-tagrow">
          <span className="qh-tagrow-k">service</span>
          <div className="qh-seg qh-seg-sm">
            {prov.services.map(s => <button key={s} className={'qh-seg-opt' + (t.service === s ? ' is-active' : '')} onClick={() => set('service', t.service === s ? '' : s)}>{s}</button>)}
          </div>
        </div>
      )}
      <div className="qh-tagrow">
        <span className="qh-tagrow-k">account</span>
        <input className="qh-input qh-input-sm qh-flex1" list="qh-tagvals-account" maxLength={120} placeholder="account / project id" value={t.account || ''} onChange={e => set('account', e.target.value)} />
        <datalist id="qh-tagvals-account">{valuesFor('account').map(v => <option key={v} value={v} />)}</datalist>
      </div>
      {custom.map(k => (
        <div className="qh-tagrow" key={k}>
          <span className="qh-tagrow-k">{k}</span>
          <input className="qh-input qh-input-sm qh-flex1" maxLength={120} value={t[k]} onChange={e => set(k, e.target.value)} />
          <button className="qh-icon-btn" onClick={() => set(k, '')} aria-label={'Remove ' + k} title={'Remove ' + k}><AIcon.x /></button>
        </div>
      ))}
      <div className="qh-tagrow">
        <input className="qh-input qh-input-sm" style={{ width: 132 }} maxLength={32} list="qh-tagkeys" placeholder="new tag key" value={nk} onChange={e => setNk(e.target.value)} />
        <datalist id="qh-tagkeys">{known.map(k => <option key={k} value={k} />)}</datalist>
        <input className="qh-input qh-input-sm qh-flex1" maxLength={120} placeholder="value" value={nv} onChange={e => setNv(e.target.value)} onKeyDown={e => { if (e.key === 'Enter') { e.preventDefault(); addCustom(); } }} />
        <button className="qh-btn qh-btn-ghost qh-btn-sm" onClick={addCustom} disabled={!nk.trim() || !nv.trim()}>Add</button>
      </div>
      {/* A new key is not a typo guard — it is a fleet-wide decision: it becomes a
          filter every connection can carry, and two keys meaning the same thing
          is how the tag stops being worth filtering by. */}
      {nk.trim() && known.indexOf(nk.trim().toLowerCase()) < 0 && (
        <div className="qh-tagnew">New key · it becomes a filter for the whole fleet.{known.length ? ' Existing keys: ' + known.join(', ') + '.' : ''}</div>
      )}
    </div>
  );
}

// Add / edit / rotate, one component. `mode` is 'create' | 'edit' | 'rotate';
// rotate shows only the credential block, because rotating a password is the
// routine job and making someone scroll past the host and port to do it is how
// the host and port get changed by accident.
function ConnectionForm({ st, init, mode, onDone, canSuper }) {
  const editing = mode !== 'create';
  // Super-admin-only (CODE 2026-10-06 (c)) is its own endpoint, so the switch
  // saves at once and says so. It is not part of Save: a toggle that waited for
  // Save would be lost on Cancel without a word.
  const [sao, setSao] = useAcc(!!(init && init.superAdminOnly));
  const [saoBusy, setSaoBusy] = useAcc(false);
  const [saoErr, setSaoErr] = useAcc(null);
  const toggleSao = () => {
    if (saoBusy || !init) return;
    const next = !sao;
    setSaoBusy(true); setSaoErr(null);
    st.setSuperAdminOnly(init.id, next)
      .then(r => { setSaoBusy(false); setSao(r && r.superAdminOnly != null ? !!r.superAdminOnly : next); })
      .catch(e => { setSaoBusy(false); setSaoErr((e && e.message) || 'QueryHub could not change this setting.'); });
  };
  // AI assistant and MCP clients per connection (2026-11-20). Each switch has
  // its own endpoint and saves at once, like super-admin-only. A missing field
  // means allowed.
  const [aiOn, setAiOn] = useAcc(!(init && init.aiAllowed === false));
  const [mcpOn, setMcpOn] = useAcc(!(init && init.mcpAllowed === false));
  const [flagBusy, setFlagBusy] = useAcc(null);
  const [flagErr, setFlagErr] = useAcc({});
  const toggleFlag = (which) => {
    if (flagBusy || !init) return;
    const cur = which === 'ai' ? aiOn : mcpOn;
    const next = !cur;
    const call = which === 'ai' ? st.setAiAllowed : st.setMcpAllowed;
    const set = which === 'ai' ? setAiOn : setMcpOn;
    const key = which === 'ai' ? 'aiAllowed' : 'mcpAllowed';
    setFlagBusy(which); setFlagErr({ ...flagErr, [which]: null });
    call(init.id, next)
      .then(r => { setFlagBusy(null); set(r && r[key] != null ? !!r[key] : next); })
      .catch(e => { setFlagBusy(null); setFlagErr({ ...flagErr, [which]: (e && e.message) || 'QueryHub could not change this setting.' }); });
  };
  // The server asks before a host or port change keeps the stored logins. The
  // reasons are the server's words. Null when there is no question open.
  const [credAsk, setCredAsk] = useAcc(null);
  const [f, setF] = useAcc(() => ({
    alias: init ? init.name : '',
    host: init ? (init.host || '') : '',
    port: init && init.port ? String(init.port) : '',
    engine: init ? (init.engineId || 'postgres') : 'postgres',
    defaultDatabase: init ? (init.defaultDatabase || '') : '',
    notes: init ? (init.notes || '') : '',
    tags: init && init.tags ? { ...init.tags } : {},
  }));
  const [creds, setCreds] = useAcc(() => {
    const c = qhBlankCreds();
    // Prefill the usernames so a password rotation does not require retyping
    // a role name the admin would have to go and look up.
    if (init && init.credentials) QH_CRED_TIERS.forEach(([t]) => { c[t].username = (init.credentials[t] || {}).username || ''; });
    return c;
  });
  const [busy, setBusy] = useAcc(false);
  const [probe, setProbe] = useAcc(null);
  // The tag keys and values the fleet already uses, for the suggestions in
  // HostingFields. Failure is silent: it costs the suggestions, not the form.
  const [vocab, setVocab] = useAcc(null);
  React.useEffect(() => {
    let live = true;
    qhApi.adminTagKeys().then(r => { if (live) setVocab(r.keys || []); }).catch(() => {});
    return () => { live = false; };
  }, []);
  const enginePort = (QH_CONN_ENGINES.find(e => e[0] === f.engine) || [])[2];
  const valid = f.alias.trim() && f.host.trim() && f.defaultDatabase.trim();

  // Only tiers the admin actually touched are sent: an untouched tier must not
  // overwrite what is stored, and on edit the username boxes start prefilled.
  const changedCreds = () => {
    const out = {};
    QH_CRED_TIERS.forEach(([t]) => {
      if (t !== 'ro' && QH_RO_ENGINES.indexOf(f.engine) >= 0) return;
      const cur = creds[t];
      const was = ((init && init.credentials && init.credentials[t]) || {}).username || '';
      const u = cur.username.trim();
      if (cur.password || (u && u !== was)) out[t] = { username: u || null, password: cur.password || null };
    });
    return out;
  };

  const test = () => {
    setBusy(true); setProbe(null);
    // With a typed RO password, probe exactly what is on screen — that is the
    // point of testing before saving. Without one, only the stored credential
    // can answer, and on a connection that does not exist yet there is no
    // stored credential to fall back to.
    const typed = creds.ro.password;
    if (!typed && !init) {
      setBusy(false);
      setProbe({ ok: false, error: 'Enter the read-only username and password to test before saving.' });
      return;
    }
    const p = typed
      ? qhApi.adminTestNewConnection({ host: f.host.trim(), port: f.port ? parseInt(f.port, 10) : null, engine: f.engine, defaultDatabase: f.defaultDatabase.trim(), username: creds.ro.username.trim(), password: typed })
      : qhApi.adminTestConnection(init.id);
    p.then(r => setProbe(r || { ok: false, error: 'No answer.' }))
      .catch(e => setProbe({ ok: false, error: (e && e.message) || 'Test failed.' }))
      .finally(() => setBusy(false));
  };

  const save = (confirmCredentials) => {
    if (!valid && mode !== 'rotate') return;
    setBusy(true); setCredAsk(null);
    const base = mode === 'rotate'
      ? { credentials: changedCreds() }
      : {
        alias: f.alias.trim(), host: f.host.trim(),
        port: f.port ? parseInt(f.port, 10) : null, engine: f.engine,
        defaultDatabase: f.defaultDatabase.trim(),
        notes: f.notes.trim(), credentials: changedCreds(),
        // The whole bag, every save: a merge patch cannot say “this key is gone”.
        tags: f.tags,
      };
    const payload = confirmCredentials === true ? { ...base, confirmCredentials: true } : base;
    const p = editing ? st.updateConnection(init.id, payload) : st.addConnection(payload);
    p.then(ok => {
      setBusy(false);
      // A 409 confirmation_required comes back as { confirm: reasons }.
      if (ok && ok.confirm) { setCredAsk(ok.confirm); return; }
      if (ok) onDone();
    });
  };

  const title = mode === 'create' ? 'Add connection'
    : mode === 'rotate' ? ('Rotate credentials · ' + init.name)
      : ('Edit connection · ' + init.name);
  const sub = mode === 'create'
    ? 'Registers a target server. It starts disabled — set credentials, test it, then enable it deliberately.'
    : mode === 'rotate'
      ? 'QueryHub stores passwords encrypted and never sends them back to this screen. Leave a box blank to keep the current value.'
      : 'Changing the alias also changes how grants and admin scopes name this connection.';

  return (
    <QhModal onClose={busy ? (() => {}) : onDone}>
      <div className="qh-modal-head">
        <div>
          <div className="qh-modal-title">{title}</div>
          <div className="qh-modal-sub">{sub}</div>
        </div>
        <button className="qh-icon-btn" onClick={onDone} aria-label="Close"><AIcon.x /></button>
      </div>
      <div className="qh-modal-body">
        {mode !== 'rotate' && (<>
          <label className="qh-field">
            <span className="qh-field-lbl">Alias</span>
            <input className="qh-input" placeholder="e.g. prod-beta" value={f.alias} onChange={e => setF({ ...f, alias: e.target.value })} />
          </label>
          <div className="qh-field">
            <span className="qh-field-lbl">Engine</span>
            <div className="qh-seg">
              {QH_CONN_ENGINES.map(([v, l]) => <button key={v} className={'qh-seg-opt' + (f.engine === v ? ' is-active' : '')} onClick={() => setF({ ...f, engine: v })}>{l}</button>)}
            </div>
          </div>
          <div className="qh-addrow" style={{ marginBottom: 0 }}>
            <input className="qh-input qh-input-sm qh-flex1" placeholder="host — e.g. db.example.internal" value={f.host} onChange={e => setF({ ...f, host: e.target.value })} />
            <input className="qh-input qh-input-sm" style={{ width: 110 }} placeholder={'port ' + enginePort} value={f.port} onChange={e => setF({ ...f, port: e.target.value.replace(/\D/g, '') })} />
          </div>
          <label className="qh-field">
            <span className="qh-field-lbl">Default database</span>
            <input className="qh-input" placeholder="the database the bot connects to first" value={f.defaultDatabase} onChange={e => setF({ ...f, defaultDatabase: e.target.value })} />
          </label>
          <label className="qh-field">
            <span className="qh-field-lbl">Notes</span>
            <input className="qh-input" placeholder="optional — who owns it, why it exists" value={f.notes} onChange={e => setF({ ...f, notes: e.target.value })} />
          </label>
          <HostingFields tags={f.tags} vocab={vocab} onChange={tags => setF({ ...f, tags })} />
          {editing && canSuper && init && !init.replicaOf && (
            <div className="qh-sao-row">
              <button type="button" role="switch" aria-checked={sao} aria-label="Super-admin only" className={'qh-switch' + (sao ? ' is-on' : '')} disabled={saoBusy} onClick={toggleSao} />
              <div>
                <div className="qh-sao-t">Only super-admins, and grants that name this connection, reach it.</div>
                <div className={'qh-sao-h' + (saoErr ? ' is-bad' : '')}>{saoErr || (sao
                  ? 'On. Grants on every server and admins who are not super-admins stop here. This saves at once.'
                  : 'Off. Grants on every server reach this connection. This saves at once.')}</div>
              </div>
            </div>
          )}
          {editing && canSuper && init && !init.replicaOf && [
            ['ai', 'AI assistant', aiOn, 'Off: the assistant cannot read this connection\'s tables.'],
            ['mcp', 'MCP clients', mcpOn, 'Off: MCP clients cannot see or query this connection.'],
          ].map(([k, label, on, hint]) => (
            <div key={k} className="qh-sao-row">
              <button type="button" role="switch" aria-checked={on} aria-label={label} className={'qh-switch' + (on ? ' is-on' : '')} disabled={!!flagBusy} onClick={() => toggleFlag(k)} />
              <div>
                <div className="qh-sao-t">{label}</div>
                <div className={'qh-sao-h' + (flagErr[k] ? ' is-bad' : '')}>{flagErr[k] || (hint + ' This saves at once.')}</div>
              </div>
            </div>
          ))}
        </>)}
        {QH_RO_ENGINES.indexOf(f.engine) >= 0 && <div className="qh-req-note">Read-only engine — only SELECT and WITH run here.</div>}
        {QH_CRED_TIERS.filter(([t]) => t === 'ro' || QH_RO_ENGINES.indexOf(f.engine) < 0).map(([t, label, hint]) => (
          <ConnCredRow key={t} label={label} hint={hint}
                       stored={init && init.credentials ? init.credentials[t] : null}
                       value={creds[t]} onChange={v => setCreds({ ...creds, [t]: v })} />
        ))}
        {probe && (
          <div className={'qh-probe ' + (probe.ok ? 'is-ok' : 'is-bad')} role="status">
            {probe.ok ? CONN_TEST_ICON.ok : CONN_TEST_ICON.bad}
            <span>{probe.ok
              ? ('Connected' + (probe.serverVersion ? ' · server ' + probe.serverVersion : '') + (probe.latencyMs != null ? ' · ' + probe.latencyMs + ' ms' : ''))
              : ('Could not connect — ' + (probe.error || 'unknown error'))}</span>
          </div>
        )}
        {credAsk && (
          <InlineConfirm
            say={<span className="qh-credask">{credAsk.map((r, i) => <span key={i} className="qh-credask-r">{r}</span>)}</span>}
            confirmLabel="Keep the login and save" cancelLabel="Cancel" busy={busy}
            onConfirm={() => save(true)} onCancel={() => setCredAsk(null)} />
        )}
      </div>
      <div className="qh-modal-foot">
        <button className="qh-btn qh-btn-ghost" onClick={onDone} disabled={busy}>Cancel</button>
        {mode !== 'rotate' && <button className="qh-btn qh-btn-ghost" onClick={test} disabled={busy || !f.host.trim() || !f.defaultDatabase.trim()}>{busy ? <span className="qh-spin" /> : 'Test connection'}</button>}
        {/* Rotate with nothing typed would post an empty patch and toast
            "updated" for a save that changed nothing. */}
        <button className="qh-btn qh-btn-primary" onClick={() => save(false)} disabled={busy || (mode === 'rotate' ? Object.keys(changedCreds()).length === 0 : !valid)}>{mode === 'create' ? 'Add connection' : 'Save'}</button>
      </div>
    </QhModal>
  );
}

// ---------- Owners: one team per connection, database overrides (2026-12-04) ----------
// A connection has no owner team or one owner team. That team owns every
// database on the connection, new ones too. A database set to another team is
// an override: that team owns that database. Three legacy connections still
// have two owner teams. The helpers below are pure, so tests load them.
function qhOwnTeamName(t) {
  return t ? String(t.displayName || t.name || (t.id == null ? '' : t.id)) : '';
}
// "Team One (Lead Name)". Several leads join with ", ". No lead says so,
// because the lead of an owner team is the approver.
function qhOwnTeamLabel(t) {
  if (!t) return '';
  const leads = (t.leads || []).map(l => (l && typeof l === 'object' ? (l.name || l.id) : l)).filter(Boolean);
  return qhOwnTeamName(t) + ' (' + (leads.length ? leads.join(', ') : 'no lead') + ')';
}
const qhDbNameOf = (d) => (d && typeof d === 'object' ? String(d.name || d.id || '') : String(d == null ? '' : d));
// Who owns one database of a connection. `conn` has `owners` and
// `databaseOwners`. An override wins. Otherwise the database inherits the
// connection owner (or both legacy owners, or none).
function qhDbEffectiveOwner(conn, dbName) {
  const c = conn || {};
  const o = (c.databaseOwners || []).find(x => x && x.database === dbName);
  if (o) return { inherited: false, team: o.team || null, teams: o.team ? [o.team] : [], syncedFrom: o.syncedFrom || null };
  const owners = c.owners || [];
  return { inherited: true, team: owners[0] || null, teams: owners, syncedFrom: null };
}
// The owner text of one database. An inherited owner names the connection.
function qhDbOwnerText(eff) {
  if (!eff) return 'No owner';
  if (!eff.inherited) return qhOwnTeamName(eff.team) || 'No owner';
  if (!eff.teams.length) return 'No owner';
  return eff.teams.map(qhOwnTeamName).join(', ') + (eff.teams.length > 1 ? ' (connection owners)' : ' (connection owner)');
}
// One row per database of the catalog, then each override whose database is
// not in the catalog. `databases` holds names or { name } objects.
function qhDbOwnerRows(databases, databaseOwners) {
  const names = (databases || []).map(qhDbNameOf).filter(Boolean);
  const rows = names.map(n => ({ database: n, inCatalog: true }));
  (databaseOwners || []).forEach(o => {
    if (o && o.database && names.indexOf(o.database) < 0) rows.push({ database: o.database, inCatalog: false });
  });
  return rows;
}
// The Owner cell of the connection list: the owner teams, and a count of the
// database overrides with a hover text that names each one.
function qhConnOwnerLabel(c) {
  if (!c || c.replicaOf) return { owners: [], overrides: 0, more: '', title: '' };
  const ovr = c.databaseOwners || [];
  return {
    owners: c.owners || [],
    overrides: ovr.length,
    more: ovr.length ? '+' + qhCount(ovr.length, 'database override') : '',
    title: ovr.map(o => o.database + ': ' + qhOwnTeamName(o.team)).join('\n'),
  };
}
// The databases one approver line reaches: "all databases", "all databases
// except kyc, x" or "only kyc".
function qhApproverScope(a) {
  if (!a) return 'all databases';
  if (a.database) return 'only ' + a.database;
  const ex = a.exceptDatabases || [];
  return ex.length ? 'all databases except ' + ex.join(', ') : 'all databases';
}
// The result line after an owner change. `r` is the write response.
// Warnings come apart, so the dialog can show them in the warning colour.
function qhOwnerChangeSay(r, connName) {
  const c = (r && r.changed) || {};
  const lines = (r && r.approvers) || [];
  const scopeOf = (n) => {
    const s = lines.filter(a => a.name === n).map(qhApproverScope);
    return s.length ? ' (' + s.join(' and ') + ')' : '';
  };
  const tier = c.maxTier || 'RO';
  const added = c.approversAdded || [], changed = c.approversChanged || [], revoked = c.approversRevoked || [];
  const out = [];
  if (added.length) out.push(added.map(n => n + scopeOf(n)).join(', ') + ' can approve ' + tier + ' requests to ' + connName + ' now.');
  if (changed.length) out.push('The databases that ' + changed.map(n => n + scopeOf(n)).join(', ') + ' can approve changed.');
  if (revoked.length) out.push(revoked.join(', ') + ' cannot approve requests to ' + connName + ' now.');
  if (!out.length) out.push('The approvers did not change.');
  (c.overridesRemoved || []).forEach(db => out.push('QueryHub removed the override on ' + db + '. The connection owner owns it now.'));
  return { text: out.concat(c.notes || []).join(' '), warnings: (c.warnings || []).slice() };
}
const QH_OWN_NONE = '__none';   // the "No owner" choice of the owner picker
const QH_OWN_CONN = '__conn';   // the "Owner of the connection" choice of a database

// The Owners dialog (2026-12-04). A choice saves at once: no Save button.
// The owner picker sets the one owner team or "No owner". "No owner" asks
// first through `InlineConfirm`, because the lead of that team stops approving.
// Each database row has its own picker. Its first choice, "Owner of the
// connection", removes the override. It never offers the connection owner's
// team, because the server refuses an override to it. A synced owner or a
// synced override is read-only: its sync writes it again on the next run.
function ConnOwnersForm({ st, conn, onDone }) {
  const [data, setData] = React.useState(null);     // the GET .../owners answer
  const [busy, setBusy] = React.useState(false);
  const [msg, setMsg] = React.useState(null);       // { ok, text, warnings }
  const [rowMsg, setRowMsg] = React.useState({});   // { [database]: { ok, text } }
  const [askNone, setAskNone] = React.useState(false);
  React.useEffect(() => {
    let live = true;
    qhApi.adminConnectionOwners(conn.id)
      .then(r => { if (live) setData(r); })
      .catch(e => { if (live) setMsg({ ok: false, text: (e && e.message) || 'Could not load the owners.', warnings: [] }); });
    return () => { live = false; };
  }, [conn.id]);
  // One write at a time. `db` names the database row that shows Saved or
  // Not saved. The result line under the dialog says who approves what now.
  const run = (p, db) => {
    setBusy(true); setMsg(null);
    if (db) setRowMsg(m => { const n = { ...m }; delete n[db]; return n; });
    p.then(r => {
      setData(d => ({ ...d, owners: r.owners || [], databaseOwners: r.databaseOwners || [], approvers: r.approvers || [] }));
      setMsg({ ok: true, ...qhOwnerChangeSay(r, conn.name) });
      if (db) setRowMsg(m => ({ ...m, [db]: { ok: true, text: 'Saved' } }));
      st.reloadConnections && st.reloadConnections();
    })
      .catch(e => {
        const text = (e && e.message) || 'Nothing changed.';
        if (db) setRowMsg(m => ({ ...m, [db]: { ok: false, text: 'Not saved: ' + text } }));
        else setMsg({ ok: false, text, warnings: [] });
      })
      .finally(() => setBusy(false));
  };
  const owners = (data && data.owners) || [];
  const teams = (data && data.teams) || [];
  const dbOwners = (data && data.databaseOwners) || [];
  const ownerIds = owners.map(o => String(o.id));
  const ownerSynced = owners.find(o => o.syncedFrom);
  const ownerValue = owners.length === 1 ? String(owners[0].id) : owners.length === 0 ? QH_OWN_NONE : '';
  // A team that holds an override says so: picking it as the owner removes
  // that override (the server does it and reports it).
  const ovrOf = (id) => dbOwners.filter(o => o.team && String(o.team.id) === String(id)).map(o => o.database);
  const ownerOpts = [{ value: QH_OWN_NONE, label: 'No owner' }].concat(teams.map(t => {
    const held = ovrOf(t.id);
    return { value: String(t.id), label: qhOwnTeamLabel(t), hint: held.length ? 'owns ' + held.join(', ') : undefined };
  }));
  const pickOwner = (v) => {
    if (busy || v === ownerValue) return;
    if (v === QH_OWN_NONE) { setAskNone(true); return; }
    setAskNone(false);
    run(qhApi.adminSetConnectionOwner(conn.id, v));
  };
  const doNone = () => { setAskNone(false); run(qhApi.adminSetConnectionOwner(conn.id, null)); };
  // The database picker never lists the connection owner's team.
  // Its first choice names the owner that the database follows without an override.
  const connOwnerOpt = 'From connection: ' + (owners.length ? owners.map(qhOwnTeamName).join(', ') : 'none');
  const dbOpts = [{ value: QH_OWN_CONN, label: connOwnerOpt }]
    .concat(teams.filter(t => ownerIds.indexOf(String(t.id)) < 0).map(t => ({ value: String(t.id), label: qhOwnTeamLabel(t) })));
  const pickDb = (db, v, ovr) => {
    if (busy) return;
    if (v === QH_OWN_CONN) { if (ovr) run(qhApi.adminRemoveDatabaseOwner(conn.id, db), db); return; }
    if (ovr && ovr.team && String(ovr.team.id) === v) return;
    run(qhApi.adminSetDatabaseOwner(conn.id, db, v), db);
  };
  const rows = data ? qhDbOwnerRows(data.databases, dbOwners) : [];
  const connLike = { owners, databaseOwners: dbOwners };
  return (
    <QhModal onClose={busy ? (() => {}) : onDone}>
      <div className="qh-modal-head">
        <div>
          <div className="qh-modal-title">Owners of {conn.name}</div>
          <div className="qh-modal-sub">The lead of the owner team approves requests to its databases, from any requester, up to {(data && data.maxTier) || 'RO'}. A choice saves at once.</div>
        </div>
        <button className="qh-icon-btn" onClick={onDone} aria-label="Close"><AIcon.x /></button>
      </div>
      <div className="qh-modal-body">
        {!data ? (msg ? <div className="qh-expiry is-exp">{msg.text}</div> : <span className="qh-spin" />) : (<>
          <div className="qh-field-lbl">Owner team</div>
          <div className="qh-owner-list">
            {owners.length > 1 && (
              <div className="qh-expiry is-soon qh-own-two" role="note">Two owner teams. A connection has one owner team. Pick one.</div>
            )}
            {(ownerSynced || owners.length > 1) && owners.map(o => (
              <div key={o.id} className="qh-owner-row">
                <b>{qhOwnTeamLabel(o)}</b>{' '}
                {o.syncedFrom && <span className="qh-muted" title={'The ' + o.syncedFrom + ' sync maintains this owner. Change it in that sync.'}>synced from {o.syncedFrom}</span>}
              </div>
            ))}
            {!ownerSynced && (
              <div className="qh-owner-row qh-own-pick">
                <MxCombo ariaLabel="Owner team" value={ownerValue} disabled={busy}
                  placeholder={owners.length > 1 ? 'Pick one owner team' : 'Pick a team'} options={ownerOpts} onPick={pickOwner} />
              </div>
            )}
            {!ownerSynced && owners.length === 0 && <div className="qh-muted">No team owns this connection. Only admins approve requests to the databases that have no owner team.</div>}
          </div>
          {askNone && owners.length > 0 && (
            <InlineConfirm say={'Remove ' + owners.map(qhOwnTeamName).join(' and ') + ' as the owner of ' + conn.name + '? Its lead stops approving requests to the databases that the connection owner owns. The database overrides stay.'}
              cancelLabel="Keep owner" confirmLabel="Remove owner" danger busy={busy} onCancel={() => setAskNone(false)} onConfirm={doNone} />
          )}
          <div className="qh-field-lbl">Databases</div>
          <div className="qh-owner-list qh-owndb-list">
            {rows.length === 0 && <div className="qh-muted">The catalog has no databases for this connection.</div>}
            {rows.map(row => {
              const eff = qhDbEffectiveOwner(connLike, row.database);
              const ovr = eff.inherited ? null : dbOwners.find(o => o.database === row.database);
              const rm = rowMsg[row.database];
              return (
                <div key={row.database} className="qh-owndb-row" data-db={row.database}>
                  <div className="qh-owndb-name">
                    <span className="qh-mono" title={row.database}>{row.database}</span>
                    {!row.inCatalog && <span className="qh-expiry is-soon" title="The catalog does not list this database now. The override stays until you remove it.">not in the catalog</span>}
                  </div>
                  {/* The picker names the owner, so the row has no second owner
                      text. An inherited owner reads muted in the picker. */}
                  <div className="qh-owndb-acts">
                    {ovr && ovr.syncedFrom
                      ? <span className="qh-owndb-synced" title={'The ' + ovr.syncedFrom + ' sync maintains this owner. Change it in that sync.'}>
                          {qhOwnTeamName(eff.team)} <span className="qh-muted">synced from {ovr.syncedFrom}</span></span>
                      : <>
                          <span className={'qh-owndb-pick' + (ovr ? '' : ' is-inherited')}>
                            <MxCombo ariaLabel={'Owner of ' + row.database} disabled={busy}
                              value={ovr && ovr.team ? String(ovr.team.id) : QH_OWN_CONN} placeholder={connOwnerOpt}
                              options={dbOpts} onPick={v => pickDb(row.database, v, ovr)} />
                          </span>
                          {ovr && <button type="button" className="qh-btn qh-btn-ghost qh-btn-sm qh-owndb-back" disabled={busy} onClick={() => run(qhApi.adminRemoveDatabaseOwner(conn.id, row.database), row.database)}>Use the connection owner</button>}
                        </>}
                    {rm && <span className={'qh-owndb-said' + (rm.ok ? ' is-ok' : ' is-bad')} role="status">{rm.text}</span>}
                  </div>
                </div>
              );
            })}
          </div>
          <div className="qh-field-lbl">Approvers through ownership</div>
          <div className="qh-owner-list">
            {(data.approvers || []).length === 0
              ? <div className="qh-muted">None. Only admins approve requests to {conn.name}.</div>
              : data.approvers.map((a, i) => (
                <div key={a.name + '|' + (a.database || '') + '|' + i} className="qh-owner-row">
                  {a.name}{' '}<TierBadge tier={a.maxTier} sm />{' '}<span className="qh-muted qh-own-scope">{qhApproverScope(a)}</span>
                </div>))}
          </div>
          {msg && <div className={'qh-expiry' + (msg.ok ? '' : ' is-exp')} role="status">{msg.text}</div>}
          {msg && (msg.warnings || []).map((w, i) => <div key={i} className="qh-expiry is-soon" role="alert">{w}</div>)}
        </>)}
      </div>
      <div className="qh-modal-foot">
        <button className="qh-btn qh-btn-ghost" onClick={onDone} disabled={busy}>Close</button>
      </div>
    </QhModal>
  );
}

// The last periodic check of a connection (2026-10-23). `health` is
// {ok, checkedAt, failingSince, error} or null. Null means there is no stored
// answer: the check is off, it skips this engine, or it has not run yet.
function connHealthState(h) {
  if (!h) return { kind: 'none', text: 'Not checked', title: 'No check result. The periodic check is off, it skips this engine, or it has not run yet.' };
  const at = h.checkedAt ? ' Last check ' + qhAgo(h.checkedAt) + '.' : '';
  if (h.ok) return { kind: 'ok', text: 'Healthy', title: 'The last check connected.' + at };
  return { kind: 'bad', text: h.failingSince ? 'Failing since ' + qhAgo(h.failingSince) : 'Failing',
    title: 'The last check could not connect.' + (h.failingSince ? ' Failing since ' + new Date(h.failingSince).toLocaleString() + '.' : '') + at };
}
const connFailing = (c) => !c.deleted && !!c.health && !c.health.ok;
// The red banner above the connection table (2026-10-24). It names up to
// three failing connections and the oldest "failing since" among them.
function connBannerSay(failing) {
  const n = failing.length;
  if (!n) return null;
  const since = failing.map(c => c.health && c.health.failingSince).filter(Boolean).sort()[0];
  const names = failing.slice(0, 3).map(c => c.name).join(', ') + (n > 3 ? ' and ' + (n - 3) + ' more' : '');
  return (n === 1 ? '1 connection is failing.' : n + ' connections are failing.') + (since ? ' Failing since ' + qhAgo(since) + '.' : '') + ' ' + names + '.';
}
// The chip, and the error behind a disclosure. The server scrubs the error.
// It renders as text, never as HTML.
// The Databases cell keeps the row short: a count and the first names. The
// toggle opens a grid under the row, one line per database, with the catalog's
// numbers. `rows` and `bytes` are planner estimates from the last catalog sync.
const CONN_DB_PEEK = 3;
function connDbBytes(b) {
  if (b == null) return '—';
  const u = ['B', 'KB', 'MB', 'GB', 'TB']; let n = b, i = 0;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return (i && n < 10 ? n.toFixed(1) : Math.round(n)) + ' ' + u[i];
}
function connDbCount(n) {
  if (n == null) return '—';
  if (n >= 1e9) return (n / 1e9).toFixed(1) + 'B';
  if (n >= 1e6) return (n / 1e6).toFixed(1) + 'M';
  if (n >= 1e3) return (n / 1e3).toFixed(1) + 'K';
  return String(n);
}
function ConnDbCell({ c, open, onToggle }) {
  const dbs = c.databases || [];
  if (!dbs.length) return <span className="qh-muted">—</span>;
  if (dbs.length <= 2) {
    // Two databases or fewer have no grid, so each chip names its owner on hover.
    return <div className="qh-conn-dbcell">{dbs.map(d => <span key={d.id} className="qh-dbchip" title={c.replicaOf ? undefined : 'Owner: ' + qhDbOwnerText(qhDbEffectiveOwner(c, d.name))}>{d.name}{d.tier && <TierBadge tier={d.tier} sm />}</span>)}</div>;
  }
  const peek = dbs.slice(0, CONN_DB_PEEK).map(d => d.name).join(', ') + (dbs.length > CONN_DB_PEEK ? ', …' : '');
  return (
    <div className="qh-conn-dbsum">
      <button type="button" className="qh-conn-dbtoggle" aria-expanded={open} onClick={onToggle}>
        <span className="qh-conn-dbcaret" aria-hidden="true">{open ? '▾' : '▸'}</span>{dbs.length} databases
      </button>
      <div className="qh-muted qh-mono qh-conn-dbpeek" title={dbs.map(d => d.name).join(', ')}>{peek}</div>
    </div>
  );
}
// The database grid of one connection (the standard table, 2026-12-02). It
// opens sorted by name, so a header click on Database only turns the order.
// Owner (2026-12-04): the override team, or the inherited connection owner in
// muted text. The rows carry `_owner`, so the column filter and sort read the
// same text that the cell shows.
const CONN_DB_COLS = [
  { key: 'name', label: 'Database', filter: 'text', sort: 'text', value: d => d.name },
  { key: 'owner', label: 'Owner', filter: 'values', sort: 'text', value: d => d._owner },
  { key: 'tables', label: 'Tables', sort: 'number', value: d => d.tables, thClass: 'qh-tright' },
  { key: 'rows', label: 'Rows (est.)', sort: 'number', value: d => d.rows, thClass: 'qh-tright' },
  { key: 'bytes', label: 'Size (est.)', sort: 'number', value: d => d.bytes, thClass: 'qh-tright' },
  { key: 'syncedAt', label: 'Catalog synced', sort: 'date', value: d => d.syncedAt },
];
function ConnDbGrid({ c }) {
  const dbT = useQhTable(CONN_DB_COLS, { defaultSort: { key: 'name', dir: 'asc' } });
  const all = (c.databases || []).map(d => {
    const eff = qhDbEffectiveOwner(c, d.name);
    return { ...d, _eff: eff, _owner: qhDbOwnerText(eff) };
  });
  const dbs = dbT.apply(all);
  return (
    <div className="qh-conn-dbgridwrap"><table className="qh-conn-dbgrid">
      <QhTableHead t={dbT} rows={all} />
      <tbody>
        {dbs.length === 0 && <QhTableNoMatch t={dbT} colSpan={CONN_DB_COLS.length} />}
        {dbs.map(d => (
        <tr key={d.id}>
          <td className="qh-mono">{d.name}{d.tier && <TierBadge tier={d.tier} sm />}</td>
          <td className={d._eff.inherited ? 'qh-muted' : ''} title={d._eff.inherited ? 'No override. The database follows the connection owner.' : 'Override. This team owns this database.'}>{d._owner}</td>
          <td className="qh-tright">{d.tables == null ? '—' : d.tables}</td>
          <td className="qh-tright">{connDbCount(d.rows)}</td>
          <td className="qh-tright">{connDbBytes(d.bytes)}</td>
          <td className="qh-muted" title={d.syncedAt || ''}>{d.syncedAt ? qhAgo(d.syncedAt) : 'not synced'}</td>
        </tr>))}
      </tbody>
    </table></div>
  );
}

function ConnHealth({ h }) {
  const s = connHealthState(h);
  return (
    <div className="qh-health-wrap">
      <span className={'qh-health is-' + s.kind} title={s.title}>{s.text}</span>
      {s.kind === 'bad' && h.error && (
        <details className="qh-health-err"><summary>Error</summary><div className="qh-health-errtext">{h.error}</div></details>
      )}
    </div>
  );
}
// A replica row says if automatic routing sends reads to it. `inRotation`
// comes from the server. It is null when the server could not read it: the
// row then falls back to the enabled switch, as before 2026-10-23.
function connRotation(c) {
  if (!c.replicaOf) return null;
  if (typeof c.inRotation !== 'boolean') return { on: !!c.enabled, title: c.enabled ? 'Enabled. QueryHub could not read the rotation.' : 'Disabled.' };
  if (c.inRotation) return { on: true, title: 'Automatic routing sends read-only queries on ' + c.replicaOf + ' here.' };
  return { on: false, title: c.enabled ? 'Enabled, but automatic routing sends no reads here. Routing is off, or the primary is not PostgreSQL.' : 'Disabled.' };
}

// `readOnly` (2026-10-23): the DBA level reads this list but changes nothing.
// It hides every write control. Test stays: the DBA level may run it.
// The columns of the connection list (the standard table, 2026-12-02). Each
// one reads what its cell shows. Status says "in rotation" or "out of
// rotation" for a replica. The select-all box is the head of the first column.
function qhAccConnStatus(c) {
  const rot = connRotation(c);
  return rot ? (rot.on ? 'in rotation' : 'out of rotation') : (c.enabled ? 'enabled' : 'disabled');
}
function qhAccConnCols(readOnly) {
  const owners = (c) => (c.replicaOf ? [] : (c.owners || []).map(o => o.displayName).filter(Boolean));
  // The text filter also finds a team that owns only a database override.
  const ownerText = (c) => owners(c).concat(c.replicaOf ? [] : (c.databaseOwners || []).map(o => qhOwnTeamName(o.team)).filter(Boolean));
  const cols = [
    { key: 'name', label: 'Connection', filter: 'text', sort: 'text', thClass: 'qh-cw-name',
      value: c => c.name, text: c => [c.name, c.host, c.env].filter(Boolean) },
    { key: 'owner', label: 'Owner', filter: 'values', sort: 'text', thClass: 'qh-cw-owner',
      value: c => owners(c)[0] || null, text: ownerText },
    { key: 'engine', label: 'Engine', filter: 'values', sort: 'text', thClass: 'qh-cw-engine', value: c => c.engine },
    { key: 'hosting', label: 'Provider', filter: 'values', sort: 'text', thClass: 'qh-cw-prov',
      value: c => (qhProvider(c) ? qhHosting(c) : 'untagged') },
    { key: 'enabled', label: 'Status', filter: 'values', sort: 'text', thClass: 'qh-cw-status', value: qhAccConnStatus },
    { key: 'dbs', label: 'Databases', filter: 'text', sort: 'number', thClass: 'qh-cw-dbs',
      value: c => (c.databases || []).length || null, text: c => (c.databases || []).map(d => d.name) },
    { key: 'actions', label: 'Actions', thClass: 'qh-tright' },
  ];
  return readOnly ? cols : [{ key: 'sel', label: '', thClass: 'qh-conn-selcol' }].concat(cols);
}

// ---------- Match a typed server name (2026-12-06) ----------
// With the request-access list off, a requester types the server name and
// QueryHub never looks it up for them. The card does the lookup:
// 1. One exact match shows in green, or in yellow when the connection is
//    disabled (enable it before Provision).
// 2. No single exact match: up to five similar connections, each with its
//    cloud (parsed from the host on the server) and a similarity score.
// 3. Any connection can be picked from the list of this screen, typed to
//    filter. A pick saves at once (POST .../match), no apply button.
// 4. No exact match: "Ask the requester" sends a Slack DM with an optional
//    message. The request stays open, and the card says when they were asked.
// The connection Provision grants on: the saved pick, else the exact match.
// The card shows the reason without the server and tier prefixes
// (`qhErReason`, qh-data.jsx since 2026-12-07: the inbox rows use it too).
function qhErTarget(er) {
  const m = er && er.match;
  if (!m) return null;
  return m.saved || m.exact || null;
}
function qhErProvisionWhy(er) {
  if (!er || !er.match) return '';
  const t = qhErTarget(er);
  if (!t) return 'Pick the connection first.';
  if (!t.enabled) return 'Enable ' + t.alias + ' first.';
  return '';
}
function EndpointMatch({ er, st, readOnly }) {
  const m = er.match;
  const [busy, setBusy] = React.useState(false);
  const [q, setQ] = React.useState('');
  const [asking, setAsking] = React.useState(false);
  const [msg, setMsg] = React.useState('');
  const [sending, setSending] = React.useState(false);
  if (!m) return null;
  const savedId = m.saved ? m.saved.id : null;
  const exact = m.exact;
  const pick = (ref) => {
    if (readOnly || busy) return;
    setBusy(true);
    Promise.resolve(st.matchEndpoint(er.id, ref)).catch(() => {}).finally(() => { setBusy(false); setQ(''); });
  };
  const row = (c, withScore) => (
    <button key={c.id} type="button" disabled={readOnly || busy || c.id === savedId}
      className={'qh-ermatch-row' + (c.id === savedId ? ' is-picked' : '') + (c.enabled ? '' : ' is-off')}
      aria-pressed={c.id === savedId} title={c.host || undefined} onClick={() => pick(c.id)}>
      <span className="qh-mono qh-ermatch-alias">{c.alias}</span>
      {c.provider && <span className="qh-ermatch-tag">{c.provider}</span>}
      {!c.enabled && <span className="qh-ermatch-tag is-off">disabled</span>}
      {c.hasDatabase === false && <span className="qh-ermatch-tag is-off">no {er.database}</span>}
      {withScore && c.score != null && <span className="qh-ermatch-score">{Math.round(c.score * 100)}%</span>}
      {c.id === savedId && <span className="qh-ermatch-saved">saved</span>}
    </button>
  );
  const term = q.trim().toLowerCase();
  const others = term ? (st.connections || []).filter(c =>
    ((c.name || '') + ' ' + (c.host || '')).toLowerCase().indexOf(term) >= 0).slice(0, 8) : [];
  const send = () => {
    if (sending) return;
    setSending(true);
    Promise.resolve(st.askEndpoint(er.id, msg.trim()))
      .then(() => { setAsking(false); setMsg(''); })
      .catch(() => {}).finally(() => setSending(false));
  };
  const target = qhErTarget(er);
  return (
    <div className="qh-ermatch">
      {exact && (
        <div className={'qh-ermatch-line ' + (exact.enabled ? 'is-exact' : 'is-warn')}>
          <span className="qh-ermatch-lbl">{exact.enabled ? 'Exact match' : 'Exact match, disabled'}</span>
          {row(exact, false)}
          {!exact.enabled && <span className="qh-ermatch-say">Enable it before you provision.</span>}
        </div>
      )}
      {m.saved && (!exact || m.saved.id !== exact.id) && (
        <div className={'qh-ermatch-line ' + (m.saved.enabled ? 'is-exact' : 'is-warn')}>
          <span className="qh-ermatch-lbl">Your pick</span>
          {row(m.saved, false)}
          {!m.saved.enabled && <span className="qh-ermatch-say">Enable it before you provision.</span>}
        </div>
      )}
      {!exact && m.candidates && m.candidates.length > 0 && (
        <div className="qh-ermatch-line">
          <span className="qh-ermatch-lbl">Similar connections</span>
          <div className="qh-ermatch-list">{m.candidates.filter(c => c.id !== savedId).map(c => row(c, true))}</div>
        </div>
      )}
      {!exact && !target && (!m.candidates || !m.candidates.length) && (
        <div className="qh-ermatch-line is-none"><span className="qh-ermatch-say">No connection looks like this name.</span></div>
      )}
      {!readOnly && (
        <div className="qh-ermatch-line">
          <input className="qh-input qh-ermatch-find" placeholder="Pick another connection: type to filter…" value={q}
            onChange={(e) => setQ(e.target.value)} aria-label="Pick another connection" />
          {others.length > 0 && <div className="qh-ermatch-list">{others.map(c => (
            <button key={c.name} type="button" className={'qh-ermatch-row' + (c.enabled === false ? ' is-off' : '')} disabled={busy}
              title={c.host || undefined} onClick={() => pick(c.name)}>
              <span className="qh-mono qh-ermatch-alias">{c.name}</span>
              {c.enabled === false && <span className="qh-ermatch-tag is-off">disabled</span>}
            </button>))}</div>}
          {term && !others.length && <span className="qh-ermatch-say">No connection matches “{q.trim()}”.</span>}
        </div>
      )}
      {!exact && (
        <div className="qh-ermatch-line">
          {er.askedAt && <span className="qh-ermatch-asked">Asked the requester {qhAgo(er.askedAt)}</span>}
          {!readOnly && !asking && <button type="button" className="qh-btn qh-btn-ghost qh-btn-sm" onClick={() => setAsking(true)}>{er.askedAt ? 'Ask again' : 'Ask the requester'}</button>}
          {!readOnly && asking && (
            <div className="qh-ermatch-ask">
              <textarea className="qh-input qh-textarea" rows="2" maxLength={1000} placeholder="Message (optional), e.g. Which cloud is it on?"
                value={msg} onChange={(e) => setMsg(e.target.value)} aria-label="Message to the requester" />
              <div className="qh-ermatch-ask-btns">
                <button type="button" className="qh-btn qh-btn-ghost qh-btn-sm" onClick={() => { setAsking(false); setMsg(''); }}>Cancel</button>
                <button type="button" className="qh-btn qh-btn-primary qh-btn-sm" disabled={sending} onClick={send}>{sending ? 'Sending…' : 'Send DM'}</button>
              </div>
              <span className="qh-ermatch-say">The request stays open.</span>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

// One pending access request, with its decision (2026-12-07: the detail of an
// Access row in Requests and approvals; it was a card on Connections before).
// "Access ends" opens on the server's default (`st.accessDefaultDays`, from
// GET /admin/endpoint-requests) and sends nothing while untouched, so the
// server applies the same default. "No end date" sends noEnd: the admin can
// still give a grant with no end. `readOnly` hides every control: only a
// super-admin decides an access request. `onDecided(id)` hides the row now.
function QhAccessRequestCard({ er, st, user, readOnly, onDecided }) {
  const act = 'dba.' + ((user && user.name) || '').split(' ')[0].toLowerCase();
  const accessDays = Math.floor(Number(st.accessDefaultDays)) >= 1 ? Math.floor(Number(st.accessDefaultDays)) : 90;
  const [end, setEnd] = React.useState(null);
  const endF = end || { ttl: String(accessDays), expDate: '' };
  const provision = () => {
    const f = end;
    const pick = !f ? null : f.ttl === 'none' ? { noEnd: true } : { expiresAt: expIso(f) };
    // An exact match the admin did not pick by hand is saved first, so that
    // Provision grants on it. The row goes away only when the server decided:
    // it refuses when another admin changed the connection meanwhile.
    const m = er.match;
    const seen = qhErTarget(er);
    const decide = () => Promise.resolve(st.decideEndpoint(er.id, true, act, pick, seen ? seen.id : null))
      .then(ok => { if (ok !== false && onDecided) onDecided(er.id); });
    if (!(m && m.exact && !m.saved && st.matchEndpoint)) { decide(); return; }
    Promise.resolve(st.matchEndpoint(er.id, m.exact.id)).then(decide).catch(() => {});
  };
  const deny = () => { st.decideEndpoint(er.id, false, act); onDecided && onDecided(er.id); };
  return (
    <div className="qh-ercard">
      <div className="qh-ercard-main">
        <div className="qh-ercard-top"><span className="qh-mono qh-ertarget" title={er.match ? 'Typed by the requester' : null}>{(er.match && er.match.typed) || er.server || '?'}/{er.database || 'all databases'}</span><TierBadge tier={er.tier} sm /><span className="qh-qcard-when">{qhAgo(er.requestedAt)}</span></div>
        <div className="qh-ercard-reason">{qhErReason(er.reason)}</div>
        {/* The requester arrives as a principal id here (there is no name
            on the endpoint-request row), so it is read as a name and the
            handle stays on `title`. */}
        <div className="qh-ercard-by">requested by <b title={qhIsHandleName(er.requester) ? er.requester : null}>{qhPersonName(er.requester)}</b></div>
        <EndpointMatch er={er} st={st} readOnly={readOnly} />
        {!readOnly && <label className="qh-ercard-end"><span>Access ends</span>
          <ExpiryPick f={endF} defaultDays={accessDays} onChange={p => setEnd({ ...endF, ...p })} /></label>}
      </div>
      {!readOnly && <div className="qh-ercard-actions">
        <button className="qh-btn qh-btn-danger qh-btn-sm" onClick={deny}>Deny</button>
        <button className="qh-btn qh-btn-primary qh-btn-sm" disabled={expBad(endF) || !!qhErProvisionWhy(er)} title={qhErProvisionWhy(er) || (expBad(endF) ? 'Pick an end date from today on.' : null)} onClick={provision}>Provision</button>
      </div>}
    </div>
  );
}

// The line that stands where a block of pending requests was (2026-12-07).
// Decisions happen in Requests and approvals only. The link opens it with the
// Kind filter set.
function QhInboxLink({ n, one, kind }) {
  const say = qhInboxLinkSay(n, one);
  if (!say) return null;
  return (
    <div className="qh-inbox-link" role="status">
      <span>{say}</span>
      <a className="qh-aempty-link" href={'#admin/inbox?kind=' + kind}>Open Requests and approvals</a>
    </div>
  );
}

function ConnectionsView({ st, user, readOnly }) {
  const pending = st.endpointReqs.filter(e => e.status === 'submitted');
  const [refreshing, setRefreshing] = React.useState(null);
  const [q, setQ] = React.useState('');
  const [envF, setEnvF] = React.useState('all');
  const [provF, setProvF] = React.useState('all');
  const [healthF, setHealthF] = React.useState('all');
  // No default client sort. The server orders by `enabled DESC, alias`, so
  // disabled targets arrive LAST and an alphabetical re-sort here would
  // silently undo that (CODE brief 2026-08-20 §5). A clicked header still
  // sorts — that is the admin asking, not the client second-guessing. The
  // standard table (2026-12-02) keeps this: it has no default sort, and the
  // third click returns to the order of the server.
  const connT = useQhTable(qhAccConnCols(readOnly));
  const [form, setForm] = React.useState(null);     // {mode, conn} while a modal is open
  const [testing, setTesting] = React.useState(null);
  const [tested, setTested] = React.useState({});   // alias -> last probe result
  // Bulk (CODE 2026-09-23 §6b): picked connection ids, the one-credential
  // panel, and what the server refused. The write is all or nothing, so a
  // refusal is a LIST, each line naming its connection.
  const [sel, setSel] = React.useState([]);
  const [bulk, setBulk] = React.useState(null);        // null | { enable, tier, username, password }
  const [bulkBusy, setBulkBusy] = React.useState(false);
  const [refused, setRefused] = React.useState(null);  // null | { body, list, msg }
  const allConns = st.connectionRows || st.connections || [];
  const selRows = allConns.filter(c => sel.indexOf(c.id) >= 0);
  const refusedNames = refused ? refused.list.map(x => x.connection) : [];
  const toggleSel = (id) => { setRefused(null); setSel(xs => xs.indexOf(id) >= 0 ? xs.filter(x => x !== id) : xs.concat([id])); };
  // Dry run first: the write changes all of them or none, so asking before
  // writing turns "nothing changed" into "these two would have stopped it" —
  // with a way on from there, instead of a toast.
  const runBulk = (body) => {
    if (bulkBusy || !selRows.length) return;
    setBulkBusy(true); setRefused(null);
    const req = { connections: selRows.map(c => c.name), ...body };
    st.bulkConnections({ ...req, dryRun: true })
      .then(() => st.bulkConnections({ ...req, dryRun: false }))
      .then(() => { setBulkBusy(false); setSel([]); setBulk(null); })
      .catch(e => { setBulkBusy(false); setRefused({ body, list: (e && e.refused) || [], msg: (e && e.message) || 'QueryHub changed nothing.' }); });
  };
  // Disable of the selection and of one connection ask in an inline row (2026-10-24).
  const [askBulk, setAskBulk] = React.useState(false);
  const [askConn, setAskConn] = React.useState(null);   // { id, kind: 'disable' | 'delete' }
  const [dbOpen, setDbOpen] = React.useState({});      // { [connectionId]: true } — Databases grid open
  const bulkDisable = () => { setAskConn(null); setAskBulk(b => !b); };
  const doBulkDisable = () => { setAskBulk(false); runBulk({ enabled: false }); };
  const connAskSay = (c, kind) => kind === 'delete'
    ? 'Delete “' + c.name + '”? If any query history or live grants still refer to it, QueryHub disables it and does not delete it.'
    : c.replicaOf
      ? 'Take “' + c.name + '” out of rotation? Read-only queries on ' + c.replicaOf + ' run on the primary until you enable it again. Nobody loses access.'
      : 'Disable “' + c.name + '”? Developers lose access to it until you enable it again. Running queries continue.';
  const askAbout = (c, kind) => { setAskBulk(false); setAskConn(x => (x && x.id === c.id && x.kind === kind ? null : { id: c.id, kind })); };
  const bulkCredSave = () => {
    const b = bulk;
    if (!b || !b.username.trim() || !b.password) return;
    runBulk({ ...(b.enable ? { enabled: true } : {}), credentials: { [b.tier]: { username: b.username.trim(), password: b.password } } });
  };
  const refreshSchema = (c) => {
    if (refreshing) return;
    setRefreshing(c.id);
    qhApi.adminSchemaRefresh(c.id)
      .then(r => { const n = r.tables || 0; st.pushToast && st.pushToast('Refreshed ' + n + ' table' + (n === 1 ? '' : 's') + ' on ' + c.name + '.'); })
      .catch(e => st.pushToast && st.pushToast((e && e.message) || ("Couldn't refresh " + c.name + "'s schema.")))
      .finally(() => setRefreshing(null));
  };
  // Probe the STORED credential. Answers ok:false rather than rejecting when
  // the target refuses, so the failure path is the toast, not the catch.
  const testConnection = (c) => {
    if (testing) return;
    setTesting(c.id);
    qhApi.adminTestConnection(c.id)
      .then(r => {
        setTested(t => ({ ...t, [c.id]: r }));
        st.pushToast && st.pushToast(r && r.ok
          ? ('Connected to ' + c.name + (r.serverVersion ? ' · server ' + r.serverVersion : '') + (r.latencyMs != null ? ' · ' + r.latencyMs + ' ms' : ''))
          : (c.name + ' — ' + ((r && r.error) || 'could not connect.')));
      })
      .catch(e => st.pushToast && st.pushToast((e && e.message) || ("Couldn't test " + c.name + '.')))
      .finally(() => setTesting(null));
  };
  // "Test again" on the banner: the stored-credential test for every failing
  // connection, one after the other. The same route as the row button.
  const [retrying, setRetrying] = React.useState(false);
  const retryFailing = () => {
    const list = allConns.filter(connFailing);
    if (retrying || !list.length) return;
    setRetrying(true);
    list.reduce((p, c) => p.then(() => qhApi.adminTestConnection(c.id)
      .then(r => setTested(t => ({ ...t, [c.id]: r })))
      .catch(() => {})), Promise.resolve())
      .then(() => { setRetrying(false); st.pushToast && st.pushToast('Tested ' + list.length + ' failing connection' + (list.length === 1 ? '' : 's') + '. The result shows on each row.'); });
  };
  const toggleEnabled = (c) => {
    // Disabling pulls a target out of every picker mid-flight, so it asks
    // first; enabling is the reversible direction and does not.
    if (c.enabled) { askAbout(c, 'disable'); return; }
    st.setConnectionEnabled(c.id, !c.enabled);
  };
  const removeConnection = (c) => askAbout(c, 'delete');
  return (
    <div className="qh-apad">
      <div className="qh-aview-head">
        <div><div className="qh-aview-title">Connections</div><div className="qh-aview-sub">The servers QueryHub can reach.</div></div>
        {!readOnly && <button className="qh-btn qh-btn-primary qh-btn-sm" onClick={() => setForm({ mode: 'create', conn: null })}><AIcon.plus />Add connection</button>}
      </div>
      {!readOnly && form && form.mode === 'owners' && <ConnOwnersForm st={st} conn={form.conn} onDone={() => setForm(null)} />}
      {!readOnly && form && form.mode !== 'owners' && <ConnectionForm st={st} init={form.conn} mode={form.mode} canSuper={!!(user && user.role === 'super')} onDone={() => setForm(null)} />}

      {allConns.some(connFailing) && (
        <div className="qh-connbanner" role="alert">
          <span className="qh-connbanner-say">{connBannerSay(allConns.filter(connFailing))}</span>
          <button className="qh-btn qh-btn-ghost qh-btn-sm qh-connbanner-btn" disabled={retrying} onClick={retryFailing}>{retrying ? 'Testing…' : 'Test again'}</button>
        </div>
      )}

      {/* Access requests are decided in Requests and approvals (2026-12-07). */}
      <QhInboxLink n={pending.length} one="access request" kind="access" />

      <div className="qh-section-label">Registered connections · {allConns.filter(c => !c.replicaOf).length}{allConns.some(c => c.replicaOf) ? <span className="qh-muted"> · {allConns.filter(c => c.replicaOf).length} read replica{allConns.filter(c => c.replicaOf).length === 1 ? '' : 's'}</span> : null}</div>
      <div className="qh-conn-controls">
        <div className="qh-search sm">
          <svg className="qh-search-ic" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round"><circle cx="11" cy="11" r="7"/><path d="M21 21l-4.3-4.3"/></svg>
          <input className="qh-search-in" placeholder="Filter by name, engine or database…" value={q} onChange={e => setQ(e.target.value)} />
          {q && <button className="qh-search-x" onMouseDown={e => { e.preventDefault(); setQ(''); }} aria-label="Clear"><svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round"><path d="M6 6l12 12M18 6L6 18"/></svg></button>}
        </div>
        <div className="qh-seg qh-seg-sm">
          {[['all', 'All'], ['production', 'Production'], ['staging', 'Staging']].map(([v, l]) => <button key={v} className={'qh-seg-opt' + (envF === v ? ' is-active' : '')} onClick={() => setEnvF(v)}>{l}</button>)}
        </div>
        {/* Which cloud runs it. 'Untagged' is a filter of its own, because the
            registry gap is the thing an admin needs to find and close. */}
        <div className="qh-seg qh-seg-sm">
          {[['all', 'Any host'], ...Object.keys(QH_PROVIDERS).map(id => [id, QH_PROVIDERS[id].label]), ['none', 'Untagged']].map(([v, l]) => (
            <button key={v} className={'qh-seg-opt' + (provF === v ? ' is-active' : '')} onClick={() => setProvF(v)}>
              {QH_PROVIDERS[v] && <img className="qh-prov-logo" src={qhProviderLogo(v)} alt="" draggable={false} />}{l}
            </button>
          ))}
        </div>
        {/* The last periodic check. "Failing" is the list an admin opens this
            screen for after an alert. */}
        <div className="qh-seg qh-seg-sm">
          {[['all', 'Any health'], ['failing', 'Failing']].map(([v, l]) => (
            <button key={v} className={'qh-seg-opt' + (healthF === v ? ' is-active' : '')} onClick={() => setHealthF(v)}>{l}{v === 'failing' && <span className="qh-mxseg-n">{allConns.filter(connFailing).length}</span>}</button>
          ))}
        </div>
      </div>
      {(() => {
        const rowsBar = allConns
          .filter(c => envF === 'all' || c.env === envF)
          .filter(c => provF === 'all' || (provF === 'none' ? !qhProvider(c) : qhTags(c).provider === provF))
          .filter(c => healthF === 'all' || connFailing(c))
          .filter(c => { const t = q.trim().toLowerCase(); if (!t) return true; return (c.name + ' ' + c.engine + ' ' + (c.host || '') + ' ' + qhHostingFull(c) + ' ' + (c.databases || []).map(d => d.name).join(' ') + ' ' + (c.owners || []).map(o => o.displayName + ' ' + o.name).join(' ')).toLowerCase().includes(t); })
          ;
        // The column filters and the sort, on the list the bar above keeps.
        const rows0 = connT.apply(rowsBar);
        // A deleted connection (its instance no longer exists, migration 139)
        // is listed LAST, under its own heading, whatever the sort: it is kept
        // for the record, cannot be enabled, and is never selectable.
        const gone = rows0.filter(c => c.deleted);
        const live = rows0.filter(c => !c.deleted);
        // A replica sits UNDER its primary (CODE 2026-09-23 (e)), whatever the
        // sort: it has no identity of its own anyone queries by. A replica whose
        // primary the filter hid stays in place, standalone, so it is not lost.
        const shown = new Set(live.map(c => c.name));
        const rows = [];
        live.forEach(c => {
          if (c.replicaOf && shown.has(c.replicaOf)) return;
          rows.push(c);
          live.filter(r => r.replicaOf === c.name).forEach(r => rows.push(r));
        });
        const vis = rows.map(c => c.id);
        const allOn = vis.length > 0 && vis.every(id => sel.indexOf(id) >= 0);
        const someOn = !allOn && vis.some(id => sel.indexOf(id) >= 0);
        const hidden = sel.filter(id => vis.indexOf(id) < 0).length;
        const credWord = bulk ? { ro: 'read-only', rw: 'read/write', ddl: 'DDL' }[bulk.tier] : '';
        const had = bulk ? selRows.filter(c => { const k = (c.credentials || {})[bulk.tier]; return k && k.configured && !k.placeholder; }).length : 0;
        const nSel = selRows.length;
        const nCols = readOnly ? 7 : 8;
        return (
          <>
          {sel.length > 0 && (
            <div className="qh-connbulk">
              <div className="qh-connbulk-bar">
                <span className="qh-connbulk-n">{sel.length} selected{hidden ? ' · ' + hidden + ' hidden by the filter' : ''}</span>
                <div className="qh-flex1" />
                <button className="qh-btn qh-btn-ghost qh-btn-sm" disabled={bulkBusy} onClick={() => { setBulk(null); runBulk({ enabled: true }); }}>Enable</button>
                <button className="qh-btn qh-btn-ghost qh-btn-sm" disabled={bulkBusy} aria-expanded={askBulk} onClick={() => { setBulk(null); bulkDisable(); }}>Disable</button>
                <button className="qh-btn qh-btn-ghost qh-btn-sm" disabled={bulkBusy} onClick={() => { setRefused(null); setBulk({ enable: false, tier: 'ro', username: '', password: '' }); }}>Set a credential…</button>
                <button className="qh-btn qh-btn-ghost qh-btn-sm" disabled={bulkBusy} onClick={() => { setSel([]); setBulk(null); setRefused(null); setAskBulk(false); }}>Clear</button>
                {bulkBusy && <span className="qh-spin" />}
              </div>
              {askBulk && <InlineConfirm say={'Disable ' + selRows.length + ' connection' + (selRows.length === 1 ? '' : 's') + '? Developers lose access to them until you enable them again. Running queries continue.'}
                cancelLabel="Keep enabled" confirmLabel="Disable" danger busy={bulkBusy} onCancel={() => setAskBulk(false)} onConfirm={doBulkDisable} />}
              {refused && (
                <div className="qh-connbulk-refused" role="alert">
                  <div className="qh-connbulk-refused-h">{refused.list.length ? 'QueryHub changed nothing. The server would refuse ' + refused.list.length + ' of ' + nSel + ':' : refused.msg}</div>
                  {refused.list.map(x => <div key={x.connection} className="qh-connbulk-refused-row"><b className="qh-mono">{x.connection}</b> — {x.reason}</div>)}
                  {refused.list.length > 0 && (
                    <div className="qh-connbulk-acts">
                      {refused.list.length < nSel && <button className="qh-btn qh-btn-ghost qh-btn-sm" onClick={() => { setSel(xs => xs.filter(id => { const c = allConns.find(x => x.id === id); return !c || refusedNames.indexOf(c.name) < 0; })); setRefused(null); }}>Leave {refused.list.length === 1 ? 'it' : 'those ' + refused.list.length} out</button>}
                      {refused.body.enabled === true && !refused.body.credentials && <button className="qh-btn qh-btn-ghost qh-btn-sm" onClick={() => { setRefused(null); setBulk({ enable: true, tier: 'ro', username: '', password: '' }); }}>Set one read-only credential, then enable</button>}
                    </div>
                  )}
                </div>
              )}
              {bulk && (
                <div className="qh-connbulk-cred">
                  <div className="qh-connbulk-cred-row">
                    {bulk.enable
                      ? <span className="qh-rolefield-l">Read-only credential</span>
                      : <div className="qh-seg qh-seg-sm">{[['ro', 'Read-only'], ['rw', 'Read/write'], ['ddl', 'Schema change']].map(([t, l]) => <button key={t} className={'qh-seg-opt' + (bulk.tier === t ? ' is-active' : '')} onClick={() => setBulk({ ...bulk, tier: t })}>{l}</button>)}</div>}
                    <input className="qh-input qh-input-sm" placeholder="username" autoComplete="off" autoFocus value={bulk.username} onChange={e => setBulk({ ...bulk, username: e.target.value })} />
                    <input className="qh-input qh-input-sm" type="password" placeholder="password" autoComplete="new-password" value={bulk.password} onChange={e => setBulk({ ...bulk, password: e.target.value })} />
                  </div>
                  {/* The consequence, said before Save: ONE credential lands on every
                      selected connection, including the ones that already had one. */}
                  <div className="qh-connbulk-say">Sets the {credWord} credential on <b>{nSel} connection{nSel === 1 ? '' : 's'}</b>{had ? <>, replacing the one {had === nSel ? (nSel === 1 ? 'it has' : 'each has') : <><b>{had}</b> of them have</>} now</> : ''}{bulk.enable ? ', then enables them' : ''}. Stored encrypted and never shown again.</div>
                  <div className="qh-connbulk-acts">
                    <button className="qh-btn qh-btn-ghost qh-btn-sm" onClick={() => setBulk(null)} disabled={bulkBusy}>Cancel</button>
                    <button className="qh-btn qh-btn-primary qh-btn-sm" disabled={bulkBusy || !bulk.username.trim() || !bulk.password} onClick={bulkCredSave}>{(bulk.enable ? 'Set and enable ' : 'Set on ') + nSel}</button>
                  </div>
                </div>
              )}
            </div>
          )}
          <QhTableNote t={connT} shown={rows0.length} total={rowsBar.length} noun="connections" />
          <div className="qh-tablewrap">
          <table className="qh-atable qh-conntable qh-acttable">
            <QhTableHead t={readOnly ? connT : { ...connT, cols: connT.cols.map(col => (col.key !== 'sel' ? col : { ...col, head:
              <ConnCheck on={allOn} some={someOn} label={allOn ? 'Deselect every connection shown' : 'Select all ' + vis.length + ' connections shown'} onChange={() => { setRefused(null); setSel(xs => allOn ? xs.filter(id => vis.indexOf(id) < 0) : [...new Set(xs.concat(vis))]); }} /> })) }} rows={rowsBar} />
            <tbody>
              {rows.map(c => {
                const probe = tested[c.id];
                return (
                <React.Fragment key={c.id}>
                <tr className={(sel.indexOf(c.id) >= 0 ? 'is-sel' : '') + (refusedNames.indexOf(c.name) >= 0 ? ' is-refused' : '') + (c.replicaOf ? ' is-replica' : '')}>
                  {!readOnly && <td className="qh-conn-selcol"><ConnCheck on={sel.indexOf(c.id) >= 0} onChange={() => toggleSel(c.id)} label={'Select ' + c.name} /></td>}
                  <td className="qh-conn-name-td"><div className="qh-conn-namecell"><img className="qh-engine-logo" src={qhEngineLogo(c)} alt="" draggable={false} /><b title={c.name}>{c.name}</b><span className={'qh-envtag env-' + c.env}>{c.env}</span></div>{c.host && <div className="qh-muted qh-mono qh-conn-host" title={c.host + ':' + c.port + '/' + c.defaultDatabase} style={{ fontSize: 11.5 }}>{c.host}:{c.port}/{c.defaultDatabase}</div>}{!c.replicaOf && c.superAdminOnly && <span className="qh-sao-chip" title="Only super-admins, and grants that name this connection, reach it.">super-admin only</span>}{!c.replicaOf && c.aiAllowed === false && <span className="qh-aimcp-off" title="The AI assistant cannot read this connection's tables.">AI off</span>}{!c.replicaOf && c.mcpAllowed === false && <span className="qh-aimcp-off" title="MCP clients cannot see or query this connection.">MCP off</span>}</td>
                  {/* Owner: the owner teams, each with its lead below. The lead of
                      each owner team approves requests to this connection. A
                      replica follows its primary, so it shows no owner. */}
                  <td className="qh-conn-ownertd">
                    {c.replicaOf
                      ? <span className="qh-muted">—</span>
                      : (() => { const ol = qhConnOwnerLabel(c); return (<>
                        {ol.owners.length
                          ? ol.owners.map(o => <div key={o.id} className="qh-conn-owner" title="The lead of this team approves requests to the databases that this team owns."><b>{o.displayName}</b>{(o.leads || []).length > 0 && <div className="qh-muted qh-conn-owner-lead">{o.leads.join(', ')}</div>}</div>)
                          : <span className="qh-expiry is-soon" title="No team owns this connection. Only admins approve requests to its databases that have no owner team.">No owner</span>}
                        {ol.owners.length > 1 && <div className="qh-expiry is-soon" title="A connection has one owner team. Open Owners and pick one.">Two owner teams</div>}
                        {ol.overrides > 0 && <div className="qh-muted qh-conn-ovr" title={ol.title}>{ol.more}</div>}
                      </>); })()}
                  </td>
                  {/* Engine over hosting in ONE column, and the environment beside
                      the name: seven columns plus pinned actions were ~400px wider
                      than the panel, so Databases sat under the actions. The
                      account and custom tags stay on the hover. */}
                  <td className="qh-conn-engtd"><div className="qh-conn-eng">{c.engine}</div></td>
                  <td className="qh-conn-provtd">
                    {qhProvider(c)
                      ? <div className="qh-conn-namecell qh-hostcell" title={qhHostingFull(c)}><img className="qh-prov-logo" src={qhProviderLogo(qhTags(c).provider)} alt="" draggable={false} />{qhHosting(c)}</div>
                      : <span className="qh-expiry is-soon" title="No provider tag — nothing here says where this server runs.">untagged</span>}
                  </td>
                  {/* `qh-expiry` is the table's existing "state worth
                      noticing" text: neutral normally, red for is-exp, amber
                      for is-soon. A disabled connection is the row you want
                      to spot, and unset or placeholder credentials are the
                      reason it usually cannot be enabled yet. */}
                  <td>
                    {/* A replica runs on its primary's login, so it has no
                        credential to be missing; "enabled" means "in rotation". */}
                    {(() => { const rot = connRotation(c); return (
                      <span className={'qh-expiry' + (c.enabled ? '' : ' is-exp')} title={rot ? rot.title : undefined}>{rot ? (rot.on ? 'in rotation' : 'out of rotation') : (c.enabled ? 'enabled' : 'disabled')}</span>); })()}
                    {c.replicaOf
                      ? <div className="qh-replica-chip" title={'Read-only queries on ' + c.replicaOf + ' can run here. It uses ' + c.replicaOf + '’s login, and nobody picks it by name.'}>Replica of {c.replicaOf}</div>
                      : credNote(c) && <div className="qh-expiry is-soon">{credNote(c)}</div>}
                    <ConnHealth h={c.health} />
                  </td>
                  <td className="qh-conn-dbtd"><ConnDbCell c={c} open={!!dbOpen[c.id]} onToggle={() => setDbOpen(o => ({ ...o, [c.id]: !o[c.id] }))} /></td>
                  <td className="qh-tright"><div className="qh-rowacts">
                    {/* The last answer, in its colour (operator, CODE 2026-09-23 §6a):
                        green with the latency, red with the error on hover. Still a
                        button — pressing it tests again. */}
                    <button className={'qh-rowbtn qh-testbtn' + (probe && testing !== c.id ? (probe.ok ? ' is-ok' : ' is-bad') : '')} disabled={testing === c.id} onClick={() => testConnection(c)}
                      title={probe ? (probe.ok ? 'Connected' + (probe.serverVersion ? ' · server ' + probe.serverVersion : '') + ' — press to test again' : 'Could not connect — ' + (probe.error || 'unknown error') + ' — press to test again') : 'Open one connection with the stored read-only credential'}>
                      {testing === c.id ? <span className="qh-spin" /> : probe ? (probe.ok ? <>{CONN_TEST_ICON.ok}{probe.latencyMs != null ? 'OK · ' + probe.latencyMs + ' ms' : 'OK'}</> : <>{CONN_TEST_ICON.bad}Failed</>) : 'Test'}
                    </button>
                    {!readOnly && <button className="qh-rowbtn" onClick={() => setForm({ mode: 'edit', conn: c })}><AIcon.edit />Edit</button>}
                    {/* Six buttons per row made the pinned actions column wider than
                        the Databases column it sat on top of. The two used most stay
                        out; the rest are one click further, in the row's menu. */}
                    {!readOnly && <ConnRowMenu busy={refreshing === c.id} items={[
                      !c.replicaOf && { label: 'Rotate credentials', on: () => setForm({ mode: 'rotate', conn: c }) },
                      !c.replicaOf && { label: 'Owners', on: () => setForm({ mode: 'owners', conn: c }) },
                      { label: c.replicaOf ? (c.enabled ? 'Take out of rotation' : 'Put back in rotation') : (c.enabled ? 'Disable' : 'Enable'), on: () => toggleEnabled(c) },
                      { label: 'Refresh schema', hint: 'otherwise hourly', on: () => refreshSchema(c) },
                      { label: 'Delete', danger: true, on: () => removeConnection(c) },
                    ].filter(Boolean)} />}
                  </div></td>
                </tr>
                {dbOpen[c.id] && (c.databases || []).length > 2 && <tr className="qh-conn-dbrow"><td colSpan={nCols}><ConnDbGrid c={c} /></td></tr>}
                {askConn && askConn.id === c.id && <tr className="qh-editrow qh-revokerow"><td colSpan={nCols}>
                  <InlineConfirm say={connAskSay(c, askConn.kind)} danger
                    cancelLabel={askConn.kind === 'delete' ? 'Keep' : 'Keep enabled'} confirmLabel={askConn.kind === 'delete' ? 'Delete connection' : 'Disable'}
                    onCancel={() => setAskConn(null)}
                    onConfirm={() => { const k = askConn.kind; setAskConn(null); if (k === 'delete') st.removeConnection(c.id); else st.setConnectionEnabled(c.id, !c.enabled); }} />
                </td></tr>}
                </React.Fragment>
                );
              })}
              {gone.length > 0 && <tr><td colSpan={nCols} className="qh-conn-empty">Deleted. The instance does not exist now. QueryHub keeps the row for the record. You cannot enable it.</td></tr>}
              {gone.map(c => (
                <tr key={c.id} className="is-deleted">
                  {!readOnly && <td className="qh-conn-selcol" />}
                  <td className="qh-conn-name-td"><div className="qh-conn-namecell"><img className="qh-engine-logo" src={qhEngineLogo(c)} alt="" draggable={false} /><b title={c.name}>{c.name}</b></div></td>
                  <td className="qh-conn-ownertd" />
                  <td className="qh-conn-engtd"><div className="qh-conn-eng">{c.engine}</div></td>
                  <td className="qh-conn-provtd">
                    {qhProvider(c) && <div className="qh-conn-namecell qh-hostcell" title={qhHostingFull(c)}><img className="qh-prov-logo" src={qhProviderLogo(qhTags(c).provider)} alt="" draggable={false} />{qhHosting(c)}</div>}
                  </td>
                  <td>
                    <span className="qh-expiry is-exp" title={c.deletedReason || 'The instance no longer exists.'}>deleted</span>
                    {c.deletedAt && <div className="qh-expiry" title={c.deletedReason || ''}>{String(c.deletedAt).slice(0, 10)}</div>}
                  </td>
                  <td />
                  <td className="qh-tright" />
                </tr>
              ))}
              {rowsBar.length === 0 && <tr><td colSpan={nCols} className="qh-conn-empty">No connections match your filter.</td></tr>}
              {rowsBar.length > 0 && rows.length === 0 && gone.length === 0 && <QhTableNoMatch t={connT} colSpan={nCols} />}
            </tbody>
          </table>
          </div>
          </>
        );
      })()}
    </div>
  );
}

// ---------- Add person dialog (2026-11-13) ----------
// A team chooser that takes more than one team: type to filter, Enter or a click
// adds a chip. `value` is a list of team ids.
function TeamMultiPick({ teams, value, onChange }) {
  const [q, setQ] = useAcc('');
  const [open, setOpen] = useAcc(false);
  const [hi, setHi] = useAcc(0);
  const wrapRef = qhUseDismiss(open, () => setOpen(false));
  const chosen = value || [];
  const fold = qhFoldText;
  const term = fold(q).trim();
  const opts = (teams || []).filter(t => chosen.indexOf(t.id) < 0 && (!term || fold(t.name).indexOf(term) >= 0)).slice(0, 12);
  const count = (t) => (t.memberCount != null ? t.memberCount : (t.members || []).length);
  // The list closes after a pick (Enter or a click) and the text clears.
  const add = (t) => { if (!t) return; onChange([...chosen, t.id]); setQ(''); setHi(0); setOpen(false); };
  const nameOf = (id) => ((teams || []).find(t => t.id === id) || { name: String(id) }).name;
  // "Team One (Lead Name)": several leads are joined with ", ", no lead means no ().
  const labelOf = (t) => {
    const leads = ((t && t.leads) || []).map(l => (l && typeof l === 'object' ? (l.name || l.id) : l)).filter(Boolean);
    return t.name + (leads.length ? ' (' + leads.join(', ') + ')' : '');
  };
  const chipLabel = (id) => { const t = (teams || []).find(x => x.id === id); return t ? labelOf(t) : String(id); };
  return (
    <div className="qh-addp-teampick" ref={wrapRef}>
      {chosen.length > 0 && (
        <div className="qh-addp-chips" style={{ marginBottom: 6 }}>
          {chosen.map(id => (
            <span key={id} className="qh-addp-chip" data-team-chip={id}>{chipLabel(id)}
              <button type="button" aria-label={'Remove team ' + nameOf(id)} onClick={() => onChange(chosen.filter(x => x !== id))}>{'×'}</button>
            </span>
          ))}
        </div>
      )}
      <input className="qh-input qh-addp-team-in" placeholder="Add a team: type a name" value={q}
        onFocus={() => setOpen(true)}
        onChange={e => { setQ(e.target.value); setOpen(true); setHi(0); }}
        onKeyDown={e => {
          const n = opts.length;
          if (e.key === 'ArrowDown') { e.preventDefault(); setOpen(true); setHi(h => (n ? (h + 1) % n : 0)); }
          else if (e.key === 'ArrowUp') { e.preventDefault(); setHi(h => (n ? (h + n - 1) % n : 0)); }
          else if (e.key === 'Enter') { e.preventDefault(); add(opts[hi]); }
          else if (e.key === 'Escape') { if (open) { e.preventDefault(); e.stopPropagation(); setOpen(false); } }
        }} />
      {open && (
        <div className="qh-addp-pop">
          {opts.map((t, i) => (
            <button type="button" key={t.id} className={'qh-addp-teamopt' + (i === hi ? ' is-hi' : '')}
              onMouseEnter={() => setHi(i)} onMouseDown={e => { e.preventDefault(); add(t); }}>
              <span>{labelOf(t)}</span><span>{count(t)} member{count(t) === 1 ? '' : 's'}</span>
            </button>
          ))}
          {!opts.length && <div className="qh-pcombo-none">{term ? 'No team matches.' : 'No more teams to add.'}</div>}
        </div>
      )}
    </div>
  );
}

// A small segmented choice for the Add person dialog. `options` is [[value, label]].
function AddpSeg({ options, value, onChange, label, cls }) {
  return (
    <div className={'qh-seg qh-seg-sm ' + (cls || '')} role="group" aria-label={label}>
      {options.map(([v, l]) => (
        <button key={v} type="button" data-v={v} aria-pressed={value === v} className={'qh-seg-opt' + (value === v ? ' is-active' : '')}
          onClick={() => onChange(v)}>{l}</button>
      ))}
    </div>
  );
}

// Databases of one connection as an autocomplete with chips. Nothing chosen
// means every database. `conn.databases` is a list of { id, name }.
function AddpDbPick({ conn, value, onChange }) {
  const [q, setQ] = useAcc('');
  const [open, setOpen] = useAcc(false);
  const [hi, setHi] = useAcc(0);
  const wrapRef = qhUseDismiss(open, () => setOpen(false));
  const chosen = value || [];
  const all = (conn && conn.databases) || [];
  const term = qhFoldText(q).trim();
  const opts = all.filter(d => chosen.indexOf(d.id) < 0 && (!term || qhFoldText(d.name).indexOf(term) >= 0)).slice(0, 12);
  const add = (d) => { if (!d) return; onChange([...chosen, d.id]); setQ(''); setHi(0); setOpen(false); };
  const nameOf = (id) => (all.find(d => d.id === id) || { name: id }).name;
  return (
    <div className="qh-addp-dbpick" ref={wrapRef}>
      {chosen.length > 0 && (
        <div className="qh-addp-chips" style={{ marginBottom: 6 }}>
          {chosen.map(id => (
            <span key={id} className="qh-addp-chip" data-db-chip={id}>{nameOf(id)}
              <button type="button" aria-label={'Remove database ' + nameOf(id)} onClick={() => onChange(chosen.filter(x => x !== id))}>{'×'}</button>
            </span>
          ))}
        </div>
      )}
      <input className="qh-input qh-addp-db-in" placeholder={chosen.length ? 'Add another database' : 'All databases. Type a name to limit.'} value={q}
        onFocus={() => setOpen(true)}
        onChange={e => { setQ(e.target.value); setOpen(true); setHi(0); }}
        onKeyDown={e => {
          const n = opts.length;
          if (e.key === 'ArrowDown') { e.preventDefault(); setOpen(true); setHi(h => (n ? (h + 1) % n : 0)); }
          else if (e.key === 'ArrowUp') { e.preventDefault(); setHi(h => (n ? (h + n - 1) % n : 0)); }
          else if (e.key === 'Enter') { e.preventDefault(); add(opts[hi]); }
          else if (e.key === 'Escape') { if (open) { e.preventDefault(); e.stopPropagation(); setOpen(false); } }
        }} />
      {open && (
        <div className="qh-addp-pop">
          {opts.map((d, i) => (
            <button type="button" key={d.id} className={'qh-addp-teamopt qh-addp-dbopt' + (i === hi ? ' is-hi' : '')}
              onMouseEnter={() => setHi(i)} onMouseDown={e => { e.preventDefault(); add(d); }}>
              <span>{d.name}</span>
            </button>
          ))}
          {!opts.length && <div className="qh-pcombo-none">{term ? 'No database matches.' : 'No more databases to add.'}</div>}
        </div>
      )}
    </div>
  );
}

function AddPersonDialog({ st, onClose, onAdded }) {
  const uid = React.useId();
  const seq = React.useRef(0);
  const nextKey = () => 'a' + (++seq.current);
  const conns = st.connections || [];
  const [principal, setPrincipal] = useAcc('');
  const [teamIds, setTeamIds] = useAcc([]);
  const [newTeams, setNewTeams] = useAcc([]);   // [{ k, name, lead }]
  const [srv, setSrv] = useAcc([]);             // [{ k, connectionId, databases, tier, ttl, expDate }]
  const [role, setRole] = useAcc('none');       // none | approver | admin | granter
  const [ceil, setCeil] = useAcc('RO');         // approver tier ceiling
  const [copyFrom, setCopyFrom] = useAcc('');
  const [incAuto, setIncAuto] = useAcc(false);
  const [notify, setNotify] = useAcc(true);
  const [prev, setPrev] = useAcc(null);     // { key, data } or { key, error }
  const [busy, setBusy] = useAcc(false);
  const [err, setErr] = useAcc(null);
  const [askDiscard, setAskDiscard] = useAcc(false);
  const setNt = (k, patch) => setNewTeams(rs => rs.map(r => (r.k === k ? { ...r, ...patch } : r)));
  const setSv = (k, patch) => setSrv(rs => rs.map(r => (r.k === k ? { ...r, ...patch } : r)));
  // `stable` leaves the end date as the form words it. A quick pick ("30 days")
  // turns into a time that moves on every render, and the preview key must not.
  const body = (dryRun, stable) => ({ principal, teamIds, copyFrom: copyFrom || null,
    includeAutoApprove: !!copyFrom && incAuto, notify, dryRun,
    newTeams: newTeams.filter(r => r.name.trim()).map(r => ({ name: r.name.trim(), lead: !!r.lead })),
    grants: srv.filter(r => r.connectionId).map(r => ({ connectionId: r.connectionId,
      databases: r.databases && r.databases.length ? r.databases : null, tier: r.tier,
      expiresAt: stable ? (r.ttl || 'none') + ':' + (r.expDate || '') : expIso(r) })),
    role: role === 'none' ? null : { role, scopeTeamId: null, scopeTargetId: null, maxTier: role === 'approver' ? ceil : null } });
  const key = JSON.stringify(body(true, true));
  const dirty = !!(principal || teamIds.length || newTeams.length || srv.length || role !== 'none' || copyFrom || incAuto || !notify);
  // Esc, the close icon, Cancel and a click outside all come here. QhModal keeps
  // the first `onClose` it gets for Esc, so it calls through a ref.
  const requestClose = () => {
    if (busy) return;
    if (!dirty) { onClose(); return; }
    setAskDiscard(v => !v);
  };
  const closeRef = React.useRef(requestClose);
  closeRef.current = requestClose;
  const modalClose = React.useCallback(() => closeRef.current(), []);
  React.useEffect(() => {
    if (!principal) { setPrev(null); return undefined; }
    let stale = false;
    const t = setTimeout(() => {
      Promise.resolve().then(() => st.addPerson(body(true)))
        .then(data => { if (!stale) setPrev({ key, data }); },
          e => { if (!stale) setPrev({ key, error: (e && e.message) || 'The preview failed.' }); });
    }, 300);
    return () => { stale = true; clearTimeout(t); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);
  const cur = prev && prev.key === key ? prev : null;
  const data = cur && cur.data;
  const known = !!(data && data.known);
  const submit = () => {
    setBusy(true); setErr(null);
    Promise.resolve().then(() => st.addPerson(body(false)))
      .then(() => { setBusy(false); onAdded && onAdded(principal); onClose(); },
        e => { setBusy(false); setErr((e && e.message) || 'Adding the person failed.'); });
  };
  const tiersOf = (ts) => Array.from(new Set((ts || []).map(x => x.tier))).join('/');
  const n = (x) => (x || []).length;
  const disabledWhy = !principal ? 'Pick a person first.' : known ? 'This person is already in QueryHub.'
    : newTeams.some(r => !r.name.trim()) ? 'Name the new team, or remove its row.'
    : srv.some(r => !r.connectionId) ? 'Pick a server for the new row, or remove it.'
    : srv.some(r => expBad(r)) ? 'Pick an end date from today on.'
    : !data ? 'Wait for the review.' : '';
  const connOf = (id) => conns.find(c => c.id === id) || { id, name: id, databases: [] };
  const takenSrv = {};
  srv.forEach(r => { if (r.connectionId) takenSrv[r.connectionId] = 'already in the list'; });
  const addNt = () => setNewTeams(rs => [...rs, { k: nextKey(), name: '', lead: false }]);
  const addSrv = () => setSrv(rs => [...rs, { k: nextKey(), connectionId: '', databases: [], tier: 'RO', ttl: 'none', expDate: '' }]);
  const roleSay = { approver: 'Approver', admin: 'Admin', granter: 'Granter' };
  const outsideWarn = !!(data && (data.outsideDomain || (data.warnings || []).some(w => w.kind === 'outside_domain')));
  const outsideDom = qhMailDomain(data && data.email);
  return (
    <QhModal onClose={modalClose} panelClass="qh-addp-panel">
      <div className="qh-modal-head">
        <div>
          <div className="qh-modal-title">Add person</div>
          <div className="qh-modal-sub">Pick who they are, then choose how they get access.</div>
        </div>
        <button className="qh-icon-btn" onClick={requestClose} aria-label="Close"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round"><path d="M6 6l12 12M18 6L6 18"/></svg></button>
      </div>
      <div className="qh-modal-body">
        <div className="qh-addp-sec">
          <div className="qh-field-lbl">Person</div>
          <PersonPick people={st.people} value={principal} onChange={v => { setPrincipal(v); setErr(null); }} resolve={st.resolvePerson} autoFocus refuseDisabled />
        </div>
        <div className="qh-addp-sec">
          <div className="qh-field-lbl">Teams <span className="qh-addp-opt">optional</span></div>
          <TeamMultiPick teams={st.teams} value={teamIds} onChange={setTeamIds} />
        </div>
        <div className="qh-addp-sec qh-addp-sec-newteam">
          <div className="qh-field-lbl">New team <span className="qh-addp-opt">optional</span></div>
          {newTeams.map(r => (
            <div key={r.k} className="qh-addp-row qh-addp-nt" data-k={r.k}>
              <input className="qh-input qh-addp-nt-name" aria-label="New team name" placeholder="Team name" value={r.name}
                onChange={e => setNt(r.k, { name: e.target.value })} />
              <AddpSeg cls="qh-addp-nt-role" label="Role in the new team" value={r.lead ? 'lead' : 'member'}
                options={[['lead', 'Lead'], ['member', 'Member']]} onChange={v => setNt(r.k, { lead: v === 'lead' })} />
              <button type="button" className="qh-acced-x qh-addp-rm" aria-label="Remove the new team row" title="Remove the new team row"
                onClick={() => setNewTeams(rs => rs.filter(x => x.k !== r.k))}><AIcon.x /></button>
            </div>
          ))}
          <div><button type="button" className="qh-btn qh-btn-ghost qh-btn-sm qh-addp-add-nt" onClick={addNt}>+ New team</button></div>
        </div>
        <div className="qh-addp-sec qh-addp-sec-servers">
          <div className="qh-field-lbl">Servers <span className="qh-addp-opt">optional</span></div>
          {srv.map(r => {
            const c = connOf(r.connectionId);
            return (
              <div key={r.k} className="qh-addp-row qh-addp-srv" data-k={r.k}>
                <div className="qh-addp-rowhead">
                  {r.connectionId
                    ? <><span className="qh-addp-srv-name">{c.name}</span>
                      <button type="button" className="qh-btn qh-btn-ghost qh-btn-sm qh-addp-srv-change" onClick={() => setSv(r.k, { connectionId: '', databases: [] })}>Change</button></>
                    : <ConnPick conns={conns} taken={takenSrv} inputId={uid + r.k + 'conn'} autoFocus
                        onPick={cid => setSv(r.k, { connectionId: cid, databases: [] })} />}
                  <button type="button" className="qh-acced-x qh-addp-rm" aria-label="Remove the server row" title="Remove the server row"
                    onClick={() => setSrv(rs => rs.filter(x => x.k !== r.k))}><AIcon.x /></button>
                </div>
                {r.connectionId && (
                  <div className="qh-addp-fields">
                    <span className="qh-addp-k">Databases</span>
                    <div><AddpDbPick conn={c} value={r.databases} onChange={dbs => setSv(r.k, { databases: dbs })} /></div>
                    <span className="qh-addp-k">Access level</span>
                    <div><AddpSeg cls="qh-addp-tier" label="Access level" value={r.tier}
                      options={QH_TIERS.map(t => [t, t])} onChange={v => setSv(r.k, { tier: v })} /></div>
                    <span className="qh-addp-k">Access ends</span>
                    <div><ExpiryPick f={r} onChange={p => setSv(r.k, p)} /></div>
                  </div>
                )}
              </div>
            );
          })}
          <div><button type="button" className="qh-btn qh-btn-ghost qh-btn-sm qh-addp-add-srv" onClick={addSrv}>+ Add server</button></div>
        </div>
        <div className="qh-addp-sec qh-addp-sec-role">
          <div className="qh-field-lbl">Role <span className="qh-addp-opt">optional</span></div>
          <AddpSeg cls="qh-addp-role" label="Role" value={role}
            options={[['none', 'None'], ['approver', 'Approver'], ['admin', 'Admin'], ['granter', 'Granter']]} onChange={setRole} />
          {role === 'approver' && (
            <div className="qh-addp-rolerow">
              <span className="qh-addp-k">Highest tier they approve</span>
              <AddpSeg cls="qh-addp-ceil" label="Highest tier they approve" value={ceil} options={[['RO', 'RO'], ['RW', 'RW']]} onChange={setCeil} />
            </div>
          )}
          {role !== 'none' && <div className="qh-addp-muted qh-addp-rolenote">The role covers everything. The Roles page sets a narrower scope later.</div>}
        </div>
        <div className="qh-addp-sec">
          <div className="qh-field-lbl">Same access as <span className="qh-addp-opt">optional</span></div>
          <div className="qh-addp-refpick">
            <PersonPick people={st.people} value={copyFrom}
              onChange={v => { setCopyFrom(v); if (!v) setIncAuto(false); }}
              resolve={st.resolvePerson}
              search={(q) => qhApi.adminPeopleDirectory(q).then(r => ({ ...r, people: ((r && r.people) || []).filter(p => p.known) }))} />
          </div>
          {copyFrom && (
            <div className="qh-addp-copy">
              <label className="qh-addp-check">
                <input type="checkbox" className="qh-addp-auto" checked={incAuto} onChange={e => setIncAuto(e.target.checked)} />
                Also copy their auto-approve rules
              </label>
              <div className="qh-addp-warn-auto" role="note">
                <span>Auto-approve skips the DBA review: this person's reads run without anyone checking them.</span>
                {data && data.copy && <span>{data.copy.autoApprove} rule{data.copy.autoApprove === 1 ? '' : 's'} available.</span>}
              </div>
            </div>
          )}
        </div>
        <label className="qh-addp-check">
          <input type="checkbox" className="qh-addp-notify" checked={notify} onChange={e => setNotify(e.target.checked)} />
          Notify on Slack
        </label>
        <div className="qh-addp-sec">
          <div className="qh-field-lbl">Review</div>
          <div className="qh-addp-review" aria-live="polite">
            {!principal && <div className="qh-addp-muted">Pick a person to see the review.</div>}
            {principal && !cur && <div className="qh-addp-muted">Checking...</div>}
            {cur && cur.error && <div className="qh-addp-err" role="alert">{cur.error}</div>}
            {data && (
              <>
                <div className="qh-addp-line qh-addp-person"><b>{data.name || data.principal}</b>{data.title ? ' · ' + data.title : ''}{data.email ? ' · ' + data.email : ''} · {data.principal}</div>
                {outsideWarn && <div className="qh-addp-outside-warn" role="alert">{'This email is outside ' + outsideDom + '. Check before adding.'}</div>}
                {n(data.teams) === 0 && n(data.newTeams) === 0 && !known && <div className="qh-addp-line qh-addp-muted">No teams chosen.</div>}
                {(data.teams || []).map(t => (
                  <div key={t.id} className="qh-addp-line qh-addp-team">
                    <b>{t.name}</b>{' · '}{t.allTargets ? 'every server' : n(t.targets) + ' server' + (n(t.targets) === 1 ? '' : 's') + (n(t.targets) ? ' · ' + tiersOf(t.targets) : '')}
                  </div>
                ))}
                {(data.newTeams || []).map((t, i) => (
                  <div key={'nt' + i} className="qh-addp-line qh-addp-newteamline">New team <b>{t.name}</b>{' · '}{t.lead ? 'they are the lead' : 'they are a member'}</div>
                ))}
                {(data.grants || []).map((g, i) => (
                  <div key={'g' + i} className="qh-addp-line qh-addp-grantline">
                    Server <b>{g.connectionId}</b>{' · '}{g.tier}{' · '}{g.databases && g.databases.length ? g.databases.join(', ') : 'all databases'}{' · '}{g.expiresAt ? 'ends ' + String(g.expiresAt).slice(0, 10) : 'no end date'}
                  </div>
                ))}
                {data.role && (
                  <div className="qh-addp-line qh-addp-roleline">
                    Role <b>{roleSay[data.role.role] || data.role.role}</b>{data.role.maxTier ? ' · up to ' + data.role.maxTier : ''}{' · covers everything'}
                  </div>
                )}
                {data.copy && (
                  <div className="qh-addp-line qh-addp-copyline">
                    Same access as <b>{data.copy.fromName || data.copy.from}</b>{': '}
                    {n(data.copy.targets) ? data.copy.targets.map(x => x.connectionId + ' ' + x.tier).join(', ') : 'no direct servers'}
                    {n(data.copy.teams) > 0 && <span>{'. Brings teams: ' + data.copy.teams.join(', ')}</span>}
                    {incAuto && <span>{'. ' + data.copy.autoApprove + ' auto-approve rule' + (data.copy.autoApprove === 1 ? '' : 's')}</span>}
                  </div>
                )}
                {(data.warnings || []).filter(w => w.kind !== 'outside_domain').map((w, i) => (
                  w.kind === 'role'
                    ? <div key={i} className="qh-addp-warn qh-addp-warn-role" role="alert">{w.text}</div>
                    : <div key={i} className="qh-addp-warn" role="alert">{w.tier} on a production server: {w.connectionId} (from {w.source})</div>
                ))}
                {data.empty && !known && !srv.length && !newTeams.length && role === 'none' &&<div className="qh-addp-line qh-addp-emptyline">They can sign in but reach no server yet. They can ask with Request database access.</div>}
                {known && (
                  <div className="qh-addp-known">
                    <span>Already in QueryHub.</span>
                    <button type="button" className="qh-btn qh-btn-ghost qh-btn-sm qh-addp-open" onClick={() => { onAdded && onAdded(principal); onClose(); }}>Open their access</button>
                  </div>
                )}
              </>
            )}
          </div>
        </div>
        {err && <div className="qh-addp-err qh-addp-submit-err" role="alert">{err}</div>}
      </div>
      <div className="qh-modal-foot">
        {askDiscard
          ? <div className="qh-addp-discard"><InlineConfirm say="Discard your changes?" cancelLabel="Keep editing" confirmLabel="Discard" danger
              onCancel={() => setAskDiscard(false)} onConfirm={onClose} /></div>
          : <>
            <button className="qh-btn qh-btn-ghost qh-addp-cancel" onClick={requestClose} disabled={busy}>Cancel</button>
            <button className="qh-btn qh-btn-primary qh-addp-go" onClick={submit} disabled={busy || !!disabledWhy}
              title={disabledWhy || undefined}>{busy ? 'Adding...' : 'Add person'}</button>
          </>}
      </div>
    </QhModal>
  );
}

// `PersonPick` / `ExpiryPick` / the expiry helpers are shared with the
// person-first screen (`qh-admin-person.jsx`), which is a separate Babel scope:
// one picker for every field that names a person, one expiry control everywhere
// a grant can end — a second copy of either is a second set of rules.
// `AccGroupBy` goes with them: the Roles screen groups by team, and its own
// segmented control would be a second grouping idiom on one page.
// `QH_TIER_WORD` / `qhTierWord` too (2026-10-21): the Roles screen and the
// access editor say Read, Write and Schema from one table.
Object.assign(window, { QhAccessRequestCard, QhWindowRequestCard, QhInboxLink, EndpointMatch, qhErTarget, qhErProvisionWhy });
// The person page shows the same lines table (2026-12-22).
Object.assign(window, { GraDetail, graSummary });
Object.assign(window, { InlineConfirm, ConnOwnersForm, qhOwnTeamName, qhOwnTeamLabel, qhDbEffectiveOwner, qhDbOwnerText, qhDbOwnerRows, qhConnOwnerLabel, qhApproverScope, qhOwnerChangeSay, QH_OWN_NONE, QH_OWN_CONN, qhAccConnCols, qhAccConnStatus, qhAccListCols, qhAccGrantCols, qhAccAutoCols, qhAccScopeCols, qhAccPeopleCols, qhAccTiersSay, qhRoleOfRow, qhRoleOf, qhRoleLabel, qhPersonRoleCell, qhPersonStatus, qhHasNoTeam, qhPeopleRows, qhDupAddrList, DupAddressPanel, QH_PEOPLE_ROLE_RANK, AddPersonDialog, TeamMultiPick, AddpSeg, AddpDbPick, GrantsView, AutoView, ScopesView, TeamsView, ConnectionsView, FleetGrantsBlock, qhFleetGrantCols, connHealthState, connBannerSay, scopeConnList, ScopeForm, SubjectAccessEditor, subjLabel, grantName, PersonPick, ExpiryPick, ExpiryNote, EndChip, EndPick, expIso, expBad, expForm, DbMultiPick, TierSelect, connLabel, AccGroupBy, qhAutoReach, qhAutoHeldWaiver, QH_TIER_WORD, qhTierWord,
  // The end of an auto-approve rule (2026-10-24).
  AUTO_TIER_SAY, autoMaxOf, endPicks, endDefault, endKeepable, expMaxDay, autoEndWhy, autoEndInit,
  // Team <-> company-SSO groups (2026-11-20).
  TeamIdpGroups, qhTeamMemberIdp, qhIdpChipTitle, qhIdpProviderIds, qhIdpGroupAdd });
