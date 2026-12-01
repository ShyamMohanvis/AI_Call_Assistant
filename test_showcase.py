"""Showcase access isolation, measurement and evidence regression tests."""
import base64
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from time import time
from uuid import uuid4

import pytest
from PIL import Image

from journey import Draft
from voice_state import CONSENT_PROMPT, VoiceCall

pytest.importorskip("fastapi")
pytest.importorskip("qrcode")
from fastapi.testclient import TestClient

from showcase_api import create_app
from showcase_store import ShowcaseStore


LOCAL = "http://127.0.0.1:8770"


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    monkeypatch.setenv("SHOWCASE_LOCAL_ORIGIN", LOCAL)
    monkeypatch.delenv("SHOWCASE_PUBLIC_ORIGIN", raising=False)
    monkeypatch.setenv("LIVEKIT_URL", "ws://127.0.0.1:7880")
    monkeypatch.delenv("VOICE_BROWSER_LIVEKIT_URL", raising=False)
    monkeypatch.setenv("LIVEKIT_API_KEY", "testkey")
    monkeypatch.setenv("LIVEKIT_API_SECRET", "z" * 48)
    monkeypatch.setenv("VOICE_REHEARSAL", "1")
    path = tmp_path / "showcase.sqlite3"
    store = ShowcaseStore(path)
    return TestClient(create_app(path), base_url=LOCAL), store


def mutate(client, path, body=None, *, method="POST", token=None, origin=LOCAL):
    headers = {"Origin": origin}
    if token:
        headers.update(Authorization="Bearer " + token)
    return client.request(method, path, json=body, headers=headers)


def session(client, store, role, subscriber="pilot-001"):
    ticket, _ = store.issue(role, subscriber, "delivery")
    return mutate(client, "/api/exchange", {"ticket": ticket}).json()["token"]


def headers(token):
    return {"Authorization": "Bearer " + token}


def capture(subscriber="pilot-001"):
    call = VoiceCall(uuid4().hex, subscriber, "No answer", True)
    call.assistant(CONSENT_PROMPT, False)
    call.caller("Yes please. This is Sena.")
    call.caller("Please confirm the delivery by two PM.")
    readback = call.remember(Draft(name="Sena", summary="Confirm the delivery by 2 PM"), True, "delivery by two PM")
    call.assistant(readback, False)
    call.caller("Yes, that is right.")
    assert call.outcome == "Confirmed"
    return call


def test_anonymous_csrf_role_replay_and_expiry(sandbox):
    client, store = sandbox
    assert client.get("/api/snapshot").status_code == 401
    ticket, _ = store.issue("caller", "pilot-001", "delivery")
    assert mutate(client, "/api/exchange", {"ticket": ticket}, origin="https://wrong.invalid").status_code == 403
    token = mutate(client, "/api/exchange", {"ticket": ticket}).json()["token"]
    assert mutate(client, "/api/exchange", {"ticket": ticket}).status_code == 401
    assert mutate(client, "/api/operator/invites", {"scenario": "delivery"}, token=token).status_code == 403
    assert client.get("/api/events", headers=headers(token)).status_code == 403
    with store.connect() as db, db:
        db.execute("UPDATE showcase_grants SET expires=?", (time() - 1,))
    assert mutate(client, "/api/caller/join", {}, token=token).status_code == 401


def test_concurrent_exchange_has_one_winner(sandbox):
    _, store = sandbox
    ticket, _ = store.issue("subscriber", "pilot-001", "delivery")
    with ThreadPoolExecutor(4) as pool:
        grants = list(pool.map(lambda _: store.exchange(ticket, True), range(4)))
    assert sum(grant is not None for grant in grants) == 1


