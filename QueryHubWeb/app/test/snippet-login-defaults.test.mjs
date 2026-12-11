// The $LOGIN$ marker and field defaults in a snippet (2026-12-11, Devart D2, PR-15).
//
//   * $LOGIN$ gives the login of the person: the sign-in email address.
//     $USER$ stays the display name.
//   * $name=text$ is a field with the default `text`. The default goes in
//     selected: typing replaces it, Tab keeps it.
//   * One field name used twice gives twin fields. Each twin gets the same
//     default. Typing in one twin copies the text into the others.
//
// The editor tests run on both engines (QH_EDITOR=cm6 or textarea).
import test from 'node:test';
import assert from 'node:assert/strict';
import { editorDriver } from './_editor.mjs';
import { createRequire } from 'node:module';

import { bareWindow, loadInto } from './_load.mjs';
import { web } from './_mount.mjs';

const require_ = createRequire(import.meta.url);
let JSDOM;
try { ({ JSDOM } = require_('jsdom')); } catch { JSDOM = null; }

const W = loadInto(bareWindow(), 'qh-data.jsx', 'qh-editor.jsx');

const CTX = { db: 'shop', server: 'srv-alpha', user: 'Ada', login: 'ada@example.com' };
const TWIN = 'SELECT $n=10$ AS a, $n$ AS b';
const SCHEMA = {
  tables: ['orders'],
  columns: ['id'],
  dbs: [],
  tableCols: { orders: ['id'] },
  context: CTX,
  snippets: [{ key: 'zz', description: 'Twin fields', body: TWIN, engine: null, mine: true }],
};
const fields = (r) => r.stops.map(([a, b]) => r.text.slice(a, b));

// ---------------------------------------------------------------------------
// The text of a snippet
// ---------------------------------------------------------------------------

test('$LOGIN$ gives the email address, $USER$ stays the display name', () => {
  const r = W.qhSnippetText('-- $USER$ <$LOGIN$>', '', CTX);
  assert.equal(r.text, '-- Ada <ada@example.com>');
  assert.equal(r.stops, undefined, 'no field');
  const e = W.qhSnippetText('-- $LOGIN$', '', {});
  assert.equal(e.text.includes('@'), false, 'no login: no email address');
  assert.deepEqual(fields(e), ['<login>'], 'no login: a field, as for $USER$ and $DB$');
  assert.equal(W.qhSnippetText('-- $login$', '', CTX).text, '-- <login>', 'the literal is upper case only');
});

test('$DATE$, $TIME$, $USER$, $DB$ and $SERVER$ do not change', () => {
  const h = W.qhSnippetText('-- $DATE$ $TIME$ $USER$\n-- $SERVER$ / $DB$\n$CARET$', '', CTX, new Date(2026, 11, 11, 9, 5));
  assert.equal(h.text, '-- 2026-12-11 09:05 Ada\n-- srv-alpha / shop\n');
  assert.equal(h.stops, undefined);
  assert.deepEqual(W.qhSnippetText('SELECT * FROM $CURSOR$', ''), { text: 'SELECT * FROM ', caretAt: 14 }, 'the old shape');
});

test('$name=text$ is a field with a default', () => {
  const r = W.qhSnippetText('SELECT * FROM $t=orders$ LIMIT $n=10$', '');
  assert.equal(r.text, 'SELECT * FROM orders LIMIT 10');
  assert.deepEqual(fields(r), ['orders', '10']);
  assert.equal(r.groups, undefined, 'no name twice: no groups');
  assert.deepEqual(fields(W.qhSnippetText('WHERE $c=1 = 1$', '')), ['1 = 1'], 'a default can hold spaces');
  assert.deepEqual(fields(W.qhSnippetText('LIMIT $n=$', '')), ['<n>'], 'an empty default gives <name>');
  assert.equal(W.qhSnippetText('x $N=5$ $Foo=1$', '').text, 'x $N=5$ $Foo=1$', 'the default form is for lower-case names only');
  assert.deepEqual(fields(W.qhSnippetText('DELETE FROM $table$', '')), ['<table>'], 'a field with no default is as before');
});

test('a name used twice: every use gets the default, and the fields are twins', () => {
  const r = W.qhSnippetText(TWIN, '');
  assert.equal(r.text, 'SELECT 10 AS a, 10 AS b');
  assert.deepEqual(r.stops, [[7, 9], [16, 18]]);
  assert.deepEqual(r.groups, ['n', 'n']);
  assert.equal(W.qhSnippetText('$n$ $n=5$ $n=6$', '').text, '5 5 5', 'the first default wins, also for a use before it');
  const it = W.qhBuildSuggest('zz', 2, SCHEMA, 'postgres').items.find(i => i.label === 'zz');
  assert.deepEqual(it.groups, ['n', 'n'], 'the typing list row carries the twins');
});

test('qhMirrorEdit copies the text of a field into its twins', () => {
  const ses = { list: [[7, 9], [16, 18]], idx: 0, final: 23, groups: ['n', 'n'] };
  const a = W.qhMirrorEdit(ses, 'SELECT 10 AS a, 10 AS b', 'SELECT 5 AS a, 10 AS b', [7, 9]);
  assert.equal(a.text, 'SELECT 5 AS a, 5 AS b');
  assert.deepEqual(a.ses, { list: [[7, 8], [15, 16]], idx: 0, final: 21, groups: ['n', 'n'] });
  assert.deepEqual(a.changes, [{ from: 15, to: 17, insert: '5' }]);
  assert.equal(a.shift, 0);
  const b = W.qhMirrorEdit(a.ses ? { ...a.ses, idx: 1 } : null, a.text, 'SELECT 5 AS a, 77 AS b', [15, 16]);
  assert.equal(b.text, 'SELECT 77 AS a, 77 AS b', 'a twin in front of the field');
  assert.deepEqual(b.ses.list, [[7, 9], [16, 18]]);
  assert.equal(b.ses.final, 23);
  assert.equal(b.shift, 1, 'the current field moved by one');
  assert.equal(W.qhMirrorEdit(ses, 'SELECT 10 AS a, 10 AS b', 'XSELECT 10 AS a, 10 AS b', [0, 0]), null, 'an edit outside every field');
  assert.equal(W.qhMirrorEdit({ list: [[0, 1]], idx: 0, final: 1 }, 'a', 'b', [0, 1]), null, 'no groups');
  assert.equal(W.qhMirrorEdit({ list: [[0, 1], [2, 3]], idx: 0, final: 3, groups: ['x', 'y'] }, 'a b', 'c b', [0, 1]), null, 'no twin');
});

