// The "UPDATE/DELETE without WHERE" hint reads each statement alone. A WHERE in
// a subquery or in another statement must not hide it, and a word in a string
// is data.
import test from 'node:test';
import assert from 'node:assert/strict';

import { bareWindow, loadInto } from './_load.mjs';

const H = loadInto(bareWindow(), 'qh-data.jsx');
const NO_WHERE = 'UPDATE or DELETE without WHERE changes every row.';
const hasHint = (sql) => H.qhRiskHints(sql, H.qhClassify(sql)).some((h) => h.text === NO_WHERE);

test('a write with its own WHERE gets no hint', () => {
  assert.equal(hasHint('update t set a = 1 where id = 2'), false);
  assert.equal(hasHint('delete from t where id = 2'), false);
});

test('a write without WHERE gets the hint', () => {
  assert.equal(hasHint('update t set a = 1'), true);
  assert.equal(hasHint('delete from t'), true);
});

test('the WHERE of another statement does not hide the hint', () => {
  assert.equal(hasHint('delete from t; select * from u where id = 1'), true);
  assert.equal(hasHint('select * from u where id = 1; update t set a = 1'), true);
});

test('the WHERE of a subquery does not hide the hint', () => {
  assert.equal(hasHint('update t set a = (select max(b) from u where u.id = 3)'), true);
  assert.equal(hasHint('update t set a = 1 where id in (select id from u where x = 1)'), false);
});

test('a word in a string or a comment is data', () => {
  assert.equal(hasHint("select 'update now' from t"), false);
  assert.equal(hasHint("update t set note = 'where is it'"), true);
  assert.equal(hasHint('update t set a = 1 -- where id = 2'), true);
  assert.equal(hasHint('update t set a = 1 /* where id = 2 */'), true);
});
