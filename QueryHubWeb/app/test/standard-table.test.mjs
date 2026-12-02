// The standard table (2026-12-02): column filters and sort, one implementation.
//
//   * The pure rules: text and value filters, accents and case, several values
//     in one cell, the sort keys, empty cells last, the stable order, the value
//     list with counts, and the three-click sort cycle.
//   * Mounted (jsdom): a table sorts on a header click, filters on a text box,
//     picks values from the list, says how many rows pass, and clears.
//   * The audit log: every column filter and the sort go to the server, Kind
//     shares its state with the Kind chips, a sort that is not by time pages by
//     offset and drops the day headers.
import test from 'node:test';
import assert from 'node:assert/strict';

import { bareWindow, loadInto } from './_load.mjs';
import { page, jsdomOpts, web } from './_mount.mjs';

const pure = loadInto(bareWindow(), 'qh-data.jsx', 'qh-table.jsx');

const ROWS = [
  { id: 1, name: 'Zeynep Example', team: ['payments', 'data'], tier: 'RW', ends: '2026-12-10T00:00:00Z', runs: 4 },
  { id: 2, name: 'ali example', team: ['backend'], tier: 'RO', ends: null, runs: 12 },
  // Escapes, because the OSS export refuses these letters in source text.
  // The dotless i (\u0131) checks that the filter folds it to a plain i.
  { id: 3, name: '\u00C7a\u011Fr\u0131 Example', team: [], tier: 'RO', ends: '2026-12-03T00:00:00Z', runs: null },
  { id: 4, name: 'Berk Example', team: ['data'], tier: 'DDL', ends: '2026-12-20T00:00:00Z', runs: 7 },
];
const COLS = [
  { key: 'name', label: 'Person', filter: 'text', sort: 'text', value: r => r.name },
  { key: 'team', label: 'Teams', filter: 'values', sort: 'text', text: r => r.team },
  { key: 'tier', label: 'Tier', filter: 'values', sort: 'text', value: r => r.tier },
  { key: 'ends', label: 'Ends', sort: 'date', value: r => r.ends },
  { key: 'runs', label: 'Runs', sort: 'number', value: r => r.runs },
  { key: 'acts', label: '' },
];
const ids = (rows) => rows.map(r => r.id);
const apply = (filters, sort) => ids(pure.qhTableApply(ROWS, COLS, { filters: filters || {}, sort: sort || null }));

// ---------- pure rules ----------

test('a text filter ignores case and accents', () => {
  assert.deepEqual(apply({ name: { text: 'CAGRI' } }), [3]);
  assert.deepEqual(apply({ name: { text: 'example' } }), [1, 2, 3, 4]);
  assert.deepEqual(apply({ name: { text: '  ' } }), [1, 2, 3, 4], 'blank text is no filter');
});

test('a value filter reads every value of a cell', () => {
  assert.deepEqual(apply({ team: { picked: ['data'] } }), [1, 4]);
  assert.deepEqual(apply({ team: { text: 'pay' } }), [1]);
  assert.deepEqual(apply({ team: { text: 'a', picked: ['backend'] } }), [2], 'text and picks both apply');
  assert.deepEqual(apply({ team: { picked: ['data'] }, tier: { picked: ['DDL'] } }), [4], 'columns combine with AND');
});

test('an empty cell passes no filter', () => {
  assert.deepEqual(apply({ team: { text: 'a' } }), [1, 2, 4]);
});

test('sorts: text A to Z, numbers and dates, empty cells last both ways, stable', () => {
  assert.deepEqual(apply(null, { key: 'name', dir: 'asc' }), [2, 4, 3, 1]);
  assert.deepEqual(apply(null, { key: 'runs', dir: 'desc' }), [2, 4, 1, 3]);
  assert.deepEqual(apply(null, { key: 'runs', dir: 'asc' }), [1, 4, 2, 3]);
  assert.deepEqual(apply(null, { key: 'ends', dir: 'asc' }), [3, 1, 4, 2]);
  assert.deepEqual(apply(null, { key: 'tier', dir: 'asc' }), [4, 2, 3, 1], 'equal keys keep the order of the screen');
  assert.deepEqual(apply(null, { key: 'acts', dir: 'asc' }), [1, 2, 3, 4], 'a column with no sort does not sort');
});

