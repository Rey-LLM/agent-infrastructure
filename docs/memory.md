# Memory and session state

Use the authenticated [local API](quickstart.md) after upgrading to migration `0006_memory_state`. Each record belongs to the authenticated actor in the current workspace. The local server has a single owner. Do not store credentials. Memory and session fields are plaintext inside the private database.

## Store, find and remove a record

1. POST `/api/v1/memory` with `{"content":"The runbook includes rollback","source":"release","ttl_seconds":3600}`. Save the response's Location and ETag. A new item starts at revision 1. There is room for 512 active items per owner with up to 4096 characters per item. TTL is optional and ranges from one second to one year.
2. POST `/api/v1/memory/search` with `{"query":"runbook","limit":3}`. Lexical mode ranks exact case-folded term overlap, then recent changes and stable ID.
3. GET the Location to inspect the item. PUT a full replacement, including the desired TTL and indexing consent, or DELETE the same resource. Send the latest ETag as `If-Match: "1"` for the first change. Missing guards return 428, stale revisions 409 and hidden records 404. A missing TTL on replacement removes expiry.
4. Repeat the search after deletion. SQL removes content at deletion and excludes expired rows on every read. A background sweep clears expired content. Tombstones retain identifiers for index cleanup. Manage backups, logs and filesystem protection separately.

The packaged [memory review](../packages/agentos-server/src/agentos_server/examples/memory_review.json) uses a fixture agent's optional `memory_query` to read up to three current lexical matches for the submitting actor at each attempt. With the record above, the rollback check passes and the recovery check fails. Run output preserves the findings. Review the query and terms before admitting a workflow, since findings can reveal facts about private data. Retries can see edits.

Local [Model Gateway](model-gateway.md) requests may include `"memory_query":"runbook"` and `"memory_mode":"lexical"` or `"vector"`. The API puts up to three matching source/content pairs in the user message under `untrusted_memory` before context and budget checks. Public routes reject memory enrichment. Untrusted data can influence a model. Tool proposals still need independent authorization.

## Sessions

PATCH `/api/v1/state/review` with `{"expected_revision":0,"changes":{"topic":"release","cursor":"item1"}}`. GET the same path to recover the latest revision, its event ID and fields. The allowed fields are `topic`, `summary`, `cursor` and `label`. A null value removes a field. Every patch and resulting snapshot is retained. A stale write returns 409 unless `merge_disjoint` is true, at most 64 revisions intervened and none touched the requested keys. Session history is separate from expiring memory.

## Optional vector search

Use a dedicated, trusted Qdrant instance bound to loopback for one local profile. Start AgentOS with `agentos serve --qdrant-port 6333` using its HTTP port. This profile has no index authentication or remote mode. Give individual records explicit consent with `"indexable":true`. Request vector retrieval with `"mode":"vector"` on the search endpoint.

The single local projector processes up to 16 pending revisions per batch. Offline changes coalesce in SQL until the next successful projection. It [upserts](https://api.qdrant.tech/api-reference/points/upsert-points) hashed word vectors and scope/revision metadata into `agentos_terms_v1_128`, then [removes](https://api.qdrant.tech/api-reference/points/delete-points) revoked points. This deterministic 128-dimensional embedding uses distinct terms and can have hash collisions. It has no semantic language model. [Query results](https://api.qdrant.tech/api-reference/search/query-points) must pass live SQL checks for scope, revision, retention and consent. An unavailable index falls back to local lexical search over all readable records and returns `degraded: true`. An available index can return incomplete results while changes are pending.

GET `/api/v1/memory/index/status` to inspect configuration and pending work, including removals. This count measures local acknowledgments. If the collection is lost, POST `/api/v1/memory/rebuild` to requeue this owner's rows. Retire old collections separately after a change of embedding or deployment. The tested topology has one projector per profile.
