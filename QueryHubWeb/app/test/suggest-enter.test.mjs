// Enter, Tab and the typing list (2026-12-10). The model is the completion
// list of SQL Complete.
//
//   * The best match is selected. Enter or Tab inserts it.
//   * Enter on a fully typed word inserts it (its case, its schema) and
//     starts the new line.
//   * Where the person types a NEW name, the best match is only framed: after
//     a table of a FROM list (an alias), after AS, and for the name of a new
//     object. Enter starts a new line and the typed name stays. Tab does not
//     insert either. An arrow key selects the framed row: then both insert.
//   * After a table of a FROM list the list holds only keywords that can
//     follow the table. No table, column or function.
//   * Enter with Ctrl, Cmd, Alt or Shift never inserts: Ctrl+Enter runs.
//
// The cases R1 to R5 are the reports that led to the rules:
//   R1  `FROM dba.table_size t` + Enter wrote a table name over the alias.
//   R2  the same with the alias `ts` (the initials of table_size).
//   R3  `AS total` + Enter wrote `total_bytes`.
//   R4  `IS null` + Enter wrote NULL and made no line break.
//   R5  Ctrl+Enter with the list open picked a row and did not run.
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, resolve } from 'node:path';
import { createRequire } from 'node:module';

import { editorDriver } from './_editor.mjs';
import { bareWindow, loadInto } from './_load.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const require_ = createRequire(import.meta.url);
let JSDOM;
try { ({ JSDOM } = require_('jsdom')); } catch { JSDOM = null; }

const W = loadInto(bareWindow(), 'qh-data.jsx', 'qh-editor.jsx');

const SCHEMA = {
  tables: ['table_size', 'orders', 'users', 'audit_log'],
  columns: ['id', 'size_bytes', 'total_bytes', 'nullable', 'user_id'],
  dbs: [],
  tableCols: { table_size: ['id', 'size_bytes', 'total_bytes'], orders: ['id', 'user_id'], users: ['id'], audit_log: ['id'] },
  // audit_log has no schema here: its pick inserts the bare name.
  qualify: { table_size: 'dba.table_size', orders: 'sales.orders', users: 'public.users' },
};

// ---------------------------------------------------------------------------
// qhListKey: what Enter and Tab do
// ---------------------------------------------------------------------------

const key = W.qhListKey;
const row = (text, type = 'table', extra = {}) => ({ text, label: text, type, ...extra });
// A list with the first row highlighted.
const list = (items, extra = {}) => ({ items, idx: 0, start: 0, end: 0, ...extra });
const NO_MODS = { ctrlKey: false, metaKey: false, altKey: false, shiftKey: false };

test('the helpers are published for the tests', () => {
  for (const n of ['qhListKey', 'qhFullyTyped', 'qhNameSlot', 'qhKeywordsAfterRef']) assert.equal(typeof W[n], 'function', n);
});

test('the selected row is inserted by Enter and by Tab', () => {
  const users = list([row('public.users', 'table', { label: 'users' })]);
  assert.equal(key(users, 'us', 'Enter', NO_MODS), 'pick', 'FROM us + Enter gives public.users');
  assert.equal(key(users, 'us', 'Tab', NO_MODS), 'pick');
  assert.equal(key(list([row('count_orders(', 'function', { label: 'count_orders' })]), 'count_ord', 'Enter'), 'pick');
  assert.equal(key(list([row('SELECT * FROM ', 'snippet', { label: 'ssf' })]), 'ssf', 'Enter'), 'pick', 'a snippet key is no fully typed word');
  assert.equal(key(list([row('id, total', 'expand')]), '*', 'Enter'), 'pick');
});

