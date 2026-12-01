"""Deterministic timezone-aware date/time resolver with DST gap/fold guards."""
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .models import Slot, utc

WEEKDAYS = {
    "monday": 0,
    "mon": 0,
    "tuesday": 1,
    "tue": 1,
    "wednesday": 2,
    "wed": 2,
    "thursday": 3,
    "thu": 3,
    "friday": 4,
    "fri": 4,
    "saturday": 5,
    "sat": 5,
    "sunday": 6,
    "sun": 6,
}

MONTHS = {
    "january": 1, "jan": 1,
    "february": 2, "feb": 2,
    "march": 3, "mar": 3,
    "april": 4, "apr": 4,
    "may": 5,
    "june": 6, "jun": 6,
    "july": 7, "jul": 7,
    "august": 8, "aug": 8,
    "september": 9, "sep": 9, "sept": 9,
    "october": 10, "oct": 10,
    "november": 11, "nov": 11,
    "december": 12, "dec": 12,
}

TZ_ALIASES = {
    "ist": "Asia/Kolkata",
    "india": "Asia/Kolkata",
    "india time": "Asia/Kolkata",
    "gmt": "UTC",
    "utc": "UTC",
    "accra": "Africa/Accra",
    "ghana": "Africa/Accra",
    "ghana time": "Africa/Accra",
    "est": "America/New_York",
    "edt": "America/New_York",
    "pst": "America/Los_Angeles",
    "pdt": "America/Los_Angeles",
    "uk": "Europe/London",
    "london": "Europe/London",
    "bst": "Europe/London",
}


@dataclass(frozen=True)
class ResolutionResult:
    status: str  # RESOLVED, NEEDS_CLARIFICATION
    slot: Slot | None = None
    clarification: str | None = None
    reason_code: str | None = None
    resolved_tz: str | None = None


def resolve_local_datetime(local_naive: datetime, tz_name: str, fold: int | None = None) -> tuple[datetime | None, str | None]:
    """Validate a naive local wall time against DST nonexistent gaps and repeated folds."""
    zone = ZoneInfo(tz_name)
    dt0 = local_naive.replace(tzinfo=zone, fold=0)
    dt1 = local_naive.replace(tzinfo=zone, fold=1)

    round0 = utc(dt0).astimezone(zone).replace(tzinfo=None)
    round1 = utc(dt1).astimezone(zone).replace(tzinfo=None)
    if round0 != local_naive and round1 != local_naive:
        return None, "DST_NONEXISTENT_TIME"

    off0 = dt0.utcoffset()
    off1 = dt1.utcoffset()
    if off0 != off1:
        if fold not in (0, 1):
            return None, "DST_AMBIGUOUS_FOLD"
        chosen = dt0 if fold == 0 else dt1
        return utc(chosen).astimezone(zone), None
    return dt0, None


def parse_timezone_phrase(phrase: str | None, default_tz: str) -> tuple[str | None, str | None]:
    if not phrase or not phrase.strip():
        return default_tz, None
    cleaned = phrase.strip()
    low = cleaned.casefold()
    if low in TZ_ALIASES:
        return TZ_ALIASES[low], None
    if low in {"eastern", "pacific", "central", "america", "europe"}:
        return None, "AMBIGUOUS_TIMEZONE"
    try:
        ZoneInfo(cleaned)
        return cleaned, None
    except ZoneInfoNotFoundError:
        return None, "UNKNOWN_TIMEZONE"


def parse_date_phrase(phrase: str | None, now_utc: datetime, tz_name: str) -> tuple[date | None, str | None]:
    if not phrase or not phrase.strip():
        return None, "MISSING_DATE"
    low = re.sub(r"\s+", " ", phrase.strip().casefold())
    local_today = utc(now_utc).astimezone(ZoneInfo(tz_name)).date()

    if low == "today":
        return local_today, None
    if low == "tomorrow":
        return local_today + timedelta(days=1), None

    iso = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", low)
    if iso:
        try:
            return date(int(iso.group(1)), int(iso.group(2)), int(iso.group(3))), None
        except ValueError:
            return None, "INVALID_DATE"

    # Match "30 November", "November 30", "30th Nov 2026"
    m_dm = re.fullmatch(r"(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?([a-z]+)(?:\s+(\d{4}))?", low)
    m_md = re.fullmatch(r"([a-z]+)\s+(\d{1,2})(?:st|nd|rd|th)?(?:\s+(\d{4}))?", low)
    if m_dm or m_md:
        day_s, mon_s, yr_s = (m_dm.group(1), m_dm.group(2), m_dm.group(3)) if m_dm else (m_md.group(2), m_md.group(1), m_md.group(3))
        if mon_s in MONTHS:
            year = int(yr_s) if yr_s else local_today.year
            try:
                candidate = date(year, MONTHS[mon_s], int(day_s))
            except ValueError:
                return None, "INVALID_DATE"
            if not yr_s and candidate < local_today - timedelta(days=1):
                try:
                    candidate = date(year + 1, MONTHS[mon_s], int(day_s))
                except ValueError:
                    return None, "INVALID_DATE"
            return candidate, None

    # Weekday handling: "next Friday" is ambiguous unless user clarifies this/following week.
    if low.startswith("next "):
        wd_name = low.removeprefix("next ").strip()
        if wd_name in WEEKDAYS:
            return None, "AMBIGUOUS_NEXT_WEEKDAY"

    this_or_bare = low.removeprefix("this ").strip()
    if this_or_bare in WEEKDAYS:
        target_wd = WEEKDAYS[this_or_bare]
        delta = (target_wd - local_today.weekday()) % 7
        if delta == 0 and low.startswith("this "):
            delta = 0
        elif delta == 0:
            delta = 7
        return local_today + timedelta(days=delta), None

    return None, "UNPARSED_DATE"


