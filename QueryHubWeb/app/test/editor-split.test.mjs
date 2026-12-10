// The split editor (2026-12-10, CodeMirror 6 plan PR-4): two panes on one
// document. The textarea engine has no split, so the pane tests are cm6Only.
//   node --test test/editor-split.test.mjs
//
// Each pane gets its own driver (editorDriver with the pane's host as the
// container). jsdom has no layout: the divider drag and the pane sizes need a
// real browser.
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

const SCH = { tables: ['orders'], columns: [], dbs: [], tableCols: { orders: ['id', 'total'] } };

function setup(engine) {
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
  loadInto(win, 'qh-data.jsx', 'qh-modal.jsx', 'qh-editor.jsx');
  // After loadInto: cm6Prep writes qh.editor.v1 = cm6 on a cm6 run.
  if (engine) win.localStorage.setItem('qh.editor.v1', engine);
  return { win, React, ReactDOM };
}

/** Mount the editor in a parent that echoes every onChange, as the app does.
 *  `ctl.setSplit('v' | 'h' | null)` opens or closes the split. */
function mount(initial, split = 'v', engine = null) {
  const { win, React, ReactDOM } = setup(engine);
  const ctl = { ran: [], getter: { current: null } };
  const docId = 'split-' + Math.random();
  function Host() {
    const [v, setV] = React.useState(initial);
    const [sp, setSp] = React.useState(split);
    ctl.text = v;
    ctl.setSplit = setSp;
    return React.createElement(win.SqlEditor, {
      value: v, docId, fontSize: 13, schema: SCH, engineId: 'postgres', onChange: setV,
      onRun: () => {}, onRunSelection: (t) => ctl.ran.push(t), selectionGetter: ctl.getter, split: sp,
    });
  }
  const root = ReactDOM.createRoot(win.document.getElementById('root'));
  React.act(() => root.render(React.createElement(Host)));
  const act = React.act;
  const ed = {
    win, ctl, act,
    /** One driver per pane, the primary first. */
    panes() { return Array.from(win.document.querySelectorAll('.qh-cm-host')).map(h => editorDriver(win, h)); },
    editors() { return win.document.querySelectorAll('.cm-editor').length; },
    split(v) { act(() => { ctl.setSplit(v); }); },
    caret(drv, i, j = i) { act(() => { drv.caret(i, j); }); },
    focus(drv) { act(() => { drv.focus(); }); },
    /** Typing at the caret of pane `drv`, as the other editor tests type. */
    type(drv, s) {
      for (const ch of s) {
        const [a, b] = drv.sel, v = drv.text;
        act(() => {
          drv.beforeInput('insertText', ch);
          drv.input(v.slice(0, a) + ch + v.slice(b), a + 1, 'insertText', ch);
        });
      }
    },
    press(drv, key, mods = {}) {
      let ev;
      act(() => { ev = drv.key(key, mods); });
      return ev;
    },
  };
  return ed;
}

test('the split shows two panes on the same text; closing it leaves one pane with the edited text', opts, () => {
  const ed = mount('select 1', null);
  assert.equal(ed.editors(), 1, 'no split: one pane');
  assert.equal(ed.win.document.querySelector('.qh-split-bar'), null);
  ed.split('v');
  assert.equal(ed.editors(), 2, 'the split opens a second pane');
  assert.ok(ed.win.document.querySelector('.qh-code-wrap.is-split-v'), 'side by side by default');
  assert.ok(ed.win.document.querySelector('.qh-split-bar[role="separator"]'), 'a divider between the panes');
  const [main, second] = ed.panes();
  ed.focus(main);   // the driver marks the node focusable for jsdom
  assert.equal(second.text, 'select 1', 'the second pane starts with the text');
  ed.caret(second, 8);
  ed.type(second, '0');
  ed.split(null);
  assert.equal(ed.editors(), 1, 'closing leaves one pane');
  const [only] = ed.panes();
  assert.equal(only.text, 'select 10', 'the pane that stays has the edit of the closed pane');
  assert.equal(ed.ctl.text, 'select 10', 'the parent has it too');
  assert.ok(only.focused, 'the focus goes to the pane that stays');
  ed.split('h');
  assert.ok(ed.win.document.querySelector('.qh-code-wrap.is-split-h'), 'top and bottom on request');
});

test('typing in either pane updates both panes and the parent', opts, () => {
  const ed = mount('select 1');
  const [main, second] = ed.panes();
  ed.caret(main, 0);
  ed.type(main, 'X');
  assert.equal(second.text, 'Xselect 1', 'an edit in the primary reaches the second pane');
  ed.caret(second, 9);
  ed.type(second, 'Y');
  assert.equal(main.text, 'Xselect 1Y', 'an edit in the second pane reaches the primary');
  assert.equal(ed.ctl.text, 'Xselect 1Y', 'the parent has both edits');
});

