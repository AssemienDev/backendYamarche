"""Catalogue : produits, prix d'achat, catégories, fournisseurs, livreurs, bannières."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from sqlalchemy import Boolean, Float, ForeignKey, Index, Integer, Numeric, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, jsonb_dict, jsonb_list


class Product(TimestampMixin, Base):
    __tablename__ = "products"
    __table_args__ = (Index("ix_products_category", "category"), Index("ix_products_active_status", "active", "status"))

    _always_include = {"prep_service", "out_of_stock", "active"}
    _field_map = {
        "name": "name",
        "price": "price",
        "unit": "unit",
        "category": "category",
        "supplierId": "supplier_id",
        "originCity": "origin_city",
        "description": "description",
        "imageUrl": "image_url",
        "cloudinaryId": "cloudinary_id",
        "sizes": "sizes",
        "outOfStock": "out_of_stock",
        "prepService": "prep_service",
        "weightKg": "weight_kg",
        "ingredientKey": "ingredient_key",
        "status": "status",
        "active": "active",
        "salesCount": "sales_count",
        "createdAt": "created_at",
        "updatedAt": "updated_at",
    }

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text, default="", nullable=False)
    price: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    unit: Mapped[str | None] = mapped_column(Text, nullable=True)
    category: Mapped[str | None] = mapped_column(Text, nullable=True)
    supplier_id: Mapped[str | None] = mapped_column(Text, ForeignKey("suppliers.id"), nullable=True, index=True)
    origin_city: Mapped[str | None] = mapped_column(Text, nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    image_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    cloudinary_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    sizes: Mapped[list[Any]] = jsonb_list()
    out_of_stock: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # Tri-state historique : None = automatique, True = proposé, False = jamais.
    prep_service: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    weight_kg: Mapped[float | None] = mapped_column(Float, nullable=True)
    ingredient_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str | None] = mapped_column(Text, nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    sales_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    extra: Mapped[dict[str, Any]] = jsonb_dict()


class ProductCost(TimestampMixin, Base):
    __tablename__ = "product_costs"

    _field_map = {"cost": "cost", "sizes": "sizes", "createdAt": "created_at", "updatedAt": "updated_at"}

    id: Mapped[str] = mapped_column(Text, ForeignKey("products.id", ondelete="CASCADE"), primary_key=True)
    cost: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    sizes: Mapped[dict[str, Any]] = jsonb_dict()
    extra: Mapped[dict[str, Any]] = jsonb_dict()


class Category(TimestampMixin, Base):
    __tablename__ = "categories"

    _field_map = {"name": "name", "cloudinaryId": "cloudinary_id", "createdAt": "created_at", "updatedAt": "updated_at"}

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False, unique=True, index=True)
    cloudinary_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    extra: Mapped[dict[str, Any]] = jsonb_dict()


class Supplier(TimestampMixin, Base):
    __tablename__ = "suppliers"

    _field_map = {
        "name": "name",
        "city": "city",
        "phone": "phone",
        "contact": "contact",
        "notes": "notes",
        "lat": "lat",
        "lng": "lng",
        "place": "place",
        "active": "active",
        "createdAt": "created_at",
        "updatedAt": "updated_at",
    }

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False, unique=True, index=True)
    city: Mapped[str] = mapped_column(Text, default="", nullable=False)
    phone: Mapped[str] = mapped_column(Text, default="", nullable=False)
    contact: Mapped[str] = mapped_column(Text, default="", nullable=False)
    notes: Mapped[str] = mapped_column(Text, default="", nullable=False)
    lat: Mapped[float | None] = mapped_column(Float, nullable=True)
    lng: Mapped[float | None] = mapped_column(Float, nullable=True)
    place: Mapped[str] = mapped_column(Text, default="", nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    extra: Mapped[dict[str, Any]] = jsonb_dict()


class Courier(TimestampMixin, Base):
    __tablename__ = "couriers"

    _field_map = {
        "name": "name",
        "phone": "phone",
        "active": "active",
        "createdAt": "created_at",
        "updatedAt": "updated_at",
    }

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    phone: Mapped[str] = mapped_column(Text, default="", nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    extra: Mapped[dict[str, Any]] = jsonb_dict()


class Banner(TimestampMixin, Base):
    __tablename__ = "banners"

    _field_map = {
        "cloudinaryId": "cloudinary_id",
        "format": "format",
        "title": "title",
        "linkType": "link_type",
        "link": "link",
        "active": "active",
        "order": "order_index",
        "createdBy": "created_by",
        "createdAt": "created_at",
        "updatedAt": "updated_at",
    }

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    cloudinary_id: Mapped[str] = mapped_column(Text, default="", nullable=False)
    format: Mapped[str | None] = mapped_column(Text, nullable=True)
    title: Mapped[str | None] = mapped_column(Text, nullable=True)
    link_type: Mapped[str] = mapped_column(Text, default="none", nullable=False)
    link: Mapped[str | None] = mapped_column(Text, nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    order_index: Mapped[int] = mapped_column("order", Integer, default=0, nullable=False)
    created_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    extra: Mapped[dict[str, Any]] = jsonb_dict()
