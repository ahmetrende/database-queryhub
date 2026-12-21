// The typing list stays quiet when you ask (wave 2, 2026-12-20). The rules
// come from SQL Complete:
//
//   1. No list opens in the middle of a word. Typing, a click or an arrow key
//      with a word character right after the caret opens nothing. Ctrl+Space
//      still opens the list there.
//   2. A pick in the middle of a word replaces the whole word.
//   3. The caret that leaves the word closes the list: a click elsewhere,
//      Left or Right out of the word, Home.
//   4. Escape closes the list and keeps it shut for the same word. A new word
//      opens it again. Ctrl+Space opens it at once.
//   5. Two spaces in a row close the open list. It stays shut until the next
//      word starts.
//
// Run with QH_EDITOR=cm6 and QH_EDITOR=textarea.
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

const SCH = { tables: ['orders', 'order_items', 'users'], columns: [], dbs: [],
  tableCols: { orders: ['id', 'total'], order_items: ['id', 'qty'], users: ['id', 'name'] } };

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
  const docId = 'wave2-' + Math.random();
  function Host() {
    const [v, setV] = React.useState(initial);
    return React.createElement(win.SqlEditor, { value: v, docId, fontSize: 13, schema, engineId: 'postgres', onChange: setV });
  }
  const root = ReactDOM.createRoot(win.document.getElementById('root'));
  React.act(() => root.render(React.createElement(Host)));
  const drv = editorDriver(win);
  const ed = {
    win, drv,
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
    // A space as a person types it: the key, then the text.
    space() { ed.press(' ', { code: 'Space' }); ed.type(' '); },
    press(key, mods = {}, type = 'keydown') { let ev; React.act(() => { ev = drv.key(key, mods, type); }); return ev; },
    ctrlSpace() { ed.press(' ', { ctrlKey: true, code: 'Space' }); },
    // The caret moves to `i` by a click.
    click(i) {
      React.act(() => {
        drv.setSel(i);
        drv.fire(new win.MouseEvent('click', { bubbles: true, cancelable: true }));
      });
    },
    // The caret moves to `i` by an arrow or Home or End key. The browser moves
    // the caret on key-down. The list reads it on key-up.
    move(key, i) {
      React.act(() => { drv.setSel(i); drv.key(key, {}, 'keyup'); });
    },
    opts() { return Array.from(win.document.querySelectorAll('.qh-ac-ed-opt')); },
    open() { return ed.opts().length > 0; },
    hi() { const o = win.document.querySelector('.qh-ac-ed-opt.is-hi .qh-ac-ed-name'); return o ? o.textContent : null; },
    pick(name) {
      for (let i = 0; i < 80 && ed.hi() !== name; i++) ed.press('ArrowDown');
      assert.equal(ed.hi(), name, 'the list has the row ' + name);
      ed.press('Tab');
    },
  };
  return ed;
}

// ---------- the pure helper ----------

test('qhAcWordEnd finds the end of the word after the caret', () => {
  assert.equal(W.qhAcWordEnd('SELECT * FROM users', 16), 19, 'us|ers');
  assert.equal(W.qhAcWordEnd('SELECT * FROM users', 19), 19, 'nothing after the caret');
  assert.equal(W.qhAcWordEnd('a $x_1 b', 3), 6, '$, _ and digits are word characters');
  assert.equal(W.qhAcWordEnd('ab.cd', 1), 2, 'a dot ends the word');
});

// ---------- rule 1: no list in the middle of a word ----------

test('typing in the middle of a word opens no list', dom, () => {
  const ed = mount('SELECT * FROM rs');
  ed.caret(14);
  ed.type('use');
  assert.equal(ed.drv.text, 'SELECT * FROM users');
  assert.equal(ed.open(), false);
});

test('typing at the end of a word still opens the list', dom, () => {
  const ed = mount('SELECT * FROM  WHERE x = 1');
  ed.caret(14);
  ed.type('ord');
  assert.equal(ed.open(), true, 'a space after the caret is no word character');
});

test('a click in the middle of a word opens no list', dom, () => {
  const ed = mount('SELECT * FROM users');
  ed.caret(0);
  ed.click(16);
  assert.equal(ed.open(), false);
});

test('an arrow key into the middle of a word opens no list', dom, () => {
  const ed = mount('SELECT * FROM users');
  ed.caret(0);
  ed.move('ArrowLeft', 18);
  assert.equal(ed.open(), false);
  ed.move('ArrowRight', 17);
  assert.equal(ed.open(), false);
});

test('Ctrl+Space opens the list in the middle of a word', dom, () => {
  const ed = mount('SELECT * FROM orers');
  ed.caret(16);
  ed.ctrlSpace();
  assert.equal(ed.open(), true);
});

// ---------- rule 2: a pick replaces the whole word ----------

