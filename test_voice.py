"""State, room token and safe failover regression tests."""
from datetime import timedelta
import asyncio

import pytest

from journey import Draft, Latency
from repository import SQLiteRepository
from voice_state import CONSENT_PROMPT, VoiceCall


def start_call():
    return VoiceCall("browser-unique", "pilot-001", "No answer", True)


def consent(call):
    call.assistant(CONSENT_PROMPT, interrupted=False)
    call.caller("Yes, this is Daniel.")


def test_only_verbal_affirmation_after_completed_disclosure_is_kept():
    call = start_call()
    call.caller("Yes")
    call.assistant(CONSENT_PROMPT, interrupted=True)
    call.caller("Yes, my name is Daniel.")
    assert not call.consent and not call.turns
    call.assistant(CONSENT_PROMPT, interrupted=False)
    call.caller("Yes, but don't transcribe this.")
    assert not call.consent and not call.turns
    call.caller("I consent")
    assert call.consent and len(call.turns) == 1


def test_confirmation_requires_current_complete_readback_and_persists_once(tmp_path):
    call = start_call()
    consent(call)
    first = Draft(name="Daniel", summary="Please confirm delivery by 2 PM", intent="Delivery",
                  urgent=True, callback_requested=True, callback_preference="this afternoon")
    readback = call.remember(first, True)
    call.assistant(readback, interrupted=True)
    call.caller("Yes")
    assert call.outcome == "Abandoned"

    call.assistant(readback, interrupted=False)
    call.caller("Yes, but it is three PM.")
    assert call.outcome == "Abandoned"
    changed = first.model_copy(update={"summary": "Please confirm delivery by 3 PM"})
    readback = call.remember(changed, True)
    call.switch("Rate limit", simulated=True)
    call.caller("Yes, that's correct.")
    assert call.outcome == "Abandoned" and call.draft == changed and call.consent
    assert len(call.transitions) == 1 and call.transitions[0].simulated

    call.assistant(readback.replace("3 PM", "three p.m."), interrupted=False)
    call.caller("Yes, that's right")
    log = call.log()
    message = call.message(log)
    repo = SQLiteRepository(tmp_path / "calls.sqlite3")
    repo.finish(log, message)
    repo.finish(log, message)
    assert len(repo.calls()) == len(repo.messages("pilot-001")) == 1
    assert message.summary == changed.summary and message.provider == "Groq"
    assert message.notification_status == "Preview ready"

    repo.update(message.model_copy(update={"read": True}))
    updated = log.model_copy(update={"response_latency": [Latency(total_s=0.9)]})
    repo.finish_voice_metrics(updated)
    assert repo.messages("pilot-001")[0].read
    assert repo.calls()[0].response_latency[0].total_s == 0.9
    repo.delete(call.subscriber, call.id)
    repo.finish_voice_metrics(updated)
    assert not repo.messages(call.subscriber)


def test_decline_and_withdraw_do_not_keep_transcript():
    call = start_call()
    consent(call)
    call.caller("I withdraw my consent.")
    assert call.outcome == "Declined" and not call.turns
    assert call.message(call.log()) is None


def test_token_is_room_scoped_and_rehearsal_is_server_controlled(monkeypatch):
    jwt = pytest.importorskip("jwt")
    pytest.importorskip("livekit.api")
    from voice_tokens import join_credentials, launch_ticket, validate_ticket

    monkeypatch.setenv("VOICE_TICKET_SECRET", "a" * 64)
    monkeypatch.setenv("LIVEKIT_API_KEY", "testkey")
    monkeypatch.setenv("LIVEKIT_API_SECRET", "b" * 64)
    monkeypatch.setenv("LIVEKIT_URL", "ws://127.0.0.1:7880")
    monkeypatch.setenv("VOICE_REHEARSAL", "0")
    ticket = launch_ticket("pilot-001", rehearsal=True)
    body, proof = ticket.split(".")
    with pytest.raises(ValueError):
        validate_ticket(f"{body}x.{proof}")
    parsed = validate_ticket(ticket)
    credentials = join_credentials(parsed)
    claims = jwt.decode(credentials["participantToken"], "b" * 64, algorithms=["HS256"])
    assert claims["exp"] - claims["nbf"] <= timedelta(minutes=10).total_seconds() + 1
    assert claims["video"]["room"].startswith("browser-")
    assert claims["video"]["canPublishSources"] == ["microphone"]
    assert '"rehearsal": false' in claims["roomConfig"]["agents"][0]["metadata"]
    other = join_credentials(parsed)
    assert other["participantToken"] != credentials["participantToken"]


