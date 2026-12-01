"""Publish observed worker state without changing the calling or consent path."""
from copy import deepcopy
import sqlite3
import time

from showcase_config import enabled
from showcase_store import ShowcaseStore
from voice_config import db_path


def make_store():
    return ShowcaseStore(db_path()) if enabled() else None


def projection(room, active):
    call = room.call
    permitted = call.collecting and call.outcome != "Declined"
    return {
        "id": call.id, "subscriber": call.subscriber, "scenario": room.scenario,
        "transport": room.transport, "source": room.source, "connected": room.ready.is_set(),
        "observed": time.time(), "active": active, "state": room.state if active else "ended", "lifecycle": call.lifecycle if active else "ENDED",
        "provider": call.provider if room.greeted else None,
        "outcome": call.outcome, "consent": call.consent, "collecting": permitted,
        "disclosed": call.disclosed, "consentStatus": call.consent_status, "awaitingConfirmation": permitted and call.armed, "saved": room.saved,
        "created": call.created.timestamp(), "duration": round(time.monotonic() - call.started, 2),
        "turns": [turn.model_dump() for turn in call.turns] if permitted else [],
        "fields": deepcopy(call.evidence.fields) if permitted else {},
        "history": deepcopy(call.evidence.history) if permitted else [],
        "latency": call.latencies[-1].total_s if call.latencies else None,
        "transitions": [event.model_dump(mode="json") for event in call.transitions],
        "recovery": room.recovery, "rehearsal": room.rehearsal and bool(room.greeted),
    }


def write(store, data):
    try:
        store.publish(data)
    except sqlite3.Error:
        # Projection writes cannot delay or interrupt the conversation.
        return
