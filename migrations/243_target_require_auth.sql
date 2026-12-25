-- 243: let libpq refuse a target that asks for the password in clear text.
--
-- `target_ssl_mode = require` encrypts the link but does not check who
-- answered. A false server on the address of a target can ask for the
-- password in clear text, and libpq sends it. libpq 16 added `require_auth`:
-- the client names the login methods it accepts and ends the connection when
-- the server asks for another one (config.target_ssl_kwargs).
--
-- Seeded so the settings screen shows it. Empty keeps today's behavior:
-- libpq accepts every method.
INSERT INTO bot_config (key, value, description) VALUES
  ('target_require_auth', '',
   'libpq require_auth for every PostgreSQL target: the login methods '
   'QueryHub accepts from the server. scram-sha-256 = SCRAM only. '
   '!password,!md5 = all but a clear-text or MD5 password. Empty: every '
   'method. A target that asks for another method stops connecting.')
ON CONFLICT (key) DO NOTHING;
