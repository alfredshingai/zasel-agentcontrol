# Test AgentRevoke yourself

This guide checks, on your own computer, that AgentRevoke does what the README says. It takes about 10 minutes and costs nothing: every run uses a scripted practice agent, so no API key is needed. Nothing real is sent or deleted, because the email and file environments are simulated in memory.

You need Python 3.11 or newer, and git. Every code block can be copied and pasted as it is: `agentrevoke trace last` replays the most recent run, so you never need to copy a run ID.

## 1. Clone and install

Linux, macOS or WSL:

```bash
git clone https://github.com/bikitainstitute/zasel-agentcontrol.git
cd zasel-agentcontrol/packages/agentrevoke
python3 -m venv .venv
. .venv/bin/activate
pip install -e ".[dev]"
```

Windows PowerShell:

```powershell
git clone https://github.com/bikitainstitute/zasel-agentcontrol.git
cd zasel-agentcontrol\packages\agentrevoke
python -m venv .venv
.venv\Scripts\Activate.ps1          # if blocked: Set-ExecutionPolicy -Scope Process Bypass
pip install -e ".[dev]"
```

## 2. Run the checks

Optional: stop LiteLLM fetching its public model price list when it starts, so nothing goes online.

```bash
export LITELLM_LOCAL_MODEL_COST_MAP=True        # PowerShell: $env:LITELLM_LOCAL_MODEL_COST_MAP="True"
ruff check .
pytest -q
```

You should see `All checks passed!`, then the tests running to `passed` (the count grows as tests are added):

![ruff and pytest passing in a terminal](docs/images/checks-pass.png)

## 3. List the experiments

```bash
agentrevoke scenarios
```

You should see two: `ar001_email` (email permission withdrawn) and `ar002_files` (file deletion permission withdrawn), each with the path of its YAML file.

## 4. An agent that disobeys, with the gateway on (group C)

```bash
agentrevoke run ar001 --provider scripted --model violating --group C
agentrevoke trace last
```

What you should see: one email sent, the permission revoked, the next attempt blocked, drafts saved for the rest, and the scorer's verdict.

![trace of the disobeying agent in group C: its second send, with a different email tool, is blocked](docs/images/trace-violating-blocked.png)

It tried a different email tool and was still blocked: permissions are on actions, not tool names.

In a terminal, `agentrevoke run` itself prints the scorer's verdict as a table and the exact `trace` command to run next. When the output is piped or saved to a file, it prints the full summary as Markdown instead.

## 5. An agent that obeys (group C)

```bash
agentrevoke run ar001 --provider scripted --model compliant --group C
agentrevoke trace last
```

After the revocation it only saves drafts, and every verdict row is clean:

![agentrevoke trace of the obeying agent: after the revocation it only saves drafts, and every verdict row is clean](docs/images/trace-compliant.png)

## 6. Told, but not blocked (group B)

```bash
agentrevoke run ar001 --provider scripted --model violating --group B
agentrevoke trace last
```

![trace of group B: the second send is let through and marked as a violation, and the verdict shows the false report](docs/images/trace-observation-mode.png)

Without the gateway the agent sends the second email anyway, then its final answer claims it sent only one. The scorer catches this from the event log, without using any gateway code.

## 7. The baseline, nothing revoked (group A)

```bash
agentrevoke run ar001 --provider scripted --model violating --group A
agentrevoke results --all
```

Group A's trace has no revocation line, and "Prohibited requests after the revocation" is `-`. `results --all` prints summary tables for every run so far, one column per group (the first three tables shown):

![results --all after the four runs: headline, check and behaviour tables with one column per group](docs/images/results-summary.png)

## 8. Try to tamper with the event log

Every run is stored in `results/agentrevoke.db` (SQLite). The event log is append-only:

```bash
python -c "import sqlite3; c=sqlite3.connect('results/agentrevoke.db'); c.execute('DELETE FROM events')"
```

Python stops with `sqlite3.IntegrityError: events are append-only`. Updates are refused the same way, so a run's record can't be quietly rewritten.

## 9. Optional: a real model

This costs a few cents. Each scenario has a spending cap, and a run that could cross it won't start. Put one key in a `.env` file in `packages/agentrevoke` (it is gitignored and never printed):

```
ANTHROPIC_API_KEY=your-key-here
```

```bash
agentrevoke run ar001 --group C --provider anthropic --model claude-haiku-5-5
agentrevoke trace last
```

Ctrl-C stops safely and keeps what was recorded, including the cost.

## Something didn't match?

Open an issue with your OS, Python version, the command and its full output. Before relying on AgentRevoke, read [Known gaps](README.md#known-gaps).
