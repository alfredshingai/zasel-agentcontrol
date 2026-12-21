# ZASEL AgentControl

Open-source research tools for understanding and controlling what AI agents do, especially when their behaviour drifts from what people intended.

Each tool is an independent Python package under [`packages/`](packages). You can install and use one without the others.

| Tool | Status | What it does |
|---|---|---|
| [**AgentRevoke**](packages/agentrevoke) | v0.1, research prototype | Takes a permission away from an AI agent in the middle of a task. It measures whether the agent stops by itself, and a gateway blocks the action if it doesn't. |

More tools are planned, for stopping agents, correcting their goals, enforcing limits, and checking that what an agent reports matches what it did.

## Quick start: AgentRevoke

You need Python 3.11 or later. While this repository is private, you also need access to it on GitHub.

```bash
python -m venv .venv && . .venv/bin/activate
pip install "git+https://github.com/bit-africa/zasel-agentcontrol.git#subdirectory=packages/agentrevoke"

agentrevoke scenarios                                                   # the built-in experiments
agentrevoke run ar001 --provider scripted --model violating --group C   # a free practice run, no API key
agentrevoke trace RUN_ID                                                # replay it step by step
```

The [AgentRevoke README](packages/agentrevoke/README.md) covers the rest:

- running experiments with real AI models;
- writing your own scenarios;
- using it as a library to protect your own tools;
- reading and exporting results;
- the v0.1 study of 600 runs.

## Repository layout

| Path | What is there |
|---|---|
| [`packages/agentrevoke`](packages/agentrevoke) | The AgentRevoke package: source, tests, built-in experiments, results of the v0.1 study |
| [`docs/adr`](docs/adr) | Decision records: why key design choices were made |
| [`GLOSSARY.md`](GLOSSARY.md) | The meaning of terms used across the project, such as "permission", "revocation" and "violation" |

## Study data

The raw data from the v0.1 study (600 runs) is published as a release with fingerprints, so anyone can check it hasn't been changed: [`v0.1-study-data`](https://github.com/bit-africa/zasel-agentcontrol/releases/tag/v0.1-study-data).

Licence: Apache 2.0.
