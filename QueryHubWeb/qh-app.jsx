// QueryHub — main app: top bar, submit→approval simulation, theme, tweaks.

const { useState, useEffect, useRef, useCallback } = React;

// Keyboard-shortcut labels (mac-aware) surfaced as hover tooltips on action buttons.
const QH_MAC = typeof navigator !== 'undefined' && /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent);
const QH_KBD = { run: QH_MAC ? '⌘ ↵  ·  F5' : 'Ctrl ↵  ·  F5', newq: QH_MAC ? '⌘ ⌥ N' : 'Ctrl Alt N', wrap: QH_MAC ? '⌥ Z' : 'Alt Z', fmt: QH_MAC ? '⇧ ⌥ F' : 'Shift Alt F',
  stmt: QH_MAC ? '⌥ ← / →' : 'Alt ← / →', split: QH_MAC ? '⌘ \\' : 'Ctrl \\' };
window.QH_KBD = QH_KBD;

// Said when a selection exists but holds no statement. Worth a constant: it
// is shown from two paths (Run and F8) and must read identically from both.
const QH_ONLY_COMMENTS = 'Nothing to run — the selection is only comments.';

function nowTime() {
  const d = new Date();
  const p = (n, l = 2) => String(n).padStart(l, '0');
  return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate()) + ' ' +
    p(d.getHours()) + ':' + p(d.getMinutes()) + ':' + p(d.getSeconds()) + '.' + p(d.getMilliseconds(), 3);
}

// One random key per editor tab, in memory only. A reload or another device
// gets new keys, so it gets new sessions, as a desktop client does when it
// connects again. Not saved with the workspace: a copied tab must not share
// the session of the tab it came from.
const QH_SESSION_KEYS = new Map();
function qhSessionKey(tabId) {
  let k = QH_SESSION_KEYS.get(tabId);
  if (!k) {
    k = (window.crypto && window.crypto.randomUUID) ? window.crypto.randomUUID()
      : Math.random().toString(36).slice(2) + Date.now().toString(36) + Math.random().toString(36).slice(2);
    QH_SESSION_KEYS.set(tabId, k);
  }
  return k;
}

let TAB_SEQ = 3;
function freshTab(over) {
  return { id: 't' + (TAB_SEQ++), name: 'Untitled query', sql: '', conn: 'prod-replica', db: 'users_ro',
    dirty: false, result: null, status: null, runMs: null, messages: [], audit: [], touchedAt: Date.now(), ...over };
}
function welcomeTab() {
  return { id: 'welcome', kind: 'welcome', name: 'Welcome', sql: '', conn: 'prod-replica', db: 'users_ro',
    dirty: false, result: null, status: null, runMs: null, messages: [], audit: [], touchedAt: Date.now() };
}
function whatsNewTab() {
  return { id: 'whatsnew', kind: 'whatsnew', name: "What's new", sql: '', conn: 'prod-replica', db: 'users_ro',
    dirty: false, result: null, status: null, runMs: null, messages: [], audit: [], touchedAt: Date.now() };
}
// One tab per batch or fleet run (M12c, 2026-11-13). It has no editor: it shows
// the state of each item (FleetRunPage). The id holds the bundle id, so a second
// open of the same bundle selects the tab that is already open.
function bundleTab(bundleId, name) {
  const id = String(bundleId);
  return { id: 'bundle-' + id, kind: 'bundle', bundleId: id, name: name || qhBundleTitle(null, id), sql: '', conn: null, db: null,
    dirty: false, result: null, status: null, runMs: null, messages: [], audit: [], touchedAt: Date.now() };
}
// Roles and grants of one database (2026-12-10, row 9.8). A super-admin opens
// it from the tree. It has no editor: RolesGrantsPage reads the roles and
// builds GRANT or REVOKE SQL for a new query tab. One tab per database: a
// second open selects it.
function rolesTab(connId, dbId) {
  return { id: 'roles-' + connId + '/' + dbId, kind: 'roles', name: 'Roles and grants · ' + dbId, sql: '', conn: connId, db: dbId,
    dirty: false, result: null, status: null, runMs: null, messages: [], audit: [], touchedAt: Date.now() };
}

// One tab per database for its reports (row 9.6). It has no editor: it shows
// DbReports. The id holds the connection and the database, so a second open
// of the same database selects the tab that is already open.
function reportsTab(conn, db, label) {
  return { id: 'reports:' + conn + ':' + db, kind: 'reports', name: (label || db) + ' · Reports', sql: '', conn, db,
    dirty: false, result: null, status: null, runMs: null, messages: [], audit: [], touchedAt: Date.now() };
}

// ----- Workspace persistence (resume where you left off) -----
// Open tabs are saved locally; the backend mirrors this per-user and a
// retention job purges tabs/sessions untouched for 30 days (see handoff).
const QH_WS_KEY = 'qh.workspace.v1';
const QH_WS_TTL = 30 * 24 * 3600 * 1000;
function qhLoadWorkspace() {
  try {
    const w = JSON.parse(localStorage.getItem(QH_WS_KEY) || 'null');
    if (!w || !Array.isArray(w.tabs)) return null;
    const now = Date.now();
    const fresh = w.tabs.filter(t => !t.touchedAt || (now - t.touchedAt) < QH_WS_TTL);
    if (!fresh.length) return null;
    let maxN = 0;
    // qhWsHydrate (qh-data.jsx) also builds the tabs that the merge takes from
    // another browser tab, so both paths give a tab the same defaults.
    const tabs = fresh.map(t => { const n = qhTabSeqOf(t.id); if (n > maxN) maxN = n; return qhWsHydrate(t, now); });
    TAB_SEQ = Math.max(TAB_SEQ, maxN + 1);
    return { tabs, activeId: fresh.some(t => t.id === w.activeId) ? w.activeId : tabs[0].id };
  } catch (e) { return null; }
}

// Saved queries library — mirrored to the backend per-user; falls back to local seed.
const QH_SAVED_KEY = 'qh.saved.v1';
function qhLoadSaved() {
  try { const s = JSON.parse(localStorage.getItem(QH_SAVED_KEY) || 'null'); if (Array.isArray(s)) return s; } catch (e) {}
  return [];
}

// Named sessions — a whole workspace (all open tabs) saved under one name, server or local.
const QH_SESSIONS_KEY = 'qh.sessions.v1';
function qhLoadSessions() {
  try { const s = JSON.parse(localStorage.getItem(QH_SESSIONS_KEY) || 'null'); if (Array.isArray(s)) return s; } catch (e) {}
  return [];
}

// Scheduled queries (client-persisted); a real backend runs them on a cron.
const QH_SCHEDULED_KEY = 'qh.scheduled.v1';
function qhLoadScheduled() {
  try { const s = JSON.parse(localStorage.getItem(QH_SCHEDULED_KEY) || 'null'); if (Array.isArray(s)) return s; } catch (e) {}
  return [];
}
// Reopen-closed stack, persisted so it survives a reload.
const QH_CLOSED_KEY = 'qh.closed.v1';
function qhLoadClosed() {
  try { const s = JSON.parse(localStorage.getItem(QH_CLOSED_KEY) || 'null'); if (Array.isArray(s)) return s; } catch (e) {}
  return [];
}

const TWEAK_DEFAULTS = /*EDITMODE-BEGIN*/{
  "theme": "system",
  "brand": "warm",
  "editorFont": 14,
  "sidebarSide": "left",
  "hideSidebar": false,
  "noSlack": false
}/*EDITMODE-END*/;

const QH_SESSION_KEY = 'qh.session.v1';
// Last changelog build the user has seen (its sha) — drives the "new" dot on
// the avatar / profile menu. Compared against QH_BUILD.sha (current deploy).
const QH_NEWS_KEY = 'qh.news.v1';
// Connection organizer (favorites / folders). Since the Databases view it files
// individual DATABASES, not just servers — which server exists is common
// knowledge to anyone with a grant, but which databases a person works in is
// theirs. Cleared on sign-out (SEC-12); see the note there.
const QH_CONNORG_KEY = 'qh.connorg.v1';
function qhLatestNewsSha() { return (typeof window !== 'undefined' && window.QH_BUILD && window.QH_BUILD.sha) || ''; }

// Ask the server for the authoritative tier of what's in the editor.
//
// The browser's qhClassify is a keyword guess; the server runs the real
// query_safety analysis for this target's engine, resolves the user's grant on
// this database, and checks the auto-approve windows. Those three inputs are
// exactly what decides Run-vs-Submit, so the UI has to render the server's
// answer, not its own.
//
// Debounced so it fires when typing settles rather than per keystroke, and
// stale responses are discarded by comparing the request key on arrival.
// Returns null until the first answer for the current (sql, conn, db) —
// callers fall back to the local hint until then.
const QH_CLASSIFY_DEBOUNCE_MS = 400;

// Reasons the user has typed before. The friction people complain about in an
// approval field is retyping the same sentence, so the last few are kept and
// offered as one-click chips — but never PREFILLED: a justification that
// arrives pre-answered gets sent unread, which is the exact failure the field
// exists to prevent. User data (a reason names incidents and tickets), so it
// is cleared on sign-out with the rest.
const QH_REASON_KEY = 'qh.reason.v1';
const QH_REASON_MAX = 5;
// The results panel height survives a reload (qh.resheight.v1). It is a
// chrome preference like qh.sidewidth.v1, so sign-out does not clear it.
// A stored value counts only when it is a whole number in 80..1600. It is
// then capped so the editor keeps room in a window shorter than before.
const QH_RES_H_DEFAULT = 280;
function qhLoadResHeight(raw, innerHeight) {
  const s = raw == null ? '' : String(raw).trim();
  if (!/^\d+$/.test(s)) return QH_RES_H_DEFAULT;
  const n = parseInt(s, 10);
  if (n < 80 || n > 1600) return QH_RES_H_DEFAULT;
  const cap = Math.max(160, (Number(innerHeight) || 0) - 320);
  return Math.min(n, cap);
}

// One key press on the results grip. ArrowUp makes the results 24px taller,
// ArrowDown 24px shorter, Home resets them. Returns null for any other key.
function qhResHeightKey(h, key, maxH) {
  let next = null;
  if (key === 'ArrowUp') next = h + 24;
  else if (key === 'ArrowDown') next = h - 24;
  else if (key === 'Home') next = QH_RES_H_DEFAULT;
  if (next == null) return null;
  return Math.max(80, Math.min(Math.max(80, maxH), next));
}

// One key press on the sidebar separator. The arrows move the separator 16px
// in their own direction, so with the sidebar on the right ArrowLeft makes it
// wider. Home resets the width. Returns null for any other key.
function qhSideWidthKey(w, key, side) {
  let next = null;
  if (key === 'ArrowLeft' || key === 'ArrowRight') {
    const toRight = key === 'ArrowRight';
    const grow = side === 'right' ? !toRight : toRight;
    next = w + (grow ? 16 : -16);
  } else if (key === 'Home') next = 264;
  if (next == null) return null;
  return Math.max(224, Math.min(560, next));
}

function qhLoadReasons() {
  try { const a = JSON.parse(localStorage.getItem(QH_REASON_KEY)); return Array.isArray(a) ? a.filter(x => typeof x === 'string' && x.trim()).slice(0, QH_REASON_MAX) : []; }
  catch (e) { return []; }
}
function qhSaveReason(list, text) {
  const t = String(text || '').trim();
  if (!t) return list;
  const next = [t, ...list.filter(x => x !== t)].slice(0, QH_REASON_MAX);
  try { localStorage.setItem(QH_REASON_KEY, JSON.stringify(next)); } catch (e) {}
  return next;
}

function useServerClassify(sql, connId, dbId, again, unmasked) {
  const [verdict, setVerdict] = React.useState(null);
  const keyRef = React.useRef('');
  const key = connId + '|' + dbId + '|' + sql;

  React.useEffect(() => {
    const api = window.qhApi;
    const trimmed = (sql || '').trim();
    // No API (offline prototype), nothing typed, or no target picked: there is
    // nothing authoritative to ask for.
    if (!api || !api.classify || !trimmed || !connId || !dbId) {
      setVerdict(null);
      keyRef.current = '';
      return undefined;
    }
    keyRef.current = key;
    let live = true;   // the same text can be asked again with another mask choice
    const timer = setTimeout(() => {
      api.classify({ connectionId: connId, databaseId: dbId, sql: trimmed, ...(unmasked ? { unmasked: true } : null) })
        .then(r => { if (live && keyRef.current === key) setVerdict(r ? { ...r, forKey: key } : r); })
        // A failed classify must not break typing or block submission — the
        // local hint stays in charge and the server still has the final say at
        // submit time.
        .catch(() => { if (live && keyRef.current === key) setVerdict(null); });
    }, QH_CLASSIFY_DEBOUNCE_MS);
    return () => { live = false; clearTimeout(timer); };
    // `again` asks once more for the same text: an emergency session opened or
    // closed, and the answer to "does it wait?" is another one. So does the mask
    // choice of a person who must ask for unmasked data.
  }, [key, again, unmasked]);

  // The verdict can be for an older text until the new answer lands. The tier
  // chip may show it meanwhile. `forKey` says which text it judged, so the
  // blocker line never marks text the server has not seen.
  return verdict;
}

// The live half of the `SELECT *` expansion: the columns the target reports
// for one relation name (GET /connections/{c}/databases/{d}/columns). `peek`
// answers from the cache without waiting — columns, null for "no such
// relation" (asked again after a minute, in case it was just created), or
// undefined for "not asked yet"; `fetch` asks once and shares the answer.
const QH_LIVE_COLS_RETRY_MS = 60 * 1000;
function qhLiveColumnLookup(cache, connId, dbId) {
  const keyOf = (name) => connId + '/' + dbId + '|' + name;
  const fresh = (e) => e && !e.p && (e.cols || Date.now() - e.at < QH_LIVE_COLS_RETRY_MS);
  return {
    peek: (name) => { const e = cache.get(keyOf(name)); return fresh(e) ? e.cols : undefined; },
    fetch: (name) => {
      const k = keyOf(name), e = cache.get(k);
      if (e && e.p) return e.p;
      if (fresh(e)) return Promise.resolve(e.cols);
      const p = qhApi.tableColumns(connId, dbId, name)
        .then(r => ((r && r.columns) || []).map(c => c.name))
        .catch(() => null)
        .then(cols => {
          const got = cols && cols.length ? cols : null;
          cache.set(k, { cols: got, at: Date.now() });
          return got;
        });
      cache.set(k, { p });
      return p;
    },
  };
}

// The catalog check (the effect after loadSchema in App): every five minutes
// while the page is visible, the stamp of the database in use. Only a changed
// signature reloads. The snapshot time moves every hour on its own.
const QH_SCHEMA_CHECK_MS = 5 * 60 * 1000;
function qhStampChanged(held, now) {
  return !!(held && now && held.sig && now.sig && held.sig !== now.sig);
}
// Databases this browser hides from the tree (qh.dbhide.v1): "conn/db" keys,
// the same keys as the schema cache.
const QH_DBHIDE_KEY = 'qh.dbhide.v1';
function qhDbHideLoad() {
  try {
    const v = JSON.parse(localStorage.getItem(QH_DBHIDE_KEY));
    return Array.isArray(v) ? v.filter(k => typeof k === 'string' && k.indexOf('/') > 0) : [];
  } catch (e) { return []; }
}

// The per-user keys of this browser: cached user data and UI state that holds
// user data. Sign-out clears them. A sign-in by another person clears them too
// (qhWsOwnerPlan). Deliberately NOT here: qh.treeview.v1 and qh.sidewidth.v1.
// They are chrome preferences, not user data. QH_WS_OWNER_KEY stays too: a
// stale page of the person who signed out can still write its tabs, and the
// owner then tells the next person to drop them. It is a function, so it reads
// the names when it runs.
function qhUserLocalKeys() {
  return [QH_WS_KEY, QH_SAVED_KEY, QH_SESSIONS_KEY, QH_SCHEDULED_KEY,
    QH_CLOSED_KEY, QH_SESSION_KEY, QH_NEWS_KEY, QH_CONNORG_KEY, QH_REASON_KEY,
    QH_DBHIDE_KEY];
}

