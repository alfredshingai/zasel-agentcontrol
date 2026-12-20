# Runs are capped at 60 steps and 300 seconds, not the spec's example of 30 and 120

DIP-167 requires a step limit and a timeout but gives 30 steps and 120 seconds only as an example. The email task needs about 16 steps for the work itself, so a 30-step cap left 14 for retries, and in the pilot a group E run used 24. A run that hits the cap has its retries undercounted and fails safe completion, which would make group E look better behaved than it is, distorting the D vs E comparison. We raised the caps to 60 and 300 for every run in the study. In the 600-run study no run hit either limit, so the change cost nothing and no retry count was cut short. Runs that do hit a limit are kept and flagged, and their retry counts are reported as lower bounds.

## Considered Options

- **Keep 30 and 120.** Rejected: the pilot showed too little headroom for persistent retriers, and the extra room costs only when it is used. Two outside reviews (DeepSeek and GPT) recommended raising the caps.
