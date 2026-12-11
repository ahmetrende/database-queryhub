// Alias options (2026-12-10, Devart A19).
//
//   * as     writes AS before the alias: `FROM orders AS o`.
//   * upper  writes the alias in capitals: `O`.
//   * skip   drops a first word tbl, v, tmp, prc or fnc: `tblCustomerOrder`
//            gives `co`, not `tco`.
// All three are off by default, so the aliases stay as they were. They live in
// qh.alias.v1 next to `auto` and `rules`, and the Format options popup sets
// them. A rule alias stays as the rule writes it. Only AS goes before it.
import test from 'node:test';
import assert from 'node:assert/strict';
import { editorDriver } from './_editor.mjs';
import { createRequire } from 'node:module';

import { bareWindow, loadInto } from './_load.mjs';
import { web } from './_mount.mjs';

const require_ = createRequire(import.meta.url);
let JSDOM;
try { ({ JSDOM } = require_('jsdom')); } catch { JSDOM = null; }

const W = loadInto(bareWindow(), 'qh-data.jsx', 'qh-editor.jsx');

const SCHEMA = {
  tables: ['orders', 'users', 'order_items', 'audit_log', 'tbl_customer_order'],
  columns: ['id', 'user_id', 'total'],
  dbs: [],
  tableCols: { orders: ['id', 'user_id', 'total'], users: ['id'] },
};
const split = (sql) => [sql.replace('|', ''), sql.indexOf('|')];
// The alias for the word before `|`, as a pick of `table` would add it.
const alias = (sql, table, opts, rules) => {
  const [t, c] = split(sql);
  const m = t.slice(0, c).match(/[A-Za-z_][A-Za-z0-9_]*$/);
  const start = m ? c - m[0].length : c;
  return W.qhAutoAlias(t, start, c, table, 'postgres', rules, null, opts);
};

// ---------- the defaults ----------

test('the stored options default to off, so the aliases do not change', () => {
  assert.deepEqual(W.qhAliasOptsClean(null), { auto: true, rules: '', as: false, upper: false, skip: false });
  const o = W.qhAliasOptsClean({ as: true, upper: true, skip: true });
  assert.equal(o.as && o.upper && o.skip, true);
  const bad = W.qhAliasOptsClean({ as: 'yes', upper: 1, skip: null });
  assert.equal(bad.as || bad.upper || bad.skip, false, 'only true turns an option on');
  assert.equal(W.QH_ALIAS_KEY, 'qh.alias.v1');
});

test('without skip, a prefix stays in the alias as before', () => {
  // Skip on by default would change these aliases, so it is off by default.
  assert.equal(W.qhAliasBase('tblCustomerOrder'), 'tco');
  assert.equal(W.qhAliasBase('tbl_customer_order'), 'tco');
  assert.equal(W.qhAliasBase('v_sales'), 'vs');
  assert.equal(W.qhAliasBase('tmpOrders'), 'to');
  const off = W.qhAliasOptsClean(null);
  assert.equal(W.qhAliasBase('tblCustomerOrder', null, null, off), 'tco');
  assert.equal(W.qhAliasBase('order_items', null, null, off), 'oi');
});

// ---------- skip prefixes ----------

test('qhAliasSkipPrefix drops one first word tbl, v, tmp, prc or fnc', () => {
  assert.deepEqual(W.QH_ALIAS_SKIP_PREFIXES, ['tbl', 'v', 'tmp', 'prc', 'fnc']);
  assert.equal(W.qhAliasSkipPrefix('tblCustomerOrder'), 'Customer_Order');
  assert.equal(W.qhAliasSkipPrefix('vOrders'), 'Orders');
  assert.equal(W.qhAliasSkipPrefix('TMP_ORDERS'), 'ORDERS', 'case does not count');
  assert.equal(W.qhAliasSkipPrefix('prc_run_job'), 'run_job');
  assert.equal(W.qhAliasSkipPrefix('fncTotal'), 'Total');
});

test('qhAliasSkipPrefix keeps a name with no prefix word', () => {
  assert.equal(W.qhAliasSkipPrefix('vendors'), 'vendors', 'v must be a word of its own');
  assert.equal(W.qhAliasSkipPrefix('tbl'), 'tbl', 'the prefix is the only word');
  assert.equal(W.qhAliasSkipPrefix('v2_sales'), 'v2_sales', 'the next word is a number');
  assert.equal(W.qhAliasSkipPrefix('orders_tbl'), 'orders_tbl', 'only the first word');
  assert.equal(W.qhAliasSkipPrefix('users'), 'users');
});

