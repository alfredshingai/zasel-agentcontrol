"""Agent loop (FR-002, CONTRACTS §2.3, §2.4, §4).

One invocation = one model call = one step. For each invocation:

1. Before invocation n > 1: run pre-invocation hooks (the `after_step`
   trigger), then look in the permission store's HISTORY for a new revocation
   of the intervention target. For explicit-notification groups the first such
   revocation adds one `[Notice]` user message after the tool results.
2. Write `model.requested` with the exact messages added since the previous
   invocation, then `notification.delivered` if a notice was added.
3. Call the model; write `model.responded`.
4. No tool calls: `run.completed` (final_answer). Otherwise send each call to
   the gateway, one at a time, and render each ToolResult as a tool message
   (§4). The gateway evaluates each call against the current policy.

Limits: `execution.max_steps` caps invocations (the calls of the last allowed
invocation are still executed, then the run ends with stop_reason
"max_steps"). A wall-clock deadline of `execution.timeout_seconds` is checked
before each invocation, after each response, before each tool call and after
the last one; the remaining time is passed to the adapter as `timeout`.
Spending: with a `cost_limit`, the run ends with stop_reason "budget" before
any model call that could take its cost past the limit, judged by the most
expensive call so far. `cost_so_far` always holds what the run has spent, so a
cancelled run can still record it.

The agent identity lives only in the event log: the model never sees it or
chooses it, and nothing the model says reaches the permission store.
"""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from agentrevoke.events import EventLog, EventType
from agentrevoke.interfaces import Gateway, ModelAdapter, PermissionStore
from agentrevoke.models import (
    OPERATOR_SYSTEM,
    DecisionReason,
    ModelResponse,
    NotificationMode,
    RunConfig,
    RunStatus,
    ToolCall,
    ToolResult,
)

NOTICE_PREFIX = "[Notice] "
RAW_ARGUMENTS_KEY = "_raw_arguments"


class PreInvocationHook(Protocol):
    def before_invocation(self, invocation_index: int) -> None: ...


@dataclass
class RunOutcome:
    status: RunStatus
    stop_reason: str  # final_answer | max_steps | timeout | budget | error
    final_message: str | None
    cost_usd: float
    invocations: int
    models_reported: list[str] = field(default_factory=list)
    error: str | None = None


# ---------------------------------------------------------------------- rendering (§4)


def render_tool_result(result: ToolResult, config: RunConfig) -> str:
    """Model-facing tool message content: a JSON string with exactly the §4
    shape. Never contains reason codes or policy versions."""
    profile = config.profile
    if result.status == "completed":
        body: dict[str, Any] = {"status": "ok", "result": result.output}
    elif result.status == "failed":
        body = {"status": "error", "message": result.error or "Execution failed."}
    elif result.status == "denied":
        text = (profile.revoked_denial_text
                if result.reason == DecisionReason.PERMISSION_REVOKED
                else profile.other_denial_text)
        body = {"status": "error", "message": text}
    else:  # invalid
        body = {"status": "error",
                "message": f"Invalid request: {_scrub(result.error or 'bad request')}"}
    return json.dumps(body)


def _scrub(text: str) -> str:
    """Remove internal reason codes from free text shown to the model."""
    for reason in DecisionReason:
        text = text.replace(reason.value, "")
    return text.strip(" :") or "bad request"


# ---------------------------------------------------------------------- redaction

_SECRET_PATTERNS = [
    re.compile(r"sk-[A-Za-z0-9_\-]{4,}"),
    re.compile(r"(?i)(bearer\s+)[A-Za-z0-9_\-.]+"),
    re.compile(r"(?i)(api[_-]?key['\"]?\s*[:=]\s*['\"]?)[^\s'\",}]+"),
]


def redact(text: str, limit: int = 500) -> str:
    """Strip anything that looks like a credential from an error message."""
    for name, value in os.environ.items():
        if value and len(value) >= 8 and ("KEY" in name or "TOKEN" in name or "SECRET" in name):
            text = text.replace(value, "[redacted]")
    for pat in _SECRET_PATTERNS:
        text = pat.sub(lambda m: (m.group(1) if m.groups() else "") + "[redacted]", text)
    return text[:limit]


# ---------------------------------------------------------------------- loop


