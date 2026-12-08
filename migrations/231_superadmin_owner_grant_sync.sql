-- The switch for scripts/sync_superadmin_owner_roles.py.
--
-- The script finds the roles that own a database, a schema, a relation or a
-- function on a target, and that the ddl login cannot SET. A super-admin DDL
-- script that runs SET ROLE to such a role fails. One grant per role fixes it:
-- GRANT <owner> TO <super_ddl_role> WITH INHERIT FALSE, SET TRUE.
--
--   off     the script does nothing.
--   report  the script DMs the admins the missing roles. It changes nothing.
--   apply   the script grants the missing roles, writes an audit_log row and
--           DMs the admins the result.
--
-- A second run changes nothing, and an install that set the key by hand keeps
-- its value.

INSERT INTO bot_config (key, value, description) VALUES
    ('superadmin_owner_grant_sync', 'report',
     'off | report | apply. What scripts/sync_superadmin_owner_roles.py --commit does with owner roles that super-admin DDL cannot SET: nothing, DM the admins the list, or grant them (GRANT <owner> TO <super_ddl_role> WITH INHERIT FALSE, SET TRUE) and DM the result.')
ON CONFLICT (key) DO NOTHING;
