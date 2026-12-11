// The order of the typing list and its keys (Devart A3 and A4, gap plan
// PR-5, 2026-12-11).
//
//   * Match class first: exact, prefix, initials, inside. Then the kind order
//     of the place. Inside one kind: a prefix or initials match by name, an
//     inside match by where the typed text starts.
//   * Initials skip a leading v, tmp, prc, fnc or tbl word.
//   * A column comes before a function, unless the typed text is the full
//     function name.
//   * The FROM tables' columns keep the table order.
//   * Ctrl+PageUp / Ctrl+PageDown go to the first / last row.
//   * A hover does not move the highlight.
import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { editorDriver } from './_editor.mjs';
import { bareWindow, loadInto } from './_load.mjs';

const require_ = createRequire(import.meta.url);
let JSDOM;
try { ({ JSDOM } = require_('jsdom')); } catch { JSDOM = null; }
const dom = JSDOM ? {} : { skip: 'jsdom not installed' };

const W = loadInto(bareWindow(), 'qh-data.jsx', 'qh-editor.jsx');
const ENGINES = ['postgres', 'mssql', 'clickhouse', 'athena'];
const at = (sql, schema, engine = 'postgres', opts) => {
  const c = sql.indexOf('|');
  return W.qhBuildSuggest(sql.replace('|', ''), c, schema, engine, opts);
};
const labels = (r) => (r ? r.items.map(i => i.label) : []);

test('a prefix match sorts by name inside its kind', () => {
  const S = { tables: ['user_roles', 'Users', 'user_audit', 'usage'], columns: [], dbs: [] };
  for (const eng of ENGINES) {
    assert.deepEqual(labels(at('select * from us|', S, eng)), ['usage', 'user_audit', 'user_roles', 'Users'], eng);
  }
});

test('an inside match sorts by where the typed text starts', () => {
  const S = { tables: ['zz_order', 'a_order', 'aaaa_order', 'order'], columns: [], dbs: [] };
  assert.deepEqual(labels(at('select * from orde|', S)), ['order', 'a_order', 'zz_order', 'aaaa_order']);
});

test('initials skip a leading v, tmp, prc, fnc or tbl word', () => {
  const S = { tables: ['tblCustomerOrder', 'vEmployeeDepartment', 'tmp_load_queue', 'CustomerOrder', 'tbl'], columns: [], dbs: [] };
  assert.deepEqual(labels(at('select * from co|', S)), ['CustomerOrder', 'tblCustomerOrder']);
  assert.deepEqual(labels(at('select * from ed|', S)), ['vEmployeeDepartment']);
  assert.deepEqual(labels(at('select * from lq|', S)), ['tmp_load_queue']);
  assert.ok(labels(at('select * from tc|', S)).includes('tblCustomerOrder'), 'the full initials still match');
  assert.equal(W.qhInitialsMatch('vEmployee', 'e'), false, 'one letter is no initials match');
  assert.equal(W.qhInitialsMatch('valueDate', 'd'), false);
});

test('a column comes before a function, unless the text is the full function name', () => {
  const S = { tables: [], columns: ['user_id'], dbs: [], functions: ['user'], functionKind: { user: 'function' } };
  assert.equal(labels(at('select us|', S))[0], 'user_id', 'us: the column');
  assert.equal(labels(at('select user|', S))[0], 'user', 'user: the function');
});

test('the FROM tables keep their column order', () => {
  const S = { tables: ['t'], columns: ['zeta', 'alpha'], dbs: [], tableCols: { t: ['zeta', 'alpha'] },
              tableMeta: { t: [{ name: 'zeta', type: 'int' }, { name: 'alpha', type: 'int' }] } };
  const cl = W.qhColumnList('select  from t', 7, S, 'postgres', null, true);
  const s = W.qhMergeFromColumns(W.qhBuildSuggest('select  from t', 7, S, 'postgres', { force: true }), cl, '');
  const cols = s.items.filter(i => i.type === 'column').map(i => i.label);
  assert.deepEqual(cols, ['zeta', 'alpha']);
});

