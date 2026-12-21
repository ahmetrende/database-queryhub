// Keywords from the SQL grammar (2026-12-20).
//
// On PostgreSQL and Athena the keyword pool of the typing list comes from
// dt-sql-parser (src/grammar-core.js). The page runs it in a Web Worker
// (src/grammar-bridge.js). These tests bundle grammar-core.js with esbuild and
// put a bridge with the same contract on the window, so the editor code runs
// against the real grammar. The bridge itself is tested with a fake Worker.
import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, dirname, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { buildSync } from 'esbuild';

import { bareWindow, loadInto } from './_load.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const OUT = mkdtempSync(join(tmpdir(), 'qh-grammar-'));
process.on('exit', () => rmSync(OUT, { recursive: true, force: true }));

// The real grammar, bundled once for Node.
buildSync({
  entryPoints: [resolve(HERE, '..', 'src', 'grammar-core.js')],
  bundle: true, platform: 'node', format: 'esm', outfile: join(OUT, 'core.mjs'), logLevel: 'error',
});
const { grammarKeywords } = await import(pathToFileURL(join(OUT, 'core.mjs')).href);

const W = loadInto(bareWindow(), 'qh-data.jsx', 'qh-editor.jsx');

// A bridge with the contract of grammar-bridge.js: the first get() for a text
// returns { wait }, a later one the answer.
const answers = new Map();
const asked = [];
W.__qhGrammar = {
  get(engine, text) {
    if (engine !== 'postgres' && engine !== 'athena') return null;
    const key = engine + '\n' + text;
    if (answers.has(key)) return answers.get(key);
    asked.push(text);
    return { wait: grammarKeywords(engine, text).then((r) => { answers.set(key, r); }) };
  },
};

const S = { tables: ['t', 'flags'], columns: ['id', 'fallback', 'a', 'x'], dbs: [] };
const at = (sql) => [sql.replace('|', ''), sql.indexOf('|')];
const kwsNow = (sql, eng) => {
  const [t, c] = at(sql);
  const s = W.qhBuildSuggest(t, c, S, eng, { force: true });
  return s ? s.items.filter(i => i.type === 'keyword').map(i => i.text.toUpperCase()) : [];
};
// The keywords after the grammar answered.
async function kws(sql, eng = 'postgres') {
  W.qhGrammarTakeWait();
  kwsNow(sql, eng);
  const wait = W.qhGrammarTakeWait();
  if (wait) await wait;
  return kwsNow(sql, eng);
}
// With nothing typed a value position lists no keywords. So the keywords of
// a place are the union of the lists for each first letter.
async function kwsAll(sql, eng = 'postgres') {
  const out = new Set();
  for (const ch of 'abcdefghijklmnopqrstuvwxyz') (await kws(sql.replace('|', ch + '|'), eng)).forEach(k => out.add(k));
  return [...out];
}

// ---------- values ----------

test('a value position offers TRUE and FALSE from the grammar', async () => {
  assert.ok((await kws('SELECT fal|')).includes('FALSE'));
  assert.ok((await kws('SELECT tr|')).includes('TRUE'));
  assert.ok((await kws('SELECT * FROM flags WHERE fallback = fal|')).includes('FALSE'));
  const set = await kwsAll('UPDATE flags SET fallback = |');
  assert.ok(set.includes('TRUE') && set.includes('FALSE'), set.join(' '));
});

test('Athena gets TRUE and FALSE too', async () => {
  assert.ok((await kws('SELECT fal|', 'athena')).includes('FALSE'));
});

test('the rule-based list shows until the grammar answers', () => {
  W.qhGrammarTakeWait();
  const before = kwsNow('SELECT id FROM flags WHERE id = 1 AND fallback = fa|', 'postgres');
  assert.ok(W.qhGrammarTakeWait(), 'the list waits for the grammar');
  assert.ok(!before.includes('FALSE'), 'the rule pool has no FALSE');
});

test('the text sent to the grammar is the statement up to the typed word', async () => {
  asked.length = 0;
  await kws('SELECT 1;\nSELECT * FROM flags WHERE x = fal|', 'postgres');
  assert.deepEqual(asked, ['SELECT * FROM flags WHERE x = ']);
  asked.length = 0;
  await kws('SELECT * FROM flags WHERE x = f|', 'postgres');
  await kws('SELECT * FROM flags WHERE x = fa|', 'postgres');
  assert.deepEqual(asked, [], 'typing more letters of the word asks nothing new');
});

