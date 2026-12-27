-- The DM route of the service door: POST /api/service/v1/dm.
--
-- A script on a host sends a Slack DM with a service key, so the script no
-- longer needs the bot token. A key with the scope `dm:send` can DM only the
-- Slack user ids in `dm_recipients`. The operator binds them when the operator
-- creates the key. So a stolen key cannot DM another person.
-- docs/AUTH.md section 10 has the whole flow.

ALTER TABLE service_principal
    ADD COLUMN IF NOT EXISTS dm_recipients TEXT[] NOT NULL DEFAULT '{}';

-- The check of migration 227 is a column check, so PostgreSQL named it
-- service_principal_scopes_check.
ALTER TABLE service_principal
    DROP CONSTRAINT IF EXISTS service_principal_scopes_check;
ALTER TABLE service_principal
    ADD CONSTRAINT service_principal_scopes_check
    CHECK (cardinality(scopes) > 0
           AND scopes <@ ARRAY['access:read', 'access:write', 'dm:send']::text[]);

-- A key has recipients exactly when it has `dm:send`, and at most 10 of them.
ALTER TABLE service_principal
    DROP CONSTRAINT IF EXISTS service_principal_dm_recipients_check;
ALTER TABLE service_principal
    ADD CONSTRAINT service_principal_dm_recipients_check
    CHECK ((('dm:send' = ANY (scopes)) = (cardinality(dm_recipients) > 0))
           AND cardinality(dm_recipients) <= 10);

INSERT INTO bot_config (key, value, description) VALUES
  ('service_dm_max_per_hour', '30',
   'The most DMs that one service can send through /api/service/v1/dm in one hour, 1 to 1000.')
ON CONFLICT (key) DO NOTHING;
