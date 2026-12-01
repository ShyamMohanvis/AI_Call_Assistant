"""Regression tests for double-voice prevention, greeting lock, silence cancellation, and AI Service Management."""
import asyncio
import os
from types import SimpleNamespace
from unittest.mock import Mock

import ai_settings
from voice_state import VoiceCall


def test_play_opening_never_plays_twice_and_discloses_on_completion():
    from voice_agent import VoiceRoom

    async def run():
        call = VoiceCall("greet-once", "pilot-001", "No answer", True, require_consent=False)
        room = VoiceRoom(SimpleNamespace(room=None), None, call, None, False)
        callbacks = []
        handle = SimpleNamespace(add_done_callback=lambda fn: callbacks.append(fn))
        session = Mock()
        session.say.return_value = handle

        assert room.play_opening(session) is handle
        assert room.play_opening(session) is None
        assert session.say.call_count == 1
        assert len(callbacks) == 1
        callbacks[0](None)
        assert call.disclosed is True
        assert call.collecting is True
        assert call.lifecycle == "LISTENING"

    asyncio.run(run())


def test_stale_generation_callbacks_are_ignored_after_failover():
    from voice_agent import VoiceRoom

    call = VoiceCall("stale-gen", "pilot-001", "No answer", True, require_consent=False)
    room = VoiceRoom(SimpleNamespace(room=None), None, call, None, True)
    session = SimpleNamespace(handlers={})
    session.on = lambda name: (lambda fn: session.handlers.__setitem__(name, fn) or fn)

    old_gen = object()
    new_gen = object()
    room.generation = old_gen
    room.wire_session(session, old_gen)

    # Switch to new generation; old session callbacks must be ignored.
    room.generation = new_gen
    session.handlers["error"](SimpleNamespace(error=SimpleNamespace(recoverable=False, error=TimeoutError()), source=None))
    session.handlers["agent_state_changed"](SimpleNamespace(new_state="listening"))
    assert room.signals.empty()
    assert room.state == "answering"


def test_speech_during_pending_silence_prompt_cancels_and_resets_timer():
    from voice_agent import VoiceRoom

    async def run():
        call = VoiceCall("speech-cancels", "pilot-001", "No answer", True, require_consent=False)
        call.disclosed = True
        room = VoiceRoom(SimpleNamespace(room=None), None, call, None, False)
        room.state = "listening"
        gen = room.generation = object()
        session = SimpleNamespace(handlers={})
        session.on = lambda name: (lambda fn: session.handlers.__setitem__(name, fn) or fn)
        room.wire_session(session, gen)

        room.start_silence_watch(session, gen)
        assert room.silence_timer is not None
        session.handlers["user_state_changed"](SimpleNamespace(old_state="away", new_state="speaking"))
        assert room.silence_timer is None
        assert room.silence_elapsed == 0.0
        assert room.silence_stage == 0

    asyncio.run(run())


def test_ai_settings_persistence_masking_and_independent_routing(tmp_path, monkeypatch):
    cfg_path = tmp_path / "ai_service_settings.json"
    env_path = tmp_path / ".env"
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaSyTestSecretKey1234")
    monkeypatch.setenv("GROQ_API_KEY", "gsk_TestSecretKey5678")

    assert ai_settings.mask_key(os.environ["GEMINI_API_KEY"]) == "Configured (••••1234)"
    assert "AIzaSy" not in ai_settings.mask_key(os.environ["GEMINI_API_KEY"])

    ai_settings.save_api_key("GROQ_API_KEY", "gsk_NewKey9999", env_path=env_path)
    assert os.environ["GROQ_API_KEY"] == "gsk_NewKey9999"
    assert "GROQ_API_KEY=gsk_NewKey9999" in env_path.read_text(encoding="utf-8")

    # Gemini only
    s1 = ai_settings.save_ai_settings({"gemini_enabled": True, "groq_enabled": False, "routing_mode": "Gemini only"}, path=cfg_path)
    assert ai_settings.resolve_voice_order(s1) == ["Gemini Live"]

    # Groq only
    s2 = ai_settings.save_ai_settings({"gemini_enabled": False, "groq_enabled": True, "routing_mode": "Groq only"}, path=cfg_path)
    assert ai_settings.resolve_voice_order(s2) == ["Groq"]

    # Groq primary, Gemini backup
    s3 = ai_settings.save_ai_settings({"gemini_enabled": True, "groq_enabled": True, "routing_mode": "Groq primary, Gemini backup"}, path=cfg_path)
    assert ai_settings.resolve_voice_order(s3) == ["Groq", "Gemini Live"]

    # Both disabled -> offline
    s4 = ai_settings.save_ai_settings({"gemini_enabled": False, "groq_enabled": False}, path=cfg_path)
    assert s4["routing_mode"] == "Both disabled (Offline demonstration)"
    assert ai_settings.resolve_voice_order(s4) == []
    assert ai_settings.load_ai_settings(cfg_path)["routing_mode"] == "Both disabled (Offline demonstration)"
