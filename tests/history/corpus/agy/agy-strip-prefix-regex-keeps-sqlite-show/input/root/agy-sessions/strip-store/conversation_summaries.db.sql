CREATE TABLE conversation_summaries (conversation_id TEXT PRIMARY KEY, title TEXT NOT NULL DEFAULT '', preview TEXT NOT NULL DEFAULT '', step_count INTEGER NOT NULL DEFAULT 0, last_modified_time DATETIME NOT NULL, workspace_uris TEXT NOT NULL, status TEXT NOT NULL DEFAULT '', source TEXT NOT NULL DEFAULT '', project_id TEXT NOT NULL DEFAULT '', parent_conversation_id TEXT NOT NULL DEFAULT '', nesting_depth INTEGER NOT NULL DEFAULT 0);
INSERT INTO "conversation_summaries" VALUES('conv-strip-only-user','Fallback title text','Fallback preview text',0,'2026-12-10T10:00:00Z','file:///repos/strip-app','ERROR','','proj-strip','',0);
INSERT INTO "conversation_summaries" VALUES('conv-strip-user-with-agent','Title with agent','Preview with agent',0,'2026-12-10T10:01:00Z','file:///repos/strip-app','ERROR','','proj-strip','',0);
INSERT INTO "conversation_summaries" VALUES('conv-strip-only-user-idle','Fallback title idle','Fallback preview idle',0,'2026-12-10T10:02:00Z','file:///repos/strip-app','IDLE','','proj-strip','',0);
CREATE TABLE conversations_fts (conversation_id TEXT, chunk_index INTEGER, chunk_first_step INTEGER, chunk_last_step INTEGER, user_body TEXT, agent_body TEXT);
INSERT INTO "conversations_fts" VALUES('conv-strip-only-user',0,0,0,'[WRAPPER_ONLY]','');
INSERT INTO "conversations_fts" VALUES('conv-strip-user-with-agent',0,0,1,'[WRAPPER_ONLY]','Surviving agent reply');
INSERT INTO "conversations_fts" VALUES('conv-strip-only-user-idle',0,0,0,'[WRAPPER_ONLY]','');
