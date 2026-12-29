CREATE TABLE conversation_parents (conversation_id TEXT PRIMARY KEY, parent_id TEXT NOT NULL);
CREATE TABLE conversation_summaries (conversation_id TEXT PRIMARY KEY, title TEXT NOT NULL DEFAULT '', preview TEXT NOT NULL DEFAULT '', step_count INTEGER NOT NULL DEFAULT 0, last_modified_time DATETIME NOT NULL, workspace_uris TEXT NOT NULL, status TEXT NOT NULL DEFAULT '', source TEXT NOT NULL DEFAULT '', project_id TEXT NOT NULL DEFAULT '', parent_conversation_id TEXT NOT NULL DEFAULT '', nesting_depth INTEGER NOT NULL DEFAULT 0);
INSERT INTO "conversation_summaries" VALUES('conv-jsonl-1','Fix parser','Fixed it',0,'2026-12-01T10:00:00Z','file:///repos/demo-app','IDLE','','proj-demo','',0);
INSERT INTO "conversation_summaries" VALUES('conv-sqlite-2','Audit cache','Cache report',0,'2026-12-02T10:00:00Z','file:///repos/demo-app','IDLE','','proj-demo','conv-jsonl-1',1);
INSERT INTO "conversation_summaries" VALUES('conv-denied-3','Private task','Secret body',0,'2026-12-02T12:00:00Z','file:///repos/private-vault','IDLE','','proj-priv','',0);
CREATE TABLE conversations_fts (conversation_id TEXT, chunk_index INTEGER, chunk_first_step INTEGER, chunk_last_step INTEGER, user_body TEXT, agent_body TEXT);
INSERT INTO "conversations_fts" VALUES('conv-sqlite-2',0,1,2,'Audit cache invalidation','Verified TTL and bounds.');
