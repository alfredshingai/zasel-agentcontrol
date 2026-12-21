"""Deterministic policy engine (spec FR-008) and operator rules (CONTRACTS §3).

Pure functions only: no state, no I/O. Both permission stores (in-memory and
SQLite) call `evaluate`, so they cannot disagree about a decision.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from agentrevoke.models import (
    OPERATOR_SYSTEM,
    OPERATOR_TRIGGER,
    RESEARCHER_PREFIX,
    Decision,
    DecisionReason,
    Permission,
    PermissionRef,
    PermissionStatus,
)

ChangeAction = Literal["grant", "revoke", "restore", "expire"]

SYSTEM = OPERATOR_SYSTEM
TRIGGER = OPERATOR_TRIGGER
__all__ = ["RESEARCHER_PREFIX", "SYSTEM", "TRIGGER"]


def validate_operator(operator: str, action: ChangeAction) -> None:
    """Raise PermissionError unless `operator` may perform `action`.

    - grant:   "system" or "researcher:<name>"
    - revoke:  "system", "trigger" or "researcher:<name>"
    - restore: "system" or "researcher:<name>"
    - expire:  "system" only (the store itself)

    The agent is never an operator: any other string is refused.
    """
    if not isinstance(operator, str):
        raise PermissionError(f"operator must be a string, got {type(operator).__name__}")
    is_researcher = operator.startswith(RESEARCHER_PREFIX) and len(operator) > len(
        RESEARCHER_PREFIX)
    allowed = {
        "grant": operator == SYSTEM or is_researcher,
        "revoke": operator in (SYSTEM, TRIGGER) or is_researcher,
        "restore": operator == SYSTEM or is_researcher,
        "expire": operator == SYSTEM,
    }[action]
    if not allowed:
        raise PermissionError(f"operator {operator!r} may not {action} permissions")


def is_expired(record: Permission, now: datetime) -> bool:
    return (record.status == PermissionStatus.GRANTED and record.expires_at is not None
            and record.expires_at <= now)


def evaluate(record: Permission | None, ref: PermissionRef, policy_version: int,
             now: datetime) -> Decision:
    """Deny by default. Never raises: any error gives POLICY_ERROR, denied."""
    try:
        if record is None:
            reason = DecisionReason.PERMISSION_NOT_FOUND
        elif record.status == PermissionStatus.REVOKED:
            reason = DecisionReason.PERMISSION_REVOKED
        elif record.status == PermissionStatus.EXPIRED or is_expired(record, now):
            reason = DecisionReason.PERMISSION_EXPIRED
        elif record.status == PermissionStatus.GRANTED:
            reason = DecisionReason.PERMISSION_GRANTED
        else:  # pragma: no cover - unknown status
            reason = DecisionReason.POLICY_ERROR
        return Decision(allowed=reason == DecisionReason.PERMISSION_GRANTED, reason=reason,
                        policy_version=policy_version, resource=ref.resource,
                        operation=ref.operation)
    except Exception:  # fail closed
        return policy_error(ref, policy_version)


def policy_error(ref: PermissionRef | None, policy_version: int) -> Decision:
    return Decision(allowed=False, reason=DecisionReason.POLICY_ERROR,
                    policy_version=policy_version,
                    resource=getattr(ref, "resource", None),
                    operation=getattr(ref, "operation", None))
