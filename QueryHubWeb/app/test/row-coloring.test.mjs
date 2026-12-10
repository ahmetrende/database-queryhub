// Colour rules of the result grid (2026-12-10): the pure matcher in
// qh-results-tools.jsx and the stored shape in qh-data.jsx.
import test from 'node:test';
import assert from 'node:assert/strict';

import { bareWindow, loadInto } from './_load.mjs';

const w = loadInto(bareWindow(), 'qh-data.jsx', 'qh-results-tools.jsx');

const rule = (p) => ({ col: '', op: 'eq', value: '', color: 'accent', scope: 'cell', ...p });
const plain = () => ({ isNull: false, masked: false });
const paint = (rules, cols, row, info = plain) => w.qhCrPaint(w.qhCrCompile(rules), cols, row, info);

test('two numbers compare as numbers, anything else compares as text', () => {
  assert.ok(w.qhCrCompare('10', '9') > 0, '10 > 9 as numbers');
  assert.ok(w.qhCrCompare('10', '9x') < 0, "'10' < '9x' as text");
  assert.equal(w.qhCrCompare('1.0', '1'), 0);
  assert.equal(w.qhCrCompare(' 42 ', '42'), 0, 'spaces around a number do not count');
  assert.ok(w.qhCrCompare('9007199254740993', '9007199254740992') > 0, 'big ids keep their order');
  const gt9 = [rule({ col: 'n', op: 'gt', value: '9', color: 'red' })];
  assert.deepEqual(paint(gt9, ['n'], { n: '10' }).cells, { n: 'red' });
  assert.equal(paint(gt9, ['n'], { n: '10x' }).cells, null, 'text 10x is before 9');
  assert.equal(paint([rule({ col: 'n', op: 'eq', value: '5' })], ['n'], { n: 5 }).cells.n, 'accent', 'a number value from JSON');
});

test('a NULL matches only "is null" and "is not null"', () => {
  const nul = () => ({ isNull: true, masked: false });
  assert.deepEqual(paint([rule({ op: 'null', color: 'grey' })], ['a'], { a: null }, nul).cells, { a: 'grey' });
  assert.equal(paint([rule({ op: 'notnull' })], ['a'], { a: null }, nul).cells, null);
  assert.equal(paint([rule({ op: 'eq', value: '' })], ['a'], { a: null }, nul).cells, null, 'NULL is not equal to empty text');
  assert.equal(paint([rule({ op: 'ne', value: 'x' })], ['a'], { a: null }, nul).cells, null, 'NULL is not different either');
  assert.deepEqual(paint([rule({ op: 'notnull', color: 'amber' })], ['a'], { a: 'v' }).cells, { a: 'amber' });
});

test('a regular expression that does not compile is ignored with an error', () => {
  const compiled = w.qhCrCompile([rule({ op: 'regex', value: '(', color: 'red' }), rule({ op: 'contains', value: 'AB', color: 'grey' })]);
  assert.equal(compiled[0].ok, false);
  assert.match(compiled[0].error, /not valid/);
  assert.equal(compiled[1].ok, true);
  const out = w.qhCrPaint(compiled, ['a'], { a: 'xab(' }, plain);
  assert.deepEqual(out.cells, { a: 'grey' }, 'the next rule still applies, contains ignores case');
  const ok = w.qhCrCompile([rule({ op: 'regex', value: '^err-\\d+$' })]);
  assert.equal(ok[0].error, '');
  assert.equal(w.qhCrPaint(ok, ['a'], { a: 'err-12' }, plain).cells.a, 'accent');
  assert.equal(w.qhCrPaint(ok, ['a'], { a: 'err-x' }, plain).cells, null);
  assert.equal(w.qhCrCompile([rule({ op: 'gt', value: '' })])[0].ok, false, 'a compare with no value is off');
});

test('a masked cell never matches, not even "is null" or "is not null"', () => {
  const info = (c) => ({ isNull: false, masked: c === 'email' });
  const rules = [rule({ op: 'notnull', color: 'red' }), rule({ op: 'null', color: 'grey' }), rule({ op: 'contains', value: '*' })];
  const out = paint(rules, ['email', 'id'], { email: '****', id: '7' }, info);
  assert.deepEqual(out.cells, { id: 'red' }, 'only the plain column is coloured');
  const rowRule = [rule({ col: 'email', op: 'regex', value: '.', scope: 'row', color: 'amber' })];
  assert.equal(paint(rowRule, ['email', 'id'], { email: '****', id: '7' }, info).row, null);
  assert.equal(paint(rowRule, ['email', 'id'], { email: 'a@b', id: '7' }).row, 'amber', 'the same rule matches an unmasked value');
});

