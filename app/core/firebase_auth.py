"""Vérification des jetons Firebase et création de jetons personnalisés.

À porter depuis api/_lib/firebase.js et api/_lib/serviceAccount.js.
"""

from __future__ import annotations

import os
from typing import Any

import httpx


async def verify_id_token(id_token: str | None) -> dict[str, str] | None:
    if not id_token:
        return None
    api_key = os.environ.get("FIREBASE_API_KEY") or os.environ.get("VITE_FIREBASE_API_KEY")
    if not api_key:
        return None
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.post(
                f"https://identitytoolkit.googleapis.com/v1/accounts:lookup?key={api_key}",
                json={"idToken": id_token},
            )
        if response.status_code != 200:
            return None
        data = response.json()
        users = data.get("users") or []
        if not users:
            return None
        user = users[0]
        return {"uid": user["localId"], "email": user.get("email")}
    except Exception:
        return None


# TODO(phase-2): créer un jeton personnalisé signé RS256 pour les projets secondaires.
def create_custom_token(which: str, uid: str, claims: dict[str, Any] | None = None) -> str | None:
    raise NotImplementedError("create_custom_token à porter depuis api/_lib/serviceAccount.js")