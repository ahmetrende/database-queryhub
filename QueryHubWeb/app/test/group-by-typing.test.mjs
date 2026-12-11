// The GROUP BY row while the person types (2026-12-10, Devart A14, PR-10).
//
//   * After `GROUP BY ` a typed word opens the list. The row "Group by ..."
//     is first when the word starts the first expression of the row (case
//     ignored). Enter inserts the row (qhGroupByTyped, qhGroupByFirst).
//   * With nothing typed, the list stays shut: Enter starts a new line.
//   * Ctrl+Space does not change: it shows the row for any typed word.
// Both editor engines run this file (QH_EDITOR=cm6 or QH_EDITOR=textarea).
import test from 'node:test';
import assert from 'node:assert/strict';
import { editorDriver } from './_editor.mjs';
import { createRequire } from 'node:module';

import { bareWindow, loadInto } from './_load.mjs';

const require_ = createRequire(import.meta.url);
let JSDOM;
try { ({ JSDOM } = require_('jsdom')); } catch { JSDOM = null; }
const dom = JSDOM ? {} : { skip: 'jsdom not installed' };

const W = loadInto(bareWindow(), 'qh-data.jsx', 'qh-editor.jsx');
const at = (sql) => [sql.replace('|', ''), sql.indexOf('|')];
const typed = (sql) => { const [t, c] = at(sql); const r = W.qhGroupByTyped(t, c); return r ? r.text : null; };

// ---------- the pure functions ----------

test('qhGroupByTyped: a typed word that starts the first expression', () => {
  assert.equal(typed('SELECT a, b, count(*) FROM t GROUP BY a|'), 'a, b');
  assert.equal(typed('SELECT u.name, u.city, max(o.total) FROM u JOIN o ON 1 = 1 GROUP BY u|'), 'u.name, u.city', 'the qualifier');
  assert.equal(typed('SELECT Region, sum(x) FROM t GROUP BY re|'), 'Region', 'case ignored');
  assert.equal(typed('SELECT a, b FROM t GROUP BY\n  a|'), 'a, b', 'a new line after BY');
  const [t, c] = at('SELECT a, b FROM t GROUP BY a|');
  assert.deepEqual(W.qhGroupByTyped(t, c), { start: c - 1, end: c, text: 'a, b', count: 2 }, 'the typed word is replaced');
});

test('qhGroupByTyped: where it gives nothing', () => {
  assert.equal(typed('SELECT a, b FROM t GROUP BY |'), null, 'nothing typed');
  assert.notEqual(W.qhGroupByFill(...at('SELECT a, b FROM t GROUP BY |')), null, 'Ctrl+Space still has the row');
  assert.equal(typed('SELECT a, b FROM t GROUP BY b|'), null, 'b starts the second expression only');
  assert.equal(typed('SELECT a, b FROM t GROUP BY x|'), null, 'no match');
  assert.equal(typed('SELECT status, count(*) FROM t GROUP BY status|'), null, 'the row is the typed word');
  assert.equal(typed('SELECT a FROM t ORDER BY a|'), null, 'not GROUP BY');
  assert.equal(typed('SELECT count(*) FROM t GROUP BY c|'), null, 'only aggregates');
  assert.equal(typed('SELECT a, b FROM t GROUP BY a, a|'), null, 'not the first item of GROUP BY');
});

test('qhGroupByFirst puts the row first and selects it', () => {
  const g = { start: 30, end: 31, text: 'a, b', count: 2 };
  const none = W.qhGroupByFirst(null, g);
  assert.deepEqual(none.items.map(i => i.type), ['groupby']);
  assert.equal(none.items[0].label, 'Group by a, b');
  assert.equal(none.start, 30);
  assert.equal(none.end, 31);
  assert.equal(none.soft, false);
  const s = { start: 30, end: 31, soft: true, items: [{ text: 'ab_col', label: 'ab_col', type: 'column' }] };
  const both = W.qhGroupByFirst(s, g);
  assert.deepEqual(both.items.map(i => i.text), ['a, b', 'ab_col']);
  assert.equal(both.soft, false, 'the row is selected, not framed');
  assert.equal(s.items.length, 1, 'the input list does not change');
  const other = { start: 29, end: 31, items: [] };
  assert.equal(W.qhGroupByFirst(other, g), other, 'another start: no row');
  assert.equal(W.qhGroupByFirst(s, null), s, 'no GROUP BY row');
});

