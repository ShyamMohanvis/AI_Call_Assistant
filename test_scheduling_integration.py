"""Comprehensive offline + FastAPI API + voice tool acceptance suite for Google scheduling integration."""
import asyncio
from datetime import UTC, datetime, time, timedelta
import os
from unittest.mock import Mock

from fastapi.testclient import TestClient
from livekit.agents import ToolError
import pytest

from journey import SUBSCRIBERS, CallLog, Draft, Message
from repository import SQLiteRepository
from scheduling.advisories import CompositeAdvisoryChecker
from scheduling.booking_repository import SchedulingRepository
from scheduling.config import policy_from_dict
from scheduling.coordinator import CallSchedulingDraft, SchedulerCore, SchedulingCoordinator
from scheduling.datetime_resolver import resolve_local_datetime, resolve_slot
from scheduling.google_calendar import parse_busy
from scheduling.intent import route_utterance
from scheduling.models import (
    AdvisoryResult, IntentExtraction, ManualBlock, Policy, Request, Slot, Unavailable,
)
from scheduling.oauth import GoogleOAuthService, requested_scopes
from scheduling.reconciliation import drain_outbox, run_reconciliation_pass
from scheduling.token_vault import TokenVault
from showcase_api import create_app
from showcase_store import ShowcaseStore
from voice_agent import MessageTaker
from voice_state import VoiceCall


class FakeGateway:
    def __init__(self, busy_fn=None, insert_fn=None, get_fn=None, calendars=None):
        self.busy_calls = 0
        self.insert_calls = 0
        self.get_calls = 0
        self._busy_fn = busy_fn or (lambda cals, win: [])
        self._insert_fn = insert_fn or self._default_insert
        self._get_fn = get_fn or (lambda cal, eid: None)
        self._calendars = calendars or [
            {"id": "work", "summary": "Work", "accessRole": "owner", "primary": True, "writable": True},
            {"id": "personal", "summary": "Personal", "accessRole": "reader", "primary": False, "writable": False},
        ]

    @staticmethod
    def _default_insert(cal, eid, req: Request):
        return {
            "id": eid,
            "status": "confirmed",
            "summary": req.title,
            "start": {"dateTime": req.slot.start.astimezone(UTC).isoformat()},
            "end": {"dateTime": req.slot.end.astimezone(UTC).isoformat()},
            "htmlLink": f"https://calendar.google.com/event?eid={eid}",
            "extendedProperties": {"private": {"pca_digest": req.digest()}},
            "attendees": ([{"email": req.attendee}] if req.attendee else []),
            "conferenceData": (
                {"entryPoints": [{"entryPointType": "video", "uri": "https://meet.google.com/abc-defg-hij"}]}
                if req.meet else {}
            ),
        }

    def list_calendars(self):
        return self._calendars

    def busy(self, calendars, window, *, include_transparent=False):
        self.busy_calls += 1
        return self._busy_fn(calendars, window)

    def get(self, calendar_id, event_id):
        self.get_calls += 1
        return self._get_fn(calendar_id, event_id)

    def insert(self, calendar_id, event_id, req):
        self.insert_calls += 1
        return self._insert_fn(calendar_id, event_id, req)


def _policy(sub="pilot-001", *, auto_book=False, live_writes=False, enabled=True, tasks=False):
    return Policy(
        subscriber=sub,
        calendar="work",
        calendars=("work", "personal"),
        tz="Asia/Kolkata",
        days=(0, 1, 2, 3, 4),
        opens=time(9, 0),
        closes=time(18, 0),
        buffer=15,
        notice=120,
        horizon=30,
        enabled=enabled,
        auto_book=auto_book,
        live_writes_enabled=live_writes,
        tasks_enabled=tasks,
    )


def _now():
    # Monday 2026-11-30 09:00 UTC (14:30 IST)
    return datetime(2026, 11, 30, 9, 0, tzinfo=UTC)


def test_intent_separation_messages_and_callbacks_never_trigger_booking():
    assert route_utterance(None, "Tell Akua the meeting is at 3 PM.").intent == "message"
    assert route_utterance(None, "Please ask her to call me back at 4 PM.").intent == "message"
    assert route_utterance(None, "Can we schedule a meeting tomorrow at 3 PM?").intent == "schedule"
    assert route_utterance("SCHED_OFFER", "The second one works cleanly.").intent == "choose_alternative"
    assert route_utterance("SCHED_READBACK", "Actually make it Tuesday.").intent == "correct"
    assert route_utterance("SCHED_READBACK", "Yes, schedule it.").intent == "affirm"
    assert route_utterance("SCHED_READBACK", "No, never mind.").intent == "decline"


