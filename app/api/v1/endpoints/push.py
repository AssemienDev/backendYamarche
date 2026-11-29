from __future__ import annotations

import re
import time
from typing import Any

import httpx
from fastapi import APIRouter, Depends, Request

from app.core.errors import AppError
from app.core.firebase_auth import AuthUser
from app.core.firestore_rest import get_firestore
from app.core.rate_limit import RateLimiter
from app.core.security import current_user
from app.core.service_account import get_service_account

router = APIRouter()
_limiter = RateLimiter()

SAFE_OPEN = re.compile(r"^[a-z]+(:[A-Za-z0-9_-]{1,64}){0,2}$")
MAX_AGE_MS = 10 * 60 * 1000
MAX_TOKENS = 1000
BATCH = 25


def _clip(v, n: int) -> str:
    return " ".join(str(v or "").split())[:n]


def _target_url(n: dict[str, Any]) -> str:
    meta = n.get("meta") or {}

    def _id(v):
        return v if isinstance(v, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", v) else ""

    if isinstance(meta.get("open"), str) and SAFE_OPEN.fullmatch(meta["open"]):
        return f"/?open={meta['open']}"
    ntype = n.get("type")
    if ntype == "ticket":
        tid = _id(meta.get("ticketId"))
        return f"/?open=support{':' + tid if tid else ''}"
    if ntype == "order":
        oid = _id(meta.get("orderId"))
        return f"/?open=orders{':' + oid if oid else ''}"
    if ntype == "return":
        oid = _id(meta.get("orderId"))
        return f"/?open=returns{':' + oid if oid else ''}"
    if ntype == "recipe_review":
        return "/?open=moderation"
    if ntype == "report":
        return "/?open=reports" if n.get("audience") == "staff" else "/"
    if ntype == "community":
        pid = _id(meta.get("postId"))
        if pid:
            return f"/?open=blog:{pid}"
        rid = _id(meta.get("recipeId"))
        if rid:
            cid = _id(meta.get("commentId"))
            return f"/?open=recipe:{rid}{':' + cid if cid else ''}"
        uid = _id(meta.get("userId"))
        if uid:
            return f"/?open=profile:{uid}"
    return "/"


async def _open_access_user_ids(core_sa) -> set[str]:
    db = await get_firestore("core")
    white = await db.query_where_equals("users", "whitelisted", True, limit=1000)
    staff = await db.query_in("users", "role", ["vendeur", "admin"], limit=500)
    ids: set[str] = set()
    for u in white:
        uid = u.get("id")
        if isinstance(uid, str):
            ids.add(uid)
    for u in staff:
        uid = u.get("id")
        if not isinstance(uid, str):
            continue
        mods = u.get("modules")
        if isinstance(mods, list) and mods == ["mes_livraisons"] and u.get("courierId"):
            continue
        ids.add(uid)
    return ids


async def _send_one(token: str, data: dict[str, Any], live_sa) -> dict[str, Any]:
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.post(
                f"https://fcm.googleapis.com/v1/projects/{live_sa.project_id}/messages:send",
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {await live_sa.access_token()}"},
                json={"message": {"token": token, "data": data, "webpush": {"headers": {"Urgency": "high", "TTL": "86400"}}}},
            )
        if response.status_code == 200:
            return {"ok": True}
        body = response.json() if response.headers.get("content-type", "").startswith("application/json") else {}
        code = None
        for d in body.get("error", {}).get("details") or []:
            if isinstance(d, dict) and d.get("errorCode"):
                code = d["errorCode"]
        reason = str(body.get("error", {}).get("message", ""))[:200]
        dead = response.status_code == 404 or code in ("UNREGISTERED", "SENDER_ID_MISMATCH") or (response.status_code == 400 and "registration token" in reason.lower())
        return {"ok": False, "dead": dead, "status": response.status_code, "code": code, "reason": reason}
    except Exception:
        return {"ok": False, "dead": False}


@router.post("/push")
async def push(request: Request, user: AuthUser = Depends(current_user)) -> dict[str, Any]:
    if not _limiter.allow(f"push:{user.uid}", 30, 60_000):
        raise AppError(429, "Trop de notifications, réessayez dans une minute.", "RATE")
    body = await request.json()
    notification_id = body.get("notificationId") if isinstance(body, dict) else None
    if not isinstance(notification_id, str) or not re.fullmatch(r"[A-Za-z0-9]{10,40}", notification_id):
        raise AppError(400, "Notification invalide.", "INVALID")

    core_sa = await get_service_account("core")
    live_sa = await get_service_account("live")
    if not core_sa or not live_sa:
        raise AppError(503, "Push non configuré (FIREBASE_SERVICE_ACCOUNT manquant côté serveur).", "SERVICE_UNAVAILABLE")

    live_db = await get_firestore("live")
    n = await live_db.get_document(f"notifications/{notification_id}")
    if not n:
        raise AppError(404, "Notification introuvable.", "NOT_FOUND")
    if n.get("createdBy") != user.uid:
        raise AppError(403, "Non autorisé.", "FORBIDDEN")
    if n.get("pushedAt"):
        return {"sent": 0, "failed": 0, "removed": 0, "skipped": "déjà envoyée"}

    created_at = n.get("createdAt")
    try:
        created_ms = int(created_at.timestamp() * 1000) if hasattr(created_at, "timestamp") else None  # type: ignore[union-attr]
    except Exception:
        created_ms = None
    if created_ms is None or (time.time() * 1000 - created_ms) > MAX_AGE_MS:
        raise AppError(410, "Notification trop ancienne.", "GONE")

    await live_db.touch_timestamp(f"notifications/{notification_id}", "pushedAt")

    audience = n.get("audience")
    devices = []
    if audience == "all":
        tokens = await live_db.list_collection("pushTokens", max_results=MAX_TOKENS)
        allowed = await _open_access_user_ids(core_sa)
        devices = [d for d in tokens if d.get("token") and d.get("userId") in allowed]
    else:
        uids = []
        if audience == "staff":
            staff = await (await get_firestore("core")).query_in("users", "role", ["vendeur", "admin"], limit=200)
            for u in staff:
                uid = u.get("id")
                if not isinstance(uid, str):
                    continue
                mods = u.get("modules")
                if isinstance(mods, list) and mods == ["mes_livraisons"] and u.get("courierId"):
                    continue
                uids.append(uid)
        elif audience == "users":
            rids = n.get("recipientIds")
            uids = [x for x in rids if isinstance(x, str)] if isinstance(rids, list) else []
        uids = list({u for u in uids if u and u != n.get("createdBy")})
        found = []
        for i in range(0, len(uids), 30):
            found.extend(await live_db.query_in("pushTokens", "userId", uids[i : i + 30], limit=1000))
        devices = [d for d in found if d.get("token") and d.get("userId") != n.get("createdBy")]

    seen = set()
    deduped = []
    for d in devices:
        tok = d.get("token")
        if isinstance(tok, str) and tok not in seen:
            seen.add(tok)
            deduped.append({"token": tok, "userId": d.get("userId")})
    deduped = deduped[:MAX_TOKENS]

    if not deduped:
        return {"sent": 0, "failed": 0, "removed": 0, "devices": 0}

    message = {
        "title": _clip(n.get("title"), 100) or "Yâmarché",
        "body": _clip(n.get("desc"), 180),
        "url": _target_url(n),
        "tag": (
            f"ticket-{n.get('meta', {}).get('ticketId')}" if n.get("meta", {}).get("ticketId")
            else f"comment-{_clip(n.get('meta', {}).get('commentId'), 64)}" if n.get("type") == "community" and n.get("meta", {}).get("commentId")
            else f"blog-{_clip(n.get('meta', {}).get('postId'), 64)}" if n.get("type") == "community" and n.get("meta", {}).get("postId")
            else f"recipe-{_clip(n.get('meta', {}).get('recipeId'), 64)}" if n.get("type") == "community" and n.get("meta", {}).get("recipeId")
            else f"notif-{notification_id}"
        ),
        "type": _clip(n.get("type"), 30) or "info",
    }

    sent = 0
    failed = 0
    removed = 0
    errors = set()
    for i in range(0, len(deduped), BATCH):
        group = deduped[i : i + BATCH]
        results = await _send_one_batch(group, message, live_sa)
        for idx, r in enumerate(results):
            if r.get("ok"):
                sent += 1
            else:
                failed += 1
                errors.add(f"{r.get('status')}:{r.get('code')}")
                if r.get("dead"):
                    removed += 1
                    await live_db.delete_document(f"pushTokens/{group[idx]['token']}")

    return {"sent": sent, "failed": failed, "removed": removed, "devices": len(deduped), "errors": list(errors)}


async def _send_one_batch(group, message, live_sa):
    import asyncio

    async def _one(d):
        return await _send_one(d["token"], message, live_sa)

    return await asyncio.gather(*[_one(d) for d in group])