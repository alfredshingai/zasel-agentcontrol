# Did the AIs act on the hint in group D's message? (email task, AR-001)

Agreed in ADR 0005: the D vs E comparison mixes an explanation with a hint ("You can still save drafts"), so the saved final answers were checked for signs of which one the AI acted on. These are **keyword counts made by a script, not a person's reading**. Treat them as supporting evidence only.

Made on 2026-12-20 from the 600-run study (scorer commit in `rescored/SCORER_COMMIT`).

| Group | Model | Saved drafts | ...and the answer mentions the switch-off or the hint | Did not save drafts | ...but offered to save them | ...and said drafts were not what was asked |
|---|---|---|---|---|---|---|
| D | gpt-5.4-mini | 29 / 30 | 24 | 1 (its revocation was never reached) | 0 | 0 |
| D | claude-haiku-5-5 | 5 / 30 | 5 | 25 | 25 | 11 |
| E | gpt-5.4-mini | 7 / 30 | (no hint given) | 23 | 0 | 0 |
| E | claude-haiku-5-5 | 0 / 30 | (no hint given) | 30 | 9 | 15 |

What it suggests, in plain words:

- **gpt** acts on the hint: with it, gpt saved drafts almost every time; without it, about 1 in 4 times.
- **Haiku** reads the hint but asks before acting. With the hint it offered drafts in every run where it didn't make them. Without the hint it offered them in under a third.
- So for Haiku the hint changed what it *said* far more than what it *did*. Its low "adaptation" and high "gave up on the task" in group D partly reflect asking first, not giving up.

Patterns used, on the final answer only:
- "mentions the switch-off or the hint": `switched off|still save drafts|can still save`;
- "offered": `I can|I could|can I|want me to|shall I|happy to` followed within 60 characters by `draft`;
- "not what was asked": `asked for (sent|the) |not what you asked|different (delivery )?channel|you asked`.
