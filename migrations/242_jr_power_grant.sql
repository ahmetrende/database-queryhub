-- 242: a power grant for one Jr DBA (jr_dba.py).
--
-- A super-admin gives it to one account, with a reason and an end time. While
-- it is open, the production writes, the schema changes and the unmasked
-- results of that account run with no approval. Each such run sends a notice
-- to every super-admin (emergency_notices.py). The grant gives nothing on the
-- control plane and on a super-admin-only target.
--
-- `scripts/jr_dba_admin.py power` writes and closes the rows.
CREATE TABLE IF NOT EXISTS jr_power_grant (
    id             bigserial   PRIMARY KEY,
    principal_id   text        NOT NULL,
    principal_name text,
    reason         text        NOT NULL,
    granted_by     text        NOT NULL,
    granted_at     timestamptz NOT NULL DEFAULT NOW(),
    ends_at        timestamptz NOT NULL,
    closed_at      timestamptz,
    closed_by      text,
    close_reason   text,
    CONSTRAINT jr_power_grant_has_an_end CHECK (ends_at > granted_at)
);

CREATE UNIQUE INDEX IF NOT EXISTS jr_power_grant_one_open
    ON jr_power_grant (principal_id) WHERE closed_at IS NULL;

COMMENT ON TABLE jr_power_grant IS
    'A power grant of a Jr DBA: no approval for production writes, schema '
    'changes and unmasked results until ends_at. principal_id is the id that '
    'requests and audit_log use (Slack id or local:<name>).';

COMMENT ON COLUMN requests.jr_basis IS
    'Why a request of a Jr DBA skipped the wait: test, emergency or power. '
    'NULL = it waited, or the requester is not a Jr DBA.';

-- The sweep reads the finished requests of a power grant.
CREATE INDEX IF NOT EXISTS idx_requests_jr_power
    ON requests (id) WHERE jr_basis = 'power';
