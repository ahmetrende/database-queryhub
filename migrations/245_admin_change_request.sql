-- 245: a change of settings, people, access or roles that a Jr DBA asks for
-- and a super-admin approves (admin_changes.py).
--
-- The row holds one call of one admin route: the method, the path and the
-- body. An approval runs that route as the super-admin. The row gives no
-- right to anybody.
CREATE TABLE IF NOT EXISTS admin_change_request (
    id             bigserial   PRIMARY KEY,
    requester_id   text        NOT NULL,
    requester_name text,
    method         text        NOT NULL,
    path           text        NOT NULL,
    body           jsonb,
    title          text        NOT NULL,
    reason         text        NOT NULL,
    status         text        NOT NULL DEFAULT 'pending',
    created_at     timestamptz NOT NULL DEFAULT NOW(),
    decided_by     text,
    decided_name   text,
    decided_at     timestamptz,
    decision_note  text,
    finished_at    timestamptz,
    error          text,
    posted         jsonb,
    CONSTRAINT admin_change_request_status CHECK (status IN
        ('pending', 'applying', 'applied', 'failed', 'denied', 'withdrawn')),
    CONSTRAINT admin_change_request_other_person CHECK
        (decided_by IS NULL OR decided_by <> requester_id)
);

CREATE INDEX IF NOT EXISTS idx_admin_change_request_requester
    ON admin_change_request (requester_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_admin_change_request_pending
    ON admin_change_request (id) WHERE status = 'pending';

COMMENT ON TABLE admin_change_request IS
    'A change that a Jr DBA asked for. status: pending, applying (the route '
    'runs now), applied, failed (the route refused, see error), denied, '
    'withdrawn. requester_id and decided_by are the ids that audit_log uses.';
COMMENT ON COLUMN admin_change_request.posted IS
    'The Slack messages about this request: [{channel, ts}].';
