// More than one cursor and the rectangle selection in the CodeMirror 6 editor
// (2026-12-10, CodeMirror 6 plan PR-3). The textarea engine has one range
// only, so every test is cm6Only.
//   node --test test/editor-multi-cursor.test.mjs
//
// jsdom has no layout, so a pointer drag cannot make a rectangle. The
// rectangle test sets the selection that Alt+drag makes (one range per line)
// and checks what the editor does with it.
import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { editorDriver, cm6Only } from './_editor.mjs';
import { loadInto } from './_load.mjs';

const require_ = createRequire(import.meta.url);
let JSDOM;
try { ({ JSDOM } = require_('jsdom')); } catch { JSDOM = null; }
const dom = JSDOM ? {} : { skip: 'jsdom not installed' };
const opts = { ...dom, ...cm6Only };

const SCH = { tables: ['orders', 'users'], columns: [], dbs: [], tableCols: { orders: ['id', 'total'], users: ['id', 'name'] } };

/** Mount the editor in a parent that echoes every onChange, as the app does. */
function mount(initial, schema = SCH) {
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
  const ctl = { ran: [] };
  const docId = 'mc-' + Math.random();
  function Host() {
    const [v, setV] = React.useState(initial);
    ctl.text = v;
    return React.createElement(win.SqlEditor, {
      value: v, docId, fontSize: 13, schema, engineId: 'postgres', onChange: setV,
      onRun: () => {}, onRunSelection: (t) => ctl.ran.push(t),
    });
  }
  const root = ReactDOM.createRoot(win.document.getElementById('root'));
  React.act(() => root.render(React.createElement(Host)));
  const drv = editorDriver(win);
  const view = drv.view;
  const { EditorSelection } = win.__qhCM.state;
  return {
    win, drv, view, ctl, EditorSelection,
    act: React.act,
    caret(i, j = i) { React.act(() => { drv.caret(i, j); }); },
    /** Set ranges [[anchor, head], ...]; `main` is the index of the main range. */
    ranges(list, main = 0) {
      React.act(() => {
        drv.focus();
        view.dispatch({ selection: EditorSelection.create(list.map(([a, h]) => EditorSelection.range(a, h)), main) });
      });
    },
    heads() { return view.state.selection.ranges.map(r => r.head); },
    count() { return view.state.selection.ranges.length; },
    /** Typing at every range, as CodeMirror's input handling does it. */
    typeAll(s) {
      for (const ch of s) React.act(() => { view.dispatch(view.state.replaceSelection(ch), { userEvent: 'input.type' }); });
    },
    /** Typing at one caret, as the other editor tests type. */
    typeOne(s) {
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
    list() { return Array.from(win.document.querySelectorAll('.qh-ac-ed-opt')).map(o => o.textContent); },
  };
}

test('Ctrl+Alt+Down adds a cursor below; typing goes to every line; one Ctrl+Z takes all of it back', opts, () => {
  const before = 'ab\ncd\nef';
  const ed = mount(before);
  ed.caret(1);
  const ev = ed.press('ArrowDown', { ctrlKey: true, altKey: true });
  assert.ok(ev.defaultPrevented, 'the editor takes the key');
  ed.press('ArrowDown', { ctrlKey: true, altKey: true });
  assert.deepEqual(ed.heads(), [1, 4, 7], 'one cursor per line, at the same column');
  ed.typeAll('XY');
  assert.equal(ed.drv.text, 'aXYb\ncXYd\neXYf');
  assert.equal(ed.ctl.text, 'aXYb\ncXYd\neXYf', 'the parent has the text of every line');
  ed.press('z', { ctrlKey: true });
  assert.equal(ed.ctl.text, before, 'one undo step for the typing at all three cursors');
  assert.equal(ed.count(), 1, 'undo leaves one range');
  ed.press('z', { ctrlKey: true, shiftKey: true });
  assert.equal(ed.ctl.text, 'aXYb\ncXYd\neXYf', 'redo puts it back at all three lines');
});

test('Ctrl+Alt+Up adds a cursor above; a short line puts it at the line end', opts, () => {
  const ed = mount('a\nlong line');
  ed.caret(7);                                  // column 5 of line 2
  ed.press('ArrowUp', { ctrlKey: true, altKey: true });
  // CodeMirror keeps ranges sorted by position, so the new cursor is first.
  assert.deepEqual(ed.heads(), [1, 7], 'line 1 has one character: the cursor goes to its end');
  assert.equal(ed.view.state.selection.main.head, 1, 'the new cursor is the main range');
  const ev = ed.press('ArrowUp', { ctrlKey: true, altKey: true });
  assert.equal(ed.count(), 2, 'no line above line 1: nothing is added');
  assert.equal(ev.defaultPrevented, false, 'a key that did nothing stays with the browser');
});

test('Ctrl+D selects the word, then each next match; typing renames all; one undo', opts, () => {
  const before = 'select foo, foo from foo';
  const ed = mount(before);
  ed.caret(8);                                  // inside the first foo
  const ev = ed.press('d', { ctrlKey: true });
  assert.ok(ev.defaultPrevented, 'Ctrl+D does not reach the browser bookmark');
  assert.deepEqual(ed.drv.sel, [7, 10], 'the first press selects the word at the caret');
  ed.press('d', { ctrlKey: true });
  ed.press('d', { ctrlKey: true });
  assert.equal(ed.count(), 3);
  ed.typeAll('bar');
  assert.equal(ed.ctl.text, 'select bar, bar from bar');
  ed.press('z', { ctrlKey: true });
  assert.equal(ed.ctl.text, before);
});

test('rectangle selection (the ranges that Alt+drag makes): delete and type work on every line', opts, () => {
  const before = 'id1 a\nid2 b\nid3 c';
  const ed = mount(before);
  ed.ranges([[0, 3], [6, 9], [12, 15]]);
  assert.equal(ed.count(), 3, 'the editor keeps more than one range');
  ed.press('Backspace');
  assert.equal(ed.ctl.text, ' a\n b\n c', 'Backspace removes the text of each range');
  ed.typeAll('x');
  assert.equal(ed.ctl.text, 'x a\nx b\nx c');
  ed.press('z', { ctrlKey: true });
  assert.equal(ed.ctl.text, ' a\n b\n c', 'typing and deleting are separate steps, as with one caret');
  ed.press('z', { ctrlKey: true });
  assert.equal(ed.ctl.text, before);
});

test('Alt held shows the crosshair; a plain click makes no rectangle', opts, () => {
  const ed = mount('select 1');
  ed.caret(0);
  const style = () => ed.drv.el.getAttribute('style') || '';
  assert.doesNotMatch(style(), /crosshair/);
  ed.press('Alt', { altKey: true });
  assert.match(style(), /crosshair/, 'Alt down: the pointer is a crosshair');
  ed.act(() => { ed.drv.key('Alt', { altKey: false }, 'keyup'); });
  assert.doesNotMatch(style(), /crosshair/, 'Alt up: the normal pointer');
  const styles = ed.view.state.facet(ed.win.__qhCM.view.EditorView.mouseSelectionStyle);
  assert.ok(styles.length > 0, 'a mouse selection style is there (rectangularSelection)');
  const plain = { altKey: false, button: 0, clientX: 0, clientY: 0 };
  assert.ok(styles.every(f => f(ed.view, plain) == null), 'no Alt: the normal selection');
});

test('Escape goes back to the main range; with one selection it changes nothing', opts, () => {
  const ed = mount('ab\ncd\nef');
  ed.caret(1);
  ed.press('ArrowDown', { ctrlKey: true, altKey: true });
  assert.equal(ed.count(), 2);
  ed.press('Escape');
  assert.equal(ed.count(), 1);
  assert.deepEqual(ed.heads(), [4], 'the main range stays: the cursor that was added last');
  ed.caret(0, 2);
  ed.press('Escape');
  assert.deepEqual(ed.drv.sel, [0, 2], 'one selection stays, as in the textarea engine');
});

test('the suggestion list opens at one caret and stays shut with more than one range', opts, () => {
  const sql = 'SELECT 1 FROM \nSELECT 2 FROM ';
  const one = mount(sql);
  one.caret(14);
  one.typeOne('o');
  assert.ok(one.list().some(t => /orders/.test(t)), 'control: one caret opens the list');

  const many = mount(sql);
  many.ranges([[14, 14], [29, 29]]);
  many.typeAll('o');
  assert.equal(many.ctl.text, 'SELECT 1 FROM o\nSELECT 2 FROM o');
  assert.deepEqual(many.list(), [], 'typing at two cursors opens no list');
  many.press(' ', { ctrlKey: true, code: 'Space' });
  assert.deepEqual(many.list(), [], 'Ctrl+Space opens no list either');
  many.press('Escape');
  many.typeAll('r');
  assert.ok(many.list().some(t => /orders/.test(t)), 'back at one range, typing opens the list again');
});

test('F8 runs the main range; the selection report reads the main range', opts, () => {
  const ed = mount('select 1;\nselect 2;');
  ed.ranges([[0, 8], [10, 18]], 1);
  assert.deepEqual(ed.drv.sel, [10, 18], 'the facade gives the main range');
  ed.press('F8');
  assert.deepEqual(ed.ctl.ran, ['select 2'], 'only the main range runs, not both');
});

test('Tab with more than one range types two spaces at each of them', opts, () => {
  const ed = mount('a\nb');
  ed.ranges([[0, 0], [2, 2]]);
  const ev = ed.press('Tab');
  assert.ok(ev.defaultPrevented, 'the focus stays in the editor');
  assert.equal(ed.ctl.text, '  a\n  b');
});
