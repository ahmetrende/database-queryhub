// The ALTER statement template (2026-12-11, Devart C3).
//
//   * Tab right after `ALTER TABLE t` writes ` ADD COLUMN <column> <type>`
//     (SQL Server: ` ADD`), with two fields.
//   * Tab right after `ALTER VIEW v`, `ALTER FUNCTION f` or `ALTER PROCEDURE p`
//     (also `ALTER PROC p` on SQL Server) asks the app for the current
//     definition (the GET .../ddl route of Script as CREATE). The answer
//     replaces the statement. SQL Server gets `ALTER`, PostgreSQL gets
//     `CREATE OR REPLACE`.
//   * A late answer after a change of the text or the caret does nothing. A
//     failed read shows a notice.
//
// jsdom rule: compare booleans or text, never pass a DOM node to assert.
import test from 'node:test';
import assert from 'node:assert/strict';
import { editorDriver } from './_editor.mjs';
import { createRequire } from 'node:module';

import { bareWindow, loadInto } from './_load.mjs';
import { web } from './_mount.mjs';

const require_ = createRequire(import.meta.url);
let JSDOM;
try { ({ JSDOM } = require_('jsdom')); } catch { JSDOM = null; }

const W = loadInto(bareWindow(), 'qh-data.jsx', 'qh-editor.jsx');

const meta = (name, type, nullable, pk = false) => ({ name, type, nullable, pk });
const ORDERS = [meta('id', 'int4', false, true), meta('total', 'numeric', false)];
const SCHEMA = {
  tables: ['orders'],
  columns: [],
  dbs: [],
  tableCols: { orders: ['id', 'total'] },
  tableColsQ: {},
  tableMeta: { orders: ORDERS },
  tableMetaQ: { 'public.orders': ORDERS },
  qualify: { orders: 'public.orders' },
  functionSigs: {},
};
const tpl = (sql, eng = 'postgres') => {
  const c = sql.indexOf('|');
  return W.qhStatementTemplate(sql.replace('|', ''), c, SCHEMA, eng, null);
};
const fields = (t) => t.stops.map(([a, b]) => t.text.slice(a, b));

// ---------------------------------------------------------------------------
// Pure functions
// ---------------------------------------------------------------------------

test('ALTER VIEW, FUNCTION and PROCEDURE ask for the definition', () => {
  const v = tpl('alter view sales.v|');
  assert.equal(v.kind, 'script');
  assert.equal(v.what, 'view');
  assert.equal(v.name, 'sales.v');
  assert.equal(v.start, 0, 'the whole statement goes');
  assert.equal(v.end, 'alter view sales.v'.length);
  assert.equal(v.text, '');
  const f = tpl('select 1;\nALTER FUNCTION app.calc|;');
  assert.equal(f.what, 'function');
  assert.equal(f.start, 'select 1;\n'.length, 'the statement after a semicolon');
  assert.equal(f.end, 'select 1;\nALTER FUNCTION app.calc'.length, 'the semicolon stays');
  assert.equal(tpl('alter procedure dbo.load_day|', 'mssql').what, 'procedure');
  assert.equal(tpl('alter proc dbo.load_day|', 'mssql').what, 'procedure', 'SQL Server PROC');
  assert.equal(tpl('alter procedure app.refresh|').what, 'procedure', 'a PostgreSQL procedure');
  assert.equal(tpl('alter view [dbo].[My View]|', 'mssql').name, '[dbo].[My View]', 'quoted parts stay as typed');
});

test('no ALTER template where it cannot be exact', () => {
  assert.equal(tpl('alter proc p|'), null, 'PROC is SQL Server only');
  for (const eng of ['clickhouse', 'athena']) assert.equal(tpl('alter view v|', eng), null, eng + ' is read-only');
  assert.equal(tpl('alter view|'), null, 'no name');
  assert.equal(tpl('alter view v| as select 1'), null, 'a written body stays');
  assert.equal(tpl('alter vi|ew v'), null, 'the caret inside a word');
  assert.equal(tpl('-- alter view v|'), null, 'inside a comment');
  assert.equal(tpl('alter index ix|'), null, 'other objects get nothing');
  assert.equal(tpl('alter materialized view m|'), null, 'a materialized view cannot be replaced');
});

