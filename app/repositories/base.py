"""Repository générique : CRUD par dict (format Firestore) sur les modèles SQLAlchemy.

Les repositories `flush` mais ne `commit` pas : la transaction appartient à
l'appelant (endpoint ou test), ce qui permet les unités de travail multi-tables
(commande + stock + promo, retour + commande, etc.).
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.base import model_apply, model_to_dict, touch


class BaseRepository[T]:
    model: type[T]

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get(self, object_id: str) -> T | None:
        return await self.session.get(self.model, object_id)

    async def get_dict(self, object_id: str) -> dict[str, Any] | None:
        obj = await self.get(object_id)
        return model_to_dict(obj) if obj is not None else None

    async def create_dict(self, data: dict[str, Any], object_id: str | None = None) -> T:
        doc_id = object_id or data.get("id")
        if not isinstance(doc_id, str) or not doc_id:
            raise ValueError("id requis pour créer le document")
        model_cls: Any = self.model
        obj: Any = model_cls(id=doc_id)
        model_apply(obj, data)
        self.session.add(obj)
        await self.session.flush()
        return obj

    async def upsert_dict(self, data: dict[str, Any], object_id: str | None = None) -> T:
        doc_id = object_id or data.get("id")
        if not isinstance(doc_id, str) or not doc_id:
            raise ValueError("id requis")
        existing = await self.get(doc_id)
        if existing is None:
            return await self.create_dict(data, doc_id)
        model_apply(existing, data)
        touch(existing)
        await self.session.flush()
        return existing

    async def update_dict(self, object_id: str, data: dict[str, Any]) -> T:
        obj = await self.get(object_id)
        if obj is None:
            raise KeyError(object_id)
        model_apply(obj, data)
        touch(obj)
        await self.session.flush()
        return obj

    async def delete(self, object_id: str) -> bool:
        obj = await self.get(object_id)
        if obj is None:
            return False
        await self.session.delete(obj)
        await self.session.flush()
        return True

    async def list_where(self, limit: int = 500, **filters: Any) -> list[T]:
        stmt = select(self.model)
        for attr, value in filters.items():
            stmt = stmt.where(getattr(self.model, attr) == value)
        stmt = stmt.limit(limit)
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def list_dicts(self, limit: int = 500, **filters: Any) -> list[dict[str, Any]]:
        objs = await self.list_where(limit=limit, **filters)
        return [model_to_dict(obj) for obj in objs]
