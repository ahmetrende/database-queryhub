// The Plan tab shows the plan as a tree of boxes (2026-12-10, gap B1).
//
// The server sends a flat pre-order list with `id`, `parent` and the numbers of
// each step. The tree view nests the boxes by `parent`, gives each box a cost
// bar as wide as `costPct`, and marks a large seq scan. A Tree / List toggle
// keeps the choice in `qh.planview.v1`. The List view stays the old list.
import test from 'node:test';
import assert from 'node:assert/strict';

import { bareWindow, loadInto } from './_load.mjs';
import { page, web, jsdomOpts as opts } from './_mount.mjs';

const pure = loadInto(bareWindow(), 'qh-data.jsx');
const FILES = ['qh-data.jsx', 'qh-modal.jsx', 'qh-login.jsx', 'qh-editor.jsx', 'qh-results-tools.jsx', 'qh-panels.jsx'];

// Limit -> Hash Join -> (Seq Scan orders, Hash -> Index Scan users).
const NODES = [
  { id: 0, parent: null, d: 0, op: 'Limit', detail: 'rows=10 · cost=100', warn: false, startupCost: 5.5, totalCost: 100, planRows: 10, planWidth: 48, relation: null, index: null, joinType: null, costPct: 10 },
  { id: 1, parent: 0, d: 1, op: 'Hash Join', detail: 'rows=1,000 · cost=90', warn: false, startupCost: 5.5, totalCost: 90, planRows: 1000, planWidth: 48, relation: null, index: null, joinType: 'Inner', costPct: 10 },
  { id: 2, parent: 1, d: 2, op: 'Seq Scan', detail: 'on orders · rows=200,000 · cost=60', warn: true, startupCost: 0, totalCost: 60, planRows: 200000, planWidth: 32, relation: 'orders', index: null, joinType: null, costPct: 60 },
  { id: 3, parent: 1, d: 2, op: 'Hash', detail: 'rows=50 · cost=20', warn: false, startupCost: 4, totalCost: 20, planRows: 50, planWidth: 16, relation: null, index: null, joinType: null, costPct: 0 },
  { id: 4, parent: 3, d: 3, op: 'Index Scan', detail: 'using users_pkey · on users · rows=50 · cost=20', warn: false, startupCost: 0.29, totalCost: 20, planRows: 50, planWidth: 16, relation: 'users', index: 'users_pkey', joinType: null, costPct: 20 },
];
const PLAN = {
  plan: { planningMs: 0.12, rows: 10, scan: 'Limit', nodes: NODES, totalCost: 100, truncated: false },
  hints: [{ level: 'low', text: 'QueryHub found no obvious risks.' }],
};

function mount(stored) {
  const ui = page(FILES, { prep: (win) => { if (stored) win.localStorage.setItem('qh.planview.v1', stored); } });
  ui.render(ui.React.createElement(ui.win.PlanView, { plan: PLAN }));
  return ui;
}
const box = (ui, id) => ui.doc.querySelector('.qh-pg-box[data-plan-node="' + id + '"]');
const opOf = (li) => li.children[0].querySelector('.qh-pg-op').textContent;
const kidsOf = (li) => { const ul = [...li.children].find(c => c.tagName === 'UL'); return ul ? [...ul.children] : []; };

test('qhPlanTree nests by parent id', () => {
  const roots = pure.qhPlanTree(NODES);
  assert.equal(roots.length, 1);
  assert.equal(roots[0].node.op, 'Limit');
  const join = roots[0].kids[0];
  assert.deepEqual(join.kids.map(k => k.node.op), ['Seq Scan', 'Hash']);
  assert.deepEqual(join.kids[1].kids.map(k => k.node.op), ['Index Scan']);
});

