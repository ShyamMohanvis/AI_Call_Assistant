import asyncio
from types import SimpleNamespace

import pytest

from journey import Draft
from voice_language import REPEAT_IN_ENGLISH, english_voice, passes_language_guard
from voice_state import VoiceCall


def test_english_default_opening_and_failover_policy():
    pytest.importorskip("livekit.agents")
    from voice_agent import MessageTaker, POLICY

    call = VoiceCall("language", "pilot-001", "No answer", True, require_consent=False)
    assert call.opening == (
        "Hi, Akua is unavailable right now. I'm her automated call assistant. "
        "I'll transcribe your message for her. How can I help?"
    )
    assert MessageTaker(call).instructions.startswith(POLICY)
    call.switch("Simulated service outage", simulated=True)
    assert MessageTaker(call).instructions.startswith(POLICY)
    assert english_voice("fahad") == "hannah"
    assert english_voice("troy") == "hannah"
    assert english_voice("daniel") == "hannah"
    assert english_voice(" Hannah ") == "hannah"


def test_caller_input_is_never_rejected_by_language_filter():
    call = VoiceCall("language", "pilot-001", "No answer", True)
    call.assistant(call.opening, interrupted=False)
    assert call.caller("Yes, go ahead.")
    assert call.consent
    assert call.caller("I'm calling for book an appointment. My name is Shyam, 1:00 a.m.")
    draft = Draft(name="Shyam", summary="Wants to meet at 1:00 a.m.")
    readback = call.remember(draft, True)
    call.assistant(readback, False)
    assert call.armed
    assert call.caller("Ya. Ya ya.")
    assert call.outcome == "Confirmed"


@pytest.mark.parametrize("chunks, allowed", [
    (("I'll tell Akua.",), True),
    (("I'll ", "tell Akua.", " हाँ"), False),
])
def test_native_audio_is_held_until_the_complete_caption_is_screened(chunks, allowed):
    pytest.importorskip("livekit.agents")
    from voice_agent import MessageTaker

    async def run():
        async def stream(items):
            for item in items:
                yield item

        original_frame = object()
        call = VoiceCall("language", "pilot-001", "No answer", True)
        agent = MessageTaker(call)
        audio = agent.realtime_audio_output_node(stream([original_frame]), None)
        transcript = agent.transcription_node(stream(chunks), None)
        playout = asyncio.create_task(anext(audio))
        await asyncio.sleep(0)
        assert not playout.done()
        assert [part async for part in transcript] == ["".join(chunks) if allowed else REPEAT_IN_ENGLISH]
        assert ((await playout) is original_frame) is allowed
        await audio.aclose()

    asyncio.run(run())


def test_english_guard_keeps_ghanaian_words_and_flags_mixed_output():
    assert passes_language_guard("Akua asked Kwɔfi in Nkran to call at half past four.")
    assert not passes_language_guard("Thanks. नमस्ते")
    assert not passes_language_guard("Mujhe Hindi mein jawab dijiye.")


def test_native_generation_does_not_speak_before_confirmed_closing():
    pytest.importorskip("livekit.agents")
    from voice_agent import MessageTaker

    async def stream(item):
        yield item

    async def run():
        call = VoiceCall("language", "pilot-001", "No answer", True)
        call.armed = True
        agent = MessageTaker(call)
        agent.native_input = "Yes, that's right."
        audio = agent.realtime_audio_output_node(stream(object()), None)
        caption = agent.transcription_node(stream("Goodbye!"), None)
        assert [part async for part in caption] == []
        assert [frame async for frame in audio] == []
        assert call.outcome == "Abandoned"

    asyncio.run(run())


def test_whisper_accepts_ordinary_accented_english_without_second_rejection(monkeypatch):
    pytest.importorskip("livekit.agents")
    from livekit.plugins import groq
    from voice_provider import EnglishWhisper

    async def english_decoder(*args, **kwargs):
        return SimpleNamespace(alternatives=[SimpleNamespace(text="I'm calling for book an appointment.")])

    monkeypatch.setattr(groq.STT, "_recognize_impl", english_decoder)
    whisper = EnglishWhisper.__new__(EnglishWhisper)
    speech = asyncio.run(whisper._recognize_impl(None, language="en", conn_options=None))
    assert speech.alternatives[0].text == "I'm calling for book an appointment."
