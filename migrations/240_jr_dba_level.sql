-- 240: the Jr DBA level, the test servers it is free on, and emergency mode.
--
-- A Jr DBA is a permanent admin with a DDL ceiling and one more column. On a
-- server flagged `free_for_jr` the person works with no approval. On every
-- other server a write waits for a super-admin, except in an emergency
-- session. `src/queryhub/jr_dba.py` holds the rules. This file ships
-- dark: no row has the level, no server has the flag, and the switch is off.

-- 1. The level. The CHECK keeps it on a permanent, DDL-capped admin row, so
--    code that does not read the column sees a capped admin: the stricter
--    reading. `IS NOT DISTINCT FROM`, because a CHECK that gives NULL passes.
ALTER TABLE role_assignment
    ADD COLUMN IF NOT EXISTS level text;

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint
                  WHERE conname = 'role_assignment_level_shape'
                    AND conrelid = 'role_assignment'::regclass) THEN
    ALTER TABLE role_assignment ADD CONSTRAINT role_assignment_level_shape
      CHECK (level IS NULL
             OR (level = 'jr_dba' AND role = 'admin' AND NOT any_tier
                 AND max_tier IS NOT DISTINCT FROM 'ddl'
                 AND valid_until IS NULL));
  END IF;
END $$;

COMMENT ON COLUMN role_assignment.level IS
    'jr_dba = a Jr DBA (jr_dba.py). Only on a permanent admin row with '
    'max_tier ddl. NULL = no level.';

-- 2. The servers where a Jr DBA needs no approval. An explicit flag, not the
--    alias: an alias can move to a production host.
ALTER TABLE target_servers
    ADD COLUMN IF NOT EXISTS free_for_jr boolean NOT NULL DEFAULT FALSE;

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint
                  WHERE conname = 'target_servers_free_for_jr_shape'
                    AND conrelid = 'target_servers'::regclass) THEN
    ALTER TABLE target_servers ADD CONSTRAINT target_servers_free_for_jr_shape
      CHECK (NOT free_for_jr
             OR (NOT super_admin_only
                 AND COALESCE(engine, 'postgres') = 'postgres'));
  END IF;
END $$;

COMMENT ON COLUMN target_servers.free_for_jr IS
    'A Jr DBA works here with no approval and can read every value. Set by a '
    'super-admin after a probe. A change of host, port, engine, '
    'super_ddl_role, username_ddl or super_admin_only clears it.';

CREATE OR REPLACE FUNCTION target_servers_clear_free_for_jr() RETURNS trigger AS $$
BEGIN
    IF (NEW.host, NEW.port, NEW.engine, NEW.super_ddl_role, NEW.username_ddl)
         IS DISTINCT FROM
         (OLD.host, OLD.port, OLD.engine, OLD.super_ddl_role, OLD.username_ddl)
       OR (NEW.super_admin_only AND NOT OLD.super_admin_only) THEN
        NEW.free_for_jr := FALSE;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_clear_free_for_jr ON target_servers;
CREATE TRIGGER trg_clear_free_for_jr
    BEFORE UPDATE ON target_servers
    FOR EACH ROW EXECUTE FUNCTION target_servers_clear_free_for_jr();

-- 3. Emergency mode: production RW and DDL with no approval, for one hour,
--    with a written reason. One extension of one hour, with a new reason.
CREATE TABLE IF NOT EXISTS emergency_session (
    id               bigserial   PRIMARY KEY,
    principal_id     text        NOT NULL,
    principal_name   text,
    reason           text        NOT NULL,
    opened_at        timestamptz NOT NULL DEFAULT NOW(),
    ends_at          timestamptz NOT NULL,
    extended_at      timestamptz,
    extension_reason text,
    warned_at        timestamptz,
    closed_at        timestamptz,
    closed_by        text,
    close_reason     text,
    CONSTRAINT emergency_session_reason CHECK (length(btrim(reason)) >= 20),
    CONSTRAINT emergency_session_extension CHECK (
        (extended_at IS NULL AND extension_reason IS NULL)
        OR (extended_at IS NOT NULL AND extension_reason IS NOT NULL
            AND length(btrim(extension_reason)) >= 20)),
    CONSTRAINT emergency_session_length CHECK (
        ends_at > opened_at
        AND ends_at <= opened_at + CASE WHEN extended_at IS NULL
                                        THEN interval '61 minutes'
                                        ELSE interval '121 minutes' END),
    CONSTRAINT emergency_session_close CHECK (
        (closed_at IS NULL) = (close_reason IS NULL)
        AND (close_reason IS NULL
             OR close_reason IN ('ended', 'person', 'super_admin')))
);

