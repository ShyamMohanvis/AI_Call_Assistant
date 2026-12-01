"""Tests for Groq rate-limit reset parsing, circuit breaking, and server-side TTS recovery."""
import asyncio
import io
import wave

from livekit.agents import APIConnectOptions

from providers.circuit_breaker import CircuitBreaker
from providers.error_classifier import classify, parse_reset_duration
from voice_provider import ResilientGroqTTS, _ResilientGroqStream


def _wav_bytes():
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\x01\x00" * 1600)
    return buf.getvalue()


def test_parse_reset_duration_and_groq_headers():
    assert parse_reset_duration("250ms") == 0.25
    assert parse_reset_duration("1.5s") == 1.5
    assert parse_reset_duration("1m30s") == 90.0
    assert parse_reset_duration("17h31m12s") == 17 * 3600 + 31 * 60 + 12

    exc = type("Fake429", (Exception,), {
        "status_code": 429,
        "headers": {"x-ratelimit-reset-tokens": "4.5s"},
    })()
    err = classify(exc)
    assert err.category == "Rate limit"
    assert err.retry_after == 4.5


def test_resilient_groq_tts_waits_once_on_short_429_then_succeeds(monkeypatch):
    calls = []
    orpheus_wav = _wav_bytes()

    async def fake_request(self):
        calls.append(1)
        if len(calls) == 1:
            return 429, {"x-ratelimit-reset-tokens": "10ms", "x-ratelimit-remaining-requests": "20"}, "application/json", b"{}"
        return 200, {}, "audio/wav", orpheus_wav

    monkeypatch.setattr(_ResilientGroqStream, "_request_orpheus", fake_request)

    async def run():
        breaker = CircuitBreaker(threshold=1, initial=60, maximum=300)
        tts_impl = ResilientGroqTTS(api_key="test", breaker=breaker)
        async with tts_impl.synthesize("Please go ahead.", conn_options=APIConnectOptions(max_retry=0)) as stream:
            chunks = [chunk async for chunk in stream]
        assert len(calls) == 2
        assert breaker.state == "CLOSED"
        assert chunks

    asyncio.run(run())


def test_resilient_groq_tts_opens_breaker_and_recovers_without_aggressive_retries(monkeypatch):
    calls = []
    fallback_wav = _wav_bytes()

    async def fake_request(self):
        calls.append(1)
        return 429, {"x-ratelimit-remaining-requests": "0", "x-ratelimit-reset-requests": "120s"}, "application/json", b"{}"

    async def fake_server_speech(text):
        assert text == "Just to confirm, delivery at 3 PM. Is that right?"
        return fallback_wav

    monkeypatch.setattr(_ResilientGroqStream, "_request_orpheus", fake_request)
    monkeypatch.setattr("voice_provider._synthesize_server_speech", fake_server_speech)

    async def run():
        now = [0.0]
        breaker = CircuitBreaker(threshold=1, initial=60, maximum=300, clock=lambda: now[0])
        tts_impl = ResilientGroqTTS(api_key="test", breaker=breaker)

        async with tts_impl.synthesize("Just to confirm, delivery at 3 PM. Is that right?", conn_options=APIConnectOptions(max_retry=0)) as stream1:
            chunks1 = [chunk async for chunk in stream1]

        assert len(calls) == 1
        assert breaker.state == "OPEN"
        assert breaker.open_until == 120.0
        assert chunks1

        # Subsequent turn while breaker is OPEN must skip Groq HTTP entirely.
        async with tts_impl.synthesize("Just to confirm, delivery at 3 PM. Is that right?", conn_options=APIConnectOptions(max_retry=0)) as stream2:
            chunks2 = [chunk async for chunk in stream2]
        assert len(calls) == 1
        assert chunks2

    asyncio.run(run())


def test_paraphrased_readback_arms_confirmation_and_unrelated_does_not():
    from journey import Draft
    from voice_state import VoiceCall

    call = VoiceCall("readback-para", "pilot-001", "No answer", True, require_consent=False)
    call.assistant(call.opening, interrupted=False)
    call.caller("My name is Nina Wells and please confirm tomorrow's delivery at 2 in the afternoon.")
    draft = Draft(name="Nina Wells", summary="Please confirm tomorrow's delivery at 2 in the afternoon.")
    call.remember(draft, read_back=True)

    # Unrelated question without summary facts must not arm.
    call.assistant("I heard you. Is that right?", interrupted=False)
    assert not call.armed

    # Interrupted readback must not arm.
    call.assistant("Confirm delivery scheduled for 2\u202fp.m. tomorrow. Is that right?", interrupted=True)
    assert not call.armed

    # Complete paraphrased readback with key facts and confirmation question must arm.
    call.assistant("Confirm delivery scheduled for 2\u202fp.m. tomorrow. Is that right?", interrupted=False)
    assert call.armed
    call.caller("Yes, that is right.")
    assert call.outcome == "Confirmed"


def test_caller_refusal_phrases_decline_without_saving():
    from voice_state import VoiceCall

    for phrase in (
        "No thank you, I will not leave a message.",
        "No thank you, please. I won't leave a message.",
        "I won't leave a message.",
    ):
        call = VoiceCall("refusal-check", "pilot-001", "No answer", True, require_consent=False)
        call.assistant(call.opening, interrupted=False)
        assert call.caller(phrase) is None
        assert call.outcome == "Declined"
        assert not call.turns


def test_server_speech_fallback_enforces_female_voice(monkeypatch):
    import sys
    import numpy as np
    from voice_provider import _synthesize_linux_female_speech, _synthesize_server_speech

    if sys.platform == "win32":
        wav = asyncio.run(_synthesize_server_speech("Thank you. I will pass that along."))
        assert wav and len(wav) > 44
        with wave.open(io.BytesIO(wav), "rb") as w:
            sr = w.getframerate()
            samples = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32)
        # Measure median F0 of voiced segments to confirm female Microsoft Zira pitch (>= 160 Hz)
        win, hop = int(sr * 0.04), int(sr * 0.02)
        min_l, max_l = sr // 320, sr // 70
        f0s = []
        for i in range(0, len(samples) - win, hop):
            seg = samples[i:i + win]
            if np.mean(seg * seg) < 2e5:
                continue
            ac = np.correlate(seg, seg, mode="full")[len(seg) - 1:]
            ac /= ac[0] + 1e-9
            sub = ac[min_l:max_l + 1]
            lag = int(np.argmax(sub)) + min_l
            if sub[lag - min_l] > 0.6:
                f0s.append(sr / lag)
        assert f0s and float(np.median(f0s)) >= 160.0

    # Linux fallback must return None rather than falling back to an unspecified/male voice
    monkeypatch.setattr("shutil.which", lambda _name: None)
    assert asyncio.run(_synthesize_linux_female_speech("Hello")) is None
