-- 230: a masking exemption can be for specific people.
--
-- Migration 149 gave an exemption an audience: everyone, super, dba or team.
-- To unmask one column for one person, an operator had to make a team of one.
-- This adds a fifth audience:
--
--   people  the readers whose Slack user id is in audience_user_ids. One or
--           more people. Everyone else keeps full masking.
--
-- pii._load_exemptions reads the new column on every result. The reader stays
-- fail-closed: a people row with no ids applies to nobody, and the constraint
-- below refuses such a row in the first place.
--
-- The auth-event trigger (migration 122) copies the whole row with to_jsonb,
-- so a change to the people list DMs the admins with no trigger change.

ALTER TABLE pii_masking_exemptions
    ADD COLUMN IF NOT EXISTS audience_user_ids text[];

ALTER TABLE pii_masking_exemptions
    DROP CONSTRAINT IF EXISTS pii_masking_exemptions_audience_check;
ALTER TABLE pii_masking_exemptions
    ADD CONSTRAINT pii_masking_exemptions_audience_check
    CHECK (audience IN ('everyone', 'super', 'dba', 'team', 'people'));

DO $$
BEGIN
  IF NOT EXISTS (
      SELECT 1 FROM pg_constraint
       WHERE conname = 'pii_masking_exemptions_people_audience_names_people'
         AND conrelid = 'pii_masking_exemptions'::regclass
  ) THEN
    ALTER TABLE pii_masking_exemptions
      ADD CONSTRAINT pii_masking_exemptions_people_audience_names_people
      CHECK ((audience = 'people')
             = (audience_user_ids IS NOT NULL
                AND cardinality(audience_user_ids) > 0));
  END IF;
END $$;

COMMENT ON COLUMN pii_masking_exemptions.audience IS
    'Who the exemption unmasks for: everyone, super (super-admins), dba '
    '(admin role holders, super-admins included), team (members of '
    'audience_team_id) or people (the Slack user ids in audience_user_ids). '
    'Everyone else keeps full masking. A row where this or super_admin_only '
    'says super applies to super-admins only.';
COMMENT ON COLUMN pii_masking_exemptions.audience_user_ids IS
    'The Slack user ids a people-audience row is for. At least one. NULL for '
    'every other audience.';
