// QueryHub — left sidebar (connections / saved / history) + bottom results panel.

function TierBadge({ tier, sm }) {
  return <span className={'qh-tier tier-' + tier.toLowerCase() + (sm ? ' is-sm' : '')}>{tier}</span>;
}

// `failed` + `awaitingDba` is its OWN state (CODE 2026-09-23 §5): the bot handed
// a DDL it may not run to a DBA. Amber, and no spinner — nothing is running, and
// nothing will until a DBA runs it by hand. Red "Failed" would say it is over.
// Where a run ran, when the tab CHOSE it (`ranOn.forced`). Auto runs return null:
// the server's own Messages line covers them and a badge would mark the default.
function qhLagText(s) {
  if (s == null) return null;
  if (s < 0.05) return 'caught up';
  return (s < 10 ? (Math.round(s * 10) / 10) : Math.round(s)) + ' s behind';
}
function qhRanOnLine(r) {
  if (!r || !r.forced) return null;
  if (r.kind === 'primary') return 'Ran on the primary (chosen).';
  const lag = qhLagText(r.lagSeconds);
  return 'Ran on ' + (r.name || 'a replica')
    + (lag === 'caught up' ? ', caught up with the primary' : lag ? ', ' + lag + ' the primary' : '') + ' (chosen).';
}
// A scheduled run keeps the tab's choice, and the server applies it at run time
// only while the requester is still a super-admin (CODE 2026-10-05 (e) §5.4).
function qhSchedRunOnLine(runOn, name) {
  if (!runOn || runOn === 'auto') return null;
  const where = runOn === 'primary' ? 'the primary' : (name || 'the chosen replica');
  return 'Runs on ' + where + ' if you are still a super-admin at the run time. If not, QueryHub picks the node.';
}
// One replica's health, as the Runs on menu prints it under the name.
function qhReplicaHealth(h) {
  if (!h) return null;
  if (!h.healthy) return h.reason || 'Unhealthy';
  return qhLagText(h.lagSeconds) || 'Healthy';
}
function RanOnBadge({ ranOn, long }) {
  if (!ranOn || !ranOn.forced) return null;
  const where = ranOn.kind === 'primary' ? 'primary' : (long ? ranOn.name : 'replica');
  return <span className="qh-ranon" title={qhRanOnLine(ranOn)}>{long ? 'Chosen: ' + where : 'on ' + where}</span>;
}

// 2026-10-24: `outcome` (withdrawn, expired, denied, changes_requested) tells the
// four ends of a `rejected` request apart. Each has its own word and tone, and a
// title that says what happened. No outcome (an older server, or another status)
// gives the old pill: `rejected` reads as Denied.
function StatusPill({ status, awaitingDba, outcome }) {
  if (status === 'failed' && awaitingDba) {
    return <span className="qh-status st-dba" title="The bot may not run this statement itself, so a DBA runs it manually.">Needs a DBA</span>;
  }
  const ended = status === 'rejected' ? qhOutcomeInfo(outcome) : null;
  if (ended) return <span className={'qh-status ' + ended.cls} title={ended.title} data-outcome={outcome}>{ended.label}</span>;
  const map = {
    pending:  ['Pending',  'st-pending'],
    approved: ['Approved', 'st-approved'],
    running:  ['Running',  'st-running'],
    done:     ['Done',     'st-done'],
    // The label says "Denied" (2026-10-24, the portal's word). The status value
    // `rejected` and the class `st-rejected` are the server's and stay as they are.
    rejected: ['Denied',   'st-rejected'],
    failed:   ['Failed',   'st-rejected'],
  };
  const [label, cls] = map[status] || ['—', ''];
  return (
    <span className={'qh-status ' + cls}>
      {status === 'running' && <span className="qh-spin" />}
      {status === 'pending' && <span className="qh-pulse" />}
      {label}
    </span>
  );
}

// ---------- Hover labels (2026-12-02) ----------
// Every hover text in QueryHub opens after the same pause and looks the same.
// Before, a plain `title` waited about a second for the browser's tooltip, and
// the app's own pills (tree rows, icon tabs, [data-kbd]) opened at once.
// Now each one waits QH_HOVER_TIP_MS:
//   * every `title` shows as the app's dark label (qhInstallHoverTips, below),
//   * the tree's row label (SchemaTree) uses the same constant,
//   * the CSS pills wait `--qh-tip-delay` in QueryHub.html. Keep the two equal.
// The IdP panel uses the same delay and the same mechanism (HoverTips).
const QH_HOVER_TIP_MS = 300;

/**
 * Show every `title` in the document as the app's own label after
 * QH_HOVER_TIP_MS, instead of the browser's tooltip. A pointer that rests on an
 * element shows it, and so does keyboard focus. Leaving the element hides it.
 * A press, a scroll and Escape hide it until the pointer leaves. Listens on the
 * document, so portals and dialogs need nothing. Returns a function that
 * removes the listeners.
 *
 * While its label is pending or shown, an element keeps its text in
 * `data-qh-title` and an empty `title`, so the browser draws no second tooltip.
 * The empty `title` stays on purpose: React then writes a new text, or removes
 * the attribute, as a change that the MutationObserver sees.
 */
function qhInstallHoverTips(doc) {
  if (doc.__qhHoverTips) return doc.__qhHoverTips;
  const HELD = 'data-qh-title';
  const win = doc.defaultView;
  let owner = null;
  let timer = 0;
  let watcher = null;
  let card = null;
  const textOf = (el) => el.getAttribute('title') || el.getAttribute(HELD) || '';
  const hold = (el) => {
    const t = el.getAttribute('title');
    if (t) { el.setAttribute(HELD, t); el.setAttribute('title', ''); }
  };
  // Give the text back, unless React removed the title or wrote a new one meanwhile.
  const restore = (el) => {
    const held = el.getAttribute(HELD);
    el.removeAttribute(HELD);
    if (held !== null && el.getAttribute('title') === '') el.setAttribute('title', held);
  };
  // A press, a scroll or Escape hides the label. The element keeps its text held
  // until the pointer leaves: a `title` given back under a resting pointer
  // brings the browser's tooltip a second later.
  const dismiss = () => {
    win.clearTimeout(timer);
    if (card) { card.remove(); card = null; }
  };
  const release = () => {
    dismiss();
    if (watcher) { watcher.disconnect(); watcher = null; }
    const el = owner;
    owner = null;
    if (el) restore(el);
  };
  const draw = (el) => {
    if (owner !== el || !el.isConnected) return;
    const text = textOf(el);
    if (!text) return;
    const lines = text.split('\n');
    // A shortcut button with a title shows both in one label. The CSS hides
    // its own [data-kbd] pill while the title is held.
    const kbd = el.getAttribute('data-kbd');
    if (kbd) lines.push(kbd);
    if (!card) {
      card = doc.createElement('div');
      card.className = 'qh-tip qh-tip-ui';
      card.setAttribute('role', 'tooltip');
      doc.body.appendChild(card);
    }
    card.textContent = '';
    lines.forEach((ln, i) => {
      const row = doc.createElement('div');
      if (lines.length > 1) row.className = i === 0 ? 'qh-tip-t' : 'qh-tip-s';
      row.textContent = ln;
      card.appendChild(row);
    });
    // Below the element, or above it when there is no room below. Always inside the window.
    const r = el.getBoundingClientRect();
    const c = card.getBoundingClientRect();
    const x = Math.max(8, Math.min(r.left, win.innerWidth - c.width - 8));
    const below = r.bottom + 6;
    const y = below + c.height > win.innerHeight - 8 ? Math.max(8, r.top - 6 - c.height) : below;
    card.style.left = x + 'px';
    card.style.top = y + 'px';
  };
  const focusVisible = (el) => { try { return el.matches(':focus-visible'); } catch (e) { return false; } };
  const begin = (target, byKeyboard) => {
    const el = target && target.closest ? target.closest('[title], [' + HELD + ']') : null;
    if (el && el === owner) return;
    // Focus from a click shows nothing and leaves the label under the pointer alone.
    if (byKeyboard && (!el || !focusVisible(el))) return;
    release();
    // An iframe's title names the frame for a screen reader. It is not a hover text.
    if (!el || el.tagName === 'IFRAME' || !textOf(el)) return;
    owner = el;
    hold(el);
    watcher = new win.MutationObserver(() => {
      const t = el.getAttribute('title');
      if (t === null) { el.removeAttribute(HELD); release(); }
      else if (t !== '') { hold(el); if (card) draw(el); }
    });
    watcher.observe(el, { attributes: true, attributeFilter: ['title'] });
    timer = win.setTimeout(() => draw(el), QH_HOVER_TIP_MS);
  };
  const on = [
    ['mouseover', (e) => begin(e.target, false)],
    ['mouseout', (e) => { if (owner && e.relatedTarget && owner.contains(e.relatedTarget)) return; release(); }],
    ['mousedown', dismiss],
    ['focusin', (e) => begin(e.target, true)],
    ['focusout', (e) => { if (owner && owner.contains(e.target)) release(); }],
    ['keydown', (e) => { if (e.key === 'Escape') dismiss(); }],
  ];
  on.forEach(([type, fn]) => doc.addEventListener(type, fn, true));
  // A label for something that has scrolled away points at nothing.
  win.addEventListener('scroll', dismiss, true);
  win.addEventListener('wheel', dismiss, { passive: true });
  const uninstall = () => {
    release();
    on.forEach(([type, fn]) => doc.removeEventListener(type, fn, true));
    win.removeEventListener('scroll', dismiss, true);
    win.removeEventListener('wheel', dismiss);
    delete doc.__qhHoverTips;
  };
  doc.__qhHoverTips = uninstall;
  return uninstall;
}

// ---------- Schema tree (SSMS-like: server → db → tables → columns/indexes) ----------
const TICN = {
  cloud: () => <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round"><path d="M17.4 19a4.4 4.4 0 00.6-8.76A6 6 0 006.3 11.1 3.95 3.95 0 006.6 19z"/></svg>,
  server: () => <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round"><rect x="3" y="4" width="18" height="7" rx="1.6"/><rect x="3" y="13" width="18" height="7" rx="1.6"/><path d="M7 7.5h.01M7 16.5h.01"/></svg>,
  db: () => <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7"><ellipse cx="12" cy="6" rx="7" ry="3"/><path d="M5 6v12c0 1.7 3.1 3 7 3s7-1.3 7-3V6M5 12c0 1.7 3.1 3 7 3s7-1.3 7-3"/></svg>,
  folder: (o) => o
    ? <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinejoin="round"><path d="M3 7a2 2 0 012-2h4l2 2h8a2 2 0 012 2H5l-2 9z"/><path d="M3 18l2-9h17l-2 9a1 1 0 01-1 1H4a1 1 0 01-1-1z"/></svg>
    : <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinejoin="round"><path d="M3 7a2 2 0 012-2h4l2 2h8a2 2 0 012 2v9a2 2 0 01-2 2H5a2 2 0 01-2-2z"/></svg>,
  table: () => <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinejoin="round"><rect x="3" y="4" width="18" height="16" rx="2"/><path d="M3 9h18M3 14h18M9 9v11M15 9v11"/></svg>,
  view: () => <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinejoin="round"><path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7-10-7-10-7z"/><circle cx="12" cy="12" r="2.5"/></svg>,
  col: (c, pii) => pii
    ? <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round"><rect x="4" y="10" width="16" height="10" rx="2"/><path d="M8 10V7a4 4 0 018 0v3"/></svg>
    : c.pk
      ? <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round"><circle cx="8" cy="15" r="4"/><path d="M11 12l7-7 3 3M16 7l2 2"/></svg>
      : c.fk
        ? <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round"><path d="M10 13a5 5 0 007 0l3-3a5 5 0 00-7-7l-1 1"/><path d="M14 11a5 5 0 00-7 0l-3 3a5 5 0 007 7l1-1"/></svg>
        : <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"><circle cx="12" cy="12" r="3"/></svg>,
  index: (u) => u
    ? <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round"><circle cx="8" cy="15" r="4"/><path d="M11 12l7-7 3 3M16 7l2 2"/></svg>
    : <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round"><path d="M4 6h16M4 12h16M4 18h10"/></svg>,
  run: () => <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinejoin="round"><path d="M7 5v14l11-7z"/></svg>,
  // A function (an "f") and a procedure (a run arrow in a box), for the
  // Functions and Procedures folders under a database.
  fn: () => <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round"><path d="M15 4h-2a3 3 0 00-3 3v13M6.5 10.5h7"/></svg>,
  proc: () => <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinejoin="round"><rect x="3" y="4" width="18" height="16" rx="2"/><path d="M10 9v6l5-3z"/></svg>,
  // Sequences (a counter), triggers (a bolt), types (a "T") and one partition
  // (a slice of a table), for the folders of 2026-12-10.
  sequences: () => <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round"><path d="M4 7h3v10M4 17h6M14 7h4a2 2 0 010 4h-2a2 2 0 00-2 2v4h6"/></svg>,
  triggers: () => <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round"><path d="M13 2 4 14h7l-1 8 9-12h-7z"/></svg>,
  types: () => <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round"><path d="M5 6V4h14v2M12 4v16M9 20h6"/></svg>,
  part: () => <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinejoin="round"><rect x="3" y="4" width="18" height="16" rx="2"/><path d="M3 10h18M3 14h18" strokeDasharray="2 2"/></svg>,
  roles: () => <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round"><path d="M17 21v-2a4 4 0 00-4-4H5a4 4 0 00-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M23 21v-2a4 4 0 00-3-3.87M16 3.13a4 4 0 010 7.75"/></svg>,
  role: (r) => r && r.kind === 'user'
    ? <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><circle cx="12" cy="8" r="4"/><path d="M4 21v-1a6 6 0 0112 0v1"/></svg>
    : <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><circle cx="9" cy="8" r="3.2"/><circle cx="16.5" cy="9" r="2.6"/><path d="M3 20v-1a5 5 0 019-3M14.5 20v-1a4 4 0 016.5-3"/></svg>,
  // Disabled target. Icon-only inside a tree row: the word is 65px of uppercase
  // chip, which outranked the row's own name at every sidebar width. The glyph is
  // ~14px and the sentence lives in the row's hover title.
  off: () => <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round"><circle cx="12" cy="12" r="9"/><path d="M5.9 5.9l12.2 12.2"/></svg>,
  sys: () => <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 00.33 1.82l.06.06a2 2 0 11-2.83 2.83l-.06-.06a1.65 1.65 0 00-1.82-.33 1.65 1.65 0 00-1 1.51V21a2 2 0 11-4 0v-.09A1.65 1.65 0 009 19.4a1.65 1.65 0 00-1.82.33l-.06.06a2 2 0 11-2.83-2.83l.06-.06a1.65 1.65 0 00.33-1.82 1.65 1.65 0 00-1.51-1H3a2 2 0 110-4h.09A1.65 1.65 0 004.6 9a1.65 1.65 0 00-.33-1.82l-.06-.06a2 2 0 112.83-2.83l.06.06A1.65 1.65 0 009 4.6h.09A1.65 1.65 0 0010 3.09V3a2 2 0 114 0v.09a1.65 1.65 0 001 1.51 1.65 1.65 0 001.82-.33l.06-.06a2 2 0 112.83 2.83l-.06.06a1.65 1.65 0 00-.33 1.82V9a1.65 1.65 0 001.51 1H21a2 2 0 110 4h-.09a1.65 1.65 0 00-1.51 1z"/></svg>,
};

// 2026-10-24 · The identity of a connection in a tree row, in the row's right
// zone: the cloud it runs on (the logo, nothing at all when the connection has no
// provider tag), then its environment chip (PROD, STG or TEST, the same chip as
// the target strip). It sits on the server row and on the flat database row. The
// logo and the chip never shrink, so in a narrow sidebar the NAME is what gives
// way and ellipsizes. The env chip is gated by QH_SHOW_ENV_TAGS like every other
// list chip. The row's hover label already names the hosting, so neither element
// carries a title of its own: two tooltips on one row would fight.
function qhConnIdentity(c) {
  const prov = qhProvider(c);
  return (
    <>
      {prov && <img className="qh-prov-logo qh-tr-prov" src={qhProviderLogo(qhTags(c).provider)} alt={prov.label} draggable={false} />}
      {QH_SHOW_ENV_TAGS && c.env && <span className={'qh-envtag-sm env-' + c.env}>{qhEnvChipWord(c.env)}</span>}
    </>
  );
}

// ----- tree keyboard (WAI-ARIA tree pattern) -----
// What one key does on a focused tree row. `levels[i]` is the aria-level of
// row i. `openFlags[i]` is true (open), false (closed) or undefined (the row
// cannot expand). Returns { focus: index } to move focus, { toggle: true } to
// open or close the row itself, or null when the key is not a tree key.
function qhTreeKeyTarget(levels, index, key, openFlags) {
  const n = levels ? levels.length : 0;
  if (!n || index < 0 || index >= n) return null;
  const flags = openFlags || [];
  if (key === 'ArrowDown') return { focus: Math.min(index + 1, n - 1) };
  if (key === 'ArrowUp') return { focus: Math.max(index - 1, 0) };
  if (key === 'Home') return { focus: 0 };
  if (key === 'End') return { focus: n - 1 };
  if (key === 'ArrowRight') {
    if (flags[index] === false) return { toggle: true };
    if (flags[index] === true && index + 1 < n && levels[index + 1] > levels[index]) return { focus: index + 1 };
    return { focus: index };
  }
  if (key === 'ArrowLeft') {
    if (flags[index] === true) return { toggle: true };
    for (let j = index - 1; j >= 0; j--) {
      if (levels[j] < levels[index]) return { focus: j };
    }
    return { focus: index };
  }
  return null;
}

// Roving tabindex: exactly one row of the tree is in the Tab order. It is the
// row that has focus, else the active row, else the first row.
function qhTreeRovingFix(tree) {
  if (!tree || !tree.querySelectorAll) return;
  const rows = Array.from(tree.querySelectorAll('.qh-tr'));
  if (!rows.length) return;
  const doc = tree.ownerDocument;
  const act = doc ? doc.activeElement : null;
  let pick = act ? rows.find(r => r === act) : null;
  if (!pick) pick = rows.find(r => r.classList.contains('is-active')) || rows[0];
  rows.forEach(r => {
    const v = r === pick ? 0 : -1;
    if (r.tabIndex !== v) r.tabIndex = v;
  });
}

// Runs the roving fix after every render of the tree. It is a child so that
// the fix needs no hook in SchemaTree itself.
function QhTreeRoving({ treeRef }) {
  React.useEffect(() => { qhTreeRovingFix(treeRef && treeRef.current); });
  return null;
}

// Where a context menu opens. Shift+F10 and the Menu key fire `contextmenu`
// with clientX = clientY = 0, so the menu opens at the row's bottom-left
// corner instead of the top-left corner of the window.
function qhMenuPoint(e) {
  const x = e && typeof e.clientX === 'number' ? e.clientX : 0;
  const y = e && typeof e.clientY === 'number' ? e.clientY : 0;
  const el = e ? e.currentTarget : null;
  if (x === 0 && y === 0 && el && typeof el.getBoundingClientRect === 'function') {
    const r = el.getBoundingClientRect();
    return { x: Math.round(r.left), y: Math.round(r.bottom) };
  }
  return { x, y };
}

// The hover text of a tree row that has a catalog comment (P2.4): the text
// the row shows without one, then the comment on a new line. The tip layer
// prints it as text, never as HTML. Without a comment it returns undefined,
// so TreeRow keeps its own label tip.
function qhCommentTitle(base, comment) {
  let text = comment == null ? '' : String(comment).trim();
  if (!text) return undefined;
  // The pill is 320px wide. A 1000-character comment would cover the editor.
  if (text.length > 300) text = text.slice(0, 299).trimEnd() + '…';
  return (base ? String(base) + '\n' : '') + text;
}

// The tooltip of a results grid header. The type comes from the driver first
// (`driverType`, migration 083), then from the catalog (`meta`). The catalog
// comment (P2.4) goes on a new line when the catalog has one.
function qhResultColTitle(c, meta, driverType) {
  const type = driverType || (meta && meta.type);
  const head = type ? c + ' — ' + type + (meta && meta.notNull ? ' not null' : '') : c;
  const comment = meta && meta.comment ? String(meta.comment).trim() : '';
  return comment ? head + '\n' + comment : head;
}

function TreeRow({ depth, expandable, open, onToggle, icon, label, sub, tier, right, active, multi, muted, strong, pii, drag, connDrag, dbDrag, onClick, onCtx, onDbl, title, nodeId }) {
  const handle = onClick || (expandable ? onToggle : undefined);
  // Keys on a focused row. Keys typed in a child (a rename box) pass through.
  const onKeyDown = (e) => {
    if (e.target !== e.currentTarget) return;
    if (e.altKey || e.ctrlKey || e.metaKey) return;
    if (e.key === 'Enter' || e.key === ' ') {
      if (handle) { e.preventDefault(); handle(e); }
      return;
    }
    const tree = e.currentTarget.closest('.qh-tree');
    if (!tree) return;
    const rows = Array.from(tree.querySelectorAll('.qh-tr'));
    const levels = rows.map(r => parseInt(r.getAttribute('aria-level'), 10) || 1);
    const flags = rows.map(r => {
      const a = r.getAttribute('aria-expanded');
      return a === 'true' ? true : (a === 'false' ? false : undefined);
    });
    const move = qhTreeKeyTarget(levels, rows.indexOf(e.currentTarget), e.key, flags);
    if (!move) return;
    e.preventDefault();
    if (move.toggle) { if (onToggle) onToggle(); return; }
    const to = rows[move.focus];
    if (to && to !== e.currentTarget) to.focus();
  };
  const onFocus = (e) => { if (e.target === e.currentTarget) qhTreeRovingFix(e.currentTarget.closest('.qh-tree')); };
  // Names ellipsize in a narrow sidebar, so every row hovers its own full name —
  // rows with something more to say (a db's server/host, a server's engine/env)
  // pass an explicit title that already opens with the name.
  // It is `data-tip`, not `title`: the tree draws its own dark pill (see the tip
  // layer in SchemaTree), so a truncated name in the sidebar hovers the way a
  // label on a button does instead of waiting a second for the OS tooltip.
  const rowTitle = title || (typeof label === 'string' ? label : undefined);
  const draggable = !!drag || !!connDrag || !!dbDrag;
  // A database row in the flat view carries BOTH payloads: the SQL text (drop on
  // the editor inserts it) and its organizer key (drop on a group files it).
  const onDragStart = draggable
    ? (e) => {
      if (drag) e.dataTransfer.setData('text/plain', drag);
      if (connDrag) e.dataTransfer.setData('application/x-qh-conn', connDrag);
      if (dbDrag) e.dataTransfer.setData('application/x-qh-db', dbDrag);
      e.dataTransfer.effectAllowed = drag && (connDrag || dbDrag) ? 'copyMove' : (drag ? 'copy' : 'move');
    }
    : undefined;
  return (
    <div data-tip={rowTitle} data-node={nodeId} className={'qh-tr' + (active ? ' is-active' : '') + (multi ? ' is-multi' : '') + (muted ? ' is-muted' : '') + (strong ? ' is-strong' : '') + (pii ? ' is-pii' : '') + (drag ? ' is-drag' : '') + (connDrag ? ' is-conn-drag' : '') + (sub ? ' is-two' : '')}
      style={{ paddingLeft: (6 + depth * 14) + 'px' }} onClick={handle} onContextMenu={onCtx} onDoubleClick={onDbl}
      role="treeitem" aria-level={(depth || 0) + 1} aria-expanded={expandable ? !!open : undefined} aria-selected={!!active}
      tabIndex={active ? 0 : -1} onKeyDown={onKeyDown} onFocus={onFocus}
      draggable={draggable}
      onDragStart={onDragStart}>
      <span className="qh-tr-caret" onClick={expandable ? (e => { e.stopPropagation(); onToggle(); }) : undefined}>
        {expandable && <span className={'qh-caret' + (open ? ' is-open' : '')}><DBIcons.caret /></span>}
      </span>
      <span className="qh-tr-ic">{icon}</span>
      {/* A row that has to say WHERE it lives says it underneath, not beside:
          side by side, a 25-character server name and the database's own name
          fight over the same 200px and the name is what gets clipped. */}
      {sub
        ? <span className="qh-tr-main"><span className="qh-tr-label">{label}</span><span className="qh-db-srv">{sub}</span></span>
        : <span className="qh-tr-label">{label}</span>}
      {tier && <TierBadge tier={tier} sm />}
      {right}
    </div>
  );
}

