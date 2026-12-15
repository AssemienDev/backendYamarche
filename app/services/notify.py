"""Création de notifications côté serveur (PostgreSQL/Neon).

Les notifications sont écrites dans la table `notifications`, puis poussées
(aux destinataires explicites) de façon best-effort via FCM.
Peut réutiliser la session de l'appelant (transaction partagée) ou ouvrir la sienne.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session_factory
from app.core.service_account import get_service_account
from app.models.base import model_to_dict
from app.repositories.live import NotificationRepository, PushTokenRepository
from app.repositories.users import UserRepository

logger = logging.getLogger("yamarche.notify")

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


@asynccontextmanager
async def _session_scope(session: AsyncSession | None) -> AsyncIterator[tuple[AsyncSession, bool]]:
    if session is not None:
        yield session, False
        return
    async with get_session_factory()() as ephemeral:
        yield ephemeral, True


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


async def _push(session: AsyncSession, notification_id: str, recipients: list[str], ntype: str, meta: dict[str, Any]) -> dict[str, Any]:
    """Envoi best-effort aux jetons des destinataires (jamais bloquant pour l'appelant)."""
    if not recipients:
        return {"sent": 0, "devices": 0}
    try:
        live_sa = await get_service_account("live")
        if not live_sa:
            return {"skipped": "push non configuré"}
        tokens_repo = PushTokenRepository(session)
        token_objs = await tokens_repo.list_for_users(recipients, limit=100)
        tokens: list[str] = []
        for obj in token_objs:
            if obj.token and obj.token not in tokens:
                tokens.append(obj.token)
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
            await tokens_repo.delete(token)
        return {"sent": sent, "devices": len(tokens)}
    except Exception:
        return {"skipped": "erreur push"}


async def _staff_ids(session: AsyncSession, modules: list[str] | None = None) -> list[str]:
    staff = await UserRepository(session).list_staff()
    ids: list[str] = []
    for user_obj in staff:
        user = model_to_dict(user_obj)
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


async def _open_ids(session: AsyncSession) -> list[str]:
    users = UserRepository(session)
    white = await users.list_whitelisted()
    ids = {obj.id for obj in white if isinstance(obj.id, str)}
    ids.update(await _staff_ids(session))
    return sorted(ids)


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
    session: AsyncSession | None = None,
) -> str:
    """Crée une notification en base et pousse aux destinataires (best-effort).

    `notification_id` permet le dédoublage (généré sinon). Si `session` est fournie,
    l'écriture est flushée dans la transaction de l'appelant (à lui de commiter) ;
    sinon une session éphémère est ouverte et commitée ici.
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

    async with _session_scope(session) as (sess, own):
        repo = NotificationRepository(sess)
        if notification_id and await repo.get(nid) is not None:
            return nid
        doc = {
            "id": nid,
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
        await repo.create_dict(doc, nid)
        await sess.flush()
        if own:
            await sess.commit()
        if push:
            push_recipients = recipient_ids
            if audience == "staff":
                push_recipients = await _staff_ids(sess)
            elif audience == "all":
                push_recipients = await _open_ids(sess)
            with contextlib.suppress(Exception):
                await asyncio.wait_for(
                    _push(sess, nid, push_recipients, ntype, {**clean_meta, "title": clean_title, "desc": doc["desc"]}),
                    timeout=6.0,
                )
            if own:
                await sess.commit()
    return nid


async def active_staff_ids(modules: list[str] | None = None, session: AsyncSession | None = None) -> list[str]:
    """Identifiants de l'équipe active (hors livreurs), filtrée par modules si fourni."""
    async with _session_scope(session) as (sess, _own):
        return await _staff_ids(sess, modules)


async def open_access_user_ids(session: AsyncSession | None = None) -> list[str]:
    async with _session_scope(session) as (sess, _own):
        return await _open_ids(sess)