def parse_time_phrase(phrase: str | None) -> tuple[time | None, str | None]:
    if not phrase or not phrase.strip():
        return None, "MISSING_TIME"
    low = re.sub(r"\s+", " ", phrase.strip().casefold().replace(".", ""))

    if low == "noon":
        return time(12, 0), None
    if low == "midnight":
        return time(0, 0), None

    half = re.fullmatch(r"half past (\d{1,2})(?:\s*(am|pm))?", low)
    if half:
        hour = int(half.group(1))
        mer = half.group(2)
        if not mer and 1 <= hour <= 11:
            if hour < 8:
                mer = "pm"
            else:
                return None, "AMBIGUOUS_AM_PM"
        if mer == "pm" and hour < 12:
            hour += 12
        elif mer == "am" and hour == 12:
            hour = 0
        if 0 <= hour <= 23:
            return time(hour, 30), None

    m = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?\s*(am|pm)?", low)
    if not m:
        return None, "UNPARSED_TIME"
    hour = int(m.group(1))
    minute = int(m.group(2) or 0)
    mer = m.group(3)
    if minute > 59:
        return None, "INVALID_TIME"

    if mer is None:
        if hour > 23:
            return None, "INVALID_TIME"
        if 1 <= hour <= 12:
            # Bare hours like "at 3" must be clarified for AM/PM.
            return None, "AMBIGUOUS_AM_PM"
        return time(hour, minute), None

    if not 1 <= hour <= 12:
        return None, "INVALID_TIME"
    if mer == "pm" and hour != 12:
        hour += 12
    elif mer == "am" and hour == 12:
        hour = 0
    return time(hour, minute), None


def resolve_slot(
    *,
    date_phrase: str | None,
    time_phrase: str | None,
    duration_minutes: int | None,
    timezone_phrase: str | None,
    default_tz: str,
    default_duration: int,
    now_utc: datetime,
    fold: int | None = None,
) -> ResolutionResult:
    tz_name, tz_err = parse_timezone_phrase(timezone_phrase, default_tz)
    if tz_err or not tz_name:
        return ResolutionResult(
            status="NEEDS_CLARIFICATION",
            reason_code=tz_err or "UNKNOWN_TIMEZONE",
            clarification="Which time zone did you mean for that appointment?",
        )

    day, d_err = parse_date_phrase(date_phrase, now_utc, tz_name)
    if d_err == "AMBIGUOUS_NEXT_WEEKDAY":
        return ResolutionResult(
            status="NEEDS_CLARIFICATION",
            reason_code=d_err,
            resolved_tz=tz_name,
            clarification=f"Did you mean this coming {date_phrase.removeprefix('next ').strip().title()}, or the following week?",
        )
    if d_err or day is None:
        return ResolutionResult(
            status="NEEDS_CLARIFICATION",
            reason_code=d_err or "MISSING_DATE",
            resolved_tz=tz_name,
            clarification="What date would you like to request for the meeting?",
        )

    clock, t_err = parse_time_phrase(time_phrase)
    if t_err == "AMBIGUOUS_AM_PM":
        return ResolutionResult(
            status="NEEDS_CLARIFICATION",
            reason_code=t_err,
            resolved_tz=tz_name,
            clarification=f"Did you mean {time_phrase.strip()} in the morning or afternoon?",
        )
    if t_err or clock is None:
        return ResolutionResult(
            status="NEEDS_CLARIFICATION",
            reason_code=t_err or "MISSING_TIME",
            resolved_tz=tz_name,
            clarification="What time would you like for the meeting?",
        )

    dur = duration_minutes or default_duration
    start_naive = datetime.combine(day, clock)
    start_local, dst_err = resolve_local_datetime(start_naive, tz_name, fold=fold)
    if dst_err == "DST_NONEXISTENT_TIME":
        return ResolutionResult(
            status="NEEDS_CLARIFICATION",
            reason_code=dst_err,
            resolved_tz=tz_name,
            clarification="That local time does not exist due to a daylight saving shift. Could you choose another time?",
        )
    if dst_err == "DST_AMBIGUOUS_FOLD" or start_local is None:
        return ResolutionResult(
            status="NEEDS_CLARIFICATION",
            reason_code=dst_err or "DST_AMBIGUOUS_FOLD",
            resolved_tz=tz_name,
            clarification="That hour occurs twice due to daylight saving time. Did you mean before or after the time change?",
        )

    end_utc = utc(start_local) + timedelta(minutes=dur)
    return ResolutionResult(
        status="RESOLVED",
        slot=Slot(utc(start_local), end_utc),
        resolved_tz=tz_name,
    )