def test_two_qr_codes_only_grant_assigned_roles_and_one_call(sandbox):
    client, store = sandbox
    operator = session(client, store, "operator")
    response = mutate(client, "/api/operator/invites", {"scenario": "correction", "provider": "Groq"}, token=operator)
    assert response.status_code == 200
    codes = response.json()["codes"]
    assert set(codes) == {"caller", "subscriber"}
    for role, code in codes.items():
        assert code["link"].startswith(LOCAL + "/" + role + "#invite=")
        image = Image.open(BytesIO(base64.b64decode(code["image"].split(",", 1)[1])))
        assert image.format == "PNG" and image.size[0] >= 150
        grant = mutate(client, "/api/exchange", {"ticket": code["link"].split("=")[-1]}).json()
        assert (grant["role"], grant["subscriber"], grant["scenario"]) == (role, "pilot-001", "correction")
        join = mutate(client, "/api/caller/join", {}, token=grant["token"])
        assert join.status_code == (200 if role == "caller" else 403)
        if role == "caller":
            assert "participantToken" in join.json()
            assert mutate(client, "/api/caller/join", {}, token=grant["token"]).status_code == 409
            assert mutate(client, "/api/caller/levels", {"caller": 0.25, "agent": 0.1}, token=grant["token"]).status_code == 204
            assert mutate(client, "/api/caller/levels", {"caller": 4, "agent": 0}, token=grant["token"]).status_code == 422


def test_confirmed_delivery_deduplication_and_subscriber_isolation(sandbox):
    client, store = sandbox
    one = session(client, store, "subscriber")
    two = session(client, store, "subscriber", "pilot-002")
    operator = session(client, store, "operator")
    call = capture()
    log = call.log()
    store.repo.finish(log, call.message(log))
    store.repo.finish(log, call.message(log))

    mine = client.get("/api/snapshot", headers=headers(one)).json()
    assert [item["id"] for item in mine["messages"]] == [call.id]
    assert [item["id"] for item in mine["notifications"]] == [call.id]
    assert client.get("/api/snapshot", headers=headers(two)).json()["messages"] == []
    assert client.get("/api/snapshot", headers=headers(operator)).json()["latest"]["id"] == call.id

    path = "/api/messages/" + call.id
    assert mutate(client, path, {"read": True}, method="PATCH", token=two).status_code == 404
    assert mutate(client, path, method="DELETE", token=two).status_code == 204
    assert mutate(client, path, {"read": True}, method="PATCH", token=one).status_code == 204
    assert store.repo.messages("pilot-001")[0].read
    assert not client.get("/api/snapshot", headers=headers(one)).json()["notifications"]
    assert mutate(client, path, method="DELETE", token=one).status_code == 204
    assert not store.repo.messages("pilot-001")


def test_presentation_injection_is_on_one_authorised_listening_call(sandbox):
    client, store = sandbox
    operator = session(client, store, "operator")
    foreign = session(client, store, "operator", "pilot-002")
    call = capture()
    payload = {"id": call.id, "subscriber": "pilot-001", "active": True, "rehearsal": True,
               "provider": "Gemini Live", "outcome": "Abandoned", "consent": True, "state": "speaking"}
    store.publish(payload)
    path = "/api/operator/failure/" + call.id
    assert mutate(client, path, {}, token=operator).status_code == 409
    store.publish({**payload, "state": "listening"})
    assert mutate(client, path, {}, token=foreign).status_code == 409
    assert mutate(client, path, {}, token=operator).status_code == 200
    assert mutate(client, path, {}, token=operator).status_code == 409
    assert store.requested(call.id)
    store.levels(call.id, [0.25, 0.1])
    assert store.live("pilot-001")["wave"] == [[0.25, 0.1]]
    store.publish({**payload, "active": False})
    assert store.live("pilot-001")["wave"] == []


