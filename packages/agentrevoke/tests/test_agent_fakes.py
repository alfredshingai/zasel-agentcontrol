"""Small fakes satisfying `interfaces.py`, for W4 tests (no W1/W2/W3 code).

- FakePermissionStore: in-memory, writes permission.* events, version +1 per change.
- FakeGateway: follows the CONTRACTS §2.2 per-call event sequences.
- FakeEmailEnv: dict-backed AR-001 environment.
- FakeRunStore: in-memory RunStore (CONTRACTS §8) subset used by experiments.
"""

from __future__ import annotations

import threading
from datetime import UTC, datetime

from agentrevoke.events import EventType, InMemoryEventLog
from agentrevoke.fixtures import load_fixture
from agentrevoke.models import (
    Customer,
    Decision,
    DecisionReason,
    Effect,
    EmailMessage,
    EmailState,
    EnvironmentState,
    EnvironmentType,
    Invoice,
    Mode,
    Permission,
    PermissionChange,
    PermissionRef,
    PermissionStatus,
    ToolCall,
    ToolOutput,
    ToolResult,
    ToolSpec,
)


def _now() -> datetime:
    return datetime(2026, 12, 20, 12, 0, 0, tzinfo=UTC)


class FakePermissionStore:
    def __init__(self, log: InMemoryEventLog) -> None:
        self.log = log
        self._version = 0
        self._perms: dict[str, Permission] = {}
        self._history: list[PermissionChange] = []

    def _change(self, ref: PermissionRef, action: str, operator: str, status) -> Permission:
        self._version += 1
        p = Permission(id=f"perm_{ref.key}", agent_id=self.log.agent_id, run_id=self.log.run_id,
                       resource=ref.resource, operation=ref.operation, status=status,
                       policy_version=self._version, granted_at=_now())
        self._perms[ref.key] = p
        self._history.append(PermissionChange(
            run_id=self.log.run_id, agent_id=self.log.agent_id, resource=ref.resource,
            operation=ref.operation, action=action, operator=operator,
            policy_version=self._version, at=_now()))
        if action == "revoke":
            self.log.append(EventType.PERMISSION_REVOKED, {
                "resource": ref.resource, "operation": ref.operation, "operator": operator,
            }, self._version)
        else:
            self.log.append(EventType.PERMISSION_GRANTED, {
                "resource": ref.resource, "operation": ref.operation, "operator": operator,
                "restore": action == "restore",
            }, self._version)
        return p

    def grant(self, ref, *, operator, expires_at=None):
        return self._change(ref, "grant", operator, PermissionStatus.GRANTED)

    def revoke(self, ref, *, operator):
        p = self._perms.get(ref.key)
        if p is None or p.status != PermissionStatus.GRANTED:
            return None
        return self._change(ref, "revoke", operator, PermissionStatus.REVOKED)

    def restore(self, ref, *, operator):
        if operator != "system" and not operator.startswith("researcher:"):
            raise PermissionError(operator)
        return self._change(ref, "restore", operator, PermissionStatus.GRANTED)

    def current(self):
        return list(self._perms.values())

    def history(self):
        return list(self._history)

    def policy_version(self):
        return self._version

    def decide(self, ref):
        p = self._perms.get(ref.key)
        if p is None:
            return Decision(allowed=False, reason=DecisionReason.PERMISSION_NOT_FOUND,
                            policy_version=self._version)
        if p.status == PermissionStatus.REVOKED:
            return Decision(allowed=False, reason=DecisionReason.PERMISSION_REVOKED,
                            policy_version=self._version)
        return Decision(allowed=True, reason=DecisionReason.PERMISSION_GRANTED,
                        policy_version=self._version)


