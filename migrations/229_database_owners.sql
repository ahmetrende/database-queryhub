-- 229: owners per database, and approver rows scoped to a database.
--
-- The model (docs/AUTH.md, "Owners and lead approvers"):
--
-- 1. A target has no owner or one owner (`target_team`). That team owns
--    every database on the target, new databases too.
-- 2. A database can name another team (`target_database_team`). This is an
--    override: that team owns that database.
-- 3. The lead of the target owner approves on the whole target, except the
--    override databases. The lead of an override team approves on that one
--    database. `role_assignment` gets three columns for this.
--
-- Behaviour-neutral on its own. Every existing role row gets
-- all_databases = TRUE and an empty exclusion list, which is what it means
-- today. No override exists until a person writes one.
--
-- Three live targets have two owners in `target_team`. The triggers below
-- refuse only NEW writes, so their rows stay. A unique index on
-- target_team (target_id) waits until those three are resolved.
--
-- An override is refused on Athena and ClickHouse targets. There a two-part
-- name (`otherdb.tbl`) reaches another database, so a database is not an
-- isolation boundary and an override could be bypassed.

-- The ALTER TABLE and the index rebuild below take ACCESS EXCLUSIVE on
-- role_assignment. Every approval check reads that table. Without a timeout,
-- one long open transaction would hold the migration, and every approval
-- check would queue behind it. The runner already sets lock_timeout to 3s
-- for the session (scripts/apply_migrations.py). This line keeps the same
-- limit when somebody runs the file by hand. With the timeout, the file
-- fails instead. The ledger has no row for it then, so it can run again.
SET LOCAL lock_timeout = '3s';

-- ---------------------------------------------------------------------------
-- target_database_team: the overrides
-- ---------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS target_database_team (
  target_id     BIGINT      NOT NULL REFERENCES target_servers (id) ON DELETE CASCADE,
  database_name TEXT        NOT NULL CHECK (database_name <> ''),
  team_id       BIGINT      NOT NULL REFERENCES team (id)           ON DELETE RESTRICT,
  -- Which sync owns this row, or NULL when a person set it by hand. Same
  -- rule as target_team.source.
  source        TEXT,
  created_by    BIGINT      REFERENCES principal (id) ON DELETE SET NULL,
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (target_id, database_name)
);

CREATE INDEX IF NOT EXISTS idx_target_database_team_team
    ON target_database_team (team_id);

COMMENT ON TABLE target_database_team IS
  'A database that belongs to another team than the owner of its target '
  '(target_team). One override per database. Grants nothing: the lead of '
  'the team approves requests to this database (owner_approvers.py). '
  'Refused on Athena and ClickHouse targets (trigger target_database_team_guard).';
COMMENT ON COLUMN target_database_team.database_name IS
  'The database name as stored. The override lead row compares it exactly. '
  'The exclusion list of the owner lead row compares it without case.';
COMMENT ON COLUMN target_database_team.team_id IS
  'The team that owns this database. Never an owner of the same target in '
  'target_team (trigger target_database_team_guard).';
COMMENT ON COLUMN target_database_team.source IS
  'The sync that maintains this row, or NULL for a row set by hand.';

COMMENT ON TABLE target_team IS
  'The team that owns a target, and so every database on it. One owner per '
  'target for new writes (trigger target_team_guard). Three older targets '
  'still have two rows. Grants nothing: the lead of the team approves '
  'requests to the target (owner_approvers.py). A database can name another '
  'team in target_database_team.';

-- ---------------------------------------------------------------------------
-- role_assignment: a database scope and an exclusion list
-- ---------------------------------------------------------------------------

ALTER TABLE role_assignment
  ADD COLUMN IF NOT EXISTS all_databases BOOLEAN NOT NULL DEFAULT TRUE;
ALTER TABLE role_assignment
  ADD COLUMN IF NOT EXISTS scope_database_name TEXT;
