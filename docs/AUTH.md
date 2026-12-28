# QueryHub Web — Authentication & Session Security

This document answers a recurring question: **"the backend needs to keep
checking that the person is still legitimate — how, without a security
hole?"**

Short version: **login is one-time, authorization is continuous, and
continuous ≠ calling an identity provider on every request.** Continuous
authorization has three parts:

- a short-lived session token
- re-verification at refresh
- a live check at the moment of the dangerous action (running RW/DDL
  against production)

All of it uses one dependency (`web/deps.py::current_user`), so no
endpoint can stay unprotected by accident.

The code cross-references the section numbers below (`AUTH.md §3`, `§4`,
`§5`). Keep them stable when you edit this file.

---

## 1. Login providers

The canonical identity everywhere in QueryHub is one **principal id**.
Grants, admins, teams and audit all key on it. A login provider's only job
is to produce that id safely (`web/auth_providers.py`):

- **Slack SSO** (OpenID Connect): returns the Slack user id directly
  (zero email-to-user mapping). It pins access to *your* workspace through
  `team_id`. Principal id: the Slack member id (`U…`). Toggle:
  `web_auth_slack_enabled`.
- **Local accounts**: built-in username/password for the vanilla
  (no-Slack) profile. QueryHub stores passwords only as salted PBKDF2
  hashes (`passwords.py`), never as cleartext. Principal id:
  `local:<username>`. Toggle: `web_auth_local_enabled`.
- **External OIDC providers — any number of them.** A deployment with a
  company identity provider (authentik, Keycloak, Okta, Auth0, Google…)
  configures it in the environment. The deployment then gets a sign-in
  button. A second provider is three more variables. These providers do
  **not** mint a principal. QueryHub searches `requesters` / `admins` for
  the provider's *verified* email, and the login proceeds as the principal
  already on that row. Toggle: `web_auth_<id>_enabled`.

Slack and local accounts are distinct principals (no cross-provider identity
merge). An OIDC provider is the opposite by design. It is a new way to prove
an existing identity. So a person's grants, history and audit trail are the
same, whichever button they used.

### 1.1 Configuring an OIDC provider

Secrets live in the environment (`/etc/queryhub/web.env`), never in
`bot_config`. Every instance on the same bot DB shares that table, and
people can read it through the admin config screen.

```
OIDC_CORP_ISSUER=https://sso.example.com/application/o/queryhub/
OIDC_CORP_CLIENT_ID=…
OIDC_CORP_CLIENT_SECRET=…
OIDC_CORP_SCOPES=openid email profile     # optional
OIDC_CORP_LABEL=Sign in with Corp SSO     # optional
```

`CORP` becomes the provider id `corp`. The id fixes the URL that you
register with the identity provider:

```
https://<queryhub-base-url>/api/auth/corp/callback
```

The id is one lowercase alphanumeric token. It must not be `slack` or
`local`. You should treat it as permanent once you register it. QueryHub
reads the endpoints from the issuer's `/.well-known/openid-configuration`
(cached an hour), so a rotation on the provider's side needs no change
here.

**What the flow enforces**, beyond a plain authorization-code exchange:

| Check | Why |
| --- | --- |
| PKCE (S256) + `nonce` | QueryHub derives both from the signed `state` with HMAC. So the flow needs no server-side attempt table, and neither value is guessable. They bind the callback to the attempt that started it. |
| `id_token` signature, `iss`, `aud` | Standard OIDC verification, with keys from the published JWKS. |
| Algorithm allow-list | RSA/EC only. The flow refuses `none` and the HMAC family: with `HS256`, the client secret is also the verification key. |
| `email_verified` | The email is the join to someone's grants. An unverified address would let a user type a colleague's address. |
| `web_allowed_email_domain` | The same domain gate that the Slack provider uses. |
| Unambiguous lookup | Two rows that share an address resolve to **nothing**. If the flow picked either row, one person would get another person's grants. |
| No auto-onboarding | The flow refuses an address with no row and never creates one. Otherwise everyone the company IdP knows would become a QueryHub user. |

A person who signs in this way still needs a Slack id on their row, for
two reasons:

- Approvals and result delivery are Slack DMs.
- `users.info` stays the "still an employee?" oracle at every refresh
  (§4).

#### Team sync from company-SSO groups

QueryHub can set team membership from the groups that the company SSO
sends at login. The feature is **off by default**. Turn it on with the
`bot_config` key `idp_group_sync_enabled = on`.

1. An admin maps a team to one or more SSO groups. Use
   `PUT /api/admin/teams/{team_id}/idp-groups` with a body like
   `{"groups": [{"provider": "corp", "group": "dba-team"}]}`. The mapping
   is in the `team_idp_groups` table.
2. A person signs in through the OIDC provider `corp`.
3. QueryHub reads the `groups` claim from the verified `id_token`.
4. QueryHub adds the person to each mapped team whose group is in the
   claim. The new row has `source = 'idp'`.
5. QueryHub removes each `source = 'idp'` row whose group is no longer in
   the claim, or whose mapping an admin deleted.

Rules:

- A `source = 'manual'` membership is never added, changed or removed by
  the sync. If a manual row exists for a mapped team, the sync does not
  add a second row.
- A group that no team maps is ignored.
- The group name must match exactly, with the same case.
- A Slack or local login does not sync.
- If the `groups` claim is absent, the sync does nothing. An empty list is
  a real answer: the sync removes all `idp` rows of the person.
- A row that a mapping of another provider explains stays until a login
  through that provider.
- A sync error is logged. The login continues.
- The sync runs only after every login gate passed.

The `groups` claim must be in the `id_token`. Some providers send it only
for a requested scope. Then add that scope to `OIDC_<ID>_SCOPES`, for
example `OIDC_CORP_SCOPES=openid email profile groups`. Look at the
provider's documentation for the scope name.

All changes of one login commit in one transaction with their audit rows:

| Action | When | `details` |
| --- | --- | --- |
| `team_member_idp_added` | The sync added a person to a team. | `team_id`, `provider`, `group`, `principal` |
| `team_member_idp_removed` | The sync removed an `idp` membership. | `team_id`, `provider`, `group`, `principal` |
| `team_idp_groups_changed` | An admin changed the groups of a team. | `team`, `team_id`, `before`, `after` |

The membership change sends the same direct message as a manual change,
where the auth-event triggers cover the table.

---

### 1.2 Identity assertions from a trusted portal (service to service)

This is a third way in, for a portal that proxies QueryHub for its own
signed-in users. There is no browser session. Every request carries an
`X-IDP-Assertion` header with a 60-second JWT, which the portal signs with
Ed25519 (`EdDSA`).

`verify()` in `web/idp_assertion.py` checks the token:

- It finds the key by `kid` in `bot_config.idp_public_keys` (a JSON
  object, kid → PEM).
- It requires `exp`, `iat`, `sub`, `jti`, `aud` and `iss`. It checks `aud`
  / `iss` against `idp_audience` / `idp_issuer` (defaults `queryhub` /
  `idp`).
- It tolerates `idp_clock_skew_seconds` (default 10, at most 60) of clock
  disagreement on `iat` and `exp`. It refuses an assertion whose
  `exp - iat` is over 120 seconds.

It also checks the request and the address:

- It checks that the assertion is bound to THIS request: the method, the
  path with its query string, and the body. So nobody can replay an
  assertion minted for one call against another call. The signed path is
  the decoded path (Go `u.Path`). The query string stays raw (Go
  `u.RawQuery`).
- It refuses a reused `jti` through the `idp_assertion_jti` ledger. The
  ledger keeps each `jti` until its token's expiry plus the skew.
