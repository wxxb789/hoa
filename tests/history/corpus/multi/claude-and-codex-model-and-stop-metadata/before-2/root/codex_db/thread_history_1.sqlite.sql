CREATE TABLE thread_items (thread_id TEXT, rollout_ordinal INTEGER, item_type TEXT, item_json TEXT);
INSERT INTO "thread_items" VALUES('sub-aborted',0,'userMessage','{"text": "Check"}');
CREATE TABLE thread_turns (thread_id TEXT, turn_id TEXT, rollout_ordinal INTEGER, rollout_end_ordinal INTEGER, status TEXT, error_json TEXT);
INSERT INTO "thread_turns" VALUES('sub-aborted','t1',0,1,'interrupted',NULL);