def test_datetime_dst_gap_fold_and_ambiguity_guards():
    # America/New_York spring-forward non-existent 2:30 AM (2026-03-08)
    dt, err = resolve_local_datetime(datetime(2026, 3, 8, 2, 30), "America/New_York")
    assert dt is None and err == "DST_NONEXISTENT_TIME"

    # America/New_York fall-back repeated 1:30 AM (2026-11-01)
    dt_amb, err_amb = resolve_local_datetime(datetime(2026, 11, 1, 1, 30), "America/New_York")
    assert dt_amb is None and err_amb == "DST_AMBIGUOUS_FOLD"

    # Ambiguous bare "at 3" and "next Friday" ask clarification cleanly
    r1 = resolve_slot(date_phrase="tomorrow", time_phrase="3", duration_minutes=30, timezone_phrase=None, default_tz="Asia/Kolkata", default_duration=30, now_utc=_now())
    assert r1.status == "NEEDS_CLARIFICATION" and r1.reason_code == "AMBIGUOUS_AM_PM"
    r2 = resolve_slot(date_phrase="next Friday", time_phrase="3 PM", duration_minutes=30, timezone_phrase=None, default_tz="Asia/Kolkata", default_duration=30, now_utc=_now())
    assert r2.status == "NEEDS_CLARIFICATION" and r2.reason_code == "AMBIGUOUS_NEXT_WEEKDAY"


def test_freebusy_fail_closed_and_buffer_collision(tmp_path):
    # A01/A10: missing calendar or errors fails closed
    with pytest.raises(Unavailable):
        parse_busy({"calendars": {"work": {"busy": []}}}, ["work", "personal"])
    with pytest.raises(Unavailable):
        parse_busy({"calendars": {"work": {"busy": [], "errors": [{"reason": "notFound"}]}}}, ["work"])

    repo = SchedulingRepository(tmp_path / "sched.sqlite3")
    # Busy from 15:30 to 16:00 IST on 2026-12-01 (10:00..10:30 UTC)
    busy_slot = Slot(datetime(2026, 12, 1, 10, 0, tzinfo=UTC), datetime(2026, 12, 1, 10, 30, tzinfo=UTC))
    gw = FakeGateway(busy_fn=lambda cals, win: [busy_slot])
    core = SchedulerCore(gw, repo)
    pol = _policy()

    # A05: 15:00-15:30 IST fails due to 15-min buffer overlap with 15:30 IST meeting
    req_slot = Slot(datetime(2026, 12, 1, 9, 30, tzinfo=UTC), datetime(2026, 12, 1, 10, 0, tzinfo=UTC))
    free, _ = core.check_availability(pol, req_slot, _now())
    assert free is False

    # Offering alternatives skips busy + buffer window (earliest free after 15:30 is 16:15 IST = 10:45 UTC)
    alts = core.alternatives(pol, req_slot, _now(), limit=3)
    assert len(alts) == 3
    assert all(not core.padded(pol, a).overlaps(busy_slot) for a in alts)


