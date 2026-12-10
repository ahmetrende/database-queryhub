// Load a real prototype source file the way the browser does.
//
// These files are plain scripts that hang their exports off `window`, not ES
// modules, and they contain JSX. So a test cannot `import` them: it has to
// transform the JSX and run the script with a `window` to populate. esbuild is
// the same transformer Vite uses for these files, so what the test exercises is
// what the bundle ships.
//
// The paths deliberately go through `src/`, whose entries are symlinks to the
// design-owned files at the repo's QueryHubWeb root. Reading them here means a
// test can never pass against a stale copy the build does not use.
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, resolve } from 'node:path';
import { createRequire } from 'node:module';
import { transformSync } from 'esbuild';

const HERE = dirname(fileURLToPath(import.meta.url));

/** Run one prototype source file into `win`, then return it. */
export function loadInto(win, ...files) {
  // The standard table (qh-table.jsx, 2026-12-02) is part of the base, as
  // qh-data.jsx is: the page always loads it, and every list screen uses it.
  // So a test that loads qh-data.jsx gets it too, right after it.
  const at = files.indexOf('qh-data.jsx');
  if (at >= 0 && files.indexOf('qh-table.jsx') < 0) files.splice(at + 1, 0, 'qh-table.jsx');
  // qh-cm.jsx (CodeMirror 6, 2026-12-10) always loads right before qh-editor.jsx,
  // as on the page. It holds the editor engine switch.
  const ed = files.indexOf('qh-editor.jsx');
  if (ed >= 0 && files.indexOf('qh-cm.jsx') < 0) files.splice(ed, 0, 'qh-cm.jsx');
  // The editor runs on CodeMirror 6 in this window, unless QH_EDITOR=textarea.
  if (ed >= 0 && (process.env.QH_EDITOR || 'cm6') === 'cm6') cm6Prep(win);
  for (const f of files) {
    const src = readFileSync(resolve(HERE, '..', 'src', f), 'utf8');
    const code = transformSync(src, {
      loader: 'jsx', jsx: 'transform',
      jsxFactory: 'React.createElement', jsxFragment: 'React.Fragment',
    }).code;
    // `with (window)` — the browser's global scope, in one line and in THIS
    // realm. Two failed attempts are worth recording, because both looked right:
    //
    //   * `new Function('window', …)` passes window as a PARAMETER, so bare
    //     globals are not in scope. qh-editor.jsx calls `qhQuoteIdentFor`, which
    //     qh-data.jsx publishes on window, and it was simply not defined.
    //   * a `node:vm` context whose global is `win` fixes the scope and breaks
    //     the assertions: a vm context is a separate REALM, so objects built
    //     inside it have a different Object.prototype and deepStrictEqual — what
    //     `node:assert/strict` gives you — rejects them against plain objects.
    //
    // These files are sloppy-mode scripts, which is what makes `with` available.
    new Function('window', 'with (window) {\n' + code + '\n}')(win);
  }
  return win;
}

/** Put CodeMirror 6 in a jsdom window, as the page's bridge does, and pick the
 *  CodeMirror engine for the editors that this window mounts.
 *
 *  - The packages come through `require`, so the view and the state are one
 *    copy. Two copies of @codemirror/state break CodeMirror.
 *  - CodeMirror reads some browser globals (MutationObserver, Window, Range).
 *    The test files set the ones that React needs. This sets the rest.
 *  - jsdom has no layout: Range has no getClientRects. Empty rectangles stand
 *    in, so that CodeMirror measures zeros and does not throw.
 *  A window with no real document (bareWindow) is left alone: it mounts nothing. */
export function cm6Prep(win) {
  if (!win.document || typeof win.document.createElement !== 'function') return win;
  for (const k of ['window', 'document', 'MutationObserver', 'Window', 'Node', 'Element', 'HTMLElement', 'Text',
                   'Range', 'Selection', 'getComputedStyle', 'requestAnimationFrame', 'cancelAnimationFrame']) {
    if (win[k] !== undefined) Object.defineProperty(globalThis, k, { value: win[k], configurable: true, writable: true });
  }
  const zero = () => ({ top: 0, bottom: 0, left: 0, right: 0, width: 0, height: 0, x: 0, y: 0 });
  const R = win.Range && win.Range.prototype;
  if (R && !R.getClientRects) R.getClientRects = function getClientRects() { return []; };
  if (R && !R.getBoundingClientRect) R.getBoundingClientRect = zero;
  const req = createRequire(import.meta.url);
  win.__qhCM = {
    state: req('@codemirror/state'),
    view: req('@codemirror/view'),
    commands: req('@codemirror/commands'),
    search: req('@codemirror/search'),
    language: req('@codemirror/language'),
  };
  try { win.localStorage.setItem('qh.editor.v1', 'cm6'); } catch (e) { /* no storage: the default engine */ }
  return win;
}

/** A minimal stand-in for the browser globals these files touch at load time.
 *
 * React is REAL, not a stub: several of these files build icon elements at module
 * scope, so `React.createElement` has to exist before any test runs. A stub would
 * work today and rot the first time a module-level constant does something more
 * than createElement.
 */
export function bareWindow() {
  const win = {
    React: createRequire(import.meta.url)('react'),
    document: { documentElement: { getAttribute: () => null } },
    localStorage: { getItem: () => null, setItem: () => {}, removeItem: () => {} },
    navigator: { platform: 'test', userAgent: 'node', clipboard: null },
  };
  win.window = win;
  return win;
}
