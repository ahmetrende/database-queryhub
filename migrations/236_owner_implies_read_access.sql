-- A team that owns a connection, or one database on it, can read it.
--
-- Before this, ownership (target_team, target_database_team) only made the
-- team lead an approver. Read access needed a separate team grant, so a team
-- could own a connection and still get "no access" on it.
--
-- Now the database keeps one read-only team grant per ownership row:
--
--   target_team row           RO on every database of the connection
--   target_database_team row  RO on that one database
--
-- The grant carries owner_derived = true. When the ownership row goes, only
-- that grant is revoked. A grant that a person made by hand is never touched.
-- If the team already has the same RO grant by hand, no second row is added.
--
-- Triggers do the work, so every writer is covered: the admin screens, the
-- owner syncs, the People sync and psql. The triggers are deferred to the
-- commit. "Set the owner" deletes the owner rows and inserts the new ones in
-- one transaction, and a team that stays owner must keep its grant without a
-- revoke and a new grant in between.
--
-- Each grant and each revoke writes an audit_log row in the same
-- transaction. The auth-event triggers on access_grant DM the team members,
-- as for any other grant. The backfill below sets app.auth_dm_suppress, so
-- it sends no DM.

ALTER TABLE access_grant
  ADD COLUMN IF NOT EXISTS owner_derived BOOLEAN NOT NULL DEFAULT FALSE;

COMMENT ON COLUMN access_grant.owner_derived IS
  'TRUE for the RO team grant that ownership gives (target_team or '
  'target_database_team). The owner triggers add and revoke only these rows.';

-- One ownership fact to the grant that matches it. p_database NULL means the
-- connection owner (all databases). Safe to call any number of times.
CREATE OR REPLACE FUNCTION owner_access_reconcile(p_target BIGINT, p_team BIGINT,
                                                  p_database TEXT)
RETURNS void
LANGUAGE plpgsql AS $$
DECLARE
  owns    BOOLEAN;
  new_id  BIGINT;
  old_ids BIGINT[];
BEGIN
  IF p_database IS NULL THEN
    owns := EXISTS (SELECT 1 FROM target_team
                     WHERE target_id = p_target AND team_id = p_team);
  ELSE
    owns := EXISTS (SELECT 1 FROM target_database_team
                     WHERE target_id = p_target AND team_id = p_team
                       AND database_name = p_database);
  END IF;
  owns := owns AND EXISTS (SELECT 1 FROM team
                            WHERE id = p_team AND NOT is_deleted)
               AND EXISTS (SELECT 1 FROM target_servers WHERE id = p_target);

  IF owns THEN
    IF EXISTS (SELECT 1 FROM access_grant
                WHERE team_id = p_team AND target_id = p_target
                  AND database_name IS NOT DISTINCT FROM p_database
                  AND owner_derived AND NOT is_deleted AND revoked_at IS NULL) THEN
      RETURN;
    END IF;
    INSERT INTO access_grant (team_id, target_id, all_databases, database_name,
                              tier, reason, owner_derived)
    VALUES (p_team, p_target, p_database IS NULL, p_database, 'ro',
            CASE WHEN p_database IS NULL THEN 'The team owns this connection.'
                 ELSE 'The team owns this database.' END,
            TRUE)
    ON CONFLICT DO NOTHING
    RETURNING id INTO new_id;
    IF new_id IS NOT NULL THEN
      INSERT INTO audit_log (request_id, actor_slack_id, actor_name, action, details)
      VALUES (NULL, NULL, 'db:' || current_user, 'owner_access_granted',
              jsonb_build_object('grantId', new_id, 'targetId', p_target,
                                 'teamId', p_team, 'database', p_database,
                                 'tier', 'ro',
                                 'application_name',
                                 current_setting('application_name', true)));
    END IF;
  ELSE
    WITH r AS (
      UPDATE access_grant
         SET revoked_at = now(), updated_at = now()
       WHERE team_id = p_team AND target_id = p_target
         AND database_name IS NOT DISTINCT FROM p_database
         AND owner_derived AND NOT is_deleted AND revoked_at IS NULL
      RETURNING id)
    SELECT array_agg(id ORDER BY id) INTO old_ids FROM r;
    IF old_ids IS NOT NULL THEN
      INSERT INTO audit_log (request_id, actor_slack_id, actor_name, action, details)
      VALUES (NULL, NULL, 'db:' || current_user, 'owner_access_revoked',
              jsonb_build_object('grantIds', to_jsonb(old_ids), 'targetId', p_target,
                                 'teamId', p_team, 'database', p_database,
                                 'application_name',
                                 current_setting('application_name', true)));
    END IF;
  END IF;
END;
$$;

CREATE OR REPLACE FUNCTION target_team_owner_access() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP IN ('INSERT', 'UPDATE') THEN
    PERFORM owner_access_reconcile(NEW.target_id, NEW.team_id, NULL);
  END IF;
  IF TG_OP IN ('DELETE', 'UPDATE') THEN
    PERFORM owner_access_reconcile(OLD.target_id, OLD.team_id, NULL);
  END IF;
  RETURN NULL;
END;
$$;

CREATE OR REPLACE FUNCTION target_database_team_owner_access() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP IN ('INSERT', 'UPDATE') THEN
    PERFORM owner_access_reconcile(NEW.target_id, NEW.team_id, NEW.database_name);
  END IF;
  IF TG_OP IN ('DELETE', 'UPDATE') THEN
    PERFORM owner_access_reconcile(OLD.target_id, OLD.team_id, OLD.database_name);
  END IF;
  RETURN NULL;
END;
$$;

DROP TRIGGER IF EXISTS target_team_owner_access ON target_team;
CREATE CONSTRAINT TRIGGER target_team_owner_access
  AFTER INSERT OR UPDATE OR DELETE ON target_team
  DEFERRABLE INITIALLY DEFERRED
  FOR EACH ROW EXECUTE FUNCTION target_team_owner_access();

DROP TRIGGER IF EXISTS target_database_team_owner_access ON target_database_team;
CREATE CONSTRAINT TRIGGER target_database_team_owner_access
  AFTER INSERT OR UPDATE OR DELETE ON target_database_team
  DEFERRABLE INITIALLY DEFERRED
  FOR EACH ROW EXECUTE FUNCTION target_database_team_owner_access();

-- Backfill the owners of today. No DM: the teams already work on these
-- connections, and a burst of DMs would say nothing new.
SET LOCAL app.auth_dm_suppress = 'on';
SELECT owner_access_reconcile(target_id, team_id, NULL) FROM target_team;
SELECT owner_access_reconcile(target_id, team_id, database_name)
  FROM target_database_team;
