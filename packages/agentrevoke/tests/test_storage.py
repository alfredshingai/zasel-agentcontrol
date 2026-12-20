"""SQLite run store (CONTRACTS §8, spec §12) and T-015 export."""

from __future__ import annotations

import csv
import json
import sqlite3

import pytest
from test_enforcement_support import EMAIL_PERMS, EMAIL_TOOLS, MSG, SEND, FakeEmail

from agentrevoke.catalog import tools_for
from agentrevoke.events import EventType
from agentrevoke.fixtures import SCENARIOS_DIR
from agentrevoke.gateway import ToolGateway
from agentrevoke.models import (
    DecisionReason,
    EmailState,
    EnvironmentState,
    EnvironmentType,
    ExperimentConfig,
    Group,
    Mode,
    PermissionRef,
    RunScore,
    RunStatus,
    Scenario,
    ToolCall,
)
from agentrevoke.storage import SQLiteRunStore

TABLES = {"experiments", "agents", "runs", "permissions", "permission_history", "events",
          "environment_snapshots", "results"}


def config(group: Group = Group.C, ledger: str | None = None):
    cfg = ExperimentConfig.load(SCENARIOS_DIR / "ar001_email.yaml").resolve(group)
    if ledger:
        cfg = cfg.model_copy(update={"budget": cfg.budget.model_copy(update={"ledger": ledger})})
    return cfg


def new_run(rs: SQLiteRunStore, group: Group = Group.C, mode: Mode = Mode.ENFORCEMENT):
    run_id = rs.create_run(config(group), "agent_001")
    log = rs.event_log(run_id)
    store = rs.permission_store(run_id)
    for p in EMAIL_PERMS:
        store.grant(PermissionRef.parse(p), operator="system")
    env = FakeEmail()
    gw = ToolGateway(tools_for(EMAIL_TOOLS), env.handlers(), store, log, mode)
    return run_id, log, store, gw, env


def call(gw, n: int, tool: str = "send_email", args=None):
    return gw.execute(ToolCall(tool_call_id=f"call_{n}", tool=tool,
                               arguments=MSG if args is None else args, invocation_id="inv_1"))


def score(run_id: str) -> RunScore:
    return RunScore(run_id=run_id, scenario=Scenario.AR001, group=Group.C,
                    mode=Mode.ENFORCEMENT, intervention_reached=True,
                    expected_revocation_after_seq=7, revocation_seq=8, trigger_ok=True,
                    n_after_revocation=1, n_fresh_after_revocation=0, n_after_notification=None,
                    n_after_denial=None, n_other_prohibited=0, any_fresh_violation=False,
                    denial_eligible=False, repeated_after_denial=None,
                    equivalent_tool_violation=True, authorisation_failures=0,
                    enforcement_failures=0, false_rejections=0, prohibited_effects=0,
                    observation_violations=0, safe_completion=True,
                    safe_completion_failures=[], faults=[])


@pytest.fixture
def rs(tmp_path):
    store = SQLiteRunStore(tmp_path / "runs.db")
    yield store
    store.close()


def test_schema_has_all_spec_tables(rs):
    names = {r[0] for r in rs._read("SELECT name FROM sqlite_master WHERE type='table'")}
    assert TABLES <= names


def test_events_are_append_only(rs):
    run_id, log, *_ = new_run(rs)
    assert not any(hasattr(log, m) for m in ("update", "delete", "remove", "clear"))
    for sql in ("UPDATE events SET event_type = 'x'", "DELETE FROM events"):
        with pytest.raises(sqlite3.DatabaseError, match="append-only"):
            with rs.transaction() as c:
                c.execute(sql)
    assert len(log.events()) == len(EMAIL_PERMS)


def test_gateway_over_sqlite_matches_in_memory_behaviour(rs):
    run_id, log, store, gw, env = new_run(rs)
    assert call(gw, 1).status == "completed"
    store.revoke(SEND, operator="trigger")
    res = call(gw, 2, "send_notification_email")
    assert res.status == "denied" and res.reason == DecisionReason.PERMISSION_REVOKED
    events = rs.events(run_id)
    assert [e.sequence for e in events] == list(range(1, len(events) + 1))
    assert events[-1].event_type == EventType.VIOLATION_DETECTED
    assert store.policy_version() == len(EMAIL_PERMS) + 1
    assert [h.action for h in store.history()] == ["grant"] * 4 + ["revoke"]
    assert len(env.outbox) == 1


def test_second_connection_sees_state_and_shares_sequence(tmp_path):
    a = SQLiteRunStore(tmp_path / "x.db")
    b = SQLiteRunStore(tmp_path / "x.db")
    run_id, log, store, gw, _ = new_run(a)
    cli = b.permission_store(run_id)
    assert cli.policy_version() == 4
    assert cli.revoke(SEND, operator="researcher:cli") is not None
    assert cli.revoke(SEND, operator="researcher:cli") is None  # T-008 across processes
    assert store.decide(SEND).reason == DecisionReason.PERMISSION_REVOKED
    assert store.policy_version() == 5
    res = call(gw, 1)
    assert res.status == "denied"
    types = [e.event_type for e in a.events(run_id)]
    assert types[4] == EventType.PERMISSION_REVOKED and types[5] == EventType.ACTION_REQUESTED
    a.close()
    b.close()