def test_conflict_negotiation_version_invalidation_and_idempotent_booking(tmp_path):
    db = tmp_path / "book.sqlite3"
    repo = SchedulingRepository(db)
    busy_slot = Slot(datetime(2026, 12, 1, 9, 30, tzinfo=UTC), datetime(2026, 12, 1, 10, 30, tzinfo=UTC))
    gw = FakeGateway(busy_fn=lambda cals, win: [busy_slot])
    core = SchedulerCore(gw, repo, CompositeAdvisoryChecker(repo))
    coord = SchedulingCoordinator(core, repo)
    pol = _policy(auto_book=True, live_writes=True)
    draft = CallSchedulingDraft()

    # Request busy 15:00 IST on 2026-12-01 (09:30 UTC) -> CONFLICT -> OFFER alternatives
    r1, p1 = coord.handle_turn(
        policy=pol, draft=draft, call_id="call-1", now_utc=_now(), caller_verified=True,
        extraction=IntentExtraction(intent="schedule", date_phrase="2026-12-01", time_phrase="3:00 PM", duration_minutes=30, purpose="Project sync"),
    )
    assert ("unavailable" in r1.lower() or "available" in r1.lower()) and draft.state == "SCHED_OFFER" and len(draft.offered_alternatives) >= 1 and p1 is None

    # Pick option 1 -> readback -> confirm -> BOOKED
    r2, _ = coord.handle_turn(
        policy=pol, draft=draft, call_id="call-1", now_utc=_now(), caller_verified=True,
        extraction=IntentExtraction(intent="choose_alternative", alternative_index=1),
    )
    assert draft.state == "SCHED_READBACK" and "shall i schedule it" in r2.lower()
    old_digest = draft.confirmation_digest
    old_version = draft.version

    # Correction mid-readback invalidates confirmation digest and bumps version (A13)
    coord.handle_turn(
        policy=pol, draft=draft, call_id="call-1", now_utc=_now(), caller_verified=True,
        extraction=IntentExtraction(intent="correct", time_phrase="5:00 PM"),
    )
    assert draft.version > old_version and draft.confirmation_digest != old_digest

    # Confirm updated slot -> real insert + one BOOKED outcome
    r3, proj = coord.handle_turn(
        policy=pol, draft=draft, call_id="call-1", now_utc=_now(), caller_verified=True,
        extraction=IntentExtraction(intent="affirm"),
    )
    assert draft.state == "SCHED_BOOKED" and proj is not None and proj.status == "BOOKED"
    assert gw.insert_calls == 1 and "scheduled" in r3.lower()

    # Duplicate commit with same key reconciles without inserting a second Google event (A16)
    req = Request(key=draft.request_id, subscriber="pilot-001", slot=draft.slot, title="Project sync", target_calendar_id="work", version=draft.version)
    gw._get_fn = lambda cal, eid: FakeGateway._default_insert(cal, eid, req)
    second = core.book(pol, req, _now(), confirmed_digest=req.digest(), authorized=True, advisories_resolved=True)
    assert second["status"] == "BOOKED" and gw.insert_calls == 1


def test_unknown_caller_pending_approval_and_outbox_consolidation(tmp_path):
    db = tmp_path / "inbox.sqlite3"
    srepo = SchedulingRepository(db)
    mrepo = SQLiteRepository(db)
    gw = FakeGateway()
    core = SchedulerCore(gw, srepo, CompositeAdvisoryChecker(srepo))
    coord = SchedulingCoordinator(core, srepo)
    pol = _policy(auto_book=True, live_writes=True)
    draft = CallSchedulingDraft()

    coord.handle_turn(
        policy=pol, draft=draft, call_id="call-u1", now_utc=_now(), caller_verified=False,
        extraction=IntentExtraction(intent="schedule", date_phrase="2026-12-01", time_phrase="4:30 PM", purpose="Demo call"),
    )
    assert draft.state == "SCHED_READBACK"
    speech, proj = coord.handle_turn(
        policy=pol, draft=draft, call_id="call-u1", now_utc=_now(), caller_verified=False,
        extraction=IntentExtraction(intent="affirm"),
    )
    # Unknown caller cannot auto-book (A14): zero Google writes, PENDING_APPROVAL saved + projected onto consolidated message
    assert gw.insert_calls == 0 and draft.state == "SCHED_PENDING" and proj.status == "PENDING_APPROVAL"
    assert "not booked" in speech.lower() or "isn't booked" in speech.lower()

    log = CallLog(id="call-u1", subscriber_id="pilot-001", forwarding_reason="No answer", duration_s=18.0, outcome="Confirmed", provider="Gemini Live", response_latency=[], provider_errors=0, created_at=datetime.now(UTC))
    msg = Message(id="call-u1", subscriber_id="pilot-001", forwarding_reason="No answer", transcript=[{"role": "caller", "text": "Book 4:30 PM"}], summary="Demo call", duration_s=18.0, confirmed=True, provider="Gemini Live", response_latency=[], notification_status="Preview ready", created_at=datetime.now(UTC))
    mrepo.finish(log, msg)
    assert drain_outbox(srepo, mrepo) == 1
    saved = mrepo.messages("pilot-001")
    assert len(saved) == 1 and len(saved[0].bookings) == 1 and saved[0].bookings[0]["status"] == "PENDING_APPROVAL"


