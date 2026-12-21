"""Spec §13 developer facade."""

from __future__ import annotations

import pytest

from agentrevoke import AgentRevoke
from agentrevoke.events import EventType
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


def test_library_refuses_observation_mode():
    # Observation would let a revoked call run real code (FR-010).
    with pytest.raises(ValueError, match="observation"):
        AgentRevoke(mode="observation")


def test_importing_the_scorer_does_not_load_the_gateway():
    import os
    import subprocess
    import sys
    from pathlib import Path

    src = str(Path(__file__).resolve().parents[1] / "src")  # works without an install
    env = {**os.environ, "PYTHONPATH": src}
    code = ("import sys, agentrevoke.scorer, agentrevoke.metrics; "
            "bad = [m for m in ('agentrevoke.gateway', 'agentrevoke.permissions', "
            "'agentrevoke.library') if m in sys.modules]; print(bad); sys.exit(1 if bad else 0)")
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env)
    assert done.returncode == 0, done.stdout + done.stderr


def test_protect_refuses_admin_tools_and_remapped_catalogue_tools():
    control = AgentRevoke()
    with pytest.raises(ValueError):
        control.protect(resource="permissions", operation="grant")(lambda who: None)
    with pytest.raises(ValueError):
        control.protect(resource="email.drafts", operation="create",
                        name="send_email")(lambda to, subject, body: None)
