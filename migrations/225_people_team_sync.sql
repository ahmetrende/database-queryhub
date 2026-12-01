-- Pod membership from the People directory (people_sync.py).
--
-- A daily job reads the People API and keeps the pod teams (team.source
-- 'pod-sync') in line with it:
--
--   * Adds and lead changes apply at once. A membership that the job adds
--     carries source 'people'. A manual membership that People confirms is
--     adopted: its source changes to 'people', and nothing else changes.
--   * A removal, or the old half of a pod move, waits for a super-admin. The
--     job stores the list in people_sync_hold and sends one Slack card. The
--     job removes only rows with source 'people'. A manual row stays.
--   * A person whose Slack account is deleted is disabled at once. Grants,
--     roles, memberships and history stay. More than
--     people_sync_max_disable such people in one run disables nobody, and
--     the run reports them instead.

ALTER TABLE team_member  DROP CONSTRAINT IF EXISTS team_member_source_check;
ALTER TABLE team_member  ADD  CONSTRAINT team_member_source_check
    CHECK (source IN ('manual', 'idp', 'people'));
ALTER TABLE team_members DROP CONSTRAINT IF EXISTS team_members_source_check;
ALTER TABLE team_members ADD  CONSTRAINT team_members_source_check
    CHECK (source IN ('manual', 'idp', 'people'));

COMMENT ON COLUMN team_member.source IS
  'manual = an admin or an import added the row. idp = the company-SSO group '
  'sync added it at login (idp_group_sync.py). people = the People directory '
  'sync added or confirmed it (people_sync.py). Each sync removes only its own rows.';

-- One row per removal list that waits for a decision.
--   removals  [{team_id, team, principal_id, person, slack_id, move_to}], sorted.
--   key       the sorted "team_id:principal_id" pairs. The same list on the next
--             run finds this row and does not send a second card.
--   cards     where each super-admin's card was posted, so one decision can
--             close the others.
CREATE TABLE IF NOT EXISTS people_sync_hold (
    id                  BIGSERIAL PRIMARY KEY,
    removals            JSONB  NOT NULL CHECK (jsonb_typeof(removals) = 'array'
                                               AND jsonb_array_length(removals) > 0),
    key                 TEXT[] NOT NULL CHECK (cardinality(key) > 0),
    status              TEXT   NOT NULL DEFAULT 'pending'
                            CHECK (status IN ('pending', 'approved', 'rejected', 'superseded')),
    first_held_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_held_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    cards               JSONB NOT NULL DEFAULT '[]'::jsonb,
    decided_by_slack_id TEXT,
    decided_by_name     TEXT,
    decided_at          TIMESTAMPTZ,
    applied_at          TIMESTAMPTZ,
    applied_count       INT
);

CREATE INDEX IF NOT EXISTS idx_people_sync_hold_status
    ON people_sync_hold (status, last_held_at DESC);

INSERT INTO bot_config (key, value, description) VALUES
  ('people_sync_max_disable', '3',
   'Most people one People sync run may disable because their Slack account is deleted. A run above it disables nobody and reports them.')
ON CONFLICT (key) DO NOTHING;
