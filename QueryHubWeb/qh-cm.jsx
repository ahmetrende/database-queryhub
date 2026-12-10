// The CodeMirror 6 parts of the classic SQL editor (2026-12-10, CodeMirror 6 plan PR-1).
//
// This file reads CodeMirror only from window.__qhCM. It cannot import it: the
// raw prototype loads this file through a Babel <script> tag, and the tests run
// it with `new Function`. The Vite build fills __qhCM from app/src/cm-bridge.js.
// The prototype fills it from vendor/qh-cm6.iife.js.
//
// SqlEditorCm in qh-editor.jsx keeps all the editor logic: the keys (onKey),
// the lists, the undo history (qhUndoRecord) and the popups. This file gives it:
//   - the engine switch (qhEditorEngine),
//   - a textarea-like facade over an EditorView (qhCmFacade), so the helpers
//     that take a textarea keep their bodies,
//   - the extensions (qhCmKit): the colours, the mark layers, the keys.
// The rule: CodeMirror draws the text and reads the input. It keeps no
// history of its own. Every edit goes through the classic undo history, so
// undo groups the steps exactly as the textarea engine does.

// The engine switch. `cm6` is the default. `textarea` is the old editor, kept
// for one release as an escape. It is a per-browser key: keep it out of
// QH_PREFS_SYNC_KEYS.
const QH_EDITOR_KEY = 'qh.editor.v1';
const QH_EDITOR_ENGINES = ['cm6', 'textarea'];
// The default engine. Both engines pass the same editor tests (2026-12-10).
const QH_EDITOR_DEFAULT = 'cm6';
let qhCmMissingSaid = false;

/** The CodeMirror modules, or null when the page did not load them. */
function qhCmApi() {
  const cm = window.__qhCM;
  return cm && cm.state && cm.view && cm.commands ? cm : null;
}

/** The editor engine for a new editor: 'cm6' or 'textarea'.
 *  Order: `?editor=` in the URL (this page load only), then localStorage
 *  `qh.editor.v1`, then QH_EDITOR_DEFAULT. With no CodeMirror on the page it
 *  is 'textarea'. */
function qhEditorEngine() {
  let pick = QH_EDITOR_DEFAULT;
  try {
    const saved = window.localStorage ? window.localStorage.getItem(QH_EDITOR_KEY) : null;
    if (QH_EDITOR_ENGINES.includes(saved)) pick = saved;
  } catch (e) { /* storage blocked: keep the default */ }
  try {
    const loc = window.location;
    const asked = loc && loc.search ? new URLSearchParams(loc.search).get('editor') : null;
    if (QH_EDITOR_ENGINES.includes(asked)) pick = asked;
  } catch (e) { /* no URL: keep the pick */ }
  if (pick === 'cm6' && !qhCmApi()) {
    if (!qhCmMissingSaid) {
      qhCmMissingSaid = true;
      console.info('QueryHub: CodeMirror 6 is not loaded. The SQL editor uses the textarea engine.');
    }
    pick = 'textarea';
  }
  return pick;
}

/** A textarea-like view of an EditorView. The classic helpers read `value`,
 *  `selectionStart` and `selectionEnd`, set the last two, and call
 *  `setSelectionRange`, `focus` and `addEventListener`. Offsets are document
 *  offsets, as on a textarea. `scroll` listens on the scroller. Every other
 *  event listens on the content node. */
function qhCmFacade(view) {
  let doc = null, text = '';
  const clamp = n => Math.max(0, Math.min(Number(n) || 0, view.state.doc.length));
  const select = (s, e, back) => view.dispatch({ selection: back ? { anchor: e, head: s } : { anchor: s, head: e } });
  const target = type => (type === 'scroll' ? view.scrollDOM : view.contentDOM);
  return {
    view,
    /** The full text. The string is cached per document version. */
    get value() {
      if (view.state.doc !== doc) { doc = view.state.doc; text = doc.toString(); }
      return text;
    },
    get selectionStart() { return view.state.selection.main.from; },
    get selectionEnd() { return view.state.selection.main.to; },
    get selectionDirection() {
      const m = view.state.selection.main;
      return m.head < m.anchor ? 'backward' : 'forward';
    },
    // The textarea rules: a start after the end moves the end, and an end
    // before the start moves the start.
    set selectionStart(v) {
      const s = clamp(v), m = view.state.selection.main;
      select(s, Math.max(s, m.to), false);
    },
    set selectionEnd(v) {
      const e = clamp(v), m = view.state.selection.main;
      select(Math.min(m.from, e), e, false);
    },
    /** Same rules as a textarea: offsets clamp to the text, and a start after
     *  the end moves to the end. */
    setSelectionRange(a, b, dir) {
      let s = clamp(a), e = clamp(b === undefined ? a : b);
      if (s > e) s = e;
      select(s, e, dir === 'backward');
    },
    focus() { view.focus(); },
    blur() { view.contentDOM.blur(); },
    addEventListener(type, fn, opts) { target(type).addEventListener(type, fn, opts); },
    removeEventListener(type, fn, opts) { target(type).removeEventListener(type, fn, opts); },
    getBoundingClientRect() { return view.scrollDOM.getBoundingClientRect(); },
    get scrollTop() { return view.scrollDOM.scrollTop; },
    set scrollTop(v) { view.scrollDOM.scrollTop = v; },
    get scrollLeft() { return view.scrollDOM.scrollLeft; },
    set scrollLeft(v) { view.scrollDOM.scrollLeft = v; },
    get scrollHeight() { return view.scrollDOM.scrollHeight; },
    get clientHeight() { return view.scrollDOM.clientHeight; },
    get clientWidth() { return view.scrollDOM.clientWidth; },
  };
}

