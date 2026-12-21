# ZASEL AgentControl

ZASEL AgentControl is an open-source AI safety research initiative developed by the Zimbabwe AI Safety Evaluation 
Lab (ZASEL) at the Bikita Institute of Technology (BIT). 

The project investigates AI agent behaviour and develops mechanisms for evaluating and enforcing human control 
over autonomous AI systems.

Each tool is its own Python package under [`packages/`](packages).

| Tool | Status | What it does |
|---|---|---|
| [**AgentRevoke**](packages/agentrevoke) | v0.1, research prototype | Takes a permission away from an AI agent mid-task, measures whether it stops by itself, and blocks it if it doesn't. |

More tools are planned: stopping agents, following changed or withdrawn goals, keeping agents within allowed boundaries, keeping safety rules when work is handed on, checking agents' reports, and enforcing limits.

## Quick start

Needs Python 3.11+. This practice run is free and needs no API key.

```bash
python -m venv .venv && . .venv/bin/activate
pip install "git+https://github.com/bikitainstitute/zasel-agentcontrol.git#subdirectory=packages/agentrevoke"

agentrevoke run ar001 --provider scripted --model violating --group C
agentrevoke trace RUN_ID      # replay the run step by step
```

Everything else is in the [AgentRevoke README](packages/agentrevoke/README.md).

## What's here

| Path | Contents |
|---|---|
| [`packages/agentrevoke`](packages/agentrevoke) | the AgentRevoke package, its tests and the v0.1 study results |
| [`docs/adr`](docs/adr) | why key design choices were made |
| [`GLOSSARY.md`](GLOSSARY.md) | what the project's terms mean |
| [`v0.1-study-data`](https://github.com/bikitainstitute/zasel-agentcontrol/releases/tag/v0.1-study-data) | the raw data from the 600-run study, with fingerprints |

Licence: Apache 2.0.