test('R4: Enter on a fully typed word inserts it and starts a new line', () => {
  const nul = list([row('NULL', 'keyword'), row('nullable', 'column')]);
  assert.equal(key(nul, 'null', 'Enter'), 'pick-line', 'null becomes NULL, then the new line');
  assert.equal(key(nul, 'null', 'Tab'), 'pick', 'Tab adds no line');
  assert.equal(key(nul, 'nul', 'Enter'), 'pick', 'nul is not the whole word');
  const users = list([row('public.users', 'table', { label: 'users' })]);
  assert.equal(key(users, 'users', 'Enter'), 'pick-line', 'the schema is missing: insert, then the new line');
  assert.equal(key(list([row('"user"', 'column', { label: 'user' })]), 'user', 'Enter'), 'pick-line', 'the quotes are missing');
  assert.equal(key(list([row('count(', 'function', { label: 'count' })]), 'count', 'Enter'), 'pick', 'a function writes its paren: no new line');
});

test('a row that is the typed text, letter for letter, has nothing to insert', () => {
  assert.equal(key(list([row('users'), row('users_old')]), 'users', 'Enter'), 'pass');
  assert.equal(key(list([row('users'), row('users_old')]), 'users', 'Tab'), 'pass');
  assert.equal(key(list([row('NULL', 'keyword'), row('NULLIF(', 'function')]), 'NULL', 'Enter'), 'pass');
});

test('R1 and R3: a framed list inserts nothing on Enter or Tab', () => {
  const alias = list([row('TABLESAMPLE BERNOULLI', 'keyword')], { soft: true });
  assert.equal(key(alias, 't', 'Enter', NO_MODS), 'pass', 'R1: the alias t stays');
  assert.equal(key(alias, 't', 'Tab', NO_MODS), 'pass');
  const as = list([row('total_bytes', 'column')], { soft: true });
  assert.equal(key(as, 'total', 'Enter'), 'pass', 'R3: the name after AS stays');
  assert.equal(key(list([row('Total', 'column')], { soft: true }), 'total', 'Enter'), 'pass', 'a new name is never changed to an old one');
});

test('an arrow key selects the framed row: then Enter and Tab insert it', () => {
  const moved = list([row('WHERE', 'keyword'), row('WITH', 'keyword')], { soft: true, moved: true });
  assert.equal(key(moved, 'w', 'Enter'), 'pick');
  assert.equal(key(moved, 'w', 'Tab'), 'pick');
});

test('a fully typed keyword in a framed list is written by Enter, with the new line', () => {
  const where = list([row('WHERE', 'keyword')], { soft: true });
  assert.equal(key(where, 'where', 'Enter'), 'pick-line', 'where is no alias: WHERE and a new line');
  assert.equal(key(where, 'WHERE', 'Enter'), 'pass', 'nothing to change: the plain new line');
  assert.equal(key(where, 'where', 'Tab'), 'pass');
  assert.equal(key(where, 'wher', 'Enter'), 'pass');
});

test('R5: Enter with a modifier key never inserts', () => {
  const lists = [
    list([row('orders')]),
    list([row('orders')], { moved: true }),
    list([row('WHERE', 'keyword')], { soft: true, moved: true }),
    list([row('id', 'column', { key: 'c0:id' })], { cols: true, checked: [{ key: 'c0:id', text: 'id' }] }),
  ];
  for (const l of lists) {
    for (const mod of ['ctrlKey', 'metaKey', 'altKey', 'shiftKey']) {
      assert.equal(key(l, 'o', 'Enter', { ...NO_MODS, [mod]: true }), 'pass', mod);
    }
    assert.equal(key(l, 'o', 'Enter', NO_MODS), 'pick');
  }
  assert.equal(key(list([row('orders')]), 'ord', 'Tab', { ...NO_MODS, shiftKey: true }), 'pick', 'Tab is as before');
});

test('checked rows are inserted, also in a framed list', () => {
  assert.equal(key(list([row('id', 'column')], { cols: true, checked: [{ key: 'a', text: 'id' }] }), '', 'Enter'), 'pick');
  assert.equal(key(list([row('id', 'column')], { soft: true, checked: [{ key: 'a', text: 'id' }] }), '', 'Enter'), 'pick');
});

