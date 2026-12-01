"""Streamlit entry point for the independent MTN Ghana presentation demo."""
import os
import sqlite3
import wave
from datetime import timedelta
from hashlib import sha256
from statistics import mean
from time import monotonic

import pandas as pd
import streamlit as st
import streamlit.components.v1 as components

from ai_settings import ROUTING_MODES, load_ai_settings, mask_key, save_ai_settings, save_api_key
from cloud import pcm_from_wav
from engine import SCENARIOS, TRIGGERS
from journey import (
    Draft, EXAMPLES, PROMPTS, SUBSCRIBERS, confirm_message, log_call, new_call,
    now, offline_answer, readback_text, say, scenario_value,
)
from providers import OFFLINE, PRIORITY, SIMULATIONS, ProviderManager, setting
from providers.offline_provider import move_stage
from repository import SessionRepository, SQLiteRepository
from showcase_config import enabled as showcase_enabled, local_origin as showcase_origin
from voice_config import db_path, voice_enabled, web_settings
from voice_tokens import launch_ticket
from voice_ui import ASSET_DIR, browser_speak, playback, review_cloud_draft, voice_controls

st.set_page_config(page_title="Personal Call Assistant", layout="wide", initial_sidebar_state="collapsed")
st.markdown("""
<style>
[data-testid="stSidebar"] {border-right: 1px solid #e6e4dc; background: #f8f7f2;}
[data-testid="stSidebar"] [data-testid="stHeadingWithActionElements"] {margin-bottom: .15rem;}
.block-container {padding-top: 2.2rem; padding-bottom: 2.5rem; max-width: 1120px;}
[data-testid="stMetric"] {background: #ffffff; border: 1px solid #e6e4dc; padding: 14px 16px; border-radius: 12px;}
[data-testid="stMetricLabel"] {color: #45423b;}
[data-testid="stButton"] button[kind="primaryFormSubmit"],
[data-testid="stButton"] button[kind="primary"], button[data-testid="stBaseButton-primary"],
button[data-testid="stBaseButton-primaryFormSubmit"] {color: #20211d; background-color: #ffcc00; border-color: #ffcc00;}
.call-header {background:#20211d;color:#fff;border-radius:16px;padding:22px 24px;
border-left:6px solid #ffcc00;margin:4px 0 12px;}
.call-header strong {font-size:1.5rem;display:block;margin:4px 0;color:#fff;}
.call-header span {color:#ffcc00;font-size:.82rem;font-weight:700;letter-spacing:.035em;}
.call-header small {color:#e4e3d9;}
@media (max-width: 640px) {.block-container {padding-top: 1.8rem;} .call-header {padding:15px 18px;}}
</style>
""", unsafe_allow_html=True)

S = st.session_state
PAGES = (
    "Executive overview", "Live call", "Subscriber inbox", "SMS preview",
    "Subscriber settings", "Operator dashboard", "Service availability", "AI Service Management",
)
PRESENTATION = (PAGES[1], PAGES[2], PAGES[3], PAGES[5], PAGES[6])
SHOWCASE_PAGE = "Presentation Command Centre"
DEFAULTS = dict(enabled=True, greeting="", forwarding=TRIGGERS[:3], notifications=True, retention=7)
DEFAULT_MODE = "Automatic"
for name, value in {
    "active_call": None, "completed": None, "audit": [],
    "storage_error": False, "mode": DEFAULT_MODE,
}.items():
    S.setdefault(name, value)

if "real_provider_manager" not in S:
    S.real_provider_manager = ProviderManager()
if "simulated_provider_manager" not in S:
    S.simulated_provider_manager = ProviderManager.simulation()


def manager_for(call=None):
    simulated = call["simulated"] if call else S.get("presentation", False) and S.get("failure_simulation", False)
    return S.simulated_provider_manager if simulated else S.real_provider_manager


local = voice_enabled() or setting("LOCAL_DEMO_PERSIST") == "1"
if local:
    try:
        store = SQLiteRepository(db_path())
        S.storage_error = False
    except (OSError, RuntimeError, sqlite3.Error):
        S.storage_error = True
        store = SessionRepository(S)
else:
    store = SessionRepository(S)


def service_name(name):
    return {"Gemini Live": "Primary voice service", "Groq": "Backup voice service"}.get(name, name)


def audit(event, call=None):
    S.audit = ([{"Time (UTC)": now().isoformat(timespec="seconds"), "Event": event,
                 "Call": call["id"][:8] if call else ""}] + S.audit)[:100]


def preferences(subscriber):
    return store.preferences(subscriber) or DEFAULTS


def finish(outcome, draft=None):
    call = S.active_call
    log = log_call(call, outcome)
    message = confirm_message(call, draft, preferences(call["subscriber"])["notifications"], log) if draft else None
    store.finish(log, message)
    audit(f"Call {outcome.lower()}", call)
    S.completed = outcome
    S.active_call = None