/** True when the editor `ta` (a textarea or a facade) has the keyboard focus.
 *  The same test as the textarea's `document.activeElement === ta`: it does not
 *  ask whether the browser window has the focus. */
function qhCmHasFocus(ta) {
  if (!ta) return false;
  if (!ta.view) return document.activeElement === ta;
  const root = ta.view.root;
  return !!root && root.activeElement === ta.view.contentDOM;
}

/** An event with `target` set to `ta`. The classic handlers read the editor
 *  from `e.target`. On CodeMirror the target is a node inside the content. */
function qhCmEvent(e, ta) {
  return {
    type: e.type, key: e.key, code: e.code, repeat: e.repeat, isComposing: !!e.isComposing,
    shiftKey: !!e.shiftKey, altKey: !!e.altKey, ctrlKey: !!e.ctrlKey, metaKey: !!e.metaKey,
    clientX: e.clientX, clientY: e.clientY, buttons: e.buttons,
    clipboardData: e.clipboardData || null, dataTransfer: e.dataTransfer || null,
    target: ta, nativeEvent: e.nativeEvent || e,
    preventDefault() { e.preventDefault(); },
    stopPropagation() { e.stopPropagation(); },
    get defaultPrevented() { return !!e.defaultPrevented; },
  };
}

/** The place of a popup for offset `idx`, in viewport coordinates, in the
 *  shape of the textarea's posAt: `top` is 2 px under the line, `lineTop` is
 *  the top of the line. */
function qhCmPosAt(view, idx) {
  let c = null;
  try {
    const n = Math.max(0, Math.min(idx, view.state.doc.length));
    c = view.coordsAtPos(n, 1) || view.coordsAtPos(n, -1);
  } catch (e) { c = null; }
  if (!c) {
    const r = view.contentDOM.getBoundingClientRect();
    return { top: r.top + 2, lineTop: r.top, left: r.left };
  }
  return { top: c.bottom + 2, lineTop: c.top, left: c.left };
}

/** The name under a viewport point, as qhHoverOffsetAt gives it for the
 *  textarea: { offset, rect } or null. The same test: a DOM range over each
 *  name in the drawn lines, and its rectangles. `domAtPos` gives the range
 *  ends in CodeMirror's content. A wrapped name has a rectangle per row. */
function qhCmHoverAt(view, text, x, y) {
  const doc = view.contentDOM.ownerDocument;
  if (!doc || !doc.createRange) return null;
  const range = doc.createRange();
  const vp = view.viewport;
  for (const t of qhSqlTokens(text)) {
    if (t.k !== 'word' && t.k !== 'qid') continue;
    if (t.e < vp.from) continue;
    if (t.s > vp.to) break;
    try {
      const a = view.domAtPos(t.s), b = view.domAtPos(t.e);
      range.setStart(a.node, a.offset);
      range.setEnd(b.node, b.offset);
    } catch (e) { continue; }
    const rs = typeof range.getClientRects === 'function' ? range.getClientRects() : [];
    for (let j = 0; j < rs.length; j++) {
      const r = rs[j];
      if (x >= r.left && x <= r.right && y >= r.top && y <= r.bottom) {
        return { offset: t.s, rect: { top: r.top, bottom: r.bottom, left: r.left, right: r.right } };
      }
    }
  }
  return null;
}

/** The ranges of a mark layer, with qhMarkHtml's rule: a range that starts
 *  inside the one before it is cut to the part after it. `cls` gives a range
 *  its class. Each range keeps its list index for `data-i`. */
function qhCmMarkRanges(len, list, cls) {
  const out = [];
  let pos = 0;
  (list || []).forEach((r, i) => {
    const s = Math.max(r.start, pos), e = Math.min(r.end, len);
    if (e <= s) return;
    out.push({ from: s, to: e, cls: cls(r), i });
    pos = e;
  });
  return out;
}