def test_only_known_operational_errors_switch():
    pytest.importorskip("livekit.agents")
    from livekit.agents import APIConnectionError, APIStatusError
    from voice_provider import failure_category

    assert failure_category(APIConnectionError()) == "Disconnected"
    assert failure_category(APIStatusError("quota", status_code=429)) == "Rate limit"
    policy = APIStatusError("safety blocked", status_code=503)
    wrapper = APIConnectionError()
    wrapper.__cause__ = policy
    assert failure_category(wrapper) == "Safety refusal"
    assert failure_category(RuntimeError("Unexpected SDK error")) == "Internal error"


def test_sdk_constructs_both_sessions_and_gemini_has_native_audio(monkeypatch):
    pytest.importorskip("livekit.agents")
    from livekit.agents import llm
    from livekit.plugins import silero
    from voice_provider import create_session

    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini")
    monkeypatch.setenv("GROQ_API_KEY", "test-groq")

    async def check():
        gemini = create_session("Gemini Live")
        groq = create_session("Groq", silero.VAD.load())
        assert isinstance(gemini.llm, llm.RealtimeModel)
        assert groq.stt.model == "whisper-large-v3-turbo"
        assert groq.llm.model == "openai/gpt-oss-20b"
        assert groq.tts.model == "canopylabs/orpheus-v1-english"
        await gemini.aclose()
        await groq.aclose()

    asyncio.run(check())


@pytest.mark.parametrize("failure, expected", [
    ("Service unavailable", "Groq"), ("Simulated service outage", "Groq"),
    ("Safety refusal", "Gemini Live"), ("Internal error", "Gemini Live"),
])
def test_room_switches_only_operational_failures_and_keeps_context(monkeypatch, failure, expected):
    pytest.importorskip("livekit.agents")
    from types import SimpleNamespace
    from voice_agent import VoiceRoom

    monkeypatch.setenv("GROQ_API_KEY", "fixture-key")
    call = start_call()
    consent(call)
    draft = Draft(name="Daniel", summary="Delivery before 3 PM", callback_requested=True)
    call.remember(draft, read_back=True)

    async def check():
        async def publish(*_args, **_kwargs):
            pass

        ctx = SimpleNamespace(room=SimpleNamespace(local_participant=SimpleNamespace(publish_data=publish, set_attributes=publish)))
        room = VoiceRoom(ctx, SimpleNamespace(identity="caller"), call, None, True)
        started = []

        async def begin():
            started.append(call.provider)
            if len(started) == 1:
                return failure
            assert call.consent and call.draft == draft and "Daniel" in call.turns[-1].text
            room.closed.set()
            return "Closed"

        monkeypatch.setattr(room, "begin", begin)
        closed_task = asyncio.create_task(room.closed.wait())
        try:
            await room.conversation(closed_task)
        finally:
            closed_task.cancel()
        assert started[-1] == expected
        assert len(call.transitions) == int(expected == "Groq")
        if call.transitions:
            assert call.transitions[0].simulated is (failure == "Simulated service outage")

    asyncio.run(check())


def test_confirmed_voice_record_is_available_in_streamlit(tmp_path, monkeypatch):
    from pathlib import Path
    from streamlit.testing.v1 import AppTest

    database = tmp_path / "shared.sqlite3"
    monkeypatch.setenv("VOICE_MODE", "1")
    monkeypatch.setenv("VOICE_DB_PATH", str(database))
    repository = SQLiteRepository(database)
    call = start_call()
    consent(call)
    call.switch("Simulated service outage", simulated=True)
    readback = call.remember(Draft(name="Daniel", summary="Confirm the delivery by 3 PM"), True)
    call.assistant(readback, interrupted=False)
    call.caller("Yes, that's correct")
    log = call.log()
    repository.finish(log, call.message(log))
    repository.finish(log, call.message(log))

    app = AppTest.from_file(str(Path(__file__).with_name("app.py")), default_timeout=20).run()
    app.radio(key="navigation").set_value("Subscriber inbox").run()
    assert not app.exception
    assert any(element.value == "Confirm the delivery by 3 PM" for element in app.text)
    assert "1 message · 1 unread" in [element.value for element in app.caption]

    app.radio(key="navigation").set_value("SMS preview").run()
    assert not app.exception
    assert any("new missed-call message" in item.value for item in app.markdown)

    app.radio(key="navigation").set_value("Operator dashboard").run()
    assert not app.exception
    metrics = {element.label: element.value for element in app.metric}
    assert metrics["Calls handled"] == metrics["Confirmed messages"] == "1"
    assert any("1 service recoveries" in item.value for item in app.markdown)
