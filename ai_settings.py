"""Persistent runtime configuration for AI Service Management (Gemini, Groq, routing mode)."""
import json
import os
from pathlib import Path

from voice_config import ROOT
from voice_language import english_voice, gemini_female_voice

SETTINGS_PATH = ROOT / "data" / "ai_service_settings.json"
ROUTING_MODES = (
    "Gemini primary, Groq backup",
    "Groq primary, Gemini backup",
    "Gemini only",
    "Groq only",
    "Both disabled (Offline demonstration)",
)
DEFAULTS = {
    "gemini_enabled": True,
    "groq_enabled": True,
    "routing_mode": "Gemini primary, Groq backup",
    "gemini_live_model": "gemini-3.8-live",
    "gemini_voice": "Kore",
    "groq_stt_model": "whisper-large-v3-turbo",
    "groq_llm_model": "openai/gpt-oss-20b",
    "groq_tts_model": "canopylabs/orpheus-v1-english",
    "groq_voice": "hannah",
}


def _normalize_routing(data):
    data["gemini_voice"] = gemini_female_voice(data.get("gemini_voice"))
    data["groq_voice"] = english_voice(data.get("groq_voice"))
    if not data["gemini_enabled"] and not data["groq_enabled"]:
        data["routing_mode"] = "Both disabled (Offline demonstration)"
    elif not data["gemini_enabled"] and data["routing_mode"] in ("Gemini primary, Groq backup", "Gemini only"):
        data["routing_mode"] = "Groq only"
    elif not data["groq_enabled"] and data["routing_mode"] in ("Groq primary, Gemini backup", "Groq only"):
        data["routing_mode"] = "Gemini only"
    return data


def load_ai_settings(path=None):
    target = Path(path or SETTINGS_PATH)
    data = dict(DEFAULTS)
    data["gemini_live_model"] = os.getenv("GEMINI_LIVE_MODEL", data["gemini_live_model"])
    data["gemini_voice"] = os.getenv("GEMINI_LIVE_VOICE", data["gemini_voice"])
    data["groq_stt_model"] = os.getenv("GROQ_STT_MODEL", data["groq_stt_model"])
    data["groq_llm_model"] = os.getenv("GROQ_LLM_MODEL", data["groq_llm_model"])
    data["groq_tts_model"] = os.getenv("GROQ_TTS_MODEL", data["groq_tts_model"])
    data["groq_voice"] = os.getenv("GROQ_TTS_VOICE", data["groq_voice"])
    if target.is_file():
        try:
            saved = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                for key in DEFAULTS:
                    if key in saved:
                        data[key] = saved[key]
        except (OSError, ValueError):
            pass
    return _normalize_routing(data)


def save_ai_settings(updates, path=None):
    target = Path(path or SETTINGS_PATH)
    target.parent.mkdir(parents=True, exist_ok=True)
    current = load_ai_settings(target)
    current.update({k: v for k, v in updates.items() if k in DEFAULTS})
    _normalize_routing(current)
    target.write_text(json.dumps(current, indent=2), encoding="utf-8")
    os.environ["GEMINI_LIVE_MODEL"] = str(current["gemini_live_model"])
    os.environ["GEMINI_LIVE_VOICE"] = str(current["gemini_voice"])
    os.environ["GROQ_STT_MODEL"] = str(current["groq_stt_model"])
    os.environ["GROQ_LLM_MODEL"] = str(current["groq_llm_model"])
    os.environ["GROQ_TTS_MODEL"] = str(current["groq_tts_model"])
    os.environ["GROQ_TTS_VOICE"] = str(current["groq_voice"])
    return current


def mask_key(value):
    text = (value or "").strip()
    if not text:
        return "Not configured"
    if len(text) <= 6:
        return "Configured (••••)"
    return f"Configured (••••{text[-4:]})"


def save_api_key(env_name, new_key, env_path=None):
    cleaned = (new_key or "").strip()
    if not cleaned:
        raise ValueError("API key cannot be empty.")
    os.environ[env_name] = cleaned
    target = Path(env_path or (ROOT / ".env"))
    lines = target.read_text(encoding="utf-8").splitlines() if target.is_file() else []
    updated = False
    out = []
    for line in lines:
        if line.startswith(f"{env_name}="):
            out.append(f"{env_name}={cleaned}")
            updated = True
        else:
            out.append(line)
    if not updated:
        out.append(f"{env_name}={cleaned}")
    target.write_text("\n".join(out) + "\n", encoding="utf-8")


def resolve_voice_order(settings=None, requested_start=None):
    """Return ordered list of allowed live voice providers for the next call."""
    cfg = settings or load_ai_settings()
    gemini_ok = bool(cfg["gemini_enabled"] and (os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")))
    groq_ok = bool(cfg["groq_enabled"] and os.getenv("GROQ_API_KEY"))
    mode = cfg["routing_mode"]

    if mode == "Both disabled (Offline demonstration)":
        return []
    if mode == "Gemini only":
        return ["Gemini Live"] if gemini_ok else []
    if mode == "Groq only":
        return ["Groq"] if groq_ok else []
    if mode == "Groq primary, Gemini backup":
        order = []
        if groq_ok:
            order.append("Groq")
        if gemini_ok:
            order.append("Gemini Live")
        return order
    # Default: Gemini primary, Groq backup
    if requested_start == "Groq" and groq_ok:
        return ["Groq", "Gemini Live"] if gemini_ok else ["Groq"]
    order = []
    if gemini_ok:
        order.append("Gemini Live")
    if groq_ok:
        order.append("Groq")
    return order
