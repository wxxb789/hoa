CREATE TABLE threads (id TEXT, cwd TEXT, rollout_path TEXT, thread_source TEXT, agent_role TEXT, model TEXT, model_provider TEXT, tokens_used INTEGER);
INSERT INTO "threads" VALUES('thread-main','/work/demo','sessions/2026/12/01/rollout-2026-12-01T10-00-00-thread-main.jsonl','cli',NULL,'fixture-model','acme',180);
