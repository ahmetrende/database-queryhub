-- The SQL route of the service door: POST /api/service/v1/sql/try.
--
-- An operator tool on a host sends one SQL change with a service key. QueryHub
-- runs it as the DDL login of the connection, in its admin role, and rolls it
-- back. So the host account needs no database password. docs/AUTH.md section
-- 10.11 has the whole flow.
--
-- One row is one try. A later release applies the SQL of a row, and it reads
-- the text from the row, not from the call. So the SQL that the operator saw
-- is the SQL that runs, and one try allows at most one apply.

CREATE TABLE IF NOT EXISTS service_sql_run (
    id                   BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    service_name         TEXT        NOT NULL,
    service_principal_id BIGINT      NOT NULL,
    target_id            INTEGER     NOT NULL REFERENCES target_servers(id) ON DELETE CASCADE,
    database_name        TEXT        NOT NULL,
    login_role           TEXT        NOT NULL,
    admin_role           TEXT        NOT NULL,
    -- An HMAC of the statements with the master key. A plain hash would let a
    -- reader of this table test guesses for a password in the SQL.
    sql_mac              TEXT        NOT NULL CHECK (sql_mac ~ '^[0-9a-f]{64}$'),
    -- The statements with each password hidden.
    sql_masked           TEXT        NOT NULL,
    -- The statements as sent (a JSON list), encrypted with the master key.
    sql_secret           TEXT,
    -- True when the SQL cannot run in a transaction.
    autocommit           BOOLEAN     NOT NULL,
    -- True when a rollback cannot undo the SQL, so the try did not run it.
    only_shown           BOOLEAN     NOT NULL,
    status               TEXT        NOT NULL DEFAULT 'trying'
        CHECK (status IN ('trying', 'tried', 'try_failed',
                          'running', 'ok', 'failed', 'unknown')),
    result               JSONB,
    created_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    -- The end of the time in which the try allows an apply.
    expires_at           TIMESTAMPTZ,
    used_at              TIMESTAMPTZ,
    finished_at          TIMESTAMPTZ,
    -- The text with the passwords exists only while it can still run.
    CONSTRAINT service_sql_run_secret_check
        CHECK (sql_secret IS NULL OR status IN ('tried', 'running'))
);

CREATE INDEX IF NOT EXISTS idx_service_sql_run_service
    ON service_sql_run (service_name, created_at);

COMMENT ON TABLE service_sql_run IS
    'One row for each SQL try through the service door. sql_secret goes when '
    'the row is used or its hour ends. Rows go after 7 days.';

-- `sql:write` is alone on its key. A key that reads access or sends DMs then
-- never reaches a database.
ALTER TABLE service_principal
    DROP CONSTRAINT IF EXISTS service_principal_scopes_check;
ALTER TABLE service_principal
    ADD CONSTRAINT service_principal_scopes_check
    CHECK (cardinality(scopes) > 0
           AND scopes <@ ARRAY['access:read', 'access:write', 'dm:send', 'sql:write']::text[]
           AND (NOT ('sql:write' = ANY (scopes)) OR cardinality(scopes) = 1));

-- Off by default, and no address is allowed: a deploy opens nothing.
INSERT INTO bot_config (key, value, description) VALUES
  ('service_sql_mode', 'off',
   'SQL through the service door: off, try (run and roll back) or on (also apply).'),
  ('service_sql_allowed_sources', '',
   'The IP addresses or networks that can send SQL to the service door, with commas. Empty allows none.'),
  ('service_sql_max_per_hour', '60',
   'The SQL tries that one service can make in one hour, 1 to 1000. One try allows at most one apply.')
ON CONFLICT (key) DO NOTHING;
