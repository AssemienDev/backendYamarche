from __future__ import annotations

from fastapi import APIRouter

from app.core.service_account import get_service_account

router = APIRouter()


@router.get("/health")
async def health() -> dict:
    return {"ok": True}


@router.get("/health/ready")
async def ready() -> dict:
    core = await get_service_account("core")
    community = await get_service_account("community")
    live = await get_service_account("live")
    return {
        "ok": core is not None,
        "firebase": {
            "core": core is not None,
            "community": community is not None,
            "live": live is not None,
        },
    }