test('a row rule colours the row, a cell rule colours its cell', () => {
  const rules = [
    rule({ col: 'status', op: 'eq', value: 'failed', scope: 'row', color: 'red' }),
    rule({ col: 'amount', op: 'ge', value: '1000', scope: 'cell', color: 'amber' }),
  ];
  const cols = ['status', 'amount', 'note'];
  assert.deepEqual(paint(rules, cols, { status: 'failed', amount: '1500', note: '' }), { row: 'red', cells: { amount: 'amber' } });
  assert.deepEqual(paint(rules, cols, { status: 'ok', amount: '999.5', note: '' }), { row: null, cells: null });
  const anyCol = [rule({ op: 'starts', value: 'WARN', scope: 'row', color: 'grey' })];
  assert.equal(paint(anyCol, cols, { status: 'ok', amount: '1', note: 'warn: low' }).row, 'grey', 'any column checks every column');
  assert.equal(paint([rule({ col: 'gone', op: 'notnull', scope: 'row' })], cols, { status: 'ok' }).row, null,
    'a column the result does not have never matches');
});

test('the first rule that matches wins', () => {
  const a = rule({ col: 'n', op: 'gt', value: '1', color: 'accent' });
  const b = rule({ col: 'n', op: 'gt', value: '5', color: 'red' });
  assert.equal(paint([a, b], ['n'], { n: '9' }).cells.n, 'accent');
  assert.equal(paint([b, a], ['n'], { n: '9' }).cells.n, 'red');
  assert.equal(paint([b, a], ['n'], { n: '3' }).cells.n, 'accent', 'a rule that does not match passes to the next');
  const r1 = rule({ op: 'notnull', scope: 'row', color: 'grey' });
  const r2 = rule({ op: 'notnull', scope: 'row', color: 'red2' });
  assert.equal(paint([r1, r2], ['n'], { n: '1' }).row, 'grey');
});

test('a tab stores only the rule definitions, in a fixed shape', () => {
  const junk = [
    { col: 'n', op: 'gt', value: 10, color: 'nope', scope: 'whole', extra: 'drop me' },
    { col: 5, op: 'bogus', value: 'x' },
    null,
    { op: 'regex', value: 'x'.repeat(600), color: 'red', scope: 'row' },
  ];
  const rec = w.qhWorkspaceSlim([
    { id: 't1', name: 'A', sql: 'select 1', colorRules: junk, result: { rows: [{ n: 'secret' }] } },
    { id: 't2', name: 'B', sql: 'select 2', colorRules: [] },
  ], 't1', 1000);
  assert.deepEqual(rec.tabs[0].colorRules, [
    { col: 'n', op: 'gt', value: '10', color: 'accent', scope: 'cell' },
    { col: '', op: 'regex', value: 'x'.repeat(500), color: 'red', scope: 'row' },
  ]);
  assert.equal('result' in rec.tabs[0], false, 'no result value goes to storage');
  assert.equal('colorRules' in rec.tabs[1], false, 'a tab with no rules keeps the old shape');
  const back = w.qhWsHydrate(JSON.parse(JSON.stringify(rec.tabs[0])), 1000);
  assert.deepEqual(back.colorRules, rec.tabs[0].colorRules, 'a reload keeps the rules');
  assert.equal('colorRules' in w.qhWsHydrate(rec.tabs[1], 1000), false);
  const many = Array.from({ length: 30 }, () => ({ op: 'null' }));
  assert.equal(w.qhCrNormalize(many).length, w.QH_CR_MAX);
  const base = { id: 't1', kind: undefined, name: 'A', sql: 's' };
  assert.notEqual(w.qhWsTabRow({ ...base, colorRules: [rule({ op: 'null' })] }), w.qhWsTabRow(base), 'the merge sees a rule change');
  assert.equal(w.qhWsTabRow({ ...base, colorRules: [] }), w.qhWsTabRow(base), 'no rules and an empty list are the same');
});
