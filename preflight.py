"""Offline environment check with optional authenticated model catalogue requests."""
import argparse
from pathlib import Path
from tempfile import TemporaryDirectory
import wave

from google.genai import types
from streamlit.testing.v1 import AppTest

from providers import PRIORITY, friendly_error, key_for, model_probe
from repository import SQLiteRepository

ROOT = Path(__file__).parent


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--online", action="store_true", help="Check configured provider model catalogues.")
    args = parser.parse_args()
    result = AppTest.from_file(str(ROOT / "app.py"), default_timeout=20).run()
    if result.exception:
        raise SystemExit("Streamlit preflight failed. Run the app locally and inspect the workspace.")
    with TemporaryDirectory() as directory:
        assert not SQLiteRepository(Path(directory) / "preflight.sqlite3").calls()
    with wave.open(str(ROOT / "assets" / "greeting.wav")) as greeting:
        assert greeting.getnframes() > 0
    types.LiveConnectConfig(response_modalities=["AUDIO"], input_audio_transcription={},
                            output_audio_transcription={}, speech_config={
                                "voice_config": {"prebuilt_voice_config": {"voice_name": "Kore"}},
                            })
    print("PASS: Streamlit startup, SQLite, bundled WAV and Gemini SDK configuration")
    for mode in PRIORITY:
        key = key_for(mode)
        if args.online and key:
            try:
                print(f"{mode}: {model_probe(mode, key)}")
            except Exception as exc:
                print(f"{mode}: {friendly_error(exc)}")
        else:
            print(f"{mode}: {'configured; model access unchecked' if key else 'API key missing'}")
    print("Use System health to record microphone audio and listen to playback on the presentation device.")


if __name__ == "__main__":
    main()
