// The person's row limit on the person page (2026-12-07).
// A super-admin sets, changes and removes it. Another admin reads it only.
// The line says the default when the person has no limit of their own.
import test from 'node:test';
import assert from 'node:assert/strict';

import { page, jsdomOpts as opts } from './_mount.mjs';

const FILES = ['qh-data.jsx', 'qh-modal.jsx', 'qh-panels.jsx', 'qh-admin-data.jsx', 'qh-admin-access.jsx', 'qh-admin-person.jsx'];
const PERSON = { id: 'U0EXAMPLE002', handle: 'casey.lin', name: 'Casey Lin', initials: 'CL' };
const AHEAD = new Date(Date.now() + 40 * 86400000).toISOString();
const NONE = { rowLimitOverride: null, rowLimitDefault: 5000, rowLimitMax: 1000000 };
const HELD = { rowLimitOverride: { maxRows: 50000, expiresAt: AHEAD, reason: 'Quarterly export' }, rowLimitDefault: 5000, rowLimitMax: 1000000 };

function mount(eff, canWrite, st = {}) {
  const ui = page(FILES);
  const saved = [];
  ui.render(ui.React.createElement(ui.win.RowLimitBlock,
    { st, person: PERSON, eff, canWrite, onSaved: (r) => saved.push(r) }));
  return { ...ui, saved };
}
const btn = (ui, text) => ui.all('button').find(b => b.textContent.trim() === text);
const typeIn = (ui, el, text) => ui.React.act(() => {
  Object.getOwnPropertyDescriptor(ui.win.HTMLInputElement.prototype, 'value').set.call(el, text);
  el.dispatchEvent(new ui.win.Event('input', { bubbles: true }));
});

test('the line names the default, or the limit and its end', opts, () => {
  const { win } = page(FILES);
  assert.equal(win.qhRowLimitSay(NONE), '5,000 rows (default)');
  assert.match(win.qhRowLimitSay(HELD), /^50,000 rows until \d{1,2} [A-Z][a-z]{2,3} \d{4}$/);
  assert.equal(win.qhRowLimitSay({ ...HELD, rowLimitOverride: { maxRows: 50000, expiresAt: null } }), '50,000 rows, no end date');
  assert.equal(win.qhRowLimitSay({}), 'Default', 'an older server sends no default');
});

test('the form opens on 90 days and refuses what the server refuses', opts, () => {
  const { win } = page(FILES);
  const f = win.qhRowLimitForm(null);
  assert.equal(f.ttl, '90');
  assert.ok(win.qhRowLimitWhy(f, 5000, 1000000), 'empty');
  assert.ok(win.qhRowLimitWhy({ ...f, rows: '5000' }, 5000, 1000000), 'at the default');
  assert.ok(win.qhRowLimitWhy({ ...f, rows: '1000001' }, 5000, 1000000), 'above the ceiling');
  assert.equal(win.qhRowLimitWhy({ ...f, rows: '50000' }, 5000, 1000000), null);
  const g = win.qhRowLimitForm(HELD.rowLimitOverride);
  assert.equal(g.rows, '50000');
  assert.equal(g.ttl, 'date');
  assert.equal(g.reason, 'Quarterly export');
});

test('a non-super admin sees the limit and no controls', opts, () => {
  const ui = mount(HELD, false);
  assert.match(ui.doc.body.textContent, /50,000 rows until/);
  assert.match(ui.doc.body.textContent, /Default5,000 rows/);
  assert.equal(btn(ui, 'Change row limit'), undefined);
  assert.equal(btn(ui, 'Remove row limit'), undefined);
});

test('a super-admin sets a limit with a 90-day end', opts, async () => {
  const calls = [];
  const st = { setRowLimit: (id, b) => { calls.push([id, b]); return Promise.resolve({ ...HELD }); } };
  const ui = mount(NONE, true, st);
  assert.match(ui.doc.body.textContent, /5,000 rows \(default\)/);
  assert.equal(btn(ui, 'Remove row limit'), undefined, 'nothing to remove');
  ui.click(btn(ui, 'Set a row limit'));
  const save = btn(ui, 'Save row limit');
  assert.equal(save.disabled, true);
  typeIn(ui, ui.doc.querySelector('input[aria-label="Rows"]'), '50000');
  assert.equal(btn(ui, 'Save row limit').disabled, false);
  ui.click(btn(ui, 'Save row limit'));
  await ui.flush();
  assert.equal(calls.length, 1);
  const [id, body] = calls[0];
  assert.equal(id, PERSON.id);
  assert.equal(body.maxRows, 50000);
  assert.equal(body.reason, null);
  const days = (new Date(body.expiresAt).getTime() - Date.now()) / 86400000;
  assert.ok(days > 89 && days < 91, 'ends in 90 days');
  assert.equal(ui.saved.length, 1);
});

test('remove asks first, then calls the server', opts, async () => {
  const calls = [];
  const st = { clearRowLimit: (id) => { calls.push(id); return Promise.resolve({ ...NONE }); } };
  const ui = mount(HELD, true, st);
  ui.click(btn(ui, 'Remove row limit'));
  assert.equal(calls.length, 0, 'the first click only asks');
  assert.match(ui.doc.querySelector('.qh-revokeconfirm').textContent, /default, 5,000 rows/);
  ui.click(ui.doc.querySelector('.qh-revokeconfirm .qh-btn-danger'));
  await ui.flush();
  assert.deepEqual(calls, [PERSON.id]);
});

test('a refusal shows the server sentence and keeps the form open', opts, async () => {
  const st = { setRowLimit: () => Promise.reject(Object.assign(new Error('maxRows can be at most 1,000,000.'), { status: 400 })) };
  const ui = mount(NONE, true, st);
  ui.click(btn(ui, 'Set a row limit'));
  typeIn(ui, ui.doc.querySelector('input[aria-label="Rows"]'), '60000');
  ui.click(btn(ui, 'Save row limit'));
  await ui.flush();
  assert.match(ui.doc.querySelector('.qh-bulk-err').textContent, /at most 1,000,000/);
  assert.ok(btn(ui, 'Save row limit'), 'the form stays open');
});