test('the value list counts the rows that the other filters keep', () => {
  const opts = pure.qhTableOptions(ROWS, COLS, { filters: { tier: { picked: ['RO'] } } }, 'team');
  assert.deepEqual(opts, [{ value: 'backend', label: 'backend', n: 1 }]);
  const all = pure.qhTableOptions(ROWS, COLS, { filters: {} }, 'team');
  assert.deepEqual(all.map(o => o.value + ':' + o.n), ['backend:1', 'data:2', 'payments:1']);
  const kept = pure.qhTableOptions(ROWS, COLS, { filters: { team: { picked: ['gone'] } } }, 'team');
  assert.ok(kept.some(o => o.value === 'gone' && o.n === 0), 'a picked value stays in the list');
  const fixed = [{ value: 'x', label: 'X', n: 9 }];
  assert.equal(pure.qhTableOptions(ROWS, [{ key: 'k', filter: 'values', options: fixed }], {}, 'k'), fixed);
});

test('three clicks: first direction, the other, then the order of the screen', () => {
  const text = COLS[0], num = COLS[4];
  let s = pure.qhTableNextSort(null, text, null);
  assert.deepEqual(s, { key: 'name', dir: 'asc' });
  s = pure.qhTableNextSort(s, text, null);
  assert.deepEqual(s, { key: 'name', dir: 'desc' });
  assert.equal(pure.qhTableNextSort(s, text, null), null);
  assert.deepEqual(pure.qhTableNextSort(null, num, null), { key: 'runs', dir: 'desc' }, 'numbers start largest first');
  const def = { key: 'ends', dir: 'desc' };
  assert.deepEqual(pure.qhTableNextSort(def, COLS[3], def), { key: 'ends', dir: 'asc' });
  assert.deepEqual(pure.qhTableNextSort({ key: 'ends', dir: 'asc' }, COLS[3], def), def, 'the default column only flips');
  assert.deepEqual(pure.qhTableNextSort({ key: 'name', dir: 'desc' }, text, def), def, 'the third click restores the default sort');
});

// ---------- mounted ----------

function Demo({ win }) {
  const t = win.useQhTable(COLS);
  const view = t.apply(ROWS);
  return win.React.createElement('div', null,
    win.React.createElement(win.QhTableNote, { t, shown: view.length, total: ROWS.length, noun: 'people' }),
    win.React.createElement('table', { className: 'qh-atable' },
      win.React.createElement(win.QhTableHead, { t, rows: ROWS }),
      win.React.createElement('tbody', null,
        view.length ? view.map(r => win.React.createElement('tr', { key: r.id, 'data-id': r.id }, win.React.createElement('td', null, r.name)))
          : win.React.createElement(win.QhTableNoMatch, { t, colSpan: COLS.length }))));
}

function typeInto(p, el, value) {
  const set = Object.getOwnPropertyDescriptor(p.win.HTMLInputElement.prototype, 'value').set;
  return p.React.act(() => { set.call(el, value); el.dispatchEvent(new p.win.Event('input', { bubbles: true })); });
}
const shown = (p) => p.all('tbody tr[data-id]').map(tr => Number(tr.dataset.id));

