-- 246: one DM for one restart (service_restart.py).
--
-- A deploy restarts the bot and the web app. Each process told the admins by
-- itself, so one deploy sent two DMs. Each process now writes its row here and
-- waits. The first process that wakes takes every row that is not announced
-- and sends one line for all of them.
--
-- One row for each service. A restart writes over the row of its service.
CREATE TABLE IF NOT EXISTS service_restart_notice (
    service      text        PRIMARY KEY,
    started_at   timestamptz NOT NULL DEFAULT NOW(),
    build        text,
    -- NULL until a process puts this restart in a DM.
    announced_at timestamptz
);

COMMENT ON TABLE service_restart_notice IS
    'The last start of each QueryHub process. announced_at is NULL until the '
    'restart DM names that start.';