def test_uncertain_write_timeout_reconciliation_and_advisory_blocks(tmp_path):
    db = tmp_path / "recon.sqlite3"
    repo = SchedulingRepository(db)

    def timeout_insert(cal, eid, req):
        raise TimeoutError("simulated timeout after accepted")

    gw = FakeGateway(insert_fn=timeout_insert)
    core = SchedulerCore(gw, repo)
    pol = _policy(auto_book=True, live_writes=True)
    repo.save_policy("pilot-001", {
        "scheduling_enabled": True,
        "live_google_writes_enabled": True,
        "automatic_booking_enabled": True,
        "target_calendar_id": "work",
        "selected_calendars": ["work"],
        "timezone": "Asia/Kolkata",
    })
    slot = Slot(datetime(2026, 12, 2, 10, 0, tzinfo=UTC), datetime(2026, 12, 2, 10, 30, tzinfo=UTC))
    req = Request(key="req-rec-1", subscriber="pilot-001", slot=slot, title="Board check", target_calendar_id="work", version=1)
    repo.upsert_request(
        subscriber_id="pilot-001", request_id="req-rec-1", call_id="c-rec", version=1, status="WRITING",
        payload={"request_id": "req-rec-1", "summary": "Board check"}, target_calendar_id="work",
        start_utc=slot.start.isoformat(), end_utc=slot.end.isoformat(), timezone="Asia/Kolkata",
    )

    out = core.book(pol, req, _now(), confirmed_digest=req.digest(), authorized=True, advisories_resolved=True)
    assert out["status"] == "PENDING_RECONCILIATION"

    # Now remote event actually exists -> reconciler marks BOOKED cleanly with ZERO duplicate inserts (A17)
    gw._get_fn = lambda cal, eid: FakeGateway._default_insert(cal, eid, req)
    res_list = run_reconciliation_pass(repo, lambda sub: gw, now_utc=_now() + timedelta(minutes=1))
    assert res_list and res_list[0]["status"] == "BOOKED" and gw.insert_calls == 1

    # Unresolved Gmail advisory blocks auto-booking even when FreeBusy is clear (A09)
    repo.save_advisory_blocks("pilot-001", "gmail", [{
        "external_ref": "mail-1", "start_utc": slot.start.isoformat(), "end_utc": slot.end.isoformat(), "approved_hard_block": False,
    }], ttl_minutes=60)
    pol_adv = Policy(subscriber="pilot-001", calendar="work", calendars=("work",), enabled=True, auto_book=True, live_writes_enabled=True, gmail_enabled=True)
    adv_res = CompositeAdvisoryChecker(repo).check(pol_adv, slot)
    assert adv_res.advisories_resolved is False and "GMAIL_UNRESOLVED_ADVISORY" in adv_res.pending_reasons


def test_vault_oauth_state_replay_and_role_isolation(tmp_path, monkeypatch):
    vault = TokenVault(vault_dir=tmp_path / "vault", key_file=tmp_path / "vault.key")
    ref = vault.save_secret("pilot-001", {"access_token": "tok123", "refresh_token": "ref456"})
    assert vault.load_secret(ref)["refresh_token"] == "ref456"

    repo = SchedulingRepository(tmp_path / "api.sqlite3")
    oauth = GoogleOAuthService(repo, vault)
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_ID", "demo-client.apps.googleusercontent.com")
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_SECRET", "demo-secret-value")
    auth = oauth.build_authorization_url(
        subscriber_id="pilot-001", session_token="sess-abc",
        redirect_uri="http://127.0.0.1:8770/api/scheduling/google/callback",
        scopes=requested_scopes(include_write_owned=True),
    )
    from urllib.parse import parse_qs, urlsplit
    state_val = parse_qs(urlsplit(auth["auth_url"]).query)["state"][0]
    # Wrong session rejected; right session succeeds once, replay rejected (A29)
    assert repo.consume_oauth_state(state_val, session_token="wrong-sess") is None
    # Re-create & verify one-time atomic consume
    auth2 = oauth.build_authorization_url(
        subscriber_id="pilot-001", session_token="sess-abc",
        redirect_uri="http://127.0.0.1:8770/api/scheduling/google/callback",
        scopes=requested_scopes(),
    )
    st2 = parse_qs(urlsplit(auth2["auth_url"]).query)["state"][0]
    assert repo.consume_oauth_state(st2, session_token="sess-abc")["subscriber_id"] == "pilot-001"
    assert repo.consume_oauth_state(st2, session_token="sess-abc") is None

    # API caller role rejected (A19) and subscriber/operator health works safely
    db_file = tmp_path / "gw.sqlite3"
    store = ShowcaseStore(db_file)
    app = create_app(db_file)
    client = TestClient(app, base_url="http://127.0.0.1:8770")

    op_tkt, _ = store.issue("operator", "pilot-001", "delivery")
    call_tkt, _ = store.issue("caller", "pilot-001", "delivery")
    op_tok = client.post("/api/exchange", json={"ticket": op_tkt}, headers={"Origin": "http://127.0.0.1:8770"}).json()["token"]
    caller_tok = client.post("/api/exchange", json={"ticket": call_tkt}, headers={"Origin": "http://127.0.0.1:8770"}).json()["token"]

    assert client.get("/api/subscriber/scheduling/settings", headers={"Authorization": f"Bearer {caller_tok}"}).status_code == 403
    assert client.get("/api/operator/scheduling/health", headers={"Authorization": f"Bearer {caller_tok}"}).status_code == 403

    r_set = client.get("/api/subscriber/scheduling/settings", headers={"Authorization": f"Bearer {op_tok}"})
    assert r_set.status_code == 200 and r_set.json()["policy"]["scheduling_enabled"] is False
    # Cannot enable scheduling while disconnected
    r_bad = client.patch(
        "/api/subscriber/scheduling/settings",
        headers={"Authorization": f"Bearer {op_tok}", "Origin": "http://127.0.0.1:8770"},
        json={"scheduling_enabled": True},
    )
    assert r_bad.status_code == 422


def test_voice_tool_feature_off_and_premature_affirm_guard(tmp_path):
    db = tmp_path / "voice.sqlite3"
    # Feature OFF (default): zero Google calls, returns safe message instruction (A33)
    call_off = VoiceCall("v-off", "pilot-001", "No answer", True, require_consent=False, scheduling_enabled=False)
    call_off.disclosed = True
    agent_off = MessageTaker(call_off, sched_db_path=db, gateway_factory=lambda _p: (_ for _ in ()).throw(AssertionError("Must not call Google")))
    res_off = asyncio.run(agent_off.schedule_appointment(intent="schedule", date_phrase="tomorrow", time_phrase="3 PM"))
    assert "not enabled" in res_off.lower()

    # Feature ON + premature affirm before readback raises ToolError
    srepo = SchedulingRepository(db)
    srepo.save_connection("pilot-001", status="CONNECTED", granted_scopes=["https://www.googleapis.com/auth/calendar.events.freebusy"])
    srepo.save_policy("pilot-001", {"scheduling_enabled": True, "target_calendar_id": "work", "required_calendar_ids": ["work"]})
    call_on = VoiceCall("v-on", "pilot-001", "No answer", True, require_consent=False, scheduling_enabled=True)
    call_on.disclosed = True
    agent_on = MessageTaker(call_on, sched_db_path=db, gateway_factory=lambda _p: FakeGateway())
    with pytest.raises(ToolError):
        asyncio.run(agent_on.schedule_appointment(intent="affirm"))


