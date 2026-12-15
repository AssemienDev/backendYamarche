from __future__ import annotations

import os

from fastapi import APIRouter

from app.core.config import get_settings
from app.core.db import ping as postgres_ping
from app.core.jeko import jeko_config
from app.core.service_account import get_service_account

router = APIRouter()


@router.get("/health")
async def health() -> dict:
    return {"ok": True}


@router.get("/health/ready")
async def ready() -> dict:
    settings = get_settings()
    core = await get_service_account("core")
    community = await get_service_account("community")
    live = await get_service_account("live")
    cfg = jeko_config()
    postgres_ok = await postgres_ping()
    return {
        "ok": core is not None,
        "postgres": {
            "configured": settings.postgres_configured,
            "ready": postgres_ok,
        },
        "firebase": {
            "core": core is not None,
            "community": community is not None,
            "live": live is not None,
            "apiKey": bool(settings.firebase_api_key or os.environ.get("VITE_FIREBASE_API_KEY")),
            "coreProject": bool(settings.firebase_project_id),
        },
        "jeko": {
            "ready": cfg.ready,
            "storeId": bool(cfg.store_id),
        },
    }