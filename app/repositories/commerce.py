"""Repositories commerce : commandes, retours, réglages, liens Jèko, codes livraison."""

from __future__ import annotations

from typing import Any

from app.models.base import model_to_dict
from app.models.commerce import (
    AllowedEmail,
    DeliveryCode,
    JekoLink,
    Order,
    ParcelLabel,
    ReferralCode,
    ReturnDoc,
    SettingsDoc,
    WaitlistEntry,
)
from app.repositories.base import BaseRepository


class OrderRepository(BaseRepository[Order]):
    model = Order

    async def list_for_user(self, user_id: str, limit: int = 500) -> list[Order]:
        return await self.list_where(limit=limit, user_id=user_id)

    async def list_by_status(self, status: str, limit: int = 500) -> list[Order]:
        return await self.list_where(limit=limit, status=status)

    async def list_for_courier(self, courier_id: str, limit: int = 500) -> list[Order]:
        return await self.list_where(limit=limit, courier_id=courier_id)


class ReturnRepository(BaseRepository[ReturnDoc]):
    model = ReturnDoc

    async def list_by_status(self, status: str, limit: int = 500) -> list[ReturnDoc]:
        return await self.list_where(limit=limit, status=status)


class SettingsRepository:
    """`settings/app` : une ligne par clé, contenu JSONB intégral."""

    def __init__(self, session) -> None:
        self.session = session

    async def get_data(self, key: str = "app") -> dict[str, Any]:
        obj = await self.session.get(SettingsDoc, key)
        return dict(obj.data) if obj is not None else {}

    async def get_dict(self, key: str = "app") -> dict[str, Any]:
        data = await self.get_data(key)
        return {"id": key, **data} if data else {"id": key}

    async def save_data(self, data: dict[str, Any], key: str = "app") -> SettingsDoc:
        obj = await self.session.get(SettingsDoc, key)
        if obj is None:
            obj = SettingsDoc(id=key, data=dict(data))
            self.session.add(obj)
        else:
            obj.data = dict(data)
        await self.session.flush()
        return obj

    async def merge_data(self, patch: dict[str, Any], key: str = "app") -> dict[str, Any]:
        current = await self.get_data(key)
        current.update(patch)
        await self.save_data(current, key)
        return current


class JekoLinkRepository(BaseRepository[JekoLink]):
    model = JekoLink


class DeliveryCodeRepository(BaseRepository[DeliveryCode]):
    model = DeliveryCode


class ParcelLabelRepository(BaseRepository[ParcelLabel]):
    model = ParcelLabel


class ReferralCodeRepository(BaseRepository[ReferralCode]):
    model = ReferralCode

    async def get_by_user(self, user_id: str) -> ReferralCode | None:
        objs = await self.list_where(limit=1, user_id=user_id)
        return objs[0] if objs else None


class WaitlistRepository(BaseRepository[WaitlistEntry]):
    model = WaitlistEntry


class AllowedEmailRepository(BaseRepository[AllowedEmail]):
    model = AllowedEmail


def order_to_dict(order: Order) -> dict[str, Any]:
    return model_to_dict(order)
