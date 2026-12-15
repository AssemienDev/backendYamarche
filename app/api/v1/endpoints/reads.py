"""Endpoints de lecture (et annonces/tickets) pour le frontend sans Firestore.

Publics : produits, catégories, bannières, réglages, annonces.
Cloisonnés par module : fournisseurs, livreurs, prix d'achat, utilisateurs,
commandes, retours, codes promo personnels, tickets.
"""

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
from app.core.security import current_user, get_user_doc, has_module_access, is_courier_user
from app.models.base import model_to_dict
from app.repositories.catalog import (
    BannerRepository,
    CategoryRepository,
    CourierRepository,
    ProductCostRepository,
    ProductRepository,
    PromoCodeRepository,
    SupplierRepository,
)
from app.repositories.commerce import (
    DeliveryCodeRepository,
    OrderRepository,
    ReturnRepository,
    SettingsRepository,
    WaitlistRepository,
)
from app.repositories.live import (
    AnnouncementRepository,
    CartReminderRepository,
    NotificationRepository,
    PushTokenRepository,
    TicketMessageRepository,
    TicketRepository,
)
from app.repositories.users import UserRepository

router = APIRouter()
_limiter = RateLimiter()

ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
FULL_STAFF_MODULES = [
    "support", "retours", "attente", "clients", "moderation", "signalements", "bannieres", "annonces",
    "blog", "promos", "diffusion", "commandes", "produits", "categories", "fournisseurs", "livraisons", "paiement",
]
TRACKING_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"


async def _optional_user(authorization: str | None = Header(default=None)) -> AuthUser | None:
    token = None
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
    if not token:
        return None
    return await verify_id_token(token)


def _clip(value: Any, length: int) -> str:
    return " ".join(str(value or "").split())[:length]


async def _actor(session: AsyncSession, user: AuthUser) -> dict[str, Any]:
    doc = await get_user_doc(user.uid, session)
    if not doc:
        raise AppError(404, "Compte introuvable.", "NOT_FOUND")
    return doc


async def _require(session: AsyncSession, user: AuthUser, modules: list[str]) -> dict[str, Any]:
    doc = await _actor(session, user)
    if doc.get("status") != "active" or doc.get("role") not in ("vendeur", "admin") or not has_module_access(doc, modules):
        raise AppError(403, "Module non autorisé.", "FORBIDDEN")
    return doc


def _is_active(doc: dict[str, Any] | None) -> bool:
    if not doc or doc.get("status") != "active":
        return False
    return doc.get("role") in ("vendeur", "admin") or doc.get("whitelisted") is True


def _can_read_orders(doc: dict[str, Any]) -> bool:
    return has_module_access(doc, ["commandes", "livraisons", "retours", "clients", "paiement"])


def _can_read_returns(doc: dict[str, Any]) -> bool:
    return has_module_access(doc, ["retours", "clients", "commandes"])


def _can_read_users(doc: dict[str, Any]) -> bool:
    return has_module_access(doc, ["clients", "promos", "diffusion", "support"])


# ── Catalogue public ─────────────────────────────────────────────────────────

@router.get("/catalog/products")
async def list_products(session: AsyncSession = Depends(get_session)) -> dict[str, Any]:
    items = await ProductRepository(session).list_where(limit=1000)
    dicts = [model_to_dict(obj) for obj in items]
    dicts.sort(key=lambda d: str(d.get("name") or ""))
    return {"items": dicts}


@router.get("/catalog/products/{product_id}")
async def get_product(product_id: str, session: AsyncSession = Depends(get_session)) -> dict[str, Any]:
    found = await ProductRepository(session).get_dict(product_id)
    if found is None:
        raise AppError(404, "Produit introuvable.", "NOT_FOUND")
    return found


