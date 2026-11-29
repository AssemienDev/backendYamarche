from __future__ import annotations

from fastapi import APIRouter, Depends

from app.core.firebase_auth import AuthUser, build_claims, create_session_tokens
from app.core.security import current_user

router = APIRouter()


@router.post("/firebase-token")
async def firebase_token(user: AuthUser = Depends(current_user)) -> dict:
    claims = await build_claims(user.uid)
    session = await create_session_tokens(user.uid, claims)
    return {
        "community": session["community"],
        "live": session["live"],
        "claims": session["claims"],
        "projects": session["projects"],
    }