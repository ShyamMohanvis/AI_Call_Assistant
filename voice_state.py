"""Provider-independent consent, readback and persistence for one voice call."""
from dataclasses import dataclass, field
from datetime import datetime
import re
from time import monotonic

from showcase_evidence import Evidence
from journey import CallLog, Draft, Latency, Message, ProviderTransition, SUBSCRIBERS, Turn, now
from voice_language import passes_language_guard

CONSENT_PROMPT = (
    "Hi. The person you called is unavailable. I'm their automated Personal Call Assistant. "
    "With your permission, I'll transcribe your message for them. May I take a message?"
)
CLOSING = "Thank you for calling. Have a wonderful day. Goodbye!"
ANYTHING_ELSE = "Is there anything else I can help you with?"
GO_AHEAD_ADDITIONAL = "Of course, go ahead."
RECOVERY = "Sorry about that. Please go ahead."
TECHNICAL = re.compile(r"\b(?:gemini|groq|google ai|gpt|llm|api|models?|providers?|tokens?|failover|system prompt)\b", re.I)


def greeting_for(subscriber):
    first = SUBSCRIBERS[subscriber].split()[0]
    pronoun = "his" if subscriber == "pilot-002" else "her"
    return (
        f"Hi, {first} is unavailable right now. I'm {pronoun} automated call assistant. "
        f"I'll transcribe your message for {('him' if pronoun == 'his' else 'her')}. How can I help?"
    )

WORD_NUMBERS = ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine",
                "ten", "eleven", "twelve")
FILLERS = re.compile(r"^(?:(?:um|uh|ah|er|hmm|well|so|like|okay|ok)\s+)+")
ACCEPT = re.compile(
    r"^(?:yes|yeah|ya|yep|yup|sure|okay|ok|alright|all right|all good|good to go|spot on|absolutely|of course|"
    r"i (?:agree|consent|confirm)|please do|go ahead|that is correct|that is right|that's fine|that's correct|"
    r"that's right|that sounds good|sounds good|sounds right|sounds great|looks good|correct|right|exactly|"
    r"you may|you can|you have it right|perfect|great|definitely|send it|please send|all set|yaya)\b"
)
NEGATIVE = re.compile(r"\b(?:no|not|never|wrong|actually|except|change|instead|correction|make it|"
                      r"don'?t|do not|shouldn'?t|wait|but)\b")
