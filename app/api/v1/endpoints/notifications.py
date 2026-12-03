from __future__ import annotations

import re
import secrets
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, Request

from app.core.errors import AppError
from app.core.firebase_auth import AuthUser
from app.core.firestore_rest import get_firestore
from app.core.rate_limit import RateLimiter
from app.core.security import current_user, get_user_doc, has_module_access

router = APIRouter()
_limiter = RateLimiter()

STAFF_MODULES_FOR_AUDIENCE = {
    "all": ["diffusion", "annonces", "blog"],
}


def _clip(v, n: int) -> str:
    return " ".join(str(v or "").split())[:n]


@router.post("/notifications")
async def create_notification(request: Request, user: AuthUser = Depends(current_user)) -> dict[str, Any]:
    if not _limiter.allow(f"notifications:{user.uid}", 60, 60_000):
        raise AppError(429, "Trop de notifications, réessayez dans une minute.", "RATE")
    body = await request.json()
    if not isinstance(body, dict):
        raise AppError(400, "Requête invalide.", "INVALID")

    audience = body.get("audience")
    if audience not in ("all", "staff", "users"):
        raise AppError(400, "Audience invalide.", "INVALID")

    recipient_ids = body.get("recipientIds")
    if not isinstance(recipient_ids, list):
        recipient_ids = []
    recipient_ids = [str(x) for x in recipient_ids if isinstance(x, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", x)]

    ntype = body.get("type")
    if not isinstance(ntype, str) or not re.fullmatch(r"[a-z_]{1,30}", ntype):
        raise AppError(400, "Type de notification invalide.", "INVALID")

    title = _clip(body.get("title"), 120)
    desc = _clip(body.get("desc"), 300)
    if not title:
        raise AppError(400, "Titre requis.", "INVALID")

    meta = body.get("meta")
    if not isinstance(meta, dict):
        meta = {}
    clean_meta = {}
    for k, v in list(meta.items())[:10]:
        if isinstance(k, str) and re.fullmatch(r"[a-zA-Z_]{1,30}", k) and isinstance(v, (str, int, float, bool)):
            clean_meta[k] = v if not isinstance(v, str) else v[:120]

    user_doc = await get_user_doc(user.uid)
    is_staff = user_doc is not None and user_doc.get("role") in ("vendeur", "admin") and user_doc.get("status") == "active"

    if audience == "all":
        if not is_staff or not has_module_access(user_doc, STAFF_MODULES_FOR_AUDIENCE["all"]):
            raise AppError(403, "Réservé à l'équipe.", "FORBIDDEN")
    elif audience == "staff":
        if not is_staff:
            raise AppError(403, "Réservé à l'équipe.", "FORBIDDEN")
    else:
        if ntype not in ("community", "report", "return", "order", "admin"):
            raise AppError(403, "Type de notification non autorisé.", "FORBIDDEN")
        if not is_staff and len(recipient_ids) > 5:
            raise AppError(400, "Trop de destinataires.", "INVALID")
        if ntype == "community" and not is_staff and len(recipient_ids) > 1:
            raise AppError(400, "Une seule notification par destinataire.", "INVALID")

    db = await get_firestore("live")
    nid = None

    async def work(tx):
        nonlocal nid
        nid = secrets.token_hex(10)
        tx.create(f"notifications/{nid}", {
            "audience": audience,
            "recipientIds": recipient_ids,
            "type": ntype,
            "title": title,
            "desc": desc,
            "createdBy": user.uid,
            "meta": clean_meta,
            "readBy": [],
            "createdAt": datetime.now(UTC),
        })

    await db.run_transaction(work)

    return {"ok": True, "notificationId": nid}