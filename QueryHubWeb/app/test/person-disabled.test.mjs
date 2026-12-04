// The person picker and a disabled person (2026-12-04).
// The server refuses a grant to a disabled person: 409 `person_disabled`. The
// picker shows a "Disabled" tag for such a person everywhere. Where the save
// writes a per-person grant, `refuseDisabled` also stops the pick.
import test from 'node:test';
import assert from 'node:assert/strict';

import { page, web, jsdomOpts as opts } from './_mount.mjs';

const FILES = ['qh-data.jsx', 'qh-modal.jsx', 'qh-login.jsx', 'qh-editor.jsx', 'qh-panels.jsx',
  'qh-admin-data.jsx', 'qh-admin-effective.jsx', 'qh-admin-access.jsx'];
const SAY = 'This person is disabled. Enable the person first, then grant access.';
const PEOPLE = [
  { id: 'U0EXAMPLE001', handle: 'off.person', name: 'Off Person', initials: 'OP', enabled: false },
  { id: 'U0EXAMPLE002', handle: 'on.person', name: 'On Person', initials: 'NP', enabled: true },
];
const KNOWN_OFF = { principal: 'U0EXAMPLE005', known: true, name: 'Known Off', email: 'known.off@example.com', enabled: false, admin: false };
const NEW_ONE = { principal: 'U0EXAMPLE006', known: false, name: 'New One', email: 'new.one@example.com', enabled: false, admin: false };

function mount(over = {}) {
  const ui = page(FILES);
  const changes = [];
  const props = { people: PEOPLE, value: '', onChange: (v) => changes.push(v),
    resolve: () => Promise.resolve(null), ...over };
  let cur = props;
  const rerender = (o) => { cur = { ...cur, ...o }; ui.render(ui.React.createElement(ui.win.PersonPick, cur)); };
  rerender({});
  return { ...ui, changes, rerender };
}
const input = (ui) => ui.doc.querySelector('.qh-pcombo-in');
const type = (ui, text) => ui.React.act(() => {
  const el = input(ui);
  el.dispatchEvent(new ui.win.FocusEvent('focusin', { bubbles: true }));
  el.focus();
  Object.getOwnPropertyDescriptor(ui.win.HTMLInputElement.prototype, 'value').set.call(el, text);
  el.dispatchEvent(new ui.win.Event('input', { bubbles: true }));
});
const down = (ui, el) => ui.React.act(() => el.dispatchEvent(new ui.win.MouseEvent('mousedown', { bubbles: true, cancelable: true })));
const optOf = (ui, handle) => ui.all('.qh-pcombo-opt').find(b => b.textContent.includes(handle));

test('a disabled person shows a Disabled tag, an active person does not', opts, () => {
  const ui = mount();
  type(ui, '');
  assert.match(optOf(ui, 'off.person').textContent, /Disabled/);
  assert.doesNotMatch(optOf(ui, 'on.person').textContent, /Disabled/);
  assert.equal(optOf(ui, 'off.person').querySelectorAll('.qh-pcombo-off').length, 1);
});

test('with refuseDisabled a click and Enter do not pick a disabled person', opts, () => {
  const ui = mount({ refuseDisabled: true });
  type(ui, '');
  const off = optOf(ui, 'off.person');
  assert.equal(off.getAttribute('aria-disabled'), 'true');
  assert.equal(off.getAttribute('title'), SAY);
  assert.equal(optOf(ui, 'on.person').getAttribute('aria-disabled'), null);
  down(ui, off);
  assert.deepEqual(ui.changes, [], 'a click does nothing');
  // The disabled person is first in the list, so it is the highlighted option.
  ui.key(input(ui), 'Enter');
  assert.deepEqual(ui.changes, [], 'Enter does nothing');
  down(ui, optOf(ui, 'on.person'));
  assert.deepEqual(ui.changes, ['on.person'], 'an active person can still be picked');
});

test('without refuseDisabled a disabled person can still be picked', opts, () => {
  const ui = mount();
  type(ui, '');
  assert.equal(optOf(ui, 'off.person').getAttribute('aria-disabled'), null);
  down(ui, optOf(ui, 'off.person'));
  assert.deepEqual(ui.changes, ['off.person']);
});

test('a typed id that is a known disabled person is not offered for use', opts, () => {
  const ui = mount({ refuseDisabled: true });
  type(ui, 'U0EXAMPLE001');
  const use = ui.all('.qh-pcombo-opt').find(b => /Use “U0EXAMPLE001”/.test(b.textContent));
  assert.ok(use, 'the id row is drawn');
  down(ui, use);
  assert.deepEqual(ui.changes, []);
});

test('a value that is a known disabled person gets the is-bad note, only with refuseDisabled', opts, () => {
  const ui = mount({ refuseDisabled: true, value: 'off.person' });
  const note = ui.doc.querySelector('.qh-pcombo-note');
  assert.ok(note && note.classList.contains('is-bad'));
  assert.equal(note.textContent, SAY);
  ui.rerender({ refuseDisabled: false });
  assert.equal(ui.doc.querySelector('.qh-pcombo-note'), null);
});

