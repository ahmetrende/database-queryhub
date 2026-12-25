// Grants, layout A (2026-11-13): one row per person or team, with reach,
// source, flags and the nearest end. A click opens the per-server lines.
import test from 'node:test';
import assert from 'node:assert/strict';

import { page, web, tokensCss, jsdomOpts as opts } from './_mount.mjs';

const FILES = ['qh-data.jsx', 'qh-modal.jsx', 'qh-panels.jsx', 'qh-admin-data.jsx', 'qh-admin-access.jsx', 'qh-admin-person.jsx'];

const P1 = 'U0EXAMPLE001', P2 = 'U0EXAMPLE002', P3 = 'U0EXAMPLE003', P4 = 'U0EXAMPLE004';
const DAY = 86400000;
const at = (ms) => new Date(Date.now() + ms).toISOString();
const CONNS = [
  { id: 'prod-main', name: 'prod-main', env: 'production', enabled: true, databases: [{ id: 'orders', name: 'orders' }] },
  { id: 'stage-db', name: 'stage-db', env: 'staging', enabled: true, databases: [{ id: 'orders', name: 'orders' }] },
];
const PEOPLE = [
  { id: P1, handle: P1, name: 'Jordan Ray', initials: 'JR', enabled: true },
  { id: P2, handle: P2, name: 'Sam Lee', initials: 'SL', enabled: true },
  { id: P3, handle: P3, name: 'Alex Kim', initials: 'AK', enabled: true },
  { id: P4, handle: P4, name: 'Riley Stone', initials: 'RS', enabled: false },
];
const TEAMS = [{ id: '7', name: 'Team Alpha', members: [P2], leads: [] }];
const grant = (id, subjectType, subject, connectionId, tier, expiresAt, databases) => ({
  id, subjectType, subject, subjectName: null, connectionId, databases: databases || ['*'], tier, expiresAt: expiresAt || null,
  grantedBy: null, grantedByName: null, grantedAt: at(-30 * DAY),
});
const GRANTS = [
  grant('g1', 'user', P1, 'prod-main', 'RW', null),
  grant('g2', 'team', 'Team Alpha', 'stage-db', 'RO', null),
  grant('g3', 'user', P3, 'stage-db', 'RO', at(-2 * DAY)),
  grant('g4', 'user', P4, 'stage-db', 'RO', at(3 * DAY), ['orders']),
];

function mount({ fleet = [], grants = GRANTS, stExtra = {}, user = { name: 'Example Admin', role: 'super' } } = {}) {
  const ui = page(FILES, { prep: (win) => { win.qhApi = { adminFleetGrants: () => Promise.resolve({ grants: fleet }) }; } });
  const revoked = [];
  const st = {
    connections: CONNS, people: PEOPLE, teams: TEAMS, grants, grantsState: 'ok', autoGrants: [], autoRequests: [],
    resolvePerson: () => Promise.resolve(null), setSubjectGrants() {}, addFleetGrant() {}, revokeFleetGrant() {},
    revokeGrant: (...a) => { revoked.push(a); },
    ...stExtra,
  };
  ui.render(ui.React.createElement(ui.win.GrantsView, { st, user }));
  const names = () => ui.all('.qh-gra-row .qh-gra-name').map(n => n.textContent);
  const row = (name) => ui.all('.qh-gra-row').find(r => r.querySelector('.qh-gra-name').textContent === name);
  const button = (text, from) => {
    const b = [...(from || ui.doc).querySelectorAll('button')].find(x => x.textContent.trim() === text);
    assert.ok(b, 'no button reads "' + text + '"');
    return b;
  };
  const chip = (label) => ui.all('.qh-gra-chip').find(b => b.textContent.startsWith(label));
  return { ...ui, revoked, names, row, button, chip };
}

test('the list is the default view and hides expired grants behind a footnote', opts, async () => {
  const ui = mount();
  await ui.flush();
  assert.equal(ui.button('Overview').classList.contains('is-active'), true);
  assert.deepEqual(ui.names(), ['Jordan Ray', 'Riley Stone', 'Sam Lee'], 'flagged rows first, then by name');
  assert.equal(ui.row('Alex Kim'), undefined, 'only an ended grant: not active');
  const foot = ui.doc.querySelector('.qh-gra-foot');
  assert.match(foot.textContent, /^1 person with only ended grants hidden/);
  ui.click(ui.button('Show', foot));
  assert.match(ui.doc.querySelector('.qh-gra-foot').textContent, /^People and teams with only ended grants are shown/);
  // Show lists the person whose only grant ended, and the line says Ended.
  assert.equal(ui.row('Alex Kim').querySelector('.qh-gra-tiers').textContent, 'No live access');
  ui.click(ui.row('Alex Kim').querySelector('.qh-gra-rowbtn'));
  assert.match(ui.row('Alex Kim').querySelector('.qh-gra-line.is-ended .qh-endchip').textContent, /^Ended/);
  ui.click(ui.button('Hide', ui.doc.querySelector('.qh-gra-foot')));
  assert.equal(ui.row('Alex Kim'), undefined);
  // Active off lists them too.
  ui.click(ui.chip('Active'));
  assert.ok(ui.row('Alex Kim'));
});

