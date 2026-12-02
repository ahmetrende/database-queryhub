// QueryHub standard table (2026-12-02): column filters and sort for every list
// table, from one implementation. docs/DESIGN.md "The standard table" holds the
// rules. The operator asked for it on the audit log first and then for every
// list table, so the behaviour must be the same on every screen.
//
// A column describes itself:
//   key       unique id in the table
//   label     header text ('' for an actions or checkbox column)
//   filter    'text'    a text box: the cell contains the typed text
//             'values'  a text box and a list of the values of the column
//             null      no filter (an actions column, or a column whose
//                       filter lives elsewhere on the screen)
//   sort      'text' | 'number' | 'date' | null
//   value(r)  what the sort reads. Defaults to text(r).
//   text(r)   what the filter reads: a string, or an array of strings for a
//             cell with several values (teams, flags). Defaults to value(r).
//   options   [{ value, label, n }] for a table whose rows live on the server
//   thClass   an extra class for the header cell and the filter cell
//   head      a node that replaces the header label (a select-all box)
//
// Matching ignores case and accents (`qhFoldText`). A row passes a column when
// one of its cell values contains the typed text and, when values are picked,
// is one of them. A text sort is A to Z first. A number or date sort is the
// largest or newest first. The third click restores the order of the screen.
const { useState: useQt, useEffect: useQtEf, useRef: useQtRef } = React;

const QtIcon = {
  up: () => <svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M12 19V5M5 12l7-7 7 7" /></svg>,
  down: () => <svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M12 5v14M19 12l-7 7-7-7" /></svg>,
  both: () => <svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M8 9l4-4 4 4M16 15l-4 4-4-4" /></svg>,
  chev: () => <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M6 9l6 6 6-6" /></svg>,
};

const QH_TABLE_COLLATOR = new Intl.Collator('en', { sensitivity: 'base', numeric: true });

// The cell values the filter reads, as strings. Empty values are left out.
function qhTableTexts(col, row) {
  const f = col.text || col.value;
  if (!f) return [];
  const v = f(row);
  const list = Array.isArray(v) ? v : [v];
  return list.filter(x => x !== null && x !== undefined && x !== '').map(x => String(x));
}

function qhTableFilterOn(f) {
  return !!f && (!!String(f.text || '').trim() || (Array.isArray(f.picked) && f.picked.length > 0));
}

function qhTableMatch(col, row, f) {
  if (!qhTableFilterOn(f)) return true;
  const term = qhFoldText(String(f.text || '').trim());
  const picked = f.picked || [];
  return qhTableTexts(col, row).some(v =>
    (!term || qhFoldText(v).indexOf(term) >= 0) && (!picked.length || picked.indexOf(v) >= 0));
}

// The sort key of one cell. Null for an empty cell: empty cells go last in
// both directions, so a sort never opens on a page of blanks.
function qhTableKey(col, row) {
  const f = col.value || col.text;
  let v = f ? f(row) : null;
  if (Array.isArray(v)) v = v.length ? v.join(', ') : null;
  if (v === null || v === undefined || v === '') return null;
  if (col.sort === 'number') { const n = Number(v); return Number.isFinite(n) ? n : null; }
  if (col.sort === 'date') { const ms = v instanceof Date ? v.getTime() : Date.parse(v); return Number.isFinite(ms) ? ms : null; }
  return String(v);
}

function qhTableFirstDir(col) { return col.sort === 'text' ? 'asc' : 'desc'; }

// Filter, then sort. A stable sort: rows with equal keys keep the order of the
// screen. No sort keeps the order of the screen.
function qhTableApply(rows, cols, state) {
  const list = Array.isArray(rows) ? rows : [];
  const fs = (state && state.filters) || {};
  const on = cols.filter(c => qhTableFilterOn(fs[c.key]));
  let out = on.length ? list.filter(r => on.every(c => qhTableMatch(c, r, fs[c.key]))) : list.slice();
  const s = state && state.sort;
  const col = s && cols.find(c => c.key === s.key && c.sort);
  if (col) {
    const dir = s.dir === 'desc' ? -1 : 1;
    const keyed = out.map((r, i) => ({ r, i, k: qhTableKey(col, r) }));
    keyed.sort((a, b) => {
      if (a.k === null || b.k === null) return a.k === b.k ? a.i - b.i : (a.k === null ? 1 : -1);
      const c = col.sort === 'text' ? QH_TABLE_COLLATOR.compare(a.k, b.k) : (a.k < b.k ? -1 : a.k > b.k ? 1 : 0);
      return c * dir || a.i - b.i;
    });
    out = keyed.map(x => x.r);
  }
  return out;
}

