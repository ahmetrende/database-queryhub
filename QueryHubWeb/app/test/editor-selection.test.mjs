// The wiring, in a real DOM: does the parent actually learn what is selected?
//
// run-target.test.mjs pins the RULE. This file pins the PLUMBING, and it exists
// because the plumbing is where the first attempt was wrong: SqlEditor pushed
// the selection up through React's `onSelect`, which never fired, so the parent
// silently believed nothing was selected and Run kept running the whole tab —
// i.e. the reported bug survived its own fix, with passing unit tests.
//
// So this renders the real SqlEditor, selects real text, and presses real keys.
// It also covers the case a keystroke test would miss: the toolbar Run button
// lives outside the editor and blurs the textarea first, so the selection has to
// survive blur.
import test from 'node:test';
import assert from 'node:assert/strict';
import { editorDriver, textareaOnly, cm6Only } from './_editor.mjs';
import { createRequire } from 'node:module';

import { bareWindow, loadInto } from './_load.mjs';

const require_ = createRequire(import.meta.url);

// jsdom is a devDependency; a checkout that only installed runtime deps still
// runs the rest of the suite rather than failing on an import.
let JSDOM;
try { ({ JSDOM } = require_('jsdom')); } catch { JSDOM = null; }

const SCRIPT = [
  '-- daily reconciliation',
  'SELECT count(*) FROM orders;',
  '-- UPDATE orders SET state = 1;   <- do not run this',
  'SELECT count(*) FROM shipments;',
].join('\n');

/** Mount the real editor with the real run decision behind it. */
function mount() {
  const dom = new JSDOM('<!doctype html><div id="root"></div>',
                        { pretendToBeVisual: true, url: 'https://localhost/' });
  // defineProperty, not assignment: node 21+ predefines some of these itself
  // (`navigator` is a getter-only global there), and a plain `globalThis.x = …`
  // throws on those. This has to work on both the node the container ships and
  // whatever a contributor has locally, so do not assume which ones exist.
  for (const k of ['window', 'document', 'navigator', 'HTMLElement', 'Element',
                   'Node', 'Event', 'KeyboardEvent', 'getComputedStyle',
                   'requestAnimationFrame', 'cancelAnimationFrame', 'localStorage']) {
    Object.defineProperty(globalThis, k, {
      value: dom.window[k], configurable: true, writable: true,
    });
  }
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;

  const React = require_('react');
  const ReactDOM = require_('react-dom/client');
  // `act` from React itself, not react-dom/test-utils: the latter is deprecated
  // in React 19 and warns on every use, and the warning is the kind of noise
  // that trains people to stop reading test output.
  const act = React.act;
  globalThis.React = React;

  const win = dom.window;
  win.React = React;
  loadInto(win, 'qh-data.jsx', 'qh-editor.jsx');
  const { SqlEditor, qhRunTarget } = win;
  assert.ok(SqlEditor && qhRunTarget, 'the sources did not publish what the app uses');

  // The parent, reduced to the decision under test — same shape as qh-app.jsx.
  const state = { ran: null };
  const selGet = { current: null };
  const curSel = () => (selGet.current ? selGet.current() : '');
  const runSelection = (sel) => {
    const t = qhRunTarget(sel, '');
    if (t.kind === 'comments') { state.ran = { via: 'refused' }; return; }
    if (t.kind !== 'selection') return;
    state.ran = { via: 'selection', sql: t.sql };
  };
  const primary = () => {
    const t = qhRunTarget(curSel(), SCRIPT);
    if (t.kind === 'comments') { state.ran = { via: 'refused' }; return; }
    if (t.kind === 'selection') { runSelection(t.sql); return; }
    state.ran = { via: 'all', sql: SCRIPT };
  };

  const root = ReactDOM.createRoot(win.document.getElementById('root'));
  const render = (extra) => act(() => root.render(React.createElement(SqlEditor, {
    value: SCRIPT, onChange: () => {}, fontSize: 13,
    onRun: primary, onRunSelection: runSelection, selectionGetter: selGet,
    schema: { tables: [], columns: [], dbs: [] }, engineId: 'postgres',
    ...extra,
  })));
  render();
  const drv = editorDriver(win);
  assert.ok(drv.el, 'the editor rendered no editor');

  return {
    curSel, primary, state,
    select(needle) {
      const i = SCRIPT.indexOf(needle);
      assert.ok(i >= 0, 'test needle is not in the script: ' + needle);
      act(() => {
        drv.setSel(i, i + needle.length);
        drv.selectEvent();
      });
    },
    clear() {
      act(() => {
        drv.setSel(0, 0);
        drv.selectEvent();
      });
    },
    blur() { act(() => drv.blur()); },
    press(key) {
      act(() => { drv.key(key); });
    },
    took() { const r = state.ran; state.ran = null; return r; },
    render, win, drv,
  };
}

const opts = JSDOM ? {} : { skip: 'jsdom not installed' };

test('F5 with one line selected runs only that line', opts, () => {
  const ed = mount();
  ed.select('SELECT count(*) FROM shipments;');
  ed.press('F5');
  assert.deepEqual(ed.took(),
    { via: 'selection', sql: 'SELECT count(*) FROM shipments;' });
});

test('F5 on a commented-out line refuses instead of running the script', opts, () => {
  const ed = mount();
  ed.select('-- UPDATE orders SET state = 1;');
  ed.press('F5');
  assert.deepEqual(ed.took(), { via: 'refused' });
});