// The mark layers, in the order of the textarea engine's overlays. Each one is
// a StateField that a `setLayer` effect fills.
const QH_CM_LAYERS = ['caret', 'stop', 'lint', 'issue'];

// Folding (2026-12-10, CodeMirror 6 plan PR-2). The fold ranges come from the
// classic scanners, so a fold means what the other editor commands mean:
//   - ( ), CASE END, BEGIN END, BEGIN TRY / CATCH: qhPairs (the Shift+F12 pairs),
//   - a /* */ comment: qhSqlTokens with the comments kept,
//   - a statement: qhStatementRanges (the Alt+PageDown and Shift+F8 statements).
// A range folds only when it spans lines. `from` is on the first line. The
// first line stays in view, and the closing mark of a pair stays in view.
// Folding hides text on the screen only. The document keeps every character,
// so F8, Shift+F8 and Run read the same text.
function qhFoldRanges(sql, engineId) {
  const text = String(sql == null ? '' : sql);
  const out = [];
  const spans = (a, b) => { const nl = text.indexOf('\n', a); return nl >= 0 && nl < b; };
  for (const p of qhPairs(text)) {
    if (spans(p.a.e, p.b.s)) out.push({ from: p.a.e, to: p.b.s, kind: text[p.a.s] === '(' ? 'paren' : 'block' });
  }
  for (const t of qhSqlTokens(text, true)) {
    if (t.k !== 'cmt' || !t.v.startsWith('/*')) continue;
    const to = t.v.length >= 4 && t.v.endsWith('*/') ? t.e - 2 : t.e;
    if (spans(t.s + 2, to)) out.push({ from: t.s + 2, to, kind: 'comment' });
  }
  for (const r of qhStatementRanges(text, engineId)) {
    const nl = text.indexOf('\n', r.start);
    if (nl >= 0 && nl < r.end) out.push({ from: nl, to: r.end, kind: 'statement' });
  }
  return out;
}

/** The fold range of each line: a Map from the offset of the line start to
 *  one range of qhFoldRanges. When more than one range starts on a line, the
 *  one that ends last wins. So the first line of a statement folds the whole
 *  statement, as VS Code folds the outer block. */
function qhFoldLineMap(sql, engineId) {
  const text = String(sql == null ? '' : sql);
  const map = new Map();
  for (const r of qhFoldRanges(text, engineId)) {
    const ls = text.lastIndexOf('\n', r.from - 1) + 1;
    const cur = map.get(ls);
    if (!cur || r.to > cur.to || (r.to === cur.to && r.from < cur.from)) map.set(ls, r);
  }
  return map;
}

// Bookmarks (2026-12-10, PR-2): the line numbers of each tab, kept in memory
// while the tab is not in the editor. A key is the editor's `docId` (the tab
// id). Nothing is stored in the workspace or in localStorage.
const qhCmBookmarkStore = new Map();
/** Keep only the bookmarks of the tabs in `ids`. The app calls it when the
 *  tab list changes, so a closed tab loses its bookmarks. */
function qhCmBookmarksKeep(ids) {
  const keep = new Set(ids || []);
  for (const k of Array.from(qhCmBookmarkStore.keys())) if (!keep.has(k)) qhCmBookmarkStore.delete(k);
}
/** Drop every bookmark. Sign-out calls it through qhUndoForget. */
function qhCmBookmarksForget() { qhCmBookmarkStore.clear(); }

// The find keys that the editor takes from CodeMirror's searchKeymap. Left
// out: Mod-Shift-l and Mod-Alt-g. Mod-d is in QH_CM_MULTI_KEYS.
const QH_CM_SEARCH_KEYS = ['Mod-f', 'F3', 'Mod-g', 'Escape'];

// More than one cursor (2026-12-10, CodeMirror 6 plan PR-3). The keys:
//   Mod-Alt-ArrowUp / ArrowDown  add a cursor on the line above / below,
//   Mod-d                        select the word, then add its next match,
//   Escape                       go back to one range (the main range).
// Alt+drag makes a rectangle: one range per line. Alt held shows a crosshair.
// Mod-d replaces the browser's bookmark key while the editor has the focus.
// The classic editor uses none of these keys: onKey reads Alt+Up/Down only
// with no Ctrl and no Cmd, and Shift+Alt+D only with Shift.
const QH_CM_MULTI_KEYS = ['Mod-Alt-ArrowUp', 'Mod-Alt-ArrowDown', 'Mod-d', 'Escape'];

