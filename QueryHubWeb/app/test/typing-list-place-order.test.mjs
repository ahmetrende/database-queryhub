// The order of the typing list by place, Devart wave 3 (2026-12-20).
//
//   * F6: in a value position the FROM entries go above the columns. An entry
//     with an alias shows as an alias row, one without an alias as a table
//     row, in FROM order. No other table of the database is listed, and a
//     table that has an alias is not listed by its name.
//   * F7: the keywords of a place follow a fixed list per region
//     (qhKwRegion), not A-Z. A keyword that only one phrase can follow and
//     that cannot stand alone gives its row to the phrase: ORDER becomes
//     ORDER BY.
import test from 'node:test';
import assert from 'node:assert/strict';

import { bareWindow, loadInto } from './_load.mjs';

const W = loadInto(bareWindow(), 'qh-data.jsx', 'qh-editor.jsx');

const S = {
  tables: ['orders', 'users', 'order_items'],
  columns: ['id', 'user_id', 'total', 'email'],
  dbs: [],
  tableCols: { orders: ['id', 'user_id', 'total'], users: ['id', 'email'] },
};
const at = (sql) => [sql.replace('|', ''), sql.indexOf('|')];
const list = (sql, eng = 'postgres') => {
  const [t, c] = at(sql);
  const tok = t.slice(0, c).match(/[A-Za-z_][A-Za-z0-9_]*$/);
  return W.qhMergeFromColumns(W.qhBuildSuggest(t, c, S, eng, { force: true }),
    W.qhColumnList(t, c, S, eng, null, true), tok ? tok[0] : '');
};
const kws = (sql, eng = 'postgres') => {
  const [t, c] = at(sql);
  const s = W.qhBuildSuggest(t, c, S, eng, { force: true });
  return s ? s.items.filter(i => i.type === 'keyword').map(i => i.text) : [];
};

// ---------- F6: FROM entries above the columns ----------

test('the aliases of the FROM list come first, in FROM order', () => {
  const s = list('SELECT | FROM orders o JOIN users u ON u.id = o.user_id');
  const head = s.items.slice(0, 3).map(i => i.text + '/' + i.type);
  assert.deepEqual(head, ['o/alias', 'u/alias', 'o.id/column']);
  assert.equal(s.items[0].desc, 'orders', 'the row names the table of the alias');
});

test('a FROM table without an alias is a table row above the columns', () => {
  const s = list('SELECT | FROM orders');
  assert.equal(s.items[0].text, 'orders');
  assert.equal(s.items[0].type, 'table');
  assert.equal(s.items[1].type, 'column');
  assert.ok(!s.items.some(i => i.text === 'users' || i.text === 'order_items'), 'no table outside FROM');
});

test('a table that has an alias is listed by its alias only', () => {
  const s = list('SELECT | FROM orders o');
  assert.ok(s.items.some(i => i.text === 'o' && i.type === 'alias'));
  assert.ok(!s.items.some(i => i.type === 'table'), 'orders needs its alias here');
});

test('the typed alias is selected', () => {
  const s = list('SELECT u| FROM orders o JOIN users u ON u.id = o.user_id');
  assert.equal(s.items[s.sel].text, 'u');
  assert.equal(s.items[s.sel].type, 'alias');
});

test('an alias row is a plain name for the commit characters', () => {
  assert.ok(W.qhFullyTyped({ text: 'u', type: 'alias' }, 'u'));
});

// ---------- F7: keyword order by place ----------

test('after a condition AND and OR come first', () => {
  assert.equal(kws('SELECT * FROM orders WHERE id = 1 a|')[0], 'AND');
  assert.equal(kws('SELECT * FROM orders WHERE id = 1 o|')[0], 'OR');
  assert.equal(kws('SELECT * FROM orders WHERE id IN (SELECT id FROM users) o|')[0], 'OR', 'a subquery is skipped');
});

test('after an ORDER BY item ASC comes first, after a select item AS', () => {
  assert.equal(kws('SELECT * FROM orders ORDER BY id a|')[0], 'ASC');
  assert.equal(kws('SELECT id a|')[0], 'AS');
  assert.equal(kws('SELECT id f|')[0], 'FROM');
});

test('after a JOIN table ON comes first, after a FROM table AS', () => {
  assert.equal(kws('SELECT * FROM orders o JOIN users u o|')[0], 'ON');
  assert.equal(kws('SELECT * FROM orders o |')[0], 'AS');
});

test('statement words follow the statement order', () => {
  assert.deepEqual(kws('s|'), ['SELECT', 'SET']);
  assert.deepEqual(kws('d|'), ['DELETE', 'DELETE FROM', 'DROP']);
});

test('ORDER, GROUP, PARTITION and INNER give their row to their phrase', () => {
  assert.deepEqual(kws('SELECT * FROM orders gr|'), ['GROUP BY']);
  assert.deepEqual(kws('SELECT row_number() OVER (p|'), ['PARTITION BY']);
  const k = kws('SELECT * FROM orders o |');
  assert.ok(k.includes('INNER JOIN') && !k.includes('INNER'));
});

test('a keyword with more phrases stays, its phrases after it', () => {
  const k = kws('SELECT * FROM orders o c|', 'mssql');
  assert.deepEqual(k, ['CROSS APPLY', 'CROSS JOIN'], 'CROSS alone is no SQL');
  const is = kws('SELECT * FROM orders WHERE id = 1 i|');
  assert.deepEqual(is.slice(0, 3), ['IS', 'IS NOT NULL', 'IS NULL']);
});

test('NOT IN does not follow WHERE, NOT EXISTS does', () => {
  const k = kws('SELECT * FROM orders WHERE n|');
  assert.ok(k.includes('NOT EXISTS'));
  assert.ok(!k.includes('NOT IN') && !k.includes('NOT LIKE'));
  assert.ok(kws('SELECT * FROM orders WHERE id n|').includes('NOT IN'));
});

test('a phrase does not take the selection with no typed text', () => {
  const [t, c] = at('SELECT * FROM orders o |');
  const s = W.qhBuildSuggest(t, c, S, 'postgres', { force: true });
  assert.equal(s.items[s.sel].text, 'AS');
});

test('qhKwRegion names the region of the place', () => {
  assert.equal(W.qhKwRegion([], 'first'), 'first');
  assert.equal(W.qhKwRegion(['SELECT', 'A'], 'after'), 'select');
  assert.equal(W.qhKwRegion(['SELECT'], 'operand'), 'select.v');
  assert.equal(W.qhKwRegion(['SELECT', '*', 'FROM', 'T', 'WHERE', 'A', '=', '0'], 'after'), 'cond');
  assert.equal(W.qhKwRegion(['SELECT', '*', 'FROM', 'T', 'ORDER', 'BY', 'A'], 'after'), 'order');
  assert.equal(W.qhKwRegion(['SELECT', '*', 'FROM', 'T', 'JOIN', 'U'], 'after', true), 'ref.join');
});

test('a subquery in FROM is a FROM entry for the keyword order', () => {
  assert.equal(W.qhKwRegion(['SELECT', '*', 'FROM', '(', 'SELECT', '0', ')', 'X'], 'after'), 'ref');
  assert.equal(W.qhKwRegion(['SELECT', '*', 'FROM', 'T', 'JOIN', 'U', 'ON', 'A', '=', 'B'], 'after'), 'cond');
});
