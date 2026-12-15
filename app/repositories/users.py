"""Repositories comptes : utilisateurs, adresses, favoris, plannings, profils publics."""

from __future__ import annotations

import secrets
from typing import Any

from sqlalchemy import select

from app.models.accounts import User, UserAddress, UserFavorite, UserPlanning
from app.models.base import model_apply, model_to_dict
from app.models.community import PublicProfile
from app.repositories.base import BaseRepository


class UserRepository(BaseRepository[User]):
    model = User

    async def get_by_email(self, email: str) -> User | None:
        stmt = select(User).where(User.email == email.strip().lower()).limit(1)
        result = await self.session.execute(stmt)
        return result.scalars().first()

    async def list_staff(self, limit: int = 500) -> list[User]:
        stmt = select(User).where(User.role.in_(["vendeur", "admin"])).limit(limit)
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def list_whitelisted(self, limit: int = 1000) -> list[User]:
        return await self.list_where(limit=limit, whitelisted=True)

    async def list_by_referrer(self, referrer_id: str, limit: int = 500) -> list[User]:
        return await self.list_where(limit=limit, referred_by=referrer_id)

    async def adjust_points(self, user_id: str, delta: int, entry: dict[str, Any] | None = None) -> bool:
        """Ajuste le solde de points (+ entrée d'historique) dans la transaction courante."""
        obj = await self.get(user_id)
        if obj is None:
            return False
        obj.points = int(obj.points or 0) + int(delta)
        if entry is not None:
            obj.points_history = [*(obj.points_history or []), entry]
        await self.session.flush()
        return True


class UserAddressRepository(BaseRepository[UserAddress]):
    model = UserAddress

    async def list_for_user(self, user_id: str) -> list[UserAddress]:
        return await self.list_where(limit=100, user_id=user_id)

    async def create_for_user(self, user_id: str, data: dict[str, Any]) -> UserAddress:
        payload = dict(data)
        address_id = str(payload.pop("id", "") or secrets.token_hex(10))
        obj = UserAddress(id=address_id, user_id=user_id)
        model_apply(obj, payload)
        self.session.add(obj)
        await self.session.flush()
        return obj


class UserFavoriteRepository(BaseRepository[UserFavorite]):
    model = UserFavorite

    async def list_for_user(self, user_id: str) -> list[UserFavorite]:
        return await self.list_where(limit=1000, user_id=user_id)

    async def set_favorite(self, user_id: str, item_id: str, kind: str) -> UserFavorite:
        obj = await self.session.get(UserFavorite, (user_id, item_id))
        if obj is None:
            obj = UserFavorite(user_id=user_id, item_id=item_id, kind=kind)
            self.session.add(obj)
            await self.session.flush()
        return obj

    async def remove_favorite(self, user_id: str, item_id: str) -> bool:
        obj = await self.session.get(UserFavorite, (user_id, item_id))
        if obj is None:
            return False
        await self.session.delete(obj)
        await self.session.flush()
        return True


class UserPlanningRepository(BaseRepository[UserPlanning]):
    model = UserPlanning

    async def list_for_user(self, user_id: str) -> list[dict[str, Any]]:
        objs = await self.list_where(limit=200, user_id=user_id)
        return [model_to_dict(obj) for obj in objs]

    async def save_for_user(self, user_id: str, planning_id: str, data: dict[str, Any]) -> UserPlanning:
        obj = await self.session.get(UserPlanning, planning_id)
        if obj is None or obj.user_id != user_id:
            obj = UserPlanning(id=planning_id, user_id=user_id, data=data)
            self.session.add(obj)
        else:
            obj.data = data
            model_apply(obj, {})
        await self.session.flush()
        return obj


class PublicProfileRepository(BaseRepository[PublicProfile]):
    model = PublicProfile

    async def get_certified_ids(self, limit: int = 5000) -> set[str]:
        objs = await self.list_where(limit=limit, verified=True)
        return {obj.id for obj in objs}
