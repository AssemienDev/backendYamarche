"""Live : notifications, jetons push, tickets, annonces, rappels panier."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, Numeric, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, jsonb_dict, jsonb_list


class Notification(TimestampMixin, Base):
    __tablename__ = "notifications"
    __table_args__ = (Index("ix_notifications_audience", "audience"), Index("ix_notifications_created", "created_at"))

    _field_map = {
        "audience": "audience",
        "recipientIds": "recipient_ids",
        "type": "type",
        "title": "title",
        "desc": "description",
        "createdBy": "created_by",
        "meta": "meta",
        "readBy": "read_by",
        "pushedAt": "pushed_at",
        "createdAt": "created_at",
        "updatedAt": "updated_at",
    }

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    audience: Mapped[str] = mapped_column(Text, default="users", nullable=False)
    recipient_ids: Mapped[list[Any]] = jsonb_list()
    type: Mapped[str] = mapped_column(Text, default="info", nullable=False, index=True)
    title: Mapped[str] = mapped_column(Text, default="", nullable=False)
    description: Mapped[str] = mapped_column("desc", Text, default="", nullable=False)
    created_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    meta: Mapped[dict[str, Any]] = jsonb_dict()
    read_by: Mapped[list[Any]] = jsonb_list()
    pushed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    extra: Mapped[dict[str, Any]] = jsonb_dict()


class PushToken(TimestampMixin, Base):
    __tablename__ = "push_tokens"

    _field_map = {
        "token": "token",
        "userId": "user_id",
        "platform": "platform",
        "createdAt": "created_at",
        "updatedAt": "updated_at",
    }

    token: Mapped[str] = mapped_column(Text, primary_key=True)
    user_id: Mapped[str] = mapped_column(Text, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    platform: Mapped[str | None] = mapped_column(Text, nullable=True)
    extra: Mapped[dict[str, Any]] = jsonb_dict()

    @property
    def id(self) -> str:  # compatibilité sérialiseur (document = token)
        return self.token


class Ticket(TimestampMixin, Base):
    __tablename__ = "tickets"
    __table_args__ = (Index("ix_tickets_status", "status"), Index("ix_tickets_user", "user_id"))

    _field_map = {
        "userId": "user_id",
        "trackingNumber": "tracking_number",
        "subject": "subject",
        "status": "status",
        "lastMessage": "last_message",
        "lastSender": "last_sender",
        "unreadStaff": "unread_staff",
        "unreadClient": "unread_client",
        "createdAt": "created_at",
        "updatedAt": "updated_at",
    }

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    user_id: Mapped[str] = mapped_column(Text, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    tracking_number: Mapped[str | None] = mapped_column(Text, nullable=True)
    subject: Mapped[str] = mapped_column(Text, default="", nullable=False)
    status: Mapped[str] = mapped_column(Text, default="open", nullable=False)
    last_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_sender: Mapped[str | None] = mapped_column(Text, nullable=True)
    unread_staff: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    unread_client: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    extra: Mapped[dict[str, Any]] = jsonb_dict()


class TicketMessage(TimestampMixin, Base):
    __tablename__ = "ticket_messages"
    __table_args__ = (Index("ix_ticket_messages_ticket", "ticket_id", "created_at"),)

    _field_map = {
        "ticketId": "ticket_id",
        "senderId": "sender_id",
        "senderRole": "sender_role",
        "text": "text",
        "attachments": "attachments",
        "createdAt": "created_at",
        "updatedAt": "updated_at",
    }

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    ticket_id: Mapped[str] = mapped_column(Text, ForeignKey("tickets.id", ondelete="CASCADE"), nullable=False)
    sender_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    sender_role: Mapped[str | None] = mapped_column(Text, nullable=True)
    text: Mapped[str] = mapped_column(Text, default="", nullable=False)
    attachments: Mapped[list[Any]] = jsonb_list()
    extra: Mapped[dict[str, Any]] = jsonb_dict()


class Announcement(TimestampMixin, Base):
    __tablename__ = "announcements"

    _field_map = {
        "title": "title",
        "body": "body",
        "imageId": "image_id",
        "imageFormat": "image_format",
        "buttonLabel": "button_label",
        "linkType": "link_type",
        "link": "link",
        "endsAt": "ends_at",
        "active": "active",
        "popupAt": "popup_at",
        "createdBy": "created_by",
        "createdAt": "created_at",
        "updatedAt": "updated_at",
    }

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    title: Mapped[str] = mapped_column(Text, default="", nullable=False)
    body: Mapped[str] = mapped_column(Text, default="", nullable=False)
    image_id: Mapped[str] = mapped_column(Text, default="", nullable=False)
    image_format: Mapped[str] = mapped_column(Text, default="", nullable=False)
    button_label: Mapped[str] = mapped_column(Text, default="", nullable=False)
    link_type: Mapped[str] = mapped_column(Text, default="none", nullable=False)
    link: Mapped[str] = mapped_column(Text, default="", nullable=False)
    ends_at: Mapped[str] = mapped_column(Text, default="", nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    popup_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    extra: Mapped[dict[str, Any]] = jsonb_dict()


class CartReminder(TimestampMixin, Base):
    __tablename__ = "cart_reminders"

    _field_map = {
        "userId": "user_id",
        "count": "count",
        "lines": "lines",
        "total": "total",
        "names": "names",
        "remindedAt": "reminded_at",
        "updatedAt": "updated_at",
    }

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    user_id: Mapped[str] = mapped_column(Text, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, unique=True, index=True)
    count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    lines: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    total: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    names: Mapped[list[Any]] = jsonb_list()
    reminded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    extra: Mapped[dict[str, Any]] = jsonb_dict()