// The values of one column, with the number of rows that hold each. The counts
// follow the OTHER column filters, so a value list never offers a value that
// gives no rows. A picked value stays in the list with its count.
function qhTableOptions(rows, cols, state, key) {
  const col = cols.find(c => c.key === key);
  if (!col) return [];
  if (col.options) return col.options;
  const fs = (state && state.filters) || {};
  const others = cols.filter(c => c.key !== key && qhTableFilterOn(fs[c.key]));
  const counts = new Map();
  (rows || []).forEach(r => {
    if (!others.every(c => qhTableMatch(c, r, fs[c.key]))) return;
    new Set(qhTableTexts(col, r)).forEach(v => counts.set(v, (counts.get(v) || 0) + 1));
  });
  ((fs[key] && fs[key].picked) || []).forEach(v => { if (!counts.has(v)) counts.set(v, 0); });
  return [...counts].map(([value, n]) => ({ value, label: value, n }))
    .sort((a, b) => QH_TABLE_COLLATOR.compare(a.label, b.label));
}

// The next sort after a click on a header.
function qhTableNextSort(cur, col, def) {
  if (!col || !col.sort) return cur;
  const first = qhTableFirstDir(col);
  if (!cur || cur.key !== col.key) return { key: col.key, dir: first };
  if (def && def.key === col.key) return { key: col.key, dir: cur.dir === 'asc' ? 'desc' : 'asc' };
  if (cur.dir === first) return { key: col.key, dir: first === 'asc' ? 'desc' : 'asc' };
  return def || null;
}

// The table state. `server: true` leaves the rows as they are: the screen sends
// `sort` and `filters` to its API instead (the audit log).
function useQhTable(cols, opts) {
  const o = opts || {};
  const def = o.defaultSort || null;
  const [sort, setSort] = useQt(def);
  const [filters, setFilters] = useQt({});
  const patch = (key, p) => setFilters(fs => ({ ...fs, [key]: { text: '', picked: [], ...(fs[key] || {}), ...p } }));
  const state = { sort, filters };
  return {
    cols, sort, filters, server: !!o.server, defaultSort: def,
    active: cols.some(c => qhTableFilterOn(filters[c.key])),
    setSort,
    toggleSort: (key) => setSort(s => qhTableNextSort(s, cols.find(c => c.key === key), def)),
    setText: (key, text) => patch(key, { text }),
    setPicked: (key, picked) => patch(key, { picked }),
    clear: () => setFilters({}),
    apply: (rows) => (o.server ? (rows || []) : qhTableApply(rows, cols, state)),
    options: (rows, key) => qhTableOptions(rows, cols, o.server ? { filters: {} } : state, key),
  };
}

function qhTableAriaSort(t, c) {
  if (!c.sort) return undefined;
  if (!t.sort || t.sort.key !== c.key) return 'none';
  return t.sort.dir === 'asc' ? 'ascending' : 'descending';
}

function QhThLabel({ t, c }) {
  if (c.head) return c.head;
  if (!c.sort) return c.label || null;
  const on = !!t.sort && t.sort.key === c.key;
  const dir = on ? t.sort.dir : null;
  const say = on ? c.label + ', sorted ' + (dir === 'asc' ? 'ascending' : 'descending') : c.label;
  return (
    <button type="button" className={'qh-st-sort' + (on ? ' is-sorted' : '')} onClick={() => t.toggleSort(c.key)}
            aria-label={say} title={'Sort by ' + c.label}>
      <span>{c.label}</span>
      {on ? (dir === 'asc' ? <QtIcon.up /> : <QtIcon.down />) : <span className="qh-st-idle"><QtIcon.both /></span>}
    </button>
  );
}