@router.get("/catalog/product-costs")
async def list_product_costs(
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await _require(session, user, ["produits"])
    items = await ProductCostRepository(session).list_where(limit=1000)
    return {"items": [model_to_dict(obj) for obj in items]}


@router.get("/catalog/categories")
async def list_categories(session: AsyncSession = Depends(get_session)) -> dict[str, Any]:
    items = await CategoryRepository(session).list_where(limit=500)
    return {"items": [model_to_dict(obj) for obj in items]}


@router.get("/catalog/banners")
async def list_banners(session: AsyncSession = Depends(get_session)) -> dict[str, Any]:
    items = await BannerRepository(session).list_ordered()
    return {"items": [model_to_dict(obj) for obj in items]}


@router.get("/settings/app")
async def get_settings(session: AsyncSession = Depends(get_session)) -> dict[str, Any]:
    return await SettingsRepository(session).get_dict("app")


@router.get("/catalog/suppliers")
async def list_suppliers(
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await _require(session, user, ["fournisseurs", "produits", "commandes"])
    items = await SupplierRepository(session).list_where(limit=500)
    return {"items": [model_to_dict(obj) for obj in items]}


@router.get("/catalog/couriers")
async def list_couriers(
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await _require(session, user, ["livraisons", "commandes"])
    items = await CourierRepository(session).list_where(limit=500)
    return {"items": [model_to_dict(obj) for obj in items]}


@router.get("/catalog/promos")
async def list_promos(
    user: AuthUser | None = Depends(_optional_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    promos = PromoCodeRepository(session)
    staff_all = False
    if user is not None:
        doc = await get_user_doc(user.uid, session)
        staff_all = bool(doc) and has_module_access(doc, ["promos", "commandes", "retours"])
    if staff_all:
        items = await promos.list_where(limit=500)
    else:
        items = await promos.list_public(limit=500)
    return {"items": [model_to_dict(obj) for obj in items]}


@router.get("/catalog/promos/{code}")
async def get_promo(
    code: str,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    found = await PromoCodeRepository(session).get_dict(code.upper())
    if found is None:
        raise AppError(404, "Code introuvable.", "NOT_FOUND")
    doc = await get_user_doc(user.uid, session)
    staff = bool(doc) and has_module_access(doc, ["promos", "commandes", "retours"])
    if not staff and found.get("userId") is not None and found.get("userId") != user.uid:
        raise AppError(404, "Code introuvable.", "NOT_FOUND")
    return found


# ── Utilisateurs ─────────────────────────────────────────────────────────────

@router.get("/users")
async def list_users(
    request: Request,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    doc = await _require(session, user, ["clients", "promos", "diffusion", "support"])
    users = UserRepository(session)
    email = (request.query_params.get("email") or "").strip().lower()
    if email:
        if doc.get("isOwner") is not True:
            raise AppError(403, "Réservé à l'admin principal.", "FORBIDDEN")
        found = await users.get_by_email(email)
        return {"items": [model_to_dict(found)] if found else []}
    role_param = (request.query_params.get("role") or "").strip()
    if role_param:
        roles = [r.strip() for r in role_param.split(",") if r.strip()]
        objs = []
        for role in roles:
            objs.extend(await users.list_where(limit=500, role=role))
        return {"items": [model_to_dict(obj) for obj in objs]}
    items = await users.list_where(limit=1000)
    return {"items": [model_to_dict(obj) for obj in items]}


@router.get("/users/{uid}")
async def get_user(
    uid: str,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    if uid != user.uid:
        doc = await get_user_doc(user.uid, session)
        if not doc or not _can_read_users(doc):
            raise AppError(404, "Compte introuvable.", "NOT_FOUND")
    found = await UserRepository(session).get_dict(uid)
    if found is None:
        raise AppError(404, "Compte introuvable.", "NOT_FOUND")
    return found


# ── Commandes & retours ──────────────────────────────────────────────────────

@router.get("/orders/mine")
async def list_my_orders(
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    items = await OrderRepository(session).list_for_user(user.uid, limit=500)
    return {"items": [model_to_dict(obj) for obj in items]}


@router.get("/orders")
async def list_orders(
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
    limit: int = Query(default=500, ge=1, le=1000),
) -> dict[str, Any]:
    doc = await _actor(session, user)
    orders = OrderRepository(session)
    if is_courier_user(doc):
        items = await orders.list_for_courier(str(doc.get("courierId")), limit=limit)
    elif _can_read_orders(doc):
        items = await orders.list_where(limit=limit)
    else:
        raise AppError(403, "Module non autorisé.", "FORBIDDEN")
    return {"items": [model_to_dict(obj) for obj in items]}


async def _readable_order(session: AsyncSession, user: AuthUser, order: dict[str, Any]) -> bool:
    if order.get("userId") == user.uid:
        return True
    doc = await get_user_doc(user.uid, session)
    if not doc:
        return False
    if _can_read_orders(doc):
        return True
    return is_courier_user(doc) and bool(doc.get("courierId")) and doc.get("courierId") == order.get("courierId")


@router.get("/orders/{order_id}")
async def get_order(
    order_id: str,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    found = await OrderRepository(session).get_dict(order_id)
    if found is None or not await _readable_order(session, user, found):
        raise AppError(404, "Commande introuvable.", "NOT_FOUND")
    return found


@router.get("/orders/{order_id}/delivery-code")
async def get_delivery_code(
    order_id: str,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    order = await OrderRepository(session).get_dict(order_id)
    if order is None or not await _readable_order(session, user, order):
        raise AppError(404, "Commande introuvable.", "NOT_FOUND")
    rec = await DeliveryCodeRepository(session).get_dict(order_id)
    if rec is None:
        raise AppError(404, "Aucun code pour cette commande.", "NOT_FOUND")
    return rec


@router.get("/returns")
async def list_returns(
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    doc = await _actor(session, user)
    if not _can_read_returns(doc):
        raise AppError(403, "Module non autorisé.", "FORBIDDEN")
    items = await ReturnRepository(session).list_where(limit=500)
    return {"items": [model_to_dict(obj) for obj in items]}


@router.get("/returns/{return_id}")
async def get_return(
    return_id: str,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    found = await ReturnRepository(session).get_dict(return_id)
    if found is None:
        raise AppError(404, "Demande introuvable.", "NOT_FOUND")
    if found.get("userId") == user.uid:
        return found
    doc = await get_user_doc(user.uid, session)
    if doc and _can_read_returns(doc):
        return found
    raise AppError(404, "Demande introuvable.", "NOT_FOUND")


# ── Notifications & push tokens ──────────────────────────────────────────────

def _notif_visible(doc: dict[str, Any] | None, user: AuthUser, notif: dict[str, Any]) -> bool:
    if notif.get("audience") == "all":
        return True
    if notif.get("audience") == "staff":
        return bool(doc) and has_module_access(doc, FULL_STAFF_MODULES)
    recipients = notif.get("recipientIds")
    return isinstance(recipients, list) and user.uid in recipients


@router.get("/notifications")
async def list_notifications(
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
    limit: int = Query(default=100, ge=1, le=500),
) -> dict[str, Any]:
    doc = await get_user_doc(user.uid, session)
    objs = await NotificationRepository(session).list_where(limit=500)
    visible = []
    for obj in objs:
        data = model_to_dict(obj)
        if _notif_visible(doc, user, data):
            visible.append((obj.created_at, data))
    visible.sort(key=lambda pair: pair[0].timestamp() if pair[0] else 0, reverse=True)
    return {"items": [data for _ts, data in visible[:limit]]}


@router.post("/notifications/{notification_id}/read")
async def mark_notification_read(
    notification_id: str,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    repo = NotificationRepository(session)
    found = await repo.get_dict(notification_id)
    if found is None:
        raise AppError(404, "Notification introuvable.", "NOT_FOUND")
    doc = await get_user_doc(user.uid, session)
    if not _notif_visible(doc, user, found):
        raise AppError(404, "Notification introuvable.", "NOT_FOUND")
    updated = await repo.mark_read(notification_id, user.uid)
    await session.commit()
    return {"ok": True, "readBy": updated.read_by}


@router.post("/push-tokens")
async def register_push_token(
    request: Request,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    body = await request.json()
    if not isinstance(body, dict):
        raise AppError(400, "Requête invalide.", "INVALID")
    token = str(body.get("token") or "").strip()
    if len(token) < 10 or len(token) > 500:
        raise AppError(400, "Jeton invalide.", "INVALID")
    repo = PushTokenRepository(session)
    obj = await repo.get(token)
    if obj is None:
        await repo.create_dict(
            {"token": token, "userId": user.uid, "platform": _clip(body.get("platform") or body.get("userAgent"), 200) or None},
            token,
        )
    else:
        obj.user_id = user.uid
        platform = _clip(body.get("platform") or body.get("userAgent"), 200)
        if platform:
            obj.platform = platform
    await session.commit()
    return {"ok": True}


@router.delete("/push-tokens/{token}")
async def unregister_push_token(
    token: str,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    repo = PushTokenRepository(session)
    obj = await repo.get(token)
    if obj is None or obj.user_id != user.uid:
        raise AppError(404, "Jeton introuvable.", "NOT_FOUND")
    await repo.delete(token)
    await session.commit()
    return {"ok": True}


# ── Annonces ─────────────────────────────────────────────────────────────────

def _validate_announcement(data: dict[str, Any], *, partial: bool = False) -> dict[str, Any]:
    out: dict[str, Any] = {}

    def need(field: str, maximum: int, minimum: int = 0) -> None:
        if partial and field not in data:
            return
        value = data.get(field)
        if not isinstance(value, str) or not (minimum <= len(value) <= maximum):
            raise AppError(400, f"Champ {field} invalide.", "INVALID")
        out[field] = value

    need("title", 80, 1)
    need("body", 1000, 1)
    for field, maximum in (("imageId", 200), ("imageFormat", 10), ("buttonLabel", 30), ("link", 500), ("endsAt", 10)):
        if field in data:
            need(field, maximum)
    if "linkType" in data:
        if data["linkType"] not in ("none", "page", "url"):
            raise AppError(400, "Type de lien invalide.", "INVALID")
        out["linkType"] = data["linkType"]
    if out.get("linkType") == "url" and out.get("link") and not re.fullmatch(r"https?://.+", out["link"]):
        raise AppError(400, "Adresse invalide.", "INVALID")
    if "active" in data:
        out["active"] = data["active"] is True
    if "popupAt" in data:
        value = data["popupAt"]
        if value is True:
            out["popupAt"] = datetime.now(UTC)
        elif isinstance(value, str) and value.strip():
            try:
                out["popupAt"] = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
            except ValueError as exc:
                raise AppError(400, "Date invalide.", "INVALID") from exc
        elif isinstance(value, datetime):
            out["popupAt"] = value
    return out


@router.get("/announcements")
async def list_announcements(session: AsyncSession = Depends(get_session)) -> dict[str, Any]:
    items = await AnnouncementRepository(session).list_where(limit=100)
    dicts = [model_to_dict(obj) for obj in items]
    dicts.sort(key=lambda d: str(d.get("createdAt") or ""), reverse=True)
    return {"items": dicts}


@router.post("/announcements")
async def create_announcement(
    request: Request,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await _require(session, user, ["annonces"])
    body = await request.json()
    if not isinstance(body, dict):
        raise AppError(400, "Requête invalide.", "INVALID")
    payload = _validate_announcement(body)
    payload.setdefault("popupAt", datetime.now(UTC))
    payload["createdBy"] = user.uid
    announcement_id = secrets.token_hex(10)
    created = await AnnouncementRepository(session).create_dict(payload, announcement_id)
    await session.commit()
    return model_to_dict(created)


@router.patch("/announcements/{announcement_id}")
async def update_announcement(
    announcement_id: str,
    request: Request,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await _require(session, user, ["annonces"])
    body = await request.json()
    if not isinstance(body, dict):
        raise AppError(400, "Requête invalide.", "INVALID")
    repo = AnnouncementRepository(session)
    if await repo.get(announcement_id) is None:
        raise AppError(404, "Annonce introuvable.", "NOT_FOUND")
    payload = _validate_announcement(body, partial=True)
    updated = await repo.update_dict(announcement_id, payload)
    await session.commit()
    return model_to_dict(updated)


@router.delete("/announcements/{announcement_id}")
async def delete_announcement(
    announcement_id: str,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await _require(session, user, ["annonces"])
    await AnnouncementRepository(session).delete(announcement_id)
    await session.commit()
    return {"ok": True}


# ── Rappel panier ────────────────────────────────────────────────────────────

@router.post("/cart-reminders")
async def upsert_cart_reminder(
    request: Request,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    doc = await get_user_doc(user.uid, session)
    if not _is_active(doc):
        raise AppError(403, "Compte non autorisé.", "FORBIDDEN")
    body = await request.json()
    if not isinstance(body, dict):
        raise AppError(400, "Requête invalide.", "INVALID")
    count, lines = body.get("count"), body.get("lines")
    if not isinstance(count, int) or not (0 < count <= 500) or not isinstance(lines, int) or not (0 < lines <= 200):
        raise AppError(400, "Instantané invalide.", "INVALID")
    names = body.get("names")
    if not isinstance(names, list) or len(names) > 3 or not all(isinstance(n, str) for n in names):
        raise AppError(400, "Instantané invalide.", "INVALID")
    total = body.get("total")
    if not isinstance(total, (int, float)):
        raise AppError(400, "Instantané invalide.", "INVALID")
    await CartReminderRepository(session).upsert_dict(
        {
            "userId": user.uid,
            "count": count,
            "lines": lines,
            "total": total,
            "names": [n[:40] for n in names],
            "updatedAt": datetime.now(UTC),
        },
        user.uid,
    )
    await session.commit()
    return {"ok": True}


@router.delete("/cart-reminders/me")
async def delete_cart_reminder(
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await CartReminderRepository(session).delete(user.uid)
    await session.commit()
    return {"ok": True}


@router.get("/waitlist")
async def list_waitlist(
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await _require(session, user, ["attente"])
    items = await WaitlistRepository(session).list_where(limit=1000)
    return {"items": [model_to_dict(obj) for obj in items]}


# ── Tickets de support ───────────────────────────────────────────────────────

def _tracking_number() -> str:
    return "SUP-" + "".join(secrets.choice(TRACKING_ALPHABET) for _ in range(8))


def _clean_attachments(raw: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if isinstance(raw, list):
        for item in raw[:4]:
            if isinstance(item, dict) and item.get("publicId") and item.get("type") in ("image", "video"):
                out.append(
                    {"publicId": str(item["publicId"])[:200], "type": str(item["type"]), "format": str(item.get("format") or "")[:20]}
                )
    return out


def _preview(text: str, attachments: list[dict[str, Any]]) -> str:
    if text:
        return " ".join(text.split())[:140]
    n = len(attachments)
    videos = sum(1 for a in attachments if a.get("type") == "video")
    if videos == n:
        return f"{n} vidéos" if n > 1 else "Vidéo"
    if videos == 0:
        return f"{n} photos" if n > 1 else "Photo"
    return f"{n} pièces jointes"


@router.get("/tickets")
async def list_tickets(
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    doc = await get_user_doc(user.uid, session)
    repo = TicketRepository(session)
    if doc and has_module_access(doc, ["support"]):
        items = await repo.list_where(limit=500)
    else:
        items = await repo.list_for_user(user.uid, limit=500)
    return {"items": [model_to_dict(obj) for obj in items]}


@router.post("/tickets")
async def create_ticket(
    request: Request,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    if not _limiter.allow(f"tickets:{user.uid}", 20, 60_000):
        raise AppError(429, "Trop de tickets, réessayez dans une minute.", "RATE")
    doc = await get_user_doc(user.uid, session)
    if not _is_active(doc):
        raise AppError(403, "Compte non autorisé.", "FORBIDDEN")
    body = await request.json()
    if not isinstance(body, dict):
        raise AppError(400, "Requête invalide.", "INVALID")
    subject = _clip(body.get("subject"), 120)
    text = str(body.get("text") or "").strip()[:2000]
    attachments = _clean_attachments(body.get("attachments"))
    if len(subject) < 3 or (not text and not attachments):
        raise AppError(400, "Renseignez un sujet et un message.", "INVALID")
    tracking = str(body.get("trackingNumber") or "").strip()
    if not tracking:
        tracking = _tracking_number()
    elif not (4 <= len(tracking) <= 20):
        raise AppError(400, "Numéro de suivi invalide.", "INVALID")
    user_name = str((doc or {}).get("legalName") or (doc or {}).get("displayName") or "Client")[:120]
    ticket_id = secrets.token_hex(10)
    now = datetime.now(UTC)
    created = await TicketRepository(session).create_dict(
        {
            "trackingNumber": tracking,
            "userId": user.uid,
            "userName": user_name,
            "userEmail": (doc or {}).get("email") or user.email or "",
            "subject": subject,
            "category": _clip(body.get("category"), 60) or "Autre",
            "status": "open",
            "lastMessage": _preview(text, attachments),
            "lastSender": "client",
            "unreadStaff": True,
            "unreadClient": False,
            "createdAt": now,
            "updatedAt": now,
        },
        ticket_id,
    )
    await TicketMessageRepository(session).create_dict(
        {
            "ticketId": ticket_id,
            "senderId": user.uid,
            "senderRole": "client",
            "senderName": user_name,
            "text": text,
            **({"attachments": attachments} if attachments else {}),
            "createdAt": now,
        },
        secrets.token_hex(10),
    )
    await session.commit()
    return model_to_dict(created)


async def _ticket_visible(session: AsyncSession, user: AuthUser, ticket: dict[str, Any]) -> bool:
    if ticket.get("userId") == user.uid:
        return True
    doc = await get_user_doc(user.uid, session)
    return bool(doc) and has_module_access(doc, ["support"])


@router.patch("/tickets/{ticket_id}")
async def patch_ticket(
    ticket_id: str,
    request: Request,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    body = await request.json()
    if not isinstance(body, dict):
        raise AppError(400, "Requête invalide.", "INVALID")
    repo = TicketRepository(session)
    current = await repo.get_dict(ticket_id)
    if current is None or not await _ticket_visible(session, user, current):
        raise AppError(404, "Ticket introuvable.", "NOT_FOUND")
    doc = await get_user_doc(user.uid, session)
    is_staff = bool(doc) and has_module_access(doc, ["support"])
    allowed_staff = {"status", "lastMessage", "lastSender", "unreadStaff", "unreadClient"}
    patch: dict[str, Any] = {}
    if is_staff:
        for field in allowed_staff:
            if field in body:
                patch[field] = body[field]
    else:
        if current.get("status") == "closed":
            if "unreadClient" in body:
                patch["unreadClient"] = body["unreadClient"] is True
        else:
            for field in ("lastMessage", "lastSender", "unreadStaff", "unreadClient"):
                if field in body:
                    patch[field] = body[field]
            if "status" in body and body["status"] in (current.get("status"), "open"):
                patch["status"] = body["status"]
    if "status" in patch and patch["status"] not in ("open", "answered", "closed"):
        raise AppError(400, "Statut invalide.", "INVALID")
    if patch:
        await repo.update_dict(ticket_id, patch)
        await session.commit()
    updated = await repo.get_dict(ticket_id)
    assert updated is not None
    return updated


@router.get("/tickets/{ticket_id}/messages")
async def list_ticket_messages(
    ticket_id: str,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    ticket = await TicketRepository(session).get_dict(ticket_id)
    if ticket is None or not await _ticket_visible(session, user, ticket):
        raise AppError(404, "Ticket introuvable.", "NOT_FOUND")
    items = await TicketMessageRepository(session).list_for_ticket(ticket_id, limit=500)
    return {"items": [model_to_dict(obj) for obj in items]}


@router.post("/tickets/{ticket_id}/messages")
async def create_ticket_message(
    ticket_id: str,
    request: Request,
    user: AuthUser = Depends(current_user),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    if not _limiter.allow(f"ticket-msg:{user.uid}", 60, 60_000):
        raise AppError(429, "Trop de messages, réessayez dans une minute.", "RATE")
    body = await request.json()
    if not isinstance(body, dict):
        raise AppError(400, "Requête invalide.", "INVALID")
    tickets = TicketRepository(session)
    ticket = await tickets.get_dict(ticket_id)
    if ticket is None or not await _ticket_visible(session, user, ticket):
        raise AppError(404, "Ticket introuvable.", "NOT_FOUND")
    doc = await get_user_doc(user.uid, session)
    is_staff = bool(doc) and has_module_access(doc, ["support"])
    if not is_staff and ticket.get("status") == "closed":
        raise AppError(400, "Ce ticket est clos. Ouvrez un nouveau ticket pour poursuivre cette préoccupation.", "INVALID")
    text = str(body.get("text") or "").strip()[:2000]
    attachments = _clean_attachments(body.get("attachments"))
    if not text and not attachments:
        raise AppError(400, "Message vide.", "INVALID")
    role = "staff" if is_staff else "client"
    sender_name = "Service client" if is_staff else str((doc or {}).get("legalName") or (doc or {}).get("displayName") or "Client")[:120]
    now = datetime.now(UTC)
    created = await TicketMessageRepository(session).create_dict(
        {
            "ticketId": ticket_id,
            "senderId": user.uid,
            "senderRole": role,
            "senderName": sender_name,
            "text": text,
            **({"attachments": attachments} if attachments else {}),
            "createdAt": now,
        },
        secrets.token_hex(10),
    )
    await tickets.update_dict(
        ticket_id,
        {
            "lastMessage": _preview(text, attachments),
            "lastSender": role,
            "status": "answered" if is_staff else "open",
            "unreadStaff": not is_staff,
            "unreadClient": is_staff,
            "updatedAt": now,
        },
    )
    await session.commit()
    return model_to_dict(created)
