"""Regression tests for explicit call lifecycle, natural goodbye completion, silence handling, and guaranteed hang-up."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from journey import Draft
from voice_state import CLOSING, LIFECYCLE_STATES, VoiceCall


def test_explicit_call_lifecycle_transitions_and_terminal_lock():
    call = VoiceCall("lifecycle-1", "pilot-001", "No answer", True, require_consent=False)
    assert call.lifecycle == "CONNECTING"
    assert set(LIFECYCLE_STATES) == {
        "CONNECTING", "GREETING", "LISTENING", "UNDERSTANDING",
        "CONFIRMING_MESSAGE", "MESSAGE_CONFIRMED",
        "ASK_ANYTHING_ELSE", "AWAITING_ADDITIONAL_REQUEST",
        "FINALIZE_MESSAGE", "CLOSING", "ENDED",
    }
    call.assistant(call.opening, interrupted=False)
    assert call.lifecycle == "LISTENING"
    call.caller("This is Sena. Tell Akua delivery is at three.")
    rb = call.remember(Draft(name="Sena", summary="Delivery is at 3 PM"), read_back=True)
    call.assistant(rb, interrupted=False)
    assert call.armed and call.readback_completed and call.lifecycle == "CONFIRMING_MESSAGE"
    # Yes during confirmation confirms the message and does NOT immediately end the call
    call.caller("Yes, that is right.")
    assert call.outcome == "Confirmed" and call.lifecycle == "MESSAGE_CONFIRMED" and not call.is_terminal
    assert call.pending_action == "ask_anything_else"
    call.lifecycle = "AWAITING_ADDITIONAL_REQUEST"
    # Saying no after asking anything else transitions cleanly to FINALIZE_MESSAGE (terminal)
    call.caller("No, nothing else.")
    assert call.lifecycle == "FINALIZE_MESSAGE" and call.is_terminal
    # Post-finalization turns must be ignored.
    assert call.caller("Yes, thank you.") is None


@pytest.mark.parametrize("phrase", [
    "No.",
    "Nope.",
    "No thanks.",
    "Nothing else.",
    "That's all.",
    "That's everything.",
    "I'm good.",
    "No, thank you.",
    "Goodbye.",
])
def test_natural_completion_phrases_after_anything_else(phrase):
    call = VoiceCall("complete-no", "pilot-001", "No answer", True, require_consent=False)
    call.assistant(call.opening, interrupted=False)
    call.caller("Delivery at two.")
    rb = call.remember(Draft(summary="Delivery at 2 PM"), read_back=True)
    call.assistant(rb, interrupted=False)
    call.caller("Yes.")
    assert call.lifecycle == "MESSAGE_CONFIRMED"
    call.lifecycle = "AWAITING_ADDITIONAL_REQUEST"
    call.caller(phrase)
    assert call.lifecycle == "FINALIZE_MESSAGE" and call.pending_action == "finalize"


def test_natural_goodbye_completes_only_after_readback():
    unconfirmed = VoiceCall("unconf", "pilot-001", "No answer", True, require_consent=False)
    unconfirmed.assistant(unconfirmed.opening, interrupted=False)
    unconfirmed.caller("Delivery at two.")
    unconfirmed.remember(Draft(summary="Delivery at 2 PM"), read_back=False)
    unconfirmed.caller("That's all.")
    assert unconfirmed.outcome != "Confirmed"


def test_close_confirmed_ends_call_even_if_playback_completion_times_out_or_errors():
    from voice_agent import VoiceRoom

    async def run():
        for exc in (TimeoutError(), RuntimeError("audio interrupted")):
            call = VoiceCall("hangup-recovery", "pilot-001", "No answer", True, require_consent=False)
            call.outcome = "Confirmed"
            call.lifecycle = "CONFIRMED"
            room = VoiceRoom(SimpleNamespace(room=None), None, call, None, True)
            room.session = Mock()

            async def failing_playout():
                raise exc

            room.session.say.return_value.wait_for_playout = failing_playout
            room.terminal = AsyncMock()
            await room.close_confirmed()
            assert call.lifecycle == "ENDED"
            room.terminal.assert_awaited_once_with(state="ended", message="Message delivered.")

    asyncio.run(run())


def test_silence_pauses_when_not_listening_and_ends_gracefully_at_max(monkeypatch):
    from voice_agent import VoiceRoom
    import voice_agent

    monkeypatch.setattr(voice_agent, "SILENCE_MAX_SECONDS", 0.12)
    monkeypatch.setattr(voice_agent, "SILENCE_END_SECONDS", 0.12)

    async def run():
        call = VoiceCall("silence-1", "pilot-001", "No answer", True, require_consent=False)
        call.disclosed = True
        call.lifecycle = "LISTENING"
        room = VoiceRoom(SimpleNamespace(room=None), None, call, None, True)
        room.state = "listening"
        gen = object()
        room.generation = gen
        session = Mock()

        room.start_silence_watch(session, gen)
        await asyncio.sleep(0.05)
        # Simulate provider processing ("thinking"): silence timer must pause and not fire.
        room.state = "thinking"
        room.cancel_silence_end(reset=False)
        await asyncio.sleep(0.1)
        assert room.signals.empty()
        assert session.generate_reply.call_count == 0

        # Resume listening until max inactivity is reached.
        room.state = "listening"
        room.start_silence_watch(session, gen)
        await asyncio.sleep(0.1)
        assert not room.signals.empty()
        _, cause = room.signals.get_nowait()
        assert cause == "Silence"
        assert call.outcome == "Abandoned"

    asyncio.run(run())


def test_shyam_appointment_and_ya_ya_confirmation():
    call = VoiceCall("shyam-1am", "pilot-001", "No answer", True, require_consent=False)
    call.assistant(call.opening, interrupted=False)
    assert call.caller("I'm calling for book an appointment.")
    assert call.caller("I am booking appointment to meet him.")
    assert call.caller("My name is Shyam. I want to meet at 1:00 a.m.")
    rb = call.remember(Draft(name="Shyam", intent="Appointment", summary="Wants to meet at 1:00 a.m."), read_back=True)
    call.assistant(rb, interrupted=False)
    assert call.armed and call.lifecycle == "CONFIRMING_MESSAGE"
    call.caller("Ya. Ya ya.")
    assert call.outcome == "Confirmed" and call.lifecycle == "MESSAGE_CONFIRMED"


def test_additional_requests_corrections_unexpected_disconnect_and_consolidated_db(tmp_path):
    from repository import SQLiteRepository
    repo = SQLiteRepository(tmp_path / "consolidated.sqlite3")
    call = VoiceCall("multi-1", "pilot-001", "No answer", True, require_consent=False)
    call.assistant(call.opening, interrupted=False)
    call.caller("This is Kofi. Tell Akua the contract is signed.")
    rb1 = call.remember(Draft(name="Kofi", summary="The contract is signed."), read_back=True)
    call.assistant(rb1, interrupted=False)
    # 1. Confirm first message -> asks anything else, persists Msg 1
    call.caller("Yes, that is right.")
    assert call.lifecycle == "MESSAGE_CONFIRMED" and call.confirmed_draft.summary == "The contract is signed."
    log = call.log()
    repo.finish(log, call.message(log))
    call.lifecycle = "AWAITING_ADDITIONAL_REQUEST"

    # 2. Caller says YES -> returns to LISTENING with go_ahead
    call.caller("Yes.")
    assert call.lifecycle == "LISTENING" and call.pending_action == "go_ahead"
    call.caller("Also ask her to call me back at 4 PM.")
    rb2 = call.remember(
        Draft(name="Kofi", summary="The contract is signed; please call back at 4 PM.", callback_requested=True, callback_preference="4 PM"),
        read_back=True,
    )
    call.assistant(rb2, interrupted=False)
    assert call.lifecycle == "CONFIRMING_MESSAGE"
    # Caller corrects before confirming -> stays unconfirmed for the unconfirmed edit
    call.caller("No, make it 5 PM.")
    assert not call.armed and call.lifecycle == "LISTENING"
    # Unconfirmed second edit + unexpected disconnect must preserve ONLY confirmed_draft
    assert call.message(call.log()).summary == "The contract is signed."

    # 3. Caller confirms consolidated corrected draft -> upserts single consolidated inbox record
    rb3 = call.remember(
        Draft(name="Kofi", summary="The contract is signed; please call back at 5 PM.", callback_requested=True, callback_preference="5 PM"),
        read_back=True,
    )
    call.assistant(rb3, interrupted=False)
    call.caller("Yes, right.")
    assert call.lifecycle == "MESSAGE_CONFIRMED"
    log2 = call.log()
    repo.finish_voice_metrics(log2)
    repo.update(call.message(log2))

    # 4. Caller directly adds a 3rd note without saying yes first
    call.lifecycle = "AWAITING_ADDITIONAL_REQUEST"
    call.caller("Please also tell her the invoice is urgent.")
    assert call.lifecycle == "LISTENING"
    rb4 = call.remember(
        Draft(name="Kofi", summary="The contract is signed; please call back at 5 PM. Invoice is urgent.", urgent=True, callback_requested=True, callback_preference="5 PM"),
        read_back=True,
    )
    call.assistant(rb4, interrupted=False)
    call.caller("Ya ya.")
    call.lifecycle = "AWAITING_ADDITIONAL_REQUEST"
    call.caller("No, I'm good. Goodbye.")
    assert call.lifecycle == "FINALIZE_MESSAGE" and call.is_terminal

    log3 = call.log()
    repo.finish_voice_metrics(log3)
    repo.update(call.message(log3))
    inbox = repo.messages("pilot-001")
    # Consolidated into ONE single inbox message per call (zero duplicates)
    assert len(inbox) == 1
    assert inbox[0].name == "Kofi"
    assert "5 PM" in inbox[0].summary and inbox[0].urgent is True


def test_failover_allowed_during_awaiting_additional_request(monkeypatch):
    from voice_agent import REHEARSAL, VoiceRoom
    from voice_state import ANYTHING_ELSE

    async def run():
        call = VoiceCall("failover-awaiting", "pilot-001", "No answer", True, require_consent=False)
        call.disclosed = True
        call.confirm_current_draft()
        call.lifecycle = "AWAITING_ADDITIONAL_REQUEST"
        room = VoiceRoom(SimpleNamespace(room=None), None, call, None, True, provider_order=("Gemini Live", "Groq"))
        room.switch_started = 1.0
        session = Mock()
        room.resume_speech(session)
        assert call.lifecycle == "AWAITING_ADDITIONAL_REQUEST"
        assert session.say.call_args.args == (ANYTHING_ELSE,)
        assert not call.is_terminal

    asyncio.run(run())


def test_close_confirmed_plays_closing_once_and_cancels_active_playback():
    from voice_agent import VoiceRoom

    async def run():
        call = VoiceCall("single-close", "pilot-001", "No answer", True, require_consent=False)
        call.outcome = "Confirmed"
        call.lifecycle = "CONFIRMED"
        room = VoiceRoom(
            SimpleNamespace(room=None),
            None,
            call,
            None,
            True,
            ai_settings={"gemini_voice": "Puck", "groq_voice": "daniel"},
        )
        # Non-female voices supplied in settings must be locked to verified female voices for the call.
        assert room.ai_settings["gemini_voice"] == "Kore"
        assert room.ai_settings["groq_voice"] == "hannah"

        stale_handle = Mock()
        room.active_playback = stale_handle
        closing_handle = Mock()
        closing_handle.wait_for_playout = AsyncMock(return_value=None)
        room.session = Mock()
        room.session.say.return_value = closing_handle
        room.terminal = AsyncMock()

        await room.close_confirmed()
        await room.close_confirmed()  # Second invocation must be a no-op
        stale_handle.interrupt.assert_called_once()
        room.session.interrupt.assert_called_once_with(force=True)
        room.session.say.assert_called_once()
        assert room.terminal.await_count == 1

    asyncio.run(run())


def test_confirm_message_tool_rejects_premature_confirmation_before_readback():
    from livekit.agents import ToolError
    from voice_agent import MessageTaker

    call = VoiceCall("premature-conf", "pilot-001", "No answer", True, require_consent=False)
    call.assistant(call.opening, interrupted=False)
    call.caller("Please tell Akua the contract is signed.")
    call.remember(Draft(summary="The contract is signed."), read_back=True)
    agent = MessageTaker(call)
    with pytest.raises(ToolError):
        asyncio.run(agent.confirm_message())
    assert call.outcome == "Abandoned"


def test_split_readback_confirmation_does_not_overwrite_lifecycle_or_trigger_llm():
    from livekit.agents import StopResponse, llm
    from voice_agent import MessageTaker

    call = VoiceCall("split-confirm", "pilot-001", "No answer", True, require_consent=False)
    call.assistant(call.opening, interrupted=False)
    call.caller("Hello, I am Sena. Tell Akua the documents are ready.")
    rb = call.remember(Draft(name="Sena", summary="Tell Akua the documents are ready."), read_back=True)
    call.assistant(rb, interrupted=False)
    assert call.armed and call.lifecycle == "CONFIRMING_MESSAGE"

    # First chunk confirms the readback
    call.caller("Yes.")
    assert call.lifecycle == "MESSAGE_CONFIRMED"
    assert call.pending_action == "ask_anything_else"

    # LLM turn-completion callback must raise StopResponse and keep MESSAGE_CONFIRMED intact
    agent = MessageTaker(call)
    msg = llm.ChatMessage(role="user", content=["Yes. That is right."])
    with pytest.raises(StopResponse):
        asyncio.run(agent.on_user_turn_completed(llm.ChatContext(), msg))
    assert call.lifecycle == "MESSAGE_CONFIRMED"

    # Trailing second ASR chunk ("That is right.") in ASK_ANYTHING_ELSE or AWAITING_ADDITIONAL_REQUEST is ignored cleanly
    call.lifecycle = "AWAITING_ADDITIONAL_REQUEST"
    assert call.caller("That is right.") is None
    assert call.lifecycle == "AWAITING_ADDITIONAL_REQUEST"
    assert call.pending_action is None
