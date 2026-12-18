-- The bot logins have generic names since 2026-12 (queryhub_*). Two column
-- comments from migration 014 still named the old logins. Set them again with
-- the current names. Idempotent: COMMENT ON replaces the text.

COMMENT ON COLUMN target_servers.username_rw IS
$$RW user (typically queryhub_rw with pg_read_all_data + pg_write_all_data). Used when the user submits a write query (UPDATE/DELETE/INSERT/MERGE/COPY) and has a grant with mode='rw' or 'ddl'. NULL = RW not configured for this target. Write queries get rejected.$$;

COMMENT ON COLUMN target_servers.username_ddl IS
$$DDL user (typically queryhub_ddl with elevated privileges). Used when the user submits a schema/maintenance query (CREATE/ALTER/DROP/TRUNCATE/VACUUM/...) and has a grant with mode='ddl'. NULL = DDL not configured.$$;