def test_evidence_reconciles_only_with_caller_speech_and_keeps_corrections():
    call = VoiceCall("test", "pilot-001", "No answer", True)
    call.assistant(CONSENT_PROMPT, False)
    call.caller("Yes, this is Sena.")
    call.remember(Draft(summary="Before two"), False, "before two")
    assert call.evidence.fields["summary"]["evidence"] is None
    call.assistant("Did you say before two?", False)
    call.caller("Before two, please.")
    assert call.evidence.fields["summary"]["evidence"]["turn"] == 3
    call.caller("Actually, before three.")
    call.remember(Draft(summary="Before three"), True, "before three")
    assert call.evidence.history[0]["before"] == "Before two"
    assert call.evidence.fields["summary"]["evidence"]["text"] == "Actually, before three."
    assert call.outcome == "Abandoned"


def test_https_mobile_cannot_exchange_or_use_an_operator_grant(sandbox, monkeypatch):
    _, store = sandbox
    public = "https://private-showcase.example"
    monkeypatch.setenv("SHOWCASE_PUBLIC_ORIGIN", public)
    monkeypatch.setenv("VOICE_BROWSER_LIVEKIT_URL", "wss://livekit.example")
    remote = TestClient(create_app(store.path), base_url=public)
    assert remote.get("/operator").status_code == 404
    ticket, _ = store.issue("operator", "pilot-001", "delivery")
    assert mutate(remote, "/api/exchange", {"ticket": ticket}, origin=public).status_code == 401
    operator = store.exchange(ticket, True)["token"]
    assert remote.get("/api/snapshot", headers=headers(operator)).status_code == 401
    mobile, _ = store.issue("subscriber", "pilot-001", "delivery")
    assert mutate(remote, "/api/exchange", {"ticket": mobile}, origin=public).status_code == 200
    insecure = TestClient(create_app(store.path), base_url=public.replace("https:", "http:"))
    assert insecure.get("/subscriber").status_code == 421


def test_late_projection_cannot_reopen_an_ended_call(sandbox):
    _, store = sandbox
    timestamp = time()
    call = {"id": uuid4().hex, "subscriber": "pilot-001", "active": False, "observed": timestamp}
    store.publish(call)
    store.publish({**call, "active": True, "observed": timestamp - 1})
    assert not store.live("pilot-001")["active"]


def test_private_mobile_listener_enforces_access_over_real_tls(sandbox, monkeypatch, tmp_path):
    from contextlib import closing
    from datetime import UTC, datetime, timedelta
    from ipaddress import ip_address
    import socket
    import ssl
    from threading import Thread
    from time import sleep

    import httpx
    import uvicorn
    x509 = pytest.importorskip("cryptography.x509")
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    _, store = sandbox
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "private-mtn.test")])
    now = datetime.now(UTC)
    cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(minutes=1))
            .not_valid_after(now + timedelta(minutes=10))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ip_address("127.0.0.1"))]), critical=False)
            .sign(key, hashes.SHA256()))
    certificate, private_key = tmp_path / "cert.pem", tmp_path / "key.pem"
    certificate.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    private_key.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                              serialization.NoEncryption()))
    with closing(socket.socket()) as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        host = f"private-mtn.test:{port}"
        origin = "https://" + host
        monkeypatch.setenv("SHOWCASE_PUBLIC_ORIGIN", origin)
        monkeypatch.setenv("VOICE_BROWSER_LIVEKIT_URL", "wss://livekit.example")
        server = uvicorn.Server(uvicorn.Config(create_app(store.path), ssl_keyfile=str(private_key),
                                               ssl_certfile=str(certificate), log_level="error"))
        thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                sleep(0.03)
            assert server.started
            trust = ssl.create_default_context(cafile=str(certificate))
            with httpx.Client(base_url=f"https://127.0.0.1:{port}", verify=trust,
                              headers={"Host": host, "Origin": origin}, trust_env=False) as client:
                assert client.get("/operator").status_code == 404
                ticket, _ = store.issue("subscriber", "pilot-001", "delivery")
                grant = client.post("/api/exchange", json={"ticket": ticket})
                assert grant.status_code == 200
                inbox = client.get("/api/snapshot", headers=headers(grant.json()["token"]))
                assert inbox.status_code == 200 and inbox.json()["messages"] == []
        finally:
            server.should_exit = True
            thread.join(timeout=5)