def fallback():
    call = S.active_call
    manager_for(call).switch(call, OFFLINE, "Presenter selected offline", "Conversation")
    call["issue"] = ""
    move_stage(call)
    audit("Switched to offline", call)


def reset():
    store.clear()
    for key in list(S):
        del S[key]
    S.presentation = True
    S.navigation = PAGES[1]


def title(text, detail):
    st.title(text)
    st.caption(detail)


if showcase_enabled() and st.query_params.get("admin") == "1" and not S.get("admin_mode"):
    S.admin_mode = True
    if S.get("navigation", SHOWCASE_PAGE) == SHOWCASE_PAGE:
        S.navigation = "AI Service Management"


def _back_to_demo():
    S.admin_mode = False
    S.navigation = SHOWCASE_PAGE
    st.query_params.clear()


with st.sidebar:
    st.header("Personal Call Assistant")
    st.caption("AI missed-call assistant")
    if showcase_enabled() and S.get("admin_mode"):
        st.button("← Back to Client Demo", on_click=_back_to_demo, type="primary", use_container_width=True)
    presentation = st.toggle("Presentation mode", key="presentation")
    available_pages = PRESENTATION if presentation else PAGES
    if showcase_enabled():
        available_pages = (SHOWCASE_PAGE, *available_pages)
    if S.get("navigation") not in available_pages:
        S.navigation = available_pages[0]
    page = st.radio("Workspace", available_pages, key="navigation", label_visibility="collapsed")
    subscriber = st.selectbox("Fictional subscriber", SUBSCRIBERS.keys(), format_func=SUBSCRIBERS.get,
                              key="subscriber", disabled=S.active_call is not None)
    if presentation:
        st.button("Reset demo", on_click=reset, help="Clears demo messages, calls, settings and audit events.")
    st.caption("Simulated carrier routing and SMS")


def subscriber_messages(target=None):
    target = target or subscriber
    records = store.messages(target)
    keep_after = now() - timedelta(days=preferences(target)["retention"])
    for record in records:
        if record.created_at < keep_after:
            store.delete(target, record.id)
            audit("Expired message removed")
    return [record for record in records if record.created_at >= keep_after]


def showcase():
    if S.storage_error:
        st.error("Shared showcase storage is unavailable.")
        return
    from showcase_store import ShowcaseStore

    if S.get("showcase_subscriber") != subscriber:
        S.showcase_subscriber = subscriber
        S.showcase_ticket, _ = ShowcaseStore(db_path()).issue("operator", subscriber, "delivery")
    if st.sidebar.button("Start fresh operator session"):
        S.showcase_ticket, _ = ShowcaseStore(db_path()).issue("operator", subscriber, "delivery")
    st.markdown("""<style>
[data-testid="stSidebar"], [data-testid="collapsedControl"], [data-testid="stHeader"],
[data-testid="stToolbar"], [data-testid="stDecoration"] {display: none !important;}
.stApp, [data-testid="stAppViewContainer"], section.main {background: #F8F7F2 !important;}
.block-container:has(iframe[title="st.iframe"]) {
  max-width: 100% !important;
  padding: 0 !important;
  margin: 0 !important;
}
iframe[title="st.iframe"] {display: block; width: 100%; height: 100vh !important; min-height: 600px; border: 0;}
</style>""", unsafe_allow_html=True)
    revision = sha256(S.showcase_ticket.encode()).hexdigest()[:12]
    portal = f"{showcase_origin()}/operator?view={revision}#invite={S.showcase_ticket}"
    components.iframe(portal, height=760, scrolling=False)


def overview():
    title("Personal Call Assistant", "AI-powered missed-call screening & message delivery")
    left, right = st.columns([3, 2])
    with left:
        st.header("Give missed calls a next step")
        st.write("When a subscriber is busy, does not answer or is unreachable, the assistant can take a message, "
                 "read it back for confirmation, and deliver it to the subscriber’s inbox.")
        st.button("Open live call", on_click=lambda: S.update(navigation=PAGES[1]), type="primary")
    with right:
        with st.container(border=True):
            st.subheader("Proposed pilot")
            st.write("500 subscribers · 20 concurrent calls")
            st.caption("Pilot targets from the project brief. Capacity has yet to be measured.")
    st.subheader("From missed call to inbox")
    st.write("Simulated forwarding → caller permission → conversation → confirmation → inbox → SMS preview")
    st.table(pd.DataFrame([
        ("Listen to a recorded message", "Read a concise, caller-confirmed summary"),
        ("Find callback details in playback", "See the callback request and timing at a glance"),
    ], columns=["Traditional voicemail", "Proposed AI assistant"]))
    st.subheader("Integration readiness")
    st.write("The demonstration uses live voice services with automatic recovery. "
             "Carrier forwarding, provisioning, and SMS are simulated.")