- It applies the `web_allowed_email_domain` gate. Unlike the OIDC
  providers, it refuses every assertion while that setting is empty
  (`no_domain`).
- It resolves the asserted address to an existing `requesters` or `admins`
  row and proceeds as that principal. It refuses an unknown address and
  never creates a row for it. It also refuses an address that rows of two
  different people share (`ambiguous_address`).

**The person's own session.** The portal adds the claim `login: "sso"` when the
person drives the request, in a portal session that the person opened with SSO.
It leaves the claim out for a personal access token, an API key and an AI agent.
It also leaves it out for the replay of an approved request and for every call to
the MCP door. Only the exact
value `sso` counts. With the claim, the request counts as a session of the
person (`deps.own_session`, `deps.signed_in_with_sso`). Only the rules of a Jr
DBA read it (section 3.2). The claim gives no other right. An older portal sends
no claim, and nothing changes for it.

**Refusals.** QueryHub answers a refused assertion with `401`. Three
refusals concern the person, not the portal. For these, `error.code` names
the cause, and `error.message` tells the person what to do:

| `error.code` | Cause | `error.message` |
| --- | --- | --- |
| `not_onboarded` | No `requesters` or `admins` row has the address. | Refused: QueryHub has no account for this address. Ask an admin to add you. |
| `bad_domain` | The address is outside `web_allowed_email_domain`. | Refused: this address is outside the allowed domain. |
| `ambiguous_address` | Rows of two or more different people have the address. | Refused: two QueryHub accounts share this address. Ask an admin to fix it. |

The MCP door (`/mcp`) uses the same codes and messages, with 403 for these
three (section 9). QueryHub sends these codes only after the signature, the
request binding and the `jti` pass. So a forged token cannot find out whether an address
has an account. Every other refusal is a seam failure, a fault of the
portal, the keys or the configuration: `expired`, `clock_ahead`,
`too_long_lived`, `bad_signature`, `bad_audience`, `bad_issuer`,
`unknown_kid`, `body_mismatch`, `replayed`, `malformed`, `disabled` and
`no_domain`. For each of these, `error.code` is `unauthenticated` and
`error.message` is "Refused: the identity assertion is not valid." Only the
log line `idp assertion refused: <code>` names the cause.

**Shared addresses.** `GET /api/admin/people/duplicate-addresses` lists
every address that gives `ambiguous_address`, with the rows that share it.
Only a super-admin can read it (the `access` gate), and it changes nothing.
It also answers a browser session, so it works while the assertion path is
off. `GET /api/admin/people` carries no addresses, so the portal cannot
find the duplicates without this list.

```json
{"duplicates": [
   {"email": "shared@example.com",
    "accounts": [
      {"table": "requesters", "principal": "U0EXAMPLE01",
       "name": "Example Requester", "enabled": true},
      {"table": "admins", "principal": "U0EXAMPLE02",
       "name": "", "enabled": false}]}],
 "total": 1}
```

- `email` is the address in lowercase, without outer spaces. `table` is
  `requesters` or `admins`. `name` is an empty string when the row has no
  name. `total` is the number of addresses.
- One person with a row in each table is not a duplicate. A row with no
  address is never a duplicate.
- An OIDC login refuses the same addresses, as `not_onboarded`.
- The list is usually empty. While `access_model_mirror` is on, the
  database refuses a second principal with the same address. It does not
  refuse two addresses that differ only in outer spaces. It also does not
  refuse an admin row whose address differs from the requester row of the
  same person.

For a request that carries the header, the assertion is the ONLY judge.
After `current_user` refuses an assertion, it never uses the cookie
instead. Such requests record `origin = idp`, next to `slack` and `web`.
Before verification, QueryHub refuses a websocket handshake that carries
the header, so the handshake cannot spend a `jti`. The portal polls for
live status instead.

Everything here is inert until `bot_config.idp_assertion_enabled = on`.
Beyond the proxied `/api` surface, the portal gets two machine-only things.
Both are behind `require_sync_principal`: the caller must be the principal
named in `bot_config.idp_sync_principal`, and the caller must arrive
through an assertion. Admin rights are neither needed nor enough.

- `POST /api/admin/principals/sync` — the reconcile. It enables and
  disables `requesters` rows to match the list of addresses that the
  portal sends. It never writes `admins`, and it refuses a list that would
  disable every requester. It returns the addresses that it cannot
  resolve, for a human to onboard. It writes an `idp_principal_sync` audit
  row.

  **The sync disables every requester who is missing from the list.** The
  exceptions are live admins, holders of any access-model role and the
  sync principal itself. The response lists them in `kept`, because a
  disable of their row would also disable the roles that it carries. Send
  `"dry_run": true` first. A dry run returns what would change and writes
  nothing.
  - **QueryHub holds a run that would disable more than
    `idp_sync_max_disable` requesters (default 5).** The run changes
    nothing, enables included, and answers `409 approval_required`. Every
    super-admin gets one Slack card ("Do you approve?") that names the
    people. A wrong list from the panel is far likelier than that many
    people leaving in the same quarter-hour.
  - **Approve** covers exactly those people, once, for 24 hours. The next
    run whose disable list lies inside the approved set applies.
    **Reject** keeps the same list blocked for as long as it keeps
    arriving. A different list is a new question. QueryHub asks again
    about an undecided list after a day.
  - The response carries a `guard` object (`state`, `limit`,
    `would_disable`). A dry run adds `would_hold` for a list that would be
    held. Without Slack there is no card. Raise `idp_sync_max_disable` for
    one run instead.
- `GET /api/admin/notifications/outbox` and
  `POST /api/admin/notifications/outbox/{id}/processed` — the notification
  feed and its acknowledgement. QueryHub writes rows only while
  `idp_outbox_enabled = on`. The daily cleanup deletes them after
  `idp_outbox_retention_days`. §1.3 lists the events.

Create the sync account as a **disabled** `requesters` row with no
grants. Give it the portal's sync address as its email. Then:

- The assertion still resolves it (the resolver matches disabled rows).
- The machine gate accepts it.
- Every other route refuses it.

It needs no admin row. Under the access model, an admin role is
fleet-wide. So an admin row would give the portal's cron key approval
authority that it has no use for.

### 1.3 Outbox events for the portal

QueryHub writes a row next to the Slack messages, and the Slack messages
do not change. It also writes the row when Slack is off. Each event has
these fields:

- `recipients`: work emails. QueryHub stores Slack ids and finds each email
  when the portal reads the feed.
- `payload`: strings only, because the portal decodes it as a map of
  strings. An empty value is `""`, never null.
- `requestId` at the top level: the id of the SQL request, for
  `queryhub.request_pending` only. It is null for the other events. Their
  payload `requestId` is the id of the access request or the window request.

