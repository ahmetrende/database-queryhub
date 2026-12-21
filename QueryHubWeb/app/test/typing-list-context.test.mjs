// The typing list in a value position, a picked function call, and the column
// rows (2026-12-14).
//
// - In a SELECT list, WHERE or ON, a table fits only as a qualifier. With a
//   FROM list, only its tables stay. Without one, tables go after the
//   functions. At the start of a statement the old order stays.
// - A picked function goes in as `name(|)`: both parentheses, the caret between.
// - Every column row says its type and NULL or NOT NULL when the catalog knows.
import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { editorDriver } from './_editor.mjs';
import { bareWindow, loadInto } from './_load.mjs';

const require_ = createRequire(import.meta.url);
let JSDOM;
try { ({ JSDOM } = require_('jsdom')); } catch { JSDOM = null; }

const W = loadInto(bareWindow(), 'qh-data.jsx', 'qh-editor.jsx');

const meta = (name, type, nullable, pk = false) => ({ name, type, nullable, pk });
const USERS = [meta('id', 'int8', false, true), meta('account_type_id', 'integer', false), meta('email', 'text', true)];
const COUNTRIES = [meta('id', 'int4', false, true), meta('name', 'text', true)];
const SCHEMA = {
  tables: ['users', 'counties', 'countries'],
  columns: ['id', 'account_type_id', 'email', 'name'],
  columnMeta: {
    id: { type: 'int8', nullable: false, tables: 2, mixed: true },
    account_type_id: { type: 'integer', nullable: false, tables: 1, mixed: false },
    email: { type: 'text', nullable: true, tables: 1, mixed: false },
    name: { type: 'text', nullable: true, tables: 1, mixed: false },
  },
  dbs: [],
  functions: [],
  tableCols: { users: USERS.map(c => c.name), countries: COUNTRIES.map(c => c.name), counties: [] },
  tableColsQ: {},
  tableMeta: { users: USERS, countries: COUNTRIES, counties: [] },
  tableMetaQ: {},
  qualify: {},
};

const typed = (sql, schema = SCHEMA) => {
  const caret = sql.indexOf('|');
  const t = sql.replace('|', '');
  const tok = t.slice(0, caret).match(/[A-Za-z_][A-Za-z0-9_]*$/);
  return W.qhMergeFromColumns(W.qhBuildSuggest(t, caret, schema, 'postgres'),
    W.qhColumnList(t, caret, schema, 'postgres', null, true), tok ? tok[0] : '');
};
const labels = (r) => (r ? r.items : []).map(i => i.type + ':' + i.label);

test('a select list with a FROM list offers no other table: count comes first', () => {
  const r = typed('select coun| from public.users u');
  const l = labels(r);
  assert.equal(l[r.sel], 'function:count', 'the start match is selected');
  assert.ok(!l.includes('table:counties') && !l.includes('table:countries'), l.join(', '));
  // The inside match of the FROM table keeps its place: the FROM columns go first.
  assert.ok(l.indexOf('column:account_type_id') < l.indexOf('function:count'));
});

test('a FROM table stays in a value position, by name and by alias', () => {
  assert.ok(labels(typed('select us| from users')).includes('table:users'));
  assert.ok(!labels(typed('select co| from users')).some(x => x.startsWith('table:')));
});

test('without a FROM list, tables go after the columns and functions', () => {
  const l = labels(typed('select coun|'));
  assert.ok(l.indexOf('function:count') >= 0);
  assert.ok(l.indexOf('function:count') < l.indexOf('table:counties'), l.join(', '));
});

test('a WHERE value position drops the other tables too', () => {
  const l = labels(typed('select id from users where coun|'));
  assert.ok(!l.includes('table:countries'), l.join(', '));
});

test('after FROM the tables stay first', () => {
  const l = labels(typed('select * from coun|'));
  assert.equal(l[0], 'table:counties');
});

test('every FROM column row says its type and NULL or NOT NULL', () => {
  const r = typed('select | from users');
  const by = Object.fromEntries((r ? r.items : []).filter(i => i.type === 'column').map(i => [i.label, i.desc]));
  assert.equal(by.email, 'text NULL');
  assert.equal(by.account_type_id, 'integer NOT NULL');
  assert.equal(by.id, 'PK int8 NOT NULL');
});

