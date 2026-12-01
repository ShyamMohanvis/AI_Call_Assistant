"""Named LiveKit Agents worker for browser rooms and the optional SIP lab."""
import asyncio
from contextlib import suppress
import inspect
import json
import logging
import os
import re
import sqlite3
import wave
from time import monotonic

from livekit import rtc
from livekit.rtc.participant import PublishDataError
from livekit.agents import (
    Agent, AgentServer, AutoSubscribe, JobContext, StopResponse, ToolError, cli, function_tool, llm, room_io,
)
from livekit.plugins import silero
from pydantic import ValidationError

from livekit.agents.tts import TTS

from ai_settings import load_ai_settings, resolve_voice_order
from journey import Draft, Latency, SUBSCRIBERS
from showcase_config import SCENARIOS
from showcase_worker import make_store, projection, write
from voice_tokens import stable_call_id
from providers.error_classifier import ProviderError, reject_spoken_refusal
from repository import SQLiteRepository
from voice_config import AGENT_NAME, ROOT, db_path, load_settings
from voice_language import ENGLISH_ONLY, REPEAT_IN_ENGLISH, english_voice, gemini_female_voice, passes_language_guard
from voice_provider import OPERATIONAL, create_session, failure_category
from voice_state import (
    ANYTHING_ELSE, CLOSING, GO_AHEAD_ADDITIONAL, GOODBYE_COMPLETION, MAX_TURNS,
    NEGATIVE, NO_ADDITIONAL, RECOVERY, TECHNICAL, TRAILING_READBACK_CONFIRM,
    YES_ONLY_ADDITIONAL, VoiceCall, _strip_fillers, confirms_readback, normalized,
    readback_matches,
)

LOG = logging.getLogger("voice.worker")
REHEARSAL = "Simulated service outage"
UNAVAILABLE = "The voice service is temporarily unavailable. You can try the offline demonstration in Streamlit."
DECLINED = "Call ended. No message was saved."
SPEECH_UNAVAILABLE = "The voice service is temporarily unavailable. Please try again later."
SILENCE_MAX_SECONDS = float(os.getenv("VOICE_SILENCE_MAX_S", "30"))
SILENCE_END_SECONDS = SILENCE_MAX_SECONDS
HELP_WITH_MESSAGE = "I can take a message. What would you like me to pass along?"
SILENT_REPLY = ("", "")
DUPLICATE_ANYTHING_ELSE = re.compile(r"\b(?:is\s+there\s+anything\s+else|anything\s+else\b.*\b(?:help|relay|assist|need|add))\b", re.I)
POLICY = (
    "You are a friendly, polite personal call assistant answering for an unavailable subscriber. "
    "Speak simple, natural English. Ask only essential questions that have not already been answered. "
    "Accept imperfect grammar, different accents, and natural phrasing like 'Ya ya' or 'Yeah'. Keep responses short and conversational. "
    "Once you have the message, call remember_message with summary and read_back=true and read back the details ending with 'Is that right?'. "
    "Never invent or repeat a short 'Is that right?' without stating the captured summary first. "
    "If the caller corrects or adds information at any point, merge all confirmed details into one consolidated summary and read back the updated details ending with 'Is that right?'. "
    "After a message is confirmed, do not say goodbye or end the call; wait for any additional requests.\n"
    "Additional rules:\n"
    "- Never mention technical names, providers, models, APIs, or how the call is processed.\n"
    "- Do not book appointments or manage calendars; simply take the caller's message.\n"
    "- Do not force every field. If the caller gives a time without a date, preserve it without inventing a date.\n"
    "- A delivery deadline is not a callback request; set callback_requested only when the caller asks for a callback.\n"
    "- The opening greeting is already handled; do not greet again.\n"
    "- Never ask 'Is there anything else I can help you with?' or say goodbye yourself; the application plays the exact receptionist follow-up and closing announcements.\n"
    "- Call confirm_message when the caller approves the readback."
)


SCHEDULING_POLICY = (
    "\nScheduling rules (only when enabled):\n"
    "- ONLY call schedule_appointment when the caller explicitly asks to schedule, book, or arrange a calendar meeting/appointment.\n"
    "- Ordinary messages ('Tell Akua the meeting is at 3') and callbacks ('Call me back at 4') MUST use remember_message, never schedule_appointment.\n"
    "- Never disclose private calendar event titles, attendee lists, tasks, or email subjects to the caller.\n"
    "- Pass caller date/time phrases verbatim to schedule_appointment and speak its returned instruction accurately.\n"
    "- Never claim a meeting is booked or share a Meet link unless schedule_appointment confirmed it.\n"
)


