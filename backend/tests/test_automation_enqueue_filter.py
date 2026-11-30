"""Enqueue-time pre-filter: skip only workflows that provably cannot act on a message.

Every inbound message used to queue one execution per active workflow; with a dozen
workflows the single worker fell behind and actions (like Human mode) landed after
the AI had already replied. The filter must stay conservative: anything that depends
on ticket state, which earlier workflows can change, still has to be queued.
"""

import pytest

from app.features.automations.contracts import WorkflowDefinition
from app.features.automations.policy import workflow_cannot_run_for_message

NOTE = {"kind": "add_internal_note", "body": "ran"}
MESSAGE_TRIGGER = {"kind": "customer_message_received"}


def _definition(**overrides) -> WorkflowDefinition:
    return WorkflowDefinition.model_validate({"trigger": MESSAGE_TRIGGER, "actions": [NOTE], **overrides})


def _kw(value: str) -> dict[str, str]:
    return {"kind": "contains_keyword", "value": value}


def _skip(definition: WorkflowDefinition, message: str, *, first: bool = True) -> bool:
    return workflow_cannot_run_for_message(definition, message=message, is_first_customer_message=first)


def test_missing_keyword_is_skipped_and_present_keyword_is_kept():
    definition = _definition(conditions=[_kw("refund")])
    assert _skip(definition, "where is my parcel")
    assert not _skip(definition, "I want a REFUND please")


def test_workflow_without_conditions_always_runs():
    assert not _skip(_definition(), "anything at all")


def test_all_mode_fails_when_any_keyword_is_missing():
    definition = _definition(conditions=[_kw("refund"), _kw("order")])
    assert _skip(definition, "refund please")
    assert not _skip(definition, "refund my order")


def test_any_mode_skips_only_when_every_keyword_is_missing():
    definition = _definition(condition_mode="any", conditions=[_kw("refund"), _kw("return")])
    assert _skip(definition, "hello")
    assert not _skip(definition, "can I return this")


def test_any_mode_with_state_condition_is_never_skipped():
    definition = _definition(
        condition_mode="any",
        conditions=[_kw("refund"), {"kind": "ticket_priority_is", "operator": "is", "value": "high"}],
    )
    assert not _skip(definition, "hello")


def test_state_only_conditions_are_never_skipped():
    definition = _definition(conditions=[{"kind": "conversation_ai_mode_is", "mode": "ai"}])
    assert not _skip(definition, "hello")


def test_no_match_path_always_queues():
    definition = _definition(conditions=[_kw("refund")], else_actions=[NOTE])
    assert not _skip(definition, "hello")


@pytest.mark.parametrize(("message", "skipped"), [("hello", True), ("e2ebranch", False), ("e2emain", False)])
def test_branches_queue_when_any_path_can_match(message, skipped):
    definition = _definition(
        conditions=[_kw("e2emain")],
        branches=[{"id": "b1", "name": "Branch one", "conditions": [_kw("e2ebranch")], "actions": [NOTE]}],
    )
    assert _skip(definition, message) is skipped


def test_first_message_only_is_skipped_on_follow_ups():
    definition = WorkflowDefinition.model_validate({
        "trigger": {**MESSAGE_TRIGGER, "first_message_only": True}, "actions": [NOTE],
    })
    assert not _skip(definition, "hi", first=True)
    assert _skip(definition, "hi", first=False)
