// The CodeMirror 6 wiring (2026-12-10, CodeMirror 6 plan PR-1).
//
// The Vite build gets CodeMirror from src/cm-bridge.js. The raw prototype gets
// it from the prebuilt QueryHubWeb/vendor/qh-cm6.iife.js. These tests stop the
// two from drifting: a stale bundle, a missing import or a script tag in the
// wrong place.
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, lstatSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, resolve } from 'node:path';
import { vendorStamp, readStamp, BRIDGE, VENDOR, APP, CM_PACKAGES } from '../scripts/build-cm-vendor.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const SRC = resolve(HERE, '..', 'src');
const read = p => readFileSync(p, 'utf8');

test('the vendor bundle has the stamp of the pinned versions and of the bridge', () => {
  const pkg = JSON.parse(read(resolve(APP, 'package.json')));
  const want = vendorStamp(pkg, read(BRIDGE));
  const got = readStamp(read(VENDOR));
  assert.equal(got, want, 'the vendor file is stale. Run: node scripts/build-cm-vendor.mjs');
});

test('the CodeMirror versions are exact pins', () => {
  const pkg = JSON.parse(read(resolve(APP, 'package.json')));
  for (const n of CM_PACKAGES) {
    assert.match(pkg.dependencies[n] || '', /^\d+\.\d+\.\d+$/, n + ' is not an exact version');
  }
});

test('the bridge exports every package of the stamp, and the test window gets the same ones', () => {
  const bridge = read(BRIDGE);
  for (const n of CM_PACKAGES) {
    assert.ok(bridge.includes("from '" + n + "';"), 'cm-bridge.js does not import ' + n);
  }
  const want = CM_PACKAGES.map(n => n.split('/')[1]).sort();
  const m = /window\.__qhCM = \{([^}]*)\}/.exec(bridge);
  assert.ok(m, 'cm-bridge.js does not set window.__qhCM');
  assert.deepEqual(m[1].split(',').map(s => s.trim()).filter(Boolean).sort(), want);
  const load = read(resolve(HERE, '_load.mjs'));
  for (const n of CM_PACKAGES) assert.ok(load.includes("req('" + n + "')"), '_load.mjs cm6Prep does not load ' + n);
});

test('main.jsx loads the bridge and qh-cm.jsx before qh-editor.jsx', () => {
  const main = read(resolve(SRC, 'main.jsx'));
  const at = s => main.indexOf("import './" + s + "';");
  assert.ok(at('cm-bridge.js') >= 0, 'main.jsx does not import cm-bridge.js');
  assert.ok(at('qh-cm.jsx') >= 0, 'main.jsx does not import qh-cm.jsx');
  assert.ok(at('cm-bridge.js') < at('qh-editor.jsx'));
  assert.ok(at('qh-cm.jsx') < at('qh-editor.jsx'));
  assert.ok(lstatSync(resolve(SRC, 'qh-cm.jsx')).isSymbolicLink(), 'qh-cm.jsx has no symlink in app/src');
});

test('the prototype loads the vendor bundle before the Babel scripts, and qh-cm.jsx before qh-editor.jsx', () => {
  const html = read(resolve(APP, '..', 'QueryHub.html'));
  const vendor = html.indexOf('<script src="vendor/qh-cm6.iife.js"></script>');
  const firstBabel = html.indexOf('<script type="text/babel"');
  const cm = html.indexOf('<script type="text/babel" src="qh-cm.jsx"></script>');
  const ed = html.indexOf('<script type="text/babel" src="qh-editor.jsx"></script>');
  assert.ok(vendor >= 0, 'QueryHub.html does not load vendor/qh-cm6.iife.js');
  assert.ok(vendor < firstBabel, 'the bundle must load before the first Babel script');
  assert.ok(cm >= 0 && cm < ed, 'qh-cm.jsx must load before qh-editor.jsx');
});
