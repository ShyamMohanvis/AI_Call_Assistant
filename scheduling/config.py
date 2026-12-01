"""Safe scheduling defaults and policy serialization helpers (default OFF)."""
from datetime import datetime, time
from typing import Any
from zoneinfo import ZoneInfo

from .models import ManualBlock, Policy

DEFAULT_POLICY: dict[str, Any] = {
    "scheduling_enabled": False,
    "live_google_writes_enabled": False,
    "automatic_booking_enabled": False,
    "unknown_caller_policy": "OWNER_APPROVAL",
    "availability_disclosure_to_unknown_callers": False,
    "timezone": "Asia/Kolkata",
    "working_days_iso": [1, 2, 3, 4, 5],
    "working_start": "09:00",
    "working_end": "18:00",
    "default_duration_minutes": 30,
    "max_duration_minutes": 120,
    "buffer_minutes": 15,
    "minimum_notice_minutes": 120,
    "horizon_days": 30,
    "alternative_search_days": 7,
    "alternative_step_minutes": 15,
    "max_alternatives": 3,
    "max_alternative_rounds": 3,
    "max_bookings_per_call": 2,
    "required_calendar_ids": [],
    "target_calendar_id": None,
    "allow_transparent_blocks": False,
    "tasks_enabled": False,
    "tasks_block_day": False,
    "task_list_ids": [],
    "gmail_enabled": False,
    "gmail_required": False,
    "contacts_enabled": False,
    "meet_enabled": False,
    "invitations_enabled": False,
    "read_deadline_seconds": 8,
    "commit_deadline_seconds": 10,
    "max_targeted_repairs_per_slice": 2,
    "approved_callers": [],
}


def default_policy_dict(tz: str = "Asia/Kolkata") -> dict[str, Any]:
    out = dict(DEFAULT_POLICY)
    out["timezone"] = tz
    return out


def _parse_hhmm(value: str, fallback: time) -> time:
    try:
        hh, mm = str(value).strip().split(":", 1)
        return time(int(hh), int(mm))
    except (ValueError, TypeError):
        return fallback


def validate_policy_dict(raw: dict[str, Any] | None) -> dict[str, Any]:
    merged = default_policy_dict()
    if isinstance(raw, dict):
        for key in DEFAULT_POLICY:
            if key in raw:
                merged[key] = raw[key]

    tz = str(merged["timezone"] or "Asia/Kolkata").strip()
    ZoneInfo(tz)
    merged["timezone"] = tz

    days_iso = [int(d) for d in (merged.get("working_days_iso") or [1, 2, 3, 4, 5]) if 1 <= int(d) <= 7]
    if not days_iso:
        raise ValueError("Select at least one working day")
    merged["working_days_iso"] = sorted(set(days_iso))

    opens = _parse_hhmm(merged["working_start"], time(9, 0))
    closes = _parse_hhmm(merged["working_end"], time(18, 0))
    if opens >= closes:
        raise ValueError("Working start time must precede working end time")
    merged["working_start"] = opens.strftime("%H:%M")
    merged["working_end"] = closes.strftime("%H:%M")

    merged["default_duration_minutes"] = max(5, min(120, int(merged["default_duration_minutes"])))
    merged["max_duration_minutes"] = max(merged["default_duration_minutes"], min(240, int(merged["max_duration_minutes"])))
    merged["buffer_minutes"] = max(0, min(120, int(merged["buffer_minutes"])))
    merged["minimum_notice_minutes"] = max(0, min(10080, int(merged["minimum_notice_minutes"])))
    merged["horizon_days"] = max(1, min(90, int(merged["horizon_days"])))
    merged["alternative_step_minutes"] = max(5, min(60, int(merged["alternative_step_minutes"])))
    merged["max_alternatives"] = max(1, min(3, int(merged["max_alternatives"])))

    req_cals = [str(c).strip() for c in (merged.get("required_calendar_ids") or []) if str(c).strip()]
    target = str(merged.get("target_calendar_id") or "").strip() or None
    if target and target not in req_cals:
        req_cals.append(target)
    merged["required_calendar_ids"] = list(dict.fromkeys(req_cals))
    merged["target_calendar_id"] = target

    if merged.get("unknown_caller_policy") not in {"OWNER_APPROVAL", "DENY", "ALLOW_VERIFIED_ONLY"}:
        merged["unknown_caller_policy"] = "OWNER_APPROVAL"

    for flag in (
        "scheduling_enabled",
        "live_google_writes_enabled",
        "automatic_booking_enabled",
        "availability_disclosure_to_unknown_callers",
        "allow_transparent_blocks",
        "tasks_enabled",
        "tasks_block_day",
        "gmail_enabled",
        "gmail_required",
        "contacts_enabled",
        "meet_enabled",
        "invitations_enabled",
    ):
        merged[flag] = bool(merged.get(flag, False))

    if merged["scheduling_enabled"] and (not target or not merged["required_calendar_ids"]):
        raise ValueError("Select a writable target calendar before enabling scheduling")

    return merged


def policy_from_dict(
    subscriber: str,
    raw: dict[str, Any] | None,
    manual_blocks: tuple[ManualBlock, ...] = (),
) -> Policy:
    data = validate_policy_dict(raw)
    target = data["target_calendar_id"] or "primary"
    cals = tuple(data["required_calendar_ids"] or ([target] if target else []))
    if not data["scheduling_enabled"] and not cals:
        cals = ("primary",)
    return Policy(
        subscriber=subscriber,
        calendar=target,
        calendars=cals,
        tz=data["timezone"],
        days=tuple(d - 1 for d in data["working_days_iso"]),
        opens=_parse_hhmm(data["working_start"], time(9, 0)),
        closes=_parse_hhmm(data["working_end"], time(18, 0)),
        buffer=int(data["buffer_minutes"]),
        notice=int(data["minimum_notice_minutes"]),
        horizon=int(data["horizon_days"]),
        default_duration=int(data["default_duration_minutes"]),
        max_duration=int(data["max_duration_minutes"]),
        step=int(data["alternative_step_minutes"]),
        enabled=bool(data["scheduling_enabled"]),
        auto_book=bool(data["automatic_booking_enabled"]),
        live_writes_enabled=bool(data["live_google_writes_enabled"]),
        unknown_caller_policy=data["unknown_caller_policy"],
        availability_disclosure_to_unknown_callers=bool(data["availability_disclosure_to_unknown_callers"]),
        allow_transparent_blocks=bool(data["allow_transparent_blocks"]),
        tasks_enabled=bool(data["tasks_enabled"]),
        tasks_block_day=bool(data["tasks_block_day"]),
        task_list_ids=tuple(data.get("task_list_ids") or ()),
        gmail_enabled=bool(data["gmail_enabled"]),
        gmail_required=bool(data["gmail_required"]),
        contacts_enabled=bool(data["contacts_enabled"]),
        meet_enabled=bool(data["meet_enabled"]),
        invitations_enabled=bool(data["invitations_enabled"]),
        max_alternatives=int(data["max_alternatives"]),
        max_alternative_rounds=int(data["max_alternative_rounds"]),
        max_bookings_per_call=int(data["max_bookings_per_call"]),
        read_deadline_seconds=int(data["read_deadline_seconds"]),
        commit_deadline_seconds=int(data["commit_deadline_seconds"]),
        manual_blocks=tuple(manual_blocks),
        approved_caller_tokens=tuple(data.get("approved_callers") or ()),
    )


def parse_iso_utc(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))