| `eventType` | QueryHub writes it when | Recipients | Payload keys |
| --- | --- | --- | --- |
| `queryhub.request_pending` | A SQL request waits for approval. | The approvers that the Slack fan-out DMs. | `requestId`, `requesterName`, `target`, `tier`, `justification` |
| `queryhub.access_request_pending` | A person asks for access to a database. | The admins that the Slack fan-out DMs. | `requestId`, `requesterName`, `target`, `database`, `tier`, `reason` |
| `queryhub.access_request_decided` | An admin approves or rejects an access request. | The requester. | `requestId`, `decision`, `target`, `database`, `tier`, `deciderName`, `note`, `grantApplied` |
| `queryhub.window_request_pending` | A person asks for an auto-approve window. | The admins that the Slack fan-out DMs. | `requestId`, `requesterName`, `target`, `database`, `tier`, `reason`, `windowLabel` |
| `queryhub.window_request_decided` | An admin approves or rejects a window request. | The requester. | `requestId`, `decision`, `target`, `database`, `tier`, `deciderName`, `note`, `windowLabel` |
| `queryhub.request_decided` | An admin approves, rejects or asks for changes on a SQL request. | The requester. | `requestId`, `decision`, `target`, `tier`, `decidedBy`, `note` |
| `queryhub.request_withdrawn` | The requester withdraws a SQL request. | The requester. | `requestId`, `target`, `tier`, `decidedBy`, `note` |
| `queryhub.request_expired` | The stale-pending job expires a SQL request. | The requester. | `requestId`, `target`, `tier`, `decidedBy`, `note` |

The three SQL request events above fill the top-level `requestId` with the
id of the SQL request. For `queryhub.request_decided`, `decision` is
`approved`, `rejected` or `changes_requested`. `note` is the admin's reason,
or `""`. No SQL request event holds the SQL text or a result value.

The values:

- `tier` is `ro`, `rw` or `ddl`, in lower case.
- `decision` is `approved` or `rejected`.
- `target` is the connection alias. For a server that QueryHub does not have
  yet, it is the name that the requester typed.
- `database` is `""` when the request names no database. On an access
  request, that means every database.
- `grantApplied` is `true` only when the approval wrote the grant. An
  approval can skip the grant, for example on a tier conflict. Then the
  requester has no access yet.
- `note` is the reason for the decision. A window decision has no reason,
  so its `note` is always `""`.
- `windowLabel` is the length of the window, for example `8h` or `7 days`.

The portal must have a template for each event type before you set
`idp_outbox_enabled = on`. The feed lists the oldest unacknowledged rows
first. A row that the portal does not acknowledge stays in front of the
newer rows.

## 2. Login flow (one-time identity)

**Slack OIDC** is a standard authorization-code round-trip:

```
Browser                 Backend                          Slack
  │   click "Sign in"     │                                │
  │──────────────────────▶│  GET /api/auth/slack/start     │
  │                       │  build authorize URL           │
  │                       │  (openid email profile;        │
  │                       │   signed state + state cookie) │
  │◀───────── 302 ────────│                                │
  │───────────────────────────────────────────────────────▶│  user approves
  │◀───────────────────── 302 with ?code&state ────────────│
  │──────────────────────▶│  GET /api/auth/slack/callback  │
  │                       │  echo state cookie (CSRF gate) │
  │                       │  exchange code ───────────────▶│  openid.connect.token
  │                       │  verify id_token sig (JWKS)    │
  │                       │  CHECK team_id == our workspace│  ← workspace gate
  │                       │  whitelist gate, mint session  │
  │◀── redirect to app ───│  (httpOnly cookies)            │
```

The workspace gate compares against the bot's **own** workspace. QueryHub
finds that workspace once through `auth.test`, so there is no extra config
key. You can also require an email domain through
`web_allowed_email_domain`.

**Local login**: `POST /api/auth/local/login` with username/password. The
server checks the password against the stored hash and mints the exact
same session. The check is constant-time, with a dummy hash for unknown
users, so timing does not leak account existence. One opaque
`bad_credentials` error covers both a wrong password and an unknown user.

**Both providers** then pass the same entry gate that `/sql` applies: an
enabled `requesters` row or an admin row.

**Mint a session:**

- a short access JWT (`sub` = principal id, `sid`, `provider`). TTL:
  `web_access_token_minutes`, default 20.
- an opaque rotating refresh token, hashed at rest in `web_sessions`. TTL:
  `web_refresh_token_hours`, default 12.

Both travel in **httpOnly + SameSite=Lax cookies** (`Secure` through
`web_cookie_secure`), never in `localStorage`, so JS cannot exfiltrate
them.

---

## 3. The verify-session dependency (continuous authorization)

Every protected endpoint uses ONE function (`deps.current_user`). The
order matters:

```
current_user(request):
  1. Extract the access token (cookie, or Bearer header). Missing → 401.
  2. Verify signature + exp. Expired → 401 (client silently refreshes, §4).
  3. Check the session row is alive (web_sessions: not revoked, not
     expired) — the per-request revocation lookup.
  4. With `web_own_ui_super_admin_only` on, refuse a person who is neither a
     super-admin nor on `web_own_ui_allowed_users` with 403
     `ui_super_admin_only`. A portal request never
     reaches this step. Login and refresh apply the same rule.
  → hand off to the endpoint, which does its own per-query grant checks.
```

This runs on **every** request, cheaply: a signature check and one indexed
DB lookup, with no identity-provider call. That alone closes most holes,
because the token is short-lived. A deactivated user's session dies within
the token window, even if nothing else fires.

### 3.1 Admin levels

Every `/api/admin/*` route calls `require_admin(claims, level)` before it
does anything else. There are five levels (`LEVELS` in `web/admin.py`). An
unknown level raises `ValueError`, so a typo fails closed:

| Level | Who passes |
|---|---|
| `review` | Any admin: a live `admin` role row. A temporary row and a row with a tier ceiling also pass. |
| `approve` | Any admin, and also an approver such as a pod lead (`admins.holds_approval_role`). With `access_model_v2` off, there is no approver role, so only an admin passes. |
| `dba` | A PERMANENT (no end date) and UNSCOPED (all teams, all targets) `admin` role row. A tier ceiling is allowed. A super-admin passes too. A temporary admin and a scoped admin do not pass. An approver-only role does not pass. |
| `read` | A super-admin or a Jr DBA. It opens reads and previews of the pages where a Jr DBA asks for a change (section 3.3). It opens no write, except the read access that a Jr DBA gives alone (section 3.3). |
| `access` | A super-admin only: a permanent and unscoped `admin` role row with no tier ceiling. |

Four routes take the `approve` level: the approval queue
(`GET /api/admin/queue`) and the three decisions on it
(`POST /api/admin/queue/{request_id}/decision`,
`POST /api/admin/queue/batch-approve` and
`POST /api/admin/queue/bundles/{bundle_id}/decision`). Whoever can approve
in Slack can approve here. On a decision, `can_approve` still checks the
tier and the connection of each request.

With `access_model_v2` off, the `dba` rule reads the `admins` table: an
enabled row with `scope_team_ids` and `scope_target_ids` both NULL. A
`temp_admin_grants` row never counts.

Four routes take the `dba` level (PLA-1592):

- `POST /api/admin/kill` sets the kill switch to on or off. Each change
  writes a `kill_switch_set` audit row. The Slack command `/sql kill` sets
  the same switch and takes the same level.
- `GET /api/admin/people/{slack_id}/effective-access` shows the access of
  one person. Each read writes an `effective_access_viewed` audit row.
- `GET /api/admin/connections` lists the connections. A super-admin gets
  the full rows. A DBA who is not a super-admin gets only the keys in
  `DBA_CONNECTION_FIELDS` (`web/routes_admin.py`). The list has no
  `credentials`, no `secretsProvider` and no `notes`. It has `health` and
  `inRotation` (OPERATIONS.md §29). In `health.error`, QueryHub replaces
  each user name that the row stores with `[redacted]`.
- `POST /api/admin/connections/{conn}/test` tests the stored read-only
  credential. For a DBA who is not a super-admin, QueryHub scrubs the error
  again and replaces the stored user name and the password with
  `[redacted]`.

All other routes keep their level. Only a super-admin can add, change,
disable or delete a connection, test a credential that is not saved, or
change the configuration. `tests/test_dba_level.py` fails when a fifth route
takes the `dba` level, and when one door of the kill switch changes its
level and the other does not.

