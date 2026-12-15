"""Communauté : profils publics, recettes, blog, abonnements, signalements, emojis (PostgreSQL)."""

from __future__ import annotations

import re
import secrets
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, Header, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.errors import AppError
from app.core.firebase_auth import AuthUser, verify_id_token
from app.core.rate_limit import RateLimiter
from app.core.security import current_user, get_user_doc, has_module_access
from app.models.base import model_to_dict
from app.repositories.community import (
    BlogCommentRepository,
    BlogLikeRepository,
    BlogPostRepository,
    CustomEmojiRepository,
    FollowRepository,
    RecipeCommentRepository,
    RecipeLikeRepository,
    RecipeRepository,
    ReportRepository,
)
from app.repositories.users import PublicProfileRepository

router = APIRouter()
_limiter = RateLimiter()

ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
RECIPE_CATEGORIES = {"entrée", "plat", "dessert", "boisson"}
REPORT_REASONS = [
    "Contenu inapproprié", "Spam ou publicité", "Propos offensants ou haineux",
    "Recette copiée sans autorisation", "Informations fausses ou dangereuses", "Autre",
]
EMOJI_NAME_RE = re.compile(r"^:[a-z0-9_+-]{1,30}:$")


def _clip(value: Any, length: int) -> str:
    return " ".join(str(value or "").split())[:length]


def _text(value: Any, maximum: int) -> str:
    return str(value or "").strip()[:maximum]


def _str_list(value: Any, maximum: int, count: int) -> list[str]:
    items = value if isinstance(value, list) else []
    return [str(x).strip()[:maximum] for x in items if str(x).strip()][:count]


def _pos_int(value: Any) -> int | None:
    if value in ("", None):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return max(0, round(number)) if number == number else None


async def _optional_user(authorization: str | None = Header(default=None)) -> AuthUser | None:
    token = authorization[7:].strip() if authorization and authorization.lower().startswith("bearer ") else None
    if not token:
        return None
    return await verify_id_token(token)


async def _actor(session: AsyncSession, user: AuthUser) -> dict[str, Any]:
    doc = await get_user_doc(user.uid, session)
    if not doc:
        raise AppError(404, "Compte introuvable.", "NOT_FOUND")
    return doc


def _is_active(doc: dict[str, Any]) -> bool:
    return doc.get("status") == "active" and (doc.get("role") in ("vendeur", "admin") or doc.get("whitelisted") is True)


async def _require_active(session: AsyncSession, user: AuthUser) -> dict[str, Any]:
    doc = await _actor(session, user)
    if not _is_active(doc):
        raise AppError(403, "Compte non autorisé.", "FORBIDDEN")
    return doc


async def _require_module(session: AsyncSession, user: AuthUser, modules: list[str]) -> dict[str, Any]:
    doc = await _actor(session, user)
    if doc.get("status") != "active" or doc.get("role") not in ("vendeur", "admin") or not has_module_access(doc, modules):
        raise AppError(403, "Module non autorisé.", "FORBIDDEN")
    return doc


async def _is_certified(session: AsyncSession, uid: str) -> bool:
    profile = await PublicProfileRepository(session).get_dict(uid)
    return bool(profile and profile.get("verified") is True)


def _recipe_visible(recipe: dict[str, Any], user: AuthUser | None, *, moderation: bool = False) -> bool:
    status = recipe.get("status")
    if not status or status == "published":
        return True
    if moderation:
        return True
    return user is not None and recipe.get("authorId") == user.uid and status in ("pending", "rejected")


# ── Profils publics ──────────────────────────────────────────────────────────