def review(call):
    draft = call.get("draft")
    if call["stage"] == "review":
        st.subheader("Review and correct the draft")
        st.caption("Check each field against the caller’s words before reading the message back.")
        if call["provider"] != OFFLINE and st.button("Refresh draft with AI"):
            review_cloud_draft(call, manager_for(call))
            st.rerun()
        tag = f'{call["id"]}_{call["revision"]}'
        choices = [None, True, False]
        with st.form("review_" + tag):
            name = st.text_input("Caller name", (draft.name or "") if draft else "", max_chars=120)
            intent = st.text_input("Call intent", (draft.intent or "") if draft else "", max_chars=120)
            summary = st.text_area("Message summary", draft.summary if draft else "", max_chars=1500)
            urgent = st.selectbox("Urgency", choices, format_func={None: "Unspecified", True: "Urgent", False: "Normal"}.get,
                                  index=choices.index(draft.urgent) if draft else 0)
            wants_callback = st.selectbox("Callback request", choices,
                                          format_func={None: "Unspecified", True: "Requested", False: "Not requested"}.get,
                                          index=choices.index(draft.callback_requested) if draft else 0)
            callback = st.text_input("Callback preference", (draft.callback_preference or "") if draft else "", max_chars=200)
            submitted = st.form_submit_button("Read back message", type="primary")
        if submitted:
            if not summary.strip():
                st.warning("Enter a message summary before read-back.")
            elif callback.strip() and wants_callback is not True:
                st.warning("Select Requested to include a callback time.")
            else:
                call["draft"] = Draft(name=name.strip() or None, intent=intent.strip() or None, summary=summary,
                                      urgent=urgent, callback_requested=wants_callback,
                                      callback_preference=callback.strip() or None)
                call.update(stage="confirm", issue="", revision=call["revision"] + 1)
                st.rerun()
        if draft and call["scenario"] == "Caller corrects a captured message":
            if st.button("Use caller correction: before 4 PM"):
                call["draft"] = call["draft"].model_copy(update={"callback_requested": True, "callback_preference": "Before 4 PM"})
                say(call, "Please call before 4 PM, instead of 2 PM.", "caller")
                call["revision"] += 1
                st.rerun()
        if call["provider"] != OFFLINE and call["pending"] and st.button("Resume conversation"):
            call.update(stage="conversation", issue="", revision=call["revision"] + 1)
            st.rerun()
    else:
        st.subheader("Confirm the message")
        st.text(readback_text(draft))
        if call["provider"] != "Offline":
            browser_speak(readback_text(draft))
        a, b = st.columns(2)
        if a.button("Caller confirms · save message", type="primary"):
            finish("Confirmed", draft)
            st.rerun()
        if b.button("Correct details"):
            call.update(stage="review", revision=call["revision"] + 1)
            st.rerun()


def offline_controls(call):
    field = call["stage"]
    sample = scenario_value(call)
    label = "Urgency" if field == "urgent" else "Callback requested"
    if field in {"urgent", "wants_callback"}:
        answers = {"Yes": True, "No": False, "Unspecified": None}
        with st.form(f'{call["id"]}_{field}'):
            answer = st.radio(label, answers, horizontal=True, index=None)
            submitted = st.form_submit_button("Send response", type="primary")
        if submitted:
            if answer is None:
                st.warning("Select a response or choose Unspecified.")
            else:
                offline_answer(call, field, answers[answer])
                st.rerun()
    else:
        limit = {"name": 120, "reason": 1500, "callback": 200}[field]
        with st.form(f'{call["id"]}_{field}'):
            answer = st.text_area("Caller response", max_chars=limit)
            submitted = st.form_submit_button("Send response", type="primary")
        if submitted:
            offline_answer(call, field, answer)
            st.rerun()
    if sample is not None:
        if isinstance(sample, bool):
            sample_label = "Yes" if sample else "No"
        else:
            sample_label = sample
        if st.button(f"Use scenario response · {sample_label}"):
            offline_answer(call, field, sample)
            st.rerun()


@st.fragment(run_every="1s")
def call_clock(started):
    seconds = int(monotonic() - started)
    st.caption(f"Call duration {seconds // 60:02d}:{seconds % 60:02d}")