test('the chips carry counts from the data', opts, async () => {
  const ui = mount();
  await ui.flush();
  assert.equal(ui.chip('Active').textContent, 'Active3');
  assert.equal(ui.chip('Active').getAttribute('aria-pressed'), 'true');
  assert.equal(ui.chip('Ends in 7 days').textContent, 'Ends in 7 days1');
  assert.equal(ui.chip('Auto-approve').textContent, 'Auto-approve0');
  assert.equal(ui.chip('Only write access').querySelector('.qh-gra-chip-n'), null);
});

test('a team grant says where it comes from', opts, async () => {
  const ui = mount();
  await ui.flush();
  const r = ui.row('Sam Lee');
  assert.equal(r.querySelector('.qh-gra-from').textContent, 'via team Team Alpha');
  assert.equal(r.querySelector('.qh-gra-n').textContent, '1 server');
  assert.equal(r.querySelector('.qh-gra-tiers').textContent, 'RO 1');
  assert.equal(ui.row('Jordan Ray').querySelector('.qh-gra-from').textContent, 'direct only');
});

test('RW on a production server and a direct RW grant with no end are flagged in words', opts, async () => {
  const ui = mount();
  await ui.flush();
  const flags = ui.row('Jordan Ray').querySelectorAll('.qh-gra-flag');
  assert.deepEqual([...flags].map(f => f.textContent), ['RW on PROD', 'No end date']);
  assert.ok(flags[0].classList.contains('is-danger'));
  assert.deepEqual([...ui.row('Riley Stone').querySelectorAll('.qh-gra-flag')].map(f => f.textContent), ['Account off']);
  assert.equal(ui.row('Sam Lee').querySelectorAll('.qh-gra-flag').length, 0, 'a standing team grant is not an exception');
});

test('the Ends column shows the nearest end', opts, async () => {
  const ui = mount();
  await ui.flush();
  assert.equal(ui.row('Riley Stone').querySelector('.qh-gra-ends').textContent, 'in 3 days');
  assert.equal(ui.row('Jordan Ray').querySelector('.qh-gra-ends').textContent, 'No end');
});

test('"Only write access" and the search narrow the list', opts, async () => {
  const ui = mount();
  await ui.flush();
  ui.click(ui.chip('Only write access'));
  assert.deepEqual(ui.names(), ['Jordan Ray']);
  ui.click(ui.chip('Only write access'));
  ui.click(ui.chip('Only production'));
  assert.deepEqual(ui.names(), ['Jordan Ray']);
  ui.click(ui.chip('Only production'));
  const input = ui.doc.querySelector('.qh-gra-filters input');
  ui.React.act(() => {
    Object.getOwnPropertyDescriptor(ui.win.HTMLInputElement.prototype, 'value').set.call(input, 'stage-db');
    input.dispatchEvent(new ui.win.Event('input', { bubbles: true }));
  });
  assert.deepEqual(ui.names(), ['Riley Stone', 'Sam Lee']);
});

test('no match shows the empty state, and Clear filters brings everyone back', opts, async () => {
  const ui = mount();
  await ui.flush();
  const input = ui.doc.querySelector('.qh-gra-filters input');
  ui.React.act(() => {
    Object.getOwnPropertyDescriptor(ui.win.HTMLInputElement.prototype, 'value').set.call(input, 'no such name');
    input.dispatchEvent(new ui.win.Event('input', { bubbles: true }));
  });
  const empty = ui.doc.querySelector('.qh-gra-empty');
  assert.match(empty.textContent, /^No one matches these filters\./);
  ui.click(ui.button('Clear filters', empty));
  assert.deepEqual(ui.names(), ['Jordan Ray', 'Riley Stone', 'Alex Kim', 'Sam Lee']);
});

test('a row click opens one line per server, and Add a connection opens a form for that subject', opts, async () => {
  const ui = mount();
  await ui.flush();
  const btn = ui.row('Jordan Ray').querySelector('.qh-gra-rowbtn');
  ui.click(btn);
  assert.equal(btn.getAttribute('aria-expanded'), 'true');
  const lines = ui.row('Jordan Ray').querySelectorAll('.qh-gra-line');
  assert.equal(lines.length, 1);
  assert.equal(lines[0].querySelector('.qh-gra-srv').textContent, 'prod-main');
  assert.equal(lines[0].querySelector('.qh-envtag-sm').textContent, 'PROD');
  assert.equal(lines[0].querySelector('.qh-gra-dbs').textContent, 'all');
  assert.equal(lines[0].querySelector('.qh-gra-src').textContent, 'direct');
  assert.equal(ui.row('Jordan Ray').querySelector('.qh-acced'), null, 'the old access editor is gone');
  ui.click(ui.button('+ Add a connection', ui.row('Jordan Ray')));
  const form = ui.row('Jordan Ray').querySelector('.qh-addrow');
  assert.equal(form.querySelector('.qh-gra-lock').textContent, 'Jordan Ray', 'the subject is fixed');
  const offered = [...form.querySelector('select[aria-label="Connection"]').options].map(o => o.value);
  assert.deepEqual(offered, ['stage-db'], 'a connection they hold already is not offered');
});