test('a database-pool column row says its type when the tables agree', () => {
  const r = W.qhBuildSuggest('select em', 9, SCHEMA, 'postgres');
  const em = r.items.find(i => i.label === 'email');
  assert.equal(em.desc, 'text NULL');
  const r2 = W.qhBuildSuggest('select i', 8, SCHEMA, 'postgres');
  assert.equal(r2.items.find(i => i.label === 'id').desc, '2 tables');
});

test('qhNullText and qhColumnDesc', () => {
  assert.equal(W.qhNullText(true), 'NULL');
  assert.equal(W.qhNullText(false), 'NOT NULL');
  assert.equal(W.qhNullText(null), '');
  assert.equal(W.qhColumnDesc(null), '');
  assert.equal(W.qhColumnDesc({ type: 'uuid', nullable: null, tables: 1 }), 'uuid');
});

test('qhIsCallPick: a function or routine row whose text ends with (', () => {
  assert.equal(W.qhIsCallPick({ type: 'function', text: 'count(' }), true);
  assert.equal(W.qhIsCallPick({ type: 'procedure', text: 'load_day(' }), true);
  assert.equal(W.qhIsCallPick({ type: 'procedure', text: 'load_day' }), false);
  assert.equal(W.qhIsCallPick({ type: 'snippet', text: 'count(' }), false);
  assert.equal(W.qhIsCallPick({ type: 'function', text: 'f(', caretAt: 1 }), false);
});

// ---------------------------------------------------------------------------
// The real editor: a picked function gets both parentheses
// ---------------------------------------------------------------------------

function mount(initial) {
  const dom = new JSDOM('<!doctype html><div id="root"></div>', { pretendToBeVisual: true, url: 'https://localhost/' });
  for (const k of ['window', 'document', 'navigator', 'HTMLElement', 'Element', 'Node', 'Event',
                   'KeyboardEvent', 'InputEvent', 'getComputedStyle', 'requestAnimationFrame',
                   'cancelAnimationFrame', 'localStorage']) {
    Object.defineProperty(globalThis, k, { value: dom.window[k], configurable: true, writable: true });
  }
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  const React = require_('react');
  const ReactDOM = require_('react-dom/client');
  globalThis.React = React;
  const win = dom.window;
  win.React = React;
  win.ReactDOM = require_('react-dom');
  loadInto(win, 'qh-data.jsx', 'qh-editor.jsx');
  const ctl = {};
  function Host() {
    const [v, setV] = React.useState(initial);
    ctl.v = v;
    return React.createElement(win.SqlEditor, { value: v, docId: 't1', fontSize: 13, schema: SCHEMA, engineId: 'postgres', onChange: setV });
  }
  const root = ReactDOM.createRoot(win.document.getElementById('root'));
  React.act(() => root.render(React.createElement(Host)));
  const drv = editorDriver(win);
  return {
    drv, ctl,
    typeAt(pos, ch) {
      drv.caret(pos);
      React.act(() => {
        drv.beforeInput('insertText', ch);
        drv.input(drv.text.slice(0, pos) + ch + drv.text.slice(pos), pos + 1, 'insertText', ch);
      });
    },
    press(key, mods = {}) { React.act(() => { drv.key(key, mods); }); },
    flush() { return new Promise(r => setTimeout(r, 30)); },
    popup() { return win.document.querySelector('.qh-ac-ed'); },
  };
}

const dom = JSDOM ? {} : { skip: 'jsdom not installed' };

test('Enter on count writes count() with the caret between the parentheses', dom, async () => {
  const ed = mount('select cou from users');
  ed.typeAt(10, 'n');
  assert.ok(ed.popup(), 'the list opens');
  ed.press('Enter');
  await ed.flush();
  assert.equal(ed.drv.text, 'select count() from users');
  assert.deepEqual(ed.drv.sel, [13, 13]);
});

test('a ( that already follows is reused: only the name goes in', dom, async () => {
  const ed = mount('select cou(id) from users');
  ed.typeAt(10, 'n');
  assert.ok(ed.popup(), 'the list opens');
  ed.press('Enter');
  await ed.flush();
  assert.equal(ed.drv.text, 'select count(id) from users');
  assert.deepEqual(ed.drv.sel, [13, 13]);
});