test('mounted: a header sorts, a text box filters, the note counts and clears', jsdomOpts, async () => {
  const p = page(['qh-data.jsx', 'qh-table.jsx']);
  await p.render(p.React.createElement(Demo, { win: p.win }));
  const heads = p.all('thead .qh-st-hr th');
  assert.equal(heads.length, 6);
  assert.equal(heads[0].getAttribute('aria-sort'), 'none');
  assert.equal(heads[5].getAttribute('aria-sort'), null, 'the actions column does not sort');
  await p.click(heads[0].querySelector('button'));
  assert.deepEqual(shown(p), [2, 4, 3, 1]);
  assert.equal(p.all('thead .qh-st-hr th')[0].getAttribute('aria-sort'), 'ascending');
  await p.click(p.all('thead .qh-st-hr th')[0].querySelector('button'));
  assert.equal(p.all('thead .qh-st-hr th')[0].getAttribute('aria-sort'), 'descending');
  await p.click(p.all('thead .qh-st-hr th')[0].querySelector('button'));
  assert.deepEqual(shown(p), [1, 2, 3, 4], 'the third click restores the order');

  const boxes = p.all('thead .qh-st-fr input');
  assert.equal(boxes.length, 3, 'one box per filtered column');
  assert.equal(p.all('thead .qh-st-fr td')[3].children.length, 0, 'a column with no filter has an empty cell');
  await typeInto(p, boxes[0], 'berk');
  assert.deepEqual(shown(p), [4]);
  assert.match(p.doc.querySelector('.qh-st-note').textContent, /^1 of 4 people pass the column filters\./);
  await typeInto(p, boxes[0], 'nobody');
  assert.match(p.doc.querySelector('.qh-st-nomatch').textContent, /No rows pass the column filters/);
  await p.click([...p.doc.querySelectorAll('.qh-st-nomatch button')][0]);
  assert.deepEqual(shown(p), [1, 2, 3, 4]);
  assert.equal(p.doc.querySelector('.qh-st-note'), null);
});

test('mounted: the value list picks values and shows counts', jsdomOpts, async () => {
  const p = page(['qh-data.jsx', 'qh-table.jsx']);
  await p.render(p.React.createElement(Demo, { win: p.win }));
  const open = p.all('.qh-st-open')[0];
  assert.equal(open.getAttribute('aria-expanded'), 'false');
  await p.click(open);
  const pop = p.doc.querySelector('.qh-st-pop');
  assert.ok(pop && pop.parentElement === p.doc.body, 'the list is a portal on body');
  const opts = [...pop.querySelectorAll('.qh-st-opt')].map(o => o.textContent);
  assert.deepEqual(opts, ['backend1', 'data2', 'payments1']);
  await p.click(pop.querySelectorAll('input[type=checkbox]')[1]);
  assert.deepEqual(shown(p), [1, 4]);
  assert.equal(p.doc.querySelector('.qh-st-combo').classList.contains('is-picked'), true);
  assert.equal(p.doc.querySelector('.qh-st-combo input').getAttribute('placeholder'), 'data');
  assert.equal(p.doc.querySelector('.qh-st-n').textContent, '1');
});

// ---------- the audit log ----------

function auditApi(calls) {
  const facets = { categories: { requests: 5, access: 2 }, effects: {}, actorKinds: { person: 7 }, outcomes: { failed: 0 },
    actions: [{ action: 'approved', label: 'Approved', n: 4 }, { action: 'grant_added', label: 'Grant added', n: 2 }] };
  const row = (id, day) => ({ id, time: '2026-11-' + day + 'T10:00:00Z', actor: { kind: 'person', handle: 'U0EXAMPLE001', name: 'Dana Example' },
    action: 'approved', actionLabel: 'Approved', category: 'requests', effect: 'decided', classified: true, outcome: null, target: null, detail: {}, request: null });
  return {
    adminAuditInsight: () => Promise.resolve({ insights: [] }),
    adminAuditSearch: (p) => {
      calls.push(p);
      const offsetMode = p.sort && p.sort !== 'time';
      return Promise.resolve({ rows: [row(9, '20'), row(8, '19')], cursor: offsetMode ? null : 8, nextOffset: offsetMode ? 2 : null,
        matched: 7, total: 7, grandTotal: 7, searchTotal: 7, facets, actionTypes: { total: 2, unclassified: 0 }, exclusions: [] });
    },
  };
}

async function mountAudit() {
  const calls = [];
  const p = page(['qh-data.jsx', 'qh-admin-access.jsx', 'qh-admin-insights.jsx', 'qh-table.jsx', 'qh-admin-audit.jsx'],
    { prep: (win) => { win.qhApi = auditApi(calls); } });
  await p.render(p.React.createElement(p.win.AuditView, { st: { pushToast: () => {} } }));
  await p.flush();
  return { p, calls };
}
const wait = (ms) => new Promise(r => setTimeout(r, ms));

