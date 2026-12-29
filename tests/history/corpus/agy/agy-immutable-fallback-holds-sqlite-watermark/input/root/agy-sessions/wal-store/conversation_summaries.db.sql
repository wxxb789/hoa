PRAGMA journal_mode=WAL;
CREATE TABLE conversation_summaries (conversation_id TEXT PRIMARY KEY, title TEXT NOT NULL DEFAULT '', preview TEXT NOT NULL DEFAULT '', step_count INTEGER NOT NULL DEFAULT 0, last_modified_time DATETIME NOT NULL, workspace_uris TEXT NOT NULL, status TEXT NOT NULL DEFAULT '', source TEXT NOT NULL DEFAULT '', project_id TEXT NOT NULL DEFAULT '', parent_conversation_id TEXT NOT NULL DEFAULT '', nesting_depth INTEGER NOT NULL DEFAULT 0);
INSERT INTO "conversation_summaries" VALUES('conv-base','Base task','Base answer',0,'2026-12-01T10:00:00Z','file:///repos/wal-app','IDLE','','proj-wal','',0);
CREATE TABLE conversations_fts (conversation_id TEXT, chunk_index INTEGER, chunk_first_step INTEGER, chunk_last_step INTEGER, user_body TEXT, agent_body TEXT);
INSERT INTO "conversations_fts" VALUES('conv-base',0,1,2,'Base prompt','Base reply');
