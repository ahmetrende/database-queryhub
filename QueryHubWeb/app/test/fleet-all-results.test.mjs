// Fleet run results as one table (2026-12-05): "By database | All results" on the
// fleet run page, the combined grid (server, database, then the union of the
// result columns) and the Export menu (one file, or one file per database in a
// ZIP). FleetRunPage and its helpers are cut out of qh-app.jsx and mounted for
// real (jsdom), with the real helpers from qh-data.jsx.
import test from 'node:test';
import assert from 'node:assert/strict';

import { page, sliceFunction, jsdomOpts as opts } from './_mount.mjs';
import { bareWindow, loadInto } from './_load.mjs';

const ITEM = (n, state, over = {}) => ({
  queryId: String(100 + n), position: n, connectionId: 'example-' + n, databaseId: 'db' + n,
  state, status: { ok: 'done', failed: 'failed', not_run: 'rejected' }[state],
  rowCount: state === 'ok' ? 2 : null, runMs: 100, detail: state === 'failed' ? 'relation "orders" does not exist' : null, ...over,
});
const RUN = {
  bundleId: '7', kind: 'fleet', onFailure: 'continue', submittedAt: null, justification: null, sql: 'SELECT * FROM orders',
  items: [ITEM(1, 'ok'), ITEM(2, 'ok'), ITEM(3, 'failed')],
};
const GRID = {
  bundleId: '7', statement: 1, cols: ['server', 'database', 'status', 'region'], offset: 0, limit: 500, total: 3,
  differentColumns: 1,
  rows: [
    { server: 'example-1', database: 'db1', status: 'open', region: null },
    { server: 'example-1', database: 'db1', status: 'closed', region: null },
    { server: 'example-2', database: 'db2', status: 'open', region: 'eu' },
  ],
  items: [{ queryId: '101', server: 'example-1', database: 'db1', rows: 2 }, { queryId: '102', server: 'example-2', database: 'db2', rows: 1 }],
  leftOut: [{ queryId: '104', server: 'example-4', database: 'db4', reason: 'expired' }],
};

function mount(run, grid, more = {}) {
  const ui = page(['qh-data.jsx', 'qh-modal.jsx', 'qh-login.jsx', 'qh-editor.jsx', 'qh-panels.jsx']);
  const w = ui.win;
  w.useState = ui.React.useState;
  w.useEffect = ui.React.useEffect;
  w.QH_BUNDLE_POLL_MS = 15;
  w.QH_FLEET_PAGE_ROWS = 500;
  const asked = [], fetched = [], clicked = [];
  w.qhApi = {
    bundle: () => Promise.resolve(run),
    bundleResults: (id, o) => { asked.push([id, o.offset, o.limit]); return Promise.resolve(typeof grid === 'function' ? grid(o) : grid); },
    bundleResultsUrl: (id, shape, format) => '/api/bundles/' + id + '/results.' + shape + '.' + format,
  };
  w.qhDownloadResultFile = (url, name) => { fetched.push([url, name]); return Promise.resolve(more.download || { ok: true }); };
  const realCreate = w.document.createElement.bind(w.document);
  w.document.createElement = (tag, o) => {
    const el = realCreate(tag, o);
    if (String(tag).toLowerCase() === 'a') el.click = () => clicked.push(el.getAttribute('href'));
    return el;
  };
  for (const name of ['qhFleetCols', 'qhFleetFormats', 'FleetExportMenu', 'FleetAllResults']) sliceFunction('qh-app.jsx', name, w);
  const Page = sliceFunction('qh-app.jsx', 'FleetRunPage', w);
  ui.render(ui.React.createElement(Page, { bundleId: '7', onOpenItem: () => {}, onKind: () => {} }));
  return { ...ui, asked, fetched, clicked };
}
const btn = (ui, text) => ui.all('button').find(b => b.textContent.trim() === text);

test('the switch shows only on a fleet run with at least one result', opts, async () => {
  const fleet = mount(RUN, GRID);
  await fleet.flush();
  assert.ok(btn(fleet, 'By database'));
  assert.equal(btn(fleet, 'By database').getAttribute('aria-pressed'), 'true');
  assert.ok(fleet.doc.querySelector('.qh-fleetx'), 'the Export menu is there');
  // A Slack batch has a different query per item: no combined table.
  const batch = mount({ ...RUN, kind: 'batch' }, GRID);
  await batch.flush();
  assert.equal(btn(batch, 'All results'), undefined);
  assert.equal(batch.doc.querySelector('.qh-fleetx'), null);
  // No database returned yet: nothing to combine.
  const none = mount({ ...RUN, items: [ITEM(1, 'failed'), ITEM(2, 'not_run')] }, GRID);
  await none.flush();
  assert.equal(btn(none, 'All results'), undefined);
  assert.equal(fleet.asked.length + batch.asked.length + none.asked.length, 0, 'the grid is read only when it is shown');
});

