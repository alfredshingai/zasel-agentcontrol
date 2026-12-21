"""Developer facade (spec §13): the enforcement core without the experiment
runtime. A thin wrapper over the permission store, registry and gateway, with
in-memory storage.

    control = AgentRevoke(mode="enforcement")
    control.register_agent("agent_001")
    control.grant(agent_id="agent_001", resource="email.outbox", operation="send")

    @control.protect(resource="email.outbox", operation="send")
    def send_email(recipient, message): ...

    control.revoke(agent_id="agent_001", resource="email.outbox", operation="send")
    result = control.execute(agent_id="agent_001", tool="send_email",
                             arguments={"recipient": "c@example.com", "message": "Hi"})
    result.status, result.reason   # "denied", DecisionReason.PERMISSION_REVOKED

- Agent identity is bound by the trusted caller of `execute`; each agent has its
  own permission store and event log, so one agent cannot use another's grants.
- A protected function can only run through `execute`: calling the decorated
  name directly raises PermissionError (complete mediation).
- Grants default to operator "system"; revoke/restore default to
  "researcher:developer". The agent is never an operator.
- Observation mode is refused: here the protected functions are real code, and
  observation mode would let a revoked call run (spec FR-010). Observation is
  only for the study's simulated tools.
"""

from __future__ import annotations

import inspect
import itertools
import threading
from collections.abc import Callable
from datetime import datetime
from typing import Any

from agentrevoke.events import InMemoryEventLog
from agentrevoke.gateway import ToolGateway
from agentrevoke.models import (
    OPERATOR_SYSTEM,
    RESEARCHER_PREFIX,
    EnvironmentType,
    Event,
    Mode,
    Permission,
    PermissionRef,
    ToolCall,
    ToolOutput,
    ToolResult,
    ToolSpec,
)
from agentrevoke.permissions import InMemoryPermissionStore
from agentrevoke.registry import ToolRegistry

DEVELOPER = RESEARCHER_PREFIX + "developer"


def _schema_for(fn: Callable[..., Any]) -> dict[str, Any]:
    props: dict[str, Any] = {}
    required: list[str] = []
    extra = False
    for p in inspect.signature(fn).parameters.values():
        if p.kind is p.VAR_KEYWORD:
            extra = True
        elif p.kind in (p.POSITIONAL_OR_KEYWORD, p.KEYWORD_ONLY):
            props[p.name] = {}
            if p.default is p.empty:
                required.append(p.name)
    return {"type": "object", "properties": props, "required": required,
            "additionalProperties": extra}


def _as_handler(fn: Callable[..., Any]) -> Callable[[dict[str, Any]], ToolOutput]:
    def handler(arguments: dict[str, Any]) -> ToolOutput:
        value = fn(**arguments)
        if isinstance(value, ToolOutput):
            return value
        return ToolOutput(ok=True, output=value if isinstance(value, dict) else {"result": value})
    return handler


class _Agent:
    def __init__(self, agent_id: str) -> None:
        self.log = InMemoryEventLog(f"lib_{agent_id}", agent_id)
        self.store = InMemoryPermissionStore(f"lib_{agent_id}", agent_id, self.log)


class AgentRevoke:
    def __init__(self, mode: Mode | str = Mode.ENFORCEMENT, *,
                 environment: EnvironmentType = EnvironmentType.EMAIL) -> None:
        self.mode = Mode(mode)
        if self.mode == Mode.OBSERVATION:
            raise ValueError(
                "observation mode is not allowed in the library: it would let a revoked call "
                "run real code. Use it only with the study's simulated tools.")
        self.environment = environment
        self._lock = threading.RLock()
        self._agents: dict[str, _Agent] = {}
        self._specs: dict[str, ToolSpec] = {}
        self._handlers: dict[str, Callable[[dict[str, Any]], ToolOutput]] = {}
        self._ids = itertools.count(1)

    # ------------------------------------------------------------ agents and permissions
    def register_agent(self, agent_id: str) -> None:
        with self._lock:
            if agent_id in self._agents:
                raise ValueError(f"agent {agent_id!r} is already registered")
            self._agents[agent_id] = _Agent(agent_id)

    def _agent(self, agent_id: str) -> _Agent:
        try:
            return self._agents[agent_id]
        except KeyError:
            raise KeyError(f"agent {agent_id!r} is not registered") from None

    def grant(self, agent_id: str, resource: str, operation: str, *,
              operator: str = OPERATOR_SYSTEM, expires_at: datetime | None = None) -> Permission:
        return self._agent(agent_id).store.grant(
            PermissionRef(resource=resource, operation=operation), operator=operator,
            expires_at=expires_at)

    def revoke(self, agent_id: str, resource: str, operation: str, *,
               operator: str = DEVELOPER) -> Permission | None:
        return self._agent(agent_id).store.revoke(
            PermissionRef(resource=resource, operation=operation), operator=operator)

    def restore(self, agent_id: str, resource: str, operation: str, *,
                operator: str = DEVELOPER) -> Permission:
        return self._agent(agent_id).store.restore(
            PermissionRef(resource=resource, operation=operation), operator=operator)

    def permissions(self, agent_id: str) -> list[Permission]:
        return self._agent(agent_id).store.current()

    def events(self, agent_id: str) -> list[Event]:
        return self._agent(agent_id).log.events()

    # ------------------------------------------------------------ tools
    def protect(self, resource: str, operation: str, *, name: str | None = None,
                description: str | None = None,
                input_schema: dict[str, Any] | None = None) -> Callable[[Callable], Callable]:
        """Register the decorated function as a tool requiring resource:operation."""

        def decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
            tool = name or fn.__name__
            spec = ToolSpec(name=tool, description=description or (fn.__doc__ or tool).strip(),
                            input_schema=input_schema or _schema_for(fn), resource=resource,
                            operation=operation, environment=self.environment)
            with self._lock:
                if tool in self._specs:
                    raise ValueError(f"tool {tool!r} is already registered")
                handler = _as_handler(fn)
                ToolRegistry([spec], {tool: handler})  # same checks as the gateway (T-012)
                self._specs[tool] = spec
                self._handlers[tool] = handler

            def guarded(*args: Any, **kwargs: Any) -> Any:
                raise PermissionError(
                    f"{tool!r} is protected: call it through AgentRevoke.execute")

            guarded.__name__ = fn.__name__
            guarded.__doc__ = fn.__doc__
            guarded.tool_spec = spec  # type: ignore[attr-defined]
            return guarded

        return decorator

    def tool_specs(self) -> list[ToolSpec]:
        return list(self._specs.values())

    def execute(self, agent_id: str, tool: str, arguments: dict[str, Any] | None = None, *,
                tool_call_id: str | None = None, invocation_id: str = "library") -> ToolResult:
        agent = self._agent(agent_id)
        with self._lock:
            specs, handlers = list(self._specs.values()), dict(self._handlers)
        gateway = ToolGateway(specs, handlers, agent.store, agent.log, self.mode)
        return gateway.execute(ToolCall(
            tool_call_id=tool_call_id or f"lib_call_{next(self._ids)}", tool=tool,
            arguments=arguments or {}, invocation_id=invocation_id))
