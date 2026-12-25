// Convert EXEC to script (2026-12-11, Devart C4). SQL Server only.
//
// Shift+Alt+X on an EXEC statement reads the procedure's definition and puts
// an inline script in place of the call: one DECLARE per parameter, then the
// body. qhProcHeader reads the CREATE PROCEDURE header. qhExecToScript builds
// the text. Both are pure. The mount tests check the key on both engines.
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
const dom = JSDOM ? {} : { skip: 'jsdom not installed' };

const W = loadInto(bareWindow(), 'qh-data.jsx', 'qh-editor.jsx');
const plain = (o) => JSON.parse(JSON.stringify(o));
const P = (name, type, def = null, output = false, readonly = false) => ({ name, type, def, output, readonly });

// ---------- qhProcHeader ----------

test('a simple header: name, parameters and body', () => {
  const h = W.qhProcHeader('CREATE PROCEDURE dbo.p @a int, @b nvarchar(50) AS\nSELECT @a, @b');
  assert.deepEqual(plain(h), {
    name: 'dbo.p', params: [P('@a', 'int'), P('@b', 'nvarchar(50)')], body: 'SELECT @a, @b', external: false,
  });
});

test('brackets, comments before CREATE, defaults with commas and parentheses, OUTPUT, WITH options', () => {
  const ddl = [
    '-- Orders report',
    '/* author: x /* nested */ */',
    'CREATE OR ALTER PROC [dbo].[Order Report] (',
    '  @from [date],',
    "  @to AS date = '2026-01-01',",
    "  @note nvarchar(100) = N'a, b (c)',  -- a comment, with a comma",
    '  @amt decimal(12, 2) = -1.5,',
    '  @rows int = NULL OUTPUT',
    ')',
    "WITH RECOMPILE, EXECUTE AS 'dbo'",
    'AS',
    'BEGIN',
    '  SET NOCOUNT ON;',
    '  SELECT @rows = 1;',
    'END',
  ].join('\n');
  const h = W.qhProcHeader(ddl);
  assert.equal(h.name, '[dbo].[Order Report]');
  assert.deepEqual(plain(h.params), [
    P('@from', '[date]'),
    P('@to', 'date', "'2026-01-01'"),
    P('@note', 'nvarchar(100)', "N'a, b (c)'"),
    P('@amt', 'decimal(12, 2)', '-1.5'),
    P('@rows', 'int', 'NULL', true),
  ]);
  assert.equal(h.body, 'BEGIN\n  SET NOCOUNT ON;\n  SELECT @rows = 1;\nEND', 'the AS of EXECUTE AS is an option');
});

test('a READONLY table type, OUT after a default, and AS after a parameter name', () => {
  const h = W.qhProcHeader("CREATE PROCEDURE dbo.load @rows dbo.RowList READONLY, @mode varchar(10) = 'full' OUT AS INSERT INTO t SELECT * FROM @rows");
  assert.deepEqual(plain(h.params), [P('@rows', 'dbo.RowList', null, false, true), P('@mode', 'varchar(10)', "'full'", true)]);
  assert.equal(h.body, 'INSERT INTO t SELECT * FROM @rows');
  const h2 = W.qhProcHeader('ALTER PROC p @a AS int AS SELECT @a');
  assert.deepEqual(plain(h2.params), [P('@a', 'int')]);
  assert.equal(h2.body, 'SELECT @a');
});

test('no parameters, a CLR procedure, and text that is no procedure', () => {
  assert.deepEqual(plain(W.qhProcHeader('CREATE PROCEDURE p AS SELECT 1')), { name: 'p', params: [], body: 'SELECT 1', external: false });
  assert.equal(W.qhProcHeader('CREATE PROCEDURE p @a int AS EXTERNAL NAME asm.cls.m').external, true);
  assert.equal(W.qhProcHeader('CREATE VIEW v AS SELECT 1'), null);
  assert.equal(W.qhProcHeader('SELECT 1'), null);
  assert.equal(W.qhProcHeader(''), null);
});

// ---------- qhExecCall and qhExecToScript ----------

const BODY = 'BEGIN\n  SET @out = @a;\n  RETURN;\nEND';
const H = W.qhProcHeader("CREATE PROCEDURE dbo.p @a int, @b nvarchar(50) = N'x', @c date, @out int OUTPUT AS\n" + BODY);
const HEAD = '-- Script of dbo.p. RETURN ends the batch here.';

test('named arguments, a default for a missing one, and OUTPUT', () => {
  const s = W.qhExecToScript("EXEC dbo.p @a = 1, @c = '2026-12-11', @out = @res OUTPUT", H);
  assert.equal(s, [
    HEAD,
    'DECLARE @a int = 1;',
    "DECLARE @b nvarchar(50) = N'x';",
    "DECLARE @c date = '2026-12-11';",
    'DECLARE @out int = @res; -- OUTPUT: the call reads it into @res',
    '',
    BODY,
  ].join('\n'));
});

