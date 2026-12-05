// Download of a result in another shape (2026-10-25).
//
// CSV and Excel come from the server as plain files, and a link is enough. JSON,
// Markdown and SQL INSERT are built by the server while it reads the stored,
// masked CSV, and the server refuses a result with too many rows (413). A plain
// link would save that error as the file, so these go through fetch: a refusal
// shows its message, and only a good answer becomes a file.

const QH_RESULT_FORMATS = {
  'csv-bom': { ext: 'csv', label: 'CSV for Excel', viaLink: true },
  tsv: { ext: 'tsv', label: 'TSV', viaLink: false },
  json: { ext: 'json', label: 'JSON', viaLink: false },
  md: { ext: 'md', label: 'Markdown table', viaLink: false },
  sql: { ext: 'sql', label: 'SQL INSERT', viaLink: false },
};

// Resolves to { ok: true } or { ok: false, message }. It never rejects.
// `env` lets a test pass its own fetch, document, URL and setTimeout.
async function qhDownloadResultFile(url, filename, env) {
  const e = env || {};
  const doFetch = e.fetch || window.fetch.bind(window);
  const doc = e.document || document;
  const urlApi = e.URL || URL;
  try {
    const res = await doFetch(url, { credentials: 'same-origin' });
    if (!res.ok) {
      let message = 'The download failed (' + res.status + ').';
      try {
        const body = await res.json();
        if (body && body.error && body.error.message) message = body.error.message;
      } catch (err) { /* the answer was not JSON */ }
      return { ok: false, message };
    }
    const blob = await res.blob();
    const a = doc.createElement('a');
    a.href = urlApi.createObjectURL(blob);
    a.download = filename;
    a.rel = 'noopener';
    a.click();
    (e.setTimeout || setTimeout)(() => urlApi.revokeObjectURL(a.href), 10000);
    return { ok: true };
  } catch (err) {
    return { ok: false, message: 'The download failed. Check your connection.' };
  }
}

// Generate script as (2026-11-10).
//
// The result grid copies SQL that it builds from the selected cells. This code
// only builds text. Nothing runs, and a write that the person runs later still
// goes through approval. A masked value never goes into the text: the column
// is dropped, and a comment names it.

const QH_RESULT_SCRIPT_LABELS = {
  insert: 'INSERT',
  'where-in': 'WHERE IN (…)',
  'where-andor': 'WHERE … AND … OR',
  update: 'UPDATE',
};

// The script kinds the grid offers for one engine. UPDATE is offered only on
// the engines where QueryHub runs writes.
function qhResultScriptKinds(engineId) {
  const kinds = ['insert', 'where-in', 'where-andor'];
  if (engineId === 'postgres' || engineId === 'mssql') kinds.push('update');
  return kinds;
}

// Driver and catalog type names that hold a number.
const QH_SCRIPT_NUMERIC_TYPE = /^(?:u?int\d*|integer|smallint|bigint|tinyint|mediumint|smallserial|bigserial|serial\d*|numeric|decimal|dec|real|float\d*|double(?: precision)?|number)\b/i;
const QH_SCRIPT_NUMBER_TEXT = /^-?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?$/;

