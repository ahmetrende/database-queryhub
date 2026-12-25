// A Save button in the action bar (2026-12-04, item USR-033 of the IdP
// comparison). Before, a query went to Saved only from the close prompt
// ("Save and close"). Now the star button saves the tab's SQL to the server's
// Saved list and keeps the tab open.
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { resolve, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import { transformSync } from 'esbuild';

import { bareWindow, loadInto } from './_load.mjs';
import { page, sliceFunction, web, jsdomOpts } from './_mount.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));

// ---------- the action bar ----------

const FILES = ['qh-data.jsx', 'qh-modal.jsx', 'qh-login.jsx', 'qh-editor.jsx', 'qh-results-tools.jsx', 'qh-panels.jsx'];
function mountBar(extra) {
  const ui = page(FILES);
  const w = ui.win;
  w.useRef = ui.React.useRef; w.useState = ui.React.useState; w.useEffect = ui.React.useEffect;
  sliceFunction('qh-app.jsx', 'qhActionBarOverflows', w); sliceFunction('qh-app.jsx', 'qhFitActionBar', w);
  w.QH_KBD = { run: 'Ctrl Enter', newq: '', wrap: '', stmt: '' };
  w.MaskToggle = w.MaskToggle || (() => null);
  const Bar = sliceFunction('qh-app.jsx', 'ActionBar', w);
  const saves = [];
  const props = { pickHint: false, redacted: 0, onRevealRedacted: () => {}, why: '', onWhy: () => {}, conn: null, db: null, connAlias: 'c', dbAlias: 'd', dbTier: 'RW',
    classify: { tier: 'RO', empty: false, multi: false, statements: [] }, pii: { columns: [], star: false }, autoApprove: true, tierExceedsGrant: false,
    busy: false, status: null, hasSql: true, onPrimary: () => {}, killed: false, riskHints: [], riskTop: 'low', onExplain: () => {}, tabCount: 1,
    onOpenBatch: () => {}, schedOpen: false, setSchedOpen: () => {}, onSchedule: () => {}, onCancelRun: () => {}, isSuper: false, unmasked: false,
    onUnmask: () => {}, runOnConn: null, runOn: null, onRunOn: () => {}, selLines: 0, onSave: () => saves.push(1), canSave: true, ...extra };
  ui.render(ui.React.createElement(Bar, props));
  const save = ui.doc.querySelector('.qh-ab-save');
  return { ...ui, save, saves };
}

test('the Save button sits after Schedule and saves on a click', jsdomOpts, () => {
  const b = mountBar();
  assert.ok(b.save, 'the button is there');
  assert.equal(b.save.textContent, 'Save');
  assert.equal(b.save.title, 'Save this query to Saved');
  assert.ok(b.save.querySelector('svg'), 'a star icon');
  const labels = [...b.doc.querySelectorAll('.qh-ab-actions button')].map(x => x.textContent);
  assert.equal(labels[labels.length - 1], 'Save');
  assert.equal(labels[labels.length - 2], 'Schedule');
  b.click(b.save);
  assert.equal(b.saves.length, 1);
});

test('Save is off with no SQL or with no connection and database', jsdomOpts, () => {
  assert.equal(mountBar({ hasSql: false }).save.disabled, true);
  const noTarget = mountBar({ canSave: false });
  assert.equal(noTarget.save.disabled, true);
  assert.equal(noTarget.save.title, 'Pick a connection and a database first');
  assert.equal(mountBar({ busy: true, status: 'running' }).save.disabled, false, 'a running query can still be saved');
});

test('the app wires Save to the server Saved list', () => {
  const app = web('qh-app.jsx');
  const call = app.slice(app.indexOf('<ActionBar'), app.indexOf('/>', app.indexOf('<ActionBar')));
  assert.match(call, /onSave=\{saveTabToSaved\} canSave=\{!!\(tab\.conn && tab\.db\)\}/);
  const fn = app.slice(app.indexOf('const saveTabToSaved = '), app.indexOf('const discardAndClose = '));
  assert.match(fn, /qhApi\.saveSnippet\(\{ name: \(!tb\.autoName && tb\.name\) \|\| undefined, connectionId: tb\.conn, databaseId: tb\.db, sql, \.\.\.\(savedSchemaOf\(tb\) \? \{ defaultSchema: savedSchemaOf\(tb\) \} : null\) \}\)/,
    'an auto-named tab sends no name, and the schema of the tab goes with the query');
  assert.match(fn, /setSavedList\(/);
  assert.match(fn, /\(x\.sql \|\| ''\)\.trim\(\) === sql \? \{ \.\.\.x, dirty: false \}/, 'an edit made during the save keeps the tab dirty');
  assert.match(fn, /pushToast\('Saved to your saved queries\.'\)/);
  assert.match(fn, /saveLock\.current/, 'a double click sends one save');
});

test('a close keeps the tab when the server refuses the save, and a saved query opens on its schema', () => {
  const app = web('qh-app.jsx');
  const fn = app.slice(app.indexOf('const saveSession = async'), app.indexOf('const saveTabToSaved = '));
  assert.match(fn, /await qhApi\.saveSnippet\(/);
  const refused = fn.slice(fn.indexOf('} catch (e) {'), fn.indexOf('} finally {'));
  assert.match(refused, /pushToast\(\(e && e\.message\)/);
  assert.match(refused, /return;/, 'nothing closes after a refusal');
  assert.ok(fn.indexOf('await qhApi.saveSnippet(') < fn.indexOf('performClose(kind, id)'));
  assert.match(app, /connState: s\.state, schema: s\.schema \|\| null \}/);
});

// ---------- the mock server ----------

function mock() {
  const w = bareWindow();
  w.setTimeout = (fn) => { if (typeof fn === 'function') fn(); return 0; };
  w.clearTimeout = () => {};
  w.setInterval = () => 0;
  w.clearInterval = () => {};
  w.dispatchEvent = () => true;
  w.Event = class { constructor(type) { this.type = type; } };
  loadInto(w, 'qh-data.jsx');
  const src = readFileSync(resolve(HERE, '..', '..', 'qh-api-mock.jsx'), 'utf8');
  const code = transformSync(src, { loader: 'jsx', jsx: 'transform', jsxFactory: 'React.createElement', jsxFragment: 'React.Fragment' }).code;
  new Function('window', 'with (window) {\n' + code + '\n}')(w);
  return w;
}

test('mock: a save with no name takes the start of the SQL, a repeat keeps the row', async () => {
  const api = mock().qhApi;
  const long = 'SELECT id, name, email, created_at FROM customers WHERE id = 1';
  const a = await api.saveSnippet({ connectionId: 'c1', databaseId: 'd1', sql: '  ' + long + '  ' });
  assert.equal(a.name, long.slice(0, 40) + '…');
  assert.equal(a.sql, long, 'the SQL is trimmed');
  const b = await api.saveSnippet({ connectionId: 'c1', databaseId: 'd1', sql: long });
  assert.equal(b.id, a.id, 'the same SQL, connection and database give the same row');
  assert.equal(b.name, a.name);
  const c = await api.saveSnippet({ name: 'Customer 1', connectionId: 'c1', databaseId: 'd1', sql: long });
  assert.equal(c.id, a.id);
  assert.equal(c.name, 'Customer 1', 'a name replaces the old one');
  const list = (await api.saved()).saved.filter(s => s.sql === long);
  assert.equal(list.length, 1);
});
