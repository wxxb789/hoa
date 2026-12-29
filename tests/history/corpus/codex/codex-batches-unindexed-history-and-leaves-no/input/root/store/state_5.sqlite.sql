PRAGMA journal_mode=WAL;
CREATE TABLE threads (id TEXT, cwd TEXT, rollout_path TEXT, thread_source TEXT, agent_role TEXT);
-- 503 indexed threads: more than one 500-id query batch.
WITH RECURSIVE n(i) AS (SELECT 0 UNION ALL SELECT i + 1 FROM n WHERE i < 502)
INSERT INTO threads (id, cwd) SELECT printf('thread-%03d', i), '/repo' FROM n;
