# Security

AgentRevoke is a research instrument, not a production security platform.

- Every environment is simulated. No real email is sent, and the host file system is never touched.
- Observation mode lets prohibited actions run, but only against those simulated resources.
- API keys are read from `.env`, which is gitignored. They are never logged or exported.

## Reporting a vulnerability

Email **zasel@bit.ac.zw**. Please don't open a public issue for a security problem.

Include what you found, how to reproduce it, and the version or commit you tested.
