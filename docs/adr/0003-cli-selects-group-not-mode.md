# The command line selects a test group, not a mode

The spec shows `agentrevoke run … --mode enforcement`. We use `--group A`–`E` instead, because a mode does not identify a test condition: groups C, D and E all run in enforcement mode and differ only in whether the agent is told in advance and in what the denial message says. Each group fixes its mode, notice and messages, so one flag names exactly one condition.

## Considered Options

- **Also accept `--mode`, mapping observation to B and enforcement to C.** Rejected: two ways to say the same thing, and `--mode enforcement` would silently mean C only.
- **Replace `--group` with `--mode` plus flags for the notice and the message.** Rejected: more flags, and it would allow combinations that are not one of the study's groups.
