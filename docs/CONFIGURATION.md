# Configuration reference

Rows in the `bot_config` table control almost all of QueryHub's behavior,
not code or env vars. Each row is a `key` / `value` string pair. The app
reads the rows with typed accessors. When a row is absent, the accessor
supplies the default shown below.

- **Runtime-effective:** the app reads every key here on the relevant
  request or loop tick. A changed value takes effect without a restart.
  The one exception is `log_level` (read once at process start). The app
  reads a few keys that set a background thread's cadence (e.g.
  `auth_event_poll_seconds`) when that thread starts.
- **Booleans** accept `on`/`off` (also `1`/`true`/`yes`). The app parses
  integers as-is.
- Set a value with an upsert:

  ```sql
  INSERT INTO bot_config (key, value) VALUES ('max_rows', '5000')
  ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value;
  ```

Keys marked **(Slack)** only matter when the Slack surface is installed.
They are inert in the vanilla (web-only) profile.

## Auto-approve rules

| Key | Default | What it does |
|---|---|---|
| `auto_approve_max_days` | `90` | The most days that an auto-approve rule made in the app can last. Every such rule needs an end date, and the end cannot be later than this many days from now. A whole number from 1 to 365. The System configuration screen refuses 0, an empty value, a negative number and a number above 365. A value outside that range, set with SQL, counts as 90. The limit applies to the Auto-approve screen, a grant that carries auto-approve, a grant on every server with auto-approve, copy access, and the approval of a window request. The database does not enforce it: a row that you insert with SQL with `expires_at` NULL is a rule with no end (OPERATIONS.md §30). Rules that exist keep their end dates. |

An auto-approve rule made in the app is RO or RW, never DDL. This has no setting. A super-admin's own DDL needs no rule: QueryHub auto-approves it at submit.

## Web UI & authentication

