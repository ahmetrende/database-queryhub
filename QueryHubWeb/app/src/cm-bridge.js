// Attaches CodeMirror 6 to `window`, where qh-cm.jsx looks for it.
//
// The qh-*.jsx files are plain scripts. They cannot `import`, because the raw
// prototype loads them through Babel <script> tags and the tests run them with
// `new Function`. So this file is the only place that imports CodeMirror.
//
// The Vite build imports this file from main.jsx. The raw prototype loads the
// same file as a prebuilt bundle: `node scripts/build-cm-vendor.mjs` writes
// QueryHubWeb/vendor/qh-cm6.iife.js. One bundle holds one copy of
// @codemirror/state. Two copies break CodeMirror.
//
// `search` gives find and replace. `language` gives folding. qh-cm.jsx uses
// them when they are present: an older page without them still works.
//
// If you change this file, build the vendor file again. The test
// cm-vendor.test.mjs compares a hash of this file with the stamp in the bundle.
import * as state from '@codemirror/state';
import * as view from '@codemirror/view';
import * as commands from '@codemirror/commands';
import * as search from '@codemirror/search';
import * as language from '@codemirror/language';

window.__qhCM = { state, view, commands, search, language };
