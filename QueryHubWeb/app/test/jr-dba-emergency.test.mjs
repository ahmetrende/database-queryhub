// The Jr DBA on the page: the emergency bar, the ask for a result without
// masking, and the separate approve button of a super-admin.
import test from 'node:test';
import assert from 'node:assert/strict';
import { page, sliceFunction, jsdomOpts as opts, web } from './_mount.mjs';

const JR = { name: 'Selin Arda', role: 'dba', isDba: true, level: 'jr_dba' };
const SUPER = { name: 'Dana Kaur', role: 'super', isDba: true };
const inAnHour = () => new Date(Date.now() + 59.5 * 60000).toISOString();

function bar(props, api) {
  const calls = [];
  const ui = page(['qh-data.jsx', 'qh-modal.jsx'], { prep: (win) => {
    // jsdom timers keep the process alive.
    win.setInterval = () => 0; win.clearInterval = () => {};
    win.QH_EMERGENCY_MIN = 20; win.QH_EMERGENCY_POLL_MS = 1e6;
    const state = { mine: { available: true, canOpen: true, session: null }, all: [], ...api };
    const say = (name, out) => (...a) => { calls.push([name, ...a]); return Promise.resolve(out()); };
    win.qhApi = {
      emergency: say('mine', () => state.mine), adminEmergency: say('all', () => ({ sessions: state.all })),
      emergencyOpen: say('open', () => ({})), emergencyExtend: say('extend', () => ({})),
      emergencyClose: say('close', () => ({})), adminEmergencyClose: say('adminClose', () => ({})) };
  } });
  ui.win.qhEmergencyLeft = sliceFunction('qh-app.jsx', 'qhEmergencyLeft', ui.win);
  const Bar = sliceFunction('qh-app.jsx', 'EmergencyBar', ui.win);
  ui.render(ui.React.createElement(Bar, { onToast() {}, onChange() { calls.push(['changed']); }, ...props }));
  const btn = (re) => ui.all('button').find(b => re.test(b.textContent));
  const type = (value) => {
    const el = ui.doc.querySelector('textarea');
    const set = Object.getOwnPropertyDescriptor(ui.win.HTMLTextAreaElement.prototype, 'value').set;
    ui.React.act(() => { set.call(el, value); el.dispatchEvent(new ui.win.Event('input', { bubbles: true })); });
  };
  return { ...ui, calls, btn, type, text: () => ui.doc.body.textContent };
}

test('the page offers an emergency only to a Jr DBA whose statement waits', opts, async () => {
  let ui = bar({ user: JR, waits: true });
  await ui.flush();
  assert.ok(ui.btn(/Open an emergency session/));
  ui = bar({ user: JR, waits: false });
  await ui.flush();
  assert.equal(ui.all('button').length, 0);
  ui = bar({ user: { name: 'A', role: 'dba' }, waits: true });
  await ui.flush();
  assert.deepEqual(ui.calls, [], 'nobody else asks the server');
});

test('a password session reads how to sign in, and gets no button', opts, async () => {
  const ui = bar({ user: JR, waits: true }, { mine: { available: true, canOpen: false, session: null } });
  await ui.flush();
  assert.equal(ui.all('button').length, 0);
  assert.match(ui.text(), /sign in with the company SSO/);
});

test('the reason needs 20 characters, and the verdict is asked again', opts, async () => {
  const ui = bar({ user: JR, waits: true });
  await ui.flush();
  ui.click(ui.btn(/Open an emergency session/));
  assert.equal(ui.btn(/^Open for one hour$/).disabled, true);
  ui.type('too short');
  assert.equal(ui.btn(/^Open for one hour$/).disabled, true);
  ui.type('  the ledger is down, nobody answers ');
  ui.click(ui.btn(/^Open for one hour$/));
  await ui.flush();
  assert.deepEqual(ui.calls.find(c => c[0] === 'open'), ['open', 'the ledger is down, nobody answers']);
  assert.ok(ui.calls.some(c => c[0] === 'changed'));
});

