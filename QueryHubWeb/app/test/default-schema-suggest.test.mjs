// The tab's default schema in the typing list (Devart A10, gap plan PR-8,
// 2026-12-11).
//
//   * A table of the default schema goes in bare: the search_path finds it.
//   * Those tables come before the other tables.
//   * A table of another schema keeps its schema.
//   * A name in two schemas goes in bare when one copy is in the default
//     schema, since the search_path takes that copy.
//   * The JOIN suggestion writes the table the same way.
import test from 'node:test';
import assert from 'node:assert/strict';
import { bareWindow, loadInto } from './_load.mjs';
import { web } from './_mount.mjs';

const W = loadInto(bareWindow(), 'qh-data.jsx', 'qh-editor.jsx');

const base = {
  tables: ['orders', 'order_items', 'orders', 'ord_log'],
  columns: [], dbs: [],
  tableColsQ: { 'sales.orders': ['id'], 'sales.order_items': ['id', 'order_id'], 'archive.orders': ['id'], 'archive.ord_log': ['id'] },
  qualify: { orders: null, order_items: 'sales.order_items', ord_log: 'archive.ord_log' },
};
const at = (sql, schema) => W.qhBuildSuggest(sql, sql.length, schema, 'postgres');
const pick = (r, label) => r.items.find(i => i.label === label);

test('without a default schema nothing changes', () => {
  const r = at('select * from ord', base);
  assert.equal(pick(r, 'order_items').text, 'sales.order_items');
  assert.equal(pick(r, 'ord_log').text, 'archive.ord_log');
  assert.equal(pick(r, 'orders').text, 'orders', 'two schemas: bare, as before');
});

test('a default-schema table goes in bare and comes first', () => {
  const r = at('select * from ord', { ...base, defaultSchema: 'archive' });
  assert.equal(pick(r, 'ord_log').text, 'ord_log');
  assert.equal(pick(r, 'order_items').text, 'sales.order_items', 'another schema keeps its schema');
  // ord_log and orders are both in archive: they come before order_items.
  const l = r.items.map(i => i.label);
  assert.deepEqual(l.slice(0, 2).sort(), ['ord_log', 'orders']);
  assert.equal(l[2], 'order_items');
});

test('the schema match is exact, as the quoted search_path is', () => {
  const r = at('select * from ord_', { ...base, defaultSchema: 'Archive' });
  assert.equal(pick(r, 'ord_log').text, 'archive.ord_log');
});

test('qhDefaultSchemaTables reads the qualified maps and qualify', () => {
  assert.deepEqual([...W.qhDefaultSchemaTables({ ...base, defaultSchema: 'sales' })].sort(), ['order_items', 'orders']);
  assert.equal(W.qhDefaultSchemaTables(base).size, 0);
  assert.equal(W.qhDefaultSchemaTables({ qualify: { t: 'x.t' }, defaultSchema: 'x' }).has('t'), true);
});

test('the JOIN suggestion writes a default-schema table bare', () => {
  const col = (name, extra = {}) => ({ name, type: 'int8', nullable: false, pk: false, pii: false, fk: null, ...extra });
  const ORDERS = [col('id', { pk: true })];
  const ITEMS = [col('id', { pk: true }), col('order_id', { fk: 'orders.id' })];
  const S = {
    tables: ['orders', 'order_items'], columns: ['id', 'order_id'], dbs: [],
    tableCols: { orders: ['id'], order_items: ['id', 'order_id'] },
    tableMeta: { orders: ORDERS, order_items: ITEMS }, tableMetaQ: {}, tableColsQ: {},
    qualify: { orders: 'sales.orders', order_items: 'sales.order_items' },
  };
  const sql = 'select * from orders o join ';
  const texts = (sch) => (W.qhJoinSuggestions(sql, sql.length, sch, 'postgres') || { items: [] }).items.map(i => i.text);
  assert.ok(texts(S).includes('sales.order_items oi ON oi.order_id = o.id'), JSON.stringify(texts(S)));
  assert.ok(texts({ ...S, defaultSchema: 'sales' }).includes('order_items oi ON oi.order_id = o.id'), JSON.stringify(texts({ ...S, defaultSchema: 'sales' })));
});

test('the editor schema carries the tab default schema', () => {
  const app = web('qh-app.jsx');
  assert.match(app, /const defaultSchema = qhTabDefaultSchema\(conn, tab\.schema\);/);
  assert.match(app, /snippets: userSnippets(, \w+)*, defaultSchema(, \w+)* \};\n  \}, \[tab\.conn, tab\.db, tab\.schema,/);
});
