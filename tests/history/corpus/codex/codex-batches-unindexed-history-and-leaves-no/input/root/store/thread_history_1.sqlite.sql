PRAGMA journal_mode=WAL;
CREATE TABLE thread_items (thread_id TEXT, rollout_ordinal INTEGER, item_type TEXT, item_json TEXT);
-- Every thread but the last has one item; thread-502 has none and is skipped.
WITH RECURSIVE n(i) AS (SELECT 0 UNION ALL SELECT i + 1 FROM n WHERE i < 501)
INSERT INTO thread_items SELECT printf('thread-%03d', i), 7, 'agentMessage', json_object('text', printf('thread-%03d', i)) FROM n;
