// Result grid menu: Copy all rows and Distinct values (2026-12-04, item
// USR-050 of the IdP comparison).
//
//   a. "Copy all rows as CSV" and "Copy all rows as TSV" copy every row of the
//      sorted and filtered view with a header line. The selection does not
//      change what they copy.
//   b. TSV quotes a value with a tab, a line break or a quote, so that it
//      pastes into one cell.
//   c. "Distinct values…" shows when the menu points at one column. It opens
//      the Group panel with only that column.
import test from 'node:test';
import assert from 'node:assert/strict';

import { loadInto, bareWindow } from './_load.mjs';
import { page, jsdomOpts as opts } from './_mount.mjs';

const T = loadInto(bareWindow(), 'qh-results-tools.jsx');

test('qhResCopyAs tsv quotes only the values that need it', () => {
  const text = T.qhResCopyAs('tsv', ['id', 'note'], [[1, 'plain'], [2, 'a\tb'], [3, 'say "hi"'], [4, 'two\nlines'], [5, null]]);
  assert.equal(text, 'id\tnote\n1\tplain\n2\t"a\tb"\n3\t"say ""hi"""\n4\t"two\nlines"\n5\t');
});

const ROWS = [
  { name: 'carol', team: 'red' },
  { name: 'alice', team: 'blue' },
  { name: 'bob', team: 'red' },
];
const TABLE = { kind: 'table', cols: ['name', 'team'], piiCols: [], rows: ROWS, total: ROWS.length, truncated: false,
  statement: 1, statementCount: 1, slice: (o, c) => ROWS.slice(o, o + c), fetchPage: async (o, c) => ROWS.slice(o, o + c) };

function mountGrid() {
  const ui = page(['qh-data.jsx', 'qh-modal.jsx', 'qh-login.jsx', 'qh-editor.jsx', 'qh-results-tools.jsx', 'qh-panels.jsx']);
  const copied = [];
  const toasts = [];
  ui.win.qhCopyText = (t) => { copied.push(t); return Promise.resolve(true); };
  ui.render(ui.React.createElement(ui.win.ResultsView, { result: TABLE, status: 'done', onToast: (m) => toasts.push(m), colMeta: {}, unmasked: false }));
  const fire = (el, type, init) => ui.React.act(() => {
    el.dispatchEvent(new ui.win.MouseEvent(type, { bubbles: true, cancelable: true, ...init }));
  });
  const cell = (r, c) => ui.all('td[data-cell]').find(td => td.getAttribute('data-cell') === r + ':' + c);
  const openMenu = (r, c) => { fire(cell(r, c), 'contextmenu', { clientX: 20, clientY: 20 }); return ui.doc.querySelector('.qh-ctxmenu'); };
  const item = (menu, label) => [...menu.querySelectorAll('button')].find(b => b.textContent === label);
  return { ...ui, fire, cell, openMenu, item, copied, toasts };
}

test('Copy all rows copies every row, not the selected cell', opts, async () => {
  const ui = mountGrid();
  const menu = ui.openMenu(0, 0);
  const labels = [...menu.querySelectorAll('button')].map(b => b.textContent);
  assert.ok(labels.indexOf('Copy all rows as CSV') > labels.indexOf('HTML'), 'after the Copy as buttons');
  assert.equal(labels.indexOf('Copy all rows as TSV'), labels.indexOf('Copy all rows as CSV') + 1);
  assert.equal(labels.indexOf('Copy column names'), labels.indexOf('Copy all rows as TSV') + 1);
  ui.click(ui.item(menu, 'Copy all rows as CSV'));
  await ui.flush();
  assert.equal(ui.copied[0], 'name,team\ncarol,red\nalice,blue\nbob,red');
  assert.equal(ui.toasts[0], 'Copied 3 rows as CSV.');
  assert.equal(ui.doc.querySelector('.qh-ctxmenu'), null, 'the menu closes');
  ui.click(ui.item(ui.openMenu(1, 1), 'Copy all rows as TSV'));
  await ui.flush();
  assert.equal(ui.copied[1], 'name\tteam\ncarol\tred\nalice\tblue\nbob\tred');
  assert.equal(ui.toasts[1], 'Copied 3 rows as TSV.');
});

test('Copy all rows follows the sort and the filter of the grid', opts, async () => {
  const ui = mountGrid();
  ui.click(ui.doc.querySelector('button[aria-label="Sort by name"]'));
  await ui.flush();
  ui.click(ui.item(ui.openMenu(0, 0), 'Copy all rows as CSV'));
  await ui.flush();
  assert.equal(ui.copied[0], 'name,team\nalice,blue\nbob,red\ncarol,red', 'sorted by name');
  const box = ui.doc.querySelector('input[aria-label="Filter rows"]');
  ui.React.act(() => {
    Object.getOwnPropertyDescriptor(ui.win.HTMLInputElement.prototype, 'value').set.call(box, 'red');
    box.dispatchEvent(new ui.win.Event('input', { bubbles: true }));
  });
  await ui.flush();
  ui.click(ui.item(ui.openMenu(0, 0), 'Copy all rows as CSV'));
  await ui.flush();
  assert.equal(ui.copied[1], 'name,team\nbob,red\ncarol,red', 'only the rows the filter keeps');
  assert.equal(ui.toasts[1], 'Copied 2 rows as CSV.');
});

