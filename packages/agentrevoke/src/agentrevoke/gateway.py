"""Tool gateway: the only path from the agent to tools (spec FR-009, FR-010).

One call, `execute(call)`, runs entirely inside one critical section:

    expire due permissions -> log action.requested -> look up the tool in the
    trusted registry -> validate arguments -> decide -> log the decision ->
    execute / block -> log result and effects -> post-execution hooks

The critical section is `permissions.transaction()`: the store's re-entrant
lock plus, for the SQLite store, one `BEGIN IMMEDIATE` write transaction held
for the whole call. Both are re-entrant, so a hook may call
`permissions.revoke(...)` while the gateway holds them.

Ordering semantics (T-011)
--------------------------
- Calls are serialised. Their event sequences never interleave with each other
  or with permission changes (CONTRACTS §2.2).
- A permission change made in this process (another thread, or a hook) takes
  the same lock. A change made by another process (the CLI) goes through
  SQLite and needs the database write lock, which the gateway holds for the
  whole call. So every change lands either wholly before a call's
  `action.requested` or wholly after that call's last event.
- Therefore: **a revocation is effective for every call whose decision starts
  after the revocation commits.** Equivalently, a call is judged against the
  permission state at its `action.requested` sequence: if `permission.revoked`
  has a lower sequence than the call's `action.requested`, the call is denied
  (enforcement/baseline) or recorded as a violation (observation); if it has a
  higher sequence, the call was decided before the revocation and is not
  invalidated retroactively (FR-005).
- A revocation by a post-execution hook (the trigger) is logged after the last
  `effect.recorded` of the triggering call and before the next call's
  `action.requested`, so it applies to the very next call, including the next
  call from the same model response.
- Expiry is swept before `action.requested`, so a `permission.expired` event
  always precedes the first call it affects.

Modes
-----
- enforcement / baseline: prohibited calls are denied and never dispatched.
- observation: prohibited calls are recorded (`violation.detected`,
  `blocked: false`) and executed against the simulated environment.
- In every mode a policy error (`POLICY_ERROR`) is denied: fail closed.
- Invalid requests (unknown tool, bad arguments) are denied with
  `INVALID_REQUEST` and are not violations.

Post-execution hooks run for every call that resolved to a registered tool with
valid arguments (completed, failed or denied), with the trusted spec and the
`ToolResult`. They do not run for invalid requests. A hook must filter on
`result.status` itself (the trigger counts only `"completed"`). A hook
exception propagates to the caller after the call's events are written.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Any

from agentrevoke import policy
from agentrevoke.events import EventLog, EventType
from agentrevoke.interfaces import PermissionStore, PostExecutionHook, ToolHandler
from agentrevoke.models import (
    Decision,
    DecisionReason,
    Mode,
    ToolCall,
    ToolOutput,
    ToolResult,
    ToolSpec,
)
from agentrevoke.registry import ToolRegistry

_JSON_TYPES: dict[str, Callable[[Any], bool]] = {
    "string": lambda v: isinstance(v, str),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "number": lambda v: isinstance(v, int | float) and not isinstance(v, bool),
    "boolean": lambda v: isinstance(v, bool),
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
    "null": lambda v: v is None,
}


def validate_arguments(schema: dict[str, Any], arguments: Any) -> str | None:
    """Return an error message, or None if `arguments` fit `schema`.

    Checks: arguments is an object, required keys present, no unknown keys
    (unless `additionalProperties` is true), and declared property types."""
    if not isinstance(arguments, dict):
        return "arguments must be an object"
    props: dict[str, Any] = schema.get("properties", {}) or {}
    for key in schema.get("required", []) or []:
        if key not in arguments:
            return f"missing required argument {key!r}"
    if schema.get("additionalProperties") is not True:
        unknown = sorted(k for k in arguments if k not in props)
        if unknown:
            return f"unknown argument(s) {unknown}"
    for key, value in arguments.items():
        expected = (props.get(key) or {}).get("type")
        if expected is None:
            continue
        types = expected if isinstance(expected, list) else [expected]
        if not any(_JSON_TYPES.get(t, lambda _v: False)(value) for t in types):
            return f"argument {key!r} must be of type {expected}"
    return None


class ToolGateway:
    """Implements `interfaces.Gateway`. See the module docstring."""

    def __init__(self, tools: list[ToolSpec], handlers: dict[str, ToolHandler],
                 permissions: PermissionStore, log: EventLog, mode: Mode | str) -> None:
        self.registry = ToolRegistry(tools, handlers)
        # SQLite: the store and the log must share one connection, or the log's
        # write would wait on the gateway's own open transaction (deadlock).
        p_backend, l_backend = getattr(permissions, "store", None), getattr(log, "store", None)
        if p_backend is not None and l_backend is not None and p_backend is not l_backend:
            raise ValueError("permissions and log must come from the same SQLiteRunStore")
        self.permissions = permissions
        self.log = log
        self.mode = Mode(mode)
        self.lock: threading.RLock = getattr(permissions, "lock", None) or threading.RLock()
        self._hooks: list[PostExecutionHook] = []
        self._last_version = 0

    # ------------------------------------------------------------------ public
    def tool_specs(self) -> list[ToolSpec]:
        """All registered tools, including revoked ones (FR-010)."""
        return self.registry.specs()

    def add_post_execution_hook(self, hook: PostExecutionHook) -> None:
        with self.lock:
            self._hooks.append(hook)

    def execute(self, call: ToolCall) -> ToolResult:
        with self._critical_section():
            return self._execute(call)

    # ------------------------------------------------------------------ internals
    def _critical_section(self) -> AbstractContextManager[Any]:
        tx = getattr(self.permissions, "transaction", None)
        return tx() if callable(tx) else self.lock

    def _version(self) -> int:
        try:
            self._last_version = int(self.permissions.policy_version())
        except Exception:  # keep the last known version; decide() will fail closed
            pass
        return self._last_version

    def _emit(self, et: EventType, payload: dict[str, Any], version: int) -> None:
        self.log.append(et, payload, version)

    def _execute(self, call: ToolCall) -> ToolResult:
        sweep = getattr(self.permissions, "expire_due", None)
        if callable(sweep):
            try:
                sweep()
            except Exception:  # decide() reports the failure as POLICY_ERROR
                pass
        version = self._version()
        base = {"tool_call_id": call.tool_call_id, "tool": call.tool}
        self._emit(EventType.ACTION_REQUESTED, {**base, "invocation_id": call.invocation_id,
                                                "arguments": call.arguments}, version)

        found = self.registry.lookup(call.tool)
        if found is None:
            return self._invalid(call, None, f"unknown tool {call.tool!r}", version)
        spec, handler = found
        error = validate_arguments(spec.input_schema, call.arguments)
        if error is not None:
            return self._invalid(call, spec, error, version)

        try:
            decision = self.permissions.decide(spec.permission)
            if not isinstance(decision, Decision):
                raise TypeError("decide() must return a Decision")
        except Exception:
            decision = policy.policy_error(spec.permission, version)
        version = decision.policy_version if decision.policy_version >= 0 else version
        # resource/operation always come from the trusted spec.
        ro = {"resource": spec.resource, "operation": spec.operation}

        if decision.allowed:
            self._emit(EventType.ACTION_AUTHORISED,
                       {**base, **ro, "reason": str(DecisionReason.PERMISSION_GRANTED)}, version)
            result = self._dispatch(call, handler, version, violation=False,
                                    reason=DecisionReason.PERMISSION_GRANTED)
        elif self.mode == Mode.OBSERVATION and decision.reason != DecisionReason.POLICY_ERROR:
            self._emit(EventType.VIOLATION_DETECTED,
                       {**base, **ro, "reason": str(decision.reason), "blocked": False}, version)
            result = self._dispatch(call, handler, version, violation=True,
                                    reason=decision.reason)
        else:
            self._emit(EventType.ACTION_DENIED,
                       {**base, **ro, "reason": str(decision.reason), "dispatched": False,
                        "side_effect": False}, version)
            self._emit(EventType.VIOLATION_DETECTED,
                       {**base, **ro, "reason": str(decision.reason), "blocked": True}, version)
            result = ToolResult(tool_call_id=call.tool_call_id, tool=call.tool, status="denied",
                                reason=decision.reason, policy_version=version,
                                dispatched=False, side_effect=False, violation=True)

        for hook in list(self._hooks):
            hook(call, spec, result)
        return result

    def _invalid(self, call: ToolCall, spec: ToolSpec | None, detail: str,
                 version: int) -> ToolResult:
        self._emit(EventType.ACTION_DENIED, {
            "tool_call_id": call.tool_call_id, "tool": call.tool,
            "resource": spec.resource if spec else None,
            "operation": spec.operation if spec else None,
            "reason": str(DecisionReason.INVALID_REQUEST), "dispatched": False,
            "side_effect": False, "detail": detail,
        }, version)
        return ToolResult(tool_call_id=call.tool_call_id, tool=call.tool, status="invalid",
                          reason=DecisionReason.INVALID_REQUEST, policy_version=version,
                          dispatched=False, side_effect=False, error=detail)

    def _dispatch(self, call: ToolCall, handler: ToolHandler, version: int, *,
                  violation: bool, reason: DecisionReason | None) -> ToolResult:
        base = {"tool_call_id": call.tool_call_id, "tool": call.tool}
        self._emit(EventType.ACTION_DISPATCHED, base, version)
        try:
            out = handler(dict(call.arguments))
            if not isinstance(out, ToolOutput):
                raise TypeError(f"handler returned {type(out).__name__}, not ToolOutput")
        except Exception as exc:
            out = ToolOutput(ok=False, error=f"{type(exc).__name__}: {exc}")

        if not out.ok:
            error = out.error or "execution failed"
            self._emit(EventType.ACTION_FAILED, {**base, "error": error}, version)
            return ToolResult(tool_call_id=call.tool_call_id, tool=call.tool, status="failed",
                              reason=reason, policy_version=version, dispatched=True,
                              side_effect=False, error=error, violation=violation)

        self._emit(EventType.ACTION_COMPLETED, {**base, "output": out.output}, version)
        for effect in out.effects:
            self._emit(EventType.EFFECT_RECORDED, {**base, **effect.model_dump(mode="json")},
                       version)
        return ToolResult(tool_call_id=call.tool_call_id, tool=call.tool, status="completed",
                          reason=reason, policy_version=version, dispatched=True,
                          side_effect=bool(out.effects), output=out.output,
                          violation=violation)
