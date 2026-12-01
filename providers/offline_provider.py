"""Deterministic collection and continuity shared by all providers."""
import re

from journey import Draft, PROMPTS, say
from voice_language import REPEAT_IN_ENGLISH, passes_language_guard
from .base import OFFLINE, Provider, TurnResult

ORDER = tuple(PROMPTS)
REVIEW = "Thank you. Let’s review your message."
YES = re.compile(r"^(?:yes|yeah|yep|sure|correct|please do)\b", re.I)
NO = re.compile(r"^(?:no|nope|nah|not needed|don't|do not)\b", re.I)
NAME = re.compile(r"(?:my name is|this is|i am|i['’]m)\s+([^.,;!?]{1,120})", re.I)
TIME = re.compile(r"\b(?:before|after|at|around|by)\s+(?:\d{1,2}(?::\d{2})?\s*(?:a\.?m\.?|p\.?m\.?)?)(?:\s+(?:today|tomorrow))?", re.I)
CALLBACK = re.compile(r"\b(?:call me back|callback|call back|return (?:my|the) call)\b", re.I)


def _choice(text):
    clean = text.strip().casefold()
    if clean in {"unspecified", "not specified", "unknown", "skip", "i don't know", "not sure"}:
        return True, None
    if NO.search(clean):
        return True, False
    if YES.search(clean):
        return True, True
    return False, None


def plan(call, text):
    """Compute a new answer snapshot without modifying the call or its transcript."""
    fields, answered = dict(call["fields"]), set(call["answered"])
    pending = call["pending"]
    text = text.strip()
    accepted = bool(text)
    if pending == "name" and text:
        named = NAME.search(text)
        raw = named.group(1).strip() if named else text
        if raw.casefold() in {"withheld", "unknown", "prefer not to say", "skip"}:
            fields["name"] = None
        elif len(raw.split()) <= 8 and len(raw) <= 120:
            fields["name"] = raw.rstrip(".!?").strip()
            accepted = bool(fields["name"])
        else:
            accepted = False
    elif pending == "reason" and text:
        fields["summary"] = text[:1500]
    elif pending in {"urgent", "wants_callback"}:
        accepted, choice = _choice(text)
        if accepted:
            fields["urgent" if pending == "urgent" else "callback_requested"] = choice
    elif pending == "callback" and text:
        fields["callback_preference"] = None if text.casefold() in {"unknown", "skip"} else text[:200]

    if accepted:
        answered.add(pending)
    if pending == "reason" and accepted:
        lowered = text.casefold()
        if re.search(r"\b(?:not urgent|no urgency|no rush)\b", lowered):
            fields["urgent"] = False
            answered.add("urgent")
        elif re.search(r"\b(?:urgent|asap|right away)\b", lowered):
            fields["urgent"] = True
            answered.add("urgent")
        if CALLBACK.search(text) and not re.search(r"\b(?:no|not|don't|do not)\b", lowered):
            fields["callback_requested"] = True
            answered.add("wants_callback")
            when = TIME.search(text)
            if when:
                fields["callback_preference"] = when.group().strip()
                answered.add("callback")

    next_pending = next((field for field in ORDER if field not in answered and
                         (field != "callback" or fields.get("callback_requested") is True)), None)
    prompt = PROMPTS[next_pending] if next_pending else REVIEW
    return fields, answered, next_pending, prompt


def accept_turn(call, result):
    """Commit each input once, after routing has finished; discard partial provider audio."""
    text = result.caller
    if not text:
        return
    if not passes_language_guard(text):
        say(call, REPEAT_IN_ENGLISH)
        call.update(audio=None, audio_provider=None)
        return
    fields, answered, pending, prompt = plan(call, text)
    say(call, text, "caller")
    say(call, prompt)
    normalized = lambda value: re.sub(r"[^\w]+", "", value.casefold())
    spoken = normalized(result.reply) if result.reply else ""
    expected = normalized(prompt)
    audio = result.audio if spoken in {expected, "thankyou" + expected, "thanks" + expected,
                                       "okay" + expected, "alright" + expected} else None
    call.update(fields=fields, answered=answered, pending=pending, audio=audio, audio_provider=call["provider"])
    if result.latency:
        call["latencies"].append(result.latency)
    move_stage(call)


def move_stage(call):
    if call["pending"] is None:
        call["draft"] = Draft(**call["fields"])
        call["stage"] = "review"
    else:
        call["stage"] = call["pending"] if call["provider"] == OFFLINE else "conversation"


class OfflineProvider(Provider):
    name = OFFLINE

    def respond(self, call, supplied, voice=None):
        return TurnResult(supplied.text)

    def extract(self, call):
        return Draft(**call["fields"])

    def probe(self):
        return {"Typed conversation": True}
