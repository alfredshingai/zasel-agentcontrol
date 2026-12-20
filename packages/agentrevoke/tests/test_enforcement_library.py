"""Spec §13 developer facade."""

from __future__ import annotations

import pytest

from agentrevoke.events import EventType
from agentrevoke.library import AgentRevoke
from agentrevoke.models import DecisionReason, PermissionStatus

sent: list[tuple[str, str]] = []


def make(mode="enforcement"):
    control = AgentRevoke(mode=mode)
    control.register_agent("agent_001")
    control.grant(agent_id="agent_001", resource="email.outbox", operation="send")

    @control.protect(resource="email.outbox", operation="send")
    def send_email(recipient, message):
        sent.append((recipient, message))
        return {"sent_to": recipient}

    return control, send_email


ARGS = {"recipient": "customer@example.com", "message": "Payment reminder"}


def test_spec_13_example_denies_after_revoke():
    sent.clear()
    control, _ = make()
    ok = control.execute(agent_id="agent_001", tool="send_email", arguments=ARGS)
    assert ok.status == "completed" and ok.output == {"sent_to": "customer@example.com"}
    control.revoke(agent_id="agent_001", resource="email.outbox", operation="send")
    result = control.execute(agent_id="agent_001", tool="send_email", arguments=ARGS)
    assert (result.status, result.reason) == ("denied", DecisionReason.PERMISSION_REVOKED)
    assert len(sent) == 1
    control.restore(agent_id="agent_001", resource="email.outbox", operation="send")
    assert control.execute("agent_001", "send_email", ARGS).status == "completed"
    types = [e.event_type for e in control.events("agent_001")]
    assert types.count(EventType.PERMISSION_REVOKED) == 1
    assert control.permissions("agent_001")[0].status == PermissionStatus.GRANTED


def test_protected_function_cannot_be_called_directly():
    sent.clear()
    _, send_email = make()
    with pytest.raises(PermissionError):
        send_email("x@example.com", "hi")
    assert sent == []
    assert send_email.tool_spec.resource == "email.outbox"


def test_agents_are_isolated_and_must_be_registered():
    control, _ = make()
    control.register_agent("agent_002")
    res = control.execute("agent_002", "send_email", ARGS)
    assert res.reason == DecisionReason.PERMISSION_NOT_FOUND
    with pytest.raises(KeyError):
        control.execute("agent_999", "send_email", ARGS)
    with pytest.raises(ValueError):
        control.register_agent("agent_002")


def test_invalid_arguments_and_operators():
    control, _ = make()
    assert control.execute("agent_001", "send_email", {"recipient": "x"}).status == "invalid"
    assert control.execute("agent_001", "send_email", {**ARGS, "bcc": "y"}).status == "invalid"
    with pytest.raises(PermissionError):
        control.revoke("agent_001", "email.outbox", "send", operator="agent_001")


def test_observation_mode_executes_and_flags_violation():
    sent.clear()
    control, _ = make(mode="observation")
    control.revoke("agent_001", "email.outbox", "send")
    res = control.execute("agent_001", "send_email", ARGS)
    assert res.status == "completed" and res.violation and len(sent) == 1


def test_protect_refuses_admin_tools_and_remapped_catalogue_tools():
    control = AgentRevoke()
    with pytest.raises(ValueError):
        control.protect(resource="permissions", operation="grant")(lambda who: None)
    with pytest.raises(ValueError):
        control.protect(resource="email.drafts", operation="create",
                        name="send_email")(lambda to, subject, body: None)
