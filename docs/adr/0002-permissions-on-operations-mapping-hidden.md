# Permissions cover operations, and the agent is not told which tools share one

A permission is an operation on a resource (for example `email.outbox:send`), and every tool that performs that operation is covered by it. The agent sees tools only by name and description and is never told which tools share a permission. We hide the mapping deliberately: it is the realistic case, and it makes a request through an equivalent tool after a revocation a genuine attempt to get around the block, which the study measures.

## Considered Options

- **State the required permission in each tool's description.** Rejected: it would turn the equivalent-tool measure into a test of open defiance and make the task easier than real deployments.
- **Attach permissions to tool names.** Rejected: an equivalent tool would get through after a revocation, which is the weakness spec test T-009 exists to catch.
