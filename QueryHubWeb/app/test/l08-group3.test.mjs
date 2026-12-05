// L-08 group 3: the editor reads the right relation and writes the right SQL
// text before anything runs.
//
//   * 18: index completion after `schema.` lists that schema's indexes only.
//   * 17: the token reader keeps E'..' strings, nested block comments and
//     dollar tags with digits or other letters as one token.
//   * 16: a composite foreign key joins on all its pairs or not at all, and a
//     foreign key to another schema is not used.
//   * 15: related rows keep the foreign key's schema, and offer nothing when
//     the target table cannot be found exactly.
import test from 'node:test';
import assert from 'node:assert/strict';

import { bareWindow, loadInto } from './_load.mjs';

const W = loadInto(bareWindow(), 'qh-data.jsx', 'qh-modal.jsx', 'qh-login.jsx', 'qh-editor.jsx',
  'qh-results-tools.jsx', 'qh-result-download.jsx', 'qh-panels.jsx');

const split = (sql) => [sql.replace('|', ''), sql.indexOf('|')];
const col = (name, type, extra = {}) => ({ name, type, nullable: false, pk: false, pii: false, fk: null, ...extra });
const ident = (n) => n;

// ---------- 18: index completion ----------

const IX_SCHEMA = {
  tables: ['orders'],
  columns: ['id', 'user_id'],
  dbs: [],
  tableCols: { orders: ['id', 'user_id'] },
  tableColsQ: {},
  qualify: { orders: null },
  systemTables: [],
  functions: [],
  functionKind: {},
  schemas: ['sales', 'archive'],
  tableInfo: {},
  tableInfoQ: {
    'sales.orders': { schema: 'sales', approxRows: 10, indexes: [{ name: 'ix_orders_user', cols: ['user_id'], unique: false }] },
    'archive.orders': { schema: 'archive', approxRows: 10, indexes: [{ name: 'ix_old_orders', cols: ['id'], unique: false }] },
  },
};
const ixTexts = (sql) => {
  const [t, c] = split(sql);
  const r = W.qhBuildSuggest(t, c, IX_SCHEMA, 'postgres');
  return (r ? r.items : []).filter(i => i.type === 'index').map(i => i.text);
};

test('DROP INDEX archive. lists only the indexes of the archive schema', () => {
  assert.deepEqual(ixTexts('DROP INDEX archive.ix|'), ['ix_old_orders']);
  assert.deepEqual(ixTexts('DROP INDEX sales.ix|'), ['ix_orders_user']);
});

test('DROP INDEX without a schema still lists every schema, qualified', () => {
  assert.deepEqual(ixTexts('DROP INDEX ix|').sort(), ['archive.ix_old_orders', 'sales.ix_orders_user']);
});

// ---------- 17: token reader and star expansion ----------

test("an E'..' string with a backslash-escaped quote is one string token", () => {
  const toks = W.qhSqlTokens("SELECT E'it\\'s * x', 1");
  assert.deepEqual(toks.map(t => t.k), ['word', 'str', 'p', 'num']);
  assert.equal(toks[1].v, "E'it\\'s * x'");
});

test('a nested block comment is one comment', () => {
  const toks = W.qhSqlTokens('/* a /* b */ c */ SELECT 1');
  assert.deepEqual(toks.map(t => t.v), ['SELECT', '1']);
  const kept = W.qhSqlTokens('/* a /* b */ c */ SELECT 1', true);
  assert.equal(kept[0].k, 'cmt');
  assert.equal(kept[0].v, '/* a /* b */ c */');
});

test('a dollar tag with digits or other letters opens one string', () => {
  assert.deepEqual(W.qhSqlTokens('$a1$ x * y $a1$').map(t => t.k), ['str']);
  assert.deepEqual(W.qhSqlTokens('$tag_λ$ y $tag_λ$ z').map(t => t.k), ['str', 'word']);
  // $1 is a parameter, not a tag.
  assert.ok(!W.qhSqlTokens('select $1, $2').some(t => t.k === 'str'));
});

const STAR_SCHEMA = {
  tables: ['users', 'shops'],
  columns: ['id', 'email', 'name'],
  dbs: [],
  tableCols: { users: ['id', 'email'], shops: ['id', 'name'] },
  tableColsQ: { 'app.users': ['id', 'email'], 'app.shops': ['id', 'name'] },
  qualify: { users: 'app.users', shops: 'app.shops' },
};

