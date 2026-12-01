"""Session and local SQLite implementations of the demo repository."""
from contextlib import closing
import json
import sqlite3
from pathlib import Path
from typing import Protocol

from journey import CallLog, Message


class Repository(Protocol):
    def finish(self, log: CallLog, message: Message | None = None): ...
    def messages(self, subscriber: str) -> list[Message]: ...
    def calls(self) -> list[CallLog]: ...
    def update(self, message: Message): ...
    def delete(self, subscriber: str, call_id: str): ...
    def preferences(self, subscriber: str) -> dict | None: ...
    def save_preferences(self, subscriber: str, values: dict): ...
    def clear(self): ...


class SessionRepository:
    def __init__(self, state):
        self.data = state.setdefault("repository", {"calls": {}, "messages": {}, "preferences": {}})

    def finish(self, log, message=None):
        if log.id not in self.data["calls"]:
            self.data["calls"][log.id] = log
            if message is not None:
                self.data["messages"][message.id] = message

    def finish_voice_metrics(self, log):
        if log.id in self.data["calls"]:
            self.data["calls"][log.id] = log

    def messages(self, subscriber):
        return [row for row in reversed(self.data["messages"].values()) if row.subscriber_id == subscriber]

    def calls(self):
        return list(reversed(self.data["calls"].values()))

    def update(self, message):
        existing = self.data["messages"].get(message.id)
        if existing and existing.subscriber_id == message.subscriber_id:
            self.data["messages"][message.id] = message

    def delete(self, subscriber, call_id):
        existing = self.data["messages"].get(call_id)
        if existing and existing.subscriber_id == subscriber:
            del self.data["messages"][call_id]

    def preferences(self, subscriber):
        return self.data["preferences"].get(subscriber)

    def save_preferences(self, subscriber, values):
        self.data["preferences"][subscriber] = values

    def clear(self):
        self.data["preferences"].clear()
        self.data["messages"].clear()
        self.data["calls"].clear()


class SQLiteRepository:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS calls (id TEXT PRIMARY KEY, payload TEXT NOT NULL)")
            db.execute("""CREATE TABLE IF NOT EXISTS messages
                       (id TEXT PRIMARY KEY, subscriber TEXT NOT NULL, payload TEXT NOT NULL)""")
            db.execute("CREATE TABLE IF NOT EXISTS preferences (subscriber TEXT PRIMARY KEY, payload TEXT NOT NULL)")

    def finish(self, log, message=None):
        with closing(sqlite3.connect(self.path)) as db, db:
            result = db.execute("INSERT OR IGNORE INTO calls VALUES (?, ?)", (log.id, log.model_dump_json()))
            if result.rowcount and message is not None:
                db.execute("INSERT INTO messages VALUES (?, ?, ?)",
                           (message.id, message.subscriber_id, message.model_dump_json()))

    def finish_voice_metrics(self, log):
        """Refresh final timing without resurrecting or marking a message unread."""
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            updated = db.execute("UPDATE calls SET payload = ? WHERE id = ?",
                                 (log.model_dump_json(), log.id))
            if not updated.rowcount:
                return
            row = db.execute("SELECT payload FROM messages WHERE id = ? AND subscriber = ?",
                             (log.id, log.subscriber_id)).fetchone()
            if row:
                message = Message.model_validate_json(row[0]).model_copy(update={
                    "duration_s": log.duration_s,
                    "response_latency": log.response_latency,
                })
                db.execute("UPDATE messages SET payload = ? WHERE id = ?",
                           (message.model_dump_json(), log.id))

    def update(self, message):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT payload FROM messages WHERE id = ? AND subscriber = ?",
                             (message.id, message.subscriber_id)).fetchone()
            if not row:
                return
            existing = Message.model_validate_json(row[0])
            if existing.read and not message.read:
                message = message.model_copy(update={"read": True})
            if existing.bookings and not message.bookings:
                message = message.model_copy(update={"bookings": existing.bookings})
            db.execute("UPDATE messages SET payload = ? WHERE id = ? AND subscriber = ?",
                       (message.model_dump_json(), message.id, message.subscriber_id))

    def messages(self, subscriber):
        with closing(sqlite3.connect(self.path)) as db, db:
            rows = db.execute("SELECT payload FROM messages WHERE subscriber = ? ORDER BY rowid DESC",
                              (subscriber,)).fetchall()
        return [Message.model_validate_json(row[0]) for row in rows]

    def calls(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            rows = db.execute("SELECT payload FROM calls ORDER BY rowid DESC").fetchall()
        return [CallLog.model_validate_json(row[0]) for row in rows]

    def set_read(self, subscriber, call_id, read):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT payload FROM messages WHERE id=? AND subscriber=?",
                             (call_id, subscriber)).fetchone()
            if not row:
                return False
            message = Message.model_validate_json(row[0]).model_copy(update={"read": read})
            db.execute("UPDATE messages SET payload=? WHERE id=? AND subscriber=?",
                       (message.model_dump_json(), call_id, subscriber))
            return True

    def delete(self, subscriber, call_id):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DELETE FROM messages WHERE subscriber = ? AND id = ?", (subscriber, call_id))

    def preferences(self, subscriber):
        with closing(sqlite3.connect(self.path)) as db, db:
            row = db.execute("SELECT payload FROM preferences WHERE subscriber = ?", (subscriber,)).fetchone()
        return json.loads(row[0]) if row else None

    def save_preferences(self, subscriber, values):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT OR REPLACE INTO preferences VALUES (?, ?)", (subscriber, json.dumps(values)))

    def clear(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DELETE FROM preferences")
            db.execute("DELETE FROM messages")
            db.execute("DELETE FROM calls")
