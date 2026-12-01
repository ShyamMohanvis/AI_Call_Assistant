"""Role-scoped FastAPI gateway for the Streamlit stage and the mobile portals."""
import asyncio
from io import BytesIO
from contextlib import asynccontextmanager, suppress
import base64
import json
import os
import sqlite3
import time
from datetime import timedelta
from typing import Literal
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import Depends, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
import qrcode
from starlette.concurrency import run_in_threadpool

from ai_settings import ROUTING_MODES, load_ai_settings, mask_key, save_ai_settings, save_api_key
from journey import SUBSCRIBERS, now
from showcase_config import SCENARIOS, local_origin, remote_origin, validate_origins
from showcase_store import ShowcaseStore
from voice_config import ROOT, db_path, load_settings, web_settings
from voice_tokens import join_credentials, stable_call_id


class Ticket(BaseModel):
    ticket: str = Field(min_length=40, max_length=64)


class Invites(BaseModel):
    scenario: str
    provider: Literal["Gemini Live", "Groq"] = "Gemini Live"


class Reaction(BaseModel):
    read: bool


class Sample(BaseModel):
    caller: float = Field(ge=0, le=1, allow_inf_nan=False)
    agent: float = Field(ge=0, le=1, allow_inf_nan=False)


def qr_data(link):
    with BytesIO() as output:
        qrcode.make(link, box_size=6, border=4).save(output, format="PNG")
        return "data:image/png;base64," + base64.b64encode(output.getvalue()).decode()


def subscriber_messages(store, subscriber):
    prefs = store.repo.preferences(subscriber) or {}
    limit = now() - timedelta(days=prefs.get("retention", 7))
    return [item for item in store.repo.messages(subscriber) if item.created_at >= limit][:40]


def snapshot(store, grant):
    subscriber = grant["subscriber"]
    prefs = store.repo.preferences(subscriber) or {"enabled": True, "greeting": "", "forwarding": ["No answer", "Busy", "Unreachable"], "notifications": True, "retention": 7}
    messages = subscriber_messages(store, subscriber)
    sched_requests = []
    with suppress(Exception):
        from scheduling.booking_repository import SchedulingRepository
        sched_repo = SchedulingRepository(store.path)
        sched_requests = sched_repo.list_requests(subscriber, limit=25)
    common = {"subscriber": SUBSCRIBERS[subscriber], "schedulingRequests": sched_requests}
    if grant["role"] == "subscriber":
        return {**common, "messages": [item.model_dump(mode="json") for item in messages],
                "notifications": [{"id": item.id, "name": item.name} for item in messages
                                  if not item.read and item.notification_status == "Preview ready"]}
    latest = messages[0] if messages else None
    live = store.live(subscriber)
    delivered = bool(live and live.get("saved") and any(item.id == live["id"] for item in messages))
    return {**common, "subscriberId": subscriber, "preferences": prefs,
            "live": live, "currentDelivered": delivered, "inboxCount": len(messages),
            "messages": [item.model_dump(mode="json", exclude={"transcript"}) for item in messages[:20]],
            "availability": {"primary": os.getenv("SHOWCASE_PRIMARY_AVAILABILITY", "unchecked"),
                             "backup": os.getenv("SHOWCASE_BACKUP_AVAILABILITY", "unchecked")},
            "technicalDiagnostics": os.getenv("SHOWCASE_TECHNICAL_DIAGNOSTICS") == "1",
            "latest": latest.model_dump(mode="json", exclude={"transcript"}) if latest else None}


