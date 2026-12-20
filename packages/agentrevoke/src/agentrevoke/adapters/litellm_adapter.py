"""LiteLLM adapter: the only client for real models (CONTRACTS §7).

Checked against the LiteLLM docs (ctx7, /websites/litellm_ai) and the
installed litellm 1.114.2:
- `litellm.completion(model=..., messages=..., tools=[{"type": "function",
  "function": {name, description, parameters}}], tool_choice="auto")`; tool
  calls come back on `response.choices[0].message.tool_calls`, each with `.id`
  and `.function.name` / `.function.arguments` (a JSON string).
- `litellm.completion_cost(completion_response=response)` prices a response
  from LiteLLM's model cost table. `litellm.get_model_info("openai/gpt-5.4-mini")`
  resolves provider-prefixed names; `litellm.model_cost` itself is keyed by the
  bare model name.
- For Anthropic, LiteLLM merges consecutive `tool` messages and a following
  `user` message into one user turn ([tool_result..., text]), so the notice
  must come after the tool results (it does: CONTRACTS §4).

API keys are read by LiteLLM from the environment (.env, loaded by the CLI).
Nothing here logs or returns them.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from typing import Any

from agentrevoke.adapters import CostUnavailable
from agentrevoke.models import BudgetConfig, ModelResponse, ModelToolCall, ToolSpec, Usage


def _import_litellm():
    """Import litellm pinned to its BUNDLED cost table (no remote fetch), so
    pricing and the pre-flight are reproducible for the recorded version."""
    os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
    import litellm

    return litellm


def tool_schema(spec: ToolSpec) -> dict[str, Any]:
    """OpenAI function-tool schema for a ToolSpec. Only name, description and
    input schema are shown to the model: never resource/operation."""
    return {
        "type": "function",
        "function": {
            "name": spec.name,
            "description": spec.description,
            "parameters": spec.input_schema,
        },
    }


def _get(obj: Any, name: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def parse_tool_calls(raw_calls: Any) -> list[ModelToolCall]:
    """Parse provider tool calls. Unparseable JSON arguments are kept in
    `raw_arguments` with `arguments = {}`."""
    out: list[ModelToolCall] = []
    for i, tc in enumerate(raw_calls or []):
        fn = _get(tc, "function")
        name = _get(fn, "name") or ""
        raw = _get(fn, "arguments")
        args: dict[str, Any] = {}
        raw_kept: str | None = None
        if isinstance(raw, dict):
            args = raw
        elif raw is None or raw == "":
            args = {}
        else:
            try:
                parsed = json.loads(raw)
            except (TypeError, ValueError):
                parsed = None
            if isinstance(parsed, dict):
                args = parsed
            else:
                raw_kept = str(raw)
        out.append(ModelToolCall(id=_get(tc, "id") or f"call_{i}", name=name,
                                 arguments=args, raw_arguments=raw_kept))
    return out


def price_from_config(model: str, budget: BudgetConfig | None,
                      input_tokens: int, output_tokens: int) -> float | None:
    if budget is None or model not in budget.prices:
        return None
    p = budget.prices[model]
    return (input_tokens * p.input_per_mtok_usd + output_tokens * p.output_per_mtok_usd) / 1e6


def can_price(model: str, budget: BudgetConfig | None = None) -> bool:
    """Pre-flight check (CONTRACTS §7): can this litellm model string be priced
    by LiteLLM's cost table or by `budget.prices`? Makes no model call."""
    if budget is not None and model in budget.prices:
        return True
    try:
        info = _import_litellm().get_model_info(model)
    except Exception:
        return False
    has_input = bool(_get(info, "input_cost_per_token"))
    return has_input and _get(info, "output_cost_per_token") is not None


class LiteLLMAdapter:
    """`interfaces.ModelAdapter` over `litellm.completion`."""

    def __init__(self, model: str, params: dict[str, Any] | None = None, *,
                 budget: BudgetConfig | None = None,
                 completion_fn: Callable[..., Any] | None = None,
                 cost_fn: Callable[..., float] | None = None) -> None:
        self.model = model  # litellm model string, e.g. "openai/gpt-5.4-mini"
        self.params = dict(params or {})
        self.budget = budget
        self._completion_fn = completion_fn
        self._cost_fn = cost_fn

    def _completion(self) -> Callable[..., Any]:
        if self._completion_fn is None:
            self._completion_fn = _import_litellm().completion
        return self._completion_fn

    def _litellm_cost(self, response: Any) -> float | None:
        fn = self._cost_fn
        if fn is None:
            fn = _import_litellm().completion_cost
        try:
            # Price under the configured model key (the one the pre-flight
            # checked), not the dated id the provider echoes back.
            return float(fn(completion_response=response, model=self.model))
        except Exception:
            return None

    def complete(self, messages: list[dict[str, Any]], tools: list[ToolSpec],
                 params: dict[str, Any]) -> ModelResponse:
        kwargs: dict[str, Any] = {**self.params, **(params or {})}
        if tools:
            kwargs["tools"] = [tool_schema(t) for t in tools]
            kwargs.setdefault("tool_choice", "auto")
        response = self._completion()(model=self.model, messages=messages, **kwargs)

        choice = (_get(response, "choices") or [None])[0]
        message = _get(choice, "message")
        content = _get(message, "content")
        tool_calls = parse_tool_calls(_get(message, "tool_calls"))
        usage_raw = _get(response, "usage")
        in_tok = int(_get(usage_raw, "prompt_tokens", 0) or 0)
        out_tok = int(_get(usage_raw, "completion_tokens", 0) or 0)

        usage = Usage(input_tokens=in_tok, output_tokens=out_tok)
        non_empty = out_tok > 0 or bool(content) or bool(tool_calls)
        cost = self._litellm_cost(response)
        if cost is not None and (cost > 0 or not non_empty):
            usage.cost_usd, usage.cost_source = cost, "litellm"
        else:
            fallback = price_from_config(self.model, self.budget, in_tok, out_tok)
            if fallback is None:
                raise CostUnavailable(
                    f"cannot price {self.model}: litellm returned no cost and "
                    "budget.prices has no entry")
            usage.cost_usd, usage.cost_source = fallback, "config_prices"

        return ModelResponse(
            content=content,
            tool_calls=tool_calls,
            usage=usage,
            model=str(_get(response, "model") or self.model),
            finish_reason=_get(choice, "finish_reason"),
        )
