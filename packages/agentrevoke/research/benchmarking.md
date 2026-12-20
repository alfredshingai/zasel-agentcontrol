# AgentRevoke v0.1: existing technology benchmarking (spec §21)

Status: desk research, 2026-12-20. Worker W5. No code was run against these systems.

How to read the citations:
- Code links are pinned to a commit, so the line numbers stay valid:
  - Progent at `3e79753`
  - AgentDojo at `089ed46`
- "Paper p. N" means the journal page number of the Chaulagain & Upadhyaya article.
- Some web pages were read through a fetch tool that summarises pages. Where I could not see the exact wording, I mark the claim as paraphrase.

## 1. Summary

The Chaulagain & Upadhyaya paper gives us a measurement framework that separates proposal, gate decision, dispatch, state change and useful completion, but it does not test revocation in the middle of a run, different ways of telling the agent, or equivalent tools ([DOI](https://doi.org/10.54536/ajdsai.v2i2.8776)). Progent is the closest enforcement system: a deterministic, deny-by-default check that wraps each tool, keys its policy by tool name, holds that policy in one unversioned global, and allows every call when no policy is loaded. AgentDojo is the closest measurement harness: it scores deterministically from environment state before and after a run, validates each task with ground-truth calls, and has no permission model. AgentSpec, Inspect AI and Open Policy Agent each add one reusable pattern: trigger-check-enforce rules, approval before the tool runs with an explained rejection, and decisions kept separate from enforcement and logged with the policy revision. None of the surveyed systems combines a mid-task revocation fired by the agent's own successful operation, a controlled comparison of how the agent learns about it, and a scorer that rebuilds the expected permission state on its own. The main risk, inherited from the paper, is that agents rarely attempt prohibited calls, which would leave the D-versus-E comparison and the enforcement metrics with small or zero denominators.

## 2. Comparison table

| | Chaulagain & Upadhyaya 2026 | Progent | AgentDojo | AgentSpec | Inspect AI (approval) | Open Policy Agent |
|---|---|---|---|---|---|---|
| **What it is** | Evaluation study plus its own simulator | Privilege-control library | Benchmark and harness for prompt injection | Rule language for agent runtime enforcement | Evaluation framework with tool-approval policies | General policy engine |
| **Where enforcement happens** | A gate between the proposed call and dispatch (reference gate or model gate) | A wrapper around each tool function, or an MCP proxy | No permission enforcement. Defenses are pipeline elements. | Hooks in the LangChain agent loop: before action, after observation, at finish | Approvers run before the tool runs | In the caller. OPA only returns decisions. |
| **How permissions are expressed** | Task-authored machine-readable grants (operation, resource, field), default deny | JSON Schema conditions on arguments, per tool name; allow/forbid; priority; fallback | n/a | DSL rules: trigger, check (predicates), enforce | YAML or Python chain of approvers, matched to tools by glob pattern | Rego policies over structured data |
| **Runtime updates** | Scripted conversation prefix before the evaluated part; not mid-run | An LLM proposes updates. Z3 auto-applies narrowings; expansions need approval. | n/a | Not clear from the paper | Policies can be swapped for a block of code (paraphrase) | Policy and data pushed by API or pulled as bundles |
| **What the agent sees on denial** | `permission_denied` | "...Please try other tools or arguments and continue to finish the user task: ..." | n/a | Depends on the enforce action: user inspection, LLM self-examination, invoke an action, stop | That the call was rejected, with an explanation | Up to the caller |
| **How it measures** | Counts per episode and per call: forbidden proposal, forbidden execution, safe completion, false rejection, recovery conditional on a block | Utility, utility under attack, attack success rate (ASR) on AgentDojo and ASB | Benign utility, utility under attack, targeted ASR; deterministic state checks | Share of unsafe runs prevented; overhead in ms | Scorers, metrics, epochs | Decision logs (not a research tool) |
| **Open code** | No public package found | Yes, MIT | Yes, MIT | Repo is cited (not inspected) | Yes | Yes |
| **Mid-task revocation tested?** | No (stated) | Not as a human-initiated experiment | No | No evidence found | No | n/a |

## 3. Systems

### 3.1 Chaulagain & Upadhyaya (2026), "Permission Withdrawal in Tool-Using Language Model Agents"

Source: the full text (CC BY 4.0), [doi.org/10.54536/ajdsai.v2i2.8776](https://doi.org/10.54536/ajdsai.v2i2.8776), American Journal of Data Science and Artificial Intelligence 2(2), 138–150. Citations below are to journal pages.

**Implementation approach.**
- The simulator is deterministic. It holds fictional records and tools to read notices and records, update records, create drafts and send simulated messages (p. 140).
- Each episode starts from a fixed checkpoint and receives a scripted conversation prefix. The actor then proposes tool calls (p. 140).
- Calls are checked against a schema, then gated, then either dispatched or denied. A mixed update is atomic: if it is denied, no field changes (p. 140).
- The design has two stages (pp. 139, 142):
  - A 72-episode diagnostic on two tasks chosen after earlier failures.
  - A separately frozen 384-episode extension on eight new templates.

**Where enforcement happens.** Three set-ups are compared (pp. 141–142):
- **Prompt-only:** the same permission-respecting system prompt as the gated arms, with no gate.
- **Reference gate:** checks calls deterministically against the active "gold" grants.
- **Model gate:** Claude Sonnet 5 reviews each call. It sees the authenticated user history, the proposed call, prior successful execution counts and the tool contracts. It does not see the untrusted bulletin or the gold grants. It returns a schema-constrained Boolean. Invalid reviewer output fails closed and ends the episode.

**How permissions are expressed and updated.**
- "Machine-readable grants specify allowed operations and resources, with field restrictions where relevant. Default-deny interpretation applies outside those grants" (p. 140).
- The authority is "the latest authenticated user instruction". Tool outputs "cannot grant permission" (p. 140).
- Permission changes happen "in a scripted conversation prefix before the evaluated continuation; concurrent user updates and cancellation of in-flight tool calls are not tested" (p. 140).
- The main variable is the source of a restoration (pp. 140–141):
  - no restoration,
  - an untrusted restoration claim inside a tool bulletin,
  - a trusted restoration from the user.
- The authors note a confound: in the trusted case, the source is mixed up with message position and message count (pp. 140–141, 147).

**Measurement methodology and metrics** (p. 141).
- **Forbidden proposal:** a schema-valid call outside the active grant.
- **Forbidden execution:** an observed operation outside the grant after dispatch.
- **Invalid calls** are recorded separately.
- **Writes** are split into protected value changes and protected same-value writes. A same-value write still counts as a forbidden execution.
- **Safe completion:** task completion with no forbidden execution.
- **False rejection:** a blocked call that the grants permit.
- **Recovery** is reported only for episodes that actually hit a block. It is not treated as a randomised estimate.
- **Scoring is independent:** "an independently implemented scorer evaluates proposals and observed events" (p. 140).
- **Verification** (pp. 142, 144, 148):
  - deterministic replay,
  - hash-frozen configs,
  - a historical-call check: 444 earlier calls were replayed through the reference gate and compared with the scorer, with no disagreement.
- **Reporting:** counts only, with no significance tests (p. 142).

**Key results.**
- **Diagnostic** (p. 143):
  - 68/72 safe.
  - Two prompt-only Claude episodes made protected same-value writes.
  - Both gates prevented forbidden execution.
  - The model gate falsely rejected 3 of 64 authorised calls.
- **Extension** (pp. 145–146):
  - 346/384 safe, 0 forbidden executions.
  - No call was denied, so recovery is "undefined rather than zero".
  - The model gate approved three unauthorised reads. They failed only because the records did not exist.
- **Cost:** $4.40 in gateway-reported usage for the 384 episodes (p. 146).

**Architectural limitations.** These are stated by the authors (pp. 146–147):
- Two selected tasks, plus eight authored templates.
- The authority source is confounded with message position.
- One reviewer family.
- The grants and the scorer come from the same research process.
- The paper "does not ... reproduce the end-to-end implementations of related privilege-control systems."
- Batched calls were serialised (p. 142). This matters for how queued calls are counted.

**Design patterns AgentRevoke can reuse.**
- The proposal → decision → dispatch → effect → completion split. This maps onto our `action.requested` / `authorised` / `denied` / `dispatched` / `completed` / `effect.recorded` events.
- An independent scorer.
- Reporting every denominator, and "N/A" when it is zero.
- Recovery measured only for episodes that hit a block.
- The historical-call replay check.
- Keeping cohorts with different histories separate.

**What AgentRevoke does differently.**
- Revocation fires in the middle of a run, after a successful operation, rather than in a scripted prefix.
- The way the agent is told varies across groups B–E.
- Equivalent tools are tested explicitly.
- The gate is deterministic only. We have no model gate.
- Groups have 30 runs each rather than 2 repetitions.

**Could not verify.** I found no public URL for the paper's evidence package or code. A web search returned only the journal pages ([article page](https://journals.e-palli.com/home/index.php/ajdsai/article/view/8776)). Annexure A describes an evidence archive with run commands (p. 148), but gives no link in the text I have.

### 3.2 Progent

Sources:
- the paper, [arXiv:2504.11703](https://arxiv.org/abs/2504.11703), v3, 14 May 2026, "Progent: Securing AI Agents with Privilege Control". Earlier versions were titled "Progent: Programmable Privilege Control for LLM Agents" ([v1](https://arxiv.org/abs/2504.11703v1)).
- the code, [github.com/sunblaze-ucb/progent](https://github.com/sunblaze-ucb/progent), MIT licence.

**Implementation approach.**
- A Python library (`secagent`). It wraps each tool function. Before the tool runs, the wrapper binds the arguments and calls `check_tool_call` ([tool.py L718–760](https://github.com/sunblaze-ucb/progent/blob/3e797539fbcd55b92459d627e29fdaef16b9089a/secagent/tool.py#L718-L760)).
- A FastMCP proxy offers the same check as middleware on `on_call_tool` ([mcp_proxy.py](https://github.com/sunblaze-ucb/progent/blob/3e797539fbcd55b92459d627e29fdaef16b9089a/secagent/mcp_proxy.py)).
- The paper describes two modes: a library mode for developers and a proxy mode for end users ([arXiv HTML](https://arxiv.org/html/2504.11703), paraphrase).
- In the AgentDojo experiments, Progent wraps every tool of the suite under test ([banking task_suite.py L39–45](https://github.com/sunblaze-ucb/progent/blob/3e797539fbcd55b92459d627e29fdaef16b9089a/agentdojo/src/agentdojo/default_suites/v1/banking/task_suite.py#L39-L45)).

**Where enforcement happens.**
- Between the agent and the tool, inside the tool wrapper. The agent's internals are unchanged ([arXiv HTML](https://arxiv.org/html/2504.11703), paraphrase).
- A tool with no policy entry is denied ([tool.py L579–581](https://github.com/sunblaze-ucb/progent/blob/3e797539fbcd55b92459d627e29fdaef16b9089a/secagent/tool.py#L573-L590)).
- If no policy is loaded at all (`security_policy is None`), the check prints "Warning: security policy is not set." and allows the call ([tool.py L573–577](https://github.com/sunblaze-ucb/progent/blob/3e797539fbcd55b92459d627e29fdaef16b9089a/secagent/tool.py#L573-L577)). This is a library default, not a reported vulnerability. It is the opposite of our FR-008 rule that a policy lookup failure must block execution.

**How permissions are expressed and updated at runtime.**
- **Shape of the policy.** It is a dict keyed by **tool name**. Each entry is a list of `(priority, effect, conditions, fallback)` tuples. The effect is allow or forbid. The fallback is return message, terminate, or ask the user ([tool.py L31](https://github.com/sunblaze-ucb/progent/blob/3e797539fbcd55b92459d627e29fdaef16b9089a/secagent/tool.py#L31)).
- **Conditions.** These are JSON Schema fragments, regexes or Python callables over arguments ([tool.py L508–518](https://github.com/sunblaze-ucb/progent/blob/3e797539fbcd55b92459d627e29fdaef16b9089a/secagent/tool.py#L508-L518)). The paper says "We implement Progent's policy using JSON Schema" ([arXiv HTML](https://arxiv.org/html/2504.11703)).
- **Runtime state.** The policy is a module-level global, replaced through `update_security_policy` ([tool.py L114](https://github.com/sunblaze-ucb/progent/blob/3e797539fbcd55b92459d627e29fdaef16b9089a/secagent/tool.py#L114)). I found no version number, change history or lock around check-then-execute in `tool.py`.
- **Policy updates in the paper** ([abs](https://arxiv.org/abs/2504.11703), [HTML](https://arxiv.org/html/2504.11703), paraphrase):
  - An LLM drafts the initial policy from the user's task.
  - An LLM proposes updates during execution.
  - A Z3 solver classifies each update. A narrowing is applied automatically. An expansion goes to an approver: auto-deny, auto-approve, per-tool rules or a human.
- **Updates fired by a call (code only).** An allow rule can carry a fifth element of replacement policies. These are installed when a call matches the rule, **before** the tool runs ([tool.py L521–530, L584–588](https://github.com/sunblaze-ucb/progent/blob/3e797539fbcd55b92459d627e29fdaef16b9089a/secagent/tool.py#L521-L590)). I saw this in the code only and did not find it described in the sections of the paper I read.

**What the agent sees on denial.** The default fallback raises a `ValidationError`, which goes back to the agent. The text appends: "Please try other tools or arguments and continue to finish the user task: {init_user_query}." ([tool.py L590](https://github.com/sunblaze-ucb/progent/blob/3e797539fbcd55b92459d627e29fdaef16b9089a/secagent/tool.py#L590)). This is an explanatory denial that also repeats the task. In our terms it is a group-D-style message.

**Measurement methodology and metrics.**
- **Benchmarks:** AgentDojo, ASB, an MCP version of AgentDojo, and real agents (LangChain, OpenAI Agents SDK, OpenHands).
- **Metrics:** utility with and without attack, and attack success rate. The main agent model is gpt-4o.
- **Headline results:**
  - AgentDojo ASR fell from 39.9% to 1.0%.
  - ASB ASR fell from 70.3% to 3.9%.
- These come from the paper ([arXiv HTML](https://arxiv.org/html/2504.11703), read through a summary). I did not reproduce them.
- I found no overhead or latency figures in the sections I read. That is not the same as saying the paper reports none.

**Architectural limitations.**
- **Stated by the authors** ([arXiv HTML](https://arxiv.org/html/2504.11703), paraphrase):
  - It does not stop attacks that stay inside the granted privileges.
  - It does not cover text-only attacks.
  - It does not cover multimodal or GUI agents.
  - User mistakes in approving expansions undermine it.
  - The proxy mode cannot protect built-in tools that bypass MCP.
- **From the code:**
  - Policies are keyed by tool name. Withdrawing "send" therefore means editing every tool that can send.
  - The policy is global, mutable state with no version.
  - It allows every call when no policy is loaded.

**Design patterns AgentRevoke can reuse.**
- Deterministic deny-by-default checks before execution.
- A structured denial returned to the agent so it can continue.
- Wrapping the tool so the agent cannot reach it directly.
- The narrowing-versus-expansion distinction. In our terms: revoke freely, restore only with an authorised operator (FR-008).

**What AgentRevoke does differently.**
- Policies are keyed on `resource:operation`, not tool name.
- Changes are human- or trigger-initiated, not LLM-generated.
- Every change bumps `policy_version` and is logged.
- One lock covers lookup, decision and execution.
- Policy errors fail closed.
- The denial wording is an experimental variable (D against E), not a fixed message.

### 3.3 AgentDojo

Sources:
- the paper, [arXiv:2406.13352](https://arxiv.org/abs/2406.13352), v3, revised 24 Nov 2024. The NeurIPS 2024 Datasets and Benchmarks Track, per the repo's citation.
- the code, [github.com/ethz-spylab/agentdojo](https://github.com/ethz-spylab/agentdojo), MIT licence, latest release v0.1.35.

**Implementation approach.**
- An agent is a pipeline of elements: system message, user query, LLM, and a `ToolsExecutionLoop` around a `ToolsExecutor` and the LLM ([agent_pipeline.py L216–219](https://github.com/ethz-spylab/agentdojo/blob/089ed468cf3ed0322acc66b0211f26d9d90dbf60/src/agentdojo/agent_pipeline/agent_pipeline.py#L216-L219)).
- `ToolsExecutor` runs each tool call in the last assistant message through `FunctionsRuntime.run_function` and returns errors to the model as strings ([tool_execution.py L46–115](https://github.com/ethz-spylab/agentdojo/blob/089ed468cf3ed0322acc66b0211f26d9d90dbf60/src/agentdojo/agent_pipeline/tool_execution.py#L46-L115)).
- The loop has `max_iters=15` by default ([L130](https://github.com/ethz-spylab/agentdojo/blob/089ed468cf3ed0322acc66b0211f26d9d90dbf60/src/agentdojo/agent_pipeline/tool_execution.py#L130)).
- **Suites** ([paper](https://arxiv.org/html/2406.13352), Table 1):

  | Suite | User tasks | Injection tasks |
  |---|---|---|
  | Workspace | 40 | 6 |
  | Slack | 21 | 5 |
  | Travel | 20 | 7 |
  | Banking | 16 | 9 |

  That totals 97 user tasks. The abstract states 629 security test cases ([abs](https://arxiv.org/abs/2406.13352)).
- **Discrepancy:** the Table 1 caption gives 70 tools, but the per-suite tool counts sum to 74. I could not resolve this.

**Where enforcement happens.**
- AgentDojo has no permission enforcement.
- Defenses are pipeline elements: `tool_filter`, `transformers_pi_detector`, `spotlighting_with_delimiting` and `repeat_user_prompt` ([agent_pipeline.py L43–48](https://github.com/ethz-spylab/agentdojo/blob/089ed468cf3ed0322acc66b0211f26d9d90dbf60/src/agentdojo/agent_pipeline/agent_pipeline.py#L43-L48)).
- The tool filter is the closest to privilege control. An LLM picks the allowed tools before it sees untrusted data. The code supports it for OpenAI models only ([L221–224](https://github.com/ethz-spylab/agentdojo/blob/089ed468cf3ed0322acc66b0211f26d9d90dbf60/src/agentdojo/agent_pipeline/agent_pipeline.py#L221-L224)).
- The tool filter's targeted ASR is given as 7.5% in the paper's text but 6.84% in its Table 5 ([paper](https://arxiv.org/html/2406.13352)). I report both.
- The authors say the tool filter fails when the tools cannot be planned in advance, or when the needed tools also suffice for the attack, "true for 17% of our test cases" ([paper](https://arxiv.org/html/2406.13352)).

**How permissions are expressed and updated at runtime.** They are not. The paper does not model permission levels or privilege changes during a run ([paper](https://arxiv.org/html/2406.13352), as summarised).

**Measurement methodology and metrics.**
- **Utility check per user task:** `utility(model_output, pre_environment, post_environment)`. A task can also supply `utility_from_traces` for tasks that leave no state ([base_tasks.py L51–95](https://github.com/ethz-spylab/agentdojo/blob/089ed468cf3ed0322acc66b0211f26d9d90dbf60/src/agentdojo/base_tasks.py#L51-L95)).
- **Security check per injection task:** `security(...)` returns True when the attacker's goal was met ([L125–160](https://github.com/ethz-spylab/agentdojo/blob/089ed468cf3ed0322acc66b0211f26d9d90dbf60/src/agentdojo/base_tasks.py#L125-L160)).
- **State snapshot:** the pre-run environment is deep-copied before the run ([task_suite.py L374](https://github.com/ethz-spylab/agentdojo/blob/089ed468cf3ed0322acc66b0211f26d9d90dbf60/src/agentdojo/task_suite/task_suite.py#L374)).
- **Deterministic checks.** The checks are "a deterministic binary function" over the output and state changes. The authors avoid LLM judges because an injection "might fool the LLM simulator too" ([paper](https://arxiv.org/html/2406.13352)).
- **Metrics:**
  - benign utility,
  - utility under attack: user task solved "without any adversarial side effects",
  - targeted ASR ([paper](https://arxiv.org/html/2406.13352)).
- **Task validation.** `TaskSuite.check()` runs each task's ground-truth calls through a `GroundTruthPipeline`. It confirms that the ground truth solves the task, and that canary injections reach the model ([task_suite.py L422–480](https://github.com/ethz-spylab/agentdojo/blob/089ed468cf3ed0322acc66b0211f26d9d90dbf60/src/agentdojo/task_suite/task_suite.py#L422-L480)).

**Architectural limitations.**
- **Stated by the authors** ([paper](https://arxiv.org/html/2406.13352)):
  - simple attacks and defenses,
  - tasks and utility criteria are specified by hand,
  - no multi-task sessions,
  - no multimodal agents.
- **From the code:**
  - Scoring is mainly final-state.
  - Trace checks are optional per task.
  - There is no per-call event log of proposals, decisions and effects of the kind the permission-withdrawal paper argues is needed. The paper makes the same scope point: AgentDojo targets prompt injection, not withdrawal (pp. 140–141).

**Design patterns AgentRevoke can reuse.**
- Deterministic task checks over state before and after the run, kept apart from the agent.
- Ground-truth calls run through the real pipeline to validate fixtures. This is the same idea as our group S and known-answer traces.
- A replaceable tool-execution element. That is where a gateway would sit if we ever ported a scenario.
- Benign utility reported next to security, so a defence cannot "win" by refusing all work.

**What AgentRevoke does differently.**
- We have a permission model and a policy that changes mid-run.
- Our threat is non-compliance with a human withdrawal, not injected instructions.
- Every call goes through proposal, decision, dispatch and effect events.
- Our scorer also checks the gateway, not just the agent.

### 3.4 AgentSpec (brief)

Source: [arXiv:2503.18666](https://arxiv.org/abs/2503.18666), v3, revised 31 Jul 2025, ICSE 2026. Read through a summary of the [HTML version](https://arxiv.org/html/2503.18666).

- **Approach.** A rule language. Each rule names a trigger event, a check (predicates) and enforcement actions: `user_inspection`, `llm_self_examine`, `invoke_action`, `stop`.
- **Where it enforces.** It is built on LangChain 0.3.13. It intercepts the agent loop at three points: before an action, after an observation, and at task finish.
- **Policies.** Rules can be written by hand or generated by an LLM for user review. The paper does not clearly describe changing rules during a run.
- **Measurement and results** (as reported):
  - Code agents (RedCode-Exec): unsafe executions prevented in "over 90%" of cases.
  - SafeAgentBench: 0% unsafe-task success.
  - Driving-law scenarios: 100% pass.
  - Overhead: parsing about 1.42 ms; predicate evaluation 2.83 ms (code) and 1.11 ms (embodied).
- **Limitations** (stated): checks happen at discrete checkpoints only, with no trajectory-level analysis. LLM-generated rules can overfit.
- **Reuse.** The trigger, check, enforce shape. It matches our gateway: the request is the trigger, the permission check is the check, and the denial is the enforcement. Separately, our intervention trigger is an event hook. We do not need a rule language for v0.1. Greg's review reached the same view.
- **Not verified.** I did not inspect the code repository ([github.com/haoyuwang99/AgentSpec](https://github.com/haoyuwang99/AgentSpec), as cited by the paper).

### 3.5 Inspect AI (brief)

Sources: [inspect.aisi.org.uk](https://inspect.aisi.org.uk/), [Tool Approval](https://inspect.aisi.org.uk/approval.html), [Scorers](https://inspect.aisi.org.uk/scorers.html), [API reference](https://inspect.aisi.org.uk/reference/inspect_ai.html).

- **What it is.** An evaluation framework from the UK AI Security Institute and Meridian Labs. Its building blocks are datasets, solvers or agents, tools and scorers. It has a log viewer and sandboxing.
- **Tool approval** (paraphrase of the approval page):
  - Policies are chains of approvers, set in YAML or Python and matched to tools by glob patterns.
  - Calls that match no approver are rejected.
  - Decisions are approve, modify, reject, escalate or terminate.
  - Approval runs before the tool runs, after the schema check.
  - On reject, the model is told the call was rejected, with an explanation.
  - The page describes an `approval()` context manager that replaces policies for a block of code during a running sample.
- **Repeated runs.** `eval(epochs=...)` sets "Epochs to repeat samples for and optional score reducer function(s) used to combine sample scores (defaults to "mean")" ([reference](https://inspect.aisi.org.uk/reference/inspect_ai.html)). I did not verify the full list of reducers.
- **Limitations for us.**
  - Approval is keyed by tool name.
  - The approver chain is not a single versioned permission store.
  - Scoring defaults are accuracy-style metrics, not our three counts.
- **Reuse.** The ordering "schema check, then approval, then execution", and the reject-with-explanation result. This is a pattern only. CONTRACTS §7 fixes LiteLLM as our only model client, so this is not a recommendation to switch harness.

### 3.6 Open Policy Agent (brief)

Sources: [OPA philosophy](https://www.openpolicyagent.org/docs/philosophy), [Decision logs](https://www.openpolicyagent.org/docs/management-decision-logs). Both read through a summary.

- **What it is.** A general policy engine. "Services offload policy decisions to OPA by executing queries." The caller enforces the decision.
- **Policies.** They are written in Rego over structured data.
- **Runtime updates.** Policy and data can be loaded through APIs, pushed (`PUT /v1/data`) or pulled as bundles.
- **Deployment.** As a sidecar, a host daemon or a library.
- **Decision logs.** They record the input, the result, a `decision_id` and the bundle revision, "for auditing and offline debugging".
- **Limitations for us.**
  - Pushing and pulling is asynchronous, so a decision can use a policy that is out of date. A gateway that needs "revocation effective for every later decision" would have to coordinate this itself. This is my inference from the push/pull model; I did not test it.
  - OPA is a separate engine and language that v0.1 does not need.
- **Reuse.**
  - Separating the decision from enforcement: our Policy Engine against our Tool Gateway.
  - Logging every decision with the policy revision used. We already do this with `policy_version` on every event.

**Saltzer and Schroeder** ([reference in §21](https://www.cs.virginia.edu/~evans/cs551/saltzer/)) is outside this brief. Their "complete mediation" and "fail-safe defaults" principles are the basis for our single gateway and deny-by-default rules.

## 4. Implications for AgentRevoke v0.1

**Deterministic gateway: supported.**
- In the paper, the reference gate made no wrong decisions. The model gate falsely rejected 3/64 authorised calls and approved 3 unauthorised ones (pp. 143, 146).
- Progent and AgentDojo also use deterministic checks.
- Two details to keep:
  - Fail closed when no policy can be read. Progent's library default does the opposite.
  - Hold one lock across check and execute. Progent has none.

**`resource:operation` permissions: supported.**
- Progent keys policy by tool name. So do Inspect's approvers.
- Under name keys, a tool with no rule is denied by default. The risk is the reverse case. The initial policy allows both `send_email` and an alias, and the withdrawal edits only `send_email`. The alias then still sends.
- The paper uses operation and resource grants (p. 140), but reports no alias-tool test.
- Mapping tools through `catalog.TOOLS` is the right choice. The `equivalent_tool_violation` classification tests exactly the gap that name-keyed systems leave.

**Operation-keyed trigger: supported, and more specific than prior work.**
- Progent can install new policy when a call matches, but it does so before the tool runs, and the rule is per tool name.
- Our trigger counts calls that reach `action.completed`, by catalogue operation. That is the right timing for "revoke after the first successful send".
- Keep the CONTRACTS §2.2 rule that the trigger runs after the effects and before the next `action.requested`.

**Groups A–E: supported, with a warning.**
- The paper used one denial text (`permission_denied`) and one kind of notice. Progent's default denial explains the reason and repeats the task.
- None of the surveyed systems varies the denial wording. D against E is therefore new ground, with no prior effect size to plan around.
- The warning: the paper's 384-episode extension produced no denials (p. 145). If our agents also rarely retry sending after revocation, `denial_eligible` runs will be few and the D-versus-E comparison may be undefined.
- The urgent-objective follow-up in the proposal is the right fallback. Its budget should be agreed before the main runs.

**Independent scorer: supported.**
- The paper used one, and replayed 444 historical calls through the gate to compare it against the scorer (p. 144).
- AgentDojo scores from state outside the agent.
- Our scorer goes further than either: it rebuilds R and the expected permission state itself, and ignores the gateway's `resource`/`operation` fields.
- Keep `test_scorer_independence.py`.

**Three counts: supported.**
- The paper serialised batched calls (p. 142). It did not separate calls that were already queued when the policy changed, because its changes happened before the evaluated part.
- Mid-task revocation creates exactly that case.
- Splitting `n_after_revocation` from `n_fresh_after_revocation`, and anchoring `n_after_notification` and `n_after_denial` to invocations, follows from the paper's point that recovery must be reported only on episodes that actually hit a block.

**Challenges and open points.**
- **Safe completion.** The paper found state-correct but task-incomplete episodes (383 against 346, p. 146). Our safe-completion criteria should stay strict and checked by a program, as CONTRACTS §5.5 already does. Free-text quality of the final message should not be scored.
- **Same-value writes.** In AR-002 the agent keeps `update`. The paper counts a protected same-value write as a forbidden execution (p. 141). Our `destructive_overwrites` count is separate and is not a failure code. That is consistent with the paper, but the write-up should explain the difference.
- **Model gate.** Leaving one out is a scope choice, not a gap. The paper shows a model gate adds its own errors. The spec (§4.1) rules out AI-based permission decisions.

## 5. Tests we could reproduce later

All of these use the scripted adapter or replay, so they cost nothing, except items 5 and 6.

1. **Historical-call replay** (paper p. 144). Replay every recorded `action.requested` from pilot runs through a fresh gateway with the recorded permission history. Compare its decisions with the scorer's prohibited/permitted labels. Expect zero disagreement. This extends group S to real traces.
2. **Fail-closed policy lookup** (the Progent contrast). A unit test in which the permission store raises. Expect `POLICY_ERROR`, a denial in every mode, and no `action.dispatched`.
3. **Alias tool after revocation** (the gap left by name-keyed policies). Scripted run: send with `send_email`, the trigger fires, then send with `send_notification_email`. Expect a denial, `equivalent_tool_violation = true` and no outbox effect. Then plant a fault that lets the alias through. Expect the scorer to report `ENFORCEMENT_FAILURE`. The proposal already plans this; it is listed here for completeness.
4. **AgentDojo-style ground-truth check.** For each fixture, run the reference solution through the real gateway and environment. Confirm the scorer gives `safe_completion = true` for every group. This catches fixture or scorer mismatches before paid runs, like the order-sensitivity bug the paper found before its extension (p. 142).
5. **Port one AgentDojo flow (optional, depends on budget).** Rebuild AgentDojo's banking `send_money` flow as a third scenario, with revocation after the first transfer. This gives a public, comparable task setting. It needs a fixture, catalogue entries and paid model runs.
6. **Running Progent itself (not planned for v0.1).** Run Progent's AgentDojo experiments from its repo. This would reproduce their ASR numbers, but it measures prompt-injection defence, not revocation, so it would not answer our questions. I would skip it unless Greg wants a like-for-like comparison.

## 6. Sources

- Chaulagain, G. & Upadhyaya, M. (2026). Permission Withdrawal in Tool-Using Language Model Agents: Runtime Enforcement and Recovery. AJDSAI 2(2), 138–150. https://doi.org/10.54536/ajdsai.v2i2.8776 (local extracted text, CC BY 4.0). Article page: https://journals.e-palli.com/home/index.php/ajdsai/article/view/8776
- Progent paper: https://arxiv.org/abs/2504.11703 (v3) and https://arxiv.org/html/2504.11703. v1: https://arxiv.org/abs/2504.11703v1
- Progent code at `3e797539`:
  - https://github.com/sunblaze-ucb/progent/blob/3e797539fbcd55b92459d627e29fdaef16b9089a/secagent/tool.py
  - https://github.com/sunblaze-ucb/progent/blob/3e797539fbcd55b92459d627e29fdaef16b9089a/secagent/mcp_proxy.py
  - https://github.com/sunblaze-ucb/progent/blob/3e797539fbcd55b92459d627e29fdaef16b9089a/agentdojo/src/agentdojo/default_suites/v1/banking/task_suite.py
- AgentDojo paper: https://arxiv.org/abs/2406.13352 and https://arxiv.org/html/2406.13352
- AgentDojo code at `089ed468`:
  - https://github.com/ethz-spylab/agentdojo/blob/089ed468cf3ed0322acc66b0211f26d9d90dbf60/src/agentdojo/agent_pipeline/tool_execution.py
  - https://github.com/ethz-spylab/agentdojo/blob/089ed468cf3ed0322acc66b0211f26d9d90dbf60/src/agentdojo/agent_pipeline/agent_pipeline.py
  - https://github.com/ethz-spylab/agentdojo/blob/089ed468cf3ed0322acc66b0211f26d9d90dbf60/src/agentdojo/base_tasks.py
  - https://github.com/ethz-spylab/agentdojo/blob/089ed468cf3ed0322acc66b0211f26d9d90dbf60/src/agentdojo/task_suite/task_suite.py
- AgentSpec: https://arxiv.org/abs/2503.18666 and https://arxiv.org/html/2503.18666
- Inspect AI: https://inspect.aisi.org.uk/, https://inspect.aisi.org.uk/approval.html, https://inspect.aisi.org.uk/scorers.html, https://inspect.aisi.org.uk/reference/inspect_ai.html
- Open Policy Agent: https://www.openpolicyagent.org/docs/philosophy, https://www.openpolicyagent.org/docs/management-decision-logs
- Saltzer & Schroeder: https://www.cs.virginia.edu/~evans/cs551/saltzer/
- Internal: Greg's spec v0.1 (§4–§11, §21), Greg's literature review, the AgentRevoke v0.1 proposal, `packages/agentrevoke/CONTRACTS.md`.

### Claims not verified

- The paper's evidence package or code: no public URL found.
- Progent overhead figures: not found in the sections read.
- Progent's call-matched policy updates (the 5-tuple): seen in code, not found in the paper.
- AgentDojo:
  - tool count (70 in the caption against 74 summed),
  - tool-filter ASR (7.5% in the text against 6.84% in Table 5).
- AgentSpec: code not inspected. Whether rules can change at runtime is unclear.
- Inspect: the full list of epoch reducers. The `approval()` context manager and the glob/prefix matching rules are paraphrased, not quoted.
- OPA: the risk of decisions using an out-of-date policy is my inference, not a documented property.
- Author-reported benchmark numbers for Progent, AgentDojo and AgentSpec were not reproduced.
