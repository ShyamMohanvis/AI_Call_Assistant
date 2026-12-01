"""Release tests for confirmation, silence, and presentation delivery state."""
import asyncio
from types import SimpleNamespace
from uuid import uuid4

import pytest

from journey import Draft, Turn
from voice_state import CONSENT_PROMPT, VoiceCall, ground_callback


def call_with_readback():
    call = VoiceCall("release-gate", "pilot-001", "No answer", True)
    call.assistant(CONSENT_PROMPT, False)
    call.caller("Yes please, my name is Sena.")
    call.caller("Kindly confirm the delivery in Tema by half past two.")
    draft = Draft(name="Sena", intent="Delivery", summary="Confirm the Tema delivery by half past two.")
    readback = call.remember(draft, True, {"summary": "delivery in Tema by half past two"})
    assert call.evidence.fields["summary"]["evidence"]["turn"] == 2
    call.assistant(readback, False)
    return call


@pytest.mark.parametrize("reply", ["Sounds good, thank you.", "You have it right.", "Yes, that is right."])
def test_natural_affirmation_after_readback(reply):
    call = call_with_readback()
    call.caller(reply)
    assert call.outcome == "Confirmed"


@pytest.mark.parametrize("reply", ["Thank you.", "Sounds good, make it three.", "Yes, but not today."])
def test_correction_and_politeness_do_not_confirm(reply):
    call = call_with_readback()
    call.caller(reply)
    assert call.outcome == "Abandoned"


def test_natural_consent_refusal_drops_the_speech():
    call = VoiceCall("release-gate", "pilot-001", "No answer", True)
    call.assistant(CONSENT_PROMPT, False)
    call.caller("I would rather not leave a message.")
    assert call.outcome == "Declined" and not call.turns


class SessionFixture:
    def __init__(self):
        self.handlers = {}
        self.prompts = []

    def on(self, event):
        def register(function):
            self.handlers[event] = function
            return function
        return register

    def generate_reply(self, **data):
        self.prompts.append(data["instructions"])

    def say(self, text, **data):
        self.prompts.append(text)
        assert data["audio"] is not None


@pytest.mark.parametrize("resumed", [False, True])
def test_silence_prompts_once_and_ends_only_if_caller_does_not_resume(monkeypatch, resumed):
    pytest.importorskip("livekit.agents")
    import voice_agent

    async def run():
        call = VoiceCall("release-gate", "pilot-001", "No answer", True)
        room = voice_agent.VoiceRoom(SimpleNamespace(room=None), None, call, None, False)
        monkeypatch.setattr(voice_agent, "SILENCE_END_SECONDS", 0.01)
        session = SessionFixture()
        generation = room.generation = object()
        room.wire_session(session, generation)
        handle = session.handlers["user_state_changed"]
        idle = SimpleNamespace(old_state="listening", new_state="away", created_at=0)
        handle(idle)
        handle(idle)
        assert session.prompts == [CONSENT_PROMPT]
        if resumed:
            handle(SimpleNamespace(old_state="away", new_state="speaking", created_at=0))
        await asyncio.sleep(0.03)
        if resumed:
            assert room.signals.empty()
        else:
            assert room.signals.get_nowait() == (generation, "Silence")
    asyncio.run(run())


def test_groq_tts_provider_error_discloses_unavailable_speech(monkeypatch):
    pytest.importorskip("livekit.agents")
    from livekit.agents import APIStatusError
    from livekit.plugins import groq
    import voice_agent

    async def run():
        call = call_with_readback()
        call.provider = "Groq"
        room = voice_agent.VoiceRoom(SimpleNamespace(room=None), None, call, None, False)
        session = SessionFixture()
        delivered = []

        async def fake_begin():
            generation = room.generation = object()
            room.wire_session(session, generation)
            session.handlers["error"](SimpleNamespace(
                source=groq.TTS(api_key="test-key"),
                error=SimpleNamespace(recoverable=False, error=APIStatusError("unavailable", status_code=503)),
            ))
            return None

        async def terminal(**data):
            delivered.append(data)

        monkeypatch.setattr(room, "begin", fake_begin)
        monkeypatch.setattr(room, "terminal", terminal)
        closed = asyncio.create_task(room.closed.wait())
        try:
            await room.conversation(closed)
        finally:
            closed.cancel()
        assert delivered == [{"state": "unavailable", "message": voice_agent.SPEECH_UNAVAILABLE}]
        assert call.outcome == "Failed"
        assert not call.transitions

    asyncio.run(run())


def test_delivery_tracks_the_current_record_even_if_it_is_not_latest(tmp_path):
    pytest.importorskip("fastapi")
    pytest.importorskip("qrcode")
    from showcase_store import ShowcaseStore
    from showcase_api import snapshot

    store = ShowcaseStore(tmp_path / "presentation.sqlite")
    current = call_with_readback()
    current.caller("Sounds good, thank you.")
    store.repo.finish(current.log(), current.message(current.log()))
    later = current.message(current.log()).model_copy(update={"id": uuid4().hex})
    store.repo.finish(current.log().model_copy(update={"id": later.id}), later)
    store.publish({"id": current.id, "subscriber": current.subscriber, "active": False, "saved": True})
    grant = {"subscriber": current.subscriber, "role": "operator"}
    data = snapshot(store, grant)
    assert data["latest"]["id"] == later.id and data["currentDelivered"]
    store.repo.delete(current.subscriber, current.id)
    assert not snapshot(store, grant)["currentDelivered"]


@pytest.mark.parametrize(("speech", "expected"), [
    ("Please confirm delivery by two tomorrow.", None),
    ("Please confirm delivery by two tomorrow. No callback is needed.", False),
    ("Please call me back before two tomorrow.", True),
])
def test_voice_callback_requires_explicit_caller_language(speech, expected):
    draft = Draft(summary="Confirm delivery", callback_requested=True, callback_preference="Before two")
    updated = ground_callback(draft, [Turn(role="caller", text=speech)])
    assert updated.callback_requested is expected
    assert updated.callback_preference == ("Before two" if expected else None)


def test_partial_correction_preserves_known_facts_and_callback_can_be_retracted():
    call = call_with_readback()
    call.remember(Draft(summary=call.draft.summary, urgent=True, callback_requested=True,
                        callback_preference="After 4 PM"), False)
    call.switch("Simulated service outage", simulated=True)
    call.caller("Actually, please make it three.")
    call.remember(Draft(summary="Confirm the Tema delivery by three"), True)
    assert call.draft.name == "Sena" and call.draft.intent == "Delivery"
    assert call.draft.urgent is True and call.draft.callback_preference == "After 4 PM"
    call.caller("I no longer need a callback.")
    readback = call.remember(Draft(summary=call.draft.summary, callback_requested=False), True)
    assert call.draft.callback_preference is None and "After 4 PM" not in readback
    call.assistant(readback, False)
    call.caller("You have it right.")
    assert call.message(call.log()).provider == "Groq"


def test_tool_draft_keeps_grounded_callback_time_during_unrelated_correction():
    call = call_with_readback()
    call.caller("Please call me after four this afternoon.")
    call.remember(Draft(summary=call.draft.summary, callback_requested=True,
                        callback_preference="After 4 PM"), False, grounded_callback=True)
    call.caller("Actually, deliver at three.")
    call.remember(Draft(summary="Delivery at 3 PM"), True, grounded_callback=True)
    assert call.draft.callback_preference == "After 4 PM"
    call.caller("I no longer need a callback.")
    call.remember(Draft(summary="Delivery at 3 PM"), True, grounded_callback=True)
    assert call.draft.callback_requested is False and call.draft.callback_preference is None
