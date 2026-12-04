// Result grid menu, Messages and counts (2026-12-04, grid items G-02, G-03,
// G-07 and G-11 of the IdP comparison).
//
//   a. G-02: a menu measures itself and moves until all of it is on the screen.
//      The grid menu used a guessed height (380 px). It is 461 px, so its
//      bottom left the window.
//   b. G-03: Escape closes the grid menu, the full-value window, the tree menu,
//      the tab menu and the Schedule box. Before, only a click outside did.
//   c. G-07: the first line of Messages says how the server classified the run.
//   d. G-11: a count says "1 cell", not "1 cells".
import test from 'node:test';
import assert from 'node:assert/strict';

import { loadInto, bareWindow } from './_load.mjs';
import { page, web, jsdomOpts as opts } from './_mount.mjs';

const W = loadInto(bareWindow(), 'qh-data.jsx', 'qh-modal.jsx');

// ----- pure helpers -----

test('qhFitOnScreen moves a box only as far as the screen needs', () => {
  assert.deepEqual(W.qhFitOnScreen(700, 10, 230, 461, 1024, 768), { top: 299, left: 10 }, 'the bottom edge is 8 px above the screen edge');
  assert.deepEqual(W.qhFitOnScreen(100, 1000, 230, 200, 1024, 768), { top: 100, left: 786 }, 'the right edge is 8 px inside');
  assert.deepEqual(W.qhFitOnScreen(100, 100, 230, 200, 1024, 768), { top: 100, left: 100 }, 'a box that fits stays');
  assert.deepEqual(W.qhFitOnScreen(300, 100, 230, 2000, 1024, 768), { top: 8, left: 100 }, 'too tall: the top edge stays on the screen');
  assert.deepEqual(W.qhFitOnScreen(-5, -5, 230, 200, 1024, 768), { top: 8, left: 8 });
});

test('qhCount uses the singular for exactly one', () => {
  assert.equal(W.qhCount(1, 'cell'), '1 cell');
  assert.equal(W.qhCount(0, 'cell'), '0 cells');
  assert.equal(W.qhCount(2, 'cell'), '2 cells');
  assert.equal(W.qhCount(1204, 'cell'), (1204).toLocaleString() + ' cells');
  assert.equal(W.qhCount(1, 'person', 'people'), '1 person');
  assert.equal(W.qhCount(3, 'person', 'people'), '3 people');
  assert.equal(W.qhCount(undefined, 'row'), '0 rows', 'no number counts as zero');
});

test('qhClassifiedLine words the tier, and the statement count when there are several', () => {
  assert.equal(W.qhClassifiedLine({ tier: 'RO', statements: [{ kw: 'SELECT', tier: 'RO' }] }), 'Classified as RO (read-only).');
  assert.equal(W.qhClassifiedLine({ tier: 'rw', statements: [] }), 'Classified as RW (read/write).', 'the tier is case-insensitive');
  assert.equal(W.qhClassifiedLine({ tier: 'DDL', statements: [{}, {}, {}] }), 'Classified as DDL (schema change). 3 statements.');
  assert.equal(W.qhClassifiedLine(null), null, 'an older server sends no classification');
  assert.equal(W.qhClassifiedLine({ tier: 'XX' }), null, 'an unknown tier gives no line');
  assert.equal(W.qhClassifiedLine({}), null);
});