function SchemaTree({ onImportData, onOpenRoles, onScriptCreate, onOpenReports, onInsertText, onOpenSql, bindOnClick, conns: allConns, schemaCache, onLoadSchema, rolesCache, onLoadRoles, active, open, setOpen, onPickDb, onOpenTable, onNewQuery, isSuper, canRefresh, onRefreshSchema, onReloadCatalog, hiddenDbs, onToggleHiddenDb, reveal, narrow, tagFilters, filterText, onToast }) {
  // Two tree options (2026-12-10), kept like the other small UI preferences:
  // a schema level under Tables, Views, Functions and Procedures, and the
  // tables and views of system schemas. Both are off by default.
  const [groupBy, setGroupBy] = React.useState(() => qhReadFlag(QH_TREE_GROUP_KEY));
  const [showSys, setShowSys] = React.useState(() => qhReadFlag(QH_TREE_SYS_KEY));
  // Written on a click only, so that a first page load does not send a stored
  // "off" to the server copy over an "on" from another device.
  const flipGroupBy = () => { const v = !groupBy; setGroupBy(v); qhWriteFlag(QH_TREE_GROUP_KEY, v); };
  const flipShowSys = () => { const v = !showSys; setShowSys(v); qhWriteFlag(QH_TREE_SYS_KEY, v); };
  // A `provider:aws` token in the search box narrows the TREE, not just the
  // dropdown: the list you then browse is the answer to what you typed.
  const tagConns = React.useMemo(() => (
    tagFilters && tagFilters.length ? (allConns || []).filter(c => qhTagMatch(c, tagFilters)) : (allConns || [])
  ), [allConns, tagFilters]);
  // The name part of the search narrows the tree too (qhTreeFilter). It
  // reads only what is already loaded, so typing never loads a schema.
  const fx = React.useMemo(() => qhTreeFilter(tagConns, filterText, { schemaCache, showSys }),
    [tagConns, filterText, schemaCache, showSys]);
  const conns = React.useMemo(() => (fx ? tagConns.filter(c => fx.show.has(c.id)) : tagConns), [tagConns, fx]);
  // While the filter is on, the open state is an overlay on top of `open`:
  // the path to each match opens, and a click changes only the overlay. When
  // the search is cleared the overlay goes away, so the tree is as it was.
  const fKey = fx ? String(filterText || '').trim().toLowerCase() + '|' + (showSys ? 1 : 0) : null;
  const [fOver, setFOver] = React.useState(null);
  const overlay = fx ? (fOver && fOver.key === fKey ? fOver.map : fx.open) : null;
  const isOpen = (id) => (overlay && id in overlay ? !!overlay[id] : !!open[id]);
  const setOverlay = (id, fn) => setFOver(prev => {
    const base = prev && prev.key === fKey ? prev.map : fx.open;
    return { key: fKey, map: { ...base, [id]: fn(base) } };
  });
  const tog = (id) => {
    if (fx) setOverlay(id, (base) => !(id in base ? !!base[id] : !!open[id]));
    else setOpen(o => ({ ...o, [id]: !o[id] }));
  };
  const [menu, setMenu] = React.useState(null);
  // `multiSel` is the multi-selection when the clicked row is part of it and it
  // has 2 or more items: the menu then shows the "N tables" group.
  // The menu opens at the pointer. qhUseFloatMenu moves it onto the screen.
  const openMenu = (e, c, db, table, multiSel) => { e.preventDefault(); hideTip(); const p = qhMenuPoint(e); setMenu({ x: p.x, y: p.y, c, db, table, multi: multiSel || null }); };
  // The menu of a function or procedure row: `routine` is its functionRefs entry.
  const openRoutineMenu = (e, c, db, routine) => { e.preventDefault(); hideTip(); const p = qhMenuPoint(e); setMenu({ x: p.x, y: p.y, c, db, routine }); };
  // The menu of a sequence, trigger, type or partition row. `key` is the
  // payload list it came from ('partitions' for a partition).
  const openObjectMenu = (e, c, db, key, r) => { e.preventDefault(); hideTip(); const p = qhMenuPoint(e); setMenu({ x: p.x, y: p.y, c, db, object: { key, r } }); };
  const menuRef = qhUseFloatMenu(menu, setMenu, () => setMenu(null));
  const newQ = (c, db) => { if (onNewQuery) onNewQuery(c, db); };

  // ----- multi-selection of tables and views (P2.10) -----
  // Ctrl/Cmd+click toggles a row, Shift+click selects the range from the last
  // clicked row. Items are { conn, db, schema, name } of ONE database
  // (qhTreeMultiPick). A plain click and Escape clear it.
  const [multi, setMulti] = React.useState({ sel: [], anchor: null });
  const multiKey = (x) => x.conn + '/' + x.db + '/' + (x.schema || '') + '.' + x.name;
  const multiKeys = React.useMemo(() => new Set(multi.sel.map(multiKey)), [multi]);
  const relClick = (e, item, order, tid) => {
    if (e && (e.ctrlKey || e.metaKey)) { e.preventDefault(); setMulti(m => qhTreeMultiPick(m, item, 'toggle')); return; }
    if (e && e.shiftKey) { e.preventDefault(); setMulti(m => qhTreeMultiPick(m, item, 'range', order())); return; }
    setMulti(m => (!m.sel.length && m.anchor && multiKey(m.anchor) === multiKey(item) ? m : { sel: [], anchor: item }));
    tog(tid);
  };
  const onTreeKey = (e) => {
    if (e.key === 'Escape' && multi.sel.length) setMulti({ sel: [], anchor: null });
  };
  // "SELECT with JOINs" and "SELECT * for each" open in a new tab on the
  // selection's database. Nothing runs. Without `onOpenSql` the tree opens a
  // new query tab and puts the SQL on the clipboard.
  const multiOpen = (kind) => {
    const m = menu;
    if (!m || !m.multi) return;
    const eng = qhEngineId(m.c.engine);
    const sql = kind === 'join'
      ? qhJoinScript(m.multi, schemaCache ? schemaCache[m.c.id + '/' + m.db.id] : null, eng)
      : qhEachSelectScript(m.multi, eng);
    const name = kind === 'join' ? m.multi.map(x => x.name).join(' + ') : m.multi.length + ' tables';
    if (onOpenSql) onOpenSql(m.c, m.db, name, sql + '\n');
    else {
      newQ(m.c, m.db);
      qhCopyText(sql).then(ok => onToast && onToast(ok ? 'The SQL is on the clipboard. Paste it in the new tab.' : 'Could not copy. The browser blocked clipboard access.'));
    }
    setMenu(null);
  };
  const multiCopy = () => {
    const m = menu;
    if (!m || !m.multi) return;
    const text = m.multi.map(x => qhQualify(m.c, m.db, x.name, x.schema)).join(', ');
    qhCopyText(text).then(ok => onToast && onToast(ok ? 'Copied ' + m.multi.length + ' names.' : 'Could not copy. The browser blocked clipboard access.'));
    setMenu(null);
  };

  // ----- the tree's own hover label -----
  // One fixed-position pill for the whole tree, driven by delegation off
  // `data-tip`. A per-row pseudo-element would be clipped by the sidebar's
  // scroll box (and would widen it), and the native title takes about a second
  // to appear — too slow for a list you scan.
  const [tip, setTip] = React.useState(null);
  const tipTimer = React.useRef(null);
  const tipFor = React.useRef(null);
  const hideTip = () => { clearTimeout(tipTimer.current); tipFor.current = null; setTip(t => (t ? null : t)); };
  const overTip = (e) => {
    const row = e.target.closest && e.target.closest('.qh-tr');
    const text = row && row.getAttribute('data-tip');
    if (!row || !text) { hideTip(); return; }
    // A part of the row with its own title (the end date, the disabled icon)
    // shows that title through the hover layer. One label at a time.
    const own = e.target.closest('[title], [data-qh-title]');
    if (own && row.contains(own)) { hideTip(); return; }
    if (tipFor.current === row) return;
    tipFor.current = row;
    clearTimeout(tipTimer.current);
    tipTimer.current = setTimeout(() => {
      const r = row.getBoundingClientRect();
      // OUTSIDE the pane, not under the row. Anchored below the row it covered
      // the two or three rows you were reading next — the operator's complaint
      // was not that the pill existed but that it sat on the list. It now hangs
      // off the sidebar's right edge, level with its row, over the editor gutter.
      const box = row.closest && row.closest('.qh-side-body');
      const bx = box ? box.getBoundingClientRect() : null;
      setTip({ text, x: (bx ? bx.right : r.right) + 8, y: Math.max(8, r.top - 2) });
    }, QH_HOVER_TIP_MS);   // the delay of every hover text (2026-12-02). It was 260,
                           // then 480 so that a pointer dragged down the tree did
                           // not fire a train of labels. Watch for that at 300.
  };
  // A pill anchored to a row that has since scrolled away points at nothing.
  React.useEffect(() => {
    if (!tip) return;
    const off = () => hideTip();
    window.addEventListener('scroll', off, true);
    window.addEventListener('wheel', off, { passive: true });
    return () => { window.removeEventListener('scroll', off, true); window.removeEventListener('wheel', off); };
  }, [tip]);
  React.useEffect(() => () => clearTimeout(tipTimer.current), []);

  // reveal a node found via search: scroll it into view within the sidebar and pulse it
  const treeRef = React.useRef(null);
  React.useEffect(() => {
    if (!reveal || !reveal.id) return;
    const root = treeRef.current; if (!root) return;
    const raf = requestAnimationFrame(() => {
      const el = root.querySelector('[data-node="' + reveal.id.replace(/"/g, '\\"') + '"]');
      if (!el) return;
      const sc = root.closest('.qh-side-body');
      if (sc) {
        const er = el.getBoundingClientRect(), sr = sc.getBoundingClientRect();
        if (er.top < sr.top + 8 || er.bottom > sr.bottom - 8) sc.scrollTop += (er.top - sr.top) - (sr.height / 2 - er.height / 2);
      }
      el.classList.remove('is-reveal'); void el.offsetWidth; el.classList.add('is-reveal');
      setTimeout(() => el.classList.remove('is-reveal'), 1600);
    });
    return () => cancelAnimationFrame(raf);
  }, [reveal]);

  // ----- user connection organization: favorites + folders (persisted) -----
  const [org, setOrg] = React.useState(() => { try { const o = JSON.parse(localStorage.getItem('qh.connorg.v1')); if (o && Array.isArray(o.favorites) && Array.isArray(o.folders)) return { favorites: o.favorites, folders: o.folders, dbFavorites: Array.isArray(o.dbFavorites) ? o.dbFavorites : [], dbFolders: Array.isArray(o.dbFolders) ? o.dbFolders : [] }; } catch (e) {} return { favorites: [], folders: [], dbFavorites: [], dbFolders: [] }; });
  React.useEffect(() => { try { localStorage.setItem('qh.connorg.v1', JSON.stringify(org)); } catch (e) {} }, [org]);
  // Server-grouped tree, or one flat list of every database the user can reach
  // (persisted). The flat view is for people who think in databases, not hosts:
  // which box a database sits on is an operational detail, so it moves to the
  // hover title — the endpoint is still one hover away when it matters.
  const [treeView, setTreeView] = React.useState(() => { try { const v = localStorage.getItem('qh.treeview.v1'); return v === 'dbs' || v === 'prov' ? v : 'servers'; } catch (e) { return 'servers'; } });
  React.useEffect(() => { try { localStorage.setItem('qh.treeview.v1', treeView); } catch (e) {} }, [treeView]);
  const [renaming, setRenaming] = React.useState(null);
  const [dropZone, setDropZone] = React.useState(null);
  const isFav = (id) => org.favorites.includes(id);
  const toggleFav = (id) => setOrg(o => ({ ...o, favorites: o.favorites.includes(id) ? o.favorites.filter(x => x !== id) : [...o.favorites, id] }));
  const folderOf = (id) => org.folders.find(f => f.conns.includes(id));
  const moveToFolder = (id, folderId) => setOrg(o => ({ ...o, folders: o.folders.map(f => ({ ...f, conns: f.id === folderId ? [...f.conns.filter(x => x !== id), id] : f.conns.filter(x => x !== id) })) }));
  const addFolder = (withConn) => { const id = 'fold_' + Date.now().toString(36); setOrg(o => ({ ...o, folders: [...o.folders, { id, name: 'New folder', conns: withConn ? [withConn] : [] }] })); setOpen(s => ({ ...s, ['grp:' + id]: true })); setRenaming(id); };
  const renameFolder = (id, name) => setOrg(o => ({ ...o, folders: o.folders.map(f => f.id === id ? { ...f, name: name || 'Folder' } : f) }));
  const deleteFolder = (id) => setOrg(o => ({ ...o, folders: o.folders.filter(f => f.id !== id) }));
  // A group header is open by default. While the filter is on, every group
  // starts open, so that no match hides in a closed group.
  const gOpen = (k) => (overlay && k in overlay ? overlay[k] !== false : (fx ? true : open[k] !== false));
  const gTog = (k) => {
    if (fx) setOverlay(k, (base) => !(k in base ? base[k] !== false : true));
    else setOpen(o => ({ ...o, [k]: !(o[k] !== false) }));
  };
  const openConnMenu = (e, c) => { e.preventDefault(); hideTip(); const p = qhMenuPoint(e); setMenu({ x: p.x, y: p.y, conn: c }); };
  const onDropZone = (zone, id) => { if (zone === 'fav') { if (!isFav(id)) toggleFav(id); } else if (zone === 'all') { moveToFolder(id, null); if (isFav(id)) toggleFav(id); } else { moveToFolder(id, zone); } };
  // The database view files DATABASES, not servers — same gestures, own keys
  // (`connId/dbId`), so favouriting `analytics` on prod-main does not drag
  // prod-replica's `analytics` along with it.
  const dbKey = (c, db) => c.id + '/' + db.id;
  // Databases hidden in this browser (qh.dbhide.v1, kept by App). They leave
  // every tree view until "Show" lists them again, dimmed.
  const hiddenSet = React.useMemo(() => new Set(hiddenDbs || []), [hiddenDbs]);
  const [showHidden, setShowHidden] = React.useState(false);
  const shownDbs = (c) => {
    const all = showHidden ? (c.databases || []) : (c.databases || []).filter(db => !hiddenSet.has(dbKey(c, db)));
    return fx && !fx.whole.has(c.id) ? all.filter(db => fx.show.has(dbKey(c, db))) : all;
  };
  const hiddenN = React.useMemo(() => (allConns || []).reduce((n, c) =>
    n + (c.databases || []).filter(db => hiddenSet.has(c.id + '/' + db.id)).length, 0), [allConns, hiddenSet]);
  // "as of 10:05" (today) or "as of 9 Nov 10:05": when QueryHub last read
  // this database's catalog, from the stamp the schema came with.
  const asOf = (c, db) => {
    const sch = schemaCache ? schemaCache[c.id + '/' + db.id] : null;
    const at = sch && sch.stamp && sch.stamp.at ? new Date(sch.stamp.at) : null;
    if (!at || isNaN(at)) return '';
    const hm = at.toLocaleTimeString('en-GB', { hour12: false, hour: '2-digit', minute: '2-digit' });
    return ' · as of ' + (at.toDateString() === new Date().toDateString() ? hm
      : at.toLocaleDateString('en-GB', { day: 'numeric', month: 'short' }) + ' ' + hm);
  };
  const isDbFav = (k) => org.dbFavorites.includes(k);
  const toggleDbFav = (k) => setOrg(o => ({ ...o, dbFavorites: o.dbFavorites.includes(k) ? o.dbFavorites.filter(x => x !== k) : [...o.dbFavorites, k] }));
  const dbFolderOf = (k) => org.dbFolders.find(f => f.dbs.includes(k));
  const moveDbToFolder = (k, folderId) => setOrg(o => ({ ...o, dbFolders: o.dbFolders.map(f => ({ ...f, dbs: f.id === folderId ? [...f.dbs.filter(x => x !== k), k] : f.dbs.filter(x => x !== k) })) }));
  const addDbFolder = (withDb) => { const id = 'dbf_' + Date.now().toString(36); setOrg(o => ({ ...o, dbFolders: [...o.dbFolders, { id, name: 'New folder', dbs: withDb ? [withDb] : [] }] })); setOpen(s => ({ ...s, ['grp:' + id]: true })); setRenaming(id); };
  const renameDbFolder = (id, name) => setOrg(o => ({ ...o, dbFolders: o.dbFolders.map(f => f.id === id ? { ...f, name: name || 'Folder' } : f) }));
  const deleteDbFolder = (id) => setOrg(o => ({ ...o, dbFolders: o.dbFolders.filter(f => f.id !== id) }));
  const onDropZoneDb = (zone, k) => { if (zone === 'dbfav') { if (!isDbFav(k)) toggleDbFav(k); } else if (zone === 'dball') { moveDbToFolder(k, null); if (isDbFav(k)) toggleDbFav(k); } else { moveDbToFolder(k, zone); } };
  const dz = (zone, kind) => {
    // Provider groups pass no zone: where a machine runs is a fact about the
    // machine, not a folder to file it in, so those headers accept no drop.
    if (!zone) return { active: false };
    const type = kind === 'db' ? 'application/x-qh-db' : 'application/x-qh-conn';
    return {
      active: dropZone === zone,
      onDragOver: (e) => { if (Array.from(e.dataTransfer.types).includes(type)) { e.preventDefault(); e.dataTransfer.dropEffect = 'move'; if (dropZone !== zone) setDropZone(zone); } },
      onDragLeave: () => setDropZone(z => (z === zone ? null : z)),
      onDrop: (e) => { e.preventDefault(); const id = e.dataTransfer.getData(type); setDropZone(null); if (id) (kind === 'db' ? onDropZoneDb : onDropZone)(zone, id); },
    };
  };
  const renderGroup = ({ zone, kind, gk, icon, favHead, label, count, actions, empty, emptyHint, body }) => {
    const z = dz(zone, kind);
    return (
      <div key={gk} className={'qh-grp-wrap' + (z.active ? ' is-dropzone' : '')} onDragOver={z.onDragOver} onDragLeave={z.onDragLeave} onDrop={z.onDrop}>
        <div className="qh-grp" onDoubleClick={() => gTog(gk)}>
          <button className="qh-grp-toggle" onClick={() => gTog(gk)} aria-label={gOpen(gk) ? 'Collapse' : 'Expand'}>{gOpen(gk) ? '−' : '+'}</button>
          <span className={'qh-grp-ic' + (favHead ? ' is-fav' : '')}>{icon}</span>
          {label}
          {count != null && <span className="qh-grp-count">{count}</span>}
          {actions && <span className="qh-grp-actions">{actions}</span>}
        </div>
        {gOpen(gk) && (empty ? <div className={'qh-grp-empty' + (z.active ? ' is-dropzone' : '')}>{emptyHint}</div> : body)}
      </div>
    );
  };

  // One database subtree, rendered from `base` depth so the same code serves the
  // server-grouped tree (server ▸ db ▸ …) and the flat database list.
  const dbNode = (c, db, base, rightExtra, dbDragKey, sub) => {
    const sid = c.id;
    const eng = qhEngineId(c.engine);
    const qi = (x) => qhQuoteIdentFor(x, eng);
    const did = sid + '/' + db.id;
    // Only an end within seven days shows in the tree. Other states stay quiet.
    const dbEnd = qhGrantEnd(db.grantEndsAt);
    const act = active && active.conn === c.id && active.db === db.id;
    const sch = schemaCache ? schemaCache[c.id + '/' + db.id] : null;
    const loaded = !!sch;
    // One entry per (schema, table). Iterating bare names collapsed two
    // same-named tables from different schemas into a single node (and a
    // duplicate React key) — real here: `crm` has 37 tables in `dba` and 35
    // in `public`.
    // The catalog list holds tables AND views. `Views` used to be drawn from
    // /schema on TOP of it, so every view appeared twice and the Tables count
    // was a lie — 77 of 84 live databases were mixed, one reading "Tables 41"
    // for 2 tables and 39 views. `k` on the ref decides the branch, through the
    // one rule in qh-data so the tree and fleet search cannot disagree.
    // qhTreeRelations also leaves out system schemas until "Show system
    // objects" is on.
    const schOf = (r) => qhRelSchema(c, db, sch, r);
    // With the filter on, a database that did not match by name shows only
    // the items that matched.
    const dbAll = !fx || fx.whole.has(sid) || fx.whole.has(did);
    const relAll = qhTreeRelations(c, db, sch, showSys);
    const keepRel = (branch) => (r) => fx.show.has(did + branch + '/' + schOf(r) + '.' + r.n);
    const rel = dbAll ? relAll : { tables: relAll.tables.filter(keepRel('/t')), views: relAll.views.filter(keepRel('/v')) };
    const qq = (name, s) => qhQualify(c, db, name, s);
    // The rows of one folder in the order the tree draws them: in schema
    // groups when "Group by schema" is on, else as they come.
    const ordered = (branch, list) => (groupBy
      ? qhGroupBySchema(list, schOf).filter(g => isOpen(qhTreeSchemaId(did, branch, g.schema))).reduce((a, g) => a.concat(g.items), [])
      : list);
    // Multi-select items of this database, and the visible ones top to bottom
    // for a Shift+click range (a closed folder adds none).
    const mItem = (r) => ({ conn: c.id, db: db.id, schema: schOf(r), name: r.n });
    const mOrder = () => (isOpen(did + '/t') ? ordered('/t', rel.tables) : []).concat(isOpen(did + '/v') ? ordered('/v', rel.views) : []).map(mItem);
    // One schema group row. `body` draws the items when the group is open.
    const schemaRow = (branch, g, body) => {
      const gid = qhTreeSchemaId(did, branch, g.schema);
      return (
        <React.Fragment key={gid}>
          <TreeRow depth={base + 2} expandable open={isOpen(gid)} onToggle={() => tog(gid)} muted nodeId={gid}
            icon={<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round"><path d="M12 3 3 7.5l9 4.5 9-4.5L12 3zM3 12l9 4.5 9-4.5M3 16.5 12 21l9-4.5"/></svg>}
            label={g.schema} title={'Schema ' + g.schema}
            right={<span className="qh-tr-count">{g.items.length}</span>} />
          {isOpen(gid) && g.items.map(body)}
        </React.Fragment>
      );
    };
    // The rows of one folder, with or without the schema level.
    const folderBody = (branch, list, render) => (groupBy
      ? qhGroupBySchema(list, branch === '/t' || branch === '/v' ? schOf : (r) => r.s || '').map(g => schemaRow(branch, g, (r) => render(r, 1)))
      : list.map(r => render(r, 0)));
    // Tables and views render identically — a view has columns, opens on
    // double-click and drags into the editor exactly like a table, which it
    // already did while it sat under Tables. Moving it must not cost it that,
    // so this is one renderer parameterised by branch, not a second one.
    // One partition row, and the rows under it when it is partitioned itself.
    // A PostgreSQL partition is a table: it drags, double-click inserts its
    // name and the menu offers SELECT and the CREATE script. A SQL Server
    // partition has no name of its own, so it only shows its bound and rows.
    const partRow = (p, depth, prefix) => {
      const id = prefix + '/' + (p.s || '') + '.' + p.n;
      const named = p.num == null;
      const name = named ? qq(p.n, p.s) : undefined;
      const kids = p.sub ? qhPartitionsOf(sch, p.s, p.n) : [];
      return (
        <React.Fragment key={id}>
          <TreeRow depth={depth} expandable={kids.length > 0} open={isOpen(id)} onToggle={() => tog(id)} nodeId={id}
            icon={TICN.part()} label={qhPartitionLabel(p)} title={qhPartitionTitle(p)} drag={name}
            onDbl={named && onInsertText ? () => onInsertText(name) : undefined}
            onCtx={named ? (e) => openObjectMenu(e, c, db, 'partitions', p) : undefined}
            right={<>{p.bound && <span className="qh-col-type">{p.bound}</span>}{p.rows != null && <span className="qh-tr-rows">{qhFmtRows(p.rows)}</span>}</>} />
          {kids.length > 0 && isOpen(id) && kids.map(k => partRow(k, depth + 1, id))}
        </React.Fragment>
      );
    };
    // `lift` is 1 under a schema group: the row moves one level down and its
    // label is the bare name, because the group row already names the schema.
    const relNode = (branch, ref, lift) => {
      const up = lift || 0;
      const tb = ref.n;
      const tsch = schOf(ref);
      const tid = did + branch + '/' + tsch + '.' + tb;
      const td = sch && (sch.tables[tsch + '.' + tb] || sch.tables[tb]) ? (sch.tables[tsch + '.' + tb] || sch.tables[tb]) : null;
      const cols = td ? td.columns : [];
      const idxs = td ? td.indexes : [];
      const approx = td ? td.approxRows : null;
      const isView = branch === '/v';
      const mit = { conn: c.id, db: db.id, schema: tsch, name: tb };
      const inMulti = multiKeys.has(multiKey(mit));
      return (
        <div key={tid}>
          <TreeRow depth={base + 2 + up} expandable open={isOpen(tid)} onToggle={() => tog(tid)} icon={isView ? TICN.view() : TICN.table()} label={up ? tb : tsch + '.' + tb}
            title={qhCommentTitle(tsch + '.' + tb, td && td.comment) || (up ? tsch + '.' + tb : undefined)} drag={qq(tb, tsch)} nodeId={tid}
            multi={inMulti} onClick={(e) => relClick(e, mit, mOrder, tid)}
            onDbl={() => onOpenTable(c, db, tb)} onCtx={(e) => openMenu(e, c, db, tb, inMulti && multi.sel.length >= 2 ? multi.sel : null)}
            right={<>{approx != null && <span className="qh-tr-rows" title={qhCount(approx, 'row') + ' (est.)'}>{qhFmtRows(approx)}</span>}<button className="qh-tr-run" title="Open SELECT" onClick={(e) => { e.stopPropagation(); onOpenTable(c, db, tb); }}>{TICN.run()}</button></>} />
          {isOpen(tid) && (
            <>
              <TreeRow depth={base + 3 + up} expandable open={isOpen(tid + '/c')} onToggle={() => tog(tid + '/c')} muted drag={qhQuoteList(cols.map(cc => cc.name))} icon={TICN.folder(isOpen(tid + '/c'))} label="Columns" right={<span className="qh-tr-count">{loaded ? cols.length : '…'}</span>} />
              {isOpen(tid + '/c') && cols.map(col => {
                const cpii = !!col.pii;
                return <TreeRow key={col.name} depth={base + 4 + up} pii={cpii} muted drag={qhQuoteIdent(col.name)} nodeId={tid + '/c/' + col.name} icon={TICN.col(col, cpii)} label={col.name} title={qhCommentTitle(col.name, col.comment)}
                  right={<span className="qh-col-type">{col.type}{col.nullable ? '' : ' ·nn'}</span>} />;
              })}
              {/* Dropped when there is nothing in it, rather than when the
                  relation is a view: a matview HAS indexes in the engine, but
                  `/schema` does not send them for anything in the views array
                  (CODE, 2026-09-15), so a kind-based rule would draw an empty
                  folder on every matview. Length-based, so the folder appears
                  by itself the day the payload carries them. */}
              {(!isView || idxs.length > 0) && (
                <>
                  <TreeRow depth={base + 3 + up} expandable open={isOpen(tid + '/i')} onToggle={() => tog(tid + '/i')} muted icon={TICN.folder(isOpen(tid + '/i'))} label="Indexes" right={<span className="qh-tr-count">{loaded ? idxs.length : '…'}</span>} />
                  {isOpen(tid + '/i') && idxs.map(ix => (
                    <TreeRow key={ix.name} depth={base + 4 + up} muted drag={qhQuoteIdent(ix.name)} icon={TICN.index(ix.unique)} label={ix.name}
                      right={<span className="qh-col-type">{(ix.cols || []).join(', ')}{ix.include && ix.include.length ? ' include (' + ix.include.join(', ') + ')' : ''}{ix.unique ? ' ·uniq' : ''}</span>} />
                  ))}
                </>
              )}
              {/* Partitions (2026-12-10, row 2.10): only on a partitioned table.
                  The count is from /schema. The rows are from GET .../objects. */}
              {!isView && td && td.partitionCount > 0 && (
                <>
                  <TreeRow depth={base + 3 + up} expandable open={isOpen(tid + '/p')} onToggle={() => tog(tid + '/p')} muted nodeId={tid + '/p'}
                    icon={TICN.folder(isOpen(tid + '/p'))} label="Partitions" title={'Partitions' + (td.partitionKey ? '\n' + td.partitionKey : '')}
                    right={<span className="qh-tr-count">{td.partitionCount}</span>} />
                  {isOpen(tid + '/p') && qhPartitionsOf(sch, tsch, tb).map(p => partRow(p, base + 4 + up, tid + '/p'))}
                </>
              )}
            </>
          )}
        </div>
      );
    };
    // Functions and Procedures (2026-12-10, gap A2), from `functionRefs` of
    // GET /connections. A folder with nothing in it is not drawn, and an engine
    // without a routine scan (ClickHouse, Athena) gets no folder at all
    // (qhSplitRoutines). A row drags its qualified name into the editor, and a
    // double-click inserts that name at the caret. Nothing runs.
    const rtAll = qhSplitRoutines(c, db);
    const keepRt = (branch) => (r) => fx.show.has(qhTreeRoutineId(did, branch, r));
    const routines = dbAll ? rtAll : { functions: rtAll.functions.filter(keepRt('/fn')), procedures: rtAll.procedures.filter(keepRt('/pr')) };
    const routineFolder = (branch, label, list, icon) => (
      <React.Fragment key={did + branch}>
        <TreeRow depth={base + 1} expandable open={isOpen(did + branch)} onToggle={() => tog(did + branch)} muted nodeId={did + branch}
          icon={TICN.folder(isOpen(did + branch))} label={label} right={<span className="qh-tr-count">{list.length}</span>} />
        {isOpen(did + branch) && folderBody(branch, list, (r, up) => {
          const rid = qhTreeRoutineId(did, branch, r);
          const name = qq(r.n, r.s);
          return <TreeRow key={rid} depth={base + 2 + up} nodeId={rid} icon={icon} label={up ? qhRoutineLabel({ ...r, s: null }) : qhRoutineLabel(r)} title={qhRoutineTitle(r)} drag={name}
            onDbl={onInsertText ? () => onInsertText(name) : undefined} onCtx={(e) => openRoutineMenu(e, c, db, r)} />;
        })}
      </React.Fragment>
    );
    // Sequences, Triggers and Types (2026-12-10, row 2.10), from GET .../objects
    // (qhTreeObjects). They work like Functions: no folder when empty, the
    // filter and "Group by schema" apply, a row drags and a double-click
    // inserts its name. A cut list shows "+" after its count.
    const obAll = qhTreeObjects(c, sch, showSys);
    const objFolder = (key, branch, label) => {
      const list = dbAll ? obAll[key] : obAll[key].filter(r => fx.show.has(qhTreeObjectId(did, branch, r)));
      if (!list.length) return null;
      const cut = !!(sch && sch.objects && sch.objects.truncated && sch.objects.truncated[key]);
      return (
        <React.Fragment key={did + branch}>
          <TreeRow depth={base + 1} expandable open={isOpen(did + branch)} onToggle={() => tog(did + branch)} muted nodeId={did + branch}
            icon={TICN.folder(isOpen(did + branch))} label={label}
            title={cut ? label + '\nThe list is too long. The tree shows the first ' + list.length + '.' : undefined}
            right={<span className="qh-tr-count">{list.length}{cut ? '+' : ''}</span>} />
          {isOpen(did + branch) && folderBody(branch, list, (r, up) => {
            const oid = qhTreeObjectId(did, branch, r);
            const name = qhObjectName(c, db, key, r);
            return <TreeRow key={oid} depth={base + 2 + up} nodeId={oid} icon={TICN[key]()} label={qhObjectLabel(key, r, !!up)} title={qhObjectTitle(key, r)} drag={name}
              muted={key === 'triggers' && r.enabled === false}
              onDbl={onInsertText ? () => onInsertText(name) : undefined} onCtx={(e) => openObjectMenu(e, c, db, key, r)} />;
          })}
        </React.Fragment>
      );
    };
    return (
      <div key={did}>
        <TreeRow depth={base} expandable open={isOpen(did)} onToggle={() => { tog(did); onLoadSchema && onLoadSchema(c.id, db.id); if (bindOnClick && onPickDb) onPickDb(c, db); }}
          icon={rightExtra !== undefined ? <img className="qh-engine-logo" src={qhEngineLogo(c)} alt={qhEngine(c).label} draggable={false} /> : TICN.db()}
          label={db.name} sub={sub} tier={db.tier} active={act} muted={hiddenSet.has(did)} drag={qhQuoteIdent(db.name)} dbDrag={dbDragKey} nodeId={did}
          title={(rightExtra !== undefined ? [db.name, c.name + ' · ' + c.engine, c.host ? c.host + (c.port ? ':' + c.port : '') : '', qhHosting(c)] : [db.name]).concat(['Click uses it in a blank tab.', 'Double-click opens a new query.', 'Right-click shows more.']).filter(Boolean).join('\n')}
          right={dbEnd && dbEnd.state === 'soon' ? <><span className="qh-tr-endsoon" title={dbEnd.title}>{dbEnd.short}</span>{rightExtra}</> : rightExtra}
          onCtx={(e) => openMenu(e, c, db)} onDbl={() => newQ(c, db)} />
        {isOpen(did) && (
          <>
            {/* With the filter on, a folder without a match is not drawn. */}
            {(dbAll || rel.tables.length > 0) && (
              <>
                <TreeRow depth={base + 1} expandable open={isOpen(did + '/t')} onToggle={() => tog(did + '/t')} muted drag={rel.tables.map(r => qq(r.n, r.s)).join(', ')}
                  icon={TICN.folder(isOpen(did + '/t'))} label="Tables" right={<span className="qh-tr-count">{rel.tables.length}</span>} />
                {isOpen(did + '/t') && folderBody('/t', rel.tables, (r, up) => relNode('/t', r, up))}
              </>
            )}
            {rel.views.length > 0 && (
              <>
                <TreeRow depth={base + 1} expandable open={isOpen(did + '/v')} onToggle={() => tog(did + '/v')} muted drag={rel.views.map(r => qq(r.n, r.s)).join(', ')} icon={TICN.folder(isOpen(did + '/v'))} label="Views" right={<span className="qh-tr-count">{rel.views.length}</span>} />
                {isOpen(did + '/v') && folderBody('/v', rel.views, (r, up) => relNode('/v', r, up))}
              </>
            )}
            {routines.functions.length > 0 && routineFolder('/fn', 'Functions', routines.functions, TICN.fn())}
            {routines.procedures.length > 0 && routineFolder('/pr', 'Procedures', routines.procedures, TICN.proc())}
            {QH_TREE_OBJECT_FOLDERS.map(([key, branch, label]) => objFolder(key, branch, label))}
            {isSuper && dbAll && (
              <>
                {qhEngine(c).catalogLabel && <TreeRow depth={base + 1} expandable open={isOpen(did + '/sys')} onToggle={() => tog(did + '/sys')} muted icon={TICN.sys()} label={qhEngine(c).catalogLabel} />}
                {qhEngine(c).catalogLabel && isOpen(did + '/sys') && Object.entries(qhEngine(c).system).map(([grp, objs]) => (
                  <React.Fragment key={grp}>
                    <TreeRow depth={base + 2} expandable open={isOpen(did + '/sys/' + grp)} onToggle={() => tog(did + '/sys/' + grp)} muted icon={TICN.folder(isOpen(did + '/sys/' + grp))} label={grp} right={<span className="qh-tr-count">{objs.length}</span>} />
                    {isOpen(did + '/sys/' + grp) && objs.map(o => (
                      // Quote each part: `sys.objects` is a schema and a name,
                      // not one identifier with a dot in it.
                      <TreeRow key={o} depth={base + 3} muted drag={String(o).split('.').map(qi).join('.')} icon={TICN.view()} label={o} />
                    ))}
                  </React.Fragment>
                ))}
              </>
            )}
          </>
        )}
      </div>
    );
  };

  const serverNode = (c) => {
        const sid = c.id;
        const eng = qhEngineId(c.engine);
        const qi = (x) => qhQuoteIdentFor(x, eng);
        const ql = (a) => (a || []).map(qi).join(', ');
        return (
          <div key={sid}>
            <TreeRow depth={0} expandable open={isOpen(sid)} onToggle={() => tog(sid)} strong
              title={[c.name, c.engine + ' · ' + c.env, (c.host || '') + (c.host && c.port ? ':' + c.port : ''), qhHosting(c), c.disabled ? 'disabled — still answers, with stale data' : ''].filter(Boolean).join('\n')}
              icon={<img className="qh-engine-logo" src={qhEngineLogo(c)} alt={qhEngine(c).label} draggable={false} />} label={srvLabel(c)} connDrag={sid}
              // A disabled connection stays in an admin's list so their saved
              // queries and history can still resolve its alias — but it has to
              // SAY so, because the reason a target gets disabled is that nobody
              // should query it any more, and a retired instance still answers:
              // it just holds stale data. That is the accident this label exists
              // to prevent: a target retired the same day was still sitting in
              // the picker looking exactly like the live one.
              right={<>{qhConnIdentity(c)}{c.disabled && <span className="qh-conn-off is-icon" aria-label="Disabled" title="Disabled — retired or parked. It would still answer, with stale data. Pick it only deliberately.">{TICN.off()}</span>}</>}
              onCtx={(e) => openConnMenu(e, c)} onDbl={() => { newQ(c, c.databases[0]); }} />
            {isOpen(sid) && (<>
            {shownDbs(c).map(db => dbNode(c, db, 1))}
            {isSuper && (!fx || fx.whole.has(sid)) && (
              <>
                <TreeRow depth={1} expandable open={isOpen(sid + '/roles')} onToggle={() => { tog(sid + '/roles'); onLoadRoles && onLoadRoles(c.id); }} muted icon={TICN.roles()} label={qhEngine(c).rolesLabel} right={<span className="qh-tr-count">{rolesCache && rolesCache[c.id] ? rolesCache[c.id].length : '…'}</span>}
                  onCtx={onOpenRoles ? (e) => { e.preventDefault(); hideTip(); const p = qhMenuPoint(e); setMenu({ x: p.x, y: p.y, rolesOf: c }); } : undefined} />
                {isOpen(sid + '/roles') && ((rolesCache && rolesCache[c.id]) || []).map(role => (
                  <TreeRow key={role.name} depth={2} muted drag={qi(role.name)} icon={TICN.role(role)} label={role.name}
                    right={<span className="qh-role-note">{role.sup ? 'superuser' : role.note}{role.login ? '' : ' · nologin'}</span>} />
                ))}
              </>
            )}
            </>)}
          </div>
        );
  };

  // The head every target in the fleet shares (`svc-prod-`) is dimmed, and
  // hidden outright while the sidebar is narrow — see qhFleetPrefixes.
  const foldPre = React.useMemo(() => qhFleetPrefixes(conns), [conns]);
  const srvLabel = (c) => { const sp = qhSplitName(c.name, foldPre); return sp[0] ? <><span className="qh-name-pre">{sp[0]}</span>{sp[1]}</> : c.name; };

  const favServers = conns.filter(c => isFav(c.id));
  const ungrouped = conns.filter(c => !folderOf(c.id));
  // Every database the caller can reach. The server decides what is in this
  // list — GET /connections already returns only granted targets.
  const flatDbs = React.useMemo(() => {
    const rows = [];
    (conns || []).forEach(c => shownDbs(c).forEach(db => rows.push({ c, db })));
    // Alphabetical, but disabled targets LAST — GET /connections already sends
    // them last (`enabled DESC, alias`) and a flat name sort would fold a
    // retired server back in among the live ones (CODE brief 2026-08-20 §5).
    rows.sort((a, b) => (a.c.disabled ? 1 : 0) - (b.c.disabled ? 1 : 0) || a.db.name.localeCompare(b.db.name) || a.c.name.localeCompare(b.c.name));
    return rows;
  }, [conns, hiddenSet, showHidden, fx]);
  // Two servers can hold a database of the same name (users on prod-main and on
  // prod-replica). Pretending they are one row would be a lie, so those rows
  // carry the server name; the unambiguous ones stay clean.
  const dupDbNames = React.useMemo(() => {
    const seen = {}, dup = new Set();
    flatDbs.forEach(({ db }) => { if (seen[db.name]) dup.add(db.name); seen[db.name] = 1; });
    return dup;
  }, [flatDbs]);
  // `rightExtra` must stay defined (never undefined): dbNode reads that as "this
  // is the flat database list" and draws the engine logo as the row icon.
  const dbRow = (row) => dbNode(row.c, row.db, 0, (
    <>{qhConnIdentity(row.c)}{row.c.disabled && <span className="qh-conn-off is-icon" aria-label="Disabled" title="Disabled — retired or parked. It would still answer, with stale data. Pick it only deliberately.">{TICN.off()}</span>}</>
  ), dbKey(row.c, row.db), dupDbNames.has(row.db.name) ? srvLabel(row.c) : null);
  const favDbs = flatDbs.filter(r => isDbFav(dbKey(r.c, r.db)));
  const ungroupedDbs = flatDbs.filter(r => !dbFolderOf(dbKey(r.c, r.db)));
  // Provider view: the fleet grouped by who runs the machine (and which service
  // of theirs), so “which of these is on Huawei” is one glance instead of
  // fourteen hovers. Rows are the same server rows — only the grouping differs.
  const provGroups = React.useMemo(() => qhProviderGroups(conns), [conns]);
  const ICN_STAR = <svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor" stroke="currentColor" strokeWidth="1.3" strokeLinejoin="round"><path d="M12 3l2.6 5.3 5.9.9-4.3 4.1 1 5.8L12 16.9 6.8 19.2l1-5.8L3.5 9.2l5.9-.9z"/></svg>;
  const ICN_RENAME = <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round"><path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 013 3L7 19l-4 1 1-4z"/></svg>;
  const ICN_FOLDER_DEL = <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M3 6h18M8 6V4a1 1 0 011-1h6a1 1 0 011 1v2M19 6l-1 14a2 2 0 01-2 2H8a2 2 0 01-2-2L5 6"/></svg>;
  const ICN_FOLDER_NEW = <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round"><path d="M3 7a2 2 0 012-2h4l2 2h8a2 2 0 012 2v9a2 2 0 01-2 2H5a2 2 0 01-2-2z"/><path d="M12 11v6M9 14h6"/></svg>;
  const ICN_REFRESH = <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M21 12a9 9 0 11-3-6.7M21 4v5h-5"/></svg>;
  const ICN_EYE_OFF = <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M10.6 5.1A10 10 0 0112 5c6 0 10 7 10 7a17 17 0 01-3.2 4M6.6 6.6A17 17 0 002 12s4 7 10 7a9.7 9.7 0 005.4-1.6M9.9 9.9a3 3 0 004.2 4.2M3 3l18 18"/></svg>;
  const ICN_COPY = <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 01-2-2V4a2 2 0 012-2h9a2 2 0 012 2v1"/></svg>;
  // host:port — plus /database when the gesture started on a database row, since
  // that is the whole connection string a driver wants. No host, no copy: the
  // alias was the old fallback and it is not a degraded endpoint, it is a wrong
  // one — it looks like a hostname and resolves nowhere. Both call sites are
  // gated on a real host, so this is the guard for the third one somebody adds.
  const copyEndpoint = (c, db) => {
    if (!c.host) { onToast && onToast('No endpoint recorded for ' + c.name + '.'); return; }
    const ep = c.host + (c.port ? ':' + c.port : '') + (db ? '/' + db.name : '');
    qhCopyText(ep).then(ok => onToast && onToast(ok ? 'Copied ' + ep : 'Could not copy — the browser blocked clipboard access.'));
  };

  return (
    <div className={'qh-tree' + (narrow ? ' is-narrow' : '')} ref={treeRef} onMouseOver={overTip} onMouseLeave={hideTip} onDragStart={hideTip}
      onKeyDown={onTreeKey} role="tree" aria-label="Connections">
      <QhTreeRoving treeRef={treeRef} />
      <div className="qh-treeview" role="group" aria-label="Browse by">
        <button className={treeView === 'servers' ? 'is-on' : ''} onClick={() => setTreeView('servers')} aria-label="Server view">
          {TICN.server()}<span>Server view</span>
        </button>
        <button className={treeView === 'dbs' ? 'is-on' : ''} onClick={() => setTreeView('dbs')} aria-label="Database view">
          {TICN.db()}<span>Database view</span>
        </button>
        <button className={treeView === 'prov' ? 'is-on' : ''} onClick={() => setTreeView('prov')} aria-label="Provider view">
          {TICN.cloud()}<span>Provider view</span>
        </button>
        {/* Two on/off options, in the same style as the view buttons. */}
        <button className={groupBy ? 'is-on' : ''} onClick={flipGroupBy} aria-pressed={groupBy} aria-label="Group by schema">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round"><path d="M12 3 3 7.5l9 4.5 9-4.5L12 3zM3 12l9 4.5 9-4.5M3 16.5 12 21l9-4.5"/></svg>
          <span>Group by schema</span>
        </button>
        <button className={showSys ? 'is-on' : ''} onClick={flipShowSys} aria-pressed={showSys} aria-label="Show system objects">
          {TICN.sys()}<span>Show system objects</span>
        </button>
        <span className="qh-treeview-n">{treeView === 'dbs'
          ? flatDbs.length + ' databases'
          : treeView === 'prov'
            ? provGroups.length + (provGroups.length === 1 ? ' provider' : ' providers')
            : conns.length + (conns.length !== (allConns || []).length ? ' of ' + (allConns || []).length : '') + ' servers'}</span>
      </div>

      {treeView === 'prov' ? (<>
      {provGroups.map(g => renderGroup({ gk: 'grp:prov:' + g.key,
        icon: g.providerId
          ? <img className="qh-engine-logo qh-prov-logo" src={qhProviderLogo(g.providerId)} alt="" draggable={false} />
          : TICN.cloud(),
        label: <span className="qh-grp-label">{g.label}</span>, count: g.conns.length,
        body: g.conns.map(serverNode) }))}
      {provGroups.length === 0 && <div className="qh-grp-empty">No connection matches that filter.</div>}
      </>) : treeView === 'dbs' ? (<>
      {renderGroup({ kind: 'db', zone: 'dbfav', gk: 'grp:dbfav', favHead: true, icon: ICN_STAR,
        label: <span className="qh-grp-label">Favorites</span>, count: favDbs.length || null,
        empty: favDbs.length === 0, emptyHint: 'Drag a database here, or right-click → Add to favorites.',
        body: favDbs.map(dbRow) })}

      {org.dbFolders.map(f => {
        const list = flatDbs.filter(r => f.dbs.includes(dbKey(r.c, r.db)));
        return renderGroup({ kind: 'db', zone: f.id, gk: 'grp:' + f.id,
          icon: TICN.folder(gOpen('grp:' + f.id)),
          label: renaming === f.id
            ? <input className="qh-grp-rename" autoFocus defaultValue={f.name} onClick={e => e.stopPropagation()}
                onKeyDown={e => { if (e.key === 'Enter') { renameDbFolder(f.id, e.target.value.trim()); setRenaming(null); } else if (e.key === 'Escape') setRenaming(null); }}
                onBlur={e => { renameDbFolder(f.id, e.target.value.trim()); setRenaming(null); }} />
            : <span className="qh-grp-label">{f.name}</span>,
          count: renaming === f.id ? null : (list.length || null),
          actions: (<>
            <button className="qh-grp-act" title="Rename" onClick={(e) => { e.stopPropagation(); setRenaming(f.id); }}>{ICN_RENAME}</button>
            <button className="qh-grp-act" title="Delete folder" onClick={(e) => { e.stopPropagation(); deleteDbFolder(f.id); }}>{ICN_FOLDER_DEL}</button>
          </>),
          empty: list.length === 0, emptyHint: 'Empty — drag databases here.',
          body: list.map(dbRow) });
      })}

      {renderGroup({ kind: 'db', zone: 'dball', gk: 'grp:alldbs',
        icon: TICN.db(), label: <span className="qh-grp-label">All databases</span>, count: ungroupedDbs.length || null,
        actions: (<button className="qh-grp-act" title="New folder" onClick={(e) => { e.stopPropagation(); addDbFolder(); }}>{ICN_FOLDER_NEW}</button>),
        empty: ungroupedDbs.length === 0, emptyHint: 'Every database is filed in a folder above.',
        body: ungroupedDbs.map(dbRow) })}
      </>) : (<>
      {renderGroup({ zone: 'fav', gk: 'grp:fav', favHead: true,
        icon: <svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor" stroke="currentColor" strokeWidth="1.3" strokeLinejoin="round"><path d="M12 3l2.6 5.3 5.9.9-4.3 4.1 1 5.8L12 16.9 6.8 19.2l1-5.8L3.5 9.2l5.9-.9z"/></svg>,
        label: <span className="qh-grp-label">Favorites</span>, count: favServers.length || null,
        empty: favServers.length === 0, emptyHint: 'Drag a connection here, or right-click → Add to favorites.',
        body: favServers.map(serverNode) })}

      {org.folders.map(f => {
        const list = conns.filter(c => f.conns.includes(c.id));
        return renderGroup({ zone: f.id, gk: 'grp:' + f.id,
          icon: TICN.folder(gOpen('grp:' + f.id)),
          label: renaming === f.id
            ? <input className="qh-grp-rename" autoFocus defaultValue={f.name} onClick={e => e.stopPropagation()}
                onKeyDown={e => { if (e.key === 'Enter') { renameFolder(f.id, e.target.value.trim()); setRenaming(null); } else if (e.key === 'Escape') setRenaming(null); }}
                onBlur={e => { renameFolder(f.id, e.target.value.trim()); setRenaming(null); }} />
            : <span className="qh-grp-label">{f.name}</span>,
          count: renaming === f.id ? null : (list.length || null),
          actions: (<>
            <button className="qh-grp-act" title="Rename" onClick={(e) => { e.stopPropagation(); setRenaming(f.id); }}><svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round"><path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 013 3L7 19l-4 1 1-4z"/></svg></button>
            <button className="qh-grp-act" title="Delete folder" onClick={(e) => { e.stopPropagation(); deleteFolder(f.id); }}><svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M3 6h18M8 6V4a1 1 0 011-1h6a1 1 0 011 1v2M19 6l-1 14a2 2 0 01-2 2H8a2 2 0 01-2-2L5 6"/></svg></button>
          </>),
          empty: list.length === 0, emptyHint: 'Empty — drag connections here.',
          body: list.map(serverNode) });
      })}

      {renderGroup({ zone: 'all', gk: 'grp:all',
        icon: TICN.server(), label: <span className="qh-grp-label">All connections</span>, count: ungrouped.length || null,
        actions: (<button className="qh-grp-act" title="New folder" onClick={(e) => { e.stopPropagation(); addFolder(); }}><svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round"><path d="M3 7a2 2 0 012-2h4l2 2h8a2 2 0 012 2v9a2 2 0 01-2 2H5a2 2 0 01-2-2z"/><path d="M12 11v6M9 14h6"/></svg></button>),
        empty: ungrouped.length === 0, emptyHint: 'Every connection is filed in a folder above.',
        body: ungrouped.map(serverNode) })}
      </>)}

      {fx && fx.n === 0 && <div className="qh-grp-empty">Nothing in the tree matches “{String(filterText).trim()}”.</div>}

      {hiddenN > 0 && (
        <div className="qh-dbhide-line">
          {hiddenN} hidden {hiddenN === 1 ? 'database' : 'databases'}{' · '}
          <button type="button" onClick={() => setShowHidden(v => !v)}>{showHidden ? 'Hide again' : 'Show'}</button>
        </div>
      )}

      {menu && (
        <>
          <div className="qh-ctx-backdrop" onClick={() => setMenu(null)} onContextMenu={(e) => { e.preventDefault(); setMenu(null); }} />
          <div className={'qh-ctxmenu' + (menu.table || menu.routine || menu.object ? ' qh-ctxmenu-wide' : '')} ref={menuRef} style={{ left: menu.x, top: menu.y }}>
            {menu.object ? (() => {
              // A sequence, trigger, type or PostgreSQL partition. "Script as
              // CREATE" shows only where GET .../ddl can script the kind: a
              // partition (a table) and a SQL Server table trigger.
              const { key, r } = menu.object;
              const isPart = key === 'partitions';
              const name = isPart ? qhQualify(menu.c, menu.db, r.n, r.s) : qhObjectName(menu.c, menu.db, key, r);
              const canScript = isPart || qhObjectScriptable(menu.c, key, r);
              return (
                <>
                  <div className="qh-ctx-title">{isPart ? qhPartitionLabel(r) : qhObjectLabel(key, r)}</div>
                  {onInsertText && <button onClick={() => { onInsertText(name); setMenu(null); }}>
                    <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M12 4v10M8 10l4 4 4-4M5 19h14"/></svg>Insert name at caret
                  </button>}
                  {isPart && onOpenSql && <button onClick={() => { onOpenSql(menu.c, menu.db, r.n, 'SELECT *\nFROM ' + name + '\nLIMIT 100;\n'); setMenu(null); }}>
                    {TICN.table()}Select top 100 rows
                  </button>}
                  {canScript && onScriptCreate && <button onClick={() => { onScriptCreate(menu.c, menu.db, name); setMenu(null); }}>
                    <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M14 3H6a2 2 0 00-2 2v14a2 2 0 002 2h12a2 2 0 002-2V9z"/><path d="M14 3v6h6M9 14l-2 2 2 2M15 14l2 2-2 2"/></svg>Script as CREATE
                  </button>}
                  <button onClick={() => { qhCopyText(name); setMenu(null); }}>
                    {ICN_COPY}Copy name
                  </button>
                </>
              );
            })() : menu.rolesOf ? (
              <>
                {/* Roles and grants (2026-12-10): super-admin only. Opens on the
                    connection's first database. The database menu picks one. */}
                <div className="qh-ctx-title">{qhEngine(menu.rolesOf).rolesLabel}</div>
                <button onClick={() => { onOpenRoles(menu.rolesOf, null); setMenu(null); }}>
                  {TICN.roles()}Roles and grants
                </button>
              </>
            ) : menu.routine ? (
              <>
                {/* A function or procedure. "Script as CREATE" uses the same
                    GET .../ddl route as a table: pg_ddl.py and mssql_exec.py
                    return the definition of a function or a procedure. */}
                <div className="qh-ctx-title">{qhRoutineLabel(menu.routine)}</div>
                {onInsertText && <button onClick={() => { onInsertText(qhQualify(menu.c, menu.db, menu.routine.n, menu.routine.s)); setMenu(null); }}>
                  <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M12 4v10M8 10l4 4 4-4M5 19h14"/></svg>Insert name at caret
                </button>}
                <button onClick={() => { newQ(menu.c, menu.db); setMenu(null); }}>
                  <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round"><path d="M12 5v14M5 12h14"/></svg>New query here
                </button>
                {onScriptCreate && <button onClick={() => { onScriptCreate(menu.c, menu.db, qhQualify(menu.c, menu.db, menu.routine.n, menu.routine.s)); setMenu(null); }}>
                  <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M14 3H6a2 2 0 00-2 2v14a2 2 0 002 2h12a2 2 0 002-2V9z"/><path d="M14 3v6h6M9 14l-2 2 2 2M15 14l2 2-2 2"/></svg>Script as CREATE
                </button>}
                <button onClick={() => { qhCopyText(qhQualify(menu.c, menu.db, menu.routine.n, menu.routine.s)); setMenu(null); }}>
                  {ICN_COPY}Copy name
                </button>
              </>
            ) : menu.table ? (
              <>
                <div className="qh-ctx-title">{menu.table}</div>
                {/* P2.10: SQL for every selected table. Nothing runs. */}
                {menu.multi && menu.multi.length >= 2 && (
                  <>
                    <div className="qh-ctx-label">{menu.multi.length} tables</div>
                    <button onClick={() => multiOpen('join')}>{TICN.table()}SELECT with JOINs</button>
                    <button onClick={() => multiOpen('each')}>{TICN.table()}SELECT * for each</button>
                    <button onClick={multiCopy}>{ICN_COPY}Copy names</button>
                    <div className="qh-ctx-sep" />
                  </>
                )}
                <button onClick={() => { onOpenTable(menu.c, menu.db, menu.table, { limit: 100 }); setMenu(null); }}>{TICN.table()}Select top 100 rows</button>
                <div className="qh-ctx-sep" />
                <button onClick={() => { onOpenTable(menu.c, menu.db, menu.table, { mode: 'count' }); setMenu(null); }}>
                  <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round"><path d="M4 9h16M4 15h16M10 3 8 21M16 3l-2 18"/></svg>Select row count
                </button>
                <div className="qh-ctx-sep" />
                <button onClick={() => { newQ(menu.c, menu.db); setMenu(null); }}>
                  <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round"><path d="M12 5v14M5 12h14"/></svg>New query here
                </button>
                {/* The CREATE script, read live by the server (2026-11-12, Devart B5). */}
                {onScriptCreate && <button onClick={() => { onScriptCreate(menu.c, menu.db, qhQualify(menu.c, menu.db, menu.table)); setMenu(null); }}>
                  <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M14 3H6a2 2 0 00-2 2v14a2 2 0 002 2h12a2 2 0 002-2V9z"/><path d="M14 3v6h6M9 14l-2 2 2 2M15 14l2 2-2 2"/></svg>Script as CREATE
                </button>}
                <button onClick={() => { qhCopyText(qhQualify(menu.c, menu.db, menu.table)); setMenu(null); }}>
                  <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 01-2-2V4a2 2 0 012-2h9a2 2 0 012 2v1"/></svg>Copy name
                </button>
              </>
            ) : menu.conn ? (
              <>
                <div className="qh-ctx-title">{menu.conn.name}</div>
                <button onClick={() => { newQ(menu.conn, menu.conn.databases[0]); setMenu(null); }}>
                  <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round"><path d="M12 5v14M5 12h14"/></svg>New query
                </button>
                <button onClick={() => { onPickDb(menu.conn, menu.conn.databases[0]); setMenu(null); }}>
                  <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M9 11l3 3L22 4M21 12v7a2 2 0 01-2 2H5a2 2 0 01-2-2V5a2 2 0 012-2h11"/></svg>Set as target
                </button>
                {/* The endpoint, not the alias: what you paste into a ticket, a
                    driver or a psql line. Host and port only — never a
                    credential. Every caller receives them since 2026-08-15 (b);
                    the gate stays for a target with no host recorded. */}
                {menu.conn.host && <button onClick={() => { copyEndpoint(menu.conn); setMenu(null); }}>
                  {ICN_COPY}Copy endpoint
                </button>}
                {/* Re-read the catalogue. Admin-and-above — the endpoint already
                    requires the `review` capability, so the item is hidden
                    rather than shown-and-refused. From a server row it is every
                    database on it; the database row below refreshes one. */}
                {/* One "Refresh" for every role (2026-12-16). An admin's click
                    reads the target first (`onRefreshSchema`), then the tree.
                    Every other role reads QueryHub's copy again
                    (`onReloadCatalog`). Nothing else reaches the server. */}
                {(canRefresh ? onRefreshSchema : onReloadCatalog) && <button onClick={() => { (canRefresh ? onRefreshSchema : onReloadCatalog)(menu.conn.id, null); setMenu(null); }}>
                  {ICN_REFRESH}Refresh · {qhCount((menu.conn.databases || []).length, 'database')}
                </button>}
                <div className="qh-ctx-sep" />
                <button onClick={() => { toggleFav(menu.conn.id); setMenu(null); }}>
                  <svg width="14" height="14" viewBox="0 0 24 24" fill={isFav(menu.conn.id) ? 'currentColor' : 'none'} stroke="currentColor" strokeWidth="1.6" strokeLinejoin="round"><path d="M12 3l2.6 5.3 5.9.9-4.3 4.1 1 5.8L12 16.9 6.8 19.2l1-5.8L3.5 9.2l5.9-.9z"/></svg>{isFav(menu.conn.id) ? 'Remove from favorites' : 'Add to favorites'}
                </button>
                <div className="qh-ctx-sep" />
                <div className="qh-ctx-label">Move to folder</div>
                {org.folders.map(f => { const here = f.conns.includes(menu.conn.id); return (
                  <button key={f.id} disabled={here} onClick={() => { moveToFolder(menu.conn.id, f.id); setMenu(null); }}>
                    <span className="qh-tr-ic">{TICN.folder(false)}</span>{f.name}{here && <span className="qh-ck">{'✓'}</span>}
                  </button>
                ); })}
                <button onClick={() => { addFolder(menu.conn.id); setMenu(null); }}>
                  <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><path d="M3 7a2 2 0 012-2h4l2 2h8a2 2 0 012 2v9a2 2 0 01-2 2H5a2 2 0 01-2-2z"/><path d="M12 11v6M9 14h6"/></svg>New folder…
                </button>
                {folderOf(menu.conn.id) && (
                  <button onClick={() => { moveToFolder(menu.conn.id, null); setMenu(null); }}>
                    <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round"><path d="M6 6l12 12M18 6L6 18"/></svg>Remove from folder
                  </button>
                )}
              </>
            ) : (
              <>
                <div className="qh-ctx-title">{menu.c.name}{menu.db ? '/' + menu.db.name : ''}</div>
                <button onClick={() => { newQ(menu.c, menu.db); setMenu(null); }}>
                  <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round"><path d="M12 5v14M5 12h14"/></svg>New query
                </button>
                <button onClick={() => { onPickDb(menu.c, menu.db); setMenu(null); }}>
                  <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M9 11l3 3L22 4M21 12v7a2 2 0 01-2 2H5a2 2 0 01-2-2V5a2 2 0 012-2h11"/></svg>Set as target
                </button>
                {/* Standard reports from the catalog snapshot (row 9.6). */}
                {onOpenReports && menu.db && <button onClick={() => { onOpenReports(menu.c, menu.db); setMenu(null); }}>
                  <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M4 20V10M10 20V4M16 20v-7M22 20H2"/></svg>Reports
                </button>}
                {/* Same endpoint, reachable from the database view — where no
                    server row exists to right-click. */}
                {menu.c.host && <button onClick={() => { copyEndpoint(menu.c, menu.db); setMenu(null); }}>
                  {ICN_COPY}Copy endpoint
                </button>}
                {menu.db && (canRefresh ? onRefreshSchema : onReloadCatalog) && <button onClick={() => { (canRefresh ? onRefreshSchema : onReloadCatalog)(menu.c.id, menu.db.name); setMenu(null); }}>
                  {ICN_REFRESH}Refresh{asOf(menu.c, menu.db)}
                </button>}
                {/* Data import into the dba schema (2026-12-10). The app passes
                    onImportData only when GET /me says canImport, and it
                    answers false for a connection that is not PostgreSQL. */}
                {onImportData && menu.db && onImportData(menu.c, menu.db, true) && <button onClick={() => { onImportData(menu.c, menu.db); setMenu(null); }}>
                  <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M12 15V3M7 10l5 5 5-5M5 21h14"/></svg>Import data…
                </button>}
                {onToggleHiddenDb && menu.db && <button onClick={() => { onToggleHiddenDb(dbKey(menu.c, menu.db)); setMenu(null); }}>
                  {ICN_EYE_OFF}{hiddenSet.has(dbKey(menu.c, menu.db)) ? 'Show this database again' : 'Hide this database'}
                </button>}
                {isSuper && onOpenRoles && menu.db && <button title="Principals, memberships and privileges of this database. Read only." onClick={() => { onOpenRoles(menu.c, menu.db); setMenu(null); }}>
                  {TICN.roles()}Roles and grants
                </button>}
                {treeView === 'dbs' && menu.db && (() => {
                  const k = dbKey(menu.c, menu.db);
                  return (<>
                    <div className="qh-ctx-sep" />
                    <button onClick={() => { toggleDbFav(k); setMenu(null); }}>
                      <svg width="14" height="14" viewBox="0 0 24 24" fill={isDbFav(k) ? 'currentColor' : 'none'} stroke="currentColor" strokeWidth="1.6" strokeLinejoin="round"><path d="M12 3l2.6 5.3 5.9.9-4.3 4.1 1 5.8L12 16.9 6.8 19.2l1-5.8L3.5 9.2l5.9-.9z"/></svg>{isDbFav(k) ? 'Remove from favorites' : 'Add to favorites'}
                    </button>
                    <div className="qh-ctx-sep" />
                    <div className="qh-ctx-label">Move to folder</div>
                    {org.dbFolders.map(f => { const here = f.dbs.includes(k); return (
                      <button key={f.id} disabled={here} onClick={() => { moveDbToFolder(k, f.id); setMenu(null); }}>
                        <span className="qh-tr-ic">{TICN.folder(false)}</span>{f.name}{here && <span className="qh-ck">{'✓'}</span>}
                      </button>
                    ); })}
                    <button onClick={() => { addDbFolder(k); setMenu(null); }}>{ICN_FOLDER_NEW}New folder…</button>
                    {dbFolderOf(k) && (
                      <button onClick={() => { moveDbToFolder(k, null); setMenu(null); }}>
                        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round"><path d="M6 6l12 12M18 6L6 18"/></svg>Remove from folder
                      </button>
                    )}
                  </>);
                })()}
              </>
            )}
          </div>
        </>
      )}

      {tip && <div className="qh-tip" style={{ left: Math.min(tip.x, window.innerWidth - 340), top: tip.y }}>
        {tip.text.split('\n').map((ln, i) => <div key={i} className={i === 0 ? 'qh-tip-t' : 'qh-tip-s'}>{ln}</div>)}
      </div>}
    </div>
  );
}

// ---------- Sidebar ----------
// `qhAgo` lives in qh-data.jsx — it was defined here too, with a different
// signature, and the later load won for both callers (see the note there).
// Insert at caret: an arrow into a text caret.
const ICN_INSERT = <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M3 12h11M10 7l5 5-5 5"/><path d="M19 4v16"/></svg>;
const ICN_TRASH = <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M3 6h18M8 6V4a1 1 0 011-1h6a1 1 0 011 1v2M19 6l-1 14a2 2 0 01-2 2H8a2 2 0 01-2-2L5 6M10 11v6M14 11v6"/></svg>;
function OriginBadge({ dest }) {
  const local = dest === 'local';
  return (
    <span className={'qh-origin ' + (local ? 'is-local' : 'is-server')}>
      {local
        ? <svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round"><rect x="2" y="4" width="20" height="14" rx="2"/><path d="M8 21h8"/></svg>
        : <svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round"><rect x="2" y="3" width="20" height="8" rx="2"/><rect x="2" y="13" width="20" height="8" rx="2"/></svg>}
      {local ? 'Local' : 'Synced'}
    </span>
  );
}

// Rows that stand in for the server list while /connections loads. Eight rows
// fill a laptop sidebar without suggesting a real count. Not announced one by
// one: the group says once that servers are loading.
function QhConnSkeleton() {
  const widths = [62, 48, 70, 55, 66, 44, 58, 50];
  return (
    <div className="qh-skel" role="status" aria-live="polite">
      {/* Text inside the region, not a label on it: content that is already
          there when a live region appears is not always announced, and the rows
          are aria-hidden. */}
      <span className="qh-skel-sr">Loading servers</span>
      {widths.map((w, i) => (
        <div className="qh-skel-row" key={i} aria-hidden="true">
          <span className="qh-skel-dot" />
          <span className="qh-skel-bar" style={{ width: w + '%' }} />
        </div>
      ))}
    </div>
  );
}

// The Snippets panel (2026-11-11, Devart D3 and D4). The person's own editor
// snippets, by folder, and the shared snippets of other people. A click on an
// own row opens the form. Another person's row has Copy: the form opens with
// that snippet as a new one of the person. Delete asks for a second click.
// An admin also deletes a shared snippet of another person. In the editor,
// the key + Tab inserts the snippet (qhSnippetsFor).
const QH_SNIP_ENGINES = [['', 'All engines'], ['postgres', 'PostgreSQL'], ['mssql', 'SQL Server'], ['clickhouse', 'ClickHouse'], ['athena', 'Athena']];
const QH_SNIP_SORTS = [['folder', 'Folder'], ['key', 'Key'], ['recent', 'Last changed']];
const QH_SNIP_SORT_KEY = 'qh.snipsort.v1';

// The groups of the panel: [{ title, items }]. Sort 'folder' gives one group
// per folder of the person (folders A to Z, then "No folder"). The other sorts
// give one group of the person's snippets. "Shared by others" comes last.
function qhSnippetGroups(list, sort) {
  const all = Array.isArray(list) ? list : [];
  const byKey = (a, b) => String(a.key).localeCompare(String(b.key));
  const byRecent = (a, b) => String(b.updatedAt || '').localeCompare(String(a.updatedAt || '')) || byKey(a, b);
  const order = sort === 'recent' ? byRecent : byKey;
  const mine = all.filter(x => x.mine).sort(order);
  const others = all.filter(x => !x.mine).sort(order);
  const groups = [];
  if (sort === 'folder') {
    const names = [...new Set(mine.map(x => x.folder).filter(Boolean))].sort((a, b) => a.localeCompare(b));
    names.forEach(n => groups.push({ title: n, items: mine.filter(x => x.folder === n) }));
    const loose = mine.filter(x => !x.folder);
    if (loose.length) groups.push({ title: names.length ? 'No folder' : 'My snippets', items: loose });
  } else if (mine.length) {
    groups.push({ title: 'My snippets', items: mine });
  }
  if (others.length) groups.push({ title: 'Shared by others', items: others });
  return groups;
}

function SnippetsPanel({ snippets, canDeleteShared, onSave, onDelete }) {
  const list = Array.isArray(snippets) ? snippets : [];
  const mine = list.filter(x => x.mine);
  const [form, setForm] = React.useState(null);
  const [err, setErr] = React.useState(null);
  const [busy, setBusy] = React.useState(false);
  const [armed, setArmed] = React.useState(null);
  const [sort, setSortState] = React.useState(() => {
    try { const v = localStorage.getItem(QH_SNIP_SORT_KEY); return QH_SNIP_SORTS.some(([k]) => k === v) ? v : 'folder'; } catch (e) { return 'folder'; }
  });
  const setSort = (v) => { setSortState(v); try { localStorage.setItem(QH_SNIP_SORT_KEY, v); } catch (e) {} };
  // A second click within 4 s deletes. After that the button is plain again.
  React.useEffect(() => {
    if (armed == null) return undefined;
    const t = setTimeout(() => setArmed(null), 4000);
    return () => clearTimeout(t);
  }, [armed]);
  const folders = [...new Set(mine.map(x => x.folder).filter(Boolean))].sort((a, b) => a.localeCompare(b));
  const open = (sn, copy) => {
    setErr(null); setArmed(null);
    setForm(sn
      ? { id: copy ? null : sn.id, key: sn.key || '', description: sn.description || '', body: sn.body || '',
          engine: sn.engine || '', folder: copy ? '' : (sn.folder || ''), shared: copy ? false : !!sn.shared }
      : { id: null, key: '', description: '', body: '', engine: '', folder: '', shared: false });
  };
  const put = (k, v) => setForm(f => ({ ...f, [k]: v }));
  const save = () => {
    const msg = qhSnippetFormError(form, mine);
    if (msg) { setErr(msg); return; }
    const body = { key: form.key.trim().toLowerCase(), description: form.description.trim() || null, body: form.body,
      engine: form.engine || null, folder: form.folder.trim() || null, shared: !!form.shared };
    setBusy(true);
    Promise.resolve().then(() => onSave(form.id, body)).then(
      () => { setBusy(false); setForm(null); setErr(null); },
      (e) => { setBusy(false); setErr((e && e.message) || 'QueryHub did not save the snippet. Try again.'); });
  };
  const del = (sn) => {
    if (armed !== sn.id) { setArmed(sn.id); return; }
    setArmed(null);
    Promise.resolve().then(() => onDelete(sn.id)).catch((e) => setErr((e && e.message) || 'QueryHub did not delete the snippet. Try again.'));
  };

  if (form) {
    const key = form.key.trim().toLowerCase();
    const builtin = QH_SNIPPETS.some(b => b.key === key);
    return (
      <div className="qh-snip-form" role="form" aria-label={form.id ? 'Edit snippet' : 'New snippet'}>
        <div className="qh-snip-title">{form.id ? 'Edit snippet' : 'New snippet'}</div>
        <label className="qh-snip-f"><span>Key</span>
          <input value={form.key} onChange={(e) => put('key', e.target.value)} placeholder="topn" spellCheck={false} autoFocus /></label>
        <label className="qh-snip-f"><span>Description</span>
          <input value={form.description} onChange={(e) => put('description', e.target.value)} placeholder="Top rows by a column" /></label>
        <label className="qh-snip-f"><span>Engine</span>
          <select value={form.engine} onChange={(e) => put('engine', e.target.value)}>
            {QH_SNIP_ENGINES.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
          </select></label>
        <label className="qh-snip-f"><span>Folder</span>
          <input value={form.folder} onChange={(e) => put('folder', e.target.value)} list="qh-snip-folders" placeholder="No folder" />
          <datalist id="qh-snip-folders">{folders.map(f => <option key={f} value={f} />)}</datalist></label>
        <label className="qh-snip-f qh-snip-sql"><span>SQL</span>
          <textarea rows={8} value={form.body} onChange={(e) => put('body', e.target.value)} spellCheck={false}
            placeholder={'SELECT * FROM $table$\nORDER BY $column$ DESC\nLIMIT 10'} /></label>
        <div className="qh-snip-hint"><code>$CURSOR$</code> is where the caret goes. <code>$name$</code> is a field: Tab goes to the next one. <code>$name=text$</code> is a field with the default text. <code>$DATE$</code> <code>$TIME$</code> <code>$DB$</code> <code>$SERVER$</code> <code>$USER$</code> <code>$LOGIN$</code> get their values.</div>
        <label className="qh-fmt-check qh-snip-share">
          <input type="checkbox" checked={form.shared} onChange={(e) => put('shared', e.target.checked)} />
          <span>Share with everyone. Every QueryHub user sees it and can copy it.</span>
        </label>
        {builtin && <div className="qh-snip-note">This key replaces the built-in snippet {key} for you.</div>}
        {err && <div className="qh-snip-err" role="alert">{err}</div>}
        <div className="qh-snip-foot">
          <button type="button" className="qh-btn qh-btn-ghost qh-btn-sm" onClick={() => { setForm(null); setErr(null); }}>Cancel</button>
          <button type="button" className="qh-btn qh-btn-primary qh-btn-sm" disabled={busy} onClick={save}>Save</button>
        </div>
      </div>
    );
  }

  const groups = qhSnippetGroups(list, sort);
  const engName = (e) => (QH_SNIP_ENGINES.find(([v]) => v === e) || [null, null])[1];
  return (
    <div className="qh-snips">
      <div className="qh-snip-top">
        <button type="button" className="qh-btn qh-btn-primary qh-btn-sm" onClick={() => open(null)}>New snippet</button>
        <label className="qh-snip-sort"><span>Sort</span>
          <select value={sort} onChange={(e) => setSort(e.target.value)}>
            {QH_SNIP_SORTS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
          </select></label>
      </div>
      {err && <div className="qh-snip-err" role="alert">{err}</div>}
      {list.length === 0 && (
        <div className="qh-side-empty">
          <div className="qh-side-empty-title">No snippets of yours yet</div>
          <div className="qh-side-empty-sub">Click New snippet. In the editor, type its key and press Tab.</div>
        </div>
      )}
      {groups.map(g => (
        <div key={g.title} className="qh-snip-group">
          <div className="qh-snip-gtitle">{g.title}</div>
          {g.items.map(sn => {
            const canDel = sn.mine || !!canDeleteShared;
            const meta = [engName(sn.engine) || '', sn.mine ? (sn.shared ? 'Shared' : '') : (sn.owner ? 'By ' + sn.owner : 'Shared')].filter(Boolean).join(' · ');
            return (
              <div key={sn.id} className={'qh-snip-row' + (sn.mine ? ' is-mine' : '')} data-snip-id={sn.id}
                onClick={sn.mine ? () => open(sn) : undefined} title={sn.body}>
                <kbd className="qh-kbd qh-snip-key">{sn.key}</kbd>
                <div className="qh-snip-main">
                  <div className="qh-snip-desc">{sn.description || qhSnippetPreview(sn.body)}</div>
                  {meta && <div className="qh-snip-meta">{meta}</div>}
                </div>
                {!sn.mine && <button type="button" className="qh-snip-btn" onClick={(e) => { e.stopPropagation(); open(sn, true); }}
                  title="Copy to my snippets" aria-label={'Copy ' + sn.key + ' to my snippets'}>Copy</button>}
                {canDel && <button type="button" className={'qh-snip-btn qh-snip-del' + (armed === sn.id ? ' is-armed' : '')}
                  onClick={(e) => { e.stopPropagation(); del(sn); }}
                  title={armed === sn.id ? 'Click again to delete' : 'Delete'} aria-label={'Delete ' + sn.key}>
                  {armed === sn.id ? 'Delete?' : ICN_TRASH}</button>}
              </div>
            );
          })}
        </div>
      ))}
    </div>
  );
}

// The tree id of a table or view row. A search pick and go to definition
// both reveal a row by this id.
function qhTreeTableId(connId, dbId, branch, schema, table) {
  return connId + '/' + dbId + branch + '/' + schema + '.' + table;
}

function Sidebar({ onImportData, onOpenRoles, revealTable, onScriptCreate, onOpenReports,onInsertText, bindOnClick, modeEntry, focusSearch, onRequestAuto, onToast, mode, setMode, conns, connsLoading, schemaCache, onLoadSchema, canRefresh, onRefreshSchema, onReloadCatalog, hiddenDbs, onToggleHiddenDb, rolesCache, onLoadRoles, active, onPick, saved, onLoadSaved, onInsertSaved, onDeleteSaved, snippets, canDeleteShared, onSaveSnippet, onDeleteSnippet, sessions, onSaveSession, onRestoreSession, onDeleteSession, scheduled, onOpenScheduled, onCancelScheduled, history, onLoadHistory, onCopyHistory, pending, onOpenPending, onResubmit, histFocus, onOpenBundle, collapsed, onRequestEndpoint, onOpenTable, onNewQuery, onNewTab, onOpenSqlFile, onDownloadSql, canDownloadSql, isSuper, width, onResizerDown, onResizerFit, onResizerKey }) {
  const [open, setOpen] = React.useState(() => ({ 'prod-main': true, 'prod-replica': true }));
  // History (2026-10-24): which group the chips show, and the row that a bell
  // item points at. `histFocus` is { id, n }: the parent bumps `n` for each ask.
  const [hfilter, setHfilter] = React.useState('all');
  const [hflash, setHflash] = React.useState(null);
  // History search (2026-11-10): the text and the date range. See below.
  const [hq, setHq] = React.useState('');
  const [hsince, setHsince] = React.useState('');
  const [huntil, setHuntil] = React.useState('');
  React.useEffect(() => {
    if (!histFocus || mode !== 'history') return;
    setHfilter('all');
    // A bell item points at one row. A search could hide it, so it ends.
    setHq(''); setHsince(''); setHuntil('');
    const id = String(histFocus.id);
    const t = setTimeout(() => {
      const el = Array.from(document.querySelectorAll('.qh-side [data-hist-id]')).find(x => x.getAttribute('data-hist-id') === id);
      if (el && el.scrollIntoView) el.scrollIntoView({ block: 'center' });
      setHflash(el ? id : null);
    }, 0);
    const t2 = setTimeout(() => setHflash(null), 2600);
    return () => { clearTimeout(t); clearTimeout(t2); };
  }, [histFocus, mode]);
  // History search (2026-11-10): text, a date range and a CSV export. When one
  // of the three is set, the list shows the server's search result and not the
  // `history` prop. The status chips still apply on top of it.
  const [hsearch, setHsearch] = React.useState(null);
  const hseq = React.useRef(0);
  const hsActive = !!(hq.trim() || hsince || huntil);
  React.useEffect(() => {
    // Each new input gets a number. The list ignores a late answer to an older input.
    const n = ++hseq.current;
    if (!hsActive) { setHsearch(null); return undefined; }
    setHsearch(s => ({ rows: s ? s.rows : [], error: null, loading: true }));
    const t = setTimeout(() => {
      Promise.resolve()
        .then(() => qhApi.history(200, { q: hq.trim(), since: hsince, until: huntil }))
        .then(r => {
          if (n !== hseq.current) return;
          setHsearch({ rows: ((r && r.history) || []).map(qhHistoryRow), error: null, loading: false });
        })
        .catch(e => {
          if (n !== hseq.current) return;
          setHsearch({ rows: [], error: (e && e.message) || 'unknown error', loading: false });
        });
    }, 300);
    return () => clearTimeout(t);
  }, [hq, hsince, huntil]);
  const hbase = hsActive ? ((hsearch && hsearch.rows) || []) : (history || []);
  const hvisible = qhHistoryFilter(hbase, hfilter);
  const hexport = () => {
    const url = URL.createObjectURL(new Blob([qhHistoryCsv(hvisible)], { type: 'text/csv;charset=utf-8' }));
    const a = document.createElement('a');
    a.href = url;
    a.download = qhHistoryCsvName(new Date());
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  };
  const [q, setQ] = React.useState('');
  const sqlFileRef = React.useRef(null);
  const onSqlFileChosen = (e) => {
    const f = e.target.files && e.target.files[0];
    if (f) { const r = new FileReader(); r.onload = () => onOpenSqlFile && onOpenSqlFile(f.name, String(r.result || '')); r.readAsText(f); }
    e.target.value = '';
  };
  const [hi, setHi] = React.useState(0);
  const [focused, setFocused] = React.useState(false);
  const [reveal, setReveal] = React.useState(null);
  const inRef = React.useRef(null);
  // "Browse connections" on the Welcome tab (CODE 2026-09-23 (j) §4): the
  // parent bumps `focusSearch` once the Connections mode is showing, and the
  // search box takes the caret — so the button visibly does something even
  // when the sidebar was already open on Connections.
  React.useEffect(() => {
    if (!focusSearch) return;
    requestAnimationFrame(() => { const el = inRef.current; if (el) { el.focus(); el.select && el.select(); } });
  }, [focusSearch]);
  // Snippets (2026-11-11) only when the app passes the handlers.
  const modes = [['conns', DBIcons.tree], ['saved', DBIcons.star], ...(onSaveSnippet ? [['snippets', DBIcons.braces]] : []), ['sessions', DBIcons.layers], ['scheduled', DBIcons.calendar], ['history', DBIcons.clock]];
  const modeLabel = { conns: 'Connections', saved: 'Saved', snippets: 'Snippets', sessions: 'Sessions', scheduled: 'Scheduled', history: 'History' };

  // flat searchable list of conn/db pairs
  const flat = [];
  for (const c of conns) for (const db of c.databases) flat.push({ c, db });
  // `key:value` words are tag filters, everything else is the name search.
  const parsed = React.useMemo(() => qhParseTagQuery(q), [q]);
  const term = parsed.text.toLowerCase();
  const tagF = parsed.filters;
  const isTierTerm = ['ro', 'rw', 'ddl'].includes(term);
  const matches = React.useMemo(() => {
    if (!term && !tagF.length) return [];
    // A tag token filters the POOL every kind of match is drawn from, so
    // `provider:huawei users` cannot return a table on an AWS box.
    const pool = tagF.length ? flat.filter(({ c }) => qhTagMatch(c, tagF)) : flat;
    const out = [];
    for (const { c, db } of pool) {
      if (!term || c.name.toLowerCase().includes(term) || db.name.toLowerCase().includes(term) || c.engine.toLowerCase().includes(term) || (isTierTerm && db.tier.toLowerCase() === term))
        out.push({ kind: 'db', c, db });
    }
    if (term.length >= 2 && !isTierTerm) {
      // The same split as the tree, from the same rule in qh-data: a view found
      // here has to reveal under Views, not under a Tables branch it is no
      // longer in — the reveal would silently point at a node that isn't there.
      for (const { c, db } of pool) {
        const sch = schemaCache && schemaCache[c.id + '/' + db.id];
        const refs = db.tableRefs || (db.tables || []).map(n => ({ s: qhSchemaFor(c, db), n }));
        const rel = qhSplitRelations(refs, sch ? sch.views : []);
        const hit = (branch, r) => {
          const tsch = r.s || (sch && sch.tables[r.n] && sch.tables[r.n].schema) || qhSchemaFor(c, db);
          out.push({ kind: 'table', c, db, table: r.n, view: branch === '/v', branch, tsch,
            tid: qhTreeTableId(c.id, db.id, branch, tsch, r.n) });
        };
        rel.tables.forEach(r => { if (r.n.toLowerCase().includes(term)) hit('/t', r); });
        rel.views.forEach(r => { if (r.n.toLowerCase().includes(term)) hit('/v', r); });
        if (out.length > 40) break;
      }
      for (const { c, db } of pool) {
        const sch = schemaCache && schemaCache[c.id + '/' + db.id];
        if (!sch) continue;
        const vn = new Set(sch.views || []);
        const seen = new Set();
        for (const key of Object.keys(sch.tables)) {
          const entry = sch.tables[key];
          const tb = key.indexOf('.') > 0 ? key.slice(key.indexOf('.') + 1) : key;
          const branch = vn.has(tb) ? '/v' : '/t';
          const tid = c.id + '/' + db.id + branch + '/' + (entry.schema || qhSchemaFor(c, db)) + '.' + tb;
          // Every relation is keyed twice in the cache (schema.name AND the
          // bare name), so walking the keys offered each column twice.
          if (seen.has(tid)) continue;
          seen.add(tid);
          for (const col of (entry.columns || [])) if (col.name.toLowerCase().includes(term)) out.push({ kind: 'column', c, db, table: tb, view: branch === '/v', branch, tid, tsch: entry.schema || qhSchemaFor(c, db), col: col.name, pii: !!col.pii });
          if (out.length > 60) break;
        }
        if (out.length > 60) break;
      }
    }
    return out.slice(0, 30);
  }, [term, tagF, schemaCache]);

  // What the box can complete: the keys and values this fleet actually carries.
  const vocab = React.useMemo(() => qhTagVocab(conns), [conns]);
  const tokenSug = React.useMemo(() => (focused ? qhTokenSuggest(q, vocab) : []), [q, vocab, focused]);
  // Completions first — they refine the query; matches below open something.
  const items = React.useMemo(() => (
    tokenSug.map(t => ({ kind: 'token', tok: t })).concat(matches)
  ), [tokenSug, matches]);

  const choose = (m) => {
    // A completion edits the query and keeps the cursor; it opens nothing.
    if (m.kind === 'token') {
      setQ(cur => qhApplyToken(cur, m.tok.insert));
      setHi(0);
      if (inRef.current) inRef.current.focus();
      return;
    }
    setQ(''); setHi(0);
    const sid = m.c.id, did = sid + '/' + m.db.id;
    const exp = { [sid]: true };
    let id = did;
    if (m.kind === 'db') {
      // a direct DB match opens a fresh query targeting that DB
      if (onNewQuery) onNewQuery(m.c, m.db);
    } else {
      const branch = m.branch || '/t';
      exp[did] = true; exp[did + branch] = true;
      // The schema group row too, for "Group by schema". Without groups the
      // id belongs to no row and does nothing.
      if (m.tsch) exp[qhTreeSchemaId(did, branch, m.tsch)] = true;
      const tid = m.tid || (did + branch + '/' + m.table);
      if (m.kind === 'column') { exp[tid] = true; exp[tid + '/c'] = true; id = tid + '/c/' + m.col; }
      else id = tid;
      if (onOpenTable) onOpenTable(m.c, m.db, m.table);
    }
    setOpen(o => ({ ...o, ...exp }));
    setReveal({ id, n: Date.now() });
  };
  // Go to definition from the editor (2026-11-12, Devart G1): open the
  // branches of the table or view and show its row, as a search pick does.
  React.useEffect(() => {
    const r = revealTable;
    if (!r) return;
    const sid = r.connId, did = sid + '/' + r.dbId, branch = r.view ? '/v' : '/t';
    setOpen(o => ({ ...o, [sid]: true, [did]: true, [did + branch]: true, [qhTreeSchemaId(did, branch, r.schema)]: true }));
    setReveal({ id: qhTreeTableId(sid, r.dbId, branch, r.schema, r.table), n: r.n });
  }, [revealTable && revealTable.n]);
  const onSearchKey = (e) => {
    if (e.key === 'Tab' && items.length && items[Math.min(hi, items.length - 1)].kind === 'token') {
      e.preventDefault(); choose(items[Math.min(hi, items.length - 1)]); return;
    }
    if (!items.length) return;
    if (e.key === 'ArrowDown') { e.preventDefault(); setHi(h => (h + 1) % items.length); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); setHi(h => (h - 1 + items.length) % items.length); }
    else if (e.key === 'Enter') { e.preventDefault(); choose(items[Math.min(hi, items.length - 1)]); }
    else if (e.key === 'Escape') { setQ(''); setFocused(false); }
  };

  // `!!term` and an explicit length test, not `term || tagF.length`: React
  // renders a leading 0 from a falsy && chain, which is exactly what showed up
  // under the empty search box.
  const hasQuery = !!term || tagF.length > 0;
  const showDrop = focused && items.length > 0;

  return (
    <div className={'qh-side' + (collapsed ? ' is-collapsed' : '')} style={width ? { width: width + 'px' } : undefined}>
      {onResizerDown && <div className="qh-side-resizer" onMouseDown={onResizerDown} onDoubleClick={onResizerFit} onKeyDown={onResizerKey}
        role="separator" aria-orientation="vertical" aria-label="Resize the sidebar"
        aria-valuenow={width || 264} aria-valuemin={224} aria-valuemax={560} tabIndex={0}
        title="Drag to resize · double-click to fit the widest name" />}
      {modeEntry}
      <div className="qh-side-switch">
        {modes.map(([m, Icon]) => (
          <button key={m} className={'qh-side-tab' + (mode === m ? ' is-active' : '')} onClick={() => setMode(m)} aria-label={modeLabel[m]}>
            <Icon /><span>{modeLabel[m]}</span>
          </button>
        ))}
      </div>

      {mode === 'conns' && (
        <div className="qh-side-top qh-side-top-q">
          <button className="qh-newq-btn" data-kbd={(window.QH_KBD || {}).newq} onClick={onNewTab}>
            <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M12 5v14M5 12h14"/></svg>
            New query
          </button>
          <button className="qh-newq-sq" onClick={() => sqlFileRef.current && sqlFileRef.current.click()} title="Open a .sql file from your computer" aria-label="Open .sql file">
            <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round"><path d="M6 14l1.45-2.9A2 2 0 019.24 10H21a1 1 0 01.95 1.32l-2.1 6.3A2 2 0 0117.95 19H4a2 2 0 01-2-2V5a2 2 0 012-2h3.93a2 2 0 011.66.9l.82 1.2a2 2 0 001.66.9H18a2 2 0 012 2v2"/></svg>
          </button>
          <button className="qh-newq-sq" disabled={!canDownloadSql} onClick={() => canDownloadSql && onDownloadSql && onDownloadSql()} title="Save the current query as a .sql file" aria-label="Save .sql">
            <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round"><path d="M21 15v4a2 2 0 01-2 2H5a2 2 0 01-2-2v-4"/><path d="M7 10l5 5 5-5"/><path d="M12 15V3"/></svg>
          </button>
          <input ref={sqlFileRef} type="file" accept=".sql,text/plain,text/sql" style={{ display: 'none' }} onChange={onSqlFileChosen} />
        </div>
      )}

      {mode === 'conns' && (
        <div className="qh-search-wrap">
          <div className={'qh-search' + (focused ? ' is-focused' : '')}>
            <svg className="qh-search-ic" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round"><circle cx="11" cy="11" r="7"/><path d="M21 21l-4.3-4.3"/></svg>
            <input
              className="qh-search-in"
              ref={inRef}
              placeholder="Search server, database, table, column…"
              title="Type a name, or filter by tag: provider:aws · service:ecs · account:hw-proj-tr-01 · env:staging"
              value={q}
              onChange={(e) => { setQ(e.target.value); setHi(0); setFocused(true); }}
              onFocus={() => setFocused(true)}
              onBlur={() => setTimeout(() => setFocused(false), 120)}
              onKeyDown={onSearchKey}
              spellCheck={false}
            />
            {q && <button className="qh-search-x" onMouseDown={(e) => { e.preventDefault(); setQ(''); }} aria-label="Clear">
              <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round"><path d="M6 6l12 12M18 6L6 18"/></svg>
            </button>}
          </div>
          {showDrop && (
            <div className="qh-ac">
              {items.map((m, i) => (m.kind === 'token' ? (
                <button key={'tok:' + m.tok.label} className={'qh-ac-opt is-tok' + (i === hi ? ' is-hi' : '')}
                  onMouseEnter={() => setHi(i)} onMouseDown={(e) => { e.preventDefault(); choose(m); }}>
                  <span className="qh-ac-ic"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round"><path d="M3 5h18l-7 8v6l-4-2v-4z"/></svg></span>
                  <span className="qh-ac-text qh-ac-tok">{m.tok.label}<span className="qh-ac-loc">{m.tok.value
                    ? (m.tok.key === 'provider' && QH_PROVIDERS[m.tok.value] ? QH_PROVIDERS[m.tok.value].label : 'value')
                    : 'filter by ' + m.tok.key}</span></span>
                  <span className="qh-ac-kind">tag</span>
                </button>
              ) : (
                <button key={m.kind + m.c.id + m.db.id + (m.table || '') + (m.col || '')} className={'qh-ac-opt' + (i === hi ? ' is-hi' : '')}
                  title={qhHosting(m.c) || undefined}
                  onMouseEnter={() => setHi(i)} onMouseDown={(e) => { e.preventDefault(); choose(m); }}>
                  {m.kind === 'db' && <><img className="qh-engine-logo qh-ac-logo" src={qhEngineLogo(m.c)} alt="" draggable={false} /><span className="qh-ac-text"><b>{m.c.name}</b><span className="qh-ac-slash">/</span>{m.db.name}</span>{m.c.disabled ? <span className="qh-conn-off">disabled</span> : (QH_SHOW_ENV_TAGS ? <span className={'qh-envtag-sm env-' + m.c.env}>{qhEnvChipWord(m.c.env)}</span> : null)}<TierBadge tier={m.db.tier} sm /></>}
                  {m.kind === 'table' && <><span className="qh-ac-ic">{m.view ? TICN.view() : TICN.table()}</span><span className="qh-ac-text">{(m.tsch || qhSchemaFor(m.c, m.db)) + '.' + m.table}<span className="qh-ac-loc">{m.c.name}/{m.db.name}</span></span><span className="qh-ac-kind">{m.view ? 'view' : 'table'}</span></>}
                  {m.kind === 'column' && <><span className="qh-ac-ic">{TICN.col({}, !!m.pii)}</span><span className="qh-ac-text">{m.col}<span className="qh-ac-loc">{m.db.name}.{m.table}</span></span><span className="qh-ac-kind">col</span></>}
                </button>
              )))}
            </div>
          )}
          {focused && hasQuery && items.length === 0 && (
            <div className="qh-ac"><div className="qh-ac-none">No match for “{q}”<span className="qh-ac-hint">Tag filters: provider:aws · service:ecs · env:staging</span></div></div>
          )}
        </div>
      )}

      <div className="qh-side-body">
        {mode === 'conns' && (connsLoading && conns.length === 0 ? <QhConnSkeleton /> : <SchemaTree onImportData={onImportData} onOpenRoles={onOpenRoles} onScriptCreate={onScriptCreate} onOpenReports={onOpenReports} onInsertText={onInsertText} bindOnClick={bindOnClick} conns={conns} schemaCache={schemaCache} onLoadSchema={onLoadSchema} canRefresh={canRefresh} onRefreshSchema={onRefreshSchema} onReloadCatalog={onReloadCatalog} hiddenDbs={hiddenDbs} onToggleHiddenDb={onToggleHiddenDb} rolesCache={rolesCache} onLoadRoles={onLoadRoles} active={active} open={open} setOpen={setOpen} onPickDb={onPick} onOpenTable={onOpenTable} onNewQuery={onNewQuery} isSuper={isSuper} reveal={reveal} narrow={!width || width < 330} tagFilters={tagF} filterText={parsed.text} onToast={onToast} />)}

        {mode === 'saved' && saved.length === 0 && (
          <div className="qh-side-empty">
            <svg width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round"><path d="M12 17.3l-6.2 3.3 1.2-6.9L2 8.9l7-1L12 1.5l3 6.4 7 1-5 4.8 1.2 6.9z"/></svg>
            <div className="qh-side-empty-title">No saved queries yet</div>
            <div className="qh-side-empty-sub">Click Save on a query to keep it here.</div>
          </div>
        )}
        {mode === 'saved' && saved.map(s => {
          // The row says it BEFORE it is clicked: opening a query only to find
          // its target unreachable is the same information one click later.
          const cs = qhConnState(s.state);
          // A saved query is also a snippet of the person's own (2026-11-10,
          // Devart D1). The Insert button puts its SQL at the editor's caret,
          // and so does a drag onto the editor. QH_DRAG_BLOCK tells the editor
          // to put it on lines of its own. A click still opens a new tab.
          return (
          <div key={s.id} className={'qh-saved' + (onInsertSaved ? ' has-ins' : '')} onClick={() => onLoadSaved(s)}
            role="button" tabIndex={0} aria-label={'Open saved query ' + s.name}
            onKeyDown={(e) => { if (e.target !== e.currentTarget) return; if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onLoadSaved(s); } }}
            title={onInsertSaved ? 'Open in a new tab. Drag it into the editor to insert the SQL at the caret.' : 'Open in a new tab'}
            draggable={!!onInsertSaved}
            onDragStart={onInsertSaved ? (e) => {
              e.dataTransfer.setData('text/plain', s.sql || '');
              e.dataTransfer.setData(QH_DRAG_BLOCK, '1');
              e.dataTransfer.effectAllowed = 'copy';
            } : undefined}>
            <div className="qh-saved-name">{s.name}</div>
            <div className="qh-saved-meta"><OriginBadge dest={s.dest} /><span>{s.conn} · {s.db}</span>{cs && <span className="qh-conn-state" title={cs.why + ' The query still opens.'}>{cs.word}</span>}</div>
            {onInsertSaved && <button className="qh-row-ins" onClick={(e) => { e.stopPropagation(); onInsertSaved(s); }} title="Insert at caret" aria-label="Insert saved query at caret">{ICN_INSERT}</button>}
            <button className="qh-row-del" onClick={(e) => { e.stopPropagation(); onDeleteSaved(s.id); }} title="Delete" aria-label="Delete saved query">{ICN_TRASH}</button>
          </div>
          );
        })}

        {mode === 'snippets' && onSaveSnippet && <SnippetsPanel snippets={snippets} canDeleteShared={canDeleteShared} onSave={onSaveSnippet} onDelete={onDeleteSnippet} />}
        {mode === 'sessions' && (
          <div className="qh-side-top">
            <button className="qh-newq-btn" onClick={onSaveSession}>
              <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M19 21H5a2 2 0 01-2-2V5a2 2 0 012-2h11l5 5v11a2 2 0 01-2 2z"/><path d="M17 21v-8H7v8M7 3v5h8"/></svg>
              Save workspace
            </button>
          </div>
        )}
        {mode === 'sessions' && sessions.length === 0 && (
          <div className="qh-side-empty">
            <svg width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round"><path d="M12 2 2 7l10 5 10-5-10-5zM2 17l10 5 10-5M2 12l10 5 10-5"/></svg>
            <div className="qh-side-empty-title">No saved sessions</div>
            <div className="qh-side-empty-sub">Save all open tabs as one named workspace. Restore it at any time, here or on another device.</div>
          </div>
        )}
        {mode === 'sessions' && sessions.map(s => (
          <div key={s.id} className="qh-saved" onClick={() => onRestoreSession(s)} title="Open all tabs from this workspace"
            role="button" tabIndex={0} aria-label={'Open all tabs from session ' + s.name}
            onKeyDown={(e) => { if (e.target !== e.currentTarget) return; if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onRestoreSession(s); } }}>
            <div className="qh-saved-name">{s.name}</div>
            <div className="qh-saved-meta"><OriginBadge dest={s.dest} /><span>{s.tabs.length} tab{s.tabs.length > 1 ? 's' : ''} · {qhAgo(s.savedAt)}</span></div>
            <button className="qh-row-del" onClick={(e) => { e.stopPropagation(); onDeleteSession(s.id); }} title="Delete" aria-label="Delete session">{ICN_TRASH}</button>
          </div>
        ))}

        {mode === 'scheduled' && (scheduled || []).length === 0 && (
          <div className="qh-side-empty">
            <svg width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round"><rect x="3" y="4" width="18" height="17" rx="2"/><path d="M3 9h18M8 2v4M16 2v4M12 13v3l2 1"/></svg>
            <div className="qh-side-empty-title">No scheduled queries</div>
            <div className="qh-side-empty-sub">Click <b>Schedule</b> on a query and pick a time. The query shows here until it runs.</div>
          </div>
        )}
        {mode === 'scheduled' && (scheduled || []).map(s => (
          <div key={s.id} className="qh-saved" onClick={() => onOpenScheduled(s)} title="Open this query in a new tab"
            role="button" tabIndex={0} aria-label={'Open scheduled query ' + s.name}
            onKeyDown={(e) => { if (e.target !== e.currentTarget) return; if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onOpenScheduled(s); } }}>
            <div className="qh-saved-name">{s.name}</div>
            <div className="qh-saved-meta"><span className="qh-sched-chip"><svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round"><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/></svg>{s.when}</span><span>{s.conn} · {s.db}</span>{s.runOn && s.runOn !== 'auto' && <span className="qh-ranon" title={qhSchedRunOnLine(s.runOn, s.replicaName)}>{'on ' + (s.runOn === 'primary' ? 'primary' : 'replica')}</span>}</div>
            <button className="qh-row-del" onClick={(e) => { e.stopPropagation(); onCancelScheduled(s.id); }} title="Cancel schedule" aria-label="Cancel schedule">{ICN_TRASH}</button>
          </div>
        ))}

        {/* 2026-10-24 · Requests that wait for a DBA sit on top, one amber row each.
            A click opens the tab that holds the request, or a tab that tracks it. */}
        {mode === 'history' && pending && pending.length > 0 && (
          <div className="qh-wait-group" role="group" aria-label="Waiting for a DBA">
            <div className="qh-wait-title"><span className="qh-pulse" />Waiting<span className="qh-wait-n">{pending.length}</span></div>
            {pending.map(p => (
              <button key={p.id} className="qh-wait-row" data-pending-id={p.id} onClick={() => onOpenPending && onOpenPending(p)} title="Open this request">
                <span className="qh-wait-name">{p.title}</span>
                <span className="qh-wait-meta">{p.conn} · {p.db}{p.since ? ' · ' + qhAgo(p.since) : ''}</span>
              </button>
            ))}
          </div>
        )}
        {mode === 'history' && (history.length > 0 || hsActive) && (
          <div className="qh-hsearch" role="search" aria-label="Search history">
            <div className="qh-hsearch-box">
              <input className="qh-hsearch-input" type="text" value={hq} maxLength={200}
                placeholder="Search SQL, database or #id" aria-label="Search history"
                onChange={(e) => setHq(e.target.value)} />
              {hq && <button className="qh-hsearch-clear" onClick={() => setHq('')} title="Clear the search" aria-label="Clear the search">×</button>}
            </div>
            <div className="qh-hsearch-dates">
              <input className="qh-hsearch-date" type="date" value={hsince} max={huntil || undefined} aria-label="From date" onChange={(e) => setHsince(e.target.value)} />
              <input className="qh-hsearch-date" type="date" value={huntil} min={hsince || undefined} aria-label="To date" onChange={(e) => setHuntil(e.target.value)} />
            </div>
            <div className="qh-hsearch-foot">
              <span className="qh-hsearch-note" aria-live="polite">
                {hsActive && hsearch && hsearch.error ? 'Search failed: ' + hsearch.error
                  : hsActive && hsearch && !hsearch.loading
                    ? hsearch.rows.length + (hsearch.rows.length === 1 ? ' match' : ' matches') + (hsearch.rows.length >= 200 ? ' · Showing the newest 200' : '')
                    : hsActive ? 'Searching…' : ''}
              </span>
              <button className="qh-btn qh-btn-ghost qh-btn-sm qh-hsearch-export" disabled={hvisible.length === 0} onClick={hexport} title="Download the rows in this list as a CSV file">Export CSV</button>
            </div>
          </div>
        )}
        {mode === 'history' && (history.length > 0 || hsActive) && (
          <div className="qh-hfilters" role="group" aria-label="Filter history by how the request ended">
            {QH_HIST_FILTERS.map(([key, label]) => (
              <button key={key} className={'qh-hfilter' + (hfilter === key ? ' is-on' : '')} aria-pressed={hfilter === key} onClick={() => setHfilter(key)}>{label}</button>
            ))}
          </div>
        )}
        {mode === 'history' && !hsActive && history.length === 0 && !(pending && pending.length) && (
          <div className="qh-side-empty">
            <div className="qh-side-empty-title">No queries yet</div>
            <div className="qh-side-empty-sub">Your queries show here.</div>
          </div>
        )}
        {mode === 'history' && !hsActive && history.length > 0 && hvisible.length === 0 && (
          <div className="qh-side-empty">
            <div className="qh-side-empty-title">Nothing here</div>
            <div className="qh-side-empty-sub">No request in your history ended this way. Pick All to see every request.</div>
          </div>
        )}
        {mode === 'history' && hsActive && hsearch && !hsearch.loading && !hsearch.error && hvisible.length === 0 && (
          <div className="qh-side-empty">
            <div className="qh-side-empty-title">No match</div>
            <div className="qh-side-empty-sub">No request matches this search. Change the text or the dates.</div>
          </div>
        )}
        {mode === 'history' && hvisible.map(h => {
          const cs = qhConnState(h.state);
          return (
          <div key={h.id} className={'qh-hist-item' + (hflash === String(h.id) ? ' is-flash' : '')} data-hist-id={h.id}>
            <div className={'qh-hist-main' + (onCopyHistory && h.outcome !== 'changes_requested' ? ' has-copy' : '')}>
            <button className="qh-hist" onClick={() => onLoadHistory(h)} title="Open this request with its result. Nothing runs again.">
              <div className="qh-hist-top">
                <TierBadge tier={h.tier} sm />
                <StatusPill status={h.status} awaitingDba={h.awaitingDba} outcome={h.outcome} />
                <RanOnBadge ranOn={h.ranOn} />
                {h.aiAssisted && <span className="qh-ai-chip" title="Written with the AI assistant">AI</span>}
                {h.defaultSchema && <span className="qh-dschema-chip" title="Default schema for unqualified names">schema {h.defaultSchema}</span>}
                <span className="qh-hist-when">{h.when}</span>
              </div>
              <div className="qh-hist-sql">{h.sql}</div>
              <div className="qh-hist-meta">{h.conn} · {h.db}{h.approver ? ' · ' + qhPersonName(h.approver) : ''}{h.durationMs != null ? ' · ' + qhDurationLabel(h.durationMs) : ''}{cs &&<span className="qh-conn-state" title={cs.why + ' The query still opens.'}>{cs.word}</span>}</div>
            </button>
            {onCopyHistory && h.outcome !== 'changes_requested' && (
              <button className="qh-row-ins qh-hist-copy" onClick={(e) => { e.stopPropagation(); onCopyHistory(h); }}
                title="New tab with this SQL and this target. Nothing runs." aria-label="New tab with this SQL">
                <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z"/><path d="M14 3v5h5M12 11v6M9 14h6"/></svg>
              </button>
            )}
            </div>
            {h.outcome === 'changes_requested' && onResubmit && (
              <button className="qh-btn qh-btn-ghost qh-btn-sm qh-hist-resub" onClick={() => onResubmit(h)} title="Open a new tab with this SQL and this target">Edit and resubmit</button>
            )}
            {/* A request of a batch or fleet run opens the whole bundle: the state
                of every item on one page (M12c, 2026-11-13). */}
            {h.bundleId && onOpenBundle && (
              <button className="qh-btn qh-btn-ghost qh-btn-sm qh-hist-resub qh-hist-bundle" onClick={() => onOpenBundle(h.bundleId)} title="Show the state of each item of this bundle">Open bundle B#{h.bundleId}</button>
            )}
          </div>
          );
        })}
      </div>

      {mode === 'conns' && (
        <div className="qh-side-foot">
          <button className="qh-req-btn" onClick={onRequestEndpoint}>
            <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M12 5v14M5 12h14"/></svg>
            Request database access
          </button>
          {onRequestAuto && <button className="qh-req-btn is-quiet" onClick={onRequestAuto}>
            <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M13 2L3 14h7l-1 8 10-12h-7z"/></svg>
            Request auto-approve
          </button>}
        </div>
      )}
    </div>
  );
}

// ---------- Request database access (CODE brief 2026-08-22 §2) ----------
// This was "Request a new endpoint" with two free-text boxes, and it was wrong
// twice: it reads as "have a new server built", while the request is almost
// always for a database QueryHub ALREADY has — and `GET /connections` carries
// only targets the caller already holds, so the form asked them to type the name
// of a server they have never been shown. What arrived was prose with a typo in
// it for an admin to resolve by hand.
// So the primary path is a picker over `GET /requestable` — what is MISSING,
// computed server-side — and a picked row is authoritative: `connectionId` goes
// with it, an unknown or disabled one is a 404 and a database that is not on it a
// 400. `server` still rides along, so every existing client keeps one field to
// display. The free-text path survives as the SECONDARY route, because a server
// QueryHub does not have yet is a real ask — it is just not the common one.
// The list is 30–41 rows for a real developer, so it is searchable, not short.
// The server refuses a reason shorter than this (EndpointRequestIn.reason,
// min_length 5). The dialog says so before Send, not after a 422.
const QH_REQ_REASON_MIN = 5;
// Words that mean "every database". The form has an "All databases" choice for
// that, and the server refuses these words in the database field
// (endpoint_match.ALL_DATABASE_WORDS). A shape check only: no name is looked up.
const QH_REQ_ALL_WORDS = ['*', 'all', 'all databases', 't\u00fcm\u00fc', 'tumu', 'hepsi', 't\u00fcm', 'tum'];
function qhReqAllWord(v) { return QH_REQ_ALL_WORDS.indexOf(String(v || '').trim().toLowerCase()) >= 0; }
// 2026-10-19: the list is OFF by default (`request_access_list_enabled`). It named
// and located every database for every person on the whitelist, so for the
// default install `GET /requestable` answers `listed: false` and this form opens
// straight on the free-text route, with no way back to a list that is not there.
// The outcome of an access request, for the dialog (pure). The server's own
// 503 means it SAVED the request but no admin can review it: a second send
// would make a duplicate, so it shows as a saved state with a warning. A 503
// with no message comes from a proxy in front of a stopped server: nothing
// was saved, so it is an error and the form stays.
function qhReqSentState(r) { return { id: (r && r.id) || null }; }
function qhReqFailState(e) {
  // qhFetch says 'Request failed (NNN)' when the body has no message.
  const said = e && e.message && !/^Request failed \(/.test(e.message) ? e.message : null;
  if (e && e.status === 503 && said) return { warn: said };
  return { err: said || 'The request was not sent. Try again.' };
}
function RequestAccessModal({ onClose, onSubmit, load }) {
  const [rows, setRows] = React.useState(null);      // null = still loading
  const [loadErr, setLoadErr] = React.useState(null);
  const [q, setQ] = React.useState('');
  const [pick, setPick] = React.useState(null);
  const [database, setDatabase] = React.useState('');
  // "All databases" is a choice of its own, never a word typed in the field.
  const [allDbs, setAllDbs] = React.useState(false);
  const [tier, setTier] = React.useState('RO');
  const [reason, setReason] = React.useState('');
  const [free, setFree] = React.useState(false);
  const [server, setServer] = React.useState('');
  // The server answered `listed: false`: the list is off on purpose, not empty.
  const [hidden, setHidden] = React.useState(false);

  React.useEffect(() => {
    let live = true;
    Promise.resolve(load())
      .then(r => {
        if (!live) return;
        setRows((r && r.connections) || []);
        if (r && r.listed === false) { setHidden(true); setFree(true); }
      })
      // A list that cannot load must not dead-end the request: it falls through
      // to the free-text route, which says why it is the one on screen.
      .catch(e => { if (!live) return; setRows([]); setFree(true); setLoadErr((e && e.message) || 'the list could not be loaded'); });
    return () => { live = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const term = q.trim().toLowerCase();
  const matches = (rows || []).filter(c => !term ||
    (c.name + ' ' + (c.env || '') + ' ' + (c.engine || '') + ' ' + (c.databases || []).join(' ')).toLowerCase().includes(term));
  const dbs = (pick && pick.databases) || [];
  // Gated like its two siblings in this file: a repo test caught this list
  // rendering PROD/STG while `QH_SHOW_ENV_TAGS` says hide them — the picker
  // would have been the one place in the app disagreeing with the flag. Fixed
  // at source so the next port cannot revert it (CODE port brief, PR #28).
  const envTag = (c) => (QH_SHOW_ENV_TAGS && c.env
    ? <span className={'qh-envtag-sm env-' + c.env}>{qhEnvChipWord(c.env)}</span>
    : null);
  // The cloud the target runs on. /requestable sends narrowed tags (provider and
  // service only). A row with no provider tag shows no logo.
  const provLogo = (c) => (qhProvider(c)
    ? <img className="qh-prov-logo qh-req-prov" src={qhProviderLogo(qhTags(c).provider)} alt={qhProvider(c).label} draggable={false} />
    : null);
  // A brand-new server has no catalogue snapshot yet and is still requestable,
  // so the row says so rather than reading as a server with no databases.
  const dbLine = (c) => {
    const d = c.databases || [];
    if (!d.length) return 'no catalogue snapshot yet — name the database yourself';
    return d.slice(0, 3).join(' · ') + (d.length > 3 ? ' · +' + (d.length - 3) + ' more' : '');
  };
  // One database on the connection IS the answer; making it a one-option select
  // asks a question that has already been answered.
  // A read-only engine has no RW or DDL credential: a choice made on an earlier
  // row falls back to read-only when the new row cannot take it.
  const choose = (c) => {
    setPick(c); setAllDbs(false); setDatabase((c.databases || []).length === 1 ? c.databases[0] : '');
    if (qhTierLockWhy(c, tier)) setTier('RO');
  };
  const lockWhy = (v) => (free || !pick ? '' : qhTierLockWhy(pick, v));
  const reasonOk = reason.trim().length >= QH_REQ_REASON_MIN;
  const [busy, setBusy] = React.useState(false);
  const [err, setErr] = React.useState(null);
  // The outcome stays in the dialog: { id } after a send, { warn } when the
  // server saved the request but nobody can review it (503).
  const [done, setDone] = React.useState(null);
  const dbWord = !allDbs && qhReqAllWord(database);
  const dbOk = allDbs || (database.trim() && !dbWord);
  const valid = (free ? server.trim() : pick) && dbOk && reasonOk && !lockWhy(tier) && !busy;
  const send = () => {
    if (!valid) return;
    setBusy(true); setErr(null);
    Promise.resolve(onSubmit({ connectionId: free ? null : pick.connectionId, server: free ? server.trim() : pick.name,
      database: allDbs ? null : database.trim(), allDatabases: allDbs, tier, reason }))
      .then(r => { setBusy(false); setDone(qhReqSentState(r)); })
      .catch(e => {
        setBusy(false);
        const s = qhReqFailState(e);
        if (s.warn) setDone(s); else setErr(s.err);
      });
  };

  if (done) {
    return (
      <QhModal onClose={onClose} panelClass="qh-req-modal">
        <div className="qh-modal-head">
          <div className="qh-modal-title">{done.warn ? 'Request saved' : 'Request sent'}</div>
          <button className="qh-icon-btn" onClick={onClose} aria-label="Close">
            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round"><path d="M6 6l12 12M18 6L6 18"/></svg>
          </button>
        </div>
        <div className="qh-modal-body">
          {done.warn
            ? <div className="qh-req-warn" role="alert">{done.warn}</div>
            : <div className="qh-req-ok" role="status">
                {done.id ? <>You sent request <span className="qh-req-id">{done.id}</span>. </> : 'You sent the request. '}
                You get a message when a DBA decides.
              </div>}
        </div>
        <div className="qh-modal-foot">
          <button className="qh-btn qh-btn-primary" onClick={onClose}>Close</button>
        </div>
      </QhModal>
    );
  }

  return (
    <QhModal onClose={onClose} panelClass="qh-req-modal">
      <div className="qh-modal-head">
        <div>
          <div className="qh-modal-title">{free && !hidden ? 'Ask for a new endpoint' : 'Request access to a database'}</div>
          <div className="qh-modal-sub">{hidden
            ? 'Type the server and the database. The DBA team matches the name to a connection. You get a message when a DBA decides.'
            : free
              ? 'For a server QueryHub does not have yet. This one arrives as free text and an admin resolves it by hand, so name it exactly.'
              : 'A DBA decides on this request. You get a message with the answer.'}</div>
        </div>
        <button className="qh-icon-btn" onClick={onClose} aria-label="Close">
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round"><path d="M6 6l12 12M18 6L6 18"/></svg>
        </button>
      </div>
      <div className="qh-modal-body">
        {loadErr && free && <div className="qh-req-warn">Asking as free text because {loadErr}.</div>}

        {!free && !pick && (
          <div className="qh-field">
            <span className="qh-field-lbl">Server</span>
            {rows === null
              ? <div className="qh-req-load"><span className="qh-spin" />Working out what you are missing…</div>
              : (
                <>
                  <input className="qh-input" autoFocus placeholder="Filter servers and databases…" value={q}
                    onChange={(e) => setQ(e.target.value)}
                    onKeyDown={(e) => { if (e.key === 'Enter' && matches.length) { e.preventDefault(); choose(matches[0]); } }} />
                  <div className="qh-reqlist">
                    {matches.map(c => (
                      <button key={c.connectionId} className="qh-reqrow" onClick={() => choose(c)}>
                        <img className="qh-engine-logo" src={qhEngineLogo(c)} alt="" draggable={false} />
                        <span className="qh-reqrow-main">
                          <span className="qh-reqrow-name">{c.name}
                            {/* Without a word on the row, a server they query
                                daily reads as one they have no access to. */}
                            {c.partial && <span className="qh-reqrow-partial" title="You already query this server — these are the databases on it you do not hold yet.">partial</span>}
                          </span>
                          <span className="qh-reqrow-dbs">{dbLine(c)}</span>
                        </span>
                        {provLogo(c)}{envTag(c)}
                      </button>
                    ))}
                    {!matches.length && <div className="qh-reqlist-none">{rows.length
                      ? 'No target matches “' + q.trim() + '”.'
                      : 'Nothing left to request. You already reach every database in QueryHub.'}</div>}
                  </div>
                  {/* The escape hatch belongs where the search failed rather
                      than in the footer: under the list is where someone is
                      looking at the moment their server is not in it. */}
                  <button className="qh-reqalt is-row" onClick={() => { setFree(true); setPick(null); setQ(''); setDatabase(''); setAllDbs(false); }}>Not listed? Ask for a new endpoint</button>
                </>
              )}
          </div>
        )}

        {!free && pick && (
          <div className="qh-field">
            <span className="qh-field-lbl">Server</span>
            <div className="qh-reqpicked">
              <img className="qh-engine-logo" src={qhEngineLogo(pick)} alt="" draggable={false} />
              <b>{pick.name}</b>
              {provLogo(pick)}{envTag(pick)}
              {pick.partial && <span className="qh-reqrow-partial">partial</span>}
              <button className="qh-reqalt" onClick={() => { setPick(null); setDatabase(''); setAllDbs(false); }}>Change</button>
            </div>
          </div>
        )}

        {free && !loadErr && !hidden && <button className="qh-reqalt is-row" onClick={() => { setFree(false); setServer(''); setDatabase(''); setAllDbs(false); }}>Back to the list of databases</button>}

        {free && (
          <label className="qh-field">
            <span className="qh-field-lbl">{hidden ? 'Server' : 'Server / host'}</span>
            <input className="qh-input" autoFocus placeholder={hidden ? 'Name of the server' : 'e.g. prod-reporting-01'} value={server} onChange={(e) => setServer(e.target.value)} />
          </label>
        )}

        {(free || pick) && (
          <label className="qh-field">
            <span className="qh-field-lbl">Database</span>
            {(!free && dbs.length)
              ? <select className="qh-input" value={allDbs ? '*' : database}
                  onChange={(e) => { const v = e.target.value; setAllDbs(v === '*'); setDatabase(v === '*' ? '' : v); }}>
                  <option value="">Select a database…</option>
                  {dbs.length > 1 && <option value="*">All databases</option>}
                  {dbs.map(d => <option key={d} value={d}>{d}</option>)}
                </select>
              : <input className="qh-input" placeholder={allDbs ? 'All databases' : 'e.g. ledger'} value={allDbs ? '' : database}
                  disabled={allDbs} onChange={(e) => setDatabase(e.target.value)} />}
            {!free && pick && !dbs.length && <span className="qh-req-note">No catalogue snapshot for this server yet — type the database name as it is on the server. The DBA sees it beside the alias.</span>}
            {dbWord && <span className="qh-req-note qh-req-note-warn">Type one database name. For every database, tick All databases.</span>}
          </label>
        )}

        {(free || (pick && !dbs.length)) && (
          <label className="qh-req-all">
            <input type="checkbox" checked={allDbs} onChange={(e) => { setAllDbs(e.target.checked); if (e.target.checked) setDatabase(''); }} />
            <span>All databases on this server</span>
          </label>
        )}

        {(free || pick) && (
          <div className="qh-field">
            <span className="qh-field-lbl" id="qh-req-tier-l">Access tier</span>
            <div className="qh-tierpick" role="group" aria-labelledby="qh-req-tier-l">
              {['RO', 'RW', 'DDL'].map((v) => {
                const why = lockWhy(v);
                return (
                  <div key={v} className={'qh-tierpick-col' + (why ? ' is-locked' : '')}>
                    <button type="button" className={'qh-seg-opt' + (tier === v ? ' is-active' : '')} disabled={!!why}
                      title={why || undefined} aria-pressed={tier === v} onClick={() => setTier(v)}>
                      <TierBadge tier={v} sm />{qhTierProse(v)}
                    </button>
                    <span className="qh-tierpick-d">{QH_TIER_BLURB[v]}</span>
                  </div>
                );
              })}
            </div>
            {lockWhy('RW') && <span className="qh-req-note">{lockWhy('RW')}</span>}
          </div>
        )}

        {(free || pick) && (
          <label className="qh-field">
            <span className="qh-field-lbl">Reason for access</span>
            <textarea className="qh-input qh-textarea" rows="3" placeholder="What do you need it for?" value={reason} onChange={(e) => setReason(e.target.value)} />
            <span className="qh-req-note">Say why you need it. A DBA reads this.</span>
          </label>
        )}
        {err && <div className="qh-req-warn" role="alert">{err}</div>}
      </div>
      <div className="qh-modal-foot">
        <button className="qh-btn qh-btn-ghost" onClick={onClose}>Cancel</button>
        <button className="qh-btn qh-btn-primary is-approval" disabled={!valid} onClick={send}
          title={!valid && (free || pick) && !reasonOk ? 'Write at least ' + QH_REQ_REASON_MIN + ' characters in the reason.' : undefined}>
          <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M22 2 11 13M22 2l-7 20-4-9-9-4z"/></svg>
          {busy ? 'Sending…' : 'Send request'}
        </button>
      </div>
    </QhModal>
  );
}

// ---------- Request auto-approve (design 2026-09-22 §3) ----------
// The web's first way to ask for an auto-approve window. It is worded as what it
// is — a request to REMOVE a human review for a while — and not as a setting:
// the title names the review, the summary says in one sentence what would run
// unseen, and the button asks a DBA rather than "enabling" anything.
// Only databases the caller already holds are offered, capped at the tier they
// hold there: an exemption never reaches past a grant. DDL is not offered at all
// — schema changes are always reviewed, and a choice the server refuses is a
// choice the form should not show.
// The windows and the caller's own asks come from GET /auto-approve-requests
// (`load`, CODE 2026-09-23 §4): day windows send `days`, Slack's hour windows
// send `windowMinutes`. Until it answers — or if it cannot — the web's four day
// windows stand in, which is what the endpoint offers for them anyway.
const QH_AUTO_DAYS = [1, 7, 14, 30];
function RequestAutoApproveModal({ conns, onClose, onSubmit, load }) {
  const list = (conns || []).filter(c => !c.disabled && (c.databases || []).length);
  const [connId, setConnId] = React.useState('');
  const [db, setDb] = React.useState('');
  const [tier, setTier] = React.useState('RO');
  const [opts, setOpts] = React.useState(() => QH_AUTO_DAYS.map(d => ({ minutes: d * 1440, label: d === 1 ? '1 day' : d + ' days', days: d })));
  const [win, setWin] = React.useState({ minutes: 10080, label: '7 days', days: 7 });
  const [mine, setMine] = React.useState([]);
  // The tiers the server offers (`["RO"]`, or `["RO", "RW"]` while its RW switch is on).
  // null until it answers, and when it sends none: then "Reads and writes" stays on offer.
  const [tiers, setTiers] = React.useState(null);
  React.useEffect(() => {
    if (!load) return undefined;
    let live = true;
    Promise.resolve(load()).then(r => {
      if (!live || !r) return;
      if ((r.windowOptions || []).length) setOpts(r.windowOptions);
      if (Array.isArray(r.tiers)) setTiers(r.tiers);
      setMine(r.requests || []);
    }).catch(() => {});
    return () => { live = false; };
  }, []);
  // An ask already waiting for this database is said before Send, not met as a 409.
  // GET /auto-approve-requests sends status 'pending' and `createdAt`; the admin
  // list sends 'submitted' and `requestedAt`. qhAskFor reads both (2026-10-24: this
  // line read only 'submitted', so the hint never showed).
  const waitingOn = (cid, dbid) => qhAskFor(mine, cid, dbid);
  const [reason, setReason] = React.useState('');
  const [busy, setBusy] = React.useState(false);
  const [err, setErr] = React.useState(null);
  const conn = list.find(c => c.id === connId) || null;
  const dbRow = conn ? (conn.databases || []).find(d => (d.id || d.name) === db) : null;
  const held = dbRow && dbRow.tier ? String(dbRow.tier).toUpperCase() : null;
  const { rwOk, reason: rwReason } = qhAutoTierState(tiers, held);
  const eff = !rwOk && tier === 'RW' ? 'RO' : tier;
  const waiting = conn && db ? waitingOn(conn.id, db) : null;
  // Withdraw the ask that is waiting, then read the list again (2026-10-24). No
  // confirm: asking again undoes it. A refusal prints the server's own words.
  const [wdBusy, setWdBusy] = React.useState(false);
  const [wdSaid, setWdSaid] = React.useState(false);
  const withdraw = () => {
    if (!waiting || wdBusy) return;
    setWdBusy(true); setErr(null); setWdSaid(false);
    Promise.resolve(qhApi.autoApproveRequestWithdraw(waiting.id))
      .then(() => Promise.resolve(load ? load() : null).catch(() => null))
      .then(r => { if (r && r.requests) setMine(r.requests); else setMine(m => m.map(x => x.id === waiting.id ? { ...x, status: 'withdrawn' } : x)); setWdSaid(true); setWdBusy(false); })
      .catch(e => { setErr((e && e.message) || 'The request was not withdrawn.'); setWdBusy(false); });
  };
  const valid = conn && db && reason.trim() && !busy && !waiting;
  const send = () => {
    if (!valid) return;
    setBusy(true); setErr(null);
    Promise.resolve(onSubmit({ connectionId: conn.id, databaseId: db, tier: eff, reason: reason.trim(),
      ...(win.days ? { days: win.days } : { windowMinutes: win.minutes }) }, win.label))
      .catch(e => { setErr((e && e.message) || 'The request was not sent.'); setBusy(false); });
  };
  return (
    <QhModal onClose={onClose}>
      <div className="qh-modal-head">
        <div>
          <div className="qh-modal-title">Request auto-approve</div>
          <div className="qh-modal-sub">For a set time, your matching queries run without a DBA review. A DBA decides on this request. You get a message with the answer.</div>
        </div>
        <button className="qh-icon-btn" onClick={onClose} aria-label="Close">
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round"><path d="M6 6l12 12M18 6L6 18"/></svg>
        </button>
      </div>
      <div className="qh-modal-body">
        <div className="qh-autoreq-2col">
          <label className="qh-field">
            <span className="qh-field-lbl">Server</span>
            <select className="qh-input" autoFocus value={connId} onChange={e => { setConnId(e.target.value); setDb(''); }}>
              <option value="">Select a server…</option>
              {list.map(c => <option key={c.id} value={c.id}>{c.name || c.id}</option>)}
            </select>
          </label>
          <label className="qh-field">
            <span className="qh-field-lbl">Database</span>
            <select className="qh-input" disabled={!conn} value={db} onChange={e => setDb(e.target.value)}>
              <option value="">{conn ? 'Select a database…' : 'Pick a server first'}</option>
              {(conn ? conn.databases : []).map(d => <option key={d.id || d.name} value={d.id || d.name}>{(d.name || d.id) + (waitingOn(conn.id, d.id || d.name) ? ' — asked, waiting' : '')}</option>)}
            </select>
          </label>
        </div>
        <span className="qh-req-note">Only databases you can already query are listed. This asks for fewer reviews, not more access.</span>

        <div className="qh-field">
          <span className="qh-field-lbl">Queries to auto-approve</span>
          <div className="qh-seg">
            <button className={'qh-seg-opt' + (eff === 'RO' ? ' is-active' : '')} onClick={() => setTier('RO')}><TierBadge tier="RO" sm />{qhTierProse('RO')}</button>
            <button className={'qh-seg-opt' + (eff === 'RW' ? ' is-active' : '')} disabled={!rwOk} title={rwOk ? undefined : rwReason} onClick={() => setTier('RW')}><TierBadge tier="RW" sm />{qhTierProse('RW')}</button>
          </div>
          <span className="qh-req-note">Schema changes (DDL) are always reviewed and cannot be asked for.</span>
        </div>

        <div className="qh-field">
          <span className="qh-field-lbl">For how long</span>
          <div className="qh-seg qh-seg-wrap">{opts.map(o => <button key={o.minutes} className={'qh-seg-opt' + (win.minutes === o.minutes ? ' is-active' : '')} onClick={() => setWin(o)}>{o.label}</button>)}</div>
          {qhAskWindowEnds(win.minutes) && <span className="qh-req-note qh-autoreq-ends">{qhAskWindowEnds(win.minutes)} if a DBA grants it now.</span>}
        </div>

        <label className="qh-field">
          <span className="qh-field-lbl">Why this needs no review</span>
          <textarea className="qh-input qh-textarea" rows="3" placeholder="What will you run, how often, and why a review each time is not worth it?" value={reason} onChange={e => { setReason(e.target.value); setErr(null); }} />
        </label>

        {waiting && (
          <div className="qh-req-wait">You asked for this{qhAgo(qhAskAt(waiting)) ? ' ' + qhAgo(qhAskAt(waiting)) : ''}{qhAskWindowLabel(waiting) ? ' — ' + qhAskWindowLabel(waiting) : ''}, and it is still waiting for a DBA. You get a DM when they decide.
            {' '}<button type="button" className="qh-btn qh-btn-ghost qh-btn-sm" disabled={wdBusy} onClick={withdraw}>Withdraw</button>
          </div>
        )}
        {wdSaid && !waiting && <div className="qh-req-note" role="status">Withdrawn.</div>}
        {conn && db && !waiting && (
          <div className="qh-autoreq-say">If granted, for <b>{win.label}</b> from the moment a DBA grants it, your {eff === 'RO' ? <b>reads</b> : <b>reads and writes</b>} on <b className="qh-mono">{conn.name || conn.id} · {db}</b> run the moment you submit them, with nobody reviewing. Each run is still logged and still masked.</div>
        )}
        {err && <div className="qh-req-warn">{err}</div>}
      </div>
      <div className="qh-modal-foot">
        <button className="qh-btn qh-btn-ghost" onClick={onClose}>Cancel</button>
        <button className="qh-btn qh-btn-primary is-approval" disabled={!valid} onClick={send}>
          <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M22 2 11 13M22 2l-7 20-4-9-9-4z"/></svg>
          {busy ? 'Sending…' : 'Ask a DBA'}
        </button>
      </div>
    </QhModal>
  );
}

// ---------- Bottom results panel ----------
function ResultsPanel({ tab, setTab, result: liveResult, messages, audit, status: liveStatus, awaitingDba, runMs: liveRunMs, onExport, plan, onToast, colMeta, reqId: liveReqId, unmasked: liveUnmasked, conn: liveConn, onStatement, ranOn: liveRanOn, pending, onWithdraw, outcome, endNote, onResubmit, slackEnabled, timeline, classification, rowCount, sourceSql, ranSchema, pkOf, fkOf, refsOf, onOpenSql, problems, onProblem, lintOn, onFixAi, pins, pinView, onPin, onPinShow, onUnpin, colorRules, onColorRules, dbError }) {
  // Pinned results (2026-12-10). `pinView` is the pin on screen (qh-app.jsx
  // pinViewOf), or null for the live result. While a pin shows, every value
  // below describes the pinned result: its rows, its request id, its
  // connection and its masking. The live run's status and timing do not apply.
  const pv = pinView || null;
  const result = pv ? pv.result : liveResult;
  const unmasked = pv ? pv.unmasked : liveUnmasked;
  const conn = pv ? pv.conn : liveConn;
  const ranOn = pv ? null : liveRanOn;
  const reqId = pv ? pv.pin.reqId : liveReqId;
  const status = pv ? null : liveStatus;
  const runMs = pv ? null : liveRunMs;
  const pinList = Array.isArray(pins) ? pins : [];
  const liveKey = liveResult && liveReqId != null ? qhPinKey({ reqId: liveReqId, statement: liveResult.statement || 1 }) : '';
  const livePinned = !!liveKey && pinList.some(p => qhPinKey(p) === liveKey);
  const [exp, setExp] = React.useState(false);
  // The sorted and filtered view of the grid (2026-12-06, IdP parity). Copy CSV
  // and Copy all as copy those rows, as the grid menu does. It counts only
  // while it belongs to the result on screen.
  const viewRef = React.useRef(null);
  const shownView = () => (viewRef.current && viewRef.current.base === result ? viewRef.current.view : null);
  // The Export menu is long. The panel sits at the bottom of the window, so the
  // menu measures the room below and above the button when it opens, and goes
  // up when the room below is short. It scrolls when neither side fits it.
  const [expPos, setExpPos] = React.useState({ up: false, max: null });
  // Click-away / Escape, not mouse-out: the 6px gap between the button and the
  // menu used to close it mid-reach. See qhUseDismiss.
  const closeExp = React.useCallback(() => setExp(false), []);
  const expRef = qhUseDismiss(exp, closeExp);
  const tabs = [['results', 'Results'], ['plan', 'Plan'], ['messages', 'Messages'], ['problems', 'Problems'], ['audit', 'Audit log']];
  const probs = Array.isArray(problems) ? problems : [];
  const total = result && result.kind === 'table' ? result.total : null;
  // Which of several statements is on screen. A multi-statement run stores one
  // table per statement; `?statement=N` fetches them and the payload says where
  // it sits (`statement` / `statementCount`, 2026-08-20). Before this the
  // second table existed on the server and was unreachable from the UI.
  const stN = (result && result.statement) || 1;
  const stCount = (result && result.statementCount) || 1;
  // The statement that produced the table on screen, for "Generate script as".
  // `sourceSql` is the whole text that ran. A split that does not match the
  // server's statement count gives no statement, so the script says table_name.
  // A pinned result came from another run, so `sourceSql` does not describe it.
  const stParts = !pv && sourceSql && typeof qhSplitStatements === 'function' ? qhSplitStatements(sourceSql) : [];
  // A label with `set` or `stmt` means the tables and the statements are not
  // one to one (a trigger's result set, or a statement with no table), so the
  // table's place says nothing about which part of the split made it.
  const stLab = (result && Array.isArray(result.statements)) ? result.statements.find(s => s && s.n === stN) : null;
  const stSql = !(stLab && (stLab.set || stLab.stmt)) && stParts.length === stCount ? (stParts[stN - 1] || null) : null;
  // A pin is one table. The statement picker steps the live run only.
  const multi = !pv && stCount > 1;
  // The position lives ON the Results tab (CODE brief 2026-08-24). In the action
  // row it sat at the opposite end from the tabs, at 11.5px, beside Export: a
  // nine-statement run looked exactly like a one-statement run and the operator
  // never found it. The Messages tab has carried its count on the tab since the
  // beginning for the same reason — state belongs where the eye starts.
  // Arrows step one; the label opens the list, because eight presses is not a
  // way to reach statement 9. The chevron appears only while Results is the
  // ACTIVE tab — the one state where clicking the label opens the list rather
  // than switching tab, so no click is ambiguous.
  const [stOpen, setStOpen] = React.useState(false);
  const closeSt = React.useCallback(() => setStOpen(false), []);
  const stRef = qhUseDismiss(stOpen, closeSt);
  React.useEffect(() => { if (!multi) setStOpen(false); }, [multi]);
  const go = (n) => { setStOpen(false); if (n >= 1 && n <= stCount && n !== stN && onStatement) onStatement(n); };
  // The list's rows. Built 1..N and each one LOOKED UP by `n`, not taken as an
  // array: `n` is authoritative (CODE 2026-08-24), and a partial or reordered
  // array should cost the rows it is missing, not every label in the list — the
  // earlier `length === stCount` guard failed all-or-nothing, which is how one
  // unlabelled statement made three rows read `Result N`.
  const stAll = (result && Array.isArray(result.statements)) ? result.statements : [];
  const stRows = Array.from({ length: stCount }, (_, i) => {
    const n = i + 1;
    return stAll.find(s => s && s.n === n) || { n };
  });
  const stKbd = (window.QH_KBD || {}).stmt || 'Alt ← / →';

  return (
    <div className="qh-results">
      <div className="qh-res-head">
        <div className="qh-res-tabs">
          {tabs.map(([id, label]) => {
            const on = tab === id;
            const pos = id === 'results' && multi;
            const btn = (
              <button key={id} className={'qh-res-tab' + (on ? ' is-active' : '')}
                onClick={() => {
                  if (pos && on) setStOpen(o => !o);
                  else {
                    setStOpen(false); setTab(id);
                    // A click on Results while a pin shows goes back to the live result.
                    if (id === 'results' && on && pv && onPinShow) onPinShow(null);
                  }
                }}
                aria-haspopup={pos ? 'menu' : undefined} aria-expanded={pos ? (stOpen ? 'true' : 'false') : undefined}
                title={pos ? (on ? 'Pick which statement’s result to show' : 'Showing result ' + stN + ' of ' + stCount) : undefined}>
                {label}
                {pos && <span className="qh-res-count">{stN}/{stCount}</span>}
                {pos && on && <svg className="qh-res-cv" width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="3" strokeLinecap="round" strokeLinejoin="round"><path d="M6 9l6 6 6-6"/></svg>}
                {id === 'messages' && qhMessagesCount(messages, timeline) > 0 && <span className="qh-res-count">{qhMessagesCount(messages, timeline)}</span>}
                {id === 'problems' && probs.length > 0 && (
                  <span className={'qh-res-count' + (probs.some(p => p.level === 'error') ? ' is-err' : probs.some(p => p.level === 'warn') ? ' is-warn' : '')}>{probs.length}</span>
                )}
                {id === 'plan' && plan && plan.hints && plan.hints.some(h => h.level === 'high') && <span className="qh-res-dot" />}
              </button>
            );
            // The pinned results sit right after the Results tab. A chip shows
            // its pin, a second click on it goes back to the live result.
            const chips = id === 'results' && pinList.length > 0 ? (
              <div key="pins" className="qh-res-pins" role="group" aria-label="Pinned results">
                {pinList.map(p => {
                  const k = qhPinKey(p);
                  const pon = !!pv && pv.key === k && tab === 'results';
                  return (
                    <span key={k} className={'qh-res-pin' + (pon ? ' is-on' : '')} title={qhPinTitle(p)}>
                      <button type="button" className="qh-res-pin-b" aria-pressed={pon ? 'true' : 'false'}
                        onClick={() => { if (onPinShow) onPinShow(pon ? null : k); }}>
                        <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round"><path d="M12 17v5M9 3h6l-1 6 3 4H7l3-4z"/></svg>
                        {qhPinLabel(p)}
                      </button>
                      <button type="button" className="qh-res-pin-x" aria-label={'Unpin ' + qhPinLabel(p)} title="Unpin"
                        onClick={() => { if (onUnpin) onUnpin(k); }}>×</button>
                    </span>
                  );
                })}
              </div>
            ) : null;
            if (!pos) return chips ? <React.Fragment key={id}>{btn}{chips}</React.Fragment> : btn;
            return (
              <React.Fragment key={id}>
              <div className={'qh-res-tabg' + (on ? ' is-active' : '')} ref={stRef}>
                <button className="qh-res-stmt-b" disabled={stN <= 1} onClick={() => go(stN - 1)} aria-label="Previous result" title={'Previous result  ·  ' + stKbd}>
                  <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round"><path d="M15 18l-6-6 6-6"/></svg>
                </button>
                {btn}
                <button className="qh-res-stmt-b" disabled={stN >= stCount} onClick={() => go(stN + 1)} aria-label="Next result" title={'Next result  ·  ' + stKbd}>
                  <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round"><path d="M9 6l6 6-6 6"/></svg>
                </button>
                {stOpen && (
                  <div className="qh-res-stlist" role="menu">
                    {/* One table per statement, so this list IS the run's shape.
                        `statements[]` rides on every response and names all N
                        (CODE 2026-08-24); `n` is read from the field, never from
                        the array position — they agree until a statement is
                        skipped after a failure, which is the case that matters.
                        The label is the server's snippet, captured at execution,
                        never the editor's current text: that would be wrong the
                        moment the SQL is edited after running. */}
                    {/* A label with `set` or `stmt` means the tables and the
                        statements are not one to one: a SQL Server statement
                        sent several result sets, or a statement made no table. */}
                    <div className="qh-res-stlist-h">{stAll.some(s => s && (s.set || s.stmt)) ? stCount + ' tables' : stCount + ' statements executed — one table each'}</div>
                    {stRows.map(s => {
                      // The snippet already opens with the keyword, so the kind
                      // chip only appears when it says something the snippet
                      // does not — `SELECT SELECT count(*) …` is two words of ink
                      // for one fact. Never rewrite the server's snippet to
                      // avoid the repeat: a label that is edited on the client
                      // can stop describing the statement that produced it.
                      const kind = s.kind && !String(s.snippet || '').toUpperCase().startsWith(String(s.kind).toUpperCase()) ? s.kind : null;
                      return (
                      <button key={s.n} role="menuitem" className={'qh-res-stlist-i' + (s.n === stN ? ' is-on' : '')} onClick={() => go(s.n)}>
                        <span className="qh-res-stlist-n">{s.n}</span>
                        <span className="qh-res-stlist-t">
                          {kind && <span className="qh-res-stlist-k">{kind}</span>}
                          {s.set && <span className="qh-res-stlist-k" title={'Result set ' + s.set + ' of this statement'}>{'RESULT ' + s.set}</span>}
                          <span className="qh-res-stlist-s" title={s.snippet || undefined}>{s.snippet || ('Result ' + s.n)}</span>
                        </span>
                        {s.n === stN && <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.6" strokeLinecap="round" strokeLinejoin="round"><path d="M20 6L9 17l-5-5"/></svg>}
                      </button>
                      );
                    })}
                  </div>
                )}
              </div>
              {chips}
              </React.Fragment>
            );
          })}
        </div>
        <div className="qh-res-actions">
          {/* Where these rows came from. The tab's target can be re-pointed after a
              run, so this reads the connection the query WAS sent to — same rule
              as the unmasked chip: the header describes the grid, not the
              toolbar. A forced run's badge takes this slot: both answer "where
              did it run", and the header has no room for two. */}
          {result && conn && qhHosting(conn) && !(ranOn && ranOn.forced) && (
            <span className="qh-res-loc" title={'Ran on ' + conn.name + (conn.host ? ' · ' + conn.host + (conn.port ? ':' + conn.port : '') : '') + ' · ' + qhHostingFull(conn)}>
              <img className="qh-prov-logo" src={qhProviderLogo(qhTags(conn).provider)} alt="" draggable={false} />
              {qhHosting(conn)}
            </span>
          )}
          {result && <RanOnBadge ranOn={ranOn} />}
          {/* A result that came back unmasked says so ON the result, not only on
              the switch that produced it: the grid is what someone reads, quotes
              and screenshots, and it must never look like a masked one. */}
          {result && unmasked && (
            <span className="qh-res-unmasked" title="This result has unmasked data in its PII columns.">
              <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round"><rect x="4" y="10" width="16" height="10" rx="2"/><path d="M8 10V7a4 4 0 017.5-1.8"/></svg>
              Unmasked
            </span>
          )}
          {reqId && <span className="qh-res-req" title="Request id — reserved when this tab opened">#{reqId}</span>}
          {status && <StatusPill status={status} awaitingDba={awaitingDba} outcome={outcome} />}
          {/* A failed run, with the AI assistant on: send the SQL and the
              error to the assistant's Fix mode (qh-app.jsx fixWithAi). */}
          {status === 'failed' && onFixAi && (
            <button type="button" className="qh-btn qh-btn-ghost qh-btn-sm qh-res-fixai" onClick={onFixAi}
              title="Send the SQL that ran and the error to the AI assistant">
              <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><path d="M12 3l1.8 4.7L18.5 9.5l-4.7 1.8L12 16l-1.8-4.7L5.5 9.5l4.7-1.8z"/></svg>
              Fix with AI
            </button>
          )}
          {runMs != null && <span className="qh-res-time">{runMs} ms</span>}
          {total != null && <span className="qh-res-rows">{total.toLocaleString()} rows</span>}
          {/* Pin keeps this result as a chip beside Results. The next run
              replaces only the live result. */}
          {!pv && result && result.kind === 'table' && onPin && (
            <button type="button" className="qh-btn qh-btn-ghost qh-btn-sm qh-res-pinbtn" disabled={livePinned}
              onClick={onPin} title={livePinned ? 'This result is pinned' : 'Keep this result. The next run does not replace it.'}>
              <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M12 17v5M9 3h6l-1 6 3 4H7l3-4z"/></svg>
              {livePinned ? 'Pinned' : 'Pin'}
            </button>
          )}
          {result && result.kind === 'table' && (
            <>
              <button className="qh-btn qh-btn-ghost qh-btn-sm" title="Copy the whole result as CSV to the clipboard" onClick={() => onExport('copy-csv', shownView())}>
                <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 01-2-2V4a2 2 0 012-2h9a2 2 0 012 2v1"/></svg>
                Copy CSV
              </button>
              <div className="qh-export" ref={expRef}>
                <button className="qh-btn qh-btn-ghost qh-btn-sm"
                        onClick={() => {
                          if (!exp && expRef.current) {
                            const r = expRef.current.getBoundingClientRect();
                            const below = window.innerHeight - r.bottom;
                            const above = r.top;
                            const up = below < 340 && above > below;
                            setExpPos({ up, max: Math.max(160, Math.floor((up ? above : below) - 12)) });
                          }
                          setExp(e => !e);
                        }}
                        aria-haspopup="menu" aria-expanded={exp}>
                  <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M12 4v11M7 10l5 5 5-5M5 20h14"/></svg>
                  Export
                  <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round"><path d="M6 9l6 6 6-6"/></svg>
                </button>
                {exp && (
                  <div className={'qh-export-menu' + (expPos.up ? ' is-up' : '')}
                       style={expPos.max ? { maxHeight: expPos.max } : undefined}>
                    <button onClick={() => { setExp(false); onExport('csv'); }}>Download CSV (.csv)</button>
                    <button onClick={() => { setExp(false); onExport('xlsx'); }}>Download Excel (.xlsx)</button>
                    <button onClick={() => { setExp(false); onExport('csv-bom'); }}
                            title="A byte order mark makes Excel show accented letters right">Download CSV for Excel (.csv)</button>
                    <button onClick={() => { setExp(false); onExport('tsv'); }}>Download TSV (.tsv)</button>
                    <button onClick={() => { setExp(false); onExport('json'); }}>Download JSON (.json)</button>
                    <button onClick={() => { setExp(false); onExport('md'); }}>Download Markdown table (.md)</button>
                    <button onClick={() => { setExp(false); onExport('sql'); }}
                            title="INSERT statements for a table named table_name">Download SQL INSERT (.sql)</button>
                    <div className="qh-ctx-sep" />
                    <button onClick={() => { setExp(false); onExport('copy-csv', shownView()); }}>Copy all as CSV</button>
                    <button onClick={() => { setExp(false); onExport('copy-tsv', shownView()); }}>Copy all as TSV</button>
                  </div>
                )}
              </div>
            </>
          )}
        </div>
      </div>

      <div className="qh-res-body">
        {/* Remounted per statement: the grid's page, selection and column
            widths all describe ONE table, and statement 2 is a different table
            with different columns — carrying page 4 into it would ask the server
            for rows past the end. */}
        {/* 2026-10-24: a request that waits, or ended without a result, says so
            here instead of "Run a query to see results here." */}
        {/* A pinned result: a bar that names it, then its grid, a load line or
            the reason it cannot show. */}
        {tab === 'results' && pv && (
          <div className="qh-res-pinbar" role="status">
            <span className="qh-res-pinbar-t" title={qhPinTitle(pv.pin)}>Pinned result {qhPinLabel(pv.pin)} · request #{pv.pin.reqId}</span>
            <button type="button" className="qh-btn qh-btn-ghost qh-btn-sm" onClick={() => onPinShow && onPinShow(null)}>Show the live result</button>
            <button type="button" className="qh-btn qh-btn-ghost qh-btn-sm qh-res-pinbar-x" onClick={() => onUnpin && onUnpin(pv.key)}>Unpin</button>
          </div>
        )}
        {tab === 'results' && pv && !pv.result && !pv.error && <div className="qh-res-pinmsg">Loading the pinned result…</div>}
        {tab === 'results' && pv && pv.error && (
          <div className="qh-res-pinmsg is-err" role="alert">
            <span>{pv.error === 'gone'
              ? 'This result is no longer on the server. QueryHub deletes results after a set time. Run the query again to get new rows.'
              : pv.error}</span>
            <button type="button" className="qh-btn qh-btn-ghost qh-btn-sm" onClick={() => onUnpin && onUnpin(pv.key)}>Remove the pin</button>
          </div>
        )}
        {tab === 'results' && !pv && !result && pending && <PendingCard since={pending.since} expiresAt={pending.expiresAt} onWithdraw={onWithdraw} slackEnabled={slackEnabled} />}
        {tab === 'results' && !pv && !result && !pending && status === 'rejected' && qhOutcomeInfo(outcome) && <EndedCard outcome={outcome} note={endNote} onResubmit={onResubmit} />}
        {tab === 'results' && (pv ? !!pv.result : !(!result && (pending || (status === 'rejected' && qhOutcomeInfo(outcome))))) && <ResultsView key={pv ? 'pin' + pv.key : 'st' + stN} result={result} status={pv ? 'done' : status} onToast={onToast} colMeta={colMeta} unmasked={unmasked} engineId={qhEngineId(conn && conn.engine)} sourceSql={stSql} ranSchema={ranSchema} pkOf={pkOf} fkOf={fkOf} refsOf={refsOf} onOpenSql={onOpenSql} onView={(v) => { viewRef.current = v; }} colorRules={colorRules} onColorRules={onColorRules} />}
        {tab === 'plan' && <PlanView plan={plan} />}
        {tab === 'messages' && <MessagesView messages={messages} timeline={timeline} reqId={reqId} classification={classification} rowCount={rowCount} dbError={dbError} />}
        {tab === 'problems' && <ProblemsView problems={probs} onPick={onProblem} lintOn={lintOn} />}
        {tab === 'audit' && <RunAuditView audit={audit} />}
      </div>
    </div>
  );
}

// The request waits for a DBA (2026-10-24). An amber card: what happens next,
// since when, and the one action the person has (Withdraw). It shows a time left
// ONLY when the request carries `expiresAt`: the dev routes send none today, so
// the card says nothing about minutes then.
function PendingCard({ since, expiresAt, onWithdraw, slackEnabled }) {
  const ago = qhAgo(since);
  const ends = expiresAt && !isNaN(new Date(expiresAt).getTime()) ? new Date(expiresAt).toLocaleString() : null;
  return (
    <div className="qh-pend-card" role="status">
      <div className="qh-pend-head"><span className="qh-pulse" />Waiting for a DBA</div>
      <p className="qh-pend-text">{slackEnabled === false
        ? 'A DBA decides this. You get a bell item when they do.'
        : 'A DBA decides this. You get a Slack message and a bell item when they do.'}</p>
      {ago && <p className="qh-pend-meta">Submitted {ago}.</p>}
      {ends && <p className="qh-pend-meta">If nobody decides, the request expires on {ends}.</p>}
      {onWithdraw && <button className="qh-btn qh-btn-ghost qh-pend-withdraw" onClick={() => onWithdraw()} title="Withdraw this request before it runs">Withdraw</button>}
    </div>
  );
}

// A request that ended without a result: what happened, and what to do next.
// "Changes requested" carries the one new action, a new tab with the same SQL and
// target (client side only, nothing is sent until the person submits).
const QH_ENDED_TEXT = {
  denied: 'A DBA denied this request. Nothing ran.',
  withdrawn: 'You withdrew this request before it ran. Nothing ran.',
  expired: 'Nobody decided in time, so the request closed. Nothing ran. Submit it again if you still need it.',
  changes_requested: 'A DBA asked for changes. Nothing ran. Edit the SQL and submit it again.',
  skipped: 'An earlier item of this run failed, and the run stops at the first failure. Nothing ran here.',
};
// `note` is the DBA's own line from Messages ("Rejected by <name>: <note>"), for the
// two outcomes where a DBA wrote one. Nothing is invented here: no line, no note.
function EndedCard({ outcome, note, onResubmit }) {
  const info = qhOutcomeInfo(outcome);
  if (!info) return null;
  return (
    <div className="qh-end-card" role="status" data-outcome={outcome}>
      <div className="qh-end-head"><span className={'qh-status ' + info.cls}>{info.label}</span></div>
      <p className="qh-pend-text">{QH_ENDED_TEXT[outcome]}</p>
      {note && <p className="qh-end-note">{note}</p>}
      {outcome === 'changes_requested' && onResubmit && (
        <button className="qh-btn qh-btn-primary qh-end-resub" onClick={() => onResubmit()} title="Open a new tab with this SQL and this target">Edit and resubmit</button>
      )}
    </div>
  );
}

// Graphic plan (2026-12-10): one box per plan step, the top step first, a line
// to each child. The bar shows the step's own share of the plan cost. Wide
// plans scroll sideways. The boxes are plain DOM, and the CSS draws the lines.
const QH_PLAN_VIEWS = [
  ['tree', 'Tree', 'Show the plan as boxes, the top step first'],
  ['list', 'List', 'Show the plan as an indented list'],
];
function PlanGraphNode({ item }) {
  const n = item.node;
  const pct = qhPlanCostPct(n);
  const target = n.relation && n.index ? n.relation + ' · ' + n.index : (n.relation || n.index || '');
  return (
    <li>
      <div className={'qh-pg-box' + (n.warn ? ' is-warn' : '')} title={qhPlanNodeTip(n)} data-plan-node={n.id != null ? String(n.id) : ''}>
        <div className="qh-pg-op">{n.op}</div>
        {target && <div className="qh-pg-rel">{target}</div>}
        {n.planRows != null
          ? <div className="qh-pg-rows">est. {Number(n.planRows).toLocaleString()} {Number(n.planRows) === 1 ? 'row' : 'rows'}</div>
          : (n.detail ? <div className="qh-pg-rel">{n.detail}</div> : null)}
        {pct != null && (
          <div className="qh-pg-cost">
            <span className="qh-pg-bar"><span className="qh-pg-fill" data-cost={qhPlanCostLevel(pct)} style={{ width: pct + '%' }} /></span>
            <span className="qh-pg-pct">{pct}%</span>
          </div>
        )}
        {n.warn && <span className="qh-pg-warn">seq scan</span>}
      </div>
      {item.kids.length > 0 && <ul>{item.kids.map((k, i) => <PlanGraphNode key={k.node.id != null ? k.node.id : 'i' + i} item={k} />)}</ul>}
    </li>
  );
}

function PlanGraph({ p }) {
  const roots = qhPlanTree(p.nodes);
  return (
    <div className="qh-plan-graph">
      <div className="qh-plan-meta">Planning: {p.planningMs} ms · est. {p.rows.toLocaleString()} rows · {p.scan}</div>
      {p.truncated && <div className="qh-plan-cut">The plan is large. QueryHub shows only the first {p.nodes.length} steps.</div>}
      <div className="qh-pg-scroll">
        <ul className="qh-pg-tree">{roots.map((r, i) => <PlanGraphNode key={r.node.id != null ? r.node.id : 'i' + i} item={r} />)}</ul>
      </div>
    </div>
  );
}

function PlanView({ plan }) {
  // The hook stays before the early return.
  const [view, setView] = React.useState(qhPlanViewLoad);
  React.useEffect(() => { try { localStorage.setItem(QH_PLANVIEW_KEY, view); } catch (e) {} }, [view]);
  if (!plan) return <div className="qh-empty"><DBIcons.play /><div>Press Explain to preview the plan and risk hints.</div><div className="qh-empty-hint">No execution — static analysis only</div></div>;
  const { plan: p, hints } = plan;
  return (
    <div className="qh-planwrap">
      <div className="qh-plan-hints">
        {hints.map((h, i) => (
          <div key={i} className={'qh-hint risk-' + h.level}>
            <span className="qh-hint-dot" />
            <span className="qh-hint-lvl">{h.level === 'high' ? 'High' : h.level === 'med' ? 'Medium' : 'OK'}</span>
            <span className="qh-hint-text">{h.text}</span>
          </div>
        ))}
      </div>
      <div className="qh-seg qh-plan-viewseg" role="group" aria-label="Plan view">
        {QH_PLAN_VIEWS.map(([v, label, tip]) => (
          <button key={v} type="button" className={'qh-seg-opt' + (view === v ? ' is-active' : '')} aria-pressed={view === v} data-plan-view={v} title={tip} onClick={() => setView(v)}>{label}</button>
        ))}
      </div>
      {view === 'tree' ? <PlanGraph p={p} /> : <div className="qh-plan-tree">
        <div className="qh-plan-meta">Planning: {p.planningMs} ms · est. {p.rows.toLocaleString()} rows · {p.scan}</div>
        {p.nodes.map((n, i) => (
          <div key={i} className={'qh-plan-node' + (n.warn ? ' is-warn' : '')} style={{ paddingLeft: (10 + n.d * 22) + 'px' }}>
            {n.d > 0 && <span className="qh-plan-arrow">→</span>}
            <span className="qh-plan-op">{n.op}</span>
            <span className="qh-plan-detail">{n.detail}</span>
            {n.warn && <span className="qh-plan-warn">seq scan</span>}
          </div>
        ))}
      </div>}
    </div>
  );
}

const QH_PAGE_SIZES = [100, 500, 1000];
// `engineId`, `sourceSql` and `pkOf` feed "Generate script as" (2026-11-10).
// `sourceSql` is the statement that produced the result. It must be the SQL
// that ran, not the editor text, which can change after the run. `pkOf(sql)`
// gives the primary key columns that UPDATE may use, or [].
// `fkOf(sql)` and `refsOf(sql)` feed the related rows of the grid menu
// (2026-11-20, P2.9): the foreign keys of the result's table, and the tables
// whose foreign keys point at it. `onOpenSql(sql, name)` opens a new tab.
function ResultsView({ result: baseResult, status, onToast, colMeta, unmasked, engineId, sourceSql, ranSchema, pkOf, fkOf, refsOf, onOpenSql, onView, colorRules, onColorRules }) {
  // Sort and filter (2026-10-25). `result` below is the derived view. It is the
  // same object as `baseResult` when there is no sort and no filter, so paging,
  // selection and copy work on the sorted and filtered rows with no other change.
  // The hook call stays before every early return.
  const tools = qhUseResultView(baseResult);
  const result = tools.view;
  // The Export menu of the panel copies the rows this grid shows (2026-12-06):
  // tell the panel which view goes with which result.
  React.useEffect(() => { if (onView) onView({ base: baseResult, view: result }); });
  // Column header tooltip. Two sources, in this order:
  //
  //   1. `result.colTypes[c]` — what the DRIVER reported for this exact result
  //      (migration 083). Authoritative, and it covers aliases, expressions,
  //      aggregates and joins that no catalog lookup can resolve.
  //   2. the schema snapshot (`colMeta`) — fallback for results that ran before
  //      083, and the only source for `not null`, which the driver does not
  //      report reliably (psycopg gives null_ok=None for every column).
  //
  // Nullability shows only when the snapshot is unambiguous about the name, so a
  // driver type can appear on its own. That is the honest rendering: the type is
  // known, the nullability is not.
  const colTitle = (c) => qhResultColTitle(c, colMeta && colMeta[c],
    result && result.colTypes && result.colTypes[c]);
  const [pageSize, setPageSize] = React.useState(100);
  const [page, setPage] = React.useState(0);
  const [colW, setColW] = React.useState({});
  const [sel, setSel] = React.useState(() => new Set());
  // Keyboard cursor (the 'current cell'), distinct from `anchor`, which is
  // where a shift-extended rectangle is measured from.
  const [cursor, setCursor] = React.useState(null);
  const viewRef = React.useRef(null);
  const [colSel, setColSel] = React.useState(() => new Set());
  const [anchor, setAnchor] = React.useState(null);
  const colAnchorRef = React.useRef(null);
  const dragRef = React.useRef(null);
  const resizeRef = React.useRef(null);
  const gripStartRef = React.useRef(null);
  const scrollRef = React.useRef(null);

  const isTable = result && result.kind === 'table';
  // `piiCols` is documented as an object array ({col,label,mask}) and older
  // payloads send bare strings. Accept either — with one shape assumed, the
  // masked-column marker silently never appears (same normalisation as the
  // admin queue's mapQueue).
  const piiSet = React.useMemo(() => new Set(((result && result.piiCols) || [])
    .map(c => (typeof c === 'string' ? c : (c && c.col))).filter(Boolean)), [result]);
  // Column widths reset for a new result only. A sort or filter changes
  // `result` but keeps the widths the user dragged.
  React.useEffect(() => { setColW({}); }, [baseResult]);
  React.useEffect(() => { setPage(0); setSel(new Set()); setColSel(new Set()); setAnchor(null); setCursor(null); }, [result]);

  React.useEffect(() => {
    const up = () => { dragRef.current = null; resizeRef.current = null; };
    const move = (e) => {
      if (resizeRef.current) {
        const { col, startX, startW } = resizeRef.current;
        const w = Math.max(48, Math.round(startW + (e.clientX - startX)));
        setColW(prev => ({ ...prev, [col]: w }));
      }
    };
    window.addEventListener('mouseup', up);
    window.addEventListener('mousemove', move);
    return () => { window.removeEventListener('mouseup', up); window.removeEventListener('mousemove', move); };
  }, []);

  const total = isTable ? result.total : 0;
  const totalPages = Math.max(1, Math.ceil(total / pageSize));
  const safePage = Math.min(page, totalPages - 1);
  const offset = safePage * pageSize;
  // Rows for the current page. The inline first page (result.rows) covers the
  // common case with zero network; pages beyond it stream from /rows via
  // result.fetchPage. The prototype mock has no .rows/.fetchPage, so it always
  // falls through to the synchronous slice. Selection/copy read result.slice.
  const [rows, setRows] = React.useState(() => (isTable && result && result.slice) ? result.slice(0, pageSize) : []);
  // The page whose rows are on screen. A failed fetch goes back to it, so the
  // offset stays where the shown rows end and Next asks for the same page again.
  const shownPageRef = React.useRef(0);
  React.useEffect(() => {
    if (!isTable) { setRows([]); return; }
    const loaded = (result.rows || []).length;
    if (offset + pageSize <= loaded || !result.fetchPage) {
      setRows(result.slice(offset, pageSize)); shownPageRef.current = safePage; return;
    }
    let alive = true;
    result.fetchPage(offset, pageSize)
      .then(rs => { if (alive) { setRows(rs); shownPageRef.current = safePage; } })
      .catch(() => {
        if (!alive) return;
        setPage(shownPageRef.current);
        if (onToast) onToast('Could not load that page. Try again.');
      });
    return () => { alive = false; };
  }, [result, offset, pageSize, isTable]);
  const cols = isTable ? result.cols : [];
  const dispVal = (row, c) => { const v = row[c]; return v == null ? '' : String(v); };

  // Default column widths. The grid is `table-layout: fixed` so that a
  // dragged width is actually honoured — auto layout re-measured content on
  // every render and simply overrode the <colgroup>, which is why the resize
  // grip appeared to do nothing. Fixed layout means every column needs a
  // width, so derive a sensible one from the header and a sample of the
  // rows instead of letting the browser split the table evenly.
  // The widths come from the FIRST page of a new result and stay fixed while
  // the person pages, sorts or filters. They depend on `baseResult` only.
  const defW = React.useMemo(() => {
    const w = {};
    const src = baseResult && baseResult.kind === 'table' && typeof baseResult.slice === 'function' ? baseResult : null;
    const first = src ? src.slice(0, 30) : [];
    ((src && src.cols) || []).forEach(c => {
      let n = String(c).length;
      for (const r of first) { const l = dispVal(r, c).length; if (l > n) n = l; }
      w[c] = Math.max(96, Math.min(420, Math.round(n * 7.6) + 28));
    });
    return w;
  }, [baseResult]);
  const widthOf = (c) => colW[c] || defW[c] || 160;

  // Find in results (2026-11-11, Devart J1). `find` is the filter's matcher
  // (qhResMatcher). `hits` lists every matching cell of the filtered rows, in
  // row order, at most 10,000. Enter, Shift+Enter and the arrow buttons go to
  // the next or the previous one: the page turns and the cell is selected.
  const find = tools.find;
  const hitsInfo = React.useMemo(() => {
    if (!isTable || !find || !find.matcher || tools.loading) return { list: [], capped: false };
    const all = result.slice(0, total);
    const scan = find.column !== undefined ? [cols.indexOf(find.column)].filter(i => i >= 0) : cols.map((_, i) => i);
    const list = [];
    for (let r = 0; r < all.length && list.length < 10000; r++) {
      for (const ci of scan) if (find.matcher.test(dispVal(all[r], cols[ci]))) list.push({ r, c: ci });
    }
    return { list, capped: list.length >= 10000 };
  }, [isTable, find, result, total, tools.loading]);
  const [hitIdx, setHitIdx] = React.useState(-1);
  React.useEffect(() => { setHitIdx(-1); }, [hitsInfo]);
  const [jump, setJump] = React.useState(null);
  React.useEffect(() => {
    if (!jump) return;
    const host = scrollRef.current;
    const cell = host && host.querySelector('[data-cell="' + jump.r + ':' + jump.c + '"]');
    if (cell && cell.scrollIntoView) cell.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  }, [jump, rows]);
  const goHit = (dir) => {
    const list = hitsInfo.list;
    if (!list.length) return;
    const i = hitIdx < 0 ? (dir > 0 ? 0 : list.length - 1) : (hitIdx + dir + list.length) % list.length;
    const h = list[i];
    const p = Math.floor(h.r / pageSize), rr = h.r - p * pageSize;
    setHitIdx(i);
    setPage(p);
    setColSel(new Set());
    setSel(new Set([rr + ':' + h.c]));
    setAnchor({ r: rr, c: h.c });
    setCursor({ r: rr, c: h.c });
    setJump({ r: rr, c: h.c, n: Date.now() });
  };
  // A cell's text with each match in a <mark>. Only the filter's column when
  // the filter names one.
  const markCell = (text, c) => {
    const m = find && find.matcher;
    if (!m || !text || (find.column !== undefined && find.column !== c)) return text;
    const rs = m.ranges(text);
    if (!rs.length) return text;
    const out = [];
    let pos = 0;
    rs.forEach(([a, b], i) => {
      if (a > pos) out.push(text.slice(pos, a));
      out.push(<mark key={i} className="qh-res-hit">{text.slice(a, b)}</mark>);
      pos = b;
    });
    if (pos < text.length) out.push(text.slice(pos));
    return out;
  };

  // Peek: the grid ellipsises at the column width and disables text selection
  // (drag-select owns the mouse), so a long value could be neither read nor
  // partially copied. Double-click opens the full value in a selectable box.
  const [peek, setPeek] = React.useState(null);
  // The window opens at the cell or at the menu. Its HTML and Image views are
  // taller than the Text view, so measure the box after each render and move
  // it until all of it is on the screen (qhPeekPlace).
  const peekRef = React.useRef(null);
  React.useLayoutEffect(() => {
    const el = peekRef.current;
    if (!peek || !el) return;
    const b = el.getBoundingClientRect();
    const at = qhPeekPlace(peek.top, peek.left, b.width, b.height, window.innerWidth, window.innerHeight);
    if (at.top !== peek.top || at.left !== peek.left) setPeek((p) => (p ? { ...p, ...at } : p));
  }, [peek]);

  // Grid context menu. The browser's own menu never offers "Copy" here: the
  // grid is user-select:none (drag-select owns the mouse), so there is no text
  // selection for it to act on. A data grid has to bring its own — this is the
  // SSMS behaviour (Copy / Copy with Headers) people expect.
  const [gmenu, setGmenu] = React.useState(null);
  // Group panel (2026-11-20, P2.11). The picked columns in pick order, and an
  // optional numeric column. A new result clears both.
  const [grpOpen, setGrpOpen] = React.useState(false);
  // Colour rules (2026-12-10). The rules belong to the editor tab
  // (`colorRules`, stored in the workspace). The panel uses the Group panel
  // slot, so only one of the two is open.
  const [crOpen, setCrOpen] = React.useState(false);
  const crRules = React.useMemo(() => qhCrNormalize(colorRules), [colorRules]);
  const crCompiled = React.useMemo(() => qhCrCompile(crRules), [crRules]);
  const [grpCols, setGrpCols] = React.useState([]);
  const [grpNum, setGrpNum] = React.useState('');
  // Distinct values (2026-12-06, IdP parity) groups up to 5,000 rows of the
  // sorted and filtered view, not only this page. The rows belong to one view:
  // a new sort, filter or result goes back to the page rows.
  const [grpAll, setGrpAll] = React.useState(null);
  React.useEffect(() => { setGrpCols([]); setGrpNum(''); setGrpAll(null); }, [baseResult]);
  const gridContextMenu = (ri, ci, e) => {
    e.preventDefault();
    // Right-clicking outside the current selection moves the selection to that
    // cell first, so the menu always acts on what you pointed at.
    if (ri != null && ci != null && !sel.has(keyOf(ri, ci)) && !colSel.has(ci)) {
      setSel(new Set([keyOf(ri, ci)])); setColSel(new Set());
      setAnchor({ r: ri, c: ci }); setCursor({ r: ri, c: ci });
    }
    // The menu opens at the pointer. qhUseFloatMenu then moves it until all of
    // it is on the screen. It scrolls when the window is shorter than the menu.
    setGmenu({ x: e.clientX, y: e.clientY, r: ri, c: ci });
  };
  // Escape closes the menu and gives the keys back to the grid.
  const gmenuRef = qhUseFloatMenu(gmenu, setGmenu, () => { setGmenu(null); focusGrid(); });
  qhUseEscapeClose(!!peek, () => setPeek(null));
  const menuCopy = (withHeaders) => {
    const text = selectionClipboardText(withHeaders);
    setGmenu(null);
    if (!text) { onToast && onToast('Nothing selected to copy.'); return; }
    qhCopyText(text).then(ok => onToast && onToast(ok
      ? (withHeaders ? 'Copied with headers (TSV).' : 'Copied (TSV).')
      : 'Could not copy — the browser blocked clipboard access.'));
  };

  // Copy as CSV, JSON, XML or HTML (Devart J3): the rows and columns that
  // "Generate script as" reads (selectionScriptData).
  // Each column's SQL type: the type the run recorded, else the catalog type.
  const colTypeMap = () => {
    const types = {};
    cols.forEach((c) => {
      const t = (result.colTypes && result.colTypes[c]) || (colMeta && colMeta[c] && colMeta[c].type);
      if (t) types[c] = t;
    });
    return types;
  };
  const menuCopyAs = (kind, label) => {
    setGmenu(null);
    const d = selectionScriptData();
    if (!d || !d.ci.length) { onToast && onToast('Nothing selected to copy.'); return; }
    // The types make JSON numbers, booleans and nulls (qhResJsonKind).
    const text = qhResCopyAs(kind, d.ci.map(i => cols[i]), d.src.map(r => d.ci.map(i => r[cols[i]])), colTypeMap());
    const n = d.src.length;
    qhCopyText(text).then(ok => onToast && onToast(ok
      ? 'Copied ' + n.toLocaleString() + ' row' + (n === 1 ? '' : 's') + ' as ' + label + '.'
      : 'Could not copy — the browser blocked clipboard access.'));
  };
  // Copy all rows (USR-050, IdP parity): every row of the sorted and filtered
  // view, up to 5,000, with a header line. It does not look at the selection.
  const menuCopyAll = (kind) => {
    setGmenu(null);
    const CAP = 5000;
    const n = Math.min(total, CAP);
    const src = result.slice(0, n);
    const text = qhResCopyAs(kind, cols, src.map(r => cols.map(c => r[c])), colTypeMap());
    qhCopyText(text).then(ok => onToast && onToast(ok
      ? 'Copied ' + qhCount(n, 'row') + (total > CAP ? ' (first 5,000)' : '') + ' as ' + kind.toUpperCase() + '.'
      : 'Could not copy — the browser blocked clipboard access.'));
  };
  // Distinct values (USR-050): the column under the pointer, or the one
  // selected column. The Group panel opens with only that column, so it lists
  // each value with its row count.
  const menuCol = gmenu ? (gmenu.c != null ? gmenu.c : (colSel.size === 1 ? [...colSel][0] : null)) : null;
  const menuDistinct = () => {
    const c = cols[menuCol];
    setGmenu(null);
    if (c == null) return;
    setGrpCols([c]); setGrpNum(''); setGrpOpen(true); setGrpAll(null);
    const view = result;
    qhResRowsUpTo(view, QH_RES_MAX_ROWS)
      .then(all => setGrpAll({ view, rows: all }))
      .catch(() => onToast && onToast('Could not load every row. Distinct values counts this page only.'));
  };
  // Copy column names (Devart J4): the selected columns, the columns of the
  // selected cells, or every column. With types: one `name type` per line.
  const menuCopyNames = (withTypes) => {
    setGmenu(null);
    const ci = colSel.size ? [...colSel].sort((a, b) => a - b)
      : sel.size ? [...new Set([...sel].map(k => Number(k.split(':')[1])))].sort((a, b) => a - b)
      : cols.map((_, i) => i);
    const text = qhResColumnNames(ci.map(i => cols[i]), colTypeMap(), withTypes);
    qhCopyText(text).then(ok => onToast && onToast(ok
      ? 'Copied ' + ci.length + ' column name' + (ci.length === 1 ? '' : 's') + (withTypes ? ' with types.' : '.')
      : 'Could not copy — the browser blocked clipboard access.'));
  };

  const keyOf = (r, c) => r + ':' + c;
  const rectKeys = (a, b) => {
    const s = new Set();
    const r0 = Math.min(a.r, b.r), r1 = Math.max(a.r, b.r), c0 = Math.min(a.c, b.c), c1 = Math.max(a.c, b.c);
    for (let r = r0; r <= r1; r++) for (let c = c0; c <= c1; c++) s.add(keyOf(r, c));
    return s;
  };
  const union = (a, b) => { const s = new Set(a); b.forEach(k => s.add(k)); return s; };

  // Every way of starting a selection has to take focus. preventDefault (which
  // drag-select needs, so the browser doesn't select page text) also stops the
  // browser moving focus, so we move it ourselves — otherwise focus stays
  // wherever it was, typically the SQL editor, and grid keystrokes are judged
  // against that element instead of the grid. Only cellDown used to do this,
  // so a selection made by clicking a header or a row number left focus in the
  // editor and its Ctrl+C was ambiguous between the two.
  const focusGrid = () => {
    if (viewRef.current) viewRef.current.focus({ preventScroll: true });
  };
  const cellDown = (r, c, e) => {
    // A right-click fires mousedown FIRST, so without this the selection
    // collapsed to the cell under the pointer before the context menu could
    // read it — right-clicking a multi-cell selection appeared to forget it.
    // (It "worked" with Ctrl/Shift held only because those branches extend
    // rather than replace.) Selection changes belong to the primary button;
    // onContextMenu decides what to do for the secondary one.
    if (e.button === 2) return;
    e.preventDefault();
    focusGrid();
    setColSel(new Set());
    if (e.shiftKey && anchor) { setSel(rectKeys(anchor, { r, c })); dragRef.current = { mode: 'range', anchor }; return; }
    if (e.metaKey || e.ctrlKey) {
      const next = new Set(sel); const k = keyOf(r, c);
      next.has(k) ? next.delete(k) : next.add(k);
      setSel(next); setAnchor({ r, c }); dragRef.current = { mode: 'add', anchor: { r, c }, base: next };
      return;
    }
    setSel(new Set([keyOf(r, c)])); setAnchor({ r, c }); setCursor({ r, c }); dragRef.current = { mode: 'range', anchor: { r, c } };
  };
  const cellEnter = (r, c) => {
    const d = dragRef.current; if (!d) return;
    const rect = rectKeys(d.anchor, { r, c });
    setSel(d.mode === 'add' ? union(d.base, rect) : rect);
  };
  const colDown = (c, e) => {
    if (e.button === 2) return;   // see cellDown
    e.preventDefault();
    focusGrid();
    setSel(new Set());
    if (e.shiftKey && colAnchorRef.current != null) {
      const a = Math.min(colAnchorRef.current, c), b = Math.max(colAnchorRef.current, c);
      const s = new Set(); for (let i = a; i <= b; i++) s.add(i); setColSel(s); return;
    }
    if (e.metaKey || e.ctrlKey) { const s = new Set(colSel); s.has(c) ? s.delete(c) : s.add(c); setColSel(s); colAnchorRef.current = c; return; }
    setColSel(new Set([c])); colAnchorRef.current = c;
  };
  const rowDown = (r, e) => {
    if (e.button === 2) return;   // see cellDown
    e.preventDefault();
    setColSel(new Set());
    const rowKeys = new Set(); for (let c = 0; c < cols.length; c++) rowKeys.add(keyOf(r, c));
    if (e.metaKey || e.ctrlKey) { setSel(union(sel, rowKeys)); setAnchor({ r, c: 0 }); return; }
    setSel(rowKeys); setAnchor({ r, c: 0 });
  };
  const selectAll = () => { setSel(new Set()); setColSel(new Set(cols.map((_, i) => i))); };

  const buildCopy = (sep) => {
    if (!sel.size) return '';
    const byRow = {};
    sel.forEach(k => { const [r, c] = k.split(':').map(Number); (byRow[r] = byRow[r] || []).push(c); });
    const rIdx = Object.keys(byRow).map(Number).sort((a, b) => a - b);
    return rIdx.map(r => byRow[r].sort((a, b) => a - b).map(c => dispVal(rows[r], cols[c])).join(sep)).join('\n');
  };
  const copySelection = () => {
    if (colSel.size) {
      const CAP = 5000;
      const cs = [...colSel].sort((a, b) => a - b);
      const n = Math.min(total, CAP);
      const all = result.slice(0, n);
      const header = cs.map(ci => cols[ci]).join('\t');
      const body = all.map(r => cs.map(ci => dispVal(r, cols[ci])).join('\t')).join('\n');
      qhCopyText(header + '\n' + body).then(ok => onToast && onToast(ok
        ? 'Copied ' + cs.length + ' column' + (cs.length > 1 ? 's' : '') + ' × ' + n.toLocaleString() + ' rows' + (total > CAP ? ' (first 5,000)' : '') + ' as TSV.'
        : 'Could not copy — the browser blocked clipboard access.'));
      return;
    }
    if (!sel.size) return;
    const text = buildCopy('\t');
    qhCopyText(text).then(ok => onToast && onToast(ok
      ? sel.size + ' cell' + (sel.size > 1 ? 's' : '') + ' copied (tab-separated — pastes as a grid).'
      : 'Could not copy — the browser blocked clipboard access.'));
  };
  // The clipboard text for the current selection, or '' when nothing is
  // selected. Shared by the native `copy` event handler and the grid's own
  // context menu. `withHeaders` prepends the column names of the selected
  // columns (SSMS's "Copy with Headers").
  const selectionClipboardText = (withHeaders) => {
    if (!colSel.size && sel.size && withHeaders) {
      const ci = [...new Set([...sel].map(k => Number(k.split(':')[1])))].sort((a, b) => a - b);
      return ci.map(i => cols[i]).join('\t') + '\n' + buildCopy('\t');
    }
    if (colSel.size) {
      const CAP = 5000;
      const cs = [...colSel].sort((a, b) => a - b);
      const all = result.slice(0, Math.min(total, CAP));
      return [cs.map(ci => cols[ci]).join('\t')]
        .concat(all.map(r => cs.map(ci => dispVal(r, cols[ci])).join('\t'))).join('\n');
    }
    return sel.size ? buildCopy('\t') : '';
  };
  // "Generate script as" (2026-11-10) reads the same rows and columns as the
  // clipboard text above. Selected columns give every loaded row up to 5,000.
  // Cells give their rows and the union of their columns, the header line that
  // "Copy with headers" writes. The copy formats fill a ragged selection to that
  // union. The scripts do not: `rowCols[n]` holds the column names that were
  // selected in row n, and a script writes only those. Writing the others would
  // put the value on screen over a value that may have changed since.
  const selectionScriptData = () => {
    if (colSel.size) {
      const ci = [...colSel].sort((a, b) => a - b);
      return { ci, src: result.slice(0, Math.min(total, 5000)) };
    }
    if (!sel.size) return null;
    const byRow = {};
    sel.forEach((k) => { const [r, c] = k.split(':').map(Number); (byRow[r] = byRow[r] || new Set()).add(cols[c]); });
    const ri = Object.keys(byRow).map(Number).filter(r => rows[r]).sort((a, b) => a - b);
    const ci = [...new Set([...sel].map(k => Number(k.split(':')[1])))].sort((a, b) => a - b);
    return { ci, src: ri.map(r => rows[r]), rowCols: ri.map(r => byRow[r]) };
  };
  // Copies the script through the grid's copy path. It opens no tab and runs
  // nothing. Without a usable primary key, UPDATE writes a placeholder.
  const menuScript = (kind) => {
    setGmenu(null);
    const d = selectionScriptData();
    const types = {};
    cols.forEach((c) => {
      const t = (result.colTypes && result.colTypes[c]) || (colMeta && colMeta[c] && colMeta[c].type);
      if (t) types[c] = t;
    });
    const text = d ? qhResultScript(kind, {
      columns: d.ci.map(i => cols[i]),
      rows: d.src.map(r => d.ci.map(i => r[cols[i]])),
      allColumns: cols,
      fullRows: d.src.map(r => cols.map(c => r[c])),
      rowColumns: d.rowCols,
      // The schema the query ran in pins a bare table name. The engine and the
      // schema go to the key lookup as well, so it folds names the same way.
      table: qhResultScriptTable(sourceSql, engineId, ranSchema),
      only: qhResultScriptOnly(sourceSql, engineId),
      engineId, masked: piiSet, pkCols: (pkOf && sourceSql) ? pkOf(sourceSql, engineId, ranSchema) : [], types,
    }) : '';
    if (!text) { onToast && onToast('Nothing selected to copy.'); return; }
    const label = QH_RESULT_SCRIPT_LABELS[kind] || 'SQL';
    qhCopyText(text).then(ok => onToast && onToast(ok
      ? 'Copied the ' + label + ' script.'
      : 'Could not copy — the browser blocked clipboard access.'));
  };
  const scriptKinds = typeof qhResultScriptKinds === 'function' ? qhResultScriptKinds(engineId || 'postgres') : [];
  // Keyboard cell navigation. Selection used to be mouse-only: without this,
  // a keyboard-only user could read the grid but never select or copy a cell.
  // Arrows move the cursor and select that one cell; Shift+arrow extends the
  // rectangle from the anchor, matching what shift-click already does.
  const gridFocused = () => {
    const host = viewRef.current;
    return !!(host && (host === document.activeElement || host.contains(document.activeElement)));
  };
  const moveCursor = (dr, dc, extend, absolute) => {
    if (!cols.length || !rows.length) return;
    const cur = cursor || anchor || { r: 0, c: 0 };
    const target = absolute || {
      r: Math.min(rows.length - 1, Math.max(0, cur.r + dr)),
      c: Math.min(cols.length - 1, Math.max(0, cur.c + dc)),
    };
    setColSel(new Set());
    setCursor(target);
    if (extend) {
      const a = anchor || cur;
      setAnchor(a);
      setSel(rectKeys(a, target));
    } else {
      setAnchor(target);
      setSel(new Set([keyOf(target.r, target.c)]));
    }
    // Keep the cursor on screen — a grid can be much wider and longer than
    // the viewport, and arrow keys that scroll nothing feel broken.
    const host = scrollRef.current;
    if (host) {
      const cell = host.querySelector('[data-cell="' + target.r + ':' + target.c + '"]');
      if (cell && cell.scrollIntoView) cell.scrollIntoView({ block: 'nearest', inline: 'nearest' });
    }
  };
  // Copy is driven by the NATIVE `copy` event, not by intercepting the
  // keystroke. `clipboardData.setData` is synchronous and needs no permission,
  // so it succeeds in exactly the cases where the async clipboard API quietly
  // refuses (unfocused document, gesture rules) — and it also makes
  // right-click → Copy and the Edit menu work, which the keydown hook never
  // did. The keydown path below is kept only as a fallback for a browser that
  // raises no `copy` event (the grid is user-select:none, so there is usually
  // no DOM selection to trigger one).
  const copyHandledRef = React.useRef(0);
  React.useEffect(() => {
    const fromField = (t) => !!t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.isContentEditable);
    const onCopy = (e) => {
      if (!(sel.size || colSel.size)) return;
      if (fromField(e.target) || fromField(document.activeElement)) return;
      if (window.getSelection && String(window.getSelection()).length) return;
      const text = selectionClipboardText();
      if (!text || !e.clipboardData) return;
      e.clipboardData.setData('text/plain', text);
      e.preventDefault();
      copyHandledRef.current = Date.now();
      onToast && onToast(colSel.size
        ? 'Copied ' + colSel.size + ' column' + (colSel.size > 1 ? 's' : '') + ' as TSV.'
        : sel.size + ' cell' + (sel.size > 1 ? 's' : '') + ' copied (tab-separated — pastes as a grid).');
    };
    document.addEventListener('copy', onCopy);
    return () => document.removeEventListener('copy', onCopy);
  });
  React.useEffect(() => {
    const onKey = (e) => {
      // The filter box keeps its own copy, select all and arrow keys.
      if (document.activeElement && document.activeElement.className === 'qh-res-filter') return;
      // A field inside the grid (the colour rules and group panels) keeps its
      // own copy and select all.
      const fe = document.activeElement;
      if (fe && (fe.tagName === 'INPUT' || fe.tagName === 'TEXTAREA' || fe.tagName === 'SELECT')) return;
      if ((e.metaKey || e.ctrlKey) && (e.key === 'c' || e.key === 'C')
          && (sel.size || colSel.size) && gridFocused()) {
        // The gate is "is the grid focused", the same test Ctrl+A uses. It
        // used to be "yield only to a field that has a selection of its OWN",
        // because back then a grid click left focus in the SQL editor and a
        // focus test would have blocked every grid copy. Now all three ways of
        // starting a selection call focusGrid(), so focus is the honest
        // signal — and it has to be, because the editor's Ctrl+C copies the
        // caret's whole line when nothing is selected (VS Code behaviour).
        // Under the old rule the grid stole exactly that keystroke, since a
        // collapsed caret satisfied "no selection of its own".
        if (window.getSelection && String(window.getSelection()).length) return;
        // Copy SYNCHRONOUSLY, inside the keystroke's own gesture. Deferring
        // this (waiting to see whether the browser raises `copy`) loses the
        // user activation, and both execCommand and the async clipboard API
        // then refuse — which is why the deferred version copied nothing.
        // The grid is user-select:none, so with no DOM selection most
        // browsers never raise `copy` here anyway.
        e.preventDefault(); copySelection();
        return;
      }
      if ((e.metaKey || e.ctrlKey) && (e.key === 'a' || e.key === 'A') && gridFocused()) {
        e.preventDefault(); selectAll();
        return;
      }
      if (e.metaKey || e.ctrlKey || e.altKey || !gridFocused()) return;
      const ae = document.activeElement;
      if (ae && (ae.tagName === 'INPUT' || ae.tagName === 'TEXTAREA' || ae.tagName === 'SELECT' || ae.isContentEditable)) return;
      const ext = e.shiftKey;
      switch (e.key) {
        case 'ArrowDown':  e.preventDefault(); moveCursor(1, 0, ext); break;
        case 'ArrowUp':    e.preventDefault(); moveCursor(-1, 0, ext); break;
        case 'ArrowRight': e.preventDefault(); moveCursor(0, 1, ext); break;
        case 'ArrowLeft':  e.preventDefault(); moveCursor(0, -1, ext); break;
        case 'Home':       e.preventDefault(); moveCursor(0, 0, ext, { r: (cursor || anchor || { r: 0 }).r, c: 0 }); break;
        case 'End':        e.preventDefault(); moveCursor(0, 0, ext, { r: (cursor || anchor || { r: 0 }).r, c: cols.length - 1 }); break;
        case 'PageDown':   e.preventDefault(); moveCursor(10, 0, ext); break;
        case 'PageUp':     e.preventDefault(); moveCursor(-10, 0, ext); break;
        default: break;
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  });

  if (!result) {
    return <div className="qh-empty">
      <DBIcons.play />
      <div>Run a query to see results here.</div>
      <div className="qh-empty-hint">⌘/Ctrl + Enter to run</div>
    </div>;
  }
  if (result.kind === 'affected') {
    const info = qhAffectedInfo(result);
    return <div className="qh-noresult">
      <div className="qh-noresult-title">{info.title}</div>
      <div className="qh-noresult-msg">{info.detail}</div>
    </div>;
  }

  const startGrip = (c, e) => {
    e.preventDefault(); e.stopPropagation();
    const th = e.currentTarget.closest('th');
    resizeRef.current = { col: c, startX: e.clientX, startW: th ? th.getBoundingClientRect().width : 120 };
  };
  // Fit a column to the header and to the cells of the loaded page.
  const fitCol = (c) => {
    const w = qhFitColWidth(c, rows.map(r => dispVal(r, c)));
    setColW(prev => ({ ...prev, [c]: w }));
  };
  // Keyboard on the resize edge: arrows step the width, Escape restores the
  // width the edge had when it got focus.
  const gripKey = (c, e) => {
    const next = qhGripKeyWidth(e.key, widthOf(c), gripStartRef.current && gripStartRef.current.col === c ? gripStartRef.current.w : null);
    if (next == null) return;
    e.preventDefault(); e.stopPropagation();
    setColW(prev => ({ ...prev, [c]: next }));
  };
  const allSelected = colSel.size === cols.length && cols.length > 0;
  const from = total === 0 ? 0 : offset + 1;
  const to = Math.min(offset + rows.length, total);

  // Sum bar. It reads the cells that `sel` points at on this page, or whole
  // columns (first 5,000 rows) when columns are selected. Plain code, no hook.
  let sumInfo = null;
  if (colSel.size || sel.size) {
    const vals = [];
    let n = 0;
    if (colSel.size) {
      const all = result.slice(0, Math.min(total, 5000));
      [...colSel].forEach(ci => { n += all.length; all.forEach(r => vals.push(r[cols[ci]])); });
    } else {
      sel.forEach(k => {
        const [r, ci] = k.split(':').map(Number);
        if (rows[r] && cols[ci] != null) { n += 1; vals.push(rows[r][cols[ci]]); }
      });
    }
    if (n >= 2) sumInfo = { n, agg: qhResAggregate(vals) };
  }
  // A BigInt (an exact integer past 2^53, qhResExactInt) prints every digit.
  const resNum = (x) => (typeof x === 'bigint' ? x.toLocaleString('en-US')
    : Number(x).toLocaleString('en-US', { maximumFractionDigits: 6 }));
  const resShort = (t) => (String(t).length > 40 ? String(t).slice(0, 40) + '…' : String(t));
  const filterText = tools.filter ? String(tools.filter) : '';
  const peekPretty = peek ? qhPrettyJson(peek.value) : null;
  // The data viewer (M11): one value as Text, JSON, XML, HTML, Hex or Image.
  // Only the views that the value supports get a button.
  const peekModes = peek ? qhViewModes(peek.value) : null;
  const peekMode = peek ? (peek.mode && peekModes.modes.indexOf(peek.mode) >= 0 ? peek.mode : peekModes.initial) : null;
  const peekImage = peekMode === 'image' ? qhImageDataUrl(peek.value) : null;
  const peekShown = !peek ? ''
    : peekMode === 'json' ? (peekPretty && !peek.raw ? peekPretty : peek.value)
    : peekMode === 'xml' ? (qhPrettyXml(peek.value) || peek.value)
    : peekMode === 'hex' ? qhHexDump(qhCellBytes(peek.value))
    : peek.value;

  // Column types for the NULL marker, built once per render, not per cell.
  const cellTypes = isTable ? colTypeMap() : {};
  const capNote = qhResCapNote(baseResult);
  // Group panel (P2.11): the rows of this page, as the grid shows them, or
  // the rows Distinct values loaded for this view. The numeric picker lists
  // the typed numeric columns, and an untyped column with a number in them.
  const grpRows = grpAll && grpAll.view === result ? grpAll.rows : rows;
  const grp = grpOpen && isTable ? qhGroupRows(cols, grpRows, grpCols, grpNum || null, cellTypes) : null;
  const grpPartial = total > grpRows.length || !!capNote;
  const grpNumCols = grpOpen ? cols.filter(c => (cellTypes[c]
    ? qhResJsonKind(cellTypes[c]) === 'number'
    : grpRows.some(r => /^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$/.test(dispVal(r, c).trim())))) : [];
  // Related rows (P2.9) for the cell under the grid menu. Plain code, no hook.
  const rel = (() => {
    if (!gmenu || gmenu.r == null || gmenu.c == null || !sourceSql || !onOpenSql) return null;
    const row = rows[gmenu.r], c = cols[gmenu.c];
    if (!row || c == null || qhResIsNull(row[c], cellTypes[c])) return null;
    const lc = String(c).toLowerCase();
    const fk = (fkOf ? fkOf(sourceSql) : []).find(f => String(f.col).toLowerCase() === lc) || null;
    const refs = (refsOf ? refsOf(sourceSql) : []).filter(f => String(f.refCol).toLowerCase() === lc);
    if (!fk && !refs.length) return null;
    return { c, v: row[c], fk, refs, masked: piiSet.has(c) && !unmasked };
  })();
  // A new tab with the SELECT. Nothing runs until the person runs it.
  const openRelated = (o) => {
    setGmenu(null);
    if (!rel || rel.masked) return;
    const sql = qhRelatedSql({ engine: engineId || 'postgres', table: o.table, col: o.col, value: rel.v,
      limit: o.limit, type: cellTypes[rel.c] });
    if (sql) onOpenSql(sql, o.table);
  };
  // Colour rules: the colours of the rows on this page. Only the screen
  // changes. Copy and export read the rows, never a colour.
  const crOn = !!onColorRules && isTable;
  const crPaint = crOn && crCompiled.length ? rows.map(r => qhCrPaint(crCompiled, cols, r,
    (c) => ({ isNull: qhResIsNull(r[c], cellTypes[c]), masked: piiSet.has(c) && !unmasked }))) : null;
  const crSet = (list) => { if (onColorRules) onColorRules(qhCrNormalize(list)); };
  const crEdit = (i, p) => crSet(crRules.map((r, k) => (k === i ? { ...r, ...p } : r)));
  const crMove = (i) => { if (i < 1) return; const l = crRules.slice(); const [x] = l.splice(i, 1); l.splice(i - 1, 0, x); crSet(l); };
  return (
    <div className={'qh-resultsview' + (grpOpen || (crOpen && crOn) ? ' is-grouping' : '')} tabIndex={0} ref={viewRef} role="grid"
         aria-label="Query result" aria-rowcount={total}>
      <div className="qh-res-tools">
        <input type="text" className="qh-res-filter" aria-label="Filter rows"
          placeholder="Filter rows, or column:value"
          value={filterText} disabled={!tools.enabled}
          title={tools.enabled ? undefined : tools.reason}
          onChange={(e) => tools.setFilter(e.target.value)}
          onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); goHit(e.shiftKey ? -1 : 1); } }} />
        {filterText && tools.enabled && (
          <button type="button" className="qh-res-filter-clear" aria-label="Clear filter" title="Clear filter"
            onClick={() => tools.setFilter('')}>×</button>
        )}
        {tools.enabled && (
          <span className="qh-res-opts" role="group" aria-label="Find options">
            {[['caseSensitive', 'Aa', 'Match case'], ['word', 'ab', 'Whole word'], ['regex', '.*', 'Regular expression']].map(([k, label, name]) => (
              <button key={k} type="button" className={'qh-res-opt' + (tools.opts[k] ? ' is-on' : '')}
                aria-pressed={tools.opts[k] ? 'true' : 'false'} aria-label={name} title={name}
                onClick={() => tools.toggleOpt(k)}>{label}</button>
            ))}
          </span>
        )}
        {hitsInfo.list.length > 0 && (
          <span className="qh-res-hitnav">
            <button type="button" className="qh-res-opt" aria-label="Previous match" title="Previous match (Shift+Enter)" onClick={() => goHit(-1)}>↑</button>
            <button type="button" className="qh-res-opt" aria-label="Next match" title="Next match (Enter)" onClick={() => goHit(1)}>↓</button>
            <span className="qh-res-tools-note qh-res-hitn">
              {(hitIdx >= 0 ? (hitIdx + 1).toLocaleString() + ' of ' : '') + hitsInfo.list.length.toLocaleString() + (hitsInfo.capped ? '+' : '') + (hitsInfo.list.length === 1 ? ' match' : ' matches')}
            </span>
          </span>
        )}
        {find && find.error && <span className="qh-res-tools-note is-error">{find.error}</span>}
        {tools.loading && <span className="qh-res-tools-note">Loading all rows…</span>}
        {tools.error && <span className="qh-res-tools-note is-error">{String(tools.error)}</span>}
        {filterText && !tools.loading && !tools.error && (
          <span className="qh-res-tools-note">{tools.shown.toLocaleString()} of {tools.total.toLocaleString()} rows</span>
        )}
        {/* Read from `baseResult`: a sorted or filtered view says
            truncated: false, and the cap is still true. */}
        {capNote && <span className="qh-res-tools-note is-warn qh-res-capped" role="status">{capNote}</span>}
        <span className="qh-flex1" />
        <button type="button" className={'qh-res-opt qh-group-toggle' + (grpOpen ? ' is-on' : '')}
          aria-pressed={grpOpen ? 'true' : 'false'}
          title="Count the rows of this page by the values of 1 to 3 columns."
          onClick={() => { setGrpAll(null); setCrOpen(false); setGrpOpen(o => !o); }}>Group</button>
        {crOn && (
          <button type="button" className={'qh-res-opt qh-group-toggle qh-cr-toggle' + (crOpen ? ' is-on' : '')}
            aria-pressed={crOpen ? 'true' : 'false'}
            title="Colour the cells or rows of this page that match a rule."
            onClick={() => { setGrpAll(null); setGrpOpen(false); setCrOpen(o => !o); }}>
            {'Colour rules' + (crRules.length ? ' (' + crRules.length + ')' : '')}
          </button>
        )}
      </div>
      <div className="qh-table-scroll" ref={scrollRef}>
        {/* Explicit total width: `table-layout: fixed` is only honoured when
            the table itself has a width — with the stylesheet's `width: auto`
            the browser kept auto-sizing from content and the dragged <col>
            widths were ignored. Summing the columns also means the table
            overflows into the scroller instead of squeezing columns, which is
            what makes a wide result readable. */}
        <table className="qh-table qh-table-grid"
          style={{ width: 56 + cols.reduce((n, c) => n + widthOf(c), 0) }}>
          <colgroup>
            <col style={{ width: 56 }} />
            {cols.map(c => <col key={c} style={{ width: widthOf(c) }} />)}
          </colgroup>
          <thead>
            <tr>
              <th className={'qh-th-idx' + (allSelected ? ' is-sel' : '')}
                onMouseDown={(e) => { if (e.button === 2) return; e.preventDefault(); selectAll(); }}
                onContextMenu={(e) => { if (!sel.size && !colSel.size) selectAll(); gridContextMenu(null, null, e); }}
                title="Select all — right-click to copy the whole result">#</th>
              {cols.map((c, ci) => {
                const pii = piiSet.has(c);
                const colOn = colSel.has(ci);
                return (
                  <th key={c} className={colOn ? 'is-sel' : ''} onMouseDown={(e) => colDown(ci, e)}
                    aria-sort={tools.sort && tools.sort.col === c ? (tools.sort.dir === 'desc' ? 'descending' : 'ascending') : undefined}
                    onContextMenu={(e) => {
                      // Right-clicking a column you haven't selected selects
                      // it first, so "Copy" always means what you pointed at.
                      if (!colSel.has(ci)) { setColSel(new Set([ci])); setSel(new Set()); }
                      gridContextMenu(null, ci, e);
                    }}
                    title={colTitle(c)}>
                    <span className="qh-th-name">{c}{pii && <span className={'qh-pii-dot' + (unmasked ? ' is-open' : '')} title={unmasked ? 'PII, unmasked' : 'Masked (PII)'} />}</span>
                    {tools.enabled && (() => {
                      const dir = tools.sort && tools.sort.col === c ? tools.sort.dir : null;
                      const d = dir === 'asc' ? 'M12 19V5M5 12l7-7 7 7' : dir === 'desc' ? 'M12 5v14M5 12l7 7 7-7' : 'M8 9l4-4 4 4M8 15l4 4 4-4';
                      return (
                        <button type="button" className={'qh-th-sort' + (dir ? ' is-on' : '')}
                          aria-label={'Sort by ' + c}
                          title={dir === 'asc' ? 'Sort descending' : dir === 'desc' ? 'Clear sort' : 'Sort ascending'}
                          onMouseDown={(e) => e.stopPropagation()}
                          onClick={() => tools.toggleSort(c)}>
                          <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={d} /></svg>
                        </button>
                      );
                    })()}
                    <span className="qh-col-grip" role="separator" aria-orientation="vertical"
                      aria-label={'Resize column ' + c} aria-valuenow={widthOf(c)} aria-valuemin={QH_COL_MIN} aria-valuemax={QH_COL_MAX} tabIndex={0}
                      title="Drag to resize. Double-click to fit. Arrow keys change the width."
                      onMouseDown={(e) => startGrip(c, e)}
                      onDoubleClick={(e) => { e.stopPropagation(); fitCol(c); }}
                      onFocus={() => { gripStartRef.current = { col: c, w: widthOf(c) }; }}
                      onKeyDown={(e) => gripKey(c, e)} />
                  </th>
                );
              })}
            </tr>
          </thead>
          <tbody>
            {rows.map((r, ri) => (
              <tr key={ri}>
                <td className="qh-td-idx" onMouseDown={(e) => rowDown(ri, e)}
                  onContextMenu={(e) => {
                    const rowKeys = new Set();
                    for (let c = 0; c < cols.length; c++) rowKeys.add(keyOf(ri, c));
                    // Keep a multi-row selection; otherwise take this row.
                    const already = sel.has(keyOf(ri, 0));
                    if (!already) { setSel(rowKeys); setColSel(new Set()); setAnchor({ r: ri, c: 0 }); }
                    gridContextMenu(null, null, e);
                  }}>{(offset + ri + 1).toLocaleString()}</td>
                {cols.map((c, ci) => {
                  const pii = piiSet.has(c);
                  const seld = sel.has(keyOf(ri, ci)) || colSel.has(ci);
                  // SQL NULL shows as a styled `NULL`. Only the screen
                  // changes: copy and export still read dispVal ('').
                  const isNull = qhResIsNull(r[c], cellTypes[c]);
                  const crP = crPaint && crPaint[ri];
                  const crVar = crP ? qhCrColorVar((crP.cells && crP.cells[c]) || crP.row) : '';
                  return (
                    <td key={c} data-cell={ri + ':' + ci} aria-selected={seld || undefined}
                      style={crVar ? { '--qh-cr': crVar } : undefined}
                      className={(seld ? 'qh-td-sel ' : '') + (crVar ? 'qh-td-cr ' : '')
                        + (cursor && cursor.r === ri && cursor.c === ci ? 'qh-td-cursor ' : '')
                        + (isNull ? 'qh-td-null' : pii && !unmasked ? 'qh-td-masked' : (qhIsNumCell(cellTypes[c], r[c]) ? 'qh-td-num' : ''))}
                      title={dispVal(r, c)}
                      onMouseDown={(e) => cellDown(ri, ci, e)} onMouseEnter={() => cellEnter(ri, ci)}
                      onContextMenu={(e) => gridContextMenu(ri, ci, e)}
                      onDoubleClick={(e) => {
                        const el = e.currentTarget;
                        // Only worth a popover when the value is actually
                        // clipped — opening one for a value you can already
                        // read in full is just a box in the way.
                        if (el.scrollWidth <= el.clientWidth) return;
                        const b = el.getBoundingClientRect();
                        setPeek({ col: c, value: dispVal(r, c),
                          top: Math.min(b.bottom + 6, window.innerHeight - 260),
                          left: Math.min(b.left, window.innerWidth - 420) });
                      }}>
                      {isNull ? 'NULL' : markCell(dispVal(r, c), c)}
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {grp && (
        <aside className="qh-group-panel" aria-label="Group rows">
          <div className="qh-group-head">
            <b>Group rows</b>
            <span className="qh-flex1" />
            <button type="button" className="qh-btn qh-btn-ghost qh-btn-sm" onClick={() => { setGrpAll(null); setGrpOpen(false); }}>Close</button>
          </div>
          {grpPartial && <div className="qh-group-note" role="note">{grpRows === rows
            ? 'Groups the rows on this page only.'
            : 'Groups the first ' + qhCount(grpRows.length, 'row') + '.'}</div>}
          <div className="qh-group-pick" role="group" aria-label="Group by columns">
            {cols.map((c) => {
              const at = grpCols.indexOf(c);
              const full = at < 0 && grpCols.length >= 3;
              return (
                <label key={c} className={'qh-group-col' + (full ? ' is-off' : '')} title={full ? 'Pick at most 3 columns.' : undefined}>
                  <input type="checkbox" checked={at >= 0} disabled={full}
                    onChange={() => setGrpCols(p => (p.indexOf(c) >= 0 ? p.filter(x => x !== c) : p.concat([c]).slice(0, 3)))} />
                  <span className="qh-group-colname">{c}</span>
                  {at >= 0 && <span className="qh-group-ord">{at + 1}</span>}
                </label>
              );
            })}
          </div>
          {grpNumCols.length > 0 && (
            <label className="qh-group-num">
              Sum, min and max of
              <select value={grpNum} onChange={(e) => setGrpNum(e.target.value)}>
                <option value="">(none)</option>
                {grpNumCols.map(c => <option key={c} value={c}>{c}</option>)}
              </select>
            </label>
          )}
          <div className="qh-group-total" role="status">
            {grp.total.toLocaleString() + (grpRows === rows ? ' rows on this page, ' : ' rows, ') + grp.distinct.toLocaleString() + (grp.distinct === 1 ? ' group' : ' groups')}
          </div>
          {grpCols.length === 0
            ? <div className="qh-group-empty">Pick 1 to 3 columns.</div>
            : (
              <div className="qh-group-list">
                <table className="qh-group-table">
                  <thead>
                    <tr>
                      {grpCols.map(c => <th key={c}>{c}</th>)}
                      <th className="qh-group-n">Count</th>
                      {grpNum && <th className="qh-group-n">Sum</th>}
                      {grpNum && <th className="qh-group-n">Min</th>}
                      {grpNum && <th className="qh-group-n">Max</th>}
                    </tr>
                  </thead>
                  <tbody>
                    {grp.groups.map((g, gi) => (
                      <tr key={gi}>
                        {g.key.map((k, ki) => (
                          <td key={ki} className={(g.nulls ? g.nulls[ki] : k === QH_GROUP_NULL) ? 'qh-group-null' : undefined} title={k}>{k}</td>
                        ))}
                        <td className="qh-group-n">{g.count.toLocaleString()}</td>
                        {grpNum && <td className="qh-group-n">{g.sum == null ? '' : resNum(g.sum)}</td>}
                        {grpNum && <td className="qh-group-n">{g.min == null ? '' : resNum(g.min)}</td>}
                        {grpNum && <td className="qh-group-n">{g.max == null ? '' : resNum(g.max)}</td>}
                      </tr>
                    ))}
                  </tbody>
                </table>
                {grp.distinct > grp.groups.length && (
                  <div className="qh-group-more">{'Shows the top ' + grp.groups.length + ' of ' + grp.distinct.toLocaleString() + ' groups.'}</div>
                )}
              </div>
            )}
        </aside>
      )}
      {crOpen && crOn && !grp && (
        <aside className="qh-group-panel qh-cr-panel" aria-label="Colour rules">
          <div className="qh-group-head">
            <b>Colour rules</b>
            <span className="qh-flex1" />
            <button type="button" className="qh-btn qh-btn-ghost qh-btn-sm" disabled={!crRules.length}
              title="Remove every colour rule of this tab." onClick={() => crSet([])}>Clear rules</button>
            <button type="button" className="qh-btn qh-btn-ghost qh-btn-sm" onClick={() => setCrOpen(false)}>Close</button>
          </div>
          <div className="qh-cr-help">Colours the rows on this page. The first rule that matches wins. A masked value never matches.</div>
          {crRules.map((r, i) => {
            const cc = crCompiled[i] || {};
            const noValue = r.op === 'null' || r.op === 'notnull';
            const gone = r.col && cols.indexOf(r.col) < 0;
            return (
              <div key={i} className="qh-cr-rule" role="group" aria-label={'Rule ' + (i + 1)}>
                <div className="qh-cr-line">
                  <span className="qh-group-ord">{i + 1}</span>
                  <select aria-label="Column" value={r.col} onChange={(e) => crEdit(i, { col: e.target.value })}>
                    <option value="">Any column</option>
                    {cols.map(c => <option key={c} value={c}>{c}</option>)}
                    {gone && <option value={r.col}>{r.col + ' (not in this result)'}</option>}
                  </select>
                  <select aria-label="Scope" value={r.scope} onChange={(e) => crEdit(i, { scope: e.target.value })}
                    title="Colour the cell that matches, or the whole row.">
                    <option value="cell">Cell</option>
                    <option value="row">Row</option>
                  </select>
                  <button type="button" className="qh-res-opt" aria-label="Move rule up" title="Move up. A rule higher in the list wins."
                    disabled={i === 0} onClick={() => crMove(i)}>↑</button>
                  <button type="button" className="qh-res-opt" aria-label="Remove rule" title="Remove this rule."
                    onClick={() => crSet(crRules.filter((x, k) => k !== i))}>×</button>
                </div>
                <div className="qh-cr-line">
                  <select aria-label="Operator" value={r.op} onChange={(e) => crEdit(i, { op: e.target.value })}>
                    {QH_CR_OPS.map(([k, label]) => <option key={k} value={k}>{label}</option>)}
                  </select>
                  {!noValue && (
                    <input type="text" aria-label="Value" value={r.value} className={cc.error ? 'is-err' : ''}
                      placeholder={r.op === 'regex' ? 'Regular expression' : 'Value'}
                      aria-invalid={cc.error ? 'true' : undefined}
                      onChange={(e) => crEdit(i, { value: e.target.value })} />
                  )}
                </div>
                <div className="qh-cr-line" role="radiogroup" aria-label="Colour">
                  {QH_CR_COLORS.map(([k, label, v]) => (
                    <button key={k} type="button" role="radio" aria-checked={r.color === k ? 'true' : 'false'}
                      className={'qh-cr-swatch' + (r.color === k ? ' is-on' : '')} aria-label={label} title={label}
                      style={{ background: 'linear-gradient(' + v + ', ' + v + '), var(--bg-white)' }}
                      onClick={() => crEdit(i, { color: k })} />
                  ))}
                </div>
                {cc.error && <div className="qh-cr-err" role="alert">{cc.error}</div>}
              </div>
            );
          })}
          <div className="qh-cr-line">
            <button type="button" className="qh-btn qh-btn-ghost qh-btn-sm" disabled={crRules.length >= QH_CR_MAX}
              title={crRules.length >= QH_CR_MAX ? 'A tab has at most ' + QH_CR_MAX + ' rules.' : 'Add a rule at the end of the list.'}
              onClick={() => crSet(crRules.concat([{ col: '', op: 'eq', value: '', color: QH_CR_COLORS[0][0], scope: 'cell' }]))}>Add rule</button>
          </div>
        </aside>
      )}
      {gmenu && (
        <>
          <div className="qh-ctx-backdrop" onClick={() => setGmenu(null)} onContextMenu={(e) => { e.preventDefault(); setGmenu(null); }} />
          <div className="qh-ctxmenu" ref={gmenuRef} style={{ left: gmenu.x, top: gmenu.y }}>
            <button onClick={() => menuCopy(false)}>Copy</button>
            <button onClick={() => menuCopy(true)}>Copy with headers</button>
            <div className="qh-ctx-head" role="presentation">Copy as</div>
            <div className="qh-ctx-row">
              {QH_RES_COPY_KINDS.map(([k, label]) => (
                <button key={k} className="qh-ctx-chip" onClick={() => menuCopyAs(k, label)}>{label}</button>
              ))}
            </div>
            <button onClick={() => menuCopyAll('csv')}>Copy all rows as CSV</button>
            <button onClick={() => menuCopyAll('tsv')}>Copy all rows as TSV</button>
            <button onClick={() => menuCopyNames(false)}>Copy column names</button>
            <button onClick={() => menuCopyNames(true)}>Copy column names and types</button>
            {rel && (
              <>
                <div className="qh-ctx-sep" />
                {rel.fk && (
                  <button className="qh-ctx-related" disabled={rel.masked}
                    title={rel.masked ? 'The value is masked.' : 'Opens a new tab with a SELECT on ' + rel.fk.refTable + '. Nothing runs until you run it.'}
                    onClick={() => openRelated({ table: rel.fk.refTable, col: rel.fk.refCol, limit: 0 })}>Open referenced row</button>
                )}
                {rel.refs.length > 0 && (
                  <>
                    <div className="qh-ctx-head" role="presentation">Rows that reference this</div>
                    {rel.refs.map(f => (
                      <button key={f.table + '.' + f.col} className="qh-ctx-script qh-ctx-related" disabled={rel.masked}
                        title={rel.masked ? 'The value is masked.' : 'Opens a new tab with the first 100 rows of ' + f.table + '. Nothing runs until you run it.'}
                        onClick={() => openRelated({ table: f.table, col: f.col, limit: 100 })}>{f.table + '.' + f.col}</button>
                    ))}
                  </>
                )}
              </>
            )}
            {scriptKinds.length > 0 && (
              <>
                <div className="qh-ctx-sep" />
                <div className="qh-ctx-head" role="presentation">Generate script as</div>
                {scriptKinds.map(k => (
                  <button key={k} className="qh-ctx-script" onClick={() => menuScript(k)}>{QH_RESULT_SCRIPT_LABELS[k]}</button>
                ))}
              </>
            )}
            <div className="qh-ctx-sep" />
            {menuCol != null && <button onClick={menuDistinct}>Distinct values…</button>}
            <button onClick={() => { if (gmenu.c != null) { setColSel(new Set([gmenu.c])); setSel(new Set()); } setGmenu(null); }}>Select column</button>
            <button onClick={() => { selectAll(); setGmenu(null); }}>Select all</button>
            <div className="qh-ctx-sep" />
            <button onClick={() => {
              const r = rows[gmenu.r], c = cols[gmenu.c];
              setGmenu(null);
              if (r && c != null) setPeek({ col: c, value: dispVal(r, c), top: gmenu.y, left: gmenu.x });
            }}>Show full value…</button>
          </div>
        </>
      )}
      {peek && (
        <>
          <div className="qh-ctx-backdrop" onClick={() => setPeek(null)} />
          <div className="qh-peek" ref={peekRef} style={{ top: peek.top, left: peek.left }} onMouseDown={(e) => e.stopPropagation()}>
            <div className="qh-peek-head">
              <b>{peek.col}</b>
              <span>{peek.value.length.toLocaleString()} chars</span>
              <span className="qh-flex1" />
              {peekMode === 'json' && peekPretty && (
                <button type="button" className="qh-btn qh-btn-ghost qh-btn-sm qh-res-pretty" aria-pressed={!peek.raw}
                  title={peek.raw ? 'Show formatted JSON' : 'Show the original text'}
                  onClick={() => setPeek(p => ({ ...p, raw: !p.raw }))}>{peek.raw ? 'Raw' : 'Pretty'}</button>
              )}
              <button className="qh-btn qh-btn-ghost qh-btn-sm"
                onClick={() => qhCopyText(peekShown).then(ok => onToast && onToast(ok ? 'Cell copied.' : 'Could not copy — the browser blocked clipboard access.'))}>Copy</button>
              <button className="qh-btn qh-btn-ghost qh-btn-sm" onClick={() => setPeek(null)}>Close</button>
            </div>
            <div className="qh-peek-modes" role="group" aria-label="View as">
              {peekModes.modes.map(m => (
                <button key={m} type="button" className="qh-btn qh-btn-ghost qh-btn-sm qh-peek-mode" aria-pressed={peekMode === m}
                  onClick={() => setPeek(p => ({ ...p, mode: m }))}>{QH_VIEW_LABELS[m]}</button>
              ))}
            </div>
            {peekMode === 'html'
              // No permission in `sandbox` and a no-network policy in the
              // document (qhHtmlSrcdoc): the markup renders, nothing runs.
              ? <iframe className="qh-peek-frame" title={'HTML view of ' + peek.col} sandbox="" srcDoc={qhHtmlSrcdoc(peek.value)} />
              : peekMode === 'image' && peekImage
                ? <div className="qh-peek-img"><img src={peekImage} alt={'Image in ' + peek.col}
                    onLoad={() => setPeek((p) => (p ? { ...p } : p))} /></div>
                : <textarea readOnly value={peekShown} autoFocus onFocus={(e) => e.target.select()} />}
          </div>
        </>
      )}
      {sumInfo && (
        <div className="qh-res-sum" role="status">
          <span>{qhCount(sumInfo.n, 'cell')}</span>
          {sumInfo.agg.count > 0 && <span>Distinct {sumInfo.agg.distinct.toLocaleString()}</span>}
          {sumInfo.agg.numeric === 0 && sumInfo.agg.tmin != null && (
            <span className="qh-res-sum-text">Min {resShort(sumInfo.agg.tmin)} · Max {resShort(sumInfo.agg.tmax)}</span>
          )}
          {sumInfo.agg.numeric > 0 && (
            <span>Sum {resNum(sumInfo.agg.sum)} · Avg {resNum(sumInfo.agg.avg)} · Min {resNum(sumInfo.agg.min)} · Max {resNum(sumInfo.agg.max)}</span>
          )}
        </div>
      )}
      <div className="qh-pager">
        <div className="qh-pager-left">
          <span className="qh-pager-rows">{from.toLocaleString()}–{to.toLocaleString()} of {total.toLocaleString()}</span>
          {(sel.size > 0 || colSel.size > 0)
            ? <span className="qh-pager-sel">· {colSel.size ? colSel.size + ' column' + (colSel.size > 1 ? 's' : '') + ' (all rows)' : qhCount(sel.size, 'cell')} selected — ⌘/Ctrl+C to copy</span>
            : <span className="qh-pager-sel">· drag a column edge to resize · double-click a cell for the full value</span>}
        </div>
        <div className="qh-pager-right">
          <label className="qh-pager-size">
            Rows/page
            <select value={pageSize} onChange={(e) => { setPageSize(Number(e.target.value)); setPage(0); }}>
              {QH_PAGE_SIZES.map(s => <option key={s} value={s}>{s}</option>)}
            </select>
          </label>
          <div className="qh-pager-nav">
            <button disabled={safePage <= 0} onClick={() => setPage(0)} title="First page" aria-label="First page"><svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M18 6l-6 6 6 6M11 6l-6 6 6 6"/></svg></button>
            <button disabled={safePage <= 0} onClick={() => setPage(p => Math.max(0, p - 1))} title="Previous page" aria-label="Previous page"><svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M15 6l-6 6 6 6"/></svg></button>
            <span className="qh-pager-page">Page {(safePage + 1).toLocaleString()} / {totalPages.toLocaleString()}</span>
            <button disabled={safePage >= totalPages - 1} onClick={() => setPage(p => Math.min(totalPages - 1, p + 1))} title="Next page" aria-label="Next page"><svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M9 6l6 6-6 6"/></svg></button>
            <button disabled={safePage >= totalPages - 1} onClick={() => setPage(totalPages - 1)} title="Last page" aria-label="Last page"><svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M6 6l6 6-6 6M13 6l6 6-6 6"/></svg></button>
          </div>
        </div>
      </div>
    </div>
  );
}

// The step list sits under the first line and above the rest (2026-10-24). It
// renders nothing when the server sends no timeline or an empty one. Each row
// has the same columns as a Messages line: the clock, a dot, the step and
// what happened (2026-10-31). With `rows` and `head` (2026-12-07) it is the
// one list of the Messages tab: the head names the day and the request, and
// each row carries its detail.
// 2026-12-18: the wait since the step before and the total in the head are
// gone. A finished run that the server timed on the database ends with one
// small "Query execution time" row (HH:mm:ss.fff). `dbLines` (the database's
// own messages) and `dbError` (the database error, admins only) follow it.
function StepsList({ timeline, rows: given, head, dbLines, dbError }) {
  const rows = given || qhTimelineRows(timeline);
  if (!rows.length) return null;
  const fin = rows.find(r => r.step === 'finished' && r.execMs != null);
  const exec = fin ? qhExecTime(fin.execMs) : '';
  const lines = Array.isArray(dbLines) ? dbLines.filter(Boolean) : [];
  return <div className="qh-steps" role="list" aria-label="Steps">
    <div className="qh-steps-head">
      <span className="qh-steps-title">{head || 'Steps'}</span>
    </div>
    {rows.map(r => (
      <div key={r.key} role="listitem" data-step={r.step}
        className={'qh-step' + (r.strong ? ' is-last' : '') + (r.tone ? ' tone-' + r.tone : '')}>
        <time className="qh-step-time" dateTime={r.at || undefined} title={r.clock && r.clock !== r.time ? r.time + (r.ago ? ' (' + r.ago + ')' : '') : r.ago}>{r.clock || r.time}</time>
        <span className="qh-step-rail" aria-hidden="true"><span className="qh-step-dot" /></span>
        <span className="qh-step-word">{r.label}</span>
        <span className="qh-step-what">
          {r.outcome && <span className={'qh-step-outcome' + (r.tone ? ' tone-' + r.tone : '')}>{r.outcome}</span>}
          {r.outcome && r.by && ' '}
          {r.by && <span className="qh-step-by">by {r.by}</span>}
          {r.detail && (r.outcome || r.by) && ' '}
          {r.detail && <span className="qh-step-detail">{(r.outcome || r.by ? '· ' : '') + r.detail}</span>}
        </span>
      </div>
    ))}
    {lines.length > 0 && <div className="qh-step-db" role="listitem">
      <div className="qh-step-db-head">Messages from the database</div>
      <pre className="qh-step-db-text">{lines.join('\n')}</pre>
    </div>}
    {dbError && <div className="qh-step-db is-err" role="listitem">
      <div className="qh-step-db-head">Error from the database</div>
      <pre className="qh-step-db-text">{String(dbError)}</pre>
    </div>}
    {exec && <div className="qh-step-exec" role="listitem">
      <span className="qh-step-exec-label">Query execution time</span>
      <span className="qh-step-exec-value" title="From the first statement sent to the database to the last one returned">{exec}</span>
    </div>}
  </div>;
}
function MessagesView({ messages, timeline, reqId, classification, rowCount, dbError }) {
  const hasSteps = qhTimelineRows(timeline).length > 0;
  if (!messages.length && !hasSteps) return <div className="qh-empty"><div>No messages.</div></div>;
  const line = (m, i) => (
    <div key={i} className={'qh-msg msg-' + m.kind}>
      <span className="qh-msg-time">{m.time}</span>
      <span className="qh-msg-text">{m.text}</span>
    </div>
  );
  const split = qhMessagesSplit(messages);
  if (hasSteps && split.tagged) {
    // One list (2026-12-07): the steps carry what the tagged lines said, and
    // only the lines that the steps do not show stay below them.
    const rows = qhStepRows(timeline, split.details, rowCount);
    return <div className="qh-msgs">
      <StepsList rows={rows} head={qhStepsHead(rows, reqId, classification)} dbLines={split.db} dbError={dbError} />
      {split.rest.length > 0 && <div className="qh-msgs-sub">Messages</div>}
      {split.rest.map((m, i) => line(m, i))}
    </div>;
  }
  return <div className="qh-msgs">
    {messages.slice(0, 1).map((m, i) => line(m, i))}
    <StepsList timeline={timeline} />
    {messages.slice(1).map((m, i) => line(m, i + 1))}
  </div>;
}

// The findings list of the open tab (2026-11-11, Devart H3): the pre-flight
// blockers and the code analysis findings (qhProblems), one row each, with the
// rule code and the line and column. A click on a row selects that text in
// the editor. A blocker that names no place in the text has no line.
const QH_PROBLEM_LEVEL = { error: 'Error', warn: 'Warning', info: 'Hint' };
function ProblemsView({ problems, onPick, lintOn }) {
  const off = lintOn === false
    ? <div className="qh-probs-off">Code analysis is off. Turn it on with the Code analysis button in the tab bar.</div> : null;
  if (!problems.length) return <div className="qh-empty"><div>No problems in this tab.</div>{off}</div>;
  return (
    <div className="qh-probs">
      <table className="qh-probs-t">
        <thead><tr><th>Level</th><th>Code</th><th>Description</th><th>Line</th><th>Col</th></tr></thead>
        <tbody>
          {problems.map((p, i) => {
            const go = p.start != null && onPick ? () => onPick(p) : null;
            return (
              <tr key={i} className={'lv-' + p.level + (go ? ' is-go' : '')} onClick={go || undefined}
                tabIndex={go ? 0 : undefined} onKeyDown={go ? (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); go(); } } : undefined}
                title={go ? 'Select this text in the editor' : undefined}>
                <td className="qh-probs-lv"><span className={'qh-probs-dot lv-' + p.level} aria-hidden="true" />{QH_PROBLEM_LEVEL[p.level] || p.level}</td>
                <td className="qh-probs-code">{p.code}</td>
                <td className="qh-probs-text"><b>{p.title}</b>{p.text ? ' — ' + p.text : ''}</td>
                <td className="qh-probs-num">{p.line == null ? '' : p.line}</td>
                <td className="qh-probs-num">{p.col == null ? '' : p.col}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
      {off}
    </div>
  );
}

// The per-run audit trail of ONE query (submitted → approved → ran), shown in
// the results panel. Named for the run, not for "audit": the admin panel's
// Audit trail screen also declares a top-level `AuditView`, and a Babel script's
// top-level function is a global — so the file that loads last won and this tab
// rendered the ADMIN screen, which throws on the `st` prop it never gets.
function RunAuditView({ audit }) {
  if (!audit.length) return <div className="qh-empty"><div>Audit entries appear after you submit a query.</div></div>;
  return <div className="qh-audit">
    {audit.map((a, i) => (
      <div key={i} className="qh-audit-row">
        <span className="qh-audit-time">{a.time}</span>
        <span className="qh-audit-actor">{a.actor}</span>
        <span className="qh-audit-event">{a.event}</span>
      </div>
    ))}
  </div>;
}

const DBIcons = {
  layers: () => <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><path d="M12 2 2 7l10 5 10-5-10-5zM2 17l10 5 10-5M2 12l10 5 10-5"/></svg>,
  tree: () => <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><rect x="3" y="4" width="18" height="5" rx="1.5"/><rect x="3" y="15" width="18" height="5" rx="1.5"/><path d="M7 9v4M7 13h6v2"/></svg>,
  star: () => <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinejoin="round"><path d="M12 3l2.6 5.3 5.9.9-4.3 4.1 1 5.8L12 16.9 6.8 19.2l1-5.8L3.5 9.2l5.9-.9z"/></svg>,
  clock: () => <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round"><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/></svg>,
  caret: () => <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round"><path d="M9 6l6 6-6 6"/></svg>,
  db: () => <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7"><ellipse cx="12" cy="6" rx="7" ry="3"/><path d="M5 6v6c0 1.7 3.1 3 7 3s7-1.3 7-3V6M5 12v6c0 1.7 3.1 3 7 3s7-1.3 7-3v-6"/></svg>,
  play: () => <svg width="32" height="32" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinejoin="round"><path d="M8 5v14l11-7z"/></svg>,
  braces: () => <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><path d="M8 4H7a2 2 0 00-2 2v4l-2 2 2 2v4a2 2 0 002 2h1M16 4h1a2 2 0 012 2v4l2 2-2 2v4a2 2 0 01-2 2h-1"/></svg>,
  calendar: () => <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><rect x="3" y="4" width="18" height="17" rx="2"/><path d="M3 9h18M8 2v4M16 2v4"/></svg>,
};

// Result grid layout helpers (pure). A numeric column aligns right by its
// reported type. An unknown type falls back to the value check.
const QH_NUM_TYPE = /^(u?int\d*|float\d*|numeric|decimal|number|double|real|smallint|mediumint|bigint|integer|tinyint|money|smallmoney|serial|smallserial|bigserial)\b/i;
function qhColumnKind(type) {
  let t = String(type == null ? '' : type).trim();
  for (let m = /^(nullable|lowcardinality)\((.*)\)$/i.exec(t); m; m = /^(nullable|lowcardinality)\((.*)\)$/i.exec(t)) t = m[2].trim();
  if (!t || t.charAt(0) === '_' || t.indexOf('[') >= 0 || /^array\(/i.test(t)) return 'other';
  return QH_NUM_TYPE.test(t) ? 'number' : 'other';
}
function qhIsNumCell(type, value) {
  return qhColumnKind(type) === 'number' || typeof value === 'number';
}
const QH_COL_MIN = 48;
const QH_COL_MAX = 1200;
const QH_COL_STEP = 16;
function qhClampColW(w) { return Math.max(QH_COL_MIN, Math.min(QH_COL_MAX, Math.round(w))); }
// Width that fits the header and the given cell texts. Monospace estimate.
function qhFitColWidth(name, texts) {
  let n = String(name).length + 3;
  for (const t of texts) { const l = String(t == null ? '' : t).length; if (l > n) n = l; }
  return Math.max(56, Math.min(600, Math.round(n * 7.6) + 28));
}
// New width for a key on the resize edge, or null when the key is not ours.
function qhGripKeyWidth(key, width, startWidth) {
  if (key === 'ArrowLeft') return qhClampColW(width - QH_COL_STEP);
  if (key === 'ArrowRight') return qhClampColW(width + QH_COL_STEP);
  if (key === 'Escape' && startWidth != null) return qhClampColW(startWidth);
  return null;
}

Object.assign(window, { PlanView, PlanGraph, QH_HOVER_TIP_MS, qhInstallHoverTips,qhCommentTitle, qhResultColTitle, qhTreeKeyTarget, qhMenuPoint, qhTreeRovingFix, qhReqSentState,qhReqFailState, qhColumnKind, qhIsNumCell, qhFitColWidth, qhGripKeyWidth, qhClampColW, Sidebar, qhTreeTableId, SnippetsPanel, qhSnippetGroups, QH_SNIP_ENGINES, MessagesView, ProblemsView, QH_PROBLEM_LEVEL, StepsList, ResultsPanel, ResultsView, PendingCard, EndedCard, TierBadge, StatusPill, DBIcons, RequestAccessModal, RequestAutoApproveModal, OriginBadge, RanOnBadge, qhRanOnLine, qhSchedRunOnLine, qhReplicaHealth, qhLagText, qhConnIdentity, QH_REQ_REASON_MIN });
