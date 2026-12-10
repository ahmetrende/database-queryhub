// The editor test driver (2026-12-10, CodeMirror 6 plan PR-0).
// Not a test file: `npm test` runs only `*.test.mjs`.
//
// Why: the classic SQL editor (`SqlEditor` in qh-editor.jsx) is a <textarea>
// today. A later change moves it to CodeMirror 6. Tests that mount the editor
// must not touch the <textarea> directly. They use this driver. Then the same
// tests can run on both engines, and they prove that the behaviour is the same.
//
// The engine comes from the environment variable QH_EDITOR:
//   QH_EDITOR=cm6        the CodeMirror 6 editor (the default, as in the app).
//                        _load.mjs puts CodeMirror in the window (cm6Prep).
//   QH_EDITOR=textarea   the old <textarea> editor, the fallback. The window
//                        gets no CodeMirror, so the editor falls back to it.
//
// Rules for the driver:
// 1. The driver methods do the raw DOM work only. They do not call
//    React.act. The test keeps its own act() calls, so that the timing of
//    every test stays as it was.
// 2. Offsets are document offsets (0 = the first character), on both engines.
// 3. `el` is the node that gets keys, mouse events, paste and drop. On the
//    textarea engine it is the <textarea>. On CodeMirror 6 it is the content
//    node. Use `el` only to send an event, never to read the text.
//
// Usage:
//   import { editorDriver } from './_editor.mjs';
//   const drv = editorDriver(win);             // after the editor rendered
//   drv.caret(3);                              // focus + caret at offset 3
//   drv.input('abc', 3, 'insertText', 'c');    // the text changes as typing does
//   const ev = drv.key('Tab', { shiftKey: true });
//   assert.equal(drv.text, 'abc');

export const EDITOR_ENGINE = (typeof process !== 'undefined' && process.env && process.env.QH_EDITOR) || 'cm6';

const ENGINES = ['textarea', 'cm6'];

/** The driver for the editor in `container` (default: the whole page).
 *  `win` is the jsdom window. If the page has no editor, `el` is null. */
export function editorDriver(win, container = win.document, engine = EDITOR_ENGINE) {
  if (!ENGINES.includes(engine)) {
    throw new Error('QH_EDITOR=' + engine + ' is not a known editor engine. Use one of: ' + ENGINES.join(', ') + '.');
  }
  if (engine === 'cm6') return cm6Driver(win, container);
  return textareaDriver(win, container);
}

/** Test options that skip a test on the other engine. Use them for a test that
 *  checks a part only one engine has (the textarea's measuring mirror, the
 *  CodeMirror line-number gutter). */
export const textareaOnly = EDITOR_ENGINE === 'textarea' ? {} : { skip: 'textarea engine only' };
export const cm6Only = EDITOR_ENGINE === 'cm6' ? {} : { skip: 'CodeMirror 6 engine only' };

// How a browser input type reaches CodeMirror. Plain typing, a composition, a
// paste, a drop and a cut come from CodeMirror's own input handling, with its
// user event. Enter, Backspace and Delete come from the keys of qhCmKit, which
// set the undo kind themselves. A word delete gets the textarea's kind.
const CM_INPUT = {
  insertText: { ev: 'input.type' },
  insertCompositionText: { ev: 'input.type.compose' },
  insertFromPaste: { ev: 'input.paste' },
  insertFromDrop: { ev: 'input.drop' },
  deleteByCut: { ev: 'delete.cut' },
  insertLineBreak: { ev: 'input', kind: 'insertLineBreak' },
  insertParagraph: { ev: 'input', kind: 'insertLineBreak' },
  deleteContentBackward: { ev: 'delete.backward', kind: 'back' },
  deleteContentForward: { ev: 'delete.forward', kind: 'fwd' },
};

