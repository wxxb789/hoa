CREATE TABLE threads (id TEXT, cwd TEXT, rollout_path TEXT, thread_source TEXT, agent_role TEXT);
INSERT INTO "threads" VALUES('pruned','\\?\C:\src\Demo','{root}/codex # history/rollout-gone.jsonl','user',NULL);
INSERT INTO "threads" VALUES('clean-review','\\?\C:\src\Demo',NULL,'subagent','review');
INSERT INTO "threads" VALUES('failed-explorer','\\?\C:\src\Demo',NULL,'subagent','explorer');
INSERT INTO "threads" VALUES('preferred','\\?\C:\src\Demo','rollout-preferred.jsonl','subagent','worker');
INSERT INTO "threads" VALUES('excluded','\\?\C:\src\Demo\Excluded',NULL,'user',NULL);