test('qhPlanTree falls back to the depth for a server with no ids', () => {
  const old = NODES.map(({ d, op, detail, warn }) => ({ d, op, detail, warn }));
  const roots = pure.qhPlanTree(old);
  assert.equal(roots.length, 1);
  assert.deepEqual(roots[0].kids[0].kids.map(k => k.node.op), ['Seq Scan', 'Hash']);
  assert.deepEqual(roots[0].kids[0].kids[1].kids.map(k => k.node.op), ['Index Scan']);
});

test('qhPlanTree never loops on a node that names itself or a later node as parent', () => {
  const roots = pure.qhPlanTree([{ id: 0, parent: 0, op: 'A' }, { id: 1, parent: 2, op: 'B' }, { id: 2, parent: 0, op: 'C' }]);
  assert.deepEqual(roots.map(r => r.node.op), ['A', 'B']);
  assert.deepEqual(roots[0].kids.map(k => k.node.op), ['C']);
});

test('the cost share is clamped and gets a colour step', () => {
  assert.equal(pure.qhPlanCostPct({ costPct: 140 }), 100);
  assert.equal(pure.qhPlanCostPct({ costPct: -3 }), 0);
  assert.equal(pure.qhPlanCostPct({}), null);
  assert.deepEqual([5, 20, 49.9, 50, null].map(pure.qhPlanCostLevel), ['low', 'med', 'med', 'high', 'none']);
});

test('the mock plan carries the numbers of the graphic plan', () => {
  const p = pure.qhExplainPlan('SELECT * FROM orders o JOIN users u ON u.id = o.user_id LIMIT 10', null);
  const ids = p.nodes.map(n => n.id);
  assert.deepEqual(ids, p.nodes.map((_, i) => i));
  assert.equal(p.nodes[0].parent, null);
  for (const n of p.nodes.slice(1)) assert.ok(n.parent != null && n.parent < n.id, n.op + ' has an earlier parent');
  for (const n of p.nodes) {
    assert.equal(typeof n.costPct, 'number', n.op);
    assert.ok(n.costPct >= 0 && n.costPct <= 100, n.op);
    assert.equal(typeof n.totalCost, 'number', n.op);
  }
  assert.ok(p.nodes.some(n => n.joinType === 'Inner'));
});

test('the tree renders the parent and child structure, root at the top', opts, () => {
  const ui = mount();
  const tree = ui.doc.querySelector('.qh-pg-tree');
  assert.ok(tree, 'the tree is the default view');
  const top = [...tree.children];
  assert.equal(top.length, 1);
  assert.equal(opOf(top[0]), 'Limit');
  assert.equal(kidsOf(top[0]).length, 1);
  const join = kidsOf(top[0])[0];
  assert.equal(opOf(join), 'Hash Join');
  const kids = kidsOf(join);
  assert.deepEqual(kids.map(opOf), ['Seq Scan', 'Hash']);
  assert.deepEqual(kidsOf(kids[0]), [], 'a leaf has no child list');
  assert.deepEqual(kidsOf(kids[1]).map(opOf), ['Index Scan']);
  assert.equal(ui.doc.querySelector('.qh-plan-node'), null, 'no list rows in the tree view');
});

test('each box shows the relation, the rows and a cost bar as wide as costPct', opts, () => {
  const ui = mount();
  const scan = box(ui, 2);
  assert.equal(scan.querySelector('.qh-pg-rel').textContent, 'orders');
  assert.match(scan.querySelector('.qh-pg-rows').textContent, /^est\. 200.000 rows$/);
  const fill = scan.querySelector('.qh-pg-fill');
  assert.equal(fill.style.width, '60%');
  assert.equal(fill.getAttribute('data-cost'), 'high');
  assert.equal(box(ui, 4).querySelector('.qh-pg-fill').style.width, '20%');
  assert.equal(box(ui, 4).querySelector('.qh-pg-fill').getAttribute('data-cost'), 'med');
  assert.equal(box(ui, 4).querySelector('.qh-pg-rel').textContent, 'users · users_pkey');
  assert.equal(box(ui, 3).querySelector('.qh-pg-fill').style.width, '0%');
});

