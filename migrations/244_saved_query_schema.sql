-- 244: a saved query keeps the default schema of its tab.
--
-- Without it, a query from a tab with the schema `sales` opened
-- again on the default schema of the server, with no warning. An UPDATE could
-- then reach another table with the same name.
--
-- The dedup index stays as it is (one row per person, SQL, connection and
-- database), so an older build still saves. A repeat save with another schema
-- updates the row.
ALTER TABLE query_favorites ADD COLUMN IF NOT EXISTS default_schema TEXT;

COMMENT ON COLUMN query_favorites.default_schema IS
  'PostgreSQL: the default schema of its editor tab. NULL = the server default.';
