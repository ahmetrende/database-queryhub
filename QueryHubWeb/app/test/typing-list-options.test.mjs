// Typing list options (2026-12-11, Devart A26, A27, A28).
//
//   * on           the list opens while you type. Off: only Ctrl+Space.
//   * delay        ms after the last key before the list opens while typing.
//   * commitChars  characters that pick the highlighted row and type themselves.
//   * commitSpace  a space does the same.
//   * cycle        the arrows go round at the ends of the list.
//   * kwCase       'asTyped' writes a picked keyword in the typed case.
//   * Ctrl held over the open list makes it see-through (`is-peek`).
// The defaults keep the list as it was. They live in qh.ac.opts.v1, and the
// Format options popup sets them. Run with QH_EDITOR=cm6 and QH_EDITOR=textarea.
import test from 'node:test';
import assert from 'node:assert/strict';
import { editorDriver } from './_editor.mjs';
import { createRequire } from 'node:module';

import { bareWindow, loadInto } from './_load.mjs';
import { web } from './_mount.mjs';

const require_ = createRequire(import.meta.url);
let JSDOM;
try { ({ JSDOM } = require_('jsdom')); } catch { JSDOM = null; }
const dom = JSDOM ? {} : { skip: 'jsdom not installed' };

const W = loadInto(bareWindow(), 'qh-data.jsx', 'qh-editor.jsx');

// ---------- the store ----------

test('the defaults keep the list as it was', () => {
  assert.equal(W.QH_AC_OPTS_KEY, 'qh.ac.opts.v1');
  assert.deepEqual(W.qhAcOptsClean(null),
    { on: true, delay: 0, commitChars: '', commitSpace: false, cycle: true, kwCase: 'upper' });
  assert.deepEqual([...W.QH_AC_DELAYS], [0, 100, 200, 300, 500]);
});

test('a bad stored value falls back to the default', () => {
  const o = W.qhAcOptsClean({ on: 0, delay: 250, commitChars: 'a.b, ;_.', commitSpace: 'yes', cycle: null, kwCase: 'lower' });
  assert.equal(o.on, true, 'only false turns the list off');
  assert.equal(o.delay, 0, '250 is no allowed delay');
  assert.equal(o.commitChars, '.,;', 'no letters, no space, no _, no repeats');
  assert.equal(o.commitSpace, false, 'only true turns it on');
  assert.equal(o.cycle, true);
  assert.equal(o.kwCase, 'upper');
  const on = W.qhAcOptsClean({ on: false, delay: 200, commitChars: '.()', commitSpace: true, cycle: false, kwCase: 'asTyped' });
  assert.deepEqual(on, { on: false, delay: 200, commitChars: '.()', commitSpace: true, cycle: false, kwCase: 'asTyped' });
});

// ---------- the pure helpers ----------

test('qhAcMove goes round by default and stops at the ends without cycle', () => {
  const items = [{ header: true }, {}, {}, {}];
  assert.equal(W.qhAcMove(items, 3, 1, true), 1, 'the last row goes to the first, past the header');
  assert.equal(W.qhAcMove(items, 1, -1, true), 3, 'the first row goes to the last');
  assert.equal(W.qhAcMove(items, 3, 1, false), 3, 'stops at the last row');
  assert.equal(W.qhAcMove(items, 1, -1, false), 1, 'stops at the first row, never on a header');
  assert.equal(W.qhAcMove(items, 1, 1, false), 2);
});

test('qhKwCaseAsTyped follows the first run of typed letters', () => {
  assert.equal(W.qhKwCaseAsTyped('SELECT', 'sel'), 'select');
  assert.equal(W.qhKwCaseAsTyped('SELECT', 'Sel'), 'Select');
  assert.equal(W.qhKwCaseAsTyped('SELECT', 'SEL'), 'SELECT');
  assert.equal(W.qhKwCaseAsTyped('ORDER BY', 'ord'), 'order by');
  assert.equal(W.qhKwCaseAsTyped('ORDER BY', 'Ord'), 'Order By');
  assert.equal(W.qhKwCaseAsTyped('SELECT', 'S'), 'SELECT', 'one capital keeps the capitals');
  assert.equal(W.qhKwCaseAsTyped('SELECT', 'sEl'), 'SELECT', 'a mixed run keeps the capitals');
  assert.equal(W.qhKwCaseAsTyped('SELECT', ''), 'SELECT');
  assert.equal(W.qhKwCaseAsTyped('countIf(', 'cou'), 'countIf(', 'a text with small letters stays');
});

