"""Loopback operator and HTTPS mobile configuration for the showcase."""
import os
from urllib.parse import urlsplit

SCENARIOS = {
    "delivery": ("Urgent business delivery", "Ask Akua to confirm tomorrow’s delivery before two. Say that it is urgent."),
    "appointment": ("Appointment confirmation", "Leave the date, time and location of an appointment. Have the assistant read them back."),
    "callback": ("Personal callback", "Request a callback after half past four. Use a fictional name."),
    "correction": ("Caller changes a detail", "Start with two o’clock. Interrupt the readback and change it to three."),
    "refusal": ("Caller refuses AI processing", "Tell the assistant you do not want to leave a message. The inbox should stay unchanged."),
    "failover": ("Automatic service recovery", "Once details are captured, use Presentation Failure Test and confirm after recovery."),
    "unavailable": ("Both voice services unavailable", "Rehearse unavailability using the offline demo controls or an isolated stack with voice services disabled."),
    "sip": ("Private SIP call forwarding", "Dial 6002 from the authorised Android handset. Let the call ring before the private AI diversion."),
    "notification": ("Subscriber notification delivery", "Open both mobile links before calling. Confirm once and watch for the subscriber notification."),
}


def local_origin():
    return os.getenv("SHOWCASE_LOCAL_ORIGIN", "http://127.0.0.1:8770")


def remote_origin():
    return os.getenv("SHOWCASE_PUBLIC_ORIGIN", "").strip()


def validate_origins():
    local, remote = urlsplit(local_origin()), urlsplit(remote_origin())
    if local.scheme != "http" or local.hostname != "127.0.0.1" or not local.port or local_origin() != f"http://{local.netloc}":
        raise ValueError("SHOWCASE_LOCAL_ORIGIN must be http://127.0.0.1:<port>.")
    if remote_origin() and (
        remote.scheme != "https" or not remote.hostname or remote.username or remote_origin() != f"https://{remote.netloc}"
        or remote.hostname in {"localhost", "127.0.0.1", "::1"}
    ):
        raise ValueError("SHOWCASE_PUBLIC_ORIGIN must be a dedicated HTTPS origin with no path.")
    media_url = urlsplit(os.getenv("VOICE_BROWSER_LIVEKIT_URL") or os.getenv("LIVEKIT_URL", ""))
    if remote_origin() and (media_url.scheme != "wss" or media_url.hostname in {None, "localhost", "127.0.0.1", "::1"}):
        raise ValueError("Remote mobile sessions require a reachable wss:// LiveKit endpoint.")


def enabled():
    return os.getenv("SHOWCASE_MODE") == "1"