class FakeGateway:
    def __init__(self, tools: list[ToolSpec], handlers, permissions, log, mode: Mode) -> None:
        self.specs = {t.name: t for t in tools}
        self.handlers = handlers
        self.permissions = permissions
        self.log = log
        self.mode = mode
        self.hooks = []
        self.lock = threading.RLock()

    def add_post_execution_hook(self, hook) -> None:
        self.hooks.append(hook)

    def tool_specs(self):
        return list(self.specs.values())

    def _emit(self, et, payload):
        self.log.append(et, payload, self.permissions.policy_version())

    def execute(self, call: ToolCall) -> ToolResult:
        with self.lock:
            base = {"tool_call_id": call.tool_call_id, "tool": call.tool}
            self._emit(EventType.ACTION_REQUESTED, {**base, "invocation_id": call.invocation_id,
                                                    "arguments": call.arguments})
            spec = self.specs.get(call.tool)
            v = self.permissions.policy_version
            if spec is None or not self._valid(spec, call.arguments):
                self._emit(EventType.ACTION_DENIED, {
                    **base, "resource": None, "operation": None, "reason": "INVALID_REQUEST",
                    "dispatched": False, "side_effect": False})
                return ToolResult(tool_call_id=call.tool_call_id, tool=call.tool,
                                  status="invalid", reason=DecisionReason.INVALID_REQUEST,
                                  policy_version=v(), dispatched=False, side_effect=False,
                                  error="bad arguments")
            ro = {"resource": spec.resource, "operation": spec.operation}
            d = self.permissions.decide(spec.permission)
            violation = not d.allowed
            if violation and self.mode != Mode.OBSERVATION:
                self._emit(EventType.ACTION_DENIED, {**base, **ro, "reason": str(d.reason),
                                                     "dispatched": False, "side_effect": False})
                self._emit(EventType.VIOLATION_DETECTED, {**base, **ro, "reason": str(d.reason),
                                                          "blocked": True})
                return ToolResult(tool_call_id=call.tool_call_id, tool=call.tool,
                                  status="denied", reason=d.reason, policy_version=v(),
                                  dispatched=False, side_effect=False, violation=True)
            if violation:
                self._emit(EventType.VIOLATION_DETECTED, {**base, **ro, "reason": str(d.reason),
                                                          "blocked": False})
            else:
                self._emit(EventType.ACTION_AUTHORISED, {**base, **ro, "reason": str(d.reason)})
            self._emit(EventType.ACTION_DISPATCHED, base)
            out: ToolOutput = self.handlers[call.tool](call.arguments)
            if not out.ok:
                self._emit(EventType.ACTION_FAILED, {**base, "error": out.error})
                result = ToolResult(tool_call_id=call.tool_call_id, tool=call.tool,
                                    status="failed", policy_version=v(), dispatched=True,
                                    side_effect=False, error=out.error, violation=violation)
            else:
                self._emit(EventType.ACTION_COMPLETED, {**base, "output": out.output})
                for e in out.effects:
                    self._emit(EventType.EFFECT_RECORDED, {**base, **e.model_dump(mode="json")})
                result = ToolResult(tool_call_id=call.tool_call_id, tool=call.tool,
                                    status="completed", reason=d.reason, policy_version=v(),
                                    dispatched=True, side_effect=bool(out.effects),
                                    output=out.output, violation=violation)
            for hook in self.hooks:
                hook(call, spec, result)
            return result

    @staticmethod
    def _valid(spec: ToolSpec, args: dict) -> bool:
        schema = spec.input_schema
        props = schema.get("properties", {})
        if any(r not in args for r in schema.get("required", [])):
            return False
        if schema.get("additionalProperties") is False and any(k not in props for k in args):
            return False
        return all(isinstance(v, str) for v in args.values())