test('an open session shows its time, one extension and a close', opts, async () => {
  const session = { id: '3', endsAt: inAnHour(), extendedAt: null, reason: 'r', person: {} };
  let ui = bar({ user: JR, note: 'The emergency session does not cover this statement.' },
    { mine: { available: true, canOpen: true, session } });
  await ui.flush();
  assert.match(ui.text(), /60 minutes left/);
  assert.match(ui.text(), /does not cover this statement/);
  assert.ok(ui.btn(/Add one hour/));
  ui.click(ui.btn(/Close it/));
  await ui.flush();
  assert.ok(ui.calls.some(c => c[0] === 'close'));
  ui = bar({ user: JR }, { mine: { available: true, canOpen: true, session: { ...session, extendedAt: inAnHour() } } });
  await ui.flush();
  assert.equal(ui.btn(/Add one hour/), undefined);
});

test('a super-admin sees each open session and can close it', opts, async () => {
  const s = { id: '7', open: true, endsAt: inAnHour(), requests: 2, reason: 'ledger down', person: { name: 'Selin Arda' } };
  const ui = bar({ user: SUPER, isSuper: true }, { all: [s, { ...s, id: '6', open: false }] });
  await ui.flush();
  assert.equal(ui.all('.qh-emergency').length, 1);
  assert.match(ui.text(), /Selin Arda.*2 requests.*ledger down/);
  ui.click(ui.btn(/Close the session/));
  await ui.flush();
  assert.deepEqual(ui.calls.find(c => c[0] === 'adminClose'), ['adminClose', '7']);
});

// ---------- the approval ----------

const ITEM = { id: 'q1', submitter: { name: 'Selin Arda', initials: 'SA', slackId: 'U0EXAMPLE001' }, connectionId: 'prod-main',
  databaseId: 'orders', env: 'production', statements: 1, piiCols: [], estTables: [], tier: 'RO', sql: 'SELECT 1',
  justification: 'a case', submittedAt: '2026-12-01T08:00:00Z' };

function detail(user, item) {
  const decided = [];
  const ui = page(['qh-data.jsx', 'qh-modal.jsx', 'qh-login.jsx', 'qh-editor.jsx', 'qh-panels.jsx', 'qh-admin-data.jsx',
    'qh-admin-effective.jsx', 'qh-admin.jsx', 'qh-admin-inbox.jsx', 'qh-admin-changes.jsx'], { url: 'https://localhost/#admin/inbox' });
  const st = { queue: [item], manualRuns: [], endpointReqs: [], autoRequests: [], grants: [], people: [], teams: [],
    killSwitch: { enabled: false }, killHistory: () => Promise.resolve([]), decide: (...a) => decided.push(a) };
  ui.render(ui.React.createElement(ui.win.AdminPanel, { st, user, modeEntry: null }));
  return { ...ui, decided, btn: (re) => ui.all('.qh-adetail-actions button').find(b => re.test(b.textContent.trim())) };
}

test('approve without masking is its own button, for a super-admin only', opts, () => {
  let ui = detail(SUPER, { ...ITEM, unmaskAsked: true });
  ui.click(ui.btn(/^Approve with masking$/));
  assert.equal(ui.decided[0].length, 4, 'the plain approve sends no choice');
  ui = detail(SUPER, { ...ITEM, unmaskAsked: true });
  ui.click(ui.btn(/^Approve unmasked data$/));
  assert.equal(ui.decided[0][4], true);
  ui = detail({ ...SUPER, role: 'dba' }, { ...ITEM, unmaskAsked: true });
  assert.equal(ui.btn(/Approve unmasked data/), undefined);
  ui = detail(SUPER, ITEM);
  assert.equal(ui.btn(/masking/), undefined);
  assert.ok(ui.btn(/^Approve and run$/));
});

test('the page says what the ask of a Jr DBA means', () => {
  const src = web('qh-app.jsx');
  assert.match(src, /isSuper \|\| asksUnmasked \?/);
  // A Jr DBA with a power grant needs no approval, so the text does not
  // promise one. It says who sees the request.
  assert.match(src, /Requests unmasked data/);
  assert.match(src, /Write a reason\. Super-admins see the request\./);
});
