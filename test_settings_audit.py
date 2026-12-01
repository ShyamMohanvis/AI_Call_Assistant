"""Regression tests for operator settings, role isolation, fresh demo reset, and credential masking."""
from time import time
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from ai_settings import load_ai_settings, resolve_voice_order, save_ai_settings, save_api_key
from cryptography import x509
from dotenv import dotenv_values
from journey import Draft
from lan_tls import detect_lan_ip, ensure_lan_certificates
from showcase_api import create_app
from showcase_store import ShowcaseStore
from voice_config import load_settings
from voice_state import CONSENT_PROMPT, VoiceCall

LOCAL = "http://127.0.0.1:8770"


@pytest.fixture
def env_sandbox(tmp_path, monkeypatch):
    monkeypatch.setenv("SHOWCASE_LOCAL_ORIGIN", LOCAL)
    monkeypatch.delenv("SHOWCASE_PUBLIC_ORIGIN", raising=False)
    monkeypatch.setenv("LIVEKIT_URL", "ws://127.0.0.1:7880")
    monkeypatch.delenv("VOICE_BROWSER_LIVEKIT_URL", raising=False)
    monkeypatch.setenv("LIVEKIT_API_KEY", "testkey")
    monkeypatch.setenv("LIVEKIT_API_SECRET", "z" * 48)
    monkeypatch.setenv("VOICE_REHEARSAL", "1")
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaSyTestSecretKey12345678")
    monkeypatch.setenv("GROQ_API_KEY", "gsk_TestSecretKey87654321")
    settings_file = tmp_path / "ai_service_settings.json"
    monkeypatch.setattr("ai_settings.SETTINGS_PATH", settings_file)
    db = tmp_path / "showcase.sqlite3"
    store = ShowcaseStore(db)
    return TestClient(create_app(db), base_url=LOCAL), store, settings_file


def _headers(token):
    return {"Authorization": "Bearer " + token}


def _mutate(client, path, body=None, *, method="POST", token=None):
    headers = {"Origin": LOCAL}
    if token:
        headers["Authorization"] = "Bearer " + token
    return client.request(method, path, json=body, headers=headers)


def _grant(client, store, role, subscriber="pilot-001"):
    ticket, _ = store.issue(role, subscriber, "delivery")
    return _mutate(client, "/api/exchange", {"ticket": ticket}).json()["token"]


def test_operator_settings_strict_role_isolation_and_key_masking(env_sandbox):
    client, store, _ = env_sandbox
    operator = _grant(client, store, "operator")
    caller = _grant(client, store, "caller")
    subscriber = _grant(client, store, "subscriber")

    # Caller and subscriber must be rejected from all operator settings/admin routes
    for token in (caller, subscriber):
        assert client.get("/api/operator/settings", headers=_headers(token)).status_code == 403
        assert _mutate(client, "/api/operator/settings/ai", {"gemini_enabled": False}, token=token).status_code == 403
        assert client.get("/api/operator/advanced", headers=_headers(token)).status_code == 403

    # Operator gets masked credentials only, never raw secrets
    res = client.get("/api/operator/settings", headers=_headers(operator))
    assert res.status_code == 200
    payload = res.json()
    raw_json = res.text
    assert "AIzaSyTestSecretKey" not in raw_json
    assert "gsk_TestSecretKey" not in raw_json
    assert "5678" in payload["ai"]["gemini_key_status"]
    assert "4321" in payload["ai"]["groq_key_status"]
    assert payload["network"]["mobileReady"] is False
    assert "127.0.0.1" in payload["network"]["modeLabel"]
    adv = client.get("/api/operator/advanced", headers=_headers(operator))
    assert adv.status_code == 200
    assert "metrics" in adv.json()


def test_operator_ai_and_subscriber_settings_persist_and_reset_preserves_history(env_sandbox):
    client, store, settings_file = env_sandbox
    operator = _grant(client, store, "operator")

    # Save AI routing & toggles
    res = _mutate(client, "/api/operator/settings/ai", {
        "gemini_enabled": False,
        "groq_enabled": True,
        "routing_mode": "Groq only",
        "groq_voice": "diana",
    }, token=operator)
    assert res.status_code == 200
    reloaded = load_ai_settings(settings_file)
    assert reloaded["gemini_enabled"] is False
    assert reloaded["routing_mode"] == "Groq only"
    assert reloaded["groq_voice"] == "diana"

    # Reject male voices on backend validation
    assert _mutate(client, "/api/operator/settings/ai", {"groq_voice": "daniel"}, token=operator).status_code == 422
    assert _mutate(client, "/api/operator/settings/ai", {"gemini_voice": "Puck"}, token=operator).status_code == 422

    # Save subscriber preferences
    sub_res = _mutate(client, "/api/operator/settings/subscriber", {
        "subscriber_id": "pilot-001",
        "preferences": {
            "enabled": True,
            "greeting": "Hello, Akua is away right now.",
            "forwarding": ["No answer"],
            "notifications": True,
            "retention": 7,
        },
    }, token=operator)
    assert sub_res.status_code == 200
    assert store.repo.preferences("pilot-001")["greeting"] == "Hello, Akua is away right now."

    # Record a confirmed call
    call = VoiceCall(uuid4().hex, "pilot-001", "No answer", True, require_consent=False)
    call.assistant(call.opening, False)
    call.caller("Delivery at two.")
    rb = call.remember(Draft(name="Ama", summary="Delivery at 2 PM"), True)
    call.assistant(rb, False)
    call.caller("Ya ya")
    log = call.log()
    store.repo.finish(log, call.message(log))
    store.publish({"id": call.id, "subscriber": "pilot-001", "active": False, "observed": time()})

    # Reset current conversation preserves historical inbox messages
    conv_reset = _mutate(client, "/api/operator/demo/reset", {"scope": "conversation"}, token=operator)
    assert conv_reset.status_code == 200
    assert len(store.repo.messages("pilot-001")) == 1
    assert store.live("pilot-001") is None

    # Clearing fictional history requires explicit confirm=True and preserves subscriber preferences
    no_confirm = _mutate(client, "/api/operator/demo/reset", {"scope": "fictional_history"}, token=operator)
    assert no_confirm.status_code == 400
    confirmed_clear = _mutate(client, "/api/operator/demo/reset", {"scope": "fictional_history", "confirm": True}, token=operator)
    assert confirmed_clear.status_code == 200
    assert store.repo.messages("pilot-001") == []
    assert store.repo.preferences("pilot-001")["greeting"] == "Hello, Akua is away right now."


