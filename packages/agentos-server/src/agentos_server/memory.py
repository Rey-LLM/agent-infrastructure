"""Authoritative, owner-scoped SQL reads and optimistic state changes."""

import re
from collections.abc import Mapping
from typing import Any
from uuid import uuid4

from agentos.memory import MemoryItem, MemoryQuery, MemoryWrite, StatePatch, StateRevision
from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncConnection

from agentos_server.database import memories as items
from agentos_server.database import state_revisions as states
from agentos_server.database import workspaces
from agentos_server.scheduler import now_ms


class Conflict(Exception):
    pass


class Missing(Exception):
    pass


def tokenize(content: str) -> set[str]:
    return set(re.findall(r"\w+", content.casefold()))


def item_view(row: Any) -> MemoryItem:
    return MemoryItem(
        **{
            k: row[k]
            for k in (
                "id",
                "content",
                "source",
                "revision",
                "updated_at",
                "expires_at",
                "indexable",
            )
        }
    )


def merge(fields: dict[str, str], changes: Mapping[str, str | None]) -> dict[str, str]:
    result = fields.copy()
    for k, value in changes.items():
        if value is None:
            result.pop(k, None)
        else:
            result[k] = value
    return result


class MemoryStore:
    def __init__(self, db: AsyncConnection, workspace: str, owner: str) -> None:
        self.db = db
        self.workspace = workspace
        self.owner = owner
        self.scope = and_(items.c.workspace_id == workspace, items.c.owner == owner)

    async def serialize(self) -> None:
        if (
            await self.db.scalar(
                select(workspaces.c.id).where(workspaces.c.id == self.workspace).with_for_update()
            )
            is None
        ):
            raise Missing

    async def live(self) -> Any:
        return and_(
            self.scope,
            items.c.content.is_not(None),
            or_(items.c.expires_at.is_(None), items.c.expires_at > await now_ms(self.db)),
        )

    async def get(self, item_id: str) -> MemoryItem:
        row = (
            (await self.db.execute(select(items).where(await self.live(), items.c.id == item_id)))
            .mappings()
            .first()
        )
        if row is None:
            raise Missing
        return item_view(row)

    async def create(self, data: MemoryWrite) -> MemoryItem:
        await self.serialize()
        count = await self.db.scalar(
            select(func.count()).select_from(items).where(await self.live())
        )
        if count and count >= 512:
            raise Conflict
        item_id = uuid4().hex
        now = await now_ms(self.db)
        await self.db.execute(
            items.insert().values(
                id=item_id,
                workspace_id=self.workspace,
                owner=self.owner,
                content=data.content,
                source=data.source,
                indexable=data.indexable,
                revision=1,
                projected=0,
                updated_at=now,
                expires_at=now + 1000 * data.ttl_seconds if data.ttl_seconds else None,
            )
        )
        return await self.get(item_id)

    async def change(
        self, item_id: str, expected: int, data: MemoryWrite | None
    ) -> MemoryItem | None:
        now = await now_ms(self.db)
        updated = await self.db.execute(
            items.update()
            .where(await self.live(), items.c.id == item_id, items.c.revision == expected)
            .values(
                content=data.content if data else None,
                source=data.source if data else "deleted",
                indexable=data.indexable if data else False,
                revision=expected + 1,
                updated_at=now,
                expires_at=now + 1000 * data.ttl_seconds if data and data.ttl_seconds else None,
            )
            .returning(items.c.id)
        )
        if updated.scalar_one_or_none() is None:
            await self.get(item_id)
            raise Conflict
        return await self.get(item_id) if data else None

    async def lexical(self, query: MemoryQuery) -> list[MemoryItem]:
        words = tokenize(query.query)
        rows = (
            await self.db.execute(
                select(items)
                .where(await self.live())
                .order_by(items.c.updated_at.desc(), items.c.id)
                .limit(512)
            )
        ).mappings()
        ranked = [(len(words & tokenize(row["content"])), row) for row in rows]
        ranked.sort(key=lambda pair: -pair[0])
        return [item_view(row) for score, row in ranked if score][: query.limit]

    async def list_items(self, limit: int = 100) -> list[MemoryItem]:
        rows = (
            await self.db.execute(
                select(items)
                .where(await self.live())
                .order_by(items.c.updated_at.desc(), items.c.id)
                .limit(max(1, min(limit, 512)))
            )
        ).mappings()
        return [item_view(row) for row in rows]

    async def recheck(self, hits: list[tuple[str, int]], limit: int) -> list[MemoryItem]:
        if not hits:
            return []
        rows = (
            await self.db.execute(
                select(items).where(
                    await self.live(),
                    items.c.indexable.is_(True),
                    items.c.id.in_([item_id for item_id, _ in hits]),
                )
            )
        ).mappings()
        allowed = {(row["id"], row["revision"]): item_view(row) for row in rows}
        return [allowed[key] for key in dict.fromkeys(hits) if key in allowed][:limit]

    async def pending(self) -> int:
        result = await self.db.scalar(
            select(func.count())
            .select_from(items)
            .where(self.scope, items.c.revision != items.c.projected)
        )
        return int(result or 0)

    async def rebuild(self) -> None:
        await self.db.execute(items.update().where(self.scope).values(projected=0))

    def session(self, session_id: str) -> Any:
        return and_(
            states.c.workspace_id == self.workspace,
            states.c.owner == self.owner,
            states.c.session_id == session_id,
        )

    async def load(self, session_id: str) -> StateRevision | None:
        row = (
            await self.db.execute(
                select(states)
                .where(self.session(session_id))
                .order_by(states.c.revision.desc())
                .limit(1)
            )
        ).first()
        return (
            StateRevision(
                session_id=session_id,
                revision=row.revision,
                event_id=row.event_id,
                fields=row.fields,
            )
            if row
            else None
        )

    async def history(self, session_id: str, limit: int = 50) -> list[StateRevision]:
        rows = (
            await self.db.execute(
                select(states)
                .where(self.session(session_id))
                .order_by(states.c.revision.desc())
                .limit(max(1, min(limit, 200)))
            )
        ).all()
        return [
            StateRevision(
                session_id=session_id,
                revision=row.revision,
                event_id=row.event_id,
                fields=row.fields,
            )
            for row in rows
        ]

    async def apply(self, session_id: str, patch: StatePatch) -> StateRevision:
        await self.serialize()
        previous = await self.load(session_id)
        revision = previous.revision if previous else 0
        if patch.expected_revision != revision:
            if (
                not patch.merge_disjoint
                or patch.expected_revision >= revision
                or revision - patch.expected_revision > 64
            ):
                raise Conflict
            intervening = await self.db.scalars(
                select(states.c.patch).where(
                    self.session(session_id), states.c.revision > patch.expected_revision
                )
            )
            if any(set(change).intersection(patch.changes) for change in intervening):
                raise Conflict
        changes: dict[str, str | None] = {k: v for k, v in patch.changes.items()}
        new = StateRevision(
            session_id=session_id,
            revision=revision + 1,
            event_id=uuid4().hex,
            fields=merge(previous.fields if previous else {}, changes),
        )
        await self.db.execute(
            states.insert().values(
                workspace_id=self.workspace,
                owner=self.owner,
                session_id=session_id,
                revision=new.revision,
                event_id=new.event_id,
                fields=new.fields,
                patch=changes,
            )
        )
        return new
