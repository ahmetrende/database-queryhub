-- Partitions, sequences, triggers and user-defined types in the schema catalog.
--
-- The navigator tree shows them under each database (gap A2, row 2.10). The
-- hourly snapshot writes them with the RO credential, in the same transaction
-- as the tables, as a diff: an unchanged row costs no write.
--
-- schema_tables does not change. Partition children stay out of the table list,
-- and their own rows go here, keyed by their parent.
--
-- Both tables cascade from target_servers, so deleting a target removes them.
-- Nothing here is used for authorization.

CREATE TABLE IF NOT EXISTS schema_partitions (
    id               bigserial PRIMARY KEY,
    target_server_id int  NOT NULL REFERENCES target_servers(id) ON DELETE CASCADE,
    database_name    text NOT NULL,
    -- The direct parent. A nested partition names the partition above it.
    parent_schema    text NOT NULL,
    parent_name      text NOT NULL,
    -- PostgreSQL: the child table. SQL Server: the partition number as text,
    -- with schema_name = parent_schema.
    schema_name      text NOT NULL,
    partition_name   text NOT NULL,
    partition_number int,
    -- PostgreSQL: pg_get_expr(relpartbound). SQL Server: "<= v" or ">= v".
    bound            text,
    row_estimate     bigint,
    total_bytes      bigint,
    -- True when the child is partitioned itself.
    is_partitioned   boolean NOT NULL DEFAULT false,
    snapshot_at      timestamptz NOT NULL DEFAULT now(),
    UNIQUE (target_server_id, database_name, parent_schema, parent_name,
            schema_name, partition_name)
);

CREATE TABLE IF NOT EXISTS schema_objects (
    id               bigserial PRIMARY KEY,
    target_server_id int  NOT NULL REFERENCES target_servers(id) ON DELETE CASCADE,
    database_name    text NOT NULL,
    object_kind      text NOT NULL
                     CHECK (object_kind IN ('sequence', 'trigger', 'type')),
    -- '' for a SQL Server database-level trigger, which has no schema.
    schema_name      text NOT NULL,
    object_name      text NOT NULL,
    -- The table or view of a trigger. '' for every other row, so that the
    -- unique key below has no NULL in it.
    parent_name      text NOT NULL DEFAULT '',
    -- Display facts per kind, for the hover:
    --   sequence: type, start, inc, min, max, cycle (no current value: it
    --             changes all the time and would rewrite the row each hour)
    --   trigger:  timing, events, enabled, level, fn
    --   type:     kind, summary
    detail           jsonb NOT NULL DEFAULT '{}'::jsonb,
    snapshot_at      timestamptz NOT NULL DEFAULT now(),
    UNIQUE (target_server_id, database_name, object_kind, schema_name,
            object_name, parent_name)
);

-- No extra index: both UNIQUE keys start with (target_server_id,
-- database_name), which is how every reader and the snapshot look rows up.
