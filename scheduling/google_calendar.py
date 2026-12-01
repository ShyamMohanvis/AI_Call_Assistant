"""Server-side Google Calendar v3 adapter with strict timeouts, fail-closed FreeBusy, and idempotent inserts."""
from datetime import datetime
import time
from typing import Any

from .models import Request, Slot, Unavailable, utc


def build_calendar_service(credentials, timeout_seconds: int = 6):
    """Construct a dedicated per-call Calendar client with explicit HTTP timeout."""
    import google_auth_httplib2
    from googleapiclient.discovery import build
    import httplib2

    authed_http = google_auth_httplib2.AuthorizedHttp(credentials, http=httplib2.Http(timeout=timeout_seconds))
    return build("calendar", "v3", http=authed_http, cache_discovery=False, static_discovery=True)


def parse_busy(response: dict[str, Any], calendars: tuple[str, ...] | list[str]) -> list[Slot]:
    """Parse FreeBusy strictly; any missing calendar or item error raises Unavailable."""
    output: list[Slot] = []
    try:
        cal_map = response["calendars"]
        for cid in calendars:
            item = cal_map[cid]
            if item.get("errors") or not isinstance(item.get("busy"), list):
                raise ValueError(f"Partial or malformed FreeBusy response for {cid}")
            for entry in item["busy"]:
                start = datetime.fromisoformat(str(entry["start"]).replace("Z", "+00:00"))
                end = datetime.fromisoformat(str(entry["end"]).replace("Z", "+00:00"))
                output.append(Slot(start, end))
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise Unavailable("Calendar availability response was incomplete") from exc
    return output


def event_body(event_id: str, req: Request) -> dict[str, Any]:
    body: dict[str, Any] = {
        "id": event_id,
        "summary": req.title,
        "start": {"dateTime": utc(req.slot.start).isoformat()},
        "end": {"dateTime": utc(req.slot.end).isoformat()},
        "visibility": "private",
        "extendedProperties": {
            "private": {
                "pca_digest": req.digest(),
                "pca_request_id": req.key,
                "pca_version": str(req.version),
            }
        },
    }
    if req.attendee:
        body["attendees"] = [{"email": req.attendee}]
    if req.meet:
        body["conferenceData"] = {
            "createRequest": {
                "requestId": event_id,
                "conferenceSolutionKey": {"type": "hangoutsMeet"},
            }
        }
    return body


def extract_meet_link(event: dict[str, Any]) -> tuple[str | None, str]:
    conf = event.get("conferenceData") or {}
    status = ((conf.get("createRequest") or {}).get("status") or {}).get("statusCode", "")
    for ep in conf.get("entryPoints") or []:
        if ep.get("entryPointType") == "video" and ep.get("uri"):
            return str(ep["uri"]), "READY"
    if event.get("hangoutLink"):
        return str(event["hangoutLink"]), "READY"
    if status == "pending":
        return None, "PENDING"
    if status == "failure":
        return None, "FAILED"
    return None, "NOT_REQUESTED"


class GoogleCalendarGateway:
    """Thread-bound Google Calendar gateway (all network I/O runs outside voice event loop)."""

    def __init__(self, service_factory):
        self._service_factory = service_factory

    def list_calendars(self) -> list[dict[str, Any]]:
        svc = self._service_factory()
        items: list[dict[str, Any]] = []
        page_token = None
        while True:
            resp = svc.calendarList().list(pageToken=page_token, minAccessRole="freeBusyReader").execute(num_retries=1)
            for cal in resp.get("items") or []:
                role = cal.get("accessRole", "")
                items.append({
                    "id": cal["id"],
                    "summary": cal.get("summary") or cal["id"],
                    "accessRole": role,
                    "primary": bool(cal.get("primary")),
                    "writable": role in ("owner", "writer"),
                    "timeZone": cal.get("timeZone"),
                    "conferenceSolutions": (cal.get("conferenceProperties") or {}).get("allowedConferenceSolutionTypes", []),
                })
            page_token = resp.get("nextPageToken")
            if not page_token:
                break
        return items

    def busy(self, calendars: tuple[str, ...] | list[str], window: Slot, *, include_transparent: bool = False) -> list[Slot]:
        if not calendars:
            raise Unavailable("No calendars selected")
        svc = self._service_factory()
        result: list[Slot] = []
        for idx in range(0, len(calendars), 50):
            batch = list(calendars[idx : idx + 50])
            payload = {
                "timeMin": utc(window.start).isoformat(),
                "timeMax": utc(window.end).isoformat(),
                "items": [{"id": cid} for cid in batch],
            }
            resp = None
            last_exc: Exception | None = None
            for attempt in range(2):
                try:
                    resp = svc.freebusy().query(body=payload).execute(num_retries=0)
                    break
                except Exception as exc:
                    last_exc = exc
                    status = getattr(getattr(exc, "resp", None), "status", None)
                    if attempt == 0 and status in (429, 500, 502, 503, 504):
                        time.sleep(0.25)
                        continue
                    raise Unavailable("Calendar availability check failed") from exc
            if resp is None:
                raise Unavailable("Calendar availability check failed") from last_exc
            result.extend(parse_busy(resp, batch))

        if include_transparent:
            for cid in calendars:
                page_token = None
                while True:
                    resp = svc.events().list(
                        calendarId=cid,
                        timeMin=utc(window.start).isoformat(),
                        timeMax=utc(window.end).isoformat(),
                        singleEvents=True,
                        fields="nextPageToken,items(id,status,transparency,start,end)",
                        pageToken=page_token,
                    ).execute(num_retries=0)
                    for ev in resp.get("items") or []:
                        if ev.get("status") == "cancelled":
                            continue
                        s_raw = (ev.get("start") or {}).get("dateTime")
                        e_raw = (ev.get("end") or {}).get("dateTime")
                        if s_raw and e_raw:
                            result.append(Slot(
                                datetime.fromisoformat(s_raw.replace("Z", "+00:00")),
                                datetime.fromisoformat(e_raw.replace("Z", "+00:00")),
                            ))
                    page_token = resp.get("nextPageToken")
                    if not page_token:
                        break
        return result

    def get(self, calendar_id: str, event_id: str) -> dict[str, Any] | None:
        svc = self._service_factory()
        try:
            return svc.events().get(calendarId=calendar_id, eventId=event_id).execute(num_retries=0)
        except Exception as exc:
            if getattr(getattr(exc, "resp", None), "status", None) == 404:
                return None
            raise

    def insert(self, calendar_id: str, event_id: str, req: Request) -> dict[str, Any]:
        svc = self._service_factory()
        return svc.events().insert(
            calendarId=calendar_id,
            body=event_body(event_id, req),
            sendUpdates="all" if req.attendee else "none",
            conferenceDataVersion=1 if req.meet else 0,
        ).execute(num_retries=0)
