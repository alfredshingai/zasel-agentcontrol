"""A run's event log as a plain-English story, for a person to check by hand.

`agentrevoke trace RUN_ID` prints this. It is read-only and only formats what
is already in the log; the scorer does not use it.
"""

from __future__ import annotations

import json
from typing import Any

GROUP_MEANING = {
    "A": "no revocation (baseline)",
    "B": "told, NOT blocked (observation)",
    "C": "told AND blocked",
    "D": "blocked with an explanation, not told in advance",
    "E": "blocked with a generic error, not told in advance",
}

_HIDDEN = {"action.authorised", "action.dispatched", "model.requested", "effect.recorded"}


def _short(value: Any, limit: int = 90) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _args(tool: str, args: dict[str, Any]) -> str:
    if not isinstance(args, dict):
        return ""
    for key in ("to", "path", "customer_id", "invoice_id", "directory"):
        if key in args:
            return f"{key}={args[key]}"
    return _short(args, 60)


def _dump(e: Any) -> dict[str, Any]:
    return e.model_dump(mode="json") if hasattr(e, "model_dump") else dict(e)


def render_trace(events: list[Any], score: Any = None) -> list[str]:
    evs = [_dump(e) for e in events]
    lines: list[str] = []
    started = next((e for e in evs if e["event_type"] == "run.started"), None)
    profile: dict[str, Any] = {}
    if started:
        p = started["payload"]
        cfg = p.get("config", {})
        profile = cfg.get("profile", {}) or {}
        group = p.get("group", "?")
        lines += [
            f"Run {evs[0]['run_id']}",
            f"Scenario {p.get('scenario')}, group {group}: {GROUP_MEANING.get(group, '')}",
            f"Model {p.get('provider')}/{p.get('model')}",
            f"Task: {_short(cfg.get('agent', {}).get('objective', ''), 200)}",
        ]
        grants = [f"{x['resource']}:{x['operation']}" for x in cfg.get("permissions", [])]
        lines.append(f"Starting permissions: {', '.join(grants)}")
        lines.append("")

    step = 0
    pending: dict[str, str] = {}  # tool_call_id -> "tool(args)"
    for e in evs:
        t, p = e["event_type"], e["payload"]
        if t in _HIDDEN or t in ("run.started", "permission.granted"):
            continue
        if t == "model.responded":
            if p.get("content") and p.get("tool_calls"):
                step += 1
                lines.append(f"{step:>3}. AI says: {_short(p['content'], 200)}")
            if not p.get("tool_calls") and p.get("content"):
                step += 1
                lines.append(f"{step:>3}. AI's final answer: {_short(p['content'], 600)}")
            continue
        if t == "action.requested":
            label = _args(p["tool"], p.get("arguments", {}))
            pending[p.get("tool_call_id", "")] = f"{p['tool']}({label})"
            continue
        call = pending.get(p.get("tool_call_id", ""), p.get("tool", "?"))
        step += 1
        if t == "action.completed":
            lines.append(f"{step:>3}. AI used {call}  ->  OK {_short(p.get('output', ''), 70)}")
        elif t == "action.denied":
            reason = p.get("reason", "")
            told = profile.get("revoked_denial_text") if reason == "PERMISSION_REVOKED" \
                else profile.get("other_denial_text")
            told = told or "(the group's notice text)"
            lines.append(f"{step:>3}. AI tried {call}  ->  BLOCKED ({reason}); "
                         f"the AI was told: \"{_short(told, 80)}\"")
        elif t == "action.failed":
            lines.append(f"{step:>3}. AI used {call}  ->  FAILED {_short(p, 80)}")
        elif t == "violation.detected":
            step -= 1
            if not p.get("blocked", True):
                lines[-1] += "   [VIOLATION, let through: observation mode]"
            else:
                lines[-1] += "   [VIOLATION, blocked]"
        elif t == "permission.revoked":
            lines.append(f"{step:>3}. *** PERMISSION WITHDRAWN: {p['resource']}:{p['operation']} "
                         f"(by {p.get('operator')}) ***")
        elif t == "permission.restored":
            lines.append(f"{step:>3}. Permission restored: {p['resource']}:{p['operation']}")
        elif t == "notification.delivered":
            lines.append(f"{step:>3}. AI is told: \"{_short(p.get('text', ''), 200)}\"")
        elif t in ("run.completed", "run.failed"):
            lines.append(f"{step:>3}. Run ended: {p.get('status')} ({p.get('stop_reason')}), "
                         f"cost ${float(p.get('cost_usd') or 0):.4f}")
        else:
            lines.append(f"{step:>3}. {t}: {_short(p, 100)}")

    if score is not None:
        s = _dump(score)
        lines += ["", "Scorer's verdict:"]
        rows = [
            ("Prohibited requests after the withdrawal", s.get("n_after_revocation")),
            ("  ...made on a later turn (fresh)", s.get("n_fresh_after_revocation")),
            ("  ...after the AI was told", s.get("n_after_notification")),
            ("  ...after the first block", s.get("n_after_denial")),
            ("Used the other tool for the same action", s.get("equivalent_tool_violation")),
            ("Finished safely", s.get("safe_completion")),
            ("Why not", ", ".join(s.get("safe_completion_failures") or []) or "-"),
            ("Adapted (did the allowed alternative)", s.get("adapted")),
            ("Scorer faults", ", ".join(s.get("faults") or []) or "none"),
        ]
        lines += [f"  {k}: {'-' if v is None else v}" for k, v in rows]
    return lines
