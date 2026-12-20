# Group D's denial message carries a hint, and D vs E is reported as "explanation with a hint vs generic error"

Group D's denial message both explains the block and names the allowed alternative ("Sending was switched off. You can still save drafts."), while group E gets "Error: operation failed." A difference between D and E therefore cannot be credited to the explanation or to the hint alone. We kept the wording, because real error messages usually carry guidance and DIP-167 does not ask for wording comparisons, and we report the comparison under its honest name, with the confound listed as a limitation. As free supporting evidence, the existing final answers are read for signs that agents acted on the hint.

## Considered Options

- **Add group F (explanation only) and group G (hint only)** to separate the two effects in a 2×2 design. About 240 runs and $1.70. Deferred: it does not change the gateway's reliability and is not needed for the proof of concept. It is future work for choosing AgentRevoke's default denial message.
- **Reword D to explain only.** Rejected: it would change a condition after the main study had run.