test('the sort rule is one function for both lists', () => {
  const a = { rank: 1, typeRank: 0, label: 'b' }, b = { rank: 1, typeRank: 0, label: 'A' };
  assert.ok(W.qhRankCmp(a, b) > 0, 'by name, any case');
  assert.equal(W.qhRankCmp({ ...a, keepOrder: true }, b), 0, 'a FROM column keeps its place');
  assert.ok(W.qhRankCmp({ rank: 2, typeRank: 0, pos: 1, label: 'z' }, { rank: 2, typeRank: 0, pos: 3, label: 'a' }) < 0);
});

// ---------------------------------------------------------------------------
// The real editor
// ---------------------------------------------------------------------------

const SCH = { tables: Array.from({ length: 20 }, (_, i) => 'tab' + String(i).padStart(2, '0')), columns: [], dbs: [] };

function mount(initial) {
  const d = new JSDOM('<!doctype html><div id="root"></div>', { pretendToBeVisual: true, url: 'https://localhost/' });
  for (const k of ['window', 'document', 'navigator', 'HTMLElement', 'Element', 'Node', 'Event',
                   'KeyboardEvent', 'MouseEvent', 'InputEvent', 'getComputedStyle', 'requestAnimationFrame',
                   'cancelAnimationFrame', 'localStorage']) {
    Object.defineProperty(globalThis, k, { value: d.window[k], configurable: true, writable: true });
  }
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  const React = require_('react');
  const ReactDOM = require_('react-dom/client');
  globalThis.React = React;
  const win = d.window;
  win.React = React;
  win.ReactDOM = require_('react-dom');
  loadInto(win, 'qh-data.jsx', 'qh-editor.jsx');
  const ctl = {};
  function Host() {
    const [v, setV] = React.useState(initial);
    ctl.text = v;
    return React.createElement(win.SqlEditor, { value: v, docId: 'rk-' + Math.random(), fontSize: 13, schema: SCH, engineId: 'postgres', onChange: setV });
  }
  const root = ReactDOM.createRoot(win.document.getElementById('root'));
  React.act(() => root.render(React.createElement(Host)));
  const drv = editorDriver(win);
  return {
    win, drv, ctl,
    caret(i) { React.act(() => { drv.caret(i, i); }); },
    type(s) {
      for (const ch of s) {
        const [a, b] = drv.sel, v = drv.text;
        React.act(() => {
          drv.beforeInput('insertText', ch);
          drv.input(v.slice(0, a) + ch + v.slice(b), a + 1, 'insertText', ch);
        });
      }
    },
    press(key, mods = {}) { React.act(() => { drv.key(key, mods); }); },
    mouse(el, type) { React.act(() => el.dispatchEvent(new win.MouseEvent(type, { bubbles: true, cancelable: true }))); },
    opts() { return Array.from(win.document.querySelectorAll('.qh-ac-ed-opt')); },
    hi() { const o = win.document.querySelector('.qh-ac-ed-opt.is-hi'); return o ? o.textContent : null; },
  };
}

test('Ctrl+PageDown and Ctrl+PageUp go to the last and the first row', dom, () => {
  const ed = mount('SELECT * FROM ');
  ed.caret(14);
  ed.type('tab');
  assert.ok(ed.hi().startsWith('tab00'));
  ed.press('PageDown', { ctrlKey: true });
  assert.ok(ed.hi().startsWith('tab19'), ed.hi());
  ed.press('PageUp', { ctrlKey: true });
  assert.ok(ed.hi().startsWith('tab00'), ed.hi());
  ed.press('PageDown');
  assert.ok(ed.hi().startsWith('tab08'), 'a plain PageDown still moves 8 rows');
});

test('a hover does not move the highlight, and a click still picks the row', dom, () => {
  const ed = mount('SELECT * FROM ');
  ed.caret(14);
  ed.type('tab');
  const row = ed.opts()[3];
  ed.mouse(row, 'mousemove');
  ed.mouse(row, 'mouseover');
  assert.ok(ed.hi().startsWith('tab00'), 'the highlight stays on the best match');
  ed.mouse(row, 'mousedown');
  assert.match(ed.ctl.text, /^SELECT \* FROM tab03/);
});

test('the hover row has its own style, apart from the highlight', async () => {
  const { readFileSync } = await import('node:fs');
  const html = readFileSync(new URL('../../QueryHub.html', import.meta.url), 'utf8');
  assert.match(html, /\.qh-ac-ed-opt:not\(\.is-hi\):hover \{ background:/);
});
