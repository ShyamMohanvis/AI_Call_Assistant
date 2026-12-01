"""Role-scoped FastAPI routes for subscriber Google OAuth, scheduling settings, preview, and request approval."""
from datetime import UTC, datetime, timedelta
import html
import logging
import secrets
from typing import Any
import webbrowser

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from journey import SUBSCRIBERS
from showcase_config import local_origin
from voice_config import db_path

from .advisories import (
    CompositeAdvisoryChecker,
    lookup_contact_emails,
    query_google_tasks_due_dates,
    refresh_gmail_advisory_index,
)
from .booking_repository import SchedulingRepository
from .config import parse_iso_utc, policy_from_dict
from .coordinator import SchedulerCore
from .datetime_resolver import resolve_slot
from .google_calendar import GoogleCalendarGateway, build_calendar_service
from .models import Request as SchedRequest, Slot, Unavailable, utc
from .oauth import (
    ALLOWED_SCHEDULING_SCOPES,
    CALENDAR_FREEBUSY_SCOPE,
    CALENDAR_LIST_SCOPE,
    CALENDAR_WRITE_ALL_SCOPE,
    CALENDAR_WRITE_OWNED_SCOPE,
    CONTACTS_READ_SCOPE,
    GMAIL_READ_SCOPE,
    TASKS_READ_SCOPE,
    GoogleOAuthService,
    load_oauth_client_config,
    requested_scopes,
    save_oauth_client_config,
)
from .reconciliation import drain_outbox
from .token_vault import TokenVault

LOG = logging.getLogger("scheduling.routes")
OAUTH_COOKIE = "pca_sched_oauth"


class OAuthClientBody(BaseModel):
    client_id: str = Field(min_length=10, max_length=256)
    client_secret: str = Field(min_length=6, max_length=256)


class ConnectBody(BaseModel):
    include_write_owned: bool = False
    include_write_all: bool = False
    include_tasks: bool = False
    include_contacts: bool = False
    include_gmail: bool = False
    force_consent: bool = False


class PreviewBody(BaseModel):
    date_phrase: str = Field(min_length=1, max_length=120)
    time_phrase: str = Field(min_length=1, max_length=120)
    duration_minutes: int | None = Field(default=None, ge=5, le=120)
    timezone_phrase: str | None = Field(default=None, max_length=80)


class ManualBlockBody(BaseModel):
    start_utc: str = Field(min_length=10, max_length=64)
    end_utc: str = Field(min_length=10, max_length=64)
    reason_code: str = Field(default="OWNER_BLOCK", max_length=48)


class ApproveBody(BaseModel):
    expected_version: int = Field(ge=1)