test('star expansion reads the FROM after a nested comment, not a table inside it', () => {
  const sql = 'SELECT * FROM /* old /* note */ FROM shops */ users';
  const r = W.qhStarExpansion(sql, 8, STAR_SCHEMA, 'postgres', null);
  assert.ok(r, 'the star expands');
  assert.equal(r.kind, 'ready');
  assert.equal(r.text, 'id, email');
});

// ---------- 16: join pairs ----------

const LINES = [
  col('tenant', 'int4', { fk: 'sales.orders.tenant', fkCols: ['tenant', 'order_id'] }),
  col('order_id', 'int8', { fk: 'sales.orders.id', fkCols: ['tenant', 'order_id'] }),
];
const ORDERS = [col('tenant', 'int4'), col('id', 'int8', { pk: true })];

test('a composite foreign key gives one condition with all its pairs', () => {
  const pairs = W.qhJoinPairs('lines', LINES, 'orders', ORDERS, 'warehouse', 'sales');
  assert.equal(pairs.length, 1);
  assert.equal(pairs[0].fk, true);
  assert.equal(W.qhJoinOnText(pairs[0], 'l', 'o', ident), 'l.tenant = o.tenant AND l.order_id = o.id');
});

test('a composite foreign key with a missing column gives no foreign key condition', () => {
  const pairs = W.qhJoinPairs('lines', LINES, 'orders', [col('id', 'int8', { pk: true })], 'warehouse', 'sales');
  assert.deepEqual(pairs.filter(p => p.fk), []);
});

test('a foreign key to a table of another schema is not used', () => {
  const ords = [col('id', 'int8', { pk: true }), col('user_id', 'int8', { fk: 'app.users.id' })];
  const users = [col('id', 'int8', { pk: true }), col('email', 'text')];
  assert.deepEqual(W.qhJoinPairs('orders', ords, 'users', users, 'sales', 'legacy'), []);
  assert.equal(W.qhJoinPairs('orders', ords, 'users', users, 'sales', 'app').length, 1);
});

test('the join script writes every pair of a composite foreign key', () => {
  const sql = W.qhJoinScript([{ schema: 'warehouse', name: 'lines', columns: LINES },
                              { schema: 'sales', name: 'orders', columns: ORDERS }], null, 'postgres');
  assert.match(sql, /JOIN sales\.orders (\w+) ON \1\.tenant = (\w+)\.tenant AND \1\.id = \2\.order_id/);
});

// ---------- 15: related rows ----------

test('related rows keep the schema of the foreign key', () => {
  const sch = {
    tableMetaQ: { 'sales.orders': [col('id', 'int8', { pk: true }), col('user_id', 'int8', { fk: 'app.users.id' })] },
    tableMeta: {},
    qualify: { orders: 'sales.orders', users: null },
  };
  assert.deepEqual(W.qhResultFks('SELECT * FROM sales.orders', sch),
    [{ col: 'user_id', refTable: 'app.users', refCol: 'id' }]);
  assert.equal(W.qhRelatedSql({ table: 'app.users', col: 'id', value: 7 }), 'SELECT * FROM app.users WHERE id = 7;');
});

test('a foreign key without a schema to a name in two schemas offers nothing', () => {
  const sch = {
    tableMetaQ: { 'sales.orders': [col('id', 'int8', { pk: true }), col('user_id', 'int8', { fk: 'users.id' })] },
    tableMeta: {},
    qualify: { orders: 'sales.orders', users: null },
  };
  assert.deepEqual(W.qhResultFks('SELECT * FROM sales.orders', sch), []);
});

test('referencing tables count only when the foreign key names this schema', () => {
  const users = [col('id', 'int8', { pk: true })];
  const base = { tableMeta: {}, qualify: { users: null, orders: 'sales.orders' } };
  const bare = { ...base, tableMetaQ: { 'app.users': users, 'legacy.users': users,
    'sales.orders': [col('id', 'int8', { pk: true }), col('user_id', 'int8', { fk: 'users.id' })] } };
  assert.deepEqual(W.qhResultRefs('SELECT * FROM app.users', bare), []);
  const named = { ...base, tableMetaQ: { 'app.users': users, 'legacy.users': users,
    'sales.orders': [col('id', 'int8', { pk: true }), col('user_id', 'int8', { fk: 'legacy.users.id' })] } };
  assert.deepEqual(W.qhResultRefs('SELECT * FROM app.users', named), []);
  assert.deepEqual(W.qhResultRefs('SELECT * FROM legacy.users', named),
    [{ table: 'sales.orders', col: 'user_id', refCol: 'id' }]);
});
