"""Cron de rappel de panier (PostgreSQL/Neon)."""

from __future__ import annotations

import os
from datetime import UTC, datetime
from typing import Any

import httpx
from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.errors import AppError
from app.core.rate_limit import RateLimiter
from app.core.service_account import get_service_account
from app.models.base import model_to_dict
from app.repositories.live import CartReminderRepository, PushTokenRepository
from app.services.cart_reminder import build_message, is_due

router = APIRouter()
_limiter = RateLimiter()


def _chunks(arr, size):
    for i in range(0, len(arr), size):
        yield arr[i : i + size]


@router.get("/cart-reminder")
async def cart_reminder(request: Request, session: AsyncSession = Depends(get_session)) -> dict[str, Any]:
    secret = os.environ.get("CRON_SECRET")
    auth = request.headers.get("authorization") or ""
    if not secret or auth != f"Bearer {secret}":
        raise AppError(401, "Non autorisé.", "AUTH")
    sa = await get_service_account("live")
    if not sa:
        raise AppError(503, "Push non configuré (FIREBASE_SERVICE_ACCOUNT manquant côté serveur).", "SERVICE_UNAVAILABLE")

    reminders = CartReminderRepository(session)
    tokens_repo = PushTokenRepository(session)
    all_docs = [model_to_dict(obj) for obj in await reminders.list_where(limit=300)]
    due = [d for d in all_docs if is_due({**d, "userId": d.get("userId") or d.get("id")})]
    if not due:
        return {"sent": 0, "due": 0, "total": len(all_docs)}

    uids = list({str(d.get("userId") or d.get("id")) for d in due})
    tokens_by_user: dict[str, list[str]] = {}
    for obj in await tokens_repo.list_for_users(uids, limit=1000):
        if obj.token and obj.user_id:
            tokens_by_user.setdefault(obj.user_id, []).append(obj.token)

    notified = 0
    devices = 0
    removed = 0
    for d in due:
        uid = d.get("userId") or d.get("id")
        if not isinstance(uid, str):
            continue
        tokens = list(dict.fromkeys(t for t in tokens_by_user.get(uid, []) if t))
        if not tokens:
            continue
        message = build_message({**d, "userId": uid})
        ok_count = 0
        for group in _chunks(tokens, 25):
            for token in group:
                devices += 1
                try:
                    async with httpx.AsyncClient(timeout=15.0) as client:
                        response = await client.post(
                            f"https://fcm.googleapis.com/v1/projects/{sa.project_id}/messages:send",
                            headers={"Content-Type": "application/json", "Authorization": f"Bearer {await sa.access_token()}"},
                            json={"message": {"token": token, "data": message, "webpush": {"headers": {"Urgency": "high", "TTL": "43200"}}}},
                        )
                    if response.status_code == 200:
                        ok_count += 1
                    else:
                        body = response.json() if response.headers.get("content-type", "").startswith("application/json") else {}
                        code = (body.get("error", {}).get("details") or [{}])[0].get("errorCode")
                        dead = response.status_code == 404 or code == "UNREGISTERED"
                        if dead:
                            removed += 1
                            await tokens_repo.delete(token)
                except Exception:
                    pass
        if ok_count > 0:
            notified += 1
            await reminders.update_dict(str(d.get("id")), {"remindedAt": datetime.now(UTC)})
    await session.commit()
    return {"due": len(due), "notified": notified, "devices": devices, "removed": removed}
