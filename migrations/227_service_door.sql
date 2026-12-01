-- The service door (/api/service/v1): a machine identity with a hashed key.
--
-- A service (for example a Slack bot that handles access requests) calls the
-- door with `Authorization: Bearer qhs_<prefix>_<secret>`. QueryHub keeps only
-- the sha256 of the key. The key shows once, when scripts/service_key.py
-- creates it. docs/AUTH.md section 10 has the whole flow.
--
-- One row per key. A service can have two live keys, so that the operator can
-- rotate a key with no gap. The script enforces the limit of two.
--
-- `scopes` holds what the key may do: `access:read` reads access, and
-- `access:write` is for the write routes of a later release. A revoked key
-- stays for the audit trail.

CREATE TABLE IF NOT EXISTS service_principal (
    id           BIGSERIAL PRIMARY KEY,
    name         TEXT        NOT NULL CHECK (name ~ '^[a-z][a-z0-9-]{1,31}$'),
    key_prefix   TEXT        NOT NULL UNIQUE CHECK (key_prefix ~ '^[0-9a-f]{8}$'),
    key_sha256   TEXT        NOT NULL CHECK (key_sha256 ~ '^[0-9a-f]{64}$'),
    scopes       TEXT[]      NOT NULL
                     CHECK (cardinality(scopes) > 0
                            AND scopes <@ ARRAY['access:read', 'access:write']::text[]),
    enabled      BOOLEAN     NOT NULL DEFAULT TRUE,
    created_by   TEXT        NOT NULL,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_used_at TIMESTAMPTZ,
    revoked_at   TIMESTAMPTZ,
    revoked_by   TEXT
);

CREATE INDEX IF NOT EXISTS idx_service_principal_live
    ON service_principal (name) WHERE revoked_at IS NULL;

-- Closed by default: a deploy does not open the door. The operator opens it.
INSERT INTO bot_config (key, value, description) VALUES
  ('service_door_enabled', 'off',
   'The service door /api/service/v1. Off: every call gets 403 service_door_closed.')
ON CONFLICT (key) DO NOTHING;
