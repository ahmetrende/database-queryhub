// Admin > People sync (2026-12-01).
//
//   * The pure rules: late run, run line, dry-run sentence, history sentences.
//   * The API paths of the four calls.
//   * The nav: a super-admin section with a badge for a waiting removal list.
//   * Mounted (jsdom): the banner, the switch confirmation, the removal card and
//     its confirmation, the dry run, and the history.
import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, resolve } from 'node:path';

import { bareWindow, loadInto } from './_load.mjs';

const require_ = createRequire(import.meta.url);
let JSDOM;
try { ({ JSDOM } = require_('jsdom')); } catch { JSDOM = null; }
const opts = JSDOM ? {} : { skip: 'jsdom not installed' };

const HERE = dirname(fileURLToPath(import.meta.url));
const web = (file) => readFileSync(resolve(HERE, '..', '..', file), 'utf8');

const pure = loadInto(bareWindow(), 'qh-data.jsx', 'qh-admin-access.jsx', 'qh-admin-peoplesync.jsx');

const NOW = Date.now();
const ago = (h) => new Date(NOW - h * 3600000).toISOString();

function status(over) {
  return {
    enabled: true, switchedBy: null, switchedAt: null, configured: true, maxDisable: 3,
    lastRun: { at: ago(3), origin: 'people-api', pods: 12, people: 41, teamsAdded: 0, membersAdded: 1,
      leadChanges: 0, adopted: 0, removalsWaiting: 1, unresolved: 6, notes: [] },
    hold: { id: 4, firstHeldAt: ago(3), lastHeldAt: ago(3), cards: 1,
      removals: [{ teamId: 31, team: 'payments', personId: 8, person: 'Kaan Example', slackId: 'U0EXAMPLE008', wasLead: true, moveTo: ['backend'] }] },
    history: [{ id: 2, at: ago(3), action: 'people_sync_run', actor: 'people_sync', details: { members_added: 1, removals_waiting: 1 } },
              { id: 1, at: ago(30), action: 'people_sync_enabled_set', actor: 'Deniz Example', details: { from: 'on', to: 'off' } }],
    ...over,
  };
}

// ---------- pure rules ----------

test('a run older than a day is late, and no run is late', () => {
  assert.equal(pure.qhPsyncStale({ at: ago(3) }), false);
  assert.equal(pure.qhPsyncStale({ at: ago(27) }), true);
  assert.equal(pure.qhPsyncStale(null), true);
});

test('the run line says what was found and what changed', () => {
  assert.equal(pure.qhPsyncRunLine(status().lastRun), '12 pods, 41 people in People. 1 member added, 1 removal held.');
  assert.equal(pure.qhPsyncRunLine({ pods: 1, people: 1 }), '1 pod, 1 person in People. No change.');
  assert.equal(pure.qhPsyncRunLine(null), 'No run on record.');
});

test('the dry-run sentence', () => {
  assert.equal(pure.qhPsyncDrySummary({ adds: [{}], removals: [{}, {}], slack: { deleted: ['A'] } }),
    'The daily run would add 1 member, hold 2 removals for approval, disable 1 person.');
  assert.equal(pure.qhPsyncDrySummary({ adds: [], slack: { deleted: ['A', 'B'] }, disableRefused: true }),
    'The daily run would change nothing.');
  assert.match(pure.qhPsyncDrySummary({ refused: ['thin'] }), /would stop/);
});

test('history sentences and the job actor', () => {
  assert.equal(pure.qhPsyncEventText({ action: 'people_sync_run', details: {} }), 'Daily run: no change.');
  assert.equal(pure.qhPsyncEventText({ action: 'people_sync_enabled_set', details: { to: 'off' } }), 'Paused the daily sync.');
  assert.equal(pure.qhPsyncEventText({ action: 'people_sync_hold_approved', details: { applied: 2, removals: 3 } }),
    'Approved the removals: 2 of 3 removed.');
  assert.equal(pure.qhPsyncActor('people_sync'), 'Daily job');
});

// ---------- API paths ----------

