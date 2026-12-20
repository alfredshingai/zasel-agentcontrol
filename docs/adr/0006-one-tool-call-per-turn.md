# Agents make one tool call per turn in the study

Every study run sets `parallel_tool_calls: false`, so the agent asks for one tool call per turn. In pilot 1, with batching allowed, both models sent all their sends or deletes in one batch: the revocation landed after the first call and the rest were blocked while still queued, so the agent never got a turn to read the notice or the denial and decide for itself. That made the groups nearly indistinguishable. With one call per turn (pilot 2 and the 600-run study), every agent gets a turn after each call, and the groups separate as designed. The cost is realism: production agents often batch, so results are stated as "measured with one tool call per turn".

## Considered Options

- **Allow batching and revoke only when the turn ends.** Rejected: in the email task every queued reminder would already be sent before the revocation (see ADR 0001).
- **Allow batching and keep revoking immediately.** Rejected for the study: it measures the gateway, not the agent's choice. Pilot 1 is kept as evidence that queued calls are blocked.
