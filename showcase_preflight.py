"""Check the installed showcase and optionally verify configured provider access."""
import argparse
import asyncio
from io import BytesIO
import wave
import os
from tempfile import TemporaryDirectory
from pathlib import Path
from urllib.parse import urlsplit

import requests
from google import genai
from google.genai import types
from fastapi.testclient import TestClient

from showcase_api import create_app
from showcase_config import local_origin, remote_origin, validate_origins
from voice_config import load_settings
from voice_language import ORPHEUS_ENGLISH, WHISPER_LANGUAGE_CHECK, english_voice


async def check_gemini(key):
    model = os.getenv("GEMINI_LIVE_MODEL", "gemini-3.8-live")
    async with asyncio.timeout(15), genai.Client(api_key=key, http_options=types.HttpOptions(api_version=os.getenv('GEMINI_LIVE_API_VERSION', 'v1beta'))).aio as client:
        async with client.live.connect(model=model, config=types.LiveConnectConfig(response_modalities=["AUDIO"])):
            return


def check_groq(key, speech):
    base = "https://api.groq.com/openai/v1"
    headers = {"Authorization": f"Bearer {key}"}
    models = dict.fromkeys((
        os.getenv("GROQ_STT_MODEL", "whisper-large-v3-turbo"),
        WHISPER_LANGUAGE_CHECK,
        os.getenv("GROQ_LLM_MODEL", "openai/gpt-oss-20b"),
        ORPHEUS_ENGLISH,
    ))
    response = requests.get(f"{base}/models", headers=headers, timeout=12)
    if not response.ok:
        print(f"Groq model catalogue: HTTP {response.status_code}")
        return False
    known = {item.get("id") for item in response.json().get("data", [])}
    failures = False
    for model in models:
        print(f"Groq {model}: {'visible to this account' if model in known else 'missing from the account catalogue'}")
        failures |= model not in known
    if speech:
        response = requests.post(f"{base}/audio/speech", headers=headers, timeout=20, json={
            "model": ORPHEUS_ENGLISH, "voice": english_voice(os.getenv("GROQ_TTS_VOICE")),
            "input": "The voice rehearsal is ready.", "response_format": "wav",
        })
        ready = False
        if response.ok:
            try:
                with wave.open(BytesIO(response.content), "rb") as wav:
                    # Groq streams a WAV with a placeholder RIFF size. Read actual PCM bytes.
                    pcm = wav.readframes(wav.getframerate() * 30)
                    ready = bool(pcm and wav.getnchannels() and wav.getsampwidth())
                    if ready:
                        seconds = len(pcm) / (wav.getframerate() * wav.getnchannels() * wav.getsampwidth())
                        print(f"Groq WAV contains {seconds:.2f} s of PCM audio")
            except (wave.Error, EOFError, ZeroDivisionError):
                pass
        print(f"Groq hosted speech: {'WAV returned; listen in a call' if ready else f'unavailable (HTTP {response.status_code})'}")
        if not ready:
            try:
                code = response.json().get("error", {}).get("code")
            except ValueError:
                code = None
            if code == "model_terms_required":
                print("Groq organization administrator must accept Orpheus terms in Groq Console.")
            elif response.status_code == 429:
                reset = response.headers.get("Retry-After") or response.headers.get("x-ratelimit-reset-tokens") or response.headers.get("x-ratelimit-reset-requests")
                rem = response.headers.get("x-ratelimit-remaining-requests")
                print(f"Groq rate limit details: remaining_requests={rem}, reset={reset}")
        failures |= not ready
    return not failures


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--online", action="store_true", help="Verify Gemini Live handshake and Groq model access")
    parser.add_argument("--speech", action="store_true", help="Also request a short Groq hosted WAV")
    args = parser.parse_args()
    load_settings()
    validate_origins()
    with TemporaryDirectory() as directory:
        client = TestClient(create_app(Path(directory) / "showcase.sqlite"), base_url=local_origin())
        assert client.get("/health").status_code == 200
        assert client.get("/api/snapshot").status_code == 401
    print("PASS: FastAPI, SQLite and unauthenticated request guard")
    print("Mobile HTTPS origin: configured" if remote_origin() else "Mobile HTTPS origin: missing; loopback rehearsal only")
    media_url = urlsplit(os.getenv("VOICE_BROWSER_LIVEKIT_URL") or os.getenv("LIVEKIT_URL", ""))
    print("LiveKit: configured" if media_url.hostname else "LiveKit: missing; set credentials or use --local-livekit")
    gemini = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
    groq = os.getenv("GROQ_API_KEY")
    problems = not gemini or not groq
    print("Gemini key: configured" if gemini else "Gemini key: missing")
    print("Groq key: configured" if groq else "Groq key: missing")
    if args.online or args.speech:
        if gemini:
            try:
                asyncio.run(check_gemini(gemini))
                print("Gemini Live: authenticated audio session handshake passed")
            except Exception as exc:
                print(f"Gemini Live handshake unavailable ({type(exc).__name__})")
                problems = True
        if groq:
            try:
                problems |= not check_groq(groq, args.speech)
            except requests.RequestException as exc:
                print(f"Groq account probe unavailable ({type(exc).__name__})")
                problems = True
    if problems:
        raise SystemExit(2)


if __name__ == "__main__":
    main()
