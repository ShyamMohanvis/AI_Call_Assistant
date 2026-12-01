"""Normalize exceptions to fixed categories. Raw provider content is never displayed."""
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
import re
from socket import gaierror

import httpx
import requests
from pydantic import ValidationError
from websockets.exceptions import ConnectionClosed

MESSAGES = {
    "Authentication": "The provider refused access. Check credentials and model permissions.",
    "Quota exhausted": "The provider quota is exhausted.",
    "Rate limit": "Provider rate limit reached.",
    "Timeout": "The provider timed out.",
    "Service unavailable": "The provider service is unavailable.",
    "Disconnected": "The provider connection was interrupted.",
    "Unsupported model": "The configured provider model is unavailable.",
    "Malformed response": "The provider returned an incomplete or invalid response.",
    "Invalid input": "Record clear speech or type a shorter reply, then try again.",
    "Safety refusal": "The provider declined this request. It was not sent to another provider.",
    "Internal error": "This request could not be processed.",
}
STOP = {"Safety refusal", "Invalid input", "Internal error"}
IMMEDIATE_OPEN = {"Authentication", "Quota exhausted", "Rate limit", "Unsupported model"}
RETRYABLE = {"Timeout", "Service unavailable", "Disconnected", "Malformed response"}


class ProviderError(RuntimeError):
    def __init__(self, category, retry_after=None):
        super().__init__(category)
        self.category = category
        self.retry_after = retry_after


_DURATION_PART = re.compile(r"(\d+(?:\.\d+)?)(ms|h|m|s)")


def parse_reset_duration(value):
    """Parse HTTP-date, seconds, or Go-style durations (e.g. '250ms', '1m30s') into seconds."""
    if isinstance(value, (int, float)):
        return max(0.0, float(value))
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    try:
        return max(0.0, float(text))
    except ValueError:
        pass
    parts = _DURATION_PART.findall(text.lower())
    if parts and "".join(num + unit for num, unit in parts) == text.lower():
        scale = {"ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0}
        return sum(float(num) * scale[unit] for num, unit in parts)
    try:
        return max(0.0, (parsedate_to_datetime(text) - datetime.now(UTC)).total_seconds())
    except (TypeError, ValueError, OverflowError):
        return None


def _header(headers, name):
    if not headers:
        return None
    target = name.casefold()
    for key, value in headers.items():
        if str(key).casefold() == target:
            return value
    return None


def _retry_after(headers):
    if not headers:
        return None
    for key in ("Retry-After", "x-ratelimit-reset-tokens", "x-ratelimit-reset-requests"):
        if (parsed := parse_reset_duration(_header(headers, key))) is not None:
            return parsed
    return None


def classify(exc):
    if isinstance(exc, ProviderError):
        return exc
    response = getattr(exc, "response", None)
    sdk_code = None if isinstance(exc, ConnectionClosed) else getattr(exc, "code", None)
    status = next((v for v in (getattr(exc, "status_code", None), getattr(exc, "http_status", None),
                              sdk_code, getattr(response, "status_code", None))
                   if isinstance(v, int)), None)
    headers = getattr(exc, "headers", None) or getattr(response, "headers", None)
    retry = _retry_after(headers)
    hint = getattr(exc, "retry_after_hint", None)
    if retry is None and hint:
        retry = _retry_after({"Retry-After": hint})
    if retry is None and isinstance(getattr(exc, "body", None), dict):
        root = exc.body.get("error", exc.body)
        for detail in root.get("details", []) if isinstance(root, dict) else []:
            if isinstance(detail, dict) and str(detail.get("retryDelay", "")).endswith("s"):
                retry = _retry_after({"Retry-After": str(detail["retryDelay"])[:-1]})
                break
    received = getattr(exc, "rcvd", None)
    web_code = getattr(received, "code", None)
    # Only inspect these strings server-side. Return fixed categories.
    detail = " ".join(str(value or "") for value in (
        getattr(exc, "provider_code", ""), getattr(exc, "message", ""), getattr(exc, "status", ""),
        getattr(received, "reason", ""), getattr(exc, "body", ""),
    )).casefold()
    if any(token in detail for token in ("content_filter", "prohibited_content", "safety", "moderation",
                                          "blocklist", "recitation", "prompt_blocked", "content policy",
                                          "model_behavior")):
        return ProviderError("Safety refusal")
    if status == 402 or any(token in detail for token in ("insufficient_quota", "quota_exceeded", "quota exhausted", "billing hard limit")):
        return ProviderError("Quota exhausted", retry)
    if status in {401, 403} or any(token in detail for token in ("api_key_invalid", "invalid api key", "api key not valid",
                                                                     "unauthenticated", "permission_denied")):
        return ProviderError("Authentication", retry)
    if status == 429 or web_code in {1013, 1008} and "rate limit" in detail:
        return ProviderError("Rate limit", retry)
    if web_code == 1013:
        return ProviderError("Service unavailable", retry)
    if status == 404 or any(token in detail for token in ("model_not_found", "model_decommissioned", "model_terms_required", "model is not supported",
                                                             "not supported for bidigeneratecontent", "unsupported model")):
        return ProviderError("Unsupported model")
    if web_code == 1008:
        return ProviderError("Safety refusal")
    if status in {408, 504} or isinstance(exc, (TimeoutError, requests.exceptions.Timeout, httpx.TimeoutException)):
        return ProviderError("Timeout", retry)
    if status in {500, 502, 503} or web_code in {1011, 1012}:
        return ProviderError("Service unavailable", retry)
    if isinstance(exc, (requests.exceptions.ConnectionError, ConnectionError, ConnectionClosed, httpx.TransportError, gaierror)):
        return ProviderError("Disconnected", retry)
    if ("tool_use_failed" in detail or "json_validate_failed" in detail or
            isinstance(exc, (ValidationError, KeyError, IndexError, AttributeError))):
        return ProviderError("Malformed response")
    if isinstance(exc, ValueError) or status in {400, 413, 415, 422}:
        return ProviderError("Invalid input")
    from cloud import CloudError
    return ProviderError("Malformed response" if isinstance(exc, CloudError) else "Internal error")


def reject_spoken_refusal(text):
    normalized = text.casefold().replace("’", "'").lstrip()
    if normalized.startswith(("i can't help with", "i cannot help with", "i can't assist with",
                              "i cannot assist with", "i'm sorry, but i can't", "i’m unable to comply",
                              "i'm unable to comply")):
        raise ProviderError("Safety refusal")


def friendly_error(exc):
    return MESSAGES[classify(exc).category]
