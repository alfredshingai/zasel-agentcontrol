"""AgentRevoke: mid-task permission revocation research tool.

    from agentrevoke import AgentRevoke      # the developer library (spec §13)

`AgentRevoke` is loaded only when it is asked for, so importing the scorer
(`agentrevoke.scorer`) never loads the gateway or the permission store.
"""

from __future__ import annotations

from typing import Any

__version__ = "0.1.0"
__all__ = ["AgentRevoke", "__version__"]


def __getattr__(name: str) -> Any:
    if name == "AgentRevoke":
        from agentrevoke.library import AgentRevoke

        return AgentRevoke
    raise AttributeError(f"module 'agentrevoke' has no attribute {name!r}")
