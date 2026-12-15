"""Comptes : utilisateurs, adresses, favoris, plannings."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Index, Integer, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin, jsonb_dict, jsonb_list


class User(TimestampMixin, Base):
    __tablename__ = "users"
    __table_args__ = (Index("ix_users_role_status", "role", "status"),)

    _always_include = {"modules"}
    _field_map = {
        "email": "email",
        "displayName": "display_name",
        "legalName": "legal_name",
        "phone": "phone",
        "role": "role",
        "status": "status",
        "whitelisted": "whitelisted",
        "whitelistedAt": "whitelisted_at",
        "whitelistedBy": "whitelisted_by",
        "isOwner": "is_owner",
        "modules": "modules",
        "courierId": "courier_id",
        "avatarId": "avatar_id",
        "referralCode": "referral_code",
        "referredBy": "referred_by",
        "referredByCode": "referred_by_code",
        "referralRewarded": "referral_rewarded",
        "referralDiscountUsed": "referral_discount_used",
        "points": "points",
        "pointsHistory": "points_history",
        "presented": "presented",
        "favoriteIds": "favorite_ids",
        "createdAt": "created_at",
        "updatedAt": "updated_at",
    }

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    email: Mapped[str | None] = mapped_column(Text, nullable=True, unique=True)
    display_name: Mapped[str] = mapped_column(Text, default="", nullable=False)
    legal_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    phone: Mapped[str | None] = mapped_column(Text, nullable=True)
    role: Mapped[str] = mapped_column(Text, default="client", nullable=False)
    status: Mapped[str] = mapped_column(Text, default="active", nullable=False)
    whitelisted: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    whitelisted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    whitelisted_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_owner: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # None = ancien compte d'équipe à accès complet (sémantique historique conservée).
    modules: Mapped[list[Any] | None] = mapped_column(JSONB, nullable=True)
    courier_id: Mapped[str | None] = mapped_column(Text, ForeignKey("couriers.id"), nullable=True)
    avatar_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    referral_code: Mapped[str | None] = mapped_column(Text, nullable=True, unique=True)
    referred_by: Mapped[str | None] = mapped_column(Text, ForeignKey("users.id"), nullable=True)
    referred_by_code: Mapped[str | None] = mapped_column(Text, nullable=True)
    referral_rewarded: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    referral_discount_used: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    points: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    points_history: Mapped[list[Any]] = jsonb_list()
    presented: Mapped[dict[str, Any]] = jsonb_dict()
    favorite_ids: Mapped[list[Any] | None] = mapped_column(JSONB, nullable=True)
    extra: Mapped[dict[str, Any]] = jsonb_dict()

    addresses: Mapped[list[UserAddress]] = relationship(back_populates="user", cascade="all, delete-orphan")
    favorites: Mapped[list[UserFavorite]] = relationship(back_populates="user", cascade="all, delete-orphan")


class UserAddress(TimestampMixin, Base):
    __tablename__ = "user_addresses"

    _field_map = {
        "label": "label",
        "name": "name",
        "details": "details",
        "lat": "lat",
        "lng": "lng",
        "isDefault": "is_default",
        "createdAt": "created_at",
        "updatedAt": "updated_at",
    }

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    user_id: Mapped[str] = mapped_column(Text, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    label: Mapped[str] = mapped_column(Text, default="", nullable=False)
    name: Mapped[str] = mapped_column(Text, default="", nullable=False)
    details: Mapped[str] = mapped_column(Text, default="", nullable=False)
    lat: Mapped[float | None] = mapped_column(Float, nullable=True)
    lng: Mapped[float | None] = mapped_column(Float, nullable=True)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    extra: Mapped[dict[str, Any]] = jsonb_dict()

    user: Mapped[User] = relationship(back_populates="addresses")


class UserFavorite(Base):
    __tablename__ = "user_favorites"

    _field_map = {"kind": "kind", "createdAt": "created_at"}

    user_id: Mapped[str] = mapped_column(Text, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    item_id: Mapped[str] = mapped_column(Text, primary_key=True)
    kind: Mapped[str] = mapped_column(Text, default="product", nullable=False)
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    extra: Mapped[dict[str, Any]] = jsonb_dict()

    user: Mapped[User] = relationship(back_populates="favorites")


class UserPlanning(TimestampMixin, Base):
    __tablename__ = "user_plannings"
    __table_args__ = (UniqueConstraint("user_id", "id", name="uq_planning_user_id"),)

    _field_map = {"data": "data", "createdAt": "created_at", "updatedAt": "updated_at"}

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    user_id: Mapped[str] = mapped_column(Text, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)
    extra: Mapped[dict[str, Any]] = jsonb_dict()
