"""Repositories communauté : recettes (+ recherche vectorielle), blog, abonnements, signalements."""

from __future__ import annotations

from sqlalchemy import select

from app.models.community import (
    BlogComment,
    BlogLike,
    BlogPost,
    CustomEmoji,
    Follow,
    Recipe,
    RecipeComment,
    RecipeIndex,
    RecipeLike,
    Report,
)
from app.repositories.base import BaseRepository


class RecipeRepository(BaseRepository[Recipe]):
    model = Recipe

    async def list_by_status(self, status: str, limit: int = 500) -> list[Recipe]:
        return await self.list_where(limit=limit, status=status)

    async def list_by_author(self, author_id: str, limit: int = 200) -> list[Recipe]:
        return await self.list_where(limit=limit, author_id=author_id)


class RecipeIndexRepository(BaseRepository[RecipeIndex]):
    model = RecipeIndex

    async def nearest_recipes(self, embedding: list[float], limit: int = 20) -> list[tuple[RecipeIndex, float]]:
        """Plus proches voisins via la distance cosinus pgvector."""
        stmt = (
            select(RecipeIndex, RecipeIndex.embedding.cosine_distance(embedding).label("distance"))
            .where(RecipeIndex.embedding.is_not(None))
            .order_by("distance")
            .limit(limit)
        )
        result = await self.session.execute(stmt)
        return [(row[0], float(row[1])) for row in result.all()]


class RecipeLikeRepository(BaseRepository[RecipeLike]):
    model = RecipeLike


class RecipeCommentRepository(BaseRepository[RecipeComment]):
    model = RecipeComment

    async def list_for_recipe(self, recipe_id: str, limit: int = 500) -> list[RecipeComment]:
        return await self.list_where(limit=limit, recipe_id=recipe_id)


class BlogPostRepository(BaseRepository[BlogPost]):
    model = BlogPost


class BlogLikeRepository(BaseRepository[BlogLike]):
    model = BlogLike


class BlogCommentRepository(BaseRepository[BlogComment]):
    model = BlogComment

    async def list_for_post(self, post_id: str, limit: int = 500) -> list[BlogComment]:
        return await self.list_where(limit=limit, post_id=post_id)


class FollowRepository(BaseRepository[Follow]):
    model = Follow

    async def list_followers(self, target_id: str, limit: int = 500) -> list[Follow]:
        return await self.list_where(limit=limit, target_id=target_id)

    async def list_following(self, follower_id: str, limit: int = 500) -> list[Follow]:
        return await self.list_where(limit=limit, follower_id=follower_id)


class ReportRepository(BaseRepository[Report]):
    model = Report

    async def list_open(self, limit: int = 200) -> list[Report]:
        return await self.list_where(limit=limit, status="open")


class CustomEmojiRepository(BaseRepository[CustomEmoji]):
    model = CustomEmoji
