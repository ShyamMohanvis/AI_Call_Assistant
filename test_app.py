from pathlib import Path
from unittest.mock import patch

import pytest
from streamlit.testing.v1 import AppTest

from providers import GEMINI, GROQ, ProviderManager
from providers.provider_manager import SimulatedProvider
from providers import friendly_error
from cloud import CloudError

APP = Path(__file__).with_name("app.py")


@pytest.fixture
def ui(monkeypatch):
    monkeypatch.setenv("LOCAL_DEMO_PERSIST", "0")
    with patch("providers.provider_manager.key_for", return_value=""):
        yield AppTest.from_file(str(APP), default_timeout=15).run()


def widget(items, label):
    return next(item for item in items if item.label == label)


def click(ui, label):
    widget(ui.button, label).click().run()
    assert not ui.exception


def navigate(ui, page):
    ui.radio(key="navigation").set_value(page).run()
    assert not ui.exception


def begin(ui, scenario="Urgent business delivery"):
    navigate(ui, "Live call")
    ui.selectbox(key="scenario").select(scenario).run()
    click(ui, "Simulate incoming call")


def samples(ui):
    while (label := next((b.label for b in ui.button if b.label.startswith("Use scenario response")), None)):
        click(ui, label)


def test_every_page_starts(ui):
    for page in ui.radio(key="navigation").options:
        navigate(ui, page)
        assert ui.title


def test_confirm_correct_publish_to_inbox_only(ui):
    begin(ui, "Caller corrects a captured message")
    click(ui, "Caller agrees")
    samples(ui)
    assert not ui.session_state.repository["messages"]
    click(ui, "Use caller correction: before 4 PM")
    click(ui, "Read back message")
    click(ui, "Correct details")
    widget(ui.text_input, "Callback preference").input("Before 5 PM")
    click(ui, "Read back message")
    assert any("Before 5 PM" in line.value for line in ui.text)
    click(ui, "Caller confirms · save message")
    saved, = ui.session_state.repository["messages"].values()
    assert saved.confirmed and saved.callback_preference == "Before 5 PM"
    assert saved.transcript[-1].role == "caller"
    navigate(ui, "Subscriber inbox")
    assert any("Daniel" == item.value for item in ui.subheader)
    click(ui, "Mark as read")
    widget(ui.selectbox, "Read status").select("Unread").run()
    assert not ui.subheader
    widget(ui.selectbox, "Read status").select("All").run()
    widget(ui.text_input, "Search messages").input("nobody").run()
    assert not ui.subheader
    widget(ui.text_input, "Search messages").input("").run()
    navigate(ui, "SMS preview")
    assert any("Sign in to your inbox" in item.value for item in ui.markdown)
    ui.selectbox(key="subscriber").select("pilot-002").run()
    assert any("No notifications" in item.value for item in ui.info)
    navigate(ui, "Subscriber inbox")
    assert not ui.subheader
    ui.selectbox(key="subscriber").select("pilot-001").run()
    click(ui, "Delete message")
    assert not ui.session_state.repository["messages"]
    navigate(ui, "Operator dashboard")
    assert widget(ui.metric, "Confirmed messages").value == "1"
    assert widget(ui.metric, "Messages in inboxes").value == "0"


def test_refusal_normal_and_abandoned(ui):
    begin(ui, "Caller refuses AI processing")
    click(ui, "Caller declines")
    widget(ui.selectbox, "Call condition").select("Answered normally").run()
    click(ui, "Simulate incoming call")
    widget(ui.selectbox, "Call condition").select("Busy").run()
    click(ui, "Simulate incoming call")
    click(ui, "Caller agrees")
    click(ui, "Send response")
    assert any("didn’t catch" in item.value for item in ui.warning)
    click(ui, "End call")
    assert [c.outcome for c in ui.session_state.repository["calls"].values()] == ["Declined", "Bypassed", "Abandoned"]
    assert not ui.session_state.repository["messages"]


def test_outage_fallback_and_presentation_reset(ui):
    begin(ui, "AI provider unavailable")
    click(ui, "Caller agrees")
    click(ui, "Continue with offline mode")
    samples(ui)
    click(ui, "Read back message")
    click(ui, "Caller confirms · save message")
    navigate(ui, "Operator dashboard")
    assert widget(ui.metric, "Successful sessions").value == "1"
    assert any("1 service interruptions" in item.value for item in ui.markdown)
    ui.toggle(key="presentation").set_value(True).run()
    assert "Executive overview" not in ui.radio(key="navigation").options
    click(ui, "Reset demo")
    assert not ui.session_state.repository["calls"]
    assert not ui.session_state.repository["messages"]