A refused caller gets 403 with the code `forbidden`. A caller who is not an
admin reads "Refused: you need admin access." On an `approve` route, a
caller who is not an admin and not an approver reads "Refused: you need
admin or approver access." An admin who is not a DBA reads "Refused: you
need DBA access." An admin who is not a super-admin reads "Refused: you
need super-admin access."

In `GET /api/me`, `admin.role` is `dba` for every admin who is not a
super-admin, a temporary admin too. That value does not tell if the caller
passes the `dba` level. `admin.isDba` does: it is true for a super-admin and
for a permanent, unscoped admin, and false for any other admin. It follows
the same rule as the gate.

### 3.1.1 The admin with a DDL ceiling

This is a permanent, fleet-wide admin role with `max_tier = 'ddl'` and no
level. `src/queryhub/capped_admin.py` holds the rules:

- A read runs at once and is masked.
- A write runs at once on a server with `target_servers.free_for_jr`. On every
  other server another admin approves it.
- Another admin approves a schema change on every server.
- The person may ask for unmasked data, with a written reason, in a session
  that they opened (`deps.own_session`). The request waits on every server. Only
  a super-admin approves it, and only "Approve unmasked data" takes the mask
  off. The executor checks the role and the approver again when it runs.
- The Roles page is closed (`GET /admin/roles` answers 403).

`GET /api/me` says `admin.level: "capped"` for this role. A temporary admin and
an admin with a lower ceiling do not get these rules.

---

### 3.2 The Jr DBA level

A Jr DBA is a permanent admin with a DDL ceiling and `role_assignment.level =
'jr_dba'` (migration 240). `src/queryhub/jr_dba.py` holds the rules:

- On a server with `target_servers.free_for_jr` nothing waits. This includes a
  result without masking.
- On every other server a read runs at once and is masked. A write waits for a
  super-admin.
- The executor checks again when the request starts. It needs the flag, a
  super-admin approval, an open emergency session or an open power grant. The
  approver must still be a super-admin. With none of these, the request fails.
  A waiver never decides.
- Only a super-admin approves for a Jr DBA. A Jr DBA approves only a masked read
  of another person.
- The level works on PostgreSQL. It gives nothing on a super-admin-only server.

**A result without masking.** The Jr DBA asks for it in a session that the
person opened: with SSO, with Slack, or with a password in the browser
(`deps.own_session`). A portal request counts when it has the claim
`login: "sso"` (section 1.2). A `qh` session with a password cannot ask. The
request needs a written reason. A plain approve masks the result. "Approve unmasked data" is
a separate decision (`unmasked: true` on the decision route). The rows open only
in a session of the same kind. They never go to Slack.

**A power grant.** A super-admin gives one account a grant with a reason and an
end time of at most 90 days (`jr_power_grant`, migration 242). While the grant
is open:

- A production write, a schema change and a result without masking of that
  account run with no approval. A masked read does not change.
- Each such run writes a notice in the transaction that claims the request
  (`run_started`), and one when it ends (`run_finished`). Every super-admin gets
  them, and the channel in `emergency_notice_channel` gets them too.
- The holder approves the writes and the schema changes of other people, as a
  plain admin does. Only a super-admin approves for the holder.
- The executor holds the grant row when it claims the request. A request of a
  closed grant does not run.

The grant gives nothing on the control plane and on a super-admin-only server.
It does not cover a write from the MCP door. It does not change the roles and
the settings that the person can reach: these stay closed. A close cancels the
requests of the grant that wait to run.

**Emergency mode.** `POST /api/emergency` opens one hour with a reason of at
least 20 characters. It needs an SSO session and `emergency_mode_enabled`. It
covers web requests on PostgreSQL that `emergency_scope.py` allows. The whole
request waits when one statement is out of scope. It also waits when a statement
stores a masked column under another name (`masked_copy.py`), because the copy
would show the real values. One extension of one hour is
possible. A super-admin closes any session. Each event writes an audit row and
a Slack notice for every super-admin.

**The `qh` command.** `cli/qh.py` signs in with a local account. The session has
`client = 'cli'`, so its requests have the origin `cli`. An emergency session
does not cover them.

### 3.3 Changes that a Jr DBA asks for

A Jr DBA asks for a change of settings, access, teams, people or roles. A
super-admin approves it (migration 245, `src/queryhub/admin_changes.py`):

- The page sends the normal call. The server refuses it with 403 and `askable:
  true`. The page asks for a reason and sends the call to
  `POST /api/admin/change-requests`.
- `admin_changes.ROUTES` lists the calls that a person can ask for. Connections,
  masking exemptions, people sync and the kill switch are not in the list.
- An approval runs the same route function as the super-admin. The route makes
  its own checks and writes its own audit row. The requester gets no power.
- A request cannot touch the requester, another Jr DBA or the bot's own
  database. A team counts when a Jr DBA is a member.
- A request cannot change a setting for logs, audit, emergency mode, sign-in,
  the service door or the kill switch. A setting that the screen does not list
  by name is closed too.
- QueryHub makes these checks at the request and again at the approval. A
  request that waits for more than 7 days cannot be approved.
- The Jr DBA does not see the value of a token, a password or a key on System
  configuration.
- The audit log has `admin_change_asked`, `_approved`, `_denied`, `_failed` and
  `_withdrawn`. Each super-admin gets one Slack message for each request.
  QueryHub edits that message after the decision.

**Read access needs no approval.** A Jr DBA gives RO to another person at once
(`admin_changes.check_gives_read`):

- `POST /api/admin/grants` with tier RO for named people, and
  `PATCH /api/admin/grants/{id}` with a later end for an RO grant.
- `POST /api/admin/endpoint-requests/{id}/decision`, `/match` and `/ask` for an
  access request that asks for RO. In Slack, the Approve button of such a
  request.
- `onBehalfOf` of a service, for the same two grant calls (section 10.6).

These changes still wait for a super-admin:

- RW, DDL, a team grant, a fleet grant and an auto-approve rule.
- An earlier end and a removal.
- RO for the Jr DBA, for another Jr DBA, and for a new or disabled person.
- RO for a person who has more than RO on that connection. The new grant would
  lower the access.
- Any access on a super-admin-only connection. The bot's own database stays
  closed.

A power grant does not change this list. It covers queries, not access.

## 4. Refresh = the re-verification checkpoint

When the short access token expires, the client presents its refresh
token. **That is where QueryHub re-checks the human**: at most every
15–30 minutes, not on every request:

```
POST /api/auth/refresh:
  1. Validate + rotate the refresh token (reuse of a superseded token =
     suspected theft → the whole session is revoked, force re-login).
  2. Every provider but `local`: live users.info — deleted/gone → revoke,
     401. No answer from Slack → passes only if Slack called the person
     active within `web_employment_grace_hours` (default 2); otherwise
     revoke, 401. (Local accounts have no external employment system; their
     liveness is the enabled requesters/admins row, re-checked next.)
     During a Slack outage that the operator declared
     (`web_employment_outage_until`), no answer passes until the end time.
     The same holds for a sign-in and for an RW/DDL submit. A submit that
     passes this way writes an `employment_outage_pass` audit row.
  3. Re-check the whitelist (enabled requester or admin) — access removed
     → revoke, 401.
  4. Mint a fresh short access token.
```

Result: someone who is no longer in Slack (or is disabled in `requesters`)
loses web access within one refresh cycle, automatically.

---

## 5. Live check at the dangerous moment

