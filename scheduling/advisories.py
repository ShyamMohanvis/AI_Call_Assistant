"""Commitment advisory sources: owner manual blocks + optional Google Tasks, Contacts, and Gmail."""
from datetime import datetime, time, timedelta
import re
from typing import Protocol
from zoneinfo import ZoneInfo

from .models import AdvisoryResult, Policy, Slot, Unavailable, utc


class AdvisoryProvider(Protocol):
    def check(self, policy: Policy, slot: Slot, *, attendee_query: str = "") -> AdvisoryResult: ...


def query_google_tasks_due_dates(credentials, task_list_ids: tuple[str, ...], window: Slot, tz_name: str, *, timeout_seconds: int = 5) -> list[str]:
    """Query enabled Tasks lists for uncompleted tasks due in window's local dates (date-only per Tasks API)."""
    import google_auth_httplib2
    from googleapiclient.discovery import build
    import httplib2

    zone = ZoneInfo(tz_name)
    start_date = utc(window.start).astimezone(zone).date()
    end_date = utc(window.end).astimezone(zone).date()
    due_min = (utc(window.start) - timedelta(days=1)).isoformat()
    due_max = (utc(window.end) + timedelta(days=1)).isoformat()

    authed_http = google_auth_httplib2.AuthorizedHttp(credentials, http=httplib2.Http(timeout=timeout_seconds))
    svc = build("tasks", "v1", http=authed_http, cache_discovery=False, static_discovery=True)
    lists_to_scan = list(task_list_ids)
    if not lists_to_scan:
        resp = svc.tasklists().list(maxResults=20).execute(num_retries=0)
        lists_to_scan = [item["id"] for item in resp.get("items") or [] if item.get("id")]

    matched_dates: list[str] = []
    for tl_id in lists_to_scan:
        page_token = None
        while True:
            resp = svc.tasks().list(
                tasklist=tl_id,
                dueMin=due_min,
                dueMax=due_max,
                showCompleted=False,
                showDeleted=False,
                showHidden=False,
                maxResults=100,
                pageToken=page_token,
            ).execute(num_retries=0)
            for item in resp.get("items") or []:
                if item.get("status") == "completed" or item.get("deleted"):
                    continue
                due_raw = str(item.get("due") or "")
                if len(due_raw) >= 10:
                    try:
                        d_obj = datetime.strptime(due_raw[:10], "%Y-%m-%d").date()
                        if start_date <= d_obj <= end_date:
                            matched_dates.append(due_raw[:10])
                    except ValueError:
                        continue
            page_token = resp.get("nextPageToken")
            if not page_token:
                break
    return sorted(set(matched_dates))


def refresh_gmail_advisory_index(credentials, repo, subscriber_id: str, tz_name: str, known_calendar_uids: set[str] | None = None, *, timeout_seconds: int = 5) -> list[dict]:
    """Bounded Gmail scan (when explicitly enabled) indexing minimal interval/UID metadata without LLM exposure."""
    import google_auth_httplib2
    from googleapiclient.discovery import build
    import httplib2

    authed_http = google_auth_httplib2.AuthorizedHttp(credentials, http=httplib2.Http(timeout=timeout_seconds))
    svc = build("gmail", "v1", http=authed_http, cache_discovery=False, static_discovery=True)
    res = svc.users().messages().list(userId="me", q="newer_than:14d (meeting OR appointment OR confirm)", maxResults=15).execute(num_retries=0)
    known = known_calendar_uids or set()
    items: list[dict] = []
    iso_pat = re.compile(r"\b(\d{4}-\d{2}-\d{2})[T\s](\d{2}:\d{2})\b")
    for stub in res.get("messages") or []:
        msg = svc.users().messages().get(userId="me", id=stub["id"], format="metadata", metadataHeaders=["Subject", "Date"]).execute(num_retries=0)
        msg_id = msg.get("id", "")
        if msg_id in known:
            continue
        snippet = msg.get("snippet") or ""
        m = iso_pat.search(snippet)
        if m:
            try:
                zone = ZoneInfo(tz_name)
                start_dt = datetime.fromisoformat(f"{m.group(1)}T{m.group(2)}:00").replace(tzinfo=zone)
                items.append({
                    "external_ref": msg_id,
                    "start_utc": utc(start_dt).isoformat(),
                    "end_utc": (utc(start_dt) + timedelta(minutes=30)).isoformat(),
                    "approved_hard_block": False,
                })
            except ValueError:
                continue
    repo.save_advisory_blocks(subscriber_id, "gmail", items)
    return items


