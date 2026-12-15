"""Profil courant et sous-ressources du compte connecté (PostgreSQL/Neon)."""

from __future__ import annotations

import re
from typing import Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.errors import AppError
from app.core.firebase_auth import AuthUser
from app.core.rate_limit import RateLimiter
from app.core.security import current_user
from app.models.accounts import UserAddress, UserFavorite
from app.models.base import model_apply, model_to_dict
from app.repositories.commerce import ReferralCodeRepository
from app.repositories.community import RecipeRepository
from app.repositories.users import (
    UserAddressRepository,
    UserFavoriteRepository,
    UserPlanningRepository,
    UserRepository,
)

router = APIRouter()
_limiter = RateLimiter()

ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
REFERRAL_CODE_RE = re.compile(r"^[A-Z0-9-]{3,40}$")


def _clip(value: Any, length: int) -> str:
    return " ".join(str(value or "").split())[:length]


def _valid_phone(value: Any) -> bool:
    return isinstance(value, str) and 6 <= len(value.strip()) <= 25


def _valid_legal_name(value: Any) -> bool:
    return isinstance(value, str) and 2 <= len(value.strip()) <= 80


async def _get_or_create(session: AsyncSession, user: AuthUser, data: dict[str, Any]) -> dict[str, Any]:
    users = UserRepository(session)
    existing = await users.get_dict(user.uid)
    if existing is not None:
        return existing
    display_name = _clip(data.get("displayName") or user.display_name or "", 80)
    payload: dict[str, Any] = {
        "email": (user.email or "").strip().lower() or None,
        "displayName": display_name,
        "role": "client",
        "status": "active",
        "whitelisted": False,
        "points": 0,
    }
    if data.get("legalName") is not None:
        if not _valid_legal_name(data["legalName"]):
            raise AppError(400, "Nom invalide.", "INVALID")
        payload["legalName"] = _clip(data["legalName"], 80)
    if data.get("phone") is not None:
        if not _valid_phone(data["phone"]):
            raise AppError(400, "Téléphone invalide.", "INVALID")
        payload["phone"] = _clip(data["phone"], 25)
    for field in ("legalAcceptedAt", "legalVersion"):
        if data.get(field) is not None:
            payload[field] = data[field]
    try:
        await users.create_dict(payload, user.uid)
        await session.commit()
    except IntegrityError:
        await session.rollback()
        existing = await users.get_dict(user.uid)
        if existing is not None:
            return existing
        raise
    created = await users.get_dict(user.uid)
    assert created is not None
    return created


def _apply_identity_rules(current: dict[str, Any], patch: dict[str, Any]) -> None:
    """Téléphone/nom réel : première saisie uniquement (règle historique)."""
    if "phone" in patch and patch["phone"] is not None:
        if current.get("phone") and str(current["phone"]).strip() and patch["phone"] != current.get("phone"):
            raise AppError(400, "Le téléphone du compte ne se modifie pas ici : contactez le support.", "INVALID")
        if not _valid_phone(patch["phone"]):
            raise AppError(400, "Téléphone invalide.", "INVALID")
        patch["phone"] = _clip(patch["phone"], 25)
    if "legalName" in patch and patch["legalName"] is not None:
        if current.get("legalName") and str(current["legalName"]).strip() and patch["legalName"] != current.get("legalName"):
            raise AppError(400, "Le nom du compte ne se modifie pas ici : contactez le support.", "INVALID")
        if not _valid_legal_name(patch["legalName"]):
            raise AppError(400, "Nom invalide.", "INVALID")
        patch["legalName"] = _clip(patch["legalName"], 80)