test('ALTER TABLE t gives an add-column template with two fields', () => {
  const t = tpl('alter table orders|');
  assert.equal(t.kind, 'alter');
  assert.equal(t.text, ' ADD COLUMN <column> <type>');
  assert.deepEqual(fields(t), ['<column>', '<type>']);
  assert.equal(t.start, 'alter table orders'.length);
  assert.equal(t.caretAt, t.text.length);
  assert.equal(tpl('ALTER TABLE orders|', 'mssql').text, ' ADD <column> <type>', 'SQL Server has no COLUMN word');
  assert.equal(tpl('alter table nope|'), null, 'a table the catalog does not know');
  assert.equal(tpl('alter table orders| add x int'), null, 'a written clause stays');
  assert.equal(W.qhTemplateItem(t).label, 'Template: ALTER TABLE, add a column');
});

test('qhAlterScriptText: PostgreSQL gets CREATE OR REPLACE', () => {
  const view = 'CREATE OR REPLACE VIEW public.v AS\n SELECT 1;';
  assert.deepEqual(W.qhAlterScriptText(view, 'postgres'), { text: view, head: 0 }, 'the server text already says OR REPLACE');
  assert.equal(W.qhAlterScriptText('CREATE VIEW v AS SELECT 1', 'postgres').text, 'CREATE OR REPLACE VIEW v AS SELECT 1');
  assert.equal(W.qhAlterScriptText('create function f() returns int language sql as $$ select 1 $$;', 'postgres').text,
    'create or replace function f() returns int language sql as $$ select 1 $$;', 'the case of the text stays');
  const fn = 'CREATE OR REPLACE FUNCTION app.calc(a integer)\n RETURNS integer\n LANGUAGE sql\nAS $function$ select a * 2 $function$;';
  assert.equal(W.qhAlterScriptText(fn, 'postgres').text, fn);
  assert.equal(W.qhAlterScriptText('/* old */\nCREATE PROCEDURE p() LANGUAGE sql AS $$ $$', 'postgres').text,
    '/* old */\nCREATE OR REPLACE PROCEDURE p() LANGUAGE sql AS $$ $$', 'a leading comment stays');
  assert.equal(W.qhAlterScriptText('CREATE MATERIALIZED VIEW m AS SELECT 1', 'postgres'), null);
  assert.equal(W.qhAlterScriptText('CREATE TABLE t (id int);', 'postgres'), null);
  assert.equal(W.qhAlterScriptText('', 'postgres'), null);
});

test('qhAlterScriptText: SQL Server gets ALTER', () => {
  assert.equal(W.qhAlterScriptText('CREATE VIEW dbo.v AS SELECT 1', 'mssql').text, 'ALTER VIEW dbo.v AS SELECT 1');
  assert.equal(W.qhAlterScriptText('CREATE PROCEDURE dbo.p AS SELECT 1', 'mssql').text, 'ALTER PROCEDURE dbo.p AS SELECT 1');
  assert.equal(W.qhAlterScriptText('create proc dbo.p as select 1', 'mssql').text, 'alter proc dbo.p as select 1');
  assert.equal(W.qhAlterScriptText('CREATE OR ALTER FUNCTION dbo.f() RETURNS int AS BEGIN RETURN 1 END', 'mssql').text,
    'ALTER FUNCTION dbo.f() RETURNS int AS BEGIN RETURN 1 END');
  const lead = '/* header /* nested */ still header */\n-- note\nSET ANSI_NULLS ON\nGO\nSET QUOTED_IDENTIFIER ON;\nGO\n';
  const got = W.qhAlterScriptText(lead + 'CREATE PROCEDURE dbo.p\nAS\nSELECT 1', 'mssql');
  assert.equal(got.text, lead + 'ALTER PROCEDURE dbo.p\nAS\nSELECT 1', 'comments, SET options and GO lines stay');
  assert.equal(got.head, lead.length);
  assert.equal(W.qhAlterScriptText('-- CREATE VIEW old\nCREATE VIEW dbo.v AS SELECT 1', 'mssql').text,
    '-- CREATE VIEW old\nALTER VIEW dbo.v AS SELECT 1', 'a CREATE in a comment stays');
  assert.equal(W.qhAlterScriptText('CREATE TABLE [dbo].[t] (id int);', 'mssql'), null);
  assert.equal(W.qhAlterScriptText('CREATE TRIGGER dbo.tr ON dbo.t AFTER INSERT AS SELECT 1', 'mssql'), null);
});

