-- The write side of the service door (/api/service/v1): a store of answers
-- for the Idempotency-Key header, and two settings. docs/AUTH.md section 10
-- has the whole flow.
--
-- A service sends one Idempotency-Key for each change it asks for. When the
-- same key comes again with the same body, QueryHub sends back the first
-- answer and writes nothing. The same key with another body gets 409
-- idempotency_conflict. Only a successful answer is kept, so a refused call
-- can be sent again, for example by another approver. A row is keyed on the
-- service name, not on the key that signed the call, so a retry after a key
-- rotation still finds it. Rows older than 7 days are removed when a new row
-- is written.

CREATE TABLE IF NOT EXISTS service_idempotency (
    service_name TEXT        NOT NULL,
    idem_key     TEXT        NOT NULL CHECK (char_length(idem_key) BETWEEN 1 AND 128),
    body_sha256  TEXT        NOT NULL CHECK (body_sha256 ~ '^[0-9a-f]{64}$'),
    status       INTEGER     NOT NULL CHECK (status BETWEEN 200 AND 299),
    response     JSONB,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (service_name, idem_key)
);

CREATE INDEX IF NOT EXISTS idx_service_idempotency_created
    ON service_idempotency (created_at);

-- Off by default: a deploy does not let a service write. The operator moves
-- the value through shadow and staging to on.
INSERT INTO bot_config (key, value, description) VALUES
  ('service_access_write', 'off',
   'Writes through the service door: off, shadow (plan only), staging (test connections only) or on.'),
  ('service_write_max_per_hour', '20',
   'Write calls that one service can make in one hour, refused calls included. 1 to 1000.')
ON CONFLICT (key) DO NOTHING;
