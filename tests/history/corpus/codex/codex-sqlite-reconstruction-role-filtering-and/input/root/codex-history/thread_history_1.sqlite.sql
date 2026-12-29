CREATE TABLE thread_items (thread_id TEXT, rollout_ordinal INTEGER, item_type TEXT, item_json TEXT);
INSERT INTO "thread_items" VALUES('pruned',1,'commandExecution','{"command": "check", "exitCode": 9, "aggregatedOutput": "failed: {gh-token-a}"}');
INSERT INTO "thread_items" VALUES('pruned',0,'userMessage','{"content": [{"type": "text", "text": "# AGENTS.md instructions for the repo\n\n<INSTRUCTIONS>INTERNAL_RULES</INSTRUCTIONS>"}, {"type": "text", "text": "<environment_context>INTERNAL_ENV</environment_context>\nCheck private.example"}]}');
INSERT INTO "thread_items" VALUES('clean-review',0,'agentMessage','{"text": "Clean internal review"}');
INSERT INTO "thread_items" VALUES('failed-explorer',0,'mcpToolCall','{"server": "mock", "tool": "inspect", "status": "completed", "result": {"content": [], "isError": true}}');
INSERT INTO "thread_items" VALUES('preferred',0,'agentMessage','{"text": "Stale database copy"}');
INSERT INTO "thread_items" VALUES('excluded',0,'agentMessage','{"text": "Out of scope"}');