test('a large seq scan box has the warn style; the others do not', opts, () => {
  const ui = mount();
  assert.ok(box(ui, 2).classList.contains('is-warn'));
  assert.equal(box(ui, 2).querySelector('.qh-pg-warn').textContent, 'seq scan');
  for (const id of [0, 1, 3, 4]) {
    assert.ok(!box(ui, id).classList.contains('is-warn'), 'node ' + id);
    assert.equal(box(ui, id).querySelector('.qh-pg-warn'), null, 'node ' + id);
  }
});

test('the hover text of a box holds the full detail', opts, () => {
  const ui = mount();
  const tip = box(ui, 1).getAttribute('title');
  assert.match(tip, /^Hash Join\n/);
  assert.match(tip, /Join type: Inner/);
  assert.match(tip, /Row width: 48 bytes/);
  assert.match(tip, /Cost: 5\.5 to 90/);
  assert.match(tip, /Own cost: 10% of the plan/);
});

test('the toggle switches to the list and the choice is kept', opts, () => {
  const ui = mount();
  assert.equal(ui.win.localStorage.getItem('qh.planview.v1'), 'tree');
  const listBtn = ui.doc.querySelector('[data-plan-view="list"]');
  assert.equal(listBtn.getAttribute('aria-pressed'), 'false');
  ui.click(listBtn);
  assert.equal(ui.win.localStorage.getItem('qh.planview.v1'), 'list');
  assert.equal(ui.doc.querySelector('.qh-pg-tree'), null);
  assert.equal(ui.doc.querySelector('[data-plan-view="list"]').getAttribute('aria-pressed'), 'true');
  // A new mount reads the kept choice.
  const again = mount('list');
  assert.ok(again.doc.querySelector('.qh-plan-tree'));
  assert.equal(again.doc.querySelector('.qh-pg-tree'), null);
});

test('the list view is the old list: indent, arrows, detail and the warn row', opts, () => {
  const ui = mount('list');
  const rows = [...ui.doc.querySelectorAll('.qh-plan-tree .qh-plan-node')];
  assert.equal(rows.length, NODES.length);
  assert.deepEqual(rows.map(r => r.style.paddingLeft), ['10px', '32px', '54px', '54px', '76px']);
  assert.equal(rows[0].querySelector('.qh-plan-arrow'), null);
  assert.ok(rows[1].querySelector('.qh-plan-arrow'));
  assert.equal(rows[2].querySelector('.qh-plan-detail').textContent, NODES[2].detail);
  assert.ok(rows[2].classList.contains('is-warn'));
  assert.equal(rows[2].querySelector('.qh-plan-warn').textContent, 'seq scan');
  assert.match(ui.doc.querySelector('.qh-plan-meta').textContent, /^Planning: 0\.12 ms · est\. 10 rows · Limit$/);
});

test('the plan view key syncs with the other UI preferences', () => {
  assert.ok(pure.QH_PREFS_SYNC_KEYS.includes('qh.planview.v1'));
  assert.equal(pure.QH_PLANVIEW_KEY, 'qh.planview.v1');
});

test('the CSS colours the bar and the lines only with theme tokens', () => {
  const css = web('QueryHub.html');
  const rules = css.split('\n').filter(l => /\.qh-pg-|\.qh-plan-graph|\.qh-plan-viewseg|\.qh-plan-cut/.test(l));
  assert.ok(rules.length > 5, 'the graphic plan rules are missing');
  for (const r of rules) assert.ok(!/#[0-9a-f]{3,8}\b|rgba?\(/i.test(r), 'a raw colour: ' + r);
  assert.match(css, /\.qh-pg-fill\[data-cost="high"\]\s*\{[^}]*var\(--danger-solid-light\)/);
  assert.match(css, /\.qh-pg-scroll\s*\{[^}]*overflow-x:\s*auto/);
});
