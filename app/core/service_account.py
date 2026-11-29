"""Chargement du compte de service Firebase et jetons OAuth.

À porter depuis api/_lib/serviceAccount.js : JSON brut ou base64, normalisation de la clé privée,
cache des credentials et des jetons d'accès, jetons personnalisés pour les projets secondaires.
"""

from __future__ import annotations

import base64
import json
import os
from dataclasses import dataclass
from typing import Any


def _read_credentials(which: str) -> dict[str, Any] | None:
    env = {
        "core": ("FIREBASE_SERVICE_ACCOUNT", "FIREBASE_SERVICE_ACCOUNT_PATH"),
        "community": ("FIREBASE_COMMUNITY_SERVICE_ACCOUNT", "FIREBASE_COMMUNITY_SERVICE_ACCOUNT_PATH"),
        "live": ("FIREBASE_LIVE_SERVICE_ACCOUNT", "FIREBASE_LIVE_SERVICE_ACCOUNT_PATH"),
    }[which]
    raw = os.environ.get(env[0], "").strip()
    if raw:
        text = raw if raw.startswith("{") else base64.b64decode(raw).decode("utf-8")
        data = json.loads(text)
    else:
        path = os.environ.get(env[1])
        if not path:
            return None
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    if not data.get("client_email") or not data.get("private_key"):
        return None
    data["private_key"] = str(data["private_key"]).replace("\\n", "\n")
    return data


@dataclass
class ServiceAccount:
    which: str
    credentials: dict[str, Any]
    project_id: str

    @property
    def client_email(self) -> str:
        return self.credentials["client_email"]

    @property
    def private_key(self) -> str:
        return self.credentials["private_key"]


# TODO(phase-2): cache credentials/token, jeton OAuth, create_custom_token, resolve_project.
def get_credentials(which: str = "core") -> dict[str, Any] | None:
    return _read_credentials(which)


def get_service_account(which: str = "core") -> ServiceAccount | None:
    creds = get_credentials(which)
    if not creds:
        return None
    project_id = creds.get("project_id")
    if not project_id:
        if which == "core":
            project_id = os.environ.get("FIREBASE_PROJECT_ID", "")
        else:
            return None
    if not project_id:
        return None
    return ServiceAccount(which=which, credentials=creds, project_id=project_id)