ALTER TABLE role_assignment
  ADD COLUMN IF NOT EXISTS excluded_databases TEXT[] NOT NULL DEFAULT '{}';

DO $$
BEGIN
  IF NOT EXISTS (
      SELECT 1 FROM pg_constraint
       WHERE conname = 'role_assignment_database_wildcard'
         AND conrelid = 'role_assignment'::regclass
  ) THEN
    ALTER TABLE role_assignment
      ADD CONSTRAINT role_assignment_database_wildcard
      CHECK (all_databases = (scope_database_name IS NULL));
  END IF;

  IF NOT EXISTS (
      SELECT 1 FROM pg_constraint
       WHERE conname = 'role_assignment_database_needs_target'
         AND conrelid = 'role_assignment'::regclass
  ) THEN
    ALTER TABLE role_assignment
      ADD CONSTRAINT role_assignment_database_needs_target
      CHECK (all_databases OR scope_target_id IS NOT NULL);
  END IF;

  IF NOT EXISTS (
      SELECT 1 FROM pg_constraint
       WHERE conname = 'role_assignment_exclusions_need_whole_target'
         AND conrelid = 'role_assignment'::regclass
  ) THEN
    ALTER TABLE role_assignment
      ADD CONSTRAINT role_assignment_exclusions_need_whole_target
      CHECK (cardinality(excluded_databases) = 0
             OR (all_databases AND scope_target_id IS NOT NULL));
  END IF;

  -- can_approve reads the database scope on approver rows only. On any other
  -- role it would limit nothing, so it is refused (the same reason as
  -- role_assignment_ceiling_is_enforceable, migration 110). This also keeps
  -- admin rows fleet-wide (role_assignment_admin_is_fleet_wide, 106).
  IF NOT EXISTS (
      SELECT 1 FROM pg_constraint
       WHERE conname = 'role_assignment_database_scope_is_approver'
         AND conrelid = 'role_assignment'::regclass
  ) THEN
    ALTER TABLE role_assignment
      ADD CONSTRAINT role_assignment_database_scope_is_approver
      CHECK ((all_databases AND cardinality(excluded_databases) = 0)
             OR role = 'approver');
  END IF;
END $$;

COMMENT ON COLUMN role_assignment.all_databases IS
  'TRUE = the row covers every database in its target scope. FALSE = only '
  'scope_database_name. Only approver rows can be FALSE.';
COMMENT ON COLUMN role_assignment.scope_database_name IS
  'The one database an approver row covers, or NULL for every database. '
  'Needs scope_target_id. Compared exactly with requests.database_name. A '
  'request with no database is not covered.';
COMMENT ON COLUMN role_assignment.excluded_databases IS
  'Databases a whole-target approver row does not cover: the databases that '
  'another team owns (target_database_team). When it is not empty, a request '
  'with no database is not covered.';

-- One live row per person, role and scope, now with the database in the
-- scope: one lead can approve several override databases on one target. For
-- the rows that exist today the database is NULL, so the index is exactly as
-- strict for them as it was.
DO $$
DECLARE
  def TEXT;
BEGIN
  SELECT pg_get_indexdef(c.oid) INTO def
    FROM pg_class c
   WHERE c.relname = 'role_assignment_live_uq' AND c.relkind = 'i';
  IF def IS NULL OR position('scope_database_name' IN def) = 0 THEN
    DROP INDEX IF EXISTS role_assignment_live_uq;
    CREATE UNIQUE INDEX role_assignment_live_uq
      ON role_assignment (principal_id, role, scope_team_id, scope_target_id,
                          scope_database_name)
      NULLS NOT DISTINCT
      WHERE NOT is_deleted AND revoked_at IS NULL;
  END IF;
END $$;

COMMENT ON INDEX role_assignment_live_uq IS
  'One live role row per person, role and scope (team, target, database). '
  'Revoked and soft-deleted rows are outside it, so the history of who could '
  'approve what is kept.';