// ---------------------------------------------------------------------------
// The real editor
// ---------------------------------------------------------------------------

function mount(initial, engineId = 'postgres') {
  const dom = new JSDOM('<!doctype html><div id="root"></div>', { pretendToBeVisual: true, url: 'https://localhost/' });
  for (const k of ['window', 'document', 'navigator', 'HTMLElement', 'Element', 'Node', 'Event',
                   'KeyboardEvent', 'InputEvent', 'getComputedStyle', 'requestAnimationFrame',
                   'cancelAnimationFrame', 'localStorage']) {
    Object.defineProperty(globalThis, k, { value: dom.window[k], configurable: true, writable: true });
  }
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  const React = require_('react');
  const ReactDOM = require_('react-dom/client');
  globalThis.React = React;
  const win = dom.window;
  win.React = React;
  win.ReactDOM = require_('react-dom');
  loadInto(win, 'qh-data.jsx', 'qh-editor.jsx');
  const ctl = {};
  function Host() {
    const [v, setV] = React.useState(initial);
    ctl.v = v;
    return React.createElement(win.SqlEditor, { value: v, docId: 't1', fontSize: 13, schema: SCHEMA, engineId, onChange: setV });
  }
  const root = ReactDOM.createRoot(win.document.getElementById('root'));
  React.act(() => root.render(React.createElement(Host)));
  const drv = editorDriver(win);
  const frame = () => new Promise(r => win.requestAnimationFrame(r));
  const ed = {
    win, drv, ctl, frame,
    caret(pos) { drv.caret(pos); },
    sel() { return drv.selText; },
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
    marks() { return drv.stopMarks().map(m => m.textContent + (m.classList.contains('is-cur') ? '*' : '')); },
  };
  return ed;
}

const dom = JSDOM ? {} : { skip: 'jsdom not installed' };

// Type the key of the twin snippet and pick it with Tab.
async function insertTwin() {
  const ed = mount('');
  ed.caret(0);
  ed.type('zz');
  ed.press('Tab');
  await ed.frame();
  return ed;
}

test('the default goes in selected, and Tab keeps it', dom, async () => {
  const ed = await insertTwin();
  assert.equal(ed.ctl.v, 'SELECT 10 AS a, 10 AS b');
  assert.equal(ed.sel(), '10', 'the first default is selected');
  assert.deepEqual(ed.drv.sel, [7, 9]);
  assert.deepEqual(ed.marks(), ['10*', '10']);
  ed.press('Tab');
  assert.deepEqual(ed.drv.sel, [16, 18], 'Tab goes to the twin');
  assert.equal(ed.ctl.v, 'SELECT 10 AS a, 10 AS b', 'Tab keeps the default');
  ed.press('Tab');
  assert.equal(ed.drv.sel[0], ed.ctl.v.length, 'Tab on the last field puts the caret at the end');
  assert.deepEqual(ed.marks(), [], 'and ends the fields');
});

test('typing replaces the default in both places', dom, async () => {
  const ed = await insertTwin();
  ed.type('5');
  assert.equal(ed.ctl.v, 'SELECT 5 AS a, 5 AS b', 'the twin follows');
  assert.equal(ed.drv.text, ed.ctl.v, 'the editor and the parent agree');
  ed.type('0');
  assert.equal(ed.ctl.v, 'SELECT 50 AS a, 50 AS b');
  assert.deepEqual(ed.drv.sel, [9, 9], 'the caret stays in the first field');
  ed.press('Tab');
  assert.equal(ed.sel(), '50', 'Tab selects the twin at its new place');
  ed.type('7');
  assert.equal(ed.ctl.v, 'SELECT 7 AS a, 7 AS b', 'typing in the second twin changes the first');
  ed.type('1');
  assert.equal(ed.ctl.v, 'SELECT 71 AS a, 71 AS b', 'the caret moved with the first twin');
  assert.deepEqual(ed.drv.sel, [18, 18], 'the caret stays at the end of the second field');
  assert.deepEqual(ed.marks(), ['71', '71*']);
  ed.press('z', { ctrlKey: true });
  const [x, y] = ed.ctl.v.match(/SELECT (\S*) AS a, (\S*) AS b/).slice(1);
  assert.equal(x, y, 'an undo step never leaves the twins apart');
});

// ---------------------------------------------------------------------------
// The wiring
// ---------------------------------------------------------------------------

test('the app gives the login to the editor, and the form names the new markers', () => {
  const app = web('qh-app.jsx');
  assert.match(app, /const context = \{ db: tab\.db \|\| '',[^\n]*\n\s+user: [^\n]*, login: user \? String\(user\.email \|\| ''\) : '' \};/,
    'login is the email address, and an empty string with no user');
  const panels = web('qh-panels.jsx');
  assert.match(panels, /<code>\$name=text\$<\/code> is a field with the default text\./);
  assert.match(panels, /<code>\$USER\$<\/code> <code>\$LOGIN\$<\/code> get their values\./);
});
