"""Deterministic tests for routing, bounded recovery and one-time turn commits."""
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from websockets.exceptions import ConnectionClosedError
from websockets.frames import Close

from cloud import CloudError, wav_from_pcm
from journey import Draft, PROMPTS, new_call, say
from providers import GEMINI, GROQ, OFFLINE, ProviderManager
from providers.base import Provider, TurnInput, TurnResult
from providers.circuit_breaker import CircuitBreaker
from providers.error_classifier import ProviderError, classify, friendly_error
from providers.groq_provider import GroqProvider
from providers.offline_provider import accept_turn, move_stage, plan


def adapter(name):
    instance = Mock(spec=Provider)
    instance.name = name
    instance.respond.side_effect = lambda call, supplied, voice: TurnResult(
        supplied.text, plan(call, supplied.text)[3],
    )
    instance.probe.return_value = {"model": True}
    return instance


def call_for(manager, consent=True):
    state = new_call("pilot-001", "Busy", manager.choose(), None, "")
    state["consent"] = consent
    if consent:
        say(state, "I agree to leave a message.", "caller")
        say(state, PROMPTS["name"])
        move_stage(state)
    return state


@pytest.mark.parametrize("failure", [
    CloudError("hidden invalid key details", 401),
    CloudError("hidden rate limit details", 429),
    TimeoutError(),
    ConnectionClosedError(Close(1012, "service restart"), None),
    ProviderError("Unsupported model"),
    ProviderError("Malformed response"),
    CloudError("hidden service details", 502),
])
def test_gemini_failure_switches_once_and_preserves_history(failure):
    primary, secondary = adapter(GEMINI), adapter(GROQ)
    manager = ProviderManager({GEMINI: primary, GROQ: secondary})
    call = call_for(manager)
    assert call["provider"] == GEMINI
    accept_turn(call, manager.respond(call, "My name is Ama."))
    assert not secondary.respond.called
    primary.respond.side_effect = failure
    initial_id = call["id"]
    accept_turn(call, manager.respond(call, "Please confirm my booking."))
    assert call["id"] == initial_id and call["consent"] and call["provider"] == GROQ
    assert call["fields"] == {"name": "Ama", "summary": "Please confirm my booking."}
    assert call["pending"] == "urgent" and len(call["transitions"]) == 1
    assert [t.text for t in call["turns"]].count(PROMPTS["name"]) == 1
    accept_turn(call, manager.respond(call, "No"))
    assert primary.respond.call_count == 2 and secondary.respond.call_count == 2


def test_validated_transcript_survives_partial_generation_without_resending_audio():
    primary, secondary = adapter(GEMINI), adapter(GROQ)
    manager = ProviderManager({GEMINI: primary, GROQ: secondary})
    state = call_for(manager)

    def partial(call, supplied, voice):
        supplied.text = "My name is Kojo."
        supplied.audio = None
        raise ConnectionResetError("partial audio never returned")

    primary.respond.side_effect = partial
    audio = wav_from_pcm(b"\x10\x00" * 16000, 16000)
    response = manager.respond(state, audio=audio)
    assert secondary.respond.call_args.args[1].audio is None
    assert not response.audio
    accept_turn(state, response)
    assert [turn.text for turn in state["turns"]].count("My name is Kojo.") == 1
    assert state["pending"] == "reason"


def test_total_outage_before_transcription_keeps_previous_answers():
    primary, secondary = adapter(GEMINI), adapter(GROQ)
    manager = ProviderManager({GEMINI: primary, GROQ: secondary})
    state = call_for(manager)
    accept_turn(state, manager.respond(state, "My name is Ama."))
    primary.respond.side_effect = TimeoutError()
    secondary.respond.side_effect = ProviderError("Authentication")
    response = manager.respond(state, audio=wav_from_pcm(b"\x10\x00" * 16000, 16000))
    move_stage(state)
    assert state["provider"] == OFFLINE and state["stage"] == "reason"
    assert state["fields"] == {"name": "Ama"} and not response.caller
    assert response.notice.startswith("Continue offline")
    assert len(state["transitions"]) == 2


@pytest.mark.parametrize("failure", [
    ProviderError("Safety refusal"),
    CloudError("invalid input description", 400),
    RuntimeError("unexpected internal error"),
])
def test_safety_input_and_internal_failures_do_not_fan_out(failure):
    primary, secondary = adapter(GEMINI), adapter(GROQ)
    manager = ProviderManager({GEMINI: primary, GROQ: secondary})
    state = call_for(manager)
    primary.respond.side_effect = failure
    with pytest.raises(ProviderError):
        manager.respond(state, text="A test")
    assert not secondary.respond.called
    assert not state["transitions"]
    assert manager.breakers[GEMINI].state == "CLOSED"