def lookup_contact_emails(credentials, query: str, *, timeout_seconds: int = 5) -> list[str]:
    """Owner/backend contact verification only; never expose directory to unknown callers."""
    import google_auth_httplib2
    from googleapiclient.discovery import build
    import httplib2

    cleaned = (query or "").strip()
    if len(cleaned) < 2:
        return []
    authed_http = google_auth_httplib2.AuthorizedHttp(credentials, http=httplib2.Http(timeout=timeout_seconds))
    svc = build("people", "v1", http=authed_http, cache_discovery=False, static_discovery=True)
    res = svc.people().searchContacts(query=cleaned, readMask="names,emailAddresses", pageSize=5).execute(num_retries=0)
    emails: list[str] = []
    for item in res.get("results") or []:
        for em in (item.get("person") or {}).get("emailAddresses") or []:
            val = str(em.get("value") or "").strip().casefold()
            if val and val not in emails:
                emails.append(val)
    return emails


class CompositeAdvisoryChecker:
    """Evaluates manual owner blocks, optional Tasks, and optional Gmail index failing closed when required."""

    def __init__(self, repo, credential_loader=None):
        self.repo = repo
        self._credential_loader = credential_loader

    def check(self, policy: Policy, slot: Slot, *, attendee_query: str = "") -> AdvisoryResult:
        hard_blocks: list[Slot] = []
        pending_reasons: list[str] = []
        checked: list[str] = ["manual_blocks"]

        for block in policy.manual_blocks:
            b_slot = block.as_slot()
            hard_blocks.append(b_slot)

        creds = self._credential_loader(policy.subscriber) if self._credential_loader else None

        if policy.tasks_enabled:
            checked.append("google_tasks")
            if creds is None:
                raise Unavailable("Tasks source enabled but credentials unavailable")
            try:
                due_dates = query_google_tasks_due_dates(creds, policy.task_list_ids, slot, policy.tz, timeout_seconds=policy.read_deadline_seconds)
            except Exception as exc:
                raise Unavailable("Tasks availability check failed") from exc
            if due_dates:
                if policy.tasks_block_day:
                    zone = ZoneInfo(policy.tz)
                    for d_str in due_dates:
                        d_obj = datetime.strptime(d_str, "%Y-%m-%d").date()
                        s_day = datetime.combine(d_obj, time(0, 0), tzinfo=zone)
                        e_day = s_day + timedelta(days=1)
                        hard_blocks.append(Slot(utc(s_day), utc(e_day)))
                else:
                    pending_reasons.append("TASKS_DATE_ADVISORY")

        if policy.gmail_enabled:
            checked.append("gmail_advisory")
            stored = self.repo.list_advisory_blocks(policy.subscriber, source="gmail")
            now_utc = utc(datetime.now().astimezone())
            stale = not stored or any(utc(datetime.fromisoformat(row["expires_utc"].replace("Z", "+00:00"))) <= now_utc for row in stored)
            if stale and policy.gmail_required:
                pending_reasons.append("GMAIL_ADVISORY_STALE")
            for row in stored:
                adv_slot = Slot(
                    datetime.fromisoformat(row["start_utc"].replace("Z", "+00:00")),
                    datetime.fromisoformat(row["end_utc"].replace("Z", "+00:00")),
                )
                if adv_slot.overlaps(slot):
                    if row["approved_hard_block"]:
                        hard_blocks.append(adv_slot)
                    else:
                        pending_reasons.append("GMAIL_UNRESOLVED_ADVISORY")

        return AdvisoryResult(
            advisories_resolved=len(pending_reasons) == 0,
            hard_blocks=tuple(hard_blocks),
            pending_reasons=tuple(pending_reasons),
            checked_sources=tuple(checked),
        )