function QhTextFilter({ t, c, f }) {
  return (
    <input type="text" className="qh-st-in" value={f.text || ''} placeholder="Filter" aria-label={'Filter ' + c.label}
           onChange={e => t.setText(c.key, e.target.value)}
           onKeyDown={e => { if (e.key === 'Escape' && f.text) { e.stopPropagation(); t.setText(c.key, ''); } }} />
  );
}

// A text box and a list of values. The text narrows the rows and the list. A
// picked value keeps only the rows that hold it. The list is a portal on
// <body>, so a clipped or scrolled table never cuts it (docs/DESIGN.md §4).
function QhValueFilter({ t, c, f, rows }) {
  const [pos, setPos] = useQt(null);
  const boxRef = useQtRef(null), popRef = useQtRef(null);
  const picked = f.picked || [];
  const place = () => {
    const r = boxRef.current.getBoundingClientRect();
    const below = window.innerHeight - r.bottom;
    const up = below < 240 && r.top > below;
    setPos({ top: up ? r.top - 4 : r.bottom + 4, left: Math.max(8, Math.min(r.left, window.innerWidth - 248)), width: Math.max(r.width, 220), up });
  };
  useQtEf(() => {
    if (!pos) return undefined;
    const inside = (e) => (boxRef.current && boxRef.current.contains(e.target)) || (popRef.current && popRef.current.contains(e.target));
    const off = (e) => { if (!inside(e)) setPos(null); };
    const esc = (e) => { if (e.key === 'Escape') { e.stopPropagation(); setPos(null); } };
    const shut = (e) => { if (!(popRef.current && popRef.current.contains(e.target))) setPos(null); };
    const shutAll = () => setPos(null);
    document.addEventListener('mousedown', off); document.addEventListener('keydown', esc, true);
    window.addEventListener('scroll', shut, true); window.addEventListener('resize', shutAll);
    return () => {
      document.removeEventListener('mousedown', off); document.removeEventListener('keydown', esc, true);
      window.removeEventListener('scroll', shut, true); window.removeEventListener('resize', shutAll);
    };
  }, [pos]);
  const all = pos ? t.options(rows, c.key) : [];
  const term = qhFoldText(String(f.text || '').trim());
  const opts = all.filter(o => !term || qhFoldText(o.label).indexOf(term) >= 0 || picked.indexOf(o.value) >= 0);
  const flip = (v) => t.setPicked(c.key, picked.indexOf(v) >= 0 ? picked.filter(x => x !== v) : picked.concat([v]));
  const labelOf = (v) => { const o = (c.options || []).find(x => x.value === v); return o ? o.label : v; };
  const hint = picked.length === 0 ? 'Filter' : picked.length <= 2 ? picked.map(labelOf).join(', ') : picked.length + ' picked';
  return (
    <div ref={boxRef} className={'qh-st-combo' + (picked.length ? ' is-picked' : '')}>
      <input type="text" className="qh-st-in" value={f.text || ''} placeholder={hint} aria-label={'Filter ' + c.label}
             onChange={e => t.setText(c.key, e.target.value)}
             onKeyDown={e => {
               if (e.key === 'ArrowDown' && !pos) { e.preventDefault(); place(); }
               else if (e.key === 'Escape' && !pos && f.text) { e.stopPropagation(); t.setText(c.key, ''); }
             }} />
      <button type="button" className="qh-st-open" aria-haspopup="listbox" aria-expanded={!!pos}
              aria-label={'Pick values of ' + c.label} title={picked.length ? picked.length + ' picked' : 'Pick values'}
              onClick={() => (pos ? setPos(null) : place())}>
        {picked.length > 0 && <span className="qh-st-n">{picked.length}</span>}<QtIcon.chev />
      </button>
      {pos && ReactDOM.createPortal(
        <div ref={popRef} className={'qh-st-pop' + (pos.up ? ' is-up' : '')} role="listbox" aria-multiselectable="true"
             aria-label={c.label + ' values'} style={{ top: pos.top, left: pos.left, minWidth: pos.width }}>
          {opts.length === 0 && <div className="qh-st-none">{all.length ? 'No value contains this text.' : 'No values.'}</div>}
          {opts.map(o => {
            const on = picked.indexOf(o.value) >= 0;
            return (
              <label key={o.value} className="qh-st-opt" role="option" aria-selected={on}>
                <input type="checkbox" checked={on} onChange={() => flip(o.value)} />
                <span className="qh-st-optl">{o.label}</span>
                {o.n != null && <span className="qh-st-optn">{Number(o.n).toLocaleString()}</span>}
              </label>
            );
          })}
          {picked.length > 0 && (
            <div className="qh-st-foot"><button type="button" className="qh-linkbtn" onClick={() => t.setPicked(c.key, [])}>Clear the picked values</button></div>
          )}
        </div>, document.body)}
    </div>
  );
}

