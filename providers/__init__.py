"""Public provider facade for the Streamlit application and preflight."""
from .base import GEMINI, GROQ, MODES, OFFLINE, PRIORITY, VOICES, key_for, setting
from .error_classifier import friendly_error
from .provider_manager import SIMULATIONS, ProviderManager


def model_probe(provider, key):
    from .gemini_provider import GeminiProvider
    from .groq_provider import GroqProvider

    adapter = GeminiProvider(key) if provider == GEMINI else GroqProvider(key)
    return " · ".join(f"{model}: {'listed' if found else 'unavailable'}" for model, found in adapter.probe().items())
