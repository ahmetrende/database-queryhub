-- =============================================================================
-- QueryHub — pgaudit session-audit settings for one bot role.
--
-- WHAT THIS DOES
--   Sets the role-level pgaudit settings of the DBA audit standard on the
--   role named by the psql variable `audit_role`:
--     pgaudit.log           = :pgaudit_log (default: all)
--     pgaudit.log_catalog   = off   (no catalog-only queries from clients)
--     pgaudit.log_parameter = off   (no bind values in the log: they can hold
--                                    passwords or personal data)
--     pgaudit.log_relation  = on    (one log line for each table a statement
--                                    reads or writes)
--
-- WHY
--   The queryhub_* roles run SQL that a person typed in QueryHub. The
--   server default of the standard is `DDL, ROLE`, which does not record reads
--   and writes. The role setting records every statement of these roles.
--   `all` and not `all, -misc`: `misc` also removes MISC_SET, so SET ROLE,
--   VACUUM, REINDEX and LOCK would not be logged.
--
-- HOW IT IS USED
--   Included (\ir) by grant_readonly.sql, grant_readwrite.sql and
--   grant_ddl.sql after the role exists. The caller sets `audit_role`.
--   Optional: -v pgaudit_log=<value> on the psql command line.
--     all    default
--     write  only writes (the admin RDS rule for queryhub_rw)
--     skip   change nothing (test servers and the admin RDS for _ro and _ddl:
--            there the server default `DDL, ROLE` is the standard)
--
-- FAILURE MODE
--   Best effort. If the settings cannot be written (for example on Huawei RDS,
--   where only the platform superuser can set pgaudit.* for a role, or when
--   pgaudit is not loaded), the step prints a WARNING and the script goes on.
--   The role and grants are still provisioned.
-- =============================================================================

\if :{?pgaudit_log}
\else
  \set pgaudit_log all
\endif

SELECT set_config('queryhub.audit_role', :'audit_role', false) AS audit_role,
       set_config('queryhub.pgaudit_log', :'pgaudit_log', false) AS pgaudit_log
\gset qh_

DO $$
DECLARE
    r text := current_setting('queryhub.audit_role');
    v text := current_setting('queryhub.pgaudit_log');
BEGIN
    IF v = 'skip' THEN
        RAISE NOTICE 'pgaudit: skipped for % (server default applies)', r;
        RETURN;
    END IF;
    IF v NOT IN ('all', 'write') THEN
        RAISE EXCEPTION 'pgaudit_log must be all, write or skip, got: %', v;
    END IF;
    BEGIN
        EXECUTE format('ALTER ROLE %I SET pgaudit.log = %L', r, v);
        EXECUTE format('ALTER ROLE %I SET pgaudit.log_catalog = off', r);
        EXECUTE format('ALTER ROLE %I SET pgaudit.log_parameter = off', r);
        EXECUTE format('ALTER ROLE %I SET pgaudit.log_relation = on', r);
        RAISE NOTICE 'pgaudit: % set to %', r, v;
    EXCEPTION WHEN OTHERS THEN
        RAISE WARNING 'pgaudit: settings for % not applied: %. Ask the platform superuser to set them.', r, SQLERRM;
    END;
END $$;