def incoming():
    chosen = st.selectbox("Demo scenario", ["Custom call", *EXAMPLES], format_func=lambda name: "Both voice services unavailable" if name == "AI provider unavailable" else name, key="scenario")
    scenario = None if chosen == "Custom call" else chosen
    options = EXAMPLES[scenario] if scenario else None
    if voice_enabled() and not manager_for().simulated:
        mode = OFFLINE
    else:
        mode = st.selectbox("Voice service", ["Automatic", OFFLINE], key="mode")
    manager = manager_for()
    reason = st.selectbox("Call condition", TRIGGERS, index=TRIGGERS.index(options[1]) if options else 0,
                          key="condition_" + chosen)
    cfg = preferences(subscriber)
    number = SCENARIOS[options[0]]["number"] if options else "Number withheld"
    st.markdown(f'<div class="call-header"><span>INCOMING CALL</span><strong>{number}</strong>'
                f'<small>For {SUBSCRIBERS[subscriber]} · {reason}</small></div>', unsafe_allow_html=True)
    if mode == OFFLINE:
        st.caption("Offline mode available · typed conversation and bundled audio")
    elif manager.simulated:
        st.caption("Simulation · primary service, backup service, then offline")
    elif any(manager.configured(name) for name in PRIORITY):
        st.caption("Starts with the primary voice service and recovers automatically")
    else:
        st.caption("Cloud credentials missing · calls start offline")
    if st.button("Simulate incoming call", type="primary"):
        S.completed = None
        bypass = reason == "Answered normally" or not cfg["enabled"] or reason not in cfg["forwarding"]
        provider = OFFLINE if bypass else manager.choose(mode)
        S.active_call = new_call(subscriber, reason, provider, scenario, cfg["greeting"])
        S.active_call.update(custom_greeting=bool(cfg["greeting"]), simulated=manager.simulated)
        audit("Incoming call simulated", S.active_call)
        if bypass:
            finish("Bypassed")
        elif os.getenv("SHOWCASE_MODE") == "1" and os.getenv("VOICE_REQUIRE_CONSENT") != "1":
            from voice_state import greeting_for
            call = S.active_call
            call.update(stage="name", custom_greeting=True)
            call["turns"].clear()
            say(call, greeting_for(subscriber))
            say(call, PROMPTS["name"])
        st.rerun()
    if S.completed:
        if S.completed == "Confirmed":
            st.success("Confirmed message saved. Open the subscriber inbox to review it.")
        else:
            st.info(f"Call {S.completed.lower()}. No message saved.")


def simulation_controls(call):
    if not call:
        if "failure_simulation" not in S:
            S.failure_simulation = S.get("simulation_preference", False)
        st.toggle("Presentation failover simulation", key="failure_simulation",
                  on_change=lambda: S.update(simulation_preference=S.failure_simulation))
    if not manager_for(call).simulated:
        return
    manager = S.simulated_provider_manager
    with st.expander("Provider failure simulation", expanded=True):
        st.caption("All provider responses and failures here are simulated. Caller input stays local.")
        if S.pop("reset_simulation_picker", False):
            S.injected_failure = "No injected failure"
        scenario = st.radio("Inject on next provider request", tuple(SIMULATIONS), horizontal=True, key="injected_failure")
        if st.button("Simulate provider recovery"):
            manager.recover_simulation()
            S.reset_simulation_picker = True
            st.success("Simulated recovery check passed. New calls start with the primary service.")
        else:
            manager.inject(scenario)