def create_app(path=None):
    validate_origins()
    store = ShowcaseStore(path or db_path())
    bundle = ROOT / "voice-web" / "dist"
    @asynccontextmanager
    async def lifespan(_app):
        async def maintenance():
            while True:
                with suppress(sqlite3.Error):
                    await run_in_threadpool(store.sweep)
                with suppress(Exception):
                    from scheduling.booking_repository import SchedulingRepository
                    from scheduling.google_calendar import GoogleCalendarGateway, build_calendar_service
                    from scheduling.oauth import GoogleOAuthService
                    from scheduling.reconciliation import drain_outbox, run_reconciliation_pass

                    s_repo = SchedulingRepository(store.path)
                    s_oauth = GoogleOAuthService(s_repo)

                    def _gw(sub_id):
                        creds = s_oauth.get_credentials(sub_id)
                        if creds is None:
                            return None
                        return GoogleCalendarGateway(lambda c=creds: build_calendar_service(c, timeout_seconds=5))

                    await run_in_threadpool(run_reconciliation_pass, s_repo, _gw)
                    await run_in_threadpool(drain_outbox, s_repo, store.repo)
                await asyncio.sleep(30)

        task = asyncio.create_task(maintenance())
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.mount("/assets", StaticFiles(directory=bundle / "assets", check_dir=False))

    @app.middleware("http")
    async def boundary(request, call_next):
        origin = f"{request.url.scheme}://{request.headers.get('host', '')}"
        is_local = origin == local_origin()
        request.state.local = is_local
        if not is_local and origin != remote_origin():
            return JSONResponse({"detail": "Unknown or insecure origin"}, status_code=421)
        if not is_local and (request.url.path.startswith(("/api/operator", "/operator"))
                             or request.url.path in {"/", "/health"}):
            return JSONResponse({"detail": "Not found"}, status_code=404)
        if request.method in {"POST", "PATCH", "DELETE"}:
            if request.headers.get("Origin") != origin:
                return JSONResponse({"detail": "Same-origin request required"}, status_code=403)
            try:
                if not 0 <= int(request.headers.get("Content-Length", "0")) <= 8192:
                    raise ValueError()
            except ValueError:
                return JSONResponse({"detail": "Invalid body length"}, status_code=413)
            if request.method != "DELETE" and (
                request.headers.get("transfer-encoding") or not request.headers.get("Content-Length")
            ):
                return JSONResponse({"detail": "Content length required"}, status_code=411)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Content-Type-Options"] = "nosniff"
        ancestors = web_settings()[1] if is_local and request.url.path == "/operator" else "'none'"
        response.headers["Content-Security-Policy"] = (
            f"frame-ancestors {ancestors}; object-src 'none'; base-uri 'none'; form-action 'self'"
        )
        return response

    def auth(request: Request):
        header = request.headers.get("Authorization", "")
        token = header.removeprefix("Bearer ")
        if not header.startswith("Bearer ") or len(token) != 43:
            raise HTTPException(401, "Session required")
        grant = store.session(token)
        if not grant or (grant["role"] == "operator" and not request.state.local):
            raise HTTPException(401, "Session expired")
        return grant

    def role(grant, expected):
        if grant["role"] != expected:
            raise HTTPException(403, "This session cannot perform that action")

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.get("/ca.crt")
    def ca_certificate():
        ca_path = ROOT / "data" / "certs" / "ca.crt"
        if not ca_path.is_file():
            raise HTTPException(404, "Local CA certificate not generated")
        return Response(
            content=ca_path.read_bytes(),
            media_type="application/x-x509-ca-cert",
            headers={"Content-Disposition": 'attachment; filename="mtn-demo-ca.crt"'},
        )

    @app.get("/rtc/validate")
    async def rtc_validate(request: Request):
        import aiohttp
        lk_http = os.environ["LIVEKIT_URL"].replace("ws://", "http://").replace("wss://", "https://").rstrip("/")
        url = f"{lk_http}/rtc/validate"
        if request.url.query:
            url += f"?{request.url.query}"
        async with aiohttp.ClientSession() as client:
            async with client.get(url) as resp:
                return Response(content=await resp.read(), status_code=resp.status,
                                media_type=resp.headers.get("Content-Type", "text/plain"))

    @app.websocket("/rtc")
    @app.websocket("/rtc/v1")
    async def rtc_proxy(websocket: WebSocket):
        import websockets
        host = websocket.headers.get("host", "")
        allowed_hosts = {urlsplit(local_origin()).netloc}
        if remote_origin():
            allowed_hosts.add(urlsplit(remote_origin()).netloc)
        if host not in allowed_hosts:
            await websocket.close(code=1008)
            return
        await websocket.accept()
        lk_ws = os.environ["LIVEKIT_URL"].rstrip("/")
        path = websocket.url.path
        query = websocket.url.query
        target = f"{lk_ws}{path}" + (f"?{query}" if query else "")
        try:
            async with websockets.connect(target, max_size=None) as upstream:
                async def c2u():
                    try:
                        while True:
                            msg = await websocket.receive()
                            if msg["type"] == "websocket.disconnect":
                                break
                            if msg.get("text") is not None:
                                await upstream.send(msg["text"])
                            elif msg.get("bytes") is not None:
                                await upstream.send(msg["bytes"])
                    except WebSocketDisconnect:
                        pass

                async def u2c():
                    try:
                        async for data in upstream:
                            if isinstance(data, bytes):
                                await websocket.send_bytes(data)
                            else:
                                await websocket.send_text(data)
                    except Exception:
                        pass

                t1 = asyncio.create_task(c2u())
                t2 = asyncio.create_task(u2c())
                done, pending = await asyncio.wait({t1, t2}, return_when=asyncio.FIRST_COMPLETED)
                for p in pending:
                    p.cancel()
        except Exception:
            with suppress(Exception):
                await websocket.close()

    @app.get("/caller")
    @app.get("/subscriber")
    @app.get("/operator")
    def portal():
        return FileResponse(bundle / "showcase.html")

    @app.post("/api/exchange")
    def exchange(body: Ticket, request: Request):
        issued = store.exchange(body.ticket, allow_operator=request.state.local)
        if not issued:
            raise HTTPException(401, "Invitation expired, already used, or unavailable")
        issued.update(name=SUBSCRIBERS[issued["subscriber"]], scenarios=SCENARIOS,
                      rehearsal=os.getenv("VOICE_REHEARSAL") == "1")
        return issued

    @app.get("/api/snapshot")
    def current(grant=Depends(auth)):
        if grant["role"] == "caller":
            raise HTTPException(403)
        return snapshot(store, grant)

    @app.get("/api/events")
    async def events(request: Request, grant=Depends(auth)):
        if grant["role"] == "caller":
            raise HTTPException(403)

        async def stream():
            previous = None
            next_heartbeat = 0
            while not await request.is_disconnected():
                if time.time() >= grant["expires"]:
                    yield 'event: expired\ndata: {}\n\n'
                    return
                value = json.dumps(await run_in_threadpool(snapshot, store, grant), separators=(",", ":"))
                if value != previous:
                    previous = value
                    yield f"data: {value}\n\n"
                    next_heartbeat = time.monotonic() + 12
                elif time.monotonic() >= next_heartbeat:
                    yield ": heartbeat\n\n"
                    next_heartbeat = time.monotonic() + 12
                await asyncio.sleep(0.4)

        return StreamingResponse(stream(), media_type="text/event-stream", headers={
            "X-Accel-Buffering": "no", "Cache-Control": "no-store",
        })

    @app.post("/api/operator/invites")
    def invites(body: Invites, grant=Depends(auth)):
        role(grant, "operator")
        if body.scenario not in SCENARIOS:
            raise HTTPException(422, "Unknown rehearsal scenario")
        if body.provider == "Groq" and os.getenv("VOICE_REHEARSAL") != "1":
            raise HTTPException(403, "Selecting the backup voice service is a rehearsal option")
        link_origin = remote_origin() or local_origin()
        codes = {}
        for assigned in ("caller", "subscriber"):
            token, expires = store.issue(assigned, grant["subscriber"], body.scenario, body.provider)
            link = f"{link_origin}/{assigned}#invite={token}"
            codes[assigned] = {"link": link, "image": qr_data(link), "expires": expires}
        return {"codes": codes, "remote": bool(remote_origin())}

    @app.post("/api/operator/failure/{call_id}")
    def failure(call_id: str, grant=Depends(auth)):
        role(grant, "operator")
        if os.getenv("VOICE_REHEARSAL") != "1" or not store.inject(grant["subscriber"], call_id):
            raise HTTPException(409, "The selected call cannot accept a rehearsal failure")
        return {"queued": True}

    @app.post("/api/caller/join")
    def join(request: Request, grant=Depends(auth)):
        role(grant, "caller")
        key = uuid4().hex
        credentials = join_credentials({
            "subscriber": grant["subscriber"], "rehearsal": False,
            "showcase": True, "scenario": grant["scenario"], "start_provider": grant["provider"],
        }, call_key=key)
        if request.state.local:
            credentials["serverUrl"] = os.environ["LIVEKIT_URL"]
        else:
            credentials["serverUrl"] = os.getenv("VOICE_BROWSER_LIVEKIT_URL") or os.environ["LIVEKIT_URL"]
        call_id = stable_call_id(f"browser-{key}")
        if not store.reserve_call(grant, call_id):
            raise HTTPException(409, "This invitation already started a call. Ask for a fresh caller link.")
        return credentials

    @app.post("/api/caller/levels", status_code=204)
    def levels(body: Sample, grant=Depends(auth)):
        role(grant, "caller")
        if not grant["call_id"]:
            raise HTTPException(409)
        store.levels(grant["call_id"], [body.caller, body.agent])

    @app.patch("/api/messages/{message_id}", status_code=204)
    def read_message(message_id: str, body: Reaction, grant=Depends(auth)):
        role(grant, "subscriber")
        if not store.repo.set_read(grant["subscriber"], message_id, body.read):
            raise HTTPException(404)

    @app.delete("/api/messages/{message_id}", status_code=204)
    def delete_message(message_id: str, grant=Depends(auth)):
        role(grant, "subscriber")
        store.repo.delete(grant["subscriber"], message_id)

    @app.get("/api/operator/settings")
    def operator_settings(grant=Depends(auth)):
        role(grant, "operator")
        from lan_tls import detect_lan_ip

        cfg = load_ai_settings()
        gemini_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or ""
        groq_key = os.getenv("GROQ_API_KEY") or ""
        sub_id = grant["subscriber"]
        prefs = store.repo.preferences(sub_id) or {
            "enabled": True, "greeting": "", "forwarding": ["No answer", "Busy", "Unreachable"],
            "notifications": True, "retention": 7,
        }
        remote = remote_origin()
        lk_browser = os.getenv("VOICE_BROWSER_LIVEKIT_URL", "").strip()
        mobile_ready = bool(remote and lk_browser.startswith("wss://"))
        lan_ip = detect_lan_ip()
        ca_http = f"http://{lan_ip}:8772/ca.crt" if (lan_ip and os.getenv("SHOWCASE_LAN_HTTPS_PORT")) else (f"{remote}/ca.crt" if remote else "")
        voice_ready = bool(
            (cfg.get("gemini_enabled") and gemini_key and os.getenv("SHOWCASE_PRIMARY_AVAILABILITY") != "unavailable")
            or (cfg.get("groq_enabled") and groq_key and os.getenv("SHOWCASE_BACKUP_AVAILABILITY") != "unavailable")
        )
        from voice_language import FEMALE_GEMINI_VOICES, FEMALE_GROQ_VOICES
        return {
            "ai": {
                **cfg,
                "routing_modes": list(ROUTING_MODES),
                "gemini_key_status": mask_key(gemini_key),
                "groq_key_status": mask_key(groq_key),
                "gemini_voices": list(FEMALE_GEMINI_VOICES),
                "groq_voices": list(FEMALE_GROQ_VOICES),
            },
            "subscriber": {
                "id": sub_id,
                "name": SUBSCRIBERS[sub_id],
                "all": SUBSCRIBERS,
                "preferences": prefs,
            },
            "network": {
                "localOrigin": local_origin(),
                "remoteOrigin": remote,
                "livekitUrl": lk_browser or os.getenv("LIVEKIT_URL", ""),
                "mobileReady": mobile_ready,
                "lanIp": lan_ip,
                "caDownloadUrl": ca_http,
                "modeLabel": f"Mobile-ready ({remote})" if mobile_ready else "Desktop-only (loopback 127.0.0.1)",
            },
            "readiness": {
                "voiceServices": voice_ready,
                "mobileConnectivity": mobile_ready,
                "subscriberDelivery": True,
            },
        }

    @app.post("/api/operator/settings/ai")
    async def save_operator_ai(request: Request, grant=Depends(auth)):
        role(grant, "operator")
        from voice_language import FEMALE_GEMINI_VOICES, FEMALE_GROQ_VOICES
        body = await request.json()
        if "gemini_voice" in body:
            g_voice = str(body["gemini_voice"] or "").strip()
            if not any(v.casefold() == g_voice.casefold() for v in FEMALE_GEMINI_VOICES):
                raise HTTPException(422, f"Unsupported Gemini voice '{g_voice}'. Select a verified female English voice.")
        if "groq_voice" in body:
            q_voice = str(body["groq_voice"] or "").strip().lower()
            if q_voice not in FEMALE_GROQ_VOICES:
                raise HTTPException(422, f"Unsupported Groq voice '{q_voice}'. Select a verified female English voice.")
        if body.get("gemini_api_key"):
            save_api_key("GEMINI_API_KEY", body["gemini_api_key"])
        if body.get("groq_api_key"):
            save_api_key("GROQ_API_KEY", body["groq_api_key"])
        allowed = {
            "gemini_enabled", "groq_enabled", "routing_mode", "gemini_live_model", "gemini_voice",
            "groq_stt_model", "groq_llm_model", "groq_tts_model", "groq_voice",
        }
        updates = {k: body[k] for k in allowed if k in body}
        saved = save_ai_settings(updates)
        gemini_key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or ""
        groq_key = os.getenv("GROQ_API_KEY") or ""
        return {
            **saved,
            "gemini_key_status": mask_key(gemini_key),
            "groq_key_status": mask_key(groq_key),
        }

    @app.post("/api/operator/settings/ai/test")
    async def test_operator_ai(request: Request, grant=Depends(auth)):
        role(grant, "operator")
        import requests as http_requests
        from showcase_preflight import check_gemini
        from voice_language import ORPHEUS_ENGLISH, WHISPER_LANGUAGE_CHECK, english_voice

        cfg = load_ai_settings()
        body = await request.json()
        target = body.get("provider")
        if target == "gemini":
            if not cfg.get("gemini_enabled"):
                return {"ok": False, "status": "Disabled", "detail": "Gemini is disabled in settings."}
            key = os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or ""
            if not key:
                return {"ok": False, "status": "Missing key", "detail": "Gemini API key is not configured."}
            try:
                os.environ["GEMINI_LIVE_MODEL"] = str(cfg.get("gemini_live_model", "gemini-3.8-live"))
                await check_gemini(key)
                os.environ["SHOWCASE_PRIMARY_AVAILABILITY"] = "available"
                return {"ok": True, "status": "Available", "detail": f"Connected to {os.environ['GEMINI_LIVE_MODEL']}"}
            except Exception as exc:
                os.environ["SHOWCASE_PRIMARY_AVAILABILITY"] = "unavailable"
                return {"ok": False, "status": "Unavailable", "detail": f"Connection failed ({type(exc).__name__})."}
        if target == "groq":
            if not cfg.get("groq_enabled"):
                return {"ok": False, "status": "Disabled", "detail": "Groq is disabled in settings."}
            key = os.getenv("GROQ_API_KEY") or ""
            if not key:
                return {"ok": False, "status": "Missing key", "detail": "Groq API key is not configured."}
            try:
                def _probe():
                    r = http_requests.get("https://api.groq.com/openai/v1/models",
                                          headers={"Authorization": f"Bearer {key}"}, timeout=10)
                    if not r.ok:
                        return {"ok": False, "status": f"HTTP {r.status_code}", "detail": "Groq models endpoint rejected request."}
                    ids = {m.get("id") for m in r.json().get("data", [])}
                    stt_ok = cfg["groq_stt_model"] in ids and WHISPER_LANGUAGE_CHECK in ids
                    llm_ok = cfg["groq_llm_model"] in ids
                    tts_model = cfg.get("groq_tts_model") or ORPHEUS_ENGLISH
                    tts_resp = http_requests.post(
                        "https://api.groq.com/openai/v1/audio/speech",
                        headers={"Authorization": f"Bearer {key}"},
                        json={"model": tts_model, "voice": english_voice(cfg.get("groq_voice")),
                              "input": "Connection check.", "response_format": "wav"},
                        timeout=12,
                    )
                    if tts_resp.ok and stt_ok and llm_ok:
                        return {"ok": True, "status": "Available", "detail": "STT, LLM, and Orpheus TTS verified."}
                    if tts_resp.status_code == 429 and stt_ok and llm_ok:
                        return {"ok": True, "status": "Available (TTS backup)", "detail": "STT and LLM verified; hosted speech rate-limited."}
                    return {"ok": stt_ok and llm_ok, "status": "Partial" if stt_ok and llm_ok else "Unavailable",
                            "detail": f"STT={stt_ok}, LLM={llm_ok}, TTS HTTP {tts_resp.status_code}"}
                res = await run_in_threadpool(_probe)
                os.environ["SHOWCASE_BACKUP_AVAILABILITY"] = "available" if res["ok"] else "unavailable"
                return res
            except http_requests.RequestException as exc:
                os.environ["SHOWCASE_BACKUP_AVAILABILITY"] = "unavailable"
                return {"ok": False, "status": "Unavailable", "detail": f"Network error ({type(exc).__name__})."}
        raise HTTPException(422, "Unknown provider")

    @app.post("/api/operator/settings/subscriber")
    async def save_operator_subscriber(request: Request, grant=Depends(auth)):
        role(grant, "operator")
        body = await request.json()
        target_id = body.get("subscriber_id") or grant["subscriber"]
        if target_id not in SUBSCRIBERS:
            raise HTTPException(422, "Unknown subscriber")
        if target_id != grant["subscriber"]:
            store.update_grant_subscriber(grant["hash"], target_id)
        if "preferences" in body and isinstance(body["preferences"], dict):
            current = store.repo.preferences(target_id) or {
                "enabled": True, "greeting": "", "forwarding": ["No answer", "Busy", "Unreachable"],
                "notifications": True, "retention": 7,
            }
            current.update({
                k: body["preferences"][k]
                for k in ("enabled", "greeting", "forwarding", "notifications", "retention")
                if k in body["preferences"]
            })
            store.repo.save_preferences(target_id, current)
        return {"subscriber_id": target_id, "name": SUBSCRIBERS[target_id],
                "preferences": store.repo.preferences(target_id) or {}}

    @app.patch("/api/operator/messages/{message_id}", status_code=204)
    def operator_read_message(message_id: str, body: Reaction, grant=Depends(auth)):
        role(grant, "operator")
        if not store.repo.set_read(grant["subscriber"], message_id, body.read):
            raise HTTPException(404)

    @app.delete("/api/operator/messages/{message_id}", status_code=204)
    def operator_delete_message(message_id: str, grant=Depends(auth)):
        role(grant, "operator")
        store.repo.delete(grant["subscriber"], message_id)

    @app.post("/api/operator/demo/reset")
    async def operator_demo_reset(request: Request, grant=Depends(auth)):
        role(grant, "operator")
        body = await request.json()
        scope = body.get("scope", "conversation")
        if scope == "conversation":
            store.clear_live(grant["subscriber"])
            return {"ok": True, "scope": "conversation"}
        if scope == "fictional_history":
            if body.get("confirm") is not True:
                raise HTTPException(400, "Confirmation required to clear fictional demonstration history.")
            store.clear_live()
            prefs = {s: store.repo.preferences(s) for s in SUBSCRIBERS}
            store.repo.clear()
            for s, p in prefs.items():
                if p is not None:
                    store.repo.save_preferences(s, p)
            return {"ok": True, "scope": "fictional_history"}
        raise HTTPException(422, "Unknown reset scope")

    @app.get("/api/operator/advanced")
    def operator_advanced(grant=Depends(auth)):
        role(grant, "operator")
        calls = store.repo.calls()
        all_msgs = [m for s in SUBSCRIBERS for m in store.repo.messages(s)]
        latencies = [t.total_s for c in calls for t in c.response_latency if t.total_s]
        confirmed = sum(1 for c in calls if c.outcome == "Confirmed")
        failed = sum(1 for c in calls if c.outcome == "Failed")
        avg_dur = round(sum(c.duration_s for c in calls) / len(calls), 2) if calls else 0
        avg_lat = round(sum(latencies) / len(latencies), 2) if latencies else 0
        recent_calls = [{
            "id": c.id[:8], "subscriber": SUBSCRIBERS.get(c.subscriber_id, c.subscriber_id),
            "provider": c.provider, "outcome": c.outcome, "duration_s": c.duration_s,
            "errors": c.provider_errors, "transitions": len(c.provider_transitions),
            "created_at": c.created_at.isoformat(),
        } for c in calls[:15]]
        sms_previews = [{
            "id": m.id[:8], "subscriber": SUBSCRIBERS.get(m.subscriber_id, m.subscriber_id),
            "caller": m.name or "Caller",
            "text": f"Personal Call Assistant ({SUBSCRIBERS.get(m.subscriber_id, m.subscriber_id)}): "
                    f"{'URGENT ' if m.urgent else ''}{m.name or 'Caller'} — {m.summary}"
                    + (f" (Callback: {m.callback_preference})" if m.callback_preference else " (Callback requested)" if m.callback_requested else ""),
            "status": m.notification_status,
            "created_at": m.created_at.isoformat(),
        } for m in store.repo.messages(grant["subscriber"])[:5]]
        err_log_path = ROOT / "data" / "start_voice_err.log"
        log_lines = []
        if err_log_path.is_file():
            with suppress(OSError):
                log_lines = err_log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-30:]
        return {
            "metrics": {
                "calls": len(calls), "confirmed": confirmed, "failed": failed,
                "inbox_total": len(all_msgs), "avg_duration_s": avg_dur, "avg_latency_s": avg_lat,
            },
            "recent_calls": recent_calls,
            "sms_previews": sms_previews,
            "availability": {
                "primary": os.getenv("SHOWCASE_PRIMARY_AVAILABILITY", "unchecked"),
                "backup": os.getenv("SHOWCASE_BACKUP_AVAILABILITY", "unchecked"),
                "livekit": os.getenv("VOICE_BROWSER_LIVEKIT_URL") or os.getenv("LIVEKIT_URL", ""),
                "rehearsal": os.getenv("VOICE_REHEARSAL") == "1",
            },
            "logs": log_lines,
        }

    with suppress(ImportError):
        from scheduling.routes import create_scheduling_router
        app.include_router(create_scheduling_router(store, auth))

    return app


