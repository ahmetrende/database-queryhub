-- Seed `super_admin_timeout_max_sec`: the highest statement_timeout that a
-- super-admin may set for one request (SET statement_timeout / lock_timeout).
-- Every other requester keeps query_timeout_sec. The worker budget, the
-- runaway watchdog and the orphan lease give a super-admin request the same
-- extra time (src/queryhub/long_run.py). 0 (no limit) stays refused.
INSERT INTO bot_config (key, value, description) VALUES
('super_admin_timeout_max_sec', '3600',
 'Highest statement_timeout (seconds) a super-admin may SET for one request. Others keep query_timeout_sec.')
ON CONFLICT (key) DO NOTHING;