test('a directory hit for a known disabled person is tagged and refused', opts, async () => {
  const ui = mount({ refuseDisabled: true, search: () => Promise.resolve({ people: [KNOWN_OFF, NEW_ONE], directory: 'ok' }) });
  type(ui, 'known');
  down(ui, ui.doc.querySelector('.qh-pcombo-find'));
  await ui.flush();
  const hits = ui.all('.qh-pcombo-hit');
  const off = hits.find(b => b.textContent.includes('Known Off'));
  const fresh = hits.find(b => b.textContent.includes('New One'));
  assert.match(off.textContent, /Disabled/);
  assert.equal(off.getAttribute('aria-disabled'), 'true');
  down(ui, off);
  assert.deepEqual(ui.changes, []);
  // `enabled: false` on a person who is not in QueryHub means "not added", not "disabled".
  assert.doesNotMatch(fresh.textContent, /Disabled/);
  assert.equal(fresh.getAttribute('aria-disabled'), null);
  down(ui, fresh);
  assert.deepEqual(ui.changes, ['U0EXAMPLE006']);
});

test('the bulk grant panel and the grant forms ask for refuseDisabled', () => {
  const person = web('qh-admin-person.jsx');
  const bulk = person.slice(person.indexOf('function BulkGrantPanel'));
  assert.match(bulk, /<PersonPick[^\n]*refuseDisabled/);
  // The refusal names the people and keeps the chips (setSubs is not called).
  const save = bulk.slice(bulk.indexOf('const save'), bulk.indexOf('return ('));
  assert.match(save, /person_disabled/);
  assert.doesNotMatch(save.slice(save.indexOf('.catch')), /setSubs/);
  const acc = web('qh-admin-access.jsx');
  const withProp = [...acc.matchAll(/<PersonPick[^\n]*refuseDisabled/g)].length;
  assert.equal(withProp, 4, 'access editor, grant form, every-server form, add person');
});

test('the mock refuses a grant to a disabled person with 409 person_disabled', () => {
  const mock = web('qh-api-mock.jsx');
  const at = mock.indexOf('adminAddGrant: (b)');
  const body = mock.slice(at, mock.indexOf('const dbs =', at));
  assert.match(body, /p\.enabled === false/);
  assert.match(body, /409, 'person_disabled'/);
  assert.match(body, /disabled: offs\.map/);
  assert.ok(body.includes(SAY));
  assert.ok(body.includes("These people are disabled: '"));
  // A mock person exists that is disabled. The OSS export renames the mock
  // personas, so the test does not name one.
  assert.match(mock, /\{ id: 'u_\w+', handle: '[\w.]+', name: '[^']+', initials: '[A-Z]+', enabled: false \}/);
});

test('admin-only and grant-only rows are not disabled people, as on the server', opts, async () => {
  // `GET /admin/people` lists these with `enabled: false`. The server allows a
  // grant to them: only a requester row with enabled false is refused.
  const people = [
    { id: 'U0EXAMPLE007', handle: 'grant.only', name: 'Grant Only', initials: 'GO', enabled: false, kind: 'grant_only' },
    { id: 'U0EXAMPLE008', handle: 'admin.only', name: 'Admin Only', initials: 'AO', enabled: false, kind: 'admin' },
    { id: 'U0EXAMPLE009', handle: 'req.off', name: 'Req Off', initials: 'RO', enabled: false, kind: 'requester' },
  ];
  const adminHit = { principal: 'U0EXAMPLE010', known: true, name: 'Admin Hit', email: 'admin.hit@example.com', enabled: false, admin: true };
  const ui = mount({ people, refuseDisabled: true, search: () => Promise.resolve({ people: [adminHit], directory: 'ok' }) });
  type(ui, '');
  for (const h of ['grant.only', 'admin.only']) {
    assert.doesNotMatch(optOf(ui, h).textContent, /Disabled/, h);
    assert.equal(optOf(ui, h).getAttribute('aria-disabled'), null, h);
  }
  assert.equal(optOf(ui, 'req.off').getAttribute('aria-disabled'), 'true');
  down(ui, optOf(ui, 'grant.only'));
  assert.deepEqual(ui.changes, ['grant.only']);
  type(ui, 'admin hit');
  down(ui, ui.doc.querySelector('.qh-pcombo-find'));
  await ui.flush();
  const hit = ui.all('.qh-pcombo-hit').find(b => b.textContent.includes('Admin Hit'));
  assert.equal(hit.getAttribute('aria-disabled'), null);
  assert.doesNotMatch(hit.textContent, /Disabled/);
});

test('one disabled person in the bulk panel is named in the error', () => {
  const person = web('qh-admin-person.jsx');
  const bulk = person.slice(person.indexOf('function BulkGrantPanel'));
  const save = bulk.slice(bulk.indexOf('const save'), bulk.indexOf('return ('));
  assert.ok(save.includes("names[0] + ' is disabled. Enable the person first, then grant access.'"));
});