test('the search box comes first, and Add a connection sits above the lines', opts, async () => {
  const ui = mount();
  await ui.flush();
  const filters = ui.doc.querySelector('.qh-gra-filters');
  assert.ok(filters.firstElementChild.classList.contains('qh-search'), 'the search box is on the left');
  ui.click(ui.row('Jordan Ray').querySelector('.qh-gra-rowbtn'));
  const detail = ui.row('Jordan Ray').querySelector('.qh-gra-detail');
  assert.ok(detail.firstElementChild.classList.contains('is-top'));
  assert.ok(ui.button('+ Add a connection', detail.firstElementChild));
  assert.equal([...detail.querySelectorAll('button')].some(b => b.textContent.includes('Edit access')), false);
});

test('Remove on a direct line asks first, then revokes that grant', opts, async () => {
  const ui = mount();
  await ui.flush();
  ui.click(ui.row('Jordan Ray').querySelector('.qh-gra-rowbtn'));
  ui.click(ui.button('Remove', ui.row('Jordan Ray')));
  const ask = ui.doc.querySelector('.qh-revokeconfirm');
  assert.match(ask.textContent, /Jordan Ray loses RW on prod-main \/ all databases\./);
  ui.click(ui.button('Revoke access', ask));
  assert.equal(ui.revoked.length, 1);
  assert.equal(ui.revoked[0][0], 'g1');
  // A team line has no Remove: the team owns it.
  ui.click(ui.row('Sam Lee').querySelector('.qh-gra-rowbtn'));
  assert.equal([...ui.row('Sam Lee').querySelectorAll('button')].some(b => b.textContent === 'Remove'), false);
});

test('an own grant on the server wins over the team grant there', opts, async () => {
  const ui = mount({ grants: GRANTS.concat([grant('g5', 'user', P2, 'stage-db', 'RW', at(20 * DAY))]) });
  await ui.flush();
  const r = ui.row('Sam Lee');
  assert.equal(r.querySelector('.qh-gra-tiers').textContent, 'RW 1');
  assert.equal(r.querySelector('.qh-gra-from').textContent, 'direct only');
  ui.click(r.querySelector('.qh-gra-rowbtn'));
  const team = [...ui.row('Sam Lee').querySelectorAll('.qh-gra-line')].find(l => l.querySelector('.qh-gra-src').textContent === 'team Team Alpha');
  assert.equal(team.querySelector('.qh-gra-note').textContent, 'not used');
});

const fleetRow = (id, autoApprove, extra) => ({ id, subjectType: 'team', subject: 'team-alpha', subjectName: 'Team Alpha', tier: 'RO', autoApprove, enabled: true, expiresAt: null, syncedFrom: null, reason: 'x', ...extra });

test('a fleet-wide auto-approve row gives no access', opts, async () => {
  const person = { subjectType: 'user', subject: P3, subjectName: 'Alex Kim' };
  const ui = mount({ grants: GRANTS.filter(g => g.subject !== P3), fleet: [fleetRow('w1', true), fleetRow('w2', true, person)] });
  await ui.flush();
  const sam = ui.row('Sam Lee');
  assert.equal(sam.querySelector('.qh-gra-from').textContent, 'via team Team Alpha');
  assert.equal(sam.querySelector('.qh-gra-n').textContent, '1 server', 'only the server of the team grant');
  const alex = ui.row('Alex Kim');
  assert.equal(alex.querySelector('.qh-gra-n'), null);
  assert.equal(alex.querySelector('.qh-gra-tiers').textContent, 'No live access');
  assert.equal(alex.querySelector('.qh-gra-from').textContent, 'auto-approve only');
  assert.equal(ui.chip('Auto-approve').textContent, 'Auto-approve2', 'both still count as auto-approved');
});

test('a switched-off fleet-wide grant gives no access', opts, async () => {
  const ui = mount({ fleet: [fleetRow('f1', false, { enabled: false })] });
  await ui.flush();
  assert.equal(ui.row('Sam Lee').querySelector('.qh-gra-n').textContent, '1 server');
});

test('a fleet-wide grant shows as "every server" and opens in the Manage block', opts, async () => {
  // The server writes the grant and its auto-approve as two rows.
  const ui = mount({ fleet: [fleetRow('f1', false), fleetRow('f2', true)] });
  await ui.flush();
  const r = ui.row('Sam Lee');
  assert.equal(r.querySelector('.qh-gra-from').textContent, 'every server, via team Team Alpha');
  assert.equal(r.querySelector('.qh-gra-n').textContent, '2 servers');
  assert.equal(r.querySelectorAll('.qh-gra-flag').length, 0, 'RO auto-approve is the fleet default, not a flag');
  assert.equal(ui.chip('Auto-approve').textContent, 'Auto-approve1');
  const foot = ui.doc.querySelector('.qh-gra-fleetfoot');
  assert.match(foot.textContent, /^2 fleet-wide grants/);
  assert.equal(ui.doc.querySelector('.qh-fleet'), null, 'no block on top');
  ui.click(ui.button('Manage', foot));
  await ui.flush();
  assert.ok(ui.doc.querySelector('.qh-fleet'));
});