test('positional arguments, DEFAULT, and a missing argument without a default', () => {
  const s = W.qhExecToScript("EXECUTE dbo.p 5, DEFAULT, '2026-01-01'", H);
  assert.equal(s.split('\n\n')[0], [
    HEAD,
    'DECLARE @a int = 5;',
    "DECLARE @b nvarchar(50) = N'x';",
    "DECLARE @c date = '2026-01-01';",
    'DECLARE @out int = NULL; -- no value, OUTPUT',
  ].join('\n'));
  const s2 = W.qhExecToScript('EXEC dbo.p @a = 1', H);
  assert.ok(s2.includes('\nDECLARE @c date = NULL; -- no value\n'), s2);
});

test('a return variable, a variable of the same name, an unknown name and a bare word', () => {
  const s = W.qhExecToScript('EXEC @rc = dbo.p abc, @out = @out OUTPUT, @zz = 1', H);
  const lines = s.split('\n');
  assert.equal(lines[1], '-- @rc is left out: a script has no return value.');
  assert.ok(lines.includes('-- @zz is not a parameter of dbo.p.'), s);
  assert.ok(lines.includes("DECLARE @a int = 'abc';"), 'a bare word is a string in T-SQL');
  assert.ok(lines.includes('-- @out: the batch declares it already.'), s);
});

test('a READONLY table parameter gets a table variable and an INSERT', () => {
  const h = W.qhProcHeader("CREATE PROCEDURE dbo.load @rows dbo.RowList READONLY, @mode varchar(10) = 'full' OUT AS SELECT 1");
  const s = W.qhExecToScript('EXEC dbo.load @rows = @list', h);
  assert.equal(s.split('\n\n')[0], [
    '-- Script of dbo.load. RETURN ends the batch here.',
    'DECLARE @rows dbo.RowList;',
    'INSERT INTO @rows SELECT * FROM @list;',
    "DECLARE @mode varchar(10) = 'full'; -- OUTPUT",
  ].join('\n'));
});

test('no script for dynamic SQL, a procedure variable or another statement', () => {
  assert.equal(W.qhExecToScript("EXEC ('select 1')", H), null);
  assert.equal(W.qhExecCall("EXEC (N'select 1')"), null);
  assert.equal(W.qhExecCall('EXEC @proc'), null);
  assert.equal(W.qhExecCall('SELECT 1'), null);
  assert.equal(W.qhExecToScript('EXEC dbo.p 1', null), null);
});

test('the call at the caret ends where its arguments end', () => {
  const t1 = 'SELECT 1;\nEXEC dbo.p @a = 1;\nSELECT 2';
  const r1 = W.qhExecCallAt(t1, t1.indexOf('dbo.p'));
  assert.equal(t1.slice(r1.start, r1.end), 'EXEC dbo.p @a = 1');
  const t2 = 'EXEC dbo.p 1\nSELECT 2';
  const r2 = W.qhExecCallAt(t2, 2);
  assert.equal(t2.slice(r2.start, r2.end), 'EXEC dbo.p 1', 'no semicolon');
  assert.equal(W.qhExecCallAt(t1, 3), null, 'the caret on the SELECT');
});

// ---------- the real editor ----------

function mount(initial, eng, fetchDdl) {
  const d = new JSDOM('<!doctype html><div id="root"></div>', { pretendToBeVisual: true, url: 'https://localhost/' });
  for (const k of ['window', 'document', 'navigator', 'HTMLElement', 'Element', 'Node', 'Event',
                   'KeyboardEvent', 'MouseEvent', 'InputEvent', 'getComputedStyle', 'requestAnimationFrame',
                   'cancelAnimationFrame', 'localStorage']) {
    Object.defineProperty(globalThis, k, { value: d.window[k], configurable: true, writable: true });
  }
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  const React = require_('react');
  const ReactDOM = require_('react-dom/client');
  globalThis.React = React;
  const win = d.window;
  win.React = React;
  win.ReactDOM = require_('react-dom');
  loadInto(win, 'qh-data.jsx', 'qh-editor.jsx');
  const ctl = { notices: [], asked: [] };
  const docId = 'c4-' + Math.random();
  const fetch = (name) => { ctl.asked.push(name); return fetchDdl(name); };
  function Host() {
    const [v, setV] = React.useState(initial);
    ctl.text = v;
    return React.createElement(win.SqlEditor, { value: v, docId, fontSize: 13, schema: { tables: [] }, engineId: eng,
      onChange: setV, onNotice: (m) => ctl.notices.push(m), onFetchDdl: fetch });
  }
  const root = ReactDOM.createRoot(win.document.getElementById('root'));
  React.act(() => root.render(React.createElement(Host)));
  const drv = editorDriver(win);
  return {
    drv, ctl,
    press(pos) {
      let ev;
      React.act(() => { drv.caret(pos); ev = drv.key('˛', { code: 'KeyX', shiftKey: true, altKey: true }); });
      return ev;
    },
    undo() { React.act(() => { drv.key('z', { ctrlKey: true }); }); },
    input(next) { React.act(() => { drv.input(next, next.length); }); },
    wait(ms) { return React.act(() => new Promise(r => setTimeout(r, ms))); },
  };
}

