"""Provider-neutral scheduling intent router separating messages/callbacks from calendar booking."""
import re

from .models import IntentExtraction

_MESSAGE_GUARD = re.compile(
    r"\b(?:tell|let\s+(?:him|her|them|akua|kojo|efua|james)\s+know|inform|remind|say\s+that|"
    r"pass\s+(?:along|on)|leave\s+(?:a\s+)?message)\b",
    re.I,
)
_CALLBACK_GUARD = re.compile(r"\b(?:call\s+(?:me\s+)?back|give\s+me\s+a\s+call|ring\s+me\s+back|callback)\b", re.I)
_EXPLICIT_SCHEDULE = re.compile(
    r"\b(?:schedule|book|arrange|set\s+up|make\s+an\s+appointment|reschedule)\b"
    r"(?:.*\b(?:meeting|appointment|call|slot|session|time|zoom|meet|catch\s*up))?|"
    r"\b(?:book|schedule|arrange|set\s+up)\s+(?:a|an|the)?\s*(?:meeting|appointment|call|slot|session|time)\b",
    re.I,
)
_ALTERNATIVE_PICK = re.compile(
    r"\b(?:first|second|third|option\s*[123]|number\s*[123]|[123](?:st|nd|rd))\b",
    re.I,
)
_CORRECTION = re.compile(r"\b(?:actually|instead|change\s+it|make\s+it|rather|move\s+it\s+to)\b", re.I)
_AFFIRM = re.compile(r"^(?:yes|yeah|ya|yaya|yep|yup|sure|please\s+do|go\s+ahead|that(?:'s|\s+is)\s+(?:right|correct|fine)|correct|schedule\s+it|book\s+it)\b", re.I)
_DECLINE = re.compile(r"^(?:no|nope|nah|cancel|never\s*mind|forget\s+it|no\s+thanks|no\s+thank\s+you)\b", re.I)


def extract_basic_phrases(text: str) -> dict[str, object]:
    raw = (text or "").strip()
    date_m = re.search(
        r"\b(today|tomorrow|(?:next|this)\s+(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)|"
        r"monday|tuesday|wednesday|thursday|friday|saturday|sunday|\d{4}-\d{2}-\d{2}|"
        r"\d{1,2}(?:st|nd|rd|th)?\s+(?:january|february|march|april|may|june|july|august|september|october|november|december)|"
        r"(?:january|february|march|april|may|june|july|august|september|october|november|december)\s+\d{1,2}(?:st|nd|rd|th)?)\b",
        raw,
        re.I,
    )
    time_m = re.search(
        r"\b(half past \d{1,2}(?:\s*(?:am|pm))?|\d{1,2}(?::\d{2})?\s*(?:am|pm)|noon|midnight|"
        r"(?:at\s+)(\d{1,2}(?::\d{2})?))\b",
        raw,
        re.I,
    )
    dur_m = re.search(r"\b(\d{1,3})\s*(minutes?|mins?|hours?|hrs?)\b", raw, re.I)
    email_m = re.search(r"\b([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})\b", raw)
    alt_idx = None
    low = raw.casefold()
    if "first" in low or "option 1" in low or "1st" in low:
        alt_idx = 1
    elif "second" in low or "option 2" in low or "2nd" in low:
        alt_idx = 2
    elif "third" in low or "option 3" in low or "3rd" in low:
        alt_idx = 3

    duration = None
    if dur_m:
        val = int(dur_m.group(1))
        unit = dur_m.group(2).casefold()
        duration = val * 60 if unit.startswith(("hour", "hr")) else val
        if not 5 <= duration <= 120:
            duration = None

    time_phrase = None
    if time_m:
        time_phrase = (time_m.group(2) or time_m.group(1)).strip()

    online = True if re.search(r"\b(?:google\s+meet|video\s+call|online\s+meeting)\b", raw, re.I) else None
    return {
        "date_phrase": date_m.group(1) if date_m else None,
        "time_phrase": time_phrase,
        "duration_minutes": duration,
        "alternative_index": alt_idx,
        "online_meeting": online,
        "attendee_email": email_m.group(1) if email_m else None,
    }


def route_utterance(current_sched_state: str | None, text: str) -> IntentExtraction:
    """Classify caller utterance using active scheduling state first, then explicit request signals."""
    raw = (text or "").strip()
    phrases = extract_basic_phrases(raw)

    # Already inside an active scheduling turn
    if current_sched_state in {
        "SCHED_COLLECT",
        "SCHED_CHECK",
        "SCHED_OFFER",
        "SCHED_READBACK",
        "SCHED_CONFIRM",
    }:
        if _DECLINE.match(raw):
            return IntentExtraction(intent="decline")
        if current_sched_state in ("SCHED_READBACK", "SCHED_CONFIRM") and _AFFIRM.match(raw) and not _CORRECTION.search(raw):
            return IntentExtraction(intent="affirm")
        if current_sched_state == "SCHED_OFFER" and (phrases["alternative_index"] or _ALTERNATIVE_PICK.search(raw)):
            return IntentExtraction(intent="choose_alternative", **{k: v for k, v in phrases.items() if k != "attendee_email"}, attendee_email=phrases["attendee_email"])
        if _CORRECTION.search(raw) or (
            current_sched_state in ("SCHED_READBACK", "SCHED_CONFIRM", "SCHED_OFFER")
            and (phrases["date_phrase"] or phrases["time_phrase"] or phrases["duration_minutes"])
        ):
            return IntentExtraction(intent="correct", purpose=raw[:180], **phrases)
        return IntentExtraction(intent="clarification", purpose=raw[:180], **phrases)

    # Guard against turning ordinary meeting messages or callbacks into bookings (A24, A25).
    if _MESSAGE_GUARD.search(raw) and not _EXPLICIT_SCHEDULE.search(raw):
        return IntentExtraction(intent="message")
    if _CALLBACK_GUARD.search(raw) and not re.search(r"\b(?:schedule|book|calendar\s+invite|appointment)\b", raw, re.I):
        return IntentExtraction(intent="message")
    if _EXPLICIT_SCHEDULE.search(raw):
        return IntentExtraction(intent="schedule", purpose=raw[:180], **phrases)
    return IntentExtraction(intent="message")