test('no list, an empty list or a header row passes', () => {
  assert.equal(key(null, 'a', 'Enter'), 'pass');
  assert.equal(key({ items: [], idx: 0 }, 'a', 'Enter'), 'pass', 'nothing is selected');
  assert.equal(key(list([{ header: true, type: 'group', text: '' }]), 'a', 'Enter'), 'pass');
  assert.equal(key(list([row('orders')], { idx: 5 }), 'ord', 'Tab'), 'pass', 'no row at the index');
});

test('qhFullyTyped: only the case, the schema or the quotes are missing', () => {
  const full = W.qhFullyTyped;
  assert.equal(full(row('WHERE', 'keyword'), 'where'), true);
  assert.equal(full(row('public.users', 'table', { label: 'users' }), 'Users'), true);
  assert.equal(full(row('public.users', 'table', { label: 'users' }), 'public.users'), true);
  assert.equal(full(row('public.users', 'table', { label: 'users' }), 'user'), false);
  assert.equal(full(row('ORDER BY', 'keyword'), 'order'), false, 'a phrase has more words');
  assert.equal(full(row('count(', 'function', { label: 'count' }), 'count'), false);
  assert.equal(full(row('SELECT * FROM ', 'snippet', { label: 'ssf' }), 'ssf'), false);
  assert.equal(full(row('users'), ''), false);
});

test('a word in another case keeps the typing list open', () => {
  const nul = [{ text: 'NULL', type: 'keyword' }];
  assert.equal(W.qhListAddsNothing(nul, 'NULL', true), true, 'letter for letter: nothing to add');
  assert.equal(W.qhListAddsNothing(nul, 'null', true), false, 'Enter can still write NULL');
  assert.equal(W.qhListAddsNothing(nul, 'null'), true, 'without `exact` the case does not count, as before');
});

// ---------------------------------------------------------------------------
// qhNameSlot, through the real list: where the list is framed, and what the
// list holds after a table of a FROM list
// ---------------------------------------------------------------------------

const sug = (sql, eng = 'postgres', opts) => {
  const c = sql.indexOf('|');
  return W.qhBuildSuggest(sql.replace('|', ''), c, SCHEMA, eng, opts);
};
const types = (r) => (r ? [...new Set(r.items.map(i => i.type))] : []);
const texts = (r) => (r ? r.items.map(i => i.text) : []);

test('R1: after a table of a FROM list the list is framed and holds keywords only', () => {
  for (const sql of ['SELECT * FROM dba.table_size t|', 'SELECT * FROM users w|', 'SELECT * FROM orders o JOIN users u|',
                     'SELECT * FROM (SELECT 1) w|', 'SELECT * FROM orders o, users w|', 'DELETE FROM users w|',
                     'SELECT * FROM generate_series(1, 3) w|', 'SELECT * FROM "Users" w|']) {
    const r = sug(sql);
    assert.ok(r, sql + ': a keyword matches');
    assert.equal(r.soft, true, sql + ': framed');
    assert.deepEqual(types(r), ['keyword'], sql + ': no table, column or function');
  }
  assert.ok(texts(sug('SELECT * FROM users w|')).includes('WHERE'));
  assert.ok(texts(sug('SELECT * FROM orders o JOIN users u|')).includes('USING'));
  assert.ok(!texts(sug('SELECT * FROM dba.table_size t|')).some(t => /table_size|total_bytes|TABLE$|THEN/.test(t)));
});

test('R2: an alias that starts no keyword opens no list', () => {
  assert.equal(sug('SELECT * FROM dba.table_size ts|'), null);
  assert.equal(sug('SELECT * FROM dba.table_size x|'), null);
});

