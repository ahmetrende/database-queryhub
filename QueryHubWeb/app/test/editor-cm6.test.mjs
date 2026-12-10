// The CodeMirror 6 engine of the SQL editor (2026-12-10, CodeMirror 6 plan PR-1).
//
// The 24 editor test files run on both engines (QH_EDITOR=textarea|cm6). These
// tests check what only the CodeMirror engine has: the echo guard, its own
// Enter and Backspace, and the drop. The colour test runs on both engines:
// qhTokens must give what the old qhHighlight gave.
//   QH_EDITOR=cm6 node --test test/editor-cm6.test.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { editorDriver, cm6Only } from './_editor.mjs';
import { bareWindow, loadInto } from './_load.mjs';

const require_ = createRequire(import.meta.url);
let JSDOM;
try { ({ JSDOM } = require_('jsdom')); } catch { JSDOM = null; }
const dom = JSDOM ? {} : { skip: 'jsdom not installed' };

// The old qhHighlight, before qhTokens (main af639398), kept here as the
// reference for the colour test.
function oldHighlight(W, code, engineId) {
  const re = /(--[^\n]*|\/\*[\s\S]*?\*\/)|('(?:[^']|'')*')|(\b\d+(?:\.\d+)?\b)|([A-Za-z_][A-Za-z0-9_]*)|([\s\S])/g;
  const esc = s => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  const paramEnd = new Map();
  W.qhFindParams(code, engineId || 'postgres').forEach(p => paramEnd.set(p.start, p.end));
  let out = '', m;
  while ((m = re.exec(code)) !== null) {
    if (m[5] != null && paramEnd.has(m.index)) {
      const end = paramEnd.get(m.index);
      out += `<span class="tk-param">${esc(code.slice(m.index, end))}</span>`;
      re.lastIndex = end;
      continue;
    }
    if (m[1] != null) out += `<span class="tk-com">${esc(m[1])}</span>`;
    else if (m[2] != null) out += m[2] === W.QH_REDACTED_LIT ? `<span class="tk-str tk-redact">${esc(m[2])}</span>` : `<span class="tk-str">${esc(m[2])}</span>`;
    else if (m[3] != null) out += `<span class="tk-num">${esc(m[3])}</span>`;
    else if (m[4] != null) {
      const w = m[4];
      if (W.QH_KEYWORDS.includes(w.toUpperCase())) out += `<span class="tk-kw">${esc(w)}</span>`;
      else if (code.slice(re.lastIndex).match(/^\s*\(/)) out += `<span class="tk-fn">${esc(w)}</span>`;
      else out += esc(w);
    } else out += esc(m[5]);
  }
  return out;
}

const CORPUS = [
  '', 'select 1', "SELECT a, count(*) FROM t WHERE b = 'x''y' -- note\n/* block\n */ AND c < 3.5",
  'select coalesce (a, 0), now() from t where id = :id and x = ${y} and z = {{w}}',
  "UPDATE users SET password = '***REDACTED***' WHERE id = 1", 'a<b && c>d & e',
  'declare @x int; exec sp_who2 @x', 'select\t"quoted name", [br] from [dbo].[t]',
];

test('qhTokens gives the same colours as the old qhHighlight', () => {
  const W = loadInto(bareWindow(), 'qh-data.jsx', 'qh-editor.jsx');
  for (const code of CORPUS) {
    for (const eng of [undefined, 'postgres', 'mssql']) {
      assert.equal(W.qhHighlight(code, eng), oldHighlight(W, code, eng), JSON.stringify(code) + ' on ' + eng);
    }
  }
});

/** Mount the editor under a parent that the test controls. */
function mount(text) {
  const jd = new JSDOM('<!doctype html><div id="root"></div>', { pretendToBeVisual: true, url: 'https://localhost/' });
  for (const k of ['window', 'document', 'navigator', 'HTMLElement', 'Element', 'Node', 'Event', 'KeyboardEvent',
                   'InputEvent', 'getComputedStyle', 'requestAnimationFrame', 'cancelAnimationFrame', 'localStorage']) {
    Object.defineProperty(globalThis, k, { value: jd.window[k], configurable: true, writable: true });
  }
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  const React = require_('react');
  const ReactDOM = require_('react-dom/client');
  globalThis.React = React;
  const win = jd.window;
  win.React = React;
  win.ReactDOM = require_('react-dom');
  loadInto(win, 'qh-data.jsx', 'qh-editor.jsx');
  const sent = [];
  const root = ReactDOM.createRoot(win.document.getElementById('root'));
  const render = (value) => React.act(() => root.render(React.createElement(win.SqlEditor, {
    value, docId: 't1', fontSize: 13, schema: null, engineId: 'postgres', onChange: (v) => sent.push(v),
  })));
  render(text);
  const drv = editorDriver(win);
  return { win, drv, sent, render, act: React.act };
}

test('CodeMirror: an older own text never replaces the document', { ...dom, ...cm6Only }, () => {
  const ed = mount('a');
  ed.drv.caret(1);
  ed.act(() => ed.drv.input('ab', 2, 'insertText', 'b'));
  ed.act(() => ed.drv.input('abc', 3, 'insertText', 'c'));
  assert.deepEqual(ed.sent, ['ab', 'abc']);
  ed.render('ab');                                   // a late echo of the first keystroke
  assert.equal(ed.drv.text, 'abc', 'the late echo must not delete the newest keystroke');
  ed.render('abc');
  assert.equal(ed.drv.text, 'abc');
  ed.render('select 2');                             // text from outside: a tab switch
  assert.equal(ed.drv.text, 'select 2');
  assert.deepEqual(ed.drv.sel, [8, 8], 'the caret goes to the end, as in a textarea');
});

test('CodeMirror: Enter adds no indent, and Backspace takes one blank', { ...dom, ...cm6Only }, () => {
  const ed = mount('    select 1');
  ed.drv.caret(12);
  ed.act(() => { ed.drv.key('Enter'); });
  assert.equal(ed.drv.text, '    select 1\n', 'Enter copies no indent');
  assert.deepEqual(ed.drv.sel, [13, 13]);
  ed.drv.caret(3);
  ed.act(() => { ed.drv.key('Backspace'); });
  assert.equal(ed.drv.text, '   select 1\n', 'Backspace takes one blank, not an indent unit');
});

test('CodeMirror: a drop goes to the caret, not to the pointer', { ...dom, ...cm6Only }, () => {
  const ed = mount('select  from t');
  ed.drv.caret(7);
  const ev = new ed.win.Event('drop', { bubbles: true, cancelable: true });
  Object.defineProperty(ev, 'dataTransfer', { value: { getData: () => 'id', types: ['text/plain'] } });
  Object.defineProperty(ev, 'clientX', { value: 0 });
  Object.defineProperty(ev, 'clientY', { value: 0 });
  ed.act(() => { ed.drv.fire(ev); });
  assert.ok(ev.defaultPrevented, 'the classic drop handler ran before CodeMirror\'s own');
  assert.equal(ed.drv.text, 'select id from t');
  assert.deepEqual(ed.drv.sel, [9, 9]);
});

test('CodeMirror: the editor is a field for the global key checks', { ...dom, ...cm6Only }, () => {
  const ed = mount('select 1');
  assert.equal(ed.drv.el.tagName, 'DIV');
  assert.equal(ed.drv.el.getAttribute('contenteditable'), 'true',
    'qh-modal.jsx and qh-panels.jsx test isContentEditable, so the content must be contenteditable');
  assert.ok(ed.win.document.querySelector('.qh-editor.is-cm'), 'the CodeMirror rules are scoped under .is-cm');
});
