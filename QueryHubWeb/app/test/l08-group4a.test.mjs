// L-08 group 4a: results grid and run fixes (2026-12-05).
//
//   22. Regex find: an empty match next to an emoji does not loop forever.
//   21. Group by: a real NULL and the text '(null)' are two groups.
//   20. Sort, sum, min and max stay exact for integers past 2^53.
//   19. A failed page fetch goes back to the page on screen.
//   28. "In 1 hour" is one real hour across a daylight-saving change.
//   26. A plan made for another schema (or target) is not shown.
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, resolve } from 'node:path';

import { bareWindow, loadInto } from './_load.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const src = (f) => readFileSync(resolve(HERE, '..', '..', f), 'utf8');
const T = loadInto(bareWindow(), 'qh-results-tools.jsx');

// ---------- 22. regex find next to an emoji ----------

test('22: whole-word regex that can match empty finds the real match after an emoji', () => {
  // Before the fix this call never returned: with the `u` flag, an empty
  // match at an emoji was found again and again.
  const rows = [{ a: '\u{1F600} a' }, { a: '\u{1F600}\u{1F600}' }, { a: 'b' }];
  const kept = T.qhResFilterRows(rows, ['a'], 'a*', { regex: true, word: true });
  assert.deepEqual(kept.map(r => r.a), ['\u{1F600} a']);
});

test('22: an empty-only pattern on emoji text keeps no row and returns', () => {
  const rows = [{ a: '\u{1F600}x\u{1F600}' }];
  assert.equal(T.qhResFilterRows(rows, ['a'], 'z*', { regex: true, word: true }).length, 0);
  assert.equal(T.qhResFilterRows(rows, ['a'], 'z*', { regex: true }).length, 0);
});

// ---------- 21. NULL and the text '(null)' ----------

test('21: a real NULL and the text (null) fall into two groups', () => {
  const rows = [{ c: null }, { c: '(null)' }, { c: undefined }, { c: 'x' }];
  const g = T.qhGroupRows(['c'], rows, ['c']);
  assert.equal(g.distinct, 3);
  assert.deepEqual(g.groups.map(x => [x.key[0], x.count]), [['(null)', 2], ['(null)', 1], ['x', 1]]);
});

// ---------- 20. big integers ----------

const BIG_A = '9007199254740993';   // 2^53 + 1, not exact as a JS number
const BIG_B = '9007199254740992';

test('20: integers past 2^53 compare exactly', () => {
  assert.ok(T.qhResCompareCells(BIG_A, BIG_B) > 0);
  assert.ok(T.qhResCompareCells(BIG_B, BIG_A) < 0);
  assert.equal(T.qhResCompareCells(BIG_A, ' ' + BIG_A), 0);
  // Small numbers compare as before.
  assert.equal(T.qhResCompareCells('2', '10'), -8);
  assert.equal(T.qhResCompareCells('1.5', '1'), 0.5);
});

test('20: sort puts the bigger big integer last', () => {
  const rows = [{ n: BIG_A }, { n: BIG_B }];
  assert.deepEqual(T.qhResSortRows(rows, { col: 'n', dir: 'asc' }).map(r => r.n), [BIG_B, BIG_A]);
  assert.deepEqual(T.qhResSortRows(rows, { col: 'n', dir: 'desc' }).map(r => r.n), [BIG_A, BIG_B]);
});

test('20: the sum bar keeps every digit of big integers', () => {
  const a = T.qhResAggregate([BIG_A, '1']);
  assert.equal(a.sum, BigInt('9007199254740994'));
  assert.equal(a.max, BigInt(BIG_A));
  assert.equal(a.min, 1);
  assert.equal(typeof a.avg, 'number');
  // Small integers and decimals give plain numbers, as before.
  assert.deepEqual([T.qhResAggregate(['1', '2', '3']).sum, T.qhResAggregate(['1', '2', '3']).avg], [6, 2]);
  assert.equal(T.qhResAggregate(['1.5', '2']).sum, 3.5);
});

