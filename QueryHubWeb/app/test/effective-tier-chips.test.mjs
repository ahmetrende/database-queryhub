// Effective access: tier chips, read time and "How access adds up"
// (2026-12-04, item ADM-061 of the IdP comparison).
//
//   a. A note at the top says how access adds up. Its day counts are the
//      server's settings (access_grant_default_days, auto_approve_max_days).
//   b. Chips above "Can query" show all rows, the RW rows or the RO rows, each
//      with its count. A DDL row shows under All only.
//   c. "As of HH:MM today" says when the answer arrived.
import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';

import { loadInto } from './_load.mjs';

const require_ = createRequire(import.meta.url);
let JSDOM;
try { ({ JSDOM } = require_('jsdom')); } catch { JSDOM = null; }
const opts = JSDOM ? {} : { skip: 'jsdom not installed' };

const SUPER = { name: 'Jordan Ray', role: 'super', isDba: true };
const row = (id, tier, extra) => ({ connectionId: id, key: id + ':' + tier, enabled: true, tier, source: 'team',
  allDatabases: true, databases: null, perDatabase: [], mixedTiers: false, readOnlyEngine: false,
  superAdminOnly: false, ...extra });
const EFF = { slackId: 'U0EXAMPLE001', name: 'Sam Lee', known: true, teams: [], autoApprove: [], rowLimitOverride: null, admin: null,
  blocked: [{ connectionId: 'z-closed', team: 'Payments', databases: null }],
  access: [row('a-ledger', 'RW'), row('b-ticks', 'RO'), row('c-search', 'RO'), row('d-schema', 'DDL', { source: 'user' })] };

async function mount(eff, stExtra) {
  const dom = new JSDOM('<!doctype html><div id="root"></div>',
                        { pretendToBeVisual: true, url: 'https://localhost/#admin/effective' });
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
  loadInto(win, 'qh-data.jsx', 'qh-modal.jsx', 'qh-login.jsx', 'qh-editor.jsx', 'qh-panels.jsx', 'qh-admin-data.jsx', 'qh-admin-effective.jsx');
  const st = { people: [{ id: 'U0EXAMPLE001', handle: 'U0EXAMPLE001', name: 'Sam Lee', initials: 'SL' }],
    teams: [], grants: [], queue: [], manualRuns: [], effectiveAccess: () => Promise.resolve(eff), ...stExtra };
  const root = ReactDOM.createRoot(win.document.getElementById('root'));
  React.act(() => root.render(React.createElement(win.EffectiveAccessView, { st, user: SUPER })));
  const all = (sel) => [...win.document.querySelectorAll(sel)];
  const click = (el) => React.act(() => el.dispatchEvent(new win.MouseEvent('click', { bubbles: true })));
  click(all('.qh-eff-pick-row')[0]);
  await React.act(() => new Promise(r => setTimeout(r, 0)));
  const conns = () => all('.qh-eff-row .qh-eff-conn').map(e => e.textContent);
  const chip = (label) => all('.qh-eff-tiers .qh-chip').find(b => b.firstChild.textContent === label);
  return { win, doc: win.document, all, click, conns, chip };
}

test('the note says how access adds up, with the server day counts', opts, async () => {
  const ui = await mount(EFF, { accessDefaultDays: 30, autoMaxDays: 14 });
  const how = ui.doc.querySelector('.qh-eff-how');
  assert.equal(how.getAttribute('role'), 'note');
  assert.match(how.textContent, /^How access adds up\. /);
  assert.match(how.textContent, /ends after 30 days, unless the approver picks another end or no end\./);
  assert.match(how.textContent, /skip the DBA for 14 days or less\. It never covers schema changes\.$/);
  assert.ok(ui.doc.querySelector('.qh-eff-how').compareDocumentPosition(ui.doc.querySelector('.qh-eff-sum')) & 4,
    'the note comes before the summary line');
});

test('effHowText says 90 days before the settings load', opts, async () => {
  const ui = await mount(EFF);
  const text = ui.win.effHowText({});
  assert.match(text, /ends after 90 days/);
  assert.match(text, /for 90 days or less/);
});

test('the chips count each tier and show only its rows', opts, async () => {
  const ui = await mount(EFF);
  const labels = ui.all('.qh-eff-tiers .qh-chip').map(b => b.textContent);
  assert.deepEqual(labels, ['All4', 'Read/write1', 'Read-only2']);
  assert.equal(ui.chip('All').getAttribute('aria-pressed'), 'true');
  assert.deepEqual(ui.conns(), ['a-ledger', 'b-ticks', 'c-search', 'd-schema', 'z-closed'], 'All: every row and the blocked row');
  ui.click(ui.chip('Read-only'));
  assert.deepEqual(ui.conns(), ['b-ticks', 'c-search']);
  assert.equal(ui.chip('Read-only').getAttribute('aria-pressed'), 'true');
  assert.equal(ui.chip('All').getAttribute('aria-pressed'), 'false');
  ui.click(ui.chip('Read/write'));
  assert.deepEqual(ui.conns(), ['a-ledger'], 'a DDL row is not under Read/write');
  ui.click(ui.chip('All'));
  assert.equal(ui.conns().length, 5);
});

test('a tier with no row says so', opts, async () => {
  const ui = await mount({ ...EFF, blocked: [], access: [row('b-ticks', 'RO')] });
  ui.click(ui.chip('Read/write'));
  assert.deepEqual(ui.conns(), []);
  assert.equal(ui.doc.querySelector('.qh-eff-list .qh-eff-empty').textContent, 'No row at this tier.');
});

test('the read time shows next to the chips', opts, async () => {
  const ui = await mount(EFF);
  assert.match(ui.doc.querySelector('.qh-eff-asof').textContent, /^As of \d{1,2}[:.]\d{2}( ?[AP]M)? today$/);
});

test('no chips for a person with no grant', opts, async () => {
  const ui = await mount({ ...EFF, blocked: [], access: [] });
  assert.equal(ui.doc.querySelector('.qh-eff-tiers'), null);
});