// ---------- the real editor ----------

const SCH = { tables: ['orders', 'users'], columns: [], dbs: [], tableCols: { orders: ['id', 'total'], users: ['id', 'name'] } };

function mount(initial, eng = 'postgres', schema = SCH) {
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
  const docId = 'gb-' + Math.random();
  function Host() {
    const [v, setV] = React.useState(initial);
    ctl.text = v;
    return React.createElement(win.SqlEditor, { value: v, docId, fontSize: 13, schema, engineId: eng, onChange: setV });
  }
  const root = ReactDOM.createRoot(win.document.getElementById('root'));
  React.act(() => root.render(React.createElement(Host)));
  const drv = editorDriver(win);
  return {
    win, drv, ctl,
    caret(i, j = i) { React.act(() => { drv.caret(i, j); }); },
    type(s) {
      for (const ch of s) {
        const [a, b] = drv.sel, v = drv.text;
        React.act(() => {
          drv.beforeInput('insertText', ch);
          drv.input(v.slice(0, a) + ch + v.slice(b), a + 1, 'insertText', ch);
        });
      }
    },
    press(key, mods = {}) {
      let ev;
      React.act(() => { ev = drv.key(key, mods); });
      return ev;
    },
    opts() { return Array.from(win.document.querySelectorAll('.qh-ac-ed-opt')); },
    hi() { const o = win.document.querySelector('.qh-ac-ed-opt.is-hi'); return o ? o.textContent : null; },
  };
}

// What a plain Enter that the list leaves alone does to the text. CodeMirror's
// Enter is a key handler, so it adds the line break. jsdom runs no default
// action for a textarea, so the text stays.
const lineBreak = (ed) => (ed.drv.engine === 'cm6' ? '\n' : '');
const hasGroupRow = (ed) => ed.opts().some(o => /^Group by/.test(o.textContent));

test('a typed letter after GROUP BY puts the GROUP BY row first, and Enter inserts it', dom, async () => {
  const sql = 'SELECT a, b, count(*) FROM t GROUP BY ';
  const ed = mount(sql);
  ed.caret(sql.length);
  ed.type('a');
  const first = ed.opts()[0];
  assert.ok(first && /^Group by a, b/.test(first.textContent), first && first.textContent);
  assert.match(ed.hi() || '', /^Group by a, b/, 'the row is selected');
  ed.press('Enter');
  assert.equal(ed.ctl.text, sql + 'a, b');
});

test('the typed letters match the first expression in any case', dom, async () => {
  const sql = 'SELECT Region, sum(x) FROM t GROUP BY ';
  const ed = mount(sql);
  ed.caret(sql.length);
  ed.type('re');
  assert.match(ed.opts()[0] ? ed.opts()[0].textContent : '', /^Group by Region/);
  ed.press('Enter');
  assert.equal(ed.ctl.text, sql + 'Region');
});

test('a typed letter that does not start the first expression shows no GROUP BY row', dom, async () => {
  const sql = 'SELECT a, b FROM t GROUP BY ';
  const ed = mount(sql);
  ed.caret(sql.length);
  ed.type('b');
  assert.ok(!hasGroupRow(ed), ed.opts().map(o => o.textContent).join('|'));
});

test('with nothing typed after GROUP BY, Enter starts a new line', dom, async () => {
  const sql = 'SELECT a, b FROM t GROUP BY';
  const ed = mount(sql);
  ed.caret(sql.length);
  ed.type(' ');
  assert.ok(!hasGroupRow(ed));
  const ev = ed.press('Enter');
  assert.ok(ed.drv.left(ev), 'the list leaves Enter alone');
  assert.equal(ed.drv.text, sql + ' ' + lineBreak(ed));
});

test('Ctrl+Space does not change: it shows the row also for another typed word', dom, async () => {
  const sql = 'SELECT a, b, count(*) FROM t GROUP BY ';
  const ed = mount(sql);
  ed.caret(sql.length);
  ed.type('b');
  ed.press(' ', { ctrlKey: true, code: 'Space' });
  const first = ed.opts()[0];
  assert.ok(first && /^Group by a, b/.test(first.textContent), first && first.textContent);
  ed.press('Enter');
  assert.equal(ed.ctl.text, sql + 'a, b', 'the typed b is replaced');
});