function qhScriptIdent(name, engineId) {
  if (typeof qhQuoteIdentFor === 'function') return qhQuoteIdentFor(name, engineId);
  if (typeof qhQuoteIdent === 'function') return qhQuoteIdent(name);
  return '"' + String(name).replace(/"/g, '""') + '"';
}

// One value as an SQL literal. A value in a numeric column stays unquoted only
// when its text is a plain number, so a stray string never becomes SQL code.
function qhScriptLiteral(v, type, engineId) {
  if (v == null) return 'NULL';
  // SQL Server has no true / false literal. Its bit column takes 1 and 0.
  if (typeof v === 'boolean') return engineId === 'mssql' ? (v ? '1' : '0') : (v ? 'true' : 'false');
  if (typeof v === 'number' && Number.isFinite(v)) return String(v);
  const s = typeof v === 'object' ? JSON.stringify(v) : String(v);
  if (type && QH_SCRIPT_NUMERIC_TYPE.test(String(type)) && QH_SCRIPT_NUMBER_TEXT.test(s.trim())) return s.trim();
  return (engineId === 'mssql' ? "N'" : "'") + s.replace(/'/g, "''") + "'";
}

// A column name inside a comment. A line break would end the comment.
function qhScriptCommentName(name) { return String(name).replace(/[\r\n]+/g, ' '); }

// The SQL for one script kind.
//   columns     the selected column names, in display order
//   rows        one array per selected row, aligned with `columns`
//   allColumns  every column of the result, and fullRows the whole rows
//               aligned with it (the UPDATE key comes from there)
//   table       the relation as SQL text, already quoted. Empty gives table_name.
//   masked      the names of the masked columns (a Set or an array)
//   pkCols      the primary key columns, when the caller knows them
//   types       column name -> type name, to tell numbers from strings
// Returns '' when there is nothing to write.
function qhResultScript(kind, opts) {
  const o = opts || {};
  const engineId = o.engineId || 'postgres';
  if (!qhResultScriptKinds(engineId).includes(kind)) return '';
  const columns = o.columns || [];
  const rows = o.rows || [];
  if (!columns.length || !rows.length) return '';
  const masked = o.masked instanceof Set ? o.masked : new Set(o.masked || []);
  const types = o.types || {};
  const allColumns = o.allColumns || columns;
  const fullRows = o.fullRows || [];
  const q = (n) => qhScriptIdent(n, engineId);
  const lit = (v, c) => qhScriptLiteral(v, types[c], engineId);
  const eq = (c, v) => (v == null ? q(c) + ' IS NULL' : q(c) + ' = ' + lit(v, c));

  const keep = [], skipped = [];
  columns.forEach((c, i) => (masked.has(c) ? skipped.push(qhScriptCommentName(c)) : keep.push(i)));
  const skipLine = skipped.length
    ? '-- Skipped masked column' + (skipped.length > 1 ? 's' : '') + ': ' + skipped.join(', ') : null;
  if (!keep.length) return skipLine;

  const head = [];
  if (!o.table) head.push('-- Replace table_name with the real table.');
  if (skipLine) head.push(skipLine);
  const table = o.table || 'table_name';
  // The column indexes each row writes. `rowColumns[ri]` lists the column names
  // that were selected in row ri (a Set or an array). A row never writes a
  // column that was not selected in it, whatever the other rows selected.
  const rowSel = Array.isArray(o.rowColumns) ? o.rowColumns : null;
  const perRow = rows.map((_, ri) => {
    const sel = rowSel && rowSel[ri] ? new Set(rowSel[ri]) : null;
    return keep.filter(j => !sel || sel.has(columns[j]));
  });
  const val = (ri, j) => (rows[ri] || [])[j];
  const live = rows.map((_, ri) => ri).filter(ri => perRow[ri].length);
  if (!live.length) return head.join('\n');

  // WHERE (a = 1 AND b = 2) OR (…), one line for each different row.
  const andOr = () => {
    const seen = new Set(), conds = [];
    live.forEach((ri) => {
      const s = '(' + perRow[ri].map(j => eq(columns[j], val(ri, j))).join(' AND ') + ')';
      if (!seen.has(s)) { seen.add(s); conds.push(s); }
    });
    return conds.map((s, i) => (i ? '   OR ' : 'WHERE ') + s).join('\n');
  };

  let body = '';
  if (kind === 'insert') {
    body = live.map(ri => 'INSERT INTO ' + table + ' (' + perRow[ri].map(j => q(columns[j])).join(', ') + ') VALUES ('
      + perRow[ri].map(j => lit(val(ri, j), columns[j])).join(', ') + ');').join('\n');
  } else if (kind === 'where-in') {
    const first = perRow[live[0]];
    const single = first.length === 1 && live.every(ri => perRow[ri].length === 1 && perRow[ri][0] === first[0]);
    if (!single) {
      head.push('-- Several columns: written as AND / OR.');
      body = andOr();
    } else {
      const c = columns[first[0]], seen = new Set(), list = [];
      let hasNull = false;
      live.forEach((ri) => {
        const v = val(ri, first[0]);
        if (v == null) { hasNull = true; return; }
        const s = lit(v, c);
        if (!seen.has(s)) { seen.add(s); list.push(s); }
      });
      body = list.length
        ? 'WHERE ' + q(c) + ' IN (' + list.join(', ') + ')' + (hasNull ? ' OR ' + q(c) + ' IS NULL' : '')
        : 'WHERE ' + q(c) + ' IS NULL';
    }
  } else if (kind === 'where-andor') {
    body = andOr();
  } else if (kind === 'update') {
    // The key: the known primary key columns that the result holds. A masked
    // key column cannot be used, because its value would go into the text.
    const keyCols = (o.pkCols || []).filter(k => allColumns.includes(k) && !masked.has(k));
    const keyIdx = keyCols.map(k => allColumns.indexOf(k));
    if (!keyCols.length) head.push('-- No primary key in the result. Add a WHERE condition before you run this.');
    // PostgreSQL: a plain UPDATE of a table also changes its child tables and
    // partitions, and a key is unique inside one table only. The tableoid
    // test keeps the write on the table that the row came from, and the
    // subquery fails when two rows share the key. `only` (FROM ONLY) needs
    // neither, because ONLY leaves the child tables out.
    const guard = engineId === 'postgres' && o.table && !o.only;
    const target = (engineId === 'postgres' && o.only && o.table ? 'ONLY ' : '') + table;
    const lines = [];
    live.forEach((ri) => {
      const setIdx = perRow[ri].filter(j => !keyCols.includes(columns[j]));
      if (!setIdx.length) return;
      const set = setIdx.map(j => q(columns[j]) + ' = ' + lit(val(ri, j), columns[j])).join(', ');
      const full = fullRows[ri];
      const key = keyCols.length && full ? keyCols.map((k, n) => eq(k, full[keyIdx[n]])).join(' AND ') : '';
      const where = key && guard ? key + ' AND tableoid = (SELECT tableoid FROM ' + table + ' WHERE ' + key + ')' : key;
      lines.push('UPDATE ' + target + ' SET ' + set + ' WHERE ' + (where || '/* add a key */') + ';');
    });
    if (!lines.length) {
      head.push('-- Every selected column is part of the key. There is nothing to set.');
      return head.join('\n');
    }
    body = lines.join('\n');
  }
  return head.concat(body ? [body] : []).join('\n');
}

// The one relation in the FROM of a single SELECT, as quoted SQL text, or null.
// It reads the statement with the editor's FROM reader (qhReadFromList), so a
// join, a subquery in FROM, a set operation, a CTE or SELECT INTO gives null.
function qhScriptUnquote(t) {
  return t.k !== 'qid' ? t.v
    : t.v[0] === '"' ? t.v.slice(1, -1).replace(/""/g, '"') : t.v.slice(1, -1).replace(/\]\]/g, ']');
}