test('the Teams view lists teams with their member count', opts, async () => {
  const ui = mount();
  await ui.flush();
  ui.click(ui.button('Teams'));
  assert.deepEqual(ui.names(), ['Team Alpha']);
  const r = ui.row('Team Alpha');
  assert.equal(r.querySelector('.qh-gra-sub').textContent, '1 member');
  ui.click(r.querySelector('.qh-gra-rowbtn'));
  assert.equal(ui.row('Team Alpha').querySelector('.qh-gra-src').textContent, 'team grant');
});

test('while grants load, the list shows skeleton rows', opts, async () => {
  const ui = mount({ stExtra: { grantsState: 'loading' } });
  await ui.flush();
  assert.ok(ui.doc.querySelector('.qh-gra-skel'));
  assert.equal(ui.all('.qh-gra-row').length, 0);
});

test('By subject and By grant stay reachable', opts, async () => {
  const ui = mount();
  await ui.flush();
  ui.click(ui.button('By grant'));
  assert.ok(ui.doc.querySelector('.qh-acttable'));
  ui.click(ui.button('By subject'));
  assert.ok(ui.doc.querySelector('.qh-subjlist'));
});

test('the qh-gra- styles use tokens that exist and no raw colour', opts, () => {
  const html = web('QueryHub.html');
  const rules = html.split('\n').filter(l => /\.qh-gra[-\s{,:]/.test(l));
  assert.ok(rules.length > 20);
  const tokens = tokensCss();
  for (const l of rules) {
    assert.equal(/#[0-9a-fA-F]{3,8}\b/.test(l), false, 'raw colour: ' + l);
    for (const m of l.matchAll(/var\(--([a-z0-9-]+)/g)) {
      if (m[1] === 'qh-mono') continue;
      assert.ok(tokens.includes('--' + m[1] + ':'), 'unknown token --' + m[1]);
    }
  }
});

test('only an auto-approve rule that covers writes is a flag', opts, async () => {
  const rule = (id, user, tier) => ({ id, user, subjectType: 'user', tier, connectionId: 'stage-db', databaseId: null, expiresAt: null, enabled: true });
  const ui = mount({ stExtra: { autoGrants: [rule('a1', P1, 'RW'), rule('a2', P4, 'RO')] } });
  await ui.flush();
  assert.deepEqual([...ui.row('Jordan Ray').querySelectorAll('.qh-gra-flag')].map(f => f.textContent), ['RW on PROD', 'No end date', 'RW auto-approve']);
  assert.deepEqual([...ui.row('Riley Stone').querySelectorAll('.qh-gra-flag')].map(f => f.textContent), ['Account off']);
  assert.equal(ui.chip('Auto-approve').textContent, 'Auto-approve2', 'the chip counts RO rules too');
  ui.click(ui.chip('Auto-approve'));
  assert.deepEqual(ui.names(), ['Jordan Ray', 'Riley Stone']);
});


// The lines of one person are a standard table (2026-12-22): a search box,
// column filters, a header sort, ended grants always in view.
const LINES = [
  grant('h1', 'user', P1, 'prod-main', 'RW', null),
  grant('h2', 'user', P1, 'stage-db', 'RO', at(-3 * DAY), ['orders']),
  grant('h3', 'user', P1, 'report-dwh', 'RO', at(5 * DAY)),
  grant('h4', 'user', P1, 'pay-ledger', 'RO', at(20 * DAY)),
  grant('h5', 'user', P1, 'user-core', 'DDL', at(200 * DAY)),
];
function typeIn(ui, input, text) {
  const setter = Object.getOwnPropertyDescriptor(ui.win.HTMLInputElement.prototype, 'value').set;
  ui.React.act(() => { setter.call(input, text); input.dispatchEvent(new ui.win.Event('input', { bubbles: true })); });
}
const servers = (ui) => [...ui.row('Jordan Ray').querySelectorAll('.qh-gra-line .qh-gra-srv')].map(n => n.textContent);

test('the lines sort by the nearest end, ended first and no end last', opts, async () => {
  const ui = mount({ grants: LINES });
  await ui.flush();
  ui.click(ui.row('Jordan Ray').querySelector('.qh-gra-rowbtn'));
  assert.deepEqual(servers(ui), ['stage-db', 'report-dwh', 'pay-ledger', 'user-core', 'prod-main']);
  const ended = ui.row('Jordan Ray').querySelector('.qh-gra-line.is-ended');
  assert.match(ended.querySelector('.qh-endchip').textContent, /^Ended/, 'an ended grant shows without "Show"');
  const head = [...ui.row('Jordan Ray').querySelectorAll('.qh-st-hr th')].map(th => th.textContent);
  assert.deepEqual(head, ['', 'Server', 'Databases', 'Level', 'From', 'Ends', '']);
});

test('the search box finds a server or a database among the lines', opts, async () => {
  const ui = mount({ grants: LINES });
  await ui.flush();
  ui.click(ui.row('Jordan Ray').querySelector('.qh-gra-rowbtn'));
  const box = ui.row('Jordan Ray').querySelector('.qh-gra-detail .qh-search-in');
  assert.equal(box.getAttribute('placeholder'), 'Find a server or database');
  typeIn(ui, box, 'ORDERS');
  assert.deepEqual(servers(ui), ['stage-db']);
  typeIn(ui, box, 'nothing-here');
  assert.match(ui.row('Jordan Ray').querySelector('.qh-gra-none').textContent, /^No server or database matches this text\./);
  ui.click(ui.button('Clear the search', ui.row('Jordan Ray')));
  assert.equal(servers(ui).length, 5);
});

test('the Ends filter offers the end buckets and keeps the picked ones', opts, async () => {
  const ui = mount({ grants: LINES });
  await ui.flush();
  ui.click(ui.row('Jordan Ray').querySelector('.qh-gra-rowbtn'));
  ui.click(ui.row('Jordan Ray').querySelector('button[aria-label="Pick values of Ends"]'));
  const opts2 = [...ui.doc.querySelectorAll('.qh-st-pop .qh-st-optl')].map(n => n.textContent);
  assert.deepEqual(opts2, ['Ended', 'Ends in 7 days', 'Ends in 30 days', 'Later', 'No end date']);
  const pick = (label) => [...ui.doc.querySelectorAll('.qh-st-pop .qh-st-opt')].find(o => o.querySelector('.qh-st-optl').textContent === label).querySelector('input');
  ui.click(pick('Ended'));
  ui.click(pick('Ends in 7 days'));
  assert.deepEqual(servers(ui), ['stage-db', 'report-dwh']);
  assert.match(ui.row('Jordan Ray').querySelector('.qh-st-note').textContent, /^2 of 5 grants pass the column filters\./);
});

// A grant is changed on its line (2026-12-22): an end pick saves at once, a
// change that gives more access asks first, and picked lines change together.
function mountLines(extra = {}, grants = LINES) {
  const calls = [];
  const rec = (name, fail) => (...a) => { calls.push([name, ...a]); return fail && fail(...a) ? Promise.reject(fail(...a)) : Promise.resolve({}); };
  const ui = mount({ grants, user: extra.user, stExtra: {
    extendGrant: rec('extend', extra.failExtend), changeGrant: rec('change', extra.failChange), removeGrant: rec('remove', extra.failRemove),
    pushToast: (m) => calls.push(['toast', m]), ...(extra.st || {}),
  } });
  const open = () => ui.click(ui.row('Jordan Ray').querySelector('.qh-gra-rowbtn'));
  const line = (srv) => [...ui.row('Jordan Ray').querySelectorAll('.qh-gra-line')].find(l => l.querySelector('.qh-gra-srv').textContent === srv);
  const detail = () => ui.row('Jordan Ray').querySelector('.qh-gra-detail');
  return { ...ui, calls, open, line, detail };
}
function pickSelect(ui, sel, value) {
  const setter = Object.getOwnPropertyDescriptor(ui.win.HTMLSelectElement.prototype, 'value').set;
  ui.React.act(() => { setter.call(sel, value); sel.dispatchEvent(new ui.win.Event('change', { bubbles: true })); });
}

test('a direct line offers its level, databases, end and Remove in place; a team line offers none', opts, async () => {
  const ui = mountLines({}, LINES.concat([grant('t1', 'team', 'Team Alpha', 'stage-db', 'RO', null)]));
  await ui.flush();
  ui.open();
  const l = ui.line('report-dwh');
  assert.ok(l.querySelector('select[aria-label="Level on report-dwh"]'));
  assert.ok(l.querySelector('.qh-gra-dbs .qh-gra-cellbtn'));
  assert.ok(l.querySelector('.qh-gra-endbtn'));
  assert.ok(l.querySelector('input[aria-label="Pick report-dwh"]'));
  assert.deepEqual([...l.querySelectorAll('.qh-rowacts button')].map(b => b.textContent), ['Remove']);
  // An ended line keeps its end button (to give it again), but not the level.
  const ended = ui.line('stage-db');
  assert.equal(ended.querySelector('select'), null);
  assert.ok(ended.querySelector('.qh-gra-endbtn'));
});

test('an end pick on a live line saves at once, counted from its end', opts, async () => {
  const ui = mountLines();
  await ui.flush();
  ui.open();
  ui.click(ui.line('report-dwh').querySelector('.qh-gra-endbtn'));
  const menu = ui.detail().querySelector('.qh-gra-endmenu');
  ui.click(ui.button('+30 days', menu));
  await ui.flush();
  const [c] = ui.calls.filter(x => x[0] === 'extend');
  assert.equal(c[1], 'h3');
  const want = Date.now() + 35 * DAY;
  assert.ok(Math.abs(new Date(c[2].expiresAt).getTime() - want) < 60000, 'five days left plus 30');
  assert.equal(ui.detail().querySelector('.qh-gra-endmenu'), null, 'the menu closes');
});

test('"No end date" asks first', opts, async () => {
  const ui = mountLines();
  await ui.flush();
  ui.open();
  ui.click(ui.line('report-dwh').querySelector('.qh-gra-endbtn'));
  ui.click(ui.button('No end date', ui.detail().querySelector('.qh-gra-endmenu')));
  const ask = ui.detail().querySelector('.qh-revokeconfirm');
  assert.match(ask.textContent, /Jordan Ray keeps RO on report-dwh \/ all databases with no end date/);
  assert.equal(ui.calls.length, 0);
  ui.click(ui.button('Remove the end date', ask));
  await ui.flush();
  assert.deepEqual(ui.calls.filter(x => x[0] === 'extend')[0].slice(1), ['h3', { expiresAt: null }]);
});

test('an ended line is given again only after a question, as a new grant', opts, async () => {
  const ui = mountLines();
  await ui.flush();
  ui.open();
  ui.click(ui.line('stage-db').querySelector('.qh-gra-endbtn'));
  ui.click(ui.button('Grant again: +7 days', ui.detail().querySelector('.qh-gra-endmenu')));
  const ask = ui.detail().querySelector('.qh-revokeconfirm');
  assert.match(ask.textContent, /Jordan Ray gets RO on stage-db \/ orders again, until/);
  ui.click(ui.button('Grant again', ask));
  await ui.flush();
  const [c] = ui.calls.filter(x => x[0] === 'change');
  assert.equal(c[1].id, 'h2');
  assert.ok(Math.abs(new Date(c[2].expiresAt).getTime() - (Date.now() + 7 * DAY)) < 60000, 'counted from today');
  assert.equal(ui.calls.filter(x => x[0] === 'extend').length, 0, 'PATCH refuses an ended grant');
});

test('a new level asks first, then writes the grant with that level', opts, async () => {
  const ui = mountLines();
  await ui.flush();
  ui.open();
  pickSelect(ui, ui.line('pay-ledger').querySelector('select'), 'RW');
  const ask = ui.detail().querySelector('.qh-revokeconfirm');
  assert.match(ask.textContent, /Jordan Ray gets RW on pay-ledger \/ all databases instead of RO\./);
  ui.click(ui.button('Change to RW', ask));
  await ui.flush();
  const [c] = ui.calls.filter(x => x[0] === 'change');
  assert.equal(c[1].id, 'h4');
  assert.equal(c[2].tier, 'RW');
});

test('a refusal shows under the line and keeps the question open', opts, async () => {
  const ui = mountLines({ failChange: () => ({ message: 'Refused: not allowed.' }) });
  await ui.flush();
  ui.open();
  pickSelect(ui, ui.line('pay-ledger').querySelector('select'), 'DDL');
  ui.click(ui.button('Change to DDL', ui.detail().querySelector('.qh-revokeconfirm')));
  await ui.flush();
  assert.equal(ui.detail().querySelector('.qh-roleform-err').textContent, 'Refused: not allowed.');
});

test('the databases of a line are picked in place and saved with one button', opts, async () => {
  const ui = mountLines();
  await ui.flush();
  ui.open();
  ui.click(ui.line('prod-main').querySelector('.qh-gra-dbs .qh-gra-cellbtn'));
  const ed = ui.detail().querySelector('.qh-gra-dbsedit');
  assert.equal(ui.button('Save databases', ed).disabled, true, 'nothing changed yet');
  ui.click(ui.button('orders', ed));
  ui.click(ui.button('Save databases', ed));
  await ui.flush();
  const [c] = ui.calls.filter(x => x[0] === 'change');
  assert.equal(c[1].id, 'h1');
  assert.deepEqual(c[2].databases, ['orders']);
});

test('a mirrored or mixed team grant is shown but not editable', opts, async () => {
  const g1 = { ...grant('t1', 'team', 'Team Alpha', 'stage-db', 'RW', null), syncedFrom: 'team_target_grants' };
  const g2 = { ...grant('t2', 'team', 'Team Alpha', 'prod-main', 'RW', null), mixedTier: true };
  const ui = mountLines({}, [g1, g2]);
  await ui.flush();
  ui.click(ui.button('Teams'));
  ui.click(ui.row('Team Alpha').querySelector('.qh-gra-rowbtn'));
  const lines = [...ui.row('Team Alpha').querySelectorAll('.qh-gra-line')];
  assert.equal(lines.length, 2);
  for (const l of lines) {
    assert.equal(l.querySelector('select, .qh-gra-endbtn, input[type=checkbox]'), null);
    assert.equal(l.querySelectorAll('.qh-rowacts button').length, 0);
  }
  const notes = lines.map(l => [...l.querySelectorAll('.qh-gra-note')].map(n => n.textContent)).flat().sort();
  assert.deepEqual(notes, ['mixed', 'synced']);
  assert.equal(ui.row('Team Alpha').querySelector('.qh-gra-bulk'), null, 'no box to pick');
});

test('a bulk extend skips a line with no end, gives an ended one again, and asks once', opts, async () => {
  const ui = mountLines();
  await ui.flush();
  ui.open();
  const bar = () => ui.detail().querySelector('.qh-gra-bulk');
  ui.click(bar().querySelector('.qh-gra-bulkall input'));
  assert.match(bar().textContent, /5 selected/);
  ui.click(ui.button('+30 days', bar()));
  const ask = ui.detail().querySelector('.qh-revokeconfirm');
  assert.match(ask.textContent, /Adds 30 days to 4 grants\. Each one counts from its own end\./);
  assert.match(ask.textContent, /Gives access again on stage-db, counted from today\./);
  assert.match(ask.textContent, /Skips 1 grant with no end date/);
  assert.equal(ui.calls.length, 0);
  ui.click(ui.button('Extend 4 grants', ask));
  await ui.flush();
  await ui.flush();
  assert.deepEqual(ui.calls.filter(x => x[0] === 'extend').map(x => x[1]).sort(), ['h3', 'h4', 'h5']);
  assert.deepEqual(ui.calls.filter(x => x[0] === 'change').map(x => x[1].id), ['h2']);
  assert.ok(ui.calls.filter(x => x[0] !== 'toast').every(x => x[x.length - 1].quiet), 'no toast per grant');
  assert.deepEqual(ui.calls.filter(x => x[0] === 'toast').map(x => x[1]), ['Extended 4 grants.']);
});

test('a bulk change stops at the first refusal and names the line', opts, async () => {
  const ui = mountLines({ failExtend: (id) => (id === 'h4' ? { message: 'Refused.' } : null) });
  await ui.flush();
  ui.open();
  ui.click(ui.line('report-dwh').querySelector('input[type=checkbox]'));
  ui.click(ui.line('pay-ledger').querySelector('input[type=checkbox]'));
  ui.click(ui.line('user-core').querySelector('input[type=checkbox]'));
  ui.click(ui.button('+7 days', ui.detail().querySelector('.qh-gra-bulk')));
  ui.click(ui.button('Extend 3 grants', ui.detail().querySelector('.qh-revokeconfirm')));
  await ui.flush();
  await ui.flush();
  const msg = ui.detail().querySelector('.qh-roleform-err').textContent;
  assert.match(msg, /^Stopped at pay-ledger: Refused\. 1 of 3 done\.$/);
  const done = ui.calls.find(x => x[0] === 'extend' && x[1] !== 'h4')[1];
  const on = (srv) => ui.line(srv).querySelector('input[type=checkbox]').checked;
  const first = LINES.find(g => g.id === done).connectionId;
  assert.equal(on(first), false, 'the grant that is done is not picked, so a second run does not add the days again');
  for (const srv of ['report-dwh', 'pay-ledger', 'user-core'].filter(x => x !== first)) assert.equal(on(srv), true, srv + ' stays picked');
  assert.equal(ui.calls.filter(x => x[0] === 'extend').length, 2, 'user-core was not written');
});

test('a bulk Remove names the servers and revokes each picked grant', opts, async () => {
  const ui = mountLines();
  await ui.flush();
  ui.open();
  ui.click(ui.line('report-dwh').querySelector('input[type=checkbox]'));
  ui.click(ui.line('pay-ledger').querySelector('input[type=checkbox]'));
  ui.click(ui.button('Remove', ui.detail().querySelector('.qh-gra-bulk')));
  const ask = ui.detail().querySelector('.qh-revokeconfirm');
  assert.match(ask.textContent, /^Jordan Ray loses access on 2 servers: (report-dwh, pay-ledger|pay-ledger, report-dwh)\./);
  ui.click(ui.button('Revoke 2 grants', ask));
  await ui.flush();
  await ui.flush();
  assert.deepEqual(ui.calls.filter(x => x[0] === 'remove').map(x => x[1]).sort(), ['h3', 'h4']);
});

// A Jr DBA changes nothing: the server refuses each call and the dialog sends
// it as a request (qh-admin-changes.jsx). One refusal must not stop the rest.
const JR = { name: 'Selin Arda', role: 'dba', isDba: true, level: 'jr_dba' };
const ASKED = { message: 'Not changed yet. Your request waits for a super-admin.', code: 'change_asked', asked: true };
const CANCELLED = { message: 'Nothing changed. You did not send a request.', code: 'change_cancelled', asked: false };
async function bulkRemove(ui) {
  await ui.flush();
  ui.open();
  ui.click(ui.line('report-dwh').querySelector('input[type=checkbox]'));
  ui.click(ui.line('pay-ledger').querySelector('input[type=checkbox]'));
  ui.click(ui.button('Remove', ui.detail().querySelector('.qh-gra-bulk')));
  ui.click(ui.button('Revoke 2 grants', ui.detail().querySelector('.qh-revokeconfirm')));
}

test('a bulk change of a Jr DBA asks for every picked grant at once', opts, async () => {
  const waits = [];
  const ui = mountLines({ user: JR, st: { removeGrant: (id) => new Promise((ok, no) => { waits.push({ id, no }); }) } });
  await bulkRemove(ui);
  await ui.flush();
  assert.deepEqual(waits.map(w => w.id).sort(), ['h3', 'h4'], 'both calls wait for the one dialog');
  waits.forEach(w => w.no(ASKED));
  await ui.flush();
  await ui.flush();
  assert.equal(ui.detail().querySelector('.qh-roleform-err'), null, 'a sent request is no error');
  assert.deepEqual(ui.calls.filter(x => x[0] === 'toast').map(x => x[1]), [ASKED.message]);
  assert.match(ui.detail().querySelector('.qh-gra-bulkall').textContent, /Select all/, 'nothing stays picked');
});

test('a bulk change of a Jr DBA keeps only the grant that no request went out for', opts, async () => {
  const ui = mountLines({ user: JR, failRemove: (id) => (id === 'h4' ? CANCELLED : ASKED) });
  await bulkRemove(ui);
  await ui.flush();
  await ui.flush();
  assert.equal(ui.detail().querySelector('.qh-roleform-err').textContent, 'Stopped at pay-ledger: ' + CANCELLED.message + ' 1 of 2 done.');
  assert.equal(ui.line('pay-ledger').querySelector('input[type=checkbox]').checked, true);
  assert.equal(ui.line('report-dwh').querySelector('input[type=checkbox]').checked, false, 'a second run does not ask twice');
});

test('a super-admin bulk change still runs one call after another', opts, async () => {
  const waits = [];
  const ui = mountLines({ st: { removeGrant: (id) => new Promise((ok) => { waits.push(ok); }) } });
  await bulkRemove(ui);
  await ui.flush();
  assert.equal(waits.length, 1);
  waits[0]({});
  await ui.flush();
  assert.equal(waits.length, 2);
});

test('the person page sends the bulk change of a Jr DBA the same way', opts, async () => {
  const removed = [];
  const ui = page(FILES, { prep: (win) => { win.qhApi = { adminEffectiveAccess: () => new Promise(() => {}) }; } });
  const st = { connections: CONNS, people: PEOPLE, teams: TEAMS, grants: LINES, grantsState: 'ok', autoGrants: [], autoRequests: [],
    resolvePerson: () => Promise.resolve(null), effectiveAccess: () => new Promise(() => {}), removeGrant: (id) => { removed.push(id); return new Promise(() => {}); } };
  ui.render(ui.React.createElement(ui.win.PersonPage, { st, actor: 'dba.example', person: PEOPLE[0], canWrite: true, asks: true, onBack() {} }));
  await ui.flush();
  ui.click(ui.doc.querySelector('.qh-gra-bulkall input'));
  ui.click([...ui.doc.querySelectorAll('.qh-gra-bulk button')].find(b => b.textContent === 'Remove'));
  ui.click([...ui.doc.querySelectorAll('.qh-revokeconfirm button')].find(b => /^Revoke/.test(b.textContent)));
  await ui.flush();
  assert.equal(removed.length, 5);
});

test('removing their own grant says when a team grant applies again', opts, async () => {
  const ui = mount({ grants: GRANTS.concat([grant('g5', 'user', P2, 'stage-db', 'RW', at(20 * DAY))]) });
  await ui.flush();
  ui.click(ui.row('Sam Lee').querySelector('.qh-gra-rowbtn'));
  const own = [...ui.row('Sam Lee').querySelectorAll('.qh-gra-line')].find(l => l.querySelector('.qh-gra-src').textContent === 'direct');
  ui.click(ui.button('Remove', own));
  assert.match(ui.doc.querySelector('.qh-revokeconfirm').textContent, /Sam Lee loses RW on stage-db \/ all databases\. Team Team Alpha still gives RO there\./);
});

test('the person page shows their direct lines in the same table', opts, async () => {
  const ui = page(FILES, { prep: (win) => { win.qhApi = { adminEffectiveAccess: () => new Promise(() => {}) }; } });
  const st = { connections: CONNS, people: PEOPLE, teams: TEAMS, grants: LINES, grantsState: 'ok', autoGrants: [], autoRequests: [],
    resolvePerson: () => Promise.resolve(null), effectiveAccess: () => new Promise(() => {}), extendGrant: () => Promise.resolve({}) };
  ui.render(ui.React.createElement(ui.win.PersonPage, { st, actor: 'dba.example', person: PEOPLE[0], canWrite: true, onBack() {} }));
  await ui.flush();
  const table = ui.doc.querySelector('.qh-gra-lines');
  assert.ok(table, 'the lines table is on the page');
  assert.equal(table.querySelectorAll('.qh-gra-line').length, 5);
  assert.equal(ui.doc.querySelector('.qh-acced'), null);
});
