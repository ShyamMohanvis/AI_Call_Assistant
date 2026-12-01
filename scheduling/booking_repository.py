"""Additive SQLite persistence for OAuth connections, policies, requests, write ledger, outbox, and audit."""
from contextlib import closing
from datetime import UTC, datetime, timedelta
import hashlib
import json
from pathlib import Path
import sqlite3
from uuid import uuid4

from .config import default_policy_dict, parse_iso_utc, validate_policy_dict
from .models import ManualBlock


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


def _sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class SchedulingRepository:
    """Thread-safe SQLite store with additive tables and subscriber-scoped queries."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS scheduling_connections (
                    subscriber_id TEXT PRIMARY KEY,
                    google_subject TEXT,
                    masked_email TEXT,
                    token_vault_ref TEXT,
                    granted_scopes_json TEXT NOT NULL DEFAULT '[]',
                    status TEXT NOT NULL DEFAULT 'DISCONNECTED',
                    updated_at_utc TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS scheduling_oauth_states (
                    state_hash TEXT PRIMARY KEY,
                    subscriber_id TEXT NOT NULL,
                    session_hash TEXT NOT NULL,
                    code_verifier TEXT NOT NULL,
                    nonce TEXT NOT NULL,
                    redirect_uri TEXT NOT NULL,
                    scopes_json TEXT NOT NULL,
                    expires_at_epoch REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS scheduling_oauth_launches (
                    launch_hash TEXT PRIMARY KEY,
                    subscriber_id TEXT NOT NULL,
                    scopes_json TEXT NOT NULL,
                    force_consent INTEGER NOT NULL DEFAULT 0,
                    redirect_uri TEXT NOT NULL,
                    expires_at_epoch REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS scheduling_policies (
                    subscriber_id TEXT PRIMARY KEY,
                    version INTEGER NOT NULL DEFAULT 1,
                    enabled INTEGER NOT NULL DEFAULT 0 CHECK(enabled IN (0, 1)),
                    policy_json TEXT NOT NULL,
                    updated_at_utc TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS scheduling_manual_blocks (
                    block_id TEXT PRIMARY KEY,
                    subscriber_id TEXT NOT NULL,
                    start_utc TEXT NOT NULL,
                    end_utc TEXT NOT NULL,
                    reason_code TEXT NOT NULL DEFAULT 'OWNER_BLOCK',
                    created_at_utc TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS sched_blocks_sub_idx
                    ON scheduling_manual_blocks(subscriber_id, start_utc);
                CREATE TABLE IF NOT EXISTS scheduling_advisory_blocks (
                    advisory_id TEXT PRIMARY KEY,
                    subscriber_id TEXT NOT NULL,
                    source TEXT NOT NULL,
                    external_ref TEXT NOT NULL,
                    start_utc TEXT NOT NULL,
                    end_utc TEXT NOT NULL,
                    approved_hard_block INTEGER NOT NULL DEFAULT 0,
                    expires_utc TEXT NOT NULL,
                    updated_at_utc TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS sched_adv_sub_idx
                    ON scheduling_advisory_blocks(subscriber_id, source, start_utc);
                CREATE TABLE IF NOT EXISTS scheduling_requests (
                    subscriber_id TEXT NOT NULL,
                    request_id TEXT NOT NULL,
                    call_id TEXT NOT NULL,
                    version INTEGER NOT NULL DEFAULT 1,
                    status TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    confirmation_digest TEXT,
                    owner_approval_digest TEXT,
                    approval_expires_utc TEXT,
                    target_calendar_id TEXT,
                    start_utc TEXT,
                    end_utc TEXT,
                    timezone TEXT,
                    created_at_utc TEXT NOT NULL,
                    updated_at_utc TEXT NOT NULL,
                    PRIMARY KEY(subscriber_id, request_id)
                );
                CREATE INDEX IF NOT EXISTS sched_requests_call_idx
                    ON scheduling_requests(subscriber_id, call_id);
                CREATE TABLE IF NOT EXISTS scheduling_write_ledger (
                    subscriber_id TEXT NOT NULL,
                    request_id TEXT NOT NULL,
                    payload_digest TEXT NOT NULL,
                    target_calendar_id TEXT NOT NULL,
                    event_id TEXT NOT NULL,
                    state TEXT NOT NULL,
                    last_error_code TEXT,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    next_reconcile_utc TEXT,
                    lease_until_utc TEXT,
                    created_at_utc TEXT NOT NULL,
                    updated_at_utc TEXT NOT NULL,
                    PRIMARY KEY(subscriber_id, request_id),
                    UNIQUE(target_calendar_id, event_id)
                );
                CREATE TABLE IF NOT EXISTS scheduling_outbox (
                    outbox_id TEXT PRIMARY KEY,
                    subscriber_id TEXT NOT NULL,
                    request_id TEXT NOT NULL,
                    call_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    created_at_utc TEXT NOT NULL,
                    UNIQUE(subscriber_id, request_id, kind)
                );
                CREATE TABLE IF NOT EXISTS scheduling_audit (
                    audit_id TEXT PRIMARY KEY,
                    subscriber_id TEXT NOT NULL,
                    request_id TEXT,
                    actor_role TEXT NOT NULL,
                    transition TEXT NOT NULL,
                    reason_code TEXT,
                    at_utc TEXT NOT NULL
                );
            """)

    def connect(self):
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        return closing(conn)

    # --- Connections & OAuth States ---
    def get_connection(self, subscriber_id: str) -> dict:
        with self.connect() as db:
            row = db.execute("SELECT * FROM scheduling_connections WHERE subscriber_id=?", (subscriber_id,)).fetchone()
        if not row:
            return {
                "subscriber_id": subscriber_id,
                "google_subject": None,
                "masked_email": None,
                "token_vault_ref": None,
                "granted_scopes": [],
                "status": "DISCONNECTED",
                "updated_at_utc": None,
            }
        return {
            "subscriber_id": row["subscriber_id"],
            "google_subject": row["google_subject"],
            "masked_email": row["masked_email"],
            "token_vault_ref": row["token_vault_ref"],
            "granted_scopes": json.loads(row["granted_scopes_json"] or "[]"),
            "status": row["status"],
            "updated_at_utc": row["updated_at_utc"],
        }

    def save_connection(
        self,
        subscriber_id: str,
        *,
        status: str,
        google_subject: str | None = None,
        masked_email: str | None = None,
        token_vault_ref: str | None = None,
        granted_scopes: list[str] | None = None,
    ) -> None:
        now = _utc_now()
        with self.connect() as db, db:
            db.execute(
                """INSERT INTO scheduling_connections
                   VALUES (?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(subscriber_id) DO UPDATE SET
                     google_subject=excluded.google_subject,
                     masked_email=excluded.masked_email,
                     token_vault_ref=excluded.token_vault_ref,
                     granted_scopes_json=excluded.granted_scopes_json,
                     status=excluded.status,
                     updated_at_utc=excluded.updated_at_utc""",
                (
                    subscriber_id,
                    google_subject,
                    masked_email,
                    token_vault_ref,
                    json.dumps(sorted(set(granted_scopes or []))),
                    status,
                    now,
                ),
            )

    def create_oauth_state(
        self,
        *,
        raw_state: str,
        subscriber_id: str,
        session_token: str,
        code_verifier: str,
        nonce: str,
        redirect_uri: str,
        scopes: list[str],
        ttl_seconds: int = 600,
    ) -> None:
        now_ep = datetime.now(UTC).timestamp()
        with self.connect() as db, db:
            db.execute("DELETE FROM scheduling_oauth_states WHERE expires_at_epoch <= ?", (now_ep,))
            db.execute(
                "INSERT INTO scheduling_oauth_states VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    _sha256_hex(raw_state),
                    subscriber_id,
                    _sha256_hex(session_token),
                    code_verifier,
                    nonce,
                    redirect_uri,
                    json.dumps(list(scopes)),
                    now_ep + min(900, max(60, int(ttl_seconds))),
                ),
            )

    def consume_oauth_state(self, raw_state: str, session_token: str | None = None) -> dict | None:
        now_ep = datetime.now(UTC).timestamp()
        state_h = _sha256_hex(raw_state)
        with self.connect() as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM scheduling_oauth_states WHERE state_hash=?", (state_h,)).fetchone()
            if not row:
                return None
            db.execute("DELETE FROM scheduling_oauth_states WHERE state_hash=?", (state_h,))
            if row["expires_at_epoch"] <= now_ep:
                return None
            if session_token is not None and row["session_hash"] != _sha256_hex(session_token):
                return None
            return {
                "subscriber_id": row["subscriber_id"],
                "session_hash": row["session_hash"],
                "code_verifier": row["code_verifier"],
                "nonce": row["nonce"],
                "redirect_uri": row["redirect_uri"],
                "scopes": json.loads(row["scopes_json"]),
            }

    def create_oauth_launch(
        self,
        *,
        raw_launch: str,
        subscriber_id: str,
        scopes: list[str],
        force_consent: bool,
        redirect_uri: str,
        ttl_seconds: int = 180,
    ) -> None:
        now_ep = datetime.now(UTC).timestamp()
        with self.connect() as db, db:
            db.execute("DELETE FROM scheduling_oauth_launches WHERE expires_at_epoch <= ?", (now_ep,))
            db.execute(
                "INSERT INTO scheduling_oauth_launches VALUES (?, ?, ?, ?, ?, ?)",
                (
                    _sha256_hex(raw_launch),
                    subscriber_id,
                    json.dumps(list(scopes)),
                    1 if force_consent else 0,
                    redirect_uri,
                    now_ep + min(900, max(60, int(ttl_seconds))),
                ),
            )

    def consume_oauth_launch(self, raw_launch: str) -> dict | None:
        now_ep = datetime.now(UTC).timestamp()
        launch_h = _sha256_hex(raw_launch)
        with self.connect() as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM scheduling_oauth_launches WHERE launch_hash=?", (launch_h,)).fetchone()
            if not row:
                return None
            db.execute("DELETE FROM scheduling_oauth_launches WHERE launch_hash=?", (launch_h,))
            if row["expires_at_epoch"] <= now_ep:
                return None
            return {
                "subscriber_id": row["subscriber_id"],
                "scopes": json.loads(row["scopes_json"]),
                "force_consent": bool(row["force_consent"]),
                "redirect_uri": row["redirect_uri"],
            }

    # --- Policies & Manual/Advisory Blocks ---
    def get_policy(self, subscriber_id: str) -> tuple[int, dict]:
        with self.connect() as db:
            row = db.execute("SELECT version, enabled, policy_json FROM scheduling_policies WHERE subscriber_id=?", (subscriber_id,)).fetchone()
        if not row:
            return 1, default_policy_dict()
        parsed = validate_policy_dict(json.loads(row["policy_json"]))
        parsed["scheduling_enabled"] = bool(row["enabled"])
        return int(row["version"]), parsed

    def save_policy(self, subscriber_id: str, updates: dict, *, expected_version: int | None = None) -> tuple[int, dict]:
        _, current = self.get_policy(subscriber_id)
        merged = {**current, **updates}
        validated = validate_policy_dict(merged)
        now = _utc_now()
        with self.connect() as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT version FROM scheduling_policies WHERE subscriber_id=?", (subscriber_id,)).fetchone()
            curr_ver = int(row["version"]) if row else 1
            if expected_version is not None and row and curr_ver != int(expected_version):
                raise ValueError("VERSION_CONFLICT")
            next_ver = curr_ver + 1 if row else 1
            db.execute(
                """INSERT INTO scheduling_policies VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(subscriber_id) DO UPDATE SET
                     version=excluded.version,
                     enabled=excluded.enabled,
                     policy_json=excluded.policy_json,
                     updated_at_utc=excluded.updated_at_utc""",
                (subscriber_id, next_ver, int(bool(validated["scheduling_enabled"])), json.dumps(validated), now),
            )
        return next_ver, validated

    def disable_scheduling(self, subscriber_id: str, actor_role: str = "system", reason_code: str = "DISCONNECTED") -> None:
        _, current = self.get_policy(subscriber_id)
        current["scheduling_enabled"] = False
        current["live_google_writes_enabled"] = False
        self.save_policy(subscriber_id, current)
        self.audit(subscriber_id, None, actor_role, "DISABLE_SCHEDULING", reason_code)

    def list_manual_blocks(self, subscriber_id: str) -> list[ManualBlock]:
        with self.connect() as db:
            rows = db.execute(
                "SELECT * FROM scheduling_manual_blocks WHERE subscriber_id=? ORDER BY start_utc ASC",
                (subscriber_id,),
            ).fetchall()
        return [
            ManualBlock(
                block_id=r["block_id"],
                start_utc=parse_iso_utc(r["start_utc"]),
                end_utc=parse_iso_utc(r["end_utc"]),
                reason_code=r["reason_code"],
            )
            for r in rows
        ]

    def add_manual_block(self, subscriber_id: str, start_utc: str, end_utc: str, reason_code: str = "OWNER_BLOCK") -> str:
        s = parse_iso_utc(start_utc)
        e = parse_iso_utc(end_utc)
        if e <= s:
            raise ValueError("Manual block end must follow start")
        block_id = uuid4().hex[:16]
        with self.connect() as db, db:
            db.execute(
                "INSERT INTO scheduling_manual_blocks VALUES (?, ?, ?, ?, ?, ?)",
                (block_id, subscriber_id, s.astimezone(UTC).isoformat(), e.astimezone(UTC).isoformat(), reason_code, _utc_now()),
            )
        return block_id

    def delete_manual_block(self, subscriber_id: str, block_id: str) -> bool:
        with self.connect() as db, db:
            cur = db.execute("DELETE FROM scheduling_manual_blocks WHERE subscriber_id=? AND block_id=?", (subscriber_id, block_id))
            return cur.rowcount == 1

    # --- Advisory Cache (Gmail / Tasks index) ---
    def save_advisory_blocks(self, subscriber_id: str, source: str, items: list[dict], ttl_minutes: int = 30) -> None:
        now_dt = datetime.now(UTC)
        now_iso = now_dt.isoformat()
        exp_iso = (now_dt + timedelta(minutes=ttl_minutes)).isoformat()
        with self.connect() as db, db:
            db.execute("DELETE FROM scheduling_advisory_blocks WHERE subscriber_id=? AND source=?", (subscriber_id, source))
            for item in items:
                db.execute(
                    "INSERT INTO scheduling_advisory_blocks VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        item.get("advisory_id") or uuid4().hex[:16],
                        subscriber_id,
                        source,
                        str(item.get("external_ref", ""))[:120],
                        item["start_utc"],
                        item["end_utc"],
                        int(bool(item.get("approved_hard_block", False))),
                        exp_iso,
                        now_iso,
                    ),
                )

    def list_advisory_blocks(self, subscriber_id: str, source: str | None = None) -> list[dict]:
        with self.connect() as db:
            if source:
                rows = db.execute(
                    "SELECT * FROM scheduling_advisory_blocks WHERE subscriber_id=? AND source=? ORDER BY start_utc ASC",
                    (subscriber_id, source),
                ).fetchall()
            else:
                rows = db.execute(
                    "SELECT * FROM scheduling_advisory_blocks WHERE subscriber_id=? ORDER BY start_utc ASC",
                    (subscriber_id,),
                ).fetchall()
        return [dict(r) for r in rows]

    # --- Scheduling Requests ---
    def upsert_request(
        self,
        *,
        subscriber_id: str,
        request_id: str,
        call_id: str,
        version: int,
        status: str,
        payload: dict,
        confirmation_digest: str | None = None,
        owner_approval_digest: str | None = None,
        approval_expires_utc: str | None = None,
        target_calendar_id: str | None = None,
        start_utc: str | None = None,
        end_utc: str | None = None,
        timezone: str | None = None,
    ) -> None:
        now = _utc_now()
        with self.connect() as db, db:
            db.execute(
                """INSERT INTO scheduling_requests
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(subscriber_id, request_id) DO UPDATE SET
                     version=excluded.version,
                     status=excluded.status,
                     payload_json=excluded.payload_json,
                     confirmation_digest=excluded.confirmation_digest,
                     owner_approval_digest=COALESCE(excluded.owner_approval_digest, scheduling_requests.owner_approval_digest),
                     approval_expires_utc=COALESCE(excluded.approval_expires_utc, scheduling_requests.approval_expires_utc),
                     target_calendar_id=excluded.target_calendar_id,
                     start_utc=excluded.start_utc,
                     end_utc=excluded.end_utc,
                     timezone=excluded.timezone,
                     updated_at_utc=excluded.updated_at_utc""",
                (
                    subscriber_id,
                    request_id,
                    call_id,
                    version,
                    status,
                    json.dumps(payload),
                    confirmation_digest,
                    owner_approval_digest,
                    approval_expires_utc,
                    target_calendar_id,
                    start_utc,
                    end_utc,
                    timezone,
                    now,
                    now,
                ),
            )

    def get_request(self, subscriber_id: str, request_id: str) -> dict | None:
        with self.connect() as db:
            row = db.execute(
                "SELECT * FROM scheduling_requests WHERE subscriber_id=? AND request_id=?",
                (subscriber_id, request_id),
            ).fetchone()
        return self._row_to_req(row) if row else None

    def list_requests(self, subscriber_id: str, *, status: str | None = None, limit: int = 40, offset: int = 0) -> list[dict]:
        with self.connect() as db:
            if status:
                rows = db.execute(
                    """SELECT * FROM scheduling_requests WHERE subscriber_id=? AND status=?
                       ORDER BY updated_at_utc DESC LIMIT ? OFFSET ?""",
                    (subscriber_id, status, limit, offset),
                ).fetchall()
            else:
                rows = db.execute(
                    """SELECT * FROM scheduling_requests WHERE subscriber_id=?
                       ORDER BY updated_at_utc DESC LIMIT ? OFFSET ?""",
                    (subscriber_id, limit, offset),
                ).fetchall()
        return [self._row_to_req(r) for r in rows]

    @staticmethod
    def _row_to_req(row: sqlite3.Row) -> dict:
        data = dict(row)
        data["payload"] = json.loads(data.pop("payload_json") or "{}")
        return data

    def set_owner_approval(
        self,
        subscriber_id: str,
        request_id: str,
        *,
        expected_version: int,
        digest: str,
        expires_utc: str,
    ) -> bool:
        with self.connect() as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT version, status FROM scheduling_requests WHERE subscriber_id=? AND request_id=?",
                (subscriber_id, request_id),
            ).fetchone()
            if not row or int(row["version"]) != int(expected_version):
                return False
            if row["status"] in ("BOOKED", "DECLINED"):
                return False
            db.execute(
                """UPDATE scheduling_requests
                   SET owner_approval_digest=?, approval_expires_utc=?, updated_at_utc=?
                   WHERE subscriber_id=? AND request_id=?""",
                (digest, expires_utc, _utc_now(), subscriber_id, request_id),
            )
            return True

    # --- Durable Write Ledger & Outbox ---
    def reserve_write(
        self,
        *,
        subscriber_id: str,
        request_id: str,
        payload_digest: str,
        target_calendar_id: str,
        event_id: str,
        precheck_fn,
    ) -> tuple[str, dict | None]:
        """Atomically inspect ledger, serialize subscriber + shared calendar target, recheck availability, and insert WRITING."""
        now_dt = datetime.now(UTC)
        now = now_dt.isoformat()
        lease = (now_dt + timedelta(seconds=30)).isoformat()
        with self.connect() as db, db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT * FROM scheduling_write_ledger WHERE subscriber_id=? AND request_id=?",
                (subscriber_id, request_id),
            ).fetchone()
            if existing:
                db.rollback()
                if (existing["payload_digest"], existing["target_calendar_id"]) != (payload_digest, target_calendar_id):
                    return "KEY_MISMATCH", dict(existing)
                return "EXISTING", dict(existing)
            # Block concurrent unresolved writes for same subscriber OR shared writable calendar target.
            inflight = db.execute(
                """SELECT 1 FROM scheduling_write_ledger
                   WHERE state IN ('WRITING', 'PENDING_RECONCILIATION')
                     AND (subscriber_id=? OR target_calendar_id=?)""",
                (subscriber_id, target_calendar_id),
            ).fetchone()
            if inflight:
                db.rollback()
                return "PENDING_RECONCILIATION", None
            status_or_ok = precheck_fn()
            if status_or_ok != "OK":
                db.rollback()
                return status_or_ok, None
            db.execute(
                """INSERT INTO scheduling_write_ledger
                   VALUES (?, ?, ?, ?, ?, 'WRITING', NULL, 1, ?, ?, ?, ?)""",
                (subscriber_id, request_id, payload_digest, target_calendar_id, event_id, lease, lease, now, now),
            )
        return "RESERVED", None

    def mark_ledger_state(
        self,
        subscriber_id: str,
        request_id: str,
        state: str,
        *,
        error_code: str | None = None,
        next_reconcile_utc: str | None = None,
    ) -> None:
        with self.connect() as db, db:
            db.execute(
                """UPDATE scheduling_write_ledger
                   SET state=?, last_error_code=?, next_reconcile_utc=?, updated_at_utc=?
                   WHERE subscriber_id=? AND request_id=?""",
                (state, error_code, next_reconcile_utc, _utc_now(), subscriber_id, request_id),
            )

    def get_ledger(self, subscriber_id: str, request_id: str) -> dict | None:
        with self.connect() as db:
            row = db.execute(
                "SELECT * FROM scheduling_write_ledger WHERE subscriber_id=? AND request_id=?",
                (subscriber_id, request_id),
            ).fetchone()
        return dict(row) if row else None

    def due_reconciliations(self, now_iso: str, limit: int = 10) -> list[dict]:
        with self.connect() as db:
            rows = db.execute(
                """SELECT * FROM scheduling_write_ledger
                   WHERE state IN ('WRITING', 'PENDING_RECONCILIATION')
                     AND attempts < 5
                     AND (next_reconcile_utc IS NULL OR next_reconcile_utc <= ?)
                   ORDER BY updated_at_utc ASC LIMIT ?""",
                (now_iso, limit),
            ).fetchall()
        return [dict(r) for r in rows]

    def bump_reconcile_attempt(self, subscriber_id: str, request_id: str, next_utc: str, error_code: str | None = None) -> None:
        with self.connect() as db, db:
            db.execute(
                """UPDATE scheduling_write_ledger
                   SET state='PENDING_RECONCILIATION', attempts=attempts+1, last_error_code=?, next_reconcile_utc=?, updated_at_utc=?
                   WHERE subscriber_id=? AND request_id=?""",
                (error_code, next_utc, _utc_now(), subscriber_id, request_id),
            )

    def enqueue_outbox(self, subscriber_id: str, request_id: str, call_id: str, kind: str, payload: dict) -> str:
        outbox_id = uuid4().hex[:16]
        with self.connect() as db, db:
            db.execute(
                """INSERT OR IGNORE INTO scheduling_outbox
                   VALUES (?, ?, ?, ?, ?, ?, 'PENDING', 0, ?)""",
                (outbox_id, subscriber_id, request_id, call_id, kind, json.dumps(payload), _utc_now()),
            )
        return outbox_id

    def pending_outbox(self, limit: int = 20) -> list[dict]:
        with self.connect() as db:
            rows = db.execute(
                "SELECT * FROM scheduling_outbox WHERE status='PENDING' AND attempts < 10 ORDER BY created_at_utc ASC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def mark_outbox(self, outbox_id: str, status: str) -> None:
        with self.connect() as db, db:
            db.execute("UPDATE scheduling_outbox SET status=?, attempts=attempts+1 WHERE outbox_id=?", (status, outbox_id))

    def audit(self, subscriber_id: str, request_id: str | None, actor_role: str, transition: str, reason_code: str | None = None) -> None:
        with self.connect() as db, db:
            db.execute(
                "INSERT INTO scheduling_audit VALUES (?, ?, ?, ?, ?, ?, ?)",
                (uuid4().hex[:16], subscriber_id, request_id, actor_role, transition, reason_code, _utc_now()),
            )

    def list_audit(self, subscriber_id: str, limit: int = 30) -> list[dict]:
        with self.connect() as db:
            rows = db.execute(
                "SELECT * FROM scheduling_audit WHERE subscriber_id=? ORDER BY at_utc DESC LIMIT ?",
                (subscriber_id, limit),
            ).fetchall()
        return [dict(r) for r in rows]
