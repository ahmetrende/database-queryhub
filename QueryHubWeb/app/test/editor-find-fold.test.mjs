// Find and replace, folding and bookmarks in the CodeMirror 6 editor
// (2026-12-10, CodeMirror 6 plan PR-2). The textarea engine has none of them,
// so the editor tests are cm6Only. The fold ranges are pure functions and run
// on both engines.
//   node --test test/editor-find-fold.test.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { editorDriver, cm6Only } from './_editor.mjs';
import { bareWindow, loadInto } from './_load.mjs';

const require_ = createRequire(import.meta.url);
let JSDOM;
try { ({ JSDOM } = require_('jsdom')); } catch { JSDOM = null; }
const dom = JSDOM ? {} : { skip: 'jsdom not installed' };

const SQL = 'SELECT a,\n  CASE\n    WHEN x THEN 1\n  END AS c\nFROM t\nWHERE id IN (\n  1, 2\n);\n/* note\n   more */\nSELECT 2;';
const at = (s, from = 0) => { const i = SQL.indexOf(s, from); assert.ok(i >= 0, s); return i; };
const lineStart = s => SQL.lastIndexOf('\n', at(s) - 1) + 1;
const byFrom = (a, b) => a.from - b.from || a.to - b.to;

test('fold ranges: brackets, CASE/END, block comments and statements, from the classic scanners', () => {
  const W = loadInto(bareWindow(), 'qh-data.jsx', 'qh-editor.jsx');
  const got = W.qhFoldRanges(SQL, 'postgres').map(r => ({ from: r.from, to: r.to, kind: r.kind })).sort(byFrom);
  const want = [
    { from: at('\n'), to: at(')') + 1, kind: 'statement' },          // statement 1: its first line stays in view
    { from: at('CASE') + 4, to: at('END'), kind: 'block' },           // CASE ... END
    { from: at('(') + 1, to: at(')'), kind: 'paren' },                 // ( ... )
    { from: at('/*') + 2, to: at('*/'), kind: 'comment' },             // /* ... */
  ].sort(byFrom);
  assert.deepEqual(got, want, 'SELECT 2; is one line, so it has no fold');
  // The statement fold ends where F8 and Shift+F8 end: the last `;` stays out.
  const st = W.qhStatementRanges(SQL, 'postgres')[0];
  assert.equal(want[0].to, st.end);
});

test('fold line map: the range that ends last wins on its line', () => {
  const W = loadInto(bareWindow(), 'qh-data.jsx', 'qh-editor.jsx');
  const m = W.qhFoldLineMap(SQL, 'postgres');
  assert.equal(m.get(0).kind, 'statement');
  assert.equal(m.get(lineStart('  CASE')).kind, 'block');
  assert.equal(m.get(lineStart('WHERE')).kind, 'paren');
  assert.equal(m.get(lineStart('/* note')).kind, 'comment');
  assert.equal(m.has(lineStart('FROM t')), false, 'a line where nothing opens has no fold');
  // SQL Server BEGIN ... END: the block ends after the statement inside it.
  const ms = 'BEGIN\n  SELECT 1;\nEND';
  const r = W.qhFoldLineMap(ms, 'mssql').get(0);
  assert.deepEqual({ from: r.from, to: r.to, kind: r.kind }, { from: 5, to: ms.indexOf('END'), kind: 'block' });
  // A transaction BEGIN is no block.
  assert.equal(W.qhFoldRanges('BEGIN;\nSELECT 1;\nCOMMIT;', 'postgres').some(x => x.kind === 'block'), false);
});

/** Mount the editor in a parent with two tabs, tA and tB. The parent keeps
 *  each tab's text and echoes every onChange, as the app does. */