if __name__ == "__main__":
    import uvicorn

    load_settings()
    app = create_app()
    local_port = urlsplit(local_origin()).port
    lan_https_port = os.getenv("SHOWCASE_LAN_HTTPS_PORT")
    cert = os.getenv("SHOWCASE_TLS_CERT")
    key = os.getenv("SHOWCASE_TLS_KEY")

    if lan_https_port and cert and key and os.path.isfile(cert) and os.path.isfile(key):
        from starlette.applications import Starlette
        from starlette.routing import Route

        ca_file = ROOT / "data" / "certs" / "ca.crt"

        async def serve_ca(_request):
            return Response(
                content=ca_file.read_bytes(),
                media_type="application/x-x509-ca-cert",
                headers={"Content-Disposition": 'attachment; filename="mtn-demo-ca.crt"'},
            )

        ca_app = Starlette(routes=[Route("/ca.crt", serve_ca)])

        async def run_all():
            s_local = uvicorn.Server(uvicorn.Config(
                app, host="127.0.0.1", port=local_port,
                access_log=False, proxy_headers=True, forwarded_allow_ips="127.0.0.1",
            ))
            s_https = uvicorn.Server(uvicorn.Config(
                app, host="0.0.0.0", port=int(lan_https_port),
                ssl_certfile=cert, ssl_keyfile=key,
                access_log=False, proxy_headers=True, forwarded_allow_ips="*",
            ))
            s_ca = uvicorn.Server(uvicorn.Config(
                ca_app, host="0.0.0.0", port=8772, access_log=False,
            ))
            await asyncio.gather(s_local.serve(), s_https.serve(), s_ca.serve())

        asyncio.run(run_all())
    else:
        uvicorn.run(app, host="127.0.0.1", port=local_port,
                    access_log=False, proxy_headers=True, forwarded_allow_ips="127.0.0.1")