CREATE UNIQUE INDEX IF NOT EXISTS emergency_session_one_open
    ON emergency_session (principal_id) WHERE closed_at IS NULL;

COMMENT ON TABLE emergency_session IS
    'Emergency mode of a Jr DBA. principal_id is the id that requests and '
    'audit_log use (Slack id or local:<name>).';

-- 4. Why a request ran. A record, never the authority: the executor derives
--    the basis again at run time.
ALTER TABLE requests
    ADD COLUMN IF NOT EXISTS emergency_id bigint REFERENCES emergency_session (id),
    ADD COLUMN IF NOT EXISTS jr_basis text,
    ADD COLUMN IF NOT EXISTS unmask_approved_by text;

CREATE INDEX IF NOT EXISTS idx_requests_emergency
    ON requests (emergency_id) WHERE emergency_id IS NOT NULL;

COMMENT ON COLUMN requests.jr_basis IS
    'Why a request of a Jr DBA skipped the wait: test or emergency. NULL = it '
    'waited, or the requester is not a Jr DBA.';
COMMENT ON COLUMN requests.unmask_approved_by IS
    'The super-admin who chose "approve unmasked". A plain approve leaves it '
    'NULL, and the result is masked.';

-- 5. Notices about emergency mode. The row is written in the transaction of
--    the event, so a Slack outage delays a notice and never loses it.
CREATE TABLE IF NOT EXISTS jr_event_outbox (
    id           bigserial   PRIMARY KEY,
    kind         text        NOT NULL,
    principal_id text        NOT NULL,
    session_id   bigint      REFERENCES emergency_session (id),
    request_id   bigint,
    payload      jsonb       NOT NULL DEFAULT '{}'::jsonb,
    created_at   timestamptz NOT NULL DEFAULT NOW(),
    sent_at      timestamptz,
    attempts     int         NOT NULL DEFAULT 0,
    last_error   text
);

CREATE INDEX IF NOT EXISTS idx_jr_event_outbox_pending
    ON jr_event_outbox (id) WHERE sent_at IS NULL;

-- Two processes run the sweep. Each finished request gets one notice.
CREATE UNIQUE INDEX IF NOT EXISTS idx_jr_event_outbox_finished
    ON jr_event_outbox (request_id) WHERE kind = 'run_finished';

-- 6. The `qh` command. Its sign-in marks the session, and each request of the
--    session then has the origin `cli`.
ALTER TABLE web_sessions
    ADD COLUMN IF NOT EXISTS client text;

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint
                  WHERE conname = 'web_sessions_client_known'
                    AND conrelid = 'web_sessions'::regclass) THEN
    ALTER TABLE web_sessions ADD CONSTRAINT web_sessions_client_known
      CHECK (client IS NULL OR client = 'cli');
  END IF;
END $$;

COMMENT ON COLUMN web_sessions.client IS
    'cli = signed in from the qh command. NULL = the web page.';

-- 7. The login roles of a free server, as last seen. A Jr DBA can create one
--    there, and no text rule can read a DO block. `scripts/jr_dba_admin.py
--    check-logins` compares and reports each new one.
CREATE TABLE IF NOT EXISTS jr_login_role_seen (
    target_id     integer     NOT NULL REFERENCES target_servers (id) ON DELETE CASCADE,
    rolname       text        NOT NULL,
    first_seen_at timestamptz NOT NULL DEFAULT NOW(),
    PRIMARY KEY (target_id, rolname)
);

INSERT INTO bot_config (key, value, description) VALUES
('emergency_mode_enabled', 'off',
 'on: a Jr DBA can open an emergency session and run production RW and DDL '
 'for one hour with no approval. off: nobody can open one, and an open '
 'session gives no power.'),
('emergency_max_requests', '100',
 'Most RW and DDL requests in one emergency session.'),
('emergency_max_per_day', '2',
 'Most emergency sessions one person can open in 24 hours.')
ON CONFLICT (key) DO NOTHING;