@router.get("/me")
async def get_me(
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Profil du compte connecté (créé à la première lecture si absent)."""
    return await _get_or_create(session, user, {})


@router.post("/me")
async def create_me(
    request: Request,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    body = await request.json() if request.headers.get("content-type", "").startswith("application/json") else {}
    body = body if isinstance(body, dict) else {}
    return await _get_or_create(session, user, body)


@router.patch("/me")
async def patch_me(
    request: Request,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    if not _limiter.allow(f"me:{user.uid}", 60, 60_000):
        raise AppError(429, "Trop de tentatives, réessayez dans une minute.", "RATE")
    body = await request.json()
    if not isinstance(body, dict):
        raise AppError(400, "Requête invalide.", "INVALID")
    current = await _get_or_create(session, user, {})
    patch: dict[str, Any] = {}

    if "displayName" in body:
        name = _clip(body["displayName"], 80)
        if not name:
            raise AppError(400, "Nom d'affichage invalide.", "INVALID")
        patch["displayName"] = name
    if "avatarId" in body:
        patch["avatarId"] = str(body["avatarId"] or "")[:200]
    for field in ("legalName", "phone"):
        if field in body:
            patch[field] = body[field]
    _apply_identity_rules(current, patch)

    if "presented" in body and isinstance(body["presented"], dict):
        merged = dict(current.get("presented") or {})
        for key, value in list(body["presented"].items())[:50]:
            if isinstance(key, str) and isinstance(value, bool):
                merged[key] = value
        patch["presented"] = merged
    if body.get("clearFavoriteIds") is True:
        patch["favoriteIds"] = None

    if "referredBy" in body or "referredByCode" in body:
        if current.get("referredBy"):
            raise AppError(400, "Parrainage déjà enregistré.", "INVALID")
        referred_by = body.get("referredBy")
        if not isinstance(referred_by, str) or not ID_RE.fullmatch(referred_by) or referred_by == user.uid:
            raise AppError(400, "Code de parrainage invalide.", "INVALID")
        if await UserRepository(session).get(referred_by) is None:
            raise AppError(400, "Code de parrainage invalide.", "INVALID")
        patch["referredBy"] = referred_by
        if isinstance(body.get("referredByCode"), str):
            patch["referredByCode"] = body["referredByCode"][:40]

    if patch:
        await UserRepository(session).update_dict(user.uid, patch)
        await session.commit()
    updated = await UserRepository(session).get_dict(user.uid)
    assert updated is not None
    return updated


@router.post("/me/referral-code")
async def create_referral_code(
    request: Request,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    body = await request.json()
    if not isinstance(body, dict):
        raise AppError(400, "Requête invalide.", "INVALID")
    code = str(body.get("code") or "").strip().upper()
    if not REFERRAL_CODE_RE.fullmatch(code):
        raise AppError(400, "Code invalide.", "INVALID")
    current = await _get_or_create(session, user, {})
    if current.get("referralCode"):
        return {"ok": True, "code": current["referralCode"], "existing": True}
    codes = ReferralCodeRepository(session)
    try:
        await codes.create_dict({"userId": user.uid}, code)
        await UserRepository(session).update_dict(user.uid, {"referralCode": code})
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise AppError(409, "Ce code existe déjà.", "DUPLICATE") from exc
    return {"ok": True, "code": code}


@router.get("/referral-codes/{code}")
async def get_referral_code(
    code: str,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    found = await ReferralCodeRepository(session).get_dict(code.upper())
    if found is None:
        raise AppError(404, "Code introuvable.", "NOT_FOUND")
    return found


def _address_payload(body: dict[str, Any], partial: bool = False) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if not partial or "label" in body:
        label = _clip(body.get("label"), 40)
        if len(label) < 2:
            raise AppError(400, "Donnez un nom à cette adresse (ex. Maison).", "INVALID")
        out["label"] = label
    if not partial or "name" in body:
        out["name"] = _clip(body.get("name"), 160) or "Position choisie sur la carte"
    if "details" in body or not partial:
        out["details"] = _clip(body.get("details"), 200)
    for field, bounds in (("lat", 90), ("lng", 180)):
        if not partial or field in body:
            try:
                value = float(body.get(field))  # type: ignore[arg-type]
            except (TypeError, ValueError) as exc:
                raise AppError(400, "Choisissez la position sur la carte.", "INVALID") from exc
            if abs(value) > bounds:
                raise AppError(400, "Position invalide.", "INVALID")
            out[field] = value
    if "isDefault" in body:
        out["isDefault"] = body["isDefault"] is True
    return out


async def _unset_other_defaults(session: AsyncSession, user_id: str, keep_id: str | None) -> None:
    repo = UserAddressRepository(session)
    for addr in await repo.list_for_user(user_id):
        if addr.id != keep_id and addr.is_default:
            addr.is_default = False


@router.get("/me/addresses")
async def list_addresses(
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await _get_or_create(session, user, {})
    items = await UserAddressRepository(session).list_for_user(user.uid)
    return {"items": [model_to_dict(obj) for obj in items]}


@router.post("/me/addresses")
async def create_address(
    request: Request,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    if not _limiter.allow(f"me-addresses:{user.uid}", 30, 60_000):
        raise AppError(429, "Trop de tentatives, réessayez dans une minute.", "RATE")
    body = await request.json()
    if not isinstance(body, dict):
        raise AppError(400, "Requête invalide.", "INVALID")
    await _get_or_create(session, user, {})
    repo = UserAddressRepository(session)
    existing = await repo.list_for_user(user.uid)
    if len(existing) >= 5:
        raise AppError(400, "Vous pouvez enregistrer 5 adresses au maximum.", "INVALID")
    payload = _address_payload(body)
    wants_default = body.get("isDefault") is True or not existing
    payload["isDefault"] = wants_default
    obj = await repo.create_for_user(user.uid, payload)
    if wants_default:
        await _unset_other_defaults(session, user.uid, obj.id)
    await session.commit()
    return model_to_dict(obj)


@router.patch("/me/addresses/{address_id}")
async def update_address(
    address_id: str,
    request: Request,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    body = await request.json()
    if not isinstance(body, dict):
        raise AppError(400, "Requête invalide.", "INVALID")
    obj = await session.get(UserAddress, address_id)
    if obj is None or obj.user_id != user.uid:
        raise AppError(404, "Adresse introuvable.", "NOT_FOUND")
    payload = _address_payload(body, partial=True)
    model_apply(obj, payload)
    await session.flush()
    if payload.get("isDefault") is True:
        await _unset_other_defaults(session, user.uid, obj.id)
    await session.commit()
    return model_to_dict(obj)


@router.delete("/me/addresses/{address_id}")
async def delete_address(
    address_id: str,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    repo = UserAddressRepository(session)
    obj = await session.get(UserAddress, address_id)
    if obj is None or obj.user_id != user.uid:
        raise AppError(404, "Adresse introuvable.", "NOT_FOUND")
    was_default = bool(obj.is_default)
    await repo.delete(address_id)
    await session.flush()
    if was_default:
        remaining = await repo.list_for_user(user.uid)
        if remaining:
            newest = max(remaining, key=lambda a: a.created_at.timestamp() if a.created_at else 0)
            newest.is_default = True
    await session.commit()
    return {"ok": True}


@router.get("/me/favorites")
async def list_favorites(
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    items = await UserFavoriteRepository(session).list_for_user(user.uid)
    return {
        "items": [
            {"id": obj.item_id, "kind": obj.kind, "createdAt": obj.created_at.isoformat() if obj.created_at else None}
            for obj in items
        ]
    }


@router.put("/me/favorites/{item_id}")
async def put_favorite(
    item_id: str,
    request: Request,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    body = await request.json() if request.headers.get("content-type", "").startswith("application/json") else {}
    kind = str((body or {}).get("kind") or "product")[:20] if isinstance(body, dict) else "product"
    repo = UserFavoriteRepository(session)
    existed = await session.get(UserFavorite, (user.uid, item_id)) is not None
    await repo.set_favorite(user.uid, item_id, kind)
    if kind == "recipe" and not existed:
        recipe = await RecipeRepository(session).get(item_id)
        if recipe is not None:
            recipe.favorites_count = int(recipe.favorites_count or 0) + 1
    await session.commit()
    return {"ok": True, "id": item_id, "kind": kind}


@router.delete("/me/favorites/{item_id}")
async def remove_favorite(
    item_id: str,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    repo = UserFavoriteRepository(session)
    existed = await session.get(UserFavorite, (user.uid, item_id))
    removed = await repo.remove_favorite(user.uid, item_id)
    if removed and existed is not None and existed.kind == "recipe":
        recipe = await RecipeRepository(session).get(item_id)
        if recipe is not None:
            recipe.favorites_count = max(0, int(recipe.favorites_count or 0) - 1)
    await session.commit()
    return {"ok": True, "removed": removed}


@router.get("/me/plannings")
async def list_plannings(
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    items = await UserPlanningRepository(session).list_for_user(user.uid)
    out: list[dict[str, Any]] = []
    for item in items:
        data = dict(item.get("data") or {})
        data["id"] = item["id"]
        out.append(data)
    return {"items": out}


@router.put("/me/plannings/{planning_id}")
async def save_planning(
    planning_id: str,
    request: Request,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    if not ID_RE.fullmatch(planning_id):
        raise AppError(400, "Planning invalide.", "BAD_REQUEST")
    body = await request.json()
    if not isinstance(body, dict):
        raise AppError(400, "Requête invalide.", "INVALID")
    await UserPlanningRepository(session).save_for_user(user.uid, planning_id, body)
    await session.commit()
    return {"ok": True, "id": planning_id}


@router.delete("/me/plannings/{planning_id}")
async def delete_planning(
    planning_id: str,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    repo = UserPlanningRepository(session)
    obj = await repo.get(planning_id)
    if obj is not None and obj.user_id == user.uid:
        await repo.delete(planning_id)
        await session.commit()
    return {"ok": True}