test('qhAlterApply puts the definition over the statement', () => {
  const sql = 'select 1;\nalter view sales.v;';
  const tp = tpl('select 1;\nalter view sales.v|;');
  const r = W.qhAlterApply(sql, tp, { name: 'sales.v', kind: 'view', built: false, ddl: 'CREATE OR REPLACE VIEW sales.v AS\n SELECT 1;' }, 'postgres');
  assert.equal(r.text, 'select 1;\nCREATE OR REPLACE VIEW sales.v AS\n SELECT 1;', 'the typed semicolon stays, the script drops its own');
  assert.equal(r.caret, 'select 1;\nCREATE OR REPLACE VIEW sales.v AS'.length, 'the caret at the end of the head line');
  const ms = 'alter proc dbo.load_day';
  const mt = tpl(ms + '|', 'mssql');
  const m = W.qhAlterApply(ms, mt, { kind: 'procedure', ddl: 'CREATE PROCEDURE dbo.load_day @d date\nAS\nSELECT @d' }, 'mssql');
  assert.equal(m.text, 'ALTER PROCEDURE dbo.load_day @d date\nAS\nSELECT @d');
  assert.equal(m.caret, 'ALTER PROCEDURE dbo.load_day @d date'.length);
  assert.deepEqual(W.qhAlterApply(sql, tp, { kind: 'table', ddl: 'CREATE TABLE sales.v ();' }, 'postgres'),
    { error: 'sales.v is a table, not a view.' });
  assert.match(W.qhAlterApply(sql, tp, { kind: 'materialized view', ddl: 'CREATE MATERIALIZED VIEW sales.v AS SELECT 1' }, 'postgres').error,
    /cannot replace a materialized view/);
  assert.match(W.qhAlterApply(sql, tp, { kind: 'view', ddl: 'SELECT 1' }, 'postgres').error, /cannot change the definition of sales\.v/);
});

// ---------------------------------------------------------------------------
// The real editor
// ---------------------------------------------------------------------------

function mount(initial, engineId = 'postgres', extra = {}) {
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
    return React.createElement(win.SqlEditor, { value: v, docId: 't1', fontSize: 13, schema: SCHEMA, engineId, onChange: setV, ...extra });
  }
  const root = ReactDOM.createRoot(win.document.getElementById('root'));
  React.act(() => root.render(React.createElement(Host)));
  const drv = editorDriver(win);
  const frame = () => new Promise(r => win.requestAnimationFrame(r));
  return {
    win, drv, ctl, frame,
    caret(pos) { drv.caret(pos); },
    type(s) {
      for (const ch of s) {
        const [a, b] = drv.sel, v = drv.text;
        React.act(() => {
          drv.beforeInput('insertText', ch);
          drv.input(v.slice(0, a) + ch + v.slice(b), a + 1, 'insertText', ch);
        });
      }
    },
    press(key, mods = {}) {
      let ev;
      React.act(() => { ev = drv.key(key, mods); });
      return ev;
    },
    // Run `fn` (it settles the stubbed read), then let the promise chain end.
    async settle(fn) {
      await React.act(async () => { fn(); await new Promise(r => setTimeout(r, 0)); });
    },
  };
}

// A stubbed GET .../ddl read that the test settles by hand.
function stub() {
  const s = { calls: [], notices: [] };
  s.p = new Promise((res, rej) => { s.resolve = res; s.reject = rej; });
  s.props = { onFetchDdl: (n) => { s.calls.push(n); return s.p; }, onNotice: (m, k) => s.notices.push([m, k || null]) };
  return s;
}

const dom = JSDOM ? {} : { skip: 'jsdom not installed' };

test('PostgreSQL: Tab after ALTER VIEW v puts the current definition there', dom, async () => {
  const s = stub();
  const ed = mount('alter view sales.v', 'postgres', s.props);
  ed.caret(18);
  const ev = ed.press('Tab');
  assert.ok(ev.defaultPrevented);
  assert.equal(ed.ctl.v, 'alter view sales.v', 'nothing changes before the answer');
  await ed.settle(() => s.resolve({ name: 'sales.v', kind: 'view', built: false, ddl: 'CREATE OR REPLACE VIEW sales.v AS\n SELECT 1 AS x;' }));
  assert.deepEqual(s.calls, ['sales.v']);
  assert.equal(ed.ctl.v, 'CREATE OR REPLACE VIEW sales.v AS\n SELECT 1 AS x;');
  await ed.frame();
  assert.equal(ed.drv.sel[0], 'CREATE OR REPLACE VIEW sales.v AS'.length, 'the caret at the end of the head line');
  assert.deepEqual(s.notices, []);
  ed.press('z', { ctrlKey: true });
  assert.equal(ed.ctl.v, 'alter view sales.v', 'one Ctrl+Z takes it back');
});

