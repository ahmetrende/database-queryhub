// The Web Worker that runs the SQL grammar (grammar-core.js) for the typing
// list. grammar-bridge.js starts it and sends one text at a time.
import { grammarKeywords } from './grammar-core.js';

self.onmessage = async (e) => {
  const { id, engine, text } = e.data || {};
  let out = null;
  try {
    out = await grammarKeywords(engine, String(text || ''));
  } catch {
    out = null;
  }
  self.postMessage({ id, out });
};
