CREATE TABLE threads (id TEXT, cwd TEXT, rollout_path TEXT, thread_source TEXT, agent_role TEXT, model TEXT, model_provider TEXT, tokens_used INTEGER);
INSERT INTO "threads" VALUES('thread-old','/work/demo','sessions/2026/12/01/rollout-2026-12-01T09-00-00-thread-old.jsonl','cli',NULL,'fixture-model','acme',60);
INSERT INTO "threads" VALUES('thread-child','/work/demo','sessions/2026/12/01/rollout-2026-12-01T10-05-00-thread-child.jsonl','cli',NULL,'fixture-model','acme',36);
