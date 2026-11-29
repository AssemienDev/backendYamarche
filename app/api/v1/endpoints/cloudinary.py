from __future__ import annotations

import re
from typing import Any

from fastapi import APIRouter, Depends, Request

from app.core.cloudinary import (
    FOLDER_PREFIX,
    OWNED_FOLDERS,
    destroy_asset,
    is_owned_by,
    load_clouds,
    pick_upload_cloud,
    sign_upload,
    with_cloud_marker,
)
from app.core.errors import AppError
from app.core.firebase_auth import AuthUser, is_certified
from app.core.rate_limit import RateLimiter
from app.core.security import current_user, get_user_doc

router = APIRouter()
_limiter = RateLimiter()

ANIMATED_AVATAR_FOLDERS = ["yamarche/avatars-animated", "yamarche/avatars-video"]
EMOJI_FOLDERS = ["yamarche/emojis", "yamarche/emojis-animated"]
ID_RE = re.compile(r"^yamarche/[a-zA-Z0-9_\-/.]{1,220}$")


@router.post("/cloudinary-sign")
async def cloudinary_sign(request: Request, user: AuthUser = Depends(current_user)) -> dict[str, Any]:
    if not _limiter.allow(f"cloudinary-sign:{user.uid}", 30, 60_000):
        raise AppError(429, "Trop d'envois, réessayez dans une minute.", "RATE")
    clouds, partial = load_clouds()
    if not clouds.get(1):
        raise AppError(500, "Cloudinary non configuré côté serveur.", "CLOUDINARY_CONFIG")
    if partial:
        pass

    body = await request.json() if request.headers.get("content-type", "").startswith("application/json") else {}
    requested = (body.get("folder") if isinstance(body, dict) else "") or ""
    requested = str(requested).strip()
    if requested and (
        not requested.startswith(FOLDER_PREFIX)
        or not re.fullmatch(r"[a-zA-Z0-9_\-/]+", requested)
        or re.search(r"(^|/)(cld\d+|u_[^/]*)(/|$)", requested)
    ):
        raise AppError(400, "Dossier invalide.", "INVALID")
    folder = requested or f"{FOLDER_PREFIX}uploads"

    if folder in ANIMATED_AVATAR_FOLDERS or folder in EMOJI_FOLDERS:
        certified = await is_certified(user.uid)
        if certified is None:
            raise AppError(503, "Impossible de vérifier votre certification pour le moment. Réessayez dans un instant.", "SERVICE_UNAVAILABLE")
        if not certified:
            if folder in ANIMATED_AVATAR_FOLDERS:
                raise AppError(403, "Les photos de profil animées (GIF, vidéo) sont réservées aux comptes certifiés.", "FORBIDDEN")
            raise AppError(403, "La création d'emojis est réservée aux comptes certifiés.", "FORBIDDEN")

    cloud = pick_upload_cloud(clouds, folder)
    safe_uid = "".join(ch for ch in user.uid if ch.isalnum() or ch in "_-")
    owned = f"/u_{safe_uid}" if folder in OWNED_FOLDERS else ""
    final_folder = with_cloud_marker(f"{folder}{owned}", cloud["index"])

    import time

    timestamp = int(time.time())
    signature = sign_upload(cloud, final_folder, timestamp)
    return {
        "cloudName": cloud["name"],
        "apiKey": cloud["apiKey"],
        "timestamp": timestamp,
        "folder": final_folder,
        "signature": signature,
    }


@router.post("/cloudinary-delete")
async def cloudinary_delete(request: Request, user: AuthUser = Depends(current_user)) -> dict[str, Any]:
    if not _limiter.allow(f"cloudinary-delete:{user.uid}", 60, 60_000):
        raise AppError(429, "Trop de suppressions, réessayez dans une minute.", "RATE")
    clouds, _ = load_clouds()
    if not clouds.get(1):
        raise AppError(500, "Cloudinary non configuré côté serveur.", "CLOUDINARY_CONFIG")

    body = await request.json() if request.headers.get("content-type", "").startswith("application/json") else {}
    raw = body.get("items") if isinstance(body, dict) else []
    if not isinstance(raw, list) or not raw:
        raise AppError(400, "Aucun fichier à supprimer.", "INVALID")
    if len(raw) > 20:
        raise AppError(400, "20 fichiers maximum par appel.", "INVALID")

    seen = set()
    items = []
    for it in raw:
        public_id = it if isinstance(it, str) else (it.get("publicId") if isinstance(it, dict) else None)
        if not isinstance(public_id, str) or not public_id.startswith(FOLDER_PREFIX):
            continue
        if not ID_RE.fullmatch(public_id) or ".." in public_id:
            continue
        if public_id in seen:
            continue
        seen.add(public_id)
        is_video = (isinstance(it, dict) and it.get("type") == "video") or "/avatars-video/" in public_id
        items.append({"publicId": public_id, "resourceType": "video" if is_video else "image"})

    user_doc = await get_user_doc(user.uid)
    staff = None
    results = []
    for item in items:
        public_id = item["publicId"]
        if not is_owned_by(public_id, user.uid):
            if staff is None:
                staff = (
                    user_doc is not None
                    and user_doc.get("status") == "active"
                    and user_doc.get("role") in ("vendeur", "admin")
                    and not (user_doc.get("modules") == ["mes_livraisons"] and user_doc.get("courierId"))
                )
            if not staff:
                results.append({"publicId": public_id, "result": "forbidden"})
                continue
        from app.core import cloudinary as cld

        cloud = clouds.get(cld.cloud_index_of(public_id))
        if not cloud:
            results.append({"publicId": public_id, "result": "cloud-not-configured"})
            continue
        try:
            res = await destroy_asset(cloud, public_id, item["resourceType"])
            results.append({"publicId": public_id, "result": res})
        except Exception:
            results.append({"publicId": public_id, "result": "error"})

    deleted = sum(1 for r in results if r.get("result") == "ok")
    return {"deleted": deleted, "results": results}