function QhColFilter({ t, c, rows }) {
  if (!c.filter) return null;
  const f = t.filters[c.key] || { text: '', picked: [] };
  return c.filter === 'values' ? <QhValueFilter t={t} c={c} f={f} rows={rows} /> : <QhTextFilter t={t} c={c} f={f} />;
}

// The header: one row of labels that sort, one row of filters. `grid` renders
// div rows for a list that is a CSS grid (the audit log), with the classes the
// screen gives, so the cells line up with its rows.
function QhTableHead({ t, rows, grid, headClass, filterClass }) {
  const cols = t.cols;
  const anyFilter = cols.some(c => c.filter);
  const cls = (c, base) => base + (c.thClass ? ' ' + c.thClass : '');
  if (grid) {
    return (
      <>
        <div className={'qh-st-ghead' + (headClass ? ' ' + headClass : '')}>
          {cols.map(c => <div key={c.key} className={cls(c, 'qh-st-th' + (c.sort ? ' is-sortable' : ''))}><QhThLabel t={t} c={c} /></div>)}
        </div>
        {anyFilter && (
          <div className={'qh-st-gfilter' + (filterClass ? ' ' + filterClass : '')}>
            {cols.map(c => <div key={c.key} className={cls(c, 'qh-st-fcell')}><QhColFilter t={t} c={c} rows={rows} /></div>)}
          </div>
        )}
      </>
    );
  }
  return (
    <thead className="qh-st-head">
      <tr className="qh-st-hr">
        {cols.map(c => <th key={c.key} aria-sort={qhTableAriaSort(t, c)} className={cls(c, 'qh-st-th' + (c.sort ? ' is-sortable' : ''))}><QhThLabel t={t} c={c} /></th>)}
      </tr>
      {anyFilter && (
        <tr className="qh-st-fr">
          {cols.map(c => <td key={c.key} className={cls(c, 'qh-st-fcell')}><QhColFilter t={t} c={c} rows={rows} /></td>)}
        </tr>
      )}
    </thead>
  );
}

// One line above the table while a column filter is on: how many rows pass.
function QhTableNote({ t, shown, total, noun }) {
  if (!t.active) return null;
  return (
    <div className="qh-st-note" role="status">
      <span>{Number(shown).toLocaleString()} of {Number(total).toLocaleString()} {noun || 'rows'} pass the column filters.</span>
      <button type="button" className="qh-linkbtn" onClick={t.clear}>Clear filters</button>
    </div>
  );
}

// The empty body when the column filters hide every row. A table row by
// default, a div with `grid`.
function QhTableNoMatch({ t, colSpan, grid, className }) {
  const body = <>No rows pass the column filters. <button type="button" className="qh-linkbtn" onClick={t.clear}>Clear filters</button></>;
  if (grid) return <div className={'qh-st-nomatch' + (className ? ' ' + className : '')}>{body}</div>;
  return <tr><td colSpan={colSpan} className={'qh-st-nomatch' + (className ? ' ' + className : '')}>{body}</td></tr>;
}

Object.assign(window, {
  qhTableTexts, qhTableFilterOn, qhTableMatch, qhTableKey, qhTableApply, qhTableOptions, qhTableNextSort,
  useQhTable, QhTableHead, QhTableNote, QhTableNoMatch,
});