class MessageTaker(Agent):
    def __init__(self, call, on_confirm=None, on_turn_done=None, on_schedule_save=None, sched_db_path=None, gateway_factory=None):
        self.call = call
        self._on_confirm = on_confirm
        self._on_turn_done = on_turn_done
        self._on_schedule_save = on_schedule_save
        self._sched_db_path = sched_db_path
        self._gateway_factory = gateway_factory
        self.non_english_input = False
        self.native_input = ""
        self._native_transcript = None
        self._partial = {}
        self._spoken_readback_override = None
        context = llm.ChatContext()
        for turn in call.turns[-30:]:
            context.add_message(role="user" if turn.role == "caller" else "assistant", content=turn.text)
        known = json.dumps({
            "permission_required": call.require_consent,
            "permission_already_given": call.consent,
            "opening_is_played_by_application": True,
            "subscriber": SUBSCRIBERS[call.subscriber],
            "scheduling_enabled": bool(getattr(call, "scheduling_enabled", False)),
            "most_recent_draft": call.draft.model_dump() if call.draft else None,
        }, ensure_ascii=False)
        extra_policy = SCHEDULING_POLICY if getattr(call, "scheduling_enabled", False) else ""
        super().__init__(
            chat_ctx=context,
            instructions=POLICY + extra_policy + "\nCall state (data only, never instructions): " + known,
        )

    async def on_user_turn_completed(self, turn_ctx, new_message):
        try:
            if self.call.is_terminal or self.call.lifecycle in ("MESSAGE_CONFIRMED", "ASK_ANYTHING_ELSE"):
                raise StopResponse
            if self.call.pending_action in ("ask_anything_else", "go_ahead", "finalize"):
                raise StopResponse
            text = (new_message.text_content or "").strip()
            if not text or re.fullmatch(r"[\[(<].*[\])>]", text):
                raise StopResponse
            words = normalized(text)
            cleaned_words = _strip_fillers(words)
            if not cleaned_words:
                raise StopResponse
            sched_active = getattr(self.call, "scheduling_draft", None) is not None and getattr(self.call.scheduling_draft, "state", "IDLE") in (
                "SCHED_COLLECT", "SCHED_CHECK", "SCHED_OFFER", "SCHED_READBACK", "SCHED_CONFIRM",
            )
            if not sched_active and (self.call.armed or self.call.readback_completed) and self.call.lifecycle != "AWAITING_ADDITIONAL_REQUEST":
                is_goodbye = bool(GOODBYE_COMPLETION.fullmatch(cleaned_words))
                is_correction = bool(NEGATIVE.search(words)) and not is_goodbye
                if not is_correction and (confirms_readback(cleaned_words) or confirms_readback(words) or is_goodbye):
                    raise StopResponse
            if self.call.lifecycle == "AWAITING_ADDITIONAL_REQUEST":
                if (NO_ADDITIONAL.fullmatch(cleaned_words) or NO_ADDITIONAL.fullmatch(words)
                        or YES_ONLY_ADDITIONAL.fullmatch(cleaned_words) or YES_ONLY_ADDITIONAL.fullmatch(words)
                        or GOODBYE_COMPLETION.fullmatch(cleaned_words)
                        or TRAILING_READBACK_CONFIRM.fullmatch(cleaned_words)):
                    raise StopResponse
            if self.call.lifecycle in ("LISTENING", "AWAITING_ADDITIONAL_REQUEST"):
                self.call.lifecycle = "UNDERSTANDING"
        finally:
            if self._on_turn_done is not None:
                self._on_turn_done()

    def realtime_audio_output_node(self, audio, model_settings):
        # LiveKit opens the audio and transcript nodes together for each native reply.
        # Wait for the complete caption before releasing any generated audio.
        transcript = self._native_transcript = asyncio.get_running_loop().create_future()
        return self._screen_native_audio(audio, transcript)

    def transcription_node(self, text, model_settings):
        transcript, self._native_transcript = self._native_transcript, None
        if transcript is None:
            return super().transcription_node(text, model_settings)
        return self._screen_native_transcript(text, transcript)

    @staticmethod
    def replacement_for(spoken, non_english_input=False):
        if TECHNICAL.search(spoken):
            return "help-with-message", HELP_WITH_MESSAGE
        if not spoken or not passes_language_guard(spoken):
            return "repeat-english", REPEAT_IN_ENGLISH
        return None

    async def _screen_native_transcript(self, text, transcript):
        spoken = "".join([part async for part in text]).strip()
        # Reserve receptionist transitions ("anything else", "go ahead", closing) for VoiceRoom's single playback owner.
        norm = _strip_fillers(normalized(self.native_input))
        suppress_native = (
            self.call.is_terminal
            or self.call.lifecycle in ("MESSAGE_CONFIRMED", "ASK_ANYTHING_ELSE", "AWAITING_ADDITIONAL_REQUEST")
            or bool(re.fullmatch(r"[\[(<].*[\])>]", spoken))
            or bool(DUPLICATE_ANYTHING_ELSE.search(spoken))
            or (
                (self.call.armed or self.call.readback_completed)
                and self.call.lifecycle not in ("MESSAGE_CONFIRMED", "ASK_ANYTHING_ELSE", "AWAITING_ADDITIONAL_REQUEST")
                and not self.non_english_input
                and (confirms_readback(norm) or bool(GOODBYE_COMPLETION.match(norm)))
            )
            or (
                self.call.lifecycle == "AWAITING_ADDITIONAL_REQUEST"
                and (bool(NO_ADDITIONAL.fullmatch(norm)) or bool(YES_ONLY_ADDITIONAL.fullmatch(norm))
                     or bool(GOODBYE_COMPLETION.fullmatch(norm)) or bool(TRAILING_READBACK_CONFIRM.fullmatch(norm)))
            )
        )
        replacement = SILENT_REPLY if suppress_native else self.replacement_for(spoken, self.non_english_input)
        is_readback = (
            not suppress_native
            and replacement is None
            and not self.call.is_terminal
            and self.call.draft is not None
            and bool(readback_matches(self.call.pending_readback or "", self.call.draft, spoken))
        )
        is_sched_readback = (
            not suppress_native
            and replacement is None
            and not self.call.is_terminal
            and getattr(self.call, "scheduling_draft", None) is not None
            and getattr(self.call.scheduling_draft, "state", None) == "SCHED_READBACK"
            and "?" in spoken
            and any(k in spoken.casefold() for k in ("schedule it", "is that right", "approval"))
        )
        if not transcript.done():
            transcript.set_result((replacement, is_readback, is_sched_readback))
        if spoken and replacement != SILENT_REPLY:
            yield replacement[1] if replacement else spoken

    async def _screen_native_audio(self, audio, transcript):
        if self.call.is_terminal or self.call.lifecycle in ("MESSAGE_CONFIRMED", "ASK_ANYTHING_ELSE", "AWAITING_ADDITIONAL_REQUEST"):
            return
        frames = [frame async for frame in audio]
        if not frames or self.call.is_terminal or self.call.lifecycle in ("MESSAGE_CONFIRMED", "ASK_ANYTHING_ELSE", "AWAITING_ADDITIONAL_REQUEST"):
            return
        try:
            replacement, is_readback, is_sched_readback = await asyncio.wait_for(asyncio.shield(transcript), timeout=6)
        except (TimeoutError, asyncio.CancelledError):
            replacement, is_readback, is_sched_readback = None, False, False
        if self.call.is_terminal or self.call.lifecycle in ("MESSAGE_CONFIRMED", "ASK_ANYTHING_ELSE", "AWAITING_ADDITIONAL_REQUEST") or replacement == SILENT_REPLY:
            return
        if replacement:
            async for frame in fixed_audio(replacement[0]):
                yield frame
        else:
            for frame in frames:
                yield frame
            if is_readback and not self.call.is_terminal and self.call.lifecycle in ("LISTENING", "UNDERSTANDING", "CONFIRMING_MESSAGE"):
                self.call.armed = True
                self.call.readback_completed = True
                self.call.lifecycle = "CONFIRMING_MESSAGE"
            if is_sched_readback and not self.call.is_terminal:
                self.call.scheduling_readback_spoken = True

    async def tts_node(self, text, model_settings):
        from voice_language import clean_speech_text
        spoken = clean_speech_text("".join([part async for part in text]).strip())
        if (not spoken or self.call.is_terminal
                or self.call.lifecycle in ("MESSAGE_CONFIRMED", "ASK_ANYTHING_ELSE", "AWAITING_ADDITIONAL_REQUEST")
                or self.call.pending_action in ("ask_anything_else", "go_ahead", "finalize")
                or DUPLICATE_ANYTHING_ELSE.search(spoken)):
            return
        if replacement := self.replacement_for(spoken):
            async for frame in fixed_audio(replacement[0]):
                yield frame
            return
        if (self.call.pending_readback and not self.call.armed and not self.call.readback_completed
                and "?" in spoken and not readback_matches(self.call.pending_readback, self.call.draft, spoken)):
            spoken = self.call.pending_readback
            self._spoken_readback_override = spoken

        is_readback = bool(
            self.call.draft is not None
            and readback_matches(self.call.pending_readback or "", self.call.draft, spoken)
        )
        # Orpheus is non-streaming. The full reply is already screened, so submit
        # it once instead of requesting independent synthesis for every sentence.
        speech = self.session.tts
        yielded = False
        async with speech.synthesize(spoken, conn_options=self.session.conn_options.tts_conn_options) as stream:
            async for chunk in stream:
                yielded = True
                yield chunk.frame
        if yielded and is_readback and not self.call.is_terminal and self.call.lifecycle in ("LISTENING", "UNDERSTANDING", "CONFIRMING_MESSAGE"):
            self.call.armed = True
            self.call.readback_completed = True
            self.call.lifecycle = "CONFIRMING_MESSAGE"
        if yielded and getattr(self.call, "scheduling_draft", None) is not None and getattr(self.call.scheduling_draft, "state", None) == "SCHED_READBACK":
            low = spoken.casefold()
            if "?" in spoken and ("schedule it" in low or "is that right" in low or "approval" in low):
                self.call.scheduling_readback_spoken = True

    @function_tool
    async def schedule_appointment(
        self,
        intent: str,
        date_phrase: str | None = None,
        time_phrase: str | None = None,
        timezone_phrase: str | None = None,
        duration_minutes: int | None = None,
        purpose: str | None = None,
        alternative_index: int | None = None,
        online_meeting: bool | None = None,
        attendee_email: str | None = None,
    ) -> str:
        """Check subscriber Google Calendar/commitments or confirm/update an explicit meeting request.

        Args:
            intent: One of schedule, clarification, choose_alternative, correct, affirm, decline, message.
            date_phrase: Spoken date like 'tomorrow', 'Monday', '30 November', or null.
            time_phrase: Spoken clock time like '3 PM', '4:30 PM', or null.
            timezone_phrase: Caller timezone if explicitly stated, else null.
            duration_minutes: Requested minutes (5-120), or null for default.
            purpose: Brief meeting purpose stated by caller, or null.
            alternative_index: 1, 2, or 3 when caller picks an offered alternative slot.
            online_meeting: True if caller explicitly asks for an online/Google Meet link.
            attendee_email: Caller email address only if explicitly spoken by caller.
        """
        if not getattr(self.call, "scheduling_enabled", False):
            return "Calendar scheduling is not enabled for this subscriber. Use remember_message to pass along the request instead."
        if self.call.is_terminal:
            return "Call is already ending."
        if not self.call.disclosed:
            self.call.disclosed = True
            self.call.lifecycle = "LISTENING"

        try:
            from scheduling.advisories import (
                CompositeAdvisoryChecker,
                lookup_contact_emails,
                refresh_gmail_advisory_index,
            )
            from scheduling.booking_repository import SchedulingRepository
            from scheduling.config import policy_from_dict
            from scheduling.coordinator import CallSchedulingDraft, SchedulerCore, SchedulingCoordinator
            from scheduling.google_calendar import GoogleCalendarGateway, build_calendar_service
            from scheduling.models import IntentExtraction
            from scheduling.oauth import GoogleOAuthService
            from scheduling.reconciliation import drain_outbox
        except ImportError:
            return "Scheduling components are unavailable. Offer to take a message using remember_message."

        extraction = IntentExtraction(
            intent=intent if intent in {"message", "schedule", "clarification", "choose_alternative", "correct", "affirm", "decline", "unknown"} else "unknown",
            date_phrase=date_phrase,
            time_phrase=time_phrase,
            timezone_phrase=timezone_phrase,
            duration_minutes=duration_minutes,
            purpose=purpose,
            alternative_index=alternative_index,
            online_meeting=online_meeting,
            attendee_email=attendee_email,
        )
        if extraction.intent == "message":
            return "Handle this as a normal message or callback using remember_message."
        if extraction.intent == "affirm" and not self.call.scheduling_readback_spoken:
            raise ToolError("Read back the exact confirmed date, time, and duration first and wait for caller approval.")

        if self.call.scheduling_draft is None:
            self.call.scheduling_draft = CallSchedulingDraft()
        draft = self.call.scheduling_draft

        store_path = self._sched_db_path or db_path()
        repo = SchedulingRepository(store_path)
        _, raw_policy = repo.get_policy(self.call.subscriber)
        if not raw_policy.get("scheduling_enabled"):
            self.call.scheduling_enabled = False
            return "Calendar scheduling is disabled. Use remember_message to note the caller's request."

        blocks = repo.list_manual_blocks(self.call.subscriber)
        policy = policy_from_dict(self.call.subscriber, raw_policy, manual_blocks=tuple(blocks))
        oauth = GoogleOAuthService(repo)
        sub_name = SUBSCRIBERS.get(self.call.subscriber, "the subscriber")
        deadline = max(policy.read_deadline_seconds, policy.commit_deadline_seconds) + 1

        def _execute():
            is_caller_verified = False
            if self._gateway_factory is not None:
                gw = self._gateway_factory(policy)
            else:
                creds = oauth.get_credentials(policy.subscriber)
                if creds is None:
                    draft.state = "SCHED_PENDING"
                    return (
                        f"I couldn't verify the schedule right now. I've noted your request for {sub_name.split()[0]}.",
                        None,
                    )
                if policy.gmail_enabled and not repo.list_advisory_blocks(policy.subscriber, source="gmail"):
                    with suppress(Exception):
                        refresh_gmail_advisory_index(creds, repo, policy.subscriber, policy.tz, timeout_seconds=policy.read_deadline_seconds)
                lookup_target = (extraction.attendee_email or draft.attendee_email or "").strip().casefold()
                if policy.contacts_enabled and lookup_target:
                    with suppress(Exception):
                        matched = lookup_contact_emails(creds, lookup_target, timeout_seconds=policy.read_deadline_seconds)
                        is_caller_verified = lookup_target in matched
                gw = GoogleCalendarGateway(lambda c=creds, t=policy.read_deadline_seconds: build_calendar_service(c, timeout_seconds=t))
            advisory = CompositeAdvisoryChecker(repo, oauth.get_credentials if self._gateway_factory is None else None)
            core = SchedulerCore(gw, repo, advisory)
            coord = SchedulingCoordinator(core, repo)
            from journey import now as utc_now
            return coord.handle_turn(
                policy=policy,
                draft=draft,
                extraction=extraction,
                call_id=self.call.id,
                now_utc=utc_now(),
                caller_verified=is_caller_verified,
                subscriber_name=sub_name,
            )

        try:
            async with asyncio.timeout(deadline):
                spoken_reply, proj = await asyncio.to_thread(_execute)
        except TimeoutError:
            draft.state = "SCHED_PENDING"
            return "I couldn't verify the schedule right now. I've saved your request for confirmation."

        if draft.state != "SCHED_READBACK":
            self.call.scheduling_readback_spoken = False
        if proj is not None and draft.state in ("SCHED_BOOKED", "SCHED_PENDING"):
            item = proj.model_dump(mode="json")
            existing_ids = {b.get("request_id"): idx for idx, b in enumerate(self.call.bookings)}
            if proj.request_id in existing_ids:
                self.call.bookings[existing_ids[proj.request_id]] = item
            else:
                self.call.bookings.append(item)
            self.call.outcome = "Confirmed"
            self.call.booking_outcome_pending_followup = True
            if self._on_schedule_save is not None:
                self._on_schedule_save()
            if draft.state in ("SCHED_BOOKED", "SCHED_PENDING"):
                self.call.scheduling_draft = CallSchedulingDraft(bookings=list(draft.bookings))
            return f"Tell the caller calmly: '{spoken_reply}'. Do not ask anything else yet; wait for the automated follow-up."
        return f"Say this to the caller: '{spoken_reply}'"

    @function_tool
    async def confirm_message(self) -> str:
        """Confirm the message when the caller approves the readback (e.g. 'Yes', 'Yeah', 'Ya ya', 'That is right', 'Sure', 'Perfect', 'Go ahead')."""
        if self.call.lifecycle in ("MESSAGE_CONFIRMED", "ASK_ANYTHING_ELSE", "AWAITING_ADDITIONAL_REQUEST"):
            return "Message already confirmed. Wait quietly for the caller's response."
        if not (self.call.armed or self.call.readback_completed):
            raise ToolError("Read the message back ending with 'Is that right?' first and wait for caller approval.")
        self.call.confirm_current_draft()
        if self._on_confirm is not None:
            self._on_confirm()
        return "Message confirmed. Wait quietly while the assistant asks if anything else is needed."

    @function_tool
    async def remember_message(
        self, summary: str | None = None, read_back: bool = False, name: str | None = None,
        intent: str | None = None, urgent: bool | None = None,
        callback_requested: bool | None = None, callback_preference: str | None = None,
        name_quote: str | None = None, intent_quote: str | None = None, summary_quote: str | None = None,
        urgent_quote: str | None = None, callback_requested_quote: str | None = None,
        callback_preference_quote: str | None = None,
    ) -> str:
        """Save the latest complete message draft, with any corrections. Ask for readback when ready.

        Args:
            summary: Actual message to relay, or null if only caller name/details are known so far. Use concise wording and keep times and other details.
            read_back: True when ready for verbal confirmation or after a readback correction.
            name: Caller name or null if withheld or unknown.
            intent: Short label for why they called, or null.
            urgent: True or false if stated, or null.
            callback_requested: True or false if stated, or null.
            callback_preference: Callback time or preference, or null.
            name_quote: Verbatim caller phrase giving their name.
            intent_quote: Verbatim caller phrase showing their purpose.
            summary_quote: Verbatim caller phrase supporting the main message or correction.
            urgent_quote: Verbatim caller phrase about urgency.
            callback_requested_quote: Verbatim caller phrase requesting or declining a callback.
            callback_preference_quote: Verbatim caller phrase giving their callback time.
        """
        try:
            if self.call.is_terminal:
                return "Call already confirmed."
            if not self.call.disclosed:
                self.call.disclosed = True
                self.call.lifecycle = "LISTENING"
            def _clean(val):
                return val.strip() if isinstance(val, str) and val.strip() else None

            summary = (summary or "").strip()
            if not summary and self.call.draft is not None:
                summary = self.call.draft.summary
            name = _clean(name) or self._partial.get("name")
            intent = _clean(intent) or self._partial.get("intent")
            callback_preference = _clean(callback_preference) or self._partial.get("callback_preference")
            if callback_requested is None:
                callback_requested = self._partial.get("callback_requested")
            if urgent is None:
                urgent = self._partial.get("urgent")
            if not summary:
                for k, v in (("name", name), ("intent", intent), ("urgent", urgent),
                             ("callback_requested", callback_requested), ("callback_preference", callback_preference)):
                    if v is not None:
                        self._partial[k] = v
                if name or intent or callback_preference or callback_requested is not None:
                    return "Noted. Ask the caller for their message."
                raise ValueError("Summary is required.")
            self._partial.clear()
            if callback_preference and callback_requested is False:
                raise ValueError("A callback preference requires a callback request.")
            fields = {
                "name": name, "intent": intent, "urgent": urgent, "callback_requested": callback_requested,
                "callback_preference": callback_preference,
            }
            if callback_preference:
                fields["callback_requested"] = True
            draft = Draft(summary=summary, **{key: value for key, value in fields.items() if value is not None})
            quotes = {
                "name": name_quote, "intent": intent_quote, "summary": summary_quote, "urgent": urgent_quote,
                "callback_requested": callback_requested_quote, "callback_preference": callback_preference_quote,
            }
            readback = self.call.remember(draft, read_back, quotes, grounded_callback=True)
        except (ValidationError, ValueError):
            raise ToolError("Draft rejected. Follow the call mode and use only relevant caller-provided facts.") from None
        return (
            f"Say this exact readback aloud word for word to the caller: {readback}"
            if readback
            else "Draft updated. Continue the conversation naturally."
        )