The truly sensitive action is **executing against production**, not
loading a page. So, in addition to the refresh check, a **live check runs
right before an RW/DDL submit** (`routes_queries`):

```
POST /api/queries (and /queries/batch):
  ... grant checks ...
  if required tier is RW or DDL and provider != "local":
      users.info(principal) — deleted/gone → revoke every session, 401
                            — no answer    → 503, sessions kept
  ... proceed to classify / submit ...
```

The check does not run on every read: that would be slow and rate-limited.
It runs where the possible damage is real.

A write needs a live "active". An earlier answer does not count, and a
Slack outage refuses writes until it ends. The check used to fail open on
transport errors. That let an offboarded person keep writing for as long as
Slack was unreachable. Sign-in and refresh take a recent answer instead
(§4).

QueryHub records every "active" answer in `slack_liveness`. `gone` means
`deleted`, or users.info's `user_not_found` / `user_not_visible`. Local
logins skip the Slack lookup. Their gate is the whitelist row itself.

---

## 6. Instant kill switch (revocation)

For incidents ("revoke X right now"), revoke the session row:

```sql
UPDATE web_sessions SET revoked_at = NOW(), revoked_reason = '…'
WHERE slack_user_id = '<principal>' AND revoked_at IS NULL;
```

`current_user` checks liveness on every request (§3 step 3), so this cuts
access instantly, with no wait for token expiry. To block re-login as
well, disable the `requesters` row (or the `local_users` row).

---

## 7. Putting the timers together

| Mechanism | Frequency | Catches |
|---|---|---|
| Access-JWT signature + exp | every request (cheap) | expired/forged tokens. The short TTL closes most of the window |
| Session-row liveness | every request (cheap) | manual revocation, sign-out everywhere |
| Refresh: rotate + re-verify | every 15–30 min | user no longer in Slack or on the whitelist, refresh-token theft (reuse detection) |
| Live check before RW/DDL | per dangerous action | someone who loses access *between* refreshes and tries to write to prod |

**Never trust the frontend.** The server makes every real decision, in
`current_user` and the per-query grant check.

---

## 8. Frontend touch-points

- On load, the app calls `GET /api/me`. `401` → render the login screen.
- The login screen reads `GET /api/auth/providers`. It renders a Slack
  button (`/api/auth/slack/start`, full redirect) and/or the local
  username/password form, for the providers that are enabled.
- On `401` from any call mid-session, the client tries one silent
  `POST /api/auth/refresh`. If that fails, it shows the login screen.
  (Login endpoints are exempt: a 401 there means bad credentials, not an
  expired session.)
- Sign out → `POST /api/auth/signout`. It revokes the server-side session,
  not only the cookies.

---

## 9. MCP identity

Claude Code connects to the portal with a personal access token. QueryHub
never sees the token. The portal sends each tool call to `POST /mcp` with its
identity assertion (section 1.2), bound to `POST`, `/mcp` and the exact body.
`mcp_door_enabled` closes the door. `docs/MCP.md` has the whole flow.

- `deps.assertion_claims` turns the assertion into one person. The proxied
  `/api` routes use the same helper, so the rules and the codes are the same.
- A refusal about the person (`not_onboarded`, `bad_domain`,
  `ambiguous_address`) is 403 with its code and message. A seam failure is 401
  `unauthenticated` with the generic message. Only the log line names its
  cause. No 401 of this door names a sign-in: the caller is the portal.
- A request with no assertion gets 401 `unauthenticated`. Its message names
  Connect Claude Code in the portal.
- The person must be an enabled requester or an admin. A disabled row gets 403
  `not_whitelisted`, because this door has no sign-in that refuses it.
- A request with an assertion and a bearer token gets 400
  `ambiguous_credentials`, before QueryHub spends the `jti`.
- No session exists. The bound of a call is the 60-second life of its
  assertion. The portal ends the token: a revoked token stops working in at
  most 15 minutes, when the short session of the portal ends.

## 10. Service identity (the service door)

A service (for example a Slack bot that handles access requests) reads and
changes access through `/api/service/v1` with a service key. A service key is
not a person and is not a session. The door stays shut until an operator opens
it, and the writes stay off until an operator turns them on (section 10.7).

### 10.1 The key

- Shape: `qhs_<prefix>_<secret>`. The prefix is 8 hex characters and is not
  secret. The secret is 32 random bytes in base64url (43 characters).
- QueryHub keeps only the sha256 of the key, in `service_principal` (migration
  227). The key shows once, when the operator creates it.
- One row is one key. A service can have two live keys, so that a rotation has
  no gap.
- A scope says what a key may do: `access:read` reads access. `access:write`
  changes grants, auto-approve rules and team membership, and adds people
  (section 10.5). `dm:send` sends a DM to the fixed recipients of the key
  (section 10.10). `sql:write` runs SQL as the admin role of a connection
  (section 10.11), and it is alone on its key. The scopes of a key do not change. To add `access:write`,
  create a key with `--scopes access:read,access:write` and revoke the old key.

The operator manages keys on the host. There is no web screen for keys.

1. Create a key: `python3 scripts/service_key.py create --name <service>
   --scopes access:read --actor <your principal id>`. Only the key goes to
   stdout.
2. Give the key to the service through its secret store. Do not put the key in
   a file of this repository.
3. Rotate: create a second key, move the service to it, then revoke the old
   key: `python3 scripts/service_key.py revoke --prefix <prefix> --actor <id>`.
4. List: `python3 scripts/service_key.py list`. The list shows no secret and no
   hash.

Each create and revoke writes an audit row: `service_key_created` or
`service_key_revoked`.

### 10.2 The gate

Each route on `/api/service/v1` uses `service_auth.require_service(scope)`. No
route there uses `current_user`. The gate makes its checks in this order:

1. A request with an identity assertion gets 401 `unauthenticated`. The door
   does not judge the assertion, so its `jti` is not spent.
2. A missing, wrong, disabled or revoked key gets 401 `unauthenticated`.
3. `service_door_enabled` is not `on`: 403 `service_door_closed`.
4. The key does not hold the scope of the route: 403 `scope_missing`.

A service key on an `/api` route of a person gets 401. There,
`current_user` reads the key as a session token, and the token check fails.
`tests/test_service_door.py` proves both directions for each route.

### 10.3 The read routes (`access:read`)

| Route | Answer | Audit |
|---|---|---|
| `GET /connections` | Each connection that is not deleted: alias, engine, `env`, `superAdminOnly`, `replicaOf`, `grantable`, databases, `ownerTeam`, `databaseOwners`. Also `limits`. No host, port or user name. | No |
| `GET /people/{principal}/effective-access` | The body of `GET /api/admin/people/{id}/effective-access`. | `effective_access_viewed` |
| `GET /people/{principal}/grants` | The person's own grants, with `ended`. `databases: null` means every database. | No |
| `GET /people/{principal}/auto-approve` | The person's own auto-approve rules. | No |
| `GET /teams` | Each team: members with their `source`, live grants and auto-approve rules. | No |

- `{principal}` is a Slack id or `local:<username>`. Another value gets 400.
- `grantable` is false for the control-plane target, a super-admin-only target
  and a read replica. A true value does not promise a write.
- `ownerTeam` is the team that owns the connection (`name`, `displayName`), or
  null. `databaseOwners` lists the databases that another team owns. When a
  replica has no owner, read the owner of its `replicaOf`.
- `limits` has two numbers of days, counted from now. `grantMaxDays` is
  `access_grant_default_days`, and `autoApproveMaxDays` is
  `auto_approve_max_days`. A write with a later end gets 400 (§10.5).
