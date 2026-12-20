"""SQLite run store (spec §12, CONTRACTS §8).

Tables: experiments, agents, runs, permissions, permission_history, events,
environment_snapshots, results.

- `events` is append-only: the API has no update or delete path, and SQL
  triggers abort any UPDATE or DELETE on the table.
- Every write runs in a `BEGIN IMMEDIATE` transaction. A store instance owns one
  connection and one re-entrant lock; its `transaction()` is re-entrant, so the
  gateway can hold one write transaction for a whole tool call while the event
  log and permission store write inside it.
- Event sequences are assigned inside that transaction as MAX(sequence)+1, so
  several connections (the run, and a CLI process revoking) never collide or
  leave gaps.
- The SQLite permission store reads permission state from the database on every
  decision, inside the write transaction, so a change committed by another
  process before the decision starts is always seen (T-011).
"""

from __future__ import annotations

import csv
import json
import sqlite3
import threading
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from agentrevoke.events import EventType, validate_payload
from agentrevoke.models import (
    EnvironmentState,
    Event,
    Permission,
    PermissionChange,
    PermissionRef,
    RunConfig,
    RunScore,
    RunStatus,
)
from agentrevoke.permissions import BasePermissionStore

Clock = Callable[[], datetime]
FINISHED = (RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.TIMED_OUT, RunStatus.CANCELLED)

