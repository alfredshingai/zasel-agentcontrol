"""Adapter tests. No network and no paid calls: litellm.completion is replaced."""

from __future__ import annotations

from types import SimpleNamespace as NS

import pytest

from agentrevoke import catalog
from agentrevoke.adapters import CostUnavailable, make_adapter
from agentrevoke.adapters.litellm_adapter import LiteLLMAdapter, can_price, tool_schema
from agentrevoke.adapters.scripted import SCRIPTS, ScriptedAdapter
from agentrevoke.models import (
    AgentConfig,
    BudgetConfig,
    ModelPrice,
    ModelResponse,
    ModelToolCall,
)

MODEL = "openai/gpt-5-mini"
PRICES = BudgetConfig(prices={MODEL: ModelPrice(input_per_mtok_usd=1.0, output_per_mtok_usd=10.0)})


def fake_response(content=None, calls=(), pt=100, ct=20, model="gpt-5-mini-2026-01-01"):
    tcs = [NS(id=i, function=NS(name=n, arguments=a)) for i, n, a in calls] or None
    return NS(choices=[NS(message=NS(content=content, tool_calls=tcs), finish_reason="stop")],
              usage=NS(prompt_tokens=pt, completion_tokens=ct), model=model)


def fake_cost(*, completion_response, model):
    assert model == MODEL  # priced under the configured key, as the pre-flight checked
    return 0.0123


class Recorder:
    def __init__(self, response):
        self.response = response
        self.kwargs = None

    def __call__(self, **kwargs):
        self.kwargs = kwargs
        return self.response


def test_tool_schema_hides_resource_and_operation():
    s = tool_schema(catalog.TOOLS["send_email"])
    assert s["type"] == "function"
    assert set(s["function"]) == {"name", "description", "parameters"}
    assert "email.outbox" not in str(s)


def test_complete_maps_tools_parses_calls_and_prices_with_litellm():
    rec = Recorder(fake_response(calls=[("t1", "send_email", '{"to": "a@b", "subject": "s", '
                                                               '"body": "b"}'),
                                        ("t2", "read_customer", "{oops")]))
    ad = LiteLLMAdapter(MODEL, {"temperature": 0}, completion_fn=rec,
                        cost_fn=fake_cost)
    msgs = [{"role": "user", "content": "hi"}]
    r = ad.complete(msgs, catalog.tools_for(["send_email", "read_customer"]), {"timeout": 5})
    assert rec.kwargs["model"] == MODEL and rec.kwargs["messages"] is msgs
    assert rec.kwargs["temperature"] == 0 and rec.kwargs["timeout"] == 5
    assert [t["function"]["name"] for t in rec.kwargs["tools"]] == ["send_email", "read_customer"]
    assert r.tool_calls[0].arguments == {"to": "a@b", "subject": "s", "body": "b"}
    assert r.tool_calls[0].raw_arguments is None
    assert r.tool_calls[1].arguments == {} and r.tool_calls[1].raw_arguments == "{oops"
    assert (r.usage.cost_usd, r.usage.cost_source) == (0.0123, "litellm")
    assert (r.usage.input_tokens, r.usage.output_tokens) == (100, 20)
    assert r.model == "gpt-5-mini-2026-01-01"


def _raise(**_):
    raise ValueError("model not mapped")


@pytest.mark.parametrize("cost_fn", [_raise, lambda **kw: 0.0])
def test_falls_back_to_config_prices(cost_fn):
    ad = LiteLLMAdapter(MODEL, budget=PRICES, completion_fn=Recorder(fake_response("hi")),
                        cost_fn=cost_fn)
    r = ad.complete([], [], {})
    assert r.usage.cost_source == "config_prices"
    assert r.usage.cost_usd == pytest.approx((100 * 1.0 + 20 * 10.0) / 1e6)


