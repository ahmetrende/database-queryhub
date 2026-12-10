// Results grid tools (2026-10-25). Sort, filter, sum and pretty-print helpers,
// plus one hook that wraps a result in a sorted and filtered view.
//
// The helpers are pure. The hook needs `React` from the global, and only when
// it is called. Nothing here touches the DOM.

const QH_RES_MAX_ROWS = 5000;

const QH_RES_NUM_RE = /^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$/;
const QH_RES_DATE_RE = /^\d{4}-\d{2}-\d{2}/;
const QH_RES_CHUNK = 2000;
const QH_RES_DISABLED_REASON =
  'Sorting and filtering work on results up to 5,000 rows. Download the result to sort a larger one.';

function qhResIsEmpty(v) {
  return v === null || v === undefined || String(v).trim() === '';
}

function qhResIsNumeric(v) {
  return QH_RES_NUM_RE.test(String(v).trim());
}

// Integer text (int8, numeric with no fraction). Past 2^53 a JavaScript number
// loses digits, so such values compare and add as BigInt.
const QH_RES_INT_RE = /^[+-]?\d+$/;
// A BigInt as a plain number when the number is exact, else the BigInt.
function qhResExactInt(b) {
  const n = Number(b);
  return Number.isSafeInteger(n) ? n : b;
}

// Negative, 0 or positive. Callers must not pass empty cells.
function qhResCompareCells(a, b) {
  const an = qhResIsNumeric(a);
  const bn = qhResIsNumeric(b);
  if (an && bn) {
    const ta = String(a).trim();
    const tb = String(b).trim();
    const na = Number(ta);
    const nb = Number(tb);
    if (QH_RES_INT_RE.test(ta) && QH_RES_INT_RE.test(tb)
        && (!Number.isSafeInteger(na) || !Number.isSafeInteger(nb))) {
      const x = BigInt(ta);
      const y = BigInt(tb);
      return x < y ? -1 : x > y ? 1 : 0;
    }
    return na - nb;
  }
  if (an) return -1;
  if (bn) return 1;
  const sa = String(a);
  const sb = String(b);
  if (QH_RES_DATE_RE.test(sa) && QH_RES_DATE_RE.test(sb)) {
    return sa < sb ? -1 : sa > sb ? 1 : 0;
  }
  return sa.localeCompare(sb, undefined, { numeric: true, sensitivity: 'base' });
}

// Returns a new sorted array. Empty cells go last in both directions.
function qhResSortRows(rows, sort) {
  if (!sort || !sort.col) return rows;
  const col = sort.col;
  const known = rows.some((r) => r && Object.prototype.hasOwnProperty.call(r, col));
  if (!known) return rows;
  const sign = sort.dir === 'desc' ? -1 : 1;
  const items = rows.map((row, i) => ({ row, i, v: row[col] }));
  items.sort((x, y) => {
    const xe = qhResIsEmpty(x.v);
    const ye = qhResIsEmpty(y.v);
    if (xe && ye) return x.i - y.i;
    if (xe) return 1;
    if (ye) return -1;
    const c = qhResCompareCells(x.v, y.v) * sign;
    return c !== 0 ? c : x.i - y.i;
  });
  return items.map((it) => it.row);
}

function qhResCellText(v) {
  return v === null || v === undefined ? '' : String(v);
}

// Find in results (2026-11-11, Devart J1). The filter box has three switches:
// match case, whole word and regular expression. qhResMatcher turns the text
// and the switches into one matcher. `ranges(s)` gives the [start, end] pairs
// of the matches in a cell (at most 200), for the marks. `test(s)` says if a
// cell matches. A regular expression that does not compile gives { error }.
// A whole word has no letter, digit or _ on either side, in any script.
const QH_RES_MAX_HITS = 200;
function qhResMatcher(text, opts) {
  const o = opts || {};
  const q = String(text === null || text === undefined ? '' : text);
  if (!q) return null;
  let re;
  try {
    const src = o.regex ? q : q.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    const body = o.word ? '(?<![\\p{L}\\p{N}_])(?:' + src + ')(?![\\p{L}\\p{N}_])' : src;
    re = new RegExp(body, 'g' + (o.word ? 'u' : '') + (o.caseSensitive ? '' : 'i'));
  } catch (err) {
    return { error: 'Not a valid regular expression.' };
  }
  const ranges = (s) => {
    const str = String(s);
    const out = [];
    re.lastIndex = 0;
    let m;
    while ((m = re.exec(str)) !== null) {
      if (m[0] === '') {
        // An empty match marks nothing. Step over one whole code point: with
        // the `u` flag, an index inside a surrogate pair (an emoji) steps back
        // to the pair start, and a step of one unit found the same match again.
        const at = m.index;
        const next = at + (re.unicode && str.codePointAt(at) > 0xFFFF ? 2 : 1);
        if (next <= at || next > str.length) break;
        re.lastIndex = next;
        continue;
      }
      out.push([m.index, m.index + m[0].length]);
      if (out.length >= QH_RES_MAX_HITS) break;
    }
    return out;
  };
  return { test: (s) => ranges(s).length > 0, ranges };
}

// The filter text split into an optional column and the text to find. The
// form `name:text` searches one column when `name` is a column of the result.
// Returns { column, text }. `column` is undefined for every column.
function qhResFilterSplit(query, cols) {
  const q = String(query === null || query === undefined ? '' : query).trim();
  const at = q.indexOf(':');
  if (at >= 0) {
    const name = q.slice(0, at).trim().toLowerCase();
    const column = (cols || []).find((c) => String(c).toLowerCase() === name);
    if (column !== undefined) return { column, text: q.slice(at + 1).trim() };
  }
  return { column: undefined, text: q };
}

// True when a switch of the filter box is on.
function qhResOptsOn(opts) {
  return !!(opts && (opts.caseSensitive || opts.word || opts.regex));
}

