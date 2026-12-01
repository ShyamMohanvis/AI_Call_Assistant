"""Verify the Gemini adapter sends the documented SDK message shapes."""
from unittest.mock import AsyncMock, MagicMock

import pytest
from google import genai
from google.genai import types

from cloud import gemini_turn, wav_from_pcm


@pytest.mark.parametrize("recorded", [False, True])
def test_live_history_realtime_input_and_native_result(monkeypatch, recorded):
    session = MagicMock()
    session.send_client_content = AsyncMock()
    session.send_realtime_input = AsyncMock()
    pcm = b"\x01\x00" * 16000

    async def events():
        yield types.LiveServerMessage(server_content=types.LiveServerContent(
            input_transcription=types.Transcription(text="My name is Ama."),
            output_transcription=types.Transcription(text="What should I pass on?"),
            model_turn=types.Content(parts=[types.Part(
                inline_data=types.Blob(data=pcm, mime_type="audio/pcm;rate=24000"),
            )]),
        ))
        yield types.LiveServerMessage(server_content=types.LiveServerContent(turn_complete=True))

    session.receive.side_effect = events
    live = MagicMock()
    live.connect.return_value.__aenter__.return_value = session
    client = MagicMock()
    client.aio.__aenter__.return_value.live = live
    monkeypatch.setattr(genai, "Client", lambda **kwargs: client)
    result = gemini_turn("test-key", [{"role": "assistant", "content": "May I have your name?"}],
                         audio=wav_from_pcm(pcm, 16000) if recorded else None,
                         text=None if recorded else "My name is Ama.", voice="Aoede")
    config = types.LiveConnectConfig.model_validate(live.connect.call_args.kwargs["config"])
    assert config.history_config.initial_history_in_client_content
    assert config.speech_config.voice_config.prebuilt_voice_config.voice_name == "Aoede"
    turns = session.send_client_content.await_args.kwargs
    assert turns["turns"][0].role == "model" and not turns["turn_complete"]
    if recorded:
        sent = [call.kwargs for call in session.send_realtime_input.await_args_list]
        assert "activity_start" in sent[0] and "activity_end" in sent[-1]
        assert b"".join(call["audio"].data for call in sent[1:-1]) == pcm
    else:
        session.send_realtime_input.assert_awaited_once_with(text="My name is Ama.")
    assert result["caller"] == "My name is Ama."
    assert result["reply"] == "What should I pass on?"
    assert result["audio"] == wav_from_pcm(pcm)
    assert 0 <= result["first_audio_s"] <= result["elapsed_s"]
