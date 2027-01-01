-- A console.sqlite3 made by the code from before there were several machines, dumped with iterdump:
-- console/tests/test_machines.py opens it with today's Store.
BEGIN TRANSACTION;
CREATE TABLE conversations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,                    -- its owner, people.id
    title TEXT NOT NULL,                         -- what the person sees and may change
    title_key TEXT NOT NULL,                     -- the title casefolded: unique among the owner's that are not archived
    topic TEXT NOT NULL,                         -- what the Bot knows it by, fixed when it is made
    topic_key TEXT NOT NULL UNIQUE,              -- the topic casefolded, as the Bot keys its sessions
    backend TEXT,
    cwd TEXT,                                    -- NULL: an attached session (only the Bot knows its directory)
    created REAL NOT NULL,
    last_ts REAL NOT NULL,                       -- when a message was last stored in it
    unread INTEGER NOT NULL DEFAULT 0,
    archived INTEGER NOT NULL DEFAULT 0,
    line TEXT,                                   -- the `/zcb new …` or `/zcb attach …` line it was made with (POST /c/retry)
    pinned REAL                                  -- when its person pinned it (POST /c/pin); NULL: not pinned
);
INSERT INTO "conversations" VALUES(1,10,'甲','甲','甲','甲','claude','/srv/work/ada',1.0,2.0,0,0,'/zcb new claude /srv/work/ada',5.0);
INSERT INTO "conversations" VALUES(2,11,'乙','乙','11⁣ 乙','11⁣ 乙','claude','/srv/work/ada',1.0,2.0,0,0,'/zcb new claude /srv/work/ada',NULL);
INSERT INTO "conversations" VALUES(3,10,'通知','通知','通知','通知','claude','/srv/work/ada',1.0,2.0,0,0,'/zcb new claude /srv/work/ada',NULL);
CREATE TABLE messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id INTEGER,                     -- NULL: the Bot wrote into a topic that is no conversation
    topic TEXT NOT NULL,
    topic_key TEXT NOT NULL,
    sender_id INTEGER NOT NULL,
    content TEXT NOT NULL,
    ts REAL NOT NULL,
    edited REAL,
    kind TEXT NOT NULL DEFAULT '',               -- '' | 'progress' (the Bot's card) | 'action' (a line the service posted)
                                                 -- | 'ask' (the Bot's 「待你处理」 card) | 'ask_old' (an older copy of it)
    action TEXT,                                 -- kind 'action': its name
    client_id TEXT,
    has_attachment INTEGER NOT NULL DEFAULT 0,
    away INTEGER NOT NULL DEFAULT 0,             -- a person's message stored while the Bot was away, until it is back
    UNIQUE (sender_id, client_id)
);
INSERT INTO "messages" VALUES(1,1,'甲','甲',10,'你好',1.0,NULL,'',NULL,NULL,0,1);
INSERT INTO "messages" VALUES(2,1,'甲','甲',1,'在',2.0,NULL,'',NULL,NULL,0,0);
INSERT INTO "messages" VALUES(3,3,'CLI 版本变化','cli 版本变化',1,'claude 9',3.0,NULL,'',NULL,NULL,0,0);
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
INSERT INTO "meta" VALUES('bot_email','console-bot@console.example.test');
INSERT INTO "meta" VALUES('bot_key_hash','ff316804f1ed3e15138f78daadd4b3e7b1a2bcf235c9ff6220f3468ba7495024');
INSERT INTO "meta" VALUES('notices_conversation','3');
CREATE TABLE people (              -- one row per login-module user who may use the console
    id INTEGER PRIMARY KEY,                      -- the user id the Bot sees, from 10; never given again
    auth_user_id INTEGER NOT NULL UNIQUE,        -- the login module's user (Identity.user_id)
    name TEXT NOT NULL,                          -- what the Bot sees as the sender's name
    roots TEXT NOT NULL,                         -- JSON list: the directories the person may open sessions in
    created REAL NOT NULL,
    owner INTEGER NOT NULL DEFAULT 0             -- the login module said "owner" of them when they last asked for anything
);
INSERT INTO "people" VALUES(10,1,'Ada','["/srv/work/ada", "/srv/shared"]',1.79798883252333307e+09,0);
INSERT INTO "people" VALUES(11,2,'Ben','["/srv/work/ben"]',1.79798883252508783e+09,0);
CREATE TABLE reactions (
    message_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    emoji_name TEXT NOT NULL,
    ts REAL NOT NULL,
    PRIMARY KEY (message_id, user_id, emoji_name)
);
INSERT INTO "reactions" VALUES(1,1,'eyes',2.0);
CREATE TABLE upload_links (        -- which conversations' messages link an upload
    upload_id INTEGER NOT NULL,
    conversation_id INTEGER NOT NULL,
    PRIMARY KEY (upload_id, conversation_id)
);
INSERT INTO "upload_links" VALUES(1,1);
CREATE TABLE uploads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    path_id TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    size INTEGER NOT NULL,
    owner_id INTEGER NOT NULL,
    created REAL NOT NULL
);
INSERT INTO "uploads" VALUES(1,'ab/cdefghijklmnopqrstuvwx','a.txt',3,1,1.0);
CREATE INDEX conversations_user ON conversations(user_id, archived, last_ts);
CREATE INDEX messages_conversation ON messages(conversation_id, id);
CREATE INDEX messages_topic ON messages(topic_key, id);
CREATE INDEX messages_asks ON messages(conversation_id, id) WHERE kind = 'ask';
CREATE INDEX messages_away ON messages(id) WHERE away = 1;
DELETE FROM "sqlite_sequence";
INSERT INTO "sqlite_sequence" VALUES('conversations',4);
INSERT INTO "sqlite_sequence" VALUES('messages',3);
INSERT INTO "sqlite_sequence" VALUES('uploads',1);
COMMIT;
