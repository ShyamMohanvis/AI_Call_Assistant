"""Invitation grants and transient call projections in the shared SQLite database."""
from contextlib import closing
import hashlib
import json
import secrets
import sqlite3
import time

from repository import SQLiteRepository

INVITE_SECONDS = 5 * 60
SESSION_SECONDS = 25 * 60
LIVE_SECONDS = 20 * 60
ACTIVE_SECONDS = 5


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


class ShowcaseStore:
    def __init__(self, path):
        self.repo = SQLiteRepository(path)
        self.path = self.repo.path
        with self.connect() as db, db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS showcase_grants (
                    hash TEXT PRIMARY KEY, kind TEXT NOT NULL, role TEXT NOT NULL,
                    subscriber TEXT NOT NULL, scenario TEXT NOT NULL, provider TEXT NOT NULL,
                    expires REAL NOT NULL, call_id TEXT
                );
                CREATE TABLE IF NOT EXISTS showcase_live (
                    id TEXT PRIMARY KEY, subscriber TEXT NOT NULL,
                    updated REAL NOT NULL, active INTEGER NOT NULL, payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS showcase_levels (
                    id TEXT PRIMARY KEY, updated REAL NOT NULL, payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS showcase_requests (
                    id TEXT PRIMARY KEY, requested REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS showcase_by_subscriber
                    ON showcase_live (subscriber, updated DESC);
            """)

    def connect(self):
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        return closing(connection)

    def issue(self, role, subscriber, scenario, provider="Gemini Live", kind="invite"):
        token = secrets.token_urlsafe(32)
        expiry = time.time() + (INVITE_SECONDS if kind == "invite" else SESSION_SECONDS)
        with self.connect() as db, db:
            self.cleanup(db)
            db.execute("INSERT INTO showcase_grants VALUES (?, ?, ?, ?, ?, ?, ?, NULL)", (
                digest(token), kind, role, subscriber, scenario, provider, expiry,
            ))
        return token, expiry

    def exchange(self, ticket, allow_operator):
        token = secrets.token_urlsafe(32)
        now = time.time()
        with self.connect() as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM showcase_grants WHERE hash=? AND kind='invite' AND expires>?",
                             (digest(ticket), now)).fetchone()
            if not row or (row["role"] == "operator" and not allow_operator):
                return None
            db.execute("DELETE FROM showcase_grants WHERE hash=?", (row["hash"],))
            db.execute("INSERT INTO showcase_grants VALUES (?, 'session', ?, ?, ?, ?, ?, NULL)", (
                digest(token), row["role"], row["subscriber"], row["scenario"], row["provider"], now + SESSION_SECONDS,
            ))
        return {**{key: row[key] for key in ("role", "subscriber", "scenario", "provider")},
                "token": token, "expires": now + SESSION_SECONDS}

    def session(self, token):
        with self.connect() as db:
            row = db.execute("SELECT * FROM showcase_grants WHERE hash=? AND kind='session' AND expires>?",
                             (digest(token), time.time())).fetchone()
            return dict(row) if row else None

    def reserve_call(self, grant, call_id):
        with self.connect() as db, db:
            return db.execute("""UPDATE showcase_grants SET call_id=?
                WHERE hash=? AND expires>? AND role='caller' AND call_id IS NULL""",
                (call_id, grant["hash"], time.time())).rowcount == 1

    @staticmethod
    def cleanup(db):
        now = time.time()
        db.execute("DELETE FROM showcase_grants WHERE expires<=?", (now,))
        for table, column in (("showcase_live", "updated"), ("showcase_levels", "updated"),
                              ("showcase_requests", "requested")):
            db.execute(f"DELETE FROM {table} WHERE {column}<?", (now - LIVE_SECONDS,))

    def sweep(self):
        with self.connect() as db, db:
            self.cleanup(db)

    def publish(self, data):
        with self.connect() as db, db:
            changed = db.execute("""INSERT INTO showcase_live VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET updated=excluded.updated, active=excluded.active, payload=excluded.payload
                WHERE excluded.updated>=showcase_live.updated""",
                (data["id"], data["subscriber"], data.get("observed", time.time()), int(data["active"]), json.dumps(data)))
            if changed.rowcount and not data["active"]:
                db.execute("DELETE FROM showcase_levels WHERE id=?", (data["id"],))

    def levels(self, call_id, sample):
        with self.connect() as db, db:
            timestamp = time.time()
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT updated,payload FROM showcase_levels WHERE id=?", (call_id,)).fetchone()
            if row and timestamp - row["updated"] < 0.18:
                return
            history = json.loads(row["payload"]) if row and timestamp - row["updated"] < 2 else []
            history = (history + [sample])[-28:]
            db.execute("INSERT OR REPLACE INTO showcase_levels VALUES (?, ?, ?)",
                       (call_id, timestamp, json.dumps(history)))

    def live(self, subscriber):
        now = time.time()
        with self.connect() as db:
            row = db.execute("""SELECT * FROM showcase_live WHERE subscriber=? AND updated>?
                ORDER BY (active=1 AND updated>?) DESC, updated DESC LIMIT 1""",
                (subscriber, now - LIVE_SECONDS, now - ACTIVE_SECONDS)).fetchone()
            if not row:
                return None
            live = json.loads(row["payload"])
            fresh = bool(live["active"] and row["updated"] > now - ACTIVE_SECONDS)
            live.update(active=fresh, stale=bool(live["active"] and not fresh), wave=[])
            if fresh:
                sample = db.execute("SELECT payload FROM showcase_levels WHERE id=? AND updated>?",
                                    (row["id"], now - 2)).fetchone()
                if sample:
                    live["wave"] = json.loads(sample["payload"])
            return live

    def inject(self, subscriber, call_id):
        with self.connect() as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""SELECT payload FROM showcase_live WHERE id=? AND subscriber=?
                AND active=1 AND updated>?""", (call_id, subscriber, time.time() - ACTIVE_SECONDS)).fetchone()
            if not row:
                return False
            call = json.loads(row["payload"])
            if (
                not call.get("rehearsal")
                or call.get("provider") != "Gemini Live"
                or call.get("lifecycle") in ("FINALIZE_MESSAGE", "CLOSING", "ENDED")
                or not call.get("collecting", call.get("consent"))
                or call.get("state") != "listening"
            ):
                return False
            return db.execute("INSERT OR IGNORE INTO showcase_requests VALUES (?, ?)",
                              (call_id, time.time())).rowcount == 1

    def requested(self, call_id):
        with self.connect() as db:
            return db.execute("SELECT 1 FROM showcase_requests WHERE id=? AND requested>?",
                              (call_id, time.time() - 20)).fetchone() is not None

    def update_grant_subscriber(self, grant_hash, subscriber):
        with self.connect() as db, db:
            return db.execute("UPDATE showcase_grants SET subscriber=? WHERE hash=? AND role='operator'",
                              (subscriber, grant_hash)).rowcount == 1

    def clear_live(self, subscriber=None):
        with self.connect() as db, db:
            if subscriber:
                db.execute("DELETE FROM showcase_live WHERE subscriber=?", (subscriber,))
            else:
                db.execute("DELETE FROM showcase_live")
                db.execute("DELETE FROM showcase_levels")
                db.execute("DELETE FROM showcase_requests")