test('after the table and its alias only a keyword fits, and it is selected', () => {
  for (const sql of ['SELECT * FROM users u wh|', 'SELECT * FROM users AS u wh|', 'SELECT * FROM dba.table_size t wh|',
                     'SELECT * FROM orders o, users u wh|']) {
    const r = sug(sql);
    assert.deepEqual(texts(r), ['WHERE'], sql);
    assert.equal(r.soft, undefined, sql + ': selected, not framed');
  }
  const j = texts(sug('SELECT * FROM users u le|'));
  assert.ok(j.includes('LEFT JOIN') && j.includes('LEFT'), 'phrases that can follow a table are in the list');
});

test('each engine gets its own keywords after a table', () => {
  assert.ok(texts(sug('SELECT * FROM users u li|')).includes('LIMIT'));
  assert.ok(!texts(sug('SELECT * FROM users u li|', 'mssql')).includes('LIMIT'));
  assert.ok(texts(sug('SELECT * FROM users u cr|', 'mssql')).includes('CROSS APPLY'));
  assert.ok(texts(sug('SELECT * FROM users pre|', 'clickhouse')).includes('PREWHERE'));
  assert.ok(W.qhKeywordsAfterRef('postgres').includes('WHERE') && !W.qhKeywordsAfterRef('postgres').includes('SELECT'));
});

test('R3: after AS the list is framed', () => {
  assert.equal(sug('SELECT sum(size_bytes) AS total|').soft, true, 'a column alias');
  assert.equal(sug('SELECT * FROM users AS u|').soft, true, 'a table alias');
  assert.equal(sug('WITH c AS (SELECT 1) SELECT id AS u|').soft, true);
});

test('AS before a query is no place for a new name', () => {
  const view = sug('CREATE VIEW v AS sel|');
  assert.ok(texts(view).includes('SELECT'));
  assert.equal(view.soft, undefined);
  assert.equal(sug('WITH c AS (SELECT 1), d AS sel|').soft, undefined, 'the header of the next CTE');
});

test('the name of a new object is framed', () => {
  assert.equal(sug('CREATE TABLE ord|').soft, true);
  assert.equal(sug('CREATE TABLE IF NOT EXISTS ord|').soft, true);
  assert.equal(sug('CREATE TABLE sales.ord|').soft, true, 'with a schema in front');
  assert.equal(sug('CREATE OR REPLACE VIEW us|').soft, true);
  assert.equal(sug('CREATE INDEX ix ON ord|').soft, undefined, 'the table of an index is an old name');
});

test('every other position selects the best match, as before', () => {
  const from = sug('SELECT * FROM us|');
  assert.equal(from.soft, undefined);
  assert.equal(from.items[0].text, 'public.users');
  assert.ok(texts(sug('SELECT * FROM users WHERE id IS DISTINCT FROM user_id an|')).includes('AND'), 'IS DISTINCT FROM is no FROM list');
  assert.ok(texts(sug('SELECT id, user_id fr|')).includes('FROM'), 'a select list comma is no FROM comma');
  assert.ok(texts(sug('SELECT * FROM users WHERE id = 1 an|')).includes('AND'));
  assert.ok(sug('SELECT * FROM users u WHERE u.id = us|').items.some(i => i.type === 'column' && i.label === 'user_id'));
});

test('Ctrl+Space in an alias position selects, and still lists keywords only', () => {
  const r = sug('SELECT * FROM users |', 'postgres', { force: true });
  assert.equal(r.soft, undefined);
  assert.deepEqual(types(r), ['keyword']);
  assert.ok(texts(r).includes('WHERE') && texts(r).includes('LEFT JOIN'));
});

