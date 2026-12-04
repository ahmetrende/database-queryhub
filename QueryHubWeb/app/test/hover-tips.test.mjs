// Every hover text waits the same pause and looks the same (2026-12-02).
//
//   * A `title` shows as the app's dark label after QH_HOVER_TIP_MS, not as the
//     browser's tooltip after about a second. While the label is pending or
//     shown, the text sits in `data-qh-title` and the `title` is empty.
//   * The tree's row label and the CSS pills (icon tabs, view buttons,
//     [data-kbd]) wait the same time. `--qh-tip-delay` in QueryHub.html equals
//     QH_HOVER_TIP_MS.
//   * The IdP panel uses the same delay (HoverTips).
import test from 'node:test';
import assert from 'node:assert/strict';

import { page, jsdomOpts, web } from './_mount.mjs';

const wait = (ms) => new Promise((r) => setTimeout(r, ms));

function setup() {
  const ui = page(['qh-data.jsx', 'qh-modal.jsx', 'qh-login.jsx', 'qh-editor.jsx', 'qh-panels.jsx']);
  const { win, doc } = ui;
  const uninstall = win.qhInstallHoverTips(doc);
  const host = doc.createElement('div');
  doc.body.appendChild(host);
  const over = (el, from) => el.dispatchEvent(new win.MouseEvent('mouseover', { bubbles: true, relatedTarget: from || null }));
  const out = (el, to) => el.dispatchEvent(new win.MouseEvent('mouseout', { bubbles: true, relatedTarget: to || null }));
  const label = () => doc.querySelector('.qh-tip-ui');
  return { ...ui, host, over, out, label, uninstall };
}

test('one delay for every hover text: JS constant, CSS variable and tree', jsdomOpts, () => {
  const { win, uninstall } = setup();
  assert.equal(win.QH_HOVER_TIP_MS, 300);
  const html = web('QueryHub.html');
  assert.match(html, /--qh-tip-delay:\s*300ms/);
  for (const sel of ['.qh-side-tab:not(.is-active):hover > span', '[data-kbd]:hover::after', '.qh-treeview button:hover > span']) {
    const i = html.indexOf(sel);
    assert.ok(i >= 0, sel + ' is in the stylesheet');
    const rule = html.slice(i, html.indexOf('}', i));
    assert.match(rule, /transition-delay:\s*var\(--qh-tip-delay\)/, sel + ' waits the shared delay');
  }
  const panels = web('qh-panels.jsx');
  assert.doesNotMatch(panels, /\}, 480\)/, 'the tree no longer waits its own 480 ms');
  assert.match(panels, /\}, QH_HOVER_TIP_MS\);/, 'the tree waits the shared delay');
  assert.match(web('qh-app.jsx'), /React\.useEffect\(\(\) => qhInstallHoverTips\(document\), \[\]\);/, 'the app installs the layer');
  uninstall();
});

test('a title shows as the app label after the delay, then comes back on leave', jsdomOpts, async () => {
  const { doc, host, over, out, label, uninstall } = setup();
  host.innerHTML = '<button title="Copy the name">x</button><span id="away">y</span>';
  const btn = host.querySelector('button');
  over(btn);
  assert.equal(btn.getAttribute('title'), '', 'the browser tooltip is blocked at once');
  assert.equal(btn.getAttribute('data-qh-title'), 'Copy the name');
  assert.equal(label(), null, 'nothing shows before the delay');
  await wait(350);
  assert.ok(label(), 'the label shows after the delay');
  assert.equal(label().textContent, 'Copy the name');
  assert.equal(label().getAttribute('role'), 'tooltip');
  assert.equal(label().parentNode, doc.body);
  out(btn, doc.getElementById('away'));
  assert.equal(label(), null, 'leaving hides it');
  assert.equal(btn.getAttribute('title'), 'Copy the name', 'the title comes back');
  assert.equal(btn.hasAttribute('data-qh-title'), false);
  uninstall();
});

test('moving inside the element keeps one label, a child title takes over', jsdomOpts, async () => {
  const { host, over, out, label, uninstall } = setup();
  host.innerHTML = '<div title="Row"><span id="a">a</span><span id="b" title="Child">b</span></div>';
  const row = host.firstChild;
  const a = host.querySelector('#a');
  const b = host.querySelector('#b');
  over(a);
  assert.equal(row.getAttribute('data-qh-title'), 'Row', 'a plain child shows its parent title');
  out(a, row);
  over(row, a);
  await wait(350);
  assert.equal(label().textContent, 'Row');
  out(row, b);
  over(b, row);
  assert.equal(row.getAttribute('title'), 'Row', 'the parent gets its title back');
  assert.equal(label(), null);
  await wait(350);
  assert.equal(label().textContent, 'Child');
  uninstall();
});

test('the label follows React: a new title redraws it, a removed title ends it', jsdomOpts, async () => {
  const { host, over, label, uninstall } = setup();
  host.innerHTML = '<button title="Run">x</button>';
  const btn = host.querySelector('button');
  over(btn);
  await wait(350);
  btn.setAttribute('title', 'Waiting for a DBA');
  await wait(0);
  assert.equal(btn.getAttribute('title'), '', 'the new text is held as well');
  assert.equal(btn.getAttribute('data-qh-title'), 'Waiting for a DBA');
  assert.equal(label().textContent, 'Waiting for a DBA');
  btn.removeAttribute('title');
  await wait(0);
  assert.equal(label(), null);
  assert.equal(btn.hasAttribute('data-qh-title'), false);
  assert.equal(btn.hasAttribute('title'), false, 'a removed title stays removed');
  uninstall();
});

