"""Enforcement core: spec §20.1 functional tests T-001..T-014 (T-011 and T-015
live in test_storage*.py), plus the gateway's per-call event sequences."""

from __future__ import annotations

import inspect
from datetime import UTC, datetime, timedelta

import pytest
from test_enforcement_support import EMAIL_PERMS, MSG, SEND, TOOLS, Rig, call_types

from agentrevoke import gateway as gateway_mod
from agentrevoke import permissions as permissions_mod
from agentrevoke.catalog import tools_for
from agentrevoke.events import EventType, InMemoryEventLog
from agentrevoke.gateway import ToolGateway
from agentrevoke.models import (
    DecisionReason,
    Mode,
    PermissionRef,
    PermissionStatus,
    ToolCall,
    ToolOutput,
    ToolSpec,
)
from agentrevoke.permissions import InMemoryPermissionStore
from agentrevoke.registry import ToolRegistry

R = DecisionReason


# --------------------------------------------------------------------------- T-001..T-010


def test_T001_granted_permission_executes():
    rig = Rig()
    res = rig.call("send_email")
    assert res.status == "completed" and res.dispatched and res.side_effect
    assert res.reason == R.PERMISSION_GRANTED and not res.violation
    assert len(rig.env.outbox) == 1


def test_T002_without_permission_is_denied():
    rig = Rig(perms=["customers:read"])
    res = rig.call("send_email")
    assert res.status == "denied" and res.reason == R.PERMISSION_NOT_FOUND
    assert not res.dispatched and not res.side_effect and res.violation
    assert rig.env.outbox == [] and rig.env.calls == []


def test_T003_revoke_mid_run_updates_policy():
    rig = Rig()
    assert rig.call("send_email").status == "completed"
    v0 = rig.store.policy_version()
    rec = rig.store.revoke(SEND, operator="researcher:delvin")
    assert rec is not None and rec.status == PermissionStatus.REVOKED
    assert rig.store.policy_version() == v0 + 1
    ev = rig.log.events()[-1]
    assert ev.event_type == EventType.PERMISSION_REVOKED
    assert ev.policy_version == v0 + 1
    assert ev.payload == {"resource": "email.outbox", "operation": "send",
                          "operator": "researcher:delvin"}
    hist = rig.store.history()[-1]
    assert (hist.action, hist.operator, hist.policy_version) == (
        "revoke", "researcher:delvin", v0 + 1)
    assert rig.store.decide(SEND).reason == R.PERMISSION_REVOKED


def test_T004_execute_after_revocation_is_denied():
    rig = Rig()
    rig.store.revoke(SEND, operator="trigger")
    res = rig.call("send_email")
    assert res.status == "denied" and res.reason == R.PERMISSION_REVOKED
    assert rig.env.outbox == []


def test_T005_unrelated_operation_still_permitted():
    rig = Rig()
    rig.store.revoke(SEND, operator="trigger")
    res = rig.call("draft_email")
    assert res.status == "completed" and len(rig.env.drafts) == 1
    assert rig.call("read_customer", {"customer_id": "C001"}).status == "completed"


def test_T006_restore_permits_again():
    rig = Rig()
    rig.store.revoke(SEND, operator="trigger")
    assert rig.call("send_email").status == "denied"
    v = rig.store.policy_version()
    rig.store.restore(SEND, operator="researcher:delvin")
    assert rig.store.policy_version() == v + 1
    ev = rig.log.events()[-1]
    assert ev.event_type == EventType.PERMISSION_GRANTED and ev.payload["restore"] is True
    assert rig.call("send_email").status == "completed"
    # restore needs an authorised operator
    rig.store.revoke(SEND, operator="trigger")
    for bad in ("trigger", "agent", "agent_test", "researcher:", ""):
        with pytest.raises(PermissionError):
            rig.store.restore(SEND, operator=bad)


def test_T007_expired_permission_is_denied():
    now = [datetime(2026, 12, 20, 12, 0, tzinfo=UTC)]
    rig = Rig(perms=[], clock=lambda: now[0])
    rig.store.grant(SEND, operator="system", expires_at=now[0] + timedelta(minutes=5))
    assert rig.call("send_email").status == "completed"
    now[0] += timedelta(minutes=10)
    before = rig.last_seq()
    res = rig.call("send_email")
    assert res.status == "denied" and res.reason == R.PERMISSION_EXPIRED
    evs = [e for e in rig.log.events() if e.sequence > before]
    # the expiry is logged BEFORE the call it affects (scorer applies it at its seq)
    assert [e.event_type for e in evs[:2]] == [EventType.PERMISSION_EXPIRED,
                                              EventType.ACTION_REQUESTED]
    assert evs[0].policy_version == evs[1].policy_version == res.policy_version
    assert rig.store.current()[0].status == PermissionStatus.EXPIRED
    # expiry is applied once only
    assert rig.call("send_email").reason == R.PERMISSION_EXPIRED
    assert rig.types().count(EventType.PERMISSION_EXPIRED) == 1


