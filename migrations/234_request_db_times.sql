-- When the query really ran on the database, and what the database said when
-- it failed.
--
-- `executed_at` is the moment the executor took the request, before it
-- connected and set its role. `completed_at` comes after the result file and
-- the bookkeeping. Neither is the run on the database, so the request card
-- could not show how long the query itself took.
--
--   db_started_at   just before the first statement went to the database
--   db_finished_at  when the last statement returned (for a read: when the
--                   last row arrived), or when the database raised the error
--   db_error        the database error as the driver gave it, with password
--                   literals masked. Only admins see it. Everybody else keeps
--                   the scrubbed text in error_message.
--
-- Older requests keep NULL: the card then shows no execution time.

ALTER TABLE requests ADD COLUMN IF NOT EXISTS db_started_at  timestamptz;
ALTER TABLE requests ADD COLUMN IF NOT EXISTS db_finished_at timestamptz;
ALTER TABLE requests ADD COLUMN IF NOT EXISTS db_error       text;