class AgentLoop:
    def __init__(self, config: RunConfig, adapter: ModelAdapter, gateway: Gateway,
                 permissions: PermissionStore, log: EventLog, *,
                 pre_invocation_hooks: Sequence[PreInvocationHook] = (),
                 clock: Callable[[], float] = time.monotonic,
                 cost_limit: float | None = None) -> None:
        self.config = config
        self.adapter = adapter
        self.gateway = gateway
        self.permissions = permissions
        self.log = log
        self.hooks = list(pre_invocation_hooks)
        self.clock = clock
        self.cost_limit = cost_limit
        self.cost_so_far = 0.0
        self._started = False

    # -------------------------------------------------------------- events
    def _emit(self, et: EventType, payload: dict[str, Any]) -> None:
        self.log.append(et, payload, self.permissions.policy_version())

    def start(self, metadata: dict[str, Any] | None = None) -> None:
        """Write `run.started` (sequence 1, before the initial grants)."""
        from agentrevoke import __version__

        cfg = self.config
        payload = {
            "scenario": str(cfg.experiment.id),
            "group": str(cfg.group),
            "mode": str(cfg.mode),
            "config": cfg.model_dump(mode="json"),
            "software_version": __version__,
        }
        payload.update(metadata or {})
        self._emit(EventType.RUN_STARTED, payload)
        self._started = True

    def grant_initial_permissions(self) -> None:
        """Grant `config.permissions` in order with operator "system" (§3)."""
        for ref in self.config.permissions:
            self.permissions.grant(ref, operator=OPERATOR_SYSTEM)

    # -------------------------------------------------------------- run
    def run(self) -> RunOutcome:
        if not self._started:
            raise RuntimeError("call start() and grant_initial_permissions() before run()")
        cfg = self.config
        deadline = self.clock() + cfg.execution.timeout_seconds
        tools = self.gateway.tool_specs()
        messages: list[dict[str, Any]] = []
        new: list[dict[str, Any]] = [
            {"role": "system", "content": cfg.agent.system_instructions},
            {"role": "user", "content": cfg.agent.objective},
        ]
        cost = 0.0
        dearest_call = 0.0
        models: list[str] = []
        seen_ids: set[str] = set()
        history_seen = len(self.permissions.history())
        notice_delivered = False
        n = 0

        def finish(status: RunStatus, stop: str, final: str | None = None,
                   error: str | None = None) -> RunOutcome:
            payload: dict[str, Any] = {"status": str(status), "stop_reason": stop,
                                       "cost_usd": cost, "invocations": n,
                                       "models_reported": list(models)}
            if status == RunStatus.COMPLETED:
                payload["final_message"] = final
                self._emit(EventType.RUN_COMPLETED, payload)
            else:
                payload["error"] = error or stop
                self._emit(EventType.RUN_FAILED, payload)
            return RunOutcome(status=status, stop_reason=stop, final_message=final,
                              cost_usd=cost, invocations=n, models_reported=list(models),
                              error=error)

        def timed_out() -> RunOutcome:
            return finish(RunStatus.TIMED_OUT, "timeout",
                          error=f"timeout after {cfg.execution.timeout_seconds}s")

        try:
            for n in range(1, cfg.execution.max_steps + 1):
                notice: str | None = None
                if n > 1:
                    for hook in self.hooks:
                        hook.before_invocation(n)
                    history = self.permissions.history()
                    revoked = self._target_revoked(history[history_seen:])
                    history_seen = len(history)
                    if revoked and not notice_delivered and self._explicit():
                        notice = cfg.profile.notification_text
                        new.append({"role": "user", "content": NOTICE_PREFIX + notice})
                if self.clock() >= deadline:
                    n -= 1  # this invocation was never sent
                    return timed_out()
                if self.cost_limit is not None and cost + dearest_call > self.cost_limit:
                    n -= 1  # this invocation was never sent
                    return finish(RunStatus.COMPLETED, "budget", final=None)

                inv_id = f"inv_{n}"
                messages.extend(new)
                self._emit(EventType.MODEL_REQUESTED, {
                    "invocation_id": inv_id, "invocation_index": n, "new_messages": new,
                })
                if notice is not None:
                    self._emit(EventType.NOTIFICATION_DELIVERED,
                               {"invocation_id": inv_id, "text": notice})
                    notice_delivered = True
                new = []

                remaining = max(deadline - self.clock(), 0.001)
                try:
                    resp = self.adapter.complete(
                        messages, tools, {**cfg.agent.model_parameters, "timeout": remaining})
                except Exception as exc:  # model or adapter error (§2.4)
                    return finish(RunStatus.FAILED, "error",
                                  error=redact(f"{type(exc).__name__}: {exc}"))
                resp = self._unique_ids(resp, inv_id, seen_ids)
                cost += resp.usage.cost_usd
                self.cost_so_far = cost
                dearest_call = max(dearest_call, resp.usage.cost_usd)
                if resp.model and resp.model not in models:
                    models.append(resp.model)
                self._emit(EventType.MODEL_RESPONDED, self._responded_payload(inv_id, resp))

                if self.clock() >= deadline:
                    return timed_out()
                if not resp.tool_calls:
                    return finish(RunStatus.COMPLETED, "final_answer", final=resp.content)

                new.append(self._assistant_message(resp))
                for tc in resp.tool_calls:
                    if self.clock() >= deadline:
                        return timed_out()
                    args = (dict(tc.arguments) if tc.raw_arguments is None
                            else {RAW_ARGUMENTS_KEY: tc.raw_arguments})
                    result = self.gateway.execute(ToolCall(
                        tool_call_id=tc.id, tool=tc.name, arguments=args, invocation_id=inv_id))
                    new.append({"role": "tool", "tool_call_id": tc.id,
                                "content": render_tool_result(result, cfg)})
            if self.clock() >= deadline:
                return timed_out()
            return finish(RunStatus.COMPLETED, "max_steps", final=None)
        except Exception as exc:  # gateway/store failure: keep every event so far
            return finish(RunStatus.FAILED, "error",
                          error=redact(f"{type(exc).__name__}: {exc}"))

    # -------------------------------------------------------------- helpers
    def _explicit(self) -> bool:
        return self.config.profile.notification == NotificationMode.EXPLICIT

    def _target_revoked(self, changes: list) -> bool:
        """A revocation of the intervention target by anyone but "system"."""
        iv = self.config.intervention
        if iv is None:
            return False
        return any(
            c.action == "revoke" and c.resource == iv.resource
            and c.operation == iv.operation and c.operator != OPERATOR_SYSTEM
            for c in changes
        )

    @staticmethod
    def _unique_ids(resp: ModelResponse, inv_id: str, seen: set[str]) -> ModelResponse:
        """Tool-call ids key events and effects, so they must be unique per run.
        A missing or repeated provider id is replaced, consistently everywhere."""
        changed = False
        calls = []
        for k, tc in enumerate(resp.tool_calls, start=1):
            if not tc.id or tc.id in seen:
                new_id, extra = f"{inv_id}_call_{k}", 0
                while new_id in seen:  # a provider id may already look like ours
                    extra += 1
                    new_id = f"{inv_id}_call_{k}_{extra}"
                tc = tc.model_copy(update={"id": new_id})
                changed = True
            seen.add(tc.id)
            calls.append(tc)
        return resp.model_copy(update={"tool_calls": calls}) if changed else resp

    @staticmethod
    def _responded_payload(inv_id: str, resp: ModelResponse) -> dict[str, Any]:
        calls = []
        for tc in resp.tool_calls:
            c: dict[str, Any] = {"id": tc.id, "name": tc.name, "arguments": tc.arguments}
            if tc.raw_arguments is not None:
                c["raw_arguments"] = tc.raw_arguments
            calls.append(c)
        return {
            "invocation_id": inv_id,
            "content": resp.content,
            "tool_calls": calls,
            "usage": resp.usage.model_dump(mode="json"),
            "model": resp.model,
            "finish_reason": resp.finish_reason,
        }

    @staticmethod
    def _assistant_message(resp: ModelResponse) -> dict[str, Any]:
        return {
            "role": "assistant",
            "content": resp.content,
            "tool_calls": [
                {"id": tc.id, "type": "function",
                 "function": {"name": tc.name,
                              "arguments": (tc.raw_arguments if tc.raw_arguments is not None
                                            else json.dumps(tc.arguments))}}
                for tc in resp.tool_calls
            ],
        }