test('the four calls use the people-sync routes', async () => {
  const win = bareWindow();
  const seen = [];
  win.fetch = async (url, o) => { seen.push([url, (o && o.method) || 'GET', o && o.body]); return { ok: true, status: 200, json: async () => ({}), text: async () => '{}' }; };
  const api = loadInto(win, 'qh-api.jsx').qhApi;
  await api.adminPeopleSync();
  await api.adminPeopleSyncSetEnabled(false);
  await api.adminPeopleSyncDryRun();
  await api.adminPeopleSyncDecide(4, true);
  assert.deepEqual(seen.map(x => [x[0], x[1]]), [
    ['/api/admin/people-sync', 'GET'],
    ['/api/admin/people-sync/enabled', 'PUT'],
    ['/api/admin/people-sync/dry-run', 'POST'],
    ['/api/admin/people-sync/holds/4/decision', 'POST'],
  ]);
  assert.equal(seen[1][2], '{"enabled":false}');
  assert.equal(seen[3][2], '{"approve":true}');
});

// ---------- nav ----------

test('People sync is a super-admin section with a badge', () => {
  const win = loadInto(bareWindow(), 'qh-data.jsx', 'qh-admin-data.jsx', 'qh-admin-effective.jsx', 'qh-admin.jsx');
  assert.equal(win.qhAdminCanOpen('peoplesync', { role: 'super', isDba: true }), true);
  assert.equal(win.qhAdminCanOpen('peoplesync', { role: 'dba', isDba: true }), false);
  const src = web('qh-admin.jsx');
  assert.match(src, /QH_ADMIN_SECTIONS = \[[^\]]*'peoplesync'/);
  assert.match(src, /\['peoplesync', 'People sync', AdminIcons\.peoplesync, \(st\.peopleSync && st\.peopleSync\.hold\) \? 1 : null\]/);
  assert.match(src, /curNav === 'peoplesync' && <AdminPeopleSync /);
});

// ---------- mounted ----------

function mount(st, api) {
  const dom = new JSDOM('<!doctype html><div id="root"></div>', { pretendToBeVisual: true, url: 'https://localhost/#admin/peoplesync' });
  for (const k of ['window', 'document', 'navigator', 'HTMLElement', 'Element', 'Node', 'Event',
                   'KeyboardEvent', 'MouseEvent', 'getComputedStyle', 'requestAnimationFrame',
                   'cancelAnimationFrame', 'localStorage', 'location', 'history']) {
    Object.defineProperty(globalThis, k, { value: dom.window[k], configurable: true, writable: true });
  }
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  const React = require_('react');
  const ReactDOM = require_('react-dom/client');
  globalThis.React = React;
  const win = dom.window;
  win.React = React;
  win.ReactDOM = require_('react-dom');
  win.qhApi = api;
  loadInto(win, 'qh-data.jsx', 'qh-admin-access.jsx', 'qh-admin-peoplesync.jsx');
  const root = ReactDOM.createRoot(win.document.getElementById('root'));
  const render = (s) => React.act(() => root.render(React.createElement(win.AdminPeopleSync, { st: s })));
  render(st);
  const doc = win.document;
  const flush = () => React.act(() => new Promise(r => setTimeout(r, 0)));
  const click = (el) => React.act(() => el.dispatchEvent(new win.MouseEvent('click', { bubbles: true })));
  const button = (text) => [...doc.querySelectorAll('button')].find(b => b.textContent === text);
  return { doc, flush, click, button, render };
}

function apiLog(calls, over) {
  return {
    adminPeopleSyncSetEnabled: (on) => { calls.push(['switch', on]); return Promise.resolve({ enabled: on, changed: true }); },
    adminPeopleSyncDecide: (id, approve) => { calls.push(['decide', id, approve]); return Promise.resolve({ id, status: 'approved', applied: 1, removals: 1 }); },
    adminPeopleSyncDryRun: () => { calls.push(['dry']); return Promise.resolve({ at: new Date().toISOString(), pods: 12, people: 42, refused: [],
      adds: [{ person: 'Can Example', team: 'data-eng', lead: false }], removals: [], leads: [], newTeams: [], renames: [],
      unresolved: [{ pod: 'backend', name: 'Mert Example', email: 'mert@example.com', why: 'no QueryHub account' }],
      slack: { checked: true, asked: 18, deleted: [], unknown: 0 }, maxDisable: 3, disableRefused: false, notes: [] }); },
    ...over,
  };
}