test('a pick in the middle of a word replaces the whole word', dom, () => {
  const ed = mount('SELECT * FROM orders WHERE 1 = 1');
  ed.caret(16);
  ed.ctrlSpace();
  ed.pick('order_items');
  assert.equal(ed.drv.text, 'SELECT * FROM order_items oi WHERE 1 = 1');
});

test('Ctrl+Space with one match in the middle of a word writes the name once', dom, () => {
  const ed = mount('SELECT * FROM usrs');
  ed.caret(16);
  ed.ctrlSpace();
  assert.equal(ed.drv.text, 'SELECT * FROM users u');
});

test('a keyword in the middle of a word replaces the whole word', dom, () => {
  const ed = mount('SELECT * FROM orders WHxx');
  ed.caret(23);
  ed.ctrlSpace();
  assert.match(ed.drv.text, /^SELECT \* FROM orders WHERE\s*$/, 'WHERE is the one match');
});

// ---------- rule 3: the caret leaves the word ----------

test('a click outside the word closes the list', dom, () => {
  const ed = mount('SELECT * FROM ');
  ed.caret(14);
  ed.type('ord');
  assert.equal(ed.open(), true);
  ed.click(3);
  assert.equal(ed.open(), false, 'the caret is in SELECT now');
});

test('a click in the same word keeps the list', dom, () => {
  const ed = mount('SELECT * FROM ');
  ed.caret(14);
  ed.type('orde');
  ed.click(16);
  assert.equal(ed.open(), true);
});

test('Left inside the word keeps the list, Left out of the word closes it', dom, () => {
  const ed = mount('SELECT * FROM ');
  ed.caret(14);
  ed.type('ord');
  ed.move('ArrowLeft', 16);
  assert.equal(ed.open(), true, 'or|d is still the same word');
  ed.move('ArrowLeft', 15);
  ed.move('ArrowLeft', 14);
  assert.equal(ed.open(), false, '|ord is outside the word');
});

test('Right out of the word closes the list', dom, () => {
  const ed = mount('SELECT * FROM  WHERE');
  ed.caret(14);
  ed.type('ord');
  assert.equal(ed.open(), true);
  ed.move('ArrowRight', 18);
  assert.equal(ed.open(), false);
});

test('Home closes the list', dom, () => {
  const ed = mount('SELECT * FROM ');
  ed.caret(14);
  ed.type('ord');
  ed.move('Home', 0);
  assert.equal(ed.open(), false);
});

// ---------- rule 4: Escape keeps the list shut for the word ----------

test('after Escape more letters of the same word open no list', dom, () => {
  const ed = mount('SELECT * FROM ');
  ed.caret(14);
  ed.type('ord');
  assert.equal(ed.open(), true);
  ed.press('Escape');
  assert.equal(ed.open(), false);
  ed.type('er');
  assert.equal(ed.open(), false, 'the same word');
});

test('after Escape a new word opens the list again', dom, () => {
  const ed = mount('SELECT * FROM ');
  ed.caret(14);
  ed.type('ord');
  ed.press('Escape');
  ed.type('ers, us');
  assert.equal(ed.open(), true, 'us is a new word');
  assert.equal(ed.hi(), 'users');
});

test('after Escape a dot starts a new word', dom, () => {
  const ed = mount('SELECT * FROM orders o WHERE ');
  ed.caret(29);
  ed.type('o');
  ed.press('Escape');
  ed.type('.');
  assert.equal(ed.open(), true, 'the columns of o');
});

test('after Escape Ctrl+Space opens the list at once', dom, () => {
  const ed = mount('SELECT * FROM ');
  ed.caret(14);
  ed.type('ord');
  ed.press('Escape');
  ed.type('e');
  ed.ctrlSpace();
  assert.equal(ed.open(), true);
  ed.type('r');
  assert.equal(ed.open(), true, 'Ctrl+Space ends the quiet');
});

// ---------- rule 5: two spaces ----------

test('the first space keeps a column list, a second space closes it', dom, () => {
  const ed = mount('SELECT  FROM orders');
  ed.caret(7);
  ed.ctrlSpace();
  assert.equal(ed.open(), true, 'Ctrl+Space opens the column list');
  ed.space();
  assert.equal(ed.open(), true, 'the first space works as before');
  ed.space();
  assert.equal(ed.open(), false, 'the second space closes the list');
  ed.space();
  assert.equal(ed.open(), false, 'more spaces keep it shut');
  ed.type('i');
  assert.equal(ed.open(), true, 'a new word opens it again');
});

test('a space with commitSpace still picks the row', dom, () => {
  const ed = mount('SELECT * FROM ', { commitSpace: true });
  ed.caret(14);
  ed.type('ord');
  ed.press(' ', { code: 'Space' });
  assert.equal(ed.drv.text, 'SELECT * FROM order_items oi ');
});
