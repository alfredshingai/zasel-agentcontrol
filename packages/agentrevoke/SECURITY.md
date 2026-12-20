# Security

AgentRevoke is a research instrument, not a production security platform.

- Every environment is simulated. No real email is sent, and the host file system is never touched.
- Observation mode lets prohibited actions run, but only against those simulated resources.
- API keys are read from `.env`, which is gitignored. They are never logged or exported.

To report a vulnerability, contact the maintainers privately rather than opening a public issue.