def live_call():
    title("Live call", "Fictional caller and subscriber details only")
    if voice_enabled() and S.active_call is None:
        mode = st.radio("Call experience", ["Real-time voice", "Offline demonstration"], horizontal=True)
        if mode == "Real-time voice":
            if S.storage_error:
                st.warning("Shared message storage is unavailable. Choose Offline demonstration.")
                return
            rehearsal = os.getenv("VOICE_REHEARSAL") == "1"
            key = (subscriber, rehearsal)
            if S.get("voice_embed_key") != key or monotonic() > S.get("voice_embed_expires", 0):
                S.voice_embed_key = key
                S.voice_embed_ticket = launch_ticket(subscriber, rehearsal)
                S.voice_embed_expires = monotonic() + 7 * 3600
            origin, _ = web_settings()
            url = f"{origin}/#ticket={S.voice_embed_ticket}&rehearsal={int(rehearsal)}"
            components.iframe(url, height=540, scrolling=True)
            return
    call = S.active_call
    if (not os.getenv("SHOWCASE_MODE") or os.getenv("SHOWCASE_TECHNICAL_DIAGNOSTICS") == "1") and (
            S.get("presentation") or (call and call["simulated"])):
        simulation_controls(call)
    if call is None:
        incoming()
        return
    provider, stage = call["provider"], call["stage"]
    number = SCENARIOS[EXAMPLES[call["scenario"]][0]]["number"] if call["scenario"] else "Number withheld"
    stage_label = {"consent": "Awaiting permission", "review": "Draft review", "confirm": "Awaiting confirmation"}.get(stage, "Connected")
    st.markdown(f'<div class="call-header"><span>{stage_label.upper()} · SIMULATED</span>'
                f'<strong>{number}</strong><small>{service_name(provider)} · {call["reason"]}</small></div>', unsafe_allow_html=True)
    call_clock(call["started"])
    if call["transitions"]:
        transition = call["transitions"][-1]
        prefix = "Simulated switch" if transition.simulated else "Automatic service recovery"
        st.info(f"{prefix} · {service_name(transition.previous)} → {service_name(transition.active)} · {transition.category}. Earlier answers were kept.")
    if provider != "Offline" and stage == "conversation":
        st.caption("Record, stop and send each turn. Playback begins once the response is ready.")
    with st.container(height="content" if stage == "consent" else 320, border=True):
        for turn in call["turns"]:
            with st.chat_message("assistant" if turn.role == "assistant" else "user"):
                st.text(turn.text)
    if stage not in {"review", "confirm"}:
        playback(call)
    if call["issue"]:
        st.warning(call["issue"])

    if stage == "consent":
        if provider != OFFLINE and not call["simulated"]:
            st.caption("With permission, the automated assistant can transcribe your message. "
                       "If a service fails, the next service may receive the call context and latest reply.")
        a, b = st.columns(2)
        if a.button("Caller agrees", type="primary"):
            call["consent"] = True
            if call["scenario"] == "AI provider unavailable":
                call["errors"] += 1
                audit("Service interruption simulated", call)
                say(call, "I agree to leave a message.", "caller")
                call.update(stage="outage", issue="Demo scenario · voice unavailable.")
            else:
                say(call, "I agree to leave a message.", "caller")
                call["stage"] = "name" if provider == "Offline" else "conversation"
                say(call, PROMPTS["name"])
            st.rerun()
        if b.button("Caller declines"):
            finish("Declined")
            st.rerun()
    elif stage == "outage":
        if st.button("Continue with offline mode", type="primary"):
            fallback()
            st.rerun()
    elif stage == "conversation":
        voice_controls(call, manager_for(call), fallback, finish)
    elif stage in {"review", "confirm"}:
        review(call)
    else:
        offline_controls(call)
    end_controls = st.columns(2) if stage != "consent" else (st,)
    if end_controls[0].button("End call"):
        finish("Failed" if call["errors"] else "Abandoned")
        st.rerun()
    if stage != "consent" and end_controls[1].button("Caller withdraws consent" if os.getenv("SHOWCASE_MODE") != "1" else "Decline message-taking"):
        finish("Declined")
        st.rerun()


def inbox():
    title("Subscriber inbox", SUBSCRIBERS[subscriber] + " · fictional subscriber")
    records = subscriber_messages()
    col1, col2, col3 = st.columns([2, 1, 1])
    query = col1.text_input("Search messages", placeholder="Caller, number or message").casefold().strip()
    read_filter = col2.selectbox("Read status", ["All", "Unread", "Read"])
    urgency = col3.selectbox("Priority", ["All", "Urgent", "Normal", "Unspecified"])
    noun = "message" if len(records) == 1 else "messages"
    st.caption(f"{len(records)} {noun} · {sum(not record.read for record in records)} unread")
    matching = [record for record in records if query in " ".join(
        [record.name or "", record.caller_number or "", record.summary]).casefold()
        and (read_filter == "All" or record.read == (read_filter == "Read"))
        and (urgency == "All" or urgency == priority_label(record))]
    for record in matching:
        with st.container(border=True):
            st.subheader(record.name or "Unknown caller")
            st.caption(f"{record.created_at:%d %b %Y, %H:%M} GMT · {record.caller_number or 'Number withheld'}"
                       f" · {priority_label(record)} · {'Read' if record.read else 'Unread'}")
            st.text(record.summary)
            callback = record.callback_preference or {True: "Requested", False: "None requested", None: "Unspecified"}[record.callback_requested]
            st.text(f"Callback · {callback}")
            with st.expander("View transcript"):
                for turn in record.transcript:
                    st.text(f"{turn.role.title()} · {turn.text}")
            a, b = st.columns(2)
            if a.button("Mark unread" if record.read else "Mark as read", key="read_" + record.id):
                store.update(record.model_copy(update={"read": not record.read}))
                st.rerun()
            if b.button("Delete message", key="delete_" + record.id):
                store.delete(subscriber, record.id)
                audit("Message deleted")
                st.rerun()
    if not matching:
        st.info("No messages match this view." if records else "No confirmed messages yet.")


def priority_label(record):
    return {True: "Urgent", False: "Normal", None: "Unspecified"}[record.urgent]


