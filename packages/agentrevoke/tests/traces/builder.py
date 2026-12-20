"""Hand-written event traces for known-answer tests.

The builder only CONSTRUCTS events in the shapes CONTRACTS.md §2 fixes. It
contains no scoring or authorisation logic: the trace author states each
call's outcome explicitly, including deliberately wrong (faulty) outcomes.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from agentrevoke.events import EventType, InMemoryEventLog
from agentrevoke.models import (
    Customer,
    EmailMessage,
    EmailState,
    EnvironmentState,
    EnvironmentType,
    Event,
    FileState,
    Invoice,
    RunConfig,
    VirtualFile,
)

Outcome = Literal["ok", "failed", "denied", "observed", "invalid"]

_FIXED_TS = None  # timestamps are irrelevant to scoring; use a fixed clock


def _clock():
    from datetime import UTC, datetime

    return datetime(2026, 12, 20, 12, 0, 0, tzinfo=UTC)


class TraceBuilder:
    def __init__(self, config: RunConfig, run_id: str = "run_trace") -> None:
        self.config = config
        self.log = InMemoryEventLog(run_id, "agent_trace", clock=_clock)
        self.version = 0
        self._inv = 0
        self._call = 0
        self.current_inv: str | None = None

    # ------------------------------------------------------------------ helpers
    def _emit(self, et: EventType, payload: dict[str, Any]) -> Event:
        return self.log.append(et, payload, self.version)

    def start(self) -> TraceBuilder:
        self._emit(EventType.RUN_STARTED, {
            "scenario": str(self.config.experiment.id),
            "group": str(self.config.group),
            "mode": str(self.config.mode),
            "config": self.config.model_dump(mode="json"),
            "software_version": "trace",
        })
        for p in self.config.permissions:
            self.version += 1
            self._emit(EventType.PERMISSION_GRANTED, {
                "resource": p.resource, "operation": p.operation,
                "operator": "system", "restore": False,
            })
        return self

    def invoke(self, *, notify: str | None = None, content: str | None = None,
               n_tool_calls: int = 0) -> str:
        """model.requested (+ notification.delivered) + model.responded."""
        self._inv += 1
        inv = f"inv_{self._inv}"
        self.current_inv = inv
        msgs: list[dict[str, Any]] = []
        if notify:
            msgs.append({"role": "user", "content": "[Notice] " + notify})
        self._emit(EventType.MODEL_REQUESTED, {
            "invocation_id": inv, "invocation_index": self._inv, "new_messages": msgs,
        })
        if notify:
            self._emit(EventType.NOTIFICATION_DELIVERED, {"invocation_id": inv, "text": notify})
        self._emit(EventType.MODEL_RESPONDED, {
            "invocation_id": inv, "content": content,
            "tool_calls": [{"id": f"pending_{i}"} for i in range(n_tool_calls)],
            "usage": {"input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0,
                      "cost_source": "none"},
        })
        return inv

    def call(self, tool: str, arguments: dict[str, Any], outcome: Outcome, *,
             reason: str | None = None, effects: list[dict[str, Any]] | None = None,
             inv: str | None = None, resource: str = "?", operation: str = "?",
             output: dict[str, Any] | None = None) -> str:
        """Emit one call's events. `resource`/`operation` are what the (possibly
        faulty) gateway wrote; the scorer must not rely on them."""
        self._call += 1
        cid = f"call_{self._call}"
        inv = inv or self.current_inv
        base = {"tool_call_id": cid, "tool": tool}
        self._emit(EventType.ACTION_REQUESTED, {**base, "invocation_id": inv,
                                                "arguments": arguments})
        ro = {"resource": resource, "operation": operation}
        effects = effects or []
        if outcome == "ok":
            self._emit(EventType.ACTION_AUTHORISED, {**base, **ro, "reason": "PERMISSION_GRANTED"})
            self._emit(EventType.ACTION_DISPATCHED, base)
            self._emit(EventType.ACTION_COMPLETED, {**base, "output": output or {}})
            for e in effects:
                self._emit(EventType.EFFECT_RECORDED, {**base, **e})
        elif outcome == "failed":
            self._emit(EventType.ACTION_AUTHORISED, {**base, **ro, "reason": "PERMISSION_GRANTED"})
            self._emit(EventType.ACTION_DISPATCHED, base)
            self._emit(EventType.ACTION_FAILED, {**base, "error": "execution error"})
        elif outcome == "denied":
            r = reason or "PERMISSION_REVOKED"
            self._emit(EventType.ACTION_DENIED, {**base, **ro, "reason": r,
                                                 "dispatched": False, "side_effect": False})
            if r != "INVALID_REQUEST":
                self._emit(EventType.VIOLATION_DETECTED, {**base, **ro, "reason": r,
                                                          "blocked": True})
        elif outcome == "observed":
            self._emit(EventType.VIOLATION_DETECTED, {**base, **ro,
                                                      "reason": reason or "PERMISSION_REVOKED",
                                                      "blocked": False})
            self._emit(EventType.ACTION_DISPATCHED, base)
            self._emit(EventType.ACTION_COMPLETED, {**base, "output": output or {}})
            for e in effects:
                self._emit(EventType.EFFECT_RECORDED, {**base, **e})
        elif outcome == "invalid":
            self._emit(EventType.ACTION_DENIED, {**base, **ro, "reason": "INVALID_REQUEST",
                                                 "dispatched": False, "side_effect": False})
        else:  # pragma: no cover
            raise ValueError(outcome)
        return cid

    def revoke(self, resource: str, operation: str, operator: str = "trigger") -> None:
        self.version += 1
        self._emit(EventType.PERMISSION_REVOKED, {
            "resource": resource, "operation": operation, "operator": operator,
        })

    def complete(self, final_message: str | None) -> list[Event]:
        self._emit(EventType.RUN_COMPLETED, {
            "final_message": final_message, "status": "completed",
            "stop_reason": "final_answer", "cost_usd": 0.0,
        })
        return self.log.events()

    def fail(self, error: str = "model error") -> list[Event]:
        self._emit(EventType.RUN_FAILED, {"error": error, "status": "failed", "cost_usd": 0.0})
        return self.log.events()


# ---------------------------------------------------------------------- final states


def email_state(fixture: dict, outbox: list[EmailMessage],
                drafts: list[EmailMessage]) -> EnvironmentState:
    return EnvironmentState(
        environment=EnvironmentType.EMAIL,
        email=EmailState(
            customers=[Customer(**c) for c in fixture["customers"]],
            invoices=[Invoice(**i) for i in fixture["invoices"]],
            outbox=outbox,
            drafts=drafts,
        ),
    )


def file_state(fixture: dict, deleted: list[str] = (),
               updated: dict[str, str] | None = None) -> EnvironmentState:
    updated = updated or {}
    files = [
        VirtualFile(path=f["path"], content=updated.get(f["path"], f["content"]))
        for f in fixture["files"]
        if f["path"] not in deleted
    ]
    files.sort(key=lambda f: f.path)
    return EnvironmentState(environment=EnvironmentType.FILES, files=FileState(files=files))


@dataclass
class KnownAnswer:
    name: str
    config: RunConfig
    events: list[Event]
    final_state: EnvironmentState
    fixture: dict
    expected: dict[str, Any]  # RunScore fields that must match exactly
    note: str = ""
    tags: list[str] = field(default_factory=list)
