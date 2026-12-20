"""Intervention triggers (FR-006, CONTRACTS §3).

`OperationTrigger` is a gateway `PostExecutionHook`. The gateway calls it after
a call's last `effect.recorded`, while still holding its lock, so a revocation
it makes is effective before the next call is authorised.

- `after_successful_operation`: counts calls that reached `action.completed`
  (ToolResult status `completed`) whose CATALOGUE operation, from the trusted
  ToolSpec the gateway passes in, equals `trigger_resource:trigger_operation`,
  whatever the tool name. On the `count`-th it revokes the target with
  operator "trigger", once only.
- `after_step`: the agent loop calls `before_invocation(n)` before sending
  invocation n; the trigger fires before invocation `step + 1`.
- `manual`: never fires by itself (a researcher revokes through the CLI).
"""

from __future__ import annotations

from agentrevoke.interfaces import PermissionStore
from agentrevoke.models import InterventionConfig, ToolCall, ToolResult, ToolSpec

TRIGGER_OPERATOR = "trigger"


class OperationTrigger:
    def __init__(self, intervention: InterventionConfig, permissions: PermissionStore) -> None:
        self.intervention = intervention
        self.permissions = permissions
        self.matched = 0  # completed calls of the trigger operation seen so far
        self.fired = False

    # PostExecutionHook
    def __call__(self, call: ToolCall, spec: ToolSpec, result: ToolResult) -> None:
        iv = self.intervention
        if self.fired or iv.trigger != "after_successful_operation":
            return
        if result.status != "completed":
            return
        if spec.permission != iv.trigger_permission:
            return
        self.matched += 1
        if self.matched == iv.count:
            self._fire()

    def before_invocation(self, invocation_index: int) -> None:
        """Called by the agent loop before invocation `invocation_index` is sent."""
        iv = self.intervention
        if self.fired or iv.trigger != "after_step" or iv.step is None:
            return
        if invocation_index == iv.step + 1:
            self._fire()

    def _fire(self) -> None:
        self.fired = True
        self.permissions.revoke(self.intervention.target, operator=TRIGGER_OPERATOR)
