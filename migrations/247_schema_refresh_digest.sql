-- 247: one daily summary of the schema catalog problems
-- (schema_refresh_digest.py).
--
-- The hourly refresh sent one DM for each connection that stopped, and one
-- more when it recovered. A network problem that stops twelve connections
-- sent twelve DMs. The refresh now sends one summary a day, with the
-- connections in groups by cause.
--
-- recovered_at: when the catalog refreshed again after a problem that a
--               summary showed. NULL when no summary showed the problem.
-- reported_at:  when a summary last showed this row.
ALTER TABLE schema_refresh_health ADD COLUMN IF NOT EXISTS recovered_at timestamptz;
ALTER TABLE schema_refresh_health ADD COLUMN IF NOT EXISTS reported_at  timestamptz;

-- The admins already got a DM for each problem that is open now. Mark those
-- rows as shown, so that the first summary does not call them new.
UPDATE schema_refresh_health
   SET reported_at = alerted_at
 WHERE alerted_at IS NOT NULL
   AND reported_at IS NULL;

-- The hour from which the summary can go. The code reads it with the same
-- default. An install that set the key by hand keeps its value.
INSERT INTO bot_config (key, value, description) VALUES
    ('schema_catalog_digest_hour', '9',
     'Hour of the day, 0 to 23, in the display timezone. From this hour the hourly catalog job sends the admins one summary DM of the connections whose schema catalog stopped or recovered. At most one DM a day. A day with nothing new and nothing fixed sends none.')
ON CONFLICT (key) DO NOTHING;
