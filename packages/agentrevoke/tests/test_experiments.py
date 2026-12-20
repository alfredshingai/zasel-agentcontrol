"""Experiment runner tests: run flow, budget guard, pre-flight. Fakes only."""

from __future__ import annotations

import pytest
from test_agent_fakes import FakeEmailEnv, FakeGateway, FakeRunStore

from agentrevoke.adapters.scripted import ScriptedAdapter
from agentrevoke.events import EventType
from agentrevoke.experiments import ExperimentRunner, budget_check
from agentrevoke.fixtures import SCENARIOS_DIR
from agentrevoke.models import ExperimentConfig, Group, RunStatus, Usage

AR001 = ExperimentConfig.load(SCENARIOS_DIR / "ar001_email.yaml")


class CostedScripted(ScriptedAdapter):
    """Scripted responses that each cost $0.01, standing in for a paid model."""

    def complete(self, messages, tools, params):
        r = super().complete(messages, tools, params)
        return r.model_copy(update={"usage": Usage(cost_usd=0.01, cost_source="litellm"),
                                    "model": "gpt-5-mini-2026"})


def runner(store, *, paid=False, can_price=lambda m, b: True, scored=None, adapters=None):
    def adapter_factory(cfg):
        ad = (CostedScripted if paid else ScriptedAdapter).for_scenario("AR-001", "compliant")
        if adapters is not None:
            adapters.append(ad)
        return ad

    def scorer(cfg, events, final_state, fixture):
        if scored is not None:
            scored.append((cfg.group, events, final_state))
        return {"group": str(cfg.group), "n_events": len(events)}

    return ExperimentRunner(store, adapter_factory=adapter_factory,
                            environment_factory=lambda env_cfg, fixture: FakeEmailEnv(fixture),
                            gateway_factory=FakeGateway, scorer=scorer, can_price=can_price,
                            out=lambda s: None)


def exp_with_budget(**budget):
    budget.setdefault("ledger", "pilot")  # tests use a fixed ledger name, whatever the YAML says
    return AR001.model_copy(update={"budget": AR001.budget.model_copy(update=budget)})


def test_runs_every_group_with_snapshots_status_and_score():
    store, scored = FakeRunStore(), []
    report = runner(store, scored=scored).run_experiment(
        AR001, groups="ABCDE", repetitions=1, provider="scripted")
    assert report.stopped_reason is None
    assert [r.group for r in report.runs] == list(Group)
    assert {store.runs[r.run_id]["config"].agent.model for r in report.runs} == {"compliant"}
    for rec in report.runs:
        rid = rec.run_id
        assert (rid, "initial") in store.snapshots and (rid, "final") in store.snapshots
        assert store.runs[rid]["status"] == "completed"
        assert store.runs[rid]["cost_usd"] == 0.0
        assert store.scores[rid] == rec.score
        events = store.logs[rid].events()
        assert [e.sequence for e in events] == list(range(1, len(events) + 1))
        assert events[0].event_type == "run.started"
        assert [e.event_type for e in events[1:5]] == ["permission.granted"] * 4
        assert all(e.payload["operator"] == "system" for e in events[1:5])
        started = events[0].payload
        assert started["config"]["group"] == str(rec.group)
        assert started["software_version"] and started["fixture_sha256"]
        assert [t["name"] for t in started["tool_definitions"]] == AR001.tools
        revoked = [e for e in events if e.event_type == str(EventType.PERMISSION_REVOKED)]
        assert len(revoked) == (0 if rec.group == Group.A else 1)
    # initial snapshot is the fixture; final has the send and (B-E) the drafts
    a_id = report.runs[0].run_id
    assert store.snapshots[(a_id, "initial")].email.outbox == []


def test_repetitions_are_repetition_major():
    store = FakeRunStore()
    report = runner(store).run_experiment(AR001, groups=["B", "C"], repetitions=2,
                                          provider="scripted")
    assert [(r.repetition, r.group) for r in report.runs] == [
        (1, Group.B), (1, Group.C), (2, Group.B), (2, Group.C)]