test('qhAcCommitKey picks only a highlighted name row', () => {
  const opts = W.qhAcOptsClean({ commitChars: '.,', commitSpace: true });
  const ac = { items: [{ text: 'orders', label: 'orders', type: 'table' }], idx: 0 };
  assert.equal(W.qhAcCommitKey(ac, 'ord', '.', opts), true);
  assert.equal(W.qhAcCommitKey(ac, 'ord', ' ', opts), true);
  assert.equal(W.qhAcCommitKey(ac, 'ord', ';', opts), false, '; is no commit character here');
  assert.equal(W.qhAcCommitKey(ac, 'ord', ' ', W.qhAcOptsClean(null)), false, 'space is off by default');
  assert.equal(W.qhAcCommitKey(ac, 'orders', '.', opts), false, 'the row only repeats the typed text');
  assert.equal(W.qhAcCommitKey({ ...ac, soft: true }, 'ord', '.', opts), false, 'a framed row of a new name');
  assert.equal(W.qhAcCommitKey({ ...ac, soft: true, moved: true }, 'ord', '.', opts), true, 'an arrow key selected it');
  const snip = { items: [{ text: 'SELECT * FROM ', label: 'ssf', type: 'snippet' }], idx: 0 };
  assert.equal(W.qhAcCommitKey(snip, 'ss', '.', opts), false, 'a snippet picks with Enter and Tab only');
});

// ---------- the real editor ----------

const SCH = { tables: ['orders', 'order_items', 'users'], columns: [], dbs: [], tableCols: { orders: ['id', 'total'] } };

function mount(initial, store, schema = SCH) {
  const d = new JSDOM('<!doctype html><div id="root"></div>', { pretendToBeVisual: true, url: 'https://localhost/' });
  for (const k of ['window', 'document', 'navigator', 'HTMLElement', 'Element', 'Node', 'Event',
                   'KeyboardEvent', 'MouseEvent', 'InputEvent', 'getComputedStyle', 'requestAnimationFrame',
                   'cancelAnimationFrame', 'localStorage']) {
    Object.defineProperty(globalThis, k, { value: d.window[k], configurable: true, writable: true });
  }
  if (store) d.window.localStorage.setItem('qh.ac.opts.v1', JSON.stringify(store));
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  const React = require_('react');
  const ReactDOM = require_('react-dom/client');
  globalThis.React = React;
  const win = d.window;
  win.React = React;
  win.ReactDOM = require_('react-dom');
  loadInto(win, 'qh-data.jsx', 'qh-editor.jsx');
  const ctl = {};
  const docId = 'pr14-' + Math.random();
  function Host() {
    const [v, setV] = React.useState(initial);
    ctl.text = v;
    return React.createElement(win.SqlEditor, { value: v, docId, fontSize: 13, schema, engineId: 'postgres', onChange: setV });
  }
  const root = ReactDOM.createRoot(win.document.getElementById('root'));
  React.act(() => root.render(React.createElement(Host)));
  const drv = editorDriver(win);
  const ed = {
    win, drv, ctl,
    caret(i) { React.act(() => { drv.caret(i); }); },
    type(s) {
      for (const ch of s) {
        const [a, b] = drv.sel, v = drv.text;
        React.act(() => {
          drv.beforeInput('insertText', ch);
          drv.input(v.slice(0, a) + ch + v.slice(b), a + 1, 'insertText', ch);
        });
      }
    },
    press(key, mods = {}, type = 'keydown') { let ev; React.act(() => { ev = drv.key(key, mods, type); }); return ev; },
    wait(ms) { return React.act(() => new Promise(r => setTimeout(r, ms))); },
    list() { return win.document.querySelector('.qh-ac-ed'); },
    opts() { return Array.from(win.document.querySelectorAll('.qh-ac-ed-opt')); },
    hi() { const o = win.document.querySelector('.qh-ac-ed-opt.is-hi .qh-ac-ed-name'); return o ? o.textContent : null; },
    // Move the highlight to the row named `name`, then press Tab.
    pick(name) {
      for (let i = 0; i < 80 && ed.hi() !== name; i++) ed.press('ArrowDown');
      assert.equal(ed.hi(), name, 'the list has the row ' + name);
      ed.press('Tab');
    },
  };
  return ed;
}

