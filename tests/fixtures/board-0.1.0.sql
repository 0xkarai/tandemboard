BEGIN TRANSACTION;
CREATE TABLE artifacts (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id    INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    kind       TEXT NOT NULL,          -- file | link | text
    name       TEXT NOT NULL,
    path       TEXT,
    url        TEXT,
    content    TEXT,
    mime       TEXT,
    size       INTEGER,
    actor      TEXT NOT NULL,
    author     TEXT NOT NULL,
    created_at TEXT NOT NULL
);
INSERT INTO "artifacts" VALUES(1,2,'text','report.md',NULL,NULL,'# ok','text/markdown',4,'agent','claude','2026-12-11T09:06:31+00:00');
INSERT INTO "artifacts" VALUES(2,1,'link','MR',NULL,'https://example.com/mr/1',NULL,NULL,NULL,'agent','claude','2026-12-11T09:06:31+00:00');
CREATE TABLE epic_tags ( epic_id INTEGER NOT NULL REFERENCES epics(id) ON DELETE CASCADE, tag TEXT NOT NULL, PRIMARY KEY (epic_id, tag));
INSERT INTO "epic_tags" VALUES(1,'p1');
CREATE TABLE epics (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    title       TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL DEFAULT 'open',
    project     TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
, notes TEXT NOT NULL DEFAULT '', tasks_hidden INTEGER NOT NULL DEFAULT 0);
INSERT INTO "epics" VALUES(1,'Release','first release','open','shop','2026-12-11T09:06:31+00:00','2026-12-11T09:06:31+00:00','',0);
CREATE TABLE events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id    INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    kind       TEXT NOT NULL,          -- created | status | comment | artifact | edit
    actor      TEXT NOT NULL,          -- human | agent
    author     TEXT NOT NULL,
    body       TEXT NOT NULL DEFAULT '',
    data       TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
INSERT INTO "events" VALUES(1,1,'created','human','me','','{"status": "todo", "epic_id": 1, "tags": ["p1", "ui"], "hidden": 0, "component": ""}','2026-12-11T09:06:31+00:00');
INSERT INTO "events" VALUES(2,2,'created','agent','claude','','{"status": "todo", "epic_id": null, "tags": [], "hidden": 0, "component": ""}','2026-12-11T09:06:31+00:00');
INSERT INTO "events" VALUES(3,3,'created','human','me','','{"status": "todo", "epic_id": null, "tags": [], "hidden": 0, "component": ""}','2026-12-11T09:06:31+00:00');
INSERT INTO "events" VALUES(4,1,'status','human','me','','{"from": "todo", "to": "in_progress"}','2026-12-11T09:06:31+00:00');
INSERT INTO "events" VALUES(5,2,'comment','agent','claude','started','{}','2026-12-11T09:06:31+00:00');
INSERT INTO "events" VALUES(6,2,'artifact','agent','claude','','{"artifact_id": 1, "kind": "text", "name": "report.md"}','2026-12-11T09:06:31+00:00');
INSERT INTO "events" VALUES(7,1,'artifact','agent','claude','','{"artifact_id": 2, "kind": "link", "name": "MR"}','2026-12-11T09:06:31+00:00');
CREATE TABLE project_dirs ( path TEXT PRIMARY KEY, project TEXT NOT NULL, created_at TEXT NOT NULL, component TEXT NOT NULL DEFAULT '');
INSERT INTO "project_dirs" VALUES('/tmp/shop','shop','2026-12-11T09:06:31+00:00','');
CREATE TABLE runs ( id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, status TEXT NOT NULL, task_id INTEGER REFERENCES tasks(id) ON DELETE CASCADE, project TEXT NOT NULL DEFAULT '', component TEXT NOT NULL DEFAULT '', column_id TEXT NOT NULL DEFAULT '', session_id TEXT NOT NULL DEFAULT '', cwd TEXT NOT NULL DEFAULT '', model TEXT NOT NULL DEFAULT '', extra TEXT NOT NULL DEFAULT '', prompt TEXT NOT NULL DEFAULT '', log_path TEXT NOT NULL DEFAULT '', pid INTEGER, exit_code INTEGER, result TEXT NOT NULL DEFAULT '', cost_usd REAL, trigger_event_id INTEGER, created_at TEXT NOT NULL, started_at TEXT, finished_at TEXT, cli TEXT NOT NULL DEFAULT 'claude');
INSERT INTO "runs" VALUES(1,'work','queued',2,'shop','','','','','','','','',NULL,NULL,'',NULL,NULL,'2026-12-11T09:06:31+00:00',NULL,NULL,'claude');
CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
INSERT INTO "settings" VALUES('project:shop','{"cli": "", "model": "opus", "allowed_tools": [], "rules": {"work": "", "review": "", "rework": "", "prioritize": ""}}');
CREATE TABLE task_tags ( task_id INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE, tag TEXT NOT NULL, PRIMARY KEY (task_id, tag));
INSERT INTO "task_tags" VALUES(1,'p1');
INSERT INTO "task_tags" VALUES(1,'ui');
CREATE TABLE tasks (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    title       TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL DEFAULT 'todo',
    project     TEXT NOT NULL DEFAULT '',
    assignee    TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
, epic_id INTEGER REFERENCES epics(id) ON DELETE SET NULL, notes TEXT NOT NULL DEFAULT '', mr_url TEXT NOT NULL DEFAULT '', hidden INTEGER NOT NULL DEFAULT 0, component TEXT NOT NULL DEFAULT '', rank REAL, rank_note TEXT NOT NULL DEFAULT '');
INSERT INTO "tasks" VALUES(1,'Checkout page','pay','in_progress','shop','','2026-12-11T09:06:31+00:00','2026-12-11T09:06:31+00:00',1,'','',0,'',NULL,'');
INSERT INTO "tasks" VALUES(2,'Fix login','','todo','shop','agent','2026-12-11T09:06:31+00:00','2026-12-11T09:06:31+00:00',NULL,'see auth.py','',0,'',NULL,'');
INSERT INTO "tasks" VALUES(3,'Inbox idea','','todo','','','2026-12-11T09:06:31+00:00','2026-12-11T09:06:31+00:00',NULL,'','',0,'',NULL,'');
CREATE INDEX events_task ON events(task_id, id);
CREATE INDEX tasks_epic ON tasks(epic_id);
CREATE INDEX runs_task ON runs(task_id, id);
DELETE FROM "sqlite_sequence";
INSERT INTO "sqlite_sequence" VALUES('epics',1);
INSERT INTO "sqlite_sequence" VALUES('tasks',3);
INSERT INTO "sqlite_sequence" VALUES('events',7);
INSERT INTO "sqlite_sequence" VALUES('artifacts',2);
INSERT INTO "sqlite_sequence" VALUES('runs',1);
COMMIT;