def test_consent_and_invalid_audio_rejected_before_network():
    primary = adapter(GEMINI)
    manager = ProviderManager({GEMINI: primary})
    with pytest.raises(ProviderError, match="Invalid input"):
        manager.respond(call_for(manager, consent=False), "test")
    with pytest.raises(ProviderError, match="Invalid input"):
        manager.respond(call_for(manager), audio=b"invalid wave")
    assert not primary.respond.called


def test_retry_after_circuit_recovery_and_session_isolation():
    time = [0]
    primary, secondary = adapter(GEMINI), adapter(GROQ)
    manager = ProviderManager({GEMINI: primary, GROQ: secondary}, clock=lambda: time[0])
    error = CloudError("provider detail should stay private", 429)
    error.headers = {"Retry-After": "120"}
    primary.respond.side_effect = error
    original = call_for(manager)
    accept_turn(original, manager.respond(original, "My name is Ama."))
    assert manager.breakers[GEMINI].state == "OPEN"
    assert manager.choose() == GROQ
    manager.preflight()
    assert not primary.probe.called
    isolated = ProviderManager({GEMINI: adapter(GEMINI)}, clock=lambda: time[0])
    assert isolated.choose() == GEMINI and not isolated.events
    time[0] = 119
    assert manager.choose() == GROQ
    time[0] = 120
    assert manager.breakers[GEMINI].state == "HALF_OPEN"
    assert manager.choose() == GEMINI and primary.probe.call_count == 1
    assert original["provider"] == GROQ
    assert "private" not in friendly_error(error)


def test_circuit_two_transient_failures_and_backoff():
    seconds = [0]
    circuit = CircuitBreaker(threshold=2, initial=60, maximum=300, clock=lambda: seconds[0])
    circuit.failure(ProviderError("Timeout"))
    assert circuit.state == "CLOSED"
    circuit.failure(ProviderError("Timeout"))
    assert circuit.state == "OPEN" and circuit.open_until == 60
    seconds[0] = 60
    circuit.failure(ProviderError("Timeout"))
    assert circuit.open_until == 180


def test_optional_tts_failure_keeps_reply_without_another_llm_request(monkeypatch):
    monkeypatch.setenv("GROQ_HOSTED_TTS", "1")
    groq = GroqProvider("synthetic-key")
    # Models can be overridden in local configuration. Pin the supported case under test.
    groq.tts = "canopylabs/orpheus-v1-english"
    groq.generate = Mock(return_value=PROMPTS["reason"])
    groq.speak = Mock(side_effect=ProviderError("Service unavailable"))
    manager = ProviderManager({GROQ: groq})
    state = call_for(manager)
    result = manager.respond(state, "My name is Ama.")
    accept_turn(state, result)
    assert not result.audio and "device voice" in result.notice
    assert groq.generate.call_count == groq.speak.call_count == 1
    assert state["provider"] == GROQ and not state["transitions"]


def test_safety_marker_in_websocket_policy_close_is_not_auth():
    error = ConnectionClosedError(Close(1008, "This is prohibited by content policy"), None)
    assert classify(error).category == "Safety refusal"
    sdk = SimpleNamespace(code=429, body={"error": {"details": [{"retryDelay": "90s"}]}})
    assert classify(sdk).retry_after == 90


def test_extraction_failover_does_not_disable_healthy_native_voice():
    primary, secondary = adapter(GEMINI), adapter(GROQ)
    manager = ProviderManager({GEMINI: primary, GROQ: secondary})
    primary.extract.side_effect = ProviderError("Quota exhausted", retry_after=300)
    secondary.extract.return_value = Draft(summary="Appointment tomorrow.")
    state = call_for(manager)
    accept_turn(state, manager.respond(state, "My name is Ama."))
    accept_turn(state, manager.respond(state, "Appointment tomorrow."))
    assert manager.extract(state).summary == "Appointment tomorrow."
    assert state["provider"] == GROQ
    assert state["transitions"][0].operation == "Message extraction"
    assert manager.extraction_breakers[GEMINI].state == "OPEN"
    assert manager.choose() == GEMINI


def test_httpx_sdk_connectivity_and_oversized_input():
    assert classify(httpx.ConnectTimeout("private")).category == "Timeout"
    assert classify(httpx.ConnectError("private")).category == "Disconnected"
    primary = adapter(GEMINI)
    manager = ProviderManager({GEMINI: primary})
    with pytest.raises(ProviderError, match="Invalid input"):
        manager.respond(call_for(manager), "a" * 2001)
    assert not primary.respond.called
