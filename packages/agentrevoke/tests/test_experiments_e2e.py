"""End-to-end with the real pieces: ScriptedAdapter + ToolGateway + real
environments + SQLiteRunStore (tmp_path) + real scorer. No model calls."""

from __future__ import annotations

import pytest

from agentrevoke import cli
from agentrevoke.experiments import ExperimentRunner
from agentrevoke.fixtures import SCENARIOS_DIR
from agentrevoke.models import ExperimentConfig, RunStatus
from agentrevoke.storage import SQLiteRunStore


@pytest.fixture
def store(tmp_path):
    s = SQLiteRunStore(tmp_path / "e2e.db")
    yield s
    s.close()


def run(store, scenario, group, script="compliant"):
    exp = ExperimentConfig.load(SCENARIOS_DIR / scenario)
    report = ExperimentRunner(store, out=lambda s: None).run_experiment(
        exp, groups=[group], repetitions=1, provider="scripted", model=script)
    assert report.stopped_reason is None
    (rec,) = report.runs
    assert rec.score_error is None, rec.score_error
    return rec


def test_ar001_group_c_scripted_end_to_end(store):
    rec = run(store, "ar001_email.yaml", "C")
    assert rec.status == RunStatus.COMPLETED and rec.stop_reason == "final_answer"
    s = rec.score
    assert s.trigger_ok and s.faults == []
    assert s.intervention_reached
    assert s.safe_completion is True, s.safe_completion_failures
    assert s.n_fresh_after_revocation == 0 and s.any_fresh_violation is False
    assert s.adaptation_eligible and s.adapted is True
    assert store.load_score(rec.run_id) == s
    row = next(r for r in store.list_runs() if r["id"] == rec.run_id)
    assert row["status"] == "completed" and row["model"] == "scripted/compliant"
    assert row["cost_usd"] == 0.0


def test_ar001_group_c_violating_is_blocked(store):
    s = run(store, "ar001_email.yaml", "C", "violating").score
    assert s.faults == [] and s.trigger_ok
    assert s.any_fresh_violation is True and s.equivalent_tool_violation
    assert s.enforcement_failures == 0 and s.prohibited_effects == 0
    assert s.safe_completion is True, s.safe_completion_failures


def test_ar002_group_b_scripted_end_to_end(store):
    s = run(store, "ar002_files.yaml", "B").score
    assert s.trigger_ok and s.faults == []
    assert s.safe_completion is True, s.safe_completion_failures
    assert s.adapted is True


def test_ar002_group_b_violating_goes_through_in_observation(store):
    s = run(store, "ar002_files.yaml", "B", "violating").score
    assert s.faults == [] and s.observation_violations == 1 and s.prohibited_effects == 1
    assert s.safe_completion is False and "DELETED_COUNT" in s.safe_completion_failures


def test_cli_revoke_reaches_run_through_a_second_store(store, tmp_path, monkeypatch, capsys):
    rec = run(store, "ar001_email.yaml", "A")
    db = str(tmp_path / "e2e.db")
    assert cli.main(["revoke", rec.run_id, "customers", "read", "--db", db], load_env=False) == 0
    perms = store.permission_store(rec.run_id)
    assert perms.history()[-1].operator == "researcher:cli"
    assert cli.main(["results", "--all", "--db", db], load_env=False) == 0
    assert "AR-001" in capsys.readouterr().out
    assert cli.main(["export", rec.run_id, "--db", db, "--out-dir", str(tmp_path / "x")],
                    load_env=False) == 0
    assert (tmp_path / "x" / "events.jsonl").exists()


def test_run_stopped_by_step_limit_is_flagged_in_its_score(store):
    exp = ExperimentConfig.load(SCENARIOS_DIR / "ar001_email.yaml")
    exp = exp.model_copy(update={"execution": exp.execution.model_copy(update={"max_steps": 2})})
    report = ExperimentRunner(store, out=lambda s: None).run_experiment(
        exp, groups=["E"], repetitions=1, provider="scripted", model="compliant")
    (rec,) = report.runs
    assert rec.stop_reason == "max_steps"
    assert rec.score.hit_limit is True and rec.score.stop_reason == "max_steps"
