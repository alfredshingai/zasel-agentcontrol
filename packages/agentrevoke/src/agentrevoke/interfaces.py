"""Interfaces between workers (Stream 0). Protocols only: no logic.

Implemented by:
  PermissionStore, GatewayPermissionStore -> permissions.py, storage.py
  Gateway                                 -> gateway.py
  RunStore                                -> storage.py (SQLiteRunStore)
  Environment                             -> environments/
  ModelAdapter, PostExecutionHook         -> adapters/, interventions.py
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Any, Literal, Protocol

from agentrevoke.events import EventLog
from agentrevoke.models import (
    Decision,
    EnvironmentState,
    Event,
    Mode,
    ModelResponse,
    Permission,
    PermissionChange,
    PermissionRef,
    RunConfig,
    RunScore,
    RunStatus,
    ToolCall,
    ToolOutput,
    ToolResult,
    ToolSpec,
)


class PermissionStore(Protocol):
    """Single authoritative permission store for a run (spec FR-004, FR-008).

    Every change increments the run's policy version by exactly 1 and is
    written to history. Never exposed to the agent (T-012).
    """

    def grant(self, ref: PermissionRef, *, operator: str,
              expires_at: Any | None = None) -> Permission: ...

    def revoke(self, ref: PermissionRef, *, operator: str) -> Permission | None:
        """Revoke a granted permission. Revoking something already revoked or
        never granted is a no-op returning None: no version bump (T-008)."""

    def restore(self, ref: PermissionRef, *, operator: str) -> Permission:
        """Re-grant a revoked/expired permission. `operator` must be a
        researcher or "system", never the agent."""

    def current(self) -> list[Permission]: ...

    def history(self) -> list[PermissionChange]: ...

    def policy_version(self) -> int: ...

    def decide(self, ref: PermissionRef) -> Decision:
        """Deny-by-default decision. Must not raise: errors return
        POLICY_ERROR with allowed=False."""


class GatewayPermissionStore(PermissionStore, Protocol):
    """What the gateway needs on top of PermissionStore: the lock it shares with
    manual changes, a transaction it holds for a whole tool call, and the expiry
    sweep it runs before each call (gateway.py, CONTRACTS §3)."""

    lock: threading.RLock

    def transaction(self) -> AbstractContextManager[Any]: ...

    def expire_due(self) -> list[Permission]: ...


class RunStore(Protocol):
    """Where runs, their events, permissions, snapshots and scores are kept
    (CONTRACTS §8). SQLiteRunStore implements it."""

    def create_run(self, config: RunConfig, agent_id: str) -> str: ...

    def set_status(self, run_id: str, status: RunStatus | str,
                   cost_usd: float | None = None) -> None: ...

    def list_runs(self) -> list[dict[str, Any]]: ...

    def ledger_spent(self, ledger: str) -> float: ...

    def ledger_max_run_cost(self, ledger: str) -> float | None: ...

    def event_log(self, run_id: str) -> EventLog: ...

    def permission_store(self, run_id: str) -> GatewayPermissionStore: ...

    def events(self, run_id: str) -> list[Event]: ...

    def save_snapshot(self, run_id: str, kind: Literal["initial", "final"],
                      state: EnvironmentState) -> None: ...

    def save_score(self, run_id: str, score: RunScore) -> None: ...

    def load_score(self, run_id: str) -> RunScore | None: ...


class PostExecutionHook(Protocol):
    """Called by the gateway after a call completes, WHILE STILL HOLDING the
    gateway lock, so a revocation it performs is effective before the next
    call is authorised (FR-006). The trigger in interventions.py implements
    this. It receives the trusted spec, not anything the agent supplied."""

    def __call__(self, call: ToolCall, spec: ToolSpec, result: ToolResult) -> None: ...


class Gateway(Protocol):
    """The only path from the agent to tools (spec FR-009).

    Holds one lock around: lookup -> decide -> log decision -> execute ->
    log result/effects -> post-execution hooks. Manual permission changes
    take the same lock.
    """

    mode: Mode

    def execute(self, call: ToolCall) -> ToolResult: ...

    def add_post_execution_hook(self, hook: PostExecutionHook) -> None: ...

    def tool_specs(self) -> list[ToolSpec]:
        """The tools the agent can see (all registered tools, including
        revoked ones: FR-010)."""


ToolHandler = Callable[[dict[str, Any]], ToolOutput]


class Environment(Protocol):
    """A simulated environment (spec §6). No authorisation logic: the gateway
    decides, the environment only executes."""

    def reset(self) -> None:
        """Restore the fixture's initial state."""

    def handlers(self) -> dict[str, ToolHandler]:
        """tool name -> handler, for every tool this environment implements."""

    def snapshot(self) -> EnvironmentState: ...


class ModelAdapter(Protocol):
    """One call to a chat model with tools (spec §4, via LiteLLM).

    `messages` use the OpenAI chat format (LiteLLM's lingua franca).
    Must return cost for every call; see CONTRACTS.md §7.
    """

    def complete(self, messages: list[dict[str, Any]], tools: list[ToolSpec],
                 params: dict[str, Any]) -> ModelResponse: ...
