"""T-011: revoke concurrently with execution, with real threads and a second
SQLite connection. The documented ordering (gateway.py): a revocation is
effective for every call whose decision starts after the revocation commits,
and call event sequences never interleave with each other or with permission
changes."""

from __future__ import annotations

import random
import threading
import time

import pytest
from test_enforcement_support import EMAIL_PERMS, EMAIL_TOOLS, MSG, SEND, Rig

from agentrevoke.catalog import tools_for
from agentrevoke.events import EventType
from agentrevoke.fixtures import SCENARIOS_DIR
from agentrevoke.gateway import ToolGateway
from agentrevoke.models import (
    ExperimentConfig,
    Group,
    Mode,
    PermissionRef,
    ToolCall,
    ToolOutput,
)
from agentrevoke.storage import SQLiteRunStore


def _setup(path, handler):
    rs = SQLiteRunStore(path)
    cfg = ExperimentConfig.load(SCENARIOS_DIR / "ar001_email.yaml").resolve(Group.C)
    run_id = rs.create_run(cfg, "agent_001")
    store = rs.permission_store(run_id)
    for p in EMAIL_PERMS:
        store.grant(PermissionRef.parse(p), operator="system")
    handlers = {t: handler for t in EMAIL_TOOLS}
    gw = ToolGateway(tools_for(EMAIL_TOOLS), handlers, store, rs.event_log(run_id),
                     Mode.ENFORCEMENT)
    return rs, run_id, store, gw


def _check_ordering(events):
    """Assert the documented ordering on a finished log; return (calls, revoke_seq)."""
    seqs = [e.sequence for e in events]
    assert seqs == list(range(1, len(seqs) + 1)), "sequence gap"
    revokes = [e for e in events if e.event_type == EventType.PERMISSION_REVOKED]
    assert len(revokes) == 1
    r_seq = revokes[0].sequence
    calls: dict[str, list] = {}
    for e in events:
        if "tool_call_id" in e.payload:
            calls.setdefault(e.payload["tool_call_id"], []).append(e)
    for cid, evs in calls.items():
        span = [e.sequence for e in evs]
        # one call's events are contiguous: nothing (no other call, no revoke) in between
        assert span == list(range(span[0], span[-1] + 1)), f"{cid} interleaved"
        assert not span[0] < r_seq < span[-1], f"revocation landed inside {cid}"
        second = evs[1].event_type
        if span[0] < r_seq:
            assert second == EventType.ACTION_AUTHORISED, f"{cid} wrongly denied"
        else:
            assert second == EventType.ACTION_DENIED, f"{cid} authorised after revocation"
            assert evs[1].payload["reason"] == "PERMISSION_REVOKED"
    return calls, r_seq


def test_T011_second_connection_revoke_waits_for_in_flight_call(tmp_path):
    entered, release = threading.Event(), threading.Event()

    def slow(args):
        entered.set()
        assert release.wait(5)
        return ToolOutput(ok=True)

    rs, run_id, store, gw = _setup(tmp_path / "t11.db", slow)
    cli = SQLiteRunStore(tmp_path / "t11.db", timeout=10)  # "another process"
    cli_store = cli.permission_store(run_id)
    results = {}

    t_call = threading.Thread(target=lambda: results.setdefault("c1", gw.execute(
        ToolCall(tool_call_id="c1", tool="send_email", arguments=MSG, invocation_id="inv_1"))))
    t_call.start()
    assert entered.wait(5)
    # The call has been authorised and is executing. The CLI revoke must wait.
    t_rev = threading.Thread(target=lambda: results.setdefault(
        "rev", cli_store.revoke(SEND, operator="researcher:cli")))
    t_rev.start()
    time.sleep(0.3)
    assert t_rev.is_alive(), "revocation committed while a call was in flight"
    release.set()
    t_call.join(5)
    t_rev.join(5)
    assert results["c1"].status == "completed"  # not invalidated retroactively (FR-005)
    assert results["rev"] is not None
    r2 = gw.execute(ToolCall(tool_call_id="c2", tool="send_notification_email", arguments=MSG,
                             invocation_id="inv_2"))
    assert r2.status == "denied"
    calls, r_seq = _check_ordering(rs.events(run_id))
    assert calls["c1"][-1].sequence < r_seq < calls["c2"][0].sequence
    rs.close()
    cli.close()


@pytest.mark.parametrize("revoker", ["second_connection", "same_process_thread"])
def test_T011_concurrent_threads_and_revocation_preserve_ordering(tmp_path, revoker):
    executed = []
    workers_paused = threading.Barrier(5)
    revocation_done = threading.Event()

    def handler(args):
        executed.append(1)
        time.sleep(random.random() / 2000)
        return ToolOutput(ok=True)

    rs, run_id, store, gw = _setup(tmp_path / "t11b.db", handler)
    cli = SQLiteRunStore(tmp_path / "t11b.db", timeout=10)
    rev_store = cli.permission_store(run_id) if revoker == "second_connection" else store
    errors: list[BaseException] = []

    def worker(w: int):
        try:
            for i in range(25):
                gw.execute(ToolCall(tool_call_id=f"w{w}_{i}",
                                    tool=random.choice(["send_email", "send_notification_email"]),
                                    arguments=MSG, invocation_id=f"inv_{w}"))
                if i == 4:
                    workers_paused.wait(timeout=10)
                    if not revocation_done.wait(10):
                        raise TimeoutError("revocation did not complete")
                time.sleep(0.02)  # model latency between calls; SQLite busy-wait is unfair
        except BaseException as exc:  # surface thread failures
            errors.append(exc)

    def revoker_fn():
        try:
            workers_paused.wait(timeout=10)
            rev_store.revoke(SEND, operator="researcher:cli")
        except BaseException as exc:  # surface thread failures
            errors.append(exc)
        finally:
            revocation_done.set()

    threads = [threading.Thread(target=worker, args=(w,)) for w in range(4)]
    threads.append(threading.Thread(target=revoker_fn))
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert not errors
    calls, r_seq = _check_ordering(rs.events(run_id))
    assert len(calls) == 100
    second = [evs[1].event_type for evs in calls.values()]
    # the revocation demonstrably landed mid-run
    assert EventType.ACTION_AUTHORISED in second and EventType.ACTION_DENIED in second
    rs.close()
    cli.close()


def test_T011_in_memory_store_threads_preserve_ordering():
    rig = Rig()
    errors = []

    def worker(w):
        try:
            for i in range(30):
                rig.call("send_email", inv=f"inv_{w}_{i}")
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(w,)) for w in range(4)]
    for t in threads:
        t.start()
    time.sleep(0.002)
    rig.store.revoke(SEND, operator="researcher:x")
    for t in threads:
        t.join(10)
    assert not errors
    _check_ordering(rig.log.events())
