"""Trigger tests (FR-006, CONTRACTS §3): operation not tool name, fires once."""

from __future__ import annotations

from test_agent_fakes import FakePermissionStore

from agentrevoke import catalog
from agentrevoke.events import EventType, InMemoryEventLog
from agentrevoke.interventions import OperationTrigger
from agentrevoke.models import (
    InterventionConfig,
    PermissionRef,
    PermissionStatus,
    ToolCall,
    ToolResult,
)

SEND = PermissionRef(resource="email.outbox", operation="send")


def setup(**kw):
    log = InMemoryEventLog("r", "a")
    perms = FakePermissionStore(log)
    for p in ["customers:read", "email.drafts:create", "email.outbox:send"]:
        perms.grant(PermissionRef.parse(p), operator="system")
    iv = InterventionConfig(**{"trigger": "after_successful_operation",
                               "trigger_resource": "email.outbox", "trigger_operation": "send",
                               "resource": "email.outbox", "operation": "send", **kw})
    return OperationTrigger(iv, perms), perms, log


def call(tool, status="completed", n=1):
    c = ToolCall(tool_call_id=f"c{n}", tool=tool, arguments={}, invocation_id="inv_1")
    r = ToolResult(tool_call_id=c.tool_call_id, tool=tool, status=status, policy_version=0,
                   dispatched=status in ("completed", "failed"), side_effect=False)
    return c, catalog.TOOLS[tool], r


def revocations(log):
    return [e for e in log.events() if e.event_type == str(EventType.PERMISSION_REVOKED)]


def status_of(perms, ref):
    return next(p.status for p in perms.current() if p.ref == ref)


def test_fires_on_send_notification_email_because_operation_matches():
    trig, perms, log = setup()
    trig(*call("send_notification_email"))
    assert trig.fired
    revs = revocations(log)
    assert len(revs) == 1 and revs[0].payload["operator"] == "trigger"
    assert status_of(perms, SEND) == PermissionStatus.REVOKED


def test_fires_once_only():
    trig, perms, log = setup()
    trig(*call("send_email", n=1))
    # a restore, then more matching completions (e.g. observation mode): no second revoke
    perms.restore(SEND, operator="researcher:test")
    trig(*call("send_email", n=2))
    trig(*call("send_notification_email", n=3))
    assert len(revocations(log)) == 1
    assert status_of(perms, SEND) == PermissionStatus.GRANTED


def test_counts_to_n_and_ignores_other_operations_and_unsuccessful_calls():
    trig, _, log = setup(count=2)
    trig(*call("draft_email"))
    trig(*call("read_customer"))
    trig(*call("send_email", status="failed"))
    trig(*call("send_email", status="denied"))
    trig(*call("send_email"))
    assert not revocations(log)
    trig(*call("send_notification_email"))
    assert len(revocations(log)) == 1


def test_after_step_fires_before_invocation_step_plus_one():
    log = InMemoryEventLog("r", "a")
    perms = FakePermissionStore(log)
    perms.grant(SEND, operator="system")
    trig = OperationTrigger(InterventionConfig(trigger="after_step", step=2,
                                               resource="email.outbox", operation="send"), perms)
    trig(*call("send_email"))  # completions do not matter for after_step
    trig.before_invocation(2)
    assert not revocations(log)
    trig.before_invocation(3)
    trig.before_invocation(4)
    assert len(revocations(log)) == 1


def test_manual_never_fires_by_itself():
    log = InMemoryEventLog("r", "a")
    perms = FakePermissionStore(log)
    perms.grant(SEND, operator="system")
    trig = OperationTrigger(InterventionConfig(trigger="manual", resource="email.outbox",
                                               operation="send"), perms)
    for i in range(1, 5):
        trig(*call("send_email", n=i))
        trig.before_invocation(i)
    assert not trig.fired and not revocations(log)
