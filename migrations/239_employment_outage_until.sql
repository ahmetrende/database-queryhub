-- 239: an end time for a Slack outage that the operator declares.
--
-- The web app asks Slack if a person still works here: at sign-in, at every
-- refresh and before every RW/DDL submit. With no route to Slack, a sign-in
-- and a refresh pass for `web_employment_grace_hours` only, and a write does
-- not pass at all. A long outage then locks everybody out of the web app.
--
-- While this time lies ahead, "Slack cannot answer" passes on the enabled
-- requester or admin row alone. An answer of "gone" still refuses. The value
-- is ISO 8601 with a UTC offset. Empty means no outage. A time more than 72
-- hours ahead is not used, so a forgotten value cannot keep the check off.
INSERT INTO bot_config (key, value, description) VALUES
  ('web_employment_outage_until', '',
   'The end of a Slack outage, as ISO 8601 with an offset, for example '
   '2026-12-23T20:00+03:00. Until that time a web sign-in, a refresh and an '
   'RW/DDL submit pass when Slack cannot answer. Empty = off. A time more '
   'than 72 hours ahead is not used.')
ON CONFLICT (key) DO NOTHING;