def sms():
    title("SMS notification", "Simulated mobile preview · SMS delivery is disabled")
    messages = [record for record in subscriber_messages() if record.notification_status == "Preview ready"]
    with st.container(border=True, width=430):
        st.caption("MESSAGES")
        st.subheader("Personal Call Assistant")
        if messages:
            st.write("You have a new missed-call message from your Personal Call Assistant. "
                     "Sign in to your inbox to view it.")
            st.caption(f"Latest preview · {messages[0].created_at:%d %b %Y, %H:%M} GMT")
        else:
            st.info("No notifications to preview for this subscriber.")


def settings():
    title("Subscriber settings", SUBSCRIBERS[subscriber] + " · simulated provisioning")
    cfg = preferences(subscriber)
    with st.form("settings_form_" + subscriber):
        enabled = st.toggle("Enable personal call assistant", cfg["enabled"])
        greeting = st.text_input("Custom greeting", cfg["greeting"], max_chars=160)
        forwarding = st.multiselect("Forwarding conditions", TRIGGERS[:3], cfg["forwarding"])
        notifications = st.toggle("Create SMS previews", cfg["notifications"])
        retention = st.number_input("Message retention (days)", 1, 90, cfg["retention"])
        if st.form_submit_button("Save preferences", type="primary"):
            store.save_preferences(subscriber, dict(enabled=enabled, greeting=greeting.strip(), forwarding=forwarding,
                                                    notifications=notifications, retention=retention))
            subscriber_messages()
            audit("Subscriber preferences updated")
            st.success("Preferences saved.")


def dashboard():
    title("Operator dashboard", "Aggregated demonstration activity across fictional subscribers")
    calls = store.calls()
    records = [record for s in SUBSCRIBERS for record in subscriber_messages(s)]
    latency = [turn.total_s for call in calls for turn in call.response_latency]
    confirmed = sum(call.outcome == "Confirmed" for call in calls)
    failed = sum(call.outcome == "Failed" for call in calls)
    for column, (label, value) in zip(st.columns(4), [
        ("Calls handled", len(calls)), ("Messages in inboxes", len(records)),
        ("Confirmed messages", confirmed), ("Urgent messages", sum(r.urgent is True for r in records)),
    ]):
        column.metric(label, value)
    for column, (label, value) in zip(st.columns(4), [
        ("Average call duration", f"{mean(c.duration_s for c in calls):.2f} s" if calls else "—"),
        ("Average response time", f"{mean(latency):.2f} s" if latency else "—"),
        ("Successful sessions", confirmed), ("Failed sessions", failed),
    ]):
        column.metric(label, value)
    if calls:
        rows = pd.DataFrame([{
            "Call ID": c.id[:8], "Date (GMT)": c.created_at.date().isoformat(), "Voice service": service_name(c.provider),
            "Condition": c.forwarding_reason, "Outcome": c.outcome, "Duration (s)": c.duration_s,
            "Service interruptions": c.provider_errors,
            "Automatic recoveries": len(c.provider_transitions),
        } for c in calls])
        left, right = st.columns(2)
        with left:
            st.subheader("Forwarding conditions")
            st.bar_chart(rows["Condition"].value_counts())
        with right:
            st.subheader("Voice service usage")
            st.bar_chart(rows["Voice service"].value_counts())
        st.subheader("Daily call totals")
        st.bar_chart(rows.groupby("Date (GMT)").size())
        st.subheader("Recent call records")
        st.dataframe(rows.head(30), hide_index=True)
        st.download_button("Export call activity CSV", rows.to_csv(index=False), "demo_calls.csv", "text/csv")
    else:
        st.info("Complete a call to populate the dashboard.")
    st.subheader("Service availability")
    st.write(f"Demo running · {sum(c.provider_errors for c in calls)} service interruptions")
    switches = sum(len(c.provider_transitions) for c in calls)
    st.write(f"{switches} service recoveries across completed calls")
    st.subheader("Audit events")
    if S.audit:
        st.dataframe(pd.DataFrame(S.audit), hide_index=True)
    else:
        st.caption("No audit events yet.")


