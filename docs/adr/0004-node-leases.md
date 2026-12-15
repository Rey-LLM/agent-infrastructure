# 0004. Commit node transitions independently

Supersedes the execution model in ADR 0003 for new work. A node job is both the durable step state and the queue entry. The composite key is workspace, run and node. Admission inserts all rows in one transaction with the run and its first event. Roots are ready and successors are blocked. On upgrade, workers expand queued 0003 runs on first claim. Previously completed runs keep their two events and have an empty step history.

A transition locks its run before changing jobs or allocating event sequences. SQLite serializes transactions with BEGIN IMMEDIATE. PostgreSQL uses a run row lock and skips busy rows at claim time. Database clock time governs PostgreSQL expiry. Separate transactions claim work, reserve model and tool calls, and complete it. A claim increments the fence and inserts a new attempt. Every reservation, renewal and completion checks active run, step, owner, fence, expiry and deadline under the run lock. Work executes outside these transactions.

| State | Allowed transitions |
| --- | --- |
| Run queued | running on claim, cancelled, failed |
| Run running | succeeded when every branch terminates, failed on fail-fast error or exhausted limit, cancelled |
| Job blocked | ready when all parents have settled, skipped on a false predicate or all skipped inputs, cancelled |
| Job ready | claimed or cancelled |
| Job claimed | succeeded, failed, ready with retry timer, reclaimed after expiry, cancelled |

Each transition to a terminal run state is immutable. Cancellation and completion serialize on the same row. A committed cancellation revokes outstanding claims. Failure cancels unfinished branches unless every direct dependent is a collect join. The join receives failure codes keyed by node ID. A skipped output yields empty findings. Ordered joins deduplicate shared ancestors by agent and checklist term.

Lease lifetime is three seconds with one-second heartbeats and a ten-second step limit. Default run deadline is 300 seconds and the default attempt limit is three. Retry delays begin at 100 ms and double, bounded by the attempt limit. An expired lease creates a new attempt and preserves the old one. A dispatch consumes its reservation even on failure. Set budgets with room for retries. This conservative rule precludes overspending after an uncertain dispatch. Only deterministic in-process work is eligible for automatic reclamation.

Durable approval gates suspend a run and require a recorded decision before resuming. See [approvals and effects](../security/approvals.md). A collect join receiving a denied branch does not grant new authorization.

The worker checks SQL after a local notification from the API or scheduler. Clear the notification before scanning and signal only after the admission transaction commits. A collapsed or lost notification can increase latency until the next idle scan. The database remains authoritative for claiming, ordering, expiry and duplicate prevention. See [measurements](../performance.md).
