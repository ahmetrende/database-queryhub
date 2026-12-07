// Admin screens, four fixes (2026-12-05).
//
//   * A whole batch in the queue takes the batch decision route, so a fleet
//     run can be approved. A deny on one fleet item goes to the whole run.
//   * An RO waiver on a scope does not stop an RW waiver on the same scope.
//   * Effective access lists each database when only the end dates differ.
//   * The AI provider card keeps an unsaved Base URL when a key is saved, and
//     a change drops the old test result.
import test from 'node:test';
import assert from 'node:assert/strict';

import { bareWindow, loadInto } from './_load.mjs';
import { page, jsdomOpts } from './_mount.mjs';

const pure = loadInto(bareWindow(), 'qh-data.jsx', 'qh-modal.jsx', 'qh-admin-data.jsx', 'qh-admin-access.jsx', 'qh-admin-effective.jsx');

// ---------- batch decisions ----------

test('a batch is complete only when the queue holds every item', () => {
  const { qhQueueBundleComplete } = pure;
  const row = (id, extra) => ({ id, bundleId: 'b1', bundleSize: 2, ...extra });
  assert.equal(qhQueueBundleComplete([row('1'), row('2')]), true);
  assert.equal(qhQueueBundleComplete([row('1')]), false);
  assert.equal(qhQueueBundleComplete([row('1', { bundleSize: null })]), false);
  assert.equal(qhQueueBundleComplete([{ id: '1', bundleId: null, bundleSize: 1 }]), false);
  assert.equal(qhQueueBundleComplete([]), false);
});

const FLEET = [
  { id: '11', bundleId: '7', bundleSize: 2, tier: 'RW', submitter: { name: 'Sam Lee' }, connectionId: 'srv-a', databaseId: 'shop', sql: 'UPDATE t SET a = 1 WHERE id = 1' },
  { id: '12', bundleId: '7', bundleSize: 2, tier: 'RW', submitter: { name: 'Sam Lee' }, connectionId: 'srv-b', databaseId: 'shop', sql: 'UPDATE t SET a = 1 WHERE id = 1' },
];

// Mounts useAdminState with a stub API and returns its state object.
async function mountState(api) {
  const toasts = [];
  const p = page(['qh-data.jsx', 'qh-admin-data.jsx'], { prep: (win) => { win.qhApi = api; } });
  const box = {};
  function Probe() { box.st = p.win.useAdminState((m) => toasts.push(m), false, true); return null; }
  p.render(p.React.createElement(Probe));
  await p.flush(); await p.flush();
  // The hook polls the queue on an interval: unmount to stop it.
  const done = () => p.render(null);
  return { p, box, toasts, done };
}

function stubApi(extra) {
  const ok = () => Promise.resolve({});
  return {
    adminQueue: () => Promise.resolve({ queue: FLEET }),
    adminKillGet: () => Promise.resolve({ enabled: false }),
    adminAudit: () => Promise.resolve({ audit: [] }),
    adminDecision: ok, adminBatchApprove: () => Promise.resolve({ approved: 0 }),
    adminManualRuns: () => Promise.resolve({ items: [] }),
    adminAutoRequests: () => Promise.resolve({ requests: [] }),
    adminEndpointReqs: () => Promise.resolve({ requests: [] }),
    ...extra,
  };
}

test('approve whole batch sends one batch decision, not batch-approve', jsdomOpts, async () => {
  const calls = [];
  const { p, box, toasts, done } = await mountState(stubApi({
    adminBundleDecision: (id, b) => { calls.push(['bundle', id, b]); return Promise.resolve({ items: [{ id: '11' }, { id: '12' }] }); },
    adminBatchApprove: (ids) => { calls.push(['batch', ids]); return Promise.resolve({ approved: 0 }); },
  }));
  try {
  assert.equal(box.st.queue.length, 2);
  await p.React.act(async () => { box.st.approveBundle('7'); });
  await p.flush();
  assert.deepEqual(calls, [['bundle', '7', { decision: 'approve', note: null }]]);
  assert.ok(toasts.includes('Approved 2 queries.'), toasts.join(' | '));
  } finally { done(); }
});

test('a part of a batch keeps batch-approve for the items in the queue', jsdomOpts, async () => {
  const calls = [];
  const { p, box, done } = await mountState(stubApi({
    adminQueue: () => Promise.resolve({ queue: [FLEET[0]] }),
    adminBundleDecision: (id) => { calls.push(['bundle', id]); return Promise.resolve({ items: [] }); },
    adminBatchApprove: (ids) => { calls.push(['batch', ids]); return Promise.resolve({ approved: 1 }); },
  }));
  try {
  await p.React.act(async () => { box.st.approveBundle('7'); });
  await p.flush();
  assert.deepEqual(calls, [['batch', ['11']]]);
  } finally { done(); }
});