def test_api_key_replacement_persists_and_disabled_apis_never_receive_requests(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text("GEMINI_API_KEY=AIzaOldKey0000\nGROQ_API_KEY=gsk_OldKey0000\n", encoding="utf-8")
    settings_file = tmp_path / "ai_service_settings.json"
    monkeypatch.setattr("ai_settings.SETTINGS_PATH", settings_file)
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaOldKey0000")
    monkeypatch.setenv("GROQ_API_KEY", "gsk_OldKey0000")

    save_api_key("GEMINI_API_KEY", "AIzaNewKey9876", env_path=env_file)
    save_api_key("GROQ_API_KEY", "gsk_NewKey5432", env_path=env_file)

    # Simulate a complete restart: clear process env and reload from disk
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    reloaded_env = dotenv_values(env_file)
    assert reloaded_env["GEMINI_API_KEY"] == "AIzaNewKey9876"
    assert reloaded_env["GROQ_API_KEY"] == "gsk_NewKey5432"
    monkeypatch.setenv("GEMINI_API_KEY", reloaded_env["GEMINI_API_KEY"])
    monkeypatch.setenv("GROQ_API_KEY", reloaded_env["GROQ_API_KEY"])

    # Disable Gemini -> only Groq allowed
    cfg_groq_only = save_ai_settings({"gemini_enabled": False, "groq_enabled": True, "routing_mode": "Gemini primary, Groq backup"}, path=settings_file)
    assert resolve_voice_order(cfg_groq_only) == ["Groq"]

    # Disable Groq -> only Gemini Live allowed
    cfg_gemini_only = save_ai_settings({"gemini_enabled": True, "groq_enabled": False, "routing_mode": "Groq primary, Gemini backup"}, path=settings_file)
    assert resolve_voice_order(cfg_gemini_only) == ["Gemini Live"]

    # Both disabled -> empty order, zero provider calls
    cfg_offline = save_ai_settings({"gemini_enabled": False, "groq_enabled": False}, path=settings_file)
    assert resolve_voice_order(cfg_offline) == []


def test_lan_certificates_ca_endpoint_and_readiness_indicators(tmp_path, monkeypatch):
    certs_dir = tmp_path / "certs"
    ca_path, srv_cert_path, srv_key_path = ensure_lan_certificates("192.168.50.10", cert_dir=certs_dir)
    assert ca_path.is_file() and srv_cert_path.is_file() and srv_key_path.is_file()

    srv_cert = x509.load_pem_x509_certificate(srv_cert_path.read_bytes())
    san = srv_cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    ips = {str(addr) for addr in san.get_values_for_type(x509.IPAddress)}
    dns = san.get_values_for_type(x509.DNSName)
    assert {"192.168.50.10", "127.0.0.1"}.issubset(ips)
    assert "localhost" in dns

    # Configure mobile HTTPS/WSS mode in isolated sandbox
    monkeypatch.setenv("SHOWCASE_LOCAL_ORIGIN", LOCAL)
    monkeypatch.setenv("SHOWCASE_PUBLIC_ORIGIN", "https://192.168.50.10:8771")
    monkeypatch.setenv("LIVEKIT_URL", "ws://127.0.0.1:7880")
    monkeypatch.setenv("VOICE_BROWSER_LIVEKIT_URL", "wss://192.168.50.10:8771")
    monkeypatch.setenv("LIVEKIT_API_KEY", "testkey")
    monkeypatch.setenv("LIVEKIT_API_SECRET", "z" * 48)
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaSyTestSecretKey12345678")
    monkeypatch.setenv("GROQ_API_KEY", "gsk_TestSecretKey87654321")
    settings_file = tmp_path / "ai_service_settings.json"
    monkeypatch.setattr("ai_settings.SETTINGS_PATH", settings_file)
    monkeypatch.setattr("lan_tls.CERT_DIR", certs_dir)

    db = tmp_path / "showcase.sqlite3"
    store = ShowcaseStore(db)
    client = TestClient(create_app(db), base_url=LOCAL)
    operator = _grant(client, store, "operator")

    res = client.get("/api/operator/settings", headers=_headers(operator))
    assert res.status_code == 200
    data = res.json()
    assert data["network"]["mobileReady"] is True
    assert "caDownloadUrl" in data["network"]
    assert data["readiness"]["voiceServices"] is True
    assert data["readiness"]["mobileConnectivity"] is True
    assert data["readiness"]["subscriberDelivery"] is True
    assert detect_lan_ip() is None or "." in detect_lan_ip()