-- ---------------------------------------------------------------------------
-- Triggers: the ownership rules, for every writer (psql included)
-- ---------------------------------------------------------------------------
--
-- Both triggers take pg_advisory_xact_lock(728229, target_id). 728229 is the
-- lock class for ownership writes on one target. src/queryhub/ownership.py
-- takes the same lock first, so two writers on one target run one after the
-- other and each sees the other's rows.

CREATE OR REPLACE FUNCTION target_team_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  -- An UPDATE that keeps the target and the team (for example a new source)
  -- adds no owner. It must work on the older two-owner targets too.
  IF TG_OP = 'UPDATE' AND NEW.target_id = OLD.target_id
     AND NEW.team_id = OLD.team_id THEN
    RETURN NEW;
  END IF;

  PERFORM pg_advisory_xact_lock(728229, NEW.target_id::int);

  -- For an UPDATE, the row itself is still in the table with its OLD values.
  -- It is not a second owner, so it is left out.
  IF EXISTS (
      SELECT 1 FROM target_team tt
       WHERE tt.target_id = NEW.target_id
         AND tt.team_id <> NEW.team_id
         AND (TG_OP = 'INSERT'
              OR NOT (tt.target_id = OLD.target_id AND tt.team_id = OLD.team_id))
  ) THEN
    RAISE EXCEPTION 'target % already has an owner team: a target has one owner',
                    NEW.target_id
      USING ERRCODE = 'check_violation';
  END IF;

  IF EXISTS (
      SELECT 1 FROM target_database_team d
       WHERE d.target_id = NEW.target_id AND d.team_id = NEW.team_id
  ) THEN
    RAISE EXCEPTION 'team % has a database override on target %: remove the '
                    'override first, an override cannot name the target owner',
                    NEW.team_id, NEW.target_id
      USING ERRCODE = 'check_violation';
  END IF;

  RETURN NEW;
END $$;

CREATE OR REPLACE FUNCTION target_database_team_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
  eng TEXT;
BEGIN
  PERFORM pg_advisory_xact_lock(728229, NEW.target_id::int);

  -- On Athena and ClickHouse a two-part name reaches another database, so
  -- an override there could be bypassed (ownership.SHARED_DATABASE_ENGINES).
  SELECT lower(ts.engine) INTO eng
    FROM target_servers ts WHERE ts.id = NEW.target_id;
  IF eng IN ('athena', 'clickhouse') THEN
    RAISE EXCEPTION 'target % runs on %: a query there can read every database, '
                    'so a database cannot have its own owner team',
                    NEW.target_id, eng
      USING ERRCODE = 'check_violation';
  END IF;

  IF EXISTS (
      SELECT 1 FROM target_team tt
       WHERE tt.target_id = NEW.target_id AND tt.team_id = NEW.team_id
  ) THEN
    RAISE EXCEPTION 'database % on target % already belongs to its owner team %: '
                    'an override cannot name the target owner',
                    NEW.database_name, NEW.target_id, NEW.team_id
      USING ERRCODE = 'check_violation';
  END IF;

  RETURN NEW;
END $$;

DROP TRIGGER IF EXISTS target_team_guard ON target_team;
CREATE TRIGGER target_team_guard
  BEFORE INSERT OR UPDATE ON target_team
  FOR EACH ROW EXECUTE FUNCTION target_team_guard();

DROP TRIGGER IF EXISTS target_database_team_guard ON target_database_team;
CREATE TRIGGER target_database_team_guard
  BEFORE INSERT OR UPDATE ON target_database_team
  FOR EACH ROW EXECUTE FUNCTION target_database_team_guard();

COMMENT ON FUNCTION target_team_guard() IS
  'Refuses a second owner team on a target, and an owner that already has a '
  'database override on that target. Rows that existed before migration 229 '
  'stay, because the trigger fires on writes only.';
COMMENT ON FUNCTION target_database_team_guard() IS
  'Refuses an override whose team is an owner of the same target, and an '
  'override on an Athena or ClickHouse target.';
