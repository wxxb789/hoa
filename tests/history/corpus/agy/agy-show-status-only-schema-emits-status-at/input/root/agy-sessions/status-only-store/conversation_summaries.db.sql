CREATE TABLE conversation_summaries (conversation_id TEXT PRIMARY KEY, workspace_uris TEXT, status TEXT);
INSERT INTO "conversation_summaries" VALUES('conv-status-only','file:///repos/status-app','CANCELED');
