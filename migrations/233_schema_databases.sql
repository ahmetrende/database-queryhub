-- The databases of each target that the schema catalog has read, tables or not.
--
-- The catalog listed a target's databases as the distinct database_name values
-- in schema_tables. A database with no table had no row there, so it never
-- showed in the tree, not even after a Refresh: a new, empty database looked
-- like a failed CREATE DATABASE. Every snapshot of a database now writes one
-- row here, and the readers take the union of this table and schema_tables.
--
-- Cascades from target_servers, so deleting a target removes its rows. Nothing
-- here is used for authorization.

CREATE TABLE IF NOT EXISTS schema_databases (
    target_server_id int         NOT NULL REFERENCES target_servers(id) ON DELETE CASCADE,
    database_name    text        NOT NULL,
    snapshot_at      timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (target_server_id, database_name)
);

-- The databases the catalog already holds.
INSERT INTO schema_databases (target_server_id, database_name, snapshot_at)
SELECT target_server_id, database_name, max(snapshot_at)
  FROM schema_tables
 GROUP BY target_server_id, database_name
ON CONFLICT DO NOTHING;