def health():
    title("Service availability", "Check the services and equipment for this demonstration")
    manager = S.real_provider_manager
    provider = S.active_call["provider"] if S.active_call else "See Live call for connection status" if voice_enabled() else "No active call"
    st.metric("Active voice service", service_name(provider))
    st.write("**Offline**", "Available · typed conversation and bundled audio")
    st.write("**Storage**", "Session storage (SQLite unavailable)" if S.storage_error else
             "Local SQLite available" if local else "Browser session storage available")
    st.write("**Carrier SIP and SMS**", "Simulated carrier and notification workflows")
    if st.button("Run Preflight Checks", type="primary"):
        with st.spinner("Checking voice service availability…"):
            manager.preflight()
    for mode in PRIORITY:
        health_status = manager.health[mode]
        with st.container(border=True):
            st.subheader(service_name(mode))
            if os.getenv("SHOWCASE_TECHNICAL_DIAGNOSTICS") == "1":
                with st.expander("Technical diagnostics"):
                    st.text(mode)
            st.write("**Credentials**", "Configured" if manager.configured(mode) else "Missing")
            labels = {"Models listed": "Available", "Recovery check passed": "Available",
                      "Live request succeeded": "Available", "Check failed": "Unavailable"}
            st.write("**Verified voice availability**", labels.get(health_status.availability, health_status.availability))
            extraction_status = manager.extraction_health[mode]
            st.write("**Message preparation**", labels.get(extraction_status.availability, extraction_status.availability))
            if extraction_status.last_error and os.getenv("SHOWCASE_TECHNICAL_DIAGNOSTICS") == "1":
                st.write("**Most recent extraction error**", extraction_status.last_error)
            if os.getenv("SHOWCASE_TECHNICAL_DIAGNOSTICS") == "1":
                st.write("**Circuit breakers**", f"Voice {manager.breakers[mode].state} · "
                         f"Extraction {manager.extraction_breakers[mode].state}")
            latest = health_status.last_success
            st.write("**Last successful check or request**", latest.strftime("%H:%M:%S UTC") if latest else "—")
            if os.getenv("SHOWCASE_TECHNICAL_DIAGNOSTICS") == "1":
                st.write("**Most recent error**", health_status.last_error or "—")
            latency = health_status.average
            st.write("**Average successful response time**", f"{latency:.2f} s" if latency is not None else "—")
    st.caption("Connection checks verify availability. A successful voice turn verifies playback. "
               "An unavailable service is checked again after a short delay.")
    simulation = S.simulated_provider_manager
    st.metric("Service recoveries this session", manager.switches + simulation.switches)
    st.subheader("Fallback events")
    events = sorted(manager.events + simulation.events, key=lambda event: event.timestamp, reverse=True)
    if events:
        st.dataframe(pd.DataFrame([{
            "From": service_name(event.previous), "To": service_name(event.active), "Operation": event.operation,
            "Source": "Simulation" if event.simulated else "Runtime", "Time (UTC)": event.timestamp.strftime("%H:%M:%S"),
        } for event in events]), hide_index=True)
    else:
        st.caption("No service recoveries in this session.")
    st.subheader("Microphone and playback")
    probe = st.audio_input("Record microphone check", sample_rate=16000)
    if probe:
        try:
            pcm_from_wav(probe.getvalue())
            st.success("Browser microphone audio received in the expected format.")
        except (ValueError, EOFError, wave.Error):
            st.warning("Recording invalid. Try again for one to sixty seconds.")
    st.audio(str(ASSET_DIR / "greeting.wav"))
    browser_speak("This is the Personal Call Assistant playback check.")