function mountTabs(texts, engineId = 'postgres') {
  const jd = new JSDOM('<!doctype html><div id="root"></div><button id="outside">grid</button>',
    { pretendToBeVisual: true, url: 'https://localhost/' });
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
  const ran = [];
  let api = null;
  function Harness() {
    const [tab, setTab] = React.useState('tA');
    const [map, setMap] = React.useState(texts);
    api = { setTab };
    return React.createElement(win.SqlEditor, {
      value: map[tab], docId: tab, fontSize: 13, schema: null, engineId,
      onChange: (v) => setMap(m => ({ ...m, [tab]: v })),
      onRun: () => {}, onRunSelection: (t) => ran.push(t),
    });
  }
  const root = ReactDOM.createRoot(win.document.getElementById('root'));
  React.act(() => root.render(React.createElement(Harness)));
  const drv = editorDriver(win);
  const cm = win.__qhCM;
  return {
    win, drv, ran, cm, view: drv.view, kit: win.qhCmKit(), act: React.act,
    switchTo: (id) => React.act(() => api.setTab(id)),
    key: (k, mods) => { let ev; React.act(() => { ev = drv.key(k, mods); }); return ev; },
    panel: () => win.document.querySelector('.cm-search'),
  };
}

test('find: Ctrl+F opens the panel in the editor, F3 and Shift+F3 step through the matches', { ...dom, ...cm6Only }, () => {
  const ed = mountTabs({ tA: 'select a, ab, a from t', tB: '' });
  ed.drv.caret(0);
  assert.equal(ed.panel(), null);
  const ev = ed.key('f', { ctrlKey: true });
  assert.ok(ev.defaultPrevented, 'the editor takes Ctrl+F, so the browser find does not open');
  assert.ok(ed.panel(), 'the find panel opens');
  assert.ok(ed.panel().querySelector('[name=replace]'), 'the panel has the replace field');
  const { SearchQuery, setSearchQuery } = ed.cm.search;
  ed.act(() => ed.view.dispatch({ effects: setSearchQuery.of(new SearchQuery({ search: 'a', wholeWord: true })) }));
  ed.drv.setSel(0);
  ed.key('F3');
  assert.deepEqual(ed.drv.sel, [7, 8], 'F3: the first whole-word match, not the a of ab');
  ed.key('F3');
  assert.deepEqual(ed.drv.sel, [14, 15]);
  ed.key('F3', { shiftKey: true });
  assert.deepEqual(ed.drv.sel, [7, 8], 'Shift+F3 goes back');
  ed.key('Escape');
  assert.equal(ed.panel(), null, 'Escape closes the panel');
});

test('find: Ctrl+F outside the editor stays with the browser (the results grid keeps its own find)', { ...dom, ...cm6Only }, () => {
  const ed = mountTabs({ tA: 'select 1', tB: '' });
  const btn = ed.win.document.getElementById('outside');
  const ev = new ed.win.KeyboardEvent('keydown', { key: 'f', ctrlKey: true, bubbles: true, cancelable: true });
  ed.act(() => { btn.dispatchEvent(ev); });
  assert.equal(ev.defaultPrevented, false, 'no page-wide handler takes Ctrl+F');
  assert.equal(ed.panel(), null, 'the editor panel does not open');
});

test('replace all: regex with a group, one undo step in the classic history', { ...dom, ...cm6Only }, () => {
  const before = 'select id1, id22, x from t';
  const ed = mountTabs({ tA: before, tB: '' });
  ed.drv.caret(0);
  ed.key('f', { ctrlKey: true });
  const { SearchQuery, setSearchQuery, replaceAll } = ed.cm.search;
  ed.act(() => ed.view.dispatch({ effects: setSearchQuery.of(new SearchQuery({ search: 'id(\\d+)', regexp: true, replace: 'c$1' })) }));
  ed.act(() => { assert.equal(replaceAll(ed.view), true); });
  const after = 'select c1, c22, x from t';
  assert.equal(ed.drv.text, after);
  ed.drv.focus();
  ed.key('z', { ctrlKey: true });
  assert.equal(ed.drv.text, before, 'one Ctrl+Z undoes every replacement');
  ed.key('z', { ctrlKey: true });
  assert.equal(ed.drv.text, before, 'the replace was the only step');
  ed.key('z', { ctrlKey: true, shiftKey: true });
  assert.equal(ed.drv.text, after, 'redo puts back every replacement at once');
});

