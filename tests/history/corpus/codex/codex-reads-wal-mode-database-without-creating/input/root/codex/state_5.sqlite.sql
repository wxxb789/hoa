PRAGMA journal_mode=WAL;
CREATE TABLE threads (id TEXT, tokens_used INTEGER);
INSERT INTO "threads" VALUES('checkpointed',64);