test('with the defaults the list opens at once while typing', dom, () => {
  const ed = mount('SELECT * FROM ');
  ed.caret(14);
  ed.type('ord');
  assert.ok(ed.opts().length >= 2);
  assert.equal(ed.hi(), 'order_items');
});

test('with on off only Ctrl+Space opens the list, and the open list follows the typing', dom, () => {
  const ed = mount('SELECT * FROM ', { on: false });
  ed.caret(14);
  ed.type('ord');
  assert.equal(ed.opts().length, 0, 'typing opens no list');
  ed.press(' ', { ctrlKey: true, code: 'Space' });
  assert.ok(ed.opts().length >= 2, 'Ctrl+Space opens it');
  ed.type('e');
  assert.ok(ed.opts().length >= 1, 'the open list stays open and filters');
  assert.equal(ed.hi(), 'order_items');
});

test('with a delay of 200 ms the list opens after the wait', dom, async () => {
  const ed = mount('SELECT * FROM ', { delay: 200 });
  ed.caret(14);
  ed.type('ord');
  assert.equal(ed.opts().length, 0, 'not yet');
  await ed.wait(260);
  assert.ok(ed.opts().length >= 2, 'the list is open after the wait');
});

test('Ctrl+Space does not wait for the delay', dom, () => {
  const ed = mount('SELECT * FROM ', { delay: 500 });
  ed.caret(14);
  ed.type('ord');
  ed.press(' ', { ctrlKey: true, code: 'Space' });
  assert.ok(ed.opts().length >= 2);
});

test('a commit character picks the highlighted row and types itself', dom, () => {
  const ed = mount('SELECT * FROM ', { commitChars: '.,' });
  ed.caret(14);
  ed.type('ord');
  assert.equal(ed.press(',').defaultPrevented, true);
  assert.equal(ed.drv.text, 'SELECT * FROM order_items oi,');
});

test('a dot after a picked table adds no alias', dom, () => {
  const ed = mount('SELECT * FROM ', { commitChars: '.' });
  ed.caret(14);
  ed.type('ord');
  ed.press('.');
  assert.equal(ed.drv.text, 'SELECT * FROM order_items.');
});

test('space picks only with commitSpace on', dom, () => {
  const off = mount('SELECT * FROM ');
  off.caret(14);
  off.type('ord');
  off.press(' ');
  assert.equal(off.drv.text, 'SELECT * FROM ord', 'by default a space picks nothing');
  const on = mount('SELECT * FROM ', { commitSpace: true });
  on.caret(14);
  on.type('ord');
  on.press(' ');
  assert.equal(on.drv.text, 'SELECT * FROM order_items oi ');
});

test('Ctrl down makes the open list see-through, and Ctrl up ends it', dom, () => {
  const ed = mount('SELECT * FROM ');
  ed.caret(14);
  ed.type('ord');
  assert.equal(ed.list().classList.contains('is-peek'), false);
  ed.press('Control', { ctrlKey: true });
  assert.equal(ed.list().classList.contains('is-peek'), true);
  ed.press('Control', {}, 'keyup');
  assert.equal(ed.list().classList.contains('is-peek'), false);
});

test('Ctrl+PageDown still works after Ctrl down, and it ends the see-through state', dom, () => {
  const ed = mount('SELECT * FROM ');
  ed.caret(14);
  ed.type('ord');
  ed.press('Control', { ctrlKey: true });
  ed.press('PageDown', { ctrlKey: true });
  assert.equal(ed.list().classList.contains('is-peek'), false);
  assert.equal(ed.hi(), 'orders', 'the last row');
  ed.press('Control', { ctrlKey: true });
  ed.press(' ', { ctrlKey: true, code: 'Space' });
  assert.equal(ed.list().classList.contains('is-peek'), false, 'Ctrl+Space ends it too');
});

const TABS = { tables: ['tab0', 'tab1', 'tab2'], columns: [], dbs: [] };

test('by default ArrowUp on the first row goes to the last row', dom, () => {
  const ed = mount('SELECT * FROM ', null, TABS);
  ed.caret(14);
  ed.type('t');
  assert.equal(ed.hi(), 'tab0');
  ed.press('ArrowUp');
  assert.equal(ed.hi(), 'tab2');
  ed.press('ArrowDown');
  assert.equal(ed.hi(), 'tab0');
});