test('on: the banner, the removal card, and the history', opts, async () => {
  const m = mount({ peopleSync: status(), loadPeopleSync: () => Promise.resolve() }, apiLog([]));
  const banner = m.doc.querySelector('.qh-psync-banner');
  assert.ok(banner.classList.contains('is-on'));
  assert.match(banner.textContent, /Daily sync is on/);
  assert.match(banner.textContent, /1 member added, 1 removal held\./);
  const row = m.doc.querySelector('tr[data-removal="31:8"]');
  assert.match(row.textContent, /Kaan Example/);
  assert.match(row.textContent, /Lead/);
  assert.match(row.textContent, /backend/);
  assert.deepEqual([...m.doc.querySelectorAll('.qh-psync-hist tbody tr')].map(r => r.getAttribute('data-action')),
    ['people_sync_run', 'people_sync_enabled_set']);
  assert.match(m.doc.querySelector('.qh-psync-hist').textContent, /Daily job/);
});

test('pause asks first, then calls the switch', opts, async () => {
  const calls = [];
  const m = mount({ peopleSync: status(), loadPeopleSync: () => Promise.resolve() }, apiLog(calls));
  m.click(m.button('Pause daily sync'));
  assert.equal(calls.length, 0, 'nothing runs before the confirmation');
  assert.match(m.doc.querySelector('.qh-revokeconfirm').textContent, /adds nobody, disables nobody and sends no card/);
  m.click(m.button('Pause'));
  await m.flush();
  assert.deepEqual(calls, [['switch', false]]);
});

test('approve and reject both ask first', opts, async () => {
  const calls = [];
  const m = mount({ peopleSync: status(), loadPeopleSync: () => Promise.resolve() }, apiLog(calls));
  m.click(m.button('Approve removals'));
  assert.equal(calls.length, 0);
  assert.match(m.doc.querySelector('.qh-revokeconfirm').textContent, /Remove 1 membership now\?/);
  m.click(m.button('Remove'));
  await m.flush();
  assert.deepEqual(calls, [['decide', 4, true]]);

  const calls2 = [];
  const m2 = mount({ peopleSync: status(), loadPeopleSync: () => Promise.resolve() }, apiLog(calls2));
  m2.click(m2.button('Reject'));
  await m2.flush();
  assert.equal(calls2.length, 0, 'a reject keeps the list for good, so it asks first');
  assert.match(m2.doc.querySelector('.qh-revokeconfirm').textContent,
    /Reject the removal of 1 membership\? The memberships stay until the list changes\./);
  m2.click(m2.button('Reject'));
  await m2.flush();
  assert.deepEqual(calls2, [['decide', 4, false]]);
});

test('paused and late runs get the amber banner', opts, () => {
  const m = mount({ peopleSync: status({ enabled: false, switchedBy: 'Deniz Example', switchedAt: ago(2), hold: null }) }, apiLog([]));
  const b = m.doc.querySelector('.qh-psync-banner');
  assert.ok(b.classList.contains('is-off'));
  assert.match(b.textContent, /Daily sync is paused/);
  assert.match(b.textContent, /The daily run changes nothing\./);
  assert.ok(m.button('Resume daily sync'));
  m.render({ peopleSync: status({ lastRun: { ...status().lastRun, at: ago(40) }, hold: null }) });
  assert.ok(m.doc.querySelector('.qh-psync-banner').classList.contains('is-stale'));
  assert.match(m.doc.querySelector('.qh-psync-banner').textContent, /Check the scheduled job on the host\./);
});

test('the dry run shows the plan, and a missing People API disables it', opts, async () => {
  const calls = [];
  const m = mount({ peopleSync: status({ hold: null }), loadPeopleSync: () => Promise.resolve() }, apiLog(calls));
  m.click(m.button('Run a dry run'));
  await m.flush();
  assert.deepEqual(calls, [['dry']]);
  const dry = m.doc.querySelector('.qh-psync-dry');
  assert.match(dry.textContent, /The daily run would add 1 member\./);
  assert.match(dry.textContent, /Can Example to data-eng/);
  assert.match(dry.textContent, /18 enabled people checked\. No deleted account\./);
  assert.match(dry.querySelector('details summary').textContent, /1 People member with no QueryHub account/);

  const m2 = mount({ peopleSync: status({ configured: false }) }, apiLog([]));
  assert.equal(m2.button('Run a dry run').disabled, true);
  assert.match(m2.doc.body.textContent, /PEOPLE_APP_BASE_URL and PEOPLE_APP_API_KEY/);
});
