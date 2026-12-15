"""Repositories live : notifications, jetons push, tickets, annonces, rappels."""

from __future__ import annotations

import secrets
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select

from app.models.base import touch
from app.models.live import Announcement, CartReminder, Notification, PushToken, Ticket, TicketMessage
from app.repositories.base import BaseRepository


class NotificationRepository(BaseRepository[Notification]):
    model = Notification

    async def create_notification(self, data: dict[str, Any]) -> Notification:
        payload = dict(data)
        payload.setdefault("id", secrets.token_hex(10))
        payload.setdefault("readBy", [])
        payload.setdefault("createdAt", datetime.now(UTC))
        return await self.create_dict(payload)

    async def mark_read(self, notification_id: str, user_id: str) -> Notification:
        obj = await self.get(notification_id)
        if obj is None:
            raise KeyError(notification_id)
        read_by = list(obj.read_by or [])
        if user_id not in read_by:
            read_by.append(user_id)
        obj.read_by = read_by
        touch(obj)
        await self.session.flush()
        return obj

    async def list_for_audience(self, audience: str, limit: int = 200) -> list[Notification]:
        return await self.list_where(limit=limit, audience=audience)


class PushTokenRepository(BaseRepository[PushToken]):
    model = PushToken

    async def list_for_users(self, user_ids: list[str], limit: int = 1000) -> list[PushToken]:
        if not user_ids:
            return []
        stmt = select(PushToken).where(PushToken.user_id.in_(user_ids)).limit(limit)
        result = await self.session.execute(stmt)
        return list(result.scalars().all())


class TicketRepository(BaseRepository[Ticket]):
    model = Ticket

    async def list_for_user(self, user_id: str, limit: int = 200) -> list[Ticket]:
        return await self.list_where(limit=limit, user_id=user_id)

    async def list_by_status(self, status: str, limit: int = 200) -> list[Ticket]:
        return await self.list_where(limit=limit, status=status)


class TicketMessageRepository(BaseRepository[TicketMessage]):
    model = TicketMessage

    async def list_for_ticket(self, ticket_id: str, limit: int = 500) -> list[TicketMessage]:
        stmt = (
            select(TicketMessage)
            .where(TicketMessage.ticket_id == ticket_id)
            .order_by(TicketMessage.created_at.asc())
            .limit(limit)
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())


class AnnouncementRepository(BaseRepository[Announcement]):
    model = Announcement


class CartReminderRepository(BaseRepository[CartReminder]):
    model = CartReminder

    async def get_for_user(self, user_id: str) -> CartReminder | None:
        objs = await self.list_where(limit=1, user_id=user_id)
        return objs[0] if objs else None
