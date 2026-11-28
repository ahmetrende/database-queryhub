-- Each approved request runs in its own worker process (exec_worker.py).
-- The seeds hold the code defaults, so the admin UI can show and change them.
INSERT INTO bot_config (key, value, description) VALUES
    ('exec_isolation', 'process',
     'Where an approved request runs. process = its own worker process, so one heavy result cannot freeze the bot or the web. thread = a thread of the process, as before.'),
    ('exec_job_budget_sec', '600',
     'Seconds one request may take in its worker: query, result file and delivery. A worker that runs longer is killed, its backend is stopped and the request fails. 60 to execution_lease_sec minus 60.'),
    ('exec_max_running_per_person', '2',
     'Requests of one person that run at the same time in one process. More wait in order. 0 = no cap.')
ON CONFLICT (key) DO NOTHING;