test('F5 with nothing selected still runs the whole tab', opts, () => {
  const ed = mount();
  ed.clear();
  ed.press('F5');
  assert.deepEqual(ed.took(), { via: 'all', sql: SCRIPT });
});

test('F8 is unchanged and shares the same refusal', opts, () => {
  const ed = mount();
  ed.select('SELECT count(*) FROM orders;');
  ed.press('F8');
  assert.deepEqual(ed.took(),
    { via: 'selection', sql: 'SELECT count(*) FROM orders;' });
  ed.select('-- daily reconciliation');
  ed.press('F8');
  assert.deepEqual(ed.took(), { via: 'refused' });
});

test('the parent can read the live selection at all', opts, () => {
  const ed = mount();
  ed.select('FROM orders');
  assert.equal(ed.curSel(), 'FROM orders',
    'SqlEditor never published a selection reader — Run cannot see the selection');
});

test('the selection survives blur, so the toolbar button sees it', opts, () => {
  // Clicking Run moves focus off the textarea before the handler runs. If the
  // selection were tracked by focus, the button would run the whole tab while
  // the identical keystroke ran the selection.
  const ed = mount();
  ed.select('FROM orders');
  ed.blur();
  assert.equal(ed.curSel(), 'FROM orders');
  ed.primary();
  assert.deepEqual(ed.took(), { via: 'selection', sql: 'FROM orders' });
});


// ---------------------------------------------------------------------------
// word wrap (design 2026-08-09) — the gutter stops being one row per line
// ---------------------------------------------------------------------------

test('wrapping is off by default and the editor says so', opts, () => {
  const ed = mount();
  const host = ed.win.document.querySelector('.qh-editor');
  assert.ok(host, 'no editor root rendered');
  assert.ok(!host.className.includes('is-wrap'),
    'wrap must default off: SQL is written in lines, and wrapping costs the '
    + 'one-line-one-number reading of the gutter');
  assert.equal(ed.win.document.querySelector('.qh-wrapmeas'), null,
    'the measuring mirror should not exist when it cannot be needed');
  assert.equal(ed.win.document.querySelector('.cm-lineWrapping'), null,
    'CodeMirror must not wrap either');
});

// CodeMirror 6 (2026-12-10): CodeMirror wraps and numbers the lines itself.
// These are the CodeMirror forms of the four mirror tests below.
test('CodeMirror: turning wrap on wraps the lines and marks the editor', { ...opts, ...cm6Only }, () => {
  const ed = mount();
  ed.render({ wrap: true });
  const host = ed.win.document.querySelector('.qh-editor');
  assert.ok(host.className.includes('is-wrap') && host.className.includes('is-cm'));
  assert.ok(ed.win.document.querySelector('.cm-content.cm-lineWrapping'), 'the content must wrap');
  assert.equal(ed.win.document.querySelector('.qh-wrapmeas'), null, 'no measuring mirror on CodeMirror');
  ed.render({ wrap: false });
  assert.equal(ed.win.document.querySelector('.cm-lineWrapping'), null, 'wrap goes off again');
});

test('CodeMirror: the gutter has one number per LOGICAL line, wrapped or not', { ...opts, ...cm6Only }, () => {
  const ed = mount();
  for (const wrap of [false, true]) {
    ed.render({ wrap });
    const nos = editorDriver(ed.win).lineNumbers();
    assert.equal(nos.length, SCRIPT.split('\n').length);
    assert.equal(nos[0].textContent, '1');
  }
});

test('turning wrap on adds the mirror and marks the editor', { ...opts, ...textareaOnly }, () => {
  const ed = mount();
  ed.render({ wrap: true });
  const host = ed.win.document.querySelector('.qh-editor');
  assert.ok(host.className.includes('is-wrap'));
  const mirror = ed.win.document.querySelector('.qh-wrapmeas');
  assert.ok(mirror, 'no .qh-wrapmeas — the gutter has nothing to measure, so '
    + 'line numbers would drift away from their lines');
  assert.equal(mirror.getAttribute('aria-hidden'), 'true',
    'the mirror is a measuring device and must not be read aloud');
});

test('the mirror has one child per LOGICAL line, and React owns none of them', { ...opts, ...textareaOnly }, () => {
  // The child list is built imperatively on purpose: letting React render these
  // AND patching them by hand is an ownership conflict, and on a keystroke that
  // reduces the line count React tries to remove a node the patch already
  // detached — it throws, and the editor unmounts with the user's query in it.
  const ed = mount();
  ed.render({ wrap: true });
  const mirror = ed.win.document.querySelector('.qh-wrapmeas');
  assert.equal(mirror.children.length, SCRIPT.split('\n').length,
    'one mirror row per logical line');
  for (const child of mirror.children) {
    assert.equal(child.tagName, 'DIV');
  }
});

test('the gutter still renders one number per logical line while wrapped', { ...opts, ...textareaOnly }, () => {
  // Wrapping changes each number's HEIGHT, never the count: line 3 is line 3
  // however many visual rows it occupies.
  const ed = mount();
  ed.render({ wrap: true });
  const nos = ed.win.document.querySelectorAll('.qh-lno');
  assert.equal(nos.length, SCRIPT.split('\n').length);
  assert.equal(nos[0].textContent, '1');
});