test('with cycle off the arrows stop at the ends', dom, () => {
  const ed = mount('SELECT * FROM ', { cycle: false }, TABS);
  ed.caret(14);
  ed.type('t');
  ed.press('ArrowUp');
  assert.equal(ed.hi(), 'tab0');
  for (let i = 0; i < 4; i++) ed.press('ArrowDown');
  assert.equal(ed.hi(), 'tab2');
});

for (const [typed, want] of [['sel', 'select'], ['Sel', 'Select'], ['SEL', 'SELECT']]) {
  test('kwCase asTyped: ' + typed + ' gives ' + want, dom, () => {
    const ed = mount('', { kwCase: 'asTyped' });
    ed.caret(0);
    ed.type(typed);
    ed.pick('SELECT');
    assert.equal(ed.drv.text, want);
  });
}

test('kwCase asTyped does not change a table name, and the default writes capitals', dom, () => {
  const ed = mount('SELECT * FROM ', { kwCase: 'asTyped' });
  ed.caret(14);
  ed.type('ORD');
  ed.pick('orders');
  assert.equal(ed.drv.text, 'SELECT * FROM orders o');
  const def = mount('');
  def.caret(0);
  def.type('sel');
  def.pick('SELECT');
  assert.equal(def.drv.text, 'SELECT');
});

// ---------- the Format options popup ----------

function mountOptions(store) {
  const d = new JSDOM('<!doctype html><div id="root"></div>', { pretendToBeVisual: true, url: 'https://localhost/' });
  for (const k of ['window', 'document', 'navigator', 'HTMLElement', 'Element', 'Node', 'Event', 'localStorage']) {
    Object.defineProperty(globalThis, k, { value: d.window[k], configurable: true, writable: true });
  }
  if (store) d.window.localStorage.setItem('qh.ac.opts.v1', JSON.stringify(store));
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  const React = require_('react');
  const ReactDOM = require_('react-dom/client');
  globalThis.React = React;
  const win = d.window;
  win.React = React;
  win.ReactDOM = require_('react-dom');
  loadInto(win, 'qh-data.jsx', 'qh-sqlformat.jsx', 'qh-editor.jsx');
  const root = ReactDOM.createRoot(win.document.getElementById('root'));
  React.act(() => root.render(React.createElement(win.FormatOptions, { engineId: 'postgres', onFormat: () => {} })));
  const rows = () => [...win.document.querySelectorAll('.qh-acopt')];
  return {
    win,
    stored() { return JSON.parse(win.localStorage.getItem('qh.ac.opts.v1') || 'null'); },
    row(re) { return rows().find(x => re.test(x.textContent)); },
    click(el) { React.act(() => el.click()); },
    choose(sel, value) { React.act(() => { sel.value = value; sel.dispatchEvent(new win.Event('change', { bubbles: true })); }); },
    write(input, value) {
      const set = Object.getOwnPropertyDescriptor(win.HTMLInputElement.prototype, 'value').set;
      React.act(() => { set.call(input, value); input.dispatchEvent(new win.Event('input', { bubbles: true })); });
    },
  };
}

test('the popup has a Typing list group with the defaults', dom, () => {
  const ui = mountOptions();
  assert.ok([...ui.win.document.querySelectorAll('.qh-fmt-sub')].some(x => x.textContent === 'Typing list'));
  assert.equal(ui.row(/^Open the list while you type$/).querySelector('input').checked, true);
  assert.equal(ui.row(/^Open delay/).querySelector('select').value, '0');
  assert.equal(ui.row(/^Pick characters/).querySelector('input').value, '');
  assert.equal(ui.row(/^Space picks/).querySelector('input').checked, false);
  assert.equal(ui.row(/^Arrow keys go round/).querySelector('input').checked, true);
  assert.equal(ui.row(/^Keyword case/).querySelector('select').value, 'upper');
});

test('a change in the popup is stored at once', dom, () => {
  const ui = mountOptions();
  ui.click(ui.row(/^Space picks/).querySelector('input'));
  assert.equal(ui.stored().commitSpace, true);
  ui.choose(ui.row(/^Open delay/).querySelector('select'), '200');
  assert.equal(ui.stored().delay, 200);
  ui.choose(ui.row(/^Keyword case/).querySelector('select'), 'asTyped');
  assert.equal(ui.stored().kwCase, 'asTyped');
  ui.write(ui.row(/^Pick characters/).querySelector('input'), '.,a');
  assert.equal(ui.stored().commitChars, '.,');
  ui.click(ui.row(/^Arrow keys go round/).querySelector('input'));
  assert.equal(ui.stored().cycle, false);
  ui.click(ui.row(/^Open the list while you type$/).querySelector('input'));
  assert.equal(ui.stored().on, false);
  assert.equal(ui.row(/^Open delay/).querySelector('select').disabled, true, 'no delay without the list');
});

