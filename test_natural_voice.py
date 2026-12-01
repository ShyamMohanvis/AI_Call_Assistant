"""Refined call flow regressions. Hosted Chrome checks live in browser_hosted_v3.py."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from journey import Draft, SUBSCRIBERS
from voice_state import CLOSING, RECOVERY, TECHNICAL, VoiceCall, greeting_for, spoken_readback


@pytest.mark.parametrize("subscriber", SUBSCRIBERS)
def test_demo_greeting_is_personal_and_does_not_request_permission(subscriber):
    call = VoiceCall("v3", subscriber, "No answer", True, require_consent=False)
    greeting = greeting_for(subscriber)
    assert SUBSCRIBERS[subscriber].split()[0] in greeting
    assert "transcribe" in greeting and "How can I help?" in greeting
    assert not TECHNICAL.search(greeting) and "permission" not in greeting
    assert call.caller("Please confirm delivery.") is None
    call.assistant(greeting, interrupted=False)
    assert call.caller("Please confirm delivery.") and not call.consent
    reply = call.remember(Draft(summary="Please confirm delivery."), True)
    call.assistant(reply, interrupted=False)
    call.caller("Yes, that's right.")
    msg = call.message(call.log())
    assert msg.confirmed and msg.disclosure_completed and msg.consent_status == "not_requested"


def test_strict_mode_waits_for_explicit_permission():
    call = VoiceCall("strict", "pilot-001", "No answer", True)
    call.assistant(call.opening, interrupted=False)
    assert call.disclosed and call.consent_status == "pending"
    assert call.caller("Please confirm delivery.") is None
    call.caller("Yes, you may take a message.")
    assert call.collecting and call.consent_status == "granted"


def test_natural_refusal_clears_demo_content():
    call = VoiceCall("decline", "pilot-001", "No answer", True, require_consent=False)
    call.assistant(call.opening, interrupted=False)
    call.caller("My name is Ada.")
    call.caller("Please don't transcribe this.")
    assert call.outcome == "Declined" and not call.turns and call.consent_status == "declined"


def test_completed_readback_and_disclosure_survive_service_switch():
    from voice_agent import VoiceRoom

    call = VoiceCall("switch", "pilot-001", "No answer", True, require_consent=False)
    room = VoiceRoom(SimpleNamespace(room=None), None, call, None, True)
    call.assistant(call.opening, interrupted=False)
    call.caller("My name is Ada and delivery is at two.")
    reply = call.remember(Draft(name="Ada", summary="Delivery is at two"), True)
    call.assistant(reply, interrupted=False)
    call.switch("Timeout")
    room.switch_started = 1
    session = Mock()
    room.resume_speech(session)
    session.say.assert_called_once_with(RECOVERY)
    assert call.armed and "Ada" in call.turns[0].text and not call.consent
    call.caller("Yes, that is right.")
    assert call.message(call.log()).consent_status == "not_requested"


def test_closing_audio_completes_before_end_signal():
    from voice_agent import VoiceRoom

    async def check():
        call = VoiceCall("closing", "pilot-001", "No answer", True, require_consent=False)
        room = VoiceRoom(SimpleNamespace(room=None), None, call, None, True)
        started, played = asyncio.Event(), asyncio.Event()

        async def playout():
            started.set()
            await played.wait()

        room.session = Mock()
        room.session.say.return_value.wait_for_playout = playout
        room.terminal = AsyncMock()
        task = asyncio.create_task(room.close_confirmed())
        await started.wait()
        room.terminal.assert_not_awaited()
        assert room.session.say.call_args.args == (CLOSING,)
        played.set()
        await task
        room.terminal.assert_awaited_once_with(state="ended", message="Message delivered.")

    asyncio.run(check())


def test_technical_assistant_text_stays_out_of_client_transcript():
    call = VoiceCall("identity", "pilot-001", "No answer", True, require_consent=False)
    call.assistant(call.opening, interrupted=False)
    for word in ("Gemini", "Groq", "Google AI", "GPT", "LLM", "API", "model", "provider",
                 "token", "failover", "system prompt"):
        assert call.assistant(f"This is {word}.", False) is None
    assert not call.turns
    assert call.assistant("How can I help with your message?", False)
    assert not TECHNICAL.search(CLOSING) and not TECHNICAL.search(RECOVERY)


def test_readback_recognizes_gemini_streamed_words_without_spaces():
    call = VoiceCall("streamed", "pilot-001", "No answer", True, require_consent=False)
    call.assistant(call.opening, interrupted=False)
    call.caller("Please confirm delivery at two in the afternoon.")
    call.remember(Draft(summary="Confirm delivery at 2:00 in the afternoon"), True)
    call.assistant("Justto confirm, Confirmdelivery at 2:00in the afternoon. Is thatright?", False)
    assert call.armed
    call.caller("Yes, that is right.")
    assert call.outcome == "Confirmed"


def test_duplicate_readback_preparation_does_not_cancel_valid_confirmation():
    call = VoiceCall("duplicate-readback", "pilot-001", "No answer", True, require_consent=False)
    call.assistant(call.opening, interrupted=False)
    call.caller("Delivery is at two.")
    draft = Draft(summary="Delivery is at two")
    readback = call.remember(draft, True)
    call.assistant(readback, False)
    call.remember(draft, True)
    call.caller("Yes. That is right.")
    assert call.outcome == "Confirmed"


def test_vetted_reply_audio_replaces_technical_language():
    from voice_agent import HELP_WITH_MESSAGE, MessageTaker

    assert MessageTaker.replacement_for("Please leave your message.") is None
    for word in ("Gemini", "Groq", "Google AI", "GPT", "LLM", "API", "model", "provider", "token", "failover", "system prompt"):
        assert MessageTaker.replacement_for(f"This is {word}.") == ("help-with-message", HELP_WITH_MESSAGE)


def test_callback_only_message_uses_one_concise_readback():
    call = VoiceCall("callback", "pilot-001", "No answer", True, require_consent=False)
    call.assistant(call.opening, interrupted=False)
    call.caller("I'm Daniel Wells. Please call me back after half past four.")
    draft = Draft(name="Daniel Wells", summary="Requested a callback after 4:30.",
                  callback_requested=True, callback_preference="after half past four")
    line = call.remember(draft, True, grounded_callback=True)
    assert line == "From Daniel Wells. Just to confirm, you'd like a callback after half past four. Is that right?"
    call.assistant(line, False)
    call.caller("Yes, that's right.")
    assert call.message(call.log()).callback_preference == "after half past four"

def test_callback_readback_keeps_other_business_details():
    draft = Draft(summary="Requested a callback after 4:30 and confirmation of delivery",
                  callback_requested=True, callback_preference="after half past four")
    assert "confirmation of delivery" in spoken_readback(draft)
