// Attaches the SQL grammar to `window.__qhGrammar`, where qh-editor.jsx looks
// for it (qhGrammarKeywords). The parser runs in a Web Worker, so typing never
// waits for it. The worker starts on the first request, not at page load.
// The raw prototype has no bundler and no `__qhGrammar`. There the typing list
// keeps its rule-based keywords.
//
// get(engine, text) answers at once:
//   null             no grammar for this engine, or the worker failed.
//   { kw, types, ctx } the answer for this text. `kw` is null when the parse
//                    failed: the editor then uses its rules. `ctx` lists the
//                    kinds of name the grammar expects (grammar-core.js).
//   { wait }         no answer yet. The promise resolves when the answer
//                    arrives or the request is dropped. Ask again then.
// Each engine has its own worker. One request per engine runs at a time.
// While it runs, only the newest request waits: an older one is dropped,
// because the text has changed since.
const ENGINES = new Set(['postgres', 'athena']);
const KEEP = 200;
const TIMEOUT_MS = 4000;

// One worker per engine. In the built app a second dialect in the same worker
// gave empty answers (measured 2026-12-20, both orders). A worker that loads
// one dialect only does not have that problem.
const lanes = new Map();
let seq = 0;
const answers = new Map();
const waits = new Map();

const keyOf = (engine, text) => engine + '\n' + text;

function remember(key, value) {
  answers.delete(key);
  answers.set(key, value);
  if (answers.size > KEEP) answers.delete(answers.keys().next().value);
}

function release(key) {
  const w = waits.get(key);
  if (!w) return;
  waits.delete(key);
  w.resolve();
}

function send(lane, req) {
  lane.inFlight = req;
  req.timer = setTimeout(() => finish(lane, req.id, null), TIMEOUT_MS);
  lane.worker.postMessage({ id: req.id, engine: req.engine, text: req.text });
}

function finish(lane, id, out) {
  if (!lane.inFlight || lane.inFlight.id !== id) return;
  clearTimeout(lane.inFlight.timer);
  const key = lane.inFlight.key;
  lane.inFlight = null;
  remember(key, out && Array.isArray(out.kw) ? out : null);
  release(key);
  if (lane.next) {
    const req = lane.next;
    lane.next = null;
    send(lane, req);
  }
}

function fail(lane) {
  lane.broken = true;
  if (lane.inFlight) {
    clearTimeout(lane.inFlight.timer);
    release(lane.inFlight.key);
  }
  if (lane.next) release(lane.next.key);
  lane.inFlight = null;
  lane.next = null;
}

// The lane of an engine, with its worker started, or null when the worker
// cannot start or has failed.
function laneOf(engine) {
  let lane = lanes.get(engine);
  if (!lane) {
    lane = { worker: null, inFlight: null, next: null, broken: false };
    lanes.set(engine, lane);
    try {
      lane.worker = new Worker(new URL('./grammar-worker.js', import.meta.url), { type: 'module' });
    } catch {
      fail(lane);
      return null;
    }
    lane.worker.onmessage = (e) => {
      const d = e.data || {};
      finish(lane, d.id, d.out || null);
    };
    lane.worker.onerror = () => fail(lane);
  }
  return lane.broken ? null : lane;
}

function get(engine, text) {
  if (!ENGINES.has(engine)) return null;
  const known = lanes.get(engine);
  if (known && known.broken) return null;
  const key = keyOf(engine, String(text));
  if (answers.has(key)) {
    const v = answers.get(key);
    remember(key, v);
    return v ? { kw: v.kw, types: v.types || [], ctx: Array.isArray(v.ctx) ? v.ctx : null } : { kw: null, types: [] };
  }
  let w = waits.get(key);
  if (!w) {
    const lane = laneOf(engine);
    if (!lane) return null;
    let resolve;
    const promise = new Promise((r) => { resolve = r; });
    w = { promise, resolve };
    waits.set(key, w);
    const req = { id: ++seq, key, engine, text: String(text) };
    if (!lane.inFlight) send(lane, req);
    else {
      if (lane.next) release(lane.next.key);
      lane.next = req;
    }
  }
  return { wait: w.promise };
}

window.__qhGrammar = { get };