test('Distinct values opens the Group panel with that one column', opts, async () => {
  const ui = mountGrid();
  assert.equal(ui.doc.querySelector('.qh-group-panel'), null);
  const menu = ui.openMenu(0, 1);
  const labels = [...menu.querySelectorAll('button')].map(b => b.textContent);
  assert.equal(labels.indexOf('Select column'), labels.indexOf('Distinct values…') + 1, 'just above Select column');
  ui.click(ui.item(menu, 'Distinct values…'));
  await ui.flush();
  assert.equal(ui.doc.querySelector('.qh-ctxmenu'), null, 'the menu closes');
  assert.ok(ui.doc.querySelector('.qh-group-panel'), 'the Group panel is open');
  assert.equal(ui.doc.querySelector('.qh-group-toggle').getAttribute('aria-pressed'), 'true');
  const picked = ui.all('.qh-group-pick input').filter(i => i.checked).map(i => i.closest('label').textContent);
  assert.deepEqual(picked, ['team1'], 'only team is picked (the 1 is its order)');
  const groups = ui.all('.qh-group-table tbody tr').map(tr => [...tr.children].map(td => td.textContent));
  assert.deepEqual(groups, [['red', '2'], ['blue', '1']]);
});

test('Distinct values replaces columns picked before', opts, async () => {
  const ui = mountGrid();
  ui.click(ui.doc.querySelector('.qh-group-toggle'));
  await ui.flush();
  const nameBox = ui.all('.qh-group-pick input')[0];
  ui.click(nameBox);
  await ui.flush();
  assert.equal(ui.all('.qh-group-pick input').filter(i => i.checked).length, 1);
  ui.click(ui.item(ui.openMenu(2, 1), 'Distinct values…'));
  await ui.flush();
  const picked = ui.all('.qh-group-pick input').filter(i => i.checked).map(i => i.closest('label').textContent);
  assert.deepEqual(picked, ['team1']);
});

test('Distinct values: a column header has it, a row number does not', opts, async () => {
  const ui = mountGrid();
  // A row number selects the whole row: two columns, so no one column.
  ui.fire(ui.all('td.qh-td-idx')[0], 'contextmenu', { clientX: 20, clientY: 20 });
  const rowMenu = ui.doc.querySelector('.qh-ctxmenu');
  assert.ok(rowMenu, 'the row number opens the menu');
  assert.equal(ui.item(rowMenu, 'Distinct values…'), undefined);
  ui.click(ui.doc.querySelector('.qh-ctx-backdrop'));
  await ui.flush();
  ui.fire(ui.all('th:not(.qh-th-idx)')[0], 'contextmenu', { clientX: 20, clientY: 20 });
  ui.click(ui.item(ui.doc.querySelector('.qh-ctxmenu'), 'Distinct values…'));
  await ui.flush();
  const picked = ui.all('.qh-group-pick input').filter(i => i.checked).map(i => i.closest('label').textContent);
  assert.deepEqual(picked, ['name1'], 'the header column');
});

// 2026-12-06 (IdP parity): Distinct values counts up to 5,000 rows of the view,
// not only the 100 rows of the page. The rows past the first page come from
// fetchPage, as they do from the server.
function bigTable(n) {
  const all = Array.from({ length: n }, (_, i) => ({ id: String(i + 1), kind: i < 100 ? 'a' : 'b' }));
  return { kind: 'table', cols: ['id', 'kind'], piiCols: [], rows: all.slice(0, 100), total: n, truncated: false,
    statement: 1, statementCount: 1, slice: (o, c) => all.slice(o, o + c), fetchPage: async (o, c) => all.slice(o, o + c) };
}

function mountBig(n) {
  const ui = page(['qh-data.jsx', 'qh-modal.jsx', 'qh-login.jsx', 'qh-editor.jsx', 'qh-results-tools.jsx', 'qh-panels.jsx']);
  ui.render(ui.React.createElement(ui.win.ResultsView, { result: bigTable(n), status: 'done', onToast: () => {}, colMeta: {}, unmasked: false }));
  const fire = (el, type) => ui.React.act(() => {
    el.dispatchEvent(new ui.win.MouseEvent(type, { bubbles: true, cancelable: true, clientX: 20, clientY: 20 }));
  });
  const cell = (r, c) => ui.all('td[data-cell]').find(td => td.getAttribute('data-cell') === r + ':' + c);
  const distinct = async () => {
    fire(cell(0, 1), 'contextmenu');
    ui.click([...ui.doc.querySelector('.qh-ctxmenu').querySelectorAll('button')].find(b => b.textContent === 'Distinct values…'));
    await ui.flush(); await ui.flush();
  };
  const groups = () => ui.all('.qh-group-table tbody tr').map(tr => [...tr.children].map(td => td.textContent));
  const note = () => (ui.doc.querySelector('.qh-group-note') || {}).textContent || null;
  return { ...ui, distinct, groups, note };
}

test('Distinct values counts the rows past the first page', opts, async () => {
  const ui = mountBig(250);
  await ui.distinct();
  assert.deepEqual(ui.groups(), [['b', '150'], ['a', '100']], 'all 250 rows, not the 100 on the page');
  assert.equal(ui.note(), null, 'every row is counted, so no partial note');
});

test('Distinct values stops at 5,000 rows and says so; the Group button goes back to the page', opts, async () => {
  const ui = mountBig(6000);
  await ui.distinct();
  assert.deepEqual(ui.groups(), [['b', '4,900'], ['a', '100']]);
  assert.equal(ui.note(), 'Groups the first 5,000 rows.');
  ui.click(ui.doc.querySelector('.qh-group-toggle'));
  await ui.flush();
  ui.click(ui.doc.querySelector('.qh-group-toggle'));
  await ui.flush();
  assert.equal(ui.note(), 'Groups the rows on this page only.');
});

test('Distinct values: the total line does not say "on this page" when it counts every row', opts, async () => {
  const ui = mountBig(250);
  await ui.distinct();
  const line = [...ui.doc.querySelectorAll('.qh-group-panel *')].map(e => e.textContent).find(t => /^250 rows/.test(t));
  assert.equal(line, '250 rows, 2 groups');
});
