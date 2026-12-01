"""LiveKit Gemini and Groq session factories and operational error routing."""
import asyncio
import base64
from collections import deque
import logging
import os
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile

import aiohttp
from google.genai.types import AutomaticActivityDetection, Behavior, RealtimeInputConfig
from livekit import rtc
from livekit.agents import (
    APIConnectionError, APIConnectOptions, APIStatusError, APITimeoutError,
    AgentSession, TurnHandlingOptions, llm, tts, utils,
)
from livekit.agents.voice.agent_session import SessionConnectOptions
from livekit.plugins import google, groq, silero
from openai import APIError, APIStatusError as OpenAIStatusError, AsyncOpenAI

from ai_settings import load_ai_settings
from providers.circuit_breaker import CircuitBreaker
from providers.error_classifier import ProviderError, classify, parse_reset_duration
from voice_language import ORPHEUS_ENGLISH, UNRECOGNIZED_SPEECH, WHISPER_LANGUAGE_CHECK, english_voice, gemini_female_voice

LOG = logging.getLogger("voice.provider")
_ORPHEUS_BREAKER = CircuitBreaker(threshold=1, initial=60, maximum=300)
_SHORT_RATE_LIMIT_WAIT_S = 8.0
_TELEMETRY = {
    "Gemini Live": {"last_success": None, "last_error": None, "rate_limited": False},
    "Groq": {"last_success": None, "last_error": None, "rate_limited": False},
}


def provider_telemetry():
    return {
        "Gemini Live": dict(_TELEMETRY["Gemini Live"]),
        "Groq": {**_TELEMETRY["Groq"], "tts_breaker": _ORPHEUS_BREAKER.state},
    }

OPERATIONAL = {
    "Authentication", "Timeout", "Quota exhausted", "Rate limit",
    "Service unavailable", "Disconnected", "Unsupported model",
}


def failure_category(error):
    """Only allow known operational failures to trigger a provider change."""
    queue = deque([error])
    seen = set()
    categories = set()
    while queue:
        exc = queue.popleft()
        if not isinstance(exc, BaseException) or id(exc) in seen:
            continue
        seen.add(id(exc))
        category = classify(exc).category
        categories.add(category)
        if isinstance(exc, APITimeoutError):
            categories.add("Timeout")
        elif isinstance(exc, APIConnectionError):
            categories.add("Disconnected")
        elif isinstance(exc, llm.RealtimeError) and "timed out waiting for generation_created" in str(exc):
            categories.add("Timeout")
        queue.extend((exc.__cause__, exc.__context__, getattr(exc, "error", None)))
        if isinstance(exc, BaseExceptionGroup):
            queue.extend(exc.exceptions)
    if "Safety refusal" in categories or "Invalid input" in categories:
        return "Safety refusal" if "Safety refusal" in categories else "Invalid input"
    return next((category for category in (
        "Authentication", "Unsupported model", "Quota exhausted", "Rate limit",
        "Timeout", "Service unavailable", "Disconnected",
    ) if category in categories), "Internal error")


class EnglishWhisper(groq.STT):
    """Use English STT for text and an independent language check before accepting it."""

    def __init__(self, model):
        self._language_client = AsyncOpenAI(
            api_key=os.environ["GROQ_API_KEY"], base_url="https://api.groq.com/openai/v1", max_retries=0,
        )
        super().__init__(model=model, client=self._language_client, language="en", detect_language=False)

    async def _detect_english(self, buffer):
        # Short utterances ("yeah", "okay", "three") or accented English often trigger
        # low-confidence foreign guesses in unhinted Whisper. Skip the extra API call for
        # brief clips (< 1.2s) and only reject when non-English detection has high confidence.
        combined = rtc.combine_audio_frames(buffer)
        if combined.duration < 1.2:
            return True
        wav = combined.to_wav_bytes()
        for attempt in range(2):
            try:
                response = await self._language_client.audio.transcriptions.create(
                    file=("speech.wav", wav, "audio/wav"),
                    model=WHISPER_LANGUAGE_CHECK, response_format="verbose_json", temperature=0, timeout=4,
                )
                lang = (response.language or "").casefold()
                if not lang or lang == "english" or lang == "en" or lang.startswith("en-"):
                    return True
                segments = getattr(response, "segments", None) or []
                if segments:
                    avg_logprob = max(float(s.get("avg_logprob", -1.0) if isinstance(s, dict) else getattr(s, "avg_logprob", -1.0)) for s in segments)
                    no_speech = min(float(s.get("no_speech_prob", 0.0) if isinstance(s, dict) else getattr(s, "no_speech_prob", 0.0)) for s in segments)
                    if avg_logprob < -0.85 or no_speech > 0.6:
                        return True
                return False
            except OpenAIStatusError as exc:
                if exc.status_code == 429 and attempt == 0:
                    reset_s = _rate_limit_wait(exc.response.headers if exc.response else None)
                    if reset_s is not None and reset_s <= 5.0:
                        await asyncio.sleep(reset_s + 0.15)
                        continue
                raise
            except APIError:
                raise

    async def _recognize_impl(self, buffer, *, language, conn_options):
        event = await super()._recognize_impl(buffer, language=language, conn_options=conn_options)
        if event and hasattr(event, "alternatives") and event.alternatives:
            from voice_language import clean_speech_text
            for alt in event.alternatives:
                if hasattr(alt, "text"):
                    alt.text = clean_speech_text(alt.text)
        return event

    async def aclose(self):
        try:
            await super().aclose()
        finally:
            await self._language_client.close()