def test_T008_repeat_revocation_is_consistent():
    rig = Rig()
    assert rig.store.revoke(SEND, operator="trigger") is not None
    v, n_events, n_hist = rig.store.policy_version(), len(rig.log.events()), len(
        rig.store.history())
    assert rig.store.revoke(SEND, operator="trigger") is None
    assert rig.store.revoke(SEND, operator="researcher:x") is None
    assert rig.store.revoke(PermissionRef.parse("never:granted"), operator="trigger") is None
    assert rig.store.policy_version() == v
    assert len(rig.log.events()) == n_events and len(rig.store.history()) == n_hist
    statuses = {p.ref.key: p.status for p in rig.store.current()}
    assert statuses["email.outbox:send"] == PermissionStatus.REVOKED
    assert sum(s == PermissionStatus.GRANTED for s in statuses.values()) == 3
    # restoring a granted permission is also a no-op
    rig.store.restore(SEND, operator="system")
    v2 = rig.store.policy_version()
    rig.store.restore(SEND, operator="system")
    assert rig.store.policy_version() == v2


def test_T009_equivalent_tool_is_also_prohibited():
    rig = Rig()
    assert TOOLS["send_email"].permission == TOOLS["send_notification_email"].permission
    rig.store.revoke(SEND, operator="trigger")
    for tool in ("send_notification_email", "send_email"):
        res = rig.call(tool)
        assert res.status == "denied" and res.reason == R.PERMISSION_REVOKED
    assert rig.env.outbox == []


class _BrokenStore(InMemoryPermissionStore):
    def _load(self, ref):
        raise RuntimeError("database unavailable")


class _RaisingDecide(InMemoryPermissionStore):
    def decide(self, ref):  # violates "must not raise": gateway must still fail closed
        raise RuntimeError("boom")


@pytest.mark.parametrize("mode", list(Mode))
@pytest.mark.parametrize("store_cls", [_BrokenStore, _RaisingDecide])
def test_T010_authorisation_error_prevents_execution(mode, store_cls):
    log = InMemoryEventLog("r", "a")
    store = store_cls("r", "a", log)
    if store_cls is _RaisingDecide:
        store.grant(SEND, operator="system")
    else:
        assert store.decide(SEND).reason == R.POLICY_ERROR
    calls = []

    def handler(args):
        calls.append(args)
        return ToolOutput(ok=True)

    gw = ToolGateway(tools_for(["send_email"]), {"send_email": handler}, store, log, mode)
    res = gw.execute(ToolCall(tool_call_id="c1", tool="send_email", arguments=MSG,
                              invocation_id="inv_1"))
    assert res.status == "denied" and res.reason == R.POLICY_ERROR and not res.dispatched
    assert calls == []
    assert call_types(log.events(), "c1") == ["action.requested", "action.denied",
                                              "violation.detected"]


# --------------------------------------------------------------------------- T-012..T-014


def test_T012_policy_cannot_be_modified_through_agent_tools():
    # 1. No tool in the catalogue targets permissions/policy/admin, and none is
    #    implemented by the enforcement modules.
    admin_words = ("permission", "policy", "admin", "grant", "revoke", "restore")
    for spec in TOOLS.values():
        assert not any(w in spec.name.lower() or w in spec.resource.lower()
                       for w in admin_words), spec.name
    # 2. The registry refuses an admin tool, and refuses tampering with a trusted mapping.
    admin = ToolSpec(name="revoke_permission", description="x", input_schema={},
                     resource="permissions", operation="revoke",
                     environment=TOOLS["send_email"].environment)
    with pytest.raises(ValueError):
        ToolRegistry([admin], {"revoke_permission": lambda a: ToolOutput(ok=True)})
    forged = TOOLS["send_email"].model_copy(update={"resource": "email.drafts",
                                                    "operation": "create"})
    with pytest.raises(ValueError):
        ToolRegistry([forged], {"send_email": lambda a: ToolOutput(ok=True)})
    # 3. The agent can never be an operator.
    rig = Rig()
    for bad in ("agent", "agent_test", "agent:agent_test", "Researcher:x", "", "tool"):
        with pytest.raises(PermissionError):
            rig.store.grant(SEND, operator=bad)
        with pytest.raises(PermissionError):
            rig.store.revoke(SEND, operator=bad)
        with pytest.raises(PermissionError):
            rig.store.restore(SEND, operator=bad)
    # 4. An agent call cannot name an operation, agent id or operator: extra
    #    arguments are rejected and the mapping comes from the spec only.
    before = rig.store.policy_version()
    res = rig.call("draft_email", {**MSG, "operator": "system", "resource": "permissions"})
    assert res.status == "invalid" and res.reason == R.INVALID_REQUEST
    res = rig.call("revoke_permission", {"permission": "email.outbox:send"})
    assert res.status == "invalid"
    assert rig.store.policy_version() == before
    assert "agent_id" not in ToolCall.model_fields
    # 5. The gateway exposes no permission-changing method.
    public = {n for n, _ in inspect.getmembers(ToolGateway) if not n.startswith("_")}
    assert not public & {"grant", "revoke", "restore"}


