"""Server-side Google OAuth 2.0 flow with PKCE S256, state validation, single-flight refresh, and revocation."""
import base64
from datetime import UTC, datetime, timedelta
import hashlib
import os
import secrets
import threading
from typing import Any
from urllib.parse import urlencode

import requests

from .booking_repository import SchedulingRepository
from .token_vault import TokenVault

CALENDAR_LIST_SCOPE = "https://www.googleapis.com/auth/calendar.calendarlist.readonly"
CALENDAR_FREEBUSY_SCOPE = "https://www.googleapis.com/auth/calendar.events.freebusy"
CALENDAR_WRITE_OWNED_SCOPE = "https://www.googleapis.com/auth/calendar.events.owned"
CALENDAR_WRITE_ALL_SCOPE = "https://www.googleapis.com/auth/calendar.events"
TASKS_READ_SCOPE = "https://www.googleapis.com/auth/tasks.readonly"
CONTACTS_READ_SCOPE = "https://www.googleapis.com/auth/contacts.readonly"
GMAIL_READ_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
OIDC_SCOPES = ("openid", "https://www.googleapis.com/auth/userinfo.email")

ALLOWED_SCHEDULING_SCOPES = frozenset({
    "openid",
    "email",
    "https://www.googleapis.com/auth/userinfo.email",
    CALENDAR_LIST_SCOPE,
    CALENDAR_FREEBUSY_SCOPE,
    CALENDAR_WRITE_OWNED_SCOPE,
    CALENDAR_WRITE_ALL_SCOPE,
    TASKS_READ_SCOPE,
    CONTACTS_READ_SCOPE,
    GMAIL_READ_SCOPE,
})

GOOGLE_AUTH_URI = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URI = "https://oauth2.googleapis.com/token"
GOOGLE_REVOKE_URI = "https://oauth2.googleapis.com/revoke"
GOOGLE_USERINFO_URI = "https://openidconnect.googleapis.com/v1/userinfo"

_REFRESH_LOCKS: dict[str, threading.Lock] = {}
_REFRESH_GUARD = threading.Lock()


def _lock_for(subscriber_id: str) -> threading.Lock:
    with _REFRESH_GUARD:
        return _REFRESH_LOCKS.setdefault(subscriber_id, threading.Lock())


def mask_email(email: str | None) -> str | None:
    raw = (email or "").strip()
    if "@" not in raw:
        return None
    local, domain = raw.split("@", 1)
    if len(local) <= 2:
        masked = local[0] + "*"
    else:
        masked = local[:2] + "*" * max(2, len(local) - 2)
    return f"{masked}@{domain}"


def load_oauth_client_config(vault: TokenVault | None = None) -> tuple[str, str]:
    cid = (os.getenv("GOOGLE_OAUTH_CLIENT_ID") or os.getenv("GOOGLE_CLIENT_ID") or "").strip()
    csec = (os.getenv("GOOGLE_OAUTH_CLIENT_SECRET") or os.getenv("GOOGLE_CLIENT_SECRET") or "").strip()
    if cid and csec:
        return cid, csec
    v = vault or TokenVault()
    stored = v.load_secret("oauth_client_config")
    if stored and stored.get("client_id") and stored.get("client_secret"):
        return str(stored["client_id"]).strip(), str(stored["client_secret"]).strip()
    return "", ""


def save_oauth_client_config(client_id: str, client_secret: str, vault: TokenVault | None = None) -> None:
    v = vault or TokenVault()
    cid = client_id.strip()
    csec = client_secret.strip()
    if not cid or not csec:
        raise ValueError("Both OAuth Client ID and Client Secret are required")
    v.save_secret("system", {"client_id": cid, "client_secret": csec}, ref="oauth_client_config")
    os.environ["GOOGLE_OAUTH_CLIENT_ID"] = cid
    os.environ["GOOGLE_OAUTH_CLIENT_SECRET"] = csec


def requested_scopes(
    *,
    include_write_owned: bool = False,
    include_write_all: bool = False,
    include_tasks: bool = False,
    include_contacts: bool = False,
    include_gmail: bool = False,
) -> list[str]:
    scopes = list(OIDC_SCOPES) + [CALENDAR_LIST_SCOPE, CALENDAR_FREEBUSY_SCOPE]
    if include_write_all:
        scopes.append(CALENDAR_WRITE_ALL_SCOPE)
    elif include_write_owned:
        scopes.append(CALENDAR_WRITE_OWNED_SCOPE)
    if include_tasks:
        scopes.append(TASKS_READ_SCOPE)
    if include_contacts:
        scopes.append(CONTACTS_READ_SCOPE)
    if include_gmail:
        scopes.append(GMAIL_READ_SCOPE)
    return scopes


