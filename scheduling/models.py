"""Typed domain models, policy constraints, canonical digests, and safe projection types."""
from dataclasses import dataclass, field
from datetime import datetime, time, timezone
import hashlib
import json
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field

UTC = timezone.utc


class Unavailable(Exception):
    """Raised when an authoritative availability or storage dependency cannot be verified."""


class UnknownWrite(Exception):
    """Raised when a remote write outcome is uncertain and requires reconciliation."""


class Conflict(Exception):
    """Raised when the requested slot overlaps a policy constraint or busy interval."""


def utc(dt: datetime) -> datetime:
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("Explicit timezone required")
    return dt.astimezone(UTC)


@dataclass(frozen=True)
class Slot:
    start: datetime
    end: datetime

    def __post_init__(self):
        if utc(self.end) <= utc(self.start):
            raise ValueError("Invalid interval: end must be strictly after start")

    def overlaps(self, other: "Slot") -> bool:
        return utc(self.start) < utc(other.end) and utc(other.start) < utc(self.end)

    def to_dict(self) -> dict[str, str]:
        return {"start": utc(self.start).isoformat(), "end": utc(self.end).isoformat()}


@dataclass(frozen=True)
class ManualBlock:
    block_id: str
    start_utc: datetime
    end_utc: datetime
    reason_code: str = "OWNER_BLOCK"

    def as_slot(self) -> Slot:
        return Slot(self.start_utc, self.end_utc)


@dataclass(frozen=True)
class AdvisoryResult:
    advisories_resolved: bool
    hard_blocks: tuple[Slot, ...] = ()
    pending_reasons: tuple[str, ...] = ()
    checked_sources: tuple[str, ...] = ()


@dataclass(frozen=True)
class Policy:
    subscriber: str
    calendar: str
    calendars: tuple[str, ...]
    tz: str = "Asia/Kolkata"
    days: tuple[int, ...] = (0, 1, 2, 3, 4)
    opens: time = time(9, 0)
    closes: time = time(18, 0)
    buffer: int = 15
    notice: int = 120
    horizon: int = 30
    default_duration: int = 30
    max_duration: int = 120
    step: int = 15
    enabled: bool = False
    auto_book: bool = False
    live_writes_enabled: bool = False
    unknown_caller_policy: Literal["OWNER_APPROVAL", "DENY", "ALLOW_VERIFIED_ONLY"] = "OWNER_APPROVAL"
    availability_disclosure_to_unknown_callers: bool = False
    allow_transparent_blocks: bool = False
    tasks_enabled: bool = False
    tasks_block_day: bool = False
    task_list_ids: tuple[str, ...] = ()
    gmail_enabled: bool = False
    gmail_required: bool = False
    contacts_enabled: bool = False
    meet_enabled: bool = False
    invitations_enabled: bool = False
    max_alternatives: int = 3
    max_alternative_rounds: int = 3
    max_bookings_per_call: int = 2
    read_deadline_seconds: int = 5
    commit_deadline_seconds: int = 8
    manual_blocks: tuple[ManualBlock, ...] = ()
    approved_caller_tokens: tuple[str, ...] = ()

    def __post_init__(self):
        ZoneInfo(self.tz)
        if self.enabled and (not self.calendars or self.calendar not in self.calendars):
            raise ValueError("Target calendar must be included in checked calendars when scheduling is enabled")
        if self.opens >= self.closes:
            raise ValueError("Working hours opening time must precede closing time")
        if min(self.step, self.horizon, self.max_duration, self.default_duration) <= 0 or min(self.buffer, self.notice) < 0:
            raise ValueError("Scheduling numeric bounds must be positive/non-negative")


@dataclass(frozen=True)
class Request:
    key: str
    subscriber: str
    slot: Slot
    title: str
    target_calendar_id: str = "primary"
    version: int = 1
    attendee: str = ""
    meet: bool = False
    owner_approval_digest: str = ""

    def payload(self) -> dict[str, object]:
        return {
            "subscriber": self.subscriber,
            "target_calendar_id": self.target_calendar_id,
            "version": self.version,
            "start": utc(self.slot.start).isoformat(),
            "end": utc(self.slot.end).isoformat(),
            "title": self.title,
            "attendee": self.attendee.strip().casefold(),
            "meet": bool(self.meet),
        }

    def digest(self) -> str:
        return hashlib.sha256(json.dumps(self.payload(), sort_keys=True).encode()).hexdigest()

    def event_id(self) -> str:
        # Lowercase sha256 hex is valid Google Calendar base32hex [0-9a-v].
        return hashlib.sha256(f"pca-v1:{self.subscriber}:{self.key}".encode()).hexdigest()


class IntentExtraction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    intent: Literal[
        "message",
        "schedule",
        "clarification",
        "choose_alternative",
        "correct",
        "affirm",
        "decline",
        "unknown",
    ]
    date_phrase: str | None = Field(default=None, max_length=120)
    time_phrase: str | None = Field(default=None, max_length=120)
    timezone_phrase: str | None = Field(default=None, max_length=80)
    duration_minutes: int | None = Field(default=None, ge=5, le=120)
    purpose: str | None = Field(default=None, max_length=180)
    alternative_index: int | None = Field(default=None, ge=1, le=3)
    online_meeting: bool | None = None
    attendee_email: str | None = Field(default=None, max_length=180)


class SchedulingProjection(BaseModel):
    request_id: str
    status: str
    version: int = 1
    summary: str
    start_utc: str | None = None
    end_utc: str | None = None
    timezone: str = "Asia/Kolkata"
    target_calendar_id: str | None = None
    event_id: str | None = None
    html_link: str | None = None
    meet_link: str | None = None
    meet_status: Literal["NOT_REQUESTED", "PENDING", "READY", "FAILED"] = "NOT_REQUESTED"
    invitation_status: Literal["NOT_REQUESTED", "SUBMITTED", "UNKNOWN"] = "NOT_REQUESTED"
    reason_code: str | None = None
    checked_sources: list[str] = Field(default_factory=list)
    alternatives: list[dict[str, str]] = Field(default_factory=list)
