// A `(` typed at once after a function pick (qhSwallowCallParen).
//
// A function pick goes in as `count(|)`. A person who types `(` by habit
// right after the pick got `count((|))`. That `(` now goes in no more. A
// second `(` opens a nested pair, as before. A pick that a typed `(`
// committed gets no such step: the next `(` is a nested pair.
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
  const docId = 'callparen-' + Math.random();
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

// The textarea puts the caret in place on the next frame.
const later = () => new Promise((r) => setTimeout(r, 40));

for (const key of ['Tab', 'Enter']) {
  test('a ( typed right after a ' + key + ' pick goes in no more', dom, async () => {
    const ed = mount('SELECT ');
    ed.caret(7);
    ed.type('count');
    ed.press(key);
    await later();
    assert.equal(ed.drv.text, 'SELECT count()');
    ed.press('(');
    await later();
    assert.equal(ed.drv.text, 'SELECT count()');
    assert.deepEqual(ed.drv.sel, [13, 13], 'the caret stays between the parentheses');
    ed.press('(');
    await later();
    assert.equal(ed.drv.text, 'SELECT count(())', 'a second ( opens a nested pair');
  });
}

test('after a pick that a typed ( committed, the next ( is a nested pair', dom, async () => {
  const ed = mount('SELECT ');
  ed.caret(7);
  ed.type('count');
  ed.press('(');
  await later();
  assert.equal(ed.drv.text, 'SELECT count()');
  ed.press('(');
  await later();
  assert.equal(ed.drv.text, 'SELECT count(())');
});

test('qhSwallowCallParen needs the text and the caret of the pick', () => {
  assert.equal(W.qhSwallowCallParen('x', 1, '('), false, 'no pick, no swallow');
});
