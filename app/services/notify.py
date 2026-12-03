"""Création de notifications côté serveur (plus de write client sur `notifications`).

Portage de la partie création de api/_lib/notifications.js. Les notifications sont
écrites dans le projet Firestore « live » avec le compte de service, puis poussées
(aux destinataires explicites) de façon best-effort.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import secrets
from datetime import UTC, datetime
from typing import Any

import httpx

from app.core.firestore_rest import get_firestore
from app.core.service_account import get_service_account

UID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
MAX_TOKENS = 20


def _clip(value: Any, length: int) -> str:
    return " ".join(str(value or "").split())[:length]


def _clean_meta(meta: Any) -> dict[str, Any]:
    if not isinstance(meta, dict):
        return {}
    out: dict[str, Any] = {}
    for key, value in list(meta.items())[:10]:
        if isinstance(key, str) and re.fullmatch(r"[a-zA-Z_]{1,30}", key):
            if isinstance(value, str):
                out[key] = value[:120]
            elif isinstance(value, (int, float, bool)):
                out[key] = value
    return out


def _valid_uids(values: Any) -> list[str]:
    if not isinstance(values, list):
        return []
    return list(dict.fromkeys(str(x) for x in values if isinstance(x, str) and UID_RE.fullmatch(x)))


async def _send_one(token: str, data: dict[str, Any], live_sa) -> dict[str, Any]:
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.post(
                f"https://fcm.googleapis.com/v1/projects/{live_sa.project_id}/messages:send",
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {await live_sa.access_token()}",
                },
                json={
                    "message": {
                        "token": token,
                        "data": data,
                        "webpush": {"headers": {"Urgency": "high", "TTL": "86400"}},
                    }
                },
            )
        if response.status_code == 200:
            return {"ok": True}
        body = response.json() if response.headers.get("content-type", "").startswith("application/json") else {}
        code = None
        for err in body.get("error", {}).get("details") or []:
            if isinstance(err, dict) and err.get("errorCode"):
                code = err["errorCode"]
        reason = str(body.get("error", {}).get("message", ""))[:200]
        dead = (
            response.status_code == 404
            or code in ("UNREGISTERED", "SENDER_ID_MISMATCH")
            or (response.status_code == 400 and "registration token" in reason.lower())
        )
        return {"ok": False, "dead": dead, "status": response.status_code, "code": code}
    except Exception:
        return {"ok": False, "dead": False}


async def _push(notification_id: str, recipients: list[str], ntype: str, meta: dict[str, Any]) -> dict[str, Any]:
    """Envoi best-effort aux jetons des destinataires (jamais bloquant pour l'appelant)."""
    if not recipients:
        return {"sent": 0, "devices": 0}
    try:
        live_db = await get_firestore("live")
        live_sa = await get_service_account("live")
        if not live_sa:
            return {"skipped": "push non configuré"}
        tokens_docs = await live_db.query_in("pushTokens", "userId", recipients, limit=100)
        tokens: list[str] = []
        for doc in tokens_docs:
            token = doc.get("token")
            if isinstance(token, str) and token not in tokens:
                tokens.append(token)
            if len(tokens) >= MAX_TOKENS:
                break
        if not tokens:
            return {"sent": 0, "devices": 0}

        url = "/"
        order_id = meta.get("orderId")
        if ntype == "order" and isinstance(order_id, str) and UID_RE.fullmatch(order_id):
            url = f"/?open=orders:{order_id}"
        elif ntype == "return" and isinstance(order_id, str) and UID_RE.fullmatch(order_id):
            url = f"/?open=returns:{order_id}"
        data = {
            "title": _clip(meta.get("title", ""), 120),
            "body": _clip(meta.get("desc", ""), 300),
            "url": url,
            "tag": notification_id,
            "type": ntype,
        }
        sent = 0
        dead_tokens: list[str] = []
        for token in tokens:
            result = await _send_one(token, data, live_sa)
            if result.get("ok"):
                sent += 1
            elif result.get("dead"):
                dead_tokens.append(token)
        for token in dead_tokens:
            await live_db.delete_document(f"pushTokens/{token}")
        return {"sent": sent, "devices": len(tokens)}
    except Exception:
        return {"skipped": "erreur push"}


async def create_notification(
    *,
    audience: str,
    recipients: list[str] | None = None,
    ntype: str,
    title: str,
    desc: str,
    created_by: str,
    meta: dict[str, Any] | None = None,
    notification_id: str | None = None,
    push: bool = True,
) -> str:
    """Crée une notification dans le projet live et pousse aux destinataires.

    `notification_id` permet le dédoublage (généré sinon). Le titre et la description
    sont normalisés comme côté client (espaces écrasés, longueur bornée).
    """
    if audience not in ("all", "staff", "users"):
        raise ValueError("audience invalide")
    if not re.fullmatch(r"[a-z_]{1,30}", ntype):
        raise ValueError("type invalide")
    clean_title = _clip(title, 120)
    if not clean_title:
        raise ValueError("titre requis")

    recipient_ids = _valid_uids(recipients)
    clean_meta = _clean_meta(meta)
    nid = notification_id or secrets.token_hex(10)

    db = await get_firestore("live")
    doc = {
        "audience": audience,
        "recipientIds": recipient_ids,
        "type": ntype,
        "title": clean_title,
        "desc": _clip(desc, 300),
        "createdBy": created_by,
        "meta": clean_meta,
        "readBy": [],
        "createdAt": datetime.now(UTC),
    }

    created = False

    async def work(tx):
        nonlocal created
        existing = await tx.get(f"notifications/{nid}")
        if existing is not None:
            return False
        tx.create(f"notifications/{nid}", doc)
        return True

    created = await db.run_transaction(work)
    if created and push:
        push_recipients = recipient_ids
        if audience == "staff":
            push_recipients = await active_staff_ids()
        elif audience == "all":
            push_recipients = await open_access_user_ids()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(
                _push(nid, push_recipients, ntype, {**clean_meta, "title": clean_title, "desc": doc["desc"]}),
                timeout=6.0,
            )  # le push est best-effort : la notification reste créée
    return nid


async def active_staff_ids(modules: list[str] | None = None) -> list[str]:
    """Identifiants de l'équipe active (hors livreurs), filtrée par modules si fourni."""
    db = await get_firestore("core")
    staff = await db.query_in("users", "role", ["vendeur", "admin"], limit=500)
    ids: list[str] = []
    for user in staff or []:
        uid = user.get("id")
        if not isinstance(uid, str) or user.get("status") != "active":
            continue
        mods = user.get("modules")
        if isinstance(mods, list) and mods == ["mes_livraisons"] and user.get("courierId"):
            continue
        if modules and isinstance(mods, list) and user.get("isOwner") is not True and not set(mods).intersection(modules):
            continue
        ids.append(uid)
    return ids


async def open_access_user_ids() -> list[str]:
    db = await get_firestore("core")
    white = await db.query_where_equals("users", "whitelisted", True, limit=1000)
    ids = {u["id"] for u in (white or []) if isinstance(u.get("id"), str)}
    ids.update(await active_staff_ids())
    return sorted(ids)