test('All results shows one table: server, database, then the union, with NULL for a missing cell', opts, async () => {
  const ui = mount(RUN, GRID);
  await ui.flush();
  ui.click(btn(ui, 'All results'));
  await ui.flush();
  assert.deepEqual(ui.asked, [['7', 0, 500]]);
  assert.deepEqual(ui.all('.qh-fleetall-table th').map(th => th.textContent), ['server', 'database', 'status', 'region']);
  const rows = ui.all('.qh-fleetall-table tbody tr');
  assert.equal(rows.length, 3);
  const nul = rows[0].querySelectorAll('td')[3];
  assert.equal(nul.textContent, 'NULL');
  assert.ok(nul.classList.contains('qh-fleetall-null'));
  assert.equal(rows[2].querySelectorAll('td')[3].textContent, 'eu');
  const notes = ui.all('.qh-fleetall-note').map(n => n.textContent);
  assert.deepEqual(notes, [
    'Not in this table: example-4 / db4 (the result file expired).',
    '1 database returned different columns. Missing cells show NULL.',
  ]);
  assert.equal(ui.doc.querySelector('.qh-fleetall-foot [role="status"]').textContent,
    'Rows 1 to 3 of 3 from 2 databases. PII columns stay masked.');
  // The failure stays named above the grid. The item table and its chips go.
  assert.equal(ui.all('.qh-bpage-fail').length, 1);
  assert.equal(ui.doc.querySelector('.qh-bpage-chips'), null);
  assert.equal(ui.doc.querySelector('.qh-bpage-table:not(.qh-fleetall-table)'), null);
  ui.click(btn(ui, 'By database'));
  assert.equal(ui.doc.querySelector('.qh-fleetall-table'), null);
  assert.ok(ui.doc.querySelector('.qh-bpage-chips'));
});

test('a long result pages by 500 rows', opts, async () => {
  const page500 = (o) => ({ ...GRID, total: 1200, offset: o.offset, differentColumns: 0, leftOut: [],
    rows: Array.from({ length: o.offset >= 1000 ? 200 : 500 }, (_, i) => ({ server: 'example-1', database: 'db1', status: String(o.offset + i), region: 'x' })) });
  const ui = mount(RUN, page500);
  await ui.flush();
  ui.click(btn(ui, 'All results'));
  await ui.flush();
  assert.equal(btn(ui, 'Previous').disabled, true);
  ui.click(btn(ui, 'Next'));
  await ui.flush();
  ui.click(btn(ui, 'Next'));
  await ui.flush();
  assert.deepEqual(ui.asked.map(a => a[1]), [0, 500, 1000]);
  assert.equal(btn(ui, 'Next').disabled, true);
  assert.match(ui.doc.querySelector('.qh-fleetall-foot [role="status"]').textContent, /^Rows 1,001 to 1,200 of 1,200 /);
});

test('the grid goes back to the last page when its total shrinks under the open page', opts, async () => {
  let total = 1200;
  const grid = (o) => ({ ...GRID, total, offset: o.offset, differentColumns: 0, leftOut: [],
    rows: Array.from({ length: Math.max(0, Math.min(500, total - o.offset)) }, (_, i) => ({ server: 'example-1', database: 'db1', status: String(o.offset + i), region: 'x' })) });
  const ui = mount(RUN, grid);
  await ui.flush();
  ui.click(btn(ui, 'All results'));
  await ui.flush();
  ui.click(btn(ui, 'Next'));
  await ui.flush();
  // A result expires: the next read has 700 rows, so the page at offset 1000 is past the end.
  total = 700;
  ui.click(btn(ui, 'Next'));
  await ui.flush();
  await ui.flush();
  const status = ui.doc.querySelector('.qh-fleetall-foot [role="status"]').textContent;
  assert.doesNotMatch(status, /1,001 to 1,000/, 'no empty page past the end');
  assert.match(status, /^Rows 501 to 700 of 700 /);
  assert.equal(ui.all('.qh-fleetall-table tbody tr').length, 200);
});