// Reads a single SELECT with one relation in its FROM. Returns its tokens, their
// paren depth and the one relation, or null.
// `engineId` picks the dialect's clause words, so that an alias that is a clause
// word of another dialect does not end the FROM list (`orders settings JOIN b`).
// On top of the list reader, a top-level JOIN, APPLY or comma in the FROM part
// gives null, whatever the dialect: that is the second relation the reader
// could have missed. SQL Server FOR SYSTEM_TIME reads history rows, so it gives
// null too.
function qhResultScriptRead(sql, engineId) {
  if (typeof qhSqlTokens !== 'function' || typeof qhReadFromList !== 'function') return null;
  const all = qhSqlTokens(String(sql || ''));
  let S = all;
  const semi = all.findIndex(t => t.v === ';');
  if (semi >= 0) {
    if (all.slice(semi + 1).some(t => t.v !== ';')) return null;   // more than one statement
    S = all.slice(0, semi);
  }
  if (!S.length || S[0].u !== 'SELECT') return null;
  const depth = [];
  let d = 0;
  for (const t of S) { if (t.v === ')') d--; depth.push(d); if (t.v === '(') d++; }
  const stop = new Set(['UNION', 'INTERSECT', 'EXCEPT', 'INTO']);
  if (S.some((t, i) => depth[i] === 0 && t.k === 'word' && stop.has(t.u))) return null;
  const refs = qhReadFromList(S, depth, 1, 0, false, false, engineId || undefined);
  if (!refs || refs.length !== 1) return null;
  const fromAt = S.findIndex((t, i) => i > 0 && depth[i] === 0 && t.k === 'word' && t.u === 'FROM');
  if (fromAt < 0) return null;
  // The clause words every dialect shares end the FROM part. The words of one
  // dialect count only when the engine is known.
  const extra = engineId && typeof qhFromEndFor === 'function' ? qhFromEndFor(engineId) : null;
  const isName = (t) => !!t && (t.k === 'word' || t.k === 'qid');
  const clauseAt = (j) => {
    const t = S[j], nx = S[j + 1];
    if (t.u === 'GROUP' || t.u === 'ORDER') return !!nx && nx.u === 'BY';
    if (t.u === 'WINDOW') return isName(nx) && !!S[j + 2] && S[j + 2].u === 'AS';
    if (t.u === 'WHERE' || t.u === 'HAVING' || t.u === 'FOR') return true;
    return !!extra && extra.has(t.u);
  };
  let ended = false;
  for (let i = fromAt + 1; i < S.length; i++) {
    if (depth[i] !== 0) continue;
    const t = S[i];
    if (t.k !== 'word') { if (t.v === ',' && !ended) return null; continue; }
    if (t.u === 'JOIN' || t.u === 'APPLY') return null;
    if (t.u === 'FOR' && S[i + 1] && S[i + 1].k === 'word' && S[i + 1].u === 'SYSTEM_TIME') return null;
    if (!ended && clauseAt(i)) ended = true;
  }
  const only = !!S[fromAt + 1] && S[fromAt + 1].k === 'word' && S[fromAt + 1].u === 'ONLY';
  return { S, depth, ref: refs[0], only };
}