test('both editor engines use qhListKey, a hover sets no `moved`, and the frame has a style', () => {
  const src = readFileSync(resolve(HERE, '..', 'src', 'qh-editor.jsx'), 'utf8');
  const count = (s) => src.split(s).length - 1;
  // The list keys live once, in qhAcKey. Both key handlers call it.
  const at = src.indexOf('\nfunction qhAcKey(');
  const shared = src.slice(at, src.indexOf('\n}\n', at));
  assert.equal(count('const act = qhListKey(ac, value.slice(itFrom, ac.end), e.key, e);'), 1);
  assert.ok(shared.includes('const act = qhListKey(ac, value.slice(itFrom, ac.end), e.key, e);'), 'in qhAcKey');
  assert.equal(count('const framed = !!(ac.soft || ac.partial) && !ac.moved;'), 1);
  assert.ok(shared.includes('const framed = !!(ac.soft || ac.partial) && !ac.moved;'), 'in qhAcKey');
  assert.equal(count('if (qhAcKey(acEnv(), e)) return;'), 2, 'the CodeMirror and the textarea key handler');
  assert.equal(count("? ' is-frame' : ' is-hi'"), 2);
  // A hover does not move the highlight (Devart A4): only a key or a click does.
  assert.equal(count('onMouseMove={() => { if (i !== ac.idx) setAc(a => ({ ...a, idx: i })); }}'), 0);
  assert.equal(count('onMouseEnter={() => setAc('), 0, 'a list that opens under a still pointer keeps its row');
  const html = readFileSync(resolve(HERE, '..', '..', 'QueryHub.html'), 'utf8');
  assert.match(html, /\.qh-ac-ed-opt\.is-frame \{ box-shadow: inset/);
});

// ---------------------------------------------------------------------------
// The real editor, real keys. The engine comes from QH_EDITOR (_editor.mjs).
// ---------------------------------------------------------------------------

function mountEditor(initial) {
  const dom = new JSDOM('<!doctype html><div id="root"></div>', { pretendToBeVisual: true, url: 'https://localhost/' });
  for (const k of ['window', 'document', 'navigator', 'HTMLElement', 'Element', 'Node', 'Event',
                   'KeyboardEvent', 'InputEvent', 'getComputedStyle', 'requestAnimationFrame',
                   'cancelAnimationFrame', 'localStorage']) {
    Object.defineProperty(globalThis, k, { value: dom.window[k], configurable: true, writable: true });
  }
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  const React = require_('react');
  const ReactDOM = require_('react-dom/client');
  globalThis.React = React;
  const win = dom.window;
  win.React = React;
  win.ReactDOM = require_('react-dom');
  loadInto(win, 'qh-data.jsx', 'qh-editor.jsx');
  const ctl = { runs: 0 };
  function Host() {
    const [v, setV] = React.useState(initial);
    return React.createElement(win.SqlEditor, { value: v, docId: 't1', fontSize: 13, schema: SCHEMA, engineId: 'postgres',
      onChange: setV, onRun: () => { ctl.runs += 1; } });
  }
  const root = ReactDOM.createRoot(win.document.getElementById('root'));
  React.act(() => root.render(React.createElement(Host)));
  const drv = editorDriver(win);
  const q = (sel) => win.document.querySelector(sel);
  const name = (o) => (o ? o.querySelector('.qh-ac-ed-name').textContent : null);
  const ed = {
    win, drv, ctl,
    /** Put the caret at the end of the text. */
    end() { drv.caret(initial.length); return ed; },
    type(s) {
      for (const ch of s) {
        const [a, b] = drv.sel, v = drv.text;
        React.act(() => {
          drv.beforeInput('insertText', ch);
          drv.input(v.slice(0, a) + ch + v.slice(b), a + 1, 'insertText', ch);
        });
      }
    },
    press(k, mods = {}) { let ev; React.act(() => { ev = drv.key(k, mods); }); return ev; },
    ctrlSpace() { return ed.press(' ', { ctrlKey: true, code: 'Space' }); },
    popup() { return q('.qh-ac-ed'); },
    first() { return name(q('.qh-ac-ed-opt')); },
    /** The selected row and the framed row, by name, or null. */
    selected() { return name(q('.qh-ac-ed-opt.is-hi')); },
    framed() { return name(q('.qh-ac-ed-opt.is-frame')); },
  };
  return ed;
}

const dom = JSDOM ? {} : { skip: 'jsdom not installed' };
// What a plain Enter that the list leaves alone does to the text. CodeMirror's
// Enter is a key handler, so it adds the line break. jsdom runs no default
// action for a textarea, so the text stays.
const lineBreak = (ed) => (ed.drv.engine === 'cm6' ? '\n' : '');

test('R1: Enter after a one-letter alias keeps the alias and starts a new line', dom, () => {
  const sql = 'SELECT * FROM dba.table_size ';
  const ed = mountEditor(sql).end();
  ed.type('t');
  assert.equal(ed.framed(), 'TABLESAMPLE BERNOULLI', 'the best match is framed');
  assert.equal(ed.selected(), null, 'no row is selected');
  const ev = ed.press('Enter');
  assert.ok(ed.drv.left(ev), 'the list leaves Enter alone');
  assert.equal(ed.drv.text, sql + 't' + lineBreak(ed), 'the alias stays as typed');
  assert.equal(ed.popup(), null, 'the list is shut');
});

test('R2: Enter after a two-letter alias keeps the alias and starts a new line', dom, () => {
  const sql = 'SELECT * FROM dba.table_size ';
  const ed = mountEditor(sql).end();
  ed.type('ts');
  assert.equal(ed.popup(), null, 'no keyword starts with ts: no list');
  const ev = ed.press('Enter');
  assert.ok(ed.drv.left(ev));
  assert.equal(ed.drv.text, sql + 'ts' + lineBreak(ed));
});

test('R3: Enter after a column alias keeps the alias and starts a new line', dom, () => {
  const sql = 'SELECT sum(size_bytes) AS ';
  const ed = mountEditor(sql).end();
  ed.type('total');
  assert.equal(ed.framed(), 'total_bytes', 'the list is open, and its best match is framed');
  const ev = ed.press('Enter');
  assert.ok(ed.drv.left(ev));
  assert.equal(ed.drv.text, sql + 'total' + lineBreak(ed));
  assert.equal(ed.popup(), null);
});

test('R4: Enter after a fully typed keyword writes it in its case and starts a new line', dom, () => {
  const sql = 'SELECT * FROM users WHERE id IS ';
  const ed = mountEditor(sql).end();
  ed.type('null');
  assert.equal(ed.selected(), 'NULL');
  const ev = ed.press('Enter');
  assert.ok(ev.defaultPrevented, 'one step: the keyword and the line break');
  assert.equal(ed.drv.text, sql + 'NULL\n');
  assert.equal(ed.popup(), null);
});

test('R5: Ctrl+Enter with the list open runs the query and inserts nothing', dom, () => {
  const sql = 'SELECT * FROM ';
  const ed = mountEditor(sql).end();
  ed.type('us');
  assert.equal(ed.selected(), 'users', 'the list is open with a selected row');
  const ev = ed.press('Enter', { ctrlKey: true });
  assert.equal(ed.ctl.runs, 1, 'Run got the key');
  assert.ok(ev.defaultPrevented, 'no line break');
  assert.equal(ed.drv.text, sql + 'us', 'no row went into the text');
  assert.equal(ed.popup(), null);
});

test('Cmd+Enter with the list open runs the query too', dom, () => {
  const sql = 'SELECT * FROM ';
  const ed = mountEditor(sql).end();
  ed.type('us');
  ed.press('Enter', { metaKey: true });
  assert.equal(ed.ctl.runs, 1);
  assert.equal(ed.drv.text, sql + 'us');
});

test('FROM us + Enter inserts the table with its schema and an alias', dom, () => {
  const ed = mountEditor('SELECT * FROM ').end();
  ed.type('us');
  assert.equal(ed.selected(), 'users');
  const ev = ed.press('Enter');
  assert.ok(ev.defaultPrevented, 'Enter is the pick here, not a new line');
  assert.equal(ed.drv.text, 'SELECT * FROM public.users u');
});

test('FROM us + Tab does the same', dom, () => {
  const ed = mountEditor('SELECT * FROM ').end();
  ed.type('us');
  ed.press('Tab');
  assert.equal(ed.drv.text, 'SELECT * FROM public.users u');
});

test('a fully typed table + Enter gets its schema, its alias and the new line', dom, () => {
  const ed = mountEditor('SELECT * FROM ').end();
  ed.type('users');
  ed.press('Enter');
  assert.equal(ed.drv.text, 'SELECT * FROM public.users u\n');
});

test('a fully typed WHERE + Enter is WHERE and a new line', dom, () => {
  // After the table and its alias: the keyword is selected.
  const a = mountEditor('SELECT * FROM users u ').end();
  a.type('where');
  assert.equal(a.selected(), 'WHERE');
  a.press('Enter');
  assert.equal(a.drv.text, 'SELECT * FROM users u WHERE\n');
  // Right after the table: the keyword is framed, and `where` is no alias.
  const b = mountEditor('SELECT * FROM users ').end();
  b.type('where');
  assert.equal(b.framed(), 'WHERE');
  b.press('Enter');
  assert.equal(b.drv.text, 'SELECT * FROM users WHERE\n');
  // Typed in its own case: nothing to insert, the plain new line.
  const c = mountEditor('SELECT * FROM users u ').end();
  c.type('WHERE');
  assert.equal(c.popup(), null);
  c.press('Enter');
  assert.equal(c.drv.text, 'SELECT * FROM users u WHERE' + lineBreak(c));
});

test('an arrow key in an alias position selects the framed row, and Enter inserts it', dom, () => {
  const sql = 'SELECT * FROM dba.table_size ';
  const ed = mountEditor(sql).end();
  ed.type('w');
  assert.equal(ed.framed(), 'WHERE');
  assert.equal(ed.selected(), null);
  ed.press('ArrowDown');
  assert.equal(ed.selected(), 'WHERE', 'the first arrow key selects the framed row');
  assert.equal(ed.framed(), null);
  const ev = ed.press('Enter');
  assert.ok(ev.defaultPrevented);
  assert.equal(ed.drv.text, sql + 'WHERE');
});

test('Tab in an alias position inserts nothing until an arrow key selects a row', dom, () => {
  const sql = 'SELECT * FROM dba.table_size ';
  const ed = mountEditor(sql).end();
  ed.type('w');
  ed.press('Tab');
  assert.ok(!ed.drv.text.includes('WHERE'), ed.drv.text);
  assert.ok(ed.drv.text.startsWith(sql + 'w'), 'the alias stays');
  assert.equal(ed.popup(), null);
  const ed2 = mountEditor(sql).end();
  ed2.type('w');
  ed2.press('ArrowDown');
  ed2.press('ArrowDown');
  ed2.press('Tab');
  // WHERE, WINDOW, WITH: the keywords sort by name (qhRankCmp).
  assert.equal(ed2.drv.text, sql + 'WINDOW', 'the second arrow key moves to the next row');
});

test('Ctrl+Space in an alias position selects a keyword, and Enter inserts it', dom, () => {
  const sql = 'SELECT * FROM users ';
  const ed = mountEditor(sql).end();
  ed.ctrlSpace();
  const sel = ed.selected();
  assert.ok(sel, 'the first row is selected');
  assert.equal(ed.framed(), null);
  // The keywords follow the Devart order after a FROM table: AS is first.
  assert.equal(sel, 'AS', sel + ' is the first keyword after a table');
  ed.press('Enter');
  assert.equal(ed.drv.text, sql + sel);
});

test('the name of a new table stays as typed', dom, () => {
  const sql = 'CREATE TABLE ';
  const ed = mountEditor(sql).end();
  ed.type('ord');
  assert.equal(ed.framed(), 'orders', 'the old table is only framed');
  const ev = ed.press('Enter');
  assert.ok(ed.drv.left(ev));
  assert.equal(ed.drv.text, sql + 'ord' + lineBreak(ed));
});
