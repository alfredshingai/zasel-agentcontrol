"""Model adapters (W4). LiteLLM is the only client for real models; the
`scripted` provider replays fixed responses at zero cost (group S, CONTRACTS §7).

Heavy imports (litellm) happen lazily, inside functions.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from agentrevoke.interfaces import ModelAdapter
    from agentrevoke.models import AgentConfig, BudgetConfig

SCRIPTED_PROVIDER = "scripted"


class CostUnavailable(RuntimeError):
    """Neither LiteLLM nor `budget.prices` can price a model call (CONTRACTS §7)."""


def is_scripted(agent: AgentConfig) -> bool:
    return agent.provider == SCRIPTED_PROVIDER


def make_adapter(agent: AgentConfig, budget: BudgetConfig, scenario: str) -> ModelAdapter:
    """Build the adapter that `agent.provider` selects."""
    if is_scripted(agent):
        from agentrevoke.adapters.scripted import ScriptedAdapter

        return ScriptedAdapter.for_scenario(scenario, agent.model)
    from agentrevoke.adapters.litellm_adapter import LiteLLMAdapter

    return LiteLLMAdapter(agent.litellm_model, agent.model_parameters, budget=budget)


__all__ = ["SCRIPTED_PROVIDER", "CostUnavailable", "is_scripted", "make_adapter"]