// The relation's name parts as the server reads them: a quoted part as it is
// written, an unquoted part folded the way the engine folds it (PostgreSQL to
// lower case, SQL Server keeps the case).
function qhResultScriptNames(ref, engineId) {
  return ref.parts.map(p => {
    const n = qhScriptUnquote(p);
    return p.k !== 'qid' && engineId === 'postgres' ? n.replace(/[A-Z]+/g, s => s.toLowerCase()) : n;
  });
}

// The table as quoted SQL text, or null. `ranSchema` is the schema the query ran
// in. A bare name gets it, so the script writes where the query read.
function qhResultScriptTable(sql, engineId, ranSchema) {
  const r = qhResultScriptRead(sql, engineId);
  if (!r) return null;
  const names = qhResultScriptNames(r.ref, engineId);
  if (names.length === 1 && ranSchema) names.unshift(String(ranSchema));
  return names.map(n => qhScriptIdent(n, engineId)).join('.');
}

// True when the one relation is written FROM ONLY (PostgreSQL). Then UPDATE
// ONLY leaves the child tables and partitions out, as the SELECT did.
function qhResultScriptOnly(sql, engineId) {
  const r = qhResultScriptRead(sql, engineId);
  return !!(r && r.only);
}

// The relation's name parts, unquoted, for a catalog lookup. Null as above.
function qhResultScriptRelation(sql, engineId) {
  const r = qhResultScriptRead(sql, engineId);
  return r ? r.ref.parts.map(qhScriptUnquote) : null;
}

