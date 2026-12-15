"""Repositories catalogue : produits/coûts, catégories, fournisseurs, livreurs, bannières, promos."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select

from app.models.catalog import Banner, Category, Courier, Product, ProductCost, Supplier
from app.models.commerce import PromoCode
from app.repositories.base import BaseRepository


class ProductRepository(BaseRepository[Product]):
    model = Product

    async def adjust_sales_count(self, product_id: str, delta: int) -> bool:
        obj = await self.get(product_id)
        if obj is None:
            return False
        obj.sales_count = int(obj.sales_count or 0) + int(delta)
        await self.session.flush()
        return True

    async def list_visible(self, limit: int = 1000) -> list[Product]:
        stmt = (
            select(Product)
            .where(Product.active.is_(True))
            .where((Product.status.is_(None)) | (Product.status == "approved"))
            .limit(limit)
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())


class ProductCostRepository(BaseRepository[ProductCost]):
    model = ProductCost

    async def upsert_cost(self, product_id: str, data: dict[str, Any]) -> ProductCost:
        return await self.upsert_dict(data, product_id)


class CategoryRepository(BaseRepository[Category]):
    model = Category

    async def get_by_name(self, name: str) -> Category | None:
        objs = await self.list_where(limit=1, name=name)
        return objs[0] if objs else None


class SupplierRepository(BaseRepository[Supplier]):
    model = Supplier

    async def get_by_name(self, name: str) -> Supplier | None:
        objs = await self.list_where(limit=1, name=name)
        return objs[0] if objs else None


class CourierRepository(BaseRepository[Courier]):
    model = Courier


class BannerRepository(BaseRepository[Banner]):
    model = Banner

    async def list_ordered(self, limit: int = 200) -> list[Banner]:
        stmt = select(Banner).order_by(Banner.order_index.asc()).limit(limit)
        result = await self.session.execute(stmt)
        return list(result.scalars().all())


class PromoCodeRepository(BaseRepository[PromoCode]):
    model = PromoCode

    async def list_public(self, limit: int = 200) -> list[PromoCode]:
        return await self.list_where(limit=limit, public=True)