// Keeps rows that match the query. The form `name:text` searches one column.
// With a switch on (qhResOptsOn), the rows that qhResMatcher finds stay. A
// regular expression that does not compile keeps every row: the box shows the
// error.
function qhResFilterRows(rows, cols, query, opts) {
  const q = String(query === null || query === undefined ? '' : query).trim();
  if (!q) return rows;
  if (qhResOptsOn(opts)) {
    const sp = qhResFilterSplit(q, cols);
    if (!sp.text) return rows;
    const m = qhResMatcher(sp.text, opts);
    if (!m || m.error) return rows;
    const scan = sp.column !== undefined ? [sp.column] : (cols || []);
    return rows.filter((r) => scan.some((c) => m.test(qhResCellText(r[c]))));
  }
  const at = q.indexOf(':');
  if (at >= 0) {
    const name = q.slice(0, at).trim().toLowerCase();
    const column = (cols || []).find((c) => String(c).toLowerCase() === name);
    if (column !== undefined) {
      const text = q.slice(at + 1).trim().toLowerCase();
      if (!text) return rows;
      return rows.filter((r) => qhResCellText(r[column]).toLowerCase().includes(text));
    }
  }
  const needle = q.toLowerCase();
  return rows.filter((r) => (cols || []).some((c) => qhResCellText(r[c]).toLowerCase().includes(needle)));
}

// The sum bar of a selection. Empty cells do not count. `distinct` counts the
// different values (Devart J2). With no number among the values, `tmin` and
// `tmax` give the lowest and the highest text: dates (YYYY-MM-DD...) compare
// as text, other text compares as qhResCompareCells does. They are null when
// a number is there or nothing is.
function qhResAggregate(values) {
  let count = 0;
  let numeric = 0;
  let sum = 0;
  let min = null;
  let max = null;
  const seen = new Set();
  const texts = [];
  // While every number is an integer, sum, min and max stay exact as BigInt.
  let allInt = true;
  let bigSum = BigInt(0);
  let bigMin = null;
  let bigMax = null;
  for (const v of values || []) {
    if (qhResIsEmpty(v)) continue;
    count += 1;
    seen.add(String(v).trim());
    if (!qhResIsNumeric(v)) { texts.push(String(v)); continue; }
    const t = String(v).trim();
    const n = Number(t);
    numeric += 1;
    sum += n;
    if (min === null || n < min) min = n;
    if (max === null || n > max) max = n;
    if (allInt && QH_RES_INT_RE.test(t)) {
      const b = BigInt(t);
      bigSum += b;
      if (bigMin === null || b < bigMin) bigMin = b;
      if (bigMax === null || b > bigMax) bigMax = b;
    } else {
      allInt = false;
    }
  }
  if (numeric > 0 && allInt) {
    sum = qhResExactInt(bigSum);
    min = qhResExactInt(bigMin);
    max = qhResExactInt(bigMax);
  }
  const distinct = seen.size;
  if (numeric === 0) {
    let tmin = null;
    let tmax = null;
    for (const t of texts) {
      if (tmin === null || qhResCompareCells(t, tmin) < 0) tmin = t;
      if (tmax === null || qhResCompareCells(t, tmax) > 0) tmax = t;
    }
    return { count, numeric, sum: null, avg: null, min: null, max: null, distinct, tmin, tmax };
  }
  return { count, numeric, sum, avg: Number(sum) / numeric, min, max, distinct, tmin: null, tmax: null };
}

