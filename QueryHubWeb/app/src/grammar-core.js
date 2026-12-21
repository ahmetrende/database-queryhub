// The keywords that the SQL grammar expects at the end of a text. The grammar
// comes from dt-sql-parser (MIT). grammar-worker.js runs this file in a Web
// Worker, and the tests bundle it with esbuild. Each dialect loads on its
// first use, so a page that never opens the typing list loads none.
const LOADERS = {
  postgres: () => import('dt-sql-parser/dist/parser/postgresql/index.js').then((m) => new m.PostgreSQL()),
  athena: () => import('dt-sql-parser/dist/parser/trino/index.js').then((m) => new m.TrinoSQL()),
};
const parsers = {};
const typeNames = {};

// The engines that have a grammar.
export const GRAMMAR_ENGINES = Object.keys(LOADERS);

// What the parser expects at the end of `text`: the keywords in upper case,
// and the kinds of name (`ctx`: table, column, function ...). An empty `ctx`
// with keywords means that only a keyword can stand there (after IS, after a
// whole condition).
function expectedAtEnd(parser, text) {
  const lines = text.split('\n');
  const at = { lineNumber: lines.length, column: lines[lines.length - 1].length + 1 };
  const s = parser.getSuggestionAtCaretPosition(text, at);
  const kw = s && Array.isArray(s.keywords) ? s.keywords.map((k) => String(k).toUpperCase()) : [];
  const ctx = s && Array.isArray(s.syntax) ? [...new Set(s.syntax.map((x) => String(x.syntaxContextType)))] : [];
  return { kw, ctx };
}

// { kw, types, ctx } for the end of `text`, or null for an engine with no
// grammar. `types` holds the type names of the dialect: the keywords after
// `CAST(a AS`. The editor shows a type name only where a type stands. `ctx`
// holds the kinds of name the grammar expects (expectedAtEnd).
export async function grammarKeywords(engine, text) {
  const load = LOADERS[engine];
  if (!load) return null;
  if (!parsers[engine]) parsers[engine] = load();
  const parser = await parsers[engine];
  if (!typeNames[engine]) typeNames[engine] = expectedAtEnd(parser, 'SELECT CAST(a AS ').kw;
  const end = expectedAtEnd(parser, text);
  return { kw: end.kw, types: typeNames[engine], ctx: end.ctx };
}
