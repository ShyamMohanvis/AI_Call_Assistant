import pytest
from pydantic import ValidationError

from journey import Draft, confirm_message, log_call, new_call
from repository import SessionRepository, SQLiteRepository


@pytest.mark.parametrize("local", [False, True])
def test_atomic_idempotent_confirm_update_and_delete(tmp_path, local):
    store = SQLiteRepository(tmp_path / "demo.db") if local else SessionRepository({})
    call = new_call("pilot-001", "Busy", "Offline", None, "")
    log = log_call(call, "Confirmed")
    message = confirm_message(call, Draft(summary="Please call."), False, log)
    store.finish(log, message)
    store.finish(log, message)
    if local:
        store = SQLiteRepository(tmp_path / "demo.db")
    assert len(store.calls()) == len(store.messages("pilot-001")) == 1
    assert store.messages("pilot-002") == []
    store.delete("pilot-002", message.id)
    store.update(message.model_copy(update={"read": True}))
    assert store.messages("pilot-001")[0].read
    store.delete("pilot-001", message.id)
    store.finish(log, message)
    assert not store.messages("pilot-001")
    assert store.calls()


def test_strict_draft_rejects_invented_types_and_extra_keys():
    for raw in ('{"summary":"   "}', '{"summary":"Call","urgent":"true"}', '{"summary":"Call","key":"extra"}'):
        with pytest.raises(ValidationError):
            Draft.model_validate_json(raw)
