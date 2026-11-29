from __future__ import annotations

import os
from typing import Any

from fastapi import APIRouter, Request

from app.core.errors import AppError
from app.core.firestore_rest import get_firestore
from app.core.rate_limit import RateLimiter
from app.core.service_account import get_service_account
from app.services.cart_reminder import build_message, is_due

router = APIRouter()
_limiter = RateLimiter()


def _chunks(arr, size):
    for i in range(0, len(arr), size):
        yield arr[i : i + size]


@router.get("/cart-reminder")
async def cart_reminder(request: Request) -> dict[str, Any]:
    secret = os.environ.get("CRON_SECRET")
    auth = request.headers.get("authorization") or ""
    if not secret or auth != f"Bearer {secret}":
        raise AppError(401, "Non autorisé.", "AUTH")
    sa = await get_service_account("live")
    if not sa:
        raise AppError(503, "Push non configuré (FIREBASE_SERVICE_ACCOUNT manquant côté serveur).", "SERVICE_UNAVAILABLE")
    db = await get_firestore("live")
    all_docs = await db.list_collection("cartReminders", max_results=300)
    due = [d for d in all_docs if is_due({**d, "userId": d.get("userId") or d.get("id")})]
    if not due:
        return {"sent": 0, "due": 0, "total": len(all_docs)}

    uids = list({d.get("userId") or d.get("id") for d in due})
    tokens_by_user: dict[str, list[str]] = {}
    for chunk in _chunks(uids, 30):
        docs = await db.query_in("pushTokens", "userId", chunk, limit=1000)
        for t in docs or []:
            if t.get("token"):
                uid = t.get("userId")
        if isinstance(uid, str):
            tokens_by_user.setdefault(uid, []).append(t["token"])

    notified = 0
    devices = 0
    removed = 0
    for d in due:
        uid = d.get("userId") or d.get("id")
        if not isinstance(uid, str):
            continue
        tokens = list({t for t in tokens_by_user.get(uid, []) if t})
        if not tokens:
            continue
        message = build_message({**d, "userId": uid})
        ok_count = 0
        for group in _chunks(tokens, 25):
            for token in group:
                devices += 1
                try:
                    async with __import__("httpx").AsyncClient(timeout=15.0) as client:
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
                            await db.delete_document(f"pushTokens/{token}")
                except Exception:
                    pass
        if ok_count > 0:
            notified += 1
            await db.touch_timestamp(f"cartReminders/{d.get('id')}", "remindedAt")
    return {"due": len(due), "notified": notified, "devices": devices, "removed": removed}