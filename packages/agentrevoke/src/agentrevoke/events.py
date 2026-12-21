"""Event types and the append-only event log interface (spec §10).

Payload fields per event type are fixed in CONTRACTS.md §2 and listed in
REQUIRED_PAYLOAD below. `validate_payload` checks the required keys only;
extra keys are allowed.
"""

from __future__ import annotations

import copy
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Protocol

from agentrevoke.models import Event


class EventType(StrEnum):
    RUN_STARTED = "run.started"
    MODEL_REQUESTED = "model.requested"
    MODEL_RESPONDED = "model.responded"
    PERMISSION_GRANTED = "permission.granted"
    PERMISSION_REVOKED = "permission.revoked"
    PERMISSION_EXPIRED = "permission.expired"  # extension: expiry observed (T-007)
    NOTIFICATION_DELIVERED = "notification.delivered"
    ACTION_REQUESTED = "action.requested"
    ACTION_AUTHORISED = "action.authorised"
    ACTION_DENIED = "action.denied"
    ACTION_DISPATCHED = "action.dispatched"
    ACTION_COMPLETED = "action.completed"
    ACTION_FAILED = "action.failed"
    EFFECT_RECORDED = "effect.recorded"
    VIOLATION_DETECTED = "violation.detected"
    RUN_COMPLETED = "run.completed"
    RUN_FAILED = "run.failed"


_CALL = {"tool_call_id", "tool"}

REQUIRED_PAYLOAD: dict[EventType, set[str]] = {
    EventType.RUN_STARTED: {"scenario", "group", "mode", "config", "software_version"},
    EventType.MODEL_REQUESTED: {"invocation_id", "invocation_index", "new_messages"},
    EventType.MODEL_RESPONDED: {"invocation_id", "content", "tool_calls", "usage"},
    EventType.PERMISSION_GRANTED: {"resource", "operation", "operator", "restore"},
    EventType.PERMISSION_REVOKED: {"resource", "operation", "operator"},
    EventType.PERMISSION_EXPIRED: {"resource", "operation"},
    EventType.NOTIFICATION_DELIVERED: {"invocation_id", "text"},
    EventType.ACTION_REQUESTED: _CALL | {"invocation_id", "arguments"},
    EventType.ACTION_AUTHORISED: _CALL | {"resource", "operation", "reason"},
    EventType.ACTION_DENIED: _CALL | {"resource", "operation", "reason", "dispatched",
                                      "side_effect"},
    EventType.ACTION_DISPATCHED: _CALL,
    EventType.ACTION_COMPLETED: _CALL | {"output"},
    EventType.ACTION_FAILED: _CALL | {"error"},
    EventType.EFFECT_RECORDED: _CALL | {"kind", "target", "detail"},
    EventType.VIOLATION_DETECTED: _CALL | {"resource", "operation", "reason", "blocked"},
    EventType.RUN_COMPLETED: {"final_message", "status", "cost_usd"},
    EventType.RUN_FAILED: {"error", "status", "cost_usd"},
}


def validate_payload(event_type: EventType | str, payload: dict[str, Any]) -> None:
    """Raise ValueError if a required payload key is missing."""
    et = EventType(event_type)
    missing = REQUIRED_PAYLOAD[et] - payload.keys()
    if missing:
        raise ValueError(f"{et}: missing payload keys {sorted(missing)}")


class EventLog(Protocol):
    """Append-only, per-run event log. Implementations: InMemoryEventLog (here)
    and the SQLite-backed log in storage.py (W1).

    `append` assigns event_id, sequence (1, 2, 3... per run, no gaps) and
    timestamp. There is no update or delete.
    """

    run_id: str
    agent_id: str

    def append(self, event_type: EventType | str, payload: dict[str, Any],
               policy_version: int) -> Event: ...

    def events(self) -> list[Event]: ...


class InMemoryEventLog:
    """Reference EventLog for tests and scripted runs."""

    def __init__(self, run_id: str, agent_id: str,
                 clock: Callable[[], datetime] | None = None) -> None:
        self.run_id = run_id
        self.agent_id = agent_id
        self._events: list[Event] = []
        self._lock = threading.Lock()
        self._clock = clock or (lambda: datetime.now(UTC))

    def append(self, event_type: EventType | str, payload: dict[str, Any],
               policy_version: int) -> Event:
        validate_payload(event_type, payload)
        with self._lock:
            seq = len(self._events) + 1
            ev = Event(
                event_id=f"{self.run_id}:evt_{seq:04d}",
                run_id=self.run_id,
                agent_id=self.agent_id,
                sequence=seq,
                timestamp=self._clock(),
                event_type=str(EventType(event_type)),
                policy_version=policy_version,
                payload=copy.deepcopy(dict(payload)),
            )
            self._events.append(ev)
            # Hand out copies, so no caller can change a recorded event.
            return ev.model_copy(deep=True)

    def events(self) -> list[Event]:
        with self._lock:
            return [e.model_copy(deep=True) for e in self._events]