// ---------------------------------------------------------------------------
// Copy a selection as CSV, JSON, XML or HTML (2026-11-11, Devart J3), and copy
// column names (Devart J4). `columns` are names. `rows` are arrays of raw cell
// values in the order of `columns`. Masked columns hold the masked text the
// server sent, as in every other copy.
// ---------------------------------------------------------------------------
const QH_RES_COPY_KINDS = [['csv', 'CSV'], ['json', 'JSON'], ['xml', 'XML'], ['html', 'HTML']];
function qhResEscXml(s) {
  // Characters that XML 1.0 does not allow are dropped.
  return String(s).replace(/[\u0000-\u0008\u000B\u000C\u000E-\u001F\uFFFE\uFFFF]/g, '')
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}
// JSON values from typed columns (2026-11-11). Web results come from the
// stored CSV file, so every cell is text and a NULL is ''. With the column's
// SQL type (result.colTypes, else the catalog type) a number column gives a
// JSON number (the text as it is, so a bigint keeps every digit), a boolean
// column gives true or false, and an empty cell of a column that is not text
// gives null (XML: null="true"). A text column keeps '' as "": there it can be
// an empty string or NULL. A value that does not read as a number or a boolean
// (a masked one) stays a string. The JSON download uses the same rule
// (result_export.json_kind in the server).
const QH_RES_JSON_NUM = /^(u?int(2|4|8|16|32|64|128|256)?|integer|smallint|bigint|tinyint|mediumint|serial|bigserial|smallserial|numeric|decimal|real|float(4|8|32|64)?|double( precision)?|oid)$/;
const QH_RES_JSON_TEXT = /^(text|varchar|char|character( varying)?|nvarchar|nchar|ntext|bpchar|name|citext|string|fixedstring|str|sysname|xml|enum(8|16)?)$/;
const QH_RES_JSON_NUMBER = /^-?(0|[1-9][0-9]*)(\.[0-9]+)?([eE][+-]?[0-9]+)?$/;
function qhResJsonKind(type) {
  let t = String(type == null ? '' : type).trim().toLowerCase();
  // LowCardinality(Nullable(String)): unwrap until nothing changes.
  for (let again = true; again;) {
    again = false;
    for (const wrap of ['nullable(', 'lowcardinality(']) {
      if (t.startsWith(wrap) && t.endsWith(')')) { t = t.slice(wrap.length, -1).trim(); again = true; }
    }
  }
  if (!t) return 'text';
  if (t.endsWith('[]') || t.startsWith('array(')) return 'other';
  const base = t.split('(')[0].trim();
  if (QH_RES_JSON_NUM.test(base)) return 'num';
  if (base === 'bool' || base === 'boolean' || base === 'bit') return 'bool';
  if (QH_RES_JSON_TEXT.test(base)) return 'text';
  return 'other';
}
// The JSON text of one cell. A real number or boolean (the API sends some as
// such) stays one, and null or undefined is null in every kind.
function qhResJsonCell(v, kind) {
  if (v === null || v === undefined) return 'null';
  if (typeof v === 'number') return Number.isFinite(v) ? String(v) : JSON.stringify(String(v));
  if (typeof v === 'boolean') return String(v);
  const s = String(v);
  if (kind === 'text') return JSON.stringify(s);
  if (s === '') return 'null';
  if (kind === 'num' && QH_RES_JSON_NUMBER.test(s)) return s;
  if (kind === 'bool') {
    const low = s.trim().toLowerCase();
    if (low === 't' || low === 'true' || low === '1') return 'true';
    if (low === 'f' || low === 'false' || low === '0') return 'false';
  }
  return JSON.stringify(s);
}
// `types` (optional) maps a column name to its SQL type (see qhResJsonKind).
function qhResCopyAs(kind, columns, rows, types) {
  const cols = (columns || []).map(String);
  const data = rows || [];
  const isNull = (v) => v === null || v === undefined;
  const kinds = cols.map((c) => qhResJsonKind(types ? types[c] : null));
  if (kind === 'csv') {
    const field = (v) => {
      if (isNull(v)) return '';
      const s = String(v);
      return /[",\r\n]|^\s|\s$/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s;
    };
    return [cols.map(field).join(',')].concat(data.map((r) => cols.map((_, i) => field(r[i])).join(','))).join('\n');
  }
  if (kind === 'tsv') {
    // A value with a tab, a line break or a quote is quoted, so that it pastes
    // into one cell. The IdP copy uses the same rule (copyFormats.tsvField).
    const field = (v) => {
      if (isNull(v)) return '';
      const s = String(v);
      return /[\t\r\n"]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s;
    };
    return [cols.map(field).join('\t')].concat(data.map((r) => cols.map((_, i) => field(r[i])).join('\t'))).join('\n');
  }
  if (kind === 'json') {
    // A name that repeats (two `id` columns of a join) gets _2, _3 ...
    const used = new Map();
    const keys = cols.map((c) => {
      const n = (used.get(c) || 0) + 1;
      used.set(c, n);
      return n === 1 ? c : c + '_' + n;
    });
    // Written by hand, in JSON.stringify's two-space layout, so that a number
    // keeps its own text.
    if (!data.length) return '[]';
    return '[\n' + data.map((r) => (keys.length
      ? '  {\n' + keys.map((k, i) => '    ' + JSON.stringify(k) + ': ' + qhResJsonCell(r[i], kinds[i])).join(',\n') + '\n  }'
      : '  {}')).join(',\n') + '\n]';
  }
  if (kind === 'xml') {
    const out = ['<?xml version="1.0" encoding="UTF-8"?>', '<rows>'];
    data.forEach((r) => {
      out.push('  <row>');
      cols.forEach((c, i) => {
        const v = r[i];
        out.push(isNull(v) || (v === '' && kinds[i] !== 'text')
          ? '    <field name="' + qhResEscXml(c) + '" null="true"/>'
          : '    <field name="' + qhResEscXml(c) + '">' + qhResEscXml(v) + '</field>');
      });
      out.push('  </row>');
    });
    out.push('</rows>');
    return out.join('\n');
  }
  if (kind === 'html') {
    const esc = (v) => String(v).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
    const out = ['<table>', '  <thead>', '    <tr>' + cols.map((c) => '<th>' + esc(c) + '</th>').join('') + '</tr>', '  </thead>', '  <tbody>'];
    data.forEach((r) => {
      out.push('    <tr>' + cols.map((_, i) => '<td>' + (isNull(r[i]) ? '' : esc(r[i])) + '</td>').join('') + '</tr>');
    });
    out.push('  </tbody>', '</table>');
    return out.join('\n');
  }
  return '';
}

// Column names for the clipboard. Names only: one line, comma-separated, for a
// SELECT list. With types: one `name type` per line, comma-separated, for a
// CREATE TABLE. A column with no known type gives its name only.
function qhResColumnNames(names, types, withTypes) {
  const ns = (names || []).map(String);
  if (!withTypes) return ns.join(', ');
  const t = types || {};
  return ns.map((n) => (t[n] ? n + ' ' + t[n] : n)).join(',\n');
}

// Returns indented JSON text for an object or array, or null.
function qhPrettyJson(text) {
  if (typeof text !== 'string') return null;
  const t = text.trim();
  if (!t.startsWith('{') && !t.startsWith('[')) return null;
  try {
    return JSON.stringify(JSON.parse(t), null, 2);
  } catch (err) {
    return null;
  }
}

// ---------- Data viewer (M11, J6) ----------
// The full-value window shows one cell as Text, JSON, XML, HTML, Hex or Image.
// The value is the text the grid holds: a masked column arrives masked from
// the server, and every view shows that masked text. Nothing here asks the
// server for more.

const QH_VIEW_HEX_MAX = 65536;          // bytes in a hex dump; the rest is cut

// The bytes behind a cell. A PostgreSQL bytea arrives as `\x89504e47...`, a
// SQL Server varbinary as `0x89504E47...`. Anything else is its UTF-8 text.
function qhCellBytes(value) {
  const t = String(value == null ? '' : value).trim();
  const m = /^(?:\\x|0x)([0-9a-fA-F]*)$/.exec(t);
  if (m && m[1].length % 2 === 0) {
    const h = m[1], out = new Uint8Array(h.length / 2);
    for (let i = 0; i < out.length; i++) out[i] = parseInt(h.substr(i * 2, 2), 16);
    return out;
  }
  return new TextEncoder().encode(String(value == null ? '' : value));
}

// `00000000  48 65 6c 6c 6f ...  |Hello...|`, 16 bytes a line.
function qhHexDump(bytes, max = QH_VIEW_HEX_MAX) {
  const n = Math.min(bytes.length, max), lines = [];
  for (let off = 0; off < n; off += 16) {
    const row = bytes.subarray(off, Math.min(off + 16, n));
    const hex = Array.from(row, b => b.toString(16).padStart(2, '0')).join(' ');
    const asc = Array.from(row, b => (b >= 32 && b < 127 ? String.fromCharCode(b) : '.')).join('');
    lines.push(off.toString(16).padStart(8, '0') + '  ' + hex.padEnd(47, ' ') + '  |' + asc + '|');
  }
  if (bytes.length > n) lines.push('... ' + (bytes.length - n).toLocaleString('en-GB') + ' more bytes not shown');
  return lines.join('\n');
}

function qhBase64(bytes) {
  let s = '';
  for (let i = 0; i < bytes.length; i += 0x8000) s += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
  return btoa(s);
}

// The image type from the first bytes. SVG is left out on purpose: it is
// markup that can carry script, and the other types cannot.
function qhImageType(b) {
  if (b.length >= 8 && b[0] === 0x89 && b[1] === 0x50 && b[2] === 0x4e && b[3] === 0x47) return 'png';
  if (b.length >= 3 && b[0] === 0xff && b[1] === 0xd8 && b[2] === 0xff) return 'jpeg';
  if (b.length >= 6 && b[0] === 0x47 && b[1] === 0x49 && b[2] === 0x46 && b[3] === 0x38) return 'gif';
  if (b.length >= 12 && b[0] === 0x52 && b[1] === 0x49 && b[2] === 0x46 && b[3] === 0x46
      && b[8] === 0x57 && b[9] === 0x45 && b[10] === 0x42 && b[11] === 0x50) return 'webp';
  if (b.length >= 2 && b[0] === 0x42 && b[1] === 0x4d) return 'bmp';
  return null;
}

// A `data:` URL for an image cell, or null. Accepts a data URL already, hex
// (bytea or varbinary) and plain base64. Never a remote URL: the viewer must
// not make a request that the query did not.
function qhImageDataUrl(value) {
  const t = String(value == null ? '' : value).trim();
  if (!t) return null;
  const d = /^data:image\/(png|jpeg|gif|webp|bmp);base64,([A-Za-z0-9+/=\s]+)$/.exec(t);
  if (d) return 'data:image/' + d[1] + ';base64,' + d[2].replace(/\s+/g, '');
  let bytes = null;
  if (/^(?:\\x|0x)[0-9a-fA-F]+$/.test(t)) bytes = qhCellBytes(t);
  else if (t.length >= 16 && /^[A-Za-z0-9+/\s]+={0,2}$/.test(t)) {
    try {
      const bin = atob(t.replace(/\s+/g, ''));
      bytes = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    } catch (e) { bytes = null; }
  }
  const type = bytes && qhImageType(bytes);
  return type ? 'data:image/' + type + ';base64,' + qhBase64(bytes) : null;
}

// Indented XML, or null when the text does not parse as XML.
function qhPrettyXml(text) {
  const t = String(text == null ? '' : text).trim();
  if (!t.startsWith('<') || typeof DOMParser === 'undefined') return null;
  let doc;
  try { doc = new DOMParser().parseFromString(t, 'application/xml'); } catch (e) { return null; }
  if (!doc || !doc.documentElement || doc.getElementsByTagName('parsererror').length) return null;
  const esc = (v) => String(v).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  const out = [];
  const walk = (node, depth) => {
    const pad = '  '.repeat(depth);
    if (node.nodeType === 3) { const v = node.nodeValue.trim(); if (v) out.push(pad + esc(v)); return; }
    if (node.nodeType === 4) { out.push(pad + '<![CDATA[' + node.nodeValue + ']]>'); return; }
    if (node.nodeType === 8) { out.push(pad + '<!--' + node.nodeValue + '-->'); return; }
    if (node.nodeType === 7) { out.push(pad + '<?' + node.target + ' ' + node.data + '?>'); return; }
    if (node.nodeType !== 1) return;
    const attrs = Array.from(node.attributes, a => ' ' + a.name + '="' + esc(a.value).replace(/"/g, '&quot;') + '"').join('');
    const kids = Array.from(node.childNodes).filter(k => !(k.nodeType === 3 && !k.nodeValue.trim()));
    if (!kids.length) { out.push(pad + '<' + node.nodeName + attrs + '/>'); return; }
    if (kids.length === 1 && kids[0].nodeType === 3) {
      out.push(pad + '<' + node.nodeName + attrs + '>' + esc(kids[0].nodeValue.trim()) + '</' + node.nodeName + '>');
      return;
    }
    out.push(pad + '<' + node.nodeName + attrs + '>');
    kids.forEach(k => walk(k, depth + 1));
    out.push(pad + '</' + node.nodeName + '>');
  };
  Array.from(doc.childNodes).forEach(n => walk(n, 0));
  return out.join('\n');
}

// The document an HTML view renders. The frame has the `sandbox` attribute
// with no permission (no script, no form, no same-origin), and this policy
// blocks every network load, so a cell cannot call out or run code.
function qhHtmlSrcdoc(text) {
  return '<!doctype html><meta charset="utf-8">'
    + '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'; img-src data:">'
    + String(text == null ? '' : text);
}

// The views one value offers, in button order, and the one it opens in.
function qhViewModes(value) {
  const t = String(value == null ? '' : value).trim();
  const modes = ['text'];
  if (qhPrettyJson(t) != null) modes.push('json');
  if (t.startsWith('<') && qhPrettyXml(t) != null) modes.push('xml');
  if (t.startsWith('<') && t.indexOf('>') > 0) modes.push('html');
  modes.push('hex');
  const image = qhImageDataUrl(t) != null;
  if (image) modes.push('image');
  const initial = image ? 'image' : modes.indexOf('json') >= 0 ? 'json' : 'text';
  return { modes, initial };
}

// Where the full-value window goes. It opens at the asked point and moves up
// or left until the whole box is on the screen, `pad` pixels from each edge. A
// box larger than the screen keeps its top-left corner on the screen.
function qhPeekPlace(top, left, width, height, vw, vh, pad = 8) {
  const fit = (at, size, room) => Math.max(pad, Math.min(at, room - size - pad));
  return { top: fit(top, height, vh), left: fit(left, width, vw) };
}

const QH_VIEW_LABELS = { text: 'Text', json: 'JSON', xml: 'XML', html: 'HTML', hex: 'Hex', image: 'Image' };

function qhUseResultView(result) {
  const isTable = !!result && result.kind === 'table';
  const rowsIn = isTable && Array.isArray(result.rows) ? result.rows : [];
  const baseTotal = isTable && Number.isFinite(result.total) ? result.total : rowsIn.length;
  // Off when the stored result itself was cut by the server cap: sorting part
  // of a result would mislead. A page smaller than the stored result is fine,
  // because the hook below pages in the rest. An older server sends no
  // `capped`: then `truncated` with no rows left to fetch means a cap.
  const serverCapped = isTable && (result.capped != null
    ? !!result.capped
    : !!result.truncated && baseTotal <= rowsIn.length);
  const enabled = isTable && !serverCapped && baseTotal <= QH_RES_MAX_ROWS;

  // Sort and filter belong to one result object. A new object starts fresh.
  const [st, setSt] = React.useState({ res: result, sort: null, filter: '' });
  const cur = st.res === result ? st : { res: result, sort: null, filter: '' };
  const [failed, setFailed] = React.useState(null);
  const [, setTick] = React.useState(0);
  // The three switches of the filter box (qhResMatcher). They stay when a new
  // result arrives: they are how this person likes to search.
  const [opts, setOptsState] = React.useState({ caseSensitive: false, word: false, regex: false });
  const cache = React.useRef({ res: null, rows: null });

  const sort = cur.sort;
  const filter = cur.filter;
  const need = enabled && (sort !== null || filter.trim() !== '');
  const complete = enabled && rowsIn.length >= baseTotal;
  const cached = cache.current.res === result ? cache.current.rows : null;
  const allRows = need ? (complete ? rowsIn : cached) : null;
  const error = failed && failed.res === result ? failed.msg : null;

  React.useEffect(() => {
    if (!need || complete) return undefined;
    if (cache.current.res === result && cache.current.rows) return undefined;
    let cancelled = false;
    (async () => {
      try {
        let loaded = rowsIn.slice();
        while (loaded.length < baseTotal) {
          if (typeof result.fetchPage !== 'function') break;
          const chunk = await result.fetchPage(loaded.length, QH_RES_CHUNK);
          if (cancelled) return;
          if (!Array.isArray(chunk) || chunk.length === 0) break;
          loaded = loaded.concat(chunk);
        }
        if (cancelled) return;
        cache.current = { res: result, rows: loaded };
        setTick((n) => n + 1);
      } catch (err) {
        if (cancelled) return;
        setFailed({ res: result, msg: 'Could not load every row.' });
      }
    })();
    return () => { cancelled = true; };
  }, [result, need, complete]);

  const derived = React.useMemo(() => {
    if (!allRows) return null;
    return qhResSortRows(qhResFilterRows(allRows, result.cols, filter, opts), sort);
  }, [allRows, result, filter, sort, opts]);

  // The marks and the match list of the grid read this matcher. With every
  // switch off it finds the same text as the filter, in any case.
  const find = React.useMemo(() => {
    if (!isTable || !filter.trim()) return null;
    const sp = qhResFilterSplit(filter, result.cols);
    if (!sp.text) return null;
    const m = qhResMatcher(sp.text, opts);
    if (!m) return null;
    if (m.error) return { error: m.error, column: sp.column, matcher: null };
    return { error: null, column: sp.column, matcher: m };
  }, [isTable, filter, result, opts]);
  const toggleOpt = React.useCallback((key) => {
    setOptsState((o) => ({ ...o, [key]: !o[key] }));
  }, []);

  const view = React.useMemo(() => {
    if (!derived) return result;
    return {
      ...result,
      rows: derived,
      total: derived.length,
      truncated: false,
      slice: (o, c) => derived.slice(o, o + c),
      fetchPage: undefined,
    };
  }, [derived, result]);

  const setSort = React.useCallback((next) => {
    if (!isTable) return;
    setSt((prev) => ({ ...(prev.res === result ? prev : { res: result, sort: null, filter: '' }), sort: next }));
  }, [result, isTable]);
  const setFilter = React.useCallback((text) => {
    if (!isTable) return;
    setSt((prev) => ({ ...(prev.res === result ? prev : { res: result, sort: null, filter: '' }), filter: String(text) }));
  }, [result, isTable]);
  const toggleSort = React.useCallback((col) => {
    if (!isTable) return;
    setSt((prev) => {
      const base = prev.res === result ? prev : { res: result, sort: null, filter: '' };
      const s = base.sort;
      let next;
      if (!s || s.col !== col) next = { col, dir: 'asc' };
      else if (s.dir === 'asc') next = { col, dir: 'desc' };
      else next = null;
      return { ...base, sort: next };
    });
  }, [result, isTable]);

  if (!isTable) {
    return {
      view: result, enabled: false, reason: null, sort: null, setSort, toggleSort,
      filter: '', setFilter, loading: false, error: null, shown: 0, total: 0,
      opts, toggleOpt, find: null,
    };
  }
  return {
    view,
    enabled,
    reason: enabled ? null : QH_RES_DISABLED_REASON,
    sort,
    setSort,
    toggleSort,
    filter,
    setFilter,
    loading: need && !derived && !error,
    error,
    shown: derived ? derived.length : baseTotal,
    total: baseTotal,
    opts,
    toggleOpt,
    find: enabled ? find : null,
  };
}

// Is this cell SQL NULL? The grid shows a NULL cell as a styled `NULL`, so the
// reader can tell it from an empty string (2026-11-18, as in the IdP). A null
// or undefined value is NULL. Web results come from the stored CSV, where a
// NULL is '' — so '' is NULL only in a typed column that is not text (the same
// rule as Copy as JSON, qhResJsonCell). In a text column, or with no type,
// '' stays an empty cell: the CSV cannot tell the two apart there.
function qhResIsNull(v, type) {
  if (v === null || v === undefined) return true;
  return v === '' && !!type && qhResJsonKind(type) !== 'text';
}

// The warning when the server capped a result, or '' when there is nothing
// to say. The server's `truncated` also turns on when a complete result is
// only longer than the first page it sends, and the grid then pages the rest
// from /rows. So the warning shows only when the grid has no more pages to
// fetch (`total` <= the rows sent), or when the server sends `capped`.
function qhResCapNote(result) {
  if (!result || result.kind !== 'table') return '';
  const sent = Array.isArray(result.rows) ? result.rows.length : 0;
  const total = Number.isFinite(result.total) ? result.total : sent;
  const capped = result.capped != null ? !!result.capped
    : (!!result.truncated && total <= sent);
  if (!capped) return '';
  return 'The server capped this result at ' + total.toLocaleString() + ' rows. There can be more rows than shown.';
}

// Group the rows of a page (2026-11-20, P2.11). The panel counts the rows that
// the grid already holds. It never runs a new query. `rows` are objects keyed
// by column name (or arrays in column order). `groupCols` are 1 to 3 column
// names in pick order. `numCol` is an optional column for sum, min and max.
// `types` is optional: a column's SQL type, for the NULL rule of qhResIsNull.
// A value groups as the text on screen, so a masked value groups as its masked
// text. NULL groups as "(null)". The groups sort by count, largest first, and
// the list stops at 200. `distinct` is the number of groups before that cap.
const QH_GROUP_MAX = 200;
const QH_GROUP_NULL = '(null)';
function qhGroupRows(columns, rows, groupCols, numCol, types) {
  const cols = Array.isArray(columns) ? columns.map(String) : [];
  const src = Array.isArray(rows) ? rows : [];
  const ty = types || {};
  const seen = new Set();
  const pick = (Array.isArray(groupCols) ? groupCols : [])
    .map(String).filter(c => cols.indexOf(c) >= 0 && !seen.has(c) && seen.add(c)).slice(0, 3);
  if (!pick.length) return { groups: [], total: src.length, distinct: 0 };
  const cell = (row, c) => {
    if (!row) return null;
    return Array.isArray(row) ? row[cols.indexOf(c)] : row[c];
  };
  const text = (v, c) => (qhResIsNull(v, ty[c]) ? QH_GROUP_NULL : String(v));
  const num = numCol != null && cols.indexOf(String(numCol)) >= 0 ? String(numCol) : null;
  const map = new Map();
  src.forEach((row, i) => {
    const key = pick.map(c => text(cell(row, c), c));
    // The id keeps a real NULL (JSON null) apart from the text '(null)'.
    const nulls = pick.map(c => qhResIsNull(cell(row, c), ty[c]));
    const id = JSON.stringify(pick.map((c, j) => (nulls[j] ? null : String(cell(row, c)))));
    let g = map.get(id);
    if (!g) {
      g = { key, nulls, count: 0, first: i, n: 0, sum: 0, min: null, max: null,
        allInt: true, bigSum: BigInt(0), bigMin: null, bigMax: null };
      map.set(id, g);
    }
    g.count += 1;
    if (num) {
      const v = cell(row, num);
      if (!qhResIsEmpty(v) && qhResIsNumeric(v)) {
        const t = String(v).trim();
        const x = Number(t);
        g.n += 1;
        g.sum += x;
        if (g.min === null || x < g.min) g.min = x;
        if (g.max === null || x > g.max) g.max = x;
        // Integers stay exact as BigInt (int8 past 2^53).
        if (g.allInt && QH_RES_INT_RE.test(t)) {
          const b = BigInt(t);
          g.bigSum += b;
          if (g.bigMin === null || b < g.bigMin) g.bigMin = b;
          if (g.bigMax === null || b > g.bigMax) g.bigMax = b;
        } else {
          g.allInt = false;
        }
      }
    }
  });
  const exact = (g, f, b) => (g.n && g.allInt ? qhResExactInt(b) : f);
  const all = [...map.values()].sort((a, b) => (b.count - a.count) || (a.first - b.first));
  const groups = all.slice(0, QH_GROUP_MAX).map(g => (num
    ? { key: g.key, nulls: g.nulls, count: g.count, sum: g.n ? exact(g, g.sum, g.bigSum) : null,
      min: exact(g, g.min, g.bigMin), max: exact(g, g.max, g.bigMax) }
    : { key: g.key, nulls: g.nulls, count: g.count }));
  return { groups, total: src.length, distinct: all.length };
}

// The Plan preview and its risk hints belong to the target, the database and
// the default schema they were made for. After a change of any of the three
// they are not shown: the tab shows "Press Explain" again.
function qhPlanScope(connId, dbId, schema) {
  return JSON.stringify([connId || null, dbId || null, schema || null]);
}
function qhPlanForScope(plan, planScope, scopeNow) {
  return plan && planScope === scopeNow ? plan : null;
}

// Related rows through a foreign key (2026-11-20, P2.9). One SELECT on `table`
// where `col` equals `value`. The SQL only goes into a new editor tab. Nothing
// runs until the person runs it. `limit` adds LIMIT n, or TOP n on SQL Server.
// A value is a bare number only when it is a JavaScript number or `type` is a
// numeric SQL type. Any other value is a quoted string with each ' doubled
// (N'..' on SQL Server). A quoted number still compares with a numeric column,
// and a bare number fails against a text column, so a quote is the safe guess.
function qhRelatedLiteral(value, engine, type) {
  const s = String(value);
  if (typeof value === 'number' && Number.isFinite(value)) return s;
  if (type && qhResJsonKind(type) === 'num' && QH_RES_NUM_RE.test(s.trim())) return s.trim();
  return (engine === 'mssql' ? 'N' : '') + "'" + s.replace(/'/g, "''") + "'";
}
function qhRelatedIdent(name, engine) {
  if (typeof qhQuoteIdentFor === 'function') return qhQuoteIdentFor(name, engine);
  return '"' + String(name).replace(/"/g, '""') + '"';
}
function qhRelatedSql(opts) {
  const o = opts || {};
  const engine = o.engine || 'postgres';
  if (!o.table || !o.col || o.value === null || o.value === undefined) return '';
  const table = String(o.table).split('.').filter(Boolean).map(p => qhRelatedIdent(p, engine)).join('.');
  const where = qhRelatedIdent(o.col, engine) + ' = ' + qhRelatedLiteral(o.value, engine, o.type);
  const n = Number(o.limit);
  const lim = Number.isInteger(n) && n > 0 ? n : 0;
  if (engine === 'mssql') {
    return 'SELECT ' + (lim ? 'TOP ' + lim + ' ' : '') + '* FROM ' + table + ' WHERE ' + where + ';';
  }
  return 'SELECT * FROM ' + table + ' WHERE ' + where + (lim ? ' LIMIT ' + lim : '') + ';';
}

// The catalog rows of the one table in the FROM of `sql`, read the same way as
// qhResultScriptPk. Gives { parts, meta } or null.
function qhResultRelMeta(sql, schema) {
  if (typeof qhResultScriptRelation !== 'function') return null;
  const parts = qhResultScriptRelation(sql);
  const sch = schema || {};
  if (!parts || !parts.length) return null;
  const pick = (map, key) => {
    if (!map || !key) return null;
    if (map[key]) return map[key];
    const lc = key.toLowerCase();
    const k = Object.keys(map).find(x => x.toLowerCase() === lc);
    return k ? map[k] : null;
  };
  let meta = null;
  if (parts.length >= 2) meta = pick(sch.tableMetaQ, parts.slice(-2).join('.'));
  else if (!(sch.qualify && sch.qualify[parts[0]] === null)) meta = pick(sch.tableMeta, parts[0]);
  return meta ? { parts, meta } : null;
}
// The result columns that are the table's own columns as they are (`*`, `id`,
// `t.id`). It asks qhResultScriptPk with every column marked as a key.
function qhResultPlainCols(sql, parts, meta) {
  if (typeof qhResultScriptPk !== 'function') return new Set();
  const m = meta.map(c => ({ name: String(c.name), pk: true }));
  const fake = parts.length >= 2
    ? { tableMetaQ: { [parts.slice(-2).join('.')]: m } }
    : { tableMeta: { [parts[0]]: m }, qualify: {} };
  return new Set(qhResultScriptPk(sql, fake).map(n => n.toLowerCase()));
}
// A catalog `fk` value is 'table.col' or 'schema.table.col'.
function qhRelatedFkTarget(fk) {
  const p = String(fk || '').split('.');
  if (p.length < 2 || !p[p.length - 1] || !p[p.length - 2]) return null;
  return { schema: p.length >= 3 ? p[p.length - 3] : null, table: p[p.length - 2], col: p[p.length - 1] };
}
// The foreign keys of the result's table: [{ col, refTable, refCol }]. A
// column counts only when the result returns it as it is. The referenced table
// keeps the schema of the foreign key. A foreign key without a schema gets one
// only when the catalog knows one place for the name. Else it is left out: a
// bare name would open the table that the search_path finds, maybe another one.
function qhResultFks(sql, schema) {
  const r = qhResultRelMeta(sql, schema);
  if (!r) return [];
  const plain = qhResultPlainCols(sql, r.parts, r.meta);
  const qualify = (schema && schema.qualify) || {};
  const out = [];
  r.meta.forEach((c) => {
    const t = c && c.fk ? qhRelatedFkTarget(c.fk) : null;
    if (!t || !plain.has(String(c.name).toLowerCase())) return;
    const refTable = t.schema ? t.schema + '.' + t.table
      : (typeof qualify[t.table] === 'string' ? qualify[t.table] : null);
    if (!refTable) return;
    out.push({ col: String(c.name), refTable, refCol: t.col });
  });
  return out;
}
// The tables whose foreign keys point at the result's table:
// [{ table, col, refCol }]. `refCol` is the column of the result's table. It
// counts only when the result returns it as it is. At most 20, by table name.
function qhResultRefs(sql, schema) {
  const sch = schema || {};
  const r = qhResultRelMeta(sql, sch);
  if (!r) return [];
  const plain = qhResultPlainCols(sql, r.parts, r.meta);
  const name = r.parts[r.parts.length - 1].toLowerCase();
  const info = sch.tableInfo && sch.tableInfo[r.parts[r.parts.length - 1]];
  const own = r.parts.length >= 2 ? r.parts[r.parts.length - 2] : (info && info.schema) || null;
  const qmap = sch.tableMetaQ && Object.keys(sch.tableMetaQ).length ? sch.tableMetaQ : (sch.tableMeta || {});
  // The catalog has exactly one table of this name (the qualify value is a string).
  const qk = Object.keys(sch.qualify || {}).find(x => x.toLowerCase() === name);
  const uniqueName = qk !== undefined && typeof sch.qualify[qk] === 'string';
  const out = [];
  const seen = new Set();
  Object.keys(qmap).sort().forEach((k) => {
    (qmap[k] || []).forEach((c) => {
      const t = c && c.fk ? qhRelatedFkTarget(c.fk) : null;
      if (!t || t.table.toLowerCase() !== name) return;
      // The schema must match exactly. A foreign key without a schema counts
      // only when the catalog has one table of this name.
      if (t.schema && (!own || t.schema.toLowerCase() !== String(own).toLowerCase())) return;
      if (!t.schema && !uniqueName) return;
      if (!plain.has(t.col.toLowerCase())) return;
      const id = k + '|' + c.name + '|' + t.col;
      if (seen.has(id)) return;
      seen.add(id);
      out.push({ table: k, col: String(c.name), refCol: t.col });
    });
  });
  return out.slice(0, 20);
}

// The first `cap` rows of a result, in the order the grid shows them: the
// inline rows, then the pages after them from the server. A sorted or filtered
// view already holds all of its rows. The prototype mock has only `slice`.
async function qhResRowsUpTo(result, cap) {
  if (!result || result.kind !== 'table') return [];
  const want = Math.min(Number.isFinite(result.total) ? result.total : 0, cap);
  if (!Array.isArray(result.rows)) return typeof result.slice === 'function' ? result.slice(0, want) : [];
  let rows = result.rows.slice(0, want);
  while (rows.length < want && typeof result.fetchPage === 'function') {
    const chunk = await result.fetchPage(rows.length, Math.min(QH_RES_CHUNK, want - rows.length));
    if (!Array.isArray(chunk) || chunk.length === 0) break;
    rows = rows.concat(chunk);
  }
  return rows.slice(0, want);
}

// Colour rules of the result grid (2026-12-10). The stored shape and the
// palette are in qh-data.jsx (qhCrNormalize, QH_CR_COLORS). This part is pure:
// compile the rules once per render, then paint each row of the page. Only the
// screen changes. Copy and export never read a colour.
//
// A compiled rule has `ok` false when it cannot match: a regular expression
// that does not compile (`error` says why) or an operator that needs a value
// and has none. The grid ignores such a rule. The panel shows the error.
const QH_CR_NEEDS_VALUE = new Set(['gt', 'ge', 'lt', 'le', 'contains', 'starts', 'regex']);
function qhCrCompile(rules) {
  return qhCrNormalize(rules).map((r, i) => {
    const c = { ...r, i, ok: true, error: '' };
    if (QH_CR_NEEDS_VALUE.has(r.op) && r.value === '') { c.ok = false; return c; }
    if (r.op === 'regex') {
      try { c.re = new RegExp(r.value); } catch (e) {
        c.ok = false;
        c.error = 'This regular expression is not valid. The rule is off.';
      }
    }
    if (r.op === 'contains' || r.op === 'starts') c.low = r.value.toLowerCase();
    return c;
  });
}

// A number compare when both sides are numbers, else a text compare. Two
// integers compare as BigInt, so ids past 2^53 keep their order.
function qhCrCompare(a, b) {
  const sa = a.trim(), sb = b.trim();
  if (QH_RES_NUM_RE.test(sa) && QH_RES_NUM_RE.test(sb)) {
    if (QH_RES_INT_RE.test(sa) && QH_RES_INT_RE.test(sb)) {
      const x = BigInt(sa), y = BigInt(sb);
      return x < y ? -1 : x > y ? 1 : 0;
    }
    const x = Number(sa), y = Number(sb);
    return x < y ? -1 : x > y ? 1 : 0;
  }
  return a < b ? -1 : a > b ? 1 : 0;
}

// One rule against one cell. A masked cell has no value for a rule: nothing
// matches it, not even "is null" or "is not null". Otherwise a SQL NULL matches
// only "is null" and "is not null". "contains" and "starts with" ignore case.
function qhCrTest(r, v, isNull, masked) {
  if (!r || !r.ok || masked) return false;
  if (r.op === 'null') return !!isNull;
  if (r.op === 'notnull') return !isNull;
  if (isNull) return false;
  const s = v == null ? '' : String(v);
  switch (r.op) {
    case 'eq': return qhCrCompare(s, r.value) === 0;
    case 'ne': return qhCrCompare(s, r.value) !== 0;
    case 'gt': return qhCrCompare(s, r.value) > 0;
    case 'ge': return qhCrCompare(s, r.value) >= 0;
    case 'lt': return qhCrCompare(s, r.value) < 0;
    case 'le': return qhCrCompare(s, r.value) <= 0;
    case 'contains': return s.toLowerCase().includes(r.low);
    case 'starts': return s.toLowerCase().startsWith(r.low);
    case 'regex': return r.re.test(s);
    default: return false;
  }
}

// The colours of one row: { row, cells }. `row` is the colour key of the first
// row rule that matches, or null. `cells` maps a column to the colour key of
// the first cell rule that matches it, or is null. A cell colour shows over
// the row colour. A rule with no column ('') checks every column. A rule for a
// column that the result does not have never matches. `info(col)` gives
// { isNull, masked } for the cell.
function qhCrPaint(compiled, cols, row, info) {
  const out = { row: null, cells: null };
  if (!compiled || !compiled.length || !row) return out;
  const has = new Set(cols);
  const memo = {};
  const hit = (r, c) => {
    if (!has.has(c)) return false;
    const x = memo[c] || (memo[c] = info(c) || {});
    return qhCrTest(r, row[c], x.isNull, x.masked);
  };
  for (const r of compiled) {
    if (r.scope !== 'row' || !r.ok) continue;
    if (r.col ? hit(r, r.col) : cols.some(c => hit(r, c))) { out.row = r.color; break; }
  }
  for (const c of cols) {
    for (const r of compiled) {
      if (r.scope !== 'cell' || !r.ok || (r.col && r.col !== c)) continue;
      if (hit(r, c)) { (out.cells || (out.cells = {}))[c] = r.color; break; }
    }
  }
  return out;
}

// The CSS value of a colour key, or '' for an unknown key.
function qhCrColorVar(key) {
  const c = QH_CR_COLORS.find(x => x[0] === key);
  return c ? c[2] : '';
}

Object.assign(window, { qhCrCompile, qhCrCompare, qhCrTest, qhCrPaint, qhCrColorVar,
  qhResRowsUpTo,QH_GROUP_MAX, QH_GROUP_NULL, qhGroupRows, qhPlanScope, qhPlanForScope, qhResExactInt, qhRelatedLiteral, qhRelatedIdent, qhRelatedSql, qhRelatedFkTarget,
  qhResultRelMeta, qhResultPlainCols, qhResultFks, qhResultRefs, qhResIsNull, qhResCapNote, qhResJsonKind, qhResJsonCell,
  QH_RES_MAX_ROWS, qhResCompareCells, qhResSortRows, qhResFilterRows,
  qhResAggregate, qhPrettyJson, qhUseResultView,
  QH_VIEW_HEX_MAX, qhCellBytes, qhHexDump, qhImageDataUrl, qhPrettyXml, qhHtmlSrcdoc, qhViewModes, QH_VIEW_LABELS, qhPeekPlace,
  qhResMatcher, qhResFilterSplit, qhResOptsOn, QH_RES_COPY_KINDS, qhResCopyAs, qhResColumnNames,
});
