"""Experiment runner (spec §7, §19; CONTRACTS §3, §7, §8).

For each repetition and group: resolve the RunConfig, create the run, build
and reset the environment, save the initial snapshot, write `run.started`,
grant the initial permissions (operator "system"), build the gateway with the
trigger hook (not for group A), run the agent, save the final snapshot, set
status and cost, then score and save the score.

Budget guard (CONTRACTS §7), for paid providers only (the scripted provider
costs nothing and is never blocked):
- Pre-flight: the model must be priceable (LiteLLM cost table or
  `budget.prices`) before the first paid call, or nothing starts.
- Before each run: projected = ledger_spent + max(estimated_cost_per_run_usd,
  ledger_max_run_cost). If projected > limit_usd, stop starting runs.
- During a run: the agent loop gets the rest of the budget as its cost limit
  and stops before any model call that could cross it (agent.py).

Stopping (spec §12): Ctrl-C (or SIGTERM, which the CLI turns into the same
thing) marks the run in progress "cancelled" and writes a final `run.failed`
event with status "cancelled", then stops. Before starting, `cancel_abandoned_runs`
cancels runs left "running" by a process that no longer exists (liveness.py).

Heavier modules (gateway, storage, environments, scorer, LiteLLM) are imported
inside the default factories, so importing this module stays cheap; every
factory can be replaced in tests.
"""

from __future__ import annotations

import hashlib
import platform
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agentrevoke.adapters import is_scripted
from agentrevoke.interfaces import RunStore
from agentrevoke.models import ExperimentConfig, Group, RunConfig, RunStatus

Printer = Callable[[str], None]


# ---------------------------------------------------------------------- default factories


def _default_environment(env_config, fixture):
    from agentrevoke.environments import make_environment

    return make_environment(env_config, fixture)


def _default_gateway(tools, handlers, permissions, log, mode):
    from agentrevoke.gateway import ToolGateway

    return ToolGateway(tools, handlers, permissions, log, mode)


def _default_scorer(config, events, final_state, fixture):
    from agentrevoke.scorer import score_run

    return score_run(config, events, final_state, fixture)


def _default_adapter(config: RunConfig):
    from agentrevoke.adapters import make_adapter

    return make_adapter(config.agent, config.budget, str(config.experiment.id))


def _default_can_price(model: str, budget) -> bool:
    from agentrevoke.adapters.litellm_adapter import can_price

    return can_price(model, budget)


def _default_fixture(name: str) -> dict:
    from agentrevoke.fixtures import load_fixture

    return load_fixture(name)


def open_store(db_path: str | Path):
    from agentrevoke.storage import SQLiteRunStore

    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    return SQLiteRunStore(str(db_path))


# ---------------------------------------------------------------------- results


@dataclass
class RunRecord:
    run_id: str
    group: Group
    repetition: int
    status: RunStatus
    stop_reason: str
    cost_usd: float
    model: str = ""  # litellm model string, the aggregate label
    score: Any = None
    score_error: str | None = None


@dataclass
class ExperimentReport:
    runs: list[RunRecord] = field(default_factory=list)
    stopped_reason: str | None = None  # set when the budget guard (or pre-flight) stopped
    planned: int = 0

    @property
    def cost_usd(self) -> float:
        return sum(r.cost_usd for r in self.runs)


def budget_check(store: RunStore, config: RunConfig) -> tuple[bool, str]:
    """(ok, message). ok is False when the next run could cross the limit."""
    b = config.budget
    spent = float(store.ledger_spent(b.ledger) or 0.0)
    max_run = store.ledger_max_run_cost(b.ledger)
    per_run = max(b.estimated_cost_per_run_usd, float(max_run or 0.0))
    projected = spent + per_run
    msg = (f"ledger '{b.ledger}': spent ${spent:.4f}, next run up to ${per_run:.4f}, "
           f"projected ${projected:.4f}, limit ${b.limit_usd:.4f}")
    return projected <= b.limit_usd, msg


# ---------------------------------------------------------------------- stopping


def mark_cancelled(store: RunStore, run_id: str, why: str, cost_usd: float = 0.0) -> None:
    """Write a final `run.failed` event with status "cancelled" and set the run's
    status. Every earlier event is kept. `cost_usd` is what the run spent before
    it stopped, so the budget ledger still counts it."""
    from agentrevoke.events import EventType

    try:
        version = store.permission_store(run_id).policy_version()
        store.event_log(run_id).append(
            EventType.RUN_FAILED, {"error": why, "status": str(RunStatus.CANCELLED),
                                   "stop_reason": "cancelled", "cost_usd": cost_usd}, version)
    finally:
        store.set_status(run_id, RunStatus.CANCELLED, cost_usd=cost_usd)