- `effective-access` takes an optional `onBehalfOf` (a principal id). It goes in
  the audit row.

### 10.4 The audit row

The actor of a service call is `svc:<name>`. No grant, team or admin row can
name that id. The details carry:

- `via`: the service name
- `service_principal_id`, `key_prefix`: the key that made the call
- `on_behalf_of`: the person the service acts for, or null
- `x_request_id`: the `X-Request-ID` of the service, when it sends one
- `trace_id`: the server's own id of the HTTP request

Filter the rows of a service with `details->>'via' = '<name>'`.

### 10.5 The write routes (`access:write`)

| Route | Change | Success | Audit action |
|---|---|---|---|
| `POST /grants` | Give one person RO or RW on one connection, with an end. | 201 | `access_granted` |
| `PATCH /grants/{id}` | Move the end of a person's live grant. | 200 | `grant_expiry_changed` |
| `DELETE /grants/{id}` | Revoke a person's grant. | 204 | `access_revoked` |
| `POST /auto-approve` | Add an auto-approve rule for one person, with an end. | 201 | `auto_approve_granted` |
| `PATCH /auto-approve/{id}` | Move the end of a person's rule. | 200 | `auto_approve_expiry_changed` |
| `DELETE /auto-approve/{id}` | Revoke a person's rule. | 204 | `auto_approve_revoked` |
| `POST /people/{principal}/teams/{teamId}` | Add one person to one team, as a manual member. | 201 | `team_member_added` |
| `DELETE /people/{principal}/teams/{teamId}` | End one person's manual membership of one team. | 204 | `team_member_removed` |
| `POST /people` | Add a person that QueryHub does not have, with optional teams. | 201 | `person_added` |

Each write body is a JSON object with these fields:

- `onBehalfOf`: the Slack user id of the person who approved the change.
  A `local:` account is refused, because the approver DM goes to Slack.
- `requestRef`: an https link to the request, with no spaces, at most 500
  characters.
- `reason`: text, at most 500 characters.
- `dryRun`: optional. Only `true` makes a dry run (section 10.7).

The routes add these fields:

- `POST /grants`: `subject`, `connectionId`, `databases`, `tier`, `expiresAt`.
  `databases` is a list of names, or null for every database. The field is
  required, so that no call gives every database by mistake.
- `POST /auto-approve`: `subject`, `connectionId`, `database`, `tier`,
  `expiresAt`. `database` is a name, or null for every database. The field is
  required.
- `PATCH`: `expiresAt` only. `DELETE`: no other field.
- `POST` and `DELETE /people/{principal}/teams/{teamId}`: no other field. The
  path names the person and the team. `teamId` is the `id` of `GET /teams`.
- `POST /people`: `principal` (a Slack user id) and `teams` (optional, a list
  of at most 20 team ids).

Rules for the values:

- `tier` is `RO` or `RW`.
- `expiresAt` is an ISO-8601 time and is required. A grant ends at most
  `access_grant_default_days` days ahead. A rule ends at most
  `auto_approve_max_days` days ahead.
- A grant id is `u:<principal>:<target id>`. A rule id is a number, or
  `ag:<id>` for a rule in `access_grant`. The read routes show these ids.
- An unknown field gets 400. QueryHub does not drop it, because the service
  would think that the field took effect.
- The grant and rule routes change a person's own rows only. A team id
  there gets 400. A rule for every connection gets 403 `needs_human`. To give
  a person the access of a team, add the person to the team.

The grant row records the approver as `granted_by`. The audit row records the
service as the actor (section 10.9).

#### Team membership

A membership gives the person each live grant and auto-approve rule of the
team. So the service door adds a member only when it could give each of these
itself, and the approver could approve each of them.

- The team has access on every connection: 403 `needs_human`, for an add and
  for a removal. A person changes such a team in the QueryHub UI.
- On an add, each grant and rule of the team goes through the tier step of
  section 10.6. DDL, RW on production, a super-admin-only connection and the
  control-plane database get 403 `needs_human`.
- The approver is an admin, and `admins.can_approve` passes for each
  connection and tier of the team. A team with no access still needs an
  admin. A pod lead who is not an admin gets 403 `approver_out_of_scope`.
- The person is a member already: 409 `already_member`, with `source`.
- A removal ends only a `manual` membership. A row of the People or IdP sync
  gets 409 `managed_by_sync`, with `source`, because the next sync adds it
  again. A team lead gets 403 `needs_human`. No membership: 404 `not_found`.
- A removal has no subject check, as a DELETE of a grant.
- The environment of a team is `production` when one of its grants is on a
  production connection. A team with no access is `staging`.

The new row has `source = manual` and `created_by` = the approver. A removal
sets `is_deleted` and `deleted_at`. Both access models work (`teams.use_v2`).

#### A new person

`POST /people` adds an enabled requester and, in the same transaction, each
team of `teams`. The checks after step 7 of section 10.6:

1. QueryHub has the person and the person is enabled: 409 `person_exists`.
   Add a team with the membership route. Disabled: 403 `needs_human`.
2. Slack `users.info`. An unknown, deleted, bot or app account gets 403
   `slack_account_invalid`. A Slack error gets 502 `upstream`. Try again with
   the same `Idempotency-Key`.
3. `web_allowed_email_domain` is set and the Slack email is outside it, or
   Slack shows no email: 403 `outside_domain`. An empty setting checks
   nothing.
4. `onBehalfOf` holds an approval role (an admin or a pod lead): else 403
   `approver_out_of_scope`.
5. Each team goes through the rules of the membership route. A missing team
   gets 404 `not_found`.

A `local:` account gets 400, because it has a password. A person adds it in
the QueryHub UI. The requester row records the approver as `added_by`. The
migration-109 trigger makes the principal, so the memberships follow in the
same transaction.

### 10.6 The order of checks

A write call goes through these steps. The first step that refuses ends the
call.

1. The gate (section 10.2).
2. `service_access_write` is `off`: 403 `service_write_disabled`.
3. The service wrote `service_write_max_per_hour` audit rows in the last hour:
   429 `rate_limited`. Refused calls count. This refusal writes no audit row,
   so a leaked key in a loop cannot fill the audit log.
4. No valid `Idempotency-Key` header (1 to 128 printable characters, no
   space): 400. A dry run needs no key.
5. The key came before (section 10.8): the first answer again, or 409
   `idempotency_conflict`.
6. The body: 400 `bad_request`, or 400 with the code of the end check
   (`end_required`, `end_in_past`, `end_too_far`) or `tier_not_allowed`.
7. `onBehalfOf` is not a live person: 403 `approver_invalid`. `onBehalfOf` is
   the subject: 403 `self_grant_refused`. `onBehalfOf` is a Jr DBA and the
   change is not read access that a Jr DBA gives alone (section 3.3): 403
   `approver_out_of_scope`.
8. The subject. QueryHub does not know the person: 404 `not_found`. The person
   is disabled: 403 `needs_human`. A DELETE has no subject check.
9. The connection. Missing or deleted: 404 `not_found`. The control-plane
   database: 403 `forbidden`. A read replica: 400 on POST and PATCH, because
   access goes on its primary.
10. The tier. DDL, RW on a production connection, and any change on a
    super-admin-only connection get 403 `needs_human`. A person does these in
    the QueryHub UI. A DELETE has no tier check, so a service can always take
    access away.
11. The approver. `onBehalfOf` must be an admin, and `admins.can_approve` must
    pass for the tier, the connection and the person. These are the checks of
    the Approve button in Slack. A pod lead who is not an admin gets 403
    `approver_out_of_scope`.