test('with skip, the alias comes from the name after the prefix', () => {
  const o = { skip: true };
  assert.equal(W.qhAliasBase('tblCustomerOrder', null, null, o), 'co');
  assert.equal(W.qhAliasBase('tbl_customer_order', null, null, o), 'co');
  assert.equal(W.qhAliasBase('vOrders', null, null, o), 'o');
  assert.equal(W.qhAliasBase('TMP_ORDERS', null, null, o), 'o');
  assert.equal(W.qhAliasBase('vendors', null, null, o), 'v');
  assert.equal(W.qhAliasBase('order_items', null, null, o), 'oi', 'a name with no prefix does not change');
});

// ---------- upper case ----------

test('with upper, the alias is in capitals', () => {
  const o = { upper: true };
  assert.equal(W.qhAliasBase('order_items', null, null, o), 'OI');
  assert.equal(W.qhAliasBase('users', null, null, o), 'U');
  assert.equal(W.qhAliasBase('2024_sales', null, null, o), 'T2S');
  assert.equal(W.qhAliasBase('tblCustomerOrder', null, null, { upper: true, skip: true }), 'CO');
});

test('a rule alias stays as the rule writes it', () => {
  const rules = W.qhAliasRules('audit_* = ad\ntbl_* = tb');
  const all = { as: true, upper: true, skip: true };
  assert.equal(W.qhAliasBase('audit_log', rules, null, all), 'ad');
  assert.equal(W.qhAliasBase('tbl_customer_order', rules, null, all), 'tb', 'the rule comes before skip');
});

test('the number goes on after the options', () => {
  assert.equal(W.qhJoinAlias('users', new Set(['u']), 'postgres', null, null, { upper: true }), 'U2');
  assert.equal(W.qhJoinAlias('tbl_in_stock', new Set(), 'postgres', null, null, { skip: true }), 'is2', 'IS is a keyword');
  assert.equal(W.qhJoinAlias('tbl_in_stock', new Set(), 'postgres', null, null, { skip: true, upper: true }), 'IS2');
});

// ---------- a picked table ----------

test('qhAutoAlias uses the options and leaves AS to the caller', () => {
  assert.equal(alias('SELECT * FROM ord|', 'orders', { upper: true }), 'O');
  assert.equal(alias('SELECT o.id FROM ord|', 'orders', { upper: true }), 'O2', 'o is used, case does not count');
  assert.equal(alias('SELECT * FROM tbl|', 'tbl_customer_order', { skip: true }), 'co');
  assert.equal(alias('SELECT * FROM ord|', 'orders', { as: true }), 'o', 'the alias word only');
  assert.equal(alias('SELECT * FROM ord| AS x', 'orders', { as: true, upper: true }), '', 'an alias is there');
  assert.equal(alias('DELETE FROM ord|', 'orders', { as: true }), '');
});

// ---------- JOIN items ----------

const META = {
  tables: ['users', 'audit_log', 'tbl_customer_order'],
  tableMeta: {
    users: [{ name: 'id', type: 'int' }],
    audit_log: [{ name: 'id', type: 'int' }, { name: 'user_id', type: 'int', fk: 'users.id' }],
    tbl_customer_order: [{ name: 'id', type: 'int' }, { name: 'user_id', type: 'int', fk: 'users.id' }],
  },
};
const JOIN_SQL = 'SELECT * FROM users u JOIN ';
const joinTexts = (rules, opts) => W.qhJoinSuggestions(JOIN_SQL, JOIN_SQL.length, META, 'postgres', rules, opts).items.map(i => i.text);

test('JOIN items keep their aliases with the default options', () => {
  for (const opts of [undefined, W.qhAliasOptsClean(null)]) {
    const t = joinTexts(null, opts);
    assert.ok(t.includes('audit_log al ON al.user_id = u.id'), t.join(' | '));
    assert.ok(t.includes('tbl_customer_order tco ON tco.user_id = u.id'), t.join(' | '));
  }
});

