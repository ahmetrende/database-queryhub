-- Tab sessions: a super-admin's web editor tab keeps one PostgreSQL
-- connection between its runs, as a desktop client does. A temp table, a SET
-- value or a WITH HOLD cursor of one run is there for the next run in the
-- same tab. Every run still ends with COMMIT or ROLLBACK.
--
-- requests.session_key is the random key of the tab. The web stores it only
-- for a super-admin's PostgreSQL request that runs now. NULL means a run on
-- its own connection, as before. See src/queryhub/tab_session.py.
ALTER TABLE requests
    ADD COLUMN IF NOT EXISTS session_key text;

COMMENT ON COLUMN requests.session_key IS
    'Random key of the web editor tab whose session ran this request (super-admin, PostgreSQL). NULL = own connection.';

INSERT INTO bot_config (key, value, description) VALUES
('tab_session_enabled', 'on',
 'on: a super-admin''s web editor tab keeps one PostgreSQL connection between runs. off: every run opens its own connection.'),
('tab_session_idle_sec', '900',
 'Seconds without a run after which a tab session closes its connection.'),
('tab_session_max_per_person', '3',
 'Most tab sessions one person can have open at the same time. A run over the limit uses its own connection.'),
('tab_session_max_total', '6',
 'Most tab sessions open at the same time in one process. A run over the limit uses its own connection.')
ON CONFLICT (key) DO NOTHING;
