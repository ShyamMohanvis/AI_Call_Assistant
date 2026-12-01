"""Gemini native audio with text extraction on an independently configured model."""
import asyncio
import json
from functools import cached_property
from time import perf_counter

from google import genai
from google.genai import types

import cloud
from journey import Latency
from voice_language import ENGLISH_ONLY
from .base import (
    EXTRACTION, GEMINI, Provider, TurnResult, history_for, number, setting, speech_policy, validate_draft,
)
from .error_classifier import ProviderError
from .offline_provider import plan


class GeminiProvider(Provider):
    name = GEMINI

    def __init__(self, key):
        self.key = key
        self.live_model = setting("GEMINI_LIVE_MODEL", cloud.GEMINI_LIVE)
        self.text_model = setting("GEMINI_TEXT_MODEL", cloud.GEMINI_TEXT)
        self.deadline = number("AI_RESPONSE_SECONDS", 8, 2, 60)
        self.connect = number("AI_CONNECT_SECONDS", 3, 1, 30)
        self.text_timeout = number("GEMINI_TEXT_RESPONSE_SECONDS", 12, 10, 60)

    @cached_property
    def client(self):
        return genai.Client(api_key=self.key, http_options={
            "timeout": int(self.text_timeout * 1000),
            "retry_options": types.HttpRetryOptions(attempts=1),
        })

    def _native(self, call, supplied, voice, expected):
        def retain_transcription(text):
            if text:
                supplied.text = text
                supplied.audio = None

        return cloud.gemini_turn(
            self.key, history_for(call), audio=supplied.audio if not supplied.text else None,
            text=supplied.text, model=self.live_model, voice=voice or "Kore",
            policy=ENGLISH_ONLY + " " + speech_policy(call, expected),
            transcription_sink=retain_transcription, timeout=self.deadline, connection_s=self.connect,
        )

    def respond(self, call, supplied, voice=None):
        started = perf_counter()
        expected = plan(call, supplied.text)[3] if supplied.text else None
        result = self._native(call, supplied, voice, expected)
        return TurnResult(
            result["caller"], result["reply"], result["audio"],
            Latency(total_s=perf_counter() - started, first_chunk_s=result["first_audio_s"]),
        )

    def extract(self, call):
        transcript = json.dumps([v.text for v in call["turns"] if v.role == "caller"][1:], ensure_ascii=False)
        response = self.client.models.generate_content(
            model=self.text_model, contents=transcript,
            config=types.GenerateContentConfig(system_instruction=EXTRACTION, response_mime_type="application/json",
                                               max_output_tokens=600,
                                               thinking_config=types.ThinkingConfig(thinking_level="LOW")),
        )
        feedback = str(getattr(response.prompt_feedback, "block_reason", "") or "").casefold()
        reasons = " ".join(str(candidate.finish_reason or "") for candidate in response.candidates or []).casefold()
        if any(marker in feedback + reasons for marker in ("safety", "prohibited", "blocklist", "recitation", "model_behavior")):
            raise ProviderError("Safety refusal")
        return validate_draft(response.text)

    def probe_voice(self):
        return {self.live_model: bool(self.client.models.get(model=self.live_model).name)}

    def probe_extraction(self):
        return {self.text_model: bool(self.client.models.get(model=self.text_model).name)}

    def probe(self):
        return self.probe_voice() | self.probe_extraction()

    def recovery_probe(self):
        async def handshake():
            async with genai.Client(api_key=self.key, http_options={"api_version": "v1beta"}).aio as client:
                async with client.live.connect(model=self.live_model, config={"response_modalities": ["AUDIO"]}):
                    return True

        async def bounded():
            return await asyncio.wait_for(handshake(), timeout=self.connect)

        return {self.live_model: asyncio.run(bounded())}
