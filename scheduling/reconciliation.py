"""Bounded write reconciliation and durable inbox outbox replay workers."""
from datetime import UTC, datetime, timedelta
import json

from .booking_repository import SchedulingRepository
from .config import parse_iso_utc, policy_from_dict
from .coordinator import SchedulerCore
from .models import Request, Slot

BACKOFF_SECONDS = (15, 60, 300, 1800)


def run_reconciliation_pass(
    repo: SchedulingRepository,
    gateway_factory,
    *,
    now_utc: datetime | None = None,
) -> list[dict]:
    """Reconcile due WRITING / PENDING_RECONCILIATION ledger entries without creating new IDs."""
    now_dt = (now_utc or datetime.now(UTC)).astimezone(UTC)
    due = repo.due_reconciliations(now_dt.isoformat())
    outcomes: list[dict] = []
    for row in due:
        sub_id = row["subscriber_id"]
        req_id = row["request_id"]
        req_rec = repo.get_request(sub_id, req_id)
        if not req_rec:
            continue
        gw = gateway_factory(sub_id)
        if gw is None:
            delay = BACKOFF_SECONDS[min(int(row["attempts"]), len(BACKOFF_SECONDS) - 1)]
            repo.bump_reconcile_attempt(sub_id, req_id, (now_dt + timedelta(seconds=delay)).isoformat(), "NO_CREDENTIALS")
            continue
        _, pol_dict = repo.get_policy(sub_id)
        policy = policy_from_dict(sub_id, pol_dict)
        p = req_rec["payload"]
        req = Request(
            key=req_id,
            subscriber=sub_id,
            slot=Slot(parse_iso_utc(req_rec["start_utc"]), parse_iso_utc(req_rec["end_utc"])),
            title=p.get("summary") or "Appointment request",
            target_calendar_id=row["target_calendar_id"],
            version=req_rec["version"],
            attendee=p.get("attendee") or "",
            meet=p.get("meet_status", "NOT_REQUESTED") != "NOT_REQUESTED",
        )
        res = SchedulerCore(gw, repo).reconcile(policy, req)
        if res["status"] == "BOOKED":
            updated_payload = {**p, **res, "status": "BOOKED"}
            repo.upsert_request(
                subscriber_id=sub_id,
                request_id=req_id,
                call_id=req_rec["call_id"],
                version=req_rec["version"],
                status="BOOKED",
                payload=updated_payload,
                confirmation_digest=req_rec.get("confirmation_digest"),
                target_calendar_id=row["target_calendar_id"],
                start_utc=req_rec["start_utc"],
                end_utc=req_rec["end_utc"],
                timezone=req_rec["timezone"],
            )
            repo.enqueue_outbox(sub_id, req_id, req_rec["call_id"], "OUTCOME_BOOKED_RECONCILED", updated_payload)
            repo.audit(sub_id, req_id, "reconciler", "RECONCILED_BOOKED", "EVENT_VERIFIED")
        else:
            delay = BACKOFF_SECONDS[min(int(row["attempts"]), len(BACKOFF_SECONDS) - 1)]
            repo.bump_reconcile_attempt(sub_id, req_id, (now_dt + timedelta(seconds=delay)).isoformat(), res["status"])
        outcomes.append({"subscriber_id": sub_id, "request_id": req_id, **res})
    return outcomes


def drain_outbox(repo: SchedulingRepository, message_repo) -> int:
    """Project booking outcomes idempotently onto existing subscriber inbox Message records."""
    pending = repo.pending_outbox()
    processed = 0
    for item in pending:
        sub_id = item["subscriber_id"]
        call_id = item["call_id"]
        payload = json.loads(item["payload_json"])
        msgs = message_repo.messages(sub_id)
        target_msg = next((m for m in msgs if m.id == call_id), None)
        if target_msg is None:
            continue
        existing = list(getattr(target_msg, "bookings", []) or [])
        by_id = {b["request_id"]: b for b in existing if isinstance(b, dict) and b.get("request_id")}
        by_id[payload["request_id"]] = payload
        updated = target_msg.model_copy(update={"bookings": list(by_id.values())})
        message_repo.update(updated)
        repo.mark_outbox(item["outbox_id"], "DELIVERED")
        processed += 1
    return processed