test('one undo history: Ctrl+Z in one pane undoes an edit made in the other pane', opts, () => {
  const ed = mount('select 1');
  const [main, second] = ed.panes();
  ed.caret(main, 8);
  ed.type(main, 'x');
  ed.caret(second, 0);
  ed.type(second, 'y');
  assert.equal(ed.ctl.text, 'yselect 1x');
  ed.press(main, 'z', { ctrlKey: true });
  assert.equal(ed.ctl.text, 'select 1x', 'Ctrl+Z in the primary undoes the second pane\'s edit');
  assert.equal(second.text, 'select 1x', 'the second pane shows the undo');
  ed.press(second, 'z', { ctrlKey: true });
  assert.equal(ed.ctl.text, 'select 1', 'Ctrl+Z in the second pane undoes the primary\'s edit');
  assert.equal(main.text, 'select 1');
  ed.press(main, 'z', { ctrlKey: true, shiftKey: true });
  assert.equal(ed.ctl.text, 'select 1x', 'redo runs on the same history');
});

test('each pane keeps its own selection; the reader reads the focused pane', opts, () => {
  const ed = mount('abcdefghij');
  const [main, second] = ed.panes();
  ed.caret(main, 2);
  ed.caret(second, 5, 7);
  assert.deepEqual(main.sel, [2, 2], 'the primary keeps its caret');
  assert.deepEqual(second.sel, [5, 7], 'the second pane keeps its selection');
  assert.equal(ed.ctl.getter.current(), 'fg', 'the reader gives the focused pane\'s selection');
  ed.focus(main);
  assert.equal(ed.ctl.getter.current(), '', 'after a focus in the primary, its empty selection');
  ed.type(main, 'X');
  assert.deepEqual(second.sel, [6, 8], 'an edit before it moves the other pane\'s selection with the text');
  ed.focus(second);
  assert.equal(ed.ctl.getter.current(), 'fg', 'the same words after the edit');
});

test('F8 runs the statement at the caret of the pane that has the focus', opts, () => {
  const sql = 'select 1;\nselect 2;';
  const ed = mount(sql);
  const [main, second] = ed.panes();
  ed.caret(main, 3);
  ed.caret(second, 13);
  ed.press(second, 'F8');
  const a = ed.ctl.ran[ed.ctl.ran.length - 1] || '';
  assert.ok(a.includes('select 2') && !a.includes('select 1'), 'F8 in the second pane runs its statement: ' + a);
  ed.focus(main);
  ed.press(main, 'F8');
  const b = ed.ctl.ran[ed.ctl.ran.length - 1] || '';
  assert.ok(b.includes('select 1') && !b.includes('select 2'), 'F8 in the primary runs its statement: ' + b);
});

test('textarea engine: no second pane, and the tab bar has no split button without onToggleSplit', dom, () => {
  const ed = mount('select 1', 'v', 'textarea');
  const doc = ed.win.document;
  assert.ok(doc.querySelector('textarea'), 'the textarea engine is in use');
  assert.equal(doc.querySelector('.cm-editor'), null);
  assert.equal(doc.querySelector('.qh-split-bar'), null, 'the split prop does nothing on the textarea engine');
  assert.equal(ed.win.qhEditorEngine(), 'textarea', 'the app reads the same pick and passes no onToggleSplit');

  // The tab bar: the button shows only when the app passes onToggleSplit.
  const React = globalThis.React;
  const host = doc.createElement('div');
  doc.body.appendChild(host);
  const root = require_('react-dom/client').createRoot(host);
  const noop = () => {};
  const base = { tabs: [{ id: 'a', name: 'Query 1', sql: '' }], activeId: 'a', onSelect: noop, onClose: noop, onNew: noop,
    wrap: false, onToggleWrap: noop, onCloseOthers: noop, onCloseRight: noop, onCloseAll: noop, onDuplicate: noop,
    onRename: noop, onCopySql: noop, onDownloadSql: noop, onReorder: noop };
  React.act(() => root.render(React.createElement(ed.win.EditorTabs, { ...base, onToggleSplit: null })));
  assert.equal(host.querySelector('.qh-splitt'), null, 'no onToggleSplit: no button');
  React.act(() => root.render(React.createElement(ed.win.EditorTabs, { ...base, onToggleSplit: noop, split: false, splitDir: 'v', onSplitDir: noop })));
  const btn = host.querySelector('.qh-splitt');
  assert.ok(btn, 'with onToggleSplit: the button shows');
  assert.ok(/Split editor/.test(btn.getAttribute('data-kbd')), 'the hover text names it');
  assert.ok(/\\/.test(btn.getAttribute('data-kbd')), 'the hover text has the key');
});
