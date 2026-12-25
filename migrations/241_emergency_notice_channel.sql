-- 241: a Slack channel for the notices of emergency mode, next to the DM to
-- every super-admin (emergency_notices.py). Empty = DMs only.
INSERT INTO bot_config (key, value, description) VALUES
('emergency_notice_channel', '',
 'Slack channel id. Each notice of emergency mode goes there too, with the '
 'SQL. The warning before the end goes to the person only. Empty: DMs only.')
ON CONFLICT (key) DO NOTHING;