class GoogleOAuthService:
    """Handles server-side OAuth authorization URL creation, callback exchange, refresh, and revocation."""

    def __init__(self, repo: SchedulingRepository, vault: TokenVault | None = None):
        self.repo = repo
        self.vault = vault or TokenVault()

    def build_authorization_url(
        self,
        *,
        subscriber_id: str,
        session_token: str,
        redirect_uri: str,
        scopes: list[str],
        force_consent: bool = False,
    ) -> dict[str, Any]:
        client_id, client_secret = load_oauth_client_config(self.vault)
        if not client_id or not client_secret:
            raise RuntimeError("GOOGLE_OAUTH_CLIENT_NOT_CONFIGURED")
        clean_scopes = [s for s in scopes if s in ALLOWED_SCHEDULING_SCOPES]
        if not clean_scopes:
            raise ValueError("No permitted Google scopes requested")

        raw_state = secrets.token_urlsafe(32)
        code_verifier = secrets.token_urlsafe(64)
        digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
        code_challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
        nonce = secrets.token_urlsafe(24)

        self.repo.create_oauth_state(
            raw_state=raw_state,
            subscriber_id=subscriber_id,
            session_token=session_token,
            code_verifier=code_verifier,
            nonce=nonce,
            redirect_uri=redirect_uri,
            scopes=clean_scopes,
        )

        existing = self.repo.get_connection(subscriber_id)
        needs_consent = force_consent or existing["status"] != "CONNECTED"
        params = {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": " ".join(clean_scopes),
            "state": raw_state,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
            "access_type": "offline",
            "include_granted_scopes": "true",
            "nonce": nonce,
        }
        if needs_consent:
            params["prompt"] = "consent"
        return {"auth_url": f"{GOOGLE_AUTH_URI}?{urlencode(params)}", "scopes": clean_scopes}

    def handle_callback(self, *, code: str, raw_state: str, session_token: str | None = None) -> dict[str, Any]:
        consumed = self.repo.consume_oauth_state(raw_state, session_token=session_token)
        if not consumed:
            raise ValueError("OAUTH_STATE_INVALID_OR_EXPIRED")

        subscriber_id = consumed["subscriber_id"]
        client_id, client_secret = load_oauth_client_config(self.vault)
        if not client_id or not client_secret:
            raise RuntimeError("GOOGLE_OAUTH_CLIENT_NOT_CONFIGURED")

        resp = requests.post(
            GOOGLE_TOKEN_URI,
            data={
                "client_id": client_id,
                "client_secret": client_secret,
                "code": code,
                "code_verifier": consumed["code_verifier"],
                "redirect_uri": consumed["redirect_uri"],
                "grant_type": "authorization_code",
            },
            timeout=10,
        )
        if not resp.ok:
            raise RuntimeError(f"OAUTH_TOKEN_EXCHANGE_FAILED:{resp.status_code}")
        token_data = resp.json()
        access_token = str(token_data.get("access_token") or "")
        if not access_token:
            raise RuntimeError("OAUTH_NO_ACCESS_TOKEN")

        granted_scopes = str(token_data.get("scope") or "").split()
        existing = self.repo.get_connection(subscriber_id)
        prior_secret = self.vault.load_secret(existing.get("token_vault_ref") or "") if existing.get("token_vault_ref") else None

        sub = None
        email = None
        id_tok = token_data.get("id_token")
        if id_tok:
            from google.auth.transport import requests as google_requests
            from google.oauth2 import id_token as google_id_token

            claims = google_id_token.verify_oauth2_token(id_tok, google_requests.Request(), audience=client_id)
            if claims.get("nonce") and claims.get("nonce") != consumed["nonce"]:
                raise ValueError("OAUTH_NONCE_MISMATCH")
            sub = str(claims.get("sub") or "") or None
            email = claims.get("email")

        if not sub:
            ui_resp = requests.get(GOOGLE_USERINFO_URI, headers={"Authorization": f"Bearer {access_token}"}, timeout=6)
            if ui_resp.ok:
                ui = ui_resp.json()
                sub = str(ui.get("sub") or "") or None
                email = ui.get("email") or email

        refresh_token = token_data.get("refresh_token")
        if not refresh_token:
            if prior_secret and prior_secret.get("sub") == sub and prior_secret.get("refresh_token"):
                refresh_token = prior_secret["refresh_token"]
            else:
                self.repo.save_connection(subscriber_id, status="RECONNECT_REQUIRED", google_subject=sub, masked_email=mask_email(email), granted_scopes=granted_scopes)
                raise RuntimeError("OAUTH_REFRESH_TOKEN_MISSING")

        expires_in = int(token_data.get("expires_in", 3600))
        expiry_iso = (datetime.now(UTC) + timedelta(seconds=expires_in)).isoformat()
        vault_payload = {
            "access_token": access_token,
            "refresh_token": refresh_token,
            "expiry_utc": expiry_iso,
            "scopes": granted_scopes,
            "sub": sub,
            "email": email,
        }
        vref = self.vault.save_secret(subscriber_id, vault_payload, ref=existing.get("token_vault_ref"))
        self.repo.save_connection(
            subscriber_id,
            status="CONNECTED",
            google_subject=sub,
            masked_email=mask_email(email),
            token_vault_ref=vref,
            granted_scopes=granted_scopes,
        )
        self.repo.audit(subscriber_id, None, "owner", "GOOGLE_OAUTH_CONNECTED", "CONNECTED")
        return {
            "subscriber_id": subscriber_id,
            "status": "CONNECTED",
            "masked_email": mask_email(email),
            "granted_scopes": granted_scopes,
        }

    def get_credentials(self, subscriber_id: str):
        """Return valid google.oauth2.credentials.Credentials with single-flight refresh."""
        from google.oauth2.credentials import Credentials

        with _lock_for(subscriber_id):
            conn = self.repo.get_connection(subscriber_id)
            if conn["status"] != "CONNECTED" or not conn.get("token_vault_ref"):
                return None
            secret = self.vault.load_secret(conn["token_vault_ref"])
            if not secret or not secret.get("refresh_token"):
                self.repo.save_connection(subscriber_id, status="RECONNECT_REQUIRED", google_subject=conn["google_subject"], masked_email=conn["masked_email"], granted_scopes=conn["granted_scopes"])
                return None
            client_id, client_secret = load_oauth_client_config(self.vault)
            if not client_id or not client_secret:
                return None

            expiry_dt = datetime.fromisoformat(secret["expiry_utc"].replace("Z", "+00:00")) if secret.get("expiry_utc") else datetime.now(UTC)
            access_token = secret.get("access_token")
            if expiry_dt <= datetime.now(UTC) + timedelta(seconds=60):
                resp = requests.post(
                    GOOGLE_TOKEN_URI,
                    data={
                        "client_id": client_id,
                        "client_secret": client_secret,
                        "refresh_token": secret["refresh_token"],
                        "grant_type": "refresh_token",
                    },
                    timeout=8,
                )
                if not resp.ok:
                    err = resp.json().get("error") if resp.headers.get("content-type", "").startswith("application/json") else ""
                    if err == "invalid_grant" or resp.status_code in (400, 401):
                        self.repo.save_connection(
                            subscriber_id,
                            status="RECONNECT_REQUIRED",
                            google_subject=conn["google_subject"],
                            masked_email=conn["masked_email"],
                            granted_scopes=conn["granted_scopes"],
                        )
                        self.repo.disable_scheduling(subscriber_id, reason_code="RECONNECT_REQUIRED")
                    return None
                refreshed = resp.json()
                access_token = refreshed["access_token"]
                if refreshed.get("refresh_token"):
                    secret["refresh_token"] = refreshed["refresh_token"]
                secret["access_token"] = access_token
                secret["expiry_utc"] = (datetime.now(UTC) + timedelta(seconds=int(refreshed.get("expires_in", 3600)))).isoformat()
                self.vault.save_secret(subscriber_id, secret, ref=conn["token_vault_ref"])

            return Credentials(
                token=access_token,
                refresh_token=secret["refresh_token"],
                token_uri=GOOGLE_TOKEN_URI,
                client_id=client_id,
                client_secret=client_secret,
                scopes=conn["granted_scopes"],
            )

    def disconnect(self, subscriber_id: str, actor_role: str = "owner") -> dict[str, Any]:
        self.repo.disable_scheduling(subscriber_id, actor_role=actor_role, reason_code="OWNER_DISCONNECT")
        conn = self.repo.get_connection(subscriber_id)
        secret = self.vault.load_secret(conn["token_vault_ref"]) if conn.get("token_vault_ref") else None
        if secret and (secret.get("refresh_token") or secret.get("access_token")):
            tok = secret.get("refresh_token") or secret.get("access_token")
            try:
                requests.post(GOOGLE_REVOKE_URI, params={"token": tok}, timeout=5)
            except requests.RequestException:
                pass
        self.vault.delete_secret(conn.get("token_vault_ref"))
        self.repo.save_advisory_blocks(subscriber_id, "gmail", [])
        self.repo.save_connection(subscriber_id, status="DISCONNECTED", google_subject=None, masked_email=None, token_vault_ref=None, granted_scopes=[])
        self.repo.audit(subscriber_id, None, actor_role, "GOOGLE_DISCONNECTED", "REVOKED")
        return {"status": "DISCONNECTED"}
