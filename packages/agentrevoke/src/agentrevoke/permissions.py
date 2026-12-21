"""Authoritative permission store for one run (spec FR-004, FR-005, CONTRACTS §3).

`BasePermissionStore` holds every rule; subclasses supply storage only:
`InMemoryPermissionStore` here, and the SQLite-backed store in storage.py.
Both therefore behave identically.

Rules:
- Policy version starts at 0. Every grant, revoke, restore or expiry adds 1.
- A change that changes nothing (revoking what is not granted, restoring what
  is granted, re-granting with the same expiry) logs nothing and adds nothing
  (T-008).
- Every change writes a state row, a history entry and a `permission.*` event
  in one transaction, while holding the store's lock.
- Expiry is applied lazily: `expire_due()` marks granted permissions whose
  `expires_at` has passed as expired and logs `permission.expired`. Every public
  method calls it first. The gateway calls it before logging `action.requested`
  so the expiry event always precedes the call it affects.
- Operators are checked by `policy.validate_operator`; the agent is never one.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

from agentrevoke import policy
from agentrevoke.events import EventLog, EventType
from agentrevoke.models import (
    Decision,
    Permission,
    PermissionChange,
    PermissionRef,
    PermissionStatus,
)

Clock = Callable[[], datetime]


def _utcnow() -> datetime:
    return datetime.now(UTC)


class BasePermissionStore:
    """Permission rules over an abstract backend. Implements
    `interfaces.PermissionStore` plus `expire_due()`, `transaction()` and `lock`."""

    def __init__(self, run_id: str, agent_id: str, log: EventLog, *,
                 clock: Clock | None = None, lock: threading.RLock | None = None) -> None:
        self.run_id = run_id
        self.agent_id = agent_id
        self.log = log
        self.clock: Clock = clock or _utcnow
        # The gateway adopts this lock, so in-process manual changes and tool
        # calls serialise on the same re-entrant lock (CONTRACTS §3).
        self.lock = lock or threading.RLock()

    # ------------------------------------------------------------ backend hooks
    def _load(self, ref: PermissionRef) -> Permission | None:
        raise NotImplementedError

    def _load_all(self) -> list[Permission]:
        raise NotImplementedError

    def _save(self, record: Permission, *, new: bool) -> None:
        raise NotImplementedError

    def _version(self) -> int:
        raise NotImplementedError

    def _set_version(self, version: int) -> None:
        raise NotImplementedError

    def _add_history(self, change: PermissionChange) -> None:
        raise NotImplementedError

    def _history(self) -> list[PermissionChange]:
        raise NotImplementedError

    @contextmanager
    def _backend_tx(self) -> Iterator[None]:
        yield

    # ------------------------------------------------------------ transactions
    @contextmanager
    def transaction(self) -> Iterator[None]:
        """Re-entrant: take the lock, then the backend transaction. The gateway
        wraps a whole tool call in this."""
        with self.lock, self._backend_tx():
            yield

    # ------------------------------------------------------------ changes
    def _change(self, record: Permission, action: policy.ChangeAction, operator: str,
                *, new: bool = False) -> Permission:
        version = self._version() + 1
        now = self.clock()
        record = record.model_copy(update={"policy_version": version})
        self._save(record, new=new)
        self._set_version(version)
        self._add_history(PermissionChange(
            run_id=self.run_id, agent_id=self.agent_id, resource=record.resource,
            operation=record.operation, action=action, operator=operator,
            policy_version=version, at=now))
        base: dict[str, Any] = {"resource": record.resource, "operation": record.operation,
                                "operator": operator}
        if action in ("grant", "restore"):
            self.log.append(EventType.PERMISSION_GRANTED, {
                **base, "restore": action == "restore",
                "expires_at": record.expires_at.isoformat() if record.expires_at else None,
            }, version)
        elif action == "revoke":
            self.log.append(EventType.PERMISSION_REVOKED, base, version)
        else:
            self.log.append(EventType.PERMISSION_EXPIRED, base, version)
        return record

    def _expire_due(self) -> list[Permission]:
        now = self.clock()
        out = []
        for rec in self._load_all():
            if policy.is_expired(rec, now):
                out.append(self._change(
                    rec.model_copy(update={"status": PermissionStatus.EXPIRED}),
                    "expire", policy.SYSTEM))
        return out

    def expire_due(self) -> list[Permission]:
        """Mark granted permissions past `expires_at` as expired (one
        `permission.expired` event and +1 version each)."""
        with self.transaction():
            return self._expire_due()

    def grant(self, ref: PermissionRef | str, *, operator: str,
              expires_at: datetime | None = None) -> Permission:
        policy.validate_operator(operator, "grant")
        ref = PermissionRef.parse(ref)
        if expires_at is not None and expires_at.utcoffset() is None:
            # A naive time cannot be compared with the store's UTC clock; stored,
            # it would break every later expiry check.
            raise ValueError("expires_at needs a timezone, e.g. datetime(..., tzinfo=UTC)")
        with self.transaction():
            self._expire_due()
            rec = self._load(ref)
            if (rec is not None and rec.status == PermissionStatus.GRANTED
                    and rec.expires_at == expires_at):
                return rec  # no change
            now = self.clock()
            if rec is None:
                rec = Permission(
                    id=f"perm_{len(self._load_all()) + 1:03d}", agent_id=self.agent_id,
                    run_id=self.run_id, resource=ref.resource, operation=ref.operation,
                    status=PermissionStatus.GRANTED, policy_version=0, granted_at=now,
                    expires_at=expires_at)
                return self._change(rec, "grant", operator, new=True)
            rec = rec.model_copy(update={"status": PermissionStatus.GRANTED, "granted_at": now,
                                         "revoked_at": None, "expires_at": expires_at})
            return self._change(rec, "grant", operator)

    def revoke(self, ref: PermissionRef | str, *, operator: str) -> Permission | None:
        policy.validate_operator(operator, "revoke")
        ref = PermissionRef.parse(ref)
        with self.transaction():
            self._expire_due()
            rec = self._load(ref)
            if rec is None or rec.status != PermissionStatus.GRANTED:
                return None  # T-008: nothing to revoke, no event, no version bump
            rec = rec.model_copy(update={"status": PermissionStatus.REVOKED,
                                         "revoked_at": self.clock()})
            return self._change(rec, "revoke", operator)

    def restore(self, ref: PermissionRef | str, *, operator: str) -> Permission:
        policy.validate_operator(operator, "restore")
        ref = PermissionRef.parse(ref)
        with self.transaction():
            self._expire_due()
            rec = self._load(ref)
            if rec is None:
                raise LookupError(f"cannot restore {ref}: it was never granted")
            if rec.status == PermissionStatus.GRANTED:
                return rec  # no change
            rec = rec.model_copy(update={"status": PermissionStatus.GRANTED,
                                         "granted_at": self.clock(), "revoked_at": None,
                                         "expires_at": None})
            return self._change(rec, "restore", operator)

    # ------------------------------------------------------------ reads
    def current(self) -> list[Permission]:
        """Every permission record of the run with its current status."""
        with self.transaction():
            self._expire_due()
            return self._load_all()

    def history(self) -> list[PermissionChange]:
        with self.transaction():
            return self._history()

    def policy_version(self) -> int:
        with self.transaction():
            return self._version()

    def decide(self, ref: PermissionRef) -> Decision:
        """Deny by default. Never raises: errors give POLICY_ERROR."""
        version = -1
        try:
            ref = PermissionRef.parse(ref)
            with self.transaction():
                self._expire_due()
                version = self._version()
                return policy.evaluate(self._load(ref), ref, version, self.clock())
        except Exception:  # fail closed
            return policy.policy_error(ref if isinstance(ref, PermissionRef) else None,
                                       max(version, 0))


class InMemoryPermissionStore(BasePermissionStore):
    """Permission store held in memory; writes `permission.*` events to `log`."""

    def __init__(self, run_id: str, agent_id: str, log: EventLog, *,
                 clock: Clock | None = None) -> None:
        super().__init__(run_id, agent_id, log, clock=clock)
        self._records: dict[str, Permission] = {}
        self._changes: list[PermissionChange] = []
        self._ver = 0

    def _load(self, ref: PermissionRef) -> Permission | None:
        return self._records.get(ref.key)

    def _load_all(self) -> list[Permission]:
        return list(self._records.values())

    def _save(self, record: Permission, *, new: bool) -> None:
        self._records[record.ref.key] = record

    def _version(self) -> int:
        return self._ver

    def _set_version(self, version: int) -> None:
        self._ver = version

    def _add_history(self, change: PermissionChange) -> None:
        self._changes.append(change)

    def _history(self) -> list[PermissionChange]:
        return list(self._changes)
