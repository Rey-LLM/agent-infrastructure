"""Optional, rebuildable local Qdrant projection of explicitly indexable memories."""

import asyncio
import json
from typing import Any
from uuid import UUID

import aiohttp
from agentos.memory import MemoryQuery, MemoryResults
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from agentos_server.database import memories
from agentos_server.memory import MemoryStore
from agentos_server.providers.embeddings import EmbeddingsProvider, TermEmbeddings
from agentos_server.scheduler import now_ms


class IndexUnavailable(Exception):
    pass


class Qdrant:
    def __init__(self, port: int, embeddings: EmbeddingsProvider | None = None) -> None:
        if not 1 <= port <= 65535:
            raise ValueError("Invalid loopback Qdrant port")
        self.embeddings: EmbeddingsProvider = embeddings or TermEmbeddings()
        self.collection = f"agentos_{self.embeddings.revision}_{self.embeddings.dimension}"
        self.url = f"http://127.0.0.1:{port}/collections/{self.collection}"

    async def request(
        self, method: str, path: str, data: dict[str, Any], *, create: bool = False
    ) -> Any:
        try:
            async with aiohttp.ClientSession(
                trust_env=False,
                timeout=aiohttp.ClientTimeout(total=3),
                auto_decompress=False,
                headers={"Accept-Encoding": "identity"},
            ) as client:
                async with client.request(
                    method, self.url + path, json=data, allow_redirects=False
                ) as result:
                    if create and result.status == 409:
                        return None
                    if (
                        result.status != 200
                        or result.content_length
                        and result.content_length > 131072
                    ):
                        raise IndexUnavailable
                    raw = bytearray()
                    async for chunk in result.content.iter_chunked(8192):
                        raw.extend(chunk)
                        if len(raw) > 131072:
                            raise IndexUnavailable
        except (aiohttp.ClientError, TimeoutError):
            raise IndexUnavailable from None
        try:
            return json.loads(raw)["result"]
        except (ValueError, TypeError, KeyError, RecursionError):
            raise IndexUnavailable from None

    async def project(self, row: dict[str, Any]) -> None:
        point = str(UUID(row["id"]))
        if row["content"] is None or not row["indexable"]:
            await self.request("POST", "/points/delete?wait=true", {"points": [point]})
            return
        await self.request(
            "PUT",
            "/points?wait=true",
            {
                "points": [
                    {
                        "id": point,
                        "vector": self.embeddings.embed(row["content"]),
                        "payload": {
                            "workspace_id": row["workspace_id"],
                            "owner": row["owner"],
                            "revision": row["revision"],
                        },
                    }
                ]
            },
        )

    async def search(self, workspace: str, owner: str, query: MemoryQuery) -> list[tuple[str, int]]:
        result = await self.request(
            "POST",
            "/points/query",
            {
                "query": self.embeddings.embed(query.query),
                "with_payload": True,
                "limit": min(query.limit * 3, 60),
                "score_threshold": 0.0001,
                "filter": {
                    "must": [
                        {"key": "workspace_id", "match": {"value": workspace}},
                        {"key": "owner", "match": {"value": owner}},
                    ]
                },
            },
        )
        try:
            return [(UUID(p["id"]).hex, int(p["payload"]["revision"])) for p in result["points"]]
        except (TypeError, ValueError, KeyError, AttributeError, OverflowError):
            raise IndexUnavailable from None


async def retrieve(
    engine: AsyncEngine, workspace: str, owner: str, query: MemoryQuery, index: Qdrant | None
) -> MemoryResults:
    if query.mode == "vector" and index:
        try:
            hits = await index.search(workspace, owner, query)
            async with engine.connect() as db:
                candidates = await MemoryStore(db, workspace, owner).recheck(hits, query.limit)
            return MemoryResults(mode="vector", items=candidates)
        except IndexUnavailable:
            pass
    async with engine.connect() as db:
        results = await MemoryStore(db, workspace, owner).lexical(query)
    return MemoryResults(mode="lexical", items=results, degraded=query.mode == "vector")


async def project_batch(
    engine: AsyncEngine, index: Qdrant | None, stop: asyncio.Event | None = None
) -> int:
    async with engine.begin() as db:
        now = await now_ms(db)
        await db.execute(
            memories.update()
            .where(memories.c.expires_at <= now, memories.c.content.is_not(None))
            .values(
                content=None,
                source="expired",
                indexable=False,
                updated_at=now,
                revision=memories.c.revision + 1,
            )
        )
        if index is None:
            return 0
        pending = (
            (
                await db.execute(
                    select(memories)
                    .where(memories.c.projected != memories.c.revision)
                    .order_by(memories.c.updated_at, memories.c.id)
                    .limit(16)
                )
            )
            .mappings()
            .all()
        )
    if pending:
        await index.request(
            "PUT",
            "",
            {"vectors": {"size": index.embeddings.dimension, "distance": "Cosine"}},
            create=True,
        )
    for row in pending:
        if stop and stop.is_set():
            break
        await index.project(dict(row))
        async with engine.begin() as db:
            await db.execute(
                memories.update()
                .where(
                    memories.c.workspace_id == row["workspace_id"],
                    memories.c.id == row["id"],
                    memories.c.revision == row["revision"],
                )
                .values(projected=row["revision"])
            )
    return len(pending)


async def project_loop(engine: AsyncEngine, index: Qdrant | None, stop: asyncio.Event) -> None:
    from sqlalchemy.exc import SQLAlchemyError

    while not stop.is_set():
        try:
            count = await project_batch(engine, index, stop)
            delay = 0.1 if count else 1.0
        except (IndexUnavailable, SQLAlchemyError):
            delay = 3.0
        try:
            await asyncio.wait_for(stop.wait(), timeout=delay)
        except TimeoutError:
            pass
