"""Modération des comptes et de l'équipe, côté serveur (PostgreSQL/Neon).

Remplace les `updateDoc(doc(db, 'users', uid), ...)` du front (clients, équipe,
profil livreur, certification). Toutes les lectures/écritures passent par les
repositories SQLAlchemy dans la session de la requête.
"""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.errors import AppError
from app.core.firebase_auth import AuthUser
from app.core.rate_limit import RateLimiter
from app.core.security import current_user, has_module_access
from app.repositories.catalog import CourierRepository
from app.repositories.commerce import OrderRepository, SettingsRepository
from app.repositories.users import PublicProfileRepository, UserRepository
from app.services.notify import create_notification
from app.services.pricing.referral import points_entry, referral_config

router = APIRouter()
_limiter = RateLimiter()
logger = logging.getLogger("yamarche.users")

UID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
ADMIN_MODULES = {
    "support", "retours", "attente", "clients", "moderation", "signalements",
    "bannieres", "annonces", "blog", "promos", "diffusion", "commandes",
    "produits", "categories", "fournisseurs", "livraisons", "paiement",
}
COURIER_MODULE = "mes_livraisons"
ALL_MODULES = ADMIN_MODULES | {COURIER_MODULE}
STAFF_ROLES = ("vendeur", "admin")


def _clip(value: Any, length: int) -> str:
    return " ".join(str(value or "").split())[:length]


def _valid_phone(value: Any) -> bool:
    return isinstance(value, str) and 6 <= len(value.strip()) <= 25


def _valid_legal_name(value: Any) -> bool:
    return isinstance(value, str) and 2 <= len(value.strip()) <= 80


async def _actor(session: AsyncSession, user: AuthUser) -> tuple[dict[str, Any], bool]:
    doc = await UserRepository(session).get_dict(user.uid)
    if not doc or doc.get("status") != "active" or doc.get("role") not in STAFF_ROLES:
        raise AppError(403, "Réservé à l’équipe Yâmarché.", "FORBIDDEN")
    return doc, doc.get("isOwner") is True


async def _require_modules(session: AsyncSession, user: AuthUser, modules: list[str]) -> dict[str, Any]:
    doc, _ = await _actor(session, user)
    if not has_module_access(doc, modules):
        raise AppError(403, "Module non autorisé.", "FORBIDDEN")
    return doc


async def _require_owner(session: AsyncSession, user: AuthUser) -> dict[str, Any]:
    doc, is_owner = await _actor(session, user)
    if not is_owner:
        raise AppError(403, "Réservé à l’admin principal.", "FORBIDDEN")
    return doc


async def _notify(uid: str, title: str, desc: str, ntype: str, created_by: str, meta: dict[str, Any] | None = None) -> None:
    if not uid or uid == "guest":
        return
    try:
        await create_notification(
            audience="users",
            recipients=[uid],
            ntype=ntype,
            title=title,
            desc=desc,
            created_by=created_by,
            meta=meta,
        )
    except Exception as exc:  # la mutation est déjà commitée : la notification est secondaire
        logger.warning("notification utilisateur échouée pour %s : %s", uid, exc)


@router.patch("/users/{uid}")
async def update_user(
    request: Request,
    uid: str,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    if not _limiter.allow(f"users:{user.uid}", 60, 60_000):
        raise AppError(429, "Trop de tentatives, réessayez dans une minute.", "RATE")
    if not UID_RE.fullmatch(uid):
        raise AppError(400, "Compte invalide.", "BAD_REQUEST")
    body = await request.json()
    if not isinstance(body, dict):
        raise AppError(400, "Requête invalide.", "INVALID")
    action = body.get("action")
    users = UserRepository(session)
    target = await users.get_dict(uid)
    if target is None:
        raise AppError(404, "Compte introuvable.", "NOT_FOUND")

    now = datetime.now(UTC)
    patch: dict[str, Any] = {"updatedAt": now}
    notification: tuple[str, str] | None = None

    if action == "whitelist":
        await _require_modules(session, user, ["clients", "attente"])
        if uid == user.uid:
            raise AppError(400, "Vous ne pouvez pas modifier votre propre accès.", "INVALID")
        enabled = body.get("whitelisted") is True
        patch.update(
            {
                "whitelisted": enabled,
                "whitelistedAt": now if enabled else None,
                "whitelistedBy": user.uid if enabled else None,
            }
        )
        if enabled:
            notification = (
                "Bienvenue sur Yâmarché",
                "Votre accès est ouvert : vous pouvez maintenant commander.",
            )

    elif action == "status":
        await _require_modules(session, user, ["clients"])
        if uid == user.uid:
            raise AppError(400, "Vous ne pouvez pas suspendre votre propre compte.", "INVALID")
        status = body.get("status")
        if status not in ("active", "suspended"):
            raise AppError(400, "Statut invalide.", "INVALID")
        patch["status"] = status
        notification = (
            "Compte suspendu" if status == "suspended" else "Compte réactivé",
            "Votre compte a été suspendu par l’équipe Yâmarché."
            if status == "suspended"
            else "Votre compte a été réactivé, bon retour !",
        )

    elif action == "identity":
        await _require_modules(session, user, ["clients"])
        changed = False
        if "legalName" in body:
            if not _valid_legal_name(body["legalName"]):
                raise AppError(400, "Nom invalide.", "INVALID")
            patch["legalName"] = _clip(body["legalName"], 80)
            changed = True
        if "phone" in body:
            if not _valid_phone(body["phone"]):
                raise AppError(400, "Téléphone invalide.", "INVALID")
            patch["phone"] = _clip(body["phone"], 25)
            changed = True
        if not changed:
            raise AppError(400, "Aucune modification.", "INVALID")

    elif action == "role":
        await _require_owner(session, user)
        if uid == user.uid:
            raise AppError(400, "Vous ne pouvez pas modifier votre propre rôle.", "INVALID")
        role = body.get("role")
        if role not in (*STAFF_ROLES, "client"):
            raise AppError(400, "Rôle invalide.", "INVALID")
        patch["role"] = role
        if role == "vendeur":
            patch["modules"] = []
        else:
            patch["modules"] = None
            patch["courierId"] = None
        notification = (
            "Ajouté à l’équipe" if role == "vendeur" else "Retiré de l’équipe",
            "Attribuez-lui des modules dans « Équipe & accès »."
            if role == "vendeur"
            else "Votre compte client est rétabli.",
        )

    elif action == "modules":
        await _require_owner(session, user)
        if uid == user.uid:
            raise AppError(400, "Vous ne pouvez pas modifier vos propres modules.", "INVALID")
        if target.get("isOwner") is True:
            raise AppError(400, "L’admin principal ne peut pas être retiré ici.", "INVALID")
        modules = body.get("modules")
        if not isinstance(modules, list):
            raise AppError(400, "Modules invalides.", "INVALID")
        clean = list(dict.fromkeys(str(m) for m in modules if isinstance(m, str) and m in ALL_MODULES))
        patch["modules"] = clean
        if target.get("role") not in STAFF_ROLES:
            patch["role"] = "vendeur"
            notification = (
                "Ajouté à l’équipe",
                f"{len(clean)} module(s) attribué(s) : attribuez vos accès dans « Équipe & accès ».",
            )

    elif action == "courier":
        await _require_owner(session, user)
        if uid == user.uid:
            raise AppError(400, "Vous ne pouvez pas modifier votre propre profil.", "INVALID")
        courier_id = body.get("courierId")
        if not isinstance(courier_id, str) or not UID_RE.fullmatch(courier_id):
            raise AppError(400, "Fiche livreur invalide.", "INVALID")
        courier = await CourierRepository(session).get_dict(courier_id)
        if not courier or courier.get("active") is False:
            raise AppError(404, "Fiche livreur introuvable.", "NOT_FOUND")
        patch.update({"role": "vendeur", "modules": [COURIER_MODULE], "courierId": courier_id})
        notification = (
            "Vous êtes livreur",
            f"Vous ne verrez que les commandes qui vous sont assignées ({courier.get('name') or ''}).",
        )

    elif action == "certified":
        await _require_modules(session, user, ["clients", "moderation"])
        if uid == user.uid:
            raise AppError(400, "Vous ne pouvez pas modifier votre propre certification.", "INVALID")
        verified = body.get("verified") is True
        profiles = PublicProfileRepository(session)
        profile = await profiles.get_dict(uid)
        if profile is None:
            raise AppError(404, "Ce compte n’a pas encore de profil public.", "NOT_FOUND")
        await profiles.update_dict(
            uid,
            {
                "verified": verified,
                "verifiedAt": now if verified else None,
                "verifiedBy": user.uid if verified else None,
            },
        )
        await session.commit()
        if verified:
            await _notify(
                uid,
                "Votre compte est certifié",
                "Vous avez maintenant le badge bleu et pouvez utiliser une photo de profil animée.",
                "community",
                user.uid,
                {"userId": uid},
            )
        return {"ok": True, "verified": verified}

    else:
        raise AppError(400, "Action inconnue.", "INVALID")

    await users.update_dict(uid, patch)
    await session.commit()
    if notification:
        await _notify(uid, notification[0], notification[1], "admin", user.uid)
    return {"ok": True, "uid": uid}


@router.post("/users/referral-reward")
async def reward_referrer(
    request: Request,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Récompense le parrain après la première commande livrée du filleul.

    Appelé par le livreur ou l'équipe après validation de la livraison : l'écriture
    sur les comptes clients est ainsi faite par le serveur, pas par le client.
    """
    if not _limiter.allow(f"referral-reward:{user.uid}", 30, 60_000):
        raise AppError(429, "Trop de tentatives, réessayez dans une minute.", "RATE")
    body = await request.json()
    if not isinstance(body, dict):
        raise AppError(400, "Requête invalide.", "INVALID")
    users = UserRepository(session)
    actor = await users.get_dict(user.uid)
    if (
        not actor
        or actor.get("status") != "active"
        or actor.get("role") not in STAFF_ROLES
    ):
        raise AppError(403, "Réservé à l’équipe Yâmarché.", "FORBIDDEN")

    order_id = body.get("orderId")
    if not isinstance(order_id, str) or not UID_RE.fullmatch(order_id):
        raise AppError(400, "Commande invalide.", "BAD_REQUEST")
    orders = OrderRepository(session)
    order = await orders.get_dict(order_id)
    if not order or order.get("status") != "delivered":
        raise AppError(400, "La commande n’est pas livrée.", "INVALID")
    buyer_uid = order.get("userId")
    if not isinstance(buyer_uid, str) or buyer_uid == "guest":
        return {"ok": True, "skipped": "client sans compte"}

    buyer = await users.get_dict(buyer_uid)
    if not buyer or not buyer.get("referredBy") or buyer.get("referralRewarded"):
        return {"ok": True, "skipped": "pas de parrain à récompenser"}
    referrer_uid = str(buyer["referredBy"])
    if referrer_uid == buyer_uid:
        return {"ok": True, "skipped": "auto-parrainage"}

    referrer = await users.get_dict(referrer_uid)
    if referrer is None:
        return {"ok": True, "skipped": "parrain introuvable"}

    earlier = await orders.list_for_user(buyer_uid, limit=1000)
    if any(o.status == "delivered" and o.id != order_id for o in earlier):
        return {"ok": True, "skipped": "commande déjà récompensée"}

    settings = await SettingsRepository(session).get_data("app")
    points = int(referral_config(settings or {}).get("pointsPerReferral", 50))
    if points <= 0:
        return {"ok": True, "skipped": "parrainage désactivé"}

    label = f"Parrainage : {buyer.get('displayName') or 'un filleul'}"
    entry = points_entry(type_="referral", points=points, label=label, order_id=order_id)
    history = list(referrer.get("pointsHistory") or [])
    history.append(entry)
    await users.update_dict(
        referrer_uid,
        {"points": int(referrer.get("points") or 0) + points, "pointsHistory": history},
    )
    await users.update_dict(buyer_uid, {"referralRewarded": True})
    await session.commit()
    await _notify(
        referrer_uid,
        "Parrainage récompensé",
        f"+{points} points : {buyer.get('displayName') or 'votre filleul'} a reçu sa première commande.",
        "admin",
        user.uid,
        {"orderId": order_id},
    )
    return {"ok": True, "points": points, "referrerId": referrer_uid}
