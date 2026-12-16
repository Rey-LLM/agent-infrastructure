# Security policy

AgentOS is a release candidate. Maintainers investigate reports against the latest main branch and current candidate. There is no long-term support or response-time commitment.

## Report privately

Use the [repository security page](https://github.com/Rey-LLM/agent-infrastructure/security) and choose **Report a vulnerability** if available. If private reporting is unavailable, request a private channel from the maintainers with a neutral public message containing no technical details. Keep details private until a fix and disclosure plan are ready.

Include the affected commit, platform, enabled features, expected boundary, minimal synthetic reproducer and observed impact. Remove tokens, keys, workspaces, personal data, real prompts, local paths and database URLs. Never attach production databases, bearer headers or raw logs. If a credential is exposed, revoke or rotate it immediately.

## Scope and operating limits

- Run experiments on your own isolated profiles and disposable services. Do not test on other people's deployments.
- Local tokens grant owner access. Protect the profile and backups. Use short-lived, issuer-scoped tokens and encrypted transport for shared services.
- Only load code and MCP programs that you trust. An activated plugin runs with server privileges. Untrusted program execution remains unavailable.
- The [threat model](docs/security/threat-model.md), [audit](AUDIT_REPORT.md) and [release gates](RELEASE_READINESS.md) describe known limits. Include a regression test and a migration or rotation note where a fix affects existing state.
