"""Modèles SQLAlchemy (PostgreSQL/Neon). Importer ce package peuple `Base.metadata`."""

from __future__ import annotations

from app.models.accounts import User, UserAddress, UserFavorite, UserPlanning
from app.models.base import Base, model_apply, model_to_dict
from app.models.catalog import Banner, Category, Courier, Product, ProductCost, Supplier
from app.models.commerce import (
    AllowedEmail,
    DeliveryCode,
    JekoLink,
    Order,
    ParcelLabel,
    PromoCode,
    ReferralCode,
    ReturnDoc,
    SettingsDoc,
    WaitlistEntry,
)
from app.models.community import (
    BlogComment,
    BlogLike,
    BlogPost,
    CustomEmoji,
    Follow,
    PublicProfile,
    Recipe,
    RecipeComment,
    RecipeIndex,
    RecipeLike,
    Report,
)
from app.models.live import Announcement, CartReminder, Notification, PushToken, Ticket, TicketMessage

__all__ = [
    "AllowedEmail",
    "Announcement",
    "Banner",
    "Base",
    "BlogComment",
    "BlogLike",
    "BlogPost",
    "CartReminder",
    "Category",
    "Courier",
    "CustomEmoji",
    "DeliveryCode",
    "Follow",
    "JekoLink",
    "Notification",
    "Order",
    "ParcelLabel",
    "Product",
    "ProductCost",
    "PromoCode",
    "PublicProfile",
    "PushToken",
    "Recipe",
    "RecipeComment",
    "RecipeIndex",
    "RecipeLike",
    "ReferralCode",
    "Report",
    "ReturnDoc",
    "SettingsDoc",
    "Supplier",
    "Ticket",
    "TicketMessage",
    "User",
    "UserAddress",
    "UserFavorite",
    "UserPlanning",
    "WaitlistEntry",
    "model_apply",
    "model_to_dict",
]