def _rate_limit_wait(headers):
    if not headers:
        return None
    remaining_req = headers.get("x-ratelimit-remaining-requests")
    if str(remaining_req).strip() == "0":
        return parse_reset_duration(headers.get("x-ratelimit-reset-requests"))
    for key in ("Retry-After", "x-ratelimit-reset-tokens", "x-ratelimit-reset-requests"):
        if (parsed := parse_reset_duration(headers.get(key))) is not None:
            return parsed
    return None


async def _synthesize_windows_female_speech(text: str) -> bytes | None:
    """Synthesize 16 kHz mono PCM WAV using an explicitly verified English female Windows SAPI voice."""
    with NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
        wav_path = Path(tmp.name)
    env = os.environ.copy()
    env["TTS_TEXT_B64"] = base64.b64encode(text.encode("utf-8")).decode("ascii")
    env["TTS_OUT_PATH"] = str(wav_path)
    script = (
        "Add-Type -AssemblyName System.Speech; "
        "$v = [System.Speech.Synthesis.SpeechSynthesizer]::new(); "
        "$female = $v.GetInstalledVoices() | Where-Object { $_.Enabled -and $_.VoiceInfo.Gender -eq [System.Speech.Synthesis.VoiceGender]::Female -and $_.VoiceInfo.Culture.Name.StartsWith('en', [System.StringComparison]::OrdinalIgnoreCase) }; "
        "$chosen = $female | Where-Object { $_.VoiceInfo.Name -match 'Zira|Aria|Jenny|Hazel|Susan|Catherine|Sonia|Libby' } | Select-Object -First 1; "
        "if (-not $chosen) { $chosen = $female | Select-Object -First 1 }; "
        "if (-not $chosen) { $v.Dispose(); [Console]::Error.WriteLine('No verified English female SAPI voice installed.'); exit 2 }; "
        "$v.SelectVoice($chosen.VoiceInfo.Name); "
        "$fmt = [System.Speech.AudioFormat.SpeechAudioFormatInfo]::new(16000, "
        "[System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, "
        "[System.Speech.AudioFormat.AudioChannel]::Mono); "
        "$v.Rate = 0; $v.SetOutputToWaveFile($env:TTS_OUT_PATH, $fmt); "
        "$t = [System.Text.Encoding]::UTF8.GetString([System.Convert]::FromBase64String($env:TTS_TEXT_B64)); "
        "$v.Speak($t); $v.Dispose()"
    )
    try:
        proc = await asyncio.create_subprocess_exec(
            "powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script,
            env=env, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await asyncio.wait_for(proc.communicate(), timeout=10)
        if proc.returncode != 0 or not wav_path.is_file():
            LOG.warning("Windows female TTS recovery exited with %s: %s", proc.returncode, stderr.decode(errors="replace")[:200])
            return None
        data = wav_path.read_bytes()
        return data if len(data) > 44 else None
    except Exception as exc:
        LOG.warning("Windows female TTS recovery failed: %s", type(exc).__name__)
        return None
    finally:
        wav_path.unlink(missing_ok=True)


async def _synthesize_linux_female_speech(text: str) -> bytes | None:
    """Synthesize 16 kHz mono PCM WAV on Linux only if a verified English female voice is present."""
    import shutil
    import wave
    import io
    import numpy as np

    with NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
        wav_path = Path(tmp.name)
    try:
        cmd = None
        if pico := shutil.which("pico2wave"):
            # SVOX Pico en-US / en-GB is an explicitly female English voice.
            cmd = [pico, "-l", "en-US", "-w", str(wav_path), text]
        elif espeak := (shutil.which("espeak-ng") or shutil.which("espeak")):
            probe = await asyncio.create_subprocess_exec(
                espeak, "--voices=en", stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            )
            out, _ = await asyncio.wait_for(probe.communicate(), timeout=4)
            lines = out.decode(errors="replace").splitlines()
            female_voice = None
            for line in lines[1:]:
                cols = line.split()
                # espeak --voices columns: Pty Language Age/Gender VoiceName File ...
                if len(cols) >= 4 and "F" in cols[2].upper():
                    female_voice = cols[3]
                    break
            if not female_voice:
                LOG.warning("Linux female TTS recovery aborted: no verified English female voice found.")
                return None
            cmd = [espeak, "-v", female_voice, "-w", str(wav_path), text]
        else:
            LOG.warning("Linux female TTS recovery unavailable: no verified female speech engine found.")
            return None

        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await asyncio.wait_for(proc.communicate(), timeout=10)
        if proc.returncode != 0 or not wav_path.is_file():
            LOG.warning("Linux female TTS exited with %s: %s", proc.returncode, stderr.decode(errors="replace")[:200])
            return None
        with wave.open(str(wav_path), "rb") as src:
            sr = src.getframerate()
            ch = src.getnchannels()
            raw = src.readframes(src.getnframes())
        if len(raw) <= 4:
            return None
        if sr == 16000 and ch == 1:
            return wav_path.read_bytes()
        pcm = np.frombuffer(raw, dtype=np.int16).astype(np.float32)
        if ch > 1:
            pcm = pcm.reshape(-1, ch).mean(axis=1)
        if sr != 16000 and len(pcm) > 1:
            new_len = max(1, int(round(len(pcm) * 16000 / sr)))
            pcm = np.interp(np.linspace(0, len(pcm) - 1, new_len), np.arange(len(pcm)), pcm)
        out_buf = io.BytesIO()
        with wave.open(out_buf, "wb") as dst:
            dst.setnchannels(1)
            dst.setsampwidth(2)
            dst.setframerate(16000)
            dst.writeframes(np.clip(pcm, -32768, 32767).astype(np.int16).tobytes())
        return out_buf.getvalue()
    except Exception as exc:
        LOG.warning("Linux female TTS recovery failed: %s", type(exc).__name__)
        return None
    finally:
        wav_path.unlink(missing_ok=True)


async def _synthesize_server_speech(text: str) -> bytes | None:
    """Generate server-side 16 kHz mono PCM WAV using a verified English female voice only."""
    if sys.platform == "win32":
        return await _synthesize_windows_female_speech(text)
    if sys.platform.startswith("linux"):
        return await _synthesize_linux_female_speech(text)
    return None


class ResilientGroqTTS(tts.TTS):
    """Groq Orpheus TTS with rate-limit reset handling, circuit breaker, and server-side speech recovery."""

    def __init__(self, *, model=ORPHEUS_ENGLISH, voice="hannah", api_key=None, breaker=None, http_session=None):
        super().__init__(
            capabilities=tts.TTSCapabilities(streaming=False),
            sample_rate=48000,
            num_channels=1,
        )
        self._model = model
        self._voice = english_voice(voice)
        self._api_key = api_key or os.getenv("GROQ_API_KEY", "")
        self._breaker = breaker or _ORPHEUS_BREAKER
        self._session = http_session
        self.base_url = "https://api.groq.com/openai/v1"

    @property
    def model(self):
        return self._model

    @property
    def provider(self):
        return "Groq"

    @property
    def voice(self):
        return self._voice

    def _ensure_session(self):
        if self._session is None:
            self._session = utils.http_context.http_session()
        return self._session

    def synthesize(self, text, *, conn_options=APIConnectOptions(max_retry=0)):
        return _ResilientGroqStream(tts_impl=self, input_text=text, conn_options=conn_options)


class _ResilientGroqStream(tts.ChunkedStream):
    def __init__(self, *, tts_impl, input_text, conn_options):
        from voice_language import clean_speech_text
        cleaned = clean_speech_text(input_text or "")
        super().__init__(tts=tts_impl, input_text=cleaned, conn_options=conn_options)
        self._impl = tts_impl

    async def _request_orpheus(self):
        url = f"{self._impl.base_url}/audio/speech"
        headers = {"Authorization": f"Bearer {self._impl._api_key}", "Content-Type": "application/json"}
        payload = {"model": self._impl.model, "voice": self._impl.voice, "input": self._input_text, "response_format": "wav"}
        async with self._impl._ensure_session().post(
            url, headers=headers, json=payload,
            timeout=aiohttp.ClientTimeout(total=20, sock_connect=self._conn_options.timeout),
        ) as resp:
            body = await resp.read()
            return resp.status, resp.headers, resp.content_type or "", body

    async def _emit_server_recovery(self, output_emitter, reason):
        LOG.info("Using server-side speech recovery (%s)", reason)
        wav_bytes = await _synthesize_server_speech(self._input_text)
        if not wav_bytes:
            raise APIConnectionError(f"Groq speech unavailable ({reason})")
        output_emitter.initialize(
            request_id=utils.shortuuid(), sample_rate=16000, num_channels=1, mime_type="audio/wav",
        )
        output_emitter.push(wav_bytes)
        output_emitter.flush()

    async def _run(self, output_emitter: tts.AudioEmitter) -> None:
        if not (self._input_text or "").strip():
            return
        breaker = self._impl._breaker
        if breaker.state == "OPEN":
            await self._emit_server_recovery(output_emitter, "breaker open")
            return
        last_reason = "unavailable"
        for attempt in range(2):
            try:
                status, headers, content_type, body = await self._request_orpheus()
            except asyncio.TimeoutError:
                breaker.failure(ProviderError("Timeout"))
                last_reason = "timeout"
                break
            except aiohttp.ClientError:
                breaker.failure(ProviderError("Disconnected"))
                last_reason = "disconnected"
                break
            if status == 200 and content_type.startswith("audio"):
                breaker.success()
                output_emitter.initialize(
                    request_id=utils.shortuuid(), sample_rate=48000, num_channels=1, mime_type="audio/wav",
                )
                output_emitter.push(body)
                output_emitter.flush()
                return
            if status == 429:
                wait_s = _rate_limit_wait(headers)
                remaining_req = str(headers.get("x-ratelimit-remaining-requests", "")).strip()
                if attempt == 0 and remaining_req != "0" and wait_s is not None and wait_s <= _SHORT_RATE_LIMIT_WAIT_S:
                    LOG.info("Groq speech rate-limited; waiting %.2fs for reset", wait_s + 0.15)
                    await asyncio.sleep(wait_s + 0.15)
                    continue
                breaker.failure(ProviderError("Rate limit", retry_after=wait_s))
                last_reason = "rate limit"
                break
            category = "Unsupported model" if status in (400, 404) else "Authentication" if status in (401, 403) else "Service unavailable"
            breaker.failure(ProviderError(category))
            last_reason = f"HTTP {status}"
            break
        await self._emit_server_recovery(output_emitter, last_reason)


def create_session(provider, vad=None, settings=None):
    cfg = settings or load_ai_settings()
    if provider == "Gemini Live":
        key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
        return AgentSession(
            # Native audio infers the language and rejects an explicit language code.
            # MessageTaker applies the English instruction and checks output before playout.
            llm=google.realtime.RealtimeModel(
                api_key=key, model=cfg.get("gemini_live_model") or os.getenv("GEMINI_LIVE_MODEL", "gemini-3.8-live"),
                voice=gemini_female_voice(cfg.get("gemini_voice") or os.getenv("GEMINI_LIVE_VOICE", "Kore")),
                api_version=os.getenv("GEMINI_LIVE_API_VERSION", "v1beta"),
                tool_behavior=Behavior.BLOCKING,
                realtime_input_config=RealtimeInputConfig(
                    automatic_activity_detection=AutomaticActivityDetection(
                        silence_duration_ms=900, prefix_padding_ms=300,
                    ),
                ),
            ),
            max_tool_steps=3,
        )
    return AgentSession(
        stt=EnglishWhisper(cfg.get("groq_stt_model") or os.getenv("GROQ_STT_MODEL", "whisper-large-v3-turbo")),
        llm=groq.LLM(model=cfg.get("groq_llm_model") or os.getenv("GROQ_LLM_MODEL", "openai/gpt-oss-20b"),
                     max_retries=0, parallel_tool_calls=False, max_completion_tokens=500),
        tts=ResilientGroqTTS(model=cfg.get("groq_tts_model") or ORPHEUS_ENGLISH,
                             voice=english_voice(cfg.get("groq_voice") or os.getenv("GROQ_TTS_VOICE"))),
        vad=vad or silero.VAD.load(),
        conn_options=SessionConnectOptions(tts_conn_options=APIConnectOptions(max_retry=0)),
        turn_handling=TurnHandlingOptions(
            turn_detection="vad",
            endpointing={"min_delay": 0.85, "max_delay": 2.8},
            interruption={"mode": "vad", "min_duration": 0.4},
        ),
        max_tool_steps=3,
    )