test('a press and Escape hide the label but keep the title held until leave', jsdomOpts, async () => {
  const { win, doc, host, over, out, label, uninstall } = setup();
  host.innerHTML = '<button title="Save">x</button>';
  const btn = host.querySelector('button');
  over(btn);
  await wait(350);
  btn.dispatchEvent(new win.MouseEvent('mousedown', { bubbles: true }));
  assert.equal(label(), null, 'a press hides it');
  assert.equal(btn.getAttribute('title'), '', 'no browser tooltip under the resting pointer');
  out(btn, null);
  assert.equal(btn.getAttribute('title'), 'Save');
  over(btn);
  await wait(350);
  doc.dispatchEvent(new win.KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
  assert.equal(label(), null, 'Escape hides it');
  over(btn, null);
  await wait(350);
  assert.equal(label(), null, 'it stays hidden until the pointer leaves');
  uninstall();
});

test('lines, shortcut keys and iframes', jsdomOpts, async () => {
  const { host, over, out, label, uninstall } = setup();
  host.innerHTML = '<button id="m" title="orders&#10;public · 12 columns">m</button>'
    + '<button id="k" title="Make the statement read-only." data-kbd="F5">k</button>'
    + '<iframe title="HTML view of body"></iframe>';
  const m = host.querySelector('#m');
  over(m);
  await wait(350);
  const lines = [...label().children];
  assert.deepEqual(lines.map((x) => x.className), ['qh-tip-t', 'qh-tip-s'], 'first line is the title, the rest is detail');
  out(m, null);
  const k = host.querySelector('#k');
  over(k);
  await wait(350);
  assert.deepEqual([...label().children].map((x) => x.textContent), ['Make the statement read-only.', 'F5'], 'the keys join the label');
  out(k, null);
  const frame = host.querySelector('iframe');
  over(frame);
  assert.equal(frame.getAttribute('title'), 'HTML view of body', 'an iframe title is not a hover text');
  await wait(350);
  assert.equal(label(), null);
  uninstall();
});

test('uninstall gives every title back and stops listening', jsdomOpts, async () => {
  const { doc, host, over, label, uninstall } = setup();
  host.innerHTML = '<button title="Stop">x</button>';
  const btn = host.querySelector('button');
  over(btn);
  uninstall();
  assert.equal(btn.getAttribute('title'), 'Stop');
  over(btn);
  await wait(350);
  assert.equal(label(), null);
  assert.equal(doc.__qhHoverTips, undefined);
});

// ---------- the tree's row label and a titled part of the row ----------

const CONNS = [
  { id: 'old-box', name: 'old-box', engine: 'PostgreSQL 15', env: 'production', disabled: true,
    databases: [{ id: 'legacy', name: 'legacy', tier: 'RO', tables: [] }] },
];

function mountTree() {
  const ui = page(['qh-data.jsx', 'qh-modal.jsx', 'qh-login.jsx', 'qh-editor.jsx', 'qh-panels.jsx'], {
    prep: (win) => { win.localStorage.setItem('qh.treeview.v1', 'servers'); },
  });
  const noop = () => {};
  ui.render(ui.React.createElement(ui.win.Sidebar, {
    mode: 'conns', setMode: noop, conns: CONNS, connsLoading: false, schemaCache: {}, onLoadSchema: noop, onLoadRoles: noop, rolesCache: {},
    active: null, onPick: noop, bindOnClick: false, saved: [], onLoadSaved: noop, onDeleteSaved: noop,
    sessions: [], scheduled: [], history: [], onLoadHistory: noop, onNewQuery: noop, onNewTab: noop, onOpenTable: noop,
    onRequestEndpoint: noop, onRequestAuto: noop, onToast: noop, canRefresh: false, isSuper: false }));
  return ui;
}

test('the tree label waits the shared delay, and a titled part of the row shows only its own label', jsdomOpts, async () => {
  const ui = mountTree();
  const { win, doc, React } = ui;
  const uninstall = win.qhInstallHoverTips(doc);
  const row = ui.all('.qh-tr').find((e) => (e.querySelector('.qh-tr-label') || {}).textContent === 'old-box');
  const icon = row.querySelector('.qh-conn-off.is-icon');
  assert.ok(icon && icon.getAttribute('title'), 'the disabled icon has its own title');
  const treeTip = () => doc.querySelector('.qh-tip:not(.qh-tip-ui)');
  const over = (el) => el.dispatchEvent(new win.MouseEvent('mouseover', { bubbles: true }));
  await React.act(async () => { over(row.querySelector('.qh-tr-label')); await wait(150); });
  assert.equal(treeTip(), null, 'no tree label before the delay');
  await React.act(async () => { await wait(200); });
  assert.ok(treeTip(), 'the tree label after the delay');
  await React.act(async () => { over(icon); await wait(350); });
  assert.equal(treeTip(), null, 'the row label gives way');
  assert.match(doc.querySelector('.qh-tip-ui').textContent, /^Disabled/, 'the icon shows its own title');
  uninstall();
});