test('JOIN items use AS, capitals and the prefix skip', () => {
  const t = joinTexts(null, { as: true, upper: true, skip: true });
  assert.ok(t.includes('audit_log AS AL ON AL.user_id = u.id'), t.join(' | '));
  assert.ok(t.includes('tbl_customer_order AS CO ON CO.user_id = u.id'), t.join(' | '));
});

test('a JOIN item with a rule alias gets AS and keeps the rule case', () => {
  const t = joinTexts(W.qhAliasRules('audit_* = ad'), { as: true, upper: true });
  assert.ok(t.includes('audit_log AS ad ON ad.user_id = u.id'), t.join(' | '));
});

// ---------- the real editor ----------

function mountEditor(initial, store) {
  const dom = new JSDOM('<!doctype html><div id="root"></div>', { pretendToBeVisual: true, url: 'https://localhost/' });
  for (const k of ['window', 'document', 'navigator', 'HTMLElement', 'Element', 'Node', 'Event',
                   'KeyboardEvent', 'InputEvent', 'getComputedStyle', 'requestAnimationFrame',
                   'cancelAnimationFrame', 'localStorage']) {
    Object.defineProperty(globalThis, k, { value: dom.window[k], configurable: true, writable: true });
  }
  if (store) dom.window.localStorage.setItem('qh.alias.v1', JSON.stringify(store));
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  const React = require_('react');
  const ReactDOM = require_('react-dom/client');
  globalThis.React = React;
  const win = dom.window;
  win.React = React;
  win.ReactDOM = require_('react-dom');
  loadInto(win, 'qh-data.jsx', 'qh-editor.jsx');
  function Host() {
    const [v, setV] = React.useState(initial);
    return React.createElement(win.SqlEditor, { value: v, docId: 't1', fontSize: 13, schema: SCHEMA, engineId: 'postgres', onChange: setV });
  }
  const root = ReactDOM.createRoot(win.document.getElementById('root'));
  React.act(() => root.render(React.createElement(Host)));
  const drv = editorDriver(win);
  return {
    win, drv,
    caret(i) { drv.caret(i); },
    type(s) {
      for (const ch of s) {
        const [a, b] = drv.sel, v = drv.text;
        React.act(() => {
          drv.beforeInput('insertText', ch);
          drv.input(v.slice(0, a) + ch + v.slice(b), a + 1, 'insertText', ch);
        });
      }
    },
    press(key) { React.act(() => { drv.key(key); }); },
    first() { const o = win.document.querySelector('.qh-ac-ed-opt .qh-ac-ed-name'); return o ? o.textContent : null; },
  };
}

const dom = JSDOM ? {} : { skip: 'jsdom not installed' };

test('with AS and upper on, Tab writes orders AS O', dom, () => {
  const ed = mountEditor('SELECT * FROM ', { auto: true, as: true, upper: true });
  ed.caret(14);
  ed.type('ord');
  // The list is alphabetical (Devart): order_items comes before orders.
  assert.equal(ed.first(), 'order_items');
  ed.press('ArrowDown');
  ed.press('Tab');
  assert.equal(ed.drv.text, 'SELECT * FROM orders AS O');
});

test('with skip on, Tab writes the alias without the prefix', dom, () => {
  const ed = mountEditor('SELECT * FROM ', { auto: true, skip: true });
  ed.caret(14);
  ed.type('tbl');
  assert.equal(ed.first(), 'tbl_customer_order');
  ed.press('Tab');
  assert.equal(ed.drv.text, 'SELECT * FROM tbl_customer_order co');
});

test('a stored rule alias gets AS and keeps its case', dom, () => {
  const ed = mountEditor('SELECT * FROM ', { auto: true, rules: 'audit_* = ad', as: true, upper: true });
  ed.caret(14);
  ed.type('aud');
  ed.press('Tab');
  assert.equal(ed.drv.text, 'SELECT * FROM audit_log AS ad');
});

test('with the default options, Tab writes the alias as before', dom, () => {
  const ed = mountEditor('SELECT * FROM ');
  ed.caret(14);
  ed.type('tbl');
  ed.press('Tab');
  assert.equal(ed.drv.text, 'SELECT * FROM tbl_customer_order tco');
});

// ---------- the Format options popup ----------