test('folding: the gutter folds a statement, and F8 / Shift+F8 still run all of it', { ...dom, ...cm6Only }, () => {
  const ed = mountTabs({ tA: SQL, tB: '' });
  const lang = ed.cm.language;
  assert.ok(ed.win.document.querySelector('.cm-foldGutter'), 'the fold gutter is there');
  const range = lang.foldable(ed.view.state, 0, at('\n'));
  assert.deepEqual(range, { from: at('\n'), to: at(')') + 1 }, 'the fold service gives the statement range');
  ed.drv.caret(0);
  ed.key('F8');
  const unfolded = ed.ran.pop();
  assert.equal(unfolded, SQL.slice(0, at(')') + 1));
  ed.drv.caret(0);
  ed.act(() => ed.view.dispatch({ effects: lang.foldEffect.of(range) }));
  assert.equal(lang.foldedRanges(ed.view.state).size, 1);
  assert.ok(ed.win.document.querySelector('.cm-foldPlaceholder'), 'the folded part shows as a placeholder');
  assert.ok(!ed.win.document.querySelector('.cm-content').textContent.includes('WHEN x THEN 1'), 'the fold hides the text');
  ed.key('F8');
  assert.equal(ed.ran.pop(), unfolded, 'F8 runs the folded text too');
  ed.drv.caret(0);
  ed.act(() => ed.view.dispatch({ effects: lang.foldEffect.of(range) }));
  ed.key('F8', { shiftKey: true });
  assert.equal(ed.ran.pop(), unfolded, 'Shift+F8 runs the folded text too');
  assert.equal(ed.drv.text, SQL, 'folding changed no character');
});

test('bookmarks: Ctrl+F2 toggles, Ctrl+Alt+PageDown/PageUp jump and wrap, edits move them, per tab', { ...dom, ...cm6Only }, () => {
  const text = 'l1\nl2\nl3\nl4\nl5';
  const ed = mountTabs({ tA: text, tB: 'other' });
  const lines = () => ed.kit.bookmarkLines(ed.view.state);
  ed.drv.caret(4);                                     // line 2
  const ev = ed.key('F2', { ctrlKey: true });
  assert.ok(ev.defaultPrevented);
  assert.deepEqual(lines(), [2]);
  ed.drv.caret(10);                                    // line 4
  ed.key('F2', { ctrlKey: true });
  assert.deepEqual(lines(), [2, 4]);
  assert.equal(ed.win.document.querySelectorAll('.cm-lineNumbers .cm-gutterElement.qh-bm').length, 2,
    'the line numbers of both lines carry the mark');
  ed.drv.caret(0);
  ed.key('PageDown', { ctrlKey: true, altKey: true });
  assert.deepEqual(ed.drv.sel, [3, 3], 'next: the start of line 2');
  ed.key('PageDown', { ctrlKey: true, altKey: true });
  assert.deepEqual(ed.drv.sel, [9, 9], 'next: the start of line 4');
  ed.key('PageDown', { ctrlKey: true, altKey: true });
  assert.deepEqual(ed.drv.sel, [3, 3], 'after the last one, the first again');
  ed.key('PageUp', { ctrlKey: true, altKey: true });
  assert.deepEqual(ed.drv.sel, [9, 9], 'previous from the first: the last one');
  // An edit above the marks moves them with their lines.
  ed.act(() => ed.drv.input('x\n' + text, 2, 'insertText', '\n'));
  assert.deepEqual(lines(), [3, 5]);
  ed.drv.caret(5);                                     // line 3, the old line 2
  ed.key('F2', { ctrlKey: true });
  assert.deepEqual(lines(), [5], 'Ctrl+F2 on a marked line clears it');
  // Per tab, in memory.
  ed.switchTo('tB');
  assert.equal(ed.drv.text, 'other');
  assert.deepEqual(lines(), [], 'the other tab has no bookmarks');
  ed.switchTo('tA');
  assert.deepEqual(lines(), [5], 'back on the tab: its bookmark is back');
  ed.switchTo('tB');
  ed.win.qhCmBookmarksKeep(['tB']);                    // the app closed tA
  ed.switchTo('tA');
  assert.deepEqual(lines(), [], 'a closed tab loses its bookmarks');
});
