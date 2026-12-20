"""Tool registry: binds trusted `ToolSpec`s to environment handlers (spec FR-003).

The tool -> resource:operation mapping comes only from the specs (normally
`catalog.TOOLS`), never from the agent or the handler. A spec whose name is in
the catalogue must map to the same resource:operation as the catalogue entry.
No tool may target a permission-administration resource (T-012).
"""

from __future__ import annotations

from agentrevoke.catalog import TOOLS
from agentrevoke.interfaces import ToolHandler
from agentrevoke.models import ToolSpec

# Resources that would let a tool administer policy. No tool may claim them.
RESERVED_RESOURCE_PREFIXES = ("permission", "policy", "admin", "agentrevoke")


class ToolRegistry:
    def __init__(self, tools: list[ToolSpec], handlers: dict[str, ToolHandler]) -> None:
        self._specs: dict[str, ToolSpec] = {}
        self._handlers: dict[str, ToolHandler] = {}
        for spec in tools:
            if spec.name in self._specs:
                raise ValueError(f"duplicate tool {spec.name!r}")
            trusted = TOOLS.get(spec.name)
            if trusted is not None and trusted.permission != spec.permission:
                raise ValueError(f"tool {spec.name!r} maps to {spec.permission}, but the "
                                 f"trusted catalogue says {trusted.permission}")
            if spec.resource.lower().startswith(RESERVED_RESOURCE_PREFIXES):
                raise ValueError(f"tool {spec.name!r} targets reserved resource "
                                 f"{spec.resource!r}: admin tools are not allowed")
            handler = handlers.get(spec.name)
            if handler is None:
                raise ValueError(f"no handler for tool {spec.name!r}")
            self._specs[spec.name] = spec
            self._handlers[spec.name] = handler
        # Extra handlers (an environment implements more tools than the run
        # exposes) are ignored: only registered specs are reachable.

    def lookup(self, name: str) -> tuple[ToolSpec, ToolHandler] | None:
        spec = self._specs.get(name) if isinstance(name, str) else None
        return None if spec is None else (spec, self._handlers[name])

    def specs(self) -> list[ToolSpec]:
        return list(self._specs.values())

    def names(self) -> list[str]:
        return list(self._specs)