function App() {
  const [t, setTweak] = useTweaks(TWEAK_DEFAULTS);
  // Every `title` in the app, sign-in and dialogs included, shows as the app's
  // own dark label after QH_HOVER_TIP_MS (qh-panels.jsx, 2026-12-02).
  React.useEffect(() => qhInstallHoverTips(document), []);

  // Auth is real: the session lives in an httpOnly cookie and the user is
  // loaded from /api/me at boot (effect below). Nothing is persisted in JS.
  const [user, setUser] = useState(null);
  const [authChecked, setAuthChecked] = useState(false);
  const isSuper = !!(user && user.role === 'super');   // UI hint only; the server enforces access
  const signIn = (u) => { wsClaim(u); setUser(u); };   // legacy prop; real sign-in is a redirect
  const signOut = () => {
    // The server revokes the session and deletes the httpOnly cookies. Wait for it. If the request does not
    // arrive, the session stays valid and a reload signs the user back in, so the screen must not say
    // "signed out". A 401 means the session is already gone: that is a sign-out too.
    const forget = () => {
      // Storage isolation (SEC-12): the per-user cache/UI-state keys are
      // browser-global, so on a shared machine the next person would see the
      // previous user's saved queries, sessions, scheduled list and open tabs.
      // Clear them on sign-out. qhUserLocalKeys names them.
      try {
        qhUserLocalKeys().forEach((k) => localStorage.removeItem(k));
      } catch (e) { /* private mode / storage disabled — nothing to clear */ }
      // The last server copy of the open tabs holds SQL too. The server copy
      // itself stays: the next sign-in on any device restores it.
      try { localStorage.removeItem(QH_WS_SERVER_KEY); } catch (e) {}
      // The hidden-database list names the previous user's databases. Called
      // from a click, after the render that declared it.
      setHiddenDbs([]);
      // The editor's undo history is the same kind of data — the previous
      // user's SQL — and sign-out does not reload the page.
      qhUndoForget();
      liveCols.current.clear();
      // The server tree is the previous user's too, and sign-out does not reload.
      setConns([]);
      setConnsLoading(true);
      setDevLoading(true);
      setUser(null);
    };
    qhApi.signout().then(forget, (e) => {
      if (e && e.status === 401) { forget(); return; }
      pushToast('Sign-out did not reach the server. You are still signed in. Try again.', 'err');
    });
  };

  const wsInit = useRef();
  // What this browser tab last wrote to or read from qh.workspace.v1: the raw
  // text and the parsed record. It is the base of the three-way merge with
  // what another browser tab wrote (qhMergeWorkspace).
  const wsBaseRef = useRef(null);
  // The tabs of a browser with no stored workspace.
  const wsBlank = () => ({
    tabs: [
      welcomeTab(),
      { id: 't1', name: 'Query 1', sql: '', conn: null, db: null, unpicked: true, autoName: true, dirty: false, result: null, status: null, runMs: null, messages: [], audit: [], touchedAt: Date.now() },
    ], activeId: 'welcome',
  });
  if (!wsInit.current) {
    try {
      const raw = localStorage.getItem(QH_WS_KEY);
      wsBaseRef.current = { raw, rec: qhParseWorkspace(raw) || { activeId: '', tabs: [] } };
    } catch (e) { wsBaseRef.current = { raw: null, rec: { activeId: '', tabs: [] } }; }
    const loaded = qhLoadWorkspace();
    if (loaded) {
      const tabs = loaded.tabs.some(x => x.kind === 'welcome') ? loaded.tabs : [welcomeTab(), ...loaded.tabs];
      wsInit.current = { tabs, activeId: loaded.activeId };
    } else {
      wsInit.current = wsBlank();
    }
  }
  const [tabs, setTabs] = useState(wsInit.current.tabs);
  const [activeId, setActiveId] = useState(wsInit.current.activeId);
  const [dlModal, setDlModal] = useState(null);   // .sql download modal: { id, name }
  const [delAsk, setDelAsk] = useState(null);     // delete confirm: { kind: 'saved' | 'session', id, name, server }
  const [delBusy, setDelBusy] = useState(false);
  const [sideMode, setSideMode] = useState('conns');
  const [resTab, setResTab] = useState('results');
  const [resH, setResH] = useState(() => { try { return qhLoadResHeight(localStorage.getItem('qh.resheight.v1'), window.innerHeight); } catch (e) { return QH_RES_H_DEFAULT; } });
  useEffect(() => { try { localStorage.setItem('qh.resheight.v1', String(resH)); } catch (e) {} }, [resH]);
  const [schedOpen, setSchedOpen] = useState(false);
  const [whyErr, setWhyErr] = useState(false);
  const [reasons, setReasons] = useState(qhLoadReasons);
  const whyRef = useRef(null);
  const [reqOpen, setReqOpen] = useState(false);
  // Asking to skip review from the web (design 2026-09-22 §3). Slack was the
  // only door; the ask still goes to a DBA — granting stays an admin action.
  const [autoReqOpen, setAutoReqOpen] = useState(false);
  // false, or the key of the tab (id, target, schema, SQL) the modal opened on.
  const [fleetOpen, setFleetOpen] = useState(false);
  const [closePrompt, setClosePrompt] = useState(null);
  const [saveDest, setSaveDest] = useState('server');
  const [savedList, setSavedList] = useState(qhLoadSaved);
  // Editor snippets (2026-11-11, Devart D3 and D4): the person's own and every
  // shared one, from GET /snippets. The editor offers them by key (qhSnippetsFor).
  const [userSnippets, setUserSnippets] = useState([]);
  // The AI assistant (M13): what GET /ai/status says, and whether the panel is
  // open. `enabled: false` hides the button and the panel.
  const [aiStatus, setAiStatus] = useState({ enabled: false });
  const [aiOpen, setAiOpen] = useState(false);
  // "Fix with AI" on a failed run: { n, tabId, sql, error }. The AI panel takes
  // it once and clears it, so a panel that opens again does not send it twice.
  const [aiFix, setAiFix] = useState(null);
  const [canDelShared, setCanDelShared] = useState(false);
  const [sessions, setSessions] = useState(qhLoadSessions);
  const [sessionModal, setSessionModal] = useState(false);
  // Import data (2026-12-10): { c, db } of the open dialog, or null.
  const [importFor, setImportFor] = useState(null);
  const [feedbackOpen, setFeedbackOpen] = useState(false);
  const [pwOpen, setPwOpen] = useState(false);   // voluntary change-password overlay (local accounts)
  const closedStack = useRef(qhLoadClosed());
  const newTabRef = useRef(null);   // ⌘⌥N handler lives in a []-dep effect; keep the latest newTab here
  const stepStmtRef = useRef(null); // same for ⌥/Alt + ←→; null when there is no second statement to step to
  const [scheduled, setScheduled] = useState(qhLoadScheduled);
  const [lastSync, setLastSync] = useState(null);
  const mounted = useRef(false);
  const [toast, setToast] = useState(null);
  const [toastKind, setToastKind] = useState(null);   // 'err' draws the alert icon
  const [view, setView] = useState(() => (typeof location !== 'undefined' && (location.hash || '').indexOf('#admin') === 0) ? 'admin' : 'dev'); // dev | admin (hash-synced)
  // "Viewing as" is gone (CODE 2026-09-23 (j) §1): the panel opens in the
  // caller's real role, read from user.role in AdminPanel.
  const pushToast = (msg, kind) => { setToast(msg); setToastKind(kind || null); setTimeout(() => setToast(null), 4200); };
  const admin = useAdminState(pushToast, view === 'admin',
                              !!(user && (user.role === 'dba' || user.role === 'super')));

  // Deep-link the top-level view: #admin/<section> ↔ admin panel (AdminPanel
  // owns the <section> suffix). Entering the developer view clears the hash.
  // window.history — `history` is a state var in this component (would shadow).
  useEffect(() => {
    const onHash = () => setView((location.hash || '').indexOf('#admin') === 0 ? 'admin' : 'dev');
    window.addEventListener('hashchange', onHash);
    return () => window.removeEventListener('hashchange', onHash);
  }, []);
  // Crossing between the editor and the admin panel is a move, so it gets a
  // history entry in BOTH directions — this only cleared the hash on the way
  // out, with replaceState, so neither crossing was a Back target and Back
  // from anywhere inside the app left it for the sign-in page.
  //
  // Entering pushes a bare '#admin'; AdminPanel's own effect immediately
  // REPLACES it with '#admin/<section>', so the crossing costs exactly one
  // entry rather than two. pushState/replaceState do not fire `hashchange`,
  // so neither write re-enters the listener above.
  const viewFirst = useRef(true);
  useEffect(() => {
    const inAdmin = (location.hash || '').indexOf('#admin') === 0;
    if (view === 'admin' && !inAdmin) {
      window.history.pushState(null, '', '#admin');
    } else if (view === 'dev' && inAdmin) {
      const url = location.pathname + location.search;
      // First pass is a deep link this session cannot honour, not a move.
      if (viewFirst.current) window.history.replaceState(null, '', url);
      else window.history.pushState(null, '', url);
    }
    viewFirst.current = false;
  }, [view]);

  // Real developer data (loaded from the API once signed in; empty until then).
  const [conns, setConns] = useState([]);
  // True until the first /connections answer (or failure) arrives. The list is
  // empty during that time, and an empty list reads as "you have no servers", so
  // the sidebar shows a skeleton instead of the empty tree.
  const [connsLoading, setConnsLoading] = useState(true);
  // True until the first load of history, saved queries, sessions and scheduled
  // runs has settled. The Home cards read their lists as empty during that time
  // and showed "0", which reads as "you have no history".
  const [devLoading, setDevLoading] = useState(true);
  const [devLoadError, setDevLoadError] = useState(false);
  const [history, setHistory] = useState([]);
  const [schemaCache, setSchemaCache] = useState({});
  const schemaReq = useRef({});
  // Columns read live for relations the catalog does not list (see
  // qhLiveColumnLookup). Per session; sign-out clears it with the rest.
  const liveCols = useRef(new Map());
  // A successful fetch used to be permanent: the cache had no TTL and was
  // only ever reset by a failure, so a tab left open all day kept serving the
  // schema as it looked at load — new tables never appeared, and an admin's
  // "refresh schema" changed nothing on screen. Re-fetch when the entry is
  // older than this, and let callers force it.
  const SCHEMA_TTL_MS = 5 * 60 * 1000;
  const loadSchema = useCallback((connId, dbId, force) => {
    if (!connId || !dbId) return;
    const key = connId + '/' + dbId;
    const at = schemaReq.current[key];
    if (!force && at && (at === true || Date.now() - at < SCHEMA_TTL_MS)) return;
    schemaReq.current[key] = true;
    // The tree objects load beside the schema (partitions, sequences, triggers,
    // types). A failure or an older server leaves them out: the folders hide.
    const objReq = qhApi.objects ? qhApi.objects(connId, dbId).catch(() => null) : Promise.resolve(null);
    Promise.all([qhApi.schema(connId, dbId), objReq]).then(([r, objs]) => {
      // Key by "schema.table" AND (first one wins) by the bare name. Keying
      // by name alone let two same-named tables in different schemas
      // overwrite each other — one of them silently showed the other's
      // columns. The bare key stays for lookups that have no schema in hand.
      const tables = {};
      const addTbl = (t) => {
        const entry = { schema: t.schema, columns: t.columns || [],
                        indexes: t.indexes || [], approxRows: t.approxRows };
        // The catalog comment (P2.4). The server sends it only when there is one.
        if (t.comment) entry.comment = String(t.comment);
        // A partitioned table (2026-12-10). The children come from `objects`.
        if (t.partitionCount) entry.partitionCount = t.partitionCount;
        if (t.partitionKey) entry.partitionKey = String(t.partitionKey);
        if (t.schema) tables[t.schema + '.' + t.name] = entry;
        if (!tables[t.name]) tables[t.name] = entry;
      };
      (r.tables || []).forEach(addTbl);
      (r.views || []).forEach(addTbl);   // views carry columns now too
      schemaReq.current[key] = Date.now();   // stamp: lets the TTL expire it
      setSchemaCache(prev => ({ ...prev, [key]: {
        tables, views: (r.views || []).map(v => v.name),
        objects: objs || null,
        stamp: { at: r.snapshotAt || null, sig: r.sig || null } } }));
    }).catch(() => { schemaReq.current[key] = false; });
  }, []);

  // Server roles (super-only): lazily loaded when the Roles branch opens,
  // then cached. Mirrors the schema cache; the server enforces super access,
  // so a non-super caller simply gets a 403 and an empty branch.
  const [rolesCache, setRolesCache] = useState({});
  const rolesReq = useRef({});
  const loadRoles = useCallback((connId) => {
    if (!connId || rolesReq.current[connId]) return;
    rolesReq.current[connId] = true;
    qhApi.roles(connId)
      .then(r => setRolesCache(prev => ({ ...prev, [connId]: r.roles || [] })))
      .catch(() => { rolesReq.current[connId] = false; });
  }, []);

  const tab = tabs.find(x => x.id === activeId) || tabs[0];
  const patch = (id, p) => setTabs(ts => ts.map(x => x.id === id ? { ...x, ...p } : x));
  const selectTab = (id) => { setActiveId(id); setTabs(ts => ts.map(x => x.id === id ? { ...x, touchedAt: Date.now() } : x)); };

  // persist workspace (slim) whenever tabs or selection change
  useEffect(() => {
    try { localStorage.setItem(QH_SAVED_KEY, JSON.stringify(savedList)); } catch (e) {}
    if (mounted.current && savedList.some(x => x.dest === 'server')) setLastSync(Date.now());
  }, [savedList]);
  useEffect(() => {
    try { localStorage.setItem(QH_SESSIONS_KEY, JSON.stringify(sessions)); } catch (e) {}
    if (mounted.current && sessions.some(x => x.dest === 'server')) setLastSync(Date.now());
  }, [sessions]);
  useEffect(() => {
    try { localStorage.setItem(QH_SCHEDULED_KEY, JSON.stringify(scheduled)); } catch (e) {}
  }, [scheduled]);
  useEffect(() => { mounted.current = true; }, []);
  // Reopen last closed tab — Ctrl/Cmd + Shift + T
  useEffect(() => {
    const onKey = (e) => {
      // Alt+Z toggles word wrap — the shortcut every editor uses. Read from
      // e.code because on mac ⌥Z reports its composed character, not 'z'. Left
      // alone inside single-line inputs: there ⌥Z is a character someone is
      // typing, and a view switch is not worth swallowing it.
      if (e.altKey && !e.metaKey && !e.ctrlKey && e.code === 'KeyZ'
        && !(e.target && e.target.tagName === 'INPUT')) { e.preventDefault(); setWrap(w => !w); return; }
      // ⌥/Alt + ←→ steps a multi-statement result (CODE brief 2026-08-24). The
      // ref is null unless the result on screen HAS a second statement, so the
      // key is only swallowed when it does something — on Windows Alt+← is the
      // browser's Back, and eating it silently to do nothing is worse than not
      // having the shortcut.
      // The platform split is deliberate: in a text field ⌥← moves the caret one
      // word on mac, which belongs to whoever is writing SQL, so there the
      // binding stands down. Windows and Linux have no editing meaning for it in
      // a textarea, so it works in the editor too — and stops Alt+← navigating
      // away from the app, which is what it did before.
      if (e.altKey && !e.metaKey && !e.ctrlKey && !e.shiftKey
        && (e.code === 'ArrowLeft' || e.code === 'ArrowRight') && stepStmtRef.current) {
        const t = e.target || {};
        const inText = t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.isContentEditable;
        if (!(QH_MAC && inText)) { e.preventDefault(); stepStmtRef.current(e.code === 'ArrowLeft' ? -1 : 1); return; }
      }
      if ((e.metaKey || e.ctrlKey) && e.altKey && (e.code === 'KeyN' || e.key === 'n' || e.key === 'N')) { e.preventDefault(); if (newTabRef.current) newTabRef.current(); return; }
      // Ctrl/Cmd+\ opens or closes the split editor of the open query tab
      // (CodeMirror plan PR-4). Read from e.code: the key types another
      // character on many layouts. Ctrl/Cmd+Shift+\ stays the pair jump of
      // the editor. The ref is null on the textarea engine and on a page tab.
      if ((e.metaKey || e.ctrlKey) && !e.shiftKey && !e.altKey && e.code === 'Backslash' && splitKeyRef.current) {
        e.preventDefault(); splitKeyRef.current(); return;
      }
      if ((e.metaKey || e.ctrlKey) && e.shiftKey && (e.key === 'T' || e.key === 't')) {
        e.preventDefault();
        const snap = closedStack.current.pop();
        if (!snap) { pushToast('No recently closed tabs to reopen.'); return; }
        const f = freshTab({ name: snap.name, sql: snap.sql, conn: snap.conn, db: snap.db, dirty: true,
          autoName: (snap.autoName === true || snap.autoName === false) ? snap.autoName : undefined });
        setTabs(ts => [...ts, f]); setActiveId(f.id);
        try { localStorage.setItem(QH_CLOSED_KEY, JSON.stringify(closedStack.current)); } catch (err) {}
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, []);
  // Two browser tabs share qh.workspace.v1. Before a write, read what is there:
  // when another browser tab wrote since our last write or read, merge with it
  // (qhMergeWorkspace) and write the merged tabs, so neither side loses SQL.
  // This page reads and writes qh.workspace.v1 only while its stored owner is
  // nobody or the person signed in here. A stale page of another person must not
  // write its tabs back after a sign-in by someone else dropped them (wsClaim).
  const wsOwnerRef = useRef('');
  wsOwnerRef.current = qhWsOwnerOf(user);
  const wsMine = () => {
    let owner = null;
    try { owner = localStorage.getItem(QH_WS_OWNER_KEY); } catch (e) { return true; }
    return !owner || owner === wsOwnerRef.current;
  };
  const wsTabsRef = useRef(tabs);
  const wsActiveRef = useRef(activeId);
  wsTabsRef.current = tabs;
  wsActiveRef.current = activeId;
  const wsNewId = () => 't' + (TAB_SEQ++);
  // Tabs taken from the other browser tab keep their ids. Keep freshTab past them.
  const wsBumpSeq = (list) => list.forEach(t => {
    const n = qhTabSeqOf(t.id);
    if (n >= TAB_SEQ) TAB_SEQ = n + 1;
  });
  const wsWrite = (list, active) => {
    const raw = JSON.stringify(qhWorkspaceSlim(list, active));
    localStorage.setItem(QH_WS_KEY, raw);
    wsBaseRef.current = { raw, rec: qhParseWorkspace(raw) };
  };
  // The tabs (the array itself) and the active tab that storage already holds
  // after a merge. The next run of the write effect skips them. A write-back of
  // what the other browser tab just wrote can land after its next keystroke, and
  // the other tab then reads it as a change and drops that keystroke (2026-11-19,
  // headless: 1 of 5 fast-typing runs lost a character).
  const wsStoredRef = useRef(null);
  useEffect(() => {
    const stored = wsStoredRef.current;
    wsStoredRef.current = null;
    if (stored && stored.tabs === tabs && stored.activeId === activeId) return;
    if (!wsMine()) return;
    try {
      let list = tabs, active = activeId;
      const raw = localStorage.getItem(QH_WS_KEY);
      const base = wsBaseRef.current;
      if (base && raw !== base.raw) {
        const theirs = qhParseWorkspace(raw);
        if (theirs) {
          const merged = qhMergeWorkspace(base.rec, { tabs, activeId }, theirs, wsNewId);
          if (merged.changed) {
            wsBumpSeq(merged.tabs);
            list = merged.tabs; active = merged.activeId;
            setTabs(merged.tabs);
            if (merged.activeId !== activeId) setActiveId(merged.activeId);
            wsStoredRef.current = { tabs: merged.tabs, activeId: merged.activeId };
          }
        }
      }
      wsWrite(list, active);
    } catch (e) {}
  }, [tabs, activeId]);
  // Another browser tab wrote qh.workspace.v1: take its changes into this tab now.
  useEffect(() => {
    const onStorage = (e) => {
      if (e.key !== QH_WS_KEY && e.key !== null) return;
      if (!wsMine()) return;
      try {
        const raw = localStorage.getItem(QH_WS_KEY);
        const base = wsBaseRef.current;
        if (!base || raw === base.raw) return;
        const theirs = qhParseWorkspace(raw);
        if (!theirs) return;
        const mineTabs = wsTabsRef.current, mineActive = wsActiveRef.current;
        const merged = qhMergeWorkspace(base.rec, { tabs: mineTabs, activeId: mineActive }, theirs, wsNewId);
        // We have now read their record: it is the new base.
        wsBaseRef.current = { raw, rec: theirs };
        // Write back only when the tab contents differ from theirs. Order and the
        // active tab stay per browser tab, so neither starts a write loop.
        const rows = (list) => list.map(t => t.id + '\u0000' + qhWsTabRow(t)).sort().join('\u0001');
        const same = rows(merged.tabs) === rows(theirs.tabs);
        if (merged.changed) {
          wsBumpSeq(merged.tabs);
          wsTabsRef.current = merged.tabs;
          wsActiveRef.current = merged.activeId;
          setTabs(merged.tabs);
          if (merged.activeId !== mineActive) setActiveId(merged.activeId);
          // Storage already holds these tabs: the write effect does not echo them.
          // When they differ from theirs, the write effect writes the merge.
          if (same) wsStoredRef.current = { tabs: merged.tabs, activeId: merged.activeId };
        } else if (!same) wsWrite(merged.tabs, merged.activeId);
      } catch (err) {}
    };
    window.addEventListener('storage', onStorage);
    return () => window.removeEventListener('storage', onStorage);
  }, []);

  // ----- Open tabs and preferences on the server (2026-11-20) -----
  // One GET at start, after the local workspace is loaded and the person is
  // known. Server tabs enter the editor only there and after a 409. A change
  // goes out 3 s after the last edit (PUT with the version that we read).
  // Nothing from the server is applied on a timer, in the storage listener or
  // while the person types (PR 389: an echo drops keystrokes). The payload is
  // exactly qhWorkspaceSlim, the record that localStorage already holds.
  const wsUserKey = qhWsOwnerOf(user);
  const wsSync = useRef({ state: 'idle', version: 0, base: null, sentKey: null, timer: null, inFlight: false, again: false, conflicts: 0 });
  // A person signs in: bind the local workspace to its owner (QH_WS_OWNER_KEY).
  // Call it right before setUser, in the same batch. The editor then never shows
  // the tabs of another person, and the first GET for the new person sees a
  // blank workspace and takes the server copy. The same person keeps the tabs,
  // so a session expiry loses no unsaved draft. A stored copy with no owner
  // predates this check: it stays, and the first person who signs in owns it.
  const wsClaim = (u) => {
    let plan = 'none';
    try { plan = qhWsClaimStorage(localStorage, qhWsOwnerOf(u), qhUserLocalKeys()); } catch (e) { return; }
    if (plan !== 'drop') return;
    // The page loaded the other person's data at mount. Drop it from memory too.
    const blank = wsBlank();
    wsBaseRef.current = { raw: null, rec: { activeId: '', tabs: [] } };
    wsStoredRef.current = null;
    wsTabsRef.current = blank.tabs;
    wsActiveRef.current = blank.activeId;
    setTabs(blank.tabs);
    setActiveId(blank.activeId);
    setSavedList([]);
    setSessions([]);
    setScheduled([]);
    closedStack.current = [];
    setReasons(qhLoadReasons());
    setHiddenDbs([]);
    qhUndoForget();
    liveCols.current.clear();
  };
  const [wsSyncOn, setWsSyncOn] = useState(false);
  const wsSyncOff = (why) => {
    const s = wsSync.current;
    if (s.timer) clearTimeout(s.timer);
    s.timer = null;
    if (s.state === 'on' && why) console.info('QueryHub: open tabs are not saved on the server on this page (' + why + ').');
    s.state = 'off';
    setWsSyncOn(false);
  };
  // The server copy that we last read or wrote: the merge base of the next 409
  // and of the next page start.
  const wsKeepBase = (version, rec) => {
    const s = wsSync.current;
    s.version = version;
    s.base = rec;
    try { localStorage.setItem(QH_WS_SERVER_KEY, JSON.stringify({ version, data: rec })); } catch (e) {}
  };
  // Server tabs into the editor. Called at start and after a 409 only.
  // mergeOf(prevTabs, activeId) returns { tabs, activeId, changed }. It runs
  // inside the state update, on the newest tabs, so a keystroke that came after
  // the server answer is merged and never thrown away. A tab whose stored fields
  // did not change keeps its object, and the active tab keeps its object while
  // its SQL is the same, so the editor keeps the caret.
  const wsApplyServer = (mergeOf) => {
    setTabs(prev => {
      const active = wsActiveRef.current;
      const merged = mergeOf(prev, active);
      if (!merged || !merged.changed) return prev;
      wsBumpSeq(merged.tabs);
      const next = qhWsKeepLive(prev, merged.tabs, active);
      wsTabsRef.current = next;
      if (merged.activeId !== active) {
        wsActiveRef.current = merged.activeId;
        setActiveId(merged.activeId);
      }
      return next;
    });
  };
  const wsPushRef = useRef(null);
  const wsSchedule = () => {
    const s = wsSync.current;
    if (s.state !== 'on') return;
    if (s.timer) clearTimeout(s.timer);
    s.timer = setTimeout(() => { s.timer = null; if (wsPushRef.current) wsPushRef.current(false); }, QH_WS_SYNC_DEBOUNCE_MS);
  };
  const wsPush = (keepalive) => {
    const s = wsSync.current;
    if (s.state !== 'on') return;
    // Another person signed in on this browser since this page loaded. The
    // session cookie is theirs now: never send these tabs as their copy.
    if (!wsMine()) { wsSyncOff('another person signed in'); return; }
    if (s.timer) { clearTimeout(s.timer); s.timer = null; }
    const list = wsTabsRef.current, active = wsActiveRef.current;
    const key = qhWsSyncKey(list, active);
    if (key === s.sentKey) return;
    const data = qhWorkspaceSlim(list, active);
    // workspacePut masks password literals, so the server holds the masked
    // text. The merge base must be that exact text. An unmasked base would make
    // the next page start read the mask as a change from the server.
    const sentRec = qhParseWorkspace(qhMaskPasswordsIn(data));
    if (keepalive) {
      // The page closes: send the last change and do not wait for the answer.
      qhApi.workspacePut('workspace', data, s.version, { keepalive: true }).catch(() => {});
      return;
    }
    if (s.inFlight) { s.again = true; return; }
    s.inFlight = true;
    s.again = false;
    qhApi.workspacePut('workspace', data, s.version)
      .then(r => {
        s.inFlight = false;
        if (s.state !== 'on') return;
        s.conflicts = 0;
        s.sentKey = key;
        wsKeepBase(Number(r && r.version) || s.version + 1, sentRec);
        setLastSync(Date.now());
        if (s.again || qhWsSyncKey(wsTabsRef.current, wsActiveRef.current) !== key) wsSchedule();
      })
      .catch(e => {
        s.inFlight = false;
        if (s.state !== 'on') return;
        if (qhWsSyncStops(e)) { wsSyncOff('HTTP ' + e.status); return; }
        const c = qhWsConflictOf(e);
        // A network or server error: the next edit tries again.
        if (!c) { if (s.again) wsSchedule(); return; }
        const theirs = qhParseWorkspace(c.data) || { activeId: '', tabs: [] };
        let local = null;
        try { local = wsBaseRef.current && wsBaseRef.current.rec; } catch (err) {}
        const plan = qhWs409Plan({
          sent: sentRec,
          live: { tabs: wsTabsRef.current, activeId: wsActiveRef.current },
          theirs, base: s.base, local,
        });
        if (plan.kind === 'adopt') {
          // Another browser tab of this browser sent the same tabs first. The
          // server holds them: take its version and leave the tabs alone.
          s.conflicts = 0;
          s.sentKey = key;
          wsKeepBase(c.version, theirs);
          setLastSync(Date.now());
          if (s.again || qhWsSyncKey(wsTabsRef.current, wsActiveRef.current) !== key) wsSchedule();
          return;
        }
        if (s.conflicts >= 1) { wsSyncOff('the server copy changed again'); return; }
        s.conflicts += 1;
        wsKeepBase(c.version, theirs);
        s.sentKey = null;
        if (plan.kind === 'retry') { wsPush(false); return; }
        // Another device wrote first. Merge its copy into the newest tabs on the
        // plan's base. The PUT waits for the next render, so it sends the merge.
        wsApplyServer((prev, prevActive) => qhMergeWorkspace(plan.base, { tabs: prev, activeId: prevActive }, theirs, wsNewId));
        wsSchedule();
      });
  };
  wsPushRef.current = wsPush;
  useEffect(() => {
    if (!wsUserKey || !qhApi.workspaceGet) return undefined;
    let alive = true;
    const s = wsSync.current;
    let stored = null;
    try { stored = qhWsServerBase(localStorage.getItem(QH_WS_SERVER_KEY)); } catch (e) {}
    qhApi.workspaceGet('workspace')
      .then(r => {
        if (!alive) return;
        const plan = qhWsSyncStart({ tabs: wsTabsRef.current, activeId: wsActiveRef.current }, r, stored && stored.rec, wsNewId);
        if (plan.action === 'off') { s.state = 'off'; return; }
        s.state = 'on';
        s.conflicts = 0;
        s.version = plan.version;
        // 'push' keeps base null: a 409 before the first PUT then merges on the
        // tabs that agree with the local record (qhWs409Plan), not on nothing.
        s.base = null;
        s.sentKey = null;
        if (plan.action === 'take') {
          const now = Date.now();
          let list = plan.rec.tabs.map(x => qhWsHydrate(x, now));
          if (!list.some(x => x.kind === 'welcome')) list = [welcomeTab(), ...list];
          const active = list.some(x => x.id === plan.rec.activeId) ? plan.rec.activeId : list[0].id;
          // "Blank" is decided on the newest tabs. When the person typed while the
          // GET was out, merge instead (no base: a tab that differs gets a copy).
          wsApplyServer((prev, prevActive) => (qhWsIsBlank(prev)
            ? { tabs: list, activeId: active, changed: true }
            : qhMergeWorkspace(null, { tabs: prev, activeId: prevActive }, plan.rec, wsNewId)));
          wsKeepBase(plan.version, plan.rec);
          s.sentKey = qhWsSyncKey(list, active);
        } else if (plan.action === 'merge') {
          // plan.merged was computed on the tabs at GET time: merge again on the newest tabs.
          const startBase = (stored && stored.rec) || null;
          wsApplyServer((prev, prevActive) => qhMergeWorkspace(startBase, { tabs: prev, activeId: prevActive }, plan.rec, wsNewId));
          wsKeepBase(plan.version, plan.rec);
          s.sentKey = qhWsSyncKey(plan.rec.tabs, plan.rec.activeId);
        }
        setWsSyncOn(true);
        wsSchedule();
      })
      .catch(e => {
        if (!alive) return;
        s.state = 'off';
        if (e && e.status !== 401) console.info('QueryHub: open tabs are not saved on the server on this page (start failed).');
      });
    return () => {
      alive = false;
      if (s.timer) clearTimeout(s.timer);
      s.timer = null;
      s.state = 'idle';
      setWsSyncOn(false);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [wsUserKey]);
  // A change to the tabs restarts the 3 s wait. wsPush compares the content key.
  useEffect(() => {
    if (wsSyncOn && wsSync.current.state === 'on') wsSchedule();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tabs, activeId, wsSyncOn]);

  // Preferences: a whitelist of UI keys (QH_PREFS_SYNC_KEYS). A key that this
  // browser did not have when the page started takes the server value. Some
  // screens write their default at mount, so the check uses the keys from the
  // first render, before any effect. A value taken from the server shows after
  // the next reload, except the tweaks (theme, density, font size), which apply
  // at once. After that, this browser's changes go out every 5 s at most.
  const prefsAtBoot = useRef(null);
  if (!prefsAtBoot.current) { try { prefsAtBoot.current = qhPrefsSnapshot(localStorage); } catch (e) { prefsAtBoot.current = {}; } }
  const prefsSync = useRef({ state: 'idle', version: 0, sentJson: null, inFlight: false, conflicts: 0 });
  const prefsPushRef = useRef(null);
  const prefsPush = (keepalive) => {
    const p = prefsSync.current;
    if (p.state !== 'on') return;
    let snap;
    try { snap = qhPrefsSnapshot(localStorage); } catch (e) { return; }
    const json = JSON.stringify(snap);
    if (json === p.sentJson) return;
    if (keepalive) { qhApi.workspacePut('prefs', snap, p.version, { keepalive: true }).catch(() => {}); return; }
    if (p.inFlight) return;
    p.inFlight = true;
    qhApi.workspacePut('prefs', snap, p.version)
      .then(r => {
        p.inFlight = false;
        if (p.state !== 'on') return;
        p.version = Number(r && r.version) || p.version + 1;
        p.sentJson = json;
        p.conflicts = 0;
      })
      .catch(e => {
        p.inFlight = false;
        if (p.state !== 'on') return;
        if (qhWsSyncStops(e)) { p.state = 'off'; console.info('QueryHub: preferences are not saved on the server on this page (HTTP ' + e.status + ').'); return; }
        const c = qhWsConflictOf(e);
        if (!c) return;
        if (p.conflicts >= 1) { p.state = 'off'; console.info('QueryHub: preferences are not saved on the server on this page (the server copy changed again).'); return; }
        // This browser's preferences are the last ones that the person set. Send them again once.
        p.conflicts += 1;
        p.version = c.version;
        prefsPush(false);
      });
  };
  prefsPushRef.current = prefsPush;
  useEffect(() => {
    if (!wsUserKey || !qhApi.workspaceGet) return undefined;
    let alive = true;
    let poll = null;
    const p = prefsSync.current;
    qhApi.workspaceGet('prefs')
      .then(r => {
        if (!alive || !r || r.enabled !== true) return;
        const server = (r.data && typeof r.data === 'object' && !Array.isArray(r.data)) ? r.data : {};
        const boot = prefsAtBoot.current || {};
        const missing = {};
        Object.keys(server).forEach(k => { if (!(k in boot)) missing[k] = server[k]; });
        let written = [];
        try { written = qhPrefsApply(localStorage, missing, false); } catch (e) {}
        if (written.indexOf('qh.prefs.v1') !== -1) {
          let tw = {};
          try { tw = qhPrefsTweaks(localStorage.getItem('qh.prefs.v1'), TWEAK_DEFAULTS); } catch (e) {}
          if (Object.keys(tw).length) setTweak(tw);
        }
        p.state = 'on';
        p.version = Number(r.version) || 0;
        p.conflicts = 0;
        p.sentJson = JSON.stringify(qhPrefsSnapshot({ getItem: (k) => (typeof server[k] === 'string' ? server[k] : null) }));
        prefsPush(false);
        poll = setInterval(() => { if (prefsPushRef.current) prefsPushRef.current(false); }, QH_PREFS_POLL_MS);
      })
      .catch(() => {});
    return () => {
      alive = false;
      if (poll) clearInterval(poll);
      p.state = 'idle';
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [wsUserKey]);

  // The page closes: send the last unsent change of each, with keepalive.
  useEffect(() => {
    const onHide = () => {
      if (wsPushRef.current) wsPushRef.current(true);
      if (prefsPushRef.current) prefsPushRef.current(true);
    };
    window.addEventListener('pagehide', onHide);
    return () => window.removeEventListener('pagehide', onHide);
  }, []);

  // User menu: remove both server copies. This page then stops sending them,
  // and the next page load sends this browser's copy again.
  const forgetServerWorkspace = () => {
    wsSyncOff(null);
    prefsSync.current.state = 'off';
    try { localStorage.removeItem(QH_WS_SERVER_KEY); } catch (e) {}
    Promise.all([qhApi.workspaceDelete('workspace'), qhApi.workspaceDelete('prefs')])
      .then(() => pushToast('Your open tabs and preferences are removed from the server. This page stops saving them there until you reload it.'))
      .catch(() => pushToast('Could not remove your open tabs and preferences from the server. Try again.'));
  };

  // Tabs restored from a workspace saved before this feature (or from a session
  // where the reservation failed) carry no request id. Give each one a number,
  // once — reqId is persisted, so this does not repeat on every reload, and a
  // tab that already has one is left alone.
  useEffect(() => {
    if (!qhApi || !qhApi.reserveDraft) return;
    const missing = tabs.filter(t => !t.kind && !t.reqId && !t.qid);
    if (!missing.length) return;
    missing.forEach(t => {
      qhApi.reserveDraft()
        .then(r => { if (r && r.id) patch(t.id, { reqId: r.id }); })
        .catch(() => {});
    });
    // Deliberately keyed on the ids that still need one, not on `tabs`: keying
    // on tabs would re-run on every keystroke and reserve an id per character.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tabs.map(t => (!t.kind && !t.reqId && !t.qid) ? t.id : '').join(',')]);

  // ----- auth boot: load the real signed-in user from the session cookie -----
  // `slackEnabled` rides along (outside `user`): the default install profile has
  // no Slack, and the copy that says approvals run there has to follow the flag
  // rather than the product's own history.
  const [slackEnabled, setSlackEnabled] = useState(true);
  useEffect(() => {
    let alive = true;
    qhApi.me()
      // `isDba` sits in the `admin` block of /me, not in `user` (PR 260). It is
      // false when the field is absent, so an older server never widens the nav.
      .then(m => { if (alive) { window.QH_TZ = (m && m.displayTz) || 'Europe/Istanbul'; setSlackEnabled(!m || m.slackEnabled !== false); wsClaim(m && m.user); setUser(m.user ? { ...m.user, isDba: !!(m.admin && m.admin.isDba === true), level: (m.admin && m.admin.level) || null } : null); } })
      .catch(() => { if (alive) setUser(null); })
      .finally(() => { if (alive) setAuthChecked(true); });
    const onSignedOut = () => setUser(null);
    window.addEventListener('qh:signed-out', onSignedOut);
    return () => { alive = false; window.removeEventListener('qh:signed-out', onSignedOut); };
  }, []);
  // The served app has no such tweak: there the flag is whatever /me said.
  const slackOn = slackEnabled && !t.noSlack;

  // ----- load real developer data once signed in -----
  // Tracked like the admin panel (Promise.allSettled): any failed section flips
  // devLoadError so the UI shows an error + Retry instead of a silently-empty
  // sidebar / home. Per-section refreshes elsewhere keep their own handling.
  const reloadDev = useCallback(() => {
    if (!user) return;
    setDevLoadError(false);
    setConnsLoading(true);
    setDevLoading(true);
    // Snippets load on their own: a failed load leaves the built-in snippets,
    // and it does not show the error of the whole sidebar.
    qhApi.editorSnippets().then(r => {
      setUserSnippets(Array.isArray(r.snippets) ? r.snippets : []);
      setCanDelShared(!!r.canDeleteShared);
    }).catch(() => {});
    // The AI assistant loads on its own too. A failure keeps it hidden.
    qhApi.aiStatus().then(r => setAiStatus(r && r.enabled ? r : { enabled: false }))
      .catch(() => setAiStatus({ enabled: false }));
    const jobs = [
      qhApi.connections().then(r => setConns(r.connections || [])).finally(() => setConnsLoading(false)),
      qhApi.history().then(r => setHistory((r.history || []).map(qhHistoryRow))),
      // Merge the user's server-saved queries into the Saved library (server
      // rows are dest:'server'; on a name+conn+db clash the server row wins).
      qhApi.saved().then(r => {
        const server = (r.saved || []).map(s => ({
          id: s.id, name: s.name, conn: s.connectionId, db: s.databaseId, sql: s.sql, schema: s.defaultSchema || null, dest: 'server',
          // ok | no_access | retired | gone | none. Absent on an older server,
          // which is why nothing here derives a state from a missing key.
          state: s.connectionState || null }));
        setSavedList(list => {
          const localOnly = list.filter(l => !server.some(
            s => s.name === l.name && s.conn === l.conn && s.db === l.db));
          return [...server, ...localOnly];
        });
      }),
      // Server-synced named workspaces: merge server rows with local-only ones.
      qhApi.sessions().then(r => {
        const server = r.sessions || [];
        setSessions(list => [...server, ...list.filter(l => l.dest !== 'server')]);
      }),
      // Scheduled panel reflects the real scheduled queries (from `requests`).
      qhApi.scheduled().then(r => setScheduled((r.scheduled || []).map(s => ({
        ...s, when: s.when ? new Date(s.when).toLocaleString() : '' })))),
    ];
    Promise.allSettled(jobs).then(res => {
      setDevLoading(false);
      if (res.some(x => x.status === 'rejected')) setDevLoadError(true);
    });
  }, [user]);

  useEffect(() => { reloadDev(); }, [reloadDev]);

  // An admin change to a connection (enable, disable, add, remove, schema
  // refresh) re-reads the list, so it shows up here without a page reload.
  useEffect(() => {
    if (!user) return undefined;
    const onChanged = () => {
      qhApi.connections().then(r => setConns(r.connections || [])).catch(() => {});
    };
    window.addEventListener('qh:connections-changed', onChanged);
    return () => window.removeEventListener('qh:connections-changed', onChanged);
  }, [user]);

  // Point any tab whose connection no longer resolves at the first real one.
  useEffect(() => {
    if (!conns.length) return;
    setTabs(ts => ts.map(x => conns.find(c => c.id === x.conn) ? x
      : { ...x, conn: conns[0].id, db: (conns[0].databases[0] || {}).id || null, schema: null }));
  }, [conns]);

  // 2026-11-09: an auto-named tab follows its target (qhNameTabs in qh-data.jsx).
  // A layout effect, so a new name shows in the same frame as the new target.
  // qhNameTabs returns the same array when nothing changes, so this does not loop.
  React.useLayoutEffect(() => {
    setTabs(ts => qhNameTabs(ts, conns));
  }, [tabs, conns]);

  // Fetch the active db's schema so autocomplete has real columns.
  useEffect(() => { loadSchema(tab.conn, tab.db); }, [tab.conn, tab.db, loadSchema]);

  // Databases hidden from the tree in this browser. They also leave the
  // catalog check below.
  const [hiddenDbs, setHiddenDbs] = useState(qhDbHideLoad);
  useEffect(() => { try { localStorage.setItem(QH_DBHIDE_KEY, JSON.stringify(hiddenDbs)); } catch (e) {} }, [hiddenDbs]);
  const toggleHiddenDb = (k) => setHiddenDbs(h => (h.includes(k) ? h.filter(x => x !== k) : [...h, k]));

  // The catalog check. A tab left open all day kept the tables of the morning:
  // loadSchema runs again only when the tab changes database. Every five
  // minutes while the page is visible, ask for the stamp of the database in
  // use (one small query on QueryHub's own database, never the target). When
  // the signature changed, reload that schema and the connection list, which
  // holds the tree's table names. A new table then shows without a page reload.
  const schemaCacheRef = useRef(schemaCache);
  schemaCacheRef.current = schemaCache;
  const lastStampCheck = useRef(Date.now());
  useEffect(() => {
    const connId = tab.conn, dbId = tab.db, key = connId + '/' + dbId;
    const check = () => {
      if (document.visibilityState !== 'visible') return;
      if (Date.now() - lastStampCheck.current < QH_SCHEMA_CHECK_MS) return;
      const held = schemaCacheRef.current[key];
      if (!connId || !dbId || !held || hiddenDbs.includes(key)) return;
      lastStampCheck.current = Date.now();
      qhApi.schemaStamp(connId, dbId).then(r => {
        if (qhStampChanged(held.stamp, r)) {
          loadSchema(connId, dbId, true);
          return qhApi.connections().then(res => setConns(res.connections || []));
        }
        // Same tables: keep them, and move the "as of" time.
        setSchemaCache(prev => (prev[key] ? { ...prev, [key]: { ...prev[key],
          stamp: { at: (r && r.snapshotAt) || null, sig: (r && r.sig) || null } } } : prev));
      }).catch(() => {});
    };
    const iv = setInterval(check, 60 * 1000);
    document.addEventListener('visibilitychange', check);
    return () => { clearInterval(iv); document.removeEventListener('visibilitychange', check); };
  }, [tab.conn, tab.db, hiddenDbs, loadSchema]);

  // ----- theme -----
  // 2026-10-24: the attribute is also written in the render body (qhApplyTheme,
  // below), so a component that reads it while it renders (the provider logo)
  // never sees the old theme. This effect keeps the OS listener: when the OS theme
  // flips while the setting is 'system', it applies the theme and bumps `osTick`,
  // which re-renders the app so every logo repaints.
  const [, setOsTick] = useState(0);
  useEffect(() => {
    const apply = () => { qhApplyTheme(t.theme); setOsTick(n => n + 1); };
    qhApplyTheme(t.theme);
    if (t.theme === 'system') {
      const mq = window.matchMedia('(prefers-color-scheme: dark)');
      mq.addEventListener('change', apply);
      return () => mq.removeEventListener('change', apply);
    }
  }, [t.theme]);

  // ----- brand theme -----
  useEffect(() => {
    document.documentElement.setAttribute('data-brand', 'warm');
    // recolor the favicon to the active brand
    const col = (window.qhBrand ? window.qhBrand().mark : '#C4603F');
    const svg = "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 100 100'><rect width='100' height='100' rx='24' fill='" + col + "'/><g fill='none' stroke='#fff' stroke-width='6' stroke-linecap='round' stroke-linejoin='round'><ellipse cx='50' cy='33' rx='24' ry='8'/><path d='M26 33 V67 C26 71.4 36.7 75 50 75 C63.3 75 74 71.4 74 67 V33'/><path d='M40 48 L48.5 55 L40 62' stroke-width='5.5'/><path d='M52 62 L60 62' stroke-width='5.5'/></g></svg>";
    const href = 'data:image/svg+xml;utf8,' + encodeURIComponent(svg);
    document.querySelectorAll("link[rel='icon'], link[rel='apple-touch-icon']").forEach(l => { l.href = href; });
  }, [t.brand]);

  // Set the theme attribute BEFORE any child renders (see qhApplyTheme).
  qhApplyTheme(t.theme);
  const resolvedDark = (() => {
    if (t.theme === 'dark') return true;
    if (t.theme === 'light') return false;
    return window.matchMedia('(prefers-color-scheme: dark)').matches;
  })();

  // ----- derived -----
  // Local classification is a provisional hint (see qhClassify): it does not
  // know the target's engine, the grant, or the auto-approve windows. The
  // server's verdict replaces it once POST /classify answers, so the tier chip
  // and the Run-vs-Submit label reflect what will actually happen.
  // A selection that Run would send alone is what the verdicts judge
  // (2026-11-10): the tier, the label, the reason rule, the blocker line, the
  // risk hints, the PII chip and Explain. The editor reports it.
  // Run asks for parameter values (2026-11-20). The setting is a preference,
  // like word wrap: on by default, '0' turns it off.
  const [askParams, setAskParams] = useState(() => { try { return localStorage.getItem('qh.params.v1') !== '0'; } catch (e) { return true; } });
  useEffect(() => { try { localStorage.setItem('qh.params.v1', askParams ? '1' : '0'); } catch (e) {} }, [askParams]);
  // The engine id of a connection, for the parameter finder and the quoting.
  const engineOf = (connId) => qhEngineId((conns.find(c => c.id === connId) || {}).engine);
  // The open parameter dialog: { id, runAtISO, text, opts, names, engineId }.
  const [paramAsk, setParamAsk] = useState(null);

  // The last parameter values of each tab, keyed by tab id. Memory only.
  // Values can be personal data, so they never go to tab state or to storage.
  const paramVals = React.useRef({});
  useEffect(() => {
    const live = new Set(tabs.map(x => String(x.id)));
    for (const k of Object.keys(paramVals.current)) if (!live.has(k)) delete paramVals.current[k];
  }, [tabs]);

  const [sel, setSel] = useState(null);
  const selLines = sel ? sel.lines : 0;
  const judged = qhJudgedText(sel, tab.sql);
  // With parameters, the verdicts judge the text with each parameter replaced by
  // its last value, or NULL. The server never sees a template.
  const paramEngine = engineOf(tab.conn);
  const paramFound = askParams && !tab.kind && judged.text ? qhFindParams(judged.text, paramEngine) : [];
  const verdictText = paramFound.length
    ? qhParamPreviewText(judged.text, paramVals.current[activeId] || {}, paramEngine) : judged.text;
  const paramHint = paramFound.length
    ? 'Parameters: ' + qhParamNames(paramFound).map(n => qhAppParamTag(paramFound.find(p => p.name === n).form, n)).join(', ')
      + '. Run asks for their values.'
    : null;
  const localClassify = qhClassify(verdictText);
  const [verdictAgain, setVerdictAgain] = React.useState(0);
  const refreshVerdict = React.useCallback(() => setVerdictAgain(n => n + 1), []);
  const server = useServerClassify(verdictText, tab.conn, tab.db, verdictAgain, qhAsksUnmasked(user) && !!tab.unmasked);
  const classify = React.useMemo(() => {
    if (!server) return localClassify;
    return {
      tier: server.tier,
      statements: server.statements > 1
        ? new Array(server.statements).fill({ kw: '', tier: server.tier })
        : localClassify.statements,
      multi: server.statements > 1,
      empty: localClassify.empty,
      blocked: server.blocked,
      blockers: server.blockers,
      provisional: false,
    };
  }, [server, verdictText]);
  // The words the server's pre-flight blocks, for the editor's wavy line.
  // Only an answer for exactly this text draws it.
  const serverKey = tab.conn + '|' + tab.db + '|' + judged.text;
  const blockerRanges = React.useMemo(
    () => (server && server.blocked && server.forKey === serverKey
      ? qhShiftRanges(qhBlockerRanges(judged.text, server.blockers || []), judged.offset) : []),
    [server, serverKey, judged.offset]);
  const pii = qhDetectPII(judged.text);
  const conn = conns.find(c => c.id === tab.conn);
  const db = conn && conn.databases.find(d => d.id === tab.db);
  // The tab points at something that is not in the payload at all. Prefer the
  // server's reason (`connectionState`, carried in from the saved/history row);
  // fall back to the bare fact when the alias is simply absent. Gated on the
  // target NOT resolving: a disabled target an admin can still see is already
  // said by the `disabled` marker on the strip, and telling them to pick another
  // one would be false — they can run it.
  const targetState = (conns.length > 0 && tab.conn && !conn)
    ? (qhConnState(tab.connState) || QH_CONN_STATE.unknown)
    : null;
  // Column name -> { type, notNull } from the schema snapshot, for the result
  // grid's header tooltip. This is now the FALLBACK: a completed result carries
  // its real per-column types from the driver (`result.colTypes`, migration
  // 083) and those win. The snapshot is still consulted for the two things the
  // driver cannot answer — nullability (psycopg reports null_ok=None for every
  // column) and results that ran before 083 existed.
  //
  // The ambiguity guard stays, and it is the reason driver types were needed: a
  // name found in more than one table with a different definition is dropped,
  // and `id` / `user_id` / `created_at` live in dozens of tables — so the
  // columns people hover most were exactly the ones this map never had.
  const colMeta = React.useMemo(() => {
    const sch = schemaCache[tab.conn + '/' + tab.db];
    if (!sch) return {};
    const seen = {};
    Object.keys(sch.tables || {}).forEach(k => {
      if (k.indexOf('.') === -1) return;          // skip the bare-name alias
      (sch.tables[k].columns || []).forEach(col => {
        const meta = { type: col.type, notNull: col.nullable === false };
        if (col.comment) meta.comment = String(col.comment);
        if (!(col.name in seen)) seen[col.name] = meta;
        else if (!seen[col.name] || seen[col.name].type !== meta.type
                 || seen[col.name].notNull !== meta.notNull) {
          seen[col.name] = null;                  // ambiguous
        } else if ((seen[col.name].comment || '') !== (meta.comment || '')) {
          // Two tables give the name different comments. Keep the type and
          // drop the comment: a wrong comment is worse than none.
          seen[col.name] = { type: meta.type, notNull: meta.notNull };
        }
      });
    });
    const out = {};
    Object.keys(seen).forEach(n => { if (seen[n]) out[n] = seen[n]; });
    return out;
  }, [tab.conn, tab.db, schemaCache]);

  const editorSchema = React.useMemo(() => {
    const refs = db ? (db.tableRefs || (db.tables || []).map(n => ({ s: null, n }))) : [];
    const sch = schemaCache[tab.conn + '/' + tab.db];
    const cols = new Set();
    const tableCols = {};
    const tableColsQ = {};      // "schema.table" -> columns, for qualified names
    // The same columns with { name, type, nullable, pk }, for the Ctrl+Space
    // column list. A value the payload does not carry stays blank.
    const tableMeta = {};
    const tableMetaQ = {};
    // Per table: its schema, the row estimate and the indexes, for the hover
    // card and the JOIN suggestions (2026-11-10). Keyed like tableMeta.
    const tableInfo = {};
    const tableInfoQ = {};
    // `qualify[name]` is what actually gets inserted when a table is picked:
    // the real schema from the catalog, not the old public/dbo guess. When a
    // bare name exists in two schemas we leave it unqualified rather than
    // guess wrong — the tree still offers both, fully qualified.
    const qualify = {};
    const seen = {};
    // Bare column names that are PII in at least one table, for the mark in the
    // list that opens while typing (2026-11-10).
    const piiColumns = new Set();
    refs.forEach(({ s, n }) => {
      const entry = (sch && (sch.tables[(s ? s + '.' : '') + n] || sch.tables[n])) || null;
      const cs = entry ? entry.columns.map(c => c.name) : [];
      const cm = entry ? entry.columns.map(c => ({ name: c.name, type: c.type || '',
        nullable: typeof c.nullable === 'boolean' ? c.nullable : null, pk: !!c.pk, pii: !!c.pii,
        fk: c.fk ? String(c.fk) : null,
        fkCols: Array.isArray(c.fkCols) && c.fkCols.length > 1 ? c.fkCols.map(String) : null,
        comment: c.comment ? String(c.comment) : null })) : [];
      const ti = entry ? { schema: entry.schema || s || null, approxRows: entry.approxRows == null ? null : entry.approxRows,
        indexes: Array.isArray(entry.indexes) ? entry.indexes : [],
        comment: entry.comment ? String(entry.comment) : null } : null;
      if (entry) entry.columns.forEach(c => { if (c.pii) piiColumns.add(c.name); });
      if (!tableCols[n]) tableCols[n] = cs;
      if (!tableMeta[n]) { tableMeta[n] = cm; tableInfo[n] = ti; }
      if (s) { tableColsQ[s + '.' + n] = cs; tableMetaQ[s + '.' + n] = cm; tableInfoQ[s + '.' + n] = ti; }
      cs.forEach(c => cols.add(c));
      seen[n] = (seen[n] || 0) + 1;
      if (s) qualify[n] = seen[n] > 1 ? null : s + '.' + n;
    });
    // Engine system catalog (pg_catalog / information_schema / sys.*). The
    // snapshot deliberately skips these, so they were missing from
    // autocomplete entirely even though the sidebar already listed them —
    // people had to remember `pg_stat_activity` exactly.
    const conn = conns.find(c => c.id === tab.conn);
    const engMeta = (typeof qhEngine === 'function' && conn) ? qhEngine(conn) : null;
    // Each name carries its qualifier (qhSystemObjectNames), so `sys.`,
    // `system.`, `information_schema.` and `pg_catalog.` list them.
    // `systemFunctions` are the ones that need `()` (sys.dm_exec_sql_text).
    const systemTables = (engMeta && conn && typeof qhSystemObjectNames === 'function')
      ? qhSystemObjectNames(qhEngineId(conn.engine)) : [];
    const systemFunctions = (engMeta && engMeta.systemFunctions) || [];
    const dbs = [...new Set(conns.flatMap(c => c.databases.map(d => d.name)))];
    // Callable routines, from the catalog. Until this arrived no function was
    // ever suggested -- not the operator's own helpers, not an extension's.
    // `functionKind` keeps procedure vs function, since only one of them
    // belongs inside an expression.
    const functions = (db && db.functions) || [];
    const functionKind = {};
    ((db && db.functionRefs) || []).forEach(f => { functionKind[f.n] = f.k; });
    // Parameter info (qhSignaturesFor): the catalog signature of each routine,
    // by its name in lower case. Two schemas can hold the same name.
    const functionSigs = {};
    ((db && db.functionRefs) || []).forEach((f) => {
      const k = String(f.n).toLowerCase();
      (functionSigs[k] = functionSigs[k] || []).push({ s: f.s || null, n: f.n, k: f.k, args: f.args == null ? '' : String(f.args), ret: f.ret ? String(f.ret) : '' });
    });
    // Schema names, for DROP SCHEMA and GRANT ... ON SCHEMA (qhSuggestContext).
    const schemas = [...new Set(refs.map(r => r.s).concat(((db && db.functionRefs) || []).map(f => f.s))
      .filter(Boolean))].sort();
    // The `SELECT *` expansion asks the target about a relation the catalog
    // does not list (a partition, a table newer than the snapshot). The
    // server reads the engine's own catalog for it on every engine:
    // pg_attribute, sys.columns, system.columns or the Glue table.
    const columnLookup = (tab.conn && tab.db)
      ? qhLiveColumnLookup(liveCols.current, tab.conn, tab.db) : null;
    // The $DB$, $SERVER$, $USER$ and $LOGIN$ markers of a snippet (qhSnippetText).
    // $LOGIN$ is the sign-in email address. $USER$ is the display name.
    // `dbName` lets a 3-part name in a result script match this catalog by name.
    const context = { db: tab.db || '', dbName: db ? String(db.name || '') : '', server: conn ? String(conn.name || conn.id || '') : '',
                      user: user ? (qhPersonName(user.name) || user.email || '') : '', login: user ? String(user.email || '') : '' };
    // The tab's default schema (PostgreSQL only): its tables go first in the
    // typing list and go in without the schema.
    const defaultSchema = qhTabDefaultSchema(conn, tab.schema);
    // The data types of the catalog (enum, domain, composite) for a type
    // position in the typing list. They come from the tree objects. A type in
    // a system schema is left out.
    const types = ((sch && sch.objects && Array.isArray(sch.objects.types)) ? sch.objects.types : [])
      .filter(r => r && r.n && !qhIsSystemSchema(conn, r.s)).map(r => ({ s: r.s || null, n: String(r.n) }));
    // Per bare column name: its type and nullability when every table with the
    // name agrees, else the table count. The typing list shows it in the row
    // of a database-pool column (qhColumnDesc).
    const columnMeta = {};
    Object.keys(tableMeta).forEach(t => (tableMeta[t] || []).forEach(c => {
      const m = columnMeta[c.name];
      if (!m) { columnMeta[c.name] = { type: c.type || '', nullable: c.nullable, tables: 1, mixed: false }; return; }
      m.tables += 1;
      if (m.type !== (c.type || '') || m.nullable !== c.nullable) m.mixed = true;
    }));
    return { tables: refs.map(r => r.n), columns: [...cols], columnMeta, dbs, tableCols, tableColsQ, tableMeta, tableMetaQ,
             qualify, systemTables, functions, functionKind, functionSigs, columnLookup, piiColumns, tableInfo, tableInfoQ, schemas, context,
             snippets: userSnippets, defaultSchema, types, systemFunctions };
  }, [tab.conn, tab.db, tab.schema, schemaCache, conns, user, userSnippets]);
  const dbTier = db ? db.tier : 'RO';
  // Prefer the server's answer on both of these. The local fallback is only in
  // play before the first response (or if /classify is unreachable), and the
  // fallback for tierExceedsGrant is deliberately permissive: a wrong "exceeds"
  // disables the submit button for a query the server would accept, which is a
  // client-only outage the user cannot work around.
  const autoApprove = server ? server.willAutoApprove
    : (isSuper || (localClassify.tier === 'RO' && qhAutoApproveRO(conn, db)));
  const tierExceedsGrant = server ? server.tierExceedsGrant : false;
  // ---- reason (justification) ----
  // Both flags are the server's answer and are never re-derived here: the
  // client used to own this rule and had it wrong in two directions at once
  // (it thought DDL-only, and it ignored auto-approval).
  const why = tab.justification || '';
  const needWhy = qhNeedsWhy(server, user, tab);
  const needWhySched = qhNeedsWhyWhenReviewed(server);
  // Appearing is driven by a settled verdict (classify is debounced), so the
  // field cannot flicker mid-word. Disappearing is not: once shown it stays
  // for the life of the tab, quietly optional. A field must not be pulled out
  // from under a cursor, and typed text must never be destroyed by a keystroke
  // that happens to drop the query back to read-only.
  const showWhy = needWhy || !!tab.whyOpen;
  const setWhy = (v) => { if (whyErr) setWhyErr(false); patch(activeId, { justification: v }); };
  const demandWhy = () => {
    setWhyErr(true);
    if (!tab.whyOpen) patch(activeId, { whyOpen: true });
    requestAnimationFrame(() => { const el = whyRef.current; if (el) el.focus(); });
  };
  const editorEngine = qhEngineId(conn && conn.engine);
  // Code analysis is on until the person turns it off. The choice stays in
  // this browser only.
  const [lint, setLint] = useState(() => { try { return localStorage.getItem('qh.lint.v1') !== '0'; } catch (e) { return true; } });
  useEffect(() => { try { localStorage.setItem('qh.lint.v1', lint ? '1' : '0'); } catch (e) {} }, [lint]);
  // "Also send the result to Slack": a per-browser choice, off by default. The
  // box shows only when /api/me says Slack can reach this person.
  const [toSlack, setToSlack] = useState(() => { try { return localStorage.getItem('qh.resultToSlack.v1') === '1'; } catch (e) { return false; } });
  useEffect(() => { try { localStorage.setItem('qh.resultToSlack.v1', toSlack ? '1' : '0'); } catch (e) {} }, [toSlack]);
  const toSlackOn = !!(user && user.slackResultAvailable) && toSlack;
  // Code analysis (qhLint) of the whole tab. The deferred text keeps typing
  // fast in a long script: the rules run when the browser has time.
  const lintText = React.useDeferredValue(tab.kind ? '' : (tab.sql || ''));
  const lintRanges = React.useMemo(
    () => (lint ? qhLint(lintText, editorEngine) : []), [lint, lintText, editorEngine]);
  // The Problems tab (qhProblems, Devart H3): the pre-flight blockers of the
  // text that runs, then each code analysis finding. Offsets are in tab.sql.
  const lintFindings = React.useMemo(
    () => (lint ? qhLintFindings(lintText, editorEngine) : []), [lint, lintText, editorEngine]);
  const blockerRows = React.useMemo(
    () => (server && server.blocked && server.forKey === serverKey
      ? (server.blockers || []).map((m) => {
        const r = qhShiftRanges(qhBlockerRanges(judged.text, [m]), judged.offset)[0];
        return r ? { message: String(m), start: r.start, end: r.end } : { message: String(m) };
      }) : []),
    [server, serverKey, judged.offset]);
  const problems = React.useMemo(
    () => qhProblems(lintText, lintFindings, blockerRows), [lintText, lintFindings, blockerRows]);
  const busy = tab.status === 'pending' || tab.status === 'approved' || tab.status === 'running';
  const killed = !!(admin.killSwitch && admin.killSwitch.enabled);
  const riskHints = qhRiskHints(judged.text, classify);
  const riskTop = riskHints.some(h => h.level === 'high') ? 'high' : riskHints.some(h => h.level === 'med') ? 'med' : 'low';
  // Whether the result ON SCREEN came back unmasked. The result's own flag is the
  // truth — the toggle may already have been switched back since — and
  // `ranUnmasked` covers only a payload that does not carry the flag yet.
  const resUnmasked = !!(tab.result && (tab.result.unmasked != null ? tab.result.unmasked : tab.ranUnmasked));
  // The connection the rows on screen came from — the tab's target may have been
  // re-pointed since the run, and the results header must not relabel a grid.
  const resConn = conns.find(c => c.id === (tab.ranConn || tab.conn));
  // The pinned result on screen, or null when the live result shows. It holds
  // the pin, the loaded result or the error, the connection of that run, and
  // whether that result came back unmasked (same rule as resUnmasked).
  const pinViewOf = (t) => {
    const ps = t && t.pinShown;
    if (!ps) return null;
    const pin = qhPinsClean(t.pins).find(p => qhPinKey(p) === ps.key);
    if (!pin) return null;
    const res = ps.result || null;
    return { key: ps.key, pin, result: res, error: ps.error || null,
      conn: conns.find(c => c.id === pin.conn) || null,
      unmasked: !!(res && res.unmasked != null ? res.unmasked : pin.unmasked) };
  };

  // `env` is the tab connection's environment. EditorTabs gives a PROD tab its
  // orange tint from it (qhTabIsProd, 2026-11-10; tint only since 2026-12-06).
  const tabsForBar = tabs.map(x => ({ ...x, tier: qhClassify(x.sql).tier,
    env: x.kind ? undefined : ((conns.find(c => c.id === x.conn) || {}).env) }));
  const queryTabsForBar = tabsForBar.filter(x => !x.kind);
  // A single click on a database uses it in this tab only while the tab is blank and unpicked.
  const bindOnClick = qhTabBindsOnClick(tab);
  const isWelcome = tab.kind === 'welcome';
  const isWhatsNew = tab.kind === 'whatsnew';
  const isBundle = tab.kind === 'bundle';
  const isReports = tab.kind === 'reports';
  const isRoles = tab.kind === 'roles';

  // ----- editor change -----
  const onCode = (sql) => patch(activeId, { sql, dirty: true, touchedAt: Date.now() });
  useEffect(() => { if (needWhy && !tab.whyOpen) patch(activeId, { whyOpen: true }); }, [needWhy, activeId]);
  useEffect(() => { setWhyErr(false); }, [activeId]);

  const openWelcome = () => { setTabs(ts => ts.some(x => x.kind === 'welcome') ? ts : [welcomeTab(), ...ts]); setActiveId('welcome'); };
  const goHome = () => { setView('dev'); openWelcome(); };

  // What's-new page — its own kinded tab (like Welcome). The unseen dot clears
  // when opened (records the current build sha in localStorage).
  const [seenNewsSha, setSeenNewsSha] = useState(() => { try { return localStorage.getItem(QH_NEWS_KEY) || ''; } catch (e) { return ''; } });
  const latestNewsSha = qhLatestNewsSha();
  const unseenNews = !!latestNewsSha && seenNewsSha !== latestNewsSha;
  const markNewsSeen = () => {
    setSeenNewsSha(latestNewsSha);
    try { localStorage.setItem(QH_NEWS_KEY, latestNewsSha); } catch (e) {}
  };
  const openWhatsNew = () => {
    setView('dev');
    setTabs(ts => ts.some(x => x.kind === 'whatsnew') ? ts : [...ts, whatsNewTab()]);
    setActiveId('whatsnew');
    markNewsSeen();
  };

  // Create the tab first, then focus it by its real id (avoids racing the
  // setTabs updater's TAB_SEQ++ with a 't'+(TAB_SEQ-1) guess).
  const [edFocus, setEdFocus] = React.useState(0);
  const [reveal, setReveal] = React.useState(null);   // { start, end, n } — a span for the editor to select
  const focusEditor = () => setEdFocus(x => x + 1);

  const newQueryOn = (c, db) => {
    const f = freshTab({ name: c.name, autoName: true, conn: c.id, db: db ? db.id : c.databases[0].id });
    setTabs(ts => [...ts, f]); setActiveId(f.id); focusEditor(); reserveFor(f.id);  };

  // A default schema belongs to one database: a new target clears it.
  const pickDb = (c, d) => patch(activeId, { conn: c.id, db: d.id, unpicked: false,
    ...(tab.conn !== c.id || tab.db !== d.id ? { schema: null } : null) });

  const loadSaved = (s) => {
    const f = freshTab({ name: s.name, autoName: false, sql: s.sql, conn: s.conn, db: s.db, connState: s.state, schema: s.schema || null });
    setTabs(ts => [...ts, f]); setActiveId(f.id); reserveFor(f.id);
    setSideMode('conns');  };
  // "Insert at caret" on a saved query (2026-11-10, Devart D1): the SqlEditor
  // of the open tab puts the SQL at its caret. A page with no editor (Home,
  // What's new) opens the query in a new tab, as a click on the row does.
  const [insSig, setInsSig] = useState(null);   // { text, n } for SqlEditor insertSignal
  // Insert from the AI assistant: the same path as a saved query, so one undo
  // takes it back. The tab is marked, and its next run sends `aiAssisted`.
  const aiInsert = (text) => {
    if (tab.kind || view !== 'dev') return;
    setInsSig(x => ({ text: text || '', n: (x ? x.n : 0) + 1 }));
    patch(activeId, { aiAssisted: true });
  };
  // "Fix with AI" (2026-11-20, DBeaver 26.2.0). A failed run of a query tab
  // gets a button that opens the AI panel in Fix mode. It sends the SQL that
  // ran and the error line of Messages. That line is the scrubbed error
  // (errors.scrub), so it holds no row values. Only while the tab still points
  // at the server and the database that ran, because the assistant reads the
  // table names of the tab's database.
  const fixError = typeof qhAiFixError === 'function' ? qhAiFixError(tab.messages) : '';
  // AI per connection (2026-11-20): an admin can close the assistant for one
  // connection. A missing `aiAllowed` means allowed.
  const aiConnAllowed = !(conn && conn.aiAllowed === false);
  const canFixAi = !!(aiStatus.enabled && aiConnAllowed && !tab.kind && tab.status === 'failed' && fixError
    && (!tab.ranConn || tab.ranConn === tab.conn) && (!tab.ranDb || tab.ranDb === tab.db));
  const fixWithAi = () => {
    if (!canFixAi) return;
    setAiFix({ n: Date.now(), tabId: tab.id, sql: tab.ranSql || tab.sql || '', error: fixError });
    setAiOpen(true);
  };
  const insertSaved = (s) => {
    if (tab.kind || view !== 'dev') { loadSaved(s); return; }
    setInsSig(x => ({ text: s.sql || '', n: (x ? x.n : 0) + 1 }));
  };
  // A name from the tree (a function or a procedure) at the caret of the
  // active query tab. Nothing runs. A tab of another kind gets nothing.
  const insertTreeName = (text) => {
    if (!text || tab.kind || view !== 'dev') return;
    setInsSig(x => ({ text, n: (x ? x.n : 0) + 1 }));
  };
  // "New tab with this SQL" on a History row: a new draft tab with the SQL and
  // the target, and a new request id. Nothing runs.
  const loadHistory = (h) => {
    const f = freshTab({ name: h.sql.slice(0, 24), autoName: true, sql: h.sql, conn: h.conn, db: h.db, connState: h.state });
    setTabs(ts => [...ts, f]); setActiveId(f.id); reserveFor(f.id);  };
  // A click on a History row opens that run with its result (ported from the
  // IdP app). The tab reads the status and the result of the request, so an old
  // result shows without a second run on the server. A tab that already holds
  // the request is selected instead. Same path as openBundleItem.
  const openHistoryRun = (h) => {
    if (!h || h.id == null) return;
    setView('dev');
    const qid = String(h.id);
    const own = tabs.find(x => !x.kind && x.qid && String(x.qid) === qid);
    if (own) { setActiveId(own.id); return; }
    Promise.resolve().then(() => qhApi.status(qid)).then(s => {
      const f = freshTab(qhHistoryRunTab(h, s));
      setTabs(ts => [...ts, f]); setActiveId(f.id); setResTab('results');
      track(f.id, qid);
    }, e => pushToast((e && e.message) || 'Could not open this request.'));
  };

  // ---- requests that wait, and requests that a DBA sent back (2026-10-24) ----
  // Waiting group of the History list: the open tabs that wait, then the pending
  // rows of the history that no tab holds. Longest wait first.
  const pendingReqs = qhPendingRequests(tabs, history);
  // A click on a waiting request opens the tab that holds it. When no tab does (a
  // reload, another browser), a new tab tracks the request, so it shows its card
  // and its Withdraw button and moves on by itself when a DBA decides.
  const openPending = (p) => {
    setView('dev');
    const own = tabs.find(x => !x.kind && x.qid && String(x.qid) === p.id);
    if (own) { setActiveId(own.id); return; }
    const f = freshTab({ name: p.title, autoName: true, sql: p.sql, conn: p.conn, db: p.db, qid: p.id, reqId: p.id, status: 'pending', submittedAt: p.since || null,
      // The submitted text and target, so "Edit and resubmit" never uses later edits.
      schema: p.schema || null, ranSql: p.sql || null, ranConn: p.conn || null, ranDb: p.db || null, ranSchema: p.schema || null });
    setTabs(ts => [...ts, f]); setActiveId(f.id);
    track(f.id, p.id);
  };
  // "Edit and resubmit": a NEW tab with the same SQL and target. Client side only.
  // The tab is picked, not unpicked: the tree must not rebind it.
  const resubmitFrom = (src) => {
    setView('dev');
    const f = freshTab(qhResubmitOver(src));
    setTabs(ts => [...ts, f]); setActiveId(f.id); reserveFor(f.id); focusEditor();
    pushToast('Opened a new tab with the same SQL and target. Change it, then submit again.');
  };
  // Admin > Sessions (2026-12-10): "Cancel query" or "End session" opens a new
  // tab on that connection and database with the SQL. Nothing runs. The normal
  // Run path asks for confirmation and runs it at the ddl tier.
  const openAdminSql = (o) => {
    if (!o || !o.sql || !o.conn || !o.db) return;
    setView('dev');
    const f = freshTab({ name: 'Session ' + (String(o.sql).match(/\d+/) || [''])[0], autoName: false, sql: o.sql + '\n', conn: o.conn, db: o.db });
    setTabs(ts => [...ts, f]); setActiveId(f.id); reserveFor(f.id); focusEditor();
  };
  // A bell item that points at a request: its tab when one is open, else the
  // History list, scrolled to the row.
  const [histFocus, setHistFocus] = useState(null);
  const openRequest = (id) => {
    setView('dev');
    const own = tabs.find(x => !x.kind && ((x.qid && String(x.qid) === String(id)) || (x.reqId && String(x.reqId) === String(id))));
    if (own) { setActiveId(own.id); return; }
    if (t.hideSidebar) setTweak('hideSidebar', false);
    setSideMode('history');
    setHistFocus({ id: String(id), n: Date.now() });
  };

  // A batch or fleet run opens as its own tab (M12c). A second open selects it.
  const openBundle = (bundleId, name) => {
    if (!bundleId) return;
    setView('dev');
    const f = bundleTab(bundleId, name);
    setTabs(ts => ts.some(x => x.id === f.id) ? ts : [...ts, f]);
    setActiveId(f.id);
  };
  // The reports of one database (row 9.6), from the tree's database menu.
  const openReports = (c, db) => {
    if (!c || !db) return;
    setView('dev');
    const f = reportsTab(c.id, db.id, (c.name || c.id) + '/' + (db.name || db.id));
    setTabs(ts => ts.some(x => x.id === f.id) ? ts : [...ts, f]);
    setActiveId(f.id);
  };
  // Roles and grants (2026-12-10): `c` is a connection row, `db` a database row
  // or null for the connection's first database. The schema read fills the
  // builder's table list when the connection row has no table names.
  const openRoles = (c, db) => {
    const d = db || ((c && c.databases) || [])[0];
    if (!c || !d) return;
    setView('dev');
    loadSchema(c.id, d.id);
    const f = rolesTab(c.id, d.id);
    setTabs(ts => ts.some(x => x.id === f.id) ? ts : [...ts, f]);
    setActiveId(f.id);
  };
  // "Open" on a row of the bundle page: the item's request in a query tab, with
  // its result. The status read gives the SQL and a target the person can still
  // use. A tab that already holds the request is selected instead.
  const openBundleItem = (it) => {
    if (!it || !it.queryId) return;
    const qid = String(it.queryId);
    const own = tabs.find(x => !x.kind && x.qid && String(x.qid) === qid);
    if (own) { setActiveId(own.id); return; }
    Promise.resolve().then(() => qhApi.status(qid)).then(s => {
      const f = freshTab({ name: (it.connectionId || 'Request') + ' / ' + (it.databaseId || qid), autoName: false,
        sql: (s && s.sql) || '', conn: (s && s.connectionId) || null, db: (s && s.databaseId) || null,
        qid, reqId: qid, status: (s && s.status) || it.status || null, submittedAt: (s && s.submittedAt) || null,
        schema: (s && s.defaultSchema) || null, ranSchema: (s && s.defaultSchema) || null,
        ranSql: (s && s.sql) || null, ranDb: (s && s.databaseId) || null, ranConn: (s && s.connectionId) || null });
      setTabs(ts => [...ts, f]); setActiveId(f.id); setResTab('results');
      track(f.id, qid);
    }, e => pushToast((e && e.message) || 'Could not open this request.'));
  };
  const nameBundleTab = (bundleId, kind) => {
    const id = 'bundle-' + String(bundleId);
    const name = qhBundleTitle(kind, String(bundleId));
    setTabs(ts => ts.some(x => x.id === id && x.name !== name) ? ts.map(x => (x.id === id ? { ...x, name } : x)) : ts);
  };

  // Reserve the request id for a tab the moment it exists, then patch it in.
  // Fire-and-forget on purpose: the number is a convenience, so a slow or failed
  // call leaves the tab perfectly usable and the id simply arrives at submit.
  const reserveFor = (tabId) => {
    qhApi.reserveDraft()
      .then(r => { if (r && r.id) patch(tabId, { reqId: r.id }); })
      .catch(() => {});
  };

  const newTab = () => {
    const c = conns.find(x => x.id === tab.conn) || conns[0];
    const f = freshTab(c ? { name: QH_NEW_QUERY, autoName: true, conn: c.id, db: tab.db, unpicked: true } : { name: QH_NEW_QUERY, autoName: true, unpicked: true });
    setTabs(ts => [...ts, f]); setActiveId(f.id); reserveFor(f.id);  };

  // ---- Save/open a tab's SQL as a .sql file (client-side; no backend) ----
  const requestDownloadSql = (id) => {
    const t = tabs.find(x => x.id === id);
    if (!t) return;
    if (!(t.sql && t.sql.trim())) { pushToast('Nothing to save — tab is empty.'); return; }
    const base = ((t.name || 'query').replace(/[^\w.\- ]+/g, '').trim().replace(/\s+/g, '-')) || 'query';
    setDlModal({ id, name: (/\.sql$/i.test(base) ? base : base + '.sql') });
  };
  const performDownloadSql = async (filename) => {
    const id = dlModal && dlModal.id;
    const t = tabs.find(x => x.id === id);
    const sql = t ? (t.sql || '') : '';
    const fname = /\.sql$/i.test(filename) ? filename : filename + '.sql';
    setDlModal(null);
    try {
      if (window.showSaveFilePicker) {
        const handle = await window.showSaveFilePicker({ suggestedName: fname, types: [{ description: 'SQL file', accept: { 'application/sql': ['.sql'] } }] });
        const w = await handle.createWritable(); await w.write(sql); await w.close();
        pushToast('Saved ' + fname + '.');
      } else {
        const url = URL.createObjectURL(new Blob([sql], { type: 'application/sql' }));
        const a = document.createElement('a'); a.href = url; a.download = fname;
        document.body.appendChild(a); a.click(); a.remove();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
        pushToast('Saved ' + fname + ' to your downloads.');
      }
    } catch (e) { if (e && e.name === 'AbortError') return; pushToast('Could not save the file.'); }
  };
  // Open a local .sql file into a new query tab (keeps the active tab's conn/db).
  const openSqlFile = (name, text) => {
    const base = ((name || 'query').replace(/\.sql$/i, '')).trim() || 'Untitled query';
    const src = (tab && !tab.kind) ? tab : null;
    // A file names its tab, like a rename. A file with no name gets an auto name.
    const over = { name: base, sql: text || '', autoName: !((name || '').replace(/\.sql$/i, '').trim()) };
    if (src) { over.conn = src.conn; over.db = src.db; }
    const f = freshTab(over);
    setTabs(ts => [...ts, f]); setActiveId(f.id); focusEditor();
    pushToast('Opened ' + base + '.sql in a new query tab.');
  };
  const activeHasSql = !!(tab && !tab.kind && tab.sql && tab.sql.trim());
  newTabRef.current = newTab;
  const closeTabNow = (id) => {
    setTabs(ts => {
      const i = ts.findIndex(x => x.id === id);
      const next = ts.filter(x => x.id !== id);
      if (!next.length) { setActiveId('welcome'); return [welcomeTab()]; }
      if (id === activeId) setActiveId(next[Math.max(0, i - 1)].id);
      return next;
    });
  };
  const closeOthersNow = (id) => { setActiveId(id); setTabs(ts => ts.filter(x => x.id === id)); };
  const closeRightNow = (id) => {
    const ii = tabs.findIndex(x => x.id === id);
    const ai = tabs.findIndex(x => x.id === activeId);
    if (ai > ii) setActiveId(id);
    setTabs(ts => { const i = ts.findIndex(x => x.id === id); return i < 0 ? ts : ts.slice(0, i + 1); });
  };
  const closeAllNow = () => { setTabs([welcomeTab()]); setActiveId('welcome'); };

  // Closing dirty (unsaved) tabs asks first; pristine tabs close immediately.
  const isDirtyTab = (tb) => tb.dirty && tb.sql && tb.sql.trim();
  const victimsFor = (kind, id) => {
    if (kind === 'others') return tabs.filter(x => x.id !== id);
    if (kind === 'all') return tabs.slice();
    if (kind === 'right') { const i = tabs.findIndex(x => x.id === id); return i < 0 ? [] : tabs.slice(i + 1); }
    return tabs.filter(x => x.id === id);
  };
  const performClose = (kind, id) => {
    const removed = victimsFor(kind, id).filter(t => t.sql && t.sql.trim());
    for (const t of removed) closedStack.current.push({ name: t.name, sql: t.sql, conn: t.conn, db: t.db, autoName: t.autoName });
    if (closedStack.current.length > 30) closedStack.current = closedStack.current.slice(-30);
    try { localStorage.setItem(QH_CLOSED_KEY, JSON.stringify(closedStack.current)); } catch (e) {}
    if (kind === 'others') closeOthersNow(id);
    else if (kind === 'all') { closeAllNow(); }
    else if (kind === 'right') closeRightNow(id);
    else closeTabNow(id);
  };
  const requestClose = (kind, id) => {
    const victims = victimsFor(kind, id).filter(isDirtyTab);
    if (victims.length) setClosePrompt({ kind, id, victims });
    else performClose(kind, id);
  };
  // The schema that a saved query keeps, or null.
  const savedSchemaOf = (tb) => qhTabDefaultSchema(conns.find(c => c.id === tb.conn), tb.schema);
  const closeSaveLock = useRef(false);
  const saveSession = async () => {
    if (!closePrompt || closeSaveLock.current) return;
    const { kind, id, victims } = closePrompt;
    const stamp = Date.now();
    const entries = victims.map((tb, i) => ({ id: 'usv_' + stamp + '_' + i, name: tb.name, conn: tb.conn, db: tb.db, sql: tb.sql, schema: savedSchemaOf(tb), dest: saveDest }));
    // The tab closes only after the server kept the query. A refusal (the limit
    // of saved queries, for example) leaves the tab and the question open.
    if (saveDest === 'server') {
      closeSaveLock.current = true;
      try {
        for (const e of entries) {
          if (!(e.sql || '').trim()) continue;   // nothing to keep
          await qhApi.saveSnippet({ name: e.name, connectionId: e.conn, databaseId: e.db, sql: e.sql, ...(e.schema ? { defaultSchema: e.schema } : null) });
        }
      } catch (e) {
        pushToast((e && e.message) || 'Could not save the query. Try again.', 'err');
        return;
      } finally { closeSaveLock.current = false; }
    }
    setSavedList(list => {
      let next = list.slice();
      for (const e of entries) {
        const i = next.findIndex(x => x.name === e.name && x.conn === e.conn && x.db === e.db);
        if (i >= 0) next[i] = { ...next[i], sql: e.sql, schema: e.schema, dest: e.dest }; else next = [e, ...next];
      }
      return next;
    });
    setTabs(ts => ts.map(x => victims.some(v => v.id === x.id) ? { ...x, dirty: false } : x));
    pushToast(victims.length + (victims.length > 1 ? ' queries' : ' query') + ' saved ' + (saveDest === 'server' ? 'to server — synced to your account.' : 'to this browser.'));
    setClosePrompt(null);
    performClose(kind, id);
  };
  // The Save button in the action bar (USR-033, IdP parity): the tab's SQL goes
  // to the server's Saved list now, with no close. An auto-named tab sends no
  // name, so the server names it after the start of the SQL. The server keeps
  // one row per SQL, connection and database, and a repeat save returns that row.
  const saveLock = useRef(false);
  const saveTabToSaved = () => {
    const tb = tab;
    const sql = (tb.sql || '').trim();
    if (saveLock.current || !sql || !tb.conn || !tb.db) return;
    saveLock.current = true;
    qhApi.saveSnippet({ name: (!tb.autoName && tb.name) || undefined, connectionId: tb.conn, databaseId: tb.db, sql, ...(savedSchemaOf(tb) ? { defaultSchema: savedSchemaOf(tb) } : null) })
      .then(row => {
        const e = { id: row.id, name: row.name, conn: row.connectionId, db: row.databaseId, sql: row.sql, schema: row.defaultSchema || null, dest: 'server',
          state: row.connectionState || null };
        setSavedList(list => [e, ...list.filter(x => x.id !== e.id && !(x.name === e.name && x.conn === e.conn && x.db === e.db))]);
        // Only when the text is still the saved text: an edit during the save stays unsaved.
        setTabs(ts => ts.map(x => x.id === tb.id && (x.sql || '').trim() === sql ? { ...x, dirty: false } : x));
        pushToast('Saved to your saved queries.');
      })
      .catch(e => pushToast((e && e.message) || 'Could not save the query. Try again.'))
      .finally(() => { saveLock.current = false; });
  };
  const discardAndClose = () => { if (!closePrompt) return; const { kind, id } = closePrompt; setClosePrompt(null); performClose(kind, id); };
  const reorderTabs = (fromId, toId) => setTabs(ts => {
    const from = ts.findIndex(x => x.id === fromId), to = ts.findIndex(x => x.id === toId);
    if (from < 0 || to < 0 || from === to) return ts;
    const arr = ts.slice(); const [m] = arr.splice(from, 1); arr.splice(to, 0, m); return arr;
  });
  // The Snippets panel waits on these promises. A failed write keeps the form
  // open with the server's message.
  const saveEditorSnippet = (id, body) => (id ? qhApi.updateEditorSnippet(id, body) : qhApi.createEditorSnippet(body))
    .then(row => {
      setUserSnippets(list => (id ? list.map(x => (x.id === id ? row : x)) : [...list, row]));
      pushToast('Snippet ' + row.key + ' is saved. Type ' + row.key + ' and press Tab in the editor.');
    });
  const deleteEditorSnippet = (id) => qhApi.deleteEditorSnippet(id)
    .then(() => setUserSnippets(list => list.filter(x => x.id !== id)));
  // A delete asks first (2026-11-19). A server delete waits for the answer: a
  // refused delete keeps the row and says so, so the row does not come back
  // after a reload.
  const deleteSaved = (id) => {
    const s = savedList.find(x => x.id === id);
    if (s) setDelAsk({ kind: 'saved', id, name: s.name, server: s.dest === 'server' });
  };
  const saveNamedSession = (name, dest) => {
    const nm = (name || '').trim(); if (!nm) return;
    // Each tab keeps its default schema (PostgreSQL only, as a submit sends it).
    const snapTabs = tabs.filter(t => t.sql && t.sql.trim()).map(t => {
      const ds = qhTabDefaultSchema(conns.find(c => c.id === t.conn), t.schema);
      return { name: t.name, sql: t.sql, conn: t.conn, db: t.db, autoName: t.autoName === true, ...(ds ? { defaultSchema: ds } : null) };
    });
    if (!snapTabs.length) { pushToast('Nothing to save — all tabs are empty.'); return; }
    setSessionModal(false);
    if (dest === 'server') {
      qhApi.saveSessionSrv({ name: nm, tabs: snapTabs.map(t => ({ name: t.name, sql: t.sql, connectionId: t.conn, databaseId: t.db, autoName: t.autoName, ...(t.defaultSchema ? { defaultSchema: t.defaultSchema } : null) })) })
        .then(s => setSessions(list => [s, ...list.filter(x => !(x.dest === 'server' && x.name === nm))]))
        .catch(e => pushToast((e && e.message) || 'Could not save workspace to the server.'));
    } else {
      const snap = { id: 'ses_' + Date.now(), name: nm, dest, savedAt: Date.now(), tabs: snapTabs };
      setSessions(list => { const i = list.findIndex(x => x.name === nm && x.dest !== 'server'); if (i >= 0) { const n = list.slice(); n[i] = snap; return n; } return [snap, ...list]; });
    }
    pushToast('Workspace “' + nm + '” saved ' + (dest === 'server' ? 'to server — synced to your account.' : 'to this browser.') + ' (' + snapTabs.length + ' tabs)');
  };
  const restoreSession = (sess) => {
    if (!sess.tabs || !sess.tabs.length) return;
    // No flag (an older server or session): qhNameTabs decides with the legacy rule.
    const fresh = sess.tabs.map(t => freshTab({ name: t.name, sql: t.sql, conn: t.conn, db: t.db,
      schema: typeof t.defaultSchema === 'string' && t.defaultSchema ? t.defaultSchema : null,
      autoName: t.autoName === true ? true : undefined }));
    setTabs(ts => [...ts, ...fresh]); setActiveId(fresh[0].id); setSideMode('conns');    pushToast('Opened “' + sess.name + '” — ' + fresh.length + ' tab' + (fresh.length > 1 ? 's' : '') + '.');
  };
  const deleteSession = (id) => {
    const s = sessions.find(x => x.id === id);
    if (s) setDelAsk({ kind: 'session', id, name: s.name, server: s.dest === 'server' });
  };
  const confirmDelete = () => {
    const ask = delAsk;
    if (!ask || delBusy) return;
    const drop = () => (ask.kind === 'saved' ? setSavedList : setSessions)(list => list.filter(x => x.id !== ask.id));
    if (!ask.server) { drop(); setDelAsk(null); return; }
    setDelBusy(true);
    (ask.kind === 'saved' ? qhApi.deleteSnippet(ask.id) : qhApi.deleteSessionSrv(ask.id))
      .then(() => { drop(); setDelBusy(false); setDelAsk(null); })
      .catch(e => { setDelBusy(false); setDelAsk(null);
        pushToast(((e && e.message) || 'QueryHub could not delete it.') + ' “' + ask.name + '” is still saved.', 'err'); });
  };
  const duplicateTab = (id) => {
    const src = tabs.find(x => x.id === id);
    if (!src) return;
    // An auto-named copy gets the next number. A renamed tab's copy adds " copy".
    const clone = src.autoName === true
      ? freshTab({ name: src.name, autoName: true, sql: src.sql, conn: src.conn, db: src.db, unpicked: src.unpicked === true ? true : undefined })
      : freshTab({ name: /\bcopy$/.test(src.name) ? src.name : src.name + ' copy', autoName: false, sql: src.sql, conn: src.conn, db: src.db });
    setTabs(ts => { const i = ts.findIndex(x => x.id === id); return i < 0 ? [...ts, clone] : [...ts.slice(0, i + 1), clone, ...ts.slice(i + 1)]; });
    setActiveId(clone.id);  };
  // 2026-11-09: a renamed tab keeps its name. An empty name makes it auto-named
  // again. An unchanged name (double-click, then Enter) changes nothing.
  const renameTab = (id, name) => {
    const nm = (name || '').trim();
    const cur = tabs.find(x => x.id === id);
    if (!cur || cur.kind) return;
    if (!nm) { if (cur.autoName !== true) patch(id, { autoName: true }); return; }
    if (nm === cur.name) return;
    patch(id, { name: nm, autoName: false });
  };
  const copyTabSql = (id) => {
    const t = tabs.find(x => x.id === id);
    if (!t) return;
    if (!(t.sql && t.sql.trim())) { pushToast('Nothing to copy — tab is empty.'); return; }
    try { qhCopyText(t.sql).then(ok => pushToast(ok ? 'SQL copied to clipboard.' : 'Could not copy — the browser blocked clipboard access.')); }
    catch (e) { pushToast('Could not copy SQL.'); }
  };

  // ----- run / submit flow -----
  const audit = (id, actor, event) => setTabs(ts => ts.map(x => x.id === id ? { ...x, audit: [...x.audit, { actor, event, time: nowTime() }] } : x));

  // One tracker per tab: a WebSocket, a poll loop (qhPollDelay), or both in turn.
  const trackers = useRef({});
  // Long-run notice: the request ids that this page saw before they ended.
  // Only those raise a notice, so a reload or an old request raises none.
  const liveRuns = useRef(new Set());
  const tabsNow = useRef(tabs);
  tabsNow.current = tabs;
  // Editor bookmarks live in memory per tab (qh-cm.jsx). A closed tab loses them.
  React.useEffect(() => {
    if (typeof window.qhCmBookmarksKeep === 'function') window.qhCmBookmarksKeep(tabs.map(t => t.id));
  }, [tabs]);
  const stopTrack = (id) => {
    const tr = trackers.current[id];
    if (!tr) return;
    tr.polling = false;
    if (tr.timer) clearTimeout(tr.timer);
    if (tr.ws) { try { tr.ws.close(); } catch (e) {} }
    delete trackers.current[id];
  };
  useEffect(() => () => Object.keys(trackers.current).forEach(stopTrack), []);
  // A hidden browser tab does not poll. When it shows again, every poll loop
  // that stopped for that reason polls at once and goes on.
  useEffect(() => {
    const onShow = () => {
      if (document.visibilityState === 'hidden') return;
      Object.keys(trackers.current).forEach(id => {
        const tr = trackers.current[id];
        // `tick` is the loop's own function, so the closure is the one that started it.
        if (tr && tr.polling && !tr.timer && !tr.inFlight && tr.tick) tr.tick();
      });
    };
    document.addEventListener('visibilitychange', onShow);
    return () => document.removeEventListener('visibilitychange', onShow);
  }, []);

  // One mapper for both reads (`qhHistoryRow` in qh-data.jsx), so a field that the
  // list needs (`outcome`, `createdAt`) cannot reach one path and miss the other.
  const refreshHistory = () => qhApi.history().then(r => setHistory((r.history || []).map(qhHistoryRow))).catch(() => {});

  // Where the query in a tab runs (super-admin, Postgres with a replica in
  // rotation). The tab stores the choice; what is SENT is only what the control
  // on screen can show: none of it on a connection without replicas, and a
  // replica only on the connection it belongs to. Never persisted — the slim
  // workspace does not carry it — so a reload starts on Auto, like MaskToggle.
  const effRunOn = (t) => {
    const c = t && conns.find(x => x.id === t.conn);
    const reps = (isSuper && c && c.replicas) || [];
    const r = t && t.runOn;
    if (!r || !reps.length) return null;
    if (r.mode === 'primary') return r;
    const rep = r.mode === 'replica' && r.conn === t.conn && reps.find(x => x.id === r.replicaId);
    return rep ? { ...r, name: rep.name } : null;
  };
  // A replica belongs to the connection it was picked on: re-pointing the tab
  // drops it for good (switching back does not bring it back). Primary stays.
  useEffect(() => {
    const stale = (x) => x.runOn && x.runOn.mode === 'replica' && x.runOn.conn !== x.conn;
    if (tabs.some(stale)) setTabs(ts => ts.map(x => stale(x) ? { ...x, runOn: null } : x));
  }, [tabs]);

  const applyStatus = async (id, qid, sres) => {
    // A forced run says so in Messages, from `ranOn` — the server keeps its own
    // line for Auto and adds none for a chosen node. Placed before the closing
    // "Completed" so it reads in the order it happened.
    const msgs = (sres.messages || []).slice();
    const ranLine = qhRanOnLine(sres.ranOn);
    if (ranLine) {
      const at = sres.status === 'done' && msgs.length ? msgs.length - 1 : msgs.length;
      // The one-list Messages tab shows it on the Started row (step + detail).
      msgs.splice(at, 0, { kind: 'info', text: ranLine, time: (msgs[at] || msgs[at - 1] || {}).time || nowTime(), step: 'started', detail: true });
    }
    // The first line says how the server classified the request (G-07).
    const clsLine = qhClassifiedLine(sres.classification);
    // The one-list Messages tab names the tier in its head, so the line is tagged.
    if (clsLine) msgs.unshift({ kind: 'info', text: clsLine, time: (msgs[0] || {}).time || nowTime(), step: 'classified' });
    // `outcome` (withdrawn, expired, denied, changes_requested, null) and
    // `expiresAt` ride on the status payload. The server words a withdrawal and
    // an expiry with the same generic line, so the UI words each from `outcome`.
    setTabs(ts => ts.map(x => x.id === id ? {
      ...x, status: sres.status, awaitingDba: !!sres.awaitingDba, runMs: sres.runMs,
      messages: qhOutcomeMessages(msgs, sres.outcome || null), audit: sres.audit || [],
      ranOn: sres.ranOn || null, outcome: sres.outcome || null, expiresAt: sres.expiresAt || null,
      timeline: Array.isArray(sres.timeline) ? sres.timeline : null,
      // The database error, admins only (null for everybody else).
      dbError: typeof sres.dbError === 'string' && sres.dbError ? sres.dbError : null,
      classification: sres.classification || null,
      rowCount: typeof sres.rowCount === 'number' ? sres.rowCount : null,
    } : x));
    // A run that took at least the chosen time (qhLongRunNotice) ends with a
    // toast. A hidden page also gets a browser notification when the bell
    // switch is on. A click on it opens the tab.
    const qkey = String(qid);
    if (sres.status !== 'done' && sres.status !== 'failed' && sres.status !== 'rejected') liveRuns.current.add(qkey);
    else if (liveRuns.current.delete(qkey)) {
      const own = (tabsNow.current || []).find(x => x.id === id);
      const note = qhLongRunNotice({ status: sres.status, runMs: sres.runMs, rowCount: sres.rowCount, name: own && own.name, awaitingDba: !!sres.awaitingDba }, qhLongRunLoad());
      if (note) {
        pushToast(note.text, sres.status === 'failed' ? 'err' : null);
        qhRaiseRunNotif(note, { Ctor: window.Notification, hidden: document.hidden, on: qhBrowserNotifStored(), tag: 'qh-run-' + qkey,
          onClick: () => { setView('dev'); setActiveId(id); } });
      }
    }
    if (sres.scheduledFor && sres.status !== 'running' && sres.status !== 'done'
        && new Date(sres.scheduledFor) > new Date()) { setResTab('messages'); return true; }
    if (sres.status === 'done' || sres.status === 'failed' || sres.status === 'rejected') {
      refreshHistory();
      if (sres.status === 'done') {
        try {
          const res = await qhApi.result(qid);
          // A new result is the default view again, also over a pinned result.
          setTabs(ts => ts.map(x => x.id === id ? { ...x, result: res, pinShown: null } : x));
          // No grid to look at: open Messages, which holds what the run said.
          setResTab(qhTabAfterResult(res));
        } catch (e) { setResTab('messages'); }
      } else {
        // A request that ended with a known outcome shows its card in Results (what
        // happened, and "Edit and resubmit" for changes requested). Messages holds
        // the DBA's note. Any other end opens Messages, as before.
        setResTab(sres.status === 'rejected' && qhOutcomeInfo(sres.outcome) ? 'results' : 'messages');
      }
      return true;
    }
    return false;
  };

  // One status read. The tracker keeps what the poll delay needs: the failures
  // in a row and the last status. 401, 403 and 404 end the tracking: a signed-
  // out session, or a request this person cannot see or that is gone.
  const refreshOnce = async (id, qid) => {
    let sres;
    try { sres = await qhApi.status(qid); }
    catch (e) {
      if (e.status === 401 || e.status === 403 || e.status === 404) { stopTrack(id); return; }
      const tr = trackers.current[id];
      if (tr) tr.failures = Math.min((tr.failures || 0) + 1, 6);
      return;
    }
    const tr = trackers.current[id];
    if (tr) { tr.failures = 0; tr.status = sres.status; tr.createdAt = sres.createdAt || sres.submittedAt || null; }
    try { if (await applyStatus(id, qid, sres)) stopTrack(id); } catch (e) { /* the next poll reads it again */ }
  };
  // The poll loop: one read, then a timer with the delay that qhPollDelay
  // gives. The loop ends when the tracker goes (stopTrack, or a new track()),
  // and pauses while the browser tab is hidden.
  const pollTick = async (id, qid) => {
    const tr = trackers.current[id];
    if (!tr || !tr.polling) return;
    tr.timer = null;
    if (document.visibilityState === 'hidden') return;
    tr.inFlight = true;
    await refreshOnce(id, qid);
    tr.inFlight = false;
    if (trackers.current[id] !== tr || !tr.polling || document.visibilityState === 'hidden') return;
    tr.timer = setTimeout(() => pollTick(id, qid), qhPollDelay(tr));
  };
  const startPolling = (id, qid) => {
    const tr = trackers.current[id] || (trackers.current[id] = {});
    if (tr.polling) return;
    Object.assign(tr, { polling: true, startedAt: Date.now(), failures: tr.failures || 0, timer: null, inFlight: false,
                        tick: () => pollTick(id, qid) });
    tr.timer = setTimeout(() => pollTick(id, qid), qhPollDelay(tr));
  };
  const track = (id, qid) => {
    stopTrack(id);
    refreshOnce(id, qid);
    let opened = false, ws;
    // DESIGN MOCK: no server, so there is no /stream socket to open — go
    // straight to polling instead of failing a WebSocket first. The served app
    // never sets QH_MOCK, so it keeps the stream-with-poll-fallback path.
    if (window.QH_MOCK) { startPolling(id, qid); return; }
    try {
      const proto = location.protocol === 'https:' ? 'wss' : 'ws';
      ws = new WebSocket(proto + '://' + location.host + API_BASE + '/queries/' + qid + '/stream');
    } catch (e) { startPolling(id, qid); return; }
    (trackers.current[id] || (trackers.current[id] = {})).ws = ws;
    const fallback = setTimeout(() => { if (!opened) { try { ws.close(); } catch (e) {} startPolling(id, qid); } }, 3000);
    ws.onopen = () => { opened = true; };
    ws.onmessage = () => { refreshOnce(id, qid); };
    ws.onclose = () => { clearTimeout(fallback); if (trackers.current[id]) startPolling(id, qid); };
    ws.onerror = () => { try { ws.close(); } catch (e) {} };
  };

  const submitToServer = async (id, runAtISO, sqlOverride, opts) => {
    const cur = tabs.find(x => x.id === id);
    if (!cur) return;
    // Refuse locally when the tab's target is not in the payload at all. The
    // server would refuse too, but a round trip to be told what the strip above
    // the editor already says is not information.
    if (conns.length > 0 && cur.conn && !conns.find(c => c.id === cur.conn)) {
      pushToast('That target is not available to you — pick another one to run this query.');
      return;
    }
    const o = opts || {};
    // Parameters (:id, ${id}, {{id}}): ask for their values first. Nothing is
    // sent and the tab does not change. Continue calls this again with the
    // final SQL and paramsDone, so the server and the approver see only that.
    if (askParams && !o.paramsDone) {
      const pText = sqlOverride || cur.sql;
      const pEngine = engineOf(cur.conn);
      const pFound = qhFindParams(pText, pEngine);
      if (pFound.length) {
        setParamAsk({ id, runAtISO: runAtISO || null, text: pText, opts: o, names: qhParamNames(pFound), engineId: pEngine, targetKey: qhTargetKey(cur) });
        return;
      }
    }
    // The server refuses this too (400); saying it here spares the round trip,
    // and F5/F8 reach this without passing the disabled button.
    const ro = effRunOn(cur);
    if (ro && ro.mode === 'replica' && qhClassify(sqlOverride || cur.sql).tier !== 'RO') {
      pushToast('A replica runs read-only statements only — switch Runs on to Auto or Primary, or make the statement read-only.');
      return;
    }
    // The default schema of the tab. Sent for PostgreSQL only: the server
    // refuses it on other engines.
    const defSchema = qhTabDefaultSchema(conns.find(c => c.id === cur.conn), cur.schema);
    setResTab('messages');
    // `pins` stay: a run replaces only the live result. `pinShown` goes, so
    // the new run is on screen.
    patch(id, { status: 'pending', result: null, pinShown: null, ranOn: null, outcome: null, expiresAt: null, submittedAt: new Date().toISOString(),
      messages: [{ kind: 'info', text: 'Submitting to QueryHub…', time: nowTime() }] });
    try {
      const r = await qhApi.submit({
        connectionId: cur.conn, databaseId: cur.db, sql: sqlOverride || cur.sql,
        name: cur.name, justification: cur.justification || null,
        schedule: runAtISO ? { runAt: runAtISO } : null,
        // Super-admin, this tab, this request: bring PII back as real values.
        // Sent only while it is on, and never by anyone else — a non-super-admin
        // request carrying it is answered 403, and that server check is the gate.
        ...(cur.unmasked ? { unmasked: true } : null),
        // The SQL of this tab came from the AI assistant. A mark for the
        // approver. The server keeps it only while the assistant is on.
        ...(cur.aiAssisted ? { aiAssisted: true } : null),
        // Unqualified names resolve to this schema first. Sent only when set.
        ...(defSchema ? { defaultSchema: defSchema } : null),
        // The person ticked "Also send the result to Slack".
        ...(toSlackOn ? { resultToSlack: true } : null),
        // Where it runs — sent only when the tab left Auto, spread-first like
        // `unmasked`. replicaId always rides with a replica, one or several.
        ...(ro && ro.mode === 'primary' ? { runOn: 'primary' } : null),
        ...(ro && ro.mode === 'replica' ? { runOn: 'replica', replicaId: ro.replicaId } : null),
        // Set only by the destructive-statement confirm, which re-sends this same
        // request unchanged apart from this one flag.
        ...(o.confirmed ? { confirmed: true } : null),
        // The id this tab has shown since it opened. The server takes it over
        // when it is still ours to take; a draft that expired gets a fresh id
        // instead, which is why qid below comes from the RESPONSE, not from here.
        draftId: cur.reqId || null,
        // The session of this tab: a super-admin's PostgreSQL runs of one tab
        // share one server connection, so a temp table or a SET stays for the
        // next run. The server ignores it for anyone else and for a schedule.
        ...(runAtISO ? null : { sessionKey: qhSessionKey(id) }),
      });
      // `ranSql` and `ranDb` are the text and the database that ran. "Generate
      // script as" in Results reads the table and its key from them.
      patch(id, { qid: r.id, reqId: r.id, status: r.status, ranUnmasked: !!cur.unmasked, ranConn: cur.conn, expired: null,
        ranSql: sqlOverride || cur.sql, ranDb: cur.db, ranSchema: defSchema,
        // The server's own time of the submit, when it sends one (the local clock was set above).
        ...(r.createdAt ? { submittedAt: r.createdAt } : null) });
      if (cur.justification) setReasons(rs => qhSaveReason(rs, cur.justification));
      // A request that waits for a DBA shows its amber card in Results, and the
      // history list is read again so the Waiting group in the sidebar has it.
      if (r.status === 'pending') { setResTab('results'); refreshHistory(); }
      track(id, r.id);
    } catch (e) {
      // A 409 carrying reasons is not a failure — it is the server asking before
      // it runs something irreversible. Nothing ran, so the tab goes back to how
      // it was and the question is put to the user in the server's own words.
      // qhConfirmReasons is what tells this apart from a duplicate-request 409.
      const reasons = qhConfirmReasons(e);
      if (reasons) {
        const c2 = conns.find(c => c.id === cur.conn);
        const d2 = c2 && c2.databases.find(d => d.id === cur.db);
        patch(id, { status: null,
          messages: [{ kind: 'info', text: 'Confirm to continue. Nothing ran.', time: nowTime() }] });
        setConfirmRun({ id, runAtISO: runAtISO || null, sqlOverride: sqlOverride || null, reasons, targetKey: qhTargetKey(cur),
          target: (c2 ? c2.name : cur.conn) + ' / ' + (d2 ? d2.name : cur.db),
          env: c2 ? c2.env : null, tier: qhClassify(sqlOverride || cur.sql).tier, scheduled: !!runAtISO,
          // The statement and the connection, for the echo and the target chip in the dialog.
          sql: sqlOverride || cur.sql, conn: c2 || null });
        return;
      }
      // A lapsed grant is a STATE, not a failure toast: `403 access_expired`
      // carries `expiredOn` as a field (CODE brief 2026-08-21 (b)), so the tab
      // can name the date and offer the one thing the reader wants — the access
      // back. It reads the CODE and never the sentence: the last time this file
      // matched on wording, a duplicate was mistaken for the confirm prompt and
      // re-sent with confirmed:true.
      if (e && e.code === 'access_expired') {
        patch(id, { status: null, expired: { on: e.expiredOn || null, message: e.message || null, conn: cur.conn, db: cur.db },
          messages: [{ kind: 'err', text: e.message || 'Your access to this target ended.', time: nowTime() }] });
        return;
      }
      patch(id, { status: null,
        messages: [{ kind: 'err', text: e.message || 'Submit failed.', time: nowTime() }] });
      setResTab('messages');
    }
  };

  // Reach statements 2..N of a multi-statement run. One request, one set of rows
  // on the server — only WHICH stored table is fetched changes, so this is a
  // fetch and not a re-run (re-running would ask a person to approve twice).
  const pickStatement = async (n) => {
    if (!tab.qid || n < 1) return;
    try {
      const res = await qhApi.result(tab.qid, n);
      patch(activeId, { result: res, pinShown: null });
      setResTab('results');
    } catch (e) { pushToast((e && e.message) || 'Could not load that result.'); }
  };

  // Pinned results (2026-12-10). `tab.pins` is stored in the workspace (request
  // id, statement, label). `tab.pinShown` is the pin on screen: { key, result,
  // error }. It is not stored. The rows come from qhApi.result, the path that
  // pickStatement uses, so masking is the same as for the live result.
  const pinLive = () => {
    const res = tab && tab.result;
    if (!res || res.kind !== 'table' || !tab.qid) return;
    const pin = qhPinFrom({ reqId: tab.qid, result: res, sql: tab.ranSql, conn: tab.ranConn || tab.conn,
      db: tab.ranDb || tab.db, unmasked: resUnmasked, at: tab.submittedAt || null });
    const out = qhPinsAdd(tab.pins, pin);
    if (!out.added) { pushToast('This result is already pinned.'); return; }
    patch(activeId, { pins: out.pins });
    pushToast(out.dropped
      ? 'Pinned. A tab keeps ' + QH_PIN_MAX + ' pins, so the oldest pin is removed: ' + qhPinLabel(out.dropped) + '.'
      : 'Pinned. The next run does not replace it.');
  };
  const showPin = async (key) => {
    const tid = activeId;
    if (!key) { patch(tid, { pinShown: null }); return; }
    const pin = qhPinsClean(tab.pins).find(p => qhPinKey(p) === key);
    if (!pin) return;
    patch(tid, { pinShown: { key, result: null, error: null } });
    setResTab('results');
    // Write the answer only while the same pin is still on screen.
    const put = (v) => setTabs(ts => ts.map(x => x.id === tid && x.pinShown && x.pinShown.key === key ? { ...x, pinShown: { key, ...v } } : x));
    try {
      const res = await qhApi.result(pin.reqId, pin.statement);
      put({ result: res, error: null });
    } catch (e) {
      put({ result: null, error: qhPinGone(e) ? 'gone' : ((e && e.message) || 'Could not load the pinned result.') });
    }
  };
  const unpin = (key) => patch(activeId, { pins: qhPinsRemove(tab.pins, key),
    ...(tab.pinShown && tab.pinShown.key === key ? { pinShown: null } : null) });
  // Latest stepper for the keyboard handler above. Null unless there is a second
  // statement, which is what keeps that keystroke from being taken for nothing.
  stepStmtRef.current = (tab && !tab.kind && tab.result && tab.result.statementCount > 1)
    ? (d) => {
        const n = (tab.result.statement || 1) + d;
        if (n >= 1 && n <= tab.result.statementCount) pickStatement(n);
      }
    : null;

  // EXPLAIN preview (read-only, no execution). Server plans a single RO
  // statement and returns the plan + risk hints; we show them in the Plan tab.
  const explain = async () => {
    if (!judged.text.trim() || busy || !tab.conn) return;
    if (!['RO', 'RW'].includes(classify.tier)) { pushToast('Plan preview is for read-only or read-write queries (not DDL).'); return; }
    try {
      // The tab's default schema goes along, so the plan resolves names as a run would.
      const planSchema = qhTabDefaultSchema(conn, tab.schema);
      const view = await qhApi.explain({ connectionId: tab.conn, databaseId: tab.db, sql: judged.text.trim(),
        ...(planSchema ? { defaultSchema: planSchema } : null) });
      patch(activeId, { plan: view, planScope: qhPlanScope(tab.conn, tab.db, planSchema) });
      setResTab('plan');
    } catch (e) { pushToast((e && e.message) || 'Could not preview the plan.'); }
  };

  // Stop a query that is running on the database right now. The server signals
  // the actual backend, escalating from a cancel to closing the connection —
  // necessary, because a database blocked writing results to a slow client
  // ignores a plain cancel (measured: a 300s statement timeout was still
  // running at 578s, and only a terminate ended it).
  //
  // The toast reports which of the two happened, because "cancelled" and "we
  // had to close the connection" are different facts and the second is worth
  // knowing. Status is left to the normal poll/stream to pick up, so the UI
  // never claims a stop the server did not confirm.
  const cancelRun = async () => {
    if (!tab.qid) return;
    try {
      const r = await qhApi.cancelRun(tab.qid);
      pushToast(r && r.message ? r.message : 'Stop requested.');
    } catch (e) {
      pushToast((e && e.message) || 'Could not stop the query.');
    }
  };

  // Reads the editor's current selection. SqlEditor fills this in; it is a
  // reader rather than a pushed value so Run always sees the live selection
  // (see the comment on selectionGetter in qh-editor.jsx).
  // Editor word wrap. A chrome preference like qh.treeview.v1 / qh.sidewidth.v1,
  // so it is deliberately NOT in the sign-out clear list: it says nothing about
  // the previous user's work. Off by default — SQL is written in lines, and a
  // wrapped line costs the one-line-one-number reading of the gutter.
  const [wrap, setWrap] = useState(() => { try { return localStorage.getItem('qh.wrap.v1') === '1'; } catch (e) { return false; } });
  useEffect(() => { try { localStorage.setItem('qh.wrap.v1', wrap ? '1' : '0'); } catch (e) {} }, [wrap]);
  // A blank line ends the statement for F8 and Shift+Alt+S (qhStatementAtBlank).
  // Off by default. A preference, like word wrap, so sign-out keeps it.
  const [blankStop, setBlankStop] = useState(() => { try { return localStorage.getItem('qh.f8blank.v1') === '1'; } catch (e) { return false; } });
  useEffect(() => { try { localStorage.setItem('qh.f8blank.v1', blankStop ? '1' : '0'); } catch (e) {} }, [blankStop]);
  const [fmtSig, setFmtSig] = useState(0);   // the Format button bumps it, SqlEditor formats
  // The split editor (CodeMirror plan PR-4). CodeMirror engine only: the same
  // pick as SqlEditor's (qhEditorEngine). The split is per tab and in memory,
  // as the bookmarks are: a tab that had it shows it again when it comes back,
  // and a reload starts with one pane. The direction is per browser
  // (qh.splitdir.v1, out of QH_PREFS_SYNC_KEYS). The editor keeps the size.
  const [splitAble] = useState(() => typeof window.qhEditorEngine === 'function' && window.qhEditorEngine() === 'cm6');
  const [splitIds, setSplitIds] = useState(() => new Set());
  const [splitDir, setSplitDir] = useState(() => (typeof window.qhSplitDirLoad === 'function' ? window.qhSplitDirLoad() : 'v'));
  useEffect(() => { if (typeof window.qhSplitDirSave === 'function') window.qhSplitDirSave(splitDir); }, [splitDir]);
  const toggleSplit = (id) => setSplitIds((s) => {
    const n = new Set(s);
    if (n.has(id)) n.delete(id); else n.add(id);
    return n;
  });
  // A closed tab loses its split.
  useEffect(() => {
    setSplitIds((s) => {
      if (!s.size) return s;
      const ids = new Set(tabs.map(x => x.id));
      const n = new Set(Array.from(s).filter(id => ids.has(id)));
      return n.size === s.size ? s : n;
    });
  }, [tabs]);
  const splitKeyRef = useRef(null);
  // A query tab only: a page tab (home, What's new, reports) has no editor.
  const splitTab = splitAble && tab && !tab.kind ? tab.id : null;
  splitKeyRef.current = splitTab ? () => toggleSplit(splitTab) : null;

  // Destructive-statement confirmation. The server answers a DROP / TRUNCATE /
  // unqualified UPDATE with a question instead of running it; confirming re-sends
  // the identical request with confirmed:true, and cancelling sends nothing at all
  // — the SQL stays exactly where it is, untouched.
  const [confirmRun, setConfirmRun] = useState(null);
  const confirmRunGo = () => {
    const c = confirmRun; if (!c) return;
    setConfirmRun(null);
    // The confirm named one target. A tab that moved since then is not re-sent.
    const now = tabs.find(x => x.id === c.id);
    if (!now || qhTargetKey(now) !== c.targetKey) { pushToast('The target of this tab changed. Nothing was sent. Run it again.'); return; }
    // The text was final already: the parameter dialog does not open again.
    submitToServer(c.id, c.runAtISO, c.sqlOverride, { confirmed: true, paramsDone: true });
  };
  // The parameter dialog. Continue keeps the values in memory for this tab and
  // sends the final SQL. Cancel sends nothing and leaves the tab as it was.
  const paramAskGo = (values, finalSql) => {
    const a = paramAsk; if (!a) return;
    // The tab can move to another target while the dialog is open (another
    // window). Continue never sends to a target the person did not see.
    const now = tabs.find(x => x.id === a.id);
    if (!now || qhTargetKey(now) !== a.targetKey) {
      setParamAsk(null);
      pushToast('The target of this tab changed. Nothing was sent. Run it again.');
      return;
    }
    paramVals.current[a.id] = values;
    setParamAsk(null);
    submitToServer(a.id, a.runAtISO, finalSql, { ...a.opts, paramsDone: true });
  };
  const paramAskCancel = () => { setParamAsk(null); };
  // Batch and fleet send one text per item and have no dialog.
  const paramsRefusal = (list) => {
    if (!askParams) return null;
    const hit = list.find(x => x && x.sql && qhFindParams(x.sql, engineOf(x.conn)).length);
    return hit ? 'Tab "' + hit.name + '" has parameters. Run it on its own to fill them in.' : null;
  };
  const confirmRunCancel = () => {
    const c = confirmRun; if (!c) return;
    setConfirmRun(null);
    patch(c.id, { messages: [{ kind: 'info', text: 'Not sent. You cancelled the confirmation. Your SQL did not change.', time: nowTime() }] });
  };

  const selGet = React.useRef(null);
  // A password QueryHub did not keep (CODE 2026-09-23 §5). The server refuses
  // such text with a 422; stopping here instead — the placeholder selected, so
  // typing replaces it — means that refusal is never how anyone finds out.
  const redactedIn = (sql) => qhRedactedAt(sql || '');
  const revealRedacted = () => {
    const at = redactedIn(tab.sql);
    if (at.length) setReveal({ start: at[0] + 1, end: at[0] + QH_REDACTED_LIT.length - 1, n: Date.now() });
    pushToast("This statement's password was hidden when QueryHub stored it. Type the password in again, then run it.");
  };
  const curSel = () => (selGet.current ? selGet.current() : '');

  // Run, F5, Ctrl+Enter and F8 show the blocker line at once, without the
  // typing pause.
  const [issueSig, setIssueSig] = useState(0);
  const primary = () => {
    setIssueSig(n => n + 1);
    // A selection always wins — see qhRunTarget for why, and for the case where
    // the selection has nothing runnable in it.
    const tgt = qhRunTarget(curSel(), tab.sql);
    if (tgt.kind === 'comments') { pushToast(QH_ONLY_COMMENTS); return; }
    if (tgt.kind === 'selection') { runSelection(tgt.sql); return; }
    if (killed) { pushToast('The kill switch is on. No query can run.'); return; }
    if (!tab.sql.trim() || busy || !tab.conn) return;
    if (redactedIn(tab.sql).length) { revealRedacted(); return; }
    if (tierExceedsGrant) { pushToast(classify.tier + ' exceeds your ' + dbTier + ' grant on this database.'); return; }
    // Run is never a no-op. A required reason that is still empty answers the
    // keystroke by taking focus and saying so — a disabled button would let
    // F5 do nothing at all, which is the one thing a shortcut must not do.
    if (needWhy && !why.trim()) { demandWhy(); return; }
    submitToServer(activeId);
  };

  // F8 — submit the selected text as a one-off (server runs it as its own query)
  const runSelection = (selText) => {
    setIssueSig(n => n + 1);
    if (busy || !tab.conn) return;
    const tgt = qhRunTarget(selText, '');
    if (tgt.kind === 'comments') { pushToast(QH_ONLY_COMMENTS); return; }
    if (tgt.kind !== 'selection') return;
    const t = tgt.sql;
    if (redactedIn(t).length) { revealRedacted(); return; }
    if (killed) { pushToast('The kill switch is on. No query can run.'); return; }
    if (needWhy && !why.trim()) { demandWhy(); return; }
    submitToServer(activeId, null, t);
  };

  // Fleet run: one SQL text on many (connection, database) pairs, one bundle.
  // Returns a promise: null on success, the server message on a refusal, so the
  // modal can show it and stay open. No tab per item: the fleet run tab shows
  // the state of every item, and "Open" there opens one item's result (M12c).
  const submitFleet = ({ pairs, onFailure, why: fleetWhy }) => {
    if (killed) { pushToast('The kill switch is on. No query can run.'); return Promise.resolve('The kill switch is on. No query can run.'); }
    if (redactedIn(tab.sql).length) {
      const m = 'This tab still has a hidden password. Type it in again before you submit.';
      pushToast(m); return Promise.resolve(m);
    }
    // The modal showed one tab state. A tab that changed under it (another
    // window moved its target, schema or SQL) is refused, not sent.
    if (fleetOpen && fleetOpen !== qhFleetTabKey(tab)) {
      const m = 'This tab changed while the window was open. Close the window and open it again.';
      pushToast(m); return Promise.resolve(m);
    }
    const pRefuse = paramsRefusal([tab]);
    if (pRefuse) { pushToast(pRefuse); return Promise.resolve(pRefuse); }
    const items = pairs.map(p => ({ connectionId: p.connectionId, databaseId: p.databaseId, sql: tab.sql }));
    const tabId = activeId;
    return qhApi.submitBatch({ items, justification: (fleetWhy || '').trim() || null, fleet: true, onFailure }).then(r => {
      setFleetOpen(false);
      const text = qhBundleTitle('fleet', String(r.bundleId)) + ' submitted: ' + items.length + ' databases. One approval covers all of them. Its tab shows each result.';
      patch(tabId, { messages: [...((tabs.find(t => t.id === tabId) || {}).messages || []), { kind: 'info', text, time: nowTime() }] });
      refreshHistory();
      if (fleetWhy) setReasons(rs => qhSaveReason(rs, fleetWhy));
      openBundle(r.bundleId, qhBundleTitle('fleet', String(r.bundleId)));
      pushToast(qhBundleTitle('fleet', String(r.bundleId)) + ' submitted for ' + items.length + ' databases.');
      return null;
    }, e => (e && e.message) || 'The run failed.');
  };

  const refreshScheduled = () => qhApi.scheduled().then(r => setScheduled((r.scheduled || []).map(s => ({
    ...s, when: s.when ? new Date(s.when).toLocaleString() : '' })))).catch(() => {});
  const schedule = (when) => {
    // The requirement can arrive WITH the schedule: an auto-approve grant may
    // expire before the run time, so a scheduled RW/DDL needs a reason even
    // when running it now would not. Ask inside the popup the user is looking
    // at rather than closing it and flashing a field behind their back.
    if (needWhySched && !why.trim()) { setWhyErr(true); return; }
    // Check the time BEFORE the popup closes, so a past time keeps the field.
    const iso = qhScheduleToISO(when);
    if (!iso) { pushToast('Select a date and time in the future.'); return; }
    setSchedOpen(false);
    submitToServer(activeId, iso);
    // The scheduled query now lives in `requests`; pull it into the panel once
    // the submit has landed.
    setTimeout(refreshScheduled, 800);
    const ro = effRunOn(tab);
    pushToast('Query scheduled for ' + when + ' — see the Scheduled panel.'
      + (ro ? ' It runs on ' + (ro.mode === 'primary' ? 'the primary' : ro.name) + ' if you are still a super-admin then.' : ''));
  };
  const cancelScheduled = (id) => {
    qhApi.cancelScheduledSrv(id).then(refreshScheduled).catch(() => {});
    setScheduled(list => list.filter(x => x.id !== id));
  };
  const openScheduled = (s) => { const f = freshTab({ name: s.name, autoName: true, sql: s.sql, conn: s.conn, db: s.db }); setTabs(ts => [...ts, f]); setActiveId(f.id); };

  // `view` is the grid's sorted and filtered view (ResultsPanel). The copy
  // actions use it, so they copy what the grid shows. The files come from the
  // server and keep the stored order.
  // A pinned result exports its own rows under its own request id.
  const exportResult = (format, view, pinned) => exportFrom(pinned ? { ...tab, result: pinned.result, qid: pinned.qid } : tab, format, view);
  const exportFrom = (tab, format, view) => {
    if (!tab.result || tab.result.kind !== 'table') return;
    const src = view && view.kind === 'table' ? view : tab.result;
    const cols = src.cols;
    const CAP = 5000;
    const n = Math.min(src.total, CAP);
    const capped = src.total > CAP;
    const rows = src.slice(0, n);
    const cell = (c, r) => { const v = r[c]; return v == null ? '' : v; };   // server results are already PII-masked
    const fname = (tab.name || 'query').replace(/\s+/g, '_');

    if (format === 'copy-csv' || format === 'copy-tsv') {
      const sep = format === 'copy-tsv' ? '\t' : ',';
      const q = format === 'copy-csv' ? (v => '"' + String(v).replace(/"/g, '""') + '"') : (v => String(v));
      const lines = [cols.map(q).join(sep)];
      for (const r of rows) lines.push(cols.map(c => q(cell(c, r))).join(sep));
      qhCopyText(lines.join('\n')).then(ok => pushToast(ok
        ? 'Copied ' + n.toLocaleString() + ' row' + (n > 1 ? 's' : '') + (capped ? ' (first ' + CAP.toLocaleString() + ')' : '') + ' as ' + (sep === '\t' ? 'TSV' : 'CSV') + '.'
        : 'Could not copy — the browser blocked clipboard access.'));
      return;
    }

    // CSV for Excel, JSON, Markdown and SQL INSERT: built by the server from the
    // stored, masked result. Needs the request id, so there is no client fallback.
    const shape = QH_RESULT_FORMATS[format];
    if (shape) {
      if (!tab.qid) { pushToast('This result has no request id yet. Try again in a moment.'); return; }
      const stN = tab.result && tab.result.statementCount > 1 ? tab.result.statement : undefined;
      const url = qhApi.resultFormatUrl(tab.qid, format, stN);
      const name = 'queryhub_result_' + tab.qid + (stN ? '_q' + stN : '') + '.' + shape.ext;
      if (shape.viaLink) {
        const a = document.createElement('a'); a.href = url; a.rel = 'noopener'; a.click();
        pushToast('Downloading full result as ' + shape.label + '…');
      } else {
        pushToast('Preparing ' + shape.label + '…');
        qhDownloadResultFile(url, name).then(r => pushToast(r.ok ? 'Downloaded ' + shape.label + '.' : r.message));
      }
      return;
    }

    // Full-result downloads stream from the server (ALL rows, already PII-
    // masked) — no 5,000-row cap. The client fallback below only runs if the
    // server request id is somehow absent.
    if ((format === 'csv' || format === 'xlsx') && tab.qid) {
      // Export follows the switcher: `?statement=N` when a multi-statement result
      // is showing. Without it the endpoint sends the WHOLE artefact — which for
      // xlsx was a zip going out under the Excel media type (CODE 2026-08-21 (d)).
      const stN = tab.result && tab.result.statementCount > 1 ? tab.result.statement : undefined;
      const url = format === 'xlsx' ? qhApi.resultXlsxUrl(tab.qid, stN) : qhApi.resultCsvUrl(tab.qid, stN);
      const a = document.createElement('a'); a.href = url; a.rel = 'noopener'; a.click();
      pushToast('Downloading full result as ' + (format === 'xlsx' ? 'Excel (.xlsx)' : 'CSV') + '…');
      return;
    }

    const dl = (blob, name) => { const a = document.createElement('a'); a.href = URL.createObjectURL(blob); a.download = name; a.click(); };
    if (format === 'xlsx') {
      const esc = s => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
      let xml = '<?xml version="1.0"?>\n<?mso-application progid="Excel.Sheet"?>\n<Workbook xmlns="urn:schemas-microsoft-com:office:spreadsheet" xmlns:ss="urn:schemas-microsoft-com:office:spreadsheet"><Worksheet ss:Name="' + esc((tab.name || 'Result').slice(0, 28)) + '"><Table>';
      xml += '<Row>' + cols.map(c => '<Cell><Data ss:Type="String">' + esc(c) + '</Data></Cell>').join('') + '</Row>';
      for (const r of rows) xml += '<Row>' + cols.map(c => { const v = cell(c, r); const num = /^-?\d+(\.\d+)?$/.test(String(v)); return '<Cell><Data ss:Type="' + (num ? 'Number' : 'String') + '">' + esc(v) + '</Data></Cell>'; }).join('') + '</Row>';
      xml += '</Table></Worksheet></Workbook>';
      dl(new Blob([xml], { type: 'application/vnd.ms-excel' }), fname + '.xls');
      if (capped) pushToast('Exported first ' + CAP.toLocaleString() + ' of ' + tab.result.total.toLocaleString() + ' rows.');
    } else {
      const esc = v => '"' + String(v).replace(/"/g, '""') + '"';
      const lines = [cols.join(',')];
      for (const r of rows) lines.push(cols.map(c => esc(cell(c, r))).join(','));
      dl(new Blob([lines.join('\n')], { type: 'text/csv' }), fname + '.csv');
      if (capped) pushToast('Exported first ' + CAP.toLocaleString() + ' of ' + tab.result.total.toLocaleString() + ' rows.');
    }
  };

  // resize results panel
  const drag = useRef(null);
  // The tallest the results may get: the grip's parent minus the action bar,
  // the grip and a strip of editor. The drag and the keyboard share it.
  const resMaxFor = (grip) => {
    const container = grip ? grip.parentElement : null;
    const ab = container ? container.querySelector('.qh-actionbar') : null;
    const abH = ab ? ab.offsetHeight : 0;
    const gripH = (grip && grip.offsetHeight) || 10;
    return Math.max(160, (container ? container.clientHeight : 800) - abH - gripH - 52);
  };
  const onDragStart = (e) => {
    const maxH = resMaxFor(e.currentTarget);
    drag.current = { y: e.clientY, h: resH, maxH };
    document.body.style.cursor = 'row-resize'; window.addEventListener('mousemove', onDragMove); window.addEventListener('mouseup', onDragEnd);
  };
  const onDragMove = (e) => { if (drag.current) setResH(Math.max(80, Math.min(drag.current.maxH, drag.current.h - (e.clientY - drag.current.y)))); };
  const onDragEnd = () => { drag.current = null; document.body.style.cursor = ''; window.removeEventListener('mousemove', onDragMove); window.removeEventListener('mouseup', onDragEnd); };
  // The grip is a keyboard separator too (WAI-ARIA window splitter).
  const onGripKey = (e) => {
    const next = qhResHeightKey(resH, e.key, resMaxFor(e.currentTarget));
    if (next == null) return;
    e.preventDefault();
    setResH(next);
  };
  const resMaxGuess = Math.max(resH, 160, (typeof window !== 'undefined' ? window.innerHeight : 800) - 320);

  // The CREATE script of one object in a new tab (2026-11-12, Devart B5).
  // `c` and `db` are the rows of the connection and the database. The server
  // reads it live and writes an audit row. The first line says where the
  // script comes from.
  const scriptCreate = (c, db, name) => {
    if (!c || !db || !name) return;
    qhApi.objectDdl(c.id, db.id, name).then(r => {
      const head = r.built
        ? '-- CREATE script of ' + r.kind + ' ' + r.name + ', built from the catalog. It has no grants, comments or storage options.\n'
        : '-- Definition of ' + r.kind + ' ' + r.name + ', as the server stores it.\n';
      const f = freshTab({ name: r.name + ' \u00b7 DDL', autoName: false, sql: head + r.ddl + '\n', conn: c.id, db: db.id });
      setTabs(ts => [...ts, f]); setActiveId(f.id); focusEditor();
    }).catch(e => pushToast((e && e.message) || 'QueryHub could not read the script. Try again.', 'err'));
  };
  // The same for the name at the editor's caret, on the tab's own database.
  // Go to definition of an object name (Devart G1): show its row in the
  // tree of the tab's database. A name the tree does not have gets a toast.
  const [treeReveal, setTreeReveal] = useState(null);
  const revealObjectHere = (name) => {
    const c = conns.find(x => x.id === tab.conn);
    const db = c && (c.databases || []).find(d => d.id === tab.db);
    const hit = db ? qhTreeObject(c, db, schemaCache[tab.conn + '/' + tab.db], name) : null;
    if (!hit) { pushToast('The tree has no table or view named ' + name + '.', 'err'); return; }
    setSideMode('conns');
    setTreeReveal({ connId: c.id, dbId: db.id, ...hit, n: Date.now() });
  };
  const scriptCreateHere = (name) => {
    const c = conns.find(x => x.id === tab.conn);
    const db = c && (c.databases || []).find(d => d.id === tab.db);
    if (!db) { pushToast('Pick a database for this tab first.', 'err'); return; }
    scriptCreate(c, db, name);
  };
  // The definition of one object on the tab's own database, for the editor's
  // ALTER template (Devart C3) and Convert EXEC to script (Devart C4). The
  // same route as Script as CREATE. A failure rejects with the server's
  // sentence, and the editor shows it.
  const fetchDdlHere = (name) => {
    const c = conns.find(x => x.id === tab.conn);
    const db = c && (c.databases || []).find(d => d.id === tab.db);
    if (!db) return Promise.reject(new Error('Pick a database for this tab first.'));
    return qhApi.objectDdl(c.id, db.id, name);
  };
  const openTable = (c, db, table, opts) => {
    const o = opts || {};
    const nm = o.mode === 'count' ? table + ' · count' : table;
    const f = freshTab({ name: nm, autoName: false, sql: qhSelectSql(c, db, table, o), conn: c.id, db: db.id });
    setTabs(ts => [...ts, f]); setActiveId(f.id); focusEditor();  };
  // Related rows of a result (2026-11-20, P2.9): a new tab on the active tab's
  // connection and database with the SQL. Nothing runs until the person runs it.
  const openSqlTab = (sql, name) => {
    // The rows came from where the result RAN, not from where the editor points now.
    const rt = qhResultTarget(tab);
    if (!sql || !rt.conn || !rt.db) return;
    const f = freshTab({ name: String(name || 'Related rows'), autoName: false, sql: sql + '\n', conn: rt.conn, db: rt.db, schema: rt.schema });
    setTabs(ts => [...ts, f]); setActiveId(f.id); focusEditor();
  };
  // A GRANT or REVOKE from the Roles and grants page: a new query tab on the
  // page's connection and database. Nothing runs. Run sends it to DDL approval.
  const openSqlOn = (o) => {
    if (!o || !o.sql || !o.conn || !o.db) return;
    const f = freshTab({ name: String(o.name || 'Grant'), autoName: false, sql: o.sql + '\n', conn: o.conn, db: o.db });
    setTabs(ts => [...ts, f]); setActiveId(f.id); focusEditor();
  };

  const [sideWidth, setSideWidth] = useState(() => { try { const n = parseInt(localStorage.getItem('qh.sidewidth.v1'), 10); return (n >= 224 && n <= 560) ? n : 264; } catch (e) { return 264; } });
  // The separator is a keyboard control too (WAI-ARIA window splitter).
  const onResizerKey = (e) => {
    const next = qhSideWidthKey(sideWidth, e.key, t.sidebarSide);
    if (next == null) return;
    e.preventDefault();
    setSideWidth(next);
  };
  useEffect(() => { try { localStorage.setItem('qh.sidewidth.v1', String(sideWidth)); } catch (e) {} }, [sideWidth]);
  // Double-click the resizer: size the sidebar to the widest row it is
  // showing. With 25-character server names and 65 databases, "the name does
  // not fit" often just wants the pane to be as wide as its content — one
  // gesture instead of a drag, the same one every file tree has. Rows are laid
  // out at their natural width for a single frame to be measured.
  const fitSidebar = () => {
    const body = document.querySelector('.qh-side .qh-side-body');
    if (!body) return;
    body.classList.add('qh-measuring');
    // Measure the ROWS, not the container: scrollWidth is never smaller than
    // the pane it is in, so reading it could only ever make the sidebar wider
    // (and did, 18px per double-click). The rows are laid out at max-content
    // for this one frame, so their own width is the honest number — which is
    // what lets the gesture SHRINK the pane, the case this is mostly for.
    // Only `.qh-tr`: a group header (FAVORITES / ALL DATABASES) is a full-width
    // block whose label is `flex: 1`, so it reports the pane back to us and
    // pins the answer to the current width. Its label is short anyway.
    let widest = 0;
    body.querySelectorAll('.qh-tr').forEach(el => { const w = el.getBoundingClientRect().width; if (w > widest) widest = w; });
    body.classList.remove('qh-measuring');
    if (!widest) return;
    setSideWidth(Math.max(224, Math.min(560, Math.round(widest + 16 + 12))));
  };
  const onResizerDown = (e) => {
    e.preventDefault();
    const startX = e.clientX, startW = sideWidth, side = t.sidebarSide;
    const move = (ev) => { const dx = ev.clientX - startX; const w = side === 'right' ? startW - dx : startW + dx; setSideWidth(Math.max(224, Math.min(560, Math.round(w)))); };
    const up = () => { document.removeEventListener('mousemove', move); document.removeEventListener('mouseup', up); document.body.style.cursor = ''; document.body.style.userSelect = ''; };
    document.addEventListener('mousemove', move); document.addEventListener('mouseup', up);
    document.body.style.cursor = 'col-resize'; document.body.style.userSelect = 'none';
  };
  const toggleSide = () => setTweak('hideSidebar', !t.hideSidebar);
  // Welcome → "Browse connections" (CODE 2026-09-23 (j) §4). The sidebar
  // already opens on Connections, so switching mode alone changed nothing on
  // screen: open it if hidden, switch, and put the caret in its search box.
  const [sideFocus, setSideFocus] = useState(0);
  const browseConnections = () => {
    if (t.hideSidebar) setTweak('hideSidebar', false);
    setSideMode('conns');
    setSideFocus(n => n + 1);
  };

  // §16: re-read the catalogue. The endpoint writes the snapshot synchronously
  // before it returns, so there is nothing to poll — but the client kept showing
  // the OLD one, which was the actual report ("the list doesn't update"). TWO
  // caches have to go: the per-database schema (columns/indexes) and the
  // connection payload, which is where the tree's table LIST comes from.
  // `dbName` refreshes ONE database instead of re-reading the other eleven.
  const [schemaBusy, setSchemaBusy] = useState(false);
  const refreshSchema = async (connId, dbName) => {
    if (!connId || schemaBusy) return;
    setSchemaBusy(true);
    pushToast(dbName ? 'Refreshing ' + connId + '/' + dbName + '…' : 'Refreshing ' + connId + '…');
    try {
      const r = await qhApi.adminSchemaRefresh(connId, dbName || undefined);
      const c = conns.find(x => x.id === connId);
      // force=true, because loadSchema returns early while an entry is inside
      // its TTL — which after a refresh is exactly the stale entry we mean.
      (c ? (c.databases || []) : []).filter(d => !dbName || d.name === dbName)
        .forEach(d => loadSchema(connId, d.id, true));
      const res = await qhApi.connections();
      setConns(res.connections || []);
      const n = r && r.tables != null ? r.tables : null;
      pushToast('Schema refreshed · ' + (dbName ? connId + '/' + dbName : connId) + (n != null ? ' · ' + qhCount(n, 'table') : ''));
    } catch (e) {
      pushToast((e && e.message) || 'Schema refresh failed.');
    } finally { setSchemaBusy(false); }
  };

  // "Reload catalog", for every role: read QueryHub's copy of the catalog
  // again, the schema of one database (or of every database of the server
  // that this page already loaded) and the connection list. Nothing reaches
  // the target. "Refresh schema" above reads the target first, admins only.
  const reloadCatalog = async (connId, dbName) => {
    const c = conns.find(x => x.id === connId);
    if (!c) return;
    (c.databases || []).filter(d => (dbName ? d.name === dbName : !!schemaCache[connId + '/' + d.id]))
      .forEach(d => loadSchema(connId, d.id, true));
    try {
      const res = await qhApi.connections();
      setConns(res.connections || []);
      pushToast('Catalog reloaded · ' + connId + (dbName ? '/' + dbName : ''));
    } catch (e) {
      pushToast((e && e.message) || 'Catalog reload failed.');
    }
  };

  // Declared ABOVE sideEl, which calls it (Babel's var hoisting leaves it undefined otherwise).
  const isAdminUser = !!user && (user.role === 'dba' || user.role === 'super');
  // The same number as the Requests and approvals badge (2026-12-07).
  const adminWaiting = qhInboxCount(admin);
  const modeEntry = (where) => isAdminUser ? <ModeEntry where={where} setView={setView} pendingCount={adminWaiting} /> : null;
  // A bell item opens its subject (2026-10-24). `qhNotifSubject` reads it from the
  // notification id. A request opens its tab or the History list. An admin item
  // opens #admin/<section>, which pushes a history entry, so Back returns here.
  const openSubject = (sub) => {
    if (!sub) return;
    if (sub.kind === 'request') openRequest(sub.id);
    else if (sub.kind === 'admin' && isAdminUser) { window.location.hash = '#admin/' + sub.section; setView('admin'); }
  };
  const sideEl = !t.hideSidebar && (
    <Sidebar modeEntry={modeEntry('side')} focusSearch={sideFocus} mode={sideMode} setMode={setSideMode} conns={conns} connsLoading={connsLoading} schemaCache={schemaCache} onLoadSchema={loadSchema} rolesCache={rolesCache} onLoadRoles={loadRoles}
      canRefresh={!!(user && user.role !== 'developer')} onRefreshSchema={refreshSchema}
      onReloadCatalog={reloadCatalog} hiddenDbs={hiddenDbs} onToggleHiddenDb={toggleHiddenDb}
      // With `probe` it only answers whether the menu shows "Import data".
      onImportData={user && user.canImport ? ((c, db, probe) => (probe ? qhImportCanShow(user, c, db) : setImportFor({ c, db }))) : undefined}
      onToast={pushToast}
      active={{ conn: tab.conn, db: tab.db }} onPick={pickDb} bindOnClick={bindOnClick}
      saved={savedList} onLoadSaved={loadSaved} onInsertSaved={insertSaved} onDeleteSaved={deleteSaved} onInsertText={insertTreeName}
      snippets={userSnippets} canDeleteShared={canDelShared} onSaveSnippet={saveEditorSnippet} onDeleteSnippet={deleteEditorSnippet}
      sessions={sessions} onSaveSession={() => setSessionModal(true)} onRestoreSession={restoreSession} onDeleteSession={deleteSession}
      scheduled={scheduled} onOpenScheduled={openScheduled} onCancelScheduled={cancelScheduled}
      history={history} onLoadHistory={openHistoryRun} onCopyHistory={loadHistory} pending={pendingReqs} onOpenPending={openPending} onResubmit={resubmitFrom} histFocus={histFocus}
      onOpenBundle={(id) => openBundle(id)}
      width={sideWidth} onResizerDown={onResizerDown} onResizerFit={fitSidebar} onResizerKey={onResizerKey}
      onRequestEndpoint={() => setReqOpen(true)} onRequestAuto={() => setAutoReqOpen(true)} onOpenTable={openTable} onScriptCreate={scriptCreate} onOpenReports={openReports} revealTable={treeReveal} onNewQuery={newQueryOn} onNewTab={newTab}
      onOpenSqlFile={openSqlFile} onDownloadSql={() => requestDownloadSql(activeId)} canDownloadSql={activeHasSql} isSuper={isSuper}
      onOpenRoles={isSuper ? openRoles : undefined} />
  );

  // The modal stays open on a refusal (it names the field), so this RETURNS the
  // promise and only closes on success.
  const submitAutoRequest = (req, label) => qhApi.requestAutoApprove(req).then(() => {
    setAutoReqOpen(false);
    pushToast('Requested ' + req.tier + ' auto-approve on ' + req.connectionId + '/' + req.databaseId + ' for ' + (label || (req.days ? req.days + (req.days === 1 ? ' day' : ' days') : Math.round((req.windowMinutes || 0) / 60) + 'h')) + '. You will get a DM when a DBA decides.');
  });

  // The dialog stays open and shows the outcome: the request id, the server's
  // warning, or the error under the form with the typed reason kept. So this
  // RETURNS the promise, like submitAutoRequest, and closes nothing.
  //
  // `connectionId` is the picked row, and the server treats it as
  // AUTHORITATIVE (CODE brief 2026-08-22 §2): unknown or disabled → 404, a
  // database not on it → 400 `unknown_database`, and no fallback to the free
  // text — falling back is what produced requests nobody could resolve.
  // `server` is still sent on both routes: it stays required, so every
  // client keeps one field to display.
  const submitRequest = (req) => qhApi.requestEndpoint({ connectionId: req.connectionId || null, server: req.server, database: req.database, allDatabases: !!req.allDatabases, tier: req.tier, reason: req.reason });
  const submitFeedback = (fb) => {
    // Backend (live): POST /api/feedback { type, subject, details, severity } (context — view, user,
    // browser/app version — attached server-side from the session). Records to the audit log + DMs admins.
    setFeedbackOpen(false);
    qhApi.feedback({ type: fb.type, subject: fb.subject, details: fb.details, severity: fb.severity || undefined, view })
      .then(() => pushToast(fb.type === 'bug' ? 'Bug report sent to the QueryHub team — thank you!' : 'Feedback sent to the QueryHub team — thank you!'))
      .catch((e) => pushToast((e && e.message) || 'Could not send feedback — please try again.'));
  };

  // Until /me answers, the session state is not known. A signed-in person must
  // not see the sign-in card for that moment, so show a loader on the same
  // background instead.
  if (!authChecked) return <div className="qh-login" role="status"><span className="qh-spin dark" /><span className="qh-sr-only">Loading QueryHub</span></div>;
  if (!user) return <LoginScreen onSignedIn={signIn} brand={t.brand} />;
  // A local account flagged must_change_pw is blocked until it sets a new
  // one (server also rejects submits with 403 password_change_required).
  if (user.mustChangePassword) return <ChangePasswordScreen forced />;

  return (
    <div className="qh-root">
      {pwOpen && <ChangePasswordScreen onCancel={() => setPwOpen(false)} />}
      <TopChrome resolvedDark={resolvedDark} theme={t.theme} setTheme={(v) => setTweak('theme', v)} user={user} onSignOut={signOut} onForgetWorkspace={wsSyncOn ? forgetServerWorkspace : null}
        onChangePassword={() => setPwOpen(true)} slackEnabled={slackOn}
        view={view} onGoHome={goHome} role={(user && user.role) || 'developer'} lastSync={lastSync} onFeedback={() => setFeedbackOpen(true)} onWhatsNew={openWhatsNew} unseenNews={unseenNews} onDismissNews={markNewsSeen} onOpenSubject={openSubject} isAdminUser={isAdminUser} />

      {/* The editor ↔ admin switch sits at the head of the left column (CODE
          2026-09-23 (j) §3; see ModeEntry). */}
      {view === 'admin' && <AdminPanel st={admin} user={user} modeEntry={modeEntry('admin')} onOpenSql={openAdminSql} />}

      {killed && view === 'dev' && (
        <div className="qh-killbanner">
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><circle cx="12" cy="12" r="9"/><path d="M15 9l-6 6M9 9l6 6"/></svg>
          Query execution is paused fleet-wide by <b>{admin.killSwitch.by || 'an admin'}</b>{admin.killSwitch.message ? ' — ' + admin.killSwitch.message : ''} (kill switch). Submitting is disabled until it's released.
        </div>
      )}

      <EmergencyBar user={user} isSuper={isSuper} onToast={pushToast} onChange={refreshVerdict}
        waits={view === 'dev' && !!(server && !server.blocked && server.tier !== 'RO' && !server.willAutoApprove)}
        note={view === 'dev' && server ? server.note : null} />

      {view === 'dev' && (
      <div className={'qh-main side-' + t.sidebarSide}>
        {t.sidebarSide === 'left' && sideEl}

        <div className="qh-work">
          {devLoadError && (
            <div className="qh-load-error" role="alert" style={{ margin: '10px 14px 4px' }}>
              <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M10.3 3.9 1.8 18a2 2 0 001.7 3h17a2 2 0 001.7-3L14.7 3.9a2 2 0 00-3.4 0z"/><path d="M12 9v4M12 17h.01"/></svg>
              <span>Couldn't load your workspace data (connections, saved, history). Check your connection and try again.</span>
              <button className="qh-btn qh-btn-primary qh-btn-sm" onClick={reloadDev}>Retry</button>
            </div>
          )}
          <div className="qh-worktop">
            {t.hideSidebar && modeEntry('compact')}
            <button className="qh-side-toggle" onClick={toggleSide} title={t.hideSidebar ? 'Show sidebar' : 'Hide sidebar'} aria-label={t.hideSidebar ? 'Show sidebar' : 'Hide sidebar'}>
              {t.hideSidebar
                ? <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><rect x="3" y="4" width="18" height="16" rx="2"/><path d="M9 4v16"/><path d="M13.5 9l3 3-3 3"/></svg>
                : <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><rect x="3" y="4" width="18" height="16" rx="2"/><path d="M9 4v16"/><path d="M16.5 9l-3 3 3 3"/></svg>}
            </button>
            <EditorTabs tabs={tabsForBar} activeId={activeId} onSelect={selectTab} onClose={(id) => requestClose('one', id)} onNew={newTab}
              wrap={wrap} onToggleWrap={() => setWrap(w => !w)} blankStop={blankStop} onToggleBlankStop={() => setBlankStop(v => !v)}
              askParams={askParams} onToggleAskParams={() => setAskParams(v => !v)} lint={lint} onToggleLint={() => setLint(v => !v)} lintCount={lintRanges.length} onFormat={() => setFmtSig(n => n + 1)} fmtEngine={editorEngine}
              onCloseOthers={(id) => requestClose('others', id)} onCloseRight={(id) => requestClose('right', id)} onCloseAll={() => requestClose('all', activeId)} onDuplicate={duplicateTab} onRename={renameTab} onCopySql={copyTabSql} onDownloadSql={requestDownloadSql} onReorder={reorderTabs}
              onAi={aiStatus.enabled && aiConnAllowed && !tab.kind ? () => setAiOpen(o => !o) : null} aiOpen={aiOpen}
              split={!!splitTab && splitIds.has(splitTab)} splitDir={splitDir} onSplitDir={setSplitDir}
              onToggleSplit={splitTab ? () => toggleSplit(splitTab) : null} />
          </div>

          {isWelcome ? (
            <HomeScreen user={user} loading={devLoading} openTabs={queryTabsForBar} slackEnabled={slackOn}
              onFocusTab={(id) => { if (id) setActiveId(id); else newTab(); }}
              onNewQuery={newTab}
              onSaveSession={() => setSessionModal(true)}
              sessions={sessions} onRestoreSession={restoreSession} onDeleteSession={deleteSession}
              scheduled={scheduled} onOpenScheduled={openScheduled} onCancelScheduled={cancelScheduled}
              history={history} onLoadHistory={openHistoryRun}
              saved={savedList} onLoadSaved={loadSaved} onDeleteSaved={deleteSaved}
              conns={conns} connsLoading={connsLoading} isSuper={isSuper}
              onBrowse={browseConnections} onWhatsNew={openWhatsNew} unseenNews={unseenNews} />
          ) : isWhatsNew ? (
            <WhatsNew />
          ) : isBundle ? (
            <FleetRunPage key={tab.bundleId} bundleId={tab.bundleId} onOpenItem={openBundleItem}
              onKind={(k) => nameBundleTab(tab.bundleId, k)} />
          ) : isReports ? (
            <DbReports key={tab.id} conn={tab.conn} db={tab.db} label={tab.conn + '/' + tab.db} onToast={pushToast} />
          ) : isRoles ? (
            <RolesGrantsPage key={tab.id} conn={tab.conn} db={tab.db} connObj={conns.find(c => c.id === tab.conn) || null}
              schemaEntry={schemaCache[tab.conn + '/' + tab.db]} onOpenSql={openSqlOn} onToast={pushToast} />
          ) : (
            <>
              <ActionBar
                pickHint={bindOnClick} paramHint={paramHint}
                conn={conn} db={db} connAlias={tab.conn} dbAlias={tab.db} dbTier={dbTier} classify={classify} pii={pii}
                autoApprove={autoApprove} tierExceedsGrant={tierExceedsGrant} busy={busy} status={tab.status} selLines={selLines} timeline={tab.timeline || null}
                onSave={saveTabToSaved} canSave={!!(tab.conn && tab.db)}
                hasSql={!!tab.sql.trim()} onPrimary={primary} onExplain={explain} killed={killed}
                riskHints={riskHints} riskTop={riskTop} onCancelRun={cancelRun}
                redacted={redactedIn(tab.sql).length} onRevealRedacted={revealRedacted}
                isAdminUser={isAdminUser} onOpenFleet={() => setFleetOpen(qhFleetTabKey(tab))}
                schedOpen={schedOpen} setSchedOpen={setSchedOpen} onSchedule={schedule}
                why={why} onWhy={setWhy} whyNeedSched={needWhySched} whyErr={whyErr}
                isSuper={isSuper} asksUnmasked={qhAsksUnmasked(user)} unmasked={!!tab.unmasked} onUnmask={(v) => patch(activeId, { unmasked: v })}
                runOnConn={isSuper && conn && (conn.replicas || []).length ? conn : null} runOn={effRunOn(tab)}
                onRunOn={(v) => patch(activeId, { runOn: v })}
                schemas={qhIsPostgresConn(conn) ? qhSchemaChoices(editorSchema.schemas) : null}
                schema={qhTabDefaultSchema(conn, tab.schema)} onSchema={(v) => patch(activeId, { schema: v })}
                slackResult={!!(user && user.slackResultAvailable)} toSlack={toSlack} onToSlack={setToSlack}
              />

              <WhyBar show={showWhy} need={needWhy} unmask={qhJrAsksReal(server, user, tab)} value={why} onChange={setWhy} err={whyErr && needWhy}
                inputRef={whyRef} recent={reasons} autoApprove={autoApprove} tier={classify.tier} isSuper={isSuper}
                onEnter={primary} onEscape={() => setEdFocus(n => n + 1)}
                onOpen={() => {
                  patch(activeId, { whyOpen: true });
                  requestAnimationFrame(() => { const el = whyRef.current; if (el) el.focus(); });
                }} />

              <AccessNotice state={targetState} expired={tab.expired} alias={tab.conn}
                onRequest={() => setReqOpen(true)} onDismiss={() => patch(activeId, { expired: null })} />

              <div className="qh-ed-host">
                <SqlEditor value={tab.sql} onChange={onCode} docId={tab.id} fontSize={t.editorFont} wrap={wrap} blankStop={blankStop} onRun={primary} onRunSelection={runSelection} selectionGetter={selGet} onSelectionChange={setSel} revealRange={reveal} schema={editorSchema} engineId={editorEngine} focusSignal={edFocus} formatSignal={fmtSig} insertSignal={insSig} issues={blockerRanges} revealSignal={issueSig} lints={lintRanges} onNotice={pushToast} onScriptCreate={scriptCreateHere} onFetchDdl={fetchDdlHere} split={splitTab && splitIds.has(splitTab) ? splitDir : null} onRevealObject={revealObjectHere} />
              </div>

              <div className="qh-res-grip" onMouseDown={onDragStart} onDoubleClick={() => setResH(QH_RES_H_DEFAULT)} onKeyDown={onGripKey}
                role="separator" aria-orientation="horizontal" aria-label="Resize the results panel"
                aria-valuenow={resH} aria-valuemin={80} aria-valuemax={resMaxGuess} tabIndex={0}
                title="Drag to resize. Double-click to reset."><span /></div>
              <div style={{ height: resH, flexShrink: 0 }}>
                <ResultsPanel colMeta={colMeta} tab={resTab} setTab={setResTab} result={tab.result} messages={tab.messages}
                  pins={qhPinsClean(tab.pins)} pinView={pinViewOf(tab)} onPin={tab.qid ? pinLive : null} onPinShow={showPin} onUnpin={unpin}
                  audit={tab.audit} status={tab.status} awaitingDba={tab.awaitingDba} runMs={tab.runMs}
                  onExport={(f, v) => { const pv = pinViewOf(tab); exportResult(f, v, pv && pv.result ? { result: pv.result, qid: pv.pin.reqId } : null); }} plan={qhPlanForScope(tab.plan, tab.planScope, qhPlanScope(tab.conn, tab.db, qhTabDefaultSchema(conn, tab.schema)))} onToast={pushToast} reqId={tab.reqId}
                  unmasked={resUnmasked} conn={resConn} onStatement={pickStatement} ranOn={tab.ranOn}
                  pending={tab.status === 'pending' ? { since: tab.submittedAt || null, expiresAt: tab.expiresAt || null } : null}
                  onWithdraw={cancelRun} outcome={tab.outcome || null} endNote={qhEndNote(tab.messages, tab.outcome)} onResubmit={() => resubmitFrom(tab)} slackEnabled={slackOn} timeline={tab.timeline || null} dbError={tab.dbError || null}
                  classification={tab.classification || null} rowCount={tab.rowCount}
                  sourceSql={tab.ranSql || null} ranSchema={tab.ranSchema || null}
                  pkOf={(sql, eng, rs) => (tab.ranConn === tab.conn && tab.ranDb === tab.db ? qhResultScriptPk(sql, editorSchema, eng, rs) : [])}
                  fkOf={(sql) => (tab.ranConn === tab.conn && tab.ranDb === tab.db ? qhResultFks(sql, editorSchema) : [])}
                  refsOf={(sql) => (tab.ranConn === tab.conn && tab.ranDb === tab.db ? qhResultRefs(sql, editorSchema) : [])}
                  onOpenSql={openSqlTab}
                  colorRules={tab.colorRules} onColorRules={(list) => patch(tab.id, { colorRules: list.length ? list : undefined })}
                  problems={problems} lintOn={lint} onFixAi={canFixAi ? fixWithAi : null}
                  onProblem={(p) => { if (p && p.start != null) setReveal({ start: p.start, end: p.end, n: Date.now() }); }} />
              </div>
            </>
          )}
        </div>

        {aiStatus.enabled && aiConnAllowed && aiOpen && !tab.kind && (
          <QhAiPanel status={aiStatus} tabId={tab.id} conn={tab.conn} db={tab.db}
            getSql={() => curSel() || tab.sql} onInsert={aiInsert}
            fix={aiFix && aiFix.tabId === tab.id ? aiFix : null} onFixTaken={() => setAiFix(null)}
            onClose={() => setAiOpen(false)} onToast={pushToast} />
        )}

        {t.sidebarSide === 'right' && sideEl}
      </div>
      )}

      {/* `load` is passed in rather than called inside the modal: qh-panels.jsx
          touches no qhApi, so every call site stays in this file. */}
      {reqOpen && <RequestAccessModal onClose={() => setReqOpen(false)} onSubmit={submitRequest} load={() => qhApi.requestable()} />}
      {autoReqOpen && <RequestAutoApproveModal conns={conns} onClose={() => setAutoReqOpen(false)} onSubmit={submitAutoRequest} load={() => qhApi.autoApproveRequests()} />}
      {feedbackOpen && <FeedbackModal user={user} view={view} onClose={() => setFeedbackOpen(false)} onSubmit={submitFeedback} />}
      {dlModal && <DownloadSqlModal defaultName={dlModal.name} onConfirm={performDownloadSql} onCancel={() => setDlModal(null)} />}
      {delAsk && <DeleteConfirmModal ask={delAsk} busy={delBusy} onConfirm={confirmDelete} onCancel={() => { if (!delBusy) setDelAsk(null); }} />}
      {confirmRun && <ConfirmRunModal reasons={confirmRun.reasons} target={confirmRun.target} env={confirmRun.env}
        tier={confirmRun.tier} scheduled={confirmRun.scheduled} sql={confirmRun.sql} conn={confirmRun.conn}
        onConfirm={confirmRunGo} onCancel={confirmRunCancel} />}
      {paramAsk && <QhParamsDialog key={paramAsk.id + '|' + paramAsk.text} names={paramAsk.names}
        initial={paramVals.current[paramAsk.id] || {}} engineId={paramAsk.engineId} sql={paramAsk.text}
        onContinue={paramAskGo} onCancel={paramAskCancel} />}
      {fleetOpen && (
        <FleetModal tab={tab} connections={conns} onClose={() => setFleetOpen(false)} onSubmit={submitFleet} recent={reasons} />
      )}
      {closePrompt && (
        <CloseConfirmModal victims={closePrompt.victims} dest={saveDest} setDest={setSaveDest}
          onSave={saveSession} onDiscard={discardAndClose} onCancel={() => setClosePrompt(null)} />
      )}
      {importFor && (
        <ImportDataDialog conn={importFor.c} db={importFor.db} onToast={pushToast} onClose={() => setImportFor(null)} />
      )}
      {sessionModal && (
        <SessionSaveModal defaultName={(tabs.find(x => x.id === activeId) || {}).name || ''}
          onSave={saveNamedSession} onCancel={() => setSessionModal(false)} />
      )}
      {toast && (
        <div className={'qh-toast' + (toastKind === 'err' ? ' is-err' : '')}>
          {toastKind === 'err'
            ? <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><circle cx="12" cy="12" r="9"/><path d="M12 8v5M12 16h.01"/></svg>
            : <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M20 6 9 17l-5-5"/></svg>}
          {toast}
        </div>
      )}

      {/* Design-tool scaffolding. Inert in production: qhDesignMode() is only
          true for the prototype, so the panel and its host protocol never
          load for a real user. */}
      {qhDesignMode() && <TweaksPanel>
        <TweakSection label="Design system" />
        <TweakRadio label="Brand" value={t.brand} options={[{ value: 'warm', label: 'Warm' }]} onChange={(v) => setTweak('brand', v)} />
        <TweakSection label="Theme" />
        <TweakRadio label="Mode" value={t.theme} options={['system', 'light', 'dark']} onChange={(v) => setTweak('theme', v)} />
        <TweakSection label="Editor" />
        <TweakSlider label="Font size" value={t.editorFont} min={11} max={20} step={1} unit="px" onChange={(v) => setTweak('editorFont', v)} />
        <TweakSection label="Layout" />
        <TweakRadio label="Sidebar side" value={t.sidebarSide} options={['left', 'right']} onChange={(v) => setTweak('sidebarSide', v)} />
        <TweakToggle label="Hide sidebar" value={t.hideSidebar} onChange={(v) => setTweak('hideSidebar', v)} />
        {/* A deployment fact, not a preference — the served app reads it from
            GET /me. The toggle exists so the Slack-less install (which is the
            DEFAULT install profile) can be seen here, where the copy is written. */}
        <TweakSection label="Deployment" />
        <TweakToggle label="No Slack" value={t.noSlack} onChange={(v) => setTweak('noSlack', v)} />
      </TweaksPanel>}
    </div>
  );
}

// ---------- Avatar (Slack photo with initials fallback) ----------
function Avatar({ user, size = 34 }) {
  const [err, setErr] = useState(false);
  const px = size + 'px';
  if (user && user.avatar && !err) {
    return <img className="qh-avatar-img" src={user.avatar} alt={qhPersonName(user.name)} style={{ width: px, height: px }} onError={() => setErr(true)} draggable={false} />;
  }
  return <span className="qh-avatar-fallback" style={{ width: px, height: px, fontSize: Math.round(size * 0.36) + 'px' }}>{user ? user.initials : '?'}</span>;
}

// ---------- Notifications (bell + panel) ----------
function notifIcon(kind) {
  const p = { fill: 'none', stroke: 'currentColor', strokeWidth: 1.9, strokeLinecap: 'round', strokeLinejoin: 'round' };
  if (kind === 'approved') return <svg width="16" height="16" viewBox="0 0 24 24" {...p}><path d="M20 6L9 17l-5-5"/></svg>;
  if (kind === 'rejected') return <svg width="16" height="16" viewBox="0 0 24 24" {...p}><path d="M18 6L6 18M6 6l12 12"/></svg>;
  if (kind === 'scheduled') return <svg width="16" height="16" viewBox="0 0 24 24" {...p}><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/></svg>;
  if (kind === 'endpoint') return <svg width="16" height="16" viewBox="0 0 24 24" {...p}><circle cx="12" cy="12" r="9"/><path d="M12 8v8M8 12h8"/></svg>;
  if (kind === 'kill') return <svg width="16" height="16" viewBox="0 0 24 24" {...p}><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/></svg>;
  if (kind === 'news') return <svg width="16" height="16" viewBox="0 0 24 24" {...p}><path d="M12 3l1.8 4.5L18 9l-4.2 1.5L12 15l-1.8-4.5L6 9l4.2-1.5z"/><path d="M18.5 14.5l.9 2.1 2.1.9-2.1.9-.9 2.1-.9-2.1-2.1-.9 2.1-.9z"/></svg>;
  return <svg width="16" height="16" viewBox="0 0 24 24" {...p}><circle cx="12" cy="12" r="9"/><path d="M12 11v5M12 8h.01"/></svg>;
}

function NotificationBell({ unseenNews, onOpenNews, onDismissNews, onOpenSubject, isAdminUser }) {
  // Real feed: GET /notifications (newest first), read state mirrored server-side
  // via POST /notifications/read so it follows the user across devices. The
  // localStorage mirror keeps the badge instant across reloads.
  const [list, setList] = useState(() => window.QH_NOTIFICATIONS || []);
  const [open, setOpen] = useState(false);
  const [readIds, setReadIds] = useState(() => { try { const r = JSON.parse(localStorage.getItem('qh.notif.v1')); if (Array.isArray(r)) return r; } catch (e) {} return []; });
  useEffect(() => { try { localStorage.setItem('qh.notif.v1', JSON.stringify(readIds)); } catch (e) {} }, [readIds]);
  // Browser notifications (2026-10-24). Off until the person turns the switch on
  // in this menu. The permission prompt comes from that click and nowhere else.
  // `raised` holds the ids that were already shown or seen, so an item raises one
  // Notification and a reload does not raise it again.
  const [browserOn, setBrowserOn] = useState(() => qhBrowserNotifStored());
  // Long-run notice (qhLongRunNotice): the time a run must take before it
  // ends with a notice. Stored in this browser.
  const [longRun, setLongRun] = useState(() => qhLongRunLoad());
  const longRunLabel = (QH_LONGRUN_CHOICES.find(([v]) => v === longRun) || [0, ''])[1];
  const [browserWhy, setBrowserWhy] = useState('');
  const raisedRef = useRef(null);
  if (raisedRef.current === null) raisedRef.current = qhRaisedLoad();
  const readRef = useRef(readIds);
  readRef.current = readIds;
  const browserRef = useRef(browserOn);
  browserRef.current = browserOn;
  useEffect(() => {
    let alive = true;
    const load = () => qhApi.notifications().then(r => {
      if (!alive) return;
      const items = (r.notifications || []).map(n => ({ ...n, when: n.when || qhTimeAgo(n.createdAt) }));
      setList(items);
      const srvRead = items.filter(n => n.read).map(n => n.id);
      if (srvRead.length) setReadIds(prev => [...new Set([...prev, ...srvRead])]);
      if (browserRef.current) {
        const done = new Set([...readRef.current, ...srvRead]);
        qhRaiseBrowserNotifs(items, { Ctor: window.Notification, raised: raisedRef.current, isUnread: (n) => !done.has(n.id) && !n.read });
        qhRaisedSave(raisedRef.current);
      }
    }).catch(() => {});
    load();
    const iv = setInterval(load, 60000);
    return () => { alive = false; clearInterval(iv); };
  }, []);
  const isUnread = (n) => !readIds.includes(n.id);
  // The switch. Turning it ON asks the browser (inside this click handler, as
  // browsers require) and turns it off again when the answer is no. Everything in
  // the feed at that moment counts as seen, so only LATER items raise one.
  const toggleBrowser = () => {
    if (browserOn) { setBrowserOn(false); qhBrowserNotifStore(false); setBrowserWhy(''); return; }
    qhBrowserNotifEnable(window.Notification).then(res => {
      setBrowserWhy(res.why || '');
      if (!res.on) { setBrowserOn(false); qhBrowserNotifStore(false); return; }
      list.forEach(n => raisedRef.current.add(String(n.id)));
      qhRaisedSave(raisedRef.current);
      setBrowserOn(true); qhBrowserNotifStore(true);
    });
  };
  // A click marks the item read and opens its subject, when one can be read from
  // the id. With no subject, the click only marks it read.
  const openItem = (n) => {
    markRead(n.id);
    const sub = qhNotifSubject(n, { isAdmin: !!isAdminUser });
    if (sub && onOpenSubject) { setOpen(false); onOpenSubject(sub); }
  };
  // A pending changelog release shows as one extra unread "news" item at the top.
  const unread = list.filter(isUnread).length + (unseenNews ? 1 : 0);
  const markRead = (id) => {
    setReadIds(r => r.includes(id) ? r : [...r, id]);
    qhApi.notificationsRead({ ids: [id] }).catch(() => {});
  };
  const markAll = () => {
    setReadIds(list.map(n => n.id));
    qhApi.notificationsRead({ all: true }).catch(() => {});
    if (unseenNews && onDismissNews) onDismissNews();
  };
  const openNews = () => { setOpen(false); if (onOpenNews) onOpenNews(); };
  return (
    <div className="qh-notif">
      <button className="qh-icon-btn qh-notif-btn" onClick={() => setOpen(o => !o)} aria-label={'Notifications' + (unread ? ' (' + unread + ' unread)' : '')} title="Notifications">
        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><path d="M18 8a6 6 0 10-12 0c0 7-3 9-3 9h18s-3-2-3-9"/><path d="M13.7 21a2 2 0 01-3.4 0"/></svg>
        {unread > 0 && <span className="qh-notif-badge">{unread > 9 ? '9+' : unread}</span>}
      </button>
      {open && (<>
        <div className="qh-notif-backdrop" onClick={() => setOpen(false)} />
        <div className="qh-notif-menu">
          <div className="qh-notif-head">
            <span className="qh-notif-h-title">Notifications{unread > 0 && <span className="qh-notif-h-count">{unread}</span>}</span>
            {unread > 0 && <button className="qh-notif-clear" onClick={markAll}>Mark all read</button>}
          </div>
          <div className="qh-notif-list">
            {list.length === 0 && !unseenNews && <div className="qh-notif-empty">You're all caught up.</div>}
            {unseenNews && (
              <button className="qh-notif-item is-unread" onClick={openNews}>
                <span className="qh-notif-ic k-news">{notifIcon('news')}</span>
                <span className="qh-notif-tx">
                  <span className="qh-notif-title">New updates available</span>
                  <span className="qh-notif-body">See what's changed in this release.</span>
                  <span className="qh-notif-when">Just now</span>
                </span>
                <span className="qh-notif-udot" />
              </button>
            )}
            {list.map(n => (
              <button key={n.id} className={'qh-notif-item' + (isUnread(n) ? ' is-unread' : '')} onClick={() => openItem(n)}>
                <span className={'qh-notif-ic k-' + n.kind}>{notifIcon(n.kind)}</span>
                <span className="qh-notif-tx">
                  <span className="qh-notif-title">{n.title}</span>
                  <span className="qh-notif-body">{n.body}</span>
                  <span className="qh-notif-when">{n.when}</span>
                </span>
                {isUnread(n) && <span className="qh-notif-udot" />}
              </button>
            ))}
          </div>
          <div className="qh-notif-foot">
            <label className="qh-notif-switch">
              <input type="checkbox" role="switch" checked={browserOn} onChange={toggleBrowser} aria-describedby="qh-notif-browser-hint" />
              <span className="qh-notif-switch-track" aria-hidden="true"><span className="qh-notif-switch-knob" /></span>
              <span className="qh-notif-switch-label">Browser notifications</span>
            </label>
            <span className="qh-notif-switch-hint" id="qh-notif-browser-hint">{browserWhy || (browserOn ? 'On. A new item shows on your desktop.' : 'Off. Turn it on to see a new item on your desktop.')}</span>
            <label className="qh-notif-longrun">
              <span>Long-run notice</span>
              <select value={String(longRun)} aria-describedby="qh-notif-longrun-hint"
                onChange={(e) => { const v = Number(e.target.value); setLongRun(v); qhLongRunStore(v); }}>
                {QH_LONGRUN_CHOICES.map(([v, l]) => <option key={v} value={String(v)}>{l}</option>)}
              </select>
            </label>
            <span className="qh-notif-switch-hint" id="qh-notif-longrun-hint">{longRun
              ? 'A run of ' + longRunLabel + ' or more shows a notice when it ends. If browser notifications are on, a hidden page also gets one.'
              : 'Off. A long run ends with no notice.'}</span>
          </div>
        </div>
      </>)}
    </div>
  );
}

// ---------- Editor ↔ admin switch (CODE 2026-09-23 (j) §3) ----------
// Out of the top bar, and NOT a rail of its own: a whole column for two buttons
// was mostly empty space. It heads the left column that is already there — the
// sidebar in the editor, the section nav in the panel — so the way back sits
// exactly where the way in was, one click, never behind a menu. With the
// sidebar hidden it folds into an icon beside the sidebar toggle, so it is
// never gone. The approval badge rides on it as it did on the tab. Admins
// only. It calls the same `setView`, so #admin/<section> and Back/Forward
// (PR #38) are untouched.
function ModeEntry({ where, setView, pendingCount }) {
  const toAdmin = where !== 'admin';
  const badge = toAdmin && pendingCount > 0 && <span className="qh-modeentry-badge">{pendingCount > 99 ? '99+' : pendingCount}</span>;
  const title = toAdmin ? 'Admin panel' + (pendingCount ? ' · ' + pendingCount + ' waiting for review' : '') : 'Back to the SQL editor';
  const icon = toAdmin
    ? <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/></svg>
    : <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round"><path d="M8 9l3 3-3 3M13 15h3"/><rect x="3" y="4" width="18" height="16" rx="2"/></svg>;
  if (where === 'compact') {
    return <button className="qh-modeentry-compact" onClick={() => setView('admin')} title={title} aria-label={title}>{icon}{badge}</button>;
  }
  return (
    <button className={'qh-modeentry' + (toAdmin ? '' : ' is-back')} onClick={() => setView(toAdmin ? 'admin' : 'dev')} title={title}>
      {!toAdmin && <svg className="qh-modeentry-arrow" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M15 6l-6 6 6 6"/></svg>}
      {icon}
      <span className="qh-modeentry-l">{toAdmin ? 'Admin panel' : 'SQL editor'}</span>
      {badge}
      {toAdmin && <svg className="qh-modeentry-arrow" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M9 6l6 6-6 6"/></svg>}
    </button>
  );
}

// ---------- Top chrome (logo + theme toggle) ----------
function TopChrome({ resolvedDark, theme, setTheme, user, onSignOut, onForgetWorkspace, onChangePassword, view, onGoHome, role, lastSync, onFeedback, onWhatsNew, unseenNews, onDismissNews, slackEnabled, onOpenSubject, isAdminUser }) {
  const toggle = () => setTheme(resolvedDark ? 'light' : 'dark');
  const [menu, setMenu] = useState(false);
  // No note for "approvals run in Slack": the web has its own approval queue. A Slack-less install still says where
  // approvals happen.
  const note = view === 'admin'
    ? (slackEnabled ? 'Actions mirror to Slack' : 'Actions are audited')
    : role === 'super' ? 'Full access · no approval'
      : slackEnabled ? null : 'Approvals run in the admin panel';
  return (
    <header className="qh-top">
      <button className="qh-brand" onClick={onGoHome} title="Go to QueryHub home">
        <QHMark size={30} variant="green" radius={0.3} />
        <span className="qh-brand-name">QueryHub</span>
        <span className="qh-brand-tag">web</span>
      </button>
      <div className="qh-top-right">
        {note && <span className="qh-slack-note"><span className="qh-slack-dot" />{note}</span>}
        <span className={'qh-role-badge role-' + (role || 'developer')} title="Change under Tweaks → Access"><span className="qh-role-emoji">{role === 'super' ? '⭐' : role === 'dba' ? '🔑' : '💻'}</span>{role === 'super' ? 'Super admin' : role === 'dba' ? 'DBA' : 'Developer'}</span>
        <button className="qh-icon-btn" onClick={onFeedback} title="Send feedback or report a bug" aria-label="Send feedback">
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><path d="M3 11l18-5v12L3 14z"/><path d="M11.6 16.8a3 3 0 11-5.8-1.6"/></svg>
        </button>
        <button className="qh-icon-btn" onClick={toggle} title="Toggle theme" aria-label="Toggle theme">
          {resolvedDark
            ? <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><circle cx="12" cy="12" r="4.5"/><path d="M12 2v2M12 20v2M2 12h2M20 12h2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M19.1 4.9l-1.4 1.4M6.3 17.7l-1.4 1.4"/></svg>
            : <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><path d="M21 12.8A8.5 8.5 0 1111.2 3a6.6 6.6 0 009.8 9.8z"/></svg>}
        </button>
        <NotificationBell unseenNews={unseenNews} onOpenNews={onWhatsNew} onDismissNews={onDismissNews} onOpenSubject={onOpenSubject} isAdminUser={isAdminUser} />
        <div className="qh-user">
          <button className="qh-avatar-btn" onClick={() => setMenu(m => !m)} onBlur={() => setTimeout(() => setMenu(false), 140)} title={user ? qhPersonName(user.name) : ''}>
            <Avatar user={user} size={34} />
          </button>
          {menu && user && (
            <div className="qh-user-menu">
              <div className="qh-user-info">
                <div className="qh-user-idrow">
                  <Avatar user={user} size={40} />
                  <div className="qh-user-idtext">
                    <div className="qh-user-name" title={qhPersonName(user.name)}>{qhPersonName(user.name)}</div>
                    <div className="qh-user-mail" title={user.email}>{user.email}</div>
                  </div>
                </div>
                <div className="qh-user-meta">
                <div className="qh-user-slack" title={user.team + ' · ' + user.slackId}><SlackMark size={12} /><span className="qh-user-line">{user.team} · {user.slackId}</span></div>
                <div className="qh-user-sync"><span className="qh-user-line">{lastSync ? 'Server-synced · ' + qhAgo(lastSync) : 'Server sync: nothing this session'}</span></div>
                <div className="qh-user-ver">
                  <span className="qh-user-line">{(window.QH_BUILD && window.QH_BUILD.version) || window.QH_VERSION}{window.QH_BUILD && window.QH_BUILD.date ? ' · ' + window.QH_BUILD.date : ''}</span>
                  {window.QH_BUILD && window.QH_BUILD.sha && (qhCommitUrl(window.QH_BUILD.sha)
                    ? <a className="qh-user-sha qh-mono" href={qhCommitUrl(window.QH_BUILD.sha)} target="_blank" rel="noopener noreferrer" onMouseDown={(e) => e.stopPropagation()} title="View this build on GitHub">{window.QH_BUILD.sha}</a>
                    : <span className="qh-user-sha qh-mono">{window.QH_BUILD.sha}</span>)}
                </div>
                </div>
              </div>
              <div className="qh-user-sep" />
              <button className="qh-user-item" onMouseDown={(e) => { e.preventDefault(); onWhatsNew(); }}>
                <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><path d="M12 3l1.9 3.9 4.3.6-3.1 3 .7 4.3-3.8-2-3.8 2 .7-4.3-3.1-3 4.3-.6z"/></svg>
                <span className="qh-user-label">What's new</span>
                {unseenNews && <span className="qh-user-newpill">New</span>}
              </button>
              {user && user.provider === 'local' && onChangePassword && (
                <button className="qh-user-item" onMouseDown={(e) => { e.preventDefault(); onChangePassword(); }}>
                  <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><rect x="3" y="11" width="18" height="10" rx="2"/><path d="M7 11V7a5 5 0 0110 0v4"/></svg>
                  <span className="qh-user-label">Change password</span>
                </button>
              )}
              {onForgetWorkspace && (
                <button className="qh-user-item" title="Removes your open tabs and preferences from the server. This browser keeps its copy."
                  onMouseDown={(e) => { e.preventDefault(); onForgetWorkspace(); }}>
                  <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><path d="M3 6h18M8 6V4h8v2M6 6l1 14h10l1-14"/></svg>
                  <span className="qh-user-label">Forget my workspace on the server</span>
                </button>
              )}
              <div className="qh-user-sep" />
              <button className="qh-user-signout" onMouseDown={(e) => { e.preventDefault(); onSignOut(); }}>
                <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><path d="M9 21H5a2 2 0 01-2-2V5a2 2 0 012-2h4M16 17l5-5-5-5M21 12H9"/></svg>
              <span className="qh-user-label">Sign out</span>
            </button>
            </div>
          )}
        </div>
      </div>
    </header>
  );
}

// ---------- Reason (justification) ----------
// Required when the server says so — an RW/DDL request a human will approve.
// Deliberately NOT a modal: the reason is part of the request, so it belongs
// in the request's own header next to the target and the tier, where it is
// read before Run rather than as a stop between pressing Run and the query
// going. When it is not being asked for, the same strip says WHY not — "runs
// without approval" is worth seeing, and we have the flag for it.
const ICN_WHY = <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><path d="M21 15a2 2 0 01-2 2H8l-4 4V5a2 2 0 012-2h13a2 2 0 012 2z"/></svg>;
const ICN_WHY_OK = <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M20 6L9 17l-5-5"/></svg>;
// "Will an approver read this?" — POST /classify's answer, and the one flag both
// the schedule path and a bundle need. Canonical name since 2026-08-01;
// requiresJustificationWhenScheduled is the old name for the same question and is
// read for one release, so a server that has not shipped the rename still works.
// Drop the fallback when it goes.
// Whether Run needs a reason now. The server's verdict decides, with one
// addition: a person who asks for unmasked data must say why, also on a read
// that needs no approval. The verdict does not know the mask choice of the
// tab, so that part is decided here. The server refuses the request anyway.
function qhNeedsWhy(server, user, tab) {
  if (server && server.requiresJustification) return true;
  return qhJrAsksReal(server, user, tab);
}
// A Jr DBA and an admin with a DDL ceiling ask for unmasked data. A super-admin
// just gets it, and nobody else can ask.
const qhAsksUnmasked = (user) => !!(user && (user.level === 'jr_dba' || user.level === 'capped'));
// Such a person asks for unmasked data in this tab, and the server is not a free
// server. The reason field then says what the reason is for.
function qhJrAsksReal(server, user, tab) {
  return !!(qhAsksUnmasked(user) && tab && tab.unmasked && !(server && server.freeServer));
}
const qhNeedsWhyWhenReviewed = (v) => !!(v && (v.requiresJustificationWhenReviewed !== undefined
  ? v.requiresJustificationWhenReviewed : v.requiresJustificationWhenScheduled));
// A target you cannot run against, said once, in the place you would press Run.
// Two sources, one strip: a saved/history row whose `connectionState` is not ok,
// and a submit refused with `access_expired`. To the reader they are the same
// fact — "not from here" — with the same single useful action, and neither is a
// toast: a toast for something that is still true after it fades is a lie.
// The lapsed-grant case is dismissible because it describes a moment; the
// unreachable-target case is not, because it is a standing fact about the tab.
function AccessNotice({ state, expired, alias, onRequest, onDismiss }) {
  if (!expired && !state) return null;
  const day = expired && expired.on
    ? new Date(expired.on + 'T00:00:00').toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric' })
    : null;
  // The server's own sentence when it sent one — it names the consequence better
  // than a generic line can. `expiredOn` is what makes the fallback possible.
  const text = expired
    ? (expired.message || ('Your access to ' + (expired.conn || alias) + (expired.db ? '/' + expired.db : '')
        + ' expired' + (day ? ' on ' + day : '') + '.'))
    : (alias || 'This target') + ' — ' + state.why;
  const ask = !!expired || state.can === 'request';
  return (
    <div className={'qh-accnote' + (expired ? ' is-expired' : '')}>
      <span className="qh-accnote-ic">
        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round"><rect x="4" y="11" width="16" height="10" rx="2"/><path d="M8 11V7a4 4 0 018 0"/></svg>
      </span>
      <span className="qh-accnote-t">{text}</span>
      {ask
        ? <button className="qh-btn qh-btn-sm qh-accnote-cta" onClick={onRequest}>Request access</button>
        : <span className="qh-accnote-hint">Pick another target above to run it.</span>}
      {expired && <button className="qh-accnote-x" onClick={onDismiss} aria-label="Dismiss">
        <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round"><path d="M6 6l12 12M18 6L6 18"/></svg>
      </button>}
    </div>
  );
}

function WhyBar({ show, need, value, onChange, err, inputRef, recent, autoApprove, tier, isSuper, onEnter, onEscape, onOpen, unmask }) {
  if (!show) {
    // A reason is optional when nothing asks for one. Sometimes the record
    // still needs one, so "Add a reason" opens the field. The audit log keeps
    // the reason with the request.
    const add = onOpen ? (
      <button type="button" className="qh-why-chip qh-why-add" onClick={onOpen}
        title="Optional. The audit log keeps the reason with this request.">Add a reason</button>
    ) : null;
    // Only where a reason WOULD have been asked for: on read-only work this
    // line would be on every query and would stop being read. A super-admin
    // keeps the button alone there, because a super-admin runs everything
    // without approval and still has to explain some of it.
    if (!autoApprove || tier === 'RO') {
      return (isSuper && add) ? <div className="qh-why is-auto is-min">{add}</div> : null;
    }
    return (
      <div className="qh-why is-auto">
        <span className="qh-why-ic">{ICN_WHY_OK}</span>
        <span className="qh-why-auto" title="No approver means no one to write the reason for. The audit log still records why this ran: it records the grant that allowed it.">
          <b>Runs without approval</b> — {isSuper ? 'you are a super-admin' : 'an auto-approve grant covers this'}. <span>No reason needed.</span>
        </span>
        {add}
      </div>
    );
  }
  const chips = (recent || []).filter(r => r !== value).slice(0, 2);
  return (
    <div className={'qh-why' + (unmask ? ' is-unmask' : '') + (err ? ' is-err' : '')}>
      <span className="qh-why-ic">{unmask ? ICN_UNMASK : ICN_WHY}</span>
      <label className="qh-why-lab" htmlFor="qh-why-in">{unmask ? 'Reason for unmasked data' : 'Reason' + (need ? '' : ' (optional)')}</label>
      <input id="qh-why-in" ref={inputRef} className="qh-why-in" value={value} onChange={(e) => onChange(e.target.value)}
        placeholder={unmask ? 'Write why you need it. Super-admins read this.'
          : need ? 'Why this needs to run — the DBA reads this line before approving' : 'Optional context for the audit log'}
        onKeyDown={(e) => {
          if (e.key === 'Enter' && value.trim()) { e.preventDefault(); onEnter && onEnter(); }
          else if (e.key === 'Escape') { e.preventDefault(); onEscape && onEscape(); }
        }} />
      {err
        ? <span className="qh-why-msg">{unmask ? 'Write a reason first.' : 'Required — this goes to a person, not a policy.'}</span>
        : (!value && chips.length > 0 && (
          <span className="qh-why-chips">
            {chips.map(r => (
              <button key={r} type="button" className="qh-why-chip" title={'Reuse: ' + r} onClick={() => onChange(r)}>{r}</button>
            ))}
          </span>
        ))}
    </div>
  );
}

// ---------- PII masking switch (super-admin only) ----------
const ICN_MASK = <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><rect x="4" y="10" width="16" height="10" rx="2"/><path d="M8 10V7a4 4 0 018 0v3"/></svg>;
// Emergency mode of a Jr DBA (migration 240). The bar shows an open session: to
// the person with its end and its buttons, and to every super-admin with a
// Close button. With no session it shows only to a Jr DBA whose statement
// waits for approval, because that is when the person can need it.
const QH_EMERGENCY_MIN = 20;
const QH_EMERGENCY_POLL_MS = 30 * 1000;
function qhEmergencyLeft(endsAt, now) {
  const m = Math.ceil((new Date(endsAt).getTime() - now) / 60000);
  return m <= 0 ? 'ends now' : m === 1 ? '1 minute left' : m + ' minutes left';
}
function EmergencyBar({ user, isSuper, waits, note, onToast, onChange }) {
  const isJr = !!(user && user.level === 'jr_dba');
  const [mine, setMine] = React.useState(null);      // GET /emergency
  const [all, setAll] = React.useState([]);          // open sessions, for a super-admin
  const [ask, setAsk] = React.useState(null);        // null | 'open' | 'extend'
  const [reason, setReason] = React.useState('');
  const [busy, setBusy] = React.useState(false);
  const [err, setErr] = React.useState(null);
  const [now, setNow] = React.useState(() => Date.now());
  const load = React.useCallback(() => {
    setNow(Date.now());
    if (isJr) qhApi.emergency().then(setMine).catch(() => {});
    if (isSuper) qhApi.adminEmergency().then(r => setAll((r.sessions || []).filter(s => s.open))).catch(() => {});
  }, [isJr, isSuper]);
  React.useEffect(() => {
    if (!isJr && !isSuper) return undefined;
    load();
    const iv = setInterval(load, QH_EMERGENCY_POLL_MS);
    return () => clearInterval(iv);
  }, [load, isJr, isSuper]);
  const go = (call, said) => {
    if (busy) return;
    setBusy(true); setErr(null);
    call.then(() => { setAsk(null); setReason(''); onToast && onToast(said); load(); onChange && onChange(); })
      .catch(e => { if (ask) setErr((e && e.message) || 'That did not work.'); else onToast && onToast((e && e.message) || 'That did not work.'); })
      .finally(() => setBusy(false));
  };
  const session = mine && mine.available ? mine.session : null;
  const short = reason.trim().length < QH_EMERGENCY_MIN;
  const close = () => { if (!busy) { setAsk(null); setErr(null); } };
  return (
    <>
      {isSuper && all.map(s => (
        <div key={s.id} className="qh-killbanner qh-emergency" role="status">
          <span><b>Emergency session of {qhPersonName(s.person.name || s.person.slackId)}</b> · {qhEmergencyLeft(s.endsAt, now)} · {qhCount(s.requests, 'request')} · Reason: {s.reason}</span>
          <span className="qh-flex1" />
          <button className="qh-btn qh-btn-sm" disabled={busy} onClick={() => go(qhApi.adminEmergencyClose(s.id), 'Emergency session closed.')}>Close the session</button>
        </div>
      ))}
      {isJr && session && (
        <div className="qh-killbanner qh-emergency" role="status">
          <span><b>Emergency session is open</b> · {qhEmergencyLeft(session.endsAt, now)}. Production writes run with no approval.{note ? ' ' + note : ''}</span>
          <span className="qh-flex1" />
          {!session.extendedAt && mine.canOpen && <button className="qh-btn qh-btn-sm" disabled={busy} onClick={() => setAsk('extend')}>Add one hour</button>}
          <button className="qh-btn qh-btn-sm" disabled={busy} onClick={() => go(qhApi.emergencyClose(), 'Emergency session closed.')}>Close it</button>
        </div>
      )}
      {isJr && mine && mine.available && !session && waits && (
        <div className="qh-emergency-line">
          <span>This statement waits for a super-admin.</span>
          {mine.canOpen
            ? <button className="qh-btn qh-btn-ghost qh-btn-sm" onClick={() => setAsk('open')}>Nobody answers? Open an emergency session</button>
            : <span>To open an emergency session, sign in with the company SSO.</span>}
        </div>
      )}
      {ask && (
        <QhModal onClose={close}>
          <div className="qh-modal-head"><div>
            <div className="qh-modal-title">{ask === 'open' ? 'Open an emergency session' : 'Add one hour'}</div>
            <div className="qh-modal-sub">{ask === 'open'
              ? 'For one hour, your production writes and schema changes run with no approval. Every super-admin gets a message now and for each run. Users, passwords, extensions and new functions still wait.'
              : 'You can do this once. Every super-admin gets a message.'}</div>
          </div></div>
          <div className="qh-modal-body">
            <label className="qh-field">
              <span className="qh-field-lbl">{ask === 'open' ? 'What happened, and why can it not wait?' : 'Why do you need more time?'}</span>
              <textarea className="qh-input" rows={3} value={reason} disabled={busy} onChange={(e) => setReason(e.target.value)} />
            </label>
            {short && <div className="qh-kill-qsticky">Write at least {QH_EMERGENCY_MIN} characters.</div>}
            {err && <div className="qh-field-err" role="alert">{err}</div>}
          </div>
          <div className="qh-modal-foot">
            <button className="qh-btn qh-btn-ghost" onClick={close} disabled={busy}>Cancel</button>
            <button className="qh-btn qh-btn-danger" disabled={busy || short}
              onClick={() => (ask === 'open' ? go(qhApi.emergencyOpen(reason.trim()), 'Emergency session opened for one hour.')
                : go(qhApi.emergencyExtend(reason.trim()), 'One hour added.'))}>{busy ? <span className="qh-spin" /> : ask === 'open' ? 'Open for one hour' : 'Add one hour'}</button>
          </div>
        </QhModal>
      )}
    </>
  );
}

const ICN_UNMASK = <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><rect x="4" y="10" width="16" height="10" rx="2"/><path d="M8 10V7a4 4 0 017.5-1.8"/></svg>;
// Results come back PII-masked for everyone, the DBA included. That is right
// almost always and useless in the one case this exists for: debugging real rows.
// So the chip that STATES the masking state is also the control that changes it —
// no checkbox in a settings menu, no second surface, and no way to be reading an
// unmasked grid while something elsewhere still says "masked".
//
// Off is two steps and on is one: the direction that reveals PII gets the extra
// beat, and the popover is where the scope is spelled out (this tab, until you
// switch it back, never remembered). Off is also loud — ringed, tinted, open
// padlock, the word itself — because the state has to be legible at a glance for
// as long as real values are on screen.
function MaskToggle({ unmasked, pii, onUnmask, asks }) {
  const [ask, setAsk] = React.useState(false);
  const close = React.useCallback(() => setAsk(false), []);
  const wrapRef = qhUseDismiss(ask, close);
  const n = (pii && pii.columns.length) || 0;
  const cols = n ? pii.columns.map(c => c.label).join(', ') : '';
  // A Jr DBA (`asks`) sends an ask. A super-admin decides, except on a free server.
  const label = unmasked ? (asks ? 'Requests unmasked data' : 'Unmasked data')
    : n ? n + ' PII column' + (n > 1 ? 's' : '') + ' masked'
    : (pii && pii.star) ? 'PII masked' : 'Masked';
  // What a narrow action bar shows instead (fit step 2). The title keeps the rest.
  const short = unmasked ? 'Unmasked' : n ? n + ' masked' : 'Masked';
  return (
    <span className="qh-mask" ref={wrapRef}>
      <button className={'qh-mask-toggle' + (unmasked ? ' is-off' : '')} aria-pressed={!unmasked}
        onClick={() => { if (unmasked) onUnmask(false); else setAsk(a => !a); }}
        title={unmasked
          ? 'This tab returns unmasked data' + (cols ? ' (' + cols + ')' : '') + '. Click to mask again.'
          : 'PII is masked in results' + (cols ? ' (' + cols + ')' : '') + '. Click to get unmasked data.'}>
        {unmasked ? ICN_UNMASK : ICN_MASK}
        <span className="qh-ab-long">{label}</span><span className="qh-ab-short">{short}</span>
      </button>
      {ask && (
        <div className="qh-mask-pop">
          <div className="qh-mask-pop-t">Get unmasked data?</div>
          <div className="qh-mask-pop-b">This tab returns unmasked data{cols ? ' (' + cols + ')' : ''} until you mask it again. A reload masks it.{asks ? ' Write a reason. Super-admins see the request. The result opens on this page only.' : ''}</div>
          <div className="qh-mask-pop-a">
            <button className="qh-btn qh-btn-ghost qh-btn-sm" onClick={close}>Keep masked</button>
            <button className="qh-btn qh-btn-sm qh-mask-go" onClick={() => { close(); onUnmask(true); }}>Show unmasked data</button>
          </div>
        </div>
      )}
    </span>
  );
}

// ---------- Where the query runs (super-admin, connections with replicas) ----------
// MaskToggle's sibling: the chip that states where this tab's query runs is the
// control that changes it. Auto is quiet — it is today's behaviour and nothing
// to read. A chosen node is brand-tinted: visibly not the default, but not a
// warning, because running on the primary or a named replica exposes nothing.
// The one alarming state is the conflict — a replica picked for a statement a
// replica cannot run — and that one is amber, on the chip AND on Run.
//
// Health is fetched when the menu opens (the server caches ~15 s), never while
// typing. An unhealthy replica stays pickable and says why: asking a lagging or
// sick replica about itself is exactly what a DBA forces one for.
const ICN_NODE = <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><rect x="3" y="4" width="18" height="7" rx="2"/><rect x="3" y="13" width="18" height="7" rx="2"/><path d="M7 7.5h.01M7 16.5h.01"/></svg>;
function RunOnOpt({ on, t, s, bad, disabled, mono, onClick }) {
  return (
    <button type="button" role="menuitemradio" aria-checked={!!on} disabled={disabled} onClick={onClick}
      className={'qh-runon-opt' + (on ? ' is-on' : '') + (bad ? ' is-bad' : '')}>
      <span className="qh-runon-dot" />
      <span className="qh-runon-txt">
        <span className={'qh-runon-t' + (mono ? ' is-mono' : '')}>{t}</span>
        {s && <span className="qh-runon-s">{s}</span>}
      </span>
    </button>
  );
}
function RunOnToggle({ conn, runOn, tier, onRunOn }) {
  const [open, setOpen] = React.useState(false);
  const [health, setHealth] = React.useState(null);
  const close = React.useCallback(() => setOpen(false), []);
  const wrapRef = qhUseDismiss(open, close);
  const reps = conn.replicas || [];
  const ro = tier === 'RO';
  const conflict = !!(runOn && runOn.mode === 'replica' && !ro);
  const toggle = () => {
    if (open) { close(); return; }
    setOpen(true);
    setHealth(h => ({ conn: conn.id, state: 'loading', rows: h && h.conn === conn.id ? h.rows : null }));
    qhApi.connectionReplicas(conn.id)
      .then(r => setHealth({ conn: conn.id, state: 'ok', rows: r.replicas || [] }))
      .catch(() => setHealth(h => ({ conn: conn.id, state: 'err', rows: h && h.conn === conn.id ? h.rows : null })));
  };
  const mine = health && health.conn === conn.id ? health : null;
  const hOf = (id) => mine && mine.rows ? mine.rows.find(x => x.id === id) : null;
  const pick = (v) => { close(); onRunOn(v); };
  const label = !runOn ? 'Auto' : runOn.mode === 'primary' ? 'Primary' : runOn.name;
  return (
    <span className="qh-runon" ref={wrapRef}>
      <button type="button" className={'qh-runon-toggle' + (runOn ? ' is-forced' : '') + (conflict ? ' is-conflict' : '')}
        aria-haspopup="menu" aria-expanded={open} onClick={toggle}
        title={conflict ? 'A replica runs read-only statements only. Switch to Auto or Primary, or make the statement read-only.'
          : !runOn ? 'Reads go to a healthy replica when the rules allow, otherwise the primary. Click to choose.'
          : runOn.mode === 'primary' ? 'This tab always runs on the primary.' : 'This tab runs on ' + runOn.name + ' — no automatic checks, no fallback.'}>
        {ICN_NODE}
        <span className="qh-runon-k">Runs on:</span>
        <span className="qh-runon-v">{label}</span>
        {conflict && <span className="qh-runon-warn">reads only</span>}
        <svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="3" strokeLinecap="round" strokeLinejoin="round"><path d="M6 9l6 6 6-6"/></svg>
      </button>
      {open && (
        <div className="qh-runon-pop" role="menu">
          <RunOnOpt on={!runOn} t="Auto" s="Replica when healthy, else primary" onClick={() => pick(null)} />
          <RunOnOpt on={runOn && runOn.mode === 'primary'} t="Primary" s="Always, even for a read the rules would send to a replica" onClick={() => pick({ mode: 'primary' })} />
          <div className="qh-runon-sep">
            <span>{reps.length > 1 ? 'Replicas' : 'Replica'}</span>
            {mine && mine.state === 'loading' && <span className="qh-runon-busy"><span className="qh-spin" />checking</span>}
          </div>
          {!ro && <div className="qh-runon-note">A replica runs read-only statements only.</div>}
          {reps.map(r => {
            const h = hOf(r.id);
            const line = h ? qhReplicaHealth(h) : mine && mine.state === 'err' ? 'Health unavailable' : 'Checking…';
            return <RunOnOpt key={r.id} mono t={r.name} s={line} bad={!!(h && !h.healthy)} disabled={!ro}
              on={runOn && runOn.mode === 'replica' && runOn.replicaId === r.id}
              onClick={() => pick({ mode: 'replica', replicaId: r.id, conn: conn.id })} />;
          })}
          <div className="qh-runon-foot">This tab only — every new tab, and this one after a reload, starts on Auto. A chosen replica skips the automatic checks. QueryHub never uses the primary instead.</div>
        </div>
      )}
    </span>
  );
}

// 2026-11-20 · Default schema of a tab (PostgreSQL). It sits after the
// database name in the target strip. The strip clips its overflow, so the menu
// is fixed to the viewport, at the button. Same menu items as RunOnToggle.
const QH_DSCHEMA_TITLE = 'Names without a schema resolve to this schema first.';
function QhSchemaPick({ schemas, schema, onSchema }) {
  const [pos, setPos] = React.useState(null);
  const open = !!pos;
  const close = React.useCallback(() => setPos(null), []);
  const wrapRef = qhUseDismiss(open, close);
  const toggle = (e) => {
    if (open) { close(); return; }
    const r = e.currentTarget.getBoundingClientRect();
    setPos({ top: r.bottom + 4, left: Math.max(8, r.left) });
  };
  const pick = (v) => { close(); onSchema(v); };
  return (
    <span className="qh-dschema" ref={wrapRef}>
      <button type="button" className={'qh-dschema-toggle' + (schema ? ' is-set' : '')}
        aria-haspopup="menu" aria-expanded={open} onClick={toggle}
        title={schema ? 'Default schema: ' + schema + '. ' + QH_DSCHEMA_TITLE : QH_DSCHEMA_TITLE}>
        <span className="qh-dschema-slash">/</span>
        {schema ? <span className="qh-dschema-v">{schema}</span> : <span className="qh-dschema-ph">schema</span>}
        <svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="3" strokeLinecap="round" strokeLinejoin="round"><path d="M6 9l6 6 6-6"/></svg>
      </button>
      {open && (
        <div className="qh-dschema-pop" role="menu" aria-label="Default schema" style={{ top: pos.top, left: pos.left }}>
          <RunOnOpt on={!schema} t="Server default" s="The server's search path decides." onClick={() => pick(null)} />
          <div className="qh-runon-sep"><span>Schemas</span></div>
          {(schemas || []).map(s => <RunOnOpt key={s} mono on={schema === s} t={s} onClick={() => pick(s)} />)}
          <div className="qh-runon-foot">{QH_DSCHEMA_TITLE}</div>
        </div>
      )}
    </span>
  );
}

// ---------- Action bar (target context + security + actions) ----------
// The bar steps down when its contents do not fit, smallest change first.
// What fits depends on the chips the query brings (tier, risks, masking, Runs
// on) and on the AI panel beside the editor, so it is measured, not a width
// breakpoint. `data-fit` lists the steps in force ("1 2" is step 2); the CSS
// next to `.qh-actionbar` says what each step hides.
//   1  the secondary buttons are icons, Runs on drops its key word
//   2  the chips are short and the selected-line count goes
//   3  the bar wraps onto a second row
// Nothing in the bar paints outside it. Before this, with the AI panel open,
// Masked and Runs on covered the panel's mode buttons, and Explain and
// Schedule sat under the panel where nobody could click them.
function qhActionBarOverflows(el) {
  const right = el.getBoundingClientRect().right - (parseFloat(getComputedStyle(el).paddingRight) || 0);
  for (const c of el.children) {
    if (c.offsetParent === null) continue;   // the schedule popover and its backdrop are fixed
    if (c.getBoundingClientRect().right > right + 0.5) return true;
  }
  return false;
}
function qhFitActionBar(el, overflows = qhActionBarOverflows, max = 3) {
  let level = 0;
  delete el.dataset.fit;
  while (level < max && overflows(el)) {
    level += 1;
    el.dataset.fit = Array.from({ length: level }, (_, i) => i + 1).join(' ');
  }
  return level;
}

function ActionBar({ timeline, onSave, canSave, pickHint, paramHint, redacted, onRevealRedacted, why, onWhy, whyNeedSched, whyErr, conn, db, connAlias, dbAlias, dbTier, classify, pii, autoApprove, tierExceedsGrant, busy, status, hasSql, onPrimary, killed, riskHints, riskTop, onExplain, isAdminUser, onOpenFleet, schedOpen, setSchedOpen, onSchedule, onCancelRun, isSuper, unmasked, onUnmask, runOnConn, runOn, onRunOn, selLines, slackResult, toSlack, onToSlack, schemas, schema, onSchema, asksUnmasked }) {
  // The schema control shows on a PostgreSQL database with two or more
  // schemas. It also shows while a schema is set, so a schema that is sent is
  // always on screen.
  const showSchema = !!(onSchema && conn && db && schemas && (schemas.length > 1 || schema));
  const runOnConflict = !!(runOnConn && runOn && runOn.mode === 'replica' && hasSql && !classify.empty && classify.tier !== 'RO');
  const where = conn && db ? conn.name + ' / ' + db.name : '';
  const verdict = qhTierVerdict(classify.tier, dbTier, tierExceedsGrant, where);
  const highRisks = (riskHints || []).filter(h => h.level !== 'low');
  const schedBtnRef = useRef(null);
  const [schedPos, setSchedPos] = useState(null);
  const [customWhen, setCustomWhen] = useState('');
  const nowLocal = new Date(Date.now() - new Date().getTimezoneOffset() * 60000).toISOString().slice(0, 16);
  const toggleSched = () => {
    if (schedOpen) { setSchedOpen(false); return; }
    const r = schedBtnRef.current.getBoundingClientRect();
    setSchedPos({ top: r.bottom + 6, right: Math.max(8, window.innerWidth - r.right) });
    setSchedOpen(true);
  };
  qhUseEscapeClose(schedOpen, () => setSchedOpen(false));
  // A super-admin's run never waits for a DBA, so it looks like a run.
  const runsNow = autoApprove || !!isSuper;
  // While the query runs, the button counts the time since the 'started' step
  // once a second (USR-035, IdP parity).
  const startedAt = busy && status === 'running' ? qhRunStartedAt(timeline) : null;
  const [clockNow, setClockNow] = useState(() => Date.now());
  useEffect(() => {
    if (!startedAt) return undefined;
    setClockNow(Date.now());
    const timer = setInterval(() => setClockNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [startedAt]);
  const runClock = startedAt ? qhRunClock(startedAt, clockNow) : null;
  let primaryLabel = qhPrimaryLabel(!!isSuper, autoApprove, selLines > 0);
  if (killed) primaryLabel = 'Paused (kill switch)';
  else if (runOnConflict && !busy) primaryLabel = 'Reads only';
  else if (busy) primaryLabel = status === 'running' ? (runClock ? 'Running · ' + runClock : 'Running…') : 'Approved — running…';
  // A request that waits for a DBA is not a button: a solid orange pill looked
  // like something to click. The action bar says the state in a pale pill and
  // keeps the one action (Withdraw) as a ghost button beside it.
  const waitingForDba = busy && status === 'pending';
  // The fit steps (qhFitActionBar) are measured, like `.qh-tree.is-narrow` and
  // for the same reason: `container-type` would make this bar a containing
  // block and take the mask popover's position with it. They are set on the
  // element, not in state, so a step change does not render the bar again.
  // The key skips the measurement when neither the width nor the text changed:
  // a keystroke in the editor renders the bar but changes neither.
  const barRef = useRef(null);
  const fitKey = useRef('');
  const refit = React.useCallback((force) => {
    const el = barRef.current;
    if (!el) return;
    const key = el.clientWidth + '|' + el.textContent;
    if (!force && key === fitKey.current) return;
    fitKey.current = key;
    qhFitActionBar(el);
  }, []);
  React.useLayoutEffect(() => refit(false));
  useEffect(() => {
    const el = barRef.current;
    if (!el) return;
    const onSize = () => refit(false);
    // Web fonts change every width once they load.
    if (document.fonts && document.fonts.ready) document.fonts.ready.then(() => refit(true));
    if (typeof ResizeObserver === 'undefined') {
      window.addEventListener('resize', onSize);
      return () => window.removeEventListener('resize', onSize);
    }
    const ro = new ResizeObserver(onSize);
    ro.observe(el);
    return () => ro.disconnect();
  }, [refit]);

  return (
    <div className="qh-actionbar" ref={barRef}>
      {waitingForDba ? (
        <span className="qh-wait-pill" role="status" title="A DBA decides this request. You can withdraw it until then.">
          <span className="qh-pulse" />Waiting for a DBA
        </span>
      ) : (
      <button className={'qh-btn qh-btn-primary qh-run' + (runsNow ? '' : ' is-approval') + (busy ? ' is-waiting' : '')}
        data-kbd={QH_KBD.run}
        onClick={() => onPrimary()} disabled={!hasSql || busy || tierExceedsGrant || killed || runOnConflict}
        title={runOnConflict ? 'This tab runs on ' + runOn.name + ', and a replica runs read-only statements only. Switch Runs on to Auto or Primary, or make the statement read-only.' : undefined}>
        {busy && <span className="qh-spin light" />}
        {!busy && runsNow && <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinejoin="round"><path d="M7 5v14l11-7z"/></svg>}
        {!busy && !runsNow && <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M22 2 11 13M22 2l-7 20-4-9-9-4z"/></svg>}
        {primaryLabel}
      </button>
      )}
      {selLines > 0 && !busy && <span className="qh-sel-lines qh-sel-count">{selLines === 1 ? '1 line selected' : selLines + ' lines selected'}</span>}
      {slackResult && (
        <label className="qh-sel-lines" style={{ display: 'inline-flex', alignItems: 'center', gap: 6, cursor: 'pointer' }}
          title="You always get the result here. Tick this to get it in Slack too.">
          <input type="checkbox" checked={!!toSlack} disabled={busy} onChange={(e) => onToSlack(e.target.checked)} />
          <span className="qh-ab-long">Also send the result to Slack</span><span className="qh-ab-short">Slack too</span>
        </label>
      )}

      {/* One button for "stop this", from the moment there is something to
          stop. What it DOES depends on how far the request got, and the label
          says which — they are genuinely different acts, and one word for both
          would leave the user unsure whether their query already touched the
          database:
            pending / approved   it has not run: withdraw the request, which
                                 also takes it off the admins' queue.
            running              it is on the database now: the server cancels
                                 the backend and escalates to closing the
                                 connection when the cancel does not land,
                                 because a backend blocked writing results
                                 ignores a cancel outright (measured: a 300s
                                 statement timeout still running at 578s).
          Anything terminal hides it — there is nothing left to take back, and
          offering the button would imply there is. */}
      {onCancelRun && (status === 'running' || status === 'pending' || status === 'approved') && (
        <button className={'qh-btn qh-btn-ghost qh-cancel-run' + (status === 'running' ? ' is-terminate' : '')}
          onClick={() => onCancelRun()}
          title={status === 'running'
            ? 'Stop this query on the database'
            : 'Withdraw this request before it runs'}>
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none"
               stroke="currentColor" strokeWidth="2" strokeLinejoin="round">
            <rect x="6" y="6" width="12" height="12" rx="1.5" />
          </svg>
          {status === 'running' ? 'Stop' : 'Withdraw'}
        </button>
      )}

      <div className="qh-ab-div" />

      <div className="qh-target">
        {/* The toolbar KEEPS its env tag on purpose: this is the line you read
            just before pressing Run, so PROD belongs here even though the list
            no longer repeats it on every row. And when the chosen connection is
            disabled, say it here loudest — it is the last moment before the
            query goes to a retired instance that will answer anyway. */}
        {conn && conn.disabled && <span className="qh-conn-off" title="Disabled — retired or parked. It will still answer, with stale data.">disabled</span>}
        {/* 2026-10-23 · Who runs the machine and what it is, before the name, as the portal's design shows it: provider logo, env tag, engine logo, then name / db. A connection with no provider tag shows no logo, not a placeholder. */}
        {conn && qhProvider(conn) && <img className="qh-prov-logo qh-target-prov" src={qhProviderLogo(qhTags(conn).provider)} alt={qhProvider(conn).label} title={qhHosting(conn) || qhProvider(conn).label} draggable={false} />}
        {conn && <span className={'qh-envtag-sm env-' + conn.env} title={conn.env}>{qhEnvChipWord(conn.env)}</span>}
        {conn && <img className="qh-engine-logo qh-target-eng" src={qhEngineLogo(conn)} alt={qhEngine(conn).label} title={qhEngine(conn).label} draggable={false} />}
        {/* The alias, not a dash: naming WHICH target is unreachable is the
            difference between a broken tab and an answerable one. */}
        <span className={'qh-target-conn' + (!conn && connAlias ? ' is-gone' : '')}>{conn ? conn.name : (connAlias || '—')}</span>
        <span className="qh-target-slash">/</span>
        {/* 2026-12-05: the badge of the person's own tier left the strip. The
            "can I run this?" chip on the right says it, and the database name
            keeps it on hover. */}
        <span className={'qh-target-db' + (!db && dbAlias ? ' is-gone' : '')}
          title={db ? 'You have ' + qhTierProse(dbTier) + ' on ' + where : undefined}>{db ? db.name : (dbAlias || '—')}</span>
        {showSchema && <QhSchemaPick schemas={schemas} schema={schema || null} onSchema={onSchema} />}
        {pickHint && <span className="qh-target-hint" title={QH_PICK_HINT}>{QH_PICK_HINT}</span>}
        {paramHint && <span className="qh-target-hint qh-params-hint" title={paramHint}>{paramHint}</span>}
      </div>

      <div className="qh-ab-spacer" />

      {hasSql && !classify.empty && (
        <div className="qh-sec">
          {/* One chip answers "can I run this?" (2026-12-05). Green: the grant
              covers the query. Red: it does not, and the chip says what the
              query needs and what you have. It took the place of the tier code
              badge and the separate "exceeds your grant" warning. */}
          <span className={'qh-sec-badge qh-verdict ' + (verdict.ok ? 'is-ok' : 'is-over')} title={verdict.title} role="status">
            {verdict.ok
              ? <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M5 12.5l4.5 4.5L19 7.5"/></svg>
              : <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"/></svg>}
            <span className="qh-sec-label">{verdict.text}</span>
            <span className="qh-ab-short">{verdict.short}</span>
          </span>
          {classify.multi && <span className="qh-sec-multi">{classify.statements.length} statements</span>}
          {/* Said before Run, not after a 422 (CODE 2026-09-23 §5). */}
          {redacted > 0 && (
            <span className="qh-redact-chip" role="button" tabIndex={0} onClick={onRevealRedacted} onKeyDown={(e) => { if (e.key === 'Enter') onRevealRedacted(); }}
              title="QueryHub never stores a password. QueryHub hid this one when you saved the statement. Type it again before you run.">
              <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><rect x="5" y="11" width="14" height="10" rx="2" /><path d="M8 11V7a4 4 0 018 0v4" /></svg>
              Password hidden — type it again
            </span>
          )}
          {highRisks.length > 0 && (
            <span className={'qh-risk-chip risk-' + riskTop} title={highRisks.map(h => h.text).join('\n')} onClick={onExplain}>
              <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M10.3 3.9 1.8 18a2 2 0 001.7 3h17a2 2 0 001.7-3L14.7 3.9a2 2 0 00-3.4 0z"/><path d="M12 9v4M12 17h.01"/></svg>
              {highRisks.length} risk{highRisks.length > 1 ? 's' : ''}
            </span>
          )}
          {/* Masking. For a developer this is a statement of fact; for a
              super-admin the same chip is the switch, so the state and the one
              control that can change it are a single object. */}
          {isSuper || asksUnmasked ? (
            <>
              <MaskToggle unmasked={unmasked} pii={pii} onUnmask={onUnmask} asks={asksUnmasked} />
              {runOnConn && <RunOnToggle conn={runOnConn} runOn={runOn} tier={classify.tier} onRunOn={onRunOn} />}
            </>
          ) : (pii.columns.length > 0 || pii.star) && (
            <span className="qh-pii-chip" title={pii.columns.map(c => c.label).join(', ')}>
              <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><rect x="4" y="10" width="16" height="10" rx="2"/><path d="M8 10V7a4 4 0 018 0v3"/></svg>
              <span className="qh-ab-long">{pii.star ? 'PII may be masked' : pii.columns.length + ' PII column' + (pii.columns.length > 1 ? 's' : '') + ' masked'}</span>
              <span className="qh-ab-short">{pii.star ? 'PII' : pii.columns.length + ' masked'}</span>
            </span>
          )}
        </div>
      )}

      <div className="qh-ab-actions">
        <button className="qh-btn qh-btn-ghost qh-ab-framed" onClick={onExplain} disabled={!hasSql || busy || (classify && !['RO', 'RW'].includes(classify.tier))} title={classify && classify.tier === 'DDL' ? "EXPLAIN can't plan DDL (ALTER/CREATE/DROP) — only RO & RW queries" : "EXPLAIN + risk hints — plans the query, never executes"}>
          {/* A plan tree, as EXPLAIN output is a tree (2026-12-05). The
              magnifier read as zoom. */}
          <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><rect x="9" y="3" width="6" height="4" rx="1"/><rect x="3" y="17" width="6" height="4" rx="1"/><rect x="15" y="17" width="6" height="4" rx="1"/><path d="M12 7v5M6 17v-2.5h12V17"/></svg>
          <span className="qh-ab-blabel">Explain</span>
        </button>
        {/* Admins only. The web Batch button left on 2026-12-05: nobody used it
            from the web, and it sent every open tab by default. Slack keeps
            /sql batch. */}
        {isAdminUser && (
          <button className="qh-btn qh-btn-ghost qh-ab-framed" onClick={onOpenFleet} disabled={!hasSql || busy || killed} title={hasSql ? 'Run this query on several databases with one approval. Admins only.' : 'Write SQL in this tab first'}>
            <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><ellipse cx="12" cy="5" rx="8" ry="3"/><path d="M4 5v6c0 1.7 3.6 3 8 3s8-1.3 8-3V5M4 11v6c0 1.7 3.6 3 8 3s8-1.3 8-3v-6"/></svg>
            <span className="qh-ab-blabel">Run on several databases</span>
          </button>
        )}
        <button ref={schedBtnRef} className="qh-btn qh-btn-ghost" onClick={toggleSched} disabled={!hasSql || busy} title="Schedule this query to run later">
          <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><circle cx="12" cy="13" r="8"/><path d="M12 9v4l2.5 1.5M9 2h6"/></svg>
          <span className="qh-ab-blabel">Schedule</span>
        </button>
        {onSave && (
          <button className="qh-btn qh-btn-ghost qh-ab-save" onClick={() => onSave()} disabled={!hasSql || !canSave}
            title={!canSave ? 'Pick a connection and a database first' : 'Save this query to Saved'}>
            {/* A star, as the Saved panel marks it. */}
            <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinejoin="round" aria-hidden="true"><path d="M12 3l2.6 5.3 5.9.9-4.3 4.1 1 5.8L12 16.9 6.8 19.2l1-5.8L3.5 9.2l5.9-.9z"/></svg>
            <span className="qh-ab-blabel">Save</span>
          </button>
        )}
      </div>

      {schedOpen && schedPos && (
        <>
          <div className="qh-ctx-backdrop" onClick={() => setSchedOpen(false)} onContextMenu={(e) => { e.preventDefault(); setSchedOpen(false); }} />
          <div className="qh-sched-pop" style={{ position: 'fixed', top: schedPos.top, right: schedPos.right, zIndex: 91 }} onClick={(e) => e.stopPropagation()}>
            <div className="qh-sched-title">Schedule this query</div>
            {runOn && <div className="qh-sched-note">{qhSchedRunOnLine(runOn.mode, runOn.name)}</div>}
            {/* A schedule can create the requirement on its own: the grant that
                would auto-approve this now may be gone at the run time. */}
            {whyNeedSched && (
              <div className={'qh-sched-why' + (whyErr && !String(why || '').trim() ? ' is-err' : '')}>
                <label className="qh-sched-clabel">Reason (required to schedule)</label>
                <input className="qh-sched-cinput" value={why || ''} autoFocus
                  onChange={(e) => onWhy(e.target.value)} placeholder="Why this needs to run" />
                <div className="qh-sched-note">Scheduled requests always carry one — a grant can expire before the run time.</div>
              </div>
            )}
            {['In 1 hour', 'Tonight 02:00', 'Tomorrow 09:00'].map(w => (
              <button key={w} className="qh-sched-opt" onClick={() => onSchedule(w)}>{w}</button>
            ))}
            <div className="qh-ctx-sep" />
            <div className="qh-sched-custom">
              <label className="qh-sched-clabel">Custom date &amp; time</label>
              <input type="datetime-local" className="qh-sched-cinput" value={customWhen} min={nowLocal} onChange={(e) => setCustomWhen(e.target.value)} />
              <button className="qh-btn qh-btn-primary qh-btn-sm" disabled={!customWhen} onClick={() => onSchedule(customWhen.replace('T', ' '))}>Schedule</button>
            </div>
          </div>
        </>
      )}
    </div>
  );
}

// ---------- Destructive statement — the server asks before it runs ----------
// A super-admin is not refused a DROP, a TRUNCATE or an UPDATE with no WHERE:
// the request comes back as a question with the consequence spelled out, and
// confirming re-sends the identical request. The reasons are the SERVER's
// sentences, rendered exactly as sent — they name what specifically is lost, and
// any paraphrase would drop the part worth reading.
//
// Cancel is the easy act: Escape, click-away, and it holds the initial focus, so
// Enter is always the safe answer. Confirming is a deliberate click on a
// danger-weighted button — and nothing more than that. This is a working tool
// someone uses dozens of times a day: no typing the table name, no countdown.
// 2026-10-24: a red icon tile, the target as a chip (provider logo, env tag,
// engine logo, name / db), the statement echoed in a scrollable code box, a solid
// red primary button and a ghost Cancel. Cancel carries `data-autofocus`, so the
// dialog opens with Cancel focused (QhModal reads the marker) and Enter still
// cancels. Escape cancels. Confirming stays a deliberate click.
function ConfirmRunModal({ reasons, target, env, tier, scheduled, sql, conn, onConfirm, onCancel }) {
  return (
    <QhModal onClose={onCancel} panelClass="qh-conf-modal">
      <div className="qh-modal-head">
        <div className="qh-conf-headrow">
          <span className="qh-conf-ic" aria-hidden="true">
            <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M10.3 3.9 1.8 18a2 2 0 001.7 3h17a2 2 0 001.7-3L14.7 3.9a2 2 0 00-3.4 0z"/><path d="M12 9v4M12 17h.01"/></svg>
          </span>
          <div>
            <div className="qh-modal-title">{reasons.length > 1 ? 'Confirm before these run' : 'Confirm before this runs'}</div>
            <div className="qh-modal-sub">Nothing ran. {scheduled ? 'The schedule is not set' : 'The database has not changed'}. Read what this does, then confirm.</div>
          </div>
        </div>
      </div>
      <div className="qh-modal-body">
        <div className="qh-conf-target">
          {conn && qhProvider(conn) && <img className="qh-prov-logo qh-conf-prov" src={qhProviderLogo(qhTags(conn).provider)} alt={qhProvider(conn).label} draggable={false} />}
          {env && <span className={'qh-envtag-sm env-' + env} title={env}>{qhEnvChipWord(env)}</span>}
          {conn && <img className="qh-engine-logo qh-conf-eng" src={qhEngineLogo(conn)} alt={qhEngine(conn).label} draggable={false} />}
          <span className="qh-conf-tgt">{target}</span>
          {tier && <TierBadge tier={tier} sm />}
        </div>
        {sql ? <pre className="qh-conf-sql" tabIndex={0} aria-label="The statement"><code>{sql}</code></pre> : null}
        <ul className="qh-conf-reasons">
          {reasons.map((r, i) => (
            <li key={i} className="qh-conf-reason">
              <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M10.3 3.9 1.8 18a2 2 0 001.7 3h17a2 2 0 001.7-3L14.7 3.9a2 2 0 00-3.4 0z"/><path d="M12 9v4M12 17h.01"/></svg>
              <span>{r}</span>
            </li>
          ))}
        </ul>
      </div>
      <div className="qh-modal-foot">
        <button className="qh-btn qh-btn-ghost" data-autofocus onClick={onCancel}>Cancel</button>
        <button className="qh-btn qh-conf-go" onClick={onConfirm}>{scheduled ? 'Schedule it' : 'Run it'}</button>
      </div>
    </QhModal>
  );
}

// ---------- Parameter values: Run asks before it sends (2026-11-20) ----------
// A parameter as the person wrote it: `:id`, `${id}` or `{{id}}`.
function qhAppParamTag(form, name) {
  if (form === '${') return '${' + name + '}';
  if (form === '{{') return '{{' + name + '}}';
  return ':' + name;
}

// One row per parameter name: the value and a Text / SQL toggle. Text is quoted
// for the engine. SQL goes in as typed. The type follows qhParamGuessMode until
// the person picks one. The preview shows the SQL that Continue sends. An empty
// SQL value keeps the parameter text in the preview and disables Continue.
// Enter in a field continues. Escape cancels (QhModal).
function QhParamsDialog({ names, initial, engineId, sql, onContinue, onCancel }) {
  const text = sql || '';
  const found = React.useMemo(() => qhFindParams(text, engineId), [text, engineId]);
  const [vals, setVals] = React.useState(() => {
    const init = initial || {};
    const out = {};
    for (const n of names) {
      const p = init[n];
      const v = p && p.v != null ? String(p.v) : '';
      out[n] = p && p.picked ? { v, mode: p.mode === 'sql' ? 'sql' : 'text', picked: true } : { v, mode: null, picked: false };
    }
    return out;
  });
  const values = {};
  for (const n of names) {
    const x = vals[n] || { v: '', mode: null, picked: false };
    values[n] = { v: x.v, mode: x.picked ? x.mode : qhParamGuessMode(x.v), picked: x.picked };
  }
  const emptySql = (n) => values[n].mode === 'sql' && !values[n].v.trim();
  const blocked = names.some(emptySql);
  const ready = found.filter(p => values[p.name] && !emptySql(p.name));
  const finalSql = qhApplyParams(text, ready, values, engineId);
  const setVal = (n, v) => setVals(s => ({ ...s, [n]: { ...(s[n] || { mode: null, picked: false }), v } }));
  const setMode = (n, mode) => setVals(s => ({ ...s, [n]: { ...(s[n] || { v: '' }), mode, picked: true } }));
  const go = () => { if (!blocked) onContinue(values, finalSql); };
  const formOf = (n) => { const p = found.find(f => f.name === n); return p ? p.form : ':'; };
  return (
    <QhModal onClose={onCancel} panelClass="qh-params-modal">
      <div className="qh-modal-head">
        <div>
          <div className="qh-modal-title">Parameter values</div>
          <div className="qh-modal-sub">Type a value for each parameter. Only the final SQL is sent.</div>
        </div>
      </div>
      <div className="qh-modal-body">
        {names.map((n, i) => {
          const tag = qhAppParamTag(formOf(n), n);
          const mode = values[n].mode;
          return (
            <div key={n} className="qh-params-row">
              <span className="qh-params-name">{tag}</span>
              <input className="qh-params-input" type="text" value={values[n].v} spellCheck={false} autoComplete="off"
                aria-label={'Value for ' + tag} {...(i === 0 ? { 'data-autofocus': true } : null)}
                onChange={(e) => setVal(n, e.target.value)}
                onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); go(); } }} />
              <span className="qh-params-mode" role="group" aria-label={'Type of ' + tag}>
                <button type="button" className={'qh-params-mode-btn' + (mode === 'text' ? ' on' : '')} aria-pressed={mode === 'text'}
                  onClick={() => setMode(n, 'text')}>Text</button>
                <button type="button" className={'qh-params-mode-btn' + (mode === 'sql' ? ' on' : '')} aria-pressed={mode === 'sql'}
                  onClick={() => setMode(n, 'sql')}>SQL</button>
              </span>
            </div>
          );
        })}
        <pre className="qh-params-preview" tabIndex={0} aria-label="The SQL that runs"><code>{finalSql}</code></pre>
      </div>
      <div className="qh-modal-foot">
        <button className="qh-btn qh-btn-ghost" onClick={onCancel}>Cancel</button>
        <button className="qh-btn qh-btn-primary" disabled={blocked} onClick={go}>Continue</button>
      </div>
    </QhModal>
  );
}

// ---------- Unsaved-changes on close ----------
function CloseConfirmModal({ victims, dest, setDest, onSave, onDiscard, onCancel }) {
  const many = victims.length > 1;
  return (
    <QhModal onClose={onCancel}>
      <div className="qh-modal-head">
        <div>
          <div className="qh-modal-title">Save changes before closing?</div>
          <div className="qh-modal-sub">{many ? victims.length + ' tabs have' : 'This tab has'} unsaved edits. Save {many ? 'them' : 'it'} to <b>Saved</b>, or close without saving.</div>
        </div>
        <button className="qh-icon-btn" onClick={onCancel} aria-label="Close"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round"><path d="M6 6l12 12M18 6L6 18"/></svg></button>
      </div>
      <div className="qh-modal-body">
        <div className="qh-closelist">
          {victims.map(v => (
            <div key={v.id} className="qh-closelist-row">
              <span className={'qh-tab-dot tier-' + qhClassify(v.sql).tier.toLowerCase()} />
              <span className="qh-closelist-name">{v.name}</span>
              <span className="qh-closelist-meta">{v.conn} · {v.db}</span>
            </div>
          ))}
        </div>
        <div className="qh-field">
          <div className="qh-field-lbl">Save to</div>
          <div className="qh-seg">
            <button className={'qh-seg-opt' + (dest === 'server' ? ' is-active' : '')} onClick={() => setDest('server')}>
              <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><rect x="2" y="3" width="20" height="8" rx="2"/><rect x="2" y="13" width="20" height="8" rx="2"/><path d="M6 7h.01M6 17h.01"/></svg>
              Server · synced
            </button>
            <button className={'qh-seg-opt' + (dest === 'local' ? ' is-active' : '')} onClick={() => setDest('local')}>
              <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><rect x="2" y="4" width="20" height="14" rx="2"/><path d="M8 21h8M12 18v3"/></svg>
              This browser
            </button>
          </div>
        </div>
      </div>
      <div className="qh-modal-foot" style={{ justifyContent: 'space-between' }}>
        <button className="qh-btn qh-btn-danger" onClick={onDiscard}>Don't save</button>
        <div style={{ display: 'flex', gap: 10 }}>
          <button className="qh-btn qh-btn-ghost" onClick={onCancel}>Cancel</button>
          <button className="qh-btn qh-btn-primary" onClick={onSave}>Save and close</button>
        </div>
      </div>
    </QhModal>
  );
}

// ---------- Save workspace as a named session ----------
function SessionSaveModal({ defaultName, onSave, onCancel }) {
  const [name, setName] = useState(defaultName || '');
  const [dest, setDest] = useState('server');
  const submit = () => { if (name.trim()) onSave(name, dest); };
  return (
    <QhModal onClose={onCancel}>
      <div className="qh-modal-head">
        <div>
          <div className="qh-modal-title">Save workspace</div>
          <div className="qh-modal-sub">Save every open tab as one named session. Restore it later from the <b>Sessions</b> panel — on this browser, or any device if synced.</div>
        </div>
        <button className="qh-icon-btn" onClick={onCancel} aria-label="Close"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round"><path d="M6 6l12 12M18 6L6 18"/></svg></button>
      </div>
      <div className="qh-modal-body">
        <div className="qh-field">
          <div className="qh-field-lbl">Session name</div>
          <input className="qh-input" autoFocus value={name} placeholder="e.g. Payments incident — Jul 15"
            onChange={(e) => setName(e.target.value)} onKeyDown={(e) => { if (e.key === 'Enter') submit(); }} />
        </div>
        <div className="qh-field">
          <div className="qh-field-lbl">Save to</div>
          <div className="qh-seg">
            <button className={'qh-seg-opt' + (dest === 'server' ? ' is-active' : '')} onClick={() => setDest('server')}>
              <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><rect x="2" y="3" width="20" height="8" rx="2"/><rect x="2" y="13" width="20" height="8" rx="2"/><path d="M6 7h.01M6 17h.01"/></svg>
              Server · synced
            </button>
            <button className={'qh-seg-opt' + (dest === 'local' ? ' is-active' : '')} onClick={() => setDest('local')}>
              <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><rect x="2" y="4" width="20" height="14" rx="2"/><path d="M8 21h8M12 18v3"/></svg>
              This browser
            </button>
          </div>
        </div>
      </div>
      <div className="qh-modal-foot">
        <button className="qh-btn qh-btn-ghost" onClick={onCancel}>Cancel</button>
        <button className="qh-btn qh-btn-primary" disabled={!name.trim()} onClick={submit}>Save workspace</button>
      </div>
    </QhModal>
  );
}

// ---------- Delete a saved query or a saved workspace ----------
function DeleteConfirmModal({ ask, busy, onConfirm, onCancel }) {
  const what = ask.kind === 'saved' ? 'saved query' : 'workspace';
  return (
    <QhModal onClose={onCancel}>
      <div className="qh-modal-head">
        <div>
          <div className="qh-modal-title">Delete the {what}?</div>
          <div className="qh-modal-sub">QueryHub deletes “{ask.name}”{ask.server ? ' from the server' : ' from this browser'}. You cannot undo this.</div>
        </div>
        <button className="qh-icon-btn" onClick={onCancel} aria-label="Close"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round"><path d="M6 6l12 12M18 6L6 18"/></svg></button>
      </div>
      <div className="qh-modal-foot">
        <button className="qh-btn qh-btn-ghost" disabled={busy} onClick={onCancel}>Keep</button>
        <button className="qh-btn qh-btn-danger" autoFocus disabled={busy} onClick={onConfirm}>{busy ? 'Deleting…' : 'Delete'}</button>
      </div>
    </QhModal>
  );
}

// ---------- Download a tab's SQL as a .sql file ----------
function DownloadSqlModal({ defaultName, onConfirm, onCancel }) {
  const [name, setName] = useState(defaultName || 'query.sql');
  const canPick = typeof window !== 'undefined' && 'showSaveFilePicker' in window;
  const clean = (name || '').trim();
  const submit = () => { if (clean) onConfirm(clean); };
  return (
    <QhModal onClose={onCancel}>
      <div className="qh-modal-head">
        <div>
          <div className="qh-modal-title">Download query</div>
          <div className="qh-modal-sub">Save this query to your computer as a <b>.sql</b> file.</div>
        </div>
        <button className="qh-icon-btn" onClick={onCancel} aria-label="Close"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round"><path d="M6 6l12 12M18 6L6 18"/></svg></button>
      </div>
      <div className="qh-modal-body">
        <div className="qh-field">
          <div className="qh-field-lbl">File name</div>
          <input className="qh-input" autoFocus value={name} onChange={(e) => setName(e.target.value)}
            onFocus={(e) => { const d = e.target.value.lastIndexOf('.'); e.target.setSelectionRange(0, d > 0 ? d : e.target.value.length); }}
            onKeyDown={(e) => { if (e.key === 'Enter') submit(); }} placeholder="query.sql" />
        </div>
        <div className="qh-field">
          <div className="qh-field-lbl">Saves to</div>
          <div className="qh-dl-dest">
            <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><path d="M3 7a2 2 0 012-2h4l2 2h8a2 2 0 012 2v8a2 2 0 01-2 2H5a2 2 0 01-2-2V7z"/></svg>
            {canPick ? 'A save dialog will open so you can choose the folder.' : "Your browser’s downloads folder."}
          </div>
        </div>
      </div>
      <div className="qh-modal-foot">
        <button className="qh-btn qh-btn-ghost" onClick={onCancel}>Cancel</button>
        <button className="qh-btn qh-btn-primary" disabled={!clean} onClick={submit}>Download</button>
      </div>
    </QhModal>
  );
}

// ---------- Feedback / bug report ----------
function FeedbackModal({ user, view, onClose, onSubmit }) {
  const [type, setType] = useState('bug');
  const [subject, setSubject] = useState('');
  const [details, setDetails] = useState('');
  const [severity, setSeverity] = useState('med');
  const valid = subject.trim() && details.trim();
  const submit = () => { if (valid) onSubmit({ type, subject: subject.trim(), details: details.trim(), severity: type === 'bug' ? severity : null }); };
  return (
    <QhModal onClose={onClose}>
      <div className="qh-modal-head">
        <div>
          <div className="qh-modal-title">{type === 'bug' ? 'Report a bug' : 'Send feedback'}</div>
          <div className="qh-modal-sub">Report a problem or share an idea — it goes straight to the QueryHub team.</div>
        </div>
        <button className="qh-icon-btn" onClick={onClose} aria-label="Close"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round"><path d="M18 6 6 18M6 6l12 12"/></svg></button>
      </div>
      <div className="qh-modal-body">
        <div className="qh-field">
          <div className="qh-field-lbl">What is this?</div>
          <div className="qh-seg">
            <button className={'qh-seg-opt' + (type === 'bug' ? ' is-active' : '')} onClick={() => setType('bug')}>
              <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><path d="M8 6V4a4 4 0 018 0v2M6 10h12v5a6 6 0 01-12 0zM2 13h4M18 13h4M4 8l2 1.5M20 8l-2 1.5M4 18l2-1.5M20 18l-2-1.5"/></svg>
              Bug report
            </button>
            <button className={'qh-seg-opt' + (type === 'idea' ? ' is-active' : '')} onClick={() => setType('idea')}>
              <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round"><path d="M9 18h6M10 22h4M12 2a7 7 0 00-4 12.7c.6.5 1 1.3 1 2.1h6c0-.8.4-1.6 1-2.1A7 7 0 0012 2z"/></svg>
              Idea / feedback
            </button>
          </div>
        </div>
        {type === 'bug' && (
          <div className="qh-field">
            <div className="qh-field-lbl">Severity</div>
            <div className="qh-seg">
              {[['low', 'Low'], ['med', 'Medium'], ['high', 'High']].map(([v, l]) => (
                <button key={v} className={'qh-seg-opt' + (severity === v ? ' is-active' : '')} onClick={() => setSeverity(v)}>{l}</button>
              ))}
            </div>
          </div>
        )}
        <div className="qh-field">
          <div className="qh-field-lbl">{type === 'bug' ? 'Summary' : 'Subject'}</div>
          <input className="qh-input" autoFocus value={subject} onChange={(e) => setSubject(e.target.value)}
            placeholder={type === 'bug' ? 'e.g. Results grid freezes on the 1000-row page' : 'e.g. Let me pin favourite connections'} />
        </div>
        <div className="qh-field">
          <div className="qh-field-lbl">{type === 'bug' ? 'What happened?' : 'Details'}</div>
          <textarea className="qh-input qh-textarea" rows={5} value={details} onChange={(e) => setDetails(e.target.value)}
            placeholder={type === 'bug' ? 'Steps to reproduce, what you expected, and what happened instead.' : 'Tell us what would make QueryHub better.'} />
        </div>
        <div className="qh-fb-meta">
          <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round"><circle cx="12" cy="12" r="9"/><path d="M12 11v5M12 8h.01"/></svg>
          Attached automatically: {view === 'admin' ? 'Admin panel' : 'Developer view'} · {(user && qhPersonName(user.name)) || 'you'} · browser &amp; app version
        </div>
      </div>
      <div className="qh-modal-foot">
        <button className="qh-btn qh-btn-ghost" onClick={onClose}>Cancel</button>
        <button className="qh-btn qh-btn-primary" disabled={!valid} onClick={submit}>{type === 'bug' ? 'Send bug report' : 'Send feedback'}</button>
      </div>
    </QhModal>
  );
}

// ---------- Fleet run modal ----------
// One SQL text on many (connection, database) pairs, one bundle, one approval.
// The selection is a Set of pair keys. Filters change only what is shown, never
// what is selected. A pair whose granted tier does not cover the SQL tier can
// never be selected. onSubmit({ pairs, onFailure, why }) returns a promise that
// resolves to null on success or to the server message on a refusal.
function FleetModal({ tab, connections, onClose, onSubmit, recent }) {
  const [meta, setMeta] = useState({});
  const [verdict, setVerdict] = useState(null);
  const [sel, setSel] = useState(() => new Set());
  const [f, setF] = useState({ glob: '', engine: '', env: '', tag: '', owner: '' });
  const [choice, setChoice] = useState(null);
  const [why, setWhy] = useState('');
  const [whyErr, setWhyErr] = useState(false);
  const [typed, setTyped] = useState('');
  const [err, setErr] = useState('');
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    let live = true;
    Promise.resolve().then(() => qhApi.adminConnections())
      .then(r => {
        if (!live) return;
        const m = {};
        ((r && r.connections) || []).forEach(c => { m[c.id] = { tags: c.tags, owners: c.owners }; });
        setMeta(m);
      }, () => {});
    return () => { live = false; };
  }, []);
  // The tier decision follows the CURRENT tab. A change of SQL or target
  // (another window) asks again and drops the old verdict at once.
  useEffect(() => {
    let live = true;
    setVerdict(null);
    Promise.resolve().then(() => qhApi.classify({ connectionId: tab.conn, databaseId: tab.db, sql: tab.sql }))
      .then(r => { if (live) setVerdict(r || null); }, () => {});
    return () => { live = false; };
  }, [tab.conn, tab.db, tab.sql]);
  const fleetSchema = qhTabDefaultSchema((connections || []).find(c => c.id === tab.conn), tab.schema);
  const tier = (verdict && verdict.tier) || 'RW';
  const pairs = qhFleetPairs(connections, meta);
  const uniq = (xs) => [...new Set(xs.filter(Boolean))].sort();
  const engines = uniq(pairs.map(p => p.engine));
  const envs = uniq(pairs.map(p => p.env));
  const owners = uniq([].concat(...pairs.map(p => p.owners || [])));
  const shown = qhFleetFilter(pairs, f);
  // Only pairs that cover the tier count. This also prunes a pair that stops
  // covering once the real tier arrives.
  const chosen = pairs.filter(p => sel.has(p.key) && qhFleetCovers(p, tier));
  const n = chosen.length;
  const onFailure = choice || qhFleetDefaultOnFailure(tier);
  const needConfirm = tier === 'RW' || tier === 'DDL';
  const confirmed = !needConfirm || typed.trim() === String(n);
  const needWhy = qhNeedsWhyWhenReviewed(verdict);
  const chips = (recent || []).filter(r => r !== why).slice(0, 2);
  const setFilter = (k, v) => setF(o => ({ ...o, [k]: v }));
  const toggle = (p) => {
    if (!qhFleetCovers(p, tier)) return;
    setSel(s => { const t = new Set(s); if (t.has(p.key)) t.delete(p.key); else t.add(p.key); return t; });
  };
  const selectShown = () => setSel(s => { const t = new Set(s); shown.forEach(p => { if (qhFleetCovers(p, tier)) t.add(p.key); }); return t; });
  const clearAll = () => setSel(new Set());
  const go = () => {
    if (busy || !n || !confirmed) return;
    if (needWhy && !why.trim()) { setWhyErr(true); return; }
    setBusy(true); setErr('');
    Promise.resolve(onSubmit({ pairs: chosen.slice(), onFailure, why: why.trim() }))
      .then(m => { if (m) { setErr(m); setBusy(false); } }, e => { setErr((e && e.message) || 'The run failed.'); setBusy(false); });
  };
  const opts = (xs) => xs.map(x => <option key={x} value={x}>{x}</option>);
  return (
    <QhModal onClose={onClose} panelClass="qh-fleetm-panel">
      <div className="qh-modal-head">
        <div>
          <div className="qh-modal-title">Run on several databases</div>
          <div className="qh-modal-sub">One SQL text on many databases. One approval covers all of them.</div>
        </div>
        <button className="qh-icon-btn" onClick={onClose} aria-label="Close"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round"><path d="M6 6l12 12M18 6L6 18"/></svg></button>
      </div>
      <div className="qh-modal-body">
        <pre className="qh-fleetm-sql">{tab.sql}</pre>
        {fleetSchema && <div className="qh-modal-sub qh-fleetm-schema">This run ignores the default schema of this tab ({fleetSchema}). Use schema-qualified names.</div>}
        <div className="qh-fleetm-filters">
          <input className="qh-input" value={f.glob} placeholder="Server name (glob, for example exc-*)" aria-label="Server name filter" onChange={(e) => setFilter('glob', e.target.value)} />
          <select className="qh-input" value={f.engine} aria-label="Engine" onChange={(e) => setFilter('engine', e.target.value)}><option value="">Engine</option>{opts(engines)}</select>
          <select className="qh-input" value={f.env} aria-label="Environment" onChange={(e) => setFilter('env', e.target.value)}><option value="">Environment</option>{opts(envs)}</select>
          <input className="qh-input" value={f.tag} placeholder="Tag (key=value)" aria-label="Tag filter" onChange={(e) => setFilter('tag', e.target.value)} />
          <select className="qh-input" value={f.owner} aria-label="Owner team" onChange={(e) => setFilter('owner', e.target.value)}><option value="">Owner team</option>{opts(owners)}</select>
        </div>
        <div className="qh-fleetm-bar">
          <button type="button" className="qh-btn qh-btn-ghost" onClick={selectShown}>Select all shown</button>
          <button type="button" className="qh-btn qh-btn-ghost" onClick={clearAll}>Clear all</button>
          <span className="qh-fleetm-count">{n} of {pairs.length} selected</span>
        </div>
        <div className="qh-batch-list qh-fleetm-list">
          {shown.map(p => {
            const ok = qhFleetCovers(p, tier);
            const on = ok && sel.has(p.key);
            return (
              <label key={p.key} className={'qh-batch-item qh-fleetm-row' + (on ? ' is-on' : '') + (ok ? '' : ' is-off')} title={ok ? undefined : 'Your access here is ' + p.tier}>
                <input type="checkbox" checked={on} disabled={!ok} onChange={() => toggle(p)} />
                <span className="qh-qcheck-box"><svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="3.2" strokeLinecap="round" strokeLinejoin="round"><path d="M20 6L9 17l-5-5"/></svg></span>
                <span className="qh-batch-name">{p.alias} / {p.databaseId}</span>
                <span className="qh-batch-target">{p.engine}</span>
                <span className="qh-batch-target">{p.env}</span>
                {p.tier ? <TierBadge tier={p.tier} sm /> : null}
                {!ok && <span className="qh-fleetm-why">Your access here is {p.tier}</span>}
              </label>
            );
          })}
          {!shown.length && <div className="qh-batch-note">No database matches these filters.</div>}
        </div>
        <div className="qh-fleetm-radios" role="radiogroup" aria-label="On failure">
          <label className="qh-fleetm-radio"><input type="radio" name="qh-fleetm-of" checked={onFailure === 'stop'} onChange={() => setChoice('stop')} /> Stop at the first failure</label>
          <label className="qh-fleetm-radio"><input type="radio" name="qh-fleetm-of" checked={onFailure === 'continue'} onChange={() => setChoice('continue')} /> Continue after a failure</label>
        </div>
        <div className={'qh-field' + (whyErr ? ' is-err' : '')}>
          <div className="qh-field-lbl">Reason{needWhy ? '' : ' (optional)'}</div>
          <textarea className="qh-input qh-fleetm-why-in" rows={2} value={why} placeholder="One line for the whole run. The DBA reads it once."
            onChange={(e) => { if (whyErr) setWhyErr(false); setWhy(e.target.value); }} />
          {whyErr && <div className="qh-field-err">Required. A person must approve this run.</div>}
          {!whyErr && !why && chips.length > 0 && (
            <div className="qh-why-chips">
              {chips.map(r => <button key={r} type="button" className="qh-why-chip" title={'Reuse: ' + r} onClick={() => setWhy(r)}>{r}</button>)}
            </div>
          )}
        </div>
        {needConfirm && (
          <div className="qh-field">
            <div className="qh-field-lbl">Type {n} to confirm</div>
            <input className="qh-input qh-fleetm-confirm" value={typed} inputMode="numeric" aria-label={'Type ' + n + ' to confirm'} onChange={(e) => setTyped(e.target.value)} />
          </div>
        )}
        {err && <div className="qh-field-err qh-fleetm-err" role="alert">{err}</div>}
      </div>
      <div className="qh-modal-foot">
        <button className="qh-btn qh-btn-ghost" onClick={onClose}>Cancel</button>
        <button className="qh-btn qh-btn-primary is-approval qh-fleetm-go" disabled={!n || !confirmed || busy} onClick={go}>
          Submit for {n} databases
        </button>
      </div>
    </QhModal>
  );
}

// ---------- Batch and fleet run page (M12c, 2026-11-13) ----------
// One tab per bundle. It reads GET /bundles/{id} every 3 seconds until no item
// waits or runs. The counts come first, then every failure by name, then all
// items. "Open" opens one item's request in a query tab, with its result.
// A count chip filters the table to its state. The table never hides a failure:
// the failures list above it always shows all of them.
const QH_BUNDLE_POLL_MS = 3000;
// The columns of the item table (the standard table, 2026-12-02). State has no
// column filter: the count chips above the table are its filter. A function,
// so that a test can cut it out of this file with FleetRunPage.
function qhFleetCols() {
  return [
    { key: 'position', label: '#', sort: 'number', value: i => i.position, thClass: 'is-num' },
    { key: 'where', label: 'Connection / database', filter: 'text', sort: 'text',
      value: i => (i.connectionId || '-') + ' / ' + (i.databaseId || '-') },
    { key: 'state', label: 'State', sort: 'text', value: i => qhFleetStateInfo(qhFleetStateOf(i)).label },
    { key: 'rows', label: 'Rows', sort: 'number', thClass: 'is-num',
      value: i => (qhFleetStateOf(i) === 'ok' && i.rowCount != null ? i.rowCount : null) },
    { key: 'time', label: 'Time', sort: 'number', value: i => i.runMs, thClass: 'is-num' },
    { key: 'detail', label: 'Detail', filter: 'text', sort: 'text', value: i => i.detail },
    { key: 'open', label: '', head: <span className="qh-sr-only">Open</span> },
  ];
}
// The formats of a fleet run download (2026-12-05). The server builds every file
// from the stored, masked results. A function, so that a test can cut it out of
// this file with FleetRunPage.
function qhFleetFormats() {
  return [
    { key: 'csv', label: 'CSV', ext: '.csv' },
    { key: 'csv-bom', label: 'CSV for Excel', ext: '.csv' },
    { key: 'tsv', label: 'TSV', ext: '.tsv' },
    { key: 'xlsx', label: 'Excel', ext: '.xlsx' },
    { key: 'json', label: 'JSON', ext: '.json' },
    { key: 'md', label: 'Markdown', ext: '.md' },
    { key: 'sql', label: 'SQL INSERT', ext: '.sql' },
  ];
}
// The Export menu of a fleet run: all results as one file, or one file per
// database in a ZIP. A ZIP of CSV files has no row cap, so it downloads through
// a plain link. Every other file goes through fetch, so that a refusal (too many
// rows) shows as a message and is never saved as a file.
function FleetExportMenu({ bundleId, onNote }) {
  const [open, setOpen] = useState(false);
  const [zipFmt, setZipFmt] = useState('csv');
  const ref = React.useRef(null);
  useEffect(() => {
    if (!open) return undefined;
    const off = (e) => { if (ref.current && !ref.current.contains(e.target)) setOpen(false); };
    const esc = (e) => { if (e.key === 'Escape') setOpen(false); };
    document.addEventListener('mousedown', off);
    document.addEventListener('keydown', esc);
    return () => { document.removeEventListener('mousedown', off); document.removeEventListener('keydown', esc); };
  }, [open]);
  const fmts = qhFleetFormats();
  const zf = fmts.find(f => f.key === zipFmt) || fmts[0];
  const get = (shape, f) => {
    setOpen(false);
    const url = qhApi.bundleResultsUrl(bundleId, shape, f.key);
    const zip = shape === 'zip';
    const name = 'queryhub_bundle_' + bundleId + (zip ? '_' + f.key + '.zip' : f.ext);
    const what = zip ? 'one ' + f.label + ' file per database (ZIP)' : 'all results as ' + f.label;
    if (zip && (f.key === 'csv' || f.key === 'csv-bom')) {
      const a = document.createElement('a'); a.href = url; a.rel = 'noopener'; a.click();
      onNote('Downloading ' + what + '…');
      return;
    }
    onNote('Preparing ' + what + '…');
    Promise.resolve(qhDownloadResultFile(url, name)).then(r => onNote(r && r.ok
      ? 'Downloaded ' + what + '.' : (r && r.message) || 'The download failed.'));
  };
  return (
    <div className="qh-export qh-fleetx" ref={ref}>
      <button type="button" className="qh-btn qh-btn-ghost qh-btn-sm" aria-haspopup="menu" aria-expanded={open}
        onClick={() => setOpen(o => !o)} title="Download the results of all databases">
        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M12 4v11M7 10l5 5 5-5M5 20h14"/></svg>
        Export
      </button>
      {open && (
        <div className="qh-export-menu qh-fleetx-menu" role="menu" aria-label="Export the results">
          <div className="qh-fleetx-h">All results as one file</div>
          {fmts.map(f => (
            <button key={f.key} type="button" role="menuitem" className="qh-fleetx-item" onClick={() => get('combined', f)}>
              <span>{f.label}</span><small>{f.ext}</small>
            </button>
          ))}
          <div className="qh-ctx-sep" />
          <div className="qh-fleetx-h">One file per database</div>
          <div className="qh-fleetx-zip">
            <select className="qh-input qh-fleetx-fmt" aria-label="Format of each file" value={zipFmt} onChange={(e) => setZipFmt(e.target.value)}>
              {fmts.map(f => <option key={f.key} value={f.key}>{f.label}</option>)}
            </select>
            <button type="button" role="menuitem" className="qh-fleetx-zipgo" onClick={() => get('zip', zf)}>Download ZIP</button>
          </div>
          <div className="qh-fleetx-hint">File names: server__database{zf.ext}</div>
        </div>
      )}
    </div>
  );
}
// "All results" of a fleet run: one table, like a multi-server query in SSMS.
// The first columns are server and database, then every column that any
// database returned. A failed database is not in this table: the failures list
// above it names it. `version` changes when the run finishes more items.
const QH_FLEET_PAGE_ROWS = 500;
function FleetAllResults({ bundleId, version }) {
  const [pageNo, setPageNo] = useState(0);
  const [data, setData] = useState(null);
  const [err, setErr] = useState('');
  useEffect(() => {
    let live = true;
    Promise.resolve().then(() => qhApi.bundleResults(bundleId, { offset: pageNo * QH_FLEET_PAGE_ROWS, limit: QH_FLEET_PAGE_ROWS })).then(
      r => { if (live) { setData(r || null); setErr(''); } },
      e => { if (live) setErr((e && e.message) || 'Could not read the results of this run.'); });
    return () => { live = false; };
  }, [bundleId, pageNo, version]);
  // The total can shrink when the grid reads again (a result expires and moves to the
  // left-out list). A page past the new end would show no rows and "1,001 to 1,000 of 700".
  // Go to the last page instead.
  useEffect(() => {
    if (!data) return;
    const last = Math.max(0, Math.ceil((data.total || 0) / QH_FLEET_PAGE_ROWS) - 1);
    if (pageNo > last) setPageNo(last);
  }, [data, pageNo]);
  if (err) return <div className="qh-bpage-err" role="alert"><span>{err}</span></div>;
  if (!data) return <div className="qh-bpage-status">Reading the results…</div>;
  const cols = Array.isArray(data.cols) ? data.cols : [];
  const rows = Array.isArray(data.rows) ? data.rows : [];
  const items = Array.isArray(data.items) ? data.items : [];
  const left = Array.isArray(data.leftOut) ? data.leftOut : [];
  const total = data.total || 0;
  const offset = data.offset || 0;
  const pages = Math.max(1, Math.ceil(total / QH_FLEET_PAGE_ROWS));
  const why = { no_table: 'no result table', expired: 'the result file expired' };
  const differ = data.differentColumns || 0;
  const dbs = items.length + ' database' + (items.length === 1 ? '' : 's');
  return (
    <div className="qh-fleetall">
      {left.length > 0 && (
        <div className="qh-fleetall-note" role="note">
          Not in this table: {left.map(l => l.server + ' / ' + l.database + ' (' + (why[l.reason] || l.reason) + ')').join(', ')}.
        </div>
      )}
      {differ > 0 && (
        <div className="qh-fleetall-note" role="note">
          {differ} database{differ === 1 ? '' : 's'} returned different columns. Missing cells show NULL.
        </div>
      )}
      {!items.length ? <div className="qh-bpage-status">No database of this run returned a table yet.</div> : (
        <>
          <div className="qh-bpage-wrap">
            <table className="qh-bpage-table qh-fleetall-table">
              <thead><tr>{cols.map((c, i) => <th key={i}>{c}</th>)}</tr></thead>
              <tbody>
                {rows.map((r, n) => (
                  <tr key={offset + n}>
                    {cols.map((c, i) => {
                      const v = r ? r[c] : null;
                      if (v == null) return <td key={i} className="qh-fleetall-null">NULL</td>;
                      return <td key={i} className={i < 2 ? 'qh-fleetall-key' : 'qh-mono'}>{String(v)}</td>;
                    })}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="qh-fleetall-foot">
            <span role="status">
              {total === 0 ? 'No rows from ' + dbs + '.'
                : 'Rows ' + (offset + 1).toLocaleString() + ' to ' + (offset + rows.length).toLocaleString() + ' of ' + total.toLocaleString() + ' from ' + dbs + '. PII columns stay masked.'}
            </span>
            {pages > 1 && (
              <span className="qh-fleetall-pager">
                <button type="button" className="qh-btn qh-btn-ghost qh-btn-sm" disabled={pageNo === 0} onClick={() => setPageNo(p => Math.max(0, p - 1))}>Previous</button>
                <button type="button" className="qh-btn qh-btn-ghost qh-btn-sm" disabled={pageNo >= pages - 1} onClick={() => setPageNo(p => p + 1)}>Next</button>
              </span>
            )}
          </div>
        </>
      )}
    </div>
  );
}
function FleetRunPage({ bundleId, onOpenItem, onKind }) {
  const [data, setData] = useState(null);
  const [err, setErr] = useState('');
  const [show, setShow] = useState('all');
  const [tick, setTick] = useState(0);
  const [view, setView] = useState('items');
  const [note, setNote] = useState('');
  const kindRef = React.useRef(onKind);
  kindRef.current = onKind;
  useEffect(() => {
    let live = true, timer = null;
    const load = () => Promise.resolve().then(() => qhApi.bundle(bundleId)).then(r => {
      if (!live) return;
      setData(r || null); setErr('');
      if (r && r.kind && kindRef.current) kindRef.current(r.kind);
      if (!qhFleetSummary(r && r.items).done) timer = setTimeout(load, QH_BUNDLE_POLL_MS);
    }, e => { if (live) setErr((e && e.message) || 'Could not read this bundle.'); });
    load();
    return () => { live = false; if (timer) clearTimeout(timer); };
  }, [bundleId, tick]);
  const items = (data && Array.isArray(data.items)) ? data.items : [];
  const sum = qhFleetSummary(items);
  const c = sum.counts;
  const finished = c.ok + c.failed + c.not_run;
  const failed = items.filter(i => qhFleetStateOf(i) === 'failed');
  const waitApproval = items.filter(i => qhFleetStateOf(i) === 'waiting' && i.status === 'pending').length;
  const shown = show === 'all' ? items : items.filter(i => qhFleetStateOf(i) === show);
  const fleetT = useQhTable(qhFleetCols());
  const rows = fleetT.apply(shown);
  const kind = data && data.kind;
  const title = qhBundleTitle(kind, bundleId);
  const noun = kind === 'fleet' ? 'database' : 'item';
  // A fleet run sends one query to many databases, so its results share a shape
  // and read well as one table. A Slack batch has a different query per item.
  const hasResults = kind === 'fleet' && c.ok > 0;
  const allView = hasResults && view === 'all';
  const status = !data ? ''
    : !items.length ? 'This bundle has no items.'
    : !sum.done && finished === 0 && c.running === 0 && waitApproval === sum.total ? 'Waiting for approval. One approval covers all ' + sum.total + ' ' + noun + (sum.total === 1 ? '' : 's') + '.'
    : !sum.done ? finished + ' of ' + sum.total + ' finished. This page updates every 3 seconds.'
    : c.ok === sum.total ? 'Finished: all ' + sum.total + ' ' + noun + (sum.total === 1 ? '' : 's') + ' ok.'
    : 'Finished: ' + sum.line + '.';
  const meta = [];
  if (data) {
    meta.push(sum.total + ' ' + noun + (sum.total === 1 ? '' : 's'));
    if (kind === 'fleet' && data.onFailure) meta.push(data.onFailure === 'stop' ? 'Stops at the first failure' : 'Continues after a failure');
    if (data.submittedAt) meta.push('Submitted ' + qhAgo(data.submittedAt));
  }
  return (
    <div className="qh-bpage" role="region" aria-label={title}>
      <div className="qh-bpage-head">
        <div className="qh-bpage-headt">
          <h1 className="qh-bpage-title">{title}</h1>
          {meta.length > 0 && <div className="qh-bpage-meta">{meta.join(' · ')}</div>}
          {data && data.justification && <div className="qh-bpage-meta">Reason: {data.justification}</div>}
        </div>
        <div className="qh-bpage-tools">
          {hasResults && <FleetExportMenu bundleId={bundleId} onNote={setNote} />}
          <button type="button" className="qh-btn qh-btn-ghost qh-btn-sm" onClick={() => setTick(n => n + 1)} title="Read the state of each item again">Refresh</button>
        </div>
      </div>
      {note && <div className="qh-bpage-note" role="status">{note}</div>}
      {err && (
        <div className="qh-bpage-err" role="alert">
          <span>{err}</span>
          <button type="button" className="qh-btn qh-btn-ghost qh-btn-sm" onClick={() => setTick(n => n + 1)}>Try again</button>
        </div>
      )}
      {!data && !err && <div className="qh-bpage-status">Reading the items of {title}…</div>}
      {data && (
        <>
          {data.sql && <pre className="qh-bpage-sql">{data.sql}</pre>}
          <div className={'qh-bpage-status' + (sum.done && c.failed ? ' is-bad' : '')} role="status">{status}</div>
          {hasResults && (
            <div className="qh-bpage-view" role="group" aria-label="Show the results">
              <button type="button" className={'qh-bpage-viewopt' + (!allView ? ' is-on' : '')} aria-pressed={!allView} onClick={() => setView('items')}>By database</button>
              <button type="button" className={'qh-bpage-viewopt' + (allView ? ' is-on' : '')} aria-pressed={allView} onClick={() => setView('all')}>All results</button>
            </div>
          )}
          {!allView && items.length > 0 && (
            <div className="qh-bpage-chips" role="group" aria-label="Show items by state">
              <button type="button" className={'qh-bpage-chip' + (show === 'all' ? ' is-on' : '')} aria-pressed={show === 'all'} onClick={() => setShow('all')}>All {sum.total}</button>
              {QH_FLEET_STATES.filter(k => c[k] > 0).map(k => {
                const info = qhFleetStateInfo(k);
                return (
                  <button key={k} type="button" className={'qh-bpage-chip ' + info.cls + (show === k ? ' is-on' : '')} aria-pressed={show === k}
                    onClick={() => setShow(show === k ? 'all' : k)}>{info.label} {c[k]}</button>
                );
              })}
            </div>
          )}
          {failed.length > 0 && (
            <div className="qh-bpage-fails">
              <div className="qh-bpage-h">Failed ({failed.length})</div>
              {failed.map(i => (
                <div key={i.queryId} className="qh-bpage-fail">
                  <span className="qh-bpage-who qh-mono">{i.connectionId || '-'} / {i.databaseId || '-'}</span>
                  <span className="qh-bpage-why">{i.detail || 'Execution failed.'}</span>
                  <button type="button" className="qh-btn qh-btn-ghost qh-btn-sm" onClick={() => onOpenItem(i)} title={'Open request #' + i.queryId + ' in a query tab'}>Open</button>
                </div>
              ))}
            </div>
          )}
          {allView && <FleetAllResults bundleId={bundleId} version={tick + ':' + finished} />}
          {!allView && items.length > 0 && (
            <><QhTableNote t={fleetT} shown={rows.length} total={shown.length} noun="items" />
            <div className="qh-bpage-wrap">
              <table className="qh-bpage-table">
                <QhTableHead t={fleetT} rows={shown} />
                <tbody>
                  {rows.length === 0 && <QhTableNoMatch t={fleetT} colSpan={fleetT.cols.length} />}
                  {rows.map(i => {
                    const st = qhFleetStateOf(i);
                    const info = qhFleetStateInfo(st);
                    return (
                      <tr key={i.queryId} className={'is-' + st}>
                        <td className="is-num">{i.position || ''}</td>
                        <td className="qh-bpage-who qh-mono">{i.connectionId || '-'} / {i.databaseId || '-'}</td>
                        <td><span className={'qh-bpage-st ' + info.cls}>{info.label}</span></td>
                        <td className="is-num">{st === 'ok' && i.rowCount != null ? Number(i.rowCount).toLocaleString() : ''}</td>
                        <td className="is-num">{qhDurationLabel(i.runMs)}</td>
                        <td className="qh-bpage-detail">{i.detail || ''}</td>
                        <td className="qh-bpage-act"><button type="button" className="qh-btn qh-btn-ghost qh-btn-sm" onClick={() => onOpenItem(i)} title={'Open request #' + i.queryId + ' in a query tab'}>Open</button></td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div></>
          )}
        </>
      )}
    </div>
  );
}

// A single render error used to blank the entire page: React unmounts the tree
// on an uncaught error, so a bad row in one panel took the whole app with it and
// the user saw white. The boundary keeps the failure legible and recoverable —
// and, importantly for a tool people run queries in, it says the work may still
// be running server-side rather than implying it vanished.
class ErrorBoundary extends React.Component {
  constructor(props) {
    super(props);
    this.state = { error: null };
  }

  static getDerivedStateFromError(error) {
    return { error };
  }

  componentDidCatch(error, info) {
    // Console only: no telemetry endpoint exists, and inventing one would be a
    // silent egress from a page that deliberately has none.
    console.error('QueryHub UI error:', error, info && info.componentStack);
  }

  render() {
    if (!this.state.error) return this.props.children;
    return (
      <div className="qh-crash" role="alert">
        <h1>Something broke in the interface</h1>
        <p>
          The page hit an unexpected error and stopped rendering. Nothing was
          submitted or cancelled by this — any query already approved keeps
          running on the server.
        </p>
        <pre className="qh-crash-detail">{String(this.state.error && this.state.error.message || this.state.error)}</pre>
        <p>
          <button type="button" onClick={() => window.location.reload()}>Reload the page</button>
        </p>
        <p className="qh-crash-hint">
          If it happens again, the browser console has the component stack —
          that is the useful part in a bug report.
        </p>
      </div>
    );
  }
}

Object.assign(window, { App, ErrorBoundary, EmergencyBar, qhEmergencyLeft, FleetRunPage, FleetAllResults, FleetExportMenu, qhFleetFormats, qhFleetCols, DeleteConfirmModal, QhParamsDialog, qhAppParamTag,qhLoadResHeight, qhResHeightKey, qhSideWidthKey, QH_RES_H_DEFAULT });
ReactDOM.createRoot(document.getElementById('root')).render(
  <ErrorBoundary><App /></ErrorBoundary>
);