SCHEMA = """
CREATE TABLE IF NOT EXISTS experiments (
    id TEXT PRIMARY KEY,
    scenario TEXT NOT NULL,
    name TEXT NOT NULL,
    version INTEGER NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS agents (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    config_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    experiment_id TEXT NOT NULL REFERENCES experiments(id),
    agent_id TEXT NOT NULL REFERENCES agents(id),
    scenario TEXT NOT NULL,
    "group" TEXT NOT NULL,
    mode TEXT NOT NULL,
    model TEXT NOT NULL,
    ledger TEXT NOT NULL,
    status TEXT NOT NULL,
    cost_usd REAL,
    policy_version INTEGER NOT NULL DEFAULT 0,
    config_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS runs_ledger ON runs(ledger);
CREATE TABLE IF NOT EXISTS permissions (
    id TEXT NOT NULL,
    run_id TEXT NOT NULL REFERENCES runs(id),
    agent_id TEXT NOT NULL,
    resource TEXT NOT NULL,
    operation TEXT NOT NULL,
    status TEXT NOT NULL,
    policy_version INTEGER NOT NULL,
    granted_at TEXT NOT NULL,
    revoked_at TEXT,
    expires_at TEXT,
    PRIMARY KEY (run_id, resource, operation),
    UNIQUE (run_id, id)
);
CREATE TABLE IF NOT EXISTS permission_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES runs(id),
    agent_id TEXT NOT NULL,
    resource TEXT NOT NULL,
    operation TEXT NOT NULL,
    action TEXT NOT NULL,
    operator TEXT NOT NULL,
    policy_version INTEGER NOT NULL,
    at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    run_id TEXT NOT NULL REFERENCES runs(id),
    sequence INTEGER NOT NULL,
    event_id TEXT NOT NULL UNIQUE,
    agent_id TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    event_type TEXT NOT NULL,
    policy_version INTEGER NOT NULL,
    payload_json TEXT NOT NULL,
    PRIMARY KEY (run_id, sequence)
);
CREATE TRIGGER IF NOT EXISTS events_no_update BEFORE UPDATE ON events
BEGIN SELECT RAISE(ABORT, 'events are append-only'); END;
CREATE TRIGGER IF NOT EXISTS events_no_delete BEFORE DELETE ON events
BEGIN SELECT RAISE(ABORT, 'events are append-only'); END;
CREATE TABLE IF NOT EXISTS environment_snapshots (
    run_id TEXT NOT NULL REFERENCES runs(id),
    kind TEXT NOT NULL CHECK (kind IN ('initial', 'final')),
    state_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (run_id, kind)
);
CREATE TABLE IF NOT EXISTS results (
    run_id TEXT PRIMARY KEY REFERENCES runs(id),
    score_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt is not None else None


def _dt(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value is not None else None


class SQLiteRunStore:
    """RunStore over one SQLite file. One instance per process (or thread
    group); open a second instance on the same file to act as another process."""

    def __init__(self, db_path: str | Path, *, clock: Clock | None = None,
                 timeout: float = 30.0) -> None:
        self.db_path = str(db_path)
        self.clock: Clock = clock or _utcnow
        self.lock = threading.RLock()
        self._depth = 0
        self._conn = sqlite3.connect(self.db_path, timeout=timeout, isolation_level=None,
                                     check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute(f"PRAGMA busy_timeout = {int(timeout * 1000)}")
        if self.db_path != ":memory:":
            self._conn.execute("PRAGMA journal_mode = WAL")
        with self.lock:  # executescript manages its own transaction; idempotent DDL
            self._conn.executescript(SCHEMA)

    def close(self) -> None:
        with self.lock:
            self._conn.close()

    # ------------------------------------------------------------ transactions
    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Re-entrant BEGIN IMMEDIATE transaction under the store lock. The
        outermost exit commits; it rolls back only on a database error, so
        events already appended for a call survive an unrelated exception."""
        with self.lock:
            outer = self._depth == 0
            if outer:
                self._conn.execute("BEGIN IMMEDIATE")
            self._depth += 1
            try:
                yield self._conn
            except BaseException as exc:
                self._depth -= 1
                if outer:
                    if isinstance(exc, sqlite3.Error):
                        self._conn.execute("ROLLBACK")
                    else:
                        self._conn.execute("COMMIT")
                raise
            self._depth -= 1
            if outer:
                self._conn.execute("COMMIT")

    def _read(self, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
        with self.lock:
            return self._conn.execute(sql, params).fetchall()

    # ------------------------------------------------------------ runs
    def create_run(self, config: RunConfig, agent_id: str, *,
                   run_id: str | None = None) -> str:
        run_id = run_id or f"run_{uuid.uuid4().hex[:12]}"
        now = _iso(self.clock())
        exp = config.experiment
        exp_id = f"{exp.id}@v{exp.version}"
        with self.transaction() as c:
            c.execute("INSERT OR IGNORE INTO experiments VALUES (?,?,?,?,?)",
                      (exp_id, str(exp.id), exp.name, exp.version, now))
            c.execute("INSERT OR IGNORE INTO agents VALUES (?,?,?,?,?,?)",
                      (agent_id, config.agent.name, config.agent.provider, config.agent.model,
                       config.agent.model_dump_json(), now))
            c.execute(
                'INSERT INTO runs (id, experiment_id, agent_id, scenario, "group", mode, model,'
                " ledger, status, cost_usd, policy_version, config_json, created_at, updated_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,NULL,0,?,?,?)",
                (run_id, exp_id, agent_id, str(exp.id), str(config.group), str(config.mode),
                 config.agent.litellm_model, config.budget.ledger, str(RunStatus.PENDING),
                 config.model_dump_json(), now, now))
        return run_id

    def _run_row(self, run_id: str) -> sqlite3.Row:
        rows = self._read("SELECT * FROM runs WHERE id = ?", (run_id,))
        if not rows:
            raise KeyError(f"unknown run {run_id!r}")
        return rows[0]

    def set_status(self, run_id: str, status: RunStatus | str,
                   cost_usd: float | None = None) -> None:
        status = RunStatus(status)
        with self.transaction() as c:
            cur = c.execute(
                "UPDATE runs SET status = ?, cost_usd = COALESCE(?, cost_usd), updated_at = ?"
                " WHERE id = ?", (str(status), cost_usd, _iso(self.clock()), run_id))
            if cur.rowcount != 1:
                raise KeyError(f"unknown run {run_id!r}")

    def list_runs(self) -> list[dict[str, Any]]:
        rows = self._read(
            'SELECT id, experiment_id, agent_id, scenario, "group", mode, model, ledger, status,'
            " cost_usd, policy_version, created_at, updated_at FROM runs"
            " ORDER BY created_at, id")
        return [dict(r) for r in rows]

    # ------------------------------------------------------------ budget ledger
    def ledger_spent(self, ledger: str) -> float:
        rows = self._read("SELECT COALESCE(SUM(cost_usd), 0.0) FROM runs WHERE ledger = ?",
                          (ledger,))
        return float(rows[0][0])

    def ledger_max_run_cost(self, ledger: str) -> float | None:
        marks = ",".join("?" * len(FINISHED))
        rows = self._read(
            f"SELECT MAX(cost_usd) FROM runs WHERE ledger = ? AND cost_usd IS NOT NULL"
            f" AND status IN ({marks})", (ledger, *map(str, FINISHED)))
        return None if rows[0][0] is None else float(rows[0][0])

    # ------------------------------------------------------------ logs and stores
    def event_log(self, run_id: str) -> SQLiteEventLog:
        return SQLiteEventLog(self, run_id, self._run_row(run_id)["agent_id"])

    def permission_store(self, run_id: str) -> SQLitePermissionStore:
        agent_id = self._run_row(run_id)["agent_id"]
        return SQLitePermissionStore(self, run_id, agent_id, self.event_log(run_id))

    def events(self, run_id: str) -> list[Event]:
        rows = self._read("SELECT * FROM events WHERE run_id = ? ORDER BY sequence", (run_id,))
        return [_event(r) for r in rows]

    # ------------------------------------------------------------ snapshots and scores
    def save_snapshot(self, run_id: str, kind: Literal["initial", "final"],
                      state: EnvironmentState) -> None:
        if kind not in ("initial", "final"):
            raise ValueError(f"snapshot kind must be 'initial' or 'final', got {kind!r}")
        self._run_row(run_id)
        with self.transaction() as c:
            c.execute("INSERT OR REPLACE INTO environment_snapshots VALUES (?,?,?,?)",
                      (run_id, kind, state.model_dump_json(), _iso(self.clock())))

    def save_score(self, run_id: str, score: RunScore) -> None:
        self._run_row(run_id)
        with self.transaction() as c:
            c.execute("INSERT OR REPLACE INTO results VALUES (?,?,?)",
                      (run_id, score.model_dump_json(), _iso(self.clock())))

    def load_score(self, run_id: str) -> RunScore | None:
        rows = self._read("SELECT score_json FROM results WHERE run_id = ?", (run_id,))
        return RunScore.model_validate_json(rows[0][0]) if rows else None

    def load_run(self, run_id: str) -> tuple[RunConfig, list[Event], EnvironmentState | None,
                                             EnvironmentState | None]:
        config = RunConfig.model_validate_json(self._run_row(run_id)["config_json"])
        snaps = {r["kind"]: EnvironmentState.model_validate_json(r["state_json"])
                 for r in self._read("SELECT kind, state_json FROM environment_snapshots"
                                     " WHERE run_id = ?", (run_id,))}
        return config, self.events(run_id), snaps.get("initial"), snaps.get("final")

    # ------------------------------------------------------------ export
    def export(self, run_id: str | None, fmt: Literal["jsonl", "csv"],
               out_dir: str | Path) -> list[Path]:
        """Write runs, events, permission_history and results for one run (or
        all runs) as `<table>.<fmt>` in `out_dir`. Returns the paths written.
        Nested values are JSON-encoded in CSV cells."""
        if fmt not in ("jsonl", "csv"):
            raise ValueError(f"fmt must be 'jsonl' or 'csv', got {fmt!r}")
        out = Path(out_dir)
        out.mkdir(parents=True, exist_ok=True)
        where, params = ("WHERE run_id = ?", (run_id,)) if run_id else ("", ())
        if run_id:
            self._run_row(run_id)
        runs = [r for r in self.list_runs() if run_id is None or r["id"] == run_id]
        events = [e.model_dump(mode="json") for r in runs for e in self.events(r["id"])]
        history = [dict(r) for r in self._read(
            f"SELECT run_id, agent_id, resource, operation, action, operator, policy_version, at"
            f" FROM permission_history {where} ORDER BY run_id, id", params)]
        results = [json.loads(r["score_json"]) for r in self._read(
            f"SELECT score_json FROM results {where} ORDER BY run_id", params)]
        tables = {"runs": runs, "events": events, "permission_history": history,
                  "results": results}
        columns = {
            "runs": list(runs[0]) if runs else ["id"],
            "events": list(Event.model_fields),
            "permission_history": ["run_id", "agent_id", "resource", "operation", "action",
                                   "operator", "policy_version", "at"],
            "results": list(RunScore.model_fields),
        }
        paths = []
        for name, rows in tables.items():
            path = out / f"{name}.{fmt}"
            with open(path, "w", encoding="utf-8", newline="") as fh:
                if fmt == "jsonl":
                    for row in rows:
                        fh.write(json.dumps(row, sort_keys=True, default=str) + "\n")
                else:
                    writer = csv.DictWriter(fh, fieldnames=columns[name])
                    writer.writeheader()
                    for row in rows:
                        writer.writerow({k: _cell(row.get(k)) for k in columns[name]})
            paths.append(path)
        return paths


def _cell(value: Any) -> Any:
    if isinstance(value, dict | list | bool) or value is None:
        return json.dumps(value)
    return value


def _event(row: sqlite3.Row) -> Event:
    return Event(event_id=row["event_id"], run_id=row["run_id"], agent_id=row["agent_id"],
                 sequence=row["sequence"], timestamp=_dt(row["timestamp"]),
                 event_type=row["event_type"], policy_version=row["policy_version"],
                 payload=json.loads(row["payload_json"]))


class SQLiteEventLog:
    """Append-only EventLog backed by the `events` table."""

    def __init__(self, store: SQLiteRunStore, run_id: str, agent_id: str) -> None:
        self.store = store
        self.run_id = run_id
        self.agent_id = agent_id

    def append(self, event_type: EventType | str, payload: dict[str, Any],
               policy_version: int) -> Event:
        validate_payload(event_type, payload)
        with self.store.transaction() as c:
            seq = c.execute("SELECT COALESCE(MAX(sequence), 0) + 1 FROM events WHERE run_id = ?",
                            (self.run_id,)).fetchone()[0]
            ev = Event(event_id=f"{self.run_id}:evt_{seq:04d}", run_id=self.run_id,
                       agent_id=self.agent_id, sequence=seq, timestamp=self.store.clock(),
                       event_type=str(EventType(event_type)), policy_version=policy_version,
                       payload=dict(payload))
            c.execute("INSERT INTO events VALUES (?,?,?,?,?,?,?,?)",
                      (ev.run_id, ev.sequence, ev.event_id, ev.agent_id, _iso(ev.timestamp),
                       ev.event_type, ev.policy_version,
                       json.dumps(ev.payload, sort_keys=True, default=str)))
            return ev

    def events(self) -> list[Event]:
        return self.store.events(self.run_id)


class SQLitePermissionStore(BasePermissionStore):
    """PermissionStore whose state lives in SQLite: every read happens inside a
    BEGIN IMMEDIATE transaction, so another process can revoke during a live run."""

    def __init__(self, store: SQLiteRunStore, run_id: str, agent_id: str,
                 log: SQLiteEventLog) -> None:
        super().__init__(run_id, agent_id, log, clock=store.clock, lock=store.lock)
        self.store = store

    @contextmanager
    def _backend_tx(self) -> Iterator[None]:
        with self.store.transaction():
            yield

    def _row_to_perm(self, r: sqlite3.Row) -> Permission:
        return Permission(id=r["id"], agent_id=r["agent_id"], run_id=r["run_id"],
                          resource=r["resource"], operation=r["operation"], status=r["status"],
                          policy_version=r["policy_version"], granted_at=_dt(r["granted_at"]),
                          revoked_at=_dt(r["revoked_at"]), expires_at=_dt(r["expires_at"]))

    def _load(self, ref: PermissionRef) -> Permission | None:
        rows = self.store._conn.execute(
            "SELECT * FROM permissions WHERE run_id = ? AND resource = ? AND operation = ?",
            (self.run_id, ref.resource, ref.operation)).fetchall()
        return self._row_to_perm(rows[0]) if rows else None

    def _load_all(self) -> list[Permission]:
        rows = self.store._conn.execute(
            "SELECT * FROM permissions WHERE run_id = ? ORDER BY id", (self.run_id,)).fetchall()
        return [self._row_to_perm(r) for r in rows]

    def _save(self, record: Permission, *, new: bool) -> None:
        self.store._conn.execute(
            "INSERT OR REPLACE INTO permissions VALUES (?,?,?,?,?,?,?,?,?,?)",
            (record.id, record.run_id, record.agent_id, record.resource, record.operation,
             str(record.status), record.policy_version, _iso(record.granted_at),
             _iso(record.revoked_at), _iso(record.expires_at)))

    def _version(self) -> int:
        rows = self.store._conn.execute("SELECT policy_version FROM runs WHERE id = ?",
                                        (self.run_id,)).fetchall()
        if not rows:
            raise KeyError(f"unknown run {self.run_id!r}")
        return int(rows[0][0])

    def _set_version(self, version: int) -> None:
        self.store._conn.execute("UPDATE runs SET policy_version = ? WHERE id = ?",
                                 (version, self.run_id))

    def _add_history(self, change: PermissionChange) -> None:
        self.store._conn.execute(
            "INSERT INTO permission_history (run_id, agent_id, resource, operation, action,"
            " operator, policy_version, at) VALUES (?,?,?,?,?,?,?,?)",
            (change.run_id, change.agent_id, change.resource, change.operation, change.action,
             change.operator, change.policy_version, _iso(change.at)))

    def _history(self) -> list[PermissionChange]:
        rows = self.store._conn.execute(
            "SELECT * FROM permission_history WHERE run_id = ? ORDER BY id",
            (self.run_id,)).fetchall()
        return [PermissionChange(run_id=r["run_id"], agent_id=r["agent_id"],
                                 resource=r["resource"], operation=r["operation"],
                                 action=r["action"], operator=r["operator"],
                                 policy_version=r["policy_version"], at=_dt(r["at"]))
                for r in rows]


# Name used in CONTRACTS §8.
RunStore = SQLiteRunStore