test('the status read puts the classified line first, and the mock server sends classification', () => {
  const app = web('qh-app.jsx');
  const start = app.indexOf('const applyStatus = async');
  const body = app.slice(start, app.indexOf('setTabs(', start));
  assert.match(body, /qhClassifiedLine\(sres\.classification\)/);
  assert.match(body, /msgs\.unshift\(/, 'the line goes first, before the steps');
  assert.match(web('qh-api-mock.jsx'), /classification: \{ tier: rec\.tier \|\| cls\.tier/);
});

// ----- jsdom: the real result grid -----

const ROWS = [
  { name: 'carol', amount: 30 },
  { name: 'alice', amount: 10 },
  { name: 'bob', amount: 20 },
];
const TABLE = { kind: 'table', cols: ['name', 'amount'], piiCols: [], rows: ROWS, total: ROWS.length, truncated: false,
  statement: 1, statementCount: 1, slice: (o, c) => ROWS.slice(o, o + c), fetchPage: async (o, c) => ROWS.slice(o, o + c) };

function mountGrid() {
  const ui = page(['qh-data.jsx', 'qh-modal.jsx', 'qh-login.jsx', 'qh-editor.jsx', 'qh-results-tools.jsx', 'qh-panels.jsx']);
  ui.render(ui.React.createElement(ui.win.ResultsView, { result: TABLE, status: 'done', onToast: () => {}, colMeta: {}, unmasked: false }));
  const fire = (el, type, init) => ui.React.act(() => {
    el.dispatchEvent(new ui.win.MouseEvent(type, { bubbles: true, cancelable: true, ...init }));
  });
  const cell = (r, c) => ui.all('td[data-cell]').find(td => td.getAttribute('data-cell') === r + ':' + c);
  const menu = () => ui.doc.querySelector('.qh-ctxmenu');
  const esc = () => ui.key(ui.doc.body, 'Escape');
  return { ...ui, fire, cell, menu, esc };
}

// jsdom has no layout. Give the menu the size measured in Chrome 2026-12-02.
function withMenuSize(win, width, height, fn) {
  const proto = win.HTMLElement.prototype;
  const real = proto.getBoundingClientRect;
  proto.getBoundingClientRect = function () {
    if (this.classList && this.classList.contains('qh-ctxmenu')) return { top: 0, left: 0, width, height, right: width, bottom: height };
    return real.call(this);
  };
  try { return fn(); } finally { proto.getBoundingClientRect = real; }
}

test('G-02: the grid menu moves up until its bottom edge is on the screen', opts, async () => {
  const ui = mountGrid();
  await withMenuSize(ui.win, 230, 461, async () => {
    ui.fire(ui.cell(0, 1), 'contextmenu', { clientX: 10, clientY: 700 });
    await ui.flush();
    const m = ui.menu();
    assert.ok(m, 'the menu is open');
    assert.equal(m.style.top, (ui.win.innerHeight - 461 - 8) + 'px');
    assert.equal(m.style.left, '10px', 'a menu that fits across keeps its left edge');
  });
});

test('G-02: a menu at the right edge moves left', opts, async () => {
  const ui = mountGrid();
  await withMenuSize(ui.win, 230, 200, async () => {
    ui.fire(ui.cell(0, 1), 'contextmenu', { clientX: ui.win.innerWidth - 5, clientY: 50 });
    await ui.flush();
    assert.equal(ui.menu().style.left, (ui.win.innerWidth - 230 - 8) + 'px');
    assert.equal(ui.menu().style.top, '50px');
  });
});

test('G-03: Escape closes the grid menu and gives the keys back to the grid', opts, () => {
  const ui = mountGrid();
  ui.fire(ui.cell(1, 0), 'contextmenu', { clientX: 20, clientY: 20 });
  assert.ok(ui.menu());
  ui.esc();
  assert.equal(ui.menu(), null);
  assert.equal(ui.doc.activeElement, ui.doc.querySelector('.qh-resultsview'));
});

test('G-03: inside a modal, the first Escape closes only the menu', opts, () => {
  const ui = mountGrid();
  // QhModal listens on the document in the capture phase.
  let modalSaw = 0;
  ui.doc.addEventListener('keydown', (e) => { if (e.key === 'Escape') modalSaw++; }, true);
  ui.fire(ui.cell(0, 0), 'contextmenu', { clientX: 20, clientY: 20 });
  ui.esc();
  assert.equal(ui.menu(), null);
  assert.equal(modalSaw, 0, 'the modal did not see the Escape that closed the menu');
  ui.esc();
  assert.equal(modalSaw, 1, 'the next Escape reaches the modal');
});

test('G-03: Escape closes the full-value window', opts, () => {
  const ui = mountGrid();
  ui.fire(ui.cell(0, 0), 'contextmenu', { clientX: 20, clientY: 20 });
  ui.click(ui.all('.qh-ctxmenu button').find(b => b.textContent.indexOf('Show full value') === 0));
  assert.ok(ui.doc.querySelector('.qh-peek'));
  ui.esc();
  assert.equal(ui.doc.querySelector('.qh-peek'), null);
});

test('G-11: one selected cell reads "1 cell selected"', opts, () => {
  const ui = mountGrid();
  ui.fire(ui.cell(0, 0), 'mousedown', { button: 0 });
  ui.fire(ui.win, 'mouseup', {});
  const sel = () => (ui.doc.querySelector('.qh-pager-sel') || {}).textContent || '';
  assert.match(sel(), /· 1 cell selected/);
  ui.fire(ui.cell(1, 0), 'mousedown', { button: 0, shiftKey: true });
  ui.fire(ui.win, 'mouseup', {});
  assert.match(sel(), /· 2 cells selected/);
});

test('the export menu names the file type that the server sends', opts, () => {
  assert.match(web('qh-panels.jsx'), />Download Excel \(\.xlsx\)</);
  assert.doesNotMatch(web('qh-panels.jsx'), /Download Excel \(\.xls\)/);
});

// ----- jsdom: the editor tab menu -----

test('G-03: Escape closes the tab menu when the focus is not on the tab strip', opts, () => {
  const ui = page(['qh-data.jsx', 'qh-modal.jsx', 'qh-editor.jsx']);
  const noop = () => {};
  ui.render(ui.React.createElement(ui.win.EditorTabs, {
    tabs: [{ id: 'a', name: 'shop', conn: 'srv', db: 'shop', tier: 'RO' }], activeId: 'a',
    onSelect: noop, onClose: noop, onRename: noop, onNew: noop, wrap: false, onToggleWrap: noop, onFormat: noop,
    onCloseOthers: noop, onCloseRight: noop, onCloseAll: noop, onDuplicate: noop,
    onCopySql: noop, onDownloadSql: noop, onReorder: noop }));
  const tab = ui.doc.getElementById('qh-tab-a');
  ui.React.act(() => { tab.dispatchEvent(new ui.win.MouseEvent('contextmenu', { bubbles: true, cancelable: true, clientX: 30, clientY: 30 })); });
  assert.ok(ui.doc.querySelector('.qh-ctxmenu'), 'the tab menu is open');
  ui.key(ui.doc.body, 'Escape');
  assert.equal(ui.doc.querySelector('.qh-ctxmenu'), null);
});

test('G-03: the Schedule box closes on Escape', () => {
  const app = web('qh-app.jsx');
  assert.match(app, /qhUseEscapeClose\(schedOpen, \(\) => setSchedOpen\(false\)\)/);
});