test('a deny on one fleet item goes to the whole run; an approve stays refused', jsdomOpts, async () => {
  const calls = [];
  const refusal = () => Promise.reject(Object.assign(new Error('Approve or reject the whole fleet run.'), { code: 'fleet_single_item', status: 409 }));
  const { p, box, toasts, done } = await mountState(stubApi({
    adminDecision: (id, b) => { calls.push(['one', id, b.decision]); return refusal(); },
    adminBundleDecision: (id, b) => { calls.push(['bundle', id, b]); return Promise.resolve({ items: [] }); },
  }));
  try {
  await p.React.act(async () => { box.st.decide('11', 'reject', null, 'Wrong table.'); });
  await p.flush(); await p.flush();
  assert.deepEqual(calls, [['one', '11', 'reject'], ['bundle', '7', { decision: 'reject', note: 'Wrong table.' }]]);
  assert.ok(toasts.includes('Denied the whole batch. Submitter notified in Slack.'), toasts.join(' | '));

  calls.length = 0; toasts.length = 0;
  await p.React.act(async () => { box.st.decide('11', 'approve', null); });
  await p.flush(); await p.flush();
  assert.deepEqual(calls, [['one', '11', 'approve']]);
  assert.deepEqual(toasts, ['Approve or reject the whole fleet run.']);
  } finally { done(); }
});

test('both clients have the batch decision method', () => {
  const real = loadInto(bareWindow(), 'qh-data.jsx', 'qh-api.jsx');
  assert.equal(typeof real.qhApi.adminBundleDecision, 'function');
});

// ---------- waivers ----------

test('an RO waiver on a scope does not block an RW waiver there', () => {
  const { qhAutoHeldWaiver } = pure;
  const held = [{ id: 'a1', connectionId: 'srv-a', databaseId: 'shop', tier: 'RO' }];
  const row = { connectionId: 'srv-a', databaseId: 'shop' };
  assert.equal(qhAutoHeldWaiver(held, row, 'RW'), null);
  assert.equal(qhAutoHeldWaiver(held, row, 'RO').id, 'a1');
  assert.equal(qhAutoHeldWaiver(held, { connectionId: 'srv-a', databaseId: null }, 'RO'), null);
  assert.equal(qhAutoHeldWaiver([{ connectionId: 'srv-a', databaseId: null }], { connectionId: 'srv-a', databaseId: null }, 'ro').connectionId, 'srv-a');
});

// ---------- effective access ----------

test('the databases of a row split when only their ends differ', () => {
  const { effEndsDiffer } = pure;
  const per = (a, b) => ({ perDatabase: [{ database: 'x', tier: 'RO', expiresAt: a }, { database: 'y', tier: 'RO', expiresAt: b }] });
  assert.equal(effEndsDiffer(per('2026-12-10T00:00:00Z', '2027-01-10T00:00:00Z')), true);
  assert.equal(effEndsDiffer(per('2026-12-10T00:00:00Z', null)), true);
  assert.equal(effEndsDiffer(per('2026-12-10T00:00:00Z', '2026-12-10T00:00:00Z')), false);
  assert.equal(effEndsDiffer(per(null, null)), false);
  assert.equal(effEndsDiffer({ perDatabase: [{ database: 'x', expiresAt: '2026-12-10T00:00:00Z' }] }), false);
});

// ---------- AI provider card ----------

const AI_VIEW = {
  settings: { enabled: false, defaultProvider: 1, defaultModel: '', userModelChoice: false, effort: '',
    instructions: '', maxCallsPerHour: 30, timeoutSec: 180, schemaMaxTables: 200 },
  providers: [{ id: 1, name: 'Gateway', kind: 'openai', baseUrl: 'https://one.example', models: ['m1'],
    supportsTools: true, enabled: true, keySet: true, keySetBy: 'U0EXAMPLE001', keySetAt: '2026-12-01T10:00:00Z' }],
  presets: [], efforts: [''], ready: false, notReady: 'The assistant is off.', anthropicSdk: true,
};

function setValue(p, el, v) {
  return p.React.act(() => {
    const setter = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(el), 'value').set;
    setter.call(el, v);
    el.dispatchEvent(new p.win.Event('input', { bubbles: true }));
  });
}
const button = (p, label) => p.all('button').find(b => b.textContent.trim() === label);

test('a key save keeps an unsaved Base URL and drops the old test result', jsdomOpts, async () => {
  const p = page(['qh-data.jsx', 'qh-modal.jsx', 'qh-admin-access.jsx', 'qh-ai.jsx'], { url: 'https://localhost/#admin/ai', prep: (win) => {
    win.qhApi = {
      adminAi: () => Promise.resolve(AI_VIEW),
      adminAiTest: () => Promise.resolve({ ok: false, message: 'Bad key.' }),
      // The key save answers with a new keySetAt, as the server does.
      adminAiProviderSave: () => Promise.resolve({ ...AI_VIEW, providers: [{ ...AI_VIEW.providers[0], keySetAt: '2026-12-05T10:00:00Z' }] }),
    };
  } });
  p.render(p.React.createElement(p.win.AiAdminView, { st: { pushToast: () => {} } }));
  await p.flush(); await p.flush();
  p.click(button(p, 'Test'));
  await p.flush();
  assert.equal(p.doc.querySelector('.qh-ai-test').textContent, 'Bad key.');
  const url = p.all('.qh-ai-provgrid input')[1];
  await setValue(p, url, 'https://two.example');
  await setValue(p, p.doc.querySelector('.qh-ai-keyin'), 'sk-new');
  p.click(button(p, 'Save key'));
  await p.flush(); await p.flush();
  assert.equal(p.all('.qh-ai-provgrid input')[1].value, 'https://two.example');
  assert.ok(button(p, 'Save provider'), 'the unsaved edit still offers Save provider');
  assert.equal(p.doc.querySelector('.qh-ai-test'), null);
});