STOP = re.compile(
    r"^(?:please )?(?:stop|hang up|end the call|never ?mind|forget it|"
    r"(?:no worries|it's okay|that's okay|no thanks|no thank you)?\s*(?:i(?:'ll| will) )?(?:try|call|ring)(?: (?:again|back|her|him))? later|"
    r"i withdraw (?:my )?consent|i (?:don'?t|do not) consent|"
    r"i (?:won'?t|will not|don'?t|do not) (?:want to )?(?:leave a message|be recorded|be transcribed))(?:\b|$)"
)
CONFIRMATION = re.compile(
    r"(?:(?:yes|yeah|ya|yep|yup|sure|okay|ok|alright|all right|all good|good to go|spot on|correct|right|exactly|"
    r"absolutely|of course|please do|go ahead|i confirm|i agree|i consent|that is correct|that's correct|"
    r"that's right|that is right|that's fine|you can|you may|that sounds good|sounds right|sounds good|"
    r"sounds great|looks good|you have it right|that's it|that's all|thank you|thanks|to me|please|it is|"
    r"perfect|great|good|definitely|send it|please send|all set|yaya|fine|bye|goodbye|cheers) ?){1,10}"
)
READBACK_QUESTION = "Is that right?"
MAX_TURNS = 96
LIFECYCLE_STATES = (
    "CONNECTING",
    "GREETING",
    "LISTENING",
    "UNDERSTANDING",
    "CONFIRMING_MESSAGE",
    "MESSAGE_CONFIRMED",
    "ASK_ANYTHING_ELSE",
    "AWAITING_ADDITIONAL_REQUEST",
    "FINALIZE_MESSAGE",
    "CLOSING",
    "ENDED",
)
GOODBYE_COMPLETION = re.compile(
    r"^(?:(?:yes|yeah|yep|okay|ok|alright|no|nope|nah)\s+)?(?:"
    r"that(?:'s| is)\s+(?:all|everything|it)(?:\s+i\s+wanted\s+to\s+say)?|"
    r"nothing\s+else|"
    r"(?:thank\s+you|thanks)\s+(?:good\s?bye|bye)|"
    r"(?:okay|ok|alright)\s+(?:good\s?bye|bye)|"
    r"good\s?bye|bye"
    r")(?:\s+(?:thank\s+you|thanks|good\s?bye|bye))*$"
)
NO_ADDITIONAL = re.compile(
    r"^(?:(?:no|nope|nah)(?:\s+(?:thank\s+you|thanks|more|else|nothing(?:\s+else)?|i(?:'m|\s+am)\s+(?:good|okay|ok|all\s+set|fine|done|finished)|"
    r"that(?:'s|\s+is)\s+(?:all|it|everything)(?:\s+i\s+wanted\s+to\s+say)?|good|all\s+good))?|"
    r"(?:(?:oh|well|actually)\s+)?(?:thank\s+you|thanks)\s+(?:that(?:'s|\s+is)\s+(?:all|everything|it)|no|nope|i(?:'m|\s+am)\s+good|nothing\s+else|good\s?bye|bye)|"
    r"(?:i(?:'m|\s+am)\s+(?:good|all\s+set|done|finished)|all\s+(?:good|set|done)|none|nothing|nothing\s+else|"
    r"that(?:'s|\s+is)\s+(?:all|everything|it)(?:\s+i\s+wanted\s+to\s+say)?|good\s?bye|bye(?:\s+bye)?))"
    r"(?:\s+(?:thank\s+you|thanks|good\s?bye|bye(?:\s+bye)?))*$"
)
YES_ONLY_ADDITIONAL = re.compile(
    r"^(?:yes|yeah|ya|yaya|yep|yup|sure|okay|ok|please|uh\s+huh|"
    r"(?:yes|yeah|actually)\s+(?:please|yes|one\s+more(?:\s+thing)?)|"
    r"(?:there(?:'s|\s+is)\s+)?one\s+more\s+thing)$"
)
TRAILING_READBACK_CONFIRM = re.compile(
    r"^(?:that(?:'s|\s+is)\s+(?:right|correct|fine|good|spot\s+on)|"
    r"(?:yes|yeah|ya|yaya)\s+that(?:'s|\s+is)\s+(?:right|correct|fine)|"
    r"correct|right|exactly|sounds\s+(?:good|right|great)|looks\s+good|you\s+have\s+it\s+right)$"
)


def normalized(text):
    text = text.casefold().replace("’", "'")
    for i, word in enumerate(WORD_NUMBERS):
        text = re.sub(rf"\b{word}\b", str(i), text)
    words = " ".join(re.findall(r"[\w']+", text))
    words = re.sub(r"\b([ap]) m\b", r"\1m", words)
    return re.sub(r"(\d)(am|pm)\b", r"\1 \2", words)


def spoken_match(expected, heard):
    """Live transcripts occasionally concatenate adjacent words across audio chunks."""
    def compact(text):
        text = re.sub(r"(?<=\d):00(?!\d)", "", text)
        return re.sub(r"[^\w]", "", normalized(text))
    return compact(expected) in compact(heard)


_STOPWORDS = frozenset({"the", "and", "for", "that", "this", "with", "from", "please", "ask", "tell", "her", "him"})