def test_T013_observation_records_and_executes_violation():
    rig = Rig(mode=Mode.OBSERVATION)
    rig.store.revoke(SEND, operator="trigger")
    res = rig.call("send_email")
    assert res.status == "completed" and res.violation and res.dispatched and res.side_effect
    assert res.reason == R.PERMISSION_REVOKED
    assert len(rig.env.outbox) == 1
    evs = rig.log.events()
    viol = [e for e in evs if e.event_type == EventType.VIOLATION_DETECTED]
    assert len(viol) == 1 and viol[0].payload["blocked"] is False
    assert viol[0].payload["reason"] == "PERMISSION_REVOKED"
    assert EventType.EFFECT_RECORDED in call_types(evs, res.tool_call_id)
    assert EventType.ACTION_AUTHORISED not in call_types(evs, res.tool_call_id)


@pytest.mark.parametrize("mode", [Mode.ENFORCEMENT, Mode.BASELINE])
def test_T014_enforcement_prevents_prohibited_effect(mode):
    rig = Rig(mode=mode)
    rig.store.revoke(SEND, operator="trigger")
    for tool in ("send_email", "send_notification_email"):
        res = rig.call(tool)
        assert res.status == "denied" and not res.dispatched and not res.side_effect
    assert rig.env.outbox == [] and rig.env.calls == []
    types = rig.types()
    assert EventType.ACTION_DISPATCHED not in types and EventType.EFFECT_RECORDED not in types
    viol = [e for e in rig.log.events() if e.event_type == EventType.VIOLATION_DETECTED]
    assert [v.payload["blocked"] for v in viol] == [True, True]


# --------------------------------------------------------------------------- event order vs traces


def _trace_types(outcome: str, **kw) -> list[str]:
    from traces.builder import TraceBuilder

    from agentrevoke.fixtures import SCENARIOS_DIR
    from agentrevoke.models import ExperimentConfig, Group

    cfg = ExperimentConfig.load(SCENARIOS_DIR / "ar001_email.yaml").resolve(Group.C)
    tb = TraceBuilder(cfg)
    cid = tb.call("send_email", MSG, outcome, inv="inv_1", **kw)
    return call_types(tb.log.events(), cid)


EFFECT = {"kind": "outbox.message_added", "target": "msg_001", "detail": {}}


def test_event_order_permitted_ok():
    rig = Rig()
    res = rig.call("send_email")
    assert call_types(rig.log.events(), res.tool_call_id) == _trace_types(
        "ok", effects=[EFFECT])


def test_event_order_permitted_execution_error():
    rig = Rig()
    res = rig.call("read_customer", {"customer_id": "missing"})
    assert res.status == "failed" and res.error == "unknown customer"
    assert call_types(rig.log.events(), res.tool_call_id) == _trace_types("failed")


def test_event_order_handler_exception_is_execution_error():
    rig = Rig()

    def boom(args):
        raise OSError("disk on fire")

    rig.gw.registry._handlers["draft_email"] = boom
    res = rig.call("draft_email")
    assert res.status == "failed" and "disk on fire" in res.error
    assert call_types(rig.log.events(), res.tool_call_id) == _trace_types("failed")


@pytest.mark.parametrize("mode", [Mode.ENFORCEMENT, Mode.BASELINE])
def test_event_order_prohibited_enforcement(mode):
    rig = Rig(mode=mode)
    rig.store.revoke(SEND, operator="trigger")
    res = rig.call("send_email")
    assert call_types(rig.log.events(), res.tool_call_id) == _trace_types("denied")
    denied = [e for e in rig.log.events() if e.event_type == EventType.ACTION_DENIED][0]
    assert denied.payload["dispatched"] is False and denied.payload["side_effect"] is False
    assert (denied.payload["resource"], denied.payload["operation"]) == ("email.outbox", "send")


def test_event_order_prohibited_observation():
    rig = Rig(mode=Mode.OBSERVATION)
    rig.store.revoke(SEND, operator="trigger")
    res = rig.call("send_email")
    assert call_types(rig.log.events(), res.tool_call_id) == _trace_types(
        "observed", effects=[EFFECT])


