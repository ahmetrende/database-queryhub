// The order of the typing list and its keys (Devart A3 and A4, gap plan
// PR-5, 2026-12-11).
//
//   * The kind order of the place, then the name (2026-12-20). The typed
//     text filters the list and does not sort it. The row with the best
//     match score is selected (`sel`): exact, start, word start, capitals,
//     first letters, inside.
//   * Initials skip a leading v, tmp, prc, fnc or tbl word.
//   * A column comes before a function. The full function name selects the
//     function.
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
const picked = (r) => (r ? r.items[r.sel || 0].label : null);

test('a prefix match sorts by name inside its kind', () => {
  const S = { tables: ['user_roles', 'Users', 'user_audit', 'usage'], columns: [], dbs: [] };
  for (const eng of ENGINES) {
    assert.deepEqual(labels(at('select * from us|', S, eng)), ['usage', 'user_audit', 'user_roles', 'Users'], eng);
  }
});

test('an inside match keeps its place by name, and the best match is selected', () => {
  const S = { tables: ['zz_order', 'a_order', 'aaaa_order', 'order'], columns: [], dbs: [] };
  const r = at('select * from orde|', S);
  assert.deepEqual(labels(r), ['a_order', 'aaaa_order', 'order', 'zz_order']);
  assert.equal(picked(r), 'order');
  assert.equal(r.weak, undefined, 'a start match is a hard selection');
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
  assert.equal(picked(at('select us|', S)), 'user_id', 'us: the column');
  assert.equal(labels(at('select user|', S))[0], 'user_id', 'user: the column keeps its place');
  assert.equal(picked(at('select user|', S)), 'user', 'user: the function is selected');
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
  const a = { typeRank: 0, label: 'b' }, b = { typeRank: 0, label: 'A' };
  assert.ok(W.qhRankCmp(a, b) > 0, 'by name, any case');
  assert.equal(W.qhRankCmp({ ...a, keepOrder: true }, b), 0, 'a FROM column keeps its place');
  assert.ok(W.qhRankCmp({ typeRank: 0, label: 'z' }, { typeRank: 1, label: 'a' }) < 0, 'the kind order first');
  assert.ok(W.qhRankCmp({ rank: 0, typeRank: 1, label: 'a' }, { rank: 2, typeRank: 0, label: 'z' }) > 0, 'the match class does not sort');
});

test('the match score follows the Devart classes', () => {
  const S = W.QH_AC_SCORE;
  assert.equal(W.qhMatchScore('orders', 'orders'), S.exact);
  assert.equal(W.qhMatchScore('orders', 'ord'), S.start);
  assert.equal(W.qhMatchScore('sales_order', 'order'), S.word, 'after _');
  assert.equal(W.qhMatchScore('SalesOrder', 'ord'), S.word, 'at a capital');
  assert.equal(W.qhMatchScore('SalesOrderHeader', 'soh'), S.caps);
  assert.equal(W.qhMatchScore('sales_order_header', 'soh'), S.first);
  assert.equal(W.qhMatchScore('reorder', 'order'), S.inner);
  assert.equal(W.qhMatchScore('user_name', 'username'), S.exact + S.skip, 'the _ is skipped');
  assert.equal(W.qhMatchScore('user_name', 'usern'), S.start + S.skip);
  assert.equal(W.qhMatchScore('select', 'ele', true), null, 'a keyword matches at its start only');
  assert.equal(W.qhMatchScore('orders', 'xyz'), null);
  assert.equal(W.qhMatchScore('orders', ''), 0);
  assert.ok(W.qhWordStartAt('col2', 3) && !W.qhWordStartAt('col22', 4) && !W.qhWordStartAt('ORDER', 2));
});

test('the best score is selected, the first one wins a tie', () => {
  const S = { tables: ['reorder_log', 'order_items', 'orders', 'sales_order'], columns: [], dbs: [] };
  const r = at('select * from order|', S);
  assert.deepEqual(labels(r), ['order_items', 'orders', 'reorder_log', 'sales_order']);
  assert.equal(picked(r), 'order_items', 'two start matches: the first one');
  const w = at('select * from sales_ord|', { tables: ['big_sales_orders', 'sales_orders'], columns: [], dbs: [] });
  assert.equal(picked(w), 'sales_orders');
  const u = at('select * from username|', { tables: ['user_names'], columns: [], dbs: [] });
  assert.deepEqual(labels(u), ['user_names'], 'the _ is skipped');
});

test('a match in the middle of a word only is a weak selection', () => {
  const S = { tables: ['reorder_log', 'archive'], columns: [], dbs: [] };
  const r = at('select * from order|', S);
  assert.equal(picked(r), 'reorder_log');
  assert.equal(r.weak, true);
  assert.equal(at('select * from rch|', S).weak, true);
  assert.equal(at('select * from arc|', S).weak, undefined);
  assert.equal(at('select * from |', S, 'postgres', { force: true }).weak, true, 'no typed text');
});

test('a typing error at the end keeps the rows of the longest start', () => {
  const S = { tables: ['orders', 'order_items', 'customers'], columns: [], dbs: [] };
  const r = at('select * from ordx|', S);
  assert.deepEqual(labels(r), ['order_items', 'orders']);
  assert.equal(r.partial, 3);
  assert.equal(r.weak, true, 'a commit character does not pick it');
  assert.equal(r.soft, undefined, 'it is no new-name list: Tab still picks');
  assert.equal(at('select * from orderz|', S).partial, 5);
  assert.equal(at('select * from orders|', S).partial, undefined, 'a full match drops the partial rows');
  assert.equal(at('select * from ox|', S), null, 'one letter is not enough');
  assert.equal(at('select * from qqq|', S), null);
});

test('the cap keeps the best rows in the order of the place', () => {
  const tables = Array.from({ length: 70 }, (_, i) => 'a' + String(i).padStart(2, '0') + '_xid');
  const r = at('select * from xid|', { tables: tables.concat(['xid']), columns: [], dbs: [] });
  assert.equal(r.items.length, W.QH_AC_MAX);
  assert.ok(labels(r).includes('xid'), 'the exact match stays');
  assert.equal(picked(r), 'xid');
  assert.equal(labels(r)[labels(r).length - 1], 'xid', 'and keeps its place');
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