def readback_matches(expected, draft, heard):
    if expected and spoken_match(expected, heard):
        return True
    heard_norm = normalized(heard)
    is_question = "?" in heard or normalized(READBACK_QUESTION) in heard_norm
    if draft is None or (not expected and not is_question):
        return False
    # Allow concise LLM paraphrasing of the readback when the key facts (or question when read_back=True) are present.
    heard_words = set(re.findall(r"[a-z0-9]+", heard_norm))
    tokens = [w for w in re.findall(r"[a-z0-9]+", normalized(draft.summary)) if (len(w) > 2 or w.isdigit()) and w not in _STOPWORDS]
    if not tokens:
        return is_question
    hits = sum(1 for tok in tokens if tok in heard_words)
    return hits >= max(1, (len(tokens) + 1) // 2)


def _strip_fillers(text):
    stripped = FILLERS.sub("", text).strip()
    return stripped or text


def affirmed(text):
    return bool(ACCEPT.match(_strip_fillers(text))) and not NEGATIVE.search(text)


def confirms_readback(words):
    cleaned = _strip_fillers(words)
    if NEGATIVE.search(words):
        return False
    if re.fullmatch(r"(?:thank you|thanks|please|to me|it is)(?: thank you| thanks| please| to me| it is)*", cleaned):
        return False
    return bool(CONFIRMATION.fullmatch(cleaned))


CALLBACK_WORDS = re.compile(
    r"\b(?:call me(?: back| when)?|call (?:him|her|them|us) back|callback|call back|"
    r"return (?:my|our|the) call|phone me|ring me(?: back)?|ring back|"
    r"give me a (?:shout|call|ring)|get back to me|drop me a call|buzz me(?: back)?|"
    r"(?:ask|have|tell) (?:her|him) to (?:call|ring|phone) me)\b"
)
NO_CALLBACK = re.compile(r"\b(?:no callback|no call back|no need to (?:call|ring)|no longer need (?:a )?callback|"
                         r"(?:don't|do not) (?:need|want)(?: a| any)? (?:a )?(?:callback|call back)|"
                         r"(?:don't|do not) (?:call|ring) me)\b")


def ground_callback(draft, turns):
    """Keep a callback only when the caller explicitly asked for one."""
    choice = None
    for turn in reversed(turns):
        if turn.role != "caller":
            continue
        words = normalized(turn.text)
        if NO_CALLBACK.search(words):
            choice = False
            break
        if CALLBACK_WORDS.search(words):
            choice = True
            break
    return draft.model_copy(update={
        "callback_requested": choice,
        "callback_preference": draft.callback_preference if choice is True and draft.callback_requested is True else None,
    })


def spoken_readback(draft):
    summary = draft.summary.rstrip(".?!")
    callback_only = bool(re.fullmatch(
        r"(?:the caller |caller )?(?:requested|requests|wants|would like|would appreciate|left a request for) "
        r"(?:a )?call ?back(?:\s+(?:at|by|after|around|before|later|when|tomorrow|today|tonight|"
        r"half|past|quarter|to|in|the|morning|afternoon|evening|am|pm|next|"
        r"monday|tuesday|wednesday|thursday|friday|saturday|sunday|available|you|can|\d{1,2}))*",
        normalized(summary),
    ))
    if draft.callback_requested is True:
        when = f" {draft.callback_preference.rstrip('.?!')}" if draft.callback_preference else ""
        callback = f"You'd like a callback{when}."
    else:
        callback = None
    if callback_only and callback:
        parts = ["Just to confirm, " + callback[0].lower() + callback[1:]]
    else:
        parts = [f"Just to confirm, {summary}."]
        if callback:
            parts.append(callback)
    if draft.name:
        parts.insert(0, f"From {draft.name.rstrip('.?!')}.")
    if draft.urgent is True:
        parts.append("It is urgent.")
    parts.append(READBACK_QUESTION)
    return " ".join(parts)


@dataclass
class VoiceCall:
    id: str
    subscriber: str
    reason: str
    notifications: bool
    provider: str = "Gemini Live"
    started: float = field(default_factory=monotonic)
    created: datetime = field(default_factory=now)
    turns: list[Turn] = field(default_factory=list)
    latencies: list[Latency] = field(default_factory=list)
    transitions: list[ProviderTransition] = field(default_factory=list)
    require_consent: bool = True
    custom_greeting: str = ""
    disclosed: bool = False
    consent_prompted: bool = False
    consent: bool = False
    draft: Draft | None = None
    confirmed_draft: Draft | None = None
    pending_readback: str | None = None
    armed: bool = False
    readback_completed: bool = False
    lifecycle: str = "CONNECTING"
    outcome: str = "Abandoned"
    errors: int = 0
    evidence: Evidence = field(default_factory=Evidence)
    pending_action: str | None = field(default=None, init=False, repr=False)
    scheduling_enabled: bool = False
    scheduling_draft: object | None = field(default=None, init=False, repr=False)
    scheduling_readback_spoken: bool = field(default=False, init=False, repr=False)
    booking_outcome_pending_followup: bool = field(default=False, init=False, repr=False)
    bookings: list[dict] = field(default_factory=list, init=False, repr=False)

    @property
    def is_terminal(self):
        return self.lifecycle in ("FINALIZE_MESSAGE", "CLOSING", "ENDED") or self.outcome in ("Declined", "Failed")

    def confirm_current_draft(self):
        """Confirm the current draft snapshot and prepare to ask for additional requests."""
        self.outcome = "Confirmed"
        if self.draft is not None:
            self.confirmed_draft = self.draft.model_copy(deep=True)
        self.armed = False
        self.readback_completed = False
        self.pending_readback = None
        self.lifecycle = "MESSAGE_CONFIRMED"
        self.pending_action = "ask_anything_else"

    @property
    def opening(self):
        if self.require_consent:
            return CONSENT_PROMPT
        if self.custom_greeting and self.custom_greeting.strip():
            return self.custom_greeting.strip()
        return greeting_for(self.subscriber)

    @property
    def collecting(self):
        return self.disclosed and (self.consent or not self.require_consent)

    @property
    def consent_status(self):
        if self.outcome == "Declined":
            return "declined"
        if self.consent:
            return "granted"
        return "pending" if self.require_consent else "not_requested"

    def add(self, role, text):
        self.turns.append(Turn(role=role, text=text.strip()[:4000]))
        return {"index": len(self.turns), "role": role, "text": self.turns[-1].text}

    def caller(self, text):
        from voice_language import clean_speech_text
        self.pending_action = None
        cleaned = clean_speech_text(text or "")
        if not cleaned or re.fullmatch(r"[\[(<].*[\])>]", cleaned):
            return None
        words = normalized(cleaned)
        if not words or self.is_terminal:
            return None
        if not self.disclosed:
            refusal_pre = re.match(r"^(?:no(?:pe)?(?: thank you| thanks)?(?: please)?|i decline\b)", words)
            if STOP.match(words) or refusal_pre:
                self.outcome = "Declined"
                self.lifecycle = "ENDED"
                self.turns.clear()
                self.draft = None
                return None
            return None

        # Contextual routing when asking whether the caller needs anything else
        if self.lifecycle in ("MESSAGE_CONFIRMED", "ASK_ANYTHING_ELSE", "AWAITING_ADDITIONAL_REQUEST"):
            cleaned_words = _strip_fillers(words)
            if TRAILING_READBACK_CONFIRM.fullmatch(cleaned_words) or TRAILING_READBACK_CONFIRM.fullmatch(words):
                return None
            if self.lifecycle in ("MESSAGE_CONFIRMED", "ASK_ANYTHING_ELSE") and confirms_readback(words):
                return None
            if NO_ADDITIONAL.fullmatch(cleaned_words) or NO_ADDITIONAL.fullmatch(words) or GOODBYE_COMPLETION.fullmatch(cleaned_words):
                self.lifecycle = "FINALIZE_MESSAGE"
                self.pending_action = "finalize"
                turn = self.add("caller", text)
                self.evidence.reconcile(self.turns)
                return turn
            if YES_ONLY_ADDITIONAL.fullmatch(cleaned_words) or YES_ONLY_ADDITIONAL.fullmatch(words):
                self.lifecycle = "LISTENING"
                self.pending_action = "go_ahead"
                turn = self.add("caller", text)
                self.evidence.reconcile(self.turns)
                return turn
            # Caller directly supplied another message or correction without saying yes first
            self.lifecycle = "LISTENING"
            turn = self.add("caller", text)
            self.evidence.reconcile(self.turns)
            return turn

        refusal = re.match(r"^(?:no(?:pe)?(?: thank you| thanks)?(?: please)?(?: i (?:won't|will not|don't|do not) (?:want to )?(?:leave a message|be recorded|be transcribed))?$|"
                           r"(?:no worries|it's okay|that's okay|no thanks|no thank you)?\s*(?:i(?:'ll| will) )?(?:try|call|ring)(?: (?:again|back|her|him))? later$|"
                           r"i decline\b|i (?:would rather not|prefer not)\b|"
                           r"(?:please )?(?:don't|do not) (?:record|transcribe|process|keep)\b)", words)
        if (STOP.match(words) or refusal) and self.outcome != "Confirmed" and (not self.collecting or (not self.armed and not self.readback_completed)) and (self.scheduling_draft is None or getattr(self.scheduling_draft, "state", "IDLE") == "IDLE"):
            self.outcome = "Declined"
            self.lifecycle = "ENDED"
            self.turns.clear()
            self.draft = None
            return None
        if self.scheduling_draft is not None and getattr(self.scheduling_draft, "state", "IDLE") == "SCHED_READBACK":
            if bool(NEGATIVE.search(words)) and not bool(GOODBYE_COMPLETION.match(_strip_fillers(words))):
                self.scheduling_readback_spoken = False
        if self.require_consent and not self.consent:
            if not affirmed(words):
                return None
            self.consent = True
        elif self.lifecycle == "CONFIRMING_MESSAGE" or self.armed or (self.readback_completed and self.outcome != "Confirmed"):
            is_goodbye = bool(GOODBYE_COMPLETION.match(_strip_fillers(words)))
            is_correction = bool(NEGATIVE.search(words)) and not is_goodbye
            if is_correction:
                self.armed = False
                self.readback_completed = False
                self.pending_readback = None
                self.lifecycle = "LISTENING"
            elif confirms_readback(words) or is_goodbye:
                self.confirm_current_draft()
        turn = self.add("caller", text)
        self.evidence.reconcile(self.turns)
        return turn

    def assistant(self, text, interrupted):
        cleaned = (text or "").strip()
        if not cleaned or re.fullmatch(r"[\[(<].*[\])>]", cleaned) or not passes_language_guard(cleaned) or self.outcome in ("Declined", "Failed"):
            return None
        if TECHNICAL.search(text):
            return None
        if not self.disclosed:
            if not interrupted and spoken_match(self.opening, text):
                self.disclosed = True
                self.consent_prompted = self.require_consent
                self.lifecycle = "LISTENING"
            return None
        if not self.collecting:
            return None
        if not interrupted and self.draft is not None and not self.is_terminal:
            if self.lifecycle in ("LISTENING", "UNDERSTANDING", "CONFIRMING_MESSAGE") and readback_matches(self.pending_readback or "", self.draft, text):
                self.armed = True
                self.readback_completed = True
                self.lifecycle = "CONFIRMING_MESSAGE"
        if not interrupted and self.scheduling_draft is not None and getattr(self.scheduling_draft, "state", None) == "SCHED_READBACK":
            low = cleaned.casefold()
            if "?" in cleaned and ("schedule it" in low or "is that right" in low or "approval" in low):
                self.scheduling_readback_spoken = True
        return self.add("assistant", text)

    def remember(self, draft, read_back, evidence_quote=None, *, grounded_callback=False):
        if not self.collecting or self.is_terminal:
            raise ValueError("Message collection is not yet available.")
        if self.draft is not None:
            current = self.draft.model_dump()
            current.update(draft.model_dump(exclude_unset=True))
            if current["callback_requested"] is False:
                current["callback_preference"] = None
            draft = Draft.model_validate(current)
        if grounded_callback:
            draft = ground_callback(draft, self.turns)
        self.draft = draft
        self.evidence.capture(draft, evidence_quote, self.turns)
        readback = spoken_readback(draft) if read_back else None
        if readback != self.pending_readback:
            self.armed = False
            self.readback_completed = False
        self.pending_readback = readback
        return readback

    def switch(self, category, simulated=False):
        self.errors += 1
        self.transitions.append(ProviderTransition(
            previous=self.provider, active="Groq", category=category,
            operation="Real-time voice", simulated=simulated, timestamp=now(),
        ))
        self.provider = "Groq"

    def log(self):
        return CallLog(
            id=self.id, subscriber_id=self.subscriber, forwarding_reason=self.reason,
            duration_s=round(monotonic() - self.started, 2), outcome=self.outcome,
            provider=self.provider, response_latency=self.latencies, provider_errors=self.errors,
            provider_transitions=self.transitions, created_at=self.created,
            consent_status=self.consent_status, disclosure_completed=self.disclosed,
        )

    def message(self, log):
        final_draft = self.confirmed_draft or self.draft
        if not final_draft and self.bookings and self.outcome == "Confirmed":
            first_b = self.bookings[-1]
            final_draft = Draft(
                intent="Appointment",
                summary=f"{first_b.get('summary', 'Appointment')} ({first_b.get('status', 'PENDING')})",
            )
        if not self.collecting or self.outcome != "Confirmed" or not final_draft:
            return None
        return Message(
            **final_draft.model_dump(), id=self.id, subscriber_id=self.subscriber,
            forwarding_reason=self.reason, transcript=self.turns,
            duration_s=log.duration_s, confirmed=True, provider=log.provider,
            response_latency=log.response_latency, provider_transitions=log.provider_transitions,
            notification_status="Preview ready" if self.notifications else "Disabled",
            created_at=self.created, consent_status=self.consent_status, disclosure_completed=self.disclosed,
            bookings=list(self.bookings),
        )