| Key | Default | What it does |
|---|---|---|
| `web_auth_slack_enabled` | `on` | Offer Slack SSO on the sign-in screen. **(Slack)** |
| `web_auth_local_enabled` | `off` | Offer built-in username/password login (local accounts). Enable it for the vanilla profile. |
| `web_auth_<id>_enabled` | `on` | Offer the external OIDC provider `<id>`. There is one row per provider that you configured through `OIDC_<ID>_*` in the environment (see AUTH.md §1.1). The default is on, because the deliberate act is to set the secrets. This switch disables a working provider. |
| `web_auth_<id>_label` | `""` | Button text for that provider. If it is empty, the button uses `OIDC_<ID>_LABEL`, then `Sign in with SSO`. |
| `web_local_login_max_failures` | `5` | Failed local-login attempts (per username and per IP) that the app tolerates inside the window, before a 429 lockout. |
| `web_local_login_window_minutes` | `15` | Sliding window for the failure counter. The lock ends as the failures leave the window. |
| `web_slack_team_id` | `""` | The Slack workspace (team id, `T…`) that a Slack sign-in must come from. Empty = the bot's own workspace, found with `auth.test`. If the app can establish neither, it refuses the sign-in. So an install that runs Slack sign-in without the bot must set this key. **(Slack)** |
| `web_allowed_email_domain` | `""` | One email domain, such as `example.com`. It is not a list. QueryHub accepts a Slack SSO or external-OIDC login only for an address in this domain. Empty = no domain gate for those logins. The identity assertion from a trusted portal (AUTH.md §1.2) also reads this key. For the assertion, the key is **required** and fails closed: while the key is empty, QueryHub refuses every assertion with `no_domain`. |
| `people_directory_other_domains` | `hide` | `hide` or `show`. The person picker finds people in the Slack directory. With `hide`, people whose email is outside `web_allowed_email_domain` are left out, and the picker says how many. With `show`, they show with a red chip. People already in QueryHub always show. |
| `web_own_ui_super_admin_only` | `off` | `on` = only a super-admin can sign in to the QueryHub web UI (Slack, SSO or local account). Sessions of other people end at once. A signed portal request (AUTH.md §1.2) is not affected. Slack has its own switch, `slack_own_ui_super_admin_only`. `off` = every enabled requester can sign in. Turn it on only after the portal is live. |
| `web_own_ui_allowed_users` | empty | Comma-separated ids (a Slack user id, or `local:<username>`) that may use the web UI sign-in while `web_own_ui_super_admin_only` is `on`, beside the super-admins. Empty = only super-admins. No effect while the switch is `off`. |
| `slack_own_ui_super_admin_only` | `off` | `on` = only a super-admin and the people on `slack_own_ui_allowed_users` can use `/sql` in Slack: the modal, every subcommand, a modal submit and "submit again". Everyone else gets a notice with a link to `web_portal_url`. Approval buttons, result messages and ratings stay open. |
| `slack_own_ui_allowed_users` | empty | Comma-separated Slack user ids that can use `/sql` while `slack_own_ui_super_admin_only` is `on`, beside the super-admins. |
| `web_portal_url` | empty | Absolute http(s) address of the portal. A person that the web UI refuses (`web_own_ui_super_admin_only`) lands on `/portal-redirect`. That page links here and sends them here after 5 seconds. Empty = the page shows no link. |
| `auth_session_retention_days` | `7` | The app deletes expired/revoked login sessions (`web_sessions`) after this many days. Nothing deleted them before, so the table grew with every sign-in. |
| `auth_outbox_retention_days` | `14` | The app deletes processed authorization-change outbox rows after this many days. |
| `idp_assertion_enabled` | `off` | Accept identity assertions from a trusted portal (AUTH.md §1.2). Every `idp_*` setting below is inert while this is off. |
| `idp_issuer` / `idp_audience` | `idp` / `queryhub` | The `iss` and `aud` that an assertion must carry. |
| `idp_public_keys` | `{}` | JSON object mapping `kid` to the portal's Ed25519 public key (PEM). Empty = no assertion verifies. |
| `idp_sync_principal` | `""` | The one principal allowed to call the reconcile and the notification outbox routes, through an assertion. Empty = nobody. |
| `idp_sync_max_disable` | `5` | The most requesters that one portal sync may disable before a super-admin must approve it (AUTH.md §1.2). A run over the limit changes nothing and answers 409. It also sends every super-admin an approve / reject card. `0` = every disabling run needs approval. |
| `idp_clock_skew_seconds` | `10` | Clock disagreement that the app tolerates between the portal and this host, on an assertion's `iat` and `exp` (0-60). |
| `idp_outbox_enabled` | `off` | Write `notification_outbox` rows for the portal (AUTH.md §1.3): one per pending SQL request, and one per new or decided access or window request. Keep it off until the portal polls the outbox and has a template for each event. |
| `idp_group_sync_enabled` | `off` | `on` = at each login through an external OIDC provider, add the person to the teams mapped to their SSO groups (`team_idp_groups`) and remove the memberships that the sync added before when the group is gone. Manual memberships are never touched. The provider must send a `groups` claim (AUTH.md §1.1, "Team sync from company-SSO groups"). Migration 222 seeds it. |
| `idp_outbox_retention_days` | `7` | The daily cleanup deletes `notification_outbox` rows older than this, processed or not. |
| `web_refresh_grace_seconds` | `30` | How long a just-rotated refresh token still works. With it, the app does not treat two tabs that refresh at once as token theft. 0 = strict single-use. |
| `control_plane_target_ids` | *(auto)* | Comma-separated target ids that reach the bot's own metadata DB. Nobody can ever grant them. Empty = detect them from the configured BOT_DB_* connection. |
| `web_base_url` | `http://localhost:8080` | External origin for OAuth redirects and links. Override it per process with the `WEB_BASE_URL` env var. |
| `web_cookie_secure` | `auto` | Set the `Secure` flag on session cookies. `auto` derives it from `web_base_url`: `https` means Secure. `on`/`off` override in either direction. Use `off` only when TLS ends at a proxy and the app itself is reached over plain HTTP. |
| `web_trusted_proxy` | `off` | Trust `X-Forwarded-For` for the client IP. Keep it **off** unless the app sits behind a proxy that you control. Otherwise a client can forge the address that the audit log records. |
| `web_trusted_proxy_hops` | `1` | How many proxies sit in front, when `web_trusted_proxy` is on. The app reads the client address that many entries from the **right** of `X-Forwarded-For`. The reason: each proxy appends an entry, and only the rightmost entries come from infrastructure that you control. `1` = a single proxy. `2` = proxy behind proxy. |
| `web_access_token_minutes` | `20` | Lifetime of the short access JWT. |
| `web_refresh_token_hours` | `12` | Lifetime of the refresh token (the session's outer bound). |
| `web_employment_grace_hours` | `2` | When Slack cannot answer users.info, a sign-in or refresh still passes if Slack called the person active within this many hours. An RW/DDL submit always needs a live answer. `0` = no grace. |
| `web_employment_outage_until` | empty | The end of a Slack outage that the operator declares. Write ISO 8601 with an offset, for example `2026-12-23T20:00+03:00`. Until that time, a sign-in, a refresh and an RW/DDL submit pass when Slack cannot answer. The enabled requester or admin row is then the whole check. An answer of "gone" still refuses. Each write that passes leaves an `employment_outage_pass` audit row. Empty = off. A time more than 72 hours ahead is not used. |
| `web_display_timezone` | `UTC` | Zone the UI formats every timestamp in (the DB always stores UTC). |
| `awssm_cache_ttl_seconds` | `60` | How long the app holds a secret fetched from AWS Secrets Manager in memory. Longer means fewer API calls. Shorter reacts faster to a rotation. The app uses it only when a target's secrets provider is `awssm`. |
| `web_metrics_enabled` | `off` | Serve `GET /metrics` in Prometheus text format: queue depth and age, request totals, approval/execution time, fleet and grant counts, kill switch, auth-event outbox backlog. While it is `off`, the route answers **404**, not 403. A 403 tells a caller that the endpoint exists. |
| `web_metrics_token` | `""` | Bearer token for `GET /metrics`, for scrapers that cannot hold a session cookie. Empty means that the route requires an **admin session** instead. So if you enable the endpoint and set no token, the endpoint stays unpublished. The app compares the token in constant time. |
| `web_org_label` | `QueryHub` | Org name shown in the nav (cosmetic). |
| `workspace_sync_enabled` | `on` | Keep each person's web workspace (open tabs) and UI preferences on the server, in `user_workspaces`. Then they follow the person to another browser. `off` = `GET /api/me/workspace/{kind}` answers `{enabled: false}` and a save answers 404 `disabled`. The browser then keeps them locally only. A person can still delete their stored copy. Migration 221 seeds it. |
| `workspace_max_kb` | `512` | The largest workspace or preferences document that one person can store, in KB of JSON text. A larger save answers 413. Migration 221 seeds it. |

### Environment variables (not `bot_config`)

A few settings cannot live in `bot_config`. To read `bot_config`, the app
needs the database connection that they configure:

| Env var | Default | Meaning |
| --- | --- | --- |
| `QH_DB_POOL_MIN` | `1` | Minimum metadata connections held open. |
| `QH_DB_POOL_MAX` | `10` | Maximum metadata connections. Raise it if web latency climbs while the target databases are idle. That pattern means that request threads queue for a metadata connection. Every web route is synchronous, so uvicorn's threadpool (40 by default) is the upstream ceiling. |
| `BOT_DB_SSLMODE` | *(unset)* | libpq `sslmode` for the metadata DB and the inventory DB on the same server. Unset keeps libpq's default (`prefer`). `verify-full` needs `BOT_DB_SSLROOTCERT`. |
| `BOT_DB_SSLROOTCERT` | *(unset)* | CA file for `BOT_DB_SSLMODE`. Do not use libpq's `PGSSLROOTCERT` instead. libpq applies it to target connections too, and a root file turns their `require` into `verify-ca` against the wrong CA. |
| `QH_WEB_STATIC_DIR` | *(unset)* | Serve the frontend from this directory instead of `QueryHubWeb/app/dist`. |
| `QH_RESULTS_DIR` | `/var/lib/queryhub/results` | Directory for result files (CSV, XLSX, ZIP). The image sets `/var/lib/queryhub/results`. `scripts/cleanup_old_results.py` reads the same variable. |
| `QH_IMPORTS_DIR` | `/var/lib/queryhub/imports` | Directory for uploaded CSV files that wait for their import. The image sets `/var/lib/queryhub/imports`. |
| `QH_EXEC_ISOLATION` | *(unset)* | `process` or `thread`. Fixes the mode of `exec_isolation` for this process and wins over the `bot_config` key. The test suite sets `thread`. |
| `QH_HEALTH_PORT` | *(unset)* | Starts a `/healthz` endpoint on this port in the Slack bot process. It answers 503 when the scheduler or the auth-event thread is not running. The Helm chart sets it (`deploy/KUBERNETES.md`). |
| `QH_STALL_SEC` | `30` | Seconds without a heartbeat before the freeze watchdog dumps the stack of each thread and DMs the admins (OPERATIONS.md §34). Both processes read it. |
| `WATCHDOG_USEC`, `WATCHDOG_PID`, `NOTIFY_SOCKET` | *(set by systemd)* | systemd sets them when the unit has `WatchdogSec=` and `NotifyAccess=`. Do not set them by hand. The freeze watchdog then pings systemd (OPERATIONS.md §34). |
| `BOT_DB_MIGRATOR_USER`, `BOT_DB_MIGRATOR_PASSWORD`, `BOT_DB_OWNER_ROLE` | *(unset)* | For `scripts/apply_migrations.py`, after the metadata roles are split (OPERATIONS.md §28). The script connects as the migrator and runs `SET ROLE` to the owner. Do not put these variables in the services' environment. |
| `QH_BUILD_SHA`, `QH_BUILD_VERSION` | *(unset)* | Build identity for the build stamp when there is no `.git` to ask, as in the container image. The release workflow sets both. |
| `QH_IMAGE_DIGEST` | *(unset)* | Shown in the build stamp and the startup log line. Set it where the image runs, from `docker inspect`: the image cannot know its own digest. |
| `WEB_SESSION_SECRET` | *(unset)* | Session signing key. If it is unset, the app derives one from the master key, which is the right default. An override shorter than 32 bytes stops the web process at startup. |
| `QH_SECRETS_PLAINTEXT_FALLBACK` | *(unset)* | `1` lets a process start from the plaintext environment when `secrets.enc` exists but is unreadable. Without it, that case is fatal. Use it only for the move to the encrypted file. |
| `WEB_BASE_URL` | *(unset)* | Per-process override for `web_base_url`, for a second instance on the same database. |
| `LOG_LEVEL` | `INFO` | Root log level. The app reads it once at process start, so a change needs a restart. |
| `LOG_FORMAT` | `text` | `json` emits one JSON object per line for a log pipeline: `timestamp`/`level`/`logger`/`message`, plus any `extra=` fields and a single-line `exception`. `text` stays human-readable for `journalctl`. The app also reads it once at start. |
| `WEB_BIND` | `0.0.0.0` | Address that the web process (`python -m queryhub.web`) listens on. |
| `WEB_PORT` | `8080` | Port that the web process listens on. |
| `WEB_SSL_CERTFILE`, `WEB_SSL_KEYFILE` | *(unset)* | Certificate and key for the TLS of the web process itself. While they are unset, it serves plain HTTP. `scripts/install.sh` sets them when it generates a certificate. |
| `SLACK_CLIENT_ID`, `SLACK_CLIENT_SECRET` | *(unset)* | Credentials of the Slack app for "Sign in with Slack" on the web process. Set them only in the environment of the web process. The Slack bot process removes them at startup, because Bolt switches to OAuth mode when it sees them and the bot then fails to authorize. |

An invalid or out-of-range pool value logs a warning, and the app uses the
default instead of stopping the process.
| `web_result_max_rows` | `1000` | Max rows the web result grid pages through. |
| `web_result_to_slack` | `false` | Global default: also deliver every non-Slack result to Slack. A requester can choose this for one request with the "Also send the result to Slack" box (`resultToSlack` in `POST /api/queries` and `/api/queries/batch`). **(Slack)** |
| `web_repo_slug` | `""` | `owner/repo` to turn changelog commit SHAs into GitHub links. Empty = plain SHAs. |
| `web_changelog_path` | `""` | Path to an external changelog JSON that feeds the in-app What's-new page. |
| `web_max_tables_per_db` | `2000` | Maximum tables that one database adds to the `/connections` payload. Beyond this, the app truncates the list and flags it. Raise it if a database really has more. |
| `draft_request_max_open` | `50` | Maximum reserved but unsubmitted draft requests per user. At the cap, the app removes the oldest drafts of that user instead of refusing a new query tab. |
| `draft_request_ttl_hours` | `24` | Remove a draft request (the id that an opened query tab reserves) when nobody submitted it within this many hours. `0` disables the cleanup. |


> **Adding a key.** Seed it in a migration with its code default and a
> description. `GET /admin/config` builds the admin UI from the rows in
> `bot_config`. So an operator cannot see or change a key that only the code
> reads, although the key exists. `tests/test_config_keys_seeded.py` fails
> the build if the code reads a key that no migration seeds. Migration 079 is
> the pattern to copy.

## AI assistant

The AI assistant of the web editor. It is off until an admin turns it on and
the default provider has an API key. The providers and their keys live in the
`ai_providers` table, not here. See `docs/AI.md`. The app reads every key below
on each call, so a change needs no restart.

| Key | Default | What it does |
|---|---|---|
| `ai_enabled` | `off` | The switch. `on` = the editor shows the assistant, when the default provider has a key and a model. |
| `ai_default_provider` | empty | The `ai_providers.id` that the assistant uses when the user does not choose one. |
| `ai_default_model` | empty | The default model. Empty = the first model of the default provider. |
| `ai_user_model_choice` | `off` | `on` = a user can choose any enabled provider and model. `off` = everyone uses the default. |
| `ai_effort` | empty | The effort for Anthropic models: `low`, `medium`, `high`, `xhigh` or `max`. Empty = the model default. |
| `ai_instructions` | empty | Extra instructions for each call, for example house SQL style. At most 8,000 characters. |
| `ai_max_calls_per_hour` | `30` | Calls per user per hour, 1 to 1,000. |
| `ai_timeout_sec` | `180` | Seconds for one call with all its schema lookups, 10 to 600. |
| `ai_schema_max_tables` | `200` | Table names in the first message of a call, 0 to 300. The model can look up more. |

## Service door

The service door lets a service read and change access with a service key, at
`/api/service/v1`. See `docs/AUTH.md` section 10. The door is off until an
operator turns it on. The app reads each key below on each call, so a change
needs no restart.

| Key | Default | What it does |
|---|---|---|
| `service_door_enabled` | `off` | The switch. `on` = the door accepts calls with a valid service key. `off` = each call gets 403 `service_door_closed`. An unknown value reads as `off`. |
| `service_access_write` | `off` | The writes. `off` = 403 `service_write_disabled`. `shadow` = check and plan, change nothing. `staging` = change access on staging connections only. `on` = change access. An unknown value reads as `off`. AUTH.md §10.7. |
| `service_write_max_per_hour` | `20` | The write calls that one service can make in one hour, refused calls included, 1 to 1000. Above it: 429 `rate_limited`. Any other value reads as 20. |
| `service_dm_max_per_hour` | `30` | The DMs that one service can send with `POST /dm` in one hour, 1 to 1000. Above it: 429 `rate_limited`. AUTH.md §10.10. |
| `service_sql_mode` | `off` | SQL with a `sql:write` key. `off` = 403 `service_sql_disabled`. `try` = run the SQL and roll it back. `on` = also apply the SQL of an open try. An unknown value reads as `off`. AUTH.md §10.11. |
| `service_sql_allowed_sources` | empty | The IP addresses or networks that can send SQL, with commas. Empty allows none. QueryHub compares the address of the TCP connection and does not read `X-Forwarded-For`. |
| `service_sql_max_per_hour` | `60` | The SQL tries that one service can make in one hour, 1 to 1000. Above it: 429 `rate_limited`. One try allows at most one apply. Any other value reads as 60. |

## MCP door (Claude Code)

The MCP door lets a person use QueryHub from Claude Code, through the portal.
Claude Code connects to the portal, and the portal calls `POST /mcp` with its
identity assertion. See `docs/MCP.md`. The door is off until an operator turns
it on. The app reads every key below on each call, so a change needs no
restart.

| Key | Default | What it does |
|---|---|---|
| `mcp_door_enabled` | `off` | The switch. `on` = the door accepts tool calls from the portal. `off` = the door refuses every call. The old stdio server read `mcp_enabled`. QueryHub reads that key no more, so an install where it is `on` still gets a closed door. |
| `mcp_max_tier` | `ro` | The highest tier a program may submit through the door: `ro`, `rw` or `ddl`. An unknown value reads as `ro`. A person always approves an RW or DDL request from MCP. Waivers and super-admin self-approval do not apply. |
| `mcp_result_mode` | `metadata_only` | What a program may read of a result. `metadata_only` = the status, the row count and the column names, and no row. The person opens the result in the web UI. `masked_rows` = the masked rows too. The rows then reach the model. An unknown value reads as `metadata_only`. |
| `mcp_portal_url` | `""` | The address of QueryHub in the portal, such as `https://portal.example.com/queryhub`. Every request from Claude comes back with the link `<address>?request=<id>`. Empty or not an absolute http(s) address = no link. |
| `mcp_rate_limit_per_minute` | `60` | How many tool calls one person may make in one minute. More calls get `rate_limited`. |

## Query execution, safety & limits

| Key | Default | What it does |
|---|---|---|
| `kill_switch` | `off` | Master stop: reject all new submissions. It also refuses every approval that runs a request: the web decision, the web batch approve, the web batch decision, the Slack Approve button, "Approve all remaining" and the approval of a CSV import. The web answers HTTP 409 with the code `kill_switch_on`, and Slack sends an ephemeral message. Both say "Kill switch is on. Resume queries first." A deny and a request for changes still work. The web app turns the approve buttons off. When an admin sets it `on` from the web or with `/sql kill on`, QueryHub sets the switch first, then cancels every running read-only query. Writes and DDL continue to run. The `kill_switch_set` audit row records the message. A `kill_switch_cancelled` row after it records `cancelledCount`. A direct SQL update cancels nothing. `GET /api/admin/kill/history` lists the pauses. |
| `kill_switch_message` | _(notice)_ | Message shown while the kill switch is on. |
| `catalog_refresh_after_ddl` | `on` | After a DDL request completes, refresh the schema catalog of its target and database in a background thread, with the RO credential. The tree, the suggestions and the hover then show a new table without the wait for the hourly run. `off` leaves the hourly run as the only refresh. Migration 215 seeds it. |
| `schema_catalog_digest_hour` | `9` | Hour of the day, 0 to 23, in the display timezone. From this hour the hourly catalog job sends the admins one summary DM of the connections whose schema catalog stopped or recovered. The summary has one line for each cause. It goes at most once a day. A day with nothing new and nothing fixed sends none. |
| `query_timeout_sec` | `300` | Statement timeout for an executing query. |
| `execution_lease_sec` | `900` | How long a claimed execution lease lasts before the app considers it stale. |
| `exec_isolation` | `process` | Where an approved request runs. `process`: in its own worker process, so one heavy result cannot freeze the bot or the web (docs/OPERATIONS.md §35). `thread`: in a thread of the process, as before. The env var `QH_EXEC_ISOLATION` wins over this key. |
| `exec_job_budget_sec` | `600` | Time budget of one request in a worker process: query, result file and delivery. The parent kills a worker that runs longer, stops its backend and fails the request. At least 60 s, at most `execution_lease_sec` minus 60 s. |
| `exec_max_running_per_person` | `2` | How many requests of one person run at the same time in one process. More wait in order and stay `approved`. Fleet runs have their own limit (`fleet_max_parallel`). `0` turns the cap off. |
| `execution_runaway_sec` | `420` | Wall-clock seconds after which an `executing` request counts as a runaway. The watchdog cancels its backend. If the cancel does not land, it terminates the backend and fails the request. This limit is separate from `execution_lease_sec`, which tracks process liveness. A backend that blocks while it writes to a slow client honours neither `statement_timeout` nor a cancel. `0` disables the watchdog. |
| `cancel_escalate_sec` | `5` | Seconds to wait for `pg_cancel_backend` to take effect. After that, the app escalates to `pg_terminate_backend`. A backend that blocks in `Client/ClientWrite` never processes a cancel, so without the escalation a cancel would do nothing. |
| `max_rows` | `1000` | Row cap on a delivered result set (Slack path). |
| `sql_audit_comment` | `off` | Put `/* queryhub (<origin>) req_id=<id> by=<email> */` in front of each statement that QueryHub sends to a target, including the pre-flight `EXPLAIN`. Use it when an audit log keeps the statement text but not `application_name`. `requests.query` does not change. On SQL Server, a procedure, function, view or trigger statement gets the comment in its own batch. The stored definition then does not hold the comment. ClickHouse gets it in the text only, because its read-only login refuses `log_comment`. Athena gets no comment. |
| `super_admin_max_rows` | `0` | Row-cap **floor** for super-admins, applied as `max(derived, this)`. `0` = inert. It can never lower anyone's cap. |
| `super_admin_max_mb` | `0` | Size-cap **floor** in MB for super-admins. The app applies it after `csv_size_mb_ceiling`, which it outranks. `0` = inert. The key exists because the size cap is otherwise *derived* from the row cap (`csv_size_mb × rows / max_rows`, trimmed by the ceiling). So bytes were not expressible on their own, and a ceiling only ever trims. |
| `super_admin_timeout_max_sec` | `3600` | Highest `statement_timeout` or `lock_timeout` that a super-admin can `SET` for one request. Other people keep `query_timeout_sec`. The worker budget, the runaway watchdog and the orphan lease give a super-admin request the same extra time. `0` (no limit) stays refused. |
| `tab_session_enabled` | `on` | `on`: a super-admin's web editor tab keeps one PostgreSQL connection between runs. A temp table, a `SET` value or a `WITH HOLD` cursor stays for the next run in the same tab. Every run still ends with `COMMIT` or `ROLLBACK`. `off`: every run opens its own connection. |
| `tab_session_idle_sec` | `900` | Seconds without a run after which a tab session closes its connection. |
| `tab_session_max_per_person` | `3` | Most tab sessions that one person can have open at the same time. A run over the limit uses its own connection. |
| `tab_session_max_total` | `6` | Most tab sessions open at the same time in one process. A run over the limit uses its own connection. |
| `max_open_requests_per_user` | `5` | Max simultaneously pending requests one user may have. |
| `min_query_length` | `6` | Reject trivially short queries. |
| `ast_safety_enabled` | `on` | Run the sqlglot AST safety second pass (in addition to the leading-keyword allow-list). |
| `set_allowed_params` | `""` | Comma list of `SET LOCAL` parameters that a query may set. The app verifies the type/range of each value. Empty = none. |
| `query_plan_logging` | `off` | Log EXPLAIN plans of executed queries. |
| `risk_high_cost` | `50000` | EXPLAIN total cost above which the app flags a submit as high-risk. |
| `risk_seq_scan_rows` | `100000` | Estimated seq-scan rows above which the app flags a submit. |
| `<engine>_blocked_functions` | `""` | Comma-separated function names that a read-only engine refuses, e.g. `clickhouse_blocked_functions`. They add to the functions that the code already refuses, and they cannot re-allow any of them. |

## Pre-flight & EXPLAIN

| Key | Default | What it does |
|---|---|---|
| `pre_flight_explain` | `on` | Run EXPLAIN at submit time. It refuses a mistake in a single read-only statement and adds a cost/risk hint. |
| `pre_flight_validate_scripts` | `on` | At submit time, plan every statement of a write request and of a multi-statement script with EXPLAIN, in one read-only transaction. Nothing runs. QueryHub refuses a mistake before an approver sees it. Needs `pre_flight_explain` on. PostgreSQL only. Set `off` to check one read-only statement only. |
| `explain_inline_plan` | `on` | Deliver a lone `EXPLAIN` as an inline code block. Either way, the app also stores the plan as a one-column result file, so a non-Slack client has something to read. |
| `explain_max_chars` | `11000` | Truncate the inline code block to this many characters (a Slack message limit). The stored file keeps the whole plan. |
| `allow_explain_analyze` | `off` | Permit `EXPLAIN (ANALYZE)`, which actually executes the query. |

## PII masking

| Key | Default | What it does |
|---|---|---|
| `pii_masking_enabled` | `on` | Mask columns flagged as PII in delivered results. Keep it on. |
| `pii_region` | `generic` | Content-detector pack. `generic` is country-neutral: email, card number with a Luhn checksum, IBAN for every ISO 13616 country, E.164 phone. `tr` adds the Turkish national id and tax number. Each one matches **any** 11/10-digit run, and only a national checksum separates it from ordinary numbers. So where the pack does not apply, it would mangle roughly a tenth of arbitrary 10-digit values. Set it to the region that you actually operate in. |

## Approvals, auto-approve & RO burst

| Key | Default | What it does |
|---|---|---|
| `fingerprint_cache_enabled` | `on` | Auto-approve a re-submission that is identical to a previously approved query. This does not apply on an Athena target, unless the target allows auto-approve (see "Amazon Athena targets"). |
| `fingerprint_cache_ttl_days` | `30` | How long a fingerprint stays eligible for auto-approve. |
| `approval_cache_canonical` | `on` | Layer 1 of the approval cache. A RO re-submission that differs only in form also auto-approves. The form includes comments, name case, IN-list length and table aliases. It also includes the order and aliases of the SELECT list and the outer ORDER BY. The order of AND and OR operands and of inner joins is part of it too. Needs `fingerprint_cache_enabled`. |
| `approval_cache_footprint` | `shadow` | Layer 2 of the approval cache: `off`, `shadow` or `on`. Earlier completed requests of the same person, target, database and schema can cover a RO query. They must read each of its columns at the same use or a higher one (raw > aggregate > filter). The query must be a plain SELECT, and its pre-flight hint must have no warning. `shadow` only records the match in `requests.approval_shadow`, and the request waits for an admin. `on` auto-approves it. |
| `require_justification` | `false` | Require a justification note on every submission. |
| `max_open_access_requests_per_user` | `5` | Cap on pending target-access requests per user. |
| `pending_expiry_enabled` | `off` | When on, `scripts/expire_stale_pending.py --commit` cancels a request that stays pending longer than `pending_expiry_hours`. The web then shows `expiresAt` on a pending request. |
| `pending_expiry_hours` | `24` | How long a request can stay pending before the expiry job can cancel it. `expiresAt` is the submit time plus these hours. |
| `request_access_list_enabled` | `off` | Show the list of connections in the request-access forms (Slack, QueryHub Web, IdP panel). `off` hides it. The requester types the server and the database, and an admin matches the text. |
| `ro_burst_threshold` | `3` | Read-only submissions within the window that trigger the RO-window nudge. |
| `ro_burst_window_min` | `10` | The RO-burst detection window (minutes). |
| `ro_window_minutes` | `60` | Length of a granted read-only auto-approve window. |
| `auto_approve_rw_requests` | `off` | `on` = a person who holds RW on a database can ask for an auto-approve window that covers writes (`POST /api/auto-approve-requests` with `tier: "RW"`). Every window has an end time. A window for DDL is never possible. On a production connection (`targets.environment`: an alias without `test`, `stage` or `staging`), only a super-admin decides a RW window. `off` = QueryHub refuses a RW window request with 403, and an admin cannot approve a pending one. Migration 150. |
| `auto_approve_feed_channel` | `""` | Slack channel that receives an auto-approve FYI feed. **(Slack)** |
| `access_grant_default_days` | `90` | The days that a new grant lasts when an approver approves an access request and picks no other end. A whole number from 1 to 365. The System configuration screen refuses 0, an empty value, a negative number and a number above 365. A value outside that range, set with SQL, counts as 90. The web approval can send `expiresAt` for another end, or `noEnd: true` for a grant with no end. The Slack Approve button takes the default. `GET /api/admin/endpoint-requests` returns the value as `accessDefaultDays`. Grants that exist keep their end dates, and an approval that merges into an active grant of the same tier keeps that grant's end. A grant from the Grants screen is not affected. |
| `access_model_v2` | `off` | Resolve authorization from the nine-table model instead of the team tables. Turn it on only when the access snapshot comparison is empty. |

## Batch, scheduling & CSV import

| Key | Default | What it does |
|---|---|---|
| `batch_enabled` | `off` | Allow multi-query batch submissions (one approval round). |
| `batch_max_items` | `5` | Max queries in a batch. |
| `fleet_max_parallel` | `2` | Max items of one fleet run that run at the same time. The code keeps it between 1 and 3, so one of the 4 executor workers stays free. A run that stops at the first failure runs one item at a time. |
| `fleet_max_targets` | `50` | Max (target, database) pairs in one fleet run. A fleet run sends one SQL text to many databases as one bundle with one approval. |
| `max_schedule_days` | `7` | How far ahead a requester may schedule a query. |
| `csv_import_enabled` | `off` | Allow CSV → table imports. |
| `csv_size_mb` | `10` | Default result CSV size cap. |
| `csv_size_mb_ceiling` | `100` | Hard ceiling that the size cap can scale to for large results. |
| `max_result_sets` | `20` | Most tables that one SQL Server statement can produce. A statement sends more than one result set when, for example, a trigger returns rows. Each set is masked and capped like a normal result, and the sets of one statement share one size cap. Later sets are read and dropped, and the Messages tab says how many. Migration 220 seeds it. |
| `result_export_max_rows` | `100000` | Most rows that a JSON, Markdown or SQL INSERT download can hold. A bigger result answers 413 and the person downloads the CSV. |
| `import_max_mb` | `50` | Max uploaded CSV size. |
| `import_max_rows` | `100000` | Max rows per CSV import. |
| `import_timeout_sec` | `600` | CSV import timeout. |

## Ratings

| Key | Default | What it does |
|---|---|---|
| `rating_enabled` | `on` | Prompt for a 1–5 rating after a request reaches a terminal state. **(Slack)** |

## Slack surface (inert in the vanilla profile)

| Key | Default | What it does |
|---|---|---|
| `bot_display_name` | `""` | Override the bot's Slack display name. Empty = the Slack app default. |
| `bot_display_icon` | `""` | Override the bot's Slack avatar/emoji. |
| `service_restart_dm` | `off` | `on`: DM the admins after a restart. The bot and the web app of one deploy share one DM. |
| `auth_event_dm_enabled` | `on` | DM users on any grant/revoke change that affects them. |
| `auth_event_poll_seconds` | `20` | Poll cadence for the auth-event outbox (read when the poller thread starts). |
| `emergency_mode_enabled` | `off` | `on`: a Jr DBA can open an emergency session and run production RW and DDL for one hour with no approval. `off`: nobody can open one, and an open session gives no power. |
| `emergency_notice_channel` | `""` | Slack channel id that gets each emergency notice, next to the DM to every super-admin. Empty = DMs only. |
| `emergency_max_requests` | `100` | Most RW and DDL requests in one emergency session. |
| `emergency_max_per_day` | `2` | Most emergency sessions one person can open in 24 hours. |
| `grant_expiry_warn_enabled` | `on` | Warn a grant holder before a time-bounded grant lapses. Off leaves expiry silent, which is how it behaved before migration 098. |
| `grant_expiry_warn_hours` | `24,4` | Comma-separated hours before expiry to warn at. Widest first wins, so a grant created with three hours left receives one message, not two. Each warning fires once per grant per deadline. An extension of a grant re-arms them, because the recorded deadline stops matching. Empty means no warnings, while the feature itself stays enabled. |

## Read replicas

A read-only PostgreSQL request runs on a healthy, enabled read replica of its
target (`target_servers.replica_of`). See OPERATIONS.md, "Read replicas".

| Key | Default | What it does |
|---|---|---|
| `replica_routing` | `off` | `on` = read-only requests may run on a read replica. This is the kill switch: `off` sends everything to the primary. |
| `replica_max_lag_seconds` | `10` | The app does not use a replica that is further behind its primary than this. It measures lag against the primary's current WAL position. |
| `replica_health_ttl_seconds` | `15` | How long a process trusts one health probe of a replica. |
| `replica_read_your_writes_minutes` | `5` | After a requester's own RW/DDL request on a target, their reads there stay on the primary this long. `0` = off. |

## People sync

The daily job `scripts/sync_people_teams.py` reads these keys at the start of
each run. See [OPERATIONS.md §36](OPERATIONS.md#36-pod-teams-from-the-people-directory).

| Key | Default | What it does |
|---|---|---|
| `people_sync_enabled` | `on` | `off` = the daily run writes no team change, disables nobody and sends no card. It writes one `people_sync_skipped` audit row. A dry run works in both states. A super-admin sets it in Admin > People sync. Migration 226 seeds it. |
| `people_sync_max_disable` | `3` | The most people that one run disables. When Slack shows more deleted accounts, the run disables nobody and the report names them. Migration 225 seeds it. |

## Super-admin owner roles

The daily job `scripts/sync_superadmin_owner_roles.py --commit` reads this key
at the start of each run. See [OPERATIONS.md, "Owner roles"](OPERATIONS.md#owner-roles).

| Key | Default | What it does |
|---|---|---|
| `superadmin_owner_grant_sync` | `report` | What the job does with an owner role that the ddl login cannot SET. `off`: nothing. `report`: DM the admins the list. `apply`: run `GRANT <owner> TO <super_ddl_role> WITH INHERIT FALSE, SET TRUE`, write one `superadmin_owner_roles_granted` audit row and DM the result. An unknown value counts as `report`. Migration 231 seeds it. |

## Connection health

A scheduled job, `scripts/check_connection_health.py`, checks the connection
to each enabled target. The admin connection list shows the last result on
each row as `health`. The job reads these keys at the start of each run. See
[OPERATIONS.md §29](OPERATIONS.md#29-connection-health).

| Key | Default | What it does |
|---|---|---|
| `connection_health_enabled` | `on` | `on` = the job checks the targets, and the connection list shows the last result. `off` = the job exits at once, and the list shows no result. |
| `connection_health_interval_sec` | `300` | Seconds between two checks of the same target. The job can run more often. It checks only the targets that are due. |
| `connection_health_timeout_sec` | `5` | Seconds that one check can take, from 1 to 60. After this time, the check records a failure. |
| `connection_health_exclude_engines` | `clickhouse` | Engines that the job skips, as a comma list: `postgres`, `mssql`, `clickhouse`, `athena`. Empty = check every engine. Migration 191 seeded it empty and migration 192 sets `clickhouse` where it was still empty. A ClickHouse check is a query: it wakes an idle ClickHouse Cloud service and bills its compute. An Athena check reads the Glue catalog and runs no Athena query. |

## Target TLS

These keys decide whether a connection to a target verifies the server's
certificate. The two host lists take globs, comma or space separated. The
app matches them, without regard to case, against the host that the
connection goes to. That is a read replica's own host when a query runs
there. A rollout recipe is in [OPERATIONS.md §27](OPERATIONS.md#27-verifying-target-certificates).

| Key | Default | What it does |
|---|---|---|
| `target_ssl_mode` | `require` | libpq `sslmode` for PostgreSQL targets that no host list names. `require` encrypts but does not verify who answered. `verify-full` verifies the certificate against `target_ssl_rootcert`, host name included. |
| `target_ssl_rootcert` | `""` | CA file on the QueryHub host that verification uses. One file may hold several CAs, one per cloud. The app passes it only with a verifying mode, because libpq would read `require` plus a root file as `verify-ca`. |
| `target_ssl_verify_hosts` | `""` | Hosts whose connections verify the certificate: `verify-full` for PostgreSQL, `TrustServerCertificate=no` for SQL Server. Example: `*.rds.amazonaws.com`. |
| `target_ssl_verify_exempt_hosts` | `""` | Hosts whose connections never verify it, for a server whose certificate cannot be verified. It beats the verify list and a verifying `target_ssl_mode`. |

| `target_require_auth` | `""` | libpq `require_auth` for every PostgreSQL target: the login methods that QueryHub accepts from the server. `scram-sha-256` accepts SCRAM only. `!password,!md5` accepts all but a clear-text or MD5 password. Empty accepts every method. It needs libpq 16 or later. |

ClickHouse targets always verify, against the public CA bundle, host name
included. The settings screen refuses three things:

- a verifying setting whose CA file is not readable on the host
- a `target_ssl_mode` that libpq does not know
- a `target_require_auth` that libpq does not know

At startup, each process logs one line that counts the enabled targets that
encrypt but do not verify the certificate.

## SQL Server (MSSQL) targets

| Key | Default | What it does |
|---|---|---|
| `mssql_odbc_driver` | `""` | ODBC driver name (e.g. `ODBC Driver 18 for SQL Server`). Required for MSSQL targets. |
| `mssql_multi_subnet_failover` | `true` | Set `MultiSubnetFailover=yes` on the connection. |
| `mssql_trust_server_cert` | `false` | Trust a self-signed server certificate, for SQL Server targets that neither TLS host list names. |

## Amazon Athena targets

An Athena target has no host to connect to and no stored credential.
`target_servers.engine_config` describes it: one JSON object per target.

| Key | Required | What it is |
|---|---|---|
| `region` | yes | AWS region of the workgroup and the Glue catalog. |
| `workgroup` | yes | Athena workgroup the queries run in. Its scan limit caps every query. |
| `database` | yes | Glue database a query runs in by default. |
| `role_arn` | yes | Read-only role the gateway assumes for every call: Glue, Athena and S3. |
| `catalog` | no | Data catalog. Default `AwsDataCatalog`. |
| `freshness_marker` | no | `s3://bucket/key` of the archive's freshness marker. When set, the approver's hint says how far the archive reaches. |
| `auto_approve` | no | Unset by default: the archive rule below decides, and the fingerprint approval cache never applies. `true` makes the target behave like any other: every waiver and the cache apply, and the role rule does not. `false` lets nothing skip review except a super-admin's own query. |

QueryHub limits auto-approve on Athena, because a query's cost depends on
the partitions that it reads. A fingerprint match ignores the values that
choose those partitions. With the key unset, the archive rule applies.

What can skip review:

- Only a read can skip review. Except for super-admins, nobody holds more
  than RO on the target. No grant row changes. The engine refuses a write
  for everyone. Every screen that names a tier per target reports RO there:
  - the web connection list and editor, and the effective-access views
  - the MCP connection list
  - `/sql whoami`, `/sql roles` and `/sql teams`
- The lead of the team that owns the target auto-approves reads, with or
  without a waiver. The lead is someone with a live `approver` role scoped
  to the target. `scripts/sync_team_approvers.py --source pod-sync` writes
  that role from `target_team`. When an admin changes the owners of one
  connection (Admin → Connections → row menu → Owners), QueryHub writes the
  role for that connection at once.
- So does anyone with an `admin` role (any admin, not only a super-admin).
  So does anyone whose waiver covers the read: a fleet-wide waiver, or one
  that names the target.

What stays under review:

- Everyone else's query goes to an approver: that lead, or an admin.
- The fingerprint approval cache never applies, so an approver reviews a
  member's repeat query again.
- QueryHub refuses a request for an auto-approve window on the target. The
  lead and the admins need none, and a window would exempt a member's reads
  from the lead's review.

QueryHub records a waiver's decision with its `grant_id`, as on any target.
A decision that the role rule made has no waiver to name. So the request's
`decision_reason` reads `auto-approved (archive: owner lead, max_tier=ro)` or
`auto-approved (archive: admin, max_tier=ro)`. The `auto_approved` audit row
carries the same `basis`.

Only a JSON `true` or `false` counts. Any other value means the default. A
super-admin's own query is auto-approved either way. The Slack badge, the
web editor and the connection list say that a query will skip review only
where one of these rules lets it. The key works the same on a PostgreSQL,
SQL Server or ClickHouse target, where the default is `true`.

```sql
UPDATE target_servers
   SET engine_config = COALESCE(engine_config, '{}') || '{"auto_approve": true}'
 WHERE alias = 'example-archive';
```

The freshness marker is one JSON object that the archive writes with a single
PutObject:

- `covered_through`: every row up to this moment is in the archive. ISO-8601
  with a time zone (`Z` or an offset).
- `computed_at`: when the archive wrote the marker, in the same format.
- `known_gaps` (optional): `[{"from": ..., "to": ...}]`, holes with known bounds.

QueryHub ignores other fields. The hourly catalog refresh reads the marker
for every Athena target that names one, enabled or not. It stores the
verdict in `target_servers.archive_freshness` (migration 140). The hint then
says "Archive complete up to 25 Aug 2026 12:00 UTC." and lists any known
gaps.

The hint says "Archive coverage unknown." in three cases:

- There is no marker.
- S3 refuses the read.
- The app cannot read `covered_through` or `known_gaps` in full.

The assumed role needs `s3:GetObject` on the marker, and `s3:ListBucket` on
its bucket. Without `s3:ListBucket`, S3 answers a missing marker with a
refusal. That refusal reads as unreadable, not absent.

```sql
UPDATE target_servers
   SET engine_config = engine_config
       || '{"freshness_marker": "s3://example-archive/balance/_meta/ledgers-watermark.json"}'
 WHERE alias = 'example-archive';
```

| Key | Default | What it does |
|---|---|---|
| `athena_freshness_stale_hours` | `36` | Hours after the marker's `computed_at` before the hint adds "The freshness marker has not been updated for N hours" (in days from 48 hours). The app computes it when it builds the hint, so a change applies from the next submission. |

---

Grants, admins, teams and targets are **not** in `bot_config`. They live in
their own tables (`team_target_grants`, `user_target_grants`, `admins`,
`teams`, `target_servers`, …). See [OPERATIONS.md](OPERATIONS.md).