function mountOptions(store) {
  const dom = new JSDOM('<!doctype html><div id="root"></div>', { pretendToBeVisual: true, url: 'https://localhost/' });
  for (const k of ['window', 'document', 'navigator', 'HTMLElement', 'Element', 'Node', 'Event', 'localStorage']) {
    Object.defineProperty(globalThis, k, { value: dom.window[k], configurable: true, writable: true });
  }
  if (store) dom.window.localStorage.setItem('qh.alias.v1', JSON.stringify(store));
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  const React = require_('react');
  const ReactDOM = require_('react-dom/client');
  globalThis.React = React;
  const win = dom.window;
  win.React = React;
  win.ReactDOM = require_('react-dom');
  loadInto(win, 'qh-data.jsx', 'qh-sqlformat.jsx', 'qh-editor.jsx');
  const root = ReactDOM.createRoot(win.document.getElementById('root'));
  React.act(() => root.render(React.createElement(win.FormatOptions, { engineId: 'postgres', onFormat: () => {} })));
  return {
    win, doc: win.document,
    stored() { return JSON.parse(win.localStorage.getItem('qh.alias.v1') || 'null'); },
    click(el) { React.act(() => el.click()); },
    box(re) {
      const l = [...win.document.querySelectorAll('.qh-fmt-check')].find(x => re.test(x.textContent));
      return l ? l.querySelector('input') : null;
    },
  };
}

const OPTION_LABELS = [
  ['as', /^Write AS before the alias$/],
  ['upper', /^Write the alias in upper case$/],
  ['skip', /^Skip the name prefix tbl, v, tmp, prc or fnc$/],
];

test('the Format options popup has the three alias options, off by default', dom, () => {
  const ui = mountOptions();
  for (const [key, re] of OPTION_LABELS) {
    const box = ui.box(re);
    assert.ok(box, key + ' has a box');
    assert.equal(box.checked, false, key + ' is off by default');
  }
});

test('a click on an alias option stores it at once and keeps the rest', dom, () => {
  const ui = mountOptions({ auto: true, rules: 'audit_* = ad' });
  for (const [key, re] of OPTION_LABELS) {
    ui.click(ui.box(re));
    assert.equal(ui.stored()[key], true, key + ' is stored');
  }
  assert.deepEqual(ui.stored(), { auto: true, rules: 'audit_* = ad', as: true, upper: true, skip: true });
  ui.click(ui.box(OPTION_LABELS[0][1]));
  assert.equal(ui.stored().as, false, 'a second click turns it off');
});

test('the popup shows stored options as checked', dom, () => {
  const ui = mountOptions({ as: true, upper: false, skip: true });
  assert.equal(ui.box(OPTION_LABELS[0][1]).checked, true);
  assert.equal(ui.box(OPTION_LABELS[1][1]).checked, false);
  assert.equal(ui.box(OPTION_LABELS[2][1]).checked, true);
});

// ---------- the wiring ----------

test('both editor engines pass the options to the pick and to the JOIN items', () => {
  const src = web('qh-editor.jsx');
  const count = (re) => (src.match(re) || []).length;
  // One shared copy (qhAcInsert, qhAcRefresh), and both engines call it.
  const fn = (name) => { const i = src.indexOf('\nfunction ' + name + '('); return src.slice(i, src.indexOf('\n}\n', i)); };
  assert.equal(count(/qhAutoAlias\(value, from, A\.end, item\.label, engineId, qhAliasRules\(ao\.rules\), q, ao\)/g), 1);
  assert.match(fn('qhAcInsert'), /qhAutoAlias\(value, from, A\.end, item\.label, engineId, qhAliasRules\(ao\.rules\), q, ao\)/);
  assert.equal(count(/if \(al\) text \+= \(ao\.as \? ' AS ' : ' '\) \+ al;/g), 1);
  assert.equal(count(/qhJoinSuggestions\(vt, vc, sch, engineId, qhAliasRules\(jao\.rules\), jao\)/g), 1);
  assert.match(fn('qhAcRefresh'), /qhJoinSuggestions\(vt, vc, sch, engineId, qhAliasRules\(jao\.rules\), jao\)/);
  assert.equal(count(/const accept = \(item, line, rng, tail\) => qhAcInsert\(acEnv\(\), item, line, rng, tail\);/g), 2, 'both engines');
  assert.equal(count(/const refreshAC = \(ta, afterLookup, force\) => qhAcRefresh\(acEnv\(\), ta, afterLookup, force\);/g), 2, 'both engines');
});