/** The selection after "add a cursor above" (dir -1) or "below" (dir 1), or
 *  null when no cursor can go there. `cm` is window.__qhCM. Each range adds a
 *  cursor on the next line at the same column (tabs count as tabSize). A
 *  shorter line puts it at the line end. This reads columns, not pixels, so
 *  it works with no layout, as a rectangle selection does. The new cursor is
 *  the main range, as in CodeMirror's addCursorAbove/Below. */
function qhCmAddCursorSel(cm, state, dir) {
  const { EditorSelection, countColumn, findColumn } = cm.state;
  const doc = state.doc, ts = state.tabSize;
  const ranges = state.selection.ranges.slice();
  const heads = new Set(ranges.map(r => r.head));
  let added = 0;
  for (const r of state.selection.ranges) {
    const line = doc.lineAt(r.head);
    const n = line.number + dir;
    if (n < 1 || n > doc.lines) continue;
    const col = countColumn(line.text, ts, r.head - line.from);
    const to = doc.line(n);
    const pos = to.from + findColumn(to.text, col, ts);
    if (heads.has(pos)) continue;
    heads.add(pos);
    ranges.push(EditorSelection.cursor(pos));
    added++;
  }
  return added ? EditorSelection.create(ranges, ranges.length - 1) : null;
}

let qhCmKitCache = null;
/** The CodeMirror extensions of the editor, built once per page. Null when
 *  CodeMirror is not loaded. */