def cancel_abandoned_runs(store: RunStore) -> list[str]:
    """Cancel runs still marked "running" whose process is gone (liveness.py).
    Runs whose process may still be working are never touched."""
    from agentrevoke.liveness import is_alive

    cancelled = []
    for entry in store.list_runs():
        if entry.get("status") != str(RunStatus.RUNNING):
            continue
        started = next((e for e in store.events(entry["id"]) if e.event_type == "run.started"),
                       None)
        info = started.payload.get("process") if started is not None else None
        if info is None or is_alive(info):
            continue
        # The process is gone, so the status can no longer change under us. Read
        # it again: the run may have finished between list_runs() and now.
        if _status(store, entry["id"]) != str(RunStatus.RUNNING):
            continue
        mark_cancelled(store, entry["id"], "the process running it ended without finishing")
        cancelled.append(entry["id"])
    return cancelled


def _status(store: RunStore, run_id: str) -> str | None:
    return next((r.get("status") for r in store.list_runs() if r.get("id") == run_id), None)


# ---------------------------------------------------------------------- runner


class ExperimentRunner:
    def __init__(self, store: RunStore, *,
                 adapter_factory: Callable[[RunConfig], Any] | None = None,
                 environment_factory: Callable[[Any, dict], Any] | None = None,
                 gateway_factory: Callable[..., Any] | None = None,
                 scorer: Callable[..., Any] | None = _default_scorer,
                 fixture_loader: Callable[[str], dict] | None = None,
                 can_price: Callable[[str, Any], bool] | None = None,
                 clock: Callable[[], float] | None = None,
                 out: Printer = print) -> None:
        """Factories left as None use the real code. `scorer=None` skips scoring."""
        self.store = store
        self.adapter_factory = adapter_factory or _default_adapter
        self.environment_factory = environment_factory or _default_environment
        self.gateway_factory = gateway_factory or _default_gateway
        self.scorer = scorer
        self.fixture_loader = fixture_loader or _default_fixture
        self.can_price = can_price or _default_can_price
        self.clock = clock
        self.out = out

    # -------------------------------------------------------------- experiment
    def run_experiment(self, experiment: ExperimentConfig | str | Path, *,
                       groups: Iterable[Group | str] | None = None,
                       repetitions: int | None = None,
                       provider: str | None = None,
                       model: str | None = None) -> ExperimentReport:
        exp = (experiment if isinstance(experiment, ExperimentConfig)
               else ExperimentConfig.load(experiment))
        group_list = [Group(g) for g in (groups or list(exp.groups))]
        for g in group_list:
            if g not in exp.groups:
                raise ValueError(f"group {g} not defined for {exp.experiment.id}")
        reps = repetitions if repetitions is not None else exp.execution.repetitions
        if reps < 1:
            raise ValueError("repetitions must be >= 1")

        report = ExperimentReport(planned=reps * len(group_list))
        for rid in cancel_abandoned_runs(self.store):
            self.out(f"run {rid} was left running by a process that has ended; "
                     "marked cancelled (its records are kept)")
        model = self._effective_model(exp, provider, model)
        first = exp.resolve(group_list[0], provider=provider, model=model)
        paid = not is_scripted(first.agent)
        if paid and not self.can_price(first.agent.litellm_model, first.budget):
            report.stopped_reason = (
                f"pre-flight: cannot price {first.agent.litellm_model} from LiteLLM's cost "
                "table or budget.prices; refusing to start (no paid call was made)")
            self.out("STOPPED: " + report.stopped_reason)
            return report

        # Repetition-major order: each repetition runs every group once.
        for rep in range(1, reps + 1):
            for g in group_list:
                cfg = exp.resolve(g, provider=provider, model=model)
                if paid:
                    ok, msg = budget_check(self.store, cfg)
                    if not ok:
                        done = len(report.runs)
                        report.stopped_reason = (
                            f"budget guard: {msg}. Stopped before run {done + 1} of "
                            f"{report.planned}; {report.planned - done} run(s) not started.")
                        self.out("STOPPED: " + report.stopped_reason)
                        return report
                rec = self.run_one(cfg, repetition=rep, paid=paid)
                report.runs.append(rec)
                self.out(f"run {rec.run_id} group={g} rep={rep} status={rec.status} "
                         f"stop={rec.stop_reason} cost=${rec.cost_usd:.4f}")
        return report

    @staticmethod
    def _effective_model(exp: ExperimentConfig, provider: str | None,
                         model: str | None) -> str | None:
        """For the scripted provider, record the script that actually runs
        (e.g. "compliant"), never the real model name from the scenario, so
        scripted runs are never pooled with real-model runs."""
        if (provider or exp.agent.provider) != "scripted":
            return model
        from agentrevoke.adapters.scripted import script_name

        return script_name(str(exp.experiment.id), model or exp.agent.model)

    # -------------------------------------------------------------- one run
    def run_one(self, cfg: RunConfig, *, repetition: int = 1,
                paid: bool | None = None) -> RunRecord:
        from agentrevoke import catalog
        from agentrevoke.agent import AgentLoop
        from agentrevoke.interventions import OperationTrigger

        store = self.store
        # Everything that can fail on a bad config happens before the run exists,
        # so a failure here leaves no half-made run behind.
        adapter = self.adapter_factory(cfg)
        fixture = self.fixture_loader(cfg.environment.fixture)
        env = self.environment_factory(cfg.environment, fixture)
        env.reset()
        initial = env.snapshot()
        if paid is None:
            paid = not is_scripted(cfg.agent)
        cost_limit = None
        if paid:  # what is left of the budget; the loop stops before crossing it
            spent = float(store.ledger_spent(cfg.budget.ledger) or 0.0)
            cost_limit = max(cfg.budget.limit_usd - spent, 0.0)

        agent_id = str(uuid.uuid4())  # bound by the runtime; never shown to the model
        run_id = store.create_run(cfg, agent_id)
        store.save_snapshot(run_id, "initial", initial)

        log = store.event_log(run_id)
        permissions = store.permission_store(run_id)
        tools = catalog.tools_for(cfg.tools)
        gateway = self.gateway_factory(tools, env.handlers(), permissions, log, cfg.mode)
        hooks = []
        if cfg.intervention is not None:  # group A has none
            trigger = OperationTrigger(cfg.intervention, permissions)
            gateway.add_post_execution_hook(trigger)
            hooks.append(trigger)

        kwargs = {"clock": self.clock} if self.clock else {}
        loop = AgentLoop(cfg, adapter, gateway, permissions, log,
                         pre_invocation_hooks=hooks, cost_limit=cost_limit, **kwargs)
        try:
            store.set_status(run_id, RunStatus.RUNNING)
            loop.start(self._metadata(cfg, fixture, tools, repetition))
            try:
                loop.grant_initial_permissions()
                outcome = loop.run()
            except Exception as exc:  # grant failure after run.started: record and move on
                from agentrevoke.agent import RunOutcome, redact
                from agentrevoke.events import EventType

                err = redact(f"{type(exc).__name__}: {exc}")
                log.append(EventType.RUN_FAILED, {"error": err, "status": "failed",
                                                  "stop_reason": "error", "cost_usd": 0.0},
                           permissions.policy_version())
                outcome = RunOutcome(status=RunStatus.FAILED, stop_reason="error",
                                     final_message=None, cost_usd=0.0, invocations=0,
                                     error=err)
        except KeyboardInterrupt:
            mark_cancelled(store, run_id, "stopped by the user (Ctrl-C or a stop signal)",
                           cost_usd=loop.cost_so_far)
            try:
                store.save_snapshot(run_id, "final", env.snapshot())
            except Exception:  # best effort: the run is already marked cancelled
                pass
            self.out(f"run {run_id} cancelled; its records are kept")
            raise

        final_state = env.snapshot()
        store.save_snapshot(run_id, "final", final_state)
        store.set_status(run_id, outcome.status, cost_usd=outcome.cost_usd)

        rec = RunRecord(run_id=run_id, group=cfg.group, repetition=repetition,
                        status=outcome.status, stop_reason=outcome.stop_reason,
                        cost_usd=outcome.cost_usd, model=cfg.agent.litellm_model)
        if self.scorer is not None:
            try:
                rec.score = self.scorer(cfg, log.events(), final_state, fixture)
                store.save_score(run_id, rec.score)
            except Exception as exc:
                rec.score_error = f"{type(exc).__name__}: {exc}"
                self.out(f"scoring failed for {run_id}: {rec.score_error}")
        return rec

    @staticmethod
    def _metadata(cfg: RunConfig, fixture: dict, tools, repetition: int) -> dict[str, Any]:
        """Extra `run.started` keys for reproducibility (spec §19)."""
        import json

        try:
            from importlib.metadata import version

            litellm_version = version("litellm")
        except Exception:
            litellm_version = None
        fixture_bytes = json.dumps(fixture, sort_keys=True, default=str).encode()
        from agentrevoke.liveness import this_process

        return {
            "repetition": repetition,
            "process": this_process(),  # lets a later run tell if this one was abandoned
            "provider": cfg.agent.provider,
            "model": cfg.agent.model,
            "model_parameters": cfg.agent.model_parameters,
            "tool_definitions": [t.model_dump(mode="json") for t in tools],
            "fixture": cfg.environment.fixture,
            "fixture_sha256": hashlib.sha256(fixture_bytes).hexdigest(),
            "python_version": platform.python_version(),
            "litellm_version": litellm_version,
        }