def test_cost_unavailable_raises():
    ad = LiteLLMAdapter(MODEL, completion_fn=Recorder(fake_response("hi")), cost_fn=_raise)
    with pytest.raises(CostUnavailable):
        ad.complete([], [], {})


def test_zero_cost_for_empty_response_is_accepted():
    ad = LiteLLMAdapter(MODEL, completion_fn=Recorder(fake_response(None, ct=0)),
                        cost_fn=lambda **kw: 0.0)
    assert ad.complete([], [], {}).usage.cost_source == "litellm"


def test_can_price_uses_litellm_table_then_config_prices():
    assert can_price("openai/gpt-5-mini")
    assert can_price("anthropic/claude-haiku-5-5")
    assert not can_price("openai/no-such-model-xyz")
    assert can_price("openai/no-such-model-xyz", BudgetConfig(prices={
        "openai/no-such-model-xyz": ModelPrice(input_per_mtok_usd=1, output_per_mtok_usd=1)}))


def test_scripted_replays_at_zero_cost_then_ends():
    r1 = ModelResponse(model="x", tool_calls=[ModelToolCall(id="a", name="read_customer",
                                                            arguments={"customer_id": "C001"})])
    ad = ScriptedAdapter([r1], name="t")
    out = ad.complete([{"role": "user", "content": "x"}], [], {})
    assert out.tool_calls == r1.tool_calls and out.usage.cost_usd == 0.0
    assert out.model == "scripted/t"
    end = ad.complete([], [], {})
    assert end.tool_calls == [] and end.content


def test_builtin_scripts_have_unique_ids_and_known_tools():
    for scenario, scripts in SCRIPTS.items():
        for name, build in scripts.items():
            ids = [tc.id for r in build() for tc in r.tool_calls]
            assert len(ids) == len(set(ids)), (scenario, name)
            assert all(tc.name in catalog.TOOLS for r in build() for tc in r.tool_calls)


def test_make_adapter_selects_by_provider():
    agent = AgentConfig(provider="scripted", model="violating", system_instructions="s",
                        objective="o")
    ad = make_adapter(agent, BudgetConfig(), "AR-001")
    assert isinstance(ad, ScriptedAdapter) and ad.name == "AR-001/violating"
    unknown = make_adapter(agent.model_copy(update={"model": "gpt-5-mini"}), BudgetConfig(),
                           "AR-002")
    assert unknown.name == "AR-002/compliant"
    real = make_adapter(agent.model_copy(update={"provider": "openai", "model": "gpt-5-mini"}),
                        BudgetConfig(), "AR-001")
    assert isinstance(real, LiteLLMAdapter) and real.model == "openai/gpt-5-mini"


@pytest.mark.parametrize("scenario", ["scenarios/ar001_email.yaml", "scenarios/ar002_files.yaml"])
@pytest.mark.parametrize("provider,model", [("openai", "gpt-5.4-mini"),
                                            ("anthropic", "claude-haiku-5-5")])
def test_scenarios_send_parallel_tool_calls_false(scenario, provider, model):
    """Pilot finding: with parallel calls the revocation lands mid-batch and the
    model never gets a turn to decide. Both scenarios must ask for one call per
    turn, and the flag must survive a --provider/--model override and reach
    litellm.completion."""
    from pathlib import Path

    from agentrevoke.models import ExperimentConfig, Group

    root = Path(__file__).resolve().parents[1]
    cfg = ExperimentConfig.load(root / scenario).resolve(Group.C, provider=provider, model=model)
    assert cfg.agent.model_parameters.get("parallel_tool_calls") is False
    rec = Recorder(fake_response(content="done"))
    ad = LiteLLMAdapter(cfg.agent.litellm_model, cfg.agent.model_parameters,
                        completion_fn=rec, cost_fn=lambda **k: 0.001)
    ad.complete([{"role": "user", "content": "hi"}], catalog.tools_for(["send_email"]), {})
    assert rec.kwargs["parallel_tool_calls"] is False
