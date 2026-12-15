# AgentOS product strategy

## Who should try this

An independent Python developer or a small platform team investigating a failed workflow, introducing human review before a write, or checking whether an agent change broke yesterday's behavior. A useful first session should work on one laptop with no model credential. The first measurable success is a run the developer can inspect, explain and reproduce.

## Evidence and positioning

| Observed need | Relevant alternatives and evidence | AgentOS decision |
| --- | --- | --- |
| Inspect a run without spending money or repeating a write | [LangGraph time travel](https://docs.langchain.com/oss/python/langgraph/use-time-travel) re-executes downstream steps. [Issue 7780](https://github.com/langchain-ai/langgraph/issues/7780) records a user's experience with repeated work around interrupts. One report does not establish how common the issue is. | Separate offline comparison from a live fork. Explain which inputs are missing and which effects are suppressed. Require a new approval on any resumed write path. |
| Turn an incident into a repeatable check | [Langfuse datasets](https://langfuse.com/docs/evaluation/experiments/datasets) connect examples to experiments. [Pydantic Evals](https://ai.pydantic.dev/evals/) offers code-first evaluation. | Keep examples portable and local. Use a pinned workflow, known inputs and explicit expectations. Keep private prompts out of default exports. |
| Investigate safely with limited telemetry | [OpenTelemetry's sensitive-data guidance](https://opentelemetry.io/docs/security/handling-sensitive-data/) and [collector redaction processor](https://github.com/open-telemetry/opentelemetry-collector-contrib/blob/main/processor/redactionprocessor/README.md) describe minimizing or filtering sensitive fields. | Apply redaction before persistence, recheck exported spans, and provide bounded diagnostic metadata without raw payloads. |
| Let agents read tools without implicitly granting privileges | [MCP security guidance](https://modelcontextprotocol.io/specification/2025-11-25/basic/security_best_practices) discusses credential separation and session risks. | Preserve explicit activation and version pinning. Keep local tool proposals, actual dispatch and receipts separate in the interface. |

These are product hypotheses grounded in documented behavior and repository tests. There are no adoption or market-share claims.

## Priorities and acceptance tests

1. **Protect existing data.** A wrong backup must leave a working profile intact. A failed redaction can outlive the run in exports. Verify with synthetic keys, disposable profiles, both databases and read-back checks.
2. **Explain one execution.** Show the first failing node, retries, time spent and pending decisions from committed attempts. Keep diagnostics read-only and scoped. Test finished, failed, interrupted, incomplete and cross-workspace cases. Distinguish missing capture from behavioral drift.
3. **Make a change safely.** Let developers publish, inspect and compare in a browser. Use a real local server and a narrow viewport in automated checks. Measure requests per interaction. A view should not fetch private records belonging to unrelated tabs.
4. **Make evaluation repeatable.** Start with the bundled review. Re-run the example after modifying a required term. Promote regressions to checked-in cases with synthetic data. Invite contributions through narrow issues with test commands.
5. **Gate wider deployment.** Retain the release candidate until a Linux executor has resource-limit evidence, hosted upgrades have been exercised, and optional model traffic has operator approval. Avoid adding connectors until each can meet the same dispatch and replay requirements.

## Adoption path

Start from the README with the offline CLI, open the same profile in the browser and inspect a decision or retry. Next try the approval example, then the SDK. Add a gateway only for a named route with explicit budgets. Collect feedback using reproducible issue templates. Useful signals would be time to first successful demo, failed setup stage, reproducibility of a submitted bug and whether a diagnosis led to a regression test. Do not instrument users' profiles by default.