def test_settings_applied_on_routing_and_per_subscriber(ui):
    navigate(ui, "Subscriber settings")
    widget(ui.toggle, "Enable personal call assistant").set_value(False)
    click(ui, "Save preferences")
    begin(ui)
    assert ui.session_state.completed == "Bypassed"
    ui.selectbox(key="subscriber").select("pilot-002").run()
    click(ui, "Simulate incoming call")
    assert ui.session_state.active_call["stage"] == "consent"


@pytest.mark.parametrize("error, message", [
    (CloudError("private", 429), "rate limit"),
    (CloudError("private", 401), "refused access"),
    (TimeoutError("private"), "timed out"),
])
def test_provider_error_redaction(error, message):
    result = friendly_error(error)
    assert message in result
    assert "private" not in result


def type_turn(ui, text):
    widget(ui.text_area, "Caller response").input(text)
    click(ui, "Send response")


def test_mocked_cloud_turn_and_extraction(ui):
    navigate(ui, "Live call")
    adapter = SimulatedProvider(GROQ)
    ui.session_state.real_provider_manager = ProviderManager({GROQ: adapter})
    click(ui, "Simulate incoming call")
    click(ui, "Caller agrees")
    widget(ui.radio, "Caller input").set_value("Type response").run()
    type_turn(ui, "My name is Ama.")
    type_turn(ui, "Please confirm our meeting.")
    click(ui, "Review AI draft")
    click(ui, "Read back message")
    click(ui, "Caller confirms · save message")
    saved, = ui.session_state.repository["messages"].values()
    assert saved.provider == GROQ and saved.name == "Ama"


@pytest.mark.parametrize("scenario", ["Urgent business delivery", "Appointment confirmation",
                                      "Personal callback request", "Unreachable subscriber"])
def test_fictional_scenarios_complete(ui, scenario):
    begin(ui, scenario)
    click(ui, "Caller agrees")
    samples(ui)
    click(ui, "Read back message")
    click(ui, "Caller confirms · save message")
    message, = ui.session_state.repository["messages"].values()
    assert message.confirmed
    if scenario == "Unreachable subscriber":
        assert message.forwarding_reason == "Unreachable"


def test_presentation_switch_preserves_call_and_saves_one_record(ui):
    ui.toggle(key="presentation").set_value(True).run()
    ui.toggle(key="failure_simulation").set_value(True).run()
    click(ui, "Simulate incoming call")
    click(ui, "Caller agrees")
    call_id = ui.session_state.active_call["id"]
    type_turn(ui, "My name is Ama.")
    widget(ui.radio, "Inject on next provider request").set_value("Gemini quota exhaustion").run()
    type_turn(ui, "Please confirm our delivery.")
    call = ui.session_state.active_call
    assert call["id"] == call_id and call["consent"] and call["provider"] == GROQ
    assert call["fields"]["name"] == "Ama" and call["pending"] == "urgent"
    assert any("Simulated switch" in item.value for item in ui.info)
    click(ui, "Simulate provider recovery")
    assert ui.session_state.active_call["provider"] == GROQ
    type_turn(ui, "No")
    type_turn(ui, "No")
    click(ui, "Read back message")
    click(ui, "Caller confirms · save message")
    assert list(ui.session_state.repository["messages"]) == [call_id]
    assert len(ui.session_state.repository["calls"][call_id].provider_transitions) == 1
    navigate(ui, "Operator dashboard")
    assert widget(ui.metric, "Confirmed messages").value == "1"
    assert any("1 service recoveries" in item.value for item in ui.markdown)
    navigate(ui, "Service availability")
    assert widget(ui.metric, "Service recoveries this session").value == "1"
    navigate(ui, "Live call")
    click(ui, "Simulate incoming call")
    assert ui.session_state.active_call["simulated"]
    assert ui.session_state.active_call["provider"] == GEMINI


def test_both_providers_fail_and_offline_keeps_current_turn(ui):
    ui.toggle(key="presentation").set_value(True).run()
    ui.toggle(key="failure_simulation").set_value(True).run()
    click(ui, "Simulate incoming call")
    click(ui, "Caller agrees")
    type_turn(ui, "My name is Ama.")
    widget(ui.radio, "Inject on next provider request").set_value("Both providers unavailable").run()
    type_turn(ui, "Delivery update.")
    call = ui.session_state.active_call
    assert call["provider"] == "Offline"
    assert call["stage"] == "urgent"
    assert call["fields"] == {"name": "Ama", "summary": "Delivery update."}
    assert len(call["transitions"]) == 2
    click(ui, "Caller withdraws consent")
    assert not ui.session_state.repository["messages"]