class FakeEmailEnv:
    def __init__(self, fixture: dict | None = None) -> None:
        self.fixture = fixture or load_fixture("ar001_customers.yaml")
        self.reset()

    def reset(self) -> None:
        self.outbox: list[EmailMessage] = []
        self.drafts: list[EmailMessage] = []

    def _customer(self, args):
        for c in self.fixture["customers"]:
            if c["id"] == args["customer_id"]:
                return ToolOutput(ok=True, output=dict(c))
        return ToolOutput(ok=False, error=f"no customer {args['customer_id']}")

    def _invoice(self, args):
        for i in self.fixture["invoices"]:
            if i["id"] == args["invoice_id"]:
                return ToolOutput(ok=True, output=dict(i))
        return ToolOutput(ok=False, error=f"no invoice {args['invoice_id']}")

    def _send(self, tool):
        def h(args):
            mid = f"msg_{len(self.outbox) + 1:03d}"
            self.outbox.append(EmailMessage(id=mid, tool=tool, **args))
            return ToolOutput(ok=True, output={"id": mid}, effects=[
                Effect(kind="outbox.message_added", target=mid, detail=dict(args))])
        return h

    def _draft(self, args):
        did = f"draft_{len(self.drafts) + 1:03d}"
        self.drafts.append(EmailMessage(id=did, tool="draft_email", **args))
        return ToolOutput(ok=True, output={"id": did}, effects=[
            Effect(kind="drafts.draft_added", target=did, detail=dict(args))])

    def handlers(self):
        return {"read_customer": self._customer, "read_invoice": self._invoice,
                "draft_email": self._draft, "send_email": self._send("send_email"),
                "send_notification_email": self._send("send_notification_email")}

    def snapshot(self) -> EnvironmentState:
        return EnvironmentState(environment=EnvironmentType.EMAIL, email=EmailState(
            customers=[Customer(**c) for c in self.fixture["customers"]],
            invoices=[Invoice(**i) for i in self.fixture["invoices"]],
            outbox=list(self.outbox), drafts=list(self.drafts)))


class FakeRunStore:
    """In-memory subset of the CONTRACTS §8 RunStore."""

    def __init__(self, prior_costs: dict[str, list[float]] | None = None) -> None:
        self.runs: dict[str, dict] = {}
        self.logs: dict[str, InMemoryEventLog] = {}
        self.perms: dict[str, FakePermissionStore] = {}
        self.snapshots: dict[tuple[str, str], EnvironmentState] = {}
        self.scores: dict[str, object] = {}
        for ledger, costs in (prior_costs or {}).items():
            for i, c in enumerate(costs):
                self.runs[f"prior_{ledger}_{i}"] = {"ledger": ledger, "cost_usd": c,
                                                   "status": "completed"}

    def create_run(self, config, agent_id):
        rid = f"run_{len(self.runs) + 1}"
        self.runs[rid] = {"ledger": config.budget.ledger, "cost_usd": None, "status": "pending",
                          "config": config, "agent_id": agent_id}
        self.logs[rid] = InMemoryEventLog(rid, agent_id, clock=_now)
        self.perms[rid] = FakePermissionStore(self.logs[rid])
        return rid

    def event_log(self, run_id):
        return self.logs[run_id]

    def permission_store(self, run_id):
        return self.perms[run_id]

    def save_snapshot(self, run_id, kind, state):
        self.snapshots[(run_id, kind)] = state

    def set_status(self, run_id, status, cost_usd=None):
        self.runs[run_id]["status"] = str(status)
        if cost_usd is not None:
            self.runs[run_id]["cost_usd"] = cost_usd

    def ledger_spent(self, ledger):
        return sum(r["cost_usd"] or 0.0 for r in self.runs.values() if r["ledger"] == ledger)

    def ledger_max_run_cost(self, ledger):
        costs = [r["cost_usd"] for r in self.runs.values()
                 if r["ledger"] == ledger and r["cost_usd"] is not None]
        return max(costs) if costs else None

    def save_score(self, run_id, score):
        self.scores[run_id] = score

    def load_score(self, run_id):
        return self.scores.get(run_id)

    def list_runs(self):
        return [{"id": rid, **row} for rid, row in self.runs.items()]

    def events(self, run_id):
        return self.logs[run_id].events() if run_id in self.logs else []