function qhCmKit() {
  const cm = qhCmApi();
  if (!cm) return null;
  if (qhCmKitCache && qhCmKitCache.cm === cm) return qhCmKitCache;
  const { EditorState, EditorSelection, StateField, StateEffect, Annotation, Compartment, Transaction, Prec, findClusterBreak, Facet, RangeSet } = cm.state;
  const { EditorView, Decoration, keymap, lineNumbers, placeholder, GutterMarker, lineNumberMarkers,
    drawSelection, rectangularSelection, crosshairCursor } = cm.view;
  const { standardKeymap } = cm.commands;
  // Find and replace, and folding (PR-2). A page with an older bundle has
  // neither: the editor then works as in PR-1.
  const search = cm.search && cm.search.search ? cm.search : null;
  const lang = cm.language && cm.language.foldService ? cm.language : null;

  // 'own': an edit from commit(). 'external': the parent's text. 'marks': a
  // layer change. A transaction with none of these is the person's input.
  const own = Annotation.define();
  // The undo kind of an edit that a key of this file made (Enter, Backspace).
  const kindAnn = Annotation.define();
  const setLayer = StateEffect.define();
  const wrapComp = new Compartment();

  const markCache = new Map();
  const markOf = (cls, i, tag) => {
    if (i != null) return Decoration.mark({ class: cls, tagName: tag, attributes: { 'data-i': String(i) } });
    const k = tag + ' ' + cls;
    if (!markCache.has(k)) markCache.set(k, Decoration.mark({ class: cls, tagName: tag }));
    return markCache.get(k);
  };
  const decoOf = (ranges, len, tag) => {
    const list = [];
    for (const r of ranges) {
      const from = Math.max(0, r.from), to = Math.min(len, r.to);
      if (to > from) list.push(markOf(r.cls, r.i, tag).range(from, to));
    }
    return Decoration.set(list, true);
  };

  // The colours: the classic tokenizer (qhTokens), the same classes as the
  // textarea engine's highlight layer. It reads the whole text on each change,
  // as qhHighlight did on each render.
  const tokDeco = (state) => decoOf(qhTokens(state.doc.toString()).map(t => ({ from: t.from, to: t.to, cls: t.cls })), state.doc.length, 'span');
  const tokField = StateField.define({
    create: tokDeco,
    update: (deco, tr) => (tr.docChanged ? tokDeco(tr.state) : deco),
    provide: f => EditorView.decorations.from(f),
  });
  const layerField = name => StateField.define({
    create: () => Decoration.none,
    update(deco, tr) {
      let d = deco.map(tr.changes);
      for (const e of tr.effects) {
        if (e.is(setLayer) && e.value.name === name) d = decoOf(e.value.ranges, tr.state.doc.length, 'mark');
      }
      return d;
    },
    provide: f => EditorView.decorations.from(f),
  });
  const layers = QH_CM_LAYERS.map(layerField);

  // Backspace and Delete take one character, as in a textarea. CodeMirror's
  // own commands take an indent unit in the leading blanks. With more than one
  // range (PR-3), every range loses its character in one transaction.
  const delChar = forward => (view) => {
    const st = view.state;
    const spec = st.changeByRange((r) => {
      let from = r.from, to = r.to;
      if (r.empty) {
        const line = st.doc.lineAt(r.head);
        if (forward) {
          if (r.head >= st.doc.length) return { range: r };
          to = r.head === line.to ? r.head + 1 : line.from + findClusterBreak(line.text, r.head - line.from, true);
        } else {
          if (r.head <= 0) return { range: r };
          from = r.head === line.from ? r.head - 1 : line.from + findClusterBreak(line.text, r.head - line.from, false);
        }
      }
      return { changes: { from, to }, range: EditorSelection.cursor(from) };
    });
    if (spec.changes.empty) return true;
    view.dispatch(st.update(spec, { scrollIntoView: true,
      userEvent: forward ? 'delete.forward' : 'delete.backward', annotations: kindAnn.of(forward ? 'fwd' : 'back') }));
    return true;
  };
  // More than one cursor (PR-3). The commands of QH_CM_MULTI_KEYS.
  const addCursor = dir => (view) => {
    const sel = qhCmAddCursorSel(cm, view.state, dir);
    if (!sel) return false;
    view.dispatch({ selection: sel, scrollIntoView: true, userEvent: 'select' });
    return true;
  };
  // Escape: only when there is more than one range. A single selection stays,
  // as in the textarea engine.
  const oneRange = (view) => {
    const sel = view.state.selection;
    if (sel.ranges.length < 2) return false;
    view.dispatch({ selection: EditorSelection.create([sel.main]), userEvent: 'select' });
    return true;
  };
  const multiKeys = [
    // No preventDefault: a key that adds nothing (the first or the last line)
    // stays with the browser.
    { key: 'Mod-Alt-ArrowUp', run: addCursor(-1) },
    { key: 'Mod-Alt-ArrowDown', run: addCursor(1) },
  ].concat(search && search.selectNextOccurrence ? [{ key: 'Mod-d', run: search.selectNextOccurrence, preventDefault: true }] : [],
    [{ key: 'Escape', run: oneRange }]);
  // Enter adds a line break with no indent, as in a textarea.
  const enter = (view) => {
    view.dispatch(view.state.replaceSelection('\n'),
      { scrollIntoView: true, userEvent: 'input', annotations: kindAnn.of('insertLineBreak') });
    return true;
  };
  // The engine of the text (postgres, mssql ...), for the statement folds.
  const engineFacet = Facet.define({ combine: v => (v.length ? v[0] : 'postgres') });
  const engineComp = new Compartment();

  // Folding: one foldService over qhFoldLineMap. The map is built once per
  // document version and engine.
  const foldCache = new WeakMap();
  const foldMap = (state) => {
    const eng = state.facet(engineFacet);
    let c = foldCache.get(state.doc);
    if (!c || c.eng !== eng) {
      c = { eng, map: qhFoldLineMap(state.doc.toString(), eng) };
      foldCache.set(state.doc, c);
    }
    return c.map;
  };
  const foldMarker = (open) => {
    const s = document.createElement('span');
    s.className = 'qh-fold-mk' + (open ? '' : ' is-closed');
    s.textContent = open ? '⌄' : '›';
    s.title = open ? 'Fold' : 'Unfold';
    return s;
  };
  const folding = lang ? [
    lang.codeFolding({ placeholderText: '…' }),
    lang.foldService.of((state, lineStart) => {
      const r = foldMap(state).get(lineStart);
      return r ? { from: r.from, to: r.to } : null;
    }),
    lang.foldGutter({ markerDOM: foldMarker,
      foldingChanged: u => u.startState.facet(engineFacet) !== u.state.facet(engineFacet) }),
  ] : [];
  // Ctrl+Shift+[ and ] (Cmd+Alt+[ and ] on a Mac), as in CodeMirror and VS
  // Code. Fold all and unfold all (Ctrl+Alt+[ and ]) are left out: on Windows
  // Ctrl+Alt is AltGr, which types [ and ] on many layouts.
  const foldKeys = lang ? [
    { key: 'Ctrl-Shift-[', mac: 'Cmd-Alt-[', run: lang.foldCode },
    { key: 'Ctrl-Shift-]', mac: 'Cmd-Alt-]', run: lang.unfoldCode },
  ] : [];

  // Find and replace: the panel on top. A replace is a change with the user
  // event input.replace(.all). The update listener records it in the classic
  // undo history as one step (kindOf: 'replace' and 'replace-all').
  // The panel and the fold labels in the app's style: Sentence case, short
  // words. CodeMirror's own words are lowercase.
  const phrases = EditorState.phrases.of({
    'Find': 'Find', 'Replace': 'Replace', 'next': 'Next', 'previous': 'Previous', 'all': 'All',
    'match case': 'Match case', 'regexp': 'Regexp', 'by word': 'By word', 'replace': 'Replace',
    'replace all': 'Replace all', 'close': 'Close', 'folded code': 'Folded code', 'unfold': 'Unfold',
  });
  const searchExt = search ? [search.search({ top: true }), phrases] : [phrases];
  const searchKeys = search ? search.searchKeymap.filter(b => QH_CM_SEARCH_KEYS.includes(b.key)) : [];

  // Bookmarks: a set of line starts. A change maps them. A mark always sits
  // at the start of its line, one per line. The mark draws in the line-number
  // gutter (a class, no second gutter), so the rail keeps its width.
  class QhBookmark extends GutterMarker {
    eq(other) { return other instanceof QhBookmark; }
  }
  QhBookmark.prototype.elementClass = 'qh-bm';
  const bmMark = new QhBookmark();
  const bmSet = StateEffect.define();       // value: the line starts; replaces all marks
  const bmToggle = StateEffect.define();    // value: one line start
  const bmStarts = (set, doc) => {
    const out = [];
    set.between(0, doc.length, (from) => {
      const s = doc.lineAt(Math.min(from, doc.length)).from;
      if (!out.includes(s)) out.push(s);
    });
    return out.sort((a, b) => a - b);
  };
  const bmBuild = starts => RangeSet.of(Array.from(new Set(starts)).sort((a, b) => a - b).map(s => bmMark.range(s)));
  const bmField = StateField.define({
    create: () => RangeSet.empty,
    update(set, tr) {
      let starts = null;
      if (tr.docChanged) starts = bmStarts(set.map(tr.changes), tr.state.doc);
      for (const e of tr.effects) {
        if (e.is(bmSet)) starts = e.value.slice();
        else if (e.is(bmToggle)) {
          if (!starts) starts = bmStarts(set, tr.state.doc);
          const at = starts.indexOf(e.value);
          if (at >= 0) starts.splice(at, 1); else starts.push(e.value);
        }
      }
      return starts ? bmBuild(starts) : set;
    },
    provide: f => lineNumberMarkers.from(f),
  });
  const bmToggleCmd = (view) => {
    view.dispatch({ effects: bmToggle.of(view.state.doc.lineAt(view.state.selection.main.head).from) });
    return true;
  };
  // The next (dir 1) or the previous (dir -1) bookmark, after the last one
  // the first again. A jump into a fold opens the fold.
  const bmJump = dir => (view) => {
    const st = view.state, starts = bmStarts(st.field(bmField), st.doc);
    if (!starts.length) return true;
    const cur = st.doc.lineAt(st.selection.main.head).from;
    let to = dir > 0 ? starts.find(s => s > cur) : starts.slice().reverse().find(s => s < cur);
    if (to == null) to = dir > 0 ? starts[0] : starts[starts.length - 1];
    view.dispatch({ selection: { anchor: to }, effects: EditorView.scrollIntoView(to, { y: 'nearest', yMargin: 28 }) });
    return true;
  };
  // Ctrl+F2 (Cmd+F2) sets or clears. Plain F2 renames the tab (DESIGN §3).
  // Alt+PageUp / PageDown jump between statements, so the bookmark jump adds Ctrl.
  const bmKeys = [
    { key: 'Mod-F2', run: bmToggleCmd, preventDefault: true },
    { key: 'Ctrl-Alt-PageDown', run: bmJump(1), preventDefault: true },
    { key: 'Ctrl-Alt-PageUp', run: bmJump(-1), preventDefault: true },
  ];
  /** The bookmarked line numbers (1-based) of a state. */
  const bookmarkLines = (state) => {
    const f = state.field(bmField, false);
    return f ? bmStarts(f, state.doc).map(s => state.doc.lineAt(s).number) : [];
  };
  /** Before the view shows another tab: store this tab's bookmarks, then
   *  clear the marks and open every fold. Folds are not kept per tab. */
  const tabLeave = (view, id) => {
    if (id != null) {
      const ls = bookmarkLines(view.state);
      if (ls.length) qhCmBookmarkStore.set(id, ls); else qhCmBookmarkStore.delete(id);
    }
    const effects = [bmSet.of([])];
    if (lang) {
      lang.foldedRanges(view.state).between(0, view.state.doc.length, (from, to) => { effects.push(lang.unfoldEffect.of({ from, to })); });
    }
    view.dispatch({ effects, annotations: own.of('marks') });
  };
  /** After the view shows tab `id`: put its stored bookmarks back. */
  const tabEnter = (view, id) => {
    const doc = view.state.doc;
    const ls = id != null ? (qhCmBookmarkStore.get(id) || []) : [];
    const starts = ls.filter(n => n >= 1 && n <= doc.lines).map(n => doc.line(n).from);
    view.dispatch({ effects: bmSet.of(starts), annotations: own.of('marks') });
  };
  /** On unmount: store the bookmarks only. */
  const tabSave = (view, id) => {
    if (id == null) return;
    const ls = bookmarkLines(view.state);
    if (ls.length) qhCmBookmarkStore.set(id, ls); else qhCmBookmarkStore.delete(id);
  };

  const keys = [
    { key: 'Enter', run: enter, shift: enter },
    { key: 'Backspace', run: delChar(false), shift: delChar(false) },
    { key: 'Delete', run: delChar(true) },
  ].concat(searchKeys, multiKeys, foldKeys, bmKeys, standardKeymap);

  /** The undo kind of a transaction that the person made (see qhEditKind). */
  const kindOf = (tr, lastKey) => {
    const k = tr.annotation(kindAnn);
    if (k) return k;
    const ev = tr.annotation(Transaction.userEvent) || '';
    if (ev.startsWith('input.replace.all')) return 'replace-all';
    if (ev.startsWith('input.replace')) return 'replace';
    if (ev.startsWith('input.type.compose')) return 'compose';
    if (ev.startsWith('input.type')) return 'type';
    if (ev.startsWith('input.paste')) return 'insertFromPaste';
    if (ev.startsWith('input.drop')) return 'insertFromDrop';
    if (ev.startsWith('delete.cut')) return 'deleteByCut';
    if (ev.startsWith('delete')) {
      let del = 0;
      tr.changes.iterChanges((fa, ta) => { del += ta - fa; });
      if (!tr.startState.selection.main.empty) return lastKey === 'Delete' ? 'fwd' : 'back';
      const fwd = ev.startsWith('delete.forward');
      if (del <= 2) return fwd ? 'fwd' : 'back';
      return fwd ? 'deleteWordForward' : 'deleteWordBackward';
    }
    return 'edit';
  };

  // The split editor (PR-4): two views on one document. This is CodeMirror's
  // split-view pattern. Each view gets `dispatchTransactions: (trs, v) =>
  // relay(v, trs, peer, lastKey)`. A view applies its own transactions, then
  // sends the changes and the bookmark effects to the other view, with
  // `syncAnn`. A transaction with `syncAnn` goes no further, so nothing loops.
  // The selection, the scroll and the folds stay per view.
  // The primary view records every edit in the classic undo history. An edit
  // from the second view reaches the primary with `syncAnn`, whose value has
  // what the record needs: the source's selection before and after, and the
  // undo kind. The second view's update listener records nothing.
  const syncAnn = Annotation.define();
  // The syncAnn value of a change that is for one view only (no relay).
  const LOCAL = { local: true };
  const relay = (view, trs, peer, lastKey) => {
    view.update(trs);
    if (!peer) return;
    for (const tr of trs) {
      if (tr.annotation(syncAnn)) continue;
      const effects = tr.effects.filter(e => e.is(bmToggle) || e.is(bmSet));
      if (!tr.docChanged && !effects.length) continue;
      const tag = tr.annotation(own);
      const sb = tr.startState.selection, sa = tr.newSelection;
      const info = {
        before: [sb.main.from, sb.main.to], after: [sa.main.from, sa.main.to],
        many: sb.ranges.length > 1 || sa.ranges.length > 1,
        kind: tr.docChanged && !tag ? kindOf(tr, lastKey) : null,
      };
      const annotations = [syncAnn.of(info)];
      if (tag) annotations.push(own.of(tag));
      const ev = tr.annotation(Transaction.userEvent);
      if (ev) annotations.push(Transaction.userEvent.of(ev));
      peer.dispatch({ changes: tr.changes, effects, annotations });
    }
  };
  /** Copy the bookmarks of `from` into `to`, with no relay back. */
  const copyMarks = (from, to) => {
    const f = from.state.field(bmField, false);
    to.dispatch({ effects: bmSet.of(f ? bmStarts(f, from.state.doc) : []), annotations: [own.of('marks'), syncAnn.of(LOCAL)] });
  };
  /** Open every fold of a view. A tab switch calls it for the second view. */
  const unfoldAll = (view) => {
    if (!lang) return;
    const effects = [];
    lang.foldedRanges(view.state).between(0, view.state.doc.length, (from, to) => { effects.push(lang.unfoldEffect.of({ from, to })); });
    if (effects.length) view.dispatch({ effects, annotations: [own.of('marks'), syncAnn.of(LOCAL)] });
  };

  /** The extensions of one editor. `hooks.current` holds this render's
   *  handlers: keydown, paste, drop, dragover, dragleave and update. */
  const extensions = (hooks, opts) => [
    lineNumbers(),
    bmField,
    folding,
    searchExt,
    engineComp.of(engineFacet.of((opts && opts.engineId) || 'postgres')),
    // A tab is 2 columns, like the textarea editor (CodeMirror's default is 4).
    EditorState.tabSize.of(2),
    wrapComp.of(opts && opts.wrap ? EditorView.lineWrapping : []),
    placeholder(QH_EDITOR_HINT),
    EditorView.contentAttributes.of({ spellcheck: 'false', autocapitalize: 'off', autocorrect: 'off' }),
    // More than one cursor (PR-3). drawSelection draws every range: the
    // browser selection shows only one. Alt+drag makes a rectangle, and Alt
    // held shows a crosshair. Ctrl/Cmd+click adds no range: it is go to
    // definition (onKey and the click handler in qh-editor.jsx).
    EditorState.allowMultipleSelections.of(true),
    drawSelection(),
    rectangularSelection(),
    crosshairCursor(),
    EditorView.clickAddsSelectionRange.of(() => false),
    // The classic handlers run first. A handler that called preventDefault
    // ends the event: CodeMirror does not see it.
    // Each handler gets the view, so a split editor (PR-4) knows the pane.
    Prec.highest(EditorView.domEventHandlers({
      mousedown: (e, view) => { if (hooks.current.activate) hooks.current.activate(view); return false; },
      keydown: (e, view) => { hooks.current.keydown(e, view); return e.defaultPrevented; },
      paste: (e, view) => { hooks.current.paste(e, view); return e.defaultPrevented; },
      drop: (e, view) => { hooks.current.drop(e, view); return e.defaultPrevented; },
      dragover: (e) => { hooks.current.dragover(e); return e.defaultPrevented; },
      dragleave: (e) => { hooks.current.dragleave(e); return false; },
    })),
    keymap.of(keys),
    tokField,
    layers,
    EditorView.updateListener.of(u => hooks.current.update(u)),
  ];

  qhCmKitCache = { cm, EditorState, EditorView, own, kindAnn, setLayer, wrapComp, extensions, kindOf, layers,
    engineComp, engineFacet, bmField, bmToggle, bmSet, bookmarkLines, tabLeave, tabEnter, tabSave,
    hasSearch: !!search, hasFolding: !!lang, addCursor, oneRange, syncAnn, relay, copyMarks, unfoldAll };
  return qhCmKitCache;
}

