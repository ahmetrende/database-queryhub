// A Jr DBA who asks for unmasked data gets the reason field.
//
// The server refuses an unmasked request of a Jr DBA that has no reason. The
// verdict of the server asks for a reason only when a person approves, so on
// a read the field never showed, and the person had no place to write one.
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, resolve } from 'node:path';

const HERE = dirname(fileURLToPath(import.meta.url));
const SRC = readFileSync(resolve(HERE, '..', 'src', 'qh-app.jsx'), 'utf8');
function piece(re, what) {
  const m = SRC.match(re);
  assert.ok(m, what + ' is not where this test expects it in qh-app.jsx');
  return m[0];
}
const rules = piece(/function qhNeedsWhy\([\s\S]*?\n}\n/, 'qhNeedsWhy')
  + piece(/const qhAsksUnmasked = [^\n]*\n/, 'qhAsksUnmasked')
  + piece(/function qhJrAsksReal\([\s\S]*?\n}\n/, 'qhJrAsksReal');
const { qhNeedsWhy, qhJrAsksReal } = new Function(rules + '\nreturn { qhNeedsWhy, qhJrAsksReal };')();

const JR = { level: 'jr_dba' };
const READ = { requiresJustification: false, freeServer: false };

test('a Jr DBA who asks for unmasked data must give a reason', () => {
  assert.equal(qhNeedsWhy(READ, JR, { unmasked: true }), true);
});

test('a masked read of a Jr DBA needs no reason', () => {
  assert.equal(qhNeedsWhy(READ, JR, { unmasked: false }), false);
});

test('a free server needs no reason', () => {
  assert.equal(qhNeedsWhy({ ...READ, freeServer: true }, JR, { unmasked: true }), false);
});

test('other people keep the answer of the server', () => {
  assert.equal(qhNeedsWhy(READ, { role: 'super' }, { unmasked: true }), false);
  assert.equal(qhNeedsWhy({ requiresJustification: true }, null, {}), true);
  assert.equal(qhNeedsWhy(null, JR, { unmasked: true }), true);
  assert.equal(qhNeedsWhy(null, null, null), false);
});

test('the editor asks this function', () => {
  assert.match(SRC, /const needWhy = qhNeedsWhy\(server, user, tab\);/);
});

// ---- the look of the field ----------------------------------------------------

import { createRequire } from 'node:module';
import { transformSync } from 'esbuild';

const require_ = createRequire(import.meta.url);
const React = require_('react');
const { renderToStaticMarkup } = require_('react-dom/server');
const code = [
  piece(/const ICN_WHY = [^\n]*\n/, 'ICN_WHY'),
  piece(/const ICN_WHY_OK = [^\n]*\n/, 'ICN_WHY_OK'),
  piece(/const ICN_UNMASK = [^\n]*\n/, 'ICN_UNMASK'),
  piece(/function WhyBar\([\s\S]*?\n}\n/, 'WhyBar'),
].join('\n');
const WhyBar = new Function('React', transformSync(code + '\nreturn WhyBar;', {
  loader: 'jsx', jsx: 'transform', jsxFactory: 'React.createElement', jsxFragment: 'React.Fragment',
}).code)(React);
const render = (props) => renderToStaticMarkup(React.createElement(WhyBar, {
  show: true, need: true, value: '', onChange() {}, ...props }));

test('only a Jr DBA who asks for unmasked data gets the other look', () => {
  assert.equal(qhJrAsksReal(READ, JR, { unmasked: true }), true);
  assert.equal(qhJrAsksReal({ requiresJustification: true }, JR, { unmasked: false }), false);
  assert.equal(qhJrAsksReal(READ, { role: 'super' }, { unmasked: true }), false);
});

test('the field says what the reason is for', () => {
  const html = render({ unmask: true });
  assert.match(html, /class="qh-why is-unmask"/);
  assert.match(html, /Reason for unmasked data/);
  assert.match(html, /Write why you need it/);
  assert.match(render({ unmask: true, err: true }), /Write a reason first/);
});

test('a reason for an approver keeps its look', () => {
  const html = render({});
  assert.match(html, /class="qh-why"/);
  assert.doesNotMatch(html, /unmasked data/);
});

test('the stylesheet has the rule of the new look', () => {
  const css = readFileSync(resolve(HERE, '..', 'src', 'index.css'), 'utf8');
  assert.match(css, /\.qh-why\.is-unmask \{[^}]*danger-adaptive-light/);
});

test('no text on the page says "real values"', () => {
  for (const f of ['qh-app.jsx', 'qh-panels.jsx', 'qh-admin.jsx']) {
    const text = readFileSync(resolve(HERE, '..', 'src', f), 'utf8');
    const said = text.split('\n').filter(l => /real values/.test(l) && !/^\s*\/\//.test(l));
    assert.deepEqual(said, [], f);
  }
});

test('an admin with a DDL ceiling asks for unmasked data with a reason too', () => {
  const CAPPED = { level: 'capped' };
  assert.equal(qhJrAsksReal(READ, CAPPED, { unmasked: true }), true);
  assert.equal(qhNeedsWhy(READ, CAPPED, { unmasked: true }), true);
  assert.equal(qhNeedsWhy(READ, CAPPED, { unmasked: false }), false);
});