// The primary key columns that UPDATE may use for this statement's result.
// `schema` is the editor's catalog view (tableMeta, tableMetaQ, qualify) of the
// database that ran the statement. A key column counts only when the select
// list returns it as it is: `*`, `t.*`, `id` or `t.id`. Any other item that
// gives a column the key's name (`other AS id`, `id + 1 id`) drops the key,
// because that value may not be the key. A bare table name that two schemas
// hold gives no key.
// `engineId` and `ranSchema` are optional. With the engine, an unquoted name is
// folded the way the engine folds it, and PostgreSQL matches the catalog
// exactly. Without it the match ignores case. `ranSchema` is the schema the
// query ran in: a bare name is looked up there first.
// A 3-part name (`db.schema.table`) reads the catalog only when its database is
// the one the catalog holds (`schema.context.db` or `schema.context.dbName`). A
// 4-part name, or another database, gives no key: its catalog is not loaded.
function qhResultScriptPk(sql, schema, engineId, ranSchema) {
  const r = qhResultScriptRead(sql, engineId);
  const sch = schema || {};
  if (!r) return [];
  let parts = qhResultScriptNames(r.ref, engineId);
  if (parts.length > 3) return [];
  if (parts.length === 3) {
    const ctx = sch.context || {};
    const mine = [ctx.db, ctx.dbName].filter(Boolean).map(x => String(x).toLowerCase());
    if (!mine.includes(parts[0].toLowerCase())) return [];
    parts = parts.slice(1);
  }
  const ci = engineId !== 'postgres';
  const pick = (map, key) => {
    if (!map || !key) return null;
    if (map[key]) return map[key];
    if (!ci) return null;
    const lc = key.toLowerCase();
    const k = Object.keys(map).find(x => x.toLowerCase() === lc);
    return k ? map[k] : null;
  };
  let meta = null;
  if (parts.length === 2) meta = pick(sch.tableMetaQ, parts.join('.'));
  else {
    if (ranSchema) meta = pick(sch.tableMetaQ, ranSchema + '.' + parts[0]);
    if (!meta && !(sch.qualify && sch.qualify[parts[0]] === null)) meta = pick(sch.tableMeta, parts[0]);
  }
  const pk = (meta || []).filter(c => c && c.pk).map(c => String(c.name));
  if (!pk.length) return [];
  // The select list: the depth-0 tokens between SELECT and FROM, cut at commas.
  const { S, depth } = r;
  const from = S.findIndex((t, i) => i > 0 && depth[i] === 0 && t.u === 'FROM');
  const items = [[]];
  for (let i = 1; i < (from < 0 ? S.length : from); i++) {
    if (depth[i] === 0 && S[i].v === ',') { items.push([]); continue; }
    items[items.length - 1].push(S[i]);
  }
  const lead = new Set(['DISTINCT', 'ALL']);
  const plain = new Set(), renamed = new Set();
  let star = false;
  items.forEach((it) => {
    let toks = it;
    while (toks.length && lead.has(toks[0].u)) toks = toks.slice(1);
    const last = toks[toks.length - 1];
    if (!last) return;
    if (last.v === '*' && (toks.length === 1 || (toks.length === 3 && toks[1].v === '.'))) { star = true; return; }
    const isName = (t) => t && (t.k === 'word' || t.k === 'qid');
    if (toks.length === 1 && isName(last)) { plain.add(qhScriptUnquote(last).toLowerCase()); return; }
    if (toks.length === 3 && isName(toks[0]) && toks[1].v === '.' && isName(last)) { plain.add(qhScriptUnquote(last).toLowerCase()); return; }
    if (isName(last)) renamed.add(qhScriptUnquote(last).toLowerCase());
  });
  return pk.filter(n => !renamed.has(n.toLowerCase()) && (star || plain.has(n.toLowerCase())));
}

Object.assign(window, { QH_RESULT_FORMATS, qhDownloadResultFile,
  QH_RESULT_SCRIPT_LABELS, qhResultScriptKinds, qhResultScript, qhResultScriptTable, qhResultScriptOnly,
  qhResultScriptRelation, qhResultScriptPk });