function cm6Driver(win, container) {
  const host = container.querySelector('.cm-editor');
  const cm = win.__qhCM;
  const view = host && cm ? cm.view.EditorView.findFromDOM(host) : null;
  if (host && !view) throw new Error('QH_EDITOR=cm6: found .cm-editor but no EditorView behind it.');
  const content = view ? view.contentDOM : null;
  const kit = () => win.qhCmKit();
  const clamp = (n) => Math.max(0, Math.min(n, view.state.doc.length));
  // jsdom focuses only elements that it knows as focusable. A browser focuses
  // a contenteditable node, so the driver gives jsdom the hint.
  const focusable = () => { if (!content.hasAttribute('tabindex')) content.setAttribute('tabindex', '-1'); };
  // A probe between the classic key handler (Prec.highest) and CodeMirror's
  // keys. It sees a key only when the classic handler left it alone. On
  // CodeMirror, defaultPrevented cannot tell: CodeMirror's own keys call
  // preventDefault when they move the caret or edit.
  const probe = { ev: null };
  if (view) {
    const { StateEffect, Prec } = cm.state;
    view.dispatch({ effects: StateEffect.appendConfig.of(Prec.high(cm.view.EditorView.domEventHandlers({
      keydown: (e) => { probe.ev = e; return false; },
    }))) });
  }
  const drv = {
    engine: 'cm6',
    view,
    el: content,
    get text() { return view.state.doc.toString(); },
    get sel() { const m = view.state.selection.main; return [m.from, m.to]; },
    get selText() { const m = view.state.selection.main; return view.state.sliceDoc(m.from, m.to); },
    get focused() { return win.document.activeElement === content; },
    focus() { focusable(); view.focus(); },
    blur() { content.blur(); },
    setSel(a, b = a) { view.dispatch({ selection: { anchor: clamp(a), head: clamp(b) } }); },
    caret(a, b = a) { drv.focus(); drv.setSel(a, b); },
    fire(ev) { content.dispatchEvent(ev); return ev; },
    /** A key event. On CodeMirror a key that the classic handler leaves alone
     *  goes on to CodeMirror's keys (Enter, Backspace, arrows), as in a browser. */
    key(key, mods = {}, type = 'keydown') {
      return drv.fire(new win.KeyboardEvent(type, { key, bubbles: true, cancelable: true, ...mods }));
    },
    beforeInput(inputType, data = null) {
      return drv.fire(new win.InputEvent('beforeinput', { inputType, data, bubbles: true, cancelable: true }));
    },
    /** The text changes as CodeMirror changes it for a person's input: one
     *  transaction from the current text to `next`, with the caret after it and
     *  the user event of `inputType`, then an `input` event on the content. */
    input(next, caretAfter, inputType = 'insertText', data = null) {
      const cur = view.state.doc.toString();
      const map = CM_INPUT[inputType] || { ev: 'input', kind: win.qhEditKind(inputType) };
      if (cur !== next) {
        const d = win.qhTextDiff(cur, next);
        const spec = { changes: { from: d.at, to: d.at + d.del.length, insert: d.ins },
          selection: { anchor: Math.min(caretAfter, next.length) }, userEvent: map.ev };
        if (map.kind) spec.annotations = kit().kindAnn.of(map.kind);
        view.dispatch(spec);
      } else {
        drv.setSel(caretAfter);
      }
      content.dispatchEvent(new win.InputEvent('input', { inputType, data, bubbles: true }));
    },
    /** A stale browser text has no CodeMirror equivalent: CodeMirror reads the
     *  DOM itself. A test that needs it is textarea-only. */
    rawText() { throw new Error('rawText has no CodeMirror 6 equivalent. Mark the test textareaOnly.'); },
    selectEvent() { content.dispatchEvent(new win.Event('select', { bubbles: true })); },
    /** An attribute of the editor. `placeholder` is the hint that CodeMirror
     *  draws in an empty editor. */
    attr(name) {
      if (name === 'placeholder') {
        const p = container.querySelector('.cm-placeholder');
        return p ? p.textContent : null;
      }
      return content.getAttribute(name);
    },
    marks(selector) { return Array.from(container.querySelectorAll(selector)); },
    /** The blocker marks. CodeMirror draws them in the text as `mark.qh-issue`. */
    issueMarks() { return drv.marks('.cm-content mark.qh-issue'); },
    lintMarks() { return drv.marks('.cm-content mark.qh-lint'); },
    stopMarks() { return drv.marks('.cm-content .qh-stop'); },
    /** The caret marks, in the text as `mark.qh-pair` and `mark.qh-occ`. */
    caretMarks() { return drv.marks('.cm-content mark.qh-pair, .cm-content mark.qh-occ'); },
    /** True when the classic key handler left key event `ev` alone, so it
     *  went on to CodeMirror's keys (see `probe`). */
    left(ev) { return probe.ev === ev; },
    /** The line numbers that show (CodeMirror adds one hidden spacer). */
    lineNumbers() {
      return drv.marks('.cm-lineNumbers .cm-gutterElement').filter(el => el.style.visibility !== 'hidden');
    },
  };
  return drv;
}