const DDL = 'CREATE PROCEDURE dbo.p @a int, @b int = 2 AS\nSELECT @a + @b';

test('Shift+Alt+X replaces the call with the script in one undo step', dom, async () => {
  const sql = 'SELECT 0;\nEXEC dbo.p @a = 1;';
  const ed = mount(sql, 'mssql', async () => ({ kind: 'procedure', ddl: DDL }));
  const ev = ed.press(sql.indexOf('dbo.p'));
  assert.equal(ev.defaultPrevented, true);
  await ed.wait(30);
  assert.deepEqual(ed.ctl.asked, ['dbo.p']);
  assert.equal(ed.ctl.text, 'SELECT 0;\n-- Script of dbo.p. RETURN ends the batch here.\nDECLARE @a int = 1;\nDECLARE @b int = 2;\n\nSELECT @a + @b;');
  ed.undo();
  assert.equal(ed.ctl.text, sql);
});

test('a failed read shows the server sentence and changes nothing', dom, async () => {
  const why = 'QueryHub cannot read the text of this procedure. The read login needs VIEW DEFINITION on it.';
  const sql = 'EXEC dbo.p 1';
  const ed = mount(sql, 'mssql', async () => { throw new Error(why); });
  ed.press(6);
  await ed.wait(30);
  assert.deepEqual(ed.ctl.notices, [why]);
  assert.equal(ed.ctl.text, sql);
});

test('an object that is no procedure gets a notice', dom, async () => {
  const ed = mount('EXEC dbo.v', 'mssql', async () => ({ kind: 'view', ddl: 'CREATE VIEW dbo.v AS SELECT 1' }));
  ed.press(6);
  await ed.wait(30);
  assert.deepEqual(ed.ctl.notices, ['dbo.v is not a procedure.']);
  assert.equal(ed.ctl.text, 'EXEC dbo.v');
});

test('a late answer after the text changed is dropped', dom, async () => {
  let answer;
  const ed = mount('EXEC dbo.p 1', 'mssql', () => new Promise(r => { answer = r; }));
  ed.press(6);
  await ed.wait(10);
  ed.input('EXEC dbo.p 1 -- edited');
  answer({ kind: 'procedure', ddl: DDL });
  await ed.wait(30);
  assert.equal(ed.ctl.text, 'EXEC dbo.p 1 -- edited');
  assert.deepEqual(ed.ctl.notices, []);
});

test('the command works only on SQL Server and only on an EXEC', dom, async () => {
  const pg = mount('EXEC dbo.p 1', 'postgres', async () => ({ kind: 'procedure', ddl: DDL }));
  pg.press(6);
  await pg.wait(20);
  assert.deepEqual(pg.ctl.asked, [], 'no read on PostgreSQL');
  assert.deepEqual(pg.ctl.notices, ['Convert EXEC to script works on SQL Server only.']);
  const ms = mount('SELECT 1', 'mssql', async () => ({ kind: 'procedure', ddl: DDL }));
  ms.press(2);
  await ms.wait(20);
  assert.deepEqual(ms.ctl.asked, []);
  assert.deepEqual(ms.ctl.notices, ['Put the caret on an EXEC statement that calls a procedure.']);
});

test('the app, both editors and the shortcut list are wired', () => {
  const ed = web('qh-editor.jsx');
  assert.equal(ed.match(/const execToScriptNow = \(\) => \{/g).length, 2, 'both editor copies');
  assert.equal(ed.match(/e\.code === 'KeyX'\) \{\n\s+e\.preventDefault\(\); setAc\(null\);\n\s+execToScriptNow\(\);/g).length, 2);
  assert.equal(ed.match(/if \(engineId !== 'mssql'\) \{ say\('Convert EXEC to script works on SQL Server only\.'\); return; \}/g).length, 2);
  assert.ok(ed.includes("['⇧ + ⌥ / Alt + X', 'Turn EXEC into an inline script (SQL Server)']"));
  const app = web('qh-app.jsx');
  assert.match(app, /onScriptCreate=\{scriptCreateHere\}[^\n]*onFetchDdl=\{fetchDdlHere\}/);
  assert.match(app, /const fetchDdlHere = \(name\) => \{[\s\S]{0,300}return qhApi\.objectDdl\(c\.id, db\.id, name\);/);
});
