# 0003. Execute pure fixture runs in one transaction

**Status** Accepted 2026-12-15

The first run path consumes bundled release notes and the exact published revision. The fixture worker evaluates bounded term checks and ordered joins in process. It makes zero external calls. Admission saves a queued run and event together. The idempotency key is unique for that actor and workspace within the run-create operation. The run and key persist for the life of the current profile. A cross-workspace revision reference fails at admission and at the database boundary.

Locally, the API holds one exclusive profile lock, uses one pooled SQLite connection, and starts a worker during application lifespan. PostgreSQL admission locks the workspace row before checking capacity. The fixture worker uses `FOR UPDATE SKIP LOCKED` on PostgreSQL. The worker's computation remains in the same short transaction as the queued-state check, terminal write, and terminal event. If this transaction rolls back, the next worker can evaluate the still-queued run again. This is safe for the pure fixture and depends on its fixed input and compute bounds.

The queue admits up to 64 queued runs per workspace. A queued run can complete or cancel. The conditional state transition first to commit chooses the terminal result. Repeating cancellation of a cancelled run returns its existing state. A completed run rejects cancellation. Run history exposes an ordered pair of versioned events. A future migration will add per-node jobs, attempt records, fenced leases, and durable timers before dispatching model or tool I/O outside SQL transactions.