def create_scheduling_router(store, auth_dep) -> APIRouter:
    router = APIRouter()
    repo = SchedulingRepository(db_path())
    vault = TokenVault()
    oauth = GoogleOAuthService(repo, vault)

    def require_owner(grant: dict) -> str:
        # Caller QR tokens are strictly denied owner scheduling access.
        if grant.get("role") not in ("operator", "subscriber"):
            raise HTTPException(403, "This session cannot access subscriber scheduling.")
        sub_id = grant.get("subscriber")
        if sub_id not in SUBSCRIBERS:
            raise HTTPException(403, "Unknown subscriber")
        return sub_id

    def _effective_status(conn: dict, policy: dict) -> str:
        st = conn.get("status", "DISCONNECTED")
        if st != "CONNECTED":
            return st
        scopes = set(conn.get("granted_scopes") or [])
        has_write = CALENDAR_WRITE_OWNED_SCOPE in scopes or CALENDAR_WRITE_ALL_SCOPE in scopes
        if policy.get("live_google_writes_enabled") and has_write and policy.get("target_calendar_id"):
            return "READY_WRITE"
        if CALENDAR_FREEBUSY_SCOPE in scopes:
            return "READY_READ_ONLY"
        return "RECONNECT_REQUIRED"

    def _gateway_for(subscriber_id: str, timeout_s: int = 6) -> GoogleCalendarGateway | None:
        creds = oauth.get_credentials(subscriber_id)
        if creds is None:
            return None
        return GoogleCalendarGateway(lambda c=creds, t=timeout_s: build_calendar_service(c, timeout_seconds=t))

    @router.get("/api/subscriber/scheduling/settings")
    def get_scheduling_settings(grant=Depends(auth_dep)):
        sub_id = require_owner(grant)
        conn = repo.get_connection(sub_id)
        version, policy = repo.get_policy(sub_id)
        blocks = [
            {
                "block_id": b.block_id,
                "start_utc": b.start_utc.isoformat(),
                "end_utc": b.end_utc.isoformat(),
                "reason_code": b.reason_code,
            }
            for b in repo.list_manual_blocks(sub_id)
        ]
        cid, _ = load_oauth_client_config(vault)
        return {
            "subscriber_id": sub_id,
            "connection": {
                "status": _effective_status(conn, policy),
                "raw_status": conn["status"],
                "masked_email": conn["masked_email"],
                "granted_scopes": conn["granted_scopes"],
                "updated_at_utc": conn["updated_at_utc"],
                "oauth_client_configured": bool(cid),
                "redirect_uri": f"{local_origin()}/api/scheduling/google/callback",
            },
            "version": version,
            "policy": policy,
            "manual_blocks": blocks,
        }

    @router.patch("/api/subscriber/scheduling/settings")
    async def patch_scheduling_settings(request: Request, grant=Depends(auth_dep)):
        sub_id = require_owner(grant)
        body = await request.json()
        expected_version = body.get("expected_version")
        updates = body.get("policy") if isinstance(body.get("policy"), dict) else body
        if not isinstance(updates, dict):
            raise HTTPException(422, "Invalid scheduling settings payload")

        conn = repo.get_connection(sub_id)
        scopes = set(conn.get("granted_scopes") or [])
        if updates.get("scheduling_enabled"):
            if conn["status"] != "CONNECTED" or CALENDAR_FREEBUSY_SCOPE not in scopes:
                raise HTTPException(422, "Connect Google Calendar availability access before enabling scheduling.")
        if updates.get("live_google_writes_enabled"):
            has_write = CALENDAR_WRITE_OWNED_SCOPE in scopes or CALENDAR_WRITE_ALL_SCOPE in scopes
            if not has_write:
                raise HTTPException(422, "Grant Google Calendar write permission before enabling live event writes.")

        try:
            next_ver, saved = repo.save_policy(sub_id, updates, expected_version=expected_version)
        except ValueError as exc:
            msg = str(exc)
            if msg == "VERSION_CONFLICT":
                raise HTTPException(409, "Scheduling policy was modified concurrently. Refresh and retry.")
            raise HTTPException(422, msg)
        repo.audit(sub_id, None, grant["role"], "POLICY_UPDATED", f"v{next_ver}")
        return {"version": next_ver, "policy": saved, "status": _effective_status(conn, saved)}

    @router.post("/api/subscriber/scheduling/oauth-client")
    def set_oauth_client(body: OAuthClientBody, request: Request, grant=Depends(auth_dep)):
        sub_id = require_owner(grant)
        if not request.state.local:
            raise HTTPException(403, "OAuth client credentials can only be configured from the local workstation.")
        save_oauth_client_config(body.client_id, body.client_secret, vault)
        repo.audit(sub_id, None, grant["role"], "OAUTH_CLIENT_CONFIGURED", "VAULT_SAVED")
        return {"ok": True, "oauth_client_configured": True}

    @router.post("/api/subscriber/scheduling/google/connect")
    def start_google_connect(body: ConnectBody, request: Request, grant=Depends(auth_dep)):
        sub_id = require_owner(grant)
        if not request.state.local:
            raise HTTPException(403, "Google OAuth setup must run from the local workstation.")
        cid, csec = load_oauth_client_config(vault)
        if not cid or not csec:
            raise HTTPException(422, "Configure your Google OAuth Client ID & Secret first.")
        redirect_uri = f"{local_origin()}/api/scheduling/google/callback"
        scopes = requested_scopes(
            include_write_owned=body.include_write_owned,
            include_write_all=body.include_write_all,
            include_tasks=body.include_tasks,
            include_contacts=body.include_contacts,
            include_gmail=body.include_gmail,
        )
        clean_scopes = [s for s in scopes if s in ALLOWED_SCHEDULING_SCOPES]
        if not clean_scopes:
            raise HTTPException(422, "No permitted Google scopes requested.")
        raw_launch = secrets.token_urlsafe(32)
        repo.create_oauth_launch(
            raw_launch=raw_launch,
            subscriber_id=sub_id,
            scopes=clean_scopes,
            force_consent=body.force_consent,
            redirect_uri=redirect_uri,
            ttl_seconds=900,
        )
        start_url = f"{local_origin()}/api/scheduling/google/start?launch={raw_launch}"
        return JSONResponse({"start_url": start_url, "auth_url": start_url, "scopes": clean_scopes, "redirect_uri": redirect_uri})

    @router.post("/api/subscriber/scheduling/google/open-browser")
    def open_google_connect_in_system_browser(body: ConnectBody, request: Request, grant=Depends(auth_dep)):
        sub_id = require_owner(grant)
        if not request.state.local:
            raise HTTPException(403, "Desktop browser launch is only allowed from the local workstation.")
        cid, csec = load_oauth_client_config(vault)
        if not cid or not csec:
            raise HTTPException(422, "Configure your Google OAuth Client ID & Secret first.")
        redirect_uri = f"{local_origin()}/api/scheduling/google/callback"
        scopes = requested_scopes(
            include_write_owned=body.include_write_owned,
            include_write_all=body.include_write_all,
            include_tasks=body.include_tasks,
            include_contacts=body.include_contacts,
            include_gmail=body.include_gmail,
        )
        clean_scopes = [s for s in scopes if s in ALLOWED_SCHEDULING_SCOPES]
        if not clean_scopes:
            raise HTTPException(422, "No permitted Google scopes requested.")
        raw_launch = secrets.token_urlsafe(32)
        repo.create_oauth_launch(
            raw_launch=raw_launch,
            subscriber_id=sub_id,
            scopes=clean_scopes,
            force_consent=body.force_consent,
            redirect_uri=redirect_uri,
            ttl_seconds=900,
        )
        start_url = f"{local_origin()}/api/scheduling/google/start?launch={raw_launch}"
        opened = webbrowser.open(start_url, new=2)
        return JSONResponse({"opened": bool(opened), "start_url": start_url, "scopes": clean_scopes})

    @router.get("/api/scheduling/google/start")
    def initiate_google_oauth(request: Request, launch: str = ""):
        if not request.state.local:
            raise HTTPException(404, "Not found")
        if not launch:
            return HTMLResponse(
                "<!doctype html><html><body><h2>Session required</h2><p>Start Connect Google again from Personal Call Assistant Settings.</p></body></html>",
                status_code=403,
            )
        consumed = repo.consume_oauth_launch(launch)
        if not consumed:
            LOG.warning("Google OAuth /start rejected: missing, expired, or already used launch token")
            return HTMLResponse(
                "<!doctype html><html><body><h2>OAuth launch expired or already used</h2><p>Return to Personal Call Assistant Settings and click Connect Google again.</p></body></html>",
                status_code=403,
            )
        bind_secret = secrets.token_urlsafe(32)
        try:
            result = oauth.build_authorization_url(
                subscriber_id=consumed["subscriber_id"],
                session_token=bind_secret,
                redirect_uri=consumed["redirect_uri"],
                scopes=consumed["scopes"],
                force_consent=consumed["force_consent"],
            )
        except RuntimeError as exc:
            if str(exc) == "GOOGLE_OAUTH_CLIENT_NOT_CONFIGURED":
                return HTMLResponse("<!doctype html><html><body><h2>OAuth credentials not configured</h2></body></html>", status_code=422)
            return HTMLResponse("<!doctype html><html><body><h2>Could not start Google OAuth flow</h2></body></html>", status_code=500)

        resp = RedirectResponse(url=result["auth_url"], status_code=302)
        resp.set_cookie(
            key=OAUTH_COOKIE,
            value=bind_secret,
            max_age=900,
            httponly=True,
            samesite="lax",
            path="/api/scheduling/google/callback",
        )
        return resp

    @router.get("/api/scheduling/google/callback")
    async def google_oauth_callback(
        request: Request,
        state: str = "",
        code: str = "",
        error: str = "",
    ):
        if not request.state.local:
            raise HTTPException(404, "Not found")
        session_cookie = request.cookies.get(OAUTH_COOKIE)
        if not session_cookie:
            LOG.warning("Google OAuth /callback missing binding cookie")
            return HTMLResponse(
                "<!doctype html><html><body><h2>Session required</h2><p>Start Connect Google again from Personal Call Assistant Settings.</p></body></html>",
                status_code=403,
            )
        if error:
            if state:
                repo.consume_oauth_state(state, session_token=session_cookie)
            LOG.warning("Google OAuth /callback denied or cancelled: %s", error)
            safe_err = html.escape(error)
            return HTMLResponse(
                f"<!doctype html><html><body><h2>Google authorisation not completed</h2><p>{safe_err}</p><script>window.opener?.postMessage({{type:'pca-google-oauth',ok:false,error:{safe_err!r}}}, '*');</script></body></html>",
                status_code=400,
            )
        if not state or not code:
            raise HTTPException(400, "Missing state or code")
        try:
            out = await run_in_threadpool(oauth.handle_callback, code=code, raw_state=state, session_token=session_cookie)
        except ValueError:
            LOG.warning("Google OAuth /callback state invalid or expired")
            return HTMLResponse(
                "<!doctype html><html><body><h2>Invalid or expired OAuth state</h2><p>Close this window and click Connect Google again.</p></body></html>",
                status_code=400,
            )
        except RuntimeError as exc:
            LOG.warning("Google OAuth /callback runtime failure: %s", str(exc))
            safe_msg = html.escape(str(exc))
            return HTMLResponse(
                f"<!doctype html><html><body><h2>Could not finish connecting Google</h2><p>{safe_msg}</p></body></html>",
                status_code=502,
            )

        masked = html.escape(out.get("masked_email") or "Google Account")
        page = (
            "<!doctype html><html><body style='font-family:system-ui;padding:24px;background:#F8F7F2;color:#20211D'>"
            "<h2>Google Connected</h2>"
            f"<p>Authorised <strong>{masked}</strong> cleanly. You can close this window.</p>"
            "<script>try{window.opener?.postMessage({type:'pca-google-oauth',ok:true}, '*');}catch(e){}setTimeout(()=>window.close(),700);</script>"
            "</body></html>"
        )
        resp = HTMLResponse(page)
        resp.delete_cookie(OAUTH_COOKIE, path="/api/scheduling/google/callback")
        return resp

    @router.post("/api/subscriber/scheduling/google/disconnect")
    async def google_disconnect(grant=Depends(auth_dep)):
        sub_id = require_owner(grant)
        res = await run_in_threadpool(oauth.disconnect, sub_id, grant["role"])
        return res

    @router.get("/api/subscriber/scheduling/calendars")
    async def list_owner_calendars(grant=Depends(auth_dep)):
        sub_id = require_owner(grant)
        gw = await run_in_threadpool(_gateway_for, sub_id, 6)
        if gw is None:
            raise HTTPException(409, "Google account is not connected.")
        try:
            items = await run_in_threadpool(gw.list_calendars)
        except Exception as exc:
            LOG.warning("Calendar list failed for %s: %s", sub_id, type(exc).__name__)
            raise HTTPException(503, "Could not list Google calendars. Verify scopes or reconnect.")
        return {"calendars": items}

    @router.post("/api/subscriber/scheduling/preview")
    async def preview_availability(body: PreviewBody, grant=Depends(auth_dep)):
        sub_id = require_owner(grant)
        _, raw_policy = repo.get_policy(sub_id)
        blocks = repo.list_manual_blocks(sub_id)
        preview_policy_dict = {**raw_policy, "scheduling_enabled": True}
        if not preview_policy_dict.get("target_calendar_id"):
            preview_policy_dict["target_calendar_id"] = "primary"
            preview_policy_dict["required_calendar_ids"] = ["primary"]
        policy = policy_from_dict(sub_id, preview_policy_dict, manual_blocks=tuple(blocks))

        now_utc = datetime.now(UTC)
        res = resolve_slot(
            date_phrase=body.date_phrase,
            time_phrase=body.time_phrase,
            duration_minutes=body.duration_minutes,
            timezone_phrase=body.timezone_phrase,
            default_tz=policy.tz,
            default_duration=policy.default_duration,
            now_utc=now_utc,
        )
        if res.status != "RESOLVED" or res.slot is None:
            return {"available": False, "status": "NEEDS_CLARIFICATION", "detail": res.clarification, "reason_code": res.reason_code}

        gw = await run_in_threadpool(_gateway_for, sub_id, policy.read_deadline_seconds)
        if gw is None:
            raise HTTPException(409, "Google account is not connected.")
        if policy.gmail_enabled:
            creds = await run_in_threadpool(oauth.get_credentials, sub_id)
            if creds is not None:
                try:
                    await run_in_threadpool(
                        refresh_gmail_advisory_index,
                        creds,
                        repo,
                        sub_id,
                        policy.tz,
                        timeout_seconds=policy.read_deadline_seconds,
                    )
                except Exception as exc:
                    LOG.warning("Gmail advisory refresh failed during preview: %s", type(exc).__name__)
        advisory = CompositeAdvisoryChecker(repo, oauth.get_credentials)
        core = SchedulerCore(gw, repo, advisory)
        try:
            is_free, adv = await run_in_threadpool(core.check_availability, policy, res.slot, now_utc)
            alts = [] if is_free else await run_in_threadpool(core.alternatives, policy, res.slot, now_utc, policy.max_alternatives)
        except Unavailable as exc:
            raise HTTPException(503, str(exc))
        return {
            "available": is_free and adv.advisories_resolved,
            "status": "AVAILABLE" if is_free and adv.advisories_resolved else ("PENDING_ADVISORY" if is_free else "CONFLICT"),
            "slot": res.slot.to_dict(),
            "timezone": policy.tz,
            "checked_sources": ["google_calendar"] + list(adv.checked_sources),
            "pending_reasons": list(adv.pending_reasons),
            "alternatives": [a.to_dict() for a in alts],
        }

    @router.post("/api/subscriber/scheduling/verify-sources")
    async def verify_google_sources(grant=Depends(auth_dep)):
        sub_id = require_owner(grant)
        conn = repo.get_connection(sub_id)
        if conn["status"] != "CONNECTED":
            raise HTTPException(409, "Google account is not connected.")
        creds = await run_in_threadpool(oauth.get_credentials, sub_id)
        if creds is None:
            raise HTTPException(409, "Google credentials unavailable.")
        scopes = set(conn.get("granted_scopes") or [])
        _, raw_policy = repo.get_policy(sub_id)
        policy = policy_from_dict(sub_id, raw_policy)

        def _probe():
            results: dict[str, dict[str, Any]] = {}
            # 1. Calendar List + FreeBusy
            try:
                gw = GoogleCalendarGateway(lambda c=creds: build_calendar_service(c, timeout_seconds=8))
                cals = gw.list_calendars()
                cal_ids = [c["id"] for c in cals if c.get("writable") or c.get("primary")] or ["primary"]
                now_dt = utc(datetime.now(UTC))
                busy = gw.busy(cal_ids, Slot(now_dt, now_dt + timedelta(days=1)))
                results["calendar"] = {
                    "ok": True,
                    "calendars_count": len(cals),
                    "checked_calendars": len(cal_ids),
                    "busy_next_24h": len(busy),
                    "write_granted": (CALENDAR_WRITE_OWNED_SCOPE in scopes or CALENDAR_WRITE_ALL_SCOPE in scopes),
                    "list_scope": CALENDAR_LIST_SCOPE in scopes,
                    "freebusy_scope": CALENDAR_FREEBUSY_SCOPE in scopes,
                }
            except Exception as exc:
                results["calendar"] = {"ok": False, "error": type(exc).__name__}

            # 2. Google Tasks
            if TASKS_READ_SCOPE not in scopes:
                results["tasks"] = {"ok": False, "granted": False, "detail": "Scope not granted"}
            else:
                try:
                    now_dt = utc(datetime.now(UTC))
                    due = query_google_tasks_due_dates(creds, (), Slot(now_dt, now_dt + timedelta(days=7)), policy.tz, timeout_seconds=5)
                    results["tasks"] = {"ok": True, "granted": True, "due_dates_next_7d": len(due)}
                except Exception as exc:
                    results["tasks"] = {"ok": False, "granted": True, "error": type(exc).__name__}

            # 3. Google Contacts
            if CONTACTS_READ_SCOPE not in scopes:
                results["contacts"] = {"ok": False, "granted": False, "detail": "Scope not granted"}
            else:
                try:
                    matches = lookup_contact_emails(creds, "a", timeout_seconds=5)
                    results["contacts"] = {"ok": True, "granted": True, "sample_reachable": True, "matched_count": len(matches)}
                except Exception as exc:
                    results["contacts"] = {"ok": False, "granted": True, "error": type(exc).__name__}

            # 4. Gmail Advisory
            if GMAIL_READ_SCOPE not in scopes:
                results["gmail"] = {"ok": False, "granted": False, "detail": "Scope not granted"}
            else:
                try:
                    items = refresh_gmail_advisory_index(creds, repo, sub_id, policy.tz, timeout_seconds=5)
                    results["gmail"] = {"ok": True, "granted": True, "advisory_count": len(items)}
                except Exception as exc:
                    results["gmail"] = {"ok": False, "granted": True, "error": type(exc).__name__}

            repo.audit(sub_id, None, grant["role"], "GOOGLE_SOURCES_VERIFIED", ",".join(k for k, v in results.items() if v.get("ok")))
            return {"granted_scopes": sorted(scopes), "sources": results}

        return await run_in_threadpool(_probe)

    @router.post("/api/subscriber/scheduling/blocks")
    def create_manual_block(body: ManualBlockBody, grant=Depends(auth_dep)):
        sub_id = require_owner(grant)
        try:
            bid = repo.add_manual_block(sub_id, body.start_utc, body.end_utc, body.reason_code)
        except ValueError as exc:
            raise HTTPException(422, str(exc))
        return {"block_id": bid}

    @router.delete("/api/subscriber/scheduling/blocks/{block_id}", status_code=204)
    def remove_manual_block(block_id: str, grant=Depends(auth_dep)):
        sub_id = require_owner(grant)
        if not repo.delete_manual_block(sub_id, block_id):
            raise HTTPException(404)

    @router.get("/api/subscriber/scheduling/requests")
    def list_scheduling_requests(status: str | None = None, limit: int = 30, offset: int = 0, grant=Depends(auth_dep)):
        sub_id = require_owner(grant)
        safe_limit = max(1, min(100, limit))
        return {
            "requests": repo.list_requests(sub_id, status=status, limit=safe_limit, offset=max(0, offset)),
            "audit": repo.list_audit(sub_id, limit=25),
        }

    @router.post("/api/subscriber/scheduling/requests/{request_id}/approve")
    async def approve_scheduling_request(request_id: str, body: ApproveBody, grant=Depends(auth_dep)):
        sub_id = require_owner(grant)
        rec = repo.get_request(sub_id, request_id)
        if not rec:
            raise HTTPException(404, "Scheduling request not found")
        if int(rec["version"]) != int(body.expected_version):
            raise HTTPException(409, "Request version changed before approval.")
        if rec["status"] in ("BOOKED", "DECLINED"):
            return {"status": rec["status"], "request": rec}

        _, raw_policy = repo.get_policy(sub_id)
        blocks = repo.list_manual_blocks(sub_id)
        policy = policy_from_dict(sub_id, raw_policy, manual_blocks=tuple(blocks))
        if not (policy.enabled and policy.live_writes_enabled):
            raise HTTPException(409, "Enable scheduling and live calendar writes in Settings before confirming a remote event.")
        if not rec.get("start_utc") or not rec.get("end_utc"):
            raise HTTPException(422, "Request does not contain a resolved time slot.")

        gw = await run_in_threadpool(_gateway_for, sub_id, policy.commit_deadline_seconds)
        if gw is None:
            raise HTTPException(503, "Google credentials unavailable; reconnect Google first.")

        p = rec["payload"]
        sched_req = SchedRequest(
            key=request_id,
            subscriber=sub_id,
            slot=Slot(parse_iso_utc(rec["start_utc"]), parse_iso_utc(rec["end_utc"])),
            title=p.get("summary") or "Appointment",
            target_calendar_id=policy.calendar,
            version=rec["version"],
            attendee=p.get("attendee") or "",
            meet=p.get("meet_status", "NOT_REQUESTED") != "NOT_REQUESTED",
        )
        digest = sched_req.digest()
        expires = (datetime.now(UTC) + timedelta(minutes=15)).isoformat()
        if not repo.set_owner_approval(sub_id, request_id, expected_version=rec["version"], digest=digest, expires_utc=expires):
            raise HTTPException(409, "Could not lock approval for this request version.")

        advisory = CompositeAdvisoryChecker(repo, oauth.get_credentials)
        core = SchedulerCore(gw, repo, advisory)
        now_utc = datetime.now(UTC)
        res = await run_in_threadpool(
            core.book,
            policy,
            sched_req,
            now_utc,
            confirmed_digest=digest,
            authorized=True,
            advisories_resolved=True,
            owner_approved=True,
        )
        st = res.get("status", "PENDING_RECONCILIATION")
        if st == "BOOKED":
            updated_payload = {**p, **res, "status": "BOOKED"}
            repo.upsert_request(
                subscriber_id=sub_id,
                request_id=request_id,
                call_id=rec["call_id"],
                version=rec["version"],
                status="BOOKED",
                payload=updated_payload,
                confirmation_digest=digest,
                owner_approval_digest=digest,
                approval_expires_utc=expires,
                target_calendar_id=policy.calendar,
                start_utc=rec["start_utc"],
                end_utc=rec["end_utc"],
                timezone=rec["timezone"],
            )
            repo.enqueue_outbox(sub_id, request_id, rec["call_id"], "OUTCOME_OWNER_APPROVED_BOOKED", updated_payload)
            drain_outbox(repo, store.repo)
            repo.audit(sub_id, request_id, grant["role"], "OWNER_APPROVED_BOOKED", res.get("event_id"))
            return {"status": "BOOKED", **res}
        if st == "CONFLICT":
            alts = await run_in_threadpool(core.alternatives, policy, sched_req.slot, now_utc, policy.max_alternatives)
            return JSONResponse(
                {"status": "CONFLICT", "detail": "Selected time is no longer free.", "alternatives": [a.to_dict() for a in alts]},
                status_code=409,
            )
        if st == "PENDING_UNAVAILABLE":
            raise HTTPException(503, "Calendar availability could not be verified right now.")
        return JSONResponse({"status": st, **res}, status_code=202)

    @router.post("/api/subscriber/scheduling/requests/{request_id}/decline")
    def decline_scheduling_request(request_id: str, grant=Depends(auth_dep)):
        sub_id = require_owner(grant)
        rec = repo.get_request(sub_id, request_id)
        if not rec:
            raise HTTPException(404, "Scheduling request not found")
        if rec["status"] == "BOOKED":
            raise HTTPException(409, "Cannot decline an already booked event from pending review.")
        updated = {**rec["payload"], "status": "DECLINED"}
        repo.upsert_request(
            subscriber_id=sub_id,
            request_id=request_id,
            call_id=rec["call_id"],
            version=rec["version"],
            status="DECLINED",
            payload=updated,
            target_calendar_id=rec.get("target_calendar_id"),
            start_utc=rec.get("start_utc"),
            end_utc=rec.get("end_utc"),
            timezone=rec.get("timezone"),
        )
        repo.audit(sub_id, request_id, grant["role"], "OWNER_DECLINED", "NO_WRITE")
        return {"status": "DECLINED"}

    @router.get("/api/operator/scheduling/health")
    def operator_scheduling_health(grant=Depends(auth_dep)):
        if grant.get("role") != "operator":
            raise HTTPException(403, "Operator access required")
        sub_id = grant["subscriber"]
        conn = repo.get_connection(sub_id)
        _, policy = repo.get_policy(sub_id)
        reqs = repo.list_requests(sub_id, limit=100)
        return {
            "subscriber_id": sub_id,
            "connection_status": _effective_status(conn, policy),
            "scheduling_enabled": bool(policy.get("scheduling_enabled")),
            "live_writes_enabled": bool(policy.get("live_google_writes_enabled")),
            "booked_count": sum(1 for r in reqs if r["status"] == "BOOKED"),
            "pending_count": sum(1 for r in reqs if r["status"] in ("PENDING_APPROVAL", "PENDING_UNAVAILABLE", "PENDING_RECONCILIATION")),
        }

    return router