test('20: a group sum, min and max keep every digit of big integers', () => {
  const rows = [{ k: 'a', v: BIG_A }, { k: 'a', v: '2' }, { k: 'b', v: '1.5' }];
  const g = T.qhGroupRows(['k', 'v'], rows, ['k'], 'v');
  const a = g.groups.find(x => x.key[0] === 'a');
  assert.equal(a.sum, BigInt('9007199254740995'));
  assert.equal(a.min, 2);
  assert.equal(a.max, BigInt(BIG_A));
  const b = g.groups.find(x => x.key[0] === 'b');
  assert.equal(b.sum, 1.5);
});

test('20: the grid prints a BigInt with every digit', () => {
  assert.match(src('qh-panels.jsx'), /const resNum = \(x\) => \(typeof x === 'bigint' \? x\.toLocaleString\('en-US'\)/);
});

// ---------- 19. failed page fetch ----------

test('19: a failed page fetch goes back to the page on screen', () => {
  const s = src('qh-panels.jsx');
  assert.match(s, /\.catch\(\(\) => \{\s*if \(!alive\) return;\s*setPage\(shownPageRef\.current\);/);
  assert.match(s, /\.then\(rs => \{ if \(alive\) \{ setRows\(rs\); shownPageRef\.current = safePage; \} \}\)/);
  // The old catch showed rows that were not loaded and kept the new page.
  assert.doesNotMatch(s, /\.catch\(\(\) => \{ if \(alive\) setRows\(result\.slice\(offset, pageSize\)\); \}\)/);
});

// ---------- 28. "In 1 hour" across a daylight-saving change ----------

test('28: In 1 hour adds one real hour when the clocks go back', (t) => {
  const old = process.env.TZ;
  process.env.TZ = 'America/New_York';
  try {
    // 05:30 UTC on 2026-11-01 is 01:30 EDT. At 06:00 UTC the clocks go back.
    const now = Date.UTC(2026, 10, 1, 5, 30);
    if (new Date(now).getTimezoneOffset() !== 240) { t.skip('no time zone data'); return; }
    const API = loadInto(bareWindow(), 'qh-data.jsx', 'qh-api.jsx');
    // A wall-clock hour gave 02:30 EST = 07:30 UTC, two real hours later.
    assert.equal(API.qhScheduleToISO('In 1 hour', now), '2026-11-01T06:30:00.000Z');
  } finally {
    if (old === undefined) delete process.env.TZ; else process.env.TZ = old;
  }
});

test('28: the mock API adds one real hour too', () => {
  assert.match(src('qh-api-mock.jsx'),
    /if \(when === 'In 1 hour'\) return new Date\(d\.getTime\(\) \+ 3600 \* 1000\)\.toISOString\(\);/);
});

// ---------- 26. plan after a schema or target change ----------

test('26: a plan shows only for the scope it was made for', () => {
  const plan = { plan: { rows: 1 }, hints: [{ level: 'high', text: 'x' }] };
  const made = T.qhPlanScope('c1', 'd1', 'public');
  assert.equal(T.qhPlanForScope(plan, made, T.qhPlanScope('c1', 'd1', 'public')), plan);
  assert.equal(T.qhPlanForScope(plan, made, T.qhPlanScope('c1', 'd1', 'sales')), null, 'schema changed');
  assert.equal(T.qhPlanForScope(plan, made, T.qhPlanScope('c1', 'd1', null)), null, 'schema cleared');
  assert.equal(T.qhPlanForScope(plan, made, T.qhPlanScope('c1', 'd2', 'public')), null, 'database changed');
  assert.equal(T.qhPlanForScope(plan, made, T.qhPlanScope('c2', 'd1', 'public')), null, 'target changed');
  assert.equal(T.qhPlanForScope(plan, undefined, T.qhPlanScope('c1', 'd1', 'public')), null, 'no scope');
  assert.equal(T.qhPlanForScope(null, made, made), null);
});

test('26: the app stores the plan scope and passes only a plan of the current scope', () => {
  const s = src('qh-app.jsx');
  assert.match(s, /patch\(activeId, \{ plan: view, planScope: qhPlanScope\(tab\.conn, tab\.db, planSchema\) \}\);/);
  assert.match(s, /plan=\{qhPlanForScope\(tab\.plan, tab\.planScope, qhPlanScope\(tab\.conn, tab\.db, qhTabDefaultSchema\(conn, tab\.schema\)\)\)\}/);
  assert.doesNotMatch(s, /plan=\{tab\.plan\}/);
});