12. The route. A grant that ended: 409 `grant_ended`. A rule that ended: 409
    `rule_ended`. A rule for more than the person can run: 409 `conflict`,
    with `refused`. No live grant or rule: 404 `not_found`.

The team and person routes have no connection. Steps 9 to 12 for them are the
rules of section 10.5, "Team membership" and "A new person".
13. The mode (section 10.7): a plan in shadow and in a dry run. In staging, a
    production connection gets 403 `service_write_staging_only`.
14. The change, its audit row and the kept answer commit in one transaction.
15. After the commit: the DMs (section 10.9).

Each refusal from step 4 on writes one `service_write_refused` audit row,
except in a dry run. The row has the route, the status, the code and the
fields that the call sent. It is in its own transaction, so the refusal stays
on record.

### 10.7 Modes and the dry run

`service_access_write` (migration 228) sets what a write does:

| Value | A write |
|---|---|
| `off` (default) | gets 403 `service_write_disabled`. |
| `shadow` | runs every check, changes nothing and answers 200 with the plan. It writes one `service_write_planned` audit row and keeps the answer. |
| `staging` | changes access on staging connections only. |
| `on` | changes access. |

An unknown value reads as `off`. The environment of a connection comes from
its alias: an alias with `test`, `staging` or `stage` is staging. Every other
alias is production.

A dry run (`"dryRun": true`) works in each mode except `off`. It runs the
checks and answers 200 with `applied: false` and the plan. It writes no audit
row and keeps no answer. `onBehalfOf` is optional in a dry run.
`approverChecked` says whether the approver checks ran.

### 10.8 The Idempotency-Key

The service sends a new `Idempotency-Key` for each change it asks for.
`service_idempotency` (migration 228) keeps each successful answer.

- The same key with the same body: QueryHub sends the first answer again with
  the header `Idempotent-Replay: true`. It writes nothing and sends no DM.
- The same key with another body: 409 `idempotency_conflict`.
- The body hash covers the method, the path and the JSON body. The order of
  the keys and white space do not change it.
- The row is keyed on the service name, not on the key that signed the call.
  A retry after a key rotation still finds it.
- Only a successful answer is kept. A refused call can come again with the
  same key, for example after another approver says yes.
- Rows older than 7 days go when a new row is written.

A lock on the key holds a second call with the same key until the first one
commits. The second call then finds the kept answer.

### 10.9 Messages and audit rows

After each change (not in shadow and not in a dry run):

1. The person who gets or loses access gets the DM of the UI. The text says
   `by <@approver> via <Service>`. An auto-approve change reaches the person
   through the auth-event DM (migration 060).
2. The approver gets a DM: "<Service> used your approval: <change>. Ref:
   <requestRef>. If you did not approve this, tell the DBA team." So a false
   claim shows at once.

The auth-event DM tells the person about a team membership and a new person
too. A new member gets the team DM. A new requester gets the welcome DM.

A DM is best effort. A failed DM does not undo the change.

The audit actor is `svc:<name>`, and the actor name is
`<Service> (for <approver name>)`. Besides the fields of section 10.4, the
details carry `on_behalf_of_name`, `request_ref`, `idempotency_key` and
`reason`.

### 10.10 The DM route (`dm:send`)

`POST /dm` sends a Slack DM. A script on a host uses it, so the script does not
need the bot token. A key can DM only the recipients that the operator binds to
it. A stolen key cannot DM another person.

Create the key on the host:

```bash
python3 scripts/service_key.py create --name <service> \
  --scopes dm:send --dm-to <user id>,<user id> --actor <your principal id>
```

A `dm:send` key has 1 to 10 recipients (Slack user ids). The list does not
change. To change it, create a new key and revoke the old key.

The body is a JSON object:

| Field | Rule |
|---|---|
| `text` | Required. 1 to 3000 characters after trim. |
| `to` | Optional with one recipient. Required with more than one. |
| `username` | Optional. 1 to 40 characters, no control characters. |
| `iconEmoji` | Optional. An emoji name such as `:bell:`. |

The route needs no `Idempotency-Key`. After the gate (section 10.2), the first
check that refuses ends the call:

1. A bad body or an unknown field: 400 `bad_request`. No audit row.
2. `to` is not a recipient of the key: 403 `recipient_not_allowed`.
3. Slack is off on this QueryHub: 503 `slack_unavailable`. No audit row.
4. The service sent `service_dm_max_per_hour` DMs in the last hour: 429
   `rate_limited`, with `Retry-After: 3600`. Two keys of one service share the
   limit.
5. QueryHub writes the `service_dm` audit row, then sends. So the limit counts
   attempts.
6. Slack refuses the message: 502 `slack_refused`, with the Slack error code.
   Slack does not answer: 503 `slack_unavailable`.

Success is 200 with `{"sent": true, "to": "<id>", "remainingThisHour": <n>}`.

| Audit action | When |
|---|---|
| `service_dm` | Before each send. |
| `service_dm_refused` | A refused recipient or the limit. |
| `service_dm_failed` | The send fails. |

Each row has the fields of section 10.4, `to`, `text_chars`, `text_sha256`,
`username` and `icon_emoji`. No row holds the text, because a DM can carry a
one-time login link.

### 10.11 The SQL routes (`sql:write`)

An operator tool on a host sends one SQL change for a PostgreSQL connection.
QueryHub runs it as the DDL login in the admin role (`super_ddl_role`), shows the
effect and rolls it back. The tool needs no database password.

| Route | Answer |
|---|---|
| `GET /sql/connections` | The connections that take SQL here: `name`, `defaultDatabase`. |
| `POST /sql/try` | 201 with the effect of the SQL. The server keeps no change. |
| `POST /sql/apply` | 202 with `runId`. The SQL of an open try starts for real. |
| `GET /sql/runs/{id}` | The state of one try or apply of this service. |

To open the routes:

1. Create a key: `python3 scripts/service_key.py create --name <service>
   --scopes sql:write --actor <your principal id>`.
2. Write the address of the host in `service_sql_allowed_sources`.
3. Set `service_sql_mode` to `try`. Set it to `on` to allow an apply too.

The body of a try and of an apply is the same JSON object:

| Field | Rule |
|---|---|
| `connection` | Required. The name of the connection. |
| `database` | Optional. The default database of the connection when absent. |
| `sql` | Required. At most 200,000 characters. |
| `client` | Optional. `osUser`, `claudeSession` and `cwd`. QueryHub cannot check them, so the audit row keeps them under `claimed`. |

After the gate (section 10.2), the first check that refuses ends the call:

1. `service_sql_mode` is `off`, or it is `try` and the call is an apply: 403
   `service_sql_disabled`.
2. The address of the TCP connection is not in `service_sql_allowed_sources`: 403
   `source_not_allowed`. A call with an `X-Forwarded-For`, `Forwarded` or
   `X-Real-IP` header gets the same answer. Call QueryHub directly, not through a
   reverse proxy.
3. A bad body or an unknown field: 400 `bad_request`.
4. The connection: 404 when it does not exist. 400 for a read replica or another
   engine. 403 when it is disabled, has no admin role, or is on the server that
   holds QueryHub's own database.
5. The SQL: 400 `sql_refused` for transaction control, a change of a logging
   setting and text that PostgreSQL and QueryHub read in different ways.
6. Four tries, or four applies, run now: 429 `busy`. The service made
   `service_sql_max_per_hour` tries in the last hour: 429 `rate_limited`.
7. An apply has no open try of the same SQL on the same connection and database: 409
   `no_try`. A try is open for one hour. It allows one apply.
