"""Shared configuration for the local Streamlit, token and agent processes."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent
AGENT_NAME = "mtn-message-assistant"
DEFAULT_DB = ROOT / "data" / "client_demo.sqlite3"


def load_settings(override=False):
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env", override=override)


def db_path():
    return Path(os.getenv("VOICE_DB_PATH") or DEFAULT_DB).expanduser().resolve()


def voice_enabled():
    return os.getenv("VOICE_MODE") == "1"


def web_settings():
    return (
        os.getenv("VOICE_WEB_ORIGIN", "http://127.0.0.1:8765"),
        os.getenv("VOICE_APP_ORIGIN", "http://127.0.0.1:8501"),
    )