// ---------- the wiring ----------

test('both editor engines use the options, and the CSS has the see-through rule', () => {
  const src = web('qh-editor.jsx');
  const count = (s) => src.split(s).length - 1;
  assert.equal(count('const typeAC = (ta) => {'), 2);
  // The list keys and the insert live once (qhAcKey, qhAcKeyStart,
  // qhAcInsert). Both engines call them.
  assert.equal(count('qhAcMove(a.items, a.idx, 1, cyc)'), 1);
  assert.equal(count('if (qhAcKey(acEnv(), e)) return;'), 2);
  assert.equal(count("(peek ? ' is-peek' : '')"), 2);
  assert.equal(count('qhAcInsert(env, it, false, null, e.key)'), 1);
  assert.equal(count('if (qhAcKeyStart(acEnv(), e)) return;'), 2);
  assert.equal(count("qhAcOptsLoad().kwCase === 'asTyped'"), 1);
  assert.equal(count('const accept = (item, line, rng, tail) => qhAcInsert(acEnv(), item, line, rng, tail);'), 2);
  assert.match(web('QueryHub.html'), /\.qh-ac-ed\.is-peek \{ opacity: \.25; \}/);
});

// ---------- the selected row and the weak selection (Devart, 2026-12-20) ----------

test('the best match is highlighted where its kind puts it', dom, () => {
  const ed = mount('SELECT * FROM ', null, { tables: ['a_orders', 'orders'], columns: [], dbs: [] });
  ed.caret(14);
  ed.type('orders');
  const names = ed.opts().map(o => o.querySelector('.qh-ac-ed-name').textContent);
  assert.deepEqual(names, ['a_orders', 'orders'], 'the list keeps the order of the place');
  assert.equal(ed.hi(), 'orders', 'the exact match is selected');
});

test('a commit character does not pick a weak row until an arrow key', dom, () => {
  const S = { tables: ['reorder_log'], columns: [], dbs: [] };
  const ed = mount('SELECT * FROM ', { commitChars: ',' }, S);
  ed.caret(14);
  ed.type('order');
  assert.equal(ed.hi(), 'reorder_log', 'Enter and Tab still pick it');
  ed.press(',');
  assert.equal(ed.drv.text.startsWith('SELECT * FROM reorder_log'), false, 'the comma does not pick it');
  const ed2 = mount('SELECT * FROM ', { commitChars: ',' }, S);
  ed2.caret(14);
  ed2.type('order');
  ed2.press('ArrowDown');
  ed2.press(',');
  assert.match(ed2.drv.text, /^SELECT \* FROM reorder_log/, 'after an arrow key the comma picks it');
});

test('a typing error at the end keeps the list: Tab corrects it, Enter keeps it', dom, () => {
  const S = { tables: ['orders', 'users'], columns: [], dbs: [] };
  const ed = mount('SELECT * FROM ', null, S);
  ed.caret(14);
  ed.type('ordx');
  assert.equal(ed.opts().length, 1, 'the rows of the longest start show');
  assert.ok(ed.win.document.querySelector('.qh-ac-ed-opt.is-frame'), 'the row is framed');
  ed.press('Enter');
  assert.match(ed.drv.text, /^SELECT \* FROM ordx/, 'Enter keeps the typed word');
  const ed2 = mount('SELECT * FROM ', null, S);
  ed2.caret(14);
  ed2.type('ordx');
  ed2.press('Tab');
  assert.match(ed2.drv.text, /^SELECT \* FROM orders/, 'Tab writes the row');
});

test('qhListKey: a partial list picks on Tab only, until an arrow key', () => {
  const ac = { items: [{ text: 'orders', label: 'orders', type: 'table' }], idx: 0, partial: 3 };
  assert.equal(W.qhListKey(ac, 'ordx', 'Tab', {}), 'pick');
  assert.equal(W.qhListKey(ac, 'ordx', 'Enter', {}), 'pass');
  assert.equal(W.qhListKey({ ...ac, moved: true }, 'ordx', 'Enter', {}), 'pick');
});