// The split editor (2026-12-10, CodeMirror 6 plan PR-4). Per-browser layout
// keys: the size depends on the screen, so both stay out of
// QH_PREFS_SYNC_KEYS, as qh.sidewidth.v1 and qh.resheight.v1 do.
//   qh.splitdir.v1   'v' (side by side, the default) or 'h' (top and bottom).
//                    qh-app.jsx owns it.
//   qh.splitsize.v1  the share of the first pane, 0.15 to 0.85. The editor
//                    owns it: the divider writes it when a drag ends.
const QH_SPLIT_DIR_KEY = 'qh.splitdir.v1';
const QH_SPLIT_SIZE_KEY = 'qh.splitsize.v1';
const QH_SPLIT_MIN = 0.15;
/** A share for the first pane: clamped to 0.15..0.85, 0.5 when not a number. */
function qhSplitClamp(v) {
  const n = Number(v);
  if (!Number.isFinite(n)) return 0.5;
  return Math.max(QH_SPLIT_MIN, Math.min(1 - QH_SPLIT_MIN, n));
}
function qhSplitSizeLoad() {
  try { const s = window.localStorage ? window.localStorage.getItem(QH_SPLIT_SIZE_KEY) : null; return s == null ? 0.5 : qhSplitClamp(s); } catch (e) { return 0.5; }
}
function qhSplitSizeSave(v) {
  try { if (window.localStorage) window.localStorage.setItem(QH_SPLIT_SIZE_KEY, String(qhSplitClamp(v))); } catch (e) { /* storage off */ }
}
/** 'v' or 'h': the stored split direction. */
function qhSplitDirLoad() {
  try { return window.localStorage && window.localStorage.getItem(QH_SPLIT_DIR_KEY) === 'h' ? 'h' : 'v'; } catch (e) { return 'v'; }
}
function qhSplitDirSave(d) {
  try { if (window.localStorage) window.localStorage.setItem(QH_SPLIT_DIR_KEY, d === 'h' ? 'h' : 'v'); } catch (e) { /* storage off */ }
}

Object.assign(window, { QH_EDITOR_KEY, QH_EDITOR_ENGINES, QH_EDITOR_DEFAULT, QH_CM_LAYERS, QH_CM_SEARCH_KEYS, QH_CM_MULTI_KEYS, qhCmApi, qhEditorEngine,
  qhCmFacade, qhCmAddCursorSel, qhCmHasFocus, qhCmEvent, qhCmPosAt, qhCmHoverAt, qhCmMarkRanges, qhCmKit,
  qhFoldRanges, qhFoldLineMap, qhCmBookmarksKeep, qhCmBookmarksForget,
  QH_SPLIT_DIR_KEY, QH_SPLIT_SIZE_KEY, qhSplitClamp, qhSplitSizeLoad, qhSplitSizeSave, qhSplitDirLoad, qhSplitDirSave });