test('SQL Server: Tab after ALTER PROC p writes ALTER PROCEDURE', dom, async () => {
  const s = stub();
  const ed = mount('alter proc dbo.load_day', 'mssql', s.props);
  ed.caret(23);
  ed.press('Tab');
  await ed.settle(() => s.resolve({ name: 'dbo.load_day', kind: 'procedure', built: false,
    ddl: '-- loads one day\nCREATE PROCEDURE dbo.load_day @d date\nAS\nSELECT @d' }));
  assert.deepEqual(s.calls, ['dbo.load_day']);
  assert.equal(ed.ctl.v, '-- loads one day\nALTER PROCEDURE dbo.load_day @d date\nAS\nSELECT @d');
});

test('a late answer after a caret move or an edit does nothing', dom, async () => {
  const s = stub();
  const ed = mount('alter view sales.v', 'postgres', s.props);
  ed.caret(18);
  ed.press('Tab');
  ed.caret(0);
  await ed.settle(() => s.resolve({ kind: 'view', ddl: 'CREATE OR REPLACE VIEW sales.v AS SELECT 1' }));
  assert.equal(ed.ctl.v, 'alter view sales.v', 'the caret moved');
  assert.deepEqual(s.notices, []);
  const t = stub();
  const ed2 = mount('alter view sales.v', 'postgres', t.props);
  ed2.caret(18);
  ed2.press('Tab');
  ed2.type('x');
  await ed2.settle(() => t.resolve({ kind: 'view', ddl: 'CREATE OR REPLACE VIEW sales.v AS SELECT 1' }));
  assert.equal(ed2.ctl.v, 'alter view sales.vx', 'the text changed');
});

test('a failed read or a wrong kind shows a notice and keeps the text', dom, async () => {
  const s = stub();
  const ed = mount('alter view sales.v', 'postgres', s.props);
  ed.caret(18);
  ed.press('Tab');
  await ed.settle(() => s.reject(new Error('No such object.')));
  assert.equal(ed.ctl.v, 'alter view sales.v');
  assert.deepEqual(s.notices, [['No such object.', 'err']]);
  const t = stub();
  const ed2 = mount('alter view sales.v', 'postgres', t.props);
  ed2.caret(18);
  ed2.press('Tab');
  await ed2.settle(() => t.resolve({ kind: 'table', built: true, ddl: 'CREATE TABLE sales.v ();' }));
  assert.equal(ed2.ctl.v, 'alter view sales.v');
  assert.deepEqual(t.notices, [['sales.v is a table, not a view.', 'err']]);
  const notes = [];
  const ed3 = mount('alter view sales.v', 'postgres', { onNotice: (m) => notes.push(m) });
  ed3.caret(18);
  ed3.press('Tab');
  assert.deepEqual(notes, ['This editor cannot read the definition of sales.v.'], 'no reader: a notice, not silence');
});

test('Tab after ALTER TABLE t writes the add-column fields', dom, async () => {
  const ed = mount('alter table orders');
  ed.caret(18);
  ed.press('Tab');
  assert.equal(ed.ctl.v, 'alter table orders ADD COLUMN <column> <type>');
  await ed.frame();
  assert.equal(ed.drv.selText, '<column>');
  ed.press('Tab');
  assert.equal(ed.drv.selText, '<type>');
});

// ---------------------------------------------------------------------------
// The wiring
// ---------------------------------------------------------------------------

test('the app gives the editor the same read as Script as CREATE', () => {
  const app = web('qh-app.jsx');
  assert.match(app, /onScriptCreate=\{scriptCreateHere\} onFetchDdl=\{fetchDdlHere\}/);
  assert.match(app, /const fetchDdlHere = \(name\) => \{[\s\S]{0,300}?return qhApi\.objectDdl\(c\.id, db\.id, name\);/);
  const src = web('qh-editor.jsx');
  assert.match(src, /\['Tab after ALTER TABLE t', 'Write a template to add a column'\]/);
  assert.match(src, /\['Tab after ALTER VIEW, FUNCTION or PROCEDURE name', 'Write the current definition, ready to edit'\]/);
  assert.equal((src.match(/if \(tp\.kind === 'script'\) fetchAlter\(e\.target, tp\);/g) || []).length, 2, 'both editor copies');
  assert.equal((src.match(/const fetchAlter = \(ta, tp\) =>/g) || []).length, 2);
});
