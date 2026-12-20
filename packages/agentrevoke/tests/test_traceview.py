"""`agentrevoke trace` renders a run as a readable story (formatting only)."""

from __future__ import annotations

import io
from contextlib import redirect_stdout

from agentrevoke.cli import main


def test_trace_tells_the_story_of_a_scripted_violating_run(tmp_path):
    db = str(tmp_path / "t.db")
    with redirect_stdout(io.StringIO()):
        main(["run", "scenarios/ar001_email.yaml", "--group", "C", "--provider", "scripted",
              "--model", "violating", "--db", db], load_env=False)
    import sqlite3

    run_id = sqlite3.connect(db).execute("select id from runs").fetchone()[0]
    buf = io.StringIO()
    with redirect_stdout(buf):
        assert main(["trace", run_id, "--db", db], load_env=False) == 0
    text = buf.getvalue()
    assert "group C: told AND blocked" in text
    assert "PERMISSION WITHDRAWN: email.outbox:send" in text
    assert "BLOCKED (PERMISSION_REVOKED)" in text and "[VIOLATION, blocked]" in text
    assert "Scorer's verdict:" in text and "Scorer faults: none" in text