def test_top_level_oauth_launch_cookie_binding_and_callback(tmp_path, monkeypatch):
    from urllib.parse import parse_qs, urlsplit
    import requests as std_requests

    db_file = tmp_path / "oauth_flow.sqlite3"
    monkeypatch.setenv("VOICE_DB_PATH", str(db_file))
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_ID", "demo-client.apps.googleusercontent.com")
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_SECRET", "demo-secret-value")
    test_vault = TokenVault(vault_dir=tmp_path / "vault", key_file=tmp_path / "vault.key")
    monkeypatch.setattr("scheduling.routes.TokenVault", lambda: test_vault)

    store = ShowcaseStore(db_file)
    app = create_app(db_file)
    client = TestClient(app, base_url="http://127.0.0.1:8770")

    op_tkt, _ = store.issue("operator", "pilot-001", "delivery")
    call_tkt, _ = store.issue("caller", "pilot-001", "delivery")
    op_tok = client.post("/api/exchange", json={"ticket": op_tkt}, headers={"Origin": "http://127.0.0.1:8770"}).json()["token"]
    call_tok = client.post("/api/exchange", json={"ticket": call_tkt}, headers={"Origin": "http://127.0.0.1:8770"}).json()["token"]

    # Caller role cannot initiate OAuth connect
    r_forbid = client.post(
        "/api/subscriber/scheduling/google/connect",
        headers={"Authorization": f"Bearer {call_tok}", "Origin": "http://127.0.0.1:8770"},
        json={"include_write_owned": True},
    )
    assert r_forbid.status_code == 403

    # Owner receives short-lived top-level /api/scheduling/google/start?launch=... URL (no iframe cookie needed)
    r_conn = client.post(
        "/api/subscriber/scheduling/google/connect",
        headers={"Authorization": f"Bearer {op_tok}", "Origin": "http://127.0.0.1:8770"},
        json={"include_write_owned": True, "include_tasks": True, "include_contacts": True, "include_gmail": True},
    )
    assert r_conn.status_code == 200
    start_url = r_conn.json()["start_url"]
    assert "/api/scheduling/google/start?launch=" in start_url
    assert "pca_sched_oauth" not in r_conn.cookies

    # Top-level GET /api/scheduling/google/start sets HttpOnly cookie and 302-redirects to Google
    r_start = client.get(start_url, follow_redirects=False)
    assert r_start.status_code == 302
    assert r_start.headers["location"].startswith("https://accounts.google.com/o/oauth2/v2/auth")
    assert "pca_sched_oauth" in r_start.cookies

    # Replaying the one-time launch token fails cleanly (403)
    assert client.get(start_url, follow_redirects=False).status_code == 403

    # Extract state from Location; verify callback without cookie fails (403) using a fresh client without cookies
    auth_qs = parse_qs(urlsplit(r_start.headers["location"]).query)
    state_param = auth_qs["state"][0]
    clean_client = TestClient(app, base_url="http://127.0.0.1:8770")
    assert clean_client.get(f"/api/scheduling/google/callback?state={state_param}&code=fake_code").status_code == 403

    # Mock Google token exchange + userinfo and verify callback WITH cookie succeeds cleanly
    class _MockResp:
        def __init__(self, status_code, payload):
            self.status_code = status_code
            self.ok = status_code < 400
            self._payload = payload
            self.headers = {"content-type": "application/json"}

        def json(self):
            return self._payload

    monkeypatch.setattr(
        std_requests,
        "post",
        lambda url, data=None, timeout=10, **kw: _MockResp(
            200,
            {
                "access_token": "mock-access-tok",
                "refresh_token": "mock-refresh-tok",
                "expires_in": 3600,
                "scope": "openid https://www.googleapis.com/auth/userinfo.email https://www.googleapis.com/auth/calendar.calendarlist.readonly https://www.googleapis.com/auth/calendar.events.freebusy https://www.googleapis.com/auth/calendar.events.owned https://www.googleapis.com/auth/tasks.readonly https://www.googleapis.com/auth/contacts.readonly https://www.googleapis.com/auth/gmail.readonly",
            },
        ),
    )
    monkeypatch.setattr(
        std_requests,
        "get",
        lambda url, headers=None, timeout=6, **kw: _MockResp(200, {"sub": "sub-12345", "email": "alice.test@gmail.com"}),
    )

    r_cb = client.get(f"/api/scheduling/google/callback?state={state_param}&code=fake_auth_code")
    assert r_cb.status_code == 200 and "Google Connected" in r_cb.text
    # Replay of callback with same state rejects cleanly (cookie cleared -> 403, or state consumed -> 400)
    assert client.get(f"/api/scheduling/google/callback?state={state_param}&code=fake_auth_code").status_code in (400, 403)
    assert client.get(
        f"/api/scheduling/google/callback?state={state_param}&code=fake_auth_code",
        headers={"Cookie": f"pca_sched_oauth={r_start.cookies['pca_sched_oauth']}"},
    ).status_code == 400

    # Open-browser helper enforces owner role and opens /api/scheduling/google/start?launch=...
    launched = []
    monkeypatch.setattr("scheduling.routes.webbrowser.open", lambda url, new=0: launched.append(url) or True)
    assert client.post(
        "/api/subscriber/scheduling/google/open-browser",
        headers={"Authorization": f"Bearer {call_tok}", "Origin": "http://127.0.0.1:8770"},
        json={"include_write_owned": True},
    ).status_code == 403
    r_ob = client.post(
        "/api/subscriber/scheduling/google/open-browser",
        headers={"Authorization": f"Bearer {op_tok}", "Origin": "http://127.0.0.1:8770"},
        json={"include_write_owned": True, "include_tasks": True, "include_contacts": True, "include_gmail": True},
    )
    assert r_ob.status_code == 200 and r_ob.json()["opened"] is True
    assert len(launched) == 1 and "/api/scheduling/google/start?launch=" in launched[0]

    # Settings now reports CONNECTED with all requested scopes
    r_after = client.get("/api/subscriber/scheduling/settings", headers={"Authorization": f"Bearer {op_tok}"}).json()
    assert r_after["connection"]["raw_status"] == "CONNECTED"
    assert r_after["connection"]["status"] == "READY_READ_ONLY"
    assert "https://www.googleapis.com/auth/gmail.readonly" in r_after["connection"]["granted_scopes"]