function textareaDriver(win, container) {
  const ta = container.querySelector('textarea');
  const setValue = Object.getOwnPropertyDescriptor(win.HTMLTextAreaElement.prototype, 'value').set;
  const drv = {
    engine: 'textarea',
    /** The node that gets keys and events. */
    el: ta,
    /** The full text of the document. */
    get text() { return ta.value; },
    /** The selection as [start, end]. A caret has start === end. */
    get sel() { return [ta.selectionStart, ta.selectionEnd]; },
    /** The selected text. */
    get selText() { return ta.value.slice(ta.selectionStart, ta.selectionEnd); },
    /** True when the editor has the keyboard focus. */
    get focused() { return win.document.activeElement === ta; },
    focus() { ta.focus(); },
    blur() { ta.blur(); },
    /** Set the selection. No focus change. */
    setSel(a, b = a) { ta.setSelectionRange(a, b); },
    /** Focus the editor, then set the selection. */
    caret(a, b = a) { ta.focus(); ta.setSelectionRange(a, b); },
    /** Send an event to the editor node. Returns the event. */
    fire(ev) { ta.dispatchEvent(ev); return ev; },
    /** Send a key event (default `keydown`) with modifiers. Returns the event,
     *  so the test can read `defaultPrevented`. */
    key(key, mods = {}, type = 'keydown') {
      return drv.fire(new win.KeyboardEvent(type, { key, bubbles: true, cancelable: true, ...mods }));
    },
    /** Send a cancelable `beforeinput` event. Returns the event. */
    beforeInput(inputType, data = null) {
      return drv.fire(new win.InputEvent('beforeinput', { inputType, data, bubbles: true, cancelable: true }));
    },
    /** Change the text as the browser does when a person types: the new text,
     *  the caret after the change, then an `input` event. */
    input(next, caretAfter, inputType = 'insertText', data = null) {
      setValue.call(ta, next);
      ta.setSelectionRange(caretAfter, caretAfter);
      ta.dispatchEvent(new win.InputEvent('input', { inputType, data, bubbles: true }));
    },
    /** Change the text with no caret change and no `input` event (a stale
     *  browser value). */
    rawText(next) { setValue.call(ta, next); },
    /** Send the `select` event that a selection change makes. */
    selectEvent() { ta.dispatchEvent(new win.Event('select', { bubbles: true })); },
    /** Read an attribute of the editor (for example the placeholder hint). */
    attr(name) { return ta.getAttribute(name); },
    /** The marks drawn on the text that match `selector`, in document order. */
    marks(selector) { return Array.from(container.querySelectorAll(selector)); },
    /** The blocker marks (`mark.qh-issue`). The textarea engine draws them in
     *  the `pre.qh-issues` layer under the text. */
    issueMarks() { return drv.marks('pre.qh-issues mark.qh-issue'); },
    /** The code-analysis marks (`mark.qh-lint`). The textarea engine draws
     *  them in the `.qh-lints` layer. */
    lintMarks() { return drv.marks('.qh-lints mark.qh-lint'); },
    /** The snippet and template field marks (`.qh-stop`, the current one has
     *  `is-cur`). The textarea engine draws them in the `.qh-stops` layer. */
    stopMarks() { return drv.marks('.qh-stops .qh-stop'); },
    /** The caret marks (the name and the pair at the caret). The textarea
     *  engine draws them in the `.qh-marks` layer. */
    caretMarks() { return drv.marks('.qh-marks mark'); },
    /** True when the editor's own key handler left key event `ev` alone, so
     *  the key does its normal work. On the textarea: it did not call
     *  preventDefault. */
    left(ev) { return !ev.defaultPrevented; },
  };
  return drv;
}
