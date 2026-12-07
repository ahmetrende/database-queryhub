// The "Who" setting of a masking exemption is a grid: the label in a 64px column
// and two options per row. The label spans as many rows as the options fill.
// PR 482 added a fifth option, but the label still spanned two rows. The fifth
// option fell into the 64px label column. Its text wrapped one word per line.
// This test ties the span in the CSS to the number of options in the source.
import test from 'node:test';
import assert from 'node:assert/strict';

import { web } from './_mount.mjs';

const css = web('QueryHub.html').replace(/\/\*[\s\S]*?\*\//g, ' ');
const jsx = web('qh-admin-mask.jsx');

test('the Who label spans every row of the audience options', () => {
  const block = jsx.match(/const MX_AUDIENCES = \[([\s\S]*?)\n\];/);
  assert.ok(block, 'MX_AUDIENCES not found');
  const options = (block[1].match(/^\s*\['/gm) || []).length;
  assert.ok(options > 2, 'expected more than two audience options');
  const rule = css.match(/\.qh-mxset\.is-many \.qh-mxset-k \{\s*grid-row:\s*span (\d+);\s*\}/);
  assert.ok(rule, 'no grid-row span rule for the Who label');
  assert.equal(Number(rule[1]), Math.ceil(options / 2));
});
