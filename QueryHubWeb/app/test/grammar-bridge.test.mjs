// The grammar bridge (src/grammar-bridge.js): each engine has its own Web
// Worker, one request per engine runs at a time, only the newest request waits behind it, and the answers are
// kept per text. A fake Worker stands in for the real one.
import test from 'node:test';
import assert from 'node:assert/strict';

let workers = [];
class FakeWorker {
  constructor(url, opts) {
    this.url = String(url);
    this.opts = opts;
    this.sent = [];
    workers.push(this);
  }
  postMessage(m) { this.sent.push(m); }
  reply(out) { const m = this.sent[this.sent.length - 1]; this.onmessage({ data: { id: m.id, out } }); }
}
globalThis.Worker = FakeWorker;
globalThis.window = globalThis.window || {};

let n = 0;
async function freshBridge() {
  workers = [];
  await import('../src/grammar-bridge.js?fresh=' + (++n));
  return globalThis.window.__qhGrammar;
}
const tick = () => new Promise((r) => setTimeout(r, 0));

test('an engine with no grammar gets null and starts no worker', async () => {
  const G = await freshBridge();
  assert.equal(G.get('mssql', 'SELECT '), null);
  assert.equal(workers.length, 0);
});

test('the first request starts the worker, the answer is kept per text', async () => {
  const G = await freshBridge();
  const r = G.get('postgres', 'SELECT ');
  assert.ok(r.wait);
  assert.equal(workers.length, 1);
  assert.match(workers[0].url, /grammar-worker\.js$/);
  assert.deepEqual(workers[0].opts, { type: 'module' });
  assert.deepEqual(workers[0].sent.map(m => m.text), ['SELECT ']);
  let done = false;
  r.wait.then(() => { done = true; });
  workers[0].reply({ kw: ['TRUE', 'FALSE'], types: ['INT'], ctx: ['column'] });
  await tick();
  assert.ok(done);
  assert.deepEqual(G.get('postgres', 'SELECT '), { kw: ['TRUE', 'FALSE'], types: ['INT'], ctx: ['column'] });
  assert.equal(workers[0].sent.length, 1, 'a kept answer asks nothing');
});

test('the same text while it runs shares the one request', async () => {
  const G = await freshBridge();
  const a = G.get('postgres', 'SELECT ');
  const b = G.get('postgres', 'SELECT ');
  assert.equal(a.wait, b.wait);
  assert.equal(workers[0].sent.length, 1);
});

test('only the newest request waits behind the running one', async () => {
  const G = await freshBridge();
  G.get('postgres', 'A ');
  const b = G.get('postgres', 'B ');
  let bDone = false;
  b.wait.then(() => { bDone = true; });
  G.get('postgres', 'C ');
  await tick();
  assert.ok(bDone, 'the dropped request lets its caller go on');
  workers[0].reply({ kw: ['X'], types: [] });
  assert.deepEqual(workers[0].sent.map(m => m.text), ['A ', 'C ']);
  assert.ok(G.get('postgres', 'B ').wait, 'B was dropped, so it is asked again');
});

test('a failed parse is kept as no answer: the editor uses its rules', async () => {
  const G = await freshBridge();
  G.get('athena', 'SELECT ');
  workers[0].reply(null);
  assert.deepEqual(G.get('athena', 'SELECT '), { kw: null, types: [] });
});

test('each engine has its own worker', async () => {
  const G = await freshBridge();
  G.get('athena', 'SELECT ');
  G.get('postgres', 'SELECT ');
  assert.equal(workers.length, 2, 'a second dialect in one worker gave empty answers');
  assert.deepEqual(workers.map(w => w.sent.length), [1, 1], 'the engines do not wait for each other');
  workers[1].reply({ kw: ['TRUE'], types: [] });
  assert.deepEqual(G.get('postgres', 'SELECT ').kw, ['TRUE']);
  assert.ok(G.get('athena', 'SELECT ').wait, 'athena still waits for its own worker');
});

test('a worker error stops the grammar of that engine only', async () => {
  const G = await freshBridge();
  const r = G.get('postgres', 'SELECT ');
  let done = false;
  r.wait.then(() => { done = true; });
  workers[0].onerror(new Error('load failed'));
  await tick();
  assert.ok(done);
  assert.equal(G.get('postgres', 'SELECT x '), null);
  assert.ok(G.get('athena', 'SELECT ').wait, 'athena starts its own worker');
  assert.equal(workers.length, 2);
});