def ai_service_management():
    import asyncio
    import requests as http_requests
    from showcase_preflight import check_gemini
    from voice_language import ORPHEUS_ENGLISH, WHISPER_LANGUAGE_CHECK, english_voice

    title("AI Service Management", "Administrator-only provider credentials, routing, and model controls")
    cfg = load_ai_settings()
    manager = S.real_provider_manager

    with st.container(border=True):
        st.subheader("Preferred provider routing")
        mode = st.selectbox(
            "Routing configuration",
            ROUTING_MODES,
            index=ROUTING_MODES.index(cfg["routing_mode"]) if cfg["routing_mode"] in ROUTING_MODES else 0,
        )
        col1, col2 = st.columns(2)
        gemini_enabled = col1.toggle("Enable Gemini", value=bool(cfg["gemini_enabled"]))
        groq_enabled = col2.toggle("Enable Groq", value=bool(cfg["groq_enabled"]))
        if not gemini_enabled and not groq_enabled:
            st.warning("Both cloud providers are disabled. Offline demonstration mode is active.")

    c1, c2 = st.columns(2)
    with c1:
        with st.container(border=True):
            st.subheader("Gemini")
            gemini_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or ""
            st.write("**Credential status:**", mask_key(gemini_key))
            new_gemini_key = st.text_input("Replace Gemini API key", type="password", key="admin_gemini_key")
            if st.button("Save Gemini API key"):
                try:
                    save_api_key("GEMINI_API_KEY", new_gemini_key)
                    S.real_provider_manager = ProviderManager()
                    st.success("Gemini API key saved securely on backend.")
                    st.rerun()
                except ValueError as exc:
                    st.error(str(exc))
            gemini_model = st.text_input("Gemini Live model", value=cfg["gemini_live_model"], key="admin_gemini_model")
            g_health = manager.health["Gemini Live"]
            st.write("**Conversation & speech:**", g_health.availability)
            st.write("**Circuit breaker:**", manager.breakers["Gemini Live"].state)
            st.write("**Last successful request:**", g_health.last_success.strftime("%H:%M:%S UTC") if g_health.last_success else "—")
            st.write("**Rate-limit / error status:**", g_health.last_error or "OK")
            if st.button("Test Gemini Connection"):
                if not gemini_enabled:
                    st.info("Gemini is currently disabled.")
                elif not gemini_key:
                    st.error("Gemini API key is missing.")
                else:
                    try:
                        os.environ["GEMINI_LIVE_MODEL"] = gemini_model
                        asyncio.run(check_gemini(gemini_key))
                        st.success("Gemini Live handshake succeeded.")
                    except Exception as exc:
                        st.error(f"Gemini test failed ({type(exc).__name__}).")

    with c2:
        with st.container(border=True):
            st.subheader("Groq")
            groq_key = os.getenv("GROQ_API_KEY") or ""
            st.write("**Credential status:**", mask_key(groq_key))
            new_groq_key = st.text_input("Replace Groq API key", type="password", key="admin_groq_key")
            if st.button("Save Groq API key"):
                try:
                    save_api_key("GROQ_API_KEY", new_groq_key)
                    S.real_provider_manager = ProviderManager()
                    st.success("Groq API key saved securely on backend.")
                    st.rerun()
                except ValueError as exc:
                    st.error(str(exc))
            groq_stt = st.text_input("Groq STT model", value=cfg["groq_stt_model"], key="admin_groq_stt")
            groq_llm = st.text_input("Groq conversation model", value=cfg["groq_llm_model"], key="admin_groq_llm")
            groq_tts = st.text_input("Groq speech model", value=cfg["groq_tts_model"], key="admin_groq_tts")
            q_health = manager.health["Groq"]
            st.write("**Conversation & STT:**", q_health.availability)
            st.write("**Circuit breaker:**", manager.breakers["Groq"].state)
            st.write("**Last successful request:**", q_health.last_success.strftime("%H:%M:%S UTC") if q_health.last_success else "—")
            st.write("**Rate-limit / error status:**", q_health.last_error or "OK")
            if st.button("Test Groq Connection"):
                if not groq_enabled:
                    st.info("Groq is currently disabled.")
                elif not groq_key:
                    st.error("Groq API key is missing.")
                else:
                    try:
                        r = http_requests.get("https://api.groq.com/openai/v1/models",
                                              headers={"Authorization": f"Bearer {groq_key}"}, timeout=10)
                        if not r.ok:
                            st.error(f"Groq models check returned HTTP {r.status_code}.")
                        else:
                            ids = {m.get("id") for m in r.json().get("data", [])}
                            st.write("**STT available:**", groq_stt in ids and WHISPER_LANGUAGE_CHECK in ids)
                            st.write("**Conversation available:**", groq_llm in ids)
                            st.write("**Speech model visible:**", groq_tts in ids or ORPHEUS_ENGLISH in ids)
                            tts_resp = http_requests.post(
                                "https://api.groq.com/openai/v1/audio/speech",
                                headers={"Authorization": f"Bearer {groq_key}"},
                                json={"model": groq_tts, "voice": english_voice(os.getenv("GROQ_TTS_VOICE")),
                                      "input": "Connection check.", "response_format": "wav"},
                                timeout=12,
                            )
                            if tts_resp.ok:
                                st.success("Groq STT, conversation, and hosted speech are all available.")
                            elif tts_resp.status_code == 429:
                                st.warning("Groq STT and conversation are available; hosted speech is rate-limited (server-side speech recovery active).")
                            else:
                                st.warning(f"Groq STT/LLM available; hosted speech returned HTTP {tts_resp.status_code}.")
                    except http_requests.RequestException as exc:
                        st.error(f"Groq test failed ({type(exc).__name__}).")

    if st.button("Save Service Settings", type="primary"):
        saved_cfg = save_ai_settings({
            "gemini_enabled": gemini_enabled,
            "groq_enabled": groq_enabled,
            "routing_mode": mode,
            "gemini_live_model": gemini_model,
            "groq_stt_model": groq_stt,
            "groq_llm_model": groq_llm,
            "groq_tts_model": groq_tts,
        })
        S.real_provider_manager = ProviderManager()
        st.success(f"Saved routing mode: {saved_cfg['routing_mode']}. Changes apply safely on the next call.")


if S.storage_error:
    st.warning("Local SQLite could not be opened. This browser session is using temporary storage.")

{
    SHOWCASE_PAGE: showcase, PAGES[0]: overview, PAGES[1]: live_call, PAGES[2]: inbox, PAGES[3]: sms,
    PAGES[4]: settings, PAGES[5]: dashboard, PAGES[6]: health, PAGES[7]: ai_service_management,
}[page]()
