// Entry point. Order mirrors the prototype's <script> tags in
// QueryHub.html: globals (window.React/ReactDOM) first, then CSS, then
// each component module in load order. qh-app.jsx renders <App/> last.
import './globals.js';
import './index.css';
import './tweaks-panel.jsx';
import './qh-api.jsx';
import './qh-data.jsx';
import './qh-version.js'; // build-stamp override for QH_VERSION (generated)
import './qh-modal.jsx';  // QhModal shell used by qh-panels + qh-app
import './qh-login.jsx';
// New in the 2026-10-25 round. The bridge puts the npm formatter on window, then
// qh-sqlformat.jsx defines qhFormatSql, which qh-editor.jsx calls from its key handler.
import './sqlformat-bridge.js';
import './qh-sqlformat.jsx';
// New in the 2026-10-25 round. qh-app.jsx calls qhDownloadResultFile and reads QH_RESULT_FORMATS.
import './qh-result-download.jsx';
// New in the 2026-10-25 round. ResultsView calls qhUseResultView, qhResAggregate and qhPrettyJson.
import './qh-results-tools.jsx';
// CodeMirror 6 for the classic editor (2026-12-10). The bridge puts the npm
// packages on window.__qhCM, then qh-cm.jsx reads them. Both load before
// qh-editor.jsx. qh-cm.jsx needs the app/src symlink beside it.
import './cm-bridge.js';
// The SQL grammar for the typing list (2026-12-20). The bridge puts it on
// window.__qhGrammar. The parser loads in a Web Worker on the first list only.
import './grammar-bridge.js';
import './qh-cm.jsx';
import './qh-editor.jsx';
import './qh-panels.jsx';
import './qh-home.jsx';
import './qh-admin-data.jsx';
// The standard table (2026-12-02): column filters and sort. Before every admin
// file that draws a list table. It needs the app/src symlink beside it.
import './qh-table.jsx';
import './qh-admin-access.jsx';
// New in the 2026-08-21 (c) round. The prototype loads it from a <script>
// tag in QueryHub.html; the bundle needs this import as well, or the file
// is simply absent from the build — `PersonAccessView` is referenced by
// qh-admin-access.jsx and would be undefined the moment Grants opens on
// its new default tab. Same failure shape as a stale index.css: the raw
// prototype is fine and only the built app is broken.
import './qh-admin-person.jsx';
// New in the 2026-09-22 round. Same load position as the <script> tag in
// QueryHub.html: after qh-admin-person.jsx, before qh-admin-roles.jsx. Without
// this import (and the symlink beside it) the build succeeds and the Effective
// access screen is undefined the moment the admin panel renders it.
import './qh-admin-effective.jsx';
// New in the 2026-09-07 round. It loads after qh-admin-access.jsx, the source
// of PersonPick, ExpiryPick, expIso, expBad, connLabel, AccGroupBy and (since
// 2026-10-21) qhTierWord. RolesView reads all seven off window. A build that
// loaded this file first would find them undefined.
import './qh-admin-roles.jsx';
// New in the 2026-09-09 round. Same load position as the <script> tag in
// QueryHub.html: after qh-admin-roles.jsx, before qh-admin-insights.jsx.
// Without this import (and the symlink beside it) `vite build` SUCCEEDS
// and silently omits the file — MaskingView would be undefined and
// #admin/mask would render blank in the built app only.
import './qh-admin-mask.jsx';
import './qh-admin-insights.jsx';
// New in the 2026-09-09 (b) round, and it must load AFTER qh-admin-insights.jsx:
// the audit view moved out of that file and reads its `qhDurMs` export off
// window, so the reverse order leaves the duration column undefined. Missing
// this import at all is worse and silent — `vite build` succeeds, the file is
// simply not in the bundle, and Insights -> Audit trail renders blank in the
// built app while the raw prototype looks correct.
import './qh-admin-audit.jsx';
import './qh-admin-config.jsx';
// The AI assistant (M13): the editor panel and the admin form. After
// qh-admin-access.jsx (InlineConfirm), before qh-admin.jsx and qh-app.jsx.
import './qh-ai.jsx';
// Sessions and locks (2026-11-20). Before qh-admin.jsx, which routes to
// AdminSessions. It needs the app/src symlink beside it, like every file here.
import './qh-admin-sessions.jsx';
// Database reports (2026-12-10). After qh-table.jsx (useQhTable) and before
// qh-app.jsx, which renders DbReports in a 'reports' tab. It needs the app/src
// symlink beside it, like every file here.
import './qh-reports.jsx';
// Roles and grants page (2026-12-10). After qh-table.jsx, before qh-app.jsx,
// which opens it as a tab. It needs the app/src symlink beside it.
import './qh-roles-grants.jsx';
// People sync (2026-12-01). Before qh-admin.jsx, which routes to AdminPeopleSync.
// After qh-admin-access.jsx, which defines InlineConfirm.
import './qh-admin-peoplesync.jsx';
import './qh-admin.jsx';
// Requests and approvals (2026-12-07). Same load position as the <script> tag
// in QueryHub.html: right after qh-admin.jsx, whose AdminPanel routes to
// InboxView. It needs the app/src symlink beside it. Without the import the
// build succeeds and the default admin screen renders nothing.
import './qh-admin-inbox.jsx';
import './qh-admin-changes.jsx';
import './qh-whatsnew.jsx';
// Import data (2026-12-10). Before qh-app.jsx, which renders ImportDataDialog
// and calls qhImportCanShow. It needs the app/src symlink beside it.
import './qh-import.jsx';
import './qh-app.jsx';