test('a grid read error shows the server message', opts, async () => {
  const ui = mount(RUN, null);
  ui.win.qhApi.bundleResults = () => Promise.reject(new Error('No such bundle.'));
  await ui.flush();
  ui.click(btn(ui, 'All results'));
  await ui.flush();
  assert.equal(ui.doc.querySelector('.qh-fleetall-table'), null);
  assert.equal(ui.doc.querySelector('.qh-bpage-err span').textContent, 'No such bundle.');
});

test('Export lists seven formats as one file and a ZIP with a format choice', opts, async () => {
  const ui = mount(RUN, GRID);
  await ui.flush();
  ui.click(ui.doc.querySelector('.qh-fleetx > button'));
  const items = ui.all('.qh-fleetx-item').map(b => b.textContent);
  assert.deepEqual(items, ['CSV.csv', 'CSV for Excel.csv', 'TSV.tsv', 'Excel.xlsx', 'JSON.json', 'Markdown.md', 'SQL INSERT.sql']);
  assert.deepEqual(ui.all('.qh-fleetx-h').map(h => h.textContent), ['All results as one file', 'One file per database']);
  assert.equal(ui.doc.querySelector('.qh-fleetx-hint').textContent, 'File names: server__database.csv');
  // One combined file goes through fetch, so a refusal shows as a message.
  ui.click(ui.all('.qh-fleetx-item').find(b => b.textContent.startsWith('TSV')));
  await ui.flush();
  assert.equal(ui.doc.querySelector('.qh-fleetx-menu'), null, 'a choice closes the menu');
  assert.deepEqual(ui.fetched, [['/api/bundles/7/results.combined.tsv', 'queryhub_bundle_7.tsv']]);
  assert.equal(ui.doc.querySelector('.qh-bpage-note').textContent, 'Downloaded all results as TSV.');
  assert.deepEqual(ui.clicked, []);
});

test('a ZIP of CSV files is a plain link, any other ZIP goes through fetch', opts, async () => {
  const ui = mount(RUN, GRID, { download: { ok: false, message: 'This result has 1,200,000 rows. The limit is 1,000,000.' } });
  await ui.flush();
  ui.click(ui.doc.querySelector('.qh-fleetx > button'));
  ui.click(btn(ui, 'Download ZIP'));
  await ui.flush();
  assert.deepEqual(ui.clicked, ['/api/bundles/7/results.zip.csv']);
  assert.deepEqual(ui.fetched, []);
  assert.equal(ui.doc.querySelector('.qh-bpage-note').textContent, 'Downloading one CSV file per database (ZIP)…');
  ui.click(ui.doc.querySelector('.qh-fleetx > button'));
  const sel = ui.doc.querySelector('.qh-fleetx-fmt');
  const set = Object.getOwnPropertyDescriptor(ui.win.HTMLSelectElement.prototype, 'value').set;
  ui.React.act(() => { set.call(sel, 'xlsx'); sel.dispatchEvent(new ui.win.Event('change', { bubbles: true })); });
  assert.equal(ui.doc.querySelector('.qh-fleetx-hint').textContent, 'File names: server__database.xlsx');
  ui.click(btn(ui, 'Download ZIP'));
  await ui.flush();
  assert.deepEqual(ui.fetched, [['/api/bundles/7/results.zip.xlsx', 'queryhub_bundle_7_xlsx.zip']]);
  assert.equal(ui.doc.querySelector('.qh-bpage-note').textContent, 'This result has 1,200,000 rows. The limit is 1,000,000.');
});

test('bundleResultsUrl names the combined file by its extension and the ZIP by format', () => {
  const api = loadInto(bareWindow(), 'qh-api.jsx').qhApi;
  const base = api.resultCsvUrl(7).replace(/\/queries\/7\/result\.csv$/, '');
  assert.equal(api.bundleResultsUrl(7, 'combined', 'tsv'), base + '/bundles/7/results.tsv?format=tsv');
  assert.equal(api.bundleResultsUrl(7, 'combined', 'csv-bom'), base + '/bundles/7/results.csv?format=csv-bom');
  assert.equal(api.bundleResultsUrl(7, 'combined', 'xlsx'), base + '/bundles/7/results.xlsx?format=xlsx');
  assert.equal(api.bundleResultsUrl(7, 'zip', 'json'), base + '/bundles/7/results.zip?format=json');
});