test('audit: the header sorts on the server and a non-time sort pages by offset', jsdomOpts, async () => {
  const { p, calls } = await mountAudit();
  assert.equal(calls.length, 1);
  assert.equal(calls[0].sort, undefined, 'the default sort sends nothing');
  assert.equal(p.all('.qh-audday-h').length, 2, 'a time sort keeps the day headers');
  const who = p.all('.qh-audhead .qh-st-sort').find(b => b.textContent === 'Who');
  await p.click(who);
  await p.flush();
  const last = calls[calls.length - 1];
  assert.equal(last.sort, 'who');
  assert.equal(last.dir, 'asc');
  assert.equal(p.all('.qh-audday-h').length, 0, 'another sort drops the day headers');
  assert.equal(p.all('.qh-auddate').length, 2, 'and puts the day in the time cell');
  await p.click(p.all('button').find(b => /^Load more/.test(b.textContent)));
  await p.flush();
  assert.equal(calls[calls.length - 1].offset, 2);
  assert.equal(calls[calls.length - 1].cursor, undefined);
});

test('audit: text boxes, picks and Kind go to the server, and Kind is the chips', jsdomOpts, async () => {
  const { p, calls } = await mountAudit();
  const boxes = p.all('.qh-audfilt input');
  assert.equal(boxes.length, 6, 'Kind, Action, Target, Details, Who and Request filter. Time does not.');
  await typeInto(p, boxes[4], 'Dana');
  await p.React.act(() => wait(320));
  await p.flush();
  assert.deepEqual(calls[calls.length - 1].cols, { who: 'Dana' });

  await p.click(p.all('.qh-audfilt .qh-st-open')[1]);
  const pop = p.doc.querySelector('.qh-st-pop');
  assert.deepEqual([...pop.querySelectorAll('.qh-st-optl')].map(x => x.textContent), ['Approved', 'Grant added']);
  await p.click(pop.querySelectorAll('input[type=checkbox]')[1]);
  await p.flush();
  assert.deepEqual(calls[calls.length - 1].actions, ['grant_added']);

  const chip = p.all('.qh-audfilters .qh-chip').find(b => b.textContent.startsWith('Access'));
  await p.click(chip);
  await p.flush();
  assert.deepEqual(calls[calls.length - 1].categories, ['access']);
  assert.equal(p.all('.qh-audfilt .qh-st-n')[0].textContent, '1', 'the Kind filter shows the chip pick');

  await typeInto(p, boxes[0], 'zzz');
  await p.flush();
  const n = calls.length;
  assert.match(p.doc.querySelector('.qh-audlist').textContent, /No rows pass the column filters/);
  assert.equal(calls.length, n, 'a Kind text that names no kind makes no call');
});

test('audit: the list sets --aud-head-h to the measured height of the header block', jsdomOpts, async () => {
  const calls = [];
  const p = page(['qh-data.jsx', 'qh-admin-access.jsx', 'qh-admin-insights.jsx', 'qh-table.jsx', 'qh-admin-audit.jsx'],
    { prep: (win) => {
      win.qhApi = auditApi(calls);
      const real = win.HTMLElement.prototype.getBoundingClientRect;
      win.HTMLElement.prototype.getBoundingClientRect = function () {
        return this.classList && this.classList.contains('qh-audthead') ? { top: 0, left: 0, width: 800, height: 57.6, right: 800, bottom: 57.6 } : real.call(this);
      };
    } });
  await p.render(p.React.createElement(p.win.AuditView, { st: { pushToast: () => {} } }));
  await p.flush();
  assert.equal(p.doc.querySelector('.qh-audlist').style.getPropertyValue('--aud-head-h'), '58px');
});

test('audit: the server reads every column filter (source contract)', () => {
  const src = web('qh-admin-audit.jsx');
  assert.match(src, /useQhTable\(qhAuditCols\(/);
  assert.match(src, /server: true, defaultSort: \{ key: 'time', dir: 'desc' \}/);
});
