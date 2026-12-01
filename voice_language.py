"""Shared language policy for live voice and hosted message taking."""
import re
import unicodedata

ENGLISH_ONLY = (
    "You are a professional Personal Call Assistant for subscribers in Ghana. "
    "You must always speak natural, fluent English. Never respond in Hindi or any other language, "
    "regardless of the caller's accent, input language, location or previous conversation. "
    "If you cannot understand the caller, politely ask them to repeat their message in English."
)
REPEAT_IN_ENGLISH = "Sorry, could you repeat your message in English?"
UNRECOGNIZED_SPEECH = "[speech not understood]"
ORPHEUS_ENGLISH = "canopylabs/orpheus-v1-english"
WHISPER_LANGUAGE_CHECK = "whisper-large-v3"
FEMALE_GEMINI_VOICES = ("Kore", "Aoede", "Leda", "Zephyr")
FEMALE_GROQ_VOICES = ("hannah", "autumn", "diana")
ENGLISH_VOICES = frozenset(FEMALE_GROQ_VOICES)

# English-mode recognition sometimes transliterates Hindi instead of rejecting it.
# Use phrases instead of single name-like words to avoid rejecting Ghanaian names.
ROMANIZED_HINDI = re.compile(
    r"\b(?:mujh[ea]y?\s+(?:hindi|jawab|javaab|bata\w*)|"
    r"hindi\s+(?:mein|main|me|may|men)(?:\s|$)|"
    r"kya\s+(?:aap|ap|tum)\b|aap\s+kais[ei]\b|"
    r"(?:jawab|javaab)\s+d(?:i+j|eej|ij|eeji|iji)\w*)",
    re.IGNORECASE,
)

NOISE_PATTERNS = re.compile(
    r"\[(?:blank_audio|silence|pause|music|laughter|applause|sigh|cough|groan|throat-clearing|no speech|speech not understood)\]|"
    r"\((?:pause|clears throat|sigh|laughter|cough)\)|"
    r"\*(?:pause|clears throat|sigh|laughter)\*|"
    r"<\|nospeech\|>|<\|\d+\.\d+\|>",
    re.IGNORECASE,
)


def clean_speech_text(text: str) -> str:
    """Strip internal pause and transcription noise markers without affecting words."""
    cleaned = NOISE_PATTERNS.sub(" ", text or "")
    return re.sub(r"\s+", " ", cleaned).strip()


def english_voice(value):
    voice = (value or "").strip().lower()
    return voice if voice in ENGLISH_VOICES else "hannah"


def gemini_female_voice(value):
    text = (value or "").strip()
    for candidate in FEMALE_GEMINI_VOICES:
        if candidate.casefold() == text.casefold():
            return candidate
    return "Kore"


def passes_language_guard(text):
    """Screen foreign script and common Hindi transliterations without altering names."""
    cleaned = clean_speech_text(text)
    if not cleaned or cleaned == UNRECOGNIZED_SPEECH:
        return False
    return not ROMANIZED_HINDI.search(cleaned) and all(
        not char.isalpha() or unicodedata.name(char, "").startswith("LATIN ")
        for char in unicodedata.normalize("NFC", cleaned)
    )
