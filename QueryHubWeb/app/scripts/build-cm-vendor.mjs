// Build the CodeMirror 6 bundle for the raw prototype (QueryHub.html).
//
//   node scripts/build-cm-vendor.mjs
//
// The prototype has no bundler. It loads QueryHubWeb/vendor/qh-cm6.iife.js with
// a plain <script> tag. That bundle is src/cm-bridge.js plus the CodeMirror
// packages, as one minified IIFE. It sets window.__qhCM, as the bridge does in
// the Vite build.
//
// The first line of the bundle is a stamp: the package versions and a hash of
// the bridge. test/cm-vendor.test.mjs reads the stamp. A stale bundle fails it.
// Run this script after a version bump or a bridge edit, then commit the file.
import { build } from 'esbuild';
import { createHash } from 'node:crypto';
import { readFileSync, writeFileSync, mkdirSync } from 'node:fs';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { dirname, resolve } from 'node:path';

const HERE = dirname(fileURLToPath(import.meta.url));
export const APP = resolve(HERE, '..');
export const BRIDGE = resolve(APP, 'src', 'cm-bridge.js');
export const VENDOR = resolve(APP, '..', 'vendor', 'qh-cm6.iife.js');

/** The packages that the bridge imports. The stamp names each one. */
export const CM_PACKAGES = ['@codemirror/state', '@codemirror/view', '@codemirror/commands',
  '@codemirror/search', '@codemirror/language'];

/** The stamp line for a package.json object and the bridge source. */
export function vendorStamp(pkg, bridgeSrc) {
  const deps = pkg.dependencies || {};
  const parts = CM_PACKAGES.map(n => {
    if (!deps[n]) throw new Error(n + ' is not in app/package.json dependencies');
    return n + '@' + deps[n];
  });
  const hash = createHash('sha256').update(bridgeSrc).digest('hex');
  return '/*! qh-cm6 vendor ' + parts.join(' ') + ' bridge-sha256=' + hash + ' */';
}

/** The stamp of the vendor file on disk, or null. */
export function readStamp(vendorSrc) {
  const m = /^\/\*! qh-cm6 vendor [^\n]*?\*\//.exec(vendorSrc);
  return m ? m[0] : null;
}

async function main() {
  const pkg = JSON.parse(readFileSync(resolve(APP, 'package.json'), 'utf8'));
  // The installed copy must be the pinned version. Otherwise the stamp says one
  // version and the bundle holds another.
  for (const n of CM_PACKAGES) {
    const got = JSON.parse(readFileSync(resolve(APP, 'node_modules', n, 'package.json'), 'utf8')).version;
    if (got !== pkg.dependencies[n]) {
      throw new Error(n + ': package.json pins ' + pkg.dependencies[n] + ' but node_modules has ' + got + '. Run npm ci.');
    }
  }
  const stamp = vendorStamp(pkg, readFileSync(BRIDGE, 'utf8'));
  const out = await build({
    entryPoints: [BRIDGE],
    bundle: true,
    format: 'iife',
    minify: true,
    target: 'es2020',
    platform: 'browser',
    legalComments: 'eof',
    write: false,
    banner: { js: stamp },
  });
  mkdirSync(dirname(VENDOR), { recursive: true });
  writeFileSync(VENDOR, out.outputFiles[0].text);
  const kb = (out.outputFiles[0].contents.length / 1024).toFixed(1);
  console.log('wrote ' + VENDOR + ' (' + kb + ' KiB)');
  console.log(stamp);
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  main().catch(e => { console.error(e.message || e); process.exit(1); });
}
