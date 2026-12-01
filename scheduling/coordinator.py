"""Trusted scheduling coordinator: policy bounds, conflict checks, draft versions, and idempotent commits."""
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Protocol
from uuid import uuid4
from zoneinfo import ZoneInfo

from .advisories import AdvisoryProvider
from .booking_repository import SchedulingRepository
from .datetime_resolver import resolve_slot
from .google_calendar import extract_meet_link
from .models import (
    AdvisoryResult, Conflict, IntentExtraction, Policy, Request, SchedulingProjection,
    Slot, Unavailable, utc,
)


class CalendarGateway(Protocol):
    def busy(self, calendars, window, *, include_transparent: bool = False): ...
    def get(self, calendar_id: str, event_id: str): ...
    def insert(self, calendar_id: str, event_id: str, req: Request): ...


@dataclass
class CallSchedulingDraft:
    request_id: str = field(default_factory=lambda: uuid4().hex[:16])
    version: int = 1
    state: str = "IDLE"  # IDLE, SCHED_COLLECT, SCHED_CHECK, SCHED_OFFER, SCHED_READBACK, SCHED_CONFIRM, SCHED_BOOKED, SCHED_PENDING, DECLINED
    date_phrase: str | None = None
    time_phrase: str | None = None
    timezone_phrase: str | None = None
    duration_minutes: int | None = None
    purpose: str | None = None
    online_meeting: bool = False
    attendee_email: str = ""
    slot: Slot | None = None
    resolved_tz: str | None = None
    offered_alternatives: list[Slot] = field(default_factory=list)
    alternative_rounds: int = 0
    readback_completed: bool = False
    readback_text: str | None = None
    confirmation_digest: str | None = None
    bookings: list[SchedulingProjection] = field(default_factory=list)

    def invalidate_slot(self, increment_version: bool = True) -> None:
        if increment_version:
            self.version += 1
        self.slot = None
        self.offered_alternatives = []
        self.readback_completed = False
        self.readback_text = None
        self.confirmation_digest = None


