"""Chargement des comptes de service Firebase et jetons OAuth / personnalisés.

Portage de api/_lib/serviceAccount.js. Pas de firebase-admin : on signe avec PyJWT
et on parle directement à Google OAuth2, Identity Toolkit et Firestore REST.
"""

from __future__ import annotations

import base64
import json
import os
import time
from dataclasses import dataclass, field
from typing import Any

import httpx
import jwt

SCOPES = "https://www.googleapis.com/auth/firebase.messaging https://www.googleapis.com/auth/datastore"
TOKEN_URL = "https://oauth2.googleapis.com/token"
IDENTITY_TOOLKIT_AUDIENCE = (
    "https://identitytoolkit.googleapis.com/google.identity.identitytoolkit.v1.IdentityToolkit"
)

PROJECT_ENV = {
    "core": ("FIREBASE_SERVICE_ACCOUNT", "FIREBASE_SERVICE_ACCOUNT_PATH"),
    "community": ("FIREBASE_COMMUNITY_SERVICE_ACCOUNT", "FIREBASE_COMMUNITY_SERVICE_ACCOUNT_PATH"),
    "live": ("FIREBASE_LIVE_SERVICE_ACCOUNT", "FIREBASE_LIVE_SERVICE_ACCOUNT_PATH"),
}


def _read_credentials(which: str) -> dict[str, Any] | None:
    if which not in PROJECT_ENV:
        raise ValueError(f"Projet Firebase inconnu : {which}")
    json_var, path_var = PROJECT_ENV[which]
    raw = os.environ.get(json_var, "").strip()
    if raw:
        text = raw if raw.startswith("{") else base64.b64decode(raw).decode("utf-8")
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            return None
    else:
        path = os.environ.get(path_var)
        if not path:
            return None
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, json.JSONDecodeError):
            return None
    if not isinstance(data, dict):
        return None
    if not data.get("client_email") or not data.get("private_key"):
        return None
    data = dict(data)
    data["private_key"] = str(data["private_key"]).replace("\\n", "\n")
    return data


@dataclass
class ServiceAccount:
    which: str
    credentials: dict[str, Any]
    project_id: str
    _token: str | None = field(default=None, init=False, repr=False)
    _expires_at: float = field(default=0.0, init=False, repr=False)
    _lock: Any = field(default=None, init=False, repr=False)

    @property
    def client_email(self) -> str:
        return str(self.credentials["client_email"])

    @property
    def private_key(self) -> str:
        return str(self.credentials["private_key"])

    async def access_token(self) -> str:
        import asyncio

        if self._lock is None:
            self._lock = asyncio.Lock()
        async with self._lock:
            if self._token and self._expires_at - 60 > time.time():
                return self._token
            now = int(time.time())
            header = {"alg": "RS256", "typ": "JWT"}
            claims = {
                "iss": self.client_email,
                "scope": SCOPES,
                "aud": TOKEN_URL,
                "iat": now,
                "exp": now + 3600,
            }
            assertion = jwt.encode(claims, self.private_key, algorithm="RS256", headers=header)
            async with httpx.AsyncClient(timeout=15.0) as client:
                response = await client.post(
                    TOKEN_URL,
                    data={
                        "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                        "assertion": assertion,
                    },
                    headers={"Content-Type": "application/x-www-form-urlencoded"},
                )
            if response.status_code != 200:
                raise RuntimeError(f"Jeton de compte de service refusé (HTTP {response.status_code})")
            data = response.json()
            self._token = str(data["access_token"])
            self._expires_at = now + int(data.get("expires_in", 3600))
            return self._token

    def create_custom_token(self, uid: str, claims: dict[str, Any] | None = None) -> str:
        now = int(time.time())
        header = {"alg": "RS256", "typ": "JWT"}
        payload: dict[str, Any] = {
            "iss": self.client_email,
            "sub": self.client_email,
            "aud": IDENTITY_TOOLKIT_AUDIENCE,
            "iat": now,
            "exp": now + 3600,
            "uid": uid,
        }
        if claims:
            payload["claims"] = claims
        return jwt.encode(payload, self.private_key, algorithm="RS256", headers=header)


# Caches
_credentials_cache: dict[str, dict[str, Any] | None] = {}
_service_account_cache: dict[str, ServiceAccount | None] = {}


def get_credentials(which: str = "core") -> dict[str, Any] | None:
    if which not in PROJECT_ENV:
        raise ValueError(f"Projet Firebase inconnu : {which}")
    if which in _credentials_cache:
        return _credentials_cache[which]
    creds = _read_credentials(which)
    if creds is not None:
        _credentials_cache[which] = creds
    return creds


def _project_id_for(which: str, creds: dict[str, Any]) -> str | None:
    pid = creds.get("project_id")
    if pid:
        return str(pid)
    if which == "core":
        return os.environ.get("FIREBASE_PROJECT_ID") or os.environ.get("VITE_FIREBASE_PROJECT_ID")
    return None


def resolve_project(which: str = "core") -> str:
    if which == "core":
        return "core"
    return which if get_credentials(which) else "core"


async def get_service_account(which: str = "core") -> ServiceAccount | None:
    target = resolve_project(which)
    if target in _service_account_cache:
        cached = _service_account_cache[target]
        if cached is not None:
            return cached
    # Evite un cache négatif permanent : on recalcule si absent.
    creds = get_credentials(target)
    if not creds:
        return None
    project_id = _project_id_for(target, creds)
    if not project_id:
        return None
    sa = ServiceAccount(which=target, credentials=creds, project_id=project_id)
    _service_account_cache[target] = sa
    return sa


async def create_custom_token(which: str, uid: str, claims: dict[str, Any] | None = None) -> str | None:
    if get_credentials(which) is None:
        return None
    sa = await get_service_account(which)
    if not sa:
        return None
    return sa.create_custom_token(uid, claims)


async def get_access_token(which: str = "core") -> str:
    sa = await get_service_account(which)
    if not sa:
        raise RuntimeError(f"Compte de service manquant pour {which}")
    return await sa.access_token()