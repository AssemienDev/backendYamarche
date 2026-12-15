"""Communauté : profils publics, recettes (+ index vectoriel), blog, abonnements, signalements."""

from __future__ import annotations

from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Index, Integer, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, jsonb_dict, jsonb_list

EMBED_DIMS = 512


class PublicProfile(TimestampMixin, Base):
    __tablename__ = "public_profiles"

    _field_map = {
        "displayName": "display_name",
        "avatarId": "avatar_id",
        "bio": "bio",
        "followersCount": "followers_count",
        "verified": "verified",
        "verifiedAt": "verified_at",
        "verifiedBy": "verified_by",
        "createdAt": "created_at",
        "updatedAt": "updated_at",
    }

    id: Mapped[str] = mapped_column(Text, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    display_name: Mapped[str] = mapped_column(Text, default="", nullable=False)
    avatar_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    bio: Mapped[str] = mapped_column(Text, default="", nullable=False)
    followers_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    verified: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    verified_at: Mapped[Any] = mapped_column(DateTime(timezone=True), nullable=True)
    verified_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    extra: Mapped[dict[str, Any]] = jsonb_dict()


class Recipe(TimestampMixin, Base):
    __tablename__ = "recipes"
    __table_args__ = (Index("ix_recipes_status", "status"), Index("ix_recipes_author", "author_id"))

    _field_map = {
        "authorId": "author_id",
        "authorName": "author_name",
        "title": "title",
        "description": "description",
        "imageId": "image_id",
        "cloudinaryId": "cloudinary_id",
        "ingredients": "ingredients",
        "steps": "steps",
        "category": "category",
        "durationMinutes": "duration_minutes",
        "status": "status",
        "published": "published",
        "likesCount": "likes_count",
        "commentsCount": "comments_count",
        "favoritesCount": "favorites_count",
        "createdAt": "created_at",
        "updatedAt": "updated_at",
    }

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    author_id: Mapped[str | None] = mapped_column(Text, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    author_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    title: Mapped[str] = mapped_column(Text, default="", nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    image_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    cloudinary_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    ingredients: Mapped[list[Any]] = jsonb_list()
    steps: Mapped[list[Any]] = jsonb_list()
    category: Mapped[str | None] = mapped_column(Text, nullable=True)
    duration_minutes: Mapped[float | None] = mapped_column(Float, nullable=True)
    status: Mapped[str] = mapped_column(Text, default="pending", nullable=False)
    published: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    likes_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    comments_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    favorites_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    extra: Mapped[dict[str, Any]] = jsonb_dict()


class RecipeLike(Base):
    __tablename__ = "recipe_likes"

    _field_map = {"recipeId": "recipe_id", "userId": "user_id"}

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    recipe_id: Mapped[str] = mapped_column(Text, ForeignKey("recipes.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id: Mapped[str] = mapped_column(Text, nullable=False)
    extra: Mapped[dict[str, Any]] = jsonb_dict()

    __table_args__ = (UniqueConstraint("recipe_id", "user_id", name="uq_recipe_like"),)


class RecipeComment(TimestampMixin, Base):
    __tablename__ = "recipe_comments"

    _field_map = {
        "recipeId": "recipe_id",
        "userId": "user_id",
        "authorName": "author_name",
        "text": "text",
        "createdAt": "created_at",
        "updatedAt": "updated_at",
    }

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    recipe_id: Mapped[str] = mapped_column(Text, ForeignKey("recipes.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    author_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    text: Mapped[str] = mapped_column(Text, default="", nullable=False)
    parent_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    extra: Mapped[dict[str, Any]] = jsonb_dict()


class RecipeIndex(TimestampMixin, Base):
    """Index sémantique du menu/RAG : embedding pgvector(512) par recette."""

    __tablename__ = "recipe_index"

    _field_map = {
        "recipeId": "recipe_id",
        "embedding": "embedding",
        "model": "model",
        "configTag": "config_tag",
        "textHash": "text_hash",
        "indexedAt": "indexed_at",
        "createdAt": "created_at",
        "updatedAt": "updated_at",
    }

    id: Mapped[str] = mapped_column(Text, ForeignKey("recipes.id", ondelete="CASCADE"), primary_key=True)
    recipe_id: Mapped[str] = mapped_column(Text, nullable=False, unique=True, index=True)
    embedding: Mapped[list[float] | None] = mapped_column(Vector(EMBED_DIMS), nullable=True)
    model: Mapped[str | None] = mapped_column(Text, nullable=True)
    config_tag: Mapped[str | None] = mapped_column(Text, nullable=True)
    text_hash: Mapped[str | None] = mapped_column(Text, nullable=True)
    indexed_at: Mapped[Any] = mapped_column(DateTime(timezone=True), nullable=True)
    extra: Mapped[dict[str, Any]] = jsonb_dict()


class BlogPost(TimestampMixin, Base):
    __tablename__ = "blog_posts"

    _field_map = {
        "authorId": "author_id",
        "authorName": "author_name",
        "title": "title",
        "body": "body",
        "content": "content",
        "imageId": "image_id",
        "cloudinaryId": "cloudinary_id",
        "status": "status",
        "likesCount": "likes_count",
        "commentsCount": "comments_count",
        "createdAt": "created_at",
        "updatedAt": "updated_at",
    }

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    author_id: Mapped[str | None] = mapped_column(Text, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    author_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    title: Mapped[str] = mapped_column(Text, default="", nullable=False)
    body: Mapped[str | None] = mapped_column(Text, nullable=True)
    content: Mapped[str | None] = mapped_column(Text, nullable=True)
    image_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    cloudinary_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(Text, default="published", nullable=False, index=True)
    likes_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    comments_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    extra: Mapped[dict[str, Any]] = jsonb_dict()


class BlogLike(Base):
    __tablename__ = "blog_likes"
    __table_args__ = (UniqueConstraint("post_id", "user_id", name="uq_blog_like"),)

    _field_map = {"postId": "post_id", "userId": "user_id"}

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    post_id: Mapped[str] = mapped_column(Text, ForeignKey("blog_posts.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id: Mapped[str] = mapped_column(Text, nullable=False)
    extra: Mapped[dict[str, Any]] = jsonb_dict()


class BlogComment(TimestampMixin, Base):
    __tablename__ = "blog_comments"

    _field_map = {
        "postId": "post_id",
        "userId": "user_id",
        "authorName": "author_name",
        "text": "text",
        "createdAt": "created_at",
        "updatedAt": "updated_at",
    }

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    post_id: Mapped[str] = mapped_column(Text, ForeignKey("blog_posts.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    author_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    text: Mapped[str] = mapped_column(Text, default="", nullable=False)
    parent_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    extra: Mapped[dict[str, Any]] = jsonb_dict()


class Follow(TimestampMixin, Base):
    __tablename__ = "follows"
    __table_args__ = (UniqueConstraint("follower_id", "target_id", name="uq_follow_pair"),)

    _field_map = {
        "followerId": "follower_id",
        "targetId": "target_id",
        "createdAt": "created_at",
        "updatedAt": "updated_at",
    }

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    follower_id: Mapped[str] = mapped_column(Text, nullable=False, index=True)
    target_id: Mapped[str] = mapped_column(Text, nullable=False, index=True)
    extra: Mapped[dict[str, Any]] = jsonb_dict()


class Report(TimestampMixin, Base):
    __tablename__ = "reports"

    _field_map = {
        "reporterId": "reporter_id",
        "targetType": "target_type",
        "targetId": "target_id",
        "recipeId": "recipe_id",
        "reason": "reason",
        "status": "status",
        "createdAt": "created_at",
        "updatedAt": "updated_at",
    }

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    reporter_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    target_type: Mapped[str | None] = mapped_column(Text, nullable=True)
    target_id: Mapped[str | None] = mapped_column(Text, nullable=True, index=True)
    recipe_id: Mapped[str | None] = mapped_column(Text, nullable=True, index=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(Text, default="open", nullable=False, index=True)
    extra: Mapped[dict[str, Any]] = jsonb_dict()


class CustomEmoji(TimestampMixin, Base):
    __tablename__ = "custom_emojis"

    _field_map = {
        "imageId": "image_id",
        "cloudinaryId": "cloudinary_id",
        "animated": "animated",
        "createdBy": "created_by",
        "createdAt": "created_at",
        "updatedAt": "updated_at",
    }

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    image_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    cloudinary_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    animated: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    extra: Mapped[dict[str, Any]] = jsonb_dict()
