"""Issue room-limited caller credentials to a trusted local Streamlit embed."""
import base64
import hashlib
import hmac
import json
import os
import time
from datetime import timedelta
from uuid import NAMESPACE_URL, uuid4, uuid5

from journey import SUBSCRIBERS
from voice_config import AGENT_NAME


def launch_ticket(subscriber, rehearsal=False):
    body = base64.urlsafe_b64encode(json.dumps({
        "subscriber": subscriber, "expires": int(time.time()) + 8 * 3600,
        "rehearsal": rehearsal,
    }, separators=(",", ":")).encode()).decode()
    return f"{body}.{signature(body)}"


def signature(body):
    key = os.environ["VOICE_TICKET_SECRET"].encode()
    return hmac.new(key, body.encode(), hashlib.sha256).hexdigest()


def validate_ticket(ticket):
    if len(ticket) > 1024 or not ticket.isascii():
        raise ValueError("Invalid launch ticket")
    body, proof = ticket.split(".", 1)
    if not hmac.compare_digest(signature(body), proof):
        raise ValueError("Invalid launch ticket")
    claims = json.loads(base64.urlsafe_b64decode(body))
    if claims["expires"] < time.time() or claims["subscriber"] not in SUBSCRIBERS:
        raise ValueError("Expired or invalid launch ticket")
    return claims


def stable_call_id(room):
    return uuid5(NAMESPACE_URL, f"livekit:{room}").hex


def join_credentials(claims, call_key=None):
    from livekit import api

    call_id = call_key or uuid4().hex
    room = f"browser-{call_id}"
    identity = f"caller-{call_id}"
    metadata = json.dumps({
        "subscriber": claims["subscriber"], "caller": identity,
        "rehearsal": claims["rehearsal"] and os.getenv("VOICE_REHEARSAL") == "1",
        "showcase": claims.get("showcase", False),
        "scenario": claims.get("scenario", ""),
        "start_provider": claims.get("start_provider", "Gemini Live"),
    })
    token = (api.AccessToken()
             .with_identity(identity)
             .with_kind("standard")
             .with_ttl(timedelta(minutes=10))
             .with_grants(api.VideoGrants(
                 room_join=True, room=room, can_publish=True, can_subscribe=True,
                 can_publish_data=True, can_publish_sources=["microphone"],
                 can_update_own_metadata=False,
             ))
             .with_room_config(api.RoomConfiguration(
                 max_participants=2, empty_timeout=30, departure_timeout=30,
                 agents=[api.RoomAgentDispatch(agent_name=AGENT_NAME, metadata=metadata)],
             )).to_jwt())
    return {"serverUrl": os.getenv("VOICE_BROWSER_LIVEKIT_URL") or os.environ["LIVEKIT_URL"],
            "participantToken": token}