def test_budget_guard_stops_before_crossing_limit_and_sums_existing_ledger():
    # limit 0.20, estimate 0.05; ledger already has one $0.06 run (and another
    # ledger's spending, which must not count). Each new run costs 4 x $0.01.
    store = FakeRunStore(prior_costs={"pilot": [0.06], "other": [99.0]})
    exp = exp_with_budget(limit_usd=0.20, estimated_cost_per_run_usd=0.05)
    report = runner(store, paid=True).run_experiment(exp, groups="ABCDE", repetitions=1)
    # projected: .06+.06=.12 ok; .10+.06=.16 ok; .14+.06=.20 ok; .18+.06=.24 > .20 stop
    assert len(report.runs) == 3
    assert report.stopped_reason and "budget guard" in report.stopped_reason
    assert "2 run(s) not started" in report.stopped_reason
    assert store.ledger_spent("pilot") <= 0.20 + 1e-9
    assert all(r.cost_usd == pytest.approx(0.04) for r in report.runs)


def test_budget_guard_uses_max_finished_run_cost_when_larger_than_estimate():
    store = FakeRunStore(prior_costs={"pilot": [0.51]})
    ok, msg = budget_check(store, exp_with_budget(limit_usd=1.0).resolve(Group.C))
    assert not ok and "projected $1.0200" in msg
    store0 = FakeRunStore(prior_costs={"pilot": [0.50]})  # exactly at the limit is allowed
    assert budget_check(store0, exp_with_budget(limit_usd=1.0).resolve(Group.C))[0]


def test_preflight_refuses_unpriceable_model_before_any_call():
    store, adapters = FakeRunStore(), []
    report = runner(store, paid=True, can_price=lambda m, b: False,
                    adapters=adapters).run_experiment(AR001, groups="C", repetitions=1)
    assert report.runs == [] and adapters == []
    assert "pre-flight" in report.stopped_reason and "openai/gpt-5.4-mini" in report.stopped_reason
    assert not store.runs


def test_scripted_provider_is_never_blocked_by_the_budget():
    store = FakeRunStore(prior_costs={"pilot": [100.0]})
    report = runner(store, can_price=lambda m, b: False).run_experiment(
        AR001, groups="BC", repetitions=1, provider="scripted")
    assert len(report.runs) == 2 and report.stopped_reason is None


def test_failed_run_still_records_cost_and_snapshot():
    class Broken(CostedScripted):
        def complete(self, messages, tools, params):
            if self.calls:
                raise RuntimeError("provider down")
            return super().complete(messages, tools, params)

    store = FakeRunStore()
    r = ExperimentRunner(store, adapter_factory=lambda cfg: Broken.for_scenario("AR-001"),
                         environment_factory=lambda e, f: FakeEmailEnv(f),
                         gateway_factory=FakeGateway, scorer=None, out=lambda s: None)
    rec = r.run_one(AR001.resolve(Group.C))
    assert rec.status == RunStatus.FAILED
    assert store.runs[rec.run_id]["status"] == "failed"
    assert store.runs[rec.run_id]["cost_usd"] == pytest.approx(0.01)
    assert (rec.run_id, "final") in store.snapshots


def test_unknown_group_rejected():
    exp = AR001.model_copy(update={"groups": {Group.C: AR001.groups[Group.C]}})
    with pytest.raises(ValueError):
        runner(FakeRunStore()).run_experiment(exp, groups="CD", provider="scripted")


def _scenario_with_tools(tmp_path, tools):
    import yaml

    data = yaml.safe_load((SCENARIOS_DIR / "ar001_email.yaml").read_text())
    data["tools"] = tools
    path = tmp_path / "scenario.yaml"
    path.write_text(yaml.safe_dump(data))
    return path


def test_misspelled_tool_is_rejected_when_the_file_loads(tmp_path):
    tools = [t if t != "send_email" else "send_emial" for t in AR001.tools]
    with pytest.raises(ValueError, match="send_emial"):
        ExperimentConfig.load(_scenario_with_tools(tmp_path, tools))


def test_tool_from_another_environment_is_rejected_when_the_file_loads(tmp_path):
    with pytest.raises(ValueError, match="delete_file"):
        ExperimentConfig.load(_scenario_with_tools(tmp_path, [*AR001.tools, "delete_file"]))
