"""SQLite store for proposals and decisions. This is what makes daily re-runs safe."""
import json
import sqlite3
from datetime import datetime, timezone

SCHEMA = """
CREATE TABLE IF NOT EXISTS proposals (
    key         TEXT PRIMARY KEY,      -- hash of kind + target + intended change
    kind        TEXT NOT NULL,
    target      TEXT NOT NULL,
    title       TEXT NOT NULL,
    payload     TEXT NOT NULL,         -- actions, evidence, snapshots (JSON)
    status      TEXT NOT NULL DEFAULT 'pending',  -- pending | approved | rejected | superseded | failed
    first_seen  TEXT NOT NULL,
    last_seen   TEXT NOT NULL,
    decided_at  TEXT,
    decided_by  TEXT,
    result      TEXT                   -- API responses / error (JSON)
);
CREATE TABLE IF NOT EXISTS runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at  TEXT NOT NULL,
    locations   INTEGER,
    accounts    INTEGER,
    new_props   INTEGER,
    skipped     INTEGER,
    summary     TEXT
);
"""


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")


class Store:
    def __init__(self, path="bellhaven_sync.db"):
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    def upsert_proposals(self, proposals):
        """Insert new proposals; never resurrect decided ones.

        - Same key already approved/rejected -> skipped (decision is final for that exact change).
        - Same key pending -> refresh evidence and last_seen.
        - Pending proposals no longer produced this run -> 'superseded' (the CRM or website moved on).
        """
        ts, new, skipped = now(), 0, 0
        seen = set()
        for p in proposals:
            seen.add(p["key"])
            row = self.db.execute("SELECT status FROM proposals WHERE key=?", (p["key"],)).fetchone()
            payload = json.dumps({k: p[k] for k in ("actions", "evidence", "location", "accounts")})
            if row is None:
                self.db.execute(
                    "INSERT INTO proposals(key,kind,target,title,payload,first_seen,last_seen) VALUES (?,?,?,?,?,?,?)",
                    (p["key"], p["kind"], p["target"], p["title"], payload, ts, ts))
                new += 1
            elif row["status"] in ("pending", "superseded"):
                self.db.execute("UPDATE proposals SET title=?, payload=?, last_seen=?, status='pending' WHERE key=?",
                                (p["title"], payload, ts, p["key"]))
            else:
                skipped += 1
        # Anything still pending that this run did not produce is stale.
        for row in self.db.execute("SELECT key FROM proposals WHERE status='pending'").fetchall():
            if row["key"] not in seen:
                self.db.execute("UPDATE proposals SET status='superseded', last_seen=? WHERE key=?", (ts, row["key"]))
        self.db.commit()
        return new, skipped

    def decided_targets(self, status):
        rows = self.db.execute("SELECT kind, target FROM proposals WHERE status=?", (status,)).fetchall()
        return {(r["kind"], r["target"]) for r in rows}

    def log_run(self, locations, accounts, new, skipped, summary):
        self.db.execute("INSERT INTO runs(started_at,locations,accounts,new_props,skipped,summary) VALUES (?,?,?,?,?,?)",
                        (now(), locations, accounts, new, skipped, json.dumps(summary)))
        self.db.commit()

    def list(self, status=None):
        q, args = "SELECT * FROM proposals", ()
        if status:
            q, args = q + " WHERE status=?", (status,)
        rows = self.db.execute(q + " ORDER BY CASE kind WHEN 'chow' THEN 0 WHEN 'sold' THEN 1 WHEN 'reparent' THEN 2 "
                               "WHEN 'create' THEN 3 WHEN 'duplicate' THEN 4 WHEN 'missing' THEN 5 ELSE 6 END, title", args).fetchall()
        return [dict(r, payload=json.loads(r["payload"]), result=json.loads(r["result"]) if r["result"] else None) for r in rows]

    def get(self, key):
        r = self.db.execute("SELECT * FROM proposals WHERE key=?", (key,)).fetchone()
        return dict(r, payload=json.loads(r["payload"]), result=json.loads(r["result"]) if r["result"] else None) if r else None

    def decide(self, key, status, by, result=None):
        self.db.execute("UPDATE proposals SET status=?, decided_at=?, decided_by=?, result=? WHERE key=?",
                        (status, now(), by, json.dumps(result) if result is not None else None, key))
        self.db.commit()

    def last_run(self):
        r = self.db.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 1").fetchone()
        return dict(r) if r else None