// ---------- IS ----------

test('after IS: NULL, NOT, TRUE, FALSE, DISTINCT FROM and no clause words', async () => {
  const k = await kwsAll('SELECT * FROM t WHERE id IS |');
  for (const w of ['NULL', 'NOT', 'TRUE', 'FALSE', 'DISTINCT FROM']) assert.ok(k.includes(w), w + ' in ' + k.join(' '));
  for (const w of ['JOIN', 'WHERE', 'GROUP BY', 'ORDER BY', 'LIMIT', 'NATURAL', 'FOR']) assert.ok(!k.includes(w), w);
});

test('after IS NOT: no second NOT', async () => {
  const k = await kwsAll('SELECT * FROM t WHERE id IS NOT |');
  assert.ok(k.includes('NULL') && k.includes('TRUE'));
  assert.ok(!k.includes('NOT'));
});

// ---------- clause order ----------

test('after a WHERE condition: no JOIN and no second WHERE', async () => {
  const k = await kwsAll('SELECT * FROM t WHERE a = 1 |');
  for (const w of ['AND', 'OR', 'ORDER BY', 'GROUP BY', 'LIMIT']) assert.ok(k.includes(w), w + ' in ' + k.join(' '));
  for (const w of ['JOIN', 'LEFT', 'CROSS JOIN', 'WHERE', 'TABLESAMPLE', 'AS']) assert.ok(!k.includes(w), w);
});

test('after a FROM table the joins and WHERE stay', async () => {
  const k = await kwsAll('SELECT * FROM t |');
  for (const w of ['WHERE', 'JOIN', 'ORDER BY', 'GROUP BY']) assert.ok(k.includes(w), w + ' in ' + k.join(' '));
});

test('a subquery in WHERE has its own clauses', async () => {
  const k = await kwsAll('SELECT * FROM t WHERE a IN (SELECT a FROM flags |');
  assert.ok(k.includes('WHERE') && k.includes('JOIN'), k.join(' '));
});

// ---------- type names ----------

test('a type name shows where a type stands, not in a value position', async () => {
  assert.ok(!(await kws('SELECT inte|')).includes('INTEGER'));
  // A type place has its own list of types (qhTypeSlot), with no grammar.
  const [t, c] = at('SELECT CAST(a AS inte|');
  const cast = W.qhBuildSuggest(t, c, S, 'postgres', { force: true });
  assert.ok(cast.items.some(i => i.label.toUpperCase() === 'INTEGER'));
  assert.ok((await kws('SELECT int|')).includes('INT'), 'a type typed in full stays');
  assert.ok((await kws('SELECT interv|')).includes('INTERVAL'), 'the rule pool has INTERVAL');
});

// ---------- built-in functions ----------

test('a keyword that is a built-in function shows as the call only', async () => {
  const [t, c] = at('SELECT coal|');
  W.qhGrammarTakeWait();
  W.qhBuildSuggest(t, c, S, 'postgres', { force: true });
  const wait = W.qhGrammarTakeWait();
  if (wait) await wait;
  const s = W.qhBuildSuggest(t, c, S, 'postgres', { force: true });
  const rows = s.items.filter(i => i.label.toUpperCase().startsWith('COALESCE'));
  assert.deepEqual(rows.map(i => i.type), ['function']);
});

// ---------- engines without a grammar ----------

test('SQL Server and ClickHouse keep the rule-based list', async () => {
  for (const eng of ['mssql', 'clickhouse']) {
    const with_ = await kws('SELECT * FROM t WHERE a = 1 |', eng);
    const saved = W.__qhGrammar;
    W.__qhGrammar = undefined;
    const without = kwsNow('SELECT * FROM t WHERE a = 1 |', eng);
    W.__qhGrammar = saved;
    assert.deepEqual(with_, without, eng);
  }
});

test('a PostgreSQL routine body keeps the rule-based list', async () => {
  asked.length = 0;
  await kws("DO $$ BEGIN IF x IS | THEN NULL; END IF; END $$", 'postgres');
  assert.deepEqual(asked, []);
});

test('the start of a statement keeps the statement keywords', async () => {
  const k = await kws('SEL|');
  assert.ok(k.includes('SELECT'));
});

// ---------- pure filter ----------