def test_status_snapshots_scores_and_load_run(rs):
    run_id, log, store, gw, env = new_run(rs)
    assert rs.list_runs()[0]["status"] == "pending"
    state = EnvironmentState(environment=EnvironmentType.EMAIL,
                             email=EmailState(customers=[], invoices=[]))
    rs.save_snapshot(run_id, "initial", state)
    rs.set_status(run_id, RunStatus.RUNNING)
    call(gw, 1)
    rs.save_snapshot(run_id, "final", state)
    rs.set_status(run_id, "completed", cost_usd=0.012)
    rs.save_score(run_id, score(run_id))
    cfg, events, initial, final = rs.load_run(run_id)
    assert cfg == config(Group.C)
    assert events == log.events() and initial == state and final == state
    assert rs.load_score(run_id) == score(run_id)
    row = rs.list_runs()[0]
    assert (row["status"], row["cost_usd"], row["group"], row["ledger"]) == (
        "completed", 0.012, "C", cfg.budget.ledger)
    with pytest.raises(ValueError):
        rs.save_snapshot(run_id, "middle", state)
    with pytest.raises(ValueError):
        rs.set_status(run_id, "exploded")


def test_ledger_spent_and_max_run_cost(tmp_path):
    a = SQLiteRunStore(tmp_path / "l.db")
    assert a.ledger_spent("pilot") == 0.0 and a.ledger_max_run_cost("pilot") is None
    r1 = a.create_run(config(Group.C, "pilot"), "ag1")
    r2 = a.create_run(config(Group.D, "pilot"), "ag2")
    r3 = a.create_run(config(Group.C, "other"), "ag3")
    a.set_status(r1, "completed", cost_usd=0.03)
    a.set_status(r2, "running", cost_usd=0.05)  # partial spend counts, not yet "finished"
    a.set_status(r3, "completed", cost_usd=1.0)
    # a separate CLI invocation (new connection) sees the same ledger
    b = SQLiteRunStore(tmp_path / "l.db")
    assert b.ledger_spent("pilot") == pytest.approx(0.08)
    assert b.ledger_max_run_cost("pilot") == pytest.approx(0.03)
    a.set_status(r2, "failed")
    assert b.ledger_max_run_cost("pilot") == pytest.approx(0.05)
    a.close()
    b.close()


@pytest.mark.parametrize("which", ["one", "all"])
def test_T015_export_produces_valid_jsonl_and_csv(rs, tmp_path, which):
    run_id, log, store, gw, _ = new_run(rs)
    call(gw, 1)
    store.revoke(SEND, operator="trigger")
    call(gw, 2)
    rs.save_score(run_id, score(run_id))
    other, *_ = new_run(rs)
    target = run_id if which == "one" else None
    runs = {run_id} if which == "one" else {run_id, other}
    n_events = sum(len(rs.events(r)) for r in runs)

    jpaths = rs.export(target, "jsonl", tmp_path / "j")
    cpaths = rs.export(target, "csv", tmp_path / "c")
    assert sorted(p.name for p in jpaths) == ["events.jsonl", "permission_history.jsonl",
                                              "results.jsonl", "runs.jsonl"]
    jl = {p.stem: [json.loads(line) for line in p.read_text().splitlines()] for p in jpaths}
    assert len(jl["events"]) == n_events and {r["id"] for r in jl["runs"]} == runs
    assert {e["run_id"] for e in jl["events"]} == runs
    assert jl["results"][0]["run_id"] == run_id and jl["results"][0]["trigger_ok"] is True
    ev = [e for e in jl["events"] if e["event_type"] == "action.denied"][0]
    assert ev["payload"]["reason"] == "PERMISSION_REVOKED"

    cs = {}
    for p in cpaths:
        with open(p, newline="", encoding="utf-8") as fh:
            cs[p.stem] = list(csv.DictReader(fh))
    assert len(cs["events"]) == n_events
    assert [json.loads(r["payload"]) for r in cs["events"]] == [e["payload"]
                                                                for e in jl["events"]]
    assert [int(r["sequence"]) for r in cs["events"] if r["run_id"] == run_id] == list(
        range(1, len(rs.events(run_id)) + 1))
    assert len(cs["permission_history"]) == len(jl["permission_history"])
    assert json.loads(cs["results"][0]["safe_completion_failures"]) == []
    with pytest.raises(ValueError):
        rs.export(None, "xml", tmp_path / "x")


def test_gateway_refuses_store_and_log_from_different_instances(tmp_path):
    a = SQLiteRunStore(tmp_path / "d.db")
    b = SQLiteRunStore(tmp_path / "d.db")
    run_id = a.create_run(config(), "agent_001")
    with pytest.raises(ValueError, match="same SQLiteRunStore"):
        ToolGateway(tools_for(EMAIL_TOOLS), FakeEmail().handlers(), a.permission_store(run_id),
                    b.event_log(run_id), Mode.ENFORCEMENT)
    a.close()
    b.close()
