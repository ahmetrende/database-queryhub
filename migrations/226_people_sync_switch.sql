-- The on/off switch of the daily People sync (people_sync.py).
--
-- The daily run reads `people_sync_enabled` first. With 'off' it writes no
-- team change, disables nobody and sends no card. It writes one
-- `people_sync_skipped` audit row. A super-admin turns it on or off in the
-- admin panel (Admin > People sync). A dry run works in both states.

INSERT INTO bot_config (key, value, description) VALUES
  ('people_sync_enabled', 'on',
   'The daily People sync. Off: the run writes nothing and records one skipped audit row.')
ON CONFLICT (key) DO NOTHING;
