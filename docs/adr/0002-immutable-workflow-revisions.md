# 0002. Publish content-addressed workflow revisions

**Status** Accepted 2026-12-15

V1 authoring supports fixture-agent nodes and ordered joins. The compiler rejects cycles, unused nodes, missing or duplicated dependencies, unknown outputs, and plans above the declared model-call budget. The maximum is 16 nodes, eight model calls, and eight dependencies per join. The HTTP boundary requires authentication, JSON, and a body under the 32 KiB limit. Duplicate JSON keys, unsupported schema versions, and unrecognized instruction fields fail validation.

Publication computes SHA-256 over the validated specification encoded as canonical ASCII JSON with sorted object keys and preserved array order. A composite SQL key binds workspace ID, workflow ID, and digest. The write uses dialect-native conflict handling with a uniqueness constraint so concurrent equivalent publications produce one revision and one audit record. The record identifies the actor, resource, revision, timestamp, and request ID. The audit and revision share a transaction. A changed specification creates a new revision.

Implement run admission against an explicit digest and lock its resolved execution manifest. Add draft revisions, authorization roles, agent and prompt versions, and migrations for further node kinds when their entry points land. The local authoring contract currently validates fixture plans and confers no execution or tool permission.
