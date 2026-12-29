CREATE TABLE thread_items (thread_id TEXT, rollout_ordinal INTEGER, item_type TEXT, item_json TEXT);
INSERT INTO "thread_items" VALUES('stale',0,'userMessage','{"content": [{"type": "text", "text": "RAW_ORDINAL_0"}]}');
INSERT INTO "thread_items" VALUES('stale',1,'userMessage','{"content": [{"type": "text", "text": "RAW_ORDINAL_1"}]}');
INSERT INTO "thread_items" VALUES('stale',2,'userMessage','{"content": [{"type": "text", "text": "RAW_ORDINAL_2"}]}');
INSERT INTO "thread_items" VALUES('fresh',0,'userMessage','{"content": [{"type": "text", "text": "RAW_ORDINAL_0"}]}');
INSERT INTO "thread_items" VALUES('fresh',1,'userMessage','{"content": [{"type": "text", "text": "RAW_ORDINAL_1"}]}');
INSERT INTO "thread_items" VALUES('fresh',2,'userMessage','{"content": [{"type": "text", "text": "RAW_ORDINAL_2"}]}');