class SchedulerCore:
    """Stateless availability and idempotent commit engine backed by Gateway and SQLite Ledger."""

    def __init__(self, gateway: CalendarGateway, repo: SchedulingRepository, advisory_checker: AdvisoryProvider | None = None):
        self.gateway = gateway
        self.repo = repo
        self.advisories = advisory_checker

    def fits(self, policy: Policy, slot: Slot, now_utc: datetime) -> bool:
        a, b = utc(slot.start), utc(slot.end)
        zone = ZoneInfo(policy.tz)
        local_a = a.astimezone(zone)
        local_b = b.astimezone(zone)
        return (
            local_a.date() == local_b.date()
            and local_a.weekday() in policy.days
            and policy.opens <= local_a.time() <= policy.closes
            and policy.opens <= local_b.time() <= policy.closes
            and a >= utc(now_utc) + timedelta(minutes=policy.notice)
            and b <= utc(now_utc) + timedelta(days=policy.horizon)
            and timedelta(minutes=5) <= (b - a) <= timedelta(minutes=policy.max_duration)
        )

    @staticmethod
    def padded(policy: Policy, slot: Slot) -> Slot:
        delta = timedelta(minutes=policy.buffer)
        return Slot(utc(slot.start) - delta, utc(slot.end) + delta)

    def check_availability(
        self,
        policy: Policy,
        slot: Slot,
        now_utc: datetime,
        *,
        attendee_query: str = "",
    ) -> tuple[bool, AdvisoryResult]:
        if not policy.enabled:
            raise Unavailable("Scheduling is disabled")
        if not self.fits(policy, slot, now_utc):
            return False, AdvisoryResult(advisories_resolved=True, checked_sources=("policy",))

        window = self.padded(policy, slot)
        busy_slots = self.gateway.busy(policy.calendars, window, include_transparent=policy.allow_transparent_blocks)
        adv = (
            self.advisories.check(policy, window, attendee_query=attendee_query)
            if self.advisories is not None
            else AdvisoryResult(advisories_resolved=True, checked_sources=())
        )
        all_busy = list(busy_slots) + list(adv.hard_blocks)
        is_free = not any(window.overlaps(block) for block in all_busy)
        combined = AdvisoryResult(
            advisories_resolved=adv.advisories_resolved,
            hard_blocks=adv.hard_blocks,
            pending_reasons=adv.pending_reasons,
            checked_sources=("google_calendar",) + adv.checked_sources,
        )
        return is_free, combined

    def alternatives(self, policy: Policy, requested: Slot, now_utc: datetime, limit: int = 3) -> list[Slot]:
        if not policy.enabled:
            return []
        start = max(utc(requested.start), utc(now_utc) + timedelta(minutes=policy.notice))
        step_sec = int(timedelta(minutes=policy.step).total_seconds())
        aligned = datetime.fromtimestamp(((int(start.timestamp()) + step_sec - 1) // step_sec) * step_sec, utc(start).tzinfo)
        end = min(utc(now_utc) + timedelta(days=policy.horizon), aligned + timedelta(days=7))
        duration = utc(requested.end) - utc(requested.start)
        if aligned >= end or (end - aligned) < duration:
            return []

        scan_window = self.padded(policy, Slot(aligned, end))
        busy_slots = list(self.gateway.busy(policy.calendars, scan_window, include_transparent=policy.allow_transparent_blocks))
        if self.advisories is not None:
            adv = self.advisories.check(policy, scan_window)
            busy_slots.extend(adv.hard_blocks)

        result: list[Slot] = []
        cursor = aligned
        step_td = timedelta(minutes=policy.step)
        same_day_picked: list[Slot] = []
        other_day_picked: list[Slot] = []
        req_date = utc(requested.start).astimezone(ZoneInfo(policy.tz)).date()

        while cursor + duration <= end and len(same_day_picked) + len(other_day_picked) < max(limit * 3, 6):
            candidate = Slot(cursor, cursor + duration)
            if self.fits(policy, candidate, now_utc) and not any(self.padded(policy, candidate).overlaps(b) for b in busy_slots):
                if utc(candidate.start).astimezone(ZoneInfo(policy.tz)).date() == req_date:
                    same_day_picked.append(candidate)
                else:
                    other_day_picked.append(candidate)
            cursor += step_td
        result = (same_day_picked[:2] + other_day_picked)[:limit]
        if len(result) < limit:
            extras = [s for s in same_day_picked + other_day_picked if s not in result]
            result.extend(extras[: limit - len(result)])
        return result[:limit]

    def book(
        self,
        policy: Policy,
        req: Request,
        now_utc: datetime,
        *,
        confirmed_digest: str,
        authorized: bool = False,
        advisories_resolved: bool = False,
        owner_approved: bool = False,
    ) -> dict:
        """Authorised, lock-protected, idempotent booking commit."""
        if not (
            policy.enabled
            and policy.live_writes_enabled
            and authorized
            and (policy.auto_book or owner_approved)
            and advisories_resolved
            and req.subscriber == policy.subscriber
        ):
            return {"status": "PENDING_APPROVAL"}
        if confirmed_digest != req.digest() or req.target_calendar_id != policy.calendar:
            return {"status": "NEEDS_CONFIRMATION"}

        eid = req.event_id()

        def _precheck():
            try:
                free, adv = self.check_availability(policy, req.slot, now_utc)
            except Unavailable:
                return "PENDING_UNAVAILABLE"
            if not adv.advisories_resolved:
                return "PENDING_APPROVAL"
            return "OK" if free else "CONFLICT"

        status, existing = self.repo.reserve_write(
            subscriber_id=req.subscriber,
            request_id=req.key,
            payload_digest=req.digest(),
            target_calendar_id=policy.calendar,
            event_id=eid,
            precheck_fn=_precheck,
        )
        if status == "EXISTING":
            return self.reconcile(policy, req)
        if status != "RESERVED":
            return {"status": status}

        try:
            event = self.gateway.insert(policy.calendar, eid, req)
        except Exception as exc:
            err_code = str(getattr(getattr(exc, "resp", None), "status", type(exc).__name__))
            self.repo.mark_ledger_state(req.subscriber, req.key, "PENDING_RECONCILIATION", error_code=err_code)
            return {"status": "PENDING_RECONCILIATION", "event_id": eid}
        return self._finish(policy, req, event)

    def _finish(self, policy: Policy, req: Request, event: dict | None) -> dict:
        try:
            if not isinstance(event, dict):
                return {"status": "PENDING_RECONCILIATION", "event_id": req.event_id()}
            if event.get("id") != req.event_id() or event.get("status") == "cancelled":
                return {"status": "PENDING_RECONCILIATION", "event_id": req.event_id()}
            priv = ((event.get("extendedProperties") or {}).get("private") or {})
            if priv.get("pca_digest") != req.digest():
                return {"status": "PENDING_RECONCILIATION", "event_id": req.event_id()}
            if event.get("summary") != req.title or event.get("attendeesOmitted"):
                return {"status": "PENDING_RECONCILIATION", "event_id": req.event_id()}
            expected_att = {req.attendee.strip().casefold()} if req.attendee else set()
            attendees = event.get("attendees", [])
            if not isinstance(attendees, list):
                return {"status": "PENDING_RECONCILIATION", "event_id": req.event_id()}
            actual_att = {
                str(a["email"]).strip().casefold()
                for a in attendees
                if not (a.get("organizer") or a.get("self")) or str(a["email"]).strip().casefold() in expected_att
            }
            if actual_att != expected_att:
                return {"status": "PENDING_RECONCILIATION", "event_id": req.event_id()}
            ev_start = utc(datetime.fromisoformat(event["start"]["dateTime"].replace("Z", "+00:00")))
            ev_end = utc(datetime.fromisoformat(event["end"]["dateTime"].replace("Z", "+00:00")))
            if ev_start != utc(req.slot.start) or ev_end != utc(req.slot.end):
                return {"status": "PENDING_RECONCILIATION", "event_id": req.event_id()}
            self.repo.mark_ledger_state(req.subscriber, req.key, "BOOKED")
        except (KeyError, ValueError, TypeError, AttributeError):
            return {"status": "PENDING_RECONCILIATION", "event_id": req.event_id()}

        meet_link, meet_status = extract_meet_link(event) if req.meet else (None, "NOT_REQUESTED")
        return {
            "status": "BOOKED",
            "event_id": req.event_id(),
            "html_link": event.get("htmlLink"),
            "meet_link": meet_link,
            "meet_status": meet_status,
            "invitation_status": "SUBMITTED" if req.attendee else "NOT_REQUESTED",
        }

    def reconcile(self, policy: Policy, req: Request) -> dict:
        if policy.subscriber != req.subscriber:
            return {"status": "PENDING_APPROVAL"}
        row = self.repo.get_ledger(req.subscriber, req.key)
        if not row:
            return {"status": "PENDING_RECONCILIATION"}
        if (row["payload_digest"], row["target_calendar_id"], row["event_id"]) != (req.digest(), policy.calendar, req.event_id()):
            return {"status": "KEY_MISMATCH"}
        try:
            event = self.gateway.get(policy.calendar, req.event_id())
        except Exception:
            return {"status": "PENDING_RECONCILIATION"}
        if event is None:
            return {"status": "PENDING_RECONCILIATION", "event_id": req.event_id()}
        return self._finish(policy, req, event)


def format_slot_speech(slot: Slot, tz_name: str) -> str:
    zone = ZoneInfo(tz_name)
    local_s = utc(slot.start).astimezone(zone)
    mins = int((utc(slot.end) - utc(slot.start)).total_seconds() // 60)
    hour_12 = local_s.strftime("%I:%M %p").lstrip("0")
    day_str = local_s.strftime("%A, %d %B").replace(" 0", " ")
    tz_label = "India time" if tz_name == "Asia/Kolkata" else tz_name.replace("_", " ")
    return f"{mins}-minute meeting on {day_str} at {hour_12} {tz_label}"


class SchedulingCoordinator:
    """High-level conversation coordinator bridging voice extraction, availability, confirmation, and persistence."""

    def __init__(self, core: SchedulerCore, repo: SchedulingRepository):
        self.core = core
        self.repo = repo

    def handle_turn(
        self,
        *,
        policy: Policy,
        draft: CallSchedulingDraft,
        extraction: IntentExtraction,
        call_id: str,
        now_utc: datetime,
        caller_verified: bool = False,
        subscriber_name: str = "the subscriber",
    ) -> tuple[str, SchedulingProjection | None]:
        """Advance scheduling draft deterministically and return safe spoken reply + projection."""
        if not policy.enabled:
            return "I can pass a message along to schedule that for you. Would you like me to note the details?", None

        if len(draft.bookings) >= policy.max_bookings_per_call and extraction.intent == "schedule":
            return "I've reached the booking limit for this call. I can note any remaining details as a message.", None

        if extraction.intent == "decline":
            draft.state = "DECLINED"
            self._persist_request(policy, draft, call_id, "DECLINED")
            return "No problem. We won't schedule that appointment.", None

        # Choosing offered alternative (1/2/3 or time selection)
        if draft.state == "SCHED_OFFER" and extraction.intent == "choose_alternative" and extraction.alternative_index:
            idx = extraction.alternative_index - 1
            if 0 <= idx < len(draft.offered_alternatives):
                chosen = draft.offered_alternatives[idx]
                draft.invalidate_slot(increment_version=True)
                draft.slot = chosen
                draft.resolved_tz = policy.tz
                return self._check_and_prepare_readback(policy, draft, call_id, now_utc, caller_verified, subscriber_name)

        # Updating fields on new request, clarification, or correction
        changed = False
        for attr in ("date_phrase", "time_phrase", "timezone_phrase", "duration_minutes"):
            val = getattr(extraction, attr)
            if val is not None and val != getattr(draft, attr):
                setattr(draft, attr, val)
                changed = True
        if extraction.purpose and (not draft.purpose or extraction.intent in ("schedule", "correct")):
            draft.purpose = extraction.purpose[:120]
        if extraction.online_meeting is not None:
            draft.online_meeting = bool(extraction.online_meeting) and policy.meet_enabled
        if extraction.attendee_email and policy.invitations_enabled:
            draft.attendee_email = extraction.attendee_email.strip().casefold()
            changed = True
        if changed or extraction.intent == "correct":
            draft.invalidate_slot(increment_version=True)

        # Affirmative confirmation after readback
        if extraction.intent == "affirm" and draft.state in ("SCHED_READBACK", "SCHED_CONFIRM"):
            if not draft.readback_completed or not draft.slot or not draft.confirmation_digest:
                return "Let me confirm the exact slot first before booking.", None
            return self._commit_confirmed(policy, draft, call_id, now_utc, caller_verified, subscriber_name)

        # Resolve date/time/duration/purpose
        draft.state = "SCHED_COLLECT"
        res = resolve_slot(
            date_phrase=draft.date_phrase,
            time_phrase=draft.time_phrase,
            duration_minutes=draft.duration_minutes,
            timezone_phrase=draft.timezone_phrase,
            default_tz=policy.tz,
            default_duration=policy.default_duration,
            now_utc=now_utc,
        )
        if res.status != "RESOLVED" or res.slot is None:
            return res.clarification or "What date and time would you like?", None
        draft.slot = res.slot
        draft.resolved_tz = res.resolved_tz or policy.tz
        return self._check_and_prepare_readback(policy, draft, call_id, now_utc, caller_verified, subscriber_name)

    def _build_request(self, policy: Policy, draft: CallSchedulingDraft) -> Request:
        assert draft.slot is not None
        title = draft.purpose or "Appointment request"
        return Request(
            key=draft.request_id,
            subscriber=policy.subscriber,
            slot=draft.slot,
            title=title[:120],
            target_calendar_id=policy.calendar,
            version=draft.version,
            attendee=draft.attendee_email if policy.invitations_enabled else "",
            meet=bool(draft.online_meeting and policy.meet_enabled),
        )

    def _check_and_prepare_readback(
        self,
        policy: Policy,
        draft: CallSchedulingDraft,
        call_id: str,
        now_utc: datetime,
        caller_verified: bool,
        subscriber_name: str,
    ) -> tuple[str, SchedulingProjection | None]:
        assert draft.slot is not None
        draft.state = "SCHED_CHECK"
        can_disclose = caller_verified or policy.availability_disclosure_to_unknown_callers
        req = self._build_request(policy, draft)

        try:
            is_free, adv = self.core.check_availability(policy, draft.slot, now_utc, attendee_query=draft.attendee_email)
        except Unavailable:
            draft.state = "SCHED_PENDING"
            proj = self._persist_request(policy, draft, call_id, "PENDING_UNAVAILABLE", checked_sources=["google_calendar"], reason_code="CALENDAR_UNAVAILABLE")
            return "I couldn't verify the schedule right now. I can pass your request on for confirmation.", proj

        if not self.core.fits(policy, draft.slot, now_utc) or not is_free:
            if not can_disclose:
                draft.state = "SCHED_PENDING"
                proj = self._persist_request(policy, draft, call_id, "PENDING_APPROVAL", checked_sources=list(adv.checked_sources), reason_code="UNKNOWN_CALLER_NO_DISCLOSURE")
                first = subscriber_name.split()[0]
                return f"I can send that request to {first} for approval. It isn't booked yet.", proj
            if draft.alternative_rounds >= policy.max_alternative_rounds:
                draft.state = "SCHED_PENDING"
                proj = self._persist_request(policy, draft, call_id, "CONFLICT", checked_sources=list(adv.checked_sources), reason_code="MAX_ALTERNATIVE_ROUNDS")
                return "Those times aren't available. Would you like me to pass your request along instead?", proj
            alts = self.core.alternatives(policy, draft.slot, now_utc, limit=policy.max_alternatives)
            draft.offered_alternatives = alts
            draft.alternative_rounds += 1
            draft.state = "SCHED_OFFER"
            self._persist_request(policy, draft, call_id, "OFFERED", checked_sources=list(adv.checked_sources), alternatives=alts)
            if alts:
                labels = [utc(s.start).astimezone(ZoneInfo(policy.tz)).strftime("%I:%M %p").lstrip("0") for s in alts[:3]]
                joined = " or ".join([", ".join(labels[:-1]), labels[-1]] if len(labels) > 1 else labels)
                return f"That time isn't available. Would {joined} work instead?", None
            return "That time isn't available. Could you suggest another day or time?", None

        desc = format_slot_speech(draft.slot, policy.tz)
        draft.state = "SCHED_READBACK"
        draft.readback_completed = True
        draft.confirmation_digest = req.digest()
        can_auto = policy.live_writes_enabled and policy.auto_book and caller_verified and adv.advisories_resolved
        if can_auto:
            draft.readback_text = f"I can arrange a {desc}. Shall I schedule it?"
        else:
            draft.readback_text = f"I have your request for a {desc} to send for approval. Is that right?"
        self._persist_request(policy, draft, call_id, "NEEDS_CONFIRMATION", checked_sources=list(adv.checked_sources))
        return draft.readback_text, None

    def _commit_confirmed(
        self,
        policy: Policy,
        draft: CallSchedulingDraft,
        call_id: str,
        now_utc: datetime,
        caller_verified: bool,
        subscriber_name: str,
    ) -> tuple[str, SchedulingProjection | None]:
        req = self._build_request(policy, draft)
        first = subscriber_name.split()[0]
        try:
            _, adv = self.core.check_availability(policy, req.slot, now_utc)
        except Unavailable:
            draft.state = "SCHED_PENDING"
            proj = self._persist_request(policy, draft, call_id, "PENDING_UNAVAILABLE", reason_code="CALENDAR_UNAVAILABLE")
            return "I couldn't verify the schedule right now. I've saved your request for confirmation.", proj

        if not (policy.live_writes_enabled and policy.auto_book and caller_verified and adv.advisories_resolved):
            draft.state = "SCHED_PENDING"
            reason = adv.pending_reasons[0] if adv.pending_reasons else ("OWNER_APPROVAL_REQUIRED" if not caller_verified else "WRITES_DISABLED")
            proj = self._persist_request(policy, draft, call_id, "PENDING_APPROVAL", checked_sources=list(adv.checked_sources), reason_code=reason)
            draft.bookings.append(proj)
            return f"I've passed your request to {first} for approval. It isn't booked yet.", proj

        draft.state = "SCHED_COMMIT"
        result = self.core.book(
            policy,
            req,
            now_utc,
            confirmed_digest=draft.confirmation_digest or "",
            authorized=True,
            advisories_resolved=adv.advisories_resolved,
        )
        st = result.get("status", "PENDING_RECONCILIATION")
        if st == "BOOKED":
            draft.state = "SCHED_BOOKED"
            proj = self._persist_request(
                policy,
                draft,
                call_id,
                "BOOKED",
                checked_sources=list(adv.checked_sources),
                event_id=result.get("event_id"),
                html_link=result.get("html_link"),
                meet_link=result.get("meet_link"),
                meet_status=result.get("meet_status", "NOT_REQUESTED"),
                invitation_status=result.get("invitation_status", "NOT_REQUESTED"),
            )
            draft.bookings.append(proj)
            desc = format_slot_speech(req.slot, policy.tz)
            extra = []
            if result.get("invitation_status") == "SUBMITTED":
                extra.append("I've requested the calendar invitation.")
            if result.get("meet_status") == "PENDING":
                extra.append("Your video link is still being prepared.")
            elif result.get("meet_link"):
                extra.append("A Google Meet link is included.")
            speech = f"The meeting is scheduled for {desc}. " + " ".join(extra)
            return speech.strip(), proj
        if st == "CONFLICT":
            alts = self.core.alternatives(policy, req.slot, now_utc, limit=policy.max_alternatives)
            draft.invalidate_slot(increment_version=True)
            draft.offered_alternatives = alts
            draft.state = "SCHED_OFFER"
            self._persist_request(policy, draft, call_id, "CONFLICT", alternatives=alts, reason_code="SLOT_BECAME_BUSY")
            if alts:
                labels = [utc(s.start).astimezone(ZoneInfo(policy.tz)).strftime("%I:%M %p").lstrip("0") for s in alts[:3]]
                return f"That time has just become unavailable. Would {' or '.join(labels)} work instead?", None
            return "That time has just become unavailable. Could you choose another time?", None

        draft.state = "SCHED_PENDING"
        proj = self._persist_request(policy, draft, call_id, st, checked_sources=list(adv.checked_sources), event_id=result.get("event_id"), reason_code=st)
        draft.bookings.append(proj)
        return f"I couldn't confirm the booking immediately, so I've saved your request for {first} to review.", proj

    def _persist_request(
        self,
        policy: Policy,
        draft: CallSchedulingDraft,
        call_id: str,
        status: str,
        *,
        checked_sources: list[str] | None = None,
        alternatives: list[Slot] | None = None,
        event_id: str | None = None,
        html_link: str | None = None,
        meet_link: str | None = None,
        meet_status: str = "NOT_REQUESTED",
        invitation_status: str = "NOT_REQUESTED",
        reason_code: str | None = None,
    ) -> SchedulingProjection:
        start_iso = utc(draft.slot.start).isoformat() if draft.slot else None
        end_iso = utc(draft.slot.end).isoformat() if draft.slot else None
        proj = SchedulingProjection(
            request_id=draft.request_id,
            status=status,
            version=draft.version,
            summary=draft.purpose or "Appointment request",
            start_utc=start_iso,
            end_utc=end_iso,
            timezone=draft.resolved_tz or policy.tz,
            target_calendar_id=policy.calendar,
            event_id=event_id,
            html_link=html_link,
            meet_link=meet_link,
            meet_status=meet_status,
            invitation_status=invitation_status,
            reason_code=reason_code,
            checked_sources=list(checked_sources or []),
            alternatives=[s.to_dict() for s in (alternatives or [])],
        )
        self.repo.upsert_request(
            subscriber_id=policy.subscriber,
            request_id=draft.request_id,
            call_id=call_id,
            version=draft.version,
            status=status,
            payload=proj.model_dump(mode="json"),
            confirmation_digest=draft.confirmation_digest,
            target_calendar_id=policy.calendar,
            start_utc=start_iso,
            end_utc=end_iso,
            timezone=proj.timezone,
        )
        if status in ("BOOKED", "PENDING_APPROVAL", "PENDING_UNAVAILABLE", "PENDING_RECONCILIATION"):
            self.repo.enqueue_outbox(policy.subscriber, draft.request_id, call_id, f"OUTCOME_{status}", proj.model_dump(mode="json"))
        self.repo.audit(policy.subscriber, draft.request_id, "coordinator", f"REQUEST_{status}", reason_code)
        return proj