test('qhGrammarClauseRank names the clause at the caret', () => {
  const r = (s) => W.qhGrammarClauseRank(s.split(' '));
  assert.equal(r('SELECT A FROM T WHERE A = 1'), 2);
  assert.equal(r('SELECT A FROM T GROUP BY A'), 3);
  assert.equal(r('SELECT A FROM T ORDER BY A'), 6);
  assert.equal(r('SELECT A FROM T'), 0);
  assert.equal(r('SELECT A FROM T WHERE A IN ( SELECT B FROM U'), 0);
  assert.equal(r('SELECT SUM ( A ) OVER ( ORDER BY B ) FROM T WHERE C = 1'), 2);
});

// ---------- keyword-only places (2026-12-21) ----------
//
// The grammar also names the kinds of name it expects (`ctx`). An empty list
// with keywords means that no name fits: then the list shows keywords only.

const rowsNow = (sql, eng) => {
  const [t, c] = at(sql);
  const s = W.qhBuildSuggest(t, c, S, eng, { force: true });
  return s ? s.items : [];
};
async function rows(sql, eng = 'postgres') {
  W.qhGrammarTakeWait();
  rowsNow(sql, eng);
  const wait = W.qhGrammarTakeWait();
  if (wait) await wait;
  return rowsNow(sql, eng);
}

test('after IS the list holds keywords only, also with nothing typed', async () => {
  for (const eng of ['postgres', 'athena']) {
    const r = await rows('SELECT * FROM t WHERE id IS |', eng);
    assert.ok(r.length, eng);
    assert.deepEqual([...new Set(r.map(i => i.type))], ['keyword'], eng);
    assert.ok(r.some(i => i.label === 'NULL'), eng);
    const n = await rows('SELECT * FROM t WHERE id IS n|', eng);
    assert.deepEqual([...new Set(n.map(i => i.type))], ['keyword'], eng);
    assert.ok(n.some(i => i.label === 'NULL') && n.some(i => i.label === 'NOT'), eng);
  }
});

test('after a whole condition no column shows', async () => {
  const r = await rows('SELECT * FROM t WHERE a = 1 a|');
  assert.ok(r.some(i => i.label === 'AND'));
  assert.ok(!r.some(i => i.type === 'column'), r.map(i => i.label).join(' '));
});

test('a place where the grammar expects a name keeps the columns', async () => {
  for (const sql of ['SELECT * FROM t WHERE a|', 'UPDATE t SET a = 1 WHERE a|', 'SELECT coalesce(a, a|',
    'SELECT * FROM t WHERE a IN (a|']) {
    const r = await rows(sql);
    assert.ok(r.some(i => i.type === 'column'), sql);
  }
});

// dt-sql-parser gives keywords and no kind of name right after these open
// parentheses, but a column list starts there.
test('right after an open parenthesis the columns stay', async () => {
  for (const sql of ['INSERT INTO t (id) VALUES (1) ON CONFLICT (a|', 'INSERT INTO t (id) VALUES (1) ON CONFLICT (\n  a|',
    'MERGE INTO t USING flags f ON t.id = f.id WHEN NOT MATCHED THEN INSERT (a|']) {
    const r = await rows(sql);
    assert.ok(r.some(i => i.type === 'column'), sql);
  }
  // A closed parenthesis changes nothing: a whole condition stays a keyword place.
  const done = await rows('SELECT * FROM t WHERE (a = 1) a|');
  assert.ok(done.length && !done.some(i => i.type === 'column'), done.map(i => i.label).join(' '));
});

test('qhGrammarKeywordPlace needs keywords and an empty name list', () => {
  assert.equal(W.qhGrammarKeywordPlace({ kw: ['NULL'], ctx: [] }), true);
  assert.equal(W.qhGrammarKeywordPlace({ kw: ['NULL'], ctx: ['column'] }), false);
  assert.equal(W.qhGrammarKeywordPlace({ kw: [], ctx: [] }), false);
  assert.equal(W.qhGrammarKeywordPlace({ kw: ['NULL'] }), false, 'an answer with no ctx keeps the names');
  assert.equal(W.qhGrammarKeywordPlace(null), false);
  assert.equal(W.qhGrammarKeywordPlace({ kw: ['DO'], ctx: [] }, 'x ON CONFLICT ('), false);
  assert.equal(W.qhGrammarKeywordPlace({ kw: ['DO'], ctx: [] }, 'x ON CONFLICT (\n  us'), false);
  assert.equal(W.qhGrammarKeywordPlace({ kw: ['AND'], ctx: [] }, 'WHERE (a = 1) an'), true);
});
