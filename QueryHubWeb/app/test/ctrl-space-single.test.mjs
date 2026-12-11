// Ctrl+Space with one match completes the word at once (Devart A6, gap plan
// PR-6, 2026-12-11).
//
//   * A typed word with exactly one match: Ctrl+Space inserts it, no list.
//   * Two or more matches, or nothing typed: the list opens as before.
//   * A word that already spells its only match changes nothing.
//   * Typing never completes on its own: only Ctrl+Space does.
// Both editor engines run the same handler.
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

test('qhSingleMatch takes the only row that is no header', () => {
  assert.equal(W.qhSingleMatch([{ header: true }, { text: 'a', type: 'column' }]).text, 'a');
  assert.equal(W.qhSingleMatch([{ text: 'a' }, { text: 'b' }]), null);
  assert.equal(W.qhSingleMatch([]), null);
  for (const type of ['expand', 'template', 'groupby']) {
    assert.equal(W.qhSingleMatch([{ text: 'x', type }]), null, type + ' keeps the list');
  }
});

const SCH = { tables: ['orders', 'order_items', 'warehouse'], columns: ['amount'], dbs: [],
              functions: [], functionKind: {} };

function mount(initial, engineId = 'postgres') {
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
  // The auto alias is a separate rule: switch it off to see the bare insert.
  win.localStorage.setItem('qh.alias.v1', JSON.stringify({ auto: false, rules: '' }));
  const ctl = {};
  function Host() {
    const [v, setV] = React.useState(initial);
    ctl.text = v;
    return React.createElement(win.SqlEditor, { value: v, docId: 'cs-' + Math.random(), fontSize: 13, schema: SCH, engineId, onChange: setV });
  }
  const root = ReactDOM.createRoot(win.document.getElementById('root'));
  React.act(() => root.render(React.createElement(Host)));
  const drv = editorDriver(win);
  return {
    win, drv, ctl,
    end() { React.act(() => { drv.caret(drv.text.length, drv.text.length); }); return this; },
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
    ctrlSpace() { this.press(' ', { ctrlKey: true, code: 'Space' }); },
    popup() { return win.document.querySelector('.qh-ac-ed'); },
  };
}

for (const eng of ['postgres', 'mssql']) {
  test('Ctrl+Space on a word with one match inserts it, no list (' + eng + ')', dom, () => {
    const ed = mount('SELECT * FROM wareh', eng).end();
    ed.ctrlSpace();
    assert.equal(ed.ctl.text, 'SELECT * FROM warehouse');
    assert.equal(ed.popup(), null);
  });
}

test('a keyword after a table: jo + Ctrl+Space gives JOIN', dom, () => {
  const ed = mount('SELECT * FROM orders o jo').end();
  ed.ctrlSpace();
  assert.equal(ed.ctl.text, 'SELECT * FROM orders o JOIN');
  assert.equal(ed.popup(), null);
});

test('two matches open the list as before', dom, () => {
  const ed = mount('SELECT * FROM ord').end();
  ed.ctrlSpace();
  assert.equal(ed.ctl.text, 'SELECT * FROM ord');
  assert.ok(ed.popup());
});

test('nothing typed opens the list as before', dom, () => {
  const ed = mount('SELECT * FROM ').end();
  ed.ctrlSpace();
  assert.ok(ed.popup());
});

test('a word that spells its only match changes nothing', dom, () => {
  const ed = mount('SELECT * FROM warehouse').end();
  ed.ctrlSpace();
  assert.equal(ed.ctl.text, 'SELECT * FROM warehouse');
  assert.equal(ed.popup(), null);
});

test('typing a word with one match only opens the list', dom, () => {
  const ed = mount('SELECT * FROM ').end();
  ed.type('wareh');
  assert.equal(ed.ctl.text, 'SELECT * FROM wareh');
  assert.ok(ed.popup());
});