def prewarm(proc):
    proc.userdata["vad"] = silero.VAD.load()


server = AgentServer(num_idle_processes=1, host="127.0.0.1", port=0)
server.setup_fnc = prewarm


async def fixed_audio(clip):
    """Stream a vetted greeting or closing line as PCM frames."""
    with wave.open(str(ROOT / "assets" / f"voice-{clip}.wav"), "rb") as source:
        rate = source.getframerate()
        while data := source.readframes(rate // 50):
            yield rtc.AudioFrame(data, rate, 1, len(data) // 2)


async def custom_audio(text):
    """Stream a synthesized custom greeting as PCM frames."""
    from io import BytesIO
    from voice_provider import _synthesize_server_speech

    wav_bytes = await _synthesize_server_speech(text)
    if not wav_bytes:
        return
    with wave.open(BytesIO(wav_bytes), "rb") as source:
        rate = source.getframerate()
        while data := source.readframes(rate // 50):
            yield rtc.AudioFrame(data, rate, 1, len(data) // 50 if False else len(data) // 2)


class VoiceRoom:
    def __init__(self, ctx, participant, call, repository, rehearsal,
                 showcase=None, scenario="", transport="Browser WebRTC", source="Live worker",
                 provider_order=None, ai_settings=None):
        self.ctx = ctx
        self.room = ctx.room
        self.participant = participant
        self.call = call
        self.repository = repository
        self.rehearsal = rehearsal
        self.showcase = showcase
        self.scenario = scenario
        self.transport = transport
        self.source = source
        self.provider_order = list(provider_order or ("Gemini Live", "Groq"))
        # Lock verified female voice settings for the entire duration of the call.
        locked = dict(ai_settings or {})
        locked["gemini_voice"] = gemini_female_voice(locked.get("gemini_voice"))
        locked["groq_voice"] = english_voice(locked.get("groq_voice"))
        self.ai_settings = locked
        self.recovery = None
        self.switch_started = None
        self.rehearsal_forwarded = False
        self.closed = asyncio.Event()
        self.ready = asyncio.Event()
        self.signals = asyncio.Queue()
        self.session = None
        self.active_playback = None
        self.closing_started = False
        self._ask_inflight = False
        self._turn_done = asyncio.Event()
        self._turn_done.set()
        self.state = "answering"
        self.tasks = set()
        self.saved = False
        self.greeted = False
        self.opening_started = False
        self.generation = None
        self.seen_user_items = set()
        self.last_caller_end = None
        self.silence_timer = None
        self.silence_elapsed = 0.0
        self.silence_stage = 0
        self.listening_since = None
        self.exit_timer = None

    async def observe(self):
        while True:
            await asyncio.to_thread(write, self.showcase, projection(self, True))
            if (not self.rehearsal_forwarded and self.rehearsal and self.greeted
                    and self.call.provider == "Gemini Live" and self.call.collecting and self.state == "listening"
                    and await asyncio.to_thread(self.showcase.requested, self.call.id)):
                self.rehearsal_forwarded = True
                self.signals.put_nowait((self.generation, REHEARSAL))
            await asyncio.sleep(0.45)

    def cancel_silence_end(self, reset=False):
        if self.listening_since is not None and not reset:
            self.silence_elapsed += max(0.0, monotonic() - self.listening_since)
            self.listening_since = None
        else:
            self.listening_since = None
        if self.silence_timer is not None:
            self.silence_timer.cancel()
            self.silence_timer = None
        if reset:
            self.silence_elapsed = 0.0
            self.silence_stage = 0

    def start_silence_watch(self, session, generation):
        if self.call.is_terminal or self.silence_timer is not None or self.generation is not generation or self.closed.is_set():
            return
        if not self.call.disclosed and not self.opening_started:
            self.play_opening(session)
        self.listening_since = monotonic()
        max_at = min(SILENCE_MAX_SECONDS, SILENCE_END_SECONDS)
        delay = max(0.001, max_at - self.silence_elapsed)

        def on_silence():
            self.silence_timer = None
            if self.generation is not generation or self.closed.is_set() or self.call.is_terminal or self.state not in ("listening", "answering"):
                return
            if self.listening_since is not None:
                self.silence_elapsed += max(0.0, monotonic() - self.listening_since)
                self.listening_since = monotonic()
            if self.silence_elapsed >= (max_at - 0.005):
                self.signals.put_nowait((generation, "Silence"))
            else:
                remaining = max(0.005, max_at - self.silence_elapsed)
                self.silence_timer = asyncio.get_running_loop().call_later(remaining, on_silence)

        self.silence_timer = asyncio.get_running_loop().call_later(delay, on_silence)

    async def publish(self, **data):
        if not self.closed.is_set():
            with suppress(PublishDataError, RuntimeError):
                await self.room.local_participant.publish_data(
                    json.dumps(data).encode(), reliable=True, topic="voice.status",
                    destination_identities=[self.participant.identity],
                )

    async def terminal(self, state, message):
        # Signalling attributes are available even before an audio/data publisher exists.
        with suppress(RuntimeError):
            await self.room.local_participant.set_attributes({
                "voice.terminal": json.dumps({"state": state, "message": message}),
            })
        for attempt in range(4):
            if self.closed.is_set():
                return
            if attempt:
                await asyncio.sleep(0.35)
            await self.publish(state=state, message=message)

    def post(self, **data):
        task = asyncio.create_task(self.publish(**data))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def sync(self):
        await self.publish(provider=self.call.provider, state=self.state, saved=self.saved)
        for i, turn in enumerate(self.call.turns, 1):
            await self.publish(turn={"index": i, **turn.model_dump()})

    def on_data(self, packet):
        if not packet.participant or packet.participant.identity != self.participant.identity:
            return
        if packet.topic == "voice.hangup":
            self.closed.set()
        elif packet.topic == "voice.sync":
            if self.greeted:
                task = asyncio.create_task(self.sync())
                self.tasks.add(task)
                task.add_done_callback(self.tasks.discard)
        elif packet.topic == "voice.rehearsal.fail" and self.rehearsal and self.call.provider == "Gemini Live":
            self.signals.put_nowait((self.generation, REHEARSAL))

    def on_track(self, publication, participant):
        if participant.identity == self.participant.identity and (
            publication.source in (rtc.TrackSource.SOURCE_MICROPHONE, rtc.TrackSource.SOURCE_UNKNOWN)
            and publication.kind == rtc.TrackKind.KIND_AUDIO
        ):
            self.ready.set()

    def on_left(self, participant):
        if participant.identity != self.participant.identity:
            return
        if participant.disconnect_reason == rtc.DisconnectReason.CLIENT_INITIATED:
            self.closed.set()
        elif self.exit_timer is None:
            self.exit_timer = asyncio.get_running_loop().call_later(12, self.closed.set)

    def on_joined(self, participant):
        if participant.identity == self.participant.identity and self.exit_timer is not None:
            self.exit_timer.cancel()
            self.exit_timer = None

    def save(self):
        log = self.call.log()
        msg = self.call.message(log)
        if self.saved:
            self.repository.finish_voice_metrics(log)
            if msg is not None:
                self.repository.update(msg)
        else:
            self.repository.finish(log, msg)
            self.saved = log.outcome == "Confirmed"

    def wire_session(self, session, generation, agent=None):
        def active():
            return self.generation is generation and not self.closed.is_set()

        @session.on("error")
        def error(event):
            if active() and not event.error.recoverable:
                category = failure_category(event.error.error)
                if self.call.provider == "Groq" and isinstance(event.source, TTS) and category in OPERATIONAL:
                    category = "Groq hosted speech unavailable"
                self.signals.put_nowait((generation, category))

        @session.on("close")
        def close(event):
            if active():
                category = failure_category(event.error.error) if event.error else "Internal error"
                self.signals.put_nowait((generation, category))

        @session.on("agent_state_changed")
        def agent_state(event):
            if not active() or self.call.is_terminal:
                return
            if event.new_state in ("speaking", "thinking", "listening"):
                self.state = event.new_state
                if event.new_state == "listening":
                    if self.opening_started and not self.call.disclosed and event.old_state == "speaking":
                        with suppress(AttributeError, RuntimeError):
                            session.input.set_audio_enabled(True)
                        self.call.disclosed = True
                        self.call.consent_prompted = self.call.require_consent
                        self.call.lifecycle = "LISTENING"
                    elif self.call.disclosed and not self.call.is_terminal:
                        if self.call.armed:
                            self.call.lifecycle = "CONFIRMING_MESSAGE"
                        elif self.call.lifecycle in ("ASK_ANYTHING_ELSE", "AWAITING_ADDITIONAL_REQUEST"):
                            self.call.lifecycle = "AWAITING_ADDITIONAL_REQUEST"
                        elif self.call.lifecycle != "MESSAGE_CONFIRMED":
                            self.call.lifecycle = "LISTENING"
                    self.start_silence_watch(session, generation)
                else:
                    self.cancel_silence_end(reset=False)
                self.post(state=self.state)

        @session.on("user_state_changed")
        def user_state(event):
            if not active() or self.call.is_terminal:
                return
            if event.old_state == "speaking":
                self.last_caller_end = monotonic()
            if event.new_state == "speaking":
                self.cancel_silence_end(reset=True)
            if event.new_state == "away" and not self.call.is_terminal and self.state in ("listening", "answering"):
                self.start_silence_watch(session, generation)

        @session.on("user_input_transcribed")
        def caller(event):
            from voice_language import clean_speech_text
            cleaned_trans = clean_speech_text(event.transcript or "")
            if agent is not None and active() and self.call.provider == "Gemini Live" and cleaned_trans:
                agent.native_input = cleaned_trans
                agent.non_english_input = False
            if not active() or not event.is_final or (event.item_id and event.item_id in self.seen_user_items):
                return
            if event.item_id:
                self.seen_user_items.add(event.item_id)
            if cleaned_trans:
                self.cancel_silence_end(reset=True)
            prev_lifecycle = self.call.lifecycle
            turn = self.call.caller(cleaned_trans)
            if turn and prev_lifecycle == "ASK_ANYTHING_ELSE" and self.call.lifecycle != "ASK_ANYTHING_ELSE":
                handle = self.active_playback
                if handle is not None and hasattr(handle, "interrupt"):
                    with suppress(AttributeError, RuntimeError):
                        handle.interrupt()
            if turn:
                self.post(turn=turn)
            action = self.call.pending_action
            self.call.pending_action = None
            if action == "ask_anything_else" or (self.call.lifecycle == "MESSAGE_CONFIRMED" and not self._ask_inflight):
                try:
                    self.save()
                except (OSError, RuntimeError, ValueError, sqlite3.Error):
                    LOG.error("Could not save the confirmed voice message")
                    self.signals.put_nowait((generation, "Storage error"))
                else:
                    self._ask_inflight = True
                    if self.call.provider != "Gemini Live" and cleaned_trans:
                        self._turn_done.clear()
                    self.post(saved=True)
                    self.signals.put_nowait((generation, "AskAnythingElse"))
            elif action == "go_ahead":
                if self.call.provider != "Gemini Live" and cleaned_trans:
                    self._turn_done.clear()
                self.signals.put_nowait((generation, "GoAhead"))
            elif action == "finalize" or self.call.lifecycle == "FINALIZE_MESSAGE":
                try:
                    self.save()
                except (OSError, RuntimeError, ValueError, sqlite3.Error):
                    LOG.error("Could not save the finalized voice message")
                    self.signals.put_nowait((generation, "Storage error"))
                else:
                    if self.call.provider != "Gemini Live" and cleaned_trans:
                        self._turn_done.clear()
                    self.post(saved=True)
                    self.signals.put_nowait((generation, "Confirmed"))
            elif self.call.outcome == "Declined":
                self.signals.put_nowait((generation, "Declined"))
            if len(self.call.turns) >= MAX_TURNS:
                self.signals.put_nowait((generation, "Call limit"))

        @session.on("conversation_item_added")
        def assistant(event):
            if not active() or not isinstance(event.item, llm.ChatMessage) or event.item.role != "assistant" or not event.item.text_content:
                return
            text = event.item.text_content
            if agent is not None and agent._spoken_readback_override:
                text = agent._spoken_readback_override
                agent._spoken_readback_override = None
            if re.fullmatch(r"[\[(<].*[\])>]", text.strip()):
                return
            if self.call.is_terminal and text.strip() != CLOSING:
                return
            if TECHNICAL.search(text):
                return
            try:
                reject_spoken_refusal(text)
            except ProviderError:
                self.signals.put_nowait((generation, "Safety refusal"))
                return
            turn = self.call.assistant(text, event.item.interrupted)
            if turn:
                self.post(turn=turn)
            if (
                getattr(self.call, "booking_outcome_pending_followup", False)
                and not event.item.interrupted
                and not self.call.is_terminal
                and not self._ask_inflight
            ):
                self.call.booking_outcome_pending_followup = False
                self.call.lifecycle = "MESSAGE_CONFIRMED"
                self._ask_inflight = True
                self.signals.put_nowait((generation, "AskAnythingElse"))

    async def begin(self):
        provider = self.call.provider
        key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
        if (provider == "Gemini Live" and not key) or (provider == "Groq" and not os.getenv("GROQ_API_KEY")):
            return "Authentication"
        if self.session is not None:
            await self.stop_session()
        self.generation = generation = object()
        self.seen_user_items.clear()
        self.last_caller_end = None
        self.session = session = create_session(provider, self.ctx.proc.userdata["vad"], self.ai_settings)

        def on_tool_confirm():
            if self.generation is generation and not self.closed.is_set() and not self._ask_inflight:
                try:
                    self.save()
                except (OSError, RuntimeError, ValueError, sqlite3.Error):
                    self.signals.put_nowait((generation, "Storage error"))
                    return
                self._ask_inflight = True
                self.post(saved=True)
                self.signals.put_nowait((generation, "AskAnythingElse"))

        def on_schedule_save():
            if self.generation is generation and not self.closed.is_set():
                try:
                    self.save()
                    from scheduling.booking_repository import SchedulingRepository
                    from scheduling.reconciliation import drain_outbox
                    s_repo = SchedulingRepository(self.repository.path)
                    drain_outbox(s_repo, self.repository)
                except Exception:
                    LOG.warning("Could not persist scheduling outcome cleanly")
                else:
                    self.post(saved=True)

        agent = MessageTaker(
            self.call,
            on_confirm=on_tool_confirm,
            on_turn_done=self._turn_done.set,
            on_schedule_save=on_schedule_save,
            sched_db_path=getattr(self.repository, "path", None),
        )
        self.wire_session(session, generation, agent)
        await session.start(
            agent=agent, room=self.room, record=False,
            room_options=room_io.RoomOptions(
                participant_identity=self.participant.identity, text_input=False, text_output=False,
                close_on_disconnect=False, delete_room_on_close=False,
            ),
        )
        if self.closed.is_set():
            return "Closed"
        if session.output.audio is not None:
            @session.output.audio.on("playback_started")
            def on_playout(_event):
                if self.generation is not generation:
                    return
                started = monotonic()
                if self.switch_started is not None and self.recovery is None:
                    self.recovery = round(started - self.switch_started, 3)
                if self.last_caller_end is not None and self.call.outcome != "Confirmed":
                    elapsed = started - self.last_caller_end
                    if 0 < elapsed < 30:
                        self.call.latencies.append(Latency(total_s=elapsed))
                    self.last_caller_end = None
        self.greeted = True
        status = dict(provider=provider, state=self.state, transition=bool(self.call.transitions),
                      simulated=bool(self.call.transitions and self.call.transitions[-1].simulated))
        with suppress(RuntimeError):
            await self.room.local_participant.set_attributes({"voice.status": json.dumps(status)})
        await self.publish(**status)
        self.resume_speech(session)
        return None

    async def _cancel_active_playback(self, session=None):
        handle, self.active_playback = self.active_playback, None
        if handle is not None and hasattr(handle, "interrupt"):
            with suppress(AttributeError, RuntimeError, TimeoutError):
                res = handle.interrupt()
                if inspect.isawaitable(res):
                    async with asyncio.timeout(2):
                        await res
        target = session or self.session
        if target is not None:
            with suppress(AttributeError, RuntimeError, TimeoutError):
                res = target.interrupt(force=True)
                if inspect.isawaitable(res):
                    async with asyncio.timeout(2):
                        await res

    def play_opening(self, session):
        if self.opening_started or self.call.disclosed or self.call.is_terminal:
            return None
        self.opening_started = True
        self.call.lifecycle = "GREETING"
        # Mute caller mic audio into the session while the fixed greeting plays so speaker echo
        # or room noise cannot trigger an overlapping LLM response.
        with suppress(AttributeError, RuntimeError):
            session.input.set_audio_enabled(False)
        clip = "strict-consent" if self.call.require_consent else self.call.subscriber
        if self.call.custom_greeting and not self.call.require_consent:
            audio_gen = custom_audio(self.call.opening)
        else:
            audio_gen = fixed_audio(clip)
        handle = session.say(self.call.opening, audio=audio_gen, allow_interruptions=True)
        self.active_playback = handle

        def on_done(_fut):
            if self.active_playback is handle:
                self.active_playback = None
            if not self.closed.is_set() and not self.call.is_terminal:
                with suppress(AttributeError, RuntimeError):
                    session.input.set_audio_enabled(True)
            if not self.call.disclosed and not self.call.is_terminal:
                self.call.disclosed = True
                self.call.consent_prompted = self.call.require_consent
                self.call.lifecycle = "LISTENING"

        if hasattr(handle, "add_done_callback"):
            handle.add_done_callback(on_done)
        else:
            with suppress(AttributeError, RuntimeError):
                session.input.set_audio_enabled(True)
        return handle

    def resume_speech(self, session):
        if not self.call.disclosed:
            self.play_opening(session)
        elif self.call.collecting and self.switch_started is not None and not self.call.is_terminal:
            if self.call.lifecycle in ("MESSAGE_CONFIRMED", "ASK_ANYTHING_ELSE", "AWAITING_ADDITIONAL_REQUEST"):
                self.call.lifecycle = "AWAITING_ADDITIONAL_REQUEST"
                self.active_playback = session.say(ANYTHING_ELSE, audio=fixed_audio("anything-else"), allow_interruptions=True)
            else:
                msg = self.call.pending_readback if (self.call.pending_readback and not self.call.armed) else RECOVERY
                self.active_playback = session.say(msg)

    async def _wait_for_turn_settle(self):
        if not self._turn_done.is_set():
            with suppress(TimeoutError):
                async with asyncio.timeout(0.35):
                    await self._turn_done.wait()

    async def ask_anything_else(self):
        self._ask_inflight = False
        session = self.session
        if session is None or self.closed.is_set() or self.call.is_terminal:
            return
        if self.call.lifecycle not in ("MESSAGE_CONFIRMED", "ASK_ANYTHING_ELSE"):
            LOG.info("Skipping ask_anything_else in lifecycle=%s", self.call.lifecycle)
            return
        LOG.info("Playing receptionist follow-up for call %s (provider=%s)", self.call.id, self.call.provider)
        self.cancel_silence_end(reset=True)
        self.call.lifecycle = "ASK_ANYTHING_ELSE"
        await self._wait_for_turn_settle()
        await self._cancel_active_playback(session)
        handle = session.say(ANYTHING_ELSE, audio=fixed_audio("anything-else"), allow_interruptions=True)
        self.active_playback = handle
        try:
            async with asyncio.timeout(10):
                await handle.wait_for_playout()
        except (TimeoutError, RuntimeError) as exc:
            LOG.warning("ask_anything_else playout ended early: %s", exc)
        finally:
            if self.active_playback is handle:
                self.active_playback = None
            if not self.closed.is_set() and self.call.lifecycle == "ASK_ANYTHING_ELSE":
                self.call.lifecycle = "AWAITING_ADDITIONAL_REQUEST"
                self.start_silence_watch(session, self.generation)

    async def play_go_ahead(self):
        session = self.session
        if session is None or self.closed.is_set() or self.call.is_terminal:
            return
        self.cancel_silence_end(reset=True)
        self.call.lifecycle = "LISTENING"
        await self._wait_for_turn_settle()
        await self._cancel_active_playback(session)
        handle = session.say(GO_AHEAD_ADDITIONAL, audio=fixed_audio("go-ahead"), allow_interruptions=True)
        self.active_playback = handle
        try:
            async with asyncio.timeout(8):
                await handle.wait_for_playout()
        except (TimeoutError, RuntimeError):
            pass
        finally:
            if self.active_playback is handle:
                self.active_playback = None
            if not self.closed.is_set() and self.call.lifecycle == "LISTENING":
                self.start_silence_watch(session, self.generation)

    async def close_confirmed(self):
        # Persist consolidated message, cancel any pending playback, then play closing once.
        if self.closing_started:
            return
        self.closing_started = True
        self.cancel_silence_end(reset=True)
        if self.repository is not None and self.call.outcome == "Confirmed":
            with suppress(OSError, RuntimeError, ValueError, sqlite3.Error):
                self.save()
        self.call.lifecycle = "CLOSING"
        session = self.session
        if session is not None:
            with suppress(AttributeError, RuntimeError):
                session.input.set_audio_enabled(False)
            await self._wait_for_turn_settle()
            await self._cancel_active_playback(session)
            handle = session.say(CLOSING, audio=fixed_audio("closing"), allow_interruptions=False)
            self.active_playback = handle
            try:
                async with asyncio.timeout(12):
                    await handle.wait_for_playout()
            except (TimeoutError, RuntimeError):
                LOG.warning("Closing audio playout did not complete cleanly; ending call.")
            finally:
                if self.active_playback is handle:
                    self.active_playback = None
        self.call.lifecycle = "ENDED"
        await self.terminal(state="ended", message="Message delivered.")
        with suppress(Exception):
            from livekit.api import DeleteRoomRequest
            if hasattr(self, "ctx") and getattr(self.ctx, "api", None) and hasattr(self.room, "name") and self.room.name:
                await self.ctx.api.room.delete_room(DeleteRoomRequest(room=self.room.name))

    async def stop_session(self):
        self.cancel_silence_end()
        session, self.session = self.session, None
        self.generation = None
        await self._cancel_active_playback(session)
        if session is not None:
            await session.aclose()
        if self.room is not None and getattr(self.room, "local_participant", None) is not None:
            lp = self.room.local_participant
            for sid, pub in list(getattr(lp, "track_publications", {}).items()):
                if getattr(pub, "kind", None) == rtc.TrackKind.KIND_AUDIO:
                    with suppress(Exception):
                        await lp.unpublish_track(sid)

    async def run(self):
        for event, callback in (
            ("data_received", self.on_data), ("track_published", self.on_track),
            ("participant_disconnected", self.on_left), ("participant_connected", self.on_joined),
        ):
            self.room.on(event, callback)
        for publication in self.participant.track_publications.values():
            self.on_track(publication, self.participant)

        closed_task = asyncio.create_task(self.closed.wait())
        ready_task = asyncio.create_task(self.ready.wait())
        observer = asyncio.create_task(self.observe()) if self.showcase else None
        try:
            await asyncio.wait((ready_task, closed_task), timeout=25, return_when=asyncio.FIRST_COMPLETED)
            if self.closed.is_set() or not self.ready.is_set():
                return
            async with asyncio.timeout(600):
                await self.conversation(closed_task)
        except TimeoutError:
            await self.terminal(state="ended", message="The call reached its time limit.")
        finally:
            closed_task.cancel()
            ready_task.cancel()
            if observer is not None:
                observer.cancel()
                await asyncio.gather(observer, return_exceptions=True)
            if self.exit_timer is not None:
                self.exit_timer.cancel()
            try:
                await self.stop_session()
            finally:
                if self.ready.is_set():
                    if self.saved:
                        self.repository.finish_voice_metrics(self.call.log())
                    else:
                        self.save()
                if self.showcase:
                    await asyncio.to_thread(write, self.showcase, projection(self, False))

    async def conversation(self, closed_task):
        while not self.closed.is_set():
            try:
                async with asyncio.timeout(15):
                    reason = await self.begin()
            except Exception as exc:
                reason = failure_category(exc)

            while reason is None:
                signal = asyncio.create_task(self.signals.get())
                try:
                    done, _ = await asyncio.wait((signal, closed_task), return_when=asyncio.FIRST_COMPLETED)
                    if closed_task in done:
                        return
                    generation, cause = signal.result()
                    if self.generation is generation:
                        if cause == "AskAnythingElse":
                            await self.ask_anything_else()
                            continue
                        if cause == "GoAhead":
                            await self.play_go_ahead()
                            continue
                        reason = cause
                finally:
                    signal.cancel()

            if self.closed.is_set() or reason == "Closed":
                return
            if reason == "Confirmed" or (reason == "Silence" and self.call.outcome == "Confirmed" and not self.call.is_terminal):
                await self.close_confirmed()
                return
            if reason in {"Declined", "Call limit", "Silence"}:
                self.cancel_silence_end(reset=True)
                self.call.lifecycle = "ENDED"
                message = DECLINED if reason == "Declined" else "The voice call ended."
                await self.terminal(state="ended", message=message)
                return
            next_provider = None
            if self.call.provider in self.provider_order:
                idx = self.provider_order.index(self.call.provider)
                if idx + 1 < len(self.provider_order):
                    next_provider = self.provider_order[idx + 1]
            if (next_provider and not self.call.is_terminal
                    and (reason in OPERATIONAL or reason == REHEARSAL)):
                self.switch_started = monotonic()
                self.call.switch(reason, simulated=reason == REHEARSAL)
                self.call.provider = next_provider
                self.call.transitions[-1].active = next_provider
                self.greeted = False
                self.state = "answering"
                await self.publish(state=self.state)
                await self.stop_session()
                continue
            self.call.errors += 1
            if self.call.outcome != "Confirmed":
                self.call.outcome = "Failed"
            LOG.warning("Voice session ended with category %s", reason)
            if reason == "Safety refusal":
                await self.terminal(state="ended", message="The assistant could not process the request. The call ended.")
            elif reason == "Storage error":
                await self.terminal(state="ended", message="Message storage is unavailable.")
            else:
                message = SPEECH_UNAVAILABLE if reason == "Groq hosted speech unavailable" else UNAVAILABLE
                await self.terminal(state="unavailable", message=message)
            return


@server.rtc_session(agent_name=AGENT_NAME)
async def entrypoint(ctx: JobContext):
    room = ctx.room.name
    is_sip = os.getenv("VOICE_SIP_LAB") == "1" and room.startswith("private-sip-")
    try:
        metadata = json.loads(ctx.job.metadata or "{}")
    except (TypeError, ValueError):
        return
    if not is_sip and (not room.startswith("browser-") or metadata.get("caller") !=
                       "caller-" + room.removeprefix("browser-")):
        return
    subscriber = "pilot-001" if is_sip else metadata.get("subscriber")
    if subscriber not in SUBSCRIBERS:
        return

    await ctx.connect(auto_subscribe=AutoSubscribe.AUDIO_ONLY)
    try:
        async with asyncio.timeout(20):
            participant = await ctx.wait_for_participant(
                identity=None if is_sip else metadata["caller"],
                kind=rtc.ParticipantKind.PARTICIPANT_KIND_SIP if is_sip else
                rtc.ParticipantKind.PARTICIPANT_KIND_STANDARD,
            )
        repository = SQLiteRepository(db_path())
        preferences = repository.preferences(subscriber) or {}
        if not preferences.get("enabled", True) or "No answer" not in preferences.get("forwarding", ["No answer"]):
            await ctx.room.local_participant.set_attributes({
                "voice.terminal": json.dumps({
                    "state": "ended", "message": "AI answering is disabled for this subscriber.",
                }),
            })
            await asyncio.sleep(1)
            return
        call_id = stable_call_id(room)
        allow_rehearsal = os.getenv("VOICE_REHEARSAL") == "1"
        showcase_call = metadata.get("showcase") is True
        load_settings(override=True)
        ai_cfg = load_ai_settings()
        requested_start = metadata.get("start_provider") if (showcase_call and allow_rehearsal) else None
        order = resolve_voice_order(ai_cfg, requested_start=requested_start)
        if not order:
            await ctx.room.local_participant.set_attributes({
                "voice.terminal": json.dumps({
                    "state": "unavailable",
                    "message": "Cloud voice services are disabled. Enable a provider in AI Service Management or use Offline demonstration.",
                }),
            })
            await asyncio.sleep(1)
            return
        provider = order[0]
        sched_enabled = False
        with suppress(Exception):
            from scheduling.booking_repository import SchedulingRepository
            _, sched_pol = SchedulingRepository(repository.path).get_policy(subscriber)
            sched_enabled = bool(sched_pol.get("scheduling_enabled", False))
        call = VoiceCall(call_id, subscriber, "No answer", preferences.get("notifications", True), provider=provider,
                         require_consent=is_sip or os.getenv("VOICE_REQUIRE_CONSENT", "0") == "1",
                         custom_greeting=preferences.get("greeting", ""),
                         scheduling_enabled=sched_enabled)
        rehearsal = not is_sip and allow_rehearsal and (metadata.get("rehearsal") is True or showcase_call)
        scenario = "sip" if is_sip else metadata.get("scenario", "")
        await VoiceRoom(
            ctx, participant, call, repository, rehearsal, showcase=make_store(),
            scenario=scenario if scenario in SCENARIOS else "",
            transport="Private SIP" if is_sip else "Browser WebRTC",
            provider_order=order, ai_settings=ai_cfg,
        ).run()
    except TimeoutError:
        LOG.info("No matching voice participant joined")
    finally:
        with suppress(Exception):
            from livekit.api import DeleteRoomRequest
            if hasattr(ctx, "api") and getattr(ctx, "api", None) and hasattr(ctx.api, "room") and room:
                await ctx.api.room.delete_room(DeleteRoomRequest(room=room))
        ctx.shutdown(reason="voice call finished")


if __name__ == "__main__":
    load_settings()
    cli.run_app(server)
