"""Shared call lifecycle and validated records for the three demo modes."""
from datetime import UTC, datetime
from time import monotonic
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from engine import SCENARIOS, sms_preview

Provider = Literal["Offline", "Gemini Live", "Groq"]
Reason = Literal["Busy", "No answer", "Unreachable", "Answered normally"]
Outcome = Literal["Confirmed", "Declined", "Abandoned", "Bypassed", "Failed"]
SUBSCRIBERS = {"pilot-001": "Akua Mensah", "pilot-002": "Kojo Asare", "pilot-003": "Efua Owusu"}
NonBlank = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
EXAMPLES = {
    "Urgent business delivery": ("Delivery confirmation", "Busy"),
    "Appointment confirmation": ("Appointment reminder", "No answer"),
    "Personal callback request": ("Personal callback", "No answer"),
    "Caller refuses AI processing": ("Personal callback", "No answer"),
    "Unreachable subscriber": ("Delivery confirmation", "Unreachable"),
    "Caller corrects a captured message": ("Delivery confirmation", "Busy"),
    "AI provider unavailable": ("Appointment reminder", "No answer"),
}
CONSENT = (
    "Hello. I’m the automated call assistant. The person you called is unavailable. "
    "With your permission, I can transcribe this conversation and share your confirmed "
    "message with them. May I take a message?"
)
PROMPTS = {
    "name": "May I have your name? You can also say withheld.",
    "reason": "What would you like me to tell the subscriber?",
    "urgent": "Is the message urgent?",
    "wants_callback": "Would you like them to call back?",
    "callback": "What time would suit you? You can say anytime.",
}
ASSETS = {
    "consent": "step0.wav",
    "name": "step1.wav",
    "reason": "step2.wav",
}


def now():
    return datetime.now(UTC)


class Turn(BaseModel):
    role: Literal["caller", "assistant"]
    text: NonBlank = Field(max_length=4000)


class Latency(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    total_s: float = Field(ge=0)
    stt_s: float | None = Field(default=None, ge=0)
    llm_s: float | None = Field(default=None, ge=0)
    tts_s: float | None = Field(default=None, ge=0)
    first_chunk_s: float | None = Field(default=None, ge=0)


class Draft(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    name: str | None = Field(default=None, min_length=1, max_length=120)
    intent: str | None = Field(default=None, min_length=1, max_length=120)
    summary: NonBlank = Field(max_length=1500)
    urgent: bool | None = None
    callback_requested: bool | None = None
    callback_preference: str | None = Field(default=None, min_length=1, max_length=200)


class ProviderTransition(BaseModel):
    previous: Provider
    active: Provider
    category: str
    operation: str
    simulated: bool = False
    timestamp: datetime


class CallLog(BaseModel):
    id: str
    subscriber_id: str
    forwarding_reason: Reason
    duration_s: float = Field(ge=0)
    outcome: Outcome
    provider: Provider
    response_latency: list[Latency]
    provider_errors: int = Field(ge=0)
    provider_transitions: list[ProviderTransition] = Field(default_factory=list)
    consent_status: Literal["granted", "pending", "not_requested", "declined"] | None = None
    disclosure_completed: bool | None = None
    created_at: datetime


class Message(Draft):
    id: str
    subscriber_id: str
    caller_number: str | None = None
    forwarding_reason: Literal["Busy", "No answer", "Unreachable"]
    transcript: list[Turn] = Field(min_length=1, max_length=100)
    duration_s: float = Field(ge=0)
    confirmed: Literal[True]
    provider: Provider
    response_latency: list[Latency]
    provider_transitions: list[ProviderTransition] = Field(default_factory=list)
    notification_status: Literal["Preview ready", "Disabled"]
    consent_status: Literal["granted", "pending", "not_requested", "declined"] | None = None
    disclosure_completed: bool | None = None
    created_at: datetime
    read: bool = False
    bookings: list[dict] = Field(default_factory=list)


def new_call(subscriber, reason, provider, scenario, greeting):
    transcript = [Turn(role="assistant", text=f"{greeting} {CONSENT}".strip())]
    return {
        "id": uuid4().hex, "subscriber": subscriber, "reason": reason,
        "provider": provider, "scenario": scenario, "stage": "consent",
        "started": monotonic(), "created": now(), "turns": transcript,
        "fields": {}, "latencies": [], "errors": 0, "audio": None, "revision": 0,
        "issue": "", "pending": "name", "attempts": 0, "answered": set(), "consent": False,
        "previous_provider": None, "transitions": [], "audio_provider": None, "simulated": False,
    }


def say(call, text, role="assistant"):
    call["turns"].append(Turn(role=role, text=text))


def offline_answer(call, field, value):
    from providers.base import TurnResult
    from providers.offline_provider import accept_turn

    if isinstance(value, str):
        value = value.strip()
        if not value:
            call["issue"] = "I didn’t catch a response. Please try again or end the call."
            return
    else:
        value = {True: "Yes", False: "No", None: "Unspecified"}[value]
    call["issue"] = ""
    accept_turn(call, TurnResult(value))


def scenario_value(call):
    if not call["scenario"]:
        return None
    example = SCENARIOS[EXAMPLES[call["scenario"]][0]]
    return {
        "name": example["name"], "reason": example["reason"], "urgent": example["urgent"],
        "wants_callback": bool(example["callback"]), "callback": example["callback"],
    }.get(call["stage"])


def log_call(call, outcome):
    return CallLog(id=call["id"], subscriber_id=call["subscriber"],
                   forwarding_reason=call["reason"], duration_s=round(monotonic() - call["started"], 2),
                   outcome=outcome, provider=call["provider"], response_latency=call["latencies"],
                   provider_errors=call["errors"], provider_transitions=call["transitions"], created_at=call["created"])


def confirm_message(call, draft, notifications, log):
    scenario = call["scenario"]
    number = SCENARIOS[EXAMPLES[scenario][0]]["number"] if scenario else None
    say(call, readback_text(draft))
    say(call, "I confirm those details.", "caller")
    return Message(
        **draft.model_dump(), id=call["id"], subscriber_id=call["subscriber"], caller_number=number,
        forwarding_reason=call["reason"], transcript=call["turns"], duration_s=log.duration_s,
        confirmed=True, provider=call["provider"], response_latency=call["latencies"],
        provider_transitions=call["transitions"],
        notification_status="Preview ready" if notifications else "Disabled", created_at=call["created"],
    )


def readback_text(draft):
    name = draft.name or "Withheld or unknown"
    urgency = {True: "Urgent", False: "Normal", None: "Unspecified"}[draft.urgent]
    callback = {True: "Requested", False: "Not requested", None: "Unspecified"}[draft.callback_requested]
    if draft.callback_preference:
        callback += f", {draft.callback_preference}"
    intent = f" Intent: {draft.intent}." if draft.intent else ""
    return f"Caller: {name}. Message: {draft.summary}{intent} Urgency: {urgency}. Callback: {callback}. Is that correct?"