@router.get("/public-profiles")
async def list_public_profiles(
    request: Request,
    user: AuthUser | None = Depends(_optional_user),
    ids: str = Query(default=""),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    if (request.query_params.get("verified") or "") == "1":
        if user is None:
            raise AppError(401, "Connexion requise.", "AUTH")
        doc = await get_user_doc(user.uid, session)
        if not doc or doc.get("status") != "active" or not has_module_access(doc, ["clients", "moderation"]):
            raise AppError(403, "Module non autorisé.", "FORBIDDEN")
        verified_items = await PublicProfileRepository(session).list_where(limit=5000, verified=True)
        return {"items": [model_to_dict(obj) for obj in verified_items]}
    wanted = [x.strip() for x in ids.split(",") if x.strip()][:100]
    repo = PublicProfileRepository(session)
    items: list[dict[str, Any]] = []
    for uid in wanted:
        found = await repo.get_dict(uid)
        if found is not None:
            items.append(found)
    return {"items": items}


@router.get("/public-profiles/{uid}")
async def get_public_profile(uid: str, session: AsyncSession = Depends(get_session)) -> dict[str, Any]:
    found = await PublicProfileRepository(session).get_dict(uid)
    if found is None:
        raise AppError(404, "Profil introuvable.", "NOT_FOUND")
    return found


@router.post("/public-profiles/me")
async def upsert_my_profile(
    request: Request,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    body = await request.json() if request.headers.get("content-type", "").startswith("application/json") else {}
    body = body if isinstance(body, dict) else {}
    repo = PublicProfileRepository(session)
    display_name = _clip(body.get("displayName"), 80) or "Utilisateur"
    avatar_id = str(body.get("avatarId") or "")[:200]
    existing = await repo.get(user.uid)
    if existing is None:
        created = await repo.create_dict(
            {"displayName": display_name, "avatarId": avatar_id, "followersCount": 0, "verified": False}, user.uid
        )
        await session.commit()
        return model_to_dict(created)
    patch: dict[str, Any] = {}
    if existing.display_name != display_name:
        patch["displayName"] = display_name
    if (existing.avatar_id or "") != avatar_id:
        patch["avatarId"] = avatar_id
    if patch:
        await repo.update_dict(user.uid, patch)
        await session.commit()
    current = await repo.get_dict(user.uid)
    assert current is not None
    return current


@router.patch("/public-profiles/me")
async def patch_my_profile(
    request: Request,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    body = await request.json()
    if not isinstance(body, dict):
        raise AppError(400, "Requête invalide.", "INVALID")
    repo = PublicProfileRepository(session)
    if await repo.get(user.uid) is None:
        await upsert_my_profile(request, user, session)  # type: ignore[arg-type]
    patch: dict[str, Any] = {}
    if "bio" in body:
        patch["bio"] = _text(body["bio"], 200)
    if "displayName" in body:
        patch["displayName"] = _clip(body["displayName"], 80)
    if "avatarId" in body:
        patch["avatarId"] = str(body["avatarId"] or "")[:200]
    if patch:
        await repo.update_dict(user.uid, patch)
        await session.commit()
    current = await repo.get_dict(user.uid)
    assert current is not None
    return current


# ── Recettes ─────────────────────────────────────────────────────────────────

def _recipe_payload(body: dict[str, Any]) -> dict[str, Any]:
    titre = _text(body.get("titre"), 120)
    if len(titre) < 3:
        raise AppError(400, "Donnez un titre à votre recette (3 caractères minimum).", "INVALID")
    categorie = str(body.get("categorie") or "")
    if categorie not in RECIPE_CATEGORIES:
        raise AppError(400, "Choisissez une catégorie.", "INVALID")
    rows: list[dict[str, Any]] = []
    raw_ingredients = body.get("ingredients")
    ingredient_items: list[Any] = raw_ingredients if isinstance(raw_ingredients, list) else []
    for item in ingredient_items:
        if isinstance(item, str):
            rows.append({"text": _text(item, 140), "productId": ""})
        elif isinstance(item, dict):
            rows.append({"text": _text(item.get("text"), 140), "productId": _text(item.get("productId"), 64)})
    rows = [r for r in rows if r["text"]][:40]
    if not rows:
        raise AppError(400, "Ajoutez au moins un ingrédient.", "INVALID")
    etapes = _str_list(body.get("etapes"), 600, 30)
    if not etapes:
        raise AppError(400, "Ajoutez au moins une étape de préparation.", "INVALID")
    tags_raw = body.get("tags")
    tags = _str_list(tags_raw.split(",") if isinstance(tags_raw, str) else tags_raw, 30, 8)
    return {
        "titre": titre,
        "categorie": categorie,
        "description": _text(body.get("description"), 600),
        "tempsPrep": _pos_int(body.get("tempsPrep")),
        "tempsCuisson": _pos_int(body.get("tempsCuisson")),
        "portions": _pos_int(body.get("portions")),
        "cloudinaryId": str(body.get("cloudinaryId") or "")[:200],
        "tags": [t.lower() for t in tags],
        "ingredients": [r["text"] for r in rows],
        "ingredientRefs": [r["productId"] for r in rows],
        "etapes": etapes,
        "image": "",
        "source": "community",
    }


@router.get("/recipes")
async def list_recipes(
    request: Request,
    user: AuthUser | None = Depends(_optional_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    repo = RecipeRepository(session)
    status_param = (request.query_params.get("status") or "").strip()
    mine = (request.query_params.get("mine") or "") == "1"
    author_id = (request.query_params.get("authorId") or "").strip()
    moderation = False
    if status_param:
        if user is None:
            raise AppError(403, "Module non autorisé.", "FORBIDDEN")
        doc = await get_user_doc(user.uid, session)
        moderation = doc is not None and doc.get("status") == "active" and doc.get("role") in ("vendeur", "admin") and has_module_access(doc, ["moderation"])
        if not moderation:
            raise AppError(403, "Module non autorisé.", "FORBIDDEN")
        merged: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for one_status in [s.strip() for s in status_param.split(",") if s.strip()]:
            for obj in await repo.list_by_status(one_status, limit=500):
                data = model_to_dict(obj)
                if data["id"] not in seen_ids:
                    seen_ids.add(data["id"])
                    merged.append(data)
        return {"items": merged}
    if mine and user is not None:
        items = await repo.list_by_author(user.uid, limit=500)
        return {"items": [model_to_dict(obj) for obj in items]}
    if author_id:
        items = await repo.list_by_author(author_id, limit=500)
    else:
        items = await repo.list_where(limit=1000)
    out = [model_to_dict(obj) for obj in items if _recipe_visible(model_to_dict(obj), user)]
    return {"items": out}


@router.get("/recipes/{recipe_id}")
async def get_recipe(
    recipe_id: str,
    user: AuthUser | None = Depends(_optional_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    found = await RecipeRepository(session).get_dict(recipe_id)
    if found is None:
        raise AppError(404, "Recette introuvable.", "NOT_FOUND")
    moderation = False
    if user is not None:
        doc = await get_user_doc(user.uid, session)
        moderation = bool(doc) and has_module_access(doc, ["moderation"])
    if not _recipe_visible(found, user, moderation=moderation):
        raise AppError(404, "Recette introuvable.", "NOT_FOUND")
    return found


@router.post("/recipes")
async def create_recipe(
    request: Request,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    if not _limiter.allow(f"recipes:{user.uid}", 20, 60_000):
        raise AppError(429, "Trop de recettes, réessayez dans une minute.", "RATE")
    doc = await _require_active(session, user)
    body = await request.json()
    if not isinstance(body, dict):
        raise AppError(400, "Requête invalide.", "INVALID")
    payload = _recipe_payload(body)
    author_name = _clip(body.get("authorName") or doc.get("displayName") or doc.get("legalName"), 80) or "Utilisateur"
    status = "published" if await _is_certified(session, user.uid) else "pending"
    recipe_id = secrets.token_hex(10)
    created = await RecipeRepository(session).create_dict(
        {
            **payload,
            "status": status,
            "published": status == "published",
            "authorId": user.uid,
            "authorName": author_name,
            "authorAvatarId": str(body.get("authorAvatarId") or "")[:200],
            "likesCount": 0,
            "commentsCount": 0,
            "favoritesCount": 0,
        },
        recipe_id,
    )
    await session.commit()
    return model_to_dict(created)


@router.patch("/recipes/{recipe_id}")
async def update_recipe(
    recipe_id: str,
    request: Request,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    body = await request.json()
    if not isinstance(body, dict):
        raise AppError(400, "Requête invalide.", "INVALID")
    repo = RecipeRepository(session)
    obj = await repo.get(recipe_id)
    if obj is None:
        raise AppError(404, "Recette introuvable.", "NOT_FOUND")
    current = model_to_dict(obj)
    is_author = current.get("authorId") == user.uid
    doc = await get_user_doc(user.uid, session)
    is_moderation = doc is not None and doc.get("status") == "active" and doc.get("role") in ("vendeur", "admin") and has_module_access(doc, ["moderation"])
    if not is_author and not is_moderation:
        raise AppError(403, "Action non autorisée.", "FORBIDDEN")

    if is_moderation and not is_author and "titre" not in body:
        # Modération directe : seuls les champs de modération sont acceptés ici.
        patch: dict[str, Any] = {}
        for field in ("status", "rejectionReason", "moderatedBy"):
            if field in body:
                patch[field] = body[field]
        if "status" in body:
            patch["moderatedAt"] = datetime.now(UTC)
            patch["published"] = body["status"] == "published"
        if patch:
            await repo.update_dict(recipe_id, patch)
            await session.commit()
        updated = await repo.get_dict(recipe_id)
        assert updated is not None
        return updated

    payload = _recipe_payload(body)
    before = current.get("status") or "published"
    patch = dict(payload)
    after = before
    if before != "hidden":
        after = "published" if await _is_certified(session, user.uid) else "pending"
        if after != before:
            patch.update({"status": after, "published": after == "published", "rejectionReason": None, "moderatedAt": None, "moderatedBy": None})
    await repo.update_dict(recipe_id, patch)
    await session.commit()
    updated = await repo.get_dict(recipe_id)
    assert updated is not None
    return updated


@router.post("/recipes/{recipe_id}/moderate")
async def moderate_recipe(
    recipe_id: str,
    request: Request,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await _require_module(session, user, ["moderation"])
    body = await request.json()
    if not isinstance(body, dict):
        raise AppError(400, "Requête invalide.", "INVALID")
    repo = RecipeRepository(session)
    if await repo.get(recipe_id) is None:
        raise AppError(404, "Recette introuvable.", "NOT_FOUND")
    approve = body.get("approve") is True
    if approve:
        patch = {"status": "published", "published": True, "moderatedAt": datetime.now(UTC), "moderatedBy": user.uid, "rejectionReason": None}
    else:
        reason = _text(body.get("reason"), 300)
        if len(reason) < 5:
            raise AppError(400, "Indiquez le motif du refus (5 caractères minimum).", "INVALID")
        patch = {"status": "rejected", "published": False, "rejectionReason": reason, "moderatedAt": datetime.now(UTC), "moderatedBy": user.uid}
    await repo.update_dict(recipe_id, patch)
    await session.commit()
    updated = await repo.get_dict(recipe_id)
    assert updated is not None
    return updated


@router.delete("/recipes/{recipe_id}")
async def delete_recipe(
    recipe_id: str,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    repo = RecipeRepository(session)
    current = await repo.get_dict(recipe_id)
    if current is None:
        raise AppError(404, "Recette introuvable.", "NOT_FOUND")
    doc = await get_user_doc(user.uid, session)
    is_moderation = bool(doc) and has_module_access(doc, ["moderation"])
    if current.get("authorId") != user.uid and not is_moderation:
        raise AppError(403, "Action non autorisée.", "FORBIDDEN")
    await repo.delete(recipe_id)
    await session.commit()
    return {"ok": True}


@router.post("/recipes/{recipe_id}/like")
async def like_recipe(
    recipe_id: str,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await _require_active(session, user)
    recipes = RecipeRepository(session)
    recipe = await recipes.get(recipe_id)
    if recipe is None:
        raise AppError(404, "Recette introuvable.", "NOT_FOUND")
    likes = RecipeLikeRepository(session)
    like_id = f"{recipe_id}:{user.uid}"
    if await likes.get(like_id) is None:
        await likes.create_dict({"recipeId": recipe_id, "userId": user.uid}, like_id)
        recipe.likes_count = int(recipe.likes_count or 0) + 1
    await session.commit()
    return {"ok": True, "liked": True, "likesCount": recipe.likes_count}


@router.delete("/recipes/{recipe_id}/like")
async def unlike_recipe(
    recipe_id: str,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    recipes = RecipeRepository(session)
    recipe = await recipes.get(recipe_id)
    if recipe is None:
        raise AppError(404, "Recette introuvable.", "NOT_FOUND")
    likes = RecipeLikeRepository(session)
    if await likes.get(f"{recipe_id}:{user.uid}") is not None:
        await likes.delete(f"{recipe_id}:{user.uid}")
        recipe.likes_count = max(0, int(recipe.likes_count or 0) - 1)
    await session.commit()
    return {"ok": True, "liked": False, "likesCount": recipe.likes_count}


@router.get("/recipes/{recipe_id}/comments")
async def list_recipe_comments(
    recipe_id: str,
    user: AuthUser | None = Depends(_optional_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    recipe = await RecipeRepository(session).get_dict(recipe_id)
    if recipe is None or not _recipe_visible(recipe, user):
        raise AppError(404, "Recette introuvable.", "NOT_FOUND")
    items = await RecipeCommentRepository(session).list_for_recipe(recipe_id)
    dicts = [model_to_dict(obj) for obj in items]
    dicts.sort(key=lambda d: str(d.get("createdAt") or ""))
    return {"items": dicts}


@router.post("/recipes/{recipe_id}/comments")
async def create_recipe_comment(
    recipe_id: str,
    request: Request,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    if not _limiter.allow(f"recipe-comments:{user.uid}", 30, 60_000):
        raise AppError(429, "Trop de commentaires, réessayez dans une minute.", "RATE")
    doc = await _require_active(session, user)
    body = await request.json()
    if not isinstance(body, dict):
        raise AppError(400, "Requête invalide.", "INVALID")
    recipe = await RecipeRepository(session).get_dict(recipe_id)
    if recipe is None or not _recipe_visible(recipe, user):
        raise AppError(404, "Recette introuvable.", "NOT_FOUND")
    text = _text(body.get("text"), 1000)
    if not text:
        raise AppError(400, "Écrivez un commentaire.", "INVALID")
    reply_to = body.get("replyTo") if isinstance(body.get("replyTo"), dict) else None
    parent_id = None
    if reply_to:
        parent_id = str(reply_to.get("parentId") or reply_to.get("id") or "")[:64] or None
    created = await RecipeCommentRepository(session).create_dict(
        {
            "recipeId": recipe_id,
            "userId": user.uid,
            "authorId": user.uid,
            "authorName": _clip(body.get("authorName") or doc.get("displayName") or doc.get("legalName"), 80) or "Utilisateur",
            "authorAvatarId": str(body.get("authorAvatarId") or "")[:200],
            "text": text,
            "parentId": parent_id,
            "replyToName": str(reply_to.get("authorName"))[:80] if reply_to and reply_to.get("authorName") else None,
            "replyToId": str(reply_to.get("authorId"))[:64] if reply_to and reply_to.get("authorId") else None,
            "likedBy": [],
            "createdAt": datetime.now(UTC),
        },
        secrets.token_hex(10),
    )
    await session.commit()
    return model_to_dict(created)


@router.patch("/recipes/{recipe_id}/comments/{comment_id}")
async def update_recipe_comment(
    recipe_id: str,
    comment_id: str,
    request: Request,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    body = await request.json()
    if not isinstance(body, dict):
        raise AppError(400, "Requête invalide.", "INVALID")
    repo = RecipeCommentRepository(session)
    obj = await repo.get(comment_id)
    if obj is None or obj.recipe_id != recipe_id or (obj.user_id != user.uid and getattr(obj, "extra", {}).get("authorId") != user.uid):
        raise AppError(404, "Commentaire introuvable.", "NOT_FOUND")
    text = _text(body.get("text"), 1000)
    if not text:
        raise AppError(400, "Écrivez un commentaire.", "INVALID")
    updated = await repo.update_dict(comment_id, {"text": text})
    await session.commit()
    return model_to_dict(updated)


@router.delete("/recipes/{recipe_id}/comments/{comment_id}")
async def delete_recipe_comment(
    recipe_id: str,
    comment_id: str,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    repo = RecipeCommentRepository(session)
    obj = await repo.get(comment_id)
    if obj is None or obj.recipe_id != recipe_id:
        raise AppError(404, "Commentaire introuvable.", "NOT_FOUND")
    is_author = obj.user_id == user.uid or (obj.extra or {}).get("authorId") == user.uid
    doc = await get_user_doc(user.uid, session)
    is_moderation = bool(doc) and has_module_access(doc, ["moderation", "signalements"])
    if not is_author and not is_moderation:
        raise AppError(403, "Action non autorisée.", "FORBIDDEN")
    await repo.delete(comment_id)
    await session.commit()
    return {"ok": True}


@router.post("/recipes/{recipe_id}/comments/{comment_id}/like")
async def like_recipe_comment(
    recipe_id: str,
    comment_id: str,
    request: Request,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    body = await request.json() if request.headers.get("content-type", "").startswith("application/json") else {}
    liked = bool(body.get("liked")) if isinstance(body, dict) else False
    repo = RecipeCommentRepository(session)
    obj = await repo.get(comment_id)
    if obj is None or obj.recipe_id != recipe_id:
        raise AppError(404, "Commentaire introuvable.", "NOT_FOUND")
    current = model_to_dict(obj)
    liked_by = list(current.get("likedBy") or [])
    if liked and user.uid not in liked_by:
        liked_by.append(user.uid)
    if not liked and user.uid in liked_by:
        liked_by.remove(user.uid)
    updated = await repo.update_dict(comment_id, {"likedBy": liked_by})
    await session.commit()
    return model_to_dict(updated)


# ── Blog ─────────────────────────────────────────────────────────────────────

@router.get("/blog-posts")
async def list_blog_posts(
    user: AuthUser | None = Depends(_optional_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    items = await BlogPostRepository(session).list_where(limit=500)
    out = []
    for obj in items:
        data = model_to_dict(obj)
        if data.get("status") in (None, "published") or (user and data.get("authorId") == user.uid):
            out.append(data)
    return {"items": out}


@router.get("/blog-posts/{post_id}")
async def get_blog_post(
    post_id: str,
    user: AuthUser | None = Depends(_optional_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    found = await BlogPostRepository(session).get_dict(post_id)
    if found is None:
        raise AppError(404, "Article introuvable.", "NOT_FOUND")
    if found.get("status") not in (None, "published") and not (user and found.get("authorId") == user.uid):
        raise AppError(404, "Article introuvable.", "NOT_FOUND")
    return found


@router.post("/blog-posts")
async def create_blog_post(
    request: Request,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    doc = await _require_module(session, user, ["blog"])
    body = await request.json()
    if not isinstance(body, dict):
        raise AppError(400, "Requête invalide.", "INVALID")
    title = _text(body.get("title"), 200)
    content = str(body.get("content") or body.get("body") or "")
    if len(title) < 3 or len(content.strip()) < 10:
        raise AppError(400, "Titre et contenu requis.", "INVALID")
    status_value = body.get("status") if body.get("status") in ("published", "draft") else "published"
    created = await BlogPostRepository(session).create_dict(
        {
            "authorId": user.uid,
            "authorName": _clip(doc.get("displayName") or doc.get("legalName"), 80) or "Yâmarché",
            "title": title,
            "body": content[:20000],
            "content": content[:20000],
            "imageId": str(body.get("imageId") or "")[:200],
            "cloudinaryId": str(body.get("cloudinaryId") or "")[:200],
            "status": status_value,
            **({"publishedAt": datetime.now(UTC)} if status_value == "published" else {}),
            "likesCount": 0,
            "commentsCount": 0,
        },
        secrets.token_hex(10),
    )
    await session.commit()
    return model_to_dict(created)


@router.patch("/blog-posts/{post_id}")
async def update_blog_post(
    post_id: str,
    request: Request,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    doc = await get_user_doc(user.uid, session)
    is_staff = doc is not None and doc.get("status") == "active" and doc.get("role") in ("vendeur", "admin") and has_module_access(doc, ["blog"])
    repo = BlogPostRepository(session)
    current = await repo.get_dict(post_id)
    if current is None:
        raise AppError(404, "Article introuvable.", "NOT_FOUND")
    if not is_staff and current.get("authorId") != user.uid:
        raise AppError(403, "Action non autorisée.", "FORBIDDEN")
    body = await request.json()
    if not isinstance(body, dict):
        raise AppError(400, "Requête invalide.", "INVALID")
    patch: dict[str, Any] = {}
    if "title" in body:
        patch["title"] = _text(body["title"], 200)
    if "content" in body or "body" in body:
        content = str(body.get("content") or body.get("body") or "")[:20000]
        patch["content"] = content
        patch["body"] = content
    for field in ("imageId", "cloudinaryId"):
        if field in body:
            patch[field] = str(body[field] or "")[:200]
    if "status" in body and body["status"] in ("published", "draft"):
        patch["status"] = body["status"]
        if body["status"] == "published" and not current.get("publishedAt"):
            patch["publishedAt"] = datetime.now(UTC)
    if patch:
        await repo.update_dict(post_id, patch)
        await session.commit()
    updated = await repo.get_dict(post_id)
    assert updated is not None
    return updated


@router.delete("/blog-posts/{post_id}")
async def delete_blog_post(
    post_id: str,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    doc = await get_user_doc(user.uid, session)
    is_staff = bool(doc) and has_module_access(doc, ["blog"])
    repo = BlogPostRepository(session)
    current = await repo.get_dict(post_id)
    if current is None:
        raise AppError(404, "Article introuvable.", "NOT_FOUND")
    if not is_staff and current.get("authorId") != user.uid:
        raise AppError(403, "Action non autorisée.", "FORBIDDEN")
    await repo.delete(post_id)
    await session.commit()
    return {"ok": True}


@router.post("/blog-posts/{post_id}/like")
async def like_blog_post(
    post_id: str,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await _require_active(session, user)
    posts = BlogPostRepository(session)
    post = await posts.get(post_id)
    if post is None:
        raise AppError(404, "Article introuvable.", "NOT_FOUND")
    likes = BlogLikeRepository(session)
    like_id = f"{post_id}:{user.uid}"
    if await likes.get(like_id) is None:
        await likes.create_dict({"postId": post_id, "userId": user.uid}, like_id)
        post.likes_count = int(post.likes_count or 0) + 1
    await session.commit()
    return {"ok": True, "liked": True, "likesCount": post.likes_count}


@router.delete("/blog-posts/{post_id}/like")
async def unlike_blog_post(
    post_id: str,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    posts = BlogPostRepository(session)
    post = await posts.get(post_id)
    if post is None:
        raise AppError(404, "Article introuvable.", "NOT_FOUND")
    likes = BlogLikeRepository(session)
    if await likes.get(f"{post_id}:{user.uid}") is not None:
        await likes.delete(f"{post_id}:{user.uid}")
        post.likes_count = max(0, int(post.likes_count or 0) - 1)
    await session.commit()
    return {"ok": True, "liked": False, "likesCount": post.likes_count}


@router.get("/blog-posts/{post_id}/comments")
async def list_blog_comments(post_id: str, session: AsyncSession = Depends(get_session)) -> dict[str, Any]:
    if await BlogPostRepository(session).get(post_id) is None:
        raise AppError(404, "Article introuvable.", "NOT_FOUND")
    items = await BlogCommentRepository(session).list_for_post(post_id)
    return {"items": [model_to_dict(obj) for obj in items]}


@router.post("/blog-posts/{post_id}/comments")
async def create_blog_comment(
    post_id: str,
    request: Request,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    doc = await _require_active(session, user)
    body = await request.json()
    if not isinstance(body, dict):
        raise AppError(400, "Requête invalide.", "INVALID")
    if await BlogPostRepository(session).get(post_id) is None:
        raise AppError(404, "Article introuvable.", "NOT_FOUND")
    text = _text(body.get("text"), 1000)
    if not text:
        raise AppError(400, "Écrivez un commentaire.", "INVALID")
    created = await BlogCommentRepository(session).create_dict(
        {
            "postId": post_id,
            "userId": user.uid,
            "authorId": user.uid,
            "authorName": _clip(doc.get("displayName") or doc.get("legalName"), 80) or "Utilisateur",
            "text": text,
            "createdAt": datetime.now(UTC),
        },
        secrets.token_hex(10),
    )
    await session.commit()
    return model_to_dict(created)


@router.delete("/blog-posts/{post_id}/comments/{comment_id}")
async def delete_blog_comment(
    post_id: str,
    comment_id: str,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    repo = BlogCommentRepository(session)
    obj = await repo.get(comment_id)
    if obj is None or obj.post_id != post_id:
        raise AppError(404, "Commentaire introuvable.", "NOT_FOUND")
    doc = await get_user_doc(user.uid, session)
    is_author = obj.user_id == user.uid or (obj.extra or {}).get("authorId") == user.uid
    is_staff = bool(doc) and has_module_access(doc, ["blog", "moderation"])
    if not is_author and not is_staff:
        raise AppError(403, "Action non autorisée.", "FORBIDDEN")
    await repo.delete(comment_id)
    await session.commit()
    return {"ok": True}


# ── Abonnements, signalements, emojis ────────────────────────────────────────

@router.get("/follows")
async def list_follows(
    request: Request,
    user: AuthUser | None = Depends(_optional_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    repo = FollowRepository(session)
    follower_id = (request.query_params.get("followerId") or "").strip()
    target_id = (request.query_params.get("targetId") or "").strip()
    if target_id:
        items = await repo.list_followers(target_id, limit=500)
    elif follower_id:
        items = await repo.list_following(follower_id, limit=500)
    else:
        items = await repo.list_where(limit=500)
    return {"items": [model_to_dict(obj) for obj in items]}


@router.post("/follows/{target_id}")
async def follow_user(
    target_id: str,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await _require_active(session, user)
    if target_id == user.uid:
        raise AppError(400, "Vous ne pouvez pas vous abonner à vous-même.", "INVALID")
    profiles = PublicProfileRepository(session)
    profile = await profiles.get(target_id)
    if profile is None:
        raise AppError(404, "Profil introuvable.", "NOT_FOUND")
    follows = FollowRepository(session)
    follow_id = f"{user.uid}_{target_id}"
    if await follows.get(follow_id) is None:
        await follows.create_dict({"followerId": user.uid, "targetId": target_id}, follow_id)
        profile.followers_count = int(profile.followers_count or 0) + 1
    await session.commit()
    return {"ok": True, "following": True, "followersCount": profile.followers_count}


@router.delete("/follows/{target_id}")
async def unfollow_user(
    target_id: str,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    follows = FollowRepository(session)
    follow_id = f"{user.uid}_{target_id}"
    removed = await follows.delete(follow_id)
    if removed:
        profile = await PublicProfileRepository(session).get(target_id)
        if profile is not None:
            profile.followers_count = max(0, int(profile.followers_count or 0) - 1)
    await session.commit()
    return {"ok": True, "following": False}


@router.post("/reports")
async def create_report(
    request: Request,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    if not _limiter.allow(f"reports:{user.uid}", 20, 60_000):
        raise AppError(429, "Trop de signalements, réessayez dans une minute.", "RATE")
    await _require_active(session, user)
    body = await request.json()
    if not isinstance(body, dict):
        raise AppError(400, "Requête invalide.", "INVALID")
    reason = str(body.get("reason") or "")
    if reason not in REPORT_REASONS:
        raise AppError(400, "Choisissez un motif.", "INVALID")
    rtype = str(body.get("type") or "")[:30]
    target_id = str(body.get("targetId") or "")[:100]
    if not rtype or not target_id:
        raise AppError(400, "Cible invalide.", "INVALID")
    report_id = f"{user.uid}_{rtype}_{target_id}"
    repo = ReportRepository(session)
    if await repo.get(report_id) is not None:
        raise AppError(409, "Vous avez déjà signalé ce contenu. Merci, nous l’examinons.", "DUPLICATE")
    created = await repo.create_dict(
        {
            "type": rtype,
            "targetId": target_id,
            "recipeId": body.get("recipeId"),
            "targetLabel": _text(body.get("targetLabel"), 140),
            "reason": reason,
            "details": _text(body.get("details"), 500),
            "status": "open",
            "reporterId": user.uid,
            "reporterName": _clip(body.get("reporterName"), 80),
        },
        report_id,
    )
    await session.commit()
    return model_to_dict(created)


@router.get("/reports")
async def list_reports(
    request: Request,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await _require_module(session, user, ["signalements"])
    status_param = (request.query_params.get("status") or "").strip()
    repo = ReportRepository(session)
    items = await repo.list_where(limit=500, status=status_param) if status_param else await repo.list_where(limit=500)
    return {"items": [model_to_dict(obj) for obj in items]}


@router.patch("/reports/{report_id}")
async def patch_report(
    report_id: str,
    request: Request,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await _require_module(session, user, ["signalements"])
    body = await request.json()
    if not isinstance(body, dict):
        raise AppError(400, "Requête invalide.", "INVALID")
    repo = ReportRepository(session)
    if await repo.get(report_id) is None:
        raise AppError(404, "Signalement introuvable.", "NOT_FOUND")
    patch: dict[str, Any] = {}
    if "status" in body:
        if body["status"] not in ("open", "resolved"):
            raise AppError(400, "Statut invalide.", "INVALID")
        patch["status"] = body["status"]
    if patch:
        await repo.update_dict(report_id, patch)
        await session.commit()
    updated = await repo.get_dict(report_id)
    assert updated is not None
    return updated


@router.get("/custom-emojis")
async def list_custom_emojis(session: AsyncSession = Depends(get_session)) -> dict[str, Any]:
    items = await CustomEmojiRepository(session).list_where(limit=500)
    return {"items": [model_to_dict(obj) for obj in items]}


@router.post("/custom-emojis")
async def create_custom_emoji(
    request: Request,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await _require_active(session, user)
    if not await _is_certified(session, user.uid):
        raise AppError(403, "La création d'emojis est réservée aux comptes certifiés.", "FORBIDDEN")
    body = await request.json()
    if not isinstance(body, dict):
        raise AppError(400, "Requête invalide.", "INVALID")
    name = str(body.get("name") or "").strip()
    if not EMOJI_NAME_RE.fullmatch(name):
        raise AppError(400, "Nom d'emoji invalide.", "INVALID")
    repo = CustomEmojiRepository(session)
    if await repo.get(name) is not None:
        raise AppError(409, "Cet emoji existe déjà.", "DUPLICATE")
    created = await repo.create_dict(
        {
            "imageId": str(body.get("imageId") or body.get("cloudinaryId") or "")[:200],
            "cloudinaryId": str(body.get("cloudinaryId") or body.get("imageId") or "")[:200],
            "animated": body.get("animated") is True,
            "createdBy": user.uid,
            "ownerId": user.uid,
            "ownerName": _clip(body.get("ownerName"), 80),
        },
        name,
    )
    await session.commit()
    return model_to_dict(created)


@router.delete("/custom-emojis/{name}")
async def delete_custom_emoji(
    name: str,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    repo = CustomEmojiRepository(session)
    obj = await repo.get(name)
    if obj is None:
        raise AppError(404, "Emoji introuvable.", "NOT_FOUND")
    doc = await get_user_doc(user.uid, session)
    is_staff = bool(doc) and has_module_access(doc, ["moderation"])
    if obj.created_by != user.uid and not is_staff:
        raise AppError(403, "Action non autorisée.", "FORBIDDEN")
    await repo.delete(name)
    await session.commit()
    return {"ok": True}


@router.get("/recipes/{recipe_id}/like")
async def recipe_like_status(
    recipe_id: str,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    found = await RecipeLikeRepository(session).get(f"{recipe_id}:{user.uid}")
    return {"liked": found is not None}


@router.get("/blog-posts/{post_id}/like")
async def blog_like_status(
    post_id: str,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    found = await BlogLikeRepository(session).get(f"{post_id}:{user.uid}")
    return {"liked": found is not None}


@router.get("/follows/{target_id}/status")
async def follow_status(
    target_id: str,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    found = await FollowRepository(session).get(f"{user.uid}_{target_id}")
    return {"following": found is not None}