8. In a try, the server refuses a statement, or the try takes more than 60 seconds: 422
   `sql_failed`, with `statement` (its number) and `sqlstate`.

A try is a real run, so it takes real locks. The lock timeout is 2 seconds, and
the statement timeout is 30 seconds. `search_path` is `public`.

- `ran: false` means that QueryHub did not run the SQL. A rollback cannot undo it,
  for example `VACUUM`, `CREATE INDEX CONCURRENTLY`, a `DO` block, `COPY` or
  `pg_terminate_backend`. The answer shows the statements only.
- A function that QueryHub cannot read can still act outside the transaction. Read
  the body of a function before you try a call of it.
- The answer has the row count of a `SELECT` or `RETURNING`, not the rows. The rows
  would skip the masking.

An apply runs the SQL that the try stored, not the text of the call. The call only
finds the try. The SQL runs in one transaction, with a statement timeout of 10
minutes. SQL that cannot run in a transaction has no time limit, and each statement
commits alone. Ask `GET /sql/runs/{id}` for the end:

| `status` | Meaning |
|---|---|
| `running` | The SQL runs. |
| `ok` | The change is permanent. |
| `failed` | The server refused a statement. In one transaction, nothing stays. Without a transaction, the statements before `statement` stay. |
| `unknown` | QueryHub cannot know the result. Check the server. QueryHub does not run the SQL again. |

`unknown` has two causes. QueryHub lost the connection during the SQL, or QueryHub
stopped before the SQL ended. A restart waits 330 seconds for a running apply. So look
at `serviceSqlRunning` in `/readyz` before a restart: it is absent when no apply runs.

No route stops an apply. Stop its process on the server. Its `application_name` is
`queryhub:service-sql-apply`.

Each apply sends a DM to every super-admin at its start and at its end. The sender name
is `opsql`, which needs the Slack scope `chat:write.customize`. The DMs of one
hour go in one thread. The first DM has the server, the database and the SQL without its
`SET LOCAL ROLE` steps. The key, the caller and the full SQL are in the audit row. The SQL
runs also when Slack does not answer.

One row of `service_sql_run` is one try. It keeps the statements encrypted for one
hour, because SQL can carry a password. Each other copy hides the password.

| Audit action | When |
|---|---|
| `opsql_try` | Before each try. |
| `opsql_apply_started` | Before each apply. It commits with the use of the try, so with no row no SQL runs. |
| `opsql_apply` | At the end of each apply, with `result`: `ok`, `failed` or `unknown`. |
| `opsql_refused` | Each 403 after the gate, each 409 and each 429. `route` says which call. |

The details have the fields of section 10.4, `source`, `claimed`, `connection`,
`database`, `role`, `sql`, `autocommit`, `ran` and `run_id`.

---

## 11. Owners and lead approvers

A team owns a target or a database on it. The lead of that team approves the
requests to it, from any requester, up to the fleet ceiling (default RO).
Ownership gives the owner team read access, and nothing above it. A
trigger (migration 236) keeps one RO team grant (`owner_derived`) for each
ownership row. A target owner gets RO on every database. A database owner
gets RO on that database. When the ownership row goes, the trigger revokes
only that grant. It never touches a hand-made grant. The trigger runs at
commit, so "set the owner" keeps the grant of a team that stays owner. A
target that had an owner keeps a revoked grant row: disable it, do not
delete it.
`src/queryhub/ownership.py` holds the rules.
`src/queryhub/owner_approvers.py` turns them into approver rows.

### 11.1 The rules

1. The owner of a target (`target_team`) owns every database on it. A new
   database belongs to the owner too.
2. A target has no owner or one owner. Three older targets still have two
   owner rows. The rule applies to new writes only.
3. A database can belong to another team. This is an override
   (`target_database_team`, one per database).
4. When the target owner changes, the overrides stay.
5. An override to the owner team is refused: "already belongs to the owner".
6. When a team becomes the owner, its own overrides on that target are
   deleted in the same transaction. The other overrides stay. Clearing the
   owner deletes no override. When a sync maintains one of the deleted
   overrides, the owner change is refused with a 409.
7. An override to a team with no enabled lead leaves the database to the
   admins. It does not fall back to the lead of the owner. The API returns
   a warning.
8. Two triggers (migration 229) refuse a second owner and an override to the
   owner team, also for a write from psql.
9. An override is refused on Athena and ClickHouse targets (409, and the
   trigger refuses it too). There a two-part name like `otherdb.tbl` reaches
   another database. So a database is not an isolation boundary, and an
   override could be bypassed. PostgreSQL opens one connection per database.
   SQL Server blocks `USE` and names of three parts or more. Overrides work
   on these two engines.

A row with a `source` belongs to a sync. The screen does not change it.

A hand-made approver row for the whole target, with no exclusions, keeps
every database. The reconcile does not change it. On a target with
overrides, each owner change returns a warning that names this person.

### 11.2 The approver rows

- The lead of the owner gets one row for the whole target. Its
  `excluded_databases` lists every override database on the target.
- The lead of an override team gets one row per database
  (`scope_database_name`).
- A changed ceiling or a changed exclusion list revokes the row and writes a
  new one. Role rows do not change in place.
- With no overrides, the rows are the same as before migration 229.

### 11.3 How routing reads the database

`access.row_admits_database` decides for every approval path
(`access.can_approve`, `approves_target`, `archive_role`):

- A row for one database admits only a request for that database.
- A row with exclusions admits only a request that names a database outside
  the list.
- A request with no database fails closed for both kinds. An admin decides
  it.
- A whole-target row with no exclusions admits as before.

Case. On SQL Server the default collation ignores case, so a request for
`xhcp` reaches the database `XHCP`. Each comparison takes the narrow side:

- The exclusion list ignores case. A request for `xhcp` is excluded when the
  list has `XHCP`. The owner lead cannot reach an override database through
  another spelling.
- A row for one database compares exactly. A name with a different case
  goes to an admin, not to the override lead.

Every caller that builds a request for `admins.can_approve` passes
`database_name`: the queue, the Slack buttons, batches, window requests,
access requests and manual runs.

### 11.4 Window requests

A window request with no database is for the whole target. On a target with
overrides, only an admin decides it. A window request for one database goes
to the lead of the owner of that database. On a target with no overrides,
nothing changes.

### 11.5 The API

- `PUT /admin/connections/{conn}/owner` sets or clears the owner.
- `PUT /admin/connections/{conn}/databases/{db}/owner` sets an override.
- `DELETE /admin/connections/{conn}/databases/{db}/owner` removes one.
- `POST /admin/connections/{conn}/owners` answers 409 when the target has an
  owner.

Each change runs the reconcile for that one target in the same transaction
and writes an audit row: `target_owner_set`, `database_owner_set` or
`database_owner_removed`.

### 11.6 Rollback order

Old code does not read `scope_database_name` or `excluded_databases`. It
reads a row for one database as a row for the whole target, and it ignores
the exclusions. So revert in this order:

1. Copy `scripts/revoke_database_scoped_approvers.py` outside the checkout.
   The revert removes it, and step 4 needs it.
2. Run `scripts/revoke_database_scoped_approvers.py --apply --actor <id>`.
3. Revert the code and restart `queryhub` and `queryhub-web`.
4. Run the script copy with `--apply --actor <id>` again, right after the old
   code is live. Between step 2 and step 3, the daily people sync or an owner
   change on the new code can write a scoped row again.
5. Run `scripts/sync_team_approvers.py --source pod-sync --apply`.

Do not revert migration 229. Its table and columns are additive.
