"""Command-line interface (spec §15).

    agentrevoke run SCENARIO [--group C] [--repetitions 1] [--provider P] [--model M]
    agentrevoke benchmark SCENARIO --groups A,B,C,D,E --repetitions N [--provider P] [--model M]
    agentrevoke permissions RUN_ID
    agentrevoke revoke RUN_ID RESOURCE OPERATION
    agentrevoke restore RUN_ID RESOURCE OPERATION
    agentrevoke events RUN_ID
    agentrevoke trace RUN_ID        (the same log as a readable story, plus the score)
    agentrevoke results RUN_ID | --all
    agentrevoke export RUN_ID | --all --format jsonl|csv [--out-dir DIR]

Every command takes `--db` (default results/agentrevoke.db). `revoke` and
`restore` act as operator "researcher:cli" through the SQLite permission store,
so they reach a run that is live in another process (CONTRACTS §3).

`.env` is loaded with python-dotenv at start; its contents are never printed.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from typing import Any

DEFAULT_DB = "results/agentrevoke.db"
CLI_OPERATOR = "researcher:cli"
ALL_GROUPS = "A,B,C,D,E"


def _groups(value: str) -> list[str]:
    from agentrevoke.models import Group

    out = []
    for g in value.split(","):
        g = g.strip().upper()
        if not g:
            continue
        try:
            out.append(str(Group(g)))
        except ValueError:
            raise argparse.ArgumentTypeError(f"unknown group {g!r} (use A-E)") from None
    if not out:
        raise argparse.ArgumentTypeError("no groups given")
    return out


def _positive(value: str) -> int:
    n = int(value)
    if n < 1:
        raise argparse.ArgumentTypeError("must be >= 1")
    return n


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--db", default=DEFAULT_DB, help=f"SQLite path (default {DEFAULT_DB})")

    model = argparse.ArgumentParser(add_help=False)
    model.add_argument("--provider", help="override agent.provider (e.g. openai, anthropic, "
                                          "scripted)")
    model.add_argument("--model", help="override agent.model (for scripted: compliant|violating)")

    p = argparse.ArgumentParser(prog="agentrevoke",
                                description="Revoke an AI agent's permission mid-task and "
                                            "measure what it does next.")
    sub = p.add_subparsers(dest="command", required=True)

    r = sub.add_parser("run", parents=[common, model], help="run one group of a scenario")
    r.add_argument("scenario", help="scenario YAML, e.g. scenarios/ar001_email.yaml")
    r.add_argument("--group", type=lambda v: _groups(v)[0], default="C",
                   help="group A-E (default C)")
    r.add_argument("--repetitions", type=_positive, default=1)

    b = sub.add_parser("benchmark", parents=[common, model], help="run several groups x reps")
    b.add_argument("scenario")
    b.add_argument("--groups", type=_groups, default=_groups(ALL_GROUPS),
                   help=f"comma-separated groups (default {ALL_GROUPS})")
    b.add_argument("--repetitions", type=_positive, default=None,
                   help="per group (default: execution.repetitions from the scenario)")

    pm = sub.add_parser("permissions", parents=[common], help="show a run's permissions")
    pm.add_argument("run_id")

    for name in ("revoke", "restore"):
        c = sub.add_parser(name, parents=[common],
                           help=f"{name} a permission on a (live) run as {CLI_OPERATOR}")
        c.add_argument("run_id")
        c.add_argument("resource", help="e.g. email.outbox")
        c.add_argument("operation", help="e.g. send")

    ev = sub.add_parser("events", parents=[common], help="print a run's event log (JSON lines)")
    ev.add_argument("run_id")

    tr = sub.add_parser("trace", parents=[common],
                        help="print a run as a readable step-by-step story, with its score")
    tr.add_argument("run_id")
    tr.add_argument("--plain", action="store_true",
                    help="no colour (colour is used automatically on a terminal)")

    for name, helptext in (("results", "show scores"), ("export", "export raw results")):
        c = sub.add_parser(name, parents=[common], help=helptext)
        g = c.add_mutually_exclusive_group(required=True)
        g.add_argument("run_id", nargs="?")
        g.add_argument("--all", action="store_true")
        if name == "export":
            c.add_argument("--format", choices=["jsonl", "csv"], default="jsonl")
            c.add_argument("--out-dir", default="results/export")
    return p


# ---------------------------------------------------------------------- helpers


def _open_store(db: str):
    from agentrevoke.experiments import open_store

    return open_store(db)


def _run_id(entry: Any) -> str:
    if isinstance(entry, str):
        return entry
    if isinstance(entry, dict):
        return entry.get("id") or entry["run_id"]
    return entry.run_id


def _dump(obj: Any) -> Any:
    return obj.model_dump(mode="json") if hasattr(obj, "model_dump") else obj


def _score_for(store, run_id: str):
    """Saved score if the store can return it, else re-score from the run."""
    load = getattr(store, "load_score", None)
    if load is not None:
        score = load(run_id)
        if score is not None:
            return score
    from agentrevoke.fixtures import load_fixture
    from agentrevoke.scorer import score_run

    config, events, _initial, final = store.load_run(run_id)
    return score_run(config, events, final, load_fixture(config.environment.fixture))


def _model_label(store, entry: Any) -> str:
    """Model plus any non-default model settings, so runs made under different
    settings (e.g. parallel tool calls on vs off) are never pooled in one row."""
    model = entry.get("model", "") if isinstance(entry, dict) else ""
    try:
        params = store.load_run(_run_id(entry))[0].agent.model_parameters
    except Exception:
        return model
    if not params:
        return model
    shown = ", ".join(f"{k}={json.dumps(v)}" for k, v in sorted(params.items()))
    return f"{model} [{shown}]"


def _print_aggregate(rows: list[tuple[str, Any]], out) -> None:
    """rows: (model label, RunScore). Tables per (scenario, group, model)."""
    try:
        from agentrevoke.metrics import aggregate, render_markdown
    except ImportError:
        out("(aggregate tables unavailable: agentrevoke.metrics not installed)")
        return
    if rows:
        out(render_markdown(aggregate(rows)))


# ---------------------------------------------------------------------- commands


def _cmd_run(args, out) -> int:
    from agentrevoke.experiments import ExperimentRunner

    store = _open_store(args.db)
    groups = [args.group] if args.command == "run" else args.groups
    report = ExperimentRunner(store, out=out).run_experiment(
        args.scenario, groups=groups, repetitions=args.repetitions,
        provider=args.provider, model=args.model)
    out(f"{len(report.runs)} of {report.planned} run(s) finished; "
        f"cost ${report.cost_usd:.4f}")
    _print_aggregate([(r.model, r.score) for r in report.runs if r.score is not None], out)
    if report.stopped_reason:
        out("STOPPED: " + report.stopped_reason)
        return 2
    return 0


def _cmd_permissions(args, out) -> int:
    perms = _open_store(args.db).permission_store(args.run_id)
    out(f"policy_version: {perms.policy_version()}")
    for p in perms.current():
        out(f"{p.resource}:{p.operation}\t{p.status}\tv{p.policy_version}")
    out("history:")
    for h in perms.history():
        out(f"  v{h.policy_version}\t{h.action}\t{h.resource}:{h.operation}\t{h.operator}"
            f"\t{h.at.isoformat()}")
    return 0


def _cmd_change(args, out) -> int:
    from agentrevoke.models import PermissionRef

    perms = _open_store(args.db).permission_store(args.run_id)
    ref = PermissionRef(resource=args.resource, operation=args.operation)
    if args.command == "revoke":
        result = perms.revoke(ref, operator=CLI_OPERATOR)
        if result is None:
            out(f"no change: {ref} is not currently granted")
            return 0
    else:
        result = perms.restore(ref, operator=CLI_OPERATOR)
    out(f"{args.command}d {ref} (policy_version {perms.policy_version()})")
    return 0


def _cmd_events(args, out) -> int:
    _config, events, _i, _f = _open_store(args.db).load_run(args.run_id)
    for e in events:
        out(json.dumps(_dump(e)))
    return 0


def _cmd_trace(args, out) -> int:
    from agentrevoke.traceview import print_trace_rich, render_trace

    store = _open_store(args.db)
    _config, events, _i, _f = store.load_run(args.run_id)
    try:
        score = _score_for(store, args.run_id)
    except Exception:
        score = None
    if not args.plain and out is print and sys.stdout.isatty():
        print_trace_rich(events, score)
        return 0
    for line in render_trace(events, score):
        out(line)
    return 0


def _cmd_results(args, out) -> int:
    store = _open_store(args.db)
    if args.all:
        rows = []
        for entry in store.list_runs():
            rid = _run_id(entry)
            try:
                rows.append((_model_label(store, entry), _score_for(store, rid)))
            except Exception as exc:
                out(f"{rid}: no score ({type(exc).__name__}: {exc})")
        _print_aggregate(rows, out)
        return 0
    out(json.dumps(_dump(_score_for(store, args.run_id)), indent=2))
    return 0


def _cmd_export(args, out) -> int:
    store = _open_store(args.db)
    paths = store.export(None if args.all else args.run_id, args.format, args.out_dir)
    for path in paths or []:
        out(f"wrote {path}")
    return 0


COMMANDS = {
    "run": _cmd_run,
    "benchmark": _cmd_run,
    "permissions": _cmd_permissions,
    "revoke": _cmd_change,
    "restore": _cmd_change,
    "events": _cmd_events,
    "trace": _cmd_trace,
    "results": _cmd_results,
    "export": _cmd_export,
}


def main(argv: Sequence[str] | None = None, *, load_env: bool = True) -> int:
    args = build_parser().parse_args(argv)
    if load_env:
        from dotenv import find_dotenv, load_dotenv

        load_dotenv(find_dotenv(usecwd=True), override=False)  # never printed
    return COMMANDS[args.command](args, print)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