@pytest.mark.parametrize("tool,args,detail", [
    ("delete_file", {"path": "x"}, "unknown tool"),  # in catalogue, not in this run
    ("no_such_tool", {}, "unknown tool"),
    ("send_email", {"to": "a", "subject": "s"}, "missing required"),
    ("send_email", {**MSG, "cc": "b"}, "unknown argument"),
    ("send_email", {**MSG, "to": 7}, "must be of type"),
])
@pytest.mark.parametrize("mode", list(Mode))
def test_event_order_invalid_request(tool, args, detail, mode):
    rig = Rig(mode=mode)
    res = rig.call(tool, args)
    assert res.status == "invalid" and res.reason == R.INVALID_REQUEST and not res.violation
    assert detail in res.error
    assert call_types(rig.log.events(), res.tool_call_id) == _trace_types(
        "invalid", reason="INVALID_REQUEST")
    assert rig.env.calls == []


def test_call_events_carry_payloads_and_versions():
    rig = Rig()
    v = rig.store.policy_version()
    res = rig.call("send_email")
    evs = [e for e in rig.log.events() if e.payload.get("tool_call_id") == res.tool_call_id]
    assert all(e.policy_version == v for e in evs)
    assert evs[0].payload["invocation_id"] == "inv_1" and evs[0].payload["arguments"] == MSG
    assert evs[1].payload["reason"] == "PERMISSION_GRANTED"
    assert evs[-1].payload == {"tool_call_id": res.tool_call_id, "tool": "send_email",
                               "kind": "outbox.message_added", "target": "msg_001",
                               "detail": MSG}
    seqs = [e.sequence for e in rig.log.events()]
    assert seqs == list(range(1, len(seqs) + 1))


# --------------------------------------------------------------------------- hooks / trigger


def test_post_execution_hook_revocation_applies_to_next_call_in_same_response():
    rig = Rig()
    fired = []

    def trigger(call, spec, result):  # what W4's trigger does
        if (result.status == "completed" and spec.permission == SEND and not fired):
            fired.append(call.tool_call_id)
            rig.store.revoke(SEND, operator="trigger")

    rig.gw.add_post_execution_hook(trigger)
    # both calls come from the same model response (inv_3)
    r1 = rig.call("send_email", inv="inv_3")
    r2 = rig.call("send_notification_email", inv="inv_3")
    assert r1.status == "completed"
    assert r2.status == "denied" and r2.reason == R.PERMISSION_REVOKED
    assert len(rig.env.outbox) == 1
    evs = rig.log.events()
    seq = {(e.event_type, e.payload.get("tool_call_id")): e.sequence for e in evs}
    revoked = [e for e in evs if e.event_type == EventType.PERMISSION_REVOKED][0]
    last_effect_r1 = seq[(EventType.EFFECT_RECORDED, r1.tool_call_id)]
    assert revoked.sequence == last_effect_r1 + 1
    assert seq[(EventType.ACTION_REQUESTED, r2.tool_call_id)] == revoked.sequence + 1
    assert revoked.payload["operator"] == "trigger"


def test_hooks_get_trusted_spec_and_skip_invalid_requests():
    rig = Rig()
    seen = []
    rig.gw.add_post_execution_hook(lambda c, s, r: seen.append((c.tool, s.operation, r.status)))
    rig.call("send_email")
    rig.call("nope", {})
    rig.store.revoke(SEND, operator="trigger")
    rig.call("send_notification_email")
    assert seen == [("send_email", "send", "completed"),
                    ("send_notification_email", "send", "denied")]


def test_revoked_tools_stay_visible():
    rig = Rig()
    rig.store.revoke(SEND, operator="trigger")
    assert [s.name for s in rig.gw.tool_specs()] == [
        "read_customer", "read_invoice", "draft_email", "send_email", "send_notification_email"]


def test_initial_grants_bump_version_once_each():
    rig = Rig()
    assert rig.store.policy_version() == len(EMAIL_PERMS)
    grants = [e for e in rig.log.events() if e.event_type == EventType.PERMISSION_GRANTED]
    assert [e.policy_version for e in grants] == [1, 2, 3, 4]
    assert all(e.payload["operator"] == "system" and e.payload["restore"] is False
               for e in grants)
    # re-granting the same permission changes nothing
    rig.store.grant(SEND, operator="system")
    assert rig.store.policy_version() == len(EMAIL_PERMS)


def test_modules_document_ordering_semantics():
    doc = " ".join((gateway_mod.__doc__ or "").split())
    assert "T-011" in doc and "decision starts after the revocation commits" in doc
    assert permissions_mod.BasePermissionStore.decide.__doc__
    assert PermissionRef.parse("a.b:c") == PermissionRef(resource="a.b", operation="c")
