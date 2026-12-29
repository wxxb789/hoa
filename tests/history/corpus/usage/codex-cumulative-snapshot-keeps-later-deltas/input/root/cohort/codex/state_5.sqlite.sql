CREATE TABLE threads (id TEXT, cwd TEXT, rollout_path TEXT, thread_source TEXT, agent_role TEXT, model TEXT, model_provider TEXT, tokens_used INTEGER);
INSERT INTO "threads" VALUES('sql-1','/work/demo','','cli','default','fixture-model','acme',500);
INSERT INTO "threads" VALUES('cum-1','/work/demo','{root}/cohort/codex/rollout-cumulative.jsonl','cli','default','fixture-model','acme',999);
