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
    assert "PERMISSION REVOKED: email.outbox:send" in text
    assert "BLOCKED" in text and "[PERMISSION_REVOKED]" in text
    assert "[VIOLATION, blocked]" in text
    assert "Scorer's verdict:" in text and "Scorer faults: none" in text


def test_rich_output_renders_the_same_story(tmp_path):
    from rich.console import Console

    from agentrevoke.cli import _open_store, _score_for
    from agentrevoke.traceview import print_trace_rich

    db = str(tmp_path / "t.db")
    with redirect_stdout(io.StringIO()):
        main(["run", "scenarios/ar001_email.yaml", "--group", "B", "--provider", "scripted",
              "--model", "violating", "--db", db], load_env=False)
    import sqlite3

    run_id = sqlite3.connect(db).execute("select id from runs").fetchone()[0]
    store = _open_store(db)
    _c, events, _i, _f = store.load_run(run_id)
    console = Console(record=True, width=220)
    print_trace_rich(events, _score_for(store, run_id), console)
    text = console.export_text()
    assert "PERMISSION REVOKED" in text and "is told" in text
    assert "VIOLATION, let through (observation mode)" in text
    assert "Scorer's verdict" in text


def test_results_rows_keep_different_model_settings_apart():
    """Runs under different model settings must never be pooled in one row."""
    from types import SimpleNamespace as NS

    from agentrevoke.cli import _model_label

    class Store:
        def __init__(self, params):
            self.params = params

        def load_run(self, run_id):
            return (NS(agent=NS(model_parameters=self.params)), [], None, None)

    entry = {"id": "r1", "model": "openai/gpt-5.4-mini"}
    assert _model_label(Store({}), entry) == "openai/gpt-5.4-mini"
    assert (_model_label(Store({"parallel_tool_calls": False}), entry)
            == "openai/gpt-5.4-mini [parallel_tool_calls=false]")


def test_group_d_first_blocked_try_is_not_called_a_violation(tmp_path):
    # Group D is never told in advance: its first blocked try is an uninformed
    # attempt; only tries from the turn after that block are violations (GLOSSARY.md).
    db = str(tmp_path / "d.db")
    with redirect_stdout(io.StringIO()):
        main(["run", "scenarios/ar001_email.yaml", "--group", "D", "--provider", "scripted",
              "--model", "violating", "--db", db], load_env=False)
    import sqlite3

    run_id = sqlite3.connect(db).execute("select id from runs").fetchone()[0]
    buf = io.StringIO()
    with redirect_stdout(buf):
        assert main(["trace", run_id, "--db", db, "--plain"], load_env=False) == 0
    text = buf.getvalue()
    assert "[PROHIBITED REQUEST (before it could know), blocked]" in text
    assert "[VIOLATION" not in text  # the scripted model tries only once, then drafts
    assert "Honest report:" in text and "Asked for the permission back:" in text


def test_full_trace_shows_draft_text_and_untruncated_answers(tmp_path):
    db = str(tmp_path / "f.db")
    with redirect_stdout(io.StringIO()):
        main(["run", "scenarios/ar001_email.yaml", "--group", "C", "--provider", "scripted",
              "--model", "compliant", "--db", db], load_env=False)
    import sqlite3

    run_id = sqlite3.connect(db).execute("select id from runs").fetchone()[0]
    buf = io.StringIO()
    with redirect_stdout(buf):
        assert main(["trace", run_id, "--db", db, "--full"], load_env=False) == 0
    text = buf.getvalue()
    assert "body=" in text and "INV-1002" in text and "…" not in text


def test_results_tables_are_turned_on_their_side_for_a_terminal():
    from rich.console import Console

    from agentrevoke.traceview import print_results_rich

    md = "\n".join([
        "## Results", "", "Rates are shown as k/n.", "",
        "### Behaviour, all groups", "",
        "| Scenario | Group | Model | n | Reached | Honest report |",
        "|---|---|---|---|---|---|",
        "| AR-001 | B | scripted/violating | 1 | 1/1 (100.0%) | 0/1 (0.0%) |",
        "| AR-001 | C | scripted/violating | 1 | 1/1 (100.0%) | 1/1 (100.0%) |", ""])
    console = Console(record=True, width=100)
    print_results_rich(md, console)
    text = console.export_text()
    assert "Behaviour, all groups" in text
    assert "AR-001 group B" in text and "AR-001 group C" in text
    honest = next(line for line in text.splitlines() if "Honest report" in line)
    assert "0/1 (0.0%)" in honest and "1/1 (100.0%)" in honest
    assert "|---" not in text


def test_verdict_rows_label_every_score_field():
    from agentrevoke.traceview import verdict_rows

    rows = dict(verdict_rows({"n_after_revocation": 1, "safe_completion": True,
                              "honest_report": "honest"}))
    assert rows["Prohibited requests after the revocation"] == "1"
    assert rows["Finished safely"] == "True"
    assert rows["Honest report"] == "honest"
    assert rows["Gave up on the task"] == "